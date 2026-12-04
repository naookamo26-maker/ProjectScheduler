"""Redmine からの取り込み（段階2。webapp/redmine.py の redmine_pull_plan / redmine_pull_apply）を、偽 Redmine で確かめる。"""

import pytest

pytest.importorskip("requests")
pytest.importorskip("keyring")
pytest.importorskip("pandas")

from redmine_helpers import run_task  # noqa: E402
from test_webapp_redmine_push import _open, _send_all, fake, memory_keyring, ok  # noqa: E402,F401

pytestmark = pytest.mark.webapi


@pytest.fixture
def sent(tmp_path, fake):  # noqa: F811
    """確定した計画を送り、タスクのチケットができた状態。"""
    api, ids = _open(tmp_path, fake)
    _, result = _send_all(api)
    issue_of = {r["key"].rsplit(":T_", 1)[-1]: r["issue_id"] for r in result["results"] if ":T_" in r["key"]}
    yield api, ids, {"a": issue_of[str(ids["a"])], "b": issue_of[str(ids["b"])]}
    api.shutdown()


def _status(api, job_id, task_id):
    db = api.session.db
    rows = api._db_thread.submit(db.list_job_tasks_with_overrides, job_id).result()
    return next(r["status"] for r in rows if r["workflow_task_id"] == task_id) or None


def _fact(api, job_id, task_id):
    db = api.session.db
    return next(((f["start_date"], f["end_date"]) for f in api._db_thread.submit(db.list_task_facts).result()
                 if (f["job_id"], f["workflow_task_id"]) == (job_id, task_id)), None)


def _set_status(fake, iid, status, at):
    """担当者がステータスを変えた（変更履歴の時刻を at にする）。"""
    fake.set_status(iid, status)
    fake.journals[iid][-1]["created_on"] = at
    fake.issues[iid]["updated_on"] = at  # 更新日時は秒単位なので、変更履歴と同じ時刻にして確実に変える
    if fake.issues[iid]["closed_on"]:
        fake.issues[iid]["closed_on"] = at


def test_nothing_to_pull_right_after_sending(sent):
    api, _, _ = sent
    plan = ok(run_task(api, "redmine_pull_plan"))
    assert plan["total"] == 2
    assert plan["counts"] == {"unchanged": 2}


def test_pull_status_and_actual_dates_as_one_undo(sent, fake):
    api, ids, issues = sent
    _set_status(fake, issues["a"], 2, "2026-10-06T03:00:00Z")
    _set_status(fake, issues["a"], 5, "2026-10-08T03:00:00Z")
    plan = ok(run_task(api, "redmine_pull_plan"))
    item = next(i for i in plan["items"] if i["issue_id"] == issues["a"])
    assert item["action"] == "pull" and item["selected"]
    assert item["remote_state"] == "done"
    assert item["remote_fact"] == {"start": "2026-10-06", "end": "2026-10-09"}

    r = ok(api.call("redmine_pull_apply", [[item["key"]]]))
    assert r == {"applied": 1, "skipped": []}
    assert _status(api, ids["j1"], ids["a"]) == "done"
    assert _fact(api, ids["j1"], ids["a"]) == ("2026-10-06", "2026-10-09")
    # もう一度確認すると、取り込んだものは変更なし
    assert ok(run_task(api, "redmine_pull_plan"))["counts"] == {"unchanged": 2}

    # Undo で取り込みの前に戻る（1回で）。基準値は残るので、次はアプリで変えたもの（送信は後の段階）として出る
    ok(api.call("undo"))
    assert _status(api, ids["j1"], ids["a"]) is None
    assert _fact(api, ids["j1"], ids["a"]) is None
    plan = ok(run_task(api, "redmine_pull_plan"))
    item = next(i for i in plan["items"] if i["issue_id"] == issues["a"])
    assert item["action"] == "local" and not item["selectable"]


def test_conflict_is_not_pulled_by_default_and_local_change_after_plan_is_skipped(sent, fake):
    api, ids, issues = sent
    ok(api.call("set_task_override", [ids["j1"], ids["a"], {"status": "done"}]))
    _set_status(fake, issues["a"], 2, "2026-10-06T03:00:00Z")
    _set_status(fake, issues["b"], 2, "2026-10-07T03:00:00Z")
    plan = ok(run_task(api, "redmine_pull_plan"))
    by_issue = {i["issue_id"]: i for i in plan["items"]}
    assert by_issue[issues["a"]]["action"] == "conflict" and not by_issue[issues["a"]]["selected"]
    assert by_issue[issues["b"]]["action"] == "pull"
    # 確認の後に、アプリで b を変えた → b は取り込まない
    ok(api.call("set_task_override", [ids["j1"], ids["b"], {"status": "in_progress"}]))
    r = ok(api.call("redmine_pull_apply", [[by_issue[issues["b"]]["key"]]]))
    assert r["applied"] == 0 and len(r["skipped"]) == 1
    # 同じ計画では二度取り込めない
    assert api.call("redmine_pull_apply", [[]])["code"] == "no_plan"


def test_splits_are_aggregated_and_done_candidate_can_be_taken(sent, fake):
    api, ids, issues = sent
    fake.add_issue(901, 1, "設計 その1", parent=issues["a"], status_id=2, updated_on="2026-10-05T03:00:00Z")
    fake.add_issue(902, 1, "設計 その2", parent=issues["a"], updated_on="2026-10-05T03:00:00Z")
    plan = ok(run_task(api, "redmine_pull_plan"))
    item = next(i for i in plan["items"] if i["issue_id"] == issues["a"])
    assert item["splits"] == 2 and item["remote_state"] == "in_progress"
    assert item["remote_fact"]["start"] == "2026-10-05"  # 進行中で作られた分割の作成日
    ok(api.call("redmine_pull_apply", [[item["key"]]]))
    assert _status(api, ids["j1"], ids["a"]) == "in_progress"
    assert _fact(api, ids["j1"], ids["a"])[0] == "2026-10-05"

    # 分割が全部閉じたが、タスクのチケットは開いたまま → 完了の候補
    _set_status(fake, 901, 5, "2026-10-09T03:00:00Z")
    _set_status(fake, 902, 5, "2026-10-12T03:00:00Z")
    plan = ok(run_task(api, "redmine_pull_plan"))
    item = next(i for i in plan["items"] if i["issue_id"] == issues["a"])
    assert item["done_candidate"] and item["candidate_end"] == "2026-10-13"
    assert plan["done_candidates"] == 1
    ok(api.call("redmine_pull_apply", [[], [item["key"]]]))
    assert _status(api, ids["j1"], ids["a"]) == "done"
    assert _fact(api, ids["j1"], ids["a"]) == ("2026-10-05", "2026-10-13")


def test_pull_requires_configuration(tmp_path):
    from webapp.api import Api
    from webapp.events import EventQueue
    from webapp.settings import AppSettings
    from test_webapp_redmine_push import _project

    path, _ = _project(tmp_path, confirm=False)
    api = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    try:
        ok(api.call("open_project", [str(path), True]))
        assert run_task(api, "redmine_pull_plan")["code"] == "not_configured"
    finally:
        api.shutdown()
