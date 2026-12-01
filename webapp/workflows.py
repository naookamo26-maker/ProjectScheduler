"""
ワークフロー設計タブのデータと編集（docs/web_migration_plan.md P6）。

- ノード図の座標は DB に保存しない。**表示のたびに**依存の深さから自動整列し、結果を
  `workflow_graph` で返す（画面は、ドラッグで動かした位置を、内容が変わるまでの一時的なものとして持つ）。
  整列の式は旧デスクトップ版（v2.0.0 で削除）と同じ
- 編集の1回が1回の Undo。複数の DB 呼び出しにまたがる操作（先行タスクつきのタスク追加・複数選択の削除など）は
  `undo_group` で1つにまとめる
- マイルストーンの整合性（依存を足すと崩れうる）は `webapp/jobs.py` と同じ要領で、変更ごと取り消して
  `code="milestone_repair"` を返し、画面が確認したあと `repair=True` で呼び直す。タスク削除の橋渡しは
  前後関係を保つだけなので確認しない
- 循環依存になる依存の追加は止める（`code="cycle"`）
"""

from gui.db import MAX_LAG_DAYS, normalize_name
from i18n import tr
from project_scheduler import _TEAM_COLOR_OVERFLOW, _TEAM_COLOR_PALETTE
from webapp.api import handler
from webapp.jobs import _db, _unique_default_name, _with_milestone_repair
from webapp.session import ApiError

# ノードの大きさと整列の間隔（旧デスクトップ版の node_canvas.py と同じ値）
NODE_WIDTH = 170
NODE_HEIGHT = 64
TEMPLATE_NODE_HEIGHT = 64
TEMPLATE_LAYOUT_MARGIN = NODE_HEIGHT + 60


# -- 整列の純粋関数（旧デスクトップ版の node_canvas.py と同じ） ------------------------------------------------

def compute_task_depths(tasks, dependencies):
    """依存の深さ（先行を持たない＝0、以降は先行の深さの最大＋1）。"""
    task_ids = [t["id"] for t in tasks]
    preds = {tid: [] for tid in task_ids}
    for d in dependencies:
        p, s = d["predecessor_task_id"], d["successor_task_id"]
        if p in preds and s in preds:
            preds[s].append(p)
    depth = {}

    def calc_depth(tid, path):
        if tid in depth:
            return depth[tid]
        if tid in path:
            return 0
        depth[tid] = 0 if not preds[tid] else max(calc_depth(p, path | {tid}) for p in preds[tid]) + 1
        return depth[tid]

    for tid in task_ids:
        calc_depth(tid, set())
    return depth


def compute_workflow_min_duration(tasks, dependencies):
    """依存の種別（FS/SS）とラグだけで決まる、ワークフロー全体の最短日数（暦日）。"""
    task_days = {t["id"]: t["default_days"] for t in tasks}
    preds = {tid: [] for tid in task_days}
    for d in dependencies:
        p, s = d["predecessor_task_id"], d["successor_task_id"]
        if p in task_days and s in task_days:
            preds[s].append((p, d.get("dep_type", "FS"), d.get("lag_days", 0)))
    start, finish = {}, {}

    def calc(tid, path):
        if tid in finish:
            return finish[tid]
        if tid in path or not preds[tid]:
            start[tid] = 0
        else:
            bounds = []
            for pred_id, dep_type, lag_days in preds[tid]:
                calc(pred_id, path | {tid})
                anchor = start[pred_id] if (dep_type or "FS").upper() == "SS" else finish[pred_id]
                bounds.append(anchor + int(lag_days or 0))
            start[tid] = max(0, max(bounds))
        finish[tid] = start[tid] + task_days[tid]
        return finish[tid]

    for tid in task_days:
        calc(tid, set())
    return max(finish.values()) if finish else 0


