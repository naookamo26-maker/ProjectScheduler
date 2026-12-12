# HTTP API（AI エージェント・スクリプトから使う）

ProjectScheduler は、起動中は裏で小さな HTTP サーバーを動かしています。同じ PC で動く AI エージェント（Claude Code など、curl や Python を実行できるもの）やスクリプトから、この API を呼んで計画を読み、変更を**試算**し、人の了解を得た変更を**書き込む**ことができます。チーム・マイルストーン・ワークフロー・ジョブを**新しく作る**こともできるので、企画書やタスク表などの資料から計画を組み立てることもできます（§7）。MCP の登録は要りません。

このページは、エージェントが読んでそのまま使えるように書いています。

- **試算**（`simulate`）はプロジェクトの複製の上で計算して捨てるので、開いているプロジェクト・Undo の履歴・画面には何も残りません。何通りでも気軽に試せます。
- **書き込み**（`edit`）は開いているプロジェクトを変えます。1 回の呼び出しが Undo の 1 回分になり、人は画面の Ctrl+Z で戻せます。**保存・確定はしません**（人が画面で行います）。書き込む前に、何を変えるかを人に伝えて了解を得てください。

## 1. サーバーを起動する

ふだんどおりアプリを開けば、サーバーも動いています（窓の版でも、`--browser` でも同じ）。画面なしで動かすときは次のとおりです。

```
python run_web.py D:/plans/game.pschedule --browser --no-open
```

- 待ち受けるのは `127.0.0.1` だけです。ほかの PC やクラウドからは届きません。
- ポートは空いている番号を自動で選びます。決めたいときは `--port 8770` のように指定します。
- 出したくないときは `--no-agent-api` を付けて起動します。

## 2. サーバーの居場所と合言葉を調べる

起動中のサーバーは、ホームフォルダの `.projectscheduler_server.json` に居場所と合言葉（トークン）を書き出します（終わるときに消します）。

```json
{"app": "projectscheduler", "version": "2.5.0", "mode": "window",
 "url": "http://127.0.0.1:53817/", "api": "http://127.0.0.1:53817/api/agent/",
 "token": "dt6CACx4gAiR...", "pid": 12345, "started_at": 1797041636.9}
```

- いくつも起動したときは、最後に起動したものが入っています。
- 強制終了したときはファイルが残ることがあります。`api` に `info` を足して呼び、返らなければ止まっています。
- 合言葉は起動のたびに変わります。毎回このファイルから読んでください。

```
# Windows（PowerShell）
$p = Get-Content "$HOME\.projectscheduler_server.json" | ConvertFrom-Json
curl.exe -s -H "X-Api-Token: $($p.token)" ($p.api + "info")
# macOS・Linux
T=$(python -c "import json,os;print(json.load(open(os.path.expanduser('~/.projectscheduler_server.json')))['token'])")
A=$(python -c "import json,os;print(json.load(open(os.path.expanduser('~/.projectscheduler_server.json')))['api'])")
curl -s -H "X-Api-Token: $T" "${A}info"
```

## 3. 呼び方の決まり

- **すべての呼び出しに合言葉を付けます**: ヘッダー `X-Api-Token: <token>`（または `Authorization: Bearer <token>`）。無い・違うと 403 です。
- GET は引数をクエリ文字列で、POST は JSON の本文で渡します（`Content-Type: application/json`）。クエリの日本語は URL エンコードしてください（Python の `urllib.parse.quote`、curl の `--data-urlencode` と `-G`）。
- 成功すると 200 で JSON が返ります。失敗すると次の形で返ります: `{"error": "理由", "code": "短い名前", "data": …}`。
  - 400: 引数の誤り（`bad_request`）、プロジェクトが開いていない（`no_project`）、日程を計算できない（`schedule_unavailable`。理由は `error`）
  - 404: 名前が見つからない（`not_found`）。名前の一部が合うものがあれば `data.candidates` に入ります
  - 409: 取り消そうとした変更の後に、別の変更があった（`conflict`。`POST undo`）
  - 500: 予期しないエラー
