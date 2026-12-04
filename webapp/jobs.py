"""
ジョブ作成タブの処理（旧デスクトップ版の tab_jobs.py の置き換え。docs/web_migration_plan.md P2）。

画面（`web/js/tab_jobs.js`）は描画と入力だけを受け持ち、ルールの判断はここに置く
（旧デスクトップ版の `tab_jobs.py` の同じ判断を、Qt なしで）。

- 絞り込み・並び替えは画面側で行うので、`jobs_snapshot` は全ジョブを素直に返す
  （1900件規模でも数百 KB）
- タスク上書きの編集は `set_task_override` の1つにまとめる（日数・チーム・状態などを
  1回の Undo 単位で書き、開始固定日の稼働日補正・マイルストーンの自動調整まで行う）
- ジョブの変更でマイルストーンの整合性が崩れるときは、2段階にする。1回目は変更を
  取り消して `code="milestone_repair"` と調整の内容を返し、画面が確認したあと
  `repair=True` で呼び直す（今のダイアログ「マイルストーンの整合性を調整」と同じ）
- 変更系はすべて `@undoable` なDBメソッド（または `undo_group`）経由なので、Undo で戻せる
"""

from datetime import date, timedelta

from gui.db import normalize_name, normalize_tags, parse_tags
from gui.gantt_edit import WorkDayCalendar, format_entity_id
from gui.gantt_generator import build_display
from gui.plan_confirmation import (
    DRAFT,
    JOB_CONFIRMED,
    UNCONFIRMED,
    PlanState,
    job_plan_summary,
)
from i18n import N_, tr
from project_scheduler import _TEAM_COLOR_OVERFLOW, _TEAM_COLOR_PALETTE
from webapp.api import handler
from webapp.session import ApiError

# 進行中・完了（実績の日付で置く状態）
STARTED = ("in_progress", "done")
_STARTED_LOCK_TIP = N_("進行中・完了のタスクは実績の日付で置くので、この欄は使いません"
                       "（実績の日付は、ガントチャートのタスクの編集ウィンドウで直せます）。")
_STARTED_ACTIVE_LOCK_TIP = N_("進行中・完了のタスクは無効にできません"
                              "（実行しないことにするときは、先に状態を未着手に戻してください）。")
_INACTIVE_STATUS_LOCK_TIP = N_("無効のタスクは進行中・完了にできません（先に有効にしてください）。")

# タスク上書きの欄。画面が送ってくる名前（左）と、DB の引数名（右）
_OVERRIDE_FIELDS = {
    "is_active": "is_active", "override_days": "override_days", "milestone_id": "milestone_id",
    "team_id": "team_id", "start_pin_date": "start_pin_date", "status": "status", "tags": "tags",
}
# 編集した欄による Undo のラベル（連続して値が変わる入力は、画面が確定時に1回だけ送る）
_UNDO_LABELS = {
    "override_days": N_("タスクの日数上書きを変更"),
    "start_pin_date": N_("タスクの開始固定日を変更"),
}
_DEFAULT_UNDO_LABEL = N_("タスク上書きを変更")


def _db(api):
    return api.session.require_open()


def _job(db, job_id):
    for job in db.list_jobs():
        if job["id"] == job_id:
            return job
    raise ApiError(tr("ジョブが見つかりません"))


# -- 一覧 ---------------------------------------------------------------------------------------

