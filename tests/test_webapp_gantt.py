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


# -- 編集（バーのドラッグ） -----------------------------------------------------------------------


def start_end(result, job, task):
    """表示データから、(開始, 終了＝含まない日) の日付（ISO）を取り出す。"""
    from datetime import date, timedelta
    p = result["payload"]
    base = date.fromisoformat(p["origin"])
    jobs = [j["name"] for j in p["jobs"]]
    for j, k, s, e, n in zip(p["tasks"]["j"], p["tasks"]["k"], p["tasks"]["s"], p["tasks"]["e"], p["tasks"]["n"]):
        if jobs[j] == job and p["names"][n] == task:
            return (base + timedelta(days=s)).isoformat(), (base + timedelta(days=e)).isoformat()
    raise AssertionError((job, task))


def keys_of(result, job, *tasks):
    p = result["payload"]
    jobs = [j for j in p["jobs"] if j["name"] == job]
    out = []
    for j, k, n in zip(p["tasks"]["j"], p["tasks"]["k"], p["tasks"]["n"]):
        if p["jobs"][j]["name"] == job and p["names"][n] in tasks:
            out.append([p["jobs"][j]["key"], k])
    assert jobs and out
    return out


def refreshed(api):
    """編集の後、日程が計算し直されるのを待つ。"""
    return view(api)


def test_move_shifts_by_working_days_pins_the_start_and_is_one_undo(gantt):
    api = gantt.api
    before = view(api)
    keys = keys_of(before, "ジョブ1", "設計")
    start, _end = start_end(before, "ジョブ1", "設計")
    # 3営業日あとへ（土日を飛ばして数える）
    result = ok(api.call("gantt_move", [keys, 3]))
    assert result == {"moved": 1, "skipped": 0, "adjusted": 0}
    after = refreshed(api)
    new_start, _ = start_end(after, "ジョブ1", "設計")
    from datetime import date, timedelta
    d, n = date.fromisoformat(start), 0
    while n < 3:
        d += timedelta(days=1)
        n += d.weekday() < 5
    assert new_start == d.isoformat() and d.weekday() < 5
    pin = next(t for t in ok(api.call("job_tasks", [gantt.ids["j1"]]))["tasks"] if t["name"] == "設計")["start_pin_date"]
    assert pin == new_start
    assert ok(api.call("app_state"))["project"]["undo_label"] == "ガントでタスクを移動"
    ok(api.call("undo"))
    assert next(t for t in ok(api.call("job_tasks", [gantt.ids["j1"]]))["tasks"] if t["name"] == "設計")["start_pin_date"] is None


def test_moving_several_tasks_is_one_undo_with_a_count_label_and_negative_shifts_work(gantt):
    api = gantt.api
    before = view(api)
    keys = keys_of(before, "ジョブ1", "実装") + keys_of(before, "ジョブ2", "実装")
    ok(api.call("gantt_move", [keys, -2]))
    assert ok(api.call("app_state"))["project"]["undo_label"] == "ガントで2件のタスクを移動"
    after = refreshed(api)
    for job in ("ジョブ1", "ジョブ2"):
        assert start_end(after, job, "実装")[0] < start_end(before, job, "実装")[0]
    ok(api.call("undo"))
    assert [t["start_pin_date"] for t in ok(api.call("job_tasks", [gantt.ids["j1"]]))["tasks"]] == [None, None, None]


def test_started_tasks_are_not_moved_or_resized(gantt):
    api, ids = gantt.api, gantt.ids
    ok(api.call("set_task_override", [ids["j1"], ids["a1"], {"status": "in_progress"}]))
    ok(api.call("set_task_override", [ids["j2"], ids["a1"], {"status": "done"}]))
    before = view(api)
    started = keys_of(before, "ジョブ1", "設計") + keys_of(before, "ジョブ2", "設計")
    refused = api.call("gantt_move", [started, 2])
    assert "動かせません" in refused["error"]
    assert "動かせません" in api.call("gantt_resize", [started[0][0], started[0][1], "2026-04-01"])["error"]
    # 未着手と一緒に選ぶと、未着手だけを動かし、動かさなかった件数を返す
    mixed = started + keys_of(before, "ジョブ3", "調整")
    assert ok(api.call("gantt_move", [mixed, 2])) == {"moved": 1, "skipped": 2, "adjusted": 0}


