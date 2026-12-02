"""
ガントチャートタブの表示データ（旧デスクトップ版の tab_gantt.py の置き換えの、表示の部分。
docs/web_migration_plan.md P3）。

画面（`web/js/tab_gantt.js`）は、日程の計算を `request_schedule` で頼み、`schedule_updated` の知らせを
待って、このモジュールの `gantt_view` でデータを受け取る（編集・計画の確定は次の段階）。

- タスクの大量データは列ごとの配列で渡す（1件ずつの辞書にしない。docs/web_migration_plan.md 2-1の4）。
  日付は起点（`origin`）からの日数。16230タスクで約1MB
- 行の並び（分類・並び・昇順/降順）は pandas で決める `gui.gantt_row_order` を使い、結果をジョブのキーの
  並びとして返す。前回の並びを保つ判断（`keep_order`）は画面が持つ
- 絞り込み（ワークフロー・チーム・タグ・ジョブ名・間に合わないジョブ）は画面側で行う
"""

import time
from datetime import date, timedelta

from gui.db import normalize_tags, parse_tags
from gui.gantt_edit import WorkDayCalendar, format_entity_id, parse_entity_id
from gui.plan_confirmation import UNCONFIRMED, PlanState, successor_map
from gui.plan_actions import confirm_all, confirm_selected, pushed_tasks, selected_targets
from gui.gantt_row_order import GROUP_ALL, GROUPINGS, ORDER_START, ORDERS, sort_job_ids
from i18n import N_, tr
from webapp.api import handler
from webapp.session import ApiError

_STATUS_CODE = {"in_progress": 1, "done": 2}
_STARTED = ("in_progress", "done")  # 実績の日付で置く。動かさない
NO_CONFIRMED = -1_000_000  # 確定行の無いタスクの印（payload の cs / ce）


def result_summary(result_df):
    """(画面下部に出す文言, エラーの段に出す文言。問題が無ければ "")。
    締切に間に合わないタスク・満たせない開始固定日は、例外ではなく結果として返ってくるので、
    件数をここで明示する（見過ごされないように）。"""
    if result_df is None or result_df.empty:
        return tr("有効なタスクがありません。"), ""
    notes = []
    overruns = result_df[result_df["Deadline_Overrun_Days"] > 0]
    if not overruns.empty:
        notes.append(tr(
            "{n}件のタスクがマイルストーンの締切に間に合いません（最大{worst}日超過）。"
            "チームのライン数・依存関係・締切を見直してください。",
            n=len(overruns), worst=int(overruns["Deadline_Overrun_Days"].max())))
    broken = result_df[result_df["Constraint_Violation"] != ""]
    if not broken.empty:
        notes.append(tr(
            "{n}件のタスクが開始固定日どおりに配置できません（例: {task} — {violation}）。",
            n=len(broken), task=broken.iloc[0]["Task_Name"], violation=broken.iloc[0]["Constraint_Violation"]))
    return tr("{total}件のタスクを生成しました。", total=len(result_df)), "".join(notes)


