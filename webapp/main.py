"""
Web 版の起動（docs/web_migration_plan.md 1-1）。

    python run_web.py [プロジェクト.pschedule]             # pywebview の窓（Windows は WebView2）
    python run_web.py [プロジェクト.pschedule] --browser   # 既定のブラウザで開く（開発・自動テスト用）

どちらも画面は同じ `web/`、呼び出し口も同じ（`webapp/api.py`）。違いは次の3点。

- 窓: `js_api` で `call` を公開し、知らせは `window.evaluate_js` で画面の関数を呼んで届ける。
  ファイルを開く・保存するダイアログは pywebview のもの。窓を閉じるときは未保存を確認する
- ブラウザ: `127.0.0.1` の HTTP。`POST /api/call` が呼び出し口、`GET /api/events` が知らせ
  （長めに待つ問い合わせ）。ダイアログは使えないので、画面がパスを尋ねる
- どちらも、PC 内の他のプログラムや他のサイトから勝手に呼ばれないよう、起動のたびに作る
  合言葉（トークン）を画面に埋め込み、呼び出しに添えさせる（ブラウザ）。窓は js_api なので不要

AI エージェント・スクリプト向けの API（`/api/agent/…`、webapp/agent.py・docs/api.md）は、どちらの起動でも
同じ HTTP サーバーで受ける（窓の版では、そのためだけに裏でサーバーを動かす）。居場所と合言葉は
`~/.projectscheduler_server.json` に書き出す。`--no-agent-api` で出さない。
"""

import argparse
import json
import mimetypes
import queue
import secrets
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import i18n
from webapp import agent
from webapp.api import Api
from webapp.settings import AppSettings

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
TOKEN_PLACEHOLDER = "__API_TOKEN__"
AGENT_PREFIX = "/api/agent/"
FILE_TYPES = ("Project Scheduler Files (*.pschedule)", "All files (*.*)")


def web_dir():
    """画面のファイルの置き場所（PyInstaller の1ファイル exe では展開先の中）。"""
    base = getattr(sys, "_MEIPASS", None)
    return (Path(base) if base else ROOT) / "web"


# -- ブラウザ（HTTP） -------------------------------------------------------------------------

def make_server(api, port=0, token=None, directory=None):
    """127.0.0.1 の HTTP サーバーを作る（まだ動かさない）。server.token が合言葉。"""
    root = Path(directory or web_dir()).resolve()
    token = token or secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _host_ok(self):
            # DNS リバインディング対策: 自分のアドレス宛てのリクエストだけ受ける
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("127.0.0.1", "localhost")

        def _send(self, status, body, ctype):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, status=200):
            self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _authorized(self):
            given = self.headers.get("X-Api-Token") or ""
            bearer = self.headers.get("Authorization") or ""
            if not given and bearer.lower().startswith("bearer "):
                given = bearer[7:].strip()
            return self._host_ok() and secrets.compare_digest(given, token)

        def do_GET(self):
            if not self._host_ok():
                self.send_error(403)
                return
            url = urlsplit(self.path)
            if url.path.startswith(AGENT_PREFIX):
                params = {k: v[-1] for k, v in parse_qs(url.query).items()}
                self._agent("GET", url.path, params)
                return
            if url.path == "/api/events":
                if not self._authorized():
                    self.send_error(403)
                    return
                query = parse_qs(url.query)
                after = int(query.get("after", ["0"])[0] or 0)
                timeout = min(float(query.get("timeout", ["25"])[0] or 25), 60.0)
                self._json({"events": api.events.poll(after, timeout=timeout),
                            "last_seq": api.events.last_seq})
                return
            rel = url.path.lstrip("/") or "index.html"
            target = (root / rel).resolve()
            if root not in target.parents or not target.is_file():
                self.send_error(404)
                return
            body = target.read_bytes()
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".js":
                ctype = "text/javascript"
            if target.name == "index.html":
                body = body.replace(TOKEN_PLACEHOLDER.encode(), token.encode())
            self._send(200, body, ctype + ("; charset=utf-8" if ctype.startswith("text/") else ""))

        def _agent(self, method, path, params):
            """エージェント向けの API（webapp/agent.py・docs/api.md）。合言葉は X-Api-Token か
            Authorization: Bearer で渡す（~/.projectscheduler_server.json に書いてある）。"""
            if not self._authorized():
                self._json({"error": "forbidden: send the token in X-Api-Token", "code": "forbidden"}, 403)
                return
            status, body = agent.handle(api, method, path[len(AGENT_PREFIX):], params)
            self._json(body, status)

        def do_POST(self):
            path = urlsplit(self.path).path
            if path.startswith(AGENT_PREFIX):
                if not self._host_ok():
                    self.send_error(403)
                    return
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
                try:
                    params = json.loads(raw or b"{}")
                except ValueError:
                    params = None
                if not isinstance(params, dict):
                    self._json({"error": "bad request: JSON object expected", "code": "bad_request"}, 400)
                    return
                self._agent("POST", path, params)
                return
            if path != "/api/call" or not self._authorized():
                self.send_error(403)
                return
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0)
            self._json(api.call_json(body))

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request, client_address):
            # 画面（ブラウザ）が閉じて、待っていた問い合わせが切れたときの例外は無視する
            if isinstance(sys.exc_info()[1], ConnectionError):
                return
            super().handle_error(request, client_address)

    server = Server(("127.0.0.1", port), Handler)
    server.token = token
    server.url = f"http://127.0.0.1:{server.server_address[1]}/"
    return server


