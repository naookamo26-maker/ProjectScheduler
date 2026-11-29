"""ガントチャートの表示データ（webapp/gantt.py）のテスト。"""

import time

import pytest

from gui.db import ProjectDatabase
from test_webapp_jobs import build, ok, on_db
from webapp.api import Api
from webapp.events import EventQueue
from webapp.settings import AppSettings

pytestmark = pytest.mark.webapi


@pytest.fixture
def api(tmp_path):
    a = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    yield a
    a.shutdown()


@pytest.fixture
def gantt(api, tmp_path):
    path = tmp_path / "g.pschedule"
    db = ProjectDatabase.create_new(str(path))
    ids = build(db)
    db.save()
    db.close()
    ok(api.call("open_project", [str(path), True]))
    return type("Ctx", (), {"api": api, "ids": ids})()


def view(api, args=None):
    """計算が終わるまで待って、表示データを受け取る。args は gantt_view の引数。"""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = ok(api.call("gantt_view", args or []))
        if result["state"] != "pending":
            return result
        time.sleep(0.05)
    raise AssertionError("計算が終わりません")


def test_payload_has_columns_for_every_task(gantt):
    result = view(gantt.api)
    assert result["state"] == "fresh" and result["errors"] == ""
    p = result["payload"]
    assert result["summary"] == "7件のタスクを生成しました。" and len(p["tasks"]["s"]) == 7
    assert {len(v) for v in p["tasks"].values()} == {7}
    assert {j["name"] for j in p["jobs"]} == {"ジョブ1", "ジョブ2", "ジョブ3"}
    assert p["origin"] == "2026-01-05" and {t["name"] for t in p["teams"]} == {"チーム1", "チーム2"}
    assert [m["name"] for m in p["milestones"]] == ["プロジェクト開始", "M1", "M2"]
    assert p["milestones"][0]["day"] == 0 and p["milestones"][1]["day"] == 55
    # 日付は起点からの日数で、終了は含まない日（開始 < 終了）
    assert all(s >= 0 and e > s for s, e in zip(p["tasks"]["s"], p["tasks"]["e"]))
    job1 = next(j for j in p["jobs"] if j["name"] == "ジョブ1")
    assert job1["tags"] == "緊急, 顧客A" and job1["id"] == gantt.ids["j1"] and job1["priority"] == 1
    assert p["edges"] == []  # ワークフローの中の依存は描かない


def test_start_pins_status_and_overruns_are_marked(gantt):
    ids = gantt.ids
    ok(gantt.api.call("set_task_override", [ids["j1"], ids["a1"], {"start_pin_date": "2026-02-02"}]))
    ok(gantt.api.call("set_task_override", [ids["j1"], ids["a2"], {"status": "in_progress"}]))
    ok(gantt.api.call("set_task_override", [ids["j2"], ids["a3"], {"milestone_id": ids["m1"], "override_days": 90}]))
    p = view(gantt.api)["payload"]
    rows = list(zip(p["tasks"]["j"], p["tasks"]["k"], p["tasks"]["p"], p["tasks"]["st"], p["tasks"]["o"]))
    jobs = [j["name"] for j in p["jobs"]]
    pinned = [r for r in rows if r[2] == 1]
    assert [(jobs[r[0]], r[1]) for r in pinned] == [("ジョブ1", f"T_{ids['a1']:03d}")]
    assert [r[3] for r in rows if jobs[r[0]] == "ジョブ1" and r[1] == f"T_{ids['a2']:03d}"] == [1]
    assert any(r[4] > 0 for r in rows)  # 90日にしたタスクは M1 に間に合わない
    result = view(gantt.api)
    assert "締切に間に合いません" in result["errors"] and "最大" in result["errors"]


def test_cross_job_dependencies_are_edges_and_violations_are_flagged(gantt):
    ids = gantt.ids
    on_db(gantt.api, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    ok(gantt.api.call("add_dependency_links", [ids["j1"], [ids["j3"]]]))
    p = view(gantt.api)["payload"]
    assert len(p["edges"]) == 3 and p["edges"][2] == 0
    a, b = p["edges"][0], p["edges"][1]
    assert p["tasks"]["s"][b] >= p["tasks"]["e"][a]  # 依存が守られている
    # 後のタスクを依存より前に固定すると、守られていない依存になる
    ok(gantt.api.call("set_task_override", [ids["j1"], ids["a1"], {"start_pin_date": "2026-01-05"}]))
    ok(gantt.api.call("set_task_override", [ids["j3"], ids["b1"], {"start_pin_date": "2026-03-02"}]))
    assert view(gantt.api)["payload"]["edges"][2] == 1


def test_orders_follow_gantt_row_order(gantt):
    ids = gantt.ids
    ok(gantt.api.call("set_task_override", [ids["j2"], ids["a1"], {"start_pin_date": "2026-01-05"}]))
    ok(gantt.api.call("set_task_override", [ids["j1"], ids["a1"], {"start_pin_date": "2026-02-02"}]))
    keys = {j["id"]: j["key"] for j in view(gantt.api)["payload"]["jobs"]}
    by_start = view(gantt.api, [None, "all", "start", False])["order"]
    assert by_start.index(keys[ids["j2"]]) < by_start.index(keys[ids["j1"]])
    by_start_desc = view(gantt.api, [None, "all", "start", True])["order"]
    assert by_start_desc.index(keys[ids["j1"]]) < by_start_desc.index(keys[ids["j2"]])
    by_priority = view(gantt.api, [None, "all", "priority", False])["order"]
    assert by_priority[0] == keys[ids["j1"]]  # 優先度 1
    by_wf = view(gantt.api, [None, "workflow", "start", False])["order"]
    assert by_wf[-1] == keys[ids["j3"]]  # WF-B はあと
    assert "error" in gantt.api.call("gantt_view", [None, "nope", "start", False])


def test_the_data_is_not_sent_again_for_an_unchanged_result(gantt):
    first = view(gantt.api)
    again = ok(gantt.api.call("gantt_view", [first["revision"]]))
    assert again["unchanged"] is True and "payload" not in again and again["order"]
    ok(gantt.api.call("update_job", [gantt.ids["j1"], {"name": "改名"}]))  # 内容が変わると古い結果になる
    changed = view(gantt.api, [first["revision"]])
    assert "unchanged" not in changed and "payload" in changed and changed["revision"] != first["revision"]


def test_validation_errors_are_reported_as_a_state(api):
    ok(api.call("new_project"))
    result = ok(api.call("gantt_view"))
    assert result["state"] == "error" and "スケジューリングできません" in result["message"]
    assert api.call("gantt_view")["result"]["state"] == "error"


def test_a_project_without_active_tasks_says_so(gantt):
    ids = gantt.ids
    for job in (ids["j1"], ids["j2"]):
        for task in (ids["a1"], ids["a2"], ids["a3"]):
            ok(gantt.api.call("set_task_override", [job, task, {"is_active": False}]))
    ok(gantt.api.call("set_task_override", [ids["j3"], ids["b1"], {"is_active": False}]))
    result = view(gantt.api)
    assert result["summary"] == "有効なタスクがありません。" and result["payload"]["tasks"]["s"] == []


def test_gantt_view_needs_an_open_project(api):
    assert api.call("gantt_view")["code"] == "no_project"
