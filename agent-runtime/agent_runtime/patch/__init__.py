# -*- coding: utf-8 -*-
"""
Patch 模块（核心引擎性能优化与缺陷修复）

使用方法：
    from agent_runtime.patch import apply_patches
    apply_patches()
"""
from agent_runtime.patch.template_utils import apply as _apply_template_utils
from agent_runtime.patch.tiktoken import apply as _apply_tiktoken

_patch_applied = False


def apply_patches():
    """应用所有 patches"""
    global _patch_applied

    if _patch_applied:
        return

    # template_utils 必须先于 workflow_runner.apply_template_masking_patch()
    # 执行，确保掩码 wrapper 捕获的是修复后的 render_template。
    _apply_template_utils()
    _apply_tiktoken()
    _patch_applied = True


__all__ = ["apply_patches"]