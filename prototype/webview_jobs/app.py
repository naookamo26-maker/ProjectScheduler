"""ジョブ一覧のWeb画面（WebView2）化の試作。

既存の gui/db.py（ProjectDatabase）と gui/undo_manager.py をそのまま使い、
画面だけを HTML/CSS/JS（web/）で作り直したもの。製品のコードには組み込んでいない。

    # Windows: WebView2 の窓で開く（pip install pywebview が必要）
    python prototype/webview_jobs/app.py data/Project_Schedule_Sample_GameDev_v22.pschedule

    # どのOSでも: ふつうのブラウザで開く（標準ライブラリだけで動く）
    python prototype/webview_jobs/app.py data/xxx.pschedule --browser

編集はメモリ上のDBに対して行い、「保存」を押すまでファイルは変わらない。
"""

import argparse
import json
import sys
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WEB = HERE / "web"
sys.path.insert(0, str(ROOT))

from gui.db import ProjectDatabase  # noqa: E402
from gui.undo_manager import UndoManager  # noqa: E402


def _split_tags(text):
    return [t.strip() for t in (text or "").split(",") if t.strip()]


class Api:
    """画面（JS）から呼ばれる窓口。pywebview では js_api として、
    --browser では /api/<名前> へのPOSTとして公開する。

    戻り値はすべてJSONにできる値。例外は {"error": "..."} にして返す
    （JS側でトースト表示する）。

    sqlite3 の接続は作ったスレッドでしか使えない。pywebview も http.server も
    呼び出しごとに別スレッドから来るので、DBの操作はすべて専用の1スレッド
    （_worker）に集めて順番に実行する。"""

    def __init__(self, path):
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db")
        self._worker.submit(self._open, path).result()

    def _open(self, path):
        self.db = ProjectDatabase.open_existing(path)
        self.selected_job_id = None
        self.undo = UndoManager(
            self.db,
            capture_ui_state=lambda: {"job_id": self.selected_job_id},
            restore_ui_state=self._restore_ui,
            apply_db_state=self.db.restore_state,
        )
        self.db.undo_manager = self.undo
        self.undo.mark_clean()  # 開いた直後は「保存済み」

    def _restore_ui(self, state):
        if state:
            self.selected_job_id = state.get("job_id")

    # ---- 読み取り -------------------------------------------------------

    def snapshot(self):
        db = self.db
        workflows = db.list_workflows()
        milestones = db.list_milestones()
        jobs = db.list_jobs()

        # ジョブごとのタスク数（ワークフローのタスク数）と、上書きから分かる
        # 無効・進行中・完了の数を1回ずつのクエリで集計する。
        task_count = {}
        for wf in workflows:
            task_count[wf["id"]] = len(db.list_workflow_tasks(wf["id"]))
        stats = {}
        for o in db.list_all_job_task_overrides():
            s = stats.setdefault(o["job_id"], {"inactive": 0, "in_progress": 0, "done": 0, "overrides": 0})
            s["overrides"] += 1
            if not o["is_active"]:
                s["inactive"] += 1
            elif o["status"] in ("in_progress", "done"):
                s[o["status"]] += 1
        deps_out, deps_in = {}, {}
        for d in db._conn.execute("SELECT job_id, depends_on_job_id FROM job_dependency_links"):
            deps_out[d[0]] = deps_out.get(d[0], 0) + 1
            deps_in[d[1]] = deps_in.get(d[1], 0) + 1

        rows = []
        for j in jobs:
            s = stats.get(j["id"], {"inactive": 0, "in_progress": 0, "done": 0, "overrides": 0})
            total = task_count.get(j["workflow_id"], 0)
            rows.append({
                "id": j["id"],
                "name": j["name"],
                "workflow_id": j["workflow_id"],
                "milestone_id": j["default_milestone_id"],
                "priority": j["priority"] or 0,
                "tags": _split_tags(j["tags"]),
                "tasks_active": total - s["inactive"],
                "tasks_total": total,
                "done": s["done"],
                "in_progress": s["in_progress"],
                "overrides": s["overrides"],
                "deps_out": deps_out.get(j["id"], 0),
                "deps_in": deps_in.get(j["id"], 0),
            })
        return {
            "project": Path(self.db.path).name if self.db.path else "",
            "workflows": [{"id": w["id"], "name": w["name"], "color": i % 8} for i, w in enumerate(workflows)],
            "milestones": [{"id": m["id"], "name": m["name"], "end_date": m["end_date"]} for m in milestones],
            "teams": [{"id": t["id"], "name": t["name"]} for t in db.list_teams()],
            "jobs": rows,
            "selected_job_id": self.selected_job_id,
            "undo": self.undo.undo_label() if self.undo.can_undo() else None,
            "redo": self.undo.redo_label() if self.undo.can_redo() else None,
            "dirty": not self.undo.is_clean(),
        }

    def job_detail(self, job_id):
        db = self.db
        self.selected_job_id = job_id
        tasks = db.list_job_tasks_with_overrides(job_id)
        out_links = db.list_job_dependency_links(job_id)
        in_links = [
            {"job_id": r[0], "name": r[1]}
            for r in db._conn.execute(
                "SELECT j.id, j.name FROM job_dependency_links l JOIN jobs j ON j.id = l.job_id "
                "WHERE l.depends_on_job_id = ? ORDER BY j.name", (job_id,))
        ]
        return {
            "tasks": [{
                "id": t["workflow_task_id"],
                "name": t["task_name"],
                "team": t["override_team_name"] or t["default_team_name"],
                "team_overridden": t["override_team_id"] is not None,
                "team_id": t["override_team_id"],
                "default_team": t["default_team_name"],
                "default_days": t["default_days"],
                "days": t["override_days"],
                "milestone_id": t["override_milestone_id"],
                "pin": t["start_pin_date"],
                "active": t["is_active"] is None or bool(t["is_active"]),
                "status": t["status"],
                "tags": _split_tags(t["tags"]),
            } for t in tasks],
            "depends_on": [{"job_id": l["depends_on_job_id"], "name": l["depends_on_job_name"]} for l in out_links],
            "dependents": in_links,
        }

    # ---- 書き込み（すべて @undoable なDBメソッド経由） ----------------------

    def update_job(self, job_id, field, value):
        j = next(x for x in self.db.list_jobs() if x["id"] == job_id)
        values = {
            "name": j["name"], "workflow_id": j["workflow_id"],
            "default_milestone_id": j["default_milestone_id"],
            "priority": j["priority"], "tags": j["tags"],
        }
        if field == "tags" and isinstance(value, list):
            value = ", ".join(value)
        if field == "priority":
            value = int(value or 0) or None
        if field == "default_milestone_id" and not value:
            value = None
        values[field] = value
        self.selected_job_id = job_id
        self.db.update_job(job_id, **values)
        return True

    def update_task(self, job_id, task_id, field, value):
        if field == "override_days":
            value = int(value) if value not in (None, "", 0, "0") else None
        if field in ("milestone_id", "team_id") and not value:
            value = None
        if field == "status" and value in ("", "todo"):
            value = None
        self.selected_job_id = job_id
        return self.db.update_job_task_override_fields(job_id, task_id, **{field: value})

    def add_job(self):
        wfs = self.db.list_workflows()
        if not wfs:
            raise ValueError("先に「ワークフロー設計」でワークフローを作ってください")
        names = {j["name"] for j in self.db.list_jobs()}
        name, n = "新しいジョブ", 2
        while name in names:
            name, n = f"新しいジョブ ({n})", n + 1
        self.selected_job_id = self.db.add_job(name, wfs[0]["id"], None)
        return self.selected_job_id

    def duplicate_job(self, job_id):
        self.selected_job_id = self.db.duplicate_job(job_id)
        return self.selected_job_id

    def delete_job(self, job_id):
        self.db.delete_job(job_id)
        self.selected_job_id = None
        return True

    def job_usage_count(self, job_id):
        return self.db.job_usage_count(job_id)

    def do_undo(self):
        self.undo.undo()
        return self.selected_job_id

    def do_redo(self):
        self.undo.redo()
        return self.selected_job_id

    def save(self):
        self.db.save()
        self.undo.mark_clean()
        return True

    # ---- 共通の呼び出し口 ------------------------------------------------

    def call(self, name, args):
        if name.startswith("_") or name == "call" or not callable(getattr(self, name, None)):
            return {"error": f"unknown api: {name}"}
        return self._worker.submit(self._run, name, args).result()

    def _run(self, name, args):
        try:
            return {"result": getattr(self, name)(*args)}
        except Exception as e:  # noqa: BLE001 — 画面へ理由を出すため
            return {"error": str(e)}


