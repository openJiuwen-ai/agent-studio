# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# 白盒断言：引擎没有公开的编译产物访问器，需检查每次 compile 返回的
# CompiledGraph 持有独立 Pregel，且共享图不再保留执行期状态。
# pylint: disable=protected-access
"""静态图复用真实引擎集成测试（spec §9.2；issue #1555 验收标准 2/3/5）。

真实 openjiuwen 引擎 + 真实 IR 构建（三个无 LLM fixture：
``workflow_message.json`` Start/Message/End 纯消息流、``workflow_branch.json``
纯布尔条件分支、``workflow_aggregation.json`` 纯聚合流）：

- 同一 Workflow 实例 N 路并发 stream、不同 session → 输出互不串扰（验收 5）；
- 分支路由按各自输入走向、聚合各汇聚各自输入（并发，Patch C/D 敏感路径）；
- static_graph 模式下缓存命中（同内容取同实例）与重发布失效（验收 2/3）；
- 缓存实例的执行事件序列与"每请求新建实例"（off 模式语义）逐帧等价。

断言策略为语义断言：每路执行产出完整终结帧（workflow_final）、终结帧
``answer`` 回显本路 query（串扰会直接把别路 query 带进来）、非 tracer 帧
内容序列与"同 query 顺序执行"参考逐帧一致、各路事件序列骨架（chunk 类名 /
type / node_id）一致、缓存同内容恒同对象。

spec §9.2 补充测试项记录（Task 17 落盘，三子项在下方标注覆盖状态）：

1. **分支路由按各自输入走向**——已由 ``TestConcurrentBranchAndAggregation``
   用 ``workflow_branch.json``（纯布尔条件 ``length(query) > 10``）覆盖：
   并发长短 query 各走各自分支（partial_content 帧来源 message 节点不同）；
2. **join/aggregate 汇聚正确**——aggregation 节点（``jiuwen.aggregation``
   first-non-null）汇聚已由 ``workflow_aggregation.json`` 覆盖（各自聚合
   结果 = 各自 query）；并行 join/barrier（菱形并行分支汇聚）已由
   ``TestConcurrentParallelJoin`` 补齐（start → 双并行 message 分支 →
   aggregation join → end，测试内构造 IR）；
3. **checkpointer 隔离**——本层（各 session store 按 session_id 各自建/删、
   执行后无残留、输出不互串）已由并发用例断言覆盖；状态级隔离
   （跨 session 的中断/恢复、checkpoint 复用）已由
   test_workflow_concurrent_interact_and_nesting.py 的 QA/FlowInput
   中断-恢复并发用例补齐。

已知不可驱动缺口（Task 17 记入 spec §9.2，剩余项）：
1. CID（ComplexIntentDetection）并发 invoke 的 ``_state`` 共享写竞争
   （T14 遗留观察点）——其 ``_state`` 竞争已由单元级并发测试覆盖
   （test_concurrent_state_isolation.py）；wrapper 路径 checkpoint 误判
   修复后的集成级并发已由 test_complex_intent_detection_integration.py
   补齐（LLM 意图识别打桩 + 嵌套子工作流，issue #1 第 1/2 项）。
"""
import asyncio
import copy
import json
import time
from pathlib import Path

import pytest

# 先触发 patch 应用链（circular import 规避：引擎类后取）。
# ir_converter 的 import 完成 sub_stream → ... → static_graph_patch
# 的应用；引擎类（CompiledGraph/PregelGraph/Workflow）在其后取。
import jiuwen.serve.controllers.execution.ir_converter  # noqa: F401

from agent_runtime.common.config import settings
from jiuwen.serve.controllers.execution import workflow_instance_cache as wic
from jiuwen.serve.controllers.execution.ir_converter import IRConverter
from openjiuwen.core.session.checkpointer.checkpointer import CheckpointerFactory
from openjiuwen.core.workflow import create_workflow_session

