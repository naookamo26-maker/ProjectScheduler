"""
Python から画面への知らせ（docs/web_migration_plan.md 2-3）。

計算の完了など、画面の操作とは関係なく起きることを知らせる。種類は最小限:
`schedule_updated`・`db_changed`・`settings_changed`・`close_requested`・`file_dropped`（窓へファイルがドロップされた。
payload は {"path": …}）。

窓（pywebview）では `add_listener` で登録した関数が呼ばれる（`window.evaluate_js` で画面の
関数を呼ぶ）。ブラウザで開く開発用モードでは、`poll` による長めの待ち問い合わせで受け取る。
"""

import threading
import time

EVENT_TYPES = ("schedule_updated", "db_changed", "settings_changed", "close_requested", "file_dropped")

_KEEP = 200  # 古い知らせはこの件数だけ残す（画面が追いつけなかったときの取りこぼし防止）


class EventQueue:
    def __init__(self):
        self._cond = threading.Condition()
        self._events = []
        self._seq = 0
        self._listeners = []

    def add_listener(self, fn):
        """知らせが出るたびに fn(event) を呼ぶ（呼ぶスレッドは問わない）。"""
        with self._cond:
            self._listeners.append(fn)

    def emit(self, type_, payload=None):
        if type_ not in EVENT_TYPES:
            raise ValueError(f"unknown event: {type_}")
        with self._cond:
            self._seq += 1
            event = {"seq": self._seq, "type": type_, "payload": payload}
            self._events.append(event)
            del self._events[:-_KEEP]
            listeners = list(self._listeners)
            self._cond.notify_all()
        for fn in listeners:
            try:
                fn(event)
            except Exception:  # noqa: BLE001 - 受け取り側の不具合で、知らせる側を止めない
                pass
        return event

    @property
    def last_seq(self):
        with self._cond:
            return self._seq

    def poll(self, after_seq, timeout=25.0):
        """after_seq より新しい知らせを返す。無ければ timeout 秒まで待つ（無ければ空）。"""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                fresh = [e for e in self._events if e["seq"] > after_seq]
                if fresh:
                    return fresh
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._cond.wait(remaining)