class _JsApi:
    """pywebview に渡すオブジェクト。公開するのは call だけにする
    （Api の属性ごと公開すると db などの内部まで JS から辿れてしまうため）。"""

    def __init__(self, api):
        self._api = api

    def call(self, name, args):
        return self._api.call(name, args)


def run_browser(api, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            rel = self.path.split("?")[0].lstrip("/") or "index.html"
            f = (WEB / rel).resolve()
            if WEB not in f.parents or not f.is_file():
                self.send_error(404)
                return
            ctype = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(f.suffix, "application/octet-stream")
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            name = self.path.rsplit("/", 1)[-1]
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            args = json.loads(body or b"[]")
            data = json.dumps(api.call(name, args), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"ブラウザで開いてください: {url}  （終了は Ctrl+C）")
    return server, url


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("project", help=".pschedule ファイル")
    p.add_argument("--browser", action="store_true", help="WebView2 ではなく既定のブラウザで開く")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--no-open", action="store_true", help="--browser 時にブラウザを自動で開かない")
    a = p.parse_args()
    api = Api(a.project)

    if a.browser:
        server, url = run_browser(api, a.port)
        if not a.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return

    import webview  # pywebview（Windows では WebView2 を使う）
    webview.create_window(
        f"ProjectScheduler（試作）- {Path(a.project).name}",
        str(WEB / "index.html"), js_api=_JsApi(api), width=1400, height=860,
    )
    webview.start()


if __name__ == "__main__":
    main()
