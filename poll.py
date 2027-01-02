#!/usr/bin/env python3
"""Poll every configured miner and print one display-ready JSON record.

The shell panel does no discovery and no flattening of its own: this script
emits a flat `miners` list, per-host rollups, and fleet totals, so the QML
delegates bind straight to it. It also carries the GPU view — `gpus`, `workloads`,
`k8s`, and `models` — produced read-only by gpu.py.

Every host, miner, namespace, endpoint, and path comes from the user's
Reverb Miner Manager JSON config (`--config`, $REVERB_MINER_MANAGER_CONFIG, or
~/.config/reverb-miner-manager/config.json). Unit names are DATA in that file,
never derived from a port.

Hosts may declare `source: "api"`, `source: "collector"`, or use the ssh
fallback. Collector payloads are validated before use; a failed validation
falls back to ssh. Some miner builds report power_w: null; when the miner API
has no power, fall back to nvidia-smi when available.

The optional `strata` section adds one OpenAI-compatible inference endpoint
per configured host, probed directly by host IP (`GET /v1/models`) — an
additive section that reports its own degradation and never takes the miners
down with it.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

HOST_NAME = socket.gethostname().split(".")[0]


def is_local(name, config):
    """An entry marked `local` is read locally ONLY on the host it names.

    The widget runs on more than one machine (alpha and beta): on beta,
    alpha is remote and must be read over its ssh alias.
    """
    return bool(config.get("local")) and name in (HOST_NAME, "local", "localhost")

# SSH_OPTIONS (with the mux path and timeouts) lives in fleet.py now — gpu.py
# shares it, so the master connections are reused across both probes.

# The fleet definition lives in fleet.py so poll.py and miner-control cannot
# drift apart on unit names — two copies of these strings is how a pause ends
# up targeting a unit that does not exist.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import (  # noqa: E402
    FLEET, SSH_OPTIONS, SSH_BASIC_OPTIONS, AI_WORKLOADS, switch_siblings, K8S,
    TELEMETRY, PATHS, DEFAULTS, STATE_MACHINES, TIMEOUTS, STRATA,
)
import gpu  # noqa: E402
import state as state_mod  # noqa: E402

TIMEOUT_SECONDS = float(TIMEOUTS.get("http_seconds") or 3)
SSH_TIMEOUT_SECONDS = float(TIMEOUTS.get("ssh_seconds") or 25)
GPU_SSH_TIMEOUT_SECONDS = float(TIMEOUTS.get("gpu_ssh_seconds") or 30)


_KEY_CFG = K8S.get("miner_api_key") or {}
_KEY_ENV = str(_KEY_CFG.get("env") or "MINER_API_KEY")
MINER_API_KEY = os.environ.get(_KEY_ENV, "")
_MINER_API_KEY_FROM_K8S = None
_MINER_API_KEY_LOCK = threading.Lock()
_BROKER_CFG = K8S.get("broker") or {}
_GPU_PREFIX = str(_BROKER_CFG.get("gpu_prefix") or "")


def _expand(value):
    return os.path.expanduser(str(value or ""))


def _gpu_api_path(config=None):
    if isinstance(config, dict) and config.get("apiPath"):
        return str(config["apiPath"])
    return str(DEFAULTS.get("gpuApiPath") or "/summary")


def _k8s_namespaces(namespaces=None):
    raw = namespaces if namespaces else (K8S.get("namespaces") or [])
    return tuple(dict.fromkeys(str(n) for n in raw if n))


def _k8s_miner_api_key():
    """Read the miner API key from a configured Kubernetes Secret (read-only).

    Configure `k8s.miner_api_key.secret_namespace`, `secret_name`, and
    `secret_key`. The value is cached for this poll only and never logged.
    Returns "" when the config fields are empty, kubectl is unavailable, or
    the Secret cannot be read.
    """
    global _MINER_API_KEY_FROM_K8S
    if _MINER_API_KEY_FROM_K8S is not None:
        return _MINER_API_KEY_FROM_K8S
    with _MINER_API_KEY_LOCK:
        if _MINER_API_KEY_FROM_K8S is not None:
            return _MINER_API_KEY_FROM_K8S
        key = ""
        kubectl = kubectl_bin()
        secret_ns = str(_KEY_CFG.get("secret_namespace") or K8S.get("namespace") or "")
        secret_name = str(_KEY_CFG.get("secret_name") or "")
        secret_key = str(_KEY_CFG.get("secret_key") or "api-key")
        if kubectl and secret_ns and secret_name:
            env = dict(os.environ)
            env.setdefault("KUBECONFIG", _expand(K8S.get("kubeconfig") or "~/.kube/config"))

            def _read(server=None):
                command = [kubectl]
                if server:
                    command += ["--server", "https://%s" % server]
                command += ["-n", secret_ns, "get", "secret", secret_name,
                            "-o", "json", "--request-timeout=4s"]
                try:
                    completed = subprocess.run(
                        command, capture_output=True, text=True,
                        timeout=5, check=False, env=env,
                    )
                except Exception:  # noqa: BLE001 - timeout/OSError reads as no key
                    return ""
                if completed.returncode != 0:
                    return ""
                try:
                    data = (json.loads(completed.stdout) or {}).get("data") or {}
                    encoded = data.get(secret_key) or ""
                    if isinstance(encoded, str) and encoded:
                        return base64.b64decode(encoded).decode("utf-8").strip()
                except Exception:  # noqa: BLE001 - malformed Secret reads as no key
                    return ""
                return ""

            key = _read()
            if not key:
                # A stalled pinned endpoint must not make the SSH probe send
                # no API key (401 -> row looks inactive). Retry through the
                # configured peer apiservers, same as the deployment read.
                for endpoint in _load_k8s_endpoints():
                    if not _k8s_endpoints_alive(endpoint):
                        continue
                    key = _read(server=endpoint)
                    if key:
                        break
        _MINER_API_KEY_FROM_K8S = key
        return key


def query_miner(ip, port):
    """Read one miner's summary API over the network. None when unreachable."""
    api_path = _gpu_api_path()
    key = MINER_API_KEY or _k8s_miner_api_key()
    if key:
        try:
            request = urllib.request.Request(
                f"http://{ip}:{port}{api_path}",
                headers={
                    "Accept": "application/json",
                    "X-API-Key": key,
                },
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode())
        except Exception:
            pass
    # Retry without auth for miners that don't require it.
    try:
        request = urllib.request.Request(
            f"http://{ip}:{port}{api_path}",
            headers={"Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode())
    except Exception:
        return None


def query_host_api_direct(config):
    """Read a host's miner APIs directly by host IP (source=api).

    Hosts whose miners listen on a routable interface can be read without SSH
    or a collector. Returns {port: summary} or None when unreachable.
    """
    ip = config.get("ip")
    if not ip:
        return None
    summaries = {}
    for miner in config.get("miners") or []:
        port = miner.get("port")
        if not isinstance(port, int):
            continue
        summary = query_miner(ip, port)
        if isinstance(summary, dict):
            summaries[port] = summary
    return summaries or None


def _powershell_command(script):
    """Wrap a PowerShell script so the remote shell cannot expand its variables."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell -NoProfile -EncodedCommand {encoded}"


def _windows_summary_expression(nssm, service, port, api_path):
    """PowerShell expression for one miner summary with the host's API key.

    peakminer accepts `X-API-Key`, not `Authorization: Bearer`. The key is
    read from the service's own command line on the host; no `$` variables are
    needed. The timeout is config-driven through `timeouts.http_seconds`.
    """
    timeout = max(1, int(round(TIMEOUT_SECONDS)))
    quoted = str(nssm).replace("'", "''")
    return (
        "(Invoke-WebRequest -UseBasicParsing "
        f"-TimeoutSec {timeout} -Headers @{{'X-API-Key' = "
        f"[regex]::Match((& '{quoted}' get {service} AppParameters), "
        "'--api-key\\s+(\\S+)').Groups[1].Value} "
        f"-Uri 'http://127.0.0.1:{port}{api_path}').Content"
    )


def windows_summary_command(config, miner):
    """One ssh command that prints one miner summary with a port marker."""
    port = miner["port"]
    nssm = config.get("nssmPath")
    service = str(miner.get("unit") or "")
    api_path = _gpu_api_path(config)
    if nssm and re.fullmatch(r"[A-Za-z0-9._-]+", service):
        content = _windows_summary_expression(nssm, service, port, api_path)
    else:
        timeout = max(1, int(round(TIMEOUT_SECONDS)))
        content = (
            "(Invoke-WebRequest -UseBasicParsing "
            f"-TimeoutSec {timeout} -Uri 'http://127.0.0.1:{port}{api_path}').Content"
        )
    script = (
        f"$c=({content}); "
        f"Write-Output ('MINER {port} ' + ($c -replace '\\s+',' '))"
    )
    return _powershell_command(script)

def normalize_cpu_summary(summary):
    """Map an SRBMiner CPU payload onto the xmrig-shaped fields the row reads.

    win-b's `legacy-cpu-miner` is SRBMiner 3.9.0 (port 12000), not xmrig. Its
    JSON has no gpus[] and no xmrig* keys, so the row used to read offline
    while 12 threads hashed. The values are copied verbatim; nothing is
    invented when the payload lacks them.
    """
    if not isinstance(summary, dict) or summary.get("gpus"):
        return summary
    algorithms = summary.get("algorithms")
    if not isinstance(algorithms, list) or not algorithms:
        return summary
    algorithm = algorithms[0] if isinstance(algorithms[0], dict) else {}
    hashrate = algorithm.get("hashrate") if isinstance(algorithm.get("hashrate"), dict) else {}
    shares = algorithm.get("shares") if isinstance(algorithm.get("shares"), dict) else {}
    pool = algorithm.get("pool") if isinstance(algorithm.get("pool"), dict) else {}
    cpu_devices = summary.get("cpu_devices") if isinstance(summary.get("cpu_devices"), list) else []
    cpu0 = cpu_devices[0] if cpu_devices and isinstance(cpu_devices[0], dict) else {}
    normalized = dict(summary)
    normalized["xmrigOnline"] = True
    normalized["xmrigHashrate"] = number(hashrate.get("1min") or hashrate.get("15min") or hashrate.get("1hr"), 0)
    normalized["xmrigShares"] = number(shares.get("accepted"), 0)
    normalized["xmrigSharesTotal"] = number(shares.get("total"), 0)
    normalized["xmrigAlgo"] = str(algorithm.get("name") or "")
    normalized["xmrigPool"] = str(pool.get("pool") or "")
    normalized["xmrigCpu"] = str(cpu0.get("model") or "")
    return normalized


API_TIMEOUT_SECONDS = float(TIMEOUTS.get("api_seconds") or 8)


def api_request(config, method, path, body=None):
    """One HTTP call to the configured manager fleet API.

    When a host config sets `api` (and optional `apiToken`), the manager owns
    the miner APIs and is the surface that can both read and control them.
    Returns the JSON object, or None when the rig cannot be reached.
    """
    base = str(config.get("api") or "").rstrip("/")
    if not base:
        return None
    payload = None
    headers = {"Accept": "application/json"}
    token = str(config.get("apiToken") or "")
    if token:
        headers["X-Api-Key"] = token
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        f"{base}{path}", data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=API_TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - unreachable is a row state, not a crash
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def summary_from_data(data):
    """Rebuild a peakminer-shaped summary from the manager's MinerData.

    When the rig's API answers but the manager cannot keep the verbatim body
    (win-a's manager still held a 401 at the time of writing), `data` is the
    same numbers the manager already parsed. A card row that says offline
    against a hashing miner is worse than a row built from parsed data.
    """
    if not isinstance(data, dict):
        return None
    cards = data.get("Cards") or data.get("cards") or []
    hashrate = data.get("hashrate") or data.get("Hashrate") or {}
    min1 = number(hashrate.get("1min"), 0) if isinstance(hashrate, dict) else 0
    gpus = []
    for card in cards if isinstance(cards, list) else []:
        if not isinstance(card, dict):
            continue
        gpus.append({
            "id": card.get("Id", card.get("id", 0)),
            "name": card.get("Name", card.get("name", "GPU")),
            "hashrate": number(card.get("Hashrate", card.get("hashrate")), 0),
            "temperature_c": number(card.get("TempC", card.get("tempC")), None),
            "fan_pct": number(card.get("FanPct", card.get("fanPct")), None),
            "utilization_pct": number(card.get("UtilPct", card.get("utilPct")), None),
            "power_w": number(card.get("PowerW", card.get("powerW")), None),
        })
    if not gpus and min1 <= 0:
        return None
    return {"hashrate": min1, "gpus": gpus}


def query_host_api(config):
    """Read a rig through the manager API and reshape its raw miner JSON."""
    status = api_request(config, "GET", "/v1/status")
    if not isinstance(status, dict):
        return None
    miner_ports = [miner["port"] for miner in config.get("miners") or []
                   if isinstance(miner.get("port"), int)]
    ports = set(miner_ports)
    aux = config.get("auxPorts") or (miner_ports[1:2] if len(miner_ports) > 1 else [])
    gpu_port = min(ports) if ports else None
    cpu_port = aux[0] if aux else None
    results = {}
    for slot, port in (("gpu", gpu_port), ("cpu", cpu_port)):
        entry = status.get(slot)
        if not isinstance(entry, dict) or not isinstance(port, int):
            continue
        raw = entry.get("raw")
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                parsed = None
        if parsed is None:
            parsed = summary_from_data(entry.get("data"))
        if parsed is None:
            continue
        results[port] = (
            normalize_cpu_summary(parsed) if slot == "cpu" else parsed
        )
    return results or None


def query_host_over_ssh(config):
    """Read every miner on a remote host in ONE ssh connection.

    The miner APIs listen on 127.0.0.1 only, so they are unreachable from here
    no matter what the firewall says — the summary has to be fetched on the host
    itself. One connection per host keeps sshd's MaxStartups from throttling us.

    Linux hosts use the cluster miner API key (MINER_API_KEY or the configured
    k8s Secret) with `X-API-Key`. The script goes over ssh stdin so the key is
    never part of the ssh or remote-shell command line. Returns
    {port: summary-or-None}, or {} when the host cannot be reached.
    """
    ports = [miner["port"] for miner in config["miners"]]
    if not ports or not shutil.which("ssh"):
        return None

    api_path = _gpu_api_path(config)
    # Windows hosts run PowerShell as their SSH shell, where `curl` is an
    # alias for `Invoke-WebRequest` and fails. Wrap curl.exe in cmd /c so
    # it always runs the real binary regardless of shell.
    is_windows = config.get("platform") == "windows"
    if is_windows:
        script = "; ".join(
            windows_summary_command(config, miner) for miner in config["miners"]
        )
    else:
        key = MINER_API_KEY or _k8s_miner_api_key()
        headers = f" -H {shlex.quote('X-API-Key: ' + key)}" if key else ""
        script = "; ".join(
            f'printf "MINER %s %s\\n" {port} '
            f'"$(curl -s --max-time 3{headers} http://127.0.0.1:{port}{api_path} | tr -d "\\n\")"'
            for port in ports
        )

    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    try:
        completed = subprocess.run(
            ["ssh", *SSH_OPTIONS, "-o", "ControlMaster=no", "-o", "ControlPath=none",
             target, script if is_windows else "sh -s"],
            input=None if is_windows else script,
            capture_output=True,
            text=True,
            timeout=SSH_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None  # ssh never completed: the host, not its miner, is down

    if completed.returncode == 255:
        # ssh's own convention: 255 is the connection/auth layer failing. The
        # remote command's exit codes (curl's 7 when a miner port is closed,
        # say) pass through unchanged and still prove the host is up.
        return None

    results = {}
    stdout_lines = (completed.stdout or "").splitlines()

    if is_windows:
        for line in stdout_lines:
            line = line.strip()
            if not line.startswith("MINER "):
                continue
            parts = line.split(" ", 2)
            if len(parts) < 2:
                continue
            try:
                port = int(parts[1])
            except ValueError:
                continue
            try:
                results[port] = normalize_cpu_summary(
                    json.loads(parts[2]) if len(parts) == 3 else None
                )
            except json.JSONDecodeError:
                results[port] = None
        return results

    for line in stdout_lines:
        if not line.startswith("MINER "):
            continue
        parts = line.split(" ", 2)
        if len(parts) < 3:
            continue
        try:
            port = int(parts[1])
        except ValueError:
            continue
        payload = parts[2].strip()
        if not payload:
            results[port] = None
            continue
        try:
            results[port] = json.loads(payload)
        except json.JSONDecodeError:
            results[port] = None
    return results


def _ssh_ok(config):
    """True when one trivial command runs over ssh (reachability only)."""
    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    try:
        completed = subprocess.run(
            ["ssh", *SSH_OPTIONS, target, "echo KR-OK"],
            capture_output=True,
            text=True,
            timeout=SSH_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    return completed.returncode == 0


# ---------------------------------------------------------------------------
# Read-only Windows collector (windows-collector-contract.md §4/§5).
#
# win-a is virus-quarantined: everything it emits is UNTRUSTED input. Every
# rule below exists because of that, and none of it may be relaxed:
#   * the body is capped at 256 KB and the response must be 200, no redirect
#   * collector.host must be THIS host and collector.readonly must be true
#   * JSON types are checked (a string where a number belongs rejects the body)
#   * numbers are clamped to physical ranges, null stays null
#   * strings are truncated to 64 chars with control characters stripped
#   * miners is limited to the ports the host profile declares
# A body that fails any rule is a FAILED PROBE — the caller falls back to the
# ssh read. Nothing here ever reaches a shell, a file path, or a unit name.
# ---------------------------------------------------------------------------

COLLECTOR_MAX_BYTES = 256 * 1024  # response cap (contract §4/§5)
COLLECTOR_TIMEOUT_SECONDS = 2.5   # per-request budget when the profile has none
COLLECTOR_MAX_STRING = 64         # string truncation cap (contract §5)
COLLECTOR_MAX_DEPTH = 12          # nested payloads deeper than this are rejected
# Physical ranges (contract §5). Values arrive hostile: out-of-range numbers
# are CLAMPED into the range, wrong types are rejected, null stays null.
COLLECTOR_NUMBER_RANGES = {
    "temp_c": (0.0, 120.0),
    "fan_pct": (0.0, 100.0),
    "power_w": (0.0, 600.0),
    "power_limit_w": (0.0, 600.0),
    "util_pct": (0.0, 100.0),
    "clocks_sm_mhz": (0.0, 12000.0),
    "vram_used_mb": (0.0, 10 ** 7),
    "vram_total_mb": (0.0, 10 ** 7),
}
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def declared_ports(config):
    """Every port this host's profile declares: its row miners plus the
    auxiliary APIs its probe consumes (the kryptex rig's CPU xmrig)."""
    ports = {miner["port"] for miner in config.get("miners") or []}
    ports.update(config.get("auxPorts") or [])
    return ports


def _clean_text(value):
    """One string out of a hostile payload: control chars stripped, capped."""
    if not isinstance(value, str):
        return ""
    return CONTROL_CHARACTERS.sub("", value[: COLLECTOR_MAX_STRING * 4])[:COLLECTOR_MAX_STRING]


def _clean_number(value):
    """JSON null -> None; a finite number -> float; anything else -> ValueError."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("not a number")
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError("not a finite number")
    return result


def _sanitize_collector_tree(value, depth=0):
    """Strip control characters + truncate every string in a payload tree.

    Structure and numbers ride through untouched — `miners.<port>` stays the
    miner API's JSON, verbatim, minus the strings a hostile host could weaponise.
    """
    if depth > COLLECTOR_MAX_DEPTH:
        raise ValueError("payload nested too deep")
    if isinstance(value, str):
        return _clean_text(value)
    if isinstance(value, list):
        return [_sanitize_collector_tree(item, depth + 1) for item in value]
    if isinstance(value, dict):
        return {
            (_clean_text(key) if isinstance(key, str) else str(key)):
                _sanitize_collector_tree(item, depth + 1)
            for key, item in value.items()
        }
    return value


def validate_collector_payload(host, config, payload):
    """Contract §5 validation. Returns the normalized payload, or None.

    None means an untrusted host's body failed the rules — a failed probe,
    never data. Unknown top-level keys are dropped; `miners` keeps only the
    ports this host's profile declares.
    """
    if not isinstance(payload, dict):
        return None
    collector = payload.get("collector")
    if not isinstance(collector, dict):
        return None
    if _clean_text(collector.get("host")) != host:
        return None  # a different host's answer is not this host's data
    if collector.get("readonly") is not True:
        return None  # a collector claiming write access breaks the contract
    platform = collector.get("platform")
    if platform is not None and _clean_text(platform) != str(config.get("platform") or "windows"):
        return None

    declared = declared_ports(config)

    raw_miners = payload.get("miners")
    if raw_miners is None:
        raw_miners = {}
    elif not isinstance(raw_miners, dict):
        return None
    miners = {}
    for key, summary in raw_miners.items():
        if not isinstance(key, str) or not key.isdigit() or int(key) not in declared:
            continue  # only the ports the profile declares
        if not isinstance(summary, dict):
            return None
        miners[int(key)] = _sanitize_collector_tree(summary)

    raw_gpus = payload.get("gpus")
    if raw_gpus is None:
        raw_gpus = []
    elif not isinstance(raw_gpus, list):
        return None
    gpus = []
    for entry in raw_gpus:
        if not isinstance(entry, dict):
            return None
        index = entry.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            return None
        try:
            gpu = {"index": index, "name": _clean_text(entry.get("name"))}
            for key, (low, high) in COLLECTOR_NUMBER_RANGES.items():
                value = _clean_number(entry.get(key))
                gpu[key] = None if value is None else min(max(value, low), high)
        except ValueError:
            return None
        gpus.append(gpu)

    raw_session = payload.get("session")
    session = {"active": False, "user": None, "idle_seconds": None, "state": ""}
    if raw_session is not None:
        if not isinstance(raw_session, dict):
            return None
        active = raw_session.get("active")
        idle = raw_session.get("idle_seconds")
        user = raw_session.get("user")
        state = raw_session.get("state")
        if active is not None and not isinstance(active, bool):
            return None
        if idle is not None and (isinstance(idle, bool) or not isinstance(idle, (int, float))):
            return None
        if user is not None and not isinstance(user, str):
            return None
        if state is not None and not isinstance(state, str):
            return None
        session = {
            "active": active is True,
            "user": _clean_text(user) if user else None,
            "idle_seconds": None if idle is None else min(max(float(idle), 0.0), 10 ** 9),
            "state": _clean_text(state),
        }

    raw_errors = payload.get("errors")
    errors = []
    if raw_errors is not None:
        if not isinstance(raw_errors, list) or any(not isinstance(item, str) for item in raw_errors):
            return None
        errors = [_clean_text(item) for item in raw_errors[:16]]

    return {
        "collector": {
            "host": host,
            "readonly": True,
            "platform": _clean_text(platform),
            "ts": _clean_text(collector.get("ts")),
        },
        "gpus": gpus,
        "miners": miners,
        "session": session,
        "errors": errors,
    }


def fetch_collector_status(url, timeout):
    """GET one collector status.json under the §4 caps. None on any failure.

    A redirect is refused (a hostile host must not aim this probe at another
    service), a body over the cap is refused rather than truncated, and a
    non-200 or unparsable body is refused. Never raises, never partial.
    """
    try:
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if getattr(response, "status", 0) != 200:
                return None
            if response.geturl() != url:
                return None
            raw = response.read(COLLECTOR_MAX_BYTES + 1)
    except Exception:
        return None
    if len(raw) > COLLECTOR_MAX_BYTES:
        return None
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return payload if isinstance(payload, dict) else None


def session_text(session):
    """'in use' / 'idle 42m' / 'none' — the Windows rows' session fact (§5)."""
    if not isinstance(session, dict):
        return ""
    if session.get("active") is True:
        return "in use"
    idle = number(session.get("idle_seconds"), None)
    if idle is not None and idle > 0:
        if idle < 90:
            return f"idle {round(idle)}s"
        if idle < 5400:
            return f"idle {round(idle / 60)}m"
        return f"idle {round(idle / 3600)}h"
    state = str(session.get("state") or "").lower()
    if state.startswith("disc"):
        return "none"
    return ""


def collector_summaries(config, payload):
    """Summaries + extras from a VALIDATED collector payload.

    Handed to the SAME builders the ssh path uses — no parser fork: a
    peakminer host's verbatim `miners.<port>` JSON *is* what its ssh read
    returns, and the Kryptex rig goes through kryptex_summary(). `extras`
    carries the collector-only facts the rows may show (the nvidia-smi power
    fallback list, the user-session text).
    """
    miners = payload["miners"]
    if config.get("kind") == "kryptex":
        port = config["miners"][0]["port"]
        aux = next(iter(config.get("auxPorts") or []), None)
        gpu0 = payload["gpus"][0] if payload["gpus"] else {}
        # TWO records, exactly like query_kryptex_rig(): the GPU lane on the
        # peakminer/SRB port and the CPU lane on the aux xmrig port. Returning
        # only the GPU half (as this used to) made the collector transport drop
        # the CPU row that the ssh transport still showed.
        summaries = kryptex_summary(
            port,
            normalize_peakminer_summary(miners.get(port)),
            None,
            number(gpu0.get("power_w"), None),
            gpu0.get("util_pct"),
        )
        if aux:
            summaries.update(kryptex_summary(aux, None, miners.get(aux), None, None))
    else:
        summaries = {
            miner["port"]: miners[miner["port"]]
            for miner in config["miners"]
            if miner["port"] in miners
        }

    power_by_index = {}
    for gpu in payload["gpus"]:
        power = number(gpu.get("power_w"), None)
        if power is not None:
            power_by_index[gpu["index"]] = power
    gpu_power = [
        power_by_index.get(index, 0.0)
        for index in range(max(power_by_index, default=-1) + 1)
    ]
    return summaries, {
        "gpuPower": gpu_power,
        "sessionText": session_text(payload["session"]),
    }


def query_collector(host, config):
    """One host's collector read. (summaries, extras) or None (failed probe).

    Every failure mode — timeout, non-200, oversized body, invalid JSON, a
    payload that fails §5 validation, or a payload shape that trips a parser —
    is a FAILED PROBE: the caller falls back to the ssh read.
    """
    if config.get("source") != "collector":
        return None
    collector = config.get("collector") or {}
    url = collector.get("url")
    if not url:
        return None
    timeout = number(collector.get("timeout"), COLLECTOR_TIMEOUT_SECONDS)
    try:
        payload = fetch_collector_status(url, timeout)
        if payload is None:
            return None
        payload = validate_collector_payload(host, config, payload)
        if payload is None:
            return None
        return collector_summaries(config, payload)
    except Exception:  # noqa: BLE001 - a hostile body must never take the poll down
        return None


def probe_host(name, config, extras_sink=None):
    """One host's summaries: direct API, collector, then the ssh read.

    `source: "api"` reads the k3s hostNetwork /summary directly by host IP
    (WSL nodes). Fallback order after that is contract §5: collector first;
    on ANY failure the ssh probe; when both fail the host reads as offline.
    """
    if config.get("source") == "api":
        direct = query_host_api_direct(config)
        if direct:
            return direct
    if config.get("source") == "collector":
        collected = query_collector(name, config)
        if collected is not None:
            summaries, extras = collected
            declared = {miner["port"] for miner in config["miners"]}
            if summaries and declared & set(summaries):
                if extras_sink is not None:
                    extras_sink[name] = extras
                return summaries
            # A payload that VALIDATED but carries none of this host's declared
            # ports is a collector failure, not an empty host — its `errors`
            # said so (win-a 2026-12-01: a broken mask left miners:{} while the
            # card hashed at 100% util, and the row read as no-miner). Nothing
            # from such a payload is used, not even the session text.
    return query_host_over_ssh(config)


# The metrics broker. miner-telemetry (a DaemonSet on beta/gamma, plus the
# beta -> alpha remote-pull unit) feeds VictoriaMetrics; reading the broker
# means no ssh fan-out from every bar for the hosts it covers. operator's rule:
# use the proper data pipeline, ssh is only for what the broker does not cover
# (the two Windows boxes).
VM_QUERY_URL = str(TELEMETRY.get("query_url") or "")
VM_FRESH_SECONDS = float(TELEMETRY.get("fresh_seconds") or 0)
VM_METRICS = list(TELEMETRY.get("metrics") or [])


def query_vm_summaries():
    """Read every telemetry-covered miner in ONE configured metrics query.

    Returns {(host, port): summary} for series fresh within VM_FRESH_SECONDS.
    An empty URL, missing metrics, or an unreachable server returns {} so the
    caller falls through to the ssh/local path.
    """
    if not VM_QUERY_URL or not VM_METRICS:
        return {}
    context = None if TELEMETRY.get("verify_tls") else ssl._create_unverified_context()
    # One label-match query, NOT `metric or metric`: MetricsQL's `or` drops
    # right-side series whose labels (ignoring __name__) collide with a
    # left-side one — miner_gpu_* share their label set, so `or` returned a
    # fraction of the metrics. The regex keeps every series and its name.
    selector = '{__name__=~"%s"}' % "|".join(VM_METRICS)
    url = f"{VM_QUERY_URL}?query={urllib.parse.quote(selector)}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=6, context=context) as response:
        payload = json.loads(response.read().decode())

    now = time.time()
    per_instance = {}
    for series in (payload.get("data") or {}).get("result") or []:
        try:
            timestamp = float(series["value"][0])
            value = float(series["value"][1])
        except (KeyError, IndexError, ValueError):
            continue
        if now - timestamp > VM_FRESH_SECONDS:
            continue  # stale sample: the collector, not the miner, is dead
        metric = series.get("metric") or {}
        instance = metric.get("instance") or ""
        if ":" not in instance:
            continue
        host, _, port_text = instance.rpartition(":")
        if not port_text.isdigit():
            continue
        port = int(port_text)
        entry = per_instance.setdefault(
            (host, port), {"device": {}, "gpus": {}, "model": metric.get("model", "")}
        )
        gpu = metric.get("gpu")
        if gpu is None:
            entry["device"][metric.get("__name__", "")] = value
        else:
            slot = entry["gpus"].setdefault(str(gpu), {})
            slot[metric.get("__name__", "")] = value
            slot.setdefault("__model", metric.get("model", ""))

    summaries = {}
    for (host, port), entry in per_instance.items():
        gpus = []
        for gpu_id, slot in sorted(entry["gpus"].items()):
            gpus.append({
                "id": int(gpu_id) if gpu_id.isdigit() else 0,
                "name": slot.get("__model") or entry.get("model", ""),
                "hashrate": number(slot.get("miner_gpu_hashrate_hs")),
                "power_w": number(slot.get("miner_gpu_power_watts")),
                "temperature_c": number(slot.get("miner_gpu_temperature_celsius")),
                "fan_pct": number(slot.get("miner_gpu_fan_percent")),
                "utilization_pct": number(slot.get("miner_gpu_utilization_percent")),
            })
        gpu_total = sum(gpu["hashrate"] for gpu in gpus)
        summaries[(host, port)] = {
            "hashrate": number(entry["device"].get("miner_hashrate_hs"), gpu_total),
            "power_w": number(entry["device"].get("miner_power_watts")),
            "share_rate_per_hour": number(entry["device"].get("miner_share_rate_per_hour")),
            "last_share_age_seconds": number(entry["device"].get("miner_last_share_age_seconds")),
            "gpus": gpus,
        }
    return summaries


def broker_covered(vm_summaries, deploy_replicas):
    """Hosts whose live (non-paused) ports all have fresh broker data.

    Returns {host: {port: summary}}. A host qualifies only as a whole: a
    partial answer would mix broker and ssh reads for one host, which is how
    a row ends up half-updated. Paused ports (replicas == 0) need no live
    data — the row renders from user intent alone.
    """
    covered = {}
    for host, config in FLEET.items():
        if not config["miners"]:
            continue
        live_ports = {}
        complete = True
        for miner in config["miners"]:
            k8s = miner.get("k8s") or {}
            if k8s and deploy_replicas.get(k8s.get("deploy", "")) == 0:
                continue  # paused: no live data required
            if (host, miner["port"]) in vm_summaries:
                vm_summary = vm_summaries[(host, miner["port"])]
                # A broker row that carries no GPU data (hashrate 0 and
                # empty gpus list) is not real telemetry — treat it as a
                # miss so the row falls through to the ssh/local probe
                # instead of rendering as inactive/0.
                if not (isinstance(vm_summary, dict) and (
                        vm_summary.get("gpus") or vm_summary.get("hashrate")
                )):
                    complete = False
                    continue
                live_ports[miner["port"]] = vm_summary
            else:
                complete = False
        if complete:
            covered[host] = live_ports
    return covered


KRYPTEX_THROTTLE_RATIO = 0.5  # 1min under half its sustained rate = throttled


def normalize_peakminer_summary(payload):
    """peakminer's /summary -> the shape kryptex_summary() consumes.

    BOTH transports call this: the ssh read (query_kryptex_rig) and the
    collector (collector_summaries) hand over the same verbatim body, so a row
    must not depend on which one answered. Skipping it on the collector path is
    how win-b's GPU row lost its hashrate and model (2026-12-01: passed in raw,
    so `algorithms[]` was absent and the row read 0 / "GPU").

    A body that already carries `algorithms` is SRB's own shape and is returned
    unchanged.
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("algorithms"):
        return payload
    gpu_devices = []
    for gpu in payload.get("gpus") or []:
        if not isinstance(gpu, dict):
            continue
        gpu_devices.append({
            "model": gpu.get("name", "GPU"),
            "temperature": gpu.get("temperature_c"),
            "fan_speed_percent": gpu.get("fan_pct"),
        })
    pool = payload.get("pool") if isinstance(payload.get("pool"), dict) else {}
    return {
        "algorithms": [{
            "hashrate": {"1min": payload.get("hashrate", 0)},
            "pool": {"wallet": pool.get("wallet", "")},
        }],
        "gpu_devices": gpu_devices,
        "miner_version": payload.get("version", ""),
        # The miner's OWN wattage: the collector's nvidia-smi read is null on
        # these boxes (instantaneous draw N/A) and the ssh path's Power Samples
        # average is not always there either, so the row uses this as its
        # fallback instead of showing 0 W on a card that is plainly drawing.
        "power_w": payload.get("power_w"),
        # Carried through so the row can show the last-share age.
        "last_share_at": payload.get("last_share_at"),
    }


def kryptex_summary(port, srb, xmrig, power, utilization):
    """The Kryptex row summary from verbatim miner API payloads.

    Shared by the ssh probe and the collector path — one parser, two
    transports, so a row cannot depend on which one answered. `srb` is
    SRBMiner's `/` JSON (None when the GPU miner is absent), `xmrig` its
    `/1/summary` or `/2/summary` JSON (None when the CPU miner is absent).

    Shape guards sit on every sub-object: on the collector path this JSON is
    hostile input (win-a is quarantined), so a wrong-shaped field degrades
    to "no reading" instead of turning into an exception.
    """
    if not isinstance(srb, dict):
        srb = None
    if not isinstance(xmrig, dict):
        xmrig = None
    xmrig_online = xmrig is not None

    algorithm = next(iter((srb or {}).get("algorithms") or []), {})
    if not isinstance(algorithm, dict):
        algorithm = {}
    hashrate = algorithm.get("hashrate")
    if not isinstance(hashrate, dict):
        hashrate = {}
    gpu_window = hashrate.get("gpu")
    gpu_window = gpu_window.get("total") if isinstance(gpu_window, dict) else None
    # srb is None when the Kryptex GPU miner is absent (win-b may run xmrig
    # only). Fall through with zeroed PRL figures so the xmrig readout still
    # populates.
    prl_hashrate = number(hashrate.get("1min") or hashrate.get("1hr") or gpu_window)
    gpu_stats = next(iter((srb or {}).get("gpu_devices") or []), {})
    if not isinstance(gpu_stats, dict):
        gpu_stats = {}

    model = str(gpu_stats.get("model") or "").replace("_", " ")
    name = " ".join(
        {"rtx": "RTX", "gtx": "GTX", "nvidia": "NVIDIA", "geforce": "GeForce"}.get(
            word.lower(), word.capitalize()
        )
        for word in model.split()
    ) or "GPU"

    # The SRB 1min/1hr/6hr windows: when the 1-minute figure has fallen to
    # half the sustained rate the miner is being THROTTLED — the gaming-rig
    # signal (the box's user is on it and the card is shared).
    windows = {}
    for key in ("1min", "1hr", "6hr"):
        value = number(hashrate.get(key), None)
        if value is not None:
            windows[key] = value
    sustained = windows.get("1hr") or windows.get("6hr") or 0.0
    short = windows.get("1min") or 0.0
    ratio = short / sustained if (short and sustained) else None
    throttled = ratio is not None and ratio < KRYPTEX_THROTTLE_RATIO

    xmr_hashrate = 0.0
    xmr_shares = 0
    xmr_shares_total = 0
    xmr_algo = ""
    xmr_pool = ""
    xmr_cpu = ""
    if xmrig:
        hashrate_block = xmrig.get("hashrate")
        totals = hashrate_block.get("total") if isinstance(hashrate_block, dict) else None
        if isinstance(totals, list) and len(totals) >= 2:
            xmr_hashrate = number(totals[1])  # 60-second average
        results = xmrig.get("results")
        if not isinstance(results, dict):
            results = {}
        connection = xmrig.get("connection")
        if not isinstance(connection, dict):
            connection = {}
        cpu = xmrig.get("cpu")
        if not isinstance(cpu, dict):
            cpu = {}
        xmr_shares = number(results.get("shares_good"))
        xmr_shares_total = number(results.get("shares_total"))
        xmr_algo = str(xmrig.get("algo") or "")
        xmr_pool = str(connection.get("pool") or "")
        cpu_brand = str(cpu.get("brand") or "").replace(" Processor", "")
        # "AMD Ryzen 9 5900X 12-Core Processor" -> "AMD Ryzen 9 5900X"
        xmr_cpu = " ".join(part for part in cpu_brand.split() if not part.endswith("-Core"))

    if utilization is None:
        utilization = 100.0 if prl_hashrate > 0 else 0.0

    # Card power when the host could read it, otherwise the miner's own
    # wattage — never 0 W just because nvidia-smi answered N/A.
    card_power = power if power else number((srb or {}).get("power_w"), None)

    return {
        port: {
            "version": f"kryptex-app {(srb or {}).get('miner_version', '')}".strip(),
            "hashrate": prl_hashrate,
            "gpus": [
                {
                    "id": 0,
                    "name": name,
                    "hashrate": prl_hashrate,
                    "temperature_c": gpu_stats.get("temperature"),
                    "fan_pct": gpu_stats.get("fan_speed_percent"),
                    "utilization_pct": utilization,
                    "power_w": card_power,
                }
            ] if srb else [],
            # Passed through to the record for the xmrig readout in the panel.
            "xmrigHashrate": xmr_hashrate,
            "xmrigShares": xmr_shares,
            "xmrigSharesTotal": xmr_shares_total,
            "xmrigAlgo": xmr_algo,
            "xmrigPool": xmr_pool,
            "xmrigCpu": xmr_cpu,
            "xmrigOnline": xmrig_online,
                        # The throttle signal and its windows ride the summary so the
            # record builder passes them through for both transports, and the
            # last accepted share's epoch lets the row show its age (peakminer
            # reports no share RATE).
            "srbWindows": windows,
            "throttled": throttled,
            "throttleRatio": ratio,
            "last_share_at": (srb or {}).get("last_share_at"),
        }
    }


def query_kryptex_rig(config):
    """Read a configured multi-miner Windows rig over one ssh session.

    Ports and API paths are read from the host profile. GPU summary, CPU
    summary, and nvidia-smi are gathered over ONE ssh session. Returns
    {gpu_port: summary, cpu_port: summary}, or None when unreachable.
    """
    gpu_port = config["miners"][0]["port"]
    aux = config.get("auxPorts") or []
    if aux:
        cpu_port = aux[0]
    elif len(config.get("miners") or []) > 1:
        cpu_port = config["miners"][1]["port"]
    else:
        cpu_port = None
    gpu_path = _gpu_api_path(config)
    cpu_path = str(config.get("cpuApiPath") or "/2/summary")

    # The local-only reads over one ssh session. SRB_END and XMR_END separate
    # the blocks: the GPU read prints JSON, nvidia-smi follows as text. The GPU
    # row reads peakminer, which answers 401 to a keyless curl, so use the same
    # host-side API-key expression as the fleet read when NSSM metadata exists.
    miners = config.get("miners") or []
    gpu_unit = str((miners[0].get("unit") if miners else "") or "")
    nssm = config.get("nssmPath")
    if nssm and re.fullmatch(r"[A-Za-z0-9._-]+", gpu_unit):
        gpu_script = (
            f"$c=({_windows_summary_expression(nssm, gpu_unit, gpu_port, gpu_path)}); "
            "Write-Output ($c -replace '\\s+',' ')"
        )
        gpu_read = _powershell_command(gpu_script)
    else:
        gpu_read = (
            f"cmd /c 'curl.exe -s --max-time 3 "
            f"http://127.0.0.1:{gpu_port}{gpu_path}'"
        )
    commands = [
        gpu_read,
        "echo SRB_END",
    ]
    if isinstance(cpu_port, int):
        commands.append(
            f"cmd /c 'curl.exe -s --max-time 3 -H \"Authorization: Bearer x\" "
            f"http://127.0.0.1:{cpu_port}{cpu_path}'"
        )
    commands.extend([
        "echo XMR_END",
        "nvidia-smi -q -d POWER",
        "nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits",
    ])
    script = "; ".join(commands)
    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    srb = None
    xmrig = None
    power = 0.0
    utilization = None
    # SSH options without ControlMaster: the legacy multi-command script can
    # break when run through a multiplexed ControlMaster connection.
    try:
        completed = subprocess.run(
            ["ssh", *SSH_BASIC_OPTIONS, target, script],
            capture_output=True,
            text=True,
            timeout=GPU_SSH_TIMEOUT_SECONDS,
            check=False,
        )
        stdout = completed.stdout or ""
        srb_part, _, rest = stdout.partition("SRB_END")
        xmr_part, _, nvidia_part = rest.partition("XMR_END")
        try:
            srb = json.loads(srb_part.strip())
        except (json.JSONDecodeError, ValueError):
            srb = None
        try:
            xmrig = json.loads(xmr_part.strip())
        except (json.JSONDecodeError, ValueError):
            xmrig = None
        powers = parse_nvidia_power(nvidia_part)
        if powers:
            power = powers[0]
        # The utilization CSV prints its bare number on the last line.
        tail = (nvidia_part or "").strip().splitlines()
        if tail and tail[-1].strip().isdigit():
            utilization = number(tail[-1].strip(), None)
    except (subprocess.TimeoutExpired, OSError):
        pass

    # If ssh failed entirely, the host is unreachable.
    if srb is None and xmrig is None and power == 0.0 and utilization is None:
        if not _ssh_ok(config):
            return None

    # Normalize SRB's native response shape into what kryptex_summary expects:
    #   algorithms[].pool.hashrate.1min   <- top-level hashrate
    #   algorithms[].pool.wallet           <- pool.wallet
    #   gpu_devices[].model                <- gpus[].name
    #   gpu_devices[].temperature          <- gpus[].temperature_c
    #   gpu_devices[].fan_speed_percent    <- gpus[].fan_pct
    if srb and isinstance(srb, dict):
        srb = normalize_peakminer_summary(srb)

    # Split into two records: GPU (SRB) on gpu_port, CPU (xmrig) on cpu_port.
    # kryptex_summary returns {port: summary}, so unwrap it.
    gpu_summary = kryptex_summary(gpu_port, srb, None, power, utilization)[gpu_port]
    cpu_summary = kryptex_summary(cpu_port, None, xmrig, None, None)[cpu_port]
    return {gpu_port: gpu_summary, cpu_port: cpu_summary}


def parse_nvidia_power(output):
    """Parse `nvidia-smi -q -d POWER` output.

    Returns a list of average-power-draw values in Watts, indexed by GPU id
    (the order nvidia-smi lists them: 0, 1, ...). Empty when nothing usable.
    """
    powers = []
    # Split on GPU section headers like "GPU 00000000:0F:00.0"
    sections = re.split(r'GPU\s+[0-9a-fA-F:.]+(?:\s*\n|\s*$)', output)
    for section in sections:
        # Find "Power Samples" then "Avg:" within that section
        match = re.search(
            r'Power\s+Samples.*?Avg\s*:\s*([\d.]+)\s*W',
            section,
            re.DOTALL,
        )
        if match:
            try:
                powers.append(float(match.group(1)))
            except ValueError:
                pass
    return powers


def fetch_nvidia_power_local():
    """Local nvidia-smi power readings, or [] when unavailable."""
    try:
        completed = subprocess.run(
            ["nvidia-smi", "-q", "-d", "POWER"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, OSError):
        return []
    return parse_nvidia_power(completed.stdout)


def fetch_nvidia_power_over_ssh(config):
    """Remote nvidia-smi power readings, or [] when unavailable."""
    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    try:
        completed = subprocess.run(
            ["ssh", *SSH_OPTIONS, target, "nvidia-smi -q -d POWER"],
            capture_output=True,
            text=True,
            timeout=SSH_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    return parse_nvidia_power(completed.stdout)


def number(value, fallback=0):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return fallback
    if result != result or result in (float("inf"), float("-inf")):
        return fallback
    return result


def _deploy_env_captured(name):
    return name in set(K8S.get("env_deployments") or [])


def query_k8s_deploy_state(namespaces=None):
    """Spec + ready replicas per Deployment in the configured namespaces.

    On a workload controller, replicas == 0 is a DELIBERATE pause. Returns
    {deploy: {"spec": int, "ready": int, "ns": str}}; {} when kubectl is
    unavailable, no namespace is configured, or no namespace answers — callers
    then report `unknown`, never a fake "paused".
    """
    ns_list = _k8s_namespaces(namespaces)
    kubectl = kubectl_bin()
    if not kubectl or not ns_list:
        return {}
    env = dict(os.environ)
    env.setdefault("KUBECONFIG", _expand(K8S.get("kubeconfig") or "~/.kube/config"))
    state = {}
    any_ok = False
    for ns in ns_list:
        try:
            completed = subprocess.run(
                [kubectl, "-n", ns, "get", "deploy", "-o", "json"],
                capture_output=True, text=True, timeout=6, check=False, env=env,
            )
        except (subprocess.TimeoutExpired, OSError):
            continue
        if completed.returncode != 0:
            continue
        any_ok = True
        try:
            for item in json.loads(completed.stdout).get("items", []):
                name = item["metadata"]["name"]
                state[name] = {
                    "spec": item.get("spec", {}).get("replicas", 1),
                    "ready": item.get("status", {}).get("readyReplicas", 0) or 0,
                    "ns": ns,
                }
                if _deploy_env_captured(name):
                    containers = (item.get("spec", {}).get("template", {}).get("spec", {})
                                  .get("containers") or [])
                    if containers and containers[0].get("env"):
                        state[name]["env"] = containers[0]["env"]
        except (ValueError, KeyError, TypeError):
            continue
    return state if any_ok else {}


def query_k8s_deploy_replicas():
    """Spec replicas per mining Deployment — the user-intent signal, in the
    flat {deploy: replicas} shape callers have always used. The richer
    spec+ready read lives in query_k8s_deploy_state(); this is a view of it,
    so both read the SAME protocol answer."""
    return {name: state.get("spec") for name, state in query_k8s_deploy_state().items()}


def kubectl_bin():
    """Locate the kubectl binary, same lookup as query_k8s_deploy_state()."""
    found = shutil.which("kubectl")
    if found:
        return found
    candidates = sorted(Path.home().glob(".local/share/mise/installs/kubectl/*/kubectl"))
    if candidates:
        return str(candidates[-1])
    for fallback in ("/usr/local/bin/kubectl", "/usr/bin/kubectl"):
        if os.path.exists(fallback):
            return fallback
    return None


# --- broker audit -----------------------------------------------------------
# Best-effort read of the miner-pause-broker's /audit ledger. The reader uses
# the kubectl-discovered ClusterIP of miner-pause-broker.mining.svc:21570
# (the broker itself is hostNetwork, but the Service insulates consumers from
# node placement) or the BROKER_AUDIT_URL env override. No node/IP is hardcoded.
# Returns a list of audit entries (newest first), or [] on any failure.
BROKER_AUDIT_URL = os.environ.get("BROKER_AUDIT_URL", "")
BROKER_URL_CACHE_SECONDS = float(TIMEOUTS.get("poll_broker_cache_seconds") or 30.0)
_BROKER_URL_CACHE = {"url": None, "ts": 0.0}


def _broker_base_url():
    """Broker base URL from BROKER_AUDIT_URL or kubectl Service discovery.

    Both /status and /audit read through this one cached lookup so a
    poll does not run kubectl get svc twice, and an unreachable cluster
    is retried at most every 30 s.
    """
    override = BROKER_AUDIT_URL.strip() or str(_BROKER_CFG.get("url") or "").strip()
    if override:
        return override.rstrip("/")
    now = time.time()
    if now - float(_BROKER_URL_CACHE.get("ts") or 0) < BROKER_URL_CACHE_SECONDS:
        return _BROKER_URL_CACHE.get("url")
    url = _discover_broker_url()
    _BROKER_URL_CACHE["url"] = url.rstrip("/") if url else None
    _BROKER_URL_CACHE["ts"] = now
    return _BROKER_URL_CACHE["url"]


def _discover_broker_url():
    kubectl = kubectl_bin()
    ns = str(_BROKER_CFG.get("namespace") or K8S.get("namespace") or "")
    service = str(_BROKER_CFG.get("service") or "miner-pause-broker")
    port = int(_BROKER_CFG.get("port") or 21570)
    if not kubectl or not ns:
        return None
    env = dict(os.environ)
    env.setdefault("KUBECONFIG", _expand(K8S.get("kubeconfig") or "~/.kube/config"))
    try:
        completed = subprocess.run(
            [kubectl, "-n", ns, "get", "svc", service,
             "-o", "jsonpath={.spec.clusterIP}"],
            capture_output=True, text=True, timeout=5, check=False, env=env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0:
        return None
    ip = (completed.stdout or "").strip()
    if ip and ip != "None":
        return "http://%s:%d" % (ip, port)
    return None


def fetch_broker_audit():
    url = _broker_base_url()
    if not url:
        return []
    try:
        request = urllib.request.Request(url + "/audit",
                                         headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode())
            if isinstance(payload, dict):
                # The broker serves {"events": [...]} (see pause_scheduler.py
                # /audit). "audit" was a guess from an older draft and made
                # every ledger read return [], which is why the panel's hold
                # fields were always empty. Keep the old key as a fallback for
                # an older broker, but never prefer it over the live contract.
                rows = payload.get("events", payload.get("audit", []))
                return rows if isinstance(rows, list) else []
    except Exception:
        pass
    return []


def fetch_broker_status():
    """Best-effort read of the miner-pause-broker /status GPU rows.

    /status is the live broker truth: an API-mode panel HOLD pauses the
    miner without scaling the Deployment, so replicas alone cannot say
    whether the card is paused. Returns the `gpus` list, or [] when the
    broker cannot be read.
    """
    url = _broker_base_url()
    if not url:
        return []
    try:
        request = urllib.request.Request(url + "/status",
                                         headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode())
            if isinstance(payload, dict):
                gpus = payload.get("gpus")
                return gpus if isinstance(gpus, list) else []
    except Exception:
        pass
    return []


# --- pause/resume history normalization ------------------------------------
# The broker's audit vocabulary uses `event` (not `action`) and RFC3339 `ts`
# plus a float `epoch`. A pause carries `ttl_seconds`; a terminal release does
# not. Keep the two vocabularies separate here so a future schema change is a
# one-line edit instead of a silent empty panel.
AUDIT_PAUSE_EVENTS = ("pause", "hold", "preempt")
AUDIT_TERMINAL_EVENTS = ("release", "force-release", "resume", "hold-expired")
# The broker/watchdog sweep a lease every 30 s, and an audit write happens
# after the deployment is back. A real terminal row can therefore land a few
# seconds AFTER the nominal expiry. Without a grace window the panel emitted
# an inferred resume at the same instant the producer was about to write the
# real one, then showed both rows for the same pause (gamma, 2026-11-28).
# 120 s is four watchdog sweeps: long enough for the producer, short enough
# that a genuinely missing terminal is still visible as inferred.
AUDIT_RESUME_GRACE_SECONDS = float(TIMEOUTS.get("audit_resume_grace_seconds") or 120.0)
_AUDIT_LABELS = {
    "pause": "paused for inference",
    "hold": "held",
    "preempt": "paused (preempted)",
    "release": "released",
    "force-release": "released (forced)",
    "resume": "resumed",
    "hold-expired": "hold expired",
    "borrow": "borrowed",
    "borrow-yield": "yielded",
    "borrow-refused": "borrow refused",
    "watchdog-sweep": "watchdog sweep",
}


def _audit_epoch(entry):
    """Broker epoch seconds; parse `ts` when a producer omitted `epoch`."""
    epoch = number(entry.get("epoch"))
    if epoch > 0:
        return epoch
    text = str(entry.get("ts") or "")
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _audit_view(entry, inferred=False):
    derived = bool(entry.get("inferred")) or inferred
    event = "resume" if derived else str(entry.get("event") or "")
    epoch = _audit_epoch(entry)
    ttl = number(entry.get("ttl_seconds"))
    reason = str(entry.get("reason") or "")
    if derived:
        reason = "lease TTL expired; no terminal event was audited"
    elif not reason and event == "pause" and ttl > 0:
        # The broker's scheduler pauses are untagged in the ledger; the lease
        # is the evidence that this was priority inference, not a human.
        reason = "high-priority inference (lease %ds)" % int(ttl)
    moment = datetime.fromtimestamp(epoch, timezone.utc) if epoch else None
    return {
        "event": event,
        "eventLabel": ("resumed (inferred: idle-ttl)" if derived
                       else _AUDIT_LABELS.get(event, event)),
        "ts": str(entry.get("ts") or ""),
        "epochMs": int(epoch * 1000),
        "timeText": moment.strftime("%H:%M:%S") if moment else "",
        "actor": str(entry.get("actor") or ""),
        "reason": reason,
        "gpu": str(entry.get("gpu") or ""),
        "miner": str(entry.get("miner") or ""),
        "ttlSeconds": ttl,
        "inferred": bool(derived),
    }


def _synthetic_resume(pause, gpu, expiry):
    """A resume derived from a lease TTL, never presented as a broker fact."""
    moment = datetime.fromtimestamp(expiry, timezone.utc)
    return {
        "event": "resume",
        "eventLabel": "resumed (inferred: idle-ttl)",
        "ts": moment.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "epochMs": int(expiry * 1000),
        "timeText": moment.strftime("%H:%M:%S"),
        "actor": "scheduler (inferred)",
        "reason": "lease TTL expired; no terminal event was audited",
        "gpu": gpu,
        "miner": str(pause.get("miner") or ""),
        "ttlSeconds": 0,
        "inferred": True,
    }


def _inferred_resumes(entries, now):
    """One inferred resume per TTL pause episode with no terminal event.

    Consecutive pauses closer together than the lease TTL are one episode
    (the requester renews the lease); the expiry that matters is the last
    one. A terminal row is accepted through `AUDIT_RESUME_GRACE_SECONDS`
    after the nominal expiry, because the producer writes it only after the
    deployment is restored. The panel waits out that grace too, so it never
    shows an inference that the broker is about to replace with a fact.
    Holds without a TTL are never inferred — those are human decisions and
    only a real release can end them.
    """
    by_gpu: dict[str, list] = {}
    for entry in entries:
        gpu = str(entry.get("gpu") or "")
        ttl = number(entry.get("ttl_seconds"))
        if gpu and ttl > 0 and str(entry.get("event") or "") in AUDIT_PAUSE_EVENTS:
            by_gpu.setdefault(gpu, []).append(entry)
    out = []
    for gpu, pauses in by_gpu.items():
        pauses.sort(key=_audit_epoch)
        terminals = sorted(_audit_epoch(e) for e in entries
                           if str(e.get("gpu") or "") == gpu
                           and str(e.get("event") or "") in AUDIT_TERMINAL_EVENTS)

        def episode_closed(episode_start, expiry):
            cutoff = expiry + AUDIT_RESUME_GRACE_SECONDS
            return any(episode_start <= t <= cutoff for t in terminals)

        start = end = 0.0
        last = None
        for entry in pauses:
            epoch = _audit_epoch(entry)
            expiry = epoch + number(entry.get("ttl_seconds"))
            if last is not None and epoch <= end:
                end = max(end, expiry)
                last = entry
                continue
            if (last is not None and end > 0
                    and end + AUDIT_RESUME_GRACE_SECONDS <= now
                    and not episode_closed(start, end)):
                out.append(_synthetic_resume(last, gpu, end))
            start, end, last = epoch, expiry, entry
        if (last is not None and end > 0
                and end + AUDIT_RESUME_GRACE_SECONDS <= now
                and not episode_closed(start, end)):
            out.append(_synthetic_resume(last, gpu, end))
    return out


def _k8s_endpoints_alive(hostport, timeout=2.0):
    """True when the apiserver at <hostport> can serve requests (401 = healthy)."""
    host, _, port = hostport.partition(":")
    connection = None
    try:
        import ssl as _ssl
        connection = http.client.HTTPSConnection(
            host, int(port), timeout=timeout,
            context=_ssl._create_unverified_context(),
        )
        connection.request("GET", "/readyz")
        response = connection.getresponse()
        response.read()
        return response.status < 500
    except Exception:
        return False
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass


def _load_k8s_endpoints():
    path = _expand(K8S.get("endpoints_file") or "~/.config/reverb-miner-manager/k8s-endpoints")
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    return tuple(c for c in (line.split("#", 1)[0].strip() for line in lines) if c)


def query_k8s_deploy_state_with_failover(namespaces=None):
    """Like query_k8s_deploy_state(), but retries once via configured peer
    apiservers when the pinned kubeconfig endpoint is unreachable."""
    kubectl = kubectl_bin()
    ns_list = _k8s_namespaces(namespaces)
    if not kubectl or not ns_list:
        return {}
    env = dict(os.environ)
    env.setdefault("KUBECONFIG", _expand(K8S.get("kubeconfig") or "~/.kube/config"))

    def _read(server=None):
        state = {}
        any_ok = False
        for ns in ns_list:
            cmd = [kubectl] + (["--server", "https://%s" % server] if server else []) + [
                "-n", ns, "get", "deploy", "-o", "json"]
            try:
                completed = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=6, check=False, env=env,
                )
            except (subprocess.TimeoutExpired, OSError):
                continue
            if completed.returncode != 0:
                continue
            any_ok = True
            try:
                for item in json.loads(completed.stdout).get("items", []):
                    name = item["metadata"]["name"]
                    state[name] = {
                        "spec": item.get("spec", {}).get("replicas", 1),
                        "ready": item.get("status", {}).get("readyReplicas", 0) or 0,
                        "ns": ns,
                    }
                    if _deploy_env_captured(name):
                        containers = (item.get("spec", {}).get("template", {}).get("spec", {})
                                      .get("containers") or [])
                        if containers and containers[0].get("env"):
                            state[name]["env"] = containers[0]["env"]
            except (ValueError, KeyError, TypeError):
                continue
        return state if any_ok else None

    state = _read()
    if state is not None:
        return state

    for endpoint in _load_k8s_endpoints():
        if not _k8s_endpoints_alive(endpoint):
            continue
        state = _read(server=endpoint)
        if state is not None:
            return state
    return {}


BROKER_USER_ACTORS = tuple(_BROKER_CFG.get("user_actors") or [_BROKER_CFG.get("actor") or "reverb-miner-manager"])


def _broker_epoch_ms(value):
    """Broker RFC3339 timestamp (or epoch seconds/ms) -> epoch milliseconds."""
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp <= 0:
            return 0
        return int(stamp * 1000) if stamp < 1e12 else int(stamp)
    text = str(value or "").strip()
    if not text:
        return 0
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    except ValueError:
        return 0


def apply_broker_status(record, status):
    """Fold a broker /status GPU entry into a miner record (in place).

    Deployment spec is the user desired state; an API-mode HOLD leaves
    spec.replicas at 1 (alpha-3090). A live hold therefore marks the
    row paused so the checkbox is unchecked and a click sends /start.
    A hold opened by the panel actor is the user's own pause (pausedBy
    stays empty, the audit contract); another actor's hold keeps the
    who/why/since for the force-release rail. Scheduler activity pauses
    are reported separately and never flip the desired-state pause.
    """
    if not isinstance(record, dict) or not isinstance(status, dict):
        return record
    hold = status.get("hold") if isinstance(status.get("hold"), dict) else {}
    held = bool(hold.get("held"))
    actor = str(hold.get("actor") or "")
    record["brokerKnown"] = True
    record["brokerPaused"] = bool(status.get("paused"))
    record["brokerActivityPaused"] = bool(status.get("activity_paused"))
    record["brokerResident"] = str(status.get("resident") or "")
    record["brokerResidentEvicted"] = bool(status.get("resident_evicted"))
    record["brokerHeld"] = held
    record["brokerHoldActor"] = actor
    record["brokerHoldMode"] = str(hold.get("mode") or "")
    record["brokerHoldExpires"] = str(hold.get("expires") or "")
    record["brokerHoldSecondsRemaining"] = number(hold.get("seconds_remaining"), None)
    # One of three modes for a card with a resident LLM lane:
    #   mining    = model unloaded
    #   model     = model loaded, miner paused by a hold
    #   co-mining = model loaded, miner available (the broker pause while a
    #               request runs does not flip the mode)
    evicted = bool(record["brokerResidentEvicted"])
    if not record["brokerResident"]:
        record["llmMode"] = ""
    elif evicted and not held:
        record["llmMode"] = "mining"
    elif not evicted and held:
        record["llmMode"] = "model"
    elif not evicted and not held:
        record["llmMode"] = "co-mining"
    else:
        record["llmMode"] = ""
    if held:
        record["paused"] = True
        record["online"] = False
        record["state"] = "paused"
        if actor in BROKER_USER_ACTORS:
            record["pausedBy"] = ""
            record["pausedReason"] = ""
            record["pausedSince"] = 0
        else:
            record["pausedBy"] = actor
            record["pausedReason"] = str(hold.get("reason") or "")
            record["pausedSince"] = _broker_epoch_ms(
                hold.get("since") or status.get("paused_since"))
    elif not record.get("paused"):
        record["pausedBy"] = ""
        record["pausedReason"] = ""
        record["pausedSince"] = 0
    return record


def miner_record(host, config, entry, index, summary, reachable, paused,
                 host_nvidia, session_text="", broker_status=None):
    """One display-ready miner row from its summary.

    The record cannot tell which transport produced the summary — that is the
    point (contract §5): the ssh probes and the collector path hand over the
    SAME shapes, so this builder is shared, never forked. Shape guards keep a
    hostile collector payload (win-a is quarantined) from becoming an
    exception: anything unusable degrades to a row that says so.
    """
    if not isinstance(summary, dict):
        summary = None
    gpus = summary.get("gpus") if summary else None
    if not isinstance(gpus, list):
        gpus = []
    # A CPU-only row (xmrig on win-b) has an empty gpus list but carries
    # xmrigHashrate — treat it as online when the CPU miner is answering.
    online = bool(
        summary
        and (
            gpus
            or summary.get("xmrigOnline", False)
            or number(summary.get("xmrigHashrate", 0)) > 0
        )
    )
    if paused:
        online = False
    state = state_mod.observe(STATE_MACHINES, "miner", {
        "paused": paused,
        "online": online,
        "reachable": reachable,
        "default": True,
    })

    # One peakminer instance drives one GPU, so the first entry is the one
    # this unit owns. Fall back to the summary's own totals when a build
    # reports per-miner figures only.
    gpu_entry = gpus[0] if gpus and isinstance(gpus[0], dict) else {}

    gpu_power = number(gpu_entry.get("power_w",
        summary.get("power_w") if summary else 0))

    # Fallback: miner API reports null power. Use nvidia-smi Power Samples
    # Avg indexed by GPU id — gathered over ssh, or carried by a §5-validated
    # collector payload.
    gpu_id = gpu_entry.get("id", index)
    if gpu_power == 0 and online and isinstance(gpu_id, int) and gpu_id < len(host_nvidia):
        gpu_power = host_nvidia[gpu_id]

    k8s = entry.get("k8s") or {}
    record = {
        "host": host,
        "ip": config.get("ip") or config.get("ssh", ""),
        "local": is_local(host, config),
        "user": config.get("user", ""),
        "unit": entry.get("unit") or (k8s.get("deploy") or ""),
        "port": entry["port"],
        # The k8s mapping rides on the row so the audit merge can match
        # broker events by Deployment/gpu id (not an empty unit).
        "k8s": k8s,
        # Lets a row tell "stopped" apart from "we could not ask".
        "hostReachable": bool(reachable),
        # The GPU names itself when it is running; the configured label
        # keeps a stopped miner identifiable.
        "label": (gpu_entry.get("name")
                  or (summary.get("xmrigCpu") if summary else "")
                  or entry["label"]),
        "powerLimit": number(entry.get("powerLimit")),
        # Measured TH/s band for this exact miner, from fleet.py. The panel
        # meters against the row's own band instead of a GPU-name table in
        # JS, so re-capping one card cannot silently mislabel another.
        "baseline": entry.get("baseline"),
        "online": online,
        # paused = user intent (deployment scaled to 0); state folds
        # both signals for everything that reads the JSON.
        "paused": paused,
        # managed = a k3s Deployment owns this miner, so its spec is
        # the DESIRED state the panel's checkbox shows (checked =
        # replicas != 0, even while a transient fault is being
        # healed). Unmanaged rows fall back to live state.
        "managed": bool(k8s),
        "state": state,
        "hashrate": number(
            gpu_entry.get("hashrate")
            or summary.get("hashrate")
            or summary.get("xmrigHashrate", 0)
            if summary
            else 0
        ),
        "power": gpu_power,
        "temp": number(gpu_entry.get("temperature_c")),
        "fan": number(gpu_entry.get("fan_pct")),
        "util": number(gpu_entry.get("utilization_pct")),
        "coreClock": gpu_entry.get("core_clock_mhz"),
        "memClock": gpu_entry.get("mem_clock_mhz"),
    }
    # The Kryptex app rig has no unit to control: the panel hides the
    # pause/resume button when controllable is false.
    record["controllable"] = config.get("control") != "none"
    # Active mining software per slot (NSSM Application binary), reported
    # from the fleet config. The WPF app's software selector writes to NSSM;
    # this panel reflects what is configured and can switch via `set`.
    record["software"] = (config.get("software") or {}).get("gpu") if entry.get("unit") == config.get("gpuService") else (config.get("software") or {}).get("cpu")
    record["softwareOptions"] = (config.get("softwareOptions") or {}).get("gpu") if entry.get("unit") == config.get("gpuService") else (config.get("softwareOptions") or {}).get("cpu")
    # Share throughput rides the same summary as the hashrate: the
    # broker covers the k3s/host boxes, the ssh paths (the two Windows
    # rigs) do not report it — 0 there, and the row says so rather
    # than inventing a rate.
    record["shareRatePerHour"] = number((summary or {}).get("share_rate_per_hour"))
    # peakminer's API reports no share RATE, but it does carry the epoch of its
    # last accepted share (`last_share_at`). The row's contract is "shares/hour,
    # or the age of the last accepted share", so the age is derived from that
    # epoch rather than leaving a Windows row with no share fact at all. Whole
    # seconds: this is a wall-clock delta, and two reads of the SAME payload
    # must not disagree.
    age = (summary or {}).get("last_share_age_seconds")
    if age is None:
        last_share_at = number((summary or {}).get("last_share_at"), None)
        if last_share_at:
            age = round(max(0.0, time.time() - last_share_at))
    record["lastShareAgeSec"] = number(age)
    record["xmrigHashrate"] = number((summary or {}).get("xmrigHashrate"))
    record["xmrigShares"] = number((summary or {}).get("xmrigShares"))
    record["xmrigSharesTotal"] = number((summary or {}).get("xmrigSharesTotal"))
    record["xmrigAlgo"] = (summary or {}).get("xmrigAlgo", "")
    record["xmrigPool"] = (summary or {}).get("xmrigPool", "")
    record["xmrigCpu"] = (summary or {}).get("xmrigCpu", "")
    # Collector-only facts, when the host's payload carries them: the user
    # session (the rows' tooltip) and the SRB window ratio that flags a miner
    # running throttled below its own sustained rate.
    record["sessionText"] = session_text
    record["throttled"] = (summary or {}).get("throttled") is True
    record["srbWindows"] = (summary or {}).get("srbWindows") or {}
    # Stable broker-visible defaults; apply_broker_status fills them when
    # miner-pause-broker answers.
    record["brokerKnown"] = False
    record["brokerPaused"] = False
    record["brokerActivityPaused"] = False
    record["brokerResident"] = ""
    record["brokerResidentEvicted"] = False
    record["brokerHeld"] = False
    record["brokerHoldActor"] = ""
    record["brokerHoldMode"] = ""
    record["brokerHoldExpires"] = ""
    record["brokerHoldSecondsRemaining"] = None
    record["llmMode"] = ""
    apply_broker_status(record, broker_status)
    return record


def _workload_probe_index(workloads):
    """(host, name) -> workload record, across every workload bucket."""
    index = {}
    for bucket in (workloads or {}).values():
        if not isinstance(bucket, list):
            continue
        for record in bucket:
            if isinstance(record, dict):
                index[(record.get("host"), record.get("name"))] = record
    return index


def build_ai_rows(deploy_state, workloads=None):
    """One display-ready row per configured AI workload (fleet.py AI_WORKLOADS).

    Same contract as the miner rows: `managed` (a k3s Deployment owns it),
    `desired` (spec.replicas — the user intent the panel's checkbox shows),
    `paused` (desired == 0, a DELIBERATE scale-to-0) and a `state` that folds
    both signals: active / paused / inactive / unknown. When no apiserver
    answered, desired is None and the state is `unknown` — never a fake
    pause. `switchGroup` + `switchSiblings` mark the model variants that
    share one GPU (a switch starts one and stops its siblings).

    Workload-probe records that a registry entry answers as (e.g. the
    llama-gamma-4060-0 endpoint) ride along as `probe` and are MARKED
    managed; endpoint rows with no registry entry are marked unmanaged —
    read-only in the panel. The old PAIR / LM Studio / ollama probes were
    retired: if an endpoint is unmanaged today it must be registered again
    in GPU_FLEET first, not resurrected from a stale docstring.
    """
    probe_index = _workload_probe_index(workloads)
    for record in probe_index.values():
        record["managed"] = False

    rows = []
    counts = {"active": 0, "paused": 0, "inactive": 0, "unknown": 0}
    for workload_id, entry in AI_WORKLOADS.items():
        deploy = entry.get("deploy", workload_id)
        k8s_state = deploy_state.get(deploy) if isinstance(deploy_state, dict) else None
        if k8s_state is None:
            desired, ready = None, None
            state = state_mod.observe(STATE_MACHINES, "workload", {"default": True})
        else:
            desired = k8s_state.get("spec")
            ready = k8s_state.get("ready")
            state = state_mod.observe(STATE_MACHINES, "workload", {
                "paused": desired == 0,
                "ready": (ready or 0) > 0,
                "pending": desired is not None,
                "default": True,
            })
        counts[state] = counts.get(state, 0) + 1
        # vLLM profile label: read HQ_PROFILE/MODE env from the live
        # Deployment spec when the poller fetched it (deploy_state env
        # block). Absent on every stale/offline row: profile stays "".
        profile = ""
        mode_env = ""
        if isinstance(k8s_state, dict):
            for _e in (k8s_state.get("env") or []):
                if _e.get("name") == "HQ_PROFILE":
                    profile = str(_e.get("value") or "")
                elif _e.get("name") == "MODE":
                    mode_env = str(_e.get("value") or "")

        probe_spec = entry.get("probe") or {}
        probe = probe_index.get((probe_spec.get("host"), probe_spec.get("name"))) \
            if probe_spec else None
        if isinstance(probe, dict):
            # The endpoint record carries this workload's live health/model
            # detail, and now the same desired/paused view as the miners.
            probe["managed"] = True
            probe["workloadId"] = workload_id
            probe["desired"] = desired
            probe["paused"] = desired == 0

        # The loaded model identity comes from the endpoint's own /v1/models
        # or /props, never from the static label. On the 3090 the catalog id
        # is bonsai2.5-27b-ptq1-mtp; a hardcoded "pq2" label would lie.
        loaded_models = (probe or {}).get("models") or []
        live_model = ""
        for candidate in loaded_models:
            if isinstance(candidate, dict) and candidate.get("loaded"):
                live_model = str(candidate.get("id") or "")
                break

        row = {
            "id": workload_id,
            "deploy": deploy,
            "ns": entry.get("ns", K8S.get("namespace") or "default"),
            "host": entry.get("host", ""),
            "gpu": entry.get("gpu", ""),
            "label": entry.get("label", workload_id),
            "model": live_model,
            "kind": entry.get("kind", "llm"),
            "variant": entry.get("variant", ""),
            # vLLM-only detail (empty elsewhere): A/B/C profile and
            # serving mode from the pod env, for the row tooltip/bar label.
            "profile": profile,
            "servingMode": mode_env,
            # managed = a k3s Deployment owns this workload, so its spec is
            # the DESIRED state the panel's checkbox shows (checked =
            # replicas != 0, even while a transient fault is being healed).
            "managed": True,
            # READ-ONLY since 2026-11-09: GPU workloads are started/stopped
            # only by the miner-pause-broker (k3s scheduling), never by a
            # desktop kubectl scale. Flip back only for a broker-mediated path.
            "controllable": False,
            "desired": desired,
            "ready": ready,
            "paused": desired == 0,
            "state": state,
            "switchGroup": entry.get("switchGroup", ""),
            "switchSiblings": switch_siblings(workload_id),
            # Static card note (e.g. the beta 3060 Ti's arbitration by the
            # pause machinery) — display-only, never a control rule.
            "hint": entry.get("hint", ""),
        }
        if isinstance(probe, dict):
            row["probe"] = probe
        rows.append(row)
    return {"rows": rows, "counts": counts, "configured": len(rows), "error": ""}


_STRATA_CONTEXT_KEYS = (
    "context_length", "context", "n_ctx", "max_context_length", "max_context_tokens",
)


def strata_row(host, spec, payload=None, error="", status=0):
    """One display-ready row for a configured Strata host (fleet.py STRATA).

    The served identity is whatever `/v1/models` reports — `model`, `ownedBy`,
    and `context` are DATA, never config labels. `expectedModel` /
    `expectedContext` are the config's expectations ("" / 0 mean unchecked) and
    `modelMatch` / `contextMatch` compare them (None = unchecked); a mismatch
    keeps the endpoint `up` and raises an `error`, because a server answering
    with the wrong model is an anomaly, not an outage. `state` is `up` when the
    endpoint answered and `down` otherwise; `auth` marks a 401/403 so the
    panel can say "a key is required" instead of "down".
    """
    spec = spec if isinstance(spec, dict) else {}
    expected_model = str(spec.get("model") or "")
    expected_context = int(spec.get("context") or 0)
    row = {
        "host": host,
        "port": int(spec.get("port") or 8080),
        "expectedModel": expected_model,
        "expectedContext": expected_context,
        "state": "up" if isinstance(payload, dict) else "down",
        "model": "",
        "ownedBy": "",
        "context": None,
        "modelMatch": None,
        "contextMatch": None,
        "auth": status in (401, 403),
        "error": "",
        # Control is allowed for every configured Strata host (ssh), unlike
        # the k3s AI rows that are read-only by policy since 2026-11-09.
        "controllable": True,
    }
    if isinstance(payload, dict):
        data = payload.get("data")
        first = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None
        if first is not None:
            row["model"] = str(first.get("id") or "")
            row["ownedBy"] = str(first.get("owned_by") or "")
            for key in _STRATA_CONTEXT_KEYS:
                value = first.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    row["context"] = value
                    break
        if expected_model:
            row["modelMatch"] = row["model"] == expected_model
        if expected_context:
            row["contextMatch"] = row["context"] == expected_context
        problems = []
        if row["modelMatch"] is False:
            problems.append(f"served model {row['model']!r} does not match expected "
                            f"{expected_model!r}")
        if row["contextMatch"] is False:
            problems.append(f"served context {row['context']} does not match expected "
                            f"{expected_context}")
        if problems:
            row["error"] = "; ".join(problems)
        elif not row["model"]:
            row["error"] = error or "server listed no models"
        elif error:
            row["error"] = error
        return row
    row["error"] = error or f"port {row['port']} did not answer"
    return row


def query_strata(host, spec, host_config):
    """Probe one Strata host's OpenAI endpoint directly, by host IP.

    Read-only status path: a plain GET /v1/models — the same direct-IP
    transport `query_host_api_direct` uses for source=api hosts. Router lane
    health is never folded in; this is the host's own endpoint. A host with no
    routable `ip` degrades to a `down` row (the error explains it) and never
    raises, so one bad host cannot take the section down.
    """
    spec = spec if isinstance(spec, dict) else {}
    port = int(spec.get("port") or 8080)
    ip = host_config.get("ip") if isinstance(host_config, dict) else None
    if not ip and is_local(host, host_config or {}):
        ip = DEFAULTS.get("probeHost") or "127.0.0.1"
    if not ip:
        return strata_row(host, spec, error=f"{host} has no ip configured for the direct probe")
    headers = {"Accept": "application/json"}
    api_key = str(spec.get("apiKey") or "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        request = urllib.request.Request(f"http://{ip}:{port}/v1/models", headers=headers)
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        reason = "endpoint answered but rejected the request"
        if exc.code in (401, 403):
            reason = "endpoint requires an api key (strata.<host>.apiKey)"
        return strata_row(host, spec, error=f"HTTP {exc.code}: {reason}", status=exc.code)
    except urllib.error.URLError as exc:
        return strata_row(host, spec, error=f"port {port} unreachable: {exc.reason}")
    except TimeoutError:
        return strata_row(host, spec, error=f"port {port} timed out")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return strata_row(host, spec, payload={}, error="response was not JSON")
    except OSError:
        return strata_row(host, spec, error=f"port {port} unreachable")
    if not isinstance(payload, dict):
        return strata_row(host, spec, payload={}, error="response was not an OpenAI model list")
    return strata_row(host, spec, payload=payload)


def collect_strata(strata_section=None, fleet_section=None):
    """One row per configured Strata host — per-host degradation, never fatal.

    Same section contract as the ai/gpu views: {rows, configured, error}.
    Every host is probed independently; a host whose probe raises still
    produces a `down` row carrying the error.
    """
    strata_section = STRATA if strata_section is None else (strata_section or {})
    fleet_section = FLEET if fleet_section is None else (fleet_section or {})
    rows = []
    for host in sorted(strata_section):
        spec = strata_section[host]
        host_config = fleet_section.get(host) or {}
        try:
            rows.append(query_strata(host, spec, host_config))
        except Exception as error:  # noqa: BLE001 - per-host, never fatal
            rows.append(strata_row(host, spec, error=f"probe failed: {error}"))
    return {"rows": rows, "configured": len(rows), "error": ""}


def poll_fleet():
    hosts = {}
    miners = []
    fleet_hashrate = 0.0
    fleet_power = 0.0
    gpu_count = 0
    online_count = 0
    configured_count = 0
    paused_count = 0

    # Broker first: the miner-telemetry pipeline (VictoriaMetrics) is the
    # proper data source. ssh probes remain only for hosts the broker does
    # not cover (the two Windows boxes), and as fallback when it is down,
    # stale, or a host is missing from it.
    try:
        vm_summaries = query_vm_summaries()
    except Exception:
        vm_summaries = {}
    # Fresh user-intent state: spec + ready replicas for every Deployment in
    # ns mining — the miners' paused flags AND the AI rows read the one
    # answer. deploy_replicas keeps the flat {deploy: spec} shape the broker
    # coverage check has always used. Failover to peer apiservers when the
    # pinned endpoint is down, so pause-vs-failure never collapses.
    deploy_state = query_k8s_deploy_state_with_failover()
    deploy_replicas = {name: state.get("spec") for name, state in deploy_state.items()}
    covered = broker_covered(vm_summaries, deploy_replicas)

    # Broker live status: API-mode HOLDs pause the miner while Deployment
    # replicas stay 1. Best-effort; deployment spec remains the fallback.
    try:
        _broker_gpus = fetch_broker_status()
    except Exception:
        _broker_gpus = []
    _broker_by_deploy = {}
    _broker_by_gpu = {}
    for _bg in _broker_gpus:
        if not isinstance(_bg, dict):
            continue
        _bdeploy = str(_bg.get("miner") or "")
        if _bdeploy:
            _broker_by_deploy[_bdeploy] = _bg
        _bgpu = str(_bg.get("gpu") or "")
        if _bgpu:
            _broker_by_gpu[_bgpu] = _bg

    def _broker_for(deploy):
        if not deploy:
            return None
        if deploy in _broker_by_deploy:
            return _broker_by_deploy[deploy]
        if _GPU_PREFIX and deploy.startswith(_GPU_PREFIX):
            return _broker_by_gpu.get(deploy[len(_GPU_PREFIX):])
        return None

    _broker_records = []

    # Remote hosts are probed in parallel: each is one ssh round trip, and doing
    # them in sequence would make the panel's refresh wait for the sum.
    remote_summaries = {}
    collector_extras = {}
    remote_hosts = [
        name for name, config in FLEET.items()
        if not is_local(name, config) and name not in covered
    ]
    if remote_hosts:
        with ThreadPoolExecutor(max_workers=len(remote_hosts)) as pool:
            # probe_host picks the transport per host: the READ-ONLY collector
            # first when the profile declares one (falling back to ssh on any
            # failure), then the ssh read — peakminer's /summary, or the
            # Kryptex app rig's own probe.
            futures = {
                pool.submit(probe_host, name, FLEET[name], collector_extras): name
                for name in remote_hosts
            }
            for future in as_completed(futures):
                name = futures[future]
                try:
                    remote_summaries[name] = future.result()
                except Exception:
                    remote_summaries[name] = None

    # Fetch nvidia-smi power readings in parallel with summaries.
    # Some peakminer builds report power_w: null from their API; nvidia-smi
    # Power Samples Avg is the fallback for those.
    nvidia_power = {}  # host_name -> [power_w_per_gpu]
    local_config = FLEET.get(HOST_NAME)
    if local_config and is_local(HOST_NAME, local_config):
        nvidia_power[HOST_NAME] = fetch_nvidia_power_local()

    remote_power_hosts = [
        name for name in remote_hosts
        if FLEET[name].get("platform") != "windows"
        and FLEET[name].get("source") != "api"
    ]
    if remote_power_hosts:
        with ThreadPoolExecutor(max_workers=len(remote_power_hosts)) as pool:
            futures = {
                pool.submit(fetch_nvidia_power_over_ssh, FLEET[name]): name
                for name in remote_power_hosts
            }
            for future in as_completed(futures):
                name = futures[future]
                try:
                    nvidia_power[name] = future.result()
                except Exception:
                    nvidia_power[name] = []

    # A collector payload's nvidia-smi facts (§5-validated) take the same
    # fallback slot the ssh Power Samples read fills on the Linux hosts.
    for name, extras in collector_extras.items():
        gpu_power = extras.get("gpuPower") or []
        if gpu_power:
            nvidia_power[name] = gpu_power

    for host, config in FLEET.items():
        host_hashrate = 0.0
        host_power = 0.0
        host_online = 0
        host_paused = 0
        probe_result = covered.get(host) or remote_summaries.get(host)
        host_summaries = probe_result or {}
        # A host ssh answered is reachable even when its miner replied
        # nothing: "miner stopped" and "host down" are different states.
        reachable = is_local(host, config) or probe_result is not None
        host_nvidia = nvidia_power.get(host, [])
        session_state = (collector_extras.get(host) or {}).get("sessionText", "")

        for i, entry in enumerate(config["miners"]):
            configured_count += 1
            vm_host = covered.get(host)
            if vm_host is not None:
                summary = vm_host.get(entry["port"])
            elif is_local(host, config):
                summary = query_miner(config.get("ip") or config.get("ssh", ""), entry["port"])
            else:
                summary = host_summaries.get(entry["port"])

            # User-intent state, from the k3s Deployment spec: replicas == 0
            # is a DELIBERATE pause (the panel's Pause control writes that),
            # never a failure. Falls back to online/offline when kubectl
            # cannot answer.
            k8s = entry.get("k8s") or {}
            paused = bool(k8s) and deploy_replicas.get(k8s.get("deploy", "")) == 0
            _broker_status = _broker_for(str(k8s.get("deploy") or "")) if k8s else None

            # One record builder for every transport (contract §5): the
            # collector and the ssh probes hand over the same shapes.
            record = miner_record(host, config, entry, i, summary, reachable,
                                  paused, host_nvidia, session_text=session_state,
                                  broker_status=_broker_status)
            _broker_records.append((record, _broker_status))
            miners.append(record)

            if record["online"]:
                online_count += 1
                host_online += 1
                summary_gpus = summary.get("gpus") if isinstance(summary, dict) else None
                gpu_count += len(summary_gpus) if isinstance(summary_gpus, list) else 0
                host_hashrate += record["hashrate"]
                host_power += record["power"]

            if record["paused"]:
                paused_count += 1
                host_paused += 1

        hosts[host] = {
            "ip": config.get("ip") or config.get("ssh", ""),
            "local": is_local(host, config),
            # Unreachable is a third state, distinct from "miner stopped": a host
            # we cannot ssh into tells us nothing about its miners.
            "reachable": bool(reachable),
            "connected": host_online > 0,
            "online": host_online,
            "paused": host_paused,
            "configured": len(config["miners"]),
            "hashrate": host_hashrate,
            "power": host_power,
        }
        fleet_hashrate += host_hashrate
        fleet_power += host_power

    # --- broker audit merge: who paused each GPU and when -------------------
    # Best-effort: read the broker's /audit ledger and fold the pause history
    # into the matching miner row. The ledger records the START of a pause but
    # not its terminal resume (idle-ttl and panel-start are in the broker's pod
    # log, absent from /audit). A panel that showed only ledger rows would call
    # every pause a stuck hold, so the poller derives a clearly-marked inferred
    # resume from the lease TTL. Nothing here changes the scheduler or a miner.
    _audit_entries = [e for e in fetch_broker_audit() if isinstance(e, dict)]
    _audit_by_gpu: dict[str, list] = {}
    _audit_by_miner: dict[str, list] = {}
    for _entry in _audit_entries:
        _gpu_id = str(_entry.get("gpu") or "")
        _miner_id = str(_entry.get("miner") or "")
        if _gpu_id:
            _audit_by_gpu.setdefault(_gpu_id, []).append(_entry)
        if _miner_id:
            _audit_by_miner.setdefault(_miner_id, []).append(_entry)
    for _entry in _inferred_resumes(_audit_entries, time.time()):
        _audit_by_gpu.setdefault(_entry["gpu"], []).append(_entry)
        if _entry["miner"]:
            _audit_by_miner.setdefault(_entry["miner"], []).append(_entry)

    for _record in miners:
        _k8s = _record.get("k8s") or {}
        _deploy = str(_k8s["deploy"]) if _k8s.get("deploy") else str(_record.get("unit") or "")
        _keys = {_deploy}
        if _GPU_PREFIX and _deploy.startswith(_GPU_PREFIX):
            _keys.add(_deploy[len(_GPU_PREFIX):])
        _events = []
        for _key in _keys:
            _events.extend(_audit_by_gpu.get(_key, []))
            _events.extend(_audit_by_miner.get(_key, []))
        if not _events:
            continue
        _seen = set()
        _views = []
        for _entry in _events:
            _view = _audit_view(_entry)
            _fingerprint = (_view["event"], _view["epochMs"], _view["actor"], _view["gpu"])
            if _fingerprint in _seen:
                continue
            _seen.add(_fingerprint)
            _views.append(_view)
        _views.sort(key=lambda v: v["epochMs"], reverse=True)
        # auditTrail is a flat, newest-first list of normalized events. The
        # panel renders it as the collapsed "Pause history" section.
        _record["auditTrail"] = _views[:12]
        _pause = next((v for v in _views if v["event"] in AUDIT_PAUSE_EVENTS), None)
        if _pause and not any(v["event"] in AUDIT_TERMINAL_EVENTS
                              and v["epochMs"] > _pause["epochMs"] for v in _views):
            _record["pausedBy"] = _pause["actor"]
            _record["pausedReason"] = _pause["reason"]
            # MinerRow derives the hold age from epoch milliseconds.
            _record["pausedSince"] = _pause["epochMs"]
        _release = next((v for v in _views
                         if v["event"] in AUDIT_TERMINAL_EVENTS and not v["inferred"]), None)
        if _release:
            _record["lastReleasedBy"] = _release["actor"]
            _record["lastReleasedAt"] = _release["epochMs"]

    # Broker /status is live truth for API-mode HOLDs: apply it after the
    # audit merge so a just-opened/just-cleared hold wins over ledger lag.
    for _record, _status in _broker_records:
        if isinstance(_status, dict):
            apply_broker_status(_record, _status)

    # GPU + workload view: read-only, cached ~20 s inside gpu.py. A failure
    # here must never take the miners down with it — the panel renders the
    # sections it gets.
    try:
        gpu_view = gpu.collect()
    except Exception as error:  # noqa: BLE001 - additive section, never fatal
        gpu_view = {
            "gpus": [], "gpuHosts": {},
            "workloads": {"llm": [], "image": [], "audio": [], "transcode": []},
            "k8s": {"ok": False, "nodes": [], "pods": [], "deploys": {}},
            "models": [],
            "totals": {},
            "error": str(error),
        }

    # AI workload rows: the k3s model servers the panel can control, carrying
    # the same managed / desired / paused vocabulary as the miner rows.
    # Additive like the GPU view — a failure here reports itself and never
    # takes the miners or the GPU sections down with it.
    try:
        ai_view = build_ai_rows(
            deploy_state,
            (gpu_view.get("workloads") or {}) if isinstance(gpu_view, dict) else {},
        )
    except Exception as error:  # noqa: BLE001 - additive section, never fatal
        ai_view = {
            "rows": [], "configured": 0,
            "counts": {"active": 0, "paused": 0, "inactive": 0, "unknown": 0},
            "error": str(error),
        }

    # Strata inference rows: one OpenAI-compatible endpoint per configured
    # host, probed directly by host IP. Additive like the AI view — a failure
    # here reports itself and never takes the other sections down with it.
    try:
        strata_view = collect_strata()
    except Exception as error:  # noqa: BLE001 - additive section, never fatal
        strata_view = {"rows": [], "configured": 0, "error": str(error)}

    # --- ComfyUI degraded detection -----------------------------------------
    # A pod can be Running while its endpoint answers nothing (ComfyUI stuck
    # mid-start, port not bound yet). k8s says active, the probe says down.
    # Cross-reference: desired=1 + paused=False + endpoint down + pod Running
    # => degraded, not down. Prevents false-red on a workload that is coming
    # up or temporarily wedged.
    try:
        _k8s_pods = (gpu_view.get("k8s") or {}).get("pods", []) if isinstance(gpu_view, dict) else []
        _pod_phase = {}
        for _pod in _k8s_pods:
            if isinstance(_pod, dict):
                _pod_phase[_pod.get("name", "")] = _pod.get("phase", "")
        for _row in ai_view.get("rows", []):
            if _row.get("desired") != 1 or _row.get("paused"):
                continue
            _probe = _row.get("probe") or {}
            if _probe.get("state") != "down":
                continue
            _deploy = _row.get("deploy", "")
            _pod_name = None
            for _pn, _phase in _pod_phase.items():
                if _deploy in _pn:
                    _pod_name = _pn
                    break
            if _pod_name and _pod_phase.get(_pod_name) == "Running":
                _row["state"] = "degraded"
                _row["degradedReason"] = "pod running but endpoint not answering"
    except Exception:  # noqa: BLE001 - additive, never fatal
        pass

    totals = {
        "hashrate": fleet_hashrate,
        "power": fleet_power,
        "gpus": gpu_count,
        "online": online_count,
        "paused": paused_count,
        "configured": configured_count,
    }
    # GPU totals carry their own names (gpuTotal, modelsLoaded, …); "gpus"
    # above stays the mining-GPU count the hero has always shown.
    totals.update(gpu_view.get("totals") or {})

    return {
        "schemaVersion": 3,
        "hosts": hosts,
        "miners": miners,
        "gpus": gpu_view.get("gpus") or [],
        "gpuHosts": gpu_view.get("gpuHosts") or {},
        "workloads": gpu_view.get("workloads") or {},
        "k8s": gpu_view.get("k8s") or {},
        "models": gpu_view.get("models") or [],
        "ai": ai_view,
        "strata": strata_view,
        "totals": totals,
    }


_CACHE_DIR = _expand(PATHS.get("cache_dir") or "") or f"/run/user/{os.getuid()}"
if not os.path.isdir(_CACHE_DIR):
    _CACHE_DIR = "/tmp"
CACHE_PATH = os.path.join(_CACHE_DIR, "reverb-miner-poll-cache.json")
LOCK_PATH = os.path.join(_CACHE_DIR, "reverb-miner-poll.lock")
AUDIT_LOG = _expand(PATHS.get("audit_log") or "/tmp/reverb-miner-manager-poll-audit.log")
CACHE_MAX_AGE_SECONDS = 5.0
# Gates and tests set MINERS_NO_CACHE=1: they must exercise this code, not the
# live panel's /run/user cache (which can hold an older registry).
NO_CACHE = os.environ.get("MINERS_NO_CACHE") == "1"
SIBLING_WAIT_SECONDS = 16.0


def _read_cache(max_age, born_after=None):
    """Return the cached poll text when it is fresh enough.

    `born_after` additionally requires the cache to be newer than that
    timestamp, so a waiter never mistakes an older cycle's result for the
    sibling poller's fresh one.
    """
    if NO_CACHE:
        return None
    try:
        mtime = os.path.getmtime(CACHE_PATH)
        if time.time() - mtime < max_age and (born_after is None or mtime >= born_after):
            with open(CACHE_PATH, encoding="utf-8") as handle:
                return handle.read()
    except OSError:
        pass
    return None


def _try_lock():
    """Exclusive non-blocking lock; None when another poller already holds it."""
    import fcntl

    fd = os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def _write_cache(text):
    if NO_CACHE:
        return
    try:
        tmp = CACHE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, CACHE_PATH)
    except OSError:
        pass


def _audit(payload, millis):
    """Record what this run saw, for multi-instance bar diagnostics.

    Every bar on every monitor owns a Main instance with its own poller, so
    several runs overlap. This log shows what each concurrent run observed.
    """
    try:
        import os as _os

        try:
            parent = open(f"/proc/{_os.getppid()}/comm").read().strip()
        except OSError:
            parent = "?"
        hosts = (payload or {}).get("hosts") or {}
        reach = ",".join(
            f"{name}:{'up' if config.get('reachable') else 'DOWN'}"
            for name, config in hosts.items()
        )
        with open(AUDIT_LOG, "a", encoding="utf-8") as handle:
            handle.write(
                f"{time.strftime('%H:%M:%S')} pid={_os.getpid()} parent={parent} "
                f"wall={millis}ms {reach or 'NO-DATA'}\n"
            )
    except Exception:  # noqa: BLE001 - diagnostics must never break the panel
        pass


if __name__ == "__main__":
    # Every monitor's bar owns a poller and they fire at the same instant.
    # One does the real ssh round trips; the rest wait for its result. That
    # keeps heavy work out of the shell and leaves sshd alone.
    cached = _read_cache(CACHE_MAX_AGE_SECONDS)
    if cached is not None:
        print(cached)
        sys.exit(0)

    started = time.time()
    lock = _try_lock()
    if lock is None:
        deadline = started + SIBLING_WAIT_SECONDS
        while time.time() < deadline:
            time.sleep(0.35)
            cached = _read_cache(SIBLING_WAIT_SECONDS, born_after=started)
            if cached is not None:
                print(cached)
                sys.exit(0)
        # The sibling is stuck; run our own poll rather than starve the panel.

    try:
        payload = poll_fleet()
        _audit(payload, int((time.time() - started) * 1000))
        text = json.dumps(payload, indent=2)
        _write_cache(text)
        print(text)
    except Exception as error:  # noqa: BLE001 - the panel renders the reason
        _audit(None, int((time.time() - started) * 1000))
        print(json.dumps({"error": str(error)}))
        sys.exit(1)
    finally:
        if lock is not None:
            os.close(lock)  # releasing the fd drops the flock
