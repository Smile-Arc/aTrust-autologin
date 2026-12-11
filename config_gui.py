# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手 - 图形配置界面（v1.2.0，CustomTkinter 重制版）
=================================================================
不用手改 JSON：在这里填账号密码、一键启停监听、检测登录页、校准点击坐标，
还可配置「开机满多少秒后开始监听」（仅开机自启时生效）。

用法：
  python config_gui.py
  双击 config_gui.exe（打包版）
"""

import atexit
import ctypes
import ctypes.wintypes as wt
import os
import shutil
import subprocess
import sys
import threading
import queue
import winreg

import tkinter as tk
from tkinter import messagebox

import customtkinter as ctk

from config_store import (ConfigError, CredentialError, get_password, read_config,
                          save_config as write_config, set_password)
from process_control import stop_processes_in_directory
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
APP_VERSION = "1.2.0"

# ---------------- 全机查找监听实例（跨目录兜底） ----------------
# 互斥量全机唯一，但 pid 文件只在各自 exe 目录：安装版与便携版并存时，
# GUI 必须能按进程名找到「别的目录」的监听，否则会出现
# 「启动说已在运行、停止说没在运行」的自相矛盾。

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
# 显式 restype：失败返回 None（默认 c_int 会把失败句柄 -1 误当有效值）
_KERNEL32.CreateToolhelp32Snapshot.restype = wt.HANDLE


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


def _process_image_path(pid):
    h = _KERNEL32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf = ctypes.create_unicode_buffer(1024)
    size = wt.DWORD(1024)
    val = ""
    if _KERNEL32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
        val = buf.value
    _KERNEL32.CloseHandle(h)
    return val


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
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE_NAME)
            except OSError:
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
    """窗口图标：打包版从 _MEIPASS/assets 取（构建时 --add-binary 注入）；
    源码模式依次找本目录与 build/。找不到返回 None（用默认图标）。"""
    if FROZEN:
        p = os.path.join(getattr(sys, "_MEIPASS", ""), "assets", "app_icon.ico")
        return p if os.path.exists(p) else None
    for cand in (
        os.path.join(SCRIPT_DIR, "app_icon.ico"),
        os.path.join(os.path.dirname(SCRIPT_DIR), "build", "app_icon.ico"),
    ):
        if os.path.exists(cand):
            return cand
    return None


def _fmt_seconds(v):
    """把秒数格式化成输入框友好的字符串：整数不带小数点"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "0"
    return str(int(f)) if f == int(f) else ("%g" % f)

# ---------------- 配色（浅色主题） ----------------
C_BG = "#EEF1F6"          # 窗口底
C_CARD = "#FFFFFF"        # 卡片底
C_PRIMARY = "#2563EB"     # 主色（蓝）
C_PRIMARY_HOVER = "#1D4ED8"
C_PRIMARY_SOFT = "#EFF4FF"
C_DANGER = "#DC2626"
C_DANGER_HOVER = "#B91C1C"
C_SUCCESS = "#15803D"
C_WARNING = "#92400E"
C_GRAY_BTN = "#F1F5F9"
C_GRAY_BTN_HOVER = "#E2E8F0"

