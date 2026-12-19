using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    public class NvidiaSmiService : IDisposable
    {
        private Process? _lastProcess;

        public async Task<List<GpuSensor>> GetGpuSensorsAsync()
        {
            var sensors = new List<GpuSensor>();

            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "nvidia-smi",
                    Arguments = "--query-gpu=index,name,temperature.gpu,utilization.gpu,fan.speed,power.draw,power.limit,clocks.sm,clocks.mem --format=csv,noheader,nounits",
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
                    var lines = output.Trim().Split('\n');
                    foreach (var line in lines)
                    {
                        var parts = line.Split(',', StringSplitOptions.TrimEntries);
                        if (parts.Length >= 9)
                        {
                            sensors.Add(new GpuSensor
                            {
                                Index = int.TryParse(parts[0], out var idx) ? idx : 0,
                                Name = parts[1].Trim(),
                                TempC = int.TryParse(parts[2], out var t) ? t : 0,
                                UtilPct = int.TryParse(parts[3], out var u) ? u : 0,
                                FanPct = int.TryParse(parts[4], out var f) ? f : 0,
                                PowerDrawW = double.TryParse(parts[5], out var pd) ? pd : null,
                                PowerLimitW = double.TryParse(parts[6], out var pl) ? pl : null,
                                ClockSmMHz = int.TryParse(parts[7], out var cs) ? cs : 0,
                                ClockMemMHz = int.TryParse(parts[8], out var cm) ? cm : 0
                            });
                        }
                    }
                }
            }
            catch
            {
                // Ignore errors, return empty list
            }

            return sensors;
        }

        public async Task<List<GpuProcessInfo>> GetComputeProcessesAsync()
        {
            var processes = new List<GpuProcessInfo>();

            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "nvidia-smi",
                    Arguments = "--query-compute-apps=pid,process_name,used_memory --format=csv,noheader",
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
                    var lines = output.Trim().Split('\n');
                    foreach (var line in lines)
                    {
                        var parts = line.Split(',', StringSplitOptions.TrimEntries);
                        if (parts.Length >= 3)
                        {
                            processes.Add(new GpuProcessInfo
                            {
                                Pid = int.TryParse(parts[0], out var p) ? p : 0,
                                ProcessName = parts[1].Trim(),
                                UsedMemoryMiB = parts[2].Trim()
                            });
                        }
                    }
                }
            }
            catch { }

            return processes;
        }

        public void Dispose() { }
    }

    public class GpuProcessInfo
    {
        public int Pid { get; set; }
        public string ProcessName { get; set; } = string.Empty;
        public string UsedMemoryMiB { get; set; } = string.Empty;
    }
}