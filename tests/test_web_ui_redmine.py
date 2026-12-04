"""Redmine 連携の画面テスト（Playwright）。偽 Redmine を相手に、ファイルメニューの「Redmine 接続設定…」で
接続テスト → 対応づけ → 保存し、「Redmine のチケットを確認…」（窓いっぱいの画面）で取得して確認する。"""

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
    menu(page, "ファイル", "Redmine 接続設定")
    page.wait_for_selector(".dialog h2:has-text('Redmine 接続設定')")
    assert page.is_disabled(".rm-save") and page.locator(".rm-open-review").count() == 0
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

    # 確認は、設定とは別の窓いっぱいの画面で開く（開くと取得する）
    page.click(".rm-open-review")
    page.wait_for_selector(".dialog.full h2:has-text('Redmine のチケットの確認')")
    page.wait_for_selector(".rm-issues tbody tr")
    assert page.locator(".rm-issues tbody tr").count() == 4
    assert page.inner_text(".rm-issues tbody tr:nth-child(4)").find("分割") >= 0
    assert "設計チーム → 設計チーム" in page.inner_text(".rm-issues tbody tr:nth-child(2)")
    # 絞り込み・検索
    page.select_option(".rm-filter-role", "task")
    assert page.locator(".rm-issues tbody tr").count() == 2
    page.fill(".rm-search", "実装")
    assert page.locator(".rm-issues tbody tr").count() == 1
    page.click(".dialog .buttons .rm-close")
    page.wait_for_selector(".dialog", state="detached")

    # ファイルメニューから直接開ける
    menu(page, "ファイル", "Redmine のチケットを確認")
    page.wait_for_selector(".rm-issues tbody tr")
    assert page.locator(".rm-issues tbody tr").count() == 4


def test_a_wrong_key_is_explained(page, fake, opened):
    menu(page, "ファイル", "Redmine 接続設定")
    page.fill(".rm-url", fake.base_url)
    page.fill(".rm-project", "p1")
    page.fill(".rm-key", "wrong")
    page.click(".rm-test")
    page.wait_for_selector(".rm-result.error")
    assert "APIアクセスキーが正しくありません" in page.inner_text(".rm-result")
    assert page.is_disabled(".rm-save")


def test_review_without_settings_explains_what_to_do(page, opened):
    menu(page, "ファイル", "Redmine のチケットを確認")
    page.wait_for_selector(".redmine-review .rm-result.error")
    assert "先に接続設定を保存してください" in page.inner_text(".redmine-review .rm-result")


def test_send_creates_issues_after_confirmation(app, page, fake, opened):
    """確定した計画を送る: 送信の確認で作成の一覧を見て、確認の帯で「送信する」を押すと作られる。"""
    import contextlib
    import io
    from unittest.mock import patch

    from gui.gantt_generator import build_frames, compute_schedule_from_frames
    from gui.plan_actions import confirm_all

    fake.custom_fields = [{"id": 101, "name": "計画日数"}, {"id": 102, "name": "PSキー"}, {"id": 103, "name": "同期元ID"}]

    def prepare(db):
        team = db.list_teams()[0]["id"]
        wf = db.add_workflow("WF")
        a = db.add_workflow_task(wf, "設計", team, 3)
        db.add_job("ジョブX", wf, db.list_milestones()[0]["id"], 1)
        with contextlib.redirect_stdout(io.StringIO()):
            df = compute_schedule_from_frames(build_frames(db), verbose=False, distribution_ratio=0.7)
        with patch("gui.plan_actions._now", return_value="2026-10-01T09:00:00"):
            confirm_all(db, df)
        return a
    on_db(app, prepare)
    r = app.api.call("redmine_test", [fake.base_url, API_KEY, "p1"])["result"]
    app.api.call("redmine_save", [r["url"], API_KEY, "p1", r["project"]["id"], r["mapping"]])
    before = len(fake.issues)

    menu(page, "ファイル", "Redmine へ送信")
    page.wait_for_selector(".rm-send-table tbody tr")
    assert page.locator(".rm-send-table td.act-create").count() == 2  # ジョブとタスク
    page.click(".rm-send")
    page.wait_for_selector(".rm-confirm")
    assert len(fake.issues) == before  # 確認の帯で押すまでは送らない
    page.click(".rm-send-ok")
    page.wait_for_selector(".rm-result.ok:has-text('失敗 0件')")  # ジョブ・タスクとバージョンの期日
    assert len(fake.issues) == before + 2
    assert page.locator(".rm-send-table td.res-ok").count() == 3


