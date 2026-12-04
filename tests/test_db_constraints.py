"""スキーマ v24 の制約（gui/db_schema.py）。作り直しで足した制約が、アプリを介さない書き込みでも守られること。"""

import sqlite3

import pytest

from gui.db import ProjectDatabase, ProjectDatabaseError

pytestmark = pytest.mark.core


@pytest.fixture
def db(tmp_path):
    d = ProjectDatabase.create_new(str(tmp_path / "p.pschedule"))
    d.set_project("P", "2026-10-05")
    yield d
    d.close()


def _job(db):
    team = db.add_team("設計", 1)
    wf = db.add_workflow("WF")
    task = db.add_workflow_task(wf, "設計", team, 3)
    ms = db.add_milestone("M1", "2026-12-01")
    return db.add_job("J1", wf, ms, 1), task, ms


def test_common_holidays_are_unique_in_the_schema(db):
    db.add_holiday("2026-10-12")
    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute("INSERT INTO holidays(date, team_id, note) VALUES ('2026-10-12', NULL, '')")


def test_progress_keeps_status_and_dates_consistent(db):
    job, task, _ = _job(db)
    with pytest.raises(sqlite3.IntegrityError):  # 状態の値
        db._conn.execute("INSERT INTO task_progress(job_id, workflow_task_id, status) VALUES (?, ?, 'paused')",
                         (job, task))
    with pytest.raises(sqlite3.IntegrityError):  # 日付は全部あるか全部無いか
        db._conn.execute("INSERT INTO task_progress(job_id, workflow_task_id, status, start_date) "
                         "VALUES (?, ?, 'done', '2026-10-05')", (job, task))
    with pytest.raises(sqlite3.IntegrityError):  # 終了は開始より後
        db._conn.execute("INSERT INTO task_progress VALUES (?, ?, 'done', '2026-10-05', '2026-10-05', 1, NULL)",
                         (job, task))


def test_status_without_a_schedule_keeps_only_the_status(db):
    """表示中の日程も確定行も無いときは、状態だけを持ち、実績は無い（日付は NULL）。"""
    job, task, _ = _job(db)
    db.update_job_task_override_fields(job, task, status="in_progress")
    assert db.list_task_facts() == []
    db.update_task_fact(job, task, "2026-10-06")
    assert [(f["start_date"], f["end_date"]) for f in db.list_task_facts()] == [("2026-10-06", "2026-10-07")]
    db.update_job_task_override_fields(job, task, status=None)
    assert db._conn.execute("SELECT COUNT(*) FROM task_progress").fetchone()[0] == 0


def test_stable_keys_are_set_and_unique(db):
    job, _, _ = _job(db)
    copy = db.duplicate_job(job)
    keys = {j["id"]: j["stable_key"] for j in db.list_jobs()}
    assert keys[job] == f"JOB_{job:03d}" and keys[copy] == f"JOB_{copy:03d}"
    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute("UPDATE jobs SET stable_key = ? WHERE id = ?", (keys[job], copy))


def test_version_mapping_lives_in_the_links(db):
    _, _, ms = _job(db)
    ms2 = db.add_milestone("M2", "2026-12-20")
    db.set_redmine_config("https://r", "p1", 1, {"statuses": {"1": "not_started"}, "teams": {"999": 11},
                                                 "milestones": {str(ms): 21, str(ms2): None}})
    config = db.get_redmine_config()
    assert config["mapping"]["milestones"] == {str(ms): 21}
    assert config["mapping"]["teams"] == {}  # 無いチームの対応は返さない
    assert "milestones" not in db._conn.execute("SELECT mapping_json FROM redmine_config").fetchone()[0]
    [link] = db.list_redmine_links()
    assert (link["local_kind"], link["milestone_id"], link["issue_id"]) == ("version", ms, 21)

    # 同じ対応のまま保存し直しても、基準値は残る。対応先を変えたら前の結び付きと基準値を消す
    db.record_redmine_link("version", None, None, 21, "t", {"due_date": "2026-11-30"}, "now", milestone_id=ms)
    db.set_redmine_config("https://r", "p1", 1, {"milestones": {str(ms): 21}})
    assert db.redmine_sync_base() == {link["id"]: {"due_date": "2026-11-30"}}
    db.set_redmine_config("https://r", "p1", 1, {"milestones": {str(ms): 22}})
    assert [(l["milestone_id"], l["issue_id"]) for l in db.list_redmine_links()] == [(ms, 22)]
    assert db.redmine_sync_base() == {}

    with pytest.raises(ProjectDatabaseError, match="2つ以上"):
        db.set_redmine_config("https://r", "p1", 1, {"milestones": {str(ms): 22, str(ms2): 22}})