def _count_crossings(order, edges):
    """各列の上下の並び（order: {深さ: [task_id…]}）で、辺が交差する組の数。
    辺は (列, 行番号) の点を結ぶ線分とみなす（列をまたぐ辺も同じ式で数える）。"""
    point = {tid: (d, i) for d, ids in order.items() for i, tid in enumerate(ids)}
    segs = [(p, s, point[p], point[s]) for p, s in edges if p in point and s in point]

    def side(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 0) - (v < 0)

    crossings = 0
    for i, (p1, s1, a0, a1) in enumerate(segs):
        for p2, s2, b0, b1 in segs[i + 1:]:
            if {p1, s1} & {p2, s2}:  # 端のノードを共有する辺は交差に数えない
                continue
            if side(a0, a1, b0) * side(a0, a1, b1) < 0 and side(b0, b1, a0) * side(b0, b1, a1) < 0:
                crossings += 1
    return crossings


def _order_layers(layers, edges):
    """同じ列のノードの上下を、線が交差しにくい順に並べる（重心法）。初期順は名前順で、同点は名前順に戻すので結果は一定。"""
    depths = sorted(layers)
    name_of = {t["id"]: t["name"] for ids in layers.values() for t in ids}
    order = {d: [t["id"] for t in sorted(layers[d], key=lambda t: t["name"])] for d in depths}
    preds, succs = {}, {}
    for p, s in edges:
        preds.setdefault(s, []).append(p)
        succs.setdefault(p, []).append(s)
    best = {d: list(ids) for d, ids in order.items()}
    best_cost = _count_crossings(best, edges)

    def sweep(depth_seq, neighbors):
        for d in depth_seq:
            index = {tid: i for dd, ids in order.items() for i, tid in enumerate(ids)}
            keyed = []
            for i, tid in enumerate(order[d]):
                ns = [index[n] for n in neighbors.get(tid, []) if n in index]
                # 繋がる相手の行番号の平均。繋がりがなければ今の位置のまま
                keyed.append((sum(ns) / len(ns) if ns else float(i), name_of[tid], tid))
            order[d] = [tid for _c, _n, tid in sorted(keyed)]

    for _ in range(8):
        sweep(depths[1:], preds)
        sweep(reversed(depths[:-1]), succs)
        cost = _count_crossings(order, edges)
        if cost < best_cost:
            best, best_cost = {d: list(ids) for d, ids in order.items()}, cost
        if best_cost == 0:
            break
    return best


def compute_auto_layout(tasks, dependencies, gap_x=NODE_WIDTH + 60, gap_y=NODE_HEIGHT + 30):
    """深さで列に分け、左→右に深さ順。各列の上下は、線が交差しにくい順（同点は名前順）。{task_id: (x, y)}"""
    depth = compute_task_depths(tasks, dependencies)
    layers = {}
    for t in tasks:
        layers.setdefault(depth[t["id"]], []).append(t)
    ids = {t["id"] for t in tasks}
    edges = [(d["predecessor_task_id"], d["successor_task_id"]) for d in dependencies
             if d["predecessor_task_id"] in ids and d["successor_task_id"] in ids]
    positions = {}
    for layer_depth, ordered in _order_layers(layers, edges).items():
        for i, tid in enumerate(ordered):
            positions[tid] = (layer_depth * gap_x, i * gap_y)
    return positions


def compute_template_positions(task_positions, templates, gap_x=NODE_WIDTH + 60, gap_y=NODE_HEIGHT + 30,
                               template_margin=TEMPLATE_LAYOUT_MARGIN):
    """依存テンプレートの疑似ノードを、対象タスクの1つ上流の列に揃え、タスク群の最上段より上の帯に積む。"""
    if not templates or not task_positions:
        return {}
    band_top = min(y for _x, y in task_positions.values()) - template_margin
    columns = {}
    for tpl in templates:
        target = task_positions.get(tpl["workflow_task_id"])
        if target is None:
            continue
        label = f'{tpl["depends_on_workflow_name"]} / {tpl["depends_on_task_name"]}'
        columns.setdefault(target[0] - gap_x, []).append((label, tpl["id"], target[1]))
    positions = {}
    for x, entries in columns.items():
        # 下の段（i が小さい）ほど、下にあるタスクへ繋ぐ並びにして、線が交差しにくくする（同じ高さは名前順）
        for i, (_label, template_id, _target_y) in enumerate(sorted(entries, key=lambda e: (-e[2], e[0]))):
            positions[("template", template_id)] = (x, band_top - i * gap_y)
    return positions


