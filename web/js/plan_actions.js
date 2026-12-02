// 計画の状態帯のボタン（確定する・変更を確定・選択した変更を確定・変更を破棄・全面再計画・未確定に戻す）の処理。
// 確認が要る操作（破棄・未確定に戻す・全面再計画）はここで確認してから Python（webapp/gantt.py の plan_action）を呼ぶ。
// いずれも1回の Undo で戻せる。
import { html, useEffect, useState } from "../vendor/preact-htm.module.js";
import { call } from "./bridge.js";
import { infoDialog, refresh, showDialog, showError } from "./actions.js";
import { tr } from "./i18n.js";
import { DateField } from "./date_field.js";
import { state } from "./store.js";

async function confirmBox(title, text, details, okLabel, extra) {
  return showDialog({
    title, body: `${text}\n\n${details}`, extra,
    buttons: [{ label: tr("キャンセル"), value: false }, { label: okLabel, value: true, primary: true }],
  });
}

// 「変更を破棄」: 確定のあとに状態を変えたタスクがあるときだけ、状態と実績も戻すかのチェックを出す
function DiscardDialog({ options, close }) {
  const [restore, setRestore] = useState(false);
  return html`<div class="body">
      <p>${tr("変更案を破棄して、最後に確定した日程に戻しますか？")}</p>
      <p class="hint">${tr("消えるもの: 確定後の計画の変更すべて（ドラッグで動かした位置を含む）\n残るもの: 「選択した変更を確定」で確定した分、進行中・完了にした状態と実績")}</p>
      ${options.status_changes ? html`<label><input type="checkbox" class="restore-statuses" checked=${restore} onChange=${(e) => setRestore(e.target.checked)} />
        ${tr("進行中・完了にした状態と実績も、確定した時点に戻す（{n}件）", { n: options.status_changes })}</label>` : null}
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" onClick=${() => close({ restore })}>${tr("変更を破棄")}</button></div>`;
}

// 「全面再計画…」: 基準日を選ぶ。選んだ日で何が起きるかを件数で出す
function ReplanDialog({ options, close }) {
  const [base, setBase] = useState(options.today);
  const [info, setInfo] = useState(options);
  useEffect(() => {
    let live = true;
    if (/^\d{4}-\d{2}-\d{2}$/.test(base)) call("plan_dialog_info", ["replan", base]).then((r) => { if (live) setInfo(r); }).catch(() => {});
    return () => { live = false; };
  }, [base]);
  const md = /^\d{4}-\d{2}-\d{2}$/.test(base) ? base.slice(5).replace("-", "/") : "";
  return html`<div class="body">
      <p>${tr("未着手のタスクを、基準日以降に全体として組み直します。結果は変更案として表示し、「変更を確定」で確定します。")}</p>
      <div class="row"><label for="replan-base">${tr("新しい計画が始まる日（基準日）")}</label>
        <${DateField} id="replan-base" value=${base} onChange=${(v) => (v ? setBase(v) : false)} /></div>
      <div class="replan-preview">
        ${info.kept ? html`<div>${tr("{date} より前に開始予定の未着手タスク {n}件は、今の確定のまま残します。", { date: md, n: info.kept })}</div>` : null}
        <div>${tr("未着手タスク {n}件を {date} 以降に置き直します。", { n: info.replaced, date: md })}</div>
      </div>
      <div class="warn">
        ${base < options.today ? html`<div>${tr("今日より前の日付です。今日より前に置かれるタスクが出ます。")}</div>` : null}
        ${info.pinned_before ? html`<div>${tr("{date} より前に開始固定日（手動ピン）がある未着手タスクが {n}件あります。ピンの日付のまま置かれます。", { date: md, n: info.pinned_before })}</div>` : null}
      </div>
      <div class="hint">${tr("進行中・完了のタスクは動かしません。")}</div>
    </div>
    <div class="buttons"><button class="btn" onClick=${() => close(null)}>${tr("キャンセル")}</button>
      <button class="btn primary" disabled=${!md} onClick=${() => close(base)}>${tr("全面再計画")}</button></div>`;
}

// 確定の操作のボタンの名前（上部バーの状態の札のメニューと、ガントのツールバーの確定のボタン）
export const planLabels = (band) => ({
  confirm: band.status === "draft" ? tr("変更を確定") : tr("確定する"), confirm_selected: tr("選択した変更を確定"),
  discard: tr("変更を破棄"), replan: tr("全面再計画…"), clear: tr("未確定に戻す"),
});

export async function runPlanAction(action) {
  try {
    if (action === "confirm") await call("plan_action", ["confirm"]);
    else if (action === "confirm_selected") await call("plan_action", ["confirm_selected", state.selectedTasks]);
    else if (action === "replan") {
      const options = await call("plan_dialog_info", ["replan"]);
      const base = await showDialog({ title: tr("全面再計画"), component: ReplanDialog, options });
      if (!base) return;
      await call("plan_action", ["replan", null, base]);
    } else if (action === "discard") {
      const options = await call("plan_dialog_info", ["discard"]);
      const result = await showDialog({ title: tr("変更を破棄"), component: DiscardDialog, options });
      if (!result) return;
      await call("plan_action", ["discard", null, null, result.restore]);
    } else if (action === "clear") {
      const yes = await confirmBox(tr("未確定に戻す"), tr("プロジェクト全体を未確定に戻しますか？"),
        tr("消えるもの: 未着手のタスクの確定日程、変更案（ドラッグで動かした位置を含む）\n残るもの: 進行中・完了のタスクの日程、ジョブ・タスクの設定、手動ピン\n\n戻した後は、未着手のタスクを確定前と同じように計算し直します。"),
        tr("未確定に戻す"));
      if (yes !== true) return;
      await call("plan_action", ["clear"]);
    }
    await refresh();
  } catch (e) {
    await showError(e, tr("計画の確定"));
  }
}

// 「選択した変更を確定」を押せるか（選んだタスクに、確定していない変更かその影響があるとき）
export function useCanConfirmSelected(active) {
  const [can, setCan] = useState(false);
  const key = JSON.stringify(state.selectedTasks);
  useEffect(() => {
    if (!active) { setCan(false); return undefined; }
    let live = true;
    call("plan_can_confirm_selected", [state.selectedTasks]).then((v) => { if (live) setCan(v); }).catch(() => {});
    return () => { live = false; };
  }, [active, key]);
  return can;
}
