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
import hashlib
import json
import ctypes
import queue
import shutil
import subprocess
import sys
import threading
import tempfile
import tkinter as tk
from tkinter import ttk, filedialog
import winreg

from process_control import stop_processes_in_directory, program_running
from app_metadata import APP_NAME, APP_VERSION, LEGACY_APP_NAMES
from desktop_ui import (WizardShell, ScrollArea, dialogs as messagebox,
                        prepare_process, PRIMARY, BG, FONT, asset_path,
                        installed_icon_name)

APP_ID = "aTrustAutoLogin"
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
    "password_dpapi": "",
    "enabled": True,
    "trigger_delay": 0.8,
    "cooldown_after_login": 60,
    "window_title_keyword": "aTrust",
    "trusted_executable_path": "",
    "trusted_executable_names": ["atrust.exe", "atrustagent.exe"],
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
    "auto_resume_at": 0,
    "min_detect_interval": 2.0,
    "max_detects_per_minute": 20,
    "cheap_check_first": True,
    "watch_object_show": False,
    "search_radius": 160,
    "max_button_area": 60000,
    "max_screenshots_per_sec": 2,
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
                       capture_output=True, check=True)
    except Exception:
        return False
    created = os.path.exists(lnk_path)
    if created:
        try:
            shell32 = ctypes.windll.shell32
            shell32.SHChangeNotify.argtypes = (
                ctypes.c_long, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_void_p)
            shell32.SHChangeNotify.restype = None
            shell32.SHChangeNotify(0x00002000, 0x0005, lnk_path, None)  # SHCNE_UPDATEITEM
        except (AttributeError, OSError):
            pass
    return created


def shortcut_points_to(path, target):
    """Only migrate legacy shortcuts owned by the selected installation."""
    script = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);"
              "[Console]::WriteLine($s.TargetPath)" % _ps_quote(path))
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                                 "-Command", script], creationflags=CREATE_NO_WINDOW,
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=20, check=True)
        actual = result.stdout.strip()
        return bool(actual) and os.path.normcase(os.path.abspath(actual)) == \
            os.path.normcase(os.path.abspath(target))
    except (OSError, subprocess.SubprocessError):
        return False


def installed_location():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG, 0, winreg.KEY_READ) as k:
            v, _ = winreg.QueryValueEx(k, "InstallLocation")
            return v if v else None
    except OSError:
        return None


def existing_autostart():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            return bool(winreg.QueryValueEx(key, RUN_VALUE_NAME)[0])
    except OSError:
        return False


def validate_install_target(value):
    value = os.path.expandvars(value.strip())
    if not value:
        raise ValueError("请选择安装目录。")
    if not os.path.isabs(value):
        raise ValueError("请填写完整的安装路径，例如 C:\\Users\\…\\aTrustAutoLogin。")
    target = os.path.abspath(value)
    if os.path.dirname(target) == target:
        raise ValueError("请选择一个独立文件夹，不要直接安装到磁盘根目录。")
    if os.path.isfile(target):
        raise ValueError("该路径是一个文件，请选择文件夹。")
    parent = target
    while not os.path.exists(parent):
        parent = os.path.dirname(parent)
    if not os.path.isdir(parent):
        raise ValueError("安装路径的上级目录不是文件夹。")
    return target


def stop_running_apps(target, progress=None):
    """覆盖前只停止所选安装目录内的程序，保留其他副本。"""
    if progress:
        progress(3, "停止正在运行的程序…")
    stop_processes_in_directory(target,
                                ("atrust_autologin.exe", "config_gui.exe", "config_cli.exe"))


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
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH) as k:
        if enable:
            # --autostart：开机自启完全静默（不弹「已在后台运行」提示框）
            winreg.SetValueEx(k, RUN_VALUE_NAME, 0, winreg.REG_SZ,
                              '"%s" --autostart' % os.path.join(target, "atrust_autologin.exe"))
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass


def _hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.digest()


def restart_listener(target):
    subprocess.Popen([os.path.join(target, "atrust_autologin.exe"), "--quiet"],
                     cwd=target, stdin=None, stdout=None, stderr=None,
                     close_fds=True, creationflags=subprocess.DETACHED_PROCESS | CREATE_NO_WINDOW)


