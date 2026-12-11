# -*- coding: utf-8 -*-
"""v1.2.0 新图标：Tabler Icons (MIT) shield-check-filled 白色 glyph
叠在渐变圆角底上，生成多尺寸 ICO + 256px PNG（GUI 窗口图标用）。"""
import io
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024          # 画布（4x 超采样后 256 输出基准）
SS = 4            # 超采样
BIG = S * SS

GRAD_TOP = (37, 99, 235)      # #2563EB 蓝
GRAD_BOT = (14, 165, 233)     # #0EA5E9 青


def rounded_mask(size, radius):
    m = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=255)
    return m


# 1) 渐变圆角底
img = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
grad = Image.new("RGBA", (BIG, BIG))
gd = ImageDraw.Draw(grad)
for y in range(BIG):
    t = y / (BIG - 1)
    c = tuple(int(GRAD_TOP[i] + (GRAD_BOT[i] - GRAD_TOP[i]) * t) for i in range(3)) + (255,)
    gd.line([(0, y), (BIG, y)], fill=c)
mask = rounded_mask(BIG, int(BIG * 0.22))
img.paste(grad, (0, 0), mask)

# 2) 顶部高光（上半透明白，柔和质感）
hl = Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0))
hd = ImageDraw.Draw(hl)
hd.rounded_rectangle([0, 0, BIG - 1, BIG // 2], radius=int(BIG * 0.22),
                     fill=(255, 255, 255, 26))
img = Image.alpha_composite(img, Image.composite(hl, Image.new("RGBA", (BIG, BIG), (0, 0, 0, 0)), mask))

# 3) 白色盾牌 glyph（Tabler shield-check-filled，MIT；api.iconify.design 对 urllib 无 UA 返回 403，
#    改用 curl 预下载到本地的 shield_white.svg）
BUILD = Path(__file__).resolve().parent
SVG_PATH = BUILD / "shield_white.svg"
with open(SVG_PATH, "rb") as f:
    raw = f.read()
from svglib.svglib import svg2rlg
from reportlab.graphics import renderPM
drawing = svg2rlg(io.BytesIO(raw))
# 黑底渲染 → 白 glyph 落在黑底上；用亮度通道作 alpha，得到带透明的白色 glyph
png = renderPM.drawToString(drawing, fmt="PNG", dpi=72, bg=0x000000)
glyph_rgb = Image.open(io.BytesIO(png)).convert("L")
glyph_full = Image.new("RGBA", glyph_rgb.size, (255, 255, 255, 0))
glyph_full.putalpha(glyph_rgb)

# 居中叠加，占 68%
gw = int(BIG * 0.68)
gh = int(glyph_full.height * gw / glyph_full.width)
glyph = glyph_full.resize((gw, gh), Image.LANCZOS)
img.alpha_composite(glyph, ((BIG - gw) // 2, (BIG - gh) // 2))

# 4) 缩到 256（高质量）再出多尺寸
base = img.resize((256, 256), Image.LANCZOS)
base.save(BUILD / "app_icon_256.png")
sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
base.save(BUILD / "app_icon.ico", sizes=sizes)
import os
print("app_icon.ico:", os.path.getsize(BUILD / "app_icon.ico"), "bytes")
print("app_icon_256.png:", os.path.getsize(BUILD / "app_icon_256.png"), "bytes")
