"use strict";

// ---- Python との橋渡し -------------------------------------------------
// pywebview（WebView2）なら window.pywebview.api.call、
// --browser なら /api/<名前> へのPOST。どちらも {result} か {error} が返る。
async function api(name, ...args) {
  let r;
  if (window.pywebview && window.pywebview.api) {
    r = await window.pywebview.api.call(name, args);
  } else {
    const res = await fetch("/api/" + name, { method: "POST", body: JSON.stringify(args) });
    r = await res.json();
  }
  if (r.error) {
    toast(r.error, "error");
    throw new Error(r.error);
  }
  return r.result;
}

function waitBridge() {
  if (location.protocol !== "file:" || (window.pywebview && window.pywebview.api)) return Promise.resolve();
  return new Promise((ok) => window.addEventListener("pywebviewready", ok, { once: true }));
}

// ---- 状態 ------------------------------------------------------------
const S = {
  snap: null,
  wf: new Map(), ms: new Map(), teams: new Map(),
  selected: null,
  filter: { q: "", workflow: new Set(), milestone: new Set(), tag: new Set() },
  group: "",
};

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind;
  t.textContent = msg;
  document.getElementById("toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "error" ? 5000 : 2800);
}

// ---- 表示用の小物 -------------------------------------------------------
function wfPill(id) {
  const w = S.wf.get(id);
  return w ? `<span class="pill wf-${w.color}">${esc(w.name)}</span>` : "";
}
function msCell(id) {
  const m = S.ms.get(id);
  if (!m) return `<span class="muted">（未設定）</span>`;
  return `<div class="ms" title="${esc(m.name)}（${m.end_date}）"><span class="ms-name">${esc(m.name)}</span><span class="ms-date">${m.end_date}</span></div>`;
}
function prioBadge(p) {
  if (!p) return `<span class="muted">—</span>`;
  return `<span class="prio ${p === 1 ? "p1" : p === 2 ? "p2" : ""}">${p}</span>`;
}
function tagChips(text) {
  const tags = (text || "").split(",").map((s) => s.trim()).filter(Boolean);
  return tags.length ? `<div class="tags">${tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>` : "";
}

// ---- ジョブ一覧 ---------------------------------------------------------
let jobs;

function jobColumns() {
  const wfValues = S.snap.workflows.map((w) => ({ label: w.name, value: w.id }));
  const msValues = [{ label: "（未設定）", value: 0 }].concat(
    S.snap.milestones.map((m) => ({ label: `${m.name}（${m.end_date}）`, value: m.id })));
  return [
    { title: "ジョブ名", field: "name", minWidth: 150, widthGrow: 2.6, editor: "input",
      formatter: (c) => `<span class="jname">${esc(c.getValue())}</span>` },
    { title: "ワークフロー", field: "workflow_id", minWidth: 128, widthGrow: 1.6, editor: "list",
      editorParams: { values: wfValues }, formatter: (c) => wfPill(c.getValue()),
      sorter: (a, b) => S.wf.get(a).name.localeCompare(S.wf.get(b).name, "ja") },
    { title: "マイルストーン", field: "milestone_id", minWidth: 130, widthGrow: 2, editor: "list",
      editorParams: { values: msValues }, formatter: (c) => msCell(c.getValue()),
      sorter: (a, b) => msDate(a).localeCompare(msDate(b)) },
    { title: "優先度", field: "priority", width: 76, hozAlign: "center", editor: "number",
      editorParams: { min: 0, max: 999 }, formatter: (c) => prioBadge(c.getValue()),
      sorter: (a, b) => (a || 1e9) - (b || 1e9),
      headerTooltip: "小さいほど先に進めます。— は未指定（最後に回ります）" },
    { title: "タグ", field: "tags_text", minWidth: 70, widthGrow: 1, editor: "input",
      formatter: (c) => tagChips(c.getValue()), headerTooltip: "カンマ区切りで複数付けられます" },
    { title: "タスク", field: "tasks_active", width: 96, headerSort: true,
      formatter: (c) => {
        const d = c.getRow().getData();
        const n = Math.max(d.tasks_active, 1);
        const off = d.tasks_total - d.tasks_active;
        return `<div class="prog" title="完了 ${d.done}・進行中 ${d.in_progress}・未着手 ${d.tasks_active - d.done - d.in_progress}${off ? `・実行しない ${off}` : ""}">
          <span class="prog-text">${d.tasks_active}${off ? `<span class="muted"> / ${d.tasks_total}</span>` : ""} 件${d.done ? `・完了 ${d.done}` : ""}</span>
          <div class="bar"><div class="done" style="width:${(d.done / n) * 100}%"></div><div class="run" style="width:${(d.in_progress / n) * 100}%"></div></div></div>`;
      } },
    { title: "依存", field: "deps_out", width: 90, headerSort: false,
      formatter: (c) => {
        const d = c.getRow().getData();
        if (!d.deps_out && !d.deps_in) return `<span class="muted">—</span>`;
        return `<div class="deps"><span title="このジョブが待っているジョブ ${d.deps_out} 件">⟵ ${d.deps_out}</span><span title="このジョブを待っているジョブ ${d.deps_in} 件">⟶ ${d.deps_in}</span></div>`;
      } },
  ];
}
const msDate = (id) => (S.ms.get(id) ? S.ms.get(id).end_date : "9999");


