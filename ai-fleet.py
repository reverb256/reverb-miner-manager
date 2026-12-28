#!/usr/bin/env python3
"""AI fleet collector for the Reverb Miner Manager plugin.

One JSON object on stdout, nothing else. Sources, in order of importance:

  router    ai-fleet-gateway /healthz, /v1/models, /metrics (Prometheus;
            /metrics only when a router token file is configured)
  k8s       the AI namespaces' pods and deployments
  gpus      nvidia-smi, locally and over ssh for the rest of the fleet
  models    on-disk model inventory (sizes only, no contents)

Every source degrades on its own: a dead router, a missing kubeconfig or an
unreachable host produces an entry with `ok: false` and an `error`, never an
exception that blanks the whole poll. Secrets are never read and never printed.

Overrides, all optional:
  $AI_FLEET_ROUTER_URL  router base URL override
  $AI_FLEET_CONFIG      JSON config path (default: the miner-manager config)
  $AI_FLEET_ROUTER_TOKEN_FILE  bearer token file override (config: routerTokenFile)
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HTTP_SECONDS = 4
SSH_SECONDS = 5
KUBECTL_SECONDS = 8

# No private defaults: every value comes from the config file. An absent
# section means an empty list, and each collector degrades on its own.
AI_FLEET_ENV = "AI_FLEET_CONFIG"
MINER_MANAGER_CONFIG_ENV = "REVERB_MINER_MANAGER_CONFIG"
MINER_MANAGER_CONFIG_PATH = "~/.config/reverb-miner-manager/config.json"

LABEL_RE = re.compile(r"\{([^}]*)\}")
LABEL_PAIR_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="([^"]*)"')


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _config():
    """Read the ai_fleet section of the miner-manager config.

    The GPU host list is reused from the fleet section: each host contributes
    {local, ssh}. Missing file means empty defaults, bad file is an error
    string the poll reports rather than a crash."""
    path = os.environ.get(AI_FLEET_ENV) or os.path.expanduser(
        os.environ.get(MINER_MANAGER_CONFIG_ENV) or MINER_MANAGER_CONFIG_PATH
    )
    if not os.path.exists(path):
        return {}, path, ""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return {}, path, "config is not a JSON object"
    except (OSError, ValueError) as exc:
        return {}, path, f"config unreadable: {exc}"

    section = data.get("ai_fleet") if isinstance(data.get("ai_fleet"), dict) else {}
    hosts = {}
    for name, spec in (data.get("fleet") or {}).items():
        if isinstance(spec, dict):
            hosts[name] = {"local": bool(spec.get("local")),
                           "ssh": str(spec.get("ssh") or name)}
    return {
        "routerUrls": [str(u).rstrip("/") for u in (section.get("routerUrls") or []) if str(u).strip()],
        "namespaces": [str(n) for n in (section.get("namespaces") or []) if str(n).strip()],
        "modelDirs": [str(d) for d in (section.get("modelDirs") or []) if str(d).strip()],
        "routerTokenFile": str(section.get("routerTokenFile") or "").strip(),
        "hosts": hosts,
    }, path, ""


def _router_token(config):
    """Read the optional router bearer token from env override or config file.

    Never printed; an absent/unreadable file returns empty so the collector
    degrades instead of failing. Without a token `/metrics` is skipped so the
    plugin does not spam 401s at the router's authenticated metrics endpoint.
    """
    path = os.environ.get("AI_FLEET_ROUTER_TOKEN_FILE") or (config or {}).get("routerTokenFile") or ""
    if not path:
        return ""
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _router_headers(token=""):
    headers = {"User-Agent": "reverb-miner-manager"}
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _get_json(url, timeout=HTTP_SECONDS, token=""):
    request = urllib.request.Request(url, headers=_router_headers(token))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(4 * 1024 * 1024)
    return json.loads(body.decode("utf-8", "replace"))


def _get_text(url, timeout=HTTP_SECONDS, token=""):
    request = urllib.request.Request(url, headers=_router_headers(token))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(4 * 1024 * 1024)
    return body.decode("utf-8", "replace")


def _run(argv, timeout):
    try:
        completed = subprocess.run(
            argv, capture_output=True, timeout=timeout, text=True, errors="replace"
        )
    except FileNotFoundError:
        return 127, "", f"{argv[0]}: command not found"
    except subprocess.TimeoutExpired:
        # One slow ssh/kubectl call must become a failed row, not an uncaught
        # exception that blanks the whole AI fleet payload.
        return 124, "", f"{argv[0]}: timeout after {timeout}s"
    return completed.returncode, completed.stdout, completed.stderr


# --------------------------------------------------------------------------
# router
# --------------------------------------------------------------------------


def parse_prometheus(text):
    """Prometheus text format -> {metric: [(labels, value), ...]}."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([A-Za-z_:][A-Za-z0-9_:]*)((?:\{[^}]*\})?)\s+(\S+)$", line)
        if not match:
            continue
        name, label_blob, raw_value = match.groups()
        labels = {}
        if label_blob:
            for key, value in LABEL_PAIR_RE.findall(label_blob[1:-1]):
                labels[key] = value
        try:
            value = float(raw_value)
        except ValueError:
            continue
        out.setdefault(name, []).append((labels, value))
    return out


