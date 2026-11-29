// 基本情報設定タブ（旧デスクトップ版の tab_basic_info.py の置き換え。データと規則は webapp/basic.py）。
// 上段にプロジェクト概要、下段にマイルストーン／チーム／休業日を横に3つ並べる。
// 入力欄は、フォーカスが外れたとき（Enter でも）に1回だけ保存する（1回の入力が1回の Undo）。
// 選んでいる行（マイルストーン・チーム／変動点・休業日）は state.basic に持ち、Undo で戻す UI 状態に含める。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { infoDialog, showDialog, showError } from "./actions.js";
import { currentLanguage, tr } from "./i18n.js";
import { DateField } from "./date_field.js";
import { state, update, useStore } from "./store.js";
import { CommitInput, Select } from "./tab_jobs.js";
import { RepairDialog } from "./tab_jobs.js";

const MAX_DATE = "2199-12-31";
const MIN_DATE = "1900-01-01";

async function attempt(fn, title) {
  try { return await fn(); } catch (e) { await showError(e, title); return undefined; }
}

// 追加用の入力ダイアログ。fields: [{key, label, type: "text"|"date"|"lines"|"select", value, options}]。
// submit(values) が失敗したら、ダイアログを閉じずに理由を出して、入力し直せる
function FormDialog({ options, close }) {
  const [values, setValues] = useState(() => Object.fromEntries(options.fields.map((f) => [f.key, f.value == null ? "" : f.value])));
  // OK は最新の値で送る（日付欄で Enter を押すと、欄の確定と OK が同じ操作の中で続くため、描き直しを待たない）
  const latest = useRef(values);
  const [error, setError] = useState("");
  const set = (key, v) => { latest.current = { ...latest.current, [key]: v }; setValues(latest.current); };
  const ok = async () => {
    try { await options.submit(latest.current); close(true); } catch (e) { setError(e.message); }
  };
  return html`<div class="body">
      ${options.fields.map((f) => html`<div class="row" key=${f.key}><label for=${"f-" + f.key}>${f.label}</label>
        ${f.type === "select"
          ? html`<${Select} value=${values[f.key]} options=${f.options} onChange=${(v) => set(f.key, v)} />`
          : f.type === "date"
            ? html`<${DateField} id=${"f-" + f.key} value=${values[f.key]} min=${MIN_DATE} max=${MAX_DATE} onChange=${(v) => set(f.key, v)}
                onKeyDown=${(e) => { if (e.key === "Enter") { e.target.blur(); ok(); } }} />`
            : html`<input id=${"f-" + f.key} type=${f.type === "date" ? "date" : f.type === "lines" ? "number" : "text"} value=${values[f.key]}
              min=${f.type === "date" ? MIN_DATE : f.type === "lines" ? 0 : undefined} max=${f.type === "date" ? MAX_DATE : f.type === "lines" ? 999 : undefined}
              placeholder=${f.type === "lines" ? tr("指定なし") : ""}
              onInput=${(e) => set(f.key, e.target.value)} onKeyDown=${(e) => { if (e.key === "Enter") ok(); }} />`}</div>`)}
      ${error && html`<div class="form-error" role="alert">${error}</div>`}
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(false)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${ok}>OK</button></div>`;
}

const linesValue = (text) => (text === "" || text == null ? null : Number(text));
const teamValue = (v) => (v === "" || v == null ? null : Number(v));

function Panel({ title, count, toolbar, children, className }) {
  return html`<section class=${"bpanel " + (className || "")}><header><h3>${title}${count != null && html`<span class="count">${count}</span>`}</h3>
    <div class="toolbar">${toolbar}</div></header>
    <div class="bbody">${children}</div></section>`;
}

const DAY_MS = 86400000;
const parseDay = (text) => (text ? Date.parse(text + "T00:00:00Z") : NaN);
const todayText = () => { const d = new Date(); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };

// 曜日の短い表記（表示言語に合わせる。訳の辞書は使わず、ブラウザの書式に任せる）
function weekday(text) {
  const t = parseDay(text);
  if (Number.isNaN(t)) return "";
  const lang = currentLanguage().replace("_", "-");
  try { return new Intl.DateTimeFormat(lang, { weekday: "short", timeZone: "UTC" }).format(new Date(t)); } catch (e) { return ""; }
}

