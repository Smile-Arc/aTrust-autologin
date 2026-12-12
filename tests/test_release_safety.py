# -*- coding: utf-8 -*-
import base64
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import zipfile

from build import repack_portable as portable
import process_control
import setup_installer
import uninstaller


class PortableReleaseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.src = self.root / "portable"
        self.src.mkdir()
        self.dst = self.root / "release.zip"
        self.template = self.root / "template.json"
        self.template.write_text(json.dumps({
            "username": "template-user", "password": "template-secret",
            "password_b64": "old-secret", "password_dpapi": "protected-secret",
            "password_future": "future-secret", "enabled": True,
        }), encoding="utf-8")
        for name in portable.EXPECTED:
            (self.src / name).write_text("payload", encoding="utf-8")
        (self.src / "config.json").write_text(
            '{"username":"private-user","password":"private-secret"}', encoding="utf-8")

    def test_archive_uses_empty_credentials_and_does_not_modify_user_config(self):
        original = (self.src / "config.json").read_bytes()
        portable.repack_portable(self.src, self.dst, self.template)
        with zipfile.ZipFile(self.dst) as archive:
            cfg = json.loads(archive.read("config.json"))
            self.assertEqual(set(archive.namelist()), set(portable.EXPECTED))
            self.assertIsNone(archive.testzip())
        self.assertEqual(cfg["username"], "")
        self.assertTrue(all(not value for key, value in cfg.items()
                            if key.startswith("password")))
        self.assertEqual((self.src / "config.json").read_bytes(), original)

    def test_missing_input_keeps_previous_release(self):
        self.dst.write_bytes(b"previous-release")
        (self.src / "config_gui.exe").unlink()
        with self.assertRaises(FileNotFoundError):
            portable.repack_portable(self.src, self.dst, self.template)
        self.assertEqual(self.dst.read_bytes(), b"previous-release")

    def test_replace_failure_keeps_previous_release_and_cleans_temporary(self):
        self.dst.write_bytes(b"previous-release")
        with patch.object(portable.os, "replace", side_effect=OSError("locked")):
            with self.assertRaises(OSError):
                portable.repack_portable(self.src, self.dst, self.template)
        self.assertEqual(self.dst.read_bytes(), b"previous-release")
        self.assertEqual(list(self.root.glob(".portable-*")), [])