function rowData(j) {
  return { ...j, milestone_id: j.milestone_id || 0, tags_text: j.tags.join(", ") };
}

function buildJobs() {
  jobs = new Tabulator("#jobs-table", {
    data: S.snap.jobs.map(rowData),
    index: "id",
    layout: "fitColumns",
    height: "100%",
    selectableRows: 1,
    // 選択はシングルクリック、編集はダブルクリック（選ぶつもりで値を変えてしまわないため）
    editTriggerEvent: "dblclick",
    placeholder: "条件に合うジョブがありません",
    columns: jobColumns(),
    initialSort: [{ column: "name", dir: "asc" }],
    groupHeader: groupHeader,
  });
  const built = new Promise((ok) => jobs.on("tableBuilt", ok));
  jobs.on("rowClick", (e, row) => selectJob(row.getData().id));
  jobs.on("cellEdited", async (cell) => {
    const id = cell.getRow().getData().id;
    const field = { milestone_id: "default_milestone_id", tags_text: "tags" }[cell.getField()] || cell.getField();
    try { await api("update_job", id, field, cell.getValue()); } catch (e) { /* 元に戻すため読み直す */ }
    await refresh();
  });
  jobs.on("dataFiltered", (f, rows) => {
    document.getElementById("job-count").textContent =
      rows.length === S.snap.jobs.length ? `${rows.length} 件` : `${rows.length} / ${S.snap.jobs.length} 件`;
  });
  return built;
}

function groupHeader(value, count) {
  if (S.group === "workflow_id") {
    const w = S.wf.get(value);
    return `<span class="pill wf-${w.color}" style="margin:0">${esc(w.name)}</span><span>${count} 件</span>`;
  }
  const m = S.ms.get(value);
  return m ? `${esc(m.name)}<span>${m.end_date}・${count} 件</span>` : `（マイルストーン未設定）<span>${count} 件</span>`;
}

function applyGroup() {
  // まとめに使った列は、どの行も見出しと同じ値になるので隠す
  jobs.getColumn("workflow_id")[S.group === "workflow_id" ? "hide" : "show"]();
  jobs.getColumn("milestone_id")[S.group === "milestone_id" ? "hide" : "show"]();
  if (!S.group) jobs.setGroupBy(false);
  else {
    jobs.setGroupBy(S.group);
    const order = S.group === "workflow_id"
      ? S.snap.workflows.map((w) => w.id)
      : S.snap.milestones.map((m) => m.id).concat([0]);
    jobs.setGroupValues([order]);
  }
  jobs.redraw(true);  // 列を隠した・戻した分、残りの列幅を計算し直す
}

