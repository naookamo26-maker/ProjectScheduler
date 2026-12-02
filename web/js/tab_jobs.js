// ジョブ作成タブ（旧デスクトップ版の tab_jobs.py の置き換え。ルールの判断は webapp/jobs.py にある）。
// 上から「絞り込み」、左に「ジョブ一覧」、右に「タスク上書き」と「依存先ジョブ」。
import { html, useEffect, useLayoutEffect, useMemo, useRef, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { confirmDialog, infoDialog, showDialog, showError } from "./actions.js";
import { tr } from "./i18n.js";
import { DateField } from "./date_field.js";
import { state, update, useStore } from "./store.js";
import { VirtualList } from "./vlist.js";
import { Icon } from "./icons.js";

// 「該当なし」をまとめる擬似キー（マイルストーン未設定・タグなし）。実在の ID・タグと衝突しない
export const NONE = "__none__";
const PLAN_ORDER = ["changed", "unconfirmed", "partial", "confirmed"]; // 手を付けるべきものが先

export const splitTags = (text) => (text ? text.split(",").map((t) => t.trim()).filter(Boolean) : []);
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

async function attempt(fn, title) {
  try { return await fn(); } catch (e) { await showError(e, title); return undefined; }
}

// ---- 入力部品 --------------------------------------------------------------------------------

// テキスト・数値の入力欄。キー入力のたびではなく、フォーカスが外れたとき（Enter でも）に1回だけ送る
// （連続して値が変わる入力を1回の Undo にまとめる。docs/web_migration_plan.md 2-2）。
// onCommit が false を返したとき（保存を断られた）は、入力した文字を捨てて元の値に戻す。
export function CommitInput({ value, onCommit, disabled, title, type = "text", ...rest }) {
  if (type === "date") {
    return html`<${DateField} live=${false} value=${value} onChange=${onCommit} disabled=${disabled} title=${title} ...${rest} />`;
  }
  const shown = value == null ? "" : String(value);
  const [text, setText] = useState(shown);
  const latest = useRef(shown);
  latest.current = shown;
  useEffect(() => setText(shown), [shown]);
  const commit = async () => {
    if (text === shown) return;
    if ((await onCommit(text)) === false) setText(latest.current);
  };
  return html`<input type=${type} value=${text} disabled=${disabled} title=${title || ""} ...${rest}
    onInput=${(e) => setText(e.target.value)} onBlur=${commit}
    onKeyDown=${(e) => { if (e.key === "Enter") e.target.blur(); else if (e.key === "Escape") { setText(shown); } }} />`;
}

// 既定値を上書きする数値の欄（タスクの日数など）。空欄は「既定」で、placeholder に既定値を出す。
// - 増減（▲▼のボタン・上下の矢印キー・ホイール）は既定値（上書きしていればその値）を基準にする
//   （ブラウザ標準の数値の欄は、空欄から増減すると最小値などから数え始めてしまうため、自前で行う）
// - 既定値と同じ数になったら空欄（既定）に戻す。手で既定値と同じ数を打ったときも同じ
// - 保存は CommitInput と同じく、欄を出たとき・Enter のときに1回だけ（増減の間は保存しない＝1回の Undo）
// onCommit(値): 値は数か null（既定に戻す）。false を返したら元の値に戻す
export function OverrideNumber({ value, defaultValue, onCommit, min = 0, max = 9999, disabled, title, placeholder, className }) {
  const shown = value == null ? "" : String(value);
  const [text, setText] = useState(shown);
  const latest = useRef(shown);
  latest.current = shown;
  const input = useRef(null);
  useEffect(() => setText(shown), [shown]);
  const hasDefault = defaultValue != null;
  const normalize = (t) => {
    const s = String(t).trim();
    if (s === "") return "";
    const n = Math.round(Number(s));
    if (!Number.isFinite(n)) return null;
    const clamped = Math.min(max, Math.max(min, n));
    return hasDefault && clamped === defaultValue ? "" : String(clamped);
  };
  const step = (delta) => {
    if (disabled) return;
    const current = normalize(text);
    const base = current === "" || current == null ? (hasDefault ? defaultValue : min) : Number(current);
    setText(normalize(base + delta));
  };
  const commit = async () => {
    const t = normalize(text);
    if (t == null) { setText(latest.current); return; }
    setText(t);
    if (t === latest.current) return;
    if ((await onCommit(t === "" ? null : Number(t))) === false) setText(latest.current);
  };
  // ボタンを押してもフォーカスは欄に残す（欄を出たときに1回だけ保存するため）
  const press = (delta) => (e) => {
    e.preventDefault();
    if (disabled) return;
    if (document.activeElement !== input.current) input.current.focus();
    step(delta);
  };
  return html`<span class=${"override-number" + (disabled ? " disabled" : "")}>
    <input ref=${input} type="text" inputmode="numeric" value=${text} disabled=${disabled} title=${title || ""}
      placeholder=${placeholder} class=${className || ""}
      onInput=${(e) => setText(e.target.value.replace(/[^0-9-]/g, ""))} onBlur=${commit}
      onWheel=${(e) => { if (document.activeElement === e.currentTarget) { e.preventDefault(); step(e.deltaY < 0 ? 1 : -1); } }}
      onKeyDown=${(e) => {
        if (e.key === "Enter") e.target.blur();
        else if (e.key === "Escape") setText(latest.current);
        else if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); step(e.key === "ArrowUp" ? 1 : -1); }
      }} />
    <span class="spin" aria-hidden="true">
      <button type="button" tabindex="-1" disabled=${disabled} onMouseDown=${press(1)}>▲</button>
      <button type="button" tabindex="-1" disabled=${disabled} onMouseDown=${press(-1)}>▼</button>
    </span>
  </span>`;
}

// プロジェクトの内容を変えるトグルスイッチ（チェックボックス）。押したら、保存して読み直した値が届くまで、
// 押した後の値を見せ続ける。素のチェックボックスでは、応答の前に画面が描き直されると、古い値（props）で
// 表示が戻ってしまい（Preact は checked を DOM の値と比べて直す）、「オフ→オン→オフ」とちらついていた。
// onChange(値) が false を返したとき（断られたとき）は元の値に戻す。届かないまま時間が経ったときも戻す。
// indeterminate: 値がそろっていない（複数選択）ときの「中間」の表示
export function Toggle({ checked, onChange, disabled, title, className, indeterminate, onClick }) {
  const [pending, setPending] = useState(null);
  const ref = useRef(null);
  const timer = useRef(null);
  useEffect(() => { setPending(null); clearTimeout(timer.current); }, [checked, indeterminate]);
  useEffect(() => () => clearTimeout(timer.current), []);
  const shown = pending == null ? !!checked : pending;
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.checked = shown;
    el.indeterminate = pending == null && !!indeterminate;
  });
  const change = async (e) => {
    const next = e.target.checked;
    setPending(next);
    clearTimeout(timer.current);
    const result = await onChange(next);
    if (result === false) { setPending(null); return; }
    // 読み直した値が届けば上の useEffect で外れる。届かないとき（変更が無かった等）の保険
    timer.current = setTimeout(() => setPending(null), 3000);
  };
  return html`<input ref=${ref} type="checkbox" class=${className || ""} checked=${shown} disabled=${disabled}
    title=${title || ""} onClick=${onClick} onChange=${change} />`;
}