def build_payload(db, df, display, worker_state=None):
    """描画に要るものだけを、列ごとの配列にしてまとめる。"""
    project = db.get_project()
    start = date.fromisoformat(project["start_date"])
    origin = min(df["Start_Date"].min().date(), start) if len(df) else start
    base = origin.toordinal()

    def day(ts):
        return ts.date().toordinal() - base

    team_keys = list(display["team_names"])
    team_index = {k: i for i, k in enumerate(team_keys)}
    wf_keys = list(display["workflow_names"])
    wf_index = {k: i for i, k in enumerate(wf_keys)}
    db_jobs = {format_entity_id("JOB", j["id"]): j for j in db.list_jobs()}
    milestone_index = {m[0]: i for i, m in enumerate(display["milestone_markers"])}

    job_index, job_keys, names, name_index = {}, [], [], {}
    cols = {k: [] for k in ("j", "k", "n", "s", "e", "es", "t", "o", "st", "p", "m", "v")}
    pins, status = display["start_pins"], display["task_status"]
    for r in df.itertuples(index=False):
        if r.Job_ID not in job_index:
            job_index[r.Job_ID] = len(job_keys)
            job_keys.append(r.Job_ID)
        if r.Task_Name not in name_index:
            name_index[r.Task_Name] = len(names)
            names.append(r.Task_Name)
        key = (r.Job_ID, r.Task_ID)
        cols["j"].append(job_index[r.Job_ID])
        cols["k"].append(r.Task_ID)
        cols["n"].append(name_index[r.Task_Name])
        cols["s"].append(day(r.Start_Date))
        cols["e"].append(day(r.End_Date))
        # 開始固定日のタスクなどは Earliest_Start が空（NaT）
        cols["es"].append(day(r.Earliest_Start) if r.Earliest_Start == r.Earliest_Start else day(r.Start_Date))
        cols["t"].append(team_index.get(r.Team_ID, 0))
        cols["o"].append(int(r.Deadline_Overrun_Days))
        cols["st"].append(_STATUS_CODE.get(status.get(key), 0))
        cols["p"].append(1 if key in pins else 0)
        cols["m"].append(milestone_index.get(r.Milestone_ID, -1))
        cols["v"].append(1 if r.Constraint_Violation else 0)

    jobs = []
    for key in job_keys:
        j = db_jobs.get(key)
        jobs.append({
            "key": key, "id": parse_entity_id(key), "name": j["name"] if j else key,
            "priority": (j["priority"] if j else None) or 0,
            "wf": wf_index.get(format_entity_id("WF", j["workflow_id"]) if j else None, 0),
            "tags": display["job_tags"].get(key, ""), "task_tags": display["job_task_tags"].get(key, ""),
        })

    # 依存（前→後, 守られていないか）。ワークフローの中の依存は描かない。スケジューラが実際に使った
    # ジョブ間の依存だけ（依存テンプレートから展開したもの・無効にしたタスクをまたぐ繋ぎ替え後のもの）
    task_pos = {(job_keys[j], k): i for i, (j, k) in enumerate(zip(cols["j"], cols["k"]))}
    edges = []
    for pred, succ, violated in df.attrs.get("job_links", ()):
        a, b = task_pos.get(tuple(pred)), task_pos.get(tuple(succ))
        if a is not None and b is not None:
            edges += [a, b, 1 if violated else 0]

    # ドラッグ中の注意書き用: 確実に言える先行タスク（ラグが0以上のワークフロー内の依存と、有効なジョブ間の依存）。
    # [後のタスク, 前のタスク, 1ならSS] の3つ組を並べる（旧デスクトップ版の _build_predecessors と同じ範囲）
    hints = []
    job_workflows = {j["id"]: j["workflow_id"] for j in db.list_jobs()}
    deps_by_workflow = {}
    for job_id, workflow_id in job_workflows.items():
        if workflow_id not in deps_by_workflow:
            # ジョブ固有のタスクが絡む依存も含める（他のジョブの固有タスクは task_pos に無いので、
            # 下で自然に除かれる）
            deps_by_workflow[workflow_id] = [
                d for d in db.list_task_dependencies(workflow_id, include_job_tasks=True) if d["lag_days"] >= 0
            ]
        job_key = format_entity_id("JOB", job_id)
        for d in deps_by_workflow[workflow_id]:
            a = task_pos.get((job_key, format_entity_id("T", d["predecessor_task_id"])))
            b = task_pos.get((job_key, format_entity_id("T", d["successor_task_id"])))
            if a is not None and b is not None:
                hints += [b, a, 1 if d["dep_type"] == "SS" else 0]
    for e in db.list_external_dependencies():
        if not e["is_active"]:
            continue
        a = task_pos.get((format_entity_id("JOB", e["depends_on_job_id"]), format_entity_id("T", e["depends_on_workflow_task_id"])))
        b = task_pos.get((format_entity_id("JOB", e["job_id"]), format_entity_id("T", e["workflow_task_id"])))
        if a is not None and b is not None:
            hints += [b, a, 0]

    # 計画の確定: タスクごとの確定した位置（開始・終了。起点からの日数）。確定行の無いタスクは NO_CONFIRMED。
    # 確定していないファイルでは出さない（全部が未確定になるだけで、情報が無いため）
    state = worker_state
    plan_on = state is not None and state.status != UNCONFIRMED
    if plan_on:
        cs, ce = [], []
        for j, k in zip(cols["j"], cols["k"]):
            row = state.confirmed.get((parse_entity_id(job_keys[j]), parse_entity_id(k)))
            cs.append(date.fromisoformat(row["start_date"]).toordinal() - base if row else NO_CONFIRMED)
            ce.append(date.fromisoformat(row["end_date"]).toordinal() - base if row else NO_CONFIRMED)
        cols["cs"], cols["ce"] = cs, ce
    holidays = sorted({d.toordinal() - base for d in (display["common_holiday_dates"] | display["jp_holiday_dates"])})
    # チーム別の休業日（ドラッグ中の見込みを、保存したあとの位置に近づけるため）。チームの番号 → 日の並び
    team_holidays = {str(team_index[k]): sorted(d.toordinal() - base for d in days if -400 < d.toordinal() - base < 8000)
                     for k, days in display["holidays_by_team"].items() if k in team_index and days}
    return {
        "project": project["project_name"], "origin": origin.isoformat(),
        "today": date.today().toordinal() - base,
        "teams": [{"key": k, "name": display["team_names"][k], "color": display["team_colors"].get(k, "#999999")}
                  for k in team_keys],
        "workflows": [{"key": k, "name": display["workflow_names"][k],
                       "color": display["workflow_colors"].get(k, "#999999")} for k in wf_keys],
        "milestones": [{"key": k, "name": n, "day": day(ts)} for k, n, ts in display["milestone_markers"]],
        "holidays": [h for h in holidays if -400 < h < 8000], "team_holidays": team_holidays,
        "jobs": jobs, "names": names, "tasks": cols, "edges": edges, "hints": hints,
        "ratio": project["distribution_ratio"], "confirmed": db.has_confirmation(), "plan_on": plan_on,
    }


