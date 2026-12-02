"""Redmine 連携の3者比較（redmine_sync/merge.py）と日付変換（redmine_sync/dates.py）。"""

from datetime import date

import pytest

from gui.gantt_edit import WorkDayCalendar
from redmine_sync import dates
from redmine_sync.merge import Action, Change, Owner, compare, decide, decide_all, normalize

# 分類: core（pytest だけで動く）
pytestmark = pytest.mark.core


# -- 3者比較 ---------------------------------------------------------------------------


@pytest.mark.parametrize("local, remote, base, expected", [
    ("a", "a", "a", Change.NONE),
    ("a", "b", "a", Change.REMOTE),
    ("b", "a", "a", Change.LOCAL),
    ("b", "b", "a", Change.SAME),
    ("b", "c", "a", Change.CONFLICT),
])
def test_compare(local, remote, base, expected):
    assert compare(local, remote, base) == expected


def test_compare_without_a_base_is_a_first_match():
    assert compare("a", "a") == Change.SAME
    assert compare("a", "b") == Change.CONFLICT


def test_values_are_normalized_before_comparing():
    assert normalize("") is None and normalize("  ") is None
    assert normalize(" 3 ") == 3 and normalize(3.0) == 3
    assert compare("3", 3, " 3") == Change.NONE  # カスタムフィールドは文字列で返る
    assert compare(None, "", None) == Change.NONE


@pytest.mark.parametrize("owner, change, expected", [
    (Owner.APP, ("a", "b", "a"), Action.PROPOSE),  # Redmine で日程が変わった → 変更案の候補
    (Owner.APP, ("b", "a", "a"), Action.PUSH),
    (Owner.APP, ("b", "c", "a"), Action.ASK),
    (Owner.REDMINE, ("a", "b", "a"), Action.PULL),
    (Owner.REDMINE, ("b", "a", "a"), Action.KEEP_LOCAL),  # アプリで手直しした実績は送らずに残す
    (Owner.REDMINE, ("b", "c", "a"), Action.KEEP_LOCAL),  # Redmine が変わっても手直しは上書きしない
    (Owner.SHARED, ("a", "b", "a"), Action.PULL),
    (Owner.SHARED, ("b", "a", "a"), Action.PUSH),
    (Owner.SHARED, ("b", "c", "a"), Action.ASK),
    (Owner.SHARED, ("b", "b", "a"), Action.UPDATE_BASE),
    (Owner.SHARED, ("a", "a", "a"), Action.NOTHING),
])
def test_decide_by_owner(owner, change, expected):
    assert decide("f", owner, *change).action == expected


def test_decide_all_treats_missing_base_fields_as_a_first_match():
    owners = {"status": Owner.SHARED, "due_date": Owner.APP}
    result = decide_all(owners, {"status": "done", "due_date": "2026-10-09"},
                        {"status": "done", "due_date": "2026-10-12"}, {"status": "in_progress"})
    by_field = {d.field: d for d in result}
    assert by_field["status"].action == Action.UPDATE_BASE
    assert by_field["due_date"].change == Change.CONFLICT and by_field["due_date"].action == Action.ASK


# -- 日付変換 ---------------------------------------------------------------------------


def test_end_and_due_dates():
    # 水〜金の3日のタスクは、アプリでは終了日（exclusive）が土曜、Redmine の期日は金曜
    assert dates.end_to_due("2026-10-10") == "2026-10-09"
    assert dates.due_to_end(date(2026, 10, 9)) == "2026-10-10"


def test_working_days_and_warnings():
    cal = WorkDayCalendar(common_holidays={date(2026, 10, 12)}, holidays_by_team={"TEAM_1": {date(2026, 10, 14)}})
    assert dates.working_days(cal, "2026-10-07", "2026-10-13") == 4  # 水木金・火（土日・祝日を除く）
    assert dates.working_days(cal, "2026-10-07", "2026-10-15", "TEAM_1") == 5
    assert dates.check_issue_dates(cal, "2026-10-07", "2026-10-09", 3) == []
    assert dates.check_issue_dates(cal, "2026-10-10", "2026-10-12", None) == [
        dates.START_ON_HOLIDAY, dates.DUE_ON_HOLIDAY]
    assert dates.check_issue_dates(cal, "2026-10-09", "2026-10-07") == [dates.DUE_BEFORE_START]
    assert dates.check_issue_dates(cal, "2026-10-07", "2026-10-09", 5) == [dates.DAYS_MISMATCH]
    assert dates.check_issue_dates(cal, "2026-10-13", "2026-10-14", None, "TEAM_1") == [dates.DUE_ON_HOLIDAY]
