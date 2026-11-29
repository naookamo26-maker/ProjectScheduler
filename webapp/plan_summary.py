"""
計画の状態帯に出す内容（`gui/tab_gantt.py` の `plan_band_summary` の置き換え）。

全タブの上に1本だけ出す帯の、状態（未確定・確定済み・変更案）と、状態名の右に添える事実。
文言は事実だけを短く書く（docs/roadmap.md §8-9）。

変更案の「影響 ◯タスク（最大 ±◯営業日）」と、全面再計画の案内は、日程の位置（ガントの
結果）が要るので、ガントチャートタブを移すとき（P3）に加える。
"""

from datetime import date

from gui.plan_confirmation import CONFIRMED, DRAFT, UNCONFIRMED, PlanState
from i18n import tr


def plan_band_summary(db, ready):
    """帯の状態を返す。ready は日程の計算が済んでいて操作できるか。"""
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
    if not ready:
        parts.append(tr("計算中"))
    if state.global_changed:
        parts.append(tr("全体設定の変更（早まる分は全面再計画で反映）"))
    return {"status": DRAFT, "detail": tr(" ｜ ").join(parts), "ready": ready}
