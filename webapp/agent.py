"""
AI エージェント・スクリプト向けの HTTP API（`/api/agent/…`。使い方は docs/api.md）。

画面向けの呼び出し口（`webapp/api.py` の `call`）は、画面が描くための形（ID・位置で渡す引数・描画用の
大きなデータ）なので、エージェントには使いにくい。ここでは次の決まりで、小さく読みやすい応答を返す。

- ジョブ・チーム・マイルストーン・タスクは**名前**で指す（ジョブは `stable_key`（`JOB_012` の形）でもよい）
- 日付は `2026-09-24` の形。タスクの日程は開始日（`start`）と最後の日（`last_day`、その日を含む）で返す
- 試算（`simulate`）はプロジェクトの複製の上で計算して捨てるので、開いているプロジェクト・Undo の履歴・
  画面には何も残らない
- 書き込み（`edit`）は試算と同じ形の変更を開いているプロジェクトに書く。1回の呼び出しを1回の Undo に
  まとめ（画面の Ctrl+Z で戻せる）、先に複製で確かめて半端に書かない。保存・確定・Redmine への送信は
  出さない（人が画面で行う）
- 変更には、既にあるものを変える種類のほかに、チーム・マイルストーン・ワークフロー・ジョブを作る種類も
  ある（資料から計画を組み立てるため）。作りかけで日程を計算できないときも、書き込みは行い、理由を返す

DB に触れる処理は `Api.run_on_db` で DB のスレッドへ渡し、日程の計算を待つあいだ・試算の計算は
HTTP のスレッドで行う（画面の操作を止めない）。日程の結果（DataFrame）は計算役（`ScheduleWorker`）が
作り直すたびに別の物に置き換わり、中身は書き換えないので、HTTP のスレッドから読んでよい。
"""

import json
import os
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app_version import APP_VERSION
from gui.db import ProjectDatabase, ProjectDatabaseError, parse_tags
from gui.gantt_edit import format_entity_id, parse_entity_id
from gui.gantt_generator import (
    build_display, build_frames, build_plan, compute_schedule_from_frames, compute_schedule_with_plan,
    validate_for_generation,
)
from gui.plan_confirmation import PlanState
from webapp.workflows import would_create_cycle
from gui.summary_metrics import (
    GRANULARITY_WEEK, compute_kpi, compute_milestone_rows, compute_team_summary_rows, period_starts,
    weekly_capacity, weekly_concurrency_by_team,
)
from i18n import tr
from project_scheduler import SchedulingError
from webapp.session import ApiError

SERVER_FILE_NAME = ".projectscheduler_server.json"
TABS = ("basic", "workflows", "jobs", "gantt", "analysis")  # 画面のタブの並び（web/js/ui.js）
SCHEDULE_TIMEOUT = 120.0  # 日程の計算を待つ上限（秒）
DEFAULT_LIMIT = 50
MAX_LIMIT = 1000

CODE_NOT_FOUND = "not_found"
CODE_BAD_REQUEST = "bad_request"
CODE_SCHEDULE = "schedule_unavailable"
CODE_CONFLICT = "conflict"

# 試算で使える変更の種類と、その引数（docs/api.md の「試算」）
CHANGE_TYPES = {
    "team_lines": ["team", "lines", "from?"],
    "job_priority": ["job", "priority"],
    "task_days": ["job", "task", "days"],
    "task_team": ["job", "task", "team"],
    "task_active": ["job", "task", "active"],
    "start_pin": ["job", "task", "date"],
    "holiday": ["date", "team?"],
    "milestone_due": ["milestone", "date"],
    "distribution_ratio": ["value"],
    "task_milestone": ["job", "task", "milestone"],
    # 計画を作る（資料から計画を組み立てるとき。docs/api.md の「計画を作る」）
    "project": ["name?", "start_date?"],
    "team_add": ["name", "lines?"],
    "milestone_add": ["name", "date", "note?"],
    "workflow_add": ["name", "tasks?", "dependencies?"],
    "workflow_task_add": ["workflow", "name", "team", "days"],
    "workflow_dependency_add": ["workflow", "from", "to", "dep_type?", "lag?"],
    "job_add": ["name", "workflow", "milestone?", "priority?", "tags?"],
    "job_dependency_add": ["job", "task", "depends_on_job", "depends_on_task"],
}

_ROUTES = {}


def route(method, path):
    def register(fn):
        _ROUTES[(method, path)] = fn
        return fn
    return register


def route_names():
    return sorted(f"{m} {p}" for m, p in _ROUTES)


def handle(api, method, path, params):
    """HTTP の1回の呼び出し。(状態コード, JSON にする辞書) を返す。"""
    fn = _ROUTES.get((method, path))
    if fn is None:
        known = [p for m, p in _ROUTES if p == path]
        status = 405 if known else 404
        return status, {"error": f"unknown agent api: {method} {path}", "code": "unknown_api"}
    try:
        return 200, _plain(fn(api, params or {}))
    except ApiError as e:
        body = {"error": str(e), "code": e.code}
        if e.data is not None:
            body["data"] = _plain(e.data)
        return {CODE_NOT_FOUND: 404, CODE_CONFLICT: 409}.get(e.code, 400), body
    except Exception as e:  # noqa: BLE001 - エージェントへ理由を返すため
        return 500, {"error": str(e) or e.__class__.__name__, "code": "error"}


# -- サーバーの居場所のファイル ---------------------------------------------------------------------

def server_file_path(home=None):
    return Path(home or Path.home()) / SERVER_FILE_NAME


