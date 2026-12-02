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

ROOT = Path(__file__).resolve().parents[1]

# mining-k8s helm/charts/gpu-scheduling/values.yaml -> pauseScheduler.gpus[],
# mirrored here so a typo in the panel cannot silently point a control at a
# Deployment the broker does not own. host -> (systemd unit, deploy, port).
CANONICAL_MINERS = {
    "zephyr": [
        ("peakminer-3060ti.service", "peakminer-zephyr-3060ti", 21553),
        ("peakminer-3090.service", "peakminer-zephyr-3090", 21554),
    ],
    "nexus": [
        ("peakminer-nexus-3060ti.service", "peakminer-nexus-3060ti", 21551),
    ],
    "forge": [
        ("peakminer-forge-4060-0.service", "peakminer-forge-4060-0", 21550),
        ("peakminer-forge-4060-1.service", "peakminer-forge-4060-1", 21552),
        # Miner-only card: no inference lane, so it has no entry in
        # mining-k8s pauseScheduler.gpus (an empty `upstream` would answer
        # 502). It is still a broker-owned Deployment and must be pausable.
        ("peakminer-forge-2070.service", "peakminer-forge-2070", 21551),
    ],
    "sentry": [
        ("peakminer-sentry-4060-0.service", "peakminer-sentry-4060-0", 21555),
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
                (m["unit"], m["k8s"]["deploy"], m["port"])
                for m in spec["miners"]
                if m.get("k8s")
            ]
            if rows:
                actual[host] = rows
        expected = {host: list(rows) for host, rows in CANONICAL_MINERS.items()}
        self.assertEqual(actual, expected)

    def test_windows_host_control_matches_its_contract(self):
        """Control is per-host and DELIBERATE (4990c9d), never blanket monitor-only.

        * krash2 opts into `nssm` with pauseMode=stop because its pearlhash unit
          is NOT_PAUSABLE. It is also virus-quarantined, so the reachable surface
          must stay bounded: every unit is declared in FLEET, nothing free-form.
        * krash3 exposes `krash-gpu-miner` / `krash-cpu-miner` over ssh.

        An earlier version of this test asserted every Windows host was `none`,
        which forbade both shipped control paths; then an intermediate version
        pinned krash2 to `none`, which contradicted 4990c9d. The invariant worth
        holding is "declared and bounded", not a particular verb per host.
        """
        windows = {h: s for h, s in self.fleet.FLEET.items()
                   if s.get("platform") == "windows"}
        self.assertTrue(windows, "no Windows hosts in FLEET")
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
        """Both krash boxes are the `krash` Windows account — never j_kro.

        Operator rule, absolute: j_kro has no rights on those hosts, so a wrong
        user turns every probe and every nssm verb into a silent auth failure.
        fleet.py carried `user: j_kro` for krash3 until 2026-12-01 and only the
        ssh alias (`User krash`) kept the reads working; the next fallback to
        `user@ip` would have failed with no visible cause.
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
                with self.subTest(host=host, unit=miner["unit"]):
                    band = miner.get("baseline")
                    self.assertIsInstance(band, dict, f"{host}/{miner['unit']}: no band")
                    self.assertGreaterEqual(band["min"], 0,
                                            f"{host}/{miner['unit']}: negative band floor")
                    self.assertGreaterEqual(band["max"], band["min"],
                                            f"{host}/{miner['unit']}: band is inverted")
                    self.assertTrue(band["min"] > 0 or band["max"] == 0,
                                    f"{host}/{miner['unit']}: an upper band with no floor "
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


if __name__ == "__main__":
    unittest.main()
