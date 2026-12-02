"""送信の計画（docs/redmine_integration_design.md §3・§4・§5・§7。段階3）。

アプリの確定した日程（送るもの）と、Redmine のチケット・同期の基準値から、チケットごとに何をするかを決める。
DB にも通信にも依存しない（webapp/redmine.py が材料をそろえて呼び、結果を画面に見せて、選んだものを送る）。

- 送るのは確定したタスクと、それを持つジョブだけ（§12 Q5）。ジョブのチケットを親、タスクのチケットを子にする
- 送る項目（題名・開始日・期日・計画日数・カテゴリ・バージョン）はどれもアプリが正（§3 の A）
  - アプリで変わった項目だけを送る（差分だけ。§8 の通知の量）
  - Redmine で変わった項目は上書きしない（「Redmine で変更あり」。取り込みは段階4で変更案として。§4）
  - 両方で違う値に変わった項目は衝突として送らない
- 結び付きが無いチケットは作る。ただし、同じ PS キー・同じ同期元 ID のチケットが既にあれば、作らずに
  結び付け直す（ファイルを保存しないまま閉じて結び付きを失った、などのとき。二重に作らない）
- 同期元 ID が違うチケット（別のファイルから作られた）は送らない（§7-5）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from redmine_sync.merge import Action, Owner, decide

# 送る項目（チケットの項目名。plan_days はカスタムフィールド「計画日数」）
JOB_FIELDS = ("subject", "start_date", "due_date", "fixed_version_id")
# バージョン（マイルストーンの対応先）は期日だけを送る。名前は送らない（違う名前のバージョンに
# 対応づけて運用していることがあり、送ると利用者のバージョン名を書き換えてしまうため）
VERSION_FIELDS = ("due_date",)
TASK_FIELDS = ("subject", "start_date", "due_date", "category_id", "fixed_version_id", "plan_days")

# チケットごとの扱い
CREATE = "create"  # 作る
RELINK = "relink"  # 同じ PS キーのチケットがあったので結び付け直す（必要なら更新も）
UPDATE = "update"  # アプリで変わった項目を送る
UNCHANGED = "unchanged"  # 送るものが無い（Redmine で変わった項目・衝突だけのこともある）
MISSING = "missing"  # 結び付いたチケットが Redmine で見つからない
FOREIGN = "foreign"  # 別のファイル（同期元 ID が違う）から作られたチケット


@dataclass
class FieldChange:
    field: str
    action: Action  # PUSH（送る）・PROPOSE（Redmine で変更あり）・ASK（衝突）・UPDATE_BASE など
    app: Any
    redmine: Any
    base: Any


@dataclass
class PlanItem:
    kind: str  # "job" / "task" / "version"
    job_id: int | None
    task_id: int | None
    ps_key: str
    subject: str
    action: str  # CREATE / RELINK / UPDATE / UNCHANGED / MISSING / FOREIGN
    issue_id: int | None = None
    parent_key: str | None = None  # タスクなら、親（ジョブ）の PS キー
    values: dict[str, Any] = field(default_factory=dict)  # アプリの値（作るとき・基準値に使う）
    changes: list[FieldChange] = field(default_factory=list)
    remote_updated_on: str | None = None

    @property
    def key(self) -> str:
        return self.ps_key

    @property
    def push_fields(self) -> dict[str, Any]:
        """送る項目（作るときは全項目）。"""
        if self.action == CREATE:
            return dict(self.values)
        return {c.field: c.app for c in self.changes if c.action == Action.PUSH}

    @property
    def sendable(self) -> bool:
        """送信の対象か（作る・送る項目がある・結び付け直す。結び付け直しは、送る項目が無くても
        結び付きを記録するために対象にする）。"""
        return self.action in (CREATE, UPDATE, RELINK)

    @property
    def remote_changed(self) -> list[FieldChange]:
        return [c for c in self.changes if c.action == Action.PROPOSE]

    @property
    def conflicts(self) -> list[FieldChange]:
        return [c for c in self.changes if c.action == Action.ASK]


def remote_values(issue: dict[str, Any], plan_days_field: int | None) -> dict[str, Any]:
    """Redmine のチケットから、送る項目の今の値を取り出す。"""
    cfs = {cf.get("id"): cf.get("value") for cf in issue.get("custom_fields") or []}
    return {
        "subject": issue.get("subject"),
        "start_date": issue.get("start_date"),
        "due_date": issue.get("due_date"),
        "category_id": (issue.get("category") or {}).get("id"),
        "fixed_version_id": (issue.get("fixed_version") or {}).get("id"),
        "plan_days": cfs.get(plan_days_field) if plan_days_field else None,
    }


def custom_value(issue: dict[str, Any], field_id: int | None) -> Any:
    if not field_id:
        return None
    return next((cf.get("value") for cf in issue.get("custom_fields") or [] if cf.get("id") == field_id), None)


def plan(app_items: list[dict[str, Any]], links: dict[str, dict[str, Any]], issues: dict[int, dict[str, Any]],
         base: dict[int, dict[str, Any]], *, plan_days_field: int | None, ps_key_field: int | None,
         origin_field: int | None, origin: str) -> list[PlanItem]:
    """app_items: 送るもの（ジョブを先、そのタスクを後に並べる）。各要素は
        {"kind", "job_id", "task_id", "ps_key", "parent_key", "values": {項目: 値}}
    links: {ps_key: {"link_id", "issue_id"}}（今の結び付き）
    issues: {issue_id: Redmine のチケット}（対象プロジェクトの全チケット）
    base: {link_id: {項目: 値}}（同期の基準値）"""
    by_ps_key = {}
    if ps_key_field:
        for issue in issues.values():
            value = custom_value(issue, ps_key_field)
            if value:
                by_ps_key.setdefault(str(value), issue)
    result = []
    for app in app_items:
        fields = JOB_FIELDS if app["kind"] == "job" else TASK_FIELDS
        item = PlanItem(kind=app["kind"], job_id=app["job_id"], task_id=app.get("task_id"), ps_key=app["ps_key"],
                        subject=app["values"].get("subject", ""), action=UNCHANGED,
                        parent_key=app.get("parent_key"), values={f: app["values"].get(f) for f in fields})
        link = links.get(app["ps_key"])
        issue = None
        item_base = None
        if link is not None:
            issue = issues.get(link["issue_id"])
            item.issue_id = link["issue_id"]
            if issue is None:
                item.action = MISSING
                result.append(item)
                continue
            item_base = base.get(link["link_id"], {})
        else:
            issue = by_ps_key.get(app["ps_key"])
            if issue is None:
                item.action = CREATE
                result.append(item)
                continue
            item.issue_id = issue["id"]
            item.action = RELINK
        if origin_field and custom_value(issue, origin_field) not in (None, "", origin):
            item.action = FOREIGN
            result.append(item)
            continue
        item.remote_updated_on = issue.get("updated_on")
        remote = remote_values(issue, plan_days_field)
        for f in fields:
            if item_base is not None and f in item_base:
                d = decide(f, Owner.APP, item.values[f], remote[f], item_base[f])
            else:
                d = decide(f, Owner.APP, item.values[f], remote[f])
            if d.action != Action.NOTHING:
                item.changes.append(FieldChange(f, d.action, item.values[f], remote[f], d.base))
        if item.action != RELINK:
            item.action = UPDATE if item.push_fields else UNCHANGED
        result.append(item)
    return result


def plan_versions(app_items: list[dict[str, Any]], links: dict[str, dict[str, Any]],
                  versions: dict[int, dict[str, Any]], base: dict[int, dict[str, Any]]) -> list[PlanItem]:
    """バージョンの期日の送信の計画。app_items の各要素は
        {"milestone_id", "ps_key", "version_id", "name", "values": {"due_date": …}}
    versions: {version_id: Redmine のバージョン}。作るのは接続設定の画面で行うので、ここでは作らない。"""
    result = []
    for app in app_items:
        item = PlanItem(kind="version", job_id=None, task_id=None, ps_key=app["ps_key"], subject=app["name"],
                        action=UNCHANGED, issue_id=app["version_id"],
                        values={f: app["values"].get(f) for f in VERSION_FIELDS})
        remote = versions.get(app["version_id"])
        if remote is None:
            item.action = MISSING
            result.append(item)
            continue
        item.remote_updated_on = remote.get("updated_on")
        link = links.get(app["ps_key"])
        item_base = base.get(link["link_id"], {}) if link and link["issue_id"] == app["version_id"] else None
        for f in VERSION_FIELDS:
            if item_base is not None and f in item_base:
                d = decide(f, Owner.APP, item.values[f], remote.get(f), item_base[f])
                action = d.action
            else:
                # 初めて照合する（既存のバージョンを対応づけた）とき、値が違えば送る候補にする。対応づけは
                # 利用者が選んだもので、期日はアプリが正。送信の確認で旧→新を見せてから送る（衝突にすると、
                # バージョンには解く手段が無く、いつまでも合わせられない）
                d = decide(f, Owner.APP, item.values[f], remote.get(f))
                action = Action.PUSH if d.action == Action.ASK else d.action
            if action != Action.NOTHING:
                item.changes.append(FieldChange(f, action, item.values[f], remote.get(f), d.base))
        item.action = UPDATE if item.push_fields else UNCHANGED
        result.append(item)
    return result


def base_after_push(item: PlanItem, issue_after: dict[str, Any], plan_days_field: int | None) -> dict[str, Any]:
    """送った後に記録する基準値。送った項目と、両方で同じになった項目はその値。Redmine で変わっただけの
    項目・衝突は、前の基準値のまま（無ければ記録しない）にして、次の同期でも「Redmine で変更あり」と分かるようにする。"""
    remote = remote_values(issue_after, plan_days_field) if item.kind != "version" else \
        {f: issue_after.get(f) for f in VERSION_FIELDS}
    if item.action == CREATE:
        return {f: remote[f] for f in item.values}
    result = {}
    for c in item.changes:
        if c.action in (Action.PUSH, Action.UPDATE_BASE):
            result[c.field] = remote[c.field]
        elif c.base is not None:
            result[c.field] = c.base
    for f in item.values:
        if f not in {c.field for c in item.changes}:
            result.setdefault(f, remote[f])  # 変わっていない項目は、今の値がそのまま基準値
    return result
