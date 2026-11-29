#!/usr/bin/env python3
"""起動用アイコンの原画（SVG）から、.exe・ウィンドウ用のアイコンファイルを生成する。

使い方:
    python scripts/build_icon.py

入力:
    assets/icon/app_icon.svg        48px以上で使う原画
    assets/icon/app_icon_small.svg  32px以下で使う簡略版（細い線が潰れないようにしたもの）
出力:
    assets/icon/app_icon.ico        16〜256pxを1ファイルにまとめたもの（spec の icon= と
                                    ウィンドウアイコンの両方で使う）
    assets/icon/app_icon_256.png    ドキュメント等に貼るためのプレビュー

PNGを埋め込んだICO（Windows Vista以降が対応）を自前で書き出す。SVG の描画には Playwright の Chromium を
使う（環境にある Chromium → `playwright install chromium` で入れたもの → Microsoft Edge の順に探す）。
必要なパッケージは playwright だけ（requirements-docs.txt）。原画を直したらこのスクリプトを実行し、
生成物もコミットする。
"""

import base64
import glob
import struct
from pathlib import Path

ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icon"
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
SMALL_MAX = 32


def launch_browser(p):
    """SVG の描画に使うブラウザを起動する。"""
    for pattern in ("/opt/pw-browsers/chromium", "/opt/pw-browsers/chromium-*/chrome-linux*/chrome"):
        found = sorted(glob.glob(pattern))
        if found:
            return p.chromium.launch(executable_path=found[-1])
    try:
        return p.chromium.launch()
    except Exception:  # noqa: BLE001 - playwright の Chromium が無ければ Edge を試す
        return p.chromium.launch(channel="msedge")


def render_png(browser, svg_path, size):
    """SVGを size×size のPNGバイト列にする（背景は透明）。"""
    svg = svg_path.read_bytes()
    if b"<svg" not in svg:
        raise SystemExit(f"SVGを読み込めません: {svg_path}")
    page = browser.new_page(viewport={"width": size, "height": size}, device_scale_factor=1)
    uri = "data:image/svg+xml;base64," + base64.b64encode(svg).decode("ascii")
    page.set_content(f'<html><body style="margin:0;background:transparent">'
                     f'<img src="{uri}" width="{size}" height="{size}" style="display:block"></body></html>')
    page.wait_for_function("() => document.images[0].complete")
    png = page.screenshot(omit_background=True, clip={"x": 0, "y": 0, "width": size, "height": size})
    page.close()
    return png


def write_ico(path, pngs):
    """{サイズ: PNGバイト列} をPNG埋め込み形式のICOとして書き出す。"""
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = len(header) + 16 * len(pngs)
    entries, blobs = b"", b""
    for size, png in sorted(pngs.items()):
        # 幅・高さの 0 は 256 を表す
        dim = 0 if size >= 256 else size
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        blobs += png
        offset += len(png)
    path.write_bytes(header + entries + blobs)


def main():
    from playwright.sync_api import sync_playwright

    pngs = {}
    with sync_playwright() as p:
        browser = launch_browser(p)
        for size in SIZES:
            svg = ICON_DIR / ("app_icon_small.svg" if size <= SMALL_MAX else "app_icon.svg")
            pngs[size] = render_png(browser, svg, size)
        browser.close()
    write_ico(ICON_DIR / "app_icon.ico", pngs)
    (ICON_DIR / "app_icon_256.png").write_bytes(pngs[256])
    print(f"生成しました: {ICON_DIR / 'app_icon.ico'}（{', '.join(map(str, SIZES))}px）")


if __name__ == "__main__":
    main()
