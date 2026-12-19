#!/usr/bin/env python3
"""Read-only reconciliation of the configured registry against live k3s.

Compares the AI workloads in the user config against Deployments in the
configured namespaces and checks static probe/registry consistency. It never
mutates the cluster or any file.

Exit codes: 0 = clean, 1 = drift, 2 = live API unavailable (unknown).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import AI_WORKLOADS, FLEET, GPU_FLEET, K8S, STATE_MACHINES  # noqa: E402
from poll import query_k8s_deploy_state  # noqa: E402
import state as state_mod  # noqa: E402


def _ai_regex():
    pattern = K8S.get("ai_workload_regex") or K8S.get("workload_name_regex") \
        or r"^(?!)$"
    try:
        return re.compile(str(pattern))
    except re.error:
        return re.compile(r"^(?!)$")


def static_drift() -> list[str]:
    items: list[str] = []
    seen_deploys: dict[str, str] = {}
    for wid, entry in AI_WORKLOADS.items():
        deploy = entry.get("deploy") or wid
        if deploy in seen_deploys:
            items.append(f"workloads {seen_deploys[deploy]} and {wid} both use deploy {deploy!r}")
        seen_deploys[deploy] = wid
        probe = entry.get("probe")
        if isinstance(probe, dict):
            host = probe.get("host")
            name = probe.get("name")
            if host and name and host in GPU_FLEET:
                probes = GPU_FLEET[host].get("workloads") or []
                if not any(p.get("name") == name for p in probes):
                    items.append(f"workload {wid} references missing GPU probe {host}:{name}")
    for host, spec in GPU_FLEET.items():
        names = set()
        for probe in spec.get("workloads") or []:
            name = str(probe.get("name") or "")
            if not name:
                items.append(f"probe on {host} is missing a name")
                continue
            key = (probe.get("kind"), name)
            if key in names:
                items.append(f"duplicate probe {name!r} on {host}")
            names.add(key)
    return sorted(items)


def reconcile() -> dict:
    live = query_k8s_deploy_state()
    drift = static_drift()
    pattern = _ai_regex()
    miner_deploys = {
        (miner.get("k8s") or {}).get("deploy")
        for host in FLEET.values()
        for miner in host.get("miners") or []
        if (miner.get("k8s") or {}).get("deploy")
    }
    result = {
        "ok": False,
        "live": bool(live),
        "registryRows": len(AI_WORKLOADS),
        "liveDeployments": len(live),
        "gpuDeployments": len([
            name for name in live
            if pattern.match(name) and name not in miner_deploys
        ]),
        "registryMissingLive": [],
        "gpuUnregistered": [],
        "retiredProbes": drift,
        "state": "unknown",
    }
    if not live:
        result["error"] = (
            "kubectl could not read the configured namespaces; live state is unknown"
        )
        result["state"] = state_mod.observe(STATE_MACHINES, "reconcile", {
            "unavailable": True, "default": True,
        })
        return result
    registered = {entry.get("deploy", wid) for wid, entry in AI_WORKLOADS.items()}
    result["registryMissingLive"] = sorted(registered - set(live))
    result["gpuUnregistered"] = sorted(
        name for name in live
        if pattern.match(name) and name not in registered and name not in miner_deploys
    )
    result["ok"] = not (
        result["registryMissingLive"]
        or result["gpuUnregistered"]
        or result["retiredProbes"]
    )
    result["state"] = state_mod.observe(STATE_MACHINES, "reconcile", {
        "drifted": not result["ok"],
        "clean": result["ok"],
        "default": True,
    })
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="path to the JSON config file")
    parser.add_argument("--json", action="store_true", help="emit full JSON result")
    args = parser.parse_args()

    result = reconcile()
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        if not result["live"]:
            print(f"reconcile: UNKNOWN — {result.get('error', 'live API unavailable')}")
        elif result["ok"]:
            print(
                f"reconcile: clean ({result['registryRows']} workloads, "
                f"{result['liveDeployments']} live deployments)"
            )
        else:
            for key in ("registryMissingLive", "gpuUnregistered", "retiredProbes"):
                for item in result.get(key) or []:
                    print(f"reconcile: {key}: {item}")

    if not result["live"]:
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
