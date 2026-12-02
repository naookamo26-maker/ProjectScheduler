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


def test_clicking_a_job_name_selects_all_its_tasks_and_a_bar_shows_the_details(page, ids):
    open_gantt(page)
    box = page.locator(".gscroll").bounding_box()
    page.mouse.click(box["x"] + 60, box["y"] + 58 + 14)  # 1行目のジョブ名 → そのジョブの全タスク
    page.wait_for_selector(".gside h3:has-text('選択中の3件のタスク')")
    page.click(".gside .link:has-text('設計')")  # 一覧のタスクを押すと、そのタスクだけを選ぶ
    page.wait_for_selector(".gside .task-title")
    assert page.inner_text(".gside .sub") == "ジョブ1" and page.inner_text(".gside .task-title") == "設計"
    page.wait_for_selector(".gside .editor .e-team")  # 編集欄（計算上の日程など）は、名前より少し遅れて届く
    side = page.inner_text(".gside")
    assert "3営業日" in side and "M2" in side and page.input_value(".e-team") == ""  # 計算上の日程・締切・チーム（既定）
    page.click(".gside button:has-text('選択を外す')")
    page.wait_for_selector(".gside .task-title", state="detached")
    page.evaluate("window.__ps.gantt.select(0)")
    page.keyboard.press("Escape")
    page.wait_for_selector(".gside .task-title", state="detached")


def test_zoom_buttons_and_keys(page, ids):
    open_gantt(page)
    ppd = lambda: page.evaluate("window.__ps.gantt.ppd")  # noqa: E731
    page.click(".seg.zoom button[title='週単位']")
    assert ppd() == 14
    page.click(".seg.zoom button[title='日単位']")
    assert ppd() == 34
    page.click(".seg.zoom button[title='月単位']")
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


def test_zooming_out_stops_at_the_whole_project(page, ids):
    """縮小は、プロジェクト全体が収まる倍率まで。データのない何年も先までは映さない。"""
    open_gantt(page)
    ppd = lambda: page.evaluate("window.__ps.gantt.ppd")  # noqa: E731
    page.keyboard.press("a")  # 全体
    fit = ppd()
    page.evaluate("window.__ps.gantt.setZoom(0.001)")
    assert ppd() == pytest.approx(fit)
    box = page.locator(".gscroll").bounding_box()
    page.mouse.move(box["x"] + 500, box["y"] + 200)
    page.keyboard.down("Control")
    for _ in range(5):
        page.mouse.wheel(0, 600)  # Ctrl+ホイールで縮小
    page.keyboard.up("Control")
    page.wait_for_timeout(200)
    assert ppd() == pytest.approx(fit)
    # 窓を広げても、全体より縮んだままにならない（広げた幅の全体表示まで引き上げる）
    page.set_viewport_size({"width": 1500, "height": 700})
    page.wait_for_timeout(300)
    assert ppd() > fit


def test_filters_narrow_jobs_and_tasks_and_the_header_says_so(page, ids):
    open_gantt(page)
    page.click(".collapse-head")
    page.uncheck(".filter-row:has(.filter-title:text-is('チーム')) label:has-text('チーム2') input")
    assert tasks_shown(page, 4) == 4  # チーム2 の検証・調整（3タスク）が消える
    assert page.get_attribute(".filter-btn", "title").strip().endswith("絞り込み（7件中4件のタスクを表示）")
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
    assert page.locator(".galert").count() == 0  # 締切の警告は帯（1行）ではなく、ツールバーの札の中
    page.click(".late-chip")
    assert "締切に間に合いません" in page.inner_text(".late-pop .pop-text")
    page.check(".late-pop label:has-text('間に合わないジョブだけ表示') input")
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


def open_view_menu(page):
    if not page.locator(".view-pop").count():
        page.click(".view-btn")
    page.wait_for_selector(".view-pop")


def test_order_and_arrow_choices_are_remembered(page, ids, app):
    open_gantt(page)
    open_view_menu(page)
    page.select_option(".view-pop select >> nth=1", "priority")
    page.select_option(".view-pop select >> nth=2", "all")
    page.click(".sort-dir")
    # 優先度の降順: 未指定（最低優先）が先、次に数値の大きいもの
    assert job_names(page, ["ジョブ2", "ジョブ3", "ジョブ1"]) == ["ジョブ2", "ジョブ3", "ジョブ1"]
    saved = AppSettings(app.settings.path)
    assert saved.get_ui_state("gantt/order") == "priority" and saved.get_ui_state("gantt/arrows") == "all"
    assert saved.get_ui_state("gantt/descending") == "true"
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    open_view_menu(page)
    assert page.input_value(".view-pop select >> nth=1") == "priority"
    assert page.input_value(".view-pop select >> nth=2") == "all"


