// ガントチャートの「タスクの編集」（右の欄）と右クリックメニュー。旧デスクトップ版の gantt_task_editor.py の置き換え。
// 値の判断（進行中・完了では効かない欄を書かない、開始固定日の休業日補正など）は Python 側
// （webapp/gantt.py の gantt_edit）にある。ここは、選んだタスクの今の値を見せて、操作を送るだけ。
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { tr } from "./i18n.js";
import { DateField } from "./date_field.js";
import { CommitInput, OverrideNumber, Select } from "./tab_jobs.js";

const MIXED = "__mixed__";
const STARTED = ["in_progress", "done"];

// 選んだタスクの値が揃っていればその値、揃っていなければ MIXED
const common = (rows, pick) => {
  const first = pick(rows[0]);
  return rows.every((r) => pick(r) === first) ? first : MIXED;
};

function statusOptions() {
  return [{ value: "", label: tr("未着手") }, { value: "in_progress", label: tr("進行中") }, { value: "done", label: tr("完了") }];
}

function Row({ label, children, hint }) {
  return html`<div class="erow"><span class="k">${label}</span><span class="v">${children}${hint ? html`<div class="hint">${hint}</div>` : null}</span></div>`;
}

// 複数選択のときの選択欄。値が揃っていなければ「（複数の値）」を先頭に出す（触らなければ変えない）
function MultiSelect({ value, options, onChange, disabled, title }) {
  const opts = value === MIXED ? [{ value: MIXED, label: tr("（複数の値）") }, ...options] : options;
  return html`<${Select} value=${value === null || value === undefined ? "" : value} options=${opts} disabled=${disabled} title=${title}
    onChange=${(v) => { if (v !== MIXED) onChange(v); }} />`;
}

