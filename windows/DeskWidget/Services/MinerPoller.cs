using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Media;

namespace DeskWidget.Services
{
    /// <summary>One rendered miner row. Brush properties are precomputed for XAML.</summary>
    public sealed class MinerRow
    {
        public string Label { get; set; } = "";
        public string State { get; set; } = "?";
        public Brush StateBrush { get; set; } = Brushes.Gray;
        public string Hashrate { get; set; } = "";
        public string Power { get; set; } = "";
        public string Temp { get; set; } = "";
    }

    /// <summary>
    /// Polls every configured miner's summary API over HTTP. Each host degrades
    /// on its own: an unreachable miner renders an Offline row, never an
    /// exception that blanks the whole poll.
    /// </summary>
    public sealed class MinerPoller : IDisposable
    {
        private readonly HttpClient _http;
        private static readonly Brush Online = new SolidColorBrush(Color.FromRgb(0x45, 0xD6, 0x9A));
        private static readonly Brush Idle = new SolidColorBrush(Color.FromRgb(0xF4, 0xBE, 0x5B));
        private static readonly Brush Offline = new SolidColorBrush(Color.FromRgb(0xFF, 0x7A, 0x7A));

        public MinerPoller()
        {
            _http = new HttpClient(new HttpClientHandler { UseProxy = false })
            { Timeout = TimeSpan.FromSeconds(4) };
        }

        public async Task<List<MinerRow>> PollAsync(IReadOnlyList<FleetHost> fleet, string apiPath,
            CancellationToken ct)
        {
            var rows = new List<MinerRow>(fleet.Count);
            foreach (var host in fleet)
            {
                var row = new MinerRow { Label = DisplayLabel(host), State = "offline", StateBrush = Offline };
                try
                {
                    var url = !string.IsNullOrWhiteSpace(host.ApiUrl)
                        ? host.ApiUrl.TrimEnd('/') + apiPath
                        : $"http://{(string.IsNullOrWhiteSpace(host.Host) ? "127.0.0.1" : host.Host)}:{host.Port}{apiPath}";
                    using var request = new HttpRequestMessage(HttpMethod.Get, url);
                    if (!string.IsNullOrWhiteSpace(host.ApiToken))
                        request.Headers.Add("X-API-Key", host.ApiToken);
                    using var resp = await _http.SendAsync(request, ct).ConfigureAwait(false);
                    if (!resp.IsSuccessStatusCode)
                    {
                        row.State = "offline"; row.StateBrush = Offline;
                        rows.Add(row); continue;
                    }
                    var json = await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                    ApplySummary(row, json);
                }
                catch { row.State = "offline"; row.StateBrush = Offline; }
                rows.Add(row);
            }
            return rows;
        }

        private static string DisplayLabel(FleetHost h)
        {
            if (!string.IsNullOrWhiteSpace(h.Gpu)) return h.Gpu;
            return string.IsNullOrWhiteSpace(h.Name) ? "miner" : h.Name;
        }

        private static void ApplySummary(MinerRow row, string json)
        {
            try
            {
                using var doc = JsonDocument.Parse(json);
                var root = doc.RootElement;

                // peakminer reports hashrate as an object {1min,15min,1hr,...};
                // prefer the freshest non-zero average. Some miners report a bare number.
                double hash = 0; bool anyHash = false;
                if (root.TryGetProperty("hashrate", out var h))
                {
                    if (h.ValueKind == JsonValueKind.Object)
                    {
                        foreach (var key in new[] { "1min", "15min", "1hr" })
                        {
                            if (h.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.Number
                                && v.GetDouble() > 0)
                            { hash = v.GetDouble(); anyHash = true; break; }
                        }
                    }
                    else if (h.ValueKind == JsonValueKind.Number && h.GetDouble() > 0)
                    { hash = h.GetDouble(); anyHash = true; }
                }

                double power = 0; bool anyPower = false;
                if (root.TryGetProperty("power_w", out var p) && p.ValueKind == JsonValueKind.Number
                    && p.GetDouble() > 0)
                { power = p.GetDouble(); anyPower = true; }

                double maxTemp = 0; bool anyTemp = false;
                if (root.TryGetProperty("gpu_devices", out var devs) && devs.ValueKind == JsonValueKind.Array)
                {
                    foreach (var d in devs.EnumerateArray())
                        if (d.TryGetProperty("temperature", out var t) && t.ValueKind == JsonValueKind.Number)
                        { maxTemp = Math.Max(maxTemp, t.GetDouble()); anyTemp = true; }
                }

                row.Hashrate = anyHash ? FormatHash(hash) : "—";
                row.Power = anyPower ? $"{power:F0} W" : "—";
                row.Temp = anyTemp ? $"{maxTemp:F0}°C" : "—";
                row.State = anyHash ? "online" : "idle";
                row.StateBrush = anyHash ? Online : Idle;
            }
            catch
            {
                row.State = "offline"; row.StateBrush = Offline;
                row.Hashrate = "—"; row.Power = "—"; row.Temp = "—";
            }
        }

        private static string FormatHash(double h)
        {
            if (h <= 0) return "—";
            if (h >= 1e9) return $"{h / 1e9:F2} GH/s";
            if (h >= 1e6) return $"{h / 1e6:F2} MH/s";
            if (h >= 1e3) return $"{h / 1e3:F1} kH/s";
            return $"{h:F0} H/s";
        }

        public void Dispose() => _http.Dispose();
    }
}
