"""AI エージェント向けの HTTP API（webapp/agent.py・docs/api.md）のテスト。"""

import http.client
import json
import os
import threading

import pytest

from test_webapp_gantt import api, gantt  # noqa: F401 - fixture を使う
from test_webapp_jobs import ok, on_db
from webapp import agent
from webapp.main import make_server

pytestmark = pytest.mark.webapi


def get(api, path, **params):
    status, body = agent.handle(api, "GET", path, {k: str(v) for k, v in params.items()})
    json.dumps(body)  # JSON にできる形（numpy・pandas の値が混ざっていない）
    return status, body


def post(api, path, body):
    status, result = agent.handle(api, "POST", path, body)
    json.dumps(result)
    return status, result


def good(response):
    status, body = response
    assert status == 200, body
    return body


# -- 読み取り ---------------------------------------------------------------------------------------

def test_info_works_without_a_project_and_the_other_reads_say_why_they_cannot(api):
    info = good(get(api, "info"))
    assert info["app"] == "projectscheduler" and info["project"]["open"] is False
    assert "POST simulate" in info["routes"] and "team_lines" in info["change_types"]
    status, body = get(api, "summary")
    assert status == 400 and body["code"] == "no_project"


def test_info_lists_the_names_an_agent_can_use(gantt):
    info = good(get(gantt.api, "info"))
    assert info["counts"] == {"jobs": 3, "teams": 2, "milestones": 2, "workflows": 2}
    assert info["teams"] == ["チーム1", "チーム2"]
    assert [m["name"] for m in info["milestones"]] == ["M1", "M2"]
    assert info["tags_in_use"] == ["緊急", "顧客A"]


def test_summary_and_milestones_come_from_the_current_schedule(gantt):
    s = good(get(gantt.api, "summary"))
    assert s["kpi"]["jobs"] == 3 and s["kpi"]["tasks"] == 7
    assert [m["name"] for m in s["milestones"]] == ["M1", "M2"]
    assert good(get(gantt.api, "milestones"))["milestones"] == s["milestones"]


def test_jobs_are_listed_by_name_with_their_dates_and_can_be_filtered(gantt):
    rows = good(get(gantt.api, "jobs"))["jobs"]
    assert [r["name"] for r in rows] == ["ジョブ1", "ジョブ2", "ジョブ3"]
    j1 = rows[0]
    assert j1["workflow"] == "WF-A" and j1["milestone"] == "M2" and j1["tags"] == ["緊急", "顧客A"]
    assert j1["tasks"] == 3 and j1["start"] >= "2026-01-05" and j1["last_day"] > j1["start"]
    assert [r["name"] for r in good(get(gantt.api, "jobs", tag="緊急"))["jobs"]] == ["ジョブ1"]
    assert [r["name"] for r in good(get(gantt.api, "jobs", workflow="WF-B"))["jobs"]] == ["ジョブ3"]
    assert good(get(gantt.api, "jobs", limit=1))["total"] == 3
    assert get(gantt.api, "jobs", sort="nope")[0] == 400


def test_a_job_is_found_by_name_or_stable_key_and_shows_its_tasks(gantt):
    by_name = good(get(gantt.api, "job", job="ジョブ1"))
    assert [t["task"] for t in by_name["task_list"]] == ["設計", "実装", "検証"]
    assert by_name["task_list"][0]["team"] == "チーム1" and by_name["task_list"][0]["status"] == "not_started"
    assert good(get(gantt.api, "job", job=by_name["key"]))["name"] == "ジョブ1"


def test_an_unknown_name_is_404_with_candidates(gantt):
    status, body = get(gantt.api, "job", job="ジョブ")
    assert status == 404 and body["code"] == "not_found"
    assert body["data"]["candidates"] == ["ジョブ1", "ジョブ2", "ジョブ3"]
    assert get(gantt.api, "job")[0] == 400  # job を渡していない


def test_tasks_teams_and_load(gantt):
    tasks = good(get(gantt.api, "tasks", team="チーム2"))
    assert tasks["total"] == 3 and {t["task"] for t in tasks["tasks"]} == {"検証", "調整"}
    teams = good(get(gantt.api, "teams"))["teams"]
    assert [(t["name"], t["lines"], t["tasks"]) for t in teams] == [("チーム1", 2, 4), ("チーム2", 2, 3)]
    load = good(get(gantt.api, "load", team="チーム1"))["teams"]
    assert load[0]["team"] == "チーム1" and load[0]["weeks"]
    assert all(w["capacity"] == 2 and w["load"] <= 2 for w in load[0]["weeks"])


