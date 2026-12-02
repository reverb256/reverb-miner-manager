#!/usr/bin/env python3
"""The fleet definition. One source of truth for the panel and the CLI.

Unit names are DATA, never derived. Each host names its miners its own way:

  zephyr  Omarchy. Units are hand-managed in /etc/systemd/system, so LIVE
          SYSTEMD is the truth for this host — not any Nix config.
          -> peakminer-3060ti.service, peakminer-3090.service
  nexus   Omarchy (converted from NixOS). Hand-managed unit.
          -> peakminer-nexus-3060ti.service
  forge   Omarchy (reinstalled 2026-09-17). Persistent units
          peakminer-forge-4060-0/1.service with a direct ExecStart:
          /usr/local/bin/peakminer (fleet-consistent binary), no drop-ins.
          The old transient systemd-run drop-ins are dead: stopping one
          deletes it (the panel could never restart it), and reboots lose
          them — do not bring them back.
          -> peakminer-forge-4060-0.service, peakminer-forge-4060-1.service
  krash2  Windows 11, NSSM service (krash2 SSH alias, user 'krash')
          -> pearlhash (NSSM service name)
          Row data comes from the read-only collector (source=collector,
          windows-collector-contract.md); the ssh read stays as the fallback.
          The box is virus-quarantined: collector data is HOSTILE input and
          poll.py validates it before use. MONITOR-ONLY (control=none).
  krash3  Windows 11, the Kryptex desktop app (krash3 SSH alias, user `krash`).
          BOTH krash boxes log in as `krash` — never j_kro. j_kro is zephyr's
          account and has no rights on these Windows hosts, so a wrong user
          here turns every probe and every nssm control verb into a silent
          auth failure.
          Monitor-only — there is no unit to control. Data comes from the
          collector first (source=collector), falling back to the ssh read:
          the app's bundled miners — SRBMiner HTTP API for PRL,
          xmrig HTTP API for XMR (127.0.0.1 only; read over ssh), and
          nvidia-smi for the GPU.

Forge runs PERSISTENT units — standard systemctl-managed service files.
The old transient drop-in path (systemd-run + imp.sh scripts) is dead.

Deriving a unit from the API port (what this plugin used to do) matched no
unit on any host, so every pause silently did nothing. Verify a name against
the host with `systemctl is-active <unit>` before you change it here.

k3s MIGRATION (2026-09-21): the five Linux miners now run as k3s Deployments
in namespace `mining` (repo reverb256/mining-k8s + ArgoCD, root app
`mining-helm`). Each of those miners carries a "k8s" mapping; when present,
miner-control routes start/stop/restart/status through kubectl (runtime
control only — config changes go through git + ArgoCD). The systemd units are
stopped+disabled and remain the documented rollback path.
"""

from __future__ import annotations

import os

# Host-specific addresses are NOT stored here. A tracked file cannot carry the
# home LAN or tailnet layout (AGENTS.md: no personal details; the leakguard
# refuses a commit that does), so they come from a local, untracked file:
#
#   {"nexus": {"ip": "..."},
#    "krash2": {"ip": "...", "collector": {"url": "http://.../status.json"}}}
#
# Path: $OMARCHY_MINERS_HOSTS or ~/.config/omarchy/miners-hosts.json.
# Merged field-by-field per host. With no file the fleet still reads correctly
# wherever ~/.ssh/config names the hosts, because every probe targets `ssh`
# before `ip`.
HOSTS_CONFIG_ENV = "OMARCHY_MINERS_HOSTS"
HOSTS_CONFIG_PATH = "~/.config/omarchy/miners-hosts.json"

# host -> connection facts + configured miners.
#   local     run systemctl here instead of over ssh
#   unit      the EXACT systemd unit, verified on the host
#   platform  "linux" (default) or "windows" (NSSM services)
#   kind      "peakminer" (default) or "kryptex" (the Kryptex app rig)
#   control   "none" makes a host monitor-only (no unit to start/stop)
#   source    "collector" reads the host's read-only collector FIRST, with
#             the ssh probe as the fallback (windows-collector contract §5).
#             Any collector failure — timeout, non-200, oversized, bad JSON,
#             or a payload that fails validation — falls back to ssh, and
#             only when both fail does the host read as offline.
#   collector {"url", "timeout"}: endpoint facts for source=collector
#   auxPorts  ports the host's probe reads beyond its row miners (data, like
#             unit names — never derived from anything else)
def _host_overrides_path() -> str:
    """Return the local, untracked file holding host-specific addresses."""
    return os.environ.get(HOSTS_CONFIG_ENV) or os.path.expanduser(HOSTS_CONFIG_PATH)


