"""
プロジェクト分析タブの表示データ（旧デスクトップ版の tab_analysis.py の置き換え。docs/web_migration_plan.md P4）。

集計は `gui/summary_metrics.py` をそのまま使う（計算は旧デスクトップ版と同じ）。日程の結果はガントチャートと共有する
`ScheduleWorker` のものを読むだけで、このタブからは日程の計算を起こさない（結果が無ければ `request_schedule`
で頼む）。画面（`web/js/tab_analysis.js`）はグラフを SVG で描く。

1回の呼び出し（`analysis_view`）で、KPI・マイルストーン表・チーム別・ワークフロー別のすべてを返す。
グラフの系列は期間数ぶんしかなく小さいので、表の行を選ぶたびに呼び直さない。
マイルストーン表の内訳（全体／チーム別／ワークフロー別とその対象）と、ワークフロー別の粒度だけが
集計に関わる引数。
"""

import pandas as pd

from gui.summary_metrics import (
    GRANULARITY_DAY, GRANULARITY_MONTH, GRANULARITY_WEEK, active_task_counts_by_workflow, compute_all_teams_row,
    compute_all_workflows_row, compute_kpi, compute_milestone_breakdown_all, compute_milestone_cumulative_progress_pct,
    compute_milestone_rows, compute_team_summary_rows, compute_workflow_summary_rows, period_starts,
    weekly_capacity, weekly_concurrency_by_team, weekly_peak_breakdown_by_team,
)
from webapp.api import handler
from webapp.session import ApiError

BREAKDOWNS = ("all", "team", "workflow")
GRANULARITIES = (GRANULARITY_MONTH, GRANULARITY_WEEK, GRANULARITY_DAY)


def _plain(value):
    """JSON にできる値へ（pandas・numpy の数値を Python の数値にする。欠けた値は None）。"""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, pd.Timestamp):
        return _iso(value)
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, float) and value != value:
        return None
    return value


def _iso(ts):
    return None if ts is None or pd.isna(ts) else pd.Timestamp(ts).strftime("%Y-%m-%d")


def _kpi(result_df, project_start, milestones, task_status):
    kpi = compute_kpi(result_df, project_start, milestones, task_status)
    kpi["project_start"] = _iso(kpi["project_start"])
    kpi["plan_end"] = _iso(kpi["plan_end"])
    return kpi


def _milestone_table(result_df, display, milestones, task_status, breakdown, team_id, workflow_id):
    """マイルストーン別サマリー。最終終了日・スラック・超過・進捗・内訳は、内訳の対象で絞ったタスクで計算する。"""
    targets, selected, df = [], None, result_df
    if breakdown != "all":
        names = display["team_names"] if breakdown == "team" else display["workflow_names"]
        targets = [{"id": key, "name": name} for key, name in names.items()]
        wanted = team_id if breakdown == "team" else workflow_id
        selected = wanted if wanted in names else (targets[0]["id"] if targets else None)
        column = "Team_ID" if breakdown == "team" else "Workflow_ID"
        df = result_df.iloc[0:0] if selected is None else result_df[result_df[column] == selected]
    base = compute_milestone_rows(df, milestones)
    progress = compute_milestone_cumulative_progress_pct(df, milestones)
    parts = compute_milestone_breakdown_all(df, milestones, task_status)
    rows = [{
        "name": b["name"], "progress": round(p), "due": _iso(b["due_date"]), "last_end": _iso(b["last_end_date"]),
        "slack": b["slack_days"], "overrun": b["overrun_count"],
        "jobs": x["jobs"], "tasks": x["tasks"], "done": x["done"], "in_progress": x["in_progress"],
        "not_started": x["not_started"],
    } for b, p, x in zip(base, progress, parts)]
    return {"rows": rows, "targets": targets, "selected": selected, "empty_target": breakdown != "all" and df.empty}