export function Select({ value, onChange, options, disabled, title, className }) {
  return html`<select class=${className || ""} value=${value == null ? "" : String(value)} disabled=${disabled}
    title=${title || ""} onChange=${(e) => onChange(e.target.value)}>
    ${options.map((o) => html`<option value=${String(o.value)}>${o.label}</option>`)}
  </select>`;
}

function Section({ title, toolbar, children, className }) {
  return html`<section class=${"section " + (className || "")}>
    <header class="section-head"><h3>${title}</h3><div class="toolbar">${toolbar}</div></header>
    ${children}
  </section>`;
}

// ---- 絞り込み --------------------------------------------------------------------------------

function jobPlanLabels() {
  return { changed: tr("変更あり"), unconfirmed: tr("未確定"), partial: tr("一部未確定"), confirmed: tr("確定") };
}

// 絞り込みの1行。項目はチップ（押すと表示／非表示を切り替える。中身はチェックボックス）。
// counts: 項目のキー → 件数（チップの右に小さく出す。無ければ出さない）
export function FilterRow({ title, items, hidden, onChange, counts }) {
  const toggle = (key) => {
    const next = new Set(hidden);
    if (next.has(key)) next.delete(key); else next.add(key);
    onChange(next);
  };
  const nHidden = items.filter((it) => hidden.has(it.key)).length;
  return html`<div class=${"filter-row" + (nHidden ? " narrowed" : "")}>
    <div class="filter-side">
      <span class="filter-title">${title}</span>
      <span class="filter-sub">${nHidden ? tr("{n}件を非表示", { n: nHidden }) : tr("すべて表示中")}</span>
    </div>
    <span class="filter-items">${items.map((it) => html`<label key=${String(it.key)}
        class=${"filter-item chip" + (hidden.has(it.key) ? " off" : "")}
        data-n=${counts && counts.has(it.key) ? String(counts.get(it.key)) : null}>
      ${it.color && html`<i class="dot" style=${{ background: it.color }}></i>`}
      <input type="checkbox" checked=${!hidden.has(it.key)} onChange=${() => toggle(it.key)} /> ${it.label}</label>`)}</span>
    <span class="filter-all">
      <button class="btn small ghost" onClick=${() => onChange(new Set())}>${tr("すべて表示")}</button>
      <button class="btn small ghost" onClick=${() => onChange(new Set(items.map((i) => i.key)))}>${tr("すべて解除")}</button>
    </span>
  </div>`;
}

// 絞り込みのポップオーバー（ボタンの下に重ねて開く。一覧は押し下げず、開いたまま結果が変わる）。
// Esc・外側のクリックで閉じる。button: 開閉のボタン（.collapse-head）/ onReset: すべての条件を解除
export function FilterPopover({ open, setOpen, button, onReset, children }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    if (!open) return undefined;
    const away = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape" && !state.dialog) { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("mousedown", away, true);
    document.addEventListener("keydown", esc, true);
    return () => { document.removeEventListener("mousedown", away, true); document.removeEventListener("keydown", esc, true); };
  }, [open]);
  return html`<div class="filter-anchor" ref=${box}>
    ${button}
    ${open && html`<div class="filter-pop" role="dialog" aria-label=${tr("絞り込み")}>
      <div class="filter-pop-head"><b>${tr("絞り込み")}</b></div>
      ${children}
      <div class="filter-pop-foot">
        <button class="btn small ghost" onClick=${onReset}>${tr("すべての条件を解除")}</button>
        <button class="btn small" onClick=${() => setOpen(false)}>${tr("閉じる")}</button>
      </div>
    </div>`}
  </div>`;
}

function countBy(jobs, keysOf) {
  const m = new Map();
  for (const j of jobs) for (const k of keysOf(j)) m.set(k, (m.get(k) || 0) + 1);
  return m;
}

function FilterPanel({ data, filter, setFilter }) {
  const set = (name) => (value) => setFilter({ ...filter, [name]: value });
  const tags = new Set(); const taskTags = new Set();
  let noTag = false; let noTaskTag = false;
  for (const j of data.jobs) {
    const t = splitTags(j.tags);
    if (t.length) t.forEach((x) => tags.add(x)); else noTag = true;
    if (j.task_tags.length) j.task_tags.forEach((x) => taskTags.add(x)); else noTaskTag = true;
  }
  const tagItems = [...tags].sort().map((t) => ({ key: t, label: t }));
  if (noTag) tagItems.push({ key: NONE, label: tr("（ジョブ タグなし）") });
  const taskTagItems = [...taskTags].sort().map((t) => ({ key: t, label: t }));
  if (noTaskTag) taskTagItems.push({ key: NONE, label: tr("（タスク タグなし）") });
  const planLabels = jobPlanLabels();
  const jobs = data.jobs;
  return html`<div class="filter-body">
    <${FilterRow} title=${tr("ワークフロー")} items=${data.workflows.map((w) => ({ key: w.id, label: w.name, color: w.color }))}
      hidden=${filter.workflow} onChange=${set("workflow")} counts=${countBy(jobs, (j) => [j.workflow_id])} />
    <${FilterRow} title=${tr("マイルストーン")}
      items=${data.milestones.map((m) => ({ key: m.id, label: m.name })).concat([{ key: NONE, label: tr("（未設定）") }])}
      hidden=${filter.milestone} onChange=${set("milestone")}
      counts=${countBy(jobs, (j) => [j.milestone_id == null ? NONE : j.milestone_id])} />
    <${FilterRow} title=${tr("ジョブ タグ")} items=${tagItems} hidden=${filter.tag} onChange=${set("tag")}
      counts=${countBy(jobs, (j) => { const t = splitTags(j.tags); return t.length ? t : [NONE]; })} />
    <${FilterRow} title=${tr("タスク タグ")} items=${taskTagItems} hidden=${filter.taskTag} onChange=${set("taskTag")}
      counts=${countBy(jobs, (j) => (j.task_tags.length ? j.task_tags : [NONE]))} />
    ${data.plan_on && html`<${FilterRow} title=${tr("確定状態")}
      items=${PLAN_ORDER.map((k) => ({ key: k, label: planLabels[k] }))} hidden=${filter.plan} onChange=${set("plan")}
      counts=${countBy(jobs, (j) => [j.plan.kind])} />`}
  </div>`;
}

