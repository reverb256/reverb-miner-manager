using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Net.Http;
using System.Text.Json;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>Read-only health snapshot for one configured LLM lane.</summary>
    public sealed class LlmLaneStatus
    {
        public string Id { get; set; } = string.Empty;
        public string Name { get; set; } = string.Empty;
        public string Host { get; set; } = string.Empty;
        public int Port { get; set; }
        public bool Local { get; set; }
        public bool Up { get; set; }
        public string State => Up ? "up" : "down";
        public string Model { get; set; } = string.Empty;
        public int Context { get; set; }
        public string ExpectedModel { get; set; } = string.Empty;
        public int ExpectedContext { get; set; }
        public bool? ModelMatch { get; set; }
        public bool? ContextMatch { get; set; }
        public bool CanControl { get; set; }
        public string ServeScript { get; set; } = string.Empty;
        public string Endpoint { get; set; } = string.Empty;
        public string Error { get; set; } = string.Empty;
    }

    /// <summary>
    /// Config-driven control of OpenAI-compatible LLM serving lanes.
    /// Every lane comes from AppSettings.LlmLanes; no host or port is hardcoded,
    /// so adding a lane on another rig only needs one config entry there.
    /// </summary>
    public sealed class LlmLaneService : IDisposable
    {
        private readonly HttpClient _http;

        public LlmLaneService()
        {
            _http = new HttpClient(new HttpClientHandler { UseProxy = false })
            {
                Timeout = TimeSpan.FromSeconds(3)
            };
        }

        private static IReadOnlyList<LlmLaneConfig> ConfiguredLanes =>
            AppSettings.Current.LlmLanes ?? new List<LlmLaneConfig>();

        public async Task<List<LlmLaneStatus>> GetAllStatusAsync()
        {
            var lanes = ConfiguredLanes
                .Where(l => l != null && !string.IsNullOrWhiteSpace(l.Id))
                .ToList();
            if (lanes.Count == 0) return new List<LlmLaneStatus>();
            var results = await Task.WhenAll(lanes.Select(GetStatusAsync)).ConfigureAwait(false);
            return results.ToList();
        }

        public async Task<LlmLaneStatus> GetStatusAsync(LlmLaneConfig lane)
        {
            var path = string.IsNullOrWhiteSpace(lane.HealthPath) ? "/v1/models" : lane.HealthPath;
            if (!path.StartsWith("/")) path = "/" + path;
            var status = new LlmLaneStatus
            {
                Id = lane.Id,
                Name = string.IsNullOrWhiteSpace(lane.Name) ? lane.Id : lane.Name,
                Host = string.IsNullOrWhiteSpace(lane.Host) ? "127.0.0.1" : lane.Host,
                Port = lane.Port > 0 ? lane.Port : 8080,
                Local = lane.Local,
                ExpectedModel = lane.Model ?? string.Empty,
                ExpectedContext = lane.Context,
                // Control is local-only: it launches/stops a local process.
                CanControl = lane.Local && !string.IsNullOrWhiteSpace(lane.ServeScript),
                ServeScript = lane.ServeScript ?? string.Empty,
                Endpoint = $"http://{(string.IsNullOrWhiteSpace(lane.Host) ? "127.0.0.1" : lane.Host)}:{(lane.Port > 0 ? lane.Port : 8080)}{path}"
            };
            try
            {
                using var request = new HttpRequestMessage(HttpMethod.Get, status.Endpoint);
                if (!string.IsNullOrWhiteSpace(lane.ApiKey))
                    request.Headers.TryAddWithoutValidation("Authorization", "Bearer " + lane.ApiKey);
                using var response = await _http.SendAsync(request).ConfigureAwait(false);
                var body = await response.Content.ReadAsStringAsync().ConfigureAwait(false);
                if (!response.IsSuccessStatusCode)
                {
                    status.Error = response.StatusCode == System.Net.HttpStatusCode.Unauthorized ||
                                   response.StatusCode == System.Net.HttpStatusCode.Forbidden
                        ? $"HTTP {(int)response.StatusCode}: lane requires an API key"
                        : $"HTTP {(int)response.StatusCode}";
                    return status;
                }
                if (path.Contains("/v1/models", StringComparison.OrdinalIgnoreCase))
                {
                    using var doc = JsonDocument.Parse(body);
                    if (!doc.RootElement.TryGetProperty("data", out var data) ||
                        data.ValueKind != JsonValueKind.Array)
                    {
                        status.Error = "response was not an OpenAI model list";
                        return status;
                    }
                    var first = data.EnumerateArray().FirstOrDefault();
                    if (first.ValueKind != JsonValueKind.Object)
                    {
                        status.Error = "lane listed no models";
                        return status;
                    }
                    if (first.TryGetProperty("id", out var id))
                        status.Model = id.GetString() ?? string.Empty;
                    status.Context = ReadContext(first);
                    status.Up = true;
                }
                else
                {
                    status.Up = true;
                }
                if (!string.IsNullOrEmpty(status.ExpectedModel))
                    status.ModelMatch = status.Model == status.ExpectedModel;
                if (status.ExpectedContext > 0)
                    status.ContextMatch = status.Context == status.ExpectedContext;
                var problems = new List<string>();
                if (status.ModelMatch == false)
                    problems.Add($"served model '{status.Model}' does not match expected '{status.ExpectedModel}'");
                if (status.ContextMatch == false)
                    problems.Add($"served context {status.Context} does not match expected {status.ExpectedContext}");
                if (problems.Count > 0) status.Error = string.Join("; ", problems);
            }
            catch (TaskCanceledException)
            {
                status.Error = "timed out";
            }
            catch (Exception ex)
            {
                status.Error = ex.Message;
            }
            return status;
        }

        private static int ReadContext(JsonElement model)
        {
            foreach (var key in new[] { "max_model_len", "context_length", "max_context_length", "context" })
            {
                if (model.TryGetProperty(key, out var value) &&
                    value.ValueKind == JsonValueKind.Number &&
                    value.TryGetInt32(out var number) && number > 0)
                    return number;
            }
            if (model.TryGetProperty("limit", out var limit) &&
                limit.ValueKind == JsonValueKind.Object &&
                limit.TryGetProperty("context", out var nested) &&
                nested.ValueKind == JsonValueKind.Number &&
                nested.TryGetInt32(out var ctx) && ctx > 0)
                return ctx;
            return 0;
        }

        public async Task<Dictionary<string, object?>> ControlAsync(string laneId, string action)
        {
            action = (action ?? string.Empty).Trim().ToLowerInvariant();
            var lane = ConfiguredLanes.FirstOrDefault(l =>
                l != null && string.Equals(l.Id, laneId, StringComparison.OrdinalIgnoreCase));
            if (lane == null)
                return Result(false, laneId, action, "unknown LLM lane: " + laneId);
            if (!lane.Local)
                return Result(false, lane.Id, action, "lane is remote; control it on its own host");
            return action switch
            {
                "start" => await StartAsync(lane).ConfigureAwait(false),
                "stop" => await StopAsync(lane).ConfigureAwait(false),
                "restart" => await RestartAsync(lane).ConfigureAwait(false),
                _ => Result(false, lane.Id, action, "action must be start, stop, or restart")
            };
        }

        private async Task<Dictionary<string, object?>> StartAsync(LlmLaneConfig lane)
        {
            if (!lane.Local) return Result(false, lane.Id, "start", "lane is remote");
            if (string.IsNullOrWhiteSpace(lane.ServeScript))
                return Result(false, lane.Id, "start", "no ServeScript configured for this lane");
            var current = await GetStatusAsync(lane).ConfigureAwait(false);
            if (current.Up)
                return Result(true, lane.Id, "start", status: current, alreadyRunning: true);
            if (!System.IO.File.Exists(lane.ServeScript))
                return Result(false, lane.Id, "start", $"serve script not found: {lane.ServeScript}", current);
            var workdir = !string.IsNullOrWhiteSpace(lane.WorkingDirectory)
                ? lane.WorkingDirectory
                : (System.IO.Path.GetDirectoryName(lane.ServeScript) ?? string.Empty);
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = "cmd.exe",
                    Arguments = $"/c \"\"{lane.ServeScript}\"\"",
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WorkingDirectory = workdir
                };
                var process = Process.Start(psi);
                process?.Dispose();
                if (process == null)
                    return Result(false, lane.Id, "start", "failed to start serve script", current);
            }
            catch (Exception ex)
            {
                return Result(false, lane.Id, "start", "start failed: " + ex.Message, current);
            }
            var timeoutSeconds = Math.Clamp(lane.StartTimeoutSeconds, 5, 600);
            var deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
            LlmLaneStatus status;
            while (true)
            {
                await Task.Delay(2000).ConfigureAwait(false);
                status = await GetStatusAsync(lane).ConfigureAwait(false);
                if (status.Up)
                    return Result(true, lane.Id, "start", status: status, started: true);
                if (DateTime.UtcNow >= deadline) break;
            }
            status = await GetStatusAsync(lane).ConfigureAwait(false);
            return Result(false, lane.Id, "start",
                $"timed out after {timeoutSeconds}s waiting for {status.Endpoint}", status);
        }

        private async Task<Dictionary<string, object?>> StopAsync(LlmLaneConfig lane)
        {
            if (!lane.Local) return Result(false, lane.Id, "stop", "lane is remote");
            if (string.IsNullOrWhiteSpace(lane.ServeScript))
                return Result(false, lane.Id, "stop", "no ServeScript configured for this lane");
            var pids = FindListeningPids(lane.Port);
            if (pids.Count == 0)
            {
                var status = await GetStatusAsync(lane).ConfigureAwait(false);
                return status.Up
                    ? Result(false, lane.Id, "stop", "port is answering but no local listener process was found", status)
                    : Result(true, lane.Id, "stop", status: status, alreadyStopped: true);
            }
            foreach (var pid in pids) await KillPidAsync(pid).ConfigureAwait(false);
            var freeDeadline = DateTime.UtcNow.AddSeconds(20);
            while (DateTime.UtcNow < freeDeadline && FindListeningPids(lane.Port).Count > 0)
                await Task.Delay(500).ConfigureAwait(false);
            var after = await GetStatusAsync(lane).ConfigureAwait(false);
            if (FindListeningPids(lane.Port).Count == 0)
                return Result(true, lane.Id, "stop", status: after, stopped: true);
            return Result(false, lane.Id, "stop", $"process did not release port {lane.Port}", after);
        }

        private async Task<Dictionary<string, object?>> RestartAsync(LlmLaneConfig lane)
        {
            var stop = await StopAsync(lane).ConfigureAwait(false);
            if (!(stop.TryGetValue("ok", out var ok) && ok is bool flag && flag))
                return stop;
            var start = await StartAsync(lane).ConfigureAwait(false);
            start["restarted"] = true;
            return start;
        }

        private static List<int> FindListeningPids(int port)
        {
            var pids = new HashSet<int>();
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = "netstat.exe",
                    Arguments = "-ano",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true
                };
                using var proc = Process.Start(psi);
                if (proc == null) return new List<int>();
                var output = proc.StandardOutput.ReadToEnd();
                proc.WaitForExit(5000);
                foreach (var raw in output.Split('\n'))
                {
                    var line = raw.Trim();
                    if (!line.StartsWith("TCP", StringComparison.OrdinalIgnoreCase)) continue;
                    var parts = line.Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
                    if (parts.Length < 5) continue;
                    if (!string.Equals(parts[3], "LISTENING", StringComparison.OrdinalIgnoreCase)) continue;
                    var idx = parts[1].LastIndexOf(':');
                    if (idx < 0) continue;
                    if (!int.TryParse(parts[1][(idx + 1)..], out var localPort) || localPort != port) continue;
                    if (int.TryParse(parts[4], out var pid)) pids.Add(pid);
                }
            }
            catch { }
            return pids.ToList();
        }

        private static async Task KillPidAsync(int pid)
        {
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = "taskkill.exe",
                    Arguments = $"/PID {pid} /T /F",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true
                };
                using var proc = Process.Start(psi);
                if (proc != null) await proc.WaitForExitAsync().ConfigureAwait(false);
            }
            catch { }
        }

        private static Dictionary<string, object?> Result(
            bool ok, string lane, string action, string? error = null,
            LlmLaneStatus? status = null, bool? started = null,
            bool? alreadyRunning = null, bool? stopped = null,
            bool? alreadyStopped = null)
        {
            var result = new Dictionary<string, object?>
            {
                ["ok"] = ok,
                ["lane"] = lane,
                ["action"] = action
            };
            if (!string.IsNullOrEmpty(error)) result["error"] = error;
            if (status != null)
            {
                result["up"] = status.Up;
                result["state"] = status.State;
                result["model"] = status.Model;
                result["context"] = status.Context;
                if (!string.IsNullOrEmpty(status.Error)) result["statusError"] = status.Error;
            }
            if (started.HasValue) result["started"] = started.Value;
            if (alreadyRunning.HasValue) result["alreadyRunning"] = alreadyRunning.Value;
            if (stopped.HasValue) result["stopped"] = stopped.Value;
            if (alreadyStopped.HasValue) result["alreadyStopped"] = alreadyStopped.Value;
            return result;
        }

        public void Dispose()
        {
            _http.Dispose();
        }
    }
}
