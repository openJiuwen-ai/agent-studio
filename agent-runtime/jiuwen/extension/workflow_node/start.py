#  Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.
"""
工作流起始节点模块

该模块提供了工作流起始节点的实现，主要负责处理工作流的输入验证、
默认值填充、全局变量处理、内存变量管理和会话级变量持久化等功能。

主要功能包括:
1. 输入参数验证和默认值填充
2. 会话级变量从 Redis 读取并合并到 memory
3. 内存变量管理和继承
4. 数据类型转换和格式化

类:
    Start: 工作流起始节点类

常量:
    USER_FIELDS: 用户字段标识
    SYSTEM_FIELDS: 系统字段标识
    PRE_DEFINED_FIELDS: 预定义字段标识
    MEMORY: 内存字段标识
    ASSIGNMENT: 赋值操作标识
    ASSIGNMENT_SESSION: 会话级别赋值
    ASSIGNMENT_PERMANENT: 永久级别赋值
    REDIS_GLOBAL_VALS_NAME: Redis全局值存储键名前缀
"""

import json
from copy import deepcopy
from enum import Enum
from typing import Any

from agent_runtime.common.config import settings
from redis_spi import accessor
from redis_spi.types import Duration
from agent_runtime.common.session_state_access import get_state_info
from jiuwen.extension.workflow_node.session_var_store import get_session_var_lock
from jiuwen.extension.workflow_node.utils import get_workflow_param
from jiuwen.orchestration.flow.constant import REQUEST_VARIABLES, get_type_default_value
from openjiuwen.core.common.logging import workflow_logger
from openjiuwen.core.context_engine.base import ModelContext
from openjiuwen.core.graph.executable import Input, Output
from openjiuwen.core.session.internal.workflow import NodeSession
from openjiuwen.core.session.node import Session
from openjiuwen.core.workflow import WorkflowComponent

USER_FIELDS = "userFields"
SYSTEM_FIELDS = "systemFields"
PRE_DEFINED_FIELDS = "preDefinedFields"
MEMORY = "memory"
ASSIGNMENT = "assignment"
ASSIGNMENT_SESSION = "session"
ASSIGNMENT_PERMANENT = "permanent"

# Redis存储相关常量
REDIS_GLOBAL_VALS_NAME = "global.vals"  # Redis全局值存储键名前缀
# 会话变量过期时间（秒），默认3天，通过 CONVERSATION_VARIABLE_STORE_TIME 环境变量配置
_DEFAULT_CONVERSATION_VARIABLE_TTL = settings.conversation_variable.ttl_seconds


class DataType(Enum):
    """支持的数据类型枚举"""

    INTEGER = "integer"
    BOOLEAN = "boolean"
    NUMBER = "number"
    STRING = "string"
    OBJECT = "object"
    ARRAY = "array"


def _to_boolean(value):
    """前端默认值输入框是纯文本,'false' 字符串必须解析为 False。

    裸 bool() 对任意非空字符串都返回 True,会把 "false" 默认值反转成 True。
    """
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def _to_number(value):
    """number 类型统一转 float。

    前端 JSON 数字(未填的输入框会提交 int 0)与默认值文本都要归一为
    float,否则 End 渲染出 "0"/"3" 而非现网的 "0.0"/"3.0"(Python str
    语义对齐旧架构 Double)。bool 不是合法 number 输入,抛异常由调用方
    保原值。
    """
    if isinstance(value, bool):
        raise ValueError(f"expect number, got boolean: {value!r}")
    return float(str(value).strip()) if isinstance(value, str) else float(value)


def _to_array(value):
    if isinstance(value, list):
        return value
    parsed = json.loads(value)
    if not isinstance(parsed, list):
        raise ValueError(f"expect JSON array, got: {value!r}")
    return parsed


def _to_object(value):
    if isinstance(value, dict):
        return value
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise ValueError(f"expect JSON object, got: {value!r}")
    return parsed


