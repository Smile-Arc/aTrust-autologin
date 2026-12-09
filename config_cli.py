# -*- coding: utf-8 -*-
"""
aTrust 自动登录助手 · 命令行配置器（零第三方依赖）

用途：在【没有图形界面 / 没有 tkinter / 没有装任何依赖】的电脑上，
      用纯文字菜单配置账号、密码和各项参数。

用法：
    python config_cli.py

本文件只用 Python 标准库，Python 3.6+ 可直接运行，不需要 pip install。
"""
import base64
import io
import json
import os
import sys

# 输出编码策略：
# - 真实控制台（双击运行）：保持默认，Python 走 WriteConsoleW，中文在 GBK 码页也正常
# - 管道/重定向（被 GUI 或脚本调用）：强制 UTF-8，与读取端约定一致
#   注意：无条件包装成 UTF-8 会绕过 WriteConsoleW，双击运行时中文反而乱码
try:
    if not sys.stdout.isatty():
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    if not sys.stderr.isatty():
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
except Exception:
    pass

# PyInstaller 打包（frozen）模式下 __file__ 指向临时解压目录，
# 配置文件必须放在 exe 同目录
if getattr(sys, "frozen", False):
    SCRIPT_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "config.json")

DEFAULTS = {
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
    "min_detect_interval": 2.0,
    "max_detects_per_minute": 20,
    "cheap_check_first": True,
    "watch_object_show": False,
    "search_radius": 160,
    "max_button_area": 60000,
    "max_screenshots_per_sec": 2,
    "startup_delay": 0,
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))      # 深拷贝
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception as e:
            print("[警告] config.json 解析失败（%s），将使用默认配置" % e)
    # 补齐缺失的键，保证老配置文件升级后也能用
    for k, v in DEFAULTS.items():
        if k not in cfg:
            cfg[k] = v
    if not isinstance(cfg.get("coords"), dict):
        cfg["coords"] = {}
    for k, v in DEFAULTS["coords"].items():
        cfg["coords"].setdefault(k, v)
    return cfg


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def get_password(cfg):
    if cfg.get("password_b64"):
        try:
            return base64.b64decode(cfg["password_b64"]).decode("utf-8")
        except Exception:
            pass
    return cfg.get("password", "")


