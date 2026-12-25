import asyncio
import copy
import inspect
import re
import weakref
from contextvars import ContextVar
from enum import Enum
from typing import Any, Optional, Union, AsyncGenerator

from agent_runtime.common.session_state_access import get_state_info
from openjiuwen.core.common.logging import workflow_logger, LogEventType
from openjiuwen.core.context_engine import ModelContext
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.session.node import Session
from openjiuwen.core.session.stream import OutputSchema
from openjiuwen.core.session.stream.base import CustomSchema
from openjiuwen.core.session.utils import get_value_by_nested_path, split_nested_path
from openjiuwen.core.workflow.components.flow.end_comp import (
    End as BaseEnd,
    EndConfig as BaseEndConfig,
    TemplateUtils,
)

from jiuwen.extension.workflow.execution_session_ctx import (
    get_stream_final_output,
    set_stream_final_output,
)
from jiuwen.extension.workflow_node.flow_api import strip_internal_delta

_TEMPLATE_SPLIT_PATTERN = re.compile(r"(\{\{[^{}]*?\}\})")

# 父-子工作流记忆传递相关常量
MEM_MAP = "mem_map"
MEMORY_VARIABLES = "memory_variables"
CONSTANT_NODE_VARIABLE = "node_variable"
WORKFLOW_ID = "workflow_id"
WORKFLOW_EXECUTE_DEBUG_INFO = "workflow_debug_info"

# 流式输出常量
OUTPUT_PREFIX = "#end_"
STRUCT_OUTPUT_TEMPLATE = "struct_output_template"
ENABLE_STRUCT_MESSAGE = "isStructMessage"
USER_FIELDS = "userFields"
ORIGIN_ANSWER = "origin_answer"

# 类型强转常量（与旧框架 force_convert → _convert_simple 行为对齐）
STRING_TYPE = "string"
INTEGER_TYPE = "integer"
NUMBER_TYPE = "number"
BOOLEAN_TYPE = "boolean"
ARRAY_TYPE = "array"
OBJECT_TYPE = "object"

_SIMPLE_TYPE_CONVERT = {
    STRING_TYPE: str,
    INTEGER_TYPE: int,
    NUMBER_TYPE: float,
    BOOLEAN_TYPE: bool,
}


# 类型默认值与 workflow_constant 配置共享：定制部署 integer/number/boolean
# 为 0/0.0/False 时，End 侧输出兜底与全局语义一致
def _load_type_defaults() -> dict:
    from jiuwen.orchestration.flow.constant import get_type_default_value

    return {
        STRING_TYPE: get_type_default_value("string"),
        INTEGER_TYPE: get_type_default_value("integer"),
        NUMBER_TYPE: get_type_default_value("number"),
        BOOLEAN_TYPE: get_type_default_value("boolean"),
    }


_TYPE_DEFAULT_VALUE = _load_type_defaults()


def _collect_leaf_nodes_falsy_safe(data: Any) -> list[tuple[str, Any]]:
    """无模板 End 的叶子展开（agent-core extract_leaf_nodes 的 falsy 安全版）。

    agent-core ``extract_leaf_nodes``（dict_utils.py:64 ``if not data: return []``）
    在每一层递归入口都丢弃 falsy 值：合法 falsy 标量（0/0.0/False/""）、
    空容器（[]/{}）以及含 falsy 叶子的子树全被吞掉。本函数对齐其
    (path, value) 叶子语义与 ``format_path`` 路径格式，但 falsy 叶子
    原样保留；``None`` 叶子保持丢弃（与 agent-core 一致——旧架构对
    None 同样不产出该字段，非 falsy 丢弃问题的一部分）。

    异步生成器叶子保持引用返回（父类 collect/transform 对其逐帧展开）。
    """

    def _walk(node: Any, path: tuple) -> list[tuple[str, Any]]:
        if node is None:
            return []
        if isinstance(node, dict):
            leaves: list[tuple[str, Any]] = []
            for key, value in node.items():
                leaves.extend(_walk(value, path + (str(key),)))
            return leaves
        if isinstance(node, list):
            leaves = []
            for index, item in enumerate(node):
                leaves.extend(_walk(item, path + (f"[{index}]",)))
            return leaves
        # 叶子：falsy 标量 / 空容器不会进这里（dict/list 分支已接住，
        # 空容器在 agent-core 递归入口即被吞，此处由 _walk 的容器分支
        # 产出 0 叶子——空 dict/list 不产叶子，与 agent-core 展开结果
        # 一致但不会因此丢兄弟节点）
        return [(_format_leaf_path(path), node)]

    if not isinstance(data, dict):
        # 非 dict 顶层输入：与 agent-core 同样按单个叶子处理（None 除外）
        if data is None:
            return []
        return [("", data)]
    return _walk(data, ())


def _format_leaf_path(path: tuple) -> str:
    """按 agent-core ``format_path`` 语义拼接叶子路径（点分隔 + 索引直连）。"""
    path_str = ""
    for key in path:
        if path_str == "" or key.startswith("["):
            path_str += key
        else:
            path_str += f".{key}"
    return path_str


def _template_variable_paths(template: Any) -> set[str] | None:
    """返回模板中实际引用的变量路径；模板不可识别时返回 None。

    ``None`` 表示调用方不掌握模板段信息（如结构化输出模板），此时沿用
    旧行为：对顶层值统一做 Python str 归一。End 的 TemplateProcessor 明确
    保存了 ``_segments``/``_variables_positions``，可据此只处理真正被引用
    的路径，避免把 ``{{obj.field}}`` 的父容器 ``obj`` 提前字符串化。
    """
    segments = getattr(template, "_segments", None)
    positions = getattr(template, "_variables_positions", None)
    if not isinstance(segments, list) or not isinstance(positions, (set, frozenset)):
        return None
    paths = set()
    for index in positions:
        if not isinstance(index, int):
            continue
        if not 0 <= index < len(segments):
            continue
        segment = segments[index]
        if isinstance(segment, str) and segment:
            paths.add(segment)
    return paths


def _copy_container(value: Any) -> Any:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, list):
        return list(value)
    return None


def _nested_item(container: Any, key: Any) -> Any:
    if isinstance(container, dict):
        return container.get(key)
    if isinstance(container, list):
        try:
            return container[int(key)]
        except (TypeError, ValueError, IndexError):
            return None
    return None


def _assign_nested_item(container: Any, key: Any, value: Any) -> bool:
    if isinstance(container, dict):
        container[key] = value
        return True
    if isinstance(container, list):
        try:
            index = int(key)
        except (TypeError, ValueError):
            return False
        if -len(container) <= index < len(container):
            container[index] = value
            return True
    return False


def _set_nested_copy(target: dict, source: dict, path_parts: list, value: Any) -> None:
    """在浅拷贝路径上写入叶子值，保持 source 不被修改。

    只复制路径经过的容器（dict/list），路径之外的兄弟节点仍共享引用；
    这样既避免修改原始 inputs，也不会深拷贝异步生成器等不可复制对象。
    """
    if not path_parts:
        return
    src = source
    dst = target
    for part in path_parts[:-1]:
        src_child = _nested_item(src, part)
        if not isinstance(src_child, (dict, list)):
            return
        dst_child = _nested_item(dst, part)
        if isinstance(dst_child, (dict, list)) and dst_child is not src_child:
            # 同一路径前缀已被前一个模板变量复制过，复用副本，避免互相覆盖
            child_copy = dst_child
        else:
            child_copy = _copy_container(src_child)
            if not _assign_nested_item(dst, part, child_copy):
                return
        src = src_child
        dst = child_copy
    _assign_nested_item(dst, path_parts[-1], value)


def _has_nested_descendant(paths: list, parts: tuple) -> bool:
    """判断 ``paths`` 中是否存在比 ``parts`` 更深的同源路径。"""
    for other_parts in paths:
        if len(other_parts) <= len(parts):
            continue
        if other_parts[: len(parts)] == parts:
            return True
    return False


def _stringify_template_vars(variables: dict, template: Any = None) -> dict:
    """模板变量非字符串值按旧架构 Python str 语义预字符串化。

    agent-core 流式 TemplateProcessor._render_stream 对变量段直接
    ``yield {"data": value}``（end_comp.py:437），不做 str 转换：布尔帧
    false/true 由前端拼接成小写文本，dict/list 帧以 JSON 对象进 SSE
    （前端强转 "[object Object]"，空 list 拼成空串）。旧架构渲染语义是
    Python str：False→"False"、0.0→"0.0"、容器→repr（'[]'/'{...}'）。

    传入 ``template`` 时只处理模板段实际引用的路径：``{{obj.field}}``
    只转换叶子 ``obj.field``，保留父容器 dict 供
    ``get_value_by_nested_path`` 解析；``{{obj}}`` 才把整个容器转成
    repr。未传模板时（结构化输出模板只支持扁平 key）保留旧的全顶层
    归一行为。None 与异步生成器保持不动（变量段按缺失跳过 / 生成器需
    被父类逐帧消费）。
    """
    import inspect as _inspect

    def _keep_raw(value: Any) -> bool:
        return (
            value is None
            or isinstance(value, str)
            or isinstance(value, AsyncGenerator)
            or _inspect.isasyncgen(value)
            or hasattr(value, "__aiter__")
        )

    if not isinstance(variables, dict):
        return variables

    paths = _template_variable_paths(template)
    if paths is None:
        return {
            k: v if _keep_raw(v) else str(v)
            for k, v in variables.items()
        }

    result = dict(variables)
    candidates: list[tuple[tuple, Any]] = []
    for path in paths:
        try:
            value = get_value_by_nested_path(path, variables)
        except Exception:  # noqa: BLE001 - 模板路径异常不应阻断渲染
            value = None
        if value is None or _keep_raw(value):
            continue
        parts = tuple(split_nested_path(path) or [path])
        candidates.append((parts, value))

    candidate_paths = [parts for parts, _ in candidates]
    for parts, value in candidates:
        # 同一模板同时引用 {{obj}} 和 {{obj.field}} 时无法同时满足两种形态；
        # 优先保留嵌套路径，跳过祖先容器，避免把子路径解析打断。
        if _has_nested_descendant(candidate_paths, parts):
            continue
        _set_nested_copy(result, variables, list(parts), str(value))
    return result

