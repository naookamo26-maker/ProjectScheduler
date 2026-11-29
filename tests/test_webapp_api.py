"""webapp/（画面とやり取りする Python 側の層）のテスト。

呼び出し口（api.py）・プロジェクトの新規/開く/保存（session.py）・Undo と UI 状態（undo_ui.py）・
日程の計算（schedule_worker.py）・知らせ（events.py）を、Qt も画面も使わずに確かめる。
"""

import threading
import time

import pytest

import i18n
from gui.db import ProjectDatabase
from webapp import api as api_module
from webapp.api import Api
from webapp.events import EventQueue
from webapp.settings import AppSettings

pytestmark = pytest.mark.webapi


@pytest.fixture
def api(tmp_path):
    a = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    yield a
    a.shutdown()


def on_db(api, fn):
    """DB の専用スレッドで fn(db) を実行する（テストから直接 DB を触るとき用）。"""
    return api._db_thread.submit(lambda: fn(api.session.db)).result()


def ok(response):
    assert "error" not in response, response
    return response["result"]


def build_minimal(db):
    db.set_project("テスト", "2026-01-05")
    team = db.add_team("チームA", 2)
    ms = db.add_milestone("M1", "2026-06-01")
    wf = db.add_workflow("WF")
    t1 = db.add_workflow_task(wf, "設計", team, 3)
    t2 = db.add_workflow_task(wf, "実装", team, 5)
    db.add_task_dependency(wf, t1, t2)
    db.add_job("ジョブ1", wf, ms, 1)