function isVisible(job, filter, planOn) {
  const tags = splitTags(job.tags);
  const tagKeys = tags.length ? tags : [NONE];
  const taskKeys = job.task_tags.length ? job.task_tags : [NONE];
  return !filter.workflow.has(job.workflow_id)
    && !filter.milestone.has(job.milestone_id == null ? NONE : job.milestone_id)
    && tagKeys.some((k) => !filter.tag.has(k))
    && taskKeys.some((k) => !filter.taskTag.has(k))
    && (!planOn || !filter.plan.has(job.plan.kind));
}

function matchesQuery(job, query) {
  if (!query) return true;
  const q = query.toLowerCase();
  return job.name.toLowerCase().includes(q) || (job.tags || "").toLowerCase().includes(q);
}

const filterCount = (filter) => Object.values(filter).reduce((n, set) => n + (set.size ? 1 : 0), 0);

// ---- ジョブ一覧 ------------------------------------------------------------------------------

function planText(p) {
  if (p.kind === "changed") {
    return tr("変更 {changed}", { changed: p.changed }) + (p.unconfirmed ? tr("・未確定 {unconfirmed}", { unconfirmed: p.unconfirmed }) : "");
  }
  if (p.kind === "partial") return tr("一部未確定 {unconfirmed}", { unconfirmed: p.unconfirmed });
  return jobPlanLabels()[p.kind];
}

// タスクの数と進み具合（完了・進行中の割合を細い帯で）
function TaskMeter({ t }) {
  const pct = (n) => (t.active ? `${(100 * n) / t.active}%` : "0%");
  return html`<span class="c-tasks" title=${tr("完了 {done}・進行中 {in_progress}", { done: t.done, in_progress: t.in_progress })}>
    <span class="meter-text">${t.active === t.total ? tr("{n} タスク", { n: t.total }) : tr("{active} / {total} タスク", { active: t.active, total: t.total })}</span>
    <span class="meter"><i class="done" style=${{ width: pct(t.done) }}></i><i class="prog" style=${{ width: pct(t.in_progress) }}></i></span>
  </span>`;
}

function JobRow({ job, data, wf, ms, waitedBy, selected, onSelect, onEdit }) {
  const wfOptions = data.workflows.map((w) => ({ value: w.id, label: w.name }));
  const msOptions = [{ value: "", label: tr("（未設定）") }].concat(data.milestones.map((m) => ({ value: m.id, label: m.name })));
  const prio = job.priority == null ? "" : job.priority <= 1 ? " p-high" : job.priority <= 2 ? " p-mid" : "";
  const waits = job.waits_on.length;
  return html`<div class=${"jrow" + (selected ? " selected" : "")} data-job-id=${job.id}
      onMouseDown=${() => onSelect(job.id)}>
    <${CommitInput} class="c-name cell" value=${job.name} onCommit=${(v) => onEdit(job.id, { name: v })} />
    <span class="wf-pill" style=${{ "--wf": wf ? wf.color : "#999" }}>
      <${Select} className="c-wf cell" value=${job.workflow_id} options=${wfOptions}
        onChange=${(v) => onEdit(job.id, { workflow_id: Number(v) })} /></span>
    <span class="ms-cell">
      <${Select} className=${"c-ms cell" + (job.milestone_id == null ? " unset" : "")} value=${job.milestone_id} options=${msOptions}
        onChange=${(v) => onEdit(job.id, { milestone_id: v === "" ? null : Number(v) })} />
      ${ms && html`<span class="ms-date">${ms.end_date}</span>`}</span>
    <${CommitInput} class=${"c-prio cell" + prio} type="number" min="0" max="999" value=${job.priority} placeholder=${tr("（未指定）")}
      onCommit=${(v) => onEdit(job.id, { priority: v === "" ? null : Number(v) })} />
    <${CommitInput} class="c-tags cell" value=${job.tags} onCommit=${(v) => onEdit(job.id, { tags: v })} />
    <${TaskMeter} t=${job.tasks} />
    <span class="c-deps" title=${tr("待っているジョブ {waits}・待たれているジョブ {waited}", { waits, waited: waitedBy })}>
      ${waits || waitedBy ? html`<span class=${waits ? "" : "zero"}>← ${waits}</span><span class=${waitedBy ? "" : "zero"}>→ ${waitedBy}</span>` : html`<span class="zero">—</span>`}
    </span>
    ${data.plan_on && html`<span class=${"c-plan plan-" + job.plan.kind}>${planText(job.plan)}</span>`}
  </div>`;
}

