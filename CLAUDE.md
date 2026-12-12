# CLAUDE.md

## 作業ルール

- 作業の途中経過は日本語で報告すること。
- 画面に関係する実装を行った場合は、その画面のスクリーンショットを共有すること。
- 画面は Web 版（`web/` の HTML/CSS/JS ＋ `webapp/`、pywebview の窓で表示）だけ。PySide6 のデスクトップ版は
  v2.0.0 で削除した。`gui/` は名前だけの名残で、Qt に依存しないデータ・計算の部品（`db.py` など）だけが残っている。
  古い文書（`docs/architecture.md`・`docs/screens.md` など）にある PySide6 の画面の説明は、当時の記録として読む。

## ダークモード

- 画面はライト／ダークの両方で見えること。色は `web/style.css` の CSS 変数（`--surface`・`--text`・
  `--accent` など）を使う。新しい色が要るときは変数を足し、`:root`（ライト）と、ダークの2か所
  （`@media (prefers-color-scheme: dark)` の `:root:not([data-theme="light"])` と `:root[data-theme="dark"]`）の
  **3か所すべて**に値を書く。ライトの色だけを書かない。
- SVG・canvas で描くもの（ガント・ノード図・グラフ）も CSS 変数の色を使う（canvas は `getComputedStyle` で読む）。
- 画面に手を入れたら、スクリーンショットはライトとダークの両方で確かめる。

## バージョン・ビルド（`app_version.py`、`docs/packaging.md`）

- アプリに手を入れる変更（不具合の修正・機能の追加や変更・画面や文言の変更）をしたら、
  **必ずパッチ（末尾の数字）を1つ上げる**（`APP_VERSION` を変えるだけ。1つのPRにつき1回）。
  ドキュメント・テスト・ビルドの設定だけの変更では上げない。
- 少し大きめの変更（新しい機能・タブの追加、使い方が変わる変更など）のときは、
  **マイナー（真ん中の数字）を上げるかどうかを利用者に確認する**。上げたらパッチは0に戻す。
- 配布物（`.exe`・利用者ガイドのPDF）は、利用者が手元の Windows で `python build.py` を実行して作る
  （クラウドの環境では Windows 用の exe は作れない）。

## 多言語対応（`i18n.py`、`docs/roadmap.md` §11）

- 画面・メッセージ・Undoのラベル・出力ファイルの文言（ログは除く）は、原文（日本語）を
  `tr("…")`（差し込みは `tr("{n}件", n=n)`）で包んで書く。後で訳す定数には `N_("…")`。
  `@undoable`・`undo_group`・`bind_undo_session` のラベルは記録時に訳されるので包まない。
- 文言を追加・変更したコミットでは、**同じコミットで `locales/` の3言語（en・vi・zh_CN）の
  訳も更新する**。訳語は `docs/i18n_glossary.md` に必ず従う（新しい用語は先に足す）。
- 訳の抜け・使われなくなった訳・差し込みの食い違い・包み忘れ・import 時に評価される
  `tr()`（モジュール直下・既定引数。定数には `N_()` を使う）は `tests/test_i18n.py`（`core`）が検出する。
  Web版の画面（`web/js/*.js`）の文言も同じ規則で、`tr("…")` の二重引用符の文字列として書く。
  訳の抜け・差し込みの食い違い・包み忘れは `tests/test_web_i18n.py`（`webapi`）が検出する。
- 日付は全言語で `2026-09-24` 形式。コメント・docstring・ログは翻訳しない。

## Undo/Redo

- 画面で編集可能な機能はすべてUndo/Redoで元に戻せること（内容・選択・アクティブタブを復元。フォーカスは復元しない）。
  - 例外: オプション設定（`webapp/settings.py`・オプション画面）はプロジェクトの内容ではないので対象外。
- `ProjectDatabase`(`gui/db.py`)の変更系メソッドには`@undoable("ラベル")`を付け、`_commit()`経由で書き込む。
- 複数DB呼び出し・複数選択への一括操作は`with db.undo_group("ラベル"):`で1つのUndo単位にまとめる。
- 入力欄は、入力を終えたとき（Enter・フォーカスが外れたとき）に1回だけ保存して、1回の入力を1回のUndoにする
  （`web/js/tab_jobs.js` の `CommitInput`、日付は `web/js/date_field.js` の `DateField`）。
- 画面の状態（タブ・選択・各タブの表示状態）は、`web/js/store.js` の state に持つ。呼び出しのたびに
  `web/js/bridge.js` が Undo の記録に添え、Undo/Redo で戻したときに `web/js/actions.js` が戻す。
  新しいタブ・編集機能では、戻したい表示状態を store に持たせる。

