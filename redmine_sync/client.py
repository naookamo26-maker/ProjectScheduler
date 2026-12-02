"""Redmine REST API の通信（docs/redmine_integration_design.md §5-4・§9）。

- 1つの Redmine につき1つ作り、requests.Session を使い回す。タイムアウトを必ず指定する
- API キーは登録した Redmine 以外へは送らない（リダイレクトも自分で検査して追う）
- 一覧は limit/offset でページを送りながら全件を読む
- cancel() の後は送らず、通信中だった取得の結果も捨てる（止めた後に書き込ませない）

出典: Remi（https://github.com/naookamo26-maker/Remi、MIT License、同じ作者）の
`src/remi/api/client.py` の通信の骨組み（リダイレクトの検査・エラーの分類・ページ送り・中断）を
写した。画面の操作と背景の同期の譲り合い（最小間隔）は、こちらの同期が利用者の明示操作だけで
動くので持たない。Redmine の API は、連携で使うもの（チケットの作成・更新、カテゴリ・バージョン・
カスタムフィールド・ステータスの定義）に絞った。
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterator
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit

import requests

from app_version import APP_VERSION
from redmine_sync.errors import ErrorCode, RedmineError

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = (5.0, 30.0)  # (接続, 読み取り) 秒
PAGE_LIMIT = 100
MAX_REDIRECTS = 5
USER_AGENT = f"ProjectScheduler/{APP_VERSION}"


def _origin(url: str) -> tuple[str, str, int]:
    """(スキーム, ホスト, ポート)。ホストは小文字、ポートは省略時の既定値で補う。"""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    return scheme, (parts.hostname or "").lower(), parts.port or (443 if scheme == "https" else 80)


def same_server(base_url: str, url: str) -> bool:
    """API キーを付けて送ってよい接続先か: 登録した Redmine と同じスキーム・ホスト・ポート。
    同じホストへの http → https の移動（より安全になる）も許す。"""
    try:
        b, u = _origin(base_url), _origin(url)
    except ValueError:
        return False
    if b == u:
        return True
    return b[1] == u[1] and b[0] == "http" and u[0] == "https" and u[2] == 443


def normalize_url(url: str) -> str:
    """利用者が入力した URL を整える（スキームが無ければ https、末尾の / は外す）。"""
    url = (url or "").strip()
    if not url:
        raise RedmineError(ErrorCode.INVALID_URL)
    if "://" not in url:
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise RedmineError(ErrorCode.INVALID_URL)
    return url.rstrip("/")


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After（秒数、または HTTP の日時）を秒に直す。読めなければ None。"""
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _error_for_status(resp: requests.Response) -> RedmineError:
    status = resp.status_code
    detail = ""
    try:
        errors = resp.json().get("errors")
        if errors:
            detail = "; ".join(map(str, errors))
    except (ValueError, AttributeError):
        pass
    if status == 401:
        return RedmineError(ErrorCode.UNAUTHORIZED, status, detail)
    if status == 403:
        return RedmineError(ErrorCode.FORBIDDEN, status, detail)
    if status == 404:
        return RedmineError(ErrorCode.NOT_FOUND, status, detail)
    if status == 422:
        return RedmineError(ErrorCode.UNPROCESSABLE, status, detail)
    retry_after = parse_retry_after(resp.headers.get("Retry-After"))
    if status == 429:
        return RedmineError(ErrorCode.RATE_LIMITED, status, detail, retry_after=retry_after)
    if status >= 500:
        return RedmineError(ErrorCode.SERVER_ERROR, status, detail, retry_after=retry_after)
    return RedmineError(ErrorCode.INVALID_RESPONSE, status, detail)