def _load_host_overrides() -> dict:
    """Read the overrides file; {} when absent or unreadable."""
    import json

    try:
        with open(_host_overrides_path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _apply_host_overrides(fleet: dict) -> dict:
    """Merge local host overrides into the fleet table, per host and field."""
    for host, values in _load_host_overrides().items():
        if host not in fleet or not isinstance(values, dict):
            continue
        for key, value in values.items():
            if isinstance(value, dict) and isinstance(fleet[host].get(key), dict):
                fleet[host][key].update(value)
            else:
                fleet[host][key] = value
    return fleet


# `baseline` is the expected TH/s band at this card's power cap. It lives here,
# with the rest of the miner's measured configuration, and is handed to the
# panel on each row. Model.js deliberately has no name->band table: a new card
# or a re-capped one changes one entry here, not a second copy in JS.
FLEET = _apply_host_overrides({
    "zephyr": {
        "ip": "localhost",
        "local": True,
        # Read locally only when the poller runs ON zephyr (is_local() in
        # poll.py); from any other host it reads over this alias — the alias
        # must exist in that host's ~/.ssh/config (nexus has it).
        "ssh": "zephyr",
        "user": "j_kro",
        "miners": [
            {
                "port": 21553,
                "unit": "peakminer-3060ti.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-zephyr-3060ti"},
                "label": "RTX 3060 Ti",
                # 120, not 100: the MINIMUM WATTAGE directive is scoped to
                # the 2070 and the 4060s only (2026-12-02), so a 3060 Ti keeps
                # 120 W even though its own min_limit is 100.
                "powerLimit": 120,
                "baseline": {"min": 56, "max": 64},
            },
            {
                "port": 21554,
                "unit": "peakminer-3090.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-zephyr-3090"},
                "label": "RTX 3090",
                # 245, not 250 (2026-12-02): the verified Pearl top-efficiency
                # profile is core 1650 / mem 5001 / 245 W (~243 W drawn,
                # ~137.3 TH/s, ~565 GH/W). peakminer-zephyr-3090 now carries
                # --gpu-lcore/--gpu-lmem to match (mining-k8s PR #345).
                # baseline is NOT moved by that change: the band is 85-100 and
                # the lock is new to the live card, so re-measure before
                # tightening it — a lock that the silicon rejects shows up in
                # the peakminer log, not in this table.
                # 245: the verified Pearl top-efficiency profile (1650/5001,
                # ~243 W drawn, ~137.3 TH/s). MINIMUM WATTAGE is scoped to
                # the 2070 and the 4060s (2026-12-02), so this card keeps the
                # efficiency profile rather than its 100 W min_limit floor.
                "powerLimit": 245,
                "baseline": {"min": 85, "max": 100},
            },
        ],
    },
    "nexus": {
        # Address lives in the local overrides file (never in this repo).
        # The ssh alias carries the transport: ~/.ssh/config maps it to the
        # touchless key.
        "ssh": "nexus",
        "local": False,
        "user": "j_kro",
        "miners": [
            {
                "port": 21551,
                # Verified with `systemctl list-units` on the host: the unit is
                # hand-managed under Omarchy, not a NixOS drop-in.
                "unit": "peakminer-nexus-3060ti.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-nexus-3060ti"},
                "label": "RTX 3060 Ti",
                # 120, not 100: the MINIMUM WATTAGE directive is scoped to
                # the 2070 and the 4060s only (2026-12-02), so a 3060 Ti keeps
                # 120 W even though its own min_limit is 100.
                "powerLimit": 120,
                "baseline": {"min": 56, "max": 64},
            },
        ],
    },
    "forge": {
        # Reached by ssh alias: LAN :22 refuses on this box, so the alias
        # carries whichever address currently answers (the address itself
        # lives in the local overrides file, never in this repo).
        "ssh": "forge",
        "local": False,
        "user": "j_kro",
        # Persistent units: peakminer-forge-4060-0/1.service (NOT transient dropins).
        # The old transient imp.sh + systemd-run path is dead; these are standard
        # systemctl-managed units now.
        "miners": [
            {
                "port": 21550,
                "unit": "peakminer-forge-4060-0.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-forge-4060-0"},
                "label": "RTX 4060 #1",
                # 90, not 118 (2026-12-01): the fleet directive for 4060s is
                # 90 W and both forge cards now run it, in the manifests and
                # on the hosts (sentry's 4060 runs 89 W, krash2's runs 90 W).
                "powerLimit": 90,
                "baseline": {"min": 60, "max": 68},
            },
            {
                "port": 21552,
                "unit": "peakminer-forge-4060-1.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-forge-4060-1"},
                "label": "RTX 4060 #2",
                # 90, not 115 (2026-12-01): same directive as card #1.
                "powerLimit": 90,
                "baseline": {"min": 60, "max": 68},
            },
            {
                # RTX 2070 (TU106) added to forge 2026-12-02. lspci reports it
                # as 10de:1f07 [GeForce RTX 2070 Rev. A] at 0000:11:00.0, but
                # NO driver is bound to that device, so nvidia-smi does not
                # enumerate it and no miner can claim it yet. Binding needs root
                # on this host (`echo 0000:11:00.0 > /sys/bus/pci/drivers/
                # nvidia/bind` -> "Operation not permitted" here), so the row
                # reads offline until that is done.
                #
                # powerLimit 60 = MINIMUM WATTAGE, but UNVERIFIED on this
                # card: an unbound device reports no `power.min_limit`. 60 is
                # the documented floor for a TU106 2070 and must be corrected
                # from `nvidia-smi --query-gpu=power.min_limit` once it binds.
                # pearlfik1080's published RTX 2070 figure (~60.28 TH/s at
                # ~162 W) is a normal-cap number, NOT this cap.
                "port": 21556,
                "unit": "peakminer-forge-2070.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-forge-2070"},
                "label": "RTX 2070",
                "powerLimit": 60,
                "baseline": {"min": 0, "max": 0},
            },
        ],
    },
    "sentry": {
        # Read over this alias; the miner runs as a k3s Deployment, so the
        # panel reads the cluster object rather than a unit on the host.
        "ssh": "sentry",
        "local": False,
        "user": "j_kro",
        "miners": [
            {
                "port": 21555,
                # Adopted into helm/apps 2026-12-02 (mining-k8s PR #345): the
                # miner had been started out-of-band with no manifest in Git, so
                # the card was enumerated but no miner entry claimed it.
                "unit": "peakminer-sentry-4060-0.service",
                "k8s": {"ns": "mining", "deploy": "peakminer-sentry-4060-0"},
                "label": "RTX 4060",
                # 90 W: the same fleet directive as every other 4060.
                "powerLimit": 90,
                "baseline": {"min": 60, "max": 68},
            },
        ],
    },
    "krash2": {
        "ssh": "krash2",
        "local": False,
        "user": "krash",
        "platform": "windows",
        # Read-only collector (windows-collector-contract.md §4/§5). krash2 is
        # virus-quarantined: its payload is HOSTILE input, validated in poll.py
        # before use and never interpolated into a shell, a path, or a unit
        # name. Any collector failure falls back to the ssh probe below.
        "source": "collector",
        # Collector endpoint: host-specific, from the local overrides file.
        # Declared so a payload's ports are checked against a known set.
        # NSSM control over ssh: the collector stays report-only, but the
        # service itself is addressable through nssm.exe. pearlhash is
        # NOT_PAUSABLE, so pause/resume map to stop/start (pauseMode).
        "control": "nssm",
        "nssmPath": "C:\\ProgramData\\chocolatey\\lib\\NSSM\\tools\\nssm.exe",
        "pauseMode": "stop",
        "miners": [
            {
                "port": 4069,
                "unit": "pearlhash",
                "label": "RTX 4060",
                # 90, not 115 (2026-12-02): the fleet directive is 90 W for
                # every 4060 and krash2's NSSM service already runs
                # --gpu-power 90 (measured 89.98 W drawn).
                "powerLimit": 90,
                "baseline": {"min": 60, "max": 68},
            },
        ],
    },
    "krash3": {
        "ssh": "krash3",
        "local": False,
        # `krash`, not j_kro: this is the Windows account that owns the NSSM
        # services on both krash hosts (verified with `whoami` -> krash3\krash).
        "user": "krash",
        "platform": "windows",
        # The Kryptex desktop app is no longer the only miner on krash3:
        # NSSM services `krash-gpu-miner` (peakminer) and `krash-cpu-miner`
        # (xmrig) are controlled by the Krash Miner Manager WPF app and can
        # also be paused/resumed/started/stopped from this panel over ssh via
        # `nssm.exe` at C:\peakminer\nssm.exe.
        "control": "nssm",
        "kind": "kryptex",
        "nssmPath": "C:\\peakminer\\nssm.exe",
        "gpuService": "krash-gpu-miner",
        "cpuService": "krash-cpu-miner",
        # Current mining software per slot; the WPF app's software selector
        # writes to NSSM (miner-control `set` path) and poll.py reports the
        # active binary from the NSSM config.
        "software": {
            "gpu": "peakminer",
            # srbminer, not xmrig (2026-12-01): there is NO xmrig binary on
            # krash3 — C:\peakminer\xmrig.exe does not exist, so service
            # krash-cpu-miner could never start (SERVICE_STOPPED on every
            # START). It is repointed at srbminer.exe with randomx args and is
            # Running. xmrig stays listed below as an option but needs its
            # binary deployed first.
            "cpu": "srbminer",
        },
        "softwareOptions": {
            "gpu": [
                {"key": "peakminer", "displayName": "peakminer", "binary": "C:\\peakminer\\peakminer.exe"},
                {"key": "srbminer", "displayName": "SRB Miner", "binary": "C:\\peakminer\\srbminer.exe"},
            ],
            "cpu": [
                {"key": "xmrig", "displayName": "XMRig", "binary": "C:\\peakminer\\xmrig.exe"},
                {"key": "srbminer", "displayName": "SRB Miner", "binary": "C:\\peakminer\\srbminer.exe"},
            ],
        },
        # Read over the collector first (both miner APIs bind 127.0.0.1), with
        # the ssh/Kryptex read as the fallback when the collector fails. Until
        # 2026-12-01 the collector served only the CPU lane, because its mask
        # broke its own JSON re-check for any body carrying "user"/"wallet";
        # that is why this profile read over ssh. Fixed host-side, so the
        # collector is the primary again (and it also carries the session fact).
        "source": "collector",
        "auxPorts": [12000],
        "miners": [
            {
                # The bundled SRBMiner's API port on the host (the PRL miner).
                "port": 4069,
                # NSSM service identity for the GPU miner slot.
                "unit": "krash-gpu-miner",
                # RTX 5060 Ti, not 4060 (2026-12-01): the card was renamed
                # with the KMM takeover and this label is what the panel and
                # the manifest both read. nvidia-smi reports "NVIDIA GeForce
                # RTX 5060 Ti", driver 32.0.16.2147, pci 08:00.0.
                "label": "RTX 5060 Ti",
                # 150, not 115: the 5060 Ti's power floor is hardware-fixed
                # (peakminer logs "power limit 105 W out of range
                # [150-198 W] - skipped"), so anything under 150 is ignored
                # by the card. Default 180 W, max 198 W, min 150 W.
                "powerLimit": 150,
                "baseline": {"min": 88, "max": 96},
            },
            {
                # CPU: bundled xmrig's API port on the host (127.0.0.1 only,
                # read over one ssh session together with nvidia-smi).
                "port": 12000,
                # NSSM service identity for the CPU miner slot.
                "unit": "krash-cpu-miner",
                "label": "CPU",
                "powerLimit": 0,
                # SRBMiner has no xmrig-format API, so the CPU row reads
                # offline until its --api-enable endpoint is wired into poll.py.
                "baseline": {"min": 0, "max": 0},
            },
        ],
    },
})


