#!/usr/bin/env python3
"""Poll every fleet miner and print one display-ready JSON record.

The shell panel does no discovery and no flattening of its own: this script
emits a flat `miners` list, per-host rollups, and fleet totals, so the QML
delegates bind straight to it. Since 2.2.0 it also carries the GPU view —
`gpus` (per-GPU util/VRAM/power/temp/clocks/owner), `workloads` (LLM, image,
audio, transcodes), `k8s` (GPU nodes + pods) and `models` (on-disk files) —
produced read-only by gpu.py (its own ~20 s cache keeps the ssh fan-out out
of every tick).

Unit names are DATA, not derived. Each host owns its own naming:

  zephyr  Omarchy, k3s Deployment
          -> peakminer-zephyr-3060ti, peakminer-zephyr-3090
  nexus   Omarchy, k3s Deployment
          -> peakminer-nexus-3060ti
  forge   Omarchy, k3s Deployment
          -> peakminer-forge-4060-0, peakminer-forge-4060-1
  krash2  WSL2 archlinux, k3s agent.
          -> peakminer-krash2-4060 (k3s Deployment)
  krash3  WSL2 archlinux, k3s agent.
          -> peakminer-krash3-5060ti (k3s Deployment)
          GPU mining only — CPU mining stripped on 2026-12-16.

Deriving a unit from the API port (the previous behaviour) matched no unit on
any host, so every pause silently did nothing. Keep these strings in step with
the hosts themselves, and never guess them from a port.

The two Windows hosts also run a READ-ONLY collector
(windows-collector-contract.md). When a host profile declares
`source: "collector"`, this poller reads the collector's status.json FIRST and
falls back to its ssh read on ANY failure — timeout, non-200, oversized body,
bad JSON, or a payload that fails the §5 validation below. krash2 is
virus-quarantined, so a collector payload is HOSTILE input: nothing from it
reaches a shell, a file path, or a unit name, and a payload that fails
validation is a FAILED PROBE, never data.

Some peakminer builds (e.g. v2.9.1 on forge) report power_w: null from their
API. When the miner API has no power, fall back to nvidia-smi -q -d POWER —
instantaneous draw is often N/A on headless mining hosts but the Power
Samples average works.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

TIMEOUT_SECONDS = 3
SSH_TIMEOUT_SECONDS = 25
KUBECTL_LOGS_TIMEOUT_SECONDS = 8
HOST_NAME = socket.gethostname().split(".")[0]


def is_local(name, config):
    """An entry marked `local` is read locally ONLY on the host it names.

    The widget runs on more than one machine (zephyr and nexus): on nexus,
    zephyr is remote and must be read over its ssh alias.
    """
    return bool(config.get("local")) and name == HOST_NAME

# SSH_OPTIONS (with the mux path and timeouts) lives in fleet.py now — gpu.py
# shares it, so the master connections are reused across both probes.

# The fleet definition lives in fleet.py so poll.py and miner-control cannot
# drift apart on unit names — two copies of these strings is how a pause ends
# up targeting a unit that does not exist.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fleet import FLEET, SSH_OPTIONS, AI_WORKLOADS, switch_siblings  # noqa: E402
import gpu  # noqa: E402


MINER_API_KEY = os.environ.get("MINER_API_KEY", "")

# Per-host:port API keys from ~/.config/peakminer/api-keys.json (mode 600).
# Loaded once at import; used as fallback when MINER_API_KEY is empty.
API_KEYS_PATH = os.path.expanduser("~/.config/peakminer/api-keys.json")
_API_KEYS = {}
try:
    with open(API_KEYS_PATH) as _f:
        _API_KEYS = json.load(_f)
except Exception:
    _API_KEYS = {}

def _api_key_for(ip, port):
    """Return the API key for host:port, preferring api-keys.json over env."""
    key = _API_KEYS.get(f"{ip}:{port}")
    if key:
        return key
    return MINER_API_KEY


_K8S_API_KEY_CACHE = {}


def _k8s_miner_api_key(config, port):
    """Resolve MINER_API_KEY for a k8s miner from its Deployment secretRef.

    Some k3s miner Deployments (peakminer-zephyr-3090) require an API key
    that is not in api-keys.json. Read it from the same Deployment the plugin
    already watches, cache it for five minutes, and never log it.
    """
    miner = next((m for m in config.get("miners") or [] if m.get("port") == port), None)
    if not miner:
        return ""
    k8s = miner.get("k8s") or {}
    deploy = k8s.get("deploy") or ""
    if not deploy:
        return ""
    ns = k8s.get("ns") or "mining"
    cache_key = f"{ns}/{deploy}"
    now = time.time()
    cached = _K8S_API_KEY_CACHE.get(cache_key)
    if cached and now - cached[0] < 300:
        return cached[1]
    key = ""
    kubectl = kubectl_bin()
    if kubectl:
        env = dict(os.environ, KUBECONFIG=str(Path.home() / ".kube" / "config"))
        try:
            completed = subprocess.run(
                [kubectl, "-n", ns, "get", "deploy", deploy, "-o", "json"],
                capture_output=True, text=True, timeout=4, check=False, env=env,
            )
            if completed.returncode == 0:
                deploy_doc = json.loads(completed.stdout or "{}")
                pod_spec = (
                    ((deploy_doc.get("spec") or {}).get("template") or {}).get("spec") or {}
                )
                secret_ref = {}
                for container in pod_spec.get("containers") or []:
                    for entry in container.get("env") or []:
                        if entry.get("name") != "MINER_API_KEY":
                            continue
                        secret_ref = (entry.get("valueFrom") or {}).get("secretKeyRef") or {}
                        if not secret_ref and entry.get("value"):
                            key = str(entry["value"])
                        break
                    if key or secret_ref:
                        break
                if secret_ref.get("name") and secret_ref.get("key"):
                    secret = subprocess.run(
                        [kubectl, "-n", ns, "get", "secret", secret_ref["name"], "-o", "json"],
                        capture_output=True, text=True, timeout=4, check=False, env=env,
                    )
                    if secret.returncode == 0:
                        secret_doc = json.loads(secret.stdout or "{}")
                        encoded = (secret_doc.get("data") or {}).get(secret_ref["key"]) or ""
                        if encoded:
                            key = base64.b64decode(encoded).decode("utf-8", "replace").strip()
        except (subprocess.TimeoutExpired, OSError, ValueError, json.JSONDecodeError):
            key = ""
    _K8S_API_KEY_CACHE[cache_key] = (now, key)
    return key

def query_miner(ip, port):
    """Read one miner's /summary over the network. None when unreachable."""
    try:
        request = urllib.request.Request(
            f"http://{ip}:{port}/summary",
            headers={
                "Accept": "application/json",
                "X-API-Key": _api_key_for(ip, port),
            },
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode())
    except Exception:
        # Retry without auth for miners that don't require it.
        try:
            request = urllib.request.Request(
                f"http://{ip}:{port}/summary",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode())
        except Exception:
            return None