function JobsList({ data, filter, setFilter, filterOpen, setFilterOpen, query, setQuery, sort, setSort, selected, onSelect, onEdit,
  actions, scrollTo, lookups }) {
  const { wfById, msById, waitedBy } = lookups;
  const rows = useMemo(() => {
    const keys = {
      name: (j) => j.name, workflow: (j) => (wfById.get(j.workflow_id) || {}).name || "",
      milestone: (j) => [j.milestone_id == null, (msById.get(j.milestone_id) || {}).name || ""].join("\u0000"),
      tags: (j) => j.tags, plan: (j) => (j.plan ? PLAN_ORDER.indexOf(j.plan.kind) : 0),
      tasks: (j) => j.tasks.active, deps: (j) => j.waits_on.length + (waitedBy.get(j.id) || 0),
    };
    // 優先度は数値順に並べる（未指定は最後）
    const value = sort.column === "priority" ? (j) => (j.priority == null ? Infinity : j.priority) : keys[sort.column];
    const visible = data.jobs.filter((j) => isVisible(j, filter, data.plan_on) && matchesQuery(j, query));
    return visible.sort((a, b) => (sort.asc ? 1 : -1) * cmp(value(a), value(b)) || cmp(a.name, b.name));
  }, [data, filter, sort, query, lookups]);

  const head = (column, label) => html`<button class=${"jhead sortable col-" + column + (sort.column === column ? " sorted" : "")}
    onClick=${() => setSort({ column, asc: sort.column === column ? !sort.asc : true })}>
    ${label}${sort.column === column ? (sort.asc ? " ▲" : " ▼") : ""}</button>`;
  const nFilters = filterCount(filter);
  return html`<section class="section jobs-section card">
    <header class="section-head list-head">
      <h3>${tr("ジョブ")}</h3>
      <span class="count">${rows.length === data.jobs.length ? tr("{n} ジョブ", { n: data.jobs.length }) : `${rows.length} / ${data.jobs.length}`}</span>
      <input type="search" class="job-search" placeholder=${tr("ジョブ名・タグで探す")} value=${query}
        onInput=${(e) => setQuery(e.target.value)} />
      <${FilterPopover} open=${filterOpen} setOpen=${setFilterOpen} onReset=${() => setFilter(emptyFilter())}
        button=${html`<button class=${"collapse-head btn small" + (nFilters ? " active" : "")} aria-expanded=${filterOpen}
          onClick=${() => setFilterOpen(!filterOpen)} title=${tr("絞り込み")}>
          <${Icon} name="filter" size=${14} /><span class="lbl">${tr("絞り込み")}</span>${nFilters ? html`<b class="badge">${nFilters}</b>` : ""}</button>`}>
        <${FilterPanel} data=${data} filter=${filter} setFilter=${setFilter} />
      <//>
      <div class="toolbar">
        <button class="btn primary" onClick=${actions.add} title=${tr("追加")}><${Icon} name="plus" size=${15} /><span class="lbl">${tr("追加")}</span></button>
        <button class="btn" onClick=${actions.duplicate} title=${tr("複製")}><${Icon} name="copy" size=${15} /><span class="lbl">${tr("複製")}</span></button>
        <button class="btn danger" onClick=${actions.remove} title=${tr("削除")}><${Icon} name="trash" size=${15} /><span class="lbl">${tr("削除")}</span></button>
      </div>
    </header>
    <div class="jrow jheader">
      ${head("name", tr("ジョブ名"))}${head("workflow", tr("ワークフロー"))}${head("milestone", tr("既定マイルストーン"))}
      ${head("priority", tr("優先度"))}${head("tags", tr("タグ"))}${head("tasks", tr("タスク"))}${head("deps", tr("依存"))}
      ${data.plan_on && head("plan", tr("確定"))}
    </div>
    <${VirtualList} rows=${rows} rowHeight=${46} rowKey=${(j) => j.id} scrollToKey=${scrollTo}
      empty=${data.jobs.length ? tr("条件に合うジョブがありません") : tr("「＋ 追加」でジョブを作成してください")}
      renderRow=${(job) => html`<${JobRow} job=${job} data=${data} wf=${wfById.get(job.workflow_id)}
        ms=${msById.get(job.milestone_id)} waitedBy=${waitedBy.get(job.id) || 0} selected=${selected === job.id}
        onSelect=${onSelect} onEdit=${onEdit} />`} />
  </section>`;
}

// 選んでいるジョブの概要（ワークフロー・締切・タスクの内訳・前後のジョブ）
function JobSummary({ job, data, lookups, onSelect }) {
  const wf = lookups.wfById.get(job.workflow_id);
  const ms = lookups.msById.get(job.milestone_id);
  const t = job.tasks;
  const jobById = lookups.jobById;
  const waits = job.waits_on.map((id) => jobById.get(id)).filter(Boolean);
  const waitedBy = data.jobs.filter((j) => j.waits_on.includes(job.id));
  const jobLinks = (list) => (list.length
    ? list.map((j) => html`<button class="job-link" key=${j.id} onClick=${() => onSelect(j.id, true)}
        title=${(lookups.wfById.get(j.workflow_id) || {}).name || ""}>
        <i class="dot" style=${{ background: (lookups.wfById.get(j.workflow_id) || {}).color }}></i>${j.name}</button>`)
    : html`<span class="none">${tr("なし")}</span>`);
  return html`<section class="section card job-summary">
    <div class="js-head">
      <h2 class="js-title">${job.name}</h2>
      <div class="js-meta">
        ${wf && html`<span class="wf-tag" style=${{ "--wf": wf.color }}><i class="dot" style=${{ background: wf.color }}></i>${wf.name}</span>`}
        <span>${tr("締切")} <b>${ms ? ms.name : tr("（未設定）")}</b>${ms ? ` ${ms.end_date}` : ""}</span>
        <span>${tr("優先度")} <b>${job.priority == null ? "—" : job.priority}</b></span>
        ${splitTags(job.tags).map((tag) => html`<span class="tag" key=${tag}>${tag}</span>`)}
      </div>
    </div>
    <div class="stat-tiles">
      <div class="stat-tile"><b>${t.active}<small> / ${t.total}</small></b><span>${tr("実行するタスク")}</span></div>
      <div class="stat-tile ok"><b>${t.done}</b><span>${tr("完了")}</span></div>
      <div class="stat-tile info"><b>${t.in_progress}</b><span>${tr("進行中")}</span></div>
      <div class="stat-tile amber"><b>${t.overridden}</b><span>${tr("上書きのあるタスク")}</span></div>
    </div>
    <div class="js-deps">
      <div><span class="k">${tr("← このジョブが待っている")}</span><div class="links">${jobLinks(waits)}</div></div>
      <div><span class="k">${tr("→ このジョブを待っている")}</span><div class="links">${jobLinks(waitedBy)}</div></div>
    </div>
  </section>`;
}

// ---- マイルストーンの整合性ダイアログ -----------------------------------------------------------

export function RepairDialog({ options, close }) {
  const label = (name, end) => (name == null && end == null ? tr("（未設定）") : tr("{name}（{end_date}）", { name, end_date: end }));
  return html`<div class="body"><p>${options.text}</p>
      <table class="plain"><thead><tr><th>${tr("ジョブ")}</th><th>${tr("タスク")}</th><th>${tr("現在")}</th><th>${tr("調整後")}</th></tr></thead>
        <tbody>${options.plan.map((p, i) => html`<tr key=${i}><td>${p.job_name}</td><td>${p.task_name}</td>
          <td>${label(p.from_milestone_name, p.from_end_date)}</td><td>${label(p.to_milestone_name, p.to_end_date)}</td></tr>`)}</tbody></table>
    </div>
    <div class="buttons">
      <button class="btn" onClick=${() => close(false)}>${tr("変更を取り消す")}</button>
      <button class="btn primary" onClick=${() => close(true)}>${tr("調整して変更")}</button>
    </div>`;
}

// ---- タスク上書き ----------------------------------------------------------------------------