@handler("gantt_view")
def gantt_view(api, known_revision=None, grouping=GROUP_ALL, order=ORDER_START, descending=False):
    """ガントチャートの表示データ。日程の計算が済んでいなければ状態（計算中・エラー）だけを返す。
    known_revision が今の結果と同じなら、データを送らず unchanged を返す（タブを行き来しても作り直さない）。

    Returns: {"state": "fresh"|"pending"|"error"|"stale", "message", "revision", "unchanged",
              "payload", "order": [ジョブのキー…], "summary", "errors"}"""
    if grouping not in GROUPINGS or order not in ORDERS:
        raise ApiError(f"unknown order: {grouping}/{order}")
    db = api.session.require_open()
    worker = api.worker
    worker.ensure_fresh()
    status = worker.status()
    result = {"state": status["state"], "message": status["message"]}
    if status["state"] != "fresh":
        return result
    revision = f"{worker.serial}:{worker._computed_revision}"
    df, display = worker.result_df, worker.display
    job_links = df.attrs.get("job_links", ())
    summary, errors = result_summary(df)
    result.update({
        "revision": revision, "summary": summary, "errors": errors,
        "order": sort_job_ids(df, display, grouping, order, descending, job_links),
    })
    if known_revision == revision:
        result["unchanged"] = True
    else:
        result["payload"] = build_payload(db, df, display, worker.plan_state)
    return result


# -- 編集（バーのドラッグ） -----------------------------------------------------------------------
#
# ガントの日程は計算結果なので、バーを直接書き換えるのではなく、タスク上書き（ジョブ作成タブの
# 「タスク上書き」と同じもの）を書き換えて、計算し直す。1回の操作が1回の Undo で戻る。

def _wait_fresh(api, timeout=30.0):
    """日程の計算が済むのを待つ（直前の編集の再計算が終わっていないときに、続けて編集しても失敗しないように）。
    DB のスレッドは待つあいだ他の呼び出しを止めるが、計算は別スレッドで進み、DB には触れない。"""
    api.session.require_open()
    api.worker.ensure_fresh()
    deadline = time.monotonic() + timeout
    while api.worker.is_pending() and time.monotonic() < deadline:
        time.sleep(0.02)
    return api.worker.is_fresh()


def _fresh(api):
    """編集の前提になる、最新の日程の結果。無ければ（計算に失敗した・検証エラー）編集させない。"""
    if not _wait_fresh(api):
        raise ApiError(tr("計算中"))
    return api.worker