# 诊断/校准子进程结束的哨兵（走 msg_queue 通知主线程恢复界面 + 回读坐标）
_DIAG_DONE = object()
C_TEXT = "#1F2329"
C_SUB = "#6B7280"
C_HINT = "#64748B"


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.proc = None
        self.msg_queue = queue.Queue()
        self._diag_running = False
        self._dirty = False

        root.title("aTrust 自动登录助手 v%s" % APP_VERSION)
        root.configure(fg_color=C_BG)
        root.minsize(720, 520)
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(1, weight=1)
        # 高 DPI 下 CTk 控件较大，内容总高可能超过屏幕：全部放进滚动容器，
        # 小屏（1080p + 125% 缩放）也能完整操作
        self.body = ctk.CTkScrollableFrame(root, fg_color=C_BG, corner_radius=0)
        self.body.grid(row=1, column=0, sticky="nsew")
        self.body.grid_columnconfigure(0, weight=1)

        self.font_title = ctk.CTkFont(family="Microsoft YaHei UI", size=19, weight="bold")
        self.font_h = ctk.CTkFont(family="Microsoft YaHei UI", size=13, weight="bold")
        self.font_body = ctk.CTkFont(family="Microsoft YaHei UI", size=13)
        self.font_small = ctk.CTkFont(family="Microsoft YaHei UI", size=12)
        self.font_mono = ctk.CTkFont(family="Consolas", size=12)

        self._build_header()
        self._build_cred_card()
        self._build_run_card()
        self._build_coord_card()
        self._build_log_card()
        self._build_actions()
        self._form_vars = [self.var_user, self.var_pass, self.var_enabled,
                           self.var_delay, *self.coord_vars.values(), self.var_design]
        self._saved_form_values = self._form_values()
        for variable in self._form_vars:
            variable.trace_add("write", self._on_form_change)
        root.bind("<Control-s>", self._save_shortcut)

        root.after(150, self._drain_queue)

    # ---------------- 界面 ----------------
    def _card(self, row, title):
        """白底圆角卡片 + 蓝色小节标题，返回卡片容器"""
        f = ctk.CTkFrame(self.body, fg_color=C_CARD, corner_radius=12)
        f.grid(row=row, column=0, sticky="ew", padx=16, pady=(8, 0))
        f.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(f, text=title, font=self.font_h, text_color=C_PRIMARY).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=16, pady=(10, 2))
        return f

    def _build_header(self):
        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=24, pady=(20, 10))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="aTrust 自动登录助手", font=self.font_title,
                     text_color=C_TEXT).grid(row=0, column=0, sticky="w")
        self.status_badge = ctk.CTkLabel(
            head, text="未运行", font=self.font_small, width=90, height=28,
            fg_color=C_GRAY_BTN_HOVER, text_color=C_SUB, corner_radius=14)
        self.status_badge.grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.var_status = tk.StringVar(value="填写账号和密码，保存后启动监听。")
        ctk.CTkLabel(head, textvariable=self.var_status, font=self.font_small,
                     text_color=C_SUB, wraplength=560, justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

    def _build_cred_card(self):
        f = self._card(0, "账号配置")

        ctk.CTkLabel(f, text="账号", font=self.font_body, text_color=C_TEXT).grid(
            row=1, column=0, sticky="e", padx=(16, 10), pady=4)
        self.var_user = tk.StringVar(value=self.cfg.get("username", ""))
        self.entry_user = ctk.CTkEntry(
            f, textvariable=self.var_user, height=36, font=self.font_body)
        self.entry_user.grid(row=1, column=1, columnspan=2, sticky="ew",
                             padx=(0, 16), pady=(6, 4))

        ctk.CTkLabel(f, text="密码", font=self.font_body, text_color=C_TEXT).grid(
            row=2, column=0, sticky="e", padx=(16, 10), pady=4)
        self._password_unavailable = False
        try:
            password = decode_password(self.cfg)
        except CredentialError as exc:
            password = ""
            self._password_unavailable = True
            messagebox.showwarning("请重新设置密码", str(exc))
        self.var_pass = tk.StringVar(value=password)
        self.entry_pass = ctk.CTkEntry(f, textvariable=self.var_pass, width=260,
                                       height=36, font=self.font_body, show="•")
        self.entry_pass.grid(row=2, column=1, sticky="ew", pady=4)
        self.btn_pass_toggle = ctk.CTkButton(
            f, text="显示", width=64, height=36, font=self.font_small,
            fg_color=C_GRAY_BTN, text_color=C_TEXT,
            hover_color=C_GRAY_BTN_HOVER, command=self._toggle_pass)
        self.btn_pass_toggle.grid(row=2, column=2, sticky="w", padx=(8, 16))

        ctk.CTkLabel(f, text="密码加密保存在本机，仅当前 Windows 账号可读取。",
                     font=self.font_small, text_color=C_SUB, wraplength=440,
                     justify="left").grid(
            row=3, column=1, columnspan=2, sticky="w", padx=(0, 16), pady=(2, 14))

    def _build_run_card(self):
        f = self._card(1, "运行设置与工具")

        # 两个开关放同一 pack 行，避免 grid 列冲突互相叠盖
        sw = ctk.CTkFrame(f, fg_color="transparent")
        sw.grid(row=1, column=0, columnspan=3, sticky="w", padx=16, pady=(2, 0))
        self.var_enabled = tk.BooleanVar(value=bool(self.cfg.get("enabled", True)))
        ctk.CTkSwitch(sw, text="启用自动登录", variable=self.var_enabled,
                      onvalue=True, offvalue=False, font=self.font_body,
                      text_color=C_TEXT, progress_color=C_PRIMARY).pack(side="left")
        self.var_autostart = tk.BooleanVar(value=autostart_enabled())
        ctk.CTkSwitch(sw, text="开机启动监听", variable=self.var_autostart,
                      onvalue=True, offvalue=False, font=self.font_body,
                      text_color=C_TEXT, progress_color=C_PRIMARY,
                      command=self.toggle_autostart).pack(side="left", padx=(28, 0))

        # 开机延迟监听：以开机时刻为基准，开机满 N 秒后监听器才开始工作
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.grid(row=2, column=0, columnspan=3, sticky="w", padx=16, pady=(6, 0))
        ctk.CTkLabel(row, text="开机满", font=self.font_body, text_color=C_TEXT).pack(side="left")
        self.var_delay = tk.StringVar(value=_fmt_seconds(self.cfg.get("startup_delay", 0)))
        ctk.CTkEntry(row, textvariable=self.var_delay, width=64, height=28,
                     font=self.font_body, justify="center").pack(side="left", padx=6)
        ctk.CTkLabel(row, text="秒后开始监听（仅开机自启生效）", font=self.font_body,
                     text_color=C_TEXT).pack(side="left")
        ctk.CTkLabel(f, text="建议 60~90 秒：开机后系统/驱动需要时间就绪；0 = 不等待",
                     font=self.font_small, text_color=C_HINT).grid(
            row=3, column=0, columnspan=3, sticky="w", padx=16, pady=(2, 0))

        btns = ctk.CTkFrame(f, fg_color="transparent")
        btns.grid(row=4, column=0, columnspan=3, sticky="ew", padx=16, pady=(12, 0))
        for column in range(3):
            btns.grid_columnconfigure(column, weight=1, uniform="tools")
        self.btn_test = ctk.CTkButton(
            btns, text="检测登录页", width=100, height=32, font=self.font_body,
            fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
            command=self.test_page)
        self.btn_test.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=(0, 8))
        self.btn_doctor = ctk.CTkButton(
            btns, text="环境自检", width=92, height=32, font=self.font_body,
            fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
            command=self.run_doctor)
        self.btn_doctor.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(0, 8))
        self.btn_calibrate = ctk.CTkButton(
            btns, text="坐标校准", width=92, height=32, font=self.font_body,
            fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
            command=self.run_calibrate)
        self.btn_calibrate.grid(row=0, column=2, sticky="ew", pady=(0, 8))
        ctk.CTkButton(btns, text="坐标探针", width=92, height=32, font=self.font_body,
                      fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
                      command=self.open_probe).grid(row=1, column=0, sticky="ew", padx=(0, 8))
        ctk.CTkButton(btns, text="打开日志文件", width=92, height=32, font=self.font_body,
                      fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
                      command=self.open_log).grid(row=1, column=1, sticky="ew", padx=(0, 8))
        ctk.CTkButton(btns, text="打开程序目录", width=110, height=32, font=self.font_body,
                      fg_color=C_GRAY_BTN, text_color=C_TEXT, hover_color=C_GRAY_BTN_HOVER,
                      command=self.open_dir).grid(row=1, column=2, sticky="ew")

        ctk.CTkLabel(f, text="关闭窗口后监听继续运行，需要停止时点击「停止监听」。",
                     font=self.font_small, text_color=C_HINT, wraplength=480,
                     justify="left").grid(
            row=6, column=0, columnspan=3, sticky="w", padx=16, pady=(8, 12))

        # 启动时检测：是否已有后台（无窗口）监听在运行
        self.root.after(400, self._check_external_monitor)

    def _check_external_monitor(self):
        """后台监听检测：双击 atrust_autologin.exe 或其它目录副本启动的
        实例都没有窗口，这里通过 pid 文件 + 全机按名查找识别并提示。"""
        pid, path = find_any_listener()
        if pid and not (self.proc and self.proc.poll() is None):
            src = self._foreign_source(path)
            self._set_listener_status(True, "后台监听运行中（PID %d）%s" % (pid, src))
            self.info("检测到已在后台运行的监听（pid %d）%s。" % (pid, src))
            self.info("提示：监听全机只能有一个实例；如需重启请先点「停止监听」。")

    def _foreign_source(self, path):
        """来自其它目录的实例，在消息里标出来源，便于发现两份程序并存"""
        if path and os.path.dirname(path).lower() != SCRIPT_DIR.lower():
            return "（来自 %s）" % os.path.dirname(path)
        return ""

    def _build_coord_card(self):
        card = self._card(2, "点击坐标")
        self.btn_coords = ctk.CTkButton(
            card, text="展开设置", width=90, height=28, font=self.font_small,
            fg_color=C_GRAY_BTN, hover_color=C_GRAY_BTN_HOVER,
            text_color=C_TEXT, command=self._toggle_coords)
        self.btn_coords.grid(row=0, column=2, sticky="e", padx=16, pady=10)
        self.coord_frame = ctk.CTkFrame(card, fg_color="transparent")
        f = self.coord_frame
        f.grid_columnconfigure(1, weight=1)
        f.grid_columnconfigure(3, weight=1)

        self.coord_vars = {}
        labels = [("username", "账号框"), ("password", "密码框"),
                  ("checkbox", "勾选框"), ("login_button", "登录按钮")]
        for i, (key, name) in enumerate(labels):
            r, col = 1 + i // 2, (i % 2) * 2
            ctk.CTkLabel(f, text=name, font=self.font_body, text_color=C_TEXT).grid(
                row=r, column=col, sticky="e", padx=(16, 8), pady=3)
            v = tk.StringVar(value=", ".join(
                str(x) for x in self.cfg["coords"].get(key, [0, 0])))
            ctk.CTkEntry(f, textvariable=v, width=96, height=28, font=self.font_mono,
                         justify="center").grid(row=r, column=col + 1, sticky="w", pady=3)
            self.coord_vars[key] = v

        ctk.CTkLabel(f, text="基准尺寸", font=self.font_body, text_color=C_TEXT).grid(
            row=3, column=0, sticky="e", padx=(16, 8), pady=(3, 12))
        self.var_design = tk.StringVar(value=", ".join(
            str(x) for x in self.cfg["coords"].get("design_size", [1382, 854])))
        ctk.CTkEntry(f, textvariable=self.var_design, width=96, height=28,
                     font=self.font_mono, justify="center").grid(
            row=3, column=1, sticky="w", pady=(3, 12))
        ctk.CTkLabel(f, text="（当前登录窗客户区宽高，「检测登录页」可看到）",
                     font=self.font_small, text_color=C_HINT).grid(
            row=4, column=0, columnspan=4, sticky="w", padx=16, pady=(0, 12))
        # 记录坐标输入框的初始值：save() 时只有用户真正改过的字段才写回，
        # 防止界面内存里的旧坐标覆盖 --calibrate 刚写进配置文件的新坐标
        #（09-09 用户实测：校准完点「启动监听」，校准结果被旧输入框覆盖）。
        self._refresh_coord_snapshot()

    def _refresh_coord_snapshot(self):
        self._coord_snapshot = {k: v.get().strip() for k, v in self.coord_vars.items()}
        self._coord_snapshot["design_size"] = self.var_design.get().strip()

    def _build_log_card(self):
        f = self._card(3, "运行日志")
        f.grid_configure(pady=(8, 16))
        ctk.CTkButton(f, text="清空显示", width=90, height=28, font=self.font_small,
                      fg_color=C_GRAY_BTN, text_color=C_TEXT,
                      hover_color=C_GRAY_BTN_HOVER, command=self._clear_log).grid(
            row=0, column=2, sticky="e", padx=16, pady=10)
        self.log = ctk.CTkTextbox(f, font=self.font_mono, wrap="word", height=170,
                                  fg_color="#F8FAFC", text_color=C_TEXT,
                                  border_width=1, border_color="#E2E8F0",
                                  corner_radius=8)
        self.log.grid(row=1, column=0, columnspan=3, sticky="ew", padx=16, pady=(4, 12))
        self.log.configure(state="disabled")

    def _build_actions(self):
        footer = ctk.CTkFrame(self.root, fg_color=C_CARD, corner_radius=0)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_columnconfigure(0, weight=1)
        self.var_save_status = tk.StringVar(value="配置已加载")
        self.save_status = ctk.CTkLabel(
            footer, textvariable=self.var_save_status, font=self.font_small, text_color=C_SUB)
        self.save_status.grid(row=0, column=0, sticky="w", padx=24, pady=(10, 0))
        actions = ctk.CTkFrame(footer, fg_color="transparent")
        actions.grid(row=1, column=0, sticky="ew", padx=24, pady=(4, 14))
        for column in range(3):
            actions.grid_columnconfigure(column, weight=1, uniform="actions")
        self.btn_save = ctk.CTkButton(
            actions, text="保存配置", height=38, font=self.font_body,
            fg_color=C_PRIMARY_SOFT, text_color=C_PRIMARY,
            hover_color="#DBEAFE", command=self.save)
        self.btn_save.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.btn_start = ctk.CTkButton(
            actions, text="启动监听", height=38, font=self.font_body,
            fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER, command=self.start)
        self.btn_start.grid(row=0, column=1, sticky="ew", padx=(0, 10))
        self.btn_stop = ctk.CTkButton(
            actions, text="停止监听", height=38, font=self.font_body,
            fg_color=C_GRAY_BTN, hover_color=C_DANGER_HOVER,
            command=self.stop, state="disabled")
        self.btn_stop.grid(row=0, column=2, sticky="ew")

    def _toggle_coords(self):
        if self.coord_frame.winfo_manager():
            self.coord_frame.grid_remove()
            self.btn_coords.configure(text="展开设置")
        else:
            self.coord_frame.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 4))
            self.btn_coords.configure(text="收起设置")

    def _form_values(self):
        return tuple(variable.get() for variable in self._form_vars)

    def _on_form_change(self, *_):
        self._dirty = self._form_values() != self._saved_form_values
        self.var_save_status.set("有未保存的修改" if self._dirty else "配置已加载")
        self.save_status.configure(text_color=C_WARNING if self._dirty else C_SUB)
        self.btn_save.configure(text="保存配置 *" if self._dirty else "保存配置")

    def _save_shortcut(self, _event):
        self.save()
        return "break"

    def _set_listener_status(self, running, detail=None, starting=False):
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled",
                                fg_color=C_DANGER if running else C_GRAY_BTN)
        self.status_badge.configure(
            text="正在启动" if starting else ("监听中" if running else "未运行"),
            text_color=C_PRIMARY if starting else (C_SUCCESS if running else C_SUB),
            fg_color=C_PRIMARY_SOFT if starting else ("#DCFCE7" if running else C_GRAY_BTN_HOVER))
        self.var_status.set(detail or ("关闭窗口后监听继续在后台运行。" if running else "监听已停止。"))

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

    def start(self):
        if self.proc and self.proc.poll() is None:
            self.info("监听已在运行中")
            return
        pid, path = find_any_listener()
        if pid:
            src = self._foreign_source(path)
            self._set_listener_status(True, "后台监听运行中（PID %d）%s" % (pid, src))
            self.info("后台监听已在运行（pid %d）%s，无需重复启动。" % (pid, src))
            self.info("监听全机只能有一个实例；要重启请先点「停止监听」。")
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
            self.proc.terminate()
            self.proc = None
            try:
                if os.path.exists(MONITOR_PID_FILE):
                    os.remove(MONITOR_PID_FILE)   # 清理陈旧 pid 文件，避免误报"后台监听运行中"
                remove_identity(MONITOR_PID_FILE, proc_pid)
            except Exception:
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
        try:
            self._log_pos = os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0
        except Exception:
            self._log_pos = 0
        self._tail_log()

    def _tail_log(self):
        try:
            alive = bool(self.proc and self.proc.poll() is None) or bool(external_monitor_pid())
            if os.path.exists(LOG_FILE):
                size = os.path.getsize(LOG_FILE)
                if size < self._log_pos:        # 日志被轮转/清空，从头读
                    self._log_pos = 0
                if size > self._log_pos:
                    with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                        f.seek(self._log_pos)
                        data = f.read()
                    self._log_pos = size
                    for line in data.splitlines():
                        self.msg_queue.put(line)
            if alive:
                self.root.after(800, self._tail_log)
        except Exception:
            pass

    def _drain_queue(self):
        try:
            # 每次最多处理 100 条，日志突增时仍让出事件循环处理用户操作。
            for _ in range(100):
                item = self.msg_queue.get_nowait()
                if item is _DIAG_DONE:      # 诊断/校准子进程结束 → 恢复界面
                    self._after_diag()
                else:
                    self.info(item)
        except queue.Empty:
            pass
        self.root.after(150, self._drain_queue)

    def test_page(self):
        self.run_diag("--test", "检测登录页")

    def run_doctor(self):
        self.run_diag("--doctor", "环境自检", timeout=180)

    def run_calibrate(self):
        self.info("提示：坐标校准时本界面会自动隐藏（避免挡住 aTrust 登录页、"
                  "或被误当成校准对象），结束后自动恢复，过程约需十几秒…")
        self.run_diag("--calibrate", "坐标校准", timeout=300)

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
        for button in (self.btn_test, self.btn_doctor, self.btn_calibrate):
            button.configure(state="disabled")
        self.root.withdraw()

        def run():
            cmd, err = monitor_command([arg])
            if not cmd:
                self.msg_queue.put(err)
                self.msg_queue.put(_DIAG_DONE)
                return
            self.msg_queue.put("--- %s ---" % title)
            try:
                if FROZEN:
                    try:
                        before = os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0
                    except Exception:
                        before = 0
                    try:
                        spawn_noconsole(cmd, cwd=SCRIPT_DIR).wait(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        self.msg_queue.put("（超过 %d 秒未结束，已放弃等待；完整输出见 atrust.log）" % timeout)
                        self.msg_queue.put(_DIAG_DONE)
                        return
                    try:
                        size = os.path.getsize(LOG_FILE) if os.path.exists(LOG_FILE) else 0
                        if size > before:
                            with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
                                f.seek(before)
                                for line in f.read().splitlines():
                                    self.msg_queue.put(line)
                        else:
                            self.msg_queue.put("（日志无新增内容）")
                    except Exception as e:
                        self.msg_queue.put("读取日志失败: %s" % e)
                else:
                    out = subprocess.run(
                        cmd,
                        cwd=SCRIPT_DIR, capture_output=True, text=True,
                        encoding="utf-8", errors="replace",
                        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                        creationflags=NO_WINDOW, timeout=timeout)
                    for line in (out.stdout or "").splitlines():
                        self.msg_queue.put(line)
                    if out.returncode != 0 and out.stderr:
                        self.msg_queue.put(out.stderr)
                self.msg_queue.put("--- %s 结束 ---" % title)
            except Exception as e:
                self.msg_queue.put("执行失败: %s" % e)
            finally:
                self.msg_queue.put(_DIAG_DONE)

        threading.Thread(target=run, daemon=True).start()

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
        for button in (self.btn_test, self.btn_doctor, self.btn_calibrate):
            button.configure(state="normal")
        try:
            fresh = load_config()
            for key, var in self.coord_vars.items():
                var.set(", ".join(str(x) for x in fresh["coords"].get(key, [0, 0])))
            self.var_design.set(", ".join(
                str(x) for x in fresh["coords"].get("design_size", [1382, 854])))
            self._refresh_coord_snapshot()
            self._saved_form_values = self._form_values()
            self._on_form_change()
            self.info("坐标输入框已按配置文件当前值刷新")
        except Exception:
            pass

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
        """坐标探针：实时显示鼠标坐标与像素色，可记录到各输入框"""
        win = ctk.CTkToplevel(self.root)
        win.title("坐标探针")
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

        ctk.CTkButton(win, text="记录当前位置", width=130, height=32, font=self.font_body,
                      fg_color=C_PRIMARY, hover_color=C_PRIMARY_HOVER,
                      command=lambda: self._probe_record(var_target, win)).grid(
            row=3, column=0, columnspan=2, pady=(10, 4))
        ctk.CTkLabel(win, text="注意：这里记录的是屏幕坐标，需在同一窗口位置下使用",
                     font=self.font_small, text_color=C_HINT).grid(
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
            win.after(120, tick)

        tick()

    def _probe_record(self, var_target, win):
        x, y = cursor_pos()
        self.coord_vars[var_target.get()].set("%d, %d" % (x, y))
        self.info("已记录 %s = (%d, %d)，记得点「保存配置」" % (var_target.get(), x, y))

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
    root.minsize(min(720, available_w), min(520, available_h))
    w = min(860, available_w)
    h = min(850, available_h)
    root.geometry("%dx%d" % (w, h))
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
