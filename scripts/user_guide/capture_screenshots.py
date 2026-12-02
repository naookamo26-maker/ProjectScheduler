"""利用者向けドキュメント（docs/user_guide/）に載せる画面を自動で撮影する（Web 版の画面）。

ドキュメント用のサンプル（scripts/user_guide/generate_guide_samples.py が生成）を開いた状態で、
SHOTS に並べた場面を順に撮り、docs/user_guide/images/<言語>/<名前>.png に保存する。
画面が変わったらこのスクリプトを実行し直すだけで、ドキュメントの画像がすべて最新になる。

    python scripts/user_guide/capture_screenshots.py            # 日本語
    python scripts/user_guide/capture_screenshots.py --lang en  # 英語の画面
    python scripts/user_guide/capture_screenshots.py --only gantt_tab

Web 版の画面を Playwright（Chromium）で撮る。サーバーはこのプロセスの中で起動し、画面は表示しない。
サンプルファイルは一時フォルダへコピーしてから開くため、元のファイルは変わらない。
利用者の設定（オプション）も一時ファイルを使い、実際の設定には触れない。
撮影の日付は固定する（ガントの「今日」の線・確定の日時・全面再計画の件数が、撮る日で変わらないように）。
画像は紙面で細部が読めるよう、2倍の解像度（deviceScaleFactor=2）で撮る。
"""

import argparse
import datetime
import glob
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import gui.plan_actions  # noqa: E402
import i18n  # noqa: E402
from gui.db import ProjectDatabase  # noqa: E402
from webapp import gantt as webapp_gantt  # noqa: E402
from webapp.api import Api  # noqa: E402
from webapp.events import EventQueue  # noqa: E402
from webapp.main import make_server  # noqa: E402
from webapp.settings import AppSettings  # noqa: E402

# ドキュメント用のサンプル（活用例の2つの題材。generate_guide_samples.py）
NEW_TITLE = ROOT / "data" / "Guide_Sample_NewTitle.pschedule"
UPDATE = ROOT / "data" / "Guide_Sample_Update.pschedule"
OUT_ROOT = ROOT / "docs" / "user_guide" / "images"
# A4の紙面で画面の文字が読める大きさになるよう、実際の既定サイズより小さめに撮る
WINDOW_SIZE = {"width": 1280, "height": 800}

# 撮影の日付。ガントの「今日」の線が計画の範囲に入らないよう、計画より前にしておく
SHOT_TODAY = datetime.date(2026, 9, 1)
# 全面再計画の場面で「今日」として使う日（ダイアログの件数の表示に効く）
PLAN_TODAY = datetime.date(2026, 11, 2)
gui.plan_actions._now = lambda: "2026-10-02T17:00:00"  # 状態帯に確定した日時が写るので固定する


class _FakeDate(datetime.date):
    today_value = SHOT_TODAY

    @classmethod
    def today(cls):
        return cls.today_value


webapp_gantt.date = _FakeDate

# タブの並び
TAB_BASIC, TAB_WORKFLOWS, TAB_JOBS, TAB_GANTT, TAB_ANALYSIS = "基本情報設定", "ワークフロー設計", "ジョブ作成", "ガントチャート", "プロジェクト分析"