def summarize_metrics(metrics):
    """The handful of router facts a pane actually shows."""
    summary = {
        "activeRequests": 0,
        "admissionActive": 0,
        "admissionWaiting": 0,
        "requestsTotal": 0,
        "byUpstream": {},
        "byEndpoint": {},
        "byStatus": {},
        "upstreamHealthy": {},
        "routingDecisions": {},
        "latency": {},
    }

    for labels, value in metrics.get("fleet_llm_router_active_requests", []):
        summary["activeRequests"] = int(value)

    for labels, value in metrics.get("fleet_llm_router_admission_active", []):
        summary["admissionActive"] = int(value)

    for labels, value in metrics.get("fleet_llm_router_admission_waiting", []):
        summary["admissionWaiting"] = int(value)

    wait_count = sum(value for _l, value in
                     metrics.get("fleet_llm_router_admission_wait_seconds_count", []))
    wait_sum = sum(value for _l, value in
                   metrics.get("fleet_llm_router_admission_wait_seconds_sum", []))
    if wait_count:
        summary["admissionWaitSecondsMean"] = round(wait_sum / wait_count, 3)

    for labels, value in metrics.get("fleet_llm_router_requests_total", []):
        upstream = labels.get("upstream") or "-"
        endpoint = labels.get("endpoint") or "-"
        status = labels.get("status") or "-"
        summary["requestsTotal"] += int(value)
        summary["byUpstream"][upstream] = summary["byUpstream"].get(upstream, 0) + int(value)
        summary["byEndpoint"][endpoint] = summary["byEndpoint"].get(endpoint, 0) + int(value)
        summary["byStatus"][status] = summary["byStatus"].get(status, 0) + int(value)

    for labels, value in metrics.get("fleet_llm_router_upstream_healthy", []):
        name = labels.get("upstream") or "-"
        summary["upstreamHealthy"][name] = bool(value >= 1)

    for labels, value in metrics.get("fleet_llm_router_routing_decisions_total", []):
        upstream = labels.get("selected_upstream") or "-"
        model = labels.get("model") or "-"
        key = f"{model} -> {upstream}"
        summary["routingDecisions"][key] = summary["routingDecisions"].get(key, 0) + int(value)

    # Latency: mean from sum/count, percentiles interpolated from the cumulative
    # histogram buckets. Bucket edges are the `le` label, in seconds.
    edges = []
    sums = {}
    counts = {}
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_bucket", []):
        le = labels.get("le")
        if le is None:
            continue
        if le == "+Inf":
            continue
        try:
            edges.append((float(le), value))
        except ValueError:
            continue
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_sum", []):
        key = (labels.get("endpoint") or "-", labels.get("method") or "-")
        sums[key] = value
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_count", []):
        key = (labels.get("endpoint") or "-", labels.get("method") or "-")
        counts[key] = value

    for key, total in sums.items():
        count = counts.get(key, 0)
        entry = {"meanSeconds": round(total / count, 3) if count else 0.0, "count": int(count)}
        # Percentiles are computed over the POST/chat bucket set only; the GET
        # "other" series has too few samples to be meaningful, so it is skipped.
        if key[1] == "POST":
            ordered = sorted(edges)
            for name, fraction in (("p50", 0.50), ("p95", 0.95)):
                target = count * fraction
                hit = None
                for edge, cumulative in ordered:
                    if cumulative >= target:
                        hit = edge
                        break
                entry[name + "Seconds"] = hit if hit is not None else 0.0
        summary["latency"]["%s %s" % key] = entry

    return summary