def test_ui_reports_what_the_screen_has_selected(gantt):
    a = gantt.api
    assert good(get(a, "ui")) == {"connected": False, "project_open": True}
    job_key = "JOB_%03d" % gantt.ids["j1"]
    task_key = "T_%03d" % gantt.ids["a2"]
    ui_state = {"tab": 3, "jobs": {"selected": gantt.ids["j2"]}, "gantt": {"selected": [[job_key, task_key]]}}
    ok(a.call("app_state", [], ui_state))
    ui = good(get(a, "ui"))
    assert ui["tab"] == "gantt" and ui["selected_job"] == "ジョブ2"
    assert ui["selected_tasks"] == [{"job": "ジョブ1", "task": "実装"}]


# -- 試算 ------------------------------------------------------------------------------------------

def test_simulate_compares_with_the_current_plan_and_leaves_the_project_alone(gantt):
    a = gantt.api
    before = on_db(a, lambda db: (db.revision, db.is_dirty(), db.list_teams()))
    r = good(post(a, "simulate", {"changes": [{"type": "task_days", "job": "ジョブ1", "task": "実装", "days": 15}]}))
    assert r["applied"] == 1
    assert r["jobs_moved"]["later"] >= 1 and r["jobs_moved"]["earlier"] == 0
    moved = r["jobs_moved"]["top"][0]
    assert moved["job"] == "ジョブ1" and moved["shift_days"] > 0 and moved["slack_days_after"] < moved["slack_days_before"]
    assert [m["name"] for m in r["milestones"]] == ["M1", "M2"]
    assert set(r["kpi"]["plan_last_day"]) == {"before", "after"}
    after = on_db(a, lambda db: (db.revision, db.is_dirty(), db.list_teams()))
    assert after == before
    assert ok(a.call("app_state"))["project"]["can_undo"] is False


def test_simulate_accepts_every_change_type(gantt):
    changes = [
        {"type": "team_lines", "team": "チーム2", "lines": 3, "from": "2026-02-02"},
        {"type": "job_priority", "job": "ジョブ2", "priority": 1},
        {"type": "task_days", "job": "ジョブ1", "task": "実装", "days": 8},
        {"type": "task_team", "job": "ジョブ1", "task": "検証", "team": "チーム1"},
        {"type": "task_active", "job": "ジョブ2", "task": "検証", "active": False},
        {"type": "start_pin", "job": "ジョブ3", "task": "調整", "date": "2026-02-09"},
        {"type": "holiday", "date": "2026-01-12"},
        {"type": "milestone_due", "milestone": "M1", "date": "2026-03-15"},
        {"type": "distribution_ratio", "value": 0.5},
        {"type": "task_milestone", "job": "ジョブ1", "task": "検証", "milestone": "M1"},
    ]
    # 計画を作る変更は、下の「計画を作る」のテストで確かめる
    assert set(c["type"] for c in changes) | {c["type"] for c in PLAN_FROM_SCRATCH} == set(agent.CHANGE_TYPES)
    r = good(post(gantt.api, "simulate", {"changes": changes}))
    assert r["applied"] == len(changes)
    m1 = next(m for m in r["milestones"] if m["name"] == "M1")
    assert (m1["due_before"], m1["due_after"]) == ("2026-03-01", "2026-03-15")


@pytest.mark.parametrize("body, code", [
    ({}, "bad_request"),
    ({"changes": []}, "bad_request"),
    ({"changes": [{"type": "nope"}]}, "bad_request"),
    ({"changes": [{"type": "team_lines", "team": "チーム1"}]}, "bad_request"),
    ({"changes": [{"type": "task_days", "job": "ジョブ1", "task": "実装", "days": 0}]}, "bad_request"),
    ({"changes": [{"type": "start_pin", "job": "ジョブ1", "task": "設計", "date": "2026/01/01"}]}, "bad_request"),
    ({"changes": [{"type": "team_lines", "team": "チーム9", "lines": 1}]}, "not_found"),
])
def test_simulate_rejects_bad_changes(gantt, body, code):
    status, result = post(gantt.api, "simulate", body)
    assert status in (400, 404) and result["code"] == code


