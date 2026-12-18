#!/usr/bin/env python3
"""Read-only reconciliation of the plugin registry against live k3s.

The panel's fleet data is hand-maintained (`fleet.py`). A GPU Deployment can
be added in mining-k8s and stay invisible to the panel until somebody notices;
a registry row can outlive its Deployment and leave a dead control button.
This check makes that drift a gate instead of a surprise.

It NEVER writes: no scale, no rollout, no kubectl mutation, no file changes.
The live read reuses poll.query_k8s_deploy_state() (reads `mining` and
`inference` namespaces), so the gate and the panel see the same protocol answer.

Exit codes: 0 = clean, 1 = drift, 2 = live API unavailable (unknown).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import AI_WORKLOADS, FLEET, GPU_FLEET  # noqa: E402
from poll import query_k8s_deploy_state  # noqa: E402

# k3s Deployments that belong in AI_WORKLOADS. Miners (`peakminer-*`) are a
# separate registry (FLEET) and are deliberately excluded here; gpu.py's
# wider pod regex includes them because the GPU view shows pods, not controls.
AI_WORKLOAD = re.compile(r"^(llama-|llmster|comfyui-|yue2-|hyperqwen-|strata-)")
# Retired local clients: PAIR aggregator, LM Studio and the llmster pod.
# Fleetrouter replaced them (issue #18); a probe for them is dead weight.
RETIRED_PROBE = re.compile(r"pair|lm ?studio|llmster", re.I)


def static_drift() -> list[str]:
    items = []
    for host, spec in GPU_FLEET.items():
        for probe in spec.get("workloads", []):
            name = probe.get("name", "")
            if RETIRED_PROBE.search(name) or probe.get("type") == "lmstudio":
                items.append(f"probe {host}:{probe.get('port')} {name!r} is retired")
    return sorted(items)


def reconcile() -> dict:
    live = query_k8s_deploy_state()
    drift = static_drift()
    result = {
        "ok": False,
        "live": bool(live),
        "registryRows": len(AI_WORKLOADS),
        "liveDeployments": len(live),
        "gpuDeployments": len([n for n in live if AI_WORKLOAD.match(n)]),
        "registryMissingLive": [],
        "gpuUnregistered": [],
        "retiredProbes": drift,
    }
    if not live:
        result["error"] = "kubectl could not read mining/inference deploy state; live state is unknown"
        return result
    registered = {entry["deploy"] for entry in AI_WORKLOADS.values()}
    result["registryMissingLive"] = sorted(registered - set(live))
    result["gpuUnregistered"] = sorted(
        name for name in live
        if AI_WORKLOAD.match(name) and name not in registered
    )
    result["ok"] = not (
        result["registryMissingLive"]
        or result["gpuUnregistered"]
        or result["retiredProbes"]
    )
    return result


# --- cross-repo contract -----------------------------------------------------
# The hourly workstation automation runs this with --contract. It compares the
# plugin registry to the freshest LOCAL clones of the two repos that own the
# cluster side. No API token, no network, no cluster write: if a clone is
# missing the answer is UNKNOWN (exit 2), never a pass.
CLUSTER_ROOTS = (
    Path(os.environ.get("MINERS_CLUSTER_ROOT", str(Path.home() / "Work"))),
)


def _find_repo(root: Path, name: str) -> Path | None:
    direct = root / name
    if (direct / ".git").exists():
        return direct
    matches = [
        p for p in root.iterdir() if p.is_dir() and p.name.startswith(name)
        and (p / ".git").exists()
    ]
    if not matches:
        return None
    # Directory mtime lies: an old clone touched by a grep wins it. Use the
    # freshest checked-out commit instead.
    def head_time(path: Path) -> int:
        try:
            return int(subprocess.check_output(
                ["git", "-C", str(path), "log", "-1", "--format=%ct"],
                text=True, stderr=subprocess.DEVNULL,
            ).strip())
        except (OSError, subprocess.CalledProcessError, ValueError):
            return 0
    return max(matches, key=head_time)


def _git_show(repo: Path, relpath: str, ref: str = "origin/main") -> str | None:
    """Read a file at a PINNED ref, never the arbitrary checked-out worktree.

    Local clones are routinely parked on feature branches (grep drift, an
    in-progress PR). Reading their working tree made --contract report drift
    that the merged repos do not have, and could hide real drift behind a
    stale branch. `origin/main` is the deployed truth; `main` is the fallback
    for a clone with no remote ref. Missing file/ref returns None so the
    caller can say UNKNOWN instead of silently passing.
    """
    for candidate in (ref, "main"):
        try:
            return subprocess.check_output(
                ["git", "-C", str(repo), "show", f"{candidate}:{relpath}"],
                text=True, stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.CalledProcessError):
            continue
    return None


def _broker_gpus(values_text: str) -> list[dict]:
    """Read pauseScheduler.gpus[] from values.yaml without a YAML dependency."""
    gpus = []
    in_gpus = False
    for line in values_text.splitlines():
        if re.match(r"^  gpus:\s*$", line):
            in_gpus = True
            continue
        if in_gpus and re.match(r"^  \S", line):
            break
        if not in_gpus:
            continue
        item = re.match(r"^    - id:\s*(\S+)", line)
        if item:
            gpus.append({"id": item.group(1)})
            continue
        if not gpus:
            continue
        field = re.match(r'^      (node|miner|instance|member|resident|residentNamespace|renderer|rendererNamespace):\s*"?([^"#]+?)"?\s*(?:#.*)?$', line)
        if field:
            gpus[-1][field.group(1)] = field.group(2).strip().strip('"')
    return gpus


def _inventory_app_namespace(homelab: Path, name: str) -> str | None:
    """Destination namespace of a FleetApplication from homelab-ops."""
    text = _git_show(homelab, f"fleet-gitops/inventory/apps/{name}.yaml")
    if text is None:
        return None
    for section in ("workload_ref", "destination"):
        block = re.search(rf"^  {section}:\s*$\n((?:    .*\n)+)", text, re.M)
        if not block:
            continue
        ns = re.search(r"^    namespace:\s*[\"']?([^\s\"'#]+)", block.group(1), re.M)
        if ns:
            return ns.group(1)
    return None


def contract_drift() -> tuple[dict, int]:
    """Plugin registry ↔ mining-k8s/homelab-ops git sources. Read-only."""
    root = CLUSTER_ROOTS[0]
    mining = _find_repo(root, "mining-k8s")
    homelab = _find_repo(root, "homelab-ops")
    if not mining or not homelab:
        missing = [n for n, p in (("mining-k8s", mining), ("homelab-ops", homelab)) if not p]
        return {"ok": False, "unknown": True, "missingRepos": missing}, 2

    values = _git_show(mining, "helm/charts/gpu-scheduling/values.yaml")
    if values is None:
        return {"ok": False, "unknown": True,
                "error": "mining-k8s origin/main has no gpu-scheduling values.yaml"}, 2
    brokers = _broker_gpus(values)
    if not brokers:
        return {"ok": False, "unknown": True, "error": "no pauseScheduler.gpus[] in values.yaml"}, 2

    plugin = {}
    for host, spec in FLEET.items():
        for miner in spec.get("miners") or []:
            k8s = miner.get("k8s")
            if k8s:
                plugin[k8s["deploy"]] = {"host": host, "port": miner["port"]}

    drift = []
    for gpu in brokers:
        deploy = gpu.get("miner")
        if not deploy:
            continue
        row = plugin.get(deploy)
        if not row:
            drift.append(f"broker {gpu['id']}: miner {deploy!r} absent from plugin FLEET")
            continue
        if gpu.get("node") != row["host"]:
            drift.append(f"broker {gpu['id']}: node {gpu.get('node')!r} != plugin host {row['host']!r}")
        instance_port = (gpu.get("instance") or "").split(":")[-1]
        if instance_port != str(row["port"]):
            drift.append(f"broker {gpu['id']}: instance port {instance_port!r} != plugin {row['port']}")
    for deploy in sorted(set(plugin) - {g.get("miner") for g in brokers}):
        drift.append(f"plugin FLEET: {deploy} absent from broker registry")

    # A resident/renderer Deployment moving to another namespace is invisible
    # to the miner registry check, but the broker reads both in the namespace
    # it declares. comfyui-zephyr moved to `inference` while values.yaml had no
    # rendererNamespace, so every panel POST /start deferred with `renderer
    # queue unknown` (2026-12-18). Compare against the homelab-ops inventory.
    for gpu in brokers:
        for field, ns_field in (("resident", "residentNamespace"),
                                ("renderer", "rendererNamespace")):
            app = gpu.get(field)
            if not app:
                continue
            app_ns = _inventory_app_namespace(homelab, app)
            if not app_ns:
                continue
            declared_ns = gpu.get(ns_field) or "mining"
            if app_ns != declared_ns:
                drift.append(
                    f"broker {gpu['id']}: {field} {app!r} declared namespace "
                    f"{declared_ns!r} != inventory app namespace {app_ns!r}"
                )

    stale_paths = [
        "inventory/services.yaml",
        "docs/SERVICE-CATALOG.md",
        "omarchy/zephyr/bin/gpu-slot",
    ]
    missing_stale = []
    for relpath in stale_paths:
        text = _git_show(homelab, relpath)
        if text is None:
            missing_stale.append(relpath)
            continue
        if re.search(r"llama-zephyr-3090-pq2", text):
            drift.append(f"{Path(relpath).name}: retired pq2 lane still active")
    if len(missing_stale) == len(stale_paths):
        return {"ok": False, "unknown": True,
                "error": "homelab-ops origin/main has none of the inventory paths"}, 2

    docs = _git_show(mining, "docs/MINER-PAUSE-SCHEDULER.md")
    if docs is None:
        return {"ok": False, "unknown": True,
                "error": "mining-k8s origin/main has no broker doc"}, 2
    # Only the placement ROW is authoritative. A loose `broker.*nexus` scan
    # matches legitimate proxy examples like /high/nexus-3060ti/v1/... and
    # cries wolf. Pin the check to the table row and the declared broker node.
    broker_row = re.search(r"^\|\s*`Deployment/miner-pause-broker`\s*\|([^|]*)\|", docs, re.M)
    values_broker_node = re.search(r"^  broker:\s*$", values, re.M)
    declared = ""
    if values_broker_node:
        tail = values[values_broker_node.end():]
        m = re.search(r"^    node:\s*(\S+)", tail, re.M)
        if m:
            declared = m.group(1).strip().strip('"')
    if broker_row and declared and not re.search(rf"\b{declared}\b", broker_row.group(1), re.I):
        drift.append(
            f"MINER-PAUSE-SCHEDULER.md: broker row says {broker_row.group(1).strip()!r}, "
            f"values.yaml pins node {declared!r}"
        )
    elif not broker_row:
        drift.append("MINER-PAUSE-SCHEDULER.md: missing broker placement row")

    return {
        "ok": not drift,
        "unknown": False,
        "miningRepo": str(mining),
        "homelabRepo": str(homelab),
        "ref": "origin/main",
        "brokerGpus": len(brokers),
        "pluginMiners": len(plugin),
        "drift": sorted(drift),
    }, 0 if not drift else 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit the full JSON report")
    ap.add_argument("--contract", action="store_true",
                    help="compare the registry to local mining-k8s/homelab-ops git sources")
    args = ap.parse_args()
    if args.contract:
        result, code = contract_drift()
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        elif result.get("unknown"):
            print("UNKNOWN:", result.get("error") or result.get("missingRepos"), file=sys.stderr)
        elif result["ok"]:
            print(f"ok ({result['brokerGpus']} broker GPUs, "
                  f"{result['pluginMiners']} panel miners, no drift)")
        else:
            for item in result["drift"]:
                print(f"DRIFT {item}", file=sys.stderr)
        return code
    result = reconcile()
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    elif result.get("error"):
        print("UNKNOWN:", result["error"], file=sys.stderr)
    elif result["ok"]:
        print(f"ok ({result['registryRows']} rows, "
              f"{result['gpuDeployments']} live GPU deployments, no drift)")
    else:
        for key in ("registryMissingLive", "gpuUnregistered", "retiredProbes"):
            for item in result[key]:
                print(f"DRIFT {key}: {item}", file=sys.stderr)
    return 0 if result["ok"] else (2 if not result["live"] else 1)


if __name__ == "__main__":
    raise SystemExit(main())
