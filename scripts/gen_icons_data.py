#!/usr/bin/env python3
"""icons.js 维护脚本：线性图标段已固化，只重建像素图标段（资产本地化，零 CDN/零依赖红线）.

背景：线性图标（Lucide / Tabler）的源 SVG 已从仓库移除，其几何数据固化在
web/desk/js/icons.js 的 SRC 里；本脚本不再生成这部分，也不会覆盖它们。
像素图标仍来自 web/desk/assets/pixicons/（本项目自绘，OmaPix 引擎，MIT），
每次运行只重建这一组，其余条目原样保留；解析结果对不上就中止，绝不静默丢图标。

用法：python scripts/gen_icons_data.py
"""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PIX_DIRS = [REPO / "web" / "desk" / "assets" / "pixicons"]
OUT = REPO / "web" / "desk" / "js" / "icons.js"

# 已固化的线性图标条数：解析结果对不上就中止，防止重跑时把线性段弄丢。
FROZEN_LINEAR = 87

TAGS = {"path": ("d",), "circle": ("cx", "cy", "r"), "line": ("x1", "y1", "x2", "y2"),
        "polyline": ("points",), "polygon": ("points",),
        "rect": ("x", "y", "width", "height", "rx")}

# 上色属性：lucide 系一个都不带（全靠根上的 stroke=currentColor 继承），
# 像素图标每一格都自带 fill——原来只留几何属性，颜色在这一刀全丢了，
# 生成的 SVG 是一片 fill=none 的空壳。故按元素逐个保留。
PAINT = ("fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity")


def parse_svg(fp: Path):
    """→ (shapes, viewBox)；viewBox 只在非 24 格（像素图标）时登记。"""
    root = ET.fromstring(fp.read_text(encoding="utf-8"))
    tag = re.sub(r"^\{[^}]+\}", "", root.tag)
    if tag != "svg":
        return None, None
    vb = root.get("viewBox") or ""
    shapes = []
    for el in root.iter():
        name = re.sub(r"^\{[^}]+\}", "", el.tag)
        if name not in TAGS or el is root:
            continue
        item = {"t": name}
        for a in TAGS[name] + PAINT:
            v = el.get(a)
            if v is not None:
                item[a] = v
        shapes.append(item)
    return (shapes, vb if vb and vb != "0 0 24 24" else None)


def load_frozen():
    """读现有 icons.js，取出已固化的线性段（像素名由 PIX 表判定）。"""
    if not OUT.is_file():
        sys.exit("FATAL: 缺少 web/desk/js/icons.js；线性图标段无源可重建，拒绝从零生成")
    text = OUT.read_text(encoding="utf-8")
    src = {}
    for m in re.finditer(r'^  "([^"]+)": (\[.*\]),$', text, re.M):
        src[m.group(1)] = json.loads(m.group(2))
    pm = re.search(r"const PIX = (\{.*?\n\});", text, re.S)
    if not pm:
        sys.exit("FATAL: icons.js 里找不到 PIX 表，拒绝覆盖")
    pix_names = set(json.loads(pm.group(1)))
    linear = {n: shapes for n, shapes in src.items() if n not in pix_names}
    if len(linear) != FROZEN_LINEAR:
        sys.exit(f"FATAL: 线性图标应为 {FROZEN_LINEAR} 条，实际解析到 {len(linear)} 条；"
                 "为防止丢图标已中止，请检查 icons.js 是否被改动")
    if len(src) != len(linear) + len(pix_names):
        sys.exit("FATAL: icons.js 的 SRC/PIX 对不上，拒绝覆盖")
    return linear


def scan_pixicons():
    src, pix = {}, {}
    for d in PIX_DIRS:
        if not d.is_dir():
            continue
        for fp in sorted(d.glob("*.svg")):
            if " " in fp.stem:          # 下载重名产物（"ethernet-port (1).svg"）跳过
                continue
            shapes, vb = parse_svg(fp)
            if shapes and vb:
                src[fp.stem] = shapes
                pix[fp.stem] = vb
    if not src:
        sys.exit("FATAL: 没有解析到任何像素图标")
    return src, pix