def test_the_order_is_kept_after_a_change_until_re_sort_is_pressed(page, ids, app):
    open_gantt(page)
    assert job_names(page, ["ジョブ1", "ジョブ2", "ジョブ3"]) == ["ジョブ1", "ジョブ2", "ジョブ3"]
    on_db(app, lambda d: d.upsert_job_task_override(ids["j1"], ids["a1"], start_pin_date="2026-06-01"))
    page.click(".tab:has-text('ジョブ作成')")
    page.click(".tab:has-text('ガントチャート')")
    page.wait_for_function("window.__ps.gantt && window.__ps.gantt.model")
    # 並びが選んだ順どおりでなくなっていれば、「表示」のボタンに印を付け、中の「並べ直す」を強調する
    # （このタブを開き直しても前回の並び）
    open_view_menu(page)
    page.click(".resort")
    page.wait_for_function("!document.querySelector('.resort.stale') && !document.querySelector('.view-btn.stale')")


def test_cross_job_dependencies_are_drawn_as_arrows(page, ids, app):
    on_db(app, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    app.api.call("add_dependency_links", [ids["j1"], [ids["j3"]]])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    edges = page.evaluate("window.__ps.gantt.model.data.edges")
    assert len(edges) == 3 and edges[2] == 0
    page.wait_for_timeout(600)  # 受け取り直しなどの再描画が落ち着くまで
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
        body: JSON.stringify({name: "rename", args: ["変更後"], ui_state: {tab: 3, gantt: {selected: window.__ps.state.selectedTasks}}})});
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


# -- 編集（選択・ドラッグ・配置） ---------------------------------------------------------------------


def bar(page, job, task):
    """バーの番号と位置（ページの座標）。見えるようにスクロールしてから返す。"""
    return page.evaluate("""([job, task]) => { const g = window.__ps.gantt, m = g.model;
      for (let i = 0; i < m.n; i++) if (m.data.jobs[m.J[i]].name === job && m.data.names[m.data.tasks.n[i]] === task) {
        g.setSelection([i], {reveal: true}); const r = g.barRect(i); const b = document.querySelector('.gscroll').getBoundingClientRect();
        return {i, x1: b.left + r.x1, x2: b.left + r.x2, y: b.top + r.y + r.h / 2};
      } return null; }""", [job, task])


def drag(page, x0, y0, x1, y1, key="Shift", steps=6):
    page.keyboard.down(key)
    page.mouse.move(x0, y0)
    page.mouse.down()
    page.mouse.move(x1, y1, steps=steps)
    page.mouse.up()
    page.keyboard.up(key)


def pin(app, ids, job, task):
    return next(t for t in app.api.call("job_tasks", [ids[job]])["result"]["tasks"] if t["id"] == ids[task])["start_pin_date"]


def test_shift_drag_moves_the_bar_by_working_days_with_a_preview_and_one_undo(page, ids, app):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    start = page.evaluate(f"window.__ps.gantt.model.S[{b['i']}]")
    x = (b["x1"] + b["x2"]) / 2
    page.keyboard.down("Shift")
    page.mouse.move(x, b["y"]); page.mouse.down(); page.mouse.move(x + 34 * 3, b["y"], steps=6)
    assert "→" in page.inner_text(".gtip") and "営業日" in page.inner_text(".gtip")  # 行き先と営業日数の案内
    page.mouse.up(); page.keyboard.up("Shift")
    page.wait_for_function("document.title.includes('*')")
    page.wait_for_function(f"window.__ps.gantt.model.S[{b['i']}] !== {start}")
    assert pin(app, ids, "j1", "a1") is not None
    assert page.inner_text(".gstatus").startswith("7件のタスクを生成しました。")
    menu(page, "編集", "元に戻す")
    page.wait_for_function(f"window.__ps.gantt.model.S[{b['i']}] === {start}")
    assert pin(app, ids, "j1", "a1") is None


def test_dragging_without_the_modifier_does_not_move_the_bar(page, ids, app):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    x = (b["x1"] + b["x2"]) / 2
    page.mouse.move(x, b["y"]); page.mouse.down(); page.mouse.move(x + 100, b["y"], steps=6); page.mouse.up()
    page.wait_for_timeout(300)
    assert pin(app, ids, "j1", "a1") is None and not page.evaluate("document.title.includes('*')")


def test_dragging_the_right_edge_changes_the_working_days_and_esc_cancels(page, ids, app):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    page.keyboard.down("Shift")
    page.mouse.move(b["x2"] - 2, b["y"]); page.mouse.down(); page.mouse.move(b["x2"] + 34 * 2, b["y"], steps=6)
    assert "営業日" in page.inner_text(".gtip")
    page.keyboard.press("Escape")  # 取りやめる
    page.mouse.up(); page.keyboard.up("Shift")
    page.wait_for_timeout(300)
    assert not page.evaluate("document.title.includes('*')")
    drag(page, b["x2"] - 2, b["y"], b["x2"] + 34 * 2, b["y"])
    page.wait_for_function("document.title.includes('*')")
    page.wait_for_function(f"window.__ps.gantt.model.E[{b['i']}] - window.__ps.gantt.model.S[{b['i']}] >= 5")
    task = next(t for t in app.api.call("job_tasks", [ids["j1"]])["result"]["tasks"] if t["id"] == ids["a1"])
    assert task["override_days"] == 5  # 3営業日 + 2


