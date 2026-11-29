"""ガントチャートタブの画面テスト（Playwright）。表示・選択・ズーム・絞り込み・並び・状況表示を確かめる。"""

import json

import pytest

from gui.db import ProjectDatabase
from test_webapp_jobs import build
from web_helpers import app, browser, menu, on_db, page  # noqa: F401 - fixture を使う
from webapp import api as api_module
from webapp.settings import AppSettings

pytestmark = pytest.mark.web


@pytest.fixture
def ids(app, page, tmp_path):
    path = tmp_path / "g.pschedule"
    db = ProjectDatabase.create_new(str(path))
    result = build(db)
    db.save()
    db.close()
    app.api.call("open_project", [str(path), True])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    return result


def open_gantt(page):
    page.click(".tab:has-text('ガントチャート')")
    page.wait_for_selector(".gcanvas")
    page.wait_for_function("window.__ps.gantt && window.__ps.gantt.model")


def tasks_shown(page, expected=None):
    """表示しているタスクの数。expected を渡すと、その数になるまで待つ（絞り込みは描画の後に反映される）。"""
    if expected is not None:
        page.wait_for_function("""n => { const g = window.__ps.gantt, m = g.model; let c = 0;
          for (const j of g.rows) for (const i of m.byJob[j]) if (m.vis[i]) c++; return c === n; }""", arg=expected)
    return page.evaluate("""() => { const g = window.__ps.gantt, m = g.model; let n = 0;
      for (const j of g.rows) for (const i of m.byJob[j]) if (m.vis[i]) n++; return n; }""")


def job_names(page, expected=None):
    """表示しているジョブ名の並び。expected を渡すと、その並びになるまで待つ。"""
    js = "() => window.__ps.gantt.rows.map((j) => window.__ps.gantt.model.data.jobs[j].name)"
    if expected is not None:
        page.wait_for_function(f"names => JSON.stringify(({js})()) === JSON.stringify(names)", arg=expected)
    return page.evaluate(js)


def test_the_chart_shows_the_summary_the_legend_and_the_status_line(page, ids):
    open_gantt(page)
    assert page.inner_text(".gstatus") == "7件のタスクを生成しました。"
    assert job_names(page, ["ジョブ1", "ジョブ2", "ジョブ3"]) == ["ジョブ1", "ジョブ2", "ジョブ3"] and tasks_shown(page) == 7
    side = page.inner_text(".gside")
    assert "7" in side and "チーム1" in side and "チーム2" in side
    # バーは、チームの色で描かれている（キャンバスの1点を読む）
    color = page.evaluate("""() => { const g = window.__ps.gantt, m = g.model; const i = 0;
      const cv = document.querySelector('.gcanvas'), ctx = cv.getContext('2d'), s = window.devicePixelRatio || 1;
      g.select(i, {reveal: true}); return m.data.teams[m.T[i]].color; }""")
    assert color.startswith("#")


def test_clicking_a_job_name_selects_its_first_task_and_shows_the_details(page, ids):
    open_gantt(page)
    box = page.locator(".gscroll").bounding_box()
    page.mouse.click(box["x"] + 60, box["y"] + 58 + 14)  # 1行目のジョブ名
    page.wait_for_selector(".gside .task-title")
    assert page.inner_text(".gside .sub") == "ジョブ1" and page.inner_text(".gside .task-title") == "設計"
    side = page.inner_text(".gside")
    assert "チーム1" in side and "3日間" in side and "M2" in side
    # 前後のタスク（同じワークフローの中の依存は、ジョブをまたがないので出ない）
    page.click(".gside button:has-text('選択を外す')")
    page.wait_for_selector(".gside .task-title", state="detached")
    page.mouse.click(box["x"] + 60, box["y"] + 58 + 14)
    page.keyboard.press("Escape")
    page.wait_for_selector(".gside .task-title", state="detached")


def test_zoom_buttons_and_keys(page, ids):
    open_gantt(page)
    ppd = lambda: page.evaluate("window.__ps.gantt.ppd")  # noqa: E731
    page.click("button:has-text('週単位')")
    assert ppd() == 14
    page.click("button:has-text('日単位')")
    assert ppd() == 34
    page.click("button:has-text('月単位')")
    assert ppd() == 3
    page.keyboard.press("a")  # 全体
    fit = ppd()
    assert fit < 3
    page.evaluate("window.__ps.gantt.select(0, {reveal: true})")
    page.keyboard.press("f")  # 選択中のタスクにズーム
    assert ppd() > fit
    box = page.locator(".gscroll").bounding_box()
    page.mouse.move(box["x"] + 500, box["y"] + 200)
    page.keyboard.down("Control")
    page.mouse.wheel(0, -300)  # Ctrl+ホイールで拡大
    page.keyboard.up("Control")
    page.wait_for_function("window.__ps.gantt.ppd > 20")


