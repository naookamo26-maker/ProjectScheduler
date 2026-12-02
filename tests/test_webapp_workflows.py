"""ワークフロー設計の処理（webapp/workflows.py）のテスト。"""

import json

import pytest

from test_webapp_jobs import jobs, api, ok  # noqa: F401 - fixture を使う

pytestmark = pytest.mark.webapi


def err(r):
    assert "error" in r, r
    return r


def graph(api, wid):
    g = ok(api.call("workflow_graph", [wid]))
    json.dumps(g)
    return g


def names(g):
    return {n["id"]: n["name"] for n in g["nodes"]}


def test_the_graph_lays_out_by_depth_and_gives_the_table_order_the_shortest_days_and_colors(jobs):
    api, ids = jobs.api, jobs.ids
    g = graph(api, ids["wa"])
    by = {n["name"]: n for n in g["nodes"]}
    # 設計→実装→検証: 深さが1つ増えるごとに右へ（列の間隔は 170+60）
    assert (by["設計"]["x"], by["実装"]["x"], by["検証"]["x"]) == (0, 230, 460)
    assert [r["id"] for r in g["rows"]] == [ids["a1"], ids["a2"], ids["a3"]]
    assert g["rows"][1]["preds"] == ["設計"]
    assert g["min_duration"] == 3 + 5 + 2  # FS・ラグ0の直列
    assert by["設計"]["color"] != by["検証"]["color"] and {e["label"] for e in g["edges"]} == {""}


def test_workflows_are_added_renamed_duplicated_reordered_and_a_used_one_cannot_be_deleted(jobs):
    api, ids = jobs.api, jobs.ids
    new = ok(api.call("add_workflow", ["WF-C"]))
    assert "既に使用" in err(api.call("add_workflow", ["WF-C"]))["error"]
    ok(api.call("rename_workflow", [new, "WF-C2"]))
    copy = ok(api.call("duplicate_workflow", [ids["wa"]]))
    listed = ok(api.call("workflow_list"))
    assert [w["name"] for w in listed] == ["WF-A", "WF-Aのコピー", "WF-B", "WF-C2"]  # 複製は元の直後
    ok(api.call("reorder_workflows", [[w["id"] for w in reversed(listed)]]))
    assert [w["id"] for w in ok(api.call("workflow_list"))] == [w["id"] for w in reversed(listed)]
    assert len(graph(api, copy)["nodes"]) == 3  # 配下のタスク・依存ごと複製
    r = err(api.call("delete_workflow", [ids["wa"]]))
    assert r["code"] == "in_use"
    ok(api.call("delete_workflow", [new]))


def test_a_task_is_added_with_predecessors_in_one_undo_and_a_cycle_is_refused(jobs):
    api, ids = jobs.api, jobs.ids
    tid = ok(api.call("add_workflow_task", [ids["wa"], "新タスク", ids["t1"], 2, [ids["a1"], ids["a3"]]]))
    g = graph(api, ids["wa"])
    assert {(e["pred"], e["succ"]) for e in g["edges"] if e["succ"] == tid} == {(ids["a1"], tid), (ids["a3"], tid)}
    ok(api.call("undo"))
    g = graph(api, ids["wa"])
    assert tid not in names(g) and len(g["edges"]) == 2  # 1回の Undo でタスクも依存も消える
    # 先行 a3 の後続 a1 にしようとすると循環
    r = err(api.call("update_workflow_task", [ids["wa"], ids["a1"], "設計", ids["t1"], 3, [ids["a3"]]]))
    assert r["code"] == "cycle"
    assert "名前" in err(api.call("add_workflow_task", [ids["wa"], " ", ids["t1"], 2]))["error"]
    assert "1〜9999" in err(api.call("add_workflow_task", [ids["wa"], "x", ids["t1"], 0]))["error"]


def test_editing_a_task_applies_only_the_difference_of_the_predecessors(jobs):
    api, ids = jobs.api, jobs.ids
    ok(api.call("update_workflow_task", [ids["wa"], ids["a3"], "検証2", ids["t2"], 4, [ids["a1"]]]))
    g = graph(api, ids["wa"])
    assert names(g)[ids["a3"]] == "検証2" and next(n for n in g["nodes"] if n["id"] == ids["a3"])["days"] == 4
    assert {(e["pred"], e["succ"]) for e in g["edges"] if e["succ"] == ids["a3"]} == {(ids["a1"], ids["a3"])}
    assert "既に使用" in err(api.call("update_workflow_task", [ids["wa"], ids["a3"], "実装", ids["t2"], 4, [ids["a1"]]]))["error"]


def test_edges_are_added_without_cycles_edited_for_kind_and_lag_and_deleted(jobs):
    api, ids = jobs.api, jobs.ids
    assert ok(api.call("add_edge", [ids["wa"], ids["a1"], ids["a3"]])) is not None
    assert ok(api.call("add_edge", [ids["wa"], ids["a1"], ids["a3"]])) is None  # 既にある
    assert ok(api.call("add_edge", [ids["wa"], ids["a1"], ids["a1"]])) is None   # 自分自身
    assert err(api.call("add_edge", [ids["wa"], ids["a3"], ids["a1"]]))["code"] == "cycle"
    dep = next(e for e in graph(api, ids["wa"])["edges"] if (e["pred"], e["succ"]) == (ids["a1"], ids["a2"]))
    assert ok(api.call("update_edge", [dep["id"], "SS", 2])) is True
    assert ok(api.call("update_edge", [dep["id"], "SS", 2])) is False  # 変更なしは Undo に積まない
    g = graph(api, ids["wa"])
    assert next(e for e in g["edges"] if e["id"] == dep["id"])["label"] == "SS+2"
    assert g["min_duration"] < 10 + 2  # SS で早まる
    assert "ラグ" in err(api.call("update_edge", [dep["id"], "FS", 99999]))["error"]
    ok(api.call("delete_workflow_items", [ids["wa"], [], [dep["id"]], []]))
    assert dep["id"] not in {e["id"] for e in graph(api, ids["wa"])["edges"]}


