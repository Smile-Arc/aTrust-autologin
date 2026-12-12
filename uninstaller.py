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
from tkinter import ttk
import winreg

from process_control import stop_processes_in_directory
from app_metadata import APP_NAME, APP_VERSION, LEGACY_APP_NAMES
from setup_installer import shortcut_points_to
from desktop_ui import (WizardShell, ScrollArea, dialogs as messagebox,
                        prepare_process, installed_icon_name)

UNINSTALL_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\aTrustAutoLogin"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "aTrustAutoLogin"

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

KEEP_SELF = "uninstall.exe"
OWNED_FILES = (
    "atrust_autologin.exe", "config_gui.exe", "config_cli.exe",
    "atrust.pid", "atrust.pid.identity", "config_gui.pid", "atrust.log", "atrust.log.1",
) + ((installed_icon_name(),) if installed_icon_name() else ())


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


def _same_path(left, right):
    return os.path.normcase(os.path.realpath(left)) == os.path.normcase(os.path.realpath(right))


def _startup_points_to(command, target):
    if not isinstance(command, str):
        return False
    command = command.strip()
    if command.startswith('"'):
        executable, closing, _arguments = command[1:].partition('"')
        if not closing:
            return False
    else:
        executable = command.split(None, 1)[0] if command else ""
    return bool(executable) and _same_path(executable, os.path.join(target, "atrust_autologin.exe"))


def cleanup_registry(target, progress=None):
    if progress:
        progress(30, "清除开机自启与卸载注册项…")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            command = winreg.QueryValueEx(k, RUN_VALUE_NAME)[0]
            if _startup_points_to(command, target):
                winreg.DeleteValue(k, RUN_VALUE_NAME)
    except FileNotFoundError:
        pass
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG) as k:
            location = winreg.QueryValueEx(k, "InstallLocation")[0]
        if isinstance(location, str) and _same_path(location, target):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG)
    except FileNotFoundError:
        pass