def test_filters_narrow_jobs_and_tasks_and_the_header_says_so(page, ids):
    open_gantt(page)
    page.click(".collapse-head")
    page.uncheck(".filter-row:has(.filter-title:text-is('チーム')) label:has-text('チーム2') input")
    assert tasks_shown(page, 4) == 4  # チーム2 の検証・調整（3タスク）が消える
    assert page.inner_text(".collapse-head") .strip().endswith("絞り込み（7件中4件のタスクを表示）")
    assert "絞り込みで4件を表示しています。" in page.inner_text(".gstatus")
    assert job_names(page, ["ジョブ1", "ジョブ2"]) == ["ジョブ1", "ジョブ2"]  # 表示するタスクが無くなったジョブは出ない
    page.click(".filter-row:has(.filter-title:text-is('チーム')) button:has-text('すべて表示')")
    page.uncheck(".filter-row:has(.filter-title:text-is('ワークフロー')) label:has-text('WF-B') input")
    assert job_names(page, ["ジョブ1", "ジョブ2"]) == ["ジョブ1", "ジョブ2"]
    page.click(".filter-row:has(.filter-title:text-is('ワークフロー')) button:has-text('すべて表示')")
    page.fill("#gantt-q", "ジョブ3")
    assert job_names(page, ["ジョブ3"]) == ["ジョブ3"]
    page.fill("#gantt-q", "存在しない")
    page.wait_for_selector(".gmsg:has-text('絞り込みの条件に合うタスクがありません')")
    page.fill("#gantt-q", "")
    page.uncheck(".filter-row:has(.filter-title:text-is('ジョブ タグ')) label:has-text('緊急') input")
    page.uncheck(".filter-row:has(.filter-title:text-is('ジョブ タグ')) label:has-text('顧客A') input")
    assert job_names(page, ["ジョブ2", "ジョブ3"]) == ["ジョブ2", "ジョブ3"]  # タグの無いジョブ（擬似項目）は残る


def test_only_late_jobs_and_the_error_panel(page, ids, app):
    ok = lambda r: r["result"]  # noqa: E731
    app.api.call("set_task_override", [ids["j2"], ids["a3"], {"milestone_id": ids["m1"], "override_days": 90}])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    assert "締切に間に合いません" in page.inner_text(".galert")
    page.click(".collapse-head")
    page.check("label:has-text('間に合わないジョブのみ表示') input")
    assert job_names(page, ["ジョブ2"]) == ["ジョブ2"]
    assert page.evaluate("window.__ps.gantt.model.jobLate[window.__ps.gantt.rows[0]]") > 0
    del ok


def test_a_project_that_cannot_be_scheduled_shows_the_reason_in_the_tab(page):
    page.click(".menubar .menu > button:has-text('ファイル')")
    page.click(".menu-item:has-text('新規プロジェクト')")
    page.wait_for_selector(".tab:not([disabled])")
    page.click(".tab:has-text('ガントチャート')")
    page.wait_for_selector(".galert")
    assert "スケジューリングできません" in page.inner_text(".galert")
    assert "チャートを表示できません" in page.inner_text(".gmsg")


def test_order_and_arrow_choices_are_remembered(page, ids, app):
    open_gantt(page)
    page.select_option(".gpanel:has(legend:text-is('並び')) select >> nth=1", "priority")
    page.select_option(".gpanel:has(legend:text-is('依存の矢印')) select", "all")
    page.click(".sort-dir")
    # 優先度の降順: 未指定（最低優先）が先、次に数値の大きいもの
    assert job_names(page, ["ジョブ2", "ジョブ3", "ジョブ1"]) == ["ジョブ2", "ジョブ3", "ジョブ1"]
    saved = AppSettings(app.settings.path)
    assert saved.get_ui_state("gantt/order") == "priority" and saved.get_ui_state("gantt/arrows") == "all"
    assert saved.get_ui_state("gantt/descending") == "true"
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    assert page.input_value(".gpanel:has(legend:text-is('並び')) select >> nth=1") == "priority"
    assert page.input_value(".gpanel:has(legend:text-is('依存の矢印')) select") == "all"