## エージェント向けの API（`webapp/agent.py`、`docs/api.md`）

- 起動中は `/api/agent/…` で、AI エージェント・スクリプトから計画の読み取り・試算（`simulate`。複製の上で
  計算して捨てる）・書き込み（`edit`。試算と同じ形の変更を1回の Undo にまとめて書く）ができる。
  居場所と合言葉は `~/.projectscheduler_server.json`。
- 画面の機能（項目・計算・確定の状態・タブ）を変えたら、エージェントからも同じことが読めるように
  `webapp/agent.py` を直し、`docs/api.md` と `tests/test_webapp_agent.py` も合わせて直す。
  試算に変更の種類を足したら、`CHANGE_TYPES` と `docs/api.md` の表にも足す。
- 応答はジョブ・チームなどを**名前**で返し、ID・描画用のデータは出さない。取り消せない操作
  （Redmine への送信）と、保存・確定・変更案の破棄は出さない（人が画面で行う）。書き込みは
  `undo_group` で1回の依頼を1つの Undo にまとめ、先に複製で確かめて半端に書かない。

## テストの実行範囲

テストは「必要な依存パッケージ＝実行コスト」で4階層に分類してある（`pytest.ini`の
`markers`、各テストファイル冒頭の`pytestmark`）。**変更した箇所に対応する階層だけを
実行し、全実行は下記の条件のときだけ行う。**

| マーカー | 対象モジュール | 必要な依存 | 件数 / 時間 |
| --- | --- | --- | --- |
| `core` | `gui/db.py` `gui/db_schema.py` `gui/undo_manager.py` `gui/gantt_edit.py` `gui/resource_histogram.py` `i18n.py` `locales/` `app_version.py` `assets/icon/` `redmine_sync/merge.py` `redmine_sync/dates.py` `redmine_sync/pull.py` | pytestのみ | 173件 / 約4秒 |
| `scheduler` | `project_scheduler.py` `gui/gantt_generator.py` `gui/summary_metrics.py` `gui/plan_confirmation.py` `gui/plan_actions.py` `gui/gantt_row_order.py` | + pandas, numpy | 211件 / 約5秒 |
| `webapi` | `webapp/`（画面の Python 側）、`web/js/`の訳（`tests/test_web_i18n.py`）、`redmine_sync/client.py`（偽Redmine `tests/fake_redmine.py` を相手に） | pytest・pandas・numpy・requests | 189件 / 約30秒 |
| `web` | `web/`（画面） | + Playwright + Chromium（無ければ skip） | 93件 / 約150秒 |

変更したファイル → 実行するコマンド:

| 変更した場所 | コマンド |
| --- | --- |
| `gui/db.py`, `gui/db_schema.py`, `gui/undo_manager.py`, `gui/gantt_edit.py`, `gui/resource_histogram.py`, `i18n.py`, `locales/*.json`, `app_version.py`, `redmine_sync/merge.py`, `redmine_sync/dates.py`, `redmine_sync/pull.py` | `pytest -m core` |
| `redmine_sync/client.py`, `redmine_sync/errors.py`, `tests/fake_redmine.py` | `pytest -m webapi tests/test_redmine_client.py` |
| `project_scheduler.py`, `gui/gantt_generator.py`, `gui/summary_metrics.py`, `gui/plan_confirmation.py`, `gui/plan_actions.py`, `gui/gantt_row_order.py` | `pytest -m scheduler` |
| `webapp/*.py`, `run_web.py`, `web/js/*.js`（文言・訳）, `tests/js_strings.py` | `pytest -m "core or webapi"`（`test_i18n.py` が `webapp/`・`web/js/` も調べるため） |
| `web/`（画面: `index.html`・`style.css`・`js/`）, `webapp/main.py`（起動・HTTP） | `pytest -m "core or webapi or web"` |
| `build.py`, `packaging/`, `scripts/build_icon.py`, `assets/icon/`, `licenses/` | `pytest -m "core or webapi"`（アイコン・spec・ライセンス文の確認）。ビルドそのものは利用者が手元で行う |
| ドキュメント・README・コメントのみ | 実行しない |

- 複数階層にまたがる変更は、まとめて指定する: `pytest -m "core or scheduler"`。
- DB層(`core`)を変えた場合、その上に乗る`scheduler`・`webapi`も壊れうる。判断に迷ったら
  **上位の階層まで含める**（`pytest -m "not web"` が中間の安全策として使える）。

### 全実行（`pytest`）を行う条件

次のいずれかに当てはまるときだけ、引数なしの`pytest`で666件すべてを回す。

