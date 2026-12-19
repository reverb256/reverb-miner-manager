using System;
using System.Collections.Generic;
using System.Text.Json.Serialization;

namespace ReverbMinerManager.Models
{
    // Normalized miner API response
    public class MinerData
    {
        [JsonPropertyName("pool")]
        public PoolInfo Pool { get; set; } = new();

        [JsonPropertyName("shares")]
        public SharesInfo Shares { get; set; } = new();

        [JsonPropertyName("hashrate")]
        public HashrateInfo Hashrate { get; set; } = new();

        [JsonPropertyName("gpu_efficiency")]
        public Dictionary<string, double> GpuEfficiency { get; set; } = new();

        [JsonPropertyName("gpu_devices")]
        public List<GpuDeviceInfo> GpuDevices { get; set; } = new();

        /// <summary>Which miner answered: peakminer, srbminer or xmrig.</summary>
        public string Software { get; set; } = string.Empty;

        /// <summary>Miner build reported by its own API.</summary>
        public string Version { get; set; } = string.Empty;

        /// <summary>Total board power for the miner, when it reports one.</summary>
        public double PowerW { get; set; }

        /// <summary>Accepted-share ratio as a percentage (0-100).</summary>
        public double EfficiencyPct { get; set; }

        /// <summary>Mining algorithm as the miner names it (peakminer: "pearl").</summary>
        public string Algo { get; set; } = string.Empty;

        /// <summary>Miner uptime in seconds, straight from its API.</summary>
        public int UptimeSeconds { get; set; }

        /// <summary>Efficiency the miner itself computes: hashrate per watt.</summary>
        public double HashratePerWatt { get; set; }

        /// <summary>Developer fee the miner keeps, as a percentage.</summary>
        public double DevFeePercent { get; set; }

        /// <summary>Effort for the current share round, as a percentage of expected work.</summary>
        public double EffortPct { get; set; }

        /// <summary>The miner's own estimate of seconds until the next share.</summary>
        public double EtaShareSecs { get; set; }

        /// <summary>Timestamp of the last share, when the miner reports one.</summary>
        public string LastShareAt { get; set; } = string.Empty;

        /// <summary>Full user string as the pool knows it, wallet and worker together.</summary>
        public string PoolUser { get; set; } = string.Empty;

        /// <summary>
        /// One row per card/device actually mining. peakminer reports a full
        /// per-GPU array and SRBMiner reports per-device entries; this is what
        /// makes "each GPU listed" possible instead of a single aggregate.
        /// </summary>
        public List<GpuCardInfo> Cards { get; set; } = new();
    }

    /// <summary>Per-device mining row.</summary>
    public class GpuCardInfo
    {
        public int Id { get; set; }
        public string Name { get; set; } = string.Empty;
        public double Hashrate { get; set; }
        public double TempC { get; set; }
        public double FanPct { get; set; }
        public double UtilPct { get; set; }
        public double PowerW { get; set; }
        public double CoreClockMHz { get; set; }
        public double MemClockMHz { get; set; }
        public int Accepted { get; set; }
        public int Rejected { get; set; }

        /// <summary>Per-card hashrate per watt, when the miner reports it.</summary>
        public double HashratePerWatt { get; set; }

        /// <summary>PCIe address, so two identical cards can be told apart.</summary>
        public string PciBusId { get; set; } = string.Empty;

        /// <summary>Card state the miner reports (peakminer: null when fine).</summary>
        public string Status { get; set; } = string.Empty;
    }

    public class PoolInfo
    {
        [JsonPropertyName("pool")]
        public string Pool { get; set; } = string.Empty;

        [JsonPropertyName("wallet")]
        public string Wallet { get; set; } = string.Empty;

        [JsonPropertyName("time_connected")]
        public string TimeConnected { get; set; } = string.Empty;

        [JsonPropertyName("uptime")]
        public int Uptime { get; set; }

        [JsonPropertyName("difficulty")]
        public double Difficulty { get; set; }

        [JsonPropertyName("last_job_received")]
        public int LastJobReceived { get; set; }

        [JsonPropertyName("latency")]
        public int Latency { get; set; }

        /// <summary>Worker name when the pool reports one separately.</summary>
        public string Worker { get; set; } = string.Empty;

        /// <summary>Pool connection state when the miner exposes it.</summary>
        public bool Connected { get; set; }
    }

    public class SharesInfo
    {
        [JsonPropertyName("total")]
        public int Total { get; set; }

        [JsonPropertyName("accepted")]
        public int Accepted { get; set; }