function TaskRow({ task, data, teams, onSet, onEditLocal, onDeleteLocal }) {
  const lock = task.locks;
  const plan = task.plan;
  const changed = plan && plan.changed;
  const msOptions = [{ value: "", label: tr("（既定: {default_ms_label}）", { default_ms_label: data.default_milestone_name || tr("未設定") }) }]
    .concat(task.milestone_options.map((o) => ({ value: o.id, label: o.name })));
  const teamOptions = [{ value: "", label: tr("（既定: {default_team_name}）", { default_team_name: task.default_team_name }) }]
    .concat(teams.map((t) => ({ value: t.id, label: t.name })));
  const statusOptions = [{ value: "", label: tr("未着手") }, { value: "in_progress", label: tr("進行中") }, { value: "done", label: tr("完了") }];
  return html`<tr class=${task.is_active ? "" : "off"} data-task-id=${task.id}>
    <td class="t-name">${task.name}${task.is_local && html`<span class="local-badge" title=${tr("このジョブだけが持つタスク（固有タスク）")}>${tr("固有")}</span>
      <button class="icon-btn local-edit" title=${tr("固有タスクを編集")} onClick=${() => onEditLocal(task.id)}><${Icon} name="edit" size=${13} /></button>
      <button class="icon-btn local-delete" title=${tr("固有タスクを削除")} onClick=${() => onDeleteLocal(task)}><${Icon} name="trash" size=${13} /></button>`}</td>
    ${data.plan_on && html`<td class=${"t-plan" + (plan.confirmed == null ? " unconfirmed" : "") + (changed ? " changed" : "")}
      title=${changed ? plan.reasons.join("\n") : ""}>${plan.confirmed == null ? tr("未確定") : plan.confirmed}</td>`}
    <td class="t-active"><${Toggle} checked=${task.is_active} disabled=${!!lock.is_active} title=${lock.is_active || ""}
      onChange=${(v) => onSet(task.id, { is_active: v })} /></td>
    <td><${OverrideNumber} className=${"t-days" + (task.override_days != null ? " ovr" : "") + (plan && plan.days_tip ? " changed" : "")}
      value=${task.override_days} defaultValue=${task.default_days} placeholder=${tr("既定（{default_days}日）", { default_days: task.default_days })}
      disabled=${!!lock.override_days} title=${lock.override_days || (plan && plan.days_tip) || ""}
      onCommit=${(v) => onSet(task.id, { override_days: v })} /></td>
    <td><${Select} className=${task.milestone_id != null ? "ovr" : ""} value=${task.milestone_id} options=${msOptions}
      onChange=${(v) => onSet(task.id, { milestone_id: v === "" ? null : Number(v) })} /></td>
    <td><${Select} className=${(task.team_id != null ? "ovr" : "") + (plan && plan.team_tip ? " changed" : "")} value=${task.team_id} options=${teamOptions}
      disabled=${!!lock.team_id} title=${lock.team_id || (plan && plan.team_tip) || ""}
      onChange=${(v) => onSet(task.id, { team_id: v === "" ? null : Number(v) })} /></td>
    <td><${DateField} class=${"t-pin" + (task.start_pin_date ? " ovr" : "")} value=${task.start_pin_date} disabled=${!!lock.start_pin_date}
      title=${lock.start_pin_date || ""} onChange=${(v) => onSet(task.id, { start_pin_date: v || null })} /></td>
    <td><${Select} className=${"t-status" + (task.status ? " ovr st-" + task.status : "")} value=${task.status} options=${statusOptions} disabled=${!!lock.status} title=${lock.status || ""}
      onChange=${(v) => onSet(task.id, { status: v === "" ? null : v })} /></td>
    <td><${CommitInput} class="t-tags" value=${task.tags} onCommit=${(v) => onSet(task.id, { tags: v })} /></td>
  </tr>`;
}

// ジョブ固有のタスクの追加・編集（docs/redmine_integration_design.md §13）。
// 名前・チーム・日数と、このタスクの前に終わらせる／後に始めるタスク
function LocalTaskDialog({ options, close }) {
  const [name, setName] = useState(options.name);
  const [team, setTeam] = useState(options.team_id == null ? "" : String(options.team_id));
  const [days, setDays] = useState(String(options.days));
  const [preds, setPreds] = useState(new Set(options.predecessors));
  const [succs, setSuccs] = useState(new Set(options.successors));
  const [warn, setWarn] = useState("");
  const flip = (set, setter, id) => { const n = new Set(set); if (n.has(id)) n.delete(id); else n.add(id); setter(n); };
  const ok = () => {
    if (!name.trim()) { setWarn(tr("タスク名を入力してください")); return; }
    if (!(Number(days) >= 1)) { setWarn(tr("日数は1以上で入力してください")); return; }
    if ([...preds].some((id) => succs.has(id))) { setWarn(tr("同じタスクを前と後の両方には選べません")); return; }
    close({ name: name.trim(), team_id: team === "" ? null : Number(team), days: Number(days),
      predecessors: [...preds], successors: [...succs] });
  };
  const picks = (set, setter, cls) => html`<div class=${"pick-list " + cls}>${options.tasks.length === 0
    ? html`<span class="muted">${tr("ほかのタスクはありません")}</span>`
    : options.tasks.map((t) => html`<label class="pick" key=${t.id}>
        <input type="checkbox" checked=${set.has(t.id)} onChange=${() => flip(set, setter, t.id)} />
        ${t.name}${t.is_local && html`<span class="local-badge">${tr("固有")}</span>`}</label>`)}</div>`;
  return html`<div class="body local-task-dialog">
      <div class="hint">${tr("このジョブ（{name}）だけが持つタスクです。ワークフローの他のジョブには追加されません。", { name: options.job_name })}</div>
      <div class="row"><label for="lt-name">${tr("タスク名")}</label>
        <input id="lt-name" class="lt-name" value=${name} onInput=${(e) => setName(e.target.value)} /></div>
      <div class="row"><label>${tr("チーム")}</label>
        <${Select} className="lt-team" value=${team} onChange=${setTeam} options=${options.teams.map((t) => ({ value: t.id, label: t.name }))} /></div>
      <div class="row"><label for="lt-days">${tr("日数")}</label>
        <input id="lt-days" class="lt-days" type="number" min="1" max="9999" value=${days} onInput=${(e) => setDays(e.target.value)} /></div>
      <div class="row top"><label>${tr("このタスクの前に終わらせる")}</label>${picks(preds, setPreds, "lt-preds")}</div>
      <div class="row top"><label>${tr("このタスクの後に始める")}</label>${picks(succs, setSuccs, "lt-succs")}</div>
      ${warn && html`<div class="warn">${warn}</div>`}
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${ok}>OK</button></div>`;
}