class Shooter:
    """ブラウザ・サーバー・開いているサンプルをまとめて持つ。場面の関数はこれを受け取って操作する。"""

    def __init__(self, page, api, tmp, lang):
        self.page, self.api, self.tmp, self.lang = page, api, Path(tmp), lang
        self.project = None
        self.out = Path()
        self.pins = {}

    # -- 基本の操作 --
    def reload(self):
        self.page.reload()
        self.page.wait_for_selector(".tab:not([disabled])")

    def open(self, path):
        self.project = Path(path)
        self.api.call("open_project", [str(path), True])
        self.reload()

    def on_db(self, fn):
        return self.api._db_thread.submit(lambda: fn(self.api.session.db)).result()

    def tab(self, name):
        self.page.click(f".tab:has-text('{name}')")

    def settle(self, ms=500):
        self.page.wait_for_timeout(ms)

    def close_popups(self):
        """前の場面で開いた小さな箱（状態の札のメニューなど）を閉じる。"""
        if self.page.locator(".pop").count():
            self.page.keyboard.press("Escape")
            self.page.wait_for_selector(".pop", state="detached")

    def plan_menu(self):
        """上部バーの状態の札を押して、確定の操作のメニューを開く。"""
        if not self.page.locator(".plan-pop").count():
            self.page.click(".plan-chip")
        self.page.wait_for_selector(".plan-pop")
        self.settle(300)

    def plan_action(self, action):
        """状態の札のメニューから、確定の操作（replan・discard・clear など）を選ぶ。"""
        self.page.wait_for_function("() => window.__ps.state.app.plan_band.ready")
        self.plan_menu()
        self.page.click(f".plan-pop .band-{action}")

    def gantt(self, name=None):
        """ガントチャートタブを開き、日程の計算が終わって描かれるのを待つ。"""
        self.close_popups()
        self.tab(TAB_GANTT)
        self.page.wait_for_selector(".gcanvas")
        self.page.wait_for_function(
            "window.__ps.gantt && window.__ps.gantt.model && document.querySelector('.plan-chip, .gstatus') !== null")
        self.page.wait_for_function("() => !document.querySelector('.statusbar').innerText.includes('計算中') "
                                    "&& !document.querySelector('.statusbar').innerText.includes('Calculating')")
        self.settle(700)

    def job_options(self):
        return self.page.evaluate("window.__ps.gantt.model.data.jobs.map((j) => j.name)")

    def bar(self, job, task):
        """バーの番号と、ページ上の位置（CSS ピクセル）。見える位置へスクロールしてから返す。"""
        return self.page.evaluate("""([job, task]) => { const g = window.__ps.gantt, m = g.model;
          for (let i = 0; i < m.n; i++) if (m.data.jobs[m.J[i]].name === job && m.data.names[m.data.tasks.n[i]] === task) {
            g.select(i, {reveal: true}); const r = g.barRect(i); const b = document.querySelector('.gscroll').getBoundingClientRect();
            return {i, x1: b.left + r.x1, x2: b.left + r.x2, y: b.top + r.y, h: r.h, s: m.S[i], e: m.E[i]};
          } return null; }""", [job, task])

    def zoom_to_bar(self, job, task, before_days, after_days):
        """指定したバーの前後（暦日）を拡大して表示する。細い線や斜線など、全体表示では小さすぎて見えない表示を見せる。"""
        self.gantt()
        info = self.bar(job, task)
        self.page.evaluate("([i, s, e, b, a]) => window.__ps.gantt.showRange(s - b, e + a, i)", [info["i"], info["s"], info["e"], before_days, after_days])
        self.settle(500)
        return self.bar(job, task)

    def select_job(self, name):
        """ジョブ作成タブで、指定した名前のジョブの行を選ぶ（ジョブ名は入力欄なので、値で探す。一覧は見えている行だけを描く）。"""
        self.tab(TAB_JOBS)
        self.page.wait_for_selector(".jrow")
        job_id = self.page.evaluate("""(name) => { for (const row of document.querySelectorAll('.jrow')) {
          const input = row.querySelector('input'); if (input && input.value === name) return row.dataset.jobId; } return null; }""", name)
        if job_id is None:
            raise RuntimeError(f"ジョブが見つかりません（一覧に描かれていません）: {name}")
        row = self.page.locator(f".jrow[data-job-id='{job_id}']")
        row.click(position={"x": 3, "y": 3})
        self.settle(500)

    def select_workflow(self, name, table=False):
        self.tab(TAB_WORKFLOWS)
        self.page.click(f".wl-item:has-text('{name}')")
        self.page.click(".asubtab:has-text('テーブルビュー')" if table else ".asubtab:has-text('ノードビュー')")
        self.settle(700)

    def analysis(self, section):
        self.tab(TAB_ANALYSIS)
        self.page.wait_for_selector(".kpi-row")
        self.page.click(f".asubtab:has-text('{section}')")
        self.settle(700)

    # -- 注釈の丸（本文の <span class="pin">）の位置。撮った画面の要素から求めて、画像の幅・高さに対する % で出す --
    def pin_point(self, name, number, x, y):
        left, top = x / WINDOW_SIZE["width"] * 100, y / WINDOW_SIZE["height"] * 100
        self.pins.setdefault(name, {})[number] = (round(left, 1), round(top, 1))

    def pin_el(self, name, number, locator, where="center"):
        """要素の位置に丸を置く。where: center（中央）/ right（右の外）/ leftout（左の外）/ top（上端）/ topleft（左上）/ bottom（下の外）。
        文字や部品に重ならないよう、説明する要素の脇に置く。"""
        box = self.page.locator(locator).first.bounding_box()
        cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        x, y = {"center": (cx, cy), "right": (box["x"] + box["width"] + 16, cy), "leftout": (box["x"] - 16, cy),
                "top": (cx, box["y"]), "topleft": (box["x"] + 14, box["y"]), "bottom": (cx, box["y"] + box["height"] + 14)}[where]
        self.pin_point(name, number, x, y)

    def pin_text_end(self, name, number, locator):
        """要素の文字の終わりの右に丸を置く（要素が横幅いっぱいでも、文字のすぐ脇に置ける）。"""
        x, y = self.page.evaluate("""(sel) => { const el = document.querySelector(sel); const r = document.createRange(); r.selectNodeContents(el);
          const b = r.getBoundingClientRect(); return [b.right + 16, b.top + b.height / 2]; }""", locator)
        self.pin_point(name, number, x, y)

    def bar_pos(self, job, task):
        """バーの位置（ページの座標）。選択もスクロールもしない（撮る画面を動かさない）。"""
        return self.page.evaluate("""([job, task]) => { const g = window.__ps.gantt, m = g.model;
          for (let i = 0; i < m.n; i++) if (m.data.jobs[m.J[i]].name === job && m.data.names[m.data.tasks.n[i]] === task) {
            const r = g.barRect(i); const b = document.querySelector('.gscroll').getBoundingClientRect();
            return {i, x1: b.left + r.x1, x2: b.left + r.x2, y: b.top + r.y, h: r.h};
          } return null; }""", [job, task])

    def pin_bar(self, name, number, job, task, where="center"):
        b = self.bar_pos(job, task)
        x = (b["x1"] + b["x2"]) / 2 if where == "center" else (b["x1"] if where == "left" else b["x2"])
        self.pin_point(name, number, x, b["y"] + b["h"] / 2)

    def dialog_shot(self, path):
        self.page.evaluate(_HIDE_JS, [str(self.project or "\0"), "", str(self.tmp)])
        self.page.locator(".dialog").screenshot(path=str(path))

    def bar_at(self, i):
        return self.page.evaluate("""(i) => { const g = window.__ps.gantt, r = g.barRect(i); const b = document.querySelector('.gscroll').getBoundingClientRect();
          return {x1: b.left + r.x1, x2: b.left + r.x2, y: b.top + r.y, h: r.h}; }""", i)

    def swatch(self, name, x1, x2, y, h, below=0, right=0):
        """バーの周りを切り出して見本の画像にする（ガントの見た目の一覧に並べる）。right はバーの右に足す幅（外に出る札など）。"""
        pad_x, pad_y = SWATCH_PAD
        box = self.page.locator(".gscroll").bounding_box()
        x0 = max(box["x"], x1 - pad_x)
        clip = {"x": x0, "y": y - pad_y, "width": min(x2 + pad_x + right, box["x"] + box["width"]) - x0, "height": h + 2 * pad_y + below}
        self.page.screenshot(path=str(self.out / f"{name}.png"), clip=clip)

    def swatch_bar(self, name, job, task, below=0, right=0):
        b = self.bar(job, task)
        self.page.evaluate("window.__ps.gantt.setSelection([])")
        self.settle(250)
        b = self.bar(job, task)
        self.page.evaluate("window.__ps.gantt.setSelection([])")
        # バーの右端（状態の丸・締切超過の部分と札）まで見えるよう、はみ出していれば横にスクロールする
        box = self.page.locator(".gscroll").bounding_box()
        over = b["x2"] + SWATCH_PAD[0] + right + 40 - (box["x"] + box["width"])
        if over > 0:
            self.page.evaluate("(dx) => { document.querySelector('.gscroll').scrollLeft += dx; }", over)
            self.settle(250)
            b = {**b, **self.bar_at(b["i"])}
        self.swatch(name, b["x1"], b["x2"], b["y"], b["h"], below, right)


