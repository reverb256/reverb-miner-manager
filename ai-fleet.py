#!/usr/bin/env python3
"""AI fleet collector for the Reverb Miner Manager plugin.

One JSON object on stdout, nothing else. Sources, in order of importance:

  router    ai-fleet-gateway /healthz, /v1/models, /metrics, /inspect
            (/metrics and /inspect only when a router token file is configured;
            /inspect is reduced to request metadata — prompt previews are dropped)
  inference live decode/prefill tok/s, TTFT percentiles, queue and per-client
            totals derived from the gateway counters with a small rolling
            history file so rates work without a separate metrics backend
  vm        VictoriaMetrics (telemetry.query_url) 5m gateway rates, TTFT,
            request/error rates and per-upstream samples; optional, degrades
            to ok:false when no query_url is configured
  engines   direct inference-engine /metrics JSON (Tundra or compatible) per
            configured endpoint: slots, queue, prefill/decode rates, totals,
            cache, hardware and bounded history/recent requests
  lanes     normalized inference-lane rows (kind/available/state/activity)
            assembled from health chains, /roster, /v1/models, /metrics,
            /inspect and VM series; unknown upstreams become rows at runtime
  k8s       the AI namespaces' pods and deployments, plus the IP-to-origin
            index (pod, node, configured host) for recent inference requests
  gpus      nvidia-smi, locally and over ssh for the rest of the fleet
  models    on-disk model inventory (sizes only, no contents)

Every source degrades on its own: a dead router, a missing kubeconfig or an
unreachable host produces an entry with `ok: false` and an `error`, never an
exception that blanks the whole poll. The router bearer token is never printed,
and request prompt/body previews are never emitted.

Overrides, all optional:
  $AI_FLEET_ROUTER_URL  router base URL override
  $AI_FLEET_CONFIG      JSON config path (default: the miner-manager config)
  $AI_FLEET_ROUTER_TOKEN_FILE  operator bearer token file override (config: routerTokenFile)
  $AI_FLEET_CLIENT_TOKEN_FILE  client bearer token file override (config: clientTokenFile)
"""
from __future__ import annotations

import json
import math
import os
import re
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HTTP_SECONDS = 4
SSH_SECONDS = 5
KUBECTL_SECONDS = 8

# Rolling inference history. Snapshots of the gateway's cumulative counters
# let the collector compute rates from wall-clock deltas; the file is local to
# the desktop and never stores prompts, tokens, or response content.
HISTORY_ENV = "AI_FLEET_HISTORY_FILE"
HISTORY_MAX_AGE_SECONDS = 1200
# 2 s live ticks plus the 30 s full poll produce ~0.5 snapshots/s; 600 points
# keeps the full 20-minute window the rolling-rate windows can look back over.
HISTORY_MAX_POINTS = 600
# Shared cache TTLs: the live tier is tiny and read every 2-5 s by each bar
# instance; the full poll runs every 30 s. Both coalesce duplicate instances.
LIVE_CACHE_TTL_SECONDS = 1.5
FULL_CACHE_TTL_SECONDS = 15.0
SIBLING_WAIT_SECONDS = 3.0
NOW_WINDOW_SECONDS = 45
NOW_MIN_BASELINE_AGE = 15
NOW_MAX_BASELINE_AGE = 180
SMOOTH_WINDOW_SECONDS = 300
SMOOTH_MIN_BASELINE_AGE = 60
SMOOTH_MAX_BASELINE_AGE = 900
TTFT_WINDOW_SECONDS = 300
TTFT_MIN_BASELINE_AGE = 20
TTFT_MAX_BASELINE_AGE = 900

# VictoriaMetrics gateway telemetry (uses the configured telemetry.query_url).
VM_WINDOW_SECONDS = 300
VM_WINDOW_LABEL = "5m"
VM_QUERY_TIMEOUT = 4.0