- `error` の文言は、アプリの言語の設定に従います（日本語・英語など）。分岐には `code` を使ってください。
- ジョブ・チーム・マイルストーン・ワークフロー・タスクは**名前**で指します（画面に出ている名前そのもの）。ジョブは `key`（`JOB_012` の形の安定キー）でも指せます。
- 日付は `2026-09-24` の形です。タスク・ジョブの日程は、開始日 `start` と最後の日 `last_day`（その日を含む）で返します。
- `slack_days` は、画面のマイルストーン表の「スラック」と同じ数え方です（締切までの余裕の日数。負なら締切を超えます）。
- 日程は、画面と同じ計算の結果です。直前に画面で編集した直後は、計算が終わるまで応答を待たせます（大きなプロジェクトで数秒）。
- `priority` は画面の優先度と同じです（数が小さいほど先に置きます。null は「指定なし」＝最後）。
- チームの `lines`（同時に進められるタスクの数）は、null が「上限なし」、0 が「その期間は稼働なし」です。

## 4. 読み取り

### `GET info` ― 今の状態

開いているプロジェクト、日程の計算の状態、計画の確定の状態、使える名前の一覧、試算で使える変更の種類を返します。最初に 1 回呼んでください。

```json
{"app": "projectscheduler", "version": "2.5.0", "pid": 12345,
 "project": {"open": true, "path": "D:/plans/game.pschedule", "name": "game.pschedule", "dirty": false, "...": "..."},
 "schedule": {"state": "fresh", "message": null},
 "plan": {"status": "unconfirmed", "detail": "", "ready": true},
 "project_name": "新規RPGタイトル開発プロジェクト", "start_date": "2026-09-01", "distribution_ratio": 0.7,
 "counts": {"jobs": 45, "teams": 9, "milestones": 4, "workflows": 3},
 "teams": ["2Dデザイン", "TA", "..."], "milestones": [{"name": "展示会向けプロトタイプ", "due": "2026-12-18"}],
 "workflows": ["カットシーン制作", "..."], "tags_in_use": ["緊急"],
 "routes": ["GET info", "GET job", "..."], "change_types": {"team_lines": ["team", "lines", "from?"], "...": "..."}}
```

- `schedule.state`: `fresh`（最新の日程あり）・`pending`（計算中）・`error`（計算できない。理由は `message`）・`stale`（まだ計算していない）
- `plan.status`: `unconfirmed`（まだ確定していない）・`confirmed`（確定した計画のまま）・`draft`（確定の後に変更があり、変更案になっている）
- プロジェクトが開いていないときは `project.open` が false で、名前の一覧は出ません。

### `GET summary` ― 全体の要約

KPI とマイルストーンごとの見通しです。「間に合うか」をまず見るときに使います。

```json
{"kpi": {"jobs": 45, "tasks": 340, "plan_last_day": "2028-07-13", "last_milestone_slack_days": 46,
         "done": 0, "in_progress": 0, "not_started": 340, "peak_concurrency": 18, "peak_month": "2027-09",
         "overrun_tasks": 0, "overrun_jobs": 0, "max_overrun_days": 0, "start_pin_violations": 0},
 "milestones": [{"name": "展示会向けプロトタイプ", "due": "2026-12-18", "last_day": "2026-12-16",
                 "slack_days": 1, "on_time": true, "overrun_tasks": 0}]}
```

- `overrun_*`: マイルストーンの締切を超えるタスク・ジョブの数と、最大の超過日数
- `start_pin_violations`: 開始固定日を守れなかったタスクの数

### `GET milestones` ― マイルストーンの見通し

`summary` の `milestones` と同じものです。

### `GET jobs` ― ジョブの一覧

| 引数 | 意味 |
|---|---|
| `q` | 名前・`key` の一部 |
| `tag`・`milestone`・`workflow` | そのタグ・既定のマイルストーン・ワークフローのものだけ（名前は完全一致） |
| `late=1` | 締切を超えるタスクがあるジョブだけ |
| `sort` | `name`（既定）・`last_day`・`slack`（余裕の少ない順）・`priority` |
| `limit` | 返す件数（既定 50、最大 1000）。全体の件数は `total` |

```json
{"total": 45, "jobs": [{"name": "主人公", "key": "JOB_001", "workflow": "キャラクター制作",
  "milestone": "アルファ版（コアアセット確定）", "due": "2027-06-04", "priority": 1, "tags": [],
  "tasks": 9, "done": 0, "in_progress": 0, "start": "2026-09-24", "last_day": "2026-12-16",
  "slack_days": 169, "overrun_tasks": 0, "max_overrun_days": 0}]}
```