def _team_summary(result_df, display):
    team_names, capacity = display["team_names"], display["team_capacity_schedule"]
    rows = [compute_all_teams_row(result_df)] + compute_team_summary_rows(result_df, team_names, capacity)
    out = {"rows": rows, "names": dict(team_names), "colors": dict(display["team_colors"]), "weeks": []}
    if result_df.empty:
        return out
    start, end = result_df["Start_Date"].min(), result_df["End_Date"].max()
    weeks = period_starts(start, end, GRANULARITY_WEEK)
    team_ids = list(team_names)
    breakdown, totals = weekly_peak_breakdown_by_team(result_df, team_ids, start, end)
    out.update({
        "weeks": [_iso(w) for w in weeks], "breakdown": breakdown, "totals": totals,
        "concurrency": weekly_concurrency_by_team(result_df, team_ids, start, end),
        "capacity": {t: weekly_capacity(capacity.get(t, []), weeks) for t in team_ids},
    })
    return out


def _workflow_summary(result_df, display, granularity):
    names = display["workflow_names"]
    rows = [compute_all_workflows_row(result_df)] + compute_workflow_summary_rows(result_df, names)
    out = {"rows": rows, "names": dict(names), "colors": dict(display["workflow_colors"]), "periods": []}
    if result_df.empty or not names:
        return out
    periods = period_starts(result_df["Start_Date"].min(), result_df["End_Date"].max(), granularity)
    series, totals = active_task_counts_by_workflow(result_df, list(names), periods, granularity)
    out.update({"periods": [_iso(p) for p in periods], "series": series, "totals": totals})
    return out


@handler("analysis_view")
def analysis_view(api, breakdown="all", team_id=None, workflow_id=None, granularity=GRANULARITY_WEEK):
    """プロジェクト分析の表示データ。日程が計算中・エラーなら、状態だけを返す。

    Returns: {"state": "fresh"|"pending"|"error"|"stale", "message", "kpi", "milestones", "markers",
              "teams", "workflows", "granularity"}"""
    if breakdown not in BREAKDOWNS or granularity not in GRANULARITIES:
        raise ApiError(f"unknown option: {breakdown}/{granularity}")
    db = api.session.require_open()
    worker = api.worker
    worker.ensure_fresh()
    status = worker.status()
    result = {"state": status["state"], "message": status["message"]}
    if status["state"] != "fresh":
        return result
    df, display = worker.result_df, worker.display
    milestones = [(mid, name, due) for mid, name, due in display["milestone_markers"] if mid != "PROJECT_START"]
    start = db.get_project()["start_date"]
    start_ts = pd.Timestamp(start) if start else None
    task_status = display["task_status"]
    # KPI・チーム別は内訳・粒度によらず、ワークフロー別は粒度ごとに決まる。同じ日程の結果のあいだは使い回す
    # （内訳・粒度を切り替えるたびに、大きなプロジェクトで1秒近い集計をやり直さないため）
    cache = _analysis_cache(api, df, display, start_ts)
    if "kpi" not in cache:
        cache["kpi"] = _plain(_kpi(df, start_ts, milestones, task_status))
        cache["teams"] = _plain(_team_summary(df, display))
    workflows = cache["workflows"].get(granularity)
    if workflows is None:
        workflows = cache["workflows"][granularity] = _plain(_workflow_summary(df, display, granularity))
    result.update(_plain({
        "granularity": granularity,
        "milestones": _milestone_table(df, display, milestones, task_status, breakdown, team_id, workflow_id),
        "markers": [{"name": name, "date": _iso(due)} for _mid, name, due in milestones],
        "project_start": _iso(start_ts),
    }))
    result.update({"kpi": cache["kpi"], "teams": cache["teams"], "workflows": workflows})
    return result


def _analysis_cache(api, df, display, start_ts):
    """日程の結果（df・display）と開発開始日が同じあいだ使う集計の入れ物。計算し直すと df は別の物に
    置き換わるので、物そのもの（is）で見分ける。"""
    cache = getattr(api, "_analysis_cache", None)
    if cache is None or cache["df"] is not df or cache["display"] is not display or cache["start"] != start_ts:
        cache = {"df": df, "display": display, "start": start_ts, "workflows": {}}
        api._analysis_cache = cache
    return cache
