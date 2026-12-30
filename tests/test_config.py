"""Configuration behavior tests."""

import tempfile
import unittest
from pathlib import Path

from surplushash.config import Config, ConfigError, Cpu, Thermal, load, save, validate


class ConfigTests(unittest.TestCase):
    def test_empty_file_uses_valid_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            _ = path.write_text("", encoding="utf-8")
            self.assertEqual(validate(load(path)), [])

    def test_round_trip_and_secret_free_fixed_schema(self) -> None:
        config = Config(wallet='wallet "quoted"\\line', cpu=Cpu(mode="spare-capped", max_threads_percent=40))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            save(config, path, warn_overwrite=False)
            self.assertEqual(load(path), config)
            self.assertNotIn("token", path.read_text(encoding="utf-8").lower())
            self.assertNotIn("[msr]", path.read_text(encoding="utf-8"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(Config.from_dict(config.to_dict()), config)


    def test_scalar_types_reject_bool_as_integer_and_integer_as_string(self) -> None:
        for key, value in (("version", "true"), ("wallet", "123"), ("donate_level", "true")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                _ = path.write_text(f"{key} = {value}\n", encoding="utf-8")
                with self.assertRaises(ConfigError):
                    _ = load(path)

    def test_scalar_types_reject_toml_boolean_and_integer_mismatches(self) -> None:
        for key, value in (("version", "version = true"), ("wallet", "wallet = 123"), ("donate_level", "donate_level = true")):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.toml"
                _ = path.write_text(value + "\n", encoding="utf-8")
                with self.assertRaises(ConfigError):
                    _ = load(path)
        with self.assertRaises(ConfigError):
            _ = Config.from_dict({"version": True})


    def test_toml_string_control_characters_round_trip(self) -> None:
        config = Config(wallet="wallet\x01\x08\x0b\x1f\x7f")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            save(config, path, warn_overwrite=False)
            self.assertEqual(load(path).wallet, config.wallet)

    def test_validation_reports_hysteresis_and_boundaries(self) -> None:
        errors = validate(Config(thermal=Thermal(pause_c=80, resume_c=85), donate_level=100))
        self.assertTrue(any("hysteresis" in error for error in errors))
        self.assertTrue(any("donate_level" in error for error in errors))

    def test_malformed_toml_has_line_information(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            _ = path.write_text("[pool\nhost =", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "line"):
                _ = load(path)


    def test_unknown_key_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.toml"
            _ = path.write_text("surprise = true\n", encoding="utf-8")
            with self.assertRaisesRegex(ConfigError, "surprise"):
                _ = load(path)


if __name__ == "__main__":
    _ = unittest.main()
