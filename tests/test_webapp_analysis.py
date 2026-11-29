"""プロジェクト分析の表示データ（webapp/analysis.py）のテスト。集計そのものは gui/summary_metrics.py のテストが見る。"""

import json
import time

import pytest

from test_webapp_gantt import api, gantt  # noqa: F401 - fixture を使う
from test_webapp_jobs import ok

pytestmark = pytest.mark.webapi


def view(api, *args):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        result = ok(api.call("analysis_view", list(args)))
        if result["state"] != "pending":
            json.dumps(result)  # 画面へ送れる形（numpy の数値が混ざっていない）
            return result
        time.sleep(0.05)
    raise AssertionError("計算が終わりません")


def test_the_kpi_tiles_the_milestone_table_and_the_two_summaries_come_in_one_call(gantt):
    r = view(gantt.api)
    assert r["state"] == "fresh"
    k = r["kpi"]
    assert (k["jobs"], k["tasks"]) == (3, 7) and k["project_start"] == "2026-01-05" and k["plan_end"] > k["project_start"]
    assert k["done"] + k["in_progress"] + k["not_started"] == 7
    assert [m["name"] for m in r["milestones"]["rows"]] == ["M1", "M2"]
    assert r["milestones"]["rows"][-1]["progress"] == 100  # 最後のマイルストーンで必ず100%
    assert [m["name"] for m in r["markers"]] == ["M1", "M2"]
    t = r["teams"]
    assert t["rows"][0]["team_id"] is None and len(t["rows"]) == 3  # 全チーム行＋2チーム
    n = len(t["weeks"])
    assert n > 0 and len(t["totals"]) == n and all(len(v) == n for v in t["breakdown"].values())
    # 積み上げの合計は、どの週も内訳の和（KPIのピークとも一致する）
    assert all(sum(t["breakdown"][x][i] for x in t["breakdown"]) == t["totals"][i] for i in range(n))
    assert max(t["totals"]) == k["peak"]
    w = r["workflows"]
    assert w["rows"][0]["workflow_id"] is None and len(w["rows"]) == 3
    assert len(w["periods"]) == len(w["totals"]) and set(w["series"]) == set(w["names"])


def test_the_milestone_breakdown_follows_the_chosen_team_and_workflow(gantt):
    all_rows = view(gantt.api)["milestones"]
    assert all_rows["targets"] == [] and all_rows["selected"] is None
    team = view(gantt.api, "team")["milestones"]
    assert len(team["targets"]) == 2 and team["selected"] == team["targets"][0]["id"]
    second = team["targets"][1]["id"]
    other = view(gantt.api, "team", second)["milestones"]
    assert other["selected"] == second
    # 絞った分だけタスクが減る（全体より多くはならない）
    assert sum(r["tasks"] for r in other["rows"]) < sum(r["tasks"] for r in all_rows["rows"])
    wf = view(gantt.api, "workflow")["milestones"]
    assert wf["selected"] == wf["targets"][0]["id"] and not wf["empty_target"]
    # 存在しない対象は先頭に戻す
    assert view(gantt.api, "team", "NOPE")["milestones"]["selected"] == team["targets"][0]["id"]


def test_the_workflow_summary_follows_the_granularity(gantt):
    week = view(gantt.api, "all", None, None, "week")["workflows"]
    day = view(gantt.api, "all", None, None, "day")["workflows"]
    month = view(gantt.api, "all", None, None, "month")["workflows"]
    assert len(day["periods"]) > len(week["periods"]) > len(month["periods"]) >= 1
    assert day["periods"][1] > day["periods"][0]


def test_a_failed_calculation_or_an_unknown_option_is_reported_without_data(gantt, api):
    err = api.call("analysis_view", ["bogus"])
    assert "bogus" in err["error"]
    # 結果が無い間は状態だけを返す
    r = ok(api.call("analysis_view", []))
    assert r["state"] in ("pending", "fresh") and (r["state"] == "fresh" or "kpi" not in r)


def test_the_cached_summaries_are_recomputed_after_the_schedule_changes(gantt):
    # KPI・チーム別・ワークフロー別は、同じ日程の結果のあいだ使い回す。内容を変えたら、古い集計を返さない
    before = view(gantt.api, "all", None, None, "month")
    assert view(gantt.api, "team")["kpi"] == before["kpi"]  # 内訳を変えても同じ集計
    ok(gantt.api.call("add_job"))
    after = view(gantt.api, "all", None, None, "month")
    assert after["kpi"]["jobs"] == before["kpi"]["jobs"] + 1
    assert after["kpi"]["tasks"] > before["kpi"]["tasks"]
    tasks = lambda r: r["teams"]["rows"][0]["tasks"]  # noqa: E731 - 全チーム行のタスク件数
    assert tasks(after) == after["kpi"]["tasks"] > tasks(before)
    assert sum(after["workflows"]["totals"]) > sum(before["workflows"]["totals"])
