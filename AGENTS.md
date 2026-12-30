# AGENTS.md — reverb-miner-manager

Public, generalized repo for the Reverb Miner Manager Omarchy plugin and the
Windows manager under `windows/ReverbMinerManager/`. Everything is
configuration-driven; the repo ships no homelab inventory.

## Hard rules

- **No private data in tracked files.** Never commit personal host names,
  private IPs, cluster credentials, tokens, SSH users, or homelab inventory.
  Runtime inventory lives in
  `~/.config/reverb-miner-manager/config.json` (plugin) and
  `%APPDATA%\ReverbMinerManager\config.json` (Windows manager). The tracked
  `tests/fixtures/config.json` uses generic fixture names only.
- **Keep the plugin id** `io.github.reverb256.miners` in `manifest.json`. It is
  the compatibility contract with existing installs.
- **Parameterize everything.** New host-, namespace-, path-, port-, or
  endpoint-specific behavior goes into the config schema. When you add or change
  a key, update `config.py` defaults + validation, `config.example.json`, the
  fixture, and the README together.
- **Read-only by default.** `poll.py`, `gpu.py`, `reconcile.py`, and status MCP
  tools must not mutate miners or clusters. Control goes through
  `miner-control`/`ai-control`/`strata-control` and is always gated (explicit
  click + confirm in the UI; `mcp.allow_control` for MCP).
- **Build MCP into surfaces.** `reverb-miner-mcp` (stdio + optional HTTP) is the
  plugin's MCP server; `Services/McpServer.cs` is the Windows manager's embedded
  loopback HTTP MCP server. Keep tool schemas, redaction, and control gating in
  step with the config schema.

## Review and merging

Reverb is the creative director, not an engineer or a reviewer. AI agents do all
code review, post exact-head evidence as a PR comment, and let
`merge-when-green` auto-merge when every check on the head commit is green. This
repo's gate has no label requirement. Never run `gh pr merge`; never push to
`master`. Live mining actions (start/stop/pause/evict/resume) still need
Reverb's explicit yes.

## Runtime map

- `config.py` — precedence: `--config` > `$REVERB_MINER_MANAGER_CONFIG` >
  `~/.config/reverb-miner-manager/config.json`; validates and normalizes,
  including the declarative `state_machines` table.
- `state.py` — generic state-machine engine (`observe`, `can`, `transition`,
  `action`, `allowed_actions`, `guards_for`) used by poll/reconcile/controls/
  MCP/swap. State machines and their action policy live in config, not code.
- `fleet.py` — compatibility facade exporting `FLEET`, `GPU_FLEET`,
  `AI_WORKLOADS`, `STRATA`, `K8S`, `TELEMETRY`, `PATHS`, `REVENUE`, `MCP`,
  `DEFAULTS`, `STATE_MACHINES`, `TIMEOUTS`, `CACHE`, `PROCESSES`, `SSH`,
  `CONTRACT`, `SWAP`, `SSH_OPTIONS`, `switch_siblings`, `hosts`, `find_miner`.
- `poll.py` / `gpu.py` — read-only fleet and GPU probes. `poll.py` treats a
  broker summary with no GPU data (no `gpus`, 0 hashrate) as a miss so the row
  falls back to SSH/local probing, and retries the miner API key Secret read
  through live peer apiservers when the pinned kubeconfig endpoint fails.
  `reconcile.py` compares configured AI workloads with live deployments (exit 2
  when live state is unknown); `reconcile.py --contract` checks the configured
  broker registry and resident/renderer namespaces against the local inventory
  files.
- `miner-control` / `ai-control` — control entry points; broker/k8s/NSSM paths
  are config-driven. `ai-control` is read-only (status only).
- `strata-control` — Strata inference host control over ssh: WMI
  `Win32_Process Create` of the host's serve script (survives the disconnect)
  and taskkill of the port owner. Status rides the poller's direct HTTP probe.
  Actions are gated by `state_machines.workload.actions`.
- `prl-revenue` / `xmr-revenue` — keyless earnings estimates using
  `revenue.*` URLs and ids.
- `reverb-miner-config` — init/validate/show/path CLI.
- `swap.py` / `reverb-miner-swap` — card ownership mutex, guarded swap state
  machine (`state_machines.swap`), roll planner, mining receipts, and local
  ledger CLI. `swap_action` over MCP requires `mcp.allow_control`; receipts
  hash payout addresses and never include the raw wallet address.
- `reverb-miner-mcp` — stdlib MCP server; stdio by default, HTTP via
  `mcp.http`; refuses to start when `mcp.enabled` is false.
- `windows/ReverbMinerManager/` — WPF app; config override via `--config` and
  `$REVERB_MINER_MANAGER_WINDOWS_CONFIG`; embedded `Services/McpServer.cs`.

## Testing and builds

- Tests are hermetic Python stdlib `unittest` cases in `tests/`; they must use
  `tests/fixtures/config.json` and never read a real user config or network.
- CI runs on GitHub-hosted `ubuntu-latest`; this repo is public, so never attach
  a self-hosted runner to it. Do not run full suites, Helm builds, or C# builds
  on an interactive workstation; run them in CI or on a build host over SSH.
- `./run-gates.sh` is the self-contained local gate for CI/build hosts.
- The Windows project targets `net10.0-windows` WPF. A Windows/.NET build host
  is required to compile/package it; static checks and JSON validation can run
  anywhere.

## Conventions

- Keep header comments that explain why a non-obvious behavior exists, but strip
  personal host names and incident-specific private details.
- `manifest.json` version is bumped for plugin behavior changes; keep the
  description and homepage pointing at `reverb256/reverb-miner-manager`.
- No secrets in logs or MCP responses; `config_get`/`manager_config` redact
  token/password fields.