# Same mux options as poll.py: every bar on every monitor runs its own copy,
# so sessions to one host overlap several times a minute. One shared master
# connection removes the connect/kex/auth churn and makes repeat probes fast.
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=6",
    # One connection per host instead of one per miner. The miner APIs bind
    # 127.0.0.1 only, so each remote host needs a curl run on the host itself;
    # opening a session per port trips sshd's MaxStartups throttling
    # (kex_exchange_identification: Connection reset by peer) and every probe
    # after the first fails.
    "-o", "ServerAliveInterval=5",
    "-o", "ControlMaster=auto",
    "-o", f"ControlPath=/run/user/{os.getuid()}/ssh-miners-%C",
    "-o", "ControlPersist=60",
]


# ---------------------------------------------------------------------------
# GPU + workload inventory (read-only) — one source of truth for gpu.py.
#
# This is DATA about where things live, not code. gpu.py probes each host in
# ONE ssh session per refresh: nvidia-smi, amdgpu sysfs, model-server
# endpoints on 127.0.0.1 (the same loopback rule the miner APIs follow), and
# a bounded model-file find where roots are configured.
#
#   gpu_note          per-GPU reliability overrides (matched on the GPU name)
#   powerFallback     true = also run `nvidia-smi -q -d POWER`; some builds
#                     report an N/A instantaneous draw and the Power Samples
#                     average is the only usable number
#   models            on-disk model roots; depth = find -maxdepth
#   workloads         endpoint probes. type:
#                     llama_server / llama_swap / lmstudio / ollama /
#                     comfyui / http / transcodes / k8s_deploy
# ---------------------------------------------------------------------------
GPU_FLEET = {
    "zephyr": {
        "ssh": "zephyr",
        "local": True,
        "user": "j_kro",
        "gpu_notes": [
            {
                "match": "3090",
                "tempReliable": False,
                "fanReliable": False,
                "note": "EVGA hybrid: onboard fan/temp sensors are unreliable — not alerted on",
            },
        ],
        "models": [
            {"path": "~/models", "depth": 3},
            {"path": "~/StabilityMatrix/Models", "depth": 3},
            {"path": "~/.cache/huggingface/hub", "depth": 4},
        ],
        "workloads": [
            # Host-level llama-swap on zephyr, verified 2026-11-27:
            #   /opt/llama-swap/llama-swap -config /etc/llama-swap/config.yaml
            #     -listen 0.0.0.0:21590  -> / answers 302
            # This is the 3090 lane's model endpoint. The old :1235 PAIR
            # aggregator probe is gone: nothing listens there and no peer
            # service exists, so it only produced dead rows. Fleetrouter is
            # the local router now; PAIR / LM Studio / llmster are retired
            # (#18) and must not be re-added.
            {"type": "llama_swap", "name": "llama-zephyr-3090", "kind": "llm", "port": 21590},
            # k3s ComfyUI on the 3090 (NodePort published on every node).
            {"type": "comfyui", "name": "ComfyUI", "kind": "image", "port": 32188},
            # k3s voice-models (TTS) on the 3060 Ti (NodePort).
            {"type": "http", "name": "voice-models", "kind": "audio", "port": 30805,
             "healthPath": "/health"},
            # k3s YuE2 music generator — scaled to 0 when idle (deployment spec
            # is the truth; the service is only probed while replicas > 0).
            {"type": "k8s_deploy", "name": "yue2", "kind": "audio",
             "namespace": "mining", "deploy": "yue2-zephyr",
             "serviceIP": "10.43.95.191", "port": 8080},
        ],
    },
    "nexus": {
        "ssh": "nexus",
        "local": False,
        "user": "j_kro",
        "models": [
            {"path": "~/models", "depth": 3},
        ],
        # No local model-server endpoints on nexus. Verified 2026-11-27:
        # nothing listens on :1235 (old llmster/LM Studio probe) or :11434
        # (old ollama probe), and no such k3s Deployment/Service exists. The
        # Nexus 4B lane is a k3s Deployment, represented in AI_WORKLOADS.
        # PAIR / LM Studio / llmster are retired (#18); do not re-add probes.
        "workloads": [],
    },
    "forge": {
        "ssh": "forge",
        "local": False,
        "user": "j_kro",
        "powerFallback": True,
        "models": [
            {"path": "~/models", "depth": 3},
            {"path": "/models", "depth": 3},
        ],
        "workloads": [
            # llama-server trio: 4060 #0, 4060 #1, and the AMD (Vulkan) card.
            # The 5700 XT lane is scaled to 0, so its probe reads offline until
            # that Deployment is started — that is a state, not stale config.
            # The old :1235 (LM Studio) and :11434 (ollama) probes are removed:
            # verified 2026-11-27 that neither port has a listener or a k3s
            # Service on this host.
            {"type": "llama_server", "name": "llama-forge-4060-0", "kind": "llm", "port": 21582},
            {"type": "llama_server", "name": "llama-forge-4060-1", "kind": "llm", "port": 21583},
            {"type": "llama_server", "name": "llama-forge-5700xt", "kind": "llm", "port": 21580},
        ],
    },
    "sentry": {
        "ssh": "sentry",
        "local": False,
        "user": "j_kro",
        "transcodes": True,
        "models": [],
        "workloads": [
            # Jellyfin runs as a k3s pod on sentry-agent; each transcode is a
            # jellyfin-ffmpeg process visible to the host (`pgrep -x ffmpeg`).
            {"type": "transcodes", "name": "Jellyfin", "kind": "transcode"},
        ],
    },
    "krash2": {
        "ssh": "krash2",
        "local": False,
        "user": "krash",
        "platform": "windows",
        "powerFallback": True,
        "models": [],
        "workloads": [],
    },
    "krash3": {
        "ssh": "krash3",
        "local": False,
        "user": "krash",  # never j_kro — see the FLEET header
        "platform": "windows",
        "powerFallback": True,
        # Monitor-only (Kryptex app): GPU row only.
        "models": [],
        "workloads": [],
    },
}