function TaskOverrides({ jobId, data, teams, onSet, onEditLocal, onDeleteLocal }) {
  return html`<${Section} title=${tr("タスク上書き（選択中のジョブ）")} className="tasks-section card"
    toolbar=${html`<span class="legend-ovr">${tr("このジョブだけ変えている値")}</span>
      <button class="btn add-local-task" onClick=${() => onEditLocal(null)}
        title=${tr("このジョブだけが持つタスクを追加します")}>${tr("＋ 固有タスク")}</button>`}>
    <div class="table-scroll"><table class="grid tasks">
      <thead><tr><th>${tr("タスク名")}</th>${data && data.plan_on && html`<th>${tr("確定日程")}</th>`}<th>${tr("有効")}</th><th>${tr("日数")}</th>
        <th>${tr("マイルストーン")}</th><th>${tr("チーム")}</th><th>${tr("開始固定日")}</th><th>${tr("状態")}</th><th>${tr("タグ")}</th></tr></thead>
      <tbody>${data && data.tasks.map((t) => html`<${TaskRow} key=${t.id} task=${t} data=${data} teams=${teams} onSet=${onSet}
        onEditLocal=${onEditLocal} onDeleteLocal=${onDeleteLocal} />`)}</tbody>
    </table></div>
  </${Section}>`;
}

// ---- 依存先ジョブ ----------------------------------------------------------------------------

function AddLinksDialog({ options, close }) {
  const [workflow, setWorkflow] = useState("");
  const [picked, setPicked] = useState(new Set());
  const [warn, setWarn] = useState("");
  const jobs = options.jobs.filter((j) => workflow === "" || j.workflow_id === Number(workflow));
  const toggle = (id) => { const n = new Set(picked); if (n.has(id)) n.delete(id); else n.add(id); setPicked(n); };
  const ok = () => {
    if (picked.size === 0) { setWarn(tr("依存先ジョブを1つ以上選択してください。")); return; }
    close([...picked]);
  };
  return html`<div class="body">
      <div class="row"><label for="dep-wf">${tr("ワークフローで絞り込み")}</label>
        <${Select} value=${workflow} onChange=${setWorkflow}
          options=${[{ value: "", label: tr("（すべてのワークフロー）") }].concat(options.workflows.map((w) => ({ value: w.id, label: w.name })))} /></div>
      <div class="hint">${tr("依存先ジョブ")}</div>
      <div class="pick-list">${jobs.map((j) => html`<label class="pick" key=${j.id}>
        <input type="checkbox" checked=${picked.has(j.id)} onChange=${() => toggle(j.id)} />
        ${tr("{name}（{workflow_name}）", { name: j.name, workflow_name: j.workflow_name })}</label>`)}</div>
      ${warn && html`<div class="warn">${warn}</div>`}
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${ok}>OK</button></div>`;
}

function TaskPairDialog({ options, close }) {
  const [task, setTask] = useState(options.tasks[0] ? String(options.tasks[0].id) : "");
  const [dep, setDep] = useState(options.dep_tasks[0] ? String(options.dep_tasks[0].id) : "");
  const list = (items) => items.map((t) => ({ value: t.id, label: t.name }));
  return html`<div class="body">
      <div class="row"><label>${tr("依存先の先行タスク（{name}）", { name: options.target_job_name })}</label>
        <${Select} className="pair-dep" value=${dep} onChange=${setDep} options=${list(options.dep_tasks)} /></div>
      <div class="row"><label>${tr("本ジョブの後続タスク（{name}）", { name: options.job_name })}</label>
        <${Select} className="pair-task" value=${task} onChange=${setTask} options=${list(options.tasks)} /></div>
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${() => close({ task: Number(task), dep: Number(dep) })}>OK</button></div>`;
}

function Dependencies({ jobId, deps, setDeps, reload }) {
  const { selectedDep } = useStore();
  const links = deps ? deps.links : [];
  const select = (sel) => update({ selectedDep: sel });
  const selLink = () => {
    if (!selectedDep) return null;
    if (selectedDep.kind === "link") return links.find((l) => l.link_id === selectedDep.id) || null;
    return links.find((l) => l.pairs.some((p) => p.dep_id === selectedDep.id)) || null;
  };

  const needJob = async () => { await infoDialog(tr("ジョブ未選択"), tr("先にジョブを選択してください。")); };
  const addLinks = async () => {
    if (jobId == null) return needJob();
    const cand = await call("dependency_candidates", [jobId]);
    if (cand.other_jobs === 0) return infoDialog(tr("依存先ジョブがありません"), tr("他のジョブを先に作成してください。"));
    const ids = await showDialog({ title: tr("依存先ジョブを追加"), component: AddLinksDialog, options: cand });
    if (!ids) return undefined;
    const result = await attempt(() => call("add_dependency_links", [jobId, ids]), tr("追加できません"));
    if (result && result.errors.length) await infoDialog(tr("一部追加できませんでした"), result.errors.join("\n"));
    return reload();
  };
  const deleteLink = async () => {
    const link = selLink();
    if (!link) return infoDialog(tr("依存先ジョブ未選択"), tr("削除する依存先ジョブを選択してください。"));
    await attempt(() => call("delete_dependency_link", [link.link_id]), tr("削除できません"));
    select(null);
    return reload();
  };
  const addPair = async (link) => {
    if (!link) return infoDialog(tr("依存先ジョブ未選択"), tr("タスク対応を追加する依存先ジョブを選択してください。"));
    const choices = await call("task_pair_choices", [jobId, link.target_job_id]);
    const picked = await showDialog({ title: tr("タスク対応を追加"), component: TaskPairDialog, options: choices });
    if (!picked) return undefined;
    await attempt(() => call("add_task_pair", [jobId, picked.task, link.target_job_id, picked.dep]), tr("追加できません"));
    return reload();
  };
  const deletePair = async () => {
    if (!selectedDep || selectedDep.kind !== "pair") {
      return infoDialog(tr("タスク対応未選択"), tr("削除するタスク対応（依存先ジョブの子項目）を選択してください。"));
    }
    await attempt(() => call("delete_task_pair", [selectedDep.id]), tr("削除できません"));
    select(null);
    return reload();
  };
  const toggleActive = async (pair, active) => {
    // 先に画面へ反映する（行の選択などで再描画されても、チェックが一瞬戻らないように）
    setDeps((prev) => ({ ...prev, links: prev.links.map((l) => ({
      ...l, pairs: l.pairs.map((p) => (p.dep_id === pair.dep_id ? { ...p, active } : p)) })) }));
    await attempt(() => call("set_dependency_active", [pair.dep_id, active]));
    reload();
  };

  const isSel = (kind, id) => selectedDep && selectedDep.kind === kind && selectedDep.id === id;
  return html`<${Section} title=${tr("依存先ジョブ（展開してタスク単位の対応を確認・編集）")} className="deps-section card"
    toolbar=${html`<button class="btn" onClick=${addLinks}>${tr("＋ 依存先ジョブ")}</button>
      <button class="btn" onClick=${deleteLink}>${tr("－ 依存先ジョブ")}</button>
      <button class="btn" onClick=${() => addPair(selLink())}>${tr("＋ タスク対応")}</button>
      <button class="btn" onClick=${deletePair}>${tr("－ タスク対応")}</button>`}>
    <div class="table-scroll"><table class="grid deps">
      <thead><tr><th>${tr("依存先ジョブ ／ タスク対応（先行→後続）")}</th><th>${tr("有効")}</th><th>${tr("種別")}</th></tr></thead>
      <tbody>${links.length === 0 && html`<tr class="empty-row"><td colspan="3">${tr("依存先ジョブはありません")}</td></tr>`}
        ${links.map((l) => html`<${LinkRows} key=${l.link_id} link=${l} isSel=${isSel} select=${select}
        addPair=${addPair} toggleActive=${toggleActive} />`)}</tbody>
    </table></div>
  </${Section}>`;
}