export function TaskEditor({ data, edit, saveFact, shift, askTags, onClear }) {
  const rows = data ? data.rows : [];
  if (!rows.length) return null;
  const { teams, milestones } = data;
  const teamOpts = (blank) => [{ value: "", label: blank }, ...teams.map((t) => ({ value: t.id, label: t.name }))];
  const msOpts = (blank) => [{ value: "", label: blank }, ...milestones.map((m) => ({ value: m.id, label: m.name }))];
  const num = (v) => (v === "" ? null : Number(v));

  if (rows.length === 1) {
    const r = rows[0];
    const started = STARTED.includes(r.status); const done = r.status === "done";
    const lockTip = tr("進行中・完了のタスクは実績の日付で置くので、この欄は使いません（実績の日付は、ガントチャートのタスクの編集ウィンドウで直せます）。");
    const note = done ? tr("完了のタスクは、実績の開始日〜終了日に置きます。開始固定日・日数・チームは使いません。")
      : started ? tr("進行中のタスクは、実績の開始日から始まり、今の日数・チームで終わりが決まります。開始固定日は使いません。") : "";
    const holiday = r.fact_holidays.length ? tr("（{days} は休業日です。実際に作業した日として、そのまま記録します）", { days: r.fact_holidays.join(tr("・")) }) : "";
    return html`<div class="editor">
      <h3>${tr("タスクの編集")}</h3>
      <${Row} label=${tr("計算上の日程")}>${r.start ? tr("{start:%Y-%m-%d} 〜 {last_day:%Y-%m-%d}（{working_days}営業日）", { start: r.start, last_day: r.last_day, working_days: r.working_days }) : tr("（計算中）")}</${Row}>
      <${Row} label=${tr("開始固定日")}>
        <${DateField} class="e-pin" value=${r.start_pin_date} disabled=${started} title=${started ? lockTip : ""}
          onChange=${(v) => edit("set_pin", v || null)} />
        <button class="btn small e-pin-now" disabled=${started || !r.start} onClick=${() => edit("pin")}>${tr("今の開始日で固定")}</button></${Row}>
      <${Row} label=${tr("日数")}>
        <${OverrideNumber} className="e-days" value=${r.override_days} defaultValue=${r.default_days} disabled=${done} title=${done ? lockTip : ""}
          placeholder=${tr("既定（{default_days}日）", { default_days: r.default_days })} onCommit=${(v) => edit("days", v)} /></${Row}>
      <${Row} label=${tr("チーム")}>
        <${Select} className="e-team" value=${r.team_id} options=${teamOpts(tr("（既定: {default_team_name}）", { default_team_name: r.default_team_name }))}
          disabled=${done} title=${done ? lockTip : ""} onChange=${(v) => edit("team", num(v))} /></${Row}>
      <${Row} label=${tr("マイルストーン")}>
        <${Select} className="e-ms" value=${r.milestone_id} options=${msOpts(tr("（既定: {default_milestone_name}）", { default_milestone_name: r.default_milestone_name }))}
          onChange=${(v) => edit("milestone", num(v))} /></${Row}>
      <${Row} label=${tr("状態")}>
        <${Select} className="e-status" value=${r.status} options=${statusOptions()} onChange=${(v) => edit("status", v === "" ? null : v)} /></${Row}>
      ${started ? html`<${Row} label=${tr("実績の開始日")}>
        <${DateField} class="e-fact-start" value=${r.fact_start} onChange=${(v) => (v ? saveFact(v, done ? r.fact_last_day : null) : false)} /></${Row}>` : null}
      ${done ? html`<${Row} label=${tr("実績の終了日")}>
        <${DateField} class="e-fact-end" value=${r.fact_last_day} onChange=${(v) => (v ? saveFact(r.fact_start, v) : false)} /></${Row}>` : null}
      ${started ? html`<div class="hint e-note">${note}${holiday}</div>` : null}
      <${Row} label=${tr("有効")}>
        <label><input type="checkbox" class="e-active" checked=${r.is_active} disabled=${started}
          title=${started ? tr("進行中・完了のタスクは無効にできません（実行しないことにするときは、先に状態を未着手に戻してください）。") : ""}
          onChange=${(e) => edit("active", e.target.checked)} /> ${tr("このタスクを実行する")}</label></${Row}>
      <${Row} label=${tr("タグ")}>
        <${CommitInput} class="e-tags" value=${r.tags} placeholder=${tr("カンマ区切り")} onCommit=${(v) => edit("tags", v)} /></${Row}>
    </div>`;
  }

  // 複数選択: 開始日をずらす・固定の解除・チーム・マイルストーン・状態・有効・タグ（日数は編集できない）
  const notStarted = rows.filter((r) => !STARTED.includes(r.status));
  const notDone = rows.filter((r) => r.status !== "done");
  const startedCount = rows.length - notStarted.length;
  return html`<div class="editor multi">
    <h3>${tr("{n_rows}件のタスクを編集", { n_rows: rows.length })}</h3>
    <${ShiftRow} disabled=${!notStarted.length} shift=${shift} />
    <${Row} label=${tr("開始日の固定")}>
      <button class="btn small e-unpin" disabled=${!notStarted.some((r) => r.start_pin_date)} onClick=${() => edit("unpin")}>${tr("固定を解除")}</button></${Row}>
    <${Row} label=${tr("日数")}><span class="muted">${tr("複数選択時は編集できません")}</span></${Row}>
    <${Row} label=${tr("チーム")}>
      <${MultiSelect} value=${common(rows, (r) => r.team_id)} options=${teamOpts(tr("（既定を使用）"))} disabled=${!notDone.length}
        onChange=${(v) => edit("team", num(v))} /></${Row}>
    <${Row} label=${tr("マイルストーン")}>
      <${MultiSelect} value=${common(rows, (r) => r.milestone_id)} options=${msOpts(tr("（既定を使用）"))} onChange=${(v) => edit("milestone", num(v))} /></${Row}>
    <${Row} label=${tr("状態")}>
      <${MultiSelect} value=${common(rows, (r) => r.status)} options=${statusOptions()} onChange=${(v) => edit("status", v === "" ? null : v)} /></${Row}>
    ${startedCount ? html`<div class="hint e-note">${tr("進行中・完了のタスク（{n}件）には、ずらす・固定の解除・有効／無効は適用しません（実績の日付で置くため。完了のタスクはチームも変えません）。", { n: startedCount })}</div>` : null}
    <${Row} label=${tr("有効")}>
      <label><${TriCheck} value=${common(rows, (r) => r.is_active)} disabled=${!notStarted.length} onChange=${(v) => edit("active", v)} /> ${tr("これらのタスクを実行する")}</label></${Row}>
    <${Row} label=${tr("タグ")}>
      <button class="btn small e-tag-add" onClick=${() => askTags("tags_add")}>${tr("タグを追加…")}</button>
      <button class="btn small e-tag-remove" onClick=${() => askTags("tags_remove")}>${tr("タグを外す…")}</button></${Row}>
  </div>`;
}

function ShiftRow({ disabled, shift }) {
  const [n, setN] = useState(1);
  return html`<${Row} label=${tr("開始日")}>
    <span>${tr("移動")}</span>
    <input type="number" class="e-shift" min="-999" max="999" value=${n} disabled=${disabled} onInput=${(e) => setN(Number(e.target.value))} />
    <span>${tr(" 営業日")}</span>
    <button class="btn small e-shift-go" disabled=${disabled || !n} onClick=${() => shift(n)}>${tr("ずらす")}</button></${Row}>`;
}

