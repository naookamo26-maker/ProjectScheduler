"""Redmine 連携のダイアログ（ファイル → Redmine 連携…）の処理。段階1: 接続・点検・対応づけ・取得して確認
（docs/redmine_integration_design.md §11）。この段階では Redmine へは書き込まない。

- 接続設定（URL・プロジェクト・対応づけ）は `.pschedule` の redmine_config に保存する（Undo で戻せる）
- API キーは `.pschedule` に入れず、利用者ごとに OS の資格情報へ置く（redmine_sync/secrets.py）
- 保存済みのキーは、保存した接続先と同じ Redmine にだけ送る（URL を別のサーバーに変えたら入れ直してもらう。
  Remi と同じ。`code="key_required"`）
- 接続テストの失敗は、原因ごとに確認することを返す（Remi の設計書 §3.1 と同じ区別）
"""

from __future__ import annotations

from i18n import N_, tr
from redmine_sync.client import RedmineClient, normalize_url, same_server
from redmine_sync.errors import ErrorCode, RedmineError
from redmine_sync.probe import (
    DONE,
    IN_PROGRESS,
    NOT_STARTED,
    default_mapping,
    find_redmine_root,
    probe,
    project_from_url,
)
from redmine_sync.secrets import SecretStoreError, get_api_key, set_api_key
from webapp.api import handler
from webapp.session import ApiError

# 接続できなかったときの、確認すること（Remi の文言を、このアプリの言い方に合わせた）
_ERROR_HINTS = {
    ErrorCode.INVALID_URL: N_("URLが正しくありません。http:// または https:// で始まるアドレスを入力してください。"),
    ErrorCode.SSL_ERROR: N_("サーバー証明書を検証できませんでした。社内の認証局を使っている場合は、その証明書がWindowsに登録されているか確認してください。"),
    ErrorCode.PROXY_ERROR: N_("プロキシ経由で接続できませんでした。プロキシの設定を確認してください。"),
    ErrorCode.TIMEOUT: N_("サーバーから時間内に応答がありませんでした。"),
    ErrorCode.CONNECTION_FAILED: N_("サーバーに接続できませんでした。URLとネットワークを確認してください。"),
    ErrorCode.UNAUTHORIZED: N_("APIアクセスキーが正しくありません。"),
    ErrorCode.FORBIDDEN: N_("この操作を行う権限がありません。"),
    ErrorCode.NOT_FOUND: N_("見つかりませんでした。"),
    ErrorCode.UNPROCESSABLE: N_("サーバーが入力内容を受け付けませんでした。"),
    ErrorCode.SERVER_ERROR: N_("サーバーでエラーが発生しました。"),
    ErrorCode.INVALID_RESPONSE: N_("サーバーから想定外の応答がありました。"),
    ErrorCode.OTHER_HOST: N_("入力したRedmineとは別のサーバーへ移動するよう応答があったため、APIアクセスキーを守るために中止しました。移動先のURL（ブラウザーで開いたときのアドレス）を入力してください。"),
    ErrorCode.CANCELLED: N_("操作を中止しました。もう一度お試しください。"),
    ErrorCode.RATE_LIMITED: N_("サーバーへの問い合わせが多すぎるため、制限されています。しばらく待ってから再度お試しください。"),
}
_REST_DISABLED_HINT = N_("URLが正しいか確認してください。RedmineのREST APIが無効になっている可能性もあります。")


def _db(api):
    return api.session.require_open()


def _redmine_error(e: RedmineError) -> ApiError:
    if e.detail == "rest_disabled":
        hint = _REST_DISABLED_HINT
    else:
        hint = _ERROR_HINTS.get(e.code, _ERROR_HINTS[ErrorCode.INVALID_RESPONSE])
    return ApiError(tr(hint), code="redmine_" + e.code.value)


def _stored_key(base_url):
    try:
        return get_api_key(base_url)
    except SecretStoreError as e:
        raise ApiError(tr("APIアクセスキーの保存先（Windowsの資格情報）を読めませんでした。"), code="secret_store") from e


def _teams_and_milestones(db):
    return ([{"id": t["id"], "name": t["name"]} for t in db.list_teams()],
            [{"id": m["id"], "name": m["name"]} for m in db.list_milestones()])


