# -*- coding: utf-8 -*-
"""Real-widget regressions; skipped by the dependency-free test job."""
import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


@unittest.skipUnless(
    sys.platform == "win32" and importlib.util.find_spec("customtkinter"),
    "Requires Windows, tkinter, CustomTkinter and Pillow",
)
class GuiLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import config_gui as gui

        cls.gui = gui
        # Never read credentials, change startup settings or find real listeners.
        cls.patches = (
            patch.object(gui, "load_config", side_effect=lambda: copy.deepcopy(gui.DEFAULTS)),
            patch.object(gui, "autostart_enabled", return_value=False),
            patch.object(gui, "find_any_listener", return_value=(None, None)),
            patch.object(gui, "write_config"),
        )
        for item in cls.patches:
            item.start()
            cls.addClassCleanup(item.stop)
        gui.ctk.set_appearance_mode("light")
        cls.root = gui.ctk.CTk()
        cls.addClassCleanup(cls.close_root)
        cls.callback_errors = []
        cls.root.report_callback_exception = lambda *error: cls.callback_errors.append(error)
        cls.app = gui.App(cls.root)
        cls.root.title("aTrust layout regression")
        # CTk first displays its Windows titlebar in update()/mainloop();
        # wait_variable() alone leaves the initial window withdrawn.
        cls.root.update()

    @classmethod
    def close_root(cls):
        for identifier in cls.root.tk.call("after", "info"):
            # Widgets own their Tcl commands; let destroy() delete each command
            # through its owner after cancelling only the pending schedule.
            cls.root.tk.call("after", "cancel", identifier)
        cls.root.destroy()

    def settle(self, delay=450):
        # ScalingTracker also schedules delayed geometry updates.
        done = self.gui.tk.BooleanVar(master=self.root, value=False)
        self.root.after(delay, lambda: done.set(True))
        self.root.wait_variable(done)
        self.root.update_idletasks()
        self.assertEqual(self.callback_errors, [])

    def setUp(self):
        self.gui.ctk.set_widget_scaling(1)
        self.gui.ctk.set_window_scaling(1)
        self.root.geometry("1000x780+0+0")
        self.app._show_page("connection")
        if self.app.coord_frame.winfo_manager():
            self.app._toggle_coords()
        self.settle()

    def assert_only_page_visible(self, selected):
        self.assertEqual(
            # The scrollable content can remain locally mapped while its outer
            # frame is hidden; viewable also checks the ancestor windows.
            [key for key, page in self.app.pages.items() if page.winfo_viewable()],
            [selected],
        )

    def assert_inside(self, widget, parent):
        self.assertTrue(widget.winfo_viewable())
        self.assertGreaterEqual(widget.winfo_rootx(), parent.winfo_rootx())
        self.assertGreaterEqual(widget.winfo_rooty(), parent.winfo_rooty())
        self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                             parent.winfo_rootx() + parent.winfo_width())
        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                             parent.winfo_rooty() + parent.winfo_height())

    def test_navigation_preserves_unsaved_inputs(self):
        app = self.app
        saved = app._form_values()
        try:
            app.var_user.set("layout-test-user")
            app.var_pass.set("layout-test-password")
            app.var_delay.set("75")
            app.coord_vars["username"].set("100, 200")
            edited = app._form_values()
            for key in app.pages:
                app.nav_buttons[key].invoke()
                self.settle()
                self.assert_only_page_visible(key)
                self.assertEqual(app._form_values(), edited)
                self.assertTrue(app._dirty)
            self.gui.write_config.assert_not_called()
        finally:
            for variable, value in zip(app._form_vars, saved):
                variable.set(value)
        self.assertFalse(app._dirty)

    def test_closing_probe_cancels_pending_capture_without_changing_coordinates(self):
        app = self.app
        saved = app._form_values()
        with patch.object(self.gui, "probe_design_point") as convert:
            app.open_probe()
            win = app._probe_window
            app._probe_record("username", win, Mock(), Mock())
            identifier = win._probe_capture
            win.destroy()
            self.assertNotIn(identifier, self.root.tk.call("after", "info"))
            self.settle()
            convert.assert_not_called()
        self.assertEqual(app._form_values(), saved)

    def test_scaling_keeps_inactive_pages_and_coordinates_hidden(self):
        for key in self.app.pages:
            self.app._show_page(key)
            for scaling in (1.0, 1.25, 1.5):
                with self.subTest(page=key, scaling=scaling):
                    self.gui.ctk.set_widget_scaling(scaling)
                    self.gui.ctk.set_window_scaling(scaling)
                    self.settle()
                    self.assert_only_page_visible(key)
                    self.assertFalse(self.app.coord_frame.winfo_manager())
        # Exercise collapsing an area that was previously laid out.
        self.app._show_page("settings")
        self.app._toggle_coords()
        self.settle()
        self.assertTrue(self.app.coord_frame.winfo_viewable())
        self.app._toggle_coords()
        self.gui.ctk.set_widget_scaling(1)
        self.gui.ctk.set_window_scaling(1)
        self.settle()
        self.assertFalse(self.app.coord_frame.winfo_manager())

    def test_actions_fit_at_supported_sizes_and_scales(self):
        for scaling in (1.0, 1.25, 1.5):
            self.gui.ctk.set_widget_scaling(scaling)
            self.gui.ctk.set_window_scaling(scaling)
            for width, height in ((860, 560), (1000, 780)):
                self.root.geometry("%dx%d+0+0" % (width, height))
                for key in self.app.pages:
                    with self.subTest(page=key, scaling=scaling, size=(width, height)):
                        self.app._show_page(key)
                        self.settle()
                        self.assert_only_page_visible(key)
                        for button in (self.app.btn_save, self.app.btn_start, self.app.btn_stop,
                                       self.app.btn_cancel_diag):
                            if not button.winfo_viewable():
                                continue
                            self.assert_inside(button, self.root)
                        self.assertLessEqual(self.app.pages[key].winfo_width(),
                                             self.app.workspace.winfo_width())
                        if key == "activity":
                            for button in (self.app.btn_test, self.app.btn_doctor,
                                           self.app.btn_export, self.app.btn_more):
                                self.assert_inside(button, button.master)
                        if key == "settings":
                            for button in self.app.pause_buttons:
                                self.assert_inside(button, button.master)

    def test_log_fills_available_space_without_an_outer_scroll_area(self):
        app = self.app
        for scale in (1.0, 1.25, 1.5):
            self.gui.ctk.set_widget_scaling(scale)
            self.gui.ctk.set_window_scaling(scale)
            for width, height in ((760, 540), (900, 680)):
                with self.subTest(scale=scale, size=(width, height)):
                    self.root.geometry("%dx%d+0+0" % (width, height))
                    app._show_page("activity")
                    self.root.focus_force()
                    self.settle()
                    self.assertNotIsInstance(app.pages["activity"], self.gui.ctk.CTkScrollableFrame)
                    self.assert_inside(app.log_card, app.pages["activity"])
                    self.assert_inside(app.log, app.log_card)
                    self.assertGreaterEqual(app.log.winfo_height(), 130 * scale)
                    self.assertFalse(app.save_bar.winfo_manager())

    def test_only_current_listener_action_is_visible_after_scaling(self):
        app = self.app
        for running in (True, False, True):
            app._set_listener_status(running)
            for scale in (1.0, 1.25, 1.5):
                self.gui.ctk.set_widget_scaling(scale)
                self.gui.ctk.set_window_scaling(scale)
                self.settle()
                visible = app.btn_stop if running else app.btn_start
                hidden = app.btn_start if running else app.btn_stop
                self.assert_inside(visible, app.connection_card)
                self.assertFalse(hidden.winfo_manager())
        app._set_listener_status(False)

    def test_save_bar_appears_for_edits_and_stays_hidden_after_reverting(self):
        app = self.app
        saved = app.var_user.get()
        try:
            app.var_user.set("new-layout-account")
            for key in app.pages:
                app._show_page(key)
                self.settle()
                self.assert_inside(app.btn_save, self.root)
            app.var_user.set(saved)
            for scale in (1.0, 1.25, 1.5):
                self.gui.ctk.set_widget_scaling(scale)
                self.gui.ctk.set_window_scaling(scale)
                self.settle()
                self.assertFalse(app.save_bar.winfo_manager())
        finally:
            app.var_user.set(saved)

    def test_default_settings_fit_and_diagnostic_cancel_remains_accessible(self):
        app = self.app
        for scale in (1.0, 1.25, 1.5):
            self.gui.ctk.set_widget_scaling(scale)
            self.gui.ctk.set_window_scaling(scale)
            self.root.geometry("840x620+0+0")
            app._show_page("settings")
            self.settle()
            self.assert_inside(app.btn_coords, app.pages["settings"]._parent_canvas)
            app._show_page("activity")
            app.btn_cancel_diag.grid(row=0, column=2, sticky="w", padx=(12, 0))
            app.var_user.set("pending-change")
            self.settle()
            for button in (app.btn_cancel_diag, app.btn_save, app.btn_more):
                self.assert_inside(button, self.root)
            app.btn_cancel_diag.grid_forget()
            app.var_user.set(app._saved_form_values[0])

    def test_more_panel_fits_window_and_dismisses_without_changing_settings(self):
        app = self.app
        saved = app._form_values()
        for scale in (1.0, 1.25, 1.5):
            self.gui.ctk.set_widget_scaling(scale)
            self.gui.ctk.set_window_scaling(scale)
            for width, height in ((760, 540), (840, 620)):
                with self.subTest(scale=scale, size=(width, height)):
                    self.root.geometry("%dx%d+0+0" % (width, height))
                    app._show_page("activity")
                    # A real click activates the window before opening the
                    # panel; invoke() alone does not restore desktop focus.
                    self.root.focus_force()
                    # CTk restores min/max constraints 1000 ms after scaling;
                    # wait for that resize before testing an open popover.
                    self.settle(delay=1100)
                    app.btn_more.invoke()
                    self.settle()
                    self.assert_inside(app.log_menu, self.root)
                    for button in app.log_menu_buttons:
                        self.assert_inside(button, app.log_menu)
                    app.btn_more.invoke()
                    self.settle()
                    self.assertFalse(app.log_menu.winfo_manager())
                    app.btn_more.invoke()
                    app.log._textbox.event_generate("<ButtonPress-1>", x=10, y=10)
                    self.settle()
                    self.assertFalse(app.log_menu.winfo_manager())
        app.btn_more.invoke()
        app._show_page("settings")
        self.settle()
        self.assertFalse(app.log_menu.winfo_manager())
        self.assertEqual(app._form_values(), saved)
        self.gui.write_config.assert_not_called()

    def test_more_panel_keyboard_navigation_and_reopen_after_scaling(self):
        app = self.app
        app._show_page("activity")
        self.root.focus_force()
        self.settle()
        try:
            app._diag_running = True
            app.btn_more.invoke()
            self.settle()
            self.assertEqual(self.root.focus_get(), app.log_menu_buttons[0]._text_label)
            app.log_menu_buttons[0]._text_label.event_generate("<Down>")
            self.settle()
            self.assertEqual(self.root.focus_get(), app.log_menu_buttons[1]._text_label)
            with patch.object(app, "_invoke_log_menu") as action:
                app.log_menu_buttons[1]._text_label.event_generate("<Return>")
                action.assert_called_once()
            app.log_menu_buttons[1]._canvas.event_generate("<Escape>")
            self.settle()
            self.assertFalse(app.log_menu.winfo_manager())
            self.gui.ctk.set_widget_scaling(1.5)
            self.gui.ctk.set_window_scaling(1.5)
            self.settle()
            self.assertFalse(app.log_menu.winfo_manager())
            app._diag_running = False
            app.btn_more.invoke()
            self.settle()
            self.assert_inside(app.log_menu, self.root)
            self.assertEqual(app.log_menu_buttons[0].cget("state"), "normal")
            self.root.geometry("800x600+0+0")
            self.settle()
            self.assertFalse(app.log_menu.winfo_manager())
        finally:
            app._diag_running = False
            app._hide_log_menu()

    def test_window_positioning_tools_have_a_single_entry_in_settings(self):
        app = self.app
        self.assertEqual([button.cget("text") for button in app.log_menu_buttons],
                         ["打开完整日志", "打开程序目录", "清空当前显示"])
        app._show_page("settings")
        app._toggle_coords()
        self.settle()
        self.assert_inside(app.btn_calibrate, app.coord_frame)
        self.assertTrue(app.btn_calibrate.winfo_viewable())


