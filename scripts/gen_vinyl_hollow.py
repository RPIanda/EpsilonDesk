#!/usr/bin/env python3
"""黑胶唱片 SVG 素材生成器：透明底 + 中心真镂空（专辑图从镂空处透出）。

调参口（就这几个，改完重跑）：
  APER_R   镂空半径 / 512 画布，默认 116（≈ 唱片直径的 45%）
  GROOVES  纹数，默认 34；24px 下要更干净可降到 22
  SPINDLE  中心孔半径，0 = 不留孔（纯让专辑图占满镂空）
"""
import math
import sys

S = 512
C = S / 2
R_DISC = 250
APER_R = float(sys.argv[1]) if len(sys.argv) > 1 else 116.0
GROOVES = int(sys.argv[2]) if len(sys.argv) > 2 else 34
SPINDLE = float(sys.argv[3]) if len(sys.argv) > 3 else 7.0
OUT = sys.argv[4] if len(sys.argv) > 4 else "vinyl-hollow.svg"

r_in = APER_R + 7.0
r_out = R_DISC - 9.0


def f(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


# ---- 沟槽：亮纹 + 暗纹交错，外加 4 道「音轨间隙」 -----------------------
grooves = []
for i in range(GROOVES):
    t = i / (GROOVES - 1)
    r = r_in + (r_out - r_in) * t
    # 越靠外越密（真实唱片的观感），透明度做轻微起伏避免机械感
    wob = 0.5 + 0.5 * math.sin(t * 11.0)
    light_a = 0.05 + 0.10 * wob
    grooves.append(
        f'<circle cx="{f(C)}" cy="{f(C)}" r="{f(r)}" fill="none" '
        f'stroke="#efe6d8" stroke-opacity="{light_a:.3f}" stroke-width="{f(1.1 + 1.5 * wob)}"/>'
    )
    grooves.append(
        f'<circle cx="{f(C)}" cy="{f(C)}" r="{f(r + 1.6)}" fill="none" '
        f'stroke="#000" stroke-opacity="0.34" stroke-width="1.1"/>'
    )

# 音轨间隙：把纹区切成 5 段，每段边界一条较宽的暗环
gaps = []
for k in range(1, 5):
    r = r_in + (r_out - r_in) * (k / 5.0)
    gaps.append(
        f'<circle cx="{f(C)}" cy="{f(C)}" r="{f(r)}" fill="none" '
        f'stroke="#080706" stroke-opacity="0.62" stroke-width="5"/>'
    )

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {S} {S}" width="{S}" height="{S}" role="img" aria-label="黑胶唱片">
  <!-- eDesk 素材 · 黑胶唱片环（透明底 / 中心镂空 {f(APER_R)}·专辑图从此处透出）
       生成：python scripts/gen_vinyl_hollow.py [镂空半径] [纹数] [中心孔半径] [输出文件]
       自绘，无第三方素材，无许可负担。所有几何在 viewBox 512 空间，任意尺寸等比可用。 -->
  <defs>
    <!-- 盘体：偏心的径向渐变，模拟中心厚、外缘吃光 -->
    <radialGradient id="body" cx="42%" cy="38%" r="72%">
      <stop offset="0%" stop-color="#3a3630"/>
      <stop offset="46%" stop-color="#1d1b18"/>
      <stop offset="82%" stop-color="#0c0b0a"/>
      <stop offset="100%" stop-color="#040404"/>
    </radialGradient>
    <!-- 高光扫掠：两道对角镜面反光，是「像塑料」的关键 -->
    <linearGradient id="sheenA" x1="8%" y1="4%" x2="86%" y2="96%">
      <stop offset="0%" stop-color="#fff" stop-opacity="0"/>
      <stop offset="34%" stop-color="#fff" stop-opacity="0.16"/>
      <stop offset="46%" stop-color="#fff" stop-opacity="0.02"/>
      <stop offset="62%" stop-color="#fff" stop-opacity="0.11"/>
      <stop offset="100%" stop-color="#fff" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="sheenB" x1="96%" y1="18%" x2="12%" y2="92%">
      <stop offset="0%" stop-color="#cfe0ff" stop-opacity="0"/>
      <stop offset="52%" stop-color="#cfe0ff" stop-opacity="0.09"/>
      <stop offset="100%" stop-color="#cfe0ff" stop-opacity="0"/>
    </linearGradient>
    <!-- 外缘轮廊光 -->
    <linearGradient id="rim" x1="18%" y1="6%" x2="82%" y2="94%">
      <stop offset="0%" stop-color="#fff" stop-opacity="0.42"/>
      <stop offset="50%" stop-color="#fff" stop-opacity="0.10"/>
      <stop offset="100%" stop-color="#fff" stop-opacity="0.26"/>
    </linearGradient>
    <!-- 镂空掩膜：白=保留，黑=真透明 -->
    <mask id="hollow" maskUnits="userSpaceOnUse" x="0" y="0" width="{S}" height="{S}">
      <rect width="{S}" height="{S}" fill="#000"/>
      <circle cx="{f(C)}" cy="{f(C)}" r="{f(R_DISC)}" fill="#fff"/>
      <circle cx="{f(C)}" cy="{f(C)}" r="{f(APER_R)}" fill="#000"/>
      <circle cx="{f(C)}" cy="{f(C)}" r="{f(SPINDLE)}" fill="#000"/>
    </mask>
    <clipPath id="discClip"><circle cx="{f(C)}" cy="{f(C)}" r="{f(R_DISC)}"/></clipPath>
  </defs>

  <g mask="url(#hollow)">
    <g clip-path="url(#discClip)">
      <rect width="{S}" height="{S}" fill="url(#body)"/>
      {''.join(grooves)}
      {''.join(gaps)}
      <rect width="{S}" height="{S}" fill="url(#sheenA)"/>
      <rect width="{S}" height="{S}" fill="url(#sheenB)"/>
    </g>
    <!-- 外缘亮圈 -->
    <circle cx="{f(C)}" cy="{f(C)}" r="{f(R_DISC - 1)}" fill="none" stroke="url(#rim)" stroke-width="2"/>
    <circle cx="{f(C)}" cy="{f(C)}" r="{f(R_DISC - 4)}" fill="none" stroke="#000" stroke-opacity="0.5" stroke-width="3"/>
  </g>

  <!-- 镂空内缘：一圈压边，让专辑图看起来「压在唱片下面」 -->
  <circle cx="{f(C)}" cy="{f(C)}" r="{f(APER_R + 1.5)}" fill="none" stroke="#000" stroke-opacity="0.75" stroke-width="3"/>
  <circle cx="{f(C)}" cy="{f(C)}" r="{f(APER_R + 3.4)}" fill="none" stroke="#efe6d8" stroke-opacity="0.16" stroke-width="1.2"/>
</svg>
'''

with open(OUT, "w", encoding="utf-8") as fp:
    fp.write(svg)
print(f"WROTE {OUT}  disc_r={R_DISC} aper_r={f(APER_R)} spindle={f(SPINDLE)} grooves={GROOVES} bytes={len(svg)}")
