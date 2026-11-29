"""
起動用アイコン（assets/icon/app_icon.ico）が、exe で使える形でそろっていることを確かめる。
原画は assets/icon/*.svg、生成は scripts/build_icon.py。
"""

import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ICO = ROOT / "assets" / "icon" / "app_icon.ico"

# 分類: core（ファイルを読むだけ）
pytestmark = pytest.mark.core

# Windows がタスクバー・エクスプローラー・高DPIで使い分けるサイズ
REQUIRED_SIZES = {16, 24, 32, 48, 256}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _entries(data):
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1), "ICO のヘッダーではありません"
    out = {}
    for i in range(count):
        w, h, _colors, _r, _planes, _bpp, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
        out[w or 256] = (h or 256, data[offset:offset + size])
    return out


def test_icon_has_every_required_size_as_png():
    entries = _entries(ICO.read_bytes())
    assert REQUIRED_SIZES <= set(entries)
    for size, (height, png) in entries.items():
        assert height == size and png.startswith(PNG_SIGNATURE), size
        # PNG の IHDR の幅・高さが、ICO の見出しと一致する
        assert struct.unpack(">II", png[16:24]) == (size, size)


def test_the_exe_uses_the_icon():
    spec = (ROOT / "packaging" / "ProjectScheduler.spec").read_text(encoding="utf-8")
    assert '"app_icon.ico"' in spec and "icon=ICON" in spec
