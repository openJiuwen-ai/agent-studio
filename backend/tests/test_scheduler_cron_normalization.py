"""POSIX day-of-week ranges must survive the APScheduler normalization."""

import os

# Importing the scheduler pulls in Settings, whose DB_TYPE has no default.
# These tests never touch a database.
os.environ.setdefault("DB_TYPE", "none")

from datetime import datetime, timedelta, timezone

from apscheduler.triggers.cron import CronTrigger
from croniter import croniter

from openjiuwen_studio.core.scheduler.jobs import _normalize_posix_cron

_START = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)
_DAY_NAME_TO_POSIX = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def _normalized_trigger(cron_expr: str) -> tuple[str, CronTrigger]:
    normalized = _normalize_posix_cron(cron_expr)
    return normalized, CronTrigger.from_crontab(normalized, timezone="UTC")


def _next_fires(trigger: CronTrigger, count: int) -> list[datetime]:
    fires = []
    previous = None
    now = _START
    for _ in range(count):
        previous = trigger.get_next_fire_time(previous, now)
        fires.append(previous)
        now = previous + timedelta(seconds=1)
    return fires


def test_day_of_week_zero_to_seven_schedules_every_day():
    normalized, trigger = _normalized_trigger("0 9 * * 0-7")
    fires = _next_fires(trigger, 7)

    assert normalized == "0 9 * * sun,mon,tue,wed,thu,fri,sat"
    assert [fires[i + 1] - fires[i] for i in range(6)] == [timedelta(days=1)] * 6


def test_day_of_week_zero_to_six_is_parseable_and_schedules_every_day():
    _, trigger = _normalized_trigger("0 9 * * 0-6")
    fires = _next_fires(trigger, 7)

    assert [fires[i + 1] - fires[i] for i in range(6)] == [timedelta(days=1)] * 6


def test_wraparound_day_of_week_range_is_expanded_in_posix_order():
    normalized, trigger = _normalized_trigger("0 9 * * 5-1")
    fires = _next_fires(trigger, 5)

    assert normalized == "0 9 * * fri,sat,sun,mon"
    # 2026-12-04 is a Friday, and the 09:00 fire has already passed at _START.
    assert [fire.weekday() for fire in fires] == [5, 6, 0, 4, 5]


def test_single_numeric_day_and_names_keep_their_meaning():
    assert _normalize_posix_cron("0 9 * * 1") == "0 9 * * mon"
    assert _normalize_posix_cron("0 9 * * 7") == "0 9 * * sun"
    assert _normalize_posix_cron("0 9 * * mon-fri") == "0 9 * * mon-fri"
    assert _normalize_posix_cron("0 9 * * *") == "0 9 * * *"


def test_range_ending_in_zero_uses_the_sunday_alias():
    assert _normalize_posix_cron("0 9 * * 2-0/2") == "0 9 * * tue,thu,sat"
    assert _normalize_posix_cron("0 9 * * 2-0") == "0 9 * * tue,wed,thu,fri,sat,sun"
    assert _normalize_posix_cron("0 9 * * 0-0") == "0 9 * * sun"


def test_star_step_expands_in_posix_order():
    normalized, trigger = _normalized_trigger("0 9 * * */2")
    fires = _next_fires(trigger, 8)

    assert normalized == "0 9 * * sun,tue,thu,sat"
    # 2026-12-04 is a Friday; the next 09:00 fire falls on Saturday the 5th.
    assert [fire.weekday() for fire in fires] == [5, 6, 1, 3, 5, 6, 1, 3]
    assert _normalize_posix_cron("0 9 * * */3") == "0 9 * * sun,wed,sat"
    assert _normalize_posix_cron("0 9 * * */7") == "0 9 * * sun"
    assert _normalize_posix_cron("0 9 * * 1/2") == "0 9 * * mon,wed,fri,sun"


def _normalized_posix_days(cron_expr: str) -> set[int]:
    names = _normalize_posix_cron(cron_expr).split()[-1].split(",")
    return {_DAY_NAME_TO_POSIX[name] for name in names}


def test_numeric_ranges_and_steps_match_croniter():
    checked = 0
    for start in range(8):
        for end in range(8):
            for step in range(1, 8):
                crontab = f"0 9 * * {start}-{end}/{step}"
                if not croniter.is_valid(crontab):
                    # croniter rejects genuine reversed ranges such as 5-1.
                    continue
                expanded = croniter.expand(crontab)[0][4]
                if expanded == ["*"]:
                    expected = set(range(7))
                else:
                    expected = {0 if day == 7 else day for day in expanded}
                assert _normalized_posix_days(crontab) == expected, crontab
                checked += 1
    assert checked == 301


def test_star_and_single_value_steps_match_croniter():
    crontabs = [f"0 9 * * */{step}" for step in range(1, 8)]
    crontabs += [f"0 9 * * {value}/{step}" for value in range(8) for step in range(1, 8)]

    for crontab in crontabs:
        expanded = croniter.expand(crontab)[0][4]
        if expanded == ["*"]:
            expected = set(range(7))
        else:
            expected = {0 if day == 7 else day for day in expanded}
        assert _normalized_posix_days(crontab) == expected, crontab
