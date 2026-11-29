// プロジェクト分析タブ（旧デスクトップ版の tab_analysis.py の置き換え）。日程の結果を要約して見せるだけの表示専用タブ。
// 状況表示・KPIタイル6枚・サブタブ（マイルストーン／チーム／ワークフロー）の3段。集計は Python 側
// （webapp/analysis.py）で済ませて1回で受け取り、グラフは SVG（analysis_chart.js）で描く。
// サブタブ・内訳・粒度・表で選んだ行は state.analysis に持ち、Undo/Redo で戻す UI 状態に含める。
import { html, useEffect, useState } from "../vendor/preact-htm.module.js";
import { call, onEvent } from "./bridge.js";
import { showError } from "./actions.js";
import { AnalysisChart, periodLabel } from "./analysis_chart.js";
import { tr } from "./i18n.js";
import { state, update, useStore } from "./store.js";
import { Select } from "./tab_jobs.js";
import { Icon } from "./icons.js";

const DAILY_INITIAL = 90;
const GREY = "#cbc9c2";

function fmt(n) { return Number(n).toLocaleString("en-US"); }

// tone: "ok"（問題なし）/ "alert"（要注意）/ 無し（どちらでもない）
function Tile({ title, value, sub, alert, icon, tone }) {
  const t = alert ? "alert" : tone || "";
  return html`<div class=${"kpi-tile " + t}>
    <div class="kpi-head"><span class="kpi-icon"><${Icon} name=${icon} size=${15} /></span><span class="kpi-title">${title}</span></div>
    <div class=${"kpi-value" + (alert ? " alert" : "")}>${value}</div><div class="kpi-sub">${sub}</div></div>`;
}

function Kpis({ k }) {
  const margin = k.milestone_margin_days;
  const marginText = margin == null ? "" : margin >= 0
    ? tr("最終マイルストーンまで{margin}日の余裕", { margin }) : tr("最終マイルストーンを{value}日超過", { value: -margin });
  // 計画期間は省略せず、狭いときは「開始 →」と「終了」の間で折り返す
  const ym = (d) => d.slice(0, 7).replace("-", "/");
  const period = k.project_start && k.plan_end
    ? html`<span class="kpi-period"><span>${ym(k.project_start)} →</span> <span>${ym(k.plan_end)}</span></span>` : "—";
  return html`<div class="kpi-row">
    <${Tile} icon="layers" title=${tr("規模")} value=${tr("{jobs} ジョブ", { jobs: fmt(k.jobs) })} sub=${tr("{tasks} タスク", { tasks: fmt(k.tasks) })} />
    <${Tile} icon="calendar" title=${tr("計画期間")} value=${period} sub=${marginText} alert=${margin != null && margin < 0} tone=${margin != null && margin >= 0 ? "ok" : ""} />
    <${Tile} icon="check" title=${tr("タスクの状態")} value=${tr("{done} 完了", { done: fmt(k.done) })}
      sub=${tr("進行中 {in_progress} / 未着手 {not_started}", { in_progress: fmt(k.in_progress), not_started: fmt(k.not_started) })} />
    <${Tile} icon="analysis" title=${tr("同時タスク数のピーク")} value=${k.peak_month ? tr("{peak} 本", { peak: fmt(k.peak) }) : "—"}
      sub=${k.peak_month ? tr("全チーム合計 / {peak_month}", { peak_month: k.peak_month.replace("-", "/") }) : ""} />
    <${Tile} icon="flag" tone="ok" title=${tr("締切に間に合わないタスク")} value=${tr("{overrun_tasks} 件", { overrun_tasks: fmt(k.overrun_tasks) })}
      sub=${tr("{overrun_jobs} ジョブ / 最大 {max_overrun_days}日超過", { overrun_jobs: fmt(k.overrun_jobs), max_overrun_days: k.max_overrun_days })} alert=${k.overrun_tasks > 0} />
    <${Tile} icon="pin" tone="ok" title=${tr("開始固定日の違反")} value=${tr("{start_pin_violations} 件", { start_pin_violations: k.start_pin_violations })}
      sub=${k.start_pin_violations === 0 ? tr("固定と依存の矛盾なし") : tr("固定日どおりに配置できていません")} alert=${k.start_pin_violations > 0} />
  </div>`;
}

