# -*- coding: utf-8 -*-
"""生成 5 个 exe 的 PyInstaller 版本信息文件。
套件图标由 gen_icon.py 统一生成，此脚本保留旧图标辅助函数供兼容。"""
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app_metadata import APP_NAME, APP_VERSION

BUILD = os.path.dirname(os.path.abspath(__file__))


# ---------------- 图标 ----------------

def dist_to_segment(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    if dx == dy == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def rounded_rect_cov(x, y, s, radius, ss=4):
    """圆角矩形覆盖度（4x4 超采样抗锯齿）"""
    hit = 0
    r = radius
    for i in range(ss):
        for j in range(ss):
            fx = x + (i + 0.5) / ss
            fy = y + (j + 0.5) / ss
            cx = min(max(fx, r), s - r)
            cy = min(max(fy, r), s - r)
            if (fx - cx) ** 2 + (fy - cy) ** 2 <= r * r or (r <= fx <= s - r) or (r <= fy <= s - r):
                # 角部以外直接在矩形内
                if (r <= fx <= s - r) or (r <= fy <= s - r) or \
                        (min(max(fx, r), s - r) - fx) ** 2 + (min(max(fy, r), s - r) - fy) ** 2 <= r * r:
                    hit += 1
    return hit / (ss * ss)


def draw_icon(s):
    radius = s * 0.22
    grad_top = (28, 110, 255)
    grad_bot = (9, 62, 158)
    stroke = max(2.0, s * 0.13)
    p1 = (0.28 * s, 0.53 * s)
    p2 = (0.45 * s, 0.68 * s)
    p3 = (0.74 * s, 0.32 * s)
    pixels = []
    for row in range(s):          # 自上而下存，写入时翻转
        y = row + 0.5
        out = []
        for col in range(s):
            x = col + 0.5
            cov = rounded_rect_cov(x, y, s, radius)
            if cov <= 0:
                out.append((0, 0, 0, 0))
                continue
            t = y / s
            r = grad_top[0] + (grad_bot[0] - grad_top[0]) * t
            g = grad_top[1] + (grad_bot[1] - grad_top[1]) * t
            b = grad_top[2] + (grad_bot[2] - grad_top[2]) * t
            # 白色对勾（对两段线段取最小距离）
            d = min(dist_to_segment(x, y, *p1, *p2),
                    dist_to_segment(x, y, *p2, *p3))
            a = max(0.0, min(1.0, (stroke / 2 + 0.75 - d)))
            rr = r * (1 - a) + 255 * a
            gg = g * (1 - a) + 255 * a
            bb = b * (1 - a) + 255 * a
            out.append((int(rr), int(gg), int(bb), int(cov * 255)))
        pixels.append(out)
    # BGRA 自底向上
    xor = b""
    for row in reversed(pixels):
        for (r, g, b, a) in row:
            xor += struct.pack("<BBBB", b, g, r, a)
    and_stride = ((s + 31) // 32) * 4
    and_mask = b"\x00" * (and_stride * s)
    header = struct.pack("<IiiHHIIiiII", 40, s, s * 2, 1, 32, 0,
                         len(xor) + len(and_mask), 0, 0, 0, 0)
    return header + xor + and_mask


def write_ico(path, sizes=(16, 32, 48)):
    images = [(s, draw_icon(s)) for s in sizes]
    offset = 6 + 16 * len(images)
    with open(path, "wb") as f:
        f.write(struct.pack("<HHH", 0, 1, len(images)))
        for s, data in images:
            f.write(struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32,
                                len(data), offset))
            offset += len(data)
        for s, data in images:
            f.write(data)
    print("icon:", path, os.path.getsize(path), "bytes")


# ---------------- 版本信息 ----------------

VS_TEMPLATE = '''# -*- coding: utf-8 -*-
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=%(version_tuple)s,
    prodvers=%(version_tuple)s,
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('080404b0', [
        StringStruct('CompanyName', 'aTrust AutoLogin Tool'),
        StringStruct('FileDescription', '%(desc)s'),
        StringStruct('FileVersion', '%(version)s.0'),
        StringStruct('InternalName', '%(name)s'),
        StringStruct('LegalCopyright', ''),
        StringStruct('OriginalFilename', '%(name)s.exe'),
        StringStruct('ProductName', '%(product)s'),
        StringStruct('ProductVersion', '%(version)s.0')
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
'''

EXES = [
    ("atrust_autologin", APP_NAME + " · 后台监听（无窗口）"),
    ("config_gui", APP_NAME + " · 配置界面"),
    ("config_cli", APP_NAME + " · 命令行配置器"),
    ("uninstall", APP_NAME + " · 卸载程序"),
    ("aTrustAutoLogin_Setup", APP_NAME + " · 安装向导"),
]

# 图标由 gen_icon.py 生成（原创套件标识），此处不覆盖
for name, desc in EXES:
    p = os.path.join(BUILD, "version_%s.txt" % name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(VS_TEMPLATE % {"desc": desc, "name": name, "product": APP_NAME,
                               "version": APP_VERSION,
                               "version_tuple": tuple(map(int, APP_VERSION.split("."))) + (0,)})
    print("version:", p)
