#!/usr/bin/env python3
"""Read-only reconciliation of the plugin registry against live k3s.

The panel's fleet data is hand-maintained (`fleet.py`). A GPU Deployment can
be added in mining-k8s and stay invisible to the panel until somebody notices;
a registry row can outlive its Deployment and leave a dead control button.
This check makes that drift a gate instead of a surprise.

It NEVER writes: no scale, no rollout, no kubectl mutation, no file changes.
The live read reuses poll.query_k8s_deploy_state() (one `kubectl get deploy`
in ns `mining`), so the gate and the panel see the same protocol answer.

Exit codes: 0 = clean, 1 = drift, 2 = live API unavailable (unknown).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import AI_WORKLOADS, GPU_FLEET  # noqa: E402
from poll import query_k8s_deploy_state  # noqa: E402

# k3s Deployments that belong in AI_WORKLOADS. Miners (`peakminer-*`) are a
# separate registry (FLEET) and are deliberately excluded here; gpu.py's
# wider pod regex includes them because the GPU view shows pods, not controls.
AI_WORKLOAD = re.compile(r"^(llama-|llmster|comfyui-|yue2-)")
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
        result["error"] = "kubectl could not read ns mining; live state is unknown"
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="emit the full JSON report")
    args = ap.parse_args()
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