// 列: {label, cell(row), alert(row), bar(row), hasBar}。見出しは中央。セルは、名前の列と棒のある列（bar・hasBar: 自前で棒を描く列）は左、ほかは中央に寄せる。bar があれば、セルの後ろに値の大きさの棒を薄く描く
// （最大は合計の行〈boldFirst〉を除いた行で求める）。0・「—」のセルは薄く出す
function Table({ columns, rows, selected, onSelect, rowKey, boldFirst }) {
  const body = boldFirst ? rows.slice(1) : rows;
  const maxOf = (c) => Math.max(1, ...body.map((r) => Number(c.bar(r)) || 0));
  const maxes = columns.map((c) => (c.bar ? maxOf(c) : 0));
  // 列の幅: 最初の列（名前）だけ広く、残りは同じ幅にそろえる（table-layout: fixed）。列が多いときは横にスクロールする
  return html`<div class="atable-wrap"><table class="atable" style=${{ minWidth: `${180 + 96 * (columns.length - 1)}px` }}>
    <colgroup><col class="first" />${columns.slice(1).map(() => html`<col />`)}</colgroup>
    <thead><tr>${columns.map((c) => html`<th title=${c.label}>${c.label}</th>`)}</tr></thead>
    <tbody>${rows.map((r, i) => html`<tr key=${i} class=${(onSelect ? "selectable " : "") + (selected === (rowKey ? rowKey(r) : i) ? "selected " : "") + (boldFirst && i === 0 ? "bold" : "")}
      onClick=${() => onSelect && onSelect(rowKey ? rowKey(r) : i)}>
      ${columns.map((c, ci) => {
        const text = c.cell(r);
        const muted = text === "—" || text === "0";
        const showBar = c.bar && !(boldFirst && i === 0);
        return html`<td title=${typeof text === "string" ? text : null} class=${(ci > 0 && !c.bar && !c.hasBar ? "c " : "") + (c.alert && c.alert(r) ? "alert " : "") + (muted ? "muted " : "") + (showBar ? "has-bar" : "")}>
          ${showBar && html`<span class="cbar" style=${{ width: `${(100 * (Number(c.bar(r)) || 0)) / maxes[ci]}%` }}></span>`}<span class="cval">${text}</span></td>`;
      })}</tr>`)}</tbody>
  </table></div>`;
}

// グラフのカード（題・グラフ・凡例をひとまとめに）
function ChartCard({ title, chart, legend }) {
  return html`<div class="chart-card">
    <div class="achart-title">${title}</div>
    ${chart}
    ${legend}
  </div>`;
}

const dash = (n) => (n ? fmt(n) : "—");

function Legend({ names, colors }) {
  return html`<div class="alegend">${Object.entries(names).map(([k, name]) => html`<span key=${k}><i style=${{ background: colors[k] || GREY }}></i>${name}</span>`)}</div>`;
}

function MilestoneSection({ d, a, setA }) {
  const m = d.milestones;
  const modes = [["all", tr("全体")], ["team", tr("チーム別")], ["workflow", tr("ワークフロー別")]];
  const dateText = (v) => v || "—";
  const columns = [
    { label: tr("マイルストーン"), cell: (r) => r.name },
    { label: tr("進捗"), cell: (r) => html`<span class="pbar"><i style=${{ width: `${Math.min(100, Math.max(0, r.progress))}%` }}></i></span>${r.progress}%`, hasBar: true },
    { label: tr("締切日"), cell: (r) => dateText(r.due) },
    { label: tr("最終終了日"), cell: (r) => dateText(r.last_end) },
    { label: tr("スラック"), cell: (r) => (r.slack == null ? "—" : r.slack >= 0 ? tr("+{slack}日", { slack: r.slack }) : tr("{slack}日", { slack: r.slack })), alert: (r) => r.slack != null && r.slack < 0 },
    { label: tr("超過"), cell: (r) => dash(r.overrun), alert: (r) => r.overrun > 0 },
    { label: tr("ジョブ"), cell: (r) => fmt(r.jobs) },
    { label: tr("タスク"), cell: (r) => fmt(r.tasks) },
    { label: tr("完了"), cell: (r) => fmt(r.done) },
    { label: tr("進行中"), cell: (r) => fmt(r.in_progress) },
    { label: tr("未着手"), cell: (r) => fmt(r.not_started) },
  ];
  let hint = tr("ジョブ件数は延べ（1ジョブが複数マイルストーンにまたがりうる）");
  if (m.empty_target) hint = tr("選択中の対象にはタスクがありません（締切に対する判定・内訳・進捗は空欄/0になります）。") + hint;
  return html`<div class="asection">
    <div class="atoolbar"><span>${tr("内訳")}</span>
      <div class="seg" role="group">${modes.map(([key, label]) => html`<button class=${"btn small" + (a.breakdown === key ? " active" : "")} aria-pressed=${a.breakdown === key}
        onClick=${() => setA({ breakdown: key })}>${label}</button>`)}</div>
      ${a.breakdown !== "all" && html`<${Select} className="dimension" value=${m.selected} options=${m.targets.map((t) => ({ value: t.id, label: t.name }))}
        onChange=${(v) => setA(a.breakdown === "team" ? { team: v } : { workflow: v })} />`}</div>
    <${Table} columns=${columns} rows=${m.rows} />
    <p class="hint">${hint}</p></div>`;
}

