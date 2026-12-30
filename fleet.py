#!/usr/bin/env python3
"""Fleet definitions loaded from the user's Reverb Miner Manager config.

`fleet.py` is a thin, config-driven facade. The repo ships no host names,
addresses, miner units, Kubernetes namespaces, or workload inventory; all of
that lives in `~/.config/reverb-miner-manager/config.json` (or the path given
by `--config` / `$REVERB_MINER_MANAGER_CONFIG`). See `config.example.json` and
the README for the schema.

Exports kept stable for the panel, CLI tools, and tests:
  FLEET, GPU_FLEET, AI_WORKLOADS, STRATA, K8S, TELEMETRY, PATHS, REVENUE, MCP,
  DEFAULTS, STATE_MACHINES, TIMEOUTS, CACHE, PROCESSES, SSH, CONTRACT, SWAP
  SSH_OPTIONS, SSH_BASIC_OPTIONS, switch_siblings(), hosts(), find_miner()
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
STRATA = CONFIG["strata"]
K8S = CONFIG["k8s"]
TELEMETRY = CONFIG["telemetry"]
PATHS = CONFIG["paths"]
REVENUE = CONFIG["revenue"]
MCP = CONFIG["mcp"]
DEFAULTS = CONFIG["defaults"]
STATE_MACHINES = CONFIG["state_machines"]
TIMEOUTS = CONFIG["timeouts"]
CACHE = CONFIG["cache"]
PROCESSES = CONFIG["processes"]
SSH = CONFIG["ssh"]
CONTRACT = CONFIG["contract"]
SWAP = CONFIG["swap"]



def ssh_basic_options(ssh_cfg=None):
    """SSH options without a ControlMaster, for one-shot multi-command scripts."""
    cfg = ssh_cfg if isinstance(ssh_cfg, dict) else (ssh_cfg or SSH)
    connect = cfg.get("connect_timeout", 6)
    alive = cfg.get("server_alive_interval", 5)
    return [
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={connect}",
        "-o", f"ServerAliveInterval={alive}",
    ]


def ssh_options(ssh_cfg=None, mux_name="miners"):
    """Shared SSH mux options, built from the config (`ssh.*`)."""
    cfg = ssh_cfg if isinstance(ssh_cfg, dict) else (ssh_cfg or SSH)
    configured = os.path.expanduser(str(cfg.get("control_dir") or ""))
    if configured:
        control_dir = configured
    else:
        control_dir = f"/run/user/{os.getuid()}"
        if not os.path.isdir(control_dir):
            control_dir = "/tmp"
    return [
        *ssh_basic_options(cfg),
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={control_dir}/ssh-{mux_name}-%C",
        "-o", f"ControlPersist={cfg.get('control_persist', 60)}",
    ]


# One master connection per host keeps parallel probe sessions from tripping
# sshd's MaxStartups limit. Legacy Windows scripts use SSH_BASIC_OPTIONS.
SSH_BASIC_OPTIONS = ssh_basic_options()
SSH_OPTIONS = ssh_options()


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
