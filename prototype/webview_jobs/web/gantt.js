"use strict";

// ガントチャートの試作。
// 速さのために、バーは DOM 要素にせず 1枚の <canvas> に描く。描くのは「いま見えている
// 行 × 見えている期間」だけ。スクロールはブラウザ標準（中身の大きさだけを持つ透明な
// div をスクロールさせ、その位置に合わせて canvas を描き直す）。

// ---- Python との橋渡し（app.js と同じ） ----------------------------------
async function api(name, ...args) {
  let r;
  if (window.pywebview && window.pywebview.api) r = await window.pywebview.api.call(name, args);
  else r = await (await fetch("/api/" + name, { method: "POST", body: JSON.stringify(args) })).json();
  if (r.error) { toast(r.error, "error"); throw new Error(r.error); }
  return r.result;
}
function waitBridge() {
  if (location.protocol !== "file:" || (window.pywebview && window.pywebview.api)) return Promise.resolve();
  return new Promise((ok) => window.addEventListener("pywebviewready", ok, { once: true }));
}
function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = "toast " + kind; t.textContent = msg;
  document.getElementById("toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "error" ? 5000 : 2800);
}
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---- 寸法 ---------------------------------------------------------------
const NAME_W = 230;   // 左のジョブ名の列
const HEAD_H = 58;    // 上の日付・マイルストーンの帯
const DENSITY = {
  normal: { lane: 22, bar: 16, pad: 5, label: true },
  compact: { lane: 10, bar: 7, pad: 1, label: false },
};

// ---- 状態 ---------------------------------------------------------------
const G = {
  data: null, n: 0,
  S: null, E: null, T: null, J: null, O: null, ST: null, P: null, M: null, ES: null, lane: null,
  byJob: [], jobLanes: null, jobStart: null, jobEnd: null, jobLate: null, jobDeadline: null,
  preds: [], succs: [], keyIndex: new Map(),
  d0: 0, d1: 0, ppd: 3, density: "normal",
  rows: [], rowTop: null, jobRow: null, contentH: 0,
  sel: -1, hover: -1, drag: null, pan: null,
  filter: { q: "", late: false, wf: new Set() }, sort: "start", focusTeams: new Set(),
  perf: { draws: [], lastLoad: null, lastRoundTrip: null, layoutMs: 0 },
};
const sc = document.getElementById("gscroll");
const spacer = document.getElementById("gspacer");
const cv = document.getElementById("gc");
const ctx = cv.getContext("2d");
const tip = document.getElementById("gtip");
let C = {};      // 色（CSS 変数から読む。テーマ切替で読み直す）
let cw = 0, ch = 0, dpr = 1;

function readColors() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  C = {
    surface: v("--surface"), surface2: v("--surface-2"), border: v("--border"), text: v("--text"),
    text2: v("--text-2"), text3: v("--text-3"), accent: v("--accent"), danger: v("--danger"),
    rowAlt: v("--g-row-alt"), weekend: v("--g-weekend"), grid: v("--g-grid"), gridStrong: v("--g-grid-strong"),
    ms: v("--g-milestone"), today: v("--g-today"), barText: v("--g-bar-text"), arrow: v("--g-arrow"),
    rowSel: v("--row-sel"),
  };
}

// ---- 日付 ---------------------------------------------------------------
let ORIGIN = 0; // 起点の日付（UTC のミリ秒）
const DAY = 86400000;
const dateOf = (d) => new Date(ORIGIN + d * DAY);
const iso = (d) => dateOf(d).toISOString().slice(0, 10);
const isWorkday = (d) => { const w = dateOf(d).getUTCDay(); return w !== 0 && w !== 6 && !G.holidays.has(d); };

// ---- データの受け取り ------------------------------------------------------
function prepare(data) {
  const t0 = performance.now();
  G.data = data;
  const t = data.tasks;
  const n = G.n = t.s.length;
  ORIGIN = Date.parse(data.origin + "T00:00:00Z");
  G.S = Int32Array.from(t.s); G.E = Int32Array.from(t.e); G.ES = Int32Array.from(t.es);
  G.T = Int16Array.from(t.t); G.J = Int32Array.from(t.j); G.O = Int32Array.from(t.o);
  G.ST = Int8Array.from(t.st); G.P = Int8Array.from(t.p); G.M = Int16Array.from(t.m);
  const nj = data.jobs.length;
  G.byJob = Array.from({ length: nj }, () => []);
  for (let i = 0; i < n; i++) G.byJob[G.J[i]].push(i);
  G.keyIndex = new Map();
  for (let i = 0; i < n; i++) G.keyIndex.set(data.jobs[G.J[i]].key + "|" + t.k[i], i);

  // ジョブの中で重なるタスクは段を分ける（開始順に、空いている最初の段へ）
  G.lane = new Int16Array(n);
  G.jobLanes = new Int16Array(nj); G.jobStart = new Int32Array(nj); G.jobEnd = new Int32Array(nj);
  G.jobLate = new Int32Array(nj); G.jobDeadline = new Int32Array(nj);
  let d0 = 0, d1 = 0;
  for (let j = 0; j < nj; j++) {
    const ts = G.byJob[j].sort((a, b) => G.S[a] - G.S[b] || G.E[a] - G.E[b]);
    const ends = [];
    let mn = 1e9, mx = -1e9, late = 0, dl = -1e9;
    for (const i of ts) {
      let l = ends.findIndex((e) => e <= G.S[i]);
      if (l < 0) { l = ends.length; ends.push(0); }
      ends[l] = G.E[i]; G.lane[i] = l;
      mn = Math.min(mn, G.S[i]); mx = Math.max(mx, G.E[i]); late = Math.max(late, G.O[i]);
      if (G.M[i] >= 0) dl = Math.max(dl, data.milestones[G.M[i]].day);
    }
    G.jobLanes[j] = Math.max(1, ends.length); G.jobStart[j] = mn; G.jobEnd[j] = mx; G.jobLate[j] = late;
    G.jobDeadline[j] = dl === -1e9 ? 1e9 : dl;
    d0 = Math.min(d0, mn); d1 = Math.max(d1, mx);
  }
  for (const m of data.milestones) d1 = Math.max(d1, m.day);
  G.d0 = d0 - 14; G.d1 = d1 + 30;

  G.preds = Array.from({ length: n }, () => []);
  G.succs = Array.from({ length: n }, () => []);
  const ed = data.edges;
  for (let k = 0; k < ed.length; k += 3) { G.succs[ed[k]].push([ed[k + 1], ed[k + 2]]); G.preds[ed[k + 1]].push([ed[k], ed[k + 2]]); }
  G.holidays = new Set(data.holidays);
  G.perf.prepareMs = performance.now() - t0;
}

