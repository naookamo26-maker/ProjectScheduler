"""Redmine 連携のダイアログの処理（webapp/redmine.py・redmine_sync/probe.py）を、偽 Redmine で確かめる。
段階1（接続・点検・対応づけ・取得して確認）。Redmine へは書き込まない。"""

import pytest

pytest.importorskip("requests")
pytest.importorskip("keyring")

from fake_redmine import API_KEY, FakeRedmine  # noqa: E402
from redmine_helpers import run_task  # noqa: E402

from gui.db import ProjectDatabase  # noqa: E402
from redmine_sync.probe import candidate_roots, project_from_url  # noqa: E402
from webapp.api import Api  # noqa: E402
from webapp.events import EventQueue  # noqa: E402
from webapp.settings import AppSettings  # noqa: E402

pytestmark = pytest.mark.webapi


@pytest.fixture(autouse=True)
def memory_keyring(monkeypatch):
    """OS の資格情報の代わりに、メモリに置く。"""
    import keyring

    store = {}
    monkeypatch.setattr(keyring, "get_password", lambda s, u: store.get((s, u)))
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: store.__setitem__((s, u), p))
    return store


@pytest.fixture
def fake():
    f = FakeRedmine()
    f.admin = True
    f.add_project(1, "開発")  # 識別子は p1
    f.categories[1] = [{"id": 11, "name": "チームA"}, {"id": 12, "name": "外注"}]
    f.custom_fields = [{"id": 101, "name": "計画日数"}, {"id": 102, "name": "PSキー"}]
    f.add_version(21, 1, "M1", due_date="2026-12-01")
    f.statuses = [{"id": 1, "name": "新規", "is_closed": False}, {"id": 2, "name": "進行中", "is_closed": False},
                  {"id": 3, "name": "レビュー待ち", "is_closed": False}, {"id": 5, "name": "終了", "is_closed": True}]
    f.start()
    yield f
    f.stop()


@pytest.fixture
def api(tmp_path):
    path = tmp_path / "r.pschedule"
    db = ProjectDatabase.create_new(str(path))
    db.set_project("P", "2026-10-05")
    db.add_team("チームA", 2)
    db.add_team("チームB", 1)
    db.add_milestone("M1", "2026-12-01")
    db.save()
    db.close()
    a = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    assert "error" not in a.call("open_project", [str(path), True])
    yield a
    a.shutdown()


def ok(response):
    assert "error" not in response, response
    return response["result"]


def test_url_discovery_candidates():
    assert candidate_roots("https://h/redmine/projects/p1/issues")[:2] == [
        "https://h/redmine/projects/p1/issues", "https://h/redmine"]
    assert project_from_url("https://h/redmine/projects/p1/issues") == "p1"
    assert project_from_url("https://h/redmine") is None


def test_connection_test_finds_the_root_and_checks_the_project(api, fake):
    fake.prefix = "/redmine"
    r = ok(api.call("redmine_test", [fake.base_url + "/redmine/projects/p1/issues", API_KEY, ""]))
    assert r["url"] == fake.base_url + "/redmine"  # プロジェクトの画面の URL からトップを探した
    assert r["project_identifier"] == "p1" and r["project"]["name"] == "開発"
    assert r["usable"]
    checks = {c["key"]: c for c in r["checks"]}
    assert checks["custom_fields"]["level"] == "warn" and checks["custom_fields"]["detail"] == ["同期元ID"]
    # 対応づけの既定: 同じ名前を結び、ステータスは 新規=未着手・終了=完了・ほか=進行中
    teams = {t["name"]: t["id"] for t in r["teams"]}
    assert r["mapping"]["teams"] == {str(teams["チームA"]): 11, str(teams["チームB"]): None}
    assert list(r["mapping"]["milestones"].values()) == [21]
    assert r["mapping"]["statuses"] == {"1": "not_started", "2": "in_progress", "3": "in_progress", "5": "done"}


@pytest.mark.parametrize("setup, code", [
    (lambda f: None, "redmine_unauthorized"),
    (lambda f: setattr(f, "rest_enabled", False), "redmine_forbidden"),
])
def test_connection_failures_are_explained(api, fake, setup, code):
    setup(fake)
    key = "wrong" if code == "redmine_unauthorized" else API_KEY
    r = api.call("redmine_test", [fake.base_url, key, "p1"])
    assert r["code"] == code and r["error"]


def test_an_unknown_project_is_reported_as_a_check(api, fake):
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "nope"]))
    assert not r["usable"]
    assert r["checks"] == [{"key": "project", "level": "ng", "detail": ["nope"]}]


def test_a_non_admin_cannot_check_custom_fields(api, fake):
    fake.admin = False
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    assert r["usable"]
    assert {c["key"]: c["level"] for c in r["checks"]}["admin"] == "warn"