def test_a_missing_category_is_created_from_the_mapping(app, page, fake, opened):
    on_db(app, lambda db: db.add_team("試験チーム", 1))
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    menu(page, "ファイル", "Redmine 接続設定")
    page.fill(".rm-url", fake.base_url)
    page.fill(".rm-project", "p1")
    page.fill(".rm-key", API_KEY)
    page.click(".rm-test")
    page.wait_for_selector(".rm-result.ok")
    assert "カテゴリ 1件・バージョン 0件" in page.inner_text(".rm-create-row")
    row = page.locator(".rm-map-team tr").filter(has=page.locator("td:first-child", has_text="試験チーム"))
    row.locator(".rm-create-one").click()
    page.wait_for_selector(".rm-confirm")
    assert not any(c["name"] == "試験チーム" for c in fake.categories[1])  # 念を押すまでは作らない
    page.click(".rm-create-ok")
    page.wait_for_selector(".rm-result.ok:has-text('対応づけました')")
    created = next(c for c in fake.categories[1] if c["name"] == "試験チーム")
    assert row.locator("select").input_value() == str(created["id"])
    assert page.locator(".rm-create-all").count() == 0


def test_pull_status_from_redmine(app, page, fake, opened):
    """Redmine で担当者が進めたタスクを取り込む: 取り込みの確認で一覧を見て、選んだものを取り込む（Undo 1回で戻る）。"""
    import contextlib
    import io
    from unittest.mock import patch

    from gui.gantt_generator import build_frames, compute_schedule_from_frames
    from gui.plan_actions import confirm_all
    from redmine_helpers import push, run_task

    def prepare(db):
        team = db.list_teams()[0]["id"]
        wf = db.add_workflow("WF")
        a = db.add_workflow_task(wf, "設計", team, 3)
        b = db.add_workflow_task(wf, "レビュー", team, 2)
        db.add_task_dependency(wf, a, b)
        job = db.add_job("ジョブX", wf, db.list_milestones()[0]["id"], 1)
        with contextlib.redirect_stdout(io.StringIO()):
            df = compute_schedule_from_frames(build_frames(db), verbose=False, distribution_ratio=0.7)
        with patch("gui.plan_actions._now", return_value="2026-10-01T09:00:00"):
            confirm_all(db, df)
        return job, a, b
    job, a, b = on_db(app, prepare)
    r = app.api.call("redmine_test", [fake.base_url, API_KEY, "p1"])["result"]
    app.api.call("redmine_save", [r["url"], API_KEY, "p1", r["project"]["id"], r["mapping"]])
    plan = run_task(app.api, "redmine_push_plan")["result"]
    sent = push(app.api, [i["key"] for i in plan["items"] if i["sendable"]])["result"]["results"]
    issue_a = next(x["issue_id"] for x in sent if x["key"].endswith(f":T_{a}"))
    fake.set_status(issue_a, 2)  # 担当者が着手した

    menu(page, "ファイル", "Redmine から取り込む")
    page.wait_for_selector(".rm-pull-table tbody tr")
    assert page.locator(".rm-view-pull.active").count() == 1
    assert page.locator(".rm-pull-table td.act-pull").count() == 1
    page.click(".rm-pull")
    page.wait_for_selector(".rm-result.ok:has-text('1件を取り込みました')")
    status = lambda: on_db(app, lambda db: next(  # noqa: E731
        t["status"] for t in db.list_job_tasks_with_overrides(job) if t["workflow_task_id"] == a))
    assert status() == "in_progress"
    # 取り込んだ後は、もう一度確認して「取り込むものはありません」
    page.wait_for_selector(".rm-pull-table .empty-row")
    app.api.call("undo")
    assert status() is None
