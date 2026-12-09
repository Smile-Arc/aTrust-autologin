# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手 · 安装向导（零第三方依赖，tkinter）

双击运行：图形向导安装（选目录 / 快捷方式 / 开机自启）
静默安装：setup.exe /S   （默认目录 + 默认选项，供脚本/无人值守使用）

功能：
- 把内嵌的 4 个 exe 释放到安装目录（监听主程序/图形配置/命令行配置/卸载程序）
- 写入 HKCU Uninstall 注册表项 → 出现在系统「应用和功能」里
- 可选创建桌面 / 开始菜单快捷方式、开机自启（HKCU Run）
- 升级安装时保留用户 config.json（账号密码不丢）

打包（payload 由 --add-binary 内嵌，见 build 命令）：
pyinstaller --onefile --windowed --name aTrustAutoLogin_Setup setup_installer.py ^
  --add-binary "dist/atrust_autologin.exe;payload" --add-binary "dist/config_gui.exe;payload" ^
  --add-binary "dist/config_cli.exe;payload"     --add-binary "dist/uninstall.exe;payload"
"""
import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import winreg

APP_NAME = "aTrust 自动登录助手"
APP_ID = "aTrustAutoLogin"
APP_VERSION = "1.2.0"
PUBLISHER = "aTrust AutoLogin"
DEFAULT_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Programs", "aTrustAutoLogin")
UNINSTALL_REG = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\aTrustAutoLogin"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "aTrustAutoLogin"

FROZEN = getattr(sys, "frozen", False)
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PAYLOAD_FILES = ["atrust_autologin.exe", "config_gui.exe", "config_cli.exe", "uninstall.exe"]

DEFAULT_CONFIG = {
    "username": "",
    "password_b64": "",
    "password": "",
    "enabled": True,
    "trigger_delay": 0.8,
    "cooldown_after_login": 60,
    "window_title_keyword": "aTrust",
    "min_client_size": [550, 300],
    "fallback_scan_interval": 0,
    "auto_correct": True,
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
    "startup_delay": 0,
}
# 注意：此 dict 必须与 atrust_autologin.py 的 DEFAULT_CONFIG 保持一致
# （2026-09-09 曾因两处漂移导致新装 config.json 账号空、尺寸门槛旧值）。


def payload_dir():
    """内嵌 payload 所在目录：打包后在 _MEIPASS/payload，源码运行用同目录 dist/"""
    if FROZEN:
        return os.path.join(sys._MEIPASS, "payload")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "dist")


def is_silent():
    for a in sys.argv[1:]:
        if a.lower() in ("/s", "--silent", "-s", "/silent"):
            return True
    return False


def shell_folder(name):
    """读 Explorer 实际的桌面/开始菜单目录（OneDrive 重定向也兼容）"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
                            0, winreg.KEY_READ) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except OSError:
        return None


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def create_lnk(lnk_path, target, workdir, icon=None):
    """用 PowerShell 的 WScript.Shell 创建快捷方式（系统自带，无需第三方库）"""
    script = "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);" % _ps_quote(lnk_path)
    script += "$s.TargetPath=%s;$s.WorkingDirectory=%s;" % (_ps_quote(target), _ps_quote(workdir))
    if icon:
        script += "$s.IconLocation=%s;" % _ps_quote(icon)
    script += "$s.Save()"
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-Command", script],
                       creationflags=CREATE_NO_WINDOW, timeout=60,
                       capture_output=True)
    except Exception:
        pass
    return os.path.exists(lnk_path)


def installed_location():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG, 0, winreg.KEY_READ) as k:
            v, _ = winreg.QueryValueEx(k, "InstallLocation")
            return v if v else None
    except OSError:
        return None


def stop_running_apps(progress=None):
    """覆盖文件前结束正在运行的程序（监听先优雅 --stop 清理 pid 文件）"""
    if progress:
        progress(3, "停止正在运行的程序…")
    exe = os.path.join(DEFAULT_DIR, "atrust_autologin.exe")
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags = subprocess.STARTF_USESTDHANDLES
        if os.path.exists(exe):
            subprocess.Popen([exe, "--stop"], cwd=DEFAULT_DIR, startupinfo=si,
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


def register_uninstall(target):
    est = sum(os.path.getsize(os.path.join(target, f))
              for f in os.listdir(target)
              if os.path.isfile(os.path.join(target, f))) // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG) as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
        winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, target)
        winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ,
                          os.path.join(target, "config_gui.exe"))
        winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ,
                          '"%s"' % os.path.join(target, "uninstall.exe"))
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, max(est, 1))


def set_autostart(enable, target):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as k:
        if enable:
            # --autostart：开机自启完全静默（不弹「已在后台运行」提示框）
            winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ,
                              '"%s" --autostart' % os.path.join(target, "atrust_autologin.exe"))
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE_NAME)
            except OSError:
                pass