def compute_combined_layout(tasks, dependencies, templates, gap_x=NODE_WIDTH + 60, gap_y=NODE_HEIGHT + 30,
                            template_margin=TEMPLATE_LAYOUT_MARGIN):
    positions = dict(compute_auto_layout(tasks, dependencies, gap_x, gap_y))
    positions.update(compute_template_positions(positions, templates, gap_x, gap_y, template_margin))
    return positions


def format_dependency_kind(dep_type, lag_days):
    """既定（FS・ラグ0）は空文字。それ以外は「SS」「FS+2」のような短い表記。"""
    dep_type = (dep_type or "FS").upper()
    lag_days = int(lag_days or 0)
    if dep_type == "FS" and lag_days == 0:
        return ""
    return dep_type if lag_days == 0 else f"{dep_type}{lag_days:+d}"


def team_color_map(teams):
    """{team_id: 色}。ガントと同じ固定パレット（13番目以降は無彩色）。"""
    from project_scheduler import _TEAM_COLOR_OVERFLOW, _TEAM_COLOR_PALETTE
    return {t["id"]: _TEAM_COLOR_PALETTE[i] if i < len(_TEAM_COLOR_PALETTE) else _TEAM_COLOR_OVERFLOW
            for i, t in enumerate(teams)}


def would_create_cycle(deps, pred_id, succ_id):
    """pred → succ を足すと循環になるか（succ から既存の依存をたどって pred に着くか）。"""
    if pred_id == succ_id:
        return True
    adjacency = {}
    for d in deps:
        adjacency.setdefault(d["predecessor_task_id"], []).append(d["successor_task_id"])
    stack, seen = [succ_id], set()
    while stack:
        node = stack.pop()
        if node == pred_id:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(adjacency.get(node, []))
    return False


# -- 一覧 -----------------------------------------------------------------------------------------

def _workflow(db, workflow_id):
    for w in db.list_workflows():
        if w["id"] == workflow_id:
            return w
    raise ApiError(tr("ワークフローが見つかりません"))


@handler("workflow_list")
def workflow_list(api):
    """ワークフローの一覧。色（ジョブ作成タブ・ガントのワークフロー別の色と同じ）・タスク数・使っているジョブ数つき。"""
    db = _db(api)
    return [{"id": w["id"], "name": w["name"],
             "color": _TEAM_COLOR_PALETTE[i] if i < len(_TEAM_COLOR_PALETTE) else _TEAM_COLOR_OVERFLOW,
             "tasks": len(db.list_workflow_tasks(w["id"])), "jobs": db.workflow_usage_count(w["id"])}
            for i, w in enumerate(db.list_workflows())]


@handler("add_workflow")
def add_workflow(api, name):
    return _db(api).add_workflow(name)


@handler("rename_workflow")
def rename_workflow(api, workflow_id, name):
    _db(api).rename_workflow(workflow_id, name)
    return True


@handler("duplicate_workflow")
def duplicate_workflow(api, workflow_id):
    return _db(api).duplicate_workflow(workflow_id)


@handler("workflow_usage")
def workflow_usage(api, workflow_id):
    return _db(api).workflow_usage_count(workflow_id)


@handler("delete_workflow")
def delete_workflow(api, workflow_id):
    db = _db(api)
    count = db.workflow_usage_count(workflow_id)
    if count > 0:
        raise ApiError(
            tr("{entity_label}は {usage_count} 件から参照されているため削除できません。",
               entity_label=tr("このワークフロー"), usage_count=count), "in_use")
    db.delete_workflow(workflow_id)
    return True


@handler("reorder_workflows")
def reorder_workflows(api, ordered_ids):
    _db(api).reorder_workflows(ordered_ids)
    return True


