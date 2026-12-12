# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手（事件驱动版）
===============================
通过 Windows WinEvent 钩子监听「窗口激活/显示」事件，
只在 aTrust 窗口成为活动窗口的那一瞬间触发自动登录，
其余时间线程完全挂起等待事件，CPU 占用接近 0%，不需要轮询。

用法：
  python atrust_autologin.py           启动监听
  python atrust_autologin.py --test    检测当前 aTrust 窗口状态（用于校准坐标/颜色）
  python atrust_autologin.py --selftest  资源安全自检（验证限流生效、量出开销）
  python atrust_autologin.py --encode 你的密码   生成 base64 密码
"""

import base64
import json
import os
import sys
import time
import atexit
import threading
import ctypes
import ctypes.wintypes as wt
import copy
import getpass
import subprocess

from config_store import (ConfigError, CredentialError, read_config, save_config,
                          get_password as _stored_password)
from listener_identity import write_identity, matches_identity, remove_identity
from app_metadata import APP_NAME, APP_VERSION, LEGACY_APP_NAMES

# 本文件【零第三方依赖】：不使用 pyautogui / pywin32 / pyperclip / Pillow，
# 所有功能都用 ctypes 直调 Windows API + 标准库实现。
# 目的：迁移到任何一台 Windows 机器时，只要有 Python 3.6+ 就能直接运行，
# 不需要 pip install，也不会受目标机器包版本冲突的影响。

# PyInstaller 打包（frozen）模式下 __file__ 指向临时解压目录，
# config.json / 日志必须放在 exe 同目录；源码模式放脚本同目录
if getattr(sys, "frozen", False):
    SCRIPT_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")
PID_FILE = os.path.join(SCRIPT_DIR, "atrust.pid")   # 供 clean.bat / --stop 精确结束进程
LOG_FILE = os.path.join(SCRIPT_DIR, "atrust.log")

# PyInstaller --noconsole（或 pythonw）运行时 sys.stdout 为 None：
# 把日志重定向到 exe 同目录的 atrust.log，双击后台运行也有迹可循。
# GUI / 管道模式下 stdout 是管道（非 None），日志照常回显，不受影响。
# 注意：必须在重定向前记录原始状态——之后 main() 的「是否双击启动」
# 判断（_doubleclick_feedback）靠它区分双击与脚本管道调用。
_STDOUT_WAS_NONE = sys.stdout is None and sys.stderr is None
if sys.stdout is None:
    try:
        sys.stdout = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
        sys.stderr = sys.stdout
    except Exception:
        pass

# 缓存 DLL 句柄：ctypes 每次访问 ctypes.windll.user32.GetPixel 都会重新解析
# 一次函数地址（实测单次约 1ms）。热路径上必须复用，否则事件一多就白白耗 CPU。
_USER32 = ctypes.WinDLL("user32", use_last_error=True)
_GDI32 = ctypes.WinDLL("gdi32", use_last_error=True)
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)


# ---------------- DPI 感知（跨设备兼容的关键） ----------------

def _set_dpi_aware():
    """让本进程感知 DPI 缩放。

    不做这一步，在 125% / 150% 缩放的屏幕上系统会给进程返回「虚拟化」坐标：
    GetCursorPos / GetClientRect 拿到的是缩放后的坐标，而 GetPixel、鼠标点击
    用的是物理像素，两者对不上会导致点击整体偏移。
    这是把工具搬到另一台缩放比例不同的电脑时最常见的失效原因，
    所以必须在取任何坐标之前就调用。
    """
    try:    # Windows 10 1703+：每显示器 DPI 感知（最准确）
        _USER32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return True
    except Exception:
        pass
    try:    # Windows 8.1+
        _SHCORE = ctypes.WinDLL("shcore", use_last_error=True)
        if _SHCORE.SetProcessDpiAwareness(2) == 0:
            return True
    except Exception:
        pass
    try:    # Windows Vista+ 兜底：系统级 DPI 感知
        return bool(_USER32.SetProcessDPIAware())
    except Exception:
        return False


DPI_AWARE = _set_dpi_aware()


# ---------------- 窗口 / 输入 / 剪贴板 / 截图 原生封装 ----------------

SM_CXSCREEN, SM_CYSCREEN = 0, 1
SW_RESTORE = 9
VK_CONTROL, VK_MENU = 0x11, 0x12
VK_A, VK_V = 0x41, 0x56
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0

# 64 位系统下句柄是 64 位，restype 和 argtypes 都必须显式声明。
# 只声明 restype 而不声明 argtypes 是最隐蔽的坑：拿到的是 64 位值，
# 传回去时 ctypes 却默认按 32 位 int 转换，地址一旦超过 2^31 就抛
# "int too long to convert"。症状是「在本机正常、换台机器就随机崩」。
_C_VOIDP = ctypes.c_void_p
_C_INT = ctypes.c_int
_UINT = wt.UINT

# 窗口属性类 API：hwnd 在 64 位下是句柄，必须按 HWND 传
_USER32.IsWindow.argtypes = [wt.HWND]
_USER32.IsWindow.restype = wt.BOOL
_USER32.IsWindowVisible.argtypes = [wt.HWND]
_USER32.IsWindowVisible.restype = wt.BOOL
_USER32.IsIconic.argtypes = [wt.HWND]
_USER32.IsIconic.restype = wt.BOOL
_USER32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, _C_INT]
_USER32.GetWindowTextW.restype = _C_INT
_USER32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, _C_INT]
_USER32.GetClassNameW.restype = _C_INT
_USER32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
_USER32.GetWindowThreadProcessId.restype = wt.DWORD
_USER32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
_USER32.GetClientRect.restype = wt.BOOL
_USER32.GetForegroundWindow.argtypes = []
_USER32.GetForegroundWindow.restype = wt.HWND
_USER32.SetForegroundWindow.argtypes = [wt.HWND]
_USER32.SetForegroundWindow.restype = wt.BOOL
_USER32.WindowFromPoint.argtypes = [wt.POINT]
_USER32.WindowFromPoint.restype = wt.HWND
_USER32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_USER32.GetAncestor.restype = wt.HWND
_KERNEL32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_KERNEL32.OpenProcess.restype = wt.HANDLE
_KERNEL32.CloseHandle.argtypes = [wt.HANDLE]
_KERNEL32.CloseHandle.restype = wt.BOOL
_KERNEL32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD,
                                              wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
_KERNEL32.QueryFullProcessImageNameW.restype = wt.BOOL
_KERNEL32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
_KERNEL32.TerminateProcess.restype = wt.BOOL
_KERNEL32.GetModuleFileNameW.argtypes = [wt.HMODULE, wt.LPWSTR, wt.DWORD]
_KERNEL32.GetModuleFileNameW.restype = wt.DWORD

_USER32.GetDC.restype = _C_VOIDP
_USER32.GetDC.argtypes = [wt.HWND]
_USER32.ReleaseDC.argtypes = [wt.HWND, _C_VOIDP]
_GDI32.CreateCompatibleDC.restype = _C_VOIDP
_GDI32.CreateCompatibleDC.argtypes = [_C_VOIDP]
_GDI32.CreateCompatibleBitmap.restype = _C_VOIDP
_GDI32.CreateCompatibleBitmap.argtypes = [_C_VOIDP, _C_INT, _C_INT]
_GDI32.SelectObject.restype = _C_VOIDP
_GDI32.SelectObject.argtypes = [_C_VOIDP, _C_VOIDP]
_GDI32.DeleteObject.argtypes = [_C_VOIDP]
_GDI32.DeleteDC.argtypes = [_C_VOIDP]
_GDI32.BitBlt.argtypes = [_C_VOIDP, _C_INT, _C_INT, _C_INT, _C_INT,
                          _C_VOIDP, _C_INT, _C_INT, wt.DWORD]
_GDI32.GetDIBits.argtypes = [_C_VOIDP, _C_VOIDP, _UINT, _UINT,
                             ctypes.c_void_p, ctypes.c_void_p, _UINT]
_GDI32.GetPixel.argtypes = [_C_VOIDP, _C_INT, _C_INT]

_USER32.GetClipboardData.restype = _C_VOIDP
_USER32.GetClipboardData.argtypes = [_UINT]
_USER32.SetClipboardData.argtypes = [_UINT, _C_VOIDP]
_KERNEL32.GlobalAlloc.restype = _C_VOIDP
_KERNEL32.GlobalAlloc.argtypes = [_UINT, ctypes.c_size_t]
_KERNEL32.GlobalFree.argtypes = [_C_VOIDP]
_KERNEL32.GlobalLock.restype = _C_VOIDP
_KERNEL32.GlobalLock.argtypes = [_C_VOIDP]
_KERNEL32.GlobalUnlock.argtypes = [_C_VOIDP]
_KERNEL32.GetLastError.restype = wt.DWORD

_WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
_enum_refs = []


def enum_windows(callback):
    """遍历所有顶层窗口；callback(hwnd) 返回 False 可提前停止"""
    def _cb(hwnd, _lparam):
        try:
            return bool(callback(hwnd))
        except Exception:
            return True

    proc = _WNDENUMPROC(_cb)
    _enum_refs.append(proc)      # 必须保持引用，回调被 GC 会直接崩溃
    if len(_enum_refs) > 64:
        del _enum_refs[:-8]
    _USER32.EnumWindows(proc, 0)


def window_text(hwnd):
    """取窗口标题（Unicode）"""
    n = _USER32.GetWindowTextLengthW(hwnd)
    if not n:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _USER32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def screen_size():
    return (_USER32.GetSystemMetrics(SM_CXSCREEN),
            _USER32.GetSystemMetrics(SM_CYSCREEN))


def cursor_pos():
    pt = wt.POINT()
    _USER32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def screen_pixel(x, y):
    """取屏幕绝对坐标处的像素颜色，返回 (r, g, b)；失败返回 None"""
    try:
        hdc = _USER32.GetDC(None)
        if not hdc:
            return None
        try:
            bgr = _GDI32.GetPixel(hdc, int(x), int(y))
        finally:
            _USER32.ReleaseDC(None, hdc)   # 必须释放，否则耗尽 DC 会让系统卡死
    except Exception:
        return None
    if bgr == 0xFFFFFFFF:                  # CLR_INVALID：坐标无效
        return None
    return (bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF)   # BGR -> RGB


def mouse_click(x, y):
    """在屏幕坐标 (x, y) 处点击一次左键"""
    if not _USER32.SetCursorPos(int(x), int(y)):
        return False
    time.sleep(0.02)
    # Use SendInput so a blocked/partial injection is observable by the caller.
    items = (INPUT * 2)()
    items[0].type = INPUT_MOUSE
    items[0].mi.dwFlags = MOUSEEVENTF_LEFTDOWN
    items[1].type = INPUT_MOUSE
    items[1].mi.dwFlags = MOUSEEVENTF_LEFTUP
    return _send_input(items)


def send_keys(*vks):
    """按下并释放一组虚拟键码，如 send_keys(VK_CONTROL, VK_A) = Ctrl+A"""
    items = (INPUT * (len(vks) * 2))()
    for i, vk in enumerate(vks):
        items[i].type = INPUT_KEYBOARD
        items[i].ki.wVk = int(vk)
    for i, vk in enumerate(reversed(vks), len(vks)):
        items[i].type = INPUT_KEYBOARD
        items[i].ki.wVk = int(vk)
        items[i].ki.dwFlags = KEYEVENTF_KEYUP
    return _send_input(items)


# SendInput 用的结构体。凭据始终直接按 Unicode 逐字符输入，避免进入剪贴板
# 历史或同步服务；代理对和特殊符号也会按完整 UTF-16 码元发送。
INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_UNICODE = 0x0004


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


_USER32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
_USER32.SendInput.restype = wt.UINT


def _send_input(items):
    """部分注入或 UIPI 拒绝均算失败，调用方不得继续提交错误凭据。"""
    return _USER32.SendInput(len(items), items, ctypes.sizeof(INPUT)) == len(items)


def type_unicode(text):
    """直接注入 UTF-16 码元；凭据不经过剪贴板历史或云同步。"""
    try:
        encoded = text.encode("utf-16-le")
        units = [int.from_bytes(encoded[i:i + 2], "little")
                 for i in range(0, len(encoded), 2)]
        n = len(units) * 2
        if n == 0:
            return True
        items = (INPUT * n)()
        for i, code in enumerate(units):
            items[i * 2].type = INPUT_KEYBOARD
            items[i * 2].ki.wScan = code
            items[i * 2].ki.dwFlags = KEYEVENTF_UNICODE
            items[i * 2 + 1].type = INPUT_KEYBOARD
            items[i * 2 + 1].ki.wScan = code
            items[i * 2 + 1].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP
        return _send_input(items)
    except Exception:
        return False


def _read_clipboard_text():
    """读取剪贴板文本。调用前必须已 OpenClipboard。"""
    h = _USER32.GetClipboardData(CF_UNICODETEXT)
    if not h:
        return ""
    p = _KERNEL32.GlobalLock(h)
    if not p:
        return ""
    try:
        return ctypes.wstring_at(p)
    finally:
        _KERNEL32.GlobalUnlock(h)


def clipboard_get():
    """读取剪贴板文本；失败返回空串"""
    try:
        if not _USER32.OpenClipboard(None):
            return ""
        try:
            return _read_clipboard_text()
        finally:
            _USER32.CloseClipboard()
    except Exception:
        return ""


def clipboard_set(text):
    """写入剪贴板（CF_UNICODETEXT），并在同一次会话内读回校验。

    为什么要校验：某些环境（远程桌面会话、剪贴板监控/同步软件、无消息泵的
    控制台会话）会出现「SetClipboardData 返回成功，但 CloseClipboard 之后数据
    就没了」的情况。若不校验就直接 Ctrl+V，粘贴出来的会是旧内容甚至空——
    密码填错比不填更糟。提前校验失败可以立刻回退到逐字符输入。
    """
    try:
        if not _USER32.OpenClipboard(None):
            return False
        try:
            _USER32.EmptyClipboard()
            data = (text or "").encode("utf-16-le") + b"\x00\x00"
            h = _KERNEL32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return False
            p = _KERNEL32.GlobalLock(h)
            if not p:
                _KERNEL32.GlobalFree(h)
                return False
            ctypes.memmove(p, data, len(data))
            _KERNEL32.GlobalUnlock(h)
            if not _USER32.SetClipboardData(CF_UNICODETEXT, h):
                _KERNEL32.GlobalFree(h)   # 失败才需自己释放；成功则归系统所有
                return False
            return _read_clipboard_text() == (text or "")
        finally:
            _USER32.CloseClipboard()
    except Exception:
        return False


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long), ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class Bitmap(object):
    """轻量位图容器（32bpp BGRA），用来替代 PIL.Image，避免依赖 Pillow。

    get/set 使用的 (x, y) 是自上而下的屏幕风格坐标，内部已处理 DIB 行序。
    """
    __slots__ = ("width", "height", "_buf")

    def __init__(self, width, height, buf=None):
        self.width = int(width)
        self.height = int(height)
        self._buf = buf if buf is not None else bytearray(self.width * self.height * 4)

    @property
    def size(self):
        return (self.width, self.height)

    def get(self, x, y):
        """取像素，返回 (r, g, b)；越界返回黑色"""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return (0, 0, 0)
        o = (int(y) * self.width + int(x)) * 4
        return (self._buf[o + 2], self._buf[o + 1], self._buf[o])

    def set(self, x, y, rgb):
        """写像素（仅当底层缓冲可写时，如 bytearray）"""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return
        o = (int(y) * self.width + int(x)) * 4
        self._buf[o] = rgb[2]
        self._buf[o + 1] = rgb[1]
        self._buf[o + 2] = rgb[0]


def grab_screen(x, y, w, h):
    """截取屏幕区域，返回 Bitmap；失败返回 None。

    每个 GDI 资源都在 finally 里成对释放 —— 每进程 GDI 对象上限 10000，
    泄漏会拖垮整个系统（这是之前排查蓝屏时重点关注过的点）。
    """
    if w <= 0 or h <= 0:
        return None
    hdc_screen = _USER32.GetDC(None)
    if not hdc_screen:
        return None
    hdc_mem = None
    bmp = None
    old = None
    try:
        hdc_mem = _GDI32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            return None
        bmp = _GDI32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not bmp:
            return None
        old = _GDI32.SelectObject(hdc_mem, bmp)
        if not _GDI32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY):
            return None
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(bi)
        bi.biWidth = w
        bi.biHeight = -h          # 负值 = 自上而下存储，省去翻转
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0      # BI_RGB
        buf = (ctypes.c_char * (w * h * 4))()
        if not _GDI32.GetDIBits(hdc_mem, bmp, 0, h, buf,
                                ctypes.byref(bi), DIB_RGB_COLORS):
            return None
        return Bitmap(w, h, bytes(buf))
    finally:
        if old and hdc_mem:
            _GDI32.SelectObject(hdc_mem, old)
        if bmp:
            _GDI32.DeleteObject(bmp)
        if hdc_mem:
            _GDI32.DeleteDC(hdc_mem)
        _USER32.ReleaseDC(None, hdc_screen)


def write_pid():
    """记录本进程 PID，clean.bat 靠它精确收尾"""
    try:
        with open(PID_FILE, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
        write_identity(PID_FILE, os.getpid())
        atexit.register(remove_pid)
    except OSError:
        log("监听进程身份记录写入失败，源码模式可能需要手动停止")


def remove_pid():
    try:
        if os.path.exists(PID_FILE):
            with open(PID_FILE, "r", encoding="utf-8") as f:
                if f.read().strip() == str(os.getpid()):
                    os.remove(PID_FILE)
                    remove_identity(PID_FILE, os.getpid())
    except Exception:
        pass

# ---------------- Win32 常量 ----------------
EVENT_SYSTEM_FOREGROUND = 0x0003   # 活动窗口切换（主要触发源）
EVENT_SYSTEM_DIALOGSTART = 0x0010  # 对话框弹出
EVENT_OBJECT_SHOW = 0x8002         # 窗口/控件显示
EVENT_OBJECT_NAMECHANGE = 0x800C   # 窗口标题变化（登录页 ↔ 主界面）

WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002

QS_ALLINPUT = 0x04FF
MWMO_INPUTAVAILABLE = 0x0004
PM_REMOVE = 0x0001
WAIT_TIMEOUT = 0x00000102

DEFAULT_CONFIG = {
    "username": "",
    # 新配置由 GUI/CLI 以当前 Windows 用户的 DPAPI 保存，旧字段只用于兼容读取。
    "password_dpapi": "",
    "password_b64": "",
    "password": "",
    "enabled": True,
    "trigger_delay": 0.8,        # 事件触发后延迟多久再操作（等窗口画完）
    "cooldown_after_login": 60,  # 点击登录后多少秒内不再重复操作
    "window_title_keyword": "aTrust",
    "trusted_executable_path": "",  # 可选：aTrust 本体的绝对路径
    # 不同版本的客户端使用 aTrust.exe 或 aTrustAgent.exe；空路径时仅允许这些名称。
    "trusted_executable_names": ["atrust.exe", "atrustagent.exe"],
    # 只处理不小于该尺寸的窗口：aTrust 的托盘小窗/提示条标题也叫 aTrust（实测约 237x39），
    # 加尺寸门槛可避免误判。真正的登录窗约 1081x666。
    "min_client_size": [550, 300],
    # 备用轮询：0 = 完全事件驱动；若担心漏事件可设 60（每 60 秒兜底扫一次）
    "fallback_scan_interval": 0,
    # 定位方式：true = 每次触发时先按按钮颜色搜索登录按钮实测位置，再按偏移量推算各控件
    # （窗口移动/缩放都不受影响）；false = 只用下面的固定坐标按比例缩放
    "auto_correct": True,
    # 坐标由截图连通域分析实测得出（基准窗口 1382x854，与实际登录窗一致）
    # 换分辨率/主题后用 --probe 重新量，改这里即可
    "coords": {
        "username": [1059, 295],
        "password": [1059, 385],
        "checkbox": [815, 466],
        "login_button": [1059, 533],
        "design_size": [1382, 854]
    },
    # 登录按钮实测像素色 (28,110,255)，用于判断当前是否停在登录页
    "login_button_color": [28, 110, 255],
    "color_tolerance": 40,
    "click_checkbox": False,     # 勾选框默认已被记住；若每次都不勾选，改为 true
    "verbose": True,             # 是否打印事件日志

    # ---- 资源保护 ----
    # aTrust 启动瞬间会一次性产生大量窗口事件。如果没有限流，每个事件都要跑一次
    # 「延时 + 截图 + 图像识别」，几十个事件就会把主线程阻塞近一分钟、并持续高频
    # 占用 GDI/GPU 资源，在双显卡笔记本上可能诱发显卡驱动超时(TDR)甚至蓝屏。
    # 下面几项就是为了防止这种情况，除非你明确知道后果，否则不要放宽。
    "min_detect_interval": 2.0,    # 两次检测的最小间隔(秒)，期间新事件直接丢弃
    "max_detects_per_minute": 20,  # 每分钟最多检测次数，超出即熔断暂停
    "cheap_check_first": True,     # 先用极廉价的单点取色(约0.1ms)排除非登录页事件
    "watch_object_show": False,    # 是否监听"控件显示"事件(频率极高，务必保持 false)
    "search_radius": 160,          # 按钮搜索半径上限(px)，超出即判定不在登录页
    "max_button_area": 60000,      # 连通域像素上限，防止大块蓝色区域拖垮搜索
    "max_screenshots_per_sec": 2,  # 每秒最多截几次图（GDI 截图开销大）
    "startup_delay": 0,            # 开机满多少秒后才开始监听（仅开机自启生效；建议 60~90）
    "auto_resume_at": 0            # 临时暂停自动登录的 UTC Unix 恢复时间
}

_config_cache = {"mtime": 0, "data": None}


def load_config():
    """读取配置，文件变更时自动热更新"""
    try:
        stat = os.stat(CONFIG_PATH)
        mtime = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["enabled"] = False
        return cfg
    if _config_cache["data"] is not None and _config_cache["mtime"] == mtime:
        return _config_cache["data"]
    try:
        merged = read_config(CONFIG_PATH, DEFAULT_CONFIG)
    except (OSError, ConfigError) as e:
        if _config_cache.get("failed_mtime") != mtime:
            log("配置文件读取失败，已暂停自动登录；请修复配置: %s" % e)
            _config_cache["failed_mtime"] = mtime
        cfg = copy.deepcopy(_config_cache["data"] or DEFAULT_CONFIG)
        cfg["enabled"] = False
        # A stale pause deadline must never write cached settings over a
        # malformed config when the main loop checks timed resume.
        cfg["auto_resume_at"] = 0
        return cfg
    _config_cache["mtime"] = mtime
    _config_cache["data"] = merged
    if _config_cache.get("loaded_once"):
        log("检测到 config.json 已更新，配置热加载完成")
    _config_cache["loaded_once"] = True
    return merged


def _rotate_log():
    """后台（noconsole）模式下日志写 atrust.log；超过 1MB 清空重来，防止无限增长"""
    try:
        f = sys.stdout
        if (os.path.isfile(LOG_FILE) and os.path.getsize(LOG_FILE) > 1_000_000
                and f and getattr(f, "name", "") == LOG_FILE):
            f.close()
            open(LOG_FILE, "w", encoding="utf-8").close()
            sys.stdout = sys.stderr = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    except Exception:
        pass


def log(msg):
    _rotate_log()
    try:
        print(time.strftime("[%H:%M:%S] ") + msg, flush=True)
    except Exception:
        pass


def _mask_account(s):
    s = str(s or "")
    if not s:
        return "(空!)"
    if len(s) <= 4:
        return "***"
    return s[:3] + "****" + s[-2:]


def dump_startup_diag(cfg, args):
    """启动诊断横幅：无论 verbose 开关，一律写入日志。

    目的：拿到用户回传的 atrust.log 后，不需要任何追问就能确认
    ——跑的是哪个 exe、读写的是哪个 config.json、生效配置是什么、
    以什么参数/权限在跑。这是远程排障的第一现场。
    """
    try:
        exe = _own_exe_path() or sys.executable
        mt = time.strftime("%Y-%m-%d %H:%M:%S",
                           time.localtime(os.path.getmtime(CONFIG_PATH)))
    except Exception:
        exe, mt = "?", "?"
    pw = ("已设(DPAPI)" if cfg.get("password_dpapi") else "已设(b64)" if cfg.get("password_b64")
          else ("已设(明文)" if cfg.get("password") else "未设!!"))
    coords = cfg.get("coords", {}) or {}
    log("=" * 56)
    log("%s v%s · 启动诊断" % (APP_NAME, APP_VERSION))
    log("程序  : %s" % exe)
    log("进程  : pid=%d frozen=%s 管理员=%s 参数=%r"
        % (os.getpid(), bool(getattr(sys, "frozen", False)),
           _is_admin(), args))
    log("配置  : %s（最后修改 %s）" % (CONFIG_PATH, mt))
    log("日志  : %s" % LOG_FILE)
    log("生效  : enabled=%s username=%s password=%s"
        % (cfg.get("enabled"), _mask_account(cfg.get("username")), pw))
    log("生效  : startup_delay=%.0fs cooldown=%.0fs trigger_delay=%.2fs "
        "min_detect_interval=%.1fs"
        % (float(cfg.get("startup_delay", 0) or 0),
           float(cfg.get("cooldown_after_login", 60)),
           float(cfg.get("trigger_delay", 0.8)),
           float(cfg.get("min_detect_interval", 2.0))))
    log("生效  : 关键词=%r min_client=%s auto_correct=%s cheap_first=%s"
        % (cfg.get("window_title_keyword"),
           cfg.get("min_client_size"), cfg.get("auto_correct"),
           cfg.get("cheap_check_first")))
    log("生效  : verbose=%s watch_show=%s click_checkbox=%s 按钮色=%s 容差=%s"
        % (cfg.get("verbose"), cfg.get("watch_object_show"),
           cfg.get("click_checkbox"), cfg.get("login_button_color"),
           cfg.get("color_tolerance")))
    log("生效  : design_size=%s 基准点=%s"
        % (coords.get("design_size"), coords.get("points")))
    log("生效  : fallback_scan_interval=%s" % cfg.get("fallback_scan_interval"))
    log("=" * 56)


def get_password(cfg):
    return _stored_password(cfg)


# ---------------- 窗口工具 ----------------

# 这些窗口类名永远不是登录界面，且标题里可能带关键词（例如本工具自己的控制台
# 窗口叫 "aTrust AutoLogin"，或者是 "C:\Program Files (x86)\...\aTrust\..." 的
# 控制台），不排除的话会被误当成 aTrust 窗口去点击 —— 跨设备时尤其容易踩到。
_EXCLUDE_CLASSES = (
    "consolewindowclass",     # cmd / powershell 控制台
    "pseudoconsolewindow",    # Windows Terminal 伪控制台
    "cabinetwclass",          # 资源管理器（可能停在 aTrust 安装目录）
    "explorer",
    "progman",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "applicationframewindow",
)

_DWM_INITIALIZED = [False]
_DWM_CLOAKED_CACHE = {}


def _dwm():
    global _DWM_INITIALIZED
    try:
        d = ctypes.WinDLL("dwmapi", use_last_error=True)
        d.DwmGetWindowAttribute.argtypes = [wt.HWND, ctypes.c_uint,
                                            ctypes.c_void_p, ctypes.c_uint]
        d.DwmGetWindowAttribute.restype = ctypes.c_long
        return d
    except Exception:
        return None


def is_window_cloaked(hwnd):
    """窗口是否被 DWM 隐藏（UWP 挂起 / 虚拟桌面后台）。

    少数机器上 aTrust 最小化到托盘后 IsWindowVisible 会返回 0，用这个可以
    区分「真的被隐藏」和「只是没显示」，便于 --calibrate 放宽条件。
    返回 True/False；无法判断时返回 False（按「没有隐藏」处理）。
    """
    try:
        d = _dwm()
        if not d:
            return False
        val = ctypes.c_int(0)
        hr = d.DwmGetWindowAttribute(hwnd, 14,           # 14 = DWMWA_CLOAKED
                                     ctypes.byref(val), ctypes.sizeof(val))
        if hr == 0:
            return val.value != 0
    except Exception:
        pass
    return False


def window_class(hwnd):
    try:
        buf = ctypes.create_unicode_buffer(256)
        if _USER32.GetClassNameW(hwnd, buf, 256):
            return buf.value
    except Exception:
        pass
    return ""


def window_pid(hwnd):
    try:
        pid = wt.DWORD(0)
        _USER32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value
    except Exception:
        return 0


_OWN_TITLE_MARKS = (APP_NAME, *LEGACY_APP_NAMES, "aTrust AutoLogin", "aTrustAutoLogin")
_OWN_IMAGE_MARKS = ("atrust_autologin", "config_gui", "config_cli",
                    "aTrustAutoLogin_Setup", "uninstall")


def is_own_window(hwnd):
    """排除本工具套件（监听/配置界面/CLI/安装器/卸载器）自己的窗口。

    只比对 pid 不够：配置界面（config_gui.exe）是独立进程，窗口标题
    「aTrust 自动登录助手 v1.2.0」同样含关键词 "aTrust"，且客户区
    （约 1350x1050）比真登录窗（约 1383x855）更大 —— 09-09 用户实测
    --calibrate 因此量到了界面自己的「启动监听」蓝色按钮，坐标全错。
    这里做三重排除：进程映像名 / 窗口标题标记 / Tk 窗口类名。
    """
    try:
        if window_pid(hwnd) == os.getpid():
            return True
        if window_class(hwnd).lower() == "tktoplevel":   # 本套件的 Tk/tkinter 窗口
            return True
        title = window_text(hwnd) or ""
        if any(m in title for m in _OWN_TITLE_MARKS):
            return True
        # 映像名检查开销稍大，只对标题含关键词的窗口做（其余会被后面的
        # 关键词判断淘汰，没必要白查一次进程路径）
        if "atrust" in title.lower():
            img = (_process_image_path(window_pid(hwnd)) or "").lower()
            if img and any(m in img for m in _OWN_IMAGE_MARKS):
                return True
    except Exception:
        pass
    return False


def is_target_window(hwnd, keyword, min_size=(0, 0), require_visible=True):
    """判断 hwnd 是否为可用的 aTrust 登录窗口。

    require_visible=False 时允许 IsWindowVisible 为 0 的窗口，仅用于
    --calibrate / --doctor 这类人工参与的排查场景；正常自动登录必须要求可见，
    否则会对着看不见的窗口模拟点击。
    """
    try:
        if not hwnd or not _USER32.IsWindow(hwnd):
            return False
        if _USER32.IsIconic(hwnd):        # 最小化到托盘的窗口取不到像素
            return False
        if is_own_window(hwnd):           # 排除本工具自己的窗口
            return False
        cls = window_class(hwnd).lower()
        if any(cls == bad for bad in _EXCLUDE_CLASSES):
            return False
        if require_visible and not _USER32.IsWindowVisible(hwnd):
            return False
        if not require_visible and is_window_cloaked(hwnd):
            return False
        title = window_text(hwnd)
        if not title or keyword.lower() not in title.lower():
            return False
        cw, ch = get_client_size(hwnd)
        return cw >= min_size[0] and ch >= min_size[1]
    except Exception:
        return False


def find_atrust_window(keyword, min_size=(0, 0), require_visible=True):
    """遍历一次窗口，找到标题含关键词且尺寸达标的窗口。

    返回按客户区面积从大到小排序的 hwnd 列表 —— aTrust 可能同时存在主窗口和
    托盘小窗口，面积最大的那个才是登录界面。
    """
    result = []

    def cb(hwnd):
        if is_target_window(hwnd, keyword, min_size, require_visible):
            cw, ch = get_client_size(hwnd)
            result.append((cw * ch, hwnd))
        return True

    try:
        enum_windows(cb)
    except Exception:
        pass
    result.sort(reverse=True)
    return [h for _a, h in result]


def list_windows_by_keyword(keyword):
    """列出所有标题含关键词的窗口及其关键属性，用于 --doctor 排障"""
    rows = []

    def cb(hwnd):
        try:
            title = window_text(hwnd)
            if not title or keyword.lower() not in title.lower():
                return True
            cw, ch = get_client_size(hwnd)
            rows.append({
                "hwnd": hwnd,
                "title": title,
                "class": window_class(hwnd),
                "visible": bool(_USER32.IsWindowVisible(hwnd)),
                "iconic": bool(_USER32.IsIconic(hwnd)),
                "cloaked": is_window_cloaked(hwnd),
                "own": is_own_window(hwnd),
                "size": (cw, ch),
            })
        except Exception:
            pass
        return True

    try:
        enum_windows(cb)
    except Exception:
        pass
    rows.sort(key=lambda r: r["size"][0] * r["size"][1], reverse=True)
    return rows


def window_client_origin(hwnd):
    pt = wt.POINT(0, 0)
    if not _USER32.ClientToScreen(hwnd, ctypes.byref(pt)):
        raise OSError("无法读取目标窗口坐标")
    return pt.x, pt.y


def get_client_size(hwnd):
    rect = wt.RECT()
    if not _USER32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise OSError("无法读取目标窗口尺寸")
    return rect.right, rect.bottom


def activate_window(hwnd):
    """把窗口提到前台。

    注意：如果 aTrust 以管理员权限运行而本脚本是普通权限，Windows 的
    UIPI（用户界面特权隔离）会阻止跨权限的抢焦点和模拟输入，此时本函数
    会静默失败。解决办法是用「以管理员身份运行」启动本工具（见 README）。
    """
    try:
        _USER32.ShowWindow(hwnd, SW_RESTORE)
    except Exception:
        pass
    try:
        _USER32.SetForegroundWindow(hwnd)
    except Exception:
        _USER32.keybd_event(VK_MENU, 0, 0, 0)     # 先按一下 Alt 绕过焦点限制
        try:
            _USER32.SetForegroundWindow(hwnd)
        finally:
            _USER32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)


# ---------------- 输入辅助 ----------------

def paste_text(text):
    """兼容原调用接口，以 Unicode 注入文本，避免凭据进入剪贴板。"""
    return type_unicode(text)


def trusted_window_process(hwnd, cfg):
    """标题/颜色只识别界面；发送凭据前还必须验证进程映像。"""
    pid = window_pid(hwnd)
    path = _process_image_path(pid) if pid else ""
    if not path:
        return ""
    expected = cfg.get("trusted_executable_path", "")
    if expected:
        return path if os.path.normcase(os.path.abspath(path)) == os.path.normcase(
            os.path.abspath(expected)) else ""
    allowed = cfg.get("trusted_executable_names", ("atrust.exe", "atrustagent.exe"))
    return path if os.path.basename(path).lower() in {
        str(name).lower() for name in allowed
    } else ""


class LoginAborted(RuntimeError):
    pass


def _require_login_target(hwnd, cfg, pid, geometry, point=None):
    """每个输入步骤前重新核验；任何查询失败均停止，不向未知窗口发凭据。"""
    try:
        if (not is_target_window(hwnd, cfg.get("window_title_keyword", "aTrust"),
                                 cfg.get("min_client_size", [550, 300]))
                or window_pid(hwnd) != pid or not trusted_window_process(hwnd, cfg)
                or _USER32.GetForegroundWindow() != hwnd):
            raise LoginAborted("目标窗口身份或前台焦点已变化")
        if (window_client_origin(hwnd), get_client_size(hwnd)) != geometry:
            raise LoginAborted("登录过程中窗口位置或尺寸已变化")
        if point is not None:
            x, y = point
            ox, oy = geometry[0]
            cw, ch = geometry[1]
            if not (ox <= x < ox + cw and oy <= y < oy + ch):
                raise LoginAborted("控件坐标超出目标窗口")
            hit = _USER32.WindowFromPoint(wt.POINT(x, y))
            if not hit or _USER32.GetAncestor(hit, 2) != hwnd:  # GA_ROOT
                raise LoginAborted("控件被其他窗口遮挡")
    except LoginAborted:
        raise
    except Exception:
        raise LoginAborted("无法核验目标窗口，已停止输入") from None


def scale_point(rel_xy, design_size, client_size):
    """按窗口实际大小缩放设计坐标（窗口缩放了依然点得准）"""
    x, y = rel_xy
    dw, dh = design_size
    cw, ch = client_size
    if not dw or not dh:
        return int(x), int(y)
    return int(x * cw / dw), int(y * ch / dh)


def _button_sample_points(cfg, cw, ch):
    """登录按钮区域内的采样点（客户区坐标）：中心 + 上下左右各一个偏移点。

    只采中心一个点的话，页面布局有几像素的偏移（或按钮圆角的抗锯齿
    过渡带）就会采到「按钮蓝×白底」的混合色导致漏判——实测采到的
    (143,184,255) 恰好是按钮色 (28,110,255) 与白色的中点。
    在按钮尺寸范围内撒 5 个点，任意一点命中即认定按钮可见。
    """
    design = cfg["coords"]["design_size"]
    sx, sy = (cw / design[0], ch / design[1]) if design[0] and design[1] else (1.0, 1.0)
    x, y = scale_point(cfg["coords"]["login_button"], design, (cw, ch))
    dx = int(DESIGN_BUTTON_WIDTH * sx * 0.30)
    dy = int(DESIGN_BUTTON_HEIGHT * sy * 0.28)
    return [(x, y), (x - dx, y), (x + dx, y), (x, y - dy), (x, y + dy)]


def _button_pixels(hwnd, cfg, center_only=False):
    """按钮采样点上能取到的颜色列表（GetPixel 逐点取，微秒级每个点）。"""
    cw, ch = get_client_size(hwnd)
    if cw < 200 or ch < 150:            # 窗口过小（未绘制完/最小化）直接放弃
        return []
    ox, oy = window_client_origin(hwnd)
    pts = _button_sample_points(cfg, cw, ch)
    if center_only:
        pts = pts[:1]
    try:
        hdc = _USER32.GetDC(None)
        if not hdc:
            return []
        try:
            out = []
            for (x, y) in pts:
                px, py = ox + int(x), oy + int(y)
                if px < 0 or py < 0:
                    continue              # 坐标在屏幕外，GetPixel 会失败
                bgr = _GDI32.GetPixel(hdc, px, py)
                if bgr != 0xFFFFFFFF:     # CLR_INVALID：坐标无效
                    out.append((bgr & 0xFF, (bgr >> 8) & 0xFF, (bgr >> 16) & 0xFF))
        finally:
            _USER32.ReleaseDC(None, hdc)  # 必须释放，否则耗尽 DC 会让系统卡死
    except Exception:
        return []
    return out


def button_color_at(hwnd, cfg):
    """取登录按钮中心那一个像素的颜色；窗口不可见/最小化时返回 None。

    仅用于日志展示；判定请用 button_color_match（多点采样）。
    """
    cols = _button_pixels(hwnd, cfg, center_only=True)
    return cols[0] if cols else None


def button_color_match(hwnd, cfg):
    """按钮区域内多点取色，任一点命中按钮色即 True。

    这里直接用 GDI 的 GetPixel（约 0.01ms/点），而不用 pyautogui.pixel——
    后者实际是截一张 1x1 的图片，实测要 6ms，慢了几百倍。
    本函数是每个窗口事件的第一道判断，差在事件风暴时会被成百倍放大。
    """
    expect = cfg.get("login_button_color", [28, 110, 255])
    tol = cfg.get("color_tolerance", 40)
    for px in _button_pixels(hwnd, cfg):
        if _color_match(px, expect, tol):
            return True
    return False


# 设计尺寸(1382x854)下，各控件相对「登录按钮中心」的偏移量（由截图连通域分析实测）
# 自动校正时：X 偏移按窗口宽度比例缩放，Y 偏移按窗口高度比例缩放，
# 等比缩放窗口时完全精确，非等比时也贴合对应轴向。
# 设计尺寸(1382x854)下的实测值：登录按钮宽度，以及各控件相对「按钮中心」的偏移。
# 换机器/换分辨率后，按钮宽度会变，各控件的间距按同一比例缩放，
# 所以用「实测按钮宽 / DESIGN_BUTTON_WIDTH」当作缩放因子即可还原布局。
# （--calibrate 就是靠这个关系，在新设备上一次性量出全部坐标。）
DESIGN_BUTTON_WIDTH = 511.0
DESIGN_BUTTON_HEIGHT = 60.0   # 设计尺寸下登录按钮的高度（校准实测 511x60）
DESIGN_OFFSETS = {
    "username": (0.0, -238.0),
    "password": (0.0, -148.0),
    "checkbox": (-244.0, -67.0),
    "login_button": (0.0, 0.0),
}


def _color_match(px, target, tol):
    return all(abs(px[i] - target[i]) <= tol for i in range(3))


def _is_button_blue(px):
    """判断是否为登录按钮的蓝色（纯色 #1C6EFF 与鼠标悬停时的高亮蓝都算）"""
    r, g, b = px[0], px[1], px[2]
    return b > 180 and (b - r) > 60 and (b - g) > 40