### `GET job?job=名前` ― 1 つのジョブの詳細

`jobs` の 1 行に、タスクごとの日程（`task_list`）と、無効にしたタスクの名前（`inactive_tasks`）を足したものです。`task_list` の各行は `tasks` と同じ形に、開始固定日 `start_pin` を足したものです。

`depends_on` は、このジョブのタスクが待つ、ほかのジョブのタスクです（`[{"task": "実装", "depends_on_job": "ログイン", "depends_on_task": "実装"}]`）。

### `GET workflows` ― ワークフローの定義

ワークフローごとに、タスク（担当チーム・既定の日数）と、タスクの依存を返します。`workflow=名前` で 1 つに絞れます。ジョブを作る前に、使えるワークフローとタスクの名前を調べるのに使います。プロジェクトが空でも呼べます（日程の計算を待ちません）。

```json
{"workflows": [{"name": "機能開発", "jobs": 2,
  "tasks": [{"name": "仕様", "team": "企画", "days": 5}, {"name": "実装", "team": "開発", "days": 10}],
  "dependencies": [{"from": "仕様", "to": "実装", "dep_type": "FS", "lag": 0}]}]}
```

- `jobs`: このワークフローを使うジョブの数
- `dependencies`: `to` は、`from` が終わってから（`FS`）・始まってから（`SS`）、さらに `lag` 営業日おいて始まります

### `GET tasks` ― タスクの日程

| 引数 | 意味 |
|---|---|
| `job`・`team`・`milestone` | そのジョブ・担当チーム・マイルストーンのタスクだけ |
| `from`・`to` | その期間にかかるタスクだけ（日付） |
| `late=1` | 締切を超えるタスクだけ |
| `limit` | 返す件数（既定 50、最大 1000）。開始日の順 |

```json
{"total": 182, "tasks": [{"job": "地下水路", "task": "ラフモデル", "team": "背景モデル",
  "milestone": "ベータ版（全カットシーン組み込み）", "start": "2027-05-25", "last_day": "2027-06-03",
  "status": "not_started", "overrun_days": 0, "pushed_by_capacity": false, "pin_violation": null}]}
```

- `status`: `not_started`・`in_progress`・`done`
- `pushed_by_capacity`: チームのライン数が足りずに、置きたい日からずれた
- `pin_violation`: 開始固定日を守れなかったときの説明（無ければ null）

### `GET teams` ― チームの一覧

```json
{"teams": [{"name": "モーション", "lines": 6, "line_changes": [{"from": "2027-06-01", "lines": 4}],
  "tasks": 50, "peak": 6, "peak_month": "2027-08", "pushed_by_capacity": 3, "overrun_tasks": 0}]}
```

- `lines` は開発開始日からのライン数、`line_changes` は期間の途中の変更（その日以降のライン数）です。
- `peak` は、同時に走るタスクの最大数です。`lines` に達しているチームが詰まりの元です。

### `GET load` ― チームの週ごとの負荷

週（月曜始まり）ごとに、その週の中で同時に走るタスクの最大数（`load`）と、その週のライン数（`capacity`、null は上限なし）を返します。

| 引数 | 意味 |
|---|---|
| `team` | 1 チームだけ（省くと全チーム） |
| `from`・`to` | その期間の週だけ |
| `over=1` | `load` が `capacity` に達している週だけ（詰まっている週を探すとき） |

```json
{"granularity": "week (Monday start)", "teams": [{"team": "モーション",
  "weeks": [{"week": "2027-08-23", "load": 6, "capacity": 6}]}]}
```

### `GET ui` ― 画面で今選んでいるもの

画面が最後に操作されたときの状態です。「今見ているジョブについて」のような依頼に使います。

```json
{"connected": true, "project_open": true, "tab": "gantt", "selected_job": "主人公",
 "selected_tasks": [{"job": "主人公", "task": "デザイン"}]}
```

- `tab`: `basic`（基本情報設定）・`workflows`（ワークフロー設計）・`jobs`（ジョブ作成）・`gantt`（ガントチャート）・`analysis`（プロジェクト分析）
- `selected_job`: ジョブ作成のタブで選んでいるジョブ。`selected_tasks`: ガントチャートで選んでいるタスク
- 画面がまだ一度も操作されていないときは `connected` が false です。

