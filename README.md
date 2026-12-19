# GPU Fleet

Fleet-wide GPU work management for the Omarchy bar: mining, local LLMs,
image/audio services, Jellyfin transcodes and k3s GPU pods in one panel.

Formerly "Omarchy Miners". The plugin id stays `io.github.reverb256.miners` so
existing installs and pins keep working.

## What it does

- **Bar widget**: fleet hashrate plus the number of models currently loaded
  (chip glyph + count). It turns urgent when a GPU runs hot or VRAM is
  nearly full, and the tooltip carries the alert lines.
- **One scrollable pane**: one `Flickable` wraps the whole panel, so a tall
  fleet scrolls as a unit instead of growing nested scroll containers. The
  fleet runs one miner per GPU, so each row *is* the card and its miner
  together: state pill · host + GPU · hashrate bar against that model's
  expected peak (with the TH/s number) · temperature · power · shares per hour
  (or the age of the last accepted share), plus a fixed two-slot control rail
  (force-release or RAM/EVICT, pause/resume checkbox). The card's own sensor
  is used when it is present and reliable; the miner's reading is the fallback.
- **Co-mining at a glance (zephyr 3090)**: the miner row names its
  resident AI workload inline (`HyperQwen C · 1 req` / `idle` / `paused`)
  and its tooltip carries the vLLM model, profile/mode, running/waiting
  requests, KV-cache use, prefix-cache hit rate and cumulative token
  totals. The HyperQwen AI row repeats profile + request activity inline.
  The miner pause/resume checkbox follows the broker `/status` HOLD, not
  just `spec.replicas`: an API-mode HOLD leaves replicas at 1, shows the
  row paused and unchecked, and the next click sends `/start`. On a card with
  a resident model there are two pause modes: the checkbox is **HOLD** (pause
  the miner, keep HyperQwen), while the **RAM** button is **EVICT** (pause the
  miner and scale the resident to 0 for extra RAM/VRAM). Both resume through
  `/start`.
- **Summary hero**: fleet TH/s display, power and poll-age columns, and
  status chips for the miner counts (ok / paused / held / down — `down`,
  `held`, and a stale poll turn urgent).
- **Live power strip**: CPU package power (RAPL/powercap) plus each host
  GPU's reported draw and their sum, read live on every poll. Enabled per
  host with `cpuPower: true` in `GPU_FLEET` (currently zephyr), so card
  count and power-limit mode changes show up without a plugin change.
- **Exceptions first**: rows are ordered so miners that are not mining and
  cards breaching a threshold sit at the top, then by host. The order is a
  total sort, so an unchanged poll never reshuffles the rows.
- **GPU alerts** (heat and VRAM pressure, unreliable sensors excluded) are
  the exception lines directly under the summary strip, and each row's
  temperature turns urgent at the alarm threshold.
- **Collapsed secondary sections**: workloads (LLM · image/audio ·
  transcode), earnings, k8s GPU, and models-on-disk each cost exactly one
  line (`9 LLM · 3 media · 1 transcode · 1 down`) and expand on click into
  their row lists. Read-only.
- **AI models (read-only since 2026-11-09)**: one row per registered k3s
  AI workload. `ai-control` answers `status` only and GPU workloads are
  started and stopped only by the k3s miner-pause-broker, so rows show
  desired/ready state with no start/stop/switch controls. HyperQwen is probed
  live via vLLM `/health`, `/v1/models` and filtered `/metrics`: its AI row
  shows profile and request activity inline, and its tooltip carries model,
  profile/mode, running/waiting requests, KV-cache use, prefix-cache hit
  rate and token totals. The 3090 miner row controls mining through the
  broker. Host-side endpoints (llama-swap on zephyr, the voice-models
  NodePort) stay listed in the Workloads section; the old LM Studio / ollama
  / PAIR aggregator probes were removed in the 2026-11-27 reconciliation.
  The nexus 3060 Ti is arbitrated by the cluster's pause machinery (miner
  wins) — the row's tooltip says so.
- **Earnings**: PRL coins/day from the Kryptex pool's public rate API × the
  live PRL price, converted to the configured fiat currency; the krash3 CPU
  miner's XMR estimate folds into the fleet totals.
- **Workload detail**: model servers carry loaded model, quant, context, slot
  usage and endpoint health; media rows carry ComfyUI queue depth and the
  stated `asleep` state for deployments scaled to 0; the transcode row counts
  active jellyfin-ffmpeg processes on the media host; k8s rows carry GPU
  allocatable per node and the GPU pods scheduled there; the models-on-disk
  list carries GGUF/safetensors/ckpt files per host with sizes and loaded
  flags. VRAM headroom per card is in the row tooltips.