def _locate_button_in_image(im, ex, ey, cfg):
    """在截图 im 中、期望点 (ex,ey) 附近搜索登录按钮。

    返回 (中心x, 中心y, 按钮宽)，找不到返回 None。纯图像操作，可离线测试。
    """
    target = cfg.get("login_button_color", [28, 110, 255])
    W, H = im.width, im.height
    cx0, cy0 = int(ex), int(ey)

    # 1) 以期望点为中心，由近及远找第一个"蓝色系"像素作种子。
    #    注意按钮中央是白色"登录"文字，严格的按钮色在文字边缘会匹配失败，
    #    所以种子用宽松的色相判断（_is_button_blue）。
    seed = None
    r = 0
    while r <= max(W, H) and not seed:
        for dy in range(-r, r + 1, 3):
            for dx in (-r, r):
                x, y = cx0 + dx, cy0 + dy
                if 0 <= x < W and 0 <= y < H and _is_button_blue(im.get(x, y)):
                    seed = (x, y)
                    break
            if seed:
                break
        if not seed:
            for dx in range(-r, r + 1, 3):
                for dy in (-r, r):
                    x, y = cx0 + dx, cy0 + dy
                    if 0 <= x < W and 0 <= y < H and _is_button_blue(im.get(x, y)):
                        seed = (x, y)
                        break
                if seed:
                    break
        r += 3
    if not seed:
        return None

    # 2) 从种子做连通域 BFS（宽松蓝色），量出按钮整体范围。
    #    按钮中央的白色文字是"镂空"，不影响 4-连通；逐行扩展会被文字截断，故不用。
    from collections import deque
    max_area = int(cfg.get("max_button_area", 60000))
    sx0, sy0 = seed
    seen = {(sx0, sy0)}
    q = deque([(sx0, sy0)])
    left = right = sx0
    top = bottom = sy0
    area = 0
    while q:
        xc, yc = q.popleft()
        area += 1
        if xc < left: left = xc
        if xc > right: right = xc
        if yc < top: top = yc
        if yc > bottom: bottom = yc
        for nx, ny in ((xc-1, yc), (xc+1, yc), (xc, yc-1), (xc, yc+1)):
            if (0 <= nx < W and 0 <= ny < H and (nx, ny) not in seen
                    and _is_button_blue(im.get(nx, ny))):
                seen.add((nx, ny))
                q.append((nx, ny))
        # 保险：连通域过大说明匹配到大片蓝色背景（不是按钮），直接放弃。
        # 上限必须收紧——一次 20 万像素的 BFS 要跑数百毫秒并吃掉几十 MB 内存。
        if area > max_area:
            return None

    bw, bh = right - left + 1, bottom - top + 1
    if not (120 <= bw <= 900 and 20 <= bh <= 200):
        return None        # 尺寸不像登录按钮（可能是左侧装饰图或勾选框）
    # 验证该区域内确实以蓝色为主（防止把别的蓝色块当按钮）
    blue_cnt = 0
    total = 0
    for yy in range(top, bottom + 1, 2):
        for xx in range(left, right + 1, 2):
            total += 1
            if _is_button_blue(im.get(xx, yy)):
                blue_cnt += 1
    if total == 0 or blue_cnt < total * 0.5:
        return None
    return (left + right) / 2.0, (top + bottom) / 2.0, bw