# -- 場面を作る関数（Shooter を受け取る。ウィンドウ全体を撮るなら None、要素の撮影は撮った後に自分で保存して "done" を返す） --

def _show(tab_name):
    def setup(s, path):
        s.tab(tab_name)
        if tab_name == TAB_GANTT:
            s.gantt()
        s.settle()
    return setup


def _options_dialog(s, path):
    s.page.click(".menubar .menu > button:has-text('編集')")
    s.page.click(".menu-item:has-text('オプション')")
    s.page.wait_for_selector(".dialog")
    s.settle(300)
    s.dialog_shot(path)
    s.page.keyboard.press("Escape")
    return "done"


def _about_box(s, path):
    s.page.click(".menubar .menu > button:has-text('ヘルプ')")
    s.page.click(".menu-item:has-text('バージョン情報')")
    s.page.wait_for_selector(".dialog")
    s.settle(300)
    s.dialog_shot(path)
    s.page.keyboard.press("Escape")
    return "done"


def _gantt_days(s, path):
    """5章「表示の操作」: 拡大したときの日付の見出し（年月・日の数字）と土曜日・休日の帯。"""
    info = s.zoom_to_bar("旅立ち", "絵コンテ", 4, 36)
    s.page.evaluate("window.__ps.gantt.setSelection([])")
    s.settle(300)
    box = s.page.locator(".gscroll").bounding_box()
    s.page.screenshot(path=str(path), clip={"x": box["x"], "y": box["y"], "width": box["width"], "height": 250})
    return "done"


def _jobs_opening(s, path):
    s.select_job("オープニング")
    s.page.wait_for_selector(".dep-link")


def _workflow(name, table=False):
    def setup(s, path):
        s.select_workflow(name, table)
    return setup


def _analysis(section):
    def setup(s, path):
        s.analysis(section)
    return setup


def _task_dialog(s, path):
    """ワークフロー設計タブの「タスクを追加」ダイアログ（入力途中の状態）。"""
    s.tab(TAB_WORKFLOWS)
    s.page.wait_for_selector(".wsvg")
    box = s.page.locator(".wsvg").bounding_box()
    s.page.mouse.click(box["x"] + 150, box["y"] + box["height"] - 60, button="right")
    s.page.click(".ctxmenu .ctx-item:has-text('タスクを追加')")
    s.page.fill("#td-name", "アート制作")
    s.page.select_option(".dialog select", label="アート")
    s.page.fill("#td-days", "5")
    s.page.locator(".checklist label", has_text="仕様作成").locator("input").check()
    s.settle(300)
    s.dialog_shot(path)
    s.page.keyboard.press("Escape")
    return "done"


def _gantt_drag(job, task, days):
    """Shift を押しながらバーをドラッグしている途中の場面。撮った後にボタンを離す（離すと編集が確定する）。"""
    def setup(s, path):
        s.gantt()
        s.page.evaluate("window.__ps.gantt.setZoom(34)")  # 日単位（「表示」の箱のボタンと同じ倍率）
        s.settle(400)
        b = s.bar(job, task)
        s.page.evaluate("l => window.__ps.gantt.setSelection(l)", [b["i"]])
        s.settle(300)
        b = s.bar(job, task)
        x, y = (b["x1"] + b["x2"]) / 2, b["y"] + b["h"] / 2
        ppd = s.page.evaluate("window.__ps.gantt.ppd")
        s.page.keyboard.down("Shift")
        s.page.mouse.move(x, y)
        s.page.mouse.down()
        s.page.mouse.move(x + days * ppd, y, steps=8)
        s.settle(400)
        box = s.page.locator(".gscroll").bounding_box()
        s.page.screenshot(path=str(path), clip={"x": box["x"], "y": box["y"], "width": box["width"], "height": 230})
        # 注釈の丸（画像は切り出しなので、切り出した範囲に対する %）
        for number, px in ((1, b["x1"]), (2, b["x1"] + days * ppd)):
            s.pins.setdefault("gantt_drag", {})[number] = (round((px - box["x"]) / box["width"] * 100, 1), round((y - box["y"]) / 230 * 100, 1))
        # 見本: 選択の青い枠（元のバー）と、ドラッグ中の影（動かした先）
        s.swatch("swatch_selected", b["x1"], b["x2"], b["y"], b["h"])
        s.swatch("swatch_drag_shadow", b["x1"] + days * ppd, b["x2"] + days * ppd, b["y"], b["h"])
        s.page.mouse.up()
        s.page.keyboard.up("Shift")
        return "done"
    return setup


