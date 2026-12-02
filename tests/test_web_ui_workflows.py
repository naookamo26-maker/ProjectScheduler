"""ワークフロー設計タブの画面テスト（Playwright）。"""

import pytest

from test_web_ui_gantt import ids  # noqa: F401 - fixture を使う
from web_helpers import app, browser, menu, on_db, page  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.web


def open_wf(page):
    page.click(".tab:has-text('ワークフロー設計')")
    page.wait_for_selector(".wsvg")
    page.wait_for_selector(".wnode")


def node(page, name):
    return page.locator(".wnode", has_text=name)


def center(page, locator):
    b = locator.bounding_box()
    return b["x"] + b["width"] / 2, b["y"] + b["height"] / 2


def test_the_node_view_shows_nodes_edges_the_shortest_days_and_selects_by_click(page, ids):
    open_wf(page)
    assert page.locator(".wnode").count() == 3 and page.locator(".wedge").count() == 2
    assert "最短10日" in page.text_content(".wmarker")
    assert page.inner_text(".wlist .wl-item.selected .wl-name") == "WF-A"
    # 左→右に設計→実装→検証
    xs = [node(page, n).bounding_box()["x"] for n in ("設計", "実装", "検証")]
    assert xs == sorted(xs)
    node(page, "実装").locator(".wnode-body").click()
    assert page.locator(".wnode.selected").count() == 1
    page.keyboard.down("Control")
    node(page, "検証").locator(".wnode-body").click()
    page.keyboard.up("Control")
    assert page.locator(".wnode.selected").count() == 2


def test_a_task_is_added_from_the_context_menu_with_predecessors(page, ids, app):
    open_wf(page)
    box = page.locator(".wsvg").bounding_box()
    page.mouse.click(box["x"] + 200, box["y"] + box["height"] - 60, button="right")
    page.click(".ctxmenu .ctx-item:has-text('タスクを追加')")
    page.fill("#td-name", "追加タスク")
    page.fill("#td-days", "4")
    page.locator(".checklist label", has_text="設計").locator("input").check()
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.wnode').length === 4")
    assert page.locator(".wedge").count() == 3
    # 名前が空のときは、理由を出して入力し直せる
    page.mouse.click(box["x"] + 200, box["y"] + box["height"] - 60, button="right")
    page.click(".ctxmenu .ctx-item:has-text('タスクを追加')")
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".dialog:has-text('名前を入力してください')")
    page.click(".dialog .btn.primary")
    page.wait_for_selector("#td-name")
    page.click(".dialog .btn:has-text('キャンセル')")
    page.keyboard.press("Control+z")
    page.wait_for_function("document.querySelectorAll('.wnode').length === 3")


def test_dragging_from_the_output_circle_creates_a_dependency_and_a_cycle_is_refused(page, ids):
    open_wf(page)
    a1, a3 = node(page, "設計"), node(page, "検証")
    out = a1.locator(".wanchor.out")
    x0, y0 = center(page, out)
    x1, y1 = center(page, a3.locator(".wnode-body"))
    page.mouse.move(x0, y0); page.mouse.down(); page.mouse.move(x1, y1, steps=8); page.mouse.up()
    page.wait_for_function("document.querySelectorAll('.wedge').length === 3")
    # 検証 → 設計 は循環になるので、理由を出して拒否する
    out = a3.locator(".wanchor.out")
    x0, y0 = center(page, out)
    x1, y1 = center(page, a1.locator(".wnode-body"))
    page.mouse.move(x0, y0); page.mouse.down(); page.mouse.move(x1, y1, steps=8); page.mouse.up()
    page.wait_for_selector(".dialog:has-text('循環依存')")
    page.click(".dialog .btn.primary")
    assert page.locator(".wedge").count() == 3


def test_an_edge_kind_and_lag_are_edited_and_labelled_and_the_shortest_days_follow(page, ids):
    open_wf(page)
    b = page.locator(".wedge-line").first.bounding_box()  # 高さ0の線なので、座標で押す
    page.mouse.dblclick(b["x"] + b["width"] / 2, b["y"])
    page.wait_for_selector(".dialog #ed-lag")
    page.select_option(".dialog select", "SS")
    page.fill("#ed-lag", "2")
    assert "開始から 2 営業日空けてから" in page.inner_text(".dialog .hint")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelector('.wedge-label') && document.querySelector('.wedge-label').textContent === 'SS+2'")
    assert "最短" in page.text_content(".wmarker") and "最短10日" not in page.text_content(".wmarker")