// 開発開始日からマイルストーンまでの道のり（今日の位置も出す）
function Timeline({ start, milestones }) {
  const s0 = parseDay(start);
  const points = milestones.map((m) => ({ ...m, t: parseDay(m.end_date) })).filter((m) => !Number.isNaN(m.t)).sort((a, b) => a.t - b.t);
  if (Number.isNaN(s0) || points.length === 0) return null;
  const end = Math.max(s0 + DAY_MS, points[points.length - 1].t);
  const pos = (t) => `${Math.min(100, Math.max(0, ((t - s0) / (end - s0)) * 100))}%`;
  const today = parseDay(todayText());
  const days = (t) => Math.round((t - today) / DAY_MS);
  return html`<div class="btimeline" aria-hidden="true">
    <div class="bt-line"></div>
    ${today >= s0 && today <= end && html`<div class="bt-today" style=${{ left: pos(today) }}><span>${tr("今日")}</span></div>`}
    <div class="bt-point start" style=${{ left: "0%" }}><i></i><span class="bt-label"><b>${tr("開発開始日")}</b><small>${start}</small></span></div>
    ${points.map((m, i) => html`<div key=${m.id} class=${"bt-point" + (i % 2 ? " below" : "") + (i === points.length - 1 ? " last" : "") + (m.t < today ? " past" : "")}
        style=${{ left: pos(m.t) }} title=${m.name + " " + m.end_date}>
      <i></i><span class="bt-label"><b>${m.name}</b><small>${m.end_date}${m.t >= today ? " · " + tr("あと{n}日", { n: days(m.t) }) : ""}</small></span></div>`)}
  </div>`;
}

