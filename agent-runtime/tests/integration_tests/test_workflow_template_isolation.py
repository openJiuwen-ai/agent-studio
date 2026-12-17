# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# 白盒测试：模板每次实例化全新组件实例的断言需直接检查引擎内部图结构。
# pylint: disable=protected-access
"""静态图模板并发隔离集成测试（真实引擎 + 缓存壳命中路径）。"""
import asyncio
import json
import threading
from pathlib import Path

import pytest

import jiuwen.serve.controllers.execution.ir_converter  # noqa: F401
from agent_runtime.common.config import settings
from jiuwen.extension.workflow.workflow_template import WorkflowTemplate
from jiuwen.serve.controllers.execution import workflow_instance_cache as wic
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.workflow import create_workflow_session

_IR_DIR = Path(__file__).resolve().parents[1] / "resource" / "ir_file"
CODE_IR_PATH = _IR_DIR / "workflow_code.json"
MESSAGE_IR_PATH = _IR_DIR / "workflow_message.json"


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    monkeypatch.setattr(settings.code_execution, "allow_local_exec", True, raising=False)
    monkeypatch.setattr(
        settings.code_execution, "local_exec_mode", "inprocess", raising=False
    )
    # 前序 inprocess 超时单测可能遗留仍被 worker 线程持有的进程级锁；
    # 为本用例替换全新锁，避免跨用例状态干扰模板隔离断言。
    from agent_runtime.extension.workflow_node.code_runner import (
        inprocess_code_runner,
    )

    monkeypatch.setattr(
        inprocess_code_runner, "_exec_process_lock", threading.Lock()
    )
    wic.clear_workflow_instance_cache()
    yield
    wic.clear_workflow_instance_cache()


def _load_ir(path: Path) -> dict:
    ir_data = json.loads(path.read_text(encoding="utf-8"))
    ir_data["is_published"] = True
    return ir_data


async def _drive(workflow, session, query):
    chunks = []
    async for chunk in workflow.stream({"query": query}, session):
        chunks.append(chunk)
    return chunks


def _final_answer(chunks):
    finals = [c for c in chunks if getattr(c, "type", None) == "workflow_final"]
    assert len(finals) == 1
    return finals[0].payload.get("answer")


def _code_ir_with_sleep() -> dict:
    ir_data = _load_ir(CODE_IR_PATH)
    for node in ir_data["components"]:
        if node.get("type") == "jiuwen.code":
            node["configs"]["code"] = (
                "import time\n"
                "def main(args: dict) -> dict:\n"
                "    time.sleep(0.25)\n"
                "    print('tok=' + args.get('input', ''))\n"
                "    return {'out': args.get('input', '')}\n"
            )
    return ir_data


@pytest.mark.asyncio
async def test_cached_shell_concurrent_code_nodes_are_isolated():
    """缓存命中共享 LazyWorkflow 壳：并发请求各自新组件实例，输出互不串扰。"""
    ir_data = _code_ir_with_sleep()
    shell = await wic.aget_or_create_workflow_instance(
        "integration/template_code.json", ir_data, IRConverter.async_ir_to_workflow
    )
    shell2 = await wic.aget_or_create_workflow_instance(
        "integration/template_code.json", ir_data, IRConverter.async_ir_to_workflow
    )
    assert shell2 is shell

    queries = [f"q{i}" for i in range(4)]
    results = await asyncio.gather(*[
        _drive(shell, create_workflow_session(session_id=f"tpl-code-{i}"), query)
        for i, query in enumerate(queries)
    ])
    for i, chunks in enumerate(results):
        assert _final_answer(chunks) == queries[i]


@pytest.mark.asyncio
async def test_cached_shell_each_stream_instantiates_fresh_workflow(monkeypatch):
    """缓存壳每次 stream 都是独立 Workflow/组件；模板建立后不再重复 build。"""
    created = []
    orig_instantiate = WorkflowTemplate.instantiate

    async def spy_instantiate(self):
        wf = await orig_instantiate(self)
        created.append(wf)
        return wf

    monkeypatch.setattr(WorkflowTemplate, "instantiate", spy_instantiate)

    ir_data = _load_ir(MESSAGE_IR_PATH)
    shell = await wic.aget_or_create_workflow_instance(
        "integration/template_message.json", ir_data, IRConverter.async_ir_to_workflow
    )

    build_calls = []
    orig_build = IRConverter.build_openjiuwen_workflow_from_ir

    async def spy_build(*args, **kwargs):
        wf = await orig_build(*args, **kwargs)
        build_calls.append(wf)
        return wf

    monkeypatch.setattr(
        IRConverter, "build_openjiuwen_workflow_from_ir", staticmethod(spy_build)
    )

    out1 = await _drive(shell, create_workflow_session(session_id="tpl-msg-1"), "one")
    out2 = await _drive(shell, create_workflow_session(session_id="tpl-msg-2"), "two")
    out3 = await _drive(shell, create_workflow_session(session_id="tpl-msg-3"), "three")
    assert _final_answer(out1) == "one"
    assert _final_answer(out2) == "two"
    assert _final_answer(out3) == "three"
    # 前两次请求各用一次新构建的原型（第二次同时提取模板），第三次起从模板实例化
    assert len(build_calls) == 2
    assert len(created) == 1
    assert build_calls[0] is not build_calls[1]
    assert created[0] is not build_calls[0]
    assert created[0] is not build_calls[1]
    workflows = [build_calls[0], build_calls[1], created[0]]
    for i, wf in enumerate(workflows):
        for other in workflows[i + 1:]:
            assert wf is not other
            for comp_id in wf._internal._graph.nodes:
                assert (
                    wf._internal._graph.nodes[comp_id]._executable
                    is not other._internal._graph.nodes[comp_id]._executable
                )
