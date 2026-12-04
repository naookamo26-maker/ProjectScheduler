// 画面の共通部品: メニュー・タブ・計画の状態帯・ダイアログ・トースト・空の状態の案内・オプション画面。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import {
  TAB_COUNT, newProject, openProject, quit, redo, save, saveAs, setThemeMode, showAbout, showOptions, undo,
} from "./actions.js";
import { isWindow } from "./bridge.js";
import { Icon } from "./icons.js";
import { menuLabel, tr } from "./i18n.js";
import { WorkflowsTab } from "./tab_workflows.js";
import { BasicTab } from "./tab_basic.js";
import { AnalysisTab } from "./tab_analysis.js";
import { GanttTab } from "./tab_gantt.js";
import { planLabels, runPlanAction, useCanConfirmSelected } from "./plan_actions.js";
import { Popover } from "./popover.js";
import { JobsTab } from "./tab_jobs.js";
import { showRedmine, showRedmineReview } from "./redmine_dialog.js";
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

const THEME_NEXT = { auto: "light", light: "dark", dark: "auto" };

// 上部バー: ロゴ・ファイル名・メニュー・タブ・Undo/Redo・保存・表示テーマ。窓（exe）では、ファイル名と未保存の印は
// 窓のタイトルバーと下の状態帯に出るので、ロゴとファイル名を出さず、メニューを左端に置く。
export function AppBar() {
  const s = useStore();
  const project = s.app && s.app.project;
  const isOpen = !!(project && project.open);
  const themeTitle = { auto: tr("システムに合わせる"), light: tr("ライト"), dark: tr("ダーク") };
  const themeIcon = { auto: "auto", light: "sun", dark: "moon" };
  return html`<header class="appbar">
    ${!isWindow && html`<div class="brand">
      <span class="logo" aria-hidden="true"><${Icon} name="gantt" size=${16} /></span>
      <span class="doc" title=${isOpen ? (project.path || "") : ""}>
        ${isOpen ? (project.name || tr("無題（未保存）")) : "Project Scheduler"}
        ${isOpen && project.dirty && html`<span class="dirty" title=${tr("未保存の変更があります")}>●</span>`}
      </span>
    </div>`}
    <${MenuBar} />
    <${TabStrip} />
    <div class="appbar-actions">
      ${isOpen && html`<${PlanChip} />`}
      <button class="icon-btn" disabled=${!(isOpen && project.can_undo)} onClick=${undo}
        title=${isOpen && project.undo_label ? tr("元に戻す: {label}", { label: project.undo_label }) : tr("元に戻す")}
        aria-label=${tr("元に戻す")}><${Icon} name="undo" /></button>
      <button class="icon-btn" disabled=${!(isOpen && project.can_redo)} onClick=${redo}
        title=${isOpen && project.redo_label ? tr("やり直す: {label}", { label: project.redo_label }) : tr("やり直す")}
        aria-label=${tr("やり直す")}><${Icon} name="redo" /></button>
      <button class=${"btn save-btn" + (isOpen && project.dirty ? " primary" : "")} disabled=${!isOpen}
        onClick=${save} title="Ctrl+S"><${Icon} name="save" size=${14} />${tr("保存")}</button>
      <button class="icon-btn" onClick=${() => setThemeMode(THEME_NEXT[s.themeMode] || "auto")}
        title=${tr("表示テーマ") + ": " + themeTitle[s.themeMode || "auto"]} aria-label=${tr("表示テーマ")}>
        <${Icon} name=${themeIcon[s.themeMode || "auto"]} /></button>
    </div>
  </header>`;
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
    { label: menuLabel(tr("新規プロジェクト(&N)...")), shortcut: "Ctrl+N", run: newProject },
    { label: menuLabel(tr("プロジェクトを開く(&O)...")), shortcut: "Ctrl+O", run: () => openProject() },
    "-",
    { label: menuLabel(tr("保存(&S)")), shortcut: "Ctrl+S", run: save, disabled: !isOpen },
    { label: menuLabel(tr("名前を付けて保存(&A)...")), shortcut: "Ctrl+Shift+S", run: saveAs, disabled: !isOpen },
    "-",
    { label: menuLabel(tr("Redmine 接続設定(&R)...")), run: showRedmine, disabled: !isOpen },
    { label: menuLabel(tr("Redmine のチケットを確認(&K)...")), run: () => showRedmineReview("issues"), disabled: !isOpen },
    { label: menuLabel(tr("Redmine から取り込む(&I)...")), run: () => showRedmineReview("pull"), disabled: !isOpen },
    { label: menuLabel(tr("Redmine へ送信(&U)...")), run: () => showRedmineReview("send"), disabled: !isOpen },
    "-",
    { label: menuLabel(tr("終了(&X)")), run: quit },
  ];
  const edit = [
    { label: tr("元に戻す"), shortcut: "Ctrl+Z", run: undo, disabled: !(isOpen && project.can_undo) },
    { label: tr("やり直す"), shortcut: "Ctrl+Y", run: redo, disabled: !(isOpen && project.can_redo) },
    "-",
    { label: menuLabel(tr("オプション(&O)...")), run: () => showOptions(OptionsForm) },
  ];
  const help = [{ label: menuLabel(tr("バージョン情報(&A)...")), run: () => showAbout(LicensesView), disabled: !s.app }];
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