def write_server_file(server, mode, home=None):
    """起動中のサーバーの居場所と合言葉を書き出す（エージェントがポートと合言葉を探すため）。
    合言葉が入るので、本人だけが読めるように作る（Windows ではホームフォルダの権限に従う）。"""
    path = server_file_path(home)
    data = {
        "app": "projectscheduler", "version": APP_VERSION, "mode": mode,
        "url": server.url, "api": server.url + "api/agent/", "token": server.token,
        "pid": os.getpid(), "started_at": time.time(),
    }
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
    return path


def remove_server_file(home=None):
    """自分が書いた居場所のファイルだけを消す（後から起動した別のアプリのものは残す）。"""
    path = server_file_path(home)
    try:
        if json.loads(path.read_text(encoding="utf-8")).get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


# -- 値の形 ---------------------------------------------------------------------------------------

def _plain(value):
    """JSON にできる値へ（pandas・numpy の値を Python の値にする。欠けた値は None）。"""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, (pd.Timestamp, date)):
        return _iso(value)
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        value = value.item()
    if isinstance(value, float) and value != value:
        return None
    return value


def _iso(ts):
    if ts is None or (not isinstance(ts, date) and pd.isna(ts)):
        return None
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def _last_day(end_exclusive):
    """計算結果の終了日（exclusive）→ 最後の日（その日を含む）。"""
    return None if end_exclusive is None or pd.isna(end_exclusive) else pd.Timestamp(end_exclusive) - timedelta(days=1)


def _limit(params):
    try:
        return max(1, min(int(params.get("limit") or DEFAULT_LIMIT), MAX_LIMIT))
    except (TypeError, ValueError):
        raise ApiError("limit: integer", CODE_BAD_REQUEST) from None


def _flag(params, name):
    return str(params.get(name, "")).lower() in ("1", "true", "yes", "on")


def _require(params, name):
    value = params.get(name)
    if value is None or value == "":
        raise ApiError(f"missing argument: {name}", CODE_BAD_REQUEST)
    return value


def _date_arg(value, name):
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ApiError(tr("{label} '{value}' が不正です（YYYY-MM-DD 形式で指定してください）",
                          label=name, value=value), CODE_BAD_REQUEST) from None


# -- 名前の表（DB のスレッドで作る） -----------------------------------------------------------------

class Catalog:
    """ジョブ・チーム・マイルストーン・ワークフローの名前と、計算結果の文字列ID（`JOB_012` など）の対応。"""

    def __init__(self, db):
        self.project = db.get_project()
        self.jobs = db.list_jobs()
        self.teams = db.list_teams()
        self.milestones = db.list_milestones()
        self.workflows = db.list_workflows()
        self.job_by_label = {format_entity_id("JOB", j["id"]): j for j in self.jobs}
        self.team_by_label = {format_entity_id("TEAM", t["id"]): t for t in self.teams}
        self.ms_by_label = {format_entity_id("MS", m["id"]): m for m in self.milestones}
        self.wf_by_label = {format_entity_id("WF", w["id"]): w for w in self.workflows}
        self.ms_by_id = {m["id"]: m for m in self.milestones}

    def find_job(self, text):
        text = str(text).strip()
        for j in self.jobs:
            if j["name"] == text or j["stable_key"] == text:
                return j
        raise _not_found(tr("ジョブが見つかりません"), text, [j["name"] for j in self.jobs])

    def find_team(self, text):
        return _find_named(self.teams, text, tr("チームが見つかりません"))

    def find_milestone(self, text):
        return _find_named(self.milestones, text, tr("マイルストーンが見つかりません"))

    def find_workflow(self, text):
        return _find_named(self.workflows, text, tr("ワークフローが見つかりません"))

    def team_name(self, label):
        team = self.team_by_label.get(label)
        return team["name"] if team else None

    def ms_name(self, label):
        ms = self.ms_by_label.get(label)
        return ms["name"] if ms else None


def _find_named(rows, text, message):
    text = str(text).strip()
    for r in rows:
        if r["name"] == text:
            return r
    raise _not_found(message, text, [r["name"] for r in rows])


def _not_found(message, text, names):
    """見つからなかったときの例外。名前の一部が合う候補を5つまで添える（エージェントが言い直せるように）。"""
    lowered = text.lower()
    hints = [n for n in names if lowered and (lowered in n.lower() or n.lower() in lowered)][:5]
    return ApiError(f"{message}: {text}", CODE_NOT_FOUND, {"candidates": hints} if hints else None)


def _find_task(db, job, text):
    text = str(text).strip()
    tasks = db.list_job_tasks_with_overrides(job["id"])
    for t in tasks:
        if t["task_name"] == text:
            return t
    raise _not_found(tr("タスクが見つかりません"), text, [t["task_name"] for t in tasks])


# -- 日程の結果 -----------------------------------------------------------------------------------

def _fresh_schedule(api):
    """最新の日程の結果 (result_df, display, catalog)。計算中なら済むまで待つ（DB のスレッドは止めない）。"""
    deadline = time.monotonic() + SCHEDULE_TIMEOUT
    while True:
        def kick():
            api.session.require_open()
            api.worker.ensure_fresh()
            return api.worker.status()
        status = api.run_on_db(kick)
        while status["state"] == "pending" and time.monotonic() < deadline:
            time.sleep(0.05)
            status = api.worker.status()
        if status["state"] == "error":
            raise ApiError(status["message"], CODE_SCHEDULE)
        if status["state"] == "pending":
            raise ApiError(tr("計算中"), CODE_SCHEDULE)

        def read():
            worker = api.worker
            if not worker.is_fresh():
                return None  # 待つあいだに画面で編集された。もう一度計算を待つ
            return worker.result_df, worker.display, Catalog(api.session.db)
        got = api.run_on_db(read)
        if got is not None:
            return got
        if time.monotonic() >= deadline:
            raise ApiError(tr("計算中"), CODE_SCHEDULE)