def wait_for(events, type_, after=0, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for e in events.poll(after, timeout=0.5):
            if e["type"] == type_:
                return e
            after = max(after, e["seq"])
    raise AssertionError(f"{type_} の知らせが来ませんでした")


# -- 呼び出し口 ---------------------------------------------------------------------------------


def test_unknown_names_and_exceptions_become_errors(api, monkeypatch):
    assert api.call("no_such")["code"] == "unknown_api"

    def boom(_api):
        raise RuntimeError("壊れた")
    monkeypatch.setitem(api_module._HANDLERS, "boom", boom)
    assert api.call("boom") == {"error": "壊れた", "code": "error"}


def test_every_call_runs_on_the_one_db_thread(api, monkeypatch):
    seen = set()
    monkeypatch.setitem(api_module._HANDLERS, "who", lambda _api: seen.add(threading.get_ident()))
    errors = []

    def worker():
        try:
            for _ in range(5):
                ok(api.call("who"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(seen) == 1 and threading.get_ident() not in seen


def test_call_json_reads_the_request_body(api):
    assert ok(api.call_json(b'{"name": "app_state"}'))["project"]["open"] is False
    assert api.call_json(b"not json")["code"] == "bad_request"


def test_calls_after_shutdown_are_refused(tmp_path):
    a = Api(settings=AppSettings(str(tmp_path / "s.ini")))
    a.shutdown()
    assert a.call("app_state")["code"] == "closed"
    a.shutdown()  # 2回呼んでもよい


# -- プロジェクトの新規・開く・保存 ---------------------------------------------------------------


def test_no_project_is_open_at_first(api):
    state = ok(api.call("app_state"))
    assert state["project"]["open"] is False and state["plan_band"] is None
    assert api.call("save")["code"] == "no_project"
    assert api.call("undo")["code"] == "no_project"


def test_new_project_is_unsaved_until_saved_as(api, tmp_path):
    state = ok(api.call("new_project"))
    assert state["project"] == {
        "open": True, "path": None, "name": None, "dirty": True,
        "can_undo": False, "can_redo": False, "undo_label": None, "redo_label": None}
    # 保存先が未定なので、名前を付けるよう求める
    assert ok(api.call("save"))["needs_path"] is True
    target = tmp_path / "p.pschedule"
    saved = ok(api.call("save_as", [str(target)]))
    assert saved["saved"] and target.exists()
    assert saved["state"]["project"]["dirty"] is False and saved["state"]["project"]["name"] == "p.pschedule"
    again = ok(api.call("save"))
    assert again["saved"] and again["path"] == str(target)


def test_save_as_adds_the_suffix_and_asks_before_overwriting(api, tmp_path):
    ok(api.call("new_project"))
    (tmp_path / "x.txt.pschedule").write_text("別のファイル")
    response = api.call("save_as", [str(tmp_path / "x.txt")])
    assert response["code"] == "exists"
    assert (tmp_path / "x.txt.pschedule").read_text() == "別のファイル"  # 上書きしていない
    done = ok(api.call("save_as", [str(tmp_path / "x.txt"), True]))
    assert done["path"].endswith("x.txt.pschedule")


def test_unsaved_changes_must_be_confirmed_before_discarding(api, tmp_path):
    ok(api.call("new_project"))
    for name, args in (("new_project", []), ("open_project", [str(tmp_path / "none.pschedule")])):
        assert api.call(name, args)["code"] == "unsaved"
    assert ok(api.call("new_project", [True]))["project"]["open"] is True


def test_open_project_reports_missing_and_broken_files(api, tmp_path):
    missing = api.call("open_project", [str(tmp_path / "none.pschedule")])
    assert "見つかりません" in missing["error"] and missing["code"] is None
    broken = tmp_path / "broken.pschedule"
    broken.write_text("SQLiteではない")
    assert "開けませんでした" in api.call("open_project", [str(broken)])["error"]
    assert ok(api.call("app_state"))["project"]["open"] is False  # 開いたままの状態は変わらない


def test_open_project_starts_clean_and_replaces_the_current_one(api, tmp_path):
    path = tmp_path / "a.pschedule"
    db = ProjectDatabase.create_new(str(path))
    build_minimal(db)
    db.save()
    db.close()
    state = ok(api.call("open_project", [str(path)]))
    assert state["project"]["dirty"] is False and state["project"]["path"] == str(path)
    on_db(api, lambda d: d.set_project("変更", "2026-01-05"))
    assert ok(api.call("app_state"))["project"]["dirty"] is True
    assert api.call("open_project", [str(path)])["code"] == "unsaved"
    assert ok(api.call("open_project", [str(path), True]))["project"]["dirty"] is False


def test_close_check_reports_unsaved_changes(api):
    ok(api.call("new_project"))
    assert ok(api.call("close_check"))["can_close"] is False
    ok(api.call("save_as", [str(api.settings.path) + ".pschedule"]))
    assert ok(api.call("close_check"))["can_close"] is True


def test_quit_calls_the_hook(api):
    called = []
    api.quit_hook = lambda: called.append(1)
    ok(api.call("quit"))
    assert called == [1]


# -- Undo / Redo と UI 状態 ---------------------------------------------------------------------


@pytest.fixture
def editing(api, monkeypatch, tmp_path):
    """名前の変更を1操作として行う登録済みの処理 `rename` を足した、保存済みのプロジェクト。"""
    path = tmp_path / "u.pschedule"
    db = ProjectDatabase.create_new(str(path))
    build_minimal(db)
    db.save()
    db.close()
    ok(api.call("open_project", [str(path)]))
    monkeypatch.setitem(
        api_module._HANDLERS, "rename",
        lambda _api, name: _api.session.db.set_project(name, "2026-01-05"))
    return api


def project_name(api):
    return on_db(api, lambda d: d.get_project()["project_name"])


def test_undo_and_redo_restore_the_content_and_the_ui_state(editing):
    api = editing
    ok(api.call("rename", ["A"], {"tab": 1, "selection": 10}))
    # 次の呼び出しで届いた UI 状態が「操作直後の UI 状態」になる
    ok(api.call("app_state", [], {"tab": 2, "selection": 20}))
    assert project_name(api) == "A"

    undone = ok(api.call("undo", [], {"tab": 2, "selection": 20}))
    assert project_name(api) == "テスト"
    assert undone["ui_state"] == {"tab": 1, "selection": 10}
    assert undone["state"]["project"]["can_redo"] is True and undone["state"]["project"]["dirty"] is False

    redone = ok(api.call("redo", [], {"tab": 1, "selection": 10}))
    assert project_name(api) == "A"
    assert redone["ui_state"] == {"tab": 2, "selection": 20}
    assert redone["state"]["project"]["dirty"] is True


def test_undo_labels_are_translated_when_recorded(editing):
    api = editing
    ok(api.call("rename", ["A"], {"tab": 0}))
    assert ok(api.call("app_state"))["project"]["undo_label"] == "プロジェクト概要を変更"


def test_undo_back_to_the_saved_state_clears_the_unsaved_mark(editing):
    api = editing
    ok(api.call("rename", ["A"], {"tab": 0}))
    assert ok(api.call("app_state"))["project"]["dirty"] is True
    assert ok(api.call("undo", [], {"tab": 0}))["state"]["project"]["dirty"] is False


def test_undo_history_is_not_kept_across_files(editing, tmp_path):
    api = editing
    ok(api.call("rename", ["A"], {"tab": 0}))
    ok(api.call("save"))
    state = ok(api.call("new_project"))
    assert state["project"]["can_undo"] is False


def test_ui_state_given_by_the_screen_is_copied(editing):
    api = editing
    ui = {"tab": 1, "rows": [1, 2]}
    ok(api.call("rename", ["A"], ui))
    ui["rows"].append(3)  # 後から画面側が書き換えても、記録は変わらない
    ok(api.call("app_state", [], {"tab": 2}))
    assert ok(api.call("undo", [], {"tab": 2}))["ui_state"] == {"tab": 1, "rows": [1, 2]}


# -- 日程の計算 ---------------------------------------------------------------------------------


def test_schedule_is_computed_in_the_background_and_announced(api, tmp_path):
    ok(api.call("new_project"))
    on_db(api, build_minimal)
    assert ok(api.call("app_state"))["schedule"]["state"] == "stale"
    after = api.events.last_seq
    assert ok(api.call("request_schedule"))["state"] in ("pending", "fresh")
    wait_for(api.events, "schedule_updated", after)
    state = ok(api.call("app_state"))
    assert state["schedule"]["state"] == "fresh"
    assert len(api.worker.result_df) == 2
    # 内容を変えると、古い結果になる
    on_db(api, lambda d: d.set_project("別名", "2026-01-05"))
    assert ok(api.call("app_state"))["schedule"]["state"] == "stale"


def test_schedule_validation_errors_are_reported_not_raised(api):
    ok(api.call("new_project"))
    after = api.events.last_seq
    status = ok(api.call("request_schedule"))
    assert status["state"] == "error" and "スケジューリングできません" in status["message"]
    wait_for(api.events, "schedule_updated", after)


def test_a_result_for_a_superseded_request_is_discarded(api):
    ok(api.call("new_project"))
    on_db(api, build_minimal)
    ok(api.call("request_schedule"))
    api.worker._finished(0, result_df="古い結果")  # 追い越された要求
    assert not isinstance(api.worker.result_df, str)


def test_compute_now_gives_the_current_schedule_without_caching(api):
    ok(api.call("new_project"))
    on_db(api, build_minimal)
    df = api._db_thread.submit(api.worker.compute_now).result()
    assert len(df) == 2 and api.worker.status()["state"] == "stale"


def test_plan_band_follows_the_confirmation_state(api):
    ok(api.call("new_project"))
    on_db(api, build_minimal)
    band = ok(api.call("app_state"))["plan_band"]
    assert band["status"] == "unconfirmed" and band["ready"] is False


# -- 知らせ -------------------------------------------------------------------------------------


def test_events_are_delivered_to_pollers_and_listeners():
    q = EventQueue()
    got = []
    q.add_listener(got.append)
    q.emit("db_changed")
    assert q.poll(0, timeout=0)[0]["type"] == "db_changed" and got[0]["seq"] == 1
    assert q.poll(1, timeout=0.05) == []  # 新しいものが無ければ、待ってから空を返す
    with pytest.raises(ValueError):
        q.emit("no_such_event")


def test_poll_wakes_up_when_an_event_arrives():
    q = EventQueue()
    threading.Timer(0.1, lambda: q.emit("settings_changed")).start()
    started = time.monotonic()
    events = q.poll(0, timeout=5)
    assert events[0]["type"] == "settings_changed" and time.monotonic() - started < 3


def test_a_failing_listener_does_not_break_the_sender():
    q = EventQueue()
    q.add_listener(lambda e: 1 / 0)
    assert q.emit("db_changed")["seq"] == 1


def test_db_changes_are_announced(editing):
    api = editing
    after = api.events.last_seq
    ok(api.call("rename", ["B"], {"tab": 0}))
    assert any(e["type"] == "db_changed" for e in api.events.poll(after, timeout=0))


# -- オプション・訳 ------------------------------------------------------------------------------


def test_options_are_validated_then_saved(api):
    after = api.events.last_seq
    bad = api.call("set_options", [{"undo_memory_limit_mb": 512, "gantt_drag_modifier": "ctrl"}])
    assert "error" in bad
    assert ok(api.call("get_options"))["values"]["undo_memory_limit_mb"] == 128  # 何も保存していない
    assert "error" in api.call("set_options", [{"no_such": 1}])

    saved = ok(api.call("set_options", [{"undo_memory_limit_mb": 512, "gantt_bar_show_slack": True}]))
    assert saved["values"]["undo_memory_limit_mb"] == 512 and saved["values"]["gantt_bar_show_slack"] is True
    assert any(e["type"] == "settings_changed" for e in api.events.poll(after, timeout=0))
    assert AppSettings(api.settings.path).get("undo_memory_limit_mb") == 512  # ファイルに残った
    assert api.session.undo_limit_bytes == 512 * 1024 * 1024
    assert [l["code"] for l in saved["languages"]] == ["ja", "en", "vi", "zh_CN"]

    reset = ok(api.call("reset_options"))
    assert reset["values"]["undo_memory_limit_mb"] == 128


def test_options_changes_reach_the_open_undo_history(editing):
    api = editing
    ok(api.call("set_options", [{"undo_memory_limit_mb": 16}]))
    assert api.session.undo_manager._max_total_bytes == 16 * 1024 * 1024


def test_translations_follow_the_current_language(api):
    try:
        i18n.set_language("en")
        data = ok(api.call("translations"))
        assert data["language"] == "en" and data["catalog"]["保存(&S)"] == "&Save"
        i18n.set_language("ja")
        assert ok(api.call("translations")) == {"language": "ja", "catalog": {}}
    finally:
        i18n.set_language("ja")
