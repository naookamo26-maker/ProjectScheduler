"""Redmine への送信（段階3。webapp/redmine.py の redmine_push_plan / redmine_push）を、偽 Redmine で確かめる。"""

import contextlib
import io
from unittest.mock import patch

import pytest

pytest.importorskip("requests")
pytest.importorskip("keyring")
pytest.importorskip("pandas")

from fake_redmine import API_KEY, FakeRedmine  # noqa: E402
from redmine_helpers import push, run_task  # noqa: E402

from gui.db import ProjectDatabase  # noqa: E402
from webapp.api import Api  # noqa: E402
from webapp.events import EventQueue  # noqa: E402
from webapp.settings import AppSettings  # noqa: E402

pytestmark = pytest.mark.webapi

PLAN_DAYS, PS_KEY, ORIGIN = 101, 102, 103


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch):
    import keyring

    store = {}
    monkeypatch.setattr(keyring, "get_password", lambda s, u: store.get((s, u)))
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: store.__setitem__((s, u), p))
    return store


@pytest.fixture
def fake():
    f = FakeRedmine()
    f.admin = True
    f.add_project(1, "開発")
    f.categories[1] = [{"id": 11, "name": "設計"}, {"id": 12, "name": "実装"}]
    f.custom_fields = [{"id": PLAN_DAYS, "name": "計画日数"}, {"id": PS_KEY, "name": "PSキー"},
                       {"id": ORIGIN, "name": "同期元ID"}]
    f.add_version(21, 1, "M1", due_date="2026-12-01")
    f.start()
    yield f
    f.stop()


def _confirm(db):
    from gui.gantt_generator import build_frames, build_plan, compute_schedule_from_frames, compute_schedule_with_plan
    from gui.plan_actions import confirm_all
    from gui.plan_confirmation import PlanState

    state = PlanState(db)
    plan = build_plan(db, state)
    with contextlib.redirect_stdout(io.StringIO()):
        if plan is None:
            df = compute_schedule_from_frames(build_frames(db), verbose=False, distribution_ratio=0.7)
        else:
            df, _ = compute_schedule_with_plan(build_frames(db), plan, verbose=False, distribution_ratio=0.7)
    with patch("gui.plan_actions._now", return_value="2026-10-01T09:00:00"):
        confirm_all(db, df)


def _project(tmp_path, confirm=True):
    path = tmp_path / "p.pschedule"
    db = ProjectDatabase.create_new(str(path))
    db.set_project("P", "2026-10-05")
    t1 = db.add_team("設計", 1)
    t2 = db.add_team("実装", 1)
    ms = db.add_milestone("M1", "2026-12-01")
    wf = db.add_workflow("WF")
    a = db.add_workflow_task(wf, "設計", t1, 3)
    b = db.add_workflow_task(wf, "実装", t2, 4)
    db.add_task_dependency(wf, a, b)
    j1 = db.add_job("ジョブ1", wf, ms, 1)
    if confirm:
        _confirm(db)
    db.save()
    db.close()
    return path, {"a": a, "b": b, "j1": j1}


def ok(response):
    assert "error" not in response, response
    return response["result"]


def _open(tmp_path, fake, confirm=True):
    path, ids = _project(tmp_path, confirm)
    api = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    ok(api.call("open_project", [str(path), True]))
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    ok(api.call("redmine_save", [r["url"], API_KEY, "p1", r["project"]["id"], r["mapping"]]))
    return api, ids


@pytest.fixture
def opened(tmp_path, fake):
    api, ids = _open(tmp_path, fake)
    yield api, ids
    api.shutdown()


def _send_all(api):
    plan = ok(run_task(api, "redmine_push_plan"))
    keys = [i["key"] for i in plan["items"] if i["sendable"]]
    return plan, ok(push(api, keys))


def test_sending_requires_a_confirmed_plan(tmp_path, fake):
    api, _ = _open(tmp_path, fake, confirm=False)
    try:
        assert run_task(api, "redmine_push_plan")["code"] == "not_confirmed"
    finally:
        api.shutdown()


def test_sending_requires_the_custom_fields(tmp_path, fake):
    fake.custom_fields = fake.custom_fields[:2]
    api, _ = _open(tmp_path, fake)
    try:
        r = run_task(api, "redmine_push_plan")
        assert r["code"] == "custom_fields" and "同期元ID" in r["error"]
    finally:
        api.shutdown()