DATA_TYPE_CONVERSION = {
    DataType.INTEGER.value: int,
    DataType.BOOLEAN.value: _to_boolean,
    DataType.NUMBER.value: _to_number,     # 原 (float, int, complex) 是 tuple,不可调用
    DataType.STRING.value: str,
    DataType.OBJECT.value: _to_object,
    DataType.ARRAY.value: _to_array,       # 原 list() 会把 JSON 字符串拆成字符列表
}

# 非 string 类型空默认(None/'')归一为合法类型值:直接注入 '' 会让 Start 输出
# userFields 通过不了 openjiuwen IR 输出校验(json.loads('')/int('') 失败,
# 报 Incorrect type for key),object/array 空默认注入 {} / [] 后 End 节点
# _apply_type_conversion 会把空 dict/list 再转为空串输出。
_NON_STRING_EMPTY_DEFAULT = {
    DataType.INTEGER.value: 0,
    DataType.NUMBER.value: 0.0,
    DataType.BOOLEAN.value: False,
    DataType.OBJECT.value: {},
    DataType.ARRAY.value: [],
}


def _fallback_empty_default(data_type: str):
    """类型默认值配置未覆盖时的兜底空值。

    容器按调用新建：``_NON_STRING_EMPTY_DEFAULT`` 是模块级单例，直接返回
    其中的 ``{}``/``[]`` 会让调用方原地 append/update 污染全局默认值，
    同进程跨工作流、跨请求传播且不自愈（与
    ``get_type_default_value`` 深拷贝的动机一致）。
    """
    empty = _NON_STRING_EMPTY_DEFAULT.get(data_type, "")
    if isinstance(empty, dict):
        return {}
    if isinstance(empty, list):
        return []
    return empty


def _fill_object_default(schema: Any) -> dict:
    """按 object schema 递归填充子字段类型空值。

    对齐 openjiuwen 对节点输出的 _convert_object 行为:空 dict 会被按 schema
    递归填充(string -> '',integer -> 0,number -> 0.0,boolean -> False,
    array -> [],嵌套 object 递归)。默认值统一经 get_type_default_value 取值，
    使 workflow_constant.yaml 的定制配置对用户字段注入同样生效。
    """
    if not isinstance(schema, list):
        return {}
    result = {}
    for sub in schema:
        if not isinstance(sub, dict) or not sub.get("id"):
            continue
        sub_type = (sub.get("type") or "").lower()
        if sub_type == DataType.OBJECT.value:
            configured = get_type_default_value(DataType.OBJECT.value)
            if isinstance(configured, dict) and configured:
                result[sub["id"]] = configured
            else:
                result[sub["id"]] = _fill_object_default(sub.get("schema"))
        else:
            configured = get_type_default_value(sub_type)
            result[sub["id"]] = (
                configured
                if configured is not None
                else _fallback_empty_default(sub_type)
            )
    return result


