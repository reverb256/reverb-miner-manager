# Reverb Miner Manager

Fleet-wide GPU work management for the Omarchy bar, plus a native Windows WPF
manager, built around one principle: **nothing machine-specific is compiled in**.
Hosts, miners, deployments, namespaces, endpoints, paths, and MCP settings all
come from a JSON config file.

The repo was formerly `omarchy-miners` and absorbed the Windows manager formerly
called Krash Miner Manager. The plugin id stays `io.github.reverb256.miners` so
existing installs and pins keep working.

## What's here

- **Omarchy plugin** (repo root): `manifest.json`, `BarWidget.qml`, `Panel.qml`,
  `poll.py`, `gpu.py`, `miner-control`, `ai-control`, `strata-control`,
  `ai-fleet.py`, `reconcile.py`, `swap.py`, `reverb-miner-swap`, `prl-revenue`,
  `xmr-revenue`.
- **Config tooling**: `reverb-miner-config` and `config.example.json`.
- **MCP**: `reverb-miner-mcp` (Python stdio + optional HTTP JSON-RPC server) and
  `mcp.example.json` for MCP clients. AI fleet state is exposed read-only as
  `ai_fleet_status` (router health, VictoriaMetrics 5m gateway stats, true
  inference lane availability/activity, in-flight seats, and recent/in-flight
  inference request origins). Strata hosts are exposed read-only as
  `strata_status` and controlled through `strata_control`
  (`mcp.allow_control`).
- **Windows manager**: `windows/ReverbMinerManager/` (WPF, .NET 10, win-x64).

## Quick start

Requirements: Python 3.10+ (standard library only). Optional: `kubectl`,
`ssh`, `nvidia-smi`, and a Kubernetes cluster or pause broker for control/MCP
status. The Windows app needs Windows 10/11 and .NET 10.

1. Install the plugin: clone this repo or link it into your Omarchy plugin
   directory as `~/.config/omarchy/plugins/io.github.reverb256.miners`, then
   enable the bar widget.
2. Create a config:

   ```bash
   ./reverb-miner-config init
   $EDITOR ~/.config/reverb-miner-manager/config.json
   ./reverb-miner-config validate
   ```

3. Check the first poll:

   ```bash
   python3 poll.py | python3 -m json.tool | head
   ```

`config.example.json` is a complete, single-host starter. For fleet installs,
add entries under `fleet`, `gpu`, and `ai_workloads`. The tracked fixture
`tests/fixtures/config.json` shows a three-host setup (local Kubernetes miner,
remote SSH/API miner, and legacy NSSM host) without any private inventory.

### Config path

Precedence for every Python entry point:

1. `--config PATH` (where the script has argument parsing). `fleet.py` also
   scans `sys.argv` for `--config` before loading, so every script that imports
   it supports the flag.
2. `$REVERB_MINER_MANAGER_CONFIG`
3. `~/.config/reverb-miner-manager/config.json`

The legacy `$OMARCHY_MINERS_HOSTS` per-host overlay is still applied when set.
Top-level config sections:

| Section | Purpose |
|---|---|
| `fleet` | Hosts, SSH/IP/local flags, miners (port, unit, label, power limit, baseline alert band, optional `k8s.ns`/`k8s.deploy`, optional `pauseMode`) |
| `gpu` | GPU host probes, CPU power flag, model/workload definitions, optional `cpuPower` |
| `ai_workloads` | Managed deployments, namespace, host/GPU labels, optional probe and `switchGroup` |
| `ai_fleet` | Router URLs, optional `clientTokenFile` for authenticated `/v1/models`, optional `routerTokenFile` (operator) for `/metrics` + `/inspect` + `/roster`, optional `engineMetrics` for direct inference-engine `/metrics` JSON (`name`, `url`, `tokenFile`, optional `lane`, optional `host`), AI namespaces/model directories, and `sourceNamespaces` for pod/IP request-origin lookup (`["*"]` = all namespaces) |
| `strata` | OpenAI-compatible inference endpoints keyed by fleet host name: `port` (default 8080), expected `model` / `context` (`""` / `0` = unchecked), `serveScript` (the Windows start script), optional `apiKey` (bearer) |
| `k8s` | Namespaces, kubeconfig, endpoints file, optional Secret lookup, broker URL/namespace/service/port/actor/prefix |
| `telemetry` | Optional VictoriaMetrics/telemetry query URL (also feeds the gateway 5m stats), freshness window, metric names, TLS verify |
| `paths` | Optional cache directory and audit log path |
| `revenue` | Pool, CoinGecko, and network-info URLs plus coin ids/reward parameters |
| `defaults` | Shared probe defaults: `gpuApiPath`, `probeHost`, `probeScheme` |
| `processes` | GPU process owner `markers` (`[[needle, label], ...]`) and `skip` names |
| `ssh` | `connect_timeout`, `server_alive_interval`, `control_persist`, `control_dir` |
| `timeouts` | HTTP, SSH, GPU SSH, API, kubectl, k8s probe, MCP, broker cache, and audit grace timeouts in seconds |
| `cache` | `gpu_ttl_seconds`, `models_ttl_seconds` |
| `contract` | Optional cross-repo contract check: `inventory_dir` of FleetApplication YAML files, `broker_values` values.yaml, and `default_namespace` fallback |
| `swap` | Card swap policy: `state_file`, `receipt_dir`, `min_fleet_hashrate_ratio`, `share_window_seconds`, `require_autotune_cache_version`, `require_canary_first` |
| `state_machines` | Declarative `miner`, `workload`, `reconcile`, and `swap` machines: `states`, `initial`, `transitions`, `actions`, `guards`, and ordered `observe` rules |
| `mcp` | `enabled`, `allow_control`, HTTP host/port/token env |