def test_saving_keeps_the_key_out_of_the_project_file_and_is_undoable(api, fake, memory_keyring):
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    ok(api.call("redmine_save", [r["url"], API_KEY, "p1", r["project"]["id"], r["mapping"]]))
    state = ok(api.call("redmine_state"))
    assert state["config"]["base_url"] == fake.base_url and state["has_key"]
    assert list(memory_keyring.values()) == [API_KEY]
    config = api._db_thread.submit(lambda: api.session.db.get_redmine_config()).result()
    assert API_KEY not in str(config)
    # 保存したキーで、キーを入れずにもう一度テストできる
    assert ok(api.call("redmine_test", [fake.base_url, "", "p1"]))["usable"]
    # 別のサーバーへは、保存したキーを送らない
    r = api.call("redmine_test", ["https://other.example.com", "", "p1"])
    assert r["code"] == "key_required"
    # 接続設定の保存は Undo で戻る（キーは OS の資格情報なので残る）
    ok(api.call("undo"))
    assert ok(api.call("redmine_state"))["config"] is None


def test_preview_classifies_issues_without_writing(api, fake):
    fake.add_issue(1, 1, "ジョブ1", status_id=2)
    fake.add_issue(2, 1, "ジョブ1 / 設計", parent=1, category=11, status_id=5, start_date="2026-10-05",
                   due_date="2026-10-07", version=21)
    fake.add_issue(3, 1, "ジョブ1 / 実装", parent=1, category=12, status_id=2)
    fake.add_issue(4, 1, "実装の分担（田中）", parent=3, status_id=1)
    fake.add_issue(5, 1, "突発の調査", status_id=1)
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    mapping = r["mapping"]
    del mapping["statuses"]["3"]  # 対応の無いステータスを作る（使われていないので、未対応には出ない）
    ok(api.call("redmine_save", [r["url"], API_KEY, "p1", r["project"]["id"], mapping]))
    requests_before = len(fake.requests)

    p = ok(run_task(api, "redmine_preview"))
    assert p["total"] == 5
    assert [(i["id"], i["role"]) for i in p["issues"]] == [
        (1, "job"), (2, "task"), (3, "task"), (4, "split"), (5, "job")]
    assert p["counts"]["roles"] == {"job": 2, "task": 2, "split": 1}
    assert p["counts"]["states"] == {"not_started": 2, "in_progress": 2, "done": 1, "unmapped": 0}
    row = p["issues"][1]
    assert (row["team"], row["milestone"], row["state"], row["closed"]) == ("チームA", "M1", "done", True)
    assert p["unmapped"]["categories"] == ["外注"]  # 対応するチームの無いカテゴリ
    # 読むだけ（書き込みのリクエストを送っていない）
    assert all(method == "GET" for method, _ in fake.requests[requests_before:])


def test_preview_needs_a_saved_configuration(api):
    assert run_task(api, "redmine_preview")["code"] == "not_configured"


def test_missing_categories_and_versions_can_be_created(api, fake):
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    teams = {t["name"]: t["id"] for t in r["teams"]}
    ms = r["milestones"][0]["id"]
    fake.versions.clear()  # マイルストーンに対応するバージョンが無い状態
    created = ok(api.call("redmine_create_targets", [r["url"], API_KEY, "p1", [teams["チームB"]], [ms]]))
    assert created["errors"] == []
    cat_id = created["teams"][str(teams["チームB"])]
    assert {"id": cat_id, "name": "チームB"} in created["categories"]
    version = fake.versions[created["milestones"][str(ms)]]
    # マイルストーンの締切（2026-12-01 より前に終える）→ Redmine の期日はその前日
    assert (version["name"], version["due_date"]) == ("M1", "2026-11-30")


def test_creating_without_permission_explains_why(api, fake):
    fake.manage_forbidden = True
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    teams = {t["name"]: t["id"] for t in r["teams"]}
    created = ok(api.call("redmine_create_targets", [r["url"], API_KEY, "p1", [teams["チームB"]], []]))
    assert created["teams"] == {} and "権限がありません" in created["errors"][0]


def test_custom_field_ids_are_found_from_issues_without_admin(api, fake):
    fake.admin = False
    fake.add_issue(1, 1, "既存のチケット", custom_fields=[{"id": 101, "name": "計画日数", "value": ""},
                                                       {"id": 102, "name": "PSキー", "value": ""}])
    r = ok(api.call("redmine_test", [fake.base_url, API_KEY, "p1"]))
    assert r["mapping"]["custom_fields"] == {"計画日数": 101, "PSキー": 102}
    assert {c["key"]: c["detail"] for c in r["checks"]}["custom_fields"] == ["同期元ID"]
