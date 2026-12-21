# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.

import copy
import random
import re
import time
from typing import Optional, List

from agent_builder.common.exception.status_code import StatusCode
from agent_builder.common.logging.base import logger
from agent_builder.prompt.tune.base.constant import TuneConstant
from agent_builder.prompt.tune.base.similarity import (
    is_append_only_rewrite,
    is_duplicate,
    is_duplicate_equal_in,
    is_duplicate_in,
)
from agent_builder.prompt.tune.instruction.base_optimizer import (
    BasicOptimizer,
    OptimizeOutput,
    OptimizeAlgoConfig,
)
from agent_builder.adapter.exception_bridge import JiuWenBaseException


class GreedyOptimizer(BasicOptimizer):
    def __init__(self, opt_algo_config: OptimizeAlgoConfig):
        super().__init__(
            opt_algo_config.model,
            opt_algo_config.stop_event,
            opt_algo_config.evaluator,
            opt_algo_config.tools,
            opt_algo_config.user_compare_rule,
        )
        self._params = opt_algo_config.params
        self._get_full_prompt = opt_algo_config.prompt_combine_func

    @staticmethod
    def _parse_optimized_prompt(content) -> Optional[str]:
        """
        Extracts and returns meta content between <PROMPT_OPTIMIZED> tags
        """
        prompt_meta_pattern = (
            r"<PROMPT_OPTIMIZED>((?:(?!<PROMPT_OPTIMIZED>).)*?)</PROMPT_OPTIMIZED>"
        )
        prompt_meta_match = re.search(prompt_meta_pattern, content, re.DOTALL)

        if not prompt_meta_match:
            logger.warning("parse optimized prompt failed")
            return None

        prompt_meta_content = prompt_meta_match.group(1)
        return prompt_meta_content.replace("<prompt_base>", "").replace(
            "</prompt_base>", ""
        )

    @staticmethod
    def _parse_optimized_placeholders(content):
        """
        Extracts placeholders and returns them as a list of dictionaries
        """
        placeholder_pattern = r"<PLACEHOLDER_OPTIMIZED>((?:(?!<PLACEHOLDER_OPTIMIZED>).)*?)</PLACEHOLDER_OPTIMIZED>"
        placeholder_match = re.search(placeholder_pattern, content, re.DOTALL)

        if not placeholder_match:
            logger.warning("parse optimized placeholders failed")
            return None

        placeholder_content = placeholder_match.group(1)

        pattern = re.compile(r"<([^<>]{1,50})>([^<]*?)</\1>", re.S)
        matches = pattern.findall(placeholder_content)

        return [
            {"name": tag.strip(), "content": content.strip()}
            for tag, content in matches
        ]

    @staticmethod
    def _prepare_critique_prompt(
        template, instruction, placeholder_contents, error_cases, reflections
    ):
        """
        Generates a critique prompt by filling in the template with provided details
        """
        prompt = template.replace("{{PROMPT_META_TEMPLATE}}", instruction)
        prompt = prompt.replace("{{PLACEHOLDER_CONTENTS}}", placeholder_contents)
        prompt = prompt.replace("{{ERROR_CASES}}", error_cases)
        prompt = prompt.replace("{{REFLECTIONS_ON_ERROR_CASES}}", reflections)
        return prompt

    @staticmethod
    def _fill_prompt(instruction, placeholder):
        """
        Replaces placeholders in the instruction with provided content
        """
        if not placeholder:
            return instruction

        for p in placeholder:
            name = p.get("name")
            content = p.get("content")
            if name and content:
                instruction = instruction.replace(f"{{{{{name}}}}}", content)

        return instruction

    def do_optimize(
        self, prompt: str, bad_cases: List, dataset: List, placeholder: Optional[List] = None
    ) -> OptimizeOutput:
        total_start = time.perf_counter()
        critique_start = time.perf_counter()
        textual_gradient, error_example_string = self._get_textual_gradient(
            prompt, bad_cases, self._params.external_knowledge
        )
        critique_time = time.perf_counter() - critique_start

        generation_start = time.perf_counter()
        # 判重基线用传入的 placeholder（beam 父候选自带）或全局当前占位符；
        # is not None 区分"未传"与"显式传空列表 []"（合法无占位符候选），
        # 避免 or 把 [] 误判为未传回退全局
        effective_placeholder = placeholder if placeholder is not None else self._params.placeholder
        # 判重基线用 _fill_prompt（指令+placeholder，不含 examples/answer_format 共享段），
        # 避免共享示例段抬高 ratio 误判有效候选为重复
        baseline_full_prompt = self._fill_prompt(prompt, effective_placeholder)
        if not is_duplicate_in(baseline_full_prompt, self._seen_prompts):
            self._seen_prompts.append(baseline_full_prompt)
        if not is_duplicate_in(prompt, self._seen_instructions):
            self._seen_instructions.append(prompt)
        rejected_full_prompts = []
        rejected_count = 0
        last_rejection = None
        prompt_update, placeholder_update = None, None
        for attempt in range(TuneConstant.DEFAULT_LLM_CHAT_RETRY_TIMES):
            # 仅在候选命中重复/追加式改写时注入对应避重引导；parse_failed
            # （缺 <PROMPT_OPTIMIZED> 或空白）注入 dedup_retry_guidance 与真实
            # 失败原因不符，改为不注入引导，让 LLM 自由重试格式
            extra_guidance = (
                self._prompt_pool[
                    "append_retry_guidance"
                    if last_rejection == "append_only"
                    else "dedup_retry_guidance"
                ]
                if last_rejection in ("append_only", "duplicate")
                else None
            )
            attempt_start = time.perf_counter()
            if not effective_placeholder:
                prompt_update = self._process_without_placeholder(
                    prompt,
                    error_example_string,
                    textual_gradient,
                    self._tools,
                    extra_guidance=extra_guidance,
                )
                placeholder_update = None
            else:
                prompt_update, placeholder_update = self._process_with_placeholder(
                    prompt,
                    error_example_string,
                    textual_gradient,
                    self._tools,
                    extra_guidance=extra_guidance,
                    placeholder=effective_placeholder,
                )
            attempt_time = time.perf_counter() - attempt_start
            # 仅接受非空（strip 后非空白）的候选；空白内容（<PROMPT_OPTIMIZED>
            # 内只有空白）视为提取失败，继续重试而非当作有效候选送评估
            if not prompt_update or not prompt_update.strip():
                last_rejection = "parse_failed"
                logger.info(
                    f"Refine attempt {attempt + 1}: time_cost={attempt_time:.2f}s, "
                    f"parse_failed."
                )
                continue
            # 指令本体级判定：完整提示词含系统追加的示例段，LLM 在指令前后追加
            # 示例/说明会稀释整体相似度导致漏判，故先对指令本体判重并检测
            # "原样保留原文、仅追加内容"的无效改写。
            # 但仅优化占位符的候选（指令本体未变、placeholder 实质改写）是有效候选，
            # 不应在指令本体判重这一关被误拒——仅当占位符未实质改写时才判本体重复，
            # 占位符有变化时留给后续完整提示词判重（行 192，含 placeholder 变化）决定
            placeholder_changed = self.placeholder_content_changed(
                placeholder_update, effective_placeholder
            )
            if not placeholder_changed and is_duplicate_in(
                prompt_update, [prompt, *self._seen_instructions]
            ):
                last_rejection = "duplicate"
                rejected_count += 1
                logger.info(
                    f"Refine attempt {attempt + 1}: time_cost={attempt_time:.2f}s, "
                    f"instruction duplicated with baseline, retrying with dedup "
                    f"guidance."
                )
                prompt_update = None
                continue
            if not placeholder_changed and is_append_only_rewrite(
                prompt_update, prompt
            ):
                last_rejection = "append_only"
                rejected_count += 1
                logger.info(
                    f"Refine attempt {attempt + 1}: time_cost={attempt_time:.2f}s, "
                    f"append-only rewrite of baseline, retrying with append "
                    f"guidance."
                )
                prompt_update = None
                continue
            # 判重用 _fill_prompt（不含 examples 共享段），避免共享段抬高 ratio 误判；
            # 占位符改写时豁免相似度阈值误判（指令本体相同、placeholder 小幅改写，
            # 归一化相似度高于阈值但属有效候选），但**不豁免归一化相等**——
            # 指令+placeholder 完全相同=已评估过的候选，不应再次评估（巡检 #14）
            candidate_full_prompt = self._fill_prompt(
                prompt_update, placeholder_update
            )
            seen_list = [*rejected_full_prompts, *self._seen_prompts]
            is_dup = (
                is_duplicate_equal_in(candidate_full_prompt, seen_list)
                if placeholder_changed
                else is_duplicate_in(candidate_full_prompt, seen_list)
            )
            if not is_dup:
                logger.info(
                    f"Refine attempt {attempt + 1}: time_cost={attempt_time:.2f}s, "
                    f"accepted."
                )
                break
            last_rejection = "duplicate"
            rejected_count += 1
            rejected_full_prompts.append(candidate_full_prompt)
            logger.info(
                f"Refine attempt {attempt + 1}: time_cost={attempt_time:.2f}s, "
                f"duplicated with baseline, retrying with dedup guidance."
            )
            prompt_update = None
        generation_time = time.perf_counter() - generation_start
        if not prompt_update or not prompt_update.strip():
            # 重试耗尽仍无有效改写（含空白候选）：跳过本轮评估，避免重复版本进入历史
            self._skip_rounds += 1
            logger.warning(
                f"Refine attempts exhausted without a valid rewrite "
                f"(attempts={attempt + 1}, rejected={rejected_count}, "
                f"cumulative_skip_rounds={self._skip_rounds}); "
                f"skipping evaluation this round."
            )
            # 裁剪去重记忆：本方法开头已把基线写入 _seen_prompts/_seen_instructions，
            # 跳过分支须同样裁剪（BeamSearch 对每父候选调本方法，全无效跳过时基线
            # 随轮次/父候选持续增长，违背去重窗口 10 条 + 放大 O(n²) 比对）
            self._seen_prompts = self._seen_prompts[-TuneConstant.DEDUP_MEMORY_MAX_SIZE:]
            self._seen_instructions = self._seen_instructions[-TuneConstant.DEDUP_MEMORY_MAX_SIZE:]
            return OptimizeOutput(prompt=None, placeholder=None, score=None)
        optimized_full_prompt = self._get_full_prompt(prompt_update, placeholder_update)
        # 判重用 _fill_prompt（不含 examples 共享段）；evaluate 用完整 optimized_full_prompt
        optimized_dedup_prompt = self._fill_prompt(prompt_update, placeholder_update)
        if not is_duplicate_in(optimized_dedup_prompt, self._seen_prompts):
            self._seen_prompts.append(optimized_dedup_prompt)
        if not is_duplicate_in(prompt_update, self._seen_instructions):
            self._seen_instructions.append(prompt_update)
        eval_start = time.perf_counter()
        acc, sampled_incorrect_data, evaluations = self._evaluator.evaluate(
            optimized_full_prompt, dataset, self._stop_event
        )
        eval_time = time.perf_counter() - eval_start
        # 裁剪去重记忆到最近 N 条，避免无界累积（O(n²) 全量比对 CPU 退化 +
        # dedup_memory JSON 超 MySQL TEXT 64KB）；只保留最近 DEDUP_MEMORY_MAX_SIZE 条
        self._seen_prompts = self._seen_prompts[-TuneConstant.DEDUP_MEMORY_MAX_SIZE:]
        self._seen_instructions = self._seen_instructions[-TuneConstant.DEDUP_MEMORY_MAX_SIZE:]
        logger.info(
            f"Greedy optimize finished: critique_time={critique_time:.2f}s, "
            f"generation_time={generation_time:.2f}s "
            f"(attempts={attempt + 1}, dedup_rejected={rejected_count}), "
            f"eval_time={eval_time:.2f}s, "
            f"total_time={time.perf_counter() - total_start:.2f}s, "
            f"dataset_size={len(dataset)}, seen_prompts={len(self._seen_prompts)}, "
            f"skip_rounds={self._skip_rounds}, score={acc}."
        )
        return OptimizeOutput(
            prompt=prompt_update,
            placeholder=placeholder_update,
            score=acc,
            error_cases=sampled_incorrect_data or [],
            evaluations=evaluations or [],
        )

    @staticmethod
    def placeholder_content_changed(new_placeholders, original_placeholders) -> bool:
        """判断占位符内容是否发生实质改写。

        仅优化占位符的候选（指令本体未变、placeholder content 改写）是有效候选，
        不应被指令本体判重误拒。比较 new_placeholders 与 original_placeholders
        中各占位符的 content，任一不同、或数量增减，即视为实质改写。
        """
        if not new_placeholders:
            return False
        original_by_name = {
            p.get("name"): p.get("content", "")
            for p in (original_placeholders or [])
            if isinstance(p, dict)
        }
        # 数量变化（新列表比原列表多/少占位符）视为实质改写：
        # 模型漏输出或新增占位符都是 placeholder 集合变化，应豁免指令级判重
        if len(new_placeholders) != len(original_placeholders or []):
            return True
        for p in new_placeholders:
            if not isinstance(p, dict):
                continue
            name = p.get("name")
            if name is None:
                return True
            if p.get("content", "") != original_by_name.get(name, ""):
                return True
        return False

    def _process_with_placeholder(
        self, instruction, error_example_string, textual_gradient, tools,
        extra_guidance=None, placeholder=None,
    ):
        """处理有占位符的情况"""
        # 用传入的 placeholder（beam 父候选自带）或全局当前占位符
        effective_placeholder = placeholder if placeholder is not None else self._params.placeholder
        self._params.opt_placeholder = "\n".join(
            "{{{}}}".format(p) for p in self._params.opt_schema if p
        )
        placeholder_contents = "".join(
            f"<{p['name']}>\n{p['content']}\n</{p['name']}>\n"
            for p in effective_placeholder
        )

        opt_prompt_meta = self._prepare_critique_prompt(
            self._prompt_pool["critique_refine_template_meta"],
            instruction,
            placeholder_contents,
            error_example_string,
            textual_gradient,
        )
        opt_prompt_meta = opt_prompt_meta.replace(
            "{{API_TOOLS_DESCRIPTION}}", str(tools) if tools else "None"
        )
        if extra_guidance:
            opt_prompt_meta += extra_guidance
        refined_meta = self._chat_completion(opt_prompt_meta)
        meta_update_res = self._parse_optimized_prompt(refined_meta)

        # 更新占位符
        schema_update_res = None
        optimized_placeholders = copy.deepcopy(effective_placeholder)
        if self._params.opt_schema:
            fixed_placeholders = [
                p
                for p in effective_placeholder
                if p.get("name") not in self._params.opt_schema
            ]
            opt_placeholders = [
                p
                for p in effective_placeholder
                if p.get("name") in self._params.opt_schema
            ]
            instruction = self._fill_prompt(instruction, fixed_placeholders)
            placeholder_contents = "".join(
                f"<{p['name']}>\n{p['content']}\n</{p['name']}>\n"
                for p in opt_placeholders
            )
            opt_prompt_schema = self._prepare_critique_prompt(
                self._prompt_pool["critique_refine_template_schema"],
                instruction,
                placeholder_contents,
                error_example_string,
                textual_gradient,
            )
            opt_prompt_schema = opt_prompt_schema.replace(
                "{{API_TOOLS_DESCRIPTION}}", str(tools) if tools else "None"
            )
            opt_prompt_schema = opt_prompt_schema.replace(
                "{{PLACEHOLDER_TO_OPTIMIZE}}", self._params.opt_placeholder
            )
            schema_update_res = self._chat_completion(opt_prompt_schema)
            schema_update_res = self._parse_optimized_placeholders(schema_update_res)

        if not schema_update_res:
            return meta_update_res, optimized_placeholders

        self._placeholder_update(schema_update_res, optimized_placeholders)
        return meta_update_res, optimized_placeholders

    def _process_without_placeholder(
        self, instruction, example_string, critique_text, tools, extra_guidance=None
    ):
        """处理没有占位符的情况"""
        opt_prompt_meta = self._prompt_pool["critique_refine_template_normal"]
        opt_prompt_meta = opt_prompt_meta.replace(
            "{{PROMPT_META_TEMPLATE}}", instruction
        )
        opt_prompt_meta = opt_prompt_meta.replace("{{ERROR_CASES}}", example_string)
        opt_prompt_meta = opt_prompt_meta.replace(
            "{{REFLECTIONS_ON_ERROR_CASES}}", critique_text
        )
        opt_prompt_meta = opt_prompt_meta.replace(
            "{{API_TOOLS_DESCRIPTION}}", str(tools) if tools else "None"
        )
        if extra_guidance:
            opt_prompt_meta += extra_guidance

        refined_meta = self._chat_completion(opt_prompt_meta)

        return self._parse_optimized_prompt(refined_meta)

    def _placeholder_update(self, new_placeholders: List, placeholders_to_update: List):
        """
        Updates placeholders based on update results
        """
        if not new_placeholders or not self._params.opt_placeholder:
            return
        for update_item in new_placeholders:
            name = update_item.get("name")
            content = update_item.get("content")

            if not name or not content or name not in self._params.opt_placeholder:
                continue

            for i, base_item in enumerate(placeholders_to_update):
                if name == base_item.get("name", ""):
                    placeholders_to_update[i]["content"] = content
                    break


