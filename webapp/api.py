"""
画面（JS）から Python を呼ぶ口（docs/web_migration_plan.md 2-1・2-2）。

- **呼び出し口は1つ**: 画面は `call(名前, 引数, UI状態)` だけを呼ぶ。pywebview の窓でも、
  ブラウザで開く開発用モード（`--browser`）でも同じ口を使う（`webapp/main.py`）
- **DB の操作は専用の1スレッドに集める**: SQLite の接続は作ったスレッドでしか使えない。呼び出しは
  来たスレッドに関係なく、この1スレッドへ順番に渡す
- **戻り値はすべて JSON にできる値**: 成功は `{"result": …}`、失敗は
  `{"error": "文言", "code": "短い名前 or null"}`（画面はトーストやダイアログに出す）
- **UI 状態**: 変更系の呼び出しには「今の UI 状態」を添える。Undo の記録に使う（webapp/undo_ui.py）

処理は `@handler("名前")` で登録した関数。タブごとの処理は、段階ごとに別のモジュールから
同じ表に足していく。
"""

import json
import threading
from concurrent.futures import ThreadPoolExecutor

import i18n
from app_version import APP_VERSION
from i18n import LANGUAGES
from webapp.events import EventQueue
from webapp.plan_summary import plan_band_summary
from webapp.schedule_worker import ScheduleWorker
from webapp.session import ApiError, Session
from webapp.settings import OPTIONS, AppSettings
from webapp.undo_ui import UiStateBridge

_HANDLERS = {}


def handler(name):
    """画面から呼べる処理として登録する。"""
    def register(fn):
        if name in _HANDLERS:
            raise ValueError(f"duplicate api: {name}")
        _HANDLERS[name] = fn
        return fn
    return register


def handler_names():
    return sorted(_HANDLERS)


