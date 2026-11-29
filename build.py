"""配布物を手元で作る: アプリの exe と利用者ガイドの PDF を作り、1つのフォルダと zip にまとめる。

    python build.py                 # exe と PDF を作って dist/ にまとめる
    python build.py --install       # 先に requirements-build.txt のパッケージを入れる
    python build.py --test          # 先にテスト（pytest）を回し、通ったときだけ作る
    python build.py --no-guide      # 利用者ガイドの PDF を作らない（exe だけ）
    python build.py --guide-only    # 利用者ガイドの PDF だけ作る

できあがるもの（バージョンは app_version.py の APP_VERSION）:

    dist/ProjectScheduler-<バージョン>/ProjectScheduler.exe
    dist/ProjectScheduler-<バージョン>/user_guide_ja.pdf
    dist/ProjectScheduler-<バージョン>-windows.zip      # 上のフォルダを zip にしたもの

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
APP_MODULES = {"pandas": "pandas", "numpy": "numpy", "webview": "pywebview", "PyInstaller": "pyinstaller"}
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
    step("exe を作る（PyInstaller）")
    if platform.system() != "Windows":
        print(f"   注意: {platform.system()} で実行しているので、できるのは {platform.system()} 用の実行ファイルです"
              "（Windows 用の exe は Windows で作ってください）")
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", WORK / "dist", "--workpath", WORK / "work"]
    if clean:
        cmd.append("--clean")
    run(cmd + [SPEC])
    built = WORK / "dist" / exe_name()
    if not built.exists():
        sys.exit(f"exe ができていません: {built}")
    return built


def build_guides(chromium):
    step("利用者ガイドの PDF を作る")
    sys.path.insert(0, str(ROOT / "scripts" / "user_guide"))
    import build_pdf  # noqa: E402 - 上で探す場所に足してから読む

    return [build_pdf.build_pdf(language, chromium=chromium) for language in GUIDE_LANGUAGES]


def package(files, make_zip):
    """dist/ProjectScheduler-<版>/ に集めて、zip にする。"""
    step("配布用にまとめる")
    target = DIST / f"{APP_NAME}-{APP_VERSION}"
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for f in files:
        shutil.copy2(f, target / Path(f).name)
    outputs = [target]
    if make_zip:
        suffix = "windows" if platform.system() == "Windows" else platform.system().lower()
        archive = DIST / f"{target.name}-{suffix}.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(target.iterdir()):
                z.write(f, f"{target.name}/{f.name}")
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

    files = []
    if need_app:
        files.append(build_exe(clean=not args.no_clean))
    if need_guide:
        files.extend(build_guides(args.chromium))
    target, outputs = package(files, make_zip=not args.no_zip)

    step(f"できあがり（{time.monotonic() - started:.0f}秒）")
    for f in sorted(target.iterdir()):
        print(f"   {f.relative_to(ROOT)}  ({size_text(f)})")
    for out in outputs[1:]:
        print(f"   {out.relative_to(ROOT)}  ({size_text(out)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
