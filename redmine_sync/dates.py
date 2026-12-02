"""アプリの日程と Redmine の日付の変換（docs/redmine_integration_design.md §6）。

- アプリの終了日は exclusive（最後の稼働日の翌日。暦日で1日後）。Redmine の期日（due_date）は
  最終日を含む。送るときは1日戻し、取り込むときは1日進める
- 日数は営業日。Redmine には休業日の定義が無いので、Redmine の日付から日数を決めない
  （日数は別のカスタムフィールドで持つ）。取り込んだ日付と日数が食い違えば警告にする
- 日付は 'YYYY-MM-DD' の文字列か datetime.date で受け、文字列で返す
"""

from __future__ import annotations

from datetime import date, timedelta

# 取り込みの確認画面に出す警告（画面の側で訳す）
START_ON_HOLIDAY = "start_on_holiday"  # 開始日が、そのチームの休業日
DUE_ON_HOLIDAY = "due_on_holiday"  # 期日が、そのチームの休業日
DUE_BEFORE_START = "due_before_start"  # 期日が開始日より前
DAYS_MISMATCH = "days_mismatch"  # 開始日〜期日の稼働日の数が、計画日数と違う


def _d(value) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def end_to_due(end_exclusive) -> str:
    """アプリの終了日（exclusive）→ Redmine の期日（inclusive）。"""
    return (_d(end_exclusive) - timedelta(days=1)).isoformat()


def due_to_end(due) -> str:
    """Redmine の期日（inclusive）→ アプリの終了日（exclusive）。"""
    return (_d(due) + timedelta(days=1)).isoformat()


def working_days(calendar, start, due, team_key=None) -> int:
    """開始日〜期日（両端を含む）の稼働日の数。calendar は gui.gantt_edit.WorkDayCalendar。"""
    return calendar.count(_d(start), _d(due) + timedelta(days=1), team_key)


def check_issue_dates(calendar, start, due, days=None, team_key=None) -> list[str]:
    """Redmine から取り込む日付の警告（無ければ空）。start・due・days はどれも None でもよい。"""
    warnings = []
    if start is not None and not calendar.is_working(_d(start), team_key):
        warnings.append(START_ON_HOLIDAY)
    if due is not None and not calendar.is_working(_d(due), team_key):
        warnings.append(DUE_ON_HOLIDAY)
    if start is not None and due is not None:
        if _d(due) < _d(start):
            warnings.append(DUE_BEFORE_START)
        elif days is not None and working_days(calendar, start, due, team_key) != int(days):
            warnings.append(DAYS_MISMATCH)
    return warnings