# Direct engine metrics bounds: payloads are summarized and lists are capped so
# a busy engine cannot grow the poll response without limit.
ENGINE_MAX_SLOTS = 64
ENGINE_MAX_RECENT = 8
ENGINE_MAX_HISTORY = 60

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
    {local, ip, ssh}. Missing file means empty defaults, bad file is an error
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
    telemetry = data.get("telemetry") if isinstance(data.get("telemetry"), dict) else {}
    hosts = {}
    for name, spec in (data.get("fleet") or {}).items():
        if isinstance(spec, dict):
            hosts[name] = {"local": bool(spec.get("local")),
                           "ip": str(spec.get("ip") or "").strip(),
                           "ssh": str(spec.get("ssh") or name)}
    return {
        "routerUrls": [str(u).rstrip("/") for u in (section.get("routerUrls") or []) if str(u).strip()],
        "namespaces": [str(n) for n in (section.get("namespaces") or []) if str(n).strip()],
        "modelDirs": [str(d) for d in (section.get("modelDirs") or []) if str(d).strip()],
        "routerTokenFile": str(section.get("routerTokenFile") or "").strip(),
        "clientTokenFile": str(section.get("clientTokenFile") or "").strip(),
        "engineMetrics": [
            {
                "name": str(item.get("name") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "tokenFile": str(item.get("tokenFile") or "").strip(),
                "lane": str(item.get("lane") or "").strip(),
                "host": str(item.get("host") or "").strip(),
            }
            for item in (section.get("engineMetrics") or [])
            if isinstance(item, dict)
        ],
        "sourceNamespaces": [str(n) for n in (section.get("sourceNamespaces") or []) if str(n).strip()],
        "cacheDir": str((data.get("paths") or {}).get("cache_dir") or "").strip(),
        "telemetry": {
            "queryUrl": str(telemetry.get("query_url") or "").strip(),
            "freshSeconds": float(telemetry.get("fresh_seconds") or 0),
            "verifyTls": bool(telemetry.get("verify_tls")),
        },
        "hosts": hosts,
    }, path, ""


def _router_token(config):
    """Read the optional router bearer token from env override or config file.

    Never printed; an absent/unreadable file returns empty so the collector
    degrades instead of failing. Without a token `/metrics` and `/inspect` are
    skipped so the plugin does not spam 401s at the router's authenticated
    endpoints.
    """
    path = os.environ.get("AI_FLEET_ROUTER_TOKEN_FILE") or (config or {}).get("routerTokenFile") or ""
    if not path:
        return ""
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _client_token(config):
    """Read the client token used for router /v1/models requests.

    Separate from the operator token: the router requires a client token for
    data routes and an operator token for /metrics and /inspect.
    """
    path = os.environ.get("AI_FLEET_CLIENT_TOKEN_FILE") or (config or {}).get("clientTokenFile") or ""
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
        "byUpstreamErrors": {},
        "byEndpoint": {},
        "byStatus": {},
        "upstreamHealthy": {},
        "routingDecisions": {},
        "latency": {},
        "safeguards": {"flagged": 0, "notFlagged": 0, "other": 0, "total": 0},
        "moderation": {"flagged": 0, "total": 0, "byCategory": {}},
        "admissionGrants": 0,
        "admissionWaitByPriority": {},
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
    summary["admissionGrants"] = int(round(sum(
        value for _l, value in metrics.get("fleet_llm_router_admission_grants_total", []))))

    # Safeguard verdicts and gateway-edge moderation flags. Both families are
    # absent when their router mode is off, so zero counts mean "no sample",
    # not "checked and clean".
    safeguards = summary["safeguards"]
    for labels, value in metrics.get("fleet_llm_router_safeguards_total", []):
        outcome = str(labels.get("outcome") or "").lower()
        count = int(round(value))
        if outcome == "flagged":
            safeguards["flagged"] += count
        elif outcome == "not_flagged":
            safeguards["notFlagged"] += count
        else:
            safeguards["other"] += count
        safeguards["total"] += count
    moderation = summary["moderation"]
    for labels, value in metrics.get("fleet_llm_router_moderation_total", []):
        category = str(labels.get("category") or "-")
        count = int(round(value))
        moderation["total"] += count
        if str(labels.get("outcome") or "flagged").lower() == "flagged":
            moderation["flagged"] += count
            moderation["byCategory"][category] = moderation["byCategory"].get(category, 0) + count

    for labels, value in metrics.get("fleet_llm_router_requests_total", []):
        upstream = labels.get("upstream") or "-"
        endpoint = labels.get("endpoint") or "-"
        status = labels.get("status") or "-"
        count = int(value)
        summary["requestsTotal"] += count
        summary["byUpstream"][upstream] = summary["byUpstream"].get(upstream, 0) + count
        summary["byEndpoint"][endpoint] = summary["byEndpoint"].get(endpoint, 0) + count
        summary["byStatus"][status] = summary["byStatus"].get(status, 0) + count
        try:
            if status not in ("", "-") and int(status) >= 400:
                summary["byUpstreamErrors"][upstream] = (
                    summary["byUpstreamErrors"].get(upstream, 0) + count)
        except ValueError:
            pass

    for labels, value in metrics.get("fleet_llm_router_upstream_healthy", []):
        name = labels.get("upstream") or "-"
        summary["upstreamHealthy"][name] = bool(value >= 1)

    for labels, value in metrics.get("fleet_llm_router_routing_decisions_total", []):
        upstream = labels.get("selected_upstream") or "-"
        model = labels.get("model") or "-"
        key = f"{model} -> {upstream}"
        summary["routingDecisions"][key] = summary["routingDecisions"].get(key, 0) + int(value)

    # Latency: mean from sum/count, percentiles interpolated from each
    # endpoint+method's own cumulative histogram buckets. Buckets MUST stay
    # grouped by (endpoint, method): pooling them mixes fast endpoints into
    # slow ones and reports the wrong p50/p95 for every row.
    latency_buckets = {}
    sums = {}
    counts = {}
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_bucket", []):
        le = labels.get("le")
        if le is None or le == "+Inf":
            continue
        try:
            edge = float(le)
        except ValueError:
            continue
        key = (labels.get("endpoint") or "-", labels.get("method") or "-")
        bucket_map = latency_buckets.setdefault(key, {})
        bucket_map[edge] = bucket_map.get(edge, 0.0) + float(value)
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_sum", []):
        key = (labels.get("endpoint") or "-", labels.get("method") or "-")
        sums[key] = sums.get(key, 0.0) + float(value)
    for labels, value in metrics.get("fleet_llm_router_request_duration_seconds_count", []):
        key = (labels.get("endpoint") or "-", labels.get("method") or "-")
        counts[key] = counts.get(key, 0.0) + float(value)

    for key, total in sums.items():
        count = counts.get(key, 0)
        stats = _hist_stats(latency_buckets.get(key, {}), total, count)
        entry = {"meanSeconds": round(total / count, 3) if count else 0.0,
                 "count": int(count),
                 "p50Seconds": stats["p50Seconds"] if stats["p50Seconds"] is not None else 0.0,
                 "p95Seconds": stats["p95Seconds"] if stats["p95Seconds"] is not None else 0.0}
        summary["latency"]["%s %s" % key] = entry

    # Token, TTFT, streaming and queue-wait telemetry. Everything here comes
    # from the router's own Prometheus families; no prompt or response content
    # is ever read.
    tokens = {"input": 0, "output": 0, "generated": 0, "byClient": {}}

    def client_bucket(client):
        return tokens["byClient"].setdefault(client, {
            "tokensIn": 0, "tokensOut": 0, "generated": 0,
            "requests": 0, "errors": 0, "models": [],
        })

    for labels, value in metrics.get("fleet_llm_router_tokens_total", []):
        client = str(labels.get("client") or "-")
        entry = client_bucket(client)
        model = str(labels.get("model") or "")
        if model and model not in entry["models"]:
            entry["models"].append(model)
        direction = str(labels.get("direction") or "")
        if direction == "input":
            tokens["input"] += value
            entry["tokensIn"] += value
        elif direction == "output":
            tokens["output"] += value
            entry["tokensOut"] += value

    for labels, value in metrics.get("fleet_llm_router_generated_tokens_total", []):
        client = str(labels.get("client") or "-")
        entry = client_bucket(client)
        model = str(labels.get("model") or "")
        if model and model not in entry["models"]:
            entry["models"].append(model)
        tokens["generated"] += value
        entry["generated"] += value

    for labels, value in metrics.get("fleet_llm_router_requests_total", []):
        client = str(labels.get("client") or "-")
        entry = client_bucket(client)
        count = int(round(value))
        entry["requests"] += count
        status = str(labels.get("status") or "")
        try:
            if int(status) >= 400:
                entry["errors"] += count
        except ValueError:
            pass

    for entry in tokens["byClient"].values():
        entry["models"] = sorted(entry["models"])
        for key in ("tokensIn", "tokensOut", "generated"):
            entry[key] = int(round(entry[key]))
    for key in ("input", "output", "generated"):
        tokens[key] = int(round(tokens[key]))
    summary["tokens"] = tokens

    ttft_buckets, ttft_sums, ttft_counts = _hist_buckets_from_series(
        metrics, "fleet_llm_router_time_to_first_token_seconds", by_client=True)
    ttft_by_client = {}
    overall_ttft_buckets = {}
    for client, bucket_map in ttft_buckets.items():
        for edge, count in bucket_map.items():
            overall_ttft_buckets[edge] = overall_ttft_buckets.get(edge, 0.0) + count
        ttft_by_client[client] = _hist_stats(
            bucket_map, ttft_sums.get(client, 0.0), ttft_counts.get(client, 0.0))
    ttft = _hist_stats(overall_ttft_buckets, sum(ttft_sums.values()),
                       sum(ttft_counts.values()))
    ttft["byClient"] = ttft_by_client
    summary["ttft"] = ttft

    stream_buckets, stream_sums, stream_counts = _hist_buckets_from_series(
        metrics, "fleet_llm_router_stream_seconds", by_client=False)
    stream_count = sum(stream_counts.values())
    stream_sum = sum(stream_sums.values())
    summary["stream"] = {
        "count": int(round(stream_count)),
        "sumSeconds": round(stream_sum, 3),
        "meanSeconds": round(stream_sum / stream_count, 3) if stream_count > 0 else None,
    }
    generated_total = tokens["generated"]
    summary["lifetimeTokS"] = (round(generated_total / stream_sum, 3)
                               if stream_sum > 0 and generated_total > 0 else None)

    wait_buckets, wait_sums, wait_counts = _hist_buckets_from_series(
        metrics, "fleet_llm_router_admission_wait_seconds", by_client=False)
    wait_stats = _hist_stats(wait_buckets.get("", {}), sum(wait_sums.values()),
                             sum(wait_counts.values()))
    summary["admissionWaitP50Seconds"] = wait_stats["p50Seconds"]
    summary["admissionWaitP95Seconds"] = wait_stats["p95Seconds"]

    priority_buckets, priority_sums, priority_counts = _hist_by_label(
        metrics, "fleet_llm_router_admission_wait_seconds", "priority")
    for priority in sorted(set(priority_buckets) | set(priority_sums) | set(priority_counts)):
        stats = _hist_stats(priority_buckets.get(priority, {}),
                            priority_sums.get(priority, 0.0),
                            priority_counts.get(priority, 0.0))
        if stats["count"] > 0:
            summary["admissionWaitByPriority"][priority] = stats

    return summary


def _hist_buckets_from_series(metrics, prefix, by_client=False):
    """Aggregate cumulative histogram buckets and sum/count by series key."""
    buckets = {}
    sums = {}
    counts = {}

    def key_for(labels):
        return str(labels.get("client") or "-") if by_client else ""

    for labels, value in metrics.get(prefix + "_bucket", []):
        le = labels.get("le")
        if le is None or le == "+Inf":
            continue
        try:
            edge = float(le)
        except (TypeError, ValueError):
            continue
        key = key_for(labels)
        bucket_map = buckets.setdefault(key, {})
        bucket_map[edge] = bucket_map.get(edge, 0.0) + float(value)
    for labels, value in metrics.get(prefix + "_sum", []):
        key = key_for(labels)
        sums[key] = sums.get(key, 0.0) + float(value)
    for labels, value in metrics.get(prefix + "_count", []):
        key = key_for(labels)
        counts[key] = counts.get(key, 0.0) + float(value)
    return buckets, sums, counts


def _hist_by_label(metrics, prefix, label):
    """Histogram buckets, sums and counts grouped by one label value."""
    buckets = {}
    sums = {}
    counts = {}
    for labels, value in metrics.get(prefix + "_bucket", []):
        le = labels.get("le")
        if le is None or le == "+Inf":
            continue
        try:
            edge = float(le)
        except (TypeError, ValueError):
            continue
        key = str(labels.get(label) or "-")
        bucket_map = buckets.setdefault(key, {})
        bucket_map[edge] = bucket_map.get(edge, 0.0) + float(value)
    for labels, value in metrics.get(prefix + "_sum", []):
        key = str(labels.get(label) or "-")
        sums[key] = sums.get(key, 0.0) + float(value)
    for labels, value in metrics.get(prefix + "_count", []):
        key = str(labels.get(label) or "-")
        counts[key] = counts.get(key, 0.0) + float(value)
    return buckets, sums, counts


def _hist_quantile(buckets, count, fraction):
    """Linear-interpolated quantile from cumulative histogram buckets."""
    if not buckets or count <= 0:
        return None
    ordered = []
    for edge, cumulative in buckets.items():
        if str(edge) == "+Inf":
            continue
        try:
            ordered.append((float(edge), float(cumulative)))
        except (TypeError, ValueError):
            continue
    if not ordered:
        return None
    ordered.sort()
    target = count * fraction
    prev_edge, prev_count = 0.0, 0.0
    for edge, cumulative in ordered:
        if cumulative >= target:
            if cumulative <= prev_count:
                return round(edge, 3)
            span = cumulative - prev_count
            frac = max(0.0, min(1.0, (target - prev_count) / span))
            return round(prev_edge + (edge - prev_edge) * frac, 3)
        prev_edge, prev_count = edge, cumulative
    return round(prev_edge, 3)


def _hist_stats(buckets, sum_value, count):
    try:
        count_f = float(count or 0)
    except (TypeError, ValueError):
        count_f = 0.0
    try:
        sum_f = float(sum_value or 0)
    except (TypeError, ValueError):
        sum_f = 0.0
    if count_f <= 0:
        return {"count": 0, "meanSeconds": None, "p50Seconds": None, "p95Seconds": None}
    return {
        "count": int(round(count_f)),
        "meanSeconds": round(sum_f / count_f, 3),
        "p50Seconds": _hist_quantile(buckets, count_f, 0.50),
        "p95Seconds": _hist_quantile(buckets, count_f, 0.95),
    }


def _snapshot_hist(metrics, prefix):
    """Compact cumulative histogram snapshot for rolling TTFT deltas."""
    buckets_by_client, sums, counts = _hist_buckets_from_series(
        metrics, prefix, by_client=True)
    overall_buckets = {}
    for bucket_map in buckets_by_client.values():
        for edge, count in bucket_map.items():
            overall_buckets[edge] = overall_buckets.get(edge, 0.0) + count
    clients = set(buckets_by_client) | set(sums) | set(counts)
    by_client = {}
    for client in clients:
        bucket_map = buckets_by_client.get(client) or {}
        by_client[client] = {
            "buckets": {str(edge): round(float(count), 6)
                        for edge, count in bucket_map.items()},
            "sum": round(float(sums.get(client, 0.0)), 6),
            "count": round(float(counts.get(client, 0.0)), 6),
        }
    return {
        "buckets": {str(edge): round(float(count), 6)
                    for edge, count in overall_buckets.items()},
        "sum": round(float(sum(sums.values())), 6),
        "count": round(float(sum(counts.values())), 6),
        "byClient": by_client,
    }


def snapshot_from_metrics(metrics, ts, url=""):
    """Persistable view of the gateway counters needed for rolling rates."""
    gen_total = 0.0
    gen_by_client = {}
    for labels, value in metrics.get("fleet_llm_router_generated_tokens_total", []):
        client = str(labels.get("client") or "-")
        gen_by_client[client] = gen_by_client.get(client, 0.0) + float(value)
        gen_total += float(value)
    prompt_total = 0.0
    prompt_by_client = {}
    for labels, value in metrics.get("fleet_llm_router_tokens_total", []):
        if str(labels.get("direction") or "") != "input":
            continue
        client = str(labels.get("client") or "-")
        prompt_by_client[client] = prompt_by_client.get(client, 0.0) + float(value)
        prompt_total += float(value)
    return {
        "t": float(ts),
        "url": str(url or ""),
        "gen": gen_total,
        "genByClient": gen_by_client,
        "prompt": prompt_total,
        "promptByClient": prompt_by_client,
        "ttft": _snapshot_hist(metrics, "fleet_llm_router_time_to_first_token_seconds"),
    }


def _history_path(config):
    override = os.environ.get(HISTORY_ENV)
    if override:
        return Path(override).expanduser()
    cache_dir = str((config or {}).get("cacheDir") or "").strip()
    base = (Path(cache_dir).expanduser() if cache_dir
            else Path.home() / ".cache" / "reverb-miner-manager")
    return base / "ai-fleet-history.json"


def _load_history(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    snapshots = data.get("snapshots") if isinstance(data, dict) else None
    if not isinstance(snapshots, list):
        return []
    return [item for item in snapshots if isinstance(item, dict)]


def _save_history(path, snapshots):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"version": 1, "snapshots": snapshots},
                                  separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


def _pick_baseline(prior, now_t, target_age, min_age, max_age):
    best = None
    best_score = None
    for snap in prior or []:
        try:
            age = now_t - float(snap.get("t") or 0.0)
        except (TypeError, ValueError):
            continue
        if age < min_age or age > max_age:
            continue
        score = abs(age - target_age)
        if best is None or score < best_score:
            best = snap
            best_score = score
    return best


def _rate_pair(current, baseline, seconds):
    if seconds <= 0:
        return None
    try:
        delta = float(current) - float(baseline)
    except (TypeError, ValueError):
        return None
    if delta < 0:
        return None  # a gateway restart resets counters; do not invent a rate
    return delta / seconds


def _client_rate(current_by, baseline_by, client, seconds):
    if not isinstance(current_by, dict) or not isinstance(baseline_by, dict):
        return None
    if client not in current_by or client not in baseline_by:
        return None
    return _rate_pair(current_by.get(client), baseline_by.get(client), seconds)


def _hist_delta(current, baseline):
    if not isinstance(current, dict) or not isinstance(baseline, dict):
        return None
    cur_buckets = current.get("buckets") if isinstance(current.get("buckets"), dict) else {}
    base_buckets = baseline.get("buckets") if isinstance(baseline.get("buckets"), dict) else {}
    buckets = {}
    for key in set(cur_buckets) | set(base_buckets):
        try:
            delta = float(cur_buckets.get(key, 0.0) or 0.0) - float(base_buckets.get(key, 0.0) or 0.0)
        except (TypeError, ValueError):
            return None
        if delta < -1e-6:
            return None
        buckets[key] = max(0.0, delta)
    try:
        delta_sum = float(current.get("sum") or 0.0) - float(baseline.get("sum") or 0.0)
        delta_count = float(current.get("count") or 0.0) - float(baseline.get("count") or 0.0)
    except (TypeError, ValueError):
        return None
    if delta_sum < -1e-6 or delta_count < -1e-6:
        return None
    return {"buckets": buckets, "sum": max(0.0, delta_sum), "count": max(0.0, delta_count)}


def build_inference_summary(summary, snapshot, prior_snapshots):
    """Rolling decode/prefill rates and TTFT plus per-client session rows."""
    summary = summary if isinstance(summary, dict) else {}
    tokens = summary.get("tokens") if isinstance(summary.get("tokens"), dict) else {}
    ttft_summary = summary.get("ttft") if isinstance(summary.get("ttft"), dict) else {}
    now_t = float(snapshot.get("t") or 0.0)
    base_now = _pick_baseline(prior_snapshots, now_t, NOW_WINDOW_SECONDS,
                              NOW_MIN_BASELINE_AGE, NOW_MAX_BASELINE_AGE)
    base_smooth = _pick_baseline(prior_snapshots, now_t, SMOOTH_WINDOW_SECONDS,
                                 SMOOTH_MIN_BASELINE_AGE, SMOOTH_MAX_BASELINE_AGE)
    base_ttft = _pick_baseline(prior_snapshots, now_t, TTFT_WINDOW_SECONDS,
                               TTFT_MIN_BASELINE_AGE, TTFT_MAX_BASELINE_AGE)
    dt_now = (now_t - float(base_now.get("t") or 0.0)) if base_now else 0.0
    dt_smooth = (now_t - float(base_smooth.get("t") or 0.0)) if base_smooth else 0.0
    dt_ttft = (now_t - float(base_ttft.get("t") or 0.0)) if base_ttft else 0.0
    tok_now = _rate_pair(snapshot.get("gen"), base_now.get("gen"), dt_now) if base_now else None
    tok_smooth = (_rate_pair(snapshot.get("gen"), base_smooth.get("gen"), dt_smooth)
                  if base_smooth else None)
    prefill_now = (_rate_pair(snapshot.get("prompt"), base_now.get("prompt"), dt_now)
                   if base_now else None)
    prefill_smooth = (_rate_pair(snapshot.get("prompt"), base_smooth.get("prompt"), dt_smooth)
                      if base_smooth else None)

    ttft_stats = {
        "count": int(ttft_summary.get("count") or 0),
        "meanSeconds": ttft_summary.get("meanSeconds"),
        "p50Seconds": ttft_summary.get("p50Seconds"),
        "p95Seconds": ttft_summary.get("p95Seconds"),
    }
    ttft_window = 0.0
    ttft_rolling = False
    if base_ttft is not None:
        delta_hist = _hist_delta(snapshot.get("ttft"), base_ttft.get("ttft"))
        if delta_hist and delta_hist["count"] > 0:
            stats = _hist_stats(delta_hist["buckets"], delta_hist["sum"], delta_hist["count"])
            if stats["count"] > 0:
                ttft_stats = stats
                ttft_window = dt_ttft
                ttft_rolling = True

    by_client_tokens = (tokens.get("byClient")
                        if isinstance(tokens.get("byClient"), dict) else {})
    by_client_ttft = (ttft_summary.get("byClient")
                      if isinstance(ttft_summary.get("byClient"), dict) else {})
    client_names = set(by_client_tokens) | set(by_client_ttft)
    client_names |= set((snapshot.get("genByClient") or {}).keys())
    sessions = []
    for client in client_names:
        entry = by_client_tokens.get(client) if isinstance(by_client_tokens.get(client), dict) else {}
        life_ttft = by_client_ttft.get(client) if isinstance(by_client_ttft.get(client), dict) else {}
        client_now = (_client_rate(snapshot.get("genByClient"),
                                   base_now.get("genByClient"), client, dt_now)
                      if base_now else None)
        client_smooth = (_client_rate(snapshot.get("genByClient"),
                                      base_smooth.get("genByClient"), client, dt_smooth)
                         if base_smooth else None)
        client_ttft = {
            "count": int(life_ttft.get("count") or 0),
            "meanSeconds": life_ttft.get("meanSeconds"),
            "p50Seconds": life_ttft.get("p50Seconds"),
            "p95Seconds": life_ttft.get("p95Seconds"),
        }
        client_ttft_rolling = False
        client_ttft_window = 0.0
        if base_ttft is not None:
            cur_hist = ((snapshot.get("ttft") or {}).get("byClient") or {}).get(client)
            base_hist = ((base_ttft.get("ttft") or {}).get("byClient") or {}).get(client)
            delta_hist = _hist_delta(cur_hist, base_hist)
            if delta_hist and delta_hist["count"] > 0:
                stats = _hist_stats(delta_hist["buckets"], delta_hist["sum"], delta_hist["count"])
                if stats["count"] > 0:
                    client_ttft = stats
                    client_ttft_rolling = True
                    client_ttft_window = dt_ttft
        sessions.append({
            "client": str(client),
            "tokS": round(client_now, 3) if client_now is not None else None,
            "tokS5m": round(client_smooth, 3) if client_smooth is not None else None,
            "ttftP50Seconds": client_ttft["p50Seconds"],
            "ttftP95Seconds": client_ttft["p95Seconds"],
            "ttftMeanSeconds": client_ttft["meanSeconds"],
            "ttftCount": client_ttft["count"],
            "ttftRolling": client_ttft_rolling,
            "ttftWindowSeconds": round(client_ttft_window, 1),
            "tokensIn": int(entry.get("tokensIn") or 0),
            "tokensOut": int(entry.get("tokensOut") or 0),
            "requests": int(entry.get("requests") or 0),
            "errors": int(entry.get("errors") or 0),
            "models": list(entry.get("models") or []),
        })
    sessions.sort(key=lambda row: (
        row["tokS"] if row["tokS"] is not None else -1.0,
        row["tokensOut"], row["requests"]), reverse=True)

    stream = summary.get("stream") if isinstance(summary.get("stream"), dict) else {}
    return {
        "tokS": round(tok_now, 3) if tok_now is not None else None,
        "tokSWindowSeconds": round(dt_now, 1) if tok_now is not None else 0.0,
        "tokS5m": round(tok_smooth, 3) if tok_smooth is not None else None,
        "tokS5mWindowSeconds": round(dt_smooth, 1) if tok_smooth is not None else 0.0,
        "tokSAvg": summary.get("lifetimeTokS"),
        "prefillTokS": round(prefill_now, 3) if prefill_now is not None else None,
        "prefillTokS5m": round(prefill_smooth, 3) if prefill_smooth is not None else None,
        "ttft": {
            "p50Seconds": ttft_stats["p50Seconds"],
            "p95Seconds": ttft_stats["p95Seconds"],
            "meanSeconds": ttft_stats["meanSeconds"],
            "count": ttft_stats["count"],
            "windowSeconds": round(ttft_window, 1),
            "rolling": ttft_rolling,
        },
        "active": {
            "requests": int(summary.get("activeRequests") or 0),
            "waiting": int(summary.get("admissionWaiting") or 0),
            "admissionActive": int(summary.get("admissionActive") or 0),
        },
        "tokens": {
            "input": int(tokens.get("input") or 0),
            "output": int(tokens.get("output") or 0),
            "generated": int(tokens.get("generated") or 0),
            "requests": int(summary.get("requestsTotal") or 0),
        },
        "stream": stream,
        "sessions": sessions,
    }


def collect_inference(config, router, raw_metrics, now=None):
    """Build the `inference` payload from one gateway /metrics scrape."""
    if not isinstance(router, dict) or router.get("ok") is not True:
        return {"ok": False, "error": str((router or {}).get("error") or "router unavailable"),
                "sessions": []}
    if not isinstance(raw_metrics, dict) or not raw_metrics:
        return {"ok": False,
                "error": str(router.get("metricsError") or "router metrics unavailable"),
                "sessions": []}
    try:
        now_t = time.time() if now is None else float(now)
        summary = router.get("metrics") if isinstance(router.get("metrics"), dict) else {}
        url = str(router.get("url") or "")
        snapshot = snapshot_from_metrics(raw_metrics, now_t, url)
        path = _history_path(config)
        history = _load_history(path)
        history = [item for item in history
                   if str(item.get("url") or "") == url
                   and 0 <= now_t - float(item.get("t") or 0.0) <= HISTORY_MAX_AGE_SECONDS]
        result = build_inference_summary(summary, snapshot, history)
        history.append(snapshot)
        history.sort(key=lambda item: float(item.get("t") or 0.0))
        _save_history(path, history[-HISTORY_MAX_POINTS:])
        result["ok"] = True
        result["error"] = ""
        result["url"] = url
        result["updatedAt"] = int(now_t * 1000)
        return result
    except Exception as exc:
        return {"ok": False, "error": str(exc), "sessions": []}


def _number_or_none(value):
    """Coerce a JSON number while keeping booleans and junk out of the math."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int_or_zero(value):
    number = _number_or_none(value)
    return int(number) if number is not None else 0


def sanitize_inspection_entry(entry):
    """Keep request METADATA only; prompt and body previews never leave here.

    `/inspect` is richer than the durable access log (it includes
    user_preview/body_preview). The plugin's contract is observability without
    content: copy only the allowlisted metadata fields and discard everything
    that could contain user input or credentials.
    """
    if not isinstance(entry, dict):
        return None
    tools = []
    raw_tools = entry.get("tools")
    if isinstance(raw_tools, list):
        for item in raw_tools:
            name = str(item).strip() if item is not None else ""
            if name and name not in tools:
                tools.append(name)
            if len(tools) >= 32:
                break
    ts = _number_or_none(entry.get("ts"))
    if ts is None:
        epoch_ms_in = _number_or_none(entry.get("epochMs"))
        ts = epoch_ms_in / 1000.0 if epoch_ms_in is not None else None
    duration = _number_or_none(entry.get("duration_ms"))
    if duration is None:
        duration = _number_or_none(entry.get("durationMs"))
    elapsed = _number_or_none(entry.get("elapsed_ms"))
    if elapsed is None:
        elapsed = _number_or_none(entry.get("elapsedMs"))
    status = _number_or_none(entry.get("status"))
    injection = _number_or_none(entry.get("injection_score"))
    if injection is None:
        injection = _number_or_none(entry.get("injectionScore"))
    epoch_ms = int(ts * 1000) if ts is not None else 0

    def pick(raw_key, clean_key):
        value = entry.get(raw_key)
        return value if value is not None else entry.get(clean_key)

    return {
        "timestamp": str(entry.get("timestamp") or ""),
        "epochMs": epoch_ms,
        "completedEpochMs": (int((ts + duration / 1000.0) * 1000)
                             if ts is not None and duration is not None else
                             (_int_or_zero(entry.get("completedEpochMs")) or epoch_ms)),
        "requestId": str(pick("request_id", "requestId") or ""),
        "traceId": str(pick("trace_id", "traceId") or ""),
        "clientIp": str(pick("client_ip", "clientIp") or ""),
        "client": str(entry.get("client") or ""),
        "auth": str(entry.get("auth") or ""),
        "path": str(entry.get("path") or ""),
        "model": str(entry.get("model") or ""),
        "messages": _int_or_zero(entry.get("messages")),
        "bytesIn": _int_or_zero(pick("bytes_in", "bytesIn")),
        "stream": bool(entry.get("stream")),
        "tools": tools,
        "upstream": str(entry.get("upstream") or ""),
        "status": int(status) if status is not None else None,
        "durationMs": round(duration, 1) if duration is not None else None,
        "outcome": str(entry.get("outcome") or ""),
        "inProgress": bool(pick("in_progress", "inProgress")),
        "phase": str(entry.get("phase") or ""),
        "elapsedMs": round(elapsed, 1) if elapsed is not None else None,
        "injectionScore": round(injection, 3) if injection is not None else None,
    }


def _blank_roster(error=""):
    return {"ok": False, "error": error, "chains": {}, "lanes": [],
            "auto": {"aliases": [], "chain": []}, "tierMap": {}, "denyGpus": [],
            "discoveryError": ""}


def _roster_view(payload):
    """Reduce /roster to chain + lane availability facts (no URLs secrets)."""
    if not isinstance(payload, dict):
        return _blank_roster("roster is not an object")
    chains = {}
    for tier in ("qwen4", "local", "realtime", "deepseek"):
        item = payload.get(tier)
        if not isinstance(item, dict):
            continue
        entries = []
        for entry in item.get("chain") or []:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            healthy = entry.get("healthy")
            entries.append({
                "name": str(entry.get("name")),
                "healthy": bool(healthy) if healthy is not None else None,
                "url": str(entry.get("url") or ""),
                "model": str(entry.get("model") or ""),
            })
        aliases = [str(a) for a in (item.get("aliases") or []) if str(a).strip()]
        if entries or aliases:
            chains[tier] = {"aliases": aliases, "chain": entries}
    lanes = []
    for entry in payload.get("lanes") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        healthy = entry.get("healthy")
        lanes.append({
            "name": str(entry.get("name")),
            "healthy": bool(healthy) if healthy is not None else None,
            "url": str(entry.get("url") or ""),
            "node": str(entry.get("node") or ""),
            "tier": entry.get("tier"),
            "source": str(entry.get("source") or ""),
            "routable": bool(entry.get("routable")) if "routable" in entry else True,
        })
    auto_raw = payload.get("auto") if isinstance(payload.get("auto"), dict) else {}
    auto_chain = []
    for entry in auto_raw.get("chain") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        healthy = entry.get("healthy")
        auto_chain.append({
            "name": str(entry.get("name")),
            "healthy": bool(healthy) if healthy is not None else None,
            "url": str(entry.get("url") or ""),
            "model": str(entry.get("model") or ""),
        })
    auto = {
        "aliases": [str(a) for a in (auto_raw.get("aliases") or []) if str(a).strip()],
        "chain": auto_chain,
    }
    tier_map = {}
    raw_tier_map = payload.get("tierMap")
    if isinstance(raw_tier_map, dict):
        for key, value in list(raw_tier_map.items())[:64]:
            if isinstance(value, (str, int, float, bool)):
                tier_map[str(key)[:64]] = value
    deny_gpus = [str(item)[:64] for item in (payload.get("denyGpus") or [])
                 if str(item).strip()][:64]
    return {"ok": True, "error": "", "chains": chains, "lanes": lanes,
            "auto": auto, "tierMap": tier_map, "denyGpus": deny_gpus,
            "discoveryError": str(payload.get("discoveryError") or "")[:160]}


def health_chains(health):
    """Configured lane chains exposed by /healthz (no auth needed)."""
    chains = {}
    if not isinstance(health, dict):
        return chains
    for tier in ("qwen4", "local", "realtime", "deepseek", "upstreams"):
        item = health.get(tier)
        entries = []
        if isinstance(item, list):
            for entry in item:
                if isinstance(entry, dict) and entry.get("name"):
                    healthy = entry.get("healthy")
                    entries.append({
                        "name": str(entry.get("name")),
                        "healthy": bool(healthy) if healthy is not None else None,
                        "url": str(entry.get("url") or ""),
                        "model": str(entry.get("model") or ""),
                    })
        if entries:
            chains[tier] = {"aliases": [], "chain": entries}
    return chains


def _gateway_summary(health):
    """Small readiness summary from /healthz (ready, warmed, warm upstreams)."""
    empty = {"ready": None, "warmed": None, "upstreams": 0, "upstreamsHealthy": 0,
             "upstreamsWarm": 0, "discoveryError": "", "moderation": ""}
    if not isinstance(health, dict):
        return empty
    upstreams = health.get("upstreams") if isinstance(health.get("upstreams"), list) else []
    healthy = 0
    warm = 0
    for entry in upstreams:
        if not isinstance(entry, dict):
            continue
        if entry.get("healthy") is True:
            healthy += 1
        if entry.get("warm") is True:
            warm += 1
    control = health.get("controlPlane") if isinstance(health.get("controlPlane"), dict) else {}
    discovery = health.get("discovery") if isinstance(health.get("discovery"), dict) else {}
    ready = health.get("ready")
    warmed = health.get("warmed")
    return {
        "ready": bool(ready) if isinstance(ready, bool) else None,
        "warmed": bool(warmed) if isinstance(warmed, bool) else None,
        "upstreams": len(upstreams),
        "upstreamsHealthy": healthy,
        "upstreamsWarm": warm,
        "discoveryError": str(discovery.get("error") or ""),
        "moderation": str(control.get("moderation") or ""),
    }


def collect_router(urls, token="", client_token="", live=False):
    """Collect router facts. `live=True` skips the slow endpoints.

    The live tier needs /healthz and /metrics only; /v1/models, /inspect and
    /roster feed lanes and origins on the 30 s full poll and are left empty
    here (never requested) so a fast tick stays at a few milliseconds.
    """
    tried = []
    for base in urls:
        base = base.rstrip("/")
        result = {"url": base, "ok": False, "error": "", "health": None,
                  "gateway": _gateway_summary(None),
                  "models": [], "metrics": {}, "inspect": {
                      "ok": False, "count": 0, "activeCount": 0, "error": "",
                      "entries": [], "active": []},
                  "roster": _blank_roster()}
        try:
            result["health"] = _get_json(base + "/healthz")
            result["gateway"] = _gateway_summary(result["health"])
            result["ok"] = True
        except (urllib.error.URLError, OSError, ValueError, TimeoutError) as exc:
            tried.append(f"{base}: {exc}")
            result["error"] = str(exc)
            continue
        if not live:
            try:
                listing = _get_json(base + "/v1/models", token=client_token)
                result["models"] = listing.get("data", []) if isinstance(listing, dict) else []
            except Exception as exc:  # models are nice-to-have
                result["modelsError"] = str(exc)
        if token:
            try:
                raw_metrics = parse_prometheus(_get_text(base + "/metrics", token=token))
                result["metrics"] = summarize_metrics(raw_metrics)
                result["_rawMetrics"] = raw_metrics
            except Exception as exc:
                result["metricsError"] = str(exc)
        else:
            result["metricsError"] = "no router token configured; /metrics skipped"
        if token and not live:
            try:
                payload = _get_json(base + "/inspect?n=50", token=token)
                raw = payload.get("entries") if isinstance(payload, dict) else []
                raw_active = payload.get("active") if isinstance(payload, dict) else []
                entries = []
                for item in raw if isinstance(raw, list) else []:
                    clean = sanitize_inspection_entry(item)
                    if clean is not None:
                        entries.append(clean)
                active = []
                for item in raw_active if isinstance(raw_active, list) else []:
                    clean = sanitize_inspection_entry(item)
                    if clean is not None:
                        active.append(clean)
                result["inspect"] = {
                    "ok": True,
                    "count": len(entries),
                    "activeCount": len(active),
                    "error": "",
                    "entries": entries,
                    "active": active,
                }
            except Exception as exc:
                result["inspect"] = {
                    "ok": False,
                    "count": 0,
                    "activeCount": 0,
                    "error": str(exc),
                    "entries": [],
                    "active": [],
                }
        elif live:
            result["inspect"] = {
                "ok": False,
                "count": 0,
                "activeCount": 0,
                "error": "live poll skips /inspect",
                "entries": [],
                "active": [],
            }
        else:
            result["inspect"] = {
                "ok": False,
                "count": 0,
                "activeCount": 0,
                "error": "no router token configured; /inspect skipped",
                "entries": [],
                "active": [],
            }
        roster = _blank_roster()
        if token and not live:
            try:
                roster = _roster_view(_get_json(base + "/roster", token=token))
            except Exception as exc:
                roster = _blank_roster(str(exc))
        elif live:
            roster["error"] = "live poll skips /roster"
        else:
            roster["error"] = "no router token configured; /roster skipped"
        result["roster"] = roster
        return result
    error_text = "; ".join(tried) or "no router url configured"
    return {"url": urls[0] if urls else "", "ok": False, "error": error_text,
            "health": None, "gateway": _gateway_summary(None), "models": [], "metrics": {},
            "inspect": {"ok": False, "count": 0, "activeCount": 0,
                        "error": error_text, "entries": [], "active": []},
            "roster": _blank_roster(error_text)}


def _blank_activity():
    return {
        "inFlight": 0,
        "active": False,
        "reqPerMin": None,
        "tokS": None,
        "prefillTokS": None,
        "errPerMin": None,
        "lastStatus": None,
        "lastRequestAt": None,
    }


def _new_lane(name):
    return {
        "id": str(name),
        "name": str(name),
        "kind": "inference",
        "label": str(name),
        "host": "",
        "healthy": None,
        "available": None,
        "routable": None,
        "state": "unknown",
        "source": "gateway",
        "tier": "",
        "url": "",
        "models": [],
        "aliases": [],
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
        "requests": 0,
        "errors": 0,
        "decisions": 0,
        "activity": _blank_activity(),
    }


def _lane_health(lane, value):
    """Record health: any known-down probe wins; missing stays None (unknown)."""
    if value is None:
        return
    if lane.get("healthy") is None:
        lane["healthy"] = bool(value)
    elif value is False:
        lane["healthy"] = False


def finalize_lanes(lanes):
    """Derive available/state from health + live activity in one place."""
    for lane in lanes:
        act = lane.get("activity")
        if not isinstance(act, dict):
            act = _blank_activity()
            lane["activity"] = act
        in_flight = int(act.get("inFlight") or 0)
        tok_s = act.get("tokS")
        req_min = act.get("reqPerMin")
        active = (
            in_flight > 0
            or (isinstance(tok_s, (int, float)) and tok_s > 0)
            or (isinstance(req_min, (int, float)) and req_min > 0)
        )
        act["active"] = bool(active)
        if lane.get("routable") is False:
            lane["available"] = False
            if lane.get("healthy") is None:
                lane["healthy"] = False
        elif lane.get("healthy") is not None:
            lane["available"] = bool(lane["healthy"])
        else:
            lane["available"] = None
        if lane["available"] is False:
            lane["state"] = "down"
        elif lane["available"] is True:
            lane["state"] = "active" if active else "idle"
        else:
            lane["state"] = "active" if active else "unknown"
    return lanes


def lanes_from(router):
    """One normalized row per inference lane.

    Availability comes from configured chains (/healthz, /roster), /metrics
    health and VM samples, so an unhealthy configured lane stays visible as
    down instead of disappearing with /v1/models. Activity comes from in-flight
    /inspect entries, recent request metadata and (later) VM rates. Unknown
    upstreams seen in metrics or /inspect are added as rows, so new lanes
    appear without code changes.
    """
    metrics = router.get("metrics") if isinstance(router.get("metrics"), dict) else {}
    healthy_metric = metrics.get("upstreamHealthy") or {}
    by_upstream = metrics.get("byUpstream") or {}
    errors_by_upstream = metrics.get("byUpstreamErrors") or {}
    decisions = metrics.get("routingDecisions") or {}
    inspect = router.get("inspect") if isinstance(router.get("inspect"), dict) else {}
    active_entries = inspect.get("active") if isinstance(inspect.get("active"), list) else []
    recent_entries = inspect.get("entries") if isinstance(inspect.get("entries"), list) else []
    roster = router.get("roster") if isinstance(router.get("roster"), dict) else {}

    lanes = {}
    serving = set()
    discovery_names = set()

    def lane_for(name):
        name = str(name)
        if name not in lanes:
            lanes[name] = _new_lane(name)
        return lanes[name]

    def apply_chains(group):
        if not isinstance(group, dict):
            return
        for tier, info in group.items():
            if not isinstance(info, dict):
                continue
            aliases = [str(a) for a in (info.get("aliases") or []) if str(a).strip()]
            entries = info.get("chain") or []
            names = []
            for entry in entries:
                if not isinstance(entry, dict) or not entry.get("name"):
                    continue
                name = str(entry["name"])
                row = lane_for(name)
                serving.add(name)
                _lane_health(row, entry.get("healthy"))
                if entry.get("url") and not row["url"]:
                    row["url"] = str(entry.get("url"))
                model = str(entry.get("model") or "")
                if model and model not in row["models"]:
                    row["models"].append(model)
                if tier and not row["tier"]:
                    row["tier"] = str(tier)
                if row["source"] == "gateway":
                    row["source"] = "chain"
                if name not in names:
                    names.append(name)
            for name in names:
                row = lanes.get(name)
                if row is None:
                    continue
                for other in names:
                    if other != name and other not in row["chain"]:
                        row["chain"].append(other)
                for alias in aliases:
                    if alias not in row["aliases"]:
                        row["aliases"].append(alias)

    apply_chains(health_chains(router.get("health")))
    apply_chains(roster.get("chains"))

    for entry in roster.get("lanes") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        source = str(entry.get("source") or "")
        if source == "discovery" and name not in serving:
            discovery_names.add(name)
            continue
        row = lane_for(name)
        serving.add(name)
        _lane_health(row, entry.get("healthy"))
        if "routable" in entry and entry.get("routable") is not None:
            row["routable"] = bool(entry.get("routable"))
        if entry.get("url") and not row["url"]:
            row["url"] = str(entry.get("url"))
        if entry.get("tier") not in (None, ""):
            row["tier"] = str(entry.get("tier"))
        if source and row["source"] == "gateway":
            row["source"] = source

    for entry in router.get("models") or []:
        if not isinstance(entry, dict):
            continue
        meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
        model_id = str(entry.get("id") or "")
        upstream = str(meta.get("upstream") or "")
        lane = str(meta.get("lane") or "")
        chain = [str(name) for name in (meta.get("qwen4_chain") or []) if str(name or "").strip()]
        if not lane and not upstream:
            for chain_name in chain:
                row = lane_for(chain_name)
                serving.add(chain_name)
                if model_id and model_id not in row["aliases"]:
                    row["aliases"].append(model_id)
            continue
        key = lane or upstream
        row = lane_for(key)
        serving.add(key)
        if model_id and model_id not in row["models"]:
            row["models"].append(model_id)
        if chain and not row["chain"]:
            row["chain"] = chain
        for field, target in (("context", "context"), ("output", "output"),
                              ("concurrency", "concurrency")):
            value = meta.get(field) or entry.get(
                "context_length" if field == "context" else
                "max_output_tokens" if field == "output" else 0)
            if value and not row[target]:
                row[target] = value
        caps = meta.get("capabilities") or []
        if caps and not row["capabilities"]:
            row["capabilities"] = [str(c) for c in caps]
            row["vision"] = bool(meta.get("vision"))
            row["tools"] = bool(meta.get("tools"))
        for source, target in (("prefillTokS", "prefillTokS"),
                               ("decodeTokS", "decodeTokS"),
                               ("miner_cost", "minerCost")):
            if meta.get(source) is not None and row[target] is None:
                row[target] = meta.get(source)

    for name, healthy in healthy_metric.items():
        name = str(name or "")
        if not name or name == "-":
            continue
        row = lane_for(name)
        if row["source"] == "gateway":
            row["source"] = "metrics"
        _lane_health(row, bool(healthy))
    for name in by_upstream:
        name = str(name or "")
        if name and name != "-" and name not in lanes:
            row = lane_for(name)
            row["source"] = "metrics"
    for key in decisions:
        key = str(key or "")
        upstream = key.rsplit("-> ", 1)[-1] if "-> " in key else ""
        if upstream and upstream != "-" and upstream not in lanes:
            row = lane_for(upstream)
            row["source"] = "routing"

    for entry in active_entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("upstream") or "").strip()
        if not name or name == "-":
            continue
        row = lane_for(name)
        if row["source"] == "gateway":
            row["source"] = "inspect"
        row["activity"]["inFlight"] += 1

    for entry in recent_entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("upstream") or "").strip()
        if not name or name == "-":
            continue
        row = lane_for(name)
        if row["source"] == "gateway":
            row["source"] = "inspect"
        stamp = _number_or_none(entry.get("epochMs"))
        if stamp is not None:
            stamp = int(stamp)
            if row["activity"]["lastRequestAt"] is None or stamp > row["activity"]["lastRequestAt"]:
                row["activity"]["lastRequestAt"] = stamp
        status = _number_or_none(entry.get("status"))
        if status is not None:
            row["activity"]["lastStatus"] = int(status)

    for name, row in lanes.items():
        row["requests"] = int(by_upstream.get(name, 0))
        row["errors"] = int(errors_by_upstream.get(name, 0))
        row["decisions"] = sum(value for key, value in decisions.items()
                               if str(key).endswith("-> " + name))

    rows = [lanes[name] for name in sorted(lanes)
            if name not in discovery_names]
    return finalize_lanes(rows)


def discovery_from(router, lanes):
    """Discovery-only upstreams (the dynamic miner pool).

    They carry no model metadata in /v1/models and are informational only;
    they never drive lane alerts. The same normalized fields are attached so
    the UI can render them without special cases.
    """
    metrics = router.get("metrics") if isinstance(router.get("metrics"), dict) else {}
    healthy = metrics.get("upstreamHealthy") or {}
    by_upstream = metrics.get("byUpstream") or {}
    decisions = metrics.get("routingDecisions") or {}
    known = {row["name"] for row in lanes}
    roster = router.get("roster") if isinstance(router.get("roster"), dict) else {}
    roster_by_name = {}
    for entry in roster.get("lanes") or []:
        if isinstance(entry, dict) and entry.get("name"):
            roster_by_name[str(entry["name"])] = entry
    names = set(str(name) for name in healthy if str(name or "") not in ("", "-"))
    for name, entry in roster_by_name.items():
        if str(entry.get("source") or "") == "discovery":
            names.add(name)
    rows = []
    for name in sorted(names - known):
        entry = roster_by_name.get(name) or {}
        row = _new_lane(name)
        row["source"] = "discovery"
        health = entry.get("healthy") if isinstance(entry, dict) else None
        if health is None:
            health = healthy.get(name)
        _lane_health(row, health)
        if isinstance(entry, dict):
            if entry.get("routable") is not None:
                row["routable"] = bool(entry.get("routable"))
            if entry.get("url"):
                row["url"] = str(entry.get("url"))
        row["requests"] = int(by_upstream.get(name, 0))
        row["decisions"] = sum(value for key, value in decisions.items()
                               if str(key).endswith("-> " + name))
        rows.append(row)
    return finalize_lanes(rows)


# VictoriaMetrics gateway stats. One place lists the PromQL; collectors and
# tests share VM_QUERIES. Every query is read-only and bounded by a timeout.
VM_QUERIES = {
    "decode": "sum(rate(fleet_llm_router_generated_tokens_total[5m]))",
    "prefill": 'sum(rate(fleet_llm_router_tokens_total{direction="input"}[5m]))',
    "ttft_p50": ("histogram_quantile(0.5, sum by (le) "
                 "(rate(fleet_llm_router_time_to_first_token_seconds_bucket[5m])))"),
    "ttft_p95": ("histogram_quantile(0.95, sum by (le) "
                 "(rate(fleet_llm_router_time_to_first_token_seconds_bucket[5m])))"),
    "req_rate": "sum(rate(fleet_llm_router_requests_total[5m]))",
    "active": "sum(fleet_llm_router_active_requests)",
    "waiting": "sum(fleet_llm_router_admission_waiting)",
    "lane_health": "max by (upstream) (fleet_llm_router_upstream_healthy)",
    "lane_decode": "sum by (upstream) (rate(fleet_llm_router_generated_tokens_total[5m]))",
    "lane_prefill": ('sum by (upstream) '
                     '(rate(fleet_llm_router_tokens_total{direction="input"}[5m]))'),
    "lane_req": "sum by (upstream) (rate(fleet_llm_router_requests_total[5m]))",
    "lane_err": ('sum by (upstream) '
                 '(rate(fleet_llm_router_requests_total{status=~"[45].."}[5m]))'),
}


def _vm_query(query_url, query, verify_tls=False, timeout=VM_QUERY_TIMEOUT):
    separator = "&" if "?" in query_url else "?"
    url = query_url + separator + urllib.parse.urlencode({"query": query})
    context = None if verify_tls else ssl._create_unverified_context()
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        payload = json.loads(response.read(1024 * 1024).decode("utf-8", "replace"))
    if not isinstance(payload, dict):
        raise ValueError("telemetry query returned a non-object")
    if payload.get("status") not in (None, "success"):
        raise ValueError("telemetry query failed: %s" % (payload.get("error") or "unknown"))
    return (payload.get("data") or {}).get("result") or []


def _vm_scalar(result):
    value = None
    stamp = 0.0
    for series in result or []:
        try:
            number = float(series["value"][1])
            at = float(series["value"][0])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        if at >= stamp:
            value, stamp = number, at
    return value, stamp


def _vm_labeled(result, label="upstream"):
    values = {}
    stamps = []
    for series in result or []:
        metric = series.get("metric") if isinstance(series.get("metric"), dict) else {}
        name = str(metric.get(label) or "").strip()
        if not name or name == "-":
            continue
        try:
            number = float(series["value"][1])
            at = float(series["value"][0])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        values[name] = number
        if at > 0:
            stamps.append(at)
    return values, (max(stamps) if stamps else 0.0)


def collect_vm(config):
    """Read gateway stats and per-lane rates from VictoriaMetrics."""
    telemetry = (config or {}).get("telemetry")
    if not isinstance(telemetry, dict):
        telemetry = {}
    query_url = str(telemetry.get("queryUrl") or telemetry.get("query_url") or "").strip()
    try:
        fresh_seconds = float(telemetry.get("freshSeconds", telemetry.get("fresh_seconds", 0)) or 0)
    except (TypeError, ValueError):
        fresh_seconds = 0.0
    verify = telemetry.get("verifyTls", telemetry.get("verify_tls"))
    verify = bool(verify) if verify is not None else False
    result = {
        "ok": False,
        "configured": bool(query_url),
        "error": "",
        "url": query_url,
        "windowSeconds": VM_WINDOW_SECONDS,
        "windowLabel": VM_WINDOW_LABEL,
        "freshSeconds": fresh_seconds,
        "stale": False,
        "observedAt": 0,
        "decodeTokS": None,
        "prefillTokS": None,
        "ttftP50Seconds": None,
        "ttftP95Seconds": None,
        "requestsPerMin": None,
        "activeRequests": None,
        "waiting": None,
        "lanes": {},
    }
    if not query_url:
        result["error"] = "telemetry.query_url is not configured"
        return result

    raw_results = {}
    errors = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            name: pool.submit(_vm_query, query_url, query, verify)
            for name, query in VM_QUERIES.items()
        }
        for name, future in futures.items():
            try:
                raw_results[name] = future.result()
            except Exception as exc:  # noqa: BLE001 - each query degrades on its own
                errors[name] = str(exc)
    if not raw_results:
        result["error"] = next(iter(errors.values()), "telemetry query failed")
        return result

    stamps = []
    decode, at = _vm_scalar(raw_results.get("decode"))
    if at > 0:
        stamps.append(at)
    prefill, at = _vm_scalar(raw_results.get("prefill"))
    if at > 0:
        stamps.append(at)
    p50, at = _vm_scalar(raw_results.get("ttft_p50"))
    if at > 0:
        stamps.append(at)
    p95, at = _vm_scalar(raw_results.get("ttft_p95"))
    if at > 0:
        stamps.append(at)
    req_rate, at = _vm_scalar(raw_results.get("req_rate"))
    if at > 0:
        stamps.append(at)
    active, at = _vm_scalar(raw_results.get("active"))
    if at > 0:
        stamps.append(at)
    waiting, at = _vm_scalar(raw_results.get("waiting"))
    if at > 0:
        stamps.append(at)

    lane_health, at = _vm_labeled(raw_results.get("lane_health"))
    if at > 0:
        stamps.append(at)
    lane_decode, at = _vm_labeled(raw_results.get("lane_decode"))
    if at > 0:
        stamps.append(at)
    lane_prefill, at = _vm_labeled(raw_results.get("lane_prefill"))
    if at > 0:
        stamps.append(at)
    lane_req, at = _vm_labeled(raw_results.get("lane_req"))
    if at > 0:
        stamps.append(at)
    lane_err, at = _vm_labeled(raw_results.get("lane_err"))
    if at > 0:
        stamps.append(at)

    if decode is not None:
        result["decodeTokS"] = round(decode, 3)
    if prefill is not None:
        result["prefillTokS"] = round(prefill, 3)
    if p50 is not None:
        result["ttftP50Seconds"] = round(p50, 3)
    if p95 is not None:
        result["ttftP95Seconds"] = round(p95, 3)
    if req_rate is not None:
        result["requestsPerMin"] = round(req_rate * 60.0, 2)
    if active is not None:
        result["activeRequests"] = int(round(active))
    if waiting is not None:
        result["waiting"] = int(round(waiting))

    lane_names = (set(lane_health) | set(lane_decode) | set(lane_prefill)
                  | set(lane_req) | set(lane_err))
    lanes = {}
    for name in sorted(lane_names):
        lanes[name] = {
            "healthy": (bool(lane_health[name] >= 1) if name in lane_health else None),
            "decodeTokS": round(lane_decode[name], 3) if name in lane_decode else None,
            "prefillTokS": round(lane_prefill[name], 3) if name in lane_prefill else None,
            "reqPerMin": round(lane_req[name] * 60.0, 2) if name in lane_req else None,
            "errPerMin": round(lane_err[name] * 60.0, 2) if name in lane_err else None,
        }
    result["lanes"] = lanes
    if stamps:
        result["observedAt"] = int(max(stamps) * 1000)
        age = max(0.0, time.time() - max(stamps))
        result["stale"] = bool(fresh_seconds > 0 and age > fresh_seconds)
    result["ok"] = True
    if errors:
        result["error"] = "; ".join(sorted(set(errors.values())))[:240]
    return result


def apply_vm_to_lanes(lanes, discovery, vm):
    """Merge VM rates/health into lanes and derive final availability/state."""
    vm_lanes = (vm or {}).get("lanes") if isinstance((vm or {}).get("lanes"), dict) else {}
    existing = {row.get("name") for row in list(lanes) + list(discovery or [])}
    if (vm or {}).get("ok"):
        for name in sorted(vm_lanes):
            if name in existing:
                continue
            row = _new_lane(name)
            row["source"] = "vm"
            lanes.append(row)
    for row in list(lanes) + list(discovery or []):
        stat = vm_lanes.get(row.get("name"))
        if not isinstance(stat, dict):
            continue
        if row.get("healthy") is None and stat.get("healthy") is not None:
            row["healthy"] = bool(stat["healthy"])
        act = row.get("activity")
        if not isinstance(act, dict):
            act = _blank_activity()
            row["activity"] = act
        if stat.get("decodeTokS") is not None:
            act["tokS"] = stat["decodeTokS"]
        if stat.get("prefillTokS") is not None:
            act["prefillTokS"] = stat["prefillTokS"]
        if stat.get("reqPerMin") is not None:
            act["reqPerMin"] = stat["reqPerMin"]
        if stat.get("errPerMin") is not None:
            act["errPerMin"] = stat["errPerMin"]
    lanes.sort(key=lambda row: str(row.get("name") or ""))
    discovery.sort(key=lambda row: str(row.get("name") or ""))
    finalize_lanes(lanes)
    finalize_lanes(discovery)
    return lanes, discovery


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
                "ip": status.get("podIP", ""),
                "hostNetwork": bool(item.get("spec", {}).get("hostNetwork")),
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
                addresses = {a.get("type"): a.get("address", "")
                             for a in item.get("status", {}).get("addresses", [])}
                result["nodes"].append({
                    "name": item.get("metadata", {}).get("name", ""),
                    "internalIP": addresses.get("InternalIP", ""),
                    "hostname": addresses.get("Hostname", ""),
                    "ready": conditions.get("Ready") == "True",
                    "roles": [label.split("/", 1)[1] for label
                              in (item.get("metadata", {}).get("labels", {}) or {})
                              if label.startswith("node-role.kubernetes.io/")],
                })
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass

    result["ok"] = True
    return result


def collect_origin_pods(namespaces):
    """Pod IP -> pod identity lookup for inference request origins.

    "*" in the configured list asks for every namespace (`kubectl get pods
    -A`); otherwise only the named namespaces are queried. One failed lookup
    degrades to an error string; origins still map nodes/hosts and raw IPs."""
    result = {"ok": False, "error": "", "pods": []}
    namespaces = [str(n).strip() for n in (namespaces or []) if str(n).strip()]
    if not namespaces:
        result["error"] = "no source namespaces configured"
        return result
    argv = ["kubectl"]
    if "*" in namespaces:
        argv += ["get", "pods", "-A", "-o", "json"]
    else:
        argv += sum((["-n", ns] for ns in namespaces), []) + ["get", "pods", "-o", "json"]
    try:
        code, stdout, stderr = _run(argv, KUBECTL_SECONDS)
        if code != 0:
            result["error"] = (stderr or stdout).strip()[:200]
            return result
        payload = json.loads(stdout)
        for item in payload.get("items", []):
            meta = item.get("metadata", {})
            status = item.get("status", {})
            spec = item.get("spec", {})
            result["pods"].append({
                "name": meta.get("name", ""),
                "namespace": meta.get("namespace", ""),
                "node": spec.get("nodeName", ""),
                "ip": status.get("podIP", ""),
                "hostNetwork": bool(spec.get("hostNetwork")),
                "phase": status.get("phase", ""),
            })
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return result
    result["ok"] = True
    return result


def _origin_index(k8s, source_pods, hosts):
    """Build IP -> origin lookup from pods, node addresses, then configured hosts.

    Host-network pods share the node IP, so they are excluded from the pod map:
    a request from that IP is a request from the node (e.g. a local agent), not
    from an arbitrary cilium/kube-proxy pod that happens to listen there."""
    pods = {}
    for row in (k8s.get("pods") or []) + (source_pods.get("pods") or []):
        if not isinstance(row, dict) or row.get("hostNetwork"):
            continue
        ip = str(row.get("ip") or "").strip()
        if not ip:
            continue
        namespace = str(row.get("namespace") or "")
        name = str(row.get("name") or "")
        pods[ip] = {
            "key": f"pod:{namespace}/{name}",
            "label": f"{namespace}/{name}" if namespace else name,
            "kind": "pod",
            "clientIp": ip,
            "namespace": namespace,
            "pod": name,
            "node": str(row.get("node") or ""),
            "host": "",
        }
    nodes = {}
    for row in k8s.get("nodes") or []:
        if not isinstance(row, dict):
            continue
        ip = str(row.get("internalIP") or "").strip()
        if not ip:
            continue
        hostname = str(row.get("hostname") or row.get("name") or "").strip()
        nodes[ip] = {
            "key": "node:" + hostname,
            "label": hostname or ip,
            "kind": "node",
            "clientIp": ip,
            "namespace": "",
            "pod": "",
            "node": hostname,
            "host": hostname,
        }
    hosts_by_ip = {}
    local_host = ""
    for name, spec in (hosts or {}).items():
        if not isinstance(spec, dict):
            continue
        if spec.get("local"):
            local_host = str(name)
        ip = str(spec.get("ip") or "").strip()
        if ip:
            hosts_by_ip[ip] = {
                "key": "host:" + str(name),
                "label": str(name),
                "kind": "host",
                "clientIp": ip,
                "namespace": "",
                "pod": "",
                "node": str(name),
                "host": str(name),
            }
    return pods, nodes, hosts_by_ip, local_host


def _origin_for_ip(ip, index):
    pods, nodes, hosts_by_ip, local_host = index
    ip = str(ip or "").strip()
    if ip in pods:
        return pods[ip]
    if ip in nodes:
        return nodes[ip]
    if ip in ("127.0.0.1", "::1", "localhost") or ip.startswith("127."):
        label = local_host or "local"
        return {
            "key": "local:" + label,
            "label": label,
            "kind": "local",
            "clientIp": ip,
            "namespace": "",
            "pod": "",
            "node": label if local_host else "",
            "host": label if local_host else "",
        }
    if ip in hosts_by_ip:
        return hosts_by_ip[ip]
    return {
        "key": "ip:" + (ip or "unknown"),
        "label": ip or "unknown",
        "kind": "ip",
        "clientIp": ip,
        "namespace": "",
        "pod": "",
        "node": "",
        "host": "",
    }


def _origin_requests(raw_entries, index):
    """Sanitize inspection rows and attach the resolved source identity."""
    requests = []
    for raw in raw_entries if isinstance(raw_entries, list) else []:
        req = sanitize_inspection_entry(raw)
        if req is None:
            continue
        source = _origin_for_ip(req.get("clientIp"), index)
        req["sourceKey"] = source["key"]
        req["sourceLabel"] = source["label"]
        req["sourceKind"] = source["kind"]
        req["sourceNode"] = source.get("node", "")
        req["sourceNamespace"] = source.get("namespace", "")
        req["sourcePod"] = source.get("pod", "")
        req["sourceHost"] = source.get("host", "")
        requests.append(req)
    return requests


def _aggregate_origin_requests(requests, active=False):
    groups = {}
    for req in requests:
        group = groups.setdefault(req["sourceKey"], {
            "key": req["sourceKey"],
            "label": req["sourceLabel"],
            "kind": req["sourceKind"],
            "clientIp": req.get("clientIp", ""),
            "namespace": req.get("sourceNamespace", ""),
            "pod": req.get("sourcePod", ""),
            "node": req.get("sourceNode", ""),
            "host": req.get("sourceHost", ""),
            "requests": 0,
            "successes": 0,
            "failures": 0,
            "activeCount": 0,
            "inProgress": False,
            "phase": "",
            "elapsedMs": None,
            "startedEpochMs": 0,
            "lastEpochMs": 0,
            "lastTimestamp": "",
            "lastStatus": None,
            "lastModel": "",
            "lastUpstream": "",
            "lastDurationMs": None,
            "lastTools": [],
            "models": set(),
            "upstreams": set(),
            "tools": set(),
        })
        group["requests"] += 1
        if active:
            group["activeCount"] += 1
            if req.get("inProgress"):
                group["inProgress"] = True
            phase = str(req.get("phase") or "")
            if phase:
                group["phase"] = phase
            elapsed = req.get("elapsedMs")
            if elapsed is not None:
                group["elapsedMs"] = max(float(group.get("elapsedMs") or 0), float(elapsed))
            started = int(req.get("epochMs") or 0)
            if started and (not group["startedEpochMs"] or started < group["startedEpochMs"]):
                group["startedEpochMs"] = started
        else:
            status = req.get("status")
            if isinstance(status, int) and 200 <= status < 400:
                group["successes"] += 1
            elif status is not None:
                group["failures"] += 1
        if req.get("model"):
            group["models"].add(str(req["model"]))
        if req.get("upstream"):
            group["upstreams"].add(str(req["upstream"]))
        for tool in req.get("tools") or []:
            group["tools"].add(str(tool))
        seen = int(req.get("completedEpochMs") or req.get("epochMs") or 0)
        if seen >= int(group.get("lastEpochMs") or 0):
            group["lastEpochMs"] = seen
            group["lastTimestamp"] = str(req.get("timestamp") or "")
            group["lastStatus"] = req.get("status")
            group["lastModel"] = str(req.get("model") or "")
            group["lastUpstream"] = str(req.get("upstream") or "")
            group["lastDurationMs"] = req.get("durationMs")
            group["lastTools"] = list(req.get("tools") or [])
    entries = []
    for group in groups.values():
        group["models"] = sorted(group["models"])
        group["upstreams"] = sorted(group["upstreams"])
        group["tools"] = sorted(group["tools"])
        entries.append(group)
    entries.sort(key=lambda row: (int(row.get("lastEpochMs") or 0),
                                  int(row.get("requests") or 0)), reverse=True)
    return entries


def collect_origins(config, k8s, source_pods, router):
    """Group recent `/inspect` metadata and live in-flight calls by source."""
    inspect = router.get("inspect") if isinstance(router, dict) else None
    if not isinstance(inspect, dict):
        inspect = {
            "ok": False,
            "count": 0,
            "activeCount": 0,
            "error": str((router or {}).get("error") or "router inspect unavailable"),
            "entries": [],
            "active": [],
        }
    raw_entries = inspect.get("entries") if isinstance(inspect.get("entries"), list) else []
    raw_active = inspect.get("active") if isinstance(inspect.get("active"), list) else []
    index = _origin_index(k8s or {}, source_pods or {}, (config or {}).get("hosts") or {})
    requests = _origin_requests(raw_entries, index)
    active_requests = _origin_requests(raw_active, index)
    entries = _aggregate_origin_requests(requests)
    active_entries = _aggregate_origin_requests(active_requests, active=True)
    return {
        "ok": bool(inspect.get("ok")),
        "error": str(inspect.get("error") or ""),
        "count": len(entries),
        "requestCount": len(requests),
        "entries": entries,
        "requests": requests,
        "activeRequestCount": len(active_requests),
        "active": active_entries,
        "activeRequests": active_requests,
    }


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
# direct inference engine metrics
# --------------------------------------------------------------------------


def _engine_token(entry):
    """Read an engine bearer token from its configured token file.

    The token is used for the request header only and never included in the
    payload. Missing or unreadable files return empty so the engine degrades
    with its HTTP error instead of crashing the whole poll.
    """
    path = str((entry or {}).get("tokenFile") or "").strip()
    if not path:
        return ""
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _bounded_text(value, limit=160):
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _number(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _integer(value, default=None):
    if isinstance(value, bool) or value is None:
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _map_number(raw, source, target, out, as_int=False):
    value = _number(raw.get(source)) if isinstance(raw, dict) else None
    if value is None:
        return
    out[target] = int(value) if as_int else value


def _map_bool(raw, source, target, out):
    if isinstance(raw, dict) and isinstance(raw.get(source), bool):
        out[target] = raw[source]


def sanitize_engine_slots(raw):
    items = raw.get("slots")
    if not isinstance(items, list):
        live = raw.get("live")
        items = live.get("slots") if isinstance(live, dict) and isinstance(live.get("slots"), list) else []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        slot = _integer(item.get("slot"))
        if slot is None:
            continue
        clean = {"slot": max(0, min(4096, slot)),
                 "state": _bounded_text(item.get("state"), 24)}
        _map_number(item, "tok_s", "tokS", clean)
        _map_number(item, "generated", "generated", clean, as_int=True)
        _map_number(item, "elapsed_s", "elapsedS", clean)
        _map_number(item, "prompt_tokens", "promptTokens", clean, as_int=True)
        _map_number(item, "prompt_read", "promptRead", clean, as_int=True)
        _map_number(item, "held_tokens", "heldTokens", clean, as_int=True)
        out.append(clean)
        if len(out) >= ENGINE_MAX_SLOTS:
            break
    return out


def sanitize_engine_history(raw):
    source = raw.get("history") if isinstance(raw.get("history"), dict) else {}
    out = {}
    for src, dst in (("tok_s", "tokS"), ("gpu_util", "gpuUtil"),
                     ("gpu_mem_used", "gpuMemUsed"), ("gpu_power", "gpuPower"),
                     ("gpu_temp", "gpuTemp"), ("prefill_tok_s_mean", "prefillTokSMean")):
        values = source.get(src)
        if not isinstance(values, list):
            continue
        out[dst] = [_number(value) for value in values[-ENGINE_MAX_HISTORY:]]
    return out


def sanitize_engine_recent(raw):
    items = raw.get("requests")
    if not isinstance(items, list):
        return []
    out = []
    for item in items[:ENGINE_MAX_RECENT]:
        if not isinstance(item, dict):
            continue
        clean = {"finish": _bounded_text(item.get("finish"), 24)}
        for src, dst, as_int in (
            ("time", "time", False), ("duration_s", "durationS", False),
            ("prompt_tokens", "promptTokens", True), ("reused", "reused", True),
            ("output_tokens", "outputTokens", True),
            ("first_engine_token_s", "firstEngineTokenS", False),
            ("decode_tok_s", "decodeTokS", False), ("prompt_ms", "promptMs", False),
            ("decode_ms", "decodeMs", False),
            ("drafts_offered", "draftsOffered", True),
            ("drafts_accepted", "draftsAccepted", True),
            ("reasoning_recoveries", "reasoningRecoveries", True),
            ("reasoning_repeat_coverage", "reasoningRepeatCoverage", False),
        ):
            _map_number(item, src, dst, clean, as_int=as_int)
        out.append(clean)
    return out


def sanitize_engine_metrics(raw, name="", lane="", endpoint=""):
    """Reduce one engine /metrics payload to allowlisted, bounded fields.

    Request ids, prompt bodies, tokens and arbitrary extra keys are dropped at
    ingestion. The card and MCP tool only ever see this normalized shape.
    """
    raw = raw if isinstance(raw, dict) else {}
    eng = raw.get("engine") if isinstance(raw.get("engine"), dict) else {}
    live_raw = raw.get("live") if isinstance(raw.get("live"), dict) else {}
    totals_raw = raw.get("totals") if isinstance(raw.get("totals"), dict) else {}
    hw_raw = raw.get("hardware") if isinstance(raw.get("hardware"), dict) else {}
    static_raw = raw.get("hardware_static") if isinstance(raw.get("hardware_static"), dict) else {}
    cache_raw = raw.get("conversation_cache") if isinstance(raw.get("conversation_cache"), dict) else {}
    slots = sanitize_engine_slots(raw)

    live = {"state": _bounded_text(live_raw.get("state"), 32) or "unknown",
            "phase": _bounded_text(live_raw.get("phase"), 32)}
    for src, dst, as_int in (
        ("queued", "queued", True), ("running", "running", True),
        ("parallel", "parallel", True), ("waiting", "waiting", True),
        ("admitting", "admitting", True), ("outside_slots", "outsideSlots", True),
        ("tok_s", "tokS", False), ("tok_s_mean", "tokSMean", False),
        ("prefill_tok_s_mean", "prefillTokSMean", False),
        ("tok_s_window_s", "tokSWindowS", False),
        ("prompt_tokens", "promptTokens", True), ("prompt_read", "promptRead", True),
        ("prompt_total", "promptTotal", True), ("generated", "generated", True),
        ("max_tokens", "maxTokens", True), ("elapsed_s", "elapsedS", False),
        ("reused", "reused", True),
    ):
        _map_number(live_raw, src, dst, live, as_int=as_int)
    if live.get("running") is None:
        live["running"] = sum(1 for slot in slots if slot.get("state") in ("decoding", "reading"))
    if live.get("parallel") is None and slots:
        live["parallel"] = len(slots)

    totals = {}
    for src, dst, as_int in (
        ("since", "since", False), ("requests", "requests", True),
        ("prompt_tokens", "promptTokens", True), ("reused", "reused", True),
        ("output_tokens", "outputTokens", True), ("prompt_ms", "promptMs", False),
        ("wrapup_ms", "wrapupMs", False), ("decode_ms", "decodeMs", False),
        ("drafts_offered", "draftsOffered", True),
        ("drafts_accepted", "draftsAccepted", True),
        ("tool_calls_missing_required", "toolCallsMissingRequired", True),
    ):
        _map_number(totals_raw, src, dst, totals, as_int=as_int)

    hardware = {}
    for src, dst, as_int in (
        ("gpu_util", "gpuUtil", False), ("gpu_mem_used", "gpuMemUsed", False),
        ("gpu_mem_total", "gpuMemTotal", False), ("gpu_temp", "gpuTemp", False),
        ("gpu_power", "gpuPower", False), ("gpu_power_limit", "gpuPowerLimit", False),
        ("gpu_pcie_gen", "gpuPcieGen", True), ("gpu_pcie_gen_max", "gpuPcieGenMax", True),
        ("gpu_pcie_width", "gpuPcieWidth", True), ("gpu_pcie_width_max", "gpuPcieWidthMax", True),
        ("gpu_pcie_rx_mb", "gpuPcieRxMb", False), ("gpu_pcie_tx_mb", "gpuPcieTxMb", False),
        ("cpu", "cpu", False), ("ram_used", "ramUsed", False), ("ram_total", "ramTotal", False),
        ("disk_read_mb", "diskReadMb", False), ("disk_write_mb", "diskWriteMb", False),
        ("tok_s", "tokS", False), ("tok_s_mean", "tokSMean", False),
        ("prefill_tok_s_mean", "prefillTokSMean", False),
    ):
        _map_number(hw_raw, src, dst, hardware, as_int=as_int)
    _map_bool(hw_raw, "gpu_pcie_bottleneck", "gpuPcieBottleneck", hardware)
    for src, dst in (("gpu_name", "gpuName"), ("cpu_name", "cpuName")):
        value = _bounded_text(static_raw.get(src), 96)
        if value:
            hardware[dst] = value
    for src, dst in (("gpu_count", "gpuCount"), ("cores", "cores"), ("threads", "threads"),
                     ("sockets", "sockets"), ("numa_nodes", "numaNodes")):
        _map_number(static_raw, src, dst, hardware, as_int=True)

    cache = {}
    for src, dst in (("enabled", "enabled"), ("disk_on", "diskOn")):
        _map_bool(cache_raw, src, dst, cache)
    for src, dst, as_int in (
        ("budget_mib", "budgetMib", False), ("slots", "slots", True),
        ("requests", "requests", True), ("requests_reused", "requestsReused", True),
        ("reused_tokens", "reusedTokens", True), ("prompt_tokens", "promptTokens", True),
        ("disk_files", "diskFiles", True), ("disk_mib", "diskMib", False),
        ("disk_reads", "diskReads", True), ("disk_writes", "diskWrites", True),
        ("evictions", "evictions", True), ("restores", "restores", True),
        ("parks", "parks", True), ("refused_total", "refusedTotal", True),
    ):
        _map_number(cache_raw, src, dst, cache, as_int=as_int)

    engine = {"model": _bounded_text(eng.get("model") or raw.get("model"), 120)}
    for src, dst in (("version", "version"), ("kv", "kv"), ("cvec", "cvec"),
                     ("drafting", "drafting"), ("pcie_frac", "pcieFrac"),
                     ("vision_backend", "visionBackend")):
        value = _bounded_text(eng.get(src), 48)
        if value:
            engine[dst] = value
    for src, dst, as_int in (
        ("max_context", "maxContext", True), ("context", "context", True),
        ("kv_resident", "kvResident", True), ("expert_slots", "expertSlots", True),
        ("experts", "experts", True), ("expert_cache_mib", "expertCacheMib", False),
        ("spec", "spec", True), ("mtp_max", "mtpMax", True), ("lookup", "lookup", True),
        ("vram_free_mib", "vramFreeMib", True), ("prefill_cap", "prefillCap", True),
        ("prefill_stages", "prefillStages", True), ("batch_slots", "batchSlots", True),
        ("batch_groups", "batchGroups", True), ("slot_cache", "slotCache", True),
        ("pool_workers", "poolWorkers", True), ("gen", "gen", True),
    ):
        _map_number(eng, src, dst, engine, as_int=as_int)
    for src, dst in (("images", "images"), ("vision_loaded", "visionLoaded")):
        _map_bool(eng, src, dst, engine)

    return {
        "name": _bounded_text(name, 64) or endpoint,
        "lane": _bounded_text(lane, 64),
        "url": endpoint,
        "product": _bounded_text(raw.get("product"), 48),
        "productVersion": _bounded_text(raw.get("product_version"), 48),
        "engineTime": _number(raw.get("time")),
        "model": engine["model"],
        "live": live,
        "slots": slots,
        "totals": totals,
        "hardware": hardware,
        "cache": cache,
        "engine": engine,
        "history": sanitize_engine_history(raw),
        "recent": sanitize_engine_recent(raw),
    }


def collect_engines(entries):
    """Fetch each configured engine /metrics endpoint independently.

    One bad endpoint becomes an ok:false row with its error; the rest still
    load. Tokens are read from tokenFile at request time and are not emitted.
    """
    out = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip().rstrip("/")
        if not url:
            continue
        endpoint = url if url.endswith("/metrics") else url + "/metrics"
        name = str(entry.get("name") or "").strip() or endpoint
        lane = str(entry.get("lane") or "").strip()
        host = _bounded_text(str(entry.get("host") or "").strip(), 64)
        base = {"name": _bounded_text(name, 64), "lane": _bounded_text(lane, 64),
                "host": host, "url": endpoint, "ok": False, "error": "", "collectedAt": _now_ms(),
                "product": "", "productVersion": "", "engineTime": None, "model": "",
                "live": {}, "slots": [], "totals": {}, "hardware": {},
                "cache": {}, "engine": {}, "history": {}, "recent": []}
        try:
            raw = _get_json(endpoint, token=_engine_token(entry))
            if not isinstance(raw, dict):
                raise ValueError("engine metrics payload is not a JSON object")
            clean = sanitize_engine_metrics(raw, name=name, lane=lane, endpoint=endpoint)
            clean["ok"] = True
            clean["error"] = ""
            clean["host"] = host
            clean["collectedAt"] = _now_ms()
            out.append(clean)
        except Exception as exc:  # degrade one engine, never blank the fleet
            base["error"] = _bounded_text(exc, 160) or "engine metrics unavailable"
            base["collectedAt"] = _now_ms()
            out.append(base)
    return out


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------


def collect_ai_fleet(config):
    """Collect one AI fleet snapshot from a config dict.

    config shape: {routerUrls, routerTokenFile, clientTokenFile, namespaces,
    sourceNamespaces, modelDirs, hosts}. This is the single entry point used by
    both main() (standalone poll) and the MCP tool (in-process, config already
    loaded)."""
    router_urls = config.get("routerUrls") or (
        [os.environ["AI_FLEET_ROUTER_URL"].rstrip("/")]
        if os.environ.get("AI_FLEET_ROUTER_URL") else [])
    namespaces = config.get("namespaces") or []
    hosts = config.get("hosts") or {}
    model_dirs = config.get("modelDirs") or []

    router = collect_router(router_urls, _router_token(config), _client_token(config))
    raw_metrics = router.pop("_rawMetrics", None) if isinstance(router, dict) else None
    router_lanes = lanes_from(router)
    discovery_lanes = discovery_from(router, router_lanes)
    vm = collect_vm(config)
    apply_vm_to_lanes(router_lanes, discovery_lanes, vm)
    inference = collect_inference(config, router, raw_metrics)
    k8s = collect_k8s(namespaces)
    source_namespaces = config.get("sourceNamespaces") or []
    if source_namespaces and source_namespaces != namespaces:
        source_pods = collect_origin_pods(source_namespaces)
    else:
        source_pods = {"ok": True, "error": "", "pods": k8s.get("pods") or []}
    origins = collect_origins(config, k8s, source_pods, router)
    origins["indexError"] = str(source_pods.get("error") or "")
    gpus = collect_gpus(hosts)
    models = collect_models(model_dirs)
    engines = collect_engines(config.get("engineMetrics") or [])

    return {
        "initialized": True,
        "generatedAt": _now_ms(),
        "router": router,
        "lanes": router_lanes,
        "discoveryLanes": discovery_lanes,
        "vm": vm,
        "inference": inference,
        "engines": engines,
        "origins": origins,
        "k8s": k8s,
        "gpus": gpus,
        "models": models,
    }


def collect_live(config):
    """Fast live tier: router health + /metrics, rolling inference, engines."""
    router_urls = config.get("routerUrls") or (
        [os.environ["AI_FLEET_ROUTER_URL"].rstrip("/")]
        if os.environ.get("AI_FLEET_ROUTER_URL") else [])
    router = collect_router(router_urls, _router_token(config), _client_token(config), live=True)
    raw_metrics = router.pop("_rawMetrics", None) if isinstance(router, dict) else None
    inference = collect_inference(config, router, raw_metrics)
    engines = collect_engines(config.get("engineMetrics") or [])
    return {
        "initialized": True,
        "live": True,
        "generatedAt": _now_ms(),
        "router": router,
        "inference": inference,
        "engines": engines,
    }


def _cache_enabled():
    return (os.environ.get("AI_FLEET_NO_CACHE") != "1"
            and os.environ.get("MINERS_NO_CACHE") != "1")


def _cache_paths(mode, cache_dir=None):
    override = os.environ.get("AI_FLEET_CACHE_DIR")
    if override:
        base = Path(override).expanduser()
    else:
        configured = str(cache_dir or "").strip()
        base = (Path(configured).expanduser() if configured
                else Path.home() / ".cache" / "reverb-miner-manager")
    return base / ("ai-fleet-%s.json" % mode), base / ("ai-fleet-%s.lock" % mode)


def _cache_text(path, max_age, born_after=None):
    """Read a fresh, valid cache file; None when missing, stale or corrupt."""
    try:
        mtime = path.stat().st_mtime
        if time.time() - mtime >= max_age:
            return None
        if born_after is not None and mtime < born_after:
            return None
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        json.loads(text)
    except ValueError:
        return None
    return text


def _try_lock(path):
    """Exclusive non-blocking lock; None when another collector holds it."""
    try:
        import fcntl
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def _write_cache(path, text):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


def cached_text(mode, compute, cache_dir=None):
    """Return compute()'s JSON text behind a per-mode shared cache.

    Every bar instance on every monitor polls at the same instant. One runs
    the collection (holding the mode lock) while the rest wait for its cache;
    a cache younger than the mode TTL is returned without touching the
    network. Separate locks per mode keep a 1 s full poll from blocking the
    live tick.
    """
    if not _cache_enabled():
        return compute()
    ttl = LIVE_CACHE_TTL_SECONDS if mode == "live" else FULL_CACHE_TTL_SECONDS
    cache_path, lock_path = _cache_paths(mode, cache_dir)
    cached = _cache_text(cache_path, ttl)
    if cached is not None:
        return cached
    started = time.time()
    lock = _try_lock(lock_path)
    if lock is None:
        deadline = started + SIBLING_WAIT_SECONDS
        while time.time() < deadline:
            time.sleep(0.1)
            cached = _cache_text(cache_path, ttl, born_after=started)
            if cached is not None:
                return cached
        return compute()
    try:
        cached = _cache_text(cache_path, ttl, born_after=started)
        if cached is not None:
            return cached
        text = compute()
        _write_cache(cache_path, text)
        return text
    finally:
        try:
            os.close(lock)
        except OSError:
            pass


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    live = "--live" in args
    config, config_path, config_error = _config()

    def compute():
        payload = collect_live(config) if live else collect_ai_fleet(config)
        payload["configPath"] = config_path
        payload["configError"] = config_error
        return json.dumps(payload, separators=(",", ":"))

    text = cached_text("live" if live else "full", compute, config.get("cacheDir"))
    sys.stdout.write(text)
    sys.stdout.write("\n")
    return 0


def _now_ms():
    return int(time.time() * 1000)


if __name__ == "__main__":
    sys.exit(main())