// ---- 行の並べ方（絞り込み・並び替え） --------------------------------------------
// keep=true なら、いまの行の並びを保つ（編集・Undo の後。バーを動かした途端に行が
// 遠くへ飛ばないように）。並び順どおりでなくなったら「並べ直す」を目立たせる。
function layout({ keep = false } = {}) {
  const t0 = performance.now();
  const { jobs } = G.data;
  const f = G.filter, q = f.q.trim().toLowerCase();
  let rows = [];
  for (let j = 0; j < jobs.length; j++) {
    if (!G.byJob[j].length) continue;
    if (f.late && !G.jobLate[j]) continue;
    if (f.wf.size && !f.wf.has(jobs[j].wf)) continue;
    if (q && !jobs[j].name.toLowerCase().includes(q)) continue;
    rows.push(j);
  }
  const prio = (j) => jobs[j].priority || 1e9;
  const cmp = {
    start: (a, b) => G.jobStart[a] - G.jobStart[b] || a - b,
    end: (a, b) => G.jobEnd[a] - G.jobEnd[b] || a - b,
    deadline: (a, b) => G.jobDeadline[a] - G.jobDeadline[b] || G.jobEnd[a] - G.jobEnd[b] || a - b,
    priority: (a, b) => prio(a) - prio(b) || G.jobStart[a] - G.jobStart[b] || a - b,
  }[G.sort];
  if (keep && G.rowKeys) {
    const rank = new Map(G.rowKeys.map((k, n) => [k, n]));
    const big = G.rowKeys.length;
    rows.sort((a, b) => (rank.get(jobs[a].key) ?? big) - (rank.get(jobs[b].key) ?? big) || cmp(a, b));
    G.stale = rows.some((j, n) => n > 0 && cmp(rows[n - 1], j) > 0);
  } else {
    rows.sort(cmp);
    G.stale = false;
  }
  document.getElementById("resort").classList.toggle("stale", G.stale);
  G.rows = rows;
  G.rowKeys = rows.map((j) => jobs[j].key);
  const D = DENSITY[G.density];
  G.rowTop = new Float64Array(rows.length + 1);
  G.jobRow = new Int32Array(jobs.length).fill(-1);
  let y = 0;
  rows.forEach((j, r) => { G.rowTop[r] = y; G.jobRow[j] = r; y += G.jobLanes[j] * D.lane + D.pad * 2; });
  G.rowTop[rows.length] = y;
  G.contentH = y;
  resizeSpacer();
  G.perf.layoutMs = performance.now() - t0;
  const msg = document.getElementById("gmsg");
  msg.hidden = rows.length > 0;
  if (!rows.length) msg.textContent = "絞り込みの条件に合うジョブがありません。";
}

function resizeSpacer() {
  spacer.style.width = NAME_W + (G.d1 - G.d0) * G.ppd + "px";
  spacer.style.height = HEAD_H + G.contentH + 12 + "px";
}

// y（中身の座標）→ 行番号
function rowAt(yc) {
  let lo = 0, hi = G.rows.length - 1;
  if (hi < 0) return -1;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (G.rowTop[mid] <= yc) lo = mid; else hi = mid - 1; }
  return lo;
}

// ---- 描画 ---------------------------------------------------------------
let raf = 0;
function schedule() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); }

const textCache = new Map();
function fitText(s, w) {
  const key = s + "|" + (w >> 3);
  let r = textCache.get(key);
  if (r !== undefined) return r;
  if (ctx.measureText(s).width <= w) r = s;
  else {
    let lo = 0, hi = s.length;
    while (lo < hi) { const m = (lo + hi + 1) >> 1; if (ctx.measureText(s.slice(0, m) + "…").width <= w) lo = m; else hi = m - 1; }
    r = lo ? s.slice(0, lo) + "…" : "";
  }
  if (textCache.size > 20000) textCache.clear();
  textCache.set(key, r);
  return r;
}

