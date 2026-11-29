// プロジェクト分析のグラフ（SVG）。旧デスクトップ版の analysis_charts.py の置き換え。
// 積み上げ（全チーム・全ワークフロー）と単体（塗り＋折れ線、設定上限の破線）の2種類を、同じ軸・罫線・
// マイルストーンの縦線・ツールチップで描く。1点＝1期間（週次・月次・日次）で、点と点は直線で結ぶ。
import { html, useEffect, useRef, useState } from "../vendor/preact-htm.module.js";
import { tr } from "./i18n.js";

const HEIGHT = 230;
const TOP = 18;
const BOTTOM = 26;
const LEFT = 52;
const MIN_PW = 3;
const MAX_LABELS = 12;
const DAY_MS = 86400000;

const toDay = (iso) => Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10)) / DAY_MS;

function tickStep(max) {
  if (max <= 5) return 1;
  const raw = max / 5;
  for (const s of [1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000]) if (raw <= s) return s;
  return 2000;
}

// X軸のラベル: 月の変わり目に「YYYY/MM」。変わり目が3つ以下の短い計画では一定間隔で「MM/DD」
function axisLabels(periods) {
  if (!periods.length) return [];
  const starts = [];
  periods.forEach((p, i) => { if (i === 0 || p.slice(5, 7) !== periods[i - 1].slice(5, 7)) starts.push(i); });
  if (starts.length >= 4) {
    const stride = Math.max(1, Math.ceil(starts.length / MAX_LABELS));
    return starts.filter((_, k) => k % stride === 0).map((i) => [i, periods[i].slice(0, 7).replace("-", "/")]);
  }
  const stride = Math.max(1, Math.ceil(periods.length / MAX_LABELS));
  const out = [];
  for (let i = 0; i < periods.length; i += stride) out.push([i, periods[i].slice(5).replace("-", "/")]);
  return out;
}

export function periodLabel(iso, granularity) {
  if (granularity === "month") return iso.slice(0, 7).replace("-", "/");
  if (granularity === "week") return tr("{date} の週", { date: iso.replaceAll("-", "/") });
  return iso.replaceAll("-", "/");
}

/**
 * props:
 *  periods: 各期間の開始日（ISO）。granularity: week|month|day
 *  stack: [{key, name, color, values}]（先頭が一番上）または null。totals: 積み上げの合計
 *  single: {color, values, capacity|null}（単体のとき）
 *  markers: [{name, date}]。peakText: 合計が最大の期間に添える文言
 *  tipStack(name, values) / tipTotal(i) / tipSingle(i): ツールチップの文言
 *  initialPeriods: 日次のとき最初に見せる期間数（全体を横スクロールで見られる）
 */
