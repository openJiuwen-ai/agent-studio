# -*- coding: utf-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2024-2024. All rights reserved.
"""
agentBuilder chain Template evaluator
"""

import ast
import copy
import json
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from agent_builder.serve.common.concurrency import submit_with_log_vars

from agent_builder.common.logging.base import logger
from agent_builder.prompt.common.config import LLMModelInfo
from agent_builder.prompt.tune.base.constant import TuneConstant
from agent_builder.prompt.tune.base.utils import (
    OptimizeInfo,
    LLMModelProcess,
    OnStopException,
)
from agent_builder.adapter.exception_bridge import JiuWenBaseException


class JointEvaluatorWithRef:
    """Template evaluator,evaluate the responses of the two assistants
    as good or bad based on the reference answers.
    """

    def __init__(
        self,
        model_info: LLMModelInfo,
        assistant_info: LLMModelInfo,
        optimize_info: OptimizeInfo,
        prompt: str,
    ):
        self.model_info = model_info
        self.assistant_info = assistant_info
        self.model = LLMModelProcess(model_info)  # 比较，评估
        self.assistant_model = LLMModelProcess(assistant_info)  # 推理数据
        self.data_set = optimize_info.cases
        self.retry_times = optimize_info.retry_times
        self.llm_parallel = optimize_info.llm_parallel
        self.eval_mode = optimize_info.eval_mode
        self.access_answer_prompt = prompt
        # eval_execute_num 在 OptimizeInfo 中为 Optional[int]，getattr 带默认值
        # 仅在属性缺失时生效；属性存在但为 None 时仍返回 None，后续
        # len(dataset) * self.execute_num 会抛 TypeError 使任务在评估阶段以
        # 非 400 失败。显式将 None/非正数回退到默认值，保证 total_tasks 可算
        self.execute_num = getattr(
            optimize_info, "eval_execute_num", TuneConstant.DEFAULT_EVAL_EXECUTE_NUM
        ) or TuneConstant.DEFAULT_EVAL_EXECUTE_NUM

    @staticmethod
    def parse_json(input_string, max_length=10000):
        """parse json"""
        if len(input_string) > max_length:
            logger.warning("Parse failed due to length exceed limit")
            return None
        pattern = rf"```json(.{{1,{max_length}}}?)```"
        match = re.search(pattern, input_string, re.DOTALL)

        if match:
            json_string = match.group(1).strip()
            try:
                parsed_data = json.loads(json_string)
            except json.decoder.JSONDecodeError:
                logger.warning("Parse failed due to json decode error")
                return None
            return parsed_data

        logger.info("No valid JSON string found")
        return None

    @staticmethod
    def compare_text(label, predict):
        """text mode"""
        if not isinstance(label, str) or not isinstance(predict, str):
            return 0, "Failed to compare non-string result"
        result = label.strip() == predict.strip()
        return int(result), "Same" if result else "Different"

    @staticmethod
    def compare_json(label, predict):
        """json mode"""
        """ Compare prediction with labels based on the mode """
        try:
            label_dict = ast.literal_eval(label)

        except (ValueError, SyntaxError):
            return 0, "Error: label strings is not a valid dictionary format."

        try:
            predict_dict = ast.literal_eval(predict)
        except (ValueError, SyntaxError):
            return 0, "Error: prediction strings is not a valid dictionary format."

        if label_dict == predict_dict:
            return 1, "The dictionaries are identical."

        if label_dict.keys() != predict_dict.keys():
            missing_in_dict1 = set(predict_dict.keys()) - set(label_dict.keys())
            missing_in_dict2 = set(label_dict.keys()) - set(predict_dict.keys())
            return (
                0,
                f"Key mismatch. Missing in dict1: {missing_in_dict1}. Missing in dict2: {missing_in_dict2}.",
            )

        mismatched_values = {
            key: (label_dict[key], predict_dict[key])
            for key in label_dict
            if label_dict[key] != predict_dict.get(key)
        }

        if mismatched_values:
            return 0, f"Value mismatch at keys: {mismatched_values}"

        return 1, "Dictionaries have the same keys and values."

    def compare_llm(self, question, label, predict):
        """llm mode"""
        prompt_template = self._format_prompt_template(question, predict, label)

        try:
            response = self.handle_inference_retry(prompt_template, is_assistant=False)
        except JiuWenBaseException:
            return 0, "Failed to compare result due to LLM calling."

        if not response or "content" not in response:
            return 0, "Attribute error during LLM comparison"

        compare_res = self.parse_json(response["content"])
        if not compare_res:
            return 0, "Parse JSON error: Empty result"

        score = 1 if compare_res.get("result", False) is True else 0
        reason = compare_res.get("reason", "")

        return score, reason

    def evaluate_result(self, question, label, predict):
        """eval mode"""
        if self.eval_mode == TuneConstant.EVALUATION_METHOD_JSON:
            return self.compare_json(label, predict)
        if self.eval_mode == TuneConstant.EVALUATION_METHOD_TEXT:
            return self.compare_text(label, predict)
        return self.compare_llm(question, label, predict)

    def chat_completion(self, user_prompt, system_prompt=None, is_assistant=True):
        """get llm res"""
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_prompt})
        return (
            self.assistant_model.chat(messages)
            if is_assistant
            else self.model.chat(messages)
        )

    def handle_inference_retry(self, dialogue, prompt=None, is_assistant=True):
        """Handle retries on failed inference"""
        for i in range(self.retry_times):
            try:
                return self.chat_completion(
                    user_prompt=dialogue,
                    system_prompt=prompt,
                    is_assistant=is_assistant,
                )
            except JiuWenBaseException as e:
                logger.info(f"Inference failed at round {i}/{self.retry_times}: {e}")
                if i == self.retry_times - 1:
                    raise e
        return None

    def process_example(
        self, example_idx, prompt, example, cancel_event: threading.Event
    ):
        """process"""
        if cancel_event.is_set():
            raise OnStopException("Task stopped.")
        dialogue = example["question"]
        example_evaluation = copy.deepcopy(example)
        example_evaluation["order"] = example_idx
        # 示例移除tools字段，避免内存占用过高
        example_evaluation.pop(TuneConstant.TOOLS_KEY, None)

        if example.get(TuneConstant.VARIABLE_KEY, None):
            for var_name, var_content in example[TuneConstant.VARIABLE_KEY].items():
                prompt = prompt.replace(f"{{{{{var_name}}}}}", var_content)

        if TuneConstant.RAW_PROMPT_TAG in dialogue:
            full_dialogue = dialogue.replace(TuneConstant.RAW_PROMPT_TAG, prompt)
            response = self.handle_inference_retry(full_dialogue)
            dialogue = str(example.get(TuneConstant.VARIABLE_KEY, ""))
        else:
            if example.get(TuneConstant.TOOLS_KEY, None):
                system_prompt_prefix = (
                    TuneConstant.DEFAULT_SYSTEM_PROMPT_PREFIX.replace(
                        "{{APIS_DESCRIPTION}}",
                        str(example[TuneConstant.TOOLS_KEY])
                        if example[TuneConstant.TOOLS_KEY]
                        else "None",
                    )
                )
                response = self.handle_inference_retry(
                    dialogue, system_prompt_prefix + prompt
                )
            else:
                response = self.handle_inference_retry(dialogue, prompt)
        predict = response.get("content", "")
        if not predict:
            example_evaluation["score"] = 0
            example_evaluation["predict"] = None
            return example_evaluation, 0, "Parse json error"

        # Evaluate result based on mode
        res_compare, reason = self.evaluate_result(dialogue, example["label"], predict)
        example_evaluation["score"] = res_compare
        example_evaluation["predict"] = predict
        example_evaluation["reason"] = reason

        return example_evaluation, res_compare, reason

    @staticmethod
    def merge_example_runs(run_results):
        """合并同一样本多次执行的结果：得分取均值，预测与理由优先取失败run"""
        if not run_results:
            # 所有 run 因取消/异常缺失时，返回带默认 score 的空评估，
            # 避免后续 run_results[-1][0] 抛 IndexError
            return {"score": 0}
        scores = [score for _, score in run_results]
        # 按 score 升序取失败 run（score<1）；同分时按 predict 字典序作确定性
        # tiebreaker，避免依赖 run_results 的 as_completed 完成顺序（随线程调度
        # 变化致选中失败 run 的 predict/reason 不可复现）。predict 缺失按空串兜底
        sorted_runs = sorted(
            run_results,
            key=lambda x: (x[1], str(x[0].get("predict", "") or "")),
        )
        chosen = sorted_runs[0][0]
        for run_evaluation, score in sorted_runs:
            if score < 1:
                chosen = run_evaluation
                break
        chosen["score"] = round(sum(scores) / len(scores), 4) if scores else 0
        return chosen

    def evaluate(self, prompt, dataset, cancel_event: threading.Event):
        """eval: 每个样本执行 execute_num 次推理打分，样本得分取多次均值"""
        start_time = time.perf_counter()
        logger.info(
            f"Evaluation started: dataset_size={len(dataset)}, "
            f"execute_num={self.execute_num}, llm_parallel={self.llm_parallel}."
        )
        run_results = {}
        run_durations = {}
        total_tasks = len(dataset) * self.execute_num
        # 空数据集时 total_tasks=0 → num_thread=0 → ThreadPoolExecutor 抛 ValueError；
        # 下限 1 保证至少 1 个 worker（空数据集不进循环，executor 不会真正执行任务）
        num_thread = max(1, min(self.llm_parallel, total_tasks))

        def timed_process_example(example_idx, prompt_arg, example, cancel):
            run_start = time.perf_counter()
            try:
                return self.process_example(
                    example_idx, prompt_arg, example, cancel
                )
            finally:
                run_durations.setdefault(example_idx, []).append(
                    time.perf_counter() - run_start
                )

        with ThreadPoolExecutor(max_workers=num_thread) as executor:
            futures = {}
            for example_idx, example in enumerate(dataset):
                for _ in range(self.execute_num):
                    future = submit_with_log_vars(
                        executor,
                        timed_process_example, example_idx, prompt, example,
                        cancel_event,
                    )
                    futures[future] = example_idx

            for future in as_completed(futures):
                if cancel_event.is_set():
                    logger.info("Evaluation process cancelled.")
                    return None, None, None

                try:
                    example_evaluation, res_compare, _ = future.result()
                except Exception as e:
                    logger.error(f"Error processing future result: {e}")
                    raise e

                run_results.setdefault(futures[future], []).append(
                    (example_evaluation, res_compare)
                )

        res_evaluation = []
        score_result = []
        for example_idx in sorted(run_results):
            merged_evaluation = self.merge_example_runs(run_results.get(example_idx, []))
            res_evaluation.append(merged_evaluation)
            score_result.append(merged_evaluation.get("score", 0))

        # 准确率保留原始精度用于控制流比较（acc_tmp > acc_base / 早停 / 去重
        # isclose），避免 round 两位小数后跨过比较边界造成误判早停或忽略真实
        # 提升；展示/落库的两位小数在 History.success_rate 落库点 round
        accuracy = sum(score_result) / len(score_result) if score_result else 0
        elapsed = time.perf_counter() - start_time
        all_durations = [d for durations in run_durations.values() for d in durations]
        if all_durations:
            slowest_examples = sorted(
                ((sum(durations), idx) for idx, durations in run_durations.items()),
                reverse=True,
            )[:3]
            logger.info(
                f"Evaluation finished: accuracy={accuracy:.4f}, "
                f"time_cost={elapsed:.2f}s, total_runs={len(all_durations)}, "
                f"run_time_avg={sum(all_durations) / len(all_durations):.2f}s, "
                f"run_time_max={max(all_durations):.2f}s, "
                f"slowest_examples="
                f"{[(idx, f'{total:.1f}s') for total, idx in slowest_examples]}."
            )
        else:
            logger.info(
                f"Evaluation finished: accuracy={accuracy:.4f}, "
                f"time_cost={elapsed:.2f}s, total_runs=0."
            )
        # 任一run失败的样本都算错误样本，优先选取均值最低（持续失败）的样本
        res_eval = [
            item for item in res_evaluation if item.get("score", 0) < 1
        ]
        res_eval = sorted(res_eval, key=lambda x: x.get("score", 0))
        # 截断前对同分组（同 score）打乱：单次得分（execute_num=1）恒为 0/1，
        # 稳定排序后同分样本保留下标顺序 → 每轮 critique 总是喂最靠前的失败样本，
        # 反馈多样性下降且更易触发去重重试。同分组内 random.sample 兼顾"低分优先"
        # + 组内随机（保持 merge-base 的随机抽取多样性，execute_num>1 时低分仍优先）
        max_num = TuneConstant.DEFAULT_EVAL_MAX_EXAMPLE_SAMPLE_NUM
        if len(res_eval) > max_num:
            # 按分值分组，逐组 random.sample 直到达 max_num
            grouped = {}
            for item in res_eval:
                grouped.setdefault(item.get("score", 0), []).append(item)
            res_eval = []
            for score in sorted(grouped):
                if len(res_eval) >= max_num:
                    break
                remain = max_num - len(res_eval)
                group = grouped[score]
                res_eval.extend(random.sample(group, min(remain, len(group))))
        res_eval = res_eval[:max_num]

        return accuracy, res_eval, res_evaluation

    def _format_prompt_template(self, question, predict, label):
        """format_prompt_template

        单次扫描替换三个占位符。链式 str.replace 会把插入内容里出现的
        后续占位符字面量再次重写：模型答案若含 "{{actual_answer}}" 字面
        量，第三步 replace 会把它换成参考答案，judge 收到被污染的数据，
        评分被偏置。
        """
        mapping = {
            "{{question}}": question,
            "{{answer_match}}": predict,
            "{{actual_answer}}": label,
        }
        pattern = re.compile(
            r"\{\{(question|answer_match|actual_answer)\}\}"
        )
        prompt_template = pattern.sub(
            lambda m: mapping.get("{{" + m.group(1) + "}}", ""),
            self.access_answer_prompt,
        )

        return prompt_template