_IR_DIR = Path(__file__).resolve().parents[1] / "resource" / "ir_file"
IR_PATH = _IR_DIR / "workflow_message.json"
BRANCH_IR_PATH = _IR_DIR / "workflow_branch.json"
AGGREGATION_IR_PATH = _IR_DIR / "workflow_aggregation.json"
CODE_IR_PATH = _IR_DIR / "workflow_code.json"

# workflow_branch.json 的两条消息节点（分支路由落点判别）：
# - query 长度 > 10 → node_1781166116130（"query长度大于10"）
# - 否则（default）→ node_1781166121959（"query是{{query}}"）
_BRANCH_LONG_NODE = "node_1781166116130"
_BRANCH_DEFAULT_NODE = "node_1781166121959"


@pytest.fixture(autouse=True)
def _static_graph_mode(monkeypatch):
    """每用例强制 static_graph 模式并清空进程级实例缓存。"""
    wic.clear_workflow_instance_cache()
    yield
    wic.clear_workflow_instance_cache()


def _load_ir(ir_path=IR_PATH):
    ir_data = json.loads(ir_path.read_text(encoding="utf-8"))
    ir_data["is_published"] = True
    return ir_data


async def _drive(wf, session, query):
    """真实 stream 一路执行（query 为完整输入），收集全部 chunk。"""
    chunks = []
    async for chunk in wf.stream({"query": query}, session):
        chunks.append(chunk)
    return chunks


def _final_payload(chunks):
    """取唯一 workflow_final 终结帧的 payload（缺失/重复即执行不完整）。"""
    finals = [c for c in chunks if getattr(c, "type", None) == "workflow_final"]
    assert len(finals) == 1, f"workflow_final 终结帧数量异常：{len(finals)}"
    return finals[0].payload


def _shape(chunks):
    """执行事件序列骨架：(chunk 类名, chunk.type)。

    第三分量 node_id 非引擎 chunk 字段（OutputSchema/TraceSchema 无该字段，
    getattr 恒 None；实测本 fixture 各帧均无该属性），不构成判别维度。
    """
    return [
        (type(c).__name__, getattr(c, "type", None), getattr(c, "node_id", None))
        for c in chunks
    ]


def _non_tracer_frames(chunks):
    """非 tracer 帧的内容序列（给定 query 时确定，用于内容级隔离比较）。"""
    frames = []
    for chunk in chunks:
        if type(chunk).__name__ == "TraceSchema":
            continue
        if hasattr(chunk, "payload"):
            frames.append((chunk.type, chunk.payload))
        else:
            frames.append((chunk.type, dict(getattr(chunk, "__pydantic_extra__", {}) or {})))
    return frames


def _streamed_message_node_ids(chunks):
    """分支路由判别：partial_content 帧的来源 message 节点 id 集合。"""
    node_ids = set()
    for chunk in chunks:
        if getattr(chunk, "type", None) != "partial_content":
            continue
        node_ids.add((getattr(chunk, "data", None) or {}).get("node_id"))
    return node_ids


