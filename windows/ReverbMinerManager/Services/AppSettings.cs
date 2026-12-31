using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// One remote (or local) miner entry for the fleet view.
    /// </summary>
    public sealed class FleetHostConfig
    {
        public string Name { get; set; } = string.Empty;
        public string Host { get; set; } = string.Empty;
        public int Port { get; set; }
        public string Gpu { get; set; } = string.Empty;
        public string Platform { get; set; } = "Linux";
        public bool Local { get; set; }
        public string SshUser { get; set; } = string.Empty;
        /// <summary>Direct API URL for a remote row; when set, RMM polls it over HTTP (no SSH).</summary>
        public string ApiUrl { get; set; } = string.Empty;
        /// <summary>API token for ApiUrl. Never rendered from inventory; preserved on the host.</summary>
        public string ApiToken { get; set; } = "";
        public double ExpectedHashrate { get; set; }
    }

    /// <summary>
    /// One OpenAI-compatible LLM serving lane. Config-driven so adding a lane
    /// on another rig (for example krash2) only needs one JSON entry there.
    /// </summary>
    public sealed class LlmLaneConfig
    {
        public string Id { get; set; } = string.Empty;
        public string Name { get; set; } = string.Empty;
        public string Host { get; set; } = "127.0.0.1";
        public int Port { get; set; } = 8080;
        public string HealthPath { get; set; } = "/v1/models";
        /// <summary>Local start script (.cmd). Empty disables control for the lane.</summary>
        public string ServeScript { get; set; } = string.Empty;
        public string WorkingDirectory { get; set; } = string.Empty;
        /// <summary>Expected served model id; empty means unchecked.</summary>
        public string Model { get; set; } = string.Empty;
        /// <summary>Expected context window; 0 means unchecked.</summary>
        public int Context { get; set; }
        /// <summary>Optional bearer key for the lane health endpoint.</summary>
        public string ApiKey { get; set; } = string.Empty;
        /// <summary>True when this manager owns the lane process on this host.</summary>
        public bool Local { get; set; } = true;
        public int StartTimeoutSeconds { get; set; } = 180;
    }

    /// <summary>
    /// Local, editable configuration. Nothing in here is specific to one
    /// machine: the defaults describe a single local miner, and every host,
    /// service name, binary directory and log directory is supplied by
    /// <c>%APPDATA%\ReverbMinerManager\config.json</c>.
    /// </summary>
    public sealed class AppSettings
    {
        public int GpuApiPort { get; set; } = 4069;
        public int CpuApiPort { get; set; } = 12000;

        /// <summary>
        /// Path on the GPU miner's stats API. peakminer serves /summary.
        /// </summary>
        public string GpuApiPath { get; set; } = "/summary";

        /// <summary>
        /// Path on the CPU miner's stats API. SRBMiner-Multi answers only when
        /// the method is in the query string (/?method=hashrate); xmrig answers
        /// at /1/summary. When the configured path fails the other one is tried
        /// automatically, so one setting covers either miner.
        /// </summary>
        public string CpuApiPath { get; set; } = "/?method=hashrate";

        /// <summary>
        /// Bearer token for the CPU miner API. xmrig is normally started with
        /// <c>--http-access-token</c>; without it the collector gets HTTP 401 and
        /// the CPU card renders empty while the miner is perfectly healthy.
        /// Empty means "no token", which is right for a bind that has none.
        /// </summary>
        public string CpuApiToken { get; set; } = string.Empty;

        /// <summary>Bearer token for the GPU miner API, when it sets one.</summary>
        public string GpuApiToken { get; set; } = string.Empty;

        public string GpuServiceName { get; set; } = "gpu-miner";
        public string CpuServiceName { get; set; } = "cpu-miner";

        /// <summary>Process name (without .exe) used for the startup API-key check.</summary>
        public string GpuProcessName { get; set; } = "gpu-miner";

        /// <summary>Overlay file that makes a native miner exit when present.</summary>
        public string OverlayFileName { get; set; } = "miner.overlay.json";

        /// <summary>GitHub owner/repo used for GPU miner update checks. Empty disables the check.</summary>
        public string GpuUpdateRepo { get; set; } = "peakminer/peakminer";

        // ------------------------------------------------------------------
        // AUTO-PAUSE. Optional policy that pauses mining while a configured
        // game is running or a local llama-server is generating. Defaults are
        // OFF: a controller must not pause a miner just because it was installed.
        // Turn it on per host in %APPDATA%\ReverbMinerManager\config.json.
        // ------------------------------------------------------------------

        /// <summary>Master switch for the auto-pause policy.</summary>
        public bool AutoPauseEnabled { get; set; }

        /// <summary>Pause the GPU miner while a configured game is running.</summary>
        public bool AutoPauseOnGame { get; set; } = true;

        /// <summary>
        /// Process names (no ".exe" needed) that count as gaming. Matching is
        /// case-insensitive and accepts a build suffix, so "FlightSimulator"
        /// matches FlightSimulator2024 as well. Put the names this machine
        /// actually runs here; an empty list disables game detection without
        /// touching <see cref="AutoPauseOnGame"/>.
        /// </summary>
        public List<string> GameProcessNames { get; set; } = new()
        {
            "FlightSimulator",
            "GenshinImpact",
            "HonkaiStarRail",
            "StarRail",
            "steam_app",
            "steam_app_genshin",
            "steam_app_default",
        };

        /// <summary>
        /// Pause while a local llama-server reports is_processing on any slot.
        /// A loaded-but-idle model does NOT count: that distinction is what the
        /// 2026-11-10 Linux incident was about, and it applies here too.
        /// </summary>
        public bool AutoPauseOnInference { get; set; } = true;

        /// <summary>
        /// llama-server ports on THIS host. Empty = no inference probing on
        /// this machine.
        /// </summary>
        public List<int> InferencePorts { get; set; } = new();

        /// <summary>
        /// Seconds without game/inference activity before the miner is resumed.
        /// Keep it short: mining is revenue, and a pause that outlives its work
        /// is pure loss. 0 resumes on the first quiet tick.
        /// </summary>
        public int AutoPauseIdleSeconds { get; set; } = 20;

        /// <summary>
        /// Also pause the CPU miner. Default false: a game or a llama request is
        /// a GPU workload, and stopping SRBMiner/xmrig for it would be a policy
        /// nobody asked for.
        /// </summary>
        public bool AutoPauseCpu { get; set; }

        public string MinerDirectory { get; set; } = @"C:\miners";
        public string NssmPath { get; set; } = @"C:\miners\nssm.exe";

        /// <summary>Optional log directory for the GPU miner. Empty = auto-detect.</summary>
        public string GpuLogDirectory { get; set; } = string.Empty;
        /// <summary>Optional log directory for the CPU miner. Empty = auto-detect.</summary>
        public string CpuLogDirectory { get; set; } = string.Empty;

        /// <summary>
        /// Exact log file for the GPU miner. Wins over every directory scan.
        /// Needed because the log rarely lives where the miner binary does:
        /// a service started with <c>--log-file</c> writes wherever that flag
        /// points, and without this the terminal tab only ever showed a
        /// "monitoring via NSSM" placeholder.
        /// </summary>
        public string GpuLogFile { get; set; } = string.Empty;

        /// <summary>Exact log file for the CPU miner. Wins over directory scans.</summary>
        public string CpuLogFile { get; set; } = string.Empty;

        /// <summary>
        /// Fleet entries. When empty a single local GPU miner is shown.
        /// </summary>
        public List<FleetHostConfig> Fleet { get; set; } = new();

        // ------------------------------------------------------------------
        // WSL systemd control. When a miner runs under WSL2 + systemd instead
        // of an NSSM Windows service, RMM uses `wsl -d <distro> -u root --
        // systemctl ...` to start/stop/restart it.
        // ------------------------------------------------------------------

        /// <summary>Use WSL systemd for GPU miner control instead of NSSM.</summary>
        public bool UseWslService { get; set; }

        /// <summary>WSL distro name (default: archlinux).</summary>
        public string WslDistro { get; set; } = "archlinux";

        /// <summary>systemd service name inside WSL (default: gpu-miner.service).</summary>
        public string WslServiceName { get; set; } = "gpu-miner.service";

        // ------------------------------------------------------------------
        // Remote inference probing. Inference can run on a different host
        // than the miner; auto-pause probes these remote /slots endpoints too.
        // ------------------------------------------------------------------

        /// <summary>Remote host:port pairs for inference probing, e.g. "box:21590".</summary>
        public List<string> InferenceHosts { get; set; } = new();

        /// <summary>
        /// Local OpenAI-compatible LLM serving lanes shown and controlled by
        /// this manager. Empty means no LLM section rows. Add one entry per
        /// local lane (for example a Strata profile); no code change needed.
        /// </summary>
        public List<LlmLaneConfig> LlmLanes { get; set; } = new();

        // ------------------------------------------------------------------
        // GPU version compatibility (Prio 5). Block miner versions known to
        /// crash on the installed GPU generation.
        // ------------------------------------------------------------------

        /// <summary>Run GPU generation + version compatibility check at startup.</summary>
        public bool GpuCheckerEnabled { get; set; } = true;

        // ------------------------------------------------------------------
        // Embedded MCP endpoint. Read-only tools are always available when
        // enabled; control tools require McpAllowControl=true. The HTTP bearer
        // token is read from the environment variable McpTokenEnv (empty means
        // no auth, so keep McpHost on loopback for local use).
        // ------------------------------------------------------------------
        public bool McpEnabled { get; set; } = true;
        public string McpHost { get; set; } = "127.0.0.1";
        public int McpPort { get; set; } = 8766;
        public string McpTokenEnv { get; set; } = "REVERB_MINER_MCP_TOKEN";
        public bool McpAllowControl { get; set; } = false;

        [JsonIgnore]
        public string StagingDirectory => Path.Combine(MinerDirectory, "staging");

        [JsonIgnore]
        public static string ConfigDirectory => Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            "ReverbMinerManager");

        [JsonIgnore]
        public static string ConfigPath => Path.Combine(ConfigDirectory, "config.json");

        /// <summary>
        /// Config next to the exe wins over %APPDATA%. A logon task on a rig
        /// can start with the Task Scheduler environment, where
        /// GetFolderPath(ApplicationData) resolves to a systemprofile AppData
        /// that holds no config - measured 2026-12-02: the app ran on defaults,
        /// InferencePorts was empty, and mining never paused.
        /// </summary>
        [JsonIgnore]
        public static string PortableConfigPath =>
            Path.Combine(AppContext.BaseDirectory, "config.json");

        public const string ConfigEnvVar = "REVERB_MINER_MANAGER_WINDOWS_CONFIG";

        /// <summary>Set from --config PATH before the first AppSettings.Current read.</summary>
        public static string? ConfigOverridePath { get; set; }

        /// <summary>An explicit --config or environment path, or empty when using defaults.</summary>
        public static string ExplicitConfigPath
        {
            get
            {
                if (!string.IsNullOrWhiteSpace(ConfigOverridePath))
                    return Path.GetFullPath(ConfigOverridePath!);
                var env = Environment.GetEnvironmentVariable(ConfigEnvVar);
                return string.IsNullOrWhiteSpace(env) ? string.Empty : Path.GetFullPath(env);
            }
        }

        private static string? _loadedPath;

        public static AppSettings Load()
        {
            var explicitPath = ExplicitConfigPath;
            var candidates = explicitPath.Length > 0
                ? new[] { explicitPath }
                : new[] { PortableConfigPath, ConfigPath };
            foreach (var path in candidates)
            {
                try
                {
                    if (!File.Exists(path)) continue;
                    var loaded = JsonSerializer.Deserialize<AppSettings>(
                        File.ReadAllText(path),
                        new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
                    if (loaded != null)
                    {
                        loaded.Normalize();
                        _loadedPath = path;
                        return loaded;
                    }
                }
                catch
                {
                    // A malformed config must not stop the app: try the next.
                }
            }

            if (explicitPath.Length > 0) _loadedPath = explicitPath;
            var defaults = new AppSettings();
            defaults.Normalize();
            return defaults;
        }

        private void Normalize()
        {
            if (string.IsNullOrWhiteSpace(GpuProcessName)) GpuProcessName = "gpu-miner";
            if (string.IsNullOrWhiteSpace(OverlayFileName)) OverlayFileName = "miner.overlay.json";
            if (string.IsNullOrWhiteSpace(WslServiceName)) WslServiceName = "gpu-miner.service";
            if (string.IsNullOrWhiteSpace(McpHost)) McpHost = "127.0.0.1";
            if (McpPort <= 0 || McpPort > 65535) McpPort = 8766;
            if (string.IsNullOrWhiteSpace(McpTokenEnv)) McpTokenEnv = "REVERB_MINER_MCP_TOKEN";
            if (LlmLanes == null) LlmLanes = new List<LlmLaneConfig>();
            foreach (var lane in LlmLanes)
            {
                if (lane == null) continue;
                if (string.IsNullOrWhiteSpace(lane.Host)) lane.Host = "127.0.0.1";
                if (lane.Port <= 0 || lane.Port > 65535) lane.Port = 8080;
                if (string.IsNullOrWhiteSpace(lane.HealthPath)) lane.HealthPath = "/v1/models";
                if (!lane.HealthPath.StartsWith("/")) lane.HealthPath = "/" + lane.HealthPath;
                if (string.IsNullOrWhiteSpace(lane.Id))
                    lane.Id = string.IsNullOrWhiteSpace(lane.Name) ? $"lane-{lane.Port}" : lane.Name;
                if (lane.StartTimeoutSeconds <= 0) lane.StartTimeoutSeconds = 180;
                lane.StartTimeoutSeconds = Math.Clamp(lane.StartTimeoutSeconds, 5, 600);
            }
            if (Fleet == null) Fleet = new List<FleetHostConfig>();
            if (Fleet.Count == 0)
            {
                Fleet.Add(new FleetHostConfig
                {
                    Name = "local-gpu",
                    Host = "localhost",
                    Port = GpuApiPort,
                    Gpu = "GPU",
                    Platform = "Windows",
                    Local = true
                });
            }
        }

        /// <summary>Persist the live settings object (used by the UI auto-pause toggle).</summary>
        public static string Save()
        {
            var explicitPath = ExplicitConfigPath;
            var target = explicitPath.Length > 0
                ? explicitPath
                : (!string.IsNullOrEmpty(_loadedPath)
                    ? _loadedPath!
                    : (File.Exists(PortableConfigPath) ? PortableConfigPath : ConfigPath));
            var dir = Path.GetDirectoryName(target);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            var json = JsonSerializer.Serialize(Current, new JsonSerializerOptions { WriteIndented = true });
            File.WriteAllText(target, json);
            return target;
        }

        public static AppSettings Current { get; } = Load();
    }
}
