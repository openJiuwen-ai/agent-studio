# coding: utf-8
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""
SubWorkflow - 子工作流组件

迁移自商用版本 jiuwen/orchestration/flow/components/sub_workflow.py，
适配开源版本 openjiuwen 框架。

功能特性:
- 在父工作流中嵌套执行子工作流
- 支持流式和非流式两种执行方式
- 支持交互中断/恢复
- 支持 REQUEST 变量同步
- 支持状态管理（reset/load_state/get_state）

设计说明:
- 继承 WorkflowComponent（openjiuwen 标准组件基类）
- 使用 Session 进行状态管理和交互中断
- 使用 context.get_messages() 获取对话历史
- 使用 session.get_global_state("workflow_instance_dict") 获取子工作流实例
- 使用 session.write_stream() 输出流式数据
"""

import asyncio
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from enum import Enum
from typing import Any, AsyncIterator, Optional

from agent_runtime.common.session_state_access import (
    dump_state_info,
    get_global_state_member,
    get_state_info,
)
from jiuwen.extension.patches.workflow_sub_stream_patch import _interrupt_output_schema
from jiuwen.extension.workflow.execution_session_ctx import (
    get_stream_final_output,
    set_stream_final_output,
)
from jiuwen.extension.workflow_node.utils import (
    JiuWenBaseException,
    WorkflowAbortException,
    get_workflow_param,
)
from openjiuwen.core.common.constants.constant import INTERACTIVE_INPUT, INTERACTION
from openjiuwen.core.common.logging import workflow_logger, LogEventType
from openjiuwen.core.context_engine import ModelContext
from openjiuwen.core.foundation.llm import UserMessage
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.graph.pregel import GraphInterrupt
from openjiuwen.core.session import (
    WORKFLOW_EXECUTE_TIMEOUT,
    WORKFLOW_STREAM_FRAME_TIMEOUT,
)
from openjiuwen.core.session.interaction.interactive_input import InteractiveInput
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.state.base import InMemoryCommitState
from openjiuwen.core.session.stream.base import CustomSchema
from openjiuwen.core.session.stream.base import OutputSchema
from openjiuwen.core.workflow.components.component import WorkflowComponent
from openjiuwen.core.workflow.workflow import Workflow
from pydantic import BaseModel, Field, ValidationError

USER_FIELDS = "userFields"
SYSTEM_FIELDS = "systemFields"
PRE_DEFINE_FIELDS = "preDefineFields"
WORKFLOW_INSTANCE_DICT = "workflow_instance_dict"
GLOBAL_VARIABLES = "global_variables"
REQUEST_VARIABLES = "_request"
MESSAGE_NODE_END = "message_end"

# SubWorkflow 执行期状态私有 session state key（静态图复用配套，issue #1555）。
# 中断-恢复语义天然跨请求：标记写 session state 后由 checkpoint 承载，下一请求
# （同 session）可见；不同 session 互不可见，实例复用不串台。成功完成后清空，
# 避免上一执行的残留把下一执行误导向 resume 路径。
SUB_WF_INTERRUPT_CHILD_KEY = "__sub_wf_interrupt_child"
SUB_WF_LAST_CHILD_COMPLETED_KEY = "__sub_wf_last_child_completed"

# SubWorkflow memory 作用域 key（父子工作流共享同一份 global_state 的隔离配套）。
# 新框架中 SubWorkflowSession 经 create_node_state 直接复用父工作流的
# io_state/global_state/comp_state，Start 节点会把 MEMORY_VARIABLE.* 写入共享池。
# 进入子工作流前快照父值，子工作流完成/失败后恢复；中断时保留标记由 checkpoint
# 承载，下一请求复用同一快照。与旧框架（versatile）语义对齐：默认隔离，
# 仅 SubWorkflow 节点 memory 映射声明的变量允许上行回写。
SUB_WF_MEMORY_SCOPE_KEY = "__sub_wf_memory_scope"
SUB_WF_MEMORY_SCOPE_GLOBAL_KEYS = (
    "MEMORY_VARIABLE",  # ${node_start.memory.*} 引用的全局键空间
    "start_user_fields",  # Start 节点写入的 userFields 快照（Questioner 读取）
    "_session_var_defs",  # Start 节点写入的会话变量定义（LoopSetVariable 读取）
)

# memory 作用域隔离的逃生开关（进程启动时读取，默认开启）。
# 升级后若个别既有工作流依赖"子工作流写、父工作流读"的共享语义（未配
# SubWorkflow memory 映射），可把 SUB_WORKFLOW_MEMORY_ISOLATION_ENABLED 置为
# false 关闭隔离，退回共享池行为；此时 #1803 的问题会重新出现，属临时回退手段。
_MEMORY_ISOLATION_ENABLED = (
    os.getenv("SUB_WORKFLOW_MEMORY_ISOLATION_ENABLED", "true").strip().lower() == "true"
)
# 父工作流并行分支的记忆变量写入保护。
# 父节点的写入先暂存在 global_state，由父工作流 superstep 结束时提交；但子工作流
# 每个 superstep 的 commit() 会把这些暂存写入一并提交，随后被 _exit_sub_memory_scope
# 的整枝还原抹掉。子工作流运行期间记录父节点的记忆变量写入（不改变提交时机），
# 退出时并入父快照一起还原；中断时并入标记里的父快照，由 checkpoint 带到下一请求。
_PARENT_WRITE_TRACKER_ATTR = "_sub_workflow_parent_write_tracker"


def _is_sub_workflow_write(node_id: str, sub_id: str) -> bool:
    """写入是否属于 sub_id（SubWorkflow 节点本身及其子工作流内的节点）。

    判据依赖框架的前缀契约：NodeSession 经 create_executable_id 按父会话
    executable_id 给节点拼前缀，子工作流图以 SubWorkflowSession（executable_id
    即 sub_id）为根编译执行，内部节点（含循环体等子图节点）的 executable_id
    均以 ``{sub_id}.`` 开头；写入 node_id 即该 executable_id。
    """
    return node_id == sub_id or node_id.startswith(f"{sub_id}.")


def _memory_scope_root(key: str) -> Optional[str]:
    """写入键所属的 memory 作用域根键，如 ``MEMORY_VARIABLE.obj.a`` → ``MEMORY_VARIABLE``。"""
    root = key.partition(".")[0].partition("[")[0]
    return root if root in SUB_WF_MEMORY_SCOPE_GLOBAL_KEYS else None


def _memory_part(data: Any) -> dict:
    """一次写入中属于 memory 作用域的部分；与记忆变量无关的键（如 has_interaction）不在其中。"""
    if not isinstance(data, dict):
        return {}
    return {
        key: value
        for key, value in data.items()
        if _memory_scope_root(key) is not None
    }


class _ParentWriteTracker:
    """记录子工作流运行期间父工作流其他节点的记忆变量写入。

    只记录、不改变提交时机：挂在共享的 global_state 对象上，每次 update_by_id 后把
    不属于本 SubWorkflow（及其子工作流内节点）的记忆变量写入按暂存顺序记下来。
    同一 global_state 上并行 / 嵌套的多个 SubWorkflow 共用一份，全部退出后卸载。
    """

    def __init__(self, global_state: InMemoryCommitState) -> None:
        self._state = global_state
        self._update_by_id = global_state.update_by_id
        self._had_instance_attr = "update_by_id" in vars(global_state)
        self.records: dict[str, list[dict]] = {}  # sub_id -> 父节点写入（按暂存顺序）
        global_state.update_by_id = self._update_by_id_tracked

    def _belongs_to_parallel(self, node_id: str, sub_id: str) -> bool:
        """写入是否属于与 sub_id 并行（既非其外层也非其内层）的其他 SubWorkflow。"""
        return any(
            _is_sub_workflow_write(node_id, other)
            for other in self.records
            if other != sub_id and not sub_id.startswith(f"{other}.")
        )

    def begin(self, sub_id: str) -> None:
        record = self.records[sub_id] = []
        # 进入子工作流前已暂存的父节点写入，同样会被子工作流的提交顺带提交
        staged = self._state.get_updates()
        for owner in staged:
            if not _is_sub_workflow_write(owner, sub_id) and not self._belongs_to_parallel(owner, sub_id):
                record.extend(part for part in map(_memory_part, staged[owner]) if part)

    def _update_by_id_tracked(self, node_id: str, data: dict):
        result = self._update_by_id(node_id, data)
        part = _memory_part(data)
        if part:
            try:
                for sub_id, record in self.records.items():
                    if (
                        not _is_sub_workflow_write(node_id, sub_id)
                        and not self._belongs_to_parallel(node_id, sub_id)
                    ):
                        record.append(deepcopy(part))
            except Exception:
                # 记录失败只影响并行分支写入的保留，不影响写入本身
                workflow_logger.debug(
                    "Failed to record parent memory write of sub-workflow",
                    exc_info=True,
                )
        return result

    def finish(self, sub_id: str) -> list[dict]:
        """结束 sub_id 的记录，返回应并入其父快照的父节点写入。"""
        return self.records.pop(sub_id, [])

    def uninstall(self) -> None:
        if self._had_instance_attr:
            self._state.update_by_id = self._update_by_id
        else:
            del self._state.update_by_id


def _track_parent_memory_writes(session: Session) -> None:
    """进入子工作流：开始记录父工作流节点的记忆变量写入（不支持的状态对象静默跳过）。"""
    try:
        global_state = get_global_state_member(session)
        sub_id = session.get_executable_id()
        if global_state is None or not sub_id:
            return
        tracker = getattr(global_state, _PARENT_WRITE_TRACKER_ATTR, None)
        if tracker is None:
            tracker = _ParentWriteTracker(global_state)
            setattr(global_state, _PARENT_WRITE_TRACKER_ATTR, tracker)
        tracker.begin(sub_id)
    except Exception:
        workflow_logger.debug(
            "Failed to track parent memory writes for sub-workflow", exc_info=True
        )


def _collect_parent_memory_writes(session: Session) -> list[dict]:
    """退出子工作流：结束记录，返回应并入父快照的父节点写入（没有记录时为空）。"""
    try:
        global_state = get_global_state_member(session)
        tracker = getattr(global_state, _PARENT_WRITE_TRACKER_ATTR, None)
        if tracker is None:
            return []
        try:
            return tracker.finish(session.get_executable_id())
        finally:
            # 最后一个 SubWorkflow 退出后必须卸载，恢复 global_state 的原始 update_by_id
            if not tracker.records:
                tracker.uninstall()
                delattr(global_state, _PARENT_WRITE_TRACKER_ATTR)
    except Exception:
        workflow_logger.debug(
            "Failed to collect parent memory writes of sub-workflow", exc_info=True
        )
        return []


def _merge_parent_memory_writes(snapshot: dict, writes: list[dict]) -> None:
    """把父工作流节点的记忆变量写入按 update_dict 语义（None 删除、dict 合并）并入父快照。"""
    for data in writes:
        for key, value in data.items():
            try:
                root = _memory_scope_root(key)
                if root is None:
                    continue
                if not isinstance(snapshot.get(root), dict):
                    if value is None:
                        continue  # 父快照里没有该作用域，无需并入删除
                    snapshot[root] = {}
                sub_key = key[len(root):].lstrip(".")
                if sub_key:
                    update_dict({sub_key: deepcopy(value)}, snapshot[root])
                else:
                    # 根键整字典写入同样按 update_dict 语义并入（dict 递归合并、None 删除），
                    # 不能整体替换，否则父快照中未被该写入触及的键会丢失
                    update_dict({root: deepcopy(value)}, snapshot)
            except Exception:
                # 单条并入失败只影响该条写入，不阻断下面的父值还原
                workflow_logger.debug(
                    "Failed to merge parent memory write %s of sub-workflow",
                    key,
                    exc_info=True,
                )

DEFAULT_SUB_WORKFLOW_TIMEOUT = 300
DEFAULT_STREAM_FRAME_TIMEOUT = 120
DEFAULT_FIRST_FRAME_TIMEOUT = 10

# 与各交互组件 session.update_state 持久化 key 保持一致（见 ir_converter 支持的组件）
QUESTIONER_STATE_KEY = "questioner_state"
FLOW_QA_STATE_KEY = "flow_qa_state"
FLOW_INPUT_STATE_KEY = "flow_input_state"

# 子工作流 stream 结束时 comp_state 兜底扫描：需 session.update_state 写入
# {key: {status, question, ...}} 且 status=user_interact 的组件 state key。
# 新增同类中断组件时，在此 tuple 追加一项即可。
CHILD_INTERRUPT_STATE_KEYS: tuple[str, ...] = (
    QUESTIONER_STATE_KEY,
    FLOW_QA_STATE_KEY,
    FLOW_INPUT_STATE_KEY,
)
from openjiuwen.core.session.utils import is_ref_path, extract_origin_key, update_dict
GLOBAL_REF_PREFIX = "MEMORY_VARIABLE."

class ExecutionStatus(str, Enum):
    """执行状态枚举"""

    START = "start"
    END = "end"
    USER_INTERACT = "user_interact"


class SubWorkflowStatusCode(Enum):
    """SubWorkflow 组件专用错误码"""

    CONFIG_VALIDATION_ERROR = (
        101160,
        "sub_workflow config validation error, reason: {error_msg}",
    )
    WORKFLOW_INSTANCE_NOT_FOUND = (
        101161,
        "sub_workflow instance not found, workflow_id: {workflow_id}",
    )
    EXECUTION_ERROR = (
        101162,
        "sub_workflow execution error, reason: {error_msg}",
    )
    STREAM_ERROR = (
        101163,
        "sub_workflow stream error, reason: {error_msg}",
    )
    EXECUTION_TIMEOUT = (
        101164,
        "sub_workflow execution timed out after {timeout}s",
    )


def build_sub_workflow_error(
    status: SubWorkflowStatusCode,
    error_msg: str = "",
    cause: Optional[Exception] = None,
    **kwargs,
) -> JiuWenBaseException:
    """构建 SubWorkflow 组件异常

    Args:
        status: 错误状态码枚举
        error_msg: 错误信息
        cause: 原始异常
        **kwargs: 额外的消息格式化参数

    Returns:
        JiuWenBaseException 实例
    """
    format_kwargs = {"error_msg": error_msg, **kwargs}
    return JiuWenBaseException(
        error_code=status.value[0],
        message=status.value[1].format(**format_kwargs),
    )


def format_pydantic_validation_error_message(error: ValidationError) -> str:
    """格式化 Pydantic 校验错误信息

    Args:
        error: Pydantic 校验错误

    Returns:
        格式化后的错误信息字符串
    """
    errors = error.errors()
    error_messages = []
    for err in errors:
        loc = ".".join(str(x) for x in err.get("loc", []))
        msg = err.get("msg", "")
        error_messages.append(f"{loc}: {msg}")
    return "; ".join(error_messages)


def sanitize_message(message: str) -> str:
    """屏蔽常见敏感字段，不区分大小写

    Args:
        message: 原始消息

    Returns:
        处理后的消息
    """
    patterns = [
        r"(secret key:\s*)(\S+)",
        r"(password:\s*)(\S+)",
        r"(access token:\s*)(\S+)",
        r"(api key:\s*)(\S+)",
    ]
    for pattern in patterns:
        message = re.sub(pattern, r"\1***", message, flags=re.IGNORECASE)
    return message


class Reference(BaseModel):
    """子工作流引用配置"""

    id: str = Field(title="子workflow对应的workflow id")
    path: str = Field(title="子workflow对应的obs中的存储路径")


class SubWorkflowConfig(BaseModel):
    """子工作流组件配置校验"""

    user_fields: dict = Field(alias="userFields", default={})
    system_fields: dict = Field(alias="systemFields")
    pre_define_fields: dict = Field(alias="preDefineFields")
    reference: Reference


@dataclass
class SubWorkflowState:
    """子工作流组件状态"""

    status: ExecutionStatus = ExecutionStatus.START


class SubWorkflow(WorkflowComponent):
    """子工作流组件

    在父工作流中嵌套执行子工作流，支持流式和非流式两种执行方式。

    Args:
        conf: 组件配置字典
    """

    def __init__(self, conf: dict, sub_workflow: Optional[Workflow] = None) -> None:
        super().__init__()
        self._conf = conf
        self._validate_config()
        self.node_state = SubWorkflowState()
        # 构造传入的子工作流（LazyWorkflow）为构建期字段；None 降级路径的
        # per-execution 实例不再缓存到本属性（见 _get_workflow_instance）。
        self._workflow_instance = sub_workflow
        self._node_id = conf.get("node_id", "")

    @staticmethod
    def _read_session_exec_state(session: Session, key: str) -> Any:
        """读 SubWorkflow 私有执行标记（session state 通道）。

        执行期状态不再落在可复用组件实例上：中断子节点 ID / 上次子工作流完成
        标记写 session state，跨请求由 checkpoint 承载、跨 session 天然隔离。
        """
        if session is None:
            return None
        try:
            getter = getattr(session, "get_state", None)
            if not callable(getter):
                return None
            return getter(key)
        except Exception:
            workflow_logger.debug(
                "Failed to read sub-workflow session state key %s", key, exc_info=True
            )
            return None

    @staticmethod
    def _write_session_exec_state(session: Session, key: str, value: Any) -> None:
        """写 SubWorkflow 私有执行标记（value 为 None 表示清空该标记）。"""
        if session is None:
            return
        try:
            updater = getattr(session, "update_state", None)
            if not callable(updater):
                return
            updater({key: value})
        except Exception:
            workflow_logger.debug(
                "Failed to write sub-workflow session state key %s", key, exc_info=True
            )

    def _read_interrupt_child_node_id(self, session: Session) -> Optional[str]:
        """读中断子节点 ID（session state 通道）。"""
        value = self._read_session_exec_state(session, SUB_WF_INTERRUPT_CHILD_KEY)
        return value if isinstance(value, str) and value else None

    def _write_interrupt_child_node_id(
        self, session: Session, node_id: Optional[str]
    ) -> None:
        """写/清空中断子节点 ID（成功完成后清空，避免污染下一执行）。"""
        self._write_session_exec_state(session, SUB_WF_INTERRUPT_CHILD_KEY, node_id)

    def _read_last_child_completed(self, session: Session) -> bool:
        """读上次子工作流是否正常完成（决定 reset_sub_outputs）。"""
        return (
            self._read_session_exec_state(session, SUB_WF_LAST_CHILD_COMPLETED_KEY)
            is True
        )

    def _write_last_child_completed(self, session: Session, value: bool) -> None:
        self._write_session_exec_state(session, SUB_WF_LAST_CHILD_COMPLETED_KEY, value)

    def _resolve_interrupt_child_node_id(self, session: Session) -> Optional[str]:
        """本次执行中断子节点 ID 的局部镜像（执行入口调用一次，参数下传）。

        读点不能每次回读 session state：`_detect_child_interrupt` 的写入只入
        comp_state._updates（staged），`get_state` 读的是已提交 `_state`，同请求内
        「首次检测到中断」后立即可见性丢失。旧实例属性模型下检测结果立即可见，
        故此处「session state（上一请求已提交）优先，其次本次检测结果」与旧行为等价。
        """
        child_node_id = self._read_interrupt_child_node_id(session)
        if child_node_id:
            return child_node_id
        detected = self._detect_child_interrupt(session)
        return detected[0] if detected else None

    @staticmethod
    def _collect_global_refs_from_schema(schema, inputs, result, global_var_names):
        """Recursively collect ${global.xxx} references from nested input_schema."""
        if not isinstance(schema, dict) or not isinstance(inputs, dict):
            return
        for key, schema_value in schema.items():
            if isinstance(schema_value, str) and is_ref_path(schema_value):
                origin_key = extract_origin_key(schema_value)
                if origin_key.startswith(GLOBAL_REF_PREFIX):
                    var_name = origin_key[len(GLOBAL_REF_PREFIX):]
                    result[var_name] = inputs.get(key)
                    global_var_names.append(var_name)
            elif isinstance(schema_value, dict):
                nested_inputs = inputs.get(key, {})
                if not isinstance(nested_inputs, dict):
                    nested_inputs = {}
                SubWorkflow._collect_global_refs_from_schema(
                    schema_value, nested_inputs, result, global_var_names,
                )

    def _collect_global_vars(
        self, inputs: Input, session: Session
    ) -> tuple[Optional[dict], Optional[list]]:
        """从 inputs 中提取全局变量值，用于调试信息记录。支持嵌套 input_schema。

        Returns:
            tuple[Optional[dict], Optional[list]]: (全局变量值, 变量名列表)。
            变量名由静态 schema 决定，随返回值经调用方局部变量传递给
            ``_collect_updated_memory``，不再落在可复用实例上。
        """
        if not isinstance(session, Session):
            return None, None
        node_config = session.get_node_config()
        if not node_config or not node_config.io_configs:
            return None, None
        input_schema = node_config.io_configs.inputs_schema
        if not isinstance(input_schema, dict):
            return None, None
        if not isinstance(inputs, dict):
            return None, None

        result = {}
        global_var_names = []
        self._collect_global_refs_from_schema(input_schema, inputs, result, global_var_names)

        return (
            result if result else None,
            global_var_names if global_var_names else None,
        )

    def _collect_updated_memory(
        self, session: Session, global_var_names: Optional[list]
    ) -> dict | None:
        if not global_var_names:
            return None

        updated_memory = {}
        for var_name in global_var_names:
            val = session.get_global_state(f"{GLOBAL_REF_PREFIX}{var_name}")
            if val is None:
                val = session.get_global_state(var_name)
            updated_memory[var_name] = val
        return updated_memory

    def _read_memory_scope(self, session: Session) -> Optional[dict]:
        """读取 checkpoint 中保存的父 memory 作用域快照。"""
        scope = self._read_session_exec_state(session, SUB_WF_MEMORY_SCOPE_KEY)
        return scope if isinstance(scope, dict) else None

    def _snapshot_memory_scope(self, session: Session) -> dict:
        """快照父工作流 memory 作用域（深拷贝，避免后续共享池修改污染快照）。"""
        snapshot = {}
        for key in SUB_WF_MEMORY_SCOPE_GLOBAL_KEYS:
            try:
                snapshot[key] = deepcopy(session.get_global_state(key))
            except Exception:
                workflow_logger.debug(
                    "Failed to snapshot sub-workflow memory scope key %s",
                    key,
                    exc_info=True,
                )
                snapshot[key] = None
        return snapshot

    def _enter_sub_memory_scope(
        self, session: Session, is_resume: bool
    ) -> Optional[dict]:
        """进入子工作流前建立 memory 作用域，返回用于还原的父快照。

        新执行：快照父工作流当前值并写入 session state（由 checkpoint 承载）；
        恢复请求：复用上次中断时保存的快照，避免把子工作流写入共享池的值
        误当成父值。全新执行会覆盖可能残留的旧标记，防止上一轮中断残留
        把新执行误导向恢复路径。

        逃生开关关闭时返回 None：不快照、不写标记，由 _exit_sub_memory_scope
        一并跳过还原，退回共享池语义。
        """
        if not _MEMORY_ISOLATION_ENABLED:
            return None
        if is_resume:
            saved = self._read_memory_scope(session)
            if saved is not None:
                _track_parent_memory_writes(session)
                return saved
        snapshot = self._snapshot_memory_scope(session)
        self._write_session_exec_state(session, SUB_WF_MEMORY_SCOPE_KEY, snapshot)
        _track_parent_memory_writes(session)
        return snapshot

    def _exit_sub_memory_scope(
        self,
        session: Session,
        snapshot: Optional[dict],
        updated_memory: Optional[dict],
    ) -> None:
        """还原父 memory 作用域，并按 SubWorkflow 映射写回子工作流最终值。

        openjiuwen 的 update_dict 对两个 dict 是 merge 语义，直接写回快照无法
        删除子工作流新增的键（含 object 变量内部的嵌套键）。因此先删除整棵
        作用域子树、再写回父快照；删除与写入作为同一节点的 staged update，
        commit 时按提交顺序生效，得到精确替换语义。

        映射变量（SubWorkflow 节点 memory 映射声明的父变量）在恢复后重放，
        保持"子最终值回写父"的既有语义；未映射的同名变量恢复父值，子独有
        变量随子树删除，实现与旧框架一致的默认隔离。

        逃生开关关闭或快照为 None（进入时已跳过）时直接返回，不做任何还原。
        """
        if not _MEMORY_ISOLATION_ENABLED or snapshot is None:
            return
        try:
            # 父工作流并行分支在子工作流运行期间的记忆变量写入并入父快照，
            # 随下面的还原一起保留（否则会被整枝还原抹掉）
            _merge_parent_memory_writes(
                snapshot, _collect_parent_memory_writes(session)
            )
            session.update_global_state(
                {key: None for key in SUB_WF_MEMORY_SCOPE_GLOBAL_KEYS}
            )
            restored = {
                key: deepcopy(snapshot[key])
                for key in SUB_WF_MEMORY_SCOPE_GLOBAL_KEYS
                if snapshot.get(key) is not None
            }
            if restored:
                session.update_global_state(restored)
            if updated_memory:
                session.update_global_state(
                    {
                        f"{GLOBAL_REF_PREFIX}{var_name}": deepcopy(value)
                        for var_name, value in updated_memory.items()
                    }
                )
            # 清空标记并立即提交：父后续节点与 checkpoint 需要看到恢复后的值
            self._write_session_exec_state(session, SUB_WF_MEMORY_SCOPE_KEY, None)
            inner_session = getattr(session, "_inner", None)
            if inner_session is not None:
                inner_session.state().commit()
        except Exception as exc:
            workflow_logger.warning(
                f"Failed to restore sub-workflow memory scope: {exc}",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id},
            )

    def _release_sub_memory_scope(self, session: Session, snapshot: Optional[dict]) -> None:
        """中断 / 超时 / 提前退出：结束写入记录，父节点的记忆变量写入并入标记里的父快照。"""
        if snapshot is None:
            return
        writes = _collect_parent_memory_writes(session)
        if not writes:
            return
        try:
            _merge_parent_memory_writes(snapshot, writes)
            # update_state 走 update_dict 递归合并语义（只覆盖出现的键，不删除旧
            # 标记里多余的键）。并行分支的删除写入（键置 None 或根键整删）在新快照
            # 中表现为键消失，直接合并会被旧标记里的旧值复活。先清空旧标记再写回，
            # 两次 staged 写按序生效，得到精确替换语义。
            self._write_session_exec_state(session, SUB_WF_MEMORY_SCOPE_KEY, None)
            self._write_session_exec_state(session, SUB_WF_MEMORY_SCOPE_KEY, snapshot)
            # 立即提交本节点的 session state：中断退出后没有再提交的机会，
            # 更新后的标记要随 checkpoint 带到下一请求
            inner_session = getattr(session, "_inner", None)
            if inner_session is not None:
                inner_session.state().commit_cmp()
        except Exception as exc:
            workflow_logger.warning(
                f"Failed to keep parent memory writes for sub-workflow resume: {exc}",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id},
            )

    def _validate_config(self):
        """使用 Pydantic 校验配置"""
        try:
            SubWorkflowConfig.model_validate(self._conf)
        except ValidationError as exc:
            raise build_sub_workflow_error(
                SubWorkflowStatusCode.CONFIG_VALIDATION_ERROR,
                error_msg=str(type(exc).__name__),
            ) from exc

    def _get_timeout(self, session: Session) -> int:
        """获取子工作流执行超时时间（秒）"""
        timeout = session.get_env(WORKFLOW_EXECUTE_TIMEOUT) if session else None
        if timeout and timeout > 0:
            return timeout
        return DEFAULT_FIRST_FRAME_TIMEOUT

    def _get_frame_timeout(self, session: Session) -> int:
        """获取流式帧超时时间（秒）"""
        timeout = session.get_env(WORKFLOW_STREAM_FRAME_TIMEOUT) if session else None
        return timeout if (timeout and timeout > 0) else DEFAULT_STREAM_FRAME_TIMEOUT

    def _get_first_frame_timeout(self, session: Session) -> int:
        """获取首帧超时时间（秒）。

        必须小于父工作流 _execute_with_timeout 的超时（默认 60s），
        否则父级 timeout 会先取消整个后台任务，本组件的 graceful handler 没机会运行。
        使用固定短超时：如果首帧 10s 内未到达，说明子工作流可能是交互式的。
        """
        return DEFAULT_FIRST_FRAME_TIMEOUT

    @staticmethod
    def _status_value(status: Any) -> str:
        if status is None:
            return ""
        if isinstance(status, Enum):
            return str(status.value)
        return str(status)

    def _extract_interact_prompt(self, node_state: dict) -> str:
        for key in (*CHILD_INTERRUPT_STATE_KEYS, "question"):
            q_state = node_state.get(key)
            if isinstance(q_state, dict):
                prompt = q_state.get("question") or ""
                if prompt:
                    return prompt
            elif isinstance(q_state, str) and q_state:
                return q_state
        return ""

    def _match_interrupt_in_node_state(
        self, node_id: str, node_state: dict
    ) -> Optional[tuple[str, str]]:
        user_interact = ExecutionStatus.USER_INTERACT.value
        if self._status_value(node_state.get("status")) == user_interact:
            return node_id, self._extract_interact_prompt(node_state)

        for state_key in CHILD_INTERRUPT_STATE_KEYS:
            comp_state = node_state.get(state_key)
            if (
                isinstance(comp_state, dict)
                and self._status_value(comp_state.get("status")) == user_interact
            ):
                return node_id, comp_state.get("question") or ""

        return None

    def _find_interrupt_in_state_tree(
        self, state_root: Any
    ) -> Optional[tuple[str, str]]:
        """在 comp_state 嵌套树中查找 CHILD_INTERRUPT_STATE_KEYS 对应的 USER_INTERACT 状态。"""
        if not isinstance(state_root, dict):
            return None

        for key, value in state_root.items():
            if not isinstance(value, dict):
                continue
            matched = self._match_interrupt_in_node_state(key, value)
            if matched:
                return matched
            nested = self._find_interrupt_in_state_tree(value)
            if nested:
                return nested
        return None

    def _find_interactive_input_in_state_tree(
        self, state_root: Any, target_node_id: Optional[str] = None
    ) -> Optional[tuple[str, Any]]:
        """在 comp_state 嵌套树中递归查找 __interactive_input__ 的值。

        多层嵌套子工作流中断恢复时，父级将用户回复路由给目标 node_id，
        pregel 把 InteractiveInput 写入「某层作用域 -> 目标 node_id ->
        __interactive_input__」的嵌套路径下，而非平铺在 comp_state 顶层。
        session.get_state(f"{node_id}.{INTERACTIVE_INPUT}") 只在顶层精确查找，
        无法穿透嵌套，故需递归扫描。

        当提供 target_node_id 时，仅精确匹配该节点下的 __interactive_input__，
        避免在存在多个中断点时取到非目标节点的回复；未提供时无差别扫描兜底。

        Returns:
            Optional[tuple[str, Any]]: (所在 node_id, 原始值) 或 None
        """
        if not isinstance(state_root, dict):
            return None

        target_state = state_root.get(target_node_id)
        if isinstance(target_state, dict) and INTERACTIVE_INPUT in target_state:
            return target_node_id, target_state[INTERACTIVE_INPUT]
        for value in state_root.values():
            if not isinstance(value, dict):
                continue
            nested = self._find_interactive_input_in_state_tree(
                value, target_node_id
            )
            if nested:
                return nested
        return None

    def _session_has_interactive_input(self, session: Session) -> bool:
        """父工作流以 InteractiveInput 恢复时，checkpoint 会写入 INTERACTIVE_INPUT。"""
        return self._extract_parent_resume_query(session) is not None

    @staticmethod
    def _normalize_interactive_input_value(value: Any) -> Optional[str]:
        """将 INTERACTIVE_INPUT 的存储值规范化为字符串。"""
        if value is None:
            return None
        if isinstance(value, list):
            if not value:
                return None
            last = value[-1]
            if last is None:
                return None
            content = getattr(last, "content", last)
            if isinstance(content, str):
                return content
            if content is not None and isinstance(content, (int, float, bool)):
                return str(content)
            return None
        if isinstance(value, str):
            return value
        if isinstance(value, (int, float, bool)):
            return str(value)
        return None

    def _read_workflow_interactive_input(self, session: Session) -> Optional[str]:
        """从 session 状态读取父工作流 workflow_state 中的 INTERACTIVE_INPUT。"""
        accessors = []
        inner_session = getattr(session, "_inner", None)
        if inner_session is not None and hasattr(inner_session, "state"):
            accessors.append(inner_session.state())
        try:
            workflow_state = get_state_info(session, "workflow_state")
            if isinstance(workflow_state, dict):
                # dump 兜底：部分 Session 包装层不暴露 get_workflow_state
                wf = workflow_state.get("workflow", {})
                if isinstance(wf, dict):
                    normalized = self._normalize_interactive_input_value(
                        wf.get(INTERACTIVE_INPUT)
                    )
                    if normalized is not None:
                        return normalized
        except Exception:
            workflow_logger.debug(
                "Failed to extract interactive input from session dump", exc_info=True
            )

        for state in accessors:
            try:
                getter = getattr(state, "get_workflow_state", None)
                if getter is None:
                    continue
                normalized = self._normalize_interactive_input_value(
                    getter(INTERACTIVE_INPUT)
                )
                if normalized is not None:
                    return normalized
            except Exception:
                workflow_logger.debug(
                    "Failed to get workflow_state from accessor", exc_info=True
                )
                continue
        return None

    def _extract_parent_resume_query(
        self, session: Session, child_node_id: Optional[str] = None
    ) -> Optional[str]:
        """提取父工作流恢复时本次用户输入，优先于 Start 节点 checkpoint 中的 query。

        Args:
            child_node_id: 本次执行的中断子节点 ID 局部镜像（执行入口解析后下传）。
                为 None 时回退读 session state（兼容直接调用）。
        """
        workflow_query = self._read_workflow_interactive_input(session)
        if workflow_query is not None:
            return workflow_query

        # 中断子节点 ID：优先用下传的局部镜像（同请求内首次检测结果对 staged 写不可见）
        if child_node_id is None:
            child_node_id = self._read_interrupt_child_node_id(session)
        if child_node_id:
            messages = (
                session.get_state(
                    f"{child_node_id}.{INTERACTIVE_INPUT}"
                )
                or []
            )
            child_value = self._normalize_interactive_input_value(messages)
            if child_value is not None:
                return child_value

        # 多层嵌套兜底：父级把回复路由给目标 node_id，pregel 写入
        # comp_state[顶层作用域][目标node_id][__interactive_input__] 嵌套路径，
        # 点分查找无法穿透，递归扫描 comp_state 树取值。
        _comp_state = get_state_info(session, "comp_state")
        if _comp_state and child_node_id:
            found = self._find_interactive_input_in_state_tree(
                _comp_state, child_node_id
            )
            if found is not None:
                found_node_id, found_raw = found
                nested_value = self._normalize_interactive_input_value(found_raw)
                if nested_value is not None:
                    return nested_value
        return None

    def _extract_from_interactive_input(self, inputs: InteractiveInput) -> Optional[str]:
        """从 InteractiveInput 中提取用户最新输入作为兜底。

        当 _extract_parent_resume_query 的三层查找全部失败时，
        尝试直接从传入的 InteractiveInput 中获取用户回复，
        避免回退到 Start 节点 checkpoint 中的陈旧 query。

        Args:
            inputs: InteractiveInput 实例

        Returns:
            Optional[str]: 提取到的用户输入，未找到则返回 None
        """
        if not isinstance(inputs, InteractiveInput):
            return None
        # 优先从 user_inputs 中取最新值
        if inputs.user_inputs:
            last_key = list(inputs.user_inputs.keys())[-1]
            val = inputs.user_inputs[last_key]
            if val:
                return str(val)
        # 其次从 raw_inputs 中取
        if inputs.raw_inputs:
            return str(inputs.raw_inputs)
        return None

    def _should_resume_child_workflow(self, session: Session) -> bool:
        """是否应向子工作流传递 InteractiveInput 以恢复 checkpoint。

        判定全部来自 session 通道（组件实例不承载跨执行状态，复用实例下
        上一执行的残留不得影响本次判定）：子交互组件仍处于 USER_INTERACT /
        父工作流中断标记 / 本次请求携带 InteractiveInput。
        """
        if self._detect_child_interrupt(session):
            return True
        inner_session = getattr(session, "_inner", None)
        if self._is_parent_workflow_interrupted(inner_session):
            return True
        return self._session_has_interactive_input(session)

    async def _prepare_child_inputs(
        self,
        inputs: Input,
        session: Session,
        context: ModelContext,
        *,
        for_stream: bool,
        params: Optional[dict] = None,
        interrupt_child_node_id: Optional[str] = None,
    ) -> Any:
        """构建子工作流输入：恢复场景使用 InteractiveInput，否则使用普通 dict。

        Args:
            params: ``_build_invoke_params`` 的结果；调用方以局部变量传入，便于
                query 在本次执行内传递（不再经组件实例属性）。
            interrupt_child_node_id: 本次执行中断子节点 ID 局部镜像（执行入口
                经 ``_resolve_interrupt_child_node_id`` 解析后下传）。
        """
        is_resume = self._should_resume_child_workflow(session)
        if params is None:
            params = await self._build_invoke_params(
                inputs, session, context,
                interrupt_child_node_id=interrupt_child_node_id,
            )
        if is_resume:
            resume_query = self._extract_parent_resume_query(
                session, interrupt_child_node_id
            )
            if resume_query is None:
                # 兜底：尝试从 inputs（InteractiveInput）中直接提取用户最新输入，
                # 避免回退到 Start 节点 checkpoint 中的陈旧 query。
                resume_query = self._extract_from_interactive_input(inputs)
            if resume_query is None:
                # 所有提取方式均失败，回退到 Start 节点 checkpoint 中的 query。
                # 嵌套子工作流场景下该值通常是上一轮的陈旧输入。
                workflow_logger.warning(
                    "SubWorkflow resume: failed to extract user reply for child %s, "
                    "falling back to Start-node query=%r (may be stale)",
                    interrupt_child_node_id,
                    params.get("query"),
                )
            query = resume_query if resume_query is not None else params["query"]
            return self._build_child_interactive_input(query)
        memory_fields = inputs.get("memory", {})
        if not isinstance(memory_fields, dict):
            memory_fields = {}
        child_inputs = {
            **memory_fields,
            **inputs.get(USER_FIELDS, {}),
            "query": params["query"],
            "global_variables": params["global_variables"],
            "conversation_history": params["conversation_history"],
            "_REQUEST": params["global_variables"],
        }
        return child_inputs

    def _detect_child_interrupt(
        self, session: Session, pending_interact_prompt: str = ""
    ) -> Optional[tuple[str, str]]:
        """从 session 状态检测子工作流内交互组件是否处于 USER_INTERACT。

        子工作流 stream(is_sub=True) 的中断信号会写入父 StreamEmitter，但不会出现在
        子 stream 迭代器中；需要通过 comp_state 中 CHILD_INTERRUPT_STATE_KEYS 兜底识别。

        命中的子节点 ID 写入 session state（本次执行内为局部变量镜像，下一请求
        恢复时仍从 session state 可见），不再落在组件实例上。
        """
        if pending_interact_prompt:
            return (
                self._read_interrupt_child_node_id(session)
                or session.get_component_id(),
                pending_interact_prompt,
            )

        comp_state = get_state_info(session, "comp_state")
        if comp_state:
            found = self._find_interrupt_in_state_tree(comp_state)
            if found:
                self._write_interrupt_child_node_id(session, found[0])
                return found

        sub_session_state = session.get_state() or {}
        if isinstance(sub_session_state, dict):
            matched = self._match_interrupt_in_node_state(
                session.get_component_id(), sub_session_state
            )
            if matched:
                self._write_interrupt_child_node_id(session, matched[0])
                return matched
            for node_id, node_state in sub_session_state.items():
                if not isinstance(node_state, dict):
                    continue
                matched = self._match_interrupt_in_node_state(node_id, node_state)
                if matched:
                    self._write_interrupt_child_node_id(session, matched[0])
                    return matched

        return None

    @staticmethod
    def _is_parent_workflow_interrupted(inner_session: Any) -> bool:
        if inner_session is None:
            return False
        try:
            workflow_state = get_state_info(inner_session, "workflow_state")
            if not isinstance(workflow_state, dict):
                return False
            return workflow_state.get("workflow", {}).get("__interrupted") is True
        except Exception:
            return False

    @staticmethod
    def _payload_dict_from_chunk(chunk: OutputSchema) -> dict:
        payload = chunk.payload
        if isinstance(payload, dict):
            return payload
        if hasattr(payload, "model_dump"):
            return payload.model_dump()
        if hasattr(payload, "id") or hasattr(payload, "value"):
            return {
                "id": getattr(payload, "id", None),
                "value": getattr(payload, "value", None),
            }
        return {}

    def _find_interaction_chunk_in_child_result(
        self, result: dict
    ) -> Optional[OutputSchema]:
        chunk = _interrupt_output_schema(result)
        if chunk is not None:
            return chunk
        stream = result.get("stream")
        if isinstance(stream, list):
            for item in reversed(stream):
                if isinstance(item, OutputSchema) and item.type == INTERACTION:
                    return item
        return None

    def _parse_normal_child_invoke_result(self, result: dict) -> tuple[str, dict]:
        response_content = result.get("answer", "") or ""
        user_fields = result.get("user_fields") or {}
        stream = result.get("stream")
        if not isinstance(stream, list) or not stream:
            return response_content, user_fields

        last = stream[-1]
        if isinstance(last, OutputSchema):
            if last.type == INTERACTION:
                return response_content, user_fields
            payload = self._payload_dict_from_chunk(last)
            response_content = (
                response_content
                or payload.get("answer", "")
                or payload.get("result", "")
            )
            user_fields = (
                user_fields
                or payload.get("userFields", {})
                or payload.get("user_fields", {})
            )
        elif isinstance(last, dict):
            response_content = response_content or last.get("answer", "")
            user_fields = (
                user_fields or last.get("userFields", {}) or last.get("user_fields", {})
            )
        return response_content, user_fields

    async def _raise_user_interact_from_chunk(
        self, session: Session, chunk: OutputSchema
    ) -> None:
        payload = chunk.payload
        child_node_id = None
        if hasattr(payload, "id"):
            child_node_id = payload.id
        elif isinstance(payload, dict):
            child_node_id = payload.get("id")
        if child_node_id:
            self._write_interrupt_child_node_id(session, child_node_id)
        await session.interact(self._resolve_interact_value(payload))

    @staticmethod
    def _resolve_interact_value(payload: Any) -> Any:
        """从 INTERACTION payload 提取传给 session.interact 的 value。"""
        if payload is None:
            return ""
        if isinstance(payload, str):
            return payload
        if isinstance(payload, dict):
            return payload.get("value") or payload.get("prompt") or payload
        if hasattr(payload, "value") and getattr(payload, "value", None) is not None:
            return payload.value
        return payload

    def _resolve_interact_prompt(
        self,
        session: Session,
        final_res: str,
        inner_session: Any,
        pending_interact_prompt: str = "",
    ) -> str:
        if pending_interact_prompt:
            return pending_interact_prompt
        if final_res:
            return final_res
        detected = self._detect_child_interrupt(session, pending_interact_prompt)
        if detected:
            return detected[1]
        if self._is_parent_workflow_interrupted(inner_session):
            return final_res
        return final_res

    async def _emit_sub_workflow_user_interact(
        self,
        session: Session,
        inner_session: Any,
        final_res: str,
        final_val: dict,
        *,
        log_reason: str,
        pending_interact_prompt: str = "",
    ) -> AsyncIterator[Output]:
        """统一处理子工作流用户交互中断：更新状态、yield 摘要并触发父级 interact。"""
        workflow_logger.info(
            "SubWorkflow detected child user interact",
            event_type=LogEventType.WORKFLOW_COMPONENT_END,
            component_type_str="SubWorkflow",
            metadata={
                "node_id": self._node_id,
                "child_node_id": self._read_interrupt_child_node_id(session),
                "reason": log_reason,
            },
        )
        set_stream_final_output({
            "responseContent": final_res,
            USER_FIELDS: final_val,
        })
        if inner_session:
            inner_session.state().update_and_commit_workflow_state(
                {"__interrupted": True}
            )
        interact_prompt = self._resolve_interact_prompt(
            session, final_res, inner_session, pending_interact_prompt
        )
        yield {
            "responseContent": final_res,
            USER_FIELDS: final_val,
        }
        await session.interact(interact_prompt or final_res)

    def reset(self) -> bool:
        """重置组件状态

        Returns:
            bool: 重置成功返回 True
        """
        self.node_state.status = ExecutionStatus.START
        return True

    def get_state(self) -> SubWorkflowState:
        """获取当前状态

        Returns:
            SubWorkflowState: 当前状态
        """
        return self.node_state

    def load_state(self, state: SubWorkflowState):
        """从外部加载状态

        Args:
            state: 要加载的状态
        """
        self.node_state = deepcopy(state)

    def should_interrupt(self) -> bool:
        """检查是否需要中断

        Returns:
            bool: 需要中断返回 True
        """
        return self.node_state.status == ExecutionStatus.USER_INTERACT

    def error_to_output(self):
        """异常时设置状态为 END"""
        self.node_state.status = ExecutionStatus.END

    async def _get_workflow_instance(self, session: Session):
        """获取子工作流实例

        构造传入（LazyWorkflow）为构建期字段，直接复用；None 降级路径每次从
        session global_state 取 per-execution 实例并**不写回组件实例**——否则
        复用组件会把某次执行的子工作流实例缓存到共享属性上（跨 session 串台）。

        Args:
            session: 工作流会话

        Returns:
            Workflow: 子工作流实例

        Raises:
            JiuWenBaseException: 未找到子工作流实例时抛出
        """
        if self._workflow_instance:
            return self._workflow_instance

        workflow_instance_dict = session.get_global_state(WORKFLOW_INSTANCE_DICT) or {}
        workflow_id = self._conf.get("reference", {}).get("id", "")
        workflow_instance = workflow_instance_dict.get(self._node_id)

        if not workflow_instance:
            workflow_logger.error(
                "Failed to get sub workflow instance",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
                metadata={"workflow_id": workflow_id, "node_id": self._node_id},
            )
            raise build_sub_workflow_error(
                SubWorkflowStatusCode.WORKFLOW_INSTANCE_NOT_FOUND,
                workflow_id=workflow_id,
            )

        return workflow_instance

    async def _build_invoke_params(
        self,
        inputs: dict,
        session: Session,
        context: ModelContext,
        interrupt_child_node_id: Optional[str] = None,
    ) -> dict:
        """构建子工作流调用参数，并将 query 作为用户消息写入对话历史。

        在调用子工作流前，将当前 query 以 UserMessage 形式追加到 context 中，
        使子工作流内各组件（如 LLM）通过 context.get_messages() 即可获取完整对话历史。
        同时将对话历史序列化后放入返回的 params，便于子工作流通过 inputs 显式获取。

        Args:
            inputs: 输入数据
            session: 工作流会话
            context: 模型上下文
            interrupt_child_node_id: 本次执行中断子节点 ID 局部镜像；None 时
                回退读 session state（兼容直接调用）

        Returns:
            dict: 调用参数，包含 query、global_variables、conversation_history
        """
        system_fields = inputs.get(SYSTEM_FIELDS, {})
        user_fields = inputs.get(USER_FIELDS, {})
        memory_fields = inputs.get("memory", {})
        if not isinstance(memory_fields, dict):
            memory_fields = {}

        query = system_fields.get("query", "")
        if interrupt_child_node_id is None:
            interrupt_child_node_id = self._read_interrupt_child_node_id(session)
        if interrupt_child_node_id:
            resume_query = self._extract_parent_resume_query(
                session, interrupt_child_node_id
            )
            if resume_query is not None:
                query = resume_query

        global_variables = dict(get_workflow_param(session, GLOBAL_VARIABLES) or {})
        user_id = global_variables.get("userId", "")

        global_variables.update(memory_fields)
        global_variables.update(user_fields)
        global_variables["userId"] = user_id

        if context and query:
            user_msg = UserMessage(content=query)
            await context.add_messages(user_msg)

            all_messages = context.get_messages()
            conversation_history = [msg.model_dump() for msg in all_messages]
        else:
            conversation_history = []

        # query 经返回值携带，调用方以局部变量传递（不再写组件实例属性）
        return {
            "query": query,
            "global_variables": global_variables,
            "conversation_history": conversation_history,
        }

    def _build_child_interactive_input(self, user_response: str) -> InteractiveInput:
        """根据恢复状态构建子工作流的 InteractiveInput

        当 SubWorkflow 因子工作流中断而恢复执行时，需要将用户的响应
        包装为 InteractiveInput 传给子工作流，使其 checkpointer 能正确恢复。

        始终使用 raw_inputs 路由，原因如下：

        user_inputs 路由在 SubWorkflow 场景下不可用：
        _process_interactive_inputs 通过 NodeSession(session, node_id) 将
        user_inputs 写入 comp_state，而 NodeSession 构造时
        create_parent_id(session) 在 session 为 SubWorkflowSession 时
        返回 session.executable_id()（即 SubWorkflow 节点的 executable_id），
        导致 state key 被再拼一层 SubWorkflow 前缀。子工作流内部节点的
        executable_id 本身已带该前缀（完整路径，循环内节点还多一层循环节点
        路径，如 {sub_id}.{loop_id}.{node_id}），前缀层级对不上使得 comp_state
        的 key 无法匹配，user_inputs 路由在 SubWorkflow 场景下本质上是不可用的。

        raw_inputs 路由的安全性：
        raw_inputs 写入 workflow_state（全局共享），QA 节点通过
        WorkflowInteraction.__init__ → get_workflow_state(INTERACTIVE_INPUT)
        读取，不依赖 executable_id 匹配。子工作流一次只有一个节点
        处于 USER_INTERACT（pregel 引擎保证），因此 raw_inputs 广播
        不会导致误投递。

        Args:
            user_response: 用户响应内容

        Returns:
            InteractiveInput: 子工作流恢复所需的交互输入
        """
        return InteractiveInput(raw_inputs=user_response)

    async def invoke(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """非流式执行子工作流

        Args:
            inputs: 输入数据
            session: 工作流会话
            context: 模型上下文

        Returns:
            Output: 输出数据
        """
        workflow_logger.info(
            "SubWorkflow invoke started",
            event_type=LogEventType.WORKFLOW_COMPONENT_START,
            component_type_str="SubWorkflow",
            metadata={"node_id": self._node_id},
        )

        # 执行入口复位末帧通道：上一执行的末帧不得串到本执行
        set_stream_final_output(None)

        workflow_instance = await self._get_workflow_instance(session)
        # 中断子节点 ID 局部镜像：同请求内首次检测结果对 staged 写不可见，须下传
        interrupt_child_node_id = self._resolve_interrupt_child_node_id(session)
        params = await self._build_invoke_params(
            inputs, session, context,
            interrupt_child_node_id=interrupt_child_node_id,
        )
        child_inputs = await self._prepare_child_inputs(
            inputs,
            session,
            context,
            for_stream=False,
            params=params,
            interrupt_child_node_id=interrupt_child_node_id,
        )
        # 记录传入的全局变量值（调试信息）
        global_vars, global_var_names = self._collect_global_vars(inputs, session)
        if global_vars:
            await session.trace(data={"memory": global_vars})
        # 进入子工作流前：父子 _REQUEST 隔离，避免父值覆盖子 Start 的输入
        parent_request_snapshot = self._enter_sub_request_scope(session, child_inputs)
        # 父子 memory 作用域隔离：快照父 MEMORY_VARIABLE 等共享全局键
        memory_scope_snapshot = self._enter_sub_memory_scope(
            session, self._should_resume_child_workflow(session)
        )
        scope_active = True
        try:
            invoke_timeout = self._get_timeout(session)
            result = await asyncio.wait_for(
                workflow_instance.invoke(
                    inputs=child_inputs,
                    session=session,
                    context=context,
                    is_sub=True,
                    reset_sub_outputs=self._read_last_child_completed(session),
                ),
                timeout=invoke_timeout,
            )

            # 子工作流正常返回：还原父 _REQUEST 并选择性同步子的修改
            self._exit_sub_request_scope(session, parent_request_snapshot)
            scope_active = False
            # 获取更新后的全局变量值。必须在还原 memory 作用域之前采集：
            # 还原会恢复父值并删除子工作流写入的键
            updated_memory = self._collect_updated_memory(session, global_var_names)

            if isinstance(result, dict):
                if "error_code" in result and "error_message" in result:
                    raise build_sub_workflow_error(
                        SubWorkflowStatusCode.EXECUTION_ERROR,
                        error_msg=result.get("error_message", "Unknown error"),
                    )
                interaction_chunk = self._find_interaction_chunk_in_child_result(result)
                if interaction_chunk is not None:
                    await self._raise_user_interact_from_chunk(
                        session, interaction_chunk
                    )
                response_content, user_fields = self._parse_normal_child_invoke_result(
                    result
                )
            else:
                response_content = str(result)
                user_fields = {}

            # 子工作流正常结束：还原父 memory 作用域，并把映射变量写回父
            self._exit_sub_memory_scope(
                session, memory_scope_snapshot, updated_memory
            )

            # 成功完成：清空上一轮中断标记 + 记录完成标记（session state 通道）
            self._write_last_child_completed(session, True)
            self._write_interrupt_child_node_id(session, None)

            workflow_logger.info(
                "SubWorkflow invoke completed",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id},
            )
            set_stream_final_output({
                "responseContent": response_content,
                USER_FIELDS: user_fields,
            })
            return {
                "responseContent": response_content,
                USER_FIELDS: user_fields,
                "memory": updated_memory,
            }

        except asyncio.TimeoutError:
            self._write_last_child_completed(session, False)
            workflow_logger.info(
                "SubWorkflow stream timed out, likely interactive sub-workflow",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id, "timeout": invoke_timeout},
            )
            interrupt_child_node_id = None
            sub_session_state = session.get_state() or {}
            for key, value in sub_session_state.items():
                for k, v in value.items():
                    status = v.get("status")
                    if status.value == ExecutionStatus.USER_INTERACT.value:
                        interrupt_child_node_id = key
                        break
                if interrupt_child_node_id:
                    break
            if interrupt_child_node_id:
                self._write_interrupt_child_node_id(session, interrupt_child_node_id)
            await session.interact(child_inputs.get("query", ""))
        except JiuWenBaseException:
            self._write_last_child_completed(session, False)
            # 非中断失败：还原父 memory 作用域，避免子工作流半途值残留
            self._exit_sub_memory_scope(session, memory_scope_snapshot, None)
            raise
        except GraphInterrupt:
            # 交互中断：保留 memory 作用域与快照标记，等下一请求恢复后统一还原
            self._write_last_child_completed(session, False)
            partial_state = get_stream_final_output() or {}
            await self._trace_interrupt_marker(
                session,
                partial_state.get("responseContent", ""),
                partial_state.get(USER_FIELDS, {}),
            )
            raise
        except Exception as exc:
            self._write_last_child_completed(session, False)
            self._exit_sub_memory_scope(session, memory_scope_snapshot, None)
            workflow_logger.error(
                "SubWorkflow invoke error",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id, "error": str(exc)},
            )
            raise build_sub_workflow_error(
                SubWorkflowStatusCode.EXECUTION_ERROR,
                error_msg=str(type(exc).__name__),
                cause=exc,
            ) from exc
        finally:
            # 子工作流异常 / 中断退出时也要还原父 _REQUEST，否则后续父节点读到的
            # 是子工作流的 _request，会导致变量解析错误
            if scope_active:
                self._exit_sub_request_scope(session, parent_request_snapshot)
                scope_active = False
            # 中断 / 超时 / 提前退出：结束父节点写入记录（正常退出时已结束，此处为空操作）
            self._release_sub_memory_scope(session, memory_scope_snapshot)

    async def stream(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> AsyncIterator[Output]:
        """流式执行子工作流

        Args:
            inputs: 输入数据
            session: 工作流会话
            context: 模型上下文

        Yields:
            Output: 流式输出数据
        """
        workflow_logger.info(
            "SubWorkflow stream started",
            event_type=LogEventType.WORKFLOW_COMPONENT_START,
            component_type_str="SubWorkflow",
            metadata={"node_id": self._node_id},
        )

        # 执行入口复位末帧通道：上一执行的末帧不得串到本执行
        set_stream_final_output(None)

        inner_session = getattr(session, "_inner", None)
        is_child_resume = self._should_resume_child_workflow(session)
        # 仅全新执行时清除中断标记；恢复场景需保留 checkpoint 关联状态
        if not is_child_resume and inner_session:
            inner_session.state().update_and_commit_workflow_state(
                {"__interrupted": False}
            )

        workflow_instance = await self._get_workflow_instance(session)
        # 中断子节点 ID 局部镜像：同请求内首次检测结果对 staged 写不可见，须下传
        interrupt_child_node_id = self._resolve_interrupt_child_node_id(session)
        params = await self._build_invoke_params(
            inputs, session, context,
            interrupt_child_node_id=interrupt_child_node_id,
        )
        child_inputs = await self._prepare_child_inputs(
            inputs,
            session,
            context,
            for_stream=True,
            params=params,
            interrupt_child_node_id=interrupt_child_node_id,
        )
        # 本次执行的局部状态：query / 待交互 prompt / 中断子节点 ID
        current_query = params.get("query", "")
        pending_interact_prompt = ""
        # 记录传入的全局变量值（调试信息）
        global_vars, global_var_names = self._collect_global_vars(inputs, session)
        if global_vars:
            await session.trace(data={"memory": global_vars})
        final_res = ""
        final_val = {}
        messages = []
        first_frame_timeout = self._get_first_frame_timeout(session)
        frame_timeout = self._get_frame_timeout(session)
        current = session.get_env(WORKFLOW_STREAM_FRAME_TIMEOUT)
        if current is None or (isinstance(current, (int, float)) and current <= 0):
            if inner_session:
                inner_session.config().set_envs(
                    {WORKFLOW_STREAM_FRAME_TIMEOUT: frame_timeout}
                )

        # 进入子工作流前：父子 _REQUEST 隔离，避免父值覆盖子 Start 的输入
        parent_request_snapshot = self._enter_sub_request_scope(session, child_inputs)
        # 父子 memory 作用域隔离：快照父 MEMORY_VARIABLE 等共享全局键
        memory_scope_snapshot = self._enter_sub_memory_scope(
            session, is_child_resume
        )
        scope_active = True
        try:
            # 多控制器诉求：只透出「挂在控制器上的工作流」那一条 workflow_start + workflow_id。
            # 图内嵌套 SubWorkflow 的 lifecycle（含 workflow_start）继续过滤，不向外冒泡子 id。
            # 实例经 _get_workflow_instance 统一入口获取（定义级 LazyWorkflow 直接
            # 复用，降级路径从 session 取 per-execution 实例且不写回组件实例）
            stream_iter = workflow_instance.stream(
                inputs=child_inputs,
                session=session,
                context=context,
                is_sub=True,
                reset_sub_outputs=self._read_last_child_completed(session),
            ).__aiter__()

            first_chunk = True
            last_processed: Optional[dict] = None
            while True:
                current_timeout = first_frame_timeout if first_chunk else frame_timeout
                try:
                    chunk = await asyncio.wait_for(
                        stream_iter.__anext__(), timeout=current_timeout
                    )
                except StopAsyncIteration:
                    break
                first_chunk = False

                processed = await self._process_stream_chunk(
                    chunk,
                    session,
                    context,
                    inputs,
                    interrupt_child_node_id=interrupt_child_node_id,
                    pending_interact_prompt=pending_interact_prompt,
                )

                if processed is None:
                    continue

                # End sends the complete answer twice (message_end / workflow_end).
                # Keep the last snapshot for the parent instead of yielding it as a delta.
                if processed.get("node_type") == "jiuwen.end" and "answer" in processed:
                    if not processed.get("__sub_end_delta"):
                        final_val = processed.get(USER_FIELDS, processed.get("user_fields")) or {}
                        final_res = processed["answer"]
                        last_processed = processed
                        continue
                    processed = processed.copy()
                    processed.pop("__sub_end_delta")
                last_processed = processed

                # 局部镜像本次执行的中断子节点 ID / 待交互 prompt
                if processed.get("interrupt_child_node_id"):
                    interrupt_child_node_id = processed["interrupt_child_node_id"]
                if "pending_interact_prompt" in processed:
                    pending_interact_prompt = processed["pending_interact_prompt"]

                if processed.get("is_final"):
                    final_val = processed.get("user_fields", {})
                    continue

                if processed.get("is_message_end"):
                    messages.append(final_res)
                    final_res = ""
                    continue

                if processed.get("is_interaction"):
                    self._write_last_child_completed(session, False)
                    payload = processed.get("payload", {})
                    if inner_session:
                        inner_session.state().update_and_commit_workflow_state(
                            {"__interrupted": True}
                        )
                    # 中断时也写入 sub_workflow_query，避免恢复时丢失
                    interact_value = self._resolve_interact_value(payload)
                    if current_query:
                        interact_payload = {
                            "sub_workflow_query": current_query,
                            "parentNodeId": session.get_component_id(),
                        }
                        if isinstance(interact_value, dict):
                            interact_payload.update(interact_value)
                        else:
                            interact_payload["value"] = interact_value
                        await session.write_custom_stream(
                            CustomSchema(type=MESSAGE_NODE_END, index=1, data=interact_payload)
                        )
                    await session.interact(interact_value)
                    return

                if "answer" in processed:
                    answer = processed["answer"]
                    if isinstance(answer, str) and isinstance(final_res, str):
                        final_res += answer
                    elif answer is not None:
                        final_res = answer

                yield processed

            # 子 stream 迭代结束：Questioner 中断时往往无 INTERACTION chunk，需读 session 兜底
            if self._detect_child_interrupt(
                session, pending_interact_prompt
            ) or self._is_parent_workflow_interrupted(inner_session):
                self._write_last_child_completed(session, False)
                async for item in self._emit_sub_workflow_user_interact(
                    session,
                    inner_session,
                    final_res,
                    final_val,
                    log_reason="child_stream_end_with_interrupt_state",
                    pending_interact_prompt=pending_interact_prompt,
                ):
                    yield item
                return

            # 子工作流流式正常结束：还原父 _REQUEST 并选择性同步子的修改
            self._exit_sub_request_scope(session, parent_request_snapshot)
            scope_active = False

            if messages and not (last_processed and last_processed.get("node_type") == "jiuwen.end"):
                final_res = messages[-1]
            # 获取更新后的全局变量值。必须在还原 memory 作用域之前采集：
            # 还原会恢复父值并删除子工作流写入的键
            updated_memory = self._collect_updated_memory(session, global_var_names)
            # 子工作流正常结束：还原父 memory 作用域，并把映射变量写回父
            self._exit_sub_memory_scope(
                session, memory_scope_snapshot, updated_memory
            )
            # 成功完成：清空上一轮中断标记 + 记录完成标记（session state 通道）
            self._write_last_child_completed(session, True)
            self._write_interrupt_child_node_id(session, None)

            workflow_logger.info(
                "SubWorkflow stream completed",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id},
            )
            set_stream_final_output({
                "responseContent": final_res,
                USER_FIELDS: final_val,
            })
            # A child End must not be reported as the parent workflow's End:
            # the App handler would treat it as the parent final output.
            if last_processed and last_processed.get("node_type") == "jiuwen.end":
                end_payload = {
                    "node_id": session.get_component_id(),
                    "node_type": "jiuwen.workflowComposite",
                    "node_name": self._conf.get("name", ""),
                }
            else:
                end_payload = dict(last_processed or {})
            end_payload["answer"] = final_res
            end_payload["is_sub"] = True
            end_payload["parentNodeId"] = session.get_component_id()
            end_payload["sub_workflow_query"] = current_query
            await session.write_custom_stream(
                CustomSchema(type=MESSAGE_NODE_END, index=1, data=end_payload)
            )
            result = {
                "responseContent": final_res,
                USER_FIELDS: final_val,
            }
            if updated_memory:
                result["memory"] = updated_memory
            yield result

        except asyncio.TimeoutError:
            self._write_last_child_completed(session, False)
            # 首帧/帧超时：子 _sub_stream 可能阻塞在 sub_workflow_stream.receive，用 session 识别中断
            self._detect_child_interrupt(session, pending_interact_prompt)
            timed_out = first_frame_timeout if first_chunk else frame_timeout
            workflow_logger.info(
                "SubWorkflow stream timed out, likely interactive sub-workflow",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id, "timeout": timed_out},
            )
            async for item in self._emit_sub_workflow_user_interact(
                session,
                inner_session,
                final_res,
                final_val,
                log_reason="stream_frame_timeout",
                pending_interact_prompt=pending_interact_prompt,
            ):
                yield item
            return
        except JiuWenBaseException:
            self._write_last_child_completed(session, False)
            # 非中断失败：还原父 memory 作用域，避免子工作流半途值残留
            self._exit_sub_memory_scope(session, memory_scope_snapshot, None)
            raise
        except GraphInterrupt:
            # 交互中断：保留 memory 作用域与快照标记，等下一请求恢复后统一还原
            self._write_last_child_completed(session, False)
            await self._trace_interrupt_marker(
                session, final_res, final_val
            )
            raise
        except Exception as exc:
            self._write_last_child_completed(session, False)
            self._exit_sub_memory_scope(session, memory_scope_snapshot, None)
            workflow_logger.error(
                "SubWorkflow stream error",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
                metadata={"node_id": self._node_id, "error": str(exc)},
            )
            raise build_sub_workflow_error(
                SubWorkflowStatusCode.STREAM_ERROR,
                error_msg=str(type(exc).__name__),
                cause=exc,
            ) from exc
        finally:
            # 流式异常 / 中断 / generator 提前 close 时也要还原父 _REQUEST，
            # 否则父工作流后续节点读到的是子工作流残留的 _request
            if scope_active:
                self._exit_sub_request_scope(session, parent_request_snapshot)
                scope_active = False
            # 中断 / 超时 / 提前退出：结束父节点写入记录（正常退出时已结束，此处为空操作）
            self._release_sub_memory_scope(session, memory_scope_snapshot)

    async def _process_stream_chunk(
        self,
        chunk: Any,
        session: Session,
        context: ModelContext,
        inputs: dict,
        *,
        interrupt_child_node_id: Optional[str] = None,
        pending_interact_prompt: str = "",
    ) -> Optional[dict]:
        """处理流式数据块

        执行期状态不落实例属性：中断子节点 ID 写 session state（跨请求恢复）并在
        返回值中回传，待交互 prompt 经返回值交回调用方局部变量。

        Args:
            chunk: 流式数据块
            session: 工作流会话
            context: 模型上下文
            inputs: 输入数据
            interrupt_child_node_id: 本次执行已记录的中断子节点 ID（局部镜像）
            pending_interact_prompt: 本次执行已记录的待交互 prompt（局部镜像）

        Returns:
            Optional[dict]: 处理后的数据，None 表示需要跳过
        """
        if isinstance(chunk, OutputSchema):
            chunk_type = chunk.type
            payload = chunk.payload if isinstance(chunk.payload, dict) else {}

            # 嵌套子图 lifecycle 全部过滤，避免多控制器 SSE 冒出「挂载工作流内部的」子 id
            if chunk_type in ["start", "workflow_start", "workflow_end"]:
                return None

            if chunk_type == INTERACTION:
                child_node_id = (
                    getattr(chunk.payload, "id", None) if chunk.payload else None
                )
                if child_node_id is None and isinstance(chunk.payload, dict):
                    child_node_id = chunk.payload.get("id")
                result = {"is_interaction": True, "payload": chunk.payload}
                if child_node_id:
                    self._write_interrupt_child_node_id(session, child_node_id)
                    result["interrupt_child_node_id"] = child_node_id
                interact_value = getattr(chunk.payload, "value", None)
                if interact_value:
                    result["pending_interact_prompt"] = str(interact_value)
                return result

            if chunk_type == "error":
                raw_msg = payload.get("error_message") or payload.get("message", "")
                safe_msg = sanitize_message(raw_msg)
                raise build_sub_workflow_error(
                    SubWorkflowStatusCode.STREAM_ERROR,
                    error_msg=safe_msg,
                )

            if chunk_type == "workflow_exception":
                raise WorkflowAbortException(data=payload)

            if chunk_type == "workflow_final":
                return {"is_final": True, "user_fields": payload.get("user_fields", {})}

            if chunk_type == "message_end":
                result = {"is_message_end": True}
                if payload.get("should_interrupt"):
                    result["pending_interact_prompt"] = (
                        payload.get("answer") or payload.get("result") or ""
                    )
                    # 仅在 INTERACTION chunk 未设置时更新中断子节点 ID，
                    # 避免不含 loop 前缀的 componentId 覆盖 INTERACTION 设置的
                    # 含 loop 前缀的 executableId
                    if not interrupt_child_node_id:
                        node_id = payload.get("node_id")
                        if node_id:
                            self._write_interrupt_child_node_id(session, node_id)
                            result["interrupt_child_node_id"] = node_id
                return result

            if chunk_type in ["end node stream", "partial_content"]:
                content = payload.get("answer", "")
                result = {"content": content}
                if payload.get("should_interrupt"):
                    result["pending_interact_prompt"] = (
                        payload.get("answer") or payload.get("result") or ""
                    )
                    if not interrupt_child_node_id:
                        node_id = payload.get("node_id")
                        if node_id:
                            self._write_interrupt_child_node_id(session, node_id)
                            result["interrupt_child_node_id"] = node_id
                await session.write_stream(chunk)
                return result

            return {"type": chunk_type, "payload": payload}

        if isinstance(chunk, dict):
            return chunk

        return None

    def _enter_sub_request_scope(
        self, session: Session, child_inputs: dict
    ) -> dict:
        """进入子工作流前隔离父子 _REQUEST 作用域。

        新框架中父子工作流共享同一份 ``global_state``，导致子工作流的 Start 节点
        ``_assemble_output`` 通过 ``get_workflow_param(session, REQUEST_VARIABLES)``
        读到的是父工作流的 ``_request``，会把 ``inputs_copy`` 中本应保留的子工作流
        输入字段错误覆盖。

        旧框架（``orchestration/flow/workflow.py``）通过每个工作流实例持有独立
        ``runtime_context`` 实现父子隔离，并在子 ``_arun`` 入口将 ``_request`` 重置
        为传入的 ``global_variables``：

            recovered = self.runtime_context.get(REQUEST_VARIABLES, {})
            request_variables = {...过滤后的 global_variables...}
            self.runtime_context.set(REQUEST_VARIABLES, {**recovered, **request_variables})

        本方法在新框架下模拟相同语义：将父 ``_request`` 快照保存并返回，再把
        ``global_state[_request]`` 替换为 ``parent_snapshot ∪ child_request``，
        让子工作流既能继承父声明的 envs，又能用自身的 globals 覆盖同名 key。

        Args:
            session: 工作流会话
            child_inputs: 即将传给子工作流的 inputs；其中 ``_REQUEST`` 键由
                ``_prepare_child_inputs`` 写入，是子工作流的 globals 视图

        Returns:
            dict: 父工作流 ``_request`` 的深拷贝快照，供 ``_exit_sub_request_scope``
                还原使用
        """
        parent_snapshot = deepcopy(
            get_workflow_param(session, REQUEST_VARIABLES) or {}
        )
        # resume 场景下 child_inputs 是 InteractiveInput 而非 dict，没有 _REQUEST
        if isinstance(child_inputs, dict):
            child_request = child_inputs.get("_REQUEST") or {}
        else:
            child_request = {}
        if not isinstance(child_request, dict):
            child_request = {}
        merged = {**parent_snapshot, **child_request}
        session.update_global_state({REQUEST_VARIABLES: merged})
        return parent_snapshot

    def _exit_sub_request_scope(
        self, session: Session, parent_snapshot: dict
    ) -> None:
        """退出子工作流时还原父 _REQUEST 并选择性同步子的修改。

        子工作流执行期间可能通过 SetVariable 等组件修改 ``global_state[_request]``，
        这些修改语义上属于子工作流的局部副本。退出时仅把 **父工作流已声明的 key**
        从子修改后的副本同步回父快照——既不会丢失子对父变量的合法更新，又能避免
        子工作流内部的临时变量污染父的 ``_request``。

        与旧框架 ``components/sub_workflow.py::_sync_sub_request_to_parent`` 的策略
        一致（``orchestration/flow/components/sub_workflow.py:357``）。

        Args:
            session: 工作流会话
            parent_snapshot: ``_enter_sub_request_scope`` 返回的父 ``_request`` 快照
        """
        try:
            sub_request_vars = get_workflow_param(session, REQUEST_VARIABLES) or {}
            updated = {
                k: sub_request_vars[k]
                for k in parent_snapshot
                if k in sub_request_vars
            }
            restored = {**parent_snapshot, **updated}
            session.update_global_state({REQUEST_VARIABLES: restored})
            if updated:
                workflow_logger.info(
                    "Sub-workflow request variables synced to parent",
                    event_type=LogEventType.WORKFLOW_COMPONENT_END,
                    component_type_str="SubWorkflow",
                    metadata={"updated_keys": list(updated.keys())},
                )
        except Exception as exc:
            workflow_logger.warning(
                f"Failed to restore parent request scope after sub-workflow: {exc}",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
            )
            # 兜底：尽量恢复父快照，避免父 state 被子的临时变量污染
            try:
                session.update_global_state({REQUEST_VARIABLES: parent_snapshot})
            except Exception:
                workflow_logger.warning(
                    "Failed to restore parent request scope snapshot as fallback",
                    event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                    component_type_str="SubWorkflow",
                    exc_info=True,
                )

    def _sync_sub_request_to_parent(self, session: Session):
        """将子工作流的 REQUEST 变量同步回父工作流

        只更新父已声明的 key，防止子工作流内部临时变量污染父的 _REQUEST。

        Args:
            session: 工作流会话
        """
        if not self._workflow_instance:
            return

        try:
            sub_session_state = session.get_global_state("_sub_session_state")
            if not sub_session_state:
                return

            sub_request_vars = sub_session_state.get(REQUEST_VARIABLES) or {}
            if not sub_request_vars:
                return

            parent_request_vars = get_workflow_param(session, REQUEST_VARIABLES) or {}

            updated = {
                k: sub_request_vars[k]
                for k in parent_request_vars
                if k in sub_request_vars
            }

            if updated:
                parent_request_vars.update(updated)
                session.update_global_state({REQUEST_VARIABLES: parent_request_vars})
                workflow_logger.info(
                    "Sub-workflow request variables synced to parent",
                    event_type=LogEventType.WORKFLOW_COMPONENT_END,
                    component_type_str="SubWorkflow",
                    metadata={"updated_keys": list(updated.keys())},
                )

        except Exception as exc:
            workflow_logger.warning(
                f"Failed to sync sub-workflow request variables: {exc}",
                event_type=LogEventType.WORKFLOW_COMPONENT_ERROR,
                component_type_str="SubWorkflow",
            )

    async def _trace_interrupt_marker(
        self,
        session: Session,
        response_content: str,
        user_fields: dict,
    ) -> None:
        """向 trace span 写入中断标记和部分输出。

        session.trace() 将数据写入 on_invoke_data，生成一条 status="running"
        的 TraceSchema。wrapper 层检测到 on_invoke_data 中的 _sub_interrupt_marker
        后会缓存此帧，等 status="interrupted" 的 TraceSchema 到达后，
        以 status="finish" 合并发送。
        """
        try:
            await session.trace(data={
                "_sub_interrupt_marker": True,
                "interrupt_outputs": {
                    "responseContent": response_content,
                    USER_FIELDS: user_fields,
                },
            })
        except Exception as exc:
            workflow_logger.warning(f"_trace_interrupt_marker error: {exc}")

    def get_stream_output(self) -> Output:
        """Get the cached stream output for batch retrieval.

        末帧输出经 ContextVar 通道（引擎 Vertex._post_stream 流耗尽后读取），
        不再落在可复用组件实例上。
        """
        return get_stream_final_output()

    def component_type(self) -> str:
        return "sub_workflow"


from jiuwen.extension.patches.loop_body_session_cleanup_patch import (
    apply_loop_body_session_cleanup_patch,
    apply_loop_state_cleanup_patch,
)
from jiuwen.extension.patches.global_memory_ref_resolution_patch import (
    apply_global_memory_ref_resolution_patch,
)
from jiuwen.extension.patches.workflow_sub_stream_patch import (
    apply_workflow_sub_stream_patch,
)
from jiuwen.extension.patches import static_graph_patch
from jiuwen.extension.patches.static_graph_patch import (
    apply_static_graph_patch,
)

apply_workflow_sub_stream_patch()
apply_loop_body_session_cleanup_patch()
apply_loop_state_cleanup_patch()
apply_global_memory_ref_resolution_patch()
# Patch B（静态图复用）必须最后应用：B1 断言要求 _invoke 已是 sub_stream 补丁版。
# apply 自身已含结构断言 + 降级（内部不抛）；此处兜底 import 链上其余意外异常，
# 确保静态图复用降级而非拖垮 sub_workflow 的 import。
try:
    apply_static_graph_patch()
except Exception as e:  # pylint: disable=broad-except
    static_graph_patch.STATIC_GRAPH_DOWNGRADED = True
    workflow_logger.error(
        f"[static_graph_patch] apply 异常，自动降级（实例缓存强制关闭）: {e}"
    )