def _milestone_list(display):
    return [(mid, name, due) for mid, name, due in display["milestone_markers"] if mid != "PROJECT_START"]


def _milestone_rows(df, display):
    return [{
        "name": r["name"], "due": r["due_date"], "last_day": _last_day(r["last_end_date"]),
        "slack_days": r["slack_days"], "on_time": r["on_time"], "overrun_tasks": r["overrun_count"],
    } for r in compute_milestone_rows(df, _milestone_list(display))]


def _kpi(df, display, catalog):
    start = catalog.project["start_date"]
    kpi = compute_kpi(df, pd.Timestamp(start) if start else None, _milestone_list(display), display["task_status"])
    return {
        "jobs": kpi["jobs"], "tasks": kpi["tasks"], "plan_last_day": _last_day(kpi["plan_end"]),
        "last_milestone_slack_days": kpi["milestone_margin_days"],
        "done": kpi["done"], "in_progress": kpi["in_progress"], "not_started": kpi["not_started"],
        "peak_concurrency": kpi["peak"], "peak_month": kpi["peak_month"],
        "overrun_tasks": kpi["overrun_tasks"], "overrun_jobs": kpi["overrun_jobs"],
        "max_overrun_days": kpi["max_overrun_days"], "start_pin_violations": kpi["start_pin_violations"],
    }


def _job_summaries(df, display, catalog):
    """ジョブごとの要約 {JOB_xxx: {...}}。"""
    if df.empty:
        return {}
    counts = {}
    for (job_label, _task), value in display["task_status"].items():
        counts.setdefault(job_label, {"done": 0, "in_progress": 0})
        if value in ("done", "in_progress"):
            counts[job_label][value] += 1
    grouped = df.groupby("Job_ID").agg(
        start=("Start_Date", "min"), end=("End_Date", "max"), tasks=("Task_ID", "size"),
        max_overrun=("Deadline_Overrun_Days", "max"),
        overrun_tasks=("Deadline_Overrun_Days", lambda s: int((s > 0).sum())))
    out = {}
    for label, row in grouped.iterrows():
        job = catalog.job_by_label.get(label)
        if job is None:
            continue
        ms = catalog.ms_by_id.get(job["default_milestone_id"])
        due = pd.Timestamp(ms["end_date"]) if ms and ms["end_date"] else None
        progress = counts.get(label, {"done": 0, "in_progress": 0})
        out[label] = {
            "name": job["name"], "key": job["stable_key"], "workflow": job["workflow_name"],
            "milestone": job["milestone_name"], "due": due, "priority": job["priority"],
            "tags": parse_tags(job["tags"]), "tasks": int(row["tasks"]), "done": progress["done"], "in_progress": progress["in_progress"],
            "start": row["start"], "last_day": _last_day(row["end"]),
            # 画面のマイルストーン表の「スラック」と同じ数え方（締切 − 終了日（exclusive））。負なら締切を超える
            "slack_days": (due - row["end"]).days if due is not None else None,
            "overrun_tasks": int(row["overrun_tasks"]), "max_overrun_days": int(row["max_overrun"]),
        }
    return out


def _task_rows(df, display, catalog, limit):
    status = display["task_status"]
    rows = []
    for r in df.sort_values(["Start_Date", "Job_Name", "Task_Name"]).head(limit).itertuples(index=False):
        job = catalog.job_by_label.get(r.Job_ID)
        rows.append({
            "job": job["name"] if job else r.Job_Name, "task": r.Task_Name, "team": catalog.team_name(r.Team_ID),
            "milestone": catalog.ms_name(r.Milestone_ID), "start": r.Start_Date, "last_day": _last_day(r.End_Date),
            "status": status.get((r.Job_ID, r.Task_ID), "not_started"),
            "overrun_days": int(r.Deadline_Overrun_Days), "pushed_by_capacity": bool(r.Resource_Adjusted),
            "pin_violation": r.Constraint_Violation or None,
        })
    return rows


# -- 読み取り ---------------------------------------------------------------------------------------

@route("GET", "info")
def info(api, params):
    """今の状態。最初に1回呼ぶ。名前の一覧と、試算で使える変更の種類も返す。"""
    def read():
        state = api.app_state()
        result = {
            "app": "projectscheduler", "version": APP_VERSION, "pid": os.getpid(),
            "project": state["project"], "schedule": state["schedule"], "plan": state["plan_band"],
            "routes": route_names(), "change_types": CHANGE_TYPES,
        }
        if api.session.is_open:
            cat = Catalog(api.session.db)
            tags = sorted({t for j in cat.jobs for t in parse_tags(j["tags"])})
            result.update({
                "project_name": cat.project["project_name"], "start_date": cat.project["start_date"],
                "distribution_ratio": cat.project["distribution_ratio"],
                "counts": {"jobs": len(cat.jobs), "teams": len(cat.teams), "milestones": len(cat.milestones),
                           "workflows": len(cat.workflows)},
                "teams": [t["name"] for t in cat.teams],
                "milestones": [{"name": m["name"], "due": m["end_date"]} for m in cat.milestones],
                "workflows": [w["name"] for w in cat.workflows],
                "tags_in_use": tags,
            })
        return result
    return api.run_on_db(read)


@route("GET", "summary")
def summary(api, params):
    """全体の要約: KPI とマイルストーンごとの見通し。"""
    df, display, cat = _fresh_schedule(api)
    return {"kpi": _kpi(df, display, cat), "milestones": _milestone_rows(df, display)}


@route("GET", "milestones")
def milestones(api, params):
    df, display, _cat = _fresh_schedule(api)
    return {"milestones": _milestone_rows(df, display)}