def main():
    linear = load_frozen()
    pix_src, pix = scan_pixicons()
    clash = sorted(set(linear) & set(pix_src))
    if clash:
        sys.exit(f"FATAL: 像素图标名与已固化线性图标重名：{', '.join(clash)}；拒绝覆盖")
    src = {**linear, **pix_src}
    lines = [
        "/* ============================================================================",
        "   edesk v2 · icons.js — 本地图标库（生成文件，勿手改）.",
        "",
        "   生成：python scripts/gen_icons_data.py（只重建像素图标段）",
        f"   线性图标：{FROZEN_LINEAR} 条 Lucide/Tabler 几何已固化在本文件（源 SVG 已从仓库移除），",
        "             脚本原样保留，不再重新生成。",
        "   像素图标：web/desk/assets/pixicons/（本项目自绘的像素图标，槽位网格按当前主题",
        "             换色，OmaPix 引擎，MIT）。",
        "             全部本地化，守零 CDN/零依赖红线。",
        "   纪律：createElementNS 构建真 SVG DOM（零 innerHTML）；stroke=currentColor",
        "         跟随主题字色；尺寸全部走 CSS（.lucide 基类 + 各处覆写）。",
        "         唯一的例外是 PIX 里登记的那些像素图标——它们逐格带 fill（颜色就是",
        "         内容本身），所以根上不再声明 stroke/fill，只给 viewBox + crispEdges。",
        "   ========================================================================== */",
        "",
        "const NS = 'http://www.w3.org/2000/svg';",
        "",
        "const SRC = {",
    ]
    for name, shapes in sorted(src.items()):
        lines.append(f"  {json.dumps(name)}: {json.dumps(shapes, separators=(',', ':'))},")
    lines += [
        "};",
        "",
        "/* 像素图标（源文件在 web/desk/assets/pixicons/）：32 格网格、逐格自带 fill、",
        "   不吃 currentColor，所以要换一套根属性——viewBox 按登记的那份给，",
        "   再加 shape-rendering=crispEdges 让缩放不糊边。名字不在这里的一律走 lucide 那套。 */",
        f"const PIX = {json.dumps(pix, indent=2)};",
        "",
        "/** 构建图标 svg 元素；未知名字返回 null（调用方回退文本字形）。 */",
        "export function icon(name, cls) {",
        "  const shapes = SRC[name];",
        "  if (!shapes) return null;",
        "  const svg = document.createElementNS(NS, 'svg');",
        "  const pix = PIX[name];",
        "  if (pix) {",
        "    svg.setAttribute('viewBox', pix);",
        "    svg.setAttribute('shape-rendering', 'crispEdges');",
        "  } else {",
        "    svg.setAttribute('viewBox', '0 0 24 24');",
        "    svg.setAttribute('fill', 'none');",
        "    svg.setAttribute('stroke', 'currentColor');",
        "    svg.setAttribute('stroke-width', '2');",
        "    svg.setAttribute('stroke-linecap', 'round');",
        "    svg.setAttribute('stroke-linejoin', 'round');",
        "  }",
        "  svg.setAttribute('aria-hidden', 'true');",
        "  svg.setAttribute('focusable', 'false');",
        "  svg.setAttribute('class', cls ? `lucide ${cls}` : 'lucide');",
        "  for (const s of shapes) {",
        "    const el = document.createElementNS(NS, s.t);",
        "    for (const k of Object.keys(s)) {",
        "      if (k !== 't') el.setAttribute(k, s[k]);",
        "    }",
        "    svg.appendChild(el);",
        "  }",
        "  return svg;",
        "}",
        "",
        "export function hasIcon(name) {",
        "  return Boolean(SRC[name]);",
        "}",
        "",
        "export const ICON_NAMES = Object.freeze(Object.keys(SRC));",
        "",
    ]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"WROTE {OUT.relative_to(REPO)}  linear={len(linear)} pix={len(pix)} total={len(src)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
