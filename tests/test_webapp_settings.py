"""webapp/settings.py（Qt無しのオプション設定）のテスト。

今のアプリの設定（gui/app_settings.py）と、キー・既定値・保存形式が同じであること、
互いが書いた ini を読めることを確かめる（利用者の設定を引き継ぐため）。
"""

import pytest

from webapp import settings as ws

pytestmark = pytest.mark.webapi


def test_values_round_trip_through_the_file(tmp_path):
    path = str(tmp_path / "a.ini")
    s = ws.AppSettings(path)
    s.set("language", "vi")
    s.set("undo_memory_limit_mb", 256)
    s.set("gantt_bar_show_slack", True)
    s.set("gantt_drag_modifier", "alt")
    s.sync()
    again = ws.AppSettings(path)
    assert again.get("language") == "vi"
    assert again.get("undo_memory_limit_mb") == 256
    assert again.get("gantt_bar_show_slack") is True
    assert again.get("gantt_drag_modifier") == "alt"
    assert again.get("gantt_bar_show_name") is True  # 未保存は既定値


def test_invalid_values_are_rejected_and_broken_files_fall_back_to_defaults(tmp_path):
    path = tmp_path / "b.ini"
    path.write_text("[%General]\nlanguage=klingon\nundo_memory_limit_mb=abc\n"
                    "[gantt]\nbar_show_name=maybe\ndrag_modifier=ctrl\n", encoding="utf-8")
    s = ws.AppSettings(str(path))
    assert s.get("language") == s.default("language")
    assert s.get("undo_memory_limit_mb") == 128
    assert s.get("gantt_bar_show_name") is True
    assert s.get("gantt_drag_modifier") == "shift"
    for name, bad in (("undo_memory_limit_mb", 8), ("undo_memory_limit_mb", True),
                      ("gantt_drag_modifier", "ctrl"), ("language", "xx")):
        with pytest.raises(ValueError):
            s.set(name, bad)


def test_unknown_entries_survive_a_save(tmp_path):
    path = tmp_path / "c.ini"
    path.write_text("[ui]\ngeometry=@ByteArray(abc)\nname=x\n[%General]\nlanguage=en\n", encoding="utf-8")
    s = ws.AppSettings(str(path))
    s.set("undo_memory_limit_mb", 64)
    s.sync()
    text = path.read_text(encoding="utf-8")
    assert "geometry=@ByteArray(abc)" in text and "name=x" in text and "language=en" in text


def test_reset_removes_saved_values(tmp_path):
    s = ws.AppSettings(str(tmp_path / "d.ini"))
    s.set("undo_memory_limit_mb", 512)
    s.reset_to_defaults()
    assert s.get("undo_memory_limit_mb") == 128


def test_ui_state_round_trip(tmp_path):
    path = str(tmp_path / "e.ini")
    s = ws.AppSettings(path)
    s.set_ui_state("task_editor/size", "a,b")
    s.sync()
    assert ws.AppSettings(path).get_ui_state("task_editor/size") == "a,b"
    assert ws.AppSettings(path).get_ui_state("none") is None


def test_unwritable_location_raises_oserror(tmp_path):
    s = ws.AppSettings(str(tmp_path / "f.ini"))
    s.path = str(tmp_path / "no_such_dir" / "f.ini")
    with pytest.raises(OSError):
        s.sync()


@pytest.mark.parametrize("langid, expected", [
    (0x0411, "ja"), (0x042A, "vi"), (0x0804, "zh_CN"), (0x1004, "zh_CN"),
    (0x0404, "en"), (0x0C04, "en"), (0x0409, "en"), (0x0407, "en"),
])
def test_language_from_windows_langid(langid, expected):
    assert ws.language_from_langid(langid) == expected


@pytest.mark.parametrize("name, expected", [
    ("ja_JP.UTF-8", "ja"), ("vi_VN", "vi"), ("zh_CN.UTF-8", "zh_CN"), ("zh-Hans-CN", "zh_CN"),
    ("zh_TW", "en"), ("zh-Hant", "en"), ("en_US.UTF-8", "en"), ("de_DE", "en"), ("", "en"), ("C", "en"),
])
def test_language_from_locale_name(name, expected):
    assert ws.language_from_locale_name(name) == expected


def test_settings_path_follows_the_environment_variable(monkeypatch, tmp_path):
    monkeypatch.setenv(ws.SETTINGS_PATH_ENV, str(tmp_path / "x.ini"))
    assert ws.default_settings_path() == str(tmp_path / "x.ini")


# -- 今のアプリ（Qt）との互換 ---------------------------------------------------------------


@pytest.fixture
def qt_settings_class():
    pytest.importorskip("PySide6")
    from gui.app_settings import AppSettings
    return AppSettings


def test_options_match_the_current_app(qt_settings_class):
    from gui import app_settings as qs

    assert set(ws.OPTIONS) == set(qs.OPTIONS)
    for name, mine in ws.OPTIONS.items():
        theirs = qs.OPTIONS[name]
        assert (mine.key, mine.kind, mine.choices, mine.minimum, mine.maximum) == (
            theirs.key, theirs.kind, theirs.choices, theirs.minimum, theirs.maximum), name
        if not callable(mine.default):
            assert mine.default == theirs.default, name


def test_reads_what_the_current_app_wrote(qt_settings_class, tmp_path):
    path = str(tmp_path / "qt.ini")
    qt = qt_settings_class(path)
    qt.set("language", "zh_CN")
    qt.set("undo_memory_limit_mb", 300)
    qt.set("gantt_bar_show_team", True)
    qt.set("gantt_drag_modifier", "alt")
    qt.set_ui_state("note", "日本語 x")
    qt.sync()
    mine = ws.AppSettings(path)
    assert mine.get("language") == "zh_CN"
    assert mine.get("undo_memory_limit_mb") == 300
    assert mine.get("gantt_bar_show_team") is True
    assert mine.get("gantt_drag_modifier") == "alt"
    assert mine.get_ui_state("note") == "日本語 x"


def test_the_current_app_reads_what_this_wrote(qt_settings_class, tmp_path):
    path = str(tmp_path / "web.ini")
    mine = ws.AppSettings(path)
    mine.set("language", "vi")
    mine.set("undo_memory_limit_mb", 200)
    mine.set("gantt_bar_show_period", True)
    mine.set("moved_bar_highlight_seconds", 5)
    mine.sync()
    qt = qt_settings_class(path)
    assert qt.get("language") == "vi"
    assert qt.get("undo_memory_limit_mb") == 200
    assert qt.get("gantt_bar_show_period") is True
    assert qt.get("moved_bar_highlight_seconds") == 5