@route("GET", "jobs")
def jobs(api, params):
    """ジョブの一覧。q（名前・キーの一部）・tag・milestone・workflow・late（締切を超えるものだけ）で絞る。
    sort は name（既定）・last_day・slack・priority。"""
    df, display, cat = _fresh_schedule(api)
    rows = list(_job_summaries(df, display, cat).values())
    q = str(params.get("q") or "").strip().lower()
    if q:
        rows = [r for r in rows if q in r["name"].lower() or q in r["key"].lower()]
    if params.get("tag"):
        rows = [r for r in rows if params["tag"] in r["tags"]]
    if params.get("milestone"):
        rows = [r for r in rows if r["milestone"] == params["milestone"]]
    if params.get("workflow"):
        rows = [r for r in rows if r["workflow"] == params["workflow"]]
    if _flag(params, "late"):
        rows = [r for r in rows if r["overrun_tasks"] > 0]
    sort = params.get("sort") or "name"
    keys = {
        "name": lambda r: r["name"],
        "last_day": lambda r: r["last_day"],
        "slack": lambda r: (r["slack_days"] is None, r["slack_days"] if r["slack_days"] is not None else 0),
        "priority": lambda r: (r["priority"] is None, r["priority"] or 0),
    }
    if sort not in keys:
        raise ApiError(f"sort: {', '.join(keys)}", CODE_BAD_REQUEST)
    rows.sort(key=keys[sort])
    limit = _limit(params)
    return {"total": len(rows), "jobs": rows[:limit]}


@route("GET", "job")
def job(api, params):
    """1つのジョブの詳細と、タスクごとの日程。job は名前か stable_key。"""
    text = _require(params, "job")
    df, display, cat = _fresh_schedule(api)
    found = cat.find_job(text)
    label = format_entity_id("JOB", found["id"])
    detail = _job_summaries(df, display, cat).get(label) or {
        "name": found["name"], "key": found["stable_key"], "workflow": found["workflow_name"],
        "milestone": found["milestone_name"], "priority": found["priority"], "tags": parse_tags(found["tags"]),
        "tasks": 0}
    def read():
        db = api.session.db
        deps = [{"task": d["task_name"], "depends_on_job": d["depends_on_job_name"],
                 "depends_on_task": d["depends_on_task_name"]}
                for d in db.list_external_dependencies(found["id"]) if d["is_active"]]
        return db.list_job_tasks_with_overrides(found["id"]), deps
    overrides, depends_on = api.run_on_db(read)
    inactive = [t["task_name"] for t in overrides if t["is_active"] is not None and not t["is_active"]]
    pins = {t["task_name"]: t["start_pin_date"] for t in overrides if t["start_pin_date"]}
    tasks = _task_rows(df[df["Job_ID"] == label], display, cat, MAX_LIMIT)
    for t in tasks:
        t["start_pin"] = pins.get(t["task"])
    return {**detail, "task_list": tasks, "inactive_tasks": inactive, "depends_on": depends_on}


@route("GET", "workflows")
def workflows(api, params):
    """ワークフローの一覧: タスク（担当チーム・既定の日数）と、タスクの依存。workflow で1つに絞る。
    ジョブを作るときに、どのワークフローを使うか・タスクの名前を調べるのに使う。"""
    def read():
        db = api.session.require_open()
        cat = Catalog(db)
        wanted = [cat.find_workflow(params["workflow"])] if params.get("workflow") else cat.workflows
        used = {}
        for j in cat.jobs:
            used[j["workflow_id"]] = used.get(j["workflow_id"], 0) + 1
        out = []
        for w in wanted:
            tasks = db.list_workflow_tasks(w["id"])
            names = {t["id"]: t["name"] for t in tasks}
            out.append({
                "name": w["name"], "jobs": used.get(w["id"], 0),
                "tasks": [{"name": t["name"], "team": t["team_name"], "days": t["default_days"]} for t in tasks],
                "dependencies": [{"from": names[d["predecessor_task_id"]], "to": names[d["successor_task_id"]],
                                  "dep_type": d["dep_type"], "lag": d["lag_days"]}
                                 for d in db.list_task_dependencies(w["id"])],
            })
        return {"workflows": out, "note": "dependency: 'to' starts after 'from' ends (FS) or starts (SS), plus lag business days"}
    return api.run_on_db(read)


@route("GET", "tasks")
def tasks(api, params):
    """タスクの日程。job・team・milestone・from・to（この期間にかかるもの）・late で絞る。開始日の順。"""
    df, display, cat = _fresh_schedule(api)
    if params.get("job"):
        df = df[df["Job_ID"] == format_entity_id("JOB", cat.find_job(params["job"])["id"])]
    if params.get("team"):
        df = df[df["Team_ID"] == format_entity_id("TEAM", cat.find_team(params["team"])["id"])]
    if params.get("milestone"):
        df = df[df["Milestone_ID"] == format_entity_id("MS", cat.find_milestone(params["milestone"])["id"])]
    if params.get("from"):
        df = df[df["End_Date"] > pd.Timestamp(_date_arg(params["from"], "from"))]
    if params.get("to"):
        df = df[df["Start_Date"] <= pd.Timestamp(_date_arg(params["to"], "to"))]
    if _flag(params, "late"):
        df = df[df["Deadline_Overrun_Days"] > 0]
    limit = _limit(params)
    return {"total": len(df), "tasks": _task_rows(df, display, cat, limit)}