def run_browser(api, port=0, open_browser=True, agent_api=True):
    server = make_server(api, port)
    print(f"ブラウザで開いてください: {server.url}  （終了は Ctrl+C）")
    if agent_api:
        print(f"エージェント向けの API: {agent.write_server_file(server, 'browser')}")
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if agent_api:
            agent.remove_server_file()


def start_agent_server(api, port=0):
    """窓の版で、エージェント向けの API だけのために HTTP サーバーを裏で動かす（画面は js_api のまま）。
    同じサーバーで画面のファイルも返すが、合言葉は居場所のファイルにしか書かない。"""
    server = make_server(api, port)
    thread = threading.Thread(target=server.serve_forever, name="agent-http", daemon=True)
    thread.start()
    agent.write_server_file(server, "window")
    return server


def stop_agent_server(server):
    if server is None:
        return
    server.shutdown()
    server.server_close()
    agent.remove_server_file()


# -- 窓（pywebview） --------------------------------------------------------------------------

class JsApi:
    """pywebview に渡す、JS から見える口。公開するのは次のメソッドだけにする
    （api の属性ごと公開すると、DB などの内部まで JS から辿れてしまうため）。"""

    def __init__(self, api, window_holder):
        self._api = api
        self._holder = window_holder

    def call(self, name, args=None, ui_state=None):
        return self._api.call(name, args, ui_state)

    def pick_open_path(self):
        import webview
        picked = self._holder["window"].create_file_dialog(
            webview.OPEN_DIALOG, allow_multiple=False, file_types=FILE_TYPES)
        return picked[0] if picked else None

    def pick_save_path(self, suggested=""):
        import webview
        name = Path(suggested).name if suggested else ""
        folder = str(Path(suggested).parent) if suggested else ""
        picked = self._holder["window"].create_file_dialog(
            webview.SAVE_DIALOG, directory=folder, save_filename=name, file_types=FILE_TYPES)
        if not picked:
            return None
        return picked if isinstance(picked, str) else picked[0]

    def set_title(self, title):
        self._holder["window"].set_title(str(title))


class EventSender:
    """Python からの知らせを画面へ送る係（窓）。知らせる側は渡すだけで待たず、専用のスレッドが順番に
    `window.evaluate_js` で画面の関数を呼ぶ。

    evaluate_js は、JavaScript の結果が窓の UI スレッドに戻るのを待つ。pywebview は窓の「閉じる」の合図
    （closing）の処理を UI スレッドの上で呼ぶので、そこから直接 evaluate_js を呼ぶと、UI スレッドが自分を
    待って止まる（✕ボタン → 未保存の確認 → 操作に反応しなくなる、の原因だった）。"""

    def __init__(self, evaluate_js):
        self._evaluate_js = evaluate_js
        self._queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="event-sender", daemon=True)
        self._thread.start()

    def __call__(self, event):
        self._queue.put(event)

    def stop(self):
        self._queue.put(None)

    def _run(self):
        while True:
            event = self._queue.get()
            if event is None:
                return
            # 画面の関数を呼んで知らせる。窓が閉じかけのときは黙って捨てる
            try:
                self._evaluate_js(f"window.__onApiEvent && window.__onApiEvent({json.dumps(event)})")
            except Exception:  # noqa: BLE001
                pass