// ---- 絞り込み -----------------------------------------------------------
function renderFilters() {
  const jobsAll = S.snap.jobs;
  const count = (key) => { const m = new Map(); jobsAll.forEach((j) => key(j).forEach((k) => m.set(k, (m.get(k) || 0) + 1))); return m; };
  const wfN = count((j) => [j.workflow_id]);
  const msN = count((j) => [j.milestone_id || 0]);
  const tagN = count((j) => j.tags);

  const group = (label, set, items) => {
    if (!items.length) return "";
    return `<div class="fgroup"><span class="fgroup-label">${label}</span>${items.map((it) =>
      `<span class="chip ${set.has(it.key) ? "on" : ""}" data-set="${label}" data-key="${esc(it.key)}">${it.html}<span class="n">${it.n}</span></span>`).join("")}</div>`;
  };
  const html =
    group("ワークフロー", S.filter.workflow, S.snap.workflows.map((w) => ({ key: w.id, n: wfN.get(w.id) || 0, html: `<span class="dot wf-${w.color}"></span>${esc(w.name)}` }))) +
    group("マイルストーン", S.filter.milestone, S.snap.milestones.map((m) => ({ key: m.id, n: msN.get(m.id) || 0, html: esc(m.name) }))
      .concat(msN.get(0) ? [{ key: 0, n: msN.get(0), html: "（未設定）" }] : [])) +
    group("タグ", S.filter.tag, [...tagN.keys()].sort().map((t) => ({ key: t, n: tagN.get(t), html: esc(t) }))) +
    (anyFilter() ? `<button class="clear-link" id="clear-filters">絞り込みを解除</button>` : "");
  const el = document.getElementById("filters");
  el.innerHTML = html;
  el.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => {
    const set = { "ワークフロー": S.filter.workflow, "マイルストーン": S.filter.milestone, "タグ": S.filter.tag }[c.dataset.set];
    const key = c.dataset.set === "タグ" ? c.dataset.key : Number(c.dataset.key);
    set.has(key) ? set.delete(key) : set.add(key);
    renderFilters(); applyFilter();
  }));
  const clr = document.getElementById("clear-filters");
  if (clr) clr.addEventListener("click", () => {
    S.filter.workflow.clear(); S.filter.milestone.clear(); S.filter.tag.clear();
    renderFilters(); applyFilter();
  });
}
const anyFilter = () => S.filter.workflow.size || S.filter.milestone.size || S.filter.tag.size;

function applyFilter() {
  const f = S.filter;
  const q = f.q.trim().toLowerCase();
  jobs.setFilter((d) =>
    (!f.workflow.size || f.workflow.has(d.workflow_id)) &&
    (!f.milestone.size || f.milestone.has(d.milestone_id)) &&
    (!f.tag.size || d.tags.some((t) => f.tag.has(t))) &&
    (!q || d.name.toLowerCase().includes(q) || d.tags_text.toLowerCase().includes(q)));
}

// ---- 選択と詳細 ---------------------------------------------------------
let tasks;

async function selectJob(id, { scroll = false } = {}) {
  S.selected = id;
  jobs.deselectRow();
  const row = id != null ? jobs.getRow(id) : null;
  if (!row) { renderEmpty(); return; }
  row.select();
  if (scroll) jobs.scrollToRow(row, "center", false).catch(() => {});
  const detail = await api("job_detail", id);
  renderDetail(row.getData(), detail);
}

function renderEmpty() {
  if (tasks) { tasks.destroy(); tasks = null; }
  document.getElementById("detail").innerHTML = `<div class="empty">左の一覧からジョブを選んでください</div>`;
}

