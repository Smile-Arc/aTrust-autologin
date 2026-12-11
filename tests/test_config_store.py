# -*- coding: utf-8 -*-
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from config_store import (ConfigError, CredentialError, get_password,
                          read_config, save_config, set_password)


DEFAULTS = {
    "username": "",
    "password": "",
    "password_b64": "",
    "password_dpapi": "",
    "enabled": True,
    "coords": {"username": [1, 2], "design_size": [100, 100]},
}


class ConfigStoreTests(unittest.TestCase):
    def test_missing_file_returns_independent_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            value = read_config(str(Path(directory) / "missing.json"), DEFAULTS)
        value["coords"]["username"][0] = 99
        self.assertEqual(DEFAULTS["coords"]["username"], [1, 2])

    def test_invalid_json_is_not_replaced_by_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"username":', encoding="utf-8")
            with self.assertRaises(ConfigError):
                read_config(str(path), DEFAULTS)
            self.assertEqual(path.read_text(encoding="utf-8"), '{"username":')

    def test_validation_rejects_control_characters_and_nonfinite_numbers(self):
        with self.assertRaises(ConfigError):
            read_config_data = dict(DEFAULTS, username="user\nname")
            from config_store import validate_config
            validate_config(read_config_data)
        with self.assertRaises(ConfigError):
            from config_store import validate_config
            validate_config(dict(DEFAULTS, trigger_delay=float("nan")))

    def test_legacy_base64_is_read_but_saved_as_dpapi(self):
        legacy = dict(DEFAULTS, password_b64=base64.b64encode("旧密码".encode()).decode())
        with patch("config_store._dpapi", side_effect=lambda data, protect: data):
            self.assertEqual(get_password(legacy), "旧密码")
            with tempfile.TemporaryDirectory() as directory:
                saved = save_config(str(Path(directory) / "config.json"), legacy)
                self.assertEqual(saved["password"], "")
                self.assertEqual(saved["password_b64"], "")
                self.assertTrue(saved["password_dpapi"])
                on_disk = json.loads((Path(directory) / "config.json").read_text(encoding="utf-8"))
                self.assertEqual(on_disk["password"], "")
                self.assertEqual(on_disk["password_b64"], "")

    def test_protect_failure_does_not_mutate_input_or_replace_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text('{"sentinel": true}\n', encoding="utf-8")
            cfg = dict(DEFAULTS, password="秘密")
            with patch("config_store._dpapi", side_effect=CredentialError("failure")):
                with self.assertRaises(CredentialError):
                    save_config(str(path), cfg)
            self.assertEqual(cfg["password"], "秘密")
            self.assertEqual(path.read_text(encoding="utf-8"), '{"sentinel": true}\n')

    def test_bad_dpapi_never_falls_back_to_plaintext(self):
        with patch("config_store._dpapi", side_effect=CredentialError("failure")):
            with self.assertRaises(CredentialError):
                get_password(dict(DEFAULTS, password_dpapi="YWJj", password="fallback"))


if __name__ == "__main__":
    unittest.main()