class BeamSearchOptimizer(GreedyOptimizer):
    def __init__(self, opt_algo_config: OptimizeAlgoConfig):
        super().__init__(opt_algo_config)
        self._candidates = []

    def do_optimize(
        self, prompt: str, bad_cases: List, dataset: List, placeholder: Optional[List] = None
    ) -> OptimizeOutput:
        """
        Generates and applies a critique to improve instruction based on errors
        """
        beam_start = time.perf_counter()
        if len(dataset) > TuneConstant.DEFAULT_TRAIN_DATASET_NUM:
            train_data = random.sample(
                dataset, k=TuneConstant.DEFAULT_TRAIN_DATASET_NUM
            )
        else:
            train_data = dataset

        if not self._candidates:
            self._candidates.append((prompt, self._params.placeholder))

        if not self._evaluator:
            raise JiuWenBaseException(
                StatusCode.PROMPT_OPTIMIZE_REFINE_INSTRUCTION_ERROR.code,
                StatusCode.PROMPT_OPTIMIZE_REFINE_INSTRUCTION_ERROR.errmsg.format(
                    error_msg="Candidates optimization without evaluator"
                ),
            )

        candidate_prompts_with_score = []
        # 跟踪有效子代数：若全部子代被判重复/append-only 跳过，返回 None 跳过本轮，
        # 不评估基线登记重复版本（评估噪声可能将基线当作提升）
        valid_children = 0

        for candidate in self._candidates:
            full_prompt = self._get_full_prompt(candidate[0], candidate[1])
            # 判重基线用 _fill_prompt（不含 examples 共享段），与 Greedy 口径一致
            full_dedup_prompt = self._fill_prompt(candidate[0], candidate[1])
            score, _, _ = self._evaluator.evaluate(
                full_prompt, train_data, self._stop_event
            )
            candidate_prompts_with_score.append((candidate[0], candidate[1], score))
            # 保存 _skip_rounds：super().do_optimize(Greedy) retry 耗尽会自增
            # _skip_rounds，一轮 beam 多个父候选全无效会重复累加致虚高；
            # beam 循环内不让 Greedy 累加，由 valid_children==0 统一累加一次
            saved_skip_rounds = self._skip_rounds
            opt_result = super().do_optimize(candidate[0], bad_cases, train_data, placeholder=candidate[1])
            self._skip_rounds = saved_skip_rounds
            prompt_candidate, placeholder_candidate = (
                opt_result.prompt,
                opt_result.placeholder,
            )
            # 重写无效（重复/仅追加/解析失败）时跳过该子代，不进入候选集
            if not prompt_candidate:
                logger.info(
                    "Beam search: candidate rewrite invalid, child skipped."
                )
                continue
            # "原样保留原文仅追加内容"的子代与父代实质相同，不进入候选集
            if is_append_only_rewrite(prompt_candidate, candidate[0]):
                logger.info(
                    "Beam search: append-only rewrite of parent, child skipped."
                )
                continue
            # 判重用 _fill_prompt（不含 examples 共享段），与 Greedy 口径一致
            optimized_full_prompt = self._fill_prompt(
                prompt_candidate, placeholder_candidate
            )
            # 占位符改写时跳过完整提示词判重（与 Greedy do_optimize 一致），
            # 占位符小幅改写归一化相似度仍高于阈值，但属有效候选
            placeholder_changed = self.placeholder_content_changed(
                placeholder_candidate, candidate[1]
            ) if candidate[1] is not None else False
            if (
                not placeholder_changed
                and is_duplicate(optimized_full_prompt, full_dedup_prompt)
            ):
                logger.info(
                    "Beam search: child duplicated with parent, skipped."
                )
                continue
            # evaluate 用完整提示词（含 examples 段），判重用 _fill_prompt（不含）
            optimized_full_prompt = self._get_full_prompt(
                prompt_candidate, placeholder_candidate
            )
            score, _, _ = self._evaluator.evaluate(
                optimized_full_prompt, train_data, self._stop_event
            )
            valid_children += 1
            candidate_prompts_with_score.append(
                (prompt_candidate, placeholder_candidate, score)
            )

        # 检查最优提示词是否在候选集中
        is_contain_best_prompt = False
        for candidate in self._candidates:
            if prompt == candidate[0]:
                is_contain_best_prompt = True
                break

        if not is_contain_best_prompt:
            # 保存 _skip_rounds：与主循环一致，super().do_optimize(Greedy) retry
            # 耗尽会自增，兜底分支不让 Greedy 累加（由 valid_children==0 统一累加）
            saved_skip_rounds = self._skip_rounds
            opt_result = super().do_optimize(prompt, bad_cases, train_data)
            self._skip_rounds = saved_skip_rounds
            prompt_candidate, placeholder_candidate = (
                opt_result.prompt,
                opt_result.placeholder,
            )
            # 重写无效或仅追加式改写时跳过，不进入候选集
            if prompt_candidate and not is_append_only_rewrite(prompt_candidate, prompt):
                # 判重用 _fill_prompt（不含 examples 共享段），与主循环/Greedy 口径一致
                optimized_dedup_prompt = self._fill_prompt(
                    prompt_candidate, placeholder_candidate
                )
                baseline_dedup_prompt = self._fill_prompt(
                    prompt, self._params.placeholder
                )
                # 占位符改写时跳过完整提示词判重（与 Greedy do_optimize 一致），
                # 占位符小幅改写归一化相似度仍高于阈值，但属有效候选
                placeholder_changed = self.placeholder_content_changed(
                    placeholder_candidate, self._params.placeholder
                ) if placeholder_candidate is not None else False
                if (
                    not placeholder_changed
                    and is_duplicate(optimized_dedup_prompt, baseline_dedup_prompt)
                ):
                    logger.info(
                        "Beam search: fallback child duplicated with baseline, skipped."
                    )
                else:
                    # evaluate 用完整提示词（含 examples 段），判重用 _fill_prompt（不含）
                    optimized_full_prompt = self._get_full_prompt(
                        prompt_candidate, placeholder_candidate
                    )
                    score, _, _ = self._evaluator.evaluate(
                        optimized_full_prompt, train_data, self._stop_event
                    )
                    valid_children += 1
                    candidate_prompts_with_score.append(
                        (prompt_candidate, placeholder_candidate, score)
                    )
        sorted_candidates = sorted(
            candidate_prompts_with_score,
            key=lambda x: x[2] if x[2] is not None else -1,
            reverse=True,
        )
        deduped_candidates = []
        kept_full_prompts = []
        kept_instructions = []
        kept_placeholders = []
        for candidate in sorted_candidates:
            # 判重用 _fill_prompt（不含 examples 共享段），与主循环/Greedy 口径一致；
            # 只比本轮 kept_full_prompts（Greedy 已把候选写入 self._seen_prompts），
            # 不混合 seen_prompts 否则所有候选都命中被 continue 致 deduped 为空
            candidate_full_prompt = self._fill_prompt(candidate[0], candidate[1])
            # 占位符改写时跳过完整提示词判重（与 Greedy do_optimize 一致）；
            # 候选占位符与所有已保留占位符都不同才视为 placeholder_changed
            placeholder_changed = all(
                self.placeholder_content_changed(candidate[1], kept)
                for kept in kept_placeholders
            ) if kept_placeholders else False
            if (
                not placeholder_changed
                and is_duplicate_in(candidate_full_prompt, kept_full_prompts)
            ):
                continue
            kept_full_prompts.append(candidate_full_prompt)
            kept_instructions.append(candidate[0])
            kept_placeholders.append(candidate[1])
            deduped_candidates.append(candidate)
            if len(deduped_candidates) >= TuneConstant.DEFAULT_PROMPT_CANDIDATES_NUM:
                break
        # 全部子代被判重复/append-only 跳过：无有效子代，返回 None 跳过本轮，
        # 不评估基线登记重复版本（评估噪声可能将基线当作提升）
        if valid_children == 0:
            # 本轮 beam 所有父候选的子代都无效：累加一次 _skip_rounds
            # （super().do_optimize 的累加已在上文保存/恢复屏蔽，避免重复计数）
            self._skip_rounds += 1
            # 重置候选集：下轮从当前最优 prompt 重初始化（line 435），
            # 避免复用陈旧多父候选重复评估/重复生成子代（卡死空耗，巡检 #3）
            self._candidates = []
            logger.warning(
                f"Beam search: no valid child candidate (all skipped as "
                f"duplicate/append-only, cumulative_skip_rounds={self._skip_rounds}); "
                f"skipping evaluation this round."
            )
            return OptimizeOutput(prompt=None, placeholder=None, score=None)
        self._candidates = deduped_candidates
        logger.info(
            f"Beam search optimize finished: candidates={len(self._candidates)}, "
            f"time_cost={time.perf_counter() - beam_start:.2f}s, "
            f"train_data_size={len(train_data)}, dataset_size={len(dataset)}."
        )
        return self._evaluate_topn_candidate(dataset)

    def _evaluate_topn_candidate(self, dataset: List, top_n: int = 2) -> OptimizeOutput:
        n_eval_prompt = min(top_n, len(self._candidates))
        best_score, best_prompt_idx = -1, 0
        best_error_cases = []
        best_evaluations = []
        for i in range(n_eval_prompt):
            candidate = self._candidates[i]
            full_prompt = self._get_full_prompt(candidate[0], candidate[1])
            score, sampled_incorrect_data, evaluations = self._evaluator.evaluate(
                full_prompt, dataset, self._stop_event
            )
            if score is not None and best_score < score:
                best_score = score
                best_prompt_idx = i
                best_error_cases = sampled_incorrect_data
                best_evaluations = evaluations

        best_candidate = self._candidates[best_prompt_idx]
        return OptimizeOutput(
            prompt=best_candidate[0],
            placeholder=best_candidate[1],
            score=best_score,
            error_cases=best_error_cases or [],
            evaluations=best_evaluations or [],
        )


def get_selected_algorithm(algo_name: str, opt_algo_config: OptimizeAlgoConfig):
    """get selected algorithm"""
    algorithm_map = {
        "greedy": GreedyOptimizer,
        "beamsearch": BeamSearchOptimizer,
    }
    algo_name = algo_name.lower().strip()
    logger.info("use {} method optimize the task".format(algo_name))
    func = algorithm_map.get(algo_name)
    if not func:
        raise ValueError(f"Unknown algorithm: {algo_name}")
    return func(opt_algo_config)
