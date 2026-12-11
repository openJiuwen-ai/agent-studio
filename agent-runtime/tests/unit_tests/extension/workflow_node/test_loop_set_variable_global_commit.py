# -*- coding: UTF-8 -*-
"""回归：写 ${MEMORY_VARIABLE.x} 必须在 invoke 返回前提交，同轮后续节点立即可见。

背景（客户「安全检测」流）：
  代码节点并行分出两个变量赋值，再共同汇入 `wait_for_all` 的判断节点；
  判断条件为 ${MEMORY_VARIABLE.Xissues} > 0。global 写路径原先仅
  `update_global` 暂存到 _updates，可见性依赖引擎 after_step 提交；并行
  汇聚下判断节点的路由求值可能抢在提交之前，读到旧值（偶发）。

断言口径：invoke 返回时，已提交层（get_global）即应为新值——不依赖引擎
在下一步的提交时机。修复前该用例读到旧值 0。
"""
from __future__ import annotations

import pytest

from jiuwen.extension.workflow_node.loop_set_variable import LoopSetVariable
from openjiuwen.core.session.state.workflow_state import InMemoryState


class _ParentSession:
    """模拟 session._inner.parent(): 工作流根会话，暴露共享 state。"""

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
    """LoopSetVariable.invoke 所需的最小会话接口。"""

    def __init__(self, state: InMemoryState):
        self._inner = _InnerSession(_ParentSession(state))

    @staticmethod
    def get_global_state(key=None):
        # _session_var_defs 为空：不触发 Redis 持久化
        return {}

    @staticmethod
    def get_workflow_id():
        return ""

    @staticmethod
    def get_session_id():
        return "wf-session"


@pytest.mark.asyncio
async def test_memory_variable_write_visible_immediately_after_invoke():
    """${MEMORY_VARIABLE.x} 写入后，invoke 返回时已提交层即见新值。"""
    state = InMemoryState()
    # 模拟 Start 已提交的记忆变量初始值（客户配置 default "" → 类型默认 0）
    state.update_global({"MEMORY_VARIABLE.Xissues": 0})
    state.commit()

    component = LoopSetVariable({"${MEMORY_VARIABLE.Xissues}": 4})

    await component.invoke({}, _SessionStub(state), None)

    # 修复前：update_global 仅暂存，此处读到旧值 0
    assert state.get_global("MEMORY_VARIABLE.Xissues") == 4
