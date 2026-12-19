# Miners Plugin Gates

Validation checklist for the miners plugin. Run from the plugin root (as
`run-gates.sh` does); paths are relative so the checklist works on any install.

## Gate reference

| # | Check | How it runs | Expect |
|---|-------|-------------|--------|
| G1 | Bar-widget entry point exists | `manifest.json` `entryPoints.barWidget` path exists on disk | `True` |
| G2 | Plugin declares `bar-widget` kind | manifest `kinds` | `True` |
| G3 | Panel.qml defines the `Panel` root | `grep -c '^Panel {' Panel.qml` | `1` |
| G4 | No hardcoded colors in QML | `grep -o '#[0-9a-fA-F]\{6\}' ./*.qml` | `0` |
| G5 | poll.py emits valid JSON | `python3 poll.py` parses | `valid` |
| G6 | Control ids single-sourced | every `FLEET` miner has a unique non-empty `unit` control id; `poll.py` has exactly one `"unit"` record mapping and no hardcoded unit literal — `fleet.py` is the one source | `ok (fleet unit ids unique; one poll record mapping)` |
| G9 | Refuses a bogus unit | `miner-control stop zephyr peakminer-99999.service` | `False` (`ok:false` IS the pass) |
| G10 | Reads a real local unit | `miner-control status zephyr peakminer-3090.service` | `True` |
| G10b | Reads the k3s krash2 miner | `miner-control status krash2 peakminer-krash2-4060` — k3s Deployment status | `ok (active/paused/inactive)` |
| G10c | Pause via broker only | pure check: k3s pause/stop map to the broker, never `kubectl scale`/systemctl, and `ai-control stop` stays read-only | `True` |
| G12 | Plugin present in shell.json | `grep -c io.github.reverb256.miners ~/.config/omarchy/shell.json` | `>= 1` |
| G13 | Running shell discovers it | `listPlugins` on the RUNNING shell's config path (pgrep-derived; falls back to `/usr/share/omarchy/shell`). This box runs a custom clone at `~/omarchy/shell`. | `1` |
| G15 | forge 3060 Ti live (k3s) | `miner-control status forge peakminer-forge-3060ti.service` — routes to the k3s Deployment | `ok (active/paused)` |
| G16 | zephyr 3090 live (k3s) | `miner-control status zephyr peakminer-3090.service` | `ok (active)` |
| G17 | forge 4060-0 controllable | `miner-control status forge peakminer-forge-4060-0.service` | `True` |
| G18 | forge 4060-1 controllable | `miner-control status forge peakminer-forge-4060-1.service` | `True` |
| G19 | Revenue feed works | `./prl-revenue --hashrate 1000000000000` returns `rateCoinsPerHsDay` and `price` | `ok` |
| G20 | krash3 rig readable | `poll.py` reports the krash3 row with `hostReachable` true. The rig's mining is toggled on/off by the box's user (gaming machine), so idle prints as `ok (idle)` — only an unreachable host fails | `ok (mining)` / `ok (idle)` |
| G21 | Control fails over | `miner-control status` with `KUBECONFIG` pointing at a dead server (an-unreachable-test-server) — must land via a peer | `ok (failover)` |
| G22 | Pause vs failure | miner-control state == poll.py `paused` == Deployment spec, both states | `ok (...)` |
| G23 | GPU view in poll | `python3 poll.py` emits `gpus[]` with host/index/name/util/vramUsed/vramTotal | `ok (N gpus)`, N ≥ 1 |
| G24 | Workload sections | poll JSON carries `workloads.llm/image/audio/transcode` | `ok` |
| G25 | Identity kept | manifest `id == io.github.reverb256.miners`, `name == "GPU Fleet"` | `ok` |
| G26 | Stop needs confirm | `grep -c 'stopConfirm' MinerRow.qml` — the armed-stop marker | count ≥ 1 |
| G27 | Keyboard confirm | `grep -c 'cursorConfirmIndex' Panel.qml` — Enter also two-steps a stop | count ≥ 1 |
| G28 | Dashboard read-only | `poll.py`/`gpu.py` contain no `miner-control`/`ai-control` invocation and no kubectl mutation verb | `ok` |
| G29 | Single scrollable pane | exactly one `Flickable` in `Panel.qml`; no `ScrollBar`/`ScrollView`/`contentY`/`flickableDirection` in `Panel.qml`/`MinerRow.qml`/`BarWidget.qml`/`components/*.qml`; the panel draws one `MinerRow` per entry of the merged `root.rows` list | `ok` |
| G30 | Windows control mode | every `platform == "windows"` host declares `control` in `{none, nssm}`; `nssm` hosts use `nssm.exe` over ssh, `none` stays monitor-only | `ok (<host>=<mode>, ...)` or `ok (no windows hosts)` |
| G31 | Collector fixture equivalence | `fixtures/krash2-status.json` + `fixtures/krash3-status.json` (saved status.json records) run through §5 validation + the shared record builder; rows must equal the ssh-shaped inputs for the same miners, session extras asserted, undeclared port dropped | `ok (both hosts: identical rows on both transports)` |
| G32 | Hostile payloads rejected | oversized / wrong-type / bad-host / readonly:false bodies served over a real HTTP endpoint, plus a body that validates but carries `miners: {}`; each must be a failed probe that falls back to the ssh read — no exception, no payload data in the result (no collector extras either). A valid payload positive control proves the gate cannot pass by rejecting everything | `ok (4 hostile bodies + 1 no-miner payload rejected → probe failed → ssh fallback)` |
| G33 | AI control failover | `ai-control status llama-nexus-3060ti` with `KUBECONFIG` pointing at a dead server (an-unreachable-test-server) must land via a peer — `retrying via` on stderr proves the failover path ran. Also asserts the failover candidate/marker/timeout constants stay IDENTICAL to `miner-control`'s (deliberate copies, no drift) | `ok (failover, candidate lists in step)` |
| G34 | AI pause vs failure | `ai-control` state == poll.py `ai` row `paused`/`desired` == Deployment spec, both states (llama-nexus-3060ti) | `ok (...)` |
| G35 | AI stop/switch confirm | `grep` markers in `AiRow.qml`: armed stop (`stopConfirm`) + armed switch (`switchConfirm`) | count == 2 |
| G36 | Unknown AI id refused | `ai-control stop llama-99999` | `False` (`ok:false` IS the pass) |
| G37 | AI rows contract | poll `ai.rows` == registry (managed/desired/paused/state present; `paused == (desired == 0)`; existing switch groups symmetric); every LLM probe is managed or in the explicit unmanaged allowlist (currently empty — PAIR/LM Studio/ollama are retired) | `ok (N rows, M managed + 0 unmanaged endpoints)` |
| G38 | Switch stops sibling | pure `switch_plan()` check: any existing group stops siblings FIRST, then starts the pick; non-group workloads refuse a switch; an empty group set is valid after the pq2 retirement | `ok (0 switch groups, stop-first order; non-group refused)` |
| G39 | Live reconcile | `reconcile.py` (read-only): every `AI_WORKLOADS` row has a live ns-`mining` Deployment; every live llama/image/audio Deployment has a row; no retired PAIR / LM Studio / llmster probe remains | `ok (N rows, M live GPU deployments, no drift)`; exit 2 reports UNKNOWN |
| G40 | Audit history | `poll.py` reads the broker's `events` key and classifies on `event` (not the old `action`); `_inferred_resumes()` on `fixtures/broker-audit.json` derives exactly one TTL-expiry resume for the pause with no terminal event, none before the producer grace window, none for a pause with a real release (including one just after expiry), none for a TTL-less panel hold; `Panel.qml` has the collapsed history section | `ok (1 inferred resume after grace, TTL reason, late terminal and hold untouched)` |
| G41 | No-overlap geometry | `MinerRow.qml` has a fixed two-slot control rail and the meter anchors to that rail, not to a conditionally visible button; `ErrorBanner` sizes from its wrapped text instead of a fixed panel height | `ok` |
| G42 | HyperQwen registry + probe + env | `fleet.py` registers HyperQwen/Strata independently (no switch group) with the vLLM probe; `poll.py` carries `HQ_PROFILE`/`MODE` into `profile`/`servingMode`; `gpu.py` parses vLLM; `ai-control` stays read-only | `ok (hyperqwen vllm+profile, independent strata row, read-only ai-control)` |

