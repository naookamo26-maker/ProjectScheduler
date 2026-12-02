// ガントチャートタブ（旧デスクトップ版の tab_gantt.py の置き換え。表示の部分。編集・計画の確定は次の段階）。
// 日程の計算は Python 側のワーカー（webapp/schedule_worker.py）が別スレッドで行い、終わると
// schedule_updated の知らせが届く。このタブはそのたびにデータを受け取り直す。
import { html, useEffect, useMemo, useRef, useState } from "../vendor/preact-htm.module.js";
import { call, onEvent } from "./bridge.js";
import { showDialog, showError } from "./actions.js";
import { ContextMenu, TaskEditor } from "./gantt_editor.js";
import { tr } from "./i18n.js";
import { createGantt } from "./gantt_canvas.js";
import { ganttCache, state, update, useStore } from "./store.js";
import { FilterPopover, FilterRow, NONE, splitTags } from "./tab_jobs.js";
import { Icon } from "./icons.js";
import { isTextEntry, letterKey } from "./keys.js";
import { Popover } from "./popover.js";
import { planLabels, runPlanAction } from "./plan_actions.js";

// 受け取ったデータ。タブを行き来しても、内容が変わっていなければ送り直さず、作り直さない
// 受け取った最新の結果。再計算の間も前の結果（チャート・警告文・件数の文）を見せ続けるために持つ（store.js）
const cache = ganttCache;

const SIDE_MIN = 220;
const SIDE_MAX = 640;

const PREF_NAMES = ["gantt/grouping", "gantt/order", "gantt/descending", "gantt/arrows", "gantt/density"];
const DENSITIES = ["normal", "compact", "overview"];

// 前回の並びを保ったまま、今の顔ぶれ（fresh＝今の規則での並び）に合わせる（gui/gantt_row_order.py の keep_order）。
// 前回もあったジョブは前回の順のまま、消えたジョブは除き、新しいジョブは今の並びで直前にあるジョブの後ろへ。
function keepOrder(previous, fresh) {
  const present = new Set(fresh);
  const result = previous.filter((k) => present.has(k));
  const placed = new Set(result);
  let before = null;
  for (const key of fresh) {
    if (!placed.has(key)) { result.splice(before == null ? 0 : result.indexOf(before) + 1, 0, key); placed.add(key); }
    before = key;
  }
  return result;
}

const emptyFilter = () => ({ workflow: new Set(), team: new Set(), tag: new Set(), taskTag: new Set(), q: "", late: false });

function Side({ gantt, selected, focusTeams, setFocusTeams, onSelectTask, onClear, editor }) {
  const statusText = [tr("未着手"), tr("進行中"), tr("完了")];
  const info = selected.length === 1 ? selected[0] : null;
  if (selected.length > 1) { // 複数選択（編集は次の段階）。選んだタスクの一覧
    return html`<div class="gside-body">
      <h3>${tr("選択中の{n}件のタスク", { n: selected.length })}</h3>
      <div class="side-actions"><button class="btn" onClick=${onClear}>${tr("選択を外す")}</button></div>
      ${editor}
      <div class="link-list">${selected.slice(0, 40).map((d) => html`<button class="link" key=${d.i} onClick=${() => onSelectTask(d.i)}>${d.task}<span class="x"> — ${d.job} (${d.start})</span></button>`)}</div>
    </div>`;
  }
  if (!info) {
    const model = gantt && gantt.model;
    if (!model) return html`<div class="gside-body"></div>`;
    const teamCount = new Map();
    for (let i = 0; i < model.n; i++) teamCount.set(model.T[i], (teamCount.get(model.T[i]) || 0) + 1);
    const late = gantt.rows.filter((j) => model.jobLate[j]).length;
    const maxCount = Math.max(1, ...teamCount.values());
    return html`<div class="gside-body">
      <h3 class="side-project">${model.data.project}</h3>
      <div class="big-stats">
        <div class="stat"><div class="stat-v">${model.n.toLocaleString()}</div><div class="stat-l">${tr("タスク")}</div></div>
        <div class=${"stat" + (late ? " bad" : " good")}><div class="stat-v">${late.toLocaleString()}</div><div class="stat-l">${tr("間に合わないジョブ")}</div></div>
      </div>
      <h3 class="side-h">${tr("チーム")}<span class="side-hint">${tr("乗せると強調・押すと固定")}</span></h3>
      <div class="legend">${model.data.teams.map((t, k) => html`<button class=${"legend-item" + (focusTeams.size && !focusTeams.has(k) ? " off" : "") + (focusTeams.has(k) ? " on" : "")}
        key=${k} onClick=${() => { const n = new Set(focusTeams); if (n.has(k)) n.delete(k); else n.add(k); setFocusTeams(n); }}
        onMouseEnter=${() => gantt && gantt.setPreviewTeam(k)} onMouseLeave=${() => gantt && gantt.setPreviewTeam(-1)}>
        <span class="sw" style=${{ background: t.color }}></span><span class="legend-name">${t.name}</span><span class="n">${(teamCount.get(k) || 0).toLocaleString()}</span>
        <span class="legend-bar"><i style=${{ width: `${(100 * (teamCount.get(k) || 0)) / maxCount}%`, background: t.color }}></i></span></button>`)}</div>
      <div class="hint-box"><kbd>Ctrl</kbd>+${tr("ホイール")}　<kbd>A</kbd> ${tr("全体")}　<kbd>F</kbd> ${tr("選択中のタスクにズーム")}　<kbd>Esc</kbd> ${tr("選択を外す")}</div>
    </div>`;
  }
  const link = (l) => html`<button class="link" key=${l.i} onClick=${() => onSelectTask(l.i)}>
    <span class="link-task">${l.task}</span><span class="x">${l.job} · ${l.start}</span></button>`;
  const links = (title, list) => html`<div class="side-card">
    <h3 class="side-h">${title}<span class="count">${list.length}</span></h3>
    <div class="link-list">${list.length ? list.map(link) : html`<span class="none">${tr("なし")}</span>`}</div></div>`;
  return html`<div class="gside-body">
    <div class="sel-head" style=${{ "--tc": info.teamColor }}>
      <div class="sub">${info.job}</div>
      <h3 class="task-title">${info.task}</h3>
      <div class="sel-meta">
        <span class="team-tag"><i class="sw" style=${{ background: info.teamColor }}></i>${info.team}</span>
        <span>${info.workflow}</span>
        <span class="sel-range">${info.start} 〜 ${info.end}</span>
      </div>
    </div>
    <div class=${"side-card deadline" + (info.overrun > 0 ? " bad" : "")}>
      <span class="k">${tr("締切")}</span><span class="v">${info.milestone ? info.milestone.name : "—"}</span>
      ${info.milestone ? html`<span class="date">${info.milestone.date}</span>` : null}
      ${info.overrun > 0 ? html`<span class="late">${tr("マイルストーンの締切を{overrun_days}日超過", { overrun_days: info.overrun })}</span>` : null}
    </div>
    ${editor}
    ${links(tr("このタスクが待っているタスク"), info.preds)}
    ${links(tr("このタスクを待っているタスク"), info.succs)}
    <div class="side-actions"><button class="btn" onClick=${onClear}>${tr("選択を外す")}</button></div>
  </div>`;
}

