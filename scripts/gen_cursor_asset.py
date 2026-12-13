#!/usr/bin/env python3
"""光标位图生成器（#69 四修：2026-09-26 用户批注「大小比图标小一点、
原样描边不填充、按下要有点击款」）。

两张成品（Chrome 的 cursor: url() 不吃 SVG，全部烘焙成位图）：
  cursor-arrow.png ← mouse-pointer-2（斜指左上箭头，纯描边；顶点内联在下方）
  cursor-click.png ← mouse-pointer-click（箭头+四道点击射线；顶点内联在下方）
渲染与 lucide 原样对齐：fill=none、stroke-width=2 viewBox 单位、圆角
接头、内部透明透出壁纸。26px 画布（箭头内容约 18px < Dock 图标 22px）。
改样式重跑本脚本即可：python scripts/gen_cursor_asset.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "web" / "v2" / "assets"

VIEW = 24             # viewBox 边长
FINAL = 26            # 成品物理像素（32 嫌大，用户要求比 22px Dock 图标小）
SS = 8                # 超采样倍率：208px 绘制 → LANCZOS 缩到 26，边缘细腻
INK = (28, 25, 22, 255)       # 暖炭墨描边：与 lucide currentColor 同档

# mouse-pointer-2 路径顶点（弧段按端点直连）
ARROW = [(4.037, 4.688), (4.688, 4.037), (20.688, 10.537), (20.625, 11.484),
         (14.501, 13.064), (13.063, 14.499), (11.484, 20.625), (10.537, 20.688)]

# mouse-pointer-click：箭头更小（尖在 (9.36,9.36)）+ 四道射线
CLICK_ARROW = [(9.037, 9.69), (9.69, 9.037), (20.69, 13.537), (20.616, 14.486),
               (16.267, 15.527), (15.527, 16.267), (14.487, 20.617), (13.537, 20.691)]
CLICK_RAYS = [[(14, 4.1), (12, 6)], [(5.1, 8), (2.2, 7.2)],
              [(6, 12), (4.1, 14)], [(7.2, 2.2), (8, 5.1)]]


def _canvas() -> tuple[Image.Image, ImageDraw.ImageDraw, float]:
    hi = FINAL * SS
    img = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img), hi / VIEW


def _stroke(d: ImageDraw.ImageDraw, pts, s: float, closed: bool) -> None:
    seq = [(x * s, y * s) for x, y in pts]
    if closed:
        seq.append(seq[0])
    d.line(seq, fill=INK, width=int(2 * s), joint='curve')


def render_arrow() -> Image.Image:
    img, d, s = _canvas()
    _stroke(d, ARROW, s, closed=True)
    return img.resize((FINAL, FINAL), Image.LANCZOS)


def render_click() -> Image.Image:
    img, d, s = _canvas()
    _stroke(d, CLICK_ARROW, s, closed=True)
    for ray in CLICK_RAYS:
        _stroke(d, ray, s, closed=False)
    return img.resize((FINAL, FINAL), Image.LANCZOS)


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    a = render_arrow()
    a.save(OUT_DIR / "cursor-arrow.png")
    # 箭尖 viewBox ≈(4.36,4.36) ×(26/24) ≈ (4.7,4.7) → 热点 (5,5)
    print(f"WROTE cursor-arrow.png  {a.width}x{a.height}  hotspot=(5, 5)")
    c = render_click()
    c.save(OUT_DIR / "cursor-click.png")
    # 点击款箭尖 ≈(9.36,9.36) ×(26/24) ≈ (10.1,10.1) → 热点 (10,10)
    print(f"WROTE cursor-click.png  {c.width}x{c.height}  hotspot=(10, 10)")


if __name__ == "__main__":
    main()