@unittest.skipUnless(
    sys.platform == "win32" and importlib.util.find_spec("customtkinter"),
    "Runs in the desktop layout job with UI dependencies installed",
)
class WizardLayoutTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()
        self.callback_errors = []
        self.root.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.addCleanup(self.close_root)

    def close_root(self):
        for identifier in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", identifier)
        self.root.destroy()

    def assert_inside_root(self, widget):
        root = self.root
        self.assertTrue(widget.winfo_viewable())
        self.assertGreaterEqual(widget.winfo_rootx(), root.winfo_rootx())
        self.assertGreaterEqual(widget.winfo_rooty(), root.winfo_rooty())
        self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                             root.winfo_rootx() + root.winfo_width())
        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                             root.winfo_rooty() + root.winfo_height())

    def check_pages(self, wizard, pages, buttons):
        for width, height in ((760, 520), (900, 660)):
            self.root.geometry("%dx%d" % (wizard.shell.px(width), wizard.shell.px(height)))
            for index, page in enumerate(pages):
                with self.subTest(size=(width, height), page=index):
                    wizard.shell.show_page(page, index)
                    self.root.update()
                    self.assertEqual(sum(item.winfo_viewable() for item in pages), 1)
                    for button in buttons:
                        self.assert_inside_root(button)
                    self.assertEqual(self.callback_errors, [])

    def test_installer_upgrade_preserves_startup_choice_and_all_pages_fit(self):
        import setup_installer as setup
        with patch.object(setup, "installed_location", return_value=r"C:\Example\aTrustAutoLogin"), \
                patch.object(setup, "existing_autostart", return_value=True), \
                patch.object(setup, "perform_install") as install:
            wizard = setup.Wizard(self.root)
            self.assertTrue(wizard.var_autostart.get())
            self.check_pages(wizard, (wizard.page_main, wizard.page_prog, wizard.page_done),
                             (wizard.btn_cancel, wizard.btn_install))
            install.assert_not_called()

    def test_checkbox_mark_scales_and_keyboard_toggle_survives_dialog_styling(self):
        import tkinter as tk
        from tkinter import ttk
        from desktop_ui import configure_styles
        original = float(self.root.tk.call("tk", "scaling"))
        self.addCleanup(lambda: self.root.tk.call("tk", "scaling", original))
        for scaling in (1, 1.25, 1.5):
            with self.subTest(scaling=scaling):
                self.root.tk.call("tk", "scaling", scaling * 96 / 72)
                px = configure_styles(self.root)
                selected = tk.BooleanVar(master=self.root, value=False)
                button = ttk.Checkbutton(self.root, text="开机启动监听", variable=selected,
                                         style="Suite.TCheckbutton")
                button.pack()
                self.root.update()
                # The indicator must keep its physical size when a message
                # dialog refreshes the shared styles, and retain keyboard use.
                images = self.root._suite_checkbox_images["Suite.Checkbox%d.indicator" % px(20)]
                self.assertGreaterEqual(images[0].width(), px(30))
                self.assertGreaterEqual(button.winfo_height(), px(32))
                self.assertNotEqual(images[0].get(px(4), px(6)),
                                    images[1].get(px(4), px(6)))
                configure_styles(self.root)
                button.focus_force()
                button.event_generate("<KeyPress-space>")
                button.event_generate("<KeyRelease-space>")
                self.root.update()
                self.assertTrue(selected.get())
                button.invoke()
                self.assertFalse(selected.get())
                button.destroy()

    def test_installer_options_fit_without_scrolling_at_default_size_and_dpi(self):
        import tkinter as tk
        from tkinter import ttk
        import setup_installer as setup

        def controls(parent):
            for child in parent.winfo_children():
                if isinstance(child, (ttk.Label, ttk.Checkbutton, ttk.Entry, ttk.Button)):
                    yield child
                yield from controls(child)

        self.root.withdraw()
        for scaling in (1, 1.25, 1.5):
            for installed in (None, r"C:\Example\aTrustAutoLogin"):
                with self.subTest(scaling=scaling, upgrade=bool(installed)):
                    root = tk.Tk()
                    try:
                        root.tk.call("tk", "scaling", scaling * 96 / 72)
                        # Test the full default viewport independently of the
                        # host desktop (the Windows runner is only 1024x768).
                        # maxsize also removes its window-manager size cap.
                        root.maxsize(1920, 1200)
                        with patch.object(root, "winfo_screenwidth", return_value=1920), \
                                patch.object(root, "winfo_screenheight", return_value=1200), \
                                patch.object(setup, "installed_location", return_value=installed), \
                                patch.object(setup, "existing_autostart", return_value=True), \
                                patch.object(setup, "perform_install") as install:
                            wizard = setup.Wizard(root)
                            root.update()
                            page = wizard.page_main
                            self.assertLessEqual(page.content.winfo_reqheight(), page.canvas.winfo_height())
                            self.assertEqual(page.canvas.yview(), (0.0, 1.0))
                            for control in controls(page.content):
                                self.assertGreaterEqual(control.winfo_rooty(), page.canvas.winfo_rooty())
                                self.assertLessEqual(control.winfo_rooty() + control.winfo_height(),
                                                     page.canvas.winfo_rooty() + page.canvas.winfo_height())
                            # Shrinking may require scrolling; expanding must
                            # restore the first heading and hide the scrollbar.
                            root.geometry("%dx%d" % (wizard.px(760), wizard.px(520)))
                            root.update()
                            self.assertLess(page.canvas.yview()[1], 1.0)
                            page.canvas.yview_moveto(1)
                            root.geometry("%dx%d" % (wizard.px(850), wizard.px(620)))
                            root.update()
                            self.assertEqual(page.canvas.yview(), (0.0, 1.0))
                            install.assert_not_called()
                    finally:
                        for identifier in root.tk.call("after", "info"):
                            root.tk.call("after", "cancel", identifier)
                        root.destroy()

    def test_installer_small_desktop_keeps_actions_visible_and_options_reachable(self):
        import tkinter as tk
        from tkinter import ttk
        import setup_installer as setup

        def controls(parent):
            for child in parent.winfo_children():
                if isinstance(child, (ttk.Label, ttk.Checkbutton, ttk.Entry, ttk.Button)):
                    yield child
                yield from controls(child)

        self.root.withdraw()
        for screen in ((1024, 768), (1280, 720)):
            for scaling in (1, 1.25, 1.5):
                for installed in (None, r"C:\Example\aTrustAutoLogin"):
                    with self.subTest(screen=screen, scaling=scaling, upgrade=bool(installed)):
                        root = tk.Tk()
                        try:
                            root.tk.call("tk", "scaling", scaling * 96 / 72)
                            root.maxsize(*screen)
                            with patch.object(root, "winfo_screenwidth", return_value=screen[0]), \
                                    patch.object(root, "winfo_screenheight", return_value=screen[1]), \
                                    patch.object(setup, "installed_location", return_value=installed), \
                                    patch.object(setup, "existing_autostart", return_value=True), \
                                    patch.object(setup, "perform_install") as install:
                                wizard = setup.Wizard(root)
                            root.update()
                            self.assertLessEqual(root.winfo_width(), screen[0] - wizard.px(40))
                            self.assertLessEqual(root.winfo_height(), screen[1] - wizard.px(85))
                            page = wizard.page_main
                            # At high DPI the screen cannot hold the full page;
                            # the footer stays fixed and every option can scroll
                            # fully into view, without reducing readable fonts.
                            if scaling > 1:
                                self.assertLess(page.canvas.yview()[1], 1.0)
                            for control in controls(page.content):
                                offset = control.winfo_rooty() - page.content.winfo_rooty()
                                page.canvas.yview_moveto(offset / page.content.winfo_height())
                                root.update()
                                self.assertTrue(control.winfo_viewable())
                                self.assertGreaterEqual(control.winfo_rooty(), page.canvas.winfo_rooty())
                                self.assertLessEqual(control.winfo_rooty() + control.winfo_height(),
                                                     page.canvas.winfo_rooty() + page.canvas.winfo_height())
                                for button in (wizard.btn_cancel, wizard.btn_install):
                                    self.assertGreaterEqual(button.winfo_rootx(), root.winfo_rootx())
                                    self.assertGreaterEqual(button.winfo_rooty(), root.winfo_rooty())
                                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                                         root.winfo_rootx() + root.winfo_width())
                                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                                         root.winfo_rooty() + root.winfo_height())
                            install.assert_not_called()
                        finally:
                            for identifier in root.tk.call("after", "info"):
                                root.tk.call("after", "cancel", identifier)
                            root.destroy()

    def test_uninstaller_preview_does_not_remove_files_and_all_pages_fit(self):
        import uninstaller
        with patch.object(uninstaller, "installation_target", return_value=r"C:\Example\aTrustAutoLogin"), \
                patch.object(uninstaller, "do_uninstall") as uninstall:
            wizard = uninstaller.Dialog(self.root)
            self.check_pages(wizard, (wizard.page_main, wizard.page_progress, wizard.page_done),
                             (wizard.btn_cancel, wizard.btn))
            uninstall.assert_not_called()

    def test_message_dialog_is_parented_and_closing_it_preserves_main_window(self):
        from desktop_ui import dialogs
        self.root.update()
        def close_dialog():
            for child in self.root.winfo_children():
                if child.winfo_class() == "Toplevel":
                    self.assertEqual(str(child.transient()), str(self.root))
                    child.destroy()
        self.root.after(150, close_dialog)
        self.assertIsNone(dialogs.askyesnocancel("保存修改", "是否保存本次修改？", parent=self.root))
        self.assertTrue(self.root.winfo_exists())


if __name__ == "__main__":
    unittest.main()
