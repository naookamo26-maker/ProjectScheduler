# -*- mode: python ; coding: utf-8 -*-
# Web 画面の試作（prototype/webview_jobs/app.py）を、今のアプリ
# （packaging/ProjectSchedulerGUI.spec）と同じ --onefile 構成で .exe にする。
# 目的は配布サイズの比較（.github/workflows/compare-exe-size.yml）。
#
#   pyinstaller prototype/webview_jobs/ProjectSchedulerWeb.spec
#
# 環境変数 WITH_PLOTLY=1 のときは plotly も同梱する（今の HTML 出力を
# Python 版の plotly のまま残した場合の大きさを見るため）。
import os

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(SPEC), "..", ".."))
HERE = os.path.join(REPO_ROOT, "prototype", "webview_jobs")
WITH_PLOTLY = os.environ.get("WITH_PLOTLY") == "1"

a = Analysis(
    [os.path.join(HERE, "app.py")],
    pathex=[REPO_ROOT],
    binaries=[],
    datas=[
        (os.path.join(REPO_ROOT, "locales"), "locales"),
        (os.path.join(HERE, "web"), "web"),
    ],
    hiddenimports=["pandas"] + (["plotly"] if WITH_PLOTLY else []),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Qt は使わない。環境に入っていても取り込まないよう明示的に外す。
    excludes=["cryptography", "PySide6", "shiboken6", "PyQt5", "PyQt6", "tkinter"]
    + ([] if WITH_PLOTLY else ["plotly"]),
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="ProjectSchedulerWeb",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    onefile=True,
)