function renderDetail(job, d) {
  const ov = d.tasks.filter((t) => t.days || t.milestone_id || t.team_id || t.pin || !t.active).length;
  const active = d.tasks.filter((t) => t.active);
  const done = active.filter((t) => t.status === "done").length;
  const run = active.filter((t) => t.status === "in_progress").length;
  const m = S.ms.get(job.milestone_id);
  const depList = (arr) => arr.length
    ? `<div class="dep-list">${arr.map((x) => `<button class="dep-chip" data-job="${x.job_id}">${esc(x.name)}</button>`).join("")}</div>`
    : `<div class="none">なし</div>`;

  const el = document.getElementById("detail");
  if (tasks) { tasks.destroy(); tasks = null; }
  el.innerHTML = `
    <div class="d-head">
      <h2 class="d-title">${esc(job.name)}</h2>
      <div class="d-meta">${wfPill(job.workflow_id)}<span class="sep">|</span>
        <span>締切 <b>${m ? esc(m.name) : "（未設定）"}</b>${m ? ` <span class="muted">${m.end_date}</span>` : ""}</span>
        <span class="sep">|</span><span>優先度 ${prioBadge(job.priority)}</span>
        ${job.tags.length ? `<span class="sep">|</span>${tagChips(job.tags_text)}` : ""}</div>
    </div>
    <div class="stats">
      <div class="stat"><div class="stat-v">${active.length}<span class="muted" style="font-size:12px"> / ${d.tasks.length}</span></div><div class="stat-l">実行するタスク</div></div>
      <div class="stat ok"><div class="stat-v">${done}</div><div class="stat-l">完了</div></div>
      <div class="stat run"><div class="stat-v">${run}</div><div class="stat-l">進行中</div></div>
      <div class="stat ovs"><div class="stat-v">${ov}</div><div class="stat-l">上書きのあるタスク</div></div>
    </div>
    <div class="section">
      <h3>タスク <span class="legend"><span class="ov-mark"></span>このジョブだけ変えている値</span></h3>
      <div id="tasks-table"></div>
    </div>
    <div class="section">
      <h3>依存ジョブ</h3>
      <div class="deps-grid">
        <div class="dep-box"><h4>⟵ このジョブが待っている</h4>${depList(d.depends_on)}</div>
        <div class="dep-box"><h4>⟶ このジョブを待っている</h4>${depList(d.dependents)}</div>
      </div>
    </div>`;
  el.querySelectorAll(".dep-chip").forEach((b) => b.addEventListener("click", () => {
    const id = Number(b.dataset.job);
    if (!jobs.getRow(id) || !jobs.getRows("active").some((r) => r.getData().id === id)) {
      S.filter.workflow.clear(); S.filter.milestone.clear(); S.filter.tag.clear(); S.filter.q = "";
      document.getElementById("search").value = ""; renderFilters(); applyFilter();
    }
    selectJob(id, { scroll: true });
  }));
  buildTasks(job, d.tasks);
}

const STATUS = { todo: "未着手", in_progress: "進行中", done: "完了" };