## Layout rules (2026-11-28)

The panel is a small HUD, not a spreadsheet. Density is earned by hierarchy:

1. **Freshness and exceptions first** — poll age, miner counts, GPU alerts and
   action errors sit above the rows. Signal colour is reserved for facts that
   ask for a decision (a down miner, a hot card, another actor's hold, stale
   data). Nominal readings stay dim. This is the gaming-HUD rule: attention is
   a budget, and constant colour spends it ([HUD focus](https://skinningtoolkit.com/how-to-design-immersive-huds-that-dont-break-player-focus/),
   [telemetry hierarchy](https://www.influxdata.com/blog/5-dashboard-design-best-practices)).
2. **One stable grid** — state pill (58 px), identity (flex), meter (134 px)
   and control rail (two fixed slots) are the same columns on every row. A
   control appearing or clearing never moves a number sideways; a long error
   grows its own banner instead of being painted over by the next section.
   That is Apple's *clarity* and *consistency* expressed in Omarchy terms:
   theme colours and `Style` spacing, no bespoke chrome, no fake iOS depth
   ([Apple principles](https://developer.apple.com/design/human-interface-guidelines/design-principles),
   [Apple layout](https://developer.apple.com/design/human-interface-guidelines/layout),
   [web spacing grids](https://m3.material.io/foundations/layout/grids-spacing/spacing)).
3. **Deference to the shell** — every colour comes from `Commons.Color` and
   `Style`, panels stay keyboard-driven, and detail lives in tooltips or
   collapsed sections. Progressive disclosure keeps eight AI rows and six
   secondary sections readable without turning the bar into an app
   ([Omarchy plugins](https://omarchy.org/manual/shell-plugins),
   [Qt Quick best practices](https://doc.qt.io/qt-6/qtquick-bestpractices.html),
   [Qt Quick performance](https://doc.qt.io/qt-6/qtquick-performance.html)).
4. **Words before glyphs** — the state pill says one unambiguous word; who
   holds a pause and for how long belongs to the detail line, where it has
   room. Icons are controls, not the primary readout.

### Fleet visual system (2026-12-19)

The wallpaper desktop card and the drop-down panel share one visual system
(workspace rule: `OMARCHY-PLUGIN-DESIGN.md`):

- **Glass surfaces** — the hero and nested tiles use `alpha(foreground, 0.045)`
  with `alpha(foreground, 0.07)` border and radius `Style.cornerRadius + Style.space(6)`;
  rows use radius `+ Style.space(3)` and fill `0.045` when live / `0.022` when idle.
- **Tone rules** — `Commons.Color.accent` marks nominal active/selected state;
  `urgent` is reserved for anomalies and stop confirms; `muted`/dim mark
  paused/idle. No hardcoded hex.
- **Chips and type** — status chips are pills (radius `height / 2`, tone tint
  `0.12`, 5 px dot); overlines are uppercase bold with letter-spacing around 1.2.
- **Controls** — radius `Style.cornerRadius + Style.space(2)`; checked =
  accent tint `0.20` (hover `0.28`) and border `0.62`; neutral = foreground
  tint `0.035` (hover `0.10`) and border `0.22`; stop confirm = urgent border
  `0.75`.

Canonical reference: `DesktopCard.qml` and `components/DesktopRow.qml`.

## Reliability notes

- **zephyr's RTX 3090 (EVGA hybrid)** reports unreliable fan and temperature
  readings. The row shows them dimmed with a trailing `~` and a note, and
  they never drive alerts — the exclusion lives in `fleet.py` (`gpu_notes`).
- **AMD cards** are read from amdgpu sysfs (busy %, VRAM, temp, power, fan
  when the pwm value is real): no clock counters without ROCm. PCI id
  1002:731f covers the RX 5600/5700 (Navi 10) family; the product name
  sysfs node is empty on these builds.
- **Power**: some drivers report an N/A instantaneous draw (forge, the krash
  boxes) — the nvidia-smi Power Samples average is the fallback there.
- A service shown `down` (e.g. the forge 5700 XT lane scaled to 0, or a
  llama lane mid-restart) is a real endpoint state, not a plugin error.

## Installation

```bash
omarchy plugin add https://github.com/reverb256/omarchy-miners.git --enable
```

## Configuration

The fleet is defined in `fleet.py` — one source of truth for the panel and
the CLIs:

- `FLEET` — the miners: hosts, connection facts, and each miner's EXACT unit
  name (DATA, never derived from a port — see the header comment).
- `GPU_FLEET` — the GPU view: per host its ssh alias, on-disk model roots
  (with scan depth), workload endpoint probes, the nvidia power fallback
  flag, and per-GPU reliability notes.
- `AI_WORKLOADS` — the AI model servers the panel shows (k3s
  Deployments in ns `mining`): workload id, host + card, human label, the
  workload probe it answers as, and `switchGroup`/`variant` for variants
  that share one GPU (none are registered since the pq2 retirement).
  `ai-control` is READ-ONLY (2026-11-09): every action
  but `status` is refused until a broker-mediated path exists. Config changes
  go through git (reverb256/mining-k8s) + ArgoCD.

Miners by host:

| Host | Platform | Units |
|------|----------|-------|
| zephyr | Omarchy | k3s `peakminer-zephyr-3090` (rollback unit: peakminer-3090.service) |
| nexus | Omarchy | k3s `peakminer-nexus-3060ti` (rollback unit: peakminer-nexus-3060ti.service) |
| forge | Omarchy | k3s `peakminer-forge-4060-0`, `peakminer-forge-4060-1`, `peakminer-forge-3060ti` (rollback units: peakminer-forge-4060-0/1.service) |
| sentry | Omarchy | k3s `peakminer-sentry-4060-0` |
| krash2 | Windows 11 + WSL2 Arch k3s agent | k3s `peakminer-krash2-4060` |
| krash3 | Windows 11 + WSL2 Arch k3s agent | k3s `peakminer-krash3-5060ti` |

### Miner API transport (krash2/krash3 and the collector contract)

Both Windows hosts run their miner as a WSL2 k3s Deployment. A host profile
with `source: "api"` (`fleet.py`; krash2 and krash3) reads the node's
hostNetwork `/summary` directly by its WSL node IP with the cluster miner API
key, then falls back to ssh. No Windows collector or NSSM service is active.

The legacy read-only collector contract (`windows-collector-contract.md`) is
still implemented in `poll.py` for any profile that declares
`source: "collector"`: 2.5 s timeout, 256 KB cap, strict payload validation
(host + `readonly: true` required, JSON types checked, numbers clamped,
strings truncated/stripped, only declared ports accepted), and any failure
falls back to ssh. Payload data never reaches a shell, a file path, or a unit
name.

### Earnings estimate

`prl-revenue` fetches, keylessly, from the same public endpoints the pool's own
web calculator uses:

- `https://pool.kryptex.com/api/v1/rates` — live PRL price (USD) plus fiat rates
- `https://pool.kryptex.com/api/v2/daily-revenue/PRL?hashrate=…` — coins/day the
  pool pays for a hashrate (probed at 1 TH/s; the pool pays linearly per share,
  so the rate scales to any hashrate)

CoinGecko (`pearl-2`) is the price fallback if the pool feed is down. The
estimate is gross of pool fees; it is an estimate, not a promise.

`xmr-revenue` does the same from the same keyless sources — `crypto.XMR` on
`/api/v1/rates` and `/api/v2/daily-revenue/XMR` (probed at 100 kH/s).
Fallbacks: CoinGecko (`monero`) for price and `xmrchain.net/api/networkinfo`
chain stats for the rate. krash3's CPU/XMR lane was retired on 2026-12-16
(GPU-only since), so its XMR contribution is $0; the script and the fold stay
for compatibility. The fleet totals fold PRL + XMR together; per-row figures
stay per-coin.

## Security

- **Read-only by default**: the GPU, workload, k8s and model sections only
  read — nvidia-smi queries, amdgpu sysfs reads, `curl` GETs against the
  host's own loopback, `kubectl get`, and bounded `find` listings. `gpu.py`
  and `poll.py` contain no control verb at all (gate G28 enforces this).
- **Legacy collector payloads are treated as hostile**: `poll.py` validates
  every collector body against the contract before use (host + `readonly: true`,
  JSON types, numeric clamps, 64-char string truncation with control characters
  stripped, only declared ports, 256 KB cap), and a body that fails any rule is
  a **failed probe** — never data. Nothing from a payload is ever interpolated
  into a shell, a file path, or a unit name. Gate G32 locks this with oversized
  / wrong-type / bad-host / `readonly: false` bodies over a real HTTP endpoint.
- **Service management — miners only, unchanged**: the plugin manages miners
  through `miner-control` (start/stop/restart/status). All miners are k3s
  Deployments (namespace `mining`; krash2/krash3 via WSL2 k3s agents);
  pause/resume/evict goes through the
  miner-pause-broker (`POST /hold` with `mode: hold|evict` / `POST /start`,
  actor `omarchy-panel`;
  `POST /start` defers to another owner's hold, and `POST /force-release` is
  the unconditional override for a stale/third-party hold), never `kubectl
  scale`, so the broker can also free/re-admit the resident model lane. a
  plain resume never silently steals a card from another owner. restart is a
  kubectl rollout restart. There is no host-level (ssh systemd/NSSM) control path any
  more (2026-11-09). Targets are validated
  against the fleet definition before any control call, and monitor-only
  hosts (`control: "none"`) refuse every control verb; only the read-only
  `status` answers there. Legacy Windows hosts with `control: "nssm"` would
  control their declared services through `nssm.exe` over ssh. If the kubeconfig's
  pinned apiserver is unreachable, `miner-control` probes the other cluster
  endpoints (cluster VIP → sentry → forge → nexus, read from the untracked
  `~/.config/omarchy/miners-k8s-endpoints`) and retries the
  action once against the first that answers. A status read against an
  unreachable API reports `state: unknown`, never a fake `inactive`.
- **Stopping requires an explicit click plus a confirmation**: flipping a
  miner OFF (the pause direction) arms the row first — the checkbox turns
  urgent and shows `!` — and only a second click within 5 seconds commits
  the stop through `miner-control`. Keyboard activation follows the same
  two-step rule (Enter arms, Enter confirms). Resuming stays one click.
  Nothing in the panel can stop a miner on a single click.
- **State vocabulary (pause vs failure)**: `active` = ready and mining;
  `paused` = a deliberate stop — a live broker HOLD (an API-mode HOLD keeps
  the resident model running and the Deployment at replicas 1) or a
  Deployment scaled to 0; the checkbox is unchecked and the next click sends
  `/start`; `inactive` = should be running but is not ready (a failure);
  `unknown` = no apiserver answered. `poll.py` folds the broker `/status`
  hold into `paused` on top of the Deployment spec, so an API-mode HOLD
  reads "Paused" and a failed miner reads "Offline".
- **Privilege**: Local hosts use polkit (no sudo). Remote hosts use
  `sudo systemctl` over SSH with touchless key auth (no password prompt).
- **No secrets in argv**: All SSH connections use key-based auth via
  `~/.ssh/config` aliases. The market-data fetches need no API key. The
  GPU probes need no credential of any kind. A peakminer service started with
  `--api-key` answers 401 to a bare GET, so the ssh read extracts that key
  **on the host** from the service's own command line (`nssm get <service>
  AppParameters`) and uses it for that one request: the ssh command carries a
  service name from `fleet.py`, never the key, and `poll.py` never sees it.
- **Bounded output**: All subprocess calls have timeouts and bounded output.

## Architecture

- **`BarWidget.qml`** — Bar entry point, owns the Main data instance
- **`Panel.qml`** — Panel presentation and keyboard handling (one pane, no
  scrolling: merged rows, exception-first order, collapsed sections)
- **`Main.qml`** — Data model, owns the polling process and the revenue fetch
- **`MinerRow.qml`** — the merged row: card facts + miner facts + the
  pause/resume checkbox
- **`Model.js`** — Thresholds, expected-hashrate baselines, the GPU alert
  rules (heat/VRAM; unreliable sensors excluded), the miner⇄GPU pairing, and
  the shared row-facts resolution the rows and the ordering both use
- **`fleet.py`** — Fleet definition (one source of truth): miners (`FLEET`)
  — hosts, connection facts, exact unit names, API/collector transport facts
  (`source`/`collector`) and declared auxiliary ports (`auxPorts`) — and the
  GPU view (`GPU_FLEET`), plus the shared ssh mux options
- **`poll.py`** — Polls all miners (direct `/summary` for `source: "api"`
  hosts, legacy collector first where declared, then the ssh read) and embeds
  the GPU view; emits one JSON; one record builder serves both transports
- **`gpu.py`** — Read-only GPU/workload/k8s/model probes: one ssh session
  per host per refresh (loopback curls run ON the host), ~20 s cache for the
  live sections and ~300 s for the model-file scan
- **`prl-revenue`** — Pool rate + PRL price → $/hour · $/day · $/month
- **`xmr-revenue`** — Pool rate + XMR price → legacy XMR lane's $/day (krash3 CPU lane retired 2026-12-16)
- **`miner-control`** — Privileged entry point for miner control (kubectl /
  systemd / NSSM)
- **`components/`** — `SummaryStrip`, `CollapseLine`, `WorkloadRow`,
  `ModelRow`, `SectionLabel`, plus the existing `ErrorBanner` / `StatPill`
- **`run-gates.sh`** — Plugin gates (G1–G42; G29 locks the single-pane,
  no-scroll layout; G30–G32 lock the read-only Windows collector — monitor-only
  rows, fixture equivalence between the collector and ssh transports, and
  hostile-payload rejection; G39 locks the live registry reconciliation; G42
  locks the HyperQwen vLLM probe, registry and profile/mode env)

### Registry reconciliation

`fleet.py` is hand-maintained data. `reconcile.py` compares it with the live
namespace `mining`: every `AI_WORKLOADS` row must have a Deployment, every
live llama/image/audio Deployment must have a row, and retired local-client
probes (PAIR aggregator, LM Studio / llmster) must be absent. Fleetrouter is
the local router now. The check is strictly read-only — it reuses the poller's
single `kubectl get deploy` and exits `0` clean, `1` on drift, `2` when the
API is unreachable (unknown, never a pass). G39 runs it in `run-gates.sh`.

The same script with `--contract --json` compares the broker registry in
`mining-k8s` values with `fleet.py`, and checks that every broker `resident`
and `renderer` Deployment uses the namespace declared by `residentNamespace` /
`rendererNamespace` against the FleetApplication in
`homelab-ops/fleet-gitops/inventory/apps/<name>.yaml`. This catches namespace
moves like `comfyui-zephyr` moving to `inference` while the broker still read
`mining` (2026-12-18: every panel resume of `zephyr-3090` deferred with 409).

When a new GPU workload lands in mining-k8s, add it to `AI_WORKLOADS` as a
read-only row (host, GPU, label, kind) so the panel shows it and the gate
stays green. Do not silence the gate by widening the ignore list.

An hourly OpenCode automation runs both read-only checks (`reconcile.py --json`
and `reconcile.py --contract --json`) from the live plugin checkout
(`~/.config/omarchy/plugins/io.github.reverb256.miners`) and sends a drift
report only when the answer changes.

### Debugging the panel and broker

- `./miner-control holds <host> <unit>` prints active broker holds as JSON
  (`hold_mode`, actor, reason, expiry); `./miner-control status <host> <unit>`
  reads the Deployment without changing it.
- `python3 reconcile.py --json` checks live Deployments against `fleet.py`;
  `python3 reconcile.py --contract --json` checks the broker registry against
  `fleet.py` and the FleetApplication namespaces (exit `0` clean, `1` drift,
  `2` unknown).
- Broker API (`:21570`): `/status` includes per-GPU `hold.mode`,
  `hold.evicts_resident`, `deferred` and `error`; `/holds` lists active holds;
  `/metrics` exports `miner_pause_panel_hold`,
  `miner_pause_scheduler_hold_evicts_resident`,
  `miner_pause_scheduler_hold_remaining_seconds` and
  `miner_pause_scheduler_resident_evicted`; `/audit?limit=50&gpu=<gpu>` shows
  transitions (`hold` events include `mode`).
- A 409 from `/start` with `deferred` is a pending resume, not a bare panel
  error: read `deferred`/`error` from the response. `renderer queue unknown`
  means `rendererNamespace` disagrees with the Deployment namespace and the
  contract check flags it. Use the panel or `miner-control`; never `kubectl
  scale` or lease deletion as a fix.

### Polling budget

Miners refresh every `refreshIntervalSec` (default 10 s; broker-first via
miner-telemetry). The GPU view is served from a ~20 s cache inside `gpu.py`;
the model-file scan refreshes every ~300 s (forge's 15 GB RAM never sees a
heavier load than that). All probes share the SSH multiplexing master
connection, so repeat cycles are cheap.

## License

MIT — see [LICENSE](./LICENSE)

## Removing

To uninstall:

```bash
omarchy plugin remove io.github.reverb256.miners
```

What remains after removal:
- **Kept**: None. The plugin registers no keyring entries, systemd units,
  sudoers rules, or persistent daemons. It only reads GPU/miner/model state;
  it does not write state files.
- **Removed with the plugin**: the bar widget, panel, and helper scripts. No
  hooks are left behind in `theme-set.d/` (this plugin does not install any).
- **Persists**: The miners themselves and their systemd/NSSM units are owned
  by the hosts — the plugin only queries and controls them, so they keep
  running untouched. Your `~/.ssh/config` aliases (`zephyr`, `nexus`,
  `forge`, `sentry`, `krash2`, `krash3`) used for remote reads are not
  modified by this plugin.