# -- グラフ（ノードビュー・テーブルビュー共通のデータ） ------------------------------------------

@handler("workflow_graph")
def workflow_graph(api, workflow_id):
    """1つのワークフローの内容。ノードの座標（自動整列）・エッジ・疑似ノード・最短日数・テーブルの行順も含む。"""
    db = _db(api)
    _workflow(db, workflow_id)
    teams = db.list_teams()
    colors = team_color_map(teams)
    tasks = db.list_workflow_tasks(workflow_id)
    deps = db.list_task_dependencies(workflow_id)
    templates = db.list_dependency_templates(workflow_id)
    positions = compute_combined_layout(tasks, deps, templates)
    depth = compute_task_depths(tasks, deps)
    names = {t["id"]: t["name"] for t in tasks}
    nodes = [{
        "id": t["id"], "name": t["name"], "team_id": t["team_id"], "team_name": t["team_name"],
        "color": colors.get(t["team_id"], "#cbc9c2"), "days": t["default_days"],
        "x": positions[t["id"]][0], "y": positions[t["id"]][1],
    } for t in tasks]
    edges = [{
        "id": d["id"], "pred": d["predecessor_task_id"], "succ": d["successor_task_id"],
        "type": d["dep_type"], "lag": d["lag_days"], "label": format_dependency_kind(d["dep_type"], d["lag_days"]),
    } for d in deps]
    tpl = [{
        "id": t["id"], "task_id": t["workflow_task_id"], "task_name": t["task_name"],
        "workflow_id": t["depends_on_workflow_id"], "workflow_name": t["depends_on_workflow_name"],
        "target_id": t["depends_on_workflow_task_id"], "target_name": t["depends_on_task_name"],
        "x": positions[("template", t["id"])][0], "y": positions[("template", t["id"])][1],
    } for t in templates if ("template", t["id"]) in positions]
    # テーブルビューの行順: 依存の深さ→名前（ノードビューの整列と同じ）。先行タスクの表記つき
    preds = {}
    for d in deps:
        preds.setdefault(d["successor_task_id"], []).append(d)
    rows = []
    for t in sorted(tasks, key=lambda t: (depth[t["id"]], t["name"])):
        pred_text = [names[d["predecessor_task_id"]] + (tr("（{kind}）", kind=k) if (k := format_dependency_kind(d["dep_type"], d["lag_days"])) else "")
                     for d in preds.get(t["id"], []) if d["predecessor_task_id"] in names]
        rows.append({"id": t["id"], "preds": sorted(pred_text)})
    return {
        "id": workflow_id, "nodes": nodes, "edges": edges, "templates": tpl,
        "min_duration": compute_workflow_min_duration(tasks, deps), "rows": rows,
        "teams": [{"id": t["id"], "name": t["name"]} for t in teams],
        "workflows": [{"id": w["id"], "name": w["name"]} for w in db.list_workflows()],
    }


@handler("workflow_tasks_of")
def workflow_tasks_of(api, workflow_id):
    """依存テンプレートのダイアログの、依存先タスクの選択肢。"""
    db = _db(api)
    _workflow(db, workflow_id)
    return [{"id": t["id"], "name": t["name"]} for t in db.list_workflow_tasks(workflow_id)]


# -- タスク ---------------------------------------------------------------------------------------

def _check_task_fields(name, team_id, days):
    name = normalize_name(name or "")
    if not name or team_id is None:
        raise ApiError(tr("タスク名とチームを指定してください。"))
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 9999:
        raise ApiError(tr("所要日数は 1〜9999 の整数で入力してください。"))
    return name


