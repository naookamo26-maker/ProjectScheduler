"""
基本情報設定タブのデータと編集（旧デスクトップ版の tab_basic_info.py の置き換え。docs/web_migration_plan.md P5）。

プロジェクト概要・マイルストーン・チーム（既定のライン数と途中の変動点）・休業日を、1回の呼び出し（`basic_data`）で
まとめて返す。編集は1項目ずつの呼び出しで、1回が1回の Undo（旧デスクトップ版と同じ。名前や日付の入力は、画面が
入力を終えたときに1回だけ送る）。

- マイルストーンの締切日の変更・削除は、ジョブ側のタスク上書きの前後関係を崩しうるので、`webapp/jobs.py` と同じく
  変更ごと取り消して `code="milestone_repair"` と調整の内容を返し、画面が確認したあと `repair=True` で呼び直す
- 日付は 2199-12-31 まで（`gui/db.py` の MAX_SUPPORTED_DATE）。形式の誤りも、ここで止める
- チームの削除は、タスクや上書きから参照されていれば止める（`code="in_use"`）。マイルストーンは参照を解除して削除できる
  ので、画面が件数を見せて確認する（`milestone_usage`）
"""

from datetime import date

from gui.db import MAX_SUPPORTED_DATE, normalize_name
from i18n import tr
from project_scheduler import _TEAM_COLOR_OVERFLOW, _TEAM_COLOR_PALETTE
from webapp.api import handler
from webapp.jobs import _db, _unique_default_name, _with_milestone_repair
from webapp.session import ApiError

MAX_LINES = 999


def _date(value):
    """ISO 形式の日付で、扱える範囲の内側か。"""
    try:
        parsed = date.fromisoformat(str(value))
    except ValueError:
        raise ApiError(tr("日付を YYYY-MM-DD の形式で入力してください。")) from None
    if value > MAX_SUPPORTED_DATE or parsed.year < 1900:
        raise ApiError(tr("日付は 1900-01-01 から {max} までの範囲で入力してください。", max=MAX_SUPPORTED_DATE))
    return parsed.isoformat()


