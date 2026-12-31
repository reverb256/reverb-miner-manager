# Reverb Miner Manager

Native Windows WPF application for managing GPU and CPU miners on a Windows
rig, with an optional fleet overview. Runs minimized to the system tray.

Everything machine-specific — hosts, service names, miner binaries, log
locations, API ports — comes from one editable configuration file:

```
%APPDATA%\ReverbMinerManager\config.json
```

Nothing is hardcoded to a particular host or user, so the same build can be
installed on any number of machines.

## Features

- **System Tray Integration**: Minimizes to tray (`/tray` flag), double-click
  to restore, right-click for quick miner controls
- **Dashboard**: Compact top strip with title, status and actions; miner cards
  below with the full control rail (Start/Stop/Pause/Resume/Restart)
- **Real-time Metrics**: Hashrate (1m/15m), accepted/rejected shares,
  efficiency, pool latency, GPU temp/fan/clocks
- **Embedded Terminal Views**: Live miner output tabs with auto-scroll, clear,
  and scroll-to-bottom
- **Fleet Overview**: Optional list of remote miners polled over HTTP/SSH
- **LLM Lanes**: Config-driven local OpenAI-compatible serving lanes (for
  example a Strata profile) with health, served model/context checks, and
  Start/Restart/Stop controls. Add another lane by adding one `LlmLanes`
  entry in that host's `config.json`; no code change is needed.
- **GPU Sensors**: Live `nvidia-smi` data (temp, util, fan, power, clocks)
- **User Sessions**: `quser` output (active/idle)
- **Auto-refresh**: 10-second timer, all services polled in parallel
- **Dark Theme**: Fluent dark theme with the Windows system accent color,
  layered under the Control Deck dashboard, with Mica on Windows 11 and a
  solid fallback on Windows 10
- **Custom Icon**: Pickaxe-in-hexagon icon (embedded resource) for window and
  system tray
- **Single instance**: Global mutex prevents two copies from running

## Configuration

On first run the app uses generic defaults and creates nothing on disk unless
you provide a config file. Copy `config.example.json` next to the executable,
or create `%APPDATA%\ReverbMinerManager\config.json`, or pass
`--config PATH` / set `$REVERB_MINER_MANAGER_WINDOWS_CONFIG`.

## MCP

The manager embeds an HTTP JSON-RPC MCP server on `McpHost:McpPort` (default
`http://127.0.0.1:8766/mcp`, health at `/health`). Tools: `manager_status`,
`manager_config` (tokens redacted), `manager_control`, `llm_status`, and
`llm_control` (`manager_control` and `llm_control` require
`McpAllowControl: true`). Set `McpTokenEnv` (default `REVERB_MINER_MCP_TOKEN`)
to require `Authorization: Bearer <token>`. Keep `McpHost` on loopback unless
you put your own authenticated proxy in front.

```powershell
curl.exe http://127.0.0.1:8766/health
```

```json
{
  "GpuApiPort": 4069,
  "CpuApiPort": 12000,
  "GpuServiceName": "gpu-miner",
  "CpuServiceName": "cpu-miner",
  "MinerDirectory": "C:\\miners",
  "NssmPath": "C:\\miners\\nssm.exe",
  "GpuLogDirectory": "",
  "CpuLogDirectory": "",
  "Fleet": [
    {
      "Name": "local-gpu",
      "Host": "localhost",
      "Port": 4069,
      "Gpu": "GPU",
      "Platform": "Windows",
      "Local": true,
      "SshUser": ""
    }
  ]
}
```

| Field | Purpose |
|-------|---------|
| `GpuApiPort` / `CpuApiPort` | Local miner HTTP API ports |
| `GpuServiceName` / `CpuServiceName` | NSSM/Windows service names |
| `MinerDirectory` | Directory holding the miner executables and `nssm.exe` |
| `NssmPath` | Full path to `nssm.exe` |
| `GpuLogDirectory` / `CpuLogDirectory` | Optional explicit log directories; empty = auto-detect |
| `GpuProcessName` / `OverlayFileName` | Startup API-key check and overlay-conflict file |
| `GpuUpdateRepo` | GitHub `owner/repo` for GPU miner update checks; empty disables |
| `WslDistro` / `WslServiceName` | Optional WSL systemd control target |
| `McpEnabled` / `McpHost` / `McpPort` | Embedded MCP HTTP server (defaults `true`, `127.0.0.1`, `8766`) |
| `McpTokenEnv` / `McpAllowControl` | Env var holding an optional bearer token; gate control tools (default false) |
| `Fleet` | Remote rows for the fleet overview. `Local: true` uses the local API; set each remote row's `ApiToken` to that peer's GPU API token |
| `LlmLanes` | Local LLM serving lanes: `Id`, `Name`, `Host`, `Port`, `HealthPath`, `ServeScript`, `WorkingDirectory`, `Model`, `Context`, `ApiKey`, `Local`, `StartTimeoutSeconds`. Empty disables LLM controls |