## Windows read-only collector (contract §5)

krash2 (virus-quarantined) and krash3 run a read-only collector at
`http://<ip>:9700/status.json` (see `windows-collector-contract.md`). When a
host profile declares `source: "collector"`, `poll.py` reads it FIRST — 2.5 s
timeout, 256 KB body cap, no redirect followed — then validates the payload
strictly before any use: `collector.host` must be this host,
`collector.readonly` must be `true`, JSON types are checked, numbers are
clamped to physical ranges (null stays null), strings are truncated to 64
chars with control characters stripped, and `miners` is limited to the ports
the profile declares (`miners` ports + `auxPorts`). `miners.<port>` then feeds
the **same** parsing code the ssh path uses — one record builder, two
transports.

Fallback order: collector → ssh read → host offline. **Any** collector failure
(timeout, non-200, redirect, oversized, bad JSON, failed validation) is a
failed probe, never data. Nothing from a payload reaches a shell, a file path,
or a unit name. Hosts with `control: "none"` stay monitor-only: `status` is
still read, every control verb is refused. Hosts with `control: "nssm"` are
controlled over ssh through `nssm.exe`; if the service is not pausable the
host sets `pauseMode: "stop"`, which maps pause/resume to stop/start.

CONTROL-PATH FAILOVER (2026-09-24): the kubeconfig pins ONE apiserver, so the
nexus-k3s outage made every panel start/stop fail while the cluster stayed
healthy on sentry/forge. After a connectivity-class failure `miner-control`
probes the peers in order — the cluster DNS VIP (DNS_VIP), sentry, forge, nexus — and
retries the action once against the first that answers. A status read against
an unreachable API reports `state:unknown`, never a fake `inactive`. Test
override: `MINER_K8S_ENDPOINTS="host:port,..."`. `ai-control` mirrors the
same path with its own copy of the constants; G33 asserts the two copies stay
identical (drift lock) and that the failover retry actually runs.

