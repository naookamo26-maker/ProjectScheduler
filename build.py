"""配布物を手元で作る: アプリの exe と利用者ガイドの PDF を作り、1つのフォルダと zip にまとめる。

    python build.py                 # exe と PDF を作って dist/ にまとめる
    python build.py --install       # 先に requirements-build.txt のパッケージを入れる
    python build.py --test          # 先にテスト（pytest）を回し、通ったときだけ作る
    python build.py --no-guide      # 利用者ガイドの PDF を作らない（exe だけ）
    python build.py --guide-only    # 利用者ガイドの PDF だけ作る

できあがるもの（バージョンは app_version.py の APP_VERSION）。フォルダごと配る（exe だけでは動かない）:

    dist/ProjectScheduler-<バージョン>/ProjectScheduler.exe
    dist/ProjectScheduler-<バージョン>/_internal/                 # Python・依存ライブラリ・画面など
    dist/ProjectScheduler-<バージョン>/user_guide_ja.pdf
    dist/ProjectScheduler-<バージョン>/THIRD_PARTY_LICENSES.txt   # 第三者のソフトウェアのライセンス文
    dist/ProjectScheduler-<バージョン>-windows.zip               # 上のフォルダを zip にしたもの

PyInstaller はクロスコンパイルできないので、Windows 用の exe は Windows で実行して作る（Linux・macOS で
実行すると、その OS 用の実行ファイルができる）。詳しくは docs/packaging.md。
"""

import argparse
import importlib.util
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from app_version import APP_VERSION  # noqa: E402

APP_NAME = "ProjectScheduler"
SPEC = ROOT / "packaging" / f"{APP_NAME}.spec"
DIST = ROOT / "dist"
WORK = ROOT / "build" / "pyinstaller"
GUIDE_LANGUAGES = ["ja"]

# 作るものごとに要るパッケージ（import 名 → pip の名前）
APP_MODULES = {"pandas": "pandas", "numpy": "numpy", "webview": "pywebview", "requests": "requests", "keyring": "keyring",
               "PyInstaller": "pyinstaller"}
GUIDE_MODULES = {"markdown": "markdown", "playwright": "playwright", "pypdf": "pypdf"}


def step(title):
    print(f"\n== {title}", flush=True)


def run(cmd):
    print("   $ " + " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=ROOT, check=True)


def missing_modules(modules):
    return [pip_name for name, pip_name in modules.items() if importlib.util.find_spec(name) is None]


def check_requirements(need_app, need_guide):
    """足りないパッケージがあれば、入れ方を示して止める。"""
    wanted = {**(APP_MODULES if need_app else {}), **(GUIDE_MODULES if need_guide else {})}
    missing = missing_modules(wanted)
    if missing:
        sys.exit("次のパッケージが入っていません: " + ", ".join(missing)
                 + "\n   python build.py --install で入れてから、もう一度実行してください"
                 + "\n   （または pip install -r requirements-build.txt）")


def install():
    step("パッケージを入れる（requirements-build.txt）")
    run([sys.executable, "-m", "pip", "install", "-r", ROOT / "requirements-build.txt"])


def run_tests():
    step("テスト")
    # Playwright の Chromium が無い環境では、画面のテスト（web）は自動で skip される
    run([sys.executable, "-m", "pytest"])


def exe_name():
    return f"{APP_NAME}.exe" if platform.system() == "Windows" else APP_NAME


def build_exe(clean):
    """PyInstaller でフォルダ配布の exe を作り、そのフォルダ（exe と _internal/）を返す。"""
    step("exe を作る（PyInstaller、フォルダ配布）")
    if platform.system() != "Windows":
        print(f"   注意: {platform.system()} で実行しているので、できるのは {platform.system()} 用の実行ファイルです"
              "（Windows 用の exe は Windows で作ってください）")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", WORK / "dist", "--workpath", WORK / "work"]
    if clean:
        cmd.append("--clean")
    run(cmd + [SPEC])
    folder = WORK / "dist" / APP_NAME
    if not (folder / exe_name()).exists():
        sys.exit(f"exe ができていません: {folder / exe_name()}")
    return folder


def build_guides(chromium):
    step("利用者ガイドの PDF を作る")
    sys.path.insert(0, str(ROOT / "scripts" / "user_guide"))
    import build_pdf  # noqa: E402 - 上で探す場所に足してから読む

    return [build_pdf.build_pdf(language, chromium=chromium) for language in GUIDE_LANGUAGES]


def write_licenses():
    """第三者のソフトウェアのライセンス文を作る（webapp/licenses.py）。exe の中には spec が入れる。"""
    from webapp.licenses import FILE_NAME, build_text

    path = ROOT / "build" / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_text(APP_VERSION), encoding="utf-8")
    return path


