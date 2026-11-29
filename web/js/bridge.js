// Python（webapp/api.py）との通信。画面からは call(名前, 引数) だけを使う。
// 窓（pywebview）でもブラウザ（--browser）でも同じ呼び方で、違いはここに閉じ込める。

export class ApiError extends Error {
  constructor(message, code, data) {
    super(message);
    this.code = code || null;
    this.data = data === undefined ? null : data; // 続きの操作に使う付属の情報
  }
}

const tokenMeta = document.querySelector('meta[name="api-token"]');
const token = tokenMeta ? tokenMeta.content : "";
// 窓のときは HTML をファイルとして読むので、合言葉の置き換え前の文字のまま残る。
export const isWindow = token === "__API_TOKEN__" || token === "";

let uiStateProvider = () => null;
// Undo の記録に添える「今の UI 状態」（アクティブなタブ・選択など）を返す関数を登録する。
export function setUiStateProvider(fn) { uiStateProvider = fn; }

function pywebviewReady() {
  return new Promise((resolve) => {
    if (window.pywebview && window.pywebview.api) resolve();
    else window.addEventListener("pywebviewready", () => resolve(), { once: true });
  });
}

export async function call(name, args = []) {
  const ui_state = uiStateProvider();
  let res;
  if (isWindow) {
    await pywebviewReady();
    res = await window.pywebview.api.call(name, args, ui_state);
  } else {
    const r = await fetch("/api/call", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Api-Token": token },
      body: JSON.stringify({ name, args, ui_state }),
    });
    res = await r.json();
  }
  if (res.error !== undefined) throw new ApiError(res.error, res.code, res.data);
  return res.result;
}

// ---- Python からの知らせ（schedule_updated など） --------------------------------------

const listeners = new Set();
export function onEvent(fn) { listeners.add(fn); return () => listeners.delete(fn); }
function dispatch(event) { listeners.forEach((fn) => { try { fn(event); } catch (e) { console.error(e); } }); }

export function startEvents() {
  if (isWindow) {
    window.__onApiEvent = dispatch; // 窓: Python が evaluate_js で呼ぶ
    return;
  }
  let after = 0;
  (async function poll() { // ブラウザ: 長めに待つ問い合わせ
    for (;;) {
      try {
        const r = await fetch(`/api/events?after=${after}&timeout=25`, { headers: { "X-Api-Token": token } });
        const data = await r.json();
        for (const ev of data.events) { after = Math.max(after, ev.seq); dispatch(ev); }
      } catch (e) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    }
  })();
}

// ---- ファイルを選ぶ（窓だけ。ブラウザは画面がパスを尋ねる） ---------------------------------

export async function pickOpenPath() {
  if (!isWindow) return undefined;
  await pywebviewReady();
  return window.pywebview.api.pick_open_path();
}

export async function pickSavePath(suggested) {
  if (!isWindow) return undefined;
  await pywebviewReady();
  return window.pywebview.api.pick_save_path(suggested || "");
}

export async function setWindowTitle(title) {
  document.title = title;
  if (isWindow && window.pywebview && window.pywebview.api) window.pywebview.api.set_title(title);
}
