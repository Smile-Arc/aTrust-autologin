# -*- coding: utf-8 -*-
"""GUI behavior regressions without opening a desktop or touching real settings."""
import copy
import importlib.util
from pathlib import Path
import queue
import sys
import threading
import types
import unittest
from unittest.mock import Mock, mock_open, patch


# These tests exercise controller methods only. CustomTkinter is optional for
# the standard-library CI job, so load a separate module with a widget stub.
spec = importlib.util.spec_from_file_location(
    "config_gui_under_test", Path(__file__).resolve().parents[1] / "config_gui.py")
gui = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"customtkinter": types.ModuleType("customtkinter")}):
    spec.loader.exec_module(gui)


class GuiBehaviorTests(unittest.TestCase):
    def test_process_image_lookup_preserves_64_bit_handle_and_closes_on_failure(self):
        self.assertIs(gui._KERNEL32.OpenProcess.restype, gui.wt.HANDLE)
        handle = 0x123456789
        api = Mock()
        api.OpenProcess.return_value = handle
        api.QueryFullProcessImageNameW.return_value = False
        with patch.object(gui, "_KERNEL32", api):
            self.assertEqual(gui._process_image_path(123), "")
        self.assertEqual(api.QueryFullProcessImageNameW.call_args.args[0], handle)
        api.CloseHandle.assert_called_once_with(handle)

    def test_autostart_can_create_missing_run_key(self):
        with patch.object(gui, "autostart_command", return_value='"app.exe" --autostart'), \
                patch.object(gui.winreg, "CreateKey") as create, \
                patch.object(gui.winreg, "SetValueEx") as write:
            self.assertTrue(gui.set_autostart(True)[0])
        create.assert_called_once_with(gui.winreg.HKEY_CURRENT_USER, gui.RUN_KEY_PATH)
        write.assert_called_once()

    def setUp(self):
        self.app = gui.App.__new__(gui.App)
        self.app.root = Mock()
        self.app.btn_start = Mock()
        self.app.btn_stop = Mock()
        self.app.status_badge = Mock()
        self.app.hero_title = Mock()
        self.app.save_bar = Mock()
        self.app._show_page = Mock()
        self.app.var_status = Mock()
        self.app.info = Mock()
        self.app._diag_cancel = threading.Event()
        self.app._diag_proc = None
        self.app._diag_lock = threading.Lock()
        self.app._diag_running = False
        self.app._close_after_diag = False
        self.app._dirty = False
        self.app.btn_cancel_diag = Mock()
        self.app.btn_test = Mock()
        self.app.btn_doctor = Mock()
        self.app.btn_calibrate = Mock()
        self.app.msg_queue = queue.Queue()
        self.app._external_listener = None
        self.app._log_tail_active = False

    class ImmediateThread:
        def __init__(self, target, daemon):
            self.target = target

        def start(self):
            self.target()

    def test_diagnostic_timeout_terminates_child_and_notifies_completion_once(self):
        proc = Mock()
        proc.poll.return_value = None
        self.app.save = Mock(return_value=True)
        self.app._after_diag = Mock()
        with patch.object(gui, "FROZEN", True), \
                patch.object(gui, "monitor_command", return_value=(["diagnostic.exe"], None)), \
                patch.object(gui, "spawn_noconsole", return_value=proc), \
                patch.object(gui, "stop_descendant_processes") as descendants, \
                patch.object(gui.os.path, "exists", return_value=False), \
                patch.object(gui.threading, "Thread", self.ImmediateThread):
            self.app.run_diag("--doctor", "doctor", timeout=0)
        self.assertTrue(proc.terminate.called)
        descendants.assert_called_once_with(proc.pid, gui.MAIN_EXE)
        self.assertEqual(sum(item is gui._DIAG_DONE for item in self.app.msg_queue.queue), 1)
        self.assertTrue(any("超过 0 秒" in item for item in self.app.msg_queue.queue
                            if isinstance(item, str)))
        self.app._drain_queue()
        self.app._after_diag.assert_called_once()

    def test_cancelled_diagnostic_kills_unresponsive_child(self):
        proc = Mock()
        proc.poll.return_value = None
        proc.wait.side_effect = [gui.subprocess.TimeoutExpired("diagnostic", 2), 0]
        self.app._diag_cancel.set()
        state, output = self.app._wait_diag_process(proc, timeout=60, capture=False)
        self.assertEqual((state, output), ("cancelled", ""))
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
        self.assertEqual(proc.wait.call_count, 2)

    def test_cancel_button_sets_cancellation_event_without_blocking_ui(self):
        self.app._diag_running = True
        self.app.cancel_diag()
        self.assertTrue(self.app._diag_cancel.is_set())
        self.app.btn_cancel_diag.configure.assert_called_once_with(
            state="disabled", text="正在取消…")
        self.app.info.assert_called_once()

    def test_calibration_cancel_keeps_original_config(self):
        preview = {"coords": {"design_size": [100, 100], "username": [10, 20]},
                   "login_button_color": [28, 110, 255]}
        with patch.object(gui, "load_config", return_value=copy.deepcopy(gui.DEFAULTS)), \
                patch.object(gui.messagebox, "askyesno", return_value=False), \
                patch.object(gui, "write_config") as write:
            self.app._confirm_calibration_preview(preview)
        write.assert_not_called()

    def test_calibration_confirmation_merges_latest_account_settings(self):
        preview = {"coords": {"design_size": [100, 100], "username": [10, 20]},
                   "login_button_color": [28, 110, 255]}
        original = copy.deepcopy(gui.DEFAULTS)
        latest = dict(copy.deepcopy(original), username="updated-while-previewing")
        with patch.object(gui, "load_config", side_effect=[original, latest]), \
                patch.object(gui.messagebox, "askyesno", return_value=True), \
                patch.object(gui, "write_config") as write:
            self.app._confirm_calibration_preview(preview)
        self.assertEqual(write.call_args.args[1]["username"], "updated-while-previewing")
        self.assertEqual(write.call_args.args[1]["coords"], preview["coords"])

    def test_calibration_output_queues_preview_separately_from_displayed_logs(self):
        self.app._queue_diag_output([
            "normal log", 'ATRUST_CALIBRATION={"coords": {}, "login_button_color": [1,2,3]}'])
        self.assertEqual(self.app.msg_queue.get_nowait(), "normal log")
        event = self.app.msg_queue.get_nowait()
        self.assertEqual(event[0], "calibration-preview")
        self.assertEqual(event[1]["login_button_color"], [1, 2, 3])

    def test_diagnostic_refresh_keeps_edits_made_while_task_runs(self):
        app = self.app
        app._dirty = False
        app.root = Mock()
        app.root.deiconify = Mock()
        app.root.lift = Mock()
        app.root.focus_force = Mock()
        app._diag_running = True
        app._coord_snapshot = {"username": "10, 20", "password": "30, 40",
                               "checkbox": "50, 60", "login_button": "70, 80",
                               "design_size": "100, 100"}
        app._saved_form_values = ("original-user", "original-password", True, "30",
                                  "10, 20", "30, 40", "50, 60", "70, 80",
                                  "100, 100", "old-client.exe")
        app._form_vars = []
        for value in app._saved_form_values:
            state = {"value": value}
            variable = Mock()
            variable.get.side_effect = lambda state=state: state["value"]
            variable.set.side_effect = lambda value, state=state: state.update(value=value)
            app._form_vars.append(variable)
        app.var_user = app._form_vars[0]
        app.var_pass = app._form_vars[1]
        app.var_enabled = app._form_vars[2]
        app.var_delay = app._form_vars[3]
        app.coord_vars = dict(zip(("username", "password", "checkbox", "login_button"),
                                  app._form_vars[4:8]))
        app.var_design = app._form_vars[8]
        app.var_trusted_path = app._form_vars[9]
        app.var_user.set("edited-user")
        app.var_trusted_path.set("new-client.exe")
        app.coord_vars["username"].set("99, 88")
        app.btn_test, app.btn_doctor, app.btn_calibrate = Mock(), Mock(), Mock()
        app.btn_cancel_diag = Mock()
        app.var_save_status, app.save_status, app.btn_save = Mock(), Mock(), Mock()
        app.info = Mock()
        fresh = {"coords": {"username": [1, 2], "password": [3, 4],
                            "checkbox": [5, 6], "login_button": [7, 8],
                            "design_size": [1000, 800]}}
        with patch.object(gui, "load_config", return_value=fresh):
            app._after_diag()
        self.assertEqual(app.coord_vars["username"].get(), "99, 88")
        self.assertEqual(app.coord_vars["password"].get(), "3, 4")
        self.assertEqual(app.var_design.get(), "1000, 800")
        self.assertEqual(app.var_user.get(), "edited-user")
        self.assertEqual(app.var_trusted_path.get(), "new-client.exe")
        self.assertTrue(app._dirty)

    def test_temporary_pause_persists_deadline_and_resumes_via_listener(self):
        app = self.app
        app._dirty = False
        app.var_enabled = Mock(get=Mock(return_value=True))
        app._form_vars = [app.var_enabled]
        app._saved_form_values = (True,)
        app.var_save_status, app.save_status, app.btn_save = Mock(), Mock(), Mock()
        cfg = {"enabled": True, "auto_resume_at": 0, "username": "user"}
        with patch.object(gui, "load_config", return_value=cfg), \
                patch.object(gui, "write_config", side_effect=lambda _path, data: data.copy()) as write, \
                patch.object(gui.time, "time", return_value=1000):
            self.assertTrue(app.pause_auto_login(600))
        saved = write.call_args.args[1]
        self.assertFalse(saved["enabled"])
        self.assertEqual(saved["auto_resume_at"], 1600)
        app.var_enabled.set.assert_called_once_with(False)
        self.assertFalse(app._dirty)

    def test_temporary_pause_does_not_override_permanent_manual_disable(self):
        app = self.app
        app._dirty = False
        app.var_enabled = Mock(get=Mock(return_value=False))
        with patch.object(gui, "load_config", return_value={"enabled": False,
                                                              "auto_resume_at": 0}), \
                patch.object(gui, "write_config") as write, \
                patch.object(gui.messagebox, "showinfo"):
            self.assertFalse(app.pause_auto_login(600))
        write.assert_not_called()

    def test_temporary_pause_write_failure_keeps_visible_and_saved_state(self):
        app = self.app
        app.var_enabled = Mock(get=Mock(return_value=True))
        app.cfg = {"enabled": True}
        app._saved_form_values = (True,)
        with patch.object(gui, "load_config", return_value={"enabled": True}), \
                patch.object(gui, "write_config", side_effect=OSError("read only")), \
                patch.object(gui.messagebox, "showerror") as error:
            self.assertFalse(app.pause_auto_login(600))
        error.assert_called_once()
        app.var_enabled.set.assert_not_called()
        app.var_status.set.assert_not_called()
        self.assertEqual(app.cfg, {"enabled": True})
        self.assertEqual(app._saved_form_values, (True,))

    def test_external_status_refresh_preserves_pause_message(self):
        app = self.app
        app.proc = None
        app.var_enabled = Mock(get=Mock(return_value=False))
        with patch.object(gui, "find_any_listener", return_value=(42, gui.MAIN_EXE)), \
                patch.object(gui, "load_config", return_value={"enabled": False, "auto_resume_at": 1600}), \
                patch.object(gui.time, "time", return_value=1000):
            app._check_external_monitor()
        self.assertIn("暂停中", app.var_status.set.call_args.args[0])

    def test_password_can_be_shown_and_hidden_on_successive_clicks(self):
        app = self.app
        options = {"show": "•"}
        app.entry_pass = Mock()
        app.entry_pass.cget.side_effect = options.get
        app.entry_pass.configure.side_effect = lambda **kwargs: options.update(kwargs)
        app.btn_pass_toggle = Mock()
        app._toggle_pass()
        self.assertEqual(options["show"], "")
        app.btn_pass_toggle.configure.assert_called_with(text="隐藏")
        app._toggle_pass()
        self.assertEqual(options["show"], "•")
        app.btn_pass_toggle.configure.assert_called_with(text="显示")

    def test_probe_countdown_does_not_sample_the_record_button(self):
        win, button, status = Mock(), Mock(), Mock()
        win.winfo_exists.return_value = True
        with patch.object(gui, "cursor_pos") as cursor:
            self.app._probe_record("username", win, button, status)
        cursor.assert_not_called()
        self.assertEqual(win.after.call_args.args[0], 1000)
        self.assertEqual(button.configure.call_args.kwargs["state"], "disabled")

    def test_probe_capture_updates_only_selected_field_without_saving(self):
        win, button, status = Mock(), Mock(), Mock()
        self.app.cfg = {"window_title_keyword": "aTrust"}
        self.app.var_design = Mock(get=Mock(return_value="1000, 800"))
        self.app.coord_vars = {"username": Mock(), "password": Mock()}
        with patch.object(gui, "cursor_pos", return_value=(500, 400)), \
                patch.object(gui, "probe_design_point", return_value=(200, 160)) as convert, \
                patch.object(gui, "write_config") as write:
            self.app._probe_record("username", win, button, status, remaining=0)
        convert.assert_called_once_with(self.app.cfg, (500, 400), [1000, 800])
        self.app.coord_vars["username"].set.assert_called_once_with("200, 160")
        self.app.coord_vars["password"].set.assert_not_called()
        write.assert_not_called()
        self.assertEqual(button.configure.call_args.kwargs["state"], "normal")

    def test_signature_verification_requires_valid_sangfor_signer(self):
        with patch.object(gui.shutil, "which", return_value="powershell.exe"), \
                patch.object(gui.subprocess, "run", return_value=Mock(
                    returncode=0, stdout="CN=Sangfor Technologies Inc., O=Sangfor\n")) as run:
            self.assertIn("Sangfor Technologies Inc.", gui.verify_sangfor_signature(
                r"C:\Program Files\aTrust\aTrustTray.exe"))
        self.assertIn("ATRUST_TARGET_IMAGE", run.call_args.kwargs["env"])
        for result in (Mock(returncode=2, stdout=""),
                       Mock(returncode=0, stdout="CN=Other Publisher")):
            with patch.object(gui.shutil, "which", return_value="powershell.exe"), \
                    patch.object(gui.subprocess, "run", return_value=result), \
                    self.assertRaises(ValueError):
                gui.verify_sangfor_signature(r"C:\Program Files\aTrust\aTrustTray.exe")

    def test_signature_verification_rejects_relative_paths_and_missing_powershell(self):
        with self.assertRaises(ValueError):
            gui.verify_sangfor_signature("aTrust.exe")
        with patch.object(gui.shutil, "which", return_value=None), \
                self.assertRaises(RuntimeError):
            gui.verify_sangfor_signature(r"C:\aTrust.exe")

    def test_client_discovery_skips_untrusted_candidates(self):
        core = Mock()
        core.list_windows_by_keyword.return_value = [
            {"hwnd": 11, "title": "aTrust", "own": False, "iconic": False, "cloaked": False},
            {"hwnd": 12, "title": "aTrust", "own": False, "iconic": True, "cloaked": False},
        ]
        core.is_target_window.return_value = True
        core.window_pid.return_value = 42
        core._process_image_path.return_value = r"C:\aTrust.exe"
        with patch.dict(sys.modules, {"atrust_autologin": core}), \
                patch.object(gui, "verify_sangfor_signature", side_effect=ValueError("untrusted")):
            self.assertEqual(gui.discover_signed_sangfor_clients({}), [])
        core.window_pid.assert_called_once_with(11)

    def test_diagnostic_report_redacts_credentials_and_profile_paths(self):
        self.app.log = Mock()
        self.app.log.get.return_value = (
            "account=SensitiveUser password_dpapi=TOP_SECRET\n"
            "config at C:\\Users\\Smile_Arc\\AppData\\Local\\config.json")
        self.app.var_pass = Mock(get=Mock(return_value="TOP_SECRET"))
        with patch.object(gui, "load_config", return_value={
                "username": "SensitiveUser", "enabled": True,
                "trusted_executable_path": r"C:\Users\Smile_Arc\aTrustTray.exe"}), \
                patch.object(gui, "external_monitor_pid", return_value=42), \
                patch.object(gui, "autostart_enabled", return_value=True):
            report = self.app._build_diagnostic_report()
        serialized = __import__("json").dumps(report, ensure_ascii=False)
        for secret in ("SensitiveUser", "TOP_SECRET", "password_dpapi=TOP_SECRET", "Smile_Arc"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(report["configuration"]["account"], "Se***er")
        self.assertTrue(report["listener"]["running"])
        self.assertEqual(report["listener"]["pid"], 42)
        self.assertEqual(report["configuration"]["trusted_client_name"], "aTrustTray.exe")

    def test_probe_capture_failure_preserves_existing_coordinate(self):
        win, button, status = Mock(), Mock(), Mock()
        self.app.cfg = {}
        self.app.var_design = Mock(get=Mock(return_value="1000, 800"))
        self.app.coord_vars = {"username": Mock()}
        with patch.object(gui, "cursor_pos", return_value=(500, 400)), \
                patch.object(gui, "probe_design_point", side_effect=ValueError("窗口不可信")):
            self.app._probe_record("username", win, button, status, remaining=0)
        self.app.coord_vars["username"].set.assert_not_called()
        self.assertIn("窗口不可信", status.set.call_args.args[0])
        self.assertEqual(button.configure.call_args.kwargs["state"], "normal")

    def test_probe_converts_client_point_to_existing_design_size(self):
        core = Mock()
        core._USER32.WindowFromPoint.return_value = 42
        core._USER32.GetAncestor.return_value = 24
        core.is_target_window.return_value = True
        core.trusted_window_process.return_value = "trusted.exe"
        core.window_client_origin.return_value = (-800, 100)
        core.get_client_size.return_value = (500, 400)
        with patch.dict(sys.modules, {"atrust_autologin": core}):
            self.assertEqual(gui.probe_design_point({}, (-550, 200), (1000, 800)), (500, 200))
            self.assertEqual(gui.probe_design_point({}, (-301, 499), (200, 200)), (199, 199))
            for point in ((-801, 200), (-300, 200), (-550, 500)):
                with self.subTest(point=point), self.assertRaises(ValueError):
                    gui.probe_design_point({}, point, (1000, 800))
            core.trusted_window_process.return_value = ""
            with self.assertRaises(ValueError):
                gui.probe_design_point({}, (-550, 200), (1000, 800))

    def test_existing_listener_enables_stop_without_launching_another_process(self):
        self.app.proc = None
        with patch.object(gui, "find_any_listener", return_value=(42, gui.MAIN_EXE)):
            self.app._check_external_monitor()
        self.app.btn_start.configure.assert_called_once_with(state="disabled")
        self.assertEqual(self.app.btn_stop.configure.call_args.kwargs["state"], "normal")

    def test_external_listener_disappearance_updates_visible_state(self):
        self.app.proc = None
        self.app._external_listener = (42, gui.MAIN_EXE)
        with patch.object(gui, "find_any_listener", return_value=(None, None)):
            self.app._check_external_monitor()
        self.assertIsNone(self.app._external_listener)
        self.assertEqual(self.app.btn_start.configure.call_args.kwargs["state"], "normal")
        self.assertIn("后台监听已退出", self.app.var_status.set.call_args.args[0])
        self.app.root.after.assert_called_once_with(1500, self.app._check_external_monitor)

    def test_existing_external_listener_starts_log_tail_only_once(self):
        self.app.proc = None
        with patch.object(gui, "FROZEN", True), \
                patch.object(gui, "find_any_listener", return_value=(42, gui.MAIN_EXE)), \
                patch.object(self.app, "_start_log_tail") as tail:
            self.app._check_external_monitor()
            self.app._external_listener = (42, gui.MAIN_EXE)
            self.app._check_external_monitor()
        self.assertEqual(tail.call_count, 1)

    def test_stale_start_verification_cannot_overwrite_a_new_process_status(self):
        old_proc = Mock()
        self.app.proc = Mock()
        self.app._verify_start(old_proc)
        old_proc.poll.assert_not_called()
        self.app.status_badge.configure.assert_not_called()
        self.app.root.after.assert_not_called()

    def test_process_exit_restores_start_button(self):
        proc = Mock(returncode=7)
        proc.poll.return_value = 7
        self.app.proc = proc
        self.app._watch_process(proc)
        self.assertIsNone(self.app.proc)
        self.app.btn_start.configure.assert_called_once_with(state="normal")
        self.assertEqual(self.app.btn_stop.configure.call_args.kwargs["state"], "disabled")
        self.app.info.assert_called_once()

    def test_packaged_stop_stops_bootloader_and_listener_child(self):
        proc = Mock(pid=100)
        proc.poll.return_value = None
        self.app.proc = proc
        with patch.object(gui, "FROZEN", True), \
                patch.object(gui, "stop_processes_in_directory", return_value=[100, 200]) as stop, \
                patch("builtins.open", mock_open(read_data="200")), \
                patch.object(gui.os, "remove") as remove, \
                patch.object(gui, "remove_identity") as remove_identity:
            self.app.stop()
        stop.assert_called_once_with(gui.SCRIPT_DIR, ["atrust_autologin.exe"])
        proc.terminate.assert_not_called()
        self.assertIsNone(self.app.proc)
        remove.assert_called_once_with(gui.MONITOR_PID_FILE)
        remove_identity.assert_called_once_with(gui.MONITOR_PID_FILE, 200)
        self.assertEqual(self.app.btn_start.configure.call_args.kwargs["state"], "normal")

    def test_packaged_stop_failure_preserves_running_status(self):
        proc = Mock(pid=100)
        proc.poll.return_value = None
        self.app.proc = proc
        with patch.object(gui, "FROZEN", True), \
                patch.object(gui, "stop_processes_in_directory", side_effect=OSError("denied")):
            self.app.stop()
        self.assertIs(self.app.proc, proc)
        self.app.status_badge.configure.assert_not_called()
        self.assertIn("停止失败", self.app.info.call_args.args[0])

    def test_reverting_changes_clears_unsaved_state(self):
        variable = Mock()
        variable.get.return_value = "saved"
        self.app._form_vars = [variable]
        self.app._saved_form_values = ("saved",)
        self.app.var_save_status = Mock()
        self.app.save_status = Mock()
        self.app.btn_save = Mock()
        variable.get.return_value = "changed"
        self.app._on_form_change()
        self.assertTrue(self.app._dirty)
        variable.get.return_value = "saved"
        self.app._on_form_change()
        self.assertFalse(self.app._dirty)

    def test_failed_save_keeps_unsaved_changes_and_does_not_reset_snapshot(self):
        app = self.app
        app._dirty = True
        app._password_unavailable = False
        app._saved_form_values = ("original",)
        app.var_user = Mock(get=Mock(return_value="user"))
        app.var_pass = Mock(get=Mock(return_value=""))
        app.var_enabled = Mock(get=Mock(return_value=True))
        app.var_delay = Mock(get=Mock(return_value="60"))
        app.coord_vars = {}
        app.var_design = Mock(get=Mock(return_value="1382, 854"))
        app._coord_snapshot = {"design_size": "1382, 854"}
        with patch.object(gui, "load_config", return_value=copy.deepcopy(gui.DEFAULTS)), \
                patch.object(gui, "write_config", side_effect=OSError("write denied")), \
                patch.object(gui.messagebox, "showerror"):
            self.assertFalse(app.save())
        self.assertTrue(app._dirty)
        self.assertEqual(app._saved_form_values, ("original",))

    def test_cancel_close_preserves_window_and_unsaved_changes(self):
        self.app._dirty = True
        with patch.object(gui.messagebox, "askyesnocancel", return_value=None):
            self.app.on_close()
        self.app.root.destroy.assert_not_called()
        self.assertTrue(self.app._dirty)

    def test_queue_backlog_yields_to_ui_event_loop(self):
        self.app.msg_queue = queue.Queue()
        for index in range(250):
            self.app.msg_queue.put(str(index))
        self.app._drain_queue()
        self.assertEqual(self.app.info.call_count, 100)
        self.assertEqual(self.app.msg_queue.qsize(), 150)
        self.app.root.after.assert_called_once()

    def test_log_does_not_scroll_away_from_history_being_read(self):
        app = self.app
        app.log = Mock()
        app.log.yview.return_value = (0.1, 0.3)
        app.log.index.return_value = "1502.0"
        gui.App.info(app, "new line")
        app.log.see.assert_not_called()
        app.log.delete.assert_called_once_with("1.0", "502.0")
        app.log.configure.assert_called_with(state="disabled")


if __name__ == "__main__":
    unittest.main()
