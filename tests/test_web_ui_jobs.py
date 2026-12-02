"""ジョブ作成タブの画面テスト（Playwright）。今の `test_gui_undo_redo.py` などのジョブタブに関わる
場面（編集・Undo と選択の復元・絞り込み・マイルストーンの整合性・依存ジョブ）を、画面で確かめる。"""

import re
from unittest.mock import patch

import pytest

from gui.db import ProjectDatabase
from test_webapp_jobs import build
from web_helpers import app, browser, menu, on_db, page  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.web


@pytest.fixture
def ids(app, page, tmp_path):
    path = tmp_path / "jobs.pschedule"
    db = ProjectDatabase.create_new(str(path))
    result = build(db)
    db.save()
    db.close()
    app.api.call("open_project", [str(path), True])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".tab:has-text('ジョブ作成')")
    page.wait_for_selector(".jrow:not(.jheader)")
    return result


def names(page):
    return page.eval_on_selector_all(".jrow:not(.jheader) .c-name", "els => els.map(e => e.value)")


def select(page, job_id):
    page.click(f".jrow[data-job-id='{job_id}'] .c-name")
    page.wait_for_selector("table.tasks tbody tr")


def task_row(page, name):
    return page.locator("table.tasks tbody tr", has_text=name)


def undo(page):
    menu(page, "編集", "元に戻す")


def test_jobs_are_listed_sorted_and_the_selection_shows_the_tasks(page, ids):
    assert names(page) == ["ジョブ1", "ジョブ2", "ジョブ3"]
    page.click(".jhead:has-text('優先度')")  # 数値順（未指定は最後）
    assert names(page) == ["ジョブ1", "ジョブ3", "ジョブ2"]
    page.click(".jhead:has-text('優先度')")  # 同じ見出しをもう一度で降順
    assert names(page) == ["ジョブ2", "ジョブ3", "ジョブ1"]
    page.click(".jhead:has-text('ジョブ名')")
    select(page, ids["j1"])
    assert page.locator("table.tasks tbody tr td.t-name").all_inner_texts() == ["設計", "実装", "検証"]
    assert page.locator(".jrow.selected").count() == 1
    assert task_row(page, "設計").locator(".t-days").get_attribute("placeholder") == "既定（3日）"
    assert not page.is_visible("th:has-text('確定日程')")  # 確定していないファイルでは出さない


def test_filters_combine_with_or_inside_a_row_and_and_between_rows(page, ids):
    page.click(".collapse-head")
    page.uncheck(".filter-row:has(.filter-title:text-is('ワークフロー')) label:has-text('WF-B') input")
    assert names(page) == ["ジョブ1", "ジョブ2"]
    page.uncheck(".filter-row:has(.filter-title:text-is('ジョブ タグ')) label:has-text('緊急') input")
    # ジョブ1 は「緊急」と「顧客A」を持つ → 顧客A が残っているので表示（OR）
    assert names(page) == ["ジョブ1", "ジョブ2"]
    page.uncheck(".filter-row:has(.filter-title:text-is('ジョブ タグ')) label:has-text('顧客A') input")
    assert names(page) == ["ジョブ2"]  # タグなしのジョブだけ（擬似項目「（ジョブ タグなし）」）
    page.click(".filter-row:has(.filter-title:text-is('ジョブ タグ')) button:has-text('すべて表示')")
    page.click(".filter-row:has(.filter-title:text-is('ワークフロー')) button:has-text('すべて解除')")
    assert names(page) == []
    page.click(".filter-row:has(.filter-title:text-is('ワークフロー')) button:has-text('すべて表示')")
    assert names(page) == ["ジョブ1", "ジョブ2", "ジョブ3"]
    page.uncheck(".filter-row:has(.filter-title:text-is('マイルストーン')) label:has-text('（未設定）') input")
    assert names(page) == ["ジョブ1", "ジョブ2"]  # マイルストーン未設定のジョブ3 が消える


