"""配布物に含まれる第三者のソフトウェアのライセンス文（THIRD_PARTY_LICENSES.txt）。

MIT・BSD・Apache などは、配布するときに著作権表示とライセンスの文面を添えることを条件にしている。
次のものを1つの文面にまとめる。

- 実行時に使う Python パッケージ（`requirements.txt` から、今の OS で入る依存をたどる）。文面は
  インストールされているパッケージの情報（dist-info の LICENSE など）から読む
- Python 本体（PyInstaller の exe に入る）と PyInstaller の起動部分
- `licenses/` に置いた文面（画面の JS ライブラリ、pywebview が同梱する WebView2 SDK の部品）

`build.py` がビルドの前に作って exe の中と配布フォルダに入れる。画面（バージョン情報）は
`third_party_licenses` で受け取る。exe の中ではパッケージの情報が無いので、同梱した文面を読む。
文面は法的な告知なので訳さない（英語のまま）。
"""

import importlib.metadata as metadata
import re
import sys
from pathlib import Path

from webapp.api import handler

ROOT = Path(__file__).resolve().parent.parent
FILE_NAME = "THIRD_PARTY_LICENSES.txt"
LICENSE_DIR = ROOT / "licenses"

# licenses/ の文面（パッケージの情報から取れないもの）: (見出し, ファイル名)
EXTRA_TEXTS = [
    ("Preact 10.x (MIT) - bundled in web/vendor/preact-htm.module.js", ["preact-LICENSE.txt"]),
    ("htm 3.1.1 (Apache License 2.0) - bundled in web/vendor/preact-htm.module.js", ["htm-LICENSE.txt"]),
    ("Microsoft WebView2 SDK (Microsoft.Web.WebView2.Core.dll, Microsoft.Web.WebView2.WinForms.dll) - bundled by pywebview",
     ["webview2-sdk-LICENSE.txt", "webview2-sdk-NOTICE.txt"]),
]
# ライセンスの文面として読むファイル（dist-info の中）
_LICENSE_FILE = re.compile(r"(^|/)(licen[cs]e|copying|notice)[^/]*$", re.IGNORECASE)
_RULE = "=" * 78
MIT_TEMPLATE = """Copyright (c) {author}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""


def _requirement_names(path):
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            names.append(re.match(r"[A-Za-z0-9_.\-]+", line).group(0))
    return names


def _dependencies(dist):
    """今の環境で入る依存（extra 指定のものは除く）の名前。"""
    try:
        from packaging.requirements import Requirement
    except ImportError:  # packaging が無ければ、条件の付いた依存は数えない
        Requirement = None
    out = []
    for text in dist.requires or []:
        if Requirement is not None:
            req = Requirement(text)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            out.append(req.name)
        elif ";" not in text:
            out.append(re.match(r"[A-Za-z0-9_.\-]+", text).group(0))
    return out


def runtime_distributions(requirements=ROOT / "requirements.txt"):
    """requirements.txt から依存をたどった、インストール済みのパッケージ（名前の順）。"""
    found, todo = {}, list(_requirement_names(requirements))
    while todo:
        name = todo.pop()
        key = name.lower().replace("_", "-")
        if key in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # この OS では入らない依存
        found[key] = dist
        todo.extend(_dependencies(dist))
    return [found[k] for k in sorted(found)]


def _license_summary(dist):
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    text = (meta.get("License") or "").strip().splitlines()
    if text and len(text[0]) < 80:
        return text[0]
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    return ", ".join(classifiers) or "see below"


def _license_texts(dist):
    texts = []
    for f in dist.files or []:
        if ".dist-info" in str(f) and _LICENSE_FILE.search(str(f)):
            try:
                texts.append((Path(str(f)).name, Path(dist.locate_file(f)).read_text(encoding="utf-8", errors="replace").strip()))
            except OSError:
                pass
    if not texts:  # 文面のファイルを同梱していないパッケージ
        body = (dist.metadata.get("License") or "").strip()
        if body.upper() == "MIT":
            # MIT は著作権表示と許諾の文面を添えることが条件なので、パッケージ情報の作者で標準の文面を組み立てる
            author = dist.metadata.get("Author") or (dist.metadata.get("Name") or dist.name) + " authors"
            url = dist.metadata.get("Home-page") or ""
            texts.append(("MIT License (standard text; the package does not ship a license file)",
                          MIT_TEMPLATE.format(author=author) + (f"\n\nProject: {url}" if url else "")))
        elif body:
            texts.append(("License (from package metadata)", body))
    return texts


def _python_license():
    for base in (Path(sys.base_prefix), Path(sys.base_prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}"):
        path = base / "LICENSE.txt"
        if path.exists():
            return path.read_text(encoding="utf-8", errors="replace").strip()
    return ("Python Software Foundation License Version 2 (PSF-2.0).\n"
            "Full text: https://docs.python.org/3/license.html")


def _section(title, bodies):
    parts = [_RULE, title, _RULE]
    for name, body in bodies:
        if name:
            parts.append(f"--- {name} ---")
        parts.append(body)
    return "\n".join(parts) + "\n"


def build_text(app_version=None):
    """THIRD_PARTY_LICENSES.txt の文面を作る（ビルドの環境で。exe の中では使えない）。"""
    head = ["ProjectScheduler" + (f" {app_version}" if app_version else ""),
            "Third-party software notices and licenses",
            "",
            "This application includes the following third-party software.",
            "Each component is distributed under the license shown below.",
            ""]
    sections = []
    dists = runtime_distributions()
    for dist in dists:
        name = dist.metadata.get("Name") or dist.name
        sections.append(_section(f"{name} {dist.version} ({_license_summary(dist)})", _license_texts(dist)))
    sections.append(_section(f"Python {sys.version_info.major}.{sys.version_info.minor} (PSF-2.0)", [("", _python_license())]))
    try:
        pyinstaller = metadata.distribution("pyinstaller")
        sections.append(_section(
            f"PyInstaller {pyinstaller.version} bootloader (GPL-2.0-or-later WITH Bootloader-exception)",
            [("", "The executable is built with PyInstaller. The bootloader exception allows the application to be "
                  "distributed under any license.")] + _license_texts(pyinstaller)))
    except metadata.PackageNotFoundError:
        pass
    for title, files in EXTRA_TEXTS:
        sections.append(_section(title, [(f, (LICENSE_DIR / f).read_text(encoding="utf-8").strip()) for f in files]))
    index = ["Contents:"] + [f"  - {s.splitlines()[1]}" for s in sections] + [""]
    return "\n".join(head + index) + "\n" + "\n".join(sections)


def bundled_path():
    """exe に同梱した文面の場所（PyInstaller の展開先）。開発中は None。"""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / FILE_NAME if base else None


@handler("third_party_licenses")
def third_party_licenses(api):
    """第三者のソフトウェアのライセンス文。exe では同梱したもの、開発中はその場で作る。"""
    from app_version import APP_VERSION

    path = bundled_path()
    if path is not None and path.exists():
        return {"text": path.read_text(encoding="utf-8")}
    return {"text": build_text(APP_VERSION)}
