from datetime import datetime, timezone

import pytest

from openjiuwen_studio.core.scheduler.jobs import _normalize_posix_cron

croniter = pytest.importorskip("croniter")

BASE = datetime(2026, 12, 7, tzinfo=timezone.utc)  # Monday
_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


@pytest.mark.parametrize(
    "dow, expected",
    [
        # 全周区间收敛为 *（POSIX 0-7 与 croniter 语义一致）
        ("0-7", "0 9 * * *"),
        ("0-6", "0 9 * * *"),
        ("0-7,mon", "0 9 * * *"),
        ("*,wed", "0 9 * * *"),
        # 跨周环绕区间展开（有序、去重）
        ("5-1", "0 9 * * fri,sat,sun,mon"),
        ("6-7", "0 9 * * sat,sun"),
        ("7-3", "0 9 * * sun,mon,tue,wed"),
        # 普通区间与单值
        ("1-5", "0 9 * * mon,tue,wed,thu,fri"),
        ("5", "0 9 * * fri"),
        ("7", "0 9 * * sun"),
        ("07", "0 9 * * sun"),
        ("wed", "0 9 * * wed"),
        ("mon-fri", "0 9 * * mon-fri"),
        ("1,3,5", "0 9 * * mon,wed,fri"),
        # 带步长的区间：步长从区间起点按 POSIX 顺序取样
        ("0-7/2", "0 9 * * sun,tue,thu,sat"),
        ("1-7/2", "0 9 * * mon,wed,fri,sun"),
        ("1-7/9", "0 9 * * mon"),
        ("0-7/9", "0 9 * * sun"),
        ("6-7/2", "0 9 * * sat"),
        ("1-5/2", "0 9 * * mon,wed,fri"),
        # */N 步长按 POSIX（0=Sun）取样
        ("*/2", "0 9 * * sun,tue,thu,sat"),
        ("*/3", "0 9 * * sun,wed,sat"),
    ],
)
def test_normalize_dow_field(dow, expected):
    assert _normalize_posix_cron(f"0 9 * * {dow}") == expected


def _trigger_weekdays(expression):
    """Collect weekday names a cron expression fires on within a 14-day window."""
    iterator = croniter(expression, BASE)
    fired = set()
    for _ in range(60):
        moment = iterator.get_next(datetime)
        if (moment - BASE).days > 14:
            break
        fired.add(_WEEKDAYS[moment.weekday()])
    return fired


@pytest.mark.parametrize(
    "dow",
    [
        "0-7/2",
        "1-7/2",
        "6-7/2",
        "1-7/9",
        "0-7/9",
        "*/2",
        "*/3",
        "1-5/2",
        "0-6/2",
        "5-1",
        "7-3",
        "6-7",
        "0-7",
    ],
)
def test_normalized_expression_keeps_croniter_semantics(dow):
    """归一化前后表达式在 croniter 眼里的触发星期集合必须一致。"""
    raw = f"0 9 * * {dow}"
    normalized = _normalize_posix_cron(raw)
    assert _trigger_weekdays(raw) == _trigger_weekdays(
        normalized
    ), f"{raw!r} normalized to {normalized!r} changed the trigger weekdays"