function draw() {
  if (!G.data) return;
  const t0 = performance.now();
  const W = cw, H = ch, sx = sc.scrollLeft, sy = sc.scrollTop, ppd = G.ppd, D = DENSITY[G.density];
  const X = (d) => NAME_W + (d - G.d0) * ppd - sx;
  const vd0 = Math.floor(G.d0 + (sx) / ppd) - 1, vd1 = Math.ceil(G.d0 + (sx + W - NAME_W) / ppd) + 1;
  const { jobs, teams, milestones } = G.data;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = C.surface; ctx.fillRect(0, 0, W, H);

  const r0 = Math.max(0, rowAt(sy)), yTop = (r) => HEAD_H + G.rowTop[r] - sy;
  let r1 = r0; while (r1 < G.rows.length && yTop(r1) < H) r1++;

  // ---- 本体（日付の帯とジョブ名の列の内側） ----
  ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, HEAD_H, W - NAME_W, H - HEAD_H); ctx.clip();
  for (let r = r0; r < r1; r++) {
    const j = G.rows[r];
    if (G.sel >= 0 && G.J[G.sel] === j) { ctx.fillStyle = C.rowSel; ctx.globalAlpha = .55; ctx.fillRect(NAME_W, yTop(r), W, G.rowTop[r + 1] - G.rowTop[r]); ctx.globalAlpha = 1; }
    else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(NAME_W, yTop(r), W, G.rowTop[r + 1] - G.rowTop[r]); }
  }
  // 土日・祝日（日が見分けられる大きさのときだけ）
  if (ppd >= 5) {
    ctx.fillStyle = C.weekend;
    for (let d = vd0; d <= vd1; d++) {
      const wd = dateOf(d).getUTCDay();
      if (wd === 0 || wd === 6 || G.holidays.has(d)) ctx.fillRect(X(d), HEAD_H, ppd, H);
    }
  }
  // 月の区切り
  ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath();
  for (let d = vd0; d <= vd1; d++) {
    const dt = dateOf(d);
    if (dt.getUTCDate() === 1 || (ppd >= 10 && dt.getUTCDay() === 1)) { const x = Math.round(X(d)) + .5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); }
  }
  ctx.stroke();

  // バー
  const focus = G.focusTeams.size > 0;
  ctx.font = "11.5px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
  ctx.textBaseline = "middle";
  const names = G.data.names, kcol = G.data.tasks.k;
  for (let r = r0; r < r1; r++) {
    const j = G.rows[r], base = yTop(r) + D.pad + (D.lane - D.bar) / 2;
    for (const i of G.byJob[j]) {
      if (G.drag && G.drag.moved && G.drag.i === i) continue;
      const x1 = X(G.S[i]), x2 = X(G.E[i]);
      if (x2 < NAME_W || x1 > W) continue;
      const y = base + G.lane[i] * D.lane, w = Math.max(2, x2 - x1 - 1);
      ctx.globalAlpha = (focus && !G.focusTeams.has(G.T[i])) ? .15 : (G.ST[i] === 2 ? .5 : 1);
      ctx.fillStyle = teams[G.T[i]].color;
      if (D.label) {
        ctx.beginPath(); ctx.roundRect(x1, y, w, D.bar, 3); ctx.fill();
        if (G.O[i] > 0) { ctx.strokeStyle = C.danger; ctx.lineWidth = 1.6; ctx.stroke(); }
        else { ctx.strokeStyle = "rgba(0,0,0,.22)"; ctx.lineWidth = 1; ctx.stroke(); }
        if (G.ST[i] === 1) { ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(x1, y, 3, D.bar); }
        if (G.P[i]) { ctx.fillStyle = C.barText; ctx.beginPath(); ctx.moveTo(x1, y); ctx.lineTo(x1 + 6, y); ctx.lineTo(x1, y + 6); ctx.fill(); }
        if (w > 26) {
          const s = fitText(names[G.data.tasks.n[i]], w - 8);
          if (s) { ctx.fillStyle = C.barText; ctx.fillText(s, Math.max(x1, NAME_W) + 5 + (G.ST[i] === 1 ? 2 : 0), y + D.bar / 2 + .5); }
        }
      } else {
        ctx.fillRect(x1, y, w, D.bar);
        if (G.O[i] > 0) { ctx.fillStyle = C.danger; ctx.fillRect(x1, y + D.bar, w, 1); }
      }
    }
  }
  ctx.globalAlpha = 1;

  // マイルストーン・今日
  ctx.setLineDash([5, 4]); ctx.lineWidth = 1.5; ctx.strokeStyle = C.ms; ctx.beginPath();
  for (const m of milestones) { if (m.key === "PROJECT_START") continue; const x = Math.round(X(m.day)) + .5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); }
  ctx.stroke(); ctx.setLineDash([]);
  if (G.data.today > G.d0 && G.data.today < G.d1) {
    const x = Math.round(X(G.data.today)) + .5;
    ctx.strokeStyle = C.today; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); ctx.stroke();
  }

  // 選んだタスクの前後の依存（矢印）
  const ypos = (i) => { const r = G.jobRow[G.J[i]]; return r < 0 ? null : yTop(r) + D.pad + G.lane[i] * D.lane + D.lane / 2; };
  if (G.sel >= 0 && G.jobRow[G.J[G.sel]] >= 0) {
    ctx.lineWidth = 1.4;
    const arrow = (a, b, cross) => {
      const ya = ypos(a), yb = ypos(b); if (ya == null || yb == null) return;
      const xa = X(G.E[a]), xb = X(G.S[b]);
      ctx.strokeStyle = C.arrow; ctx.fillStyle = C.arrow; ctx.setLineDash(cross ? [4, 3] : []);
      ctx.beginPath(); ctx.moveTo(xa, ya);
      const mx = Math.max(xa + 6, Math.min(xb - 6, xa + 12));
      ctx.lineTo(mx, ya); ctx.lineTo(mx, yb); ctx.lineTo(xb - 1, yb); ctx.stroke(); ctx.setLineDash([]);
      ctx.beginPath(); ctx.moveTo(xb, yb); ctx.lineTo(xb - 6, yb - 4); ctx.lineTo(xb - 6, yb + 4); ctx.fill();
      for (const k of [a, b]) outline(k, C.arrow, 1.4);
    };
    for (const [p, cross] of G.preds[G.sel]) arrow(p, G.sel, cross);
    for (const [s, cross] of G.succs[G.sel]) arrow(G.sel, s, cross);
    outline(G.sel, C.accent, 2.5);
  }
  if (G.hover >= 0 && G.hover !== G.sel) outline(G.hover, C.text2, 1.2);

  // ドラッグ中の行き先
  if (G.drag && G.drag.moved) {
    const i = G.drag.i, s = G.drag.ns, e = G.drag.ne, y = ypos(i) - D.bar / 2;
    ctx.globalAlpha = .85; ctx.fillStyle = teams[G.T[i]].color;
    ctx.beginPath(); ctx.roundRect(X(s), y, Math.max(2, X(e) - X(s) - 1), D.bar, 3); ctx.fill(); ctx.globalAlpha = 1;
    ctx.setLineDash([4, 3]); ctx.strokeStyle = C.accent; ctx.lineWidth = 2; ctx.stroke(); ctx.setLineDash([]);
    ctx.strokeStyle = C.text3; ctx.lineWidth = 1; ctx.setLineDash([2, 3]);
    ctx.beginPath(); ctx.roundRect(X(G.S[i]), y, Math.max(2, X(G.E[i]) - X(G.S[i]) - 1), D.bar, 3); ctx.stroke(); ctx.setLineDash([]);
    const label = G.drag.mode === "move" ? `${iso(s)} 開始` : `${iso(e - 1)} 終了（${e - s}日間）`;
    ctx.font = "600 12px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
    const tw = ctx.measureText(label).width + 12, lx = (G.drag.mode === "move" ? X(s) : X(e) - tw);
    ctx.fillStyle = C.accent; ctx.beginPath(); ctx.roundRect(lx, y - 22, tw, 18, 4); ctx.fill();
    ctx.fillStyle = "#fff"; ctx.fillText(label, lx + 6, y - 13);
  }
  ctx.restore();

  drawHeader(W, X, vd0, vd1);
  drawNames(H, r0, r1, yTop);

  // 左上の角
  ctx.fillStyle = C.surface2; ctx.fillRect(0, 0, NAME_W, HEAD_H);
  ctx.fillStyle = C.text2; ctx.font = "600 12px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
  ctx.textBaseline = "middle";
  ctx.fillText(`ジョブ  ${G.rows.length.toLocaleString()} 件`, 12, HEAD_H - 14);
  ctx.strokeStyle = C.border; ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, HEAD_H - .5); ctx.lineTo(W, HEAD_H - .5); ctx.moveTo(NAME_W - .5, 0); ctx.lineTo(NAME_W - .5, H); ctx.stroke();

  const ms = performance.now() - t0;
  const p = G.perf.draws; p.push(ms); if (p.length > 120) p.shift();
  updatePerf();
}

