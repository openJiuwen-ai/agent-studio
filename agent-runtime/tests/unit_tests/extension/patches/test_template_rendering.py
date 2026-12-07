import json
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_runtime import patch as startup_patches
from agent_runtime.common import logging_context
from agent_runtime.context.request_context import RequestContext
from agent_runtime.patch import template_rendering
from agent_runtime.runner.workflow_stream_data_wrapper import WorkflowStreamDataWrapper
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.runner.callback import utils as callback_utils
from openjiuwen.core.workflow import create_workflow_session
from openjiuwen.core.workflow.components.flow.end_comp import TemplateProcessor, TemplateUtils


@pytest.fixture
def isolated_template_patches(monkeypatch):
    monkeypatch.setattr(TemplateUtils, "render_template", staticmethod(TemplateUtils.render_template))
    monkeypatch.setattr(template_rendering, "_applied", False)
    monkeypatch.setattr(startup_patches, "_patch_applied", False)
    monkeypatch.setattr(startup_patches, "_apply_tiktoken", lambda: None)


@pytest.mark.parametrize(
    ("template", "inputs", "expected"),
    [
        ('{"a":"123","b":"abc","c":{}}', {}, '{"a":"123","b":"abc","c":{}}'),
        ('{"c":{"d":"{{value}}"}}', {"value": 123}, '{"c":{"d":"123"}}'),
        ('{"c":{{value}}}', {"value": {}}, '{"c":{}}'),
        ("$name {{name}}suffix {{unknown}} }}", {"name": "a"}, "$name asuffix {{unknown}} }}"),
    ],
)
def test_startup_patch_preserves_literal_template_text(isolated_template_patches, template, inputs, expected):
    startup_patches.apply_patches()
    assert TemplateUtils.render_template(template, inputs) == expected


@pytest.mark.parametrize("mask_first", [False, True])
def test_template_masking_wraps_fixed_renderer(isolated_template_patches, monkeypatch, mask_first):
    context = ContextVar(
        "test_template_masking",
        default=RequestContext(current_secret_field_names={"secret": "TEST_SECRET"}),
    )
    monkeypatch.setattr(logging_context, "_request_ctx", context)
    monkeypatch.setattr(logging_context, "_TEMPLATE_MASKING_PATCHED", False)
    monkeypatch.setattr(TemplateProcessor, "render_stream", TemplateProcessor.render_stream)
    framework = SimpleNamespace(on=lambda event: lambda callback: callback)
    monkeypatch.setattr(callback_utils, "get_callback_framework", lambda: framework)

    if not mask_first:
        startup_patches.apply_patches()
    logging_context.apply_template_masking_patch()
    startup_patches.apply_patches()

    inputs = {"secret": "original"}
    template = '{"a":"{{secret}}","c":{}}'
    assert json.loads(TemplateUtils.render_template(template, inputs)) == {"a": "***", "c": {}}
    assert inputs == {"secret": "original"}


@pytest.mark.asyncio
async def test_structured_qa_message_end_contains_complete_json(isolated_template_patches):
    startup_patches.apply_patches()
    ir_path = Path(__file__).resolve().parents[3] / "resource" / "ir_file" / "workflow_qa.json"
    ir = json.loads(ir_path.read_text(encoding="utf-8"))
    qa = next(node for node in ir["components"] if node["type"] == "EI.qa")
    qa["configs"].update(
        needReply=False,
        isStructMessage=True,
        options=["123"],
        struct_output_template='{"a":"{{_NODE_OUTPUT}}","b":"abc","c":{}}',
    )

    workflow = await IRConverter.async_ir_to_workflow(ir)
    stream_wrapper = WorkflowStreamDataWrapper(execution_id="qa-structured-json")
    session = create_workflow_session(session_id="qa-structured-json")
    qa_id = qa.get("id")
    events = {}
    async for chunk in workflow.stream({"query": "test"}, session):
        for event in stream_wrapper.wrap_stream_data(chunk):
            data = event.get("data")
            if isinstance(data, dict) and data.get("node_id") == qa_id:
                events[event.get("event")] = data

    message = events.get("message", {})
    message_end = events.get("message_end", {})
    assert message.get("answer") == "123"
    assert message_end.get("origin_answer") == "123"
    assert json.loads(message_end.get("answer", "")) == {"a": "123", "b": "abc", "c": {}}