class TestConcurrentIsolationOnSharedInstance:
    @pytest.mark.asyncio
    async def test_concurrent_streams_on_same_instance_are_isolated(self, monkeypatch):
        """同一 Workflow 实例 4 路并发、不同 session：全部完成且输出互不串扰。

        判别：① 每路终结帧 ``answer`` 回显本路 query；② 每路非 tracer 帧
        内容序列与"同 query 顺序执行"参考逐帧一致（内容级隔离）；③ 各路
        事件序列骨架一致；④ 各 session 的 checkpointer store 按 session_id
        各自建/删、执行后无残留。
        """
        wf = await (await IRConverter.async_ir_to_workflow(_load_ir())).instantiate()
        graph = wf._internal._graph
        compile_graph = graph.compile
        compiled_graphs = []

        def capture_compile(session, **kwargs):
            compiled = compile_graph(session, **kwargs)
            compiled_graphs.append(compiled)
            return compiled

        monkeypatch.setattr(graph, "compile", capture_compile)
        queries = [f"hello-{i}" for i in range(4)]

        # 顺序参考（同实例、同 query）：并发输出须与其逐帧一致
        references = [
            await _drive(wf, create_workflow_session(session_id=f"ref-{i}"), query)
            for i, query in enumerate(queries)
        ]

        sessions = [create_workflow_session(session_id=f"sess-{i}") for i in range(4)]
        results = await asyncio.gather(*[
            _drive(wf, s, query) for s, query in zip(sessions, queries)
        ])

        shapes = []
        for i, chunks in enumerate(results):
            assert len(chunks) > 0, f"执行 {i} 输出为空——并发串扰"
            assert _final_payload(chunks).get("answer") == f"hello-{i}", (
                f"执行 {i} 终结帧 answer 未回显本路 query——并发串扰"
            )
            # 内容级隔离：非 tracer 帧逐帧等于同 query 的顺序参考
            assert _non_tracer_frames(chunks) == _non_tracer_frames(references[i]), (
                f"执行 {i} 中间帧内容与顺序参考不一致——并发串扰"
            )
            shapes.append(_shape(chunks))
        # 四路执行事件序列骨架一致：并发未污染任一执行的路径
        assert all(s == shapes[0] for s in shapes[1:])

        # Four sequential references plus four concurrent executions must own
        # distinct compiled state. Cached topology must not retain the last run.
        assert len(compiled_graphs) == 2 * len(queries)
        assert len({id(compiled) for compiled in compiled_graphs}) == len(compiled_graphs)
        assert all(compiled._pregel is not None for compiled in compiled_graphs)
        assert len({id(compiled._pregel) for compiled in compiled_graphs}) == len(compiled_graphs)
        assert graph.pregel is None

        # checkpointer 隔离（本层）：各 session 的 checkpoint store 按
        # session_id 各自建/删，执行完成后无残留——跨 session 共享 store
        # 或清理遗漏会在此暴露
        checkpointer = CheckpointerFactory.get_checkpointer()
        for i in range(4):
            assert not await checkpointer.session_exists(f"sess-{i}")

    @pytest.mark.asyncio
    async def test_repeated_execution_matches_fresh_build_output(self):
        """等价性：缓存实例的执行输出 == 每请求新建实例的输出（事件序列语义）。"""
        # 新建实例路径（off 模式语义）
        ir_fresh = _load_ir()
        wf_fresh = await (await IRConverter.async_ir_to_workflow(ir_fresh)).instantiate()
        out_fresh = await _drive(
            wf_fresh, create_workflow_session(session_id="fresh"), "hello-fresh"
        )

        # 缓存实例路径（static_graph 语义）——两次取（第二次为复用）两次执行
        ir_reuse = _load_ir()
        wf_reuse = await wic.aget_or_create_workflow_instance(
            "integration/reuse.json", ir_reuse, IRConverter.async_ir_to_workflow
        )
        out1 = await _drive(wf_reuse, create_workflow_session(session_id="reuse-1"), "hello-r1")
        wf_reuse2 = await wic.aget_or_create_workflow_instance(
            "integration/reuse.json", ir_reuse, IRConverter.async_ir_to_workflow
        )
        assert wf_reuse2 is wf_reuse  # 同内容命中同一 LazyWorkflow
        out2 = await _drive(wf_reuse2, create_workflow_session(session_id="reuse-2"), "hello-r2")

        # 三次执行事件序列骨架一致（消息型流的确定性骨架），且各自终结帧
        # 回显各自 query——复用实例不串扰
        assert _shape(out_fresh) == _shape(out1) == _shape(out2)
        assert _final_payload(out_fresh).get("answer") == "hello-fresh"
        assert _final_payload(out1).get("answer") == "hello-r1"
        assert _final_payload(out2).get("answer") == "hello-r2"

    @pytest.mark.asyncio
    async def test_republish_invalidates_cache(self):
        """同 path 恒命中；重发布 = 新 versionId 路径 → miss 并稳定命中新实例。"""
        ir_v1 = _load_ir()
        w1 = await wic.aget_or_create_workflow_instance(
            "integration/republish.json", ir_v1, IRConverter.async_ir_to_workflow
        )
        again = await wic.aget_or_create_workflow_instance(
            "integration/republish.json", ir_v1, IRConverter.async_ir_to_workflow
        )
        assert again is w1  # 未重发布：命中

        # 重新发布：backend 生成新 versionId（毫秒时间戳）拼入新 OBS 路径 →
        # 新 key → miss（发布链路证据见 backend ControllerAdapter/
        # WorkflowAdapter；旧版本条目由 LRU 容量驱逐回收）
        ir_v2 = copy.deepcopy(ir_v1)
        ir_v2["metadata"]["updatedAt"] = ir_v1["metadata"]["updatedAt"] + 1
        w2 = await wic.aget_or_create_workflow_instance(
            "integration/republish_2.json", ir_v2, IRConverter.async_ir_to_workflow
        )
        assert w2 is not w1  # 新 versionId 路径 → miss

        # 新版本此后稳定命中（不存在旧图窗口）
        w2_again = await wic.aget_or_create_workflow_instance(
            "integration/republish_2.json", ir_v2, IRConverter.async_ir_to_workflow
        )
        assert w2_again is w2


