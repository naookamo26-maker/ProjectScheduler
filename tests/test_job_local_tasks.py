"""
ジョブ固有のタスク（workflow_tasks.owner_job_id。docs/redmine_integration_design.md §13）。

- 固有タスクはそのジョブだけが展開し、同じワークフローの他のジョブには現れない
- ワークフローの定義（ワークフロー設定タブ・複製）には現れない
- 固有タスクが絡む依存は、そのジョブだけに効く（他のジョブの日程・確定に影響しない）
- 確定済みのファイルで固有タスクを足すと「変更案あり」になり、確定・破棄が既存どおり働く
- 削除・ジョブの複製・ワークフローの差し替え・旧形式からの移行
"""

import contextlib
import io
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

pd = pytest.importorskip("pandas")

from gui.db import DuplicateNameError, ProjectDatabase, ProjectDatabaseError  # noqa: E402

# 分類: scheduler（スケジューリング結果の比較に pandas が要る）
pytestmark = pytest.mark.scheduler


def _project(tmp_path):
    """チームA（2ライン）・チームB（1ライン）で 設計(3)→実装(4)→試験(2) のジョブ2件。"""
    db = ProjectDatabase.create_new(str(tmp_path / "local.pschedule"))
    db.set_project("P", "2026-10-05")
    team_a = db.add_team("チームA", 2)
    team_b = db.add_team("チームB", 1)
    ms = db.add_milestone("最終", "2027-06-30")
    wf = db.add_workflow("WF1")
    t1 = db.add_workflow_task(wf, "設計", team_a, 3)
    t2 = db.add_workflow_task(wf, "実装", team_a, 4)
    t3 = db.add_workflow_task(wf, "試験", team_a, 2)
    db.add_task_dependency(wf, t1, t2)
    db.add_task_dependency(wf, t2, t3)
    j1 = db.add_job("J1", wf, ms, 1)
    j2 = db.add_job("J2", wf, ms, 2)
    _with_display(db)
    return db, {"a": team_a, "b": team_b, "ms": ms, "wf": wf, "t": [t1, t2, t3], "jobs": [j1, j2]}


def _compute(db):
    from gui.gantt_generator import build_frames, build_plan, compute_schedule_from_frames, compute_schedule_with_plan
    from gui.plan_confirmation import PlanState

    state = PlanState(db)
    plan = build_plan(db, state)
    frames = build_frames(db)
    ratio = db.get_project()["distribution_ratio"]
    with contextlib.redirect_stdout(io.StringIO()):
        if plan is None:
            df = compute_schedule_from_frames(frames, verbose=False, distribution_ratio=ratio)
        else:
            df, _info = compute_schedule_with_plan(frames, plan, verbose=False, distribution_ratio=ratio)
    return df, state


def _with_display(db):
    from gui.plan_actions import confirmed_rows_from_result

    def provider(keys):
        df, _ = _compute(db)
        only = None if keys is None else set(keys)
        return confirmed_rows_from_result(db, df, only_keys=only, keep_done_facts=False)
    db.displayed_rows_provider = provider


def _pos(db):
    df, _ = _compute(db)
    return {(int(j[4:]), int(t[2:])): (s.date().isoformat(), e.date().isoformat())
            for j, t, s, e in zip(df["Job_ID"], df["Task_ID"], df["Start_Date"], df["End_Date"])}


def _confirm(db):
    from gui.plan_actions import confirm_all

    with patch("gui.plan_actions._now", return_value="2026-10-01T09:00:00"):
        confirm_all(db, _compute(db)[0])


# -- 展開 ---------------------------------------------------------------------


def test_a_job_local_task_is_scheduled_only_for_its_job(tmp_path):
    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)

    pos = _pos(db)
    assert (j1, extra) in pos
    assert (j2, extra) not in pos
    assert [t["id"] for t in db.list_job_local_tasks(j1)] == [extra]
    assert db.list_job_local_tasks(j2) == []
    # ワークフローの定義には現れない
    assert extra not in [t["id"] for t in db.list_workflow_tasks(ids["wf"])]
    assert extra in [t["id"] for t in db.list_workflow_tasks(ids["wf"], include_job_tasks=True)]


