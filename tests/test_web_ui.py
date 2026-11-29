"""画面（web/）の自動テスト。`--browser` モードのサーバーを Playwright（Chromium）で開いて操作する
（docs/web_migration_plan.md 1-1）。Playwright と Chromium が無い環境では skip になる。"""

import glob
import threading

import pytest

import i18n
from gui.db import ProjectDatabase
from webapp import api as api_module
from webapp.api import Api
from webapp.events import EventQueue
from webapp.main import make_server
from webapp.settings import AppSettings

pytestmark = pytest.mark.web

sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception:  # noqa: BLE001 - 同梱版が無い環境では、置いてある Chromium を使う
            paths = glob.glob("/opt/pw-browsers/chromium")
            if not paths:
                pytest.skip("Chromium が見つかりません")
            b = p.chromium.launch(executable_path=paths[0], args=["--no-sandbox"])
        yield b
        b.close()


@pytest.fixture
def app(tmp_path):
    i18n.set_language("ja")
    settings = AppSettings(str(tmp_path / "s.ini"))
    api = Api(settings=settings, events=EventQueue())
    server = make_server(api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield type("App", (), {"api": api, "url": server.url, "settings": settings, "tmp": tmp_path})
    server.shutdown()
    server.server_close()
    api.shutdown()
    i18n.set_language("ja")


@pytest.fixture
def page(browser, app):
    context = browser.new_context(viewport={"width": 1100, "height": 700})
    p = context.new_page()
    p.errors = []
    p.on("pageerror", lambda e: p.errors.append(str(e)))
    p.goto(app.url)
    p.wait_for_selector(".menubar")
    yield p
    assert p.errors == [], p.errors
    context.close()


def menu(page, name, item):
    page.click(f".menubar .menu > button:has-text('{name}')")
    page.click(f".menu-item:has-text('{item}')")


def on_db(app, fn):
    return app.api._db_thread.submit(lambda: fn(app.api.session.db)).result()


def build_minimal(db):
    db.set_project("テスト", "2026-01-05")
    team = db.add_team("チームA", 2)
    ms = db.add_milestone("M1", "2026-06-01")
    wf = db.add_workflow("WF")
    t1 = db.add_workflow_task(wf, "設計", team, 3)
    t2 = db.add_workflow_task(wf, "実装", team, 5)
    db.add_task_dependency(wf, t1, t2)
    db.add_job("ジョブ1", wf, ms, 1)


def test_empty_state_before_a_project_is_opened(page):
    assert page.is_visible("text=プロジェクトファイルを新規作成するか、開いてください")
    assert all(t.is_disabled() for t in page.query_selector_all(".tab"))
    assert page.title() == "プロジェクトスケジューラー"
    assert not page.is_visible(".plan-band")  # 帯はプロジェクトを開いてから


def test_new_project_enables_the_tabs_and_shows_the_band_and_title(page):
    menu(page, "ファイル", "新規プロジェクト")
    page.wait_for_selector(".tab:not([disabled])")
    assert page.inner_text(".plan-band .title") == "未確定"
    assert page.title() == "プロジェクトスケジューラー — *無題（未保存）"
    assert len(page.query_selector_all(".tab")) == 5
    page.click(".tab:has-text('ガントチャート')")
    assert page.is_visible(".tab-panel :text('Web 版へ移行中')")


def test_save_as_by_path_then_save_clears_the_unsaved_mark(page, app):
    menu(page, "ファイル", "新規プロジェクト")
    page.wait_for_selector(".tab:not([disabled])")
    target = app.tmp / "p.pschedule"
    page.keyboard.press("Control+s")  # 保存先が未定なので、名前を付ける
    page.wait_for_selector(".dialog input[type=text]")
    page.fill(".dialog input[type=text]", str(target))
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".toast")
    assert target.exists() and "保存しました" in page.inner_text(".toast")
    assert page.title() == f"プロジェクトスケジューラー — {target}"
    assert page.inner_text(".statusbar .path").endswith("p.pschedule")


def test_unsaved_changes_are_confirmed_before_opening_another_project(page, app):
    menu(page, "ファイル", "新規プロジェクト")
    page.wait_for_selector(".tab:not([disabled])")
    menu(page, "ファイル", "新規プロジェクト")  # 未保存なので確認が出る
    assert page.inner_text(".dialog h2") == "未保存の変更"
    labels = [b.inner_text() for b in page.query_selector_all(".dialog .btn")]
    assert labels == ["キャンセル", "保存しない", "保存"]
    page.click(".dialog .btn:has-text('キャンセル')")
    assert not page.is_visible(".dialog")
    assert page.title().endswith("*無題（未保存）")  # 開いたまま
    menu(page, "ファイル", "新規プロジェクト")
    page.click(".dialog .btn:has-text('保存しない')")  # 破棄して新規作成
    page.wait_for_selector(".dialog", state="detached")


def test_opening_a_missing_file_shows_an_error_dialog(page, app):
    menu(page, "ファイル", "プロジェクトを開く")
    page.wait_for_selector(".dialog input[type=text]")
    page.fill(".dialog input[type=text]", str(app.tmp / "none.pschedule"))
    page.keyboard.press("Enter")
    page.wait_for_selector(".dialog h2:has-text('エラー')")
    assert "見つかりません" in page.inner_text(".dialog .body")


