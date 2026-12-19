"""Hermetic contract guards for the desktop ↔ cluster fleet boundary.

These tests need no cluster, no credentials, no sibling checkout and no
third-party packages. They pin the parts of `fleet.py` that mining-k8s owns
(miner Deployment names and ports), the retired probe names that
reconciliation forbids, the broker's audit shape, and the fixed geometry that
stopped the live panel from overlapping.

Run by `.github/workflows/ci.yml` via `python3 -m unittest discover`.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

# mining-k8s helm/charts/gpu-scheduling/values.yaml -> pauseScheduler.gpus[],
# mirrored here so a typo in the panel cannot silently point a control at a
# Deployment the broker does not own. host -> (deploy, port).
CANONICAL_MINERS = {
    "zephyr": [
        ("peakminer-zephyr-3090", 21554),
    ],
    "nexus": [
        ("peakminer-nexus-3060ti", 21551),
    ],
    "forge": [
        ("peakminer-forge-4060-0", 21550),
        ("peakminer-forge-4060-1", 21552),
        ("peakminer-forge-3060ti", 21553),
    ],
    "sentry": [
        ("peakminer-sentry-4060-0", 21555),
    ],
    "krash2": [
        ("peakminer-krash2-4060", 4069),
    ],
    "krash3": [
        ("peakminer-krash3-5060ti", 4069),
    ],
}

RETIRED_PROBE = re.compile(r"pair|lm ?studio|llmster", re.I)


def load_fleet():
    # Never let a local overrides file skew the contract.
    os.environ["OMARCHY_MINERS_HOSTS"] = str(ROOT / "tests" / "no-host-overrides.json")
    loader = importlib.machinery.SourceFileLoader("fleet_contract", str(ROOT / "fleet.py"))
    spec = importlib.util.spec_from_loader("fleet_contract", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class FleetContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fleet = load_fleet()

    def test_k8s_miner_mapping_matches_broker_registry(self):
        actual = {}
        for host, spec in self.fleet.FLEET.items():
            rows = [
                (m["k8s"]["deploy"], m["port"])
                for m in spec["miners"]
                if m.get("k8s")
            ]
            if rows:
                actual[host] = rows
        expected = {host: list(rows) for host, rows in CANONICAL_MINERS.items()}
        self.assertEqual(actual, expected)

    def test_windows_host_control_matches_its_contract(self):
        """Control is per-host and DELIBERATE, never blanket.

        Legacy Windows hosts (when present) use nssm with declared units. krash2/3
        were migrated to WSL2 k3s agents (mining-k8s #316) and are now k8s-managed
        miner rows with no Windows platform/control surface in FLEET.
        """
        windows = {h: s for h, s in self.fleet.FLEET.items()
                   if s.get("platform") == "windows"}
        for host, spec in windows.items():
            control = spec.get("control")
            self.assertIn(control, ("none", "nssm"), f"{host}: unknown control {control!r}")
            if control != "nssm":
                continue
            self.assertTrue(spec.get("nssmPath"), f"{host}: nssm control without nssmPath")
            units = [m.get("unit") for m in spec.get("miners") or [] if m.get("unit")]
            self.assertTrue(units, f"{host}: nssm control with no declared units "
                                   "(the panel would have an unbounded target set)")
            if "allowedUnits" in spec:
                undeclared = set(spec["allowedUnits"]) - set(units)
                self.assertFalse(undeclared,
                                 f"{host}: allows units it never declares: {sorted(undeclared)}")

    def test_windows_hosts_log_in_as_krash(self):
        """Legacy Windows hosts (when present) use the `krash` account, never j_kro.

        krash2/3 are now WSL2 k3s agents (k8s-managed miner rows) so they are no
        longer Windows-platform entries; this guard remains for any future Windows row.
        """
        for spec_set in (self.fleet.FLEET, self.fleet.GPU_FLEET):
            for host, spec in spec_set.items():
                if spec.get("platform") != "windows":
                    continue
                self.assertEqual(spec.get("user"), "krash", host)
                self.assertEqual(spec.get("ssh"), host, host)

    def test_no_retired_probes_and_no_pq2_switch_group(self):
        for host, spec in self.fleet.GPU_FLEET.items():
            for probe in spec.get("workloads") or []:
                self.assertIsNone(RETIRED_PROBE.search(probe.get("name", "")), (host, probe))
        for wid, entry in self.fleet.AI_WORKLOADS.items():
            self.assertFalse(entry.get("switchGroup"), f"{wid}: stale switch group")
            self.assertEqual(self.fleet.switch_siblings(wid), [], f"{wid}: stale siblings")

    def test_k3s_miners_have_unique_control_targets(self):
        seen = {}
        for host, spec in self.fleet.FLEET.items():
            for miner in spec["miners"]:
                target = miner.get("unit") or (miner.get("k8s") or {}).get("deploy") or ""
                self.assertTrue(target, f"{host}: empty control target")
                self.assertNotIn(target, seen,
                                 f"{target} reused by {seen.get(target)} and {host}")
                seen[target] = host

    def test_fleet_find_miner_accepts_deploy_or_legacy_unit(self):
        self.assertEqual(
            self.fleet.find_miner("zephyr", "peakminer-3090.service")["k8s"]["deploy"],
            "peakminer-zephyr-3090",
        )
        self.assertEqual(
            self.fleet.find_miner("zephyr", "peakminer-zephyr-3090")["k8s"]["deploy"],
            "peakminer-zephyr-3090",
        )
        self.assertEqual(
            self.fleet.find_miner("zephyr", "peakminer-3090")["k8s"]["deploy"],
            "peakminer-zephyr-3090",
        )
        self.assertIsNone(self.fleet.find_miner("zephyr", ""))

    def test_power_limits_match_live_tuning_caps(self):
        expected = {
            "peakminer-zephyr-3090": 230,
            "peakminer-nexus-3060ti": 120,
            "peakminer-forge-4060-0": 105,
            "peakminer-forge-4060-1": 105,
            "peakminer-forge-3060ti": 120,
            "peakminer-sentry-4060-0": 105,
            "peakminer-krash2-4060": 105,
            "peakminer-krash3-5060ti": 150,
        }
        actual = {}
        for spec in self.fleet.FLEET.values():
            for miner in spec["miners"]:
                deploy = (miner.get("k8s") or {}).get("deploy")
                if deploy:
                    actual[deploy] = miner.get("powerLimit")
        self.assertEqual(actual, expected)

    def test_voice_models_probe_follows_its_nexus_deployment(self):
        zephyr = [p.get("name") for p in self.fleet.GPU_FLEET["zephyr"].get("workloads") or []]
        nexus = [p.get("name") for p in self.fleet.GPU_FLEET["nexus"].get("workloads") or []]
        self.assertNotIn("voice-models", zephyr)
        self.assertIn("voice-models", nexus)

    def test_hyperqwen_is_a_registered_vllm_probe(self):
        probes = [
            probe for probe in self.fleet.GPU_FLEET["zephyr"]["workloads"]
            if probe.get("name") == "HyperQwen"
        ]
        self.assertEqual(len(probes), 1)
        probe = probes[0]
        self.assertEqual(probe.get("type"), "vllm")
        self.assertEqual(probe.get("kind"), "llm")
        self.assertEqual(probe.get("port"), 8000)
        entry = self.fleet.AI_WORKLOADS.get("hyperqwen-zephyr-3090") or {}
        self.assertEqual(entry.get("probe"), {"host": "zephyr", "name": "HyperQwen"})

    def test_every_llm_probe_is_managed(self):
        probes = {
            probe["name"]
            for spec in self.fleet.GPU_FLEET.values()
            for probe in spec.get("workloads") or []
            if probe.get("kind") == "llm"
        }
        managed = {
            entry["probe"]["name"]
            for entry in self.fleet.AI_WORKLOADS.values()
            if isinstance(entry.get("probe"), dict) and entry["probe"].get("name")
        }
        # Add a name here ONLY when a real read-only LLM endpoint is restored
        # to GPU_FLEET. There is deliberately no such endpoint today.
        unmanaged_allowlist = set()
        self.assertTrue(probes <= managed | unmanaged_allowlist, probes - managed)

    def test_broker_audit_shape_and_actor_scoped_start(self):
        poll_src = (ROOT / "poll.py").read_text(encoding="utf-8")
        self.assertIn('payload.get("events"', poll_src)
        self.assertIn('entry.get("event")', poll_src)
        self.assertNotIn('.get("action"', poll_src)

        control_src = (ROOT / "miner-control").read_text(encoding="utf-8")
        self.assertIn('"POST", "/start"', control_src)
        self.assertIn('"POST", "/hold"', control_src)
        self.assertIn('"POST", "/force-release"', control_src)
        # The old docstring lied about /release; it must not come back.
        self.assertNotIn("start = POST /release", control_src)

    def test_fixed_rows_never_duplicate_state_or_baseline(self):
        row = (ROOT / "MinerRow.qml").read_text(encoding="utf-8")
        ai_row = (ROOT / "AiRow.qml").read_text(encoding="utf-8")
        self.assertIn("anchors.right: controlLane.left", row)
        self.assertIn(': ""', row)  # offline meter does not echo the pill
        self.assertIn("parts.push(pressure)", row)
        self.assertNotIn('"expected " + pressure', row)
        self.assertIn("anchors.right: controlsLane.left", ai_row)
        self.assertIn("width: root.controlsLaneWidth", ai_row)

    def test_hashrate_bands_are_miner_data_not_view_constants(self):
        """One measured band per miner; the JS may not keep a name->band copy.

        Bands are measured, not guessed, so they are checked for SHAPE and
        ordering only. A `min` of 0 means "not characterised yet" (krash3's CPU
        slot is an xmrig RX/0 lane whose hashrate is not comparable to the GPU
        bands) — that is a real value, not a bug, and forcing it above 0 would
        invent a number the fleet never measured. An INVERTED band is the thing
        worth failing on.
        """
        for host, spec in self.fleet.FLEET.items():
            for miner in spec["miners"]:
                key = miner.get("unit") or (miner.get("k8s") or {}).get("deploy") or miner.get("label")
                with self.subTest(host=host, unit=key):
                    band = miner.get("baseline")
                    self.assertIsInstance(band, dict, f"{host}/{key}: no band")
                    self.assertGreaterEqual(band["min"], 0,
                                            f"{host}/{key}: negative band floor")
                    self.assertGreaterEqual(band["max"], band["min"],
                                            f"{host}/{key}: band is inverted")
                    self.assertTrue(band["min"] > 0 or band["max"] == 0,
                                    f"{host}/{key}: an upper band with no floor "
                                    "would alert on every reading")
        model_js = (ROOT / "Model.js").read_text(encoding="utf-8")
        self.assertNotIn("var baselines =", model_js)
        self.assertIn("function resolveBand(", model_js)
        self.assertIn("baselineRatio(miner, hashrate)", model_js)
        poll_src = (ROOT / "poll.py").read_text(encoding="utf-8")
        self.assertIn('"baseline": entry.get("baseline")', poll_src)

    def test_loaded_model_file_comes_from_the_server(self):
        """The 3090 alias cannot be substring-matched to its weights file."""
        gpu = importlib.machinery.SourceFileLoader("gpu_contract", str(ROOT / "gpu.py"))
        spec = importlib.util.spec_from_loader("gpu_contract", gpu)
        module = importlib.util.module_from_spec(spec)
        gpu.exec_module(module)

        section = [
            "#RUNNING",
            json.dumps({"running": [{
                "model": "bonsai2.5-27b-ptq1-mtp",
                "cmd": "-m /models/bonsai2.5-27b/Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf",
            }]}),
            "#MODELS",
            json.dumps({"data": [{"id": "bonsai2.5-27b-ptq1-mtp"}]}),
        ]
        parsed = module.parse_llama_swap("zephyr", {"name": "llama-zephyr-3090"}, section)
        self.assertEqual(parsed["models"][0]["file"], "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf")

        disk = [
            {"host": "zephyr", "name": "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"},
            {"host": "zephyr", "name": "Ternary-Bonsai-2.5-27B-PQ2_0-mtp.gguf"},
        ]
        marked = module._loaded_marks(disk, {"llm": [parsed]})
        self.assertTrue(marked[0]["loaded"], "active PTQ1 weights must be marked loaded")
        self.assertFalse(marked[1]["loaded"], "retired PQ2 weights must stay unmarked")

    def test_ai_rows_carry_the_live_model_id(self):
        poll_src = (ROOT / "poll.py").read_text(encoding="utf-8")
        self.assertIn('"model": live_model', poll_src)
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        self.assertIn('String(workload.model || "")', panel)


def load_poll():
    os.environ["OMARCHY_MINERS_HOSTS"] = str(ROOT / "tests" / "no-host-overrides.json")
    loader = importlib.machinery.SourceFileLoader("poll_contract", str(ROOT / "poll.py"))
    spec = importlib.util.spec_from_loader("poll_contract", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BrokerStatusMerge(unittest.TestCase):
    """API-mode HOLD keeps replicas=1; broker /status is the live truth."""

    @classmethod
    def setUpClass(cls):
        cls.poll = load_poll()

    def status(self, held, actor="omarchy-panel", reason="panel-pause",
               activity=False, paused=None, mode="hold"):
        return {
            "gpu": "zephyr-3090",
            "miner": "peakminer-zephyr-3090",
            "resident": "hyperqwen-zephyr-3090",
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
        self.assertEqual(record["brokerResident"], "hyperqwen-zephyr-3090")
        self.assertTrue(record["brokerHeld"])
        self.assertEqual(record["brokerHoldActor"], "omarchy-panel")
        # The user paused it themselves: no stranded-hold attribution.
        self.assertEqual(record["pausedBy"], "")
        self.assertEqual(record["pausedSince"], 0)

    def test_another_actors_hold_keeps_attribution_and_hold_age(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(
            record, self.status(True, actor="game-watch", reason="game lease"))
        self.assertTrue(record["paused"])
        self.assertEqual(record["pausedBy"], "game-watch")
        self.assertEqual(record["pausedReason"], "game lease")
        self.assertEqual(record["pausedSince"],
                         self.poll._broker_epoch_ms("2026-12-18T02:00:00Z"))
        self.assertGreater(record["pausedSince"], 0)

    def test_evict_hold_exposes_the_mode_to_the_panel(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(
            record, self.status(True, reason="panel-evict", mode="evict"))
        self.assertTrue(record["paused"])
        self.assertTrue(record["brokerHeld"])
        self.assertEqual(record["brokerHoldMode"], "evict")

    def test_hold_mode_is_distinct_from_evict(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(record, self.status(True, mode="hold"))
        self.assertEqual(record["brokerHoldMode"], "hold")

    def test_started_broker_clears_a_stale_audit_hold(self):
        record = {"online": True, "paused": False, "state": "mining",
                  "pausedBy": "game-watch", "pausedReason": "old", "pausedSince": 123}
        self.poll.apply_broker_status(record, self.status(False, paused=False))
        self.assertFalse(record["paused"])
        self.assertEqual(record["pausedBy"], "")
        self.assertEqual(record["pausedSince"], 0)
        self.assertEqual(record["brokerResident"], "hyperqwen-zephyr-3090")

    def test_running_broker_does_not_clear_a_deployment_scale_zero_pause(self):
        record = {"online": False, "paused": True, "state": "paused",
                  "pausedBy": "omarchy-panel", "pausedReason": "scale", "pausedSince": 5}
        self.poll.apply_broker_status(record, self.status(False, paused=False))
        self.assertTrue(record["paused"])
        self.assertEqual(record["pausedBy"], "omarchy-panel")

    def test_scheduler_activity_pause_is_not_a_user_pause(self):
        record = {"online": True, "paused": False, "state": "mining"}
        self.poll.apply_broker_status(record, self.status(False, activity=True, paused=True))
        self.assertFalse(record["paused"])
        self.assertTrue(record["brokerActivityPaused"])
        self.assertEqual(record["pausedBy"], "")

    def test_failover_deploy_state_carries_hyperqwen_profile_and_mode(self):
        payload = {"items": [{
            "metadata": {"name": "hyperqwen-zephyr-3090"},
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
                namespaces=("inference",))
        self.assertEqual(run.call_count, 1)
        rows = self.poll.build_ai_rows(state, {"llm": []})["rows"]
        row = next(r for r in rows if r["id"] == "hyperqwen-zephyr-3090")
        self.assertEqual((row["profile"], row["servingMode"]), ("C", "agent"))

    def test_api_source_reads_hostnetwork_summary_directly(self):
        config = {"source": "api", "ip": "192.0.2.10", "ssh": "krash2",
                  "miners": [{"port": 4069}]}
        summary = {"gpus": [{"id": 0, "hashrate": 1e14}]}
        with mock.patch.object(self.poll, "query_miner", return_value=summary) as query, \
                mock.patch.object(self.poll, "query_host_over_ssh") as ssh:
            result = self.poll.probe_host("krash2", config)
        self.assertEqual(result, {4069: summary})
        query.assert_called_once_with("192.0.2.10", 4069)
        ssh.assert_not_called()

    def test_miner_record_carries_k8s_mapping_and_broker_status(self):
        config = {"control": "broker"}
        entry = {"port": 21554, "label": "RTX 3090",
                 "k8s": {"ns": "mining", "deploy": "peakminer-zephyr-3090"},
                 "baseline": {"min": 85, "max": 100}}
        summary = {"gpus": [{"id": 0, "hashrate": 100e12, "power_w": 250}]}
        record = self.poll.miner_record(
            "zephyr", config, entry, 0, summary, True, False, [],
            broker_status=self.status(True))
        self.assertEqual(record["k8s"]["deploy"], "peakminer-zephyr-3090")
        # A k3s row without an explicit legacy unit falls back to the deploy
        # name, which the panel passes to miner-control as its unique target.
        self.assertEqual(record["unit"], "peakminer-zephyr-3090")
        self.assertTrue(record["paused"])
        self.assertFalse(record["online"])
        self.assertTrue(record["brokerHeld"])

    def test_miner_record_keeps_explicit_control_id(self):
        config = {"control": "broker"}
        entry = {"port": 21554, "label": "RTX 3090",
                 "unit": "peakminer-3090.service",
                 "k8s": {"ns": "mining", "deploy": "peakminer-zephyr-3090"}}
        record = self.poll.miner_record(
            "zephyr", config, entry, 0, {"gpus": []}, True, False, [])
        self.assertEqual(record["unit"], "peakminer-3090.service")


class HyperqwenVisualContract(unittest.TestCase):
    def test_co_mining_visuals_are_wired_into_the_panel(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        miner_row = (ROOT / "MinerRow.qml").read_text(encoding="utf-8")
        ai_row = (ROOT / "AiRow.qml").read_text(encoding="utf-8")
        main_qml = (ROOT / "Main.qml").read_text(encoding="utf-8")
        self.assertIn("residentForMiner", panel)
        self.assertIn("companion: root.residentForMiner(modelData.miner)", panel)
        self.assertIn("requestsRunning", panel)
        self.assertIn("companionText", miner_row)
        self.assertIn("companionTooltip", miner_row)
        self.assertIn("c.model", miner_row)
        self.assertIn("probe down", miner_row)
        self.assertIn("activityText", ai_row)
        self.assertIn("hasLiveProbe", ai_row)
        self.assertIn("probe down", ai_row)
        self.assertNotIn("Paused by you", ai_row)
        # Two explicit pause modes: HOLD (checkbox) vs EVICT (RAM control).
        self.assertIn("signal evictRequested", miner_row)
        self.assertIn("canEvict", miner_row)
        self.assertIn("eviction mode", miner_row)
        self.assertIn("onEvictRequested", panel)
        self.assertIn('runAction("evict"', main_qml)
        self.assertIn("brokerHoldMode", miner_row)


def load_reconcile():
    os.environ["OMARCHY_MINERS_HOSTS"] = str(ROOT / "tests" / "no-host-overrides.json")
    loader = importlib.machinery.SourceFileLoader("reconcile_contract", str(ROOT / "reconcile.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class ContractNamespaceReconciliation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reconcile = load_reconcile()

    def test_broker_gpus_reads_resident_and_renderer_namespaces(self):
        gpus = self.reconcile._broker_gpus(
            "pauseScheduler:\n"
            "  gpus:\n"
            "    - id: zephyr-3090\n"
            "      resident: hyperqwen-zephyr-3090\n"
            "      residentNamespace: inference\n"
            "      renderer: comfyui-zephyr\n"
            "      rendererNamespace: inference\n"
        )
        self.assertEqual(gpus[0]["residentNamespace"], "inference")
        self.assertEqual(gpus[0]["renderer"], "comfyui-zephyr")
        self.assertEqual(gpus[0]["rendererNamespace"], "inference")

    def test_inventory_app_namespace_reads_workload_ref(self):
        app = ("apiVersion: fleet.homelab.internal/v1alpha1\n"
               "kind: FleetApplication\n"
               "spec:\n"
               "  workload_ref:\n"
               "    kind: Deployment\n"
               "    namespace: inference\n"
               "    name: comfyui-zephyr\n")
        with mock.patch.object(self.reconcile, "_git_show", return_value=app):
            self.assertEqual(
                self.reconcile._inventory_app_namespace(Path("/x"), "comfyui-zephyr"),
                "inference",
            )

    def test_namespace_drift_between_broker_and_inventory_is_detected(self):
        values_base = (
            "pauseScheduler:\n"
            "  broker:\n"
            "    node: nexus\n"
            "  gpus:\n"
            "    - id: zephyr-3090\n"
            "      node: zephyr\n"
            "      instance: \"zephyr:21554\"\n"
            "      miner: peakminer-zephyr-3090\n"
            "      resident: hyperqwen-zephyr-3090\n"
            "      residentNamespace: inference\n"
            "      renderer: comfyui-zephyr\n"
        )
        docs = "| `Deployment/miner-pause-broker` | nexus |\n"
        app = ("spec:\n"
               "  workload_ref:\n"
               "    kind: Deployment\n"
               "    namespace: inference\n"
               "    name: comfyui-zephyr\n")
        stale = ("inventory/services.yaml", "docs/SERVICE-CATALOG.md",
                 "omarchy/zephyr/bin/gpu-slot")

        def fake_show(repo, relpath, ref="origin/main"):
            if relpath == "helm/charts/gpu-scheduling/values.yaml":
                return fake_show.values
            if relpath == "docs/MINER-PAUSE-SCHEDULER.md":
                return docs
            if relpath.startswith("fleet-gitops/inventory/apps/"):
                return app
            if relpath in stale:
                return "# pq2 retired\n"
            return None

        def run(values):
            fake_show.values = values
            with mock.patch.object(self.reconcile, "_find_repo",
                                   side_effect=lambda root, name: Path("/x") / name), \
                    mock.patch.object(self.reconcile, "_git_show", side_effect=fake_show), \
                    mock.patch.object(self.reconcile, "FLEET", {"zephyr": {"miners": [
                        {"port": 21554, "k8s": {"deploy": "peakminer-zephyr-3090"}},
                    ]}}):
                return self.reconcile.contract_drift()

        result, code = run(values_base)
        self.assertEqual(code, 1)
        self.assertTrue(any("renderer 'comfyui-zephyr'" in item and "inference" in item
                            for item in result["drift"]), result)
        result, code = run(values_base + "      rendererNamespace: inference\n")
        self.assertEqual((code, result["drift"]), (0, []))


if __name__ == "__main__":
    unittest.main()
