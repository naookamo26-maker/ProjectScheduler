"""
オプション設定の読み書き（Qt を使わない版。`gui/app_settings.py` の置き換え）。

docs/web_migration_plan.md 2-6。**保存先とキー名は今のアプリと同じ**にして、利用者の設定を
引き継ぐ（今のアプリで保存した ini をそのまま読み、ここで書いた ini を今のアプリが読める）。

- ini は QSettings の IniFormat と同じ形で読み書きする。セクション名はキーの `/` の前
  （`[gantt]`）、キー中の `/` は `\\`、値に記号などを含むときは `"…"` で囲む。
  `general/…` のキーは `[%general]` で書く（`%` は「この名前そのまま」の意味）。Qt は自分では
  `[%General]` と書くが、読み直すと別のキー `General/…` として扱い `general/…` が取れない
  ため、今のアプリが読める小文字の形で書く。読むときは `[%General]` も受け付ける。
- 読み書きしない項目（ウィンドウの位置の `@ByteArray(…)` など）も、書き戻すときに消さない。
- 項目・既定値・取りうる値は OPTIONS に集める。今のアプリの `gui.app_settings.OPTIONS` と
  一致していることを `tests/test_webapp_settings.py` が確かめる（移行の間、二重に持つため）。
"""

import ctypes
import os
import sys
import tempfile
from dataclasses import dataclass

from i18n import LANGUAGES, tr

SETTINGS_FILE_NAME = "ProjectScheduler.ini"
SETTINGS_PATH_ENV = "PROJECT_SCHEDULER_SETTINGS"
APP_NAME = "ProjectScheduler"

SUPPORTED_LANGUAGES = tuple(code for code, _label in LANGUAGES)
FALLBACK_LANGUAGE = "en"
DRAG_MODIFIERS = ("shift", "alt")
BAR_DAY_COUNTS = ("work", "calendar")


# -- 表示言語の既定（OS の言語） ---------------------------------------------------------

def language_from_langid(langid):
    """Windows の LANGID（GetUserDefaultUILanguage の値）から対応言語を決める。
    中国語は簡体字（中国・シンガポール）だけを対応とし、繁体字の地域は英語にする。"""
    primary = langid & 0x3FF
    if primary == 0x11:
        return "ja"
    if primary == 0x2A:
        return "vi"
    if primary == 0x04:
        return "zh_CN" if langid in (0x0804, 0x1004) else FALLBACK_LANGUAGE
    return FALLBACK_LANGUAGE


def language_from_locale_name(name):
    """`ja_JP.UTF-8`・`zh_CN`・`zh-Hans-CN` のようなロケール名から対応言語を決める。"""
    base = (name or "").split(".")[0].split("@")[0].replace("-", "_")
    lang = base.split("_")[0].lower()
    if lang == "ja":
        return "ja"
    if lang == "vi":
        return "vi"
    if lang == "zh":
        parts = {p.lower() for p in base.split("_")[1:]}
        if parts & {"tw", "hk", "mo", "hant"}:
            return FALLBACK_LANGUAGE
        if parts & {"cn", "sg", "hans"}:
            return "zh_CN"
        return FALLBACK_LANGUAGE
    return FALLBACK_LANGUAGE


def system_language():
    """OS の言語から、対応4言語のどれを既定にするかを決める（対応外は英語）。"""
    if sys.platform == "win32":
        try:
            return language_from_langid(ctypes.windll.kernel32.GetUserDefaultUILanguage())
        except Exception:  # noqa: BLE001 - 取れないだけなので英語にする
            return FALLBACK_LANGUAGE
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var)
        if value:
            return language_from_locale_name(value)
    return FALLBACK_LANGUAGE


# -- 項目の定義（gui/app_settings.py の OPTIONS と同じ） ---------------------------------

@dataclass(frozen=True)
class _Option:
    key: str
    default: object  # 値、または引数なしで既定値を返す callable
    kind: type
    choices: tuple = None
    minimum: int = None
    maximum: int = None

    def default_value(self):
        return self.default() if callable(self.default) else self.default

    def is_valid(self, value):
        if self.kind is bool:
            return isinstance(value, bool)
        if isinstance(value, bool) or not isinstance(value, self.kind):
            return False
        if self.choices is not None and value not in self.choices:
            return False
        if self.minimum is not None and value < self.minimum:
            return False
        if self.maximum is not None and value > self.maximum:
            return False
        return True


OPTIONS = {
    "language": _Option("general/language", system_language, str, choices=SUPPORTED_LANGUAGES),
    "undo_memory_limit_mb": _Option("general/undo_memory_limit_mb", 128, int, minimum=16, maximum=4096),
    "gantt_drag_modifier": _Option("gantt/drag_modifier", "shift", str, choices=DRAG_MODIFIERS),
    "moved_bar_highlight_seconds": _Option(
        "gantt/moved_bar_highlight_seconds", 0, int, minimum=0, maximum=60),
    "gantt_bar_show_name": _Option("gantt/bar_show_name", True, bool),
    "gantt_bar_show_days": _Option("gantt/bar_show_days", True, bool),
    "gantt_bar_show_slack": _Option("gantt/bar_show_slack", False, bool),
    "gantt_bar_show_period": _Option("gantt/bar_show_period", False, bool),
    "gantt_bar_show_team": _Option("gantt/bar_show_team", False, bool),
    "gantt_bar_show_milestone": _Option("gantt/bar_show_milestone", False, bool),
    "gantt_bar_day_count": _Option("gantt/bar_day_count", "work", str, choices=BAR_DAY_COUNTS),
    "full_replan_threshold_percent": _Option(
        "plan/full_replan_threshold_percent", 20, int, minimum=1, maximum=100),
}


# -- 保存先 ------------------------------------------------------------------------------