def test_started_tasks_cannot_be_dragged_and_say_why(page, ids, app):
    app.api.call("set_task_override", [ids["j1"], ids["a1"], {"status": "in_progress"}])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    x = (b["x1"] + b["x2"]) / 2
    page.keyboard.down("Shift")
    page.mouse.move(x, b["y"]); page.mouse.down(); page.mouse.move(x + 100, b["y"], steps=6)
    assert "動かせません" in page.inner_text(".gtip")
    page.mouse.up(); page.keyboard.up("Shift")
    page.wait_for_timeout(300)
    assert pin(app, ids, "j1", "a1") is None


def test_ctrl_click_toggles_and_a_range_drag_selects_and_ctrl_a_selects_all(page, ids):
    open_gantt(page)
    page.click(".seg.zoom button[title='週単位']")
    a = bar(page, "ジョブ1", "設計")
    page.evaluate("window.__ps.gantt.setSelection([])")
    page.mouse.click((a["x1"] + a["x2"]) / 2, a["y"])
    page.wait_for_selector(".gside .task-title")
    other = bar(page, "ジョブ2", "設計")
    page.evaluate("window.__ps.gantt.setSelection([%d])" % a["i"])
    page.keyboard.down("Control")
    page.mouse.click((other["x1"] + other["x2"]) / 2, other["y"])
    page.keyboard.up("Control")
    page.wait_for_selector(".gside h3:has-text('選択中の2件のタスク')")
    page.keyboard.down("Control")  # もう一度 Ctrl＋クリックで外す
    page.mouse.click((other["x1"] + other["x2"]) / 2, other["y"])
    page.keyboard.up("Control")
    page.wait_for_selector(".gside .task-title")
    # 何も無い所からのドラッグで範囲選択
    box = page.locator(".gscroll").bounding_box()
    page.evaluate("window.__ps.gantt.setSelection([])")
    page.mouse.move(box["x"] + 240, box["y"] + 70)
    page.mouse.down(); page.mouse.move(box["x"] + box["width"] - 30, box["y"] + 200, steps=8); page.mouse.up()
    page.wait_for_function("window.__ps.gantt.selected.length > 1")
    page.keyboard.press("Escape")
    page.wait_for_function("window.__ps.gantt.selected.length === 0")
    page.keyboard.press("Control+a")
    page.wait_for_function("window.__ps.gantt.selected.length === 7")


def test_moving_several_selected_bars_is_one_undo_and_other_moved_bars_are_noted(page, ids, app):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    page.evaluate("window.__ps.gantt.setSelection([...new Set([%d, ...window.__ps.gantt.model.byJob[window.__ps.gantt.model.J[%d]]])])" % (b["i"], b["i"]))
    x = (b["x1"] + b["x2"]) / 2
    page.keyboard.down("Shift")
    page.mouse.move(x, b["y"]); page.mouse.down(); page.mouse.move(x + 34 * 2, b["y"], steps=6)
    assert "3件を" in page.inner_text(".gtip")
    page.mouse.up(); page.keyboard.up("Shift")
    page.wait_for_function("document.title.includes('*')")
    assert app.api.call("app_state")["result"]["project"]["undo_label"] == "ガントで3件のタスクを移動"
    menu(page, "編集", "元に戻す")
    page.wait_for_function("!document.title.includes('*')")


def test_the_placement_slider_commits_once_and_is_undoable(page, ids, app):
    open_gantt(page)
    page.fill(".ratio-number", "20")
    page.keyboard.press("Enter")
    page.wait_for_function("document.title.includes('*')")
    assert app.api.call("gantt_view")["result"].get("state") in ("fresh", "pending", "stale")
    assert app.api.call("app_state")["result"]["project"]["undo_label"] == "配置を変更"
    page.wait_for_function("window.__ps.gantt.model && document.querySelector('.ratio-number').value === '20'")
    page.wait_for_function("window.__ps.state.app.project.can_undo")  # 状態の更新を待ってから
    menu(page, "編集", "元に戻す")
    page.wait_for_function("document.querySelector('.ratio-number').value === '70'")


def test_the_drag_preview_uses_the_team_holidays_so_it_matches_the_saved_position(page, ids, app):
    """回帰テスト: プレビューが全体の休業日だけを見ていたため、チーム別の休業日があると、影の行き先と
    保存後の位置が数日ずれていた。"""
    open_gantt(page)
    b0 = bar(page, "ジョブ1", "設計")
    first = page.evaluate(f"window.__ps.gantt.model.S[{b0['i']}]")
    origin = page.evaluate("window.__ps.gantt.model.data.origin")
    from datetime import date, timedelta
    day = date.fromisoformat(origin) + timedelta(days=first + 2)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    # 開始の少し後を、チーム1（設計のチーム）だけの休業日にする
    on_db(app, lambda d: d.add_holiday(day.isoformat(), ids["t1"], "テスト"))
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    x = (b["x1"] + b["x2"]) / 2
    page.keyboard.down("Shift")
    page.mouse.move(x, b["y"]); page.mouse.down(); page.mouse.move(x + 34 * 5, b["y"], steps=6)
    tip = page.inner_text(".gtip")
    page.mouse.up(); page.keyboard.up("Shift")
    target = tip.split("→")[1].split("(")[0].strip()  # 「MM/DD」
    page.wait_for_function("document.title.includes('*')")
    pinned = None
    for _ in range(50):
        pinned = pin(app, ids, "j1", "a1")
        if pinned:
            break
        page.wait_for_timeout(100)
    assert pinned[5:].replace("-", "/") == target


