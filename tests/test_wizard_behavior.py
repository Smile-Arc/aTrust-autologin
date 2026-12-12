# -*- coding: utf-8 -*-
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import setup_installer as setup
import uninstaller


class WizardBehaviorTests(unittest.TestCase):
    def test_blank_relative_and_drive_root_targets_are_rejected(self):
        for value in ("", "   ", "relative-path", Path(tempfile.gettempdir()).anchor):
            with self.subTest(value=value), self.assertRaises(ValueError):
                setup.validate_install_target(value)

    def test_new_nested_install_directory_is_accepted_without_creating_it(self):
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "new", "aTrustAutoLogin")
            self.assertEqual(setup.validate_install_target(target), target)
            self.assertFalse(os.path.exists(target))

    def test_file_in_install_directory_chain_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "file"
            file.write_text("keep", encoding="utf-8")
            with self.assertRaises(ValueError):
                setup.validate_install_target(str(file / "app"))
            self.assertEqual(file.read_text(encoding="utf-8"), "keep")

    def test_existing_startup_choice_is_read_without_writing_registry(self):
        with patch.object(setup.winreg, "OpenKey") as key, \
                patch.object(setup.winreg, "QueryValueEx", return_value=('"listener.exe" --autostart', 1)), \
                patch.object(setup.winreg, "SetValueEx") as write:
            self.assertTrue(setup.existing_autostart())
        write.assert_not_called()
        self.assertEqual(key.call_args.args[-1], setup.winreg.KEY_READ)

    def test_running_install_or_uninstall_cannot_close_the_wizard(self):
        for cls, flag in ((setup.Wizard, "_installing"), (uninstaller.Dialog, "_uninstalling")):
            with self.subTest(wizard=cls.__name__):
                wizard = cls.__new__(cls)
                wizard.root = Mock()
                wizard.shell = Mock()
                setattr(wizard, flag, True)
                wizard._on_close()
                wizard.root.destroy.assert_not_called()
                setattr(wizard, flag, False)
                wizard._on_close()
                wizard.root.destroy.assert_called_once()

    def test_invalid_install_path_stays_on_options_without_starting_worker(self):
        wizard = setup.Wizard.__new__(setup.Wizard)
        wizard._installing = False
        wizard.var_path = Mock(get=Mock(return_value=""))
        wizard.error = Mock()
        wizard.entry_path = Mock()
        with patch.object(setup.threading, "Thread") as worker:
            wizard._begin()
        worker.assert_not_called()
        wizard.error.set.assert_called_once()
        wizard.entry_path.focus_set.assert_called_once()


if __name__ == "__main__":
    unittest.main()
