"""画面（web/js/*.js）の文言の翻訳を確かめる（docs/web_migration_plan.md 2-5）。

Python 側の tests/test_i18n.py と同じ決まりを JS にも当てる。

- 文言は `tr("…")` の中に、二重引用符の文字列として書く。`tr()` で包んでいない日本語が
  無いこと（コメントは除く）
- `tr()` の原文は locales/*.json に訳があり、差し込み {名前} が原文と訳で一致すること
- JS と Python のどちらからも使われなくなった訳は消す（tests/test_i18n.py が Python 側の
  使用と合わせて確かめる）
"""

import json
import re
import string
from pathlib import Path

import pytest

import i18n
from js_strings import JS_FILES, TR_CALL as _TR_CALL, js_source_strings, strip_comments as _strip_comments

pytestmark = pytest.mark.webapi

ROOT = Path(__file__).resolve().parent.parent
LANGS = [code for code, _ in i18n.LANGUAGES if code != i18n.SOURCE_LANGUAGE]
JA = re.compile(r"[぀-ヿ㐀-鿿＀-￯]")

_source_strings = js_source_strings


def _placeholders(text):
    return {name for _lit, name, _spec, _conv in string.Formatter().parse(text) if name}


def _catalog(language):
    return json.loads((ROOT / "locales" / f"{language}.json").read_text(encoding="utf-8"))


def test_the_scan_finds_the_strings():
    strings = _source_strings()
    assert "保存(&S)" in strings and "バージョン {version}" in strings and len(strings) > 30


@pytest.mark.parametrize("language", LANGS)
def test_every_string_is_translated(language):
    catalog = _catalog(language)
    missing = sorted(s for s in _source_strings() if not catalog.get(s))
    assert not missing, f"{language} の訳がありません: {missing}"


@pytest.mark.parametrize("language", LANGS)
def test_placeholders_match_between_source_and_translation(language):
    catalog = _catalog(language)
    bad = [s for s in _source_strings() if catalog.get(s) and _placeholders(s) != _placeholders(catalog[s])]
    assert not bad, f"{language}: 差し込みが原文と食い違っています: {bad}"


@pytest.mark.parametrize("path", JS_FILES, ids=lambda p: p.name)
def test_no_bare_japanese(path):
    """tr() で包んでいない日本語（コメントを除く）が無い。tr("…") の呼び出しを取り除いたあとに
    日本語が残る行を探す（テンプレートリテラルの中の `${tr("…")}` も同じ扱い）。"""
    code = _TR_CALL.sub('tr("")', _strip_comments(path.read_text(encoding="utf-8")))
    bare = [line.strip() for line in code.splitlines() if JA.search(line)]
    assert not bare, f"{path.name} に tr() で包んでいない日本語があります: {bare[:10]}"


def test_tr_is_not_called_at_import_time():
    """辞書を読み込む前に訳そうとしないよう、tr() は関数の中でだけ呼ぶ
    （行頭にインデント無しで書かれた tr() 呼び出しが無いこと）。"""
    for path in JS_FILES:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.match(r"(export )?(const|let|var) \w+ = .*\btr\(", line):
                pytest.fail(f"{path.name}:{number} モジュール直下で tr() を呼んでいます: {line.strip()}")
