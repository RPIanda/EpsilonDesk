"""从顶栏那枚 epsilon 标生成浏览器标签页图标（favicon）。

为什么要有这个脚本（2026-12-12）：桌面上左上角的本项目标吃的是
``web/desk/assets/epsilon.svg``——一张 261×201 的像素件（透明底、
crispEdges、五个蓝色档，条上按 ``--bar-ico`` 等比压到 16 高）。标签页图标
要用**同一枚图形**，但浏览器给的方格只有 16/32 像素，直接把 261 宽压进 32
方格会把细笔画整条抹掉，还会被拉成横向的扁形。所以这里做一次「按格取样」：
把原图的内容外框（实测 x 5..256、y 5..196，即 251×191）等比放进方格，
每格按覆盖到的原像素取主色——只许用原图那五个色，不加背景、不加文字。

产物（三份，都在 ``web/desk/assets/``）：
  · ``favicon.svg`` —— 32×32 viewBox 的像素件，Chrome / Edge / Firefox 用它；
  · ``favicon-32.png`` —— 同一张 32 格的位图版，给认 SVG 的浏览器当后备；
  · ``favicon-16.png`` —— Safari（含 iOS）不认 SVG favicon，而标签页那一格本来
    就只有十几个像素，所以另给一张 16 的：它按 32 格做 2×2 并格得来
    （见 :func:`derive`），保证两档形状一致、笔画不断。

重跑：``python scripts/gen_favicon.py``（依赖 Pillow，仅用于写 PNG）。
原图换了就重跑，别手改产物。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "web" / "desk" / "assets" / "epsilon.svg"
OUT_DIR = ROOT / "web" / "desk" / "assets"

#: 源图画布尺寸（与 epsilon.svg 的 width/height/viewBox 同值，load_grid 里对账）。
#: SVG 里每条 subpath 都是一行的一条实心段（``M x y h W v1 h-W z``），逐段展开成
#: 「哪个像素是哪个色」的表，比渲染矢量更准——不引入任何插值。
SRC_W, SRC_H = 261, 201
#: 内容外框（含右下不含），由脚本核对后钉死；改了原图要重新看一眼。
BOX = (5, 5, 256, 196)
#: 五档蓝，从最深到最浅。取样时并列取主色按这个顺序取**更深**的那档，
#: 保证边缘不会凭空浮出一层浅色毛刺。
PALETTE = ("#113887", "#1751bf", "#1e66f6", "#6491ec", "#a0b6e5")
_RUN_RE = re.compile(r"M(\d+) (\d+)h(\d+)v1h-\d+z")
_PATH_RE = re.compile(r'<path fill="(#\w{6})" d="([^"]*)"/>')

#: 32 格的取样边距与「覆盖率门槛」：格子里原像素被占到三成才算实心。
#: 门槛再低，那几道细斜笔画会在格界上断成跳点；再高就啃掉笔画的头尾。
MARGIN, COVER = 1, 0.30


def load_grid() -> dict[tuple[int, int], str]:
    """源图 → ``{(x, y): 色}``，坐标系就是 SVG 自己的像素坐标。"""
    text = SRC.read_text(encoding="utf-8")
    assert f'viewBox="0 0 {SRC_W} {SRC_H}"' in text, "源图画布尺寸变了，先核对本文件的常量"
    grid: dict[tuple[int, int], str] = {}
    for color, d in _PATH_RE.findall(text):
        assert color in PALETTE, f"源图出现没登记的色：{color}"
        runs = _RUN_RE.findall(d)
        assert len(runs) == d.count("M"), "源图出现了本脚本读不懂的 path 形状"
        for x, y, w in runs:
            x, y, w = int(x), int(y), int(w)
            for i in range(w):
                grid[(x + i, y)] = color
    assert grid, "没从源图里取到任何像素（源图格式变了？先改本文件的正则）"
    xs = [p[0] for p in grid]
    ys = [p[1] for p in grid]
    assert (min(xs), min(ys), max(xs) + 1, max(ys) + 1) == BOX, "内容外框和 BOX 常量不符"
    return grid


def sample(grid: dict[tuple[int, int], str], n: int) -> dict[tuple[int, int], str]:
    """把内容外框等比放进 ``n×n`` 方格，返回 ``{(格x, 格y): 色}``。"""
    x0, y0, x1, y1 = BOX
    cw, ch = x1 - x0, y1 - y0
    scale = (n - 2 * MARGIN) / cw           # 宽是长边，按宽定比例，高交给图形自己
    gw, gh = round(cw * scale), round(ch * scale)
    ox, oy = (n - gw) // 2, (n - gh) // 2   # 居中；上下留白是宽图形的必然结果
    step = 1 / scale                        # 一格盖住多少枚原像素（降采样，故 >1）
    out: dict[tuple[int, int], str] = {}
    for gy in range(gh):
        for gx in range(gw):
            sx0 = min(cw - 1, int(gx * step)); sx1 = min(cw, max(sx0 + 1, int((gx + 1) * step + 0.999)))
            sy0 = min(ch - 1, int(gy * step)); sy1 = min(ch, max(sy0 + 1, int((gy + 1) * step + 0.999)))
            hits = [grid[(x0 + x, y0 + y)]
                    for y in range(sy0, sy1) for x in range(sx0, sx1)
                    if (x0 + x, y0 + y) in grid]
            if not hits or len(hits) / ((sx1 - sx0) * (sy1 - sy0)) < COVER:
                continue
            out[(ox + gx, oy + gy)] = dominant(hits)
    return out


def dominant(colors: list[str]) -> str:
    """一组原像素里取主色；票数相同取更深的那档（PALETTE 靠前的）。"""
    tally = {c: colors.count(c) for c in set(colors)}
    return min(tally, key=lambda c: (-tally[c], PALETTE.index(c)))


def derive(cells32: dict[tuple[int, int], str]) -> dict[tuple[int, int], str]:
    """16 这一张由 32 格做 2×2 **并格**（四格里有一格实心就算实心）。

    为什么不在 16 格上直接从原图取样：那一带斜笔画只有两三枚原像素宽，
    16 格每格已经代表十七八列原像素，门槛一卡笔画就在格界上断口——标签页
    上看着像散了。并格只会让笔画更连，不会凭空多出不存在的形状。
    """
    out: dict[tuple[int, int], str] = {}
    for y in range(16):
        for x in range(16):
            hits = [cells32[k] for k in ((2 * x, 2 * y), (2 * x + 1, 2 * y),
                                         (2 * x, 2 * y + 1), (2 * x + 1, 2 * y + 1))
                    if k in cells32]
            if hits:
                out[(x, y)] = dominant(hits)
    return out


def to_svg(cells: dict[tuple[int, int], str], n: int) -> str:
    """取样结果 → 像素 SVG。同色同行的连续格并成一条实心段，文件才小。"""
    paths = []
    for color in PALETTE:
        runs = []
        for y in range(n):
            xs = sorted(x for (x, yy), c in cells.items() if yy == y and c == color)
            i = 0
            while i < len(xs):
                j = i
                while j + 1 < len(xs) and xs[j + 1] == xs[j] + 1:
                    j += 1
                runs.append(f"M{xs[i]} {y}h{j - i + 1}v1h-{j - i + 1}z")
                i = j + 1
        if runs:
            paths.append(f'<path fill="{color}" d="{" ".join(runs)}"/>')
    body = "\n".join(paths)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{n}" height="{n}" '
            f'viewBox="0 0 {n} {n}" shape-rendering="crispEdges">\n{body}\n</svg>\n')


def to_png(cells: dict[tuple[int, int], str], n: int, path: Path) -> None:
    from PIL import Image  # 只用来落 PNG；取样本身不依赖它

    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    px = img.load()
    for (x, y), color in cells.items():
        rgb = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
        px[x, y] = (*rgb, 255)
    img.save(path)


def main() -> None:
    cells32 = sample(load_grid(), 32)
    cells16 = derive(cells32)
    assert cells32 and cells16, "取样结果为空（门槛或外框不对）"
    assert set(cells32.values()) <= set(PALETTE) and set(cells16.values()) <= set(PALETTE)
    (OUT_DIR / "favicon.svg").write_text(to_svg(cells32, 32), encoding="utf-8", newline="\n")
    to_png(cells32, 32, OUT_DIR / "favicon-32.png")
    to_png(cells16, 16, OUT_DIR / "favicon-16.png")
    print(f"32 格实心 {len(cells32)} 格 · 16 格实心 {len(cells16)} 格")
    for name in ("favicon.svg", "favicon-32.png", "favicon-16.png"):
        print((OUT_DIR / name).relative_to(ROOT), (OUT_DIR / name).stat().st_size, "bytes")


if __name__ == "__main__":
    main()
