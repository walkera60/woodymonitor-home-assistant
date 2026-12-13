from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import install_silo_forecast as installer
import silo_forecast_backup as backup


CONFIG = {
    "woody_api_base": "http://woody-monitor.test:8080",
    "weather_entity": "weather.local_forecast",
    "temperature_entity": "sensor.outdoor_temperature",
    "wind_entity": "sensor.outdoor_wind",
    "silo_capacity_kg": 215,
    "initial_baseline_kg_day": 18,
    "history_anchor_utc": "2026-12-13T00:00:00Z",
    "history_anchor_kg": 0,
}


class RecoveryPackageTests(unittest.TestCase):
    def test_generate_local_package_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            written = installer.install(CONFIG, output)
            self.assertEqual(len(written), 4)
            package = (output / "packages/woody_monitor_recovery.yaml").read_text()
            dashboard = (output / "dashboards/woody_monitor.yaml").read_text()
            self.assertIn("PELLET_INITIAL_BASELINE_KG_DAY", package)
            self.assertIn("sensor.outdoor_temperature", package)
            self.assertIn("sensor.pellet_weather_days_remaining", dashboard)
            self.assertIn("history-graph", dashboard)
            self.assertIn("sensor.pellet_weather_days_remaining", package)
            parsed_package = yaml.safe_load(package)
            parsed_dashboard = yaml.safe_load(dashboard)
            self.assertIn("automation", parsed_package)
            self.assertIn("template", parsed_package)
            self.assertIn("cards", parsed_dashboard["views"][0])
            with self.assertRaises(FileExistsError):
                installer.install(CONFIG, output)
            self.assertNotIn("192.168.", package)

    def test_reject_credentials_and_invalid_entities(self):
        bad = dict(CONFIG, woody_api_base="http://user:pass@host:8080")
        with self.assertRaises(ValueError):
            installer.checked_config(bad)
        bad = dict(CONFIG, temperature_entity="sensor.bad id")
        with self.assertRaises(ValueError):
            installer.checked_config(bad)

    def test_private_export_import_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = {"version": 3, "cycles": [{"used_kg": 42.5}], "last_fill": {"time": "private"}}
            settings = {"version": 1, **CONFIG}
            model_path = root / "source-model.json"
            settings_path = root / "source-settings.json"
            archive = root / "private.zip"
            model_path.write_text(json.dumps(model))
            settings_path.write_text(json.dumps(settings))
            backup.export_state(model_path, settings_path, archive)
            if os.name != "nt":
                self.assertEqual(archive.stat().st_mode & 0o777, 0o600)
            target = root / "restored"
            paths = backup.import_state(archive, target)
            self.assertEqual({p.name for p in paths}, {
                backup.MODEL_NAME, backup.SETTINGS_NAME,
            })
            self.assertEqual(json.loads((target / backup.MODEL_NAME).read_text()), model)
            with self.assertRaises(FileExistsError):
                backup.import_state(archive, target)
            backup.import_state(archive, target, force=True)
            self.assertEqual(json.loads((target / backup.SETTINGS_NAME).read_text())["version"], 1)

    def test_reject_unexpected_archive_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as stream:
                stream.writestr("../outside", "{}")
                stream.writestr(backup.MODEL_NAME, '{"version":3}')
            with self.assertRaises(ValueError):
                backup.import_state(archive, root / "out")


if __name__ == "__main__":
    unittest.main()
