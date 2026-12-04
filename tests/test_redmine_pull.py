"""取り込みの計画（redmine_sync/pull.py。段階2: 状態と実績）。"""

import pytest

from redmine_sync import pull
from redmine_sync.merge import Action

pytestmark = pytest.mark.core

STATUS_MAP = {"1": "not_started", "2": "in_progress", "5": "done"}


def issue(iid, status=1, parent=None, created="2026-10-01T03:00:00Z", closed=None, updated=None):
    i = {"id": iid, "status": {"id": status, "name": {1: "新規", 2: "進行中", 5: "終了", 9: "保留"}[status]},
         "created_on": created, "updated_on": updated or created, "closed_on": closed}
    if parent:
        i["parent"] = {"id": parent}
    return i


def to_status(status, at, old=None):
    return {"created_on": at, "details": [{"property": "attr", "name": "status_id", "new_value": str(status),
                                           "old_value": None if old is None else str(old)}]}


def task(status=None, fact=None, issue_id=10, link_id=1):
    return {"key": "J:T_1", "job_id": 1, "task_id": 1, "link_id": link_id, "issue_id": issue_id,
            "subject": "ジョブ / 設計", "status": status, "fact": fact}


def plan_one(t, issues, base=None, journals=None):
    issues = {i["id"]: i for i in issues}
    return pull.plan([t], issues, base or {}, STATUS_MAP, journals or {})[0]


def test_aggregate_rules():
    assert pull.aggregate(["done", "done"]) == "done"
    assert pull.aggregate(["not_started", "not_started"]) == "not_started"
    assert pull.aggregate(["not_started", "done"]) == "in_progress"
    assert pull.aggregate(["in_progress"]) == "in_progress"


def test_descendants_go_any_depth():
    issues = {i["id"]: i for i in [issue(10), issue(11, parent=10), issue(12, parent=11), issue(20)]}
    assert pull.descendants(10, pull._children(issues)) == [11, 12]


def test_started_in_redmine_is_pulled_with_actual_start_from_history():
    journals = {10: [to_status(2, "2026-10-06T02:00:00Z"), to_status(5, "2026-10-09T02:00:00Z")]}
    item = plan_one(task(), [issue(10, status=2)], journals=journals)
    assert item.action == pull.PULL
    assert item.status_action == Action.PULL
    assert item.remote_state == "in_progress"
    assert item.remote_fact == {"start": "2026-10-06", "end": None}
    assert item.selectable and item.default_selected


def test_done_uses_latest_closed_on_as_exclusive_end():
    group = [issue(10, status=5, closed="2026-10-08T05:00:00Z"),
             issue(11, status=5, parent=10, closed="2026-10-12T05:00:00Z")]
    journals = {10: [to_status(2, "2026-10-05T01:00:00Z")], 11: [to_status(2, "2026-10-03T01:00:00Z")]}
    item = plan_one(task(), group, journals=journals)
    assert item.remote_state == "done"
    assert item.splits == 1
    assert item.remote_fact == {"start": "2026-10-03", "end": "2026-10-13"}


def test_created_in_a_started_status_falls_back_to_created_on():
    group = [issue(10), issue(11, status=2, parent=10, created="2026-10-04T03:00:00Z")]
    item = plan_one(task(), group, journals={10: [], 11: []})
    assert item.remote_state == "in_progress"
    assert item.remote_fact["start"] == "2026-10-04"


def test_created_started_then_closed_starts_at_creation():
    """着手の状態で作った分割を後で閉じた: 開始は作成日時（閉じた日ではない）。"""
    group = [issue(10), issue(11, status=5, parent=10, created="2026-10-04T03:00:00Z", closed="2026-10-09T03:00:00Z")]
    item = plan_one(task(), group, journals={10: [], 11: [to_status(5, "2026-10-09T03:00:00Z", old=2)]})
    assert item.remote_fact["start"] == "2026-10-04"
    # 新規で作って、後で着手した: 開始は着手した日
    group = [issue(10), issue(11, status=5, parent=10, created="2026-10-01T03:00:00Z", closed="2026-10-09T03:00:00Z")]
    item = plan_one(task(), group, journals={10: [], 11: [to_status(2, "2026-10-03T03:00:00Z", old=1),
                                                          to_status(5, "2026-10-09T03:00:00Z", old=2)]})
    assert item.remote_fact["start"] == "2026-10-03"


