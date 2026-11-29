// ガントチャートタブ（gui/tab_gantt.py の置き換え。表示の部分。編集・計画の確定は次の段階）。
// 日程の計算は Python 側のワーカー（webapp/schedule_worker.py）が別スレッドで行い、終わると
// schedule_updated の知らせが届く。このタブはそのたびにデータを受け取り直す。
import { html, useEffect, useMemo, useRef, useState } from "../vendor/preact-htm.module.js";
import { call, onEvent } from "./bridge.js";
import { showError } from "./actions.js";
import { tr } from "./i18n.js";
import { createGantt } from "./gantt_canvas.js";
import { state, update, useStore } from "./store.js";
import { FilterRow, NONE, splitTags } from "./tab_jobs.js";

// 受け取ったデータ。タブを行き来しても、内容が変わっていなければ送り直さず、作り直さない
const cache = { revision: null, payload: null };

const PREF_NAMES = ["gantt/grouping", "gantt/order", "gantt/descending", "gantt/arrows"];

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

function Side({ gantt, info, summary, focusTeams, setFocusTeams, onSelectTask, onClear }) {
  const statusText = [tr("未着手"), tr("進行中"), tr("完了")];
  if (!info) {
    const model = gantt && gantt.model;
    if (!model) return html`<aside class="gside"></aside>`;
    const teamCount = new Map();
    for (let i = 0; i < model.n; i++) teamCount.set(model.T[i], (teamCount.get(model.T[i]) || 0) + 1);
    const late = gantt.rows.filter((j) => model.jobLate[j]).length;
    return html`<aside class="gside">
      <h3>${model.data.project}</h3>
      <div class="big-stats">
        <div class="stat"><div class="stat-v">${model.n.toLocaleString()}</div><div class="stat-l">${tr("タスク")}</div></div>
        <div class=${"stat" + (late ? " bad" : "")}><div class="stat-v">${late.toLocaleString()}</div><div class="stat-l">${tr("間に合わないジョブ")}</div></div>
      </div>
      <h3>${tr("チーム")}</h3>
      <div class="legend">${model.data.teams.map((t, k) => html`<button class=${"legend-item" + (focusTeams.size && !focusTeams.has(k) ? " off" : "")}
        key=${k} onClick=${() => { const n = new Set(focusTeams); if (n.has(k)) n.delete(k); else n.add(k); setFocusTeams(n); }}>
        <span class="sw" style=${{ background: t.color }}></span>${t.name}<span class="n">${(teamCount.get(k) || 0).toLocaleString()}</span></button>`)}</div>
      <div class="hint-box"><kbd>Ctrl</kbd>+${tr("ホイール")}　<kbd>A</kbd> ${tr("全体")}　<kbd>F</kbd> ${tr("選択中のタスクにズーム")}　<kbd>Esc</kbd> ${tr("選択を外す")}</div>
    </aside>`;
  }
  const link = (l) => html`<button class="link" key=${l.i} onClick=${() => onSelectTask(l.i)}>${l.task}<span class="x"> — ${l.job} (${l.start})</span></button>`;
  return html`<aside class="gside">
    <div class="sub">${info.job}</div>
    <h3 class="task-title">${info.task}</h3>
    <div class="kv">
      <span class="k">${tr("チーム")}</span><span><span class="sw" style=${{ background: info.teamColor }}></span> ${info.team}</span>
      <span class="k">${tr("開始日")}</span><span>${info.start}${info.pinned ? tr("（固定）") : ""}</span>
      <span class="k">${tr("終了日")}</span><span>${info.end}</span>
      <span class="k">${tr("期間")}</span><span>${tr("{days}日間", { days: info.days })}</span>
      <span class="k">${tr("締切")}</span><span>${info.milestone ? tr("{name}（{end_date}）", { name: info.milestone.name, end_date: info.milestone.date }) : "—"}</span>
      ${info.overrun > 0 ? html`<span class="k">${tr("超過")}</span><span class="late">${tr("マイルストーンの締切を{overrun_days}日超過", { overrun_days: info.overrun })}</span>` : null}
      <span class="k">${tr("状態")}</span><span>${statusText[info.status]}</span>
    </div>
    <div class="side-actions"><button class="btn" onClick=${onClear}>${tr("選択を外す")}</button></div>
    <h3>${tr("このタスクが待っているタスク")}</h3>
    <div class="link-list">${info.preds.length ? info.preds.map(link) : html`<span class="none">${tr("なし")}</span>`}</div>
    <h3>${tr("このタスクを待っているタスク")}</h3>
    <div class="link-list">${info.succs.length ? info.succs.map(link) : html`<span class="none">${tr("なし")}</span>`}</div>
  </aside>`;
}

