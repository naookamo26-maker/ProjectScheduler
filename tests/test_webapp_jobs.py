"""ジョブ作成タブの処理（webapp/jobs.py）のテスト。

今の `tests/test_gui_undo_redo.py` などが画面（Qt）越しに確かめていた、ジョブ・タスク上書き・
依存ジョブの場面を、API を呼んで確かめる。"""

from unittest.mock import patch

import pytest

from gui.db import ProjectDatabase
from webapp.api import Api
from webapp.events import EventQueue
from webapp.settings import AppSettings

pytestmark = pytest.mark.webapi


@pytest.fixture
def api(tmp_path):
    a = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    yield a
    a.shutdown()


def ok(response):
    assert "error" not in response, response
    return response["result"]


def on_db(api, fn):
    return api._db_thread.submit(lambda: fn(api.session.db)).result()


def build(db):
    """チーム2・マイルストーン2（M1 が早い）・ワークフロー2（A: a1→a2→a3、B: b1）・ジョブ3。"""
    ids = {}
    db.set_project("P", "2026-01-05")
    ids["t1"] = db.add_team("チーム1", 2)
    ids["t2"] = db.add_team("チーム2", 2)
    ids["m1"] = db.add_milestone("M1", "2026-03-01")
    ids["m2"] = db.add_milestone("M2", "2026-06-01")
    ids["wa"] = db.add_workflow("WF-A")
    ids["wb"] = db.add_workflow("WF-B")
    ids["a1"] = db.add_workflow_task(ids["wa"], "設計", ids["t1"], 3)
    ids["a2"] = db.add_workflow_task(ids["wa"], "実装", ids["t1"], 5)
    ids["a3"] = db.add_workflow_task(ids["wa"], "検証", ids["t2"], 2)
    db.add_task_dependency(ids["wa"], ids["a1"], ids["a2"])
    db.add_task_dependency(ids["wa"], ids["a2"], ids["a3"])
    ids["b1"] = db.add_workflow_task(ids["wb"], "調整", ids["t2"], 4)
    ids["j1"] = db.add_job("ジョブ1", ids["wa"], ids["m2"], 1, "緊急, 顧客A")
    ids["j2"] = db.add_job("ジョブ2", ids["wa"], ids["m2"], None)
    ids["j3"] = db.add_job("ジョブ3", ids["wb"], None, 5)
    return ids


@pytest.fixture
def jobs(api, tmp_path):
    path = tmp_path / "j.pschedule"
    db = ProjectDatabase.create_new(str(path))
    ids = build(db)
    db.save()
    db.close()
    ok(api.call("open_project", [str(path), True]))
    return type("Ctx", (), {"api": api, "ids": ids, "call": lambda self, *a, **k: api.call(*a, **k)})()


def project(api):
    return ok(api.call("app_state"))["project"]


def override_rows(api):
    return on_db(api, lambda d: d.list_all_job_task_overrides())


# -- 一覧 ---------------------------------------------------------------------------------------


def test_snapshot_has_everything_the_list_needs(jobs):
    snap = ok(jobs.call("jobs_snapshot"))
    assert snap["plan_on"] is False
    assert [j["name"] for j in snap["jobs"]] == ["ジョブ1", "ジョブ2", "ジョブ3"]
    j1 = snap["jobs"][0]
    assert (j1["workflow_id"], j1["milestone_id"], j1["priority"], j1["tags"], j1["plan"]) == (
        jobs.ids["wa"], jobs.ids["m2"], 1, "緊急, 顧客A", None)
    assert snap["jobs"][1]["priority"] is None and snap["jobs"][2]["milestone_id"] is None
    assert [m["name"] for m in snap["milestones"]] == ["M1", "M2"]
    assert [w["name"] for w in snap["workflows"]] == ["WF-A", "WF-B"]


