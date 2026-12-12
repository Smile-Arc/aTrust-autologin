"""Native Windows notification icon and session/power notifications (stdlib only)."""
import ctypes
from ctypes import wintypes as wt
import os
from app_metadata import APP_NAME


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WindowClass(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("proc", WNDPROC), ("extra", ctypes.c_int),
                ("window_extra", ctypes.c_int), ("instance", wt.HINSTANCE),
                ("icon", wt.HICON), ("cursor", wt.HANDLE), ("background", wt.HBRUSH),
                ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR)]


class NotifyData(ctypes.Structure):
    _fields_ = [("size", wt.DWORD), ("window", wt.HWND), ("identifier", wt.UINT),
                ("flags", wt.UINT), ("callback", wt.UINT), ("icon", wt.HICON),
                ("tip", wt.WCHAR * 128), ("state", wt.DWORD), ("state_mask", wt.DWORD),
                ("info", wt.WCHAR * 256), ("version", wt.UINT),
                ("info_title", wt.WCHAR * 64), ("info_flags", wt.DWORD),
                ("guid", ctypes.c_byte * 16), ("balloon_icon", wt.HICON)]


class ListenerTray:
    def __init__(self, command, resume_check, log, icon_path=None):
        self.command, self.resume_check, self.log = command, resume_check, log
        self.stopping = False
        self.window = None
        self.icon = None
        self.session_registered = False
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
        signatures = (
            (self.user, "RegisterClassW", [ctypes.POINTER(WindowClass)], wt.ATOM),
            (self.user, "UnregisterClassW", [wt.LPCWSTR, wt.HINSTANCE], wt.BOOL),
            (self.user, "CreateWindowExW", [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
             ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU,
             wt.HINSTANCE, ctypes.c_void_p], wt.HWND),
            (self.user, "DefWindowProcW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], ctypes.c_ssize_t),
            (self.user, "DestroyWindow", [wt.HWND], wt.BOOL),
            (self.user, "CreatePopupMenu", [], wt.HMENU),
            (self.user, "AppendMenuW", [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR], wt.BOOL),
            (self.user, "TrackPopupMenu", [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int,
             ctypes.c_int, wt.HWND, ctypes.c_void_p], wt.UINT),
            (self.user, "DestroyMenu", [wt.HMENU], wt.BOOL),
            (self.user, "SetForegroundWindow", [wt.HWND], wt.BOOL),
            (self.user, "PostMessageW", [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
            (self.user, "GetCursorPos", [ctypes.POINTER(wt.POINT)], wt.BOOL),
            (self.user, "LoadImageW", [wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
             ctypes.c_int, ctypes.c_int, wt.UINT], wt.HANDLE),
            (self.user, "DestroyIcon", [wt.HICON], wt.BOOL),
            (self.user, "RegisterWindowMessageW", [wt.LPCWSTR], wt.UINT),
            (self.kernel, "GetModuleHandleW", [wt.LPCWSTR], wt.HMODULE),
            (self.shell, "Shell_NotifyIconW", [wt.DWORD, ctypes.POINTER(NotifyData)], wt.BOOL),
            (self.wts, "WTSRegisterSessionNotification", [wt.HWND, wt.DWORD], wt.BOOL),
            (self.wts, "WTSUnRegisterSessionNotification", [wt.HWND], wt.BOOL),
        )
        for api, name, args, result in signatures:
            function = getattr(api, name)
            function.argtypes, function.restype = args, result
        self.callback = WNDPROC(self._dispatch)
        self.class_name = "aTrustListenerTray_%d" % os.getpid()
        self.instance = self.kernel.GetModuleHandleW(None)
        self.taskbar_created = self.user.RegisterWindowMessageW("TaskbarCreated")
        self.definition = WindowClass(proc=self.callback, instance=self.instance, name=self.class_name)
        if not self.user.RegisterClassW(ctypes.byref(self.definition)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.data = NotifyData(size=ctypes.sizeof(NotifyData), identifier=1,
                               flags=1 | 2 | 4, callback=0x8001)
        try:
            self.window = self.user.CreateWindowExW(0, self.class_name, "aTrust listener", 0,
                                                    0, 0, 0, 0, None, None, self.instance, None)
            if not self.window:
                raise ctypes.WinError(ctypes.get_last_error())
            if icon_path:
                self.icon = self.user.LoadImageW(None, icon_path, 1, 0, 0, 0x10 | 0x40)
            self.data.window, self.data.icon = self.window, self.icon
            self.data.tip = APP_NAME + " · 监听中"
            self._add_icon()
            self.session_registered = bool(self.wts.WTSRegisterSessionNotification(self.window, 0))
        except Exception:
            self.close()
            raise

    def _add_icon(self):
        if not self.shell.Shell_NotifyIconW(0, ctypes.byref(self.data)):
            raise ctypes.WinError(ctypes.get_last_error())

    def _dispatch(self, hwnd, message, wparam, lparam):
        try:
            if message == 0x8001:
                if lparam == 0x203:  # WM_LBUTTONDBLCLK
                    self.command("open")
                elif lparam in (0x205, 0x7B):
                    self._menu()
                return 0
            if message == 0x218 and wparam in (7, 18):  # resume from suspend
                self.resume_check("系统恢复")
                return 1
            if message == 0x2B1 and wparam == 8:  # WTS_SESSION_UNLOCK
                self.resume_check("电脑解锁")
                return 0
            if self.taskbar_created and message == self.taskbar_created:
                self._add_icon()
                return 0
        except Exception as exc:
            self.log("托盘操作未完成（%s）" % type(exc).__name__)
        return self.user.DefWindowProcW(hwnd, message, wparam, lparam)

    def _menu(self):
        menu = self.user.CreatePopupMenu()
        if not menu:
            return
        actions = {1: "open", 2: "pause600", 3: "pause1800", 4: "resume", 5: "stop"}
        try:
            for identifier, label in ((1, "打开配置"), (2, "暂停自动登录 10 分钟"),
                                      (3, "暂停自动登录 30 分钟"), (4, "恢复自动登录"),
                                      (5, "退出监听")):
                self.user.AppendMenuW(menu, 0, identifier, label)
            point = wt.POINT()
            self.user.GetCursorPos(ctypes.byref(point))
            self.user.SetForegroundWindow(self.window)
            chosen = self.user.TrackPopupMenu(menu, 0x100 | 2, point.x, point.y,
                                              0, self.window, None)
            self.user.PostMessageW(self.window, 0, 0, 0)
            if chosen in actions:
                self.command(actions[chosen])
        finally:
            self.user.DestroyMenu(menu)

    def update(self, enabled):
        tip = APP_NAME + " · " + ("自动登录已启用" if enabled else "自动登录已暂停")
        if self.data.tip != tip:
            self.data.tip = tip
            self.shell.Shell_NotifyIconW(1, ctypes.byref(self.data))

    def close(self):
        if self.window:
            self.shell.Shell_NotifyIconW(2, ctypes.byref(self.data))
            if self.session_registered:
                self.wts.WTSUnRegisterSessionNotification(self.window)
            self.user.DestroyWindow(self.window)
            self.window = None
        if self.icon:
            self.user.DestroyIcon(self.icon)
            self.icon = None
        self.user.UnregisterClassW(self.class_name, self.instance)
