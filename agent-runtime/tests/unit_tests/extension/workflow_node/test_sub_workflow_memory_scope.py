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
5. 父工作流并行分支在子工作流运行期间写入的记忆变量并入父快照，不被还原抹掉；
6. 逃生开关关闭时整体退回共享池语义（见 _MEMORY_ISOLATION_ENABLED）。
"""

from copy import deepcopy

import pytest
from openjiuwen.core.session import NodeSession, SubWorkflowSession, WorkflowSession
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.state.base import InMemoryCommitState
from openjiuwen.core.session.state.workflow_state import InMemoryState
from openjiuwen.core.session.utils import get_by_schema, update_dict

from jiuwen.extension.workflow_node import sub_workflow as sub_workflow_module
from jiuwen.extension.workflow_node.sub_workflow import (
    _PARENT_WRITE_TRACKER_ATTR,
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


# ---------------------------------------------------------------------------
# 以下使用真实的 openjiuwen state：父工作流并行分支（SetVariable 等）的写入经根会话
# 暂存在 global_state，子工作流 superstep 的 commit() 会把它们一并提交。
# ---------------------------------------------------------------------------


def _real_workflow_session(global_state=None) -> WorkflowSession:
    """真实 openjiuwen 会话：父 Start 写入 global_state 并提交后返回。"""
    workflow_session = WorkflowSession(workflow_id="main_wf", parent=None)
    workflow_session._state = InMemoryState()
    if global_state:
        start = NodeSession(workflow_session, "node_start")
        start.state().update_global(global_state)
        start.state().commit()
    return workflow_session


def _sub_session(workflow_session: WorkflowSession, node_id: str = "sub_node") -> Session:
    """SubWorkflow 节点的 Session（与引擎传给组件的一致）。"""
    return Session(NodeSession(workflow_session, node_id))


def _child_node_session(sub_session: Session, node_id: str = "node_start") -> NodeSession:
    """子工作流内部节点会话：executable_id 带 SubWorkflow 节点前缀。"""
    return NodeSession(SubWorkflowSession(sub_session._inner, "child_wf"), node_id)


def _sibling_write(workflow_session: WorkflowSession, data: dict) -> None:
    """父工作流并行分支节点的写入：经父工作流会话暂存（与 LoopSetVariable 一致）。"""
    workflow_session.state().update_global(data)


def _global_state(session: Session) -> InMemoryCommitState:
    return session._inner.state()._global_state


PARENT_MEMORY = {
    "MEMORY_VARIABLE": {"breakFlag": "0", "shared": "parent", "obj": {"a": 1}},
    "start_user_fields": {"q": "parent"},
}


def _write_child_memory(sub_session: Session) -> None:
    """子工作流 Start / SetVariable 写共享池。"""
    _child_node_session(sub_session).state().update_global(
        {
            "MEMORY_VARIABLE.breakFlag": "1",
            "MEMORY_VARIABLE.childOnly": "x",
            "MEMORY_VARIABLE.obj.b": 2,
            "start_user_fields": {"q": "child"},
        }
    )


def test_parallel_sibling_memory_writes_are_kept():
    """并行分支写入的记忆变量保留（无论早于还是晚于进入子工作流），子工作流写入回滚。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.early": "before-entry"})

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(
        workflow_session,
        {
            "MEMORY_VARIABLE.sibling": "sibling_val",
            "MEMORY_VARIABLE.shared": "sibling",
            "MEMORY_VARIABLE.obj.c": 3,
        },
    )
    _write_child_memory(session)
    workflow_session.state().commit()  # 子工作流 superstep 结束

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") == {
        "breakFlag": "0",
        "shared": "sibling",
        "obj": {"a": 1, "c": 3},
        "early": "before-entry",
        "sibling": "sibling_val",
    }
    assert workflow_session.state().get_global("start_user_fields") == {"q": "parent"}
    assert "update_by_id" not in vars(_global_state(session))  # 记录已卸载
    assert _global_state(session).get_updates() == {}


def test_parallel_sibling_root_memory_dict_write_keeps_untouched_keys():
    """父节点根键整字典写 MEMORY_VARIABLE 时按 update_dict 语义递归合并，不丢未触及键。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE": {"obj": {"b": 2}}})
    workflow_session.state().commit()

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") == {
        "breakFlag": "0",
        "shared": "parent",
        "obj": {"a": 1, "b": 2},
    }


def test_parallel_sibling_root_key_dict_write_merges_not_replaces():
    """父节点根键整字典写入（如 start_user_fields）部分更新时保留父快照其它键。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"start_user_fields": {"extra": "sibling"}})
    workflow_session.state().commit()

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("start_user_fields") == {
        "q": "parent",
        "extra": "sibling",
    }


