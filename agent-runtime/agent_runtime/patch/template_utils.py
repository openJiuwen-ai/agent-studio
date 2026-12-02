# -*- coding: utf-8 -*-
"""
TemplateUtils.render_template 修复 Patch

修复 openjiuwen（agent-core 957c3e517）中 TemplateUtils.render_template 使用
``template.replace("{{", "$").replace("}}", "")`` 做全局替换，会把模板原文中
相邻的字面量 ``}}``（压缩 JSON 结构化模板末值为 ``{}`` / 嵌套对象时必然出现）
一并删除的问题。

本 patch 只将合法占位符 ``{{name}}`` 规范化为 ``$name``，其余文本（包括 JSON
花括号）原样保留，再交给 ``string.Template.safe_substitute`` 渲染。
占位符定义与 ``TemplateUtils.render_template_to_list`` 保持一致。
"""
import re
import string

from openjiuwen.core.common.logging import logger

_PLACEHOLDER_PATTERN = re.compile(r"\{\{([^{}]+)\}\}")


def apply() -> bool:
    """应用 TemplateUtils.render_template 修复（幂等）。"""
    try:
        from openjiuwen.core.workflow.components.flow.end_comp import TemplateUtils

        if getattr(TemplateUtils, "_render_template_patched", False):
            return True

        def render_template(template: str, inputs: dict) -> str:
            if not isinstance(template, str):
                raise TypeError("template must be a string")
            if not isinstance(inputs, dict):
                raise TypeError("inputs must be a dict")

            normalized = _PLACEHOLDER_PATTERN.sub(
                lambda match: f"${match.group(1)}", template
            )
            return string.Template(normalized).safe_substitute(**inputs)

        TemplateUtils.render_template = render_template
        TemplateUtils._render_template_patched = True

        logger.info("TemplateUtils.render_template patched (preserve literal '}}')")
        return True

    except ImportError as e:
        logger.debug(
            "Could not apply TemplateUtils.render_template patch "
            "(module not imported yet): %s",
            e,
        )
        return False
    except Exception as e:
        logger.warning("Failed to apply TemplateUtils.render_template patch: %s", e)
        return False
