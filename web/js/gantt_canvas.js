// ガントチャートの描画（Canvas）。試作（prototype/webview_jobs/web/gantt.js）を土台にした部品で、
// Preact には依存しない。タスクは列ごとの配列で受け取り、見えている行・期間だけを描く
// （16230タスクでも1回の描画は数ミリ秒）。
//
//   const g = createGantt(host, { onSelect, onMove, onResize, onBodyPressed, onContextMenu, getModifier })
//   g.load(payload)            // webapp/gantt.py の gantt_view の payload
//   g.setRows([ジョブの番号…]) // 表示するジョブと、その並び
//   g.select(i) / g.setSelection([i…]) / g.fit() / g.setZoom(px/日) / g.setArrows("none"|"selected"|"all")
//
// 編集は、この部品が決めた結果（動かす営業日数・新しい終了日）を onMove / onResize で知らせるだけで、
// 書き込みは呼び出し側（webapp/gantt.py の gantt_move / gantt_resize）が行う。
//
// 色は CSS 変数（style.css の --g-*）から読む。ライト／ダークの切り替えで読み直す。
import { tr } from "./i18n.js";

const NAME_W = 230;   // 左のジョブ名の列
const HEAD_H = 64;    // 上の日付・マイルストーンの帯（1段目: マイルストーン・今日、2段目: 年・月、3段目: 週・日）
const HEAD_ROW1 = 24; // 1段目の高さ
// 1段の高さ・バーの高さ・ジョブの行の上下の余白。表示の密度（setDensity）で変わる
let LANE = 30, BAR = 22, PAD = 8;
// 表示の密度: normal（標準）・compact（コンパクト: 細いバー、文字はジョブ名だけ）・
// overview（俯瞰: 1ジョブ1行。タスクの期間を1本に重ね、全ジョブが縦に収まる高さに自動で合わせる）
const DENSITY = { normal: { LANE: 30, BAR: 22, PAD: 8 }, compact: { LANE: 13, BAR: 9, PAD: 3 } };
const OVERVIEW_MIN = 3, OVERVIEW_MAX = 14; // 俯瞰の1行の高さの範囲（px）
const RADIUS = 6;     // バーの角の丸み
const TINT = 0.15;    // バーの塗り: チーム色をこの割合だけ面の色に寄せる
const rgbOf = (c) => {
  if (c.startsWith("#")) { const h = c.length === 4 ? c.slice(1).split("").map((x) => x + x).join("") : c.slice(1, 7); const n = parseInt(h, 16); return [(n >> 16) & 255, (n >> 8) & 255, n & 255]; }
  return (c.match(/[\d.]+/g) || [0, 0, 0]).slice(0, 3).map(Number);
};
const mixColor = (a, b, k) => { const x = rgbOf(a); const y = rgbOf(b); return `rgb(${x.map((v, i) => Math.round(v + (y[i] - v) * k)).join(",")})`; };
const luminance = (c) => { const l = rgbOf(c).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * l[0] + 0.7152 * l[1] + 0.0722 * l[2]; };
const DAY = 86400000;
const FONT = "'Segoe UI', 'Yu Gothic UI', 'Meiryo', 'Noto Sans CJK JP', sans-serif";
const MIN_PPD = 0.15, MAX_PPD = 60;
const EMPTY = new Set();

