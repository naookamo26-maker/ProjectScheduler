# 同梱物のライセンス文（Python のパッケージ情報から取れないもの）

`webapp/licenses.py` が、ここの文面と、実行時に使う Python パッケージのライセンス文（インストールされている
パッケージの情報から自動で集める）をまとめて `THIRD_PARTY_LICENSES.txt` を作る。`build.py` が配布物に入れ、
画面の「バージョン情報」→「サードパーティのライセンス」で読める。

| ファイル | 対象 | 入手元 |
| --- | --- | --- |
| `preact-LICENSE.txt` | Preact 10.x（`web/vendor/preact-htm.module.js` に含まれる）。MIT | npm の `preact@10.5.15` パッケージの `LICENSE`（10.x のあいだ文面は同じ） |
| `htm-LICENSE.txt` | htm 3.1.1（同上）。Apache License 2.0 の全文 | npm の `htm@3.1.1` パッケージの `LICENSE` |
| `webview2-sdk-LICENSE.txt` | WebView2 SDK の部品（pywebview が同梱する `Microsoft.Web.WebView2.Core.dll`・`.WinForms.dll`）。BSD-3-Clause 形式 | NuGet の `Microsoft.Web.WebView2` 1.0.3856.49 の `LICENSE.txt` |
| `webview2-sdk-NOTICE.txt` | 上の SDK に含まれる第三者の部品の告知 | 同じパッケージの `NOTICE.txt` |

`web/vendor/` のライブラリや pywebview（WebView2 SDK の版）を上げたときは、ここの文面も入手し直す。