@handler("redmine_state")
def redmine_state(api):
    """ダイアログを開いたときの内容（保存済みの接続設定と、キーが保存されているか）。"""
    db = _db(api)
    config = db.get_redmine_config()
    teams, milestones = _teams_and_milestones(db)
    has_key = False
    if config is not None:
        try:
            has_key = bool(get_api_key(config["base_url"]))
        except SecretStoreError:
            has_key = False
    return {
        "config": None if config is None else {
            "base_url": config["base_url"], "project_identifier": config["project_identifier"],
            "project_id": config["project_id"],
        },
        "has_key": has_key, "teams": teams, "milestones": milestones,
        "mapping": (config or {}).get("mapping") or {},
    }


def _resolve_key(db, url, api_key):
    """入力されたキー、無ければ保存済みのキー（保存した接続先と同じ Redmine のときだけ）。"""
    api_key = (api_key or "").strip()
    if api_key:
        return api_key
    config = db.get_redmine_config()
    try:
        same = config is not None and same_server(config["base_url"], normalize_url(url))
    except RedmineError as e:
        raise _redmine_error(e) from e
    if not same:
        raise ApiError(tr("接続先を別のサーバーに変えたときは、APIアクセスキーも入力してください。"), code="key_required")
    key = _stored_key(config["base_url"])
    if not key:
        raise ApiError(tr("APIアクセスキーを入力してください。"), code="key_required")
    return key


@handler("redmine_test")
def redmine_test(api, url, api_key, project_identifier):
    """接続テストと点検。プロジェクトの画面の URL を入れたときは、トップのアドレスとプロジェクトの
    識別子に分けて返す（画面は欄をそれに直す）。"""
    db = _db(api)
    url = (url or "").strip()
    project_identifier = (project_identifier or "").strip()
    try:
        if not project_identifier:
            project_identifier = project_from_url(url) or ""
        key = _resolve_key(db, url, api_key)
        root = find_redmine_root(url, key)
        if not project_identifier:
            raise ApiError(tr("プロジェクトの識別子を入力してください。"), code="project_required")
        client = RedmineClient(root, key)
        try:
            result = probe(client, project_identifier)
        finally:
            client.close()
    except RedmineError as e:
        raise _redmine_error(e) from e
    teams, milestones = _teams_and_milestones(db)
    config = db.get_redmine_config()
    mapping = default_mapping(result.statuses, result.categories, result.versions, teams, milestones,
                              (config or {}).get("mapping") if config and config["base_url"] == result.url else None)
    return {
        "url": result.url, "project_identifier": project_identifier, "user": result.user,
        "project": result.project, "usable": result.usable,
        "checks": [{"key": c.key, "level": c.level, "detail": c.detail} for c in result.checks],
        "statuses": result.statuses, "categories": result.categories, "versions": result.versions,
        "teams": teams, "milestones": milestones, "mapping": mapping,
    }


@handler("redmine_save")
def redmine_save(api, url, api_key, project_identifier, project_id, mapping):
    """接続設定を保存する（接続テストの後に画面が呼ぶ）。キーは入力されたときだけ保存し直す。"""
    db = _db(api)
    try:
        base_url = normalize_url(url)
    except RedmineError as e:
        raise _redmine_error(e) from e
    api_key = (api_key or "").strip()
    if api_key:
        try:
            set_api_key(base_url, api_key)
        except SecretStoreError as e:
            raise ApiError(tr("APIアクセスキーをWindowsの資格情報に保存できませんでした。"), code="secret_store") from e
    else:
        _resolve_key(db, base_url, "")  # 保存済みのキーが、この接続先に使えるか
    db.set_redmine_config(base_url, (project_identifier or "").strip(), project_id, mapping or {})
    return True


# 取得して確認（読み取りだけ）での、チケットの役割（チケットの階層から推す。§7-2）
ROLE_JOB, ROLE_TASK, ROLE_SPLIT = "job", "task", "split"
PREVIEW_LIMIT = 3000  # 一覧に載せる件数の上限（集計は全件）


