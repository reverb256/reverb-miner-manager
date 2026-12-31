using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Media;

namespace DeskWidget.Services
{
    /// <summary>One rendered miner row. Brushes and display strings are precomputed for XAML.</summary>
    public sealed class MinerRow
    {
        public string Label { get; set; } = "";
        public string HostLabel { get; set; } = "";
        public string State { get; set; } = "offline";
        public string StateText { get; set; } = "inactive";
        public string DetailText { get; set; } = "unreachable";
        public string ShareText { get; set; } = "—";
        public Brush StateBrush { get; set; } = Brushes.Gray;
        public Brush LabelBrush { get; set; } = Brushes.White;
        public Brush HashrateBrush { get; set; } = Brushes.White;
        public Brush DetailBrush { get; set; } = Brushes.Gray;
        public Brush RowBackground { get; set; } = Brushes.Transparent;
        public Brush RowBorderBrush { get; set; } = Brushes.Transparent;
        public string Hashrate { get; set; } = "—";
        public string Power { get; set; } = "—";
        public string Temp { get; set; } = "—";
        public double HashrateValue { get; set; }
        public double PowerValue { get; set; }
        public double TempValue { get; set; }
    }

    /// <summary>
    /// Polls every configured miner's summary API over HTTP. Each host degrades
    /// on its own: an unreachable miner renders an inactive row, never an
    /// exception that blanks the whole poll.
    /// </summary>
    public sealed class MinerPoller : IDisposable
    {
        private const double TempAlarmC = 80.0;
        private readonly HttpClient _http;

        // Same tones as the Omarchy GPU fleet desktop card: accent = active,
        // muted = idle, urgent = down/hot.
        private static readonly Brush Accent = Frozen(Color.FromRgb(0x7C, 0x9C, 0xFF));
        private static readonly Brush Muted = Frozen(Color.FromRgb(0x6E, 0x78, 0x8C));
        private static readonly Brush Urgent = Frozen(Color.FromRgb(0xFF, 0x7A, 0x7A));
        private static readonly Brush Primary = Frozen(Color.FromRgb(0xF4, 0xF6, 0xFB));
        private static readonly Brush Secondary = Frozen(Color.FromRgb(0xA3, 0xAD, 0xBE));
        private static readonly Brush RowLive = Frozen(Color.FromArgb(0x0B, 0xF4, 0xF6, 0xFB));
        private static readonly Brush RowIdle = Frozen(Color.FromArgb(0x06, 0xF4, 0xF6, 0xFB));
        private static readonly Brush RowUrgentBorder = Frozen(Color.FromArgb(0x40, 0xFF, 0x7A, 0x7A));

        private static Brush Frozen(Color color)
        {
            var brush = new SolidColorBrush(color);
            brush.Freeze();
            return brush;
        }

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
                var row = NewRow(host);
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
                        ApplyOffline(row);
                        rows.Add(row);
                        continue;
                    }
                    var json = await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                    ApplySummary(row, json);
                }
                catch { ApplyOffline(row); }
                rows.Add(row);
            }
            return rows;
        }

        private static MinerRow NewRow(FleetHost host)
        {
            var row = new MinerRow
            {
                Label = DisplayLabel(host),
                HostLabel = DisplayHost(host),
            };
            ApplyOffline(row);
            return row;
        }

        private static string DisplayLabel(FleetHost host)
        {
            if (!string.IsNullOrWhiteSpace(host.Gpu)) return host.Gpu;
            return string.IsNullOrWhiteSpace(host.Name) ? "miner" : host.Name;
        }

        private static string DisplayHost(FleetHost host)
        {
            if (!string.IsNullOrWhiteSpace(host.Name)
                && !string.Equals(host.Name, host.Gpu, StringComparison.OrdinalIgnoreCase))
                return host.Name;
            if (!string.IsNullOrWhiteSpace(host.Host)) return host.Host;
            return host.Local ? "local" : "";
        }

        private static void ApplyOffline(MinerRow row)
        {
            row.State = "offline";
            row.StateText = "inactive";
            row.DetailText = "unreachable";
            row.ShareText = "—";
            row.Hashrate = "—";
            row.Power = "—";
            row.Temp = "—";
            row.HashrateValue = 0;
            row.PowerValue = 0;
            row.TempValue = 0;
            row.StateBrush = Urgent;
            row.LabelBrush = Muted;
            row.HashrateBrush = Muted;
            row.DetailBrush = Muted;
            row.RowBackground = RowIdle;
            row.RowBorderBrush = RowUrgentBorder;
        }

        private static bool TryReadTemp(JsonElement item, out double temp)
        {
            temp = 0;
            if (item.ValueKind != JsonValueKind.Object) return false;
            foreach (var key in new[] { "temperature_c", "temperature" })
            {
                if (item.TryGetProperty(key, out var value)
                    && value.ValueKind == JsonValueKind.Number)
                {
                    temp = value.GetDouble();
                    return true;
                }
            }
            return false;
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
                foreach (var arrayName in new[] { "gpus", "gpu_devices" })
                {
                    if (!root.TryGetProperty(arrayName, out var devs)
                        || devs.ValueKind != JsonValueKind.Array) continue;
                    foreach (var d in devs.EnumerateArray())
                        if (TryReadTemp(d, out var t))
                        { maxTemp = Math.Max(maxTemp, t); anyTemp = true; }
                    if (anyTemp) break;
                }

                row.HashrateValue = anyHash ? hash : 0;
                row.PowerValue = anyPower ? power : 0;
                row.TempValue = anyTemp ? maxTemp : 0;
                row.Hashrate = anyHash ? FormatHashrate(hash) : "—";
                row.Power = anyPower ? $"{power:F0}W" : "—";
                row.Temp = anyTemp ? $"{maxTemp:F0}°C" : "—";

                bool hot = anyTemp && maxTemp >= TempAlarmC;
                if (anyHash)
                {
                    row.State = "online";
                    row.StateText = "active";
                }
                else
                {
                    row.State = "idle";
                    row.StateText = "idle";
                }
                row.StateBrush = anyHash ? Accent : Muted;
                row.LabelBrush = anyHash ? Primary : Muted;
                row.HashrateBrush = anyHash ? Primary : Muted;
                row.DetailBrush = hot ? Urgent : Secondary;
                row.RowBackground = anyHash ? RowLive : RowIdle;
                row.RowBorderBrush = hot ? RowUrgentBorder : Brushes.Transparent;

                var parts = new List<string>();
                if (anyHash)
                {
                    if (anyTemp) parts.Add($"{maxTemp:F0}°C");
                    if (anyPower) parts.Add($"{power:F0}W");
                    if (parts.Count == 0) parts.Add("mining");
                }
                else
                {
                    parts.Add("0 H/s");
                    if (anyTemp) parts.Add($"{maxTemp:F0}°C");
                    if (anyPower) parts.Add($"{power:F0}W");
                }
                row.DetailText = string.Join(" · ", parts);
            }
            catch
            {
                ApplyOffline(row);
            }
        }

        private static string FormatHashrate(double value)
        {
            if (double.IsNaN(value) || double.IsInfinity(value) || value <= 0) return "—";
            string[] units = { "H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s" };
            int tier = 0;
            double rate = value;
            while (rate >= 1000 && tier < units.Length - 1)
            {
                rate /= 1000;
                tier++;
            }
            string fmt = rate < 10 ? "F2" : (rate < 100 ? "F1" : "F0");
            return rate.ToString(fmt, System.Globalization.CultureInfo.InvariantCulture) + " " + units[tier];
        }

        public void Dispose() => _http.Dispose();
    }
}
