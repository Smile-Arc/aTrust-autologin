# -*- coding: utf-8 -*-
"""Package known portable files with a fresh, credential-free configuration."""
import json
import os
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "atrust-autologin-portable")
DST = os.path.join(ROOT, "atrust-autologin-portable-20260907.zip")
TEMPLATE = os.path.join(ROOT, "config.example.json")

EXPECTED = [
    "README.md",
    "atrust_autologin.exe",
    "config_cli.exe",
    "config_gui.exe",
    "config.json",
    "使用说明.txt",
    "停止后台监听.bat",
]

def repack_portable(src=SRC, dst=DST, template_path=TEMPLATE):
    # Never read the user's working config.json, even for harmless settings.
    with open(template_path, "r", encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config, dict):
        raise ValueError("配置模板必须为 JSON 对象")
    config["username"] = ""
    for key in list(config):
        if key.lower().startswith("password"):
            config[key] = ""
    missing = [name for name in EXPECTED if name != "config.json"
               and not os.path.isfile(os.path.join(src, name))]
    if missing:
        raise FileNotFoundError("MISSING: " + ", ".join(missing))

    # Write and validate before replacing an existing release.
    descriptor, temporary = tempfile.mkstemp(
        prefix=".portable-", suffix=".zip", dir=os.path.dirname(os.path.abspath(dst)))
    os.close(descriptor)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name in EXPECTED:
                if name == "config.json":
                    archive.writestr(name, json.dumps(config, ensure_ascii=False, indent=2))
                else:
                    archive.write(os.path.join(src, name), name)
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise ValueError("发布包校验失败")
        os.replace(temporary, dst)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return dst


if __name__ == "__main__":
    path = repack_portable()
    print("zip written:", path)
    print("size: %.1f MB" % (os.path.getsize(path) / 1048576.0))
