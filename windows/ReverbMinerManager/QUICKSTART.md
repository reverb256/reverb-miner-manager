# Reverb Miner Manager — Quickstart

Windows WPF tray app for managing GPU and CPU miners. All machine details
(hosts, service names, paths, ports) live in
`%APPDATA%\ReverbMinerManager\config.json`; nothing is compiled in.

## Layout

```
ReverbMinerManager/
├── ReverbMinerManager/       # WPF application source
├── installer/               # Inno Setup 6 script
└── config.example.json      # Copy to %APPDATA%\ReverbMinerManager\config.json
```

The app is the only thing that reads miner state or controls a miner. There is
no script, collector or dashboard alongside it: two readers of the same config
and two writers of the same services is how they end up disagreeing with each
other, so that surface was removed on 2026-12-02.


## Build

```bash
cd ReverbMinerManager
./build.sh            # Linux/macOS cross-compile
```

or on Windows:

```powershell
cd ReverbMinerManager
dotnet publish -c Release -r win-x64 --self-contained true
```

Output: `bin/Release/net10.0-windows/win-x64/publish/`

## Install

1. Copy the publish folder to the target machine.
2. Either run `ReverbMinerManager.exe` directly, or compile
   `installer/ReverbMinerManager.iss` with Inno Setup 6 and run the resulting
   `ReverbMinerManager-Setup.exe`.
3. The installer places the app in `C:\Tools\ReverbMinerManager` (or
   `D:\Tools` when a `D:` drive exists), creates Start Menu and optional
   desktop shortcuts (desktop icon selected by default), and can enable
   "start minimized to tray at logon".

## Configure

Create `%APPDATA%\ReverbMinerManager\config.json` (or pass `--config PATH`
or set `$REVERB_MINER_MANAGER_WINDOWS_CONFIG`). See `config.example.json`.
Minimum:

```json
{
  "GpuApiPort": 4069,
  "CpuApiPort": 12000,
  "GpuServiceName": "gpu-miner",
  "CpuServiceName": "cpu-miner",
  "MinerDirectory": "C:\\miners",
  "NssmPath": "C:\\miners\\nssm.exe",
  "Fleet": [
    { "Name": "local-gpu", "Host": "localhost", "Port": 4069,
      "Gpu": "GPU", "Platform": "Windows", "Local": true, "SshUser": "" }
  ]
}
```

- `GpuServiceName` / `CpuServiceName`: names of the NSSM services to control.
- `MinerDirectory`: where the miner executables and `nssm.exe` live.
- `Fleet`: optional remote rows. Each non-local row is polled over SSH as
  `SshUser@Host`; leave the list with one local row for a standalone rig.

## Run

```powershell
"C:\Tools\ReverbMinerManager\ReverbMinerManager.exe"          # window
"C:\Tools\ReverbMinerManager\ReverbMinerManager.exe" /tray    # tray only
```

- Only one instance can run (`Global\ReverbMinerManager` mutex).
- Closing the window minimizes to the tray; exit from the tray menu.
- Tray icon appears whenever the app is running.
- Embedded MCP: `http://127.0.0.1:8766/mcp` (`McpEnabled`, `McpAllowControl`, `McpTokenEnv`).

## Troubleshooting

| Symptom | Check |
|---------|-------|
| App immediately exits | .NET 8 Desktop Runtime installed? `DOTNET_ROOT` correct? |
| "Already running" | Another instance owns the global mutex; use the tray icon |
| Start/Stop does nothing | `GpuServiceName` / `CpuServiceName` / `NssmPath` in config |
| Pause does nothing | Not-pausable services are stopped instead; Resume starts them |
| Fleet row is DOWN | `Host` / `SshUser` reachable and SSH key authorized |
| No log output | Set `GpuLogDirectory` / `CpuLogDirectory`, or check the standard per-user log folder |