function planTitles() { return { unconfirmed: tr("未確定"), confirmed: tr("確定済み"), draft: tr("変更案") }; }

// 計画の確定の状態の札（上部バー。全タブ共通）。色で状態を示し、押すと説明と操作のメニューを開く。
// 札の幅は、どの状態の名前でも変わらないように固定する（押したり状態が変わったりしても、周りが左右に動かないように）。
// 「選択した変更を確定」はガントチャートのタブで選んだタスクが対象なので、ほかのタブでは押せない
export function PlanChip() {
  const s = useStore();
  const [open, setOpen] = useState(false);
  const band = s.app && s.app.plan_band;
  const onGantt = s.tab === 3;
  const canSelected = useCanConfirmSelected(!!band && band.status === "draft" && onGantt && band.ready);
  if (!band) return html`<span class="plan-chip-slot"></span>`;
  const labels = planLabels(band);
  const run = (a) => { setOpen(false); runPlanAction(a); };
  return html`<${Popover} open=${open} setOpen=${setOpen} align="right" className="plan-pop" label=${tr("計画の確定")}
    button=${html`<button class="plan-chip" data-status=${band.status} aria-expanded=${open} title=${band.detail}
      onClick=${() => setOpen(!open)}><span class="dot"></span><span class="name">${planTitles()[band.status]}</span>
      <span class="caret">▾</span></button>`}>
    <div class="plan-pop-head" data-status=${band.status}><b>${planTitles()[band.status]}</b>
      <span>${band.detail || (band.status === "unconfirmed" ? tr("まだ確定した日程はありません") : "")}</span></div>
    <div class="plan-pop-actions">${PLAN_BUTTONS[band.status].map((a) => html`<button key=${a}
      class=${"pop-item band-" + a} disabled=${!band.ready || (a === "confirm_selected" && !canSelected)}
      title=${a === "confirm_selected" && !onGantt ? tr("ガントチャートのタブで、確定するタスクを選んでください") : ""}
      onClick=${() => run(a)}>${labels[a]}</button>`)}</div>
  <//>`;
}

export function EmptyState({ title, text, note }) {
  return html`<div class="empty-state"><h2>${title}</h2><p>${text}</p>${note && html`<p class="note">${note}</p>`}</div>`;
}

// タブの一覧。タブごとの中身は、段階（P2〜P6）で移すときに panel を差し替える。
export function tabDefinitions() {
  return [
    { title: tr("基本情報設定"), panel: BasicTab, icon: "basic" },
    { title: tr("ワークフロー設計"), panel: WorkflowsTab, icon: "workflow" },
    { title: tr("ジョブ作成"), panel: JobsTab, icon: "jobs" },
    { title: tr("ガントチャート"), panel: GanttTab, icon: "gantt" },
    { title: tr("プロジェクト分析"), panel: AnalysisTab, icon: "analysis" },
  ];
}

// タブの切り替え（上部バーの中）。Ctrl+1〜5 でも切り替えられる（app.js）
export function TabStrip() {
  const s = useStore();
  const isOpen = !!(s.app && s.app.project.open);
  return html`<nav class="tabs" role="tablist">
    ${tabDefinitions().map((t, i) => html`<button class="tab" role="tab" key=${i} disabled=${!isOpen}
      aria-selected=${s.tab === i} title=${"Ctrl+" + (i + 1)} onClick=${() => update({ tab: i })}>
      <${Icon} name=${t.icon} /><span class="tab-label">${t.title}</span></button>`)}
  </nav>`;
}

export function TabPanel() {
  const s = useStore();
  const isOpen = !!(s.app && s.app.project.open);
  const Panel = tabDefinitions()[s.tab].panel;
  return html`<main class="tab-panel" role="tabpanel">
    ${isOpen ? html`<${Panel} key=${s.tab} />` : html`<${Welcome} />`}
  </main>`;
}