function outline(i, color, lw) {
  const D = DENSITY[G.density], r = G.jobRow[G.J[i]];
  if (r < 0) return;
  const sx = sc.scrollLeft, X = (d) => NAME_W + (d - G.d0) * G.ppd - sx;
  const y = HEAD_H + G.rowTop[r] - sc.scrollTop + D.pad + (D.lane - D.bar) / 2 + G.lane[i] * D.lane;
  ctx.strokeStyle = color; ctx.lineWidth = lw;
  ctx.beginPath(); ctx.roundRect(X(G.S[i]) - 1, y - 1, Math.max(4, X(G.E[i]) - X(G.S[i]) + 1), D.bar + 2, 4); ctx.stroke();
}

function drawHeader(W, X, vd0, vd1) {
  const ppd = G.ppd;
  ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, 0, W - NAME_W, HEAD_H); ctx.clip();
  ctx.fillStyle = C.surface2; ctx.fillRect(NAME_W, 0, W, HEAD_H);
  ctx.textBaseline = "middle";
  const font = (w, s) => `${w} ${s}px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif`;
  // 1段目: マイルストーン（重なるときは後ろを省く）
  let lastEnd = -1e9;
  ctx.font = font(600, 11.5);
  for (const m of G.data.milestones) {
    const x = X(m.day);
    if (x < NAME_W - 300 || x > W + 10) continue;
    const isStart = m.key === "PROJECT_START";
    const label = m.name, tw = ctx.measureText(label).width;
    let lx = x - tw / 2;
    if (x >= NAME_W && lx < NAME_W + 4) lx = NAME_W + 4; // 左端で切れないように
    if (lx < lastEnd + 8) continue;
    ctx.fillStyle = isStart ? C.text3 : C.ms;
    ctx.fillText(label, lx, 11);
    lastEnd = lx + tw;
  }
  // 2段目: 年・月 / 3段目: 月・週・日
  ctx.strokeStyle = C.gridStrong; ctx.lineWidth = 1;
  for (let d = vd0; d <= vd1; d++) {
    const dt = dateOf(d), day = dt.getUTCDate(), mon = dt.getUTCMonth(), x = X(d);
    if (day === 1) {
      const big = ppd < 2.2 ? mon === 0 : true;
      if (big) {
        ctx.fillStyle = C.text; ctx.font = font(600, 12);
        ctx.fillText(ppd < 2.2 ? `${dt.getUTCFullYear()}年` : `${dt.getUTCFullYear()}年${mon + 1}月`, x + 4, 30);
        ctx.beginPath(); ctx.moveTo(Math.round(x) + .5, 22); ctx.lineTo(Math.round(x) + .5, HEAD_H); ctx.stroke();
      }
      if (ppd < 2.2 && ppd * 30 > 16) { ctx.fillStyle = C.text2; ctx.font = font(400, 11); ctx.fillText(String(mon + 1), x + 3, 47); }
    }
    if (ppd >= 2.2) {
      const showDay = ppd >= 16 || (dt.getUTCDay() === 1 && ppd * 7 >= 26);
      if (showDay) {
        ctx.fillStyle = (dt.getUTCDay() === 0 || dt.getUTCDay() === 6 || G.holidays.has(d)) ? C.text3 : C.text2;
        ctx.font = font(400, 11); ctx.fillText(String(day), x + 3, 47);
      }
    }
  }
  // 今日
  const tx = X(G.data.today);
  if (tx > NAME_W && tx < W) { ctx.fillStyle = C.today; ctx.beginPath(); ctx.moveTo(tx - 5, HEAD_H - 6); ctx.lineTo(tx + 5, HEAD_H - 6); ctx.lineTo(tx, HEAD_H); ctx.fill(); }
  ctx.restore();
}