def test_task_tags_are_collected_per_job_for_the_filter(jobs):
    ids = jobs.ids
    ok(jobs.call("set_task_override", [ids["j1"], ids["a1"], {"tags": "重要 ,レビュー,重要"}]))
    snap = ok(jobs.call("jobs_snapshot"))
    assert next(j for j in snap["jobs"] if j["id"] == ids["j1"])["task_tags"] == ["レビュー", "重要"]
    assert next(j for j in snap["jobs"] if j["id"] == ids["j2"])["task_tags"] == []


def test_add_job_uses_the_first_workflow_and_a_unique_name(jobs):
    first = ok(jobs.call("add_job"))
    second = ok(jobs.call("add_job"))
    snap = {j["id"]: j for j in ok(jobs.call("jobs_snapshot"))["jobs"]}
    assert snap[first]["name"] == "新しいジョブ" and snap[second]["name"] == "新しいジョブ (2)"
    assert snap[first]["workflow_id"] == jobs.ids["wa"] and snap[first]["milestone_id"] is None
    assert snap[first]["priority"] is None and snap[first]["tags"] == ""


def test_add_job_is_blocked_without_a_workflow(api):
    ok(api.call("new_project"))
    response = api.call("add_job")
    assert response["code"] == "no_workflow" and "ワークフロー" in response["error"]


def test_duplicate_and_delete_with_a_reference_count(jobs):
    ids = jobs.ids
    ok(jobs.call("add_dependency_links", [ids["j2"], [ids["j1"]]]))  # ジョブ2 が ジョブ1 を待つ
    copy = ok(jobs.call("duplicate_job", [ids["j2"]]))
    names = {j["id"]: j["name"] for j in ok(jobs.call("jobs_snapshot"))["jobs"]}
    assert names[copy] == "ジョブ2のコピー"
    assert ok(jobs.call("job_usage_count", [ids["j1"]])) == 2  # ジョブ2 とそのコピー（依存先も複製する）の2件が待っている
    ok(jobs.call("delete_job", [ids["j1"]]))
    assert ids["j1"] not in {j["id"] for j in ok(jobs.call("jobs_snapshot"))["jobs"]}
    ok(jobs.call("undo"))  # 削除は Undo で戻せる
    assert ids["j1"] in {j["id"] for j in ok(jobs.call("jobs_snapshot"))["jobs"]}


# -- ジョブの編集 -------------------------------------------------------------------------------


def test_update_job_normalizes_name_and_tags_and_priority_zero_means_unspecified(jobs):
    j1 = jobs.ids["j1"]
    r = ok(jobs.call("update_job", [j1, {"name": "  新名称  ", "tags": "b ,a,, b", "priority": 0}]))
    assert r == {"name": "新名称", "tags": "b, a"}
    row = next(j for j in ok(jobs.call("jobs_snapshot"))["jobs"] if j["id"] == j1)
    assert (row["name"], row["tags"], row["priority"]) == ("新名称", "b, a", None)


def test_update_job_rejects_an_empty_or_duplicate_name(jobs):
    ids = jobs.ids
    assert "error" in jobs.call("update_job", [ids["j1"], {"name": "   "}])
    assert "error" in jobs.call("update_job", [ids["j1"], {"name": "ジョブ2"}])
    assert "error" in jobs.call("update_job", [ids["j1"], {"no_such": 1}])
    assert ok(jobs.call("jobs_snapshot"))["jobs"][0]["name"] == "ジョブ1"


def test_a_job_edit_is_one_undo_unit_and_does_not_leave_junk_when_nothing_changed(jobs):
    j1 = jobs.ids["j1"]
    before = project(jobs.api)
    ok(jobs.call("update_job", [j1, {"name": "ジョブ1"}]))  # 変わらない
    assert project(jobs.api)["can_undo"] == before["can_undo"]
    ok(jobs.call("update_job", [j1, {"name": "変更"}]))
    assert project(jobs.api)["undo_label"] == "ジョブ「変更」を変更"
    ok(jobs.call("undo"))
    assert ok(jobs.call("jobs_snapshot"))["jobs"][0]["name"] == "ジョブ1"


