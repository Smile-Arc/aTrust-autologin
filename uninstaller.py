# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手 · 卸载程序（零第三方依赖，tkinter）

交互模式：双击 uninstall.exe（或从「应用和功能」进入）
静默模式：uninstall.exe /S   （不弹窗，全部移除，供脚本/测试使用）

执行内容：
1. 核验程序路径后停止本安装目录内的后台监听和配置器
2. 删除 HKCU Run 开机自启项、Uninstall 注册表项（从「应用和功能」消失）
3. 删除桌面 / 开始菜单快捷方式（含旧便携版的自启快捷方式）
4. 删除程序文件；config.json（含账号密码）默认一并删除，可勾选保留
5. 退出后延迟删除 uninstall.exe 自身，仅在目录已空时移除目录
"""
import os
import base64
import queue
import subprocess
import sys
import threading
import tempfile
import tkinter as tk
from tkinter import ttk, messagebox
import winreg

from process_control import stop_processes_in_directory

APP_NAME = "aTrust 自动登录助手"
APP_VERSION = "1.2.0"
UNINSTALL_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\aTrustAutoLogin"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "aTrustAutoLogin"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

KEEP_SELF = "uninstall.exe"
OWNED_FILES = (
    "atrust_autologin.exe", "config_gui.exe", "config_cli.exe",
    "atrust.pid", "atrust.pid.identity", "config_gui.pid", "atrust.log", "atrust.log.1",
)


def installation_target():
    """卸载仅针对打包的安装目录；源码运行绝不能指向 Python 目录。"""
    if not getattr(sys, "frozen", False):
        raise RuntimeError("源码模式不执行卸载；请运行安装目录中的 uninstall.exe。")
    if os.path.basename(sys.executable).lower() != KEEP_SELF:
        raise RuntimeError("卸载程序名称无效，拒绝执行。")
    target = os.path.dirname(os.path.realpath(sys.executable))
    if os.path.dirname(target) == target:
        raise RuntimeError("不能以磁盘根目录作为卸载目录。")
    return target


def is_silent():
    for a in sys.argv[1:]:
        if a.lower() in ("/s", "/u", "--silent", "-s", "--uninstall"):
            return True
    return False


def shell_folder(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
                            0, winreg.KEY_READ) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except OSError:
        return None


def stop_all(target, progress=None):
    """只停本安装目录的程序，不执行其中程序或全局按名称结束。"""
    if progress:
        progress(5, "停止正在运行的后台监听…")
    stop_processes_in_directory(target,
                                ("atrust_autologin.exe", "config_gui.exe", "config_cli.exe"))


def cleanup_registry(progress=None):
    if progress:
        progress(30, "清除开机自启与卸载注册项…")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, RUN_VALUE_NAME)
    except OSError:
        pass
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG)
    except OSError:
        pass


def cleanup_shortcuts(target, progress=None):
    if progress:
        progress(45, "删除快捷方式…")
    names = [APP_NAME + ".lnk", "卸载 " + APP_NAME + ".lnk"]
    for folder in (shell_folder("Desktop"), shell_folder("Programs"),
                   os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")):
        if not folder:
            continue
        for n in names:
            try:
                p = os.path.join(folder, n)
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass


def remove_files(target, delete_config, progress=None):
    if progress:
        progress(65, "删除程序文件…")
    names = OWNED_FILES + (("config.json",) if delete_config else ())
    for name in names:
        p = os.path.join(target, name)
        try:
            os.remove(p)
        except FileNotFoundError:
            pass


def self_sweep(target):
    """等待自身退出后只删除自身，并尝试删除空目录；不递归清理。"""
    quote = lambda value: "'" + value.replace("'", "''") + "'"
    own_exe = os.path.join(target, KEEP_SELF)
    script = (
        "$ErrorActionPreference='Stop';"
        "try { Wait-Process -Id %d -Timeout 300 -ErrorAction Stop } "
        "catch { if (Get-Process -Id %d -ErrorAction SilentlyContinue) { exit 1 } };"
        "for ($attempt=0; $attempt -lt 12; $attempt++) {"
        "try { Remove-Item -LiteralPath %s -Force -ErrorAction Stop; break } "
        "catch { Start-Sleep -Seconds 1 } };"
        "try { [System.IO.Directory]::Delete(%s, $false) } catch {}"
    ) % (os.getpid(), os.getpid(), quote(own_exe), quote(target))
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                     cwd=tempfile.gettempdir(),
                     creationflags=CREATE_NO_WINDOW | 0x00000008, close_fds=True)


def do_uninstall(target, delete_config, progress=None):
    expected = installation_target()
    if os.path.normcase(os.path.realpath(target)) != os.path.normcase(expected):
        raise RuntimeError("卸载目标与当前卸载程序目录不一致。")
    stop_all(target, progress)
    cleanup_registry(progress)
    cleanup_shortcuts(target, progress)
    remove_files(target, delete_config, progress)
    if progress:
        progress(95, "清理完成")
    self_sweep(target)
    if progress:
        progress(100, "卸载完成")


# ---------------- 静默模式 ----------------

def uninstall_silent():
    """静默卸载：全部移除（含 config.json）。退出码 0=成功"""
    try:
        target = installation_target()
        do_uninstall(target, delete_config=True)
        return 0
    except Exception:
        return 1


# ---------------- 图形界面 ----------------

class Dialog:
    BG = "#f5f6f8"

    def __init__(self, root):
        self.root = root
        self.target = installation_target()
        self.delete_config = tk.BooleanVar(value=True)
        self.msg_queue = queue.Queue()

        root.title("卸载 %s" % APP_NAME)
        root.resizable(False, False)
        root.configure(bg=self.BG)
        root.geometry("520x300")

        ttk.Label(root, text="卸载 %s" % APP_NAME,
                  font=("Microsoft YaHei UI", 13, "bold")).pack(
            anchor="w", padx=24, pady=(20, 2))
        ttk.Label(root, text="安装目录：%s" % self.target, foreground="#6b7280",
                  wraplength=470, justify="left").pack(anchor="w", padx=24, pady=2)
        ttk.Label(root, text="将停止后台监听、删除程序文件与快捷方式，\n"
                             "并从系统「应用和功能」中移除本软件。",
                  wraplength=470, justify="left").pack(anchor="w", padx=24, pady=(6, 4))
        ttk.Checkbutton(root, text="同时删除配置文件 config.json（内含账号密码，建议删除）",
                        variable=self.delete_config).pack(anchor="w", padx=24, pady=6)

        self.btn = ttk.Button(root, text="卸载", command=self._confirm)
        self.btn.pack(pady=8)

        self.bar = ttk.Progressbar(root, length=460, maximum=100)
        self.var_prog = tk.StringVar(value="")
        ttk.Label(root, textvariable=self.var_prog, foreground="#6b7280").pack(
            anchor="w", padx=24, pady=4)
        root.after(150, self._drain)

    def _confirm(self):
        if messagebox.askyesno("确认卸载",
                               "确定要卸载 %s 吗？\n\n安装目录：%s"
                               % (APP_NAME, self.target)):
            self.btn.configure(state="disabled")
            delete_config = bool(self.delete_config.get())
            threading.Thread(target=self._worker, args=(delete_config,), daemon=True).start()

    def _worker(self, delete_config):
        try:
            do_uninstall(self.target, delete_config,
                         lambda p, m: self.msg_queue.put(("p", p, m)))
            self.msg_queue.put(("done", None, None))
        except Exception as e:
            self.msg_queue.put(("err", None, str(e)))

    def _drain(self):
        try:
            while True:
                kind, a, b = self.msg_queue.get_nowait()
                if kind == "p":
                    self.bar["value"] = a
                    self.var_prog.set("%d%%  %s" % (a, b or ""))
                elif kind == "done":
                    messagebox.showinfo(
                        "卸载完成",
                        "%s 已卸载。\n\n残余文件会在本窗口关闭后自动清理。"
                        % APP_NAME)
                    self.root.destroy()
                    return
                elif kind == "err":
                    messagebox.showerror("卸载失败", b)
                    self.btn.configure(state="normal")
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(150, self._drain)

    def run(self):
        self.root.mainloop()


def main():
    if not getattr(sys, "frozen", False):
        print("源码模式不执行卸载；请运行安装目录中的 uninstall.exe。")
        return 1
    if is_silent():
        sys.exit(uninstall_silent())
    root = tk.Tk()
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    Dialog(root).run()


if __name__ == "__main__":
    sys.exit(main())
