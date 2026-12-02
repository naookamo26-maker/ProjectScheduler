"""Redmine 連携のテストの共通部分: 裏で動く処理（取得・送信の計画・送信）を終わるまで待つ。"""

import time


def run_task(api, start, args=(), timeout=60):
    """start（redmine_preview・redmine_push_plan）を呼び、裏の処理が終わるまで待つ。
    返り値は api.call と同じ形（{"result": …} か {"error": …, "code": …}）。"""
    r = api.call(start, list(args))
    if "error" in r:
        return r
    task = r["result"]["task"]
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        st = api.call("redmine_task_status", [task])["result"]
        if not st["running"]:
            if st["error"]:
                return {"error": st["error"]["message"], "code": st["error"]["code"]}
            return {"result": st["result"]}
        time.sleep(0.01)
    raise TimeoutError(start)


def push(api, keys, timeout=120):
    """redmine_push を呼び、送信が終わるまで待つ。{"result": {"results", "saved", "ok", "ng", ...}}"""
    r = api.call("redmine_push", [list(keys)])
    if "error" in r:
        return r
    end = time.monotonic() + timeout
    results = []
    while time.monotonic() < end:
        st = api.call("redmine_push_status", [len(results)])["result"]  # 画面と同じく、差分だけを受け取る
        results += st["results"]
        if not st["running"]:
            return {"result": {**st, "results": results}}
        time.sleep(0.05)
    raise TimeoutError("redmine_push")
