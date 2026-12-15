# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""ensure_column_exists（含 TOCTOU 分支）+ truncate_dedup_memory_bytes 单测。

覆盖测试缺口：ensure_column_exists 的列存在/不存在/TOCTOU 并发补列/ALTER 失败重抛、
truncate_dedup_memory_bytes 的按字节裁剪/各 list 都剩 1 条清空。
"""

from unittest.mock import MagicMock, patch

from agent_builder.prompt.tune.storage.db_accesser import DbContextAccesser


def _make_accesser():
    """构造最小 DbContextAccesser（_progress_table.dialect 桩）。"""
    accesser = object.__new__(DbContextAccesser)
    table = MagicMock()
    table.dialect = MagicMock()
    table.dialect.column_exists_sql = lambda t, c: f"CHECK {t}.{c}"
    table.dialect.add_column_sql = lambda t, c, ty: f"ADD {t}.{c} {ty}"
    setattr(accesser, "_progress_table", table)
    return accesser


class TestEnsureColumnExists:
    """ensure_column_exists：列存在跳过/不存在 ALTER/TOCTOU 容忍/ALTER 失败重抛。"""

    @staticmethod
    def test_column_exists_skips_alter():
        """列已存在（COUNT>0）：不执行 ALTER。"""
        accesser = _make_accesser()
        with patch(
            "agent_builder.prompt.tune.storage.db_accesser.DBUtil.execute",
            return_value=[[1]],
        ) as mock_exec:
            accesser.ensure_column_exists("progress", "skipped_rounds", "INT")
        # 只调一次 column_exists_sql 查询，不调 add_column_sql
        assert mock_exec.call_count == 1

    @staticmethod
    def test_column_missing_executes_alter():
        """列不存在（COUNT=0）：执行 ALTER ADD COLUMN。"""
        accesser = _make_accesser()
        calls = {"count": 0}

        def fake_execute(sql, fetch_all=True):
            calls["count"] += 1
            if calls["count"] == 1:
                return [[0]]  # column_exists 返回 0（不存在）
            return None  # ALTER 不返回值

        with patch(
            "agent_builder.prompt.tune.storage.db_accesser.DBUtil.execute",
            side_effect=fake_execute,
        ):
            accesser.ensure_column_exists("progress", "skipped_rounds", "INT")
        # 调了两次：column_exists + ALTER
        assert calls["count"] == 2

    @staticmethod
    def test_toctou_concurrent_alter_treated_as_present():
        """TOCTOU：ALTER 报 duplicate column，重检已存在则降级 warning 不重抛。"""
        accesser = _make_accesser()
        calls = {"count": 0}

        def fake_execute(sql, fetch_all=True):
            calls["count"] += 1
            if calls["count"] == 1:
                return [[0]]  # 首次检查：不存在
            if calls["count"] == 2:
                raise RuntimeError("Duplicate column name")  # ALTER 失败（并发对端已补）
            return [[1]]  # 重检：已存在

        with patch(
            "agent_builder.prompt.tune.storage.db_accesser.DBUtil.execute",
            side_effect=fake_execute,
        ):
            # 不抛异常（TOCTOU 容忍，降级 warning）
            accesser.ensure_column_exists("progress", "skipped_rounds", "INT")
        # 调了三次：检查 + ALTER(失败) + 重检
        assert calls["count"] == 3

    @staticmethod
    def test_alter_failure_reraises_when_recheck_still_missing():
        """ALTER 失败且重检仍不存在：重抛（不静默吞）。"""
        accesser = _make_accesser()
        calls = {"count": 0}

        def fake_execute(sql, fetch_all=True):
            calls["count"] += 1
            if calls["count"] == 1:
                return [[0]]  # 首次检查：不存在
            if calls["count"] == 2:
                raise RuntimeError("permission denied")  # ALTER 失败（非 TOCTOU）
            return [[0]]  # 重检：仍不存在

        with patch(
            "agent_builder.prompt.tune.storage.db_accesser.DBUtil.execute",
            side_effect=fake_execute,
        ):
            try:
                accesser.ensure_column_exists("progress", "skipped_rounds", "INT")
                raise AssertionError("ALTER 失败且重检仍不存在应重抛")
            except RuntimeError as e:
                assert "permission denied" in str(e)


class TestTruncateDedupMemoryBytes:
    """truncate_dedup_memory_bytes：按字节裁剪/各 list 都剩 1 条清空。"""

    @staticmethod
    def test_under_limit_returns_unchanged():
        """序列化字节数 < max_bytes：不裁剪，原样返回。"""
        memory = {"seen_example_parts": ["a"], "seen_prompts": ["b"], "seen_instructions": ["c"]}
        result = DbContextAccesser.truncate_dedup_memory_bytes(memory, max_bytes=60000)
        import json
        assert json.loads(result) == {"seen_example_parts": ["a"], "seen_prompts": ["b"], "seen_instructions": ["c"]}

    @staticmethod
    def test_over_limit_trims_oldest_from_each_list():
        """超限时从各 list 头部（最旧）丢弃，直到 < max_bytes。"""
        # 每条 100 字节，3 个 list × 5 条 = 15 条 ≈ 1500+ 字节
        memory = {
            "seen_example_parts": ["x" * 100] * 5,
            "seen_prompts": ["y" * 100] * 5,
            "seen_instructions": ["z" * 100] * 5,
        }
        result = DbContextAccesser.truncate_dedup_memory_bytes(memory, max_bytes=1000)
        import json
        parsed = json.loads(result)
        # 裁剪后各 list 应比 5 条少（丢弃最旧的）
        assert len(parsed["seen_example_parts"]) < 5
        assert len(parsed["seen_prompts"]) < 5
        assert len(parsed["seen_instructions"]) < 5

    @staticmethod
    def test_all_lists_single_still_over_limit_clears():
        """各 list 都剩 1 条仍超限：清空所有 list。"""
        memory = {
            "seen_example_parts": ["x" * 10000],
            "seen_prompts": ["y" * 10000],
            "seen_instructions": ["z" * 10000],
        }
        result = DbContextAccesser.truncate_dedup_memory_bytes(memory, max_bytes=1000)
        import json
        parsed = json.loads(result)
        # 各 list 都只剩 1 条 → trimmed=False → 清空
        assert parsed["seen_example_parts"] == []
        assert parsed["seen_prompts"] == []
        assert parsed["seen_instructions"] == []