Defaults are generic: no host, address, namespace, or miner prefix is required.
Each workload probe can override the base URL with `baseUrl` or
`host` + `scheme`, and override endpoint paths with `paths` (for example
`{"health": "/ready", "running": "/api/running"}`); vLLM metric filtering uses
`metricsRegex`. `state_machines.<name>.observe` maps named boolean signals to a
state in key order, with `default` as the fallback. `state_machines.miner.actions`
also gates which control actions the MCP server accepts, and
`state_machines.workload.actions` gates the Strata start/stop path the same way.

### Inference request origins

`ai-fleet.py` reads recent and in-flight request metadata from the router's
`/inspect` endpoint when `ai_fleet.routerTokenFile` points to an operator bearer
token file; `/v1/models` uses `ai_fleet.clientTokenFile` (a client-scoped token).
The panel's collapsed **Inference sources** section
resolves each request's `client_ip` against non-host-network pod IPs, Kubernetes
node internal IPs, configured `fleet` host `ip` values, and loopback to label
the caller (namespace/pod, node, host, local, or raw IP). Each completed origin
carries call counts, models, upstream lanes, tool names, last status, and
duration; the tooltip holds the full detail. When `/inspect` exposes live
`active` entries, the expanded section shows an **In flight right now** list
with active request count, phase, elapsed time, model, upstream lane, and tools,
and the collapsed summary names the active caller. The desktop card and bar
tooltip also surface the active source.

`ai_fleet.sourceNamespaces` scopes the pod lookup: list the namespaces to query,
or use `["*"]` for all namespaces; leaving it empty reuses `ai_fleet.namespaces`.
The collector strips prompt/body previews at ingestion — only allowlisted
metadata is emitted to QML and MCP, never user content or the bearer token.
When no token is configured, `/metrics` and `/inspect` are skipped and the panel
reports the origins as unavailable rather than sending repeated 401 requests.

### Inference load telemetry

When `ai_fleet.routerTokenFile` points at the operator token, `ai-fleet.py`
also reads the gateway's Prometheus counters and adds a live `inference`
section: rolling decode and prefill tok/s (now and 5-minute), TTFT p50/p95
from the TTFT histogram, in-flight and admission-wait counts, token totals,
and one row per gateway client (`client` label) with its tok/s, TTFT and
tokens. Rates come from a small local snapshot history at
`~/.cache/reverb-miner-manager/ai-fleet-history.json` (override with
`$AI_FLEET_HISTORY_FILE`; `paths.cache_dir` moves the directory), so no
separate metrics backend is required. Until the history has two samples the
HUD falls back to the lifetime output/stream average and the lifetime TTFT
histogram instead of showing a stale number. The panel's **Inference load**
section, the desktop card HUD strip, and the bar tooltip and bar text surface
these figures.