function buildTasks(job, rows) {
  const jm = S.ms.get(job.milestone_id);
  const msValues = [{ label: `（既定: ${jm ? jm.name : "未設定"}）`, value: 0 }].concat(
    S.snap.milestones.map((m) => ({ label: `${m.name}（${m.end_date}）`, value: m.id })));
  const data = rows.map((t) => ({ ...t, days: t.days || 0, milestone_id: t.milestone_id || 0, team_id: t.team_id || 0, pin: t.pin || "", status: t.status || "todo" }));
  tasks = new Tabulator("#tasks-table", {
    data, index: "id", layout: "fitColumns", headerSortClickElement: "icon",
    rowFormatter: (r) => r.getElement().classList.toggle("row-off", !r.getData().active),
    columns: [
      { title: "タスク", field: "name", minWidth: 96, widthGrow: 2, headerSort: false,
        formatter: (c) => `<span class="tname">${esc(c.getValue())}</span>` },
      { title: "チーム", field: "team_id", minWidth: 78, widthGrow: 1.4, headerSort: false, editor: "list",
        formatter: (c) => { const t = c.getRow().getData(); return t.team_id ? `<span class="ov">${esc(S.teams.get(t.team_id))}</span>` : `<span class="def">${esc(t.default_team)}</span>`; },
        editorParams: (c) => ({ values: [{ label: `（既定: ${c.getRow().getData().default_team}）`, value: 0 }]
          .concat(S.snap.teams.map((t) => ({ label: t.name, value: t.id }))) }) },
      { title: "日数", field: "days", width: 56, hozAlign: "right", headerSort: false, editor: "number", editorParams: { min: 0, max: 999 },
        formatter: (c) => { const t = c.getRow().getData(); return t.days ? `<span class="ov" title="既定 ${t.default_days}日">${t.days}日</span>` : `<span class="def">${t.default_days}日</span>`; } },
      { title: "締切", field: "milestone_id", minWidth: 76, widthGrow: 1.4, headerSort: false, editor: "list", editorParams: { values: msValues },
        formatter: (c) => { const v = c.getValue(); return v ? `<span class="ov" title="${esc(S.ms.get(v).end_date)}">${esc(S.ms.get(v).name)}</span>` : `<span class="def">既定</span>`; } },
      { title: "開始固定", field: "pin", width: 90, headerSort: false, editor: "date",
        formatter: (c) => c.getValue() ? `<span class="ov">${c.getValue()}</span>` : `<span class="def">—</span>` },
      { title: "状態", field: "status", width: 70, headerSort: false, editor: "list",
        // 今の画面と同じ制限: 実行しない（無効）で未着手のタスクは、状態を変えられない
        editable: (c) => { const t = c.getRow().getData(); return t.active || t.status !== "todo"; },
        cellClick: (e, c) => { const t = c.getRow().getData(); if (!t.active && t.status === "todo") toast("実行しないタスクの状態は変えられません。先に「実行」をオンにしてください"); },
        editorParams: { values: Object.entries(STATUS).map(([value, label]) => ({ value, label })) },
        formatter: (c) => `<span class="st ${c.getValue()}">${STATUS[c.getValue()]}</span>` },
      { title: "実行", field: "active", width: 50, hozAlign: "center", headerSort: false,
        formatter: (c) => `<span class="toggle ${c.getValue() ? "on" : ""}" title="${c.getValue() ? "このジョブで実行する" : "このジョブでは実行しない"}"></span>`,
        cellClick: async (e, c) => {
          const t = c.getRow().getData();
          // 進行中・完了のタスクを「実行しない」にはできない（先に未着手へ戻す）
          if (t.active && t.status !== "todo") { toast("進行中・完了のタスクは「実行しない」にできません。先に状態を未着手に戻してください"); return; }
          await saveTask(job.id, t.id, "is_active", !c.getValue());
        } },
    ],
  });
  tasks.on("cellEdited", (cell) => {
    const field = { days: "override_days", pin: "start_pin_date" }[cell.getField()] || cell.getField();
    saveTask(job.id, cell.getRow().getData().id, field, cell.getValue());
  });
}

async function saveTask(jobId, taskId, field, value) {
  try {
    const r = await api("update_task", jobId, taskId, field, value);
    if (r && r.milestone_cascaded && r.milestone_cascaded.length)
      toast(`後のタスク ${r.milestone_cascaded.length} 件の締切を、整合が取れるよう繰り下げました`);
    if (r && r.milestone_raised) toast("前のタスクより早い締切は選べないため、締切を繰り下げました");
  } catch (e) { /* 読み直して元に戻す */ }
  await refresh();
}

// ---- 読み直し ------------------------------------------------------------
async function refresh(selectId) {
  const snap = await api("snapshot");
  setSnap(snap);
  if (!jobs) await buildJobs();
  else {
    const scroll = jobs.rowManager.element.scrollTop;
    await jobs.replaceData(snap.jobs.map(rowData));
    jobs.rowManager.element.scrollTop = scroll;
  }
  renderFilters(); applyFilter(); applyGroup();
  const id = selectId !== undefined ? selectId : (snap.selected_job_id ?? S.selected);
  await selectJob(id, { scroll: selectId !== undefined });
  updateToolbar();
}

