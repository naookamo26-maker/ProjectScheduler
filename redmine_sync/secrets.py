"""Redmine の API キーの保存（docs/redmine_integration_design.md §9）。

`.pschedule` には入れず（人に渡すファイルなので）、利用者ごとに OS の資格情報（Windows では
資格情報マネージャー）へ keyring で置く。キーは接続先（スキーム・ホスト・ポートとパス）ごとに持つ。
同じ Redmine に繋ぐファイルが複数あっても、キーは1つでよい。

出典: Remi（https://github.com/naookamo26-maker/Remi、MIT License、同じ作者）の
`src/remi/store/secrets.py` と同じ考え方（キーはサーバーごとに keyring へ）。
"""

from __future__ import annotations

import keyring
import keyring.errors

from redmine_sync.client import normalize_url

SERVICE = "ProjectScheduler Redmine"


class SecretStoreError(Exception):
    """OS の資格情報に読み書きできない（保存先が無い環境など）。"""


def _user(base_url: str) -> str:
    return normalize_url(base_url).lower()


def get_api_key(base_url: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, _user(base_url))
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(str(e)) from e


def set_api_key(base_url: str, api_key: str) -> None:
    try:
        keyring.set_password(SERVICE, _user(base_url), api_key)
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(str(e)) from e


def delete_api_key(base_url: str) -> None:
    try:
        keyring.delete_password(SERVICE, _user(base_url))
    except keyring.errors.PasswordDeleteError:
        pass
    except keyring.errors.KeyringError as e:
        raise SecretStoreError(str(e)) from e
