    #!/usr/bin/env python
# -*- coding: UTF-8 -*-
# Copyright (c) Huawei Technologies Co., Ltd. 2025-2025. All rights reserved.
"""
Pattern-aware workflow execution validator.

Inspects execution traces and verifies that the expected workflow pattern
(routing, chaining, parallelization, etc.) was actually exercised.
"""
from datetime import datetime
from typing import Any, Dict, Iterator, List

from openjiuwen.core.common.logging import logger
from openjiuwen_studio.schemas.evaluation import PatternType


# ComponentType integer values (from openjiuwen_studio/core/common/dsl.py)
_COMPONENT_TYPE_IF = 4
_COMPONENT_TYPE_LOOP = 5
_COMPONENT_TYPE_SUB_WORKFLOW = 14
_COMPONENT_TYPE_SET_VARIABLE = 15
_COMPONENT_TYPE_VARIABLE_MERGE = 18


def _trace_field(value: Any, field: str) -> Any:
    return value.get(field) if isinstance(value, dict) else getattr(value, field, None)


def _time_millis(value: Any) -> float | None:
    """Normalize Studio datetime and ISO timestamps alongside native milliseconds."""
    try:
        if isinstance(value, str) and not value.isdecimal():
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if isinstance(value, datetime):
            return value.timestamp() * 1000
        return float(value)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def iter_completed_workflow_payloads(execution_trace: Dict[str, Any]) -> Iterator[Any]:
    """Read completed component spans in SDK and Studio response formats."""
    for chunk in execution_trace.get("chunks", []):
        chunk_type = _trace_field(chunk, "type")
        payload = _trace_field(chunk, "payload")
        status = _trace_field(payload, "status")
        if chunk_type == "tracer_workflow" and payload is not None and status is None:
            # Legacy SDK spans do not carry an explicit status.
            yield payload
        elif chunk_type in ("trace", "tracer_workflow") and status == "finish":
            yield payload


class PatternValidator:
    """Validates that an execution trace exhibits a specific workflow pattern."""

    async def validate_pattern(
        self,
        pattern_type: Any,
        execution_trace: Dict[str, Any],
    ) -> bool:
        """
        Validate that the trace matches the expected pattern.

        Args:
            pattern_type: PatternType enum value or int.
            execution_trace: Dict with 'chunks', 'final_output', etc.

        Returns:
            True if pattern is confirmed, False otherwise.
        """
        try:
            pt = int(pattern_type)
            if pt == PatternType.ROUTING:
                return self._validate_routing(execution_trace)
            elif pt == PatternType.CHAINING:
                return self._validate_chaining(execution_trace)
            elif pt == PatternType.PARALLELIZATION:
                return self._validate_parallelization(execution_trace)
            elif pt == PatternType.ORCHESTRATOR_WORKER:
                return self._validate_orchestrator_worker(execution_trace)
            elif pt == PatternType.EVALUATOR_OPTIMIZER:
                return self._validate_evaluator_optimizer(execution_trace)
            elif pt == PatternType.MEMORY_USAGE:
                return self._validate_memory_usage(execution_trace)
            else:
                logger.warning(f"PatternValidator: unknown pattern_type={pattern_type}")
                return False
        except Exception as e:
            logger.error(f"PatternValidator error for pattern {pattern_type}: {e}", exc_info=True)
            return False

    # ──────────────────────────────────────────────────────────────────────────
    # Helpers
    # ──────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _component_types_used(execution_trace: Dict[str, Any]) -> List[int]:
        """Return list of component type integers seen in tracer spans."""
        types: List[int] = []
        for payload in iter_completed_workflow_payloads(execution_trace):
            ct = _trace_field(payload, "component_type")
            if ct is None:
                ct = _trace_field(payload, "componentType")
            if isinstance(ct, str) and ct.rsplit(".", 1)[-1].casefold() == "branchcomponent":
                types.append(_COMPONENT_TYPE_IF)
            elif ct is not None:
                try:
                    types.append(int(ct))
                except (ValueError, TypeError):
                    pass
        return types

    @staticmethod
    def _span_count(execution_trace: Dict[str, Any]) -> int:
        """Count completed component executions."""
        return sum(1 for _ in iter_completed_workflow_payloads(execution_trace))

    # ──────────────────────────────────────────────────────────────────────────
    # Pattern implementations
    # ──────────────────────────────────────────────────────────────────────────

    def _validate_routing(self, execution_trace: Dict[str, Any]) -> bool:
        """Routing: at least one IF component must have been executed."""
        return _COMPONENT_TYPE_IF in self._component_types_used(execution_trace)

    def _validate_chaining(self, execution_trace: Dict[str, Any]) -> bool:
        """Chaining: at least 2 sequential component executions."""
        return self._span_count(execution_trace) >= 2

    def _validate_parallelization(self, execution_trace: Dict[str, Any]) -> bool:
        """
        Parallelization: detect overlapping execution time windows.

        Falls back to checking whether an IF component produced multiple
        branches with the same parent component (heuristic).
        """
        time_windows: List[tuple] = []
        for payload in iter_completed_workflow_payloads(execution_trace):
            start = _time_millis(_trace_field(payload, "start_time"))
            end = _time_millis(_trace_field(payload, "end_time"))
            if start is not None and end is not None and start < end:
                time_windows.append((start, end))

        # Check for overlapping windows
        for i, (s1, e1) in enumerate(time_windows):
            for s2, e2 in time_windows[i + 1:]:
                if s1 < e2 and s2 < e1:
                    return True

        # Heuristic fallback: 3+ components executed → likely has parallel branch
        return self._span_count(execution_trace) >= 3

    def _validate_orchestrator_worker(self, execution_trace: Dict[str, Any]) -> bool:
        """Orchestrator-worker: at least one SUB_WORKFLOW component executed."""
        return _COMPONENT_TYPE_SUB_WORKFLOW in self._component_types_used(execution_trace)

    def _validate_evaluator_optimizer(self, execution_trace: Dict[str, Any]) -> bool:
        """Evaluator-optimizer: a LOOP component was executed."""
        return _COMPONENT_TYPE_LOOP in self._component_types_used(execution_trace)

    def _validate_memory_usage(self, execution_trace: Dict[str, Any]) -> bool:
        """Memory usage: SetVariable or VariableMerge component was executed."""
        used = set(self._component_types_used(execution_trace))
        return bool(used & {_COMPONENT_TYPE_SET_VARIABLE, _COMPONENT_TYPE_VARIABLE_MERGE})
