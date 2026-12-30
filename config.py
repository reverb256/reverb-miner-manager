#!/usr/bin/env python3
"""Shared configuration for Reverb Miner Manager.

One JSON file drives the Omarchy plugin and the Windows manager-facing tools.
No host names, addresses, unit names, namespaces, or paths are compiled into
the repo; everything is data in the user's config file.

Config path precedence:
  1. --config PATH on the command line
  2. $REVERB_MINER_MANAGER_CONFIG
  3. ~/.config/reverb-miner-manager/config.json

The legacy $OMARCHY_MINERS_HOSTS / ~/.config/omarchy/miners-hosts.json file is
still accepted as an optional per-host field overlay for existing installs.
"""
from __future__ import annotations

import copy
import json
import os
import stat
import sys
from pathlib import Path

import state as state_mod

VERSION = 1
CONFIG_ENV = "REVERB_MINER_MANAGER_CONFIG"
LEGACY_HOSTS_ENV = "OMARCHY_MINERS_HOSTS"
LEGACY_HOSTS_PATH = "~/.config/omarchy/miners-hosts.json"
DEFAULT_CONFIG_PATH = "~/.config/reverb-miner-manager/config.json"

DEFAULT_CONFIG = {
    "version": VERSION,
    "defaults": {
        "gpuApiPath": "/summary",
        "probeHost": "127.0.0.1",
        "probeScheme": "http",
    },
    "processes": {
        "markers": [
            ["peakminer", "miner"],
            ["xmrig", "miner"],
            ["srbminer", "miner"],
            ["pearlhash", "miner"],
            ["llama-server", "llama.cpp"],
            ["llama-swap", "llama.cpp"],
            ["llama", "llama.cpp"],
            ["stabilitymatrix", "ComfyUI"],
            ["/opt/conda", "voice-models"],
            ["llmster", "LM Studio"],
            ["lm studio", "LM Studio"],
            ["ollama", "ollama"],
            ["vesktop", "desktop (vesktop)"],
            ["chromium", "browser"],
            ["chrome", "browser"],
            ["ffmpeg", "transcode"],
        ],
        "skip": [
            "dwm.exe", "logonui", "nvidia overlay", "crossdeviceresume", "nvcontainer",
            "explorer.exe", "searchhost", "textinputhost", "runtimebroker",
            "shellexperiencehost", "startmenuexperiencehost", "widgets.exe", "lockapp",
            "msedgewebview2", "phoneexperiencehost", "tabtip", "applicationframehost",
            "systemsettings.exe", "shellhost", "steamwebhelper",
        ],
    },
    "ssh": {
        "connect_timeout": 6,
        "server_alive_interval": 5,
        "control_persist": 60,
        "control_dir": "",
    },
    "timeouts": {
        "http_seconds": 3,
        "ssh_seconds": 25,
        "gpu_ssh_seconds": 30,
        "api_seconds": 8,
        "kubectl_seconds": 30,
        "gpu_kubectl_seconds": 8,
        "k8s_probe_seconds": 2,
        "mcp_seconds": 120,
        "broker_cache_seconds": 600,
        "poll_broker_cache_seconds": 30,
        "audit_resume_grace_seconds": 120,
    },
    "cache": {
        "gpu_ttl_seconds": 20,
        "models_ttl_seconds": 300,
    },
    "contract": {
        "inventory_dir": "",
        "broker_values": "",
        "default_namespace": "",
    },
    "swap": {
        "state_file": "",
        "receipt_dir": "",
        "min_fleet_hashrate_ratio": 0.85,
        "share_window_seconds": 600,
        "require_autotune_cache_version": True,
        "require_canary_first": True,
    },
    "state_machines": state_mod.DEFAULT_STATE_MACHINES,
    "fleet": {},
    "gpu": {},
    "ai_workloads": {},
    "ai_fleet": {
        "routerUrls": [],
        "namespaces": [],
        "modelDirs": [],
        "routerTokenFile": "",
        "clientTokenFile": "",
        "engineMetrics": [],
        "sourceNamespaces": [],
    },
    # Strata inference hosts: a flat map keyed by FLEET host names (the ssh
    # target, user, and ip are re-derived from `fleet`, never duplicated here).
    "strata": {},
    "k8s": {
        "namespace": "",
        "namespaces": [],
        "gpu_namespaces": [],
        "env_deployments": [],
        "workload_name_regex": "",
        "ai_workload_regex": "",
        "kubeconfig": "~/.kube/config",
        "endpoints_file": "~/.config/reverb-miner-manager/k8s-endpoints",
        "miner_api_key": {
            "env": "MINER_API_KEY",
            "secret_namespace": "",
            "secret_name": "",
            "secret_key": "api-key",
        },
        "broker": {
            "url": "",
            "namespace": "",
            "service": "miner-pause-broker",
            "port": 21570,
            "actor": "reverb-miner-manager",
            "gpu_prefix": "",
            "hold_timeout_seconds": 150,
        },
    },
    "telemetry": {
        "query_url": "",
        "fresh_seconds": 240,
        "verify_tls": False,
        "metrics": [
            "miner_up",
            "miner_hashrate_hs",
            "miner_power_watts",
            "miner_gpu_hashrate_hs",
            "miner_gpu_power_watts",
            "miner_gpu_temperature_celsius",
            "miner_gpu_fan_percent",
            "miner_gpu_utilization_percent",
            "miner_share_rate_per_hour",
            "miner_last_share_age_seconds",
        ],
    },
    "paths": {
        "cache_dir": "",
        "audit_log": "/tmp/reverb-miner-manager-poll-audit.log",
    },
    "revenue": {
        "pool_base_url": "https://pool.kryptex.com",
        "coingecko_url": "https://api.coingecko.com/api/v3/simple/price",
        "xmrchain_url": "https://xmrchain.net/api/networkinfo",
        "prl_pool_coin": "PRL",
        "prl_coin_id": "pearl-2",
        "xmr_pool_coin": "XMR",
        "xmr_coin_id": "monero",
        "xmr_block_reward": 0.6,
        "xmr_block_time_seconds": 120.0,
    },
    "mcp": {
        "enabled": True,
        "allow_control": False,
        "http": {
            "host": "127.0.0.1",
            "port": 8765,
            "token_env": "REVERB_MINER_MCP_TOKEN",
        },
    },
}