function LinkRows({ link, isSel, select, addPair, toggleActive }) {
  return html`<tr class=${"dep-link" + (isSel("link", link.link_id) ? " selected" : "")} data-link-id=${link.link_id}
      onClick=${() => select({ kind: "link", id: link.link_id })} onDblClick=${() => addPair(link)}>
      <td colspan="3"><strong>${link.target_job_name}</strong></td></tr>
    ${link.pairs.map((p) => html`<tr class=${"dep-pair" + (isSel("pair", p.dep_id) ? " selected" : "")} key=${p.dep_id}
        data-dep-id=${p.dep_id} onClick=${() => select({ kind: "pair", id: p.dep_id })}>
      <td class="indent">${p.dep_task_name} → ${p.task_name}</td>
      <td><${Toggle} checked=${p.active} onClick=${(e) => e.stopPropagation()}
        onChange=${(v) => toggleActive(p, v)} /></td>
      <td>${p.auto ? tr("自動") : tr("手動")}</td></tr>`)}`;
}

// ---- タブ本体 --------------------------------------------------------------------------------

const SIDE_MIN = 340;
const SIDE_MAX = 1100;
const SIDE_DEFAULT = 560;
const LIST_MIN = 420;
const emptyFilter = () => ({ workflow: new Set(), milestone: new Set(), tag: new Set(), taskTag: new Set(), plan: new Set() });