class RedmineClient:
    def __init__(self, base_url: str, api_key: str, *, timeout: tuple[float, float] = DEFAULT_TIMEOUT,
                 verify: bool | str = True) -> None:
        """verify: 証明書の検証（requests と同じ。社内の自己署名証明書なら CA のファイルのパス）。
        プロキシは環境変数（HTTPS_PROXY など）に従う（requests の既定）。"""
        self.base_url = normalize_url(base_url)
        self.timeout = timeout
        self._lock = threading.Lock()  # 同時に送るのは1つだけ（Redmine に負荷をかけない）
        self._cancelled = threading.Event()
        s = requests.Session()
        s.headers.update({"X-Redmine-API-Key": api_key, "User-Agent": USER_AGENT, "Accept": "application/json"})
        s.verify = verify
        self.session = s

    def close(self) -> None:
        self.session.close()

    def cancel(self) -> None:
        """これ以降のリクエストを送らず、通信中の取得の結果も捨てる（CANCELLED）。どのスレッドからでもよい。"""
        self._cancelled.set()

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    # --- 低レベル -----------------------------------------------------------
    def url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        """リクエストを送る。requests のリダイレクトの自動追跡は、別のホストへ移るときに
        X-Redmine-API-Key を外さないので、自動では追わず、移動先を検査してから追う。"""
        kwargs.setdefault("timeout", self.timeout)
        kwargs["allow_redirects"] = False
        url = self.url(path)
        resp = None
        for _ in range(MAX_REDIRECTS + 1):
            if not same_server(self.base_url, url):
                log.warning("refused to send the API key to another host: %s", urlsplit(url).hostname)
                raise RedmineError(ErrorCode.OTHER_HOST, detail=urlsplit(url).hostname or "")
            resp = self._send(method, url, **kwargs)
            if not resp.is_redirect:
                break
            location = resp.headers.get("Location")
            resp.close()
            if not location or method not in ("GET", "HEAD"):
                raise RedmineError(ErrorCode.INVALID_RESPONSE, resp.status_code, "redirect")
            url = urljoin(url, location)
            kwargs.pop("params", None)  # 移動先の URL には、クエリが含まれている
        else:
            raise RedmineError(ErrorCode.INVALID_RESPONSE, resp.status_code if resp else None, "too many redirects")
        log.debug("%s %s -> %s", method, path, resp.status_code)
        if resp.status_code >= 400:
            raise _error_for_status(resp)
        return resp

    def _send(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        if self.cancelled:
            raise RedmineError(ErrorCode.CANCELLED)
        with self._lock:
            try:
                resp = self.session.request(method, url, **kwargs)
            except requests.exceptions.SSLError as e:
                raise RedmineError(ErrorCode.SSL_ERROR, detail=str(e)) from e
            except requests.exceptions.ProxyError as e:
                raise RedmineError(ErrorCode.PROXY_ERROR, detail=str(e)) from e
            except requests.exceptions.Timeout as e:
                raise RedmineError(ErrorCode.TIMEOUT, detail=str(e)) from e
            except requests.exceptions.ConnectionError as e:
                raise RedmineError(ErrorCode.CONNECTION_FAILED, detail=str(e)) from e
            except requests.exceptions.InvalidURL as e:
                raise RedmineError(ErrorCode.INVALID_URL, detail=str(e)) from e
            except requests.exceptions.RequestException as e:
                raise RedmineError(ErrorCode.CONNECTION_FAILED, detail=str(e)) from e
        if self.cancelled and method in ("GET", "HEAD"):
            # 取得した結果は捨てる。変更を送った結果は、送れたかを伝えるために返す
            resp.close()
            raise RedmineError(ErrorCode.CANCELLED)
        return resp

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = self.request("GET", path, params=params)
        return _json(resp)

    def paged(self, path: str, key: str, params: dict[str, Any] | None = None,
              progress=None) -> Iterator[dict[str, Any]]:
        """limit/offset でページを送りながら1件ずつ返す。progress(読んだ件数, 全件数) をページごとに呼ぶ。"""
        params = dict(params or {})
        offset = 0
        while True:
            params.update(limit=PAGE_LIMIT, offset=offset)
            data = self.get_json(path, params)
            items = data.get(key, [])
            yield from items
            total = data.get("total_count")
            offset += len(items)
            if progress is not None:
                progress(offset, total)
            if not items or total is None or offset >= total:
                break

    # --- 読み取り -----------------------------------------------------------
    def current_user(self) -> dict[str, Any]:
        """接続確認に使う（API キーが正しいか、管理者か）。"""
        return self.get_json("/users/current.json", {"include": "memberships"})["user"]

    def project(self, identifier: str | int, include: str = "trackers,issue_categories") -> dict[str, Any]:
        """プロジェクト（識別子または id）。カテゴリ（チームの対応先）・トラッカーも添える。"""
        return self.get_json(f"/projects/{identifier}.json", {"include": include})["project"]

    def issue_statuses(self) -> list[dict[str, Any]]:
        return self.get_json("/issue_statuses.json")["issue_statuses"]

    def trackers(self) -> list[dict[str, Any]]:
        return self.get_json("/trackers.json")["trackers"]

    def custom_fields(self) -> list[dict[str, Any]]:
        """カスタムフィールドの定義（管理者だけが読める。そうでなければ FORBIDDEN）。"""
        return self.get_json("/custom_fields.json")["custom_fields"]

    def versions(self, project_id: int) -> list[dict[str, Any]]:
        return self.get_json(f"/projects/{project_id}/versions.json")["versions"]

    def issues(self, project_id: int, *, updated_since: str | None = None, parent_id: int | None = None,
               include_closed: bool = True, progress=None) -> list[dict[str, Any]]:
        """プロジェクトのチケット。終了したものも含める（完了を取り込むため）。
        updated_since: 'YYYY-MM-DDTHH:MM:SSZ'（この日時以降に更新されたものだけ）。"""
        params: dict[str, Any] = {"project_id": project_id, "status_id": "*" if include_closed else "open",
                                  "sort": "id"}
        if updated_since:
            params["updated_on"] = ">=" + updated_since.replace("+00:00", "Z")
        if parent_id is not None:
            params["parent_id"] = parent_id
        return list(self.paged("/issues.json", "issues", params, progress))

    def issue(self, issue_id: int, include: str | None = "journals,children") -> dict[str, Any]:
        """チケット1件。journals（ステータスの変更履歴＝実績の開始日の手掛かり）と子チケットを添える。"""
        params = {"include": include} if include else None
        return self.get_json(f"/issues/{issue_id}.json", params)["issue"]

    # --- 書き込み -----------------------------------------------------------
    def create_issue(self, fields: dict[str, Any]) -> dict[str, Any]:
        """チケットを作る。fields は Redmine の issue の形（project_id・subject 必須）。作ったチケットを返す。"""
        resp = self.request("POST", "/issues.json", json={"issue": fields})
        return _json(resp)["issue"]

    def update_issue(self, issue_id: int, fields: dict[str, Any]) -> None:
        """チケットを更新する（変える項目だけを渡す）。"""
        self.request("PUT", f"/issues/{issue_id}.json", json={"issue": fields})

    def create_category(self, project_id: int, name: str) -> dict[str, Any]:
        """チケットのカテゴリを作る（プロジェクトの「チケットのカテゴリの管理」の権限が要る）。"""
        resp = self.request("POST", f"/projects/{project_id}/issue_categories.json",
                            json={"issue_category": {"name": name}})
        return _json(resp)["issue_category"]

    def create_version(self, project_id: int, name: str, due_date: str | None = None) -> dict[str, Any]:
        """バージョンを作る（プロジェクトの「バージョンの管理」の権限が要る）。"""
        data = {"name": name}
        if due_date:
            data["due_date"] = due_date
        resp = self.request("POST", f"/projects/{project_id}/versions.json", json={"version": data})
        return _json(resp)["version"]

    def update_version(self, version_id: int, fields: dict[str, Any]) -> None:
        """バージョンを更新する（変える項目だけ。name・due_date）。"""
        self.request("PUT", f"/versions/{version_id}.json", json={"version": fields})


def _json(resp: requests.Response) -> dict[str, Any]:
    try:
        return resp.json()
    except (ValueError, json.JSONDecodeError) as e:
        raise RedmineError(ErrorCode.INVALID_RESPONSE, resp.status_code, "not json") from e