The collector also keeps the gateway's safety and admission facts: safeguard
verdicts (`flagged`/`not_flagged`), moderation flags by category, admission
grants, admission wait percentiles per priority, per-endpoint request latency
(percentiles grouped by endpoint and method), `/healthz` `ready`/`warmed` with
per-upstream warmth, `/roster` `denyGpus`/`auto`/`tierMap`/`discoveryError`,
and the `/inspect` `injection_score`. The panel's **Gateway** shelf shows them
when expanded; the desktop card labels a gateway that is not ready or still
warming, and the bar tooltip carries the same readiness line. Counters that the
gateway does not emit (moderation off) stay absent instead of reading as zero.

### Card overview

The desktop card is the at-a-glance layer. One glass surface holds a flat
editorial layout instead of nested tiles: a compact brand header with the mode
word (`AI`, `MINER`, or `HYBRID`), a pulsing live-poll dot and Refresh; a flat
hero with the display hashrate, power and estimated day, and an animated
expected-band meter; a segmented fleet-status rail with a dot legend; then
errors and GPU alerts, a quiet two-column AI and Gateway signal strip, and one
calm row per machine. Long alert, AI, Gateway, and machine-row text wraps onto
extra lines instead of clipping. Clicking a GPU row expands its machine drawer
in place. The card never opens the panel on click.

The panel mirrors the card's visual language: the same flat brand rail and mode
chip, the same hero layout in `SummaryStrip` (hashrate, expected-band meter,
power/poll columns, segmented status rail), and flat hairline-separated
`CollapseLine` disclosure rows instead of boxed shelf tiles. Everything deeper
stays behind expanding a row: AI models, Gateway facts, Inference load, Lanes
drill-down, Inference engine cards, Strata, Inference sources, earnings,
history, workloads, K8s GPU and models on disk. A GPU row in the panel expands
the same two-layer machine drawer (overview, then **Show more detail**).

### Live polling and shared cache

`ai-fleet.py --live` is a fast tier that fetches only `/healthz`, `/metrics`
and the configured engine `/metrics` endpoints; it skips `/v1/models`,
`/inspect`, `/roster`, VictoriaMetrics, Kubernetes and disk scans. `Main.qml`
runs it every 2 s while the fleet is busy (in-flight requests or a running
engine) and every 5 s while idle; the full collector still runs every 30 s for
lanes, origins, VM stats, pods and GPU data. Both modes go through a shared
cache with a single-flight lock per mode (`ai-fleet-live.json` and
`ai-fleet-full.json` under the cache directory; override the directory with
`$AI_FLEET_CACHE_DIR`, disable with `$AI_FLEET_NO_CACHE=1`), so the bar
instance on each monitor shares one collection instead of repeating it. Lane
chips and the engine card are keyed by index so live ticks update values in
place; the engine sparkline and lane load meters snap or scale on the render
thread instead of animating layout properties. The panel's top layer is the
overview: header, fleet summary strip (hashrate, power, poll age, earnings/day
and status chips), host power, errors, GPU heat/VRAM alerts and one compact row
per GPU. Below it, the **AI & inference** and
**Fleet detail** groups hold single-line glass shelf tiles (AI models, Gateway,
Inference load, Lanes, Inference engine, Strata, Inference sources, earnings,
history, workloads, K8s GPU, models on disk) that expand in place when
clicked. Each GPU row in the panel expands its own detail drawer (with
**Show more detail** for the second layer). The desktop card never opens the
panel; its rows expand the same detail drawer in place.

### Direct engine metrics

`ai_fleet.engineMetrics` points the collector at inference-engine `/metrics`
JSON endpoints directly, independent of the router. Each entry takes a display
`name`, `url` (base URL or full `/metrics`), optional `tokenFile` for a bearer
token, and optional `lane`. For each endpoint `ai-fleet.py` emits an `engines`
row with allowlisted fields: live state/phase, running/parallel slots and
per-slot rates, queue/waiting counts, decode and prefill rates, lifetime
requests/tokens/reuse/drafts, conversation cache, GPU and host hardware, engine
configuration, a bounded history and the last recent requests. Request ids,
prompt bodies, arbitrary extra keys and bearer tokens are dropped at ingestion.
An unreachable endpoint becomes `ok: false` with its error without hiding the
other engines. Each entry may set `host` to the fleet host name that owns the
engine; the panel matches an engine to a GPU row by `host` first, then by the
existing name and lane conventions. With two or more engines configured (one
LLM per GPU), the card and the panel shelf show each engine as one compact
two-line row: name and lane with the live decode rate on the right, then state,
model, slot use and queue. With a single engine the full card stays: live
decode aggregate across active slots, the request average since first token
(`tok_s_mean`), a decode sparkline, slot occupancy and slot rates, plus one
Requests / Reuse / GPU / VRAM row. When the engine omits `live.tok_s` while a
new request reads its prompt, the card sums the decoding slots; when only
prompt reading is active, the hero shows the prefill rate. Product and model,
engine config, cache, lifetime totals, drafts, slots and recent requests stay
in the hover tooltip with the full allowlisted payload.

