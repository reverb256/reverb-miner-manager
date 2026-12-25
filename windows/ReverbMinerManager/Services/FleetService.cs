using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Net.Http;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    public class FleetService : IDisposable
    {
        private readonly HttpClient _httpClient;
        private readonly MinerApiService _localApi;

        // Fleet host definitions come from config.json; no host is hardcoded.
        private readonly List<FleetHostConfig> _fleetHosts = AppSettings.Current.Fleet;

        public FleetService(MinerApiService localApi)
        {
            _localApi = localApi;
            _httpClient = new HttpClient(new HttpClientHandler { UseProxy = false })
            {
                Timeout = TimeSpan.FromSeconds(5)
            };
        }

        public async Task<Dictionary<string, FleetMiner>> GetFleetSnapshotAsync()
        {
            var snapshot = new Dictionary<string, FleetMiner>();

            foreach (var host in _fleetHosts)
            {
                if (host.Local)
                {
                    var localResult = await _localApi.GetGpuMinerDataAsync();
                    snapshot[host.Name] = new FleetMiner
                    {
                        Name = host.Name,
                        Host = host.Host,
                        Gpu = host.Gpu,
                        Platform = host.Platform,
                        ApiPort = host.Port,
                        Local = true,
                        GpuData = localResult.Data
                    };
                    continue;
                }

                var result = await GetRemoteMinerDataAsync(host);
                snapshot[host.Name] = new FleetMiner
                {
                    Name = host.Name,
                    Host = host.Host,
                    Gpu = host.Gpu,
                    Platform = host.Platform,
                    ApiPort = host.Port,
                    Local = false,
                    GpuData = result.Data
                };
            }

            return snapshot;
        }

        /// <summary>
        /// Poll a remote row over its direct miner API first. On the k3s/WSL
        /// rigs the API is the only supported path; SSH is kept as a legacy
        /// fallback for rows without ApiUrl.
        /// </summary>
        private async Task<MinerApiResult> GetRemoteMinerDataAsync(FleetHostConfig host)
        {
            if (!string.IsNullOrWhiteSpace(host.ApiUrl))
            {
                try
                {
                    using var request = new HttpRequestMessage(HttpMethod.Get, host.ApiUrl);
                    // Fleet rows that ship a blank per-host token fall back to the
                    // global GPU token (peakminer wants X-API-Key; Bearer kept for xmrig).
                    var token = !string.IsNullOrWhiteSpace(host.ApiToken)
                        ? host.ApiToken
                        : AppSettings.Current.GpuApiToken;
                    if (!string.IsNullOrWhiteSpace(token))
                    {
                        request.Headers.TryAddWithoutValidation("X-API-Key", token);
                        request.Headers.TryAddWithoutValidation("Authorization", "Bearer " + token);
                    }
                    using var response = await _httpClient.SendAsync(request);
                    if (response.IsSuccessStatusCode)
                    {
                        var raw = await response.Content.ReadAsStringAsync();
                        return new MinerApiResult { Ok = true, Data = _localApi.ParseMinerJson(raw), Raw = raw };
                    }
                    if (string.IsNullOrWhiteSpace(host.SshUser))
                        return new MinerApiResult { Ok = false, Error = $"HTTP {(int)response.StatusCode}" };
                }
                catch (Exception ex)
                {
                    if (string.IsNullOrWhiteSpace(host.SshUser))
                        return new MinerApiResult { Ok = false, Error = ex.Message };
                }
            }

            var user = string.IsNullOrWhiteSpace(host.SshUser) ? Environment.UserName : host.SshUser;
            var apiPath = string.IsNullOrWhiteSpace(AppSettings.Current.GpuApiPath)
                ? "/summary" : AppSettings.Current.GpuApiPath;
            var remoteCmd = host.Platform == "Windows"
                ? $"cmd /c curl.exe -s --max-time 5 http://localhost:{host.Port}{apiPath}"
                : $"curl -s --max-time 5 http://localhost:{host.Port}{apiPath}";
            var sshCmd = $"ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no {user}@{host.Host} \"{remoteCmd}\"";
            return await ExecuteSshCommandAsync(sshCmd);
        }

        private async Task<MinerApiResult> ExecuteSshCommandAsync(string sshCmd)
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "cmd.exe",
                    Arguments = $"/c {sshCmd}",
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

                if (process.ExitCode == 0 && !string.IsNullOrWhiteSpace(output))
                {
                    // Same parser as the local card. A second, SRB-only parser
                    // here is why a peakminer host read as empty over SSH.
                    var data = _localApi.ParseMinerJson(output);
                    return new MinerApiResult { Ok = true, Data = data, Raw = output };
                }
            }
            catch { }

            return new MinerApiResult { Ok = false, Error = "SSH command failed" };
        }

        public void Dispose()
        {
            _httpClient?.Dispose();
        }
    }
}