export function JobsTab() {
  const s = useStore();
  const [data, setData] = useState(null);       // jobs_snapshot
  const [tasks, setTasks] = useState(null);     // job_tasks（選択中のジョブ）
  const [deps, setDeps] = useState(null);       // job_dependencies
  const [tick, setTick] = useState(0);          // 変更のあと、読み直す合図
  const [filter, setFilter] = useState(emptyFilter);
  const [filterOpen, setFilterOpen] = useState(false);
  const [query, setQuery] = useState("");
  // 右の欄（概要・タスク上書き・依存先ジョブ）の幅・折りたたみ（利用者ごとに覚える。ガントの右の欄と同じ）
  // width: null は「覚えた幅が無い」（画面の幅に合わせた既定の幅）
  const [side, setSide] = useState({ width: null, collapsed: false });
  const sideRef = useRef(side);
  useEffect(() => {
    call("get_ui_prefs", [["jobs/side_width", "jobs/side_collapsed"]]).then((p) => {
      const w = Number(p["jobs/side_width"]);
      const next = { width: w >= SIDE_MIN && w <= SIDE_MAX ? w : null, collapsed: p["jobs/side_collapsed"] === "true" };
      sideRef.current = next; setSide(next);
    }).catch(() => {});
  }, []);
  const saveSide = (next) => {
    sideRef.current = next; setSide(next);
    call("set_ui_prefs", [{ "jobs/side_width": next.width == null ? "" : String(Math.round(next.width)), "jobs/side_collapsed": String(next.collapsed) }]).catch(() => {});
  };
  // 境目をドラッグして幅を変える（動かしている間は表示だけ変え、離したときに覚える）。
  // 一覧が狭くなりすぎないよう、一覧に LIST_MIN の幅を残す
  const startResize = (e) => {
    e.preventDefault();
    const main = e.currentTarget.parentElement;
    const aside = main.querySelector(".jobs-side");
    const x0 = e.clientX; const w0 = aside ? aside.getBoundingClientRect().width : (sideRef.current.width || SIDE_DEFAULT);
    const limit = Math.max(SIDE_MIN, Math.min(SIDE_MAX, main.clientWidth - 12 - LIST_MIN));
    const move = (ev) => {
      const w = Math.min(limit, Math.max(SIDE_MIN, w0 + (x0 - ev.clientX)));
      sideRef.current = { ...sideRef.current, width: w }; setSide(sideRef.current);
    };
    const up = () => { window.removeEventListener("mousemove", move); window.removeEventListener("mouseup", up); document.body.classList.remove("resizing"); saveSide(sideRef.current); };
    document.body.classList.add("resizing");
    window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  };
  const [sort, setSort] = useState({ column: "name", asc: true });
  const [scrollTo, setScrollTo] = useState(null);
  const selected = s.selectedJobId;
  const reload = () => setTick((n) => n + 1);

  useEffect(() => {
    let live = true;
    call("jobs_snapshot").then((d) => {
      if (!live) return;
      setData(d);
      // 選んでいたジョブが無くなっていたら、選択を外す（読み込んだ直後の内容で判定する。
      // 追加した直後は、選択のほうが先に変わるため、古い内容では判定できない）
      const id = state.selectedJobId;
      if (id != null && !d.jobs.some((j) => j.id === id)) update({ selectedJobId: null, selectedDep: null });
    }).catch((e) => showError(e));
    return () => { live = false; };
  }, [s.dataRevision, tick]);

  useEffect(() => {
    let live = true;
    if (selected == null) { setTasks(null); setDeps(null); return undefined; }
    Promise.all([call("job_tasks", [selected]), call("job_dependencies", [selected])])
      .then(([t, d]) => { if (live) { setTasks(t); setDeps(d); } }).catch(() => {});
    return () => { live = false; };
  }, [selected, s.dataRevision, tick]);

  const lookups = useMemo(() => {
    if (!data) return null;
    const waitedBy = new Map();
    for (const j of data.jobs) for (const id of j.waits_on) waitedBy.set(id, (waitedBy.get(id) || 0) + 1);
    return {
      wfById: new Map(data.workflows.map((w) => [w.id, w])), msById: new Map(data.milestones.map((m) => [m.id, m])),
      jobById: new Map(data.jobs.map((j) => [j.id, j])), waitedBy,
    };
  }, [data]);

  if (!data) return html`<div class="jobs-tab"></div>`;

  // reveal: 概要の「待っている／待たれている」から移るときは、一覧で見えるところまで動かす
  // （絞り込み・検索で隠れていたら、それらを解く）
  const select = (id, reveal = false) => {
    if (id !== state.selectedJobId) update({ selectedJobId: id, selectedDep: null });
    if (reveal) {
      const job = lookups.jobById.get(id);
      if (job && !(isVisible(job, filter, data.plan_on) && matchesQuery(job, query))) { setFilter(emptyFilter()); setQuery(""); }
      setScrollTo(id);
    }
  };
  const selectedJob = selected == null ? null : lookups.jobById.get(selected);

  // 変更できたら true、断られた・取り消したら false（入力欄は元の値に戻る）
  const editJob = async (id, fields) => {
    let done = true;
    try {
      await call("update_job", [id, fields]);
    } catch (e) {
      done = false;
      if (e.code === "milestone_repair") {
        // 変更は取り消されている。調整してよければ、同じ変更をもう一度（調整つきで）行う
        const yes = await showDialog({ title: tr("マイルストーンの整合性を調整"), component: RepairDialog,
          options: { plan: e.data.plan, text: e.message } });
        if (yes) done = (await attempt(() => call("update_job", [id, fields, true]), tr("変更できません"))) !== undefined;
      } else {
        await showError(e, tr("変更できません"));
      }
    }
    reload();
    return done;
  };

  const actions = {
    add: async () => {
      const id = await attempt(() => call("add_job"), tr("ワークフロー未登録"));
      if (id != null) { update({ selectedJobId: id, selectedDep: null }); setScrollTo(id); reload(); }
    },
    duplicate: async () => {
      if (selected == null) return infoDialog(tr("複製"), tr("複製する行を選択してください。"));
      const id = await attempt(() => call("duplicate_job", [selected]));
      if (id != null) { update({ selectedJobId: id, selectedDep: null }); setScrollTo(id); reload(); }
      return undefined;
    },
    remove: async () => {
      if (selected == null) return infoDialog(tr("削除"), tr("削除する行を選択してください。"));
      const count = await call("job_usage_count", [selected]);
      if (count > 0 && !(await confirmDialog(tr("削除の確認"), tr(
        "{entity_label}は {usage_count} 件から参照されています。削除すると、それらの参照が解除されます。続行しますか？",
        { entity_label: tr("このジョブ"), usage_count: count })))) return undefined;
      await attempt(() => call("delete_job", [selected]));
      update({ selectedJobId: null, selectedDep: null });
      reload();
      return undefined;
    },
  };

  const setTask = async (taskId, fields) => {
    const r = await attempt(() => call("set_task_override", [selected, taskId, fields]));
    if (r) {
      if (r.snapped) await infoDialog(tr("開始固定日"), r.snapped.message);
      const messages = [];
      if (r.raised) messages.push(tr("このタスクのマイルストーンが先行タスクより早かったため、先行タスクに合わせて自動的に引き上げました。"));
      if (r.changed) messages.push(tr("後継タスク{n_changed}件のマイルストーンが、変更後のマイルストーンより早かったため、整合性を保つよう自動的に合わせました。", { n_changed: r.changed }));
      if (messages.length) await infoDialog(tr("マイルストーンを自動調整しました"), messages.join("\n"));
    }
    reload();
    return r !== undefined;
  };

  // ジョブ固有のタスク（taskId が null なら追加）
  const editLocal = async (taskId) => {
    const form = await attempt(() => call("local_task_form", [selected, taskId]));
    if (!form) return;
    const fields = await showDialog({ title: taskId == null ? tr("固有タスクを追加") : tr("固有タスクを編集"),
      component: LocalTaskDialog, options: form });
    if (!fields) return;
    await attempt(() => call("save_local_task", [selected, taskId, fields]), tr("保存できません"));
    reload();
  };
  const deleteLocal = async (task) => {
    if (!(await confirmDialog(tr("削除の確認"), tr(
      "固有タスク「{name}」を削除しますか？（前後のタスクの依存は繋ぎ直します）", { name: task.name })))) return;
    await attempt(() => call("delete_local_task", [selected, task.id]), tr("削除できません"));
    reload();
  };

  return html`<div class="jobs-tab">
    <div class=${"jobs-main" + (side.collapsed ? " side-collapsed" : "")} style=${{ "--side-w": side.collapsed ? "36px"
      : side.width == null ? `clamp(${SIDE_MIN}px, 42%, ${SIDE_DEFAULT}px)` : `max(${SIDE_MIN}px, min(${side.width}px, calc(100% - ${LIST_MIN + 12}px)))` }}>
      <${JobsList} data=${data} filter=${filter} setFilter=${setFilter} filterOpen=${filterOpen} setFilterOpen=${setFilterOpen}
        query=${query} setQuery=${setQuery} sort=${sort} setSort=${setSort} selected=${selected}
        onSelect=${select} onEdit=${editJob} actions=${actions} scrollTo=${scrollTo} lookups=${lookups} />
      <div class="side-resizer" title=${tr("ドラッグして幅を変更")} onMouseDown=${startResize} hidden=${side.collapsed}></div>
      ${side.collapsed
        ? html`<aside class="jobs-side collapsed">
            <button class="side-toggle" title=${tr("右の欄を開く")} onClick=${() => saveSide({ ...side, collapsed: false })}>«</button>
            <span class="side-label">${selectedJob ? selectedJob.name : tr("ジョブの詳細")}</span>
          </aside>`
        : html`<aside class="jobs-side">
            <button class="side-toggle floating" title=${tr("右の欄をたたむ")} onClick=${() => saveSide({ ...side, collapsed: true })}>»</button>
            ${selectedJob
              ? html`<div class="jobs-right">
                  <${JobSummary} job=${selectedJob} data=${data} lookups=${lookups} onSelect=${select} />
                  <${TaskOverrides} jobId=${selected} data=${tasks} teams=${data.teams} onSet=${setTask}
                    onEditLocal=${editLocal} onDeleteLocal=${deleteLocal} />
                  <${Dependencies} jobId=${selected} deps=${deps} setDeps=${setDeps} reload=${reload} />
                </div>`
              : html`<div class="jobs-right empty card">
                  <div class="placeholder"><h3>${tr("ジョブを選んでください")}</h3>
                    <p>${tr("左の一覧でジョブを選ぶと、タスクごとの上書き（日数・チーム・開始固定日・状態など）と依存先ジョブを編集できます。")}</p>
                    <p class="muted">${tr("値はその場で編集できます。Enter またはフォーカスを外すと保存します。")}</p></div>
                </div>`}
          </aside>`}
    </div>
  </div>`;
}
