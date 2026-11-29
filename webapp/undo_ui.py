"""
Undo/Redo と画面の UI 状態のやり取り（docs/web_migration_plan.md 2-2）。

今は `UndoManager` が変更の前後で各タブの `capture_ui_state()` を同期的に呼ぶ。Web では
画面の状態が JS 側にあるので、次の形にする。

- 画面は API を呼ぶたびに「今の UI 状態」（アクティブなタブ・選択など）を添える
- 変更系の処理の中で `UndoManager` が `capture` を呼ぶと、添えられた UI 状態が
  「変更前の UI 状態」として記録される
- 「変更後の UI 状態」は、次の呼び出しで届いた UI 状態で埋める（`schedule_after_capture` の
  代わりに、次の呼び出しの冒頭で埋める）
- Undo/Redo で復元した UI 状態は `restored` に入り、API の戻り値として画面に返す
"""

import copy


class UiStateBridge:
    """`UndoManager` の capture_ui_state / restore_ui_state / schedule_after_capture の
    3つを、画面から届いた UI 状態で満たす。"""

    def __init__(self):
        self.current = None   # 直近の呼び出しで届いた UI 状態
        self.restored = None  # 直近の Undo/Redo で復元した UI 状態
        self._after_capture = None

    def begin_call(self, ui_state):
        """API の呼び出しの冒頭で呼ぶ。届いた UI 状態を今の状態にし、直前の変更が
        「変更後の UI 状態」を待っていれば、それで埋める。"""
        if ui_state is None:
            return
        self.current = ui_state
        pending, self._after_capture = self._after_capture, None
        if pending is not None:
            pending()

    # -- UndoManager に渡すもの ---------------------------------------------------------

    def capture(self):
        # 後から画面側の値が書き換わっても記録が変わらないよう、写しを持つ
        return copy.deepcopy(self.current)

    def restore(self, state):
        self.restored = state

    def schedule_after_capture(self, fn):
        self._after_capture = fn

    # -- 後始末 ---------------------------------------------------------------------------

    def take_restored(self):
        """直近に復元した UI 状態を取り出す（取り出したら空にする）。"""
        state, self.restored = self.restored, None
        return state

    def reset(self):
        self.current = None
        self.restored = None
        self._after_capture = None