// 値が揃っていないときは「中間」の印を出すチェックボックス
function TriCheck({ value, disabled, onChange }) {
  const ref = useRef(null);
  useEffect(() => { if (ref.current) ref.current.indeterminate = value === MIXED; }, [value]);
  return html`<input type="checkbox" class="e-active-multi" ref=${ref} checked=${value === true} disabled=${disabled}
    onChange=${(e) => onChange(e.target.checked)} />`;
}

// ---- 右クリックメニュー --------------------------------------------------------------------------

export function ContextMenu({ at, data, edit, openEditor, askDays, close }) {
  // 出したらすぐ Esc・外のクリックで閉じられるよう、描いた直後（画面に出る前）に受け付けを始める
  useLayoutEffect(() => {
    const away = (e) => { if (!e.target.closest(".ctxmenu")) close(); };
    const esc = (e) => { if (e.key === "Escape") close(); };
    document.addEventListener("mousedown", away, true);
    document.addEventListener("keydown", esc, true);
    window.addEventListener("blur", close);
    return () => { document.removeEventListener("mousedown", away, true); document.removeEventListener("keydown", esc, true); window.removeEventListener("blur", close); };
  }, []);
  const rows = data.rows;
  if (!rows.length) return null;
  const notStarted = rows.filter((r) => !STARTED.includes(r.status));
  const notDone = rows.filter((r) => r.status !== "done");
  const title = rows.length === 1 ? `${rows[0].job_name} / ${rows[0].task_name}` : tr("選択中の{n}件のタスク", { n: rows.length });
  const item = (label, run, { disabled = false, checked = false } = {}) => html`<button class=${"ctx-item" + (checked ? " checked" : "")} disabled=${disabled}
    onClick=${() => { close(); run(); }}>${label}</button>`;
  const currentStatus = common(rows, (r) => r.status);
  const currentTeam = common(rows, (r) => r.team_id);
  // 画面の外へはみ出さないように寄せる。サブメニューは、右に出る余地が無ければ左に出す
  const style = { left: `${Math.min(at.x, window.innerWidth - 200)}px`, top: `${Math.min(at.y, window.innerHeight - 250)}px` };
  const flip = at.x > window.innerWidth - 400;
  return html`<div class="ctxmenu" role="menu" style=${style}>
    <div class="ctx-title">${title}</div><div class="ctx-sep"></div>
    ${item(tr("編集…"), openEditor)}
    ${item(tr("開始日を固定"), () => edit("pin"), { disabled: !notStarted.length })}
    ${item(tr("固定を解除"), () => edit("unpin"), { disabled: !notStarted.some((r) => r.start_pin_date) })}
    ${item(tr("日数を増減…"), askDays, { disabled: !notDone.length })}
    ${item(tr("既定の日数に戻す"), () => edit("days_reset"), { disabled: !notDone.some((r) => r.override_days != null) })}
    <div class="ctx-sep"></div>
    <${Submenu} label=${tr("状態")} flip=${flip}>
      ${[["", tr("未着手")], ["in_progress", tr("進行中")], ["done", tr("完了")]].map(([v, label]) => item(label, () => edit("status", v === "" ? null : v),
        { checked: (currentStatus === MIXED ? null : (currentStatus || "")) === v }))}
    </${Submenu}>
    <${Submenu} label=${tr("チーム")} flip=${flip} disabled=${!notDone.length}>
      ${item(tr("（既定を使用）"), () => edit("team", null), { checked: currentTeam === null })}
      ${data.teams.map((t) => item(t.name, () => edit("team", t.id), { checked: currentTeam === t.id }))}
    </${Submenu}>
    <div class="ctx-sep"></div>
    ${item(tr("無効にする"), () => edit("disable"), { disabled: !notStarted.length })}
  </div>`;
}

// 右に開く入れ子のメニュー（マウスを乗せる・押すと開く）
function Submenu({ label, flip, disabled, children }) {
  const [open, setOpen] = useState(false);
  return html`<div class="ctx-sub" onMouseEnter=${() => !disabled && setOpen(true)} onMouseLeave=${() => setOpen(false)}>
    <button class=${"ctx-item has-sub" + (open ? " open" : "")} disabled=${disabled} onClick=${() => setOpen(!open)}>${label}<span class="arrow">▸</span></button>
    ${open ? html`<div class=${"ctxmenu ctx-submenu" + (flip ? " flip" : "")} role="menu">${children}</div>` : null}
  </div>`;
}