@route("GET", "teams")
def teams(api, params):
    """チームの一覧: ライン数（期間の途中の変更も）・タスク数・同時に走る最大数（ピーク）・押し出された件数。"""
    df, display, cat = _fresh_schedule(api)

    def changes():
        db = api.session.db
        return {t["id"]: db.list_team_capacity_changes(t["id"]) for t in cat.teams}
    capacity_changes = api.run_on_db(changes)
    summary_rows = {r["team_id"]: r for r in compute_team_summary_rows(
        df, display["team_names"], display["team_capacity_schedule"])}
    out = []
    for t in cat.teams:
        row = summary_rows.get(format_entity_id("TEAM", t["id"]), {})
        out.append({
            "name": t["name"], "lines": t["max_lines"],
            "line_changes": [{"from": c["start_date"], "lines": c["lines"]} for c in capacity_changes[t["id"]]],
            "tasks": row.get("tasks", 0), "peak": row.get("peak", 0), "peak_month": row.get("peak_month"),
            "pushed_by_capacity": row.get("resource_adjusted", 0), "overrun_tasks": row.get("overrun", 0),
        })
    return {"teams": out, "note": "lines: null = no limit, 0 = not working"}


@route("GET", "load")
def load(api, params):
    """チームの週ごとの負荷: 週の中で同時に走るタスクの最大数（load）と、その週のライン数（capacity）。
    team で1チームに絞る。from・to で期間を絞る。over=1 で、ライン数に達している週だけ。"""
    df, display, cat = _fresh_schedule(api)
    teams_wanted = [cat.find_team(params["team"])] if params.get("team") else cat.teams
    if df.empty:
        return {"weeks": [], "teams": []}
    start, end = df["Start_Date"].min(), df["End_Date"].max()
    weeks = period_starts(start, end, GRANULARITY_WEEK)
    labels = [format_entity_id("TEAM", t["id"]) for t in teams_wanted]
    concurrency = weekly_concurrency_by_team(df, labels, start, end)
    capacity_schedule = display["team_capacity_schedule"]
    lo = pd.Timestamp(_date_arg(params["from"], "from")) if params.get("from") else None
    hi = pd.Timestamp(_date_arg(params["to"], "to")) if params.get("to") else None
    over_only = _flag(params, "over")
    out = []
    for team, label in zip(teams_wanted, labels):
        caps = weekly_capacity(capacity_schedule.get(label, []), weeks)
        rows = []
        for week, value, cap in zip(weeks, concurrency[label], caps):
            if (lo is not None and week + timedelta(days=6) < lo) or (hi is not None and week > hi):
                continue
            if over_only and (cap is None or value < cap):
                continue
            rows.append({"week": week, "load": int(value), "capacity": cap})
        out.append({"team": team["name"], "weeks": rows})
    return {"granularity": "week (Monday start)", "teams": out}


@route("GET", "ui")
def ui(api, params):
    """画面で今選んでいるもの（画面が最後に API を呼んだときの状態）。"""
    def read():
        state = api.bridge.current
        if not state or not api.session.is_open:
            return {"connected": state is not None, "project_open": api.session.is_open}
        cat = Catalog(api.session.db)
        tab = state.get("tab")
        jobs_state = state.get("jobs") or {}
        selected_job = next((j for j in cat.jobs if j["id"] == jobs_state.get("selected")), None)
        tasks_selected = []
        for key in (state.get("gantt") or {}).get("selected") or []:
            try:
                job_label, task_label = key
                job_row = cat.job_by_label.get(job_label)
                task_id = parse_entity_id(task_label)
            except (TypeError, ValueError, IndexError):
                continue
            if job_row is None:
                continue
            name = next((t["task_name"] for t in api.session.db.list_job_tasks_with_overrides(job_row["id"])
                         if t["workflow_task_id"] == task_id), None)
            tasks_selected.append({"job": job_row["name"], "task": name})
        return {
            "connected": True, "project_open": True,
            "tab": TABS[tab] if isinstance(tab, int) and 0 <= tab < len(TABS) else None,
            "selected_job": selected_job["name"] if selected_job else None,
            "selected_tasks": tasks_selected,
        }
    return api.run_on_db(read)


# -- 試算 ------------------------------------------------------------------------------------------

def _sandbox_copy(db):
    """開いているプロジェクトの複製（メモリ上）。Undo・未保存・画面とは関係しない。"""
    copy = ProjectDatabase(None)
    copy._conn.deserialize(db.serialize_state())
    copy._conn.execute("PRAGMA foreign_keys = ON")
    return copy


