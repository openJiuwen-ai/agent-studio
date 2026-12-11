# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# 本文件是 SubWorkflow 父子 memory 作用域隔离的白盒验收：判据依赖
# _enter/_exit_sub_memory_scope 等私有辅助方法，故按测试需要直接访问。
# pylint: disable=protected-access
"""SubWorkflow 父子工作流 memory 变量隔离测试（issue #1803）。

现状：新框架中 SubWorkflowSession 与父工作流共享同一份 global_state，
Start 节点把 MEMORY_VARIABLE.* 写入共享池，父子同名记忆变量（如
breakFlag）互相覆盖。修复后在 SubWorkflow 边界做快照/恢复：

1. 新执行：快照父作用域，子工作流正常结束后恢复；
2. 恢复请求：复用 checkpoint 中保存的父快照，不把子值误当父值；
3. 映射变量（SubWorkflow memory 映射）在恢复后重放，保持上行回写语义；
4. 未映射同名变量恢复父值，子独有变量被删除，object 变量精确替换；
5. 逃生开关关闭时整体退回共享池语义（见 _MEMORY_ISOLATION_ENABLED）。
"""

from copy import deepcopy

import pytest
from openjiuwen.core.session.utils import get_by_schema, update_dict

from jiuwen.extension.workflow_node import sub_workflow as sub_workflow_module
from jiuwen.extension.workflow_node.sub_workflow import (
    SUB_WF_MEMORY_SCOPE_KEY,
    SubWorkflow,
)

FILE_PATH = "child.json"


class _FakeCommitState:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1


class _FakeInnerSession:
    def __init__(self, state):
        self._state = state

    def state(self):
        return self._state


class FakeSession:
    """最小 Session：global_state/comp_state 均使用 openjiuwen 的 update_dict
    语义（None 删除、dict merge、点分路径嵌套），与真实 commit 行为一致。
    """

    def __init__(self, global_state=None):
        self._global = deepcopy(global_state or {})
        self._comp = {}
        self._commit_state = _FakeCommitState()
        self._inner = _FakeInnerSession(self._commit_state)

    def get_global_state(self, key=None):
        if key is None:
            return deepcopy(self._global)
        return deepcopy(get_by_schema(key, self._global))

    def update_global_state(self, data):
        update_dict(deepcopy(data), self._global)

    def get_state(self, key=None):
        if key is None:
            return deepcopy(self._comp)
        return deepcopy(get_by_schema(key, self._comp))

    def update_state(self, data):
        update_dict(deepcopy(data), self._comp)


def _build_component() -> SubWorkflow:
    return SubWorkflow(
        {
            "node_id": "sub_node",
            "userFields": {"inputs": [], "outputs": []},
            "systemFields": {"inputs": [], "outputs": []},
            "preDefineFields": {},
            "reference": {"id": "child", "path": FILE_PATH},
        }
    )


def test_exit_restores_parent_memory_and_removes_child_keys():
    """未映射同名变量恢复父值，子独有变量随子树删除。"""
    session = FakeSession(
        {"MEMORY_VARIABLE": {"breakFlag": "0", "shared": "parent"}}
    )
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    # 模拟子工作流 Start / SetVariable 写共享池
    session.update_global_state(
        {
            "MEMORY_VARIABLE.breakFlag": "1",
            "MEMORY_VARIABLE.childOnly": "x",
            "MEMORY_VARIABLE.shared": "child",
        }
    )

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_global_state("MEMORY_VARIABLE.breakFlag") == "0"
    assert session.get_global_state("MEMORY_VARIABLE.shared") == "parent"
    assert session.get_global_state("MEMORY_VARIABLE.childOnly") is None


def test_exit_replaces_nested_object_exactly():
    """object 记忆变量内部新增的嵌套键也要被恢复删除（update_dict 是 merge 语义）。"""
    session = FakeSession({"MEMORY_VARIABLE": {"obj": {"a": 1}}})
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    session.update_global_state({"MEMORY_VARIABLE.obj.b": 2})
    assert session.get_global_state("MEMORY_VARIABLE.obj") == {"a": 1, "b": 2}

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_global_state("MEMORY_VARIABLE.obj") == {"a": 1}


def test_exit_writes_back_mapped_memory_after_restore():
    """映射变量在恢复父快照后重放子最终值，未映射变量仍恢复父值。"""
    session = FakeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    session.update_global_state(
        {"MEMORY_VARIABLE.breakFlag": "1", "MEMORY_VARIABLE.childOnly": "x"}
    )

    component._exit_sub_memory_scope(
        session, snapshot, updated_memory={"breakFlag": "1"}
    )

    assert session.get_global_state("MEMORY_VARIABLE.breakFlag") == "1"
    assert session.get_global_state("MEMORY_VARIABLE.childOnly") is None


def test_resume_reuses_checkpointed_parent_snapshot():
    """恢复请求复用上次中断保存的父快照，不把子工作流当前值误当父值。"""
    session = FakeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    component = _build_component()

    first = component._enter_sub_memory_scope(session, is_resume=False)
    # 子工作流中断前已把 breakFlag 改成 1，共享池当前是子值
    session.update_global_state({"MEMORY_VARIABLE.breakFlag": "1"})

    resumed = component._enter_sub_memory_scope(session, is_resume=True)

    assert resumed == first
    assert resumed["MEMORY_VARIABLE"] == {"breakFlag": "0"}
    component._exit_sub_memory_scope(session, resumed, updated_memory=None)
    assert session.get_global_state("MEMORY_VARIABLE.breakFlag") == "0"