# 当前执行容器键（执行期属性 _template/_batch_template 的解析上下文）。
# 能力方法入口 set，不 reset：值随节点执行任务（pregel task.py:29 每节点
# create_task）存活，同一任务内父类渲染路径（end_comp.py:107/155/217）
# 读取时可见；任务结束即随 context 丢弃，不跨执行残留。
_current_exec_key: ContextVar[Optional[Any]] = ContextVar(
    "jiuwen_end_exec_key", default=None
)


def _has_response_payload(output: Any) -> bool:
    """判断 output 是否为携带 response 字段的 OutputSchema 类型输出（G.CTL.03：抽取多条件判断）。"""
    return (
        hasattr(output, "type")
        and hasattr(output, "payload")
        and isinstance(output.payload, dict)
        and "response" in output.payload
    )


async def process_generator_values_of_output(
    inputs: dict, out_to_in: dict, workflow_streaming_data
):
    """获取流式输出变量值"""
    if inputs is None or len(inputs) == 0:
        return inputs

    # 记录流式返回值，防止多次引用同一个流，导致第二次读流失败
    flow_record = {}
    # 保存 reasoning_content
    reasoning_content = ""

    for k, v in inputs.items():
        # 直接检查是否有 reasoning_content 字段
        if k == "reasoning_content" and isinstance(v, str):
            reasoning_content = v
        if not k.startswith(OUTPUT_PREFIX) or not isinstance(v, AsyncGenerator):
            continue
        if k in out_to_in and not isinstance(inputs[out_to_in[k]], AsyncGenerator):
            # 把输入中已经获取过的流式输出记录到输出中
            inputs[k] = inputs[out_to_in[k]]
        else:
            if v not in flow_record:
                # 处理流式数据
                data_list = []
                async for data in v:
                    data_list.append(data)
                    if workflow_streaming_data:
                        await workflow_streaming_data.stream_callback(data)
                inputs[k] = "".join(data_list)
                flow_record[v] = k
            else:
                inputs[k] = inputs.get(flow_record[v])

    # 如果有 reasoning_content，记录到 inputs 中供后续使用
    if reasoning_content:
        inputs["_reasoning_content"] = reasoning_content
    return inputs


# 记录输出和输入使用相同流式输出的映射，防止流式被重复消费，获取不到数据
def build_output_to_input(inputs: dict):
    """获取输出变量和输入变量的映射关系"""
    if inputs is None or len(inputs) == 0:
        return {}

    gen_map = {}
    for k, v in inputs.items():
        if isinstance(v, AsyncGenerator):
            gen_map.setdefault(v, []).append(k)

    gen_out_to_in = {}
    for _, v in gen_map.items():
        if len(v) == 1:
            # 只有一个生成器，无需映射
            continue
        # 找到第一个非 #end_ 前缀的键作为主键
        input_gen = next((x for x in v if not x.startswith(OUTPUT_PREFIX)), v[0])
        if input_gen:
            # 将所有 #end_ 前缀的键映射到主键
            gen_out_to_in.update(
                {x: input_gen for x in v if x.startswith(OUTPUT_PREFIX)}
            )
    return gen_out_to_in


async def _skip_last_generator(gen: AsyncGenerator, meta_count: int) -> AsyncGenerator:
    """消费生成器全部帧后，仅当帧数 == meta_count 时丢弃最后一帧（聚合帧），其余原样回放。

    保留 AsyncGenerator 类型，使下游 super().transform() 仍能逐帧流式处理。
    """
    buf: list = []
    async for item in gen:
        buf.append(item)
    if len(buf) == meta_count and len(buf) > 1:
        buf = buf[:-1]
    for item in buf:
        yield item


async def _public_frame_generator(gen: AsyncGenerator) -> AsyncGenerator:
    """逐帧去掉 FlowApi 的内部增量字段，保持 End 修复前看到的帧形状。

    内部字段只为 Message 的流式引用而存在；End 整帧读取（``${node.[whole]}``）
    会把它渲染进 answer 并累加到 message_end/workflow_end，故在进入渲染前过滤。
    非 FlowApi 帧形状的字典原样透传。
    """
    async for item in gen:
        yield strip_internal_delta(item)


async def _interruptible_generator(
    gen: AsyncGenerator,
    session: Session,
    is_interrupted_fn,
    on_complete=None,
) -> AsyncGenerator:
    """包装输入生成器，在每次迭代产出后检查中断状态，若中断则提前终止。

    Args:
        gen: 原始 AsyncGenerator
        session: 会话对象，用于中断检测
        is_interrupted_fn: 中断检测回调函数
        on_complete: 可选回调，生成器结束（含中断）时调用，参数为收集帧的拼接结果
    """
    frames: list = []
    try:
        async for item in gen:
            frames.append(item)
            yield item
            if is_interrupted_fn(session):
                break
    finally:
        if on_complete is not None:
            result = "".join(str(f) for f in frames)
            on_complete(result)


def _remove_output_data(inputs: dict):
    keys = [x for x in inputs.keys() if x.startswith(OUTPUT_PREFIX)]
    for x in keys:
        del inputs[x]


SPLIT_DELIMITER = "\001"


def get_output_data_with_metadata(
    answer: Any,
    node_id: str = "",
    node_name: str = "",
    node_type: str = "end",
    should_interrupt: bool = False,
    think: str = "",
    outputs: dict = None,
    output_mode: Optional[str] = None,
    struct_answer: str = "",
    delta_session: Optional[Session] = None,
) -> dict:
    """
    封装流式输出的结果，包括原始输出、节点ID、节点类型

    Args:
        answer: 原始输出内容
        node_id: 节点ID
        node_name: 节点名称
        node_type: 节点类型
        should_interrupt: 是否中断
        think: 思考内容
        outputs: 用户字段输出
        output_mode: 输出模式
        struct_answer: 结构化输出

    Returns:
        封装后的输出字典
    """
    if isinstance(answer, dict):
        answer_value = (
            answer if "response" not in answer else answer.get("response", "")
        )
    else:
        answer_value = answer

    # 处理 answer 中包含 think 的情况（通过 SPLIT_DELIMITER 分割）
    final_think = think
    final_answer = answer_value
    if isinstance(final_answer, str) and SPLIT_DELIMITER in final_answer:
        parts = final_answer.split(SPLIT_DELIMITER)
        final_answer = parts[0]
        if len(parts) > 1 and not final_think:
            final_think = parts[1]

    base = dict(
        answer=final_answer,
        node_id=node_id,
        node_name=node_name,
        node_type=node_type,
        should_interrupt=should_interrupt,
    )
    # Subgraph transport strips OutputSchema.type. Mark only internal delta
    # payloads so the parent can forward them without replaying the final answer.
    if delta_session is not None:
        parent_id = getattr(getattr(delta_session, "_inner", None), "parent_id", None)
        if callable(parent_id) and parent_id():
            base["__sub_end_delta"] = True
    if struct_answer:
        base[ORIGIN_ANSWER] = struct_answer
    if final_think:
        base["think"] = final_think
    if output_mode is not None:
        base["output_mode"] = output_mode
    return base | ({USER_FIELDS: outputs} if outputs else {})


class OutputMode(Enum):
    """
    前端气泡展示方式枚举。
    """

    SEPARATE = "separate"
    APPEND = "append"
    REPLACE = "replace"

    @classmethod
    def from_str(cls, s: Optional[str]) -> Optional["OutputMode"]:
        """将字符串（大小写不敏感）解析为 OutputMode 枚举值。"""
        if s is None:
            return None
        try:
            return cls(s)
        except ValueError:
            return None


class _EndExecState:
    """单次执行的 End 能力协调状态（跨执行隔离，issue #1555 / Task 9）。

    原 self._invoke_executed 等四个能力幂等标志 + _mix_* 协调状态迁入此类；
    静态图复用下 End 实例跨执行共享，执行期状态若留在实例属性上，第二次
    执行会被幂等标志直接短路（返回空）。容器按 NodeSession 键控：Patch A
    每次执行新建 Vertex（Vertex.init 重建 NodeSession），执行结束即可 GC。
    """

    def __init__(self):
        self.invoke_executed = False
        self.stream_executed = False
        self.collect_executed = False
        self.transform_executed = False
        self.mix_condition = None  # asyncio.Condition，lazy init
        self.mix_data = {}  # {'batch': {inputs, outputs}, 'stream': {inputs, outputs}}
        self.mix_push_count = 0  # 已 push 的路径数 (0/1/2)
        self.mix_render_complete = False
        self.mix_batch_pushed = False  # batch 路径已 push 数据，stream 可以开始渲染
        # 本执行的 TemplateProcessor 克隆（同一执行内 batch/stream 两路共享，
        # 渲染位置推进是 mix 协调的一部分；跨执行隔离）
        self.template = None
        # 本执行的 batch 渲染器 latch（父类 _render 的 self._batch_template 解析目标；
        # 共享属性会跨执行互相清空/顶替 → 在途 _render 恢复后 AttributeError/串答案）
        self.batch_template = None


class EndConfig(BaseEndConfig):
    """扩展的 End 组件配置，继承基础配置"""

    pass