def test_a_job_can_be_edited_in_the_list_and_undo_brings_back_the_selection(page, ids):
    select(page, ids["j1"])
    select(page, ids["j2"])  # 選択を移してから編集する
    page.fill(f".jrow[data-job-id='{ids['j2']}'] .c-name", "  改名  ")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector(\".jrow[data-job-id='%d'] .c-name\").value === '改名'" % ids["j2"])
    select(page, ids["j3"])
    undo(page)  # 操作したときの選択（ジョブ2）へ戻る
    page.wait_for_function("document.querySelector(\".jrow[data-job-id='%d'] .c-name\").value === 'ジョブ2'" % ids["j2"])
    assert page.get_attribute(f".jrow[data-job-id='{ids['j2']}']", "class").count("selected") == 1
    assert names(page) == ["ジョブ1", "ジョブ2", "ジョブ3"]


def test_priority_and_tags_are_normalized(page, ids):
    row = f".jrow[data-job-id='{ids['j2']}']"
    page.fill(f"{row} .c-prio", "7")
    page.keyboard.press("Enter")
    page.fill(f"{row} .c-tags", "b ,a,, b")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector(\"%s .c-tags\").value === 'b, a'" % row)
    assert page.input_value(f"{row} .c-prio") == "7"
    page.fill(f"{row} .c-prio", "0")  # 0 は「（未指定）」
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector(\"%s .c-prio\").value === ''" % row)
    assert page.get_attribute(f"{row} .c-prio", "placeholder") == "（未指定）"


def test_empty_name_is_refused_with_a_message(page, ids):
    page.fill(f".jrow[data-job-id='{ids['j1']}'] .c-name", "   ")
    page.keyboard.press("Enter")
    page.wait_for_selector(".dialog h2:has-text('変更できません')")
    page.click(".dialog .btn.primary")
    assert names(page)[0] == "ジョブ1"


def test_add_duplicate_and_delete(page, ids):
    page.click(".section-head button:has-text('追加')")
    page.wait_for_function("document.querySelectorAll('.jrow:not(.jheader)').length === 4")
    assert "新しいジョブ" in names(page) and page.locator(".jrow.selected .c-name").input_value() == "新しいジョブ"
    page.click(".section-head button:has-text('複製')")
    page.wait_for_function("document.querySelectorAll('.jrow:not(.jheader)').length === 5")
    assert "新しいジョブのコピー" in names(page)
    page.click(".section-head button:has-text('削除')")
    page.wait_for_function("document.querySelectorAll('.jrow:not(.jheader)').length === 4")
    undo(page)  # 削除を取り消す
    page.wait_for_function("document.querySelectorAll('.jrow:not(.jheader)').length === 5")


def test_delete_asks_when_other_jobs_depend_on_it(page, ids, app):
    on_db(app, lambda d: d.add_job_dependency_link(ids["j2"], ids["j1"]))
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".tab:has-text('ジョブ作成')")
    select(page, ids["j1"])
    page.click(".section-head button:has-text('削除')")
    assert page.inner_text(".dialog h2") == "削除の確認"
    assert "このジョブは 1 件から参照されています" in page.inner_text(".dialog .body")
    page.click(".dialog .btn:has-text('キャンセル')")
    assert len(names(page)) == 3


def test_selecting_nothing_gives_a_hint(page, ids):
    page.click(".section-head button:has-text('複製')")
    assert page.inner_text(".dialog .body") == "複製する行を選択してください。"
    page.click(".dialog .btn.primary")


# -- タスク上書き -------------------------------------------------------------------------------


def test_task_override_fields_are_saved_on_blur_or_enter_and_one_undo_each(page, ids, app):
    select(page, ids["j1"])
    row = task_row(page, "設計")
    row.locator(".t-days").fill("7")
    page.keyboard.press("Enter")
    page.wait_for_function("document.title.includes('*')")
    assert on_db(app, lambda d: d.list_all_job_task_overrides())[0]["override_days"] == 7
    menu(page, "編集", "元に戻す")
    page.wait_for_function("!document.title.includes('*')")
    assert on_db(app, lambda d: d.list_all_job_task_overrides()) == []
    # 状態を選ぶ → 進行中は開始固定日が使えなくなる（理由は title に出る）
    row.locator("td:nth-child(7) select").select_option("in_progress")
    page.wait_for_function("document.querySelector('.t-pin').disabled")
    assert "実績の日付" in row.locator(".t-pin").get_attribute("title")
    assert row.locator(".t-active input").is_disabled()