class UninstallSafetyTests(unittest.TestCase):
    def test_cleanup_removes_current_and_legacy_shortcut_names(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(uninstaller, "shell_folder", side_effect=[directory, directory]):
            root = Path(directory)
            for name in (uninstaller.APP_NAME, *uninstaller.LEGACY_APP_NAMES):
                for prefix in ("", "卸载 "):
                    (root / (prefix + name + ".lnk")).write_bytes(b"owned-link")
            (root / "other-app.lnk").write_bytes(b"other-link")
            with patch.dict(uninstaller.os.environ, {"APPDATA": str(root / "missing")}):
                with patch.object(uninstaller, "shortcut_points_to", return_value=True):
                    uninstaller.cleanup_shortcuts("unused")
            self.assertEqual([path.name for path in root.iterdir()], ["other-app.lnk"])

    def test_foreign_shortcuts_survive_uninstall(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(uninstaller, "shell_folder", return_value=directory), \
                patch.object(uninstaller, "shortcut_points_to", return_value=False):
            shortcut = Path(directory) / (uninstaller.APP_NAME + ".lnk")
            shortcut.write_bytes(b"another-installation")
            uninstaller.cleanup_shortcuts(str(Path(directory) / "selected"))
            self.assertEqual(shortcut.read_bytes(), b"another-installation")

    def test_registry_cleanup_checks_each_installation_target(self):
        target = os.path.abspath("selected install")
        other = os.path.abspath("other install")
        for startup_owned, uninstall_owned in ((False, False), (True, False),
                                                 (False, True), (True, True)):
            with self.subTest(startup=startup_owned, uninstall=uninstall_owned), \
                    patch.object(uninstaller.winreg, "OpenKey"), \
                    patch.object(uninstaller.winreg, "QueryValueEx", side_effect=[
                        ('"%s" --autostart' % os.path.join(
                            target if startup_owned else other, "atrust_autologin.exe"), 1),
                        (target if uninstall_owned else other, 1)]), \
                    patch.object(uninstaller.winreg, "DeleteValue") as delete_value, \
                    patch.object(uninstaller.winreg, "DeleteKey") as delete_key:
                uninstaller.cleanup_registry(target)
                self.assertEqual(delete_value.call_count, int(startup_owned))
                self.assertEqual(delete_key.call_count, int(uninstall_owned))

    def test_startup_command_requires_exact_executable(self):
        target = os.path.abspath("selected install")
        executable = os.path.join(target, "atrust_autologin.exe")
        self.assertTrue(uninstaller._startup_points_to('"%s" --autostart' % executable, target))
        for command in ('"%s.backup"' % executable, '"' + executable,
                        '"%s"' % os.path.join(target, "config_gui.exe"), "", None):
            self.assertFalse(uninstaller._startup_points_to(command, target))

    def test_registry_permission_error_is_reported_before_removing_files(self):
        with patch.object(uninstaller, "installation_target", return_value=os.path.abspath("selected")), \
                patch.object(uninstaller, "stop_all"), \
                patch.object(uninstaller.winreg, "OpenKey", side_effect=PermissionError("denied")), \
                patch.object(uninstaller, "remove_files") as remove:
            with self.assertRaises(PermissionError):
                uninstaller.do_uninstall(os.path.abspath("selected"), False)
            remove.assert_not_called()

    def test_keep_config_and_unrelated_files_and_subdirectories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("config.json", "notes.txt", "uninstall.exe") + uninstaller.OWNED_FILES:
                (root / name).write_text("test", encoding="utf-8")
            (root / "personal").mkdir()
            (root / "personal" / "data.txt").write_text("keep", encoding="utf-8")
            uninstaller.remove_files(directory, delete_config=False)
            self.assertEqual({p.name for p in root.iterdir()},
                             {"config.json", "notes.txt", "uninstall.exe", "personal"})
            uninstaller.remove_files(directory, delete_config=True)
            self.assertFalse((root / "config.json").exists())
            self.assertTrue((root / "personal" / "data.txt").exists())

    def test_source_mode_rejects_uninstall_before_side_effects(self):
        with patch.object(uninstaller.sys, "frozen", False, create=True), \
                patch.object(uninstaller, "stop_all") as stop:
            self.assertEqual(uninstaller.uninstall_silent(), 1)
            with self.assertRaises(RuntimeError):
                uninstaller.do_uninstall(os.path.dirname(uninstaller.sys.executable), True)
            stop.assert_not_called()

    def test_foreign_target_rejected_before_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(uninstaller.sys, "frozen", True, create=True), \
                    patch.object(uninstaller.sys, "executable", os.path.join(directory, "uninstall.exe")), \
                    patch.object(uninstaller, "stop_all") as stop:
                with self.assertRaises(RuntimeError):
                    uninstaller.do_uninstall(os.path.join(directory, "other"), True)
                stop.assert_not_called()

    def test_deferred_cleanup_only_removes_self_and_empty_directory(self):
        # Mock the launch: never execute a cleanup process from the test suite.
        target = os.path.abspath("test 100% ! & ' unicode 安装")
        with patch.object(uninstaller.subprocess, "Popen") as launch:
            uninstaller.self_sweep(target)
        arguments = launch.call_args.args[0]
        script = base64.b64decode(arguments[-1]).decode("utf-16-le")
        self.assertEqual(arguments[0], "powershell")
        self.assertIn("Wait-Process", script)
        self.assertIn("-LiteralPath", script)
        self.assertIn("$false", script)
        self.assertNotIn("-Recurse", script)
        self.assertNotIn("rmdir", script)
        self.assertIn(target.replace("'", "''"), script)


class InstallerTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.src = self.root / "payload"
        self.target = self.root / "install"
        self.src.mkdir()
        self.target.mkdir()
        self.desktop = self.root / "desktop"
        self.desktop.mkdir()
        for index, name in enumerate(setup_installer.PAYLOAD_FILES):
            (self.src / name).write_bytes(("new-%d-" % index).encode() * 100)
            (self.target / name).write_bytes(("old-%d-" % index).encode() * 80)
        self.config = self.target / "config.json"
        self.config.write_bytes(b'{"username":"keep","password_dpapi":"sealed"}\n')

    def install_patches(self):
        return (
            patch.object(setup_installer, "payload_dir", return_value=str(self.src)),
            patch.object(setup_installer, "stop_running_apps"),
            patch.object(setup_installer, "_registry_key_snapshot", side_effect=[None, None]),
            patch.object(setup_installer, "_registry_value_snapshot", return_value=None),
            patch.object(setup_installer, "_restore_registry_key"),
            patch.object(setup_installer, "_restore_registry_value"),
            patch.object(setup_installer, "_restore_shortcuts"),
            patch.object(setup_installer, "register_uninstall"),
            patch.object(setup_installer, "set_autostart"),
            patch.object(setup_installer, "program_running", return_value=False),
            patch.object(setup_installer, "shell_folder",
                         side_effect=(str(self.desktop), None)),
        )

    def test_mid_replace_failure_restores_all_programs_and_keeps_config(self):
        old = {path.name: path.read_bytes() for path in self.target.glob("*.exe")}
        config = self.config.read_bytes()
        native_replace = os.replace
        failed = []

        def fail_once(source, destination):
            if Path(destination).name == "config_gui.exe" and \
                    "\\new\\" in str(source).lower() and not failed:
                failed.append(True)
                raise OSError("simulated locked destination")
            return native_replace(source, destination)

        patches = self.install_patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], \
                patches[5], patches[6], patches[7], patches[8], patches[9], \
                patches[10], \
                patch.object(setup_installer.os, "replace", side_effect=fail_once):
            with self.assertRaisesRegex(RuntimeError, "已回滚"):
                setup_installer.perform_install(str(self.target),
                    {"desktop": False, "startmenu": False, "autostart": False}, lambda *_: None)
        for name, content in old.items():
            self.assertEqual((self.target / name).read_bytes(), content)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(list(self.target.glob(".atrust-install-*")), [])

    def test_successful_upgrade_validates_payload_and_preserves_config(self):
        config = self.config.read_bytes()
        patches = self.install_patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4], \
                patches[5], patches[6], patches[7], patches[8], patches[9], patches[10]:
            self.assertEqual(setup_installer.perform_install(str(self.target),
                {"desktop": False, "startmenu": False, "autostart": False}, lambda *_: None),
                str(self.target))
        self.assertEqual(self.config.read_bytes(), config)
        for index, name in enumerate(setup_installer.PAYLOAD_FILES):
            self.assertEqual((self.target / name).read_bytes(), (self.src / name).read_bytes())
        icon_path = self.target / setup_installer.installed_icon_name()
        self.assertEqual(icon_path.read_bytes(),
                         Path(setup_installer.asset_path("app_icon.ico")).read_bytes())
        self.assertEqual(list(self.target.glob(".atrust-install-*")), [])

    def test_shortcut_creation_notifies_shell_to_refresh_cached_icon(self):
        shell32 = Mock()
        with patch.object(setup_installer.subprocess, "run"), \
                patch.object(setup_installer.os.path, "exists", return_value=True), \
                patch.object(setup_installer.ctypes, "windll",
                             SimpleNamespace(shell32=shell32), create=True):
            self.assertTrue(setup_installer.create_lnk("shortcut.lnk", "app.exe", ".",
                                                       icon="app.ico"))
        shell32.SHChangeNotify.assert_called_once_with(0x00002000, 0x0005, "shortcut.lnk", None)

    def test_shortcut_creation_failure_is_reported_even_when_old_link_exists(self):
        with patch.object(setup_installer.subprocess, "run", side_effect=OSError("denied")), \
                patch.object(setup_installer.os.path, "exists", return_value=True):
            self.assertFalse(setup_installer.create_lnk("shortcut.lnk", "app.exe", "."))

    def test_legacy_shortcut_is_migrated_only_if_exact_target_matches(self):
        target = str(self.target / "config_gui.exe")
        for output, accepted in ((target, True), (target.upper(), True),
                                  (str(self.root / "other" / "config_gui.exe"), False), ("", False)):
            with self.subTest(output=output), patch.object(setup_installer.subprocess, "run",
                    return_value=SimpleNamespace(stdout=output + "\n")):
                self.assertEqual(setup_installer.shortcut_points_to("old.lnk", target), accepted)

    def test_upgrade_refreshes_existing_shortcut_with_content_addressed_icon(self):
        desktop = self.root / "desktop"
        desktop.mkdir(exist_ok=True)
        shortcut = desktop / (setup_installer.APP_NAME + ".lnk")
        shortcut.write_bytes(b"old-shortcut")
        patches = self.install_patches()
        with contextlib.ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(setup_installer, "shortcut_points_to", return_value=True))
            create_link = stack.enter_context(patch.object(setup_installer, "create_lnk"))
            setup_installer.perform_install(str(self.target),
                {"desktop": False, "startmenu": False, "autostart": False}, lambda *_: None)

        self.assertTrue(shortcut.exists())
        create_link.assert_called_once()
        args = create_link.call_args
        self.assertEqual(args.args[0], str(shortcut))
        self.assertEqual(args.args[1], str(self.target / "config_gui.exe"))
        icon_path = Path(args.kwargs["icon"])
        self.assertEqual(icon_path.parent, self.target)
        self.assertEqual(icon_path.name, setup_installer.installed_icon_name())
        self.assertEqual(icon_path.read_bytes(), Path(setup_installer.asset_path("app_icon.ico")).read_bytes())

    def test_upgrade_migrates_legacy_shortcuts_even_when_options_unchecked(self):
        programs = self.root / "programs"
        programs.mkdir()
        old_paths = [self.desktop / (setup_installer.LEGACY_APP_NAMES[0] + ".lnk"),
                     programs / (setup_installer.LEGACY_APP_NAMES[0] + ".lnk"),
                     programs / ("卸载 " + setup_installer.LEGACY_APP_NAMES[0] + ".lnk")]
        for path in old_paths:
            path.write_bytes(b"old-shortcut")

        def create(path, *_args, **_kwargs):
            Path(path).write_bytes(b"new-shortcut")
            return True

        with contextlib.ExitStack() as stack:
            for item in self.install_patches():
                stack.enter_context(item)
            stack.enter_context(patch.object(setup_installer, "shell_folder",
                side_effect=[str(self.desktop), str(programs)]))
            stack.enter_context(patch.object(setup_installer, "shortcut_points_to", return_value=True))
            stack.enter_context(patch.object(setup_installer, "create_lnk", side_effect=create))
            setup_installer.perform_install(str(self.target), {}, lambda *_: None)
        self.assertTrue(all(not path.exists() for path in old_paths))
        self.assertTrue((self.desktop / (setup_installer.APP_NAME + ".lnk")).is_file())
        self.assertTrue((programs / (setup_installer.APP_NAME + ".lnk")).is_file())
        self.assertTrue((programs / ("卸载 " + setup_installer.APP_NAME + ".lnk")).is_file())

    def test_shortcut_migration_failure_restores_legacy_links_and_original_programs(self):
        restore_shortcuts = setup_installer._restore_shortcuts
        old_path = self.desktop / (setup_installer.LEGACY_APP_NAMES[0] + ".lnk")
        new_path = self.desktop / (setup_installer.APP_NAME + ".lnk")
        old_path.write_bytes(b"original-shortcut")
        old_program = (self.target / "config_gui.exe").read_bytes()
        for creation_fails in (False, True):
            with self.subTest(creation_fails=creation_fails), contextlib.ExitStack() as stack:
                for item in self.install_patches():
                    stack.enter_context(item)
                stack.enter_context(patch.object(setup_installer, "shortcut_points_to", return_value=True))
                stack.enter_context(patch.object(setup_installer, "_restore_shortcuts",
                                                wraps=restore_shortcuts))
                def create(path, *_args, **_kwargs):
                    if creation_fails:
                        return False
                    Path(path).write_bytes(b"new-shortcut")
                    return True
                stack.enter_context(patch.object(setup_installer, "create_lnk", side_effect=create))
                stack.enter_context(patch.object(setup_installer, "register_uninstall",
                                                side_effect=OSError("registration failed")))
                with self.assertRaisesRegex(RuntimeError, "已回滚"):
                    setup_installer.perform_install(str(self.target), {}, lambda *_: None)
            self.assertEqual(old_path.read_bytes(), b"original-shortcut")
            self.assertFalse(new_path.exists())
            self.assertEqual((self.target / "config_gui.exe").read_bytes(), old_program)

    def test_legacy_shortcut_to_other_installation_is_preserved(self):
        legacy = self.desktop / (setup_installer.LEGACY_APP_NAMES[0] + ".lnk")
        legacy.write_bytes(b"another-installation")
        with contextlib.ExitStack() as stack:
            for item in self.install_patches():
                stack.enter_context(item)
            stack.enter_context(patch.object(setup_installer, "shortcut_points_to", return_value=False))
            create = stack.enter_context(patch.object(setup_installer, "create_lnk"))
            setup_installer.perform_install(str(self.target), {}, lambda *_: None)
        self.assertEqual(legacy.read_bytes(), b"another-installation")
        create.assert_not_called()

    def test_current_shortcut_to_other_installation_blocks_before_process_stop(self):
        shortcut = self.desktop / (setup_installer.APP_NAME + ".lnk")
        shortcut.write_bytes(b"other-installation")
        with contextlib.ExitStack() as stack:
            for item in self.install_patches():
                stack.enter_context(item)
            stack.enter_context(patch.object(setup_installer, "shortcut_points_to", return_value=False))
            stop = stack.enter_context(patch.object(setup_installer, "stop_running_apps"))
            with self.assertRaisesRegex(OSError, "其他安装"):
                setup_installer.perform_install(str(self.target), {"desktop": True}, lambda *_: None)
        stop.assert_not_called()
        self.assertEqual(shortcut.read_bytes(), b"other-installation")

    def test_registry_failure_after_replacement_rolls_back_files_and_metadata(self):
        old = {path.name: path.read_bytes() for path in self.target.glob("*.exe")}
        config = self.config.read_bytes()
        patches = self.install_patches()
        with patches[0], patches[1], patches[2], patches[3], patches[4] as restore_key, \
                patches[5] as restore_value, patches[6] as restore_shortcuts, \
                patch.object(setup_installer, "register_uninstall", side_effect=OSError("registry denied")), \
                patches[8], patches[9], patches[10]:
            with self.assertRaisesRegex(RuntimeError, "已回滚"):
                setup_installer.perform_install(str(self.target),
                    {"desktop": False, "startmenu": False, "autostart": False}, lambda *_: None)
        restore_key.assert_called_once_with(setup_installer.UNINSTALL_REG, None)
        restore_value.assert_called_once_with(setup_installer.RUN_KEY_PATH,
                                               setup_installer.RUN_VALUE_NAME, None)
        restore_shortcuts.assert_called_once_with({})
        for name, content in old.items():
            self.assertEqual((self.target / name).read_bytes(), content)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertFalse((self.target / setup_installer.installed_icon_name()).exists())
        self.assertEqual(list(self.target.glob(".atrust-install-*")), [])

    def test_upgrade_restores_running_listener_after_success_and_after_rollback(self):
        for fail in (False, True):
            with self.subTest(rollback=fail), contextlib.ExitStack() as stack:
                for item in self.install_patches():
                    stack.enter_context(item)
                stack.enter_context(patch.object(setup_installer, "program_running",
                                                 side_effect=[True, False]))
                restart = stack.enter_context(patch.object(setup_installer, "restart_listener"))
                if fail:
                    stack.enter_context(patch.object(setup_installer, "register_uninstall",
                                                     side_effect=OSError("denied")))
                    with self.assertRaises(RuntimeError):
                        setup_installer.perform_install(str(self.target), {}, lambda *_: None)
                else:
                    setup_installer.perform_install(str(self.target), {}, lambda *_: None)
                restart.assert_called_once_with(str(self.target))


