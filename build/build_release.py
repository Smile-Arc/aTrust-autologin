# -*- coding: utf-8 -*-
"""Build all application executables and a self-contained test installer.

Run from any working directory with the repository's Python environment:
    python build/build_release.py
Artifacts are written only under release-dist/ and release-build/.
"""
from pathlib import Path
import argparse
import subprocess
import sys


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app_metadata import APP_VERSION
DIST = ROOT / "release-dist"
WORK = ROOT / "release-build"
ASSETS = ROOT / "build"
ICON = ASSETS / "app_icon.ico"


def run_pyi(name, script, mode, version_file, extras=(), icon=None):
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--onefile", mode, "--name", name,
        "--distpath", str(DIST), "--workpath", str(WORK / name),
        "--specpath", str(WORK / "spec"), "--icon", str(icon or ICON),
        "--version-file", str(ASSETS / version_file),
    ]
    command.extend(extras)
    command.append(str(ROOT / script))
    subprocess.run(command, cwd=str(ROOT), check=True)
    executable = DIST / (name + ".exe")
    if not executable.is_file() or executable.stat().st_size < 100_000:
        raise RuntimeError("PyInstaller did not produce a valid executable: %s" % executable)
    return executable


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", action="store_true", help="Build a versioned stable installer")
    args = parser.parse_args()
    if not ICON.is_file() or not (ASSETS / "version_aTrustAutoLogin_Setup.txt").is_file():
        raise SystemExit("Missing build assets. Restore build/app_icon.ico and build/version_*.txt first.")
    DIST.mkdir(exist_ok=True)
    WORK.mkdir(exist_ok=True)
    subprocess.run([sys.executable, str(ASSETS / "gen_assets.py")], cwd=ROOT, check=True)
    branding = []
    for asset in sorted(ASSETS.glob("*_icon*.png")) + sorted(ASSETS.glob("*_icon.ico")):
        branding.extend(("--add-data", "%s;assets" % asset))

    main_exe = run_pyi("atrust_autologin", "atrust_autologin.py", "--noconsole",
                       "version_atrust_autologin.txt", ("--add-data", "%s;assets" % ICON,))
    gui_exe = run_pyi("config_gui", "config_gui.py", "--windowed",
                      "version_config_gui.txt", ("--collect-all", "customtkinter", *branding))
    cli_exe = run_pyi("config_cli", "config_cli.py", "--console",
                      "version_config_cli.txt")
    uninstall_exe = run_pyi("uninstall", "uninstaller.py", "--windowed",
                            "version_uninstall.txt", branding, icon=ASSETS / "uninstall_icon.ico")

    payload = []
    for executable in (main_exe, gui_exe, cli_exe, uninstall_exe):
        payload.extend(("--add-binary", "%s;payload" % executable))
    installer_name = ("aTrustAutoLogin_Setup-v%s" % APP_VERSION if args.release
                      else "aTrustAutoLogin_Setup-test")
    installer = run_pyi(installer_name, "setup_installer.py", "--windowed",
                         "version_aTrustAutoLogin_Setup.txt", (*payload, *branding),
                         icon=ASSETS / "setup_icon.ico")

    print("\n%s installer created:" % ("Release" if args.release else "Test"))
    print("  %s" % installer)
    print("  %.1f MB" % (installer.stat().st_size / 1048576.0))
    print("Embedded payload:")
    for executable in (main_exe, gui_exe, cli_exe, uninstall_exe):
        print("  %s: %.1f MB" % (executable.name, executable.stat().st_size / 1048576.0))


if __name__ == "__main__":
    main()