export function createGantt(host, {
  onSelect = () => {}, onDensity = null, onMove = () => {}, onResize = () => {}, onBodyPressed = () => {}, onContextMenu = () => {}, onOpen = () => {}, getModifier = () => "shift",
} = {}) {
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
    selection: new Set(), primary: -1, hover: -1, arrows: "selected", focusTeams: new Set(), pan: null,
    drag: null, band: null, highlight: new Set(), modDown: false, density: "normal",
    hoverJob: -1, previewTeam: -1, // 俯瞰でマウスが乗っているジョブ・右の欄でマウスが乗っているチーム（その間だけ強調する）
    label: { name: true, days: true, slack: false, period: false, team: false, milestone: false, dayCount: "work" },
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
      rowSel: v("--g-row-sel"), holiday: v("--g-holiday"), msSoft: v("--g-milestone-soft"), todayText: v("--g-today-text"),
      headText: v("--g-head-text"), done: v("--g-done"), rail: v("--g-rail"), badge: v("--g-badge"), badgeInk: v("--g-badge-ink"),
      warn: v("--g-warn"), sumTrack: v("--g-sum-track"), sumLate: v("--g-sum-late"),
    };
    toneCache.clear();
  }

  // チーム色から、バーの塗り・縁・文字の色を作る（完了は灰色に寄せる。暗い塗りは白い文字）。色ごとに一度だけ計算する
  const toneCache = new Map();
  function barTone(hex, done) {
    const key = done ? `${hex}|done` : hex;
    let t = toneCache.get(key);
    if (!t) {
      if (!/^#[0-9a-f]{6}$/i.test(hex)) t = { fill: hex, edge: "rgba(0,0,0,.22)", text: null };
      else {
        let fill = mixColor(hex, C.surface, TINT);
        if (done) fill = mixColor(fill, C.done, 0.6);
        t = { fill, edge: mixColor(fill, "#000000", 0.22), text: luminance(fill) < 0.28 ? "#ffffff" : null };
      }
      toneCache.set(key, t);
    }
    return t;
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
      // 確定した日程（計画が確定済み／変更案のときだけ。-1000000 は確定行が無い＝未確定のタスク）
      CS: data.plan_on && t.cs ? Int32Array.from(t.cs) : null, CE: data.plan_on && t.ce ? Int32Array.from(t.ce) : null,
      byJob: Array.from({ length: data.jobs.length }, () => []),
      lane: new Int16Array(n), next: new Int32Array(n), keyIndex: new Map(), holidays: new Set(data.holidays),
      teamHolidays: new Map(Object.entries(data.team_holidays || {}).map(([k, v]) => [Number(k), new Set(v)])),
    };
    for (let i = 0; i < n; i++) g.byJob[g.J[i]].push(i);
    for (let i = 0; i < n; i++) g.keyIndex.set(`${data.jobs[g.J[i]].key}|${t.k[i]}`, i);
    const nj = data.jobs.length;
    g.jobLanes = new Int16Array(nj); g.jobStart = new Int32Array(nj); g.jobEnd = new Int32Array(nj); g.jobCount = new Int32Array(nj);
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
    // ドラッグ中の注意書き用の先行タスク（確実に言えるものだけ）
    g.hintPreds = Array.from({ length: n }, () => []);
    const hs = data.hints || [];
    for (let k = 0; k < hs.length; k += 3) g.hintPreds[hs[k]].push([hs[k + 1], hs[k + 2] === 1]);
    const ed = data.edges;
    for (let k = 0; k < ed.length; k += 3) {
      g.succs[ed[k]].push([ed[k + 1], ed[k + 2]]); g.preds[ed[k + 1]].push([ed[k], ed[k + 2]]);
    }
    G = g;
    textCache.clear();
    view.selection = new Set(); view.primary = -1; view.hover = -1; view.drag = null; view.band = null;
    resizeSpacer();
  }

  // 表示するジョブ（ジョブの番号の並び）と、表示するタスク（mask: タスクごとに 0/1。省略ならすべて）を決め、
  // 行の位置を計算する。ジョブの中で重なるタスクは、表示するものだけで段を分ける
  // （開始順に、空いている最初の段へ）。表示するタスクが無いジョブの行は作らない。
  // 同じ段の次のタスクの開始日（G.next）も覚えておく（バーに収まらない名前を、バーの右に出せるかの判断に使う）。
  function setRows(jobs, mask = null) {
    if (!G) return;
    if (mask) G.vis = mask; else G.vis.fill(1);
    const rows = [];
    for (const j of jobs) {
      const ends = []; const lastOf = []; let mn = 1e9; let mx = -1e9; let count = 0;
      for (const i of G.byJob[j]) {
        if (!G.vis[i]) continue;
        count++;
        let l = ends.findIndex((e) => e <= G.S[i]);
        if (l < 0) { l = ends.length; ends.push(0); }
        if (lastOf[l] !== undefined) G.next[lastOf[l]] = G.S[i];
        ends[l] = G.E[i]; G.lane[i] = l; lastOf[l] = i; G.next[i] = 1e9; mn = Math.min(mn, G.S[i]); mx = Math.max(mx, G.E[i]);
      }
      if (!count) continue;
      G.jobLanes[j] = Math.max(1, ends.length); G.jobStart[j] = mn; G.jobEnd[j] = mx; G.jobCount[j] = count;
      rows.push(j);
    }
    view.rows = rows;
    layoutRows();
    for (const i of [...view.selection]) if (!G.vis[i]) view.selection.delete(i);
    if (!view.selection.has(view.primary)) view.primary = view.selection.size ? [...view.selection][0] : -1;
    resizeSpacer();
    schedule();
  }

  // 行の位置を、今の密度で計算し直す。俯瞰では1ジョブ1行で、見えている高さに全ジョブが収まるように行の高さを決める
  function layoutRows() {
    const rows = view.rows;
    if (view.density === "overview") {
      const h = Math.floor((ch - HEAD_H - 14) / Math.max(1, rows.length));
      LANE = Math.max(OVERVIEW_MIN, Math.min(OVERVIEW_MAX, h)); PAD = 0;
      BAR = Math.max(2, Math.round(LANE * 0.7));
    } else ({ LANE, BAR, PAD } = DENSITY[view.density]);
    view.rowTop = new Float64Array(rows.length + 1);
    view.jobRow = new Int32Array(G.data.jobs.length).fill(-1);
    let y = 0;
    rows.forEach((j, r) => { view.rowTop[r] = y; view.jobRow[j] = r; y += lanesOf(j) * LANE + PAD * 2; });
    view.rowTop[rows.length] = y;
    view.contentH = y;
  }
  const overview = () => view.density === "overview";
  const lanesOf = (j) => (overview() ? 1 : G.jobLanes[j]);
  const laneOf = (i) => (overview() ? 0 : G.lane[i]);

  // 密度を変える。表示している日付の範囲と、一番上に見えているジョブを保つ
  function setDensity(d) {
    if (!DENSITY[d] && d !== "overview") d = "normal";
    if (d === view.density) return;
    const top = G && view.rows.length ? rowAt(sc.scrollTop) : -1;
    view.density = d;
    if (!G) return;
    layoutRows(); resizeSpacer();
    sc.scrollTop = top >= 0 && d !== "overview" ? view.rowTop[top] : 0;
    textCache.clear(); schedule();
  }

  // 図の中の操作（俯瞰でのダブルクリック・F）で密度を変えたときは、画面（ツールバーの表示・覚えている設定）にも知らせる
  function changeDensity(d) { setDensity(d); if (onDensity) onDensity(d); }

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

  // 日の種類: 日曜・祝日・全チーム共通の休業日は "off"（赤）、土曜は "sat"（青）、それ以外は null。祝日の土曜は赤を優先
  const dayKind = (d) => { const w = dateOf(d).getUTCDay(); return w === 0 || G.holidays.has(d) ? "off" : w === 6 ? "sat" : null; };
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
    const selJobs = new Set([...view.selection].map((i) => G.J[i]));

    // 本体（日付の帯とジョブ名の列の内側）
    ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, HEAD_H, W - NAME_W, H - HEAD_H); ctx.clip();
    for (let r = r0; r < r1; r++) {
      const h = view.rowTop[r + 1] - view.rowTop[r];
      if (selJobs.has(view.rows[r])) { ctx.fillStyle = C.rowSel; ctx.fillRect(NAME_W, yTop(r), W, h); }
      else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(NAME_W, yTop(r), W, h); }
      if (overview() && view.hoverJob >= 0) rowHoverBand(view.rows[r], NAME_W, yTop(r), W, h);
    }
    ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath(); // 行の区切り線
    for (let r = r0; r < r1; r++) { const y = Math.round(yTop(r + 1)) - 0.5; ctx.moveTo(NAME_W, y); ctx.lineTo(W, y); }
    ctx.stroke();
    if (ppd >= 4) { // 土日は薄い灰色、平日の祝日・全チーム共通の休業日は薄い赤の帯（日の幅いっぱいに）
      for (let d = vd0; d <= vd1; d++) {
        if (!isOffDay(d)) continue;
        const w = dateOf(d).getUTCDay();
        ctx.fillStyle = w === 0 || w === 6 ? C.weekend : C.holiday;
        ctx.fillRect(X(d), HEAD_H, ppd, H);
      }
    }
    const vline = (color, test) => { // 縦の区切り線
      ctx.strokeStyle = color; ctx.lineWidth = 1; ctx.beginPath();
      for (let d = vd0; d <= vd1; d++) if (test(dateOf(d))) { const x = Math.round(X(d)) + 0.5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); }
      ctx.stroke();
    };
    if (ppd >= 7) vline(C.grid, (dt) => dt.getUTCDay() === 1 && dt.getUTCDate() !== 1); // 拡大したら週の区切り（月曜）を薄く
    vline(C.gridStrong, (dt) => dt.getUTCDate() === 1); // 月の区切り

    // マイルストーン・今日（バーより奥に描く。バーの右に出した名前に線が重ならないように）
    ctx.setLineDash([4, 4]); ctx.lineWidth = 1.5; ctx.strokeStyle = C.ms; ctx.beginPath();
    for (const m of milestones) {
      if (m.key === "PROJECT_START") continue;
      const x = Math.round(X(m.day)) + 0.5; ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H);
    }
    ctx.stroke();
    // プロジェクトの開始（開発開始日）は、黒い縦の破線
    const start = milestones.find((m) => m.key === "PROJECT_START");
    if (start) {
      const x = Math.round(X(start.day)) + 0.5;
      ctx.strokeStyle = C.text; ctx.beginPath(); ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); ctx.stroke();
    }
    ctx.setLineDash([]);
    if (G.data.today > view.d0 && G.data.today < view.d1) {
      const x = Math.round(X(G.data.today)) + 0.5;
      ctx.strokeStyle = C.today; ctx.lineWidth = 2; ctx.beginPath(); ctx.moveTo(x, HEAD_H); ctx.lineTo(x, H); ctx.stroke();
    }


    // バー
    const teams0 = focusTeams(); const focus = teams0.size > 0;
    const rel = overview() ? hoverRelation() : null;
    ctx.font = `11.5px ${FONT}`; ctx.textBaseline = "middle";
    const names = G.data.names; const nameCol = G.data.tasks.n;
    for (let r = r0; r < r1; r++) {
      const j = view.rows[r]; const base = yTop(r) + PAD + (LANE - BAR) / 2;
      if (overview()) drawSummaryTrack(j, base, X, rel);
      for (const i of G.byJob[j]) {
        if (!G.vis[i]) continue;
        const x1 = X(G.S[i]); const x2 = X(G.E[i]);
        if (x2 < NAME_W || x1 > W) continue;
        const y = base + laneOf(i) * LANE; const w = Math.max(2, x2 - x1 - 1);
        // 情報ごとに置き場所を決めている: 塗り = チーム（完了は灰色寄り）、右端の丸 = 状態、左端の丸 = 開始の制約、
        // はみ出した部分の赤い枠 = 締切超過、下のレール = 確定との差、外側の輪 = 選択・直前の編集で動いた
        ctx.globalAlpha = (focus && !teams0.has(G.T[i])) ? 0.15 : 1;
        if (overview()) {
          if (rel && !rel.jobs.has(j)) ctx.globalAlpha *= 0.3; // ホバー中のジョブ・依存でつながるジョブ以外は薄く
          drawSummarySpan(i, x1, y, w, X, rel && rel.tasks.has(i));
          continue;
        }
        const tone = barTone(teams[G.T[i]].color, G.ST[i] === 2);
        const radius = Math.min(RADIUS, w / 2);
        ctx.fillStyle = tone.fill; ctx.beginPath(); ctx.roundRect(x1, y, w, BAR, radius); ctx.fill();
        if (w >= 5 && BAR >= 5) { // 塗りより少し濃い細い縁（小さいときは描かない。全体表示で塗りが縁の色だけにならないように）
          ctx.strokeStyle = tone.edge; ctx.lineWidth = 1;
          ctx.beginPath(); ctx.roundRect(x1 + 0.5, y + 0.5, w - 1, BAR - 1, Math.max(0, radius - 0.5)); ctx.stroke();
        }
        if (G.O[i] > 0) drawOverrun(x1, y, w, X(G.E[i] - G.O[i]), radius);
        if (G.CS) drawPlanMark(i, x1, y, w, X);
        const big = w >= 34 && BAR >= 14; // 丸の目印を置ける大きさ。小さいバーは端の細い帯にする
        const strip = (x, color) => { ctx.save(); ctx.beginPath(); ctx.roundRect(x1, y, w, BAR, radius); ctx.clip(); ctx.fillStyle = color; ctx.fillRect(x, y, 3, BAR); ctx.restore(); };
        let textLeft = x1 + 7; let textRight = x1 + w;
        // 左端: 開始日の固定（白い丸にピン）。固定どおりに置けないときは橙の丸に「!」
        if (G.P[i] || G.V[i]) {
          if (big) {
            const bx = x1 + 10; const by = y + BAR / 2;
            if (G.V[i]) drawBadge(bx, by, C.warn, "!", "#ffffff", 10);
            else { drawBadge(bx, by, C.badge); drawPin(bx, by); }
            textLeft = x1 + 20;
          } else if (w >= 6) strip(x1, G.V[i] ? C.warn : "#d1453b");
        }
        // 右端: 状態（進行中 ▶・完了 ✔）
        if (G.ST[i] > 0) {
          if (big) { drawBadge(x1 + w - 10, y + BAR / 2, C.badge, G.ST[i] === 2 ? "✔" : "▶", C.badgeInk, G.ST[i] === 2 ? 9 : 7.5); textRight = x1 + w - 19; }
          else if (w >= 6) { strip(x1 + w - 3, "#3f4650"); textRight -= 3; }
        }
        // 締切を何日過ぎるかの札は、バーの右（同じ段の次のバーまでに入るときだけ）。タスク名はその右に出す
        const outLimit = Math.min(X(G.next[i]) - 6, W - 4);
        let outX = x1 + w + 6;
        if (G.O[i] > 0 && outX > NAME_W && BAR >= 14) {
          ctx.font = `700 10.5px ${FONT}`;
          const s = tr("+{days}日", { days: G.O[i] }); const cw2 = ctx.measureText(s).width + 10;
          if (outX + cw2 <= outLimit) {
            ctx.fillStyle = C.danger; ctx.beginPath(); ctx.roundRect(outX, y + BAR / 2 - 8, cw2, 16, 8); ctx.fill();
            ctx.fillStyle = "#ffffff"; ctx.fillText(s, outX + 5, y + BAR / 2 + 0.5); outX += cw2 + 5;
          }
          ctx.font = `11.5px ${FONT}`;
        }
        if (BAR >= 14) drawBarLabel(i, textLeft, textRight, y, w, outX, outLimit, tone);
        if (view.highlight.has(i)) { // 編集で動いたタスク（編集したもの以外）の黄色の輪
          ctx.strokeStyle = "#f5c400"; ctx.lineWidth = 2; ctx.globalAlpha = 1;
          ctx.beginPath(); ctx.roundRect(x1 - 3.5, y - 3.5, w + 7, BAR + 7, radius + 2.5); ctx.stroke();
        }
      }
    }
    ctx.globalAlpha = 1;

    drawArrows(X, yTop);
    if (!overview()) for (const i of view.selection) outline(i, C.accent, 2.5, X, yTop);
    if (view.hover >= 0 && !view.selection.has(view.hover)) outline(view.hover, C.muted, 1.2, X, yTop);
    drawDrag(X, yTop);
    if (view.band) { // 範囲選択の四角
      const b = view.band; ctx.fillStyle = C.rowSel; ctx.strokeStyle = C.accent; ctx.lineWidth = 1;
      const x = Math.min(b.x0, b.x1); const y = Math.min(b.y0, b.y1); const w = Math.abs(b.x1 - b.x0); const h = Math.abs(b.y1 - b.y0);
      ctx.fillRect(x, y, w, h); ctx.strokeRect(x + 0.5, y + 0.5, w, h);
    }
    ctx.restore();

    drawHeader(W, X, vd0, vd1);
    drawNames(H, r0, r1, yTop);
    ctx.fillStyle = C.surface2; ctx.fillRect(0, 0, NAME_W, HEAD_H);
    ctx.fillStyle = C.muted; ctx.font = `600 12px ${FONT}`; ctx.textBaseline = "middle";
    ctx.fillText(tr("ジョブ"), 18, HEAD_H - 10);
    ctx.strokeStyle = C.border; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, HEAD_H - 0.5); ctx.lineTo(W, HEAD_H - 0.5); ctx.moveTo(NAME_W - 0.5, 0); ctx.lineTo(NAME_W - 0.5, H); ctx.stroke();
  }

  // 俯瞰: ジョブの期間（表示中の最初のタスクの開始〜最後のタスクの終了）を1本の丸いバーの土台にし、
  // その中央に、タスクごとにチームの色の帯を描く（完了は灰色に寄せる。タスクの無い間は土台だけ）。
  // 締切を過ぎる部分は、土台を淡い赤・帯を赤に。行が低すぎるときは土台を省き、帯を行の高さいっぱいに描く。
  const trackRadius = () => Math.min(BAR / 2, 5);
  function drawSummaryTrack(j, y, X, rel) {
    if (BAR < 6) return;
    const x1 = X(G.jobStart[j]); const x2 = X(G.jobEnd[j]);
    if (x2 < NAME_W || x1 > cw) return;
    ctx.globalAlpha = rel && !rel.jobs.has(j) ? 0.3 : 1;
    ctx.fillStyle = C.sumTrack; ctx.beginPath(); ctx.roundRect(x1, y, Math.max(2, x2 - x1), BAR, trackRadius()); ctx.fill();
    if (rel && j === view.hoverJob) { // ホバー中のジョブはアクセントの縁
      ctx.strokeStyle = C.accent; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.roundRect(x1 - 1, y - 1, Math.max(2, x2 - x1) + 2, BAR + 2, trackRadius() + 1); ctx.stroke();
    }
    ctx.globalAlpha = 1;
  }
  // linked: ホバー中のジョブと依存でつながるタスク（帯を太くして示す）
  function drawSummarySpan(i, x1, y, w, X, linked) {
    const team = G.data.teams[G.T[i]].color;
    const band = G.ST[i] === 2 ? mixColor(/^#/.test(team) ? team : C.done, C.done, 0.65) : team;
    const xd = G.O[i] > 0 ? Math.max(x1, X(G.E[i] - G.O[i])) : x1 + w + 1;
    const x2 = x1 + w + 1;
    if (BAR < 6) {
      ctx.fillStyle = band; ctx.fillRect(x1, y, Math.max(1, Math.min(x2, xd) - x1), BAR);
      if (xd < x2) { ctx.fillStyle = C.danger; ctx.fillRect(xd, y, x2 - xd, BAR); }
      return;
    }
    if (xd < x2) { // 締切を過ぎる部分の土台
      ctx.save(); ctx.beginPath(); ctx.roundRect(X(G.jobStart[G.J[i]]), y, X(G.jobEnd[G.J[i]]) - X(G.jobStart[G.J[i]]), BAR, trackRadius()); ctx.clip();
      ctx.fillStyle = C.sumLate; ctx.fillRect(xd, y, x2 - xd, BAR); ctx.restore();
    }
    const sh = linked ? BAR - 2 : Math.max(2, Math.round(BAR * 0.5)); const sy = y + (BAR - sh) / 2;
    const pad = w > 8 ? 2 : 0.5; // 隣のタスクとの間に、わずかな切れ目
    const bx1 = x1 + pad; const bx2 = Math.max(bx1 + 1.5, x2 - pad);
    const r = Math.min(sh / 2, (bx2 - bx1) / 2);
    if (xd > bx1) { ctx.fillStyle = band; ctx.beginPath(); ctx.roundRect(bx1, sy, Math.min(bx2, xd) - bx1, sh, r); ctx.fill(); }
    if (xd < bx2) { ctx.fillStyle = C.danger; ctx.beginPath(); ctx.roundRect(Math.max(bx1, xd), sy, bx2 - Math.max(bx1, xd), sh, r); ctx.fill(); }
  }

  // 強調するチーム: 右の欄でチームにマウスが乗っている間はそのチームだけ、それ以外は押して選んだチーム
  function focusTeams() { return view.previewTeam >= 0 ? new Set([view.previewTeam]) : view.focusTeams; }

  // 俯瞰でマウスが乗っているジョブと、依存（ジョブをまたぐもの）で直接つながるジョブ・タスク
  let relCache = null;
  function hoverRelation() {
    const j = view.hoverJob;
    if (j < 0) return null;
    if (relCache && relCache.j === j && relCache.G === G) return relCache;
    const jobs = new Set([j]); const tasks = new Set();
    for (const i of G.byJob[j]) {
      for (const [k] of G.preds[i]) if (G.J[k] !== j) { jobs.add(G.J[k]); tasks.add(k); tasks.add(i); }
      for (const [k] of G.succs[i]) if (G.J[k] !== j) { jobs.add(G.J[k]); tasks.add(k); tasks.add(i); }
    }
    relCache = { j, G, jobs, tasks };
    return relCache;
  }
  // ホバー中のジョブの行は濃く、つながるジョブの行は淡く塗る
  function rowHoverBand(j, x, y, w, h) {
    const rel = hoverRelation(); if (!rel || !rel.jobs.has(j)) return;
    ctx.save(); ctx.globalAlpha = j === view.hoverJob ? 1 : 0.5; ctx.fillStyle = C.rowSel; ctx.fillRect(x, y, w, h); ctx.restore();
  }

  function barY(i, yTop) {
    const r = view.jobRow[G.J[i]];
    return r < 0 || !G.vis[i] ? null : yTop(r) + PAD + (LANE - BAR) / 2 + laneOf(i) * LANE;
  }

  function outline(i, color, lw, X, yTop) {
    const y = barY(i, yTop);
    if (y == null) return;
    ctx.strokeStyle = color; ctx.lineWidth = lw;
    const w = Math.max(2, X(G.E[i]) - X(G.S[i]) - 1);
    ctx.beginPath(); ctx.roundRect(X(G.S[i]) - 2.5, y - 2.5, w + 5, BAR + 5, Math.min(RADIUS, w / 2) + 2.5); ctx.stroke();
  }

  // 丸の目印（右端の状態・左端の開始の制約）
  function drawBadge(x, y, fill, glyph = null, ink = null, size = 9) {
    ctx.fillStyle = fill; ctx.beginPath(); ctx.arc(x, y, 7, 0, Math.PI * 2); ctx.fill();
    if (!glyph) return;
    ctx.fillStyle = ink; ctx.font = `700 ${size}px ${FONT}`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(glyph, x + (glyph === "▶" ? 0.6 : 0), y + 0.5);
    ctx.textAlign = "left"; ctx.font = `11.5px ${FONT}`;
  }
  function drawPin(x, y) { // 赤い丸の頭と針
    ctx.fillStyle = "#d1453b"; ctx.strokeStyle = "#d1453b"; ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.arc(x, y - 2, 2.8, 0, Math.PI * 2); ctx.fill();
    ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(x, y + 4.5); ctx.stroke();
  }

  // 締切超過: 締切の位置（xd）でバーに切れ目を入れ、はみ出した部分の枠だけを赤い線にする。
  // 赤に近いチーム色でも塗りに溶けないよう、赤い枠の内側に白い細線を挟む（はみ出しが狭いときは省く）
  function drawOverrun(x1, y, w, xd, radius) {
    const x2 = x1 + w;
    if (xd >= x2 - 1) return;
    const cut = xd > x1 + 4;
    if (cut) { ctx.fillStyle = C.surface; ctx.fillRect(Math.round(xd) - 1, y - 1, 2.5, BAR + 2); }
    ctx.save(); ctx.beginPath(); ctx.rect(xd + (cut ? 1.5 : 0), y - 3, x2 - xd + 3, BAR + 6); ctx.clip();
    ctx.strokeStyle = C.danger; ctx.lineWidth = 2.2;
    ctx.beginPath(); ctx.roundRect(x1 + 1, y + 1, Math.max(0, w - 2), BAR - 2, Math.max(0, radius - 1)); ctx.stroke();
    if (cut) { ctx.fillStyle = C.danger; ctx.fillRect(xd + 1.5, y, 2.2, BAR); }
    if (x2 - xd >= 12 && BAR >= 12) {
      ctx.strokeStyle = "rgba(255,255,255,.95)"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.roundRect(x1 + 3, y + 3, Math.max(0, w - 6), BAR - 6, Math.max(0, radius - 2.5)); ctx.stroke();
      if (cut) { ctx.fillStyle = "rgba(255,255,255,.95)"; ctx.fillRect(xd + 3.7, y + 3, 1, BAR - 6); }
    }
    ctx.restore();
  }

  // 依存の矢印（ジョブをまたぐ依存だけ）。前のタスクの右端から出て、後のタスクの左端へ入る。
  // 左に横から入る余地が無いときは、後のタスクの上端（後のタスクが上にあれば下端）へ縦に入る。
  function drawArrows(X, yTop) {
    if (view.arrows === "none" || overview()) { view.hiddenEnds = []; return; }
    const ed = G.data.edges;
    view.hiddenEnds = [];
    // 相手が絞り込みで隠れているとき: 見えているバーの横から出る短い L 字の破線と白い丸（丸にマウスを乗せると相手を出す）
    const stub = (shown, hidden, outgoing, violated, active) => {
      const y0 = barY(shown, yTop); if (y0 == null) return;
      const x = outgoing ? X(G.E[shown]) - 1 : X(G.S[shown]); const y = y0 + BAR / 2; const dir = outgoing ? 1 : -1;
      if (x < NAME_W - 30 || x > cw + 30) return;
      const ex = x + dir * 14; const ey = y0 - 3; // バーのすぐ上の隙間で止める
      ctx.lineWidth = violated ? 2.2 : (active ? 1.8 : 1);
      ctx.strokeStyle = violated ? C.danger : (active ? C.today : C.arrow); ctx.globalAlpha = (violated || active) ? 1 : 0.6;
      ctx.setLineDash([3, 3]); ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(ex, y); ctx.lineTo(ex, ey); ctx.stroke(); ctx.setLineDash([]);
      ctx.fillStyle = "#ffffff"; ctx.beginPath(); ctx.arc(ex, ey, 3.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      ctx.globalAlpha = 1;
      view.hiddenEnds.push({ x: ex, y: ey, task: hidden });
    };
    const draw = (a, b, violated, active) => {
      const ya0 = barY(a, yTop); const yb0 = barY(b, yTop);
      if (ya0 == null && yb0 == null) return;
      if (yb0 == null) return stub(a, b, true, violated, active);
      if (ya0 == null) return stub(b, a, false, violated, active);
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
        draw(a, b, ed[k + 2] === 1, view.selection.has(a) || view.selection.has(b));
      }
    } else {
      for (const i of view.selection) {
        for (const [p, v] of G.preds[i]) draw(p, i, v === 1, true);
        for (const [s, v] of G.succs[i]) draw(i, s, v === 1, true);
      }
    }
  }

  function drawHeader(W, X, vd0, vd1) {
    G.teamShown = new Set(); // 表示中のタスクのチーム（休業日の赤字に使う）
    for (let i = 0; i < G.vis.length; i++) if (G.vis[i]) G.teamShown.add(G.T[i]);
    const ppd = view.ppd;
    const R2 = HEAD_ROW1 + 10; const R3 = HEAD_H - 10; // 2段目・3段目の文字の中央
    ctx.save(); ctx.beginPath(); ctx.rect(NAME_W, 0, W - NAME_W, HEAD_H); ctx.clip();
    ctx.fillStyle = C.surface2; ctx.fillRect(NAME_W, 0, W, HEAD_H);
    ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(NAME_W, HEAD_ROW1 - 0.5); ctx.lineTo(W, HEAD_ROW1 - 0.5); ctx.stroke();
    ctx.textBaseline = "middle";
    const font = (w, s) => `${w} ${s}px ${FONT}`;
    // 1段目: 今日とマイルストーンの名前の札（縦線の真上。重なるときは後ろを省く。今日を優先）
    ctx.font = font(600, 11);
    const placed = [];
    const pill = (x, label, fill, text, stroke) => {
      const tw = ctx.measureText(label).width; const pw = tw + 14; const ph = 17; const py = 3;
      let lx = x - pw / 2;
      if (x < NAME_W || x > W) return; // 線が見えていない札は出さない
      if (lx < NAME_W + 3) lx = NAME_W + 3;
      if (placed.some(([s, e]) => lx < e + 6 && lx + pw > s - 6)) return;
      placed.push([lx, lx + pw]);
      ctx.fillStyle = fill; ctx.beginPath(); ctx.roundRect(lx, py, pw, ph, ph / 2); ctx.fill();
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.beginPath(); ctx.roundRect(lx + 0.5, py + 0.5, pw - 1, ph - 1, ph / 2); ctx.stroke(); }
      if (x >= lx + ph / 2 && x <= lx + pw - ph / 2) { // 札の下の小さな三角（縦線の位置を指す）
        ctx.fillStyle = stroke || fill; ctx.beginPath(); ctx.moveTo(x - 4, py + ph - 0.5); ctx.lineTo(x + 4, py + ph - 0.5); ctx.lineTo(x, py + ph + 4); ctx.fill();
      }
      ctx.fillStyle = text; ctx.fillText(label, lx + 7, py + ph / 2 + 0.5);
    };
    const today = G.data.today;
    if (today > view.d0 && today < view.d1) pill(X(today), tr("今日"), C.today, C.todayText);
    for (const m of G.data.milestones) {
      const x = X(m.day);
      if (x < NAME_W - 300 || x > W + 10) continue;
      if (m.key === "PROJECT_START") pill(x, tr("プロジェクト開始"), C.surface, C.muted, C.gridStrong);
      else pill(x, m.name, C.msSoft, C.ms);
    }
    // 2段目: 年（日付ラベルが出ている間は年月）。3段目: 日（出ていない間は週の目盛り「MM/DD」、狭いときは月初めの月の数字だけ）
    const dayMode = ppd >= 16; // 日付ラベルを出す大きさ
    const dLeft = view.d0 + sc.scrollLeft / ppd; const dRight = dLeft + (W - NAME_W) / ppd;
    const dayIdx = (y, m, dd) => (Date.UTC(y, m, dd) - origin) / DAY;
    const textColor = (d) => { const k = dayKind(d); return k === "off" || teamOffToday(d) ? "#d1453b" : k === "sat" ? "#2f6fdb" : C.headText; };
    ctx.strokeStyle = C.gridStrong; ctx.lineWidth = 1; ctx.fillStyle = C.text; ctx.font = font(700, 12);
    // 区切り線は常に引く。ラベルは、見えている部分の左寄せ（年・月の幅がラベルより狭ければ出さない）
    const segment = (startD, endD, label) => {
      const xs = X(startD); const xe = X(endD);
      if (xs > NAME_W && xs < W) { ctx.beginPath(); ctx.moveTo(Math.round(xs) + 0.5, HEAD_ROW1); ctx.lineTo(Math.round(xs) + 0.5, HEAD_H); ctx.stroke(); }
      const vs = Math.max(xs, NAME_W); const ve = Math.min(xe, W); const tw = ctx.measureText(label).width;
      if (xe - xs < tw + 12 || ve - vs < tw + 10) return;
      const lx = Math.min(vs + 6, ve - tw - 4);
      ctx.fillStyle = C.text; ctx.fillText(label, lx, R2);
    };
    const first = dateOf(Math.floor(dLeft)); const last = dateOf(Math.ceil(dRight));
    if (dayMode) {
      for (let y = first.getUTCFullYear(), m = first.getUTCMonth(); y < last.getUTCFullYear() || (y === last.getUTCFullYear() && m <= last.getUTCMonth());) {
        const ny = m === 11 ? y + 1 : y; const nm = (m + 1) % 12;
        segment(dayIdx(y, m, 1), dayIdx(ny, nm, 1), tr("{year}年{month}月", { year: y, month: String(m + 1).padStart(2, "0") }));
        y = ny; m = nm;
      }
      ctx.font = font(500, 11);
      for (let d = vd0; d <= vd1; d++) { // 日の中央に、日の数字だけ（土曜は青・日曜／祝日／休業日は赤）
        const label = String(dateOf(d).getUTCDate()); const tw = ctx.measureText(label).width;
        if (d === today) { // 今日の日付は丸で囲む
          ctx.fillStyle = C.today; ctx.beginPath(); ctx.arc(X(d) + ppd / 2, R3, 8.5, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = C.todayText;
        } else ctx.fillStyle = textColor(d);
        ctx.fillText(label, X(d) + ppd / 2 - tw / 2, R3);
      }
    } else {
      for (let y = first.getUTCFullYear(); y <= last.getUTCFullYear(); y++) segment(dayIdx(y, 0, 1), dayIdx(y + 1, 0, 1), tr("{year}年", { year: y }));
      ctx.font = font(500, 11);
      ctx.strokeStyle = C.grid;
      const tick = (x) => { ctx.beginPath(); ctx.moveTo(Math.round(x) + 0.5, R3 - 7); ctx.lineTo(Math.round(x) + 0.5, HEAD_H); ctx.stroke(); };
      const put = (x, label, color) => { // 軸の左端でも見出しの範囲に収める
        const tw = ctx.measureText(label).width; if (x + 4 + tw < NAME_W || x > W) return;
        ctx.fillStyle = color; ctx.fillText(label, Math.max(x + 4, NAME_W + 4), R3);
      };
      if (ppd * 7 >= 40) { // 週の目盛り（月曜）
        for (let d = vd0; d <= vd1; d++) if (dateOf(d).getUTCDay() === 1) { const x = X(d); tick(x); put(x, mmdd(d), textColor(d)); }
      } else if (ppd * 28 >= 16) { // 縮小したら、月が変わった直後の週の目盛りだけ。ラベルは月の数字だけ
        for (let d = vd0; d <= vd1; d++) {
          const dt = dateOf(d);
          if (dt.getUTCDay() === 1 && dt.getUTCDate() <= 7) { const x = X(d); tick(x); put(x, String(dt.getUTCMonth() + 1), C.headText); }
        }
      }
    }
    ctx.restore();
  }

  // 表示中のタスクのチームのどれかが休みの日か（別のチームの休業日は、表示に無関係なので数えない）
  function teamOffToday(d) {
    for (const [team, days] of G.teamHolidays) if (days.has(d) && G.teamShown && G.teamShown.has(team)) return true;
    return false;
  }

  function drawNames(H, r0, r1, yTop) {
    const { jobs, workflows } = G.data;
    ctx.save(); ctx.beginPath(); ctx.rect(0, HEAD_H, NAME_W, H - HEAD_H); ctx.clip();
    ctx.fillStyle = C.surface; ctx.fillRect(0, HEAD_H, NAME_W, H);
    const selJobs = new Set([...view.selection].map((i) => G.J[i]));
    for (let r = r0; r < r1; r++) {
      const j = view.rows[r]; const y = yTop(r); const h = view.rowTop[r + 1] - view.rowTop[r];
      if (selJobs.has(j)) { ctx.fillStyle = C.rowSel; ctx.fillRect(0, y, NAME_W, h); }
      else if (r % 2) { ctx.fillStyle = C.rowAlt; ctx.fillRect(0, y, NAME_W, h); }
      if (overview() && view.hoverJob >= 0) rowHoverBand(j, 0, y, NAME_W, h);
      const inset = Math.min(8, Math.floor(h * 0.2));
      ctx.fillStyle = workflows[jobs[j].wf].color; ctx.beginPath(); ctx.roundRect(6, y + inset, 4, Math.max(1, h - inset * 2), Math.min(2, h / 2)); ctx.fill(); // ワークフローの色
      if (h >= 6) { ctx.strokeStyle = C.grid; ctx.lineWidth = 1; ctx.beginPath(); ctx.moveTo(0, Math.round(y + h) - 0.5); ctx.lineTo(NAME_W, Math.round(y + h) - 0.5); ctx.stroke(); }
      if (view.density !== "normal") { drawSmallName(j, y, h, selJobs.has(j) || j === view.hoverJob); continue; } // コンパクト・俯瞰: ジョブ名だけを1行で
      // 1行目: ジョブ名（締切を過ぎるときは、右に何日過ぎるかの赤い札）。2行目: 表示中のタスクの数と期間
      const cy = y + PAD + 10; const cy2 = cy + 15;
      let right = NAME_W - 10;
      if (G.jobLate[j]) {
        ctx.font = `700 10.5px ${FONT}`;
        const s = `+${G.jobLate[j]}`; const pw = ctx.measureText(s).width + 10;
        ctx.fillStyle = C.danger; ctx.beginPath(); ctx.roundRect(right - pw, cy - 8, pw, 16, 8); ctx.fill();
        ctx.fillStyle = "#ffffff"; ctx.fillText(s, right - pw + 5, cy + 0.5); right -= pw + 6;
      }
      ctx.font = `${selJobs.has(j) ? "700" : "600"} 12.5px ${FONT}`;
      ctx.fillStyle = C.text; ctx.fillText(fitText(jobs[j].name, right - 18), 18, cy);
      ctx.font = `400 10.5px ${FONT}`; ctx.fillStyle = C.muted;
      const sub = `${tr("{n} タスク", { n: G.jobCount[j] })} · ${tr("{start:%m/%d}〜{end:%m/%d}", { start: mmdd(G.jobStart[j]), end: mmdd(G.jobEnd[j] - 1) })}`;
      ctx.fillText(fitText(sub, NAME_W - 28), 18, cy2);
    }
    ctx.restore();
  }

  // 行が低いとき（コンパクト・俯瞰）のジョブ名。文字が読めない高さでは名前を省き、締切を過ぎるジョブだけ右端に赤い印
  function drawSmallName(j, y, rowH, selected) {
    const late = G.jobLate[j];
    const h = Math.min(rowH, 16); y += (rowH - h) / 2; // 段が複数ある行では、行の高さの中ほどに置く
    let right = NAME_W - 8;
    if (late) {
      if (h >= 11) {
        ctx.font = `700 ${Math.min(10, h - 2)}px ${FONT}`;
        const s = `+${late}`; const pw = ctx.measureText(s).width + 8;
        ctx.fillStyle = C.danger; ctx.beginPath(); ctx.roundRect(right - pw, y + 1, pw, h - 2, (h - 2) / 2); ctx.fill();
        ctx.fillStyle = "#ffffff"; ctx.fillText(s, right - pw + 4, y + h / 2 + 0.5); right -= pw + 5;
      } else { ctx.fillStyle = C.danger; ctx.fillRect(right - 3, y + Math.max(0, (h - 6) / 2), 3, Math.max(1, Math.min(6, h - 1))); right -= 8; }
    }
    if (h < 9) return;
    ctx.font = `${selected ? "700" : "500"} ${Math.min(12, h - 1.5)}px ${FONT}`; ctx.fillStyle = C.text;
    ctx.fillText(fitText(G.data.jobs[j].name, right - 18), 18, y + h / 2 + 0.5);
  }

  // ---- 当たり判定・ツールチップ ----------------------------------------------------------------
  function hit(px, py) {
    if (!G || px < NAME_W || py < HEAD_H) return null;
    const yc = py - HEAD_H + sc.scrollTop; const r = rowAt(yc);
    if (r < 0 || yc >= view.rowTop[view.rows.length]) return null;
    const j = view.rows[r];
    if (overview()) return { row: r, job: j }; // 俯瞰ではタスクを掴まない（ジョブの行として扱う）
    const lane = Math.floor((yc - view.rowTop[r] - PAD) / LANE);
    const X = (d) => NAME_W + (d - view.d0) * view.ppd - sc.scrollLeft;
    for (const i of G.byJob[j]) {
      if (!G.vis[i] || laneOf(i) !== lane) continue;
      const x1 = X(G.S[i]); const x2 = X(G.E[i]);
      if (px >= x1 - 2 && px <= Math.max(x2, x1 + 4) + 1) return { i };
    }
    return { row: r, job: j };
  }

  // 計画の確定との差は、バーのすぐ下のレールで示す: 未確定（確定の後に追加した）タスクは青の点線、
  // 確定の位置と違うタスクは、確定していた位置に灰色のレール
  const NO_CONFIRMED = -1000000;
  function drawPlanMark(i, x1, y, w, X) {
    const cs = G.CS[i]; const ry = y + BAR + 3;
    if (cs === NO_CONFIRMED) {
      ctx.save(); ctx.setLineDash([3, 2.5]); ctx.strokeStyle = C.accent; ctx.lineWidth = 2.4;
      ctx.beginPath(); ctx.moveTo(x1, ry + 1.5); ctx.lineTo(x1 + w, ry + 1.5); ctx.stroke(); ctx.restore();
    } else if (cs !== G.S[i] || G.CE[i] !== G.E[i]) {
      const bx1 = X(cs); const bx2 = X(G.CE[i]);
      ctx.fillStyle = C.rail; ctx.beginPath(); ctx.roundRect(bx1, ry, Math.max(2, bx2 - bx1 - 1), 3, 1.5); ctx.fill();
    }
  }

  // バーの中の文言（旧デスクトップ版の gantt_view.py の BarLabelInfo・compose_bar_label と同じ規則）:
  // タスク名が最優先。名前が1行に収まるときだけ、項目を前から順に、丸ごと収まるものを添える
  function extraTexts(i) {
    const o = view.label; const calendar = o.dayCount === "calendar"; const out = [];
    const count = (s, e) => (calendar ? Math.max(0, e - s) : countWork(s, e, G.T[i]));
    if (o.days) { const n = count(G.S[i], G.E[i]); out.push(calendar ? tr("{days}日", { days: n }) : tr("{days}営業日", { days: n })); }
    if (o.slack) {
      if (G.O[i] > 0) out.push(tr("超過{days}日", { days: G.O[i] }));
      else if (G.M[i] >= 0) {
        const n = count(G.E[i], G.data.milestones[G.M[i]].day);
        out.push(calendar ? tr("余裕{days}日", { days: n }) : tr("余裕{days}営業日", { days: n }));
      }
    }
    if (o.period) {
      const last = G.E[i] - 1;
      out.push(last <= G.S[i] ? mmdd(G.S[i]) : tr("{start:%m/%d}〜{end:%m/%d}", { start: mmdd(G.S[i]), end: mmdd(last) }));
    }
    if (o.team) out.push(G.data.teams[G.T[i]].name);
    if (o.milestone && G.M[i] >= 0) out.push(G.data.milestones[G.M[i]].name);
    return out;
  }

  // バーに名前が収まらないときは、同じ段の次のバーまでに余白があれば、名前をバーの右（outX〜outLimit）に出す
  function drawBarLabel(i, textLeft, textRight, y, w, outX, outLimit, tone) {
    const o = view.label; const left = Math.max(textLeft, NAME_W + 5); const avail = textRight - left - 4;
    const name = o.name ? G.data.names[G.data.tasks.n[i]] : "";
    if (name && (w <= 26 || ctx.measureText(name).width > avail)) {
      if (outX >= NAME_W + 2 && ctx.measureText(name).width <= outLimit - outX) {
        ctx.fillStyle = C.headText; ctx.fillText(name, outX, y + BAR / 2 + 0.5); return;
      }
    }
    if (w <= 26) return;
    const extras = (o.days || o.slack || o.period || o.team || o.milestone) ? extraTexts(i) : [];
    if (!name && !extras.length) return;
    const SEP = " · ";
    const fitExtras = (prefix, width) => {
      let text = null;
      for (const e of extras) {
        const cand = (text ? text + SEP : prefix) + e;
        if (ctx.measureText(cand).width > width) break;
        text = cand;
      }
      return text;
    };
    ctx.fillStyle = tone.text || C.barText;
    const spare = avail - 10;
    if (!name) { const s = fitExtras("", spare); if (s) ctx.fillText(s, left, y + BAR / 2 + 0.5); return; }
    if (ctx.measureText(name).width > avail) { const s = fitText(name, avail); if (s) ctx.fillText(s, left, y + BAR / 2 + 0.5); return; }
    if (extras.length) {
      if (BAR >= 28) { // 縦に2行ぶんの余裕があるときは、2行目に添える
        const second = fitExtras("", spare);
        if (second) { ctx.fillText(name, left, y + BAR / 2 - 7); ctx.fillText(second, left, y + BAR / 2 + 7); return; }
      } else {
        const joined = fitExtras(name + SEP, spare);
        if (joined) { ctx.fillText(joined, left, y + BAR / 2 + 0.5); return; }
      }
    }
    ctx.fillText(name, left, y + BAR / 2 + 0.5);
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
    if (G.CS) {
      const cs = G.CS[i];
      const rg = (s, e) => ({ start: mmdd(s), end: mmdd(Math.max(s, e - 1)) });
      if (cs === NO_CONFIRMED) text += tr("\n未確定");
      else {
        text += tr("\n確定: {start:%m/%d}〜{end:%m/%d}", rg(cs, G.CE[i]));
        if (cs !== G.S[i] || G.CE[i] !== G.E[i]) text += tr(" → 変更案: {start:%m/%d}〜{end:%m/%d}", rg(G.S[i], G.E[i]));
      }
    }
    return text;
  }

  function placeTip(px, py) {
    const r = sc.getBoundingClientRect(); const tw = tip.offsetWidth; const th = tip.offsetHeight;
    tip.style.left = `${Math.min(px + 14, r.width - tw - 8)}px`;
    tip.style.top = `${py + 18 + th > r.height ? py - th - 10 : py + 18}px`;
  }

  function jobTipText(j) {
    const job = G.data.jobs[j];
    const lines = [job.name, `${tr("{n} タスク", { n: G.jobCount[j] })} · ${iso(G.jobStart[j])} 〜 ${iso(G.jobEnd[j] - 1)}`];
    if (G.jobLate[j]) lines.push(tr("マイルストーンの締切を{overrun_days}日超過", { overrun_days: G.jobLate[j] }));
    const rel = hoverRelation();
    if (rel && rel.j === j && rel.jobs.size > 1) lines.push(tr("依存でつながるジョブ: {n}件", { n: rel.jobs.size - 1 }));
    lines.push(tr("ダブルクリックで、このジョブを標準の表示で開く"));
    return lines.join("\n");
  }

  function showTip(i, px, py) {
    tip.textContent = tooltipText(i);
    if (G.ST[i] > 0 && modifierDown(lastEvent)) tip.textContent += `\n${tr("進行中・完了のタスクは動かせません（状態を未着手に戻すと動かせます）")}`;
    tip.hidden = false;
    placeTip(px, py);
  }

  // ---- 選択・ズーム --------------------------------------------------------------------------
  function setSelection(list, { reveal = false, notify = true } = {}) {
    view.selection = new Set(list.filter((i) => i >= 0 && G && G.vis[i]));
    if (!view.selection.has(view.primary)) view.primary = view.selection.size ? [...view.selection][0] : -1;
    if (reveal && view.primary >= 0) revealTask(view.primary);
    if (notify) onSelect([...view.selection]);
    schedule();
  }
  const select = (i, opts) => setSelection(i >= 0 ? [i] : [], opts);

  function toggleSelect(i) {
    const next = new Set(view.selection);
    if (next.has(i)) next.delete(i); else { next.add(i); view.primary = i; }
    setSelection([...next]);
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
    if (view.primary >= 0) {
      const x = NAME_W + (G.S[view.primary] - view.d0) * view.ppd - sc.scrollLeft;
      if (x >= NAME_W && x < cw) return x;
    }
    return NAME_W + 8;
  }

  // 縮小の限度: プロジェクト全体（タスクとマイルストーンの範囲＋前後の余白）が幅に収まる倍率まで。
  // それより縮めても、データのない何年も先の日付を映すだけで意味がない
  function minPpd() {
    if (!G || view.d1 <= view.d0) return MIN_PPD;
    return Math.min(MAX_PPD, Math.max(MIN_PPD, (cw - NAME_W - 16) / (view.d1 - view.d0)));
  }
  const clampPpd = (ppd) => Math.min(MAX_PPD, Math.max(minPpd(), ppd));

  function setZoom(ppd, anchorX) {
    if (!G) { view.ppd = ppd; return; }
    if (anchorX === undefined) anchorX = defaultAnchor();
    ppd = clampPpd(ppd);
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
    if (view.primary < 0) return;
    if (overview()) changeDensity("normal"); // 俯瞰からは、標準の表示に戻して拡大する
    const i = view.primary; const span = Math.max(1, G.E[i] - G.S[i]);
    setZoom(Math.min(34, (cw - NAME_W) / (span * 4)));
    revealTask(i);
    sc.scrollLeft = NAME_W + (G.S[i] - view.d0) * view.ppd - NAME_W - (cw - NAME_W) / 3;
  }

  function goToday() {
    if (G) { sc.scrollLeft = NAME_W + (G.data.today - view.d0) * view.ppd - NAME_W - (cw - NAME_W) / 3; schedule(); }
  }

  // ---- 営業日（ドラッグ中の見込み。そのチームの休業日・土日・祝日・全チーム共通の休業日を飛ばして数える）-----------
  const isWork = (d, team) => !isOffDay(d) && !(G.teamHolidays.get(team) || EMPTY).has(d);
  function snapWork(d, team) { while (!isWork(d, team)) d++; return d; }
  function shiftWork(d, n, team) {
    d = snapWork(d, team);
    const step = n < 0 ? -1 : 1;
    for (let k = Math.abs(n); k > 0;) { d += step; if (isWork(d, team)) k--; }
    return d;
  }
  function diffWork(a, b, team) {
    a = snapWork(a, team); b = snapWork(b, team);
    let n = 0; const step = b >= a ? 1 : -1;
    for (let d = a; d !== b; d += step) if (isWork(d + (step > 0 ? 1 : 0), team)) n += step;
    return n;
  }
  function countWork(s, e, team) { let n = 0; for (let d = s; d < e; d++) if (isWork(d, team)) n++; return n; }
  const mmdd = (d) => iso(d).slice(5).replace("-", "/");

  // ---- ドラッグ（Shift／Alt を押しながら。移動と期間の伸縮） ---------------------------------------
  function modifierDown(e) { return getModifier() === "alt" ? e.altKey : e.shiftKey; }

  function dragPlan(px) {
    const d = view.drag; const i = d.i;
    const dd = Math.round((px - d.x0) / view.ppd);
    if (d.mode === "move") {
      const n = diffWork(G.S[i], G.S[i] + dd, G.T[i]); // 掴んだバーのチームの営業日で数える
      return { n, text: movingText(n) };
    }
    const ne = Math.max(G.S[i] + 1, G.E[i] + dd);
    const days = Math.max(1, countWork(G.S[i], ne, G.T[i]));
    return { ne, days, text: tr("{days}営業日（{date} まで）", { days, date: mmdd(ne - 1) }) };
  }

  // 先行タスクの完了（SS なら開始）より前に置こうとしているときだけ出す注意書き。拒否はしない
  function predecessorWarning(i, newStart) {
    for (const [p, ss] of G.hintPreds[i]) {
      if (newStart < (ss ? G.S[p] : G.E[p])) {
        const task = G.data.names[G.data.tasks.n[p]];
        return "\n⚠ " + (ss ? tr("先行タスク「{task}」の開始より前です", { task }) : tr("先行タスク「{task}」の完了より前です", { task }));
      }
    }
    return "";
  }

  function movingText(n) {
    const sign = n >= 0 ? `+${n}` : `${n}`;
    const targets = d_movable();
    const skipped = view.selection.size - targets.length;
    const note = skipped ? `\n${tr("進行中・完了の{n}件は動かしません", { n: skipped })}` : "";
    if (targets.length > 1) return tr("{n}件を {shift}営業日", { n: targets.length, shift: sign }) + note;
    const i = targets[0];
    const ns = shiftWork(G.S[i], n, G.T[i]);
    return `${mmdd(G.S[i])} → ${mmdd(ns)} (${tr("{shift}営業日", { shift: sign })})${note}${predecessorWarning(i, ns)}`;
  }

  // 動かせるタスク（選択中の、進行中・完了でないもの）
  function d_movable() { return [...view.selection].filter((i) => G.ST[i] === 0); }

  function drawDrag(X, yTop) {
    const d = view.drag;
    if (!d || !d.moved || d.blocked) return;
    const plan = dragPlan(d.px);
    ctx.setLineDash([4, 3]); ctx.lineWidth = 2; ctx.strokeStyle = C.accent;
    const shadows = d.mode === "move" ? d_movable().map((i) => [i, shiftWork(G.S[i], plan.n, G.T[i])]) : [[d.i, G.S[d.i]]];
    for (const [i, ns] of shadows) {
      const y = barY(i, yTop); if (y == null) continue;
      const len = d.mode === "move" ? G.E[i] - G.S[i] : plan.ne - G.S[i];
      ctx.globalAlpha = 0.5; ctx.fillStyle = G.data.teams[G.T[i]].color;
      ctx.beginPath(); ctx.roundRect(X(ns), y, Math.max(2, len * view.ppd - 1), BAR, RADIUS); ctx.fill(); ctx.globalAlpha = 1;
      ctx.stroke();
    }
    ctx.setLineDash([]);
  }

  // ---- マウス・ホイール ----------------------------------------------------------------------
  const local = (e) => { const r = sc.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; };
  const nearEnd = (i, px) => { const x2 = NAME_W + (G.E[i] - view.d0) * view.ppd - sc.scrollLeft; return Math.abs(px - x2) <= 6 && x2 - (NAME_W + (G.S[i] - view.d0) * view.ppd - sc.scrollLeft) > 12; };

  function cursorFor(h, e, px) {
    if (!h || h.i === undefined) return "default";
    if (!modifierDown(e)) return "pointer";
    if (G.ST[h.i] > 0) return "not-allowed";
    return nearEnd(h.i, px) ? "ew-resize" : "grab";
  }

  let lastEvent = { shiftKey: false, altKey: false };
  sc.addEventListener("mousemove", (e) => {
    lastEvent = e;
    const [px, py] = local(e);
    if (view.pan) { sc.scrollLeft = view.pan.sl - (e.clientX - view.pan.x); sc.scrollTop = view.pan.st - (e.clientY - view.pan.y); return; }
    if (view.drag) {
      const d = view.drag; d.px = px;
      if (!d.moved && Math.abs(px - d.x0) > 3) { // 押したまま少し動かした時点で始まる
        d.moved = true;
        if (!view.selection.has(d.i)) setSelection([d.i]);
      }
      if (d.moved) {
        tip.textContent = d.blocked ? tr("進行中・完了のタスクは動かせません（状態を未着手に戻すと動かせます）") : dragPlan(px).text;
        tip.hidden = false; placeTip(px, py); schedule();
      }
      return;
    }
    if (view.band) { view.band.x1 = px; view.band.y1 = py; schedule(); return; }
    if (!G || px > sc.clientWidth || py > sc.clientHeight) return;
    const end = (view.hiddenEnds || []).find((p) => Math.hypot(p.x - px, p.y - py) <= 6);
    if (end) { // 絞り込みで隠れている相手の白い丸
      const job = G.data.jobs[G.J[end.task]].name; const task = G.data.names[G.data.tasks.n[end.task]];
      tip.textContent = tr("{job} / {task}（絞り込みで非表示）", { job, task }); tip.hidden = false; placeTip(px, py);
      sc.style.cursor = "default"; if (view.hover >= 0) { view.hover = -1; schedule(); } return;
    }
    const h = hit(px, py);
    const i = h && h.i !== undefined ? h.i : -1;
    if (overview()) { // 俯瞰: ジョブの行の上で、ジョブの名前・期間・遅れを出し、そのジョブと依存でつながるジョブを強調する
      sc.style.cursor = h && h.job !== undefined ? "pointer" : "default";
      const hj = h && h.job !== undefined ? h.job : -1;
      if (hj !== view.hoverJob) { view.hoverJob = hj; schedule(); }
      if (h && h.job !== undefined) { tip.textContent = jobTipText(h.job); tip.hidden = false; placeTip(px, py); } else tip.hidden = true;
      return;
    }
    sc.style.cursor = cursorFor(h, e, px);
    if (i !== view.hover) { view.hover = i; schedule(); }
    if (i >= 0) showTip(i, px, py); else tip.hidden = true;
  });
  sc.addEventListener("mouseleave", () => {
    if (!view.drag) tip.hidden = true;
    if (view.hover >= 0 || view.hoverJob >= 0) { view.hover = -1; view.hoverJob = -1; schedule(); }
  });
  // ダブルクリック: バーの上なら、そのタスクの編集（右の欄）を開く
  sc.addEventListener("dblclick", (e) => {
    if (!G) return;
    const [px, py] = local(e);
    const h = hit(px, py);
    if (h && h.i !== undefined) onOpen(h.i);
    else if (overview() && h && h.job !== undefined) { // 俯瞰: そのジョブを標準の表示で見せる
      const all = G.byJob[h.job].filter((k) => G.vis[k]);
      view.primary = all[0]; setSelection(all); changeDensity("normal"); zoomToSelection();
    }
  });
  sc.addEventListener("mousedown", (e) => {
    if (!G) return;
    const [px, py] = local(e);
    if (px > sc.clientWidth || py > sc.clientHeight) return; // スクロールバーの上
    // 下の preventDefault（文字の選択・ドラッグを防ぐ）は、フォーカスの移動も止めてしまう。
    // そのままだと、前に触った欄（プルダウン・検索・右の欄の入力など）にフォーカスが残り、A・F のキーが届かない。
    // 図をクリックしたら、その欄からフォーカスを外す（入力中の欄は、ここで保存される）
    const active = document.activeElement;
    if (active && active !== document.body && !sc.contains(active) && active.blur) active.blur();
    if (e.button === 1) { // 中ボタンで移動
      view.pan = { x: e.clientX, y: e.clientY, sl: sc.scrollLeft, st: sc.scrollTop }; sc.classList.add("panning"); e.preventDefault(); return;
    }
    if (e.button !== 0) return;
    onBodyPressed();
    const h = hit(px, py);
    if (h && h.i !== undefined) {
      if (modifierDown(e)) { // 掴む（動かさずに離せば、選択に加える）
        view.drag = { i: h.i, mode: G.ST[h.i] === 0 && nearEnd(h.i, px) ? "resize" : "move", x0: px, px, moved: false, blocked: G.ST[h.i] > 0 };
        if (view.drag.mode === "resize" && view.selection.size > 1 && view.selection.has(h.i)) view.drag.mode = "resize";
      } else if (e.ctrlKey || e.metaKey) toggleSelect(h.i);
      else setSelection([h.i]);
    } else if (overview() && h && h.job !== undefined) { // 俯瞰: クリックでそのジョブの全タスクを選ぶ（Ctrl で追加・外す）
      const all = G.byJob[h.job].filter((k) => G.vis[k]);
      if (e.ctrlKey || e.metaKey) {
        const next = new Set(view.selection);
        if (all.every((k) => next.has(k))) all.forEach((k) => next.delete(k)); else all.forEach((k) => next.add(k));
        view.primary = all[0]; setSelection([...next]);
      } else { view.primary = all[0]; setSelection(all); }
    } else if (px >= NAME_W && py >= HEAD_H) {
      view.band = { x0: px, y0: py, x1: px, y1: py, ctrl: e.ctrlKey || e.metaKey };
    } else if (px < NAME_W && py >= HEAD_H) { // ジョブ名: そのジョブの全タスク（Ctrl で追加。すべて選ばれていれば外す）
      const r = rowAt(py - HEAD_H + sc.scrollTop);
      if (r >= 0) {
        const all = G.byJob[view.rows[r]].filter((i) => G.vis[i]);
        if (e.ctrlKey || e.metaKey) {
          const next = new Set(view.selection);
          if (all.every((i) => next.has(i))) all.forEach((i) => next.delete(i)); else all.forEach((i) => next.add(i));
          view.primary = all[0]; setSelection([...next]);
        } else { view.primary = all[0]; setSelection(all, { reveal: true }); }
      }
    }
    e.preventDefault();
  });

  function selectBand(b) {
    const x0 = Math.min(b.x0, b.x1); const x1 = Math.max(b.x0, b.x1); const y0 = Math.min(b.y0, b.y1); const y1 = Math.max(b.y0, b.y1);
    const hits = [];
    for (let r = 0; r < view.rows.length; r++) {
      const top = HEAD_H + view.rowTop[r] - sc.scrollTop; const bottom = HEAD_H + view.rowTop[r + 1] - sc.scrollTop;
      if (bottom < y0 || top > y1) continue;
      for (const i of G.byJob[view.rows[r]]) {
        if (!G.vis[i]) continue;
        const by = barY(i, (rr) => HEAD_H + view.rowTop[rr] - sc.scrollTop); if (by == null) continue;
        const bx1 = NAME_W + (G.S[i] - view.d0) * view.ppd - sc.scrollLeft; const bx2 = NAME_W + (G.E[i] - view.d0) * view.ppd - sc.scrollLeft;
        if (bx2 >= x0 && bx1 <= x1 && by + BAR >= y0 && by <= y1) hits.push(i);
      }
    }
    return b.ctrl ? [...new Set([...view.selection, ...hits])] : hits;
  }

  // 右クリックは選択を変えない（複数選択したままメニューを使える）。ただし選ばれていないバーを右クリックしたときは、
  // そのバーだけを選んでからメニューを出す。何も無い所でも、選択中のタスクへのメニューを出す
  sc.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    if (!G) return;
    const [px, py] = local(e);
    const h = hit(px, py);
    if (h && h.i !== undefined && !view.selection.has(h.i)) setSelection([h.i]);
    if (view.selection.size) onContextMenu({ x: e.clientX, y: e.clientY });
  });

  const onUp = (e) => {
    if (view.pan) { view.pan = null; sc.classList.remove("panning"); return; }
    if (view.band) {
      const b = view.band; view.band = null;
      const moved = Math.abs(b.x1 - b.x0) + Math.abs(b.y1 - b.y0) > 4;
      if (moved) setSelection(selectBand(b)); else if (!b.ctrl) setSelection([]); // 空いた所をクリックしたら、選択を外す
      schedule(); return;
    }
    const d = view.drag;
    if (!d) return;
    view.drag = null; tip.hidden = true; schedule();
    if (!d.moved) { // 動かさずに離した: 今の選択を外さずに、そのバーを選択に加える
      if (!view.selection.has(d.i)) { const next = new Set(view.selection); next.add(d.i); view.primary = d.i; setSelection([...next]); }
      return;
    }
    if (d.blocked) { view.blockedNotice = true; return; }
    const plan = (() => { view.drag = d; const p = dragPlan(d.px); view.drag = null; return p; })();
    if (d.mode === "move") {
      const targets = d_movable();
      if (plan.n !== 0 && targets.length) onMove({ indices: targets, n: plan.n, skipped: view.selection.size - targets.length });
    } else if (plan.ne !== G.E[d.i]) onResize({ i: d.i, newEnd: iso(plan.ne) });
  };
  window.addEventListener("mouseup", onUp);

  const onKeyDown = (e) => {
    if (e.key === "Escape" && (view.drag || view.band)) { view.drag = null; view.band = null; tip.hidden = true; schedule(); e.stopPropagation(); }
  };
  window.addEventListener("keydown", onKeyDown, true);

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
    if (G && view.ppd < minPpd()) { view.ppd = minPpd(); resizeSpacer(); }  // 窓を狭めたとき、縮小の限度より小さい倍率のままにしない
    if (G && overview()) { layoutRows(); resizeSpacer(); } // 俯瞰: 高さに合わせて行の高さを決め直す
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
    load, setRows, select, setZoom, setDensity, get density() { return view.density; }, countWork, shiftWork, fit, zoomToSelection, goToday, describe,
    get ppd() { return view.ppd; },
    get selected() { return [...view.selection]; },
    get primary() { return view.primary; },
    setSelection, toggleSelect, selectAll: () => { if (G) setSelection(view.rows.flatMap((j) => G.byJob[j].filter((i) => G.vis[i]))); },
    setHighlight(set) { view.highlight = set; schedule(); },
    get labelOptions() { return view.label; },
    dayKinds: (d) => dayKind(d),
    // 日付の範囲 [day0, day1] を幅いっぱいに表示し、タスク i の行が見える位置へ動かす（利用者ガイドの撮影用）
    showRange(day0, day1, i) {
      view.ppd = clampPpd((cw - NAME_W - 16) / (day1 - day0)); resizeSpacer();
      sc.scrollLeft = (day0 - view.d0) * view.ppd;
      if (i != null && i >= 0) { const r = view.jobRow[G.J[i]]; if (r >= 0) sc.scrollTop = Math.max(0, view.rowTop[r] - 40); }
      schedule();
    },
    // 日付（起点からの日数）の、ページ上の x 座標（利用者ガイドの注釈の位置を求める）
    pageX: (day) => sc.getBoundingClientRect().left + NAME_W + (day - view.d0) * view.ppd - sc.scrollLeft,
    get highlighted() { return [...view.highlight]; },
    get hiddenEnds() { return view.hiddenEnds || []; },
    tooltipText,
    setLabelOptions(o) { view.label = { ...view.label, ...o }; schedule(); },
    // バーの位置（スクロール領域の左上からの px）。自動テスト用
    barRect(i) {
      const r = view.jobRow[G.J[i]]; if (r < 0 || !G.vis[i]) return null;
      const x1 = NAME_W + (G.S[i] - view.d0) * view.ppd - sc.scrollLeft; const x2 = NAME_W + (G.E[i] - view.d0) * view.ppd - sc.scrollLeft;
      return { x1, x2, y: HEAD_H + view.rowTop[r] - sc.scrollTop + PAD + (LANE - BAR) / 2 + laneOf(i) * LANE, h: BAR };
    },
    get rows() { return view.rows; },
    get model() { return G; },
    indexOf: (jobKey, taskKey) => (G ? G.keyIndex.get(`${jobKey}|${taskKey}`) ?? -1 : -1),
    setArrows(mode) { view.arrows = mode; schedule(); },
    setFocusTeams(set) { view.focusTeams = set; schedule(); },
    setPreviewTeam(k) { if (view.previewTeam !== k) { view.previewTeam = k; schedule(); } },
    redraw: schedule,
    scrollState: () => ({ left: sc.scrollLeft, top: sc.scrollTop }),
    restoreScroll: ({ left, top }) => { sc.scrollLeft = left; sc.scrollTop = top; },
    // 左端の日付と、一番上に見えているジョブを保つための情報
    anchor: () => (G && view.rows.length ? { day: view.d0 + sc.scrollLeft / view.ppd, job: G.data.jobs[view.rows[Math.max(0, rowAt(sc.scrollTop))]].key } : null),
    destroy() {
      resizer.disconnect(); themeWatch.disconnect(); media.removeEventListener("change", recolor);
      window.removeEventListener("mouseup", onUp); window.removeEventListener("keydown", onKeyDown, true); cancelAnimationFrame(raf);
    },
  };
}