class RegistryRollbackTests(unittest.TestCase):
    def test_restore_run_value_does_not_delete_other_startup_entries(self):
        with patch.object(setup_installer.winreg, "OpenKey") as open_key, \
                patch.object(setup_installer.winreg, "DeleteValue") as delete_value, \
                patch.object(setup_installer.winreg, "CreateKey") as create_key, \
                patch.object(setup_installer.winreg, "SetValueEx") as set_value:
            setup_installer._restore_registry_value(
                setup_installer.RUN_KEY_PATH, "aTrustAutoLogin", ('"old.exe" --autostart', 1))
        open_key.assert_called_once()
        delete_value.assert_called_once()
        set_value.assert_called_once()
        self.assertEqual(delete_value.call_args.args[1], "aTrustAutoLogin")
        self.assertNotEqual(delete_value.call_args.args[1], "")

    def test_install_and_uninstall_pass_selected_target(self):
        for module, operation in ((setup_installer, setup_installer.stop_running_apps),
                                  (uninstaller, uninstaller.stop_all)):
            with self.subTest(module=module.__name__):
                with patch.object(module, "stop_processes_in_directory") as stop:
                    operation("selected-target")
                self.assertEqual(stop.call_args.args[0], "selected-target")
                self.assertIn("atrust_autologin.exe", stop.call_args.args[1])


