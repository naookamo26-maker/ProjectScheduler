"""
開いているプロジェクトの管理（docs/web_migration_plan.md 1-1）。

旧デスクトップ版の main.py（MainWindow）が持っている、プロジェクトの新規作成・開く・保存・名前を付けて
保存・未保存の管理・Undo の配線を、画面（Qt）から切り離したもの。ダイアログは出さない。
確認が要る場面（未保存の変更を捨てる・既存ファイルを上書きする）は `ApiError` の `code` で
画面に知らせ、画面が確認したうえで `force=True`・`overwrite=True` で呼び直す。

DB の接続は作ったスレッドでしか使えないので、このクラスのメソッドはすべて同じスレッド
（`webapp/api.py` の DB 専用スレッド）から呼ぶ。
"""

from pathlib import Path

from gui.db import ProjectDatabase
from gui.undo_manager import UndoManager
from i18n import tr

DEFAULT_SUFFIX = "pschedule"

CODE_UNSAVED = "unsaved"    # 未保存の変更がある（捨ててよいか確認が要る）
CODE_EXISTS = "exists"      # 補った拡張子の保存先に、既に別のファイルがある
CODE_NO_PROJECT = "no_project"


class ApiError(Exception):
    """画面に理由を返すための例外。code は画面が分岐に使う短い名前（無ければ None）。"""

    def __init__(self, message, code=None, data=None):
        super().__init__(message)
        self.code = code
        self.data = data  # 画面が続きの操作に使う付属の情報（無ければ None）


class Session:
    def __init__(self, bridge, undo_limit_bytes, on_change=None, displayed_rows_provider=None):
        """
        bridge: webapp.undo_ui.UiStateBridge
        undo_limit_bytes: Undo 履歴が使うメモリの上限
        on_change: DB が変わるたびに呼ぶ（保存以外のすべての変更の後）
        displayed_rows_provider: タスクを進行中・完了にするとき、今の日程を実績として
            記録するための材料（gui/db.py の _record_status_fact）
        """
        self.bridge = bridge
        self.undo_limit_bytes = undo_limit_bytes
        self.on_change = on_change
        self.displayed_rows_provider = displayed_rows_provider
        self.db = None
        self.undo_manager = None

    # -- 状態 -----------------------------------------------------------------------------

    @property
    def is_open(self):
        return self.db is not None

    def is_dirty(self):
        return self.db is not None and self.db.is_dirty()

    def require_open(self):
        if self.db is None:
            raise ApiError(tr("プロジェクトファイルを新規作成するか、開いてください"), CODE_NO_PROJECT)
        return self.db

    def info(self):
        """画面に渡す、開いているプロジェクトの要約。"""
        if self.db is None:
            return {"open": False, "path": None, "name": None, "dirty": False,
                    "can_undo": False, "can_redo": False, "undo_label": None, "redo_label": None}
        um = self.undo_manager
        return {
            "open": True,
            "path": self.db.path,
            "name": Path(self.db.path).name if self.db.path else None,
            "dirty": self.db.is_dirty(),
            "can_undo": um.can_undo(), "can_redo": um.can_redo(),
            "undo_label": um.undo_label() if um.can_undo() else None,
            "redo_label": um.redo_label() if um.can_redo() else None,
        }

    def set_undo_limit_bytes(self, limit):
        self.undo_limit_bytes = limit
        if self.undo_manager is not None:
            self.undo_manager.set_max_total_bytes(limit)

    # -- 新規・開く ---------------------------------------------------------------------------

    def _check_discard(self, force):
        if self.is_dirty() and not force:
            raise ApiError(tr("現在のプロジェクトに未保存の変更があります。保存しますか？"), CODE_UNSAVED)

    def new_project(self, force=False):
        """保存先は決めずに新規作成する（ファイルは初回の保存まで作らない）。"""
        self._check_discard(force)
        try:
            db = ProjectDatabase.create_new()
        except Exception as e:
            raise ApiError(tr("プロジェクトを作成できませんでした:\n{e}", e=e)) from e
        self._attach(db)

    def open_project(self, path, force=False):
        self._check_discard(force)
        try:
            db = ProjectDatabase.open_existing(str(path))
        except Exception as e:
            raise ApiError(tr("プロジェクトを開けませんでした:\n{e}", e=e)) from e
        self._attach(db)

    def _attach(self, db):
        previous = self.db
        if previous is not None:
            previous.on_change = None
            previous.undo_manager = None
        # UndoManager を繋ぐ前に確認しておく（繋いだ後の is_dirty() は Undo 履歴上の位置で
        # 判定される）。既存ファイルを開いた直後は保存済み、新規は未保存。
        opened_clean = not db.is_dirty()
        # 依存テンプレートから導かれる内容を、開いた時点で揃える（Undo 履歴・未保存の印には
        # 含めない。理由は 旧デスクトップ版の main.py の _open_database）。
        db.sync_dependency_templates()
        self.db = db
        db.on_change = self._db_changed
        db.displayed_rows_provider = self.displayed_rows_provider
        self.bridge.reset()
        # ファイルを開く・新規作成するたびに Undo 履歴も作り直す（ファイルをまたいだ Undo はしない）
        self.undo_manager = UndoManager(
            db=db,
            capture_ui_state=self.bridge.capture,
            restore_ui_state=self.bridge.restore,
            apply_db_state=db.restore_state,
            schedule_after_capture=self.bridge.schedule_after_capture,
            max_total_bytes=self.undo_limit_bytes,
        )
        db.undo_manager = self.undo_manager
        if opened_clean:
            self.undo_manager.mark_clean()
        if previous is not None:
            previous.close()

    def _db_changed(self):
        if self.on_change is not None:
            self.on_change()

    # -- 保存 -----------------------------------------------------------------------------------

    def save(self):
        """上書き保存。保存先が未定（新規の初回保存）なら、画面に名前を付けるよう求める
        （`needs_path` が True の結果を返す）。"""
        db = self.require_open()
        if db.path is None:
            return {"saved": False, "needs_path": True}
        try:
            db.save()
        except Exception as e:
            raise ApiError(tr("保存できませんでした:\n{e}", e=e)) from e
        return {"saved": True, "needs_path": False, "path": db.path}

    def save_as(self, path, overwrite=False):
        db = self.require_open()
        path = str(path)
        if not path.endswith(f".{DEFAULT_SUFFIX}"):
            # 画面のファイルダイアログが確認済みの上書きは、拡張子を補う前のパスに対するもの。
            # 補った実際の保存先が既存のファイルと衝突するときは、見えていない別のファイルを
            # 無確認で上書きしないよう、改めて確認する。
            path = f"{path}.{DEFAULT_SUFFIX}"
            if Path(path).exists() and not overwrite:
                raise ApiError(
                    tr("'{name}' は既に存在します。上書きしますか？", name=Path(path).name), CODE_EXISTS)
        try:
            db.save_as(path)
        except Exception as e:
            raise ApiError(tr("保存できませんでした:\n{e}", e=e)) from e
        return {"saved": True, "path": db.path}

    # -- Undo / Redo ---------------------------------------------------------------------------

    def undo(self):
        self.require_open()
        self.undo_manager.undo()
        return self.bridge.take_restored()

    def redo(self):
        self.require_open()
        self.undo_manager.redo()
        return self.bridge.take_restored()

    # -- 終了 -----------------------------------------------------------------------------------

    def close(self):
        """DB を閉じる（ウィンドウを閉じるとき。未保存の確認は済んでいる前提）。"""
        if self.db is not None:
            self.db.on_change = None
            self.db.undo_manager = None
            self.db.close()
            self.db = None
            self.undo_manager = None