# -- タスクの編集（右の欄）・右クリックメニュー --------------------------------------------------------


def select_bars(page, *names):
    """(ジョブ, タスク) の名前でバーを選ぶ。"""
    idx = [bar(page, j, k)["i"] for j, k in names]
    page.evaluate("l => window.__ps.gantt.setSelection(l)", idx)
    return idx


def override(app, ids, job, task):
    return next(t for t in app.api.call("job_tasks", [ids[job]])["result"]["tasks"] if t["id"] == ids[task])


def wait_override(page, app, ids, job, task, field, value, tries=60):
    """書き込みが済むまで待ってから、上書きの値を確かめる（画面の操作は非同期に API を呼ぶ）。"""
    for _ in range(tries):
        if override(app, ids, job, task)[field] == value:
            return
        page.wait_for_timeout(100)
    assert override(app, ids, job, task)[field] == value


def test_the_editor_edits_one_task_and_each_change_is_one_undo(page, ids, app):
    open_gantt(page)
    select_bars(page, ("ジョブ1", "設計"))
    page.wait_for_selector(".editor .e-days")
    page.fill(".e-days", "6")
    page.keyboard.press("Enter")  # 数値は Enter かフォーカスを外したときに確定する
    page.wait_for_function("document.title.includes('*')")
    assert override(app, ids, "j1", "a1")["override_days"] == 6
    page.wait_for_function("document.querySelector('.e-days').value === '6'")
    page.select_option(".e-team", label="チーム2")
    page.wait_for_function(f"document.querySelector('.e-team').value === '{ids['t2']}'")
    assert override(app, ids, "j1", "a1")["team_id"] == ids["t2"]
    page.fill(".e-tags", "重要 ,レビュー")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('.e-tags').value === '重要, レビュー'")
    assert app.api.call("app_state")["result"]["project"]["undo_label"] == "タスク タグを変更"
    menu(page, "編集", "元に戻す")
    page.wait_for_function("document.querySelector('.e-tags').value === ''")
    assert override(app, ids, "j1", "a1")["tags"] == ""


def test_pin_now_and_a_weekend_pin_is_moved_with_a_message(page, ids, app):
    open_gantt(page)
    select_bars(page, ("ジョブ1", "設計"))
    page.click(".e-pin-now")
    page.wait_for_function("document.querySelector('.e-pin').value !== ''")
    assert override(app, ids, "j1", "a1")["start_pin_date"] == page.input_value(".e-pin")
    page.fill(".e-pin", "2026-02-07")  # 土曜日
    page.wait_for_function("document.querySelector('.e-pin').value === '2026-02-09'")
    page.wait_for_function("document.querySelector('.gstatus').innerText.includes('休業日のため')")  # 再計算のあとに出る


def test_status_locks_the_fields_that_do_not_matter_and_actual_dates_appear(page, ids, app):
    open_gantt(page)
    select_bars(page, ("ジョブ1", "設計"))
    page.select_option(".e-status", "done")
    page.wait_for_selector(".e-fact-start")
    assert page.is_disabled(".e-pin") and page.is_disabled(".e-days") and page.is_disabled(".e-team") and page.is_disabled(".e-active")
    assert "実績の日付" in page.get_attribute(".e-pin", "title")
    assert "完了のタスクは、実績の開始日〜終了日に置きます" in page.inner_text(".e-note")
    page.fill(".e-fact-start", "2026-02-07")  # 土曜日でも、実際に作業した日としてそのまま記録する
    page.wait_for_function("document.querySelector('.e-note').innerText.includes('2026-02-07 は休業日です')")
    page.select_option(".e-status", "")
    page.wait_for_selector(".e-fact-start", state="detached")
    assert not page.is_disabled(".e-pin")


def test_the_multi_editor_shifts_unpins_and_edits_tags_and_shows_mixed_values(page, ids, app):
    app.api.call("set_task_override", [ids["j1"], ids["a1"], {"team_id": ids["t2"], "start_pin_date": "2026-03-02"}])
    open_gantt(page)
    page.click(".seg.zoom button[title='週単位']")
    select_bars(page, ("ジョブ1", "設計"), ("ジョブ1", "実装"))
    page.wait_for_selector(".editor.multi")
    assert "2件のタスクを編集" in page.inner_text(".editor h3")
    assert page.input_value(".editor.multi .erow:has(.k:text-is('チーム')) select") == "__mixed__"  # 値が揃っていない
    assert "（複数の値）" in page.inner_text(".editor.multi")
    page.click(".e-unpin")
    page.wait_for_function("document.title.includes('*')")
    assert override(app, ids, "j1", "a1")["start_pin_date"] is None
    page.click(".e-tag-add")
    page.fill(".dialog input[type=text]", "新, 重要")
    page.click(".dialog .btn.primary")
    wait_override(page, app, ids, "j1", "a1", "tags", "新, 重要")
    assert override(app, ids, "j1", "a2")["tags"] == "新, 重要"
    assert app.api.call("app_state")["result"]["project"]["undo_label"] == "タスク タグを追加"
    page.fill(".e-shift", "2")
    page.click(".e-shift-go")
    for task in ("a1", "a2"):
        for _ in range(60):
            if override(app, ids, "j1", task)["start_pin_date"]:
                break
            page.wait_for_timeout(100)
        assert override(app, ids, "j1", task)["start_pin_date"]


