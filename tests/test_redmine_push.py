"""送信の計画（redmine_sync/push.py）。"""

import pytest

from redmine_sync.merge import Action
from redmine_sync.push import CREATE, FOREIGN, MISSING, RELINK, UNCHANGED, UPDATE, base_after_push, plan

pytestmark = pytest.mark.core

PLAN_DAYS, PS_KEY, ORIGIN = 101, 102, 103
KW = {"plan_days_field": PLAN_DAYS, "ps_key_field": PS_KEY, "origin_field": ORIGIN, "origin": "me"}


def task(values=None, key="JOB_001:T_1"):
    v = {"subject": "J1 / 設計", "start_date": "2026-10-05", "due_date": "2026-10-07", "category_id": 11,
         "fixed_version_id": 21, "plan_days": 3}
    v.update(values or {})
    return {"kind": "task", "job_id": 1, "task_id": 1, "ps_key": key, "parent_key": "JOB_001", "values": v}


def issue(iid=7, values=None, ps_key="JOB_001:T_1", origin="me"):
    v = {"subject": "J1 / 設計", "start_date": "2026-10-05", "due_date": "2026-10-07"}
    v.update(values or {})
    i = {"id": iid, "subject": v["subject"], "start_date": v["start_date"], "due_date": v["due_date"],
         "category": {"id": v.get("category_id", 11)}, "fixed_version": {"id": v.get("fixed_version_id", 21)},
         "updated_on": "2026-10-01T00:00:00Z",
         "custom_fields": [{"id": PLAN_DAYS, "value": str(v.get("plan_days", 3))}, {"id": PS_KEY, "value": ps_key},
                           {"id": ORIGIN, "value": origin}]}
    return i


BASE = {"subject": "J1 / 設計", "start_date": "2026-10-05", "due_date": "2026-10-07", "category_id": "11",
        "fixed_version_id": "21", "plan_days": "3"}
LINK = {"JOB_001:T_1": {"link_id": 1, "issue_id": 7}}


def test_a_task_without_a_link_is_created():
    [item] = plan([task()], {}, {}, {}, **KW)
    assert item.action == CREATE and item.sendable
    assert item.push_fields["due_date"] == "2026-10-07" and item.parent_key == "JOB_001"


def test_an_existing_issue_with_the_same_ps_key_is_relinked_not_created():
    [item] = plan([task()], {}, {7: issue()}, {}, **KW)
    assert item.action == RELINK and item.issue_id == 7 and item.push_fields == {}


def test_only_fields_changed_in_the_app_are_sent():
    [item] = plan([task({"due_date": "2026-10-09", "plan_days": 5})], LINK, {7: issue()}, {1: BASE}, **KW)
    assert item.action == UPDATE
    assert item.push_fields == {"due_date": "2026-10-09", "plan_days": 5}


def test_fields_changed_in_redmine_are_not_overwritten():
    [item] = plan([task()], LINK, {7: issue(values={"due_date": "2026-10-12"})}, {1: BASE}, **KW)
    assert item.action == UNCHANGED and not item.sendable
    assert [(c.field, c.redmine) for c in item.remote_changed] == [("due_date", "2026-10-12")]


def test_both_sides_changed_is_a_conflict_and_not_sent():
    [item] = plan([task({"due_date": "2026-10-09"})], LINK, {7: issue(values={"due_date": "2026-10-12"})}, {1: BASE}, **KW)
    assert item.action == UNCHANGED
    assert [c.field for c in item.conflicts] == ["due_date"]


def test_missing_and_foreign_issues():
    [missing] = plan([task()], LINK, {}, {1: BASE}, **KW)
    assert missing.action == MISSING and not missing.sendable
    [foreign] = plan([task()], {}, {7: issue(origin="other")}, {}, **KW)
    assert foreign.action == FOREIGN and not foreign.sendable


def test_base_after_push_keeps_the_old_base_for_fields_changed_in_redmine():
    [item] = plan([task({"plan_days": 5})], LINK, {7: issue(values={"due_date": "2026-10-12"})}, {1: BASE}, **KW)
    assert item.push_fields == {"plan_days": 5}
    after = issue(values={"due_date": "2026-10-12", "plan_days": 5})
    b = base_after_push(item, after, PLAN_DAYS)
    assert b["plan_days"] == "5"
    assert b["due_date"] == "2026-10-07"  # 前の基準値のまま（次も「Redmine で変更あり」と分かる）
    assert [c.action for c in item.changes] == [Action.PROPOSE, Action.PUSH]


def test_version_due_dates_are_planned_without_touching_the_name():
    from redmine_sync.push import plan_versions

    app = [{"milestone_id": 1, "ps_key": "MS_1", "version_id": 21, "name": "M1", "values": {"due_date": "2026-11-30"}}]
    remote = {21: {"id": 21, "name": "リリース1（社内の呼び名）", "due_date": "2026-11-27", "updated_on": "x"}}
    links = {"MS_1": {"link_id": 5, "issue_id": 21}}
    [item] = plan_versions(app, links, remote, {5: {"due_date": "2026-11-27"}})
    assert item.action == UPDATE and item.push_fields == {"due_date": "2026-11-30"}
    # Redmine で期日を変えられていたら送らない
    [item] = plan_versions(app, links, {21: {**remote[21], "due_date": "2026-12-10"}}, {5: {"due_date": "2026-11-30"}})
    assert item.action == UNCHANGED and item.remote_changed
    [item] = plan_versions(app, links, {}, {})
    assert item.action == MISSING
