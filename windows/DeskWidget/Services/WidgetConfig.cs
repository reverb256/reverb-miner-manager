using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace DeskWidget.Services
{
    /// <summary>One fleet entry. Mirrors the ReverbMinerManager fleet shape.</summary>
    public sealed class FleetHost
    {
        public string Name { get; set; } = "";
        public string Host { get; set; } = "";
        public int Port { get; set; } = 4069;
        public string Gpu { get; set; } = "";
        public string ApiToken { get; set; } = "";
        public string ApiUrl { get; set; } = "";
        public bool Local { get; set; }
        public string Platform { get; set; } = "Linux";
    }

    /// <summary>
    /// Local, editable configuration. Nothing here is specific to one machine:
    /// every host, port and token is supplied by the config file. An absent
    /// fleet means a single local miner.
    /// </summary>
    public sealed class WidgetConfig
    {
        public int PollSeconds { get; set; } = 10;
        /// <summary>BottomRight | BottomLeft | TopRight | TopLeft. Used until the card is dragged.</summary>
        public string Corner { get; set; } = "BottomRight";
        /// <summary>0.0-1.0 background opacity.</summary>
        public double Opacity { get; set; } = 0.92;
        /// <summary>True = mouse clicks pass through the widget to the desktop.
        /// False = the card can be dragged to any spot on the desktop.</summary>
        public bool ClickThrough { get; set; } = false;
        /// <summary>Optional fleet-llm-router base URL; empty disables the AI models line.</summary>
        public string RouterUrl { get; set; } = "";
        /// <summary>Optional path to a file with the router client bearer token.</summary>
        public string RouterTokenFile { get; set; } = "";
        /// <summary>Optional environment variable name that holds the router client bearer token.</summary>
        public string RouterTokenEnv { get; set; } = "";
        /// <summary>Local llama-server ports to probe for /slots is_processing.</summary>
        public List<int> InferencePorts { get; set; } = new();
        /// <summary>Remote "host:port" inference probes.</summary>
        public List<string> InferenceHosts { get; set; } = new();
        public string GpuApiPath { get; set; } = "/summary";
        public List<FleetHost> Fleet { get; set; } = new();

        [JsonIgnore]
        public static string PortableConfigPath =>
            Path.Combine(AppContext.BaseDirectory, "widget-config.json");

        [JsonIgnore]
        public static string AppDataConfigPath =>
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "DeskWidget", "config.json");

        /// <summary>Last dragged position, saved separately from the editable config.</summary>
        [JsonIgnore]
        public static string PositionPath =>
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                "DeskWidget", "position.json");

        public const string ConfigEnvVar = "REVERB_DESK_WIDGET_CONFIG";

        private sealed class WidgetPosition
        {
            public double X { get; set; }
            public double Y { get; set; }
        }

        /// <summary>Return the saved card position, or null when none is usable.</summary>
        public static (double X, double Y)? LoadPosition()
        {
            try
            {
                if (!File.Exists(PositionPath)) return null;
                var saved = JsonSerializer.Deserialize<WidgetPosition>(
                    File.ReadAllText(PositionPath),
                    new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
                if (saved == null) return null;
                if (double.IsNaN(saved.X) || double.IsNaN(saved.Y)
                    || double.IsInfinity(saved.X) || double.IsInfinity(saved.Y)) return null;
                return (saved.X, saved.Y);
            }
            catch { return null; }
        }

        /// <summary>Persist the card position after a drag.</summary>
        public static void SavePosition(double x, double y)
        {
            try
            {
                var dir = Path.GetDirectoryName(PositionPath);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                File.WriteAllText(PositionPath,
                    JsonSerializer.Serialize(new WidgetPosition { X = x, Y = y }));
            }
            catch { /* position persistence is best-effort */ }
        }

        /// <summary>
        /// Resolve the router client bearer token from RouterTokenFile, then
        /// RouterTokenEnv. Returns "" when neither yields a non-empty token so
        /// callers skip authenticated requests instead of sending 401s.
        /// </summary>
        public string ResolveRouterToken()
        {
            var file = (RouterTokenFile ?? "").Trim();
            if (file.Length > 0)
            {
                try
                {
                    file = Environment.ExpandEnvironmentVariables(file);
                    if (file == "~")
                    {
                        file = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
                    }
                    else if (file.StartsWith("~/") || file.StartsWith("~\\"))
                    {
                        file = Path.Combine(
                            Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                            file.Substring(2));
                    }
                    if (File.Exists(file))
                    {
                        var token = File.ReadAllText(file).Trim();
                        if (token.Length > 0) return token;
                    }
                }
                catch { /* unreadable token file: fall through to env var */ }
            }

            var envName = (RouterTokenEnv ?? "").Trim();
            if (envName.Length > 0)
            {
                try
                {
                    var token = (Environment.GetEnvironmentVariable(envName) ?? "").Trim();
                    if (token.Length > 0) return token;
                }
                catch { /* unreadable environment: no token */ }
            }
            return "";
        }

        public static WidgetConfig Load()
        {
            var env = Environment.GetEnvironmentVariable(ConfigEnvVar);
            var candidates = new List<string>();
            if (!string.IsNullOrWhiteSpace(env)) candidates.Add(Path.GetFullPath(env));
            candidates.Add(PortableConfigPath);
            candidates.Add(AppDataConfigPath);

            foreach (var path in candidates)
            {
                try
                {
                    if (!File.Exists(path)) continue;
                    var loaded = JsonSerializer.Deserialize<WidgetConfig>(
                        File.ReadAllText(path),
                        new JsonSerializerOptions { PropertyNameCaseInsensitive = true });
                    if (loaded != null) { loaded.Normalize(); return loaded; }
                }
                catch { /* malformed config: try the next candidate */ }
            }

            var defaults = new WidgetConfig();
            defaults.Normalize();
            return defaults;
        }

        private void Normalize()
        {
            if (PollSeconds < 3) PollSeconds = 10;
            if (Opacity < 0.3) Opacity = 0.92;
            if (string.IsNullOrWhiteSpace(Corner)) Corner = "BottomRight";
            if (string.IsNullOrWhiteSpace(GpuApiPath)) GpuApiPath = "/summary";
            RouterUrl = (RouterUrl ?? "").Trim();
            RouterTokenFile = (RouterTokenFile ?? "").Trim();
            RouterTokenEnv = (RouterTokenEnv ?? "").Trim();
            if (Fleet == null) Fleet = new List<FleetHost>();
            if (InferencePorts == null) InferencePorts = new List<int>();
            if (InferenceHosts == null) InferenceHosts = new List<string>();
            if (Fleet.Count == 0)
            {
                Fleet.Add(new FleetHost
                {
                    Name = "local-gpu",
                    Host = "localhost",
                    Port = 4069,
                    Gpu = "GPU",
                    Platform = "Windows",
                    Local = true
                });
            }
        }
    }
}