def _apply_predecessors(db, workflow_id, task_id, wanted):
    """先行タスクの集合を、実際の依存に反映する（追加分・削除分の差分だけ）。循環になる追加は止める。"""
    deps = db.list_task_dependencies(workflow_id)
    valid = {t["id"] for t in db.list_workflow_tasks(workflow_id)} - {task_id}
    wanted = set(wanted or []) & valid
    current = {d["predecessor_task_id"]: d["id"] for d in deps if d["successor_task_id"] == task_id}
    for pred in wanted - set(current):
        if would_create_cycle(deps, pred, task_id):
            raise ApiError(tr("この依存関係を追加すると循環依存になるため、追加できません。"), "cycle")
        dep_id = db.add_task_dependency(workflow_id, pred, task_id)
        deps.append({"id": dep_id, "predecessor_task_id": pred, "successor_task_id": task_id})
    for pred in set(current) - wanted:
        db.delete_task_dependency(current[pred])


@handler("add_workflow_task")
def add_workflow_task(api, workflow_id, name, team_id, days, predecessors=None, repair=False):
    db = _db(api)
    _workflow(db, workflow_id)
    name = _check_task_fields(name, team_id, days)
    result = {}

    def change():
        result["id"] = db.add_workflow_task(workflow_id, name, team_id, days)
        _apply_predecessors(db, workflow_id, result["id"], predecessors)

    _with_milestone_repair(db, tr("タスク「{name}」を追加", name=name), tr("この依存関係の追加"), change, repair)
    return result["id"]


@handler("update_workflow_task")
def update_workflow_task(api, workflow_id, task_id, name, team_id, days, predecessors=None, repair=False):
    db = _db(api)
    _workflow(db, workflow_id)
    name = _check_task_fields(name, team_id, days)

    def change():
        db.update_workflow_task(task_id, name, team_id, days)
        _apply_predecessors(db, workflow_id, task_id, predecessors)

    _with_milestone_repair(db, tr("タスク「{name}」を編集", name=name), tr("この依存関係の追加"), change, repair)
    return True


@handler("workflow_items_usage")
def workflow_items_usage(api, task_ids):
    """削除しようとしているタスクが、ジョブ設定・依存から参照されている合計件数（削除の確認に使う）。"""
    db = _db(api)
    return sum(db.workflow_task_usage_count(t) for t in task_ids)


@handler("delete_workflow_items")
def delete_workflow_items(api, workflow_id, task_ids=(), edge_ids=(), template_ids=()):
    """選んだタスク・依存・依存テンプレートをまとめて削除する（1回の Undo）。確認は画面が済ませている。
    削除するタスクの前後関係は橋渡しで繋ぎ直す（A→B→C で B を消すと A→C）。複数のタスクは1件ずつ順に処理する。"""
    db = _db(api)
    _workflow(db, workflow_id)
    with db.undo_group("選択した項目を削除"):
        for tid in template_ids:
            db.delete_dependency_template(tid)
        for eid in edge_ids:
            db.delete_task_dependency(eid)
        for task_id in task_ids:
            deps = db.list_task_dependencies(workflow_id)
            preds = [d["predecessor_task_id"] for d in deps if d["successor_task_id"] == task_id]
            succs = [d["successor_task_id"] for d in deps if d["predecessor_task_id"] == task_id]
            for d in deps:
                if task_id in (d["predecessor_task_id"], d["successor_task_id"]):
                    db.delete_task_dependency(d["id"])
            db.delete_workflow_task(task_id)  # このタスクを対象とする依存テンプレートも連鎖して消える
            existing = {(d["predecessor_task_id"], d["successor_task_id"]) for d in db.list_task_dependencies(workflow_id)}
            for p in preds:
                for s in succs:
                    if (p, s) not in existing and p != s:
                        db.add_task_dependency(workflow_id, p, s)
                        existing.add((p, s))
    return True


# -- 依存（エッジ） ------------------------------------------------------------------------------

