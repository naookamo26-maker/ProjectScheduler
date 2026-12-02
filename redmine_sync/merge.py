"""3者比較（docs/redmine_integration_design.md §2-1・§3・§5-1）。

項目ごとに3つの値を比べる。
- local: アプリの今の値
- remote: Redmine の今の値
- base: 前回の同期で両者が一致していた値（同期の基準値。無ければ未同期）

項目ごとに「どちらの値を採るか（正）」を決めておき、判定と正から、その項目をどう扱うかを決める。
「最後に更新した方が勝つ」は採らない（時刻は PC と Redmine でずれるうえ、勝ち負けが見えない）。
値の比較の前に normalize() で揃える（None と空文字、前後の空白、数の文字列）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class Owner(Enum):
    """その項目の正（どちらの値を採るか）。"""
    APP = "app"  # A: アプリが正（計画の構造・合意した日程）。Redmine の変更は変更案として受ける
    REDMINE = "redmine"  # R: Redmine が正（実際に起きたこと・現場の運用）
    SHARED = "shared"  # S: 双方（どちらで変えても自然なもの。状態）


class Change(Enum):
    """3つの値の比較の結果。"""
    NONE = "none"  # どちらも変わっていない
    REMOTE = "remote"  # Redmine で変わった
    LOCAL = "local"  # アプリで変わった
    SAME = "same"  # 両方で同じ値に変わった（または未同期で同じ値）
    CONFLICT = "conflict"  # 両方で違う値に変わった（または未同期で違う値）


class Action(Enum):
    """その項目の扱い。"""
    NOTHING = "nothing"
    PULL = "pull"  # Redmine の値をアプリへ取り込む
    PUSH = "push"  # アプリの値を Redmine へ送る（送信の候補）
    PROPOSE = "propose"  # Redmine の変更を、アプリの変更案の候補として見せる（A の項目。§4）
    UPDATE_BASE = "update_base"  # 値はそろっているので、基準値だけを更新する
    ASK = "ask"  # 衝突。確認画面で人が選ぶ（既定は何もしない）
    KEEP_LOCAL = "keep_local"  # Redmine が正の項目を、アプリで手直ししてある。上書きしない（§5-2）


@dataclass(frozen=True)
class FieldDecision:
    field: str
    change: Change
    action: Action
    local: Any
    remote: Any
    base: Any


def normalize(value: Any) -> Any:
    """比較用に値を揃える。None・空文字・空白だけは None、文字列は前後の空白を外す。
    整数に読める文字列は整数にする（Redmine のカスタムフィールドは値が文字列で返る）。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return int(value) if float(value).is_integer() else value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return text


_MISSING = object()


def compare(local: Any, remote: Any, base: Any = _MISSING) -> Change:
    """3つの値を比べる。base を渡さなければ未同期（初めて突き合わせる）として扱う。"""
    local, remote = normalize(local), normalize(remote)
    if base is _MISSING:
        return Change.SAME if local == remote else Change.CONFLICT
    base = normalize(base)
    local_changed, remote_changed = local != base, remote != base
    if not local_changed and not remote_changed:
        return Change.NONE
    if remote_changed and not local_changed:
        return Change.REMOTE
    if local_changed and not remote_changed:
        return Change.LOCAL
    return Change.SAME if local == remote else Change.CONFLICT


# 判定と正から、扱いを決める表
_ACTIONS = {
    Change.NONE: {Owner.APP: Action.NOTHING, Owner.REDMINE: Action.NOTHING, Owner.SHARED: Action.NOTHING},
    Change.REMOTE: {Owner.APP: Action.PROPOSE, Owner.REDMINE: Action.PULL, Owner.SHARED: Action.PULL},
    # Redmine が正の項目をアプリで変えたもの（実績の手直し）は、送らずに残す
    Change.LOCAL: {Owner.APP: Action.PUSH, Owner.REDMINE: Action.KEEP_LOCAL, Owner.SHARED: Action.PUSH},
    Change.SAME: {Owner.APP: Action.UPDATE_BASE, Owner.REDMINE: Action.UPDATE_BASE, Owner.SHARED: Action.UPDATE_BASE},
    Change.CONFLICT: {Owner.APP: Action.ASK, Owner.REDMINE: Action.KEEP_LOCAL, Owner.SHARED: Action.ASK},
}


def decide(field: str, owner: Owner, local: Any, remote: Any, base: Any = _MISSING) -> FieldDecision:
    """1項目の比較と扱い。"""
    change = compare(local, remote, base)
    return FieldDecision(field, change, _ACTIONS[change][owner], local, remote,
                         None if base is _MISSING else base)


def decide_all(owners: dict[str, Owner], local: dict[str, Any], remote: dict[str, Any],
               base: dict[str, Any] | None) -> list[FieldDecision]:
    """複数項目をまとめて。base が None なら未同期（全項目）、項目が base に無ければその項目だけ未同期。"""
    result = []
    for field, owner in owners.items():
        if base is not None and field in base:
            result.append(decide(field, owner, local.get(field), remote.get(field), base[field]))
        else:
            result.append(decide(field, owner, local.get(field), remote.get(field)))
    return result