class TestConcurrentBranchAndAggregation:
    """分支/聚合最敏感路径的并发隔离（spec §9.2 补充测试项子项 1/2）。

    两个 fixture 均无 LLM：``workflow_branch.json`` 的分支条件为纯布尔
    表达式 ``(length(${node_start.systemFields.query}) > 10)``；
    ``workflow_aggregation.json`` 为 start → aggregation(first-non-null) →
    end 纯聚合流。分支路由经 Patch C/D（BranchRouter session 解析）——
    复用实例下并发执行时路由必须按各自 session 的输入走向。
    """

    @pytest.mark.asyncio
    async def test_concurrent_branch_routing_follows_each_session_input(self):
        """同一实例 4 路并发、长短 query 交替：各走各自分支，输出不串扰。"""
        wf = await (
            await IRConverter.async_ir_to_workflow(_load_ir(BRANCH_IR_PATH))
        ).instantiate()

        # 长度 ≤ 10 走 default 分支；> 10 走 if 分支
        queries = ["s1", "a-very-long-query-01", "s2", "a-very-long-query-02"]
        expected_nodes = [
            _BRANCH_DEFAULT_NODE,
            _BRANCH_LONG_NODE,
            _BRANCH_DEFAULT_NODE,
            _BRANCH_LONG_NODE,
        ]

        results = await asyncio.gather(*[
            _drive(wf, create_workflow_session(session_id=f"branch-{i}"), q)
            for i, q in enumerate(queries)
        ])

        for i, (query, chunks) in enumerate(zip(queries, results)):
            assert _streamed_message_node_ids(chunks) == {expected_nodes[i]}, (
                f"执行 {i}（query 长度 {len(query)}）分支路由错位——并发串扰"
            )
            assert _final_payload(chunks).get("answer") == query, (
                f"执行 {i} 终结帧 answer 未回显本路 query——并发串扰"
            )

    @pytest.mark.asyncio
    async def test_concurrent_aggregation_join_per_session(self):
        """同一实例 4 路并发：聚合（first-non-null）各汇聚各自输入，不串扰。"""
        wf = await (
            await IRConverter.async_ir_to_workflow(_load_ir(AGGREGATION_IR_PATH))
        ).instantiate()

        queries = ["agg-a", "agg-bb", "agg-ccc", "agg-dddd"]
        results = await asyncio.gather(*[
            _drive(wf, create_workflow_session(session_id=f"agg-{i}"), q)
            for i, q in enumerate(queries)
        ])

        shapes = []
        for i, (query, chunks) in enumerate(zip(queries, results)):
            assert _final_payload(chunks).get("answer") == query, (
                f"执行 {i} 聚合结果未汇聚本路输入——并发串扰"
            )
            shapes.append(_shape(chunks))
        # 四路事件序列骨架一致（同一聚合路径，无并发污染）
        assert all(s == shapes[0] for s in shapes[1:])