def _gantt_after_edit(s, path):
    """編集が確定して日程が組み直された後の場面（動いたバーが黄色の枠で強調される）。"""
    s.page.wait_for_function("document.title.includes('*')")
    s.page.wait_for_function("() => window.__ps.gantt && window.__ps.gantt.model && !document.querySelector('.statusbar').innerText.includes('計算中')")
    s.settle(900)
    moved = s.page.evaluate("window.__ps.gantt.highlighted")
    s.pin_bar("gantt_after_edit", 1, "新キャラクター", "確認", "left")
    if moved:
        b = s.bar_at(moved[0])
        s.pin_point("gantt_after_edit", 2, b["x1"], b["y"] + b["h"] / 2)
    s.pin_text_end("gantt_after_edit", 3, ".gstatus")
    if moved:  # 見本: 編集で動いた（編集したもの以外の）バーの黄色の内枠
        b = s.bar_at(moved[0])
        s.swatch("swatch_moved", b["x1"], b["x2"], b["y"], b["h"])


def _gantt_editor(job, task):
    """バーを選んで編集の欄（右）を出した場面（欄だけを撮る）。"""
    def setup(s, path):
        s.gantt()
        b = s.bar(job, task)
        s.page.evaluate("l => window.__ps.gantt.setSelection(l)", [b["i"]])
        s.page.wait_for_selector(".editor")
        s.settle(400)
        s.page.locator(".gside").screenshot(path=str(path))
        return "done"
    return setup


# -- 6章 計画の確定と再計画 --

def _plan_confirm(s, path):
    s.gantt()
    s.page.wait_for_function("() => { const b = document.querySelector('.plan-confirm'); return b && !b.disabled; }")
    s.page.click(".plan-confirm")
    s.page.wait_for_function("document.querySelector('.plan-chip').dataset.status === 'confirmed'")
    s.settle(900)
    _fit_all(s)


def _plan_changes(mutate):
    def setup(s, path):
        s.on_db(mutate)
        s.reload()
        s.gantt()
        _fit_all(s)  # 再読み込みのあと、前の表示位置を引き継いでいることがあるので、全体表示にそろえる
        s.settle(600)
    return setup


def _mutate_draft(db):
    jobs = {j["name"]: j for j in db.list_jobs()}
    tasks = {t["name"]: t["id"] for t in db.list_workflow_tasks(jobs["魔王"]["workflow_id"])}
    # 定例ミーティングで進み具合を反映した（状態の更新だけでは変更案にならない）
    for job in ("主人公", "ヒロイン"):
        db.update_job_task_override_fields(jobs[job]["id"], tasks["設定・仕様"], status="done")
    db.update_job_task_override_fields(jobs["主人公"]["id"], tasks["コンセプトアート"], status="in_progress")
    # 魔王の組み込みが延びることになった（10日 → 15日）
    db.update_job_task_override_fields(jobs["魔王"]["id"], tasks["組み込み"], override_days=15)
    # 確定の後にジョブを追加した（このジョブのタスクは未確定になる）
    master = next(m["id"] for m in db.list_milestones() if m["name"] == "マスターアップ")
    db.add_job("村人", jobs["魔王"]["workflow_id"], master, 5, "サブ")


def _mutate_large(db):
    """影響の大きい変更。モーションチームのラインが確定済みのタスクで埋まっているので、大きく後ろへずれる。"""
    jobs = {j["name"]: j for j in db.list_jobs()}
    tasks = {t["name"]: t["id"] for t in db.list_workflow_tasks(jobs["魔王"]["workflow_id"])}
    db.update_job_task_override_fields(jobs["魔王"]["id"], tasks["モーション制作"], override_days=30)


def _zoom(job, task, before, after, swatch=None):
    def setup(s, path):
        s.zoom_to_bar(job, task, before, after)
        s.page.evaluate("window.__ps.gantt.setSelection([])")
        s.settle(400)
        if swatch:
            s.swatch_bar(swatch, job, task, below=10)
    return setup


def _jobs_plan(name):
    """変更案のジョブ作成タブ。「確定」列の見出しで並べ替え、変更のあるジョブ・未確定のジョブを上に集めてから選ぶ。"""
    def setup(s, path):
        s.close_popups()
        s.tab(TAB_JOBS)
        s.page.wait_for_selector(".jheader")
        s.page.locator(".jheader >> text=/^確定$/").first.click()
        s.settle(400)
        s.select_job(name)
    return setup


def _jobs_of(name, wide=False):
    """ジョブ作成タブで指定のジョブを選ぶ。wide なら、状態・開始固定日の列まで見せるため、画面を広げて撮る。"""
    def setup(s, path):
        if wide:
            s.page.set_viewport_size({"width": 1700, "height": WINDOW_SIZE["height"]})
        s.select_job(name)
        if wide:
            s.settle(500)
            s.page.screenshot(path=str(path))
            s.page.set_viewport_size(WINDOW_SIZE)
            return "done"
    return setup