## 5. 試算（`POST simulate`）

変更をプロジェクトの複製に当てて計算し直し、今の計画と比べます。**開いているプロジェクトには何も残りません**（Undo の履歴にも入らず、未保存の印も付きません）。何通りも試して、良い案を人に提案するのに使います。

```json
{"changes": [{"type": "team_lines", "team": "モーション", "lines": 8},
             {"type": "job_priority", "job": "主人公", "priority": 1}],
 "top": 20}
```

変更は書いた順に当てます。1 つでも当てられなければ、何も計算せずにエラーを返します（`error` が `changes[1]: …` のように、何番目かを示します）。

| `type` | 引数 | 意味 |
|---|---|---|
| `team_lines` | `team`・`lines`（null は上限なし）・`from`（省略可） | チームのライン数。`from` を省くと開発開始日からの値を変え、`from` を付けるとその日以降のライン数（期間の途中の変更）を足す・書き換える |
| `job_priority` | `job`・`priority`（null は指定なし） | ジョブの優先度 |
| `task_days` | `job`・`task`・`days`（1 以上） | そのジョブのタスクの所要日数（営業日） |
| `task_team` | `job`・`task`・`team` | そのジョブのタスクの担当チーム |
| `task_active` | `job`・`task`・`active`（true・false） | そのジョブのタスクを有効・無効にする |
| `start_pin` | `job`・`task`・`date`（null で外す） | そのジョブのタスクの開始固定日 |
| `holiday` | `date`・`team`（省くと全チーム共通） | 休業日を足す |
| `milestone_due` | `milestone`・`date` | マイルストーンの締切 |
| `distribution_ratio` | `value`（0.0〜1.0） | 配置（ガントチャートの「配置」。0 に近いほど最速の日程に、1 に近いほど締切側に寄せる） |
| `task_milestone` | `job`・`task`・`milestone`（null でジョブの既定に戻す） | そのジョブのタスクだけ、別のマイルストーンに結びつける |

計画を作る変更（§7）も、同じように試算・書き込みができます。

返り値:

```json
{"applied": 2,
 "kpi": {"plan_last_day": {"before": "2028-07-13", "after": "2028-06-30"},
         "overrun_jobs": {"before": 2, "after": 0}, "...": {"before": 0, "after": 0}},
 "milestones": [{"name": "アルファ版（コアアセット確定）",
                 "due_before": "2027-06-04", "due_after": "2027-06-04",
                 "last_day_before": "2027-06-08", "last_day_after": "2027-05-18",
                 "slack_days_before": -5, "slack_days_after": 16,
                 "overrun_tasks_before": 1, "overrun_tasks_after": 0}],
 "jobs_moved": {"total": 7, "earlier": 5, "later": 2,
                "top": [{"job": "主人公", "last_day_before": "2027-06-08", "last_day_after": "2027-05-18",
                         "shift_days": -21, "slack_days_before": -5, "slack_days_after": 16}]},
 "note": "simulation only: the open project was not changed"}
```

- `kpi`: `summary` の KPI の、変更の前（今の計画）と後
- `milestones`: マイルストーンごとの前と後
- `jobs_moved`: 最後の日が動いたジョブの数（早まった・遅れた）と、動いた日数の大きい順に `top` 件

計画を確定している（`info` の `plan.status` が `confirmed`・`draft`）ときは、画面と同じく、確定した日程を守ったまま変更の影響だけを計算し直します。大きなプロジェクト（1 万タスク以上）では、1 回の試算に数秒かかります。

## 6. 書き込み（`POST edit`）

試算と同じ形の変更を、開いているプロジェクトに書きます。

```json
{"changes": [{"type": "team_lines", "team": "モーション", "lines": 7, "from": "2027-03-01"}],
 "label": "モーションを3月から1ライン増やす", "top": 20}
```

- `changes`・`top` は試算と同じです。`label` は Undo の履歴（画面の「元に戻す」の説明）に `AI: …` の形で出ます（省くと「AI エージェントの変更（N件）」）。人が見て分かる短い説明を付けてください。
- すべての変更をまず複製に当てて確かめ、1 つでも当てられなければ**何も書きません**（試算と同じエラーを返します）。
- 1 回の呼び出しが Undo の 1 回分です。画面は自動で描き直します。
- 書いた後のファイルは「未保存」になります。保存は人が行います。
- 計画を確定している（`plan.status` が `confirmed`）ときに変えると、画面と同じく**変更案**（`draft`）になります。確定するか破棄するかは、人が画面の帯のボタンで決めます。

