"""
プロジェクトファイル（`.pschedule`）のスキーマ定義。

古い形式のファイルを今の形へ移す処理（マイグレーション）は持たない。実運用の前に、スキーマ v23 までの
移行の積み重ね（列の後付けで CHECK 制約を付けられない等の歪み）を捨てて、今の形を作り直した（v24）。
v25 では、依存テンプレートから展開したジョブ間の依存を保存するのをやめた（ビュー job_task_dependencies）。
v24 以前のファイルは開けない（check_openable が理由を伝えて断る）。

実運用を始めた後にスキーマを変えるときは、移行の仕組みを改めて設ける:

1. `_SCHEMA_SQL` を新しい形（＝新規作成時の正しい形）に直す。
2. `SCHEMA_VERSION` を1つ進める。
3. 1つ前のバージョンから今の形へ移す手順を書き、`check_openable` が古いファイルを断らないようにする。
   変更案の破棄用のスナップショット（draft_base）にも、確定した時点の形のDBが入っている点に注意する。
4. `docs/db_design.md` のテーブル一覧を追随させる。
"""

from i18n import tr

SCHEMA_VERSION = "25"


class SchemaError(Exception):
    """開いたファイルが、このバージョンのProjectSchedulerでは扱えないと
    判断した場合に送出する（ProjectSchedulerのファイルではない、古い形式、
    またはより新しいバージョンで作成されている）。gui/db.py の open_existing() が
    ProjectDatabaseError に読み替えて送出する（db_schema.py はgui/db.pyの
    例外階層に依存させたくないため、独立した例外として定義する）。"""


def check_openable(conn):
    """ファイルを開いてよいかどうかを検証する。

    1. `schema_meta` テーブルが無ければ拒否する（ProjectScheduler のファイルではない）。
    2. `schema_version` の行が無ければ拒否する（壊れている）。
    3. `schema_version` が `SCHEMA_VERSION` と違えば拒否する。古いものは移行の仕組みを持たないため、
       新しいものは、知らない列・テーブルを旧バージョンの認識のまま書き換える恐れがあるため。

    戻り値: 検証を通過した場合は何も返さない（None）。
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_meta'"
    ).fetchone()
    if not exists:
        raise SchemaError(tr(
            "ProjectSchedulerのプロジェクトファイル（.pschedule）ではないようです"
            "（schema_metaテーブルが見つかりません）。"
        ))
    row = conn.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        raise SchemaError(tr(
            "ProjectSchedulerのプロジェクトファイル（.pschedule）として"
            "壊れています（schema_versionの記録が見つかりません）。"
        ))
    version = row["value"]
    try:
        version_num = int(version)
        current_num = int(SCHEMA_VERSION)
    except (TypeError, ValueError):
        raise SchemaError(tr(
            "schema_versionの値 '{version}' を解釈できません。ファイルが壊れている可能性があります。",
            version=version,
        )) from None
    if version_num > current_num:
        raise SchemaError(tr(
            "このファイルはより新しいバージョンのProjectSchedulerで作成されています"
            "（ファイルのバージョン: {version}、このアプリが対応するバージョン: {supported}）。"
            "アプリを最新版に更新してから開いてください。",
            version=version, supported=SCHEMA_VERSION,
        ))
    if version_num < current_num:
        raise SchemaError(tr(
            "このファイルは古い形式です（ファイルのバージョン: {version}、このアプリが対応するバージョン: {supported}）。"
            "このバージョンのProjectSchedulerでは開けません。",
            version=version, supported=SCHEMA_VERSION,
        ))


_SCHEMA_SQL = """
CREATE TABLE schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE project (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_name TEXT NOT NULL DEFAULT '',
    start_date   TEXT NOT NULL DEFAULT '',
    -- ガントチャートタブの「配置コントロール」で調整する
    -- project_scheduler.py の distribution_ratio（0.0=最速 ASAP 〜
    -- 1.0=ギリギリ ALAP）。既定はスケジューラ本体の既定値と同じ0.7。
    distribution_ratio REAL NOT NULL DEFAULT 0.7,
    -- 計画の確定と再計画（docs/roadmap.md §8）。
    -- replan_base_date: 確定行を持たないタスクをこの日より前に置かない下限
    --   （全面再計画を確定したときに書く。未設定なら開発開始日と同じ扱い）
    -- replanned_at: 全面再計画を実行した日（過去の違反を報告しない境界）
    -- pending_replan_base_date / pending_replanned_at: 全面再計画を実行して、まだ
    --   「変更を確定」していない間の基準日と実行日。確定すると上の2列へ移す
    --   （変更案として保存・破棄できるよう、確定とは別に持つ）
    -- confirmed_at: 最後に確定した日時（状態帯の表示用）
    -- confirmed_global_signature: 確定時の全体設定（休業日・ライン数の推移・
    --   配置コントロール・ジョブの優先度）の指紋。変わったら「変更あり」
    replan_base_date TEXT,
    replanned_at TEXT,
    confirmed_at TEXT,
    confirmed_global_signature TEXT,
    pending_replan_base_date TEXT,
    pending_replanned_at TEXT
);

