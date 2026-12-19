using System;
using System.Globalization;
using System.Net.Http;
using System.Text.Json;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Estimated earnings for a mining card.
    ///
    /// WHY THIS EXISTS: the Omarchy panel shows a $/day estimate per card, and
    /// the Windows controllers showed only a hashrate — so the two views of the
    /// same fleet disagreed. This gives the app the same number from the same
    /// two public sources the panel uses, so both surfaces can be compared.
    ///
    /// The maths is deliberately the panel's, not a second implementation:
    ///
    ///     coins/day = rateCoinsPerHsDay * hashrate
    ///     fiat/day  = coins/day * price
    ///
    /// Kryptex's pool rate is quoted per Hs/day, so a hashrate in H/s is used
    /// unchanged. PRL hashrate arrives in H/s (as the miner reports it); xmrig
    /// reports kH/s, so the caller scales it before calling in.
    /// </summary>
    public sealed class RevenueService : IDisposable
    {
        private readonly HttpClient _http;

        // Mirrors the panel's revenueIntervalSec: a rate is a slow-moving fact
        // and rate-limiting yourself out of a public API is the failure mode.
        private static readonly TimeSpan CacheFor = TimeSpan.FromMinutes(10);

        private readonly object _gate = new();
        private double _cachedPrlPrice;
        private double _cachedPrlRate;
        private DateTime _prlFetchedAt = DateTime.MinValue;
        private double _cachedXmrPrice;
        private double _cachedXmrRate;
        private DateTime _xmrFetchedAt = DateTime.MinValue;

        public string LastError { get; private set; } = string.Empty;

        public RevenueService()
        {
            _http = new HttpClient
            {
                Timeout = TimeSpan.FromSeconds(10)
            };
            _http.DefaultRequestHeaders.TryAddWithoutValidation(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ReverbMinerManager/1.0");
        }

        /// <summary>Fiat per day for a PRL hashrate in H/s. 0 when no rate yet.</summary>
        public double PrlPerDay(double hashrateHs)
        {
            lock (_gate)
            {
                if (_cachedPrlRate <= 0 || _cachedPrlPrice <= 0) return 0;
                return _cachedPrlRate * hashrateHs * _cachedPrlPrice;
            }
        }

        /// <summary>PRL coins per day for a hashrate in H/s.</summary>
        public double PrlCoinsPerDay(double hashrateHs)
        {
            lock (_gate)
            {
                if (_cachedPrlRate <= 0) return 0;
                return _cachedPrlRate * hashrateHs;
            }
        }

        /// <summary>True once a PRL rate and price are both known.</summary>
        public bool PrlReady { get { lock (_gate) { return _cachedPrlRate > 0 && _cachedPrlPrice > 0; } } }
        public double PrlPrice { get { lock (_gate) { return _cachedPrlPrice; } } }

        /// <summary>Fiat per day for an XMR hashrate in H/s. 0 when no rate yet.</summary>
        public double XmrPerDay(double hashrateHs)
        {
            lock (_gate)
            {
                if (_cachedXmrRate <= 0 || _cachedXmrPrice <= 0) return 0;
                return _cachedXmrRate * hashrateHs * _cachedXmrPrice;
            }
        }

        public bool XmrReady { get { lock (_gate) { return _cachedXmrRate > 0 && _cachedXmrPrice > 0; } } }
        public double XmrPrice { get { lock (_gate) { return _cachedXmrPrice; } } }

        /// <summary>
        /// Refresh both rates when the cache is older than ten minutes. Never
        /// throws: a dead pool API must leave the last good rate in place, not
        /// blank the estimate, and must not stop the miner UI from refreshing.
        /// </summary>
        public async Task RefreshAsync(bool force = false)
        {
            var now = DateTime.UtcNow;
            bool needPrl, needXmr;
            lock (_gate)
            {
                needPrl = force || (now - _prlFetchedAt) > CacheFor;
                needXmr = force || (now - _xmrFetchedAt) > CacheFor;
            }

            if (needPrl)
            {
                var (price, rate) = await FetchAsync("PRL");
                if (price > 0 && rate > 0)
                {
                    lock (_gate)
                    {
                        _cachedPrlPrice = price;
                        _cachedPrlRate = rate;
                        _prlFetchedAt = now;
                        LastError = string.Empty;
                    }
                }
                else
                {
                    LastError = "PRL rate unavailable";
                }
            }

            if (needXmr)
            {
                var (price, rate) = await FetchAsync("XMR");
                if (price > 0 && rate > 0)
                {
                    lock (_gate)
                    {
                        _cachedXmrPrice = price;
                        _cachedXmrRate = rate;
                        _xmrFetchedAt = now;
                    }
                }
            }
        }

        /// <summary>
        /// Pull the price and the coins-per-Hs-per-day rate for one coin.
        ///
        /// The two numbers come from two DIFFERENT endpoints — this is the
        /// contract, verified against the pool 2026-11-30:
        ///
        ///   GET /api/v1/rates              -> { fiat: {...}, crypto: { PRL: 1.65 } }
        ///                                     a PRICE feed only. It carries no rate,
        ///                                     so a rate must never be read from it.
        ///   GET /api/v2/daily-revenue/PRL?hashrate=N
        ///                                  -> [ { coin: "PRL", coins: X }, ... ]
        ///                                     coins/day paid FOR THAT HASHRATE.
        ///
        /// The rate is probed at a fixed 1 TH/s and normalised to per-H/s, so it
        /// is independent of the machine asking and any hashrate scales it
        /// linearly (the pool pays per share).
        /// </summary>
        private async Task<(double price, double rate)> FetchAsync(string coin)
        {
            double price = 0, rate = 0;
            try
            {
                price = await PoolPriceAsync(coin);
            }
            catch
            {
                try { price = await CoinGeckoPriceAsync(coin); } catch { price = 0; }
            }
            if (price <= 0) return (0, 0);

            try
            {
                rate = await PoolRateAsync(coin);
            }
            catch
            {
                rate = 0;
            }
            return (price, rate);
        }

        /// <summary>USD price from the pool's rates feed (crypto map).</summary>
        private async Task<double> PoolPriceAsync(string coin)
        {
            using var doc = JsonDocument.Parse(
                await _http.GetStringAsync("https://pool.kryptex.com/api/v1/rates"));
            if (!doc.RootElement.TryGetProperty("crypto", out var crypto)) return 0;
            return ReadDouble(crypto, coin);
        }

        /// <summary>USD price from CoinGecko, used when the pool feed is down.</summary>
        private async Task<double> CoinGeckoPriceAsync(string coin)
        {
            var id = coin == "PRL" ? "pearl" : "monero";
            using var doc = JsonDocument.Parse(await _http.GetStringAsync(
                $"https://api.coingecko.com/api/v3/simple/price?ids={id}&vs_currencies=usd"));
            if (!doc.RootElement.TryGetProperty(id, out var el)) return 0;
            return ReadDouble(el, "usd");
        }

        /// <summary>
        /// Coins per H/s per day, normalised from a fixed 1 TH/s probe so the
        /// value does not depend on this machine's hashrate.
        /// </summary>
        private async Task<double> PoolRateAsync(string coin)
        {
            const long ProbeHashrate = 1_000_000_000_000; // 1 TH/s
            using var doc = JsonDocument.Parse(await _http.GetStringAsync(
                "https://pool.kryptex.com/api/v2/daily-revenue/" + coin
                + "?hashrate=" + ProbeHashrate));
            if (doc.RootElement.ValueKind != JsonValueKind.Array) return 0;
            foreach (var row in doc.RootElement.EnumerateArray())
            {
                if (!row.TryGetProperty("coin", out var c)) continue;
                var name = (c.GetString() ?? "").ToUpperInvariant();
                if (name != coin.ToUpperInvariant()) continue;
                var coins = ReadDouble(row, "coins");
                if (coins <= 0) return 0;
                return coins / ProbeHashrate;
            }
            return 0;
        }

        private static double ReadDouble(JsonElement element, params string[] names)
        {
            foreach (var name in names)
            {
                if (!element.TryGetProperty(name, out var value)) continue;
                switch (value.ValueKind)
                {
                    case JsonValueKind.Number:
                        return value.GetDouble();
                    case JsonValueKind.String:
                        if (double.TryParse(value.GetString(), NumberStyles.Any,
                                CultureInfo.InvariantCulture, out var parsed))
                            return parsed;
                        break;
                }
            }
            return 0;
        }

        public void Dispose() => _http?.Dispose();
    }
}