def test_unknown_routes_and_methods(api):
    assert agent.handle(api, "GET", "nope", {})[0] == 404
    assert agent.handle(api, "GET", "simulate", {})[0] == 405


# -- HTTP と居場所のファイル --------------------------------------------------------------------------

@pytest.fixture
def server(gantt):
    srv = make_server(gantt.api)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def send(server, method, path, body=None, headers=None):
    conn = http_conn(server)
    conn.request(method, path, body=None if body is None else json.dumps(body).encode("utf-8"), headers=headers or {})
    response = conn.getresponse()
    raw = response.read()
    try:
        data = json.loads(raw or b"null")
    except ValueError:
        data = raw  # Host の誤りなどは、JSON ではない 403 のページで断る
    conn.close()
    return response.status, data


def http_conn(server):
    return http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=30)


def test_agent_routes_need_the_token(server):
    assert send(server, "GET", "/api/agent/info")[0] == 403
    assert send(server, "GET", "/api/agent/info", headers={"X-Api-Token": "wrong"})[0] == 403
    status, body = send(server, "GET", "/api/agent/info", headers={"X-Api-Token": server.token})
    assert status == 200 and body["project"]["open"] is True
    status, _ = send(server, "GET", "/api/agent/info", headers={"Authorization": f"Bearer {server.token}"})
    assert status == 200
    evil = {"X-Api-Token": server.token, "Host": "evil.example.com"}
    assert send(server, "GET", "/api/agent/info", headers=evil)[0] == 403


def test_agent_routes_over_http(server):
    h = {"X-Api-Token": server.token, "Content-Type": "application/json"}
    status, body = send(server, "GET", "/api/agent/jobs?q=%E3%82%B8%E3%83%A7%E3%83%962", headers=h)  # q=ジョブ2
    assert status == 200 and [r["name"] for r in body["jobs"]] == ["ジョブ2"]
    status, body = send(server, "POST", "/api/agent/simulate",
                        {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 1}]}, headers=h)
    assert status == 200 and body["applied"] == 1
    assert send(server, "GET", "/api/agent/nope", headers=h)[0] == 404
    conn = http_conn(server)
    conn.request("POST", "/api/agent/simulate", body=b"[1]", headers=h)
    response = conn.getresponse()
    assert response.status == 400
    response.read()
    conn.close()


def test_the_server_file_is_written_for_agents_and_removed_only_by_its_writer(server, tmp_path):
    path = agent.write_server_file(server, "window", home=tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["token"] == server.token and data["api"] == server.url + "api/agent/" and data["pid"] == os.getpid()
    if os.name == "posix":
        assert (path.stat().st_mode & 0o077) == 0  # 合言葉が入るので本人だけが読める
    other = dict(data, pid=data["pid"] + 1)  # 後から起動した別のアプリが書き換えた
    path.write_text(json.dumps(other), encoding="utf-8")
    agent.remove_server_file(home=tmp_path)
    assert path.exists()
    agent.write_server_file(server, "window", home=tmp_path)
    agent.remove_server_file(home=tmp_path)
    assert not path.exists()


# -- 書き込み ---------------------------------------------------------------------------------------

def team_lines(api, name):
    return on_db(api, lambda db: next(t["max_lines"] for t in db.list_teams() if t["name"] == name))


def test_edit_writes_one_undo_step_that_the_screen_can_undo(gantt):
    a = gantt.api
    seq = a.events.last_seq
    r = good(post(a, "edit", {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 4},
                                          {"type": "job_priority", "job": "ジョブ2", "priority": 2}],
                              "label": "チーム1を増やす"}))
    assert r["applied"] == 2 and r["undo_label"] == "AI: チーム1を増やす"
    assert r["project"]["dirty"] is True and r["project"]["undo_label"] == "AI: チーム1を増やす"
    assert set(r["kpi"]["plan_last_day"]) == {"before", "after"}
    assert team_lines(a, "チーム1") == 4
    assert any(e["type"] == "db_changed" for e in a.events.poll(seq, timeout=0))  # 画面が描き直す
    ok(a.call("undo"))  # 画面の Ctrl+Z 1回で、2つの変更がまとめて戻る
    assert team_lines(a, "チーム1") == 2
    assert on_db(a, lambda db: next(j["priority"] for j in db.list_jobs() if j["name"] == "ジョブ2")) is None


