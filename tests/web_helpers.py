"""画面のテスト（tests/test_web_ui*.py）の共通部分: ブラウザ・サーバー・ページの fixture と補助関数。"""

import glob
import threading

import pytest

import i18n
from webapp.api import Api
from webapp.events import EventQueue
from webapp.main import make_server
from webapp.settings import AppSettings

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
