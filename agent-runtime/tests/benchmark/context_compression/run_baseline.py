# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Issue #1475 超长上下文压缩基准 CLI。

用法（在 agent-runtime 目录下，使用已安装 openjiuwen 的解释器）：

    python tests/benchmark/context_compression/run_baseline.py --label baseline
    python tests/benchmark/context_compression/run_baseline.py --label post --compression

离线可执行：不需要真实 LLM / API Key；输入确定性生成（固定推导，无随机），
baseline 与 post 两次运行严格可比。

产出：
    reports/{label}_{scenario}_{pipeline}.json   逐轮明细（合并写入 detail）
    reports/{label}_summary.json                  汇总（供前后对比）
    控制台 markdown 汇总表
"""

import argparse
import asyncio
import json
import logging
import platform
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(message)s")

_RUNTIME_ROOT = str(Path(__file__).resolve().parents[3])
if _RUNTIME_ROOT not in sys.path:
    # 直接以脚本方式执行时需把 runtime 根目录加入模块搜索路径才能导入
    # tests.benchmark 包（对齐 model_service conftest 既有写法）
    sys.path.insert(0, _RUNTIME_ROOT)  # pylint: disable=no-use-sys-path-insert

from tests.benchmark.context_compression.metrics import summarize_rounds  # noqa: E402
from tests.benchmark.context_compression.pipelines import (  # noqa: E402
    BENCHMARK_COMPRESSION_PRESET,
    ControllerPipeline,
    ReactPipeline,
)
from tests.benchmark.context_compression.scenarios import (  # noqa: E402
    SCENARIOS,
    controller_round_dicts,
    react_round_messages,
    sentinel_fact,
)

REPORTS_DIR = Path(__file__).resolve().parent / "reports"


async def run_case(
    scenario: str,
    pipeline_name: str,
    rounds: int,
    history_size: int,
    compression: dict = None,
) -> Dict[str, Any]:
    if pipeline_name == "react":
        pipeline = ReactPipeline(history_size=history_size, compression=compression)
        round_payload = react_round_messages
    else:
        pipeline = ControllerPipeline(
            chat_history_max_turn=history_size, compression=compression
        )
        round_payload = controller_round_dicts

    per_round: List[Dict[str, Any]] = []
    sentinels_so_far: List[str] = []
    await pipeline.setup()
    try:
        for round_idx in range(rounds):
            sentinels_so_far.append(sentinel_fact(round_idx))
            payload = round_payload(scenario, round_idx)
            metrics = await pipeline.run_round(payload, list(sentinels_so_far))
            await pipeline.settle()
            metrics["round"] = round_idx + 1
            per_round.append(metrics)
    finally:
        await pipeline.teardown()

    return {
        "scenario": scenario,
        "pipeline": pipeline_name,
        "rounds": rounds,
        "history_size": history_size,
        "compression": compression,
        "summary": summarize_rounds(per_round),
        "per_round": per_round,
    }


async def run_all(args: argparse.Namespace) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    pipelines = ["react", "controller"] if args.pipelines == "all" else [args.pipelines]
    scenarios = list(SCENARIOS) if args.scenarios == "all" else args.scenarios.split(",")
    compression = BENCHMARK_COMPRESSION_PRESET if args.compression else None

    for scenario in scenarios:
        for pipeline_name in pipelines:
            t0 = time.perf_counter()
            result = await run_case(
                scenario, pipeline_name, args.rounds, args.history_size, compression
            )
            elapsed = round(time.perf_counter() - t0, 2)
            result["elapsed_s"] = elapsed
            results.append(result)
            s = result["summary"]
            logger.info(
                "[done] %10s/%-10s window_tokens(max)=%s window_msgs(max)=%s "
                "retention(last)=%s dropped(last)=%s get_window_ms(last)=%s elapsed=%ss",
                scenario,
                pipeline_name,
                s.get("window_total_tokens_max"),
                s.get("window_messages_max"),
                s.get("sentinel_retention_last"),
                s.get("dropped_rounds_last"),
                s.get("get_window_latency_ms_last"),
                elapsed,
            )
    return {
        "label": args.label,
        "rounds": args.rounds,
        "history_size": args.history_size,
        "compression": compression,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cases": results,
    }


def log_markdown_summary(report: Dict[str, Any]) -> None:
    """输出 markdown 汇总表（经 logger 输出，与仓库基准脚本口径一致）。"""
    logger.info("\n## 基准汇总（label=%s）\n", report["label"])
    header = (
        "| scenario/pipeline | 窗口token峰值 | 窗口token均值 | 窗口消息峰值 | "
        "保留率(末轮) | 丢弃轮数(末轮) | 组装耗时ms(末轮) | RSS增量MB |"
    )
    logger.info("%s", header)
    logger.info("%s", "|" + "---|" * 8)
    for case in report["cases"]:
        s = case["summary"]
        logger.info(
            "| %s/%s | %s | %s | %s | %s | %s | %s | %s |",
            case["scenario"],
            case["pipeline"],
            s.get("window_total_tokens_max"),
            s.get("window_total_tokens_avg"),
            s.get("window_messages_max"),
            s.get("sentinel_retention_last"),
            s.get("dropped_rounds_last"),
            s.get("get_window_latency_ms_last"),
            s.get("rss_mb_delta"),
        )


def main() -> None:
    # Windows 控制台默认 GBK，强制 UTF-8 避免中文汇总表乱码；失败仅降级不中断
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception as err:
                logger.debug("skip stream utf-8 reconfigure: %s", err)

    parser = argparse.ArgumentParser(description="Issue #1475 context compression benchmark")
    parser.add_argument("--label", default="baseline",
                        help="运行标签：baseline=改造前，post=改造后（其他值允许用于冒烟测试）")
    parser.add_argument("--compression", action="store_true",
                        help="启用压缩管道（post 模式）：注入假摘要模型，离线复跑对比")
    parser.add_argument("--rounds", type=int, default=50, help="对话轮数（默认 50）")
    parser.add_argument("--history-size", type=int, default=20,
                        help="historySize/chatHistoryMaxTurn（默认 20，与线上一致）")
    parser.add_argument("--scenarios", default="all",
                        help="逗号分隔场景或 all：chat,tool_light,tool_heavy,long_doc")
    parser.add_argument("--pipelines", default="all", choices=["all", "react", "controller"])
    args = parser.parse_args()

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(run_all(args))

    detail_path = REPORTS_DIR / f"{args.label}_detail.json"
    summary_path = REPORTS_DIR / f"{args.label}_summary.json"
    detail_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    summary: Dict[str, Any] = {}
    for key, value in report.items():
        if key != "cases":
            summary[key] = value
    summary["cases"] = []
    for case in report["cases"]:
        summary["cases"].append(
            {"scenario": case["scenario"], "pipeline": case["pipeline"], "summary": case["summary"],
             "elapsed_s": case.get("elapsed_s")}
        )
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("\nreport written: %s", detail_path)
    logger.info("summary written: %s", summary_path)
    log_markdown_summary(report)


if __name__ == "__main__":
    main()