function drawNames(H, r0, r1, yTop) {
  const D = DENSITY[G.density], { jobs, workflows } = G.data;
  ctx.save(); ctx.beginPath(); ctx.rect(0, HEAD_H, NAME_W, H - HEAD_H); ctx.clip();
  ctx.fillStyle = C.surface; ctx.fillRect(0, HEAD_H, NAME_W, H);
  const selJob = G.sel >= 0 ? G.J[G.sel] : -1;
  const small = G.density === "compact";
  for (let r = r0; r < r1; r++) {
    const j = G.rows[r], y = yTop(r), h = G.rowTop[r + 1] - G.rowTop[r];
    if (j === selJob) { ctx.fillStyle = C.rowSel; ctx.fillRect(0, y, NAME_W, h); }
    else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(0, y, NAME_W, h); }
    ctx.fillStyle = workflows[jobs[j].wf].color; ctx.fillRect(0, y + 1, 4, h - 2);
    const cy = y + Math.min(h, D.lane + D.pad * 2) / 2 + (small ? .5 : 0);
    const fs = small ? 10 : 12;
    let right = NAME_W - 8;
    if (G.jobLate[j]) {
      ctx.font = `600 ${small ? 9.5 : 10.5}px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', sans-serif`;
      const s = `+${G.jobLate[j]}日`, tw = ctx.measureText(s).width;
      ctx.fillStyle = C.danger; ctx.fillText(s, right - tw, cy); right -= tw + 6;
    }
    ctx.font = (j === selJob ? "700 " : small ? "400 " : "600 ") + fs + "px 'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
    ctx.fillStyle = C.text;
    ctx.fillText(fitText(jobs[j].name, right - 14), 12, cy);
  }
  ctx.restore();
}

// ---- 当たり判定 ------------------------------------------------------------
function hit(px, py) {
  if (px < NAME_W || py < HEAD_H) return null;
  const D = DENSITY[G.density];
  const yc = py - HEAD_H + sc.scrollTop, r = rowAt(yc);
  if (r < 0 || yc >= G.rowTop[G.rows.length]) return null;
  const j = G.rows[r];
  const lane = Math.floor((yc - G.rowTop[r] - D.pad) / D.lane);
  const X = (d) => NAME_W + (d - G.d0) * G.ppd - sc.scrollLeft;
  for (const i of G.byJob[j]) {
    if (G.lane[i] !== lane) continue;
    const x1 = X(G.S[i]), x2 = X(G.E[i]);
    if (px >= x1 - 2 && px <= Math.max(x2, x1 + 4) + 1) {
      return { i, edge: D.label && x2 - x1 > 12 && px > x2 - 7 ? "end" : "body" };
    }
  }
  return { row: r, job: j };
}

function showTip(i, px, py) {
  const { jobs, teams, milestones, names } = G.data;
  const days = G.E[i] - G.S[i];
  const m = G.M[i] >= 0 ? milestones[G.M[i]] : null;
  const st = ["", "進行中", "完了"][G.ST[i]];
  tip.innerHTML = `<b>${esc(names[G.data.tasks.n[i]])}</b><br>${esc(jobs[G.J[i]].name)}<br>
    <span class="k">チーム</span> ${esc(teams[G.T[i]].name)}<br>
    <span class="k">期間</span> ${iso(G.S[i])} 〜 ${iso(G.E[i] - 1)}（${days}日間）<br>
    ${m ? `<span class="k">締切</span> ${esc(m.name)}（${iso(m.day - 0)}）<br>` : ""}
    ${G.O[i] > 0 ? `<span class="late">締切を ${G.O[i]} 日過ぎています</span><br>` : ""}
    ${G.P[i] ? `<span class="k">開始日を固定しています</span><br>` : ""}
    ${st ? `<span class="k">状態</span> ${st}` : ""}`;
  tip.hidden = false;
  const r = sc.getBoundingClientRect(), tw = tip.offsetWidth, th = tip.offsetHeight;
  tip.style.left = Math.min(px + 14, r.width - tw - 8) + "px";
  tip.style.top = (py + 18 + th > r.height ? py - th - 10 : py + 18) + "px";
}

// ---- マウス ---------------------------------------------------------------
function local(e) { const r = sc.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }

sc.addEventListener("mousemove", (e) => {
  const [px, py] = local(e);
  if (G.drag) {
    const dd = Math.round((px - G.drag.x0) / G.ppd);
    if (Math.abs(px - G.drag.x0) > 3) G.drag.moved = true;
    const i = G.drag.i;
    if (G.drag.mode === "move") {
      // 土日・祝日に置いたら次の稼働日から（保存するときと同じ寄せ方。チーム別の休業日は見ていない）
      let ns = G.S[i] + dd; while (!isWorkday(ns)) ns++;
      G.drag.ns = ns; G.drag.ne = ns + (G.E[i] - G.S[i]);
    }
    else { G.drag.ns = G.S[i]; G.drag.ne = Math.max(G.S[i] + 1, G.E[i] + dd); }
    tip.hidden = true; schedule(); return;
  }
  if (G.pan) {
    sc.scrollLeft = G.pan.sl - (e.clientX - G.pan.x); sc.scrollTop = G.pan.st - (e.clientY - G.pan.y); return;
  }
  if (px > sc.clientWidth || py > sc.clientHeight) return;
  const h = hit(px, py);
  const i = h && h.i !== undefined ? h.i : -1;
  sc.style.cursor = i < 0 ? "default" : (h.edge === "end" ? "ew-resize" : "grab");
  if (i !== G.hover) { G.hover = i; schedule(); }
  if (i >= 0) showTip(i, px, py); else tip.hidden = true;
});
sc.addEventListener("mouseleave", () => { tip.hidden = true; if (G.hover >= 0) { G.hover = -1; schedule(); } });
sc.addEventListener("mousedown", (e) => {
  if (e.button !== 0) return;
  const [px, py] = local(e);
  if (px > sc.clientWidth || py > sc.clientHeight) return; // スクロールバーの上
  const h = hit(px, py);
  if (h && h.i !== undefined) {
    G.drag = { i: h.i, mode: h.edge === "end" ? "resize" : "move", x0: px, moved: false, ns: G.S[h.i], ne: G.E[h.i] };
  } else if (px >= NAME_W && py >= HEAD_H) {
    G.pan = { x: e.clientX, y: e.clientY, sl: sc.scrollLeft, st: sc.scrollTop, moved: false };
    sc.classList.add("panning");
  } else if (px < NAME_W && py >= HEAD_H) {
    const r = rowAt(py - HEAD_H + sc.scrollTop);
    if (r >= 0) { const j = G.rows[r]; select(G.byJob[j][0], { reveal: true }); }
  }
  e.preventDefault();
});
window.addEventListener("mouseup", async (e) => {
  if (G.pan) {
    const moved = Math.abs(e.clientX - G.pan.x) + Math.abs(e.clientY - G.pan.y) > 3;
    G.pan = null; sc.classList.remove("panning");
    if (!moved) select(-1);
    return;
  }
  if (!G.drag) return;
  const d = G.drag; G.drag = null;
  if (!d.moved || (d.ns === G.S[d.i] && d.ne === G.E[d.i])) { select(d.i); schedule(); return; }
  const i = d.i, job = G.data.jobs[G.J[i]].key, task = G.data.tasks.k[i], team = G.data.teams[G.T[i]].key;
  schedule();
  const t0 = performance.now();
  try {
    const data = d.mode === "move"
      ? await api("move_task", job, task, team, iso(d.ns))
      : await api("resize_task", job, task, team, iso(d.ns), iso(d.ne));
    G.perf.lastRoundTrip = { ms: performance.now() - t0, server: data.timing };
    apply(data);
    const ni = G.sel;
    if (ni >= 0) toast(d.mode === "move" ? `開始日を ${iso(G.S[ni])} に固定しました` : `日数を ${G.E[ni] - G.S[ni]}日間 にしました（営業日で上書き）`);
  } catch (err) { schedule(); }
});