def collect_router(urls, token=""):
    tried = []
    for base in urls:
        base = base.rstrip("/")
        result = {"url": base, "ok": False, "error": "", "health": None,
                  "models": [], "metrics": {}}
        try:
            result["health"] = _get_json(base + "/healthz", token=token)
            result["ok"] = True
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            tried.append(f"{base}: {exc}")
            result["error"] = str(exc)
            continue
        try:
            listing = _get_json(base + "/v1/models", token=token)
            result["models"] = listing.get("data", []) if isinstance(listing, dict) else []
        except Exception as exc:  # models are nice-to-have
            result["modelsError"] = str(exc)
        if token:
            try:
                result["metrics"] = summarize_metrics(parse_prometheus(
                    _get_text(base + "/metrics", token=token)))
            except Exception as exc:
                result["metricsError"] = str(exc)
        else:
            result["metricsError"] = "no router token configured; /metrics skipped"
        return result
    return {"url": urls[0] if urls else "", "ok": False,
            "error": "; ".join(tried) or "no router url configured",
            "health": None, "models": [], "metrics": {}}


def lanes_from(router):
    """One row per model-serving router lane.

    The advertised model list mixes three kinds of entry: lane aliases
    (`qwen4`, `qwen4-auto`), per-lane ids (`qwen4-zephyr`), and the raw
    backend model id that duplicates a lane. Keying on the upstream collapses
    them, so a lane never appears twice and an alias never reads as unhealthy.

    Only upstreams named by a model entry are serving lanes. Discovery-only
    upstreams (the dynamic miner pool) are reported by discovery_from() and
    must not count as down lanes when idle.
    """
    metrics = router.get("metrics") if isinstance(router.get("metrics"), dict) else {}
    healthy = metrics.get("upstreamHealthy") or {}
    by_upstream = metrics.get("byUpstream") or {}
    decisions = metrics.get("routingDecisions") or {}

    lanes = {}

    def lane_for(name):
        return lanes.setdefault(name, {
            "name": name,
            "healthy": healthy.get(name),
            "requests": by_upstream.get(name, 0),
            "decisions": sum(value for key, value in decisions.items()
                             if key.endswith("-> " + name)),
            "models": [],
            "chain": [],
            "context": 0,
            "output": 0,
            "concurrency": 0,
            "capabilities": [],
            "vision": False,
            "tools": False,
            "prefillTokS": None,
            "decodeTokS": None,
            "minerCost": None,
        })

    for entry in router.get("models") or []:
        if not isinstance(entry, dict):
            continue
        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        model_id = entry.get("id") or ""
        upstream = meta.get("upstream") or ""
        lane = meta.get("lane") or ""
        chain = meta.get("qwen4_chain") or []
        key = lane or upstream
        if not key:
            continue  # bare alias with no upstream: nothing to report
        row = lane_for(key)
        row["models"].append(model_id)
        if chain and not row["chain"]:
            row["chain"] = chain
        for field, target in (("context", "context"), ("output", "output"),
                              ("concurrency", "concurrency")):
            value = meta.get(field) or entry.get("context_length" if field == "context" else
                                              "max_output_tokens" if field == "output" else 0)
            if value and not row[target]:
                row[target] = value
        caps = meta.get("capabilities") or []
        if caps and not row["capabilities"]:
            row["capabilities"] = caps
            row["vision"] = bool(meta.get("vision"))
            row["tools"] = bool(meta.get("tools"))
        for source, target in (("prefillTokS", "prefillTokS"),
                               ("decodeTokS", "decodeTokS"),
                               ("miner_cost", "minerCost")):
            if meta.get(source) is not None and row[target] is None:
                row[target] = meta.get(source)

    return sorted(lanes.values(), key=lambda row: row["name"])


