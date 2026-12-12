"""Tray controller tests and a temporary native icon without a live listener."""
import ctypes
import sys
import unittest
from unittest.mock import Mock, patch

import atrust_autologin as login
from listener_tray import ListenerTray


class TrayBehaviorTests(unittest.TestCase):
    def test_failed_resume_keeps_duplicate_submission_guard(self):
        with patch.object(login, "load_config", return_value={"enabled": True}), \
                patch.object(login, "save_config", side_effect=OSError("read only")), \
                patch.dict(login._submitted_targets, {42: 100}, clear=True):
            with self.assertRaises(OSError):
                login._tray_command("resume")
            self.assertEqual(login._submitted_targets, {42: 100})

    def test_pause_and_resume_persist_without_changing_credentials(self):
        cfg = {"enabled": True, "username": "keep", "password_dpapi": "sealed"}
        for action, enabled, deadline in (("pause600", False, 1600),
                                           ("pause1800", False, 2800), ("resume", True, 0)):
            with self.subTest(action=action), patch.object(login, "load_config", return_value=cfg), \
                    patch.object(login, "save_config", side_effect=lambda _path, value: value) as save, \
                    patch.object(login.time, "time", return_value=1000), \
                    patch.object(login, "_config_cache", {}), \
                    patch.object(login, "_queue_visible_windows") as scan, \
                    patch.object(login, "log"):
                login._tray_command(action)
                stored = save.call_args.args[1]
                self.assertEqual(stored["enabled"], enabled)
                self.assertEqual(stored["auto_resume_at"], deadline)
                self.assertEqual(stored["password_dpapi"], "sealed")
                self.assertEqual(scan.call_count, 1 if enabled else 0)
        self.assertTrue(cfg["enabled"])

    def test_pause_write_failure_does_not_change_cached_or_loaded_state(self):
        cfg = {"enabled": True}
        with patch.object(login, "load_config", return_value=cfg), \
                patch.object(login, "save_config", side_effect=OSError("read only")), \
                patch.object(login, "_config_cache", {"data": cfg}) as cache:
            with self.assertRaises(OSError):
                login._tray_command("pause600")
            self.assertEqual(cache["data"], {"enabled": True})

    def test_notifications_queue_rechecks_and_bad_commands_are_contained(self):
        tray = ListenerTray.__new__(ListenerTray)
        tray.resume_check, tray.command, tray.log = Mock(), Mock(side_effect=OSError()), Mock()
        tray.user = Mock()
        tray.taskbar_created = 50000
        tray._dispatch(1, 0x2B1, 8, 0)
        tray._dispatch(1, 0x218, 18, 0)
        self.assertEqual(tray.resume_check.call_count, 2)
        tray._dispatch(1, 0x8001, 0, 0x203)
        tray.log.assert_called_once()

    @unittest.skipUnless(sys.platform == "win32", "Native tray requires Windows")
    def test_native_tray_creates_updates_receives_unlock_and_cleans_up(self):
        from pathlib import Path
        resume = Mock()
        tray = ListenerTray(Mock(), resume, Mock(),
                            str(Path(__file__).resolve().parents[1] / "build" / "app_icon.ico"))
        try:
            self.assertTrue(tray.window)
            self.assertTrue(tray.icon)
            tray.update(False)
            self.assertIn("已暂停", tray.data.tip)
            tray.user.PostMessageW(tray.window, 0x2B1, 8, 0)
            login.pump_messages(100)
            resume.assert_called_once_with("电脑解锁")
        finally:
            tray.close()
        self.assertIsNone(tray.window)
        self.assertIsNone(tray.icon)


if __name__ == "__main__":
    unittest.main()