class TestConcurrentFlowCodeIsolation:
    """共享缓存实例下代码节点并发隔离（issue #1845）。

    ``workflow_code.json`` 为 start → code → end 纯代码流。共享实例命中后
    同一 ``FlowCode`` 组件的 ``InprocessCodeRunner`` 若带共享锁会把 4 路
    ``time.sleep(0.25)`` 串行化（≥1.0s）；无状态化后应并发完成（<0.8s），
    且各路返回/function_log 互不串扰。
    """

    @pytest.mark.asyncio
    async def test_shared_cached_instance_concurrent_code_node_isolated(self, monkeypatch):
        monkeypatch.setattr(settings.code_execution, "local_exec_mode", "inprocess")
        ir = _load_ir(CODE_IR_PATH)
        code = (
            "import time\n"
            "def main(args):\n"
            "    time.sleep(0.25)\n"
            "    print('tok:' + str(args.get('input')))\n"
            "    return {'out': args.get('input')}\n"
        )
        for comp in ir["components"]:
            if comp.get("type") == "jiuwen.code":
                comp["configs"]["code"] = code

        # 走实例缓存命中路径（published → 共享同一 LazyWorkflow）
        wf = await wic.aget_or_create_workflow_instance(
            "integration/code_concurrent.json", ir, IRConverter.async_ir_to_workflow
        )
        wf2 = await wic.aget_or_create_workflow_instance(
            "integration/code_concurrent.json", ir, IRConverter.async_ir_to_workflow
        )
        assert wf2 is wf

        queries = [f"code-{i}" for i in range(4)]
        start = time.monotonic()
        results = await asyncio.gather(*[
            _drive(wf, create_workflow_session(session_id=f"code-sess-{i}"), q)
            for i, q in enumerate(queries)
        ])
        elapsed = time.monotonic() - start
        assert elapsed < 0.8, f"共享实例并发被串行化，耗时 {elapsed:.2f}s"

        for i, (query, chunks) in enumerate(zip(queries, results)):
            assert _final_payload(chunks).get("answer") == query, (
                f"执行 {i} 终结帧 answer 未回显本路 query——并发串扰"
            )
            logs = []
            for chunk in chunks:
                payload = getattr(chunk, "payload", None) or {}
                for entry in payload.get("onInvokeData", []) or []:
                    if "function_log" in entry:
                        logs.append(entry.get("function_log"))
            assert f"tok:{query}\n" in logs, (
                f"执行 {i} function_log 未捕获本路输出: {logs}"
            )
            for other in queries:
                if other == query:
                    continue
                assert not any(other in (log or "") for log in logs), (
                    f"执行 {i} function_log 串入别路输出 {other}: {logs}"
                )


class TestCacheConcurrentAccess:
    @pytest.mark.asyncio
    async def test_concurrent_aget_on_same_key_yields_single_instance(self):
        """并发首调同一 key（build 含真实让出点）：锁内 miss 构建一次，其余转 hit。

        判别力依赖 build 工厂的让出点：``yielding_build`` 在构建前
        ``await asyncio.sleep(0)`` 让出，使 4 路 gather 真并发进入
        ``aget_or_create_workflow_instance`` 的 miss 窗口——锁生效时首个
        miss 构建、其余在锁后转 hit（同一对象）；去掉 ``async with _lock``
        时 4 路各自 miss → 4 个不同对象（反向验证记录见 task-16-report.md）。
        """
        ir_data = _load_ir()

        async def yielding_build(ir_data, **kwargs):
            await asyncio.sleep(0)  # 真实让出点：制造并发 miss 窗口
            return await IRConverter.async_ir_to_workflow(ir_data, **kwargs)

        instances = await asyncio.gather(*[
            wic.aget_or_create_workflow_instance(
                "integration/concurrent.json", ir_data, yielding_build
            )
            for _ in range(4)
        ])
        assert len({id(inst) for inst in instances}) == 1