def test_first_send_creates_the_job_and_its_tasks(opened, fake):
    api, ids = opened
    plan, result = _send_all(api)
    issues = [i for i in plan["items"] if i["kind"] != "version"]
    assert [(i["kind"], i["action"]) for i in issues] == [("job", "create"), ("task", "create"), ("task", "create")]
    assert all(r["ok"] for r in result["results"]) and result["saved"]
    # 同時に送るので、結果の並びは送った順とは限らない。PS キーで引く
    by_key = {r["key"]: fake.issues[r["issue_id"]] for r in result["results"] if not r["key"].startswith("MS_")}
    job = next(v for k, v in by_key.items() if ":" not in k)
    design = next(v for k, v in by_key.items() if k.endswith(f":T_{ids['a']}"))
    impl = next(v for k, v in by_key.items() if k.endswith(f":T_{ids['b']}"))
    assert design["parent"]["id"] == job["id"] and impl["parent"]["id"] == job["id"]
    assert design["subject"] == "ジョブ1 / 設計" and design["category"]["id"] == 11
    cfs = {cf["id"]: cf["value"] for cf in design["custom_fields"]}
    assert cfs[PLAN_DAYS] == "3" and cfs[PS_KEY].endswith(f":T_{ids['a']}") and cfs[ORIGIN]
    # 設計（水〜金の3日なら期日は金曜）の後に実装、ジョブの期間はタスク全体
    assert design["due_date"] < impl["start_date"]
    assert (job["start_date"], job["due_date"]) == (design["start_date"], impl["due_date"])
    assert job["fixed_version"]["id"] == 21
    # 二度目は送るものが無い
    plan = ok(run_task(api, "redmine_push_plan"))
    assert {i["action"] for i in plan["items"]} == {"unchanged"}


def test_changes_in_redmine_are_not_overwritten(opened, fake):
    api, ids = opened
    _plan, result = _send_all(api)
    design_id = next(r["issue_id"] for r in result["results"] if r["key"].endswith(f":T_{ids['a']}"))
    fake.issues[design_id]["due_date"] = "2026-10-20"  # 担当者が期日を延ばした
    plan = ok(run_task(api, "redmine_push_plan"))
    item = next(i for i in plan["items"] if i["issue_id"] == design_id)
    assert item["action"] == "unchanged" and not item["sendable"]
    assert item["changes"] == [{"field": "due_date", "action": "propose", "app": item["changes"][0]["app"],
                                "redmine": "2026-10-20"}]
    assert plan["remote_changed"] == 1


def test_an_issue_updated_after_review_is_not_sent(opened, fake):
    api, ids = opened
    _send_all(api)
    # アプリで日数を変えて確定し直す → 送信の計画には更新が出る
    api._db_thread.submit(lambda: api.session.db.update_job_task_override_fields(ids["j1"], ids["b"], override_days=6)).result()
    api._db_thread.submit(lambda: _confirm(api.session.db)).result()
    plan = ok(run_task(api, "redmine_push_plan"))
    update = next(i for i in plan["items"] if i["action"] == "update" and i["kind"] == "task")
    assert update["push"]["plan_days"] == 6
    fake.set_status(update["issue_id"], 2)  # 確認した後に、担当者がチケットを更新した
    fake.issues[update["issue_id"]]["updated_on"] = "2099-01-01T00:00:00Z"  # 更新日時は秒単位なので、はっきり進める
    result = ok(push(api, [update["key"]]))
    assert result["results"][0]["ok"] is False and "もう一度確認" in result["results"][0]["error"]


def test_lost_links_are_restored_from_the_ps_key_not_duplicated(opened, fake):
    api, _ = opened
    _send_all(api)
    count = len(fake.issues)
    api._db_thread.submit(lambda: api.session.db._conn.execute("DELETE FROM redmine_links")).result()
    plan = ok(run_task(api, "redmine_push_plan"))
    assert {i["action"] for i in plan["items"] if i["kind"] != "version"} == {"relink"}
    _plan, result = _send_all(api)
    assert all(r["ok"] for r in result["results"]) and len(fake.issues) == count
    assert {i["action"] for i in ok(run_task(api, "redmine_push_plan"))["items"]} == {"unchanged"}


def test_undo_does_not_forget_the_links(opened, fake):
    api, _ = opened
    r = ok(api.call("redmine_test", [fake.base_url, "", "p1"]))
    ok(api.call("redmine_save", [r["url"], "", "p1", 1, r["mapping"]]))  # Undo できる変更（同じ内容で保存し直す）
    _send_all(api)
    ok(api.call("undo"))
    links = api._db_thread.submit(lambda: api.session.db.list_redmine_links()).result()
    assert len(links) == 4  # ジョブ・タスク2・バージョン


