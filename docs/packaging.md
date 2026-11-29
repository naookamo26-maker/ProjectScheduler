# 配布物の作り方（`.exe`・利用者ガイドPDF）

アプリ（`run_web.py`。画面は pywebview の窓、Windows では WebView2）を PyInstaller で Windows 向けの
実行ファイルに固め、利用者ガイドの PDF と一緒にまとめる手順。**ビルドは手元で行う**
（以前の GitHub Actions のビルドは v2.0.0 で削除した）。

## 重要な制約: クロスコンパイル不可

PyInstaller は**クロスコンパイルに対応していない**——ビルドを実行した OS 向けのバイナリしか生成できない。
Windows 用の `.exe` は **Windows で実行して作る**（Linux・macOS で実行すると、その OS 用の実行ファイルが
できる。手順の確かめには使える）。

## 手順（`build.py`）

リポジトリ直下の `build.py` が、必要なパッケージの確認・exe・PDF・まとめまでを1回で行う。

```powershell
python build.py --install      # 初回: requirements-build.txt のパッケージを入れてから作る
python build.py                # 2回目以降
```

できあがるもの（バージョンは `app_version.py` の `APP_VERSION`）:

| ファイル | 内容 |
| --- | --- |
| `dist\ProjectScheduler-<バージョン>\ProjectScheduler.exe` | アプリ本体（起動するファイル） |
| `dist\ProjectScheduler-<バージョン>\_internal\` | Python・依存ライブラリ・画面・訳・アイコン・ライセンス文。exe と同じフォルダに置いたまま使う |
| `dist\ProjectScheduler-<バージョン>\user_guide_ja.pdf` | 利用者ガイド（`docs/user_guide/`） |
| `dist\ProjectScheduler-<バージョン>\THIRD_PARTY_LICENSES.txt` | 第三者のソフトウェアのライセンス文（下の「ライセンス文」） |
| `dist\ProjectScheduler-<バージョン>-windows.zip` | 上のフォルダを zip にしたもの（配布用） |

**フォルダ配布**なので、`ProjectScheduler-<バージョン>` のフォルダごと配る（exe だけをコピーしても動かない）。
1ファイルの exe（`--onefile`）より起動が速く、起動のたびに一時フォルダへ展開しない。

主なオプション:

| オプション | 内容 |
| --- | --- |
| `--install` | 先に `requirements-build.txt`（アプリ・PDF・PyInstaller）のパッケージを入れる |
| `--test` | 先にテスト（`pytest`）を回し、通ったときだけ作る |
| `--no-guide` | 利用者ガイドの PDF を作らない（exe だけ） |
| `--guide-only` | 利用者ガイドの PDF だけ作る |
| `--no-zip` | zip にしない（フォルダだけ） |
| `--no-clean` | PyInstaller の前回の作業結果（`build\pyinstaller\`）を使い回す。速いが、まれに古いものが残る |
| `--chromium パス` | PDF の印刷に使う Chromium を指定する（既定は自動で探す） |

足りないパッケージがあると、入れ方を示して止まる。

### 利用者ガイドの PDF

`scripts/user_guide/build_pdf.py` で作る（`build.py` から呼ぶ）。Markdown の原稿を1冊にまとめ、
ブラウザの印刷機能で A4 の PDF にする。

- 印刷に使うブラウザは、環境にある Chromium → `python -m playwright install chromium` で入れたもの →
  **Microsoft Edge**（Windows には必ずある）の順に探す。Windows なら追加の準備は要らない
- 目次のページ番号は、1回目に印刷した PDF から `pypdf` で読み取る（以前は Linux の `pdfinfo` を使っていた）
- 本文の書体は「Noto Sans CJK JP」→「Yu Gothic UI」→「Meiryo」の順に使う。Windows では Yu Gothic UI になり、
  Linux で作ったものとはページ割りが少し変わることがある
- 画面の画像はリポジトリにあるもの（`docs/user_guide/images/`）を使い、ここでは撮り直さない。
  画面を変えたときは、画像を撮り直してコミットしてからビルドする（`docs/user_guide/README.md`）

## spec ファイルの構成（`packaging/ProjectScheduler.spec`）

`build.py` から使う。直接使うときは `pyinstaller packaging/ProjectScheduler.spec`。

- エントリポイントは `run_web.py`。
- `datas` に画面（`web/`）・訳（`locales/`）・アイコン・ライセンス文を入れる。実行時は `_internal\`
  （`sys._MEIPASS`）から、`webapp/main.py` の `web_dir()`・`i18n.py`・`webapp/licenses.py` が読む。
- ライセンス文（`THIRD_PARTY_LICENSES.txt`）は spec の中で `webapp/licenses.py` の `build_text()` で作る
  （ビルドの環境に入っているパッケージの情報から）。
- `pandas`・`webview` を `hiddenimports` に明示している（関数の中で import しているため）。
  pywebview の Windows 用の部品（WebView2・pythonnet）は `pyinstaller-hooks-contrib` のフックが集める。
- `excludes` で、アプリが使わないのに開発環境から拾われがちなもの（PySide6・tkinter・playwright・pytest・
  cryptography など）を外す。cryptography は、破損した／非互換なシステム版が検出されてビルドを
  失敗させることがあったため。
- `console=False` により窓のアプリとしてコンソールウィンドウを表示しない。
- `icon=` に起動用アイコン `assets/icon/app_icon.ico` を指定している（エクスプローラー・
  ショートカット・タスクバーに出る）。
- フォルダ配布（`--onedir`）: `EXE(..., exclude_binaries=True)` と `COLLECT(exe, a.binaries, a.zipfiles, a.datas, ...)`。
  1ファイルに戻したい場合は、`COLLECT(...)` を消し、`EXE(...)` に `a.binaries`・`a.zipfiles`・`a.datas` を渡して
  `exclude_binaries=True` を外し、`onefile=True` を付ける（`build.py` の `build_exe()` の出力の場所も直す）。

## ライセンス文（`THIRD_PARTY_LICENSES.txt`）

配布物に含まれる第三者のソフトウェア（pandas・numpy・pywebview などの Python パッケージ、Python 本体、
PyInstaller の起動部分、画面の JS ライブラリ〈Preact・htm〉、pywebview が同梱する WebView2 SDK の部品）の
著作権表示とライセンスの文面。MIT・BSD・Apache は、配るときにこれらを添えることを条件にしているので、
配布フォルダの一番上と exe の中に入れ、画面の「ヘルプ」→「バージョン情報」→「サードパーティのライセンス」
でも読めるようにしている。

- 作るのは `webapp/licenses.py`。`requirements.txt` から、ビルドする OS で入る依存をたどり、各パッケージの
  dist-info にある LICENSE などの文面を集める（Windows でビルドすると pythonnet・tzdata なども入る）
- パッケージの情報から取れないもの（Preact・htm・WebView2 SDK）の全文は `licenses/` に置いている。
  `web/vendor/` のライブラリや pywebview を上げたら入手し直す（`licenses/README.md`）
- 依存パッケージを足したら、ビルドし直すだけで文面に加わる

## 実行する PC の条件

- Windows 10・11（64bit）。画面の表示に **WebView2 ランタイム**（Microsoft Edge の部品）を使う。
  Windows 10・11 には普通入っているが、無い PC では Microsoft の配布ページから入れる
- オプション設定（`ProjectScheduler.ini`）は exe と同じフォルダに置く（書けないときは利用者のフォルダ。
  `webapp/settings.py`）。旧デスクトップ版（`ProjectSchedulerGUI.exe`）の設定ファイルもそのまま読める

## 起動用アイコン（`assets/icon/`）

| ファイル | 内容 |
| --- | --- |
| `app_icon.svg` | 原画（48px以上で使う）。1本目＝完了、2本目＝今日まで進行、3本目＝未着手、赤の破線＝今日 |
| `app_icon_small.svg` | 32px以下で使う簡略版。破線が潰れるので今日の線を太い実線にしている |
| `app_icon.ico` | 生成物。16〜256pxの9サイズをPNG埋め込み形式でまとめたもの |
| `app_icon_256.png` | 生成物。ドキュメント等に貼るためのプレビュー |

原画を直したら `python scripts/build_icon.py` を実行し、生成物もコミットする
（SVG の描画には Playwright の Chromium を使う。無ければ Windows の Microsoft Edge で描く。
必要なパッケージは playwright だけ）。

## 開発時の検証内容

本リポジトリの Linux 開発環境では、`python build.py` で Linux 用の実行ファイルと PDF が作れ、
その実行ファイルを `--browser` で起動すると、中に入れた画面のファイルが配られ、呼び出し口が応答することを
確かめた（v2.0.0）。**Windows の実機で exe の窓（WebView2）を開いての確認は、手元のビルドで行う**
（`docs/web_migration_plan.md` の P0）。

## バージョン（`app_version.py`）

アプリのバージョンは `app_version.py` の `APP_VERSION`（例: `1.0.0`）が唯一の定義。
spec はビルド時にここから `build/version_info.txt` を生成して `EXE(version=...)` に渡し、
`.exe` のファイルのプロパティ（詳細）にファイルバージョン・製品バージョンとして埋め込む。
画面の「ヘルプ」→「バージョン情報」と、利用者ガイドの表紙（`scripts/user_guide/build_pdf.py`）も
同じ定義を読むので、バージョンを上げるときは `app_version.py` だけを変える。

番号の上げ方（「メジャー.マイナー.パッチ」）:

- **パッチ（末尾）**: アプリに手を入れる変更（不具合の修正・機能の追加や変更・画面や文言の変更）の
  たびに1つ上げる。1つのPRにつき1回で、そのPRの中で上げる。ドキュメント・テスト・ビルドの設定
  だけの変更では上げない。
- **マイナー（真ん中）**: 少し大きめの変更（新しい機能・タブの追加、使い方が変わる変更など）の
  ときは、上げるかどうかを利用者に確認してから決める。上げたときはパッチを0に戻す。