def test_changing_the_default_milestone_asks_before_repairing_consistency(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    # 設計だけを M2 に上書きしてから、ジョブの既定を M1（早い）へ変えると、後続が先行より早くなる
    ok(jobs.call("set_task_override", [j1, ids["a1"], {"milestone_id": ids["m2"]}]))
    undo_before = project(jobs.api)["undo_label"]
    response = jobs.call("update_job", [j1, {"milestone_id": ids["m1"]}])
    assert response["code"] == "milestone_repair" and response["data"]["plan"]
    item = response["data"]["plan"][0]
    assert item["job_name"] == "ジョブ1" and item["to_milestone_name"] == "M2"
    assert "ジョブの変更" in response["error"]
    # 取り消されていて、Undo にも積まれていない
    row = next(j for j in ok(jobs.call("jobs_snapshot"))["jobs"] if j["id"] == j1)
    assert row["milestone_id"] == ids["m2"] and project(jobs.api)["undo_label"] == undo_before

    ok(jobs.call("update_job", [j1, {"milestone_id": ids["m1"]}, True]))  # 調整して変更
    row = next(j for j in ok(jobs.call("jobs_snapshot"))["jobs"] if j["id"] == j1)
    assert row["milestone_id"] == ids["m1"]
    tasks = {t["id"]: t for t in ok(jobs.call("job_tasks", [j1]))["tasks"]}
    assert tasks[ids["a2"]]["milestone_id"] == ids["m2"] and tasks[ids["a3"]]["milestone_id"] == ids["m2"]
    ok(jobs.call("undo"))  # 変更と再調整は1回の Undo で戻る
    row = next(j for j in ok(jobs.call("jobs_snapshot"))["jobs"] if j["id"] == j1)
    assert row["milestone_id"] == ids["m2"]
    assert next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == ids["a2"])["milestone_id"] is None


def test_changing_the_workflow_drops_dependencies_on_the_old_workflows_tasks(jobs):
    ids = jobs.ids
    ok(jobs.call("add_dependency_links", [ids["j1"], [ids["j3"]]]))
    ok(jobs.call("add_task_pair", [ids["j1"], ids["a2"], ids["j3"], ids["b1"]]))
    assert len(ok(jobs.call("job_dependencies", [ids["j1"]]))["links"][0]["pairs"]) == 1
    ok(jobs.call("update_job", [ids["j1"], {"workflow_id": ids["wb"]}]))
    assert ok(jobs.call("job_dependencies", [ids["j1"]]))["links"][0]["pairs"] == []


# -- タスク上書き -------------------------------------------------------------------------------


def test_job_tasks_lists_every_task_of_the_workflow_in_dependency_order(jobs):
    data = ok(jobs.call("job_tasks", [jobs.ids["j1"]]))
    assert [t["name"] for t in data["tasks"]] == ["設計", "実装", "検証"]
    first = data["tasks"][0]
    assert first["is_active"] is True and first["override_days"] is None and first["status"] is None
    assert first["default_days"] == 3 and first["default_team_name"] == "チーム1"
    assert data["default_milestone_name"] == "M2" and data["plan_on"] is False and first["plan"] is None
    assert all(not any(t["locks"].values()) for t in data["tasks"])


def test_set_task_override_writes_and_clears_the_row(jobs):
    ids, j1, a1 = jobs.ids, jobs.ids["j1"], jobs.ids["a1"]
    ok(jobs.call("set_task_override", [j1, a1, {"override_days": 7, "team_id": ids["t2"], "tags": "x"}]))
    row = next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == a1)
    assert (row["override_days"], row["team_id"], row["tags"]) == (7, ids["t2"], "x")
    assert len(override_rows(jobs.api)) == 1
    # 全項目が既定値に戻ると、上書き行は消える
    ok(jobs.call("set_task_override", [j1, a1, {"override_days": 0, "team_id": None, "tags": ""}]))
    assert override_rows(jobs.api) == []


