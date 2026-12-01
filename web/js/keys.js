// キーボードのショートカット（ガントチャート・ノード図の A / F など）の判定の共通部品。

// 文字を打つ欄か。ここにフォーカスがあるときは、1文字のショートカットを横取りしない。
// チェックボックス・スライダー・プルダウン・ボタンは文字を打たないので、ショートカットを効かせる
const NON_TEXT_INPUTS = new Set(["checkbox", "radio", "range", "button", "submit", "reset", "color", "file", "image"]);
export function isTextEntry(el) {
  if (!el || !el.tagName) return false;
  if (el.isContentEditable || el.tagName === "TEXTAREA") return true;
  return el.tagName === "INPUT" && !NON_TEXT_INPUTS.has((el.type || "text").toLowerCase());
}

// 押された文字（小文字）。日本語入力（IME）がオンのときは key が "Process" になることがあるので、
// 物理的なキーの位置（code）からも読む。修飾キー（Ctrl・⌘・Alt）付きのときは null
export function letterKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing) return null;
  if (e.key && e.key.length === 1) return e.key.toLowerCase();
  if (e.key === "Process" && /^Key[A-Z]$/.test(e.code || "")) return e.code.slice(3).toLowerCase();
  return null;
}
