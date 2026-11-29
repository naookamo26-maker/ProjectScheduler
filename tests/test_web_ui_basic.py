"""基本情報設定タブの画面テスト（Playwright）。"""

import pytest

from test_web_ui_gantt import ids  # noqa: F401 - fixture を使う
from web_helpers import app, browser, menu, on_db, page  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.web


def open_basic(page):
    page.click(".tab:has-text('基本情報設定')")
    page.wait_for_selector(".bproject")


def wait_title_dirty(page):
    page.wait_for_function("document.title.includes('*')")


def test_the_project_summary_is_saved_when_the_field_loses_focus(page, ids, app):
    open_basic(page)
    assert page.input_value("#p-name") == "P" and page.input_value("#p-start") == "2026-01-05"
    page.fill("#p-name", "新しい名前")
    page.press("#p-name", "Enter")
    page.wait_for_function("() => document.title.includes('新しい名前') || document.title.includes('*')")
    assert on_db(app, lambda d: d.get_project()["project_name"]) == "新しい名前"
    page.fill("#p-start", "2026-02-02")
    page.press("#p-start", "Enter")
    page.wait_for_function("() => document.querySelector('#p-start').value === '2026-02-02'")
    assert on_db(app, lambda d: d.get_project()["start_date"]) == "2026-02-02"


def test_a_milestone_is_added_edited_and_deleted_with_a_confirmation_for_used_ones(page, ids, app):
    open_basic(page)
    assert page.locator(".ms-row").count() == 2
    page.click(".p-ms button:has-text('＋ 追加')")
    page.fill(".dialog #f-name", "リリース")
    page.fill(".dialog #f-end_date", "2026-09-01")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.ms-row').length === 3")
    # 名前を直す（使われていないので、確認なしで消せる）
    page.fill(".ms-row.selected td:nth-child(3) input", "メモ")
    page.press(".ms-row.selected td:nth-child(3) input", "Enter")
    page.wait_for_function("() => [...document.querySelectorAll('.ms-row.selected input')].some((i) => i.value === 'メモ')")
    page.click(".p-ms button:has-text('－ 削除')")
    page.wait_for_function("document.querySelectorAll('.ms-row').length === 2")
    # M2 はジョブが参照しているので、件数を示す確認が出る。取り消せる
    page.click(".ms-row:nth-child(2)")
    page.click(".p-ms button:has-text('－ 削除')")
    page.wait_for_selector(".dialog:has-text('から参照されています')")
    page.click(".dialog .btn:has-text('キャンセル')")
    assert page.locator(".ms-row").count() == 2


def test_the_team_tree_shows_the_default_and_the_change_points_and_edits_in_place(page, ids, app):
    open_basic(page)
    assert page.locator(".tree-row.team").count() == 2 and page.locator(".tree-row.default").count() == 2
    page.click(".p-team button:has-text('＋ チーム')")
    page.fill(".dialog #f-name", "チーム3")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.tree-row.team').length === 3")
    # 既定のライン数は「指定なし」のまま。入れて、0（稼働なし）も入れられる
    row = ".tree-team:nth-child(4) .tree-row.default input"
    assert page.input_value(row) == ""
    page.fill(row, "3")
    page.press(row, "Enter")
    page.wait_for_function(f"document.querySelector('{row}').value === '3'")
    # 変動点を足す（適用開始日は、開発開始日の翌日が提案される）
    page.click(".p-team button:has-text('＋ 変動点')")
    assert page.input_value(".dialog #f-start_date") == "2026-01-06"
    page.fill(".dialog #f-lines", "5")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.tree-row.child:not(.default)').length === 1")
    # 同じ日付をもう一つ足そうとすると、ダイアログの中に理由が出る
    page.click(".p-team button:has-text('＋ 変動点')")
    page.fill(".dialog #f-start_date", "2026-01-06")
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".dialog .form-error")
    page.click(".dialog .btn:has-text('キャンセル')")
    # 変動点を消す。既定の行は消せない案内が出る
    page.click(".tree-row.child:not(.default)")
    page.click(".p-team button:has-text('－ 変動点')")
    page.wait_for_function("document.querySelectorAll('.tree-row.child:not(.default)').length === 0")
    page.click(".tree-row.default >> nth=0")
    page.click(".p-team button:has-text('－ 変動点')")
    page.wait_for_selector(".dialog:has-text('既定値の行は削除できません')")
    page.click(".dialog .btn.primary")
    # 使われているチームは消せない
    page.click(".tree-row.team >> nth=0")
    page.click(".p-team button:has-text('－ チーム')")
    page.wait_for_selector(".dialog:has-text('参照されているため削除できません')")


def test_holidays_are_added_with_a_target_team_and_a_duplicate_is_refused(page, ids, app):
    open_basic(page)
    page.click(".p-hol button:has-text('＋ 追加')")
    page.fill(".dialog #f-date", "2026-05-01")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.hol-row').length === 1")
    page.click(".p-hol button:has-text('＋ 追加')")
    page.fill(".dialog #f-date", "2026-05-01")
    page.click(".dialog .btn.primary")  # 同じ日・全チーム共通は重複
    page.wait_for_selector(".dialog .form-error")
    page.click(".dialog .btn:has-text('キャンセル')")
    page.select_option(".hol-row select", label="チーム1")
    page.wait_for_function("() => document.querySelector('.hol-row select').selectedOptions[0].text === 'チーム1'")
    assert on_db(app, lambda d: d.list_holidays()[0]["team_id"]) is not None
    page.click(".p-hol button:has-text('－ 削除')")
    page.wait_for_function("document.querySelectorAll('.hol-row').length === 0")


def test_undo_restores_the_content_and_the_selected_row(page, ids, app):
    open_basic(page)
    page.click(".p-hol button:has-text('＋ 追加')")
    page.fill(".dialog #f-date", "2026-05-01")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.hol-row.selected').length === 1")
    page.click(".p-hol button:has-text('－ 削除')")
    page.wait_for_function("document.querySelectorAll('.hol-row').length === 0")
    page.keyboard.press("Control+z")
    page.wait_for_function("document.querySelectorAll('.hol-row.selected').length === 1")


def test_opening_another_project_replaces_what_the_open_tab_shows_and_resets_selections(page, ids, app):
    from gui.db import ProjectDatabase
    other = app.tmp / "other.pschedule"
    db = ProjectDatabase.create_new(str(other))
    db.set_project("別のプロジェクト", "2027-04-01")
    db.save()
    db.close()
    open_basic(page)
    page.click(".ms-row >> nth=0")  # 選んだ行は、別のプロジェクトでは持ち越さない
    assert page.input_value("#p-name") == "P"
    page.evaluate("path => window.__ps.openProject(path)", str(other))
    page.wait_for_function("document.querySelector('#p-name') && document.querySelector('#p-name').value === '別のプロジェクト'")
    assert page.locator(".ms-row").count() == 0
    assert page.evaluate("window.__ps.state.basic.ms") is None
