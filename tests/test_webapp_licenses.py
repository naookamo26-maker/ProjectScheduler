"""第三者のソフトウェアのライセンス文（webapp/licenses.py）のテスト。"""

import sys

import pytest

from webapp import licenses

pytestmark = pytest.mark.webapi


def test_the_text_covers_the_runtime_packages_python_and_the_bundled_files():
    text = licenses.build_text("9.9.9")
    assert text.startswith("ProjectScheduler 9.9.9\n")
    # requirements.txt からたどった実行時のパッケージ（この環境に入っているもの）
    for name in ("pandas", "numpy"):
        assert f"\n{name} " in text
    assert "Python " in text and "PSF" in text
    # パッケージの情報から取れないもの（licenses/ の全文）
    assert "Copyright (c) 2015-present Jason Miller" in text  # Preact（MIT）
    assert "Apache License" in text and "Version 2.0, January 2004" in text  # htm
    assert "Microsoft WebView2 SDK" in text and "NOTICES AND INFORMATION" in text
    # 目次のどの項目にも、本文に同じ見出しがある
    rule = "=" * 78
    entries = [line[4:] for line in text.split("Contents:\n", 1)[1].split("\n\n", 1)[0].splitlines()]
    assert len(entries) >= 6
    for entry in entries:
        assert f"{rule}\n{entry}\n{rule}" in text, entry


def test_every_dependency_of_the_runtime_packages_is_listed():
    names = {d.metadata["Name"].lower().replace("_", "-") for d in licenses.runtime_distributions()}
    assert {"pandas", "numpy"} <= names
    # pandas の依存（python-dateutil など）までたどる
    assert "python-dateutil" in names


def test_the_exe_reads_the_bundled_text(api, tmp_path, monkeypatch):
    (tmp_path / licenses.FILE_NAME).write_text("bundled notices", encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert api.call("third_party_licenses")["result"]["text"] == "bundled notices"


def test_during_development_the_text_is_made_on_the_spot(api, monkeypatch):
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    text = api.call("third_party_licenses")["result"]["text"]
    assert text.startswith("ProjectScheduler ") and "pandas" in text


@pytest.fixture
def api(tmp_path):
    from webapp.api import Api
    from webapp.events import EventQueue
    from webapp.settings import AppSettings

    instance = Api(settings=AppSettings(str(tmp_path / "s.ini")), events=EventQueue())
    yield instance
    instance.shutdown()