def _parallel_join_ir() -> dict:
    """菱形并行分支汇聚 IR：start → 双并行 message 分支 → aggregation join → end。

    start 两条普通出边（无条件）→ 左右分支并行执行；join 节点双入边构成
    barrier（pregel 数据依赖等待两前驱都完成）；aggregation 两组分别引用
    左右分支输出（first-non-null 单来源组，值即分支 message 输出）；end
    拼接两组回显。流式路径上双分支为并行 stream producer、end 为流汇聚点，
    覆盖 parallel_branch_grouping_patch 的 co-executing 分支分组敏感面。
    """
    def _message_node(node_id, name, template):
        return {
            "id": node_id,
            "type": "jiuwen.message",
            "outputs": {"result": "", "userFields": {}},
            "configs": {
                "template": template,
                "userFields": {
                    "inputs": [
                        {"sourceType": "ref", "id": "input", "type": "string", "required": True}
                    ],
                    "outputs": [],
                },
                "systemFields": {"inputs": [], "outputs": []},
                "enable_history": True,
                "isStructMessage": False,
            },
            "inputs": {"userFields": {"input": "${node_start.systemFields.query}"}},
            "name": name,
        }

    return {
        "is_published": True,
        "workflowName": "parallel-join",
        "workflowId": "wf-parallel-join",
        "schemaVersion": "1",
        "metadata": {},
        "configs": {},
        "description": "",
        "components": [
            {
                "id": "node_start",
                "type": "jiuwen.start",
                "configs": {
                    "userFields": {
                        "inputs": [
                            {"id": "query", "type": "string", "required": True, "sourceType": "input"}
                        ],
                        "outputs": [],
                    }
                },
            },
            _message_node("node_left", "左分支", "左分支:{{input}}"),
            _message_node("node_right", "右分支", "右分支:{{input}}"),
            {
                "id": "node_join",
                "type": "jiuwen.aggregation",
                "outputs": {"userFields": {"group_left": "", "group_right": ""}},
                "configs": {
                    "mode": "first-non-null",
                    "userFields": {
                        "inputs": [
                            {"sourceType": "ref", "id": "group_left_1", "type": "string", "required": False},
                            {"sourceType": "ref", "id": "group_right_1", "type": "string", "required": False},
                        ],
                        "outputs": [
                            {"sourceType": "null", "id": "group_left", "type": "string", "required": False},
                            {"sourceType": "null", "id": "group_right", "type": "string", "required": False},
                        ],
                    },
                    "systemFields": {"inputs": [], "outputs": []},
                    "groups": {
                        "group_left": ["group_left_1"],
                        "group_right": ["group_right_1"],
                    },
                },
                "inputs": {
                    "userFields": {
                        "group_left_1": "${node_left.result}",
                        "group_right_1": "${node_right.result}",
                    }
                },
                "name": "并行汇聚",
            },
            {
                "id": "node_end",
                "type": "jiuwen.end",
                "outputs": {"userFields": {}, "responseContent": ""},
                "configs": {
                    "responseMode": "directResponse",
                    "userFields": {
                        "inputs": [
                            {"sourceType": "ref", "id": "left", "type": "string", "required": False},
                            {"sourceType": "ref", "id": "right", "type": "string", "required": False},
                        ],
                        "outputs": [],
                    },
                    "responseTemplate": "左={{left}}|右={{right}}",
                    "systemFields": {"inputs": [], "outputs": []},
                    "isStreamOut": True,
                    "enable_history": True,
                    "isStructMessage": False,
                },
                "inputs": {
                    "userFields": {
                        "left": "${node_join.userFields.group_left}",
                        "right": "${node_join.userFields.group_right}",
                    }
                },
                "name": "结束",
            },
        ],
        "connections": [
            {"source": {"componentId": "node_start"}, "target": {"componentId": "node_left"}},
            {"source": {"componentId": "node_start"}, "target": {"componentId": "node_right"}},
            {"source": {"componentId": "node_left"}, "target": {"componentId": "node_join"}},
            {"source": {"componentId": "node_right"}, "target": {"componentId": "node_join"}},
            {"source": {"componentId": "node_join"}, "target": {"componentId": "node_end"}},
        ],
    }