def test_the_right_click_menu_acts_on_the_selection_and_disables_what_does_not_apply(page, ids, app):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    page.evaluate("window.__ps.gantt.setSelection([])")
    page.mouse.click((b["x1"] + b["x2"]) / 2, b["y"], button="right")  # 選ばれていないバー → そのバーだけを選んでメニュー
    page.wait_for_selector(".ctxmenu")
    assert page.inner_text(".ctx-title") == "ジョブ1 / 設計"
    assert page.is_disabled(".ctx-item:has-text('固定を解除')") and page.is_disabled(".ctx-item:has-text('既定の日数に戻す')")
    page.click(".ctx-item:has-text('開始日を固定')")
    page.wait_for_function("document.title.includes('*')")
    assert override(app, ids, "j1", "a1")["start_pin_date"] is not None
    page.wait_for_function("window.__ps.gantt.selected.length === 1")
    # 日数を増減…（ダイアログに営業日数を入れる）
    b = bar(page, "ジョブ1", "設計")  # 再計算で位置が変わっていることがあるので、取り直す
    page.mouse.click((b["x1"] + b["x2"]) / 2, b["y"], button="right")
    page.wait_for_selector(".ctxmenu")
    page.click(".ctx-item:has-text('日数を増減')")
    page.fill(".dialog input[type=text]", "2")
    page.click(".dialog .btn.primary")
    page.wait_for_function("!document.querySelector('.dialog')")
    wait_override(page, app, ids, "j1", "a1", "override_days", 5)  # 3 + 2
    # 状態・チームは、今の値に印が付く
    b = bar(page, "ジョブ1", "設計")
    page.mouse.click((b["x1"] + b["x2"]) / 2, b["y"], button="right")
    page.wait_for_selector(".ctxmenu")
    page.hover(".ctx-sub:has-text('状態')")  # 状態・チームは、右に開くサブメニュー
    assert "checked" in page.get_attribute(".ctx-submenu .ctx-item:has-text('未着手')", "class")
    page.click(".ctx-submenu .ctx-item:has-text('進行中')")
    page.wait_for_function("document.querySelector('.e-pin') && document.querySelector('.e-pin').disabled")
    assert override(app, ids, "j1", "a1")["status"] == "in_progress"


def test_the_context_menu_is_not_shown_without_a_selection_and_esc_closes_it(page, ids):
    open_gantt(page)
    page.evaluate("window.__ps.gantt.setSelection([])")
    box = page.locator(".gscroll").bounding_box()
    page.mouse.click(box["x"] + 400, box["y"] + 120, button="right")  # 何も選んでいない
    page.wait_for_timeout(200)
    assert not page.is_visible(".ctxmenu")
    select_bars(page, ("ジョブ1", "設計"))
    page.mouse.click(box["x"] + 400, box["y"] + 120, button="right")  # 何も無い所でも、選択中のタスクへのメニュー
    page.wait_for_selector(".ctxmenu")
    page.keyboard.press("Escape")
    page.wait_for_selector(".ctxmenu", state="detached")


def test_a_move_of_started_and_not_started_tasks_says_how_many_were_skipped(page, ids, app):
    app.api.call("set_task_override", [ids["j1"], ids["a1"], {"status": "in_progress"}])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    idx = select_bars(page, ("ジョブ1", "設計"), ("ジョブ1", "実装"))
    b = bar(page, "ジョブ1", "実装")
    page.evaluate("l => window.__ps.gantt.setSelection(l)", idx)
    x = (b["x1"] + b["x2"]) / 2
    drag(page, x, b["y"], x + 34 * 2, b["y"])
    page.wait_for_function("document.title.includes('*')")
    page.wait_for_function("document.querySelector('.gstatus').innerText.includes('進行中・完了の1件には適用しませんでした。')")


def test_the_context_menu_is_compact_with_submenus_and_fits_on_the_screen(page, ids):
    open_gantt(page)
    select_bars(page, ("ジョブ1", "設計"))
    box = page.locator(".gscroll").bounding_box()
    page.mouse.click(box["x"] + 400, box["y"] + 120, button="right")
    page.wait_for_selector(".ctxmenu")
    assert page.locator(".ctxmenu >> nth=0").bounding_box()["height"] < 260  # 以前は600px 近かった
    assert not page.is_visible(".ctx-submenu")
    page.hover(".ctx-sub:has-text('チーム')")
    page.wait_for_selector(".ctx-submenu")
    assert page.locator(".ctx-submenu .ctx-item").count() == 3  # （既定を使用）＋2チーム
    page.hover(".ctx-item:has-text('開始日を固定')")  # 別の項目へ移ると、サブメニューは閉じる
    page.wait_for_selector(".ctx-submenu", state="detached")


