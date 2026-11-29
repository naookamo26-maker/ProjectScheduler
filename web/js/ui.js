// 画面の共通部品: メニュー・タブ・計画の状態帯・ダイアログ・トースト・空の状態の案内・オプション画面。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import {
  TAB_COUNT, newProject, openProject, quit, redo, save, saveAs, showAbout, showOptions, undo,
} from "./actions.js";
import { menuLabel, tr } from "./i18n.js";
import { GanttTab } from "./tab_gantt.js";
import { runPlanAction, useCanConfirmSelected } from "./plan_actions.js";
import { JobsTab } from "./tab_jobs.js";
import { state, update, useStore } from "./store.js";

// ---- メニュー ---------------------------------------------------------------------------------

function Menu({ id, label, items, openId, setOpenId }) {
  const open = openId === id;
  return html`<div class="menu" onMouseEnter=${() => openId && setOpenId(id)}>
    <button aria-haspopup="true" aria-expanded=${open} onClick=${() => setOpenId(open ? null : id)}>${label}</button>
    ${open && html`<div class="menu-list" role="menu">
      ${items.map((item, i) => item === "-"
        ? html`<div class="menu-sep" key=${i}></div>`
        : html`<button class="menu-item" role="menuitem" key=${i} disabled=${item.disabled}
            onClick=${() => { setOpenId(null); item.run(); }}>
            <span>${item.label}</span><span class="shortcut">${item.shortcut || ""}</span>
          </button>`)}
    </div>`}
  </div>`;
}

