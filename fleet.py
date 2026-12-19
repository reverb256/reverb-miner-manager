#!/usr/bin/env python3
"""Fleet definitions loaded from the user's Reverb Miner Manager config.

`fleet.py` is a thin, config-driven facade. The repo ships no host names,
addresses, miner units, Kubernetes namespaces, or workload inventory; all of
that lives in `~/.config/reverb-miner-manager/config.json` (or the path given
by `--config` / `$REVERB_MINER_MANAGER_CONFIG`). See `config.example.json` and
the README for the schema.

Exports kept stable for the panel, CLI tools, and tests:
  FLEET, GPU_FLEET, AI_WORKLOADS, K8S, TELEMETRY, PATHS, MCP
  SSH_OPTIONS, switch_siblings(), hosts(), find_miner()
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config as _config  # noqa: E402

try:
    _config.bootstrap_env()
    CONFIG = _config.load_config()
except _config.ConfigError as exc:
    if __name__ != "__main__":
        raise
    print(f"config error: {exc}", file=sys.stderr)
    sys.exit(2)

FLEET = CONFIG["fleet"]
GPU_FLEET = CONFIG["gpu"]
AI_WORKLOADS = CONFIG["ai_workloads"]
K8S = CONFIG["k8s"]
TELEMETRY = CONFIG["telemetry"]
PATHS = CONFIG["paths"]
REVENUE = CONFIG["revenue"]
MCP = CONFIG["mcp"]
DEFAULTS = CONFIG["defaults"]

# Shared ssh mux options. One master connection per host keeps parallel probe
# sessions from tripping sshd's MaxStartups limit.
_SSH_CONTROL_DIR = f"/run/user/{os.getuid()}"
if not os.path.isdir(_SSH_CONTROL_DIR):
    _SSH_CONTROL_DIR = "/tmp"
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=6",
    "-o", "ServerAliveInterval=5",
    "-o", "ControlMaster=auto",
    "-o", f"ControlPath={_SSH_CONTROL_DIR}/ssh-miners-%C",
    "-o", "ControlPersist=60",
]


def switch_siblings(workload_id):
    """Workload ids that share a switchGroup with `workload_id`."""
    entry = AI_WORKLOADS.get(workload_id) or {}
    group = entry.get("switchGroup")
    if not group:
        return []
    return [
        other for other, config in AI_WORKLOADS.items()
        if other != workload_id and config.get("switchGroup") == group
    ]


def hosts():
    """Host names in config order."""
    return list(FLEET.keys())


def find_miner(host, unit):
    """The configured miner for one host/unit pair, or None."""
    if not unit:
        return None
    config = FLEET.get(host)
    if not config:
        return None
    bare = unit[:-8] if unit.endswith(".service") else unit
    for miner in config.get("miners") or []:
        k8s = miner.get("k8s") or {}
        if k8s.get("deploy") in (unit, bare):
            return miner
        miner_unit = miner.get("unit") or ""
        if miner_unit and miner_unit in (unit, bare, f"{bare}.service"):
            return miner
    return None


if __name__ == "__main__":
    import json
    print(json.dumps(_config.summary(CONFIG), indent=2, sort_keys=True))