@handler("redmine_preview")
def redmine_preview(api):
    """保存した接続設定でチケットを読み、対応づけの結果を一覧で返す（Redmine へは書き込まない）。

    まだチケットとタスクを結び付けていない（段階3でアプリがチケットを作る）ので、役割はチケットの階層から
    推す: 親の無いチケット＝ジョブ、その子＝タスク、さらにその下＝分割。"""
    db = _db(api)
    config = db.get_redmine_config()
    if config is None:
        raise ApiError(tr("先に接続設定を保存してください。"), code="not_configured")
    key = _stored_key(config["base_url"])
    if not key:
        raise ApiError(tr("APIアクセスキーを入力してください。"), code="key_required")
    client = RedmineClient(config["base_url"], key)
    try:
        project_id = config["project_id"] or client.project(config["project_identifier"])["id"]
        issues = client.issues(project_id)
        statuses = {s["id"]: s for s in client.issue_statuses()}
    except RedmineError as e:
        raise _redmine_error(e) from e
    finally:
        client.close()

    mapping = config.get("mapping") or {}
    status_map = mapping.get("statuses") or {}
    team_by_category = {cat: int(team) for team, cat in (mapping.get("teams") or {}).items() if cat is not None}
    ms_by_version = {ver: int(ms) for ms, ver in (mapping.get("milestones") or {}).items() if ver is not None}
    teams = {t["id"]: t["name"] for t in db.list_teams()}
    milestones = {m["id"]: m["name"] for m in db.list_milestones()}

    by_id = {i["id"]: i for i in issues}

    def depth(issue):
        d, seen = 0, set()
        while issue.get("parent") and issue["parent"]["id"] in by_id and issue["id"] not in seen:
            seen.add(issue["id"])
            issue = by_id[issue["parent"]["id"]]
            d += 1
        return d

    roles = {0: ROLE_JOB, 1: ROLE_TASK}
    rows = []
    counts = {"roles": {ROLE_JOB: 0, ROLE_TASK: 0, ROLE_SPLIT: 0},
              "states": {NOT_STARTED: 0, IN_PROGRESS: 0, DONE: 0, "unmapped": 0}}
    unmapped_statuses, unmapped_categories, unmapped_versions = set(), set(), set()
    # 親→子の順に並べる（深さ優先）
    children = {}
    for i in issues:
        parent = (i.get("parent") or {}).get("id")
        children.setdefault(parent if parent in by_id else None, []).append(i)
    order = []
    stack = list(reversed(children.get(None, [])))
    while stack:
        i = stack.pop()
        order.append(i)
        stack.extend(reversed(children.get(i["id"], [])))
    for i in order:
        d = depth(i)
        role = roles.get(d, ROLE_SPLIT)
        counts["roles"][role] += 1
        status = i.get("status") or {}
        state = status_map.get(str(status.get("id")))
        if state is None:
            unmapped_statuses.add(status.get("name", "?"))
            counts["states"]["unmapped"] += 1
        else:
            counts["states"][state] += 1
        category = i.get("category")
        team = None
        if category:
            team_id = team_by_category.get(category["id"])
            team = teams.get(team_id)
            if team is None and role != ROLE_JOB:
                unmapped_categories.add(category["name"])
        version = i.get("fixed_version")
        milestone = None
        if version:
            milestone = milestones.get(ms_by_version.get(version["id"]))
            if milestone is None:
                unmapped_versions.add(version["name"])
        if len(rows) < PREVIEW_LIMIT:
            rows.append({
                "id": i["id"], "subject": i.get("subject", ""), "depth": d, "role": role,
                "status": status.get("name", ""), "closed": bool(statuses.get(status.get("id"), {}).get("is_closed")),
                "state": state, "category": category["name"] if category else None, "team": team,
                "version": version["name"] if version else None, "milestone": milestone,
                "start_date": i.get("start_date"), "due_date": i.get("due_date"),
                "assigned_to": (i.get("assigned_to") or {}).get("name"),
            })
    return {
        "base_url": config["base_url"], "total": len(issues), "shown": len(rows), "counts": counts,
        "unmapped": {"statuses": sorted(unmapped_statuses), "categories": sorted(unmapped_categories),
                     "versions": sorted(unmapped_versions)},
        "issues": rows,
    }
