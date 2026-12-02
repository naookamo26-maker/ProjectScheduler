// ボタンの下に重ねて開く小さな箱（ポップオーバー）。外をクリック・Esc で閉じる。
// 開いても周りの配置は動かない（箱は重ねて描くだけ）。align: "left"（ボタンの左端にそろえる）か "right"
import { html, useLayoutEffect, useRef } from "../vendor/preact-htm.module.js";
import { state } from "./store.js";

export function Popover({ open, setOpen, button, children, align = "left", className = "", label = "" }) {
  const box = useRef(null);
  useLayoutEffect(() => {
    if (!open) return undefined;
    const away = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === "Escape" && !state.dialog) { e.stopPropagation(); setOpen(false); } };
    document.addEventListener("mousedown", away, true);
    document.addEventListener("keydown", esc, true);
    return () => { document.removeEventListener("mousedown", away, true); document.removeEventListener("keydown", esc, true); };
  }, [open]);
  return html`<div class="pop-anchor" ref=${box}>
    ${button}
    ${open && html`<div class=${`pop ${align} ${className}`} role="dialog" aria-label=${label}>${children}</div>`}
  </div>`;
}