def test_undo_restores_the_content_and_the_tab_that_was_active(page, app, monkeypatch):
    monkeypatch.setitem(api_module._HANDLERS, "rename",
                        lambda a, name: a.session.db.set_project(name, "2026-01-05"))
    path = app.tmp / "u.pschedule"
    db = ProjectDatabase.create_new(str(path))
    build_minimal(db)
    db.save()
    db.close()
    app.api.call("open_project", [str(path), True])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")

    page.click(".tab:has-text('ジョブ作成')")  # 操作したときのタブ
    # 画面と同じ形で、UI 状態を添えて変更する（変更系の API は段階ごとに増える）
    page.evaluate("""async () => {
      const t = window.__ps.state.tab;
      await fetch("/api/call", {method: "POST", headers: {"Content-Type": "application/json",
        "X-Api-Token": document.querySelector('meta[name=api-token]').content},
        body: JSON.stringify({name: "rename", args: ["変更後"], ui_state: {tab: t}})});
    }""")
    page.wait_for_function("document.title.includes('*')")
    page.click(".tab:has-text('基本情報設定')")  # 別のタブへ移ってから
    page.keyboard.press("Control+z")
    page.wait_for_function("!document.title.includes('*')")  # 保存時点まで戻ると、未保存の印が消える
    assert on_db(app, lambda d: d.get_project()["project_name"]) == "テスト"
    assert page.get_attribute(".tab:has-text('ジョブ作成')", "aria-selected") == "true"  # 操作したタブへ戻る
    menu(page, "編集", "やり直す")
    page.wait_for_function("document.title.includes('*')")
    assert on_db(app, lambda d: d.get_project()["project_name"]) == "変更後"


def test_edit_menu_disables_undo_without_history(page):
    menu(page, "ファイル", "新規プロジェクト")
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".menubar .menu > button:has-text('編集')")
    assert page.is_disabled(".menu-item:has-text('元に戻す')") and page.is_disabled(".menu-item:has-text('やり直す')")


def test_options_are_validated_and_saved(page, app):
    menu(page, "編集", "オプション")
    page.wait_for_selector(".dialog h2:has-text('オプション')")
    page.fill("#undo_memory_limit_mb", "5")  # 範囲外
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".dialog h2:has-text('エラー')")
    assert AppSettings(app.settings.path).get("undo_memory_limit_mb") == 128
    page.click(".dialog .btn.primary")

    menu(page, "編集", "オプション")
    page.wait_for_selector("#undo_memory_limit_mb")
    page.fill("#undo_memory_limit_mb", "256")
    page.check("text=チーム名")
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".dialog", state="detached")
    saved = AppSettings(app.settings.path)
    assert saved.get("undo_memory_limit_mb") == 256 and saved.get("gantt_bar_show_team") is True
    # 「既定値に戻す」は入力欄を既定値に戻す（OK で保存）
    menu(page, "編集", "オプション")
    page.wait_for_selector("#undo_memory_limit_mb")
    page.click(".dialog .btn:has-text('既定値に戻す')")
    assert page.input_value("#undo_memory_limit_mb") == "128"
    page.click(".dialog .btn:has-text('キャンセル')")
    assert AppSettings(app.settings.path).get("undo_memory_limit_mb") == 256  # キャンセルでは変わらない


def set_theme(page, mode):
    """オプションの「表示テーマ」を選んで OK を押す。"""
    menu(page, "編集", "オプション")
    page.wait_for_selector("#theme")
    page.select_option("#theme", mode)
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".dialog", state="detached")


def test_theme_follows_the_os_and_can_be_switched_by_hand(browser, app):
    def background(page):
        return page.evaluate("getComputedStyle(document.body).backgroundColor")

    light = browser.new_context(color_scheme="light").new_page()
    light.goto(app.url)
    light.wait_for_selector(".menubar")
    dark = browser.new_context(color_scheme="dark").new_page()
    dark.goto(app.url)
    dark.wait_for_selector(".menubar")
    assert background(light) != background(dark)  # OS の設定に従う
    set_theme(light, "dark")
    assert light.evaluate("document.documentElement.dataset.theme") == "dark"
    assert background(light) == background(dark)  # 手動の切り替えが優先される
    set_theme(dark, "light")
    assert background(dark) == "rgb(245, 246, 248)"
    menu(light, "編集", "オプション")  # キャンセルでは変わらない
    light.select_option("#theme", "light")
    light.click(".dialog .btn:has-text('キャンセル')")
    assert light.evaluate("document.documentElement.dataset.theme") == "dark"
    light.reload()  # 選んだテーマは覚えている
    light.wait_for_selector(".menubar")
    assert light.evaluate("document.documentElement.dataset.theme") == "dark"


def test_the_page_is_translated_to_the_display_language(browser, app):
    i18n.set_language("en")
    page = browser.new_context().new_page()
    page.goto(app.url)
    page.wait_for_selector(".menubar")
    assert [b.inner_text() for b in page.query_selector_all(".menubar .menu > button")] == ["File", "Edit", "Help"]
    assert page.evaluate("document.documentElement.lang") == "en"
    menu(page, "File", "New project")
    page.wait_for_selector(".tab:not([disabled])")
    assert page.inner_text(".plan-band .title") == "Uncommitted"


def test_python_events_update_the_screen(page, app):
    """計算の完了（schedule_updated）で、状態帯とステータスバーが最新になる。"""
    menu(page, "ファイル", "新規プロジェクト")
    page.wait_for_selector(".tab:not([disabled])")
    on_db(app, build_minimal)
    page.wait_for_function("window.__ps.state.app.schedule.state === 'fresh'")
    assert page.inner_text(".plan-band .title") == "未確定"
