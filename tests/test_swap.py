"""Tests for the card ownership mutex, swap state machine, and mining receipts."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "config.json"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_module(name, filename, config_path=FIXTURE):
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(config_path)
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / filename))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def write_config(directory, swap_overrides=None, machine_overrides=None):
    data = json.loads(FIXTURE.read_text())
    swap = {
        "state_file": str(Path(directory) / "swap-state.json"),
        "receipt_dir": str(Path(directory) / "receipts"),
        "min_fleet_hashrate_ratio": 0.85,
        "share_window_seconds": 600,
        "require_autotune_cache_version": True,
        "require_canary_first": True,
    }
    if swap_overrides:
        swap.update(swap_overrides)
    data["swap"] = swap
    data.setdefault("state_machines", {})
    if machine_overrides:
        data["state_machines"].update(machine_overrides)
    path = Path(directory) / "config.json"
    path.write_text(json.dumps(data))
    return path


def clock_factory():
    tick = [datetime(2026, 1, 1, tzinfo=timezone.utc)]

    def clock():
        value = tick[0]
        tick[0] = value + timedelta(seconds=5)
        return value

    return clock


def proof(**overrides):
    value = {
        "kind": "mining",
        "passed": True,
        "receipt_hash": "sha256:proof",
        "samples": 12,
        "window_seconds": 600,
        "accepted_shares": 12,
        "stale": 0,
        "rejected": 0,
    }
    value.update(overrides)
    return value


def observation(card="gpu0", **overrides):
    value = {
        "card": card,
        "old_version": "miner-2.4.0",
        "new_version": "miner-2.5.0",
        "new_config_hash": "sha256:" + "a" * 64,
        "autotune_cache_version": "miner-2.5.0",
        "baseline_hashrate": 600.0,
        "stop_ts": 1000.0,
        "first_accepted_ts": 1120.0,
        "window_seconds": 600,
        "shares": {"accepted": 42, "stale": 0, "rejected": 0},
        "hashrate_before": 600.0,
        "hashrate_during": 420.0,
        "hashrate_after": 598.0,
        "power_peak_w": 310.0,
        "temp_peak_c": 71.0,
        "wallet_address": "0x0000000000000000000000000000000000000001",
    }
    value.update(overrides)
    return value


class SwapTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfgmod = load_module("swap_cfg_test", "config.py")
        cls.state = load_module("swap_state_test", "state.py")
        cls.swap = load_module("swap_mod_test", "swap.py")
        cls.mcp = load_module("swap_mcp_test", "reverb-miner-mcp")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config_path = write_config(self.tmp.name)
        self.config = self.cfgmod.load_config(str(self.config_path))
        self.ledger = self.swap.SwapLedger(self.config, clock=clock_factory())

    def acquire(self, card="gpu0", owner="miner-v1", event_id="evt-acq"):
        return self.ledger.apply({
            "action": "acquire", "card": card, "owner": owner, "event_id": event_id})

    def stage(self, card="gpu0", event_id="evt-stage", **overrides):
        payload = {
            "action": "stage",
            "card": card,
            "event_id": event_id,
            "old_owner": "miner-v1",
            "new_owner": "miner-v2",
            "old_version": "miner-2.4.0",
            "new_version": "miner-2.5.0",
            "new_config_hash": "sha256:" + "b" * 64,
            "autotune_cache_version": "miner-2.5.0",
        }
        payload.update(overrides)
        return self.ledger.apply(payload)

    def prove(self, card="gpu0", event_id="evt-prove", **overrides):
        payload = {"action": "prove", "card": card, "event_id": event_id, "proof": proof()}
        payload.update(overrides)
        return self.ledger.apply(payload)

    def shift(self, card="gpu0", event_id="evt-shift", **overrides):
        payload = {
            "action": "shift", "card": card, "event_id": event_id,
            "rollback_trigger": "rejected share rate above 2 percent for 60s",
        }
        payload.update(overrides)
        return self.ledger.apply(payload)

    def drain(self, card="gpu0", event_id="evt-drain", **overrides):
        payload = {
            "action": "drain", "card": card, "event_id": event_id,
            "new_accepts_work": True, "old_stopped_accepting": True,
        }
        payload.update(overrides)
        return self.ledger.apply(payload)

    def promote(self, card="gpu0", event_id="evt-promote", **overrides):
        payload = {
            "action": "promote", "card": card, "event_id": event_id,
            "old_drained": True, "resource_released": True,
            "rollback_drill_seconds": 42,
        }
        payload.update(overrides)
        return self.ledger.apply(payload)

    def run_full_swap(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        self.drain()
        return self.promote()


class SwapMachineConfig(SwapTestCase):
    def test_default_swap_machine_loads_with_guards(self):
        machine = self.state.get_machine(
            self.cfgmod.default_config()["state_machines"], "swap")
        self.assertEqual(machine.initial, "stable_old")
        for state in ("stable_old", "staged", "proved", "shifting",
                      "draining_old", "stable_new", "rolling_back", "failed_safe"):
            self.assertIn(state, machine.states)
        self.assertEqual(machine.guards_for("promote"), ["old_drained", "resource_released"])
        self.assertEqual(
            machine.guards_for("drain"), ["new_accepts_work", "old_stopped_accepting"])
        described = self.state.describe_all(self.config["state_machines"])["swap"]
        self.assertIn("guards", described)
        self.assertIn("rollback_written", described["guards"]["shift"])

    def test_invalid_guard_and_swap_settings_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(tmp, swap_overrides={"min_fleet_hashrate_ratio": 1.5})
            with self.assertRaises(self.cfgmod.ConfigError) as ctx:
                self.cfgmod.load_config(str(path))
            self.assertIn("min_fleet_hashrate_ratio", str(ctx.exception))
        with tempfile.TemporaryDirectory() as tmp:
            bad_machine = json.loads(json.dumps(self.cfgmod.default_config()["state_machines"]))
            bad_machine["swap"]["guards"]["stage"] = ["new_version_staged", "new_version_staged"]
            path = write_config(tmp, machine_overrides={"swap": bad_machine["swap"]})
            with self.assertRaises(self.cfgmod.ConfigError) as ctx:
                self.cfgmod.load_config(str(path))
            self.assertIn("duplicate guard", str(ctx.exception))

    def test_example_config_includes_swap_section(self):
        example = json.loads((ROOT / "config.example.json").read_text())
        self.assertIn("swap", example)
        self.assertIn("swap", example["state_machines"])
        cfg = self.cfgmod.load_config(str(ROOT / "config.example.json"))
        self.assertEqual(self.cfgmod.validate_config(cfg), [])


class SwapHappyPath(SwapTestCase):
    def test_full_card_swap_promotes_with_receipt_and_persists(self):
        self.acquire()
        staged = self.stage()
        self.assertEqual(staged["state"], "staged")
        self.assertEqual(staged["owner"], "miner-v1")
        self.assertEqual(self.prove()["state"], "proved")
        self.assertEqual(self.shift()["state"], "shifting")
        self.assertEqual(self.drain()["state"], "draining_old")
        promoted = self.promote()
        self.assertEqual(promoted["state"], "stable_new")
        self.assertEqual(promoted["owner"], "miner-v2")
        self.assertEqual(promoted["stable_version"], "miner-2.5.0")
        receipt = promoted["receipt"]
        self.assertTrue(receipt["receipt_hash"].startswith("sha256:"))
        self.assertEqual(receipt["old_version"], "miner-2.4.0")
        self.assertEqual(receipt["new_version"], "miner-2.5.0")
        self.assertEqual(
            receipt["proved_versions"], ["miner-2.4.0", "miner-2.5.0"])
        self.assertEqual(receipt["owner"], "miner-v2")
        for state in ("stable_old", "staged", "proved", "shifting",
                      "draining_old", "stable_new"):
            self.assertIn(state, receipt["timestamps"])
        guard_names = {(item["action"], item["name"]) for item in receipt["guards"]}
        self.assertIn(("prove", "readiness_proved"), guard_names)
        self.assertIn(("promote", "old_drained"), guard_names)
        self.assertIn(("promote", "resource_released"), guard_names)
        self.assertEqual(receipt["rollback"]["target"], "miner-2.4.0")
        self.assertEqual(receipt["rollback"]["drill_seconds"], 42)
        receipt_files = list((Path(self.tmp.name) / "receipts").glob("*.json"))
        self.assertEqual(len(receipt_files), 1)
        on_disk = json.loads(receipt_files[0].read_text())
        self.assertEqual(on_disk["receipt_hash"], receipt["receipt_hash"])

        # A new ledger instance reads the same state file.
        reloaded = self.swap.SwapLedger(self.config, clock=clock_factory())
        status = reloaded.status("gpu0")
        self.assertEqual(status["cards"]["gpu0"]["state"], "stable_new")
        self.assertEqual(status["cards"]["gpu0"]["owner"], "miner-v2")
        self.assertEqual(status["events"], 6)

    def test_replayed_event_id_is_refused_across_restarts(self):
        self.acquire()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "acquire", "card": "gpu0", "owner": "miner-v1",
                "event_id": "evt-acq"})
        self.assertEqual(ctx.exception.code, "REPLAYED_EVENT")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "stable_old")
        reloaded = self.swap.SwapLedger(self.config, clock=clock_factory())
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            reloaded.apply({
                "action": "acquire", "card": "gpu0", "owner": "miner-v1",
                "event_id": "evt-acq"})
        self.assertEqual(ctx.exception.code, "REPLAYED_EVENT")

    def test_event_id_is_required(self):
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({"action": "acquire", "card": "gpu0", "owner": "miner-v1"})
        self.assertEqual(ctx.exception.code, "MISSING_EVENT_ID")

    def test_status_does_not_mutate_or_require_events(self):
        status = self.ledger.status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["cards"], {})
        self.assertEqual(status["events"], 0)


class SwapRefusals(SwapTestCase):
    def test_shift_before_prove_is_refused(self):
        self.acquire()
        self.stage()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.shift()
        self.assertEqual(ctx.exception.code, "ILLEGAL_TRANSITION")

    def test_proof_must_be_real_and_long_enough(self):
        self.acquire()
        self.stage()
        for bad_proof in (
            proof(passed=False),
            proof(accepted_shares=0),
            proof(window_seconds=30),
            proof(samples=0),
            {"kind": "mining", "passed": True},
        ):
            with self.subTest(bad_proof=bad_proof):
                with self.assertRaises(self.swap.SwapRefusal) as ctx:
                    self.prove(event_id="evt-bad-proof-" + str(abs(hash(str(bad_proof)))), proof=bad_proof)
                self.assertIn(ctx.exception.code, ("PROOF_FAILED", "PROOF_INCOMPLETE"))
        self.prove()
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "proved")

    def test_shift_requires_rollback_written_before_it(self):
        self.acquire()
        self.stage()
        self.prove()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "shift", "card": "gpu0", "event_id": "evt-shift-no-trigger"})
        self.assertEqual(ctx.exception.code, "ROLLBACK_TRIGGER_REQUIRED")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "proved")

    def test_drain_requires_new_accepts_work_and_old_stopped(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({"action": "drain", "card": "gpu0", "event_id": "evt-d1"})
        self.assertEqual(ctx.exception.code, "GUARD_FAILED")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.drain(event_id="evt-d2", new_accepts_work=True, old_stopped_accepting=False)
        self.assertEqual(ctx.exception.code, "GUARD_FAILED")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "shifting")
        self.drain()
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "draining_old")

    def test_promote_requires_drain_and_resource_release_observed(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        self.drain()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.promote(event_id="evt-p1", old_drained=False)
        self.assertEqual(ctx.exception.code, "GUARD_FAILED")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.promote(event_id="evt-p2", resource_released=False)
        self.assertEqual(ctx.exception.code, "GUARD_FAILED")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "draining_old")
        self.promote()
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "stable_new")

    def test_autotune_cache_must_be_versioned_with_new_binary(self):
        self.acquire("gpu0", "miner-v1", "e-a1")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="e-a2", autotune_cache_version="")
        self.assertEqual(ctx.exception.code, "AUTOTUNE_CACHE_UNVERSIONED")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="e-a3", autotune_cache_version="miner-2.4.0")
        self.assertEqual(ctx.exception.code, "AUTOTUNE_CACHE_UNVERSIONED")

    def test_cache_requirement_is_config_driven(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_config(
                tmp, swap_overrides={"require_autotune_cache_version": False})
            cfg = self.cfgmod.load_config(str(path))
            ledger = self.swap.SwapLedger(cfg, clock=clock_factory())
            ledger.apply({
                "action": "acquire", "card": "gpu0", "owner": "miner-v1", "event_id": "e1"})
            result = ledger.apply({
                "action": "stage", "card": "gpu0", "event_id": "e2",
                "old_version": "miner-2.4.0", "new_version": "miner-2.5.0",
                "new_config_hash": "sha256:abc",
            })
            self.assertEqual(result["state"], "staged")

    def test_new_owner_defaults_to_old_owner(self):
        self.acquire()
        result = self.stage(event_id="evt-stage-same", new_owner=None)
        self.assertEqual(result["receipt"]["new_owner"], "miner-v1")
        self.assertEqual(result["owner"], "miner-v1")

    def test_unknown_guard_name_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            machines = json.loads(json.dumps(self.cfgmod.default_config()["state_machines"]))
            machines["swap"]["guards"]["stage"] = ["custom_unimplemented_guard"]
            path = write_config(tmp, machine_overrides={"swap": machines["swap"]})
            cfg = self.cfgmod.load_config(str(path))
            ledger = self.swap.SwapLedger(cfg, clock=clock_factory())
            ledger.apply({
                "action": "acquire", "card": "gpu0", "owner": "miner-v1", "event_id": "e1"})
            with self.assertRaises(self.swap.SwapRefusal) as ctx:
                ledger.apply({
                    "action": "stage", "card": "gpu0", "event_id": "e2",
                    "old_version": "v1", "new_version": "v2", "new_config_hash": "h"})
            self.assertEqual(ctx.exception.code, "GUARD_FAILED")
            self.assertIn("no validator", ctx.exception.message)

    def test_machine_missing_action_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            machines = json.loads(json.dumps(self.cfgmod.default_config()["state_machines"]))
            machines["swap"]["actions"].pop("promote")
            machines["swap"]["guards"].pop("promote")
            path = write_config(tmp, machine_overrides={"swap": machines["swap"]})
            cfg = self.cfgmod.load_config(str(path))
            with self.assertRaises(self.swap.SwapRefusal) as ctx:
                self.swap.SwapLedger(cfg, clock=clock_factory())
            self.assertEqual(ctx.exception.code, "MACHINE_INCOMPLETE")


class OwnershipMutex(SwapTestCase):
    def test_second_owner_is_refused(self):
        self.acquire()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.acquire(owner="other-engine", event_id="evt-acq-2")
        self.assertEqual(ctx.exception.code, "OWNER_CONFLICT")

    def test_stage_requires_ownership_and_matching_old_owner(self):
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="evt-no-owner")
        self.assertEqual(ctx.exception.code, "OWNER_REQUIRED")
        self.acquire()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="evt-wrong-owner", old_owner="different-engine")
        self.assertEqual(ctx.exception.code, "OWNER_CONFLICT")

    def test_release_and_acquire_are_blocked_during_active_swap(self):
        self.acquire()
        self.stage()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "release", "card": "gpu0", "owner": "miner-v1",
                "event_id": "evt-rel"})
        self.assertEqual(ctx.exception.code, "SWAP_IN_PROGRESS")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.acquire(owner="miner-v1", event_id="evt-acq-again")
        self.assertEqual(ctx.exception.code, "SWAP_IN_PROGRESS")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "release", "card": "gpu0", "owner": "not-owner",
                "event_id": "evt-rel-2"})
        self.assertEqual(ctx.exception.code, "NOT_OWNER")

    def test_second_swap_is_refused_while_first_is_mid_drain(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        self.drain()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="evt-stage-2", new_version="miner-2.6.0",
                       autotune_cache_version="miner-2.6.0")
        self.assertEqual(ctx.exception.code, "SWAP_IN_PROGRESS")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "draining_old")

    def test_promote_transfers_ownership_and_next_swap_requires_new_stable_version(self):
        self.run_full_swap()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.acquire(owner="old-owner", event_id="evt-old-acquire")
        self.assertEqual(ctx.exception.code, "OWNER_CONFLICT")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(
                event_id="evt-stage-wrong", old_owner="miner-v2", new_owner="miner-v3",
                old_version="miner-2.4.0", new_version="miner-2.6.0",
                autotune_cache_version="miner-2.6.0")
        self.assertEqual(ctx.exception.code, "VERSION_MISMATCH")
        staged = self.stage(
            event_id="evt-stage-next", old_owner="miner-v2", new_owner="miner-v3",
            old_version="miner-2.5.0", new_version="miner-2.6.0",
            autotune_cache_version="miner-2.6.0")
        self.assertEqual(staged["state"], "staged")
        self.assertEqual(staged["receipt"]["old_owner"], "miner-v2")

    def test_release_after_stable_new_allows_another_owner(self):
        self.run_full_swap()
        released = self.ledger.apply({
            "action": "release", "card": "gpu0", "owner": "miner-v2", "event_id": "evt-rel"})
        self.assertEqual(released["owner"], None)
        acquired = self.acquire(owner="miner-v3", event_id="evt-acq-v3")
        self.assertEqual(acquired["owner"], "miner-v3")


class RollbackAndFail(SwapTestCase):
    def test_rollback_target_must_have_been_proved(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "rollback", "card": "gpu0", "event_id": "evt-rb-bad",
                "rollback_target": "miner-9.9.9"})
        self.assertEqual(ctx.exception.code, "ROLLBACK_NOT_PROVED")
        self.assertEqual(self.ledger.status("gpu0")["cards"]["gpu0"]["state"], "shifting")

    def test_rollback_from_draining_restores_old_owner_and_reset_returns_to_stable_old(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        self.drain()
        rolled = self.ledger.apply({
            "action": "rollback", "card": "gpu0", "event_id": "evt-rb",
            "rollback_target": "miner-2.4.0", "rollback_drill_seconds": 37})
        self.assertEqual(rolled["state"], "rolling_back")
        self.assertEqual(rolled["owner"], "miner-v1")
        self.assertEqual(rolled["stable_version"], "miner-2.4.0")
        self.assertEqual(rolled["receipt"]["rollback"]["target"], "miner-2.4.0")
        self.assertEqual(rolled["receipt"]["rollback"]["drill_seconds"], 37)
        self.assertEqual(len(list((Path(self.tmp.name) / "receipts").glob("*.json"))), 1)
        reset = self.ledger.apply({
            "action": "reset", "card": "gpu0", "event_id": "evt-reset"})
        self.assertEqual(reset["state"], "stable_old")
        self.assertEqual(reset["owner"], "miner-v1")
        self.assertIn("stage", reset["allowed_actions"])

    def test_rollback_after_promote_restores_old_owner(self):
        self.run_full_swap()
        rolled = self.ledger.apply({
            "action": "rollback", "card": "gpu0", "event_id": "evt-rb-new",
            "rollback_target": "miner-2.4.0"})
        self.assertEqual(rolled["state"], "rolling_back")
        self.assertEqual(rolled["owner"], "miner-v1")
        self.assertEqual(rolled["stable_version"], "miner-2.4.0")

    def test_invalid_rollback_drill_seconds_refused(self):
        self.acquire()
        self.stage()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({
                "action": "rollback", "card": "gpu0", "event_id": "evt-rb-drill",
                "rollback_target": "miner-2.4.0", "rollback_drill_seconds": -5})
        self.assertEqual(ctx.exception.code, "INVALID_DRILL")

    def test_fail_safe_requires_reason_and_receipts(self):
        self.acquire()
        self.stage()
        self.prove()
        self.shift()
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.ledger.apply({"action": "fail", "card": "gpu0", "event_id": "evt-fail-empty"})
        self.assertEqual(ctx.exception.code, "REASON_REQUIRED")
        failed = self.ledger.apply({
            "action": "fail", "card": "gpu0", "event_id": "evt-fail",
            "reason": "rejected share spike above threshold"})
        self.assertEqual(failed["state"], "failed_safe")
        self.assertEqual(failed["receipt"]["fail_reason"], "rejected share spike above threshold")
        self.assertEqual(len(list((Path(self.tmp.name) / "receipts").glob("*.json"))), 1)
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.stage(event_id="evt-stage-after-fail", new_version="miner-2.6.0",
                       autotune_cache_version="miner-2.6.0")
        self.assertEqual(ctx.exception.code, "ILLEGAL_TRANSITION")
        reset = self.ledger.apply({
            "action": "reset", "card": "gpu0", "event_id": "evt-reset-fail"})
        self.assertEqual(reset["state"], "stable_old")

    def test_corrupt_state_file_is_refused_without_overwrite(self):
        Path(self.config["swap"]["state_file"]).write_text("{not json")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.acquire()
        self.assertEqual(ctx.exception.code, "STATE_CORRUPT")
        self.assertEqual(Path(self.config["swap"]["state_file"]).read_text(), "{not json")


class RollPlanTests(SwapTestCase):
    def test_canary_is_forced_first_and_floor_is_checked(self):
        cards = [
            {"card": f"gpu{i}", "hashrate": 100.0, "canary": i == 6}
            for i in range(7)
        ]
        plan = self.swap.plan_roll(cards, min_fleet_hashrate_ratio=0.85)
        self.assertTrue(plan["approved"])
        self.assertEqual(plan["steps"][0]["card"], "gpu6")
        self.assertTrue(plan["steps"][0]["canary"])
        self.assertEqual(plan["steps"][1]["card"], "gpu0")
        self.assertGreaterEqual(plan["expected_minimum_fleet_ratio"], 0.85)
        self.assertAlmostEqual(plan["steps"][0]["capacity_dip_percent"], 14.29, places=2)

    def test_floor_refusal_is_named(self):
        cards = [
            {"card": "gpu0", "hashrate": 100.0, "canary": True},
            {"card": "gpu1", "hashrate": 100.0},
        ]
        plan = self.swap.plan_roll(cards, min_fleet_hashrate_ratio=0.85)
        self.assertFalse(plan["approved"])
        self.assertEqual(plan["refusals"][0]["code"], "HASHRATE_FLOOR")
        self.assertAlmostEqual(plan["expected_minimum_fleet_ratio"], 0.5)

    def test_canary_rules_are_fail_closed(self):
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.plan_roll([{"card": "gpu0", "hashrate": 100.0}])
        self.assertEqual(ctx.exception.code, "CANARY_REQUIRED")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.plan_roll([
                {"card": "gpu0", "hashrate": 100.0, "canary": True},
                {"card": "gpu1", "hashrate": 100.0, "canary": True},
            ])
        self.assertEqual(ctx.exception.code, "MULTIPLE_CANARIES")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.plan_roll([
                {"card": "gpu0", "hashrate": 100.0, "canary": True},
                {"card": "gpu0", "hashrate": 100.0},
            ])
        self.assertEqual(ctx.exception.code, "PLAN_INVALID")

    def test_canary_first_can_be_disabled_by_config(self):
        plan = self.swap.plan_roll(
            [{"card": "gpu0", "hashrate": 100.0}, {"card": "gpu1", "hashrate": 100.0}],
            min_fleet_hashrate_ratio=0.5,
            require_canary_first=False,
        )
        self.assertTrue(plan["approved"])
        self.assertEqual([step["card"] for step in plan["steps"]], ["gpu0", "gpu1"])


class MiningReceiptTests(SwapTestCase):
    def test_card_receipt_hashes_wallet_and_computes_lost_work(self):
        receipt = self.swap.mining_card_receipt(
            observation(), swap_cfg=self.config["swap"])
        self.assertTrue(receipt["content_free"])
        self.assertEqual(receipt["gap_seconds"], 120.0)
        self.assertEqual(receipt["lost_hashrate_minutes"], 1200.0)
        self.assertTrue(receipt["proved"])
        self.assertFalse(receipt["rejected_share_spike"])
        self.assertTrue(receipt["cache_versioned"])
        self.assertTrue(receipt["wallet_address_hash"].startswith("sha256:"))
        text = json.dumps(receipt, sort_keys=True)
        self.assertNotIn("0x0000000000000000000000000000000000000001", text)
        self.assertTrue(receipt["receipt_hash"].startswith("sha256:"))

    def test_card_receipt_refuses_incomplete_or_bad_values(self):
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_card_receipt(
                observation(first_accepted_ts=900.0), swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "INVALID_TIMING")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_card_receipt(
                observation(shares=None), swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "RECEIPT_INCOMPLETE")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_card_receipt(
                observation(window_seconds=60.0), swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "WINDOW_TOO_SHORT")
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_card_receipt(
                observation(wallet_address=""), swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "WALLET_REQUIRED")

    def test_roll_receipt_reports_measured_ratio_not_zero_downtime(self):
        payload = {
            "baseline_fleet_hashrate": 1200.0,
            "min_fleet_hashrate_ratio": 0.4,
            "cards": [observation("gpu0"), observation("gpu1")],
            "fleet_hashrate_samples": [1200.0, 600.0, 590.0, 1200.0],
            "rollback_target": "miner-2.4.0",
            "rollback_drill_seconds": 37,
        }
        receipt = self.swap.mining_roll_receipt(payload, swap_cfg=self.config["swap"])
        self.assertTrue(receipt["measured"])
        self.assertEqual(receipt["minimum_fleet_hashrate"], 590.0)
        self.assertAlmostEqual(receipt["minimum_fleet_hashrate_ratio"], 0.491667, places=5)
        self.assertAlmostEqual(receipt["capacity_dip_percent"], 50.83, places=2)
        self.assertEqual(receipt["lost_hashrate_minutes"], 2400.0)
        self.assertEqual(receipt["wallet_address_hash"].split(":")[0], "sha256")
        self.assertTrue(receipt["good_swap"])
        self.assertEqual(receipt["rollback"]["drill_seconds"], 37)
        text = json.dumps(receipt, sort_keys=True)
        self.assertNotIn("0x0000000000000000000000000000000000000001", text)

    def test_roll_receipt_unknown_measurement_is_not_good(self):
        payload = {
            "baseline_fleet_hashrate": 1200.0,
            "cards": [observation("gpu0"), observation("gpu1")],
        }
        receipt = self.swap.mining_roll_receipt(payload, swap_cfg=self.config["swap"])
        self.assertFalse(receipt["measured"])
        self.assertIsNone(receipt["minimum_fleet_hashrate_ratio"])
        self.assertFalse(receipt["good_swap"])
        self.assertIn("minimum fleet hashrate not observed", receipt["reasons"])
        self.assertAlmostEqual(receipt["planned_minimum_fleet_ratio"], 0.5)

    def test_roll_receipt_refuses_spike_below_floor_cache_mismatch_wallet_mismatch(self):
        base = {
            "baseline_fleet_hashrate": 1200.0,
            "min_fleet_hashrate_ratio": 0.5,
            "cards": [observation("gpu0"), observation("gpu1")],
            "fleet_hashrate_samples": [1200.0, 600.0, 1200.0],
        }
        rejected = json.loads(json.dumps(base))
        rejected["cards"][0]["shares"]["rejected"] = 1
        result = self.swap.mining_roll_receipt(rejected, swap_cfg=self.config["swap"])
        self.assertFalse(result["good_swap"])
        self.assertIn("rejected share spike", result["reasons"])
        self.assertEqual(result["rejected_share_spikes"], 1)

        low = json.loads(json.dumps(base))
        low["fleet_hashrate_samples"] = [1200.0, 500.0, 1200.0]
        result = self.swap.mining_roll_receipt(low, swap_cfg=self.config["swap"])
        self.assertFalse(result["good_swap"])
        self.assertTrue(any("below floor" in reason for reason in result["reasons"]))

        stale_cache = json.loads(json.dumps(base))
        stale_cache["cards"][1]["autotune_cache_version"] = "miner-2.4.0"
        result = self.swap.mining_roll_receipt(stale_cache, swap_cfg=self.config["swap"])
        self.assertFalse(result["good_swap"])
        self.assertIn("autotune cache is not versioned with the new binary", result["reasons"])

        mismatch = json.loads(json.dumps(base))
        mismatch["cards"][1]["wallet_address"] = "0x0000000000000000000000000000000000000002"
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_roll_receipt(mismatch, swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "WALLET_MISMATCH")

        bad_drill = json.loads(json.dumps(base))
        bad_drill["rollback_drill_seconds"] = 0
        with self.assertRaises(self.swap.SwapRefusal) as ctx:
            self.swap.mining_roll_receipt(bad_drill, swap_cfg=self.config["swap"])
        self.assertEqual(ctx.exception.code, "INVALID_DRILL")


class SwapMcpTests(SwapTestCase):
    @contextmanager
    def _temp_config(self, allow_control=False):
        tmp = tempfile.TemporaryDirectory()
        try:
            data = json.loads(FIXTURE.read_text())
            data["swap"] = {
                "state_file": str(Path(tmp.name) / "swap-state.json"),
                "receipt_dir": str(Path(tmp.name) / "receipts"),
            }
            data["mcp"]["allow_control"] = allow_control
            path = Path(tmp.name) / "config.json"
            path.write_text(json.dumps(data))
            yield path
        finally:
            tmp.cleanup()

    def test_swap_tools_are_listed(self):
        listing = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        names = [tool["name"] for tool in listing["result"]["tools"]]
        for expected in ("swap_status", "swap_plan", "swap_receipt", "swap_action"):
            self.assertIn(expected, names)

    def test_swap_action_is_gated_and_replay_is_refused(self):
        with self._temp_config(allow_control=False) as path:
            with mock.patch.dict(os.environ, {"REVERB_MINER_MANAGER_CONFIG": str(path)}):
                response = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "swap_action", "arguments": {
                        "action": "acquire", "card": "gpu0", "owner": "miner-v1",
                        "event_id": "evt-1"}},
                })
                self.assertTrue(response["result"]["isError"])
                self.assertIn("allow_control", response["result"]["content"][0]["text"])
                status = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 3, "method": "tools/call",
                    "params": {"name": "swap_status", "arguments": {}},
                })
                self.assertFalse(status["result"]["isError"])
                self.assertEqual(
                    json.loads(status["result"]["content"][0]["text"])["cards"], {})
        with self._temp_config(allow_control=True) as path:
            with mock.patch.dict(os.environ, {"REVERB_MINER_MANAGER_CONFIG": str(path)}):
                acquired = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "swap_action", "arguments": {
                        "action": "acquire", "card": "gpu0", "owner": "miner-v1",
                        "event_id": "evt-1"}},
                })
                self.assertFalse(acquired["result"]["isError"])
                replay = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 5, "method": "tools/call",
                    "params": {"name": "swap_action", "arguments": {
                        "action": "acquire", "card": "gpu0", "owner": "miner-v1",
                        "event_id": "evt-1"}},
                })
                self.assertTrue(replay["result"]["isError"])
                self.assertIn("REPLAYED_EVENT", replay["result"]["content"][0]["text"])

    def test_swap_plan_and_receipt_tools_are_read_only(self):
        with self._temp_config(allow_control=False) as path:
            with mock.patch.dict(os.environ, {"REVERB_MINER_MANAGER_CONFIG": str(path)}):
                cards = [
                    {"card": f"gpu{i}", "hashrate": 100.0, "canary": i == 0}
                    for i in range(7)
                ]
                plan = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 6, "method": "tools/call",
                    "params": {"name": "swap_plan", "arguments": {"cards": cards}},
                })
                self.assertFalse(plan["result"]["isError"])
                self.assertTrue(
                    json.loads(plan["result"]["content"][0]["text"])["approved"])
                roll = {
                    "baseline_fleet_hashrate": 600.0,
                    "min_fleet_hashrate_ratio": 0.85,
                    "cards": [observation("gpu0")],
                    "fleet_hashrate_samples": [600.0, 540.0, 600.0],
                }
                receipt = self.mcp.handle_rpc({
                    "jsonrpc": "2.0", "id": 7, "method": "tools/call",
                    "params": {"name": "swap_receipt", "arguments": {"roll": roll}},
                })
                self.assertFalse(receipt["result"]["isError"])
                text = receipt["result"]["content"][0]["text"]
                payload = json.loads(text)
                self.assertTrue(payload["good_swap"])
                self.assertTrue(payload["receipt_hash"].startswith("sha256:"))
                self.assertNotIn("0x0000000000000000000000000000000000000001", text)


class SwapCliTests(SwapTestCase):
    def run_cli(self, *args, payload=None):
        command = [sys.executable, str(ROOT / "reverb-miner-swap"),
                   "--config", str(self.config_path), *args]
        return subprocess.run(
            command, input=payload, capture_output=True, text=True, timeout=30, check=False)

    def test_cli_apply_status_and_replay(self):
        payload = json.dumps({
            "action": "acquire", "card": "gpu0", "owner": "miner-v1", "event_id": "cli-1"})
        applied = self.run_cli("apply", "--input", "-", payload=payload)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(applied.stdout)["owner"], "miner-v1")
        status = self.run_cli("status", "gpu0")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["cards"]["gpu0"]["owner"], "miner-v1")
        replay = self.run_cli("apply", "--input", "-", payload=payload)
        self.assertEqual(replay.returncode, 1)
        self.assertEqual(json.loads(replay.stdout)["error"]["code"], "REPLAYED_EVENT")

    def test_cli_plan_refusal_exit_code(self):
        payload = json.dumps({"cards": [
            {"card": "gpu0", "hashrate": 100.0, "canary": True},
            {"card": "gpu1", "hashrate": 100.0},
        ]})
        planned = self.run_cli("plan", "--input", "-", payload=payload)
        self.assertEqual(planned.returncode, 1)
        result = json.loads(planned.stdout)
        self.assertFalse(result["approved"])
        self.assertEqual(result["refusals"][0]["code"], "HASHRATE_FLOOR")


if __name__ == "__main__":
    unittest.main()
