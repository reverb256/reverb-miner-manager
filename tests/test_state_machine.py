"""Tests for declarative state machines and newly parameterized behavior."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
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


def write_config(overrides, *, directory):
    data = json.loads(FIXTURE.read_text())
    for section, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(section), dict):
            if section == "state_machines":
                # Replace the named machine rather than deep-merging removed actions.
                for machine, machine_value in value.items():
                    if isinstance(machine_value, dict) and isinstance(data[section].get(machine), dict):
                        data[section][machine].update(machine_value)
                    else:
                        data[section][machine] = machine_value
            else:
                data[section].update(value)
        else:
            data[section] = value
    path = Path(directory) / "config.json"
    path.write_text(json.dumps(data))
    return path


class StateMachineConfig(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        cls.cfgmod = load_module("sm_config", "config.py")
        cls.state = load_module("sm_state", "state.py")
        cls.fleet = load_module("sm_fleet", "fleet.py")

    def test_default_state_machines_load_and_describe(self):
        cfg = self.cfgmod.load_config()
        machines = cfg["state_machines"]
        self.assertEqual(sorted(machines), ["miner", "reconcile", "swap", "workload"])
        summary = self.cfgmod.summary(cfg)
        self.assertEqual(summary["stateMachines"], ["miner", "reconcile", "swap", "workload"])
        described = self.state.describe_all(machines)
        self.assertEqual(described["miner"]["initial"], "unknown")
        self.assertIn("pause", described["miner"]["actions"])
        self.assertIn("observe", described["workload"])

    def test_invalid_state_machine_is_rejected(self):
        data = json.loads(FIXTURE.read_text())
        data["state_machines"] = {
            "miner": {
                "initial": "unknown",
                "states": ["unknown", "mining"],
                "transitions": {"unknown": ["missing-state"]},
                "observe": {"online": "mining"},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError) as ctx:
                self.cfgmod.load_config(str(path))
        text = str(ctx.exception)
        self.assertIn("unknown state", text)
        self.assertIn("default", text)

    def test_transitions_actions_and_observation(self):
        machines = self.cfgmod.load_config()["state_machines"]
        machine = self.state.get_machine(machines, "miner")
        self.assertTrue(machine.can("mining", "paused"))
        self.assertFalse(machine.can("paused", "paused"))
        self.assertEqual(machine.transition("mining", "paused"), "paused")
        with self.assertRaises(self.state.StateMachineError):
            machine.transition("paused", "paused")
        self.assertEqual(machine.action("mining", "pause"), "paused")
        self.assertEqual(machine.action("paused", "start"), "mining")
        self.assertEqual(machine.action("paused", "evict"), "paused")
        self.assertIn("start", machine.allowed_actions("paused"))
        self.assertEqual(
            machine.observe({"paused": True, "online": True}),
            "paused",
        )
        self.assertEqual(machine.observe({"online": True}), "mining")
        self.assertEqual(machine.observe({"reachable": True}), "offline")
        self.assertEqual(machine.observe({}), "unknown")
        workload = self.state.get_machine(machines, "workload")
        self.assertEqual(workload.observe({"paused": True, "ready": True}), "paused")
        self.assertEqual(workload.observe({"ready": True}), "active")
        self.assertEqual(workload.observe({"pending": True}), "inactive")
        self.assertEqual(workload.observe({}), "unknown")

    def test_state_machine_schema_refuses_inline_secret_fields(self):
        data = json.loads(FIXTURE.read_text())
        machines = self.cfgmod.default_config()["state_machines"]
        machines["miner"]["actions"]["pause"]["token"] = "inline-secret"
        data["state_machines"] = machines
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "secret.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError) as ctx:
                self.cfgmod.load_config(str(path))
        self.assertIn("unknown key", str(ctx.exception))

    def test_missing_signals_fail_closed_for_every_machine(self):
        machines = self.cfgmod.load_config()["state_machines"]
        for name in ("miner", "workload", "reconcile"):
            with self.subTest(machine=name):
                self.assertEqual(self.state.observe(machines, name, {}), "unknown")

    def test_config_changes_observe_order_and_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config({
                "state_machines": {
                    "workload": {
                        "observe": {
                            "ready": "active",
                            "paused": "paused",
                            "pending": "inactive",
                            "default": "unknown",
                        }
                    }
                }
            }, directory=tmp)
            cfg = self.cfgmod.load_config(str(path))
            observed = self.state.observe(
                cfg["state_machines"], "workload", {"paused": True, "ready": True}
            )
            self.assertEqual(observed, "active")

    def test_ssh_and_timeout_settings_are_config_driven(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config({
                "ssh": {
                    "connect_timeout": 9,
                    "server_alive_interval": 7,
                    "control_persist": 42,
                    "control_dir": str(Path(tmp) / "ssh"),
                },
                "timeouts": {"http_seconds": 1.5, "mcp_seconds": 33},
            }, directory=tmp)
            cfg = self.cfgmod.load_config(str(path))
            options = self.fleet.ssh_options(cfg["ssh"])
            self.assertIn("ConnectTimeout=9", options)
            self.assertIn("ServerAliveInterval=7", options)
            self.assertIn("ControlPersist=42", options)
            self.assertTrue(any(str(Path(tmp) / "ssh") in item for item in options))
            self.assertEqual(cfg["timeouts"]["http_seconds"], 1.5)
            self.assertEqual(cfg["timeouts"]["mcp_seconds"], 33)

    def test_example_config_exposes_new_sections(self):
        example = json.loads((ROOT / "config.example.json").read_text())
        for section in ("state_machines", "ssh", "timeouts", "cache", "processes", "defaults"):
            self.assertIn(section, example)
        cfg = self.cfgmod.load_config(str(ROOT / "config.example.json"))
        self.assertEqual(self.cfgmod.validate_config(cfg), [])


class StateMachineIntegrations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        cls.cfgmod = load_module("sm_int_config", "config.py")
        cls.poll = load_module("sm_poll", "poll.py")
        cls.gpu = load_module("sm_gpu", "gpu.py")
        cls.reconcile = load_module("sm_reconcile", "reconcile.py")
        cls.mcp = load_module("sm_mcp", "reverb-miner-mcp")

    def test_ai_rows_use_workload_machine(self):
        live = {
            "llama-alpha-1000": {"spec": 0, "ready": 0, "ns": "inference"},
            "vllm-alpha-1000": {"spec": 1, "ready": 1, "ns": "inference"},
            "variant-a": {"spec": 1, "ready": 0, "ns": "inference"},
        }
        rows = self.poll.build_ai_rows(live, {"llm": []})["rows"]
        states = {row["id"]: row["state"] for row in rows}
        self.assertEqual(states["llama-alpha-1000"], "paused")
        self.assertEqual(states["vllm-alpha-1000"], "active")
        self.assertEqual(states["variant-a"], "inactive")
        self.assertEqual(states["variant-b"], "unknown")

    def test_miner_record_uses_miner_machine(self):
        entry = {"port": 4069, "unit": "peakminer-1000", "label": "GPU"}
        summary = {"gpus": [{"id": 0, "hashrate": 1.0}]}
        online = self.poll.miner_record("alpha", {}, entry, 0, summary, True, False, [])
        offline = self.poll.miner_record("alpha", {}, entry, 0, None, True, False, [])
        unknown = self.poll.miner_record("alpha", {}, entry, 0, None, False, False, [])
        paused = self.poll.miner_record("alpha", {}, entry, 0, summary, True, True, [])
        self.assertEqual(online["state"], "mining")
        self.assertEqual(offline["state"], "offline")
        self.assertEqual(unknown["state"], "unknown")
        self.assertEqual(paused["state"], "paused")

    def test_reconcile_reports_state_from_machine(self):
        live = {
            "llama-alpha-1000": {"spec": 1, "ready": 1, "ns": "inference"},
            "vllm-alpha-1000": {"spec": 1, "ready": 1, "ns": "inference"},
            "variant-a": {"spec": 1, "ready": 1, "ns": "inference"},
            "variant-b": {"spec": 1, "ready": 1, "ns": "inference"},
        }
        with mock.patch.object(self.reconcile, "query_k8s_deploy_state", return_value=live):
            clean = self.reconcile.reconcile()
        self.assertEqual(clean["state"], "clean")
        with mock.patch.object(self.reconcile, "query_k8s_deploy_state", return_value={}):
            unavailable = self.reconcile.reconcile()
        self.assertEqual(unavailable["state"], "unavailable")
        live["vllm-extra"] = {"spec": 1, "ready": 1, "ns": "inference"}
        with mock.patch.object(self.reconcile, "query_k8s_deploy_state", return_value=live):
            drifted = self.reconcile.reconcile()
        self.assertEqual(drifted["state"], "drifted")

    def test_probe_host_paths_and_metrics_are_configurable(self):
        probe = {
            "type": "vllm", "name": "remote-vllm", "port": 8000,
            "host": "192.0.2.9", "paths": {"health": "/ready", "metrics": "/m"},
            "metricsRegex": "^custom_metric",
        }
        script = self.gpu._linux_script({"workloads": [probe]}, False)
        self.assertIn("http://192.0.2.9:8000/ready", script)
        self.assertIn("http://192.0.2.9:8000/m", script)
        self.assertIn("grep -E '^custom_metric'", script)
        self.assertNotIn("127.0.0.1:8000", script)
        parsed = self.gpu.parse_vllm("alpha", probe, [])
        self.assertEqual(parsed["endpoint"], "192.0.2.9:8000")

        swap = dict(probe, type="llama_swap", paths={"running": "/api/running"})
        swap_script = self.gpu._linux_script({"workloads": [swap]}, False)
        self.assertIn("http://192.0.2.9:8000/api/running", swap_script)
        slots = self.gpu._llama_swap_slot_script(
            dict(swap, upstreamSlotsPath="/models/{model}/slots"), ["a/b"]
        )
        self.assertIn("http://192.0.2.9:8000/models/a%2Fb/slots", slots)

        base_probe = dict(probe, baseUrl="https://probe.internal:8443/root")
        base_script = self.gpu._linux_script({"workloads": [base_probe]}, False)
        self.assertIn("https://probe.internal:8443/root/ready", base_script)
        self.assertEqual(self.gpu.parse_vllm("alpha", base_probe, [])["endpoint"],
                         "probe.internal:8443/root")

    def test_mcp_exposes_state_machines(self):
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 20, "method": "tools/call",
            "params": {"name": "state_machines", "arguments": {}},
        })
        self.assertFalse(response["result"]["isError"])
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["names"], ["miner", "reconcile", "swap", "workload"])
        self.assertIn("actions", payload["machines"]["miner"])
        self.assertIn("guards", payload["machines"]["swap"])

    def test_mcp_control_respects_configured_action_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads(FIXTURE.read_text())
            machines = self.cfgmod.default_config()["state_machines"]
            machines["miner"]["actions"].pop("stop")
            data["state_machines"] = machines
            data["mcp"]["allow_control"] = True
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(data))
            with mock.patch.dict(os.environ, {"REVERB_MINER_MANAGER_CONFIG": str(path)}):
                with self.assertRaises(self.mcp.ToolError) as ctx:
                    self.mcp.call_tool("miner_control", {
                        "action": "stop", "host": "alpha", "unit": "peakminer-1000",
                    })
        self.assertIn("not allowed by config", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
