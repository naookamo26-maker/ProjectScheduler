"""接続テストと、連携に要るものの点検（docs/redmine_integration_design.md §8・§11 段階1）。

- URL の探索: プロジェクトの画面の URL などを入れてしまっても、Redmine のトップのアドレスを探す
  （出典: Remi https://github.com/naookamo26-maker/Remi 〈MIT License、同じ作者〉の
  `src/remi/api/probe.py` の candidate_roots / find_redmine_root を写した）
- 点検: API キーの持ち主・プロジェクト・カテゴリ（チームの対応先）・バージョン（マイルストーンの
  対応先）・ステータス・連携に使うカスタムフィールド（管理者だけが確かめられる）
- 対応づけの既定: 同じ名前のチーム・カテゴリ、マイルストーン・バージョンを結び、ステータスは
  終了の区分（is_closed）と並びから 未着手／進行中／完了 を決める

結果は画面の側で訳すため、文言ではなくコード（`CHECK_*`）で返す。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from redmine_sync.client import RedmineClient, normalize_url
from redmine_sync.errors import ErrorCode, RedmineError

# 連携に使うカスタムフィールドの名前（Redmine の管理者が作る。§8）
FIELD_PLAN_DAYS = "計画日数"
FIELD_PS_KEY = "PSキー"
FIELD_SYNC_ORIGIN = "同期元ID"
REQUIRED_FIELDS = (FIELD_PLAN_DAYS, FIELD_PS_KEY, FIELD_SYNC_ORIGIN)

# アプリの状態（job_task_overrides.status。None は未着手）
NOT_STARTED, IN_PROGRESS, DONE = "not_started", "in_progress", "done"

# Redmine の画面の URL に出てくる、決まった部分。ここより手前が、Redmine のトップのアドレス
_REDMINE_PATHS = frozenset({
    "projects", "issues", "versions", "users", "my", "login", "logout", "account", "admin", "groups",
    "time_entries", "activity", "search", "news", "boards", "wiki", "documents", "files", "attachments", "queries",
})
MAX_DISCOVERY_DEPTH = 6


def candidate_roots(url: str) -> list[str]:
    """入力された URL から、Redmine のトップのアドレスの候補を、試す順に返す（重複なし）。
    入力されたまま → Redmine の画面の URL の決まった部分（/projects/ など）の手前 → 区切り（/）ごとに短い方から。"""
    parts = urlsplit(normalize_url(url))
    root = f"{parts.scheme}://{parts.netloc}"
    segs = [x for x in parts.path.split("/") if x][:MAX_DISCOVERY_DEPTH]

    def join(n: int) -> str:
        return "/".join([root, *segs[:n]])

    order = [len(segs)]
    marker = next((i for i, x in enumerate(segs) if x.lower() in _REDMINE_PATHS), None)
    if marker is not None:
        order.append(marker)
    order.extend(range(len(segs) + 1))
    return list(dict.fromkeys(join(n) for n in order))


def project_from_url(url: str) -> str | None:
    """プロジェクトの画面の URL（…/projects/<識別子>/…）なら、その識別子。"""
    segs = [x for x in urlsplit(normalize_url(url)).path.split("/") if x]
    for i, s in enumerate(segs[:-1]):
        if s.lower() == "projects":
            return segs[i + 1]
    return None


def find_redmine_root(url: str, api_key: str, *, verify: bool | str = True) -> str:
    """入力された URL から Redmine のトップのアドレスを探す。候補ごとに /users/current.json を試し、
    ユーザーが返ったものを使う。404・403・JSON でない応答・5xx は次の候補へ、接続できない・証明書・
    タイムアウトなどホストそのものの失敗はそのまま返す。見つからなければ入力されたまま返す
    （接続テストが、その理由を返す）。API キーを送るのは、入力されたホストの中だけ（client が検査する）。"""
    candidates = candidate_roots(url)
    key_rejected: str | None = None
    for cand in candidates:
        client = RedmineClient(cand, api_key, verify=verify)
        try:
            if "user" in client.get_json("/users/current.json"):
                return client.base_url
        except RedmineError as e:
            if e.code == ErrorCode.UNAUTHORIZED:
                key_rejected = key_rejected or cand
            elif e.code not in (ErrorCode.NOT_FOUND, ErrorCode.FORBIDDEN, ErrorCode.INVALID_RESPONSE,
                                ErrorCode.UNPROCESSABLE, ErrorCode.SERVER_ERROR):
                raise
        finally:
            client.close()
    return key_rejected or candidates[0]


# 点検の項目（画面の側で訳す）
CHECK_PROJECT = "project"  # プロジェクトが見つかる
CHECK_CATEGORIES = "categories"  # カテゴリがある（チームの対応先）
CHECK_VERSIONS = "versions"  # バージョンがある（マイルストーンの対応先）
CHECK_FIELDS = "custom_fields"  # 連携に使うカスタムフィールドがある
CHECK_ADMIN = "admin"  # 管理者か（カスタムフィールドを確かめられるか）

OK, WARN, NG = "ok", "warn", "ng"


@dataclass
class Check:
    key: str
    level: str  # OK / WARN / NG
    detail: list[str] = field(default_factory=list)  # 足りないものの名前など


@dataclass
class ProbeResult:
    url: str
    user: dict[str, Any]
    project: dict[str, Any] | None
    statuses: list[dict[str, Any]] = field(default_factory=list)
    categories: list[dict[str, Any]] = field(default_factory=list)
    versions: list[dict[str, Any]] = field(default_factory=list)
    custom_fields: dict[str, int] = field(default_factory=dict)  # 連携に使う名前 → id（見つかったものだけ）
    checks: list[Check] = field(default_factory=list)

    @property
    def usable(self) -> bool:
        """読み取り（段階1）に進めるか（NG が無い）。"""
        return all(c.level != NG for c in self.checks)


def probe(client: RedmineClient, project_identifier: str) -> ProbeResult:
    """API キー・プロジェクトを確かめ、連携に要るものを点検する。キーの誤り・REST API が無効などは
    RedmineError で返す（/users/current.json で 403/404・JSON でない応答は、URL の誤りか REST API が無効）。"""
    try:
        user = client.current_user()
    except RedmineError as e:
        if e.code in (ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND, ErrorCode.INVALID_RESPONSE):
            raise RedmineError(ErrorCode.FORBIDDEN, e.status, "rest_disabled") from e
        raise
    result = ProbeResult(url=client.base_url, user={
        "id": user.get("id"), "login": user.get("login", ""), "admin": bool(user.get("admin")),
        "name": " ".join(p for p in (user.get("lastname"), user.get("firstname")) if p) or user.get("login", ""),
    }, project=None)
    try:
        project = client.project(project_identifier)
    except RedmineError as e:
        if e.code not in (ErrorCode.NOT_FOUND, ErrorCode.FORBIDDEN):
            raise
        result.checks.append(Check(CHECK_PROJECT, NG, [project_identifier]))
        return result
    result.project = {"id": project["id"], "name": project.get("name", ""), "identifier": project.get("identifier", "")}
    result.checks.append(Check(CHECK_PROJECT, OK, [result.project["name"]]))
    result.categories = [{"id": c["id"], "name": c["name"]} for c in project.get("issue_categories", [])]
    result.checks.append(Check(CHECK_CATEGORIES, OK if result.categories else WARN))
    result.versions = [{"id": v["id"], "name": v["name"], "due_date": v.get("due_date"), "status": v.get("status")}
                       for v in client.versions(project["id"])]
    result.checks.append(Check(CHECK_VERSIONS, OK if result.versions else WARN))
    result.statuses = [{"id": s["id"], "name": s["name"], "is_closed": bool(s.get("is_closed"))}
                       for s in client.issue_statuses()]
    # 連携に使うカスタムフィールドの id。定義の一覧は管理者しか読めないので、管理者でなければ
    # プロジェクトのチケットに載っているもの（有効なカスタムフィールドは、番号と名前つきで載る）から探す
    sampled = False
    if result.user["admin"]:
        found = {cf["name"]: cf["id"] for cf in client.custom_fields() if cf.get("name") in REQUIRED_FIELDS}
    else:
        found = {}
        sample = client.get_json("/issues.json", {"project_id": project["id"], "status_id": "*", "limit": 25})
        for issue in sample.get("issues", []):
            sampled = True
            for cf in issue.get("custom_fields") or []:
                if cf.get("name") in REQUIRED_FIELDS:
                    found.setdefault(cf["name"], cf["id"])
    result.custom_fields = found
    missing = [n for n in REQUIRED_FIELDS if n not in found]
    if not missing:
        result.checks.append(Check(CHECK_FIELDS, OK))
    elif result.user["admin"] or sampled:
        result.checks.append(Check(CHECK_FIELDS, WARN, missing))
    else:
        # 管理者でなく、チケットも無いので確かめられない（段階1の読み取りには要らない）
        result.checks.append(Check(CHECK_ADMIN, WARN))
    return result


def default_mapping(statuses, categories, versions, teams, milestones, current=None) -> dict[str, Any]:
    """対応づけの既定。current（保存済みの対応）があれば、それを優先して足りない分だけ補う。

    - ステータス: 終了の区分のものは完了、最初のもの（Redmine の既定の新規）は未着手、それ以外は進行中
    - チーム → カテゴリ、マイルストーン → バージョン: 同じ名前（前後の空白・大文字小文字を無視）
    キーは JSON に入れるので文字列（id の文字列）。値は相手の id（対応なしは None）。"""
    current = current or {}

    def key(text):
        return (text or "").strip().casefold()

    status_map = dict(current.get("statuses") or {})
    for i, s in enumerate(statuses):
        k = str(s["id"])
        if k not in status_map:
            status_map[k] = DONE if s["is_closed"] else (NOT_STARTED if i == 0 else IN_PROGRESS)
    cat_by_name = {key(c["name"]): c["id"] for c in categories}
    ver_by_name = {key(v["name"]): v["id"] for v in versions}
    team_map = dict(current.get("teams") or {})
    for t in teams:
        team_map.setdefault(str(t["id"]), cat_by_name.get(key(t["name"])))
    ms_map = dict(current.get("milestones") or {})
    for m in milestones:
        ms_map.setdefault(str(m["id"]), ver_by_name.get(key(m["name"])))
    return {"statuses": status_map, "teams": team_map, "milestones": ms_map}