def test_a_selection_is_deleted_at_once_with_a_bridge_and_one_undo(page, ids):
    open_wf(page)
    node(page, "実装").locator(".wnode-body").click()
    page.keyboard.press("Delete")
    page.wait_for_selector(".dialog:has-text('参照されています')")  # ジョブが使っているタスクは、確認が出る
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.wnode').length === 2")
    assert page.locator(".wedge").count() == 1  # 設計→検証に繋ぎ直す
    page.wait_for_function("window.__ps.state.app.project.can_undo")
    page.keyboard.press("Control+z")
    page.wait_for_function("document.querySelectorAll('.wnode').length === 3")
    assert page.locator(".wedge").count() == 2


def test_a_template_pseudo_node_is_added_edited_and_deleted(page, ids):
    open_wf(page)
    box = page.locator(".wsvg").bounding_box()
    page.mouse.click(box["x"] + 200, box["y"] + box["height"] - 60, button="right")
    page.click(".ctxmenu .ctx-item:has-text('依存テンプレートを追加')")
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".wtpl")
    assert "依存テンプレート" in page.text_content(".wtpl")
    page.locator(".wtpl-body").click()
    page.keyboard.press("Delete")
    page.wait_for_function("document.querySelectorAll('.wtpl').length === 0")


def test_the_table_view_lists_tasks_upstream_first_and_shares_the_dialogs(page, ids):
    open_wf(page)
    page.click(".asubtab:has-text('テーブルビュー')")
    rows = page.locator(".task-row")
    assert rows.count() == 3 and "設計" in rows.nth(0).inner_text() and "実装" in rows.nth(2 - 1).inner_text()
    assert "設計" in rows.nth(1).inner_text()  # 先行タスク
    rows.nth(2).dblclick()
    page.wait_for_selector("#td-name")
    assert page.input_value("#td-name") == "検証"
    page.click(".dialog .btn:has-text('キャンセル')")
    page.click(".wtables .bpanel:first-child button:has-text('追加')")
    page.fill("#td-name", "表から追加")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.task-row').length === 4")


def test_workflows_are_added_renamed_and_a_used_one_is_not_deleted(page, ids):
    open_wf(page)
    page.click(".wlist button[title='追加']")
    page.fill(".dialog input[type=text]", "新WF")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.wl-item').length === 3")
    page.wait_for_function("() => { const e = document.querySelector('.wl-item.selected .wl-name'); return e && e.innerText === '新WF'; }")
    page.locator(".wl-item", has_text="新WF").dblclick()
    page.fill(".dialog input[type=text]", "改名WF")
    page.click(".dialog .btn.primary")
    page.wait_for_selector(".wl-item:has-text('改名WF')")
    page.click(".wl-item:has-text('WF-A')")
    page.click(".wlist button[title='削除']")
    page.wait_for_selector(".dialog:has-text('参照されているため削除できません')")
    page.click(".dialog .btn.primary")
    page.click(".wl-item:has-text('改名WF')")
    page.click(".wlist button[title='削除']")
    page.wait_for_function("document.querySelectorAll('.wl-item').length === 2")


def test_double_clicking_a_node_opens_the_editor(page, ids):
    open_wf(page)
    node(page, "検証").locator(".wnode-body").dblclick()
    page.wait_for_selector("#td-name")
    assert page.input_value("#td-name") == "検証"