class ConfigError(ValueError):
    """Raised when the user configuration is missing when explicitly named or invalid."""


def bootstrap_env(argv=None) -> str:
    """Apply --config PATH from argv to the environment before module imports.

    Scripts call this at startup so `from fleet import ...` sees the requested
    file. Existing env configuration is never overwritten by an absent flag.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    for index, arg in enumerate(args):
        if arg == "--config":
            if index + 1 >= len(args):
                raise ConfigError("--config requires a path")
            os.environ[CONFIG_ENV] = args[index + 1]
            break
        if arg.startswith("--config="):
            value = arg.split("=", 1)[1]
            if not value:
                raise ConfigError("--config requires a path")
            os.environ[CONFIG_ENV] = value
            break
    return config_path()


def config_path(path=None) -> str:
    """Return the resolved config path (flag/env/default; not expanded)."""
    value = path or os.environ.get(CONFIG_ENV) or DEFAULT_CONFIG_PATH
    return str(Path(value).expanduser())


def explicit_config_requested() -> bool:
    return bool(os.environ.get(CONFIG_ENV))


def expand_path(value) -> str:
    return os.path.expanduser(str(value or ""))


def _deep_merge(base, override):
    if isinstance(base, dict) and isinstance(override, dict):
        merged = copy.deepcopy(base)
        for key, value in override.items():
            if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
                merged[key] = _deep_merge(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
        return merged
    return copy.deepcopy(override)


def _read_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    except ValueError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a JSON object")
    return data


def _load_legacy_host_overrides() -> dict:
    raw_path = os.environ.get(LEGACY_HOSTS_ENV) or expand_path(LEGACY_HOSTS_PATH)
    path = Path(raw_path).expanduser()
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _apply_legacy_host_overrides(config: dict) -> None:
    if not os.environ.get(LEGACY_HOSTS_ENV):
        return

    def merge_rows(rows: dict) -> None:
        for host, values in _load_legacy_host_overrides().items():
            if host not in rows or not isinstance(values, dict):
                continue
            for key, value in values.items():
                if isinstance(value, dict) and isinstance(rows[host].get(key), dict):
                    rows[host][key].update(value)
                else:
                    rows[host][key] = value

    merge_rows(config["fleet"])
    merge_rows(config["gpu"])


def _validate_pause_mode(value, path: str, errors: list[str]) -> None:
    if value not in (None, "", "pause", "stop"):
        errors.append(f"{path}: must be 'pause' or 'stop'")


def _normalize_fleet(fleet: dict, errors: list[str]) -> None:
    for host, spec in fleet.items():
        path = f"fleet.{host}"
        if not isinstance(spec, dict):
            errors.append(f"{path}: must be an object")
            continue
        spec.setdefault("ssh", host)
        spec.setdefault("local", False)
        spec.setdefault("user", "")
        if "pauseMode" in spec:
            _validate_pause_mode(spec.get("pauseMode"), f"{path}.pauseMode", errors)
        miners = spec.get("miners")
        if not isinstance(miners, list):
            errors.append(f"{path}.miners: must be a list")
            continue
        for index, miner in enumerate(miners):
            mpath = f"{path}.miners[{index}]"
            if not isinstance(miner, dict):
                errors.append(f"{mpath}: must be an object")
                continue
            port = miner.get("port")
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                errors.append(f"{mpath}.port: must be an integer from 1 to 65535")
            k8s = miner.get("k8s") if isinstance(miner.get("k8s"), dict) else {}
            if k8s:
                miner["k8s"] = k8s
                if not k8s.get("deploy"):
                    errors.append(f"{mpath}.k8s.deploy: required when k8s is set")
            if not miner.get("unit"):
                miner["unit"] = k8s.get("deploy") or f"{host}-{index + 1}"
            miner.setdefault("label", "")
            miner.setdefault("powerLimit", 0)
            if "pauseMode" in miner:
                _validate_pause_mode(miner.get("pauseMode"), f"{mpath}.pauseMode", errors)
            baseline = miner.setdefault("baseline", {"min": 0, "max": 0})
            if not isinstance(baseline, dict):
                errors.append(f"{mpath}.baseline: must be an object with min and max")
            else:
                baseline.setdefault("min", 0)
                baseline.setdefault("max", baseline.get("min", 0))
                if (not isinstance(baseline.get("min"), (int, float))
                        or not isinstance(baseline.get("max"), (int, float))
                        or baseline["min"] < 0 or baseline["max"] < baseline["min"]):
                    errors.append(f"{mpath}.baseline: min/max must satisfy 0 <= min <= max")


def _normalize_gpu(gpu: dict, errors: list[str]) -> None:
    for host, spec in gpu.items():
        path = f"gpu.{host}"
        if not isinstance(spec, dict):
            errors.append(f"{path}: must be an object")
            continue
        spec.setdefault("ssh", host)
        spec.setdefault("local", False)
        spec.setdefault("user", "")
        for key in ("models", "workloads", "gpu_notes"):
            value = spec.get(key, [])
            if not isinstance(value, list):
                errors.append(f"{path}.{key}: must be a list")
                spec[key] = []
            else:
                spec[key] = value
        for index, probe in enumerate(spec.get("workloads") or []):
            if not isinstance(probe, dict):
                errors.append(f"{path}.workloads[{index}]: must be an object")
                continue
            if not probe.get("type"):
                errors.append(f"{path}.workloads[{index}].type: required")
            if not probe.get("name"):
                errors.append(f"{path}.workloads[{index}].name: required")


def _normalize_ai_fleet(ai: dict, errors: list[str]) -> None:
    """ai_fleet is optional data: router URLs, namespaces, model directories.

    Everything is a list of strings; an empty section means the AI fleet
    collectors degrade on their own. The optional router token file unlocks
    authenticated `/metrics` and `/inspect`; source namespaces scope the
    pod-IP lookup used to attribute inference request origins (use "*" for
    every namespace). The GPU host list is reused from fleet, so nothing
    private is duplicated here."""
    for key in ("routerUrls", "namespaces", "modelDirs", "sourceNamespaces"):
        value = ai.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            errors.append(f"ai_fleet.{key}: must be a list of strings")
    for key in ("routerTokenFile", "clientTokenFile"):
        token_file = ai.get(key, "")
        if not isinstance(token_file, str):
            errors.append(f"ai_fleet.{key}: must be a string")
    engines = ai.get("engineMetrics", [])
    if not isinstance(engines, list):
        errors.append("ai_fleet.engineMetrics: must be a list of objects")
    else:
        for index, engine in enumerate(engines):
            path = f"ai_fleet.engineMetrics[{index}]"
            if not isinstance(engine, dict):
                errors.append(f"{path}: must be an object")
                continue
            for key in ("name", "url", "tokenFile", "lane", "host"):
                if key in engine and not isinstance(engine[key], str):
                    errors.append(f"{path}.{key}: must be a string")
            for key in ("name", "url"):
                if not str(engine.get(key) or "").strip():
                    errors.append(f"{path}.{key}: required")


def _normalize_strata(strata: dict, fleet: dict, errors: list[str]) -> None:
    """strata maps fleet host names to Strata OpenAI-compatible endpoints.

    Host keys must exist in `fleet`: the ssh target, user, and ip are
    re-derived from there, so no third host list is kept. Per-host keys:
    `port` (the /v1/models status probe and the stop lookup), `model` and
    `context` (the expected served identity — "" / 0 mean unchecked),
    `serveScript` (the Windows start script; start is refused without it),
    and `apiKey` (an optional bearer key; redaction masks it)."""
    for host, spec in strata.items():
        path = f"strata.{host}"
        if host not in fleet:
            errors.append(f"{path}: no fleet entry with this host name")
            continue
        if not isinstance(spec, dict):
            errors.append(f"{path}: must be an object")
            continue
        port = spec.setdefault("port", 8080)
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            errors.append(f"{path}.port: must be an integer from 1 to 65535")
        model = spec.setdefault("model", "")
        if not isinstance(model, str):
            errors.append(f"{path}.model: must be a string")
        context = spec.setdefault("context", 0)
        if isinstance(context, bool) or not isinstance(context, int) or context < 0:
            errors.append(f"{path}.context: must be a non-negative integer (0 = unchecked)")
        for key in ("serveScript", "apiKey"):
            value = spec.setdefault(key, "")
            if not isinstance(value, str):
                errors.append(f"{path}.{key}: must be a string")


def _normalize_ai(workloads: dict, namespace: str, errors: list[str]) -> None:
    for workload_id, entry in workloads.items():
        path = f"ai_workloads.{workload_id}"
        if not isinstance(entry, dict):
            errors.append(f"{path}: must be an object")
            continue
        entry.setdefault("deploy", workload_id)
        entry.setdefault("ns", namespace or "default")
        entry.setdefault("host", "")
        entry.setdefault("gpu", "")
        entry.setdefault("label", workload_id)
        entry.setdefault("kind", "llm")
        probe = entry.get("probe")
        if probe is not None and not isinstance(probe, dict):
            errors.append(f"{path}.probe: must be an object when set")


def validate_config(config: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["config: top level must be an object"]
    version = config.get("version", VERSION)
    if version != VERSION:
        errors.append(f"version: expected {VERSION}, got {version!r}")
    for section in ("defaults", "processes", "ssh", "timeouts", "cache", "contract", "swap",
                    "fleet", "gpu", "ai_workloads", "ai_fleet", "strata", "k8s", "telemetry",
                    "paths", "revenue", "mcp", "state_machines"):
        if not isinstance(config.get(section), dict):
            errors.append(f"{section}: must be an object")
    if errors:
        return errors
    defaults = config["defaults"]
    if not isinstance(defaults.get("gpuApiPath"), str):
        errors.append("defaults.gpuApiPath: must be a string")
    if not isinstance(defaults.get("probeHost"), str) or not defaults["probeHost"]:
        errors.append("defaults.probeHost: must be a non-empty string")
    if not isinstance(defaults.get("probeScheme"), str) or not defaults["probeScheme"]:
        errors.append("defaults.probeScheme: must be a non-empty string")

    processes = config["processes"]
    markers = processes.get("markers")
    if not isinstance(markers, list):
        errors.append("processes.markers: must be a list of [needle, label] pairs")
    else:
        for index, item in enumerate(markers):
            if (not isinstance(item, list) or len(item) != 2
                    or not all(isinstance(part, str) and part for part in item)):
                errors.append(f"processes.markers[{index}]: must be [needle, label]")
    skip = processes.get("skip")
    if not isinstance(skip, list) or any(not isinstance(item, str) for item in skip):
        errors.append("processes.skip: must be a list of process names")

    ssh = config["ssh"]
    for key in ("connect_timeout", "server_alive_interval", "control_persist"):
        value = ssh.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            errors.append(f"ssh.{key}: must be a positive number")
    if not isinstance(ssh.get("control_dir"), str):
        errors.append("ssh.control_dir: must be a string (empty means the runtime dir)")

    timeouts = config["timeouts"]
    for key in ("http_seconds", "ssh_seconds", "gpu_ssh_seconds", "api_seconds",
                "kubectl_seconds", "gpu_kubectl_seconds", "k8s_probe_seconds",
                "mcp_seconds", "broker_cache_seconds", "poll_broker_cache_seconds",
                "audit_resume_grace_seconds"):
        value = timeouts.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            errors.append(f"timeouts.{key}: must be a positive number")

    cache = config["cache"]
    for key in ("gpu_ttl_seconds", "models_ttl_seconds"):
        value = cache.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            errors.append(f"cache.{key}: must be a positive number")

    contract = config["contract"]
    for key in ("inventory_dir", "broker_values", "default_namespace"):
        if not isinstance(contract.get(key), str):
            errors.append(f"contract.{key}: must be a string")

    swap = config["swap"]
    for key in ("state_file", "receipt_dir"):
        if not isinstance(swap.get(key), str):
            errors.append(f"swap.{key}: must be a string")
    ratio = swap.get("min_fleet_hashrate_ratio")
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1:
        errors.append("swap.min_fleet_hashrate_ratio: must be a number greater than 0 and at most 1")
    window = swap.get("share_window_seconds")
    if isinstance(window, bool) or not isinstance(window, (int, float)) or window <= 0:
        errors.append("swap.share_window_seconds: must be a positive number")
    for key in ("require_autotune_cache_version", "require_canary_first"):
        if not isinstance(swap.get(key), bool):
            errors.append(f"swap.{key}: must be true or false")

    state_mod.validate_state_machines(config["state_machines"], errors)
    _normalize_fleet(config["fleet"], errors)
    _normalize_gpu(config["gpu"], errors)
    _normalize_ai_fleet(config["ai_fleet"], errors)
    _normalize_strata(config["strata"], config["fleet"], errors)
    k8s = config["k8s"]
    namespace = str(k8s.get("namespace") or "")
    _normalize_ai(config["ai_workloads"], namespace, errors)
    namespaces = k8s.get("namespaces")
    if namespaces is None or not isinstance(namespaces, list):
        errors.append("k8s.namespaces: must be a list")
    else:
        derived = []
        for value in [namespace, *[e.get("ns") for e in config["ai_workloads"].values()]]:
            if value and value not in derived:
                derived.append(str(value))
        if not namespaces:
            k8s["namespaces"] = derived
        else:
            for index, value in enumerate(namespaces):
                if not isinstance(value, str) or not value:
                    errors.append(f"k8s.namespaces[{index}]: must be a non-empty string")
    gpu_ns = k8s.get("gpu_namespaces")
    if gpu_ns is None:
        k8s["gpu_namespaces"] = list(k8s.get("namespaces") or [])
    elif not isinstance(gpu_ns, list) or any(not isinstance(v, str) or not v for v in gpu_ns):
        errors.append("k8s.gpu_namespaces: must be a list of namespace names")
    env_deploys = k8s.get("env_deployments", [])
    if not isinstance(env_deploys, list) or any(not isinstance(v, str) or not v for v in env_deploys):
        errors.append("k8s.env_deployments: must be a list of deployment names")
    regex = k8s.get("workload_name_regex")
    if regex is not None and not isinstance(regex, str):
        errors.append("k8s.workload_name_regex: must be a string")
    ai_regex = k8s.get("ai_workload_regex")
    if ai_regex is not None and not isinstance(ai_regex, str):
        errors.append("k8s.ai_workload_regex: must be a string")
    broker = k8s.get("broker")
    if not isinstance(broker, dict):
        errors.append("k8s.broker: must be an object")
    else:
        port = broker.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            errors.append("k8s.broker.port: must be an integer from 1 to 65535")
        timeout = broker.get("hold_timeout_seconds", 150)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout < 1:
            errors.append("k8s.broker.hold_timeout_seconds: must be a positive integer")
    key = k8s.get("miner_api_key")
    if not isinstance(key, dict):
        errors.append("k8s.miner_api_key: must be an object")
    telemetry = config["telemetry"]
    fresh = telemetry.get("fresh_seconds", 240)
    if isinstance(fresh, bool) or not isinstance(fresh, (int, float)) or fresh < 0:
        errors.append("telemetry.fresh_seconds: must be a non-negative number")
    if not isinstance(telemetry.get("verify_tls"), bool):
        errors.append("telemetry.verify_tls: must be true or false")
    metrics = telemetry.get("metrics", [])
    if not isinstance(metrics, list) or any(not isinstance(item, str) for item in metrics):
        errors.append("telemetry.metrics: must be a list of metric names")
    mcp = config["mcp"]
    if not isinstance(mcp.get("allow_control"), bool):
        errors.append("mcp.allow_control: must be true or false")
    http = mcp.get("http")
    if not isinstance(http, dict):
        errors.append("mcp.http: must be an object with host and port")
    else:
        host = http.get("host")
        port = http.get("port")
        if not isinstance(host, str) or not host:
            errors.append("mcp.http.host: must be a non-empty string")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            errors.append("mcp.http.port: must be an integer from 1 to 65535")
        token_env = http.get("token_env")
        if token_env is not None and (not isinstance(token_env, str) or not token_env):
            errors.append("mcp.http.token_env: must be a non-empty string when set")
    return errors


def _apply_state_machine_overrides(raw: dict, config: dict) -> None:
    """State machines are policy: a machine with `states` replaces the default.

    Other partial machine overrides replace the named key (for example `observe`)
    and keep dict order from the user's JSON, so observation priority and
    removed actions are not silently reintroduced by the default merge.
    """
    raw_machines = raw.get("state_machines") if isinstance(raw, dict) else None
    if not isinstance(raw_machines, dict):
        return
    machines = config.setdefault("state_machines", {})
    for name, spec in raw_machines.items():
        if not isinstance(spec, dict) or "states" in spec or name not in machines:
            machines[name] = copy.deepcopy(spec)
            continue
        merged = machines[name] if isinstance(machines[name], dict) else {}
        for key, value in spec.items():
            merged[key] = copy.deepcopy(value)
        machines[name] = merged


def load_config(path=None) -> dict:
    """Load, validate, and normalize the user config (or return empty defaults)."""
    requested = path or os.environ.get(CONFIG_ENV)
    target = Path(config_path(requested)).expanduser()
    if not target.is_file():
        if requested:
            raise ConfigError(f"config not found: {target}")
        config = copy.deepcopy(DEFAULT_CONFIG)
        errors = validate_config(config)
        if errors:
            raise ConfigError("; ".join(errors))
        return config
    raw = _read_json(target)
    config = _deep_merge(DEFAULT_CONFIG, raw)
    _apply_state_machine_overrides(raw, config)
    errors = validate_config(config)
    if errors:
        raise ConfigError("; ".join(f"{target}: {e}" for e in errors))
    _apply_legacy_host_overrides(config)
    return config


def redact(value, key=""):
    """Return a copy safe to show to a client: token/password values removed."""
    lowered = str(key).lower()
    if lowered.endswith("token") or "password" in lowered or lowered in ("secretvalue", "apikey"):
        return "***"
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def summary(config: dict) -> dict:
    """Small, machine-readable summary used by CLIs and MCP clients."""
    k8s = config.get("k8s") or {}
    fleet = config.get("fleet") or {}
    return {
        "path": config_path(),
        "version": config.get("version", VERSION),
        "hosts": sorted(fleet),
        "miners": sum(len(h.get("miners") or []) for h in fleet.values()),
        "gpuHosts": sorted((config.get("gpu") or {}).keys()),
        "aiWorkloads": sorted((config.get("ai_workloads") or {}).keys()),
        "strataHosts": sorted((config.get("strata") or {}).keys()),
        "stateMachines": sorted((config.get("state_machines") or {}).keys()),
        "k8sNamespace": k8s.get("namespace", ""),
        "k8sNamespaces": list(k8s.get("namespaces") or []),
        "mcp": {
            "enabled": bool((config.get("mcp") or {}).get("enabled")),
            "allowControl": bool((config.get("mcp") or {}).get("allow_control")),
        },
    }


def write_example(path=None, force=False) -> Path:
    """Install config.example.json as the user's config file."""
    target = Path(config_path(path)).expanduser()
    source = Path(__file__).resolve().parent / "config.example.json"
    if target.exists() and not force:
        raise ConfigError(f"config already exists: {target} (use --force to overwrite)")
    data = source.read_text(encoding="utf-8")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target.write_text(data, encoding="utf-8")
    try:
        os.chmod(target, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    return target


def default_config() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)


if __name__ == "__main__":
    # Tiny fallback if someone runs `python3 config.py`: print summary.
    try:
        cfg = load_config()
        print(json.dumps(summary(cfg), indent=2))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        sys.exit(1)