export function BasicTab() {
  const s = useStore();
  const [data, setData] = useState(null);
  const sel = s.basic;
  const setSel = (patch) => update({ basic: { ...state.basic, ...patch } });
  const reload = () => call("basic_data").then(setData).catch((e) => showError(e));
  useEffect(() => { reload(); }, [s.dataRevision]);
  if (!data) return html`<div class="basic"></div>`;

  // 変更を保存して読み直す。保存できたら true、断られた・取り消したら false（入力欄は元の値に戻る）
  const run = async (fn, title = tr("変更できません")) => {
    const r = await attempt(fn, title);
    await reload();
    return r !== undefined;
  };
  // マイルストーンの整合性の確認つき（変更は取り消されているので、調整してよければ調整つきで呼び直す）
  const withRepair = async (name, args) => {
    try { await call(name, args); await reload(); return true; } catch (e) {
      if (e.code !== "milestone_repair") { await showError(e, tr("変更できません")); await reload(); return false; }
      const yes = await showDialog({ title: tr("マイルストーンの整合性を調整"), component: RepairDialog, options: { plan: e.data.plan, text: e.message } });
      if (!yes) { await reload(); return false; }
      return run(() => call(name, [...args, true]));
    }
  };

  const form = (title, fields, submit) => showDialog({ title, component: FormDialog, options: { fields, submit } });

  // ---- プロジェクト概要 ----
  const project = html`<section class="bproject"><h3>${tr("プロジェクト概要")}</h3>
    <div class="bproject-fields">
      <div class="row"><label for="p-name">${tr("プロジェクト名")}</label>
        <${CommitInput} id="p-name" class="p-name" value=${data.project.name} onCommit=${(v) => run(() => call("set_project", [{ name: v }]))} /></div>
      <div class="row"><label for="p-start">${tr("開発開始日")}</label>
        <${CommitInput} id="p-start" type="date" min=${MIN_DATE} max=${MAX_DATE} value=${data.project.start_date}
          onCommit=${(v) => run(() => call("set_project", [{ start_date: v }]))} /></div>
    </div>
    <${Timeline} start=${data.project.start_date} milestones=${data.milestones} /></section>`;

  // ---- マイルストーン ----
  const addMilestone = () => form(tr("マイルストーンを追加"), [
    { key: "name", label: tr("マイルストーン名"), type: "text", value: "" },
    { key: "end_date", label: tr("締切日"), type: "date", value: todayText() },
  ], async (v) => { const id = await call("add_milestone", [v.name || null, v.end_date]); setSel({ ms: id }); await reload(); });
  const deleteMilestone = async () => {
    if (sel.ms == null) return infoDialog(tr("削除"), tr("削除する行を選択してください。"));
    const count = await attempt(() => call("milestone_usage", [sel.ms]));
    if (count === undefined) return undefined;
    if (count > 0) {
      const yes = await showDialog({ title: tr("削除の確認"),
        body: tr("{entity_label}は {usage_count} 件から参照されています。削除すると、それらの参照が解除されます。続行しますか？", { entity_label: tr("このマイルストーン"), usage_count: count }),
        buttons: [{ label: tr("キャンセル"), value: false }, { label: tr("削除"), value: true, primary: true }] });
      if (!yes) return undefined;
    }
    return withRepair("delete_milestone", [sel.ms]).then((done) => { if (done) setSel({ ms: null }); });
  };
  const milestones = html`<${Panel} title=${tr("マイルストーン")} count=${data.milestones.length} className="p-ms" toolbar=${html`
      <button class="btn small" onClick=${addMilestone}>${tr("＋ 追加")}</button>
      <button class="btn small" onClick=${deleteMilestone}>${tr("－ 削除")}</button>`}>
    <table class="btable"><thead><tr><th>${tr("マイルストーン")}</th><th>${tr("締切日")}</th><th>${tr("備考")}</th></tr></thead>
      <tbody>${data.milestones.map((m) => html`<tr key=${m.id} class=${"ms-row" + (sel.ms === m.id ? " selected" : "")} onClick=${() => setSel({ ms: m.id })}>
        <td><${CommitInput} value=${m.name} onCommit=${(v) => run(() => call("update_milestone", [m.id, { name: v }]))} /></td>
        <td><${CommitInput} type="date" min=${MIN_DATE} max=${MAX_DATE} value=${m.end_date} onCommit=${(v) => withRepair("update_milestone", [m.id, { end_date: v }])} /></td>
        <td><${CommitInput} value=${m.note} onCommit=${(v) => run(() => call("update_milestone", [m.id, { note: v }]))} /></td></tr>`)}</tbody></table><//>`;

  // ---- チーム（上位＝チーム、子＝既定値＋期間中の変動点） ----
  const team = sel.team;
  const selectedTeamId = team ? team.team_id : null;
  const addTeam = () => form(tr("チームを追加"), [
    { key: "name", label: tr("チーム名"), type: "text", value: "" },
    { key: "max_lines", label: tr("同時ライン数（開発開始日からの既定値）"), type: "lines", value: "" },
  ], async (v) => { const id = await call("add_team", [v.name || null, linesValue(v.max_lines)]); setSel({ team: { kind: "team", team_id: id } }); await reload(); });
  const deleteTeam = async () => {
    if (selectedTeamId == null) return infoDialog(tr("削除"), tr("削除するチームを選択してください。"));
    const done = await attempt(() => call("delete_team", [selectedTeamId]), tr("削除できません"));
    if (done) setSel({ team: null });
    await reload();
    return undefined;
  };
  const addChange = async () => {
    if (selectedTeamId == null) return infoDialog(tr("追加"), tr("変動点を追加するチームを選択してください。"));
    const t = data.teams.find((x) => x.id === selectedTeamId);
    const day = await attempt(() => call("suggest_capacity_date", [selectedTeamId]));
    if (day === undefined) return undefined;
    return form(tr("同時ライン数の変動点を追加"), [
      { key: "start_date", label: tr("適用開始日"), type: "date", value: day },
      { key: "lines", label: tr("同時ライン数"), type: "lines", value: t.max_lines == null ? "" : t.max_lines },
    ], async (v) => { const id = await call("add_capacity_change", [selectedTeamId, v.start_date, linesValue(v.lines)]);
      setSel({ team: { kind: "capacity_change", team_id: selectedTeamId, change_id: id } }); await reload(); });
  };
  const deleteChange = async () => {
    if (!team || team.kind !== "capacity_change") return infoDialog(tr("削除"), tr("削除する変動点を選択してください（既定値の行は削除できません）。"));
    if (await run(() => call("delete_capacity_change", [team.change_id]))) setSel({ team: { kind: "team", team_id: team.team_id } });
    return undefined;
  };
  const isSel = (kind, teamId, changeId) => team && team.kind === kind && team.team_id === teamId && (changeId == null || team.change_id === changeId);
  const teams = html`<${Panel} title=${tr("チーム")} count=${data.teams.length} className="p-team" toolbar=${html`
      <button class="btn small" onClick=${addTeam}>${tr("＋ チーム")}</button><button class="btn small" onClick=${deleteTeam}>${tr("－ チーム")}</button>
      <button class="btn small" onClick=${addChange}>${tr("＋ 変動点")}</button><button class="btn small" onClick=${deleteChange}>${tr("－ 変動点")}</button>`}>
    <div class="tree"><div class="tree-head"><span>${tr("チーム名 ／ 適用開始日")}</span><span>${tr("ライン数")}</span></div>
    ${data.teams.map((t) => html`<div class="tree-team" key=${t.id}>
      <div class=${"tree-row team" + (isSel("team", t.id) ? " selected" : "")} onClick=${() => setSel({ team: { kind: "team", team_id: t.id } })}>
        <span class="team-name"><i class="sw" style=${{ background: t.color }}></i>
          <${CommitInput} value=${t.name} onCommit=${(v) => run(() => call("update_team", [t.id, { name: v }]))} /></span><span></span></div>
      <div class=${"tree-row child default" + (isSel("default_capacity", t.id) ? " selected" : "")} onClick=${() => setSel({ team: { kind: "default_capacity", team_id: t.id } })}>
        <span class="fixed-date">${data.project.start_date}</span>
        <${CommitInput} type="number" min="0" max="999" placeholder=${tr("指定なし")} value=${t.max_lines}
          onCommit=${(v) => run(() => call("update_team", [t.id, { max_lines: linesValue(v) }]))} /></div>
      ${t.changes.map((c) => html`<div key=${c.id} class=${"tree-row child" + (isSel("capacity_change", t.id, c.id) ? " selected" : "")}
        onClick=${() => setSel({ team: { kind: "capacity_change", team_id: t.id, change_id: c.id } })}>
        <${CommitInput} type="date" min=${MIN_DATE} max=${MAX_DATE} value=${c.start_date} onCommit=${(v) => run(() => call("update_capacity_change", [c.id, { start_date: v }]))} />
        <${CommitInput} type="number" min="0" max="999" placeholder=${tr("指定なし")} value=${c.lines}
          onCommit=${(v) => run(() => call("update_capacity_change", [c.id, { lines: linesValue(v) }]))} /></div>`)}
    </div>`)}</div><//>`;

  // ---- 休業日 ----
  const teamOptions = [{ value: "", label: tr("（全チーム共通）") }].concat(data.teams.map((t) => ({ value: t.id, label: t.name })));
  const addHoliday = async () => {
    const day = await attempt(() => call("suggest_holiday_date", [null]));
    if (day === undefined) return undefined;
    return form(tr("休業日を追加"), [
      { key: "date", label: tr("日付"), type: "date", value: day },
      { key: "team_id", label: tr("対象チーム"), type: "select", value: "", options: teamOptions },
    ], async (v) => { const id = await call("add_holiday", [v.date, teamValue(v.team_id)]); setSel({ hol: id }); await reload(); });
  };
  const deleteHoliday = async () => {
    if (sel.hol == null) return infoDialog(tr("削除"), tr("削除する行を選択してください。"));
    if (await run(() => call("delete_holiday", [sel.hol]))) setSel({ hol: null });
    return undefined;
  };
  const holidays = html`<${Panel} title=${tr("休業日")} count=${data.holidays.length} className="p-hol" toolbar=${html`
      <button class="btn small" onClick=${addHoliday}>${tr("＋ 追加")}</button><button class="btn small" onClick=${deleteHoliday}>${tr("－ 削除")}</button>`}>
    <table class="btable"><thead><tr><th>${tr("日付")}</th><th>${tr("対象チーム")}</th><th>${tr("備考")}</th></tr></thead>
      <tbody>${data.holidays.map((h) => html`<tr key=${h.id} class=${"hol-row" + (sel.hol === h.id ? " selected" : "")} onClick=${() => setSel({ hol: h.id })}>
        <td class="hol-date"><${CommitInput} type="date" min=${MIN_DATE} max=${MAX_DATE} value=${h.date} onCommit=${(v) => run(() => call("update_holiday", [h.id, { date: v }]))} />
          <span class="wd">${weekday(h.date)}</span></td>
        <td><${Select} value=${h.team_id == null ? "" : h.team_id} options=${teamOptions} onChange=${(v) => run(() => call("update_holiday", [h.id, { team_id: teamValue(v) }]))} /></td>
        <td><${CommitInput} value=${h.note} onCommit=${(v) => run(() => call("update_holiday", [h.id, { note: v }]))} /></td></tr>`)}</tbody></table><//>`;

  return html`<div class="basic">${project}<div class="bcols">${milestones}${teams}${holidays}</div></div>`;
}