class End(BaseEnd):
    """
    扩展的 End 组件，支持增强的流式输出。

    继承自 openjiuwen 的基础 End 组件，新增:
    - 增强的流式输出处理
    - 结构化输出支持
    """

    def __init__(self, conf: Union[EndConfig, dict] = None):
        # build 期原对象槽位：父类 __init__ 经 _template/_batch_template 属性 setter
        # 写入（见属性定义），执行期读取解析到 per-execution 克隆
        self._template_source = None
        self._batch_template_source = None
        super().__init__(conf)
        # 从配置中提取结构化输出相关参数
        conf_dict = conf if isinstance(conf, dict) else {}
        raw_mode = conf_dict.get("outputMode")
        self.output_mode = OutputMode.from_str(raw_mode)
        self.node_type = "jiuwen.end"
        self.node_name = conf_dict.get("name", "")
        self.end_interrupt = False
        self.event = conf_dict.get("event", {})
        if self.event and self.event.get("type", "") == "task_completion":
            self.end_interrupt = True
        self.struct_output_template = conf_dict.get(STRUCT_OUTPUT_TEMPLATE, "")
        self.enable_struct_message = conf_dict.get(ENABLE_STRUCT_MESSAGE, False)
        # 回复模板，用于判断流式起始/结束空 chunk 的发送条件
        self._response_template: str = conf_dict.get("responseTemplate", "") or ""
        # 预计算模板 split 结果，用于判断起始/结束是否需要空 chunk
        self._template_parts: list[str] = (
            _TEMPLATE_SPLIT_PATTERN.split(self._response_template)
            if self._response_template
            else []
        )

        # 获取 userFields.inputs schema，用于输入值的类型强转
        _user_fields_conf = conf_dict.get("userFields", {}) or {}
        self._user_fields_inputs: list[dict] = _user_fields_conf.get("inputs", []) or []

        # mix 场景下由 IR converter 注入的 batch 引用（字段名/#end_字段名 -> "${...}"）。
        # configs.userFields.inputs 只是类型声明（无 value 键），真正的引用在
        # 节点顶层 inputs.userFields，组件自身拿不到，须经 set_batch_input_refs 传入。
        self._batch_input_refs: dict[str, str] = {}

        # mix 模式协调：batch 路径只注入数据不渲染（防止 engine pickle 失败），
        # stream 路径负责 merge + render + signal
        # None 表示兼容 openjiuwen 默认行为；IR converter 会显式标记纯流式/混合场景。
        self._expect_mix: Optional[bool] = None
        # 执行期协调状态（四个能力幂等标志 + mix 协调 + 模板克隆 + batch latch）
        # 迁移到 per-execution 容器：Pregel 引擎在 wait_for_all=False 时每条入边
        # 分别触发 End 节点，导致 stream()/invoke() 被多次调用，用各自独立的标志
        # 保证同一执行内幂等；跨执行必须隔离（否则复用实例第二次执行被短路）。
        # 键归一到底层 NodeSession（见 _exec_key），弱引用键控随执行结束自动回收。
        self._exec_states: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()

    @staticmethod
    def _exec_key(session):
        """执行容器键归一。

        引擎 ComponentExecutable.on_invoke/on_stream/on_collect/on_transform
        每次调用都新建 Session(session, ...) 包装器（component.py:95-119），
        Session 无 __eq__/__hash__（session/node.py:13-18，身份哈希）——直接用
        入参做键会让同一执行的四个能力各建容器（mix 双路协调断裂、幂等失效）。
        包装器的 _inner 即其包裹的 NodeSession（session/node.py:14），故归一
        到底层 NodeSession；裸 NodeSession（NodeSession 自身无 _inner）原样返回。
        """
        inner = getattr(session, "_inner", None)
        return inner if inner is not None else session

    def _exec_state(self, session) -> "_EndExecState":
        """当前执行的协调状态（按 NodeSession 隔离；单事件循环内无 await，原子）。"""
        key = self._exec_key(session)
        st = self._exec_states.get(key)
        if st is None:
            st = _EndExecState()
            self._exec_states[key] = st
        return st

    def _resolve_exec_state(self) -> "Optional[_EndExecState]":
        """解析当前执行状态（执行期属性读取用）。

        解析键由能力方法入口写入当前任务 context（_current_exec_key）；
        容器查找走实例自身 → 外来的键解析为 None，安全回退 build 期原对象。
        """
        key = _current_exec_key.get()
        if key is None:
            return None
        return self._exec_states.get(key)

    @property
    def _template(self):
        """当前执行的模板（执行外回退 build 期原对象）。

        父类渲染路径（end_comp.py:107/155/217 → render_stream）逐段推进
        TemplateProcessor 的位置状态（_current_position/_chunk_index/_count），
        复用实例下并发执行共享同一对象会互踩渲染位置，故执行内解析到
        per-execution 克隆（st.template）。属性解析不改任何共享属性：能力入口
        变更共享属性会打断并发执行在途的父类 _render（end_comp.py:239-240 在
        await 后重读 self._batch_template → None → AttributeError）。
        """
        st = self._resolve_exec_state()
        if st is not None and st.template is not None:
            return st.template
        return self._template_source

    @_template.setter
    def _template(self, value):
        # 仅 build 期赋值（父类 __init__ 等）；执行期读取经 getter 解析克隆
        self._template_source = value

    @property
    def _batch_template(self):
        """父类 _render 的 batch 渲染器 latch（按执行隔离）。

        end_comp.py:216-242 把 latch 放在 self._batch_template 上并在 await 后
        重读（:239-242）；复用实例下共享会让并发执行互相清空/顶替 → 在途渲染
        恢复后 AttributeError（None）或渲染另一执行的输入（串答案）。
        """
        st = self._resolve_exec_state()
        if st is not None:
            return st.batch_template
        return self._batch_template_source

    @_batch_template.setter
    def _batch_template(self, value):
        st = self._resolve_exec_state()
        if st is not None:
            st.batch_template = value
        else:
            self._batch_template_source = value

    def _prepare_render_state(self, st: "_EndExecState") -> None:
        """per-execution 渲染隔离：共享 TemplateProcessor 按执行克隆。

        同一执行内 batch/stream 两路必须共用同一克隆（mix 协调依赖共享位置
        推进），故克隆缓存在 per-execution 容器；克隆时复位位置字段（等价
        父类 set_mix 的 reset 语义），_data_source_count 继承共享配置
        （set_mix 2 / _sanitize_end_node_inputs 0，均写 build 期原对象，早于本入口）。
        入口不改任何共享属性（I1 不变量）。

        浅拷贝会连 _lock/_condition 一起共享（模板变量为上游流式生成器时，
        父类 _render_stream 在持有 _lock 期间逐帧 yield、可长时间挂起）——
        跨执行共享会让执行 B 的渲染阻塞在执行 A 的在途帧上（队头阻塞），
        故按执行重建同步原语；同一执行内两路仍共用同一克隆，协调语义不变。
        """
        if st.template is None:
            if self._template_source is None:
                return
            st.template = copy.copy(self._template_source)
            # 浅拷贝共享的同步原语须按执行重建，上游模板对象未提供公开替换入口
            st.template._lock = asyncio.Lock()  # pylint: disable=protected-access
            st.template._condition = asyncio.Condition()  # pylint: disable=protected-access
            st.template.reset()

    @staticmethod
    def _is_workflow_interrupted(session: Session) -> bool:
        """检查工作流是否处于中断状态，通过 workflow_state 中的 __interrupted 标志判断。"""
        try:
            workflow_state = get_state_info(session, "workflow_state")
            if not isinstance(workflow_state, dict):
                return False
            return workflow_state.get("workflow", {}).get("__interrupted") is True
        except Exception:
            return False

    def _should_emit_start_marker(self) -> bool:
        """
        判断是否需要发送流式起始空 chunk。

        旧框架 process_specified_reply 使用 re.split 切分 responseTemplate，
        当模板以 {{...}} 开头时，split 结果的首元素为空字符串，
        该空字符串会作为 PARTIAL_CONTENT(answer="") 发送，充当流式起始标记。
        """
        if not self._template_parts:
            return False
        return self._template_parts[0] == ""

    def _should_emit_end_marker(self) -> bool:
        """
        判断是否需要发送流式结束空 chunk。

        与起始标记同理：当模板以 {{...}} 结尾时，split 结果的末元素为空字符串，
        该空字符串作为 PARTIAL_CONTENT(answer="") 发送，充当流式结束标记。
        """
        if not self._template_parts:
            return False
        return self._template_parts[-1] == ""

    @staticmethod
    def _normalize_inputs_dict(inputs) -> dict:
        """Pregel / 上游异常路径可能传入 None；统一成 dict，避免 `x in None`。"""
        return inputs if isinstance(inputs, dict) else {}

    @staticmethod
    def _coalesce_none_leaves(inputs: dict) -> None:
        """将已解析但仍为 None 的叶子改为空串。

        典型场景：memory.a 为空数组/未赋值时，End 引用 memory.a[0].b 解析为 None；
        Start 已执行时 Vertex sanitize 不会替换，后续 `x in None` / 模板路径会炸。
        """
        if not isinstance(inputs, dict):
            return
        for key, value in list(inputs.items()):
            if value is None:
                inputs[key] = ""

    def _extract_user_fields(self, inputs) -> dict:
        """抽取 userFields 并归一为 dict。"""
        inputs = self._normalize_inputs_dict(inputs)
        user_fields = inputs.get(USER_FIELDS)
        if user_fields:
            return user_fields if isinstance(user_fields, dict) else {}
        return inputs

    @staticmethod
    async def _coerce_collect_inputs(inputs):
        """collect 入口归一：先消费顶层异步流，再剥 userFields。

        不可先走 ``_extract_user_fields`` / ``_normalize_inputs_dict``——二者会把
        AsyncGenerator 收成 ``{}``，导致原 ``hasattr(..., "__aiter__")`` 聚合分支
        不可达、流式输入被静默丢弃。
        """
        # 与历史行为对齐：dict 上先剥 USER_FIELDS，再判断是否异步流
        if isinstance(inputs, dict) and inputs.get(USER_FIELDS):
            unwrapped = inputs.get(USER_FIELDS)
            if isinstance(unwrapped, dict) or (
                unwrapped is not None and hasattr(unwrapped, "__aiter__")
            ):
                inputs = unwrapped
            else:
                inputs = {}
        elif inputs is None:
            inputs = {}

        if hasattr(inputs, "__aiter__") and not isinstance(inputs, dict):
            collected_inputs = []
            async for input_chunk in inputs:
                collected_inputs.append(strip_internal_delta(input_chunk))
            if len(collected_inputs) == 1:
                final_inputs = collected_inputs[0]
            elif len(collected_inputs) > 1:
                final_inputs = collected_inputs[-1]
            else:
                final_inputs = {}
        else:
            final_inputs = inputs

        # 帧若仍是 {userFields: ...} 再剥一层；最终保证 dict
        if isinstance(final_inputs, dict):
            nested = final_inputs.get(USER_FIELDS)
            if nested:
                final_inputs = nested if isinstance(nested, dict) else {}
        return End._normalize_inputs_dict(final_inputs)

    def _prepare_user_inputs(self, inputs) -> dict:
        """归一 userFields → 类型强转 → None 叶子兜底。"""
        inputs = self._extract_user_fields(inputs)
        self._apply_type_conversion(inputs)
        self._coalesce_none_leaves(inputs)
        return inputs

    @staticmethod
    def _ensure_response_dict(response) -> dict:
        """父类 invoke/collect 在无模板等路径可能返回 None。"""
        if isinstance(response, dict):
            return response
        if response is None:
            return {}
        return {"response": str(response)}

    def _apply_type_conversion(self, inputs: dict) -> None:
        """按照 userFields.inputs schema 对输入值做类型强转，与旧框架 force_convert → _convert_simple 对齐。"""
        if not self._user_fields_inputs or not isinstance(inputs, dict):
            return
        for definition in self._user_fields_inputs:
            field_id = definition.get("id", "")
            if field_id not in inputs:
                continue
            expected_type = definition.get("type", STRING_TYPE)
            inputs[field_id] = self._convert_simple(inputs[field_id], expected_type)

    @staticmethod
    def _convert_simple(actual_value, expected_type: str):
        """对单个值做简单类型强转，逻辑与旧框架 _convert_simple 一致。

        空串（记忆变量 default_value="" 经 Start 透传）与 None 同样按类型
        默认值归一：int("")/float("") 会抛 ValueError 静默返回 None，导致
        模板变量渲染为空。空串仅在目标类型为 string 时保留原值。
        """
        import inspect as _inspect

        # 流式数据不做强转
        if (
            isinstance(actual_value, AsyncGenerator)
            or _inspect.isasyncgen(actual_value)
            or hasattr(actual_value, "__aiter__")
        ):
            return actual_value
        if actual_value is None:
            return _TYPE_DEFAULT_VALUE.get(expected_type)
        if (
            actual_value == ""
            and expected_type != STRING_TYPE
            and expected_type in _TYPE_DEFAULT_VALUE
        ):
            # 仅标量类型在 _TYPE_DEFAULT_VALUE 中；array/object 的空串
            # 不在此归一，交给后续分支按原值处理
            return _TYPE_DEFAULT_VALUE.get(expected_type)
        if expected_type == ARRAY_TYPE and isinstance(actual_value, list):
            # 旧架构 Python str 语义：空数组渲染 "[]"（不可归一为空串，
            # 否则流式路径空 list 帧被前端拼成空文本，与现网 "[]" 不符）
            return str(actual_value)
        if expected_type == OBJECT_TYPE and isinstance(actual_value, dict):
            return str(actual_value)
        convert_action = _SIMPLE_TYPE_CONVERT.get(expected_type, str)
        # bool 是特殊的 int，需额外判断
        if not isinstance(actual_value, convert_action) or (
            isinstance(actual_value, bool) and expected_type == INTEGER_TYPE
        ):
            try:
                return convert_action(actual_value)
            except (ValueError, TypeError):
                return None
        return actual_value

    def set_expect_mix(self, expect_mix: bool) -> None:
        self._expect_mix = expect_mix

    def set_batch_input_refs(self, refs: dict) -> None:
        """mix 场景注入 batch 引用（字段名 -> "${...}"），供 transform 从 io_state 解析。

        refs 来自 IR converter 切分出的 batch_schema.userFields（引用非流式源
        如 Start 的字段，含 #end_ 前缀的输出声明）。
        """
        self._batch_input_refs = {
            key: value
            for key, value in (refs or {}).items()
            if isinstance(value, str) and value.startswith("${")
        }

    def set_mix(self):
        if self._expect_mix is False:
            return
        super().set_mix()

    def _reset_stream_output(self) -> None:
        """清空末帧输出通道（ContextVar；外部 sub_stream patch 亦调用本方法）。"""
        set_stream_final_output(None)

    def _build_final_output(
        self,
        *,
        answer: str,
        node_id: Optional[str] = None,
        struct_answer: Any = None,
        user_fields: Optional[dict] = None,
    ) -> dict:
        result = {
            "answer": answer,
            "node_id": node_id,
            "node_type": self.node_type,
        }
        if struct_answer:
            result[ORIGIN_ANSWER] = struct_answer
        if self.output_mode is not None:
            result["output_mode"] = self.output_mode.value
        result["user_fields"] = user_fields
        return result

    def _stream_path_alive(self, session) -> bool:
        """判断 mix 流路径（collect/transform）是否还有可能启动。

        流路径仅在某个声明流生产者向本节点发出首帧后才启动（StreamActor.send
        以 first_frame 启动 stream_call），而首帧一旦发出，该生产者必然已进入
        ActorManager._active_producer_ids。因此若本节点的所有流生产者都从未
        产帧（分支未走到 / 执行了但零帧，其后发的 end_message 会被未启动的
        actor 丢弃），流路径必不到达，批路径无需等满 3s 协调超时。
        无法判断时保守返回 True（维持原 3s 等待）。
        """
        try:
            if session is None:
                return True
            inner = getattr(session, "_inner", None)
            actor_mgr = inner.actor_manager() if inner is not None else None
            if actor_mgr is None:
                return True
            node_id = session.get_component_id()
            producer_ids = (getattr(actor_mgr, "_consumer_dict", None) or {}).get(
                node_id
            )
            if not producer_ids:
                return False
            active = getattr(actor_mgr, "_active_producer_ids", None) or {}
            return any(pid in active for pid in producer_ids)
        except Exception:
            return True

    async def _mix_coordinate(
        self,
        key: str,
        inputs: dict,
        outputs: dict,
        session=None,
    ) -> tuple[dict, dict, bool]:
        """mix 协调：push 数据到 _mix_data，等待另一条路径。

        第二条路径（后 push 的）负责合并数据并消费 generator，
        第一条路径在收到完成信号后跳过。

        Args:
            key: 'batch'（批输入路径: invoke/stream）或 'stream'（流输入路径: collect/transform）
            inputs: 当前路径的输入
            outputs: 当前路径的输出

        Returns:
            (merged_inputs, merged_outputs, is_renderer)
            - is_renderer=True：调用方继续执行渲染
            - is_renderer=False：另一方已完成渲染，调用方应 return/return None
        """
        st = self._exec_state(session)
        if st.mix_render_complete:
            return inputs, outputs, False
        if not self._mix:
            return inputs, outputs, True

        if st.mix_condition is None:
            st.mix_condition = asyncio.Condition()

        async with st.mix_condition:
            # 上游 !2652：Pregel/异常路径可能传 None，此处归一为非 dict 值
            st.mix_data[key] = {
                "inputs": inputs if isinstance(inputs, dict) else {},
                "outputs": outputs if isinstance(outputs, dict) else {},
            }
            st.mix_push_count += 1
            if key == "batch":
                st.mix_batch_pushed = True
            st.mix_condition.notify_all()
            i_am_last = st.mix_push_count == 2

        # ——— 批路径：只注入数据，等待流路径渲染 ———
        if key == "batch":
            # 流路径必不到达（所有流生产者从未产帧）时跳过等待，
            # 否则结束节点会白等满 3s 协调超时（分支未走到场景）。
            wait_timeout = 3.0 if self._stream_path_alive(session) else 0.0
            async with st.mix_condition:
                if not st.mix_render_complete and wait_timeout > 0:
                    try:
                        await asyncio.wait_for(
                            st.mix_condition.wait(), timeout=wait_timeout
                        )
                    except asyncio.TimeoutError:
                        pass
            if st.mix_render_complete:
                return inputs, outputs, False
            # 超时回退：流路径未到达，批路径自己渲染
            merged_inputs, merged_outputs = self._merge_mix_data(st)
            async with st.mix_condition:
                st.mix_render_complete = True
                st.mix_condition.notify_all()
            self._mix = False
            if self._template:
                self._template._data_source_count = 1
            merged_inputs = await self._wrap_generators_for_replay(merged_inputs, key)
            return merged_inputs, merged_outputs, True

        # ——— 流路径：负责渲染 ———
        if i_am_last:
            # 批路径已 push，直接合并渲染
            pass  # 跳到下面的渲染逻辑
        else:
            # 不等 batch push — batch 值已从 state 注入 inputs（由 End.transform
            # 在调用 _mix_coordinate 前从 session.state() 解析），直接渲染。
            pass  # 跳到下面的渲染逻辑

        # 流路径渲染
        merged_inputs, merged_outputs = self._merge_mix_data(st)
        async with st.mix_condition:
            st.mix_render_complete = True
            st.mix_condition.notify_all()
        self._mix = False
        if self._template:
            self._template._data_source_count = 1
        merged_inputs = await self._wrap_generators_for_replay(merged_inputs, key)
        return merged_inputs, merged_outputs, True

    async def _wrap_generators_for_replay(self, inputs: dict, key: str) -> dict:
        """消费原始 AsyncGenerator，根据路径类型替换。

        批路径（key='batch'）：替换为字符串（引擎会序列化批路径输入，generator 无法 pickle）
        流路径（key='stream'）：替换为逐帧回放式 generator（保留流式输出）
        """
        for k, v in list(inputs.items()):
            if not isinstance(v, AsyncGenerator):
                continue
            if key == "batch":
                frames = []
                async for item in v:
                    frames.append(item)
                inputs[k] = "".join(frames)
            # stream path: keep live AsyncGenerator; super().transform() -> render_stream
            # drains it per-token. pre-consume would buffer the whole stream then
            # burst-replay (fake streaming).
        return inputs

    def _merge_mix_data(self, st: "_EndExecState") -> tuple[dict, dict]:
        """合并两路数据，batch 侧数据优先级高于 stream 侧（与原始逻辑一致）。"""
        def _as_dict(value) -> dict:
            return value if isinstance(value, dict) else {}

        # 上游 !2652：.get("inputs", {}) 在 key 存在且值为 None 时仍返回 None，
        # 必须再归一（执行期容器 st 承载，不落实例字段）
        stream_side = st.mix_data.get("stream") or {}
        batch_side = st.mix_data.get("batch") or {}
        stream_inputs = _as_dict(stream_side.get("inputs"))
        batch_inputs = _as_dict(batch_side.get("inputs"))
        stream_outputs = _as_dict(stream_side.get("outputs"))
        batch_outputs = _as_dict(batch_side.get("outputs"))
        return {**stream_inputs, **batch_inputs}, {**stream_outputs, **batch_outputs}

    def get_stream_output(self):
        """末帧输出经 ContextVar 通道（引擎 Vertex._post_stream 流耗尽后读取）。"""
        return get_stream_final_output()

    def _format_struct_answer(
        self, origin_output: str, struct_template: str, variables: dict[str, Any]
    ) -> str:
        """渲染结构化输出模板，返回 JSON 字符串"""
        if not struct_template:
            return ""
        # falsy 标量预字符串化：模板变量在 JSON 引号内，统一按旧架构
        # Python str 语义取值，避免容器/布尔/空数组渲染出 JSON 形态
        vars_copy = _stringify_template_vars(variables)
        vars_copy["_NODE_OUTPUT"] = (
            origin_output.get("answer", "")
            if isinstance(origin_output, dict)
            else origin_output
        )
        try:
            return TemplateUtils.render_template(struct_template, vars_copy)
        except Exception as e:
            workflow_logger.warning(
                "End struct template render failed: %s",
                str(e),
            )
            return ""

    async def invoke(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """
        执行 End 组件逻辑，在返回前处理父-子工作流记忆变量传递。

        增强功能包括：
        - 处理输入中的生成器值
        - 支持结构化输出
        """
        # 幂等保护：End 节点在 wait_for_all=False 时可能被 Pregel 引擎多次触发
        # （同一执行内按入边分别触发）；标志按 NodeSession 隔离，跨执行不复用
        st = self._exec_state(session)
        if st.invoke_executed:
            return {}
        st.invoke_executed = True
        set_stream_final_output(None)
        _current_exec_key.set(self._exec_key(session))
        self._prepare_render_state(st)

        # Pregel / 上游异常路径可能传入 None；后续 `x in inputs` 会抛
        # "argument of type 'NoneType' is not iterable"
        inputs = self._prepare_user_inputs(inputs)
        gen_out_to_in = build_output_to_input(inputs)

        # 处理生成器值
        inputs = await process_generator_values_of_output(
            inputs=inputs,
            out_to_in=gen_out_to_in,
            workflow_streaming_data=None,  # 非流式调用，不需要回调
        )
        inputs = self._normalize_inputs_dict(inputs)
        self._coalesce_none_leaves(inputs)

        outputs = {
            k[len(OUTPUT_PREFIX):]: v
            for k, v in inputs.items()
            if k.startswith(OUTPUT_PREFIX) and v is not None
        }

        # 移除输出数据标记
        _remove_output_data(inputs)

        # mix 模式协调
        inputs, outputs, _mix_i_am_renderer = await self._mix_coordinate(
            "batch", inputs, outputs, session
        )
        inputs = self._normalize_inputs_dict(inputs)
        outputs = self._normalize_inputs_dict(outputs)
        if not _mix_i_am_renderer:
            return None

        # 调用父类的invoke方法获取结果
        # 指定回复模板渲染在 agent-core：传按模板路径归一化的副本对齐旧架构
        # Python str 语义（False→"False"、dict→repr、[]→"[]"）；
        # 本地 inputs 保留原值供 user_fields 输出
        render_inputs = self._build_render_inputs(inputs)
        response = self._ensure_response_dict(await super().invoke(render_inputs, session, context))

        # 提取原始文本输出
        final_output = response.get("response", "")

        # 处理结构化输出：渲染模板得到 JSON 字符串
        struct_answer_str = ""
        if self.enable_struct_message and self.struct_output_template:
            struct_answer_str = self._format_struct_answer(
                final_output,
                self.struct_output_template,
                {**inputs, **response.get("output", {})},
            )
            # 将结构化输出添加到结果中
            if "output" not in response:
                response["output"] = {}
            response["output"]["struct_answer"] = struct_answer_str

        # 从 inputs 中提取 reasoning_content（think）
        think_content = inputs.get("_reasoning_content", "")
        if not think_content:
            # 检查 outputs 中是否有 reasoning_content
            for k, v in outputs.items():
                if k == "reasoning_content" and isinstance(v, str):
                    think_content = v
                    break

        # 构建最终输出结果
        inner_session = getattr(session, "_inner", None)
        node_id = getattr(inner_session.state(), "_node_id", None)
        query = session.get_global_state("query") or ""
        # outputs 来自 IR 中 outputs.userFields（#end_ 前缀映射），代表 End 节点最终输出，
        # 优先级高于 inputs（IR 的 inputs.userFields，仅作为兜底/原始引用）。
        # query 仅兜底：End 未配置 query 输出时才补用户输入，避免覆盖 End 固定值。
        user_fields = {**inputs, **outputs}
        user_fields.setdefault("query", query)

        # 构建带有 think 的 result（用于 message_end）
        result_with_think = get_output_data_with_metadata(
            answer=struct_answer_str if struct_answer_str else final_output,
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think=think_content,
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=final_output,
        )

        # 构建不带 think 的 result（用于 workflow_end）
        result_without_think = get_output_data_with_metadata(
            answer=struct_answer_str if struct_answer_str else final_output,
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think="",
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=final_output,
        )

        # 写入 CustomSchema 以产出与 stream() 等价的流式事件
        # 当 End 使用 INVOKE 能力时，需要通过 CustomSchema 输出 message_end 和 workflow_end
        # 否则下游（如 WorkflowWrapper）无法收到这些流式事件
        # 批处理模式不应有 PARTIAL_CONTENT
        await session.write_custom_stream(
            CustomSchema(type="message_end", index=1, data=result_with_think)
        )
        await session.write_custom_stream(
            CustomSchema(type="workflow_end", index=2, data=result_without_think)
        )

        # 写入最终输出到缓存
        set_stream_final_output(
            self._build_final_output(
                answer=struct_answer_str if struct_answer_str else final_output,
                node_id=node_id,
                struct_answer=final_output,
                user_fields=user_fields,
            )
        )

        # mix 模式：通知另一方渲染已完成
        if _mix_i_am_renderer and st.mix_condition is not None:
            async with st.mix_condition:
                st.mix_render_complete = True
                st.mix_condition.notify_all()

        return result_with_think

    async def stream(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> AsyncGenerator[Output, None]:
        """
        增强的流式输出处理，支持生成器值和结构化输出。
        """
        # 幂等保护：End 节点在 wait_for_all=False 时可能被 Pregel 引擎多次触发
        # （同一执行内按入边分别触发）；标志按 NodeSession 隔离，跨执行不复用
        st = self._exec_state(session)
        if st.stream_executed:
            return
        st.stream_executed = True
        set_stream_final_output(None)
        _current_exec_key.set(self._exec_key(session))
        self._prepare_render_state(st)

        # 与 invoke 对齐：None inputs / None 叶子统一兜底，避免 `x in None`
        inputs = self._prepare_user_inputs(inputs)
        gen_out_to_in = build_output_to_input(inputs)
        inputs = await process_generator_values_of_output(
            inputs=inputs, out_to_in=gen_out_to_in, workflow_streaming_data=None
        )
        inputs = self._normalize_inputs_dict(inputs)
        self._coalesce_none_leaves(inputs)
        outputs = {
            k[len(OUTPUT_PREFIX):]: v
            for k, v in inputs.items()
            if k.startswith(OUTPUT_PREFIX) and v is not None
        }
        _remove_output_data(inputs)

        # mix 模式协调
        inputs, outputs, _mix_i_am_renderer = await self._mix_coordinate(
            "batch", inputs, outputs, session
        )
        inputs = self._normalize_inputs_dict(inputs)
        outputs = self._normalize_inputs_dict(outputs)
        if not _mix_i_am_renderer:
            return

        # 调用父类的stream方法获取结果，并保存响应内容
        response_parts = []
        inner_session = getattr(session, "_inner", None)
        node_id = (
            getattr(inner_session.state(), "_node_id", None) if inner_session else None
        )
        query = session.get_global_state("query") or ""
        user_fields = {**inputs, **outputs}
        user_fields.setdefault("query", query)
        last_end_node_stream = None
        first_end_node_stream = True
        # 指定回复模板流式渲染在 agent-core：传按模板路径归一化的副本对齐
        # 旧架构 Python str 语义；本地 inputs 原值保留供 user_fields 输出
        render_inputs = self._build_render_inputs(inputs)
        async for output in super().stream(render_inputs, session, context):
            # 保存响应内容
            last_end_node_stream = output
            # payload 可能为 None；必须先 isinstance(dict) 再做 `in`，
            # 否则会抛 argument of type 'NoneType' is not iterable
            if _has_response_payload(output):
                response_parts.append(output.payload["response"])
                # 构建输出结果
                result = get_output_data_with_metadata(
                    answer=output.payload["response"],
                    node_id=node_id,
                    node_name=self.node_name or node_id,
                    node_type=self.node_type,
                    should_interrupt=self.end_interrupt,
                    outputs=user_fields,
                    output_mode=self.output_mode.value if self.output_mode else None,
                    delta_session=session,
                )
                if first_end_node_stream:
                    # 当模板以 {{...}} 开头时，旧框架 split 首元素为空字符串，
                    # 会作为 PARTIAL_CONTENT(answer="") 发送，充当流式起始标记
                    if self._should_emit_start_marker():
                        empty_result = get_output_data_with_metadata(
                            answer="",
                            node_id=node_id,
                            node_name=self.node_name,
                            node_type=self.node_type,
                            should_interrupt=self.end_interrupt,
                            outputs=user_fields,
                            output_mode=self.output_mode.value
                            if self.output_mode
                            else None,
                            delta_session=session,
                        )
                        yield OutputSchema(
                            type="end node stream", index=0, payload=empty_result
                        )
                    first_end_node_stream = False
                yield OutputSchema(
                    type=output.type, index=output.index + 1, payload=result
                )
            elif isinstance(output, dict):
                yield OutputSchema(
                    type=output.get("type", "end node stream"),
                    index=output.get("index", 0) + 1,
                    payload=output,
                )
            elif hasattr(output, "type") and hasattr(output, "payload"):
                # OutputSchema 但 payload 无 response（含 payload is None）：原样下发
                yield OutputSchema(
                    type=getattr(output, "type", "end node stream"),
                    index=getattr(output, "index", 0) + 1,
                    payload=output.payload if output.payload is not None else {},
                )
            else:
                yield OutputSchema(
                    type="end node stream",
                    index=0,
                    payload={"response": str(output) if output is not None else ""},
                )
        if last_end_node_stream and self._should_emit_end_marker():
            # 当模板以 {{...}} 结尾时，旧框架 split 末元素为空字符串，
            # 会作为 PARTIAL_CONTENT(answer="") 发送，充当流式结束标记
            empty_result = get_output_data_with_metadata(
                answer="",
                node_id=node_id,
                node_name=self.node_name,
                node_type=self.node_type,
                should_interrupt=self.end_interrupt,
                outputs=user_fields,
                output_mode=self.output_mode.value if self.output_mode else None,
                delta_session=session,
            )
            yield OutputSchema(
                type="end node stream",
                index=last_end_node_stream.index + 2,
                payload=empty_result,
            )

        # 添加结束节点最后的finish事件，带有完整的workflow输出信息
        if len(response_parts) == 1 and not isinstance(response_parts[0], str):
            response_value = response_parts[0]
        else:
            response_value = "".join(str(p) for p in response_parts)

        # 处理结构化输出：渲染模板得到 JSON 字符串
        struct_answer_str = ""
        if self.enable_struct_message and self.struct_output_template:
            struct_answer_str = self._format_struct_answer(
                response_value,
                self.struct_output_template,
                inputs if isinstance(inputs, dict) else {},
            )

        workflow_output = {
            "response": response_value,
            "struct_answer": struct_answer_str
            if (self.enable_struct_message and self.struct_output_template)
            else None,
        }

        # 从 inputs 中提取 reasoning_content（think）
        think_content = inputs.get("_reasoning_content", "")
        if not think_content:
            # 检查 outputs 中是否有 reasoning_content
            for k, v in outputs.items():
                if k == "reasoning_content" and isinstance(v, str):
                    think_content = v
                    break

        # 构建最终输出结果
        inner_session = getattr(session, "_inner", None)
        node_id = (
            getattr(inner_session.state(), "_node_id", None) if inner_session else None
        )
        query = session.get_global_state("query") or ""
        user_fields = {**inputs, **outputs}
        user_fields.setdefault("query", query)

        # 构建带有 think 的 result（用于 message_end）
        result_with_think = get_output_data_with_metadata(
            answer=struct_answer_str
            if struct_answer_str
            else workflow_output["response"],
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think=think_content,
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=workflow_output["response"],
        )

        # 构建不带 think 的 result（用于 workflow_end）
        result_without_think = get_output_data_with_metadata(
            answer=struct_answer_str
            if struct_answer_str
            else workflow_output["response"],
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think="",
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=workflow_output["response"],
        )

        # 发送事件 - message_end 带有 think，workflow_end 不带 think
        yield OutputSchema(type="message_end", index=0, payload=result_with_think)
        yield OutputSchema(type="workflow_end", index=1, payload=result_without_think)

        # 写入最终输出到缓存
        set_stream_final_output(
            self._build_final_output(
                answer=struct_answer_str
                if struct_answer_str
                else workflow_output["response"],
                node_id=node_id,
                struct_answer=workflow_output["response"],
                user_fields=user_fields,
            )
        )

        # mix 模式：通知另一方渲染已完成
        if _mix_i_am_renderer and st.mix_condition is not None:
            async with st.mix_condition:
                st.mix_render_complete = True
                st.mix_condition.notify_all()

    async def collect(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """
        流式输入聚合为批量输出（与 invoke 模式一致）。
        """
        # 幂等保护：End 节点在 wait_for_all=False 时可能被 Pregel 引擎多次触发
        # （同一执行内按入边分别触发）；标志按 NodeSession 隔离，跨执行不复用
        st = self._exec_state(session)
        if st.collect_executed:
            return None
        st.collect_executed = True
        set_stream_final_output(None)
        _current_exec_key.set(self._exec_key(session))
        self._prepare_render_state(st)
        # 聚合流式输入（必须先于 _extract_user_fields，见 _coerce_collect_inputs）
        outputs = {}
        final_inputs = await self._coerce_collect_inputs(inputs)

        # 聚合后统一过滤：整帧与生成器帧都不能把 FlowApi 内部增量字段带进回答、
        # user_fields 与结束事件（与 transform 路径一致）。就地替换，保持本方法
        # 原有的对输入字典的写入语义；同一源生成器复用同一个包装实例，保住
        # build_output_to_input / flow_record 依赖的别名身份（#end_ 去重）。
        if isinstance(final_inputs, dict):
            wrapped_by_source: dict[int, AsyncGenerator] = {}
            for key, value in list(final_inputs.items()):
                if isinstance(value, AsyncGenerator):
                    wrapped = wrapped_by_source.get(id(value))
                    if wrapped is None:
                        wrapped = _public_frame_generator(value)
                        wrapped_by_source[id(value)] = wrapped
                    final_inputs[key] = wrapped

        # 处理输入中的生成器值（与 invoke 一致）
        final_inputs = self._normalize_inputs_dict(final_inputs)
        self._apply_type_conversion(final_inputs)
        self._coalesce_none_leaves(final_inputs)
        gen_out_to_in = build_output_to_input(final_inputs)
        final_inputs = await process_generator_values_of_output(
            inputs=final_inputs,
            out_to_in=gen_out_to_in,
            workflow_streaming_data=None,
        )
        final_inputs = self._normalize_inputs_dict(final_inputs)
        self._coalesce_none_leaves(final_inputs)
        outputs = {
            k[len(OUTPUT_PREFIX):]: v
            for k, v in final_inputs.items()
            if k.startswith(OUTPUT_PREFIX) and v is not None
        }
        _remove_output_data(final_inputs)

        # mix 模式协调
        final_inputs, outputs, _mix_i_am_renderer = await self._mix_coordinate(
            "stream", final_inputs, outputs, session
        )
        final_inputs = self._normalize_inputs_dict(final_inputs)
        outputs = self._normalize_inputs_dict(outputs)
        if not _mix_i_am_renderer:
            return None

        # 调用父类的collect方法获取结果（与 invoke 一致）
        # 有模板分支走 agent-core _render,传归一化副本防模板吞 falsy 值。
        # 无模板分支不进 agent-core 的 extract_leaf_nodes（其入口
        # `if not data: return []` 在每层递归都丢 falsy 标量/空容器/
        # 含 falsy 叶子的子树）：studio 侧自展开叶子（falsy 安全版，
        # 路径格式对齐 agent-core format_path），产出与父类相同的
        # {"output": chunks} 结构，嵌套 falsy 与空容器兄弟节点不再被吞。
        if isinstance(final_inputs, dict) and not self._template:
            chunks = []
            for leaf_path, value in _collect_leaf_nodes_falsy_safe(final_inputs):
                if isinstance(value, AsyncGenerator):
                    async for frame in value:
                        chunks.append({leaf_path: frame})
                else:
                    chunks.append({leaf_path: value})
            response = {"output": chunks}
        else:
            _final_inputs_for_super = self._build_render_inputs(final_inputs)
            response = self._ensure_response_dict(
                await super().collect(_final_inputs_for_super, session, context)
            )

        # 提取原始文本输出
        final_output = response.get("response", "")

        # 处理结构化输出：渲染模板得到 JSON 字符串
        struct_answer_str = ""
        if self.enable_struct_message and self.struct_output_template:
            struct_answer_str = self._format_struct_answer(
                final_output,
                self.struct_output_template,
                {**final_inputs, **response.get("output", {})},
            )
            if "output" not in response:
                response["output"] = {}
            response["output"]["struct_answer"] = struct_answer_str

        # 从 inputs 中提取 reasoning_content（think）
        think_content = final_inputs.get("_reasoning_content", "")
        if not think_content:
            # 检查 outputs 中是否有 reasoning_content
            for k, v in outputs.items():
                if k == "reasoning_content" and isinstance(v, str):
                    think_content = v
                    break

        # 构建最终输出结果
        inner_session = getattr(session, "_inner", None)
        node_id = getattr(inner_session.state(), "_node_id", None)
        query = session.get_global_state("query") or ""
        user_fields = {**final_inputs, **outputs}
        user_fields.setdefault("query", query)

        # 构建带有 think 的 result（用于 message_end）
        result_with_think = get_output_data_with_metadata(
            answer=struct_answer_str if struct_answer_str else final_output,
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think=think_content,
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=final_output,
        )

        # 构建不带 think 的 result（用于 workflow_end）
        result_without_think = get_output_data_with_metadata(
            answer=struct_answer_str if struct_answer_str else final_output,
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think="",
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=final_output,
        )

        # 写入 CustomSchema 以产出流式事件（与 invoke 一致）
        await session.write_custom_stream(
            CustomSchema(type="message_end", index=1, data=result_with_think)
        )
        await session.write_custom_stream(
            CustomSchema(type="workflow_end", index=2, data=result_without_think)
        )

        # 写入最终输出到缓存
        set_stream_final_output(
            self._build_final_output(
                answer=struct_answer_str if struct_answer_str else final_output,
                node_id=node_id,
                struct_answer=final_output,
                user_fields=user_fields,
            )
        )

        # mix 模式：通知另一方渲染已完成
        if _mix_i_am_renderer and st.mix_condition is not None:
            async with st.mix_condition:
                st.mix_render_complete = True
                st.mix_condition.notify_all()

        return result_with_think

    @staticmethod
    async def _wrap_async_generator(gen, var_name: str, fill_count: int = 0):
        """将 async generator 每条 yield 值用 {var_name: value} 包裹；若生成器为空则补 fill_count 个 None"""
        has_value = False
        async for item in gen:
            has_value = True
            yield {var_name: item}
        if not has_value and fill_count > 0:
            for _ in range(fill_count):
                yield {var_name: None}

    def _wrap_template_variable_values(self, inputs: dict, fill_count: int = 0) -> None:
        """将模板变量的值用 {var_name: value} 格式包裹，使流式输出 answer 携带变量名"""
        if self._template is None or not isinstance(inputs, dict):
            return
        for i in self._template._variables_positions:
            var_name = self._template._segments[i]
            if var_name not in inputs:
                continue
            value = inputs[var_name]
            if inspect.isasyncgen(value) or hasattr(value, "__aiter__"):
                inputs[var_name] = self._wrap_async_generator(
                    value, var_name, fill_count
                )
            else:
                inputs[var_name] = {var_name: value}

    def _build_render_inputs(
        self,
        inputs: Any,
        *,
        wrap_plugin_values: bool = False,
        fill_count: int = 0,
    ) -> Any:
        """生成父类模板渲染入参，避免污染组件实际消费的原始 inputs。

        字符串化必须在插件流式包装（``{var_name: value}``）之前完成：
        先包装再 str() 会把内部包装 dict 变成文本，导致 TemplateProcessor
        丢失变量名帧。
        """
        if not isinstance(inputs, dict):
            return inputs
        render_inputs = (
            _stringify_template_vars(inputs, self._template)
            if self._template
            else inputs
        )
        if wrap_plugin_values:
            self._wrap_template_variable_values(render_inputs, fill_count)
        return render_inputs

    async def transform(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> AsyncGenerator[Output, None]:
        """
        流式输入输出转换（真流式实现）。
        流式输入通过 super().transform() 逐帧处理，普通内容帧即时 yield；
        每帧后检查中断状态，若中断则立即停止，不发送 message_end/workflow_end 等结束帧。
        """
        # 幂等保护：End 节点在 wait_for_all=False 时可能被 Pregel 引擎多次触发
        # （同一执行内按入边分别触发）；标志按 NodeSession 隔离，跨执行不复用
        st = self._exec_state(session)
        if st.transform_executed:
            return
        st.transform_executed = True

        # 开始时清空缓存（末帧 ContextVar 通道）
        set_stream_final_output(None)
        _current_exec_key.set(self._exec_key(session))
        self._prepare_render_state(st)

        # 提取上游节点的流式 metadata（由 FlowApi/FlowMcp 在 yield 中附带）
        # 流式连接下 __stream_metadata__ 会被引擎包装为 AsyncGenerator，需消费取最后一帧
        stream_metadata = None
        _meta_count = 0
        inputs = self._extract_user_fields(inputs)
        _raw_meta = inputs.pop("__stream_metadata__", None)
        if isinstance(_raw_meta, AsyncGenerator):
            _last_meta = None
            async for _meta_item in _raw_meta:
                _last_meta = _meta_item
                _meta_count += 1
            stream_metadata = _last_meta
        else:
            stream_metadata = _raw_meta

        # finish 模式：上游最后一帧是聚合结果，消费生成器并按帧数决定是否丢弃最后一帧
        # 只有帧数 == metadata 帧数的生成器才包含聚合帧（引擎对部分嵌套字段路由不到聚合帧）
        _is_finish = (
            isinstance(stream_metadata, dict)
            and stream_metadata.get("messages_type") == "finish"
        )
        if _is_finish and inputs and isinstance(inputs, dict):
            for k, v in list(inputs.items()):
                if isinstance(v, AsyncGenerator):
                    inputs[k] = _skip_last_generator(v, _meta_count)

        # 处理输入中的生成器值：包装为可中断的流式生成器（真流式，不预消费）
        outputs = {}
        _resolved_generators = {}
        # 声明为输出（#end_ 前缀）且由生成器喂入的字段名（去除前缀），
        # 消费后需用解析值回填 outputs。引擎可能把 X 与 #end_X 路由成同一生成器，
        # 也可能路由成两个独立生成器，故回填时两处都要查。
        _declared_output_names = []
        _reasoning_content = ""
        _reasoning_ref = {"value": _reasoning_content}
        if inputs and isinstance(inputs, dict):
            self._apply_type_conversion(inputs)
            # 非流式叶子的 None（如 memory.a[0].b 未命中）先兜成空串；
            # AsyncGenerator 不会被 _coalesce_none_leaves 碰到。
            self._coalesce_none_leaves(inputs)

            # 按生成器 id 分组：同一 AsyncGenerator 可能被多个键引用（answer/#end_answer）
            gen_to_keys = {}
            for k, v in inputs.items():
                if k == "reasoning_content" and isinstance(v, str):
                    _reasoning_content = v
                    _reasoning_ref["value"] = v
                if isinstance(v, AsyncGenerator):
                    gen_to_keys.setdefault(id(v), []).append(k)

            # 将所有 AsyncGenerator 包装为可中断生成器，多键引用共享同一包装实例
            for gen_id, keys in gen_to_keys.items():
                primary_key = next((x for x in keys if not x.startswith(OUTPUT_PREFIX)), keys[0])
                end_keys = [x for x in keys if x.startswith(OUTPUT_PREFIX)]
                gen = inputs[primary_key]

                def make_callback(primary_key, end_keys, is_reasoning):
                    def _cb(result):
                        _resolved_generators[primary_key] = result
                        for ek in end_keys:
                            _resolved_generators[ek] = result
                        if is_reasoning:
                            _reasoning_ref["value"] = result
                    return _cb

                is_reasoning = primary_key == "reasoning_content" or any("reasoning_content" in ek for ek in end_keys)
                _on_complete = make_callback(primary_key, end_keys, is_reasoning)
                wrapped = _interruptible_generator(
                    _public_frame_generator(gen), session, self._is_workflow_interrupted,
                    on_complete=_on_complete,
                )
                # 回写到组内所有键：任何仍指向原生成器的键都会绕过过滤与中断检查
                for key in keys:
                    inputs[key] = wrapped

            # 提取 outputs 中的非生成器值（输出字段以 #end_ 前缀标识）
            outputs = {
                k[len(OUTPUT_PREFIX):]: v
                for k, v in inputs.items()
                if k.startswith(OUTPUT_PREFIX) and v is not None and not isinstance(v, AsyncGenerator)
            }
            _gen_output_keys = [
                x for x in inputs.keys()
                if x.startswith(OUTPUT_PREFIX) and isinstance(inputs[x], AsyncGenerator)
            ]
            for k in _gen_output_keys:
                outputs[k[len(OUTPUT_PREFIX):]] = ""
            _declared_output_names = [k[len(OUTPUT_PREFIX):] for k in _gen_output_keys]
            _remove_output_data(inputs)

        # 从 state 解析 batch 字段（上游非流式节点已写入 state），注入 inputs。
        # 避免 _mix_coordinate 流路径等待 batch push（Pregel super-step barrier 导致
        # batch 路径延迟到 LLM 完成才 push）。
        # 引用来源是 set_batch_input_refs 注入的 batch 引用（End 节点顶层
        # inputs.userFields 的批源引用，含 #end_ 输出声明）：configs.userFields.inputs
        # 只是类型声明、无 value 键，按其取引用恒为空（原实现注入从未生效，
        # 导致流式下未赋值的 Start 引用字段从 user_fields 缺失）。
        # 注入到去前缀的顶层键：字段有值时直接可用，未赋值时兜底空串，
        # 保证输出字段存在（对齐非流式行为），同时避免 _render_stream 对
        # None 值等待超时。
        if self._mix and self._batch_input_refs:
            for _raw_key, _ref in self._batch_input_refs.items():
                _fid = (
                    _raw_key[len(OUTPUT_PREFIX):]
                    if _raw_key.startswith(OUTPUT_PREFIX)
                    else _raw_key
                )
                if not _fid or _fid in inputs:
                    continue
                if not (_ref.startswith("${") and _ref.endswith("}")):
                    continue
                # get_state_info 按点分路径读取上游节点输出；
                # 它内部处理了 Session/NodeSession 差异（Session 类本身没有 state()）。
                # 两种引用形态：
                # - ${MEMORY_VARIABLE.x}：记忆变量，Start 已写入 global_state
                #   （MEMORY_VARIABLE.x 键），走 global_state 路径；
                # - ${node.field}：io_state 的存储结构是单层 node id
                #   （set_outputs 经 update_by_id({node: data}) → update_dict
                #   合并后为 {node: data}，与 start.py/loop_set_variable.py 的
                #   读取前缀一致），引用 ${node_start.systemFields.query}
                #   对应的存储路径就是 io_state.node_start.systemFields.query
                #   —— 直接按 _origin 拼路径即可。
                _origin = _ref[2:-1]
                _val = None
                if _origin.startswith("MEMORY_VARIABLE."):
                    _val = get_state_info(session, f"global_state.{_origin}")
                    if _val is None:
                        # object/array 记忆变量：global_state 存 Start 归一的默认值
                        # （object 缺省为 None），物化后的子字段结构在 io_state 的
                        # node_start.userFields.memory 下 —— 回退查嵌套路径
                        # （单层 node id，同上）
                        _var = _origin[len("MEMORY_VARIABLE."):]
                        _val = get_state_info(
                            session,
                            f"io_state.node_start.userFields.memory.{_var}",
                        )
                else:
                    _val = get_state_info(session, f"io_state.{_origin}")
                if _val is not None:
                    inputs[_fid] = _val
            # 兜底：state 读取失败/未赋值时把缺失的 batch 字段设为空串，
            # 防止字段从 user_fields 缺失及 _render_stream 对 None 值等 5s 超时。
            # message_end 仍会从 origin_answer 带完整内容。
            for _raw_key in self._batch_input_refs:
                _fid = (
                    _raw_key[len(OUTPUT_PREFIX):]
                    if _raw_key.startswith(OUTPUT_PREFIX)
                    else _raw_key
                )
                if _fid and _fid not in inputs:
                    inputs[_fid] = ""

        # mix 模式协调
        inputs, outputs, _mix_i_am_renderer = await self._mix_coordinate(
            "stream", inputs, outputs, session
        )
        inputs = self._normalize_inputs_dict(inputs)
        outputs = self._normalize_inputs_dict(outputs)
        if not _mix_i_am_renderer:
            return

        # 从 __stream_metadata__ 中判断上游节点类型，决定是否需要 wrap answer
        _should_wrap = (
            isinstance(stream_metadata, dict)
            and stream_metadata.get("node_id") == "node_plugin"
        )

        # 仅当上游 node_id 为 node_plugin 时，包裹模板变量值使流式 answer 携带变量名。
        # 渲染副本必须在 _wrap 之前完成字符串化：否则 {var_name: value} 包装
        # 结构会被 str() 成文本，TemplateProcessor 丢失变量名帧。
        fill_count = max(_meta_count - 1, 0)
        render_inputs = self._build_render_inputs(
            inputs,
            wrap_plugin_values=_should_wrap,
            fill_count=fill_count,
        )
        # user_fields 沿用原 inputs 的包装行为（排除 AsyncGenerator），
        # 与渲染副本相互独立，避免为了渲染而修改实际消费的入参。
        if _should_wrap and isinstance(inputs, dict) and render_inputs is not inputs:
            self._wrap_template_variable_values(inputs, fill_count)

        # 在 _wrap 之后保存干净的输入值（排除 AsyncGenerator，用于构建 user_fields）
        if isinstance(inputs, dict):
            clean_input_values = {
                k: v for k, v in inputs.items()
                if not inspect.isasyncgen(v) and not hasattr(v, "__aiter__")
            }
        else:
            clean_input_values = {}
        response_parts = []
        inner_session = getattr(session, "_inner", None)
        node_id = (
            getattr(inner_session.state(), "_node_id", None) if inner_session else None
        )
        query = session.get_global_state("query") or ""
        user_fields = {**clean_input_values, **outputs}
        user_fields.setdefault("query", query)

        first_end_node_stream = True
        last_output_index = 0
        interrupted = False
        last_stream_output = None

        # 逐帧消费父类输出，即时 yield（真流式），每帧后检查中断状态
        # 指定回复模板流式渲染在 agent-core：render_inputs 已按模板路径做
        # Python str 归一，且保留了插件流式包装结构；本地 inputs 原值供
        # user_fields 输出。
        async for output in super().transform(render_inputs, session, context):
            # 每帧检查中断状态，若中断立即停止
            if self._is_workflow_interrupted(session):
                interrupted = True
                break

            # 处理 OutputSchema 类型输出（有 type 和 payload 属性，包含 response 字段）
            if _has_response_payload(output):
                response_parts.append(output.payload["response"])
                result = get_output_data_with_metadata(
                    answer=output.payload["response"],
                    node_id=node_id,
                    node_name=self.node_name,
                    node_type=self.node_type,
                    should_interrupt=self.end_interrupt,
                    outputs=user_fields,
                    output_mode=self.output_mode.value if self.output_mode else None,
                    delta_session=session,
                )
                if first_end_node_stream:
                    first_end_node_stream = False
                    # 当模板以 {{...}} 开头时，旧框架 split 首元素为空字符串，
                    # 会作为 PARTIAL_CONTENT(answer="") 发送，充当流式起始标记
                    if self._should_emit_start_marker():
                        empty_result = get_output_data_with_metadata(
                            answer="",
                            node_id=node_id,
                            node_name=self.node_name,
                            node_type=self.node_type,
                            should_interrupt=self.end_interrupt,
                            outputs=user_fields,
                            output_mode=self.output_mode.value
                            if self.output_mode
                            else None,
                            delta_session=session,
                        )
                        yield OutputSchema(
                            type="end node stream", index=0, payload=empty_result
                        )
                out_schema = OutputSchema(
                    type=output.type, index=output.index + 1, payload=result
                )
                last_output_index = output.index + 1
                last_stream_output = out_schema
                yield out_schema
            # 处理 dict 类型输出（父类无模板时返回的格式）
            elif isinstance(output, dict):
                # 提取 output 中的值作为响应内容
                if "output" in output:
                    output_data = output["output"]
                    if isinstance(output_data, dict):
                        for value in output_data.values():
                            response_parts.append(str(value))
                    else:
                        response_parts.append(str(output_data))
                output_index = output.get("index", 0)
                dict_schema = OutputSchema(
                    type="end node stream", index=output_index + 1, payload=output
                )
                last_output_index = output_index + 1
                last_stream_output = dict_schema
                yield dict_schema
            # 其他类型输出（兜底处理）
            else:
                other_type = getattr(output, "type", "end node stream")
                other_index = getattr(output, "index", 0)
                other_schema = OutputSchema(
                    type=other_type, index=other_index + 1, payload=output
                )
                last_output_index = other_index + 1
                last_stream_output = other_schema
                yield other_schema

        # 流式数据消费完毕后，检查中断状态，碰到中断时不执行 end 的流程
        if interrupted or self._is_workflow_interrupted(session):
            workflow_logger.info(
                "End transform skipped due to workflow interrupt (true streaming)",
                event_type=LogEventType.WORKFLOW_COMPONENT_END,
                component_id=session.get_component_id(),
                component_type_str="End",
                session_id=session.get_session_id(),
            )
            # mix 模式：通知另一方渲染已完成（即使中断也要通知，避免另一方死锁）
            if _mix_i_am_renderer and st.mix_condition is not None:
                async with st.mix_condition:
                    st.mix_render_complete = True
                    st.mix_condition.notify_all()
            return

        # 生成器消费完成后获取 reasoning_content 最终值
        _reasoning_content = _reasoning_ref["value"]

        # 将回调收集的生成器解析值合并回 outputs。
        # 回调故意只写入稳定的 _resolved_generators（不直接写 outputs）：outputs 之后会被
        # 重绑定（非生成器值字典推导）或在 mix 模式被 _mix_coordinate 替换为合并 dict，
        # 直接让回调写 outputs 会丢失这些值。这里在消费完成后显式合并到当前 outputs。
        # 引擎可能把输出变量 X 与 #end_X 路由为同一生成器（回调写入 #end_X），
        # 也可能路由为两个独立生成器（#end_X 的那个会被 _remove_output_data 移除而不消费，
        # 解析值落在主键 X 上），因此对每个声明输出两处都查。
        for _out_name in _declared_output_names:
            _resolved = _resolved_generators.get(OUTPUT_PREFIX + _out_name)
            if _resolved is None:
                _resolved = _resolved_generators.get(_out_name)
            if _resolved is not None:
                outputs[_out_name] = _resolved

        # 当模板以 {{...}} 结尾时，旧框架 split 末元素为空字符串，
        # 会作为 PARTIAL_CONTENT(answer="") 发送，充当流式结束标记
        if last_stream_output is not None and self._should_emit_end_marker():
            empty_result = get_output_data_with_metadata(
                answer="",
                node_id=node_id,
                node_name=self.node_name,
                node_type=self.node_type,
                should_interrupt=self.end_interrupt,
                outputs=user_fields,
                output_mode=self.output_mode.value if self.output_mode else None,
                delta_session=session,
            )
            yield OutputSchema(
                type="end node stream",
                index=last_output_index + 1,
                payload=empty_result,
            )

        # 将 reasoning_content 放回 inputs 供后续 think 字段构建使用
        if _reasoning_content and isinstance(inputs, dict):
            inputs["_reasoning_content"] = _reasoning_content

        # 拼接最终响应内容
        if len(response_parts) == 1 and not isinstance(response_parts[0], str):
            response_value = response_parts[0]
        else:
            response_value = "".join(str(p) for p in response_parts)

        # 处理结构化输出：从模板中提取变量名，然后用可用的数据填充
        template_vars = set()
        if self.struct_output_template:
            for match in _TEMPLATE_SPLIT_PATTERN.finditer(self.struct_output_template):
                var_name = match.group(1)[2:-2]  # 提取 {{var}} 中的 var
                if var_name:
                    template_vars.add(var_name)

        # 构建 inputs_for_struct：先添加非生成器的 inputs 值，再添加 user_fields，
        # 最后用 response_value 填充模板中引用但 inputs 和 user_fields 中不存在的变量
        inputs_for_struct = {}
        if isinstance(inputs, dict):
            for k, v in inputs.items():
                if not isinstance(v, AsyncGenerator):
                    inputs_for_struct[k] = v
        inputs_for_struct.update({**clean_input_values, **outputs})
        for var_name in template_vars:
            if var_name not in inputs_for_struct or inputs_for_struct.get(var_name) is None:
                inputs_for_struct[var_name] = response_value

        # 处理结构化输出
        struct_answer_str = ""
        if self.enable_struct_message and self.struct_output_template:
            struct_answer = {
                "struct_output_template": self.struct_output_template,
                "variables": inputs_for_struct,
            }
            yield OutputSchema(type="struct_output", index=0, payload=struct_answer)
            # 渲染结构化模板得到 JSON 字符串
            struct_answer_str = self._format_struct_answer(
                response_value,
                self.struct_output_template,
                inputs_for_struct,
            )

        workflow_output = {
            "response": response_value,
            "struct_answer": struct_answer_str if struct_answer_str else None,
        }

        # 从 inputs/outputs 中提取 reasoning_content（think 字段）
        think_content = ""
        if isinstance(inputs, dict):
            think_content = inputs.get("_reasoning_content", "")
        if not think_content:
            # 检查 outputs 中是否有 reasoning_content
            for k, v in outputs.items():
                if k == "reasoning_content" and isinstance(v, str):
                    think_content = v
                    break

        # 构建最终输出结果
        inner_session = getattr(session, "_inner", None)
        node_id = (
            getattr(inner_session.state(), "_node_id", None) if inner_session else None
        )
        query = session.get_global_state("query") or ""
        user_fields = {**clean_input_values, **outputs}
        user_fields.setdefault("query", query)

        # 构建带有 think 的 result（用于 message_end）
        result_with_think = get_output_data_with_metadata(
            answer=struct_answer_str
            if struct_answer_str
            else workflow_output["response"],
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think=think_content,
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=workflow_output["response"],
        )

        # 构建不带 think 的 result（用于 workflow_end）
        result_without_think = get_output_data_with_metadata(
            answer=struct_answer_str
            if struct_answer_str
            else workflow_output["response"],
            node_id=node_id,
            node_name=self.node_name,
            node_type=self.node_type,
            should_interrupt=self.end_interrupt,
            think="",
            outputs=user_fields,
            output_mode=self.output_mode.value if self.output_mode else None,
            struct_answer=workflow_output["response"],
        )

        # 防御性检查：发送最终结束帧前再次确认未中断
        if self._is_workflow_interrupted(session):
            if _mix_i_am_renderer and st.mix_condition is not None:
                async with st.mix_condition:
                    st.mix_render_complete = True
                    st.mix_condition.notify_all()
            return

        yield OutputSchema(type="message_end", index=0, payload=result_with_think)
        yield OutputSchema(type="workflow_end", index=1, payload=result_without_think)

        # 写入最终输出到缓存
        set_stream_final_output(
            self._build_final_output(
                answer=struct_answer_str
                if struct_answer_str
                else workflow_output["response"],
                node_id=node_id,
                struct_answer=workflow_output["response"],
                user_fields=user_fields,
            )
        )

        # mix 模式：通知另一方渲染已完成
        if _mix_i_am_renderer and st.mix_condition is not None:
            async with st.mix_condition:
                st.mix_render_complete = True
                st.mix_condition.notify_all()