def perform_install(target, opts, progress):
    """执行安装。opts: desktop/startmenu/autostart(bool)。progress(pct, msg)。
    抛异常表示失败。"""
    target = os.path.abspath(target)
    src = payload_dir()
    missing = [f for f in PAYLOAD_FILES if not os.path.exists(os.path.join(src, f))]
    if missing:
        raise RuntimeError("安装包缺少文件：%s（请重新打包）" % ", ".join(missing))

    stop_running_apps(progress)

    progress(8, "创建目录：%s" % target)
    os.makedirs(target, exist_ok=True)

    # 释放主程序（按大小加权推进进度条）
    sizes = {f: os.path.getsize(os.path.join(src, f)) for f in PAYLOAD_FILES}
    total = float(sum(sizes.values()))
    done = 0.0
    for i, f in enumerate(PAYLOAD_FILES):
        progress(10 + int(60 * done / total), "释放 %s…" % f)
        shutil.copyfile(os.path.join(src, f), os.path.join(target, f))
        done += sizes[f]
    progress(70, "主程序释放完成")

    # 配置文件：仅在不存在时生成（升级安装保留用户账号密码）
    cfg_path = os.path.join(target, "config.json")
    if not os.path.exists(cfg_path):
        import json
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        progress(75, "生成默认配置 config.json")
    else:
        progress(75, "检测到已有 config.json，保留（账号密码不丢）")

    # 快捷方式（系统「桌面」「开始菜单」实际目录；失败不阻断安装）
    gui_exe = os.path.join(target, "config_gui.exe")
    shortcuts = []
    if opts.get("desktop"):
        ddir = shell_folder("Desktop") or os.path.join(
            os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
        shortcuts.append((os.path.join(ddir, APP_NAME + ".lnk"), gui_exe))
    if opts.get("startmenu"):
        pdir = shell_folder("Programs")
        if pdir:
            shortcuts.append((os.path.join(pdir, APP_NAME + ".lnk"), gui_exe))
            shortcuts.append((os.path.join(pdir, "卸载 " + APP_NAME + ".lnk"),
                              os.path.join(target, "uninstall.exe")))
    for i, (lnk, tgt) in enumerate(shortcuts):
        progress(78 + i * 3, "创建快捷方式：%s" % os.path.basename(lnk))
        create_lnk(lnk, tgt, target, icon=tgt)
    progress(90, "快捷方式处理完成")

    # 注册卸载信息（应用和功能可见）
    progress(94, "注册卸载信息…")
    register_uninstall(target)

    # 开机自启（HKCU Run，无需管理员）
    progress(97, "设置开机自启…" if opts.get("autostart") else "跳过开机自启")
    set_autostart(bool(opts.get("autostart")), target)

    progress(100, "安装完成")
    return target


# ---------------- 图形向导 ----------------

class Wizard:
    BG = "#f5f6f8"

    def __init__(self, root):
        self.root = root
        root.title("%s · 安装向导" % APP_NAME)
        root.resizable(False, False)
        root.configure(bg=self.BG)
        root.geometry("560x420")

        self.var_path = tk.StringVar(value=installed_location() or DEFAULT_DIR)
        self.upgrading = bool(installed_location())
        self.var_desktop = tk.BooleanVar(value=True)
        self.var_startmenu = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar(value=False)
        self.var_launch = tk.BooleanVar(value=True)

        self.msg_queue = queue.Queue()
        self.installed_target = None

        self.page_main = self._build_main_page()
        self.page_prog = self._build_progress_page()
        self.page_done = self._build_done_page()
        self._show(self.page_main)
        root.after(150, self._drain)

    # ---- 页面构建 ----
    def _head(self, parent, title, sub):
        ttk.Label(parent, text=title, font=("Microsoft YaHei UI", 14, "bold")
                  ).pack(anchor="w", padx=24, pady=(20, 2))
        ttk.Label(parent, text=sub, foreground="#6b7280", wraplength=500,
                  justify="left").pack(anchor="w", padx=24, pady=(0, 12))

    def _build_main_page(self):
        f = ttk.Frame(self.root)
        self._head(f, "欢迎使用 %s v%s" % (APP_NAME, APP_VERSION),
                   "把 aTrust 登录助手安装到本机：后台监听（无窗口）+ 图形配置界面。\n"
                   + ("检测到已安装，将继续升级安装（保留你的账号密码）。"
                      if self.upgrading else
                      "安装后可从「应用和功能」一键卸载。"))
        row = ttk.Frame(f)
        row.pack(fill="x", padx=24)
        ttk.Label(row, text="安装目录：").pack(side="left")
        ttk.Entry(row, textvariable=self.var_path, width=44).pack(
            side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(row, text="浏览…", command=self._browse).pack(side="left")

        opts = ttk.LabelFrame(f, text=" 安装选项 ")
        opts.pack(fill="x", padx=24, pady=14)
        ttk.Checkbutton(opts, text="创建桌面快捷方式",
                        variable=self.var_desktop).pack(anchor="w", padx=10, pady=3)
        ttk.Checkbutton(opts, text="创建开始菜单快捷方式（含卸载入口）",
                        variable=self.var_startmenu).pack(anchor="w", padx=10, pady=3)
        ttk.Checkbutton(opts, text="开机自动启动后台监听（无窗口，可随时在界面里更改）",
                        variable=self.var_autostart).pack(anchor="w", padx=10, pady=3)

        ttk.Button(f, text="开始安装", command=self._begin).pack(pady=6)
        ttk.Label(f, text="aTrust 登录页出现时自动填入账号密码并点击登录；\n"
                          "若 aTrust 以管理员运行，请在安装目录右键「以管理员身份运行」配置界面。",
                  foreground="#8a9099", wraplength=500, justify="left").pack(
            anchor="w", padx=24, pady=(6, 0))
        return f

    def _build_progress_page(self):
        f = ttk.Frame(self.root)
        self._head(f, "正在安装…", "请不要关闭本窗口，过程通常在几秒内完成。")
        self.bar = ttk.Progressbar(f, length=480, maximum=100)
        self.bar.pack(padx=24, pady=8)
        self.var_prog = tk.StringVar(value="准备中…")
        ttk.Label(f, textvariable=self.var_prog, foreground="#6b7280").pack(
            anchor="w", padx=24, pady=6)
        return f

    def _build_done_page(self):
        f = ttk.Frame(self.root)
        self._head(f, "安装完成", "%s v%s 已安装并注册，可在系统「应用和功能」中卸载。"
                   % (APP_NAME, APP_VERSION))
        self.var_done_path = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.var_done_path, foreground="#6b7280",
                  wraplength=500, justify="left").pack(anchor="w", padx=24, pady=4)
        ttk.Checkbutton(f, text="立即打开配置界面（填入账号密码后即可使用）",
                        variable=self.var_launch).pack(anchor="w", padx=24, pady=8)
        ttk.Button(f, text="完成", command=self._finish).pack(pady=6)
        return f

    def _show(self, page):
        for p in (self.page_main, self.page_prog, self.page_done):
            p.pack_forget()
        page.pack(fill="both", expand=True)

    def _browse(self):
        d = filedialog.askdirectory(initialdir=self.var_path.get() or DEFAULT_DIR,
                                    title="选择安装目录")
        if d:
            self.var_path.set(os.path.join(d, "aTrustAutoLogin")
                              if os.path.basename(d).lower() != "atrustautologin" else d)

    def _begin(self):
        target = os.path.abspath(os.path.expandvars(self.var_path.get().strip()))
        if not target:
            messagebox.showerror("无法安装", "请填写安装目录。")
            return
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            messagebox.showerror("无法安装", "上级目录不存在：%s" % parent)
            return
        if target.lower().startswith(("c:\\program files", "c:\\windows")):
            if not messagebox.askyesno(
                    "建议", "写入该目录需要管理员权限，可能出现安装失败。\n"
                            "建议使用默认目录（%%LOCALAPPDATA%%\\Programs）。\n\n仍要继续吗？"):
                return
        opts = {"desktop": bool(self.var_desktop.get()),
                "startmenu": bool(self.var_startmenu.get()),
                "autostart": bool(self.var_autostart.get())}
        self._show(self.page_prog)
        threading.Thread(target=self._worker, args=(target, opts),
                         daemon=True).start()

    def _worker(self, target, opts):
        try:
            perform_install(target, opts, lambda p, m: self.msg_queue.put(("p", p, m)))
            self.msg_queue.put(("ok", target, None))
        except Exception as e:
            self.msg_queue.put(("err", None, str(e)))

    def _drain(self):
        try:
            while True:
                kind, a, b = self.msg_queue.get_nowait()
                if kind == "p":
                    self.bar["value"] = a
                    self.var_prog.set("%d%%  %s" % (a, b or ""))
                elif kind == "ok":
                    self.installed_target = a
                    self.var_done_path.set("安装目录：%s" % a)
                    self._show(self.page_done)
                elif kind == "err":
                    messagebox.showerror("安装失败", b)
                    self._show(self.page_main)
        except queue.Empty:
            pass
        self.root.after(150, self._drain)

    def _finish(self):
        if self.installed_target and self.var_launch.get():
            try:
                subprocess.Popen([os.path.join(self.installed_target, "config_gui.exe")],
                                 cwd=self.installed_target,
                                 creationflags=subprocess.DETACHED_PROCESS,
                                 close_fds=True)
            except Exception as e:
                messagebox.showwarning("启动失败", "无法启动配置界面：%s" % e)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def install_silent():
    """静默安装：默认目录 + 桌面/开始菜单快捷方式 + 开机自启（本工具核心用途，
    无人值守安装即期望开机自动登录；卸载器会清 Run 键，测试清理不受影响）。
    退出码 0=成功"""
    try:
        perform_install(DEFAULT_DIR,
                        {"desktop": True, "startmenu": True, "autostart": True},
                        progress=lambda p, m: None)
        return 0
    except Exception:
        return 1   # 静默模式不弹窗，用退出码表达结果


def main():
    if is_silent():
        sys.exit(install_silent())
    root = tk.Tk()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    Wizard(root).run()


if __name__ == "__main__":
    main()