def exclusive_end(start, days):
    """start（ISO）から土日を除いて days 営業日かかるタスクの、終了日（その日を含まない。ISO）。"""
    from datetime import date, timedelta
    d, n = date.fromisoformat(start), 1
    while n < days:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return (d + timedelta(days=1)).isoformat()


def test_resize_writes_the_working_days_as_an_override_and_removes_it_at_the_default(gantt):
    api, ids = gantt.api, gantt.ids

    def override():
        return next(t for t in ok(api.call("job_tasks", [ids["j1"]]))["tasks"] if t["name"] == "設計")["override_days"]

    before = view(api)
    key = keys_of(before, "ジョブ1", "設計")[0]
    start, _end = start_end(before, "ジョブ1", "設計")  # 既定は3営業日
    assert ok(api.call("gantt_resize", [key[0], key[1], exclusive_end(start, 7)]))["days"] == 7
    assert override() == 7
    assert ok(api.call("app_state"))["project"]["undo_label"] == "ガントでタスクの期間を変更"
    start = start_end(view(api), "ジョブ1", "設計")[0]  # 日数が変わると、配置も変わりうる
    ok(api.call("gantt_resize", [key[0], key[1], exclusive_end(start, 3)]))  # 既定の3日へ戻す → 上書きを外す
    assert override() is None
    start = start_end(view(api), "ジョブ1", "設計")[0]
    assert ok(api.call("gantt_resize", [key[0], key[1], start]))["days"] == 1  # 0以下にはならない


def test_in_a_confirmed_file_a_move_is_a_draft_move_unless_the_task_is_pinned(gantt):
    from gui.gantt_generator import compute_schedule
    from gui.plan_actions import confirm_all
    from unittest.mock import patch
    api, ids = gantt.api, gantt.ids

    def confirm(db):
        df = compute_schedule(db, verbose=False)[0]
        with patch("gui.plan_actions._now", return_value="2026-01-01T09:00:00"):
            confirm_all(db, df)
    on_db(api, confirm)
    ok(api.call("set_task_override", [ids["j2"], ids["a2"], {"start_pin_date": "2026-05-04"}]))
    before = view(api)
    assert before["payload"]["confirmed"] is True
    free = keys_of(before, "ジョブ1", "設計")
    pinned = keys_of(before, "ジョブ2", "実装")
    ok(api.call("gantt_move", [free + pinned, 5]))
    moves = on_db(api, lambda d: d._conn.execute("SELECT job_id, workflow_task_id FROM draft_moves").fetchall())
    assert [tuple(m) for m in moves] == [(ids["j1"], ids["a1"])]  # 開始固定日の無いものだけが変更案の移動
    moved_pin = next(t for t in ok(api.call("job_tasks", [ids["j2"]]))["tasks"] if t["name"] == "実装")["start_pin_date"]
    assert moved_pin is not None and moved_pin != "2026-05-04"  # 固定日のあるものは固定日ごと動く


def test_the_placement_ratio_is_saved_as_a_project_setting_and_undoable(gantt):
    api = gantt.api
    assert view(api)["payload"]["ratio"] == 0.7
    ok(api.call("set_distribution_ratio", [0.2]))
    assert ok(api.call("app_state"))["project"]["undo_label"] == "配置を変更"
    assert view(api)["payload"]["ratio"] == 0.2
    assert "error" in api.call("set_distribution_ratio", [1.5])
    ok(api.call("undo"))
    assert view(api)["payload"]["ratio"] == 0.7


def test_edits_wait_for_a_fresh_schedule(api):
    ok(api.call("new_project"))
    assert "error" in api.call("gantt_move", [[["JOB_001", "T_001"]], 1])