- 利用者から明示的に「全部回して」と指示があったとき。
- 影響が横断的な変更をしたとき。具体的には、DBスキーマの変更（`gui/db_schema.py`・
  マイグレーション）、Undo/Redo基盤の変更（`@undoable`・`undo_group`・`UndoManager`）、
  スケジューリングアルゴリズム本体の変更、複数タブにまたがるリファクタリング、
  依存パッケージの更新。
- 上記に当たる変更を含んだままコミットする直前。

### 出力を増やさない

- `pytest.ini`の`addopts`で`-q --no-header --tb=short`が既定になっている。
  **`-v`は付けない**（666件のテスト名が出力を埋めるだけで、得られる情報は増えない）。
- 失敗を追うときは、全体を回し直さず、失敗したテストだけを名指しで再実行する:
  `pytest tests/test_undo_redo.py::test_foo --tb=long`

### 環境セットアップ（必要な階層のぶんだけ）

- `core`のみ: `pip install pytest`
- `scheduler`まで: 上記 + `pip install pandas numpy`
- `webapi`まで: 上記 + `pip install requests`（`pip install -r requirements.txt` でもよい）
- `web`まで: 上記 + `pip install playwright`（Chromium は環境に入っている。`playwright install` は不要。
  pip で入れた Playwright と版が合わないときは、テストが `/opt/pw-browsers/chromium` を自動で使う）
- 依存が足りない階層のテストは、collectエラーではなく**skip**になる。skip行が出るのは
  正常であり、原因を調査する必要はない。

## ドキュメント・ファイルの読み方

必要な範囲だけを読む。フォルダ全体・ファイル全体を無条件に読まない。

各ドキュメントの担当範囲。**該当するものだけ、該当する節だけ**を読む。

| ファイル | 内容 | 読むとき |
| --- | --- | --- |
| `docs/architecture.md` (1508行) | 全体構成・データフロー・Undo/Redo・各機能の内部設計（PySide6 の画面の部分は v2.0.0 より前の記録） | 実装の設計判断に関わるとき。長いので`grep -n '^## ' docs/architecture.md`で目次を出し、該当する節だけを読む |
| `docs/screens.md` (1187行) | タブごとの画面仕様（PySide6 の画面のときに書いたもの。操作・検証の規則は Web 版も同じ） | 画面の仕様を変えるとき。該当タブの節だけ |
| `docs/db_design.md` (183行) | テーブル定義・設計判断 | スキーマ・永続化を変えるとき |
| `docs/requirements.md` (172行) | 要件定義・スコープ | 仕様の妥当性やスコープ外かどうかを判断するとき |
| `docs/roadmap.md` (494行) | 今後の検討メモ | 今後の方針を問われたときだけ。通常の実装時には不要 |
| `docs/packaging.md` | 配布物（`.exe`・利用者ガイドPDF）の作り方（`build.py`） | `build.py`・`packaging/`・ビルドを触るとき |
| `docs/user_guide/` | 利用者向けドキュメント（原稿・撮影/ビルドの手順・執筆方針は`outline.md`） | 利用者向けドキュメントを書く・直すとき。画面を変えたら画像の撮り直しを検討する |
| `docs/project_analysis_tab_design.md` (337行) | プロジェクト分析タブ（実装中）の設計案 | プロジェクト分析タブの実装・仕様を検討するときだけ |
| `docs/redmine_integration_design.md` | Redmine 連携の設計案（項目ごとの正・3者比較・変更案としての取り込み・着手順） | Redmine 連携を設計・実装するときだけ |
| `docs/api.md` | AI エージェント・スクリプト向けの HTTP API（`webapp/agent.py`。エージェントが読んでそのまま使う形） | エージェント向けの API を触るとき・画面の機能を変えたとき（下の「エージェント向けの API」） |
| `docs/web_migration_plan.md` | 画面の Web 化（PySide6 → pywebview）の移行の記録・画面の見直しの記録 | Web 版の画面の設計判断を調べるとき・`prototype/webview_jobs/` を触るとき |

コードを読むときは、まず`grep -n`で対象の定義位置を特定し、その周辺だけを読む。
特に大きいモジュール（`gui/db.py` 2779行、`project_scheduler.py` 2039行、
`web/js/gantt_canvas.js` 958行、`web/style.css` 921行、`web/js/tab_jobs.js`）を
先頭から全部読むのは最後の手段にする。

次のファイルは読み込まない（生成物・バイナリで、読んでも設計判断の役に立たない）。

- `data/*.pschedule`（SQLiteのバイナリ）。中身が必要なら`gui/db.py`のAPI経由か
  `sqlite3`で必要な行だけを取り出す
- `output/`配下の生成物