        [JsonPropertyName("rejected")]
        public int Rejected { get; set; }

        [JsonPropertyName("avg_find_time")]
        public int AvgFindTime { get; set; }
    }

    public class HashrateInfo
    {
        [JsonPropertyName("1min")]
        public double Min1 { get; set; }

        [JsonPropertyName("15min")]
        public double Min15 { get; set; }

        [JsonPropertyName("1hr")]
        public double Hr1 { get; set; }

        [JsonPropertyName("6hr")]
        public double Hr6 { get; set; }

        [JsonPropertyName("gpu")]
        public Dictionary<string, double> Gpu { get; set; } = new();

        [JsonPropertyName("cpu")]
        public Dictionary<string, double> Cpu { get; set; } = new();
    }

    public class GpuDeviceInfo
    {
        [JsonPropertyName("temperature")]
        public int Temperature { get; set; }

        [JsonPropertyName("fan_speed_percent")]
        public int FanSpeedPercent { get; set; }

        [JsonPropertyName("core_clock")]
        public int CoreClock { get; set; }

        [JsonPropertyName("memory_clock")]
        public int MemoryClock { get; set; }
    }

    // GPU sensor data from nvidia-smi
    public class GpuSensor
    {
        public int Index { get; set; }
        public string Name { get; set; } = string.Empty;
        public int TempC { get; set; }
        public int UtilPct { get; set; }
        public int FanPct { get; set; }
        public double? PowerDrawW { get; set; }
        public double? PowerLimitW { get; set; }
        public int ClockSmMHz { get; set; }
        public int ClockMemMHz { get; set; }
    }

    // Session info from quser
    public class SessionInfo
    {
        public string User { get; set; } = string.Empty;
        public string Session { get; set; } = string.Empty;
        public string Id { get; set; } = string.Empty;
        public string State { get; set; } = string.Empty;
        public string Idle { get; set; } = string.Empty;
        public string Logon { get; set; } = string.Empty;
    }

    // Fleet miner entry
    public class FleetMiner
    {
        public string Name { get; set; } = string.Empty;
        public string Host { get; set; } = string.Empty;
        public string Gpu { get; set; } = string.Empty;
        public string Platform { get; set; } = string.Empty;
        public int ApiPort { get; set; }
        public bool Local { get; set; }
        public MinerData GpuData { get; set; } = new();
        public bool IsRunning => GpuData?.Pool != null &&
            (GpuData.Pool.Connected || !string.IsNullOrEmpty(GpuData.Pool.TimeConnected) ||
             (GpuData.Hashrate?.Min1 ?? 0) > 0);
    }

    // Full status object
    public class MinerStatus
    {
        [JsonPropertyName("timestamp")]
        public string Timestamp { get; set; } = string.Empty;

        [JsonPropertyName("hostname")]
        public string Hostname { get; set; } = string.Empty;

        [JsonPropertyName("localServices")]
        public Dictionary<string, ServiceStatus> LocalServices { get; set; } = new();

        [JsonPropertyName("localMiners")]
        public Dictionary<string, MinerApiResult> LocalMiners { get; set; } = new();

        [JsonPropertyName("gpuSensors")]
        public List<GpuSensor> GpuSensors { get; set; } = new();

        [JsonPropertyName("session")]
        public List<SessionInfo> Session { get; set; } = new();

        [JsonPropertyName("fleet")]
        public Dictionary<string, FleetMiner> Fleet { get; set; } = new();

        [JsonPropertyName("version")]
        public string Version { get; set; } = string.Empty;
    }

    public class ServiceStatus
    {
        public bool Exists { get; set; }
        public string Status { get; set; } = string.Empty;
        public bool CanStop { get; set; }
        public bool CanPause { get; set; }
        public string StartType { get; set; } = string.Empty;
    }

    public class MinerApiResult
    {
        [JsonPropertyName("ok")]
        public bool Ok { get; set; }

        [JsonPropertyName("data")]
        public MinerData Data { get; set; } = new();

        [JsonPropertyName("raw")]
        public string Raw { get; set; } = string.Empty;

        [JsonPropertyName("error")]
        public string Error { get; set; } = string.Empty;
    }

    // Available mining software per miner type
    public class MinerSoftware
    {
        public string Key { get; set; } = string.Empty;
        public string DisplayName { get; set; } = string.Empty;
        public string BinaryPath { get; set; } = string.Empty;
        public string MinerType { get; set; } = string.Empty; // "gpu" or "cpu"
        public bool IsAvailable { get; set; } = true;
    }
}