def discovery_from(router, lanes):
    """Discovery-only upstreams tracked by the router health gauge.

    They carry no model metadata in /v1/models: they are the dynamic miner
    pool. Offline discovery cards are normal, so these rows are informational
    only and never drive lane alerts.
    """
    metrics = router.get("metrics") if isinstance(router.get("metrics"), dict) else {}
    healthy = metrics.get("upstreamHealthy") or {}
    by_upstream = metrics.get("byUpstream") or {}
    decisions = metrics.get("routingDecisions") or {}
    known = {row["name"] for row in lanes}
    rows = []
    for name in sorted(set(healthy) - known):
        rows.append({
            "name": name,
            "healthy": healthy.get(name),
            "requests": by_upstream.get(name, 0),
            "decisions": sum(value for key, value in decisions.items()
                             if key.endswith("-> " + name)),
        })
    return rows


# --------------------------------------------------------------------------
# kubernetes
# --------------------------------------------------------------------------


def collect_k8s(namespaces):
    result = {"ok": False, "error": "", "pods": [], "deployments": [], "nodes": []}
    if not namespaces:
        result["error"] = "no namespaces configured"
        return result
    try:
        code, stdout, stderr = _run(
            ["kubectl"] + sum((["-n", ns] for ns in namespaces), []) +
            ["get", "pods", "-o", "json"], KUBECTL_SECONDS)
        if code != 0:
            result["error"] = (stderr or stdout).strip()[:200]
            return result
        payload = json.loads(stdout)
        for item in payload.get("items", []):
            meta = item.get("metadata", {})
            status = item.get("status", {})
            conditions = {c.get("type"): c.get("status") for c in status.get("conditions", [])}
            containers = item.get("spec", {}).get("containers", [])
            result["pods"].append({
                "name": meta.get("name", ""),
                "namespace": meta.get("namespace", ""),
                "node": item.get("spec", {}).get("nodeName", ""),
                "phase": status.get("phase", ""),
                "ready": conditions.get("Ready") == "True",
                "restarts": sum(int(c.get("restartCount") or 0) for c in status.get("containerStatuses", []) or []),
                "image": containers[0].get("image", "") if containers else "",
                "startedAt": status.get("startTime", ""),
            })
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return result

    try:
        code, stdout, stderr = _run(
            ["kubectl"] + sum((["-n", ns] for ns in namespaces), []) +
            ["get", "deployments", "-o", "json"], KUBECTL_SECONDS)
        if code == 0:
            payload = json.loads(stdout)
            for item in payload.get("items", []):
                meta = item.get("metadata", {})
                status = item.get("status", {})
                spec = item.get("spec", {})
                containers = spec.get("template", {}).get("spec", {}).get("containers", [])
                result["deployments"].append({
                    "name": meta.get("name", ""),
                    "namespace": meta.get("namespace", ""),
                    "replicas": spec.get("replicas", 0),
                    "ready": status.get("readyReplicas") or 0,
                    "available": status.get("availableReplicas") or 0,
                    "image": containers[0].get("image", "") if containers else "",
                })
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
        pass  # deployments are secondary; pods already carry the state

    try:
        code, stdout, _ = _run(["kubectl", "get", "nodes", "-o", "json"], KUBECTL_SECONDS)
        if code == 0:
            for item in json.loads(stdout).get("items", []):
                conditions = {c.get("type"): c.get("status")
                              for c in item.get("status", {}).get("conditions", [])}
                result["nodes"].append({
                    "name": item.get("metadata", {}).get("name", ""),
                    "ready": conditions.get("Ready") == "True",
                    "roles": [label.split("/", 1)[1] for label
                              in (item.get("metadata", {}).get("labels", {}) or {})
                              if label.startswith("node-role.kubernetes.io/")],
                })
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass

    result["ok"] = True
    return result


# --------------------------------------------------------------------------
# GPUs
# --------------------------------------------------------------------------

NVIDIA_QUERY = ("index,name,utilization.gpu,memory.used,memory.total,"
                "temperature.gpu,power.draw")


