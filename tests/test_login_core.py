# -*- coding: utf-8 -*-
import os
import unittest
from unittest.mock import Mock, patch

import atrust_autologin as login


class InputSafetyTests(unittest.TestCase):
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

    def test_process_image_mismatch_is_rejected(self):
        with patch.object(login, "window_pid", return_value=42), \
                patch.object(login, "_process_image_path",
                             return_value=r"C:\Program Files\other\other.exe"):
            self.assertFalse(login.trusted_window_process(
                10, {"trusted_executable_path": r"C:\Program Files\aTrust\aTrust.exe"}))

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


if __name__ == "__main__":
    unittest.main()