def test_the_job_task_list_shows_the_local_task_in_dependency_order(tmp_path):
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    t1, t2, t3 = ids["t"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_dependency(j1, t2, extra)
    db.add_job_local_dependency(j1, extra, t3)

    rows = db.list_job_tasks_with_overrides(j1)
    assert [r["workflow_task_id"] for r in rows] == [t1, t2, extra, t3]
    assert [bool(r["is_local"]) for r in rows] == [False, False, True, False]


def test_a_local_dependency_applies_only_to_its_job(tmp_path):
    """J1 だけ 実装→追加修正(5)→試験 になる。J2 の試験は実装の直後のまま。"""
    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    _t1, t2, t3 = ids["t"]
    before = _pos(db)
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_dependency(j1, t2, extra)
    db.add_job_local_dependency(j1, extra, t3)

    pos = _pos(db)
    assert pos[(j1, extra)][0] >= pos[(j1, t2)][1]
    assert pos[(j1, t3)][0] >= pos[(j1, extra)][1]
    assert pos[(j2, t3)] == before[(j2, t3)]
    # ワークフローの定義の依存には現れない
    assert all(d["successor_task_id"] != extra and d["predecessor_task_id"] != extra
               for d in db.list_task_dependencies(ids["wf"]))


def test_dependencies_between_shared_tasks_cannot_be_edited_from_a_job(tmp_path):
    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    t1, _t2, t3 = ids["t"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    with pytest.raises(ProjectDatabaseError):
        db.add_job_local_dependency(j1, t1, t3)  # 共有のタスク同士
    with pytest.raises(ProjectDatabaseError):
        db.add_job_local_dependency(j2, t1, extra)  # 他のジョブの固有タスク
    db.add_job_local_dependency(j1, t3, extra)
    with pytest.raises(ProjectDatabaseError):
        db.add_job_local_dependency(j1, extra, t1)  # 循環（設計→…→試験→追加修正→設計）


def test_local_task_names_are_unique_within_a_job_only(tmp_path):
    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_task(j2, "追加修正", ids["b"], 5)  # 別のジョブなら同じ名前でよい
    db.add_job_local_task(j1, "設計", ids["b"], 1)  # 共有のタスクと同じ名前もよい
    with pytest.raises(DuplicateNameError):
        db.add_job_local_task(j1, "追加修正", ids["b"], 2)
    # 共有のタスクの名前の一意性は従来どおり
    with pytest.raises(DuplicateNameError):
        db.add_workflow_task(ids["wf"], "実装", ids["a"], 1)


# -- 確定・変更案 -------------------------------------------------------------------


def test_adding_a_local_task_after_confirming_makes_only_that_job_a_draft(tmp_path):
    from gui.plan_confirmation import DRAFT, JOB_CONFIRMED, PlanState, job_plan_summary

    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    _t1, t2, t3 = ids["t"]
    _confirm(db)
    confirmed_before = _pos(db)

    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_dependency(j1, t2, extra)
    db.add_job_local_dependency(j1, extra, t3)
    state = PlanState(db)
    assert state.status == DRAFT
    summary = job_plan_summary(state)
    assert summary[j2][0] == JOB_CONFIRMED  # 同じワークフローの他のジョブは確定のまま
    assert not any(key[0] == j2 for key in state.changed)
    pos = _pos(db)
    for t in ids["t"]:
        assert pos[(j2, t)] == confirmed_before[(j2, t)]


def test_confirming_and_discarding_a_local_task_draft(tmp_path):
    from gui.plan_confirmation import CONFIRMED, PlanState

    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    _confirm(db)
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.discard_draft()
    assert db.list_job_local_tasks(j1) == []
    assert PlanState(db).status == CONFIRMED

    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    _confirm(db)
    assert PlanState(db).status == CONFIRMED
    assert (j1, extra) in {(r["job_id"], r["workflow_task_id"]) for r in db.list_confirmed_schedule()}


def test_confirming_only_the_selected_local_task_keeps_it_after_discard(tmp_path):
    """「選択した変更を確定」で固有タスクだけを確定すると、破棄用のスナップショットにも
    所有ジョブごと写り、その後の「変更を破棄」でも残る。"""
    from gui.plan_actions import confirm_selected
    from gui.plan_confirmation import PlanState, successor_map

    db, ids = _project(tmp_path)
    j1, j2 = ids["jobs"]
    _t1, t2, t3 = ids["t"]
    _confirm(db)
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_dependency(j1, t2, extra)
    db.update_job_task_override_fields(j2, t3, override_days=5)  # 別の変更（確定しない）

    df, _state = _compute(db)
    with patch("gui.plan_actions._now", return_value="2026-10-02T09:00:00"):
        confirm_selected(db, df, [(j1, extra)], successor_map(db))
    assert (j1, extra) not in PlanState(db).changed

    db.discard_draft()
    assert [t["id"] for t in db.list_job_local_tasks(j1)] == [extra]
    assert any(d["predecessor_task_id"] == t2 and d["successor_task_id"] == extra
               for d in db.list_job_task_dependencies(j1))
    assert (j2, t3) not in PlanState(db).changed  # 確定しなかった変更は破棄された


# -- 削除・複製・差し替え・Undo ------------------------------------------------------


def test_deleting_a_local_task_bridges_its_dependencies(tmp_path):
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    _t1, t2, t3 = ids["t"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    extra2 = db.add_job_local_task(j1, "追加確認", ids["b"], 1)
    db.add_job_local_dependency(j1, t2, extra)
    db.add_job_local_dependency(j1, extra, extra2)
    db.delete_job_local_task(j1, extra)
    deps = {(d["predecessor_task_id"], d["successor_task_id"]) for d in db.list_job_task_dependencies(j1)}
    assert (t2, extra2) in deps
    with pytest.raises(ProjectDatabaseError):
        db.delete_job_local_task(j1, t3)  # 共有のタスクは消せない


def test_undo_restores_a_deleted_local_task(tmp_path):
    from gui.undo_manager import UndoManager

    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    undo = UndoManager(
        db=db, capture_ui_state=lambda: None, restore_ui_state=lambda _s: None,
        apply_db_state=db.restore_state, schedule_after_capture=lambda fn: fn(),
    )
    db.undo_manager = undo
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.delete_job_local_task(j1, extra)
    assert db.list_job_local_tasks(j1) == []
    undo.undo()
    assert [t["id"] for t in db.list_job_local_tasks(j1)] == [extra]


def test_duplicating_a_job_copies_its_local_tasks(tmp_path):
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    _t1, t2, _t3 = ids["t"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.add_job_local_dependency(j1, t2, extra)
    db.update_job_task_override_fields(j1, extra, override_days=7)

    copy = db.duplicate_job(j1)
    copied = db.list_job_local_tasks(copy)
    assert [t["name"] for t in copied] == ["追加修正"]
    assert copied[0]["id"] != extra
    deps = {(d["predecessor_task_id"], d["successor_task_id"]) for d in db.list_job_task_dependencies(copy)}
    assert (t2, copied[0]["id"]) in deps
    row = next(r for r in db.list_job_tasks_with_overrides(copy) if r["workflow_task_id"] == copied[0]["id"])
    assert row["override_days"] == 7
    assert [t["id"] for t in db.list_job_local_tasks(j1)] == [extra]  # 元はそのまま


def test_changing_the_workflow_moves_local_tasks_and_drops_links_to_old_tasks(tmp_path):
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    _t1, t2, _t3 = ids["t"]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    extra2 = db.add_job_local_task(j1, "追加確認", ids["b"], 1)
    db.add_job_local_dependency(j1, t2, extra)
    db.add_job_local_dependency(j1, extra, extra2)
    wf2 = db.add_workflow("WF2")
    u1 = db.add_workflow_task(wf2, "準備", ids["a"], 2)

    db.update_job(j1, "J1", wf2, ids["ms"], 1, "")
    assert {t["id"] for t in db.list_job_tasks(j1)} == {u1, extra, extra2}
    deps = {(d["predecessor_task_id"], d["successor_task_id"]) for d in db.list_job_task_dependencies(j1)}
    assert deps == {(extra, extra2)}
    pos = _pos(db)
    assert (j1, extra) in pos and (j1, extra2) in pos


def test_deleting_a_job_deletes_its_local_tasks(tmp_path):
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    extra = db.add_job_local_task(j1, "追加修正", ids["b"], 5)
    db.delete_job(j1)
    assert extra not in [t["id"] for t in db.list_workflow_tasks(ids["wf"], include_job_tasks=True)]


def test_duplicating_a_workflow_does_not_copy_local_tasks(tmp_path):
    db, ids = _project(tmp_path)
    db.add_job_local_task(ids["jobs"][0], "追加修正", ids["b"], 5)
    copy = db.duplicate_workflow(ids["wf"])
    assert [t["name"] for t in db.list_workflow_tasks(copy, include_job_tasks=True)] == ["設計", "実装", "試験"]


# -- 旧形式からの移行 ---------------------------------------------------------------


def test_migrating_from_v19_keeps_task_ids_and_the_id_sequence(tmp_path):
    """v19 のファイル（UNIQUE(workflow_id, name) を持つ workflow_tasks）を開くと、
    id・参照・採番を保ったまま作り直され、固有タスクを足せるようになる。"""
    db, ids = _project(tmp_path)
    j1 = ids["jobs"][0]
    removed = db.add_workflow_task(ids["wf"], "消すタスク", ids["a"], 1)
    db.delete_workflow_task(removed)
    db.update_job_task_override_fields(j1, ids["t"][1], override_days=9)
    path = db.path
    db.save()
    db.close()

    # v19 の形へ戻す（owner_job_id 無し・UNIQUE(workflow_id, name)）
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.executescript(
        """
        DROP INDEX ux_workflow_tasks_shared;
        DROP INDEX ux_workflow_tasks_job;
        CREATE TABLE wt_old (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE RESTRICT,
            default_days INTEGER NOT NULL CHECK (default_days >= 1),
            UNIQUE(workflow_id, name)
        );
        INSERT INTO wt_old SELECT id, workflow_id, name, team_id, default_days FROM workflow_tasks;
        DROP TABLE workflow_tasks;
        ALTER TABLE wt_old RENAME TO workflow_tasks;
        UPDATE schema_meta SET value = '19' WHERE key = 'schema_version';
        """
    )
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'workflow_tasks'", (removed,))
    conn.commit()
    conn.close()

    db = ProjectDatabase.open_existing(path)
    assert [t["id"] for t in db.list_workflow_tasks(ids["wf"])] == ids["t"]
    row = next(r for r in db.list_job_tasks_with_overrides(j1) if r["workflow_task_id"] == ids["t"][1])
    assert row["override_days"] == 9  # 参照（上書き行）が残っている
    extra = db.add_job_local_task(j1, "設計", ids["b"], 2)
    assert extra > removed  # 削除したタスクの id を再利用しない
