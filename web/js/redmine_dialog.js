// Redmine 連携の画面（docs/redmine_integration_design.md §11）。処理は webapp/redmine.py。
// - 「Redmine 接続設定…」: 接続・点検・対応づけ（RedmineDialog）
// - 「Redmine のチケットを確認…」: 窓いっぱいの画面でチケットを取得して確認（RedmineReview）。設定と分けたのは、
//   チケットが数百件になると設定のダイアログの中では見られないため。後の段階の取り込み・送信の確認もここに足す
// 確認の画面は「チケットの一覧」「取り込みの確認」（段階2。Redmine へは書き込まない）「送信の確認」（段階3）を切り替える。
//
// Remi（同じ作者の Redmine クライアント）で試した作りに合わせている:
// - プロジェクトの画面の URL を入れても、接続テストが Redmine のトップのアドレスとプロジェクトに分けて欄を直す
// - 成功は短く、失敗は1行目に結果・2行目に確認すること
// - 接続先・キーを変えたら、保存の前にもう一度接続テストが要る。保存できない理由はフッターに出す
// - 保存済みのキーは、同じ Redmine にだけ使う（別のサーバーに変えたらキーを入れ直す）
import { html, useEffect, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { showDialog, showError } from "./actions.js";
import { tr } from "./i18n.js";

// 裏で動く処理（チケットの取得・送信の計画。webapp/redmine.py の _Task）を始め、終わるまで問い合わせる。
// onProgress({done, total}) で進み具合を知らせる。誤りは call() と同じ形で投げる
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function runTask(start, args, task, onProgress) {
  await call(start, args);
  for (;;) {
    await sleep(250);
    const st = await call("redmine_task_status", [task]);
    if (st.progress && onProgress) onProgress(st.progress);
    if (!st.running) {
      if (st.error) { const e = new Error(st.error.message); e.code = st.error.code; throw e; }
      return st.result;
    }
  }
}

function progressText(p) {
  if (!p || !p.done) return tr("取得しています…");
  return p.total ? tr("取得しています… {done} / {total}件", { done: p.done, total: p.total })
    : tr("取得しています… {done}件", { done: p.done });
}

// 件数が多いときは、先頭から PAGE 件ずつ描く（数万件の行を一度に描くと画面が固まるため）
const PAGE = 500;
function MoreRows({ shown, total, onMore }) {
  if (shown >= total) return "";
  return html`<div class="rm-more"><button class="btn small rm-more-btn" onClick=${onMore}>
    ${tr("さらに表示（残り {n}件）", { n: total - shown })}</button></div>`;
}

function STATE_LABELS() {
  return { not_started: tr("未着手"), in_progress: tr("進行中"), done: tr("完了") };
}
function ROLE_LABELS() {
  return { job: tr("ジョブ"), task: tr("タスク"), split: tr("分割") };
}

function checkText(c) {
  const d = c.detail || [];
  switch (c.key) {
    case "project":
      return c.level === "ok" ? tr("プロジェクト「{name}」が見つかりました。", { name: d[0] })
        : tr("プロジェクト「{name}」が見つかりません。識別子を確認してください。", { name: d[0] });
    case "categories":
      return c.level === "ok" ? tr("カテゴリがあります（チームの対応先）。")
        : tr("カテゴリがありません。チームを対応づけるには、Redmine のプロジェクトにカテゴリを作ってください。");
    case "versions":
      return c.level === "ok" ? tr("バージョンがあります（マイルストーンの対応先）。")
        : tr("バージョンがありません。マイルストーンは対応づけずに進めます。");
    case "custom_fields":
      return c.level === "ok" ? tr("連携に使うカスタムフィールドがそろっています。")
        : tr("連携に使うカスタムフィールドがありません: {names}（チケットを作る段階で必要になります）。", { names: d.join(", ") });
    case "admin":
      return tr("管理者ではないため、カスタムフィールドを確かめられません（読み取りには影響しません）。");
    default:
      return c.key;
  }
}

const MARK = { ok: "✓", warn: "!", ng: "×" };

function Checks({ checks }) {
  return html`<ul class="rm-checks">${checks.map((c) => html`<li class=${c.level} key=${c.key}>
    <span class="mark">${MARK[c.level]}</span><span>${checkText(c)}</span></li>`)}</ul>`;
}

// 対応づけ: 左がアプリ（またはRedmineのステータス）、右が選ぶ相手。onCreate があれば、対応の無い行に
// 「作る」（同じ名前で Redmine に作る）を出す
function MapTable({ title, rows, options, value, onChange, cls, onCreate }) {
  return html`<div class=${"rm-map " + cls}><div class="rm-map-title">${title}</div>
    <table class="plain"><tbody>${rows.map((r) => html`<tr key=${r.key}><td>${r.label}</td><td>
      <select value=${value[r.key] == null ? "" : String(value[r.key])}
        onChange=${(e) => onChange(r.key, e.target.value === "" ? null : (r.numeric ? Number(e.target.value) : e.target.value))}>
        ${options.map((o) => html`<option value=${o.value}>${o.label}</option>`)}
      </select></td>
      ${onCreate && html`<td class="rm-create-cell">${value[r.key] == null
        ? html`<button class="btn small rm-create-one" title=${tr("同じ名前で Redmine に作ります")}
            onClick=${() => onCreate(r.key)}>${tr("作る")}</button>` : ""}</td>`}</tr>`)}</tbody></table></div>`;
}

function Mapping({ probe, mapping, setMapping, onCreate }) {
  const set = (group) => (key, v) => setMapping({ ...mapping, [group]: { ...mapping[group], [key]: v } });
  const states = STATE_LABELS();
  const none = { value: "", label: tr("（対応づけない）") };
  return html`<div class="rm-maps">
    <${MapTable} title=${tr("Redmine のステータス → 状態")} cls="rm-map-status" value=${mapping.statuses}
      rows=${probe.statuses.map((s) => ({ key: String(s.id), label: s.name + (s.is_closed ? tr("（終了扱い）") : "") }))}
      options=${[none].concat(Object.entries(states).map(([v, label]) => ({ value: v, label })))}
      onChange=${set("statuses")} />
    <${MapTable} title=${tr("チーム → カテゴリ")} cls="rm-map-team" value=${mapping.teams}
      rows=${probe.teams.map((t) => ({ key: String(t.id), label: t.name, numeric: true }))}
      options=${[none].concat(probe.categories.map((c) => ({ value: String(c.id), label: c.name })))}
      onChange=${set("teams")} onCreate=${(k) => onCreate([Number(k)], [])} />
    <${MapTable} title=${tr("マイルストーン → バージョン")} cls="rm-map-ms" value=${mapping.milestones}
      rows=${probe.milestones.map((m) => ({ key: String(m.id), label: m.name, numeric: true }))}
      options=${[none].concat(probe.versions.map((v) => ({ value: String(v.id), label: v.name })))}
      onChange=${set("milestones")} onCreate=${(k) => onCreate([], [Number(k)])} />
  </div>`;
}

function matches(i, filter) {
  if (filter.role && i.role !== filter.role) return false;
  if (filter.state === "unmapped") { if (i.state) return false; } else if (filter.state && i.state !== filter.state) return false;
  if (filter.problems && i.state && !(i.category && !i.team && i.role !== "job")) return false;
  const q = filter.query.trim().toLowerCase();
  return !q || i.subject.toLowerCase().includes(q) || String(i.id) === q.replace(/^#/, "");
}

// チケットの一覧（読み取りだけ）
function IssuesView() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [filter, setFilter] = useState({ role: "", state: "", problems: false, query: "" });
  const [limit, setLimit] = useState(PAGE);
  const [progress, setProgress] = useState(null);
  const load = async () => {
    setLoading(true); setError(null); setProgress(null);
    try { setData(await runTask("redmine_preview", [], "preview", setProgress)); } catch (e) { setError(e.message); }
    setLoading(false);
  };
  useEffect(() => { load(); }, []);
  const set = (k, v) => { setFilter({ ...filter, [k]: v }); setLimit(PAGE); };
  const states = STATE_LABELS();
  const roles = ROLE_LABELS();
  const rows = data ? data.issues.filter((i) => matches(i, filter)) : [];
  const c = data && data.counts;
  const u = data && data.unmapped;
  return html`<div class="rm-pane">
      <div class="rm-toolbar">
        <button class="btn rm-reload" disabled=${loading} onClick=${load}>
          ${loading ? html`<i class="spinner"></i> ${progressText(progress)}` : tr("取得し直す")}</button>
        <span class="hint">${tr("Redmine には書き込みません。")}${data ? " " + data.base_url : ""}</span>
        <span class="grow"></span>
        <select class="rm-filter-role" value=${filter.role} onChange=${(e) => set("role", e.target.value)}>
          <option value="">${tr("すべての役割")}</option>
          ${Object.entries(roles).map(([k, label]) => html`<option value=${k}>${label}</option>`)}</select>
        <select class="rm-filter-state" value=${filter.state} onChange=${(e) => set("state", e.target.value)}>
          <option value="">${tr("すべての状態")}</option>
          ${Object.entries(states).map(([k, label]) => html`<option value=${k}>${label}</option>`)}
          <option value="unmapped">${tr("対応なし")}</option></select>
        <label class="rm-filter-problems"><input type="checkbox" checked=${filter.problems}
          onChange=${(e) => set("problems", e.target.checked)} /> ${tr("対応づけに問題のあるものだけ")}</label>
        <input type="search" class="rm-search" placeholder=${tr("題名・番号で探す")} value=${filter.query}
          onInput=${(e) => set("query", e.target.value)} />
      </div>
      ${error && html`<div class="rm-result error"><div><div>${tr("取得できませんでした。")}</div><div class="detail">${error}</div></div></div>`}
      ${data && html`<div class="rm-summary">
        <span class="chip-s">${tr("チケット {n}件", { n: data.total })}</span>
        ${Object.entries(c.roles).map(([k, n]) => html`<span class="chip-s" key=${k}>${roles[k]} ${n}</span>`)}
        ${Object.entries(states).map(([k, label]) => html`<span class=${"chip-s st-" + k} key=${k}>${label} ${c.states[k]}</span>`)}
        ${c.states.unmapped > 0 && html`<span class="chip-s warn">${tr("状態の対応なし {n}", { n: c.states.unmapped })}</span>`}
        ${rows.length !== data.issues.length && html`<span class="chip-s">${tr("表示 {n}件", { n: rows.length })}</span>`}
      </div>`}
      ${data && (u.statuses.length || u.categories.length || u.versions.length) ? html`<ul class="rm-unmapped">
        ${u.statuses.length > 0 && html`<li>${tr("対応づけていないステータス: {names}", { names: u.statuses.join(", ") })}</li>`}
        ${u.categories.length > 0 && html`<li>${tr("対応するチームの無いカテゴリ: {names}", { names: u.categories.join(", ") })}</li>`}
        ${u.versions.length > 0 && html`<li>${tr("対応するマイルストーンの無いバージョン: {names}", { names: u.versions.join(", ") })}</li>`}
      </ul>` : ""}
      ${data && html`<p class="hint">${tr("まだチケットとタスクを結び付けていないため、役割はチケットの親子関係から推しています（親の無いチケット＝ジョブ、その子＝タスク、さらにその下＝分割）。")}
        ${data.shown < data.total ? " " + tr("先頭の {n}件を表示しています。", { n: data.shown }) : ""}</p>`}
      ${data && html`<div class="table-scroll rm-issues"><table class="grid">
        <thead><tr><th>#</th><th>${tr("題名")}</th><th>${tr("役割")}</th><th>${tr("ステータス")}</th><th>${tr("状態")}</th>
          <th>${tr("カテゴリ → チーム")}</th><th>${tr("バージョン → マイルストーン")}</th><th>${tr("開始日")}</th><th>${tr("期日")}</th><th>${tr("担当者")}</th></tr></thead>
        <tbody>${rows.slice(0, limit).map((i) => html`<tr key=${i.id} class=${"role-" + i.role}>
          <td class="num">${i.id}</td>
          <td class="subject" style=${{ paddingLeft: `${6 + i.depth * 16}px` }}>${i.subject}</td>
          <td>${roles[i.role]}</td><td>${i.status}</td>
          <td class=${i.state ? "st-" + i.state : "warn"}>${i.state ? states[i.state] : tr("対応なし")}</td>
          <td class=${i.category && !i.team && i.role !== "job" ? "warn" : ""}>${i.category
            ? (i.team ? `${i.category} → ${i.team}` : `${i.category} → ${tr("対応なし")}`) : "—"}</td>
          <td class=${i.version && !i.milestone ? "warn" : ""}>${i.version
            ? (i.milestone ? `${i.version} → ${i.milestone}` : `${i.version} → ${tr("対応なし")}`) : "—"}</td>
          <td>${i.start_date || "—"}</td><td>${i.due_date || "—"}</td><td>${i.assigned_to || "—"}</td>
        </tr>`)}
        ${rows.length === 0 && html`<tr class="empty-row"><td colspan="10">${tr("条件に合うチケットはありません")}</td></tr>`}
        </tbody></table>
        <${MoreRows} shown=${Math.min(limit, rows.length)} total=${rows.length} onMore=${() => setLimit(limit + PAGE)} /></div>`}
    </div>`;
}

function FIELD_LABELS() {
  return { subject: tr("題名"), start_date: tr("開始日"), due_date: tr("期日"), category_id: tr("カテゴリ"),
    fixed_version_id: tr("バージョン"), plan_days: tr("計画日数") };
}
function ACTION_LABELS() {
  return { create: tr("作成"), update: tr("更新"), relink: tr("結び付け直し"), unchanged: tr("変更なし"),
    missing: tr("見つからない"), foreign: tr("別のファイルのチケット") };
}

// 送信の確認（段階3）。確定した日程と Redmine のチケットを比べ、選んだものを送る
function SendView() {
  const [plan, setPlan] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [picked, setPicked] = useState(new Set());
  const [onlyNotable, setOnlyNotable] = useState(true);
  const [confirming, setConfirming] = useState(false);
  const [results, setResults] = useState(null);   // {key: {ok, error, issue_id}}
  const [summary, setSummary] = useState(null);
  const [limit, setLimit] = useState(PAGE);
  const [progress, setProgress] = useState(null);   // 取得の進み具合
  const [sending, setSending] = useState(null);     // 送信の進み具合 { done, total, ok, ng, cancelled }
  const labels = FIELD_LABELS();
  const actions = ACTION_LABELS();
  const load = async () => {
    setLoading(true); setError(null); setResults(null); setSummary(null); setConfirming(false); setProgress(null);
    try {
      const p = await runTask("redmine_push_plan", [], "plan", setProgress);
      setPlan(p);
      setPicked(new Set(p.items.filter((i) => i.sendable).map((i) => i.key)));
    } catch (e) { setPlan(null); setError(e.message); }
    setLoading(false);
  };
  useEffect(() => { load(); }, []);
  const show = (field, v) => {
    if (v == null || v === "") return "—";
    const names = plan.names[field];
    return names ? (names[String(v)] || `#${v}`) : String(v);
  };
  // 送信は裏で動く。進み具合を問い合わせ、結果は届いた分から表に出す
  const send = async () => {
    setConfirming(false); setLoading(true);
    const got = {};
    try {
      const start = await call("redmine_push", [[...picked]]);
      setSending({ done: 0, total: start.total, ok: 0, ng: 0, cancelled: false });
      for (;;) {
        await sleep(300);
        const st = await call("redmine_push_status", [Object.keys(got).length]);
        for (const r of st.results) got[r.key] = r;
        setResults({ ...got });
        setSending(st);
        if (!st.running) {
          setSummary({ ok: st.ok, ng: st.ng, saved: st.saved, cancelled: st.cancelled });
          break;
        }
      }
      setPicked(new Set());
    } catch (e) { setError(e.message); }
    setSending(null); setLoading(false);
  };
  const cancelSend = () => call("redmine_push_cancel").catch(() => {});
  const notable = (i) => i.sendable || i.changes.length > 0 || i.action === "missing" || i.action === "foreign";
  const rows = plan ? plan.items.filter((i) => !onlyNotable || notable(i) || (results && results[i.key])) : [];
  const flip = (key) => { const n = new Set(picked); if (n.has(key)) n.delete(key); else n.add(key); setPicked(n); };
  const counts = plan ? plan.counts : {};
  return html`<div class="rm-pane">
      <div class="rm-toolbar">
        <button class="btn rm-plan" disabled=${loading} onClick=${load}>
          ${loading && !sending ? html`<i class="spinner"></i> ${progressText(progress)}` : tr("確認し直す")}</button>
        <span class="hint">${tr("確定した日程だけを送ります。Redmine で変えられた項目は上書きしません。")}</span>
        <span class="grow"></span>
        <label><input type="checkbox" class="rm-only-notable" checked=${onlyNotable} onChange=${(e) => setOnlyNotable(e.target.checked)} />
          ${tr("送るもの・注意のあるものだけ表示")}</label>
        <button class="btn primary rm-send" disabled=${loading || picked.size === 0} onClick=${() => setConfirming(true)}>
          ${tr("選んだ {n}件を送信", { n: picked.size })}</button>
      </div>
      ${confirming && html`<div class="rm-confirm" role="alertdialog">
        <div>${tr("Redmine に {n}件を書き込みます。Redmine への書き込みは取り消せません（Undo でも戻りません）。担当者に通知メールが送られることがあります。送信の後、このファイルを保存します。", { n: picked.size })}</div>
        <div class="rm-confirm-buttons"><button class="btn" onClick=${() => setConfirming(false)}>${tr("キャンセル")}</button>
          <button class="btn primary rm-send-ok" onClick=${send}>${tr("送信する")}</button></div></div>`}
      ${sending && html`<div class="rm-progress" role="status">
        <i class="spinner"></i>
        <span>${tr("送信しています… {done} / {total}件（失敗 {ng}件）", { done: sending.done, total: sending.total, ng: sending.ng })}</span>
        <progress max=${sending.total || 1} value=${sending.done}></progress>
        <button class="btn small rm-send-cancel" disabled=${sending.cancelled} onClick=${cancelSend}>${tr("中止")}</button>
        <span class="hint">${tr("送信中もほかの操作はできます。")}</span></div>`}
      ${error && html`<div class="rm-result error"><div><div>${tr("確認できませんでした。")}</div><div class="detail">${error}</div></div></div>`}
      ${summary && html`<div class=${"rm-result " + (summary.ng ? "error" : "ok")}><div>
        ${summary.cancelled ? tr("中止しました（送り終えた分は Redmine に残ります）。") + " " : ""}${tr("送信しました: 成功 {ok}件・失敗 {ng}件。", { ok: summary.ok, ng: summary.ng })}
        ${summary.saved ? " " + tr("ファイルを保存しました。") : ""}</div></div>`}
      ${plan && html`<div class="rm-summary">
        ${Object.entries(actions).map(([k, label]) => (counts[k] ? html`<span class=${"chip-s act-" + k} key=${k}>${label} ${counts[k]}</span>` : ""))}
        ${plan.remote_changed > 0 && html`<span class="chip-s warn">${tr("Redmine で変更あり {n}", { n: plan.remote_changed })}</span>`}
        ${plan.conflicts > 0 && html`<span class="chip-s warn">${tr("衝突 {n}", { n: plan.conflicts })}</span>`}
      </div>`}
      ${plan && html`<div class="table-scroll rm-issues rm-send-table"><table class="grid">
        <thead><tr><th></th><th>${tr("扱い")}</th><th>#</th><th>${tr("題名")}</th><th>${tr("内容")}</th><th>${tr("結果")}</th></tr></thead>
        <tbody>${rows.slice(0, limit).map((i) => {
          const res = results && results[i.key];
          return html`<tr key=${i.key} class=${"kind-" + i.kind}>
          <td><input type="checkbox" disabled=${!i.sendable || !!res} checked=${picked.has(i.key)} onChange=${() => flip(i.key)} /></td>
          <td class=${"act act-" + i.action}>${actions[i.action]}</td>
          <td class="num">${(res && res.issue_id) || i.issue_id || "—"}</td>
          <td class="subject" style=${{ paddingLeft: i.kind === "task" ? "22px" : "6px" }}>${i.kind === "version"
            ? tr("バージョン「{name}」", { name: i.subject }) : i.subject}</td>
          <td class="changes">${i.action === "create" ? tr("新しく作ります")
            : html`${i.changes.map((c) => html`<div key=${c.field} class=${"chg-" + c.action}>
                ${c.action === "push" ? tr("{field}: {old} → {new}", { field: labels[c.field], old: show(c.field, c.redmine), new: show(c.field, c.app) })
                  : c.action === "propose" ? tr("{field}: Redmine で変更あり（{remote}。アプリは {app}）。送りません", { field: labels[c.field], remote: show(c.field, c.redmine), app: show(c.field, c.app) })
                  : tr("{field}: 両方で変更（Redmine {remote}・アプリ {app}）。送りません", { field: labels[c.field], remote: show(c.field, c.redmine), app: show(c.field, c.app) })}</div>`)}
              ${i.action === "relink" ? html`<div>${tr("同じ PSキーのチケットに結び付け直します")}</div>` : ""}
              ${i.action === "missing" ? html`<div class="chg-ask">${tr("結び付いたチケットが Redmine で見つかりません")}</div>` : ""}
              ${i.action === "foreign" ? html`<div class="chg-ask">${tr("別のファイルから作られたチケットなので送りません")}</div>` : ""}`}</td>
          <td class=${res ? (res.ok ? "res-ok" : "res-ng") : ""}>${res ? (res.ok ? tr("送信済み") : res.error) : ""}</td>
        </tr>`;
        })}
        ${rows.length === 0 && html`<tr class="empty-row"><td colspan="6">${tr("送るものはありません")}</td></tr>`}
        </tbody></table>
        <${MoreRows} shown=${Math.min(limit, rows.length)} total=${rows.length} onMore=${() => setLimit(limit + PAGE)} /></div>`}
    </div>`;
}

function PULL_LABELS() {
  return { pull: tr("取り込む"), conflict: tr("衝突"), local: tr("アプリで変更"), keep: tr("実績の手直しあり"),
    unchanged: tr("変更なし"), missing: tr("見つからない"), unmapped: tr("対応なし") };
}

// 実績の期間（終了日は exclusive なので、画面では最終日を出す）
function prevDay(iso) {
  const d = new Date(iso + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}
function factText(f, done) {
  if (!f || !f.start) return "—";
  return done && f.end ? `${f.start} 〜 ${prevDay(f.end)}` : tr("{start} 〜（進行中）", { start: f.start });
}

// 取り込みの確認（段階2）。結び付いたタスクのチケット（と分割）の状態・実績を取り込む。Redmine へは書き込まない
function PullView() {
  const [plan, setPlan] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [picked, setPicked] = useState(new Set());
  const [asDone, setAsDone] = useState(new Set());
  const [onlyNotable, setOnlyNotable] = useState(true);
  const [summary, setSummary] = useState(null);
  const [limit, setLimit] = useState(PAGE);
  const [progress, setProgress] = useState(null);
  const states = STATE_LABELS();
  const actions = PULL_LABELS();
  const load = async (keepSummary) => {
    setLoading(true); setError(null); setProgress(null);
    if (!keepSummary) setSummary(null);
    try {
      const p = await runTask("redmine_pull_plan", [], "pull", setProgress);
      setPlan(p);
      setPicked(new Set(p.items.filter((i) => i.selected).map((i) => i.key)));
      setAsDone(new Set());
    } catch (e) { setPlan(null); setError(e.message); }
    setLoading(false);
  };
  useEffect(() => { load(); }, []);
  const apply = async () => {
    setLoading(true);
    try {
      const r = await call("redmine_pull_apply", [[...picked], [...asDone]]);
      setSummary(r);
    } catch (e) { setError(e.message); setLoading(false); return; }
    await load(true);
  };
  const flip = (set, setter, key) => { const n = new Set(set); if (n.has(key)) n.delete(key); else n.add(key); setter(n); };
  const notable = (i) => i.action !== "unchanged" || i.done_candidate;
  const rows = plan ? plan.items.filter((i) => !onlyNotable || notable(i)) : [];
  const count = picked.size + [...asDone].filter((k) => !picked.has(k)).length;
  const counts = plan ? plan.counts : {};
  const st = (s) => (s ? states[s] : "—");
  return html`<div class="rm-pane">
      <div class="rm-toolbar">
        <button class="btn rm-pull-plan" disabled=${loading} onClick=${() => load(false)}>
          ${loading ? html`<i class="spinner"></i> ${progressText(progress)}` : tr("確認し直す")}</button>
        <span class="hint">${tr("Redmine には書き込みません。取り込んだ内容は Undo で戻せます。")}</span>
        <span class="grow"></span>
        <label><input type="checkbox" class="rm-only-notable" checked=${onlyNotable} onChange=${(e) => setOnlyNotable(e.target.checked)} />
          ${tr("取り込むもの・注意のあるものだけ表示")}</label>
        <button class="btn primary rm-pull" disabled=${loading || count === 0} onClick=${apply}>
          ${tr("選んだ {n}件を取り込む", { n: count })}</button>
      </div>
      ${error && html`<div class="rm-result error"><div><div>${tr("確認できませんでした。")}</div><div class="detail">${error}</div></div></div>`}
      ${summary && html`<div class=${"rm-result " + (summary.skipped.length ? "error" : "ok")}><div>
        <div>${tr("{n}件を取り込みました。", { n: summary.applied })}</div>
        ${summary.skipped.length > 0 && html`<div class="detail">${tr("確認の後にアプリで変わったため、取り込まなかったもの: {names}", { names: summary.skipped.map((s) => s.subject).join(", ") })}</div>`}
      </div></div>`}
      ${plan && html`<div class="rm-summary">
        <span class="chip-s">${tr("結び付いたタスク {n}件", { n: plan.total })}</span>
        ${Object.entries(actions).map(([k, label]) => (counts[k] && k !== "unchanged" ? html`<span class=${"chip-s act-" + k + (k === "pull" ? "" : " warn")} key=${k}>${label} ${counts[k]}</span>` : ""))}
        ${plan.done_candidates > 0 && html`<span class="chip-s warn">${tr("完了の候補 {n}", { n: plan.done_candidates })}</span>`}
      </div>`}
      ${plan && plan.total === 0 && html`<p class="hint">${tr("Redmine のチケットと結び付いたタスクがありません。先に「送信の確認」で、確定したタスクのチケットを作ってください。")}</p>`}
      ${plan && plan.total > 0 && html`<div class="table-scroll rm-issues rm-pull-table"><table class="grid">
        <thead><tr><th></th><th>${tr("扱い")}</th><th>#</th><th>${tr("題名")}</th><th>${tr("状態")}</th><th>${tr("実績")}</th><th>${tr("内容")}</th></tr></thead>
        <tbody>${rows.slice(0, limit).map((i) => html`<tr key=${i.key}>
          <td><input type="checkbox" class="rm-pull-pick" disabled=${!["pull", "conflict", "keep"].includes(i.action)}
            checked=${picked.has(i.key)} onChange=${() => flip(picked, setPicked, i.key)} /></td>
          <td class=${"act act-" + i.action}>${actions[i.action]}</td>
          <td class="num">${i.issue_id}</td>
          <td class="subject">${i.subject}${i.splits > 0 ? html` <span class="chip-s">${tr("分割 {n}件", { n: i.splits })}</span>` : ""}</td>
          <td>${i.local_state === i.remote_state || !i.remote_state || i.action === "local" ? st(i.local_state)
            : html`${st(i.local_state)} → <b class=${"st-" + i.remote_state}>${st(i.remote_state)}</b>`}</td>
          <td>${i.remote_fact && (i.fact_pull || i.action === "keep")
            ? html`${factText(i.local_fact, i.local_state === "done")} → <b>${factText(i.remote_fact, i.remote_state === "done")}</b>`
            : factText(i.local_fact, i.local_state === "done")}</td>
          <td class="changes">
            ${i.action === "conflict" ? html`<div class="chg-ask">${tr("両方で状態が変わっています（アプリ {app}・Redmine {remote}）。選ぶと Redmine の状態にします", { app: st(i.local_state), remote: st(i.remote_state) })}</div>` : ""}
            ${i.action === "local" ? html`<div>${tr("アプリで状態を変えています（Redmine は {remote}）。Redmine へは送りません", { remote: st(i.remote_state) })}</div>` : ""}
            ${i.action === "keep" ? html`<div class="chg-ask">${tr("アプリで実績を手直ししています。選ぶと Redmine の実績で上書きします")}</div>` : ""}
            ${i.action === "missing" ? html`<div class="chg-ask">${tr("結び付いたチケットが Redmine で見つかりません")}</div>` : ""}
            ${i.action === "unmapped" ? html`<div class="chg-ask">${tr("対応づけていないステータス: {names}", { names: i.unmapped.join(", ") })}</div>` : ""}
            ${i.done_candidate ? html`<div class="chg-ask">${tr("分割はすべて完了しましたが、タスクのチケットが開いたままです。")}
              <label class="rm-as-done"><input type="checkbox" checked=${asDone.has(i.key)} onChange=${() => flip(asDone, setAsDone, i.key)} />
                ${tr("完了として取り込む（終了 {date}）", { date: i.candidate_end ? prevDay(i.candidate_end) : "—" })}</label></div>` : ""}
          </td>
        </tr>`)}
        ${rows.length === 0 && html`<tr class="empty-row"><td colspan="7">${tr("取り込むものはありません")}</td></tr>`}
        </tbody></table>
        <${MoreRows} shown=${Math.min(limit, rows.length)} total=${rows.length} onMore=${() => setLimit(limit + PAGE)} /></div>`}
    </div>`;
}

// 窓いっぱいの、Redmine のチケットの確認の画面（一覧と送信を切り替える）
function RedmineReview({ options, close }) {
  const [view, setView] = useState(options.view || "issues");
  return html`<div class="body redmine-review">
      <div class="rm-views" role="tablist">
        <button role="tab" class=${"rm-view" + (view === "issues" ? " active" : "")} aria-selected=${view === "issues"}
          onClick=${() => setView("issues")}>${tr("チケットの一覧")}</button>
        <button role="tab" class=${"rm-view rm-view-pull" + (view === "pull" ? " active" : "")} aria-selected=${view === "pull"}
          onClick=${() => setView("pull")}>${tr("取り込みの確認")}</button>
        <button role="tab" class=${"rm-view rm-view-send" + (view === "send" ? " active" : "")} aria-selected=${view === "send"}
          onClick=${() => setView("send")}>${tr("送信の確認")}</button>
      </div>
      ${view === "issues" ? html`<${IssuesView} />` : view === "pull" ? html`<${PullView} />` : html`<${SendView} />`}
    </div>
    <div class="buttons"><button class="btn rm-close" onClick=${() => close(null)}>${tr("閉じる")}</button></div>`;
}

export function RedmineDialog({ options, close }) {
  const init = options.state;
  const [url, setUrl] = useState(init.config ? init.config.base_url : "");
  const [project, setProject] = useState(init.config ? init.config.project_identifier : "");
  const [key, setKey] = useState("");
  const [result, setResult] = useState(null);      // { kind: busy|ok|error, text, detail }
  const [probe, setProbe] = useState(null);        // 接続テストの結果
  const [testedWith, setTestedWith] = useState(null);
  const [mapping, setMapping] = useState(null);
  const [saved, setSaved] = useState(!!init.config);
  const [creating, setCreating] = useState(null);  // 作る前の確認 { teams: [id], milestones: [id] }
  const [createResult, setCreateResult] = useState(null);
  const inputs = `${url.trim().replace(/\/+$/, "")}\n${project.trim()}\n${key.trim()}`;
  const tested = probe && testedWith === inputs;
  const canTest = url.trim() && (key.trim() || init.has_key);

  const test = async () => {
    setResult({ kind: "busy", text: tr("接続しています…") });
    try {
      const r = await call("redmine_test", [url, key, project]);
      // プロジェクトの画面の URL を入れたときは、トップのアドレスとプロジェクトに分けて欄を直す
      setUrl(r.url); setProject(r.project_identifier);
      setTestedWith(`${r.url}\n${r.project_identifier}\n${key.trim()}`);
      setProbe(r); setMapping(r.mapping);
      setResult(r.usable ? { kind: "ok", text: tr("接続できました。") }
        : { kind: "error", text: tr("接続できましたが、このままでは連携できません。") });
    } catch (e) {
      setProbe(null); setTestedWith(null);
      setResult({ kind: "error", text: tr("接続できませんでした。"), detail: e.message });
    }
  };

  const save = async () => {
    try {
      await call("redmine_save", [url, key, project, probe.project.id, mapping]);
      setKey(""); setSaved(true); setTestedWith(`${url.trim().replace(/\/+$/, "")}\n${project.trim()}\n`);
      init.has_key = true;
      setResult({ kind: "ok", text: tr("保存しました。") });
    } catch (e) { await showError(e, tr("保存できません")); }
  };

  // 対応の無いチーム・マイルストーン
  const unmapped = () => probe && mapping ? {
    teams: probe.teams.filter((t) => mapping.teams[String(t.id)] == null).map((t) => t.id),
    milestones: probe.milestones.filter((m) => mapping.milestones[String(m.id)] == null).map((m) => m.id),
  } : { teams: [], milestones: [] };
  const create = async () => {
    const target = creating;
    setCreating(null);
    try {
      const r = await call("redmine_create_targets", [url, key, project, target.teams, target.milestones]);
      setProbe({ ...probe, categories: r.categories, versions: r.versions });
      setMapping({ ...mapping, teams: { ...mapping.teams, ...r.teams }, milestones: { ...mapping.milestones, ...r.milestones } });
      const n = Object.keys(r.teams).length + Object.keys(r.milestones).length;
      setCreateResult({ kind: r.errors.length ? "error" : "ok",
        text: tr("Redmine に {n}件を作り、対応づけました。保存すると対応づけが残ります。", { n }), errors: r.errors });
    } catch (e) { setCreateResult({ kind: "error", text: tr("作れませんでした。"), errors: [e.message] }); }
  };

  const saveHint = !tested ? tr("接続先を変えたときは、保存の前に接続テストを行ってください。")
    : !probe.usable ? tr("点検で × の項目を直してから保存してください。") : "";

  return html`<div class="body redmine-dialog">
      <fieldset class="group"><legend>${tr("接続")}</legend>
        <div class="row"><label for="rm-url">${tr("Redmine の URL")}</label>
          <input id="rm-url" class="rm-url" type="url" value=${url} placeholder="https://redmine.example.com"
            autocomplete="off" onInput=${(e) => setUrl(e.target.value)} /></div>
        <div class="row"><label for="rm-project">${tr("プロジェクトの識別子")}</label>
          <input id="rm-project" class="rm-project" value=${project} autocomplete="off"
            placeholder=${tr("例: dev（プロジェクトの URL の /projects/ の後ろ）")} onInput=${(e) => setProject(e.target.value)} /></div>
        <div class="row"><label for="rm-key">${tr("APIアクセスキー")}</label>
          <input id="rm-key" class="rm-key" type="password" value=${key} autocomplete="off"
            placeholder=${init.has_key ? tr("保存済み（変えるときだけ入力）") : ""} onInput=${(e) => setKey(e.target.value)} /></div>
        <div class="hint">${tr("APIアクセスキーは、Redmine の「個人設定」の右側にあります。このファイルには保存しません。")}</div>
        <div class="rm-test-row">
          <button class="btn rm-test" disabled=${!canTest || (result && result.kind === "busy")} onClick=${test}>${tr("接続テスト")}</button>
          ${result && html`<div class=${"rm-result " + result.kind} role="status">
            ${result.kind === "busy" && html`<i class="spinner"></i>`}
            <div><div>${result.text}</div>${result.detail && html`<div class="detail">${result.detail}</div>`}</div></div>`}
        </div>
        ${probe && html`<${Checks} checks=${probe.checks} />`}
      </fieldset>
      ${probe && probe.usable && mapping && html`<fieldset class="group"><legend>${tr("対応づけ")}</legend>
        <div class="hint">${tr("同じ名前のものは自動で対応づけています。違う名前で運用しているものは選び直してください。")}</div>
        ${(() => {
          const u = unmapped();
          const n = u.teams.length + u.milestones.length;
          return n > 0 && html`<div class="rm-create-row">
            <button class="btn rm-create-all" onClick=${() => setCreating(u)}>${tr("対応の無いものを Redmine に作る")}</button>
            <span class="hint">${tr("カテゴリ {c}件・バージョン {v}件", { c: u.teams.length, v: u.milestones.length })}</span></div>`;
        })()}
        ${creating && html`<div class="rm-confirm" role="alertdialog">
          <div>${tr("Redmine にカテゴリ {c}件・バージョン {v}件を同じ名前で作ります。取り消せません。",
            { c: creating.teams.length, v: creating.milestones.length })}</div>
          <div class="rm-confirm-buttons"><button class="btn" onClick=${() => setCreating(null)}>${tr("キャンセル")}</button>
            <button class="btn primary rm-create-ok" onClick=${create}>${tr("作る")}</button></div></div>`}
        ${createResult && html`<div class=${"rm-result " + createResult.kind}><div><div>${createResult.text}</div>
          ${createResult.errors.map((e, i) => html`<div class="detail" key=${i}>${e}</div>`)}</div></div>`}
        <${Mapping} probe=${probe} mapping=${mapping} setMapping=${setMapping}
          onCreate=${(teams, milestones) => setCreating({ teams, milestones })} />
      </fieldset>`}
    </div>
    <div class="buttons">
      <span class="muted save-hint left">${probe ? saveHint : ""}</span>
      ${saved && html`<button class="btn rm-open-review" onClick=${() => close("review")}>${tr("チケットを確認…")}</button>`}
      <button class="btn" onClick=${() => close(null)}>${tr("閉じる")}</button>
      <button class="btn primary rm-save" disabled=${!tested || !probe.usable} onClick=${save}>${tr("保存")}</button>
    </div>`;
}

export async function showRedmine() {
  let state;
  try { state = await call("redmine_state"); } catch (e) { await showError(e); return; }
  const choice = await showDialog({ title: tr("Redmine 接続設定"), component: RedmineDialog, options: { state }, wide: true });
  if (choice === "review") await showRedmineReview();
}

export async function showRedmineReview(view = "issues") {
  await showDialog({ title: tr("Redmine のチケットの確認"), component: RedmineReview, options: { view }, full: true });
}