// Ctrl+ホイールで拡大・縮小（マウスの位置を中心に）
sc.addEventListener("wheel", (e) => {
  if (!e.ctrlKey) return;
  e.preventDefault();
  const [px] = local(e);
  setZoom(G.ppd * Math.pow(1.0015, -e.deltaY), Math.max(px, NAME_W));
}, { passive: false });
sc.addEventListener("scroll", () => { tip.hidden = true; schedule(); }, { passive: true });

function setZoom(ppd, anchorX = NAME_W + (cw - NAME_W) / 2) {
  ppd = Math.min(60, Math.max(0.15, ppd));
  const day = G.d0 + (anchorX - NAME_W + sc.scrollLeft) / G.ppd;
  G.ppd = ppd;
  resizeSpacer();
  sc.scrollLeft = NAME_W + (day - G.d0) * ppd - anchorX;
  document.querySelectorAll("[data-zoom]").forEach((b) => b.classList.toggle("on", b.dataset.zoom !== "fit" && Math.abs(Number(b.dataset.zoom) - ppd) < .01));
  schedule();
}
function fitZoom() {
  setZoom((cw - NAME_W - 16) / (G.d1 - G.d0));
  sc.scrollLeft = 0;
  document.querySelector('[data-zoom="fit"]').classList.add("on");
}

// ---- 選択と右の欄 ---------------------------------------------------------
function select(i, { reveal = false } = {}) {
  G.sel = i;
  const jobKey = i >= 0 ? G.data.jobs[G.J[i]].key : null;
  api("select_task", jobKey, i >= 0 ? G.data.tasks.k[i] : null).catch(() => {});
  if (reveal && i >= 0) revealTask(i);
  renderSide(); schedule();
}

function revealTask(i) {
  let r = G.jobRow[G.J[i]];
  if (r < 0) { // 絞り込みで隠れていたら絞り込みを外す
    G.filter = { q: "", late: false, wf: new Set() };
    document.getElementById("search").value = ""; document.getElementById("late-only").checked = false;
    renderFilters(); layout(); r = G.jobRow[G.J[i]];
  }
  const yc = HEAD_H + G.rowTop[r];
  if (yc < sc.scrollTop + HEAD_H || yc > sc.scrollTop + ch - 40) sc.scrollTop = yc - HEAD_H - ch / 3;
  const x = NAME_W + (G.S[i] - G.d0) * G.ppd;
  if (x < sc.scrollLeft + NAME_W || x > sc.scrollLeft + cw - 80) sc.scrollLeft = x - NAME_W - (cw - NAME_W) / 4;
}

