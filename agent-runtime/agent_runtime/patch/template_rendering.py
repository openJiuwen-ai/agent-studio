"""Preserve literal text when rendering workflow templates."""

import re


_PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")
_applied = False


def _render_template(template: str, inputs: dict) -> str:
    if not isinstance(template, str):
        raise TypeError("template must be a string")
    if not isinstance(inputs, dict):
        raise TypeError("inputs must be a dict")

    def substitute(match: re.Match[str]) -> str:
        try:
            value = inputs[match.group(1)]
        except KeyError:
            return match.group(0)
        return str(value)

    return _PLACEHOLDER.sub(substitute, template)


def apply() -> None:
    """Install once, before any masking wrapper captures the renderer."""
    global _applied
    if _applied:
        return

    from openjiuwen.core.workflow.components.flow.end_comp import TemplateUtils

    TemplateUtils.render_template = staticmethod(_render_template)
    _applied = True