def dropped_project_path(event):
    """窓へのドロップの知らせ（pywebview の DOM イベント）から、開く .pschedule のパスを取り出す。無ければ None。
    pywebview は、Python 側でドロップを受け取る処理を登録したときだけ、ファイルに実際の場所
    （pywebviewFullPath）を付ける（画面側の File には付かない）。"""
    files = ((event or {}).get("dataTransfer") or {}).get("files") or []
    for f in files:
        path = (f or {}).get("pywebviewFullPath")
        if path and str(path).lower().endswith(".pschedule"):
            return str(path)
    return None


def run_window(api, width=1400, height=860, agent_api=True, port=0):
    import webview  # pywebview（Windows では WebView2 を使う）

    agent_server = None
    if agent_api:
        try:
            agent_server = start_agent_server(api, port)
        except OSError as e:  # ポートが使えないなどでも、画面は開く
            print(f"エージェント向けの API を起動できませんでした: {e}", file=sys.stderr)

    holder = {}
    js_api = JsApi(api, holder)
    window = webview.create_window(
        i18n.tr("プロジェクトスケジューラー"), str(web_dir() / "index.html"),
        js_api=js_api, width=width, height=height)
    holder["window"] = window
    forced = threading.Event()

    # 知らせは専用のスレッドから送る（UI スレッドの上で evaluate_js を待たない。EventSender の説明）
    deliver = EventSender(window.evaluate_js)
    api.events.add_listener(deliver)

    def on_closing():
        # 未保存の変更があれば閉じるのをやめ、画面に保存・破棄・キャンセルを尋ねさせる。
        # 画面が決めたら `quit` を呼ぶ（api.quit_hook）。
        if forced.is_set():
            return True
        check = api.call("close_check")
        if check.get("result", {}).get("can_close", True):
            return True
        api.events.emit("close_requested")
        return False

    def quit_now():
        forced.set()
        window.destroy()

    window.events.closing += on_closing
    api.quit_hook = quit_now

    # ファイルのドロップ: 文書全体で受け取り、.pschedule なら画面に開かせる（未保存の確認は画面の「開く」と同じ）
    def on_drop(event):
        path = dropped_project_path(event)
        if path:
            api.events.emit("file_dropped", {"path": path})

    registered = threading.Event()

    def on_loaded():
        if registered.is_set():
            return
        registered.set()
        from webview.dom import DOMEventHandler

        window.dom.document.events.drop += DOMEventHandler(on_drop, prevent_default=True, stop_propagation=True)

    window.events.loaded += on_loaded
    try:
        webview.start()
    finally:
        deliver.stop()
        stop_agent_server(agent_server)


# -- 入口 ---------------------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Project Scheduler (web version)")
    parser.add_argument("project", nargs="?", help=".pschedule file to open")
    parser.add_argument("--browser", action="store_true", help="open in the default browser instead of a window")
    parser.add_argument("--port", type=int, default=0,
                        help="port of the local HTTP server (default: any free port)")
    parser.add_argument("--no-open", action="store_true", help="with --browser, do not open the browser automatically")
    parser.add_argument("--no-agent-api", action="store_true",
                        help="do not publish the HTTP API for AI agents (~/.projectscheduler_server.json)")
    args = parser.parse_args(argv)

    settings = AppSettings()
    i18n.set_language(settings.get("language"))
    api = Api(settings=settings)
    try:
        if args.project:
            response = api.call("open_project", [str(Path(args.project).resolve()), True])
            if "error" in response:
                print(response["error"], file=sys.stderr)
                return 1
        if args.browser:
            run_browser(api, args.port, open_browser=not args.no_open, agent_api=not args.no_agent_api)
        else:
            run_window(api, agent_api=not args.no_agent_api, port=args.port)
    finally:
        api.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
