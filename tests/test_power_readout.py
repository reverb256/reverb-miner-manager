"""Hermetic checks for the live host power readout (CPU + GPUs)."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / filename))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class PowerReadoutContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(ROOT / "tests" / "fixtures" / "config.json")
        os.environ.pop("OMARCHY_MINERS_HOSTS", None)
        cls.gpu = load("power_gpu_contract", "gpu.py")
        cls.fleet = load("power_fleet_contract", "fleet.py")

    def test_cpu_power_parser_accepts_one_watt_value(self):
        self.assertEqual(self.gpu.parse_cpu_power(["96.4"]), 96.4)
        self.assertEqual(self.gpu.parse_cpu_power(["", "  72.0  "]), 72.0)

    def test_cpu_power_parser_rejects_missing_or_impossible_values(self):
        self.assertIsNone(self.gpu.parse_cpu_power([]))
        self.assertIsNone(self.gpu.parse_cpu_power([""]))
        self.assertIsNone(self.gpu.parse_cpu_power(["N/A"]))
        self.assertIsNone(self.gpu.parse_cpu_power(["-1"]))
        self.assertIsNone(self.gpu.parse_cpu_power(["5000"]))

    def test_probe_script_reads_rapl_only_when_enabled(self):
        enabled = self.gpu._linux_script({"cpuPower": True}, False)
        self.assertIn("@SECT:CPUPOWER", enabled)
        self.assertIn("intel-rapl", enabled)
        self.assertIn("sudo", enabled)
        self.assertNotIn("@SECT:CPUPOWER", self.gpu._linux_script({}, False))

    def test_fixture_host_enables_cpu_power(self):
        self.assertTrue(self.fleet.GPU_FLEET["alpha"].get("cpuPower"))

    def test_panel_wiring_shows_cpu_and_both_gpu_entries(self):
        main = (ROOT / "Main.qml").read_text(encoding="utf-8")
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        strip = (ROOT / "components" / "PowerStrip.qml").read_text(encoding="utf-8")
        self.assertIn("hostPowers = powerViews", main)
        self.assertIn('label: "CPU"', main)
        self.assertIn("gpuRecord.powerText", main)
        self.assertIn('label: "TOTAL"', main)
        self.assertIn("PowerStrip {", panel)
        self.assertIn("modelData.entries", panel)
        self.assertIn("property var entries", strip)


if __name__ == "__main__":
    unittest.main()
