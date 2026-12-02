"""Redmine 連携（docs/redmine_integration_design.md）。

- `client`: Redmine REST API の通信（requests）。
- `merge`: 3者比較（アプリの値・Redmine の値・前回の同期で一致していた値。§5-1）。
- `dates`: アプリの日程（終了日 exclusive・営業日）と Redmine の日付（期日 inclusive）の変換（§6）。

画面・DB に依存しない部品だけを置く（画面からは webapp/ を通して使う）。
"""
