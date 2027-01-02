"""Hermetic contract tests for the generic Reverb Miner Manager plugin.

All tests run against tests/fixtures/config.json. No cluster, no ssh, no
third-party packages, and no personal host inventory are needed.
"""
from __future__ import annotations

import base64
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


def use_fixture_config():
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
    os.environ.pop("OMARCHY_MINERS_HOSTS", None)


def load_module(name, filename):
    use_fixture_config()
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / filename))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class ConfigAndFleet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfgmod = load_module("config_test", "config.py")
        cls.fleet = load_module("fleet_test", "fleet.py")
        cls.poll = load_module("poll_test", "poll.py")

    def test_fixture_loads_and_summarizes(self):
        cfg = self.cfgmod.load_config()
        summary = self.cfgmod.summary(cfg)
        self.assertEqual(summary["hosts"], ["alpha", "beta", "winbox"])
        self.assertEqual(summary["miners"], 3)
        self.assertEqual(summary["gpuHosts"], ["alpha", "beta"])
        self.assertEqual(summary["aiWorkloads"], ["llama-alpha-1000", "variant-a", "variant-b", "vllm-alpha-1000"])
        self.assertTrue(summary["mcp"]["enabled"])
        self.assertFalse(summary["mcp"]["allowControl"])

    def test_example_config_is_valid(self):
        cfg = self.cfgmod.load_config(str(ROOT / "config.example.json"))
        self.assertEqual(cfg["version"], 1)
        self.assertIn("local", cfg["fleet"])
        self.assertEqual(self.cfgmod.validate_config(cfg), [])

    def test_invalid_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            data = json.loads(FIXTURE.read_text())
            data["fleet"]["alpha"]["miners"][0]["port"] = 70000
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError):
                self.cfgmod.load_config(str(path))

    def test_explicit_missing_config_is_an_error(self):
        with self.assertRaises(self.cfgmod.ConfigError):
            self.cfgmod.load_config("/nonexistent/reverb-miner-manager/config.json")

    def test_invalid_pause_mode_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = json.loads(FIXTURE.read_text())
            data["fleet"]["winbox"]["pauseMode"] = "reboot"
            path = Path(tmp) / "bad-host.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError) as host_error:
                self.cfgmod.load_config(str(path))
            self.assertIn("pauseMode", str(host_error.exception))

            data = json.loads(FIXTURE.read_text())
            data["fleet"]["winbox"]["miners"][0]["pauseMode"] = "reboot"
            path = Path(tmp) / "bad-miner.json"
            path.write_text(json.dumps(data))
            with self.assertRaises(self.cfgmod.ConfigError) as miner_error:
                self.cfgmod.load_config(str(path))
            self.assertIn("pauseMode", str(miner_error.exception))

    def test_legacy_host_overrides_still_apply(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts.json"
            path.write_text(json.dumps({"alpha": {"ip": "192.0.2.99"}}))
            with mock.patch.dict(os.environ, {"OMARCHY_MINERS_HOSTS": str(path)}):
                cfg = self.cfgmod.load_config(str(FIXTURE))
                self.assertEqual(cfg["fleet"]["alpha"]["ip"], "192.0.2.99")
                # The overlay applies to both fleet and GPU host rows for the same name.
                self.assertEqual(cfg["gpu"]["alpha"].get("ip"), "192.0.2.99")

    def test_redaction_hides_tokens(self):
        redacted = self.cfgmod.redact({"apiToken": "secret", "nested": {"password": "x"}, "host": "alpha"})
        self.assertEqual(redacted, {"apiToken": "***", "nested": {"password": "***"}, "host": "alpha"})

    def test_broker_covered_ignores_empty_gpu_summary(self):
        empty = {"hashrate": 0, "power_w": 0, "gpus": []}
        self.assertEqual(
            self.poll.broker_covered({("alpha", 4069): empty}, {}), {}
        )
        real = {"hashrate": 1e13, "power_w": 100,
                "gpus": [{"id": 0, "hashrate": 1e13}]}
        covered = self.poll.broker_covered({("alpha", 4069): real}, {})
        self.assertIn("alpha", covered)
        self.assertEqual(covered["alpha"][4069], real)

    def test_fleet_exports_and_helpers(self):
        fleet = self.fleet
        self.assertEqual(fleet.hosts(), ["alpha", "beta", "winbox"])
        self.assertEqual(fleet.switch_siblings("variant-a"), ["variant-b"])
        self.assertEqual(fleet.switch_siblings("variant-b"), ["variant-a"])
        self.assertEqual(fleet.switch_siblings("llama-alpha-1000"), [])
        self.assertEqual(
            fleet.find_miner("alpha", "peakminer-1000.service")["k8s"]["deploy"],
            "peakminer-1000",
        )
        self.assertEqual(
            fleet.find_miner("alpha", "peakminer-1000")["k8s"]["deploy"],
            "peakminer-1000",
        )
        self.assertIsNone(fleet.find_miner("alpha", ""))
        self.assertTrue(fleet.K8S and fleet.TELEMETRY is not None and fleet.PATHS and fleet.MCP is not None)

    def test_control_targets_are_unique_and_bands_are_valid(self):
        seen = {}
        for host, spec in self.fleet.FLEET.items():
            for miner in spec["miners"]:
                target = miner.get("unit") or (miner.get("k8s") or {}).get("deploy") or ""
                self.assertTrue(target)
                self.assertNotIn(target, seen)
                seen[target] = host
                band = miner["baseline"]
                self.assertGreaterEqual(band["min"], 0)
                self.assertGreaterEqual(band["max"], band["min"])
                self.assertTrue(band["min"] > 0 or band["max"] == 0)

    def test_windows_nssm_config_requires_path_and_units(self):
        for host, spec in self.fleet.FLEET.items():
            if spec.get("control") != "nssm":
                continue
            self.assertTrue(spec.get("nssmPath"), host)
            self.assertTrue([m.get("unit") for m in spec.get("miners") or []], host)

    def test_gpu_probe_contract(self):
        probes = [
            p for p in self.fleet.GPU_FLEET["alpha"]["workloads"]
            if p.get("name") == "vllm-alpha"
        ]
        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0].get("type"), "vllm")
        managed = {
            entry["probe"]["name"]
            for entry in self.fleet.AI_WORKLOADS.values()
            if isinstance(entry.get("probe"), dict)
        }
        self.assertIn("vllm-alpha", managed)
        self.assertIn("llama-alpha", managed)

    def test_broker_audit_shape_and_actor_scoped_start(self):
        poll_src = (ROOT / "poll.py").read_text(encoding="utf-8")
        self.assertIn('payload.get("events"', poll_src)
        self.assertIn('entry.get("event")', poll_src)
        self.assertNotIn('.get("action"', poll_src)

        control_src = (ROOT / "miner-control").read_text(encoding="utf-8")
        self.assertIn('"POST", "/start"', control_src)
        self.assertIn('"POST", "/hold"', control_src)
        self.assertIn('"POST", "/force-release"', control_src)
        self.assertIn('"POST", "/preempt"', control_src)
        self.assertIn('"POST", "/release"', control_src)
        self.assertIn('"residentOnly": True', control_src)
        self.assertIn('"llm-unload"', control_src)
        self.assertNotIn("start = POST /release", control_src)

    def test_qml_layout_and_model_contract(self):
        row = (ROOT / "MinerRow.qml").read_text(encoding="utf-8")
        ai_row = (ROOT / "AiRow.qml").read_text(encoding="utf-8")
        self.assertIn("anchors.right: controlLane.left", row)
        self.assertIn(': ""', row)
        self.assertIn("parts.push(pressure)", row)
        self.assertNotIn('"expected " + pressure', row)
        self.assertIn("anchors.right: controlsLane.left", ai_row)
        self.assertIn("width: root.controlsLaneWidth", ai_row)
        model_js = (ROOT / "Model.js").read_text(encoding="utf-8")
        self.assertNotIn("var baselines =", model_js)
        self.assertIn("function resolveBand(", model_js)
        self.assertIn("baselineRatio(miner, hashrate)", model_js)
        poll_src = (ROOT / "poll.py").read_text(encoding="utf-8")
        self.assertIn('"baseline": entry.get("baseline")', poll_src)
        self.assertIn('"model": live_model', poll_src)
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        self.assertIn('String(workload.model || "")', panel)

    def test_loaded_model_file_comes_from_the_server(self):
        gpu = load_module("gpu_contract", "gpu.py")
        section = [
            "#RUNNING",
            json.dumps({"running": [{
                "model": "bonsai2.5-27b-ptq1-mtp",
                "cmd": "-m /models/bonsai2.5-27b/Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf",
            }]}),
            "#MODELS",
            json.dumps({"data": [{"id": "bonsai2.5-27b-ptq1-mtp"}]}),
        ]
        parsed = gpu.parse_llama_swap("alpha", {"name": "llama-alpha"}, section)
        self.assertEqual(parsed["models"][0]["file"], "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf")
        disk = [
            {"host": "alpha", "name": "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"},
            {"host": "alpha", "name": "Ternary-Bonsai-2.5-27B-PQ2_0-mtp.gguf"},
        ]
        marked = gpu._loaded_marks(disk, {"llm": [parsed]})
        self.assertTrue(marked[0]["loaded"])
        self.assertFalse(marked[1]["loaded"])

    def test_co_mining_visuals_are_wired_into_the_panel(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        miner_row = (ROOT / "MinerRow.qml").read_text(encoding="utf-8")
        ai_row = (ROOT / "AiRow.qml").read_text(encoding="utf-8")
        main_qml = (ROOT / "Main.qml").read_text(encoding="utf-8")
        self.assertIn("residentForMiner", panel)
        self.assertIn("companion: root.residentForMiner(gpuRowBlock.modelData.miner)", panel)
        self.assertIn("companionText", miner_row)
        self.assertIn("probe down", miner_row)
        self.assertIn("activityText", ai_row)
        self.assertIn("hasLlm", miner_row)
        self.assertIn("llmLoaded", miner_row)
        self.assertIn("brokerHoldMode", miner_row)
        self.assertIn("onLlmUnloadRequested", panel)
        self.assertIn("onLlmLoadRequested", panel)
        self.assertIn('runAction("llm-unload"', main_qml)
        self.assertIn('runAction("llm-load"', main_qml)
        desktop_row = (ROOT / "components" / "DesktopRow.qml").read_text(encoding="utf-8")
        self.assertIn("modeSelectable", desktop_row)
        self.assertIn("llmMode", desktop_row)
        self.assertIn("modeRequested", desktop_row)
        self.assertIn("setMode", main_qml)
        self.assertIn("miner-control", main_qml)
        self.assertIn('"co-mining"', (ROOT / "miner-control").read_text(encoding="utf-8"))

    def test_inference_origin_observability_is_wired_into_the_panel(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        main_qml = (ROOT / "Main.qml").read_text(encoding="utf-8")
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        bar = (ROOT / "BarWidget.qml").read_text(encoding="utf-8")
        self.assertIn("Inference sources", panel)
        self.assertIn("inferenceOriginTooltip", panel)
        self.assertIn("aiOrigins", main_qml)
        self.assertIn("f.origins", desktop)
        self.assertIn("Inference sources", bar)


class BrokerStatusMerge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.poll = load_module("poll_broker_test", "poll.py")

    def status(self, held, actor="test-panel", reason="panel-pause",
               activity=False, paused=None, mode="hold"):
        return {
            "gpu": "1000",
            "miner": "peakminer-1000",
            "resident": "vllm-alpha-1000",
            "resident_evicted": False,
            "paused": held if paused is None else paused,
            "activity_paused": activity,
            "hold": {
                "held": held,
                "actor": actor if held else None,
                "reason": reason if held else None,
                "mode": mode if held else None,
                "since": "2026-12-18T02:00:00Z" if held else None,
                "expires": None,
                "seconds_remaining": None,
            },
        }

    def test_panel_hold_marks_row_paused_and_user_owned(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(record, self.status(True))
        self.assertTrue(record["paused"])
        self.assertFalse(record["online"])
        self.assertEqual(record["state"], "paused")
        self.assertTrue(record["brokerHeld"])
        self.assertEqual(record["brokerHoldActor"], "test-panel")
        self.assertEqual(record["pausedBy"], "")
        self.assertEqual(record["pausedSince"], 0)

    def test_another_actors_hold_keeps_attribution_and_hold_age(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(
            record, self.status(True, actor="game-watch", reason="game lease"))
        self.assertTrue(record["paused"])
        self.assertEqual(record["pausedBy"], "game-watch")
        self.assertEqual(record["pausedReason"], "game lease")
        self.assertGreater(record["pausedSince"], 0)

    def test_evict_mode_is_exposed(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(
            record, self.status(True, reason="panel-evict", mode="evict"))
        self.assertEqual(record["brokerHoldMode"], "evict")

    def test_scheduler_activity_pause_is_not_a_user_pause(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(record, self.status(False, activity=True, paused=True))
        self.assertFalse(record["paused"])
        self.assertTrue(record["brokerActivityPaused"])
        self.assertEqual(record["pausedBy"], "")
        # An activity pause during a request is still co-mining.
        self.assertEqual(record["llmMode"], "co-mining")

    def test_three_gpu_modes_follow_broker_state(self):
        co = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(co, self.status(False))
        self.assertEqual(co["llmMode"], "co-mining")
        model = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(model, self.status(True))
        self.assertEqual(model["llmMode"], "model")
        mining = {"online": True, "paused": False, "state": "mining"}
        status = self.status(False)
        status["resident_evicted"] = True
        self.poll.apply_broker_status(mining, status)
        self.assertEqual(mining["llmMode"], "mining")

    def test_failover_deploy_state_captures_env_for_configured_deploy(self):
        payload = {"items": [{
            "metadata": {"name": "vllm-alpha-1000"},
            "spec": {"replicas": 1, "template": {"spec": {"containers": [{
                "env": [{"name": "HQ_PROFILE", "value": "C"},
                        {"name": "MODE", "value": "agent"}],
            }]}}},
            "status": {"readyReplicas": 1},
        }]}
        done = mock.Mock(returncode=0, stdout=json.dumps(payload))
        with mock.patch.object(self.poll, "kubectl_bin", return_value="kubectl"), \
                mock.patch.object(self.poll.subprocess, "run", return_value=done) as run:
            state = self.poll.query_k8s_deploy_state_with_failover(
                namespaces=("inference",),)
        self.assertEqual(run.call_count, 1)
        rows = self.poll.build_ai_rows(state, {"llm": []})["rows"]
        row = next(r for r in rows if r["id"] == "vllm-alpha-1000")
        self.assertEqual((row["profile"], row["servingMode"]), ("C", "agent"))
        self.assertEqual(len(rows), len(self.poll.AI_WORKLOADS))

    def test_api_source_reads_hostnetwork_summary_directly(self):
        config = {"source": "api", "ip": "192.0.2.20", "ssh": "beta",
                  "miners": [{"port": 21554}]}
        summary = {"gpus": [{"id": 0, "hashrate": 1e14}]}
        with mock.patch.object(self.poll, "query_miner", return_value=summary) as query, \
                mock.patch.object(self.poll, "query_host_over_ssh") as ssh:
            result = self.poll.probe_host("beta", config)
        self.assertEqual(result, {21554: summary})
        query.assert_called_once_with("192.0.2.20", 21554)
        ssh.assert_not_called()

    def test_miner_record_carries_k8s_mapping_and_broker_status(self):
        config = {"control": "broker"}
        entry = {"port": 4069, "label": "GPU 1000",
                 "k8s": {"ns": "mining", "deploy": "peakminer-1000"},
                 "baseline": {"min": 10, "max": 20}}
        summary = {"gpus": [{"id": 0, "hashrate": 100e12, "power_w": 250}]}
        record = self.poll.miner_record(
            "alpha", config, entry, 0, summary, True, False, [],
            broker_status=self.status(True))
        self.assertEqual(record["k8s"]["deploy"], "peakminer-1000")
        self.assertEqual(record["unit"], "peakminer-1000")
        self.assertTrue(record["paused"])
        self.assertTrue(record["brokerHeld"])


class ReconcileContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reconcile = load_module("reconcile_test", "reconcile.py")

    def test_static_drift_is_empty_for_fixture(self):
        self.assertEqual(self.reconcile.static_drift(), [])

    def test_reconcile_detects_missing_and_extra_deployments(self):
        live = {
            "llama-alpha-1000": {"spec": 1, "ready": 1, "ns": "inference"},
            "peakminer-1000": {"spec": 1, "ready": 1, "ns": "mining"},
            "vllm-extra": {"spec": 1, "ready": 1, "ns": "inference"},
        }
        with mock.patch.object(self.reconcile, "query_k8s_deploy_state", return_value=live):
            result = self.reconcile.reconcile()
        self.assertFalse(result["ok"])
        self.assertIn("vllm-extra", result["gpuUnregistered"])
        self.assertIn("vllm-alpha-1000", result["registryMissingLive"])
        self.assertNotIn("peakminer-1000", result["gpuUnregistered"])

    def test_reconcile_unknown_when_cluster_unreachable(self):
        with mock.patch.object(self.reconcile, "query_k8s_deploy_state", return_value={}):
            result = self.reconcile.reconcile()
        self.assertFalse(result["ok"])
        self.assertFalse(result["live"])
        self.assertIn("unknown", result["error"])

    def _write_contract(self, tmp, *, broker_values, inventory):
        base = Path(tmp)
        inv = base / "inventory"
        inv.mkdir()
        for name, namespace in inventory.items():
            (inv / f"{name}.yaml").write_text(
                "apiVersion: fleet.example/v1\nkind: FleetApplication\n"
                f"metadata:\n  name: {name}\nspec:\n  destination:\n    namespace: {namespace}\n",
                encoding="utf-8",
            )
        broker = base / "values.yaml"
        broker.write_text(broker_values, encoding="utf-8")
        return inv, broker

    @staticmethod
    def _broker_values(*, renderer_namespace=True, resident_namespace="inference"):
        lines = [
            "pauseScheduler:",
            "  gpus:",
            '    - id: "1000"',
            "      node: alpha",
            "      miner: peakminer-1000",
            '      instance: "127.0.0.1:4069"',
            "      resident: vllm-alpha-1000",
            f"      residentNamespace: {resident_namespace}",
            "      renderer: llama-alpha-1000",
        ]
        if renderer_namespace:
            lines.append("      rendererNamespace: inference")
        lines.extend([
            "    - id: \"2000\"",
            "      node: beta",
            "      miner: peakminer-beta-2000",
            "      instance: \"127.0.0.1:21554\"",
        ])
        return "\n".join(lines) + "\n"

    def test_contract_clean_when_namespaces_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            inv, broker = self._write_contract(
                tmp,
                broker_values=self._broker_values(),
                inventory={
                    "vllm-alpha-1000": "inference",
                    "llama-alpha-1000": "inference",
                },
            )
            result, code = self.reconcile.contract_drift({
                "inventory_dir": str(inv),
                "broker_values": str(broker),
                "default_namespace": "mining",
            })
        self.assertTrue(result["ok"])
        self.assertEqual(code, 0)
        self.assertEqual(result["drift"], [])

    def test_contract_detects_renderer_and_resident_namespace_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            inv, broker = self._write_contract(
                tmp,
                broker_values=self._broker_values(
                    renderer_namespace=False, resident_namespace="mining"
                ),
                inventory={
                    "vllm-alpha-1000": "inference",
                    "llama-alpha-1000": "inference",
                },
            )
            result, code = self.reconcile.contract_drift({
                "inventory_dir": str(inv),
                "broker_values": str(broker),
                "default_namespace": "mining",
            })
        self.assertFalse(result["ok"])
        self.assertEqual(code, 1)
        text = "\n".join(result["drift"])
        self.assertIn("renderer", text)
        self.assertIn("resident", text)
        self.assertIn("inference", text)

    def test_contract_unknown_when_config_or_files_missing(self):
        result, code = self.reconcile.contract_drift({})
        self.assertTrue(result["unknown"])
        self.assertEqual(code, 2)
        with tempfile.TemporaryDirectory() as tmp:
            result, code = self.reconcile.contract_drift({
                "inventory_dir": tmp,
                "broker_values": str(Path(tmp) / "missing.yaml"),
                "default_namespace": "mining",
            })
        self.assertTrue(result["unknown"])
        self.assertEqual(code, 2)


class WindowsMinerCompat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.poll = load_module("poll_windows_test", "poll.py")

    @staticmethod
    def _decode_encoded(command):
        encoded = command.split("-EncodedCommand ", 1)[1].strip()
        return base64.b64decode(encoded).decode("utf-16-le")

    def test_windows_summary_uses_x_api_key_not_bearer(self):
        config = {
            "platform": "windows",
            "nssmPath": "C:\\tools\\nssm.exe",
            "miners": [{"port": 4070, "unit": "miner-svc"}],
        }
        command = self.poll.windows_summary_command(config, config["miners"][0])
        script = self._decode_encoded(command)
        self.assertIn("X-API-Key", script)
        self.assertNotIn("Bearer", script)
        self.assertIn("miner-svc", script)
        self.assertIn("4070", script)

    def test_windows_ssh_parses_port_tags_and_ignores_stray_lines(self):
        payload = {
            "algorithms": [{
                "name": "randomx",
                "hashrate": {"1min": 10},
                "shares": {"accepted": 1},
                "pool": {"pool": "p"},
            }],
            "cpu_devices": [],
        }
        completed = mock.Mock(
            returncode=0,
            stdout="stray banner\nMINER 4070 " + json.dumps(payload) + "\n",
        )
        config = {
            "platform": "windows",
            "ssh": "winbox",
            "user": "operator",
            "nssmPath": "C:\\tools\\nssm.exe",
            "miners": [{"port": 4070, "unit": "miner-svc"}],
        }
        with mock.patch.object(self.poll.subprocess, "run", return_value=completed) as run:
            result = self.poll.query_host_over_ssh(config)
        self.assertEqual(sorted(result), [4070])
        self.assertEqual(result[4070]["xmrigHashrate"], 10)
        script = self._decode_encoded(run.call_args[0][0][-1])
        self.assertIn("X-API-Key", script)

    def test_kryptex_gpu_read_uses_host_api_key(self):
        srb = {
            "miner_version": "3.9.0",
            "algorithms": [{
                "name": "randomx",
                "hashrate": {"1min": 42, "1hr": 40},
                "shares": {"accepted": 1},
                "pool": {"pool": "p", "wallet": "w"},
            }],
            "gpu_devices": [{
                "model": "RTX_4060",
                "temperature": 50,
                "fan_speed_percent": 20,
            }],
        }
        xmrig = {
            "hashrate": {"total": [0, 5, 4]},
            "results": {"shares_good": 2, "shares_total": 3},
            "algo": "rx/0",
            "connection": {"pool": "p"},
            "cpu": {"brand": "Test CPU"},
        }
        completed = mock.Mock(
            returncode=0,
            stdout=json.dumps(srb) + "\nSRB_END\n" + json.dumps(xmrig) + "\nXMR_END\n",
        )
        config = {
            "ssh": "winbox",
            "user": "operator",
            "nssmPath": "C:\\tools\\nssm.exe",
            "cpuApiPath": "/2/summary",
            "miners": [
                {"port": 4070, "unit": "miner-svc"},
                {"port": 12000, "unit": "cpu-svc"},
            ],
        }
        with mock.patch.object(self.poll.subprocess, "run", return_value=completed) as run:
            result = self.poll.query_kryptex_rig(config)
        self.assertEqual(sorted(result), [4070, 12000])
        self.assertEqual(result[4070]["hashrate"], 42.0)
        gpu_command = run.call_args[0][0][-1].split("; echo SRB_END", 1)[0].strip()
        script = self._decode_encoded(gpu_command)
        self.assertIn("X-API-Key", script)
        self.assertNotIn("Bearer", script)
        self.assertIn("miner-svc", script)
        self.assertIn("4070", script)


if __name__ == "__main__":
    unittest.main()