export function MenuBar() {
  const s = useStore();
  const [openId, setOpenId] = useState(null);
  useEffect(() => {
    const close = (e) => { if (!e.target.closest(".menu")) setOpenId(null); };
    const esc = (e) => { if (e.key === "Escape") setOpenId(null); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, []);

  const project = s.app && s.app.project;
  const isOpen = !!(project && project.open);
  const file = [
    { label: menuLabel(tr("新規プロジェクト(&N)...")), run: newProject },
    { label: menuLabel(tr("プロジェクトを開く(&O)...")), run: () => openProject() },
    "-",
    { label: menuLabel(tr("保存(&S)")), shortcut: "Ctrl+S", run: save, disabled: !isOpen },
    { label: menuLabel(tr("名前を付けて保存(&A)...")), shortcut: "Ctrl+Shift+S", run: saveAs, disabled: !isOpen },
    "-",
    { label: menuLabel(tr("終了(&X)")), run: quit },
  ];
  const edit = [
    { label: tr("元に戻す"), shortcut: "Ctrl+Z", run: undo, disabled: !(isOpen && project.can_undo) },
    { label: tr("やり直す"), shortcut: "Ctrl+Y", run: redo, disabled: !(isOpen && project.can_redo) },
    "-",
    { label: menuLabel(tr("オプション(&O)...")), run: () => showOptions(OptionsForm) },
  ];
  const help = [{ label: menuLabel(tr("バージョン情報(&A)...")), run: showAbout, disabled: !s.app }];
  const common = { openId, setOpenId };
  return html`<nav class="menubar">
    <${Menu} id="file" label=${menuLabel(tr("ファイル(&F)"))} items=${file} ...${common} />
    <${Menu} id="edit" label=${menuLabel(tr("編集(&E)"))} items=${edit} ...${common} />
    <${Menu} id="help" label=${menuLabel(tr("ヘルプ(&H)"))} items=${help} ...${common} />
  </nav>`;
}

// ---- 計画の状態帯・タブ・空の状態 ---------------------------------------------------------------------

// 計画の状態帯。操作ボタンはガントチャートタブを開いているときだけ出し、計算中は押せない。
// ボタンの有無で帯の高さが変わらないよう、ボタンが無いときもボタンぶんの高さを取る
const PLAN_BUTTONS = {
  unconfirmed: ["confirm"], confirmed: ["replan", "clear"],
  draft: ["confirm", "confirm_selected", "discard", "replan", "clear"],
};

export function PlanBand() {
  const s = useStore();
  const band = s.app && s.app.plan_band;
  const onGantt = s.tab === 3;
  const canSelected = useCanConfirmSelected(!!band && band.status === "draft" && onGantt && band.ready);
  if (!band) return null;
  const titles = { unconfirmed: tr("未確定"), confirmed: tr("確定済み"), draft: tr("変更案") };
  const labels = {
    confirm: band.status === "draft" ? tr("変更を確定") : tr("確定する"), confirm_selected: tr("選択した変更を確定"),
    discard: tr("変更を破棄"), replan: tr("全面再計画…"), clear: tr("未確定に戻す"),
  };
  const buttons = onGantt ? PLAN_BUTTONS[band.status] : [];
  return html`<div class="plan-band" data-status=${band.status}>
    <span class="title">${titles[band.status]}</span><span class="detail">${band.detail}</span>
    <span class="band-buttons">${buttons.map((a) => html`<button class=${"btn small band-" + a} key=${a}
      disabled=${!band.ready || (a === "confirm_selected" && !canSelected)} onClick=${() => runPlanAction(a)}>${labels[a]}</button>`)}</span>
  </div>`;
}

export function EmptyState({ title, text, note }) {
  return html`<div class="empty-state"><h2>${title}</h2><p>${text}</p>${note && html`<p class="note">${note}</p>`}</div>`;
}

// タブの一覧。タブごとの中身は、段階（P2〜P6）で移すときに panel を差し替える。
export function tabDefinitions() {
  const migrating = tr("このタブは Web 版へ移行中です。");
  const placeholder = (title, text) => () => html`<${EmptyState} title=${title} text=${text} note=${migrating} />`;
  return [
    { title: tr("基本情報設定"), panel: placeholder(tr("基本情報設定"), tr("プロジェクト名・開始日・マイルストーン・チーム・休業日をここで設定します。")) },
    { title: tr("ワークフロー設計"), panel: placeholder(tr("ワークフロー設計"), tr("ワークフローとタスクの依存関係、およびワークフロー間の依存テンプレートをここで設計します。")) },
    { title: tr("ジョブ作成"), panel: JobsTab },
    { title: tr("ガントチャート"), panel: GanttTab },
    { title: tr("プロジェクト分析"), panel: placeholder(tr("プロジェクト分析"), tr("ガントチャートタブの計算結果を、KPI・マイルストーン別サマリーとして集計表示します。")) },
  ];
}

export function Tabs() {
  const s = useStore();
  const tabs = tabDefinitions();
  const isOpen = !!(s.app && s.app.project.open);
  const Panel = tabs[s.tab].panel;
  return html`<div class="tabs" role="tablist">
      ${tabs.map((t, i) => html`<button class="tab" role="tab" key=${i} disabled=${!isOpen}
        aria-selected=${s.tab === i} onClick=${() => update({ tab: i })}>${t.title}</button>`)}
    </div>
    <div class="tab-panel" role="tabpanel">
      ${isOpen
        ? html`<${Panel} key=${s.tab} />`
        : html`<${EmptyState} title=${tr("プロジェクトスケジューラー")}
            text=${tr("プロジェクトファイルを新規作成するか、開いてください")} />`}
    </div>`;
}

export function StatusBar() {
  const s = useStore();
  const project = s.app && s.app.project;
  const text = project && project.open
    ? tr("開いているプロジェクト: {path}", { path: project.path || tr("無題（未保存）") })
    : tr("プロジェクトファイルを新規作成するか、開いてください");
  const schedule = s.app && s.app.schedule;
  return html`<div class="statusbar">
    <span class="path" title=${text}><bdi>${text}</bdi></span>
    ${schedule && schedule.state === "pending" && html`<span>${tr("計算中")}</span>`}
  </div>`;
}

// ---- ダイアログ・トースト ---------------------------------------------------------------------------

export function DialogHost() {
  const { dialog } = useStore();
  const [text, setText] = useState("");
  const inputRef = useRef(null);
  useEffect(() => {
    if (dialog && dialog.input) { setText(dialog.input.value || ""); setTimeout(() => inputRef.current && inputRef.current.focus(), 0); }
  }, [dialog]);
  useEffect(() => {
    if (!dialog) return undefined;
    const esc = (e) => {
      if (e.key !== "Escape") return;
      const cancel = (dialog.buttons || []).find((b) => b.value === false || b.value === null || b.value === "cancel");
      dialog.resolve(dialog.component ? null : (cancel ? cancel.value : undefined));
    };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [dialog]);
  if (!dialog) return null;
  const choose = (value) => dialog.resolve(value === "__input__" ? text : value);
  const Component = dialog.component;
  return html`<div class="backdrop" role="presentation">
    <div class="dialog" role="dialog" aria-modal="true" aria-label=${dialog.title}>
      <h2>${dialog.title}</h2>
      ${Component
        ? html`<${Component} options=${dialog.options} close=${dialog.resolve} />`
        : html`<div class="body">${dialog.body}
            ${dialog.input && html`<input type="text" ref=${inputRef} value=${text} placeholder=${dialog.input.placeholder}
              onInput=${(e) => setText(e.target.value)}
              onKeyDown=${(e) => { if (e.key === "Enter") choose("__input__"); }} />`}
          </div>
          <div class="buttons">
            ${dialog.buttons.map((b, i) => html`<button class=${"btn" + (b.primary ? " primary" : "")} key=${i}
              onClick=${() => choose(b.value)}>${b.label}</button>`)}
          </div>`}
    </div>
  </div>`;
}

export function ToastHost() {
  const { toasts } = useStore();
  return html`<div class="toasts" aria-live="polite">
    ${toasts.map((t) => html`<div class=${"toast " + t.kind} key=${t.id}>${t.message}</div>`)}
  </div>`;
}

// ---- オプション画面（gui/options_dialog.py と同じ項目） ----------------------------------------------

const BAR_LABEL_CHECKS = () => [
  ["gantt_bar_show_name", tr("タスク名")],
  ["gantt_bar_show_days", tr("日数")],
  ["gantt_bar_show_slack", tr("締切までの余裕")],
  ["gantt_bar_show_period", tr("開始日〜終了日")],
  ["gantt_bar_show_team", tr("チーム名")],
  ["gantt_bar_show_milestone", tr("マイルストーン名")],
];

function NumberRow({ label, name, values, set, limits, unit, special }) {
  const lim = limits[name];
  return html`<div class="row"><label for=${name}>${label}</label>
    <input id=${name} type="number" min=${lim.min} max=${lim.max} value=${values[name]}
      onInput=${(e) => set(name, e.target.value === "" ? NaN : Number(e.target.value))} />
    <span class="unit">${special && values[name] === 0 ? special : unit}</span></div>`;
}

export function OptionsForm({ options, close }) {
  const [values, setValues] = useState({ ...options.values });
  // 表示テーマは見た目の好みなので、プロジェクトや ini ではなく、この画面だけに覚えておく
  const [theme, setTheme] = useState(options.theme);
  const set = (name, value) => setValues((v) => ({ ...v, [name]: value }));
  const { limits } = options;
  const dayCount = { work: tr("営業日（休業日を除く）"), calendar: tr("暦日（休業日を含む）") };
  return html`<div class="body">
      <fieldset class="group"><legend>${tr("全般")}</legend>
        <div class="row"><label for="language">${tr("表示言語")}</label>
          <select id="language" value=${values.language} onChange=${(e) => set("language", e.target.value)}>
            ${options.languages.map((l) => html`<option value=${l.code}>${l.label}</option>`)}
          </select></div>
        <div class="hint">${tr("再起動後に反映")}</div>
        <div class="row"><label for="theme">${tr("表示テーマ")}</label>
          <select id="theme" value=${theme} onChange=${(e) => setTheme(e.target.value)}>
            <option value="auto">${tr("システムに合わせる")}</option>
            <option value="light">${tr("ライト")}</option>
            <option value="dark">${tr("ダーク")}</option>
          </select></div>
        <${NumberRow} label=${tr("Undoに使うメモリの上限")} name="undo_memory_limit_mb" unit="MB"
          values=${values} set=${set} limits=${limits} />
      </fieldset>
      <fieldset class="group"><legend>${tr("ガントチャート")}</legend>
        <div class="row"><label for="gantt_drag_modifier">${tr("バーをドラッグするときに押すキー")}</label>
          <select id="gantt_drag_modifier" value=${values.gantt_drag_modifier}
            onChange=${(e) => set("gantt_drag_modifier", e.target.value)}>
            ${limits.gantt_drag_modifier.choices.map((c) => html`<option value=${c}>${c === "shift" ? "Shift" : "Alt"}</option>`)}
          </select></div>
        <${NumberRow} label=${tr("編集で動いたバーを強調する時間")} name="moved_bar_highlight_seconds"
          unit=${tr(" 秒")} special=${tr("次の操作まで")} values=${values} set=${set} limits=${limits} />
        <div class="row"><label>${tr("バーに表示する項目")}</label></div>
        <div class="checks">
          ${BAR_LABEL_CHECKS().map(([name, label]) => html`<label key=${name}>
            <input type="checkbox" checked=${values[name]} onChange=${(e) => set(name, e.target.checked)} /> ${label}</label>`)}
        </div>
        <div class="row"><label for="gantt_bar_day_count">${tr("日数・余裕の数え方")}</label>
          <select id="gantt_bar_day_count" value=${values.gantt_bar_day_count}
            onChange=${(e) => set("gantt_bar_day_count", e.target.value)}>
            ${limits.gantt_bar_day_count.choices.map((c) => html`<option value=${c}>${dayCount[c]}</option>`)}
          </select></div>
        <div class="hint">${tr("タスク名以外の項目は、バーに余裕があるときだけ表示します。")}</div>
      </fieldset>
      <fieldset class="group"><legend>${tr("計画の確定")}</legend>
        <${NumberRow} label=${tr("全面再計画を案内する影響範囲")} name="full_replan_threshold_percent" unit="%"
          values=${values} set=${set} limits=${limits} />
        <div class="hint">${tr("変更案で動くタスクが全タスクのこの割合を超えたら、状態帯で全面再計画を案内します。")}</div>
      </fieldset>
      <div class="hint">${tr("保存先: {path}", { path: options.path })}</div>
    </div>
    <div class="buttons">
      <button class="btn left" onClick=${() => { setValues({ ...options.defaults }); setTheme("auto"); }}>${tr("既定値に戻す")}</button>
      <button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${() => close({ values, theme })}>OK</button>
    </div>`;
}

export { TAB_COUNT };