export function AnalysisChart({ periods, granularity, stack, totals, single, markers, peakText, tipStack, tipTotal, tipSingle, initialPeriods }) {
  const box = useRef(null);
  const [width, setWidth] = useState(0);
  const [tip, setTip] = useState(null);
  useEffect(() => {
    const el = box.current;
    if (!el) return undefined;
    const measure = () => setWidth(el.clientWidth);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const n = periods.length;
  const avail = Math.max(120, width - LEFT - 14);
  // 全期間を幅に収める。日次で長いときだけ、先頭の initialPeriods 日ぶんを幅に合わせ、残りは横スクロール
  const fitCount = initialPeriods && n > initialPeriods ? initialPeriods : n;
  const PAD = 26; // ラベルが端で切れないための余白
  const pw = Math.max(MIN_PW, (avail - 2 * PAD) / Math.max(1, fitCount - 1 || 1));
  const plotW = Math.max(avail, (n - 1) * pw + 2 * PAD);
  const xOf = (i) => PAD + i * pw;
  // 値の最大（積み上げは合計、単体は値と上限の大きいほう）。日次の初期表示は、見えている範囲の最大に合わせる
  let maxValue = 0;
  const visibleEnd = fitCount < n ? fitCount : n;
  const upTo = (arr) => arr.slice(0, visibleEnd).reduce((m, v) => (v != null && v > m ? v : m), 0);
  if (stack) maxValue = upTo(totals); else { maxValue = upTo(single.values); if (single.capacity) maxValue = Math.max(maxValue, upTo(single.capacity)); }
  const step = tickStep(maxValue);
  const top = Math.max(step, Math.ceil(maxValue / step) * step);
  const yOf = (v) => TOP + HEIGHT - (v / top) * HEIGHT;
  const ticks = []; for (let v = 0; v <= top; v += step) ticks.push(v);

  // マイルストーンの縦線（期間の途中に置く）
  const xOfDate = (iso) => {
    const d = toDay(iso); let k = -1;
    for (let i = 0; i < n; i++) { if (toDay(periods[i]) <= d) k = i; else break; }
    if (k < 0 || k > n - 1) return null;
    const next = k + 1 < n ? toDay(periods[k + 1]) : (granularity === "month" ? toDay(periods[k]) + 31 : toDay(periods[k]) + (granularity === "week" ? 7 : 1));
    const frac = (d - toDay(periods[k])) / Math.max(1, next - toDay(periods[k]));
    return xOf(k + frac);
  };

  // 積み上げの帯（凡例の先頭が一番上＝下から積む順は逆）
  const bands = [];
  if (stack) {
    const cum = new Array(n).fill(0);
    for (const s of [...stack].reverse()) {
      const lower = cum.slice();
      for (let i = 0; i < n; i++) cum[i] += s.values[i] || 0;
      if (!s.values.some((v) => v > 0)) continue;
      const topPts = cum.map((v, i) => `${xOf(i)},${yOf(v)}`);
      const lowPts = lower.map((v, i) => `${xOf(i)},${yOf(v)}`).reverse();
      bands.push({ s, d: `M${topPts.join("L")}L${lowPts.join("L")}Z`, lower, upper: cum.slice() });
    }
  }

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect();
    const px = e.clientX - r.left; const py = e.clientY - r.top;
    const i = Math.max(0, Math.min(n - 1, Math.round((px - PAD) / pw)));
    let text;
    if (stack) {
      const v = TOP + HEIGHT - py; const value = (v / HEIGHT) * top;
      const hit = bands.find((b) => value >= b.lower[i] && value <= b.upper[i] && b.upper[i] > b.lower[i]);
      text = hit ? tipStack(hit.s.name, hit.s.values) : tipTotal(i);
    } else text = tipSingle(i);
    setTip({ x: px + 12, y: py + 14, text });
  };

  const labels = axisLabels(periods);
  const svgH = TOP + HEIGHT + BOTTOM;
  return html`<div class="achart" ref=${box}>
    <svg class="achart-axis" width=${LEFT} height=${svgH} aria-hidden="true">
      ${ticks.map((v) => html`<text x=${LEFT - 6} y=${yOf(v) + 4} text-anchor="end" class="alabel">${v}</text>`)}
    </svg>
    <div class="achart-scroll">
      <svg class="achart-plot" width=${plotW} height=${svgH} role="img" onMouseMove=${onMove} onMouseLeave=${() => setTip(null)}>
        ${ticks.map((v) => html`<line x1="0" x2=${plotW} y1=${yOf(v)} y2=${yOf(v)} class="agrid" />`)}
        ${labels.map(([i, text]) => html`<g key=${i}><line x1=${xOf(i)} x2=${xOf(i)} y1=${TOP} y2=${TOP + HEIGHT} class="agrid light" />
          <text x=${xOf(i)} y=${TOP + HEIGHT + 16} text-anchor="middle" class="alabel">${text}</text></g>`)}
        ${bands.map((b) => html`<path d=${b.d} fill=${b.s.color} class="aband" />`)}
        ${single && html`<path d=${`M${xOf(0)},${yOf(0)}L${single.values.map((v, i) => `${xOf(i)},${yOf(v)}`).join("L")}L${xOf(n - 1)},${yOf(0)}Z`}
          fill=${single.color} fill-opacity="0.35" />`}
        ${single && html`<polyline points=${single.values.map((v, i) => `${xOf(i)},${yOf(v)}`).join(" ")} fill="none" stroke=${single.color} stroke-width="2" />`}
        ${single && single.capacity && capacityRuns(single.capacity).map(([a, b, v]) => html`<line x1=${xOf(a)} x2=${xOf(Math.min(n - 1, b + 1))} y1=${yOf(v)} y2=${yOf(v)}
          class="acap" />`)}
        ${markers.map((m, k) => { const x = xOfDate(m.date); return x == null ? null : html`<g key=${m.name + k}>
          <line x1=${x} x2=${x} y1=${TOP} y2=${TOP + HEIGHT} class="ams" />
          <text x=${x + 3} y=${TOP + 10 + (k % 2) * 11} class="amslabel">${m.name}</text></g>`; })}
        ${stack && peakText && totals.length > 0 && Math.max(...totals) > 0 && html`<g><line x1=${xOf(totals.indexOf(Math.max(...totals)))} x2=${xOf(totals.indexOf(Math.max(...totals)))} y1=${TOP} y2=${TOP + HEIGHT} class="apeak" />
          <text x=${xOf(totals.indexOf(Math.max(...totals))) + 3} y=${TOP + 34} class="apeaklabel">${peakText}</text></g>`}
      </svg>
      ${tip && html`<div class="achart-tip" style=${{ left: tip.x + "px", top: tip.y + "px" }}>${tip.text}</div>`}
    </div>
  </div>`;
}

// 値が同じ区間のまとめ（上限の破線。None の週は描かない）
function capacityRuns(values) {
  const runs = []; let start = null;
  values.forEach((v, i) => {
    if (start !== null && values[start] !== v) { runs.push([start, i - 1, values[start]]); start = null; }
    if (v != null && start === null) start = i;
  });
  if (start !== null) runs.push([start, values.length - 1, values[start]]);
  return runs;
}
