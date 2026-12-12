# -*- coding: utf-8 -*-
"""
aTrust 登录助手 - 图形配置界面（CustomTkinter）
=================================================================
不用手改 JSON：在这里填账号密码、一键启停监听、检测登录页、校准点击坐标，
还可配置「开机满多少秒后开始监听」（仅开机自启时生效）。

用法：
  python config_gui.py
  双击 config_gui.exe（打包版）
"""

import atexit
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import queue
import winreg
import time

import tkinter as tk
from tkinter import filedialog

import customtkinter as ctk
from app_metadata import APP_NAME, APP_VERSION
from desktop_ui import asset_path, prepare_process, dialogs as messagebox

from config_store import (ConfigError, CredentialError, get_password, read_config,
                          save_config as write_config, set_password, validate_config)
from process_control import stop_processes_in_directory, stop_descendant_processes
from listener_identity import matches_identity, remove_identity

# PyInstaller 打包（frozen）模式下 __file__ 指向临时解压目录，
# 配置文件必须放在 exe 同目录；此时监听程序是同目录的 atrust_autologin.exe
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MAIN_SCRIPT = os.path.join(SCRIPT_DIR, "atrust_autologin.py")
MAIN_EXE = os.path.join(SCRIPT_DIR, "atrust_autologin.exe")
PID_FILE = os.path.join(SCRIPT_DIR, "config_gui.pid")   # 供清理脚本精确结束进程
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def write_pid():
    """记录本进程 PID，清理脚本靠它精确收尾"""
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        atexit.register(remove_pid)
    except Exception:
        pass


def remove_pid():
    try:
        if os.path.exists(PID_FILE):
            with open(PID_FILE, "r", encoding="utf-8") as f:
                if f.read().strip() == str(os.getpid()):
                    os.remove(PID_FILE)
    except Exception:
        pass

# 主监听程序只有标准库依赖；优先使用当前源码解释器。
RUNNER_CANDIDATES = [sys.executable, "python"]


def find_runner_python():
    """Locate an interpreter without requiring obsolete third-party packages."""
    if FROZEN:
        return None
    for candidate in RUNNER_CANDIDATES:
        if candidate and (os.path.isfile(candidate) or shutil.which(candidate)):
            return candidate
    return None


def monitor_command(args=()):
    """返回启动监听程序的完整命令列表；无法启动时返回 (None, 原因)"""
    if FROZEN:
        if not os.path.exists(MAIN_EXE):
            return None, "找不到主程序：%s\n请确保 atrust_autologin.exe 与本程序在同一文件夹。" % MAIN_EXE
        return [MAIN_EXE] + list(args), None
    if not os.path.isfile(MAIN_SCRIPT):
        return None, "找不到主脚本：%s" % MAIN_SCRIPT
    runner = find_runner_python()
    if not runner:
        return None, "没有找到可用的 Python 解释器，请检查 Python 安装和 PATH。"
    return [runner, "-u", MAIN_SCRIPT] + list(args), None


MONITOR_PID_FILE = os.path.join(SCRIPT_DIR, "atrust.pid")
LOG_FILE = os.path.join(SCRIPT_DIR, "atrust.log")   # 主程序（noconsole）统一把输出写到这里
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---------------- 开机自启（HKCU Run 键；主程序无窗口，开机静默启动无黑窗） ----------------
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "aTrustAutoLogin"

# ---------------- 全机查找监听实例（跨目录兜底） ----------------
# 互斥量全机唯一，但 pid 文件只在各自 exe 目录：安装版与便携版并存时，
# GUI 必须能按进程名找到「别的目录」的监听，否则会出现
# 「启动说已在运行、停止说没在运行」的自相矛盾。

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
# 显式 restype：失败返回 None（默认 c_int 会把失败句柄 -1 误当有效值）
_KERNEL32.CreateToolhelp32Snapshot.restype = wt.HANDLE
_KERNEL32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
_KERNEL32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_KERNEL32.OpenProcess.restype = wt.HANDLE
_KERNEL32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
_KERNEL32.QueryFullProcessImageNameW.restype = wt.BOOL
_KERNEL32.CloseHandle.argtypes = [wt.HANDLE]
_KERNEL32.CloseHandle.restype = wt.BOOL


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        # 真实 tlhelp32.h 中 pcPriClassBase 是 4 字节 LONG（非 LONG_PTR）；
        # 实测 x64 原生 sizeof=568，按 8 字节算出 576 会被判 ERROR_BAD_LENGTH
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


for _function in (_KERNEL32.Process32FirstW, _KERNEL32.Process32NextW):
    _function.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _function.restype = wt.BOOL


def _process_image_path(pid):
    h = _KERNEL32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(buf))
        if _KERNEL32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
        return ""
    finally:
        _KERNEL32.CloseHandle(h)


def find_any_listener():
    """全机查找监听实例，返回 (pid, exe_path 或 None)。

    先读本目录 atrust.pid（校验映像名防 PID 重用），失效则按映像名
    枚举全机（兼容其它目录的副本，如便携版）。找不到返回 (None, None)。
    """
    if os.path.exists(MONITOR_PID_FILE):
        try:
            pid = int(open(MONITOR_PID_FILE, encoding="utf-8").read().strip())
            path = _process_image_path(pid)
            if path:
                name = os.path.basename(path).lower()
                if name == "atrust_autologin.exe":
                    return pid, path
                if name in ("python.exe", "pythonw.exe") and matches_identity(MONITOR_PID_FILE, pid):
                    return pid, path
        except Exception:
            pass
    snap = _KERNEL32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return None, None
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _KERNEL32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == "atrust_autologin.exe":
                pid = int(entry.th32ProcessID)
                if pid != os.getpid():
                    path = _process_image_path(pid)
                    if path:
                        return pid, path
            ok = _KERNEL32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _KERNEL32.CloseHandle(snap)
    return None, None


def autostart_command():
    """生成开机自启命令；不可用时返回 None。

    --autostart：自启启动完全静默（不弹「已在后台运行」提示框）
    """
    if FROZEN:
        if os.path.exists(MAIN_EXE):
            return '"%s" --autostart' % MAIN_EXE
        return None
    if not os.path.isfile(MAIN_SCRIPT):
        return None
    runner = find_runner_python()
    if not runner:
        return None
    pyw = os.path.join(os.path.dirname(runner), "pythonw.exe")
    if os.path.exists(pyw):
        return '"%s" "%s" --autostart' % (pyw, MAIN_SCRIPT)
    return None


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, RUN_VALUE_NAME)
        return True
    except OSError:
        return False


def set_autostart(enable):
    """写/删 HKCU Run 键。返回 (是否成功, 说明)"""
    cmd = autostart_command()
    if enable and not cmd:
        return False, "未找到可用的启动方式（打包版缺主程序，或源码模式缺 pythonw）"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as k:
        if enable:
            winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
    return True, cmd or ""

# DETACHED_PROCESS + 空标准句柄 ≈ 资源管理器双击：
# 子进程（noconsole exe）的 sys.stdout 为 None，输出统一落入 atrust.log。
# 这样监听器不依赖父进程的管道存活，GUI 关闭后日志依然完整。
_DETACHED_PROCESS = 0x00000008
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_STARTF_USESTDHANDLES = 0x00000100


def spawn_noconsole(cmd, cwd=None):
    """以「双击语义」启动子进程：无控制台、无标准句柄。返回 Popen。"""
    si = subprocess.STARTUPINFO()
    si.dwFlags = _STARTF_USESTDHANDLES          # 使用句柄字段，但三个句柄都保持 NULL
    return subprocess.Popen(
        cmd, cwd=cwd,
        creationflags=_DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP,
        startupinfo=si, close_fds=True)


def external_monitor_pid():
    """是否存在监听实例（本目录 pid 文件或全机按名查找），返回 pid 或 None"""
    return find_any_listener()[0]


def cursor_pos():
    pt = wt.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def pixel_at(x, y):
    """用 GDI 取屏幕像素，返回 (R,G,B)；失败返回 None"""
    hdc = ctypes.windll.user32.GetDC(None)
    try:
        colorref = ctypes.windll.gdi32.GetPixel(hdc, x, y)
        if colorref == 0xFFFFFFFF:      # CLR_INVALID：坐标在屏幕外
            return None
        return (colorref & 0xFF, (colorref >> 8) & 0xFF, (colorref >> 16) & 0xFF)
    finally:
        ctypes.windll.user32.ReleaseDC(None, hdc)


def default_config_path():
    if len(sys.argv) > 2 and sys.argv[1] == "--config":
        return os.path.abspath(sys.argv[2])
    return os.path.join(SCRIPT_DIR, "config.json")


CONFIG_PATH = default_config_path()

DEFAULTS = {
    "username": "",
    "password_dpapi": "",
    "password_b64": "",
    "password": "",
    "enabled": True,
    "trigger_delay": 0.8,
    "cooldown_after_login": 60,
    "window_title_keyword": "aTrust",
    "trusted_executable_path": "",
    "trusted_executable_names": ["atrust.exe", "atrustagent.exe"],
    "min_client_size": [550, 300],
    "fallback_scan_interval": 0,
    "startup_delay": 0,
    "auto_resume_at": 0,
    "auto_correct": True,
    "min_detect_interval": 2.0,
    "max_detects_per_minute": 20,
    "cheap_check_first": True,
    "watch_object_show": False,
    "search_radius": 160,
    "max_button_area": 60000,
    "max_screenshots_per_sec": 2,
    "coords": {
        "username": [1059, 295],
        "password": [1059, 385],
        "checkbox": [815, 466],
        "login_button": [1059, 533],
        "design_size": [1382, 854],
    },
    "login_button_color": [28, 110, 255],
    "color_tolerance": 40,
    "click_checkbox": False,
    "verbose": True,
}


def load_config():
    return read_config(CONFIG_PATH, DEFAULTS)


def decode_password(cfg):
    return get_password(cfg)


def _window_icon_path():
    """窗口图标：打包版从 _MEIPASS/assets 取（构建时注入）；
    源码模式依次找本目录与 build/。找不到返回 None（用默认图标）。"""
    return asset_path("app_icon.ico")