def test_missing_status_base_is_taken_as_not_started():
    # アプリで進行中にし、Redmine はまだ新規 → アプリでの変更（送信は後の段階。表示だけ）
    item = plan_one(task(status="in_progress", fact={"start": "2026-10-05", "end": "2026-10-08"}), [issue(10)])
    assert item.action == pull.LOCAL
    assert not item.selectable
    # 両方で違う値に変わった → 衝突（既定は選ばない）
    item = plan_one(task(status="done", fact={"start": "2026-10-05", "end": "2026-10-08"}), [issue(10, status=2)],
                    journals={10: []})
    assert item.action == pull.CONFLICT
    assert item.selectable and not item.default_selected


def test_same_state_updates_the_base_only():
    item = plan_one(task(status="in_progress", fact={"start": "2026-10-01", "end": "2026-10-08"}),
                    [issue(10, status=2)], journals={10: [to_status(2, "2026-10-01T03:00:00Z")]})
    assert item.status_action == Action.UPDATE_BASE
    assert item.fact_action == Action.UPDATE_BASE
    assert item.action == pull.UNCHANGED
    assert item.base_updates(False) == {"status": "in_progress", "fact_start": "2026-10-01",
                                        "fact_end": None, "seen": "2026-10-01T03:00:00Z"}


def test_hand_edited_fact_is_kept_and_remote_change_is_pulled():
    base = {1: {"status": "in_progress", "fact_start": "2026-10-01", "seen": "old"}}
    # アプリで手直し（基準値と違う）し、Redmine の実績は変わっていない → 何もしない
    item = plan_one(task(status="in_progress", fact={"start": "2026-09-28", "end": "2026-10-08"}),
                    [issue(10, status=2)], base, journals={10: [to_status(2, "2026-10-01T03:00:00Z")]})
    assert item.fact_action == Action.NOTHING
    assert item.action == pull.UNCHANGED
    # Redmine の実績だけが変わった（担当者が前のチケットで着手していた）→ 取り込む
    item = plan_one(task(status="in_progress", fact={"start": "2026-10-01", "end": "2026-10-08"}),
                    [issue(10, status=2)], base, journals={10: [to_status(2, "2026-09-29T03:00:00Z")]})
    assert item.fact_action == Action.PULL
    assert item.action == pull.PULL
    # 両方で変わった → 手直しを残すのを既定にして選べる
    item = plan_one(task(status="in_progress", fact={"start": "2026-09-28", "end": "2026-10-08"}),
                    [issue(10, status=2)], base, journals={10: [to_status(2, "2026-09-29T03:00:00Z")]})
    assert item.action == pull.KEEP
    assert item.selectable and not item.default_selected


def test_history_is_read_only_when_the_tickets_changed_since_last_time():
    issues = {i["id"]: i for i in [issue(10, status=2, updated="2026-10-02T00:00:00Z"),
                                   issue(11, status=1, parent=10, updated="2026-10-03T00:00:00Z")]}
    t = task(status="in_progress")
    assert pull.needs_history(t, issues, {}, STATUS_MAP) == [10, 11]
    base = {1: {"seen": "2026-10-03T00:00:00Z", "fact_start": "2026-10-01", "status": "in_progress"}}
    assert pull.needs_history(t, issues, base, STATUS_MAP) == []
    # 履歴を読まなかったときは、基準値が Redmine の実績
    item = pull.plan([t], issues, base, STATUS_MAP, {})[0]
    assert item.remote_fact == {"start": "2026-10-01", "end": None}
    # 未着手のタスクは履歴を読まない
    assert pull.needs_history(t, {10: issue(10)}, {}, STATUS_MAP) == []


def test_done_candidate_when_all_splits_closed_but_task_ticket_open():
    group = [issue(10, status=2), issue(11, status=5, parent=10, closed="2026-10-07T03:00:00Z"),
             issue(12, status=5, parent=10, closed="2026-10-09T03:00:00Z")]
    item = plan_one(task(status="in_progress", fact={"start": "2026-10-01", "end": "2026-10-08"}), group,
                    base={1: {"status": "in_progress"}}, journals={10: [to_status(2, "2026-10-01T03:00:00Z")]})
    assert item.remote_state == "in_progress"
    assert item.done_candidate
    assert item.candidate_end == "2026-10-10"
    assert item.selectable and not item.default_selected


def test_unmapped_status_and_missing_issue():
    item = plan_one(task(), [issue(10, status=9)])
    assert item.action == pull.UNMAPPED
    assert item.unmapped == ["保留"]
    item = plan_one(task(), [issue(99)])
    assert item.action == pull.MISSING
    assert not item.selectable


def test_conflict_and_local_change_do_not_move_the_status_base():
    item = plan_one(task(status="done", fact={"start": "2026-10-05", "end": "2026-10-08"}), [issue(10, status=2)],
                    journals={10: []})
    assert item.base_updates(False) == {}
    assert item.base_updates(True)["status"] == "in_progress"