def test_unchecking_active_strikes_the_task_through_and_locks_the_status(page, ids):
    select(page, ids["j1"])
    task_row(page, "実装").locator(".t-active input").uncheck()
    page.wait_for_selector("table.tasks tr.off")
    assert task_row(page, "実装").locator("td:nth-child(7) select").is_disabled()


def test_a_pin_on_a_non_working_day_is_corrected_with_a_message(page, ids):
    select(page, ids["j1"])
    task_row(page, "設計").locator(".t-pin").fill("2026-02-07")  # 土曜日
    page.wait_for_selector(".dialog h2:has-text('開始固定日')")
    assert "2026-02-09 を開始固定日にしました" in page.inner_text(".dialog .body")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelector('.t-pin').value === '2026-02-09'")


def test_milestone_choices_exclude_earlier_ones_than_the_predecessor_and_changes_are_reported(page, ids):
    select(page, ids["j2"])
    page.click(f".jrow[data-job-id='{ids['j2']}'] .c-ms")  # フォーカスだけ
    page.select_option(f".jrow[data-job-id='{ids['j2']}'] .c-ms", label="M1")
    page.wait_for_function("document.querySelector(\".jrow[data-job-id='%d'] .c-ms\").selectedOptions[0].text === 'M1'" % ids["j2"])
    task_row(page, "設計").locator("td:nth-child(4) select").select_option(label="M2")
    page.wait_for_selector(".dialog h2:has-text('マイルストーンを自動調整しました')")
    assert "後継タスク2件" in page.inner_text(".dialog .body")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelector(\"table.tasks tr:nth-child(2) td:nth-child(4) select\").selectedOptions[0].text === 'M2'")
    # 後続の選択肢は M2 だけ（先行より早い M1 は外れる）
    options = task_row(page, "実装").locator("td:nth-child(4) option").all_inner_texts()
    assert options == ["（既定: M1）", "M2"]


def test_changing_the_default_milestone_asks_before_adjusting_the_overrides(page, ids, app):
    j1 = ids["j1"]
    on_db(app, lambda d: d.upsert_job_task_override(j1, ids["a1"], milestone_id=ids["m2"]))
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".tab:has-text('ジョブ作成')")
    select(page, j1)
    ms = f".jrow[data-job-id='{j1}'] .c-ms"
    page.select_option(ms, label="M1")
    page.wait_for_selector(".dialog h2:has-text('マイルストーンの整合性を調整')")
    assert "ジョブの変更により" in page.inner_text(".dialog .body")
    assert page.locator(".dialog table.plain tbody tr").count() >= 1
    page.click(".dialog .btn:has-text('変更を取り消す')")  # 変更ごと取り消す
    page.wait_for_selector(".dialog", state="detached")
    page.wait_for_function("document.querySelector(\"%s\").selectedOptions[0].text === 'M2'" % ms)
    assert on_db(app, lambda d: next(j for j in d.list_jobs() if j["id"] == j1)["default_milestone_id"]) == ids["m2"]
    page.select_option(ms, label="M1")
    page.wait_for_selector(".dialog h2:has-text('マイルストーンの整合性を調整')")
    page.click(".dialog .btn:has-text('調整して変更')")
    page.wait_for_function("document.querySelector(\"%s\").selectedOptions[0].text === 'M1'" % ms)
    assert on_db(app, lambda d: next(j for j in d.list_jobs() if j["id"] == j1)["default_milestone_id"]) == ids["m1"]


# -- 計画の確定の表示 ---------------------------------------------------------------------------