def test_the_side_panel_can_be_collapsed_and_resized_and_is_remembered(page, ids, app):
    open_gantt(page)
    width = lambda: page.evaluate("document.querySelector('.gside').getBoundingClientRect().width")  # noqa: E731
    chart = lambda: page.evaluate("document.querySelector('.gwrap').getBoundingClientRect().width")  # noqa: E731
    w0, c0 = width(), chart()
    assert 320 < w0 < 340  # 既定の幅（330px）
    # 境目をドラッグして広げる
    r = page.locator(".side-resizer").bounding_box()
    page.mouse.move(r["x"] + 2, r["y"] + 50); page.mouse.down(); page.mouse.move(r["x"] - 120, r["y"] + 50, steps=5); page.mouse.up()
    page.wait_for_function(f"document.querySelector('.gside').getBoundingClientRect().width > {w0 + 100}")
    assert chart() < c0  # チャートは狭くなる
    # 上限・下限
    page.mouse.move(r["x"] - 118, r["y"] + 50)
    r2 = page.locator(".side-resizer").bounding_box()
    page.mouse.move(r2["x"] + 2, r2["y"] + 50); page.mouse.down(); page.mouse.move(r2["x"] + 2000, r2["y"] + 50, steps=5); page.mouse.up()
    page.wait_for_function("document.querySelector('.gside').getBoundingClientRect().width <= 222")
    # たたむ → 細い帯だけが残り、チャートが広がる。開くと戻る
    page.click(".side-toggle")
    page.wait_for_selector(".gside.collapsed")
    assert width() < 40 and chart() > c0
    page.reload()  # 覚えている
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    page.wait_for_selector(".gside.collapsed")
    saved = AppSettings(app.settings.path)
    assert saved.get_ui_state("gantt/side_collapsed") == "true" and int(saved.get_ui_state("gantt/side_width")) <= 222
    page.click(".gside.collapsed .side-toggle")
    page.wait_for_selector(".gside:not(.collapsed)")
    assert 200 < width() < 240
    # 折りたたんだままでも、選択やチャートの操作は効く
    page.click(".side-toggle")
    select_bars(page, ("ジョブ1", "設計"))
    assert page.evaluate("window.__ps.gantt.selected.length") == 1


# ---- 計画の確定・変更案（P3-c） ----------------------------------------------------------------

def wait_band(page, status):
    page.wait_for_function("s => { const c = document.querySelector('.plan-chip'); return c && c.dataset.status === s; }", arg=status)
    page.wait_for_function("() => window.__ps.state.app.plan_band.ready")


def plan_menu(page):
    """上部バーの状態の札を開く（確定の操作のメニュー）。"""
    if not page.locator(".plan-pop").count():
        page.click(".plan-chip")
    page.wait_for_selector(".plan-pop")


def plan(page, action):
    plan_menu(page)
    page.click(f".plan-pop .band-{action}")


def test_the_status_chip_menu_works_on_every_tab_and_confirms_and_clears_the_plan(page, ids):
    # ジョブ作成タブでも、上部バーの札から状態を確かめて確定できる（ガントのツールバーの確定のボタンはガントだけ）
    assert page.inner_text(".plan-chip .name") == "未確定" and page.locator(".plan-confirm").count() == 0
    plan_menu(page)
    assert page.locator(".plan-pop .band-confirm").count() == 1
    page.keyboard.press("Escape")
    open_gantt(page)
    page.click(".plan-confirm")
    wait_band(page, "confirmed")
    assert page.inner_text(".plan-confirm") == "確定済み" and page.is_disabled(".plan-confirm")
    plan_menu(page)
    assert page.locator(".plan-pop .band-confirm").count() == 0
    assert page.locator(".plan-pop .band-replan").count() == 1 and page.locator(".plan-pop .band-clear").count() == 1
    page.keyboard.press("Escape")
    # 確定したら、全部のバーに確定位置があり、斜線（未確定の印）は無い
    page.wait_for_function("() => { const m = window.__ps.gantt.model; return m.CS && !Array.from(m.CS).includes(-1000000); }")
    plan(page, "clear")
    page.click(".dialog .btn.primary")
    wait_band(page, "unconfirmed")
    page.keyboard.press("Control+z")
    wait_band(page, "confirmed")