返り値は、試算と同じ比較（`kpi`・`milestones`・`jobs_moved`。書く前の計画と比べたもの）に次を足したものです。書く前の日程を計算できなかった（空のプロジェクトなど）ときは、`before` がすべて null になり、`base` に理由が入ります。

```json
{"applied": 1, "undo_label": "AI: モーションを3月から1ライン増やす", "revision": 128,
 "project": {"dirty": true, "can_undo": true, "undo_label": "AI: モーションを3月から1ライン増やす", "...": "..."},
 "plan": {"status": "draft", "detail": "変更 12件", "ready": false},
 "note": "written to the open project (not saved). The user can undo it with Ctrl+Z."}
```

作りかけの計画（ワークフローはあるがジョブがまだ無い、など）は、日程を計算できなくても書きます。そのときは比較の代わりに `schedule_error`（計算できない理由。例: 「ジョブが1件も登録されていません」）が入ります。試算（`simulate`）は、変更の後の日程を計算できないと 400（`schedule_unavailable`）を返します。

### `POST undo` ― 直前に書いた変更を取り消す

`{"revision": edit が返した revision}`。エージェントが `edit` で書いた**直後**の変更だけを取り消します（画面の Ctrl+Z 1 回と同じ）。その後に人が画面で別の変更をしていたら、取り消さずに 409（`conflict`）を返します。そのときは、人に画面で戻してもらってください。

```json
{"undone": "AI: モーションを3月から1ライン増やす", "project": {"...": "..."}, "plan": {"...": "..."}}
```

## 7. 計画を作る（資料から計画を組み立てる）

チーム・マイルストーン・ワークフロー・ジョブを新しく作る変更です。`simulate`・`edit` の `changes` に、§5 の変更と混ぜて書けます。変更は書いた順に当てるので、**先に作ったものを、後の変更で名前で指せます**（チーム → ワークフロー → ジョブ → ジョブをまたぐ依存、の順に書きます）。

| `type` | 引数 | 意味 |
|---|---|---|
| `project` | `name`・`start_date`（どちらも省略可） | プロジェクト名・開発開始日 |
| `team_add` | `name`・`lines`（省くと null＝上限なし） | チームを作る |
| `milestone_add` | `name`・`date`・`note`（省略可） | マイルストーンを作る（`date` は締切） |
| `workflow_add` | `name`・`tasks`・`dependencies`（どちらも省略可） | ワークフローを、タスクと依存ごと作る。`tasks` は `[{"name", "team", "days"}]`、`dependencies` は `[{"from", "to", "dep_type", "lag"}]`（`dep_type` は `FS`（既定）か `SS`、`lag` は営業日で既定 0） |
| `workflow_task_add` | `workflow`・`name`・`team`・`days` | 既にあるワークフローにタスクを足す（そのワークフローのジョブすべてに増える） |
| `workflow_dependency_add` | `workflow`・`from`・`to`・`dep_type`・`lag`（後ろ 2 つは省略可） | ワークフローのタスクの依存を足す |
| `job_add` | `name`・`workflow`・`milestone`・`priority`・`tags`（後ろ 3 つは省略可） | ジョブを作る。ジョブはワークフローのタスクをすべて持つ。`priority` は 1 以上の整数、`tags` は文字列の並び |
| `job_dependency_add` | `job`・`task`・`depends_on_job`・`depends_on_task` | ジョブをまたぐ依存（`job` の `task` は、`depends_on_job` の `depends_on_task` が終わってから始まる） |

- 名前はプロジェクトの中で重ならないようにします（チーム・マイルストーン・ワークフロー・ジョブ、それぞれの中で）。重なると 400 です。
- ワークフローの依存は、循環になるものを止めます（画面と同じ。400）。
- ジョブごとにタスクの日数・担当・有効かどうかを変えるときは、作った後に §5 の `task_days`・`task_team`・`task_active` を使います。
- 消す・名前を変える変更はありません。作り直すときは、`POST undo` で戻すか、人に画面で直してもらいます。
- 何もないところから作るときは、人に画面で「新規プロジェクト」を開いてもらってから書きます（API からはプロジェクトを作る・開くことはしません）。空のプロジェクトでも `info`・`workflows`・`simulate`・`edit` は使えます。

