# -*- coding: utf-8 -*-
"""Validated configuration I/O and Windows current-user credential protection.

Legacy plaintext/base64 passwords remain readable. A successful save migrates
them to DPAPI; failed validation, protection or replacement leaves the old file
intact. This module uses only the Python standard library.
"""
import base64
import binascii
import copy
import ctypes
from ctypes import wintypes
import json
import math
import ntpath
import os
import tempfile


class ConfigError(ValueError):
    """Configuration could not be read or validated."""


class CredentialError(ValueError):
    """Credentials could not be protected or recovered safely."""


def _text(value, name, limit, allow_empty=True):
    if not isinstance(value, str):
        raise ConfigError("%s 必须是文本" % name)
    if len(value) > limit or (not allow_empty and not value.strip()):
        raise ConfigError("%s 为空或过长（最多 %d 个字符）" % (name, limit))
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ConfigError("%s 不能包含换行、Tab 等控制字符" % name)


def _number(value, name, low, high, integer=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not low <= value <= high
            or (integer and int(value) != value)):
        raise ConfigError("%s 必须是 %s~%s 之间的%s" %
                          (name, low, high, "整数" if integer else "有限数字"))


def _pair(value, name, low=0, high=65535):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ConfigError("%s 必须是两个整数组成的数组" % name)
    for part in value:
        _number(part, name, low, high, integer=True)


def validate_config(cfg):
    """Validate known fields without discarding forward-compatible options."""
    if not isinstance(cfg, dict):
        raise ConfigError("配置文件的根节点必须是 JSON 对象")
    for key in ("username", "password", "password_b64", "password_dpapi"):
        if key in cfg:
            _text(cfg[key], key, 32768 if key in ("password_b64", "password_dpapi")
                  else (4096 if key == "password" else 512))
    if "window_title_keyword" in cfg:
        _text(cfg["window_title_keyword"], "window_title_keyword", 256, False)
    if "trusted_executable_path" in cfg:
        path = cfg["trusted_executable_path"]
        _text(path, "trusted_executable_path", 32767)
        if path and not (ntpath.isabs(path) or os.path.isabs(path)):
            raise ConfigError("trusted_executable_path 必须为空或可执行文件的绝对路径")
    if "trusted_executable_names" in cfg:
        names = cfg["trusted_executable_names"]
        if (not isinstance(names, (list, tuple)) or not names or len(names) > 32):
            raise ConfigError("trusted_executable_names 必须是 1~32 个文件名")
        for name in names:
            _text(name, "trusted_executable_names", 260, False)
            if any(ch in name for ch in ("/", "\\", ":")):
                raise ConfigError("trusted_executable_names 只能包含文件名，不能包含路径")
    for key in ("enabled", "auto_correct", "click_checkbox", "verbose",
                "cheap_check_first", "watch_object_show"):
        if key in cfg and not isinstance(cfg[key], bool):
            raise ConfigError("%s 必须是 true 或 false" % key)
    bounds = {
        "trigger_delay": (0, 60, False),
        "cooldown_after_login": (0, 86400, False),
        "fallback_scan_interval": (0, 86400, False),
        "startup_delay": (0, 86400, False),
        "auto_resume_at": (0, 4102444800, False),
        "min_detect_interval": (0, 3600, False),
        "max_detects_per_minute": (1, 3600, True),
        "search_radius": (1, 4096, True),
        "max_button_area": (1, 16777216, True),
        "max_screenshots_per_sec": (1, 60, True),
        "color_tolerance": (0, 255, True),
    }
    for key, (low, high, integer) in bounds.items():
        if key in cfg:
            _number(cfg[key], key, low, high, integer)
    if "min_client_size" in cfg:
        _pair(cfg["min_client_size"], "min_client_size")
    if "login_button_color" in cfg:
        color = cfg["login_button_color"]
        if not isinstance(color, (list, tuple)) or len(color) != 3:
            raise ConfigError("login_button_color 必须是三个 0~255 的 RGB 整数")
        for part in color:
            _number(part, "login_button_color", 0, 255, True)
    if "coords" in cfg:
        coords = cfg["coords"]
        if not isinstance(coords, dict):
            raise ConfigError("coords 必须是 JSON 对象")
        for key, value in coords.items():
            _pair(value, "coords.%s" % key, 1 if key == "design_size" else 0)
    return cfg


