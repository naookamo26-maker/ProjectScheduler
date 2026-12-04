"""取り込みの計画（docs/redmine_integration_design.md §3・§5・§7-2。段階2: 状態と実績）。

Redmine のチケット（アプリが作ったタスクのチケットと、その下に担当者が作った分割）から、タスクの状態と
実績を取り込む計画を作る。DB にも通信にも依存しない（webapp/redmine.py が材料をそろえて呼ぶ）。

- 状態は双方が書いてよい項目（§3 の S）。3者比較で、Redmine で変わったものは取り込む候補、両方で違う値に
  変わったものは衝突（既定は選ばない）、アプリで変わったものは表示だけ（送信は後の段階）
- 状態はタスクのチケットと分割（深さを問わず、タスクのチケットより下のすべて）から集約する（§7-2）:
  全部完了なら完了／全部未着手なら未着手／それ以外は進行中。分割が全部閉じたのにタスクのチケットが開いた
  ままなら「完了の候補」として知らせる（担当者が親を閉じ忘れることが多いため。既定は選ばない）
- 実績は Redmine が正（§3 の R、§5-2）。開始はステータスの変更履歴で最も早く着手した時刻（履歴に無ければ、
  着手の状態で作られたチケットの作成日時）、終了は全部閉じたときの最も遅い closed_on。アプリで手直しした
  実績（基準値と違う）は上書きしない
- 状態の基準値が無い（チケットを作ってから初めて取り込む）ときは、未着手を基準値とみなす（アプリはチケットを
  既定のステータスで作るため）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from redmine_sync.merge import Action, Change, Owner, compare, decide

NOT_STARTED, IN_PROGRESS, DONE = "not_started", "in_progress", "done"
STARTED = (IN_PROGRESS, DONE)

# 基準値（redmine_sync_base）の項目名
BASE_STATUS = "status"
BASE_FACT_START = "fact_start"
BASE_FACT_END = "fact_end"
BASE_SEEN = "seen"  # 実績を作ったときの、チケット（分割を含む）の最も新しい updated_on

# 行の扱い
PULL = "pull"  # Redmine の状態・実績を取り込む
CONFLICT = "conflict"  # 状態が両方で違う値に変わった（既定は取り込まない）
LOCAL = "local"  # アプリで状態を変えた（Redmine へは送らない。表示だけ）
KEEP = "keep"  # アプリで手直しした実績が、Redmine の実績と違う（既定は残す）
DONE_CANDIDATE = "done_candidate"  # 分割が全部閉じたのに、タスクのチケットが開いたまま
UNCHANGED = "unchanged"
MISSING = "missing"  # 結び付いたチケットが Redmine で見つからない
UNMAPPED = "unmapped"  # 対応づけていないステータスのチケットがある


@dataclass
class PullItem:
    key: str
    job_id: int
    task_id: int
    link_id: int
    issue_id: int
    subject: str
    action: str = UNCHANGED
    splits: int = 0
    local_state: str = NOT_STARTED
    remote_state: str | None = None
    status_action: Action = Action.NOTHING
    local_fact: dict[str, Any] | None = None  # {"start", "end"}（end は exclusive）
    remote_fact: dict[str, Any] | None = None
    fact_action: Action = Action.NOTHING
    done_candidate: bool = False
    candidate_end: str | None = None  # 完了の候補として取り込むときの終了日（分割の最も遅い closed_on の翌日）
    seen: str | None = None
    unmapped: list[str] = field(default_factory=list)

    @property
    def selectable(self) -> bool:
        return self.action in (PULL, CONFLICT, KEEP) or self.done_candidate

    @property
    def default_selected(self) -> bool:
        return self.action == PULL

    def base_updates(self, taken: bool) -> dict[str, Any]:
        """取り込みの後に記録する基準値。taken は、この行を取り込んだか。取り込んでいない行は、両方の値が
        そろっている項目（UPDATE_BASE）だけを記録する（衝突・アプリでの変更・手直しは基準値を動かさない）。"""
        result = {}
        if taken or self.status_action in (Action.UPDATE_BASE, Action.NOTHING):
            if self.remote_state is not None:
                result[BASE_STATUS] = self.remote_state
        fact_ok = taken or self.fact_action in (Action.UPDATE_BASE, Action.NOTHING)
        if self.remote_fact is not None and fact_ok and BASE_STATUS in result:
            result[BASE_FACT_START] = self.remote_fact["start"]
            result[BASE_FACT_END] = self.remote_fact["end"]
            result[BASE_SEEN] = self.seen
        return result


def _children(issues: dict[int, dict[str, Any]]) -> dict[int, list[int]]:
    result: dict[int, list[int]] = {}
    for i in issues.values():
        parent = (i.get("parent") or {}).get("id")
        if parent is not None:
            result.setdefault(parent, []).append(i["id"])
    return result


def descendants(issue_id: int, children: dict[int, list[int]]) -> list[int]:
    """issue_id より下のチケット（深さを問わない）。"""
    result, stack, seen = [], list(children.get(issue_id, [])), {issue_id}
    while stack:
        i = stack.pop()
        if i in seen:
            continue
        seen.add(i)
        result.append(i)
        stack.extend(children.get(i, []))
    return sorted(result)


def issue_state(issue: dict[str, Any], status_map: dict[str, str]) -> str | None:
    return status_map.get(str((issue.get("status") or {}).get("id")))


def aggregate(states: list[str]) -> str:
    """チケットの状態の集約（§7-2）。"""
    if all(s == DONE for s in states):
        return DONE
    if all(s == NOT_STARTED for s in states):
        return NOT_STARTED
    return IN_PROGRESS


def to_local_date(timestamp: str | None) -> str | None:
    """Redmine の時刻（UTC の ISO 8601）→ この PC の地方時の日付。"""
    if not timestamp:
        return None
    t = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    if t.tzinfo is not None:
        t = t.astimezone()
    return t.date().isoformat()


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def seen_marker(group: list[dict[str, Any]]) -> str:
    return max((i.get("updated_on") or "") for i in group)


def started_at(issue: dict[str, Any], journals: list[dict[str, Any]] | None, status_map: dict[str, str]) -> str | None:
    """そのチケットに最初に着手した時刻。作られたときから着手の状態なら作成日時、そうでなければ
    ステータスの変更履歴で最初に着手の状態になった時刻（作られたときの状態は、最初のステータスの変更の
    「変更前」の値。変更が無ければ今の状態）。"""
    changes = [(j.get("created_on"), d) for j in sorted(journals or [], key=lambda j: j.get("created_on") or "")
               for d in j.get("details") or []
               if d.get("property") == "attr" and d.get("name") == "status_id"]
    initial = status_map.get(str(changes[0][1].get("old_value"))) if changes else issue_state(issue, status_map)
    if initial in STARTED:
        return issue.get("created_on")
    for at, d in changes:
        if status_map.get(str(d.get("new_value"))) in STARTED:
            return at
    return None


def actual_dates(group: list[dict[str, Any]], journals: dict[int, list[dict[str, Any]]],
                 status_map: dict[str, str]) -> dict[str, Any] | None:
    """タスクのチケットと分割の実績（{"start", "end"}。end は exclusive、完了していなければ None）。"""
    starts = [s for s in (started_at(i, journals.get(i["id"]), status_map) for i in group) if s]
    if not starts:
        return None
    start = to_local_date(min(starts))
    end = None
    if all(issue_state(i, status_map) == DONE for i in group):
        closed = [to_local_date(i.get("closed_on")) for i in group if i.get("closed_on")]
        if closed:
            end = max(_next_day(max(closed)), _next_day(start))
    return {"start": start, "end": end}


def needs_history(task: dict[str, Any], issues: dict[int, dict[str, Any]], base: dict[int, dict[str, Any]],
                  status_map: dict[str, str]) -> list[int]:
    """実績を作るために変更履歴を読むチケット（無ければ空）。Redmine で着手しているタスクのうち、前に実績を
    作ってからチケット（分割を含む）が更新されたものだけ（取り込みのたびに全件の履歴を読まないため）。"""
    root = issues.get(task["issue_id"])
    if root is None:
        return []
    group = [root] + [issues[i] for i in descendants(root["id"], _children(issues))]
    states = [issue_state(i, status_map) for i in group]
    if None in states or aggregate(states) not in STARTED:
        return []
    if base.get(task["link_id"], {}).get(BASE_SEEN) == seen_marker(group):
        return []
    return [i["id"] for i in group]


def plan(tasks: list[dict[str, Any]], issues: dict[int, dict[str, Any]], base: dict[int, dict[str, Any]],
         status_map: dict[str, str], journals: dict[int, list[dict[str, Any]]]) -> list[PullItem]:
    """tasks: 結び付いたタスク。各要素は
        {"key", "job_id", "task_id", "link_id", "issue_id", "subject", "status"（None・in_progress・done）,
         "fact": {"start", "end"} か None}
    issues: {issue_id: チケット}（対象プロジェクトの全チケット）
    base: {link_id: {項目: 値}}（同期の基準値）
    status_map: {ステータスの id の文字列: 状態}
    journals: {issue_id: 変更履歴}（needs_history が返したチケットの分だけ）"""
    children = _children(issues)
    result = []
    for t in tasks:
        item = PullItem(key=t["key"], job_id=t["job_id"], task_id=t["task_id"], link_id=t["link_id"],
                        issue_id=t["issue_id"], subject=t["subject"], local_state=t["status"] or NOT_STARTED,
                        local_fact=t.get("fact"))
        result.append(item)
        root = issues.get(t["issue_id"])
        if root is None:
            item.action = MISSING
            continue
        split_ids = descendants(root["id"], children)
        group = [root] + [issues[i] for i in split_ids]
        item.splits = len(split_ids)
        states = [issue_state(i, status_map) for i in group]
        if None in states:
            item.action = UNMAPPED
            item.unmapped = sorted({(i.get("status") or {}).get("name", "?")
                                    for i, s in zip(group, states) if s is None})
            continue
        item.remote_state = aggregate(states)
        item_base = base.get(t["link_id"], {})
        d = decide(BASE_STATUS, Owner.SHARED, item.local_state, item.remote_state,
                   item_base.get(BASE_STATUS, NOT_STARTED))
        item.status_action = d.action
        split_states = states[1:]
        if split_states and all(s == DONE for s in split_states) and states[0] != DONE \
                and item.local_state != DONE:
            item.done_candidate = True
            closed = [to_local_date(i.get("closed_on")) for i in group[1:] if i.get("closed_on")]
            item.candidate_end = _next_day(max(closed)) if closed else None
        if item.remote_state in STARTED:
            item.seen = seen_marker(group)
            if any(i["id"] in journals for i in group):
                item.remote_fact = actual_dates(group, journals, status_map)
            elif BASE_FACT_START in item_base:
                # 前に実績を作ってから Redmine で更新されていないので、基準値がそのまま Redmine の実績
                item.remote_fact = {"start": item_base[BASE_FACT_START], "end": item_base.get(BASE_FACT_END)}
            else:
                item.remote_fact = actual_dates(group, journals, status_map)
            if item.remote_fact is not None:
                item.fact_action = _fact_action(item, item_base)
        if item.status_action == Action.PULL:
            item.action = PULL
        elif item.status_action == Action.ASK:
            item.action = CONFLICT
        elif item.status_action == Action.PUSH:
            item.action = LOCAL
        elif item.fact_action == Action.PULL:
            item.action = PULL
        elif item.fact_action == Action.KEEP_LOCAL:
            item.action = KEEP
    return result


def _fact_action(item: PullItem, item_base: dict[str, Any]) -> Action:
    """実績の扱い。状態を取り込むなら実績も取り込む。状態がそろっているときだけ、実績を3者比較する
    （進行中は開始日だけ、完了は開始日と終了日）。
    - Redmine でだけ変わった → 取り込む
    - アプリでだけ変わった（手直し済み）→ 何もしない（上書きしない。§5-2）
    - 両方で変わった・未同期で違う → 手直しを残すのを既定にして、選べるようにする"""
    if item.status_action == Action.PULL:
        return Action.PULL
    if item.local_state != item.remote_state:
        return Action.NOTHING
    if item.local_fact is None:
        return Action.PULL
    fields = ("start", "end") if item.remote_state == DONE else ("start",)
    base_key = {"start": BASE_FACT_START, "end": BASE_FACT_END}
    changes = set()
    for f in fields:
        args = (item.local_fact.get(f), item.remote_fact.get(f))
        changes.add(compare(*args, item_base[base_key[f]]) if base_key[f] in item_base else compare(*args))
    if Change.CONFLICT in changes or (Change.LOCAL in changes and Change.REMOTE in changes):
        return Action.KEEP_LOCAL
    if Change.REMOTE in changes:
        return Action.PULL
    if Change.LOCAL in changes:
        return Action.NOTHING
    if Change.SAME in changes:
        return Action.UPDATE_BASE
    return Action.NOTHING