def _fmt_seconds(v):
    """把秒数格式化成输入框友好的字符串：整数不带小数点"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "0"
    return str(int(f)) if f == int(f) else ("%g" % f)

# ---------------- 界面配色 ----------------
C_BG = "#F6F8FA"
C_CARD = "#FFFFFF"
C_SIDEBAR = "#EDF2F4"
C_BORDER = "#E3E9ED"
C_PRIMARY = "#087F72"
C_PRIMARY_HOVER = "#06665C"
C_PRIMARY_SOFT = "#E2F2ED"
C_DANGER = "#C24140"
C_DANGER_HOVER = "#A83232"
C_SUCCESS = "#087F5B"
C_WARNING = "#9A6700"
C_GRAY_BTN = "#F0F4F6"
C_GRAY_BTN_HOVER = "#E5ECEF"
C_TEXT = "#182B35"
C_SUB = "#5C707C"
C_HINT = "#71838D"
_DIAG_DONE = object()


def probe_design_point(cfg, point, design_size):
    """Convert a visible, trusted client's screen point to design coordinates."""
    import atrust_autologin as core

    dw, dh = design_size
    if dw <= 0 or dh <= 0:
        raise ValueError("基准尺寸必须大于 0")
    x, y = point
    hit = core._USER32.WindowFromPoint(wt.POINT(x, y))
    hwnd = core._USER32.GetAncestor(hit, 2) if hit else None
    if (not core.is_target_window(hwnd, cfg.get("window_title_keyword", "aTrust"))
            or not core.trusted_window_process(hwnd, cfg)):
        raise ValueError("请将鼠标移到可信 aTrust 窗口内，避开本工具或其他遮挡窗口")
    ox, oy = core.window_client_origin(hwnd)
    cw, ch = core.get_client_size(hwnd)
    if not (ox <= x < ox + cw and oy <= y < oy + ch):
        raise ValueError("请将鼠标移到 aTrust 窗口内容区域")
    return (min(dw - 1, round((x - ox) * dw / cw)),
            min(dh - 1, round((y - oy) * dh / ch)))


def verify_sangfor_signature(path):
    """Return a verified Sangfor signer subject; never trust by filename alone."""
    if not os.path.isabs(path):
        raise ValueError("客户端映像路径不是绝对路径")
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise RuntimeError("找不到 Windows PowerShell，无法验证客户端数字签名")
    script = (
        "$ErrorActionPreference='Stop';"
        "$s=Get-AuthenticodeSignature -LiteralPath $env:ATRUST_TARGET_IMAGE;"
        "if ($s.Status.ToString() -ne 'Valid' -or $null -eq $s.SignerCertificate) { exit 2 };"
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "[Console]::WriteLine($s.SignerCertificate.Subject)"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20,
        creationflags=NO_WINDOW,
        env=dict(os.environ, ATRUST_TARGET_IMAGE=os.path.abspath(path)))
    if result.returncode:
        raise ValueError("Windows 未能验证该程序的有效数字签名")
    subject = (result.stdout or "").strip().splitlines()[-1:]
    subject = subject[0] if subject else ""
    if "sangfor technologies inc." not in subject.casefold():
        raise ValueError("签名发布者不是 Sangfor Technologies Inc.")
    return subject


def discover_signed_sangfor_clients(cfg):
    """Find visible aTrust-titled clients and accept only valid Sangfor signatures."""
    import atrust_autologin as core

    keyword = cfg.get("window_title_keyword", "aTrust")
    minimum = cfg.get("min_client_size", [550, 300])
    candidates = {}
    for row in core.list_windows_by_keyword(keyword):
        hwnd = row["hwnd"]
        if row.get("own") or row.get("iconic") or row.get("cloaked"):
            continue
        if not core.is_target_window(hwnd, keyword, minimum):
            continue
        pid = core.window_pid(hwnd)
        path = core._process_image_path(pid) if pid else ""
        if not path:
            continue
        path = os.path.abspath(path)
        if path in candidates:
            continue
        try:
            subject = verify_sangfor_signature(path)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            continue
        candidates[path] = {"path": path, "signer": subject, "title": row.get("title", "")}
    return list(candidates.values())


def _line_icon(name, color, size=20):
    """Draw original line icons at 3x resolution for crisp DPI scaling."""
    from PIL import Image, ImageDraw

    image = Image.new("RGBA", (72, 72))
    draw = ImageDraw.Draw(image)
    def line(points):
        draw.line([(x * 3, y * 3) for x, y in points], fill=color, width=5, joint="curve")
    if name == "connection":
        draw.rounded_rectangle((9, 12, 63, 48), radius=6, outline=color, width=5)
        line([(12, 16), (12, 20), (7, 20), (17, 20)])
    elif name == "settings":
        for y, x in ((6, 9), (12, 16), (18, 10)):
            line([(4, y), (20, y)])
            draw.ellipse(((x - 2) * 3, (y - 2) * 3, (x + 2) * 3, (y + 2) * 3),
                         fill=C_SIDEBAR, outline=color, width=4)
    elif name == "activity":
        line([(3, 13), (7, 13), (10, 6), (14, 19), (17, 11), (21, 11)])
    elif name == "shield":
        line([(12, 3), (20, 6), (20, 12), (18, 17), (12, 21), (6, 17), (4, 12), (4, 6), (12, 3)])
        line([(8, 12), (11, 15), (16, 9)])
    elif name == "file":
        line([(6, 3), (15, 3), (19, 7), (19, 21), (6, 21), (6, 3)])
        line([(14, 3), (14, 8), (19, 8)])
        line([(9, 12), (16, 12)])
        line([(9, 16), (16, 16)])
    elif name == "folder":
        line([(3, 7), (3, 4), (10, 4), (13, 7), (21, 7), (21, 20), (3, 20), (3, 7), (21, 7)])
    elif name == "clear":
        line([(4, 6), (20, 6)])
        line([(9, 6), (9, 3), (15, 3), (15, 6)])
        line([(6, 6), (7, 21), (17, 21), (18, 6)])
        line([(10, 10), (10, 17)])
        line([(14, 10), (14, 17)])
    return ctk.CTkImage(light_image=image, dark_image=image, size=(size, size))