class Start(WorkflowComponent):
    """
    工作流开始节点组件

    职责:
    1. 验证必需的输入变量
    2. 填充默认值
    3. 初始化工作流上下文
    4. 会话级变量从 Redis 读取并合并到 memory
    """

    def __init__(self, conf: dict):
        super().__init__()
        self._config = conf or {}
        self._node_name: str = self._config.get("name") or None

    async def invoke(
        self, inputs: Input, session: Session, context: ModelContext
    ) -> Output:
        """
        执行开始节点逻辑

        Args:
            inputs: 用户输入数据
            session: 工作流会话
            context: 模型上下文

        Returns:
            包含系统字段、用户字段和 memory 的输出字典
        """
        # 0. 获取 workflow_id 和 conversation_id
        workflow_id = self._get_workflow_id(inputs, session)
        conversation_id = self._get_conversation_id(inputs, session)

        # 1. 合并本轮 _request 中已声明的入参（先于默认值，避免默认值遮蔽真实输入）并校验必填字段
        effective_inputs = self._merge_request_inputs(inputs, session)
        self._validate_inputs(effective_inputs)

        # 2. 填充默认值
        inputs_with_defaults = self._fill_default_values(effective_inputs)

        # 3. 获取 preDefinedFields 中定义的会话级变量
        assignment_inputs = self._get_assignment_inputs()
        session_var_defs = self._extract_assignment_values(
            assignment_inputs, ASSIGNMENT_SESSION
        )

        # 4. 将会话级变量定义写入 global_state，供 SetVariable 节点使用
        if session_var_defs:
            inner_session = getattr(session, "_inner", None)
            node_id = getattr(inner_session.state(), "_node_id", None).split(".")[-1]
            node_session = NodeSession(inner_session.parent(), node_id)
            session_vars_config = {"_session_var_defs": session_var_defs}
            node_session.state().update_global(session_vars_config)

        # 5. 从 Redis 读取会话级变量值
        redis_session_vars = await self._get_redis_session_vars(
            workflow_id, conversation_id, session_var_defs
        )

        # 6. 构建 memory
        user_input_memory = self._user_input_memory_var(inputs)
        default_memory = dict(session_var_defs)
        memory = default_memory | redis_session_vars | user_input_memory

        # 7. 将 memory 写入 session 的 io_state，供后续节点通过 generate_value 读取
        inner_session = getattr(session, "_inner", None)
        node_id = getattr(inner_session.state(), "_node_id", None).split(".")[-1]
        node_session = NodeSession(inner_session.parent(), node_id)
        # 写入 io_state，memory 在 userFields 下面（路径格式: node_start.userFields.memory.var）
        node_session.state().set_outputs(
            {"userFields": {**inputs_with_defaults, "memory": memory}}
        )
        # 将 memory 变量写入 global_state，使 ${MEMORY_VARIABLE.xxx} 引用可解析
        # 只写入 preDefinedFields 中定义的记忆变量，排除输入参数
        if memory:
            memory_var_keys = self._get_predefined_var_keys()
            memory_global = {
                f"MEMORY_VARIABLE.{k}": v
                for k, v in memory.items()
                if k in memory_var_keys
            }
            if memory_global:
                node_session.state().update_global(memory_global)
        node_session.state().commit()

        # 8. 组装输出
        start_result = self._assemble_output(inputs_with_defaults, session)
        start_result["memory"] = memory
        # 引擎 _post_invoke 会用组件返回值覆盖 io_state：手动 set_outputs 写入的
        # userFields.memory（嵌套结构）会被顶层结构覆盖，下游 node_start.userFields.memory
        # 引用落空取到空串。返回值 userFields 同步并入 memory，保证两种引用路径
        # （顶层 node_start.memory.x 与嵌套 node_start.userFields.memory.x）都有值。
        if isinstance(start_result.get(USER_FIELDS), dict):
            start_result[USER_FIELDS]["memory"] = memory

        # 9. 将 userFields 写入 global_state，供下游交互组件（如 Questioner）中断时读取
        # 匹配旧框架 final_output 累积行为：旧框架中 Start 写入 final_output 后，
        # Questioner 中断不会覆盖，FINISH 保留了 Start 的 userFields
        user_fields = self._config.get(USER_FIELDS, {}).get("outputs", {})
        start_user_fields = {}
        if user_fields:
            for field in user_fields:
                start_user_fields[field.get("id", "")] = field.get("default_value", "")
            session.update_global_state({"start_user_fields": start_user_fields})

        # 10. user_input_memory有值，更新redis
        if user_input_memory:
            await self._save_redis_session_vars(
                workflow_id, conversation_id, session_var_defs, user_input_memory
            )

        return start_result

    def _get_assignment_inputs(self) -> dict:
        """
        获取节点赋值的 inputs 配置数据

        从工作流节点配置中提取 preDefinedFields.inputs 配置信息。

        Returns:
            dict: 赋值输入配置字典，如果没有配置则返回空列表
        """
        if self._config is None:
            return {}
        if PRE_DEFINED_FIELDS not in self._config:
            return {}
        if "inputs" not in self._config[PRE_DEFINED_FIELDS]:
            return {}
        return self._config[PRE_DEFINED_FIELDS]["inputs"]

    def _get_predefined_var_keys(self) -> set[str]:
        """
        从 preDefinedFields.inputs 中提取所有顶层记忆变量名

        遍历 preDefinedFields.inputs，对于 id 为 "memory" 的对象类型，
        提取其 schema 中每个字段的顶层 id（不递归展开 object 子字段）。

        Returns:
            set[str]: 记忆变量名集合
        """
        keys = set()
        assignment_inputs = self._get_assignment_inputs()
        for item in assignment_inputs:
            if isinstance(item, dict) and item.get("id") == MEMORY:
                for field in item.get("schema", []):
                    if isinstance(field, dict) and "id" in field:
                        keys.add(field["id"])
        return keys

    def _get_predefined_var_types(self) -> dict[str, str]:
        """从 preDefinedFields.inputs 提取顶层记忆变量的声明类型。

        Returns:
            dict[str, str]: {var_id: type}，仅顶层字段（不递归展开 object）。
        """
        types = {}
        assignment_inputs = self._get_assignment_inputs()
        for item in assignment_inputs:
            if isinstance(item, dict) and item.get("id") == MEMORY:
                for field in item.get("schema") or []:
                    if isinstance(field, dict) and "id" in field:
                        types[field["id"]] = field.get("type", DataType.STRING.value)
        return types

    @staticmethod
    def _extract_assignment_values(data, time_type: str) -> dict:
        """
        提取特定时间类型的赋值值数据定义

        从配置数据中提取指定时间类型（会话级或永久级）的变量定义，
        包括 id 和 default_value。

        Args:
            data: 配置数据，可以是列表、字典或其他类型
            time_type (str): 时间类型，必须是 ASSIGNMENT_SESSION 或 ASSIGNMENT_PERMANENT

        Returns:
            dict: 提取后的变量定义字典，格式为 {var_id: default_value}。
            空默认值统一为 None 且 key 保留(values_define 的成员资格是
            Redis 会话变量存取与 SetVariable 持久化的门控依据,
            key 缺失会导致跨轮丢值)。
        """
        result = {}
        if isinstance(data, list):
            for item in data:
                result.update(Start._extract_assignment_values(item, time_type))
        elif isinstance(data, dict):
            aging_level = data.get("aging_level")
            # 兼容：permanent 视同 session 处理
            if aging_level == ASSIGNMENT_PERMANENT:
                aging_level = ASSIGNMENT_SESSION
            if (
                data.get("storage_method") == ASSIGNMENT
                and aging_level == time_type
            ):
                var_id = data.get("id", "")
                if var_id:
                    data_type = (data.get("type") or "").lower()
                    default_val = data.get("default_value")
                    if data_type == DataType.ARRAY.value:
                        # 数组的 schema 是元素类型定义(标量或 object 皆同),
                        # default_value 在本层。空默认(None/''/'[]' 及各空写法)
                        # 物化为 [](旧架构语义:key 保留且值为空容器,渲染层
                        # '[]' 字面量),key 保留在 values_define —— Redis 会话
                        # 变量存取与 SetVariable 持久化都以 values_define 成员
                        # 为门控,key 缺失会导致跨轮丢值
                        converted = Start._transform_type(
                            data_type, default_val, var_id
                        )
                        # 类型默认值配置缺 array 键或显式配 null 时
                        # _transform_type 返回 None；此处兜底空 list，避免
                        # 下游对 memory.a[0].b 一类下标引用对 None 取值抛
                        # TypeError（与上面 [] 物化语义一致）
                        result[var_id] = [] if converted is None else converted
                    elif data_type == DataType.OBJECT.value:
                        # 对象:整体 default_value 优先;空默认(None/''/'{}')
                        # 时从子字段按声明类型组装子字段类型默认值(旧架构
                        # 语义),不再把子字段平铺到顶层(旧 else 递归分支的
                        # 泄漏问题)
                        converted = Start._transform_type(
                            data_type, default_val, var_id
                        )
                        if not converted:
                            converted = Start._assemble_object_default(
                                data.get("schema", [])
                            )
                        result[var_id] = converted
                    elif "default_value" in data and "type" in data:
                        # 基本类型(string/integer/number/boolean)。按 type 分支
                        # 而非 schema 存在性,畸形 IR(标量带 schema)也能提取
                        result[var_id] = Start._transform_type(
                            data_type, default_val, var_id
                        )
            # 递归处理 schema
            if "schema" in data and not data.get("storage_method") == ASSIGNMENT:
                result.update(
                    Start._extract_assignment_values(data["schema"], time_type)
                )
        return result

    @staticmethod
    def _assemble_object_default(subfields: list) -> dict:
        """从子字段按声明类型组装 object 记忆变量的默认值。

        嵌套 object 优先取自身 default_value(与顶层语义一致),为空时才
        从子字段组装;子字段空默认按 TYPE_DEFAULT_VALUE_DICT 物化为类型
        默认值(integer→0,number→0.0,boolean→False,array→[]),与旧架构
        输出一致;string 空默认为 ''。schema 非法(None/非 list)
        容错为无子字段,与旧递归实现的容忍度一致。
        """
        if not isinstance(subfields, list):
            return {}
        assembled = {}
        for sub in subfields:
            if not isinstance(sub, dict) or not sub.get("id"):
                continue
            sub_type = (sub.get("type") or "string").lower()
            sub_default = sub.get("default_value")
            if sub_type == DataType.OBJECT.value:
                # 嵌套 object:自身默认优先(对齐顶层),为空才从子字段组装
                nested = Start._transform_type(sub_type, sub_default, sub["id"])
                if not nested:
                    nested = Start._assemble_object_default(
                        sub.get("schema", [])
                    )
                assembled[sub["id"]] = nested
            elif sub_type == DataType.ARRAY.value:
                # array 子字段空默认物化为 [](旧架构语义),非空按 JSON 解析;
                # 配置缺 array 默认键/配 null 时同样兜底空 list
                converted = Start._transform_type(
                    sub_type, sub_default, sub["id"]
                )
                assembled[sub["id"]] = [] if converted is None else converted
            else:
                # 标量子字段:空默认按类型物化(integer→0,number→0.0,
                # boolean→False,string→'')。None/'' 经 _transform_type
                # 的空默认归一得到类型默认值;非空按类型转换,转换失败
                # 保原值。0/False 是合法默认值,不做 falsy 丢弃。
                assembled[sub["id"]] = Start._transform_type(
                    sub_type, sub_default, sub["id"]
                )
        return assembled

    @staticmethod
    def _transform_type(data_type: str, data_value: Any, data_id: str = "") -> Any:
        """数据类型转换方法（含空默认类型归一）。

        空默认(None/'')按 TYPE_DEFAULT_VALUE_DICT 归一为类型默认值
        (string→'',integer→0,number→0.0,boolean→False,array→[],
        object→{} 或定制配置):记忆变量未填时 End/LLM 等节点经
        node_start.userFields.memory 引用拿到的是类型化默认值而非
        None,与旧架构行为一致。

        Args:
            data_type: 目标数据类型字符串
            data_value: 需要转换的输入值
            data_id: 数据项ID，用于错误信息

        Returns:
            转换后的数据值，转换失败时返回原值
        """
        res = data_value
        if data_value is None or data_value == "":
            # 统一入口已对容器默认值深拷贝（防跨请求污染全局单例）
            return get_type_default_value(data_type)
        try:
            conversion_func = DATA_TYPE_CONVERSION.get(data_type)
            if conversion_func:
                return conversion_func(data_value)
        except Exception as e:
            workflow_logger.error(
                f"Failed to transform start node vars type: {e}", exc_info=True
            )
        return res

    @staticmethod
    def convert_user_field_default(
        data_type: str, default_value: Any, schema: Any = None
    ) -> Any:
        """将 Start 用户字段默认值按声明类型归一为可注入 _request 的值。

        供 runner/handler 注入 Start 用户字段默认值前调用:所有类型字段都注入,
        用户未传时 End 节点 `${_request.xxx}` 能解析到类型正确的值而非 None
        (328d4923 修复本意,不区分字段类型)。
        空默认(None/'')按类型归一:string -> '',object -> 按 schema 填充子字段,
        array -> [],integer -> 0,number -> 0.0,boolean -> False;
        非空默认按类型转换(object/array 的 JSON 字符串解析为 dict/list)。
        """
        if data_type == DataType.STRING.value:
            if default_value is None or default_value == "":
                configured = get_type_default_value(data_type)
                return configured if configured is not None else ""
            return default_value
        converted = Start._transform_type(data_type, default_value, "")
        if data_type == DataType.OBJECT.value:
            if converted is None or converted == {}:
                return _fill_object_default(schema)
            return converted
        if converted is not None:
            return converted
        configured = get_type_default_value(data_type)
        return (
            configured
            if configured is not None
            else _fallback_empty_default(data_type)
        )

    @staticmethod
    async def _get_redis_session_vars(
        workflow_id: str, conversation_id: str, values_define: dict
    ) -> dict:
        """
        从 Redis 读取会话级变量值

        Args:
            workflow_id: 工作流 ID
            conversation_id: 会话 ID
            values_define: 变量定义字典，格式为 {var_id: default_value}

        Returns:
            dict: 从 Redis 读取的会话级变量值（仅包含 values_define 中定义的变量）
        """
        try:
            if not (workflow_id and conversation_id and values_define):
                return {}
            redis_client = accessor.get_redis()
            store_key = f"{REDIS_GLOBAL_VALS_NAME}.{workflow_id}.{conversation_id}"
            memory_values = await redis_client.get(store_key)
            if memory_values:
                # 处理 Redis 返回的 bytes 或 str 类型
                if isinstance(memory_values, bytes):
                    memory_values = memory_values.decode("utf-8")
                if isinstance(memory_values, str):
                    stored_data = json.loads(memory_values)
                    if isinstance(stored_data, dict):
                        # 只返回 values_define 中定义的变量，且使用 Redis 中的值
                        return {
                            k: stored_data.get(k, v) for k, v in values_define.items()
                        }
            return {}
        except Exception as e:
            workflow_logger.error(
                f"Failed to get session vars from redis: {e}", exc_info=True
            )
            return {}

    async def _save_redis_session_vars(
        self,
        workflow_id: str,
        conversation_id: str,
        values_define: dict,
        memory_vars: dict,
    ):
        """
        从 Redis 存入会话级变量值

        Args:
            workflow_id: 工作流 ID
            conversation_id: 会话 ID
            values_define: 变量定义字典，格式为 {var_id: default_value}
            memory_vars: 待存入的变量

        Returns:
            dict: 从 Redis 读取的会话级变量值（仅包含 values_define 中定义的变量）
        """
        try:
            if not (workflow_id and conversation_id and values_define):
                return None
            redis_client = accessor.get_redis()
            store_key = f"{REDIS_GLOBAL_VALS_NAME}.{workflow_id}.{conversation_id}"
            # 只存values_define中的变量和memory_vars中的值
            new_memory_vars = {
                k: memory_vars[k] for k in values_define if k in memory_vars
            }

            # 读取 → 合并 → 写入必须与变量赋值节点共用同一把锁：并发写者
            # 对同一 blob 的非原子读改写会丢失更新。
            async with get_session_var_lock(store_key):
                old_values = await self._get_redis_session_vars(
                    workflow_id, conversation_id, values_define
                )
                if old_values:
                    # 合并数据
                    new_memory_vars = {**old_values, **new_memory_vars}
                await redis_client.set(
                    store_key, json.dumps(new_memory_vars, ensure_ascii=False),
                    duration=Duration.seconds(_DEFAULT_CONVERSATION_VARIABLE_TTL),
                )
        except Exception as e:
            workflow_logger.error(
                f"Failed to save memory vars to redis: {e}", exc_info=True
            )
            return {}

    def _user_input_memory_var(self, inputs: dict) -> dict:
        """
        提取用户输入中的内存变量

        从用户输入中提取当前应该存入内存的变量，
        排除已知的系统字段和不需要内存化的字段。

        Args:
            inputs: 用户输入字典

        Returns:
            dict: 内存变量字典，键为变量名，值为变量值
        """
        # 排除不需要存储为内存变量的字段
        not_vars = ["query", "sys", "conversationId", "userId", "conversationHistory"]
        global_vars = inputs.get("global_variables") or {}
        # 按记忆变量声明类型强转上报值：前端未填的数字/布尔输入框会以
        # JS 默认值提交（number 类型传 0 而非 0.0），原样并入会覆盖
        # 类型默认值，导致渲染 "0" 而非 "0.0"。
        var_types = self._get_predefined_var_types()
        memory_variables = {}
        for key, value in global_vars.items():
            if key in not_vars:
                continue
            if key in var_types:
                # 结构值（dict/list）不做强转：string 声明收到对象/数组时
                # str() 会产出 Python repr（"{'a': 1}"，单引号非 JSON），
                # 静默污染 memory 并随渲染向下游传播（json.loads 失败）；
                # object/array 声明收到对应容器是正常输入，不应告警。
                declared_type = str(var_types[key]).lower()
                if isinstance(value, (dict, list)):
                    same_container_type = (
                        isinstance(value, dict)
                        and declared_type == DataType.OBJECT.value
                    ) or (
                        isinstance(value, list)
                        and declared_type == DataType.ARRAY.value
                    )
                    if not same_container_type:
                        workflow_logger.warning(
                            "global variable %r declared as %r but got %s value; "
                            "pass through without coercion",
                            key, var_types[key], type(value).__name__,
                        )
                    memory_variables[key] = value
                else:
                    memory_variables[key] = Start._transform_type(
                        var_types[key], value, key
                    )
            else:
                memory_variables[key] = value
        return memory_variables

    def _get_workflow_id(self, inputs: Input, session: Session) -> str:
        """获取 workflow_id"""
        # 优先从 global_state 获取
        workflow_id = get_workflow_param(session, "workflow_id")
        if workflow_id:
            return workflow_id
        # 从 session.get_workflow_id() 获取
        if hasattr(session, "get_workflow_id"):
            workflow_id = session.get_workflow_id()
            if workflow_id:
                return workflow_id
        # 从 inputs 的 global_variables 中获取
        global_variables = (
            inputs.get("global_variables", {}) if isinstance(inputs, dict) else {}
        )
        if isinstance(global_variables, dict):
            app_id = global_variables.get("appId")
            if app_id:
                return app_id
        return ""

    def _get_conversation_id(self, inputs: Input, session: Session) -> str:
        """获取 conversation_id"""
        # 优先从 global_state 获取
        conversation_id = get_workflow_param(session, "conversation_id")
        if conversation_id:
            return conversation_id
        # 从 session.get_session_id() 获取
        if hasattr(session, "get_session_id"):
            conversation_id = session.get_session_id()
            if conversation_id:
                return conversation_id
        # 从 inputs 的 global_variables 中获取
        global_variables = (
            inputs.get("global_variables", {}) if isinstance(inputs, dict) else {}
        )
        if isinstance(global_variables, dict):
            conv_id = global_variables.get("conversationId")
            if conv_id:
                return conv_id
        return ""

    def _validate_inputs(self, inputs: dict) -> None:
        """验证必需的输入变量"""
        user_defined_variables = self._config.get(USER_FIELDS, {}).get("inputs", [])
        variables_not_given = []
        for variable in [
            var for var in user_defined_variables if var.get("required", False)
        ]:
            variable_name = variable.get("id", "")
            if variable_name not in inputs:
                variables_not_given.append(variable_name)

        if variables_not_given:
            raise ValueError(f"Missing required variables: {variables_not_given}")

    def _fill_default_values(self, inputs: dict) -> dict:
        """填充默认值"""
        user_defined_variables = self._config.get(USER_FIELDS, {}).get("inputs", [])
        default_maps = {
            var["id"]: var["default_value"]
            for var in user_defined_variables
            if "id" in var
            and var.get("default_value") is not None
            and var.get("default_value") != ""
        }
        if not inputs:
            return default_maps
        # 合并默认值与输入：对有默认值的字段，None 不覆盖默认值
        # 背景：控制器调用子工作流时，openjiuwen schema 解析会给未赋值的用户字段填充 None，
        # 直接用 default_maps | inputs 会导致 None 覆盖默认值
        result = dict(default_maps)
        for key, value in inputs.items():
            if key in default_maps and value is None:
                continue
            result[key] = value
        return result

    @staticmethod
    def _is_root_workflow(session: Session) -> bool:
        """仅根工作流(depth==0 且为整数)返回 True。

        复用 flow_message.py 的取法:session._inner.workflow_nesting_depth()。
        严格限制返回值类型为 int,避免 bool 子类(False == 0)误判为根。
        前置 _request 合并是本次新增行为,无法判定嵌套层级时不扩大生效
        范围(保守返回 False,跳过合并)。
        """
        inner_session = getattr(session, "_inner", None)
        depth_getter = getattr(inner_session, "workflow_nesting_depth", None)
        if not callable(depth_getter):
            return False
        try:
            depth = depth_getter()
            return type(depth) is int and depth == 0
        except Exception:
            return False

    def _merge_request_inputs(self, inputs: dict, session: Session) -> dict:
        """将本轮 _request 中 Start 已声明的入参合并到直接输入。

        仅对根工作流(depth==0)Start 生效。子工作流经 SubWorkflow 作用域
        继承父 _request 同名值,若在默认值填充前合并,会遮蔽子工作流默认值,
        故子工作流直接返回原输入深拷贝,不参与前置合并。

        根工作流优先级:直接输入有效值 > _request 同名非 None 值 > Start 默认值。
        只允许 Start 声明的用户字段从 _request 进入,避免未声明字段泄漏；
        顶层已有非 None 值时不覆盖；_request 值为 None 时不覆盖；
        用 is None 判据而非真值判断,保留 False/0/空集合等合法假值。
        """
        merged_inputs = deepcopy(inputs or {})

        if not self._is_root_workflow(session):
            return merged_inputs

        request_inputs = get_workflow_param(session, REQUEST_VARIABLES) or {}

        declared_fields = self._config.get(USER_FIELDS, {}).get("inputs", [])
        declared_ids = {
            field.get("id")
            for field in declared_fields
            if isinstance(field, dict) and field.get("id")
        }

        for field_id in declared_ids:
            direct_value = merged_inputs.get(field_id)
            request_has_value = (
                field_id in request_inputs
                and request_inputs[field_id] is not None
            )
            if (field_id not in merged_inputs or direct_value is None) and request_has_value:
                merged_inputs[field_id] = request_inputs[field_id]

        return merged_inputs

    @staticmethod
    def _assemble_output(inputs: dict, session: Session) -> dict:
        """组装输出，分离系统字段和用户字段"""
        io_state = get_state_info(session, "io_state") or {}
        envs = get_workflow_param(session, REQUEST_VARIABLES) or {}
        inputs_copy = deepcopy(inputs)
        inputs_copy.pop("sys", None)
        # _REQUEST 补充 inputs 中缺失或值为 null 的字段（openjiuwen schema 解析会给未赋值的
        # 用户字段填充 null，需要用 _REQUEST 中的实际值覆盖）；
        # 不覆盖已有非空值（避免并行相同子工作流共享 global_state[_REQUEST] 时数据污染）；
        # 布尔类型字段特殊处理：False 是有效值不应被覆盖
        for key, value in envs.items():
            if key not in inputs_copy or inputs_copy[key] is None:
                inputs_copy[key] = value
        # 当前用户输入加入历史
        # deepcopy sys 以避免直接 mutate session 内部状态：get_state_info 返回的是
        # 底层 dict 的直接引用，否则 conversationHistory 的 append 会污染同轮/跨轮的
        # session 内部历史（回归 bug）
        sys = deepcopy(io_state.get("global_variables", {}).get("sys", {}))
        sys.get("conversationHistory", []).append(
            {"role": "user", "content": inputs_copy.get("query", "")}
        )
        # 优先使用 inputs_copy（当前轮次的新输入），fallback 到 io_state（checkpoint 恢复的旧值）
        # 修复：恢复场景下 io_state.get("query") 保留的是首轮旧值，会覆盖当前轮次的新 query
        resolved_query = inputs_copy.get("query", "") or io_state.get("query", "")
        return {
            SYSTEM_FIELDS: {
                "query": resolved_query,
                "dialogueHistory": io_state.get("dialogueHistory", []),
                "sys": sys,
                "conversationHistory": sys.get("conversationHistory", []),
            },
            USER_FIELDS: inputs_copy,
        }
