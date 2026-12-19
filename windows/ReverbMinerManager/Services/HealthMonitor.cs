using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Health monitoring and alerting for miners.
    ///
    /// Evaluates each refresh tick and emits alert entries that the UI can
    /// surface as tray notifications or a health panel. Alerts are capped at
    /// 512 KiB in %APPDATA%\\ReverbMinerManager\\health.log so they never grow
    /// unbounded on an unattended rig.
    ///
    /// Alerts are informational only: RMM never auto-scales, auto-pauses for
    /// thermal reasons, or changes miner state without an operator action.
    /// </summary>
    public sealed class HealthMonitor : IDisposable
    {
        private readonly string _logPath;
        private readonly List<HealthAlert> _recent = new();

        public HealthMonitor(string? logDirectory = null)
        {
            var dir = logDirectory ?? AppContext.BaseDirectory;
            _logPath = Path.Combine(dir, "health.log");
        }

        /// <summary>Evaluate a miner's data and return new alerts since last tick.</summary>
        public List<HealthAlert> Evaluate(string minerName, MinerData data, ServiceStatus service, GpuVersionChecker? gpuChecker = null)
        {
            var alerts = new List<HealthAlert>();
            var now = DateTime.UtcNow;

            // Miner unreachable
            if (!data.Pool.Connected || string.IsNullOrEmpty(data.Pool.Pool))
            {
                alerts.Add(new HealthAlert
                {
                    Miner = minerName,
                    Level = "critical",
                    Message = "Miner unreachable or not connected to pool",
                    Timestamp = now
                });
            }
            else
            {
                // API auth failure pattern: 401 shows as empty data
                if (data.Software == "peakminer" && data.UptimeSeconds == 0 && data.Hashrate.Min1 == 0)
                {
                    alerts.Add(new HealthAlert
                    {
                        Miner = minerName,
                        Level = "warning",
                        Message = "Miner API returning 401 - check GpuApiToken matches miner's --api-key",
                        Timestamp = now
                    });
                }
            }

            // Service not running
            if (service.Status != "Running" && service.Status != "Paused")
            {
                alerts.Add(new HealthAlert
                {
                    Miner = minerName,
                    Level = "critical",
                    Message = $"Service status: {service.Status ?? "unknown"}",
                    Timestamp = now
                });
            }

            // High temperature
            foreach (var card in data.Cards)
            {
                if (card.TempC > 80)
                {
                    alerts.Add(new HealthAlert
                    {
                        Miner = minerName,
                        Level = "warning",
                        Message = $"GPU {card.Id} ({card.Name}) at {card.TempC:F0}°C",
                        Timestamp = now
                    });
                }
                if (card.FanPct > 85)
                {
                    alerts.Add(new HealthAlert
                    {
                        Miner = minerName,
                        Level = "warning",
                        Message = $"GPU {card.Id} ({card.Name}) fan at {card.FanPct:F0}%",
                        Timestamp = now
                    });
                }
            }

            // Zero hashrate while connected
            if (data.Pool.Connected && data.Hashrate.Min1 <= 0 && data.UptimeSeconds > 60)
            {
                alerts.Add(new HealthAlert
                {
                    Miner = minerName,
                    Level = "warning",
                    Message = "Connected to pool but reporting zero hashrate after 1+ min uptime",
                    Timestamp = now
                });
            }

            // Version incompatibility (if GPU checker provided)
            if (gpuChecker != null && !string.IsNullOrEmpty(data.Version))
            {
                var _ = gpuChecker.CheckVersionAsync(data.Version); // fire-and-forget; result handled separately
            }

            // Deduplicate: only emit alerts that changed since last tick
            var newAlerts = alerts.Where(a => !_recent.Any(r =>
                r.Miner == a.Miner && r.Message == a.Message && r.Level == a.Level)).ToList();

            // Keep recent list bounded
            _recent.AddRange(newAlerts);
            while (_recent.Count > 200) _recent.RemoveAt(0);

            // Append to log
            if (newAlerts.Count > 0)
            {
                try
                {
                    var info = new FileInfo(_logPath);
                    if (info.Exists && info.Length > 512 * 1024) info.Delete();
                    foreach (var a in newAlerts)
                        File.AppendAllText(_logPath,
                            $"{a.Timestamp:u} [{a.Level.ToUpper()}] {a.Miner}: {a.Message}{Environment.NewLine}");
                }
                catch { }
            }

            return newAlerts;
        }

        public void Dispose() { }
    }

    public class HealthAlert
    {
        public string Miner { get; set; } = string.Empty;
        public string Level { get; set; } = string.Empty; // "critical", "warning", "info"
        public string Message { get; set; } = string.Empty;
        public DateTime Timestamp { get; set; }
    }
}
