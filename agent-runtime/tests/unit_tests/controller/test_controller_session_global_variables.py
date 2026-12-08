"""控制器全局变量跨轮次下发（方案A）单元测试。

场景：控制器全局变量 rejectcount 默认 0，工作流 Start 节点声明 rejectcount 为会话记忆变量，
工作流内赋值 +1 并写 Redis。默认值不应每轮下发给工作流，否则会压过 Redis 会话值。
"""

# pylint: disable=protected-access  # 单测需白盒验证 _prepare_global_variables 等内部方法

from unittest.mock import MagicMock

from jiuwen.controller.agent.agent import Agent
from jiuwen.controller.agent.control_mode.control_mode import ControllerMode
from jiuwen.controller.common.constants import WorkflowConstants
from jiuwen.controller.task_executor.handler.workflow_handler import WorkflowHandler
from jiuwen.orchestration.flow.constant import REQUEST_VARIABLES

GV_KEY = WorkflowConstants.CONTROLLER_GLOBAL_VARIABLES_KEY
TOUCHED_KEY = WorkflowConstants.CONTROLLER_TOUCHED_VARIABLES_KEY


def _make_store(global_variables=None, touched=None):
    """用普通 dict 模拟 context_manager 的全局变量存取"""
    store = {
        GV_KEY: dict(global_variables or {}),
        TOUCHED_KEY: set(touched or ()),
        REQUEST_VARIABLES: {},
    }

    def get_variable(key, default=None):
        return store.get(key, default)

    def set_variable(key, value):
        store[key] = value

    def add_touched(keys):
        store[TOUCHED_KEY] = set(store[TOUCHED_KEY]) | set(keys or ())

    context_manager = MagicMock()
    context_manager.memory_enable = False
    context_manager.get_global_variables.side_effect = get_variable
    context_manager.set_global_variables.side_effect = set_variable
    context_manager.add_touched_variables.side_effect = add_touched
    return context_manager, store


def _make_handler(global_variables=None, touched=None):
    handler = WorkflowHandler.__new__(WorkflowHandler)
    handler.task_id = "task-1"
    handler.context_manager, store = _make_store(global_variables, touched)
    return handler, store


def _start_context(memory_schema):
    """构造仅含 Start 节点会话变量声明的工作流 IR"""
    workflow_context = MagicMock()
    workflow_context.workflow_ir = {
        "components": [
            {
                "id": "node_start",
                "type": "jiuwen.start",
                "configs": {
                    "preDefinedFields": {
                        "inputs": [{"id": "memory", "type": "object", "schema": memory_schema}]
                    }
                },
            }
        ]
    }
    return workflow_context


SESSION_REJECTCOUNT = {
    "id": "rejectcount",
    "type": "integer",
    "default_value": "0",
    "aging_level": "session",
    "storage_method": "assignment",
}


def _prepare(handler, workflow_context, request_inputs=None):
    params = {"global_variables": dict(request_inputs or {})}
    handler._prepare_global_variables(params, workflow_context)
    return params["global_variables"]


def test_default_value_of_session_variable_is_not_passed_to_workflow():
    handler, _ = _make_handler({"rejectcount": 0, "other": "x"})
    merged = _prepare(handler, _start_context([SESSION_REJECTCOUNT]))
    assert "rejectcount" not in merged
    assert merged["other"] == "x"
    # 控制器变量本身保持不变
    assert handler.context_manager.get_global_variables(GV_KEY) == {"rejectcount": 0, "other": "x"}


def test_explicitly_passed_value_marks_touched_and_is_passed():
    handler, _ = _make_handler({"rejectcount": 0})
    handler.context_manager.add_touched_variables(["rejectcount"])
    handler.context_manager.set_global_variables(GV_KEY, {"rejectcount": 0})
    assert _prepare(handler, _start_context([SESSION_REJECTCOUNT]))["rejectcount"] == 0


def test_request_input_overrides_controller_value():
    """未经标记、但与控制器当前值不同的请求级值视为显式传入，保留"""
    handler, _ = _make_handler({"rejectcount": 0})
    merged = _prepare(handler, _start_context([SESSION_REJECTCOUNT]), {"rejectcount": "5"})
    assert merged["rejectcount"] == "5"
    # 与控制器当前值相同则视为默认值补齐，剔除
    handler, _ = _make_handler({"rejectcount": 0})
    assert "rejectcount" not in _prepare(handler, _start_context([SESSION_REJECTCOUNT]), {"rejectcount": 0})


def test_permanent_variable_is_treated_like_session():
    schema = dict(SESSION_REJECTCOUNT, aging_level="permanent")
    handler, _ = _make_handler({"rejectcount": 0})
    assert "rejectcount" not in _prepare(handler, _start_context([schema]))


def test_non_session_variable_keeps_original_behavior():
    schema = dict(SESSION_REJECTCOUNT, aging_level="conversation")
    handler, _ = _make_handler({"rejectcount": 0})
    assert _prepare(handler, _start_context([schema]))["rejectcount"] == 0
    # 未声明为 assignment 存储的变量也不跳过
    schema = dict(SESSION_REJECTCOUNT, storage_method="llm")
    handler, _ = _make_handler({"rejectcount": 0})
    assert _prepare(handler, _start_context([schema]))["rejectcount"] == 0


