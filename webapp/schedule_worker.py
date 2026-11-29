"""
スケジューリング結果のキャッシュと、別スレッドでの計算（旧デスクトップ版の schedule_cache.py の
`ScheduleCache` と同じ役割を、Qt を使わずに行う。docs/web_migration_plan.md 2-1 の3）。

今の `ScheduleCache` が守っている規約をそのまま引き継ぐ。

- DB の読み出し（`build_frames` など）は DB のスレッドで行い、計算（`compute_*`）だけを
  別スレッドで行う。計算スレッドは DB に触れない
- 結果には、要求した時点の `db.revision` を刻む（完了時点の revision を刻むと、計算中の
  編集が反映されないままになる）
- 同じ revision の計算が進行中なら、重ねて起動しない
- 追い越された古い要求の結果は捨てる（通し番号）
- 検証エラー・計算の失敗は例外にせず、`error_message` に入れて知らせる

結果（またはエラー）が変わるたびに `on_updated` を呼ぶ。`ensure_fresh` ・`compute_now` は DB の
スレッドから呼ぶ。`on_updated` は計算スレッド（または `ensure_fresh` を呼んだスレッド）から呼ばれる。
"""

import itertools
import threading

from gui.gantt_generator import (
    build_display,
    build_frames,
    build_plan,
    compute_schedule_from_frames,
    compute_schedule_with_plan,
    validate_for_generation,
)
from gui.plan_confirmation import PlanState
from i18n import tr
from project_scheduler import SchedulingError


_serials = itertools.count(1)


class ScheduleWorker:
    def __init__(self, db, on_updated=None):
        self.db = db
        self.serial = next(_serials)  # プロジェクトを開き直すと別の値になる（画面が結果を使い回すときの区別）
        self.on_updated = on_updated
        self.result_df = None
        self.display = None
        self.error_message = None
        self.plan_state = None  # result_df と同じ時点の確定の状態
        self.plan_info = None   # 確定を踏まえた計算の情報（影響範囲など）
        self._computed_revision = None
        self._computing_revision = None
        self._request_seq = 0
        self._pending = None  # 計算中の要求に対応する (display, plan_state, revision)
        self._lock = threading.RLock()
        self._threads = []

    # -- 状態 -----------------------------------------------------------------------------

    def is_fresh(self):
        with self._lock:
            return self.result_df is not None and self._computed_revision == self.db.revision

    def is_pending(self):
        with self._lock:
            return self._computing_revision is not None

    def status(self):
        """画面に渡す状態。`fresh`（最新の結果あり）・`pending`（計算中）・`error`・`stale`
        （まだ計算していない、または古い）のどれか。"""
        with self._lock:
            if self.error_message is not None:
                return {"state": "error", "message": self.error_message}
            if self._computing_revision is not None:
                return {"state": "pending", "message": None}
            if self.result_df is not None and self._computed_revision == self.db.revision:
                return {"state": "fresh", "message": None}
            return {"state": "stale", "message": None}

    # -- 要求 -----------------------------------------------------------------------------

    def ensure_fresh(self):
        """DB の今の内容で結果を最新にする。最新ならすぐ戻る。古ければ計算を始め、
        完了したら on_updated を呼ぶ。検証エラーは、その場でエラーとして知らせる。"""
        errors = validate_for_generation(self.db)
        if errors:
            self._cancel_pending()
            self._set_error(tr("スケジューリングできません。以下を解決してください:\n- ") + "\n- ".join(errors))
            return
        with self._lock:
            if self.result_df is not None and self._computed_revision == self.db.revision:
                return
            if self._computing_revision == self.db.revision:
                return  # 同じ内容を対象にした計算が進行中

        # DB の読み出しはこのスレッド（DB のスレッド）で行い、DataFrame だけを計算スレッドへ渡す。
        # revision は、渡す DataFrame 群が対応する時点の値として、build_frames() の直前で読む。
        request_revision = self.db.revision
        try:
            frames = build_frames(self.db)
            display = build_display(self.db)
            plan_state = PlanState(self.db)
            plan = build_plan(self.db, plan_state)
            ratio = self.db.get_project()["distribution_ratio"]
        except Exception as e:  # noqa: BLE001 - 未完成なデータでも落とさない
            self._cancel_pending()
            self._set_error(tr("スケジューリングに失敗しました: {e}", e=e))
            return

        with self._lock:
            self.error_message = None
            self._pending = (display, plan_state, request_revision)
            self._computing_revision = request_revision
            self._request_seq += 1
            seq = self._request_seq
            thread = threading.Thread(
                target=self._run, args=(seq, frames, ratio, plan), name=f"schedule-{seq}", daemon=True)
            self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        thread.start()

    def compute_now(self):
        """今の DB の内容に対する結果を、その場で返す（検証エラー・失敗なら None）。
        最新の結果があればそれを、無ければこのスレッドで計算する（キャッシュには入れない）。
        タスクを進行中・完了にしたとき、その時点の日程を実績として記録するのに使う。"""
        if self.is_fresh():
            return self.result_df
        if validate_for_generation(self.db):
            return None
        try:
            frames = build_frames(self.db)
            plan = build_plan(self.db, PlanState(self.db))
            ratio = self.db.get_project()["distribution_ratio"]
            if plan is None:
                return compute_schedule_from_frames(frames, verbose=False, distribution_ratio=ratio)
            return compute_schedule_with_plan(frames, plan, verbose=False, distribution_ratio=ratio)[0]
        except Exception:  # noqa: BLE001 - 記録できないだけで、編集そのものは止めない
            return None

    # -- 計算スレッド ---------------------------------------------------------------------------

    def _run(self, seq, frames, ratio, plan):
        """計算スレッドの本体。DB には触れない。"""
        info = None
        try:
            if plan is not None:
                result_df, info = compute_schedule_with_plan(
                    frames, plan, verbose=False, distribution_ratio=ratio)
            else:
                result_df = compute_schedule_from_frames(frames, verbose=False, distribution_ratio=ratio)
        except SchedulingError as e:
            self._finished(seq, error=str(e))
        except Exception as e:  # noqa: BLE001 - 計算スレッドで例外を握りつぶさない
            self._finished(seq, error=tr("予期しないエラー: {e}", e=e))
        else:
            self._finished(seq, result_df=result_df, info=info)

    def _finished(self, seq, result_df=None, info=None, error=None):
        with self._lock:
            if seq != self._request_seq:
                return  # 追い越された古い要求の結果なので捨てる
            if error is not None:
                self._computing_revision = None
                self._pending = None
                self._set_error(tr("スケジューリングに失敗しました: {message}", message=error))
                return
            display, plan_state, revision = self._pending
            self.result_df = result_df
            self.display = display
            self.plan_state = plan_state
            self.plan_info = info
            self._computed_revision = revision
            self._computing_revision = None
            self._pending = None
            self.error_message = None
        self._notify()

    def _set_error(self, message):
        with self._lock:
            self.result_df = None
            self.display = None
            self._computed_revision = None
            self.error_message = message
        self._notify()

    def _cancel_pending(self):
        """進行中の要求の結果を無視する（通し番号を進めるだけ）。"""
        with self._lock:
            self._request_seq += 1
            self._computing_revision = None
            self._pending = None

    def _notify(self):
        if self.on_updated is not None:
            self.on_updated()

    def shutdown(self, timeout=30.0):
        """DB を閉じる前に、走っている計算の終了を待つ。結果は捨てる。"""
        self._cancel_pending()
        with self._lock:
            threads, self._threads = self._threads, []
        for thread in threads:
            thread.join(timeout)
        return not any(t.is_alive() for t in threads)
