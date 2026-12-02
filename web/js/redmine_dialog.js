// Redmine 連携の画面（docs/redmine_integration_design.md §11）。処理は webapp/redmine.py。
// - 「Redmine 接続設定…」: 接続・点検・対応づけ（RedmineDialog）
// - 「Redmine のチケットを確認…」: 窓いっぱいの画面でチケットを取得して確認（RedmineReview）。設定と分けたのは、
//   チケットが数百件になると設定のダイアログの中では見られないため。後の段階の取り込み・送信の確認もここに足す
// どちらも Redmine へは書き込まない（段階1）。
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

// 対応づけ: 左がアプリ（またはRedmineのステータス）、右が選ぶ相手
function MapTable({ title, rows, options, value, onChange, cls }) {
  return html`<div class=${"rm-map " + cls}><div class="rm-map-title">${title}</div>
    <table class="plain"><tbody>${rows.map((r) => html`<tr key=${r.key}><td>${r.label}</td><td>
      <select value=${value[r.key] == null ? "" : String(value[r.key])}
        onChange=${(e) => onChange(r.key, e.target.value === "" ? null : (r.numeric ? Number(e.target.value) : e.target.value))}>
        ${options.map((o) => html`<option value=${o.value}>${o.label}</option>`)}
      </select></td></tr>`)}</tbody></table></div>`;
}

function Mapping({ probe, mapping, setMapping }) {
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
      onChange=${set("teams")} />
    <${MapTable} title=${tr("マイルストーン → バージョン")} cls="rm-map-ms" value=${mapping.milestones}
      rows=${probe.milestones.map((m) => ({ key: String(m.id), label: m.name, numeric: true }))}
      options=${[none].concat(probe.versions.map((v) => ({ value: String(v.id), label: v.name })))}
      onChange=${set("milestones")} />
  </div>`;
}

function matches(i, filter) {
  if (filter.role && i.role !== filter.role) return false;
  if (filter.state === "unmapped") { if (i.state) return false; } else if (filter.state && i.state !== filter.state) return false;
  if (filter.problems && i.state && !(i.category && !i.team && i.role !== "job")) return false;
  const q = filter.query.trim().toLowerCase();
  return !q || i.subject.toLowerCase().includes(q) || String(i.id) === q.replace(/^#/, "");
}

// 窓いっぱいの、チケットの確認の画面
function RedmineReview({ close }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [filter, setFilter] = useState({ role: "", state: "", problems: false, query: "" });
  const load = async () => {
    setLoading(true); setError(null);
    try { setData(await call("redmine_preview")); } catch (e) { setError(e.message); }
    setLoading(false);
  };
  useEffect(() => { load(); }, []);
  const set = (k, v) => setFilter({ ...filter, [k]: v });
  const states = STATE_LABELS();
  const roles = ROLE_LABELS();
  const rows = data ? data.issues.filter((i) => matches(i, filter)) : [];
  const c = data && data.counts;
  const u = data && data.unmapped;
  return html`<div class="body redmine-review">
      <div class="rm-toolbar">
        <button class="btn rm-reload" disabled=${loading} onClick=${load}>
          ${loading ? html`<i class="spinner"></i> ${tr("取得しています…")}` : tr("取得し直す")}</button>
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
        <tbody>${rows.map((i) => html`<tr key=${i.id} class=${"role-" + i.role}>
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
        </tbody></table></div>`}
    </div>
    <div class="buttons"><button class="btn primary" onClick=${() => close(null)}>${tr("閉じる")}</button></div>`;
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
        <div class="hint">${tr("APIアクセスキーは、Redmine の「個人設定」の右側にあります。キーはこのファイルには保存せず、このPCのWindowsの資格情報に保存します。")}</div>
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
        <${Mapping} probe=${probe} mapping=${mapping} setMapping=${setMapping} />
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

export async function showRedmineReview() {
  await showDialog({ title: tr("Redmine のチケットの確認"), component: RedmineReview, options: {}, full: true });
}
