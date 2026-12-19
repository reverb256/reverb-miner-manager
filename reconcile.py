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

from fleet import AI_WORKLOADS, CONTRACT, FLEET, GPU_FLEET, K8S, STATE_MACHINES  # noqa: E402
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


def _read_text(path: Path) -> str | None:
    try:
        return path.expanduser().read_text(encoding="utf-8")
    except OSError:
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
        field = re.match(
            r'^      (node|miner|instance|member|resident|residentNamespace|renderer|rendererNamespace):\s*"?([^"#]+?)"?\s*(?:#.*)?$',
            line,
        )
        if field:
            gpus[-1][field.group(1)] = field.group(2).strip().strip('"')
    return gpus


def _inventory_app_namespace(inventory_dir: Path, name: str) -> str | None:
    """Destination namespace of one FleetApplication inventory file."""
    text = _read_text(inventory_dir / f"{name}.yaml")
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


def contract_drift(contract_cfg: dict | None = None) -> tuple[dict, int]:
    """Compare the broker registry and inventory namespaces from local files.

    Read-only. Missing config or files returns UNKNOWN (exit 2), never a pass.
    """
    contract = contract_cfg if isinstance(contract_cfg, dict) else (
        CONTRACT if isinstance(CONTRACT, dict) else {}
    )
    inventory_raw = str(contract.get("inventory_dir") or "").strip()
    broker_raw = str(contract.get("broker_values") or "").strip()
    if not inventory_raw or not broker_raw:
        return {
            "ok": False,
            "unknown": True,
            "drift": [],
            "error": "contract.inventory_dir and contract.broker_values must be set",
        }, 2
    inventory = Path(inventory_raw).expanduser()
    broker_values = Path(broker_raw).expanduser()
    if not inventory.is_dir():
        return {
            "ok": False,
            "unknown": True,
            "drift": [],
            "error": f"contract inventory directory not found: {inventory}",
        }, 2
    values_text = _read_text(broker_values)
    if values_text is None:
        return {
            "ok": False,
            "unknown": True,
            "drift": [],
            "error": f"contract broker values file not found: {broker_values}",
        }, 2
    brokers = _broker_gpus(values_text)
    if not brokers:
        return {
            "ok": False,
            "unknown": True,
            "drift": [],
            "error": "no pauseScheduler.gpus[] in broker values file",
        }, 2
    default_ns = str(
        contract.get("default_namespace") or K8S.get("namespace") or ""
    ).strip()
    if not default_ns:
        return {
            "ok": False,
            "unknown": True,
            "drift": [],
            "error": "contract.default_namespace or k8s.namespace must be set",
        }, 2

    plugin = {}
    for host, spec in FLEET.items():
        for miner in spec.get("miners") or []:
            k8s = miner.get("k8s") or {}
            deploy = k8s.get("deploy")
            if deploy:
                plugin[deploy] = {"host": host, "port": miner.get("port")}

    drift: list[str] = []
    for gpu in brokers:
        deploy = gpu.get("miner")
        if not deploy:
            continue
        row = plugin.get(deploy)
        if not row:
            drift.append(f"broker {gpu.get('id', '?')}: miner {deploy!r} absent from plugin fleet")
            continue
        if gpu.get("node") != row["host"]:
            drift.append(
                f"broker {gpu.get('id', '?')}: node {gpu.get('node')!r} "
                f"!= plugin host {row['host']!r}"
            )
        instance = str(gpu.get("instance") or "")
        instance_port = instance.rsplit(":", 1)[-1]
        if instance_port != str(row["port"]):
            drift.append(
                f"broker {gpu.get('id', '?')}: instance port {instance_port!r} "
                f"!= plugin {row['port']}"
            )
    for deploy in sorted(set(plugin) - {gpu.get("miner") for gpu in brokers}):
        drift.append(f"plugin fleet: {deploy} absent from broker registry")

    for gpu in brokers:
        for field, ns_field in (("resident", "residentNamespace"),
                                ("renderer", "rendererNamespace")):
            app = gpu.get(field)
            if not app:
                continue
            app_ns = _inventory_app_namespace(inventory, app)
            if not app_ns:
                continue
            declared_ns = gpu.get(ns_field) or default_ns
            if app_ns != declared_ns:
                drift.append(
                    f"broker {gpu.get('id', '?')}: {field} {app!r} declared namespace "
                    f"{declared_ns!r} != inventory app namespace {app_ns!r}"
                )

    result = {
        "ok": not drift,
        "unknown": False,
        "drift": drift,
        "brokerGpus": len(brokers),
        "inventoryDir": str(inventory),
        "brokerValues": str(broker_values),
    }
    return result, 0 if result["ok"] else 1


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
    parser.add_argument("--contract", action="store_true",
                        help="check the configured broker contract and inventory namespaces")
    args = parser.parse_args()

    if args.contract:
        result, code = contract_drift()
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        elif result.get("unknown"):
            print(f"reconcile: UNKNOWN — {result.get('error', 'contract unavailable')}")
        elif result["ok"]:
            print(f"reconcile: contract clean ({result['brokerGpus']} broker GPUs)")
        else:
            for item in result.get("drift") or []:
                print(f"reconcile: contract drift: {item}")
        return code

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