def _brand_icon():
    path = asset_path("app_icon_256.png")
    if path:
        from PIL import Image
        with Image.open(path) as image:
            mark = image.copy()
        return ctk.CTkImage(light_image=mark, dark_image=mark, size=(44, 44))
    return _line_icon("shield", C_PRIMARY, 36)


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.proc = None
        self.msg_queue = queue.Queue()
        self._diag_running = False
        self._diag_cancel = threading.Event()
        self._diag_proc = None
        self._diag_lock = threading.Lock()
        self._close_after_diag = False
        self._dirty = False
        self._external_listener = None
        self._log_tail_active = False

        root.title(APP_NAME)
        root.configure(fg_color=C_BG)
        root.minsize(760, 540)
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(2, weight=1)
        self.font_title = ctk.CTkFont(family="Microsoft YaHei UI", size=22, weight="bold")
        self.font_hero = ctk.CTkFont(family="Microsoft YaHei UI", size=19, weight="bold")
        self.font_h = ctk.CTkFont(family="Microsoft YaHei UI", size=15, weight="bold")
        self.font_body = ctk.CTkFont(family="Microsoft YaHei UI", size=13)
        self.font_small = ctk.CTkFont(family="Microsoft YaHei UI", size=12)
        self.font_mono = ctk.CTkFont(family="Consolas", size=13)
        self.font_log = ctk.CTkFont(family="Microsoft YaHei UI", size=12)
        self.icons = {name: _line_icon(name, C_SUB) for name in ("connection", "settings", "activity")}
        self.icons_active = {name: _line_icon(name, C_PRIMARY) for name in self.icons}
        self.shield_icon = _brand_icon()

        self._build_shell()
        self._build_header()
        self._build_connection_card()
        self._build_cred_card()
        self._build_run_card()
        self._build_trust_card()
        self._build_coord_card()
        self._build_tools_card()
        self._build_log_card()
        self._build_actions()
        self._show_page("connection")
        self._form_vars = [self.var_user, self.var_pass, self.var_enabled,
                           self.var_delay, *self.coord_vars.values(), self.var_design,
                           self.var_trusted_path]
        self._saved_form_values = self._form_values()
        for variable in self._form_vars:
            variable.trace_add("write", self._on_form_change)
        root.bind("<Control-s>", self._save_shortcut)
        root.after(400, self._check_external_monitor)
        root.after(150, self._drain_queue)

    def _build_shell(self):
        top = ctk.CTkFrame(self.root, fg_color=C_CARD, corner_radius=0)
        top.grid(row=0, column=0, sticky="ew")
        top.grid_columnconfigure(1, weight=1)
        self.shield_icon.configure(size=(30, 30))
        ctk.CTkLabel(top, text="", image=self.shield_icon, width=30, height=30).grid(
            row=0, column=0, padx=(24, 10), pady=14)
        ctk.CTkLabel(top, text="aTrust  登录助手", font=self.font_h,
                     text_color=C_TEXT).grid(row=0, column=1, sticky="w")
        self.status_badge = ctk.CTkLabel(
            top, text="●  未运行", width=90, height=28, corner_radius=14,
            font=self.font_small, fg_color=C_GRAY_BTN, text_color=C_SUB)
        self.status_badge.grid(row=0, column=2, padx=12)
        ctk.CTkButton(top, text="帮助", width=48, height=30, font=self.font_small,
                     fg_color="transparent", text_color=C_SUB,
                     hover_color=C_GRAY_BTN, command=self.show_about).grid(
            row=0, column=3, padx=(0, 20))
        navigation = ctk.CTkFrame(self.root, fg_color=C_CARD, corner_radius=0)
        navigation.grid(row=1, column=0, sticky="ew")
        self.nav_buttons = {}
        for column, (key, text) in enumerate((("connection", "自动登录"),
                                             ("settings", "设置"),
                                             ("activity", "运行记录"))):
            button = ctk.CTkButton(
                navigation, text=text, image=self.icons[key], width=120,
                height=36, corner_radius=8, font=self.font_body,
                fg_color="transparent", hover_color=C_GRAY_BTN_HOVER, text_color=C_SUB,
                command=lambda page=key: self._show_page(page))
            button.grid(row=0, column=column, padx=(24 if column == 0 else 4, 0), pady=(0, 12))
            self.nav_buttons[key] = button
        self.workspace = ctk.CTkFrame(self.root, fg_color=C_BG, corner_radius=0)
        self.workspace.grid(row=2, column=0, sticky="nsew", padx=24, pady=(0, 18))
        self.workspace.grid_columnconfigure(0, weight=1)
        self.workspace.grid_rowconfigure(1, weight=1)
        self.pages = {}
        for key in self.nav_buttons:
            if key == "activity":
                # The log owns its scrollbar and expands with the window.
                page = ctk.CTkFrame(self.workspace, fg_color=C_BG, corner_radius=0)
                page.grid_rowconfigure(1, weight=1)
            else:
                page = ctk.CTkScrollableFrame(
                    self.workspace, fg_color=C_BG, corner_radius=0,
                    scrollbar_button_color="#CED8DF", scrollbar_button_hover_color="#B3C2CB")
            page.grid_columnconfigure(0, weight=1)
            self.pages[key] = page
        self.pages["settings"].grid_columnconfigure((0, 1), weight=1, uniform="settings")
        self.body = self.pages["connection"]

    def _build_header(self):
        head = ctk.CTkFrame(self.workspace, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(20, 16))
        head.grid_columnconfigure(0, weight=1)
        self.page_title = ctk.CTkLabel(head, text="", font=self.font_title, text_color=C_TEXT)
        self.page_title.grid(row=0, column=0, sticky="w")
        self.page_subtitle = ctk.CTkLabel(head, text="", font=self.font_small,
                                         text_color=C_SUB, anchor="w")
        self.page_subtitle.grid(row=1, column=0, sticky="w", pady=(4, 0))

    def _show_page(self, key):
        self._hide_log_menu()
        titles = {"connection": ("自动登录", "配置一次，在需要时自动登录。"),
                  "settings": ("设置", "调整启动方式与客户端，通常无需修改高级选项。"),
                  "activity": ("运行记录", "查看后台动态，遇到问题时运行检查。")}
        self._current_page = key
        for page_key, page in self.pages.items():
            if page_key == key:
                page.grid(row=1, column=0, sticky="nsew")
            else:
                # 清除 CTk 记录的布局，防止 DPI 变化时重新显示隐藏页面。
                page.grid_forget()
            self.nav_buttons[page_key].configure(
                fg_color=C_PRIMARY_SOFT if page_key == key else "transparent",
                text_color=C_PRIMARY if page_key == key else C_SUB,
                image=self.icons_active[page_key] if page_key == key else self.icons[page_key])
        self.page_title.configure(text=titles[key][0])
        self.page_subtitle.configure(text=titles[key][1])

    def _card(self, page, row, title):
        frame = ctk.CTkFrame(self.pages[page], fg_color=C_CARD, corner_radius=14,
                              border_width=1, border_color=C_BORDER)
        frame.grid(row=row, column=0, sticky="ew", padx=(0, 4), pady=(0, 12))
        frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(frame, text=title, font=self.font_h, text_color=C_TEXT).grid(
            row=0, column=0, sticky="w", padx=20, pady=(16, 10))
        return frame

    def _build_connection_card(self):
        card = ctk.CTkFrame(self.body, fg_color="#E8F4EF", border_width=1,
                             border_color="#D6E9E0", corner_radius=14)
        self.connection_card = card
        card.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 12))
        card.grid_columnconfigure(0, weight=1)
        self.hero_title = ctk.CTkLabel(card, text="准备好后，开启自动登录", font=self.font_hero,
                                       text_color=C_TEXT, anchor="w")
        self.hero_title.grid(row=0, column=0, sticky="w", padx=20, pady=(22, 6))
        self.var_status = tk.StringVar(value="填写下方账号，启动后会在后台守候登录窗口。")
        ctk.CTkLabel(card, textvariable=self.var_status, font=self.font_small,
                     wraplength=400, justify="left", anchor="w", text_color=C_SUB).grid(
            row=1, column=0, sticky="w", padx=20, pady=(0, 22))
        ctk.CTkLabel(self.body, text="关闭此窗口后，后台会继续运行。短信等二次认证需手动完成。",
                     font=self.font_small, text_color=C_HINT).grid(
            row=2, column=0, sticky="w", padx=4, pady=(2, 10))

    def _build_cred_card(self):
        card = self._card("connection", 1, "登录账号")
        form = ctk.CTkFrame(card, fg_color="transparent")
        form.grid(row=1, column=0, sticky="ew", padx=20, pady=(0, 18))
        form.grid_columnconfigure((0, 1), weight=1, uniform="credentials")
        ctk.CTkLabel(form, text="账号", font=self.font_body, text_color=C_SUB).grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        self.var_user = tk.StringVar(value=self.cfg.get("username", ""))
        self.entry_user = ctk.CTkEntry(
            form, textvariable=self.var_user, height=40, corner_radius=8,
            font=self.font_body, fg_color="#F8FAFB", border_color=C_BORDER, border_width=1)
        self.entry_user.grid(row=1, column=0, sticky="ew", padx=(0, 16))
        ctk.CTkLabel(form, text="密码", font=self.font_body, text_color=C_SUB).grid(
            row=0, column=1, sticky="w", pady=(0, 6))
        self._password_unavailable = False
        try:
            password = decode_password(self.cfg)
        except CredentialError as exc:
            password = ""
            self._password_unavailable = True
            messagebox.showwarning("请重新设置密码", str(exc))
        self.var_pass = tk.StringVar(value=password)
        password_row = ctk.CTkFrame(form, fg_color="transparent")
        password_row.grid(row=1, column=1, sticky="ew")
        password_row.grid_columnconfigure(0, weight=1)
        self.entry_pass = ctk.CTkEntry(
            password_row, textvariable=self.var_pass, height=40, corner_radius=8,
            font=self.font_body, show="•", fg_color="#F8FAFB", border_color=C_BORDER, border_width=1)
        self.entry_pass.grid(row=0, column=0, sticky="ew")
        self.btn_pass_toggle = ctk.CTkButton(
            password_row, text="显示", width=54, height=40, font=self.font_small,
            fg_color=C_GRAY_BTN, hover_color=C_GRAY_BTN_HOVER, text_color=C_SUB,
            corner_radius=8, command=self._toggle_pass)
        self.btn_pass_toggle.grid(row=0, column=1, padx=(6, 0))
        ctk.CTkLabel(form, text="密码经 Windows 加密，仅当前系统账号可读取。",
                     font=self.font_small, text_color=C_HINT, wraplength=430,
                     justify="left").grid(row=2, column=0, columnspan=2, sticky="w", pady=(12, 0))

    def _build_run_card(self):
        card = self._card("settings", 0, "自动登录")
        card.grid(padx=(0, 10))
        self.var_enabled = tk.BooleanVar(value=bool(self.cfg.get("enabled", True)))
        self.var_autostart = tk.BooleanVar(value=autostart_enabled())
        for row, (title, description, variable, command) in enumerate((
                ("启用自动登录", "识别到登录页时填入账号与密码。", self.var_enabled, None),
                ("开机启动监听", "登录 Windows 后自动在后台运行。", self.var_autostart, self.toggle_autostart)), 1):
            item = ctk.CTkFrame(card, fg_color="transparent")
            item.grid(row=row, column=0, sticky="ew", padx=18, pady=(2, 10))
            item.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(item, text=title, height=22, font=self.font_body, text_color=C_TEXT).grid(
                row=0, column=0, sticky="w")
            ctk.CTkLabel(item, text=description, height=20, font=self.font_small, text_color=C_HINT,
                         wraplength=200, justify="left").grid(
                row=1, column=0, sticky="w", pady=(2, 0))
            ctk.CTkSwitch(item, text="", width=44, variable=variable, onvalue=True, offvalue=False,
                           progress_color=C_PRIMARY, command=command).grid(
                row=0, column=1, rowspan=2, padx=(12, 0))
        delay = ctk.CTkFrame(card, fg_color="#F8FAFB", corner_radius=9)
        delay.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 12))
        delay.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(delay, text="开机延迟", height=22, font=self.font_body, text_color=C_TEXT).grid(
            row=0, column=0, sticky="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(delay, text="只影响开机启动", height=20, font=self.font_small,
                     text_color=C_HINT).grid(row=1, column=0, sticky="w", padx=14, pady=(0, 10))
        self.var_delay = tk.StringVar(value=_fmt_seconds(self.cfg.get("startup_delay", 0)))
        ctk.CTkEntry(delay, textvariable=self.var_delay, width=66, height=34,
                     font=self.font_body, justify="center", border_color=C_BORDER,
                     border_width=1).grid(row=0, column=1, rowspan=2, padx=(10, 6))
        ctk.CTkLabel(delay, text="秒", font=self.font_small, text_color=C_SUB).grid(
            row=0, column=2, rowspan=2, padx=(0, 14))
        pause = ctk.CTkFrame(card, fg_color="transparent")
        pause.grid(row=4, column=0, sticky="ew", padx=18, pady=(0, 16))
        ctk.CTkLabel(pause, text="临时暂停", font=self.font_small, text_color=C_SUB).pack(
            side="left", padx=(0, 8))
        self.pause_buttons = []
        for minutes in (10, 30):
            button = ctk.CTkButton(
                pause, text="%d 分钟" % minutes, width=74, height=30,
                font=self.font_small, fg_color=C_GRAY_BTN, hover_color=C_GRAY_BTN_HOVER,
                text_color=C_TEXT, command=lambda value=minutes: self.pause_auto_login(value * 60))
            button.pack(side="left", padx=(0, 8))
            self.pause_buttons.append(button)

    def _build_coord_card(self):
        card = self._card("settings", 1, "高级 · 窗口定位")
        card.grid(columnspan=2)
        self.btn_coords = ctk.CTkButton(
            card, text="展开设置", width=90, height=30, font=self.font_small,
            fg_color=C_GRAY_BTN, hover_color=C_GRAY_BTN_HOVER,
            text_color=C_SUB, command=self._toggle_coords)
        self.btn_coords.grid(row=0, column=1, padx=22, pady=(14, 8))
        self.coord_frame = ctk.CTkFrame(card, fg_color="transparent")
        self.coord_frame.grid_columnconfigure(1, weight=1)
        self.coord_vars = {}
        for row, (key, label) in enumerate((("username", "账号输入框"), ("password", "密码输入框"),
                                             ("checkbox", "协议勾选框"), ("login_button", "登录按钮"))):
            ctk.CTkLabel(self.coord_frame, text=label, font=self.font_body, text_color=C_SUB).grid(
                row=row, column=0, sticky="w", pady=5)
            variable = tk.StringVar(value=", ".join(str(x) for x in self.cfg["coords"][key]))
            ctk.CTkEntry(self.coord_frame, textvariable=variable, width=140, height=34,
                         font=self.font_mono, border_width=1, border_color=C_BORDER).grid(
                row=row, column=1, sticky="e", pady=5, padx=(16, 0))
            self.coord_vars[key] = variable
        ctk.CTkLabel(self.coord_frame, text="基准尺寸", font=self.font_body, text_color=C_SUB).grid(
            row=4, column=0, sticky="w", pady=5)
        self.var_design = tk.StringVar(value=", ".join(str(x) for x in self.cfg["coords"]["design_size"]))
        ctk.CTkEntry(self.coord_frame, textvariable=self.var_design, width=140, height=34,
                     font=self.font_mono, border_width=1, border_color=C_BORDER).grid(
            row=4, column=1, sticky="e", pady=5, padx=(16, 0))
        self.btn_calibrate = ctk.CTkButton(
            self.coord_frame, text="自动校准", width=110, height=32,
            font=self.font_small, fg_color=C_GRAY_BTN, text_color=C_TEXT,
            hover_color=C_GRAY_BTN_HOVER, command=self.run_calibrate)
        self.btn_calibrate.grid(row=5, column=0, sticky="w", pady=(10, 0))
        ctk.CTkButton(self.coord_frame, text="手动取点…", width=110, height=32,
                     font=self.font_small, fg_color=C_GRAY_BTN, text_color=C_TEXT,
                     hover_color=C_GRAY_BTN_HOVER, command=self.open_probe).grid(
            row=5, column=1, sticky="e", pady=(10, 0))
        self._refresh_coord_snapshot()

    def _build_trust_card(self):
        card = self._card("settings", 0, "aTrust 客户端")
        card.grid(row=0, column=1, sticky="nsew", padx=(2, 4))
        self.var_trusted_path = tk.StringVar(
            value=self.cfg.get("trusted_executable_path", ""))
        self.var_trust_status = tk.StringVar(value=(
            "已绑定完整程序路径" if self.var_trusted_path.get() else
            "尚未绑定；默认仅接受内置客户端文件名"))
        ctk.CTkLabel(card, textvariable=self.var_trusted_path, font=self.font_small,
                     text_color=C_SUB, wraplength=240, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=22, pady=(0, 6))
        ctk.CTkLabel(card, textvariable=self.var_trust_status, font=self.font_small,
                     text_color=C_HINT, wraplength=240, justify="left").grid(
            row=2, column=0, sticky="w", padx=22, pady=(0, 14))
        self.btn_trust_client = ctk.CTkButton(
            card, text="检测并绑定客户端", width=160, height=34,
            font=self.font_small, fg_color=C_GRAY_BTN, hover_color=C_GRAY_BTN_HOVER,
            text_color=C_TEXT, command=self.detect_trusted_client)
        self.btn_trust_client.grid(row=3, column=0, sticky="w", padx=22, pady=(0, 18))

    def _refresh_coord_snapshot(self):
        self._coord_snapshot = {key: variable.get().strip() for key, variable in self.coord_vars.items()}
        self._coord_snapshot["design_size"] = self.var_design.get().strip()

    def _build_tools_card(self):
        self.log_toolbar = ctk.CTkFrame(self.pages["activity"], fg_color="transparent")
        tools = self.log_toolbar
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        tools.grid_columnconfigure(2, weight=1)
        self.btn_test = ctk.CTkButton(
            tools, text="检测登录页", width=108, height=34, font=self.font_small,
            corner_radius=8, fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
            command=self.test_page)
        self.btn_test.grid(row=0, column=0, padx=(0, 8))
        self.btn_doctor = ctk.CTkButton(
            tools, text="环境检查", width=100, height=34, font=self.font_small,
            fg_color=C_CARD, border_width=1, border_color=C_BORDER, text_color=C_TEXT,
            hover_color=C_GRAY_BTN_HOVER, command=self.run_doctor)
        self.btn_doctor.grid(row=0, column=1)
        self.btn_export = ctk.CTkButton(
            tools, text="导出诊断", width=96, height=34, font=self.font_small,
            fg_color="transparent", text_color=C_SUB, hover_color=C_GRAY_BTN_HOVER,
            command=self.export_diagnostic_report)
        self.btn_export.grid(row=0, column=3, padx=(8, 4))
        self.btn_more = ctk.CTkButton(
            tools, text="更多  ···", width=80, height=34, font=self.font_small,
            fg_color=C_CARD, border_width=1, border_color=C_BORDER, text_color=C_SUB,
            hover_color=C_GRAY_BTN_HOVER, command=self._open_log_menu)
        self.btn_more.grid(row=0, column=4)
        self._build_log_menu()

    def _build_log_menu(self):
        # Keep the popover in the same window: no native menu or focus grab.
        self.log_menu = ctk.CTkFrame(
            self.root, width=244, corner_radius=12, fg_color=C_CARD,
            border_width=1, border_color="#D6E0E5")
        self.log_menu.grid_columnconfigure(0, weight=1)
        self.log_menu_buttons = []
        self.tool_icons = {}
        entries = (("file", "打开完整日志", "日志与文件", self.open_log),
                   ("folder", "打开程序目录", None, self.open_dir),
                   ("clear", "清空当前显示", "separator", self._clear_log))
        row = 0
        for name, label, group, command in entries:
            if group == "separator":
                ctk.CTkFrame(self.log_menu, height=1, fg_color=C_BORDER).grid(
                    row=row, column=0, sticky="ew", padx=16, pady=(7, 6))
                row += 1
            elif group:
                ctk.CTkLabel(self.log_menu, text=group, height=20, anchor="w",
                             font=self.font_small, text_color=C_HINT).grid(
                    row=row, column=0, sticky="ew", padx=20, pady=(12, 4))
                row += 1
            color = C_DANGER if name == "clear" else C_SUB
            self.tool_icons[name] = _line_icon(name, color, 18)
            button = ctk.CTkButton(
                self.log_menu, text=label, image=self.tool_icons[name], anchor="w",
                width=224, height=38, corner_radius=7, border_spacing=12,
                font=self.font_body, fg_color="transparent",
                hover_color="#FCEFED" if name == "clear" else C_PRIMARY_SOFT,
                text_color=C_DANGER if name == "clear" else C_TEXT,
                command=lambda action=command: self._invoke_log_menu(action))
            button.grid(row=row, column=0, sticky="ew", padx=8,
                        pady=(0, 9 if name == "clear" else 2))
            button.bind("<Down>", lambda event, b=button: self._move_log_menu_focus(b, 1))
            button.bind("<Up>", lambda event, b=button: self._move_log_menu_focus(b, -1))
            button.bind("<Tab>", lambda event, b=button: self._move_log_menu_focus(b, 1))
            button.bind("<Shift-Tab>", lambda event, b=button: self._move_log_menu_focus(b, -1))
            button.bind("<Return>", lambda event, b=button: b.invoke())
            button.bind("<space>", lambda event, b=button: b.invoke())
            button.bind("<FocusIn>", lambda event, b=button: b.configure(fg_color=C_GRAY_BTN))
            button.bind("<FocusOut>", lambda event, b=button: b.configure(fg_color="transparent"))
            self.log_menu_buttons.append(button)
            row += 1
        self.root.bind("<ButtonPress-1>", self._log_menu_outside_click, add="+")
        self.root.bind("<Escape>", self._dismiss_log_menu, add="+")
        self.root.bind("<Configure>", self._log_menu_root_changed, add="+")
        self.root.bind("<Unmap>", self._log_menu_root_changed, add="+")
        self.root.bind("<FocusOut>", self._log_menu_focus_out, add="+")

    def _open_log_menu(self):
        if self.log_menu.winfo_manager():
            self._hide_log_menu()
            return
        self.root.update_idletasks()
        scale = ctk.ScalingTracker.get_widget_scaling(self.log_menu)
        gap = round(8 * scale)
        width, height = self.log_menu.winfo_reqwidth(), self.log_menu.winfo_reqheight()
        right = self.btn_more.winfo_rootx() + self.btn_more.winfo_width() - self.root.winfo_rootx()
        y = self.btn_more.winfo_rooty() + self.btn_more.winfo_height() - self.root.winfo_rooty() + gap
        x = max(gap, min(right - width, self.root.winfo_width() - width - gap))
        y = max(gap, min(y, self.root.winfo_height() - height - gap))
        # place() uses logical pixels in CTk, whereas Tk geometry is physical.
        self.log_menu.place(x=x / scale, y=y / scale)
        self._log_menu_anchor = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                                 self.root.winfo_width(), self.root.winfo_height())
        self.log_menu.lift()
        self.btn_more.configure(fg_color=C_PRIMARY_SOFT, text_color=C_PRIMARY)
        self._move_log_menu_focus(None, 1)

    def _hide_log_menu(self):
        menu = getattr(self, "log_menu", None)
        if menu is not None and menu.winfo_manager():
            menu.place_forget()
            self.btn_more.configure(fg_color=C_CARD, text_color=C_SUB)

    def _dismiss_log_menu(self, _event=None):
        if self.log_menu.winfo_manager():
            self._hide_log_menu()
            self.btn_more.focus_set()
            return "break"

    def _invoke_log_menu(self, command):
        self._hide_log_menu()
        command()

    def _move_log_menu_focus(self, current, step):
        available = [button for button in self.log_menu_buttons if button.cget("state") != "disabled"]
        index = available.index(current) + step if current in available else 0
        available[index % len(available)].focus_set()
        return "break"

    def _log_menu_outside_click(self, event):
        if not self.log_menu.winfo_manager():
            return
        widget = event.widget
        while widget is not None:
            if widget in (self.log_menu, self.btn_more):
                return
            widget = getattr(widget, "master", None)
        self._hide_log_menu()

    def _log_menu_root_changed(self, event):
        if event.widget is self.root:
            current = (self.root.winfo_rootx(), self.root.winfo_rooty(),
                       self.root.winfo_width(), self.root.winfo_height())
            if event.type == tk.EventType.Unmap or current != getattr(self, "_log_menu_anchor", None):
                self._hide_log_menu()

    def _log_menu_focus_out(self, _event):
        def check_focus():
            if self.root.focus_get() is None:
                self._hide_log_menu()
        self.root.after_idle(check_focus)

    def _build_log_card(self):
        card = self._card("activity", 1, "后台日志")
        self.log_card = card
        card.grid(sticky="nsew", padx=0, pady=0)
        card.grid_rowconfigure(1, weight=1)
        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.grid(row=0, column=1, padx=22, pady=(14, 8))
        self.btn_copy_log = ctk.CTkButton(actions, text="复制日志", width=82, height=30,
                      font=self.font_small, fg_color=C_GRAY_BTN, text_color=C_SUB,
                      hover_color=C_GRAY_BTN_HOVER, command=self._copy_log)
        self.btn_copy_log.pack(side="left", padx=(0, 6))
        self.log = ctk.CTkTextbox(
            card, height=120, font=self.font_log, wrap="word", corner_radius=0,
            fg_color=C_CARD, text_color="#334752", border_width=0,
            scrollbar_button_color="#CED8DF")
        self.log.grid(row=1, column=0, columnspan=2, sticky="nsew", padx=16, pady=(2, 8))
        self.log.configure(state="disabled")
        ctk.CTkLabel(card, text="最近 1000 行 · 完整日志可从「更多」打开",
                     font=self.font_small, text_color=C_HINT).grid(
            row=2, column=0, columnspan=2, sticky="w", padx=22, pady=(0, 18))

    def _copy_log(self):
        text = self.log.get("1.0", "end-1c")
        if not text.strip():
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.btn_copy_log.configure(text="已复制")
        self.root.after(1500, lambda: self.btn_copy_log.configure(text="复制日志"))

    def show_about(self):
        messagebox.showinfo("关于 aTrust 登录助手",
            "aTrust 登录助手  v%s\n\n"
            "确认账号与密码后，点击「启动助手」。\n"
            "关闭配置窗口，后台监听会继续运行。\n"
            "修改后点击「保存更改」，或按 Ctrl+S。\n"
            "暂停后台运行请点击首页的「停止助手」。\n\n"
            "密码由当前 Windows 用户加密保存。\n"
            "短信等二次认证仍需手动完成。\n\n"
            "安装位置：%s" % (APP_VERSION, SCRIPT_DIR), parent=self.root)

    def _build_actions(self):
        footer = self.save_bar = ctk.CTkFrame(self.workspace, fg_color=C_PRIMARY_SOFT,
                                            corner_radius=10)
        footer.grid_columnconfigure(0, weight=1)
        self.var_save_status = tk.StringVar(value="有未保存的更改")
        self.save_status = ctk.CTkLabel(footer, textvariable=self.var_save_status,
                                       font=self.font_small, text_color=C_HINT)
        self.save_status.grid(row=0, column=0, sticky="w", padx=16, pady=10)
        self.btn_save = ctk.CTkButton(
            footer, text="保存更改", width=104, height=34, corner_radius=8, font=self.font_body,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER, command=self.save)
        self.btn_save.grid(row=0, column=1, padx=(10, 12), pady=10)
        self.btn_stop = ctk.CTkButton(
            self.connection_card, text="停止助手", width=130, height=40,
            corner_radius=8, font=self.font_body,
            fg_color=C_CARD, text_color=C_DANGER, hover_color="#FCE9E8",
            border_width=1, border_color="#EACDCA",
            command=self.stop, state="disabled")
        self.btn_cancel_diag = ctk.CTkButton(
            self.log_toolbar, text="取消任务", width=100, height=34, corner_radius=8,
            font=self.font_body, fg_color=C_GRAY_BTN, text_color=C_DANGER,
            hover_color="#FCE9E8", command=self.cancel_diag)
        self.btn_start = ctk.CTkButton(
            self.connection_card, text="启动助手", width=130, height=40,
            corner_radius=8, font=self.font_body,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER, command=self.start)
        self.btn_start.grid(row=0, column=1, rowspan=2, padx=(16, 20), pady=20)

    def _toggle_coords(self):
        if self.coord_frame.winfo_manager():
            self.coord_frame.grid_forget()
            self.btn_coords.configure(text="展开设置")
        else:
            self.coord_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=22, pady=(0, 18))
            self.btn_coords.configure(text="收起设置")

    def _form_values(self):
        return tuple(variable.get() for variable in self._form_vars)

    def _on_form_change(self, *_):
        self._dirty = self._form_values() != self._saved_form_values
        self.var_save_status.set("有未保存的修改" if self._dirty else "配置已加载")
        self.save_status.configure(text_color=C_WARNING if self._dirty else C_HINT)
        self.btn_save.configure(text="保存更改")
        if self._dirty:
            self.save_bar.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        else:
            self.save_bar.grid_forget()

    def _save_shortcut(self, _event):
        self.save()
        return "break"

    def _set_listener_status(self, running, detail=None, starting=False):
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")
        visible, hidden = (self.btn_stop, self.btn_start) if running else (self.btn_start, self.btn_stop)
        hidden.grid_forget()
        visible.grid(row=0, column=1, rowspan=2, padx=(16, 20), pady=20)
        self.status_badge.configure(
            text="●  正在启动" if starting else ("●  监听中" if running else "●  未运行"),
            text_color=C_PRIMARY if running else C_SUB,
            fg_color=C_PRIMARY_SOFT if running else C_GRAY_BTN_HOVER)
        self.hero_title.configure(text="正在启动…" if starting else ("后台正在运行" if running else "准备好后，开启自动登录"))
        self.var_status.set(detail or ("登录页出现时自动处理，关闭本窗口后继续运行。" if running
                                       else "监听已停止，需要时可随时重新启动。"))

    def _check_external_monitor(self):
        """后台监听检测：双击 atrust_autologin.exe 或其它目录副本启动的
        实例都没有窗口，这里持续通过全机按名查找同步状态。"""
        pid, path = find_any_listener()
        pause_detail = None
        if not self._dirty:
            try:
                live = load_config()
                enabled = bool(live.get("enabled", True))
                if enabled != bool(self.var_enabled.get()):
                    self.var_enabled.set(enabled)
                    saved = list(self._saved_form_values)
                    saved[self._form_vars.index(self.var_enabled)] = enabled
                    self._saved_form_values = tuple(saved)
                    self._on_form_change()
                deadline = float(live.get("auto_resume_at", 0) or 0)
                if deadline > time.time() and not enabled:
                    pause_detail = "自动登录暂停中，预计 %d 分钟后恢复。" % max(
                        1, int((deadline-time.time()+59)//60))
            except Exception:
                pass
        current = (pid, path) if pid else None
        previous = self._external_listener
        self._external_listener = current
        own_running = bool(self.proc and self.proc.poll() is None)
        if current and not own_running:
            src = self._foreign_source(path)
            self._set_listener_status(True, "后台监听运行中（PID %d）%s" % (pid, src))
            if current != previous:
                self.info("检测到已在后台运行的监听（pid %d）%s。" % (pid, src))
                self.info("提示：监听全机只能有一个实例；如需重启请先点「停止监听」。")
                if path and os.path.basename(path).lower() == "atrust_autologin.exe":
                    self._follow_listener_log(path)
        elif previous and not own_running:
            self._set_listener_status(False, "后台监听已退出。")
            self.info("检测到后台监听已退出。")
        if pause_detail:
            self.var_status.set(pause_detail + ("" if current or own_running else
                                              "启动监听后才会执行到期恢复。"))
        # Keep checking while the configuration window is open so external
        # stops and restarts are reflected without reopening the GUI.
        self.root.after(1500, self._check_external_monitor)

    def _foreign_source(self, path):
        """来自其它目录的实例，在消息里标出来源，便于发现两份程序并存"""
        if path and os.path.dirname(path).lower() != SCRIPT_DIR.lower():
            return "（来自 %s）" % os.path.dirname(path)
        return ""

    # ---------------- 行为 ----------------
    def _toggle_pass(self):
        visible = bool(self.entry_pass.cget("show"))
        self.entry_pass.configure(show="" if visible else "•")
        self.btn_pass_toggle.configure(text="隐藏" if visible else "显示")

    def _parse_pair(self, text, name):
        parts = [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]
        if len(parts) != 2 or not all(p.lstrip("-").isdigit() for p in parts):
            raise ValueError("%s 格式应为 `x, y`，例如 1059, 295" % name)
        return [int(parts[0]), int(parts[1])]

    def save(self, quiet=False):
        try:
            cfg = load_config()
            cfg["username"] = self.var_user.get().strip()
            pw = self.var_pass.get()
            if self._password_unavailable and not pw:
                raise CredentialError("原密码无法解密，请先重新输入密码；原配置文件已保留")
            set_password(cfg, pw)
            cfg["enabled"] = bool(self.var_enabled.get())
            if cfg["enabled"]:
                cfg["auto_resume_at"] = 0
            cfg["trusted_executable_path"] = self.var_trusted_path.get().strip()
            raw_sd = str(self.var_delay.get()).strip() or "0"
            sd = float(raw_sd)
            if not (0 <= sd <= 600):
                raise ValueError("开机延迟应为 0~600 之间的秒数，例如 60")
            cfg["startup_delay"] = sd
            # 坐标字段：只写回用户真正改动过的输入框。没动过的以配置文件
            # 当前值为准 —— 否则界面内存里的旧坐标会把 --calibrate 刚写入
            # 的新坐标覆盖掉（09-09 用户实测的「校准不生效」根因之一）。
            for key, var in self.coord_vars.items():
                cur = var.get().strip()
                if cur != self._coord_snapshot.get(key):
                    cfg["coords"][key] = self._parse_pair(cur, key)
            ds = self.var_design.get().strip()
            if ds != self._coord_snapshot.get("design_size"):
                cfg["coords"]["design_size"] = self._parse_pair(ds, "基准尺寸")

            self.cfg = write_config(CONFIG_PATH, cfg)
            self._password_unavailable = False
            self._refresh_coord_snapshot()
            self._saved_form_values = self._form_values()
            self._on_form_change()
            self.var_save_status.set("配置已保存")
            if not quiet:
                self.info("配置已保存到 %s（监听中的进程会自动热加载，无需重启）" % CONFIG_PATH)
            return True
        except ValueError as e:
            messagebox.showerror("格式错误", str(e))
        except Exception as e:
            messagebox.showerror("保存失败", str(e))
        return False

    def pause_auto_login(self, seconds):
        if seconds not in (600, 1800):
            raise ValueError("临时暂停时长仅支持 10 或 30 分钟")
        if self._dirty and not self.save(quiet=True):
            return False
        try:
            cfg = load_config()
            current_pause = float(cfg.get("auto_resume_at", 0) or 0) > time.time()
            if not cfg.get("enabled", True) and not current_pause:
                messagebox.showinfo("自动登录已停用", "请先启用自动登录，再设置临时暂停。",
                                    parent=self.root)
                return False
            cfg["enabled"] = False
            cfg["auto_resume_at"] = time.time() + seconds
            self.cfg = write_config(CONFIG_PATH, cfg)
        except (OSError, ValueError) as exc:
            messagebox.showerror("临时暂停失败", "配置未保存，自动登录状态未更改（%s）。" %
                                 type(exc).__name__, parent=self.root)
            return False
        self.var_enabled.set(False)
        self._saved_form_values = self._form_values()
        self._on_form_change()
        self.var_status.set("自动登录已暂停 %d 分钟，到时会自动恢复。" % (seconds // 60))
        self.info("自动登录已暂停 %d 分钟，将自动恢复。" % (seconds // 60))
        return True

    def start(self):
        if self.proc and self.proc.poll() is None:
            self.info("监听已在运行中")
            return
        pid, path = find_any_listener()
        if pid:
            src = self._foreign_source(path)
            self._external_listener = (pid, path)
            self._set_listener_status(True, "后台监听运行中（PID %d）%s" % (pid, src))
            self.info("后台监听已在运行（pid %d）%s，无需重复启动。" % (pid, src))
            self.info("监听全机只能有一个实例；要重启请先点「停止监听」。")
            if path and os.path.basename(path).lower() == "atrust_autologin.exe":
                self._follow_listener_log(path)
            return
        if not self.save(quiet=True):
            return
        cmd, err = monitor_command()
        if not cmd:
            messagebox.showerror("无法启动监听", err)
            return
        try:
            if FROZEN:
                # 打包版主程序是 noconsole：给空句柄 → 输出统一进 atrust.log，
                # GUI 通过日志尾随显示监听动态（GUI 关闭也不影响监听器日志）。
                # --quiet：界面拉起时不弹「已在后台运行」提示框
                self.proc = spawn_noconsole(cmd + ["--quiet"], cwd=SCRIPT_DIR)
            else:
                # 源码模式：子进程是控制台 python，管道直读输出
                child_env = dict(os.environ, PYTHONIOENCODING="utf-8")
                self.proc = subprocess.Popen(
                    cmd,
                    cwd=SCRIPT_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    env=child_env, creationflags=NO_WINDOW)
        except Exception as e:
            messagebox.showerror("启动失败", str(e))
            return
        if self.proc.stdout is not None:
            threading.Thread(target=self._read_output, args=(self.proc,), daemon=True).start()
        else:
            self._start_log_tail()
        self._set_listener_status(True, "正在启动，请稍候…", starting=True)
        self.info("已启动监听进程")
        # 启动验证：onefile 解压约 2~3 秒，若因单实例互斥被拒会在这之后退出。
        # 不能只显示"已启动"——必须确认进程真的活下来，否则按钮状态与现实脱节。
        proc = self.proc
        self.root.after(4000, lambda: self._verify_start(proc))

    def _verify_start(self, proc):
        # 停止或重新启动后，旧进程的延迟回调不再修改当前状态。
        if self.proc is not proc:
            return
        if proc.poll() is None:
            self._set_listener_status(True)
            self.root.after(2000, lambda: self._watch_process(proc))
            return
        self.proc = None
        self._set_listener_status(False, "启动未成功，请查看运行日志。")
        self.info("监听进程启动后退出了，请看上方日志里的原因。")
        self.info("最常见原因：电脑上另一份程序的监听还在运行（如便携版/旧副本）——"
                  "点「停止监听」结束它，再重新启动即可。")

    def _watch_process(self, proc):
        if self.proc is not proc:
            return
        if proc.poll() is None:
            self.root.after(2000, lambda: self._watch_process(proc))
            return
        self.proc = None
        self._set_listener_status(False, "监听进程已退出，请查看运行日志。")
        self.info("监听进程已退出（退出码 %s）" % proc.returncode)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            proc_pid = self.proc.pid
            try:
                if FROZEN:
                    # onefile 的 Popen PID 属于启动器，真正的监听器是同映像
                    # 子进程；只 terminate() 启动器会留下仍在工作的监听器。
                    stopped = stop_processes_in_directory(
                        SCRIPT_DIR, ["atrust_autologin.exe"])
                    if proc_pid not in stopped and self.proc.poll() is None:
                        self.info("无法核验监听进程身份，未停止任何进程")
                        return
                else:
                    self.proc.terminate()
                    self.proc.wait(timeout=5)
                    stopped = [proc_pid]
            except (OSError, subprocess.TimeoutExpired) as exc:
                self.info("停止失败：%s" % exc)
                return
            self.proc = None
            try:
                with open(MONITOR_PID_FILE, encoding="utf-8") as stream:
                    recorded_pid = int(stream.read().strip())
                if recorded_pid in stopped:
                    os.remove(MONITOR_PID_FILE)
                    remove_identity(MONITOR_PID_FILE, recorded_pid)
            except (OSError, ValueError):
                pass
            self.info("已停止监听")
        else:
            pid, path = find_any_listener()
            if pid:
                try:
                    if path and os.path.basename(path).lower() == "atrust_autologin.exe":
                        stopped = stop_processes_in_directory(
                            os.path.dirname(path), ["atrust_autologin.exe"])
                        if pid not in stopped:
                            self.info("监听已退出或身份发生变化，未停止其它进程")
                            return
                    elif not matches_identity(MONITOR_PID_FILE, pid, terminate=True):
                        self.info("无法核验监听进程身份，未停止任何进程")
                        return
                except OSError as exc:
                    self.info("停止失败：%s" % exc)
                    return
                self.info("已停止后台监听（pid %d）%s" % (pid, self._foreign_source(path)))
            else:
                self.info("当前没有监听在运行")
        self._set_listener_status(False)

    def _read_output(self, proc):
        try:
            for line in proc.stdout:
                self.msg_queue.put(line.rstrip("\n"))
        except Exception:
            pass

    def _start_log_tail(self):
        """跟随 atrust.log 增量，把监听器输出显示到日志框（打包版模式）。
        监听器把输出写进日志文件而非管道，因此这里只做轻量的定时增量读取。"""
        if self._log_tail_active:
            return
        self._log_tail_active = True
        self._log_pos = getattr(self, "_log_pos", 0)
        self._tail_log()

    def _follow_listener_log(self, image_path):
        path = os.path.join(os.path.dirname(image_path), "atrust.log")
        if path != getattr(self, "_log_tail_file", LOG_FILE):
            self._log_pos = 0
        self._log_tail_file = path
        self._start_log_tail()

    def _tail_log(self):
        try:
            alive = bool(self.proc and self.proc.poll() is None) or bool(external_monitor_pid())
            path = getattr(self, "_log_tail_file", LOG_FILE)
            if os.path.exists(path):
                size = os.path.getsize(path)
                if size < self._log_pos:        # 日志被轮转/清空，从头读
                    self._log_pos = 0
                if size > self._log_pos:
                    with open(path, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(self._log_pos)
                        data = f.read()
                    self._log_pos = size
                    for line in data.splitlines():
                        self.msg_queue.put(line)
            if alive:
                self.root.after(800, self._tail_log)
            else:
                self._log_tail_active = False
        except Exception:
            self._log_tail_active = False

    def _drain_queue(self):
        try:
            # 每次最多处理 100 条，日志突增时仍让出事件循环处理用户操作。
            for _ in range(100):
                item = self.msg_queue.get_nowait()
                if item is _DIAG_DONE:      # 诊断/校准子进程结束 → 恢复界面
                    self._after_diag()
                elif isinstance(item, tuple) and item[:1] == ("trust-candidates",):
                    self._finish_trust_detection(item[1], item[2])
                elif isinstance(item, tuple) and item[:1] == ("calibration-preview",):
                    self._calibration_preview = item[1]
                else:
                    self.info(item)
        except queue.Empty:
            pass
        self.root.after(150, self._drain_queue)

    def detect_trusted_client(self):
        if getattr(self, "_trust_scan_running", False):
            return
        self._trust_scan_running = True
        self.btn_trust_client.configure(state="disabled", text="正在检查签名…")
        self.var_trust_status.set("正在查找可见的 aTrust 窗口并核验发布者签名。")

        def run():
            try:
                candidates = discover_signed_sangfor_clients(self.cfg)
                self.msg_queue.put(("trust-candidates", candidates, None))
            except Exception as exc:
                self.msg_queue.put(("trust-candidates", [], str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def _finish_trust_detection(self, candidates, error):
        self._trust_scan_running = False
        self.btn_trust_client.configure(state="normal", text="检测并绑定客户端")
        if error:
            self.var_trust_status.set("客户端检查失败。")
            messagebox.showerror("客户端检查失败", error, parent=self.root)
            return
        if not candidates:
            self.var_trust_status.set("未找到可核验签名的可见客户端。")
            messagebox.showinfo("未找到可信客户端",
                "请先打开 aTrust 登录窗口；检测只接受有效的 Sangfor Technologies Inc. 数字签名。",
                parent=self.root)
            return
        if len(candidates) != 1:
            details = "\n\n".join("路径：%s\n签名：%s" % (item["path"], item["signer"])
                                    for item in candidates)
            self.var_trust_status.set("检测到多个已签名客户端，请仅保留一个登录窗口后重试。")
            messagebox.showinfo("检测到多个客户端", details, parent=self.root)
            return
        candidate = candidates[0]
        prompt = ("Windows 已验证该程序具有有效签名。\n\n发布者：%s\n完整路径：\n%s\n\n"
                  "确认将自动登录信任范围绑定到此完整路径吗？"
                  % (candidate["signer"], candidate["path"]))
        if not messagebox.askyesno("确认客户端身份", prompt, parent=self.root):
            self.var_trust_status.set("未更改客户端信任范围。")
            return
        if self._dirty and not self.save(quiet=True):
            return
        previous = self.var_trusted_path.get()
        self.var_trusted_path.set(candidate["path"])
        if not self.save(quiet=True):
            self.var_trusted_path.set(previous)
            self.var_trust_status.set("保存失败，客户端信任范围未更改。")
            return
        self.var_trust_status.set("已绑定 Windows 验证的 Sangfor 签名客户端。")
        self.info("已确认并绑定可信客户端路径：%s" % candidate["path"])

    def _build_diagnostic_report(self):
        """Create an explicitly exportable report with credentials and user paths removed."""
        try:
            cfg = load_config()
            config_state = "valid"
            enabled = bool(cfg.get("enabled", True))
            username = str(cfg.get("username", ""))
            trusted_path = cfg.get("trusted_executable_path", "")
        except Exception as exc:
            config_state = "invalid (%s)" % type(exc).__name__
            enabled = None
            username = ""
            trusted_path = ""
            cfg = {}
        home = os.path.normcase(os.path.abspath(os.path.expanduser("~")))
        log_text = self.log.get("1.0", "end-1c")
        secrets = [username, self.var_pass.get()]
        secrets.extend(cfg.get(key, "") for key in ("password", "password_b64", "password_dpapi"))
        try:
            secrets.append(get_password(cfg))
        except (ValueError, TypeError):
            pass
        for secret in sorted((str(value) for value in secrets if value), key=len, reverse=True):
            log_text = log_text.replace(secret, "<redacted>")
        if home and home != os.path.normcase(os.path.abspath(os.sep)):
            log_text = re.sub(re.escape(home), "%USERPROFILE%", log_text, flags=re.I)
        log_text = re.sub(
            r'''(?i)(password(?:_b64|_dpapi)?["']?\s*[=:]\s*["']?)[^\s,;"']+''',
            r"\1<redacted>", log_text)
        log_text = re.sub(r'''(?i)(?:[a-z]:[\\/]|\\\\)[^\r\n"'<>|]*''',
                          "<local-path>", log_text)
        recent_logs = log_text.splitlines()[-250:]
        masked_account = ""
        if username:
            masked_account = username[:2] + "***" + username[-2:] if len(username) > 4 else "***"
        listener_pid = external_monitor_pid()
        return {
            "schema_version": 1,
            "application_version": APP_VERSION,
            "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "platform": {"system": sys.platform, "release": platform.release(),
                         "python": "%d.%d" % sys.version_info[:2]},
            "installation": {"version": APP_VERSION},
            "configuration": {"validity": config_state, "automatic_login_enabled": enabled,
                               "account": masked_account,
                               "trusted_client_bound": bool(trusted_path),
                               "trusted_client_name": os.path.basename(trusted_path) if trusted_path else ""},
            "listener": {"running": bool(listener_pid),
                         "pid": listener_pid if listener_pid else None},
            "startup_enabled": bool(autostart_enabled()),
            "recent_logs": recent_logs,
        }

    def export_diagnostic_report(self):
        path = filedialog.asksaveasfilename(
            parent=self.root, title="导出脱敏诊断报告", defaultextension=".json",
            initialfile="aTrust-diagnostics.json", filetypes=(("JSON 文件", "*.json"),))
        if not path:
            return
        try:
            report = self._build_diagnostic_report()
            with open(path, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(report, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            self.info("已导出脱敏诊断报告（含最近 250 行日志，不含凭据与完整本机路径）")
        except Exception as exc:
            messagebox.showerror("导出诊断报告失败", type(exc).__name__, parent=self.root)

    def test_page(self):
        self.run_diag("--test", "检测登录页")

    def run_doctor(self):
        self.run_diag("--doctor", "环境自检", timeout=180)

    def run_calibrate(self):
        self.info("提示：坐标校准时本界面会自动隐藏（避免挡住 aTrust 登录页、"
                  "或被误当成校准对象），结束后自动恢复，过程约需十几秒…")
        self.run_diag("--calibrate-preview", "坐标校准预览", timeout=300)

    def _queue_diag_output(self, lines):
        for line in lines:
            if line.startswith("ATRUST_CALIBRATION="):
                self.msg_queue.put(("calibration-preview", json.loads(line.split("=", 1)[1])))
            else:
                self.msg_queue.put(line)

    def _confirm_calibration_preview(self, preview):
        try:
            fresh = load_config()
            proposed = dict(fresh, coords=preview["coords"],
                            login_button_color=preview["login_button_color"])
            validate_config(proposed)
            details = "\n".join("%s: %s" % (key, value)
                                for key, value in proposed["coords"].items())
            if not messagebox.askyesno("确认校准结果", details + "\n\n保存这些坐标和按钮颜色吗？",
                                       parent=self.root):
                self.info("校准预览已取消，原配置保留。")
                return
            # Merge only calibration fields into the latest on-disk config.
            fresh = load_config()
            fresh.update(coords=proposed["coords"], login_button_color=proposed["login_button_color"])
            self.cfg = write_config(CONFIG_PATH, fresh)
            self.info("校准坐标已确认并保存。")
        except (KeyError, TypeError, ValueError, OSError) as exc:
            messagebox.showerror("校准结果未保存", type(exc).__name__, parent=self.root)

    def run_diag(self, arg, title, timeout=180):
        """图形化运行主程序的诊断模式，输出统一显示到日志框。
        打包版：空句柄启动（输出进 atrust.log），取日志增量显示；
        源码版：管道直读（PYTHONIOENCODING=utf-8）。
        执行期间自动隐藏本界面：校准/检测要截图、取色、模拟点击，
        界面挡在 aTrust 前面既遮挡登录页，又可能被误当成操作对象
        （09-09 用户实测：校准量到了本界面自己的按钮）。"""
        if self._diag_running:
            self.info("已有诊断任务正在运行，请等待其完成")
            return
        if not self.save(quiet=True):
            return
        self._diag_running = True
        self._show_page("activity")
        self._calibration_preview = None
        self._diag_cancel.clear()
        for button in (self.btn_test, self.btn_doctor, self.btn_calibrate):
            button.configure(state="disabled")
        self.btn_cancel_diag.configure(state="normal", text="取消任务")
        self.btn_cancel_diag.grid(row=0, column=2, sticky="w", padx=(12, 0))
        # Minimize rather than withdraw so users can restore the window from
        # the taskbar and cancel a long-running calibration or doctor task.
        self.root.iconify()

        def run():
            try:
                cmd, err = monitor_command([arg])
                if not cmd:
                    self.msg_queue.put(err)
                    return
                self.msg_queue.put("--- %s ---" % title)
                if FROZEN:
                    try:
                        before = os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0
                    except Exception:
                        before = 0
                    proc = spawn_noconsole(cmd, cwd=SCRIPT_DIR)
                    self._set_diag_process(proc)
                    state, _output = self._wait_diag_process(proc, timeout)
                    if state != "finished":
                        self.msg_queue.put("诊断任务已取消" if state == "cancelled" else
                                           "诊断任务超过 %d 秒，已终止子进程" % timeout)
                    else:
                        self.msg_queue.put("--- %s 结束（退出码 %s）---" %
                                           (title, proc.returncode))
                    try:
                        size = os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0
                        if state == "finished" and size > before:
                            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                                f.seek(before)
                                self._queue_diag_output(f.read().splitlines())
                        elif state == "finished":
                            self.msg_queue.put("（日志无新增内容）")
                    except Exception as e:
                        self.msg_queue.put("读取日志失败: %s" % e)
                else:
                    proc = subprocess.Popen(
                        cmd,
                        cwd=SCRIPT_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                        encoding="utf-8", errors="replace",
                        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                        creationflags=NO_WINDOW)
                    self._set_diag_process(proc)
                    state, output = self._wait_diag_process(proc, timeout, capture=True)
                    self._queue_diag_output(output.splitlines())
                    if state != "finished":
                        self.msg_queue.put("诊断任务已取消" if state == "cancelled" else
                                           "诊断任务超过 %d 秒，已终止子进程" % timeout)
                    else:
                        self.msg_queue.put("--- %s 结束（退出码 %s）---" %
                                           (title, proc.returncode))
            except Exception as e:
                self.msg_queue.put("执行失败: %s" % e)
            finally:
                self._set_diag_process(None)
                # The worker is the only producer of the completion marker.
                self.msg_queue.put(_DIAG_DONE)

        threading.Thread(target=run, daemon=True).start()

    def _set_diag_process(self, proc):
        with self._diag_lock:
            self._diag_proc = proc

    def _stop_diag_process(self, proc):
        if proc.poll() is not None:
            return
        if FROZEN:
            try:
                stop_descendant_processes(proc.pid, MAIN_EXE)
            except OSError as exc:
                self.msg_queue.put("诊断子进程身份核验/清理失败（%s）" % type(exc).__name__)
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.msg_queue.put("子进程未能在强制结束后退出，请检查任务进程")

    def _wait_diag_process(self, proc, timeout, capture=False):
        deadline = time.monotonic() + max(0, timeout)
        state = "finished"
        while proc.poll() is None:
            if self._diag_cancel.is_set():
                state = "cancelled"
                break
            if time.monotonic() >= deadline:
                state = "timeout"
                break
            if capture:
                try:
                    proc.communicate(timeout=min(0.1, max(0.01, deadline - time.monotonic())))
                except subprocess.TimeoutExpired:
                    pass
            else:
                time.sleep(0.1)
        if state != "finished":
            self._stop_diag_process(proc)
        output = ""
        if capture:
            try:
                output = proc.communicate(timeout=2)[0] or ""
            except subprocess.TimeoutExpired:
                self._stop_diag_process(proc)
                try:
                    output = proc.communicate(timeout=2)[0] or ""
                except subprocess.TimeoutExpired:
                    output = ""
        return state, output

    def cancel_diag(self):
        if not self._diag_running:
            return
        self._diag_cancel.set()
        self.btn_cancel_diag.configure(state="disabled", text="正在取消…")
        self.info("正在结束诊断子进程…")

    def _after_diag(self):
        """诊断/校准子进程结束：恢复界面 + 从磁盘刷新坐标输入框。
        坐标是外部工具（--calibrate）唯一会改写的字段，必须回读，
        否则下次保存会把界面里的旧坐标写回去覆盖校准结果。"""
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass
        self._diag_running = False
        preview = getattr(self, "_calibration_preview", None)
        self._calibration_preview = None
        if preview is not None and not self._diag_cancel.is_set():
            self._confirm_calibration_preview(preview)
        self.btn_cancel_diag.grid_forget()
        self.btn_cancel_diag.configure(state="normal", text="取消任务")
        for button in (self.btn_test, self.btn_doctor, self.btn_calibrate):
            button.configure(state="normal")
        try:
            fresh = load_config()
            saved = list(self._saved_form_values)
            for key, variable in self.coord_vars.items():
                value = ", ".join(str(x) for x in fresh["coords"].get(key, [0, 0]))
                index = self._form_vars.index(variable)
                if variable.get() == saved[index]:
                    variable.set(value)
                    saved[index] = value
                self._coord_snapshot[key] = value
            value = ", ".join(str(x) for x in fresh["coords"].get("design_size", [1382, 854]))
            index = self._form_vars.index(self.var_design)
            if self.var_design.get() == saved[index]:
                self.var_design.set(value)
                saved[index] = value
            self._coord_snapshot["design_size"] = value
            self._saved_form_values = tuple(saved)
            self._on_form_change()
            self.info("坐标输入框已按配置文件当前值刷新")
        except Exception:
            pass
        if self._close_after_diag:
            self._close_after_diag = False
            self.on_close()

    def toggle_autostart(self):
        enable = bool(self.var_autostart.get())
        try:
            ok, msg = set_autostart(enable)
        except Exception as e:
            ok, msg = False, str(e)
        if ok:
            self.info("已%s开机自动启动监听（无窗口，登录页出现时自动登录）。"
                      % ("开启" if enable else "关闭"))
            if enable and msg:
                self.info("启动项：%s" % msg)
        else:
            self.var_autostart.set(not enable)
            self.info("设置开机自启失败：%s" % msg)

    def open_log(self):
        if os.path.exists(LOG_FILE):
            os.startfile(LOG_FILE)   # 系统默认编辑器打开
        else:
            self.info("日志文件尚不存在（监听启动后才会生成）：%s" % LOG_FILE)

    def open_dir(self):
        os.startfile(SCRIPT_DIR)

    def open_probe(self):
        """倒计时取点，按当前基准尺寸记录客户区坐标。"""
        existing = getattr(self, "_probe_window", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        win = ctk.CTkToplevel(self.root)
        self._probe_window = win
        def cancel_callbacks(event):
            if event.widget is win:
                for name in ("_probe_tick", "_probe_capture", "_probe_icon"):
                    identifier = getattr(win, name, None)
                    if identifier:
                        win.after_cancel(identifier)
        win.bind("<Destroy>", cancel_callbacks, add="+")
        win.title("坐标探针")
        icon = _window_icon_path()
        if icon:
            win._probe_icon = win.after(250, lambda: win.iconbitmap(icon) if win.winfo_exists() else None)
        win.resizable(False, False)
        win.configure(fg_color=C_BG)
        win.attributes("-topmost", True)
        win.grid_columnconfigure(0, weight=1)

        var_pos = tk.StringVar(value="移动鼠标到目标位置")
        ctk.CTkLabel(win, textvariable=var_pos, font=self.font_mono,
                     text_color=C_TEXT).grid(row=0, column=0, columnspan=2,
                                             padx=18, pady=(16, 4))
        var_px = tk.StringVar(value="")
        ctk.CTkLabel(win, textvariable=var_px, font=self.font_mono,
                     text_color=C_SUB).grid(row=1, column=0, columnspan=2, pady=(0, 8))

        row = ctk.CTkFrame(win, fg_color="transparent")
        row.grid(row=2, column=0, columnspan=2, pady=4)
        ctk.CTkLabel(row, text="记录到", font=self.font_body,
                     text_color=C_TEXT).pack(side="left", padx=(0, 8))
        var_target = tk.StringVar(value="username")
        ctk.CTkOptionMenu(row, variable=var_target, width=150, height=28,
                          font=self.font_body, values=["username", "password",
                                                       "checkbox", "login_button"],
                          fg_color=C_GRAY_BTN, text_color=C_TEXT,
                          button_color=C_GRAY_BTN_HOVER,
                          button_hover_color=C_PRIMARY).pack(side="left")

        status = tk.StringVar(master=win, value="点击后有 3 秒时间，将鼠标移到 aTrust 目标控件。")
        button = ctk.CTkButton(win, text="3 秒后记录", width=150, height=34, font=self.font_body,
                              fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
                              command=lambda: self._probe_record(var_target.get(), win, button, status))
        button.grid(row=3, column=0, columnspan=2, pady=(10, 4))
        ctk.CTkLabel(win, textvariable=status, wraplength=380, justify="left",
                     font=self.font_small, text_color=C_SUB).grid(
            row=4, column=0, columnspan=2, pady=(2, 16))

        def tick():
            if not win.winfo_exists():
                return
            try:
                x, y = cursor_pos()
                var_pos.set("鼠标: (%d, %d)" % (x, y))
                var_px.set("像素: %s" % (pixel_at(x, y),))
            except Exception:
                pass
            win._probe_tick = win.after(120, tick)

        tick()

    def _probe_record(self, target, win, button, status, remaining=3):
        if not win.winfo_exists():
            return
        if remaining:
            button.configure(state="disabled", text="%d 秒后记录…" % remaining)
            status.set("请将鼠标移到 aTrust 目标控件，保持不动。")
            win._probe_capture = win.after(
                1000, lambda: self._probe_record(target, win, button, status, remaining - 1))
            return
        try:
            design = self._parse_pair(self.var_design.get(), "基准尺寸")
            x, y = probe_design_point(self.cfg, cursor_pos(), design)
            self.coord_vars[target].set("%d, %d" % (x, y))
            status.set("已记录窗口内坐标 (%d, %d)，请保存配置。" % (x, y))
            self.info("已记录 %s = (%d, %d)，记得点「保存配置」" % (target, x, y))
        except (ValueError, OSError) as exc:
            status.set("记录失败：%s" % exc)
        finally:
            button.configure(state="normal", text="3 秒后记录")

    def info(self, msg):
        at_bottom = self.log.yview()[1] >= 0.99
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        # 仅限制界面缓存，磁盘日志保留完整记录。
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > 1001:
            self.log.delete("1.0", "%d.0" % (line_count - 1000))
        if at_bottom:
            self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def on_close(self):
        self._hide_log_menu()
        if self._diag_running:
            self._close_after_diag = True
            self.cancel_diag()
            self.info("诊断任务结束后将关闭配置窗口")
            return
        if self._dirty:
            answer = messagebox.askyesnocancel(
                "保存修改", "配置有未保存的修改，是否保存后关闭？", parent=self.root)
            if answer is None or (answer and not self.save()):
                return
        # v1.1.2 起：关窗 ≠ 停止。监听是独立的后台（无窗口）进程，关闭本界面后
        # 继续守着；下次打开会自动识别并显示其状态。停止请点「停止监听」。
        if FROZEN:
            # 冻结版（PyInstaller onefile + CustomTkinter）实测（py-spy 栈实证）：
            # 无论 destroy() 还是 os._exit(0)，进程都会走 RtlExitUserProcess →
            # LdrShutdownProcess 逐个通知已加载 DLL 分离，而第三方 DLL（本机为
            # 搜狗输入法 SogouPY.ime，界面有输入框即会被加载）在分离阶段做
            # 文件/COM/RPC 清理，永久阻塞在 ALPC 调用上 —— 进程变成"隐形僵尸"
            # （窗口已隐藏、CPU 为 0、永不退出）。因此用 TerminateProcess 直接
            # 终止自身：跳过所有 DLL 分离通知。注意必须用 OpenProcess 拿"真实
            # 句柄"——GetCurrentProcess() 的伪句柄(-1)经 ctypes 32 位传参会变成
            # 无效句柄 0x00000000FFFFFFFF（x64 坑），静默返回失败。若终止仍失败
            # 则派生外部 taskkill 兜底（实测 0.8 秒内生效）。本界面没有未保存
            # 状态（配置随保存按钮实时落盘），pid 文件在下面先行删除，硬退无副作用。
            try:
                self.root.withdraw()
            except Exception:
                pass
            remove_pid()
            _k32 = ctypes.windll.kernel32
            _k32.OpenProcess.restype = ctypes.c_void_p
            _k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            _h = _k32.OpenProcess(0x0001, False, _k32.GetCurrentProcessId())  # PROCESS_TERMINATE
            if _h and _k32.TerminateProcess(_h, 0):
                pass  # 进程到此为止
            else:  # 兜底：外部强杀（独立进程，不受本进程状态影响）
                subprocess.Popen(["taskkill", "/F", "/PID", str(os.getpid())],
                                 creationflags=0x08000000)  # CREATE_NO_WINDOW
            os._exit(0)  # 理论到不了的兜底
        self.root.destroy()


def main():
    prepare_process("app", manage_dpi=False)
    write_pid()
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    root = ctk.CTk()
    icon = _window_icon_path()
    if icon:
        try:
            root.iconbitmap(icon)
        except Exception:
            pass
    try:
        app = App(root)
    except (ConfigError, CredentialError, OSError) as exc:
        messagebox.showerror("配置读取失败", "%s\n原配置文件已保留，请先修复再打开。" % exc)
        root.destroy()
        return
    # CTk geometry/minsize 使用逻辑像素，屏幕尺寸来自 Tk 的物理像素。
    # 换算后再封顶，避免 125%/150% 缩放时窗口和操作按钮落到屏幕外。
    root.update_idletasks()
    scale = ctk.ScalingTracker.get_window_scaling(root)
    available_w = max(1, int((root.winfo_screenwidth() - 48) / scale))
    available_h = max(1, int((root.winfo_screenheight() - 96) / scale))
    root.minsize(min(760, available_w), min(540, available_h))
    w = min(840, available_w)
    h = min(620, available_h)
    root.geometry("%dx%d" % (w, h))
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
