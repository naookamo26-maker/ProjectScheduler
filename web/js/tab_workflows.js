// ワークフロー設計タブ（旧デスクトップ版の tab_workflows.py の置き換え。データと規則は webapp/workflows.py）。
// 左にワークフローの一覧、右に「ノードビュー」「テーブルビュー」。どちらも同じデータへの入り口で、一方の編集は他方にも反映される。
// 選んでいるワークフロー・ビュー・選択中の項目は state.workflows に持ち、Undo で戻す UI 状態に含める。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { infoDialog, showDialog, showError } from "./actions.js";
import { tr } from "./i18n.js";
import { state, update, useStore } from "./store.js";
import { Select, RepairDialog } from "./tab_jobs.js";
import { NodeView, keyOf } from "./workflow_graph.js";
import { Icon } from "./icons.js";

const NEW_TEAM = "__new_team__";

// ---- 部品 ---------------------------------------------------------------------------------------

function Menu({ at, items, close }) {
  useEffect(() => {
    const away = (e) => { if (!e.target.closest(".ctxmenu")) close(); };
    const esc = (e) => { if (e.key === "Escape") close(); };
    document.addEventListener("mousedown", away, true); document.addEventListener("keydown", esc, true);
    return () => { document.removeEventListener("mousedown", away, true); document.removeEventListener("keydown", esc, true); };
  }, []);
  const style = { left: `${Math.min(at.x, window.innerWidth - 200)}px`, top: `${Math.min(at.y, window.innerHeight - 40 * items.length)}px` };
  return html`<div class="ctxmenu" role="menu" style=${style}>${items.map((it, i) => it === "-" ? html`<div class="ctx-sep" key=${i}></div>`
    : html`<button key=${i} class="ctx-item" disabled=${it.disabled} onClick=${() => { close(); it.run(); }}>${it.label}</button>`)}</div>`;
}

