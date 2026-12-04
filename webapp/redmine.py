"""Redmine 連携のダイアログ（ファイル → Redmine 連携…）の処理。段階1: 接続・点検・対応づけ・取得して確認
（docs/redmine_integration_design.md §11）。この段階では Redmine へは書き込まない。

- 接続設定（URL・プロジェクト・対応づけ）は `.pschedule` の redmine_config に保存する（Undo で戻せる）
- API キーは `.pschedule` に入れず、利用者ごとに OS の資格情報へ置く（redmine_sync/secrets.py）
- 保存済みのキーは、保存した接続先と同じ Redmine にだけ送る（URL を別のサーバーに変えたら入れ直してもらう。
  Remi と同じ。`code="key_required"`）
- 接続テストの失敗は、原因ごとに確認することを返す（Remi の設計書 §3.1 と同じ区別）
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from i18n import N_, tr
from redmine_sync.client import RedmineClient, normalize_url, same_server
from redmine_sync.errors import ErrorCode, RedmineError
from redmine_sync.probe import (
    DONE,
    FIELD_PLAN_DAYS,
    FIELD_PS_KEY,
    FIELD_SYNC_ORIGIN,
    IN_PROGRESS,
    NOT_STARTED,
    default_mapping,
    find_redmine_root,
    probe,
    project_from_url,
)
from redmine_sync import pull as pull_plan
from redmine_sync import push as push_plan
from redmine_sync.dates import end_to_due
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
    current = (config or {}).get("mapping") if config and config["base_url"] == result.url else None
    mapping = default_mapping(result.statuses, result.categories, result.versions, teams, milestones, current)
    # 連携に使うカスタムフィールドの id（定義は管理者しか読めないので、管理者が接続テストしたときに覚える）
    mapping["custom_fields"] = result.custom_fields or dict((current or {}).get("custom_fields") or {})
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


# -- 裏で動く処理（チケットの取得・送信の計画） ------------------------------------------------------
#
# 数千〜数万件のチケットを読むのは数分かかりうる。ハンドラは DB の流れで動くので、そのまま通信すると
# その間アプリ全体が固まる。そこで、すぐ分かる誤り（設定が無い等）はその場で返し、通信が要る部分は
# 裏の流れで動かす。画面は redmine_task_status で進み具合と結果を問い合わせる。

class _Task:
    def __init__(self, api, name, fn):
        self.api, self.name, self.fn = api, name, fn
        self.db = api.session.db
        self.running = True
        self.progress = {"done": 0, "total": None}
        self.result = None
        self.error = None
        self.thread = threading.Thread(target=self._run, name=f"redmine-{name}", daemon=True)

    def on_db(self, fn):
        """DB を読む・書く処理を DB の流れで行う。"""
        return self.api._db_thread.submit(fn).result()

    def set_progress(self, done, total):
        self.progress = {"done": done, "total": total}

    def _run(self):
        try:
            self.result = self.fn(self)
        except RedmineError as e:
            err = _redmine_error(e)
            self.error = {"message": str(err), "code": err.code}
        except ApiError as e:
            self.error = {"message": str(e), "code": e.code}
        except Exception as e:  # noqa: BLE001 - 画面へ理由を出すため
            self.error = {"message": str(e) or e.__class__.__name__, "code": "error"}
        finally:
            self.running = False


def _tasks(api):
    tasks = getattr(api.session, "_redmine_tasks", None)
    if tasks is None:
        tasks = {}
        setattr(api.session, "_redmine_tasks", tasks)
    return tasks


def _start_task(api, name, fn):
    current = _tasks(api).get(name)
    if current is not None and current.running:
        raise ApiError(tr("取得中です。終わるまでお待ちください。"), code="busy")
    task = _Task(api, name, fn)
    _tasks(api)[name] = task
    task.thread.start()
    return {"task": name}


@handler("redmine_task_status")
def redmine_task_status(api, name):
    """裏で動く処理の進み具合（終わっていれば結果か誤り）。"""
    task = _tasks(api).get(name)
    if task is None:
        return {"running": False, "progress": None, "result": None, "error": None}
    if task.db is not api.session.db:
        return {"running": False, "progress": None, "result": None,
                "error": {"message": tr("ファイルが替わったため、取得し直してください。"), "code": "stale"}}
    return {"running": task.running, "progress": task.progress,
            "result": None if task.running else task.result, "error": None if task.running else task.error}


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
    return _start_task(api, "preview", lambda task: _preview(task, config, key))


def _preview(task, config, key):
    """redmine_preview の裏の処理（通信はこの流れで、DB は task.on_db で読む）。"""
    db = task.db
    client = RedmineClient(config["base_url"], key)
    try:
        project_id = config["project_id"] or client.project(config["project_identifier"])["id"]
        issues = client.issues(project_id, progress=task.set_progress)
        statuses = {s["id"]: s for s in client.issue_statuses()}
    finally:
        client.close()
    return task.on_db(lambda: _preview_result(db, config, issues, statuses))


def _preview_result(db, config, issues, statuses):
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


# -- 送信（段階3。docs/redmine_integration_design.md §4・§5-4・§7） -----------------------------------
#
# 「送信の確認」: redmine_push_plan で、確定した日程と Redmine のチケット・基準値を比べて計画を作り、
# 画面に見せる。利用者が選んだものを redmine_push で送る。計画はセッションに覚えておき、送るときは
# その計画のとおりに送る（送る直前に、チケットが計画の後で更新されていないかを読み直して確かめる）。

_PLAN_ATTR = "_redmine_push_plan"


def _ps_key(job, task_id=None):
    """PS キー（チケットのカスタムフィールド「PSキー」に書く、アプリ側の識別子）。"""
    key = job["stable_key"] or f"JOB_{job['id']:03d}"
    return key if task_id is None else f"{key}:T_{task_id}"


def _app_items(db, mapping):
    """送るもの（確定したタスクと、それを持つジョブ）。ジョブを先、そのタスクを後に並べる。"""
    teams_map = mapping.get("teams") or {}
    ms_map = mapping.get("milestones") or {}
    jobs = {j["id"]: j for j in db.list_jobs()}
    rows_by_job = {}
    for r in db.list_confirmed_schedule():
        if r["job_id"] in jobs:
            rows_by_job.setdefault(r["job_id"], []).append(r)
    items = []
    for job_id in sorted(rows_by_job):
        job = jobs[job_id]
        tasks = {t["workflow_task_id"]: t for t in db.list_job_tasks_with_overrides(job_id)}
        rows = [r for r in rows_by_job[job_id]
                if r["workflow_task_id"] in tasks and tasks[r["workflow_task_id"]]["is_active"] in (None, 1, True)]
        if not rows:
            continue
        order = {tid: i for i, tid in enumerate(tasks)}
        rows.sort(key=lambda r: order.get(r["workflow_task_id"], 0))
        job_key = _ps_key(job)
        items.append({"kind": "job", "job_id": job_id, "task_id": None, "ps_key": job_key, "values": {
            "subject": job["name"], "start_date": min(r["start_date"] for r in rows),
            "due_date": end_to_due(max(r["end_date"] for r in rows)),
            "fixed_version_id": ms_map.get(str(job["default_milestone_id"])),
        }})
        for r in rows:
            t = tasks[r["workflow_task_id"]]
            ms = db.effective_milestone(job_id, r["workflow_task_id"])
            items.append({"kind": "task", "job_id": job_id, "task_id": r["workflow_task_id"],
                          "ps_key": _ps_key(job, r["workflow_task_id"]), "parent_key": job_key, "values": {
                              "subject": f"{job['name']} / {t['task_name']}", "start_date": r["start_date"],
                              "due_date": end_to_due(r["end_date"]),
                              "category_id": teams_map.get(str(r["team_id"])),
                              "fixed_version_id": ms_map.get(str(ms["milestone_id"])) if ms else None,
                              "plan_days": r["days"],
                          }})
    return items


def _version_items(db, mapping):
    """バージョンの期日として送るもの（バージョンに対応づけたマイルストーン）。アプリのマイルストーンの
    締切日は「この日より前に終える」境界（終了日 exclusive と比べる）なので、Redmine の期日（その日を
    含む）にはタスクと同じく1日戻して送る。"""
    ms_map = mapping.get("milestones") or {}
    items = []
    for m in db.list_milestones():
        version_id = ms_map.get(str(m["id"]))
        if version_id is None or not m["end_date"]:
            continue
        items.append({"milestone_id": m["id"], "ps_key": f"MS_{m['id']}", "version_id": version_id,
                      "name": m["name"], "values": {"due_date": end_to_due(m["end_date"])}})
    return items


def _links_by_ps_key(db, items):
    """今の結び付きを、送るもの（PS キー。バージョンは MS_<id>）に対応づける。"""
    key_of = {(i["kind"], i["job_id"], i["task_id"]): i["ps_key"] for i in items}
    result = {}
    for link in db.list_redmine_links():
        if link["status"] != "active" or link["role"] != "primary":
            continue
        if link["local_kind"] == "version":
            result[f"MS_{link['milestone_id']}"] = {"link_id": link["id"], "issue_id": link["issue_id"]}
            continue
        key = key_of.get((link["local_kind"], link["job_id"], link["workflow_task_id"]))
        if key is not None:
            result[key] = {"link_id": link["id"], "issue_id": link["issue_id"]}
    return result


def _push_context(api):
    db = _db(api)
    config = db.get_redmine_config()
    if config is None:
        raise ApiError(tr("先に接続設定を保存してください。"), code="not_configured")
    if not db.has_confirmation():
        raise ApiError(tr("計画を確定してから送信してください（Redmine には確定した日程だけを送ります）。"),
                       code="not_confirmed")
    fields = (config.get("mapping") or {}).get("custom_fields") or {}
    missing = [n for n in (FIELD_PLAN_DAYS, FIELD_PS_KEY, FIELD_SYNC_ORIGIN) if n not in fields]
    if missing:
        raise ApiError(tr("連携に使うカスタムフィールドがありません: {names}。Redmine の管理者が作り、管理者のAPIアクセスキーで接続テストをしてから保存し直してください。",
                          names=", ".join(missing)), code="custom_fields")
    key = _stored_key(config["base_url"])
    if not key:
        raise ApiError(tr("APIアクセスキーを入力してください。"), code="key_required")
    return db, config, fields, key


def _item_json(item, names):
    return {
        "key": item.key, "kind": item.kind, "action": item.action, "issue_id": item.issue_id,
        "subject": item.subject, "job": names.get(item.job_id), "sendable": item.sendable,
        "push": item.push_fields,
        "changes": [{"field": c.field, "action": c.action.value, "app": c.app, "redmine": c.redmine}
                    for c in item.changes if c.action.value in ("push", "propose", "ask")],
    }


@handler("redmine_push_plan")
def redmine_push_plan(api):
    """送信の計画（Redmine へは書き込まない）。チケットを読む通信は裏で行う（redmine_task_status("plan")）。"""
    db, config, fields, key = _push_context(api)
    return _start_task(api, "plan", lambda task: _push_plan(task, config, fields, key))


def _push_plan(task, config, fields, key):
    db, api = task.db, task.api
    client = RedmineClient(config["base_url"], key)
    try:
        project = client.project(config["project_id"] or config["project_identifier"])
        project_id = project["id"]
        issues = {i["id"]: i for i in client.issues(project_id, progress=task.set_progress)}
        versions = client.versions(project_id)
    finally:
        client.close()
    return task.on_db(lambda: _push_plan_result(api, db, config, fields, project, project_id, issues, versions))


def _push_plan_result(api, db, config, fields, project, project_id, issues, versions):
    items = _app_items(db, config.get("mapping") or {})
    links = _links_by_ps_key(db, items)
    base = db.redmine_sync_base()
    plan = push_plan.plan_versions(
        _version_items(db, config.get("mapping") or {}), links, {v["id"]: v for v in versions}, base,
    ) + push_plan.plan(
        items, links, issues, base,
        plan_days_field=fields[FIELD_PLAN_DAYS], ps_key_field=fields[FIELD_PS_KEY],
        origin_field=fields[FIELD_SYNC_ORIGIN], origin=config["sync_origin_id"])
    setattr(api.session, _PLAN_ATTR, {"plan": plan, "project_id": project_id, "db": id(db)})
    names = {j["id"]: j["name"] for j in db.list_jobs()}
    counts = {}
    for item in plan:
        counts[item.action] = counts.get(item.action, 0) + 1
    return {
        "base_url": config["base_url"], "counts": counts,
        "remote_changed": sum(1 for i in plan if i.remote_changed),
        "conflicts": sum(1 for i in plan if i.conflicts),
        "items": [_item_json(i, names) for i in plan],
        # カテゴリ・バージョンは id で比べるので、画面で名前を見せるための表
        "names": {"category_id": {str(c["id"]): c["name"] for c in project.get("issue_categories", [])},
                  "fixed_version_id": {str(v["id"]): v["name"] for v in versions}},
    }


def _to_redmine(fields, cf_ids, *, project_id=None, parent_id=None, ps_key=None, origin=None):
    """送る項目を Redmine の issue の形にする（計画日数・PS キー・同期元 ID はカスタムフィールド。
    値の無い項目は空文字で送る＝Redmine で空にする）。"""
    data = {}
    custom = []
    for f, v in fields.items():
        if f == "plan_days":
            custom.append({"id": cf_ids[FIELD_PLAN_DAYS], "value": "" if v is None else str(v)})
        else:
            data[f] = "" if v is None else v
    if ps_key is not None:
        custom.append({"id": cf_ids[FIELD_PS_KEY], "value": ps_key})
    if origin is not None:
        custom.append({"id": cf_ids[FIELD_SYNC_ORIGIN], "value": origin})
    if custom:
        data["custom_fields"] = custom
    if project_id is not None:
        data["project_id"] = project_id
    if parent_id is not None:
        data["parent_issue_id"] = parent_id
    return data


_JOB_ATTR = "_redmine_push_job"
# 続けても同じように失敗する（接続・キーの問題）ので、そこで止めるエラー
_FATAL = (ErrorCode.UNAUTHORIZED, ErrorCode.CONNECTION_FAILED, ErrorCode.TIMEOUT, ErrorCode.SSL_ERROR,
          ErrorCode.PROXY_ERROR)


class _PushJob:
    """裏で動く送信。通信は自分の流れで行い、結び付きの記録・ファイルの保存だけを DB の流れに頼む
    （DB の流れを通信で占有すると、送信の間アプリ全体が固まる。数千件では数十分〜数時間かかりうる）。

    Redmine の REST API にはチケットをまとめて作る口が無いので、1件ずつ送る。そのぶん何件かを同時に送る
    （オプション「Redmine に同時に送る数」）。親子の順序を守るため、バージョンとジョブ（親）を先に、
    それが済んでからタスク（子）を送る。通信の部品は1本ずつしか送らない作りなので、同時に送る流れごとに持つ。"""

    def __init__(self, api, db, config, fields, key, plan, project_id, wanted, concurrency=1):
        self.api, self.db, self.config, self.fields, self.key = api, db, config, fields, key
        self.items = [i for i in plan if i.key in wanted and i.sendable]
        self.project_id = project_id
        self.concurrency = max(1, int(concurrency))
        self.total = len(self.items)
        self.results = []
        self.ok = 0  # 成功の件数（問い合わせのたびに数え直さない）
        self.running = True
        self.cancelled = False  # 利用者が中止した
        self.stopped = False  # 続けても同じように失敗する誤り（接続・キー）で止めた
        self.saved = False
        self.lock = threading.Lock()
        self._local = threading.local()
        self._clients = []
        self.thread = threading.Thread(target=self._run, name="redmine-push", daemon=True)

    def _client(self):
        client = getattr(self._local, "client", None)
        if client is None:
            client = RedmineClient(self.config["base_url"], self.key)
            self._local.client = client
            with self.lock:
                self._clients.append(client)
        return client

    def _on_db(self, fn):
        return self.api._db_thread.submit(fn).result()

    def _record(self, *args, **kwargs):
        if self.api.session.db is not self.db:
            raise _Skip(tr("送信の途中でファイルが閉じられたため、止めました。"))
        # 1件ごとには知らせない（画面がそのたびに読み直して重くなる）。終わったときに1回だけ知らせる
        return self._on_db(lambda: self.db.record_redmine_link(*args, notify=False, **kwargs))

    def _add(self, result):
        with self.lock:
            self.results.append(result)
            self.ok += 1 if result["ok"] else 0

    def _send(self, item):
        if self.cancelled or self.stopped:
            return
        try:
            issue_id = _send_one(self._client(), self._record, item, self.fields, self.project_id,
                                 self.origin, self.issue_of, self.now)
            with self.lock:
                self.issue_of[item.key] = issue_id
            self._add({"key": item.key, "ok": True, "issue_id": issue_id, "error": None})
        except _Skip as e:
            self._add({"key": item.key, "ok": False, "issue_id": item.issue_id, "error": str(e)})
        except RedmineError as e:
            self._add({"key": item.key, "ok": False, "issue_id": item.issue_id,
                       "error": str(_redmine_error(e)) + (f" ({e.detail})" if e.detail else "")})
            if e.code in _FATAL:
                self.stopped = True

    def _run(self):
        self.origin = self.config["sync_origin_id"]
        self.now = _now()
        try:
            self.issue_of = self._on_db(lambda: {
                k: v["issue_id"] for k, v in
                _links_by_ps_key(self.db, _app_items(self.db, self.config.get("mapping") or {})).items()})
            parents = [i for i in self.items if i.kind != "task"]
            children = [i for i in self.items if i.kind == "task"]
            with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="redmine-send") as pool:
                for phase in (parents, children):
                    list(pool.map(self._send, phase))
        finally:
            for client in self._clients:
                client.close()
            if any(r["ok"] for r in self.results) and self.api.session.db is self.db:
                self._on_db(self.db.notify_change)
                try:
                    self.saved = bool(self._on_db(lambda: self.api.session.save()).get("saved"))
                except Exception:  # noqa: BLE001 - 保存できなくても、結果は画面に返す
                    self.saved = False
            self.running = False

    def cancel(self):
        """今の1件を送り終えてから止める（通信を途中で切ると、作ったチケットの結び付きを記録し損ねるため）。"""
        self.cancelled = True

    def status(self, since=0):
        with self.lock:
            results = self.results[since:]
            done = len(self.results)
            ok = self.ok
        return {"running": self.running, "total": self.total, "done": done, "ok": ok, "ng": done - ok,
                "cancelled": self.cancelled, "saved": self.saved, "results": results}


@handler("redmine_push")
def redmine_push(api, keys):
    """選んだもの（PS キーの一覧）を、直前の計画のとおりに、裏で送り始める。進み具合は
    redmine_push_status で問い合わせる。送った後はファイルを保存する（結び付きを失わないため）。
    Undo では取り消せない（Redmine への書き込みのため）。"""
    db, config, fields, key = _push_context(api)
    running = getattr(api.session, _JOB_ATTR, None)
    if running is not None and running.running:
        raise ApiError(tr("送信中です。終わるまでお待ちください。"), code="busy")
    stored = getattr(api.session, _PLAN_ATTR, None)
    if stored is None or stored["db"] != id(db):
        raise ApiError(tr("先に送信の内容を確認してください。"), code="no_plan")
    setattr(api.session, _PLAN_ATTR, None)  # 同じ計画で二度送らない
    job = _PushJob(api, db, config, fields, key, stored["plan"], stored["project_id"], set(keys),
                   concurrency=api.settings.get("redmine_concurrency"))
    setattr(api.session, _JOB_ATTR, job)
    job.thread.start()
    return {"total": job.total}


@handler("redmine_push_status")
def redmine_push_status(api, since=0):
    """送信の進み具合。results は since 件目より後の分だけ（数千件を毎回返さない）。画面の状態（未保存の印など）は
    送信が終わったときだけ添える（送信中に何度も組み立てると、DB の流れを占めて記録を待たせる）。"""
    job = getattr(api.session, _JOB_ATTR, None)
    if job is None:
        return {"running": False, "total": 0, "done": 0, "ok": 0, "ng": 0, "cancelled": False, "saved": False,
                "results": [], "state": api.app_state()}
    st = job.status(since)
    return {**st, "state": None if st["running"] else api.app_state()}


@handler("redmine_push_cancel")
def redmine_push_cancel(api):
    """送信を止める（送り終えた分は Redmine に残る）。"""
    job = getattr(api.session, _JOB_ATTR, None)
    if job is not None:
        job.cancel()
    return True


class _Skip(Exception):
    """送らずに飛ばした理由（画面に出す）。"""


def _now():
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _applied(issue, pushed, cf_ids):
    """送る直前に読んだチケットに、送った項目を重ねたもの（送った後に読み直さずに基準値を作るため）。"""
    issue = {**issue, "custom_fields": [dict(cf) for cf in issue.get("custom_fields") or []]}
    for f, v in pushed.items():
        if f == "plan_days":
            cf = next((c for c in issue["custom_fields"] if c.get("id") == cf_ids[FIELD_PLAN_DAYS]), None)
            if cf is None:
                issue["custom_fields"].append({"id": cf_ids[FIELD_PLAN_DAYS], "value": "" if v is None else str(v)})
            else:
                cf["value"] = "" if v is None else str(v)
        elif f in ("category_id", "fixed_version_id"):
            attr = "category" if f == "category_id" else "fixed_version"
            if v is None:
                issue.pop(attr, None)
            else:
                issue[attr] = {"id": v}
        else:
            issue[f] = v
    return issue


def _send_one(client, record, item, fields, project_id, origin, issue_of, now):
    """1件を送り、結び付きを記録する（record は db.record_redmine_link を DB の流れで呼ぶもの）。
    通信の回数を抑える: 作るときは1回（作ったときの応答をそのまま使う）、更新は2回（送る直前の照合と送信。
    送った後は読み直さず、照合で読んだ値に送った項目を重ねて基準値にする）。"""
    plan_days = fields[FIELD_PLAN_DAYS]
    if item.kind == "version":
        current = client.get_json(f"/versions/{item.issue_id}.json")["version"]
        if current.get("updated_on") != item.remote_updated_on:
            raise _Skip(tr("確認した後に Redmine で更新されました。もう一度確認してから送ってください。"))
        client.update_version(item.issue_id, item.push_fields)
        record("version", None, None, item.issue_id, None,
               push_plan.base_after_push(item, {**current, **item.push_fields}, None), now,
               milestone_id=int(item.ps_key.split("_", 1)[1]))
        return item.issue_id
    if item.action == push_plan.CREATE:
        parent_id = None
        if item.kind == "task":
            parent_id = issue_of.get(item.parent_key)
            if parent_id is None:
                raise _Skip(tr("親（ジョブ）のチケットがありません。ジョブも選んで送ってください。"))
        issue = client.create_issue(_to_redmine(item.push_fields, fields, project_id=project_id,
                                                parent_id=parent_id, ps_key=item.ps_key, origin=origin))
        if "custom_fields" not in issue:
            issue = client.issue(issue["id"], include=None)  # 応答に項目が足りないときだけ読み直す
    else:
        # 送る直前に読み直し、計画の後で Redmine で更新されていたら送らない（REST API には楽観的ロックが無い）
        current = client.issue(item.issue_id, include=None)
        if current.get("updated_on") != item.remote_updated_on:
            raise _Skip(tr("確認した後に Redmine で更新されました。もう一度確認してから送ってください。"))
        if push_plan.custom_value(current, fields[FIELD_SYNC_ORIGIN]) not in (None, "", origin):
            raise _Skip(tr("別のファイルから作られたチケットなので送りません。"))
        data = item.push_fields
        # 結び付け直すチケットに同期元 ID が無ければ、このファイルのものとして書く
        needs_origin = (item.action == push_plan.RELINK
                        and not push_plan.custom_value(current, fields[FIELD_SYNC_ORIGIN]))
        if data or needs_origin:
            client.update_issue(item.issue_id, _to_redmine(data, fields, origin=origin if needs_origin else None))
        issue = _applied(current, data, fields)
    record(
        item.kind, item.job_id, item.task_id, issue["id"], issue.get("updated_on") if item.action == push_plan.CREATE else None,
        push_plan.base_after_push(item, issue, plan_days), now)
    return issue["id"]


# -- カテゴリ・バージョンを Redmine に作る（接続設定の画面から。プロジェクトの管理の権限が要る） --------------

@handler("redmine_create_targets")
def redmine_create_targets(api, url, api_key, project_identifier, team_ids, milestone_ids):
    """対応の無いチームをカテゴリとして、マイルストーンをバージョンとして、同じ名前で Redmine に作る。
    バージョンの期日はマイルストーンの締切（送信と同じく1日戻す）。作ったバージョンは結び付きと期日の
    基準値を記録する（次の送信で期日の差分が分かるように）。対応づけの保存は、画面の「保存」で行う。

    Returns: {"teams": {team_id: category_id}, "milestones": {milestone_id: version_id},
              "categories", "versions"（作った後の一覧）, "errors": [文言]}"""
    db = _db(api)
    key = _resolve_key(db, url, api_key)
    teams = {t["id"]: t for t in db.list_teams()}
    milestones = {m["id"]: m for m in db.list_milestones()}
    created = {"teams": {}, "milestones": {}}
    errors = []
    client = RedmineClient(normalize_url(url), key)
    try:
        project = client.project(project_identifier)
        for team_id in team_ids:
            team = teams.get(team_id)
            if team is None:
                continue
            try:
                created["teams"][str(team_id)] = client.create_category(project["id"], team["name"])["id"]
            except RedmineError as e:
                errors.append(tr("カテゴリ「{name}」: {reason}", name=team["name"], reason=str(_redmine_error(e))))
        now = _now()
        for ms_id in milestone_ids:
            m = milestones.get(ms_id)
            if m is None:
                continue
            due = end_to_due(m["end_date"]) if m["end_date"] else None
            try:
                v = client.create_version(project["id"], m["name"], due)
            except RedmineError as e:
                errors.append(tr("バージョン「{name}」: {reason}", name=m["name"], reason=str(_redmine_error(e))))
                continue
            created["milestones"][str(ms_id)] = v["id"]
            after = client.get_json(f"/versions/{v['id']}.json")["version"]
            db.record_redmine_link("version", None, None, v["id"], after.get("updated_on"),
                                   {"due_date": after.get("due_date")}, now, milestone_id=ms_id)
        project = client.project(project["id"])
        versions = client.versions(project["id"])
    except RedmineError as e:
        raise _redmine_error(e) from e
    finally:
        client.close()
    return {
        **created, "errors": errors,
        "categories": [{"id": c["id"], "name": c["name"]} for c in project.get("issue_categories", [])],
        "versions": [{"id": v["id"], "name": v["name"], "due_date": v.get("due_date"), "status": v.get("status")}
                     for v in versions],
    }


# -- 取り込み（段階2。docs/redmine_integration_design.md §3・§5・§7-2） ---------------------------------
#
# 「取り込みの確認」: redmine_pull_plan で、結び付いたタスクのチケット（と、その下の分割）の状態・実績を
# アプリの値・基準値と比べて計画を作り、画面に見せる。利用者が選んだものを redmine_pull_apply で取り込む
# （Undo 1単位）。基準値は Undo の外で記録する（§5-3）。Redmine へは書き込まない。

_PULL_ATTR = "_redmine_pull_plan"


def _pull_tasks(db):
    """結び付いたタスク（アプリが作ったタスクのチケットとの結び付きが有効なもの）と、今の状態・実績。"""
    jobs = {j["id"]: j for j in db.list_jobs()}
    facts = {(f["job_id"], f["workflow_task_id"]): f for f in db.list_task_facts()}
    tasks_of = {}
    result = []
    for link in db.list_redmine_links():
        if link["local_kind"] != "task" or link["role"] != "primary" or link["status"] != "active":
            continue
        job = jobs.get(link["job_id"])
        if job is None or link["workflow_task_id"] is None:
            continue
        if job["id"] not in tasks_of:
            tasks_of[job["id"]] = {t["workflow_task_id"]: t for t in db.list_job_tasks_with_overrides(job["id"])}
        task = tasks_of[job["id"]].get(link["workflow_task_id"])
        if task is None:
            continue
        fact = facts.get((job["id"], task["workflow_task_id"]))
        result.append({
            "key": _ps_key(job, task["workflow_task_id"]), "job_id": job["id"], "task_id": task["workflow_task_id"],
            "link_id": link["id"], "issue_id": link["issue_id"], "subject": f"{job['name']} / {task['task_name']}",
            "status": task["status"] or None,
            "fact": {"start": fact["start_date"], "end": fact["end_date"]} if fact else None,
        })
    return result


@handler("redmine_pull_plan")
def redmine_pull_plan(api):
    """取り込みの計画（Redmine へは書き込まない）。チケットを読む通信は裏で行う（redmine_task_status("pull")）。"""
    db = _db(api)
    config = db.get_redmine_config()
    if config is None:
        raise ApiError(tr("先に接続設定を保存してください。"), code="not_configured")
    key = _stored_key(config["base_url"])
    if not key:
        raise ApiError(tr("APIアクセスキーを入力してください。"), code="key_required")
    return _start_task(api, "pull", lambda task: _pull_plan(task, config, key))


def _pull_plan(task, config, key):
    db, api = task.db, task.api
    tasks, base = task.on_db(lambda: (_pull_tasks(db), db.redmine_sync_base()))
    status_map = (config.get("mapping") or {}).get("statuses") or {}
    client = RedmineClient(config["base_url"], key)
    try:
        project_id = config["project_id"] or client.project(config["project_identifier"])["id"]
        issues = {i["id"]: i for i in client.issues(project_id, progress=task.set_progress)}
        # 実績を作るのに要るチケットだけ、変更履歴を1件ずつ読む
        wanted = sorted({i for t in tasks for i in pull_plan.needs_history(t, issues, base, status_map)})
        journals = {}
        for n, issue_id in enumerate(wanted, 1):
            journals[issue_id] = client.issue(issue_id, include="journals").get("journals") or []
            task.set_progress(n, len(wanted))
    finally:
        client.close()
    items = pull_plan.plan(tasks, issues, base, status_map, journals)
    return task.on_db(lambda: _pull_plan_result(api, db, config, items))


def _pull_item_json(item):
    return {
        "key": item.key, "action": item.action, "issue_id": item.issue_id, "subject": item.subject,
        "splits": item.splits, "local_state": item.local_state, "remote_state": item.remote_state,
        "local_fact": item.local_fact, "remote_fact": item.remote_fact,
        "fact_pull": item.fact_action.value == "pull",
        "done_candidate": item.done_candidate, "candidate_end": item.candidate_end,
        "unmapped": item.unmapped, "selectable": item.selectable, "selected": item.default_selected,
    }


def _pull_plan_result(api, db, config, items):
    setattr(api.session, _PULL_ATTR, {"plan": items, "db": id(db)})
    counts = {}
    for item in items:
        counts[item.action] = counts.get(item.action, 0) + 1
    return {
        "base_url": config["base_url"], "total": len(items), "counts": counts,
        "done_candidates": sum(1 for i in items if i.done_candidate),
        "items": [_pull_item_json(i) for i in items],
    }


@handler("redmine_pull_apply")
def redmine_pull_apply(api, keys, done_keys=()):
    """選んだもの（PS キーの一覧）を、直前の計画のとおりに取り込む（Undo 1単位）。done_keys は「完了の候補」
    を完了として取り込むもの。計画の後でアプリの状態が変わったタスクは取り込まない（取得し直してもらう）。
    両方の値がそろっている項目の基準値も、ここで記録する。

    Returns: {"applied": 取り込んだ数, "skipped": [{"key", "subject"}]（計画の後に変わったもの）}"""
    db = _db(api)
    stored = getattr(api.session, _PULL_ATTR, None)
    if stored is None or stored["db"] != id(db):
        raise ApiError(tr("先に取り込みの内容を確認してください。"), code="no_plan")
    setattr(api.session, _PULL_ATTR, None)  # 同じ計画で二度取り込まない
    keys, done_keys = set(keys), set(done_keys)
    now_status = {(t["job_id"], t["task_id"]): t["status"] or pull_plan.NOT_STARTED for t in _pull_tasks(db)}
    applied, skipped, base = 0, [], {}
    with db.undo_group("Redmine から取り込む"):
        for item in stored["plan"]:
            current = now_status.get((item.job_id, item.task_id))
            if current != item.local_state:
                if item.key in keys or item.key in done_keys:
                    skipped.append({"key": item.key, "subject": item.subject})
                continue
            as_done = item.key in done_keys and item.done_candidate
            taken = as_done or (item.key in keys and item.selectable and item.action != pull_plan.LOCAL)
            if taken:
                _take(db, item, as_done)
                applied += 1
            values = item.base_updates(taken)
            if values:
                base[item.link_id] = values
    db.store_redmine_sync_base(base, _now())
    return {"applied": applied, "skipped": skipped}


def _take(db, item, as_done):
    """1件を取り込む: Redmine の状態にし、実績を Redmine の値にする。"""
    target = pull_plan.DONE if as_done else item.remote_state
    if target != item.local_state:
        db.update_job_task_override_fields(item.job_id, item.task_id,
                                           status=None if target == pull_plan.NOT_STARTED else target)
    fact = item.remote_fact
    if target not in pull_plan.STARTED or fact is None or not fact.get("start"):
        return
    end = fact.get("end") if target == pull_plan.DONE else None
    if as_done and item.candidate_end:
        end = max(item.candidate_end, end or item.candidate_end)
    if end is not None and end <= fact["start"]:
        end = None  # 開始日より前に閉じた（日付の付け違い）なら、終了日は開始日の翌日にする（update_task_fact）
    db.update_task_fact(item.job_id, item.task_id, fact["start"], end)
