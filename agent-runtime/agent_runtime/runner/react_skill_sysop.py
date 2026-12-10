# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""ReAct 单智能体 skill 工具的 SysOperation 注册（local / sandbox 双模式）。

issue #1824：历史实现写死 ``OperationMode.LOCAL``，既无法使用沙箱，也不读任何
沙箱配置。本模块把运行模式收敛为显式开关 ``REACT_SKILL_EXEC_MODE``：

- ``local``（默认）：与历史行为完全一致——宿主机本地执行，不读沙箱配置，
  不加执行闸门与路径边界，保持既有部署兼容。
- ``sandbox``：skill 工具在沙箱内执行；未配置 ``SECURITY_SANDBOX_SERVER`` 时
  请求直接报错，不静默回退本地。
- ``auto``：配置了 ``SECURITY_SANDBOX_SERVER`` 走沙箱，否则本地。

沙箱模式与本地模式的三点结构差异（详见各函数注释）：

1. 卡片必须带 ``gateway_config``，且 ``isolation.prefix`` 需按 agent 区分，
   否则与启动时注册的 ``flow_code_sandbox_sys_op`` 撞 isolation key，框架对
   "同 key、不同 op id" 直接抛错，工具一个都注册不上；
2. skill 文件在宿主机本地盘，必须逐文件上传到容器内 per-agent 目录，系统
   提示词使用容器路径；
3. ``init_cwd`` 在沙箱下无效，cwd 只能由工具参数传入。
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
from typing import Optional, Sequence, Tuple

from openjiuwen.core.common.logging import workflow_logger

EXEC_MODE_LOCAL = "local"
EXEC_MODE_SANDBOX = "sandbox"
EXEC_MODE_AUTO = "auto"

# 框架按 {card.id}.{op_type}.{method} 自动注册的 skill 工具，local 与 sandbox
# 两种模式的 tool id 规则一致。
SKILL_TOOL_NAMES: Tuple[Tuple[str, str], ...] = (
    ("fs", "read_file"),
    ("code", "execute_code"),
    ("shell", "execute_cmd"),
)

# 容器内 skill 根目录。jiuwenbox 默认策略下 /tmp、/home 是沙箱生命周期内可写
# 目录（/、/etc、/usr 只读）；aio 沙箱同样以 /tmp 为可写工作区。
SANDBOX_SKILL_ROOT = "/tmp/agent-studio/react-skills"

# StatusCode.SUCCESS.code；上传结果 code 非 0 即失败。
_SUCCESS_CODE = 0

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_UNSAFE_SEGMENT_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]")


def resolve_exec_mode(settings) -> str:
    """把 ``REACT_SKILL_EXEC_MODE`` 解析为实际运行模式（local / sandbox）。

    显式 ``sandbox`` 但未配置沙箱服务器时抛错：调用方转成请求错误，不回退本地。
    """
    mode = settings.react_skill.exec_mode
    sandbox_configured = bool((settings.security_sandbox.server or "").strip())
    if mode == EXEC_MODE_SANDBOX and not sandbox_configured:
        raise RuntimeError(
            "REACT_SKILL_EXEC_MODE=sandbox requires SECURITY_SANDBOX_SERVER to be configured"
        )
    if mode == EXEC_MODE_SANDBOX or (mode == EXEC_MODE_AUTO and sandbox_configured):
        return EXEC_MODE_SANDBOX
    return EXEC_MODE_LOCAL


def safe_agent_segment(agent_id: str) -> str:
    """把 agent_id 转成可安全用于容器路径与隔离前缀的片段。

    agent_id 来自 IR，理论上由后端生成（UUID），但仍按不可信输入处理：含
    ``/``、``..`` 等字符时改写并追加摘要，避免容器路径穿越或不同 agent 撞名。
    """
    raw = str(agent_id or "react_agent")
    if _SAFE_SEGMENT_RE.match(raw) and raw not in (".", ".."):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    cleaned = _UNSAFE_SEGMENT_CHARS_RE.sub("_", raw)[:48] or "agent"
    return f"{cleaned}-{digest}"


def sandbox_skill_dir(agent_id: str) -> str:
    """返回该 agent 在沙箱内的 skill 根目录（提示词与上传共用）。"""
    return posixpath.join(SANDBOX_SKILL_ROOT, safe_agent_segment(agent_id))


def is_safe_skill_name(name) -> bool:
    """skill 名必须是单个路径片段。

    含 ``/``、``\\``、``..`` 的名字既不对应真实 skill 目录，又会让提示词路径与
    上传目标越出 skill 根目录（沙箱模式下等于把宿主机任意目录搬进沙箱）。
    """
    if not isinstance(name, str) or not name or name in (".", ".."):
        return False
    return not any(ch in name for ch in ("/", "\\", "\x00"))