def _apply_change(db, cat, change):
    """試算の変更を1つ、複製に書く。"""
    if not isinstance(change, dict):
        raise ApiError("change: object", CODE_BAD_REQUEST)
    kind = change.get("type")
    if kind not in CHANGE_TYPES:
        raise ApiError(f"unknown change type: {kind} ({', '.join(CHANGE_TYPES)})", CODE_BAD_REQUEST)
    if kind == "team_lines":
        team = cat.find_team(_require(change, "team"))
        if "lines" not in change:
            raise ApiError("missing argument: lines", CODE_BAD_REQUEST)
        lines = None if change["lines"] is None else int(change["lines"])
        if lines is not None and lines < 0:
            raise ApiError("lines: 0 or more, or null", CODE_BAD_REQUEST)
        if change.get("from"):
            start = _date_arg(change["from"], "from")
            existing = next((c for c in db.list_team_capacity_changes(team["id"]) if c["start_date"] == start), None)
            if existing:
                db.update_team_capacity_change(existing["id"], start, lines)
            else:
                db.add_team_capacity_change(team["id"], start, lines)
        else:
            db.update_team(team["id"], team["name"], lines)
    elif kind == "job_priority":
        job_row = cat.find_job(_require(change, "job"))
        priority = change.get("priority")
        db.update_job(job_row["id"], job_row["name"], job_row["workflow_id"], job_row["default_milestone_id"],
                      None if priority is None else float(priority), job_row["tags"])
    elif kind in ("task_days", "task_team", "task_active", "start_pin"):
        job_row = cat.find_job(_require(change, "job"))
        task = _find_task(db, job_row, _require(change, "task"))
        if kind == "task_days":
            days = int(_require(change, "days"))
            if days < 1:
                raise ApiError(tr("日数上書きは1以上で指定してください"), CODE_BAD_REQUEST)
            fields = {"override_days": None if days == task["default_days"] else days}
        elif kind == "task_team":
            team = cat.find_team(_require(change, "team"))
            fields = {"team_id": None if team["id"] == task["default_team_id"] else team["id"]}
        elif kind == "task_active":
            fields = {"is_active": bool(change.get("active"))}
        else:
            value = change.get("date")
            fields = {"start_pin_date": _date_arg(value, "date") if value else None}
        db.update_job_task_override_fields(job_row["id"], task["workflow_task_id"], **fields)
    elif kind == "holiday":
        team = cat.find_team(change["team"]) if change.get("team") else None
        db.add_holiday(_date_arg(_require(change, "date"), "date"), team["id"] if team else None, "")
    elif kind == "milestone_due":
        ms = cat.find_milestone(_require(change, "milestone"))
        db.update_milestone(ms["id"], ms["name"], _date_arg(_require(change, "date"), "date"), ms["note"] or "")
    elif kind == "distribution_ratio":
        db.set_distribution_ratio(_require(change, "value"))
    elif kind == "task_milestone":
        job_row = cat.find_job(_require(change, "job"))
        task = _find_task(db, job_row, _require(change, "task"))
        if "milestone" not in change:
            raise ApiError("missing argument: milestone", CODE_BAD_REQUEST)
        ms = cat.find_milestone(change["milestone"]) if change["milestone"] else None
        db.update_job_task_override_fields(job_row["id"], task["workflow_task_id"],
                                           milestone_id=ms["id"] if ms else None)
    else:
        _apply_create(db, cat, kind, change)


# -- 計画を作る変更（資料から計画を組み立てるとき） --------------------------------------------------

def _name_arg(change, key="name"):
    name = " ".join(str(_require(change, key)).split())
    if not name:
        raise ApiError(f"{key}: non-empty text", CODE_BAD_REQUEST)
    return name


def _days_arg(value, where="days"):
    bad = ApiError(f"{where}: integer (1 or more)", CODE_BAD_REQUEST)
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise bad
    try:
        days = int(value)
    except (TypeError, ValueError):
        raise bad from None
    if days < 1:
        raise bad
    return days


def _lines_arg(value):
    if value is None:
        return None
    try:
        lines = int(value)
    except (TypeError, ValueError):
        raise ApiError("lines: 0 or more, or null", CODE_BAD_REQUEST) from None
    if lines < 0:
        raise ApiError("lines: 0 or more, or null", CODE_BAD_REQUEST)
    return lines


def _priority_arg(value):
    if value is None:
        return None
    try:
        priority = int(value)
    except (TypeError, ValueError):
        raise ApiError("priority: integer (1 or more), or null", CODE_BAD_REQUEST) from None
    if priority < 1:
        raise ApiError("priority: integer (1 or more), or null", CODE_BAD_REQUEST)
    return priority


def _tags_arg(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value)
    return str(value)


def _workflow_task(db, workflow, text):
    text = str(text).strip()
    tasks = db.list_workflow_tasks(workflow["id"])
    for t in tasks:
        if t["name"] == text:
            return t
    raise _not_found(tr("タスクが見つかりません"), text, [t["name"] for t in tasks])


def _add_workflow_task(db, cat, workflow, spec, where):
    if not isinstance(spec, dict):
        raise ApiError(f"{where}: object", CODE_BAD_REQUEST)
    team = cat.find_team(_require(spec, "team"))
    db.add_workflow_task(workflow["id"], _name_arg(spec), team["id"], _days_arg(_require(spec, "days"), f"{where}.days"))


def _add_workflow_dependency(db, workflow, spec, where):
    """ワークフローの中の依存（from が終わってから to）。循環になるものは止める（画面と同じ）。"""
    if not isinstance(spec, dict):
        raise ApiError(f"{where}: object", CODE_BAD_REQUEST)
    pred = _workflow_task(db, workflow, _require(spec, "from"))
    succ = _workflow_task(db, workflow, _require(spec, "to"))
    deps = db.list_task_dependencies(workflow["id"])
    if any(d["predecessor_task_id"] == pred["id"] and d["successor_task_id"] == succ["id"] for d in deps):
        raise ApiError(tr("この依存関係は既に存在するか、不正です"), CODE_BAD_REQUEST)
    if would_create_cycle(deps, pred["id"], succ["id"]):
        raise ApiError(tr("この依存関係を追加すると循環依存になるため、追加できません。"), CODE_BAD_REQUEST)
    db.add_task_dependency(workflow["id"], pred["id"], succ["id"], spec.get("dep_type") or "FS", spec.get("lag") or 0)


def _job_task_by_name(db, job_row, text):
    """ジョブが展開するタスク（共有のタスクとジョブ固有のタスク）を名前で探す。"""
    text = str(text).strip()
    tasks = db.list_job_tasks(job_row["id"])
    for t in tasks:
        if t["name"] == text:
            return t
    raise _not_found(tr("タスクが見つかりません"), text, [t["name"] for t in tasks])