def _registry_key_snapshot(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
            values = []
            index = 0
            while True:
                try:
                    values.append(winreg.EnumValue(key, index))
                    index += 1
                except OSError as exc:
                    if getattr(exc, "winerror", None) == 259:  # ERROR_NO_MORE_ITEMS
                        break
                    raise
            return values
    except FileNotFoundError:
        return None


def _restore_registry_key(path, snapshot):
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass
    if snapshot is not None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            for name, value, kind in snapshot:
                winreg.SetValueEx(key, name, 0, kind, value)


def _registry_value_snapshot(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
            value, kind = winreg.QueryValueEx(key, name)
            return value, kind
    except FileNotFoundError:
        return None


def _restore_registry_value(path, name, snapshot):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
    except FileNotFoundError:
        if snapshot is None:
            return
    if snapshot is not None:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.SetValueEx(key, name, 0, snapshot[1], snapshot[0])


def _shortcut_snapshot(shortcuts):
    result = {}
    for path, _target in shortcuts:
        try:
            with open(path, "rb") as stream:
                result[path] = stream.read()
        except FileNotFoundError:
            result[path] = None
    return result


def _restore_shortcuts(snapshot):
    for path, content in snapshot.items():
        if content is None:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            continue
        directory = os.path.dirname(path)
        os.makedirs(directory, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".atrust-shortcut-", dir=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)


def perform_install(target, opts, progress):
    """执行安装。opts: desktop/startmenu/autostart(bool)。progress(pct, msg)。
    抛异常表示失败。"""
    target = os.path.abspath(target)
    src = payload_dir()
    missing = [f for f in PAYLOAD_FILES if not os.path.exists(os.path.join(src, f))]
    if missing:
        raise RuntimeError("安装包缺少文件：%s（请重新打包）" % ", ".join(missing))

    progress(8, "创建目录：%s" % target)
    os.makedirs(target, exist_ok=True)
    gui_exe = os.path.join(target, "config_gui.exe")
    shortcuts = []
    ddir = shell_folder("Desktop") or os.path.join(
        os.environ.get("USERPROFILE", os.path.expanduser("~")), "Desktop")
    pdir = shell_folder("Programs")
    legacy_shortcuts = []
    for folder, prefix, shortcut_target, selected in (
            (ddir, "", gui_exe, opts.get("desktop")),
            (pdir, "", gui_exe, opts.get("startmenu")),
            (pdir, "卸载 ", os.path.join(target, "uninstall.exe"), opts.get("startmenu"))):
        if not folder:
            continue
        path = os.path.join(folder, prefix + APP_NAME + ".lnk")
        if os.path.exists(path) and not shortcut_points_to(path, shortcut_target):
            raise OSError("同名快捷方式属于其他安装，未覆盖：%s" % path)
        old_paths = [os.path.join(folder, prefix + name + ".lnk") for name in LEGACY_APP_NAMES]
        owned_old_paths = [old for old in old_paths if os.path.exists(old)
                           and shortcut_points_to(old, shortcut_target)]
        if selected or os.path.exists(path) or owned_old_paths:
            shortcuts.append((path, shortcut_target))
            legacy_shortcuts.extend((old, shortcut_target) for old in owned_old_paths)
    uninstall_before = _registry_key_snapshot(UNINSTALL_REG)
    startup_before = _registry_value_snapshot(RUN_KEY_PATH, RUN_VALUE_NAME)
    shortcut_before = _shortcut_snapshot(shortcuts + legacy_shortcuts)
    stage = tempfile.mkdtemp(prefix=".atrust-install-", dir=target)
    staged_payload = os.path.join(stage, "new")
    backup_payload = os.path.join(stage, "old")
    replaced = []
    created_config = False
    preserve_stage = False
    listener_running = False
    stop_attempted = False
    try:
        os.makedirs(staged_payload)
        os.makedirs(backup_payload)
        icon_source = asset_path("app_icon.ico")
        icon_name = installed_icon_name()
        if not icon_source or not icon_name:
            raise RuntimeError("安装包缺少应用图标资源。")
        sources = {name: os.path.join(src, name) for name in PAYLOAD_FILES}
        sources[icon_name] = icon_source
        sizes = {name: os.path.getsize(source) for name, source in sources.items()}
        total = float(sum(sizes.values()))
        done = 0.0
        for index, (name, source) in enumerate(sources.items()):
            staged = os.path.join(staged_payload, name)
            progress(10 + int(35 * done / total), "准备并校验 %s…" % name)
            shutil.copyfile(source, staged)
            if os.path.getsize(source) != os.path.getsize(staged) or _hash_file(source) != _hash_file(staged):
                raise OSError("安装文件校验失败：%s" % name)
            done += sizes[name]

        # Do not stop a working listener until all four replacement files are
        # staged and verified successfully.
        listener_running = program_running(target, "atrust_autologin.exe")
        stop_attempted = True
        stop_running_apps(target, progress)
        for index, name in enumerate(sources):
            destination = os.path.join(target, name)
            backup = os.path.join(backup_payload, name)
            if os.path.exists(destination):
                os.replace(destination, backup)
            replaced.append((destination, backup if os.path.exists(backup) else None))
            os.replace(os.path.join(staged_payload, name), destination)
            progress(48 + int(27 * (index + 1) / len(PAYLOAD_FILES)),
                     "已安全更新 %s" % name)

        # Preserve config.json byte-for-byte on upgrades; only create it for a
        # first install, and remove that new file if any later transaction step fails.
        cfg_path = os.path.join(target, "config.json")
        if not os.path.exists(cfg_path):
            staged_config = os.path.join(stage, "config.json")
            with open(staged_config, "w", encoding="utf-8") as stream:
                json.dump(DEFAULT_CONFIG, stream, ensure_ascii=False, indent=2)
            os.replace(staged_config, cfg_path)
            created_config = True
            progress(77, "生成默认配置 config.json")
        else:
            progress(77, "检测到已有 config.json，保留原文件")

        for index, (lnk, shortcut_target) in enumerate(shortcuts):
            progress(78 + index * 3, "创建快捷方式：%s" % os.path.basename(lnk))
            shortcut_icon = os.path.join(target, icon_name) if shortcut_target == gui_exe else shortcut_target
            if not create_lnk(lnk, shortcut_target, target, icon=shortcut_icon):
                raise OSError("无法创建快捷方式：%s" % os.path.basename(lnk))
        for old_path, _shortcut_target in legacy_shortcuts:
            os.remove(old_path)
        progress(90, "快捷方式处理完成")

        progress(94, "注册卸载信息…")
        register_uninstall(target)
        progress(97, "设置开机自启…" if opts.get("autostart") else "跳过开机自启")
        set_autostart(bool(opts.get("autostart")), target)
        if listener_running:
            progress(99, "恢复升级前运行的监听…")
            restart_listener(target)
        progress(100, "安装完成")
        return target
    except Exception as original:
        rollback_errors = []
        for restore in (
                lambda: _restore_registry_key(UNINSTALL_REG, uninstall_before),
                lambda: _restore_registry_value(RUN_KEY_PATH, RUN_VALUE_NAME, startup_before),
                lambda: _restore_shortcuts(shortcut_before),
                lambda: os.remove(os.path.join(target, "config.json")) if created_config else None):
            try:
                restore()
            except Exception as exc:
                rollback_errors.append(str(exc))
        for destination, backup in reversed(replaced):
            try:
                if os.path.exists(destination):
                    os.remove(destination)
                if backup and os.path.exists(backup):
                    os.replace(backup, destination)
            except Exception as exc:
                rollback_errors.append("%s: %s" % (os.path.basename(destination), exc))
        if rollback_errors:
            preserve_stage = True
        elif listener_running and stop_attempted:
            try:
                if not program_running(target, "atrust_autologin.exe"):
                    restart_listener(target)
            except Exception as exc:
                rollback_errors.append("监听未能恢复：%s" % type(exc).__name__)
        detail = "安装失败，已回滚本次更改：%s" % original
        if rollback_errors:
            detail += "；回滚有未完成项，请检查 %s（旧程序备份已保留）：" % stage + "；".join(rollback_errors)
        raise RuntimeError(detail) from original
    finally:
        if not preserve_stage:
            shutil.rmtree(stage, ignore_errors=True)


# ---------------- 图形向导 ----------------

class Wizard:
    def __init__(self, root):
        self.root = root
        self.upgrading = bool(installed_location())
        self.var_path = tk.StringVar(value=installed_location() or DEFAULT_DIR)
        self.var_desktop = tk.BooleanVar(value=True)
        self.var_startmenu = tk.BooleanVar(value=True)
        self.var_autostart = tk.BooleanVar(value=existing_autostart())
        self.var_launch = tk.BooleanVar(value=True)
        self.msg_queue = queue.Queue()
        self.installed_target = None
        self._installing = False
        self.error = tk.StringVar(value="")
        self.shell = WizardShell(root, "安装登录助手", "简单设置，后台守候每一次登录。",
                                 ("安装选项", "安装程序", "开始使用"), APP_VERSION)
        self.px = self.shell.px
        self.page_main = self._build_main_page()
        self.page_prog = self._build_progress_page()
        self.page_done = self._build_done_page()
        self.btn_cancel = ttk.Button(self.shell.actions, text="取消", style="Secondary.TButton",
                                     command=self._on_close)
        self.btn_cancel.grid(row=0, column=1, padx=(0, self.px(10)))
        self.btn_install = ttk.Button(self.shell.actions, style="Primary.TButton", command=self._begin,
                                      text="升级并保留配置" if self.upgrading else "开始安装")
        self.btn_install.grid(row=0, column=2)
        self.shell.show_page(self.page_main, 0)
        self.shell.status.set("已安装版本将原位升级" if self.upgrading else "安装到当前 Windows 用户")
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(150, self._drain)

    def _label(self, parent, text, row, style="Muted.Card.TLabel", pady=0):
        label = ttk.Label(parent, text=text, style=style, wraplength=self.px(430), justify="left")
        label.grid(row=row, column=0, sticky="ew", pady=pady)
        label.bind("<Configure>", lambda event: label.configure(wraplength=max(1, event.width)))
        return label

    def _build_main_page(self):
        px = self.px
        page = ScrollArea(self.shell.page_host, px)
        card = self.shell.card(page.content, "安装位置")
        self._label(card, "检测到已有安装，账号、密码和偏好设置会完整保留。" if self.upgrading
                    else "默认安装到个人目录，无需管理员权限。", 1, pady=(0, px(8)))
        path_row = ttk.Frame(card, style="Card.TFrame")
        path_row.grid(row=2, column=0, sticky="ew")
        path_row.grid_columnconfigure(0, weight=1)
        self.entry_path = ttk.Entry(path_row, textvariable=self.var_path, style="Suite.TEntry",
                                    font=(FONT, 11))
        self.entry_path.grid(row=0, column=0, sticky="ew", padx=(0, px(8)))
        ttk.Button(path_row, text="浏览", style="Secondary.TButton", command=self._browse).grid(row=0, column=1)
        options = self.shell.card(page.content, "按你的习惯设置", 1)
        for index, (title, description, variable) in enumerate((
                ("桌面快捷方式", "在桌面快速打开配置界面。", self.var_desktop),
                ("开始菜单入口", "包含配置界面和卸载入口。", self.var_startmenu),
                ("开机启动监听", "登录 Windows 后自动运行，可在偏好设置中调整。", self.var_autostart))):
            item = ttk.Frame(options, style="Card.TFrame")
            item.grid(row=index+1, column=0, sticky="ew", pady=(0, px(6)))
            item.grid_columnconfigure(0, weight=1)
            ttk.Checkbutton(item, text=title, variable=variable, style="Suite.TCheckbutton").grid(
                row=0, column=0, sticky="ew")
            self._label(item, description, 1)
        error_label = ttk.Label(page.content, textvariable=self.error, foreground="#C24140",
                                 style="Suite.TLabel", wraplength=px(430), justify="left")
        error_label.grid(row=2, column=0, sticky="ew", pady=(0, px(8)))
        error_label.bind("<Configure>", lambda event: error_label.configure(wraplength=max(1,event.width)))
        return page

    def _build_progress_page(self):
        page = ScrollArea(self.shell.page_host, self.px)
        card = self.shell.card(page.content, "正在准备你的登录助手")
        self.var_percent = tk.StringVar(value="0%")
        ttk.Label(card, textvariable=self.var_percent, style="Title.Suite.TLabel",
                  background="white", foreground=PRIMARY).grid(row=1, column=0, sticky="w", pady=self.px(18))
        self.bar = ttk.Progressbar(card, maximum=100, style="Suite.Horizontal.TProgressbar")
        self.bar.grid(row=2, column=0, sticky="ew", pady=(0, self.px(18)))
        self.var_prog = tk.StringVar(value="准备安装…")
        ttk.Label(card, textvariable=self.var_prog, style="Muted.Card.TLabel",
                  wraplength=self.px(430)).grid(row=3, column=0, sticky="ew")
        self._label(card, "请稍候，完成后会自动进入下一步。", 4, pady=(self.px(20),0))
        return page

    def _build_done_page(self):
        page = ScrollArea(self.shell.page_host, self.px)
        card = self.shell.card(page.content, "一切准备就绪")
        self._label(card, "打开登录助手，确认账号后即可启动监听。关闭配置窗口，后台仍会继续守候。", 1)
        self.var_done_path = tk.StringVar(value="")
        path_label = ttk.Label(card, textvariable=self.var_done_path, style="Muted.Card.TLabel",
                               wraplength=self.px(430))
        path_label.grid(row=2, column=0, sticky="ew", pady=self.px(18))
        path_label.bind("<Configure>", lambda event: path_label.configure(wraplength=max(1,event.width)))
        ttk.Checkbutton(card, text="完成后打开登录助手", variable=self.var_launch,
                         style="Suite.TCheckbutton").grid(row=3, column=0, sticky="w")
        info = self.shell.card(page.content, "接下来怎么用", 1)
        self._label(info, "01  确认账号与密码\n02  点击「启动监听」\n03  短信等二次认证仍需手动完成", 1)
        return page

    def _browse(self):
        directory = filedialog.askdirectory(parent=self.root,
            initialdir=self.var_path.get() or DEFAULT_DIR, title="选择安装位置")
        if directory:
            self.var_path.set(os.path.join(directory, "aTrustAutoLogin")
                              if os.path.basename(directory).lower() != "atrustautologin" else directory)

    def _begin(self):
        if self._installing:
            return
        try:
            target = validate_install_target(self.var_path.get())
        except ValueError as exc:
            self.error.set(str(exc))
            self.entry_path.focus_set()
            return
        if target.lower().startswith(("c:\\program files", "c:\\windows")):
            if not messagebox.askyesno("确认安装位置", "这个位置可能需要管理员权限。\n"
                                      "推荐使用个人目录。是否继续安装到：\n" + target, parent=self.root):
                return
        self.error.set("")
        self._installing = True
        self.shell.title.configure(text="正在安装")
        self.shell.subtitle.configure(text="正在更新程序，已有配置会保留。" if self.upgrading
                                       else "这通常只需要几秒钟。")
        self.shell.show_page(self.page_prog, 1)
        self.btn_install.configure(state="disabled", text="安装中…")
        self.btn_cancel.configure(state="disabled")
        self.shell.status.set("正在安装，请稍候")
        opts = {"desktop": bool(self.var_desktop.get()), "startmenu": bool(self.var_startmenu.get()),
                "autostart": bool(self.var_autostart.get())}
        threading.Thread(target=self._worker, args=(target, opts), daemon=True).start()

    def _worker(self, target, opts):
        try:
            perform_install(target, opts, lambda p,m: self.msg_queue.put(("p",p,m)))
            self.msg_queue.put(("ok",target,None))
        except Exception as exc:
            self.msg_queue.put(("err",None,str(exc)))

    def _drain(self):
        try:
            for _ in range(100):
                kind, a, b = self.msg_queue.get_nowait()
                if kind == "p":
                    self.bar["value"] = a
                    self.var_percent.set("%d%%" % a)
                    self.var_prog.set(b or "")
                elif kind == "ok":
                    self._installing = False
                    self.installed_target = a
                    self.var_done_path.set("安装位置\n" + a)
                    self.shell.title.configure(text="安装完成")
                    self.shell.subtitle.configure(text="你的登录助手已经准备好了。")
                    self.shell.show_page(self.page_done, 2)
                    self.btn_cancel.grid_remove()
                    self.btn_install.configure(state="normal", text="完成", command=self._finish)
                    self.shell.status.set("账号配置已保留" if self.upgrading else "安装成功")
                elif kind == "err":
                    self._installing = False
                    self.error.set("安装未完成：" + b + "\n请检查安装位置和文件权限后重试。")
                    self.shell.show_page(self.page_main, 0)
                    self.shell.title.configure(text="安装未完成")
                    self.btn_install.configure(state="normal", text="重试安装")
                    self.btn_cancel.configure(state="normal")
                    self.shell.status.set("设置已保留，可重试")
        except queue.Empty:
            pass
        self.root.after(150, self._drain)

    def _on_close(self):
        if self._installing:
            self.shell.status.set("正在写入程序，请等待安装完成。")
            return
        self.root.destroy()

    def _finish(self):
        if self.installed_target and self.var_launch.get():
            try:
                subprocess.Popen([os.path.join(self.installed_target,"config_gui.exe")],
                    cwd=self.installed_target, creationflags=subprocess.DETACHED_PROCESS,close_fds=True)
            except OSError as exc:
                messagebox.showerror("无法打开登录助手", str(exc), parent=self.root)
                return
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
    prepare_process("setup")
    root = tk.Tk()
    Wizard(root).run()


if __name__ == "__main__":
    main()