例: 企画書から、2 つの機能の開発計画を作る。

```json
{"label": "企画書から計画を作る",
 "changes": [
  {"type": "project", "name": "新サービス開発", "start_date": "2026-04-01"},
  {"type": "team_add", "name": "企画", "lines": 2},
  {"type": "team_add", "name": "開発", "lines": 3},
  {"type": "milestone_add", "name": "リリース", "date": "2026-09-30", "note": "企画書 p.3"},
  {"type": "workflow_add", "name": "機能開発",
   "tasks": [{"name": "仕様", "team": "企画", "days": 5}, {"name": "実装", "team": "開発", "days": 10},
             {"name": "受け入れ", "team": "企画", "days": 3}],
   "dependencies": [{"from": "仕様", "to": "実装"}, {"from": "実装", "to": "受け入れ", "lag": 1}]},
  {"type": "job_add", "name": "ログイン", "workflow": "機能開発", "milestone": "リリース", "priority": 1},
  {"type": "job_add", "name": "課金", "workflow": "機能開発", "milestone": "リリース"},
  {"type": "job_dependency_add", "job": "課金", "task": "実装", "depends_on_job": "ログイン", "depends_on_task": "実装"}
 ]}
```

進め方の目安:

1. `GET info` で、今あるチーム・マイルストーン・ワークフローの名前を見る（既にあるものは作らずに使う）。空なら `GET workflows` も空です。
2. 資料から、チーム・締切・作業の流れ（ワークフロー）・作るもの（ジョブ）を読み取り、上の形の `changes` にする。資料に無い値（日数・ライン数など）は推測で埋めず、人に確かめるか、推測したことを人に伝える。
3. `POST simulate` で計算し、マイルストーンに間に合うか（`milestones` の `slack_days_after`）を見る。
4. 案を人に見せて了解を得てから `POST edit` で書く（1 回の Undo にまとまる）。保存・確定は人が画面で行う。

## 8. 例: 「アルファ版に間に合わせるには、どのチームを増やせばよいか」

1. `GET summary` で、締切を超えるマイルストーンを見つける（`slack_days` が負）。
2. `GET tasks?milestone=アルファ版（コアアセット確定）&late=1` で、超えているタスクと担当チームを見る。
3. `GET load?over=1` で、そのチームが詰まっている週を見る。
4. 候補ごとに `POST simulate` を呼ぶ（例: `{"type": "team_lines", "team": "モーション", "lines": 7, "from": "2027-03-01"}`）。マイルストーンの `slack_days_after` が 0 以上になる、いちばん小さい変更を探す。
5. 結果を人に提案する。了解が得られたら、その変更を `POST edit` で書く（保存・確定は人が行う）。

## 9. Python から使う

標準ライブラリだけで呼べます。

```python
import json, os, urllib.parse, urllib.request

info = json.load(open(os.path.expanduser("~/.projectscheduler_server.json"), encoding="utf-8"))
API, TOKEN = info["api"], info["token"]

def call(route, body=None, **params):
    url = API + route + ("?" + urllib.parse.urlencode(params) if params else "")
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", "X-Api-Token": TOKEN})
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        raise RuntimeError(json.load(e)["error"])

for m in call("summary")["milestones"]:
    print(m["name"], m["due"], m["last_day"], m["slack_days"])
r = call("simulate", {"changes": [{"type": "team_lines", "team": "モーション", "lines": 8}]})
print(r["kpi"]["overrun_jobs"], r["jobs_moved"]["top"][:3])
```

## 10. できないこと

- **保存・確定・変更案の破棄**: 人が画面で行います。
- **プロジェクトを作る・開くこと、ジョブ・ワークフロー・チームを消す・名前を変えること**: 作ることはできます（§7）が、消す・名前を変える・プロジェクトを開き直すのは人が画面で行います。
- **Redmine への送信**: 取り消せないので、API には出しません。
- **画面を動かすこと**: タブを切り替える・ジョブを選ぶなどの操作は、まだ API にしていません。