def test_issues_from_another_file_are_not_touched(opened, fake):
    api, _ = opened
    _plan, result = _send_all(api)
    job_id = next(r for r in result["results"] if not r["key"].startswith("MS_") and ":" not in r["key"])["issue_id"]
    for cf in fake.issues[job_id]["custom_fields"]:
        if cf["id"] == ORIGIN:
            cf["value"] = "another-file"
    plan = ok(run_task(api, "redmine_push_plan"))
    assert next(i for i in plan["items"] if i["issue_id"] == job_id)["action"] == "foreign"


def test_discarding_a_draft_does_not_forget_the_links(opened, fake):
    api, ids = opened
    _send_all(api)
    db_call = lambda fn: api._db_thread.submit(lambda: fn(api.session.db)).result()  # noqa: E731
    db_call(lambda db: db.update_job_task_override_fields(ids["j1"], ids["b"], override_days=9))  # 変更案になる
    db_call(lambda db: db.discard_draft())
    assert len(db_call(lambda db: db.list_redmine_links())) == 4  # ジョブ・タスク2・バージョン
    assert {i["action"] for i in ok(run_task(api, "redmine_push_plan"))["items"]} == {"unchanged"}


def test_a_milestone_deadline_is_sent_as_the_version_due_date(opened, fake):
    api, _ = opened
    plan, _result = _send_all(api)
    assert [i["action"] for i in plan["items"] if i["kind"] == "version"] == ["update"]  # 21 の期日を合わせる
    assert fake.versions[21]["due_date"] == "2026-11-30"
    assert {i["action"] for i in ok(run_task(api, "redmine_push_plan"))["items"]} == {"unchanged"}
    # 締切を動かすと、期日の更新が送信に載る
    db_call = lambda fn: api._db_thread.submit(lambda: fn(api.session.db)).result()  # noqa: E731
    ms = db_call(lambda db: db.list_milestones())[0]
    db_call(lambda db: db.update_milestone(ms["id"], ms["name"], "2026-12-15", ms.get("note", "")))
    item = next(i for i in ok(run_task(api, "redmine_push_plan"))["items"] if i["kind"] == "version")
    assert item["action"] == "update" and item["push"] == {"due_date": "2026-12-14"}


def test_the_app_stays_responsive_while_sending_and_sending_can_be_cancelled(opened, fake):
    """送信は裏で動く: 送信中もほかの操作がすぐ返る。中止すると止まり、送り終えた分は結び付きが残る。"""
    import time

    api, _ = opened
    ok(api.call("set_options", [{"redmine_concurrency": 1}]))  # 1件ずつ（中止の区切りを確かめるため）
    plan = ok(run_task(api, "redmine_push_plan"))
    keys = [i["key"] for i in plan["items"] if i["sendable"]]
    fake.delay = 0.3  # Redmine が遅い
    assert ok(api.call("redmine_push", [keys]))["total"] == len(keys)
    t0 = time.monotonic()
    ok(api.call("jobs_snapshot"))  # DB の流れは空いている
    assert time.monotonic() - t0 < 0.25
    assert api.call("redmine_push", [keys])["code"] == "busy"  # 送信中は二重に始めない
    time.sleep(0.8)
    ok(api.call("redmine_push_cancel"))
    while ok(api.call("redmine_push_status", [0]))["running"]:
        time.sleep(0.05)
    st = ok(api.call("redmine_push_status", [0]))
    assert st["cancelled"] and 0 < st["done"] < len(keys)
    links = api._db_thread.submit(lambda: api.session.db.list_redmine_links()).result()
    assert len(links) == st["ok"]



def test_creating_uses_one_request_per_issue_and_sends_in_parallel(tmp_path, fake):
    """作るときは1件につき通信1回（作った後に読み直さない）。何件かを同時に送るので、1件ずつより速い。"""
    import time

    def run(concurrency, sub):
        d = tmp_path / sub
        d.mkdir()
        api, _ = _open(d, fake)
        try:
            ok(api.call("set_options", [{"redmine_concurrency": concurrency}]))
            plan = ok(run_task(api, "redmine_push_plan"))
            keys = [i["key"] for i in plan["items"] if i["action"] == "create"]
            before = len(fake.requests)
            fake.delay = 0.2
            t0 = time.monotonic()
            result = ok(push(api, keys))
            elapsed = time.monotonic() - t0
            fake.delay = 0
            assert result["ok"] == len(keys) == 3
            sent = fake.requests[before:]
            assert sum(1 for m, _ in sent if m == "POST") == 3
            assert not any(m == "GET" and path.startswith("/issues/") for m, path in sent)  # 読み直していない
            return elapsed
        finally:
            api.shutdown()

    sequential = run(1, "a")
    fake.issues.clear()
    parallel = run(4, "b")
    assert parallel < sequential - 0.15  # タスク2件を同時に送った分だけ速い