@handler("jobs_snapshot")
def jobs_snapshot(api):
    """ジョブ一覧と、絞り込み・表示に要るものすべて。"""
    db = _db(api)
    state = PlanState(db)
    plan_on = state.status != UNCONFIRMED
    summary = job_plan_summary(state) if plan_on else {}
    task_tags = {}
    # 一覧の「タスク」列・概要のための集計（上書きの行から、無効・進行中・完了・上書きの数を数える）
    stats = {}
    for o in db.list_all_job_task_overrides():
        tags = parse_tags(o["tags"])
        if tags:
            task_tags.setdefault(o["job_id"], set()).update(tags)
        st = stats.setdefault(o["job_id"], {"inactive": 0, "in_progress": 0, "done": 0, "overridden": 0})
        if o["is_active"] is not None and not o["is_active"]:
            st["inactive"] += 1
        elif o["status"] in ("in_progress", "done"):
            st[o["status"]] += 1
        if any(o[k] not in (None, "") for k in (
                "is_active", "override_days", "override_milestone_id", "override_team_id", "start_pin_date", "status")):
            st["overridden"] += 1
    workflows = db.list_workflows()
    task_count = {w["id"]: len(db.list_workflow_tasks(w["id"])) for w in workflows}
    local_count = db.count_job_local_tasks()  # ジョブ固有のタスクの数
    # 依存: このジョブが待っているジョブ（waits_on）。待たれている側は画面で逆引きする
    waits_on = {}
    for link in db.list_all_job_dependency_links():
        waits_on.setdefault(link["job_id"], []).append(link["depends_on_job_id"])
    jobs = []
    for j in db.list_jobs():
        kind, changed, unconfirmed = summary.get(j["id"], (JOB_CONFIRMED, 0, 0))
        st = stats.get(j["id"], {"inactive": 0, "in_progress": 0, "done": 0, "overridden": 0})
        total = task_count.get(j["workflow_id"], 0) + local_count.get(j["id"], 0)
        jobs.append({
            "id": j["id"], "name": j["name"], "workflow_id": j["workflow_id"],
            "milestone_id": j["default_milestone_id"], "priority": j["priority"],
            "tags": j["tags"], "task_tags": sorted(task_tags.get(j["id"], ())),
            "plan": {"kind": kind, "changed": changed, "unconfirmed": unconfirmed} if plan_on else None,
            "tasks": {"total": total, "active": max(0, total - st["inactive"]), "done": st["done"],
                      "in_progress": st["in_progress"], "overridden": st["overridden"],
                      "local": local_count.get(j["id"], 0)},
            "waits_on": waits_on.get(j["id"], []),
        })
    # ワークフローの色は、ガントチャートのワークフロー別の色と同じ（登録順に固定のパレット）
    return {
        "plan_on": plan_on,
        "workflows": [{"id": w["id"], "name": w["name"],
                       "color": _TEAM_COLOR_PALETTE[i] if i < len(_TEAM_COLOR_PALETTE) else _TEAM_COLOR_OVERFLOW}
                      for i, w in enumerate(workflows)],
        "milestones": [{"id": m["id"], "name": m["name"], "end_date": m["end_date"]} for m in db.list_milestones()],
        "teams": [{"id": t["id"], "name": t["name"]} for t in db.list_teams()],
        "jobs": jobs,
    }


def _unique_default_name(existing, base):
    """「追加」の連打で名前が衝突しないよう、既存名と重ならない既定名にする。"""
    if base not in existing:
        return base
    n = 2
    while f"{base} ({n})" in existing:
        n += 1
    return f"{base} ({n})"


@handler("add_job")
def add_job(api):
    db = _db(api)
    workflows = db.list_workflows()
    if not workflows:
        raise ApiError(tr("先に「ワークフロー設計」タブでワークフローを1つ以上作成してください。"), "no_workflow")
    name = _unique_default_name({j["name"] for j in db.list_jobs()}, tr("新しいジョブ"))
    return db.add_job(name, workflows[0]["id"], None, None)


@handler("duplicate_job")
def duplicate_job(api, job_id):
    return _db(api).duplicate_job(job_id)


@handler("job_usage_count")
def job_usage_count(api, job_id):
    """このジョブを参照している件数（削除の確認に使う）。"""
    return _db(api).job_usage_count(job_id)


@handler("delete_job")
def delete_job(api, job_id):
    _db(api).delete_job(job_id)
    return True


# -- ジョブの編集 ------------------------------------------------------------------------------

def _with_milestone_repair(db, undo_label, trigger_label, change, repair):
    """change() を実行し、マイルストーンの整合性が崩れるなら確認・再調整する。
    確認が要るのに repair=False なら、変更ごと取り消して ApiError(code="milestone_repair")。
    すべて1つの Undo 単位の中で行う（取り消した場合は差し引きゼロで、Undo に積まれない）。"""
    plan = None
    with db.undo_group(undo_label):
        before = db.serialize_state()
        change()
        plan = db.plan_milestone_consistency_repair()
        if plan and not repair:
            db.restore_state(before)
        elif plan:
            db.apply_milestone_consistency_repair(plan)
    if plan and not repair:
        raise ApiError(
            tr("{trigger_label}により、以下のタスクが「先行タスクより早い締切」になってしまいます。\n"
               "先行タスクに合わせてマイルストーンを引き上げますか？\n"
               "（マイルストーン自体が先行タスクのものに差し替わります。キャンセルすると、この変更自体を取り消します）",
               trigger_label=trigger_label),
            "milestone_repair", data={"plan": plan})