// タスクの追加・編集。名前・担当チーム（その場でチームも作れる）・所要日数・先行タスク（複数）
function TaskDialog({ options, close }) {
  const o = options;
  const [name, setName] = useState(o.initial.name);
  const [team, setTeam] = useState(o.initial.team_id == null ? (o.teams[0] ? o.teams[0].id : NEW_TEAM) : o.initial.team_id);
  const [days, setDays] = useState(o.initial.days);
  const [preds, setPreds] = useState(new Set(o.initial.preds));
  const [newName, setNewName] = useState("");
  const [newLines, setNewLines] = useState("1");
  const [error, setError] = useState("");
  const toggle = (id) => setPreds((cur) => { const n = new Set(cur); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const ok = async () => {
    let teamId = team;
    if (team === NEW_TEAM) { // その場でチームを作る
      try { teamId = await call("add_team", [newName.trim() || null, Number(newLines) || 1]); } catch (e) { setError(e.message); return; }
    }
    close({ name: name.trim(), team_id: Number(teamId), days: Number(days), preds: [...preds] });
  };
  const teamOptions = o.teams.map((t) => ({ value: t.id, label: t.name })).concat([{ value: NEW_TEAM, label: tr("＋ 新しいチームを追加...") }]);
  return html`<div class="body">
      <div class="row"><label for="td-name">${tr("タスク名")}</label><input id="td-name" type="text" value=${name} onInput=${(e) => setName(e.target.value)} /></div>
      <div class="row"><label>${tr("担当チーム")}</label><${Select} value=${team} options=${teamOptions} onChange=${(v) => setTeam(v === NEW_TEAM ? v : Number(v))} /></div>
      ${team === NEW_TEAM && html`<div class="row sub"><label for="td-nt">${tr("チーム名:")}</label><input id="td-nt" type="text" value=${newName} onInput=${(e) => setNewName(e.target.value)} />
        <label for="td-nl">${tr("同時ライン数:")}</label><input id="td-nl" type="number" min="1" max="999" value=${newLines} onInput=${(e) => setNewLines(e.target.value)} /></div>`}
      <div class="row"><label for="td-days">${tr("所要日数")}</label><input id="td-days" type="number" min="1" max="9999" value=${days} onInput=${(e) => setDays(e.target.value)} /></div>
      <div class="row top"><label>${tr("先行タスク（このタスクの前に完了が必要）")}</label>
        <div class="checklist">${o.others.map((t) => html`<label key=${t.id}><input type="checkbox" checked=${preds.has(t.id)} onChange=${() => toggle(t.id)} /> ${t.name}</label>`)}</div></div>
      ${error && html`<div class="form-error" role="alert">${error}</div>`}
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button><button class="btn primary" onClick=${ok}>OK</button></div>`;
}

// 依存関係の種別とラグ。設定を一文で言い直して見せる
function hintText(kind, lag) {
  if (kind === "FS") {
    if (lag === 0) return tr("先行タスクの完了後に後続タスクを開始する。");
    return lag > 0 ? tr("先行タスクの完了後 {lag} 営業日空けてから後続タスクを開始する。", { lag }) : tr("先行タスクの完了より {lag} 営業日早く後続タスクを開始できる。", { lag: -lag });
  }
  if (lag === 0) return tr("先行タスクの開始と同時に後続タスクを開始する。");
  return lag > 0 ? tr("先行タスクの開始から {lag} 営業日空けてから後続タスクを開始する。", { lag }) : tr("先行タスクの開始より {lag} 営業日早く後続タスクを開始できる。", { lag: -lag });
}

function EdgeDialog({ options, close }) {
  const [kind, setKind] = useState(options.type);
  const [lag, setLag] = useState(String(options.lag));
  const n = Number.isInteger(Number(lag)) && lag !== "" ? Number(lag) : 0;
  return html`<div class="body">
      <div class="row"><label>${tr("依存関係")}</label><span>${options.pred} → ${options.succ}</span></div>
      <div class="row"><label>${tr("種別")}</label><${Select} value=${kind} onChange=${setKind}
        options=${[{ value: "FS", label: tr("完了 → 開始（FS）") }, { value: "SS", label: tr("開始 → 開始（SS）") }]} /></div>
      <div class="row"><label for="ed-lag">${tr("ラグ")}</label><input id="ed-lag" type="number" value=${lag} onInput=${(e) => setLag(e.target.value)} /> ${tr(" 営業日")}</div>
      <p class="hint">${hintText(kind, n)}</p></div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${() => close({ type: kind, lag: n })}>OK</button></div>`;
}

// 依存テンプレート: このワークフローのタスク → 依存先ワークフロー → 依存先タスク（カスケード）
function TemplateDialog({ options, close }) {
  const o = options;
  const [task, setTask] = useState(o.initial.task_id);
  const [wf, setWf] = useState(o.initial.workflow_id);
  const [target, setTarget] = useState(o.initial.target_id);
  const [targets, setTargets] = useState(o.initial.targets || []);
  useEffect(() => {
    let live = true;
    call("workflow_tasks_of", [wf]).then((r) => { if (!live) return; setTargets(r); if (!r.some((t) => t.id === target)) setTarget(r[0] ? r[0].id : null); }).catch(() => {});
    return () => { live = false; };
  }, [wf]);
  const num = (v) => (v === "" ? null : Number(v));
  return html`<div class="body">
      <div class="row"><label>${tr("このワークフローのタスク")}</label><${Select} value=${task} options=${o.tasks.map((t) => ({ value: t.id, label: t.name }))} onChange=${(v) => setTask(num(v))} /></div>
      <div class="row"><label>${tr("依存先ワークフロー")}</label><${Select} value=${wf} options=${o.workflows.map((w) => ({ value: w.id, label: w.name }))} onChange=${(v) => setWf(num(v))} /></div>
      <div class="row"><label>${tr("依存先タスク")}</label><${Select} value=${target} options=${targets.map((t) => ({ value: t.id, label: t.name }))} onChange=${(v) => setTarget(num(v))} /></div></div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${() => close({ task_id: task, workflow_id: wf, target_id: target })}>OK</button></div>`;
}

// ---- タブ ---------------------------------------------------------------------------------------

export function WorkflowsTab() {
  const s = useStore();
  const ws = s.workflows;
  const setWs = (patch) => update({ workflows: { ...state.workflows, ...patch } });
  const [list, setList] = useState(null);
  const [g, setG] = useState(null);
  const [menu, setMenu] = useState(null);
  const [dragId, setDragId] = useState(null);
  const fitRef = useRef(null);
  const keepLayout = useRef(false);

  const loadList = () => call("workflow_list").then(setList).catch((e) => showError(e));
  useEffect(() => { loadList(); }, [s.dataRevision]);
  const wfId = list && list.some((w) => w.id === ws.wf) ? ws.wf : (list && list[0] ? list[0].id : null);
  const loadGraph = () => (wfId == null ? Promise.resolve(setG(null)) : call("workflow_graph", [wfId]).then(setG).catch((e) => showError(e)));
  useEffect(() => { loadGraph(); }, [wfId, s.dataRevision]);
  useEffect(() => { if (list && wfId !== ws.wf) setWs({ wf: wfId, sel: [] }); }, [wfId]);

  const reloadAll = async () => { await loadList(); await loadGraph(); };
  const sel = (ws.sel || []).filter((k) => !g || exists(g, k));
  const setSel = (next) => setWs({ sel: next });

  // 変更を送る。マイルストーンの整合性の確認が要るときは、確認したあと調整つきで送り直す。成功したら true
  const act = async (name, args, title = tr("変更できません")) => {
    try { const r = await call(name, args); await reloadAll(); return { ok: true, value: r }; } catch (e) {
      if (e.code === "milestone_repair") {
        const yes = await showDialog({ title: tr("マイルストーンの整合性を調整"), component: RepairDialog, options: { plan: e.data.plan, text: e.message } });
        if (yes) { try { const r = await call(name, [...args, true]); await reloadAll(); return { ok: true, value: r }; } catch (e2) { await showError(e2, title); } }
      } else await showError(e, e.code === "cycle" ? tr("循環依存") : title);
      await reloadAll();
      return { ok: false };
    }
  };

  // ---- ワークフロー一覧 ----
  const askName = (title, value) => showDialog({ title, input: { value, placeholder: tr("ワークフロー名:") },
    buttons: [{ label: tr("キャンセル"), value: null }, { label: "OK", value: "__input__", primary: true }] });
  const addWorkflow = async () => {
    const name = await askName(tr("ワークフローを追加"), "");
    if (name == null || !name.trim()) return;
    const r = await act("add_workflow", [name], tr("追加できません"));
    if (r.ok) setWs({ wf: r.value, sel: [] });
  };
  const renameWorkflow = async (w) => {
    const name = await askName(tr("ワークフロー名を変更"), w.name);
    if (name == null || !name.trim() || name === w.name) return;
    await act("rename_workflow", [w.id, name], tr("変更できません"));
  };
  const duplicateWorkflow = async () => {
    if (wfId == null) return infoDialog(tr("複製"), tr("複製する行を選択してください。"));
    const r = await act("duplicate_workflow", [wfId]);
    if (r.ok) setWs({ wf: r.value, sel: [] });
    return undefined;
  };
  const deleteWorkflow = async () => {
    if (wfId == null) return infoDialog(tr("削除"), tr("削除する行を選択してください。"));
    await act("delete_workflow", [wfId], tr("削除できません"));
    return undefined;
  };
  const dropOn = async (targetId) => {
    if (dragId == null || dragId === targetId) return;
    const ids = list.map((w) => w.id).filter((id) => id !== dragId);
    ids.splice(ids.indexOf(targetId), 0, dragId);
    setDragId(null);
    await act("reorder_workflows", [ids]);
  };

  // ---- タスク・依存・テンプレートの編集（ノードビュー・テーブルビュー共通） ----
  const taskFlow = async (task) => {
    if (!g.teams.length) await infoDialog(tr("チーム未登録"), tr("先にチームを1つ以上登録してください（このダイアログからも追加できます）。"));
    let initial = task
      ? { name: task.name, team_id: task.team_id, days: task.days, preds: g.edges.filter((e) => e.succ === task.id).map((e) => e.pred) }
      : { name: "", team_id: null, days: 1, preds: [] };
    for (;;) {
      const v = await showDialog({ title: task ? tr("タスクを編集") : tr("タスクを追加"), component: TaskDialog,
        options: { initial, teams: g.teams, others: g.nodes.filter((n) => !task || n.id !== task.id) } });
      if (!v) return;
      const r = task ? await act("update_workflow_task", [wfId, task.id, v.name, v.team_id, v.days, v.preds])
        : await act("add_workflow_task", [wfId, v.name, v.team_id, v.days, v.preds], tr("追加できません"));
      if (r.ok) { if (!task) setSel([keyOf("t", r.value)]); return; }
      initial = { ...v };
    }
  };
  const edgeFlow = async (edge) => {
    const name = (id) => (g.nodes.find((n) => n.id === id) || {}).name || "?";
    const v = await showDialog({ title: tr("依存関係を編集"), component: EdgeDialog, options: { pred: name(edge.pred), succ: name(edge.succ), type: edge.type, lag: edge.lag } });
    if (v) await act("update_edge", [edge.id, v.type, v.lag]);
  };
  const templateFlow = async (tpl) => {
    if (!g.nodes.length) return infoDialog(tr("タスク未登録"), tr("先にこのワークフローにタスクを1つ以上追加してください。"));
    const others = g.workflows.filter((w) => w.id !== wfId);
    if (!others.length) return infoDialog(tr("依存先ワークフローがありません"), tr("他のワークフローを先に作成してください。"));
    const wf0 = tpl ? tpl.workflow_id : others[0].id;
    let initial = tpl ? { task_id: tpl.task_id, workflow_id: tpl.workflow_id, target_id: tpl.target_id } : { task_id: g.nodes[0].id, workflow_id: wf0, target_id: null };
    for (;;) {
      const v = await showDialog({ title: tpl ? tpl.title || tr("依存テンプレートを編集") : tr("依存テンプレートを追加"), component: TemplateDialog,
        options: { initial, tasks: g.nodes, workflows: others } });
      if (!v) return undefined;
      if (v.target_id == null) { await showError(new Error(tr("すべての項目を選択してください。")), tr("入力エラー")); initial = v; continue; }
      const r = tpl ? await act("update_template", [wfId, tpl.id, v.task_id, v.workflow_id, v.target_id])
        : await act("add_template", [wfId, v.task_id, v.workflow_id, v.target_id], tr("追加できません"));
      if (r.ok) return undefined;
      initial = v;
    }
  };

  // 選んでいる項目（タスク・依存・テンプレート）をまとめて削除する。参照されているタスクは件数を示して確認する
  const deleteSelected = async (keys = sel) => {
    const ids = (kind) => keys.filter((k) => k.startsWith(kind + ":")).map((k) => Number(k.slice(2)));
    const tasks = ids("t"); const edges = ids("e"); const tpls = ids("p");
    if (!tasks.length && !edges.length && !tpls.length) return;
    if (tasks.length) {
      const usage = await call("workflow_items_usage", [tasks]).catch(() => 0);
      if (usage > 0) {
        const body = tasks.length === 1
          ? tr("このタスクは {usage} 件のジョブ設定/依存関係から参照されています。削除すると、それらの参照も削除されます。続行しますか？", { usage })
          : tr("選択した{n_nodes}件のタスクは、合計{usage}件のジョブ設定/依存関係から参照されています。削除すると、それらの参照も削除されます。続行しますか？", { n_nodes: tasks.length, usage });
        const yes = await showDialog({ title: tr("削除の確認"), body, buttons: [{ label: tr("キャンセル"), value: false }, { label: tr("削除"), value: true, primary: true }] });
        if (!yes) return;
      }
    }
    keepLayout.current = true;  // 削除では、残るノードを並べ直さない（どれを消したか分かるように）
    const r = await act("delete_workflow_items", [wfId, tasks, edges, tpls], tr("削除できません"));
    if (r.ok) setSel([]); else keepLayout.current = false;
  };
  // 線を掴んで外した依存の解除（接続だけを直し、ノードの配置は変えない）
  const disconnect = async (edgeId) => {
    keepLayout.current = true;
    const r = await act("delete_workflow_items", [wfId, [], [edgeId], []], tr("削除できません"));
    if (r.ok) setSel(sel.filter((k) => k !== keyOf("e", edgeId))); else keepLayout.current = false;
  };

  // 線の先を別のタスクへ付け替える（解除と接続を1回の Undo で。ノードの配置は変えない）。付け替えた線を選んだままにする
  const reconnect = async (edgeId, succ) => {
    keepLayout.current = true;
    const r = await act("reconnect_edge", [wfId, edgeId, succ]);
    if (r.ok && r.value != null) setSel([...sel.filter((k) => k !== keyOf("e", edgeId)), keyOf("e", r.value)]);
    else if (!r.ok) keepLayout.current = false;
  };
  const connect = async (from, to) => { await act("add_edge", [wfId, from, to]); };
  const open = (kind, id) => {
    if (kind === "t") return taskFlow(g.nodes.find((n) => n.id === id));
    if (kind === "e") return edgeFlow(g.edges.find((e) => e.id === id));
    return templateFlow(g.templates.find((t) => t.id === id));
  };
  const showMenu = (at, target) => {
    const items = [];
    if (!target) items.push({ label: tr("タスクを追加..."), run: () => taskFlow(null) }, { label: tr("依存テンプレートを追加..."), run: () => templateFlow(null) });
    else {
      items.push({ label: target.kind === "e" ? tr("種別・ラグを編集...") : tr("編集..."), run: () => open(target.kind, target.id) },
        { label: tr("削除"), run: () => deleteSelected([...new Set([...sel, keyOf(target.kind, target.id)])]) });
    }
    setMenu({ at, items });
  };

  if (!list) return html`<div class="workflows"></div>`;
  const view = ws.view;
  const selectedRow = (kind) => sel.find((k) => k.startsWith(kind + ":"));
  const nodeName = (id) => (g.nodes.find((n) => n.id === id) || {}).name || "";

  // 表の上の操作（追加・編集・削除）。kind: "t"（タスク）/ "p"（依存テンプレート）。行を選んでいないときは編集・削除を押せない
  const tableTools = (kind, add) => {
    const k = selectedRow(kind);
    return html`<div class="toolbar">
      <button class="btn small primary" onClick=${add}><${Icon} name="plus" size=${13} />${tr("追加")}</button>
      <button class="btn small" disabled=${!k} onClick=${() => k && open(kind, Number(k.slice(2)))}><${Icon} name="edit" size=${13} />${tr("編集...")}</button>
      <button class="btn small danger" disabled=${!k} onClick=${() => k && deleteSelected([k])}><${Icon} name="trash" size=${13} />${tr("削除")}</button></div>`;
  };
  // 表の見出し: 題・件数のラベル・薄い説明の2段
  const panelHead = (title, n, note, tools, tpl) => html`<header class="wt-head">
    <div class="wt-title"><h3>${title}<span class=${"wt-count" + (tpl ? " tpl" : "")}>${n}</span></h3><p>${note}</p></div>${tools}</header>`;
  const wfColor = (id) => ((list || []).find((w) => w.id === id) || {}).color;

  const tableView = g && html`<div class="wtables">
    <section class="bpanel">${panelHead(tr("タスク一覧"), g.nodes.length, tr("上流→下流の順に表示"), tableTools("t", () => taskFlow(null)))}
      <div class="bbody"><table class="btable wtable"><colgroup><col class="w-no" /><col class="w-name" /><col class="w-team" /><col class="w-days" /><col /></colgroup>
        <thead><tr><th class="c">#</th><th>${tr("タスク名")}</th><th>${tr("担当チーム")}</th><th class="c">${tr("所要日数")}</th><th>${tr("先行タスク")}</th></tr></thead>
        <tbody>${g.rows.length === 0 ? html`<tr class="wt-empty"><td colspan="5">${tr("タスクはありません")}</td></tr>`
          : g.rows.map((r, i) => { const n = g.nodes.find((x) => x.id === r.id); return html`<tr key=${r.id} class=${"task-row" + (sel.includes(keyOf("t", r.id)) ? " selected" : "")}
          style=${{ "--tc": n.color }} onClick=${() => setSel([keyOf("t", r.id)])} onDblClick=${() => open("t", r.id)}>
          <td class="c"><span class="wt-no">${i + 1}</span></td>
          <td class="strong">${n.name}</td>
          <td><span class="wt-team" title=${n.team_name}><i class="dot"></i><span class="t">${n.team_name}</span></span></td>
          <td class="c"><span class="wt-days">${tr("{default_days}日", { default_days: n.days })}</span></td>
          <td class="wt-preds">${r.preds.length ? r.preds.map((p) => html`<span class="wt-pred">${p}</span>`) : html`<span class="wt-none">—</span>`}</td></tr>`; })}</tbody></table></div></section>
    <section class="bpanel tpl">${panelHead(tr("依存テンプレート"), g.templates.length, tr("他のワークフローに依存するときの、既定のタスクの対応"), tableTools("p", () => templateFlow(null)), true)}
      <div class="bbody"><table class="btable wtable tpl"><colgroup><col class="w-name2" /><col class="w-arrow" /><col /><col /></colgroup>
        <thead><tr><th>${tr("このワークフローのタスク")}</th><th></th><th>${tr("依存先ワークフロー")}</th><th>${tr("依存先タスク")}</th></tr></thead>
        <tbody>${g.templates.length === 0 ? html`<tr class="wt-empty"><td colspan="4">${tr("依存テンプレートはありません")}</td></tr>`
          : g.templates.map((t) => html`<tr key=${t.id} class=${"tpl-row" + (sel.includes(keyOf("p", t.id)) ? " selected" : "")}
          onClick=${() => setSel([keyOf("p", t.id)])} onDblClick=${() => open("p", t.id)}>
          <td class="strong">${nodeName(t.task_id)}</td>
          <td class="c wt-arrow"><${Icon} name="arrow_left" size=${14} /></td>
          <td><span class="wt-wf" title=${t.workflow_name}><i class="dot" style=${{ background: wfColor(t.workflow_id) }}></i><span class="t">${t.workflow_name}</span></span></td>
          <td class="strong">${t.target_name}</td></tr>`)}</tbody></table></div></section></div>`;

  const current = list.find((w) => w.id === wfId);
  // 選んだワークフローの内容（g）を読み込んでいる間は、名前だけを出して中身は空けておく（案内や前のワークフローの図を出さない）
  return html`<div class="workflows">
    <aside class="wlist section card"><header class="section-head list-head">
      <h3>${tr("ワークフロー")}</h3><span class="count">${list.length}</span>
      <div class="toolbar">
        <button class="btn primary" onClick=${addWorkflow} title=${tr("追加")}><${Icon} name="plus" size=${15} /></button>
        <button class="btn" onClick=${duplicateWorkflow} title=${tr("複製")}><${Icon} name="copy" size=${15} /></button>
        <button class="btn danger" onClick=${deleteWorkflow} title=${tr("削除")}><${Icon} name="trash" size=${15} /></button></div></header>
      <ul>${list.map((w) => html`<li key=${w.id} class=${"wl-item" + (w.id === wfId ? " selected" : "")} draggable="true"
        onClick=${() => setWs({ wf: w.id, sel: [] })} onDblClick=${() => renameWorkflow(w)}
        onDragStart=${() => setDragId(w.id)} onDragOver=${(e) => e.preventDefault()} onDrop=${() => dropOn(w.id)}>
        <i class="dot" style=${{ background: w.color }}></i>
        <span class="wl-text"><span class="wl-name">${w.name}</span>
          <span class="wl-meta">${tr("{tasks} タスク", { tasks: w.tasks })} · ${tr("{n} ジョブ", { n: w.jobs })}</span></span></li>`)}</ul></aside>
    <section class="wmain section card">
      ${wfId == null ? html`<div class="empty-state"><h2>${tr("ワークフロー設計")}</h2><p class="wguide">${tr("左のリストからワークフローを選択するか、「＋追加」で新規作成してください。")}</p></div>`
        : !g || g.id !== wfId ? html`<header class="wmain-head loading">
            <h2><i class="dot" style=${{ background: current && current.color }}></i>${current && current.name}</h2></header>`
        : html`<header class="wmain-head">
            <h2><i class="dot" style=${{ background: current && current.color }}></i>${current && current.name}</h2>
            <span class="chip static"><${Icon} name="layers" size=${12} />${tr("{tasks} タスク", { tasks: g.nodes.length })}</span>
            ${g.nodes.length > 0 && html`<span class="chip static"><${Icon} name="clock" size=${12} />${tr("最短{days}日", { days: g.min_duration })}</span>`}
            ${g.templates.length > 0 && html`<span class="chip static tpl"><${Icon} name="workflow" size=${12} />${tr("依存テンプレート")} ${g.templates.length}</span>`}
            <div class="wviews seg" role="tablist">
            ${[["node", tr("ノードビュー"), "workflow"], ["table", tr("テーブルビュー"), "jobs"]].map(([v, label, icon]) => html`<button role="tab" class=${"asubtab" + (view === v ? " active" : "")} aria-selected=${view === v}
              onClick=${() => setWs({ view: v })}><${Icon} name=${icon} size=${13} />${label}</button>`)}</div></header>
          ${view === "node"
            ? html`<${NodeView} g=${g} sel=${sel} onSelect=${setSel} onConnect=${connect} onDisconnect=${disconnect} onReconnect=${reconnect} keepLayout=${keepLayout} onOpen=${open} onMenu=${showMenu} onDelete=${() => deleteSelected()} onFitKey=${fitRef} />`
            : tableView}`}
    </section>
    ${menu && html`<${Menu} at=${menu.at} items=${menu.items} close=${() => setMenu(null)} />`}
  </div>`;
}

function exists(g, key) {
  const id = Number(key.slice(2));
  if (key.startsWith("t:")) return g.nodes.some((n) => n.id === id);
  if (key.startsWith("e:")) return g.edges.some((e) => e.id === id);
  return g.templates.some((t) => t.id === id);
}