_shot_stamps = []      # 最近 1 秒内的截图时刻，用于截图限流


def _screenshot_allowed(cfg):
    """截图限流。

    GDI 截图要占用桌面堆/GPU 合成资源，高频调用会拖慢整个系统。
    这里限制每秒截图次数，超限时本次定位直接放弃（下次事件再试，不影响功能）。
    """
    limit = max(1, int(cfg.get("max_screenshots_per_sec", 2)))
    now = time.monotonic()
    while _shot_stamps and now - _shot_stamps[0] > 1.0:
        _shot_stamps.pop(0)
    if len(_shot_stamps) >= limit:
        return False
    _shot_stamps.append(now)
    return True


def locate_login_button(hwnd, cfg):
    """在期望位置附近搜索登录按钮，返回 (中心x, 中心y, 按钮宽) 的客户区坐标。

    窗口被移动、缩放或布局微调后，靠它能重新对准按钮；找不到返回 None。
    """
    cw, ch = get_client_size(hwnd)
    if cw < 200 or ch < 150:
        return None
    if not _screenshot_allowed(cfg):
        return None      # 截图过于频繁，本次放弃（保护系统资源）
    ox, oy = window_client_origin(hwnd)
    design = cfg["coords"]["design_size"]
    sx, sy = (cw / design[0], ch / design[1]) if design[0] and design[1] else (1.0, 1.0)
    bx, by = cfg["coords"]["login_button"]
    ex, ey = bx * sx, by * sy                 # 期望位置（会随窗口移动/缩放变化）

    pad_x, pad_y = 280, 220
    x0, x1 = int(max(0, ex - pad_x)), int(min(cw, ex + pad_x))
    y0, y1 = int(max(0, ey - pad_y)), int(min(ch, ey + pad_y))
    if x1 - x0 < 20 or y1 - y0 < 20:
        return None
    sw, sh = screen_size()
    if ox + x0 < 0 or oy + y0 < 0 or ox + x1 > sw or oy + y1 > sh:
        return None                            # 窗口部分在屏幕外，截不到图
    im = grab_screen(ox + x0, oy + y0, x1 - x0, y1 - y0)
    if im is None:
        return None

    found = _locate_button_in_image(im, ex - x0, ey - y0, cfg)
    if not found:
        return None
    cx, cy, bw = found
    return x0 + cx, y0 + cy, bw