@handler("add_edge")
def add_edge(api, workflow_id, pred_id, succ_id, repair=False):
    db = _db(api)
    _workflow(db, workflow_id)
    deps = db.list_task_dependencies(workflow_id)
    if pred_id == succ_id or any(d["predecessor_task_id"] == pred_id and d["successor_task_id"] == succ_id for d in deps):
        return None  # 自分自身・既にある依存は何もしない（旧デスクトップ版と同じ）
    if would_create_cycle(deps, pred_id, succ_id):
        raise ApiError(tr("この依存関係を追加すると循環依存になるため、追加できません。"), "cycle")
    result = {}

    def change():
        result["id"] = db.add_task_dependency(workflow_id, pred_id, succ_id)

    _with_milestone_repair(db, tr("依存関係を追加"), tr("この依存関係の追加"), change, repair)
    return result["id"]


@handler("reconnect_edge")
def reconnect_edge(api, workflow_id, edge_id, succ_id, repair=False):
    """線の先（後続のタスク）を別のタスクへ付け替える（線を掴んで別のノードの入力の丸で離したとき）。
    元の依存を消して新しい依存を足すのを1回の Undo にまとめる。種別（FS/SS）・ラグはそのまま引き継ぐ。
    返り値は新しい依存の id。付け替える先が今と同じなら何もしない（None）。"""
    db = _db(api)
    _workflow(db, workflow_id)
    current = db.get_task_dependency(edge_id)
    if current is None or current["workflow_id"] != workflow_id:
        raise ApiError(tr("依存関係が見つかりません"))
    pred_id = current["predecessor_task_id"]
    if succ_id == current["successor_task_id"]:
        return None
    if succ_id == pred_id:
        raise ApiError(tr("この依存関係は既に存在するか、不正です"))
    others = [d for d in db.list_task_dependencies(workflow_id) if d["id"] != edge_id]
    if any(d["predecessor_task_id"] == pred_id and d["successor_task_id"] == succ_id for d in others):
        raise ApiError(tr("この依存関係は既に存在するか、不正です"))
    if would_create_cycle(others, pred_id, succ_id):
        raise ApiError(tr("この依存関係を追加すると循環依存になるため、追加できません。"), "cycle")
    result = {}

    def change():
        db.delete_task_dependency(edge_id)
        result["id"] = db.add_task_dependency(workflow_id, pred_id, succ_id, current["dep_type"], current["lag_days"])

    _with_milestone_repair(db, tr("依存関係を付け替え"), tr("この依存関係の付け替え"), change, repair)
    return result["id"]


@handler("update_edge")
def update_edge(api, dependency_id, dep_type, lag_days):
    db = _db(api)
    if dep_type not in ("FS", "SS"):
        raise ApiError(f"unknown type: {dep_type}")
    if isinstance(lag_days, bool) or not isinstance(lag_days, int) or abs(lag_days) > MAX_LAG_DAYS:
        raise ApiError(tr("ラグは {max} 営業日以内の整数で入力してください。", max=MAX_LAG_DAYS))
    current = db.get_task_dependency(dependency_id)
    if current is None:
        raise ApiError(tr("依存関係が見つかりません"))
    if (dep_type, lag_days) == (current["dep_type"], current["lag_days"]):
        return False  # 変更なし。Undo に空の項目を積まない
    db.update_task_dependency(dependency_id, dep_type, lag_days)
    return True


# -- 依存テンプレート -----------------------------------------------------------------------------

def _check_template(db, workflow_id, task_id, target_workflow_id, target_task_id):
    if None in (task_id, target_workflow_id, target_task_id):
        raise ApiError(tr("すべての項目を選択してください。"))
    if target_workflow_id == workflow_id:
        raise ApiError(tr("自分自身のワークフローには依存できません。"))


@handler("add_template")
def add_template(api, workflow_id, task_id, target_workflow_id, target_task_id):
    db = _db(api)
    _check_template(db, workflow_id, task_id, target_workflow_id, target_task_id)
    return db.add_dependency_template(workflow_id, task_id, target_workflow_id, target_task_id)


@handler("update_template")
def update_template(api, workflow_id, template_id, task_id, target_workflow_id, target_task_id):
    db = _db(api)
    _check_template(db, workflow_id, task_id, target_workflow_id, target_task_id)
    db.update_dependency_template(template_id, task_id, target_workflow_id, target_task_id)
    return True
