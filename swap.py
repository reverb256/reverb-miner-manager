#!/usr/bin/env python3
"""Card ownership mutex, guarded swap state machine, and mining receipts.

The transition table and required guard names live in ``state_machines.swap``
in the user's config. Swap policy (hashrate floor, share window, autotune cache
versioning, canary order, state path) lives in the ``swap`` config section.
This module only interprets that data and fails closed when a guard, event id,
or receipt field is missing.

The pattern is: overlap, prove, shift, drain, receipt. Mining cards roll one at
a time with a canary first; the receipt reports the observed minimum fleet
hashrate ratio and capacity dip instead of claiming zero downtime. Wallet
addresses are stored only as SHA-256 hashes in receipts.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import state as state_mod

try:  # POSIX advisory locking; Windows callers use the state machine through the API only.
    import fcntl
except ImportError:  # pragma: no cover - platform fallback
    fcntl = None

ACTIVE_STATES = {"staged", "proved", "shifting", "draining_old", "rolling_back"}
REQUIRED_ACTIONS = ("stage", "prove", "shift", "drain", "promote", "rollback", "fail", "reset")
SWAP_RECEIPT_ACTIONS = ("promote", "rollback", "fail")


class SwapRefusal(Exception):
    """A named fail-closed refusal from the swap engine."""

    def __init__(self, code, message, details=None):
        super().__init__(f"{code}: {message}")
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})

    def as_dict(self):
        error = {"code": self.code, "message": self.message}
        error.update(self.details)
        return {"ok": False, "error": error}


def _is_text(value):
    return isinstance(value, str) and bool(value.strip())


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _canonical(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _sha256_json(payload):
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def _receipt_hash(receipt):
    body = {key: value for key, value in receipt.items() if key != "receipt_hash"}
    return "sha256:" + _sha256_json(body)


def default_state_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    return str(Path(base) / "reverb-miner-manager" / "swap-state.json")


def resolve_state_path(config, override=None):
    if override:
        return Path(os.path.expanduser(str(override)))
    configured = str((config.get("swap") or {}).get("state_file") or "").strip()
    if configured:
        return Path(os.path.expanduser(configured))
    return Path(default_state_path())


def resolve_receipt_dir(config, state_path):
    configured = str((config.get("swap") or {}).get("receipt_dir") or "").strip()
    if configured:
        return Path(os.path.expanduser(configured))
    return Path(state_path).parent / "receipts"


def wallet_address_hash(address):
    """Return a content-free hash of a payout address; never echo the address."""
    text = str(address or "").strip()
    if not text:
        raise SwapRefusal("WALLET_REQUIRED", "wallet address is required to hash")
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


@contextmanager
def _exclusive(state_path):
    state_path = Path(state_path)
    state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_path = state_path.with_name(state_path.name + ".lock")
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validate_proof(proof, swap_cfg):
    if not isinstance(proof, dict):
        raise SwapRefusal("PROOF_INCOMPLETE", "proof object is required before prove")
    if not _is_text(proof.get("kind")):
        raise SwapRefusal("PROOF_INCOMPLETE", "proof.kind is required")
    if proof.get("passed") is not True:
        raise SwapRefusal("PROOF_FAILED", "proof.passed must be true")
    if not _is_text(proof.get("receipt_hash")):
        raise SwapRefusal("PROOF_INCOMPLETE", "proof.receipt_hash is required")
    samples = proof.get("samples")
    if not _is_int(samples) or samples < 1:
        raise SwapRefusal("PROOF_INCOMPLETE", "proof.samples must be a positive integer")
    window = proof.get("window_seconds")
    if not _is_number(window) or window <= 0:
        raise SwapRefusal("PROOF_INCOMPLETE", "proof.window_seconds must be a positive number")
    if proof.get("kind") == "mining":
        accepted = proof.get("accepted_shares")
        if not _is_int(accepted) or accepted < 1:
            raise SwapRefusal("PROOF_FAILED", "mining proof requires accepted_shares >= 1")
        for key in ("stale", "rejected"):
            value = proof.get(key)
            if not _is_int(value) or value < 0:
                raise SwapRefusal(
                    "PROOF_INCOMPLETE", f"mining proof requires non-negative integer {key}")
        minimum = swap_cfg.get("share_window_seconds", 600)
        if _is_number(minimum) and window < minimum:
            raise SwapRefusal(
                "PROOF_FAILED",
                f"mining proof window {window:g}s is shorter than share_window_seconds {minimum:g}s",
            )


def _proof_summary(proof):
    keys = (
        "kind", "passed", "window_seconds", "samples", "accepted_shares",
        "stale", "rejected", "receipt_hash",
    )
    return {key: proof[key] for key in keys if key in proof}


def plan_roll(cards, *, min_fleet_hashrate_ratio=0.85, require_canary_first=True):
    """Order a card-by-card roll, canary first, and check the hashrate floor.

    Plan-time ratios are expected ratios from configured baselines, not live
    measurements. A roll that drops below the floor is not approved.
    """
    if not isinstance(cards, list) or not cards:
        raise SwapRefusal("PLAN_INVALID", "cards must be a non-empty list")
    if not _is_number(min_fleet_hashrate_ratio) or not 0 < float(min_fleet_hashrate_ratio) <= 1:
        raise SwapRefusal(
            "PLAN_INVALID", "min_fleet_hashrate_ratio must be greater than 0 and at most 1")
    normalized = []
    seen = set()
    for index, item in enumerate(cards):
        if not isinstance(item, dict):
            raise SwapRefusal("PLAN_INVALID", f"cards[{index}] must be an object")
        name = str(item.get("card") or item.get("name") or "").strip()
        hashrate = item.get("hashrate", item.get("baseline_hashrate"))
        canary = item.get("canary", False)
        if not name:
            raise SwapRefusal("PLAN_INVALID", f"cards[{index}].card is required")
        if name in seen:
            raise SwapRefusal("PLAN_INVALID", f"duplicate card {name!r}")
        if not _is_number(hashrate) or hashrate <= 0:
            raise SwapRefusal("PLAN_INVALID", f"cards[{index}].hashrate must be a positive number")
        if not isinstance(canary, bool):
            raise SwapRefusal("PLAN_INVALID", f"cards[{index}].canary must be true or false")
        seen.add(name)
        normalized.append({"card": name, "hashrate": float(hashrate), "canary": canary})

    canaries = [item for item in normalized if item["canary"]]
    if require_canary_first:
        if not canaries:
            raise SwapRefusal("CANARY_REQUIRED", "one card must be marked canary")
        if len(canaries) > 1:
            raise SwapRefusal("MULTIPLE_CANARIES", "only one card may be the canary")
        ordered = canaries + [item for item in normalized if not item["canary"]]
    else:
        ordered = normalized

    total = sum(item["hashrate"] for item in ordered)
    floor = float(min_fleet_hashrate_ratio)
    steps = []
    refusals = []
    for index, item in enumerate(ordered):
        during = total - item["hashrate"]
        ratio = during / total if total else 0.0
        meets = ratio + 1e-12 >= floor
        step = {
            "step": index + 1,
            "card": item["card"],
            "canary": item["canary"],
            "baseline_hashrate": round(item["hashrate"], 6),
            "fleet_hashrate_during": round(during, 6),
            "fleet_ratio_during": round(ratio, 6),
            "capacity_dip_percent": round((1.0 - ratio) * 100.0, 2),
            "meets_floor": meets,
        }
        steps.append(step)
        if not meets:
            refusals.append({
                "step": index + 1,
                "card": item["card"],
                "code": "HASHRATE_FLOOR",
                "message": (
                    f"fleet would drop to {ratio * 100:.2f}% of baseline, "
                    f"below floor {floor * 100:.2f}%"
                ),
            })
    return {
        "ok": not refusals,
        "approved": not refusals,
        "mode": "card_by_card",
        "canary_first": bool(require_canary_first),
        "baseline_fleet_hashrate": round(total, 6),
        "min_fleet_hashrate_ratio_floor": floor,
        "expected_minimum_fleet_ratio": round(min(s["fleet_ratio_during"] for s in steps), 6),
        "steps": steps,
        "refusals": refusals,
    }


def _required_text(source, key, prefix=""):
    value = source.get(key)
    if not _is_text(value):
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} is required")
    return value.strip()


def _required_number(source, key, prefix="", *, positive=False, nonnegative=False):
    value = source.get(key)
    if not _is_number(value):
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} must be a number")
    if positive and value <= 0:
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} must be greater than 0")
    if nonnegative and value < 0:
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} must not be negative")
    return float(value)


def _required_int(source, key, prefix="", *, minimum=0):
    value = source.get(key)
    if not _is_int(value):
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} must be an integer")
    if value < minimum:
        raise SwapRefusal("RECEIPT_INCOMPLETE", f"{prefix}{key} must be at least {minimum}")
    return value


def mining_card_receipt(observation, *, swap_cfg=None):
    """Per-card mining swap receipt from operator-supplied measurements."""
    swap_cfg = swap_cfg if isinstance(swap_cfg, dict) else {}
    if not isinstance(observation, dict):
        raise SwapRefusal("RECEIPT_INCOMPLETE", "card observation must be an object")
    card = _required_text(observation, "card")
    old_version = _required_text(observation, "old_version")
    new_version = _required_text(observation, "new_version")
    config_hash = _required_text(observation, "new_config_hash")
    cache_version = _required_text(observation, "autotune_cache_version")
    baseline = _required_number(observation, "baseline_hashrate", positive=True)
    stop_ts = _required_number(observation, "stop_ts")
    first_ts = _required_number(observation, "first_accepted_ts")
    window = _required_number(observation, "window_seconds", positive=True)
    if swap_cfg:
        minimum = swap_cfg.get("share_window_seconds", 600)
        if _is_number(minimum) and window < minimum:
            raise SwapRefusal(
                "WINDOW_TOO_SHORT",
                f"window_seconds {window:g} is shorter than configured share_window_seconds {minimum:g}",
            )
    shares = observation.get("shares")
    if not isinstance(shares, dict):
        raise SwapRefusal("RECEIPT_INCOMPLETE", "shares object is required")
    accepted = _required_int(shares, "accepted", prefix="shares.")
    stale = _required_int(shares, "stale", prefix="shares.")
    rejected = _required_int(shares, "rejected", prefix="shares.")
    hashrate_before = _required_number(observation, "hashrate_before", nonnegative=True)
    hashrate_during = _required_number(observation, "hashrate_during", nonnegative=True)
    hashrate_after = _required_number(observation, "hashrate_after", nonnegative=True)
    power_peak = _required_number(observation, "power_peak_w", nonnegative=True)
    temp_peak = _required_number(observation, "temp_peak_c")

    raw_hash = observation.get("wallet_address_hash")
    if _is_text(raw_hash):
        wallet_hash = raw_hash.strip()
        if not wallet_hash.startswith("sha256:"):
            raise SwapRefusal(
                "WALLET_HASH_INVALID", "wallet_address_hash must start with sha256:")
    elif _is_text(observation.get("wallet_address")):
        wallet_hash = wallet_address_hash(observation.get("wallet_address"))
    else:
        raise SwapRefusal("WALLET_REQUIRED", "wallet_address or wallet_address_hash is required")

    if first_ts < stop_ts:
        raise SwapRefusal("INVALID_TIMING", "first_accepted_ts must be >= stop_ts")
    gap_seconds = first_ts - stop_ts
    lost_hashrate_minutes = baseline * gap_seconds / 60.0
    receipt = {
        "version": 1,
        "content_free": True,
        "card": card,
        "old_version": old_version,
        "new_version": new_version,
        "new_config_hash": config_hash,
        "autotune_cache_version": cache_version,
        "cache_versioned": cache_version == new_version,
        "wallet_address_hash": wallet_hash,
        "stop_ts": stop_ts,
        "first_accepted_ts": first_ts,
        "gap_seconds": round(gap_seconds, 3),
        "baseline_hashrate": baseline,
        "lost_hashrate_minutes": round(lost_hashrate_minutes, 3),
        "hashrate_before": hashrate_before,
        "hashrate_during": hashrate_during,
        "hashrate_after": hashrate_after,
        "power_peak_w": power_peak,
        "temp_peak_c": temp_peak,
        "window_seconds": window,
        "shares": {"accepted": accepted, "stale": stale, "rejected": rejected},
        "proved": accepted > 0,
        "rejected_share_spike": rejected > 0,
    }
    if _is_number(observation.get("expected_difficulty")):
        receipt["expected_difficulty"] = float(observation["expected_difficulty"])
    receipt["receipt_hash"] = _receipt_hash(receipt)
    return receipt


def mining_roll_receipt(payload, *, swap_cfg=None):
    """Fleet mining roll receipt: measured minimum fleet ratio, dip, lost work."""
    swap_cfg = swap_cfg if isinstance(swap_cfg, dict) else {}
    if not isinstance(payload, dict):
        raise SwapRefusal("RECEIPT_INCOMPLETE", "roll payload must be an object")
    cards = payload.get("cards")
    if not isinstance(cards, list) or not cards:
        raise SwapRefusal("RECEIPT_INCOMPLETE", "cards list is required")
    receipts = [mining_card_receipt(item, swap_cfg=swap_cfg) for item in cards]
    names = [item["card"] for item in receipts]
    if len(set(names)) != len(names):
        raise SwapRefusal("RECEIPT_INCOMPLETE", "duplicate card in roll receipt")
    wallet_hashes = sorted({item["wallet_address_hash"] for item in receipts})
    if len(wallet_hashes) != 1:
        raise SwapRefusal("WALLET_MISMATCH", "all cards must use the same payout address hash")

    baseline = payload.get("baseline_fleet_hashrate")
    if baseline is None:
        baseline = sum(item["baseline_hashrate"] for item in receipts)
    baseline = _required_number(
        {"baseline_fleet_hashrate": baseline}, "baseline_fleet_hashrate", positive=True)
    if any(item["baseline_hashrate"] > baseline for item in receipts):
        raise SwapRefusal(
            "RECEIPT_INCOMPLETE", "baseline_fleet_hashrate is smaller than a card baseline")
    floor = payload.get(
        "min_fleet_hashrate_ratio", swap_cfg.get("min_fleet_hashrate_ratio", 0.85))
    floor = _required_number(
        {"min_fleet_hashrate_ratio": floor}, "min_fleet_hashrate_ratio", positive=True)
    if floor > 1:
        raise SwapRefusal("RECEIPT_INCOMPLETE", "min_fleet_hashrate_ratio must be at most 1")

    samples = payload.get("fleet_hashrate_samples")
    minimum_fleet = None
    measured_ratio = None
    if samples is not None:
        if not isinstance(samples, list) or not samples:
            raise SwapRefusal(
                "RECEIPT_INCOMPLETE", "fleet_hashrate_samples must be a non-empty list when supplied")
        values = []
        for index, value in enumerate(samples):
            if not _is_number(value) or value < 0:
                raise SwapRefusal(
                    "RECEIPT_INCOMPLETE",
                    f"fleet_hashrate_samples[{index}] must be a non-negative number",
                )
            values.append(float(value))
        minimum_fleet = min(values)
        measured_ratio = minimum_fleet / baseline

    planned_minimum_ratio = (baseline - max(item["baseline_hashrate"] for item in receipts)) / baseline
    drill = payload.get("rollback_drill_seconds")
    if drill is not None and (not _is_number(drill) or drill <= 0):
        raise SwapRefusal("INVALID_DRILL", "rollback_drill_seconds must be a positive number")
    reasons = []
    if not all(item["proved"] for item in receipts):
        reasons.append("accepted-share proof missing")
    if any(item["rejected_share_spike"] for item in receipts):
        reasons.append("rejected share spike")
    if not all(item["cache_versioned"] for item in receipts):
        reasons.append("autotune cache is not versioned with the new binary")
    if measured_ratio is None:
        reasons.append("minimum fleet hashrate not observed")
    elif measured_ratio + 1e-12 < floor:
        reasons.append(
            f"minimum fleet hashrate {measured_ratio * 100:.2f}% is below floor {floor * 100:.2f}%")

    rollback = {}
    if _is_text(payload.get("rollback_target")):
        rollback["target"] = payload["rollback_target"].strip()
    if drill is not None:
        rollback["drill_seconds"] = float(drill)
    receipt = {
        "version": 1,
        "content_free": True,
        "mode": "card_by_card",
        "baseline_fleet_hashrate": baseline,
        "min_fleet_hashrate_ratio_floor": floor,
        "planned_minimum_fleet_ratio": round(planned_minimum_ratio, 6),
        "measured": measured_ratio is not None,
        "minimum_fleet_hashrate": minimum_fleet,
        "minimum_fleet_hashrate_ratio": (
            round(measured_ratio, 6) if measured_ratio is not None else None),
        "capacity_dip_percent": (
            round((1.0 - measured_ratio) * 100.0, 2) if measured_ratio is not None else None),
        "rejected_share_spikes": sum(1 for item in receipts if item["rejected_share_spike"]),
        "lost_hashrate_minutes": round(
            sum(item["lost_hashrate_minutes"] for item in receipts), 3),
        "wallet_address_hash": wallet_hashes[0],
        "cards": receipts,
        "good_swap": not reasons,
        "reasons": reasons,
        "rollback": rollback,
        "note": (
            "Claim zero downtime only when the measured fleet ratio is 1.0 and no work is lost; "
            "otherwise report the measured ratio, capacity dip, and lost hashrate-minutes."
        ),
    }
    receipt["receipt_hash"] = _receipt_hash(receipt)
    return receipt


class SwapLedger:
    """Card ownership mutex plus the guarded swap state machine, on disk."""

    def __init__(self, config, state_path=None, clock=None):
        self.config = config if isinstance(config, dict) else {}
        self.swap_cfg = self.config.get("swap") or {}
        self.state_path = resolve_state_path(self.config, state_path)
        self.receipt_dir = resolve_receipt_dir(self.config, self.state_path)
        self.machine = state_mod.get_machine(
            self.config.get("state_machines") or {}, "swap")
        missing = [
            action for action in REQUIRED_ACTIONS
            if not isinstance(self.machine.actions.get(action), dict)
        ]
        if missing:
            raise SwapRefusal(
                "MACHINE_INCOMPLETE",
                f"state_machines.swap is missing actions: {', '.join(missing)}",
            )
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # --- storage -----------------------------------------------------------

    def _now(self):
        value = self.clock()
        if not isinstance(value, datetime):
            raise SwapRefusal("CLOCK_INVALID", "clock must return a datetime")
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _empty_ledger(self):
        return {"version": 1, "cards": {}, "events": {}}

    def _read(self):
        if not self.state_path.is_file():
            return self._empty_ledger()
        try:
            with self.state_path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise SwapRefusal("STATE_CORRUPT", f"cannot read swap state: {exc}") from exc
        if (not isinstance(data, dict) or data.get("version") != 1
                or not isinstance(data.get("cards"), dict)
                or not isinstance(data.get("events"), dict)):
            raise SwapRefusal("STATE_CORRUPT", "swap state file has an unsupported shape")
        return data

    def _write(self, ledger):
        try:
            _atomic_write(self.state_path, ledger)
        except OSError as exc:
            raise SwapRefusal("STATE_WRITE_FAILED", f"cannot write swap state: {exc}") from exc

    # --- state helpers -----------------------------------------------------

    def _card_entry(self, ledger, card_name, *, create=False):
        cards = ledger["cards"]
        entry = cards.get(card_name)
        if entry is None:
            if not create:
                raise SwapRefusal("UNKNOWN_CARD", f"card {card_name!r} is not in the swap ledger")
            entry = {"owner": None, "stable_version": None}
            cards[card_name] = entry
        if not isinstance(entry, dict):
            raise SwapRefusal("STATE_CORRUPT", f"card {card_name!r} entry is not an object")
        entry.setdefault("owner", None)
        entry.setdefault("stable_version", None)
        return entry

    def _machine_state(self, entry):
        machine = entry.get("machine")
        if not isinstance(machine, dict):
            return self.machine.initial
        state = machine.get("state") or self.machine.initial
        if state not in self.machine.states:
            raise SwapRefusal("STATE_CORRUPT", f"unknown recorded swap state {state!r}")
        return state

    def _machine(self, entry):
        machine = entry.get("machine")
        if not isinstance(machine, dict):
            machine = {"state": self.machine.initial, "history": [], "proved_versions": []}
            entry["machine"] = machine
        machine.setdefault("history", [])
        machine.setdefault("proved_versions", [])
        if machine.get("state") not in self.machine.states:
            raise SwapRefusal("STATE_CORRUPT", f"unknown recorded swap state {machine.get('state')!r}")
        return machine

    def _record_event(self, ledger, event_id, card_name, action, target, ts):
        ledger["events"][event_id] = {
            "card": card_name,
            "action": action,
            "to": target,
            "ts": ts,
        }

    def _history_append(self, machine, action, event_id, from_state, target, ts, guards):
        item = {
            "action": action,
            "event_id": event_id,
            "from": from_state,
            "to": target,
            "ts": ts,
            "guards": guards,
        }
        machine.setdefault("history", []).append(item)
        return item

    # --- guards ------------------------------------------------------------

    def _check_guards(self, action, entry, payload):
        names = self.machine.guards_for(action)
        results = []
        failures = []
        for name in names:
            validator = getattr(self, "_guard_" + str(name), None)
            if validator is None:
                results.append({"name": name, "passed": False})
                failures.append((name, "no validator is registered for this guard (fail closed)"))
                continue
            try:
                error = validator(entry, payload)
            except SwapRefusal:
                raise
            if error:
                results.append({"name": name, "passed": False})
                failures.append((name, str(error)))
            else:
                results.append({"name": name, "passed": True})
        if failures:
            raise SwapRefusal(
                "GUARD_FAILED",
                "; ".join(f"{name}: {message}" for name, message in failures),
                {"guards": [name for name, _ in failures]},
            )
        return results

    def _guard_new_version_staged(self, entry, payload):
        owner = entry.get("owner")
        if not _is_text(owner):
            raise SwapRefusal(
                "OWNER_REQUIRED", "card has no recorded owner; acquire ownership before staging")
        old_owner = str(payload.get("old_owner") or owner).strip()
        if old_owner != owner:
            raise SwapRefusal(
                "OWNER_CONFLICT", f"card is owned by {owner!r}, not {old_owner!r}")
        old_version = str(payload.get("old_version") or "").strip()
        new_version = str(payload.get("new_version") or "").strip()
        config_hash = str(payload.get("new_config_hash") or "").strip()
        if not old_version or not new_version or not config_hash:
            return "old_version, new_version, and new_config_hash are required"
        if old_version == new_version:
            return "new_version must differ from old_version"
        stable = entry.get("stable_version")
        if _is_text(stable) and old_version != stable:
            raise SwapRefusal(
                "VERSION_MISMATCH", f"card stable version is {stable!r}, not {old_version!r}")
        if self.swap_cfg.get("require_autotune_cache_version", True):
            cache_version = str(payload.get("autotune_cache_version") or "").strip()
            if not cache_version:
                raise SwapRefusal(
                    "AUTOTUNE_CACHE_UNVERSIONED",
                    "autotune_cache_version is required (set swap.require_autotune_cache_version=false to disable)",
                )
            if cache_version != new_version:
                raise SwapRefusal(
                    "AUTOTUNE_CACHE_UNVERSIONED",
                    "autotune_cache_version must match new_version",
                )
        return None

    def _guard_readiness_proved(self, entry, payload):
        _validate_proof(payload.get("proof"), self.swap_cfg)
        return None

    def _guard_rollback_written(self, entry, payload):
        if not _is_text(payload.get("rollback_trigger")):
            raise SwapRefusal(
                "ROLLBACK_TRIGGER_REQUIRED",
                "rollback_trigger must name the automatic rollback signals before shift",
            )
        machine = entry.get("machine") or {}
        proved = list(machine.get("proved_versions") or [])
        target = str(payload.get("rollback_target") or machine.get("old_version") or "").strip()
        if not target or target not in proved:
            raise SwapRefusal(
                "ROLLBACK_NOT_PROVED", f"rollback target {target!r} was never proved")
        return None

    def _guard_new_accepts_work(self, entry, payload):
        if payload.get("new_accepts_work") is not True:
            raise SwapRefusal(
                "GUARD_FAILED", "new_accepts_work must be observed true before draining old")
        return None

    def _guard_old_stopped_accepting(self, entry, payload):
        if payload.get("old_stopped_accepting") is not True:
            raise SwapRefusal(
                "GUARD_FAILED", "old_stopped_accepting must be observed true before draining old")
        return None

    def _guard_old_drained(self, entry, payload):
        if payload.get("old_drained") is not True:
            raise SwapRefusal("GUARD_FAILED", "old_drained must be observed true before promote")
        return None

    def _guard_resource_released(self, entry, payload):
        if payload.get("resource_released") is not True:
            raise SwapRefusal(
                "GUARD_FAILED", "resource_released must be observed true before promote")
        return None

    def _guard_rollback_target_proved(self, entry, payload):
        machine = entry.get("machine") or {}
        target = str(payload.get("rollback_target") or "").strip()
        if not target:
            raise SwapRefusal("ROLLBACK_NOT_PROVED", "rollback_target is required")
        proved = list(machine.get("proved_versions") or [])
        if target not in proved:
            raise SwapRefusal(
                "ROLLBACK_NOT_PROVED", f"rollback target {target!r} was never proved")
        return None

    # --- receipts ----------------------------------------------------------

    def _build_receipt(self, card_name, entry):
        machine = entry.get("machine") if isinstance(entry.get("machine"), dict) else {}
        history = copy.deepcopy(machine.get("history") or [])
        timestamps = {}
        if history:
            timestamps[history[0]["from"]] = history[0]["ts"]
            for item in history:
                timestamps.setdefault(item["to"], item["ts"])
        guards = []
        for item in history:
            for guard in item.get("guards") or []:
                guards.append({
                    "action": item["action"],
                    "name": guard["name"],
                    "passed": bool(guard["passed"]),
                })
        receipt = {
            "version": 1,
            "content_free": True,
            "card": card_name,
            "state": machine.get("state") or self.machine.initial,
            "owner": entry.get("owner"),
            "stable_version": entry.get("stable_version"),
            "old_version": machine.get("old_version"),
            "new_version": machine.get("new_version"),
            "new_config_hash": machine.get("new_config_hash"),
            "autotune_cache_version": machine.get("autotune_cache_version"),
            "old_owner": machine.get("old_owner"),
            "new_owner": machine.get("new_owner"),
            "proved_versions": sorted(set(machine.get("proved_versions") or [])),
            "timestamps": timestamps,
            "guards": guards,
            "proof": copy.deepcopy(machine.get("proof")),
            "events": history,
            "fail_reason": machine.get("fail_reason"),
        }
        rollback = {
            key: value for key, value in (
                ("target", machine.get("rollback_target")),
                ("trigger", machine.get("rollback_trigger")),
                ("drill_seconds", machine.get("rollback_drill_seconds")),
            ) if value is not None
        }
        if rollback:
            receipt["rollback"] = rollback
        receipt = {key: value for key, value in receipt.items() if value is not None}
        receipt["receipt_hash"] = _receipt_hash(receipt)
        return receipt

    def _write_receipt_file(self, card_name, action, receipt):
        safe = "".join(
            char if char.isalnum() or char in "-_." else "_" for char in card_name
        )[:60] or "card"
        digest = receipt["receipt_hash"].split(":", 1)[-1][:16]
        path = Path(self.receipt_dir) / f"{safe}-{action}-{digest}.json"
        try:
            _atomic_write(path, receipt)
        except OSError as exc:
            raise SwapRefusal(
                "RECEIPT_WRITE_FAILED", f"cannot write swap receipt: {exc}") from exc
        return path

    def _allowed_actions(self, state):
        try:
            return self.machine.allowed_actions(state)
        except state_mod.StateMachineError:
            return []

    def _result(self, card_name, entry, action):
        state = self._machine_state(entry)
        machine = entry.get("machine") if isinstance(entry.get("machine"), dict) else {}
        receipt = machine.get("receipt") if isinstance(machine.get("receipt"), dict) else None
        if receipt is None:
            receipt = self._build_receipt(card_name, entry)
        return {
            "ok": True,
            "action": action,
            "card": card_name,
            "state": state,
            "owner": entry.get("owner"),
            "stable_version": entry.get("stable_version"),
            "allowed_actions": self._allowed_actions(state),
            "receipt": receipt,
        }

    # --- public actions ----------------------------------------------------

    def apply(self, payload):
        """Apply one ownership or swap action; every action needs a fresh event_id."""
        if not isinstance(payload, dict):
            raise SwapRefusal("INVALID_PAYLOAD", "payload must be an object")
        action = str(payload.get("action") or "").strip()
        if not action:
            raise SwapRefusal("MISSING_ACTION", "action is required")
        card_name = str(payload.get("card") or "").strip()
        if not card_name:
            raise SwapRefusal("MISSING_CARD", "card is required")
        event_id = str(payload.get("event_id") or "").strip()
        if not event_id:
            raise SwapRefusal(
                "MISSING_EVENT_ID", "event_id is required for every swap command")
        handler = {
            "acquire": self._apply_acquire,
            "release": self._apply_release,
        }.get(action, self._apply_transition)
        with _exclusive(self.state_path):
            ledger = self._read()
            if event_id in ledger["events"]:
                raise SwapRefusal(
                    "REPLAYED_EVENT",
                    f"event id {event_id!r} was already applied; state unchanged",
                    {"event_id": event_id},
                )
            result = handler(ledger, card_name, action, payload, event_id)
            self._write(ledger)
            return result

    def _apply_acquire(self, ledger, card_name, action, payload, event_id):
        owner = str(payload.get("owner") or "").strip()
        if not owner:
            raise SwapRefusal("OWNER_REQUIRED", "owner is required")
        entry = self._card_entry(ledger, card_name, create=True)
        current = entry.get("owner")
        if current and current != owner:
            raise SwapRefusal(
                "OWNER_CONFLICT", f"card {card_name!r} is already owned by {current!r}")
        state = self._machine_state(entry)
        if state in ACTIVE_STATES:
            raise SwapRefusal(
                "SWAP_IN_PROGRESS", f"card {card_name!r} has a swap in state {state!r}")
        entry["owner"] = owner
        ts = self._now()
        self._record_event(ledger, event_id, card_name, action, state, ts)
        return self._result(card_name, entry, action)

    def _apply_release(self, ledger, card_name, action, payload, event_id):
        owner = str(payload.get("owner") or "").strip()
        if not owner:
            raise SwapRefusal("OWNER_REQUIRED", "owner is required")
        entry = self._card_entry(ledger, card_name)
        if entry.get("owner") != owner:
            raise SwapRefusal(
                "NOT_OWNER", f"card {card_name!r} is not owned by {owner!r}")
        state = self._machine_state(entry)
        if state in ACTIVE_STATES:
            raise SwapRefusal(
                "SWAP_IN_PROGRESS",
                f"cannot release ownership while swap is in state {state!r}",
            )
        entry["owner"] = None
        ts = self._now()
        self._record_event(ledger, event_id, card_name, action, state, ts)
        return self._result(card_name, entry, action)

    def _apply_transition(self, ledger, card_name, action, payload, event_id):
        if action not in REQUIRED_ACTIONS:
            raise SwapRefusal("UNKNOWN_ACTION", f"unknown swap action {action!r}")
        entry = ledger["cards"].get(card_name)
        if entry is None:
            if action == "stage":
                raise SwapRefusal(
                    "OWNER_REQUIRED", "card has no recorded owner; acquire ownership before staging")
            raise SwapRefusal("UNKNOWN_CARD", f"card {card_name!r} is not in the swap ledger")
        if not isinstance(entry, dict):
            raise SwapRefusal("STATE_CORRUPT", f"card {card_name!r} entry is not an object")
        entry.setdefault("owner", None)
        entry.setdefault("stable_version", None)
        from_state = self._machine_state(entry)
        if action == "stage" and from_state in ACTIVE_STATES:
            raise SwapRefusal(
                "SWAP_IN_PROGRESS",
                f"card {card_name!r} already has a swap in state {from_state!r}",
            )
        try:
            target = self.machine.action(from_state, action)
        except state_mod.StateMachineError as exc:
            raise SwapRefusal("ILLEGAL_TRANSITION", str(exc)) from exc
        guards = self._check_guards(action, entry, payload)
        machine = self._machine(entry)
        now = self._now()

        if action == "stage":
            old_owner = entry["owner"]
            new_owner = str(payload.get("new_owner") or old_owner).strip() or old_owner
            old_version = str(payload["old_version"]).strip()
            new_version = str(payload["new_version"]).strip()
            config_hash = str(payload["new_config_hash"]).strip()
            cache_version = str(payload.get("autotune_cache_version") or "").strip()
            machine = {
                "state": target,
                "old_version": old_version,
                "new_version": new_version,
                "new_config_hash": config_hash,
                "old_owner": old_owner,
                "new_owner": new_owner,
                "autotune_cache_version": cache_version,
                "proved_versions": [old_version],
                "history": [],
            }
            entry["machine"] = machine
            entry["stable_version"] = old_version
        else:
            if action == "prove":
                proof = payload["proof"]
                machine["proof"] = _proof_summary(proof)
                proved = machine.setdefault("proved_versions", [])
                if machine.get("new_version") and machine["new_version"] not in proved:
                    proved.append(machine["new_version"])
            elif action == "shift":
                machine["rollback_trigger"] = str(payload["rollback_trigger"]).strip()
                machine["rollback_target"] = str(
                    payload.get("rollback_target") or machine.get("old_version") or "").strip()
            elif action == "drain":
                machine["drain"] = {
                    "new_accepts_work": True,
                    "old_stopped_accepting": True,
                }
            elif action == "promote":
                drill = payload.get("rollback_drill_seconds")
                if drill is not None:
                    if not _is_number(drill) or drill <= 0:
                        raise SwapRefusal(
                            "INVALID_DRILL", "rollback_drill_seconds must be a positive number")
                    machine["rollback_drill_seconds"] = float(drill)
                entry["owner"] = machine.get("new_owner") or entry.get("owner")
                entry["stable_version"] = machine.get("new_version")
            elif action == "rollback":
                rollback_target = str(
                    payload.get("rollback_target") or machine.get("old_version") or "").strip()
                machine["rollback_target"] = rollback_target
                drill = payload.get("rollback_drill_seconds")
                if drill is not None:
                    if not _is_number(drill) or drill <= 0:
                        raise SwapRefusal(
                            "INVALID_DRILL", "rollback_drill_seconds must be a positive number")
                    machine["rollback_drill_seconds"] = float(drill)
                if rollback_target == machine.get("old_version"):
                    entry["owner"] = machine.get("old_owner")
                elif rollback_target == machine.get("new_version"):
                    entry["owner"] = machine.get("new_owner")
                entry["stable_version"] = rollback_target
            elif action == "fail":
                reason = str(payload.get("reason") or "").strip()
                if not reason:
                    raise SwapRefusal("REASON_REQUIRED", "fail requires a named reason")
                machine["fail_reason"] = reason
            elif action == "reset":
                stable = (
                    machine.get("rollback_target")
                    or machine.get("old_version")
                    or entry.get("stable_version")
                )
                if _is_text(stable):
                    entry["stable_version"] = stable
                    machine["proved_versions"] = [stable]
                machine.pop("receipt", None)
            machine["state"] = target

        self._history_append(
            machine, action, event_id, from_state, target, now, guards)
        if action in SWAP_RECEIPT_ACTIONS:
            receipt = self._build_receipt(card_name, entry)
            self._write_receipt_file(card_name, action, receipt)
            machine["receipt"] = receipt
        self._record_event(ledger, event_id, card_name, action, target, now)
        return self._result(card_name, entry, action)

    def status(self, card=None):
        """Return ledger state without changing it."""
        card_name = str(card).strip() if card else None
        with _exclusive(self.state_path):
            ledger = self._read()
        cards = {}
        if card_name:
            if card_name not in ledger["cards"]:
                raise SwapRefusal("UNKNOWN_CARD", f"card {card_name!r} is not in the swap ledger")
            cards[card_name] = self._card_status(card_name, ledger["cards"][card_name])
        else:
            for name in sorted(ledger["cards"]):
                cards[name] = self._card_status(name, ledger["cards"][name])
        return {
            "ok": True,
            "state_file": str(self.state_path),
            "cards": cards,
            "events": len(ledger["events"]),
        }

    def _card_status(self, card_name, entry):
        state = self._machine_state(entry)
        machine = entry.get("machine") if isinstance(entry.get("machine"), dict) else {}
        receipt = machine.get("receipt")
        if not isinstance(receipt, dict):
            receipt = self._build_receipt(card_name, entry)
        return {
            "state": state,
            "owner": entry.get("owner"),
            "stable_version": entry.get("stable_version"),
            "allowed_actions": self._allowed_actions(state),
            "receipt": receipt,
        }