def _positions(df):
    return {(j, k): (s.date(), e.date(), team) for j, k, s, e, team in zip(
        df["Job_ID"], df["Task_ID"], df["Start_Date"], df["End_Date"], df["Team_ID"])}


def _override_row(db, cache, job_id, task_id):
    if job_id not in cache:
        cache[job_id] = {r["workflow_task_id"]: r for r in db.list_job_tasks_with_overrides(job_id)}
    return cache[job_id].get(task_id)


def _adjusted(results):
    return sum((1 if r["milestone_raised"] else 0) + len(r["milestone_cascaded"]) for r in results if r)


@handler("gantt_move")
def gantt_move(api, keys, n):
    """keys（[[ジョブのキー, タスクのキー], …]）の各タスクの開始日を、そのチームの営業日で n 日ずらす
    （休業日・土日・祝日を飛ばして数える）。書き込み先は開始固定日。確定済みのファイルでは、
    開始固定日の無いタスクの移動は変更案として記録する（手動ピンにはしない。§8-8）。
    進行中・完了のタスクは動かさない。

    Returns: {"moved", "skipped"（動かさなかった進行中・完了の件数）, "adjusted"（自動調整したマイルストーン）}"""
    worker = _fresh(api)
    db = api.session.db
    positions = _positions(worker.result_df)
    calendar = WorkDayCalendar.from_display(worker.display)
    cache, targets, skipped = {}, [], 0
    for job_key, task_key in keys:
        pos = positions.get((job_key, task_key))
        row = _override_row(db, cache, parse_entity_id(job_key), parse_entity_id(task_key)) if pos else None
        if row is None:
            continue
        if row["status"] in _STARTED:
            skipped += 1
            continue
        targets.append((parse_entity_id(job_key), parse_entity_id(task_key), row,
                        calendar.shift(pos[0], n, pos[2])))
    if not targets:
        raise ApiError(tr("進行中・完了のタスクは動かせません（状態を未着手に戻すと動かせます）")
                       if skipped else tr("タスクが見つかりません"))
    label = tr("ガントでタスクを移動") if len(targets) == 1 else tr("ガントで{n}件のタスクを移動", n=len(targets))
    confirmed = db.has_confirmation()
    results = []
    with db.undo_group(label):
        for job_id, task_id, row, new_start in targets:
            if confirmed and not row["start_pin_date"]:
                db.set_draft_move(job_id, task_id, new_start.isoformat())
            else:
                results.append(db.update_job_task_override_fields(
                    job_id, task_id, start_pin_date=new_start.isoformat()))
    return {"moved": len(targets), "skipped": skipped, "adjusted": _adjusted(results), "rev": db.revision}


@handler("gantt_resize")
def gantt_resize(api, job_key, task_key, new_end):
    """バー右端のドラッグで決まった終了日（その日を含まない。ISO 日付）から、期間（営業日）を日数上書きに書く。
    既定の日数と同じになったら上書きを外す（差分のみ保持）。"""
    worker = _fresh(api)
    db = api.session.db
    pos = _positions(worker.result_df).get((job_key, task_key))
    job_id, task_id = parse_entity_id(job_key), parse_entity_id(task_key)
    row = _override_row(db, {}, job_id, task_id) if pos else None
    if row is None:
        raise ApiError(tr("タスクが見つかりません"))
    if row["status"] in _STARTED:
        raise ApiError(tr("進行中・完了のタスクは動かせません（状態を未着手に戻すと動かせます）"))
    calendar = WorkDayCalendar.from_display(worker.display)
    days = max(1, calendar.count(pos[0], date.fromisoformat(new_end), pos[2]))
    override = None if days == row["default_days"] else days
    with db.undo_group("ガントでタスクの期間を変更"):
        result = db.update_job_task_override_fields(job_id, task_id, override_days=override)
    return {"days": days, "adjusted": _adjusted([result]), "rev": db.revision}


@handler("set_distribution_ratio")
def set_distribution_ratio(api, ratio):
    """配置（distribution_ratio。0＝最速、1＝ギリギリ）をプロジェクト設定として保存する。"""
    db = api.session.require_open()
    db.set_distribution_ratio(ratio)
    return {"rev": db.revision}


# -- 編集（タスクの編集・右クリックメニュー） ---------------------------------------------------------

