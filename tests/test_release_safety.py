# -*- coding: utf-8 -*-
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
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