def test_parallel_sibling_root_key_delete_removes_scope():
    """父节点以根键 None 删除整个作用域时，还原后该作用域保持删除。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE": None})
    workflow_session.state().commit()

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") is None


def test_child_loop_node_memory_write_is_not_merged_as_parent_write():
    """子工作流内循环节点（executable_id 带 sub 前缀）写记忆变量不并入父快照。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.breakFlag": "from_sibling"})
    # 子工作流内循环体节点写入：executable_id 为 {sub_id}.{loop_node}
    child_loop_node = _child_node_session(session, "node_loop")
    child_loop_node.state().update_global(
        {
            "MEMORY_VARIABLE.breakFlag": "child",
            "MEMORY_VARIABLE.childOnly": "x",
            "start_user_fields": {"q": "child_loop"},
        }
    )
    workflow_session.state().commit()

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") == {
        "breakFlag": "from_sibling",
        "shared": "parent",
        "obj": {"a": 1},
    }
    assert workflow_session.state().get_global("start_user_fields") == {"q": "parent"}
    assert not hasattr(_global_state(session), _PARENT_WRITE_TRACKER_ATTR)


def test_mapped_memory_wins_over_parallel_sibling_write():
    """同一变量被并行分支和映射的子工作流同时写入时，子最终值回写父（与串行执行一致）。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.breakFlag": "from_sibling"})
    _write_child_memory(session)
    workflow_session.state().commit()

    component._exit_sub_memory_scope(
        session, snapshot, updated_memory={"breakFlag": "1"}
    )

    assert (
        workflow_session.state().get_global("MEMORY_VARIABLE.breakFlag") == "1"
    )


def test_parent_writes_unrelated_to_memory_are_not_affected():
    """与记忆变量无关的父节点写入（如 has_interaction）照常被子工作流的提交提交。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(
        workflow_session, {"has_interaction": True, "MEMORY_VARIABLE.s": "v"}
    )
    workflow_session.state().commit()
    assert workflow_session.state().get_global("has_interaction") is True

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("has_interaction") is True
    assert workflow_session.state().get_global("MEMORY_VARIABLE.s") == "v"


def test_parallel_sibling_write_is_readable_before_sub_workflow_exits():
    """并行分支写入的提交时机不变：提交后即可读取（与修复前一致），退出后仍然保留。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.s": "v"})
    workflow_session.state().commit()
    assert workflow_session.state().get_global("MEMORY_VARIABLE.s") == "v"

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE.s") == "v"


def test_unmapped_child_write_does_not_override_parallel_sibling_write():
    """同一变量被并行分支写入、又被子工作流（未映射）改写：回滚子工作流写入后是父节点的值。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.breakFlag": "from_sibling"})
    _write_child_memory(session)
    workflow_session.state().commit()

    component._exit_sub_memory_scope(session, snapshot, updated_memory=None)

    assert (
        workflow_session.state().get_global("MEMORY_VARIABLE.breakFlag")
        == "from_sibling"
    )