Clicking a GPU row opens a nested machine drawer under that row (the desktop
card uses the same drawer under the row). The
first drawer layer is the at-a-glance machine card: temp/fan, power, VRAM and
hashrate with share info, the pause/resident/baseline summary, and that host's
engine as a compact row. **Show more detail** opens the second layer in place:
unit, port, GPU model, util/fan/VRAM readings, share rate and last share, hold
and resident-AI lines, and the full engine card with slots and history. Engine
entries that do not map to a host say so in that drawer so a missing LLM on a
GPU is visible instead of silent.

```json
"ai_fleet": {
  "engineMetrics": [
    {
      "name": "gpu-box-engine",
      "url": "http://127.0.0.1:8080/metrics",
      "tokenFile": "~/.config/reverb-miner-manager/engine-token",
      "lane": "main",
      "host": "gpu-box"
    }
  ]
}
```

### Gateway VM telemetry and lanes

When `telemetry.query_url` points at VictoriaMetrics, `ai-fleet.py` also runs
read-only 5m queries over the gateway's `fleet_llm_router_*` series: decode
and prefill tok/s, TTFT p50/p95, request rate, active/waiting requests, and
per-upstream health/rates/errors. The collector emits a `vm` object
(`ok`, `stale`, `observedAt`, aggregate and per-lane stats); when the URL is
unset or unreachable it degrades to `ok: false` and the desktop card falls back
to the local rolling inference snapshot instead of showing stale numbers.

Lanes are normalized to one shape (`kind`, `available`, `state`, `activity`)
assembled from `/healthz` chains, `/roster`, `/v1/models`, `/metrics` and
`/inspect`; VM samples are merged in afterwards. Configured lanes that fail
health stay visible as `down` instead of disappearing with `/v1/models`, and
unknown upstreams seen in metrics or inspect become rows at runtime. Lanes are
for inference only — miners stay in the miner rows, which keep their own `AI
using GPU`, `mining`, `idle`, `paused`, `held` and `offline` states. The
desktop card and the panel's **Lanes** section share one `LaneChip` with two
layouts: busy lanes span the row in a wide activity chip (decode/prefill rate,
req/min and err/min, seat pips over concurrency, a live pulse and a load
spine), while idle and down lanes pair up as compact chips (state word,
activity line, seat pips and a load bar). The bar tooltip surfaces the same
inference lanes.

In the panel, each lane chip is a button: clicking it opens a **LaneDetail**
card directly under the chip grid with the lane's state, decode/prefill tok/s,
req/min, err/min, seats, load, last status and the newest router calls routed
to it (model, source, status, duration — metadata only). A second click on the
chip or the card's Close button collapses it. The inference sections (AI
models, Inference load, Lanes, Strata, Inference sources) sit above earnings
and pause history in the panel, and the desktop card puts errors and GPU
alerts directly under the hero, above the AI and gateway blocks.

