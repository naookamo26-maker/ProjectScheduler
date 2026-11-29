"""
ガントチャートタブの表示データ（`gui/tab_gantt.py` の置き換えの、表示の部分。
docs/web_migration_plan.md P3）。

画面（`web/js/tab_gantt.js`）は、日程の計算を `request_schedule` で頼み、`schedule_updated` の知らせを
待って、このモジュールの `gantt_view` でデータを受け取る（編集・計画の確定は次の段階）。

- タスクの大量データは列ごとの配列で渡す（1件ずつの辞書にしない。docs/web_migration_plan.md 2-1の4）。
  日付は起点（`origin`）からの日数。16230タスクで約1MB
- 行の並び（分類・並び・昇順/降順）は pandas で決める `gui.gantt_row_order` を使い、結果をジョブのキーの
  並びとして返す。前回の並びを保つ判断（`keep_order`）は画面が持つ
- 絞り込み（ワークフロー・チーム・タグ・ジョブ名・間に合わないジョブ）は画面側で行う
"""

from datetime import date

from gui.gantt_edit import WorkDayCalendar, format_entity_id, parse_entity_id
from gui.gantt_row_order import GROUP_ALL, GROUPINGS, ORDER_START, ORDERS, sort_job_ids
from i18n import tr
from webapp.api import handler
from webapp.session import ApiError

_STATUS_CODE = {"in_progress": 1, "done": 2}
_STARTED = ("in_progress", "done")  # 実績の日付で置く。動かさない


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


def build_payload(db, df, display):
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
        "jobs": jobs, "names": names, "tasks": cols, "edges": edges,
        "ratio": project["distribution_ratio"], "confirmed": db.has_confirmation(),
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
        result["payload"] = build_payload(db, df, display)
    return result


# -- 編集（バーのドラッグ） -----------------------------------------------------------------------
#
# ガントの日程は計算結果なので、バーを直接書き換えるのではなく、タスク上書き（ジョブ作成タブの
# 「タスク上書き」と同じもの）を書き換えて、計算し直す。1回の操作が1回の Undo で戻る。

def _fresh(api):
    """編集の前提になる、最新の日程の結果。無ければ（計算中・エラー）編集させない。"""
    api.session.require_open()
    api.worker.ensure_fresh()
    if not api.worker.is_fresh():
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
    return {"moved": len(targets), "skipped": skipped, "adjusted": _adjusted(results)}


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
    return {"days": days, "adjusted": _adjusted([result])}


@handler("set_distribution_ratio")
def set_distribution_ratio(api, ratio):
    """配置（distribution_ratio。0＝最速、1＝ギリギリ）をプロジェクト設定として保存する。"""
    api.session.require_open().set_distribution_ratio(ratio)
    return True
