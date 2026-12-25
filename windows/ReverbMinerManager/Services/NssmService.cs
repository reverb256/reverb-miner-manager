using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    public class NssmService : IDisposable
    {
        private readonly string _nssmPath;
        private readonly string _gpuServiceName;
        private readonly string _cpuServiceName;
        private readonly WslService? _wslService;

        public NssmService(string? nssmPath = null)
        {
            var settings = AppSettings.Current;
            _nssmPath = string.IsNullOrWhiteSpace(nssmPath) ? settings.NssmPath : nssmPath!;
            _gpuServiceName = settings.GpuServiceName;
            _cpuServiceName = settings.CpuServiceName;
            if (settings.UseWslService)
                _wslService = new WslService(settings.WslDistro, settings.WslServiceName);
        }

        public async Task<ServiceStatus> GetGpuServiceStatusAsync()
        {
            // peakminer's own control API is the source of truth on the WSL/k3s
            // rigs: there is no NSSM service or peakminer.service unit anymore.
            // GET /control/state returns 200 only with the current API key.
            var apiPaused = await GetGpuPausedFromApiAsync();
            if (apiPaused.HasValue)
            {
                return new ServiceStatus
                {
                    Exists = true,
                    Status = apiPaused.Value ? "Paused" : "Running",
                    CanStop = true,
                    CanPause = true,
                    StartType = "Miner control API"
                };
            }
            if (_wslService != null)
            {
                var active = await _wslService.IsActiveAsync();
                return new ServiceStatus
                {
                    Exists = true,
                    Status = active ? "Running" : "Stopped",
                    CanStop = true,
                    CanPause = false,
                    StartType = "Automatic"
                };
            }
            return await GetServiceStatusAsync(_gpuServiceName);
        }

        public async Task<ServiceStatus> GetCpuServiceStatusAsync()
        {
            return await GetServiceStatusAsync(_cpuServiceName);
        }

        private async Task<ServiceStatus> GetServiceStatusAsync(string serviceName)
        {
            // An empty service name means no miner service is configured for
            // this role. Without this guard `sc query` (no args) lists every
            // service, finds a RUNNING one, and the card falsely shows Running.
            if (string.IsNullOrWhiteSpace(serviceName))
                return new ServiceStatus { Exists = false, Status = "NotConfigured" };
            try
            {
                // Check if service exists via sc query
                var startInfo = new ProcessStartInfo
                {
                    FileName = "sc.exe",
                    Arguments = $"query {serviceName}",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    StandardOutputEncoding = System.Text.Encoding.UTF8
                };

                using var process = new Process { StartInfo = startInfo };
                process.Start();
                var output = await process.StandardOutput.ReadToEndAsync();
                await process.WaitForExitAsync();

                var status = new ServiceStatus { Exists = false };
                if (process.ExitCode == 0 && output.Contains("STATE"))
                {
                    status.Exists = true;
                    if (output.Contains("RUNNING")) status.Status = "Running";
                    else if (output.Contains("STOPPED")) status.Status = "Stopped";
                    else if (output.Contains("PAUSED")) status.Status = "Paused";
                    else if (output.Contains("START_PENDING")) status.Status = "Starting";
                    else if (output.Contains("STOP_PENDING")) status.Status = "Stopping";
                    else if (output.Contains("PAUSE_PENDING")) status.Status = "Pausing";
                    else if (output.Contains("CONTINUE_PENDING")) status.Status = "Resuming";
                    else status.Status = "Unknown";

                    // Get start type
                    var configInfo = new ProcessStartInfo
                    {
                        FileName = "sc.exe",
                        Arguments = $"qc {serviceName}",
                        UseShellExecute = false,
                        RedirectStandardOutput = true,
                        CreateNoWindow = true,
                        StandardOutputEncoding = System.Text.Encoding.UTF8
                    };
                    using var configProcess = new Process { StartInfo = configInfo };
                    configProcess.Start();
                    var configOutput = await configProcess.StandardOutput.ReadToEndAsync();
                    await configProcess.WaitForExitAsync();

                    if (configOutput.Contains("AUTO_START")) status.StartType = "Automatic";
                    else if (configOutput.Contains("DEMAND_START")) status.StartType = "Manual";
                    else if (configOutput.Contains("DISABLED")) status.StartType = "Disabled";

                    // Check if service accepts pause/continue
                    status.CanPause = output.Contains("ACCEPTS_PAUSE");
                    status.CanStop = output.Contains("STOPPABLE");
                }

                return status;
            }
            catch
            {
                return new ServiceStatus { Exists = false, Status = "Error" };
            }
        }

        public async Task<bool> StartGpuMinerAsync()
        {
            if (await TryMinerControlAsync(isCpu: false, "resume")) return true;
            if (_wslService != null) return await _wslService.StartAsync();
            return await ControlServiceAsync(_gpuServiceName, "start");
        }

        public async Task<bool> StopGpuMinerAsync()
        {
            if (await TryMinerControlAsync(isCpu: false, "pause")) return true;
            if (_wslService != null) return await _wslService.StopAsync();
            return await ControlServiceAsync(_gpuServiceName, "stop");
        }

        public async Task<bool> PauseGpuMinerAsync()
        {
            return await PauseWithFallbackAsync(_gpuServiceName, isCpu: false);
        }

        public async Task<bool> ResumeGpuMinerAsync()
        {
            return await ResumeWithFallbackAsync(_gpuServiceName, isCpu: false);
        }

        public async Task<bool> SetGpuMinerApplicationAsync(string applicationPath)
        {
            if (_wslService != null) return false; // WSL services use a fixed binary path
            return await SetServiceApplicationAsync(_gpuServiceName, applicationPath);
        }

        public async Task<bool> SetCpuMinerApplicationAsync(string applicationPath)
        {
            return await SetServiceApplicationAsync(_cpuServiceName, applicationPath);
        }

        public async Task<bool> RestartGpuMinerAsync()
        {
            if (_wslService != null) return await _wslService.RestartAsync();
            await StopGpuMinerAsync();
            await Task.Delay(2000);
            return await StartGpuMinerAsync();
        }

        public async Task<bool> StartCpuMinerAsync()
        {
            return await ControlServiceAsync(_cpuServiceName, "start");
        }

        public async Task<bool> StopCpuMinerAsync()
        {
            return await ControlServiceAsync(_cpuServiceName, "stop");
        }

        public async Task<bool> PauseCpuMinerAsync()
        {
            return await PauseWithFallbackAsync(_cpuServiceName, isCpu: true);
        }

        public async Task<bool> ResumeCpuMinerAsync()
        {
            return await ResumeWithFallbackAsync(_cpuServiceName, isCpu: true);
        }

        public async Task<bool> RestartCpuMinerAsync()
        {
            await StopCpuMinerAsync();
            await Task.Delay(2000);
            return await StartCpuMinerAsync();
        }

        /// <summary>
        /// Pause the miner itself when it has a control API, so the process and
        /// the pool connection stay alive and resume is instant.
        ///
        /// peakminer exposes POST /control/pause|resume, enabled on these hosts
        /// with --api-control pause (it requires --api-key and is rate limited,
        /// so a 429 is not treated as a hard failure on the first try).
        /// SRBMiner exposes GET /?method=pause|resume.
        ///
        /// When neither answers (or the miner is xmrig, which has no pause
        /// verb), fall back to stopping the service: "pause" must still mean
        /// "stop mining" on a host where the button would otherwise do nothing.
        /// </summary>
        private async Task<bool> PauseWithFallbackAsync(string serviceName, bool isCpu)
        {
            if (await TryMinerControlAsync(isCpu, "pause")) return true;
            if (!isCpu && _wslService != null) return await _wslService.StopAsync();
            var status = await GetServiceStatusAsync(serviceName);
            return await ControlServiceAsync(serviceName, status.CanPause ? "pause" : "stop");
        }

        /// <summary>
        /// Read peakminer's /control/state. Returns null when the API is not
        /// reachable/authorized, so legacy NSSM/WSL status remains the fallback.
        /// </summary>
        private static async Task<bool?> GetGpuPausedFromApiAsync()
        {
            var settings = AppSettings.Current;
            try
            {
                using var handler = new HttpClientHandler { UseProxy = false };
                using var http = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(3) };
                using var req = new HttpRequestMessage(
                    HttpMethod.Get, $"http://127.0.0.1:{settings.GpuApiPort}/control/state");
                if (!string.IsNullOrWhiteSpace(settings.GpuApiToken))
                    req.Headers.TryAddWithoutValidation("X-API-Key", settings.GpuApiToken);
                using var resp = await http.SendAsync(req);
                if (!resp.IsSuccessStatusCode) return null;
                var raw = await resp.Content.ReadAsStringAsync();
                using var doc = JsonDocument.Parse(raw);
                if (doc.RootElement.ValueKind == JsonValueKind.Object &&
                    doc.RootElement.TryGetProperty("gpus", out var gpus) &&
                    gpus.ValueKind == JsonValueKind.Array)
                {
                    var any = false;
                    foreach (var gpu in gpus.EnumerateArray())
                    {
                        any = true;
                        if (gpu.ValueKind == JsonValueKind.Object &&
                            gpu.TryGetProperty("paused", out var paused) &&
                            paused.ValueKind == JsonValueKind.True)
                            return true;
                    }
                    if (any) return false;
                }
                return null;
            }
            catch
            {
                return null;
            }
        }

        /// <summary>Resume through the miner's API, else start the service.</summary>
        private async Task<bool> ResumeWithFallbackAsync(string serviceName, bool isCpu)
        {
            if (await TryMinerControlAsync(isCpu, "resume")) return true;
            if (!isCpu && _wslService != null) return await _wslService.StartAsync();
            var status = await GetServiceStatusAsync(serviceName);
            if (status.Status == "Paused")
                return await ControlServiceAsync(serviceName, "continue");
            return await ControlServiceAsync(serviceName, "start");
        }

        /// <summary>
        /// Ask the miner to pause/resume itself. Returns false when the miner
        /// has no control surface, which is the signal to use the service verb.
        /// </summary>
        private static async Task<bool> TryMinerControlAsync(bool isCpu, string action)
        {
            var settings = AppSettings.Current;
            var port = isCpu ? settings.CpuApiPort : settings.GpuApiPort;
            var token = isCpu ? settings.CpuApiToken : settings.GpuApiToken;

            for (var attempt = 1; attempt <= 3; attempt++)
            {
                try
                {
                    using var handler = new HttpClientHandler { UseProxy = false };
                    using var http = new HttpClient(handler) { Timeout = TimeSpan.FromSeconds(8) };

                    if (!isCpu)
                    {
                        using var req = new HttpRequestMessage(
                            HttpMethod.Post, $"http://127.0.0.1:{port}/control/{action}");
                        if (!string.IsNullOrWhiteSpace(token))
                            req.Headers.TryAddWithoutValidation("X-API-Key", token);
                        // The control route rejects an empty body with 415, so a
                        // JSON content type and an empty object are required.
                        req.Content = new StringContent("{}", Encoding.UTF8, "application/json");
                        using var resp = await http.SendAsync(req);
                        if (resp.IsSuccessStatusCode) return true;
                        if ((int)resp.StatusCode == 429 && attempt < 3)
                        {
                            await Task.Delay(3000 * attempt);
                            continue;
                        }
                        return false;
                    }

                    using var get = new HttpRequestMessage(
                        HttpMethod.Get, $"http://127.0.0.1:{port}/?method={action}");
                    if (!string.IsNullOrWhiteSpace(token))
                        get.Headers.TryAddWithoutValidation("Authorization", "Bearer " + token);
                    using var r = await http.SendAsync(get);
                    return r.IsSuccessStatusCode;
                }
                catch
                {
                    return false;
                }
            }
            return false;
        }

        private async Task<bool> ControlServiceAsync(string serviceName, string action)
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = _nssmPath,
                    Arguments = $"{action} {serviceName}",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    StandardOutputEncoding = System.Text.Encoding.UTF8
                };

                using var process = new Process { StartInfo = startInfo };
                process.Start();
                var output = await process.StandardOutput.ReadToEndAsync();
                await process.WaitForExitAsync();

                // Verify with sc query. NSSM returns as soon as it hands the
                // request to the SCM, so give the service time to settle or a
                // successful stop reads back as a failure.
                await Task.Delay(1500);
                var status = await GetServiceStatusAsync(serviceName);
                return action switch
                {
                    "start" => status.Status == "Running",
                    "stop" => status.Status == "Stopped",
                    "pause" => status.Status == "Paused",
                    "continue" => status.Status == "Running",
                    _ => false
                };
            }
            catch
            {
                return false;
            }
        }

        private async Task<bool> SetServiceApplicationAsync(string serviceName, string applicationPath)
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = _nssmPath,
                    Arguments = $"set {serviceName} Application {applicationPath}",
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    CreateNoWindow = true,
                    StandardOutputEncoding = System.Text.Encoding.UTF8
                };

                using var process = new Process { StartInfo = startInfo };
                process.Start();
                await process.StandardOutput.ReadToEndAsync();
                await process.WaitForExitAsync();
                return process.ExitCode == 0;
            }
            catch
            {
                return false;
            }
        }

        public void Dispose() { }
    }
}