The fleet hero (the desktop card and the panel's `SummaryStrip`) compares the
fleet hashrate with the summed baseline band of the online miners: `95% of
expected · 150–173` (the hero total carries the TH/s unit). Paused and down
miners do not count toward the band, and a fleet under three quarters of its
band turns urgent.

### Miner API key and broker fallback

`poll.py` reads the miner API key from the Kubernetes Secret named by
`k8s.miner_api_key` (`secret_namespace`, `secret_name`, `secret_key`) through
the configured kubeconfig endpoint. When that read fails or stalls, it retries
through live peer apiservers from `k8s.endpoints_file` (a reachable HTTPS probe
picks the peers; each read has a short request timeout), then caches the key
for the poll. Keep the key in the Secret, not in the user config.

Broker `summary` rows count as telemetry only when they carry GPU data. A
summary with no `gpus` and 0 hashrate is a miss, so the miner row falls through
to the SSH/local probe instead of rendering as inactive.

### Strata inference hosts

`strata` maps fleet host names to Strata OpenAI-compatible endpoints
(`GET /v1/models` on `port`, default 8080). Status is read-only and direct:
the poller probes each host by its own `ip` — no ssh, and never the router's
lane health — and the served model, owner, and context are whatever the server
reports, never config labels. `model` and `context` are expectations: a server
that answers with something else stays up and reads as a mismatch. `apiKey` is
optional and sent as a bearer token when set.

Control goes over ssh to the host (the fleet entry owns the ssh target, user,
and ip; nothing is compiled in). Start runs `serveScript` through WMI
`Win32_Process Create`, so the server is parented to the Windows process tree
and survives the ssh disconnect; stop finds the process listening on the port
and kills it (`taskkill /T /F`). `strata status` and `strata runtime stop`
cannot see a WMI-spawned server — the HTTP probe and the host's serve logs are
the verification path. Start is refused without a `serveScript`.

A strata host needs no `gpu` entry: an optional `gpu.<host>` entry adds GPU
telemetry independently, and a missing entry degrades rather than fails.
Inference shares the card with mining — the row never implies exclusive GPU
use. The Strata rows carry `controllable: true` while the k3s AI rows stay
read-only by policy: the 2026-11-09 read-only rule was k3s GPU arbitration,
and the broker is Deployment-keyed, so it cannot address a LAN Windows host.

### Pause modes

For broker-managed k3s miners, pause defaults to HOLD: pause the miner and keep
its resident model. A card whose broker GPU entry declares a resident model lane
gets a three-mode selector (`miner-control mode <host> <unit> <mining|co-mining|model>`,
two-step confirm):

- **Mine** (mining only): resident LLM unloaded (`llm-unload`), miner runs.
- **Both** (co-mining): resident LLM loaded, miner runs; the broker's activity
  pause holds the miner while an inference request is processing and resumes it
  on the first quiet probe.
- **Model** (model only): resident LLM loaded, miner paused by a hold.

The individual **LLM** load/unload control and miner pause/resume checkbox remain
for scripts and MCP: `miner-control llm-unload` uses the broker's
resident-only preempt path (the same path as game eviction) to scale the LLM to
0 while the miner keeps running, and `miner-control llm-load` restores it
through the broker release path. When the miner is already held by a panel HOLD,
unload switches that HOLD to evict mode and load restores the resident, then
re-opens a hold-mode HOLD so the miner stays paused. EVICT
(`miner-control evict`) still pauses the miner and evicts the resident together
for scripts and MCP. On legacy Windows NSSM hosts, set `fleet.<host>.pauseMode`
or a miner's own `pauseMode` to `stop` to map pause/resume to stop/start (useful
when `nssm pause` resets the host). A miner-level `pauseMode` overrides the host
default.

### Contract check

`reconcile.py --contract` compares the configured broker registry with the miner
`fleet` registry and compares broker `resident`/`renderer` namespace declarations
with FleetApplication YAML files in `contract.inventory_dir` (`<app>.yaml`, with
the namespace under `workload_ref` or `destination`). `contract.default_namespace`
(or `k8s.namespace`) fills entries that omit `residentNamespace` /
`rendererNamespace`. Exit codes: 0 clean, 1 drift, 2 unknown (missing config or
files).

### Card swaps and receipts

`swap.py` and `reverb-miner-swap` provide a card ownership mutex, a guarded
swap state machine driven by `state_machines.swap`, and content-free mining
receipts. Actions need a fresh `event_id`; replayed event ids are refused.
Guards fail closed: stage/prove/shift/drain/promote/rollback/fail/reset each
require their named evidence. `plan` orders a card-by-card roll canary first
and refuses plans below `swap.min_fleet_hashrate_ratio` (default `0.85`).
`mining-receipt` hashes the payout address and reports the measured minimum
fleet hashrate ratio, capacity dip, rejected-share spikes, and lost
hashrate-minutes; missing samples stay unmeasured and `good_swap` is false.
See [`docs/SWAP-RUNBOOK.md`](docs/SWAP-RUNBOOK.md) for states, guards, receipt
fields, and the honesty constraint.

## MCP

`reverb-miner-mcp` exposes fleet data and config helpers over MCP-compatible
JSON-RPC:

```bash
# stdio (for MCP clients; see mcp.example.json)
python3 reverb-miner-mcp --config ~/.config/reverb-miner-manager/config.json

# optional HTTP JSON-RPC endpoint from mcp.http in the config
python3 reverb-miner-mcp --http
curl -s http://127.0.0.1:8765/health

# inspect tools
python3 reverb-miner-mcp --list-tools
```