def test_each_edit_is_one_undo_with_a_label_by_field(jobs):
    j1, a1 = jobs.ids["j1"], jobs.ids["a1"]
    ok(jobs.call("set_task_override", [j1, a1, {"override_days": 4}]))
    assert project(jobs.api)["undo_label"] == "タスクの日数上書きを変更"
    ok(jobs.call("set_task_override", [j1, a1, {"start_pin_date": "2026-02-02"}]))
    assert project(jobs.api)["undo_label"] == "タスクの開始固定日を変更"
    ok(jobs.call("set_task_override", [j1, a1, {"is_active": False}]))
    assert project(jobs.api)["undo_label"] == "タスク上書きを変更"
    ok(jobs.call("undo"))
    assert next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == a1)["is_active"] is True


def test_unknown_fields_are_rejected(jobs):
    assert "error" in jobs.call("set_task_override", [jobs.ids["j1"], jobs.ids["a1"], {"x": 1}])
    assert "error" in jobs.call("set_task_override", [jobs.ids["j1"], 99999, {"override_days": 1}])


def test_a_pin_on_a_non_working_day_is_moved_to_the_next_working_day(jobs):
    j1, a1 = jobs.ids["j1"], jobs.ids["a1"]
    result = ok(jobs.call("set_task_override", [j1, a1, {"start_pin_date": "2026-02-07"}]))  # 土曜日
    assert result["snapped"]["day"] == "2026-02-07" and result["snapped"]["working"] == "2026-02-09"
    assert "休業日のため" in result["snapped"]["message"]
    row = next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == a1)
    assert row["start_pin_date"] == "2026-02-09"
    ok(jobs.call("undo"))  # 入力と補正は1回の Undo で戻る
    assert next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == a1)["start_pin_date"] is None
    # 稼働日ならそのまま
    assert ok(jobs.call("set_task_override", [j1, a1, {"start_pin_date": "2026-02-09"}]))["snapped"] is None


def test_milestone_override_cascades_to_successors_and_is_reported(jobs):
    ids, j1 = jobs.ids, jobs.ids["j2"]
    ok(jobs.call("update_job", [j1, {"milestone_id": ids["m1"]}]))  # 既定が早い M1 のジョブ
    result = ok(jobs.call("set_task_override", [j1, ids["a1"], {"milestone_id": ids["m2"]}]))
    assert result["changed"] == 2 and result["raised"] is False  # 後続2件を M2 へ繰り下げた
    tasks = {t["id"]: t for t in ok(jobs.call("job_tasks", [j1]))["tasks"]}
    assert tasks[ids["a2"]]["milestone_id"] == ids["m2"] and tasks[ids["a3"]]["milestone_id"] == ids["m2"]
    # 先行より早いマイルストーンは、選択肢から外れる
    names = [o["name"] for o in tasks[ids["a2"]]["milestone_options"]]
    assert names == ["M2"]


def test_the_task_itself_is_raised_when_earlier_than_its_predecessor(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    ok(jobs.call("set_task_override", [j1, ids["a1"], {"milestone_id": ids["m2"]}]))
    result = ok(jobs.call("set_task_override", [j1, ids["a2"], {"milestone_id": ids["m1"]}]))
    assert result["raised"] is True
    assert next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == ids["a2"])["milestone_id"] == ids["m2"]


def test_an_existing_inconsistent_milestone_stays_visible_marked_for_adjustment(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    on_db(jobs.api, lambda d: d.upsert_job_task_override(j1, ids["a1"], milestone_id=ids["m2"]))
    on_db(jobs.api, lambda d: d.upsert_job_task_override(j1, ids["a2"], milestone_id=ids["m1"]))  # 矛盾（直接書く）
    row = next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == ids["a2"])
    assert row["milestone_id"] == ids["m1"]
    assert row["milestone_options"][0] == {"id": ids["m1"], "name": "M1（要調整）"}


