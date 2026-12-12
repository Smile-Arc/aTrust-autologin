# -*- coding: utf-8 -*-
import os
import contextlib
import io
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import atrust_autologin as login


class InputSafetyTests(unittest.TestCase):
    def test_each_input_guard_rejects_target_changes_and_occlusion(self):
        geometry = ((100, 100), (1000, 800))
        for changed in ("pid", "process", "foreground", "origin", "size", "occlusion", "bounds"):
            with self.subTest(changed=changed), contextlib.ExitStack() as stack:
                stack.enter_context(patch.object(login, "is_target_window", return_value=True))
                stack.enter_context(patch.object(login, "window_pid", return_value=101 if changed == "pid" else 100))
                stack.enter_context(patch.object(login, "trusted_window_process", return_value="" if changed == "process" else "trusted.exe"))
                stack.enter_context(patch.object(login._USER32, "GetForegroundWindow", return_value=43 if changed == "foreground" else 42))
                stack.enter_context(patch.object(login, "window_client_origin", return_value=(101, 100) if changed == "origin" else geometry[0]))
                stack.enter_context(patch.object(login, "get_client_size", return_value=(999, 800) if changed == "size" else geometry[1]))
                stack.enter_context(patch.object(login._USER32, "WindowFromPoint", return_value=1))
                stack.enter_context(patch.object(login._USER32, "GetAncestor", return_value=43 if changed == "occlusion" else 42))
                with self.assertRaises(login.LoginAborted):
                    login._require_login_target(42, {}, 100, geometry,
                                                point=(0, 0) if changed == "bounds" else (110, 110))

    def test_corrupt_config_with_expired_pause_is_never_overwritten_by_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"broken":', encoding="utf-8")
            cached = dict(login.DEFAULT_CONFIG, enabled=False, auto_resume_at=1)
            with patch.object(login, "CONFIG_PATH", str(path)), \
                    patch.object(login, "_config_cache", {
                        "data": cached, "mtime": None, "failed_mtime": None}), \
                    patch.object(login, "log"), patch.object(login, "save_config") as save:
                cfg = login.load_config()
                self.assertFalse(cfg["enabled"])
                self.assertEqual(login._expire_timed_pause(cfg, now=100), (cfg, False))
                save.assert_not_called()
            self.assertEqual(path.read_text(encoding="utf-8"), '{"broken":')

    def test_calibration_rejects_untrusted_target_before_activation_or_capture(self):
        with patch.object(login, "find_atrust_window", return_value=[42]), \
                patch.object(login, "window_class", return_value="Chrome_WidgetWin_1"), \
                patch.object(login, "window_text", return_value="aTrust"), \
                patch.object(login, "get_client_size", return_value=(1000, 800)), \
                patch.object(login, "trusted_window_process", return_value=""), \
                patch.object(login, "activate_window") as activate, \
                patch.object(login, "grab_screen") as grab, \
                patch.object(login, "save_config") as save, \
                patch("builtins.input", return_value=""), contextlib.redirect_stdout(io.StringIO()):
            login.calibrate_mode({}, preview_only=True)
        activate.assert_not_called()
        grab.assert_not_called()
        save.assert_not_called()

    def test_submitted_login_page_blocks_later_events_until_explicit_resume(self):
        with patch.dict(login._submitted_targets, {42: 100}, clear=True), \
                patch.object(login, "_last_login_ts", 0), \
                patch.object(login.time, "monotonic", return_value=1000), \
                patch.object(login, "window_pid", return_value=100), \
                patch.object(login, "is_target_window", return_value=True), \
                patch.object(login, "_allow_detect") as detect, \
                patch.object(login, "do_login") as submit, \
                patch.object(login, "_queue_visible_windows") as scan:
            login.handle_event(42, {"enabled": True})
            detect.assert_not_called()
            submit.assert_not_called()
            login._config_enabled_transition(False, {"enabled": True})
            self.assertEqual(login._submitted_targets, {})
            scan.assert_called_once()

    def test_submitted_window_guard_resets_after_page_transition(self):
        with patch.dict(login._submitted_targets, {42: 100}, clear=True), \
                patch.object(login, "window_pid", return_value=100), \
                patch.object(login, "is_target_window", return_value=True), \
                patch.object(login._USER32, "GetForegroundWindow", return_value=42), \
                patch.object(login, "button_color_at", return_value=(255, 255, 255)), \
                patch.object(login, "button_color_match", return_value=False):
            login._refresh_submitted_targets({})
            self.assertEqual(login._submitted_targets, {})

    def test_pause_resume_write_failure_stays_paused_and_limits_retries(self):
        cfg = {"enabled": False, "auto_resume_at": 1000}
        with patch.object(login, "_pause_resume_retry_at", 0), \
                patch.object(login.time, "monotonic", return_value=10) as clock, \
                patch.object(login, "save_config", side_effect=OSError("read only")) as save, \
                patch.object(login, "log") as log:
            self.assertEqual(login._expire_timed_pause(cfg, now=1001), (cfg, False))
            self.assertEqual(login._expire_timed_pause(cfg, now=1002), (cfg, False))
            save.assert_called_once()
            log.assert_called_once()
            self.assertFalse(cfg["enabled"])
            clock.return_value = 41
            login._expire_timed_pause(cfg, now=1032)
            self.assertEqual(save.call_count, 2)

    def test_pause_resume_survives_metadata_read_failure_after_save(self):
        cfg = {"enabled": False, "auto_resume_at": 1000}
        before = dict(login._config_cache)
        try:
            with patch.object(login, "_pause_resume_retry_at", 0), \
                    patch.object(login, "save_config", side_effect=lambda _path, value: value), \
                    patch.object(login.os, "stat", side_effect=OSError("temporarily unavailable")), \
                    patch.object(login, "log"):
                active, resumed = login._expire_timed_pause(cfg, now=1001)
            self.assertTrue(resumed)
            self.assertTrue(active["enabled"])
            self.assertIsNone(login._config_cache["mtime"])
        finally:
            login._config_cache.clear()
            login._config_cache.update(before)

    def test_reenable_queues_already_open_login_windows(self):
        login._pending.clear()
        with patch.object(login, "find_atrust_window", return_value=[11, 12]), \
                patch.object(login, "log") as log:
            self.assertTrue(login._config_enabled_transition(False, {
                "enabled": True, "window_title_keyword": "aTrust",
                "min_client_size": [550, 300]}))
        self.assertEqual(login._pending, [11, 12])
        log.assert_called_once()

    def test_staying_disabled_does_not_scan_and_disabling_logs_transition(self):
        with patch.object(login, "find_atrust_window") as find, patch.object(login, "log") as log:
            self.assertFalse(login._config_enabled_transition(False, {"enabled": False}))
            self.assertFalse(login._config_enabled_transition(True, {"enabled": False}))
        find.assert_not_called()
        log.assert_called_once()

    def test_resume_gap_triggers_only_after_threshold(self):
        self.assertFalse(login._clock_resume_detected(100, 80, 110, 90))
        self.assertTrue(login._clock_resume_detected(100, 80, 140, 90))

    def test_timed_pause_waits_until_deadline_then_saves_single_resume(self):
        cache_before = dict(login._config_cache)
        cfg = {"enabled": False, "auto_resume_at": 1200, "username": "safe"}
        with patch.object(login, "save_config", side_effect=lambda _path, value: value.copy()) as save, \
                patch.object(login.os, "stat", return_value=Mock(st_mtime_ns=10, st_size=20)), \
                patch.object(login, "log") as log:
            unchanged, resumed = login._expire_timed_pause(cfg, now=1199)
            self.assertFalse(resumed)
            self.assertIs(unchanged, cfg)
            active, resumed = login._expire_timed_pause(cfg, now=1200)
        try:
            self.assertTrue(resumed)
            self.assertTrue(active["enabled"])
            self.assertEqual(active["auto_resume_at"], 0)
            self.assertEqual(active["username"], "safe")
            save.assert_called_once()
            log.assert_called_once()
            self.assertEqual(login._config_cache["mtime"], (10, 20))
        finally:
            login._config_cache.clear()
            login._config_cache.update(cache_before)

    def test_doctor_preserves_clipboard_and_masks_account_in_output(self):
        output = io.StringIO()
        with patch.object(login, "screen_size", return_value=(1920, 1080)), \
                patch.object(login, "_is_admin", return_value=False), \
                patch.object(login, "enum_windows"), \
                patch.object(login, "grab_screen", return_value=object()), \
                patch.object(login, "screen_pixel", return_value=(0, 0, 0)), \
                patch.object(login, "list_windows_by_keyword", return_value=[]), \
                patch.object(login, "get_password", return_value="saved"), \
                patch.object(login, "clipboard_set") as write, \
                patch.object(login, "clipboard_get") as read, \
                patch.object(login._USER32, "GetDC", return_value=0), \
                patch.object(login._USER32, "SendInput", return_value=0), \
                contextlib.redirect_stdout(output):
            login.doctor_mode({"username": "12345678901", "coords": {"design_size": [1382, 854]}})
        write.assert_not_called()
        read.assert_not_called()
        self.assertNotIn("12345678901", output.getvalue())
        self.assertIn("123****01", output.getvalue())

    def test_unicode_input_preserves_surrogate_pair_and_checks_send_result(self):
        captured = []

        def capture(items):
            captured.append([items[i].ki.wScan for i in range(len(items)) if i % 2 == 0])
            return True

        with patch.object(login, "_send_input", side_effect=capture):
            self.assertTrue(login.type_unicode("A😀"))
        self.assertEqual(captured, [[0x41, 0xD83D, 0xDE00]])

    def test_unicode_input_reports_partial_send(self):
        with patch.object(login, "_send_input", return_value=False):
            self.assertFalse(login.type_unicode("password"))

    def test_process_image_allowlist_accepts_known_client(self):
        with patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_process_image_path",
                             return_value=r"C:\Program Files\aTrust\aTrustAgent.exe"):
            self.assertTrue(login.trusted_window_process(
                10, {"trusted_executable_path": "", "trusted_executable_names": ["atrustagent.exe"]}))

    def test_old_and_new_product_titles_are_excluded_from_login_targets(self):
        for title in ("aTrust 登录助手", "aTrust 登录助手 · 安装向导", "aTrust 自动登录助手"):
            with self.subTest(title=title), \
                    patch.object(login, "window_pid", return_value=0), \
                    patch.object(login, "window_class", return_value="GenericWindow"), \
                    patch.object(login, "window_text", return_value=title), \
                    patch.object(login, "_process_image_path") as path:
                self.assertTrue(login.is_own_window(100))
                path.assert_not_called()

    def test_process_image_mismatch_is_rejected(self):
        with patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_process_image_path",
                             return_value=r"C:\Program Files\other\other.exe"):
            self.assertFalse(login.trusted_window_process(
                10, {"trusted_executable_path": r"C:\Program Files\aTrust\aTrust.exe"}))

    def test_exact_path_accepts_tray_client_without_widening_name_allowlist(self):
        path = r"C:\Program Files (x86)\Sangfor\aTrust\aTrustTray\aTrustTray.exe"
        with patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_process_image_path", return_value=path):
            self.assertEqual(login.trusted_window_process(
                10, {"trusted_executable_path": path,
                     "trusted_executable_names": ["atrust.exe", "atrustagent.exe"]}), path)

    def test_exact_path_rejects_same_client_name_in_another_directory(self):
        with patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_process_image_path", return_value=r"C:\Other\aTrustTray.exe"):
            self.assertFalse(login.trusted_window_process(10, {
                "trusted_executable_path":
                    r"C:\Program Files (x86)\Sangfor\aTrust\aTrustTray\aTrustTray.exe"}))

    def test_login_stops_before_submit_when_credential_injection_fails(self):
        hwnd = 10
        cfg = {
            "enabled": True, "username": "user", "password": "secret",
            "trusted_executable_path": r"C:\aTrust\aTrust.exe",
            "coords": {"username": [1, 1], "password": [1, 2],
                        "checkbox": [1, 3], "login_button": [1, 4],
                        "design_size": [100, 100]},
            "auto_correct": False, "click_checkbox": False,
        }
        with patch.object(login, "trusted_window_process", return_value=r"C:\aTrust\aTrust.exe"), \
                patch.object(login, "get_password", return_value="secret"), \
                patch.object(login, "resolve_points", return_value=({
                    "username": (1, 1), "password": (1, 2), "checkbox": (1, 3),
                    "login_button": (1, 4)}, "fixed")), \
                patch.object(login, "window_client_origin", return_value=(100, 100)), \
                patch.object(login, "get_client_size", return_value=(1000, 800)), \
                patch.object(login, "activate_window"), \
                patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_require_login_target"), \
                patch.object(login, "send_keys", return_value=True), \
                patch.object(login, "paste_text", side_effect=[True, False]), \
                patch.object(login, "mouse_click", return_value=True) as click, \
                patch.object(login, "log"):
            with patch.object(login._USER32, "GetForegroundWindow", return_value=hwnd):
                self.assertFalse(login.do_login(hwnd, cfg))
        # A failed password injection must never reach the submit button.
        self.assertEqual(click.call_count, 2)

    def test_post_submit_status_is_deferred_without_retaining_credentials(self):
        pending = login._pending_login_results
        before = len(pending)
        cfg = {"username": "user", "password": "secret", "coords": {
            "login_button": [1, 2], "design_size": [100, 100]}}
        with patch.object(login.time, "monotonic", return_value=10):
            with patch.dict(login._submitted_targets, {}, clear=True):
                login._schedule_login_result_check(99, cfg)
        self.assertEqual(len(pending), before + 1)
        self.assertEqual(pending[-1][0], 13)
        self.assertNotIn("password", pending[-1][2])
        pending.pop()

    def test_post_submit_check_classifies_visible_login_page_without_retry(self):
        old = login._pending_login_results[:]
        login._pending_login_results[:] = [(0, 7, {
            "window_title_keyword": "aTrust", "min_client_size": [550, 300],
            "coords": {"login_button": [1, 2], "design_size": [100, 100]},
            "login_button_color": [28, 110, 255], "color_tolerance": 40})]
        try:
            with patch.object(login, "is_target_window", return_value=True), \
                    patch.object(login, "button_color_match", return_value=True) as match, \
                    patch.object(login, "log") as log:
                login._process_login_result_checks(now=1)
            match.assert_called_once()
            self.assertEqual(login._pending_login_results, [])
            self.assertIn("不会自动重试", log.call_args.args[0])
        finally:
            login._pending_login_results[:] = old

    def test_post_submit_check_reports_transition_as_unconfirmed(self):
        old = login._pending_login_results[:]
        login._pending_login_results[:] = [(0, 7, {
            "window_title_keyword": "aTrust", "min_client_size": [550, 300],
            "coords": {"login_button": [1, 2], "design_size": [100, 100]},
            "login_button_color": [28, 110, 255], "color_tolerance": 40})]
        try:
            with patch.object(login, "is_target_window", return_value=True), \
                    patch.object(login, "button_color_match", return_value=False), \
                    patch.object(login, "log") as log:
                login._process_login_result_checks(now=1)
            self.assertIn("page_transitioned_unconfirmed", log.call_args.args[0])
            self.assertIn("人工确认", log.call_args.args[0])
        finally:
            login._pending_login_results[:] = old


if __name__ == "__main__":
    unittest.main()