def positions(page):
    return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.wnode')].map(
        (n) => [n.querySelector('.wnode-name').textContent, n.getAttribute('transform')]))""")


def test_the_arrow_head_stops_at_the_edge_of_the_input_circle(page, ids):
    open_wf(page)
    head = page.locator(".wedge-head").first.bounding_box()
    anchor = node(page, "実装").locator(".wanchor:not(.out)").bounding_box()
    assert head["x"] + head["width"] <= anchor["x"] + 1  # ▶の先が、入力の丸の左端より右に入り込まない


def test_grabbing_a_line_and_dropping_it_on_empty_space_removes_the_dependency_without_moving_nodes(page, ids):
    open_wf(page)
    before = positions(page)
    b = page.locator(".wedge-hit").nth(1).bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    page.mouse.down(); page.mouse.move(b["x"] + 60, b["y"] + 200, steps=8)
    page.mouse.up()
    page.wait_for_function("document.querySelectorAll('.wedge').length === 1")
    assert positions(page) == before  # 解除しても、ノードは動かない（途中のノードが先頭の列へ飛ばない）
    page.wait_for_function("window.__ps.state.app.project.can_undo")
    page.keyboard.press("Control+z")
    page.wait_for_function("document.querySelectorAll('.wedge').length === 2")


def edge_pairs(app, ids):
    g = app.api.call("workflow_graph", [ids["wa"]])["result"]
    names = {n["id"]: n["name"] for n in g["nodes"]}
    return {(names[e["pred"]], names[e["succ"]]) for e in g["edges"]}


def grab_line(page, n):
    b = page.locator(".wedge-hit").nth(n).bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    page.mouse.down()


def test_hovering_a_line_highlights_it(page, ids):
    open_wf(page)
    line = page.locator(".wedge-line").first
    before = line.evaluate("(el) => getComputedStyle(el).strokeWidth")
    b = page.locator(".wedge-hit").first.bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    assert line.evaluate("(el) => getComputedStyle(el).strokeWidth") != before
    assert page.locator(".wedge-hit").first.evaluate("(el) => getComputedStyle(el).cursor") == "grab"


def test_dropping_a_grabbed_line_back_on_its_node_or_its_own_task_cancels(page, ids, app):
    open_wf(page)
    before = edge_pairs(app, ids)
    for name in ("実装", "設計"):  # 元の先・元のタスク自身
        grab_line(page, 0)  # 設計→実装
        x, y = center(page, node(page, name).locator(".wnode-body"))
        page.mouse.move(x, y, steps=8); page.mouse.up()
        page.wait_for_timeout(200)
        assert edge_pairs(app, ids) == before


def test_a_grabbed_line_is_reconnected_to_another_input_which_lights_up_and_undo_restores_it(page, ids, app):
    open_wf(page)
    grab_line(page, 0)  # 設計→実装 の先を 検証 へ
    x, y = center(page, node(page, "検証").locator(".wanchor:not(.out)"))
    page.mouse.move(x - 12, y + 10, steps=8)  # 丸の少し外でも吸い付く
    target = node(page, "検証").locator(".wanchor.in.target")
    assert target.count() == 1 and not target.evaluate("(el) => el.classList.contains('bad')")
    assert node(page, "設計").locator(".wanchor.in.candidate").count() == 0  # 元のタスク自身へはつなげない
    before = positions(page)
    page.mouse.up()
    page.wait_for_selector(".wanchor.in.target", state="detached")
    page.wait_for_function("window.__ps.state.app.project.can_undo")
    assert edge_pairs(app, ids) == {("設計", "検証"), ("実装", "検証")}
    assert positions(page) == before  # 付け替えても、ノードは動かない
    page.keyboard.press("Control+z")  # 1回の Undo で元に戻る
    page.wait_for_function("document.querySelectorAll('.wedge').length === 2")
    page.wait_for_timeout(200)
    assert edge_pairs(app, ids) == {("設計", "実装"), ("実装", "検証")}


def test_dragging_a_new_connection_lights_up_the_input_under_the_cursor_and_a_cycle_in_red(page, ids):
    open_wf(page)
    x0, y0 = center(page, node(page, "検証").locator(".wanchor.out"))
    page.mouse.move(x0, y0); page.mouse.down()
    x, y = center(page, node(page, "設計").locator(".wanchor:not(.out)"))
    page.mouse.move(x, y, steps=8)
    assert node(page, "設計").locator(".wanchor.in.target.bad").count() == 1  # 検証→設計 は循環
    page.mouse.move(x0 + 300, y0 + 200, steps=4)
    assert page.locator(".wanchor.in.target").count() == 0
    page.mouse.up()


def test_deleting_a_node_keeps_the_other_nodes_where_they_are(page, ids):
    open_wf(page)
    before = positions(page)
    node(page, "実装").locator(".wnode-body").click()
    page.keyboard.press("Delete")
    page.wait_for_selector(".dialog:has-text('参照されています')")
    page.click(".dialog .btn.primary")
    page.wait_for_function("document.querySelectorAll('.wnode').length === 2")
    after = positions(page)
    assert after == {k: v for k, v in before.items() if k != "実装"}