def package(app_folder, files, make_zip):
    """dist/ProjectScheduler-<版>/ に集めて（exe のフォルダの中身＋files）、zip にする。"""
    step("配布用にまとめる")
    target = DIST / f"{APP_NAME}-{APP_VERSION}"
    if target.exists():
        shutil.rmtree(target)
    if app_folder is not None:
        shutil.copytree(app_folder, target)
    target.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, target / Path(f).name)
    outputs = [target]
    if make_zip:
        suffix = "windows" if platform.system() == "Windows" else platform.system().lower()
        archive = DIST / f"{target.name}-{suffix}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(target.rglob("*")):
                z.write(f, f"{target.name}/{f.relative_to(target).as_posix()}")
        outputs.append(archive)
    return target, outputs


def size_text(path):
    size = sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file()) if Path(path).is_dir() else Path(path).stat().st_size
    return f"{size / 1024 / 1024:.1f} MB"


def main(argv=None):
    parser = argparse.ArgumentParser(description="ProjectScheduler の配布物（exe と利用者ガイドのPDF）を作る")
    parser.add_argument("--install", action="store_true", help="先に requirements-build.txt のパッケージを入れる")
    parser.add_argument("--test", action="store_true", help="先にテスト（pytest）を回す")
    parser.add_argument("--no-guide", action="store_true", help="利用者ガイドの PDF を作らない")
    parser.add_argument("--guide-only", action="store_true", help="利用者ガイドの PDF だけ作る（exe は作らない）")
    parser.add_argument("--no-zip", action="store_true", help="zip にしない（フォルダだけ）")
    parser.add_argument("--no-clean", action="store_true", help="PyInstaller の前回の作業結果を使い回す（速いが、まれに古いものが残る）")
    parser.add_argument("--chromium", help="PDF の印刷に使う Chromium の実行ファイル（既定: 自動で探す。Windows では Edge も使える）")
    args = parser.parse_args(argv)
    if args.no_guide and args.guide_only:
        parser.error("--no-guide と --guide-only は同時に指定できません")

    need_app, need_guide = not args.guide_only, not args.no_guide
    started = time.monotonic()
    print(f"ProjectScheduler {APP_VERSION} を作ります（Python {platform.python_version()} / {platform.system()}）")
    if args.install:
        install()
    check_requirements(need_app, need_guide)
    if args.test:
        run_tests()

    app_folder, files = None, []
    if need_app:
        app_folder = build_exe(clean=not args.no_clean)
        files.append(write_licenses())
    if need_guide:
        files.extend(build_guides(args.chromium))
    target, outputs = package(app_folder, files, make_zip=not args.no_zip)

    step(f"できあがり（{time.monotonic() - started:.0f}秒）")
    for f in sorted(target.iterdir()):
        print(f"   {f.relative_to(ROOT)}{'/' if f.is_dir() else ''}  ({size_text(f)})")
    for out in outputs[1:]:
        print(f"   {out.relative_to(ROOT)}  ({size_text(out)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