def resolve_points(hwnd, cfg):
    """返回 (各控件客户区坐标 dict, 定位方式说明)"""
    design = cfg["coords"]["design_size"]
    cw, ch = get_client_size(hwnd)
    sx, sy = (cw / design[0], ch / design[1]) if design[0] and design[1] else (1.0, 1.0)
    pts = {k: (v[0] * sx, v[1] * sy)
           for k, v in cfg["coords"].items() if k != "design_size"}
    source = "固定坐标缩放"

    if cfg.get("auto_correct", True):
        found = locate_login_button(hwnd, cfg)
        if found:
            cx, cy, _bw = found
            # X 方向偏移按宽度比例缩放，Y 方向偏移按高度比例缩放：
            # 等比缩放窗口时两者都精确；非等比时也各自贴合对应轴向。
            pts = {k: (cx + off[0] * sx, cy + off[1] * sy)
                   for k, off in DESIGN_OFFSETS.items()}
            source = "自动校正(实测按钮位置)"
    return pts, source


def on_login_page(hwnd, cfg):
    """判断当前是否停在登录页。

    分两级判定：
      1) 廉价检查：按钮区域内 5 点取色（GetPixel，微秒级），任一点命中
         即认定是登录页——绝大多数事件到此为止；
      2) 截图级复核：廉价未中时，若该窗口最近 10 秒内没复核失败过，
         就做一次截图 + 连通域搜索兜底（约 200ms，locate_login_button
         自身还受截图限流约束）。负缓存保证事件风暴时最多每窗口
         10 秒一次复核，不会拖垮系统。
    """
    auto = cfg.get("auto_correct", True)

    def cheap():
        try:
            return button_color_match(hwnd, cfg)
        except Exception:
            return False

    def expensive():
        try:
            return bool(locate_login_button(hwnd, cfg))
        except Exception:
            return False

    if cheap():
        _expensive_fail_ts.pop(hwnd, None)
        return True
    if not auto:
        return False
    now = time.monotonic()
    if now - _expensive_fail_ts.get(hwnd, 0.0) < 10.0:
        return False                    # 刚复核失败过，10 秒内不再重复
    ok = expensive()
    if ok:
        _expensive_fail_ts.pop(hwnd, None)
    else:
        if len(_expensive_fail_ts) > 64:
            _expensive_fail_ts.clear()  # 防 hwnd 字典无限增长
        _expensive_fail_ts[hwnd] = now
    return ok