@handler("update_job")
def update_job(api, job_id, fields, repair=False):
    """fields: name / workflow_id / milestone_id / priority / tags のうち、変える欄だけ。
    priority は null（未指定）か 1〜999。"""
    db = _db(api)
    job = _job(db, job_id)
    unknown = set(fields) - {"name", "workflow_id", "milestone_id", "priority", "tags"}
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    name = normalize_name(fields.get("name", job["name"]))
    workflow_id = fields.get("workflow_id", job["workflow_id"])
    milestone_id = fields.get("milestone_id", job["default_milestone_id"])
    priority = fields.get("priority", job["priority"])
    tags = normalize_tags(fields.get("tags", job["tags"]))
    if not priority:
        priority = None

    def change():
        db.update_job(job_id, name, workflow_id, milestone_id, priority, tags)

    if workflow_id != job["workflow_id"] or milestone_id != job["default_milestone_id"]:
        # 既定マイルストーン・ワークフローの変更は、タスク上書きを触らずに「先行タスクの締切 <=
        # 後続タスクの締切」を崩しうるので、確認して再調整する。
        _with_milestone_repair(db, tr("ジョブ「{name}」を変更", name=name), tr("ジョブの変更"), change, repair)
    else:
        change()
    return {"name": name, "tags": tags}


# -- タスク上書き -------------------------------------------------------------------------------

def _fmt_confirmed(row, team_names):
    """確定行の表示（開始〜終了・日数・チーム）。終了は含む日で出す。"""
    start = row["start_date"]
    end = (date.fromisoformat(row["end_date"]) - timedelta(days=1)).isoformat()
    if end[:4] == start[:4]:
        end = end[5:]  # 同じ年なら年を省く
    team = team_names.get(row["team_id"], "")
    return tr("{start}〜{end}\n{days}日  {team}", start=start, end=end, days=row["days"], team=team).rstrip()


def _locks(status, active):
    """状態と食い違う欄を編集できなくする理由（編集できる欄は None）。

    - 進行中・完了: 日程に効かない欄（進行中・完了は開始固定日、完了は日数・チームも）
    - 進行中・完了で有効: 「有効」（無効にできない）
    - 無効で未着手: 「状態」（進行中・完了にできない）
    既に食い違っている行（無効なのに進行中等）は、有効に戻す・未着手に戻すことはできる。"""
    started = status in STARTED
    return {
        "start_pin_date": tr(_STARTED_LOCK_TIP) if started else None,
        "override_days": tr(_STARTED_LOCK_TIP) if status == "done" else None,
        "team_id": tr(_STARTED_LOCK_TIP) if status == "done" else None,
        "is_active": tr(_STARTED_ACTIVE_LOCK_TIP) if started and active else None,
        "status": tr(_INACTIVE_STATUS_LOCK_TIP) if not active and status is None else None,
    }


def _plan_marks(state, job_id, row, active, team_names):
    """タスク上書きの「確定日程」列と、確定時から変わった日数・チームの表示。"""
    key = (job_id, row["workflow_task_id"])
    confirmed = state.confirmed.get(key)
    if confirmed is None:
        return {"confirmed": None}
    mark = {"confirmed": _fmt_confirmed(confirmed, team_names), "changed": False,
            "reasons": [], "days_tip": None, "team_tip": None}
    if state.status != DRAFT or key not in state.changed:
        return mark
    # 変更案: 確定時から変わった入力を赤文字にし、確定値と今の値を並べる。編集は禁止しない
    reasons = mark["reasons"]
    days_now = row["override_days"] or row["default_days"]
    if days_now != confirmed["days"]:
        mark["days_tip"] = tr("確定: {days}日 → 変更案: {days_now}日", days=confirmed["days"], days_now=days_now)
        reasons.append(mark["days_tip"])
    team_now = row["override_team_id"] or row["default_team_id"]
    if confirmed["team_id"] is not None and team_now != confirmed["team_id"]:
        mark["team_tip"] = tr("確定: {before} → 変更案: {after}",
                              before=team_names.get(confirmed["team_id"], ""), after=team_names.get(team_now, ""))
        reasons.append(mark["team_tip"])
    if not active:
        reasons.append(tr("確定後に無効にしました"))
    if key in state.draft_moves:
        reasons.append(tr("ガントで移動: 開始 {start_date} → {value}",
                          start_date=confirmed["start_date"], value=state.draft_moves[key]))
    fact = state.facts.get(key)
    if fact is not None and fact["start_date"] != confirmed["start_date"]:
        reasons.append(tr("実績の開始日: {start_date} → {value}",
                          start_date=confirmed["start_date"], value=fact["start_date"]))
    elif fact is not None and key not in state.in_progress and fact["end_date"] != confirmed["end_date"]:
        reasons.append(tr("実績の終了日が確定と違います"))
    if not reasons:
        reasons.append(tr("確定後に開始固定日・依存などが変わりました"))
    mark["changed"] = True
    return mark