AI MODEL CONTROL (2026-10-16): the poll JSON's `ai` section and the panel's
"AI models" rows carry the same managed/desired/paused contract as the miner
rows. `ai-control` is the second privileged entry point
(`start|stop|restart|status|switch <workload-id>`; k3s scale / rollout
restart in ns `mining`). A switch is ONE invocation for variants sharing a
card (fleet.py `switchGroup`); no live row has a group after the 3090 pq2 lane
was retired in mining-k8s. If a genuine pair is registered again, siblings
are stopped first (free the card),
then the picked variant starts. The nexus 3060 Ti is ARBITRATED by the pause
machinery (miner-pause-watchdog, ns mining): the miner wins and a member
scaled up while `peakminer-nexus-3060ti` runs is force-scaled back to 0
within one 30 s sweep — the row's tooltip says so; the panel does not fight
it and does not couple the rows.

forge runs PERSISTENT units (`peakminer-forge-4060-0/1.service`) whose
ExecStart is redirected by a `/usr/local/lib/systemd/system` drop-in
(`bump.conf` → `imp.sh`). The transient systemd-run drop-in path is dead:
stopping a transient unit deletes it, so the panel could never start a paused
miner again. Keep the units in step with `fleet.py`.

k3s MIGRATION: all eight miners run as k3s Deployments in namespace `mining`
(repo reverb256/mining-k8s + ArgoCD `mining-helm`); krash2/krash3 run their
k3s agents inside WSL2 Arch Linux. `miner-control` routes their
start/stop/restart/status through the broker/kubectl (runtime control only;
config = git + ArgoCD). The old systemd units are stopped+disabled and are
the rollback path.

## Running the gates

```bash
./run-gates.sh
```

`run-gates.sh` also works from any cwd — it `cd`s to the plugin root first.

## Notes

- After any file change under the plugin dir the shell hot-reloads the plugin;
  bar widgets re-register during the reload cycle. If `summon` reports
  `no live bar widget` right after an edit, wait a moment or run
  `omarchy-restart-shell`, then re-check.
- `miner-control status` for a stopped unit returns `ok:true` with
  `state:inactive` — that is a valid answer, not a failure. While no apiserver
  is reachable it returns `state:unknown` — never a fake `inactive`.