def _fit_all(s):
    s.page.evaluate("window.__ps.gantt.fit()")  # 全体表示（A キー・「表示」の箱の「全体」と同じ）
    s.settle(500)


def _with_plan_menu(setup):
    """場面を作ったあと、上部バーの状態の札のメニューを開いて撮る（状態の説明と、確定の操作が写るように）。"""
    def wrapped(s, path):
        result = setup(s, path)
        s.page.wait_for_function("() => window.__ps.state.app.plan_band.ready")
        s.plan_menu()
        return result
    return wrapped


def _replan_dialog(s, path):
    _FakeDate.today_value = PLAN_TODAY
    try:
        s.gantt()
        s.plan_action("replan")
        s.page.wait_for_selector("#replan-base")
        s.settle(500)
        s.dialog_shot(path)
        s.page.keyboard.press("Escape")
    finally:
        _FakeDate.today_value = SHOT_TODAY
    return "done"


def _plan_replanned(s, path):
    """全面再計画を実行した後の場面（結果は変更案として表示される）。"""
    _FakeDate.today_value = PLAN_TODAY
    try:
        s.gantt()
        s.plan_action("replan")
        s.page.wait_for_selector("#replan-base")
        s.page.fill("#replan-base", PLAN_TODAY.isoformat())
        s.page.click(".dialog .btn.primary")
        s.page.wait_for_function("document.querySelector('.plan-chip').dataset.status === 'draft'")
        s.settle(900)
        _fit_all(s)
    finally:
        _FakeDate.today_value = SHOT_TODAY


# -- サンプルを作る関数（一時フォルダを受けてパスを返す。key で「同じサンプルを続けて使う」か判定する） --

def _copy_of(src, name, key):
    def build(tmp):
        path = Path(tmp) / name
        shutil.copy(src, path)
        return path
    build.key = key
    return build


def _bar_legend(tmp):
    """バーの見た目を1種類ずつ並べた小さなプロジェクト。ジョブ名がそのまま見た目の説明になる。"""
    path = Path(tmp) / "バーの見た目.pschedule"
    if path.exists():
        path.unlink()
    db = ProjectDatabase.create_new(str(path))
    db.set_project("バーの見た目", "2026-10-05")
    db.set_distribution_ratio(0.0)
    deadline = db.add_milestone("締切", "2026-11-13", "")
    early = db.add_milestone("早い締切", "2026-10-14", "")
    planner = db.add_team("プランナー", None)
    art = db.add_team("アート", None)
    wf = db.add_workflow("制作")
    spec = db.add_workflow_task(wf, "仕様作成", planner, 3)
    make = db.add_workflow_task(wf, "制作", art, 5)
    check = db.add_workflow_task(wf, "確認", planner, 2)
    db.add_task_dependency(wf, spec, make)
    db.add_task_dependency(wf, make, check)
    db.add_job("通常のタスク", wf, deadline, 1)
    db.add_job("締切に間に合わない", wf, early, 2)
    pinned = db.add_job("開始日を固定", wf, deadline, 3)
    broken = db.add_job("固定どおりに置けない", wf, deadline, 4)
    db.upsert_job_task_override(pinned, spec, start_pin_date="2026-10-12")
    db.upsert_job_task_override(broken, make, start_pin_date="2026-10-06")  # 仕様作成（10/05〜10/07）が終わる前に固定
    db.save()
    db.close()
    return path


_bar_legend.key = ("bar_legend",)


def _placement_example(percent):
    """配置コントロールの効果を見せる小さなプロジェクト。ライン数を「指定なし」にして、違いだけが日程に出るようにする。"""
    def build(tmp):
        path = Path(tmp) / "配置の例.pschedule"
        if path.exists():
            path.unlink()
        db = ProjectDatabase.create_new(str(path))
        db.set_project("配置の例", "2026-10-05")
        db.set_distribution_ratio(percent / 100)
        release = db.add_milestone("配信", "2026-11-13", "")
        planner = db.add_team("プランナー", None)
        art = db.add_team("アート", None)
        wf = db.add_workflow("追加コンテンツ制作")
        spec = db.add_workflow_task(wf, "仕様作成", planner, 3)
        make = db.add_workflow_task(wf, "アート制作", art, 5)
        check = db.add_workflow_task(wf, "確認", planner, 2)
        db.add_task_dependency(wf, spec, make)
        db.add_task_dependency(wf, make, check)
        for name, priority in (("新キャラクター", 1), ("新ステージ", 2), ("新アイテム", 3)):
            db.add_job(name, wf, release, priority)
        db.save()
        db.close()
        return path
    build.key = ("placement", percent)
    return build


# 本文（docs/user_guide/ja/03_quickstart.md）の手順と同じ内容を、手順 step まで進めた状態のプロジェクトを作る。
# 本文の手順を変えたら、ここも合わせて変える。
TUTORIAL_NAME = "はじめてのアップデート"