@handler("job_tasks")
def job_tasks(api, job_id):
    """選択したジョブのタスク上書き（全タスク）。"""
    db = _db(api)
    job = _job(db, job_id)
    state = PlanState(db)
    plan_on = state.status != UNCONFIRMED
    team_names = {t["id"]: t["name"] for t in db.list_teams()}
    milestones = db.list_milestones()
    rows = []
    for r in db.list_job_tasks_with_overrides(job_id):
        active = True if r["is_active"] is None else bool(r["is_active"])
        # 先行タスク（同一ワークフロー内）の実効マイルストーンより早い締切のマイルストーンは、
        # 後続タスクが前倒しになってしまうので選択肢から外す。ただし設定済みの値は、下限を
        # 下回っていても必ず残す（外すと表示が実際の値と食い違う）。
        floor = db.minimum_milestone_end_date(job_id, r["workflow_task_id"])
        options = [{"id": m["id"], "name": m["name"]} for m in milestones
                   if floor is None or m["end_date"] >= floor]
        current = r["override_milestone_id"]
        if current is not None and not any(o["id"] == current for o in options):
            ms = next((m for m in milestones if m["id"] == current), None)
            if ms is not None:
                options.insert(0, {"id": ms["id"], "name": tr("{name}（要調整）", name=ms["name"])})
        rows.append({
            "id": r["workflow_task_id"], "name": r["task_name"],
            "default_team_id": r["default_team_id"], "default_team_name": r["default_team_name"],
            "default_days": r["default_days"],
            "is_active": active, "override_days": r["override_days"],
            "milestone_id": current, "milestone_options": options,
            "team_id": r["override_team_id"], "start_pin_date": r["start_pin_date"],
            "status": r["status"], "tags": r["tags"], "is_local": bool(r["is_local"]),
            "locks": _locks(r["status"], active),
            "plan": _plan_marks(state, job_id, r, active, team_names) if plan_on else None,
        })
    return {"job_id": job_id, "default_milestone_name": job["milestone_name"], "plan_on": plan_on, "tasks": rows}


@handler("set_task_override")
def set_task_override(api, job_id, task_id, fields):
    """タスク上書きの欄を書く。fields は変える欄だけ（is_active / override_days / milestone_id /
    team_id / start_pin_date / status / tags）。全欄が既定値に戻れば、上書き行を消す。

    Returns: {"raised": 先行タスクに合わせて引き上げたか, "changed": 繰り下げた後続タスクの数,
              "snapped": 休業日の固定日を直したとき {"day", "working"}}"""
    db = _db(api)
    unknown = set(fields) - set(_OVERRIDE_FIELDS)
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    row = next((r for r in db.list_job_tasks_with_overrides(job_id) if r["workflow_task_id"] == task_id), None)
    if row is None:
        raise ApiError(tr("タスクが見つかりません"))
    cur = {
        "is_active": True if row["is_active"] is None else bool(row["is_active"]),
        "override_days": row["override_days"], "milestone_id": row["override_milestone_id"],
        "team_id": row["override_team_id"], "start_pin_date": row["start_pin_date"],
        "status": row["status"] or None, "tags": row["tags"],
    }
    cur.update(fields)
    if not cur["override_days"]:
        cur["override_days"] = None  # 0 は「既定の日数を使う」
    if cur["status"] in ("", "todo"):
        cur["status"] = None
    cur["tags"] = normalize_tags(cur["tags"])
    label = next((_UNDO_LABELS[f] for f in fields if f in _UNDO_LABELS), _DEFAULT_UNDO_LABEL)

    snapped = None
    with db.undo_group(label):
        if (not cur["is_active"] or cur["override_days"] is not None or cur["milestone_id"] is not None
                or cur["team_id"] is not None or cur["start_pin_date"] is not None or cur["tags"]
                or cur["status"] is not None):
            db.upsert_job_task_override(
                job_id, task_id, is_active=cur["is_active"], override_days=cur["override_days"],
                milestone_id=cur["milestone_id"], team_id=cur["team_id"],
                start_pin_date=cur["start_pin_date"], tags=cur["tags"], status=cur["status"])
        else:
            db.clear_job_task_override(job_id, task_id)
        if "start_pin_date" in fields and cur["start_pin_date"] and cur["status"] not in STARTED:
            snapped = _snap_pin_to_working_day(db, job_id, task_id, cur)
        # このタスク自身が先行タスクの実効マイルストーンより早くなった場合は、先行タスクに合わせて
        # 引き上げる。マイルストーンを変えたときは、後続タスクが前のタスクより早いままなら繰り下げる。
        raised = db.enforce_milestone_floor(job_id, task_id)
        changed = db.cascade_milestone_to_successors(job_id, task_id)
    return {"raised": bool(raised), "changed": len(changed or ()), "snapped": snapped}


