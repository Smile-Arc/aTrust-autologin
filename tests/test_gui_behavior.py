# -*- coding: utf-8 -*-
"""GUI behavior regressions without opening a desktop or touching real settings."""
import copy
import importlib.util
from pathlib import Path
import queue
import sys
import types
import unittest
from unittest.mock import Mock, patch


# These tests exercise controller methods only. CustomTkinter is optional for
# the standard-library CI job, so load a separate module with a widget stub.
spec = importlib.util.spec_from_file_location(
    "config_gui_under_test", Path(__file__).resolve().parents[1] / "config_gui.py")
gui = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"customtkinter": types.ModuleType("customtkinter")}):
    spec.loader.exec_module(gui)


class GuiBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.app = gui.App.__new__(gui.App)
        self.app.root = Mock()
        self.app.btn_start = Mock()
        self.app.btn_stop = Mock()
        self.app.status_badge = Mock()
        self.app.var_status = Mock()
        self.app.info = Mock()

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

    def test_existing_listener_enables_stop_without_launching_another_process(self):
        self.app.proc = None
        with patch.object(gui, "find_any_listener", return_value=(42, gui.MAIN_EXE)):
            self.app._check_external_monitor()
        self.app.btn_start.configure.assert_called_once_with(state="disabled")
        self.assertEqual(self.app.btn_stop.configure.call_args.kwargs["state"], "normal")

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