def _tutorial(step):
    def build(tmp):
        path = Path(tmp) / f"{TUTORIAL_NAME}.pschedule"
        if path.exists():
            path.unlink()
        db = ProjectDatabase.create_new(str(path))
        db.set_project(TUTORIAL_NAME, "2026-10-05")  # 手順1: 基本情報
        db.add_milestone("配信", "2026-11-13", "")
        planner = db.add_team("プランナー", 1)
        art = db.add_team("アート", 2)
        if step >= 1.5:  # 手順2: ワークフロー（1.5 はタスクを1件だけ追加した途中の状態）
            wf = db.add_workflow("追加コンテンツ制作")
            spec = db.add_workflow_task(wf, "仕様作成", planner, 3)
        if step >= 2 and step != 1.5:
            artwork = db.add_workflow_task(wf, "アート制作", art, 5)
            check = db.add_workflow_task(wf, "確認", planner, 2)
            db.add_task_dependency(wf, spec, artwork)
            db.add_task_dependency(wf, artwork, check)
        if step >= 3:  # 手順3: ジョブ
            milestone = db.list_milestones()[0]["id"]
            for name, priority in (("新キャラクター", 1), ("新ステージ", 2), ("新アイテム", 3)):
                db.add_job(name, wf, milestone, priority)
        if step >= 4:  # 手順4: 配置コントロールを「最速」にする
            db.set_distribution_ratio(0.0)
        if step >= 5:  # 手順5: 条件を変えてみる
            db.update_team(planner, "プランナー", 2)
        db.save()
        db.close()
        return path
    build.key = ("tutorial", step)
    return build


# -- 見本（ガントの見た目の一覧に並べる小さな画像）。場面の中で、バーの周りを切り出して保存する --
SWATCH_PAD = (24, 14)  # バーの左右・上下に足す余白（CSS ピクセル）


def _legend_swatches(s, path):
    """gantt_legend の場面: 通常・締切超過・固定どおりに置けない・開始日を固定、の4つを切り出す。"""
    s.gantt()
    s.page.evaluate("window.__ps.gantt.setZoom(34)")  # 日単位（「表示」の箱のボタンと同じ倍率）
    s.settle(400)
    for name, job, task, right in (("swatch_normal", "通常のタスク", "制作", 0), ("swatch_overrun", "締切に間に合わない", "制作", 46),
                                   ("swatch_pin_conflict", "固定どおりに置けない", "制作", 0), ("swatch_pinned", "開始日を固定", "仕様作成", 0)):
        s.swatch_bar(name, job, task, right=right)
    return "done"  # 見本の画像だけを保存する（この場面自体の画像は無い）


def _status_swatches(s, path):
    """完了・進行中の見本（バーの右端の丸の目印）。バーの見た目の場面のサンプルで、状態を記録してから切り出す。"""
    def mutate(db):
        job = next(j for j in db.list_jobs() if j["name"] == "通常のタスク")
        tasks = {x["name"]: x["id"] for x in db.list_workflow_tasks(job["workflow_id"])}
        db.update_job_task_override_fields(job["id"], tasks["仕様作成"], status="done")
        db.update_job_task_override_fields(job["id"], tasks["制作"], status="in_progress")
    s.on_db(mutate)
    s.reload()
    s.gantt()
    s.page.evaluate("window.__ps.gantt.setZoom(34)")  # 日単位（「表示」の箱のボタンと同じ倍率）
    s.settle(500)
    s.swatch_bar("swatch_done", "通常のタスク", "仕様作成")
    s.swatch_bar("swatch_in_progress", "通常のタスク", "制作")
    return "done"


# (画像の名前, 開くサンプル, 場面を作る関数)。撮りたい場面はここに足す。
# 開くサンプルは、ファイルのパス・一時フォルダを受けてパスを返す関数・None（何も開いていない起動直後）のいずれか。
# 場面の関数が "done" を返したときは、関数の中で画像を保存している（ダイアログや一部分だけを撮る場面）。
SHOTS = [
    ("startup", None, lambda s, path: None),
    ("options_dialog", None, _options_dialog),
    ("about_box", None, _about_box),
    ("basic_info_tab", NEW_TITLE, _show(TAB_BASIC)),
    ("workflows_tab", NEW_TITLE, _show(TAB_WORKFLOWS)),
    ("jobs_tab", NEW_TITLE, _show(TAB_JOBS)),
    ("gantt_tab", NEW_TITLE, _show(TAB_GANTT)),
    ("gantt_days", NEW_TITLE, _gantt_days),
    ("analysis_tab", NEW_TITLE, _analysis("マイルストーン")),
    ("analysis_team", NEW_TITLE, _analysis("チーム")),
    ("workflows_table", NEW_TITLE, _workflow("キャラクター制作", table=True)),
    ("workflows_cutscene", NEW_TITLE, _workflow("カットシーン制作")),
    ("jobs_opening", NEW_TITLE, _jobs_opening),
    ("tutorial_1_basic_info", _tutorial(1), _show(TAB_BASIC)),
    ("tutorial_2_task_dialog", _tutorial(1.5), _task_dialog),
    ("tutorial_2_workflow", _tutorial(2), _show(TAB_WORKFLOWS)),
    ("tutorial_3_jobs", _tutorial(3), _show(TAB_JOBS)),
    ("tutorial_4_gantt", _tutorial(4), _show(TAB_GANTT)),
    # 5章 ガントチャートの編集（チュートリアル手順4の状態を使う）。影がほかのバーと重ならないよう、行の最後のタスクを右へ動かす
    ("gantt_drag", _tutorial(4), _gantt_drag("新キャラクター", "確認", 10)),
    ("gantt_after_edit", _tutorial(4), _gantt_after_edit),
    ("gantt_editor", _tutorial(4), _gantt_editor("新アイテム", "アート制作")),
    ("tutorial_5_gantt", _tutorial(5), _show(TAB_GANTT)),
    ("gantt_legend", _bar_legend, _show(TAB_GANTT)),
    ("gantt_legend_swatches", _bar_legend, _legend_swatches),
    ("status_swatches", _bar_legend, _status_swatches),
    # 8章B アップデートの制作（確定してから、進み具合を記録した状態を見せる）
    ("update_plan_gantt", _copy_of(UPDATE, "冬のアップデートの制作.pschedule", ("update_plan",)), _plan_confirm),
    ("update_plan_jobs", _copy_of(UPDATE, "冬のアップデートの制作.pschedule", ("update_plan",)), _jobs_of("新キャラクター", wide=True)),
    ("update_plan_analysis", _copy_of(UPDATE, "冬のアップデートの制作.pschedule", ("update_plan",)), _analysis("マイルストーン")),
    # 7章 配置コントロールの効果（チャートの部分だけを切り出す）
    ("placement_0", _placement_example(0), _show(TAB_GANTT)),
    ("placement_70", _placement_example(70), _show(TAB_GANTT)),
    ("placement_100", _placement_example(100), _show(TAB_GANTT)),
    # 6章 計画の確定と再計画（同じコピーに対して、この順に操作を重ねる）
    ("plan_confirmed", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _with_plan_menu(_plan_confirm)),
    ("plan_draft", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _with_plan_menu(_plan_changes(_mutate_draft))),
    ("plan_draft_changed", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _zoom("魔王", "組み込み", 40, 40, "swatch_baseline")),
    ("plan_draft_new", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _zoom("村人", "モデル制作", 50, 60, "swatch_unconfirmed")),
    ("plan_draft_jobs", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _with_plan_menu(_jobs_plan("魔王"))),
    ("plan_draft_large", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _with_plan_menu(_plan_changes(_mutate_large))),
    ("plan_draft_large_zoom", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _zoom("魔王", "モーション制作", 130, 70)),
    ("plan_replan_dialog", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _replan_dialog),
    ("plan_replanned", _copy_of(NEW_TITLE, "新作タイトルの制作.pschedule", ("plan",)), _plan_replanned),
]