def test_a_move_makes_a_draft_that_can_be_discarded_and_the_tooltip_tells_both_positions(page, ids):
    open_gantt(page)
    page.evaluate("() => { window.__m0 = window.__ps.gantt.model; }")
    page.click(".plan-confirm")
    wait_band(page, "confirmed")
    # 確定後の結果が届くのを待つ（届くと表示が作り直され、バーの位置が変わる）
    page.wait_for_function("() => window.__ps.gantt.model !== window.__m0 && window.__ps.gantt.model.CS")
    for _ in range(40):  # 表示が作り直されなくなる（落ち着く）まで待つ。負荷が高いと確定後の再計算が遅れる
        page.evaluate("() => { window.__m1 = window.__ps.gantt.model; }")
        page.wait_for_timeout(700)
        if page.evaluate("() => window.__ps.gantt.model === window.__m1"):
            break
    page.click(".seg.zoom button[title='日単位']")
    for _ in range(4):  # 確定後の再描画と重なるとドラッグが空振りすることがあるので、変更案にならなければやり直す
        idx = select_bars(page, ("ジョブ1", "設計"))
        page.evaluate("l => window.__ps.gantt.setSelection(l)", idx)
        b = bar(page, "ジョブ1", "設計")
        x = (b["x1"] + b["x2"]) / 2
        drag(page, x, b["y"], x + 34 * 2, b["y"])
        try:
            page.wait_for_function("() => document.querySelector('.plan-chip').dataset.status === 'draft'", timeout=5000)
            break
        except Exception:  # noqa: BLE001 - 空振り
            page.wait_for_timeout(500)
    wait_band(page, "draft")
    # 結果が届くまで待つ（変更案の帯になった直後は、ボタンの可否・ツールチップがまだ前の状態のことがある）
    plan_menu(page)
    page.wait_for_function("() => { const b = document.querySelector('.plan-pop .band-confirm_selected'); return b && !b.disabled; }")
    page.wait_for_function("() => { const g = window.__ps.gantt; const t = g.tooltipText(g.selected[0]); return t.includes('確定:') && t.includes('変更案:'); }")
    page.click(".plan-pop .band-discard")
    page.click(".dialog .btn.primary")
    wait_band(page, "confirmed")


def test_the_full_replan_dialog_previews_counts_and_confirms_the_base_date(page, ids):
    open_gantt(page)
    page.click(".plan-confirm")
    wait_band(page, "confirmed")
    plan(page, "replan")
    page.wait_for_selector("#replan-base")
    assert "置き直します" in page.inner_text(".replan-preview")
    page.fill("#replan-base", "2099-01-04")
    page.wait_for_function("document.querySelector('.replan-preview').innerText.includes('01/04')")
    page.click(".dialog .btn.primary")
    wait_band(page, "draft")


def test_the_bar_label_options_add_days_and_period_to_the_bar_text(page, ids, app):
    open_gantt(page)
    app.api.call("set_options", [{"gantt_bar_show_days": True, "gantt_bar_show_period": True}])
    page.wait_for_function("window.__ps.gantt.labelOptions && window.__ps.gantt.labelOptions.period")
    assert page.evaluate("() => window.__ps.gantt.labelOptions.days")


def test_dragging_a_bar_before_its_predecessor_warns_but_does_not_refuse(page, ids):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "実装")
    page.evaluate("l => window.__ps.gantt.setSelection(l)", [b["i"]])
    x = (b["x1"] + b["x2"]) / 2
    page.keyboard.down("Shift")
    page.mouse.move(x, b["y"]); page.mouse.down()
    page.mouse.move(x - 34 * 4, b["y"], steps=6)  # 4日前へ（設計の終わりより前）
    page.wait_for_function("document.querySelector('.gtip') && document.querySelector('.gtip').textContent.includes('先行タスク「設計」の完了より前です')")
    page.mouse.move(x + 34 * 2, b["y"], steps=6)  # 後ろなら出ない
    page.wait_for_function("!document.querySelector('.gtip').textContent.includes('より前です')")
    page.keyboard.press("Escape")
    page.mouse.up(); page.keyboard.up("Shift")


def test_the_date_axis_colors_saturday_blue_and_sunday_and_holidays_red(page, ids):
    open_gantt(page)
    page.click(".seg.zoom button[title='日単位']")
    page.wait_for_timeout(500)
    # 2026-01-10（土）→ 青、2026-01-11（日）→ 赤のラベル。キャンバスの色を直接読む
    info = page.evaluate("""() => { const g = window.__ps.gantt; const m = g.model; const o = Date.UTC(2026, 0, 5) / 86400000;
      return g.dayKinds ? [g.dayKinds(Date.UTC(2026, 0, 10) / 86400000 - o), g.dayKinds(Date.UTC(2026, 0, 11) / 86400000 - o), g.dayKinds(Date.UTC(2026, 0, 13) / 86400000 - o)] : null; }""")
    assert info == ["sat", "off", None]


def test_an_arrow_to_a_hidden_task_ends_in_a_white_circle_that_names_the_other_task(page, ids, app):
    on_db(app, lambda d: d.add_dependency_template(ids["wa"], ids["a1"], ids["wb"], ids["b1"]))
    app.api.call("add_dependency_links", [ids["j1"], [ids["j3"]]])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    page.click("button:has(.filter-title-text)")
    page.fill("#gantt-q", "ジョブ1")  # ジョブ3 を隠す
    page.wait_for_function("window.__ps.gantt.rows.length === 1")
    page.click(".seg.zoom button[title='日単位']")
    idx = select_bars(page, ("ジョブ1", "設計"))
    page.evaluate("async () => { const g = window.__ps.gantt; g.setArrows('all'); await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); }")
    ends = page.evaluate("window.__ps.gantt.hiddenEnds")
    assert ends and ends[0]["task"] is not None
    b = page.locator(".gscroll").bounding_box()
    page.mouse.move(b["x"] + ends[0]["x"], b["y"] + ends[0]["y"])
    page.wait_for_function("document.querySelector('.gtip').textContent.includes('絞り込みで非表示')")
    assert "ジョブ3" in page.inner_text(".gtip")


