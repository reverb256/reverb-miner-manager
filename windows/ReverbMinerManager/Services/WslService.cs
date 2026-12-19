using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Controls systemd services inside a WSL2 distro from Windows.
    ///
    /// Some rigs run the GPU miner under WSL2 systemd. RMM's NSSM path cannot
    /// touch it, so this service wraps `wsl -d <distro> -u root -- systemctl
    /// ...` to start/stop/restart a WSL miner exactly like an NSSM one.
    ///
    /// Every method is safe to call when WSL is absent: it returns a failure
    /// result rather than throwing, so the UI never dies on a non-WSL rig.
    /// </summary>
    public sealed class WslService : IDisposable
    {
        public string Distro { get; }
        public string ServiceName { get; }
        public string WslExe { get; } = "wsl.exe";

        public WslService(string distro = "archlinux", string serviceName = "gpu-miner.service")
        {
            Distro = distro;
            ServiceName = serviceName;
        }

        /// <summary>True when `wsl.exe` exists and the distro is listed.</summary>
        public async Task<bool> IsAvailableAsync()
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = WslExe,
                    Arguments = $"--list --verbose",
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
                return process.ExitCode == 0 && output.Contains(Distro);
            }
            catch
            {
                return false;
            }
        }

        /// <summary>True when the distro's systemctl reports the service active.</summary>
        public async Task<bool> IsActiveAsync()
        {
            return await RunSystemctlAsync($"is-active {ServiceName}") == "active";
        }

        /// <summary>Start the WSL systemd service.</summary>
        public async Task<bool> StartAsync()
        {
            if (!await IsAvailableAsync()) return false;
            var result = await RunSystemctlAsync($"start {ServiceName}");
            return result.StartsWith("active") || string.IsNullOrWhiteSpace(result);
        }

        /// <summary>Stop the WSL systemd service.</summary>
        public async Task<bool> StopAsync()
        {
            if (!await IsAvailableAsync()) return false;
            var result = await RunSystemctlAsync($"stop {ServiceName}");
            return true; // stop is best-effort; is-active is the source of truth
        }

        /// <summary>Restart the WSL systemd service.</summary>
        public async Task<bool> RestartAsync()
        {
            if (!await IsAvailableAsync()) return false;
            var result = await RunSystemctlAsync($"restart {ServiceName}");
            return result.StartsWith("active") || string.IsNullOrWhiteSpace(result);
        }

        /// <summary>Get the service status text from systemctl.</summary>
        public async Task<string> StatusAsync()
        {
            if (!await IsAvailableAsync()) return "WSL unavailable";
            return await RunSystemctlAsync($"status {ServiceName} --no-pager --lines=5");
        }

        private async Task<string> RunSystemctlAsync(string args)
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = WslExe,
                    Arguments = $"-d {Distro} -u root -- systemctl {args}",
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
                return output.Trim();
            }
            catch (Exception ex)
            {
                return "ERROR: " + ex.Message;
            }
        }

        public void Dispose() { }
    }
}