Tools:

- `config_summary`, `config_get` (tokens redacted), `config_example`
- `state_machines` (configured states, transitions, actions, guards, and observe rules)
- `swap_status`, `swap_plan`, `swap_receipt` (read-only card/roll helpers)
- `swap_action` — applies a swap ledger action; requires `mcp.allow_control: true`
- `fleet_status` (`poll.py` data), `gpu_status` (`gpu.py` data), `reconcile`
- `ai_fleet_status` — router health, lanes, recent and in-flight inference
  request origins (pod/node/host/IP, models, tools, status, duration, phase,
  elapsed; no prompt previews), and direct engine metrics when
  `ai_fleet.engineMetrics` is configured
- `miner_control` — `status`/`holds` are read-only; control actions require
  `mcp.allow_control: true` in the config and must be allowed by the configured
  `state_machines.miner.actions`.
- `strata_status` — read-only per-host Strata report (served model, owner,
  context, up/down, expected-identity mismatches); optional `host` filter
- `strata_control` — `status` is read-only; `start`/`stop` require
  `mcp.allow_control: true` and must be allowed by the configured
  `state_machines.workload.actions`

HTTP binds to `mcp.http.host` (default `127.0.0.1`). If the environment variable
named by `mcp.http.token_env` (`REVERB_MINER_MCP_TOKEN` by default) is set,
requests must send `Authorization: Bearer <token>`. Tool errors are returned as
MCP `isError: true` results, not crashes. If `mcp.enabled` is false the server
refuses to start.

## Windows manager

Source and build instructions are in
[`windows/ReverbMinerManager/README.md`](windows/ReverbMinerManager/README.md).
Highlights:

- Config path: `%APPDATA%\ReverbMinerManager\config.json`, overridable with
  `--config PATH` or `$REVERB_MINER_MANAGER_WINDOWS_CONFIG`. Config next to the
  executable is also discovered.
- The manager's embedded MCP server binds to `McpHost:McpPort` (default
  `127.0.0.1:8766`), path `/mcp`, with `/health` for checks. It exposes
  `manager_status`, redacted `manager_config`, and gated `manager_control`
  (`McpAllowControl`, default false). Bearer auth uses `McpTokenEnv`.
- Build with `windows/ReverbMinerManager/build.sh` or `dotnet publish` on
  Windows; do not build on an interactive operator workstation.

### Windows desktop widget

`windows/DeskWidget/` builds `DeskWidget.exe` (WPF, self-contained win-x64) with
`windows/DeskWidget/build.sh` on a build host. It reads `widget-config.json`
next to the executable, `%APPDATA%\DeskWidget\config.json`, or the path in
`REVERB_DESK_WIDGET_CONFIG`. The optional AI line needs `routerUrl` plus an
ai-fleet-gateway client bearer token from either `routerTokenFile` (a token-file
path; `~` and `%VAR%` are expanded) or `routerTokenEnv` (the name of an
environment variable that holds the token). If neither yields a non-empty
token, `/v1/models` is skipped so the widget never sends unauthenticated 401s.
The card follows the Omarchy GPU fleet `DesktopCard.qml` visual system: a glass
surface with an accent top rule, hero fleet hashrate with power and hottest-GPU
stats, status pills, row cards, and an AI strip. Drag the card anywhere to move
it; the position is stored in `%APPDATA%\DeskWidget\position.json`. `clickThrough`
defaults to false; set it to true to pass mouse clicks through (the card cannot be
dragged while true).

Never put a plaintext token in `widget-config.json` or the sample config.

## Verification

CI runs on GitHub-hosted `ubuntu-latest` (public repo; self-hosted runners are
disabled) and executes the stdlib test suite against the generic fixture.
Locally on a build host:

```bash
./run-gates.sh
```

The suite needs no cluster, SSH, network, or third-party packages and checks
config loading, validation, redaction, broker behavior, inference stats,
inference request-origin attribution, MCP stdio/protocol safety, and QML wiring.

## Principles

- **Apple easy, like Bitcoin**: one editable config, read-only by default,
  explicit confirmation before any control action, no custodian or hidden state.
- **Public by construction**: no homelab inventory, personal host names, private
  IPs, or credentials in tracked files. All runtime inventory is user data.
- **Data-driven**: if a value differs between installations, put it in the JSON
  config instead of a default in code.

## License

MIT — see `LICENSE`.