class ProcessIdentityTests(unittest.TestCase):
    def fake_api(self, image_path):
        api = Mock()
        api.OpenProcess.return_value = 77
        def query(handle, flags, buffer, length):
            buffer.value = image_path
            return True
        api.QueryFullProcessImageNameW.side_effect = query
        api.TerminateProcess.return_value = True
        api.WaitForSingleObject.return_value = 0
        return api

    def test_other_installation_is_not_terminated(self):
        api = self.fake_api(os.path.abspath("other/atrust_autologin.exe"))
        self.assertFalse(process_control._stop_matching_process(
            api, 100, os.path.abspath("selected/atrust_autologin.exe")))
        api.TerminateProcess.assert_not_called()
        api.CloseHandle.assert_called_once_with(77)

    def test_query_and_terminate_use_the_same_handle(self):
        image = os.path.abspath("selected/atrust_autologin.exe")
        api = self.fake_api(image)
        self.assertTrue(process_control._stop_matching_process(api, 100, image))
        api.TerminateProcess.assert_called_once_with(77, 0)
        api.WaitForSingleObject.assert_called_once_with(77, 10000)
        api.CloseHandle.assert_called_once_with(77)

    def test_failed_query_never_terminates(self):
        api = self.fake_api("unused")
        api.QueryFullProcessImageNameW.side_effect = None
        api.QueryFullProcessImageNameW.return_value = False
        with self.assertRaises(OSError):
            process_control._stop_matching_process(api, 100, "selected")
        api.TerminateProcess.assert_not_called()
        api.CloseHandle.assert_called_once_with(77)


if __name__ == "__main__":
    unittest.main()