function TeamSection({ d, a, setA }) {
  const t = d.teams;
  const ids = t.rows.map((r) => r.team_id);
  const sel = ids.includes(a.teamRow) ? a.teamRow : null;
  const columns = [
    { label: tr("チーム"), cell: (r) => r.name },
    { label: tr("ピーク"), cell: (r) => dash(r.peak), bar: (r) => r.peak },
    { label: tr("ピーク時期"), cell: (r) => (r.peak_month ? r.peak_month.replace("-", "/") : "—") },
    { label: tr("上限に張り付いた日数"), cell: (r) => (r.pinned_days != null ? fmt(r.pinned_days) : "—"), bar: (r) => r.pinned_days },
    { label: tr("タスク件数"), cell: (r) => fmt(r.tasks), bar: (r) => r.tasks },
    { label: tr("押し出された件数"), cell: (r) => dash(r.resource_adjusted) },
    { label: tr("超過件数"), cell: (r) => dash(r.overrun), alert: (r) => r.overrun > 0 },
  ];
  const stackNames = Object.fromEntries(Object.entries(t.names));
  let chart = null; let title = "";
  if (t.weeks.length) {
    const common = { periods: t.weeks, granularity: "week", markers: d.markers };
    if (sel == null) {
      title = tr("同時タスク数の推移（チーム別・積み上げ）");
      const maxTotal = Math.max(...t.totals);
      chart = html`<${AnalysisChart} ...${common} totals=${t.totals}
        stack=${Object.keys(stackNames).map((k) => ({ key: k, name: stackNames[k], color: t.colors[k] || GREY, values: t.breakdown[k] }))}
        peakText=${tr("全チーム合計のピーク {max_value:,} 本", { max_value: maxTotal })}
        tipStack=${(name, values) => tr("{name}\nピーク {values} 本", { name, values: Math.max(...values) })}
        tipTotal=${(i) => tr("{week_start}\n同時タスク数 合計 {value:,} 本", { week_start: periodLabel(t.weeks[i], "week"), value: t.totals[i] })} />`;
    } else {
      title = tr("同時タスク数の推移: {name}（塗り＝同時タスク数 / 破線＝設定上限）", { name: t.names[sel] || sel });
      const values = t.concurrency[sel] || []; const capacity = t.capacity[sel] || [];
      chart = html`<${AnalysisChart} ...${common} single=${{ color: t.colors[sel] || GREY, values, capacity }}
        tipSingle=${(i) => tr("{week_start}\n同時 {value} 本{cap_text}", { week_start: periodLabel(t.weeks[i], "week"), value: values[i],
          cap_text: capacity[i] != null ? tr("\n上限 {cap} 本", { cap: capacity[i] }) : tr("\n上限 指定なし") })} />`;
    }
  }
  return html`<div class="asection">
    <${Table} columns=${columns} rows=${t.rows} rowKey=${(r) => r.team_id} selected=${sel} boldFirst=${true} onSelect=${(id) => setA({ teamRow: id })} />
    <${ChartCard} title=${chart ? title : tr("表の行を選択すると、同時タスク数の推移を表示します。")} chart=${chart}
      legend=${chart && sel == null && html`<${Legend} names=${stackNames} colors=${t.colors} />`} /></div>`;
}