# 進行中・完了のタスクでは、日程に効かない項目は書き込まない。書いても実績の日付で置かれるので何も起きず、
# 未着手に戻した瞬間にまとめて効いてタスクが動いてしまうため。
_INEFFECTIVE_WHEN_STARTED = {
    "in_progress": frozenset({"start_pin_date", "is_active"}),
    "done": frozenset({"start_pin_date", "override_days", "team_id", "is_active"}),
}

# 操作の名前 → Undo のラベル（編集の内容で付ける。1回の操作が1回の Undo）
_LABELS = {
    "pin": N_("タスクの開始日を固定"), "set_pin": N_("タスクの開始固定日を変更"),
    "unpin": N_("タスクの開始日の固定を解除"), "days": N_("タスクの日数上書きを変更"),
    "days_delta": N_("タスクの日数を増減"), "days_reset": N_("タスクの日数を既定に戻す"),
    "team": N_("タスクのチームを変更"), "milestone": N_("タスクのマイルストーンを変更"),
    "status": N_("タスクの状態を変更"), "active": N_("タスクの有効／無効を変更"),
    "disable": N_("タスクを無効にする"), "tags": N_("タスク タグを変更"),
    "tags_add": N_("タスク タグを追加"), "tags_remove": N_("タスク タグを外す"),
}


def _rows(api, keys):
    """編集用に、各タスクの上書きの現在値と、計算上の日程（結果があれば）をまとめる。"""
    api.session.require_open()
    db, worker = api.session.db, api.worker
    fresh = worker.is_fresh()
    positions = _positions(worker.result_df) if fresh else {}
    calendar = WorkDayCalendar.from_display(worker.display) if fresh else None
    milestones = {m["id"]: m["name"] for m in db.list_milestones()}
    jobs = {j["id"]: j for j in db.list_jobs()}
    facts = {(f["job_id"], f["workflow_task_id"]): f for f in db.list_task_facts()}
    by_job, rows = {}, []
    for job_key, task_key in keys:
        job_id, task_id = parse_entity_id(job_key), parse_entity_id(task_key)
        job = jobs.get(job_id)
        if job is None:
            continue
        if job_id not in by_job:
            by_job[job_id] = {r["workflow_task_id"]: r for r in db.list_job_tasks_with_overrides(job_id)}
        r = by_job[job_id].get(task_id)
        if r is None:
            continue
        pos = positions.get((job_key, task_key))
        started = r["status"] in _STARTED
        fact = facts.get((job_id, task_id)) if started else None
        # 実績の (開始日, 最後の日)。記録が無い（古いファイル等）ときは計算上の日程
        if fact is not None:
            fact_dates = (date.fromisoformat(fact["start_date"]), date.fromisoformat(fact["end_date"]) - timedelta(days=1))
        else:
            fact_dates = (pos[0], pos[1] - timedelta(days=1)) if pos else (None, None)
        rows.append({
            "key": [job_key, task_key], "job_id": job_id, "task_id": task_id,
            "job_name": job["name"], "task_name": r["task_name"], "status": r["status"],
            # 上書き行の無いタスクは is_active が NULL で返る。既定は有効
            "is_active": r["is_active"] is None or bool(r["is_active"]),
            "start_pin_date": r["start_pin_date"], "override_days": r["override_days"], "default_days": r["default_days"],
            "team_id": r["override_team_id"], "default_team_id": r["default_team_id"], "default_team_name": r["default_team_name"],
            "milestone_id": r["override_milestone_id"], "default_milestone_name": milestones.get(job["default_milestone_id"], tr("未設定")),
            "tags": r["tags"],
            "start": pos[0].isoformat() if pos else None,
            "last_day": (pos[1] - timedelta(days=1)).isoformat() if pos else None,
            "working_days": calendar.count(pos[0], pos[1], pos[2]) if pos and calendar else None,
            "fact_start": fact_dates[0].isoformat() if started and fact_dates[0] else None,
            "fact_last_day": fact_dates[1].isoformat() if started and fact_dates[1] else None,
            # 実績の日が休業日のとき（実際に作業した日なので、そのまま記録する旨を添える）
            "fact_holidays": [d.isoformat() for d in (fact_dates[0], fact_dates[1] if r["status"] == "done" else None)
                              if started and d is not None and calendar and pos and not calendar.is_working(d, pos[2])],
        })
    return rows