function renderSide() {
  const el = document.getElementById("gside");
  const { jobs, teams, milestones, names } = G.data;
  if (G.sel < 0) {
    const lateJobs = G.rows.filter((j) => G.jobLate[j]).length;
    const teamN = new Map(); for (let i = 0; i < G.n; i++) teamN.set(G.T[i], (teamN.get(G.T[i]) || 0) + 1);
    const span0 = Math.min(...G.rows.map((j) => G.jobStart[j])), span1 = Math.max(...G.rows.map((j) => G.jobEnd[j]));
    el.innerHTML = `
      <h3>${esc(G.data.project)}</h3>
      <div class="sub">${G.rows.length ? `${iso(span0)} 〜 ${iso(span1 - 1)}` : ""}</div>
      <div class="big-stats">
        <div class="stat"><div class="stat-v">${G.n.toLocaleString()}</div><div class="stat-l">タスク</div></div>
        <div class="stat"><div class="stat-v">${G.rows.length.toLocaleString()}</div><div class="stat-l">表示中のジョブ</div></div>
        <div class="stat ${lateJobs ? "bad" : "ok"}" style="grid-column: span 2"><div class="stat-v">${lateJobs.toLocaleString()}</div><div class="stat-l">締切に間に合わないジョブ（表示中）</div></div>
      </div>
      <h3>チーム <span class="sub" style="font-weight:400">押すとそのチームを強調</span></h3>
      <div class="legend">${teams.map((t, k) => `<button class="legend-item ${G.focusTeams.size && !G.focusTeams.has(k) ? "off" : ""}" data-team="${k}">
        <span class="sw" style="background:${t.color}"></span>${esc(t.name)}<span class="n">${(teamN.get(k) || 0).toLocaleString()}</span></button>`).join("")}</div>
      <div class="hint-box" style="margin-top:14px">
        バーを押すと詳細と前後の依存を表示します。<br>
        バーをドラッグ: 開始日を固定して動かす<br>
        バーの右端をドラッグ: 日数を変える<br>
        <kbd>Ctrl</kbd>+ホイール: 拡大・縮小　空いた所をドラッグ: 移動<br>
        <kbd>Ctrl</kbd>+<kbd>Z</kbd> 元に戻す　<kbd>Ctrl</kbd>+<kbd>Y</kbd> やり直す
      </div>`;
    el.querySelectorAll("[data-team]").forEach((b) => b.addEventListener("click", () => {
      const k = Number(b.dataset.team);
      G.focusTeams.has(k) ? G.focusTeams.delete(k) : G.focusTeams.add(k);
      renderSide(); schedule();
    }));
    return;
  }
  const i = G.sel, m = G.M[i] >= 0 ? milestones[G.M[i]] : null;
  const link = (k, cross) => `<button data-task="${k}">${esc(names[G.data.tasks.n[k]])}<span class="x"> — ${esc(jobs[G.J[k]].name)}${cross ? "（別のジョブ）" : ""}・${iso(G.S[k])}〜</span></button>`;
  const waited = G.ES[i] < G.S[i] ? G.S[i] - G.ES[i] : 0;
  el.innerHTML = `
    <div class="sub" style="margin-bottom:2px">${esc(jobs[G.J[i]].name)}</div>
    <h3 style="font-size:16px">${esc(names[G.data.tasks.n[i]])}</h3>
    <div class="kv">
      <span class="k">チーム</span><span><span class="sw" style="display:inline-block;width:10px;height:10px;border-radius:3px;background:${G.data.teams[G.T[i]].color};margin-right:5px"></span>${esc(G.data.teams[G.T[i]].name)}</span>
      <span class="k">開始</span><span>${iso(G.S[i])}${G.P[i] ? "（固定）" : ""}</span>
      <span class="k">終了</span><span>${iso(G.E[i] - 1)}</span>
      <span class="k">期間</span><span>${G.E[i] - G.S[i]}日間</span>
      <span class="k">締切</span><span>${m ? `${esc(m.name)}<br><span class="k">${iso(m.day)}</span>` : "—"}</span>
      ${G.O[i] > 0 ? `<span class="k">遅れ</span><span class="late">締切を ${G.O[i]} 日過ぎています</span>` : ""}
      ${waited ? `<span class="k">待ち</span><span>前のタスクやチームの空きを ${waited} 日待っています</span>` : ""}
      <span class="k">状態</span><span>${["未着手", "進行中", "完了"][G.ST[i]]}</span>
    </div>
    <div class="side-actions">
      ${G.P[i] ? `<button class="btn" id="unpin">開始日の固定を解除</button>` : ""}
      <button class="btn" id="desel">選択を外す</button>
    </div>
    <h3>前のタスク（${G.preds[i].length}）</h3>
    <div class="link-list">${G.preds[i].map(([k, c]) => link(k, c)).join("") || `<span class="none">なし</span>`}</div>
    <h3>後のタスク（${G.succs[i].length}）</h3>
    <div class="link-list">${G.succs[i].map(([k, c]) => link(k, c)).join("") || `<span class="none">なし</span>`}</div>`;
  el.querySelectorAll("[data-task]").forEach((b) => b.addEventListener("click", () => select(Number(b.dataset.task), { reveal: true })));
  document.getElementById("desel").onclick = () => select(-1);
  const un = document.getElementById("unpin");
  if (un) un.onclick = async () => {
    const t0 = performance.now();
    const data = await api("unpin_task", jobs[G.J[i]].key, G.data.tasks.k[i]);
    G.perf.lastRoundTrip = { ms: performance.now() - t0, server: data.timing };
    apply(data); toast("開始日の固定を解除しました");
  };
}

// ---- 絞り込み（ワークフロー） ------------------------------------------------
function renderFilters() {
  const el = document.getElementById("filters");
  const wfN = new Map(); G.data.jobs.forEach((j) => wfN.set(j.wf, (wfN.get(j.wf) || 0) + 1));
  el.innerHTML = `<div class="fgroup"><span class="fgroup-label">ワークフロー</span>${G.data.workflows.map((w, k) =>
    `<span class="chip ${G.filter.wf.has(k) ? "on" : ""}" data-wf="${k}"><span class="dot" style="background:${w.color}"></span>${esc(w.name)}<span class="n">${wfN.get(k) || 0}</span></span>`).join("")}</div>`;
  el.querySelectorAll("[data-wf]").forEach((c) => c.addEventListener("click", () => {
    const k = Number(c.dataset.wf);
    G.filter.wf.has(k) ? G.filter.wf.delete(k) : G.filter.wf.add(k);
    renderFilters(); relayout();
  }));
}
function relayout() { layout(); if (G.sel >= 0) renderSide(); else renderSide(); schedule(); }

// ---- 読み込み ------------------------------------------------------------
function apply(data) {
  if (data.errors) {
    const msg = document.getElementById("gmsg");
    msg.hidden = false; msg.textContent = "スケジューリングできません。\n" + data.errors.join("\n");
    return;
  }
  const keepX = sc.scrollLeft, keepY = sc.scrollTop, first = !G.data;
  prepare(data);
  layout({ keep: !first });
  G.sel = data.selected_task ? (G.keyIndex.get(data.selected_task[0] + "|" + data.selected_task[1]) ?? -1) : -1;
  G.hover = -1;
  if (first) renderFilters();
  if (!first) { sc.scrollLeft = keepX; sc.scrollTop = keepY; }
  renderSide();
  updateToolbar(data);
  draw();
}

async function load() {
  const t0 = performance.now();
  const data = await api("gantt");
  const t1 = performance.now();
  apply(data);
  const t2 = performance.now();
  G.perf.lastLoad = { total: t2 - t0, fetch: t1 - t0, server: data.timing, client: t2 - t1 };
  updatePerf();
}

