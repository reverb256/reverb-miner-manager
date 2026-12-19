using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Text.Json;
using System.Threading.Tasks;
using ReverbMinerManager.Models;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Reads the local miners' stats APIs.
    ///
    /// Two contracts matter and they are not interchangeable:
    ///
    ///   peakminer   GET /summary            auth: X-API-Key: &lt;token&gt;
    ///               (a Bearer header is rejected, which is why the GPU card
    ///               used to render empty against a healthy miner)
    ///   SRBMiner    GET /?method=hashrate   auth: none by default
    ///               (POST is not implemented by the miner; the method must
    ///               be in the query string)
    ///   xmrig       GET /1/summary          auth: Authorization: Bearer
    ///
    /// Both auth headers are sent on every request: each miner ignores the one
    /// it does not use, and neither can leak onto the other's endpoint because
    /// the tokens are read per miner.
    /// </summary>
    public class MinerApiService : IDisposable
    {
        private readonly HttpClient _httpClient;
        private readonly string _gpuApiUrl;
        private readonly string _cpuApiUrl;
        private readonly string _cpuFallbackUrl;
        private readonly string _gpuToken;
        private readonly string _cpuToken;

        public MinerApiService()
        {
            var settings = AppSettings.Current;

            _gpuApiUrl = BuildUrl(settings.GpuApiPort, settings.GpuApiPath, "/summary");
            _cpuApiUrl = BuildUrl(settings.CpuApiPort, settings.CpuApiPath, "/?method=hashrate");
            // xmrig's path, tried automatically when the configured CPU path
            // does not answer. One setting therefore covers either CPU miner.
            _cpuFallbackUrl = BuildUrl(settings.CpuApiPort, "/1/summary", null);

            _gpuToken = settings.GpuApiToken ?? string.Empty;
            _cpuToken = settings.CpuApiToken ?? string.Empty;

            _httpClient = new HttpClient(new HttpClientHandler { UseProxy = false })
            {
                Timeout = TimeSpan.FromSeconds(5)
            };
        }

        /// <summary>
        /// Probes remote inference hosts (InferenceHosts) for is_processing=true
        /// on any /slots slot. Used by auto-pause when inference runs on a
        /// different machine than the miner (e.g. alpha runs llama-swap while
        /// win-a/3 mine).
        /// </summary>
        public async Task<string?> DetectRemoteInferenceAsync(CancellationToken ct = default)
        {
            var settings = AppSettings.Current;
            foreach (var hostPort in settings.InferenceHosts)
            {
                if (string.IsNullOrWhiteSpace(hostPort)) continue;
                var parts = hostPort.Split(':');
                if (parts.Length != 2 || !int.TryParse(parts[1], out var port)) continue;
                var host = parts[0];
                try
                {
                    using var resp = await _httpClient.GetAsync(
                        $"http://{host}:{port}/slots", ct).ConfigureAwait(false);
                    if (!resp.IsSuccessStatusCode) continue;
                    await using var stream = await resp.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
                    using var doc = await JsonDocument.ParseAsync(stream, default, ct).ConfigureAwait(false);
                    if (doc.RootElement.ValueKind != JsonValueKind.Array) continue;
                    foreach (var slot in doc.RootElement.EnumerateArray())
                    {
                        if (slot.ValueKind == JsonValueKind.Object &&
                            slot.TryGetProperty("is_processing", out var busy) &&
                            busy.ValueKind == JsonValueKind.True)
                            return $"llama:{host}:{port}";
                    }
                }
                catch
                {
                    // Unreachable = no activity (fail open).
                }
            }
            return null;
        }

        private static string BuildUrl(int port, string path, string? fallback)
        {
            if (string.IsNullOrWhiteSpace(path)) path = fallback ?? "/";
            if (!path.StartsWith("/")) path = "/" + path;
            return $"http://127.0.0.1:{port}{path}";
        }

        public async Task<MinerApiResult> GetGpuMinerDataAsync()
            => await GetMinerDataAsync(_gpuApiUrl, "gpu", _gpuToken);

        public async Task<MinerApiResult> GetCpuMinerDataAsync()
        {
            var primary = await GetMinerDataAsync(_cpuApiUrl, "cpu", _cpuToken);
            if (primary.Ok && primary.Data.Cards.Count > 0) return primary;
            if (primary.Ok && primary.Data.Hashrate.Min1 > 0) return primary;

            var fallback = await GetMinerDataAsync(_cpuFallbackUrl, "cpu", _cpuToken);
            if (fallback.Ok && (fallback.Data.Hashrate.Min1 > 0 || fallback.Data.Cards.Count > 0))
                return fallback;
            return primary.Ok ? primary : fallback;
        }

        private async Task<MinerApiResult> GetMinerDataAsync(string url, string minerType, string token)
        {
            try
            {
                using var request = new HttpRequestMessage(HttpMethod.Get, url);
                if (!string.IsNullOrWhiteSpace(token))
                {
                    // peakminer wants X-API-Key; xmrig wants Bearer. Send both.
                    request.Headers.TryAddWithoutValidation("X-API-Key", token);
                    request.Headers.TryAddWithoutValidation("Authorization", "Bearer " + token);
                }

                using var response = await _httpClient.SendAsync(request);
                if (!response.IsSuccessStatusCode)
                    return new MinerApiResult { Ok = false, Error = $"HTTP {(int)response.StatusCode}" };

                var rawJson = await response.Content.ReadAsStringAsync();
                var data = NormalizeMinerApi(rawJson, minerType);
                return new MinerApiResult { Ok = true, Data = data, Raw = rawJson };
            }
            catch (Exception ex)
            {
                return new MinerApiResult { Ok = false, Error = ex.Message };
            }
        }

        // ── JSON helpers: every read is optional, so one missing field can
        //    never blank an entire card again. ─────────────────────────────
        private static bool TryProp(JsonElement element, string name, out JsonElement value)
        {
            value = default;
            return element.ValueKind == JsonValueKind.Object
                   && element.TryGetProperty(name, out value)
                   && value.ValueKind != JsonValueKind.Null
                   && value.ValueKind != JsonValueKind.Undefined;
        }

        private static string Str(JsonElement e, params string[] names)
        {
            foreach (var n in names)
            {
                if (!TryProp(e, n, out var v)) continue;
                if (v.ValueKind == JsonValueKind.String) return v.GetString() ?? string.Empty;
                if (v.ValueKind == JsonValueKind.Number) return v.ToString();
            }
            return string.Empty;
        }

        private static double Dbl(JsonElement e, params string[] names)
        {
            foreach (var n in names)
            {
                if (!TryProp(e, n, out var v)) continue;
                if (v.ValueKind == JsonValueKind.Number && v.TryGetDouble(out var d)) return d;
                if (v.ValueKind == JsonValueKind.String && double.TryParse(v.GetString(), out var p)) return p;
            }
            return 0;
        }

        private static int Int(JsonElement e, params string[] names) => (int)Dbl(e, names);

        private static bool Bool(JsonElement e, params string[] names)
        {
            foreach (var n in names)
            {
                if (!TryProp(e, n, out var v)) continue;
                if (v.ValueKind == JsonValueKind.True) return true;
                if (v.ValueKind == JsonValueKind.False) return false;
            }
            return false;
        }

        private MinerData NormalizeMinerApi(string rawJson, string minerType)
        {
            var data = new MinerData();
            try
            {
                using var doc = JsonDocument.Parse(rawJson);
                var root = doc.RootElement;

                // ── peakminer 2.x ────────────────────────────────────────
                if (TryProp(root, "hashrate", out _) && TryProp(root, "pool", out var poolEl))
                {
                    data.Software = "peakminer";
                    data.Version = Str(root, "version");

                    var avg = Dbl(root, "hashrate");
                    var accepted = Int(root, "accepted_shares");
                    var invalid = Int(root, "invalid_shares");

                    data.Hashrate = new HashrateInfo
                    {
                        Min1 = avg,
                        Min15 = avg,
                        Hr1 = avg,
                        Hr6 = avg,
                        Gpu = new Dictionary<string, double> { ["total"] = avg }
                    };
                    data.Shares = new SharesInfo
                    {
                        Accepted = accepted,
                        Rejected = invalid,
                        Total = accepted + invalid
                    };
                    data.PowerW = Dbl(root, "power_w");
                    data.EfficiencyPct = Dbl(root, "efficiency_pct");
                    if (data.EfficiencyPct <= 0 && accepted + invalid > 0)
                        data.EfficiencyPct = 100.0 * accepted / (accepted + invalid);

                    // Everything else peakminer publishes. These are real
                    // numbers off the miner, not derived ones: effort, share
                    // ETA and hashrate-per-watt are its own arithmetic.
                    data.Algo = Str(root, "algo");
                    data.UptimeSeconds = Int(root, "uptime");
                    data.HashratePerWatt = Dbl(root, "hashrate_per_watt");
                    data.DevFeePercent = Dbl(root, "dev_fee_percent");
                    data.EffortPct = Dbl(root, "effort_pct");
                    data.EtaShareSecs = Dbl(root, "eta_share_secs");
                    data.LastShareAt = Str(root, "last_share_at");

                    data.PoolUser = Str(poolEl, "user");
                    data.Pool = new PoolInfo
                    {
                        Pool = Str(poolEl, "url"),
                        Wallet = Str(poolEl, "wallet", "user"),
                        Worker = Str(poolEl, "worker"),
                        TimeConnected = Str(poolEl, "connected_at"),
                        Uptime = Int(poolEl, "uptime"),
                        Difficulty = Dbl(poolEl, "difficulty"),
                        Latency = Int(poolEl, "ping_ms", "latency"),
                        Connected = Bool(poolEl, "connected")
                    };

                    if (TryProp(root, "gpus", out var gpus) && gpus.ValueKind == JsonValueKind.Array)
                    {
                        foreach (var g in gpus.EnumerateArray())
                        {
                            data.Cards.Add(new GpuCardInfo
                            {
                                Id = Int(g, "id"),
                                Name = Str(g, "name", "model"),
                                Hashrate = Dbl(g, "hashrate"),
                                TempC = Dbl(g, "temperature_c", "temperature"),
                                FanPct = Dbl(g, "fan_pct", "fan"),
                                UtilPct = Dbl(g, "utilization_pct", "utilization"),
                                PowerW = Dbl(g, "power_w"),
                                CoreClockMHz = Dbl(g, "core_clock_mhz"),
                                MemClockMHz = Dbl(g, "mem_clock_mhz"),
                                Accepted = Int(g, "accepted_shares"),
                                Rejected = Int(g, "invalid_shares"),
                                HashratePerWatt = Dbl(g, "hashrate_per_watt"),
                                PciBusId = Str(g, "pci_bus_id"),
                                Status = Str(g, "status")
                            });
                        }
                    }
                    return data;
                }

                // ── SRBMiner-Multi (CPU or GPU) ──────────────────────────
                if (TryProp(root, "algorithms", out var algorithms) && algorithms.ValueKind == JsonValueKind.Array)
                {
                    data.Software = "srbminer";
                    data.Version = Str(root, "miner_version");

                    JsonElement algo = default;
                    var haveAlgo = false;
                    foreach (var a in algorithms.EnumerateArray()) { algo = a; haveAlgo = true; break; }

                    if (haveAlgo)
                    {
                        string algoName = default!;
                        algoName = Str(algo, "name");

                        if (TryProp(algo, "pool", out var p))
                        {
                            data.Pool = new PoolInfo
                            {
                                Pool = Str(p, "pool"),
                                Wallet = Str(p, "wallet", "user"),
                                TimeConnected = Str(p, "time_connected"),
                                Uptime = Int(p, "uptime"),
                                Difficulty = Dbl(p, "difficulty"),
                                Latency = Int(p, "latency"),
                                Connected = Int(p, "uptime") > 0
                            };
                        }

                        if (TryProp(algo, "shares", out var sh))
                        {
                            var acc = Int(sh, "accepted");
                            var rej = Int(sh, "rejected");
                            var tot = Int(sh, "total");
                            if (tot < acc + rej) tot = acc + rej;
                            data.Shares = new SharesInfo { Accepted = acc, Rejected = rej, Total = tot, AvgFindTime = Int(sh, "avg_find_time") };
                            data.EfficiencyPct = tot > 0 ? 100.0 * acc / tot : 0;
                        }

                        if (TryProp(algo, "hashrate", out var hr))
                        {
                            double total = Dbl(hr, "1min");
                            if (total <= 0 && TryProp(hr, "gpu", out var ghr)) total = Dbl(ghr, "total");
                            if (total <= 0 && TryProp(hr, "cpu", out var chr)) total = Dbl(chr, "total");

                            data.Hashrate = new HashrateInfo
                            {
                                Min1 = total,
                                Min15 = Dbl(hr, "15min"),
                                Hr1 = Dbl(hr, "1hr"),
                                Hr6 = Dbl(hr, "6hr")
                            };
                            if (string.Equals(algoName, "randomx", StringComparison.OrdinalIgnoreCase))
                                data.Hashrate.Cpu = new Dictionary<string, double> { ["total"] = total };
                            else
                                data.Hashrate.Gpu = new Dictionary<string, double> { ["total"] = total };
                        }

                        data.PowerW = Dbl(algo, "cpu_power");
                    }

                    // Per-device rows. SRBMiner reports whatever it is using:
                    // gpu_devices for cards, cpu_devices for a CPU rig.
                    AddSrbDevices(data, root, "gpu_devices");
                    AddSrbDevices(data, root, "cpu_devices");
                    return data;
                }

                // ── xmrig ───────────────────────────────────────────────
                if (TryProp(root, "connection", out var conn) && TryProp(root, "results", out var results))
                {
                    data.Software = "xmrig";
                    var uptime = Int(conn, "uptime");
                    data.Pool = new PoolInfo
                    {
                        Pool = Str(conn, "pool"),
                        Wallet = Str(conn, "wallet", "user"),
                        TimeConnected = DateTime.UtcNow.AddSeconds(-uptime).ToString("o"),
                        Uptime = uptime,
                        Difficulty = Dbl(conn, "diff"),
                        Latency = Int(conn, "ping"),
                        Connected = uptime > 0
                    };

                    var good = Int(results, "shares_good");
                    var tot = Int(results, "shares_total");
                    data.Shares = new SharesInfo
                    {
                        Accepted = good,
                        Rejected = Math.Max(0, tot - good),
                        Total = tot,
                        AvgFindTime = Int(results, "avg_time")
                    };
                    data.EfficiencyPct = tot > 0 ? 100.0 * good / tot : 0;

                    if (TryProp(root, "hashrate", out var hr) && TryProp(hr, "total", out var totals)
                        && totals.ValueKind == JsonValueKind.Array)
                    {
                        double first = 0;
                        var i = 0;
                        foreach (var t in totals.EnumerateArray())
                        {
                            if (i == 0 && t.TryGetDouble(out var d0)) first = d0;
                            i++;
                        }
                        // xmrig reports kH/s.
                        var hs = first * 1000.0;
                        data.Hashrate = new HashrateInfo { Min1 = hs, Min15 = hs, Hr1 = hs, Hr6 = hs };
                        data.Hashrate.Cpu = new Dictionary<string, double> { ["total"] = hs };
                    }

                    if (TryProp(root, "cpu", out var cpu))
                    {
                        var brand = Str(cpu, "brand");
                        data.Cards.Add(new GpuCardInfo
                        {
                            Id = 0,
                            Name = string.IsNullOrWhiteSpace(brand) ? "CPU" : brand,
                            Hashrate = data.Hashrate.Min1,
                            TempC = Dbl(cpu, "temp"),
                            PowerW = Dbl(cpu, "power")
                        });
                    }
                    return data;
                }

                // Unknown but valid JSON: report it as a reachable miner with
                // no normalised fields rather than pretending it is empty.
                data.Software = "unknown";
            }
            catch
            {
                // A malformed body must not take the UI down.
            }
            return data;
        }

        /// <summary>
        /// Normalise any supported miner's payload. Public so the fleet poller
        /// parses remote hosts with exactly the same code as the local card —
        /// two parsers is how a remote rig ends up blank while its own card is
        /// fine, which is the bug this replaced.
        /// </summary>
        public MinerData ParseMinerJson(string rawJson, string minerType = "gpu")
            => NormalizeMinerApi(rawJson, minerType);

        private static void AddSrbDevices(MinerData data, JsonElement root, string property)
        {
            if (!TryProp(root, property, out var devices) || devices.ValueKind != JsonValueKind.Array) return;
            foreach (var d in devices.EnumerateArray())
            {
                var name = Str(d, "name", "model", "device");
                data.Cards.Add(new GpuCardInfo
                {
                    Id = Int(d, "id"),
                    Name = string.IsNullOrWhiteSpace(name) ? property : name,
                    Hashrate = Dbl(d, "hashrate"),
                    TempC = Dbl(d, "temperature", "temp"),
                    FanPct = Dbl(d, "fan_speed_percent", "fan_speed", "fan"),
                    UtilPct = Dbl(d, "utilization", "busy"),
                    PowerW = Dbl(d, "power", "package_power", "power_w"),
                    CoreClockMHz = Dbl(d, "core_clock", "core_clock_mhz"),
                    MemClockMHz = Dbl(d, "memory_clock", "mem_clock_mhz"),
                    Accepted = Int(d, "accepted_shares", "shares_accepted"),
                    Rejected = Int(d, "rejected_shares", "shares_rejected")
                });
            }
        }

        public void Dispose() => _httpClient?.Dispose();
    }
}
