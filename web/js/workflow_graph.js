// ワークフローのノード図（SVG）。旧デスクトップ版の node_canvas.py の置き換えの、描画と操作の部分。
// 座標（自動整列）は Python 側（webapp/workflows.py）が決めて渡す。ここでドラッグして動かした位置は、
// 内容が変わる（読み直す）までの一時的なもの（旧デスクトップ版と同じ。座標は DB に保存しない）。
// 操作: クリックで選択（Ctrl/Shift で追加）・背景のドラッグで移動・ホイールで拡大縮小・A キーで全体・F キーで選択だけを表示・
//       ノードの右の丸から別のノードへドラッグして依存を作る・線を掴んで何もない所へドラッグして離すと依存を解除・
//       線を掴んで別のノードの入力の丸へ移すと付け替え（解除と接続を一度に）・ダブルクリックで編集・右クリックでメニュー・Delete で削除。
//       接続・付け替えのドラッグ中は、つなげる先の入力の丸を強調し、カーソルの下のものを光らせる（循環になる先は警告の色）。
import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { tr } from "./i18n.js";
import { Icon, ICON_PATHS } from "./icons.js";
import { letterKey } from "./keys.js";

export const NODE_W = 170;
export const NODE_H = 64;
const HEADER_H = 20;
const ANCHOR_R = 8;
const SNAP_PX = 26;   // 入力の丸に吸い付く距離（画面の px。倍率によらず一定）

// pred → succ の依存を足すと循環になるか（succ から辿って pred に着くか）
function makesCycle(edges, pred, succ) {
  const next = new Map();
  for (const e of edges) { if (!next.has(e.pred)) next.set(e.pred, []); next.get(e.pred).push(e.succ); }
  const seen = new Set(); const stack = [succ];
  while (stack.length) {
    const n = stack.pop(); if (n === pred) return true;
    if (seen.has(n)) continue; seen.add(n);
    for (const m of next.get(n) || []) stack.push(m);
  }
  return false;
}

export const keyOf = (kind, id) => `${kind}:${id}`;

function Fit(boxes, w, h, pad = 40) {
  if (!boxes.length || w <= 0 || h <= 0) return { tx: pad, ty: pad, k: 1 };
  const x0 = Math.min(...boxes.map((b) => b.x)); const y0 = Math.min(...boxes.map((b) => b.y));
  const x1 = Math.max(...boxes.map((b) => b.x + b.w)); const y1 = Math.max(...boxes.map((b) => b.y + b.h));
  const k = Math.max(0.2, Math.min(1.5, (w - 2 * pad) / (x1 - x0), (h - 2 * pad) / (y1 - y0)));
  return { k, tx: (w - (x1 - x0) * k) / 2 - x0 * k, ty: (h - (y1 - y0) * k) / 2 - y0 * k };
}

// 文字の幅（ラベルの丸の幅を決めるため。画面と同じ書体で測る）
let measureCtx = null;
function textWidth(text, font) {
  if (!measureCtx) measureCtx = document.createElement("canvas").getContext("2d");
  measureCtx.font = font;
  return measureCtx.measureText(text).width;
}

// 最短日数の目盛り（画面の座標）。両端の区切り＋淡い線＋中央に時計のアイコン付きの丸いラベル
function Marker({ x0, x1, y, text }) {
  const family = getComputedStyle(document.body).fontFamily;
  const w = Math.ceil(textWidth(text, `700 12px ${family}`)) + 12 + 5 + 22;
  const cx = (x0 + x1) / 2; const h = 24;
  const left = cx - w / 2; const right = cx + w / 2;
  return html`<g class="wmarker" pointer-events="none">
    ${left - 6 > x0 && html`<line x1=${x0} x2=${left - 6} y1=${y} y2=${y} class="wmarker-line" />`}
    ${right + 6 < x1 && html`<line x1=${right + 6} x2=${x1} y1=${y} y2=${y} class="wmarker-line" />`}
    <line x1=${x0} x2=${x0} y1=${y - 7} y2=${y + 7} class="wmarker-tick" /><line x1=${x1} x2=${x1} y1=${y - 7} y2=${y + 7} class="wmarker-tick" />
    <rect x=${left} y=${y - h / 2} width=${w} height=${h} rx=${h / 2} class="wmarker-bg" />
    <path d=${ICON_PATHS.clock} transform=${`translate(${left + 11},${y - 6}) scale(0.5)`} class="wmarker-icon" />
    <text x=${left + 11 + 12 + 5} y=${y + 4.2} class="wmarker-text">${text}</text></g>`;
}

