# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手 · 卸载程序（零第三方依赖，tkinter）

交互模式：双击 uninstall.exe（或从「应用和功能」进入）
静默模式：uninstall.exe /S   （不弹窗，全部移除，供脚本/测试使用）

执行内容：
1. 停止后台监听（先 --stop 优雅清理，再按进程名兜底）
2. 删除 HKCU Run 开机自启项、Uninstall 注册表项（从「应用和功能」消失）
3. 删除桌面 / 开始菜单快捷方式（含旧便携版的自启快捷方式）
4. 删除程序文件；config.json（含账号密码）默认一并删除，可勾选保留
5. 退出后由 cmd 延迟清场，连 uninstall.exe 自身和安装目录一起移除
"""
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
import winreg

APP_NAME = "aTrust 自动登录助手"
APP_VERSION = "1.2.0"
UNINSTALL_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\aTrustAutoLogin"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "aTrustAutoLogin"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

KEEP_SELF = "uninstall.exe"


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
    """停掉监听与配置界面（不碰 uninstall.exe 自己）"""
    if progress:
        progress(5, "停止正在运行的后台监听…")
    exe = os.path.join(target, "atrust_autologin.exe")
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags = subprocess.STARTF_USESTDHANDLES     # 空句柄 → 输出进 atrust.log
        if os.path.exists(exe):
            subprocess.Popen([exe, "--stop"], cwd=target, startupinfo=si,
                             creationflags=0x00000008 | 0x00000200,
                             close_fds=True).wait(timeout=20)
    except Exception:
        pass
    for name in ("atrust_autologin.exe", "config_gui.exe", "config_cli.exe"):
        try:
            subprocess.run(["taskkill", "/IM", name, "/F"],
                           creationflags=CREATE_NO_WINDOW, capture_output=True, timeout=30)
        except Exception:
            pass
    time.sleep(0.5)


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
    for name in os.listdir(target):
        p = os.path.join(target, name)
        if not os.path.isfile(p):
            continue                      # 目录交给最后的整体清场
        if name == KEEP_SELF:
            continue                      # 自身等退出后由 cmd 清场
        if name == "config.json" and not delete_config:
            continue
        try:
            os.remove(p)
        except OSError:
            pass


def self_sweep(target):
    """本进程退出后延迟删除整个安装目录（含 uninstall.exe 自身）。

    刚退出的 exe 可能被杀软/系统短暂锁定，单次 rmdir 经常赶不上，
    所以用临时 bat 循环重试约 12 秒；目录删完后再删除 bat 自身。"""
    bat = os.path.join(os.environ.get("TEMP", os.path.expanduser("~")),
                       "atrust_uninstall_sweep.bat")
    try:
        with open(bat, "w", encoding="gbk", errors="replace") as f:
            f.write("@echo off\r\n")
            f.write("for /l %%i in (1,1,12) do (\r\n")
            f.write("  ping -n 2 127.0.0.1 > nul\r\n")
            f.write('  rmdir /s /q "%s"\r\n' % target)
            f.write(")\r\n")
            f.write('del "%~f0"\r\n')
        subprocess.Popen(["cmd", "/c", bat],
                         creationflags=CREATE_NO_WINDOW | 0x00000008,
                         close_fds=True)
    except Exception:
        pass


def do_uninstall(target, delete_config, progress=None):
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
    target = os.path.dirname(os.path.abspath(sys.executable))
    try:
        do_uninstall(target, delete_config=True)
        return 0
    except Exception:
        return 1


# ---------------- 图形界面 ----------------

class Dialog:
    BG = "#f5f6f8"

    def __init__(self, root):
        self.root = root
        self.target = os.path.dirname(os.path.abspath(sys.executable))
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
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        try:
            do_uninstall(self.target, bool(self.delete_config.get()),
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
    main()