An empty `Fleet` list is valid: the app shows one local miner.

Example LLM lane entry (the same build controls any number of lanes):

```json
"LlmLanes": [
  {
    "Id": "krash3-qwen4",
    "Name": "Tundra Qwen4 (krash3)",
    "Host": "127.0.0.1",
    "Port": 8080,
    "HealthPath": "/v1/models",
    "ServeScript": "C:\\strata\\serve-start.cmd",
    "WorkingDirectory": "C:\\strata",
    "Model": "qwen4",
    "Context": 65536,
    "ApiKey": "",
    "Local": true,
    "StartTimeoutSeconds": 180
  }
]
```

The status snapshot (`manager_status` / `llm_status`) includes every lane's
`up`, `state`, served `model` and `context`, expected `model`/`context` match
flags, and `canControl`. `llm_control` takes `{"lane": "<Id>", "action":
"start" | "stop" | "restart"}`.

## Prerequisites

- Windows 10/11
- .NET 10 Desktop Runtime (or a self-contained build)
- NSSM services for the GPU and CPU miners, named in `config.json`
- Miner executables (`peakminer.exe`, `xmrig.exe`, `nssm.exe`) in
  `MinerDirectory`

## Building

On Windows:

```powershell
cd ReverbMinerManager
dotnet publish -c Release -r win-x64 --self-contained true --force
```

On Linux/macOS (cross-compile):

```bash
cd ReverbMinerManager
./build.sh
```

Output:
`bin/Release/net10.0-windows/win-x64/publish/ReverbMinerManager.exe`

The build is self-contained (not single-file) — the publish folder contains
`ReverbMinerManager.exe` plus all required DLLs.

## Installing

Build `installer/ReverbMinerManager.iss` with Inno Setup 6, or run the
published executable directly. The installer:

- copies the publish folder to `C:\Tools\ReverbMinerManager` (or `D:\Tools`
  when a `D:` drive exists)
- creates Start Menu and desktop shortcuts (desktop icon selected by default)
- optionally starts the app minimized to the tray at logon
  (`HKCU\...\Run` → `ReverbMinerManager.exe /tray`)
- installs per-user (no elevation required)

## Running

```powershell
# Start minimized to tray (recommended):
"ReverbMinerManager.exe" /tray

# Or start with a visible window:
"ReverbMinerManager.exe"
```

- **Single instance**: Global mutex `Global\ReverbMinerManager` prevents
  duplicates
- **System tray**: Double-click the tray icon to restore; right-click for quick
  controls
- **Close button (X)**: Minimizes to tray instead of exiting
- **Exit**: Only via tray menu → Exit

## Terminal Tabs

- **GPU Miner Tab**: Shows the GPU miner log (configured directory, or the
  newest log under the standard per-user application-data directory)
- **CPU Miner Tab**: Shows the CPU miner log in the same way
- **Auto-scroll**: Enabled by default, disables when the user scrolls up
- **Clear**: Clears the terminal buffer
- **Scroll to Bottom**: Forces auto-scroll back on

## Fleet Integration

The optional fleet view polls each entry in `Fleet` for `/summary` JSON. A
local entry is read directly; a remote entry is read over SSH as the
configured `SshUser`. Because every host is configuration, the same build can
monitor any number of rigs without a rebuild.

This app is the only reader of miner state and the only writer of miner
services on a rig. A second collector or controller reading the same config is
how the two disagree about whether a miner is running, so none ships with it.


## Troubleshooting

| Issue | Fix |
|-------|-----|
| App won't start | Verify the .NET 8 Desktop Runtime; set `DOTNET_ROOT` if it is in a nonstandard location |
| App already running | Global mutex `Global\ReverbMinerManager` — only one instance allowed |
| Tray icon missing | The app may have crashed; run without `/tray` to see errors |
| Miners won't start | Check the service names and `NssmPath` in `config.json` |
| Pause does nothing | A service that is not pausable is stopped instead; Resume starts it again |
| Fleet shows DOWN | Check the `Host`, `SshUser` and SSH key access for that entry |

## License

MIT — see the repository root `LICENSE`.
