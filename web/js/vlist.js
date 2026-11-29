// 縦に長い一覧の仮想スクロール。行の高さは固定で、見えている行（と上下の余裕）だけを描く。
// 1900ジョブ規模でも、DOM に載るのは数十行で済む。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";

const MARGIN_ROWS = 8;

// rows: 行の配列 / rowKey: 行→安定したキー / renderRow: 行→中身 / scrollToKey: 見える位置へ
// 動かす行のキー（追加・複製した行を見せるため。変わったときだけ動かす）
export function VirtualList({ rows, rowHeight = 36, rowKey, renderRow, rowClass, scrollToKey, empty }) {
  const box = useRef(null);
  const [top, setTop] = useState(0);
  const [height, setHeight] = useState(400);

  useEffect(() => {
    const el = box.current;
    setHeight(el.clientHeight);
    const observer = new ResizeObserver(() => setHeight(el.clientHeight));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (scrollToKey == null) return;
    const index = rows.findIndex((r) => rowKey(r) === scrollToKey);
    const el = box.current;
    if (index < 0 || !el) return;
    const y = index * rowHeight;
    if (y < el.scrollTop) el.scrollTop = y;
    else if (y + rowHeight > el.scrollTop + el.clientHeight) el.scrollTop = y + rowHeight - el.clientHeight;
  }, [scrollToKey]);

  const first = Math.max(0, Math.floor(top / rowHeight) - MARGIN_ROWS);
  const last = Math.min(rows.length, Math.ceil((top + height) / rowHeight) + MARGIN_ROWS);
  return html`<div class="vlist" ref=${box} onScroll=${(e) => setTop(e.currentTarget.scrollTop)}>
    ${rows.length === 0 && empty ? html`<div class="vlist-empty">${empty}</div>` : null}
    <div style=${{ height: `${rows.length * rowHeight}px`, position: "relative" }}>
      ${rows.slice(first, last).map((row, i) => html`<div class=${"vrow " + (rowClass ? rowClass(row) : "")}
        key=${rowKey(row)} style=${{ position: "absolute", top: `${(first + i) * rowHeight}px`, height: `${rowHeight}px` }}>
        ${renderRow(row)}</div>`)}
    </div>
  </div>`;
}