def test_locks_follow_the_status_and_the_active_flag(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]

    def locks(task):
        return next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == task)["locks"]

    ok(jobs.call("set_task_override", [j1, ids["a1"], {"status": "in_progress"}]))
    lk = locks(ids["a1"])
    assert lk["start_pin_date"] and lk["is_active"] and not lk["override_days"] and not lk["team_id"] and not lk["status"]
    assert "実績の日付" in lk["start_pin_date"] and "無効にできません" in lk["is_active"]
    ok(jobs.call("set_task_override", [j1, ids["a1"], {"status": "done"}]))
    lk = locks(ids["a1"])
    assert lk["override_days"] and lk["team_id"] and lk["start_pin_date"]
    ok(jobs.call("set_task_override", [j1, ids["a1"], {"status": None}]))
    ok(jobs.call("set_task_override", [j1, ids["a2"], {"is_active": False}]))
    lk = locks(ids["a2"])  # 無効で未着手: 状態を変えられない
    assert lk["status"] and "先に有効に" in lk["status"] and not lk["is_active"]
    # すでに食い違っている行（無効なのに完了）は、有効に戻すことも未着手に戻すこともできる
    on_db(jobs.api, lambda d: d.upsert_job_task_override(j1, ids["a3"], is_active=False, status="done"))
    lk = locks(ids["a3"])
    assert lk["is_active"] is None and lk["status"] is None


# -- 計画の確定の表示 ---------------------------------------------------------------------------


@pytest.fixture
def confirmed(jobs):
    from gui.gantt_generator import compute_schedule
    from gui.plan_actions import confirm_all

    def confirm(db):
        df = compute_schedule(db, verbose=False)[0]
        with patch("gui.plan_actions._now", return_value="2026-01-01T09:00:00"):
            confirm_all(db, df)
    on_db(jobs.api, confirm)
    return jobs


def test_plan_columns_appear_only_after_a_confirmation(jobs, confirmed):
    snap = ok(jobs.call("jobs_snapshot"))
    assert snap["plan_on"] is True and {j["plan"]["kind"] for j in snap["jobs"]} == {"confirmed"}
    data = ok(jobs.call("job_tasks", [jobs.ids["j1"]]))
    assert data["plan_on"] is True
    first = data["tasks"][0]["plan"]
    assert first["changed"] is False and first["confirmed"].count("\n") == 1 and "日  チーム" in first["confirmed"]


def test_draft_changes_are_marked_with_the_confirmed_value_and_reasons(jobs, confirmed):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    ok(jobs.call("set_task_override", [j1, ids["a1"], {"override_days": 9, "team_id": ids["t2"]}]))
    data = ok(jobs.call("job_tasks", [j1]))
    plan = data["tasks"][0]["plan"]
    assert plan["changed"] is True
    assert plan["days_tip"] == "確定: 3日 → 変更案: 9日" and plan["team_tip"] == "確定: チーム1 → 変更案: チーム2"
    assert plan["reasons"] == [plan["days_tip"], plan["team_tip"]]
    snap = {j["id"]: j for j in ok(jobs.call("jobs_snapshot"))["jobs"]}
    assert snap[j1]["plan"]["kind"] == "changed" and snap[jobs.ids["j2"]]["plan"]["kind"] == "confirmed"


def test_a_task_disabled_after_confirmation_explains_why(jobs, confirmed):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    ok(jobs.call("set_task_override", [j1, ids["a3"], {"is_active": False}]))
    plan = next(t for t in ok(jobs.call("job_tasks", [j1]))["tasks"] if t["id"] == ids["a3"])["plan"]
    assert plan["changed"] is True and "確定後に無効にしました" in plan["reasons"]


def test_a_job_added_after_confirmation_is_unconfirmed(jobs, confirmed):
    new = ok(jobs.call("add_job"))
    snap = {j["id"]: j for j in ok(jobs.call("jobs_snapshot"))["jobs"]}
    assert snap[new]["plan"]["kind"] == "unconfirmed" and snap[new]["plan"]["unconfirmed"] == 3
    assert all(t["plan"]["confirmed"] is None for t in ok(jobs.call("job_tasks", [new]))["tasks"])