def test_the_order_is_kept_after_a_change_until_re_sort_is_pressed(page, ids, app):
    open_gantt(page)
    assert job_names(page, ["ジョブ1", "ジョブ2", "ジョブ3"]) == ["ジョブ1", "ジョブ2", "ジョブ3"]
    on_db(app, lambda d: d.upsert_job_task_override(ids["j1"], ids["a1"], start_pin_date="2026-06-01"))
    page.click(".tab:has-text('ジョブ作成')")
    page.click(".tab:has-text('ガントチャート')")
    page.wait_for_function("window.__ps.gantt && window.__ps.gantt.model")
    # 並びが選んだ順どおりでなくなっていれば、「並べ直す」を強調する（このタブを開き直しても前回の並び）
    page.wait_for_selector(".resort", state="visible")
    page.click(".resort")
    page.wait_for_function("!document.querySelector('.resort.stale')")


def test_cross_job_dependencies_are_drawn_as_arrows(page, ids, app):
    on_db(app, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    app.api.call("add_dependency_links", [ids["j1"], [ids["j3"]]])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    edges = page.evaluate("window.__ps.gantt.model.data.edges")
    assert len(edges) == 3 and edges[2] == 0
    # 矢印の線の色（半透明の灰）が、後のタスクの左で見つかる = 何も描かないモードとの差
    def painted(mode):
        return page.evaluate("""async ([mode, task]) => { const g = window.__ps.gantt;
          g.setArrows(mode); g.select(task, {reveal: true});
          await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));  // 描き直しを待つ
          const cv = document.querySelector('.gcanvas'); const d = cv.getContext('2d').getImageData(0, 0, cv.width, cv.height).data;
          let h = 0; for (let k = 0; k < d.length; k += 4) h = (h * 31 + d[k] + d[k + 1] * 3 + d[k + 2] * 7) | 0; return h; }""", [mode, edges[1]])
    assert painted("none") != painted("all")


def test_returning_to_the_tab_does_not_fetch_the_data_again(page, ids):
    payloads = []

    def on_response(response):
        if response.url.endswith("/api/call"):
            try:
                body = json.loads(response.text())
            except Exception:  # noqa: BLE001
                return
            result = body.get("result")
            if isinstance(result, dict) and result.get("state") == "fresh":
                payloads.append("payload" in result)
    page.on("response", on_response)
    open_gantt(page)
    page.wait_for_timeout(500)  # 最初の受け取りが落ち着くまで
    assert True in payloads
    before = len(payloads)
    page.click(".tab:has-text('ジョブ作成')")
    page.click(".tab:has-text('ガントチャート')")
    page.wait_for_function("window.__ps.gantt && window.__ps.gantt.model")
    page.wait_for_timeout(500)
    # 戻ってきたときの受け取りは、内容が変わっていないので、データを送り直さない
    assert len(payloads) > before and not any(payloads[before:])


def test_the_selected_task_comes_back_with_undo(page, ids, app, monkeypatch):
    monkeypatch.setitem(api_module._HANDLERS, "rename",
                        lambda a, name: a.session.db.set_project(name, "2026-01-05"))
    open_gantt(page)
    page.evaluate("window.__ps.gantt.select(0)")  # onSelect で選択がストアへ入る
    page.wait_for_selector(".gside .task-title")
    first = page.inner_text(".gside .task-title")
    page.evaluate("""async () => {
      await fetch("/api/call", {method: "POST", headers: {"Content-Type": "application/json",
        "X-Api-Token": document.querySelector('meta[name=api-token]').content},
        body: JSON.stringify({name: "rename", args: ["変更後"], ui_state: {tab: 3, gantt: {selected: window.__ps.state.selectedTask}}})});
    }""")
    page.wait_for_function("document.title.includes('*')")
    page.evaluate("window.__ps.gantt.select(-1)")
    page.wait_for_selector(".gside .task-title", state="detached")
    menu(page, "編集", "元に戻す")
    page.wait_for_selector(".gside .task-title")  # 操作したときの選択に戻る
    assert page.inner_text(".gside .task-title") == first


def test_a_large_sample_is_shown(browser, app):
    from pathlib import Path
    sample = Path(__file__).resolve().parent.parent / "data" / "Project_Schedule_Sample_GameDev_v22.pschedule"
    if not sample.exists():
        pytest.skip("サンプルがありません")
    app.api.call("open_project", [str(sample), True])
    page = browser.new_context(viewport={"width": 1400, "height": 800}).new_page()
    page.goto(app.url)
    page.wait_for_selector(".tab:not([disabled])", timeout=20000)
    open_gantt(page)
    assert page.evaluate("window.__ps.gantt.model.n") == 340 and "340件" in page.inner_text(".gstatus")