def do_login(hwnd, cfg):
    if not cfg.get("enabled", True):
        return False
    if not trusted_window_process(hwnd, cfg):
        log("登录中止：目标并非可核验的 aTrust.exe；如客户端名称不同，"
            "请将 trusted_executable_path 设置为可信客户端的完整路径")
        return False
    pw = get_password(cfg)
    if not cfg.get("username") or not pw:
        log("账号或密码未配置，跳过（请编辑 config.json）")
        return False

    # 真的要登录了：清空截图限流计数，让精确定位这次一定不被限流拦掉。
    # 定位失败也没关系 —— resolve_points 会自动回退到固定坐标缩放。
    del _shot_stamps[:]

    pts, source = resolve_points(hwnd, cfg)
    ox, oy = window_client_origin(hwnd)
    log("登录定位: 方式=%s 窗口原点=(%d,%d) 账号点=%s 密码点=%s 按钮点=%s"
        % (source, ox, oy,
           tuple(int(v) for v in pts["username"]),
           tuple(int(v) for v in pts["password"]),
           tuple(int(v) for v in pts["login_button"])))

    log("检测到登录页，开始自动登录（定位方式：%s）..." % source)
    activate_window(hwnd)
    time.sleep(0.5)

    # 前台校验：模拟点击/输入只落在「当前前台窗口」上。若 aTrust 没能置前
    #（被其他窗口遮挡/系统拒绝置前），继续操作会把账号密码打进别的窗口
    # —— 09-09 用户实测：配置界面挡在登录页前，输入全部错位。
    if _USER32.GetForegroundWindow() != hwnd:
        activate_window(hwnd)
        time.sleep(0.5)
    pid = window_pid(hwnd)
    geometry = ((ox, oy), get_client_size(hwnd))

    def guard(point=None):
        _require_login_target(hwnd, cfg, pid, geometry, point)

    def click_at(key, check_after=True):
        x, y = pts[key]
        point = (ox + int(x), oy + int(y))
        guard(point)
        if not mouse_click(*point):
            raise LoginAborted("鼠标输入未被 Windows 接受，已取消后续操作")
        time.sleep(0.3)
        if check_after:
            guard(point)

    try:
        for key, text in (("username", cfg["username"]), ("password", pw)):
            click_at(key)
            if not send_keys(VK_CONTROL, VK_A):
                raise LoginAborted("选择输入内容失败（可能被 Windows 权限隔离拦截）")
            guard()
            if not paste_text(text):
                raise LoginAborted("凭据输入未完整发送，已取消点击登录")
            guard()
        if cfg.get("click_checkbox"):
            click_at("checkbox")
        click_at("login_button", check_after=False)
    except LoginAborted as e:
        log("登录中止：%s；等待目标窗口重新激活后重试" % e)
        return False
    log("登录状态: submitted；3 秒后异步复查页面状态")
    _schedule_login_result_check(hwnd, cfg)
    return True


# ---------------- 事件驱动监听 ----------------

_pending = []          # 事件回调里只放入队，实际动作在主线程做
_last_login_ts = 0.0
_last_detect_ts = 0.0  # 上次真正做检测的时刻
_detect_stamps = []    # 最近一分钟内的检测时刻，用于熔断
_expensive_fail_ts = {} # hwnd -> 上次「截图级复核」失败时刻；10 秒内不重复复核
_skipped = 0           # 被限流丢弃的事件数（仅在 verbose 下提示一次）
_event_count = 0       # 累计入队的候选事件数（心跳里报数，判断钩子是否活着）
_cooldown_logs = 0     # 本轮冷却期内已打印的"冷却期跳过"条数（防刷屏，只记前 3 条）
_pending_login_results = []  # 延迟复查不阻塞 WinEvent 消息泵
_submitted_targets = {}  # One submission per unchanged window until explicitly resumed.
_pause_resume_retry_at = 0.0
_hook_refs = []        # 防止回调被 GC


def _schedule_login_result_check(hwnd, cfg, delay=3.0):
    # Keep only the non-secret fields needed for pixel/window status checks.
    snapshot = {
        "window_title_keyword": cfg.get("window_title_keyword", "aTrust"),
        "min_client_size": list(cfg.get("min_client_size", [550, 300])),
        "coords": {"login_button": list(cfg["coords"]["login_button"]),
                   "design_size": list(cfg["coords"]["design_size"])},
        "login_button_color": list(cfg.get("login_button_color", [28, 110, 255])),
        "color_tolerance": cfg.get("color_tolerance", 40),
    }
    _pending_login_results.append((time.monotonic() + delay, hwnd, snapshot))
    _submitted_targets[hwnd] = window_pid(hwnd)


def _process_login_result_checks(now=None):
    """Report observable post-submit state without claiming authentication success."""
    now = time.monotonic() if now is None else now
    waiting = []
    for deadline, hwnd, cfg in _pending_login_results:
        if deadline > now:
            waiting.append((deadline, hwnd, cfg))
            continue
        try:
            if not is_target_window(hwnd, cfg["window_title_keyword"],
                                    cfg["min_client_size"]):
                _submitted_targets.pop(hwnd, None)
                log("登录状态: window_changed；提交后窗口已关闭或身份变化，认证结果未确认")
            elif button_color_match(hwnd, cfg):
                log("登录状态: login_page_still_visible；可能需检查账号密码、网络或完成二次认证；不会自动重试")
            else:
                log("登录状态: page_transitioned_unconfirmed；页面已变化，仍需人工确认工作台或二次认证")
        except Exception as exc:
            log("登录状态: check_failed（%s）；认证结果未确认" % type(exc).__name__)
    _pending_login_results[:] = waiting


def _refresh_submitted_targets(cfg):
    # Cheap window/pixel checks only; never take screenshots or send input.
    for hwnd, pid in list(_submitted_targets.items()):
        if (window_pid(hwnd) != pid or not is_target_window(
                hwnd, cfg.get("window_title_keyword", "aTrust"),
                cfg.get("min_client_size", [550, 300]))):
            _submitted_targets.pop(hwnd, None)
        elif _USER32.GetForegroundWindow() == hwnd:
            pixel = button_color_at(hwnd, cfg)
            if pixel and not _color_match(pixel, cfg.get("login_button_color", [28, 110, 255]),
                                          cfg.get("color_tolerance", 40)) and not button_color_match(hwnd, cfg):
                _submitted_targets.pop(hwnd, None)


def _queue_event(hwnd):
    """回调只排队；有界且立即去重，避免消息风暴堆积。"""
    if hwnd and hwnd not in _pending and len(_pending) < 64:
        _pending.append(hwnd)


def _allow_detect(cfg):
    """检测限流：先过最小间隔，再过每分钟上限（熔断）。

    aTrust 启动瞬间会一次性抛出成批窗口事件。不限流的话每个事件都要跑
    「0.8s 延时 + 截图 + 图像识别」，几十个事件就能让主线程阻塞近一分钟，
    并持续高频占用 GDI/GPU —— 这正是导致系统卡顿/显卡驱动超时的隐患。
    """
    global _last_detect_ts, _skipped
    now = time.monotonic()
    if now - _last_detect_ts < float(cfg.get("min_detect_interval", 2.0)):
        _skipped += 1
        return False
    limit = int(cfg.get("max_detects_per_minute", 20))
    while _detect_stamps and now - _detect_stamps[0] > 60.0:
        _detect_stamps.pop(0)
    if len(_detect_stamps) >= limit:
        _skipped += 1
        if cfg.get("verbose"):
            log("事件过于频繁，已触发每分钟 %d 次的保护上限，本次跳过" % limit)
        return False
    _last_detect_ts = now
    _detect_stamps.append(now)
    return True


def handle_event(hwnd, cfg):
    """处理一次候选窗口：判断登录页 -> 登录"""
    global _last_login_ts, _cooldown_logs
    if not cfg.get("enabled", True):
        return
    now = time.monotonic()
    if now - _last_login_ts < cfg.get("cooldown_after_login", 60):
        # 冷却期跳过必须留痕：实测（09-09 用户日志）登录失败后 aTrust 会
        # 连续激活十几次，若静默丢弃，日志完全看不出"点了但没成功"。
        if _cooldown_logs < 3:
            log("冷却期（登录后 %.0fs/%.0fs），忽略 %r 的事件%s"
                % (now - _last_login_ts,
                   float(cfg.get("cooldown_after_login", 60)),
                   window_text(hwnd) or "?",
                   "（同类跳过仅记录前 3 条）" if _cooldown_logs == 2 else ""))
        _cooldown_logs += 1
        return
    if not is_target_window(hwnd, cfg.get("window_title_keyword", "aTrust"),
                             cfg.get("min_client_size", [600, 400])):
        _submitted_targets.pop(hwnd, None)
        return
    if hwnd in _submitted_targets:
        if _submitted_targets[hwnd] == window_pid(hwnd):
            # A fresh event is not evidence that an authentication failure is
            # recoverable. Require a page transition or explicit resume first.
            return
        _submitted_targets.pop(hwnd, None)
    if not _allow_detect(cfg):
        # 限流生效：不是直接丢弃，而是放回队列等稍后重试。
        # 登录页往往只触发一次关键事件，直接丢弃就可能漏掉这次登录；
        # 放回队列后由主循环每约 0.5 秒重试一次，直到通过限流为止。
        # 窗口若已关闭，重试时会被 is_target_window 挡下，不会无限循环。
        if hwnd not in _pending and _skipped <= 2:
            log("检测过于密集，%r 的检测请求已排队重试（合并保护中）"
                % (window_text(hwnd) or "?"))
        _queue_event(hwnd)
        return
    time.sleep(cfg.get("trigger_delay", 0.8))   # 等窗口绘制完成
    if not is_target_window(hwnd, cfg.get("window_title_keyword", "aTrust"),
                            cfg.get("min_client_size", [550, 300])):
        return
    px = button_color_at(hwnd, cfg)
    if not on_login_page(hwnd, cfg):
        # 关键判定点，无论 verbose 一律留痕：远程排障最需要这行。
        # 走到这里说明「按钮区 5 点取色」和「截图级连通域搜索」都未命中，
        # 基本可以确认真的不在登录页（或按钮样式大改）。
        log("检测: %r 客户区=%dx%d 按钮中心像素=%s（期望≈%s）→ 5点采样+截图复核均未命中登录按钮，忽略"
            % (window_text(hwnd), *(get_client_size(hwnd) or (0, 0)),
               px or "取色失败",
               tuple(cfg.get("login_button_color", [28, 110, 255]))))
        return
    try:
        if do_login(hwnd, cfg):
            _last_login_ts = time.monotonic()
            _cooldown_logs = 0
    except (ConfigError, CredentialError) as e:
        log("自动登录已暂停，请重新保存凭据: %s" % e)
    except Exception as e:
        log("自动登录过程出错（%s）；已停止本次操作" % type(e).__name__)


def make_hook_proc():
    WINEVENTHOOKPROC = ctypes.WINFUNCTYPE(
        None, wt.HANDLE, wt.DWORD, wt.HWND,
        ctypes.c_long, ctypes.c_long, wt.DWORD, wt.DWORD)

    def proc(hook, event, hwnd, id_obj, id_child, event_thread, event_time):
        # 回调运行在消息泵线程，务必只做轻量操作
        global _event_count
        if id_child != 0 or not hwnd:
            return
        cfg = _config_cache["data"] or DEFAULT_CONFIG
        if not cfg.get("enabled", True):
            return
        # 先做廉价的关键词过滤；标题含关键词但被尺寸/可见性门槛挡下的窗口
        # 也记一条日志（远程排障时需要知道"aTrust 窗口来过但被过滤了"）
        kw = cfg.get("window_title_keyword", "aTrust")
        title = window_text(hwnd) or ""
        if kw.lower() not in title.lower():
            return
        _event_count += 1
        _queue_event(hwnd)

    return WINEVENTHOOKPROC(proc)


def _queue_visible_windows(cfg, reason):
    """Recheck already-open aTrust windows after a configuration/system transition."""
    if not cfg.get("enabled", True):
        return 0
    windows = find_atrust_window(
        cfg.get("window_title_keyword", "aTrust"), cfg.get("min_client_size", [600, 400]))
    for hwnd in windows:
        _queue_event(hwnd)
    if windows:
        log("%s：发现 %d 个已打开的 aTrust 窗口，已加入登录检查队列" %
            (reason, len(windows)))
    return len(windows)


def _config_enabled_transition(previous, cfg):
    """A disabled-to-enabled edit must not depend on a future window event."""
    enabled = bool(cfg.get("enabled", True))
    if enabled and not previous:
        _submitted_targets.clear()
        _queue_visible_windows(cfg, "自动登录已重新启用")
    elif previous and not enabled:
        log("自动登录已暂停；监听器仍在运行，等待重新启用或手动停止")
    return enabled


def _clock_resume_detected(previous_wall, previous_mono, current_wall, current_mono,
                           threshold=5.0):
    """Detect a system sleep/resume gap without adding another polling thread."""
    wall_elapsed = current_wall - previous_wall
    monotonic_elapsed = current_mono - previous_mono
    return wall_elapsed - monotonic_elapsed >= threshold