def _lines(value):
    """同時ライン数。None＝指定なし、0＝稼働なし、1〜999。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_LINES:
        raise ApiError(tr("同時ライン数は 0〜{max} の整数で入力してください（空欄は「指定なし」）。", max=MAX_LINES))
    return value


@handler("basic_data")
def basic_data(api):
    db = _db(api)
    project = db.get_project()
    # チームの色は、ガントチャートのチームの色と同じ（登録順に固定のパレット）
    teams = [{
        "id": t["id"], "name": t["name"], "max_lines": t["max_lines"],
        "color": _TEAM_COLOR_PALETTE[i] if i < len(_TEAM_COLOR_PALETTE) else _TEAM_COLOR_OVERFLOW,
        "changes": [{"id": c["id"], "start_date": c["start_date"], "lines": c["lines"]}
                    for c in db.list_team_capacity_changes(t["id"])],
    } for i, t in enumerate(db.list_teams())]
    return {
        "project": {"name": project["project_name"], "start_date": project["start_date"]},
        "milestones": [{"id": m["id"], "name": m["name"], "end_date": m["end_date"], "note": m["note"]}
                       for m in db.list_milestones()],
        "teams": teams,
        "holidays": [{"id": h["id"], "date": h["date"], "team_id": h["team_id"], "note": h["note"]}
                     for h in db.list_holidays()],
    }


# -- プロジェクト概要 ----------------------------------------------------------------------------

@handler("set_project")
def set_project(api, fields):
    """fields: name / start_date のうち、変える欄だけ。"""
    db = _db(api)
    current = db.get_project()
    unknown = set(fields) - {"name", "start_date"}
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    name = fields.get("name", current["project_name"])
    start = _date(fields["start_date"]) if "start_date" in fields else current["start_date"]
    db.set_project(name, start)
    return True


# -- マイルストーン ------------------------------------------------------------------------------

@handler("add_milestone")
def add_milestone(api, name=None, end_date=None):
    db = _db(api)
    if not name:
        name = _unique_default_name({m["name"] for m in db.list_milestones()}, tr("新しいマイルストーン"))
    return db.add_milestone(name, _date(end_date or date.today().isoformat()))


@handler("update_milestone")
def update_milestone(api, milestone_id, fields, repair=False):
    """fields: name / end_date / note のうち、変える欄だけ。締切日を変えるときは、整合性の調整を確認する。"""
    db = _db(api)
    current = db.get_milestone(milestone_id)
    if current is None:
        raise ApiError(tr("マイルストーンが見つかりません"))
    unknown = set(fields) - {"name", "end_date", "note"}
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    name = normalize_name(fields.get("name", current["name"]))
    end = _date(fields["end_date"]) if "end_date" in fields else current["end_date"]
    note = fields.get("note", current["note"])

    def change():
        db.update_milestone(milestone_id, name, end, note)

    if end != current["end_date"]:
        _with_milestone_repair(db, tr("マイルストーン「{name}」を変更", name=name), tr("マイルストーンの締切日の変更"), change, repair)
    else:
        change()
    return {"name": name}


@handler("milestone_usage")
def milestone_usage(api, milestone_id):
    """このマイルストーンを参照しているジョブ・タスク上書きの件数（削除の確認に使う）。"""
    return _db(api).milestone_usage_count(milestone_id)


@handler("delete_milestone")
def delete_milestone(api, milestone_id, repair=False):
    db = _db(api)
    milestone = db.get_milestone(milestone_id)
    if milestone is None:
        raise ApiError(tr("マイルストーンが見つかりません"))
    _with_milestone_repair(
        db, tr("マイルストーン「{name}」を削除", name=milestone["name"]), tr("マイルストーンの削除"),
        lambda: db.delete_milestone(milestone_id), repair)
    return True


# -- チーム ----------------------------------------------------------------------------------------

@handler("add_team")
def add_team(api, name=None, max_lines=None):
    db = _db(api)
    if not name:
        name = _unique_default_name({t["name"] for t in db.list_teams()}, tr("新しいチーム"))
    return db.add_team(name, _lines(max_lines))


@handler("update_team")
def update_team(api, team_id, fields):
    """fields: name / max_lines のうち、変える欄だけ（max_lines は null＝指定なし）。"""
    db = _db(api)
    team = next((t for t in db.list_teams() if t["id"] == team_id), None)
    if team is None:
        raise ApiError(tr("チームが見つかりません"))
    unknown = set(fields) - {"name", "max_lines"}
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    name = normalize_name(fields.get("name", team["name"]))
    max_lines = _lines(fields["max_lines"]) if "max_lines" in fields else team["max_lines"]
    db.update_team(team_id, name, max_lines)
    return {"name": name}


@handler("team_usage")
def team_usage(api, team_id):
    return _db(api).team_usage_count(team_id)


@handler("delete_team")
def delete_team(api, team_id):
    db = _db(api)
    count = db.team_usage_count(team_id)
    if count > 0:
        raise ApiError(
            tr("{entity_label}は {usage_count} 件から参照されているため削除できません。", entity_label=tr("このチーム"), usage_count=count),
            "in_use")
    db.delete_team(team_id)
    return True


@handler("suggest_capacity_date")
def suggest_capacity_date(api, team_id):
    """変動点の適用開始日の既定値: 既存の変動点のうち最も遅い日の翌日（無ければ開発開始日の翌日）。"""
    from datetime import timedelta
    db = _db(api)
    start = db.get_project()["start_date"] or date.today().isoformat()
    existing = db.list_team_capacity_changes(team_id)
    taken = {c["start_date"] for c in existing} | {start}
    day = date.fromisoformat(existing[-1]["start_date"] if existing else start) + timedelta(days=1)
    while day.isoformat() in taken:
        day += timedelta(days=1)
    return day.isoformat()


@handler("add_capacity_change")
def add_capacity_change(api, team_id, start_date, lines):
    return _db(api).add_team_capacity_change(team_id, _date(start_date), _lines(lines))


@handler("update_capacity_change")
def update_capacity_change(api, change_id, fields):
    db = _db(api)
    row = next((c for t in db.list_teams() for c in db.list_team_capacity_changes(t["id"]) if c["id"] == change_id), None)
    if row is None:
        raise ApiError(tr("変動点が見つかりません"))
    start = _date(fields["start_date"]) if "start_date" in fields else row["start_date"]
    lines = _lines(fields["lines"]) if "lines" in fields else row["lines"]
    db.update_team_capacity_change(change_id, start, lines)
    return True


@handler("delete_capacity_change")
def delete_capacity_change(api, change_id):
    _db(api).delete_team_capacity_change(change_id)
    return True


# -- 休業日 ----------------------------------------------------------------------------------------

@handler("suggest_holiday_date")
def suggest_holiday_date(api, team_id=None):
    """休業日の既定の日付: 今日から数えて、同じ対象（全チーム共通またはそのチーム）で空いている最初の日。"""
    from datetime import timedelta
    taken = {h["date"] for h in _db(api).list_holidays() if h["team_id"] == team_id}
    day = date.today()
    while day.isoformat() in taken:
        day += timedelta(days=1)
    return day.isoformat()


@handler("add_holiday")
def add_holiday(api, hol_date, team_id=None):
    return _db(api).add_holiday(_date(hol_date), team_id)


@handler("update_holiday")
def update_holiday(api, holiday_id, fields):
    db = _db(api)
    row = next((h for h in db.list_holidays() if h["id"] == holiday_id), None)
    if row is None:
        raise ApiError(tr("休業日が見つかりません"))
    unknown = set(fields) - {"date", "team_id", "note"}
    if unknown:
        raise ApiError(f"unknown fields: {sorted(unknown)}")
    new_date = _date(fields["date"]) if "date" in fields else row["date"]
    team_id = fields["team_id"] if "team_id" in fields else row["team_id"]
    note = fields.get("note", row["note"])
    db.update_holiday(holiday_id, new_date, team_id, note)
    return True


@handler("delete_holiday")
def delete_holiday(api, holiday_id):
    _db(api).delete_holiday(holiday_id)
    return True
