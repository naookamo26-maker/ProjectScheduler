// 画面の操作（ファイル・保存・Undo・オプションなど）。部品（ui.js）はここを呼ぶ。
import { ApiError, call, pickOpenPath, pickSavePath, setWindowTitle } from "./bridge.js";
import { menuLabel, tr } from "./i18n.js";
import { clearGanttCache, state, update } from "./store.js";

export const TAB_COUNT = 5;

// ---- ダイアログ・トースト ----------------------------------------------------------------------

// ダイアログを出し、押されたボタンの value（または入力欄の文字）で解決する Promise を返す。
//   spec: { title, body, buttons: [{ label, value, primary }], input: { value, placeholder }, component }
export function showDialog(spec) {
  return new Promise((resolve) => {
    update({
      dialog: {
        ...spec,
        resolve: (value) => { update({ dialog: null }); resolve(value); },
      },
    });
  });
}

export function toast(message, kind = "info") {
  const id = Math.random();
  update({ toasts: [...state.toasts, { id, message, kind }] });
  setTimeout(() => update({ toasts: state.toasts.filter((t) => t.id !== id) }), kind === "error" ? 8000 : 3500);
}

export function showError(error, title) {
  return showDialog({
    title: title || tr("エラー"),
    body: error instanceof Error ? error.message : String(error),
    buttons: [{ label: "OK", value: true, primary: true }],
  });
}

export function infoDialog(title, body) {
  return showDialog({ title, body, buttons: [{ label: "OK", value: true, primary: true }] });
}

export async function confirmDialog(title, body) {
  return (await showDialog({
    title, body,
    buttons: [{ label: tr("キャンセル"), value: false }, { label: "OK", value: true, primary: true }],
  })) === true;
}

// ブラウザ版はファイルダイアログが使えないので、パスを入力してもらう。
function promptPath(title, value = "") {
  return showDialog({
    title,
    input: { value, placeholder: "C:\\...\\project.pschedule" },
    buttons: [{ label: tr("キャンセル"), value: null }, { label: "OK", value: "__input__", primary: true }],
  });
}

// ---- 状態 -------------------------------------------------------------------------------------

export function setApp(app) {
  update({ app });
  updateTitle();
}

export async function refresh() {
  setApp(await call("app_state"));
}

export function updateTitle() {
  const project = state.app && state.app.project;
  let title = tr("プロジェクトスケジューラー");
  if (project && project.open) {
    title = tr("プロジェクトスケジューラー — {mark}{path}", {
      mark: project.dirty ? "*" : "", path: project.path || tr("無題（未保存）"),
    });
  }
  setWindowTitle(title);
}

let scheduleTimer = null;
// 内容が変わったあと、少し待ってから日程の計算を頼む（続けて変わっても1回にまとめる）。
export function requestScheduleSoon() {
  clearTimeout(scheduleTimer);
  scheduleTimer = setTimeout(async () => {
    if (!(state.app && state.app.project.open)) return;
    try { await call("request_schedule"); await refresh(); } catch (e) { /* 検証エラーは帯・画面に出る */ }
  }, 150);
}

// ---- 未保存の確認 ------------------------------------------------------------------------------

async function askUnsaved() {
  return showDialog({
    title: tr("未保存の変更"),
    body: tr("現在のプロジェクトに未保存の変更があります。保存しますか？"),
    buttons: [
      { label: tr("キャンセル"), value: "cancel" },
      { label: tr("保存しない"), value: "discard" },
      { label: menuLabel(tr("保存(&S)")), value: "save", primary: true },
    ],
  });
}

// 今のプロジェクトを閉じてよいか（未保存なら、保存・破棄・キャンセルを尋ねる）。
export async function confirmDiscard() {
  if (!(state.app && state.app.project.dirty)) return true;
  const choice = await askUnsaved();
  if (choice === "save") return save();
  return choice === "discard";
}

// ---- ファイル ---------------------------------------------------------------------------------

// 別のプロジェクトを開いたとき: 画面の状態（タブ・選択・各タブの表示状態）を初期に戻し、各タブに読み直させる
// （開いたまま同じタブにいると、前のプロジェクトの内容が残るため）
function resetUiState() {
  clearGanttCache();
  update({
    tab: 0, selectedJobId: null, selectedDep: null, selectedTasks: [],
    analysis: { section: 0, breakdown: "all", team: null, workflow: null, teamRow: null, workflowRow: null, granularity: "week" },
    basic: { ms: null, team: null, hol: null }, workflows: { wf: null, view: "node", sel: [] },
    dataRevision: (state.dataRevision || 0) + 1,
  });
}

export async function newProject() {
  if (!(await confirmDiscard())) return;
  try {
    setApp(await call("new_project", [true]));
    resetUiState();
  } catch (e) { await showError(e); }
}

export async function openProject(droppedPath) {
  if (!(await confirmDiscard())) return;
  let path = droppedPath;
  if (!path) {
    path = await pickOpenPath();
    if (path === undefined) path = await promptPath(tr("プロジェクトファイルを開く"));
  }
  if (!path) return;
  try {
    setApp(await call("open_project", [path, true]));
    resetUiState();
    requestScheduleSoon();
  } catch (e) { await showError(e); }
}