export function GanttTab() {
  const s = useStore();
  const host = useRef(null);
  const ganttRef = useRef(null);
  const [prefs, setPrefs] = useState(null);
  const [lateOpen, setLateOpen] = useState(false);   // ツールバーの「間に合わない」の箱
  const [viewOpen, setViewOpen] = useState(false);   // ツールバーの「表示」の箱                 // 並び・依存の矢印（利用者ごとに覚える）
  const [view, setView] = useState(null);                   // gantt_view の結果
  const [tick, setTick] = useState(0);                      // 計算が終わった・内容が変わった合図
  const [filter, setFilter] = useState(emptyFilter);
  const [filterOpen, setFilterOpen] = useState(false);
  const [focusTeams, setFocusTeams] = useState(new Set());
  const [stale, setStale] = useState(false);                // 行が選んだ並び順どおりでない
  const [shown, setShown] = useState({ tasks: 0, jobs: 0 });
  const orderRef = useRef({ key: null, keys: [] });        // 前回の並び（編集の後も保つ）
  const [resortTick, setResortTick] = useState(0);
  const [selected, setSelected] = useState([]);             // 選んでいるタスクの詳細（複数なら一覧）
  const [note, setNote] = useState("");                     // 編集のあとの注意書き（他に動いたタスクの件数など）
  const [ratio, setRatio] = useState(null);                 // 配置（0〜100%）の表示中の値
  const modifierRef = useRef("shift");                      // バーをドラッグするときに押すキー（オプション）
  const pendingRef = useRef([]);                            // 書き込んだあと、再計算の結果を待っている編集（続けて編集しても失わない）
  const actionsRef = useRef({});                            // キャンバスの操作から呼ぶ（常に最新の関数）
  const highlightTimer = useRef(0);
  const [editData, setEditData] = useState(null);           // 選んだタスクの編集の欄（gantt_task_rows）
  const [menu, setMenu] = useState(null);                   // 右クリックメニュー {at, data}
  const [side, setSide] = useState({ width: 330, collapsed: false }); // 右の欄の幅・折りたたみ（利用者ごとに覚える）
  const sideRef = useRef(side);

  // キャンバスは1回だけ作る
  useEffect(() => {
    const g = createGantt(host.current, {
      onDensity: (d) => setPref({ density: d }),  // 図の中の操作（俯瞰でのダブルクリック・F）で標準に戻したとき
      onSelect: (list) => {
        const m = g.model;
        update({ selectedTasks: list.map((i) => [m.data.jobs[m.J[i]].key, m.data.tasks.k[i]]) });
        setSelected(list.map((i) => g.describe(i)));
      },
      onMove: (m) => actionsRef.current.move(m),
      onResize: (r) => actionsRef.current.resize(r),
      onBodyPressed: () => actionsRef.current.clearHighlight(),
      onContextMenu: (at) => actionsRef.current.contextMenu(at),
      onOpen: () => actionsRef.current.openEditor(),
      getModifier: () => modifierRef.current,
    });
    ganttRef.current = g;
    if (window.__ps) window.__ps.gantt = g; // 自動テスト・デバッグ用
    return () => g.destroy();
  }, []);

  // バーをドラッグするときに押すキー（オプション）
  useEffect(() => {
    const load = () => call("get_options").then((o) => {
      const v = o.values; modifierRef.current = v.gantt_drag_modifier;
      if (ganttRef.current) {
        ganttRef.current.setLabelOptions({
          name: v.gantt_bar_show_name, days: v.gantt_bar_show_days, slack: v.gantt_bar_show_slack, period: v.gantt_bar_show_period,
          team: v.gantt_bar_show_team, milestone: v.gantt_bar_show_milestone, dayCount: v.gantt_bar_day_count,
        });
      }
    }).catch(() => {});
    load();
    return onEvent((e) => { if (e.type === "settings_changed") load(); });
  }, []);

  // 並び・依存の矢印を、覚えていたものから戻す
  useEffect(() => {
    call("get_ui_prefs", [PREF_NAMES]).then((p) => setPrefs({
      grouping: ["all", "workflow", "dependency"].includes(p["gantt/grouping"]) ? p["gantt/grouping"] : "all",
      order: ["start", "end", "milestone", "priority"].includes(p["gantt/order"]) ? p["gantt/order"] : "start",
      descending: p["gantt/descending"] === "true",
      arrows: ["none", "selected", "all"].includes(p["gantt/arrows"]) ? p["gantt/arrows"] : "selected",
      density: DENSITIES.includes(p["gantt/density"]) ? p["gantt/density"] : "normal",
    })).catch(() => setPrefs({ grouping: "all", order: "start", descending: false, arrows: "selected", density: "normal" }));
  }, []);
  // 右の欄の幅・折りたたみを、覚えていたものから戻す
  useEffect(() => {
    call("get_ui_prefs", [["gantt/side_width", "gantt/side_collapsed"]]).then((p) => {
      const w = Number(p["gantt/side_width"]);
      const next = { width: w >= SIDE_MIN && w <= SIDE_MAX ? w : 330, collapsed: p["gantt/side_collapsed"] === "true" };
      sideRef.current = next; setSide(next);
    }).catch(() => {});
  }, []);
  // 編集の欄を開く（たたんでいれば広げて）、最初の入力欄へ移る
  const openEditor = () => {
    if (side.collapsed) saveSide({ ...side, collapsed: false });
    setTimeout(() => {
      const el = document.querySelector(".gside .editor input:not(:disabled), .gside .editor select:not(:disabled)");
      if (el) el.focus();
    }, 60);
  };
  const saveSide = (next) => {
    sideRef.current = next; setSide(next);
    call("set_ui_prefs", [{ "gantt/side_width": String(Math.round(next.width)), "gantt/side_collapsed": String(next.collapsed) }]).catch(() => {});
  };
  // 境目をドラッグして幅を変える（動かしている間は表示だけ変え、離したときに覚える）
  const startResize = (e) => {
    e.preventDefault();
    const x0 = e.clientX; const w0 = sideRef.current.width;
    const move = (ev) => { const w = Math.min(SIDE_MAX, Math.max(SIDE_MIN, w0 + (x0 - ev.clientX))); sideRef.current = { ...sideRef.current, width: w }; setSide(sideRef.current); };
    const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); saveSide(sideRef.current); };
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  };
  const prefsRef = useRef(null);
  prefsRef.current = prefs;
  const setPref = (patch) => {
    // 続けて選び直しても前の変更を失わないよう、最新の値に重ねる（再描画を待たない）
    const next = { ...prefsRef.current, ...patch };
    prefsRef.current = next;
    setPrefs(next);
    call("set_ui_prefs", [{
      "gantt/grouping": next.grouping, "gantt/order": next.order,
      "gantt/descending": String(next.descending), "gantt/arrows": next.arrows, "gantt/density": next.density,
    }]).catch(() => {});
  };

  // 日程の計算が終わったら、データを受け取り直す
  useEffect(() => onEvent((e) => { if (e.type === "schedule_updated") setTick((n) => n + 1); }), []);

  // データを受け取る（内容が変わっていなければ、データは送られてこない）
  useEffect(() => {
    if (!prefs) return undefined;
    let live = true;
    call("gantt_view", [cache.revision, prefs.grouping, prefs.order, prefs.descending])
      .then((r) => {
        if (!live) return;
        if (r.payload) { cache.payload = r.payload; cache.revision = r.revision; }
        if (r.state === "fresh") { cache.errors = r.errors || ""; cache.summary = r.summary || ""; }
        // 計算中は、前のチャートと警告文を残す（続けて編集しても、チャートや警告の帯が消えて画面ががくつかない）。
        // エラーのときだけ捨てる
        if (r.state === "error") { cache.payload = null; cache.revision = null; cache.errors = ""; cache.summary = ""; }
        // どの並びの選択肢で受け取った結果か（選択肢を変えた直後は、古い並びの結果がまだ表示されている）
        setView({ ...r, opts: `${prefs.grouping}|${prefs.order}|${prefs.descending}` });
      })
      .catch((e) => showError(e));
    return () => { live = false; };
  }, [prefs && prefs.grouping, prefs && prefs.order, prefs && prefs.descending, s.dataRevision, tick]);

  // 表示する行（並び・絞り込み）を決めて、キャンバスへ渡す
  useEffect(() => {
    const g = ganttRef.current;
    const payload = cache.payload;
    if (!g || !view || view.state !== "fresh" || !payload) return;
    const first = !g.model;
    if (first || view.payload) g.load(payload);
    // 並びは、選び直したときと「並べ直す」を押したときだけ変える。ほかは前回の並びを保つ
    const prev = orderRef.current;
    const keep = prev.key === view.opts && prev.keys.length && prev.resort === resortTick;
    const keys = keep ? keepOrder(prev.keys, view.order) : view.order;
    orderRef.current = { key: view.opts, keys, resort: resortTick };
    setStale(keep && keys.some((k, n) => k !== view.order[n]));
    const model = g.model;
    const jobIndex = new Map(payload.jobs.map((j, n) => [j.key, n]));
    // 絞り込み: ワークフロー・ジョブ タグ・タスク タグ・ジョブ名・間に合わないジョブ（ジョブ単位）、チーム（タスク単位）
    const q = filter.q.trim().toLowerCase();
    const jobs = [];
    for (const key of keys) {
      const j = jobIndex.get(key);
      if (j == null) continue;
      const job = payload.jobs[j];
      const tags = splitTags(job.tags); const taskTags = splitTags(job.task_tags);
      if (filter.workflow.has(job.wf)) continue;
      if (!(tags.length ? tags : [NONE]).some((t) => !filter.tag.has(t))) continue;
      if (!(taskTags.length ? taskTags : [NONE]).some((t) => !filter.taskTag.has(t))) continue;
      if (q && !job.name.toLowerCase().includes(q)) continue;
      if (filter.late && !model.jobLate[j]) continue;
      jobs.push(j);
    }
    const mask = new Uint8Array(model.n);
    for (let i = 0; i < model.n; i++) mask[i] = filter.team.has(model.T[i]) ? 0 : 1;
    g.setRows(jobs, mask);
    let count = 0;
    for (const j of g.rows) for (const i of model.byJob[j]) if (mask[i]) count++;
    setShown({ tasks: count, jobs: g.rows.length });
    if (first) g.fit(); // 全体表示になるのは、初めて描くときと A キーだけ（作り直しても表示位置は保つ）
    // 選んでいたタスクを戻す（編集の後は、選んだバーが見えるようにスクロールする）
    // 書き込んだ編集のうち、この結果（再計算）に反映されたもの。rev は書き込んだあとのDBの版で、結果の版以前なら反映済み
    const resultRev = Number(String(view.revision).split(":")[1]);
    const done = view.payload ? pendingRef.current.filter((e) => e.rev <= resultRev) : [];
    pendingRef.current = pendingRef.current.filter((e) => !done.includes(e));
    const edit = done.length ? {
      before: done[0].before, edited: new Set(done.flatMap((e) => [...e.edited])),
      note: done.map((e) => e.note).join(""), adjusted: done.reduce((n, e) => n + e.adjusted, 0),
    } : null;
    const sel = state.selectedTasks.map(([j, k]) => g.indexOf(j, k)).filter((i) => i >= 0);
    g.setSelection(sel, { notify: false, reveal: !!edit });
    setSelected(sel.map((i) => g.describe(i)));
    g.setArrows(prefs.arrows);
    g.setDensity(prefs.density);
    g.setFocusTeams(focusTeams);
    setRatio(Math.round(payload.ratio * 100));
    if (edit && view.payload) finishEdit(g, payload, edit);
  }, [view, filter, resortTick]);

  // 編集の結果（再計算のあと）: 編集したもの以外で日程が変わったタスクを黄色の内枠で強調し、件数を知らせる
  function finishEdit(g, payload, edit) {
    const m = g.model;
    const moved = new Set();
    for (let i = 0; i < m.n; i++) {
      const key = `${payload.jobs[m.J[i]].key}|${payload.tasks.k[i]}`;
      const was = edit.before.get(key);
      if (!edit.edited.has(key) && was && (was[0] !== m.S[i] || was[1] !== m.E[i])) moved.add(i);
    }
    const parts = [edit.note];
    if (moved.size) parts.push(tr("他に{n}件のタスクが動きました。", { n: moved.size }));
    if (edit.adjusted) parts.push(tr("マイルストーンの前後関係を保つため、{adjusted}件のマイルストーンを自動調整しました。", { adjusted: edit.adjusted }));
    setNote(parts.filter(Boolean).join(""));
    g.setHighlight(moved);
    clearTimeout(highlightTimer.current);
    // オプション「編集で動いたバーを強調する時間」: 0 は次の操作まで、それ以外は秒数で消す
    call("get_options").then((o) => {
      const sec = o.values.moved_bar_highlight_seconds;
      if (sec > 0) highlightTimer.current = setTimeout(() => g.setHighlight(new Set()), sec * 1000);
    }).catch(() => {});
  }

  // 書き込む（1回の操作が1回の Undo）。成功したら、再計算の結果を受け取って後始末する
  const selectedKeys = () => state.selectedTasks;
  actionsRef.current = {
    openEditor: () => openEditor(),
    clearHighlight() { const g = ganttRef.current; if (g) g.setHighlight(new Set()); setNote(""); },
    async move({ indices, n, skipped }) {
      const g = ganttRef.current; const m = g.model;
      const keys = indices.map((i) => [m.data.jobs[m.J[i]].key, m.data.tasks.k[i]]);
      await write(() => call("gantt_move", [keys, n]), keys, skipped ? tr("進行中・完了の{n}件には適用しませんでした。", { n: skipped }) : "");
    },
    async resize({ i, newEnd }) {
      const g = ganttRef.current; const m = g.model;
      const key = [m.data.jobs[m.J[i]].key, m.data.tasks.k[i]];
      await write(() => call("gantt_resize", [key[0], key[1], newEnd]), [key]);
    },
    // 右クリック: メニューに出す今の値を取ってから出す
    async contextMenu(at) {
      try { setMenu({ at, data: await call("gantt_task_rows", [selectedKeys()]) }); } catch (e) { await showError(e); }
    },
  };

  async function write(run, keys, extraNote = "") {
    const g = ganttRef.current; const m = g.model; const payload = m.data;
    const before = new Map();
    for (let i = 0; i < m.n; i++) before.set(`${payload.jobs[m.J[i]].key}|${payload.tasks.k[i]}`, [m.S[i], m.E[i]]);
    const entry = { before, edited: new Set(keys.map(([j, k]) => `${j}|${k}`)), note: extraNote, adjusted: 0, rev: Infinity };
    pendingRef.current.push(entry);
    clearTimeout(highlightTimer.current); g.setHighlight(new Set());
    try {
      const r = await run();
      entry.adjusted = r.adjusted || 0;
      if (r.notes) entry.note += r.notes; // 休業日の補正・適用しなかった件数など
      entry.rev = r.rev === undefined ? 0 : r.rev;
      setTick((x) => x + 1);
      return r;
    } catch (e) {
      pendingRef.current = pendingRef.current.filter((x) => x !== entry);
      await showError(e, tr("タスクの編集"));
      return null;
    }
  }

  // 編集の欄・右クリックメニューからの操作（選んでいるタスクすべてに）
  const editAction = (action, value) => write(() => call("gantt_edit", [selectedKeys(), action, value]), selectedKeys());
  const saveFact = (start, end) => {
    const [jobKey, taskKey] = selectedKeys()[0];
    return write(() => call("gantt_fact", [jobKey, taskKey, start, end]), [[jobKey, taskKey]]);
  };
  const shiftSelected = (n) => write(() => call("gantt_move", [selectedKeys(), n]), selectedKeys());
  const inputDialog = (title, body) => showDialog({
    title, body, input: { value: "" },
    buttons: [{ label: tr("キャンセル"), value: null }, { label: "OK", value: "__input__", primary: true }],
  });
  const askTags = async (action) => {
    const text = await inputDialog(action === "tags_add" ? tr("タグを追加") : tr("タグを外す"),
      action === "tags_add" ? tr("追加するタグ（カンマ区切り）:") : tr("外すタグ（カンマ区切り）:"));
    if (text && text.trim()) editAction(action, text);
  };
  const askDays = async () => {
    const n = selectedKeys().length;
    const text = await inputDialog(tr("日数を増減"), n <= 1 ? tr("日数を何営業日増やしますか（マイナスで減らします）:")
      : tr("選んだ{n}件のタスクの日数を、それぞれ何営業日増やしますか（マイナスで減らします）:", { n }));
    const delta = parseInt(text, 10);
    if (Number.isInteger(delta) && delta !== 0) editAction("days_delta", delta);
  };

  // 選んだタスクの編集の欄（再計算のあとも読み直す）
  const selectionKey = JSON.stringify(s.selectedTasks);
  useEffect(() => {
    if (!s.selectedTasks.length) { setEditData(null); return undefined; }
    let live = true;
    // どの選択の内容かを覚えておく（選択を変えた直後に、前の選択の内容を出さないため）
    call("gantt_task_rows", [s.selectedTasks]).then((d) => { if (live) setEditData({ ...d, key: selectionKey }); }).catch(() => {});
    return () => { live = false; };
  }, [selectionKey, view, tick]);

  // 配置（distribution_ratio）: 操作中は表示を変えるだけで、操作が終わったときに1回だけ確定して計算し直す
  const ratioTimer = useRef(0);
  const commitRatio = async (value) => {
    clearTimeout(ratioTimer.current);
    if (!cache.payload || Math.round(cache.payload.ratio * 100) === value) return;
    try { await call("set_distribution_ratio", [value / 100]); setTick((x) => x + 1); } catch (e) { await showError(e); }
  };

  useEffect(() => { if (ganttRef.current && prefs) ganttRef.current.setArrows(prefs.arrows); }, [prefs && prefs.arrows]);
  useEffect(() => { if (ganttRef.current && prefs) ganttRef.current.setDensity(prefs.density); }, [prefs && prefs.density]);
  useEffect(() => { if (ganttRef.current) ganttRef.current.setFocusTeams(focusTeams); }, [focusTeams]);

  // ショートカット: A 全体表示、F 選択中のタスクにズーム、Esc 選択を外す
  // 文字を打つ欄（検索・右の欄の入力）にいるときだけ横取りしない。プルダウン・チェックボックス・スライダーを
  // 触った後でも効くようにする（以前はこれらにフォーカスが残ると A・F が効かなかった）
  useEffect(() => {
    const onKey = (e) => {
      if (state.dialog || isTextEntry(e.target)) return;
      const g = ganttRef.current;
      if (!g || !g.model) return;
      if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "a" || e.key === "A" || e.code === "KeyA")) {
        if (e.target.tagName === "SELECT") return;
        e.preventDefault(); g.selectAll(); return; // すべてのタスクを選ぶ
      }
      const key = letterKey(e);
      if (key === "a" || key === "f") {
        e.preventDefault(); // プルダウンにフォーカスがあるとき、その文字で始まる項目へ選び直されないように
        if (key === "a") g.fit(); else g.zoomToSelection();
      } else if (e.key === "Escape" && !e.ctrlKey && !e.metaKey) g.setSelection([]);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const model = ganttRef.current && ganttRef.current.model;
  const ready = view && view.state === "fresh";
  // 受け取った結果を、もうチャートに読み込んだか（読み込む前の一瞬に「タスクがありません」などと判断しない）
  const drawn = ready && !!model && !!cache.payload && model.data === cache.payload;
  const total = model ? model.n : 0;
  const filtered = drawn && shown.tasks !== total;
  // 再計算中（前のチャートを見せたまま）。チャートの上に「計算中」の札を重ねる
  const busy = !!view && view.state !== "fresh" && view.state !== "error" && !!cache.payload;

  // 絞り込みの選択肢（今の結果に合わせる）
  const payload = cache.payload;
  const filterItems = useMemo(() => {
    if (!payload) return null;
    const tags = new Set(); const taskTags = new Set(); let noTag = false; let noTaskTag = false;
    for (const j of payload.jobs) {
      const t = splitTags(j.tags); const tt = splitTags(j.task_tags);
      if (t.length) t.forEach((x) => tags.add(x)); else noTag = true;
      if (tt.length) tt.forEach((x) => taskTags.add(x)); else noTaskTag = true;
    }
    const tagItems = [...tags].sort().map((x) => ({ key: x, label: x }));
    if (noTag) tagItems.push({ key: NONE, label: tr("（ジョブ タグなし）") });
    const taskItems = [...taskTags].sort().map((x) => ({ key: x, label: x }));
    if (noTaskTag) taskItems.push({ key: NONE, label: tr("（タスク タグなし）") });
    return {
      workflow: payload.workflows.map((w, n) => ({ key: n, label: w.name, color: w.color })),
      team: payload.teams.map((t, n) => ({ key: n, label: t.name, color: t.color })),
      tag: tagItems, taskTag: taskItems,
    };
  }, [view]);

  const message = !view ? null
    : view.state === "error" ? tr("スケジューリングできないため、チャートを表示できません。上の赤字の内容を確認してください。")
      : view.state !== "fresh" ? (cache.payload ? null : "pending")  // 再計算中は前のチャートを見せたまま
        : drawn && shown.tasks === 0 && total > 0 ? tr("絞り込みの条件に合うタスクがありません。「絞り込み」の条件を見直してください。")
          : drawn && total === 0 ? tr("有効なタスクがありません。") : null;
  // 警告文は、再計算中も前の結果のものを出し続ける（帯が消えて現れると、下のチャートが上下に動くため）
  // タブに戻った直後（まだ受け取っていない間）も、前の結果があればその警告文を出しておく
  const errorText = !view ? (cache.payload ? cache.errors : "")
    : view.state === "error" ? view.message : view.state === "fresh" ? view.errors : cache.errors;
  const g = ganttRef.current;
  const filterTitle = filtered ? tr("絞り込み（{total}件中{shown}件のタスクを表示）", { total, shown: shown.tasks }) : tr("絞り込み");
  const sel = (name, value, options) => html`<select value=${value} onChange=${(e) => setPref({ [name]: e.target.value })}>
    ${options.map(([v, label]) => html`<option value=${v}>${label}</option>`)}</select>`;
  const zoom = (ppd) => g && g.setZoom(ppd);
  // 締切の警告（計算のエラーではないもの）は、ツールバーの「間に合わない」の札の中に出す（帯で1行使わない）
  const warnText = view && view.state === "error" ? "" : errorText;
  const lateCount = g && g.model ? g.model.jobLate.reduce((n, d) => n + (d > 0 ? 1 : 0), 0) : 0;
  const band = s.app && s.app.plan_band;

  return html`<div class="gantt-tab">
    <div class="gbar card">
      <div class="gcontrols one">
        <input id="gantt-q" type="search" class="job-search" placeholder=${tr("ジョブ名で探す")} value=${filter.q}
          onInput=${(e) => setFilter({ ...filter, q: e.target.value })} />
        <${FilterPopover} open=${filterOpen && !!filterItems} setOpen=${setFilterOpen}
          onReset=${() => setFilter({ ...filter, workflow: new Set(), team: new Set(), tag: new Set(), taskTag: new Set() })}
          button=${html`<button class=${"collapse-head btn small filter-btn" + (filtered ? " active" : "")} aria-expanded=${filterOpen} title=${filterTitle}
            onClick=${() => setFilterOpen(!filterOpen)}><${Icon} name="filter" size=${14} /><span class="filter-title-text">${tr("絞り込み")}</span>
            <span class="mark" aria-hidden="true"></span></button>`}>
          ${filterItems && html`<div class="filter-body">
            <${FilterRow} title=${tr("ワークフロー")} items=${filterItems.workflow} hidden=${filter.workflow} onChange=${(v) => setFilter({ ...filter, workflow: v })} />
            <${FilterRow} title=${tr("チーム")} items=${filterItems.team} hidden=${filter.team} onChange=${(v) => setFilter({ ...filter, team: v })} />
            <${FilterRow} title=${tr("ジョブ タグ")} items=${filterItems.tag} hidden=${filter.tag} onChange=${(v) => setFilter({ ...filter, tag: v })} />
            <${FilterRow} title=${tr("タスク タグ")} items=${filterItems.taskTag} hidden=${filter.taskTag} onChange=${(v) => setFilter({ ...filter, taskTag: v })} />
          </div>`}
        <//>
        <${Popover} open=${lateOpen} setOpen=${setLateOpen} className="late-pop" label=${tr("マイルストーンの締切に間に合わないジョブ")}
          button=${html`<button class=${"btn small late-chip" + (lateCount || warnText ? " bad" : "") + (filter.late ? " on" : "")}
            aria-expanded=${lateOpen} onClick=${() => setLateOpen(!lateOpen)}>
            <${Icon} name="alert" size=${13} /><span>${tr("間に合わない")}</span><span class="num">${lateCount.toLocaleString()}</span></button>`}>
          <div class="pop-head"><b>${tr("マイルストーンの締切に間に合わないジョブ")}</b></div>
          <div class="pop-text">${warnText || tr("間に合わないジョブはありません。")}</div>
          <label class=${"pop-check late-only" + (filter.late ? " on" : "")}>
            <input type="checkbox" checked=${filter.late} onChange=${(e) => setFilter({ ...filter, late: e.target.checked })} />
            ${tr("間に合わないジョブだけ表示")}</label>
        <//>
        <span class="gfill"></span>
        <fieldset class="gpanel placement" title=${tr("タスクを置く位置。早: できるだけ早く（最速）、遅: 締切に合わせて遅く（ギリギリ）")}>
          <legend>${tr("配置")}</legend>
          <span class="end-label">${tr("早")}</span>
          <input type="range" class="ratio-slider" min="0" max="100" value=${ratio == null ? 70 : ratio} disabled=${!ready}
            onInput=${(e) => setRatio(Number(e.target.value))}
            onChange=${(e) => { const v = Number(e.target.value); clearTimeout(ratioTimer.current); ratioTimer.current = setTimeout(() => commitRatio(v), 400); }} />
          <span class="end-label">${tr("遅")}</span>
          <input type="number" class="ratio-number" min="0" max="100" value=${ratio == null ? "" : ratio} disabled=${!ready}
            onInput=${(e) => setRatio(e.target.value === "" ? null : Number(e.target.value))}
            onBlur=${(e) => { const v = Math.min(100, Math.max(0, Number(e.target.value))); setRatio(v); commitRatio(v); }}
            onKeyDown=${(e) => { if (e.key === "Enter") e.target.blur(); }} /><span class="end-label">%</span>
        </fieldset>
        <button class="btn small today-btn" title=${tr("今日")} onClick=${() => g && g.goToday()}><${Icon} name="today" size=${13} /><span class="label">${tr("今日")}</span></button>
        <${Popover} open=${viewOpen} setOpen=${setViewOpen} align="right" className="view-pop" label=${tr("表示")}
          button=${html`<button class=${"btn small view-btn" + (stale ? " stale" : "")} aria-expanded=${viewOpen} onClick=${() => setViewOpen(!viewOpen)}>
            <${Icon} name="layers" size=${13} />${tr("表示")}<span class="caret">▾</span><span class="mark" aria-hidden="true"></span></button>`}>
          <div class="pop-grid">
            <span class="pop-label">${tr("ズーム")}</span>
            <span class="seg zoom" title=${tr("A キーで全体、Ctrl+ホイールで拡大・縮小")}>
              <button class="btn small" onClick=${() => g && g.fit()}>${tr("全体")}</button>
              <button class="btn small" onClick=${() => zoom(3)}>${tr("月単位")}</button>
              <button class="btn small" onClick=${() => zoom(14)}>${tr("週単位")}</button>
              <button class="btn small" onClick=${() => zoom(34)}>${tr("日単位")}</button>
            </span>
            <hr class="pop-sep" />
            <span class="pop-label">${tr("密度")}</span>
            <span class="seg density" title=${tr("表示の密度（俯瞰: 1ジョブ1行で全ジョブを縦に収める）")}>
              ${[["normal", tr("標準")], ["compact", tr("コンパクト")], ["overview", tr("俯瞰")]].map(([d, label]) => html`<button key=${d}
                class=${"btn small" + (prefs && prefs.density === d ? " on" : "")} aria-pressed=${!!(prefs && prefs.density === d)}
                onClick=${() => setPref({ density: d })}>${label}</button>`)}
            </span>
            <hr class="pop-sep" />
            <span class="pop-label">${tr("並び")}</span>
            <span class="pop-row">
              ${prefs && sel("grouping", prefs.grouping, [["all", tr("全体")], ["workflow", tr("ワークフロー別")], ["dependency", tr("依存のつながり")]])}
              ${prefs && sel("order", prefs.order, [["start", tr("開始日順")], ["end", tr("終了日順")], ["milestone", tr("マイルストーン順")], ["priority", tr("優先度順")]])}
              <button class="btn small sort-dir" title=${prefs && prefs.descending ? tr("降順") : tr("昇順")}
                onClick=${() => setPref({ descending: !prefs.descending })}>${prefs && prefs.descending ? "▼" : "▲"}</button>
            </span>
            <span></span>
            <span class="pop-row"><button class=${"btn small resort" + (stale ? " stale" : "")} title=${tr("編集などで、行が選んだ並び順どおりではなくなっています。押すと並べ直します。")}
              onClick=${() => setResortTick((n) => n + 1)}>${tr("並べ直す")}</button>
              ${stale && html`<span class="pop-note">${tr("並び順どおりではなくなっています")}</span>`}</span>
            <hr class="pop-sep" />
            <span class="pop-label">${tr("依存の矢印")}</span>
            <span class="pop-row">${prefs && sel("arrows", prefs.arrows, [["none", tr("表示しない")], ["selected", tr("選択中のみ")], ["all", tr("すべて")]])}</span>
          </div>
        <//>
        ${band && html`<button class="btn small primary plan-confirm" disabled=${!band.ready || band.status === "confirmed"}
          title=${band.detail} onClick=${() => runPlanAction("confirm")}>${band.status === "confirmed" ? tr("確定済み") : planLabels(band).confirm}</button>`}
      </div>
    </div>
    ${view && view.state === "error" ? html`<div class="galert" role="alert">${errorText}</div>` : null}
    <div class=${"gmain" + (side.collapsed ? " side-collapsed" : "")} style=${{ "--side-w": `${side.collapsed ? 30 : side.width}px` }}>
      <div class="gwrap section" ref=${host}></div>
      ${message === "pending" ? html`<div class="gmsg busy" role="status"><span><i class="spinner"></i>${tr("スケジューリング結果を計算中です...")}</span></div>`
        : message ? html`<div class="gmsg">${message}</div>` : null}
      ${busy ? html`<div class="gbusy" role="status"><i class="spinner"></i>${tr("スケジューリング結果を計算中です...")}</div>` : null}
      <div class="side-resizer" title=${tr("ドラッグして幅を変更")} onMouseDown=${startResize} hidden=${side.collapsed}></div>
      ${side.collapsed
        ? html`<aside class="gside collapsed"><button class="side-toggle" title=${tr("右の欄を開く")} onClick=${() => saveSide({ ...side, collapsed: false })}>«</button></aside>`
        : html`<aside class="gside">
            <div class="side-bar"><button class="side-toggle" title=${tr("右の欄をたたむ")} onClick=${() => saveSide({ ...side, collapsed: true })}>»</button></div>
            <${Side} gantt=${g} selected=${selected} focusTeams=${focusTeams} setFocusTeams=${setFocusTeams}
              onSelectTask=${(i) => g.setSelection([i], { reveal: true })} onClear=${() => g.setSelection([])}
              editor=${html`<${TaskEditor} data=${editData && editData.key === selectionKey ? editData : null} edit=${editAction} saveFact=${saveFact} shift=${shiftSelected} askTags=${askTags} />`} />
          </aside>`}
    </div>
    ${menu ? html`<${ContextMenu} at=${menu.at} data=${menu.data} edit=${editAction} askDays=${askDays} close=${() => setMenu(null)}
      openEditor=${openEditor} />` : null}
    <div class=${"gstatus" + (busy ? " stale" : "")}>${ready ? view.summary + note + (filtered ? tr("絞り込みで{shown}件を表示しています。", { shown: shown.tasks }) : "") : cache.summary}</div>
  </div>`;
}
