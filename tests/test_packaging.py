"""配布の設定（packaging/ProjectScheduler.spec・licenses/）の確認。ビルドそのものは手元で行う（build.py）。"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# 分類: core（ファイルを読むだけ）
pytestmark = pytest.mark.core


def test_the_spec_builds_a_folder_and_bundles_the_screen_and_the_licenses():
    spec = (ROOT / "packaging" / "ProjectScheduler.spec").read_text(encoding="utf-8")
    assert '"run_web.py"' in spec
    assert "exclude_binaries=True" in spec and "COLLECT(" in spec and "onefile=True" not in spec  # フォルダ配布
    for data in ('"web"), "web")', '"locales"), "locales")', "(LICENSES_FILE, \".\")"):
        assert data in spec


def test_the_license_texts_that_packages_do_not_provide_are_in_the_repository():
    for name in ("preact-LICENSE.txt", "htm-LICENSE.txt", "webview2-sdk-LICENSE.txt", "webview2-sdk-NOTICE.txt"):
        text = (ROOT / "licenses" / name).read_text(encoding="utf-8")
        assert len(text) > 500, name
