# ProjectScheduler

リソース制約付きプロジェクトスケジューラー。プロジェクト/マイルストーン/
チーム/ワークフロー/ジョブ定義から、チームのライン数（同時並行キャパシティ）
と休業日を考慮した現実的なスケジュールを算出し、ガントチャート（チーム別色分け）と
プロジェクト分析に表示する。

画面は HTML/CSS/JavaScript（`web/`）で作り、pywebview の窓（Windows では WebView2）で表示する。
画面とやり取りする Python 側の層は `webapp/`、データ・計算の層は `gui/`（名前は旧デスクトップ版の
名残。PySide6 製のデスクトップ版は v2.0.0 で削除した）と `project_scheduler.py`。
IDを一切意識せず、名前の選択とノード図での依存関係編集だけでデータを組み立てられる。
保存形式はSQLite（`.pschedule`）。

## セットアップ

```bash
pip install -r requirements.txt
```

## 起動

```bash
python run_web.py                       # pywebview の窓で開く
python run_web.py data/xxx.pschedule    # ファイルを開いて起動する
python run_web.py --browser             # 既定のブラウザで開く（開発・自動テスト用）
```

起動したら「ファイル → 新規プロジェクト...」で `.pschedule` ファイルを新規作成
するか、「ファイル → プロジェクトを開く...」で既存のファイルを開く。
サンプルデータをすぐ試したい場合は、リポジトリに同梱の以下のいずれかを開く。

| ファイル | 規模 | 用途 |
| --- | --- | --- |
| [`data/Project_Schedule_Sample_GameDev_v22.pschedule`](data/Project_Schedule_Sample_GameDev_v22.pschedule) | 45ジョブ / 340タスク | 機能をひととおり触るための最小構成 |
| [`data/Project_Schedule_Sample_AAA_Large.pschedule`](data/Project_Schedule_Sample_AAA_Large.pschedule) | 1,916ジョブ / 16,230タスク | AAA級タイトルの制作進行を想定した大規模サンプル。実運用規模での動作確認用 |

大規模サンプルは `scripts/generate_large_sample.py` で生成している（内容は決定的なので、
同じファイルを何度でも再生成できる）。架空タイトル「エルドラシル・サーガ：黄昏の継承者」の
2年半の制作計画として、15チーム・10種類の制作パイプライン・6マイルストーン・
フェーズごとのチーム増減を含む。意図的にやや過密な計画にしてあり、締切に間に合わない
タスクが約2.5%（413件、最大113日超過）発生する——超過タスクの表示を確認できる。

5タブ（基本情報設定／ワークフロー設計／ジョブ作成／ガントチャート／プロジェクト分析）でデータを入力・確認する。
`.pschedule`ファイルを窓にドラッグ&ドロップして開くこともできる。
新規作成は Ctrl+N、開くは Ctrl+O。保存は明示的に行う（Ctrl+S＝上書き保存、Ctrl+Shift+S＝名前を付けて保存。
「ファイル」メニューからも実行できる）。未保存の変更があると、上部バーのファイル名の横に印が出る。

詳細な要件・画面仕様・アーキテクチャ・DB設計は [`docs/`](docs/) を参照:

- [`docs/requirements.md`](docs/requirements.md) — 要件定義
- [`docs/screens.md`](docs/screens.md) — 画面仕様（各タブの操作・バリデーション）
- [`docs/architecture.md`](docs/architecture.md) — アーキテクチャ
- [`docs/db_design.md`](docs/db_design.md) — DB設計（`.pschedule`のテーブル定義）
- [`docs/web_migration_plan.md`](docs/web_migration_plan.md) — 画面の Web 化（PySide6 → pywebview）の記録
- [`docs/api.md`](docs/api.md) — AI エージェント・スクリプト向けの HTTP API
- [`docs/packaging.md`](docs/packaging.md) — 配布物（`.exe`・利用者ガイドPDF）の作り方
- [`docs/roadmap.md`](docs/roadmap.md) — 今後の検討事項（未着手の課題と設計方針の記録）

### AI エージェントからの利用

起動中は、同じ PC の AI エージェント（Claude Code など）やスクリプトから HTTP API で計画を読み、
変更の試算（「このチームを1ライン増やしたら、どのマイルストーンに間に合うか」など）と、その変更の
書き込みができる。書き込みは1回の依頼が1回の Undo になり、保存・確定は人が行う。
居場所と合言葉はホームフォルダの `.projectscheduler_server.json` に書き出す。使い方は [`docs/api.md`](docs/api.md)（エージェントが読んでそのまま使える形）。

### プログラムからの利用

プログラムから直接呼び出す場合は `run_resource_constrained_scheduler_from_frames()`
を使う（詳細は `project_scheduler.py` のdocstringを参照）。

### Windows向け `.exe`

手元の Windows で `python build.py` を実行すると、`.exe` と利用者ガイドのPDFを作り、
`dist/ProjectScheduler-<バージョン>/`（フォルダ配布。第三者のライセンス文 `THIRD_PARTY_LICENSES.txt` も入る）と
zip にまとめる。詳細は
[`docs/packaging.md`](docs/packaging.md) を参照。

## スケジューリングの考え方

1. 依存関係のみを考慮した最速日程（ASAP）と、マイルストーンの締切から
   逆算した最遅日程（ALAP）を求め、各タスクの「動かせる幅（スラック）」を把握する。
2. `distribution_ratio` に応じてASAP〜ALAPの間に配置の基準点を置き、
   チームの空きライン数を考慮しながら日程を確定する。基準点に空きがなければ
   締切側・着手可能日側の順に探索範囲を広げる。
3. リソースが競合した場合は、**優先度（`Priority`）の高い（値の小さい）ジョブが
   先に日程を確保**し、低いジョブが後ろへ押し出される。
4. 土日・日本の祝日（自動計算）・基本情報設定タブで指定した休業日は
   稼働日としてカウントしない。
5. 締切までに収まらないタスクがあっても**エラーにはせず**、可能な限り早い日程へ
   配置したうえで、超過日数を結果の `Deadline_Overrun_Days` 列で返す
   （1タスクの超過で全体の日程がまったく得られなくなるのを避けるため）。
   ガントチャートタブでも、超過件数と最大超過日数を表示する。
6. 循環依存（`CircularDependencyError`）や、締切を無視しても置き場所が
   見つからない場合（`ResourceOverflowError`）はエラーとして検出する。
