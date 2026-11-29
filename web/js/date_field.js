// 日付の入力欄。表示はどの言語でも YYYY-MM-DD（ブラウザの <input type="date"> は OS の地域の書式
// 〈英語なら MM/DD/YYYY〉で出すため使わない）。右のボタンでブラウザのカレンダーを開ける。
// 「2026/9/1」のような書き方も受け付けて、YYYY-MM-DD に直す。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { tr } from "./i18n.js";

const DATE_RE = /^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$/;

// 日付として正しければ YYYY-MM-DD にして返す。正しくなければ null。
export function normalizeDate(text) {
  const m = DATE_RE.exec(String(text || "").trim());
  if (!m) return null;
  const y = Number(m[1]); const mo = Number(m[2]); const d = Number(m[3]);
  const dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return `${m[1]}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

// value: YYYY-MM-DD か "" / onChange(値): 値は YYYY-MM-DD か ""（消したとき）。false を返したら（保存を断られた）元の値に戻す。
// live: true なら、正しい日付を打ち終えた時点で onChange を呼ぶ（<input type="date"> の change と同じ）。
//       false なら、フォーカスが外れたとき（Enter でも）に1回だけ呼ぶ（1回の入力を1回の Undo にする）。
export function DateField({ value, onChange, live = true, min, max, disabled, title, id, onKeyDown, ...rest }) {
  const shown = value || "";
  const [text, setText] = useState(shown);
  const latest = useRef(shown);
  latest.current = shown;
  const picker = useRef(null);
  // 送って応答を待っている値（打ち終えて送った直後、応答の前に欄を出ると、同じ値をもう一度送って
  // Undo の記録を2回に分けてしまうため、待っている間は送り直さない）
  const sent = useRef(null);
  useEffect(() => { setText(shown); sent.current = null; }, [shown]);

  const send = async (v) => {
    if (v === latest.current || v === sent.current) return;
    sent.current = v;
    const ok = await onChange(v);
    if (sent.current === v) sent.current = null;
    if (ok === false) setText(latest.current);
  };
  const onInput = (e) => {
    const t = e.target.value;
    setText(t);
    const v = normalizeDate(t);
    // 打ち終えたかどうかは、桁がそろった形（YYYY-MM-DD）で判断する（途中の「2026-02-1」で送らない）
    if (live && v && t.trim() === v) send(v);
  };
  const onBlur = () => {
    const t = text.trim();
    if (t === "") { if (latest.current !== "") send(""); return; }
    const v = normalizeDate(t);
    if (v) { setText(v); send(v); } else setText(latest.current);
  };
  const openPicker = () => {
    const el = picker.current;
    if (!el || disabled) return;
    el.value = normalizeDate(text) || shown;
    try { el.showPicker(); } catch (e) { el.focus(); el.click(); }
  };
  return html`<span class=${"datefield" + (disabled ? " disabled" : "")}>
    <input type="text" id=${id} inputmode="numeric" autocomplete="off" spellcheck="false" maxlength="10"
      placeholder="YYYY-MM-DD" value=${text} disabled=${disabled} title=${title || ""} ...${rest}
      onInput=${onInput} onBlur=${onBlur}
      onKeyDown=${(e) => {
        if (onKeyDown) onKeyDown(e);
        if (e.key === "Enter") e.target.blur();
        else if (e.key === "Escape") setText(latest.current);
        else if (e.key === "ArrowDown" && e.altKey) { e.preventDefault(); openPicker(); }
      }} />
    <button type="button" class="date-pick" tabindex="-1" disabled=${disabled} title=${tr("カレンダーから選ぶ")}
      aria-label=${tr("カレンダーから選ぶ")} onClick=${openPicker}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true">
        <rect x="4" y="5" width="16" height="15" rx="2" /><path d="M4 10h16M9 3v4M15 3v4" /></svg></button>
    <input type="date" class="date-native" ref=${picker} tabindex="-1" aria-hidden="true" min=${min} max=${max}
      onChange=${(e) => { const v = e.target.value; if (v) { setText(v); send(v); } }} />
  </span>`;
}
