"""Redmine の通信部品（redmine_sync/client.py）を、偽 Redmine（tests/fake_redmine.py）で確かめる。"""

import pytest

pytest.importorskip("requests")

from fake_redmine import API_KEY, FakeRedmine  # noqa: E402

from redmine_sync.client import RedmineClient, normalize_url, parse_retry_after, same_server  # noqa: E402
from redmine_sync.errors import ErrorCode, RedmineError  # noqa: E402

# 分類: webapi（requests が要る。画面は使わない）
pytestmark = pytest.mark.webapi


@pytest.fixture
def fake():
    f = FakeRedmine()
    f.add_project(1, "開発")
    f.categories[1] = [{"id": 11, "name": "チームA"}, {"id": 12, "name": "チームB"}]
    f.custom_fields = [{"id": 101, "name": "計画日数", "field_format": "int"},
                       {"id": 102, "name": "PSキー", "field_format": "string"}]
    f.start()
    yield f
    f.stop()


@pytest.fixture
def client(fake):
    c = RedmineClient(fake.base_url, API_KEY)
    yield c
    c.close()


def test_urls_are_normalized_and_the_key_stays_on_the_same_server():
    assert normalize_url(" redmine.example.com/ ") == "https://redmine.example.com"
    with pytest.raises(RedmineError):
        normalize_url("ftp://x")
    assert same_server("http://h:80", "https://h/issues")  # http → https は許す
    assert not same_server("https://h", "https://other/issues")
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after("x") is None


def test_project_by_identifier_with_categories(client):
    p = client.project("p1")
    assert p["id"] == 1
    assert [c["name"] for c in p["issue_categories"]] == ["チームA", "チームB"]


def test_create_update_and_list_issues(client, fake):
    job = client.create_issue({"project_id": 1, "subject": "ジョブ1"})
    task = client.create_issue({
        "project_id": 1, "subject": "ジョブ1 / 設計", "parent_issue_id": job["id"], "category_id": 11,
        "start_date": "2026-10-05", "due_date": "2026-10-07",
        "custom_fields": [{"id": 101, "value": "3"}, {"id": 102, "value": "JOB_001:T_001"}],
    })
    assert task["parent"]["id"] == job["id"]
    assert task["category"]["name"] == "チームA"
    assert {cf["id"]: cf["value"] for cf in task["custom_fields"]} == {101: "3", 102: "JOB_001:T_001"}

    client.update_issue(task["id"], {"due_date": "2026-10-09", "status_id": 5})
    got = client.issue(task["id"])
    assert got["due_date"] == "2026-10-09"
    assert got["status"]["is_closed"] and got["closed_on"]
    assert got["journals"][-1]["details"][0]["name"] == "status_id"

    # 終了したものも含めて、親で絞り込める
    assert [i["id"] for i in client.issues(1, parent_id=job["id"])] == [task["id"]]
    assert [i["id"] for i in client.issues(1, include_closed=False)] == [job["id"]]

    # 開き直すと closed_on は消える
    client.update_issue(task["id"], {"status_id": 2})
    assert client.issue(task["id"], include=None)["closed_on"] is None


def test_listing_reads_every_page(client, fake):
    for i in range(1, 231):
        fake.add_issue(i, 1, f"チケット{i}")
    assert len(client.issues(1)) == 230


def test_issues_updated_since(client, fake):
    fake.add_issue(1, 1, "古い", updated_on="2026-01-01T00:00:00Z")
    fake.add_issue(2, 1, "新しい", updated_on="2026-12-01T00:00:00Z")
    assert [i["id"] for i in client.issues(1, updated_since="2026-06-01T00:00:00+00:00")] == [2]


@pytest.mark.parametrize("status, code", [
    (401, ErrorCode.UNAUTHORIZED), (403, ErrorCode.FORBIDDEN), (404, ErrorCode.NOT_FOUND),
    (422, ErrorCode.UNPROCESSABLE), (429, ErrorCode.RATE_LIMITED), (503, ErrorCode.SERVER_ERROR),
])
def test_http_errors_become_codes(client, fake, status, code):
    fake.fail_next = status
    with pytest.raises(RedmineError) as e:
        client.project("p1")
    assert e.value.code == code
    assert e.value.retryable == (code in (ErrorCode.RATE_LIMITED, ErrorCode.SERVER_ERROR))


def test_a_wrong_key_and_invalid_input(fake):
    c = RedmineClient(fake.base_url, "wrong")
    with pytest.raises(RedmineError) as e:
        c.current_user()
    assert e.value.code == ErrorCode.UNAUTHORIZED
    c.close()
    c = RedmineClient(fake.base_url, API_KEY)
    with pytest.raises(RedmineError) as e:
        c.create_issue({"project_id": 1, "subject": ""})
    assert e.value.code == ErrorCode.UNPROCESSABLE and "Subject" in e.value.detail
    c.close()


def test_nothing_is_sent_after_cancel(client, fake):
    client.cancel()
    before = len(fake.requests)
    with pytest.raises(RedmineError) as e:
        client.project("p1")
    assert e.value.code == ErrorCode.CANCELLED
    assert len(fake.requests) == before


def test_a_connection_failure_is_retryable():
    c = RedmineClient("http://127.0.0.1:9", API_KEY, timeout=(0.5, 0.5))
    with pytest.raises(RedmineError) as e:
        c.current_user()
    assert e.value.code in (ErrorCode.CONNECTION_FAILED, ErrorCode.TIMEOUT) and e.value.retryable
    c.close()


def test_the_key_is_not_sent_to_another_host_on_redirect(client):
    """別のホストへのリダイレクトは追わない（API キーを渡さない）。"""
    import io

    import requests

    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        resp = requests.Response()
        resp.status_code = 302
        resp.headers["Location"] = "https://evil.example.com/steal"
        resp.raw = io.BytesIO(b"")
        return resp

    client.session.request = fake_request
    with pytest.raises(RedmineError) as e:
        client.project("p1")
    assert e.value.code == ErrorCode.OTHER_HOST
    assert len(calls) == 1  # 移動先へは送っていない