def test_interrupt_keeps_parallel_sibling_writes_for_resume():
    """中断恢复：并行分支的写入并入标记里的父快照，下一请求还原后仍然保留。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    first_session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(first_session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.sibling": "sibling_val"})
    _write_child_memory(first_session)
    workflow_session.state().commit()
    # 交互中断：结束记录，父快照（已并入并行分支写入）留在标记里由 checkpoint 承载；
    # 中断退出后引擎不再提交，标记必须在此立即提交
    component._release_sub_memory_scope(first_session, snapshot)
    marker = first_session.get_state(SUB_WF_MEMORY_SCOPE_KEY)
    assert marker["MEMORY_VARIABLE"]["sibling"] == "sibling_val"

    # 下一请求：恢复执行后退出，并行分支的写入保留，子工作流写入回滚
    resumed_session = _sub_session(workflow_session)
    resumed = component._enter_sub_memory_scope(resumed_session, is_resume=True)
    component._exit_sub_memory_scope(resumed_session, resumed, updated_memory=None)

    memory = workflow_session.state().get_global("MEMORY_VARIABLE")
    assert memory["sibling"] == "sibling_val"
    assert memory["breakFlag"] == "0"
    assert "childOnly" not in memory


def test_interrupt_parallel_sibling_delete_is_not_resurrected_on_resume():
    """中断恢复：并行分支删除的记忆变量键不因标记合并语义在恢复轮复活。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    first_session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(first_session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.breakFlag": None})
    workflow_session.state().commit()
    component._release_sub_memory_scope(first_session, snapshot)
    marker = first_session.get_state(SUB_WF_MEMORY_SCOPE_KEY)
    assert "breakFlag" not in marker["MEMORY_VARIABLE"]

    resumed_session = _sub_session(workflow_session)
    resumed = component._enter_sub_memory_scope(resumed_session, is_resume=True)
    assert "breakFlag" not in resumed["MEMORY_VARIABLE"]
    component._exit_sub_memory_scope(resumed_session, resumed, updated_memory=None)

    memory = workflow_session.state().get_global("MEMORY_VARIABLE")
    assert "breakFlag" not in memory
    assert memory["shared"] == "parent"
    assert memory["obj"] == {"a": 1}


def test_interrupt_parallel_sibling_root_delete_is_not_resurrected_on_resume():
    """中断恢复：并行分支以根键 None 删除整个 MEMORY_VARIABLE，恢复轮不复存在。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    first_session = _sub_session(workflow_session)
    component = _build_component()

    snapshot = component._enter_sub_memory_scope(first_session, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE": None})
    workflow_session.state().commit()
    component._release_sub_memory_scope(first_session, snapshot)
    marker = first_session.get_state(SUB_WF_MEMORY_SCOPE_KEY)
    assert marker.get("MEMORY_VARIABLE") is None

    resumed_session = _sub_session(workflow_session)
    resumed = component._enter_sub_memory_scope(resumed_session, is_resume=True)
    assert resumed.get("MEMORY_VARIABLE") is None
    component._exit_sub_memory_scope(resumed_session, resumed, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") is None


def test_parallel_sub_workflows_keep_sibling_writes_and_uninstall_tracker():
    """同一 superstep 的两个 SubWorkflow：各自退出后父值正确，全部退出后记录器卸载。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    first = _sub_session(workflow_session, "sub_a")
    second = _sub_session(workflow_session, "sub_b")
    component = _build_component()

    snapshot_a = component._enter_sub_memory_scope(first, is_resume=False)
    snapshot_b = component._enter_sub_memory_scope(second, is_resume=False)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.sibling": "sibling_val"})
    _child_node_session(first).state().update_global({"MEMORY_VARIABLE.a_only": "a"})
    _child_node_session(second).state().update_global({"MEMORY_VARIABLE.b_only": "b"})
    workflow_session.state().commit()

    component._exit_sub_memory_scope(first, snapshot_a, updated_memory=None)
    component._exit_sub_memory_scope(second, snapshot_b, updated_memory=None)

    assert workflow_session.state().get_global("MEMORY_VARIABLE") == {
        **PARENT_MEMORY["MEMORY_VARIABLE"],
        "sibling": "sibling_val",
    }
    assert not hasattr(_global_state(first), _PARENT_WRITE_TRACKER_ATTR)


class _RealChildWorkflow:
    """子工作流替身：经子工作流内部节点会话写共享池，并提交（模拟子图 superstep 结束）。"""

    def __init__(self, session: Session):
        self._session = session
        self._workflow = session._inner.parent()

    async def invoke(self, **kwargs):
        _write_child_memory(self._session)
        self._workflow.state().commit()
        return {"answer": "done", "user_fields": {}}


@pytest.mark.asyncio
async def test_invoke_with_real_state_keeps_parallel_sibling_writes():
    """invoke 端到端（真实 state）：并行分支写入保留，子工作流写入回滚。"""
    workflow_session = _real_workflow_session(PARENT_MEMORY)
    session = _sub_session(workflow_session)
    _sibling_write(workflow_session, {"MEMORY_VARIABLE.sibling": "sibling_val"})
    component = SubWorkflow(
        {
            "node_id": "sub_node",
            "userFields": {"inputs": [], "outputs": []},
            "systemFields": {"inputs": [], "outputs": []},
            "preDefineFields": {},
            "reference": {"id": "child", "path": FILE_PATH},
        },
        sub_workflow=_RealChildWorkflow(session),
    )

    result = await component.invoke(
        {"systemFields": {"query": "hello"}, "userFields": {}, "memory": {}},
        session,
        None,
    )

    assert result["responseContent"] == "done"
    assert workflow_session.state().get_global("MEMORY_VARIABLE") == {
        **PARENT_MEMORY["MEMORY_VARIABLE"],
        "sibling": "sibling_val",
    }
    assert component._read_memory_scope(session) is None
    assert not hasattr(_global_state(session), _PARENT_WRITE_TRACKER_ATTR)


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
