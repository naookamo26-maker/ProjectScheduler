// 画面全体の状態（小さな購読式のストア）。画面の部品は useStore() で読む。
import { useEffect, useState } from "../vendor/preact-htm.module.js";

export const state = {
  app: null,          // app_state の結果（project / schedule / plan_band / version / language）
  tab: 0,             // アクティブなタブ
  selectedJobId: null, // ジョブ作成タブで選んでいるジョブ（Undo で戻す UI 状態）
  selectedTasks: [],   // ガントチャートタブで選んでいるタスク [[ジョブのキー, タスクのキー], …]（Undo で戻す UI 状態）
  analysis: { section: 0, breakdown: "all", team: null, workflow: null, teamRow: null, workflowRow: null, granularity: "week" }, // 分析タブの表示状態（Undo で戻す UI 状態）
  basic: { ms: null, team: null, hol: null }, // 基本情報タブで選んでいる行（Undo で戻す UI 状態）
  workflows: { wf: null, view: "node", sel: [] }, // ワークフロー設計タブで選んでいるもの（Undo で戻す UI 状態）
  selectedDep: null,   // 同・依存先ジョブの欄で選んでいる行 {kind: "link"|"pair", id}
  dataRevision: 0,    // Undo などでプロジェクトの内容が変わるたびに進む（各タブが読み直す合図）
  dialog: null,       // 表示中のダイアログ（ui.js の DialogHost）
  toasts: [],
  themeMode: "auto",  // auto / light / dark
  ready: false,
};

const listeners = new Set();

// ガントチャートで受け取った最新の結果（web/js/tab_gantt.js）。タブを離れても残し、戻ったときや再計算の間に
// 前のチャート・警告文・件数の文を見せ続けるために使う。別のプロジェクトを開いたら空にする（actions.js の resetUiState）
export const ganttCache = { revision: null, payload: null, errors: "", summary: "" };

export function clearGanttCache() {
  Object.assign(ganttCache, { revision: null, payload: null, errors: "", summary: "" });
}

export function update(patch) {
  Object.assign(state, patch);
  listeners.forEach((fn) => fn());
}

export function useStore() {
  const [, force] = useState(0);
  useEffect(() => {
    const fn = () => force((n) => n + 1);
    listeners.add(fn);
    return () => listeners.delete(fn);
  }, []);
  return state;
}