CREATE TABLE milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    end_date TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE teams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    -- NULL＝指定なし（上限を設けない。新規チームの既定）、0＝その期間は
    -- 稼働なし、N＝N本。
    max_lines INTEGER CHECK (max_lines IS NULL OR max_lines >= 0)
);

CREATE TABLE team_capacity_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    lines INTEGER CHECK (lines IS NULL OR lines >= 0),
    UNIQUE(team_id, start_date)
);

CREATE TABLE holidays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    team_id INTEGER REFERENCES teams(id) ON DELETE CASCADE,
    note TEXT NOT NULL DEFAULT ''
);
-- 同じ日付・同じチーム（全チーム共通＝team_id が NULL も含めて）の休業日は1つだけ。
-- UNIQUE(date, team_id) は NULL どうしを別の値とみなすので、式で NULL を 0 に寄せる。
CREATE UNIQUE INDEX ux_holidays ON holidays(date, IFNULL(team_id, 0));

CREATE TABLE workflows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0
);

-- owner_job_id: NULL＝ワークフローの全ジョブが展開する共有のタスク（従来どおり）。
-- 値があれば、そのジョブだけが展開する「ジョブ固有のタスク」（v20。
-- docs/redmine_integration_design.md §13）。確定・変更案・実績・上書きは
-- (job_id, workflow_task_id) をキーにしているので、固有タスクにもそのまま効く。
-- 名前は、共有タスク同士はワークフローの中で、固有タスク同士はジョブの中で一意。
CREATE TABLE workflow_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE RESTRICT,
    default_days INTEGER NOT NULL CHECK (default_days >= 1),
    owner_job_id INTEGER REFERENCES jobs(id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX ux_workflow_tasks_shared ON workflow_tasks(workflow_id, name)
    WHERE owner_job_id IS NULL;
CREATE UNIQUE INDEX ux_workflow_tasks_job ON workflow_tasks(owner_job_id, name)
    WHERE owner_job_id IS NOT NULL;

CREATE TABLE task_dependencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    predecessor_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    successor_task_id   INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    dep_type TEXT NOT NULL DEFAULT 'FS' CHECK (dep_type IN ('FS', 'SS')),
    lag_days INTEGER NOT NULL DEFAULT 0,
    UNIQUE(predecessor_task_id, successor_task_id),
    CHECK (predecessor_task_id != successor_task_id)
);

CREATE TABLE jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE RESTRICT,
    default_milestone_id INTEGER REFERENCES milestones(id) ON DELETE SET NULL,
    priority INTEGER CHECK (priority IS NULL OR priority >= 1),
    tags TEXT NOT NULL DEFAULT '',
    -- 作成時に決めて変えない安定キー。スケジューラの配置のばらつきの種、Redmine の PS キーにする
    -- （内部IDを種にすると、ジョブを作り直すだけで無関係なジョブまで動くため）。
    stable_key TEXT NOT NULL UNIQUE CHECK (stable_key <> '')
);

CREATE TABLE job_task_overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    override_days INTEGER CHECK (override_days IS NULL OR override_days >= 1),
    milestone_id INTEGER REFERENCES milestones(id) ON DELETE SET NULL,
    team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
    start_pin_date TEXT,
    -- タスク タグ（ジョブ タグ=jobs.tagsと同じ仕様、カンマ区切りの1文字列）。
    tags TEXT NOT NULL DEFAULT '',
    UNIQUE(job_id, workflow_task_id)
);