def windows_summary_command(config, miner):
    """One ssh command that prints one miner summary with a port marker."""
    port = miner["port"]
    nssm = config.get("nssmPath")
    service = str(miner.get("unit") or "")
    auth = "$h=@{}; "
    if nssm and re.fullmatch(r"[A-Za-z0-9._-]+", service):
        auth = (
            f"$p=& '{nssm}' get {service} AppParameters; "
            "$k=[regex]::Match($p,'--api-key\\s+(\\S+)').Groups[1].Value; "
            "$h=@{}; if($k){$h['Authorization']='Bearer '+$k}; "
        )
    script = (
        auth
        + f"$c=(Invoke-WebRequest -UseBasicParsing -TimeoutSec 8 -Headers $h "
        + f"-Uri 'http://127.0.0.1:{port}/summary').Content; "
        + f"Write-Output ('MINER {port} ' + ($c -replace '\\s+',' '))"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell -NoProfile -EncodedCommand {encoded}"

def normalize_cpu_summary(summary):
    """Map a CPU miner payload onto the xmrig-shaped fields the row reads.

    CPU mining was stripped from krash3 on 2026-12-16 (GPU mining only).
    This function is retained for any future CPU miner deployments.
    Its JSON has no gpus[] and no xmrig* keys, so the row used to read
    offline while threads hashed. The values are copied verbatim;
    nothing is invented when the payload lacks them.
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


API_TIMEOUT_SECONDS = 8


def api_request(config, method, path, body=None):
    """One HTTP call to the rig's KrashMinerManager fleet API.

    The manager owns the miner APIs (bound 127.0.0.1) and NSSM, so this is
    the only surface that can both read and control them. Returns the JSON
    object, or None when the rig cannot be reached.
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
    (krash2's manager still held a 401 at the time of writing), `data` is the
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
    ports = {miner["port"] for miner in config.get("miners") or []}
    aux = config.get("auxPorts") or [12000]
    gpu_port = min(ports) if ports else None
    cpu_port = aux[0] if aux else 12000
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


K8S_SUMMARY_GRACE_SECONDS = 45.0
_K8S_LOG_SUMMARIES = {}


def query_miner_over_kubectl_logs(config, miner):
    """Read one k3s-managed miner's stats from kubectl logs.

    WSL2 k3s doesn't expose container ports to the host network, and
    kubectl exec is unreliable on WSL. The miner's console output
    (via `kubectl logs`) contains hashrate, GPU temp, power, etc.

    A transient apiserver stall must not flip a mining row to offline for one
    poll: the last good summary is reused for up to 45 seconds when the log
    read fails. Returns a peakminer-shaped summary dict or None.
    """
    k8s = miner.get("k8s") or {}
    deploy = k8s.get("deploy", "")
    ns = k8s.get("ns", "mining")
    cache_key = f"{ns}/{deploy}"

    def cached():
        hit = _K8S_LOG_SUMMARIES.get(cache_key)
        if hit and time.time() - hit[0] <= K8S_SUMMARY_GRACE_SECONDS:
            return dict(hit[1])
        return None

    kubectl = shutil.which("kubectl") or "/usr/local/bin/kubectl"
    try:
        completed = subprocess.run(
            [kubectl, "-n", ns, "logs", f"deploy/{deploy}", "--tail=300"],
            capture_output=True, text=True, timeout=KUBECTL_LOGS_TIMEOUT_SECONDS,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError):
        return cached()
    if completed.returncode != 0 or not completed.stdout.strip():
        return cached()
    logs = completed.stdout.strip()

    # Parse hashrate from the summary line:
    #   avg  1h 34.1 TH/s    3h 34.1 TH/s    24h 34.1 TH/s
    hashrate_ths = None
    for line in logs.splitlines():
        m = re.search(r'avg\s+1h\s+([\d.]+)\s+TH/s', line)
        if m:
            hashrate_ths = float(m.group(1))
            break

    # Parse GPU info from the table line:
    #   GPU  Name        Hashrate  ... Temp   Fan    Pwr ...
    #   0  RTX 4060    34.1 TH/s       0 / 0      70°C   79%   114W ...
    #   0  RTX 5060 Ti 98.2 TH/s      17 / 0      72°C   66%   152W ...
    gpu_name = ""
    gpu_temp = 0
    gpu_power = 0
    gpu_util = 0
    for line in logs.splitlines():
        m = re.search(
            r'^\s*\d+\s+(RTX\s+\S+(?:\s+(?:Ti|SUPER|Super))?)\s+([\d.]+)\s+TH/s\s+'
            r'\d+\s*/\s*\d+\s+(\d+)°C\s+(\d+)%?\s+(\d+)W',
            line,
        )
        if m:
            gpu_name = m.group(1)
            hashrate_ths = float(m.group(2))
            gpu_temp = int(m.group(3))
            gpu_util = int(m.group(4))
            gpu_power = int(m.group(5))
            break

    if hashrate_ths is None:
        return cached()

    summary = {
        "hashrate": hashrate_ths * 1e12,  # TH/s -> H/s
        "gpus": [{
            "id": 0,
            "name": gpu_name or "GPU",
            "hashrate": hashrate_ths * 1e12,
            "temperature_c": gpu_temp,
            "fan_pct": gpu_util,
            "power_w": gpu_power,
            "utilization_pct": gpu_util,
        }],
        "power_w": gpu_power,
        "version": "2.22.5 (kubectl-logs)",
    }
    _K8S_LOG_SUMMARIES[cache_key] = (time.time(), summary)
    return summary


def query_host_over_ssh(config):
    """Read every miner on a remote host in ONE ssh connection.

    The miner APIs listen on 127.0.0.1 only, so they are unreachable from here
    no matter what the firewall says — the summary has to be fetched on the host
    itself. One connection per host keeps sshd's MaxStartups from throttling us.

    Returns {port: summary-or-None}, or {} when the host cannot be reached.
    """
    ports = [miner["port"] for miner in config["miners"]]
    if not ports or not shutil.which("ssh"):
        return None

    # Windows hosts run PowerShell as their SSH shell, where `curl` is an
    # alias for `Invoke-WebRequest` and fails. Wrap curl.exe in cmd /c so
    # it always runs the real binary regardless of shell.
    is_windows = config.get("platform") == "windows"
    if is_windows:
        script = "; ".join(
            windows_summary_command(config, miner) for miner in config["miners"]
        )
    else:
        # Build per-port API key headers from api-keys.json fallback.
        key_headers = {}
        for port in ports:
            key = _api_key_for(config.get("ip", ""), port)
            if not key:
                key = _api_key_for(config.get("ssh", ""), port)
            if not key:
                key = _k8s_miner_api_key(config, port)
            if key:
                key_headers[port] = f'-H "X-API-Key: {key}"'
        # krash2/krash3 run k3s inside WSL; SSH connects to Windows OpenSSH,
        # so the curl must run inside the WSL distro. Base64-encode the inner
        # script to avoid quoting mangling through SSH + Windows + WSL layers.
        wsl_distro = config.get("wslDistro")
        inner = "; ".join(
            f'printf "MINER %s %s\\n" {port} '
            f'"$(curl -s --max-time 3 {key_headers.get(port, "")} http://127.0.0.1:{port}/summary | tr -d "\\n")"'
            for port in ports
        )
        if wsl_distro:
            import base64 as _b64
            encoded = _b64.b64encode(inner.encode()).decode()
            script = f'wsl -d {wsl_distro} -u root -- bash -c "echo {encoded} | base64 -d | bash"'
        else:
            script = inner

    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    try:
        completed = subprocess.run(
            ["ssh", *SSH_OPTIONS, "-o", "ControlMaster=no", "-o", "ControlPath=none", target, script],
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
# krash2 is virus-quarantined: everything it emits is UNTRUSTED input. Every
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
    """One host's summaries: the collector when configured, else k3s exec or ssh.

    Fallback order (contract §5): collector first; for k3s-managed miners on
    WSL hosts (where 127.0.0.1 inside WSL doesn't expose container ports),
    use kubectl exec inside the pod; otherwise the ssh probe; when all fail
    the host reads as offline.
    """
    if config.get("source") == "collector":
        collected = query_collector(name, config)
        if collected is not None:
            summaries, extras = collected
            declared = {miner["port"] for miner in config["miners"]}
            if summaries and declared & set(summaries):
                if extras_sink is not None:
                    extras_sink[name] = extras
                return summaries

    # k3s-managed miners on WSL hosts (krash2/krash3): read via kubectl logs.
    # The WSL pod APIs are not reachable from the Windows ssh host, so logs
    # are the only read path there. Native k3s hosts (zephyr, nexus, forge,
    # sentry) have host-network miner APIs that the ssh probe can curl
    # directly, with the API key resolved from the Deployment when required;
    # kubectl logs is only the last fallback for those hosts.
    k8s_miners = [m for m in config.get("miners", []) if m.get("k8s")]
    if k8s_miners and config.get("wslDistro"):
        summaries = {}
        for miner in k8s_miners:
            summary = query_miner_over_kubectl_logs(config, miner)
            if summary is not None:
                summaries[miner["port"]] = summary
        if summaries:
            return summaries
        # Every miner on a k3s-WSL host is read through kubectl logs. The ssh
        # probe cannot reach the pod API there, so do not pay its 25 s timeout
        # after a transient API stall: report the host reachable with no
        # summary and let the next cycle pick the logs up again.
        if len(k8s_miners) == len(config.get("miners", [])):
            return {}

    summaries = query_host_over_ssh(config)
    if summaries:
        return summaries
    if k8s_miners and not config.get("wslDistro"):
        summaries = {}
        for miner in k8s_miners:
            summary = query_miner_over_kubectl_logs(config, miner)
            if summary is not None:
                summaries[miner["port"]] = summary
        if summaries:
            return summaries
        return {}
    return summaries


# The metrics broker. miner-telemetry (a DaemonSet on nexus/forge, plus the
# nexus -> zephyr remote-pull unit) feeds VictoriaMetrics; reading the broker
# means no ssh fan-out from every bar for the hosts it covers. j_kro's rule:
# use the proper data pipeline, ssh is only for what the broker does not cover
# (the two Windows boxes).
VM_QUERY_URL_FALLBACK = "https://mining.lan/vm/api/v1/query"
VM_SERVICE = "vmsingle-vmstack-victoria-metrics-k8s-stack"
VM_NAMESPACE = "monitoring"
VM_SERVICE_PORT = 8428
_VM_URL_CACHE = {"url": "", "ts": 0.0}
VM_FRESH_SECONDS = 240
VM_METRICS = [
    "miner_up",
    "miner_hashrate_hs",
    "miner_power_watts",
    "miner_gpu_hashrate_hs",
    "miner_gpu_power_watts",
    "miner_gpu_temperature_celsius",
    "miner_gpu_fan_percent",
    "miner_gpu_utilization_percent",
    # Share throughput, device-level (no gpu label): the panel row shows
    # shares/hour and falls back to the last-share age, which is how a card
    # that is hashing but no longer getting work accepted becomes visible.
    "miner_share_rate_per_hour",
    "miner_last_share_age_seconds",
]


def _vm_query_url():
    """Resolve the VictoriaMetrics query endpoint.

    The public ingress path (`mining.lan/vm`) is behind the SSO gate now and
    returns the login page instead of JSON. The plugin runs on a cluster node,
    so it reads the vmsingle Service's ClusterIP through kubectl once per five
    minutes and queries that directly (plain HTTP, no auth). The old ingress
    URL stays as a fallback when kubectl cannot answer.
    """
    env_url = os.environ.get("OMARCHY_MINERS_VM_URL", "").strip()
    if env_url:
        return env_url
    now = time.time()
    cached = _VM_URL_CACHE.get("url") or ""
    if cached and now - float(_VM_URL_CACHE.get("ts") or 0) < 300:
        return cached
    url = VM_QUERY_URL_FALLBACK
    kubectl = kubectl_bin()
    if kubectl:
        env = dict(os.environ, KUBECONFIG=str(Path.home() / ".kube" / "config"))
        try:
            completed = subprocess.run(
                [kubectl, "-n", VM_NAMESPACE, "get", "svc", VM_SERVICE,
                 "-o", "jsonpath={.spec.clusterIP}"],
                capture_output=True, text=True, timeout=3, check=False, env=env,
            )
            ip = (completed.stdout or "").strip()
            if completed.returncode == 0 and re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ip):
                url = f"http://{ip}:{VM_SERVICE_PORT}/api/v1/query"
        except (subprocess.TimeoutExpired, OSError):
            pass
    _VM_URL_CACHE["url"] = url
    _VM_URL_CACHE["ts"] = now
    return url


def query_vm_summaries():
    """Read every broker-covered miner in ONE VictoriaMetrics query.

    Returns {(host, port): peakminer-shaped summary} for series fresh within
    VM_FRESH_SECONDS. An empty dict (broker down, stale series, host absent)
    makes the caller fall through to the ssh/local path — the panel never
    depends on the broker being up, it just prefers it.
    """
    context = ssl._create_unverified_context()  # internal .lan endpoint
    # One label-match query, NOT `metric or metric`: MetricsQL's `or` drops
    # right-side series whose labels (ignoring __name__) collide with a
    # left-side one — miner_gpu_* share their label set, so `or` returned a
    # fraction of the metrics. The regex keeps every series and its name.
    selector = '{__name__=~"%s"}' % "|".join(VM_METRICS)
    url = f"{_vm_query_url()}?query={urllib.parse.quote(selector)}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    kwargs = {"timeout": 6}
    if url.startswith("https://"):
        kwargs["context"] = context
    with urllib.request.urlopen(request, **kwargs) as response:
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
        up_metric = entry["device"].get("miner_up")
        if up_metric is not None and up_metric < 1:
            # Collector says the API is down (for example a 401 when the
            # miner deployment requires MINER_API_KEY and the collector has
            # none). Leave this instance out so the host falls back to the
            # kubectl-logs read instead of showing a false offline row.
            continue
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
                live_ports[miner["port"]] = vm_summaries[(host, miner["port"])]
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
    how krash3's GPU row lost its hashrate and model (2026-12-01: passed in raw,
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
    hostile input (krash2 is quarantined), so a wrong-shaped field degrades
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
    # srb is None when no SRBMiner CPU miner is deployed (CPU mining stripped
    # from krash3 on 2026-12-16). Fall through with zeroed PRL figures so the
    # xmrig readout still populates.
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
    """Read the Kryptex app rig (krash3) over one ssh session.

    Both miners bind 127.0.0.1 only, so SRB (port 4069) and xmrig (port 12000)
    plus nvidia-smi are all gathered over ONE ssh session. Returns
    {gpu_port: summary, cpu_port: summary}, or None when unreachable.
    """
    gpu_port = config["miners"][0]["port"]
    # CPU port is declared in auxPorts; fall back to 12000 if not present.
    cpu_port = (config.get("auxPorts") or [12000])[0]

    # The local-only reads over one ssh session. SRB_END and XMR_END separate
    # the blocks: cmd/curl prints multi-line JSON, nvidia-smi follows as text.
    script = "; ".join([
        "cmd /c 'curl.exe -s --max-time 3 http://127.0.0.1:4069/summary'",
        "echo SRB_END",
        "cmd /c 'curl.exe -s --max-time 3 -H \"Authorization: Bearer x\" http://127.0.0.1:12000/2/summary'",
        "echo XMR_END",
        "nvidia-smi -q -d POWER",
        "nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits",
    ])
    target = config.get("ssh") or f"{config['user']}@{config['ip']}"
    srb = None
    xmrig = None
    power = 0.0
    utilization = None
    # SSH options without ControlMaster: krash3's multi-command script
    # (SRB + xmrig + nvidia-smi over one ssh session) breaks when run through
    # a multiplexed ControlMaster connection from the shared fleet options.
    _kryptex_ssh_opts = [
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=6",
        "-o", "ServerAliveInterval=5",
    ]
    try:
        completed = subprocess.run(
            ["ssh", *_kryptex_ssh_opts, target, script],
            capture_output=True,
            text=True,
            timeout=SSH_TIMEOUT_SECONDS,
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


def query_k8s_deploy_state(namespaces=("mining", "inference")):
    """Spec + ready replicas per AI-workload Deployment across namespaces.

    On a k3s workload, replicas == 0 is a DELIBERATE pause (the panel's
    controls write that; the mining-k8s apps carry ignoreDifferences so it
    sticks). Returns {deploy: {"spec": int, "ready": int, "ns": str}};
    {} when kubectl is unavailable or no namespace answers — callers then
    report `unknown`, never a fake "paused".

    The registry spans `mining` and `inference` after homelab-ops#912; we
    read both so a namespace move does not make a live workload look missing.
    """
    ns_list = tuple(dict.fromkeys(str(n) for n in (namespaces or ("mining",)) if n))
    kubectl = shutil.which("kubectl")
    if not kubectl:
        candidates = sorted(Path.home().glob(".local/share/mise/installs/kubectl/*/kubectl"))
        if candidates:
            kubectl = str(candidates[-1])
        else:
            for fallback in ("/usr/local/bin/kubectl", "/usr/bin/kubectl"):
                if os.path.exists(fallback):
                    kubectl = fallback
                    break
    if not kubectl:
        return {}
    env = dict(os.environ)
    env.setdefault("KUBECONFIG", str(Path.home() / ".kube" / "config"))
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
                if name == "hyperqwen-zephyr-3090":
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


def _discover_broker_url():
    kubectl = shutil.which("kubectl")
    if not kubectl:
        candidates = sorted(Path.home().glob(".local/share/mise/installs/kubectl/*/kubectl"))
        if candidates:
            kubectl = str(candidates[-1])
        else:
            for fallback in ("/usr/local/bin/kubectl", "/usr/bin/kubectl"):
                if os.path.exists(fallback):
                    kubectl = fallback
                    break
    if not kubectl:
        return None
    env = dict(os.environ)
    env.setdefault("KUBECONFIG", str(Path.home() / ".kube" / "config"))
    try:
        completed = subprocess.run(
            [kubectl, "-n", "mining", "get", "svc", "miner-pause-broker",
             "-o", "jsonpath={.spec.clusterIP}"],
            capture_output=True, text=True, timeout=5, check=False, env=env,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if completed.returncode != 0:
        return None
    ip = (completed.stdout or "").strip()
    if ip and ip != "None":
        return "http://%s:21570" % ip
    return None


def fetch_broker_audit():
    url = BROKER_AUDIT_URL or _discover_broker_url()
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
# real one, then showed both rows for the same pause (forge, 2026-11-28).
# 120 s is four watchdog sweeps: long enough for the producer, short enough
# that a genuinely missing terminal is still visible as inferred.
AUDIT_RESUME_GRACE_SECONDS = 120.0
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
    try:
        lines = Path.home().joinpath(".config", "omarchy", "miners-k8s-endpoints").read_text(encoding="utf-8").splitlines()
    except OSError:
        return ()
    return tuple(c for c in (line.split("#", 1)[0].strip() for line in lines) if c)


def query_k8s_deploy_state_with_failover(namespaces=("mining", "inference")):
    """Like query_k8s_deploy_state(), but retries once via peer apiservers
    when the pinned endpoint is unreachable. Mirrors miner-control's failover
    so pause-vs-failure never collapses during an outage."""
    kubectl = kubectl_bin()
    if not kubectl:
        return {}
    env = dict(os.environ, KUBECONFIG=str(Path.home() / ".kube" / "config"))
    ns_list = tuple(dict.fromkeys(str(n) for n in (namespaces or ("mining",)) if n))

    def _read(server=None):
        state = {}
        any_ok = False

        def fetch(ns):
            cmd = [kubectl] + (["--server", "https://%s" % server] if server else []) + [
                "-n", ns, "get", "deploy", "-o", "json"]
            try:
                completed = subprocess.run(
                    cmd, capture_output=True, text=True, timeout=4, check=False, env=env,
                )
            except (subprocess.TimeoutExpired, OSError):
                return None
            if completed.returncode != 0:
                return None
            return completed.stdout

        with ThreadPoolExecutor(max_workers=len(ns_list)) as pool:
            outputs = list(pool.map(fetch, ns_list))
        for ns, output in zip(ns_list, outputs):
            if output is None:
                continue
            any_ok = True
            try:
                for item in json.loads(output).get("items", []):
                    name = item["metadata"]["name"]
                    state[name] = {
                        "spec": item.get("spec", {}).get("replicas", 1),
                        "ready": item.get("status", {}).get("readyReplicas", 0) or 0,
                        "ns": ns,
                    }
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


def miner_record(host, config, entry, index, summary, reachable, paused,
                 host_nvidia, session_text=""):
    """One display-ready miner row from its summary.

    The record cannot tell which transport produced the summary — that is the
    point (contract §5): the ssh probes and the collector path hand over the
    SAME shapes, so this builder is shared, never forked. Shape guards keep a
    hostile collector payload (krash2 is quarantined) from becoming an
    exception: anything unusable degrades to a row that says so.
    """
    if not isinstance(summary, dict):
        summary = None
    gpus = summary.get("gpus") if summary else None
    if not isinstance(gpus, list):
        gpus = []
    # A CPU-only row (xmrig on krash3) has an empty gpus list but carries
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
        state = "paused"
    elif online:
        state = "mining"
    elif reachable:
        state = "offline"
    else:
        state = "unknown"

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
        "unit": entry.get("unit", ""),
        "port": entry["port"],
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
    llama-forge-4060-0 endpoint) ride along as `probe` and are MARKED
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
            desired, ready, state = None, None, "unknown"
        else:
            desired = k8s_state.get("spec")
            ready = k8s_state.get("ready")
            if desired == 0:
                state = "paused"
            elif (ready or 0) > 0:
                state = "active"
            else:
                state = "inactive"
        counts[state] = counts.get(state, 0) + 1
        # HyperQwen profile label: read HQ_PROFILE/MODE env from the live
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
            "ns": entry.get("ns", "mining"),
            "host": entry.get("host", ""),
            "gpu": entry.get("gpu", ""),
            "label": entry.get("label", workload_id),
            "model": live_model,
            "kind": entry.get("kind", "llm"),
            "variant": entry.get("variant", ""),
            # HyperQwen-only detail (empty elsewhere): A/B/C profile and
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
            # Static card note (e.g. the nexus 3060 Ti's arbitration by the
            # pause machinery) — display-only, never a control rule.
            "hint": entry.get("hint", ""),
        }
        if isinstance(probe, dict):
            row["probe"] = probe
        rows.append(row)
    return {"rows": rows, "counts": counts, "configured": len(rows), "error": ""}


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

            # One record builder for every transport (contract §5): the
            # collector and the ssh probes hand over the same shapes.
            record = miner_record(host, config, entry, i, summary, reachable,
                                  paused, host_nvidia, session_text=session_state)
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
        if _deploy.startswith("peakminer-"):
            _keys.add(_deploy[len("peakminer-"):])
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
            _record["pausedSince"] = _pause["ts"]
        _release = next((v for v in _views
                         if v["event"] in AUDIT_TERMINAL_EVENTS and not v["inferred"]), None)
        if _release:
            _record["lastReleasedBy"] = _release["actor"]
            _record["lastReleasedAt"] = _release["ts"]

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
        "totals": totals,
    }


def _runtime_dir():
    env = os.environ.get("XDG_RUNTIME_DIR")
    if env and os.path.isdir(env):
        return env
    candidate = f"/run/user/{os.getuid()}"
    if os.path.isdir(candidate):
        return candidate
    return "/tmp"


RUNTIME_DIR = _runtime_dir()
CACHE_PATH = f"{RUNTIME_DIR}/miners-poll-cache.json"
LOCK_PATH = f"{RUNTIME_DIR}/miners-poll.lock"
SNAPSHOT_PATH = f"{RUNTIME_DIR}/miners-snapshot.json"
DAEMON_LOCK_PATH = f"{RUNTIME_DIR}/miners-daemon.lock"
WAKE_PATH = f"{RUNTIME_DIR}/miners-poll.wake"
DAEMON_DEFAULT_INTERVAL = 10.0
DAEMON_MIN_INTERVAL = 2.0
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


def _write_snapshot(text):
    try:
        tmp = SNAPSHOT_PATH + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, SNAPSHOT_PATH)
    except OSError:
        pass


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _try_daemon_lock():
    """Single-instance lock for the background poller (one per user)."""
    import fcntl

    fd = os.open(DAEMON_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except OSError:
        os.close(fd)
        return None


def run_daemon(interval=DAEMON_DEFAULT_INTERVAL):
    """Background poller for the Omarchy panel.

    Polls on a fixed cadence and writes one atomic JSON snapshot. The QML side
    only watches that file, so the bar never waits on ssh, kubectl or a GPU
    probe. `refresh()` touches WAKE_PATH to request an immediate poll.
    """
    interval = max(DAEMON_MIN_INTERVAL, float(interval or DAEMON_DEFAULT_INTERVAL))
    lock = _try_daemon_lock()
    if lock is None:
        return 0  # another bar instance's daemon already owns the loop
    parent = os.getppid()
    try:
        while True:
            if os.getppid() != parent:
                break
            wake_mark = _mtime(WAKE_PATH)
            started = time.time()
            try:
                payload = poll_fleet()
                payload = dict(payload)
                payload["polledAt"] = time.time()
                text = json.dumps(payload, indent=2)
            except Exception as error:  # noqa: BLE001 - keep the last good snapshot
                text = json.dumps({"error": str(error), "polledAt": time.time()})
            _write_snapshot(text)
            _write_cache(text)
            while True:
                if os.getppid() != parent:
                    return 0
                remaining = interval - (time.time() - started)
                if remaining <= 0:
                    break
                if _mtime(WAKE_PATH) != wake_mark:
                    break
                time.sleep(min(0.25, remaining))
    finally:
        if lock is not None:
            os.close(lock)
    return 0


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
        with open("/tmp/miners-poll-audit.log", "a", encoding="utf-8") as handle:
            handle.write(
                f"{time.strftime('%H:%M:%S')} pid={_os.getpid()} parent={parent} "
                f"wall={millis}ms {reach or 'NO-DATA'}\n"
            )
    except Exception:  # noqa: BLE001 - diagnostics must never break the panel
        pass


if __name__ == "__main__":
    if "--daemon" in sys.argv:
        interval = DAEMON_DEFAULT_INTERVAL
        if "--interval" in sys.argv:
            index = sys.argv.index("--interval")
            if index + 1 < len(sys.argv):
                try:
                    interval = float(sys.argv[index + 1])
                except ValueError:
                    interval = DAEMON_DEFAULT_INTERVAL
        sys.exit(run_daemon(interval))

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