@handler("gantt_task_rows")
def gantt_task_rows(api, keys):
    """編集の欄に出す、選んだタスクの現在値。teams・milestones は選択肢。"""
    db = api.session.require_open()
    return {
        "rows": _rows(api, keys),
        "teams": [{"id": t["id"], "name": t["name"]} for t in db.list_teams()],
        "milestones": [{"id": m["id"], "name": m["name"]} for m in db.list_milestones()],
    }


def _working_pin(calendar, iso_date, team_key):
    """開始固定日が休業日なら、次の稼働日にした日付と、そのことを知らせる文（稼働日ならそのままと空文字）。
    スケジューラも休業日の固定日は次の稼働日から始めるので、欄の値とバーの位置をそろえる。"""
    if calendar is None:
        return iso_date, ""
    day = date.fromisoformat(iso_date)
    working = calendar.next_working(day, team_key)
    if working == day:
        return iso_date, ""
    return working.isoformat(), tr("{day} は休業日のため、次の稼働日 {working} を開始固定日にしました。", day=day, working=working)


@handler("gantt_edit")
def gantt_edit(api, keys, action, value=None):
    """選んだタスクの上書きを、操作（action）に従って書き換える。1回の操作が1回の Undo。

    action: pin（今の開始日で固定）・set_pin（value＝日付 or null）・unpin・days（value＝日数 or null）・
    days_delta（value＝増減する営業日）・days_reset・team・milestone（value＝ID or null）・status・
    active（value＝真偽）・disable・tags（value＝文字列）・tags_add／tags_remove（value＝タグの文字列）。
    進行中・完了のタスクには、日程に効かない項目を書かない。

    Returns: {"applied", "skipped", "notes"（画面下部に出す文）, "adjusted"（自動調整したマイルストーン）}"""
    if action not in _LABELS:
        raise ApiError(f"unknown action: {action}")
    db = api.session.require_open()
    _wait_fresh(api)  # 開始日の固定などが、最新の日程を使えるように
    rows = {tuple(r["key"]): r for r in _rows(api, keys)}
    calendar = WorkDayCalendar.from_display(api.worker.display) if api.worker.is_fresh() else None
    positions = _positions(api.worker.result_df) if api.worker.is_fresh() else {}
    added = parse_tags(value) if action in ("tags_add", "tags_remove") and value else []

    def fields(r):
        if action == "pin":
            pos = positions.get(tuple(r["key"]))
            return {"start_pin_date": pos[0].isoformat()} if pos else {}
        if action == "set_pin":
            return {"start_pin_date": value or None}
        if action == "unpin":
            return {"start_pin_date": None}
        if action == "days":
            return {"override_days": value or None}
        if action == "days_delta":
            days = max(1, (r["override_days"] or r["default_days"]) + int(value))
            return {"override_days": None if days == r["default_days"] else days}
        if action == "days_reset":
            return {"override_days": None}
        if action == "team":
            return {"team_id": value}
        if action == "milestone":
            return {"milestone_id": value}
        if action == "status":
            return {"status": value or None}
        if action == "active":
            return {"is_active": bool(value)}
        if action == "disable":
            return {"is_active": False}
        if action == "tags":
            return {"tags": normalize_tags(value or "")}
        if action == "tags_add":
            return {"tags": normalize_tags(", ".join(parse_tags(r["tags"]) + added))} if added else {}
        return {"tags": normalize_tags(", ".join(x for x in parse_tags(r["tags"]) if x not in set(added)))} if added else {}

    planned, skipped, notes = [], 0, []
    for key in [tuple(k) for k in keys if tuple(k) in rows]:
        r = rows[key]
        values = dict(fields(r))
        if "status" not in values:
            blocked = _INEFFECTIVE_WHEN_STARTED.get(r["status"], frozenset())
            kept = {c: v for c, v in values.items() if c not in blocked}
            skipped += len(kept) < len(values)
            values = kept
        if values.get("start_pin_date"):
            team_key = positions[key][2] if key in positions else None
            values["start_pin_date"], note = _working_pin(calendar, values["start_pin_date"], team_key)
            if note:
                notes.append(note)
        if values:
            planned.append((r, values))
    if not planned:
        raise ApiError(tr("選んだタスクは進行中・完了のため、この項目は変えられません"
                          "（実績の日付はタスクの編集ウィンドウで直せます）。"))
    if skipped:
        notes.append(tr("進行中・完了の{n}件には適用しませんでした。", n=skipped))
    with db.undo_group(_LABELS[action]):
        results = [db.update_job_task_override_fields(r["job_id"], r["task_id"], **values) for r, values in planned]
    return {"applied": len(planned), "skipped": skipped, "notes": "".join(notes), "adjusted": _adjusted(results), "rev": db.revision}


