# -*- coding: utf-8 -*-
"""Repack the portable zip from the (correct) atrust-autologin-portable dir."""
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "atrust-autologin-portable")
DST = os.path.join(ROOT, "atrust-autologin-portable-20260907.zip")

EXPECTED = [
    "README.md",
    "atrust_autologin.exe",
    "config_cli.exe",
    "config_gui.exe",
    "config.json",
    "使用说明.txt",
    "停止后台监听.bat",
]

if os.path.exists(DST):
    os.remove(DST)

with zipfile.ZipFile(DST, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for name in EXPECTED:
        p = os.path.join(SRC, name)
        if not os.path.isfile(p):
            raise SystemExit("MISSING: " + name)
        z.write(p, name)   # zip 根目录直接放文件，不带父目录

size = os.path.getsize(DST)
print("zip written:", DST)
print("size: %.1f MB" % (size / 1048576.0))
with zipfile.ZipFile(DST) as z:
    for info in z.infolist():
        print("  %-28s %10d -> %10d" % (info.filename, info.file_size, info.compress_size))
