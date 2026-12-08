# -*- coding: utf-8 -*-
"""
Runtime 兼容性与性能补丁

使用方法：
    from agent_runtime.patch import apply_patches
    apply_patches()
"""
from agent_runtime.patch.template_rendering import apply as _apply_template_rendering
from agent_runtime.patch.tiktoken import apply as _apply_tiktoken

_patch_applied = False


def apply_patches():
    """应用 Runtime 补丁。"""
    global _patch_applied

    if _patch_applied:
        return

    _apply_tiktoken()
    _apply_template_rendering()
    _patch_applied = True


__all__ = ["apply_patches"]