-- ジョブ単位の依存（このジョブは depends_on_job_id を待つ）。タスク同士の対応は、両方の
-- ジョブのワークフローの組の依存テンプレート（workflow_dependency_templates）から決まる。
CREATE TABLE job_dependency_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    depends_on_job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    UNIQUE(job_id, depends_on_job_id),
    CHECK (job_id != depends_on_job_id)
);

-- ジョブをまたぐタスク依存のうち、手動で足したもの（テンプレートから決まる対応は保存しない）。
CREATE TABLE job_external_dependencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    depends_on_job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    depends_on_workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    UNIQUE(job_id, workflow_task_id, depends_on_job_id, depends_on_workflow_task_id),
    CHECK (job_id != depends_on_job_id OR workflow_task_id != depends_on_workflow_task_id)
);

CREATE TABLE workflow_dependency_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    depends_on_workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    depends_on_workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    UNIQUE(workflow_id, workflow_task_id, depends_on_workflow_id, depends_on_workflow_task_id),
    CHECK (workflow_id != depends_on_workflow_id)
);

-- テンプレートから決まる対応のうち、このリンクでは無効にしたもの。リンクはジョブを、
-- テンプレートはタスクを決めるので、1行が1つのタスクの1つの対応にあたる。
CREATE TABLE job_dependency_exclusions (
    link_id INTEGER NOT NULL REFERENCES job_dependency_links(id) ON DELETE CASCADE,
    template_id INTEGER NOT NULL REFERENCES workflow_dependency_templates(id) ON DELETE CASCADE,
    PRIMARY KEY (link_id, template_id)
);

-- ジョブをまたぐタスク依存の全体（読むのはこのビューだけ）。テンプレートから決まる対応
-- （id は NULL、link_id・template_id あり）と、手動で足した対応（id あり）。手動の対応が
-- テンプレートから決まる対応と同じなら、テンプレートの側だけを出す。
CREATE VIEW job_task_dependencies AS
SELECT NULL AS id, l.job_id, t.workflow_task_id, l.depends_on_job_id, t.depends_on_workflow_task_id,
       l.id AS link_id, t.id AS template_id, CASE WHEN x.link_id IS NULL THEN 1 ELSE 0 END AS is_active
FROM job_dependency_links l
JOIN jobs j ON j.id = l.job_id
JOIN jobs dj ON dj.id = l.depends_on_job_id
JOIN workflow_dependency_templates t
  ON t.workflow_id = j.workflow_id AND t.depends_on_workflow_id = dj.workflow_id
LEFT JOIN job_dependency_exclusions x ON x.link_id = l.id AND x.template_id = t.id
UNION ALL
SELECT d.id, d.job_id, d.workflow_task_id, d.depends_on_job_id, d.depends_on_workflow_task_id,
       NULL, NULL, d.is_active
FROM job_external_dependencies d
WHERE NOT EXISTS (
    SELECT 1 FROM job_dependency_links l
    JOIN jobs j ON j.id = l.job_id
    JOIN jobs dj ON dj.id = l.depends_on_job_id
    JOIN workflow_dependency_templates t
      ON t.workflow_id = j.workflow_id AND t.depends_on_workflow_id = dj.workflow_id
    WHERE l.job_id = d.job_id AND l.depends_on_job_id = d.depends_on_job_id
      AND t.workflow_task_id = d.workflow_task_id
      AND t.depends_on_workflow_task_id = d.depends_on_workflow_task_id
);

-- 合意した日程（docs/roadmap.md §8-2）。確定したときの計算結果をタスクごとに持つ。
-- end_date は exclusive（計算結果の End_Date と同じ）。days・team_id を持つのは、
-- あとでワークフローを直しても終わった仕事の実績が遡って変わらないようにするため。
-- input_signature は確定時に実際に使われた入力の指紋（§8-7。変わったら「変更あり」）。
CREATE TABLE confirmed_schedule (
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    days INTEGER NOT NULL,
    team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
    input_signature TEXT NOT NULL,
    PRIMARY KEY (job_id, workflow_task_id)
);

-- 変更案に入った時点の状態（§8-8。破棄のため）。1行だけ持つ。
CREATE TABLE draft_base (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    started_on TEXT NOT NULL,
    snapshot BLOB NOT NULL
);

-- 変更案の中でガントからドラッグした開始日（§8-8）。確定したら確定行へ書き込んで消す。
CREATE TABLE draft_moves (
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    start_date TEXT NOT NULL,
    PRIMARY KEY (job_id, workflow_task_id)
);

