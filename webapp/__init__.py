"""画面（Web: web/）とやり取りする Python 側の層（docs/web_migration_plan.md §2）。

データ・計算の層（gui/db.py・gui/gantt_generator.py など）をそのまま使う。
（`gui/` は旧デスクトップ版〈PySide6、v2.0.0 で削除〉の名残の名前で、今は Qt に依存しない部品だけが残っている）
"""
