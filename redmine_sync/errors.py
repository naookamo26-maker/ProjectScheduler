"""Redmine との通信のエラー。

文字列ではなくエラーコードで返し、表示用の文言は画面の側で訳す。
出典: Remi（https://github.com/naookamo26-maker/Remi、MIT License、同じ作者）の
`src/remi/api/errors.py` を写し、使わないコード（添付の上限・REST 無効の判定）を除いた。
"""

from __future__ import annotations

from enum import Enum


class ErrorCode(Enum):
    INVALID_URL = "invalid_url"
    SSL_ERROR = "ssl_error"
    PROXY_ERROR = "proxy_error"
    TIMEOUT = "timeout"
    CONNECTION_FAILED = "connection_failed"
    UNAUTHORIZED = "unauthorized"  # 401: API キーが誤っている
    FORBIDDEN = "forbidden"  # 403: 権限がない（REST API が無効のときもこれ）
    NOT_FOUND = "not_found"  # 404
    UNPROCESSABLE = "unprocessable"  # 422: 入力内容のエラー（ステータスの遷移制限など）
    SERVER_ERROR = "server_error"  # 5xx
    INVALID_RESPONSE = "invalid_response"  # JSON でない応答など
    OTHER_HOST = "other_host"  # 登録した Redmine 以外へ API キーを送ろうとした（リダイレクトなど）
    CANCELLED = "cancelled"  # 止めたので、送らなかった・結果を捨てた
    RATE_LIMITED = "rate_limited"  # 429


class RedmineError(Exception):
    def __init__(self, code: ErrorCode, status: int | None = None, detail: str = "",
                 retry_after: float | None = None) -> None:
        super().__init__(f"{code.value} (status={status}) {detail}".strip())
        self.code = code
        self.status = status
        self.detail = detail
        self.retry_after = retry_after  # サーバーが Retry-After で指定した待ち時間（秒）

    @property
    def retryable(self) -> bool:
        """時間を置けば通りうる失敗か（送信の一覧で「もう一度」を出すかに使う）。"""
        return self.code in (
            ErrorCode.TIMEOUT, ErrorCode.CONNECTION_FAILED, ErrorCode.PROXY_ERROR,
            ErrorCode.SERVER_ERROR, ErrorCode.RATE_LIMITED,
        )