def _apply_create(db, cat, kind, change):
    if kind == "project":
        project = db.get_project()
        name = " ".join(str(change["name"]).split()) if change.get("name") is not None else project["project_name"]
        start = _date_arg(change["start_date"], "start_date") if change.get("start_date") else project["start_date"]
        db.set_project(name, start)
    elif kind == "team_add":
        db.add_team(_name_arg(change), _lines_arg(change.get("lines")))
    elif kind == "milestone_add":
        db.add_milestone(_name_arg(change), _date_arg(_require(change, "date"), "date"), str(change.get("note") or ""))
    elif kind == "workflow_add":
        tasks, deps = change.get("tasks") or [], change.get("dependencies") or []
        if not isinstance(tasks, list) or not isinstance(deps, list):
            raise ApiError("tasks, dependencies: list", CODE_BAD_REQUEST)
        db.add_workflow(_name_arg(change))
        workflow = Catalog(db).find_workflow(_name_arg(change))
        for i, spec in enumerate(tasks):
            _add_workflow_task(db, cat, workflow, spec, f"tasks[{i}]")
        for i, spec in enumerate(deps):
            _add_workflow_dependency(db, workflow, spec, f"dependencies[{i}]")
    elif kind == "workflow_task_add":
        _add_workflow_task(db, cat, cat.find_workflow(_require(change, "workflow")), change, "task")
    elif kind == "workflow_dependency_add":
        _add_workflow_dependency(db, cat.find_workflow(_require(change, "workflow")), change, "dependency")
    elif kind == "job_add":
        workflow = cat.find_workflow(_require(change, "workflow"))
        ms = cat.find_milestone(change["milestone"]) if change.get("milestone") else None
        db.add_job(_name_arg(change), workflow["id"], ms["id"] if ms else None,
                   _priority_arg(change.get("priority")), _tags_arg(change.get("tags")))
    elif kind == "job_dependency_add":
        job_row = cat.find_job(_require(change, "job"))
        target = cat.find_job(_require(change, "depends_on_job"))
        task = _job_task_by_name(db, job_row, _require(change, "task"))
        dep_task = _job_task_by_name(db, target, _require(change, "depends_on_task"))
        db.add_external_dependency(job_row["id"], task["id"], target["id"], dep_task["id"])


def _prepare(db):
    """DB のスレッドで、計算の材料を作る（計算そのものは別のスレッドでよい）。"""
    errors = validate_for_generation(db)
    if errors:
        raise ApiError(tr("スケジューリングできません。以下を解決してください:\n- ") + "\n- ".join(errors),
                       CODE_SCHEDULE)
    plan = build_plan(db, PlanState(db))
    return build_frames(db), plan, db.get_project()["distribution_ratio"], build_display(db), Catalog(db)


def _compute(frames, plan, ratio):
    try:
        if plan is None:
            return compute_schedule_from_frames(frames, verbose=False, distribution_ratio=ratio)
        return compute_schedule_with_plan(frames, plan, verbose=False, distribution_ratio=ratio)[0]
    except SchedulingError as e:
        raise ApiError(str(e), CODE_SCHEDULE) from e


def _diff(before, after, key_fields, value_fields):
    """2つの一覧（辞書の並び）を key_fields で突き合わせて、before・after を並べる。"""
    def key(row):
        return tuple(row[k] for k in key_fields)
    old = {key(r): r for r in before}
    rows = []
    for r in after:
        b = old.get(key(r), {})
        rows.append({**{k: r[k] for k in key_fields},
                     **{f"{v}_before": b.get(v) for v in value_fields},
                     **{f"{v}_after": r.get(v) for v in value_fields}})
    return rows


def _changes_arg(params):
    changes = params.get("changes")
    if not isinstance(changes, list) or not changes:
        raise ApiError("changes: non-empty list", CODE_BAD_REQUEST)
    try:
        top = max(1, min(int(params.get("top") or 20), MAX_LIMIT))
    except (TypeError, ValueError):
        raise ApiError("top: integer", CODE_BAD_REQUEST) from None
    return changes, top


def _apply_all(db, changes):
    """変更を書いた順にすべて当てる。当てられない変更があれば、何番目かを添えた ApiError にする。"""
    cat = Catalog(db)
    for i, change in enumerate(changes):
        try:
            _apply_change(db, cat, change)
        except ApiError as e:
            raise ApiError(f"changes[{i}]: {e}", e.code, e.data) from e
        except (TypeError, ValueError, ProjectDatabaseError) as e:
            raise ApiError(f"changes[{i}]: {e}", CODE_BAD_REQUEST) from e
        cat = Catalog(db)  # 名前・ライン数が変わったときに、次の変更が新しい値を見るように


def _try_on_copy(db, changes):
    """複製に変更を当てて、計算の材料を作る（開いているプロジェクトは変えない）。
    変更を当てられなければ ApiError。当てられたが日程を計算できない（作りかけの計画など）ときは、
    材料の代わりに計算できない理由の ApiError を返す。"""
    sandbox = _sandbox_copy(db)
    try:
        _apply_all(sandbox, changes)
        try:
            return _prepare(sandbox)
        except ApiError as e:
            if e.code != CODE_SCHEDULE:
                raise
            return e
    finally:
        sandbox.close()


def _base_schedule(api):
    """変更の前の日程。計算できない（空・作りかけのプロジェクト）ときは None。"""
    try:
        return _fresh_schedule(api)
    except ApiError as e:
        if e.code != CODE_SCHEDULE:
            raise
        return None