# 本文の注釈の丸（番号つき）の位置。場面ごとに、画面の要素から位置を求める。結果は撮影の最後に表示する
# （それを 04〜08 章の `<span class="pin" style="left:…;top:…">` に写す。画面を変えたら、ここを実行し直して写し直す）
def _pins_gantt_tab(s):
    n = "gantt_tab"
    s.pin_el(n, 1, ".menubar .menu > button:has-text('ヘルプ')", "right")  # メニューの並びの右端（メニュー全体を指す）
    s.pin_el(n, 2, ".plan-chip", "bottom")  # 上部バーの状態の札
    s.pin_el(n, 3, ".plan-confirm", "bottom")  # ガントのツールバーの確定のボタン
    s.pin_el(n, 4, ".tab:has-text('ガントチャート')", "top")
    s.pin_el(n, 5, ".filter-btn", "bottom")  # タブの中身（操作の欄の絞り込みのボタンを指す）
    s.pin_text_end(n, 6, ".statusbar .path bdi")


def _pins_legend(s):
    n = "gantt_legend"
    s.pin_el(n, 1, ".late-chip", "right")  # 締切に間に合わないジョブの数（押すと警告の文）
    box = s.page.locator(".gscroll").bounding_box()
    ms = s.page.evaluate("window.__ps.gantt.model.data.milestones.map((m) => [m.name, m.day])")
    day = next(d for name, d in ms if name == "締切")
    s.pin_point(n, 2, s.page.evaluate("(d) => window.__ps.gantt.pageX(d)", day), box["y"] + 120)
    s.pin_bar(n, 3, "通常のタスク", "制作", "left")
    s.pin_bar(n, 4, "締切に間に合わない", "制作", "left")
    s.pin_bar(n, 5, "固定どおりに置けない", "制作", "left")
    s.pin_bar(n, 6, "開始日を固定", "仕様作成", "left")


def _pins_plan_confirmed(s):
    s.pin_el("plan_confirmed", 1, ".plan-chip", "leftout")
    s.pin_el("plan_confirmed", 2, ".plan-pop-actions", "leftout")


def _pins_plan_draft(s):
    s.pin_el("plan_draft", 1, ".plan-pop-head span", "leftout")
    s.pin_el("plan_draft", 2, ".plan-pop-actions", "leftout")


def _pins_changed(s):
    s.pin_bar("plan_draft_changed", 1, "魔王", "確認", "right")
    b = s.bar_pos("魔王", "組み込み")
    s.pin_point("plan_draft_changed", 2, (b["x1"] + b["x2"]) / 2, b["y"] + b["h"] + 3)


def _pins_jobs_draft(s):
    n = "plan_draft_jobs"
    s.pin_el(n, 1, ".plan-pop-head span", "leftout")
    s.pin_el(n, 2, "th:has-text('確定日程')")
    s.pin_el(n, 3, ".jrow:has(.plan-unconfirmed) .c-plan")
    s.pin_el(n, 4, ".jrow:has(.plan-changed) .c-plan")


def _pins_large_zoom(s):
    s.pin_bar("plan_draft_large_zoom", 1, "魔王", "組み込み", "left")
    b = s.bar_pos("魔王", "モーション制作")
    s.pin_point("plan_draft_large_zoom", 2, b["x1"] + (b["x2"] - b["x1"]) * 0.5, b["y"] + b["h"] + 3)


def _pins_tutorial_4(s):
    n = "tutorial_4_gantt"
    for number, job in ((1, "新キャラクター"), (2, "新ステージ"), (3, "新アイテム")):
        s.pin_bar(n, number, job, "仕様作成", "left")


def _pins_update_plan(s):
    s.pin_bar("update_plan_gantt", 1, "イベントクエスト", "仕様作成", "left")


