// 画面の入口: 辞書の読み込み・起動・ショートカット・ドラッグ＆ドロップ・Python からの知らせ。
import { html, render } from "../vendor/preact-htm.module.js";
import { call, onEvent, setUiStateProvider, startEvents } from "./bridge.js";
import {
  confirmDiscard, currentUiState, initTheme, newProject, openProject, quit, redo, refresh,
  requestScheduleSoon, save, saveAs, undo,
} from "./actions.js";
import { setCatalog, tr } from "./i18n.js";
import { state, update } from "./store.js";
import { AppBar, DialogHost, PlanBand, StatusBar, TabPanel, ToastHost } from "./ui.js";

function App() {
  return html`<div class="app">
    <${AppBar} /><${PlanBand} /><${TabPanel} /><${StatusBar} /><${DialogHost} /><${ToastHost} />
  </div>`;
}

function isTextField(el) {
  return el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.isContentEditable);
}

function installShortcuts() {
  document.addEventListener("keydown", (e) => {
    if (!(e.ctrlKey || e.metaKey) || state.dialog) return;
    const key = e.key.toLowerCase();
    const project = state.app && state.app.project;
    if (key === "s" && project && project.open) { e.preventDefault(); (e.shiftKey ? saveAs : save)(); return; }
    // Ctrl+N: 新規プロジェクト / Ctrl+O: プロジェクトを開く（入力欄で打っている途中なら、先に確定させる）
    if ((key === "n" || key === "o") && !e.shiftKey && !e.altKey) {
      e.preventDefault();
      if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
      if (key === "n") newProject(); else openProject();
      return;
    }
    // Ctrl+1〜5: タブの切り替え
    if (/^[1-5]$/.test(e.key) && !e.shiftKey && !e.altKey && project && project.open) {
      // 入力欄で打っている途中なら、先にフォーカスを外して確定させる（外さずにタブを消すと、打った値が失われる）
      e.preventDefault();
      if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
      update({ tab: Number(e.key) - 1 }); return;
    }
    // 入力欄の中では、文字入力そのものの元に戻す・やり直しを妨げない
    if (isTextField(e.target)) return;
    if (key === "z" && !e.shiftKey) { e.preventDefault(); undo(); }
    else if (key === "y" || (key === "z" && e.shiftKey)) { e.preventDefault(); redo(); }
  });
}

// ファイルを窓へドロップして開く。ファイルの場所は画面側では取れないので、Python 側（webapp/main.py の
// run_window）が受け取り、file_dropped の知らせで渡す。ここではブラウザがファイルを開いて画面を
// 置き換えないよう、既定の動作だけを止める。
function installDrop() {
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());
}

function installEvents() {
  let refreshTimer = null;
  onEvent((event) => {
    if (event.type === "schedule_updated" || event.type === "settings_changed") {
      refresh().catch(() => {});
    } else if (event.type === "db_changed") {
      clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => { refresh().catch(() => {}); }, 50);
      requestScheduleSoon();
    } else if (event.type === "close_requested") {
      quit();
    } else if (event.type === "file_dropped" && event.payload && event.payload.path) {
      if (!state.dialog) openProject(event.payload.path);
    }
  });
  startEvents();
}

async function start() {
  initTheme();
  const t = await call("translations");
  setCatalog(t.language, t.catalog);
  setUiStateProvider(currentUiState);
  installShortcuts();
  installDrop();
  render(html`<${App} />`, document.getElementById("app"));
  await refresh();
  installEvents();
  update({ ready: true });
}

start().catch((e) => {
  document.getElementById("app").textContent = String(e && e.message ? e.message : e);
});

// 自動テスト・デバッグ用に、操作を窓へ出しておく
window.__ps = { state, newProject, openProject, confirmDiscard, tr };