def _expire_timed_pause(cfg, now=None):
    """Restore automatic login at a scheduled time while preserving all settings."""
    global _pause_resume_retry_at
    now = time.time() if now is None else now
    deadline = float(cfg.get("auto_resume_at", 0) or 0)
    if not deadline or now < deadline:
        _pause_resume_retry_at = 0.0
        return cfg, False
    if time.monotonic() < _pause_resume_retry_at:
        return cfg, False
    updated = copy.deepcopy(cfg)
    updated["enabled"] = True
    updated["auto_resume_at"] = 0
    try:
        saved = save_config(CONFIG_PATH, updated)
    except (OSError, ValueError) as exc:
        # Keep listening and stay paused until the resume was persisted. Bound
        # retries so a read-only disk cannot produce a tight loop or log flood.
        _pause_resume_retry_at = time.monotonic() + 30.0
        log("临时暂停到期，但恢复配置保存失败（%s）；保持暂停，30 秒后重试" % type(exc).__name__)
        return cfg, False
    _pause_resume_retry_at = 0.0
    try:
        stat = os.stat(CONFIG_PATH)
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    _config_cache.update(data=saved, mtime=stamp, failed_mtime=None)
    log("临时暂停已结束，自动登录已恢复")
    return saved, True


def _tray_command(action):
    if action == "open":
        command = ([os.path.join(SCRIPT_DIR, "config_gui.exe")] if getattr(sys, "frozen", False)
                   else [sys.executable, os.path.join(SCRIPT_DIR, "config_gui.py")])
        subprocess.Popen(command, cwd=SCRIPT_DIR, creationflags=0x08000000,
                         close_fds=True)
        return
    cfg = copy.deepcopy(load_config())
    if action in ("pause600", "pause1800"):
        if not cfg.get("enabled", True) and not cfg.get("auto_resume_at"):
            log("自动登录已手动停用；请先恢复后再设置临时暂停")
            return
        cfg.update(enabled=False, auto_resume_at=time.time() + int(action[5:]))
    elif action == "resume":
        cfg.update(enabled=True, auto_resume_at=0)
    else:
        raise ValueError("未知托盘操作")
    saved = save_config(CONFIG_PATH, cfg)
    _config_cache.update(data=saved, mtime=None)
    if action == "resume":
        _submitted_targets.clear()
        _queue_visible_windows(saved, "托盘恢复后补查")
    log("已通过托盘%s自动登录" % ("恢复" if action == "resume" else "临时暂停"))


def _start_listener_tray():
    from listener_tray import ListenerTray
    holder = {}

    def command(action):
        if action == "stop":
            holder["tray"].stopping = True
        else:
            _tray_command(action)

    folder = (os.path.join(sys._MEIPASS, "assets") if getattr(sys, "frozen", False)
              else os.path.join(SCRIPT_DIR, "build"))
    tray = ListenerTray(command, lambda reason: _queue_visible_windows(load_config(), reason),
                        log, os.path.join(folder, "app_icon.ico"))
    holder["tray"] = tray
    atexit.register(tray.close)
    return tray


def install_hooks(cfg=None):
    """注册事件钩子。

    默认不监听 EVENT_OBJECT_SHOW：它在任何控件（按钮、文本框、分隔线…）显示时
    都会触发，一个窗口初始化就能产生几十上百个事件，是事件风暴的主要来源，
    而登录窗口的弹出其实已被 FOREGROUND / DIALOGSTART / NAMECHANGE 完整覆盖。
    确需监听时把配置里的 watch_object_show 改为 true。
    """
    cfg = cfg or {}
    user32 = ctypes.windll.user32
    proc = make_hook_proc()
    _hook_refs.append(proc)

    events = [EVENT_SYSTEM_FOREGROUND,
              EVENT_OBJECT_NAMECHANGE,
              EVENT_SYSTEM_DIALOGSTART]
    if cfg.get("watch_object_show", False):
        events.append(EVENT_OBJECT_SHOW)

    user32.SetWinEventHook.restype = wt.HANDLE
    user32.SetWinEventHook.argtypes = [wt.DWORD, wt.DWORD, wt.HMODULE,
                                      type(proc), wt.DWORD, wt.DWORD, wt.DWORD]
    user32.UnhookWinEvent.argtypes = [wt.HANDLE]
    installed = []
    for event in events:
        h = user32.SetWinEventHook(
            event, event, None, proc,
            0, 0, WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS)
        if h:
            _hook_refs.append(h)
            installed.append(h)
        else:
            log("窗口事件钩子 0x%X 注册失败，系统错误=%d" % (event, ctypes.get_last_error()))
    if not installed:
        raise OSError("所有窗口事件钩子注册失败，监听未启动")
    atexit.register(lambda: [user32.UnhookWinEvent(h) for h in installed])
    return proc


def pump_messages(timeout_ms=500):
    """等待事件/消息；返回 True 表示期间有消息"""
    user32 = ctypes.windll.user32
    rc = user32.MsgWaitForMultipleObjectsEx(
        0, None, timeout_ms, QS_ALLINPUT, MWMO_INPUTAVAILABLE)
    if rc == 0:  # WAIT_OBJECT_0：有消息待处理
        msg = wt.MSG()
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        return True
    return False


_mutex_refs = []


# ---------------- 全机查找/结束监听实例（跨目录兜底） ----------------
# 互斥量是全机唯一的，但 pid 文件只写在各自 exe 目录里：
# 若电脑上存在两份程序（如安装版 + 便携版），A 目录的 GUI 看不到 B 目录的 pid 文件。
# 因此所有"是否存在监听/停止监听"都必须能按进程名全机兜底。

_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
# 显式 restype：失败返回 None（默认 c_int 会把失败句柄 -1 误当有效值）
_KERNEL32.CreateToolhelp32Snapshot.restype = wt.HANDLE


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),   # ULONG_PTR
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        # 注意：真实 tlhelp32.h 里 pcPriClassBase 是 4 字节 LONG（不是 LONG_PTR）。
        # 实测 x64 原生 sizeof(PROCESSENTRY32W)=568；若按 8 字节算出 576，
        # Process32FirstW 会返回 ERROR_BAD_LENGTH(24) 导致枚举永远为空。
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _own_exe_path():
    buf = ctypes.create_unicode_buffer(1024)
    n = _KERNEL32.GetModuleFileNameW(None, buf, 1024)
    return buf.value if n else ""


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


def _terminate_pid(pid, expected_path):
    # Query and stop through one handle; a reused PID cannot switch the target.
    h = _KERNEL32.OpenProcess(0x1000 | 0x0001, False, pid)
    if not h:
        return False
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wt.DWORD(len(buf))
        if (not expected_path or not _KERNEL32.QueryFullProcessImageNameW(
                h, 0, buf, ctypes.byref(size)) or os.path.normcase(buf.value)
                != os.path.normcase(os.path.abspath(expected_path))):
            return False
        return bool(_KERNEL32.TerminateProcess(h, 0))
    finally:
        _KERNEL32.CloseHandle(h)


def _enum_listener_pids(exclude_own_file=True):
    """按映像名枚举全机的 atrust_autologin.exe 进程，返回 [(pid, exe_path)]。

    exclude_own_file=True 时排除与本进程同一 exe 文件的实例
    （onefile 的引导进程 + 自身），只返回「其它目录」的实例。
    """
    own = _own_exe_path().lower() if exclude_own_file else ""
    result = []
    snap = _KERNEL32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snap or snap == _INVALID_HANDLE_VALUE:
        return result
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _KERNEL32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == "atrust_autologin.exe":
                pid = int(entry.th32ProcessID)
                if pid != os.getpid():
                    path = _process_image_path(pid)
                    if own and path and path.lower() == own:
                        pass          # 自己这对 onefile 进程，跳过
                    else:
                        result.append((pid, path or None))
            ok = _KERNEL32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        _KERNEL32.CloseHandle(snap)
    return result


_LAST_REFUSE_MSG = ""   # 单实例拒绝详情（供双击场景的弹窗引用）


def ensure_single_instance():
    """防止重复启动导致同一窗口被填两次"""
    global _LAST_REFUSE_MSG
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wt.HANDLE
    handle = kernel32.CreateMutexW(None, True, "Global\\aTrustAutoLogin_SingleInstance")
    if ctypes.get_last_error() == 183:   # ERROR_ALREADY_EXISTS
        others = _enum_listener_pids()
        if others and others[0][1]:
            _LAST_REFUSE_MSG = "已运行的实例来自：%s" % others[0][1]
            log("另一个实例已在运行中，本次启动退出（来自 %s）。"
                "如需重启：先停止原监听，或结束 atrust_autologin.exe 进程。"
                % others[0][1])
        else:
            _LAST_REFUSE_MSG = ""
            log("另一个实例已在运行中，本次启动退出（如需重启请先关闭原窗口）")
        return False
    _mutex_refs.append(handle)
    return True


def test_mode(cfg):
    """校准辅助：输出当前 aTrust 窗口状态"""
    kw = cfg.get("window_title_keyword", "aTrust")
    min_size = cfg.get("min_client_size", [600, 400])
    all_wins = find_atrust_window(kw)          # 不过滤尺寸，全部列出
    ok_wins = find_atrust_window(kw, min_size)  # 通过尺寸门槛的
    print("标题含 %r 的窗口共 %d 个（其中 %d 个达到尺寸门槛 %s）："
          % (kw, len(all_wins), len(ok_wins), tuple(min_size)))
    for hwnd in all_wins:
        title = window_text(hwnd)
        cw, ch = get_client_size(hwnd)
        passed = hwnd in ok_wins
        print("  hwnd=%s 标题=%r 客户区=%dx%d %s"
              % (hwnd, title, cw, ch, "[会被处理]" if passed else "[已过滤]"))
        if passed:
            print("     按钮像素=%s 是否登录页=%s"
                  % (button_color_at(hwnd, cfg) or "无法取色",
                     on_login_page(hwnd, cfg)))
    if not ok_wins:
        print("\n当前没有达到尺寸门槛的窗口：要么 aTrust 没打开登录页，")
        print("要么 min_client_size 设得过大（可临时改小再看）。")
    print("\n提示：若『是否登录页』判断不准，用画图取色改 config.json 的 login_button_color。")
    print("若坐标点不准，把鼠标移到输入框上后运行 --probe 读取坐标。")


def probe_mode():
    """连续输出鼠标位置，方便确定坐标"""
    print("移动鼠标到目标位置，坐标每 0.5 秒刷新一次，Ctrl+C 结束：")
    try:
        while True:
            x, y = cursor_pos()
            print("鼠标: (%d, %d)  像素: %s" % (x, y, screen_pixel(x, y)), end="\r")
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n结束")


def find_button_in_bitmap(bmp, cfg):
    """在整张位图里全区域搜索登录按钮（不依赖任何预设坐标）。

    用于换机器后的自动校准：新设备的窗口尺寸、DPI 缩放通常都与本机不同，
    预设坐标会失效，靠这个函数直接把按钮的真实位置量出来。
    返回 (中心x, 中心y, 宽, 高)；找不到返回 None。
    """
    from collections import deque
    max_area = int(cfg.get("max_button_area", 60000))
    W, H = bmp.width, bmp.height
    seen = bytearray(W * H)
    best = None
    for sy0 in range(0, H, 2):
        for sx0 in range(0, W, 2):
            i = sy0 * W + sx0
            if seen[i] or not _is_button_blue(bmp.get(sx0, sy0)):
                continue
            seen[i] = 1
            q = deque([(sx0, sy0)])
            left = right = sx0
            top = bottom = sy0
            area = 0
            overflow = False
            while q:
                x, y = q.popleft()
                area += 1
                if x < left: left = x
                if x > right: right = x
                if y < top: top = y
                if y > bottom: bottom = y
                for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if 0 <= nx < W and 0 <= ny < H:
                        ni = ny * W + nx
                        if not seen[ni] and _is_button_blue(bmp.get(nx, ny)):
                            seen[ni] = 1
                            q.append((nx, ny))
                if area > max_area:      # 大片蓝色不是按钮，放弃这块
                    overflow = True
                    break
            if overflow:
                continue
            bw, bh = right - left + 1, bottom - top + 1
            if not (120 <= bw <= 900 and 20 <= bh <= 200):
                continue
            cnt = tot = 0
            for yy in range(top, bottom + 1, 2):
                for xx in range(left, right + 1, 2):
                    tot += 1
                    if _is_button_blue(bmp.get(xx, yy)):
                        cnt += 1
            if tot == 0 or cnt < tot * 0.5:
                continue
            cand = (bw * bh, (left + right) / 2.0, (top + bottom) / 2.0, bw, bh)
            if best is None or cand[0] > best[0]:
                best = cand
    if not best:
        return None
    return best[1], best[2], best[3], best[4]