class Api:
    def __init__(self, settings=None, events=None):
        self.settings = settings or AppSettings()
        self.events = events or EventQueue()
        self.bridge = UiStateBridge()
        self.session = Session(
            self.bridge, self.settings.undo_memory_limit_bytes(),
            on_change=self._db_changed, displayed_rows_provider=self._displayed_task_rows)
        self.worker = None  # プロジェクトを開くたびに作り直す
        self.quit_hook = None  # 窓を閉じる処理（webapp/main.py が入れる）
        self.agent_last_edit = None  # エージェントが最後に書いた変更 (revision, Undo の名前)（webapp/agent.py）
        self._db_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="db")
        self._closed = False
        self._lock = threading.Lock()

    # -- 呼び出し -------------------------------------------------------------------------

    def call(self, name, args=None, ui_state=None):
        """画面からの呼び出し口。どのスレッドから呼んでもよい。"""
        fn = _HANDLERS.get(name)
        if fn is None:
            return {"error": f"unknown api: {name}", "code": "unknown_api"}
        if self._closed:
            return {"error": "closed", "code": "closed"}
        return self._db_thread.submit(self._run, fn, list(args or []), ui_state).result()

    def _run(self, fn, args, ui_state):
        try:
            self.bridge.begin_call(ui_state)
            return {"result": fn(self, *args)}
        except ApiError as e:
            response = {"error": str(e), "code": e.code}
            if e.data is not None:
                response["data"] = e.data
            return response
        except Exception as e:  # noqa: BLE001 - 画面へ理由を出すため
            return {"error": str(e) or e.__class__.__name__, "code": "error"}

    def run_on_db(self, fn, *args):
        """fn(*args) を DB のスレッドで動かして、戻り値を返す（例外はそのまま伝える）。
        エージェント向けの API（webapp/agent.py）が使う。画面の UI 状態には触れない。
        DB のスレッドの中から呼ぶと止まってしまうので、HTTP のスレッドなど外から呼ぶ。"""
        if self._closed:
            raise ApiError("closed", "closed")
        return self._db_thread.submit(fn, *args).result()

    def call_json(self, body):
        """HTTP の本文（{"name", "args", "ui_state"}）から呼ぶ。"""
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            return {"error": "bad request", "code": "bad_request"}
        return self.call(req.get("name"), req.get("args"), req.get("ui_state"))

    # -- 内部（DB のスレッドで動く） -------------------------------------------------------------

    def _db_changed(self):
        self.events.emit("db_changed")

    def _displayed_task_rows(self, keys):
        """タスクを進行中・完了にしたとき、今の日程を実績として記録する材料。
        keys: (job_id, workflow_task_id) の並び。None なら全タスク。"""
        from gui.plan_actions import confirmed_rows_from_result
        result_df = self.worker.compute_now() if self.worker is not None else None
        if result_df is None or result_df.empty:
            return []
        only = None if keys is None else set(keys)
        return confirmed_rows_from_result(self.session.db, result_df, only_keys=only, keep_done_facts=False)

    def _restart_worker(self):
        """プロジェクトを開き直したときに、日程の計算役も作り直す。"""
        if self.worker is not None:
            self.worker.shutdown()
        self.agent_last_edit = None
        self.worker = ScheduleWorker(self.session.db, on_updated=lambda: self.events.emit("schedule_updated"))

    def shutdown(self):
        """終了処理: 計算の終了を待ち、DB を閉じる。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True

        def close():
            if self.worker is not None:
                self.worker.shutdown()
            self.session.close()
        self._db_thread.submit(close).result()
        self._db_thread.shutdown(wait=True)

    # -- 画面に渡す状態 -----------------------------------------------------------------------

    def app_state(self):
        info = self.session.info()
        worker = self.worker.status() if self.worker is not None else {"state": "stale", "message": None}
        band = None
        if self.session.is_open:
            band = plan_band_summary(self.session.db, ready=worker["state"] == "fresh", worker=self.worker,
                                     threshold=self.settings.get("full_replan_threshold_percent"))
        return {
            "version": APP_VERSION,
            "language": i18n.current_language(),
            "project": info,
            "schedule": worker,
            "plan_band": band,
        }


# -- 共通の処理 ------------------------------------------------------------------------------

@handler("app_state")
def _app_state(api):
    return api.app_state()


@handler("new_project")
def _new_project(api, force=False):
    api.session.new_project(force=force)
    api._restart_worker()
    api.events.emit("db_changed")
    return api.app_state()


@handler("open_project")
def _open_project(api, path, force=False):
    api.session.open_project(path, force=force)
    api._restart_worker()
    api.events.emit("db_changed")
    return api.app_state()


@handler("save")
def _save(api):
    result = api.session.save()
    return {**result, "state": api.app_state()}


@handler("save_as")
def _save_as(api, path, overwrite=False):
    result = api.session.save_as(path, overwrite=overwrite)
    return {**result, "state": api.app_state()}


@handler("undo")
def _undo(api):
    ui_state = api.session.undo()
    return {"ui_state": ui_state, "state": api.app_state()}


@handler("redo")
def _redo(api):
    ui_state = api.session.redo()
    return {"ui_state": ui_state, "state": api.app_state()}


@handler("request_schedule")
def _request_schedule(api):
    """日程の計算を始める（最新なら何もしない）。完了は `schedule_updated` で知らせる。"""
    api.session.require_open()
    api.worker.ensure_fresh()
    return api.worker.status()


@handler("close_check")
def _close_check(api):
    """窓を閉じてよいか。未保存の変更があれば False（画面が保存・破棄・キャンセルを尋ねる）。"""
    return {"can_close": not api.session.is_dirty(), "name": api.session.info()["name"]}


@handler("quit")
def _quit(api):
    """未保存の確認が済んだあとに、窓を閉じる。"""
    if api.quit_hook is not None:
        api.quit_hook()
    return True


# -- オプション ---------------------------------------------------------------------------

@handler("get_options")
def _get_options(api):
    return {
        "values": api.settings.all_values(),
        "defaults": {name: api.settings.default(name) for name in OPTIONS},
        "limits": {name: {"min": o.minimum, "max": o.maximum, "choices": o.choices}
                   for name, o in OPTIONS.items() if o.minimum is not None or o.choices is not None},
        "languages": [{"code": code, "label": label} for code, label in LANGUAGES],
        "language_in_use": i18n.current_language(),
        "path": api.settings.path,
    }


@handler("set_options")
def _set_options(api, values):
    """複数の項目をまとめて保存する。ひとつでも不正なら何も保存しない。
    オプションはプロジェクトの内容ではないので、Undo の履歴には積まない。"""
    try:
        for name, value in values.items():
            api.settings.check(name, value)  # 先にすべて確かめる
    except (ValueError, KeyError) as e:
        raise ApiError(str(e)) from e
    for name, value in values.items():
        api.settings.set(name, value)
    try:
        api.settings.sync()
    except OSError as e:
        raise ApiError(str(e)) from e
    api.session.set_undo_limit_bytes(api.settings.undo_memory_limit_bytes())
    api.events.emit("settings_changed")
    return _get_options(api)


@handler("reset_options")
def _reset_options(api):
    api.settings.reset_to_defaults()
    api.settings.sync()
    api.session.set_undo_limit_bytes(api.settings.undo_memory_limit_bytes())
    api.events.emit("settings_changed")
    return _get_options(api)


@handler("get_ui_prefs")
def _get_ui_prefs(api, names):
    """オプションではない、利用者ごとの画面の状態（ガントの並びなど）を読む。無ければ null。
    プロジェクトの内容ではないので Undo の対象外。"""
    return {name: api.settings.get_ui_state(name) for name in names}


@handler("set_ui_prefs")
def _set_ui_prefs(api, values):
    for name, value in values.items():
        api.settings.set_ui_state(name, value)
    try:
        api.settings.sync()
    except OSError as e:
        raise ApiError(str(e)) from e
    return True


@handler("translations")
def _translations(api):
    """画面（JS）の `tr()` が使う辞書 {原文: 訳}。日本語（原文）なら空。"""
    return {"language": i18n.current_language(), "catalog": i18n.load_catalog(i18n.current_language())}


# タブごとの処理（同じ表 `_HANDLERS` に足す）。ここより後に import する（handler を使うため）。
from webapp import analysis, basic, gantt, jobs, licenses, redmine, workflows  # noqa: E402,F401