def build_sandbox_card(sys_op_id: str, agent_id: str, settings):
    """按 ``settings.security_sandbox.*`` 构造 per-agent 沙箱卡片。

    ``isolation.prefix`` 按 agent 区分：启动时注册的 ``flow_code_sandbox_sys_op``
    无 prefix（key 为 ``system_pre_deploy_{type}_system``），per-agent 卡若也不带
    prefix 会撞 key 并被框架拒绝。

    scope 固定 SYSTEM（每 agent 一个沙箱）：框架在 operation 实例上缓存已解析
    isolation key 的 gateway client，而 operation 实例随卡片常驻进程级
    resource_mgr。卡片按 agent 复用且不 remove（见 register_skill_tools）时，
    SESSION scope 会把首个会话的 key 钉死给后续所有会话，实际仍是跨会话共用，
    只会造成"已按会话隔离"的错觉。
    """
    from openjiuwen.core.sys_operation import OperationMode, SysOperationCard
    from openjiuwen.core.sys_operation.config import (
        ContainerScope,
        PreDeployLauncherConfig,
        SandboxGatewayConfig,
        SandboxIsolationConfig,
    )

    sandbox = settings.security_sandbox
    if sandbox.scope == "session":
        workflow_logger.warning(
            "SECURITY_SANDBOX_SCOPE=session is not supported for ReAct skill tools; "
            "using per-agent (system) sandbox isolation"
        )
    return SysOperationCard(
        id=sys_op_id,
        mode=OperationMode.SANDBOX,
        gateway_config=SandboxGatewayConfig(
            isolation=SandboxIsolationConfig(
                container_scope=ContainerScope.SYSTEM,
                prefix=f"react-skill-{safe_agent_segment(agent_id)}-",
            ),
            launcher_config=PreDeployLauncherConfig(
                base_url=sandbox.server,
                sandbox_type=sandbox.sandbox_type,
                idle_ttl_seconds=sandbox.idle_ttl_seconds,
            ),
            timeout_seconds=sandbox.timeout_seconds,
        ),
    )


async def upload_skills_to_sandbox(
    fs_op,
    skill_work_dir: str,
    container_dir: str,
    skill_names: Optional[Sequence[str]] = None,
) -> int:
    """把本地 skill 目录逐文件上传到容器目录，返回上传文件数。

    - ``skill_names`` 为空时上传 ``skill_work_dir`` 整棵树；否则每个名字对应
      ``skill_work_dir/{name}`` → ``container_dir/{name}``。
    - 本地目录不存在只记 warning（与本地模式"下载失败后模型读不到"一致）；
      上传本身失败则抛错，由调用方转成请求错误——沙箱不可用时不静默降级到
      宿主机执行。
    - 每次请求都 ``overwrite=True`` 重传：skill 包内容是唯一事实源，模型在
      沙箱里对 skill 目录的改动不应跨轮保留。
    """
    roots = [(skill_work_dir, container_dir)]
    if skill_names:
        roots = []
        for name in skill_names:
            if not is_safe_skill_name(name):
                workflow_logger.warning(f"[SkillUpload] skip skill with unsafe name: {name!r}")
                continue
            roots.append(
                (os.path.join(skill_work_dir, name), posixpath.join(container_dir, name))
            )

    uploaded = 0
    for local_root, container_root in roots:
        if not os.path.isdir(local_root):
            workflow_logger.warning(f"[SkillUpload] local skill directory not found: {local_root}")
            continue
        for dirpath, _dirnames, filenames in os.walk(local_root):
            for filename in filenames:
                local_path = os.path.join(dirpath, filename)
                # 只传普通文件：跳过符号链接等特殊文件，避免把宿主机其他路径的
                # 内容带进沙箱。
                if os.path.islink(local_path) or not os.path.isfile(local_path):
                    continue
                relative = os.path.relpath(local_path, local_root).replace(os.sep, "/")
                target_path = posixpath.join(container_root, relative)
                result = await fs_op.upload_file(
                    local_path=local_path,
                    target_path=target_path,
                    overwrite=True,
                )
                code = getattr(result, "code", _SUCCESS_CODE)
                if code != _SUCCESS_CODE:
                    raise RuntimeError(
                        f"Failed to upload skill file to sandbox: {target_path} "
                        f"(code={code}, message={getattr(result, 'message', '')})"
                    )
                uploaded += 1
    workflow_logger.info(
        f"[SkillUpload] uploaded {uploaded} file(s) to sandbox dir {container_dir}"
    )
    return uploaded


def _register_local_tools(agent, agent_id: str, sys_op_id: str, skill_work_dir: str) -> None:
    """本地模式：与历史实现一致（LOCAL 卡片、无 work_config、三个工具全注册）。"""
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.sys_operation import OperationMode, SysOperationCard
    from openjiuwen.core.sys_operation.cwd import init_cwd

    # 设置 read_file 的工作目录
    if skill_work_dir:
        init_cwd(skill_work_dir)

    card = SysOperationCard(id=sys_op_id, mode=OperationMode.LOCAL)
    add_result = Runner.resource_mgr.add_sys_operation(card, tag=agent_id)
    if not add_result.is_ok() and "resource already exist" not in str(add_result.error()):
        workflow_logger.warning(f"Failed to add sys_operation: {add_result.error()}")
        return

    # 框架自动注册了 read_file 等工具，将 skill 所需工具添加到 ability_manager
    for op_type, method_name in SKILL_TOOL_NAMES:
        tool_id = SysOperationCard.generate_tool_id(sys_op_id, op_type, method_name)
        tool = Runner.resource_mgr.get_tool(tool_id, tag=agent_id)
        if tool is not None:
            agent.ability_manager.add(tool.card)
            workflow_logger.info(f"Registered skill tool: {tool_id}")
        else:
            workflow_logger.warning(f"Skill tool not found after sys_operation registration: {tool_id}")