def input_line(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        return ""


def input_password(prompt="新密码（输入时不显示，直接回车表示不改）: "):
    """带星号遮罩的密码输入；非 Windows 或重定向时退化为明文输入"""
    print(prompt, end="", flush=True)
    try:
        import msvcrt
        chars = []
        while True:
            ch = msvcrt.getwch()
            if ch in ("\r", "\n"):
                print("")
                break
            if ch == "\x03":                    # Ctrl+C
                raise KeyboardInterrupt
            if ch == "\x08":                    # 退格
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
                continue
            if ch == "\x00" or ch == "\xe0":    # 功能键，吞掉后继码
                msvcrt.getwch()
                continue
            chars.append(ch)
            sys.stdout.write("*")
            sys.stdout.flush()
        return "".join(chars)
    except Exception:
        try:
            return input_line("")
        except Exception:
            return ""


def input_bool(prompt, current):
    tip = "y/n，直接回车保持 %s" % ("是" if current else "否")
    while True:
        v = input_line("%s [%s]: " % (prompt, tip)).lower()
        if not v:
            return current
        if v in ("y", "yes", "1", "true", "是"):
            return True
        if v in ("n", "no", "0", "false", "否"):
            return False
        print("  请输入 y 或 n")


def input_number(prompt, current, vmin=None, vmax=None):
    while True:
        v = input_line("%s（当前 %s，直接回车不改）: " % (prompt, current))
        if not v:
            return current
        try:
            num = float(v)
        except ValueError:
            print("  请输入数字")
            continue
        if vmin is not None and num < vmin:
            print("  不能小于 %s" % vmin)
            continue
        if vmax is not None and num > vmax:
            print("  不能大于 %s" % vmax)
            continue
        return int(num) if float(num).is_integer() and isinstance(current, int) else num


def run_tool(arg, wait=True):
    """调用主程序的某个模式。

    打包版主程序是 noconsole（GUI 子系统）：以「双击语义」启动——
    无控制台、无标准句柄，子进程 stdout 为 None，输出统一写入 atrust.log：
    - wait=True（--test/--doctor 等快速命令）：等待结束并把日志增量打印出来；
    - wait=False（启动监听）：后台启动后立即返回，提示停止方法。
    """
    if getattr(sys, "frozen", False):
        main = os.path.join(SCRIPT_DIR, "atrust_autologin.exe")
        if not os.path.exists(main):
            print("  [错误] 未找到主程序：%s" % main)
            print("  请确保 atrust_autologin.exe 与本程序在同一文件夹。")
            input_line("\n按回车返回菜单...")
            return
        cmd = [main] + (arg.split() if arg else [])
        logf = os.path.join(SCRIPT_DIR, "atrust.log")
        before = os.path.getsize(logf) if os.path.exists(logf) else 0
        if wait:
            print("\n--- 正在运行 ---\n")
            import subprocess as _sp
            si = _sp.STARTUPINFO()
            si.dwFlags = _sp.STARTF_USESTDHANDLES   # 三个句柄保持 NULL → 子进程写日志
            p = _sp.Popen(cmd, cwd=SCRIPT_DIR,
                          creationflags=0x00000008 | 0x00000200,  # DETACHED | NEW_GROUP
                          startupinfo=si, close_fds=True)
            rc = p.wait()
            print("\n--- 结束（退出码 %s）---" % rc)
            if os.path.exists(logf) and os.path.getsize(logf) > before:
                with open(logf, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(before)
                    print(f.read().rstrip())
            else:
                print("（日志无新增内容）")
        else:
            import subprocess as _sp
            si = _sp.STARTUPINFO()
            si.dwFlags = _sp.STARTF_USESTDHANDLES
            _sp.Popen(cmd, cwd=SCRIPT_DIR,
                      creationflags=0x00000008 | 0x00000200,
                      startupinfo=si, close_fds=True)
            print("\n监听已在后台启动（无窗口，属正常现象）。")
            print("  查看日志：%s" % logf)
            print("  停止方法：本菜单选「停止后台监听」，或双击 停止后台监听.bat")
        input_line("\n按回车返回菜单...")
    else:
        py = sys.executable or "python"
        main_py = os.path.join(SCRIPT_DIR, "atrust_autologin.py")
        cmd = '"%s" "%s" %s' % (py, main_py, arg)
        print("\n--- 正在运行 ---\n")
        rc = os.system(cmd)
        print("\n--- 结束（退出码 %s）---" % rc)
        input_line("\n按回车返回菜单...")


def show_status(cfg):
    pw = get_password(cfg)
    print("\n" + "=" * 58)
    print("  当前配置")
    print("=" * 58)
    print("  账号        : %s" % (cfg.get("username") or "（未填写）"))
    print("  密码        : %s" % (("已设置，长度 %d" % len(pw)) if pw else "（未填写）"))
    print("  启用自动登录: %s" % ("是" if cfg.get("enabled") else "否"))
    print("  窗口关键词  : %s" % cfg.get("window_title_keyword"))
    print("  触发后延迟  : %s 秒" % cfg.get("trigger_delay"))
    print("  登录冷却    : %s 秒" % cfg.get("cooldown_after_login"))
    print("  自动校准    : %s" % ("是（推荐，窗口移动也不怕）" if cfg.get("auto_correct") else "否（只用固定坐标）"))
    print("  勾选记住框  : %s" % ("是" if cfg.get("click_checkbox") else "否"))
    print("  开机启动延迟: %s 秒" % cfg.get("startup_delay"))
    print("  配置文件    : %s" % CONFIG_PATH)
    print("=" * 58)


def menu_credentials(cfg):
    while True:
        show_status(cfg)
        print("\n[账号密码]")
        print("  1) 修改账号")
        print("  2) 修改密码")
        print("  3) 一键设置账号+密码")
        print("  0) 返回上级")
        c = input_line("\n请选择: ")
        if c == "1":
            v = input_line("账号（直接回车不改）: ")
            if v:
                cfg["username"] = v
                save_config(cfg)
                print("  已保存账号: %s" % v)
        elif c == "2":
            v = input_password()
            if v:
                cfg["password"] = v
                cfg["password_b64"] = base64.b64encode(v.encode("utf-8")).decode("ascii")
                save_config(cfg)
                print("  已保存密码（长度 %d）" % len(v))
        elif c == "3":
            u = input_line("账号: ")
            p = input_password("密码: ")
            if u:
                cfg["username"] = u
            if p:
                cfg["password"] = p
                cfg["password_b64"] = base64.b64encode(p.encode("utf-8")).decode("ascii")
            save_config(cfg)
            print("  已保存。")
        elif c == "0":
            return
        else:
            print("  无效选择")


def menu_advanced(cfg):
    while True:
        print("\n[高级参数]（保持默认即可正常工作）")
        print("  1) 启用/停用自动登录    当前: %s" % ("启用" if cfg.get("enabled") else "停用"))
        print("  2) 窗口标题关键词        当前: %s" % cfg.get("window_title_keyword"))
        print("  3) 触发后延迟(秒)        当前: %s" % cfg.get("trigger_delay"))
        print("  4) 登录冷却(秒)          当前: %s" % cfg.get("cooldown_after_login"))
        print("  5) 开机自启延迟(秒)      当前: %s" % cfg.get("startup_delay"))
        print("  6) 自动校准按钮位置      当前: %s" % ("开" if cfg.get("auto_correct") else "关"))
        print("  7) 勾选\"记住账号\"框      当前: %s" % ("是" if cfg.get("click_checkbox") else "否"))
        print("  8) 打印详细日志          当前: %s" % ("是" if cfg.get("verbose") else "否"))
        print("  9) 恢复全部默认值")
        print("  0) 返回上级")
        c = input_line("\n请选择: ")
        if c == "1":
            cfg["enabled"] = input_bool("启用自动登录", cfg.get("enabled", True))
        elif c == "2":
            v = input_line("窗口标题关键词（aTrust 窗口标题里必须包含）: ")
            if v:
                cfg["window_title_keyword"] = v
        elif c == "3":
            cfg["trigger_delay"] = input_number("触发后等待多少秒再操作", cfg["trigger_delay"], 0, 10)
        elif c == "4":
            cfg["cooldown_after_login"] = input_number("登录后冷却秒数", cfg["cooldown_after_login"], 0, 3600)
        elif c == "5":
            cfg["startup_delay"] = input_number("开机自启后延迟监听的秒数", cfg["startup_delay"], 0, 600)
        elif c == "6":
            cfg["auto_correct"] = input_bool("自动搜索登录按钮位置", cfg.get("auto_correct", True))
        elif c == "7":
            cfg["click_checkbox"] = input_bool('勾选"记住账号"复选框', cfg.get("click_checkbox", False))
        elif c == "8":
            cfg["verbose"] = input_bool("打印详细日志", cfg.get("verbose", True))
        elif c == "9":
            if input_line("确认恢复默认值？输入 y 确认: ").lower() == "y":
                keep_u, keep_p = cfg.get("username"), get_password(cfg)
                cfg.clear()
                cfg.update(json.loads(json.dumps(DEFAULTS)))
                cfg["username"] = keep_u
                cfg["password"] = keep_p
                cfg["password_b64"] = base64.b64encode(keep_p.encode("utf-8")).decode("ascii") if keep_p else ""
                print("  已恢复默认（保留账号密码）")
        elif c == "0":
            save_config(cfg)
            return
        else:
            print("  无效选择")
            continue
        save_config(cfg)
        print("  已保存。")


def main():
    cfg = load_config()
    while True:
        show_status(cfg)
        print("\n" + "=" * 58)
        print("  aTrust 自动登录助手 · 命令行配置")
        print("=" * 58)
        print("  1) 设置账号和密码")
        print("  2) 高级参数")
        print("  3) 环境自检（--doctor，排查换机后的兼容性）")
        print("  4) 坐标校准（--calibrate，换分辨率/缩放后跑一次）")
        print("  5) 立即测试一次登录页识别（--test）")
        print("  6) 启动后台监听（无窗口）")
        print("  7) 停止后台监听")
        print("  0) 退出")
        c = input_line("\n请选择: ")
        if c == "1":
            menu_credentials(cfg)
        elif c == "2":
            menu_advanced(cfg)
        elif c == "3":
            run_tool("--doctor")
        elif c == "4":
            run_tool("--calibrate")
        elif c == "5":
            run_tool("--test")
        elif c == "6":
            run_tool("--quiet", wait=False)
        elif c == "7":
            run_tool("--stop")
        elif c == "0":
            save_config(cfg)
            print("\n已保存，再见。")
            return
        else:
            print("  无效选择")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n已取消。")
