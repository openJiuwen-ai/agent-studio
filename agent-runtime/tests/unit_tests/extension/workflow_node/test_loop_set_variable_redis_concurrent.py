# -*- coding: UTF-8 -*-
"""回归：并行变量赋值并发持久化会话变量时不得丢失更新。

客户现场：代码节点并行分出两个变量赋值（设置问题列表 / 设置问题数），
二者各自对 Redis 会话变量 blob 做 GET → merge → SET。并发执行时两个写者
都可能先读到旧 blob，后写者覆盖先写者 → issueList 被清空而 Xissues 保留
（或相反），后续同会话重开时记忆变量丢失。

本用例用会主动让出事件循环的 fake Redis 放大竞态窗口：修复前必失败。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from jiuwen.extension.workflow_node.loop_set_variable import (
    REDIS_GLOBAL_VALS_NAME,
    LoopSetVariable,
)
from openjiuwen.core.session.state.workflow_state import InMemoryState


class _ParentSession:
    def __init__(self, state: InMemoryState):
        self._state = state

    def state(self) -> InMemoryState:
        return self._state


class _InnerSession:
    def __init__(self, parent: _ParentSession):
        self._parent = parent

    def parent(self) -> _ParentSession:
        return self._parent


class _SessionStub:
    """LoopSetVariable.invoke + Redis 持久化所需的最小会话接口。"""

    WORKFLOW_ID = "wf-1"
    CONVERSATION_ID = "conv-1"
    VAR_DEFS = {"Xissues": 0, "issueList": []}

    def __init__(self, state: InMemoryState):
        self._inner = _InnerSession(_ParentSession(state))

    def get_global_state(self, key=None):
        if key == "_session_var_defs":
            return dict(self.VAR_DEFS)
        return {}

    @classmethod
    def get_workflow_id(cls):
        return cls.WORKFLOW_ID

    @classmethod
    def get_session_id(cls):
        return cls.CONVERSATION_ID


class _RaceRedis:
    """get/set 主动让出事件循环，放大「两个写者都先读后写」的竞态窗口。"""

    def __init__(self):
        self.data = {}

    async def get(self, key):
        value = self.data.get(key)
        await asyncio.sleep(0)
        return value

    async def set(self, key, value, ex=None, duration=None):
        self.data[key] = value
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_concurrent_assignment_persist_does_not_lose_update(monkeypatch):
    from jiuwen.extension.workflow_node import loop_set_variable as lsv

    redis = _RaceRedis()
    monkeypatch.setattr(lsv.accessor, "get_redis", lambda: redis)

    state = InMemoryState()
    session = _SessionStub(state)
    comp_list = LoopSetVariable({"${MEMORY_VARIABLE.issueList}": ["问题1", "问题2"]})
    comp_num = LoopSetVariable({"${MEMORY_VARIABLE.Xissues}": 4})

    # 模拟同一 super-step 内两个并行变量赋值节点
    await asyncio.gather(
        comp_list.invoke({}, session, None),
        comp_num.invoke({}, session, None),
    )

    store_key = f"{REDIS_GLOBAL_VALS_NAME}.{_SessionStub.WORKFLOW_ID}." \
                f"{_SessionStub.CONVERSATION_ID}"
    stored = json.loads(redis.data[store_key])
    # 修复前：后写者用先前的旧 blob 覆盖，必有一个字段丢失
    assert stored.get("issueList") == ["问题1", "问题2"]
    assert stored.get("Xissues") == 4
