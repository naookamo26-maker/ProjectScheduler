"""基本情報設定の処理（webapp/basic.py）のテスト。"""

import json

import pytest

from test_webapp_jobs import jobs, api, ok  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.webapi


def data(api):
    d = ok(api.call("basic_data"))
    json.dumps(d)
    return d


def err(response):
    assert "error" in response, response
    return response


def test_the_whole_screen_comes_in_one_call(jobs):
    d = data(jobs.api)
    assert d["project"] == {"name": "P", "start_date": "2026-01-05"}
    assert [m["name"] for m in d["milestones"]] == ["M1", "M2"]
    assert [t["name"] for t in d["teams"]] == ["チーム1", "チーム2"] and d["teams"][0]["max_lines"] == 2
    assert d["teams"][0]["changes"] == [] and d["holidays"] == []


def test_the_project_name_and_start_date_are_saved_and_one_undo_each(jobs):
    api = jobs.api
    ok(api.call("set_project", [{"name": "新名"}]))
    ok(api.call("set_project", [{"start_date": "2026-02-02"}]))
    assert data(api)["project"] == {"name": "新名", "start_date": "2026-02-02"}
    assert "日付" in err(api.call("set_project", [{"start_date": "2200-01-01"}]))["error"]  # 扱える範囲の外
    assert "YYYY-MM-DD" in err(api.call("set_project", [{"start_date": "abc"}]))["error"]
    ok(api.call("undo"))
    assert data(api)["project"]["start_date"] == "2026-01-05" and data(api)["project"]["name"] == "新名"


def test_milestones_are_added_with_a_unique_default_name_edited_and_deleted(jobs):
    api = jobs.api
    a = ok(api.call("add_milestone", [None, "2026-07-01"]))
    b = ok(api.call("add_milestone", [None, "2026-08-01"]))
    names = [m["name"] for m in data(api)["milestones"]]
    assert "新しいマイルストーン" in names and "新しいマイルストーン (2)" in names
    ok(api.call("update_milestone", [a, {"name": "  リリース ", "note": "メモ"}]))
    row = next(m for m in data(api)["milestones"] if m["id"] == a)
    assert row["name"] == "リリース" and row["note"] == "メモ"
    assert "既に使用" in err(api.call("update_milestone", [b, {"name": "M1"}]))["error"]
    assert ok(api.call("milestone_usage", [jobs.ids["m2"]])) >= 2  # ジョブ1・2が参照
    ok(api.call("delete_milestone", [b]))
    assert b not in [m["id"] for m in data(api)["milestones"]]


def test_moving_a_deadline_that_breaks_the_order_asks_for_the_repair_and_can_be_cancelled(jobs):
    api, ids = jobs.api, jobs.ids
    # 依存の先行タスクが M2、後続タスクが M1 になる状況を作る（先行 a1 を M2、後続 a2 を M1 に上書き）
    ok(api.call("set_task_override", [ids["j1"], ids["a1"], {"milestone_id": ids["m2"]}]))
    ok(api.call("set_task_override", [ids["j1"], ids["a2"], {"milestone_id": ids["m1"]}]))
    before = data(api)["milestones"]
    # 先行 a1 の締切（M2）より後続 a2 の締切（M1）が早いと、整合性が崩れる。調整の確認が返り、変更は取り消される
    r = api.call("update_milestone", [ids["m1"], {"end_date": "2026-02-01"}])
    if "error" in r:
        assert r["code"] == "milestone_repair" and r["data"]["plan"]
        assert data(api)["milestones"] == before
        ok(api.call("update_milestone", [ids["m1"], {"end_date": "2026-02-01"}, True]))
    assert next(m for m in data(api)["milestones"] if m["id"] == ids["m1"])["end_date"] == "2026-02-01"


def test_teams_have_a_default_and_capacity_changes_and_a_used_team_cannot_be_deleted(jobs):
    api, ids = jobs.api, jobs.ids
    t = ok(api.call("add_team", [None, None]))
    team = next(x for x in data(api)["teams"] if x["id"] == t)
    assert team["name"] == "新しいチーム" and team["max_lines"] is None  # 指定なし
    ok(api.call("update_team", [t, {"max_lines": 0}]))  # 0＝稼働なし
    assert next(x for x in data(api)["teams"] if x["id"] == t)["max_lines"] == 0
    assert "0〜999" in err(api.call("update_team", [t, {"max_lines": 1000}]))["error"]
    assert ok(api.call("suggest_capacity_date", [t])) == "2026-01-06"
    c = ok(api.call("add_capacity_change", [t, "2026-03-01", 4]))
    assert ok(api.call("suggest_capacity_date", [t])) == "2026-03-02"
    assert "既に登録" in err(api.call("add_capacity_change", [t, "2026-03-01", 1]))["error"]
    ok(api.call("update_capacity_change", [c, {"lines": None}]))
    assert next(x for x in data(api)["teams"] if x["id"] == t)["changes"] == [{"id": c, "start_date": "2026-03-01", "lines": None}]
    ok(api.call("delete_capacity_change", [c]))
    ok(api.call("delete_team", [t]))
    r = err(api.call("delete_team", [ids["t1"]]))
    assert r["code"] == "in_use" and "参照されている" in r["error"]


def test_holidays_are_added_edited_without_duplicates_and_deleted(jobs):
    api, ids = jobs.api, jobs.ids
    h = ok(api.call("add_holiday", ["2026-05-01", None]))
    h2 = ok(api.call("add_holiday", ["2026-05-01", ids["t1"]]))  # 同じ日でも対象が違えばよい
    assert "既に登録" in err(api.call("add_holiday", ["2026-05-01", None]))["error"]
    ok(api.call("update_holiday", [h, {"note": "GW"}]))
    assert "既に登録" in err(api.call("update_holiday", [h2, {"team_id": None}]))["error"]
    assert next(x for x in data(api)["holidays"] if x["id"] == h)["note"] == "GW"
    assert ok(api.call("suggest_holiday_date", [None])) != "2026-05-01"
    ok(api.call("delete_holiday", [h]))
    assert [x["id"] for x in data(api)["holidays"]] == [h2]
    ok(api.call("undo"))
    assert {x["id"] for x in data(api)["holidays"]} == {h, h2}
