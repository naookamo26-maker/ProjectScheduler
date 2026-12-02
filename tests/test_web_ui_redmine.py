"""Redmine 連携のダイアログの画面テスト（Playwright）。偽 Redmine を相手に、ファイルメニューから開いて
接続テスト → 対応づけ → 保存 → 取得して確認、を画面で確かめる。"""

import pytest

pytest.importorskip("requests")
pytest.importorskip("keyring")

from fake_redmine import API_KEY, FakeRedmine  # noqa: E402
from gui.db import ProjectDatabase  # noqa: E402
from web_helpers import app, browser, menu, on_db, page  # noqa: E402,F401 - fixture を使う

pytestmark = pytest.mark.web


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch):
    import keyring

    store = {}
    monkeypatch.setattr(keyring, "get_password", lambda s, u: store.get((s, u)))
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: store.__setitem__((s, u), p))
    return store


@pytest.fixture
def fake():
    f = FakeRedmine()
    f.admin = True
    f.add_project(1, "開発")
    f.categories[1] = [{"id": 11, "name": "設計チーム"}, {"id": 12, "name": "実装チーム"}]
    f.custom_fields = [{"id": 101, "name": "計画日数"}, {"id": 102, "name": "PSキー"}, {"id": 103, "name": "同期元ID"}]
    f.add_version(21, 1, "リリース1", due_date="2026-12-01")
    f.add_issue(1, 1, "ジョブA", status_id=2)
    f.add_issue(2, 1, "ジョブA / 設計", parent=1, category=11, status_id=5, start_date="2026-10-05", due_date="2026-10-07")
    f.add_issue(3, 1, "ジョブA / 実装", parent=1, category=12, status_id=2)
    f.add_issue(4, 1, "実装の分担", parent=3, status_id=1)
    f.start()
    yield f
    f.stop()


@pytest.fixture
def opened(app, page, tmp_path):
    path = tmp_path / "r.pschedule"
    db = ProjectDatabase.create_new(str(path))
    db.set_project("P", "2026-10-05")
    db.add_team("設計チーム", 1)
    db.add_team("実装チーム", 2)
    db.add_milestone("リリース1", "2026-12-01")
    db.save()
    db.close()
    app.api.call("open_project", [str(path), True])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    return path


def test_connect_map_save_and_preview(app, page, fake, opened):
    menu(page, "ファイル", "Redmine 連携")
    page.wait_for_selector(".dialog h2:has-text('Redmine 連携')")
    assert page.is_disabled(".rm-save") and page.is_disabled(".rm-fetch")
    # プロジェクトの画面の URL を貼っても、トップのアドレスとプロジェクトに分けて欄を直す
    page.fill(".rm-url", fake.base_url + "/projects/p1/issues")
    page.fill(".rm-key", API_KEY)
    page.click(".rm-test")
    page.wait_for_selector(".rm-result.ok")
    assert page.input_value(".rm-url") == fake.base_url
    assert page.input_value(".rm-project") == "p1"
    assert page.locator(".rm-checks li.ng").count() == 0
    # 同じ名前のチーム・カテゴリは自動で対応づけている
    pairs = {row.locator("td").first.inner_text(): row.locator("select").input_value()
             for row in page.locator(".rm-map-team tr").all()}
    assert pairs == {"設計チーム": "11", "実装チーム": "12"}
    page.click(".rm-save")
    page.wait_for_selector(".rm-result.ok:has-text('保存しました')")
    config = on_db(app, lambda db: db.get_redmine_config())
    assert config["project_identifier"] == "p1" and API_KEY not in str(config)

    page.click(".rm-fetch")
    page.wait_for_selector(".rm-issues tbody tr")
    assert page.locator(".rm-issues tbody tr").count() == 4
    assert page.inner_text(".rm-issues tbody tr:nth-child(4)").find("分割") >= 0
    assert "設計チーム → 設計チーム" in page.inner_text(".rm-issues tbody tr:nth-child(2)")


def test_a_wrong_key_is_explained(page, fake, opened):
    menu(page, "ファイル", "Redmine 連携")
    page.fill(".rm-url", fake.base_url)
    page.fill(".rm-project", "p1")
    page.fill(".rm-key", "wrong")
    page.click(".rm-test")
    page.wait_for_selector(".rm-result.error")
    assert "APIアクセスキーが正しくありません" in page.inner_text(".rm-result")
    assert page.is_disabled(".rm-save")
