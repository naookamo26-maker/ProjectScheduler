"""webapp/main.py のブラウザ用 HTTP サーバーのテスト（ブラウザは使わず、素の HTTP で確かめる）。"""

import http.client
import json
import threading

import pytest

from webapp.api import Api
from webapp.main import make_server
from webapp.settings import AppSettings

pytestmark = pytest.mark.webapi


@pytest.fixture
def server(tmp_path):
    api = Api(settings=AppSettings(str(tmp_path / "s.ini")))
    srv = make_server(api)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()
    api.shutdown()


def request(server, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, data


def call(server, name, args=None, token=None, headers=None):
    h = {"X-Api-Token": server.token if token is None else token, "Content-Type": "application/json"}
    h.update(headers or {})
    return request(server, "POST", "/api/call", json.dumps({"name": name, "args": args or []}), h)


def test_the_page_is_served_with_the_token_embedded(server):
    status, body = request(server, "GET", "/")
    assert status == 200 and server.token.encode() in body and b"__API_TOKEN__" not in body
    status, js = request(server, "GET", "/js/app.js")
    assert status == 200 and b"import" in js


def test_static_files_have_the_right_types(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
    for path, expected in (("/style.css", "text/css"), ("/js/app.js", "text/javascript")):
        conn.request("GET", path)
        response = conn.getresponse()
        response.read()
        assert response.getheader("Content-Type").startswith(expected), path
    conn.close()


@pytest.mark.parametrize("path", ["/../webapp/api.py", "/%2e%2e/webapp/api.py", "/js/../../run_web.py", "/nope.js", "/js"])
def test_files_outside_the_web_folder_are_not_served(server, path):
    status, _ = request(server, "GET", path)
    assert status in (403, 404)


def test_api_calls_work_with_the_token(server):
    status, body = call(server, "app_state")
    assert status == 200 and json.loads(body)["result"]["project"]["open"] is False


def test_api_calls_without_the_right_token_are_refused(server):
    assert call(server, "app_state", token="")[0] == 403
    assert call(server, "app_state", token="wrong")[0] == 403
    assert request(server, "POST", "/api/call", b"{}")[0] == 403
    assert request(server, "GET", "/api/events?after=0&timeout=0")[0] == 403


def test_requests_for_another_host_name_are_refused(server):
    """DNS リバインディング対策: Host が 127.0.0.1 / localhost 以外なら受けない。"""
    assert call(server, "app_state", headers={"Host": "evil.example.com"})[0] == 403
    assert request(server, "GET", "/", headers={"Host": "evil.example.com"})[0] == 403


def test_only_post_to_the_call_path_runs_api(server):
    h = {"X-Api-Token": server.token}
    assert request(server, "POST", "/other", b"{}", h)[0] == 403
    assert request(server, "GET", "/api/call", headers=h)[0] in (403, 404)


def test_events_are_long_polled(server):
    h = {"X-Api-Token": server.token}
    status, body = request(server, "GET", "/api/events?after=0&timeout=0", headers=h)
    assert status == 200 and json.loads(body)["events"] == []
    call(server, "new_project")
    status, body = request(server, "GET", "/api/events?after=0&timeout=0", headers=h)
    events = json.loads(body)["events"]
    assert [e["type"] for e in events] == ["db_changed"]
    assert json.loads(body)["last_seq"] == events[-1]["seq"]
