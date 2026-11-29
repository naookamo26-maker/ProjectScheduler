// ジョブ作成タブ（gui/tab_jobs.py の置き換え。ルールの判断は webapp/jobs.py にある）。
// 上から「絞り込み」、左に「ジョブ一覧」、右に「タスク上書き」と「依存先ジョブ」。
import { html, useEffect, useMemo, useRef, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { confirmDialog, infoDialog, showDialog, showError } from "./actions.js";
import { tr } from "./i18n.js";
import { state, update, useStore } from "./store.js";
import { VirtualList } from "./vlist.js";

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

export function FilterRow({ title, items, hidden, onChange }) {
  const toggle = (key) => {
    const next = new Set(hidden);
    if (next.has(key)) next.delete(key); else next.add(key);
    onChange(next);
  };
  return html`<div class="filter-row"><span class="filter-title">${title}</span>
    <span class="filter-items">${items.map((it) => html`<label class="filter-item" key=${String(it.key)}>
      <input type="checkbox" checked=${!hidden.has(it.key)} onChange=${() => toggle(it.key)} /> ${it.label}</label>`)}</span>
    <button class="btn small" onClick=${() => onChange(new Set())}>${tr("すべて表示")}</button>
    <button class="btn small" onClick=${() => onChange(new Set(items.map((i) => i.key)))}>${tr("すべて解除")}</button>
  </div>`;
}

function Filters({ data, filter, setFilter, open, setOpen }) {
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
  return html`<section class="section filters">
    <button class="collapse-head" aria-expanded=${open} onClick=${() => setOpen(!open)}>
      <span class="caret">${open ? "▼" : "▶"}</span> ${tr("絞り込み")}</button>
    ${open && html`<div class="filter-body">
      <${FilterRow} title=${tr("ワークフロー")} items=${data.workflows.map((w) => ({ key: w.id, label: w.name }))}
        hidden=${filter.workflow} onChange=${set("workflow")} />
      <${FilterRow} title=${tr("マイルストーン")}
        items=${data.milestones.map((m) => ({ key: m.id, label: m.name })).concat([{ key: NONE, label: tr("（未設定）") }])}
        hidden=${filter.milestone} onChange=${set("milestone")} />
      <${FilterRow} title=${tr("ジョブ タグ")} items=${tagItems} hidden=${filter.tag} onChange=${set("tag")} />
      <${FilterRow} title=${tr("タスク タグ")} items=${taskTagItems} hidden=${filter.taskTag} onChange=${set("taskTag")} />
      ${data.plan_on && html`<${FilterRow} title=${tr("確定状態")}
        items=${PLAN_ORDER.map((k) => ({ key: k, label: planLabels[k] }))} hidden=${filter.plan} onChange=${set("plan")} />`}
    </div>`}
  </section>`;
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

// ---- ジョブ一覧 ------------------------------------------------------------------------------

function planText(p) {
  if (p.kind === "changed") {
    return tr("変更 {changed}", { changed: p.changed }) + (p.unconfirmed ? tr("・未確定 {unconfirmed}", { unconfirmed: p.unconfirmed }) : "");
  }
  if (p.kind === "partial") return tr("一部未確定 {unconfirmed}", { unconfirmed: p.unconfirmed });
  return jobPlanLabels()[p.kind];
}

function JobRow({ job, data, selected, onSelect, onEdit }) {
  const wfOptions = data.workflows.map((w) => ({ value: w.id, label: w.name }));
  const msOptions = [{ value: "", label: tr("（未設定）") }].concat(data.milestones.map((m) => ({ value: m.id, label: m.name })));
  return html`<div class=${"jrow" + (selected ? " selected" : "")} data-job-id=${job.id}
      onMouseDown=${() => onSelect(job.id)}>
    <${CommitInput} class="c-name" value=${job.name} onCommit=${(v) => onEdit(job.id, { name: v })} />
    <${Select} className="c-wf" value=${job.workflow_id} options=${wfOptions}
      onChange=${(v) => onEdit(job.id, { workflow_id: Number(v) })} />
    <${Select} className="c-ms" value=${job.milestone_id} options=${msOptions}
      onChange=${(v) => onEdit(job.id, { milestone_id: v === "" ? null : Number(v) })} />
    <${CommitInput} class="c-prio" type="number" min="0" max="999" value=${job.priority} placeholder=${tr("（未指定）")}
      onCommit=${(v) => onEdit(job.id, { priority: v === "" ? null : Number(v) })} />
    <${CommitInput} class="c-tags" value=${job.tags} onCommit=${(v) => onEdit(job.id, { tags: v })} />
    ${data.plan_on && html`<span class=${"c-plan plan-" + job.plan.kind}>${planText(job.plan)}</span>`}
  </div>`;
}

function JobsList({ data, filter, sort, setSort, selected, onSelect, onEdit, actions, scrollTo }) {
  const wfName = useMemo(() => new Map(data.workflows.map((w) => [w.id, w.name])), [data]);
  const msName = useMemo(() => new Map(data.milestones.map((m) => [m.id, m.name])), [data]);
  const rows = useMemo(() => {
    const keys = {
      name: (j) => j.name, workflow: (j) => wfName.get(j.workflow_id) || "",
      milestone: (j) => [j.milestone_id == null, msName.get(j.milestone_id) || ""].join("\u0000"),
      priority: (j) => (j.priority == null ? [1, 0] : [0, j.priority]).join(":").padStart(8, "0"),
      tags: (j) => j.tags, plan: (j) => (j.plan ? PLAN_ORDER.indexOf(j.plan.kind) : 0),
    };
    const key = keys[sort.column];
    // 優先度は数値順に並べる（未指定は最後）
    const value = sort.column === "priority" ? (j) => (j.priority == null ? Infinity : j.priority) : key;
    const visible = data.jobs.filter((j) => isVisible(j, filter, data.plan_on));
    return visible.sort((a, b) => (sort.asc ? 1 : -1) * cmp(value(a), value(b)));
  }, [data, filter, sort, wfName, msName]);

  const head = (column, label) => html`<button class=${"jhead sortable" + (sort.column === column ? " sorted" : "")}
    onClick=${() => setSort({ column, asc: sort.column === column ? !sort.asc : true })}>
    ${label}${sort.column === column ? (sort.asc ? " ▲" : " ▼") : ""}</button>`;
  return html`<${Section} title=${tr("ジョブ")} className="jobs-section"
    toolbar=${html`<button class="btn" onClick=${actions.add}>${tr("＋ 追加")}</button>
      <button class="btn" onClick=${actions.duplicate}>${tr("複製")}</button>
      <button class="btn" onClick=${actions.remove}>${tr("－ 削除")}</button>
      <span class="count">${rows.length === data.jobs.length ? "" : `${rows.length} / `}${data.jobs.length}</span>`}>
    <div class=${"jrow jheader" }>
      ${head("name", tr("ジョブ名"))}${head("workflow", tr("ワークフロー"))}${head("milestone", tr("既定マイルストーン"))}
      ${head("priority", tr("優先度"))}${head("tags", tr("タグ"))}${data.plan_on && head("plan", tr("確定"))}
    </div>
    <${VirtualList} rows=${rows} rowKey=${(j) => j.id} scrollToKey=${scrollTo}
      renderRow=${(job) => html`<${JobRow} job=${job} data=${data} selected=${selected === job.id}
        onSelect=${onSelect} onEdit=${onEdit} />`} />
  </${Section}>`;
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

function TaskRow({ task, data, teams, onSet }) {
  const lock = task.locks;
  const plan = task.plan;
  const changed = plan && plan.changed;
  const msOptions = [{ value: "", label: tr("（既定: {default_ms_label}）", { default_ms_label: data.default_milestone_name || tr("未設定") }) }]
    .concat(task.milestone_options.map((o) => ({ value: o.id, label: o.name })));
  const teamOptions = [{ value: "", label: tr("（既定: {default_team_name}）", { default_team_name: task.default_team_name }) }]
    .concat(teams.map((t) => ({ value: t.id, label: t.name })));
  const statusOptions = [{ value: "", label: tr("未着手") }, { value: "in_progress", label: tr("進行中") }, { value: "done", label: tr("完了") }];
  return html`<tr class=${task.is_active ? "" : "off"} data-task-id=${task.id}>
    <td class="t-name">${task.name}</td>
    ${data.plan_on && html`<td class=${"t-plan" + (plan.confirmed == null ? " unconfirmed" : "") + (changed ? " changed" : "")}
      title=${changed ? plan.reasons.join("\n") : ""}>${plan.confirmed == null ? tr("未確定") : plan.confirmed}</td>`}
    <td class="t-active"><input type="checkbox" checked=${task.is_active} disabled=${!!lock.is_active} title=${lock.is_active || ""}
      onChange=${(e) => onSet(task.id, { is_active: e.target.checked })} /></td>
    <td><${CommitInput} class=${"t-days" + (plan && plan.days_tip ? " changed" : "")} type="number" min="0" max="9999"
      value=${task.override_days} placeholder=${tr("既定（{default_days}日）", { default_days: task.default_days })}
      disabled=${!!lock.override_days} title=${lock.override_days || (plan && plan.days_tip) || ""}
      onCommit=${(v) => onSet(task.id, { override_days: v === "" ? null : Number(v) })} /></td>
    <td><${Select} value=${task.milestone_id} options=${msOptions}
      onChange=${(v) => onSet(task.id, { milestone_id: v === "" ? null : Number(v) })} /></td>
    <td><${Select} className=${plan && plan.team_tip ? "changed" : ""} value=${task.team_id} options=${teamOptions}
      disabled=${!!lock.team_id} title=${lock.team_id || (plan && plan.team_tip) || ""}
      onChange=${(v) => onSet(task.id, { team_id: v === "" ? null : Number(v) })} /></td>
    <td><input type="date" class="t-pin" value=${task.start_pin_date || ""} disabled=${!!lock.start_pin_date}
      title=${lock.start_pin_date || ""} onChange=${(e) => onSet(task.id, { start_pin_date: e.target.value || null })} /></td>
    <td><${Select} value=${task.status} options=${statusOptions} disabled=${!!lock.status} title=${lock.status || ""}
      onChange=${(v) => onSet(task.id, { status: v === "" ? null : v })} /></td>
    <td><${CommitInput} class="t-tags" value=${task.tags} onCommit=${(v) => onSet(task.id, { tags: v })} /></td>
  </tr>`;
}

function TaskOverrides({ jobId, data, teams, onSet }) {
  return html`<${Section} title=${tr("タスク上書き（選択中のジョブ）")} className="tasks-section">
    <div class="table-scroll"><table class="grid tasks">
      <thead><tr><th>${tr("タスク名")}</th>${data && data.plan_on && html`<th>${tr("確定日程")}</th>`}<th>${tr("有効")}</th><th>${tr("日数")}</th>
        <th>${tr("マイルストーン")}</th><th>${tr("チーム")}</th><th>${tr("開始固定日")}</th><th>${tr("状態")}</th><th>${tr("タグ")}</th></tr></thead>
      <tbody>${data && data.tasks.map((t) => html`<${TaskRow} key=${t.id} task=${t} data=${data} teams=${teams} onSet=${onSet} />`)}</tbody>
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
  return html`<${Section} title=${tr("依存先ジョブ（展開してタスク単位の対応を確認・編集）")} className="deps-section"
    toolbar=${html`<button class="btn" onClick=${addLinks}>${tr("＋ 依存先ジョブ")}</button>
      <button class="btn" onClick=${deleteLink}>${tr("－ 依存先ジョブ")}</button>
      <button class="btn" onClick=${() => addPair(selLink())}>${tr("＋ タスク対応")}</button>
      <button class="btn" onClick=${deletePair}>${tr("－ タスク対応")}</button>`}>
    <div class="table-scroll"><table class="grid deps">
      <thead><tr><th>${tr("依存先ジョブ ／ タスク対応（先行→後続）")}</th><th>${tr("有効")}</th><th>${tr("種別")}</th></tr></thead>
      <tbody>${links.map((l) => html`<${LinkRows} key=${l.link_id} link=${l} isSel=${isSel} select=${select}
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
      <td><input type="checkbox" checked=${p.active} onClick=${(e) => e.stopPropagation()}
        onChange=${(e) => toggleActive(p, e.target.checked)} /></td>
      <td>${p.auto ? tr("自動") : tr("手動")}</td></tr>`)}`;
}

// ---- タブ本体 --------------------------------------------------------------------------------

const emptyFilter = () => ({ workflow: new Set(), milestone: new Set(), tag: new Set(), taskTag: new Set(), plan: new Set() });

export function JobsTab() {
  const s = useStore();
  const [data, setData] = useState(null);       // jobs_snapshot
  const [tasks, setTasks] = useState(null);     // job_tasks（選択中のジョブ）
  const [deps, setDeps] = useState(null);       // job_dependencies
  const [tick, setTick] = useState(0);          // 変更のあと、読み直す合図
  const [filter, setFilter] = useState(emptyFilter);
  const [filterOpen, setFilterOpen] = useState(false);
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

  if (!data) return html`<div class="jobs-tab"></div>`;

  const select = (id) => { if (id !== state.selectedJobId) update({ selectedJobId: id, selectedDep: null }); };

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

  return html`<div class="jobs-tab">
    <${Filters} data=${data} filter=${filter} setFilter=${setFilter} open=${filterOpen} setOpen=${setFilterOpen} />
    <div class="jobs-main">
      <${JobsList} data=${data} filter=${filter} sort=${sort} setSort=${setSort} selected=${selected}
        onSelect=${select} onEdit=${editJob} actions=${actions} scrollTo=${scrollTo} />
      <div class="jobs-right">
        <${TaskOverrides} jobId=${selected} data=${tasks} teams=${data.teams} onSet=${setTask} />
        <${Dependencies} jobId=${selected} deps=${deps} setDeps=${setDeps} reload=${reload} />
      </div>
    </div>
  </div>`;
}
