using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Threading;

namespace ReverbMinerManager;

public partial class App : System.Windows.Application
{
    // Held for the process lifetime so the global name stays owned; a local
    // would be collected and a second launch would then succeed.
    private static Mutex? _instanceMutex;
    private Services.McpServer? _mcpServer;
    private Services.LlmLaneService? _llmLaneService;

    /// <summary>True when launched with <c>/tray</c> (start hidden in the tray).</summary>
    public bool StartMinimizedToTray { get; private set; }

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        var configArg = ReadConfigArg(e.Args);
        if (!string.IsNullOrWhiteSpace(configArg))
            Services.AppSettings.ConfigOverridePath = configArg;

        // Log unhandled exceptions to a temp file so crashes are diagnosable
        // from a remote/non-interactive session.
        Dispatcher.UnhandledException += (s, args) =>
        {
            try
            {
                var path = Path.Combine(Path.GetTempPath(), "rmm-crash.log");
                File.WriteAllText(path, args.Exception.ToString());
            }
            catch { }
            args.Handled = true;
            Shutdown();
        };
        AppDomain.CurrentDomain.UnhandledException += (s, args) =>
        {
            try
            {
                var path = Path.Combine(Path.GetTempPath(), "rmm-crash.log");
                File.WriteAllText(path, args.ExceptionObject.ToString());
            }
            catch { }
        };

        StartMinimizedToTray = e.Args.Any(arg =>
            string.Equals(arg, "/tray", StringComparison.OrdinalIgnoreCase) || string.Equals(arg, "--tray", StringComparison.OrdinalIgnoreCase));

        // Diagnostic breadcrumb (2026-12-02): on a rig the app is launched by a
        // logon task with /tray and has no visible window, so this line and the
        // MainWindow ctor line are the only way to tell how far startup got.
        Services.AutoPauseService.Log("app startup tray=" + StartMinimizedToTray);

        // ── Startup validation (Prio 2 + Prio 4) ──────────────────────────
        // 1. API key alignment: warn if GpuApiToken doesn't match the miner's
        //    actual --api-key from its process command line.
        // 2. Overlay.json conflict: warn if peakminer.overlay.json exists in
        //    the miner directory (it kills native Windows miners).
        // Both are non-fatal: they log a warning and continue, since the app
        // may still be useful for monitoring even with a mismatched key.
        var startupSettings = Services.AppSettings.Current;
        ValidateStartup(startupSettings);

        // Ensure single instance
        _instanceMutex = new Mutex(true, "Global\\ReverbMinerManager", out bool createdNew);
        if (!createdNew)
        {
            // A logon/tray launch must not block on a modal dialog; it just
            // yields to the instance that already owns the mutex.
            if (!StartMinimizedToTray)
            {
                System.Windows.MessageBox.Show("Reverb Miner Manager is already running.", "Already Running",
                    MessageBoxButton.OK, MessageBoxImage.Information);
            }
            Shutdown();
            return;
        }

