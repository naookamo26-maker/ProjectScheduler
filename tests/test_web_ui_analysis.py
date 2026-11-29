"""プロジェクト分析タブの画面テスト（Playwright）。KPI・サブタブ・表・グラフ・Undo での表示状態の復元を確かめる。"""

import pytest

from test_web_ui_gantt import ids  # noqa: F401 - fixture を使う
from web_helpers import app, browser, menu, on_db, page  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.web


def open_analysis(page):
    page.click(".tab:has-text('プロジェクト分析')")
    page.wait_for_selector(".kpi-row")


def test_the_kpi_tiles_show_the_scale_the_period_and_the_status(page, ids):
    open_analysis(page)
    tiles = page.locator(".kpi-tile")
    assert tiles.count() == 6
    text = page.inner_text(".kpi-row")
    assert "3 ジョブ" in text and "7 タスク" in text and "計画期間" in text and "開始固定日の違反" in text
    assert page.inner_text(".astatus") == "ガントチャートタブの計算結果を集計しています。"
    assert page.locator(".kpi-value.alert").count() == 0  # 間に合わないタスク・固定日の違反が無ければ赤くしない


def test_the_milestone_table_follows_the_breakdown_and_the_chosen_target(page, ids):
    open_analysis(page)
    assert page.locator(".atable tbody tr").count() == 2 and "M1" in page.inner_text(".atable")
    all_tasks = sum(int(r) for r in page.locator(".atable tbody tr td:nth-child(8)").all_inner_texts())
    total = "() => [...document.querySelectorAll('.atable tbody tr td:nth-child(8)')].reduce((s, e) => s + +e.innerText, 0)"
    page.click("button:has-text('チーム別')")
    page.wait_for_selector("select.dimension")
    page.select_option("select.dimension", index=1)
    page.wait_for_function(f"({total})() < {all_tasks}")  # 選んだチームのタスクだけになる
    page.click("button:has-text('全体')")
    page.wait_for_function(f"({total})() === {all_tasks}")


def test_the_team_summary_switches_the_chart_with_the_selected_row(page, ids):
    open_analysis(page)
    page.click(".asubtab:has-text('チーム')")
    page.wait_for_selector(".achart-plot")
    assert page.locator(".atable tbody tr").count() == 3 and "全チーム" in page.inner_text(".atable tbody tr:first-child")
    assert "積み上げ" in page.inner_text(".achart-title") and page.locator(".alegend span").count() == 2
    assert page.locator(".aband").count() >= 1 and page.locator(".apeak").count() == 1
    page.click(".atable tbody tr:nth-child(2)")
    page.wait_for_function("document.querySelector('.achart-title').innerText.includes('設定上限')")
    assert page.locator(".alegend").count() == 0 and page.locator(".aband").count() == 0
    # グラフの上にマウスを置くと、その週の値が出る
    box = page.locator(".achart-plot").bounding_box()
    page.mouse.move(box["x"] + 60, box["y"] + 100)
    page.wait_for_selector(".achart-tip")
    assert "同時" in page.inner_text(".achart-tip")


def test_the_workflow_summary_changes_the_granularity(page, ids):
    open_analysis(page)
    page.click(".asubtab:has-text('ワークフロー')")
    page.wait_for_selector(".achart-plot")
    count = lambda: page.evaluate("document.querySelectorAll('.achart-plot .aband').length")  # noqa: E731
    assert count() >= 1
    page.click("button:has-text('日次')")
    page.wait_for_function("document.querySelector('button[aria-pressed=true]').innerText.includes('日次')")
    assert page.locator(".atable tbody tr").count() == 3
    page.click(".atable tbody tr:nth-child(2)")
    page.wait_for_function("document.querySelector('.achart-title').innerText.includes('稼働タスク件数の推移')")
    assert page.locator(".aband").count() == 0 and page.locator(".alegend").count() == 0


def test_undo_restores_the_subtab_the_granularity_and_the_selected_row(page, ids):
    open_analysis(page)
    page.click(".asubtab:has-text('ワークフロー')")
    page.click("button:has-text('日次')")
    page.click(".atable tbody tr:nth-child(2)")
    page.wait_for_function("window.__ps.state.analysis.workflowRow !== null")
    # 編集（Undo の記録には、そのときの表示状態が添えられる）
    page.evaluate("import('/js/bridge.js').then((b) => b.call('set_distribution_ratio', [0.5]))")
    page.wait_for_function("document.title.includes('*')")
    page.click(".asubtab:has-text('チーム')")
    page.click("button:has-text('全体')") if page.locator("button:has-text('全体')").count() else None
    page.keyboard.press("Control+z")
    page.wait_for_function("window.__ps.state.analysis.section === 2 && window.__ps.state.analysis.granularity === 'day'")
    assert page.evaluate("window.__ps.state.analysis.workflowRow") is not None