def test_edit_without_a_label_names_the_undo_step_by_count(gantt):
    r = good(post(gantt.api, "edit", {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 3}]}))
    assert r["undo_label"] == "AI エージェントの変更（1件）"


def test_edit_writes_nothing_when_any_change_is_bad(gantt):
    a = gantt.api
    before = on_db(a, lambda db: (db.revision, db.is_dirty()))
    status, body = post(a, "edit", {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 4},
                                                {"type": "job_priority", "job": "ジョブ9", "priority": 1}]})
    assert status == 404 and body["error"].startswith("changes[1]:")
    assert on_db(a, lambda db: (db.revision, db.is_dirty())) == before
    assert team_lines(a, "チーム1") == 2 and ok(a.call("app_state"))["project"]["can_undo"] is False


def test_edit_on_a_committed_plan_becomes_a_draft_for_the_user_to_commit(gantt):
    a = gantt.api
    good(get(a, "summary"))  # 日程を計算しておく
    ok(a.call("plan_action", ["confirm"]))
    assert good(get(a, "info"))["plan"]["status"] == "confirmed"
    r = good(post(a, "edit", {"changes": [{"type": "task_days", "job": "ジョブ1", "task": "実装", "days": 9}]}))
    assert r["plan"]["status"] == "draft"


def test_undo_takes_back_only_the_agents_own_last_edit(gantt):
    a = gantt.api
    r = good(post(a, "edit", {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 4}]}))
    u = good(post(a, "undo", {"revision": r["revision"]}))
    assert u["undone"] == r["undo_label"] and team_lines(a, "チーム1") == 2
    assert post(a, "undo", {"revision": r["revision"]})[0] == 409  # 2回目は取り消さない

    r = good(post(a, "edit", {"changes": [{"type": "team_lines", "team": "チーム1", "lines": 4}]}))
    ok(a.call("update_team", [gantt.ids["t2"], {"max_lines": 3}]))  # その後に画面で別の変更をした
    status, body = post(a, "undo", {"revision": r["revision"]})
    assert status == 409 and body["code"] == "conflict"
    assert team_lines(a, "チーム1") == 4
    assert post(a, "undo", {})[0] == 400


# -- 計画を作る ------------------------------------------------------------------------------------

PLAN_FROM_SCRATCH = [
    {"type": "project", "name": "資料から作った計画", "start_date": "2026-04-01"},
    {"type": "team_add", "name": "企画", "lines": 2},
    {"type": "team_add", "name": "開発"},
    {"type": "milestone_add", "name": "リリース", "date": "2026-09-30", "note": "資料 p.3"},
    {"type": "workflow_add", "name": "機能開発",
     "tasks": [{"name": "仕様", "team": "企画", "days": 5}, {"name": "実装", "team": "開発", "days": 10}],
     "dependencies": [{"from": "仕様", "to": "実装"}]},
    {"type": "workflow_task_add", "workflow": "機能開発", "name": "受け入れ", "team": "企画", "days": 3},
    {"type": "workflow_dependency_add", "workflow": "機能開発", "from": "実装", "to": "受け入れ", "lag": 1},
    {"type": "job_add", "name": "ログイン", "workflow": "機能開発", "milestone": "リリース", "priority": 1,
     "tags": ["認証"]},
    {"type": "job_add", "name": "課金", "workflow": "機能開発", "milestone": "リリース"},
    {"type": "job_dependency_add", "job": "課金", "task": "実装", "depends_on_job": "ログイン",
     "depends_on_task": "実装"},
]