def test_plan_columns_and_the_filter_appear_after_a_confirmation(page, ids, app):
    from gui.gantt_generator import compute_schedule
    from gui.plan_actions import confirm_all

    def confirm(db):
        df = compute_schedule(db, verbose=False)[0]
        with patch("gui.plan_actions._now", return_value="2026-01-01T09:00:00"):
            confirm_all(db, df)
    on_db(app, confirm)
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".tab:has-text('ジョブ作成')")
    page.wait_for_selector(".c-plan")
    assert set(page.locator(".c-plan").all_inner_texts()) == {"確定"}
    select(page, ids["j1"])
    assert page.is_visible("th:has-text('確定日程')")
    plan_text = task_row(page, "設計").locator(".t-plan").inner_text()  # 「期間」と「3日  チーム1」の2段
    assert "3日" in plan_text and "チーム1" in plan_text and "\n" in plan_text
    # 変更案: 日数を変えると、赤字・ツールチップ・ジョブ一覧の「変更 1」
    task_row(page, "設計").locator(".t-days").fill("9")
    page.keyboard.press("Enter")
    page.wait_for_selector(f".jrow[data-job-id='{ids['j1']}'] .c-plan.plan-changed")
    assert page.inner_text(f".jrow[data-job-id='{ids['j1']}'] .c-plan") == "変更 1"
    assert task_row(page, "設計").locator(".t-days").get_attribute("title") == "確定: 3日 → 変更案: 9日"
    assert task_row(page, "設計").locator(".t-plan").get_attribute("title") == "確定: 3日 → 変更案: 9日"
    # 確定後に足したジョブは「未確定」。確定状態の絞り込みで探せる
    page.click(".section-head button:has-text('追加')")
    page.wait_for_selector(".c-plan.plan-unconfirmed")
    page.click(".collapse-head")
    for label in ("確定", "一部未確定", "変更あり"):
        page.uncheck(f".filter-row:has(.filter-title:text-is('確定状態')) label:text-is(' {label}') input")
    assert names(page) == ["新しいジョブ"]


# -- 依存ジョブ ---------------------------------------------------------------------------------


def test_dependency_links_are_added_with_a_workflow_filter_and_several_at_once(page, ids):
    select(page, ids["j1"])
    page.click(".section-head button:has-text('＋ 依存先ジョブ')")
    page.wait_for_selector(".dialog h2:has-text('依存先ジョブを追加')")
    assert page.locator(".dialog .pick").all_inner_texts() == ["ジョブ2（WF-A）", "ジョブ3（WF-B）"]
    page.select_option(".dialog select", label="WF-B")
    assert page.locator(".dialog .pick").count() == 1
    page.select_option(".dialog select", label="（すべてのワークフロー）")
    page.click(".dialog .btn.primary")  # 何も選ばずに OK
    assert "1つ以上選択" in page.inner_text(".dialog .warn")
    page.check(".dialog .pick:has-text('ジョブ2') input")
    page.check(".dialog .pick:has-text('ジョブ3') input")
    page.click(".dialog .btn.primary")
    page.wait_for_selector("tr.dep-link")
    assert page.locator("tr.dep-link strong").all_inner_texts() == ["ジョブ2", "ジョブ3"]
    undo(page)  # 2件まとめて1回の Undo
    page.wait_for_selector("tr.dep-link", state="detached")


