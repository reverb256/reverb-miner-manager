"""Tests for the Strata inference hosts: config, rows, collection, CLI, QML wiring."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "config.json"


def load_module(name, filename, config_path=FIXTURE):
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(config_path)
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / filename))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class StrataConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfgmod = load_module("strata_config", "config.py")

    def test_fixture_strata_section_validates(self):
        config = self.cfgmod.load_config()
        self.assertEqual(self.cfgmod.validate_config(config), [])
        self.assertEqual(sorted(config["strata"]), ["winbox"])
        entry = config["strata"]["winbox"]
        self.assertEqual(entry["port"], 8080)
        self.assertEqual(entry["model"], "fixture-model")
        summary = self.cfgmod.summary(config)
        self.assertEqual(summary["strataHosts"], ["winbox"])

    def test_unknown_host_and_bad_values_are_rejected(self):
        data = json.loads(FIXTURE.read_text())
        data["strata"] = {
            "nowhere": {"port": 8080},
            "winbox": {"port": 0, "context": -1, "model": 5},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError) as ctx:
                self.cfgmod.load_config(str(path))
        text = str(ctx.exception)
        self.assertIn("strata.nowhere: no fleet entry", text)
        self.assertIn("strata.winbox.port", text)
        self.assertIn("strata.winbox.context", text)
        self.assertIn("strata.winbox.model", text)

    def test_example_config_ships_a_strata_section(self):
        example = json.loads((ROOT / "config.example.json").read_text())
        self.assertIn("strata", example)
        config = self.cfgmod.load_config(str(ROOT / "config.example.json"))
        self.assertEqual(self.cfgmod.validate_config(config), [])


class StrataRows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.poll = load_module("strata_poll", "poll.py")

    def payload(self, model="qwen4", owner="strata", context=65536):
        entry = {"id": model, "owned_by": owner}
        if context is not None:
            entry["context_length"] = context
        return {"data": [entry]}

    def test_up_row_parses_served_identity(self):
        row = self.poll.strata_row(
            "strata-host", {"port": 8080, "model": "qwen4", "context": 65536},
            payload=self.payload(),
        )
        self.assertEqual(row["state"], "up")
        self.assertEqual(row["model"], "qwen4")
        self.assertEqual(row["ownedBy"], "strata")
        self.assertEqual(row["context"], 65536)
        self.assertTrue(row["modelMatch"])
        self.assertTrue(row["contextMatch"])
        self.assertEqual(row["error"], "")
        self.assertTrue(row["controllable"])

    def test_mismatch_stays_up_and_reports(self):
        row = self.poll.strata_row(
            "strata-host", {"port": 8080, "model": "qwen5"},
            payload=self.payload(model="qwen4"),
        )
        self.assertEqual(row["state"], "up")
        self.assertFalse(row["modelMatch"])
        self.assertIn("does not match expected", row["error"])

    def test_unchecked_expectations_stay_none(self):
        row = self.poll.strata_row("strata-host", {"port": 8080}, payload=self.payload())
        self.assertIsNone(row["modelMatch"])
        self.assertIsNone(row["contextMatch"])
        self.assertEqual(row["error"], "")

    def test_context_key_candidates(self):
        for key in ("context_length", "context", "n_ctx",
                    "max_context_length", "max_context_tokens"):
            payload = {"data": [{"id": "m", "owned_by": "strata", key: 4096}]}
            row = self.poll.strata_row("strata-host", {}, payload=payload)
            self.assertEqual(row["context"], 4096, key)

    def test_auth_and_unreachable_rows(self):
        auth = self.poll.strata_row("strata-host", {"port": 8080},
                                    error="HTTP 401: key required", status=401)
        self.assertEqual(auth["state"], "down")
        self.assertTrue(auth["auth"])
        down = self.poll.strata_row("strata-host", {"port": 8080},
                                    error="port 8080 unreachable")
        self.assertEqual(down["state"], "down")
        self.assertFalse(down["auth"])
        self.assertIn("port 8080 unreachable", down["error"])

    def test_empty_model_list_reports(self):
        row = self.poll.strata_row("strata-host", {"port": 8080}, payload={"data": []})
        self.assertEqual(row["state"], "up")
        self.assertEqual(row["model"], "")
        self.assertIn("no models", row["error"])

    def test_query_strata_without_ip_degrades(self):
        row = self.poll.query_strata("winbox", {"port": 8080}, {"ssh": "winbox"})
        self.assertEqual(row["state"], "down")
        self.assertIn("no ip configured", row["error"])

    def test_collect_strata_is_per_host(self):
        spec = {"port": 8080}
        up = self.poll.strata_row("a", spec, payload={"data": [{"id": "qwen4"}]})
        with mock.patch.object(
            self.poll, "query_strata",
            side_effect=[up, RuntimeError("boom")],
        ):
            view = self.poll.collect_strata({"a": spec, "b": spec}, {"a": {}, "b": {}})
        self.assertEqual(view["configured"], 2)
        self.assertEqual(view["error"], "")
        states = {row["host"]: row["state"] for row in view["rows"]}
        self.assertEqual(states, {"a": "up", "b": "down"})
        self.assertIn("probe failed", view["rows"][1]["error"])


class StrataControlCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = dict(os.environ)
        cls.env["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        cls.env["MINERS_NO_CACHE"] = "1"

    def run_cli(self, *args, config=None):
        command = [sys.executable, str(ROOT / "strata-control")]
        if config:
            command += ["--config", str(config)]
        command += [str(arg) for arg in args]
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=30, env=self.env, check=False)

    def test_unknown_host_is_refused(self):
        completed = self.run_cli("status", "nowhere")
        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("Unknown host", payload["error"])

    def test_host_without_strata_entry_is_refused(self):
        completed = self.run_cli("status", "alpha")
        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertIn("no strata entry", payload["error"])

    def test_status_is_an_answer_not_a_failure(self):
        completed = self.run_cli("status", "winbox")
        self.assertEqual(completed.returncode, 0)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["state"], "down")
        self.assertEqual(payload["mode"], "strata")
        self.assertIn("no ip configured", payload["error"])

    def test_start_without_serve_script_fails_before_ssh(self):
        data = json.loads(FIXTURE.read_text())
        data["strata"]["winbox"]["serveScript"] = ""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(data))
            completed = self.run_cli("start", "winbox", config=path)
        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertIn("serveScript", payload["error"])

    def test_start_is_refused_when_the_workload_machine_gates_it(self):
        data = json.loads(FIXTURE.read_text())
        machines = load_module("strata_gate_cfg", "config.py").default_config()["state_machines"]
        machines["workload"]["actions"].pop("start", None)
        data["state_machines"] = {"workload": machines["workload"]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(data))
            completed = self.run_cli("start", "winbox", config=path)
        self.assertEqual(completed.returncode, 1)
        payload = json.loads(completed.stdout)
        self.assertIn("workload state machine", payload["error"])


class StrataQmlWiring(unittest.TestCase):
    def test_strata_section_is_wired_into_the_panel(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        main_qml = (ROOT / "Main.qml").read_text(encoding="utf-8")
        row = (ROOT / "StrataRow.qml").read_text(encoding="utf-8")
        self.assertIn("StrataRow {", panel)
        self.assertIn("strata: modelData", panel)
        self.assertIn("root.fleet.strataToggle(modelData)", panel)
        self.assertIn("root.strataBusy(", panel)
        self.assertIn("root.fleet.strataPending(", panel)
        self.assertIn('runStrataAction("stop"', main_qml)
        self.assertIn('runStrataAction("start"', main_qml)
        self.assertIn('"/strata-control"', main_qml)
        self.assertIn("strataRows = Array.isArray(strataSection.rows)", main_qml)
        self.assertIn("stopConfirm", row)
        self.assertIn("mining may share the card", row)


if __name__ == "__main__":
    unittest.main()