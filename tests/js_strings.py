"""画面（web/js/*.js）の `tr("…")` の原文を抜き出す（テスト共通の補助）。
tests/test_web_i18n.py（JS の訳の確認）と tests/test_i18n.py（使われなくなった訳の検出）が使う。"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JS_FILES = sorted((ROOT / "web" / "js").glob("*.js"))

TR_CALL = re.compile(r'\btr\(\s*"((?:[^"\\\n]|\\.)*)"')
_STRING = r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`'
_COMMENT = r"//[^\n]*|/\*.*?\*/"


def strip_comments(source):
    """コメントを除く（文字列の中の // は残す）。"""
    out, pos = [], 0
    for m in re.finditer(_STRING + "|" + _COMMENT, source, re.S):
        out.append(source[pos:m.start()])
        out.append(m.group(0) if m.group(0)[0] in "\"'`" else " ")
        pos = m.end()
    out.append(source[pos:])
    return "".join(out)


def js_source_strings():
    """{原文: 見つかったファイル名}"""
    found = {}
    for path in JS_FILES:
        for m in TR_CALL.finditer(strip_comments(path.read_text(encoding="utf-8"))):
            found.setdefault(json.loads(f'"{m.group(1)}"'), path.name)
    return found
