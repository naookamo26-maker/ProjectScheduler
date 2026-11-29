# ProjectScheduler

リソース制約付きプロジェクトスケジューラー。プロジェクト/マイルストーン/
チーム/ワークフロー/ジョブ定義から、チームのライン数（同時並行キャパシティ）
と休業日を考慮した現実的なスケジュールを算出し、デスクトップGUIの
ガントチャートタブ（チーム別色分け）に表示する。

入力データの作成には、PySide6製のデスクトップGUI（`gui/`）を使う。IDを
一切意識せず、名前のドロップダウン選択とノードグラフでの依存関係編集だけで
データを組み立てられる。保存形式はSQLite（`.pschedule`）で、
ガントチャートはGUIのタブで見ながら調整できる。

## セットアップ

```bash
pip install -r requirements.txt
```

## GUI（プロジェクトスケジューラーGUI）

```bash
python run_gui.py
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

3タブ（基本情報設定／ワークフロー設計／ジョブ）でデータを入力し、
`.pschedule`ファイルをウィンドウにドラッグ&ドロップして開くこともできる。
保存は明示的に行う（Ctrl+S＝上書き保存、Ctrl+Shift+S＝名前を付けて保存。
「ファイル」メニューからも実行できる）。未保存の変更があるとタイトルバーの
ファイル名の前に`*`が表示される。

詳細な要件・画面仕様・アーキテクチャ・DB設計は [`docs/`](docs/) を参照:

- [`docs/requirements.md`](docs/requirements.md) — 要件定義
- [`docs/screens.md`](docs/screens.md) — 画面仕様（各タブの操作・バリデーション）
- [`docs/architecture.md`](docs/architecture.md) — アーキテクチャ
- [`docs/db_design.md`](docs/db_design.md) — DB設計（`.pschedule`のテーブル定義）
- [`docs/packaging.md`](docs/packaging.md) — Windows `.exe` パッケージング手順
- [`docs/roadmap.md`](docs/roadmap.md) — 今後の検討事項（未着手の課題と設計方針の記録）
- [`docs/project_analysis_tab_design.md`](docs/project_analysis_tab_design.md) — プロジェクト分析タブの設計案（未実装）

### プログラムからの利用

プログラムから直接呼び出す場合は `run_resource_constrained_scheduler_from_frames()`
を使う（詳細は `project_scheduler.py` のdocstringを参照）。

### Windows向け `.exe`

GitHub Actions（`.github/workflows/build-exe.yml`）が `windows-latest` 上で
自動ビルドする。Actionsの実行結果から `ProjectSchedulerGUI-windows`
Artifactをダウンロードすれば、Pythonのインストール無しで実行できる。
手元のWindows環境でビルドする手順も含め、詳細は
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
   GUIのガントチャートタブでも、超過件数と最大超過日数を画面上部に表示する。
6. 循環依存（`CircularDependencyError`）や、締切を無視しても置き場所が
   見つからない場合（`ResourceOverflowError`）はエラーとして検出する。