def _snap_pin_to_working_day(db, job_id, task_id, cur):
    """開始固定日が休業日なら次の稼働日へ直す。スケジューラも休業日の固定日は次の稼働日から
    始めるので、欄の値とガントのバーの位置をそろえる。"""
    day = date.fromisoformat(cur["start_pin_date"])
    team = cur["team_id"]
    if team is None:
        row = next(r for r in db.list_job_tasks_with_overrides(job_id) if r["workflow_task_id"] == task_id)
        team = row["default_team_id"]
    calendar = WorkDayCalendar.from_display(build_display(db))
    working = calendar.next_working(day, format_entity_id("TEAM", team))
    if working == day:
        return None
    db.update_job_task_override_fields(job_id, task_id, start_pin_date=working.isoformat())
    return {"day": day.isoformat(), "working": working.isoformat(),
            "message": tr("{day} は休業日のため、次の稼働日 {working} を開始固定日にしました。",
                          day=day, working=working)}


# -- 依存ジョブ ---------------------------------------------------------------------------------

@handler("job_dependencies")
def job_dependencies(api, job_id):
    """依存先ジョブごとに、タスク対応（自動／手動）を並べたもの。"""
    db = _db(api)
    pairs = db.list_external_dependencies(job_id=job_id)
    links = []
    for link in db.list_job_dependency_links(job_id):
        links.append({
            "link_id": link["id"], "target_job_id": link["depends_on_job_id"],
            "target_job_name": link["depends_on_job_name"],
            "pairs": [{
                "dep_id": _pair_ref(d), "task_name": d["task_name"], "dep_task_name": d["depends_on_task_name"],
                "auto": d["template_id"] is not None, "active": bool(d["is_active"]),
            } for d in pairs if d["depends_on_job_id"] == link["depends_on_job_id"]],
        })
    return {"job_id": job_id, "links": links}


def _pair_ref(d):
    """画面で対応を指す文字列。テンプレートから決まる対応は保存した行を持たないので、
    リンクとテンプレートの組で指す（"t{link_id}-{template_id}"）。手動の対応は "m{id}"。"""
    if d["template_id"] is not None:
        return f"t{d['link_id']}-{d['template_id']}"
    return f"m{d['id']}"


def _parse_pair_ref(ref):
    try:
        if ref.startswith("t"):
            link_id, template_id = ref[1:].split("-")
            return "auto", (int(link_id), int(template_id))
        if ref.startswith("m"):
            return "manual", int(ref[1:])
    except (AttributeError, ValueError):
        pass
    raise ApiError(tr("この依存関係は存在しません"))


@handler("dependency_candidates")
def dependency_candidates(api, job_id):
    """依存先ジョブに選べるジョブ（自分自身・既にリンク済みのジョブを除く）。"""
    db = _db(api)
    existing = {link["depends_on_job_id"] for link in db.list_job_dependency_links(job_id)}
    candidates = [j for j in db.list_jobs() if j["id"] != job_id and j["id"] not in existing]
    return {
        "workflows": [{"id": w["id"], "name": w["name"]} for w in db.list_workflows()],
        "jobs": [{"id": j["id"], "name": j["name"], "workflow_id": j["workflow_id"],
                  "workflow_name": j["workflow_name"]} for j in candidates],
        "other_jobs": sum(1 for j in db.list_jobs() if j["id"] != job_id),
    }


@handler("add_dependency_links")
def add_dependency_links(api, job_id, target_job_ids):
    """依存先ジョブをまとめて追加する（1つの Undo 単位）。追加できなかったものの理由を返す。"""
    from gui.db import ProjectDatabaseError
    db = _db(api)
    errors = []
    with db.undo_group("依存先ジョブを追加"):
        for target in target_job_ids:
            try:
                db.add_job_dependency_link(job_id, target)
            except ProjectDatabaseError as e:
                errors.append(str(e))
    return {"errors": errors}