def test_without_workflow_ir_keeps_original_behavior():
    handler, _ = _make_handler({"rejectcount": 0})
    assert _prepare(handler, None)["rejectcount"] == 0
    handler, _ = _make_handler({"rejectcount": 0})
    assert _prepare(handler, MagicMock(workflow_ir={}))["rejectcount"] == 0


def test_end_output_writeback_is_passed_in_next_round():
    """两轮：第一轮不下发默认值 -> End 回写 1 -> 第二轮显式下发 1"""
    handler, store = _make_handler({"rejectcount": 0})
    workflow_context = _start_context([SESSION_REJECTCOUNT])

    assert "rejectcount" not in _prepare(handler, workflow_context)

    # 第一轮 End 节点输出 rejectcount=1 回写控制器变量
    handler._update_output_global_variables({"rejectcount": 1})
    assert store[GV_KEY]["rejectcount"] == 1
    assert store[TOUCHED_KEY] == {"rejectcount"}

    # 第二轮恢复 checkpoint 后：控制器值 1、touched 含 rejectcount，需下发
    handler.context_manager.set_global_variables(GV_KEY, {"rejectcount": 1})
    handler.context_manager.set_global_variables(TOUCHED_KEY, set(store[TOUCHED_KEY]))
    assert _prepare(handler, workflow_context)["rejectcount"] == 1


def test_update_input_global_variables_marks_touched():
    mode = ControllerMode.__new__(ControllerMode)
    mode.task_id = "task-1"
    mode.context_manager, store = _make_store({"rejectcount": 0})

    mode.update_input_global_variables({"rejectcount": 0})
    assert store[GV_KEY] == {"rejectcount": 0}
    assert store[TOUCHED_KEY] == {"rejectcount"}

    # 不存在于控制器变量中的键不记录
    mode.update_input_global_variables({"unknown": "1"})
    assert store[TOUCHED_KEY] == {"rejectcount"}


def test_init_global_variables_resets_touched_to_empty():
    mode = ControllerMode.__new__(ControllerMode)
    mode.task_id = "task-1"
    mode.context_manager, store = _make_store({}, touched=["stale"])
    mode.plan_config = MagicMock(global_variables=[{"name": "rejectcount", "default": 0}])

    mode.init_global_variables()
    assert store[GV_KEY] == {"rejectcount": 0}
    assert store[TOUCHED_KEY] == set()


def _run_agent_fill(global_variables, controller_vars):
    """模拟真实链路：Agent.update_controller_global_variables 把控制器默认值补进请求级参数"""
    agent = Agent.__new__(Agent)
    agent.context_manager, store = _make_store(controller_vars)
    runtime_context = MagicMock()
    runtime_context.agent_workflow_context = {
        "workflow_req_params": {"global_variables": dict(global_variables)}
    }
    agent.update_controller_global_variables(runtime_context)
    req_params = runtime_context.agent_workflow_context["workflow_req_params"]
    handler = WorkflowHandler.__new__(WorkflowHandler)
    handler.task_id = "task-1"
    handler.context_manager = agent.context_manager
    return handler, store, req_params


def test_default_filled_request_value_is_not_passed_to_workflow():
    """前端/接口不传 rejectcount：请求级参数被补入默认值 0，下发时必须剔除"""
    handler, store, req_params = _run_agent_fill({"query": "hi"}, {"rejectcount": 0, "other": "x"})
    assert req_params["global_variables"]["rejectcount"] == 0  # 默认值确实被补进请求级参数
    assert store[TOUCHED_KEY] == set()

    handler._prepare_global_variables(req_params, _start_context([SESSION_REJECTCOUNT]))
    merged = req_params["global_variables"]
    assert "rejectcount" not in merged
    assert merged["other"] == "x"
    assert merged["query"] == "hi"


def test_explicit_request_value_is_marked_and_passed():
    handler, store, req_params = _run_agent_fill({"rejectcount": "5"}, {"rejectcount": 0})
    assert store[TOUCHED_KEY] == {"rejectcount"}

    handler._prepare_global_variables(req_params, _start_context([SESSION_REJECTCOUNT]))
    assert req_params["global_variables"]["rejectcount"] == "5"


def test_empty_request_value_is_treated_as_not_passed():
    handler, store, req_params = _run_agent_fill({"rejectcount": ""}, {"rejectcount": 0})
    assert store[TOUCHED_KEY] == set()

    handler._prepare_global_variables(req_params, _start_context([SESSION_REJECTCOUNT]))
    assert "rejectcount" not in req_params["global_variables"]


def test_session_variable_not_declared_in_controller_is_untouched():
    """不是控制器变量的请求入参不受影响"""
    handler, store, req_params = _run_agent_fill({"rejectcount": "5", "query": "hi"}, {"other": "x"})
    handler._prepare_global_variables(req_params, _start_context([SESSION_REJECTCOUNT]))
    assert req_params["global_variables"]["rejectcount"] == "5"