def test_an_edge_is_reconnected_keeping_its_kind_and_lag_in_one_undo(jobs):
    """線の先の付け替え（解除＋接続）。種別・ラグは引き継ぎ、1回の Undo で元に戻る。"""
    api, ids = jobs.api, jobs.ids
    pairs = lambda: {(e["pred"], e["succ"]) for e in graph(api, ids["wa"])["edges"]}  # noqa: E731
    dep = next(e for e in graph(api, ids["wa"])["edges"] if (e["pred"], e["succ"]) == (ids["a1"], ids["a2"]))
    ok(api.call("update_edge", [dep["id"], "SS", 1]))
    new_id = ok(api.call("reconnect_edge", [ids["wa"], dep["id"], ids["a3"]]))
    assert pairs() == {(ids["a1"], ids["a3"]), (ids["a2"], ids["a3"])}
    assert next(e for e in graph(api, ids["wa"])["edges"] if e["id"] == new_id)["label"] == "SS+1"
    ok(api.call("undo"))
    assert pairs() == {(ids["a1"], ids["a2"]), (ids["a2"], ids["a3"])}
    # 同じ先へは何もしない・元のタスク自身・既にある依存・循環は拒否する（何も変わらない）
    dep = next(e for e in graph(api, ids["wa"])["edges"] if (e["pred"], e["succ"]) == (ids["a2"], ids["a3"]))
    assert ok(api.call("reconnect_edge", [ids["wa"], dep["id"], ids["a3"]])) is None
    assert "error" in err(api.call("reconnect_edge", [ids["wa"], dep["id"], ids["a2"]]))
    assert err(api.call("reconnect_edge", [ids["wa"], dep["id"], ids["a1"]]))["code"] == "cycle"
    assert pairs() == {(ids["a1"], ids["a2"]), (ids["a2"], ids["a3"])}


def test_deleting_tasks_bridges_the_neighbors_and_is_one_undo(jobs):
    api, ids = jobs.api, jobs.ids
    # A→B→C から B を消すと A→C
    ok(api.call("delete_workflow_items", [ids["wa"], [ids["a2"]], [], []]))
    g = graph(api, ids["wa"])
    assert {(e["pred"], e["succ"]) for e in g["edges"]} == {(ids["a1"], ids["a3"])}
    ok(api.call("undo"))
    assert len(graph(api, ids["wa"])["nodes"]) == 3 and len(graph(api, ids["wa"])["edges"]) == 2
    assert ok(api.call("workflow_items_usage", [[ids["a1"], ids["a2"]]])) >= 0


def test_dependency_templates_are_added_edited_deleted_and_cycles_are_refused(jobs):
    api, ids = jobs.api, jobs.ids
    t = ok(api.call("add_template", [ids["wa"], ids["a1"], ids["wb"], ids["b1"]]))
    g = graph(api, ids["wa"])
    assert len(g["templates"]) == 1 and g["templates"][0]["workflow_name"] == "WF-B"
    # 疑似ノードは、対象タスクの1つ上流の列で、タスク群より上の帯
    assert g["templates"][0]["x"] == -230 and g["templates"][0]["y"] < min(n["y"] for n in g["nodes"])
    assert "既に登録" in err(api.call("add_template", [ids["wa"], ids["a1"], ids["wb"], ids["b1"]]))["error"]
    assert "循環" in err(api.call("add_template", [ids["wb"], ids["b1"], ids["wa"], ids["a1"]]))["error"]
    assert "自分自身" in err(api.call("add_template", [ids["wa"], ids["a1"], ids["wa"], ids["a2"]]))["error"]
    ok(api.call("update_template", [ids["wa"], t, ids["a2"], ids["wb"], ids["b1"]]))
    assert graph(api, ids["wa"])["templates"][0]["task_id"] == ids["a2"]
    assert [x["name"] for x in ok(api.call("workflow_tasks_of", [ids["wb"]]))] == ["調整"]
    ok(api.call("delete_workflow_items", [ids["wa"], [], [], [t]]))
    assert graph(api, ids["wa"])["templates"] == []


def test_the_layout_orders_a_column_so_that_lines_do_not_cross():
    from webapp.workflows import compute_auto_layout
    tasks = [{"id": i, "name": n} for i, n in enumerate("abcd", 1)]
    deps = [{"predecessor_task_id": 1, "successor_task_id": 4}, {"predecessor_task_id": 2, "successor_task_id": 3}]
    pos = compute_auto_layout(tasks, deps)
    # 名前順だと c が上になり a→d と b→c が交差する。a→d が上、b→c が下になるよう d を上に置く
    assert (pos[1][1] < pos[2][1]) == (pos[4][1] < pos[3][1])
    # 同じ入力なら結果は変わらない
    assert pos == compute_auto_layout(tasks, deps)