def cleanup_shortcuts(target, progress=None):
    if progress:
        progress(45, "删除快捷方式…")
    names = [prefix + name + ".lnk" for name in (APP_NAME, *LEGACY_APP_NAMES)
             for prefix in ("", "卸载 ")]
    for folder in (shell_folder("Desktop"), shell_folder("Programs"),
                   os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")):
        if not folder:
            continue
        for n in names:
            try:
                p = os.path.join(folder, n)
                executable = "uninstall.exe" if n.startswith("卸载 ") else "config_gui.exe"
                owned = os.path.exists(p) and shortcut_points_to(p, os.path.join(target, executable))
                if not owned and os.path.exists(p) and not n.startswith("卸载 "):
                    owned = shortcut_points_to(p, os.path.join(target, "atrust_autologin.exe"))
                if owned:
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
    cleanup_registry(target, progress)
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
    def __init__(self, root):
        self.root = root
        self.target = installation_target()
        self.delete_config = tk.BooleanVar(value=True)
        self.msg_queue = queue.Queue()
        self._uninstalling = False
        self.error = tk.StringVar(value="")
        self.shell = WizardShell(root, "卸载登录助手", "按你的需要，清理程序或保留设置。",
                                 ("确认范围", "卸载程序", "完成"), APP_VERSION, kind="uninstall")
        px = self.shell.px
        self.page_main = ScrollArea(self.shell.page_host, px)
        card = self.shell.card(self.page_main.content, "将移除的内容")
        self._label(card, "后台监听、配置程序、快捷方式和开机启动项。\n"
                    "只卸载登录助手，不会卸载 aTrust 客户端。", 1)
        self._label(card, "安装位置\n" + self.target, 2, pady=px(16))
        options = self.shell.card(self.page_main.content, "账号与偏好设置", 1)
        self.check_config = ttk.Checkbutton(options, text="同时删除账号与偏好设置",
                          variable=self.delete_config, style="Suite.TCheckbutton")
        self.check_config.grid(row=1,column=0,sticky="w")
        self._label(options, "包含已保存的加密密码和窗口坐标。\n取消勾选可保留配置，重新安装后继续使用。", 2)
        ttk.Label(self.page_main.content,textvariable=self.error, style="Suite.TLabel",
                  foreground="#C24140",wraplength=px(420)).grid(row=2,column=0,sticky="ew")
        self.page_progress = ScrollArea(self.shell.page_host, px)
        progress_card = self.shell.card(self.page_progress.content,"正在清理登录助手")
        self.bar = ttk.Progressbar(progress_card,maximum=100,style="Suite.Horizontal.TProgressbar")
        self.bar.grid(row=1,column=0,sticky="ew",pady=px(16))
        self.var_prog = tk.StringVar(value="准备卸载…")
        ttk.Label(progress_card,textvariable=self.var_prog,style="Muted.Card.TLabel",
                  wraplength=px(420)).grid(row=2,column=0,sticky="ew")
        self.page_done = ScrollArea(self.shell.page_host,px)
        done_card = self.shell.card(self.page_done.content,"清理完成")
        self.var_done = tk.StringVar(value="")
        ttk.Label(done_card,textvariable=self.var_done,style="Muted.Card.TLabel",
                  wraplength=px(420)).grid(row=1,column=0,sticky="ew")
        self.btn_cancel=ttk.Button(self.shell.actions,text="取消",style="Secondary.TButton",command=self._on_close)
        self.btn_cancel.grid(row=0,column=1,padx=(0,px(10)))
        self.btn=ttk.Button(self.shell.actions,text="卸载助手",style="Danger.TButton",command=self._confirm)
        self.btn.grid(row=0,column=2)
        self.shell.show_page(self.page_main,0)
        self.shell.status.set("关闭窗口即可取消")
        root.protocol("WM_DELETE_WINDOW",self._on_close)
        root.after(150,self._drain)

    def _label(self,parent,text,row,pady=0):
        label=ttk.Label(parent,text=text,style="Muted.Card.TLabel",wraplength=self.shell.px(420),justify="left")
        label.grid(row=row,column=0,sticky="ew",pady=pady)
        label.bind("<Configure>",lambda event: label.configure(wraplength=max(1,event.width)))

    def _confirm(self):
        if self._uninstalling:
            return
        description = "账号和已保存的密码会一并删除。" if self.delete_config.get() else "账号与偏好设置会保留。"
        if not messagebox.askyesno("确认卸载登录助手", "将停止后台监听并移除登录助手。\n"+description,
                                   parent=self.root, yes_label="确认卸载", danger=True):
            return
        self._uninstalling=True
        self.error.set("")
        self.shell.show_page(self.page_progress,1)
        self.shell.title.configure(text="正在卸载")
        self.btn.configure(state="disabled",text="卸载中…")
        self.btn_cancel.configure(state="disabled")
        self.shell.status.set("请等待清理完成")
        threading.Thread(target=self._worker,args=(bool(self.delete_config.get()),),daemon=True).start()

    def _worker(self,delete_config):
        try:
            do_uninstall(self.target,delete_config,lambda p,m:self.msg_queue.put(("p",p,m)))
            self.msg_queue.put(("done",None,None))
        except Exception as exc:
            self.msg_queue.put(("err",None,str(exc)))

    def _drain(self):
        try:
            for _ in range(100):
                kind,a,b=self.msg_queue.get_nowait()
                if kind=="p":
                    self.bar["value"]=a
                    self.var_prog.set("%d%%  %s" % (a,b or ""))
                elif kind=="done":
                    self._uninstalling=False
                    self.shell.title.configure(text="卸载完成")
                    self.shell.subtitle.configure(text="感谢使用，再见。")
                    self.var_done.set("程序、后台监听与快捷方式已移除。\n"+
                        ("账号与偏好设置已删除。" if self.delete_config.get() else "账号与偏好设置已保留。")+
                        "\n\n关闭此窗口后，卸载程序会完成最后的清理。")
                    self.shell.show_page(self.page_done,2)
                    self.btn_cancel.grid_remove()
                    self.btn.configure(state="normal",text="完成",style="Primary.TButton",command=self.root.destroy)
                    self.shell.status.set("已完成清理")
                elif kind=="err":
                    self._uninstalling=False
                    self.error.set("卸载未完成："+b)
                    self.shell.show_page(self.page_main,0)
                    self.shell.title.configure(text="卸载未完成")
                    self.btn.configure(state="normal",text="重试卸载")
                    self.btn_cancel.configure(state="normal")
                    self.shell.status.set("请检查文件权限后重试")
        except queue.Empty:
            pass
        self.root.after(150,self._drain)

    def _on_close(self):
        if self._uninstalling:
            self.shell.status.set("正在清理程序，请等待卸载完成。")
            return
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main():
    if not getattr(sys, "frozen", False):
        print("源码模式不执行卸载；请运行安装目录中的 uninstall.exe。")
        return 1
    if is_silent():
        sys.exit(uninstall_silent())
    prepare_process("uninstall")
    root = tk.Tk()
    Dialog(root).run()


if __name__ == "__main__":
    sys.exit(main())