async def _register_sandbox_tools(
    agent,
    agent_id: str,
    sys_op_id: str,
    skill_work_dir: str,
    skill_names: Optional[Sequence[str]],
    settings,
) -> None:
    """沙箱模式：注册 per-agent 沙箱卡片 → 上传 skill 文件 → 挂载三个工具。

    任何一步失败都向上抛（fail-closed）：沙箱不可用时不能让工具悄悄落回宿主机。
    """
    from openjiuwen.core.runner import Runner
    from openjiuwen.core.sys_operation import OperationMode, SysOperationCard
    # 沙箱 provider（jiuwenbox / aio）靠扩展包导入副作用注册；服务端 lifespan 已
    # 导入过，此处幂等兜底，避免非 HTTP 入口下 provider 缺失。
    from openjiuwen.extensions.sys_operation.sandbox import providers as _  # noqa: F401

    card = build_sandbox_card(sys_op_id, agent_id, settings)
    add_result = Runner.resource_mgr.add_sys_operation(card, tag=agent_id)
    if not add_result.is_ok() and "resource already exist" not in str(add_result.error()):
        raise RuntimeError(f"Failed to add sandbox sys_operation {sys_op_id}: {add_result.error()}")

    sys_op = Runner.resource_mgr.get_sys_operation(sys_op_id, tag=agent_id)
    if sys_op is None:
        raise RuntimeError(f"Sandbox sys_operation {sys_op_id} not found after registration")
    if sys_op.mode != OperationMode.SANDBOX:
        # 同 id 已被另一种模式占用（仅在运行中改 REACT_SKILL_EXEC_MODE 时出现）。
        # 不能 remove 后重注册：并发请求可能正在使用这张卡。
        raise RuntimeError(
            f"sys_operation {sys_op_id} is already registered with mode={sys_op.mode}; "
            "restart the runtime to apply REACT_SKILL_EXEC_MODE"
        )

    fs_op = sys_op.fs()
    if fs_op is None:
        raise RuntimeError(f"Sandbox fs operation is unavailable for {sys_op_id}")

    await upload_skills_to_sandbox(
        fs_op,
        skill_work_dir,
        sandbox_skill_dir(agent_id),
        skill_names,
    )

    for op_type, method_name in SKILL_TOOL_NAMES:
        tool_id = SysOperationCard.generate_tool_id(sys_op_id, op_type, method_name)
        tool = Runner.resource_mgr.get_tool(tool_id, tag=agent_id)
        if tool is None:
            raise RuntimeError(
                f"Skill tool not found after sandbox sys_operation registration: {tool_id}"
            )
        agent.ability_manager.add(tool.card)
        workflow_logger.info(f"Registered sandbox skill tool: {tool_id}")


async def register_skill_tools(
    agent,
    agent_id: str,
    skill_work_dir: str,
    skill_info_list: Optional[Sequence[dict]] = None,
    exec_mode: Optional[str] = None,
) -> None:
    """注册 skill 所需的 read_file / execute_code / execute_cmd 工具。

    与 Controller 模式对齐：创建 SysOperationCard，框架自动把三个方法注册为
    LocalFunction 工具，再把工具的 ToolCard 添加到 ability_manager 供 LLM
    function calling 使用。

    - ``exec_mode`` 省略时按 ``REACT_SKILL_EXEC_MODE`` 解析；由调用方显式传入
      可保证提示词里的 skill 路径与工具实际运行模式一致。
    - local 模式保持历史行为（含异常吞吐）；sandbox 模式任何失败都向上抛。
    - 卡片按 agent 复用且不 remove：同 id 重复注册返回 "resource already exist"
      后直接复用；并发请求共用一张卡，remove 会摘掉其他在飞请求的工具。沙箱
      容器本身也不随 remove 释放，只能靠 idle_ttl 回收。
    """
    from agent_runtime.common.config import settings

    sys_op_id = f"react_skill_{agent_id}"
    mode = exec_mode or resolve_exec_mode(settings)
    if mode == EXEC_MODE_SANDBOX:
        skill_names = [
            str(skill.get("name"))
            for skill in (skill_info_list or [])
            if isinstance(skill, dict) and skill.get("name")
        ]
        try:
            await _register_sandbox_tools(
                agent, agent_id, sys_op_id, skill_work_dir, skill_names, settings
            )
        except Exception as e:
            workflow_logger.error(f"Failed to register sandbox skill tools: {e}", exc_info=True)
            raise
        return

    try:
        _register_local_tools(agent, agent_id, sys_op_id, skill_work_dir)
    except Exception as e:
        workflow_logger.error(f"Failed to register skill tools: {e}", exc_info=True)