def read_config(path, defaults):
    """Merge partial legacy config with independent defaults; fail on corruption."""
    cfg = copy.deepcopy(defaults)
    try:
        with open(path, "r", encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return validate_config(cfg)
    except (OSError, ValueError) as exc:
        # JSON errors can include source text; report location/type, never values.
        where = ("（第 %d 行）" % exc.lineno
                 if isinstance(exc, json.JSONDecodeError) else "")
        raise ConfigError("无法读取配置%s：%s；请先修复原文件" %
                          (where, type(exc).__name__)) from exc
    validate_config(data)
    cfg.update(data)
    if "coords" in defaults:
        cfg["coords"] = copy.deepcopy(defaults["coords"])
        cfg["coords"].update(data.get("coords", {}))
    return validate_config(cfg)


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data, protect):
    if os.name != "nt":
        raise CredentialError("密码保护需要 Windows DPAPI，请在 Windows 上保存配置")
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        input_buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        source = _DataBlob(len(data), input_buf)
        result = _DataBlob()
        name = "CryptProtectData" if protect else "CryptUnprotectData"
        operation = getattr(crypt32, name)
        operation.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p,
                              ctypes.POINTER(_DataBlob), ctypes.c_void_p,
                              ctypes.c_void_p, wintypes.DWORD,
                              ctypes.POINTER(_DataBlob)]
        operation.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        # UI_FORBIDDEN only; do not use CRYPTPROTECT_LOCAL_MACHINE.
        if not operation(ctypes.byref(source), None, None, None, None, 1,
                         ctypes.byref(result)):
            raise CredentialError("Windows DPAPI %s失败（错误码 %d）；"
                                  "请使用保存密码时的 Windows 账号，或重新设置密码" %
                                  ("保护" if protect else "解密", ctypes.get_last_error()))
        try:
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            if result.pbData:
                ctypes.memset(result.pbData, 0, result.cbData)
                kernel32.LocalFree(result.pbData)
    except (OSError, AttributeError) as exc:
        raise CredentialError("Windows DPAPI 不可用，未保存任何明文密码") from exc


def _decode_b64(value, name):
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise CredentialError("%s 数据损坏，请重新设置密码" % name) from exc


def get_password(cfg):
    """Decode legacy values, preferring DPAPI and never falling back on failure."""
    validate_config(cfg)
    try:
        if cfg.get("password_dpapi"):
            password = _dpapi(_decode_b64(cfg["password_dpapi"], "password_dpapi"),
                              protect=False).decode("utf-8")
        elif cfg.get("password_b64"):
            password = _decode_b64(cfg["password_b64"], "password_b64").decode("utf-8")
        else:
            password = cfg.get("password", "")
        _text(password, "password", 4096)
        return password
    except (UnicodeError, ConfigError) as exc:
        raise CredentialError("密码数据无效，请重新设置密码") from exc


def set_password(cfg, password):
    """Protect a new password before changing any fields in the caller's dict."""
    _text(password, "password", 4096)
    protected = (base64.b64encode(_dpapi(password.encode("utf-8"), protect=True))
                 .decode("ascii") if password else "")
    cfg.update(password_dpapi=protected, password="", password_b64="")
    return cfg


def save_config(path, cfg):
    """Validate, migrate credentials, then atomically replace a same-folder file.

    Return the saved dictionary without mutating cfg. No plaintext temporary
    config is ever created. Unknown fields survive the read/save round trip.
    """
    saved = copy.deepcopy(cfg)
    validate_config(saved)
    if saved.get("password_dpapi"):
        _decode_b64(saved["password_dpapi"], "password_dpapi")
        saved.update(password="", password_b64="")
    else:
        set_password(saved, get_password(saved))
    payload = json.dumps(saved, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    target = os.path.abspath(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         prefix=".config-", suffix=".tmp",
                                         dir=os.path.dirname(target), delete=False) as stream:
            temporary = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    return saved
