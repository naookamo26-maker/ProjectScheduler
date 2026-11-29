"""
計画の状態帯に出す内容（旧デスクトップ版の tab_gantt.py の `plan_band_summary` の置き換え）。

全タブの上に1本だけ出す帯の、状態（未確定・確定済み・変更案）と、状態名の右に添える事実。
文言は事実だけを短く書く（docs/roadmap.md §8-9）。

変更案の「影響 ◯タスク（最大 ±◯営業日）」と全面再計画の案内は、日程の位置（ガントの結果）が要るので、
計算が済んでいる（worker に結果がある）ときだけ出す。
"""

from datetime import date

from gui.gantt_edit import WorkDayCalendar, parse_entity_id
from gui.plan_confirmation import CONFIRMED, DRAFT, UNCONFIRMED, PlanState
from i18n import tr


def draft_impact(state, df, display):
    """確定から日程が動いたタスクの数と、最大のずれ（営業日。符号付き）。"""
    calendar = WorkDayCalendar.from_display(display)
    moved, worst = 0, 0
    for job, task, start, end, team in zip(df["Job_ID"], df["Task_ID"], df["Start_Date"], df["End_Date"], df["Team_ID"]):
        key = (parse_entity_id(job), parse_entity_id(task))
        row = state.confirmed.get(key)
        if row is None or (row["start_date"], row["end_date"]) == (start.date().isoformat(), end.date().isoformat()):
            continue
        moved += 1
        shift = calendar.diff(date.fromisoformat(row["start_date"]), start.date(), team)
        if abs(shift) > abs(worst):
            worst = shift
    return moved, worst


def plan_band_summary(db, ready, worker=None, threshold=20):
    """帯の状態を返す。ready は日程の計算が済んでいて操作できるか。worker（日程の計算役）に結果があれば、
    変更案の「影響」と全面再計画の案内も出す。threshold は案内を出す影響範囲の割合（%）。"""
    state = PlanState(db)
    if state.status == UNCONFIRMED:
        return {"status": UNCONFIRMED, "detail": "", "ready": ready}
    project = db.get_project()
    if state.status == CONFIRMED:
        if project["replanned_at"] and project["replan_base_date"]:
            base = date.fromisoformat(project["replan_base_date"])
            done = date.fromisoformat(project["replanned_at"][:10])
            detail = tr("{base:%m/%d} から新計画（{done:%m/%d} 再計画）", base=base, done=done)
        else:
            detail = (project["confirmed_at"] or "")[:10]
        return {"status": CONFIRMED, "detail": detail, "ready": ready}
    # 「変更」は確定済みのタスクへの変更（削除を含む）、「未確定」は確定後に足したタスク。
    # 同じタスクを両方に数えない。
    parts = []
    if state.pending_replan:
        base = date.fromisoformat(state.pending_replan[0])
        parts.append(tr("全面再計画（{base:%m/%d} から）", base=base))
    edited = sum(1 for k in state.changed if k in state.confirmed)
    if edited:
        parts.append(tr("変更 {edited}件", edited=edited))
    unconfirmed = len(state.changed) - edited
    if unconfirmed:
        parts.append(tr("未確定のタスク {unconfirmed}件", unconfirmed=unconfirmed))
    if ready and worker is not None and worker.result_df is not None and not worker.result_df.empty:
        moved, worst = draft_impact(state, worker.result_df, worker.display)
        if moved:
            parts.append(tr("影響 {moved}タスク（最大 {sign}{days}営業日）",
                            moved=moved, sign="+" if worst >= 0 else "−", days=abs(worst)))
        # 影響範囲が全タスクの一定割合を超えたら、全面再計画を案内する（固定されたタスクの隙間に
        # 押し込むより収まりがよい可能性が高いため。§8-7）
        info = worker.plan_info
        if not state.pending_replan and info:
            percent = 100 * len(info["released"]) / len(worker.result_df)
            if percent > threshold:
                parts.append(tr("影響が全体の {percent:.0f}%（全面再計画を検討）", percent=percent))
    elif not ready:
        parts.append(tr("計算中"))
    if state.global_changed:
        parts.append(tr("全体設定の変更（早まる分は全面再計画で反映）"))
    return {"status": DRAFT, "detail": tr(" ｜ ").join(parts), "ready": ready}