export function GanttTab() {
  const s = useStore();
  const host = useRef(null);
  const ganttRef = useRef(null);
  const [prefs, setPrefs] = useState(null);                 // 並び・依存の矢印（利用者ごとに覚える）
  const [view, setView] = useState(null);                   // gantt_view の結果
  const [tick, setTick] = useState(0);                      // 計算が終わった・内容が変わった合図
  const [filter, setFilter] = useState(emptyFilter);
  const [filterOpen, setFilterOpen] = useState(false);
  const [focusTeams, setFocusTeams] = useState(new Set());
  const [info, setInfo] = useState(null);                   // 選んでいるタスクの詳細
  const [stale, setStale] = useState(false);                // 行が選んだ並び順どおりでない
  const [shown, setShown] = useState({ tasks: 0, jobs: 0 });
  const orderRef = useRef({ key: null, keys: [] });        // 前回の並び（編集の後も保つ）
  const [resortTick, setResortTick] = useState(0);

  // キャンバスは1回だけ作る
  useEffect(() => {
    const g = createGantt(host.current, {
      onSelect: (i) => {
        if (i < 0) { update({ selectedTask: null }); setInfo(null); return; }
        const d = g.describe(i);
        update({ selectedTask: [d.jobKey, d.taskKey] }); setInfo(d);
      },
    });
    ganttRef.current = g;
    if (window.__ps) window.__ps.gantt = g; // 自動テスト・デバッグ用
    return () => g.destroy();
  }, []);

  // 並び・依存の矢印を、覚えていたものから戻す
  useEffect(() => {
    call("get_ui_prefs", [PREF_NAMES]).then((p) => setPrefs({
      grouping: ["all", "workflow", "dependency"].includes(p["gantt/grouping"]) ? p["gantt/grouping"] : "all",
      order: ["start", "end", "milestone", "priority"].includes(p["gantt/order"]) ? p["gantt/order"] : "start",
      descending: p["gantt/descending"] === "true",
      arrows: ["none", "selected", "all"].includes(p["gantt/arrows"]) ? p["gantt/arrows"] : "selected",
    })).catch(() => setPrefs({ grouping: "all", order: "start", descending: false, arrows: "selected" }));
  }, []);
  const prefsRef = useRef(null);
  prefsRef.current = prefs;
  const setPref = (patch) => {
    // 続けて選び直しても前の変更を失わないよう、最新の値に重ねる（再描画を待たない）
    const next = { ...prefsRef.current, ...patch };
    prefsRef.current = next;
    setPrefs(next);
    call("set_ui_prefs", [{
      "gantt/grouping": next.grouping, "gantt/order": next.order,
      "gantt/descending": String(next.descending), "gantt/arrows": next.arrows,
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
        if (r.state !== "fresh") { cache.payload = null; cache.revision = null; }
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
    // 選んでいたタスクを戻す
    const sel = state.selectedTask ? g.indexOf(state.selectedTask[0], state.selectedTask[1]) : -1;
    g.select(sel, { notify: false });
    setInfo(sel >= 0 ? g.describe(sel) : null);
    g.setArrows(prefs.arrows);
    g.setFocusTeams(focusTeams);
  }, [view, filter, resortTick]);

  useEffect(() => { if (ganttRef.current && prefs) ganttRef.current.setArrows(prefs.arrows); }, [prefs && prefs.arrows]);
  useEffect(() => { if (ganttRef.current) ganttRef.current.setFocusTeams(focusTeams); }, [focusTeams]);

  // ショートカット: A 全体表示、F 選択中のタスクにズーム、Esc 選択を外す
  useEffect(() => {
    const onKey = (e) => {
      if (state.dialog || e.ctrlKey || e.metaKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
      const g = ganttRef.current;
      if (!g || !g.model) return;
      if (e.key === "a" || e.key === "A") g.fit();
      else if (e.key === "f" || e.key === "F") g.zoomToSelection();
      else if (e.key === "Escape") g.select(-1);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const model = ganttRef.current && ganttRef.current.model;
  const ready = view && view.state === "fresh";
  const total = model ? model.n : 0;
  const filtered = ready && shown.tasks !== total;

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
      workflow: payload.workflows.map((w, n) => ({ key: n, label: html`<span class="sw" style=${{ background: w.color }}></span> ${w.name}` })),
      team: payload.teams.map((t, n) => ({ key: n, label: html`<span class="sw" style=${{ background: t.color }}></span> ${t.name}` })),
      tag: tagItems, taskTag: taskItems,
    };
  }, [view]);

  const message = !view ? null
    : view.state === "error" ? tr("スケジューリングできないため、チャートを表示できません。上の赤字の内容を確認してください。")
      : view.state === "pending" ? tr("計算中")
        : ready && shown.tasks === 0 && total > 0 ? tr("絞り込みの条件に合うタスクがありません。「絞り込み」の条件を見直してください。")
          : ready && total === 0 ? tr("有効なタスクがありません。") : null;
  const errorText = view && (view.state === "error" ? view.message : view.errors);
  const g = ganttRef.current;
  const filterTitle = filtered ? tr("絞り込み（{total}件中{shown}件のタスクを表示）", { total, shown: shown.tasks }) : tr("絞り込み");
  const sel = (name, value, options) => html`<select value=${value} onChange=${(e) => setPref({ [name]: e.target.value })}>
    ${options.map(([v, label]) => html`<option value=${v}>${label}</option>`)}</select>`;
  const zoom = (ppd) => g && g.setZoom(ppd);

  return html`<div class="gantt-tab">
    <div class="gbar">
      <div class="gcontrols">
        <fieldset class="gpanel"><legend>${tr("並び")}</legend>
          ${prefs && sel("grouping", prefs.grouping, [["all", tr("全体")], ["workflow", tr("ワークフロー別")], ["dependency", tr("依存のつながり")]])}
          ${prefs && sel("order", prefs.order, [["start", tr("開始日順")], ["end", tr("終了日順")], ["milestone", tr("マイルストーン順")], ["priority", tr("優先度順")]])}
          <button class="btn small sort-dir" title=${prefs && prefs.descending ? tr("降順") : tr("昇順")}
            onClick=${() => setPref({ descending: !prefs.descending })}>${prefs && prefs.descending ? "▼" : "▲"}</button>
          <button class=${"btn small resort" + (stale ? " stale" : "")}             title=${tr("編集などで、行が選んだ並び順どおりではなくなっています。押すと並べ直します。")}
            onClick=${() => setResortTick((n) => n + 1)}>${tr("並べ直す")}</button>
        </fieldset>
        <fieldset class="gpanel"><legend>${tr("依存の矢印")}</legend>
          ${prefs && sel("arrows", prefs.arrows, [["none", tr("表示しない")], ["selected", tr("選択中のみ")], ["all", tr("すべて")]])}
        </fieldset>
        <fieldset class="gpanel"><legend>${tr("表示")}</legend>
          <button class="btn small" onClick=${() => g && g.fit()}>${tr("全体")}</button>
          <button class="btn small" onClick=${() => zoom(3)}>${tr("月単位")}</button>
          <button class="btn small" onClick=${() => zoom(14)}>${tr("週単位")}</button>
          <button class="btn small" onClick=${() => zoom(34)}>${tr("日単位")}</button>
          <button class="btn small" onClick=${() => g && g.goToday()}>${tr("今日")}</button>
        </fieldset>
      </div>
      <section class="section filters">
        <button class="collapse-head" aria-expanded=${filterOpen} onClick=${() => setFilterOpen(!filterOpen)}>
          <span class="caret">${filterOpen ? "▼" : "▶"}</span> <span class="filter-title-text">${filterTitle}</span></button>
        ${filterOpen && filterItems && html`<div class="filter-body">
          <${FilterRow} title=${tr("ワークフロー")} items=${filterItems.workflow} hidden=${filter.workflow} onChange=${(v) => setFilter({ ...filter, workflow: v })} />
          <${FilterRow} title=${tr("チーム")} items=${filterItems.team} hidden=${filter.team} onChange=${(v) => setFilter({ ...filter, team: v })} />
          <${FilterRow} title=${tr("ジョブ タグ")} items=${filterItems.tag} hidden=${filter.tag} onChange=${(v) => setFilter({ ...filter, tag: v })} />
          <${FilterRow} title=${tr("タスク タグ")} items=${filterItems.taskTag} hidden=${filter.taskTag} onChange=${(v) => setFilter({ ...filter, taskTag: v })} />
          <div class="filter-row"><label class="filter-title" for="gantt-q">${tr("ジョブ名で絞り込み:")}</label>
            <input id="gantt-q" type="search" value=${filter.q} onInput=${(e) => setFilter({ ...filter, q: e.target.value })} />
            <label class="filter-item"><input type="checkbox" checked=${filter.late} onChange=${(e) => setFilter({ ...filter, late: e.target.checked })} />
              ${tr("間に合わないジョブのみ表示")}</label></div>
        </div>`}
      </section>
    </div>
    ${errorText ? html`<div class="galert" role="alert">${errorText}</div>` : null}
    <div class="gmain">
      <div class="gwrap section" ref=${host}></div>
      ${message ? html`<div class="gmsg">${message}</div>` : null}
      <${Side} gantt=${g} info=${info} summary=${view && view.summary} focusTeams=${focusTeams} setFocusTeams=${setFocusTeams}
        onSelectTask=${(i) => g.select(i, { reveal: true })} onClear=${() => g.select(-1)} />
    </div>
    <div class="gstatus">${ready ? view.summary + (filtered ? tr("絞り込みで{shown}件を表示しています。", { shown: shown.tasks }) : "") : ""}</div>
  </div>`;
}