        StartMcpServer(startupSettings);
    }

    private static string? ReadConfigArg(string[] args)
    {
        for (var i = 0; i < args.Length; i++)
        {
            if (string.Equals(args[i], "--config", StringComparison.OrdinalIgnoreCase) && i + 1 < args.Length)
                return args[i + 1];
            if (args[i].StartsWith("--config=", StringComparison.OrdinalIgnoreCase))
                return args[i][("--config=".Length)..];
        }
        return null;
    }

    private void StartMcpServer(Services.AppSettings settings)
    {
        if (!settings.McpEnabled) return;
        try
        {
            var controlNssm = new Services.NssmService();
            var llmLanes = new Services.LlmLaneService();
            _llmLaneService = llmLanes;
            async Task<object> LlmControlAsync(string lane, string action)
                => await llmLanes.ControlAsync(lane, action);
            async Task<object> ControlAsync(string miner, string action, string? path)
            {
                bool ok;
                if (miner == "cpu")
                {
                    ok = action switch
                    {
                        "start" => await controlNssm.StartCpuMinerAsync(),
                        "stop" => await controlNssm.StopCpuMinerAsync(),
                        "pause" => await controlNssm.PauseCpuMinerAsync(),
                        "resume" => await controlNssm.ResumeCpuMinerAsync(),
                        "restart" => await controlNssm.RestartCpuMinerAsync(),
                        "set" when !string.IsNullOrWhiteSpace(path) => await controlNssm.SetCpuMinerApplicationAsync(path!),
                        _ => false
                    };
                }
                else
                {
                    ok = action switch
                    {
                        "start" => await controlNssm.StartGpuMinerAsync(),
                        "stop" => await controlNssm.StopGpuMinerAsync(),
                        "pause" => await controlNssm.PauseGpuMinerAsync(),
                        "resume" => await controlNssm.ResumeGpuMinerAsync(),
                        "restart" => await controlNssm.RestartGpuMinerAsync(),
                        "set" when !string.IsNullOrWhiteSpace(path) => await controlNssm.SetGpuMinerApplicationAsync(path!),
                        _ => false
                    };
                }
                return new Dictionary<string, object?> { ["ok"] = ok, ["miner"] = miner, ["action"] = action };
            }

            _mcpServer = new Services.McpServer(
                statusProvider: () => Dispatcher.Invoke(() =>
                    (object?)((MainWindow?.DataContext as ViewModels.MainViewModel)?.GetMcpSnapshot())),
                configProvider: () => Services.AppSettings.Current,
                controlHandler: ControlAsync,
                llmControlHandler: LlmControlAsync);
            _mcpServer.Start();
            Services.AutoPauseService.Log($"MCP HTTP on {settings.McpHost}:{settings.McpPort}");
        }
        catch (Exception ex)
        {
            Services.AutoPauseService.Log("MCP start failed: " + ex.Message);
        }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        _mcpServer?.Dispose();
        _mcpServer = null;
        _llmLaneService?.Dispose();
        _llmLaneService = null;
        base.OnExit(e);
    }

    /// <summary>
    /// Startup validation: API key alignment + overlay-file conflict check.
    /// Non-fatal: logs warnings and continues.
    /// </summary>
    private static void ValidateStartup(Services.AppSettings settings)
    {
        try
        {
            // Overlay conflict
            var overlay = new Services.OverlayChecker(settings.MinerDirectory, settings.OverlayFileName);
            if (overlay.Exists)
                Services.AutoPauseService.Log("STARTUP WARNING: " + overlay.Warning);

            // API key alignment - peek at miner process cmdline for --api-key
            try
            {
                var processName = new string(settings.GpuProcessName.Where(char.IsLetterOrDigit).ToArray());
                if (string.IsNullOrWhiteSpace(processName)) return;
                using var ps = new Process
                {
                    StartInfo = new ProcessStartInfo
                    {
                        FileName = "wmic",
                        Arguments = $"process where \"name='{processName}.exe'\" get commandline /format:list",
                        UseShellExecute = false,
                        RedirectStandardOutput = true,
                        CreateNoWindow = true
                    }
                };
                ps.Start();
                var output = ps.StandardOutput.ReadToEnd();
                ps.WaitForExit(3000);

                var apiKeyLine = output.Split('\n')
                    .FirstOrDefault(l => l.Contains("--api-key="));
                if (apiKeyLine != null)
                {
                    var keyStart = apiKeyLine.IndexOf("--api-key=") + 10;
                    var keyEnd = apiKeyLine.IndexOf(' ', keyStart);
                    if (keyEnd < 0) keyEnd = apiKeyLine.Length;
                    var minerKey = apiKeyLine.Substring(keyStart, keyEnd - keyStart).Trim();
                    if (!string.IsNullOrWhiteSpace(minerKey) &&
                        !string.IsNullOrWhiteSpace(settings.GpuApiToken) &&
                        minerKey != settings.GpuApiToken)
                    {
                        Services.AutoPauseService.Log("STARTUP WARNING: GpuApiToken mismatch - update config.json so it matches the running miner.");
                    }
                }
            }
            catch { } // wmic may not exist or the miner may not be running yet
        }
        catch { }
    }
}