def calibrate_mode(cfg, preview_only=False):
    """换机器 / 换分辨率 / 换 DPI 后的自动校准。

    把 aTrust 打开到登录页，运行一次即可自动量出按钮位置、各控件坐标
    和按钮主色，并直接写回 config.json —— 不需要手工填坐标。
    """
    print("=== aTrust 自动校准（换机器后跑一次即可）===\n")
    print("请先把 aTrust 打开到【登录页】，然后回到本窗口按回车继续...")
    try:
        input()
    except Exception:
        pass

    kw = cfg.get("window_title_keyword", "aTrust")
    wins = find_atrust_window(kw, (300, 200), require_visible=True)
    if not wins:
        # 少数机器上 aTrust 主窗口的 IsWindowVisible 会是 0（最小化到托盘、
        # 或被 DWM 判定为非激活状态）。这里用宽松条件再找一次：只要窗口存在、
        # 没被 DWM 隐藏、尺寸达标就认。校准是人工在场的动作，风险可控。
        wins = find_atrust_window(kw, (300, 200), require_visible=False)
        if wins:
            print("（提示：窗口未报告为可见状态，已按宽松条件继续校准）")
    if not wins:
        print("\n未找到 aTrust 窗口。请确认：")
        print("  1) aTrust 已打开并停在登录页")
        print("  2) 窗口标题包含 '%s'" % kw)
        print("\n当前标题含 '%s' 的窗口：" % kw)
        for r in list_windows_by_keyword(kw):
            print("  hwnd=%-9s %-24s class=%-22s 可见=%s 最小化=%s 本工具=%s 客户区=%dx%d"
                  % (r["hwnd"], r["title"][:24], r["class"][:22],
                     r["visible"], r["iconic"], r["own"],
                     r["size"][0], r["size"][1]))
        return

    # aTrust 是 CEF 应用，本体窗口类名固定为 Chrome_WidgetWin_1。
    # 09-09 教训：面积最大的候选可能是别的窗口（如今已按映像名/标题排除
    # 本工具套件，这里再加一道类名保险），量错对象写出的坐标全是毒数据。
    real = [h for h in wins if window_class(h).lower() == "chrome_widgetwin_1"
            and trusted_window_process(h, cfg)]
    if not real:
        print("\n候选窗口里没有身份可信的 aTrust 本体，已取消校准；请先检测并绑定客户端：")
        for h in wins:
            cw, ch = get_client_size(h)
            print("  hwnd=%-9s %-28s class=%-24s 客户区=%dx%d"
                  % (h, (window_text(h) or "?")[:26], window_class(h)[:22], cw, ch))
        return
    hwnd = real[0]
    target_pid = window_pid(hwnd)
    activate_window(hwnd)
    time.sleep(1.2)

    cw, ch = get_client_size(hwnd)
    ox, oy = window_client_origin(hwnd)
    if not target_pid or window_pid(hwnd) != target_pid or not trusted_window_process(hwnd, cfg):
        print("校准目标身份已变化，已取消校准")
        return
    print("\n校准目标窗口: '%s' class=%s 客户区=%dx%d"
          % ((window_text(hwnd) or "?")[:30], window_class(hwnd), cw, ch))
    bmp = grab_screen(ox, oy, cw, ch)
    if bmp is None:
        print("截图失败（窗口可能被完全遮挡或在屏幕外）")
        return

    print("正在全图搜索登录按钮...")
    t0 = time.perf_counter()
    found = find_button_in_bitmap(bmp, cfg)
    dt = (time.perf_counter() - t0) * 1000
    if not found:
        print("未找到登录按钮（耗时 %.0f ms）。可能原因：" % dt)
        print("  - 当前不在登录页（已登录，或在其他页面）")
        print("  - 按钮颜色与预期差异大，可先用 --probe 取色后改 login_button_color")
        return

    bx, by, bw, bh = found
    print("找到按钮: 中心=(%.0f, %.0f)  尺寸=%dx%d  (耗时 %.0f ms)" % (bx, by, bw, bh, dt))
    if bw < 200:
        # 设计按钮宽 511，合法缩放一般不低于 250；实测 150 正是校准到
        # 本工具界面按钮时的尺寸。拒绝写入，防止毒坐标污染配置。
        print("\n按钮宽度 %dpx 远小于合理范围（设计值 511 的缩放一般 ≥250），" % bw)
        print("多半框到了其他蓝色元素（例如本工具自己的界面按钮）。本次不写入配置。")
        print("请确认：aTrust 登录页完整可见、没有被其他窗口遮挡，再重新校准。")
        return

    # 按钮主色：在按钮内取样取众数，避开中央的白色文字
    from collections import Counter
    cnt = Counter()
    for yy in range(int(by - bh / 4), int(by + bh / 4), 2):
        for xx in range(int(bx - bw / 3), int(bx + bw / 3), 2):
            px = bmp.get(xx, yy)
            if _is_button_blue(px):
                cnt[px] += 1
    color = list(cnt.most_common(1)[0][0]) if cnt else cfg.get("login_button_color")

    scale = bw / DESIGN_BUTTON_WIDTH if DESIGN_BUTTON_WIDTH else 1.0
    pts = {k: [int(round(bx + off[0] * scale)), int(round(by + off[1] * scale))]
           for k, off in DESIGN_OFFSETS.items()}

    print("\n推算出的控件坐标（客户区坐标）：")
    for k in ("username", "password", "checkbox", "login_button"):
        print("  %-13s (%d, %d)" % (k, pts[k][0], pts[k][1]))
    print("按钮主色: RGB%s" % (color,))
    print("缩放因子: %.3f（相对设计按钮宽 %.0f）" % (scale, DESIGN_BUTTON_WIDTH))

    proposed = copy.deepcopy(cfg)
    proposed["coords"]["design_size"] = [cw, ch]
    for k, v in pts.items():
        proposed["coords"][k] = v
    proposed["login_button_color"] = color
    if preview_only:
        print("ATRUST_CALIBRATION=" + json.dumps({"coords": proposed["coords"],
              "login_button_color": color}, ensure_ascii=True))
        print("校准结果已生成预览，尚未保存。请返回配置界面确认。")
        return
    try:
        save_config(CONFIG_PATH, proposed)
        print("\n已写入 config.json（账号密码保持不变）")
        print("现在可以启动监听了。")
    except Exception as e:
        print("\n写入配置失败: %s" % e)


def _is_admin():
    """判断当前是否以管理员权限运行"""
    try:
        return bool(ctypes.WinDLL("shell32", use_last_error=True).IsUserAnAdmin())
    except Exception:
        return False


def doctor_mode(cfg):
    """环境自检：把工具搬到新机器后，先跑这个确认各项能力是否可用"""
    print("=== %s · 环境自检 ===\n" % APP_NAME)
    ok = True

    print("[1] 运行环境")
    print("    Python     : %s" % sys.version.split()[0])
    print("    解释器     : %s" % sys.executable)
    print("    工具目录   : %s" % SCRIPT_DIR)
    try:
        import platform
        print("    系统       : %s %s" % (platform.release(), platform.machine()))
    except Exception:
        pass
    if sys.version_info < (3, 6):
        print("    [警告] Python 版本偏低，建议 3.6 及以上")
        ok = False

    print("\n[2] DPI 与分辨率（跨设备迁移最容易出问题的地方）")
    print("    DPI 感知   : %s" % ("已启用" if DPI_AWARE else "未启用"))
    try:
        _GDI32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        hdc = _USER32.GetDC(None)
        if hdc:
            dpi = _GDI32.GetDeviceCaps(hdc, 88)          # LOGPIXELSX
            _USER32.ReleaseDC(None, hdc)
            print("    系统 DPI   : %d（约 %.0f%% 缩放）" % (dpi, dpi / 96.0 * 100))
    except Exception:
        pass
    sw, sh = screen_size()
    print("    屏幕分辨率 : %dx%d" % (sw, sh))
    if not DPI_AWARE:
        print("    [警告] DPI 感知未生效，在非 100%% 缩放的屏幕上点击会整体偏移")
        ok = False

    print("\n[3] 权限")
    admin = _is_admin()
    print("    管理员权限 : %s" % ("是" if admin else "否"))
    if not admin:
        print("    提示：如果 aTrust 是以管理员身份运行的，本工具也必须用管理员")
        print("          权限启动，否则 Windows 的 UIPI 会拦住抢焦点和模拟输入，")
        print("          表现为「日志显示已点击，但输入框没反应」。")

    print("\n[4] 核心能力")
    n = [0]
    def _count(h):
        n[0] += 1
        return True
    try:
        enum_windows(_count)
        print("    窗口枚举   : OK（%d 个顶层窗口）" % n[0])
    except Exception as e:
        print("    窗口枚举   : 失败 - %s" % e)
        ok = False

    bmp = grab_screen(0, 0, 4, 4)
    print("    屏幕截图   : %s" % ("OK" if bmp else "失败"))
    if not bmp:
        ok = False

    px = screen_pixel(1, 1)
    print("    屏幕取色   : %s" % ("OK RGB%s" % (px,) if px else "失败"))
    if not px:
        ok = False

    print("    剪贴板     : 无需使用（账号密码通过 Unicode 输入，不改写剪贴板）")

    try:
        _USER32.SendInput(0, None, ctypes.sizeof(INPUT))
        si_ok = True
    except Exception:
        si_ok = False
    print("    模拟输入   : %s" % ("OK" if si_ok else "不可用"))
    if not si_ok:
        ok = False

    print("\n[5] aTrust 窗口")
    kw = cfg.get("window_title_keyword", "aTrust")
    gate = cfg.get("min_client_size", [550, 300])
    rows = list_windows_by_keyword(kw)
    print("    标题含 '%s' 的窗口：%d 个" % (kw, len(rows)))
    for r in rows:
        cw, chh = r["size"]
        if r["own"]:
            mark = "本工具自己的窗口，已排除"
        elif any(r["class"].lower() == c for c in _EXCLUDE_CLASSES):
            mark = "控制台/资源管理器，已排除"
        elif r["iconic"]:
            mark = "已最小化，已排除"
        elif not r["visible"]:
            mark = "未报告可见，已排除"
        elif cw < gate[0] or chh < gate[1]:
            mark = "尺寸不足(<%dx%d)，已过滤" % (gate[0], gate[1])
        else:
            mark = "✓ 会被处理"
        print("      hwnd=%-9s %dx%-5d %-26s class=%-20s %s"
              % (r["hwnd"], cw, chh, repr(r["title"][:22]),
                 r["class"][:20], mark))
    if not rows:
        print("    当前没有（aTrust 未启动时属正常，不影响使用）")

    print("\n[6] 配置")
    print("    配置文件   : %s" % CONFIG_PATH)
    print("    账号       : %s" % (_mask_account(cfg.get("username"))))
    has_pw = bool(get_password(cfg))
    print("    密码       : %s" % ("已配置" if has_pw else "（未填写）"))
    ds = cfg["coords"]["design_size"]
    print("    坐标基准   : %dx%d" % (ds[0], ds[1]))
    if not cfg.get("username") or not has_pw:
        print("    [提示] 账号或密码未填，检测到登录页时会跳过自动登录")

    # 用第一个通过全部条件的窗口与坐标基准对比
    usable = [r for r in rows
              if r["visible"] and not r["iconic"] and not r["own"]
              and not any(r["class"].lower() == c for c in _EXCLUDE_CLASSES)
              and r["size"][0] >= gate[0] and r["size"][1] >= gate[1]]
    if usable:
        target = usable[0]["size"]
        if ds[0] and (abs(target[0] - ds[0]) > 40 or abs(target[1] - ds[1]) > 40):
            print("    [提示] 当前窗口 %dx%d 与坐标基准 %dx%d 差异较大，"
                  % (target[0], target[1], ds[0], ds[1]))
            print("           建议在登录页状态下跑一次 --calibrate 重新校准")
    elif rows and ds[0]:
        print("    [提示] 没有找到可处理的 aTrust 窗口，无法比对坐标基准。")
        print("           aTrust 打开到登录页后再跑一次本命令。")

    extra = [r for r in rows if r["own"]
             or any(r["class"].lower() == c for c in _EXCLUDE_CLASSES)]
    if extra:
        print("    [提示] 有 %d 个非 aTrust 窗口标题也含 '%s'（例如本工具的控制台、"
              % (len(extra), kw))
        print("           资源管理器停在 aTrust 安装目录）。已按窗口类名自动排除，")
        print("           不会误操作；若想更保险，可把 window_title_keyword 改精确些。")

    print("\n[7] 图形界面（可选，不影响命令行监听）")
    try:
        import tkinter
        print("    tkinter    : 可用（版本 %s）" % tkinter.TkVersion)
    except Exception:
        print("    tkinter    : 不可用 —— 配置界面打不开，但后台监听不受影响。")
        print("                 需要界面的话，重装 Python 时勾选 'tcl/tk and IDLE'。")

    print("\n=== %s ===" % ("关键能力全部正常" if ok else "存在异常，请处理上面标记 [警告] 的项目"))