export function NodeView({ g, sel, onSelect, onConnect, onDisconnect, onReconnect, onOpen, onMenu, onDelete, onFitKey, keepLayout }) {
  const box = useRef(null);
  const svgRef = useRef(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [view, setView] = useState({ tx: 40, ty: 40, k: 1 });
  const [moved, setMoved] = useState({});           // ドラッグで動かした一時的な位置 {key: {x, y}}
  const [drag, setDrag] = useState(null);           // 進行中の操作
  const selSet = new Set(sel);

  // 大きさを測る・全体表示に合わせるのは、画面に描く前（useLayoutEffect）に行う。描いた後だと、最初の倍率（1倍）や
  // 前のワークフローの倍率のまま一瞬映ってしまう（重いファイルで目立つ）
  useLayoutEffect(() => {
    const el = box.current; if (!el) return undefined;
    const measure = () => setSize({ w: el.clientWidth, h: el.clientHeight });
    measure(); const ro = new ResizeObserver(measure); ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // 内容が変わったら、一時的な位置は捨てる。ワークフローを開いた直後は全体表示にする
  // ただし、接続の解除・削除（keepLayout が立っている）のときは、残る項目の位置をそのまま保つ（並べ直さない）
  const lastPos = useRef({});                       // 直前の描画での全項目の位置 {key: {x, y}}
  useLayoutEffect(() => {
    if (keepLayout && keepLayout.current) {
      keepLayout.current = false;
      const alive = new Set([...g.nodes.map((n) => keyOf("t", n.id)), ...g.templates.map((n) => keyOf("p", n.id))]);
      setMoved(Object.fromEntries(Object.entries(lastPos.current).filter(([k]) => alive.has(k))));
    } else setMoved({});
  }, [g]);
  const place = (kind, item) => moved[keyOf(kind, item.id)] || { x: item.x, y: item.y };
  useLayoutEffect(() => {  // 次に内容が変わったときのために、今の位置を覚える（上の g の効果より後に走る）
    lastPos.current = Object.fromEntries([
      ...g.nodes.map((n) => [keyOf("t", n.id), place("t", n)]), ...g.templates.map((n) => [keyOf("p", n.id), place("p", n)])]);
  });
  const boxes = (only) => [
    ...g.nodes.filter((n) => !only || only.has(keyOf("t", n.id))).map((n) => ({ ...place("t", n), w: NODE_W, h: NODE_H })),
    ...g.templates.filter((n) => !only || only.has(keyOf("p", n.id))).map((n) => ({ ...place("p", n), w: NODE_W, h: NODE_H })),
  ];
  const fit = (only) => { const b = boxes(only && only.size ? only : null); setView(Fit(b, size.w, size.h)); };
  // ワークフローを開いたとき、またはタスク・疑似ノードの数が変わったとき（新しいものが画面の外に出ないように）全体を表示する。
  // 全体表示が済むまでは図を見せない（fitKey が合うまで visibility: hidden）
  // 減ったとき（削除）は、見ている範囲を動かさない
  const count = g.nodes.length + g.templates.length;
  const fitKey = `${g.id}:${g.nodes.length}:${g.templates.length}`;
  const fitState = useRef({ id: null, count: 0 });
  useLayoutEffect(() => {
    const st = fitState.current;
    if (size.w > 0 && (st.id !== g.id || count > st.count)) { fit(null); }
    if (size.w > 0) fitState.current = { id: g.id, count };
  }, [fitKey, size.w, size.h]);
  const ready = size.w > 0 && fitState.current.id === g.id;

  const nodeBy = new Map(g.nodes.map((n) => [n.id, n]));
  const toWorld = (e) => {
    const r = svgRef.current.getBoundingClientRect();
    return { x: (e.clientX - r.left - view.tx) / view.k, y: (e.clientY - r.top - view.ty) / view.k };
  };
  const hitNode = (p) => g.nodes.find((n) => { const q = place("t", n); return p.x >= q.x && p.x <= q.x + NODE_W && p.y >= q.y && p.y <= q.y + NODE_H; });
  const hitTemplate = (p) => g.templates.find((n) => { const q = place("p", n); return p.x >= q.x && p.x <= q.x + NODE_W && p.y >= q.y && p.y <= q.y + NODE_H; });
  const edgeBy = new Map(g.edges.map((e) => [e.id, e]));
  // 接続・付け替えのドラッグで、今離したらどこへつながるか。pred: 線の元のタスク、moving: 付け替え中の依存（無ければ新規）
  // 返り値: null（つなげる先なし）か {id, same（元の先と同じ＝変わらない）, cycle（循環になる）}
  // 入力の丸の近く（SNAP_PX 以内）か、ノードの上ならそのノード
  const dropTarget = (p, pred, moving) => {
    let node = null; let best = SNAP_PX / view.k;
    for (const n of g.nodes) {
      const a = anchorIn(n); const d = Math.hypot(p.x - a.x, p.y - a.y);
      if (d <= best) { best = d; node = n; }
    }
    if (!node) node = hitNode(p);
    if (!node || node.id === pred) return null;
    if (moving && node.id === moving.succ) return { id: node.id, same: true, cycle: false };
    const others = moving ? g.edges.filter((e) => e.id !== moving.id) : g.edges;
    if (others.some((e) => e.pred === pred && e.succ === node.id)) return null;  // 既にある依存
    return { id: node.id, same: false, cycle: makesCycle(others, pred, node.id) };
  };
  // ドラッグ中の線の、元のタスクと付け替え中の依存
  const dragSource = () => {
    if (!drag) return null;
    if (drag.type === "connect") return { pred: drag.from, moving: null };
    if (drag.type === "edge" && drag.moved) { const e = edgeBy.get(drag.id); return e ? { pred: e.pred, moving: e } : null; }
    return null;
  };

  // ---- 操作 ----
  const onPointerDown = (e) => {
    if (e.button !== 0) return;
    const target = e.target.closest("[data-k]");
    const kind = target && target.dataset.k;
    const additive = e.ctrlKey || e.metaKey || e.shiftKey;
    svgRef.current.focus();
    if (kind === "anchor") { // 出力の丸から依存を作る
      const id = Number(target.dataset.id); const n = nodeBy.get(id); const q = place("t", n);
      setDrag({ type: "connect", from: id, x0: q.x + NODE_W, y0: q.y + NODE_H / 2, at: toWorld(e), target: null });
      svgRef.current.setPointerCapture(e.pointerId); e.preventDefault(); return;
    }
    if (kind === "e") { // 線を掴む。そのまま動かして何もない所で離すと、依存を解除する
      const id = Number(target.dataset.id);
      onSelect(additive ? (selSet.has(keyOf("e", id)) ? sel.filter((k) => k !== keyOf("e", id)) : [...sel, keyOf("e", id)]) : [keyOf("e", id)]);
      // 動かすまではポインターを捕まえない（捕まえると、ダブルクリックの対象が線でなくなり編集できない）
      setDrag({ type: "edge", id, x0: e.clientX, y0: e.clientY, at: toWorld(e), moved: false });
      e.preventDefault(); return;
    }
    if (kind === "t" || kind === "p") {
      const key = keyOf(kind, target.dataset.id);
      let next = sel;
      if (additive) next = selSet.has(key) ? sel.filter((k) => k !== key) : [...sel, key];
      else if (!selSet.has(key)) next = [key];
      onSelect(next);
      const starts = {};
      for (const k of next) {
        const [kk, id] = k.split(":"); if (kk === "e") continue;
        const item = (kk === "t" ? g.nodes : g.templates).find((n) => String(n.id) === id); if (item) starts[k] = place(kk, item);
      }
      setDrag({ type: "nodes", x0: e.clientX, y0: e.clientY, starts, moved: false });
      svgRef.current.setPointerCapture(e.pointerId);
      e.preventDefault(); return;
    }
    // 背景: ドラッグで移動。動かさずに離したら選択を解除
    setDrag({ type: "pan", x0: e.clientX, y0: e.clientY, tx: view.tx, ty: view.ty, moved: false, additive });
    svgRef.current.setPointerCapture(e.pointerId); e.preventDefault();
  };
  const onPointerMove = (e) => {
    if (!drag) return;
    if (drag.type === "pan") {
      const dx = e.clientX - drag.x0; const dy = e.clientY - drag.y0;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 4) return;
      setDrag({ ...drag, moved: true }); setView({ ...view, tx: drag.tx + dx, ty: drag.ty + dy });
    } else if (drag.type === "nodes") {
      const dx = (e.clientX - drag.x0) / view.k; const dy = (e.clientY - drag.y0) / view.k;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) < 3) return;
      if (!drag.moved) setDrag({ ...drag, moved: true });
      setMoved((cur) => ({ ...cur, ...Object.fromEntries(Object.entries(drag.starts).map(([k, p]) => [k, { x: p.x + dx, y: p.y + dy }])) }));
    } else if (drag.type === "connect") { const at = toWorld(e); setDrag({ ...drag, at, target: dropTarget(at, drag.from, null) }); }
    else if (drag.type === "edge") {
      const moved = drag.moved || Math.abs(e.clientX - drag.x0) + Math.abs(e.clientY - drag.y0) >= 6;
      if (moved && !drag.moved) svgRef.current.setPointerCapture(e.pointerId);
      const at = toWorld(e); const edge = edgeBy.get(drag.id);
      setDrag({ ...drag, moved, at, target: moved && edge ? dropTarget(at, edge.pred, edge) : null });
    }
  };
  const onPointerUp = (e) => {
    if (!drag) return;
    if (drag.type === "connect") {
      const t = dropTarget(toWorld(e), drag.from, null);
      if (t) onConnect(drag.from, t.id);  // 循環になる先でも送る（理由をダイアログで知らせる）
    } else if (drag.type === "edge" && drag.moved) {
      const p = toWorld(e); const edge = edgeBy.get(drag.id);
      const t = edge ? dropTarget(p, edge.pred, edge) : null;
      if (t) { if (!t.same && onReconnect) onReconnect(drag.id, t.id); }  // 別のノードの入力へ: 付け替え（元のノードなら何もしない）
      else if (!hitNode(p) && !hitTemplate(p) && onDisconnect) onDisconnect(drag.id);  // 何もない所: 解除
      // つなげられないノード（元のタスク自身・既にある依存）の上で離したときは、何もしない（取り消し）
    } else if (drag.type === "pan" && !drag.moved && !drag.additive) onSelect([]);
    setDrag(null);
  };
  const onWheel = (e) => {
    e.preventDefault();
    const r = svgRef.current.getBoundingClientRect(); const px = e.clientX - r.left; const py = e.clientY - r.top;
    const k = Math.max(0.2, Math.min(3, view.k * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
    setView({ k, tx: px - (px - view.tx) * (k / view.k), ty: py - (py - view.ty) * (k / view.k) });
  };
  useEffect(() => {
    const el = svgRef.current; if (!el) return undefined;
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  });
  const onKeyDown = (e) => {
    if (e.key === "Delete" || e.key === "Backspace") { if (sel.length) { e.preventDefault(); onDelete(); } }
    else if (letterKey(e) === "a") { e.preventDefault(); fit(null); }
    else if (letterKey(e) === "f") { e.preventDefault(); fit(new Set(sel)); }
  };
  // ポインターを捕まえている間は、イベントの対象が svg 自身になる。そのため、座標からも探す
  const targetOf = (e) => {
    const t = e.target.closest && e.target.closest("[data-k]");
    if (t) return t.dataset.k !== "anchor" ? { kind: t.dataset.k, id: Number(t.dataset.id) } : null;
    const p = toWorld(e);
    const n = hitNode(p); if (n) return { kind: "t", id: n.id };
    const tpl = hitTemplate(p);
    return tpl ? { kind: "p", id: tpl.id } : null;
  };
  const onDouble = (e) => { const t = targetOf(e); if (t) onOpen(t.kind, t.id); };
  const onContext = (e) => {
    e.preventDefault();
    const t = targetOf(e); const key = t && keyOf(t.kind, t.id);
    if (t && !selSet.has(key)) onSelect([key]);
    onMenu({ x: e.clientX, y: e.clientY }, t);
  };
  useEffect(() => { if (onFitKey) onFitKey.current = fit; });

  // ---- 描画 ----
  const anchorOut = (kind, item) => { const q = place(kind, item); return { x: q.x + NODE_W, y: q.y + (kind === "p" ? HEADER_H + (NODE_H - HEADER_H) / 2 : NODE_H / 2) }; };
  const anchorIn = (item) => { const q = place("t", item); return { x: q.x, y: q.y + NODE_H / 2 }; };
  // 線と▶の先は、入力の丸の縁で止める（丸の中心までだと、丸に隠れて▶が見えない）
  const tip = (b) => ({ x: b.x - ANCHOR_R, y: b.y });
  // 逆向き（先が元より左）の線は、ノードを横切らないように下へ回り込ませる（ドラッグ中・手で動かした後に起きる）
  const curve = (a, b) => {
    if (b.x < a.x - 10) {
      const dx = 80; const dy = Math.abs(b.y - a.y) < NODE_H ? NODE_H : 0;
      return `M${a.x},${a.y} C${a.x + dx},${a.y + dy} ${b.x - dx},${b.y + dy} ${b.x},${b.y}`;
    }
    const dx = Math.max(30, Math.abs(b.x - a.x) / 2); return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`;
  };
  // 線は矢印の付け根（先から9px手前）で終え、矢印は付け根から先へ水平に描く（線の延長上に乗る）
  const base = (b) => ({ x: b.x - 9, y: b.y });
  const arrow = (b) => `${b.x},${b.y} ${b.x - 9},${b.y - 4.5} ${b.x - 9},${b.y + 4.5}`;
  // 接続・付け替えのドラッグ中: つなげる先の候補と、今の吸い付き先。
  // 掴んでいる線（付け替え中）は、ノードに隠れないように線の並びからは外し、ノードより手前に重ねて描く
  const source = dragSource();
  const target = drag && source ? drag.target : null;
  const dragEnd = target ? tip(anchorIn(nodeBy.get(target.id))) : drag && drag.at;
  const taskBoxes = g.nodes.map((n) => place("t", n));
  const allBoxes = [...taskBoxes, ...g.templates.map((n) => place("p", n))];
  // 最短日数の目盛り: 拡大縮小の外（画面の座標）に描き、文字の大きさを倍率によらず一定にする。位置と長さだけ図に合わせる
  const topY = allBoxes.length ? Math.min(...allBoxes.map((b) => b.y)) : 0;
  const mx0 = taskBoxes.length ? Math.min(...taskBoxes.map((b) => b.x)) : 0;
  const mx1 = taskBoxes.length ? Math.max(...taskBoxes.map((b) => b.x + NODE_W)) : 0;
  // 枠の幅に収まるように切る（全角は半角のおよそ2倍の幅として見積もる。文字数で切ると全角の名前がはみ出す）
  const clip = (s, maxPx, fontPx) => {
    const w = (ch) => (/[\u0000-\u00ff\uff61-\uff9f]/.test(ch) ? 0.58 : 1) * fontPx;
    let total = 0;
    const chars = [...(s || "")];
    for (let i = 0; i < chars.length; i += 1) {
      total += w(chars[i]);
      if (total > maxPx) {
        let out = chars.slice(0, i); let width = total - w(chars[i]);
        while (out.length && width + fontPx > maxPx) { width -= w(out[out.length - 1]); out = out.slice(0, -1); }
        return out.join("") + "…";
      }
    }
    return s || "";
  };

  return html`<div class="wgraph" ref=${box}>
    <svg ref=${svgRef} tabindex="0" class=${"wsvg" + (drag && drag.type === "pan" && drag.moved ? " panning" : "") + (source ? " linking" : "") + (drag && drag.type === "edge" && drag.moved ? " grabbing" : "")}
      style=${{ visibility: ready ? "visible" : "hidden" }}
      onPointerDown=${onPointerDown} onPointerMove=${onPointerMove} onPointerUp=${onPointerUp}
      onDblClick=${onDouble} onContextMenu=${onContext} onKeyDown=${onKeyDown}>
      <defs><marker id="warrow" markerWidth="1" markerHeight="1"></marker>
        <clipPath id="wnode-clip"><rect width=${NODE_W} height=${NODE_H} rx="10" /></clipPath></defs>
      ${g.nodes.length > 0 && html`<${Marker} x0=${view.tx + mx0 * view.k} x1=${view.tx + mx1 * view.k} y=${view.ty + topY * view.k - 30}
        text=${tr("最短{days}日", { days: g.min_duration })} />`}
      <g transform=${`translate(${view.tx},${view.ty}) scale(${view.k})`}>
        ${g.edges.map((e) => {
          const p = nodeBy.get(e.pred); const s = nodeBy.get(e.succ); if (!p || !s) return null;
          const a = anchorOut("t", p); const b = tip(anchorIn(s)); const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
          const on = selSet.has(keyOf("e", e.id));
          const grabbed = drag && drag.type === "edge" && drag.moved && drag.id === e.id;
          if (grabbed) return null;
          return html`<g key=${"e" + e.id} class=${"wedge" + (on ? " selected" : "")}>
            <path d=${curve(a, base(b))} class="wedge-line" /><polygon points=${arrow(b)} class="wedge-head" />
            <path d=${curve(a, base(b))} class="wedge-hit" data-k="e" data-id=${e.id} />
            ${e.label && html`<g><rect x=${mid.x - 18} y=${mid.y - 9} width="36" height="18" rx="3" class="wedge-label-bg" /><text x=${mid.x} y=${mid.y + 4} text-anchor="middle" class="wedge-label">${e.label}</text></g>`}</g>`;
        })}
        ${g.templates.map((t) => {
          const target = nodeBy.get(t.task_id); if (!target) return null;
          const a = anchorOut("p", t); const b = tip(anchorIn(target));
          return html`<g key=${"te" + t.id}><path d=${curve(a, base(b))} class="wtpl-line" /><polygon points=${arrow(b)} class="wtpl-head-arrow" /></g>`;
        })}
        ${g.nodes.map((n) => {
          const q = place("t", n); const on = selSet.has(keyOf("t", n.id));
          return html`<g key=${"t" + n.id} class=${"wnode" + (on ? " selected" : "")} transform=${`translate(${q.x},${q.y})`} style=${{ "--tc": n.color }}>
            <title>${n.name}\n${n.team_name} · ${tr("{default_days}日", { default_days: n.days })}</title>
            <rect width=${NODE_W} height=${NODE_H} rx="10" class="wnode-body" data-k="t" data-id=${n.id} />
            <rect width="10" height=${NODE_H} fill=${n.color} clip-path="url(#wnode-clip)" class="wnode-strip" pointer-events="none" />
            <text x="22" y="26" class="wnode-name" pointer-events="none">${clip(n.name, NODE_W - 32, 13)}</text>
            <circle cx="26" cy="44" r="4" fill=${n.color} class="wnode-dot" pointer-events="none" />
            <text x="35" y="48" class="wnode-sub" pointer-events="none">${clip(n.team_name, NODE_W - 95, 11)}</text>
            <rect x=${NODE_W - 52} y="35" width="40" height="18" rx="9" class="wnode-days-bg" pointer-events="none" />
            <text x=${NODE_W - 32} y="48" text-anchor="middle" class="wnode-days" pointer-events="none">${tr("{default_days}日", { default_days: n.days })}</text>
            ${target && target.id === n.id && html`<circle cx="0" cy=${NODE_H / 2} r=${ANCHOR_R + 7} class=${"wanchor-glow" + (target.cycle ? " bad" : "")} pointer-events="none" />`}
            <circle cx="0" cy=${NODE_H / 2} r=${target && target.id === n.id ? ANCHOR_R + 2 : ANCHOR_R} pointer-events="none"
              class=${"wanchor in" + (source && n.id !== source.pred ? " candidate" : "") + (target && target.id === n.id ? (target.cycle ? " target bad" : " target") : "")} />
            <circle cx=${NODE_W} cy=${NODE_H / 2} r=${ANCHOR_R} class="wanchor out" data-k="anchor" data-id=${n.id} /></g>`;
        })}
        ${g.templates.map((t) => {
          const q = place("p", t); const on = selSet.has(keyOf("p", t.id));
          return html`<g key=${"tp" + t.id} class=${"wtpl" + (on ? " selected" : "")} transform=${`translate(${q.x},${q.y})`}>
            <title>${tr("依存テンプレート")}\n${t.workflow_name}\n${t.target_name}</title>
            <rect width=${NODE_W} height=${NODE_H} rx="10" class="wtpl-body" data-k="p" data-id=${t.id} />
            <path d=${`M0,10 A10,10 0 0 1 10,0 H${NODE_W - 10} A10,10 0 0 1 ${NODE_W},10 V${HEADER_H} H0 Z`} class="wtpl-band" pointer-events="none" />
            <text x="10" y="14" class="wtpl-head" pointer-events="none">${tr("依存テンプレート")}</text>
            <text x="10" y="37" class="wtpl-wf" pointer-events="none">${clip(t.workflow_name, NODE_W - 20, 11)}</text>
            <text x="10" y="55" class="wtpl-text" pointer-events="none">${clip(t.target_name, NODE_W - 20, 12.5)}</text>
            <circle cx=${NODE_W} cy=${HEADER_H + (NODE_H - HEADER_H) / 2} r="5" class="wtpl-anchor" pointer-events="none" /></g>`;
        })}
        ${(() => {
          const e = drag && drag.type === "edge" && drag.moved && edgeBy.get(drag.id); const p = e && nodeBy.get(e.pred);
          if (!p) return null;
          const a = anchorOut("t", p);
          return html`<g class=${"wedge selected grabbed" + (target ? " snapped" : "") + (target && target.cycle ? " bad" : "")} pointer-events="none">
            ${target ? html`<path d=${curve(a, base(dragEnd))} class="wedge-line" /><polygon points=${arrow(dragEnd)} class="wedge-head" />`
              : html`<path d=${curve(a, dragEnd)} class="wedge-line" />`}</g>`;
        })()}
        ${drag && drag.type === "connect" && (target
          ? html`<g class=${"wconnect-snap" + (target.cycle ? " bad" : "")} pointer-events="none"><path d=${curve({ x: drag.x0, y: drag.y0 }, base(dragEnd))} class="wconnect-line" /><polygon points=${arrow(dragEnd)} class="wconnect-head" /></g>`
          : html`<line x1=${drag.x0} y1=${drag.y0} x2=${drag.at.x} y2=${drag.at.y} class="wconnect" />`)}
      </g>
    </svg>
    ${g.nodes.length === 0 && g.templates.length === 0 && html`<div class="wempty">${tr("何もない場所を右クリックして、タスクを追加してください。")}</div>`}
    <div class="wgraph-hint">${tr("右クリックで追加・右端の丸からドラッグで依存・線を掴んで外すと解除、別の入力の丸へ移すと付け替え・ホイールで拡大縮小")}</div>
    <div class="wgraph-tools"><button class="btn small" title=${tr("全体")} onClick=${() => fit(null)}><${Icon} name="fit" size=${14} />${tr("全体")}</button></div>
  </div>`;
}