def _is_writable_dir(path):
    """実際にファイルを作って確かめる（Program Files では os.access が当てにならない）。"""
    try:
        fd, probe = tempfile.mkstemp(dir=path, prefix=".write_test_")
    except OSError:
        return False
    os.close(fd)
    try:
        os.remove(probe)
    except OSError:
        pass
    return True


def _user_config_dir():
    """利用者ごとの設定フォルダ（Qt の AppConfigLocation と同じ場所）。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    elif sys.platform == "darwin":
        base = os.path.join(os.path.expanduser("~"), "Library", "Preferences")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, APP_NAME)


def default_settings_path():
    """設定ファイルの保存先（規則は gui/app_settings.py と同じ）。
    環境変数 → .exe と同じフォルダ（書けるなら） → 利用者ごとのフォルダ。"""
    override = os.environ.get(SETTINGS_PATH_ENV)
    if override:
        return override
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        if _is_writable_dir(exe_dir):
            return os.path.join(exe_dir, SETTINGS_FILE_NAME)
    return os.path.join(_user_config_dir(), SETTINGS_FILE_NAME)


# -- ini の読み書き（QSettings IniFormat と同じ形） --------------------------------------

_NEEDS_QUOTE = set(',;"\\=') | {"\n", "\r", "\t"}


def _unquote(raw):
    """`"a,b"` のように囲まれた値の中身を返す（囲まれていなければそのまま）。"""
    text = raw.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        out, i, body = [], 0, text[1:-1]
        escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
        while i < len(body):
            ch = body[i]
            if ch == "\\" and i + 1 < len(body):
                out.append(escapes.get(body[i + 1], body[i + 1]))
                i += 2
            else:
                out.append(ch)
                i += 1
        return "".join(out)
    return text


def _quote(value):
    """値を ini に書く形にする。記号や前後の空白を含むときだけ `"…"` で囲む。"""
    if value == "" or value != value.strip() or value.startswith("@") or _NEEDS_QUOTE & set(value):
        escaped = (value.replace("\\", "\\\\").replace('"', '\\"')
                   .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
        return f'"{escaped}"'
    return value


def _parse_ini(text):
    """ini の文字列を {小文字のキー（section/name）: 生の値} にして返す。順序は保つ。"""
    values, section = {}, ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].lstrip("%").lower()
            continue
        if "=" not in line:
            continue
        key, _eq, raw = line.partition("=")
        key = key.strip().replace("\\", "/").lower()
        values[f"{section}/{key}" if section else key] = raw.strip()
    return values


def _render_ini(values):
    """{キー: 生の値} を、セクションごとにまとめた ini の文字列にする。"""
    sections = {}
    for key, raw in values.items():
        section, _slash, name = key.partition("/") if "/" in key else ("general", "", key)
        sections.setdefault(section, []).append((name.replace("/", "\\"), raw))
    out = []
    for section, items in sorted(sections.items(), key=lambda kv: (kv[0] == "general", kv[0])):
        out.append(f"[%{section}]" if section == "general" else f"[{section}]")
        out.extend(f"{name}={raw}" for name, raw in items)
        out.append("")
    return "\n".join(out)


class AppSettings:
    """オプション設定の読み書き。値の型・範囲は OPTIONS で検証する。
    `gui.app_settings.AppSettings` と同じ get / set / default / reset_to_defaults / sync。"""

    def __init__(self, path=None):
        self.path = path or default_settings_path()
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        self._values = {}
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                self._values = _parse_ini(f.read())
        except OSError:
            self._values = {}

    def get(self, name):
        """保存値を返す。未保存、または壊れた値（型違い・範囲外）なら既定値
        （ini は手で編集できるため、壊れた値で起動できなくならないようにする）。"""
        option = OPTIONS[name]
        raw = self._values.get(option.key)
        if raw is None:
            return option.default_value()
        text = _unquote(raw)
        if option.kind is int:
            try:
                value = int(text)
            except ValueError:
                return option.default_value()
        elif option.kind is bool:
            lowered = text.strip().lower()
            if lowered in ("true", "1"):
                value = True
            elif lowered in ("false", "0"):
                value = False
            else:
                return option.default_value()
        else:
            value = text
        return value if option.is_valid(value) else option.default_value()

    def check(self, name, value):
        """設定できる値か確かめる（書き込まない）。不正なら ValueError。"""
        if not OPTIONS[name].is_valid(value):
            raise ValueError(tr("{name} に設定できない値です: {value}", name=name, value=repr(value)))

    def set(self, name, value):
        self.check(name, value)
        option = OPTIONS[name]
        text = ("true" if value else "false") if option.kind is bool else str(value)
        self._values[option.key] = _quote(text)

    def default(self, name):
        return OPTIONS[name].default_value()

    def all_values(self):
        """画面のオプション画面に渡す、全項目の今の値。"""
        return {name: self.get(name) for name in OPTIONS}

    def reset_to_defaults(self):
        """保存値をすべて消す（以後の get() は既定値を返す）。"""
        self._values.clear()

    def sync(self):
        """ファイルへ書き出す。書き込みに失敗したら OSError。"""
        try:
            with open(self.path, "w", encoding="utf-8", newline="\n") as f:
                f.write(_render_ini(self._values))
        except OSError as e:
            raise OSError(tr("設定を保存できませんでした: {path}", path=self.path)) from e

    def get_ui_state(self, name):
        """オプションではない画面の状態。検証しない。"""
        raw = self._values.get(f"ui/{name.lower()}")
        return None if raw is None else _unquote(raw)

    def set_ui_state(self, name, value):
        self._values[f"ui/{name.lower()}"] = _quote(str(value))

    def undo_memory_limit_bytes(self):
        return self.get("undo_memory_limit_mb") * 1024 * 1024
