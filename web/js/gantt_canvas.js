// ガントチャートの描画（Canvas）。試作（prototype/webview_jobs/web/gantt.js）を土台にした部品で、
// Preact には依存しない。タスクは列ごとの配列で受け取り、見えている行・期間だけを描く
// （16230タスクでも1回の描画は数ミリ秒）。
//
//   const g = createGantt(host, { onSelect })
//   g.load(payload)            // webapp/gantt.py の gantt_view の payload
//   g.setRows([ジョブの番号…]) // 表示するジョブと、その並び
//   g.select(i) / g.fit() / g.setZoom(px/日) / g.setArrows("none"|"selected"|"all")
//
// 色は CSS 変数（style.css の --g-*）から読む。ライト／ダークの切り替えで読み直す。
import { tr } from "./i18n.js";

const NAME_W = 230;   // 左のジョブ名の列
const HEAD_H = 58;    // 上の日付・マイルストーンの帯
const LANE = 22, BAR = 16, PAD = 5;
const DAY = 86400000;
const FONT = "'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
const MIN_PPD = 0.15, MAX_PPD = 60;

export function createGantt(host, { onSelect = () => {} } = {}) {
  host.innerHTML = '<div class="gscroll"><div class="gspacer"></div></div><canvas class="gcanvas"></canvas><div class="gtip" hidden></div>';
  const sc = host.querySelector(".gscroll");
  const spacer = host.querySelector(".gspacer");
  const cv = host.querySelector(".gcanvas");
  const tip = host.querySelector(".gtip");
  const ctx = cv.getContext("2d");

  let G = null;       // 読み込んだデータ（列ごとの配列と、ジョブごとの集計）
  let C = {};         // 色
  let cw = 0, ch = 0, dpr = 1;
  const view = {
    d0: 0, d1: 0, ppd: 3, rows: [], rowTop: new Float64Array(1), jobRow: null, contentH: 0,
    sel: -1, hover: -1, arrows: "selected", focusTeams: new Set(), pan: null,
  };
  let raf = 0;
  const textCache = new Map();

  // ---- 色 -------------------------------------------------------------------------------
  function readColors() {
    const cs = getComputedStyle(document.documentElement);
    const v = (n) => cs.getPropertyValue(n).trim();
    C = {
      surface: v("--surface"), surface2: v("--surface-2"), border: v("--border"), text: v("--text"),
      muted: v("--text-muted"), accent: v("--accent"), danger: v("--danger"),
      rowAlt: v("--g-row-alt"), weekend: v("--g-weekend"), grid: v("--g-grid"), gridStrong: v("--g-grid-strong"),
      ms: v("--g-milestone"), today: v("--g-today"), barText: v("--g-bar-text"), arrow: v("--g-arrow"),
      rowSel: v("--g-row-sel"),
    };
  }

  // ---- 日付 -----------------------------------------------------------------------------
  let origin = 0;
  const dateOf = (d) => new Date(origin + d * DAY);
  const iso = (d) => dateOf(d).toISOString().slice(0, 10);

  // ---- データ ---------------------------------------------------------------------------
  function load(data) {
    const t = data.tasks;
    const n = t.s.length;
    origin = Date.parse(`${data.origin}T00:00:00Z`);
    const g = {
      data, n,
      S: Int32Array.from(t.s), E: Int32Array.from(t.e), ES: Int32Array.from(t.es), T: Int16Array.from(t.t),
      J: Int32Array.from(t.j), O: Int32Array.from(t.o), ST: Int8Array.from(t.st), P: Int8Array.from(t.p),
      M: Int16Array.from(t.m), V: Int8Array.from(t.v),
      byJob: Array.from({ length: data.jobs.length }, () => []),
      lane: new Int16Array(n), keyIndex: new Map(), holidays: new Set(data.holidays),
    };
    for (let i = 0; i < n; i++) g.byJob[g.J[i]].push(i);
    for (let i = 0; i < n; i++) g.keyIndex.set(`${data.jobs[g.J[i]].key}|${t.k[i]}`, i);
    const nj = data.jobs.length;
    g.jobLanes = new Int16Array(nj); g.jobStart = new Int32Array(nj); g.jobEnd = new Int32Array(nj);
    g.jobLate = new Int32Array(nj); // 絞り込みに関わらない、ジョブ全体の事実（締切を何日過ぎるか）
    g.vis = new Uint8Array(n).fill(1);
    let d0 = 0; let d1 = 0;
    for (let j = 0; j < nj; j++) {
      g.byJob[j].sort((a, b) => g.S[a] - g.S[b] || g.E[a] - g.E[b]);
      let late = 0;
      for (const i of g.byJob[j]) { late = Math.max(late, g.O[i]); d0 = Math.min(d0, g.S[i]); d1 = Math.max(d1, g.E[i]); }
      g.jobLate[j] = late;
    }
    for (const m of data.milestones) d1 = Math.max(d1, m.day);
    view.d0 = d0 - 14; view.d1 = d1 + 30;
    // 依存（前→後）
    g.preds = Array.from({ length: n }, () => []);
    g.succs = Array.from({ length: n }, () => []);
    const ed = data.edges;
    for (let k = 0; k < ed.length; k += 3) {
      g.succs[ed[k]].push([ed[k + 1], ed[k + 2]]); g.preds[ed[k + 1]].push([ed[k], ed[k + 2]]);
    }
    G = g;
    textCache.clear();
    view.sel = -1; view.hover = -1;
    resizeSpacer();
  }

  // 表示するジョブ（ジョブの番号の並び）と、表示するタスク（mask: タスクごとに 0/1。省略ならすべて）を決め、
  // 行の位置を計算する。ジョブの中で重なるタスクは、表示するものだけで段を分ける
  // （開始順に、空いている最初の段へ）。表示するタスクが無いジョブの行は作らない。
  function setRows(jobs, mask = null) {
    if (!G) return;
    if (mask) G.vis = mask; else G.vis.fill(1);
    const rows = [];
    for (const j of jobs) {
      const ends = []; let mn = 1e9; let mx = -1e9; let any = false;
      for (const i of G.byJob[j]) {
        if (!G.vis[i]) continue;
        any = true;
        let l = ends.findIndex((e) => e <= G.S[i]);
        if (l < 0) { l = ends.length; ends.push(0); }
        ends[l] = G.E[i]; G.lane[i] = l; mn = Math.min(mn, G.S[i]); mx = Math.max(mx, G.E[i]);
      }
      if (!any) continue;
      G.jobLanes[j] = Math.max(1, ends.length); G.jobStart[j] = mn; G.jobEnd[j] = mx;
      rows.push(j);
    }
    view.rows = rows;
    view.rowTop = new Float64Array(rows.length + 1);
    view.jobRow = new Int32Array(G.data.jobs.length).fill(-1);
    let y = 0;
    rows.forEach((j, r) => { view.rowTop[r] = y; view.jobRow[j] = r; y += G.jobLanes[j] * LANE + PAD * 2; });
    view.rowTop[rows.length] = y;
    view.contentH = y;
    if (view.sel >= 0 && !G.vis[view.sel]) view.sel = -1;
    resizeSpacer();
    schedule();
  }

  function resizeSpacer() {
    spacer.style.width = `${NAME_W + (view.d1 - view.d0) * view.ppd}px`;
    spacer.style.height = `${HEAD_H + view.contentH + 12}px`;
  }

  function rowAt(yc) {
    let lo = 0; let hi = view.rows.length - 1;
    if (hi < 0) return -1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (view.rowTop[mid] <= yc) lo = mid; else hi = mid - 1; }
    return lo;
  }

  // ---- 描画 -----------------------------------------------------------------------------
  function schedule() { if (!raf) raf = requestAnimationFrame(() => { raf = 0; draw(); }); }

  function fitText(s, w) {
    const key = `${s}|${w >> 3}`;
    let r = textCache.get(key);
    if (r !== undefined) return r;
    if (ctx.measureText(s).width <= w) r = s;
    else {
      let lo = 0; let hi = s.length;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (ctx.measureText(`${s.slice(0, m)}…`).width <= w) lo = m; else hi = m - 1; }
      r = lo ? `${s.slice(0, lo)}…` : "";
    }
    if (textCache.size > 20000) textCache.clear();
    textCache.set(key, r);
    return r;
  }

  const isOffDay = (d) => { const w = dateOf(d).getUTCDay(); return w === 0 || w === 6 || G.holidays.has(d); };

  function draw() {
    if (!G || cw === 0) return;
    const W = cw; const H = ch; const sx = sc.scrollLeft; const sy = sc.scrollTop; const ppd = view.ppd;
    const X = (d) => NAME_W + (d - view.d0) * ppd - sx;
    const vd0 = Math.floor(view.d0 + sx / ppd) - 1; const vd1 = Math.ceil(view.d0 + (sx + W - NAME_W) / ppd) + 1;
    const { jobs, teams, milestones } = G.data;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = C.surface; ctx.fillRect(0, 0, W, H);

    const r0 = Math.max(0, rowAt(sy)); const yTop = (r) => HEAD_H + view.rowTop[r] - sy;
    let r1 = r0; while (r1 < view.rows.length && yTop(r1) < H) r1++;
    const selJob = view.sel >= 0 ? G.J[view.sel] : -1;

    // 本体（日付の帯とジョブ名の列の内側）
    ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, HEAD_H, W - NAME_W, H - HEAD_H); ctx.clip();
    for (let r = r0; r < r1; r++) {
      const h = view.rowTop[r + 1] - view.rowTop[r];
      if (view.rows[r] === selJob) { ctx.fillStyle = C.rowSel; ctx.fillRect(NAME_W, yTop(r), W, h); }
      else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(NAME_W, yTop(r), W, h); }
    }
    if (ppd >= 5) { // 土日・祝日（日が見分けられる大きさのときだけ）
      ctx.fillStyle = C.weekend;
      for (let d = vd0; d <= vd1; d++) if (isOffDay(d)) ctx.fillRect(X(d), HEAD_H, ppd, H);
    }
    ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath();
    for (let d = vd0; d <= vd1; d++) { // 月の区切り（拡大したら月曜日も）
      const dt = dateOf(d);
      if (dt.getUTCDate() === 1 || (ppd >= 10 && dt.getUTCDay() === 1)) {
        const x = Math.round(X(d)) + 0.5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H);
      }
    }
    ctx.stroke();

    // バー
    const focus = view.focusTeams.size > 0;
    ctx.font = `11.5px ${FONT}`; ctx.textBaseline = "middle";
    const names = G.data.names; const nameCol = G.data.tasks.n;
    for (let r = r0; r < r1; r++) {
      const j = view.rows[r]; const base = yTop(r) + PAD + (LANE - BAR) / 2;
      for (const i of G.byJob[j]) {
        if (!G.vis[i]) continue;
        const x1 = X(G.S[i]); const x2 = X(G.E[i]);
        if (x2 < NAME_W || x1 > W) continue;
        const y = base + G.lane[i] * LANE; const w = Math.max(2, x2 - x1 - 1);
        ctx.globalAlpha = (focus && !view.focusTeams.has(G.T[i])) ? 0.15 : (G.ST[i] === 2 ? 0.5 : 1);
        ctx.fillStyle = teams[G.T[i]].color;
        ctx.beginPath(); ctx.roundRect(x1, y, w, BAR, 3); ctx.fill();
        if (G.O[i] > 0 || G.V[i]) { ctx.strokeStyle = C.danger; ctx.lineWidth = 1.8; } // 締切超過・固定日の矛盾は赤く太い枠
        else { ctx.strokeStyle = "rgba(0,0,0,.22)"; ctx.lineWidth = 1; }
        ctx.stroke();
        if (G.ST[i] === 1) { ctx.fillStyle = "rgba(0,0,0,.35)"; ctx.fillRect(x1, y, 3, BAR); }
        if (G.P[i]) { ctx.fillStyle = C.barText; ctx.beginPath(); ctx.moveTo(x1, y); ctx.lineTo(x1 + 6, y); ctx.lineTo(x1, y + 6); ctx.fill(); }
        if (w > 26) {
          const s = fitText(names[nameCol[i]], w - 8);
          if (s) { ctx.fillStyle = C.barText; ctx.fillText(s, Math.max(x1, NAME_W) + 5 + (G.ST[i] === 1 ? 2 : 0), y + BAR / 2 + 0.5); }
        }
      }
    }
    ctx.globalAlpha = 1;

    // マイルストーン・今日
    ctx.setLineDash([5, 4]); ctx.lineWidth = 1.5; ctx.strokeStyle = C.ms; ctx.beginPath();
    for (const m of milestones) {
      if (m.key === "PROJECT_START") continue;
      const x = Math.round(X(m.day)) + 0.5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H);
    }
    ctx.stroke(); ctx.setLineDash([]);
    if (G.data.today > view.d0 && G.data.today < view.d1) {
      const x = Math.round(X(G.data.today)) + 0.5;
      ctx.strokeStyle = C.today; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); ctx.stroke();
    }

    drawArrows(X, yTop);
    if (view.sel >= 0 && view.jobRow[G.J[view.sel]] >= 0) outline(view.sel, C.accent, 2.5, X, yTop);
    if (view.hover >= 0 && view.hover !== view.sel) outline(view.hover, C.muted, 1.2, X, yTop);
    ctx.restore();

    drawHeader(W, X, vd0, vd1);
    drawNames(H, r0, r1, yTop);
    ctx.fillStyle = C.surface2; ctx.fillRect(0, 0, NAME_W, HEAD_H);
    ctx.fillStyle = C.muted; ctx.font = `600 12px ${FONT}`; ctx.textBaseline = "middle";
    ctx.fillText(tr("ジョブ"), 12, HEAD_H - 14);
    ctx.strokeStyle = C.border; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, HEAD_H - 0.5); ctx.lineTo(W, HEAD_H - 0.5); ctx.moveTo(NAME_W - 0.5, 0); ctx.lineTo(NAME_W - 0.5, H); ctx.stroke();
  }

  function barY(i, yTop) {
    const r = view.jobRow[G.J[i]];
    return r < 0 || !G.vis[i] ? null : yTop(r) + PAD + (LANE - BAR) / 2 + G.lane[i] * LANE;
  }

  function outline(i, color, lw, X, yTop) {
    const y = barY(i, yTop);
    if (y == null) return;
    ctx.strokeStyle = color; ctx.lineWidth = lw;
    ctx.beginPath(); ctx.roundRect(X(G.S[i]) - 1, y - 1, Math.max(4, X(G.E[i]) - X(G.S[i]) + 1), BAR + 2, 4); ctx.stroke();
  }

  // 依存の矢印（ジョブをまたぐ依存だけ）。前のタスクの右端から出て、後のタスクの左端へ入る。
  // 左に横から入る余地が無いときは、後のタスクの上端（後のタスクが上にあれば下端）へ縦に入る。
  function drawArrows(X, yTop) {
    if (view.arrows === "none") return;
    const ed = G.data.edges;
    const draw = (a, b, violated, active) => {
      const ya0 = barY(a, yTop); const yb0 = barY(b, yTop);
      if (ya0 == null || yb0 == null) return;
      const xa = X(G.E[a]) - 1; const xb = X(G.S[b]); const ya = ya0 + BAR / 2; const yb = yb0 + BAR / 2;
      if (Math.max(xa, xb) < NAME_W || Math.min(xa, xb) > cw) return;
      ctx.lineWidth = violated ? 2.2 : (active ? 1.8 : 1);
      ctx.strokeStyle = violated ? C.danger : (active ? C.today : C.arrow);
      ctx.fillStyle = ctx.strokeStyle; ctx.globalAlpha = (violated || active) ? 1 : 0.5;
      ctx.beginPath(); ctx.moveTo(xa, ya);
      if (xb - xa >= 14) { // 横から入る（折れるのは2回）
        const mx = xa + Math.min(12, (xb - xa) / 2);
        ctx.lineTo(mx, ya); ctx.lineTo(mx, yb); ctx.lineTo(xb - 6, yb); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(xb, yb); ctx.lineTo(xb - 6, yb - 3.5); ctx.lineTo(xb - 6, yb + 3.5); ctx.fill();
      } else { // 縦から入る（折れるのは1回）
        const down = yb > ya; const ex = Math.max(xb + 6, xa + 6); const ey = down ? yb0 : yb0 + BAR;
        ctx.lineTo(ex, ya); ctx.lineTo(ex, ey + (down ? -6 : 6)); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(ex, ey); ctx.lineTo(ex - 3.5, ey + (down ? -6 : 6)); ctx.lineTo(ex + 3.5, ey + (down ? -6 : 6)); ctx.fill();
      }
      ctx.globalAlpha = 1;
    };
    if (view.arrows === "all") {
      for (let k = 0; k < ed.length; k += 3) {
        const a = ed[k]; const b = ed[k + 1];
        draw(a, b, ed[k + 2] === 1, a === view.sel || b === view.sel);
      }
    } else if (view.sel >= 0) {
      for (const [p, v] of G.preds[view.sel]) draw(p, view.sel, v === 1, true);
      for (const [s, v] of G.succs[view.sel]) draw(view.sel, s, v === 1, true);
    }
  }

  function drawHeader(W, X, vd0, vd1) {
    const ppd = view.ppd;
    ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, 0, W - NAME_W, HEAD_H); ctx.clip();
    ctx.fillStyle = C.surface2; ctx.fillRect(NAME_W, 0, W, HEAD_H);
    ctx.textBaseline = "middle";
    const font = (w, s) => `${w} ${s}px ${FONT}`;
    // 1段目: マイルストーン（重なるときは後ろを省く）
    let lastEnd = -1e9;
    ctx.font = font(600, 11.5);
    for (const m of G.data.milestones) {
      const x = X(m.day);
      if (x < NAME_W - 300 || x > W + 10) continue;
      const label = m.key === "PROJECT_START" ? tr("プロジェクト開始") : m.name; const tw = ctx.measureText(label).width;
      let lx = x - tw / 2;
      if (x >= NAME_W && lx < NAME_W + 4) lx = NAME_W + 4;
      if (lx < lastEnd + 8) continue;
      ctx.fillStyle = m.key === "PROJECT_START" ? C.muted : C.ms; ctx.fillText(label, lx, 11); lastEnd = lx + tw;
    }
    // 2段目: 年・月 / 3段目: 月・週・日
    ctx.strokeStyle = C.gridStrong; ctx.lineWidth = 1;
    for (let d = vd0; d <= vd1; d++) {
      const dt = dateOf(d); const day = dt.getUTCDate(); const mon = dt.getUTCMonth(); const x = X(d);
      if (day === 1) {
        const big = ppd < 2.2 ? mon === 0 : true;
        if (big) {
          ctx.fillStyle = C.text; ctx.font = font(600, 12);
          ctx.fillText(ppd < 2.2 ? tr("{year}年", { year: dt.getUTCFullYear() })
            : tr("{year}年{month}月", { year: dt.getUTCFullYear(), month: String(mon + 1).padStart(2, "0") }), x + 4, 30);
          ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, 22); ctx.lineTo(Math.round(x) + 0.5, HEAD_H); ctx.stroke();
        }
        if (ppd < 2.2 && ppd * 30 > 16) { ctx.fillStyle = C.muted; ctx.font = font(400, 11); ctx.fillText(String(mon + 1), x + 3, 47); }
      }
      if (ppd >= 2.2 && (ppd >= 16 || (dt.getUTCDay() === 1 && ppd * 7 >= 26))) {
        ctx.fillStyle = isOffDay(d) ? C.muted : C.text; ctx.font = font(400, 11); ctx.fillText(String(day), x + 3, 47);
      }
    }
    const tx = X(G.data.today);
    if (tx > NAME_W && tx < W) { // 今日の印
      ctx.fillStyle = C.today; ctx.beginPath(); ctx.moveTo(tx - 5, HEAD_H - 6); ctx.lineTo(tx + 5, HEAD_H - 6); ctx.lineTo(tx, HEAD_H); ctx.fill();
    }
    ctx.restore();
  }

  function drawNames(H, r0, r1, yTop) {
    const { jobs, workflows } = G.data;
    ctx.save(); ctx.beginPath(); ctx.rect(0, HEAD_H, NAME_W, H - HEAD_H); ctx.clip();
    ctx.fillStyle = C.surface; ctx.fillRect(0, HEAD_H, NAME_W, H);
    const selJob = view.sel >= 0 ? G.J[view.sel] : -1;
    for (let r = r0; r < r1; r++) {
      const j = view.rows[r]; const y = yTop(r); const h = view.rowTop[r + 1] - view.rowTop[r];
      if (j === selJob) { ctx.fillStyle = C.rowSel; ctx.fillRect(0, y, NAME_W, h); }
      else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(0, y, NAME_W, h); }
      ctx.fillStyle = workflows[jobs[j].wf].color; ctx.fillRect(0, y + 1, 4, h - 2); // ワークフローの色
      const cy = y + Math.min(h, LANE + PAD * 2) / 2;
      let right = NAME_W - 8;
      if (G.jobLate[j]) { // 締切を何日過ぎるか
        ctx.font = `600 10.5px ${FONT}`;
        const s = `+${G.jobLate[j]}`; const tw = ctx.measureText(s).width;
        ctx.fillStyle = C.danger; ctx.fillText(s, right - tw, cy); right -= tw + 6;
      }
      ctx.font = `${j === selJob ? "700" : "600"} 12px ${FONT}`;
      ctx.fillStyle = C.text; ctx.fillText(fitText(jobs[j].name, right - 14), 12, cy);
    }
    ctx.restore();
  }

  // ---- 当たり判定・ツールチップ ----------------------------------------------------------------
  function hit(px, py) {
    if (!G || px < NAME_W || py < HEAD_H) return null;
    const yc = py - HEAD_H + sc.scrollTop; const r = rowAt(yc);
    if (r < 0 || yc >= view.rowTop[view.rows.length]) return null;
    const j = view.rows[r];
    const lane = Math.floor((yc - view.rowTop[r] - PAD) / LANE);
    const X = (d) => NAME_W + (d - view.d0) * view.ppd - sc.scrollLeft;
    for (const i of G.byJob[j]) {
      if (!G.vis[i] || G.lane[i] !== lane) continue;
      const x1 = X(G.S[i]); const x2 = X(G.E[i]);
      if (px >= x1 - 2 && px <= Math.max(x2, x1 + 4) + 1) return { i };
    }
    return { row: r, job: j };
  }

  function tooltipText(i) {
    const { jobs, teams, workflows, milestones, names } = G.data;
    const job = jobs[G.J[i]];
    let text = tr("{job} / {task}\nワークフロー: {workflow}\nチーム: {team}\n{start} 〜 {end}", {
      job: job.name, task: names[G.data.tasks.n[i]], workflow: workflows[job.wf].name, team: teams[G.T[i]].name,
      start: iso(G.S[i]), end: iso(G.E[i] - 1),
    });
    if (G.O[i] > 0) text += tr("\n⚠ マイルストーンの締切を{overrun_days}日超過", { overrun_days: G.O[i] });
    if (G.M[i] >= 0 && G.O[i] === 0) { /* 締切に間に合っているときは、締切は出さない（今のガントと同じ） */ }
    if (G.P[i]) text += tr("\n📍 開始固定日: {date:%Y-%m-%d}", { date: iso(G.S[i]) });
    if (G.ST[i] === 2) text += tr("\n✔ 完了"); else if (G.ST[i] === 1) text += tr("\n▶ 進行中");
    return text;
  }

  function showTip(i, px, py) {
    tip.textContent = tooltipText(i);
    tip.hidden = false;
    const r = sc.getBoundingClientRect(); const tw = tip.offsetWidth; const th = tip.offsetHeight;
    tip.style.left = `${Math.min(px + 14, r.width - tw - 8)}px`;
    tip.style.top = `${py + 18 + th > r.height ? py - th - 10 : py + 18}px`;
  }

  // ---- 選択・ズーム --------------------------------------------------------------------------
  function select(i, { reveal = false, notify = true } = {}) {
    view.sel = i;
    if (reveal && i >= 0) revealTask(i);
    if (notify) onSelect(i);
    schedule();
  }

  function revealTask(i) {
    const r = view.jobRow[G.J[i]];
    if (r < 0) return;
    const yc = HEAD_H + view.rowTop[r];
    if (yc < sc.scrollTop + HEAD_H || yc > sc.scrollTop + ch - 40) sc.scrollTop = yc - HEAD_H - ch / 3;
    const x = NAME_W + (G.S[i] - view.d0) * view.ppd;
    if (x < sc.scrollLeft + NAME_W || x > sc.scrollLeft + cw - 80) sc.scrollLeft = x - NAME_W - (cw - NAME_W) / 4;
  }

  // 基準（その位置の日付が動かない点）は、指定が無ければ選択中のタスクの左端、無ければ見えている左端
  function defaultAnchor() {
    if (view.sel >= 0) {
      const x = NAME_W + (G.S[view.sel] - view.d0) * view.ppd - sc.scrollLeft;
      if (x >= NAME_W && x < cw) return x;
    }
    return NAME_W + 8;
  }

  function setZoom(ppd, anchorX) {
    if (!G) { view.ppd = ppd; return; }
    if (anchorX === undefined) anchorX = defaultAnchor();
    ppd = Math.min(MAX_PPD, Math.max(MIN_PPD, ppd));
    const day = view.d0 + (anchorX - NAME_W + sc.scrollLeft) / view.ppd;
    view.ppd = ppd;
    resizeSpacer();
    sc.scrollLeft = NAME_W + (day - view.d0) * ppd - anchorX;
    schedule();
  }

  function fit() {
    if (!G) return;
    setZoom((cw - NAME_W - 16) / (view.d1 - view.d0));
    sc.scrollLeft = 0; sc.scrollTop = 0;
  }

  function zoomToSelection() {
    if (view.sel < 0) return;
    const i = view.sel; const span = Math.max(1, G.E[i] - G.S[i]);
    setZoom(Math.min(34, (cw - NAME_W) / (span * 4)));
    revealTask(i);
    sc.scrollLeft = NAME_W + (G.S[i] - view.d0) * view.ppd - NAME_W - (cw - NAME_W) / 3;
  }

  function goToday() {
    if (G) { sc.scrollLeft = NAME_W + (G.data.today - view.d0) * view.ppd - NAME_W - (cw - NAME_W) / 3; schedule(); }
  }

  // ---- マウス・ホイール ----------------------------------------------------------------------
  const local = (e) => { const r = sc.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };

  sc.addEventListener("mousemove", (e) => {
    const [px, py] = local(e);
    if (view.pan) { sc.scrollLeft = view.pan.sl - (e.clientX - view.pan.x); sc.scrollTop = view.pan.st - (e.clientY - view.pan.y); return; }
    if (!G || px > sc.clientWidth || py > sc.clientHeight) return;
    const h = hit(px, py);
    const i = h && h.i !== undefined ? h.i : -1;
    sc.style.cursor = i < 0 ? "default" : "pointer";
    if (i !== view.hover) { view.hover = i; schedule(); }
    if (i >= 0) showTip(i, px, py); else tip.hidden = true;
  });
  sc.addEventListener("mouseleave", () => { tip.hidden = true; if (view.hover >= 0) { view.hover = -1; schedule(); } });
  sc.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || !G) return;
    const [px, py] = local(e);
    if (px > sc.clientWidth || py > sc.clientHeight) return; // スクロールバーの上
    const h = hit(px, py);
    if (h && h.i !== undefined) select(h.i);
    else if (px >= NAME_W && py >= HEAD_H) {
      view.pan = { x: e.clientX, y: e.clientY, sl: sc.scrollLeft, st: sc.scrollTop };
      sc.classList.add("panning");
    } else if (px < NAME_W && py >= HEAD_H) { // ジョブ名: そのジョブの最初のタスクを選ぶ
      const r = rowAt(py - HEAD_H + sc.scrollTop);
      if (r >= 0 && G.byJob[view.rows[r]].length) select(G.byJob[view.rows[r]][0], { reveal: true });
    }
    e.preventDefault();
  });
  const onUp = (e) => {
    if (!view.pan) return;
    const moved = Math.abs(e.clientX - view.pan.x) + Math.abs(e.clientY - view.pan.y) > 3;
    view.pan = null; sc.classList.remove("panning");
    if (!moved) select(-1); // 空いた所をクリックしたら、選択を外す
  };
  window.addEventListener("mouseup", onUp);
  sc.addEventListener("wheel", (e) => {
    if (!e.ctrlKey || !G) return;
    e.preventDefault();
    const [px] = local(e);
    setZoom(view.ppd * Math.pow(1.0015, -e.deltaY), Math.max(px, NAME_W)); // マウスの位置を中心にする
  }, { passive: false });
  sc.addEventListener("scroll", () => { tip.hidden = true; schedule(); }, { passive: true });

  // ---- 大きさ・テーマ -------------------------------------------------------------------------
  function resize() {
    dpr = window.devicePixelRatio || 1;
    cw = sc.clientWidth; ch = sc.clientHeight;
    cv.width = Math.round(cw * dpr); cv.height = Math.round(ch * dpr);
    cv.style.width = `${cw}px`; cv.style.height = `${ch}px`;
    textCache.clear();
    schedule();
  }
  const resizer = new ResizeObserver(resize);
  resizer.observe(sc);
  const recolor = () => { readColors(); schedule(); };
  const themeWatch = new MutationObserver(recolor);
  themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  const media = matchMedia("(prefers-color-scheme: dark)");
  media.addEventListener("change", recolor);
  readColors();

  // ---- 側の欄に渡す情報 ----------------------------------------------------------------------
  function describe(i) {
    const { jobs, teams, workflows, milestones, names } = G.data;
    const m = G.M[i] >= 0 ? milestones[G.M[i]] : null;
    const link = ([k, cross]) => ({ i: k, cross: cross === 1 && G.J[k] !== G.J[i] ? true : G.J[k] !== G.J[i], task: names[G.data.tasks.n[k]], job: jobs[G.J[k]].name, start: iso(G.S[k]) });
    return {
      i, job: jobs[G.J[i]].name, jobKey: jobs[G.J[i]].key, jobId: jobs[G.J[i]].id, task: names[G.data.tasks.n[i]], taskKey: G.data.tasks.k[i],
      workflow: workflows[jobs[G.J[i]].wf].name,
      team: teams[G.T[i]].name, teamColor: teams[G.T[i]].color, start: iso(G.S[i]), end: iso(G.E[i] - 1), days: G.E[i] - G.S[i],
      milestone: m ? { name: m.key === "PROJECT_START" ? tr("プロジェクト開始") : m.name, date: iso(m.day) } : null,
      overrun: G.O[i], waited: G.ES[i] < G.S[i] ? G.S[i] - G.ES[i] : 0,
      pinned: !!G.P[i], violated: !!G.V[i], status: G.ST[i],
      preds: G.preds[i].map(link), succs: G.succs[i].map(link),
    };
  }

  return {
    load, setRows, select, setZoom, fit, zoomToSelection, goToday, describe,
    get ppd() { return view.ppd; },
    get selected() { return view.sel; },
    get rows() { return view.rows; },
    get model() { return G; },
    indexOf: (jobKey, taskKey) => (G ? G.keyIndex.get(`${jobKey}|${taskKey}`) ?? -1 : -1),
    setArrows(mode) { view.arrows = mode; schedule(); },
    setFocusTeams(set) { view.focusTeams = set; schedule(); },
    redraw: schedule,
    scrollState: () => ({ left: sc.scrollLeft, top: sc.scrollTop }),
    restoreScroll: ({ left, top }) => { sc.scrollLeft = left; sc.scrollTop = top; },
    // 左端の日付と、一番上に見えているジョブを保つための情報
    anchor: () => (G && view.rows.length ? { day: view.d0 + sc.scrollLeft / view.ppd, job: G.data.jobs[view.rows[Math.max(0, rowAt(sc.scrollTop))]].key } : null),
    destroy() {
      resizer.disconnect(); themeWatch.disconnect(); media.removeEventListener("change", recolor);
      window.removeEventListener("mouseup", onUp); cancelAnimationFrame(raf);
    },
  };
}