def _local_gpu():
    code, stdout, stderr = _run(
        ["nvidia-smi", f"--query-gpu={NVIDIA_QUERY}", "--format=csv,noheader,nounits"],
        SSH_SECONDS)
    if code != 0:
        return {"ok": False, "error": (stderr or stdout).strip()[:160], "gpus": []}
    return {"ok": True, "error": "", "gpus": _parse_nvidia(stdout)}


def _remote_gpu(host):
    script = f"nvidia-smi --query-gpu={NVIDIA_QUERY} --format=csv,noheader,nounits"
    code, stdout, stderr = _run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
         "-o", "ServerAliveInterval=5", host, script], SSH_SECONDS)
    if code != 0:
        return {"host": host, "ok": False,
                "error": (stderr or stdout).strip()[:160], "gpus": []}
    return {"host": host, "ok": True, "error": "", "gpus": _parse_nvidia(stdout)}


def _parse_nvidia(text):
    gpus = []
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            continue

        def number(index):
            try:
                return float(parts[index])
            except (ValueError, IndexError):
                return 0.0

        gpus.append({
            "index": parts[0],
            "name": parts[1],
            "util": number(2),
            "memUsedMiB": number(3),
            "memTotalMiB": number(4),
            "tempC": number(5),
            "watts": number(6),
            "driver": parts[7] if len(parts) > 7 else "",
        })
    return gpus


def collect_gpus(hosts):
    """Local host first, then the rest in parallel. One bad host is one row."""
    rows = []
    local_name = None
    remote = []
    for host, spec in (hosts or {}).items():
        if spec.get("local"):
            local_name = host
            continue
        remote.append(host)

    if local_name:
        entry = _local_gpu()
        entry["host"] = local_name
        rows.append(entry)

    if remote:
        with ThreadPoolExecutor(max_workers=min(4, len(remote))) as pool:
            rows.extend(pool.map(_remote_gpu, remote))

    ok = any(row.get("ok") for row in rows)
    return {"ok": ok, "hosts": rows}


# --------------------------------------------------------------------------
# model inventory
# --------------------------------------------------------------------------


def collect_models(directories):
    result = {"ok": False, "error": "", "models": []}
    found = []
    for directory in directories or []:
        path = Path(os.path.expanduser(directory))
        if not path.is_dir():
            continue
        try:
            for child in sorted(path.iterdir()):
                if not child.is_dir():
                    continue
                total = 0
                files = 0
                try:
                    for entry in child.rglob("*"):
                        if entry.is_file():
                            files += 1
                            total += entry.stat().st_size
                except OSError:
                    continue
                found.append({"name": child.name, "path": str(child),
                              "bytes": total, "files": files})
        except OSError as exc:
            result["error"] = str(exc)[:160]
    result["models"] = found
    result["ok"] = True
    return result


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def collect_ai_fleet(config):
    """Collect one AI fleet snapshot from a config dict.

    config shape: {routerUrls, namespaces, modelDirs, hosts}. This is the
    single entry point used by both main() (standalone poll) and the MCP
    tool (in-process, config already loaded)."""
    router_urls = config.get("routerUrls") or (
        [os.environ["AI_FLEET_ROUTER_URL"].rstrip("/")]
        if os.environ.get("AI_FLEET_ROUTER_URL") else [])
    namespaces = config.get("namespaces") or []
    hosts = config.get("hosts") or {}
    model_dirs = config.get("modelDirs") or []

    router = collect_router(router_urls, _router_token(config))
    router_lanes = lanes_from(router)
    k8s = collect_k8s(namespaces)
    gpus = collect_gpus(hosts)
    models = collect_models(model_dirs)

    return {
        "initialized": True,
        "generatedAt": _now_ms(),
        "router": router,
        "lanes": router_lanes,
        "discoveryLanes": discovery_from(router, router_lanes),
        "k8s": k8s,
        "gpus": gpus,
        "models": models,
    }


def main():
    config, config_path, config_error = _config()
    payload = collect_ai_fleet(config)
    payload["configPath"] = config_path
    payload["configError"] = config_error
    sys.stdout.write(json.dumps(payload, separators=(",", ":")))
    sys.stdout.write("\n")
    return 0


def _now_ms():
    return int(time.time() * 1000)


if __name__ == "__main__":
    sys.exit(main())