function updateToolbar(d) {
  const u = document.getElementById("undo"), r = document.getElementById("redo"), s = document.getElementById("save");
  u.disabled = !d.undo; u.title = d.undo ? `元に戻す: ${d.undo} (Ctrl+Z)` : "元に戻す (Ctrl+Z)";
  r.disabled = !d.redo; r.title = d.redo ? `やり直す: ${d.redo} (Ctrl+Y)` : "やり直す (Ctrl+Y)";
  s.classList.toggle("dirty", !!d.dirty);
  G.undoLabel = d.undo; G.redoLabel = d.redo;
}

let perfTimer = 0;
function updatePerf() {
  if (perfTimer) return;
  perfTimer = setTimeout(() => {
    perfTimer = 0;
    const p = G.perf, L = p.lastLoad, d = p.draws;
    const avg = d.length ? d.reduce((a, b) => a + b, 0) / d.length : 0, max = d.length ? Math.max(...d) : 0;
    const f = (x) => Math.round(x).toLocaleString();
    const parts = [];
    if (G.data) parts.push(`<b>${G.n.toLocaleString()}</b> タスク`);
    if (L) parts.push(`開いてから表示まで <b>${f(L.total)}ms</b>（計算 ${f(L.server.schedule_ms)}・DB読み出し ${f(L.server.read_ms)}・データ整形 ${f(L.server.pack_ms)}・受け渡し ${f(L.fetch - L.server.schedule_ms - L.server.read_ms - L.server.pack_ms)}・画面側の準備 ${f(L.client)}）`);
    parts.push(`描画 1回 平均 <b>${avg.toFixed(1)}ms</b>・最大 ${max.toFixed(1)}ms（直近${d.length}回）`);
    if (p.lastRoundTrip) parts.push(`直前の編集の往復 <b>${f(p.lastRoundTrip.ms)}ms</b>（うち再計算 ${f(p.lastRoundTrip.server.schedule_ms)}）`);
    document.getElementById("perf").innerHTML = parts.map((s) => `<span>${s}</span>`).join("");
  }, 120);
}

// ---- 大きさ ---------------------------------------------------------------
function resize() {
  dpr = window.devicePixelRatio || 1;
  cw = sc.clientWidth; ch = sc.clientHeight;
  cv.width = Math.round(cw * dpr); cv.height = Math.round(ch * dpr);
  cv.style.width = cw + "px"; cv.style.height = ch + "px";
  textCache.clear();
  schedule();
}
new ResizeObserver(resize).observe(sc);

// ---- 操作の部品 ------------------------------------------------------------
async function doUndo() { if (G.undoLabel) { const l = G.undoLabel; await api("do_undo"); await load(); toast(`元に戻しました: ${l}`); } }
async function doRedo() { if (G.redoLabel) { const l = G.redoLabel; await api("do_redo"); await load(); toast(`やり直しました: ${l}`); } }
async function doSave() { await api("save"); toast("保存しました"); document.getElementById("save").classList.remove("dirty"); }

function bind() {
  document.getElementById("undo").onclick = doUndo;
  document.getElementById("redo").onclick = doRedo;
  document.getElementById("save").onclick = doSave;
  let st = 0;
  document.getElementById("search").addEventListener("input", (e) => {
    clearTimeout(st); st = setTimeout(() => { G.filter.q = e.target.value; relayout(); }, 120);
  });
  document.getElementById("resort").onclick = () => { relayout(); toast("並べ直しました"); };
  document.getElementById("late-only").addEventListener("change", (e) => { G.filter.late = e.target.checked; relayout(); });
  document.getElementById("sort").addEventListener("change", (e) => { G.sort = e.target.value; relayout(); });
  document.querySelectorAll("[data-zoom]").forEach((b) => b.addEventListener("click", () => {
    if (b.dataset.zoom === "fit") fitZoom(); else setZoom(Number(b.dataset.zoom));
  }));
  document.querySelectorAll("[data-density]").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll("[data-density]").forEach((x) => x.classList.toggle("on", x === b));
    const yr = sc.scrollTop / Math.max(1, G.contentH);
    G.density = b.dataset.density; layout(); sc.scrollTop = yr * G.contentH; schedule();
  }));
  document.getElementById("go-today").onclick = () => {
    sc.scrollLeft = NAME_W + (G.data.today - G.d0) * G.ppd - NAME_W - (cw - NAME_W) / 3; schedule();
  };
  document.getElementById("theme").onclick = () => {
    const root = document.documentElement;
    const dark = root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    try { localStorage.setItem("theme", root.dataset.theme); } catch (e) { /* 保存できなくても動く */ }
    readColors(); schedule();
  };
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { readColors(); schedule(); });
  document.addEventListener("keydown", (e) => {
    const inField = /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName);
    if (e.key === "Escape" && !inField) { select(-1); return; }
    if (!(e.ctrlKey || e.metaKey)) return;
    const k = e.key.toLowerCase();
    if (k === "s") { e.preventDefault(); doSave(); }
    else if (!inField && k === "z" && !e.shiftKey) { e.preventDefault(); doUndo(); }
    else if (!inField && (k === "y" || (k === "z" && e.shiftKey))) { e.preventDefault(); doRedo(); }
    else if (k === "f") { e.preventDefault(); document.getElementById("search").focus(); }
  });
}

(async function start() {
  try { const t = localStorage.getItem("theme"); if (t) document.documentElement.dataset.theme = t; } catch (e) { /* 既定のまま */ }
  const p = new URLSearchParams(location.search);
  if (p.get("theme")) document.documentElement.dataset.theme = p.get("theme");
  readColors(); bind(); resize();
  await waitBridge();
  await load();
  const z = p.get("zoom");
  if (z === "fit" || !z) fitZoom(); else setZoom(Number(z));
  if (p.get("density")) document.querySelector(`[data-density="${p.get("density")}"]`).click();
  if (p.get("select")) {
    const [job, task] = p.get("select").split("|");
    const j = G.data.jobs.findIndex((x) => x.name === job);
    const i = j >= 0 ? G.byJob[j].find((k) => G.data.names[G.data.tasks.n[k]] === task) : undefined;
    if (i !== undefined) select(i, { reveal: true });
  }
  document.body.dataset.ready = "1";
})();