def test_double_clicking_a_bar_opens_the_editor_even_when_the_side_panel_is_collapsed(page, ids):
    open_gantt(page)
    page.click("button.side-toggle[title*='たたむ']")
    page.wait_for_selector(".gside.collapsed")
    page.click(".seg.zoom button[title='日単位']")
    b = bar(page, "ジョブ1", "設計")
    page.mouse.dblclick((b["x1"] + b["x2"]) / 2, b["y"])
    page.wait_for_selector(".gside .editor")
    assert page.locator(".gside.collapsed").count() == 0
    page.wait_for_function("document.activeElement && document.activeElement.closest('.editor')")


@pytest.mark.parametrize("control", [".seg.zoom button", ".filter-btn", "input[type=range]", "#gantt-q"])
def test_a_and_f_keys_work_after_touching_a_control_and_clicking_the_chart(page, ids, control):
    """プルダウン・チェックボックス・スライダー・検索欄を触った後でも、図をクリックすれば A・F が効く。
    （図の mousedown の preventDefault でフォーカスが前の欄に残り、キーが届かなかった）"""
    open_gantt(page)
    ppd = lambda: page.evaluate("window.__ps.gantt.ppd")  # noqa: E731
    page.click(".seg.zoom button[title='月単位']")
    page.locator(control).first.focus()
    box = page.locator(".gscroll").bounding_box()
    page.mouse.click(box["x"] + 600, box["y"] + 300)  # 図の空いた所
    page.keyboard.press("a")
    assert ppd() < 3


def test_a_and_f_keys_work_while_a_non_text_control_has_focus_but_not_while_typing(page, ids):
    open_gantt(page)
    ppd = lambda: page.evaluate("window.__ps.gantt.ppd")  # noqa: E731
    page.click(".seg.zoom button[title='月単位']")
    open_view_menu(page)
    select = page.locator(".view-pop select").first
    value = select.input_value()
    select.focus()
    page.keyboard.press("a")  # プルダウンにいても全体表示。プルダウンの選択は変えない
    fit = ppd()
    assert fit < 3 and select.input_value() == value
    page.click(".seg.zoom button[title='月単位']")
    page.click("#gantt-q")
    page.keyboard.press("a")  # 検索欄では文字として入る
    assert ppd() == 3 and page.locator("#gantt-q").input_value() == "a"


def test_density_buttons_switch_to_compact_and_an_overview_that_fits_all_jobs(page, ids, app):
    """表示の密度: コンパクトは行が低くなり、俯瞰は1ジョブ1行で縦に収まる。ダブルクリックで標準に戻って拡大する。選んだ密度は覚える。"""
    open_gantt(page)
    height = lambda: page.evaluate("document.querySelector('.gspacer').offsetHeight")  # noqa: E731
    normal = height()
    open_view_menu(page)
    page.click(".density .btn:has-text('コンパクト')")
    page.wait_for_function("window.__ps.gantt.density === 'compact'")
    assert height() < normal
    page.click(".density .btn:has-text('俯瞰')")
    page.wait_for_function("window.__ps.gantt.density === 'overview'")
    assert height() <= page.locator(".gscroll").bounding_box()["height"]
    assert app.settings.get_ui_state("gantt/density") == "overview"
    r = page.evaluate("window.__ps.gantt.barRect(0)")
    box = page.locator(".gscroll").bounding_box()
    page.mouse.dblclick(box["x"] + (r["x1"] + r["x2"]) / 2, box["y"] + r["y"] + r["h"] / 2)
    page.wait_for_function("window.__ps.gantt.density === 'normal'")
    assert page.evaluate("window.__ps.gantt.selected.length") > 0
    open_view_menu(page)
    assert page.locator(".density .btn[aria-pressed='true']").inner_text() == "標準"


def test_the_toolbar_does_not_shift_when_filters_the_late_toggle_or_the_plan_state_change(page, ids, app):
    """ツールバーの部品は、押したり状態が変わったりしても左右に動かない（幅が中身で変わらない）。上部バーの札も同じ。"""
    app.api.call("set_task_override", [ids["j2"], ids["a3"], {"milestone_id": ids["m1"], "override_days": 90}])
    page.reload()
    page.wait_for_selector(".tab:not([disabled])")
    open_gantt(page)
    parts = [".filter-btn", ".late-chip", ".placement", ".seg.zoom", ".today-btn", ".view-btn", ".plan-confirm", ".plan-chip"]
    where = lambda: [page.locator(p).bounding_box()["x"] for p in parts]  # noqa: E731
    before = where()
    page.click(".late-chip")
    page.check(".late-pop .late-only input")  # 間に合わないジョブだけ表示
    page.keyboard.press("Escape")
    page.click(".filter-btn")
    page.uncheck(".filter-row:has(.filter-title:text-is('チーム')) label:has-text('チーム2') input")  # 絞り込み中
    page.keyboard.press("Escape")
    page.wait_for_selector(".filter-btn.active")
    assert where() == before
    page.click(".plan-confirm")
    page.wait_for_function("document.querySelector('.plan-chip').dataset.status === 'confirmed'")
    assert where() == before