# -- 依存ジョブ ---------------------------------------------------------------------------------


def test_dependency_candidates_exclude_itself_and_already_linked_jobs(jobs):
    ids = jobs.ids
    cand = ok(jobs.call("dependency_candidates", [ids["j1"]]))
    assert [j["name"] for j in cand["jobs"]] == ["ジョブ2", "ジョブ3"]
    assert {w["name"] for w in cand["workflows"]} == {"WF-A", "WF-B"}
    ok(jobs.call("add_dependency_links", [ids["j1"], [ids["j2"]]]))
    assert [j["name"] for j in ok(jobs.call("dependency_candidates", [ids["j1"]]))["jobs"]] == ["ジョブ3"]


def test_several_links_are_added_in_one_undo_unit_and_failures_are_reported(jobs):
    ids = jobs.ids
    result = ok(jobs.call("add_dependency_links", [ids["j1"], [ids["j2"], ids["j3"], ids["j1"]]]))
    assert len(result["errors"]) == 1  # 自分自身
    assert [l["target_job_name"] for l in ok(jobs.call("job_dependencies", [ids["j1"]]))["links"]] == ["ジョブ2", "ジョブ3"]
    assert project(jobs.api)["undo_label"] == "依存先ジョブを追加"
    ok(jobs.call("undo"))
    assert ok(jobs.call("job_dependencies", [ids["j1"]]))["links"] == []