@handler("delete_dependency_link")
def delete_dependency_link(api, link_id):
    _db(api).delete_job_dependency_link(link_id)
    return True


@handler("task_pair_choices")
def task_pair_choices(api, job_id, target_job_id):
    db = _db(api)
    job, target = _job(db, job_id), _job(db, target_job_id)
    return {
        "job_name": job["name"], "target_job_name": target["name"],
        # ジョブ固有のタスクも対応づけられる
        "tasks": [{"id": t["id"], "name": t["name"]} for t in db.list_job_tasks(job_id)],
        "dep_tasks": [{"id": t["id"], "name": t["name"]} for t in db.list_job_tasks(target_job_id)],
    }


@handler("add_task_pair")
def add_task_pair(api, job_id, task_id, target_job_id, dep_task_id):
    if None in (task_id, dep_task_id):
        raise ApiError(tr("すべての項目を選択してください。"))
    _db(api).add_external_dependency(job_id, task_id, target_job_id, dep_task_id)
    return True


@handler("delete_task_pair")
def delete_task_pair(api, dep_id):
    kind, ref = _parse_pair_ref(dep_id)
    if kind == "auto":
        raise ApiError(tr("自動生成された対応です。不要な場合は「有効」のチェックを外してください。"), "auto_pair")
    _db(api).delete_external_dependency(ref)
    return True


@handler("set_dependency_active")
def set_dependency_active(api, dep_id, active):
    kind, ref = _parse_pair_ref(dep_id)
    if kind == "auto":
        _db(api).set_template_dependency_active(*ref, bool(active))
    else:
        _db(api).set_external_dependency_active(ref, bool(active))
    return True


# -- ジョブ固有のタスク（docs/redmine_integration_design.md §13） ---------------------------------

@handler("local_task_form")
def local_task_form(api, job_id, task_id=None):
    """固有タスクの追加・変更ダイアログの中身。task_id が None なら追加。

    Returns: {"teams", "tasks"（前後に選べるこのジョブのタスク。自分は除く）,
              "name", "team_id", "days", "predecessors", "successors"}"""
    db = _db(api)
    job = _job(db, job_id)
    tasks = [t for t in db.list_job_tasks_with_overrides(job_id) if t["workflow_task_id"] != task_id]
    result = {
        "job_name": job["name"],
        "teams": [{"id": t["id"], "name": t["name"]} for t in db.list_teams()],
        "tasks": [{"id": t["workflow_task_id"], "name": t["task_name"], "is_local": bool(t["is_local"])}
                  for t in tasks],
        "name": "", "team_id": None, "days": 1, "predecessors": [], "successors": [],
    }
    if task_id is None:
        teams = result["teams"]
        result["team_id"] = teams[0]["id"] if teams else None
        return result
    task = next((t for t in db.list_job_local_tasks(job_id) if t["id"] == task_id), None)
    if task is None:
        raise ApiError(tr("このジョブの固有タスクではありません"))
    deps = db.list_job_task_dependencies(job_id)
    result.update({
        "name": task["name"], "team_id": task["team_id"], "days": task["default_days"],
        "predecessors": sorted(d["predecessor_task_id"] for d in deps if d["successor_task_id"] == task_id),
        "successors": sorted(d["successor_task_id"] for d in deps if d["predecessor_task_id"] == task_id),
    })
    return result


@handler("save_local_task")
def save_local_task(api, job_id, task_id, fields):
    """固有タスクを追加（task_id が None）・変更する。1回の Undo 単位。戻り値はタスクの id。"""
    db = _db(api)
    _job(db, job_id)
    name = normalize_name(fields.get("name") or "")
    if not name:
        raise ApiError(tr("タスク名を入力してください"))
    try:
        days = int(fields.get("days"))
    except (TypeError, ValueError):
        days = 0
    if days < 1:
        raise ApiError(tr("日数は1以上で入力してください"))
    team_id = fields.get("team_id")
    if team_id is None:
        raise ApiError(tr("チームを選んでください"))
    return db.save_job_local_task(
        job_id, task_id, name, int(team_id), days,
        predecessors=[int(t) for t in fields.get("predecessors", [])],
        successors=[int(t) for t in fields.get("successors", [])],
    )


@handler("delete_local_task")
def delete_local_task(api, job_id, task_id):
    """固有タスクを消す（前後の依存は橋渡しする）。"""
    _db(api).delete_job_local_task(job_id, task_id)
    return True