def selftest_mode(cfg):
    """资源安全自检：确认限流生效，并量出各项操作的真实开销"""
    global _last_detect_ts
    print("=== %s · 资源安全自检 ===\n" % APP_NAME)

    print("[1] 资源保护配置")
    for k in ("min_detect_interval", "max_detects_per_minute", "cheap_check_first",
              "watch_object_show", "search_radius", "max_button_area",
              "max_screenshots_per_sec", "startup_delay"):
        print("    %-24s = %s" % (k, cfg.get(k)))

    print("\n[2] 廉价单点取色开销（每个事件都会先跑这一步）")
    wins = find_atrust_window(cfg.get("window_title_keyword", "aTrust"),
                              cfg.get("min_client_size", [550, 300]))
    if wins:
        ts = []
        for _ in range(20):
            t0 = time.perf_counter()
            button_color_at(wins[0], cfg)
            ts.append((time.perf_counter() - t0) * 1000)
        print("    平均 %.3f ms   最大 %.3f ms   （20 次）" % (sum(ts) / len(ts), max(ts)))
    else:
        print("    跳过：当前没有达标的 aTrust 窗口")

    print("\n[3] 图像识别最坏开销（合成全蓝极端图，逼算法跑满）")
    try:
        W, H = 560, 440
        im = Bitmap(W, H)
        for y in range(H):
            for x in range(W):
                im.set(x, y, (30, 110, 250))
        t0 = time.perf_counter()
        r = _locate_button_in_image(im, 280, 220, cfg)
        dt = (time.perf_counter() - t0) * 1000
        print("    单次 %.0f ms   结果=%s" % (dt, "找到" if r else "未找到（已受上限保护，未失控）"))
    except Exception as e:
        print("    跳过：%s" % e)

    print("\n[4] 限流模拟：连续 30 个事件会真正执行几次检测")
    _last_detect_ts = 0.0
    del _detect_stamps[:]
    passed = sum(1 for _ in range(30) if _allow_detect(cfg))
    print("    30 个连续事件 -> 实际检测 %d 次，其余 %d 次被限流丢弃"
          % (passed, 30 - passed))

    print("\n[5] 截图限流（连续请求 10 次）")
    del _shot_stamps[:]
    allowed = sum(1 for _ in range(10) if _screenshot_allowed(cfg))
    print("    10 次请求 -> 放行 %d 次（每秒上限 %s 次）"
          % (allowed, cfg.get("max_screenshots_per_sec", 2)))

    print("\n结论：廉价检查应在 1ms 内；若上面的数值明显偏大，或限流没拦住，请告诉我。")


def encode_helper():
    """Legacy migration helper without putting a password in argv/history."""
    if len(sys.argv) > 2:
        print("为避免密码进入命令行历史，请不要把密码作为参数传入；"
              "请仅运行 --encode 后在隐藏提示中输入。")
        return
    try:
        text = getpass.getpass("旧配置密码（仅用于生成迁移值，base64 不是加密）: ")
    except (EOFError, getpass.GetPassWarning):
        print("无法安全读取密码；未生成任何值。")
        return
    print(base64.b64encode(text.encode("utf-8")).decode("ascii"))


def stop_running_instance():
    """结束已在运行的后台监听。

    优先读本目录 atrust.pid 与身份记录（映像路径 + 创建时间）；
    若本目录没有记录但其它目录的实例在全机运行（互斥量全机唯一），
    打包版跨目录实例按枚举到的完整映像路径复核后结束。
    """
    stopped = False

    if os.path.exists(PID_FILE):
        try:
            pid = int(open(PID_FILE, encoding="utf-8").read().strip())
        except Exception:
            print("atrust.pid 内容无效，已删除")
            try:
                os.remove(PID_FILE)
            except OSError:
                pass
            pid = None

        if pid is not None:
            if matches_identity(PID_FILE, pid, terminate=True):
                stopped = True
                print("已结束已核验的后台监听（pid %d）" % pid)
                remove_identity(PID_FILE, pid)
                try:
                    os.remove(PID_FILE)
                except OSError:
                    pass
            else:
                # 旧版本只写整数 PID：不得以 python.exe 名称推定它仍是监听。
                expected = os.path.join(SCRIPT_DIR, "atrust_autologin.exe")
                if _process_image_path(pid).lower() == expected.lower() and _terminate_pid(pid, expected):
                    stopped = True
                    print("已结束本目录后台监听（pid %d）" % pid)
                else:
                    print("pid %d 身份无法核验，未终止；旧版源码监听请在原终端手动停止" % pid)

    if not stopped:
        # 本目录没有记录（或记录失效），但互斥量是全机的：
        # 其它目录的实例（如便携版）也要能停掉
        others = _enum_listener_pids()
        for pid, path in others:
            if path and _terminate_pid(pid, path):
                stopped = True
                print("已结束后台监听（pid %d，来自 %s）" % (pid, path or "未知目录"))
            else:
                print("结束 pid %d 失败（权限不足？可能需以管理员运行）" % pid)

    if not stopped:
        print("没有正在运行的后台监听")


def _toast(title, text, warn=False):
    """双击启动时的可见反馈（--quiet/--autostart/管道调用时不弹）。

    MessageBox 会阻塞调用线程，必须放独立线程；daemon 线程不拖慢进程退出。
    """
    def _show():
        try:
            flags = 0x30 if warn else 0x40   # MB_ICONWARNING / MB_ICONINFORMATION
            _USER32.MessageBoxW(0, text, title, flags)
        except Exception:
            pass
    threading.Thread(target=_show, daemon=True).start()


def _doubleclick_feedback():
    """是否以「用户双击」方式启动：无 --quiet/--autostart，且原始句柄为空。

    noconsole exe 双击 → stdout/stderr 原始为 None（模块加载时已被重定向到
    日志，所以只能用加载前记录的 _STDOUT_WAS_NONE 判断）；GUI/CLI 拉起带
    --quiet；脚本管道调用 stdout 非 None。三者都排除后才弹提示。
    """
    args = sys.argv[1:]
    if "--quiet" in args or "--autostart" in args:
        return False
    return _STDOUT_WAS_NONE


def main():
    args = sys.argv[1:]
    quiet = not _doubleclick_feedback()
    if args and args[0] == "--encode":
        encode_helper()
        return
    if args and args[0] == "--stop":
        stop_running_instance()
        return

    os.makedirs(SCRIPT_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        save_config(CONFIG_PATH, DEFAULT_CONFIG)
        log("已生成默认配置 config.json，请填写账号密码后重新运行")

    cfg = load_config()

    if args and args[0] == "--test":
        test_mode(cfg)
        return
    if args and args[0] == "--probe":
        probe_mode()
        return
    if args and args[0] == "--selftest":
        selftest_mode(cfg)
        return
    if args and args[0] == "--calibrate":
        calibrate_mode(cfg)
        return
    if args and args[0] == "--calibrate-preview":
        calibrate_mode(cfg, preview_only=True)
        return
    if args and args[0] == "--doctor":
        doctor_mode(cfg)
        return

    if not ensure_single_instance():
        if not quiet:
            _toast(APP_NAME,
                   "监听已经在运行了，无需重复启动。\n\n%s\n\n"
                   "如需重启：先用配置界面的「停止监听」按钮，"
                   "或运行 atrust_autologin.exe --stop。"
                   % (_LAST_REFUSE_MSG or "（后台监听以无窗口方式驻留，本程序不会弹出第二个窗口）"),
                   warn=True)
        return
    write_pid()

    global _skipped
    install_hooks(cfg)
    dump_startup_diag(cfg, args)
    log("%s v%s 已启动（事件驱动模式，空闲时 0%% CPU）" % (APP_NAME, APP_VERSION))
    log("正在等待 aTrust 窗口激活事件...（无窗口后台驻留；"
        "停止请用 GUI 的「停止监听」或 --stop 参数）")

    if not quiet:
        # 双击启动的可见反馈：否则用户会以为「打开没反应」
        _toast(APP_NAME,
               "监听已在后台运行（pid %d），本程序没有窗口。\n\n"
               "检测到 aTrust 登录页时会自动填写账号密码。\n"
               "空闲时 0%% CPU，关机/重启前无需任何操作。\n\n"
               "停止方法：配置界面「停止监听」按钮，\n"
               "或运行：atrust_autologin.exe --stop\n"
               "（开机自启与界面拉起时不会弹此提示）" % os.getpid())

    # 启动保护：开机自启时，系统/显卡驱动/桌面往往还没就绪，此时就去抢焦点、
    # 截图、模拟输入风险很高。startup_delay 以「开机时刻」为基准：等到开机满
    # N 秒才开始监听（GetTickCount64 即系统启动以来的毫秒数）。仅 --autostart
    # （开机自启）时生效；手动/界面启动立即监听，不被延迟。等待期间照常泵消息，
    # 否则系统可能判定钩子线程无响应而直接卸载钩子。
    sd = float(cfg.get("startup_delay", 0) or 0)
    if sd > 0 and "--autostart" in args:
        _g = ctypes.windll.kernel32.GetTickCount64
        _g.restype = ctypes.c_ulonglong       # 不设 restype 会被截成 32 位有符号数
        uptime = _g() / 1000.0
        wait = sd - uptime
        if wait > 0:
            log("开机启动保护：已开机 %.0f 秒，将在开机满 %.0f 秒后开始监听（再等 %.0f 秒）"
                % (uptime, sd, wait))
            end = time.monotonic() + wait
            while time.monotonic() < end:
                pump_messages(500)
            log("开机启动保护结束，开始监听")
        else:
            log("开机启动保护：开机已满 %.0f 秒，直接开始监听" % sd)
    elif sd > 0:
        log("startup_delay=%.0f 秒仅对开机自启生效（本次为手动/界面启动，立即监听）" % sd)

    # 启动时先扫一次：如果脚本启动时登录页已经开着，也一并处理
    for hwnd in find_atrust_window(cfg.get("window_title_keyword", "aTrust"),
                                cfg.get("min_client_size", [600, 400])):
        _queue_event(hwnd)

    last_scan = time.monotonic()
    last_beat = time.monotonic()
    previous_enabled = bool(cfg.get("enabled", True))
    last_wall = time.time()
    last_mono = time.monotonic()
    try:
        tray = _start_listener_tray()
    except (OSError, AttributeError) as exc:
        log("托盘未能创建（%s）；监听继续运行，可通过配置界面停止" % type(exc).__name__)
        tray = None
    while tray is None or not tray.stopping:
        if time.monotonic() - last_beat >= 600:
            # 每 10 分钟一次心跳：日志里若只有心跳没有事件行，
            # 说明钩子没收到 aTrust 窗口事件（标题/门槛问题一目了然）
            last_beat = time.monotonic()
            log("心跳: 监听中（累计候选事件=%d 待处理=%d）"
                % (_event_count, len(_pending)))
        if _pending:
            # 合并去重：同一批事件里同一个窗口只处理一次。
            # 否则 aTrust 启动时的事件风暴会被放大成上百次「截图+图像识别」。
            batch = _pending[:]
            del _pending[:]
            seen = set()
            for hwnd in batch:
                if hwnd in seen:
                    continue
                seen.add(hwnd)
                handle_event(hwnd, load_config())
            if _skipped:
                log("（已合并并跳过 %d 个重复/过密事件，以保护系统资源）" % _skipped)
                _skipped = 0

        cfg = load_config()
        current_wall = time.time()
        cfg, _resumed = _expire_timed_pause(cfg, now=current_wall)
        _process_login_result_checks()
        _refresh_submitted_targets(cfg)
        previous_enabled = _config_enabled_transition(previous_enabled, cfg)
        if tray:
            tray.update(previous_enabled)
        current_mono = time.monotonic()
        if _clock_resume_detected(last_wall, last_mono, current_wall, current_mono):
            log("检测到系统从睡眠或休眠恢复")
            _queue_visible_windows(cfg, "系统恢复后补查")
        last_wall, last_mono = current_wall, current_mono
        fb = int(cfg.get("fallback_scan_interval", 0) or 0)
        if fb > 0 and time.monotonic() - last_scan >= fb:
            last_scan = time.monotonic()
            for hwnd in find_atrust_window(cfg.get("window_title_keyword", "aTrust"),
                                cfg.get("min_client_size", [600, 400])):
                _queue_event(hwnd)

        pump_messages(500)
    if tray:
        tray.close()
    log("已通过托盘退出监听")


if __name__ == "__main__":
    main()