function WorkflowSection({ d, a, setA }) {
  const w = d.workflows;
  const ids = w.rows.map((r) => r.workflow_id);
  const sel = ids.includes(a.workflowRow) ? a.workflowRow : null;
  const grans = [["month", tr("月次")], ["week", tr("週次")], ["day", tr("日次")]];
  const columns = [
    { label: tr("ワークフロー"), cell: (r) => r.name },
    { label: tr("ジョブ件数"), cell: (r) => fmt(r.jobs), bar: (r) => r.jobs },
    { label: tr("タスク件数"), cell: (r) => fmt(r.tasks), bar: (r) => r.tasks },
    { label: tr("ジョブ所要期間の中央値"), cell: (r) => (r.median_duration_days == null ? "—" : tr("{median:g} 日", { median: r.median_duration_days })) },
    { label: tr("超過件数"), cell: (r) => dash(r.overrun), alert: (r) => r.overrun > 0 },
  ];
  let chart = null; let title = "";
  if (w.periods.length) {
    const g = a.granularity;
    const common = { periods: w.periods, granularity: g, markers: d.markers, initialPeriods: g === "day" ? DAILY_INITIAL : null };
    if (sel == null) {
      title = tr("縦軸＝稼働タスク件数（その期間に1日でも走っているタスクの本数）");
      chart = html`<${AnalysisChart} ...${common} totals=${w.totals}
        stack=${Object.keys(w.names).map((k) => ({ key: k, name: w.names[k], color: w.colors[k] || GREY, values: w.series[k] }))}
        peakText=${tr("稼働タスク件数のピーク {max_value:,} 件", { max_value: Math.max(...w.totals) })}
        tipStack=${(name, values) => tr("{name}\n最大 {values} 件", { name, values: Math.max(...values) })}
        tipTotal=${(i) => tr("{period_start}\n稼働タスク件数 合計 {value:,} 件", { period_start: periodLabel(w.periods[i], g), value: w.totals[i] })} />`;
    } else {
      title = tr("稼働タスク件数の推移: {name}", { name: w.names[sel] || sel });
      const values = w.series[sel] || [];
      chart = html`<${AnalysisChart} ...${common} single=${{ color: w.colors[sel] || GREY, values, capacity: null }}
        tipSingle=${(i) => tr("{period_start}\n稼働タスク件数 {value:,} 件", { period_start: periodLabel(w.periods[i], g), value: values[i] })} />`;
    }
  }
  return html`<div class="asection">
    <div class="atoolbar"><span>${tr("粒度")}</span>
      <div class="seg" role="group">${grans.map(([key, label]) => html`<button class=${"btn small" + (a.granularity === key ? " active" : "")} aria-pressed=${a.granularity === key}
        onClick=${() => setA({ granularity: key })}>${label}</button>`)}</div></div>
    <${Table} columns=${columns} rows=${w.rows} rowKey=${(r) => r.workflow_id} selected=${sel} boldFirst=${true} onSelect=${(id) => setA({ workflowRow: id })} />
    <${ChartCard} title=${chart ? title : tr("表の行を選択すると、稼働タスク件数の推移を表示します。")} chart=${chart}
      legend=${chart && sel == null && html`<${Legend} names=${w.names} colors=${w.colors} />`} /></div>`;
}

export function AnalysisTab() {
  const s = useStore();
  const a = s.analysis;
  const [data, setData] = useState(null);
  const [tick, setTick] = useState(0);
  const setA = (patch) => update({ analysis: { ...state.analysis, ...patch } });

  useEffect(() => onEvent((e) => { if (e.type === "schedule_updated") setTick((n) => n + 1); }), []);

  useEffect(() => {
    let live = true;
    call("analysis_view", [a.breakdown, a.team, a.workflow, a.granularity]).then((r) => {
      if (!live) return;
      // 計算中・古いときは、前の内容を残す（エラーのときだけ捨てる）
      setData((prev) => (r.state === "fresh" ? r : r.state === "error" ? { ...r } : { ...(prev || {}), state: r.state, message: r.message }));
      if (r.state === "stale") call("request_schedule").catch(() => {});
    }).catch((e) => showError(e));
    return () => { live = false; };
  }, [a.breakdown, a.team, a.workflow, a.granularity, s.dataRevision, tick]);

  const sections = [tr("マイルストーン"), tr("チーム"), tr("ワークフロー")];
  const status = !data ? tr("スケジューリング結果を計算中です...")
    : data.state === "error" ? data.message
    : data.state === "fresh" ? tr("ガントチャートタブの計算結果を集計しています。") : tr("スケジューリング結果を計算中です...");
  const ready = data && data.kpi && data.state !== "error";
  return html`<div class="analysis">
    <div class=${"astatus" + (data && data.state === "error" ? " error" : data && data.state === "fresh" ? " fresh" : " busy")} role="status">
      ${data && data.state === "fresh" ? html`<i class="dot"></i>` : data && data.state === "error" ? null : html`<i class="spinner"></i>`}${status}</div>
    ${ready && html`<${Kpis} k=${data.kpi} />`}
    ${ready && html`<div class="asub" role="tablist">${sections.map((name, i) => html`<button role="tab" class=${"asubtab" + (a.section === i ? " active" : "")}
      aria-selected=${a.section === i} onClick=${() => setA({ section: i })}>${name}</button>`)}</div>`}
    ${ready && a.section === 0 && html`<${MilestoneSection} d=${data} a=${a} setA=${setA} />`}
    ${ready && a.section === 1 && html`<${TeamSection} d=${data} a=${a} setA=${setA} />`}
    ${ready && a.section === 2 && html`<${WorkflowSection} d=${data} a=${a} setA=${setA} />`}
  </div>`;
}