-- 進み具合（状態と実績）。行がある＝進行中か完了、無い＝未着手。
-- 状態は日付からの推測ではなく、利用者が記録した（または Redmine から取り込んだ）事実。
-- 実績は、状態を変えたときに表示中の日程を記録し、タスクの編集ウィンドウ・Redmine からの取り込みで直す。
-- 確定（confirmed_schedule）とは別に持つ——確定は「合意した計画」、実績は「実際にこうだった」で、
-- 確定していない計画・確定後に足したタスクでも記録でき、「変更を破棄」で計画だけを戻せるようにするため。
-- 日付・日数は、記録できなかった（表示中の日程が無い）ときだけ3つとも NULL。end_date は exclusive。
-- 進行中のタスクは開始日だけを使い（終了は今の日数から計算する）、完了のタスクは開始日〜終了日を
-- そのまま使う（休業日でも動かさない）。
CREATE TABLE task_progress (
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    workflow_task_id INTEGER NOT NULL REFERENCES workflow_tasks(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'done')),
    start_date TEXT,
    end_date TEXT,
    days INTEGER CHECK (days IS NULL OR days >= 1),
    team_id INTEGER REFERENCES teams(id) ON DELETE SET NULL,
    PRIMARY KEY (job_id, workflow_task_id),
    CHECK ((start_date IS NULL) = (end_date IS NULL) AND (start_date IS NULL) = (days IS NULL)),
    CHECK (start_date IS NULL OR end_date > start_date)
);

-- Redmine 連携の接続設定（docs/redmine_integration_design.md §9・§10）。1行だけ持つ。
-- API キーは持たない（利用者ごとに OS の資格情報に置く。redmine_sync/secrets.py）。
-- mapping_json: Redmine のステータス → 状態、チーム → カテゴリの対応（マイルストーン → バージョンの対応は
--   redmine_links の local_kind='version' の行だけに持つ。同期の基準値と同じ行にあるべき事実なので）。
-- project_id: project_identifier から引いた Redmine の内部の番号（通信のたびに引かないための控え）。
-- sync_origin_id: ファイルごとの UUID（別名で保存したファイルとの取り違えを防ぐ。§7-5）。
CREATE TABLE redmine_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    base_url TEXT NOT NULL,
    project_identifier TEXT NOT NULL,
    project_id INTEGER,
    sync_origin_id TEXT NOT NULL,
    mapping_json TEXT NOT NULL DEFAULT '{}'
);

-- Redmine のチケット・バージョンとの結び付き（§7・§10）と、項目ごとの同期の基準値（§5-1 の B）。
-- どちらも Undo・「変更を破棄」の対象外（ProjectDatabase._UNDO_EXCLUDED_TABLES。送信は Redmine への
-- 書き込みで取り消せないので、基準値まで戻すと次の同期で「Redmine で変わった」と誤って判定する。§5-3）。
-- そのため外部キーを持たない（Undo でジョブが消えても行は残り、やり直しで同じ id が戻れば結び付き直る）。
-- local_kind: 'job'（workflow_task_id は NULL）| 'task' | 'version'（v23。マイルストーン ↔ Redmine のバージョン。
--   milestone_id に持ち、issue_id にバージョンの id を入れる）。role: 'primary'（アプリが作った）| 'split'（分割）。
-- status: 'active' | 'missing'（Redmine で見つからない）| 'detached'（アプリ側が消えた）。
CREATE TABLE redmine_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    workflow_task_id INTEGER,
    milestone_id INTEGER,
    local_kind TEXT NOT NULL CHECK (local_kind IN ('job', 'task', 'version')),
    issue_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'primary' CHECK (role IN ('primary', 'split')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'missing', 'detached')),
    remote_updated_on TEXT,
    UNIQUE(local_kind, issue_id),
    CHECK ((local_kind = 'version') = (milestone_id IS NOT NULL)),
    CHECK (local_kind <> 'task' OR workflow_task_id IS NOT NULL)
);
-- 1つのマイルストーンに対応するバージョンは1つ
CREATE UNIQUE INDEX ux_redmine_links_version ON redmine_links(milestone_id) WHERE local_kind = 'version';
CREATE TABLE redmine_sync_base (
    link_id INTEGER NOT NULL,
    field TEXT NOT NULL,
    value TEXT,
    synced_at TEXT NOT NULL,
    PRIMARY KEY (link_id, field)
);
"""