@handler("gantt_fact")
def gantt_fact(api, job_key, task_key, start, end=None):
    """実績の日付を直す（進行中・完了のタスク）。start は開始日、end は最後の日（完了のタスクだけ。省略可）。
    実際に作業した日なので、休業日でもそのまま記録する。"""
    db = api.session.require_open()
    worker = api.worker
    pos = _positions(worker.result_df).get((job_key, task_key)) if worker.is_fresh() else None
    calendar = WorkDayCalendar.from_display(worker.display) if pos else None
    start_d = date.fromisoformat(start)
    days = None
    last = date.fromisoformat(end) if end else None
    if last is not None and calendar is not None:
        days = max(1, calendar.count(start_d, last + timedelta(days=1), pos[2]))
    db.update_task_fact(parse_entity_id(job_key), parse_entity_id(task_key), start_d.isoformat(),
                        (last + timedelta(days=1)).isoformat() if last else None, days)
    return {"rev": db.revision}


# -- 計画の確定・変更案（docs/roadmap.md §8） ---------------------------------------------------------
#
# 状態帯のボタンの処理。いずれも1回の Undo で戻せる（DB のメソッドが @undoable）。

def _ids(keys):
    return {(parse_entity_id(j), parse_entity_id(k)) for j, k in keys}


@handler("plan_can_confirm_selected")
def plan_can_confirm_selected(api, keys):
    """選んでいるタスクに、確定していない変更（またはその影響）があるか（「選択した変更を確定」を押せるか）。"""
    db = api.session.require_open()
    state = PlanState(db)
    if state.status != "draft" or not keys or state.pending_replan:
        return False  # 全面再計画は、全体として組み直した結果なので、一部だけは確定できない
    return bool(selected_targets(state, _ids(keys), successor_map(db), pushed_tasks(api.worker.plan_info)))


@handler("plan_dialog_info")
def plan_dialog_info(api, kind, base_date=None):
    """確認ダイアログに出す件数。discard: 確定のあとに状態を変えたタスクの数。replan: 基準日を選んだときの件数。"""
    db = api.session.require_open()
    if kind == "discard":
        return {"status_changes": db.status_changes_since_base()}
    from gui.plan_confirmation import replan_preview
    today = date.today().isoformat()
    return {"today": today, **replan_preview(db, base_date or today, today)}


@handler("plan_action")
def plan_action(api, action, keys=None, base_date=None, restore_statuses=False):
    """action: confirm（確定する・変更を確定）・confirm_selected（keys）・replan（base_date）・
    discard（restore_statuses）・clear（未確定に戻す）。確認は画面で済ませてから呼ぶ。"""
    db = api.session.require_open()
    if action in ("confirm", "confirm_selected"):
        if not _wait_fresh(api):
            raise ApiError(tr("計算が終わってから操作してください。"))
        df = api.worker.result_df
        if action == "confirm":
            confirm_all(db, df)
        else:
            ids = _ids(keys or [])
            if not ids:
                raise ApiError(tr("ガントチャートで、確定したいタスクを選んでください。"))
            if confirm_selected(db, df, ids, successor_map(db), pushed_tasks(api.worker.plan_info)) == 0:
                raise ApiError(tr("選んだタスクには、確定していない変更がありません。"))
    elif action == "replan":
        db.start_full_replan(base_date, date.today().isoformat())
    elif action == "discard":
        db.discard_draft(restore_statuses=bool(restore_statuses))
    elif action == "clear":
        db.clear_confirmation()
    else:
        raise ApiError(f"unknown action: {action}")
    return {"rev": db.revision}