# ---------------------------------------------------------------------------
# AI workload registry — the k3s Deployments in namespace `mining` that serve
# models (llama.cpp, ComfyUI, YuE2). One source of truth for ai-control,
# poll.py and the panel: workload ids are DATA, never derived.
#
# Runtime control only (start/stop/restart/switch); config changes go through
# git (reverb256/mining-k8s) + ArgoCD, same rule as the miners.
#
#   host         the fleet host whose GPU runs it
#   gpu          the card (display)
#   label        human label (row tooltip / detail)
#   kind         llm | image | audio — display grouping
#   probe        the GPU_FLEET workload probe (host + probe name) this
#                deployment answers as, when one exists — its health and
#                loaded-model detail ride along on the panel row
#   switchGroup  mutually-exclusive model variants that share ONE GPU:
#                starting one is meant to stop the others (the panel's
#                switch action; `ai-control switch <id>`). Only variants of
#                the same card may share a group.
#   variant      the short label the switch chip shows for this member
AI_WORKLOADS = {
    "llama-forge-4060-0": {
        "ns": "mining", "deploy": "llama-forge-4060-0",
        "host": "forge", "gpu": "RTX 4060 #1",
        "label": "llama.cpp · 4060 #1", "kind": "llm",
        "probe": {"host": "forge", "name": "llama-forge-4060-0"},
    },
    "llama-forge-4060-1": {
        "ns": "mining", "deploy": "llama-forge-4060-1",
        "host": "forge", "gpu": "RTX 4060 #2",
        "label": "llama.cpp · 4060 #2", "kind": "llm",
        "probe": {"host": "forge", "name": "llama-forge-4060-1"},
    },
    "llama-forge-5700xt": {
        "ns": "mining", "deploy": "llama-forge-5700xt",
        "host": "forge", "gpu": "RX 5600/5700 (Navi 10)",
        "label": "llama.cpp · RX 5700 XT (Vulkan)", "kind": "llm",
        "probe": {"host": "forge", "name": "llama-forge-5700xt"},
    },
    "llama-forge-5700xt-1": {
        "ns": "mining", "deploy": "llama-forge-5700xt-1",
        "host": "forge", "gpu": "RX 5600/5700 (Navi 10)",
        "label": "llama.cpp · RX 5700 XT #2 (Vulkan)", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "llama-nexus-3060ti": {
        "ns": "mining", "deploy": "llama-nexus-3060ti",
        "host": "nexus", "gpu": "RTX 3060 Ti",
        "label": "llama.cpp · 3060 Ti", "kind": "llm",
        # This card is arbitrated by the pause machinery (miner-pause-watchdog,
        # ns mining): the miner wins contention, and a member scaled up while
        # peakminer-nexus-3060ti runs is force-scaled back to 0 within one
        # 30 s sweep (reason=miner-running, seen 2026-10-16). Not a plugin
        # rule — the panel only says so.
        "hint": "arbitrated card: the miner wins contention; the pause "
                "machinery force-scales llama back to 0 while "
                "peakminer-nexus-3060ti runs",
    },
    "llama-nexus-cpu": {
        "ns": "mining", "deploy": "llama-nexus-cpu",
        "host": "nexus", "gpu": "",
        "label": "llama.cpp · nexus CPU", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    # One card, one canonical front: mining-k8s pins `bonsai2.5-27b-ptq1-mtp`
    # for the 3090 and forbids a second variant in functional values
    # (tests/test_lane_identity_contract.py). No switch group remains.
    "llama-zephyr-3090": {
        "ns": "mining", "deploy": "llama-zephyr-3090",
        "host": "zephyr", "gpu": "RTX 3090",
        "label": "llama.cpp · 3090", "kind": "llm",
        "probe": {"host": "zephyr", "name": "llama-zephyr-3090"},
    },
    # Retired lane: disabled in mining-k8s but still present in ns mining at
    # replicas 0 because ArgoCD prunes nothing. Kept registered so G39 reads
    # live reality honestly; never revived and never a switch target.
    "llama-zephyr-3090-pq2": {
        "ns": "mining", "deploy": "llama-zephyr-3090-pq2",
        "host": "zephyr", "gpu": "RTX 3090",
        "label": "llama.cpp · 3090 pq2 (retired)", "kind": "llm",
        "hint": "retired in mining-k8s; live orphan scaled to 0 — do not start",
    },
    "yue2-zephyr": {
        "ns": "mining", "deploy": "yue2-zephyr",
        "host": "zephyr", "gpu": "RTX 3090",
        "label": "YuE2 music", "kind": "audio",
        "probe": {"host": "zephyr", "name": "yue2"},
    },
    "comfyui-zephyr": {
        "ns": "mining", "deploy": "comfyui-zephyr",
        "host": "zephyr", "gpu": "RTX 3090",
        "label": "ComfyUI", "kind": "image",
        "probe": {"host": "zephyr", "name": "ComfyUI"},
    },
    # Live in k3s ns `mining` but not controlled from the panel (no probe,
    # no switch group, no host/gpu pin). Read-only rows so they are visible
    # alongside the managed workloads instead of being invisible.
    "llama-zephyr-3060ti": {
        "ns": "mining", "deploy": "llama-zephyr-3060ti",
        "host": "zephyr", "gpu": "RTX 3060 Ti",
        "label": "llama.cpp · 3060 ti", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "llama-sentry-5600xt-chat": {
        "ns": "mining", "deploy": "llama-sentry-5600xt-chat",
        "host": "sentry", "gpu": "RX 5600/5700 (Navi 10)",
        "label": "llama.cpp · chat (sentry)", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "llama-sentry-5600xt-embed": {
        "ns": "mining", "deploy": "llama-sentry-5600xt-embed",
        "host": "sentry", "gpu": "RX 5600/5700 (Navi 10)",
        "label": "llama.cpp · embed (sentry)", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "llama-sentry-5600xt-rerank": {
        "ns": "mining", "deploy": "llama-sentry-5600xt-rerank",
        "host": "sentry", "gpu": "RX 5600/5700 (Navi 10)",
        "label": "llama.cpp · rerank (sentry)", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "fleet-llm-router": {
        "ns": "mining", "deploy": "fleet-llm-router",
        "host": "", "gpu": "",
        "label": "fleet-llm-router", "kind": "llm",
        "hint": "live in k3s; not panel-controlled",
    },
    "music-site": {
        "ns": "mining", "deploy": "music-site",
        "host": "", "gpu": "",
        "label": "music-site", "kind": "audio",
        "hint": "live in k3s; not panel-controlled",
    },
    "sunolocal-source": {
        "ns": "mining", "deploy": "sunolocal-source",
        "host": "", "gpu": "",
        "label": "sunolocal-source", "kind": "audio",
        "hint": "live in k3s; not panel-controlled",
    },
}


def switch_siblings(workload_id):
    """Workload ids that share a switchGroup with `workload_id` (in registry
    order). Empty when the workload has no group — a switch is then refused."""
    entry = AI_WORKLOADS.get(workload_id) or {}
    group = entry.get("switchGroup")
    if not group:
        return []
    return [
        other for other, config in AI_WORKLOADS.items()
        if other != workload_id and config.get("switchGroup") == group
    ]


def hosts():
    """Host names in a stable order."""
    return list(FLEET.keys())


def find_miner(host, unit):
    """The configured miner for one host/unit pair, or None."""
    config = FLEET.get(host)
    if not config:
        return None
    for miner in config["miners"]:
        if miner["unit"] == unit or miner["unit"] == f"{unit}.service":
            return miner
    return None
