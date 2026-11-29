# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller の spec（ProjectScheduler.exe）。ふだんはリポジトリ直下の build.py から使う:
#
#   python build.py            # exe と利用者ガイドのPDFを作り、dist/ にまとめる
#
# 直接使うときは（Windows で。PyInstaller はクロスコンパイルできない — docs/packaging.md）:
#
#   pip install -r requirements-build.txt
#   pyinstaller packaging/ProjectScheduler.spec
#
# フォルダ配布（--onedir）にする。dist/ProjectScheduler/ に ProjectScheduler.exe と _internal/（Python・依存
# ライブラリ・画面〈web/〉・訳〈locales/〉・アイコン・ライセンス文）ができ、フォルダごと配る。
# 実行時は sys._MEIPASS（= _internal/）から読む（webapp/main.py の web_dir()、i18n.py、webapp/licenses.py）。
# 1ファイル（--onefile）より起動が速く、起動のたびに一時フォルダへ展開しない。

import os
import sys

block_cipher = None

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(SPEC), ".."))
APP_NAME = "ProjectScheduler"

# ファイルのプロパティ（詳細）に出るバージョン情報。番号は app_version.py が唯一の定義。
sys.path.insert(0, REPO_ROOT)
from app_version import APP_VERSION, windows_version_tuple  # noqa: E402

VERSION_NUMBERS = windows_version_tuple()
VERSION_FILE = os.path.join(REPO_ROOT, "build", "version_info.txt")
os.makedirs(os.path.dirname(VERSION_FILE), exist_ok=True)
with open(VERSION_FILE, "w", encoding="utf-8") as f:
    f.write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={VERSION_NUMBERS}, prodvers={VERSION_NUMBERS},
                    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable("040904B0", [
      StringStruct("FileDescription", "ProjectScheduler"),
      StringStruct("FileVersion", "{APP_VERSION}"),
      StringStruct("InternalName", "{APP_NAME}"),
      StringStruct("OriginalFilename", "{APP_NAME}.exe"),
      StringStruct("ProductName", "ProjectScheduler"),
      StringStruct("ProductVersion", "{APP_VERSION}"),
    ])]),
    VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
  ],
)
""")

ICON = os.path.join(REPO_ROOT, "assets", "icon", "app_icon.ico")

# 第三者のソフトウェアのライセンス文（webapp/licenses.py）。ビルドの環境のパッケージ情報から作り、
# exe の中（画面のバージョン情報から読む）に入れる。build.py は配布フォルダの一番上にも置く
from webapp.licenses import FILE_NAME as LICENSES_NAME, build_text  # noqa: E402

LICENSES_FILE = os.path.join(REPO_ROOT, "build", LICENSES_NAME)
with open(LICENSES_FILE, "w", encoding="utf-8") as f:
    f.write(build_text(APP_VERSION))

a = Analysis(
    [os.path.join(REPO_ROOT, "run_web.py")],
    pathex=[REPO_ROOT],
    binaries=[],
    datas=[
        # 画面（HTML・CSS・JS。webapp/main.py の web_dir() が sys._MEIPASS/web から読む）
        (os.path.join(REPO_ROOT, "web"), "web"),
        # 多言語対応の辞書（i18n.py が sys._MEIPASS/locales から読む）
        (os.path.join(REPO_ROOT, "locales"), "locales"),
        (ICON, os.path.join("assets", "icon")),
        (LICENSES_FILE, "."),
    ],
    # pandas は project_scheduler.py が、webview は webapp/main.py が関数の中で import するので明示する
    # （pywebview の Windows 用の部品〈WebView2・pythonnet〉は pyinstaller-hooks-contrib のフックが集める）
    hiddenimports=["pandas", "webview"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # アプリが使わないのに、開発環境に入っていると拾われがちなもの。サイズとビルドの失敗を避けるため外す
    # （cryptography は、破損した／非互換なシステム版が検出されてビルドを失敗させることがあった）
    excludes=["cryptography", "PySide6", "PyQt5", "PyQt6", "tkinter", "playwright", "pytest", "IPython", "matplotlib"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # 依存ライブラリは exe に埋め込まず、下の COLLECT で _internal/ に置く
    name=APP_NAME,
    # エクスプローラー・デスクトップのショートカット・タスクバーに出るアイコン。
    # 原画は assets/icon/app_icon.svg、生成は scripts/build_icon.py。
    icon=ICON,
    # ファイルのプロパティに出るバージョン情報（上で app_version.py から生成）
    version=VERSION_FILE,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,  # 窓のアプリなのでコンソールウィンドウを出さない
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name=APP_NAME,
)