def test_manual_task_pairs_can_be_added_toggled_and_deleted(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    ok(jobs.call("add_dependency_links", [j1, [ids["j3"]]]))
    choices = ok(jobs.call("task_pair_choices", [j1, ids["j3"]]))
    assert [t["name"] for t in choices["tasks"]] == ["設計", "実装", "検証"] and [t["name"] for t in choices["dep_tasks"]] == ["調整"]
    ok(jobs.call("add_task_pair", [j1, ids["a2"], ids["j3"], ids["b1"]]))
    pair = ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"][0]
    assert (pair["task_name"], pair["dep_task_name"], pair["auto"], pair["active"]) == ("実装", "調整", False, True)
    assert "既に登録" in jobs.call("add_task_pair", [j1, ids["a2"], ids["j3"], ids["b1"]])["error"]
    assert "error" in jobs.call("add_task_pair", [j1, None, ids["j3"], ids["b1"]])
    ok(jobs.call("set_dependency_active", [pair["dep_id"], False]))
    assert ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"][0]["active"] is False
    ok(jobs.call("delete_task_pair", [pair["dep_id"]]))
    assert ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"] == []


def test_template_pairs_are_automatic_and_cannot_be_deleted_one_by_one(jobs):
    ids, j1 = jobs.ids, jobs.ids["j1"]
    on_db(jobs.api, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    ok(jobs.call("add_dependency_links", [j1, [ids["j3"]]]))
    pair = ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"][0]
    assert pair["auto"] is True and pair["dep_task_name"] == "調整"
    refused = jobs.call("delete_task_pair", [pair["dep_id"]])
    assert refused["code"] == "auto_pair" and "自動生成された対応" in refused["error"]
    # 自動の対応は、このジョブでだけ無効にできる（Undo で戻る）
    ok(jobs.call("set_dependency_active", [pair["dep_id"], False]))
    assert ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"][0]["active"] is False
    assert project(jobs.api)["undo_label"] == "個別のタスク依存を無効化"
    ok(jobs.call("undo"))
    assert ok(jobs.call("job_dependencies", [j1]))["links"][0]["pairs"][0]["active"] is True
    ok(jobs.call("delete_dependency_link", [ok(jobs.call("job_dependencies", [j1]))["links"][0]["link_id"]]))
    assert ok(jobs.call("job_dependencies", [j1]))["links"] == []  # リンクと一緒に自動の対応も消える


def test_handlers_need_an_open_project(api):
    for name, args in (("jobs_snapshot", []), ("job_tasks", [1]), ("job_dependencies", [1]), ("add_job", [])):
        assert api.call(name, args)["code"] == "no_project"


# -- ジョブ固有のタスク（docs/redmine_integration_design.md §13） -----------------------------


def test_a_local_task_is_added_with_its_dependencies_in_one_undo_step(jobs):
    api, ids = jobs.api, jobs.ids
    form = ok(api.call("local_task_form", [ids["j1"], None]))
    assert [t["id"] for t in form["tasks"]] == [ids["a1"], ids["a2"], ids["a3"]]
    assert form["team_id"] == ids["t1"]

    task_id = ok(api.call("save_local_task", [ids["j1"], None, {
        "name": "追加修正", "team_id": ids["t2"], "days": 4,
        "predecessors": [ids["a2"]], "successors": [ids["a3"]]}]))
    rows = ok(api.call("job_tasks", [ids["j1"]]))["tasks"]
    assert [(r["id"], r["is_local"]) for r in rows] == [
        (ids["a1"], False), (ids["a2"], False), (task_id, True), (ids["a3"], False)]
    # 同じワークフローの他のジョブには現れない
    assert task_id not in [r["id"] for r in ok(api.call("job_tasks", [ids["j2"]]))["tasks"]]
    snap = ok(api.call("jobs_snapshot"))
    counts = {j["id"]: j["tasks"]["total"] for j in snap["jobs"]}
    assert (counts[ids["j1"]], counts[ids["j2"]]) == (4, 3)

    # 編集フォームは今の値を返す
    form = ok(api.call("local_task_form", [ids["j1"], task_id]))
    assert (form["name"], form["team_id"], form["days"]) == ("追加修正", ids["t2"], 4)
    assert (form["predecessors"], form["successors"]) == ([ids["a2"]], [ids["a3"]])
    assert task_id not in [t["id"] for t in form["tasks"]]

    # 追加（タスク＋依存2件）は1回の Undo で戻る
    ok(api.call("undo"))
    assert all(not r["is_local"] for r in ok(api.call("job_tasks", [ids["j1"]]))["tasks"])


def test_saving_a_local_task_rejects_cycles_without_writing_anything(jobs):
    api, ids = jobs.api, jobs.ids
    task_id = ok(api.call("save_local_task", [ids["j1"], None, {
        "name": "追加修正", "team_id": ids["t2"], "days": 4, "predecessors": [ids["a2"]], "successors": []}]))
    # 設計 → 実装 → 追加修正 の後に 設計 を置くと循環
    r = api.call("save_local_task", [ids["j1"], task_id, {
        "name": "別名", "team_id": ids["t1"], "days": 9, "predecessors": [ids["a2"]], "successors": [ids["a1"]]}])
    assert "error" in r
    form = ok(api.call("local_task_form", [ids["j1"], task_id]))
    assert (form["name"], form["days"], form["successors"]) == ("追加修正", 4, [])
    # 入力の不足は理由を返す
    for fields in ({"name": "", "team_id": ids["t1"], "days": 1},
                   {"name": "x", "team_id": ids["t1"], "days": 0},
                   {"name": "x", "team_id": None, "days": 1}):
        assert "error" in api.call("save_local_task", [ids["j1"], None, fields])


def test_deleting_a_local_task(jobs):
    api, ids = jobs.api, jobs.ids
    task_id = ok(api.call("save_local_task", [ids["j1"], None, {
        "name": "追加修正", "team_id": ids["t2"], "days": 4, "predecessors": [], "successors": []}]))
    assert "error" in api.call("delete_local_task", [ids["j1"], ids["a1"]])  # 共有のタスクは消せない
    ok(api.call("delete_local_task", [ids["j1"], task_id]))
    assert all(not r["is_local"] for r in ok(api.call("job_tasks", [ids["j1"]]))["tasks"])