def test_fresh_entry_overwrites_stale_scope_marker():
    """全新执行覆盖上一轮残留标记，避免旧快照把新执行导向恢复路径。"""
    session = FakeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    component = _build_component()

    component._enter_sub_memory_scope(session, is_resume=False)
    session.update_global_state({"MEMORY_VARIABLE.breakFlag": "1"})

    fresh = component._enter_sub_memory_scope(session, is_resume=False)

    assert fresh["MEMORY_VARIABLE"] == {"breakFlag": "1"}


def test_exit_restores_start_user_fields_and_session_var_defs():
    """start_user_fields / _session_var_defs 与 memory 同源的全局键一并恢复。"""
    session = FakeSession(
        {
            "start_user_fields": {"q": "parent"},
            "_session_var_defs": {"counter": 0},
        }
    )
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    session.update_global_state(
        {
            "start_user_fields": {"q": "child"},
            "_session_var_defs": {"counter": 9, "child_only": 1},
        }
    )

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_global_state("start_user_fields") == {"q": "parent"}
    assert session.get_global_state("_session_var_defs") == {"counter": 0}


def test_exit_clears_marker_and_commits():
    """恢复后清空 session state 标记并立即提交，供父后续节点读取。"""
    session = FakeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    assert component._read_memory_scope(session) == snapshot

    session.update_global_state({"MEMORY_VARIABLE.breakFlag": "1"})
    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_state(SUB_WF_MEMORY_SCOPE_KEY) is None
    assert session._commit_state.commits >= 1


def test_no_parent_memory_drops_all_child_memory():
    """父工作流没有任何记忆变量时，子工作流写入的键全部清除。"""
    session = FakeSession({"global_variables": {"userId": "u1"}})
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    session.update_global_state({"MEMORY_VARIABLE.breakFlag": "1"})

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_global_state("MEMORY_VARIABLE") is None
    assert session.get_global_state("global_variables.userId") == "u1"


class _InvokeChildWorkflow:
    """子工作流替身：invoke 时模拟子 Start/SetVariable 写共享 global_state。"""

    def __init__(self, session):
        self._session = session

    async def invoke(self, **kwargs):
        self._session.update_global_state(
            {
                "MEMORY_VARIABLE.breakFlag": "1",
                "MEMORY_VARIABLE.childOnly": "x",
            }
        )
        return {"answer": "done", "user_fields": {}}


class _InvokeSession(FakeSession):
    """invoke 端到端测试用的 session 替身（补齐组件执行路径所需的最小接口）。"""

    def get_env(self, key):
        return None

    def get_component_id(self):
        return "sub_node"

    def get_node_config(self):
        return None

    async def trace(self, **kwargs):
        return None

    async def write_custom_stream(self, data):
        return None

    async def interact(self, value):
        return None


@pytest.mark.asyncio
async def test_invoke_restores_parent_memory_after_child_finishes():
    """invoke 端到端：子工作流写共享池后，父 memory 值恢复、子独有键被清除。"""
    session = _InvokeSession(
        {"MEMORY_VARIABLE": {"breakFlag": "0", "shared": "parent"}}
    )
    child = _InvokeChildWorkflow(session)
    component = SubWorkflow(
        {
            "node_id": "sub_node",
            "userFields": {"inputs": [], "outputs": []},
            "systemFields": {"inputs": [], "outputs": []},
            "preDefineFields": {},
            "reference": {"id": "child", "path": FILE_PATH},
        },
        sub_workflow=child,
    )

    result = await component.invoke(
        {"systemFields": {"query": "hello"}, "userFields": {}, "memory": {}},
        session,
        None,
    )

    assert result["responseContent"] == "done"
    assert session.get_global_state("MEMORY_VARIABLE") == {
        "breakFlag": "0",
        "shared": "parent",
    }
    assert component._read_memory_scope(session) is None


def test_escape_switch_off_keeps_shared_pool(monkeypatch):
    """逃生开关关闭：不快照、不写标记、不还原，子写键留在共享池。"""
    monkeypatch.setattr(sub_workflow_module, "_MEMORY_ISOLATION_ENABLED", False)
    session = FakeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    assert snapshot is None
    assert component._read_memory_scope(session) is None

    session.update_global_state(
        {"MEMORY_VARIABLE.breakFlag": "1", "MEMORY_VARIABLE.childOnly": "x"}
    )
    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert session.get_global_state("MEMORY_VARIABLE.breakFlag") == "1"
    assert session.get_global_state("MEMORY_VARIABLE.childOnly") == "x"


@pytest.mark.asyncio
async def test_invoke_escape_switch_off_keeps_child_writes(monkeypatch):
    """invoke 端到端：逃生开关关闭时，子工作流写入的 memory 保留在父作用域。"""
    monkeypatch.setattr(sub_workflow_module, "_MEMORY_ISOLATION_ENABLED", False)
    session = _InvokeSession({"MEMORY_VARIABLE": {"breakFlag": "0"}})
    child = _InvokeChildWorkflow(session)
    component = SubWorkflow(
        {
            "node_id": "sub_node",
            "userFields": {"inputs": [], "outputs": []},
            "systemFields": {"inputs": [], "outputs": []},
            "preDefineFields": {},
            "reference": {"id": "child", "path": FILE_PATH},
        },
        sub_workflow=child,
    )

    result = await component.invoke(
        {"systemFields": {"query": "hello"}, "userFields": {}, "memory": {}},
        session,
        None,
    )

    assert result["responseContent"] == "done"
    assert session.get_global_state("MEMORY_VARIABLE") == {
        "breakFlag": "1",
        "childOnly": "x",
    }
    assert component._read_memory_scope(session) is None