class TestConcurrentParallelJoin:
    """并行 join/barrier（菱形并行分支汇聚）的并发隔离（spec §9.2 子项 2 补齐）。

    同一实例多 session 并发驱动菱形图：双并行分支（流式 message producer）
    + aggregation join（双入边 barrier）。静态图 fresh-vertex 与
    per-execution actor 的组合风险在此暴露：任一分支的 io_state/流分组
    串扰都会使别路 query 混入本路 join 结果。
    """

    @pytest.mark.asyncio
    async def test_concurrent_parallel_join_isolated_per_session(self):
        """4 路并发：各路终帧 = 本路 query 的左右分支拼接，双分支均真实执行。"""
        wf = await (await IRConverter.async_ir_to_workflow(_parallel_join_ir())).instantiate()

        queries = [f"pj-{i}" for i in range(4)]
        results = await asyncio.gather(*[
            _drive(wf, create_workflow_session(session_id=f"pj-{i}"), q)
            for i, q in enumerate(queries)
        ])

        shapes = []
        for i, (query, chunks) in enumerate(zip(queries, results)):
            # 双并行分支均真实执行：两路 message 帧都产出
            left_frames = []
            for c in chunks:
                if getattr(c, "type", None) == "partial_content" and (
                    getattr(c, "data", None) or {}
                ).get("node_id") == "node_left":
                    left_frames.append(c)
            right_frames = []
            for c in chunks:
                if getattr(c, "type", None) == "partial_content" and (
                    getattr(c, "data", None) or {}
                ).get("node_id") == "node_right":
                    right_frames.append(c)
            assert left_frames, f"执行 {i} 左分支未执行——并行分支缺失"
            assert right_frames, f"执行 {i} 右分支未执行——并行分支缺失"

            # join barrier 汇聚两分支、按本路输入隔离：终帧 answer 为
            # 左右分支各自回显本路 query 的拼接（串扰会把别路 query 带进来）
            assert _final_payload(chunks).get("answer") == f"左=左分支:{query}|右=右分支:{query}", (
                f"执行 {i} 终结帧汇聚结果异常——并行 join 串扰或 barrier 断裂"
            )
            shapes.append(_shape(chunks))
        # 四路事件序列骨架一致（同一菱形路径，无并发污染）
        assert all(s == shapes[0] for s in shapes[1:])

    @pytest.mark.asyncio
    async def test_parallel_join_matches_fresh_build_output(self):
        """等价性：缓存实例的菱形执行输出 == 每请求新建实例的输出。"""
        wf_fresh = await (
            await IRConverter.async_ir_to_workflow(_parallel_join_ir())
        ).instantiate()
        out_fresh = await _drive(
            wf_fresh, create_workflow_session(session_id="pj-fresh"), "pj-fresh"
        )

        wf_reuse = await wic.aget_or_create_workflow_instance(
            "integration/parallel_join.json",
            _parallel_join_ir(),
            IRConverter.async_ir_to_workflow,
        )
        out_reuse = await _drive(
            wf_reuse, create_workflow_session(session_id="pj-reuse"), "pj-reuse"
        )

        assert _shape(out_fresh) == _shape(out_reuse)
        assert _final_payload(out_fresh).get("answer") == "左=左分支:pj-fresh|右=右分支:pj-fresh"
        assert _final_payload(out_reuse).get("answer") == "左=左分支:pj-reuse|右=右分支:pj-reuse"