function setSnap(snap) {
  S.snap = snap;
  S.wf = new Map(snap.workflows.map((w) => [w.id, w]));
  S.ms = new Map(snap.milestones.map((m) => [m.id, m]));
  S.teams = new Map(snap.teams.map((t) => [t.id, t.name]));
}

function updateToolbar() {
  const u = document.getElementById("undo"), r = document.getElementById("redo"), s = document.getElementById("save");
  u.disabled = !S.snap.undo; u.title = S.snap.undo ? `元に戻す: ${S.snap.undo} (Ctrl+Z)` : "元に戻す (Ctrl+Z)";
  r.disabled = !S.snap.redo; r.title = S.snap.redo ? `やり直す: ${S.snap.redo} (Ctrl+Y)` : "やり直す (Ctrl+Y)";
  s.classList.toggle("dirty", S.snap.dirty);
  document.getElementById("dup").disabled = S.selected == null;
  document.getElementById("del").disabled = S.selected == null;
}

// ---- 操作 ------------------------------------------------------------
async function doUndo() { if (S.snap.undo) { const id = await api("do_undo"); toast(`元に戻しました: ${S.snap.undo}`); await refresh(id); } }
async function doRedo() { if (S.snap.redo) { const id = await api("do_redo"); toast(`やり直しました: ${S.snap.redo}`); await refresh(id); } }
async function doSave() { await api("save"); toast("保存しました"); await refresh(); }

function bind() {
  document.getElementById("undo").onclick = doUndo;
  document.getElementById("redo").onclick = doRedo;
  document.getElementById("save").onclick = doSave;
  document.getElementById("add").onclick = async () => { const id = await api("add_job"); await refresh(id); };
  document.getElementById("dup").onclick = async () => { if (S.selected != null) { const id = await api("duplicate_job", S.selected); await refresh(id); } };
  document.getElementById("del").onclick = async () => {
    if (S.selected == null) return;
    const name = jobs.getRow(S.selected).getData().name;
    const n = await api("job_usage_count", S.selected);
    const msg = n ? `「${name}」を削除します。\n他のジョブとの依存 ${n} 件も一緒に消えます。よろしいですか？` : `「${name}」を削除しますか？`;
    if (!confirm(msg)) return;
    await api("delete_job", S.selected); S.selected = null; await refresh(null);
  };
  document.getElementById("search").addEventListener("input", (e) => { S.filter.q = e.target.value; applyFilter(); });
  document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("on", x === b));
    S.group = b.dataset.group; applyGroup();
  }));
  document.getElementById("theme").onclick = () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("theme", root.dataset.theme); } catch (e) { /* 保存できなくても動く */ }
  };
  document.addEventListener("keydown", (e) => {
    const inField = /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName);
    if (!(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    if (k === "s") { e.preventDefault(); doSave(); }
    else if (!inField && k === "z" && !e.shiftKey) { e.preventDefault(); doUndo(); }
    else if (!inField && (k === "y" || (k === "z" && e.shiftKey))) { e.preventDefault(); doRedo(); }
    else if (k === "f") { e.preventDefault(); document.getElementById("search").focus(); }
  });
}

(async function start() {
  try { const t = localStorage.getItem("theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) { /* 既定のまま */ }
  const p = new URLSearchParams(location.search);
  if (p.get("theme")) document.documentElement.dataset.theme = p.get("theme");
  bind();
  await waitBridge();
  await refresh();
  if (p.get("select")) {
    const j = S.snap.jobs.find((x) => x.name === p.get("select"));
    if (j) await selectJob(j.id, { scroll: true });
  }
  if (p.get("group")) document.querySelector(`.seg button[data-group="${p.get("group")}"]`).click();
  updateToolbar();
  document.body.dataset.ready = "1";
})();