PIN_RULES = {
    "gantt_tab": _pins_gantt_tab, "gantt_legend": _pins_legend, "plan_confirmed": _pins_plan_confirmed, "plan_draft": _pins_plan_draft,
    "plan_draft_changed": _pins_changed, "plan_draft_jobs": _pins_jobs_draft, "plan_draft_large_zoom": _pins_large_zoom,
    "tutorial_4_gantt": _pins_tutorial_4, "update_plan_gantt": _pins_update_plan,
}


# チャートの部分だけを切り出す場面（配置コントロールの比較。画面全体だと見比べにくい）
CHART_ONLY = {"placement_0", "placement_70", "placement_100"}


def _open_sample(s, sample, tmp):
    """サンプルを一時フォルダへコピーして開く（元のファイルは変えない）。"""
    if callable(sample):
        project = sample(tmp)
    else:
        project = Path(tmp) / sample.name
        shutil.copy(sample, project)
    s.open(project)


_HIDE_JS = """([full, name, dir]) => {
  // Preact が持っている文字のノードの中身だけを書き換える（ノードごと作り直すと、次の描画で文字が重なって増える）
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.nodeValue.includes(full)) n.nodeValue = n.nodeValue.replace(full, name);
    if (dir && n.nodeValue.includes(dir)) n.nodeValue = n.nodeValue.replace(dir + "/", "");
  }
}"""


def _hide_temp_path(s, tmp):
    """開いたファイルのパス・設定ファイルの保存先に、一時フォルダのパスが写り込まないよう、ファイル名だけにする。"""
    if s.project is not None:
        s.page.evaluate(_HIDE_JS, [str(s.project), s.project.name, str(tmp)])


def _write_pins(language, all_pins):
    """求めた丸の位置を、本文（docs/user_guide/<言語>/*.md）の <span class="pin" style="left:…;top:…"> に書き戻す。
    画像 images/<名前>.png を載せている <div class="annotated"> の中の、同じ番号の丸だけを書き換える。"""
    import re
    for md in sorted((ROOT / "docs" / "user_guide" / language).glob("*.md")):
        text = md.read_text(encoding="utf-8")
        original = text
        for name, pins in all_pins.items():
            start = text.find(f"images/{name}.png")
            if start < 0:
                continue
            # 画像を載せている注釈つきの図（<div class="annotated"> … </div>）の中だけを対象にする
            block = text.rfind('<div class="annotated">', 0, start)
            end = text.find("</div>", start)
            if block < 0 or "</div>" in text[block:start] or end < 0:
                continue  # この画像は、注釈の丸の無い図に載せている
            start = block
            segment = text[start:end]
            for number, (x, y) in pins.items():
                pattern = r'(<span class="pin" style=")left:[\d.]+%;top:[\d.]+%(">' + str(number) + r'</span>)'
                segment = re.sub(pattern, lambda m: f"{m.group(1)}left:{x}%;top:{y}%{m.group(2)}", segment)
            text = text[:start] + segment + text[end:]
        if text != original:
            md.write_text(text, encoding="utf-8")
            print(f"updated pins in {md.relative_to(ROOT)}")


def capture(language, only=None):
    from playwright.sync_api import sync_playwright

    out_dir = OUT_ROOT / language
    out_dir.mkdir(parents=True, exist_ok=True)
    i18n.set_language(language)
    saved = []
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        settings = AppSettings(str(Path(tmp) / "settings.ini"))
        settings.set("language", language)  # オプション画面の表示言語が撮影環境の OS の言語にならないよう、撮る言語にそろえる
        api = Api(settings=settings, events=EventQueue())
        server = make_server(api)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            try:
                browser = pw.chromium.launch()
            except Exception:  # noqa: BLE001 - 同梱版が無い環境では、置いてある Chromium を使う
                paths = glob.glob("/opt/pw-browsers/chromium")
                if not paths:
                    raise
                browser = pw.chromium.launch(executable_path=paths[0], args=["--no-sandbox"])
            context = browser.new_context(viewport=WINDOW_SIZE, device_scale_factor=2)
            page = context.new_page()
            page.goto(server.url)
            page.wait_for_selector(".menubar")
            s = Shooter(page, api, tmp, language)
            s.out = out_dir
            opened = None
            for name, sample, setup in SHOTS:
                if only and name not in only and not (name in ("gantt_legend_swatches", "status_swatches") and "gantt_legend" in only):
                    continue
                key = getattr(sample, "key", sample)
                if sample is not None and key != opened:
                    _open_sample(s, sample, tmp)
                    opened = key
                path = out_dir / f"{name}.png"
                result = setup(s, path)
                if name in PIN_RULES:
                    PIN_RULES[name](s)
                if result != "done":
                    s.settle(300)
                    _hide_temp_path(s, tmp)
                    if name in CHART_ONLY:
                        box = page.locator(".gscroll").bounding_box()
                        page.screenshot(path=str(path), clip=box)
                    else:
                        page.screenshot(path=str(path))
                saved.append(path)
                print(f"saved {path.relative_to(ROOT)}")
            context.close()
            browser.close()
            if s.pins:
                _write_pins(language, s.pins)
        finally:
            server.shutdown()
            server.server_close()
            api.shutdown()
            i18n.set_language("ja")
    return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--lang", default="ja", help="表示言語（ja / en / vi / zh_CN）")
    parser.add_argument("--only", nargs="*", help="この名前の場面だけ撮る")
    args = parser.parse_args()
    capture(args.lang, set(args.only) if args.only else None)


if __name__ == "__main__":
    main()