def test_an_agent_can_build_a_plan_in_an_empty_project_as_one_undo_step(api):
    ok(api.call("new_project", [True]))
    assert get(api, "summary")[0] == 400  # 空のプロジェクトは日程を計算できない
    sim = good(post(api, "simulate", {"changes": PLAN_FROM_SCRATCH}))
    assert sim["kpi"]["jobs"] == {"before": None, "after": 2} and sim["kpi"]["tasks"]["after"] == 6
    assert sim["milestones"][0]["name"] == "リリース" and sim["milestones"][0]["due_before"] is None
    assert on_db(api, lambda db: db.list_jobs()) == []  # 試算は何も残さない

    r = good(post(api, "edit", {"changes": PLAN_FROM_SCRATCH, "label": "企画書から計画を作る"}))
    assert r["undo_label"] == "AI: 企画書から計画を作る" and "schedule_error" not in r
    info = good(get(api, "info"))
    assert info["project_name"] == "資料から作った計画" and info["start_date"] == "2026-04-01"
    assert info["counts"] == {"jobs": 2, "teams": 2, "milestones": 1, "workflows": 1}

    wf = good(get(api, "workflows"))["workflows"]
    assert wf == [{"name": "機能開発", "jobs": 2,
                   "tasks": [{"name": "仕様", "team": "企画", "days": 5}, {"name": "実装", "team": "開発", "days": 10},
                             {"name": "受け入れ", "team": "企画", "days": 3}],
                   "dependencies": [{"from": "仕様", "to": "実装", "dep_type": "FS", "lag": 0},
                                    {"from": "実装", "to": "受け入れ", "dep_type": "FS", "lag": 1}]}]
    login = good(get(api, "job", job="ログイン"))
    assert login["priority"] == 1 and login["tags"] == ["認証"] and login["milestone"] == "リリース"
    kakin = good(get(api, "job", job="課金"))
    assert kakin["depends_on"] == [{"task": "実装", "depends_on_job": "ログイン", "depends_on_task": "実装"}]
    ok(api.call("undo"))  # 画面の Ctrl+Z 1回で、作ったものがまとめて消える
    assert on_db(api, lambda db: (db.list_jobs(), db.list_teams(), db.list_workflows())) == ([], [], [])


def test_a_half_built_plan_is_written_and_says_why_it_cannot_be_scheduled_yet(api):
    ok(api.call("new_project", [True]))
    r = good(post(api, "edit", {"changes": PLAN_FROM_SCRATCH[:5]}))  # ジョブはまだ無い
    assert "ジョブ" in r["schedule_error"] and "kpi" not in r
    assert on_db(api, lambda db: [w["name"] for w in db.list_workflows()]) == ["機能開発"]
    status, body = post(api, "simulate", {"changes": [{"type": "team_add", "name": "QA"}]})
    assert status == 400 and body["code"] == "schedule_unavailable"  # 試算は計算できないと比べられない


def test_new_jobs_can_be_added_to_an_existing_plan(gantt):
    r = good(post(gantt.api, "simulate", {"changes": [
        {"type": "job_add", "name": "ジョブ4", "workflow": "WF-A", "milestone": "M1"},
        {"type": "task_milestone", "job": "ジョブ4", "task": "検証", "milestone": "M2"}]}))
    assert r["kpi"]["jobs"] == {"before": 3, "after": 4}


@pytest.mark.parametrize("change, code", [
    ({"type": "team_add", "name": "チーム1"}, "bad_request"),  # 名前が重なる
    ({"type": "team_add", "name": " "}, "bad_request"),
    ({"type": "team_add", "name": "X", "lines": -1}, "bad_request"),
    ({"type": "milestone_add", "name": "X", "date": "9/30"}, "bad_request"),
    ({"type": "workflow_add", "name": "X", "tasks": [{"name": "t", "team": "チーム1", "days": 0}]}, "bad_request"),
    ({"type": "workflow_add", "name": "X", "tasks": [{"name": "t", "team": "チーム1", "days": 1.5}]}, "bad_request"),
    ({"type": "workflow_add", "name": "X", "tasks": [{"name": "t", "team": "チーム9", "days": 1}]}, "not_found"),
    ({"type": "workflow_dependency_add", "workflow": "WF-A", "from": "検証", "to": "設計"}, "bad_request"),  # 循環
    ({"type": "workflow_dependency_add", "workflow": "WF-A", "from": "設計", "to": "実装"}, "bad_request"),  # 既にある
    ({"type": "workflow_dependency_add", "workflow": "WF-A", "from": "設計", "to": "検証", "dep_type": "XX"},
     "bad_request"),
    ({"type": "job_add", "name": "X", "workflow": "WF-Z"}, "not_found"),
    ({"type": "job_add", "name": "X", "workflow": "WF-A", "priority": 0}, "bad_request"),
    ({"type": "job_dependency_add", "job": "ジョブ1", "task": "設計", "depends_on_job": "ジョブ1",
      "depends_on_task": "設計"}, "bad_request"),
])
def test_bad_create_changes_write_nothing(gantt, change, code):
    a = gantt.api
    before = on_db(a, lambda db: db.revision)
    status, body = post(a, "edit", {"changes": [change]})
    assert status in (400, 404) and body["code"] == code, body
    assert on_db(a, lambda db: db.revision) == before