def test_task_pairs_are_added_toggled_and_deleted_and_template_pairs_are_protected(page, ids, app):
    on_db(app, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    select(page, ids["j1"])
    page.click(".section-head button:has-text('＋ 依存先ジョブ')")
    page.check(".dialog .pick:has-text('ジョブ3') input")
    page.click(".dialog .btn.primary")
    page.wait_for_selector("tr.dep-pair")
    assert page.inner_text("tr.dep-pair td:nth-child(3)") == "自動"
    # 自動の対応は、個別には削除できない
    page.click("tr.dep-pair .indent")
    page.click(".section-head button:has-text('－ タスク対応')")
    page.wait_for_selector(".dialog h2:has-text('削除できません')")
    assert "自動生成された対応" in page.inner_text(".dialog .body")
    page.click(".dialog .btn.primary")
    # 手動の対応を、依存先ジョブをダブルクリックして追加する
    page.dblclick("tr.dep-link")
    page.wait_for_selector(".dialog h2:has-text('タスク対応を追加')")
    page.select_option(".dialog .pair-task", label="検証")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('tr.dep-pair').length === 2")
    manual = page.locator("tr.dep-pair", has_text="手動")
    assert "調整 → 検証" in manual.inner_text()
    manual.locator("input").uncheck()  # 有効を外す
    page.wait_for_function("!document.querySelectorAll('tr.dep-pair')[1].querySelector('input').checked")
    manual.locator(".indent").click()
    page.click(".section-head button:has-text('－ タスク対応')")
    page.wait_for_function("document.querySelectorAll('tr.dep-pair').length === 1")
    # 依存先ジョブを削除すると、自動の対応もまとめて消える
    page.click("tr.dep-link strong")
    page.click(".section-head button:has-text('－ 依存先ジョブ')")
    page.wait_for_selector("tr.dep-link", state="detached")


def test_dependency_buttons_explain_what_is_missing(page, ids):
    # ジョブを選ぶまでは、タスク上書き・依存先ジョブの欄の代わりに案内を出す
    assert page.is_visible(".jobs-right.empty .placeholder")
    assert page.locator(".deps-section").count() == 0
    select(page, ids["j1"])
    for button, message in (("－ 依存先ジョブ", "削除する依存先ジョブを選択してください。"),
                            ("＋ タスク対応", "タスク対応を追加する依存先ジョブを選択してください。"),
                            ("－ タスク対応", "削除するタスク対応（依存先ジョブの子項目）を選択してください。")):
        page.click(f".section-head button:has-text('{button}')")
        assert page.inner_text(".dialog .body") == message
        page.click(".dialog .btn.primary")


def test_the_selected_job_and_dependency_row_come_back_with_undo(page, ids):
    select(page, ids["j1"])
    page.click(".section-head button:has-text('＋ 依存先ジョブ')")
    page.check(".dialog .pick:has-text('ジョブ2') input")
    page.click(".dialog .btn.primary")
    page.wait_for_selector("tr.dep-link")
    page.click("tr.dep-link strong")  # 依存先ジョブを選んでおく
    page.click(".section-head button:has-text('－ 依存先ジョブ')")
    page.wait_for_selector("tr.dep-link", state="detached")
    select(page, ids["j3"])
    undo(page)  # 削除を戻すと、操作した時点のジョブ（ジョブ1）の選択に戻る
    page.wait_for_selector("tr.dep-link")
    assert page.locator(".jrow.selected .c-name").input_value() == "ジョブ1"


# -- 大量データ ---------------------------------------------------------------------------------


def test_a_large_list_renders_only_the_visible_rows(browser, app):
    """1916ジョブのサンプルでも、描く行は画面に見えている分（と余裕）だけ。"""
    from pathlib import Path
    sample = Path(__file__).resolve().parent.parent / "data" / "Project_Schedule_Sample_GameDev_v22.pschedule"
    if not sample.exists():
        pytest.skip("サンプルがありません")
    app.api.call("open_project", [str(sample), True])
    page = browser.new_context(viewport={"width": 1400, "height": 800}).new_page()
    page.goto(app.url)
    page.wait_for_selector(".tab:not([disabled])", timeout=20000)
    page.click(".tab:has-text('ジョブ作成')")
    page.wait_for_selector(".jrow:not(.jheader)")
    total = int(re.sub(r"\D", "", page.inner_text(".jobs-section .section-head .count")))
    assert total > 40 and page.locator(".vrow").count() < 60
    page.eval_on_selector(".vlist", "el => { el.scrollTop = el.scrollHeight; }")
    page.wait_for_function("document.querySelectorAll('.vrow').length > 0")
    assert page.locator(".vrow").count() < 60


def test_switching_tabs_with_ctrl_number_keeps_a_value_being_typed(page, ids, app):
    # 入力欄で打っている途中に Ctrl+1〜5 でタブを替えても、打った値は確定してから切り替わる
    page.fill(f".jrow[data-job-id='{ids['j2']}'] .c-name", "途中で切り替え")
    page.keyboard.press("Control+1")
    page.wait_for_selector(".bproject-fields")
    page.wait_for_function("() => !document.querySelector('.statusbar').innerText.includes('保存済み')")
    assert on_db(app, lambda db: {j["id"]: j["name"] for j in db.list_jobs()}[ids["j2"]]) == "途中で切り替え"


def _days(app):
    rows = on_db(app, lambda d: d.list_all_job_task_overrides())
    return [r["override_days"] for r in rows if r["override_days"] is not None]


def test_the_days_override_steps_from_the_default_and_goes_back_to_it(page, ids, app):
    # 「設計」の既定は3日。空欄（既定）から増減すると既定値を基準にし、既定値に戻ったら空欄（既定）に戻す
    select(page, ids["j1"])
    days = task_row(page, "設計").locator(".t-days")
    assert days.input_value() == "" and days.get_attribute("placeholder") == "既定（3日）"
    days.focus()
    page.keyboard.press("ArrowUp")
    assert days.input_value() == "4"
    page.keyboard.press("ArrowUp")
    assert days.input_value() == "5"
    assert _days(app) == []  # 増減の間は保存しない
    page.keyboard.press("Enter")
    page.wait_for_function("document.title.includes('*')")
    assert _days(app) == [5]
    # 下げて既定値に戻ると空欄になり、上書きが消える
    days.focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert days.input_value() == ""
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('table.tasks tbody tr .t-days.ovr') === null")
    assert _days(app) == []
    # ▲のボタンでも既定値から上がり、欄を出たときに1回だけ保存する
    task_row(page, "設計").locator(".override-number .spin button").first.click()
    assert days.input_value() == "4"
    task_row(page, "設計").locator(".override-number .spin button").first.click()
    page.click("h3:has-text('タスク上書き')")
    page.wait_for_function("document.querySelector('table.tasks tbody tr .t-days.ovr') !== null")
    assert _days(app) == [5]
    # 既定値と同じ数を打つと、上書きなしに戻る
    days.fill("3")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('table.tasks tbody tr .t-days.ovr') === null")
    assert _days(app) == [] and days.input_value() == ""


def test_the_active_toggle_does_not_flicker_and_keeps_its_color_with_focus(page, ids, app):
    # 押した後の値から逆に戻らない（保存の応答の前に画面が描き直されても、古い値で戻さない）。
    # フォーカスがあっても、入力欄の背景の指定で色が消えない
    from web_toggle import click_and_check

    select(page, ids["j1"])
    sel = "table.tasks tbody tr td.t-active input"
    click_and_check(page, sel, False)
    assert on_db(app, lambda d: d.list_all_job_task_overrides())[0]["is_active"] == 0
    click_and_check(page, sel, True)


# -- ジョブ固有のタスク ------------------------------------------------------------------------


def test_a_job_specific_task_is_added_edited_undone_and_deleted(app, page, ids):
    select(page, ids["j1"])
    page.click(".add-local-task")
    page.wait_for_selector(".dialog h2:has-text('固有タスクを追加')")
    page.fill(".dialog .lt-name", "追加修正")
    page.select_option(".dialog .lt-team", str(ids["t2"]))
    page.fill(".dialog .lt-days", "4")
    page.locator(".dialog .lt-preds .pick", has_text="実装").locator("input").check()
    page.locator(".dialog .lt-succs .pick", has_text="検証").locator("input").check()
    page.click(".dialog .btn.primary")
    page.wait_for_selector("table.tasks .local-badge")
    # 依存の順（実装の後・検証の前）に並び、固有の印が付く
    assert page.locator("table.tasks tbody tr td.t-name").all_inner_texts() == ["設計", "実装", "追加修正固有", "検証"]
    # 同じワークフローの他のジョブには無い
    select(page, ids["j2"])
    # 切り替えた直後はジョブ1の表が残っているので、読み直して置き換わるのを待つ
    page.wait_for_function("document.querySelectorAll('table.tasks tbody tr').length === 3")
    assert page.locator("table.tasks .local-badge").count() == 0

    # 編集（名前を変える）
    select(page, ids["j1"])
    task_row(page, "追加修正").locator(".local-edit").click()
    page.wait_for_selector(".dialog h2:has-text('固有タスクを編集')")
    assert page.input_value(".dialog .lt-days") == "4"
    page.fill(".dialog .lt-name", "追加修正2")
    page.click(".dialog .btn.primary")
    page.wait_for_selector("table.tasks td.t-name:has-text('追加修正2')")
    undo(page)
    page.wait_for_selector("table.tasks td.t-name:has-text('追加修正固有')")

    # 削除
    task_row(page, "追加修正").locator(".local-delete").click()
    page.wait_for_selector(".dialog h2:has-text('削除の確認')")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('table.tasks .local-badge').length === 0")
    deps = on_db(app, lambda db: db.list_task_dependencies(ids["wa"]))
    assert {(d["predecessor_task_id"], d["successor_task_id"]) for d in deps} >= {(ids["a2"], ids["a3"])}
