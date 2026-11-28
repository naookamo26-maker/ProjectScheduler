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
import contextlib
import io
import json
import sys
import time
from datetime import date
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    # PyInstaller の .exe: 画面ファイルは展開先の一時フォルダ（sys._MEIPASS）に同梱している
    WEB = Path(sys._MEIPASS) / "web"
else:
    WEB = HERE / "web"
    sys.path.insert(0, str(HERE.parents[1]))  # リポジトリ直下（gui/ を import するため）

from gui.db import ProjectDatabase  # noqa: E402
from gui.gantt_edit import WorkDayCalendar, format_entity_id, parse_entity_id  # noqa: E402
from gui.gantt_generator import (  # noqa: E402
    build_display, build_frames, compute_schedule_from_frames, validate_for_generation,
)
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
        self.selected_task = None  # ガントで選んでいるタスク [Job_ID, Task_ID]
        self._display = None
        self.undo = UndoManager(
            self.db,
            capture_ui_state=lambda: {"job_id": self.selected_job_id, "task": self.selected_task},
            restore_ui_state=self._restore_ui,
            apply_db_state=self.db.restore_state,
        )
        self.db.undo_manager = self.undo
        self.undo.mark_clean()  # 開いた直後は「保存済み」

    def _restore_ui(self, state):
        if state:
            self.selected_job_id = state.get("job_id")
            self.selected_task = state.get("task")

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

    # ---- ガントチャート ----------------------------------------------------

    def gantt(self):
        """今のDBの内容でスケジューリングし、描画に要るものだけを返す。

        タスクは1件ずつの辞書ではなく、列ごとの配列（日付は起点からの日数）にして
        渡す。16000件規模でも JSON が小さく、JS 側で配列のまま高速に扱えるため。"""
        errors = validate_for_generation(self.db)
        if errors:
            return {"errors": errors}
        t0 = time.perf_counter()
        frames = build_frames(self.db)
        display = build_display(self.db)
        t1 = time.perf_counter()
        # スケジューラは verbose=False でも警告を print するので、画面には出さない
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            df = compute_schedule_from_frames(
                frames, verbose=False, distribution_ratio=self.db.get_project()["distribution_ratio"])
        t2 = time.perf_counter()
        self._display = display
        payload = self._gantt_payload(df, display)
        t3 = time.perf_counter()
        payload["timing"] = {
            "read_ms": round((t1 - t0) * 1000), "schedule_ms": round((t2 - t1) * 1000),
            "pack_ms": round((t3 - t2) * 1000),
        }
        payload["selected_task"] = self.selected_task
        payload.update(self._undo_state())
        return payload

    def _undo_state(self):
        return {
            "undo": self.undo.undo_label() if self.undo.can_undo() else None,
            "redo": self.undo.redo_label() if self.undo.can_redo() else None,
            "dirty": not self.undo.is_clean(),
            "confirmed": self.db.has_confirmation(),
        }

    def _gantt_payload(self, df, display):
        proj = self.db.get_project()
        origin = min(df["Start_Date"].min().date(), date.fromisoformat(proj["start_date"])) if len(df) \
            else date.fromisoformat(proj["start_date"])
        o = origin.toordinal()

        def off(ts):
            return ts.date().toordinal() - o

        team_keys = list(display["team_names"].keys())
        team_idx = {k: i for i, k in enumerate(team_keys)}
        wf_keys = list(display["workflow_names"].keys())
        wf_idx = {k: i for i, k in enumerate(wf_keys)}
        db_jobs = {format_entity_id("JOB", j["id"]): j for j in self.db.list_jobs()}

        job_keys, job_idx = [], {}
        names, name_idx = [], {}
        cols = {k: [] for k in ("j", "k", "n", "s", "e", "es", "t", "o", "st", "p", "m")}
        ms_idx = {m[0]: i for i, m in enumerate(display["milestone_markers"])}
        status_code = {"in_progress": 1, "done": 2}
        pins = display["start_pins"]
        status = display["task_status"]
        for r in df.itertuples(index=False):
            if r.Job_ID not in job_idx:
                job_idx[r.Job_ID] = len(job_keys)
                job_keys.append(r.Job_ID)
            if r.Task_Name not in name_idx:
                name_idx[r.Task_Name] = len(names)
                names.append(r.Task_Name)
            key = (r.Job_ID, r.Task_ID)
            cols["j"].append(job_idx[r.Job_ID])
            cols["k"].append(r.Task_ID)
            cols["n"].append(name_idx[r.Task_Name])
            cols["s"].append(off(r.Start_Date))
            cols["e"].append(off(r.End_Date))
            # 開始日を固定したタスクなどは Earliest_Start が空（NaT）になる
            cols["es"].append(off(r.Earliest_Start) if r.Earliest_Start == r.Earliest_Start else off(r.Start_Date))
            cols["t"].append(team_idx.get(r.Team_ID, 0))
            cols["o"].append(int(r.Deadline_Overrun_Days))
            cols["st"].append(status_code.get(status.get(key), 0))
            cols["p"].append(1 if key in pins else 0)
            cols["m"].append(ms_idx.get(r.Milestone_ID, -1))

        jobs = []
        for k in job_keys:
            j = db_jobs.get(k, {})
            jobs.append({
                "key": k, "name": j.get("name", k), "priority": j.get("priority") or 0,
                "wf": wf_idx.get(format_entity_id("WF", j["workflow_id"]) if j else None, 0),
                "tags": j.get("tags") or "",
            })

        # 依存（先行→後続）。ワークフロー内（ラグが負のものは除く。今のガントと同じ）と、
        # スケジューラが実際に使ったジョブ間の依存。
        task_pos = {(job_keys[j], k): i for i, (j, k) in enumerate(zip(cols["j"], cols["k"]))}
        edges = []
        deps_by_wf = {}
        for jk, j in db_jobs.items():
            wf = j["workflow_id"]
            if wf not in deps_by_wf:
                deps_by_wf[wf] = [d for d in self.db.list_task_dependencies(wf) if d["lag_days"] >= 0]
            for d in deps_by_wf[wf]:
                a = task_pos.get((jk, format_entity_id("T", d["predecessor_task_id"])))
                b = task_pos.get((jk, format_entity_id("T", d["successor_task_id"])))
                if a is not None and b is not None:
                    edges += [a, b, 0]
        for pred, succ, *_ in df.attrs.get("job_links", []):
            a, b = task_pos.get(tuple(pred)), task_pos.get(tuple(succ))
            if a is not None and b is not None:
                edges += [a, b, 1]

        hol = sorted({d.toordinal() - o for d in (display["common_holiday_dates"] | display["jp_holiday_dates"])})
        return {
            "project": proj["project_name"],
            "origin": origin.isoformat(),
            "today": date.today().toordinal() - o,
            "teams": [{"key": k, "name": display["team_names"][k], "color": display["team_colors"].get(k, "#999")} for k in team_keys],
            "workflows": [{"key": k, "name": display["workflow_names"][k], "color": display["workflow_colors"].get(k, "#999")} for k in wf_keys],
            "milestones": [{"key": k, "name": n, "day": off(ts)} for k, n, ts in display["milestone_markers"]],
            "holidays": [h for h in hol if -400 < h < 6000],
            "jobs": jobs,
            "names": names,
            "tasks": cols,
            "edges": edges,
        }

    def _calendar_day(self, iso, team_key):
        cal = WorkDayCalendar.from_display(self._display)
        return cal, cal.next_working(date.fromisoformat(iso), team_key)

    def _check_editable(self, job_key, task_key, field):
        if self.db.has_confirmation():
            raise ValueError("計画を確定済みのファイルでの移動（変更案）は、試作では扱っていません")
        st = (self._display or {}).get("task_status", {}).get((job_key, task_key))
        if st == "done" or (st == "in_progress" and field == "start_pin_date"):
            raise ValueError("進行中・完了のタスクは実績の日付で置くので、ここでは動かせません")

    def move_task(self, job_key, task_key, team_key, new_start):
        """バーを動かした先の日付を開始固定日にする（今のガントと同じ）。休業日なら次の稼働日へ。"""
        self._check_editable(job_key, task_key, "start_pin_date")
        _cal, d = self._calendar_day(new_start, team_key)
        self.selected_task = [job_key, task_key]
        with self.db.undo_group("タスクを移動"):
            self.db.update_job_task_override_fields(
                parse_entity_id(job_key), parse_entity_id(task_key), start_pin_date=d.isoformat())
        return self.gantt()

    def resize_task(self, job_key, task_key, team_key, start, new_end):
        """バーの右端を動かした分を、営業日の日数上書きにする。new_end はその日を含まない終了日。"""
        self._check_editable(job_key, task_key, "override_days")
        cal = WorkDayCalendar.from_display(self._display)
        days = max(1, cal.count(date.fromisoformat(start), date.fromisoformat(new_end), team_key))
        self.selected_task = [job_key, task_key]
        with self.db.undo_group("タスクの日数を変更"):
            self.db.update_job_task_override_fields(
                parse_entity_id(job_key), parse_entity_id(task_key), override_days=days)
        return self.gantt()

    def unpin_task(self, job_key, task_key):
        self.selected_task = [job_key, task_key]
        with self.db.undo_group("タスクの開始日の固定を解除"):
            self.db.update_job_task_override_fields(
                parse_entity_id(job_key), parse_entity_id(task_key), start_pin_date=None)
        return self.gantt()

    def select_task(self, job_key, task_key):
        self.selected_task = [job_key, task_key] if job_key else None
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
    p.add_argument("--log", help="動作の記録を書き出すファイル（.exe は画面を持たず出力先が無いため、調査用）")
    a = p.parse_args()
    if a.log:
        import faulthandler
        f = open(a.log, "w", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
        faulthandler.enable(f)
        faulthandler.dump_traceback_later(20, exit=False)  # 20秒たっても止まっていたら、その場所を書く
    print(f"起動: frozen={getattr(sys, 'frozen', False)} web={WEB} exists={WEB.exists()}")
    api = Api(a.project)
    print("プロジェクトを開きました")

    if a.browser:
        server, url = run_browser(api, a.port)
        if a.log:
            faulthandler.cancel_dump_traceback_later()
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