export async function save() {
  try {
    const r = await call("save");
    if (r.needs_path) return saveAs();
    setApp(r.state);
    toast(tr("保存しました: {path}", { path: r.path }));
    return true;
  } catch (e) { await showError(e); return false; }
}

export async function saveAs() {
  const current = (state.app.project && state.app.project.path) || "";
  let path = await pickSavePath(current);
  if (path === undefined) path = await promptPath(tr("名前を付けて保存"), current);
  if (!path) return false;
  try {
    let r;
    try {
      r = await call("save_as", [path, false]);
    } catch (e) {
      if (!(e instanceof ApiError) || e.code !== "exists") throw e;
      if (!(await confirmDialog(tr("上書きの確認"), e.message))) return false;
      r = await call("save_as", [path, true]);
    }
    setApp(r.state);
    toast(tr("保存しました: {path}", { path: r.path }));
    return true;
  } catch (e) { await showError(e); return false; }
}

export async function quit() {
  if (!(await confirmDiscard())) return;
  try { await call("quit"); } catch (e) { /* 窓が閉じる */ }
  if (!window.pywebview) window.close(); // ブラウザでは、開いたタブを閉じるだけ
}

// ---- Undo / Redo -------------------------------------------------------------------------------

// Undo の記録に添える UI 状態。Undo/Redo で戻したときは、タブを切り替え、dataRevision を
// 進める（各タブは dataRevision が変わったら読み直す）。
export function currentUiState() {
  return {
    tab: state.tab, jobs: { selected: state.selectedJobId, dep: state.selectedDep }, gantt: { selected: state.selectedTasks },
    analysis: state.analysis, basic: state.basic, workflows: state.workflows,
  };
}

async function history(name) {
  const project = state.app && state.app.project;
  if (!project || !project.open) return;
  if (name === "undo" ? !project.can_undo : !project.can_redo) return;
  try {
    const r = await call(name);
    setApp(r.state);
    const ui = r.ui_state;
    if (ui && Number.isInteger(ui.tab) && ui.tab >= 0 && ui.tab < TAB_COUNT) update({ tab: ui.tab });
    if (ui && ui.jobs) update({ selectedJobId: ui.jobs.selected, selectedDep: ui.jobs.dep });
    if (ui && ui.gantt) update({ selectedTasks: ui.gantt.selected || [] });
    if (ui && ui.workflows) update({ workflows: { ...state.workflows, ...ui.workflows } });
    if (ui && ui.basic) update({ basic: { ...state.basic, ...ui.basic } });
    if (ui && ui.analysis) update({ analysis: { ...state.analysis, ...ui.analysis } });
    update({ dataRevision: (state.dataRevision || 0) + 1 });
    requestScheduleSoon();
  } catch (e) { await showError(e); }
}
export const undo = () => history("undo");
export const redo = () => history("redo");

// ---- オプション・バージョン情報 ------------------------------------------------------------------

export async function showOptions(OptionsComponent) {
  let options;
  try { options = await call("get_options"); } catch (e) { await showError(e); return; }
  const result = await showDialog({
    title: tr("オプション"), component: OptionsComponent, options: { ...options, theme: state.themeMode },
  });
  if (!result) return; // キャンセル
  try {
    await call("set_options", [result.values]);
    setThemeMode(result.theme); // 保存できたときだけ反映する
  } catch (e) { await showError(e); }
}

// バージョン情報。「サードパーティのライセンス」で、同梱している第三者のソフトウェアのライセンス文を出す
// （webapp/licenses.py。LicensesView は ui.js の画面の部品）
export async function showAbout(LicensesView) {
  const choice = await showDialog({
    title: tr("バージョン情報"),
    body: tr("プロジェクトスケジューラー") + "\n" + tr("バージョン {version}", { version: state.app.version }),
    buttons: [{ label: tr("サードパーティのライセンス"), value: "licenses", left: true }, { label: "OK", value: true, primary: true }],
  });
  if (choice !== "licenses" || !LicensesView) return;
  try {
    const result = await call("third_party_licenses");
    await showDialog({ title: tr("サードパーティのライセンス"), component: LicensesView, options: { text: result.text }, wide: true });
  } catch (e) {
    await showError(e);
  }
}

// ---- テーマ（見た目の好み。このブラウザ／窓だけに覚えておく） -----------------------------------------

const THEME_KEY = "ps-theme";

export function initTheme() {
  let mode = "auto";
  try { mode = localStorage.getItem(THEME_KEY) || "auto"; } catch (e) { /* 使えなくてもよい */ }
  setThemeMode(mode, false);
}

export function setThemeMode(mode, remember = true) {
  if (!["auto", "light", "dark"].includes(mode)) mode = "auto";
  if (mode === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = mode;
  update({ themeMode: mode });
  if (remember) { try { localStorage.setItem(THEME_KEY, mode); } catch (e) { /* 同上 */ } }
}