// プロジェクトを開いていないときの案内（新規作成・開くをその場で押せる）
function Welcome() {
  return html`<div class="welcome">
    <div class="welcome-card">
      <span class="logo big" aria-hidden="true"><${Icon} name="gantt" size=${28} /></span>
      <h2>${tr("プロジェクトスケジューラー")}</h2>
      <p>${tr("プロジェクトファイルを新規作成するか、開いてください")}</p>
      <div class="welcome-actions">
        <button class="btn primary" onClick=${newProject}>${menuLabel(tr("新規プロジェクト(&N)..."))}</button>
        <button class="btn" onClick=${() => openProject()}>${menuLabel(tr("プロジェクトを開く(&O)..."))}</button>
      </div>
      <p class="note">${tr(".pschedule ファイルを窓へドラッグ＆ドロップしても開けます")}</p>
    </div>
  </div>`;
}

export function StatusBar() {
  const s = useStore();
  const project = s.app && s.app.project;
  const text = project && project.open
    ? tr("開いているプロジェクト: {path}", { path: project.path || tr("無題（未保存）") })
    : tr("プロジェクトファイルを新規作成するか、開いてください");
  const schedule = s.app && s.app.schedule;
  const pending = schedule && schedule.state === "pending";
  return html`<footer class="statusbar">
    <span class="path" title=${text}><bdi>${text}</bdi></span>
    ${project && project.open && html`<span class=${"save-state" + (project.dirty ? " dirty" : "")}>
      ${project.dirty ? tr("未保存の変更があります") : tr("保存済み")}</span>`}
    ${pending && html`<span class="busy"><i class="spinner"></i>${tr("計算中")}</span>`}
    ${s.app && html`<span class="ver">v${s.app.version}</span>`}
  </footer>`;
}

// ---- ダイアログ・トースト ---------------------------------------------------------------------------

export function DialogHost() {
  const { dialog } = useStore();
  const inputRef = useRef(null);
  useEffect(() => {
    if (dialog && dialog.input) setTimeout(() => inputRef.current && inputRef.current.focus(), 0);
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
  // 入力欄は、ダイアログごとに作り直し、確定のときに欄の今の値を読む（開いた直後に入力しても、初期値で上書きされない）
  const choose = (value) => dialog.resolve(value === "__input__" ? (inputRef.current ? inputRef.current.value : "") : value);
  const Component = dialog.component;
  return html`<div class="backdrop" role="presentation">
    <div class=${"dialog" + (dialog.wide ? " wide" : "") + (dialog.full ? " full" : "")} role="dialog" aria-modal="true" aria-label=${dialog.title}>
      <h2>${dialog.title}</h2>
      ${Component
        ? html`<${Component} options=${dialog.options} close=${dialog.resolve} />`
        : html`<div class="body">${dialog.body}
            ${dialog.input && html`<input type="text" key=${dialog.id || dialog.title} ref=${inputRef} defaultValue=${dialog.input.value || ""} placeholder=${dialog.input.placeholder}
              onKeyDown=${(e) => { if (e.key === "Enter") choose("__input__"); }} />`}
          </div>
          <div class="buttons">
            ${dialog.buttons.map((b, i) => html`<button class=${"btn" + (b.primary ? " primary" : "") + (b.left ? " left" : "")} key=${i}
              onClick=${() => choose(b.value)}>${b.label}</button>`)}
          </div>`}
    </div>
  </div>`;
}

// 第三者のソフトウェアのライセンス文（バージョン情報から開く。文面は英語のまま）
function LicensesView({ options, close }) {
  return html`<div class="body licenses">
      <p class="hint">${tr("配布フォルダの THIRD_PARTY_LICENSES.txt と同じ内容です。")}</p>
      <pre class="licenses-text" tabindex="0">${options.text}</pre>
    </div>
    <div class="buttons"><button class="btn primary" onClick=${() => close(true)}>${tr("閉じる")}</button></div>`;
}

export function ToastHost() {
  const { toasts } = useStore();
  return html`<div class="toasts" aria-live="polite">
    ${toasts.map((t) => html`<div class=${"toast " + t.kind} key=${t.id}>${t.message}</div>`)}
  </div>`;
}

// ---- オプション画面（旧デスクトップ版の options_dialog.py と同じ項目） ----------------------------------------------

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
      <fieldset class="group"><legend>${tr("Redmine 連携")}</legend>
        <${NumberRow} label=${tr("Redmine に同時に送る数")} name="redmine_concurrency" unit=${tr(" 件")}
          values=${values} set=${set} limits=${limits} />
        <div class="hint">${tr("多いほど速く送れますが、Redmine の負荷が上がります。")}</div>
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