def _compare(base, prepared, top):
    """今の計画（base。計算できなければ None）と、変更を当てた計画を比べる。"""
    frames, plan, ratio, display, cat = prepared
    df = _compute(frames, plan, ratio)
    if base is None:
        kpi_after = _kpi(df, display, cat)
        return {
            "kpi": {k: {"before": None, "after": v} for k, v in kpi_after.items()},
            "milestones": [{"name": r["name"], **{f"{v}_before": None for v in ("due", "last_day", "slack_days", "overrun_tasks")},
                            **{f"{v}_after": r[v] for v in ("due", "last_day", "slack_days", "overrun_tasks")}}
                           for r in _milestone_rows(df, display)],
            "jobs_moved": {"total": 0, "earlier": 0, "later": 0, "top": []},
            "base": "the schedule before the changes could not be computed",
        }
    base_df, base_display, base_cat = base
    base_jobs = _job_summaries(base_df, base_display, base_cat)
    new_jobs = _job_summaries(df, display, cat)
    moved = []
    for label, after in new_jobs.items():
        before = base_jobs.get(label)
        if before is None or before["last_day"] is None or after["last_day"] is None:
            continue
        shift = (after["last_day"] - before["last_day"]).days
        if shift:
            moved.append({"job": after["name"], "last_day_before": before["last_day"],
                          "last_day_after": after["last_day"], "shift_days": shift,
                          "slack_days_before": before["slack_days"], "slack_days_after": after["slack_days"]})
    moved.sort(key=lambda r: (-abs(r["shift_days"]), r["job"]))
    kpi_before, kpi_after = _kpi(base_df, base_display, base_cat), _kpi(df, display, cat)
    return {
        "kpi": {k: {"before": kpi_before[k], "after": kpi_after[k]} for k in kpi_after},
        "milestones": _diff(_milestone_rows(base_df, base_display), _milestone_rows(df, display),
                            ["name"], ["due", "last_day", "slack_days", "overrun_tasks"]),
        "jobs_moved": {"total": len(moved), "earlier": sum(1 for r in moved if r["shift_days"] < 0),
                       "later": sum(1 for r in moved if r["shift_days"] > 0), "top": moved[:top]},
    }


@route("POST", "simulate")
def simulate(api, params):
    """変更を複製に当てて計算し直し、今の計画と比べる。開いているプロジェクトには何も残らない。

    body: {"changes": [{"type": "team_lines", "team": "背景", "lines": 3}, …], "top": 20}
    返り値: KPI・マイルストーンの前後と、最後の日が動いたジョブ（動いた日数の大きい順に top 件）。"""
    changes, top = _changes_arg(params)
    base = _base_schedule(api)
    prepared = api.run_on_db(lambda: _try_on_copy(api.session.require_open(), changes))
    if isinstance(prepared, ApiError):
        raise prepared
    return {"applied": len(changes), **_compare(base, prepared, top),
            "note": "simulation only: the open project was not changed"}


# -- 書き込み ---------------------------------------------------------------------------------------

def _edit_label(changes, label):
    """Undo の履歴に出す名前。エージェントが渡した説明があればそれを、無ければ件数を出す。"""
    text = " ".join(str(label or "").split())[:80]
    if text:
        return tr("AI: {label}", label=text)
    return tr("AI エージェントの変更（{n}件）", n=len(changes))


@route("POST", "edit")
def edit(api, params):
    """変更を開いているプロジェクトに書く（試算と同じ変更の形）。1回の呼び出しが Undo の1回分になり、
    画面の Ctrl+Z で戻せる。保存・確定はしない（人が画面で行う）。

    body: {"changes": [...], "label": "Undo の履歴に出す説明（省略可）", "top": 20}
    すべての変更をまず複製に当てて確かめ、1つでも当てられなければ何も書かない。
    返り値: 試算と同じ比較に、Undo の名前・プロジェクトの状態・この変更の後の revision を足したもの。"""
    changes, top = _changes_arg(params)
    base = _base_schedule(api)

    def write():
        db = api.session.require_open()
        prepared = _try_on_copy(db, changes)  # 先に複製で確かめる（途中で失敗して半端に書かないように）
        label = _edit_label(changes, params.get("label"))
        before = db.serialize_state()
        with db.undo_group(label):
            try:
                _apply_all(db, changes)
            except Exception:
                db.restore_state(before)  # 内容を戻す（同じ内容に戻れば Undo にも積まれない）
                raise
        api.agent_last_edit = (db.revision, label)  # undo で、この変更の直後かを見分けるため
        return prepared, label, db.revision, api.app_state()
    prepared, label, revision, state = api.run_on_db(write)
    # 作りかけの計画（ジョブがまだ無いなど）は、日程を計算できなくても書く。理由は schedule_error で返す
    error = prepared if isinstance(prepared, ApiError) else None
    if error is None:
        try:
            comparison = _compare(base, prepared, top)
        except ApiError as e:
            if e.code != CODE_SCHEDULE:
                raise
            error = e
    if error is not None:
        comparison = {"schedule_error": str(error)}
    return {"applied": len(changes), "undo_label": label, "revision": revision, **comparison,
            "project": state["project"], "plan": state["plan_band"],
            "note": "written to the open project (not saved). The user can undo it with Ctrl+Z."}


@route("POST", "undo")
def undo(api, params):
    """エージェントが edit で書いた直後の変更だけを取り消す。

    body: {"revision": edit が返した revision}。その後に画面などで別の変更があれば（revision が違う・
    最後の Undo が別のもの）、取り消さずに 409 相当のエラー（code: conflict）を返す。"""
    try:
        revision = int(_require(params, "revision"))
    except (TypeError, ValueError):
        raise ApiError("revision: integer", CODE_BAD_REQUEST) from None

    def run():
        db = api.session.require_open()
        manager = api.session.undo_manager
        label = manager.undo_label() if manager.can_undo() else None
        last = getattr(api, "agent_last_edit", None)
        if db.revision != revision or last != (revision, label):
            raise ApiError("the project changed after this edit; ask the user to undo it on the screen",
                           CODE_CONFLICT)
        api.session.undo()
        api.agent_last_edit = None
        return label, api.app_state()
    label, state = api.run_on_db(run)
    return {"undone": label, "project": state["project"], "plan": state["plan_band"]}

