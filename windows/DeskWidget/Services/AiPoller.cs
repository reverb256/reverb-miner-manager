using System;
using System.Collections.Generic;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace DeskWidget.Services
{
    /// <summary>
    /// Best-effort AI line: local llama-server /slots is_processing, remote
    /// inference probes, and an optional fleet router model count. Every source
    /// degrades on its own; an empty config yields an empty string (line hidden).
    /// </summary>
    public sealed class AiPoller : IDisposable
    {
        private readonly HttpClient _http;

        public AiPoller()
        {
            _http = new HttpClient(new HttpClientHandler { UseProxy = false })
            { Timeout = TimeSpan.FromSeconds(3) };
        }

        public async Task<string> PollAsync(WidgetConfig cfg, CancellationToken ct)
        {
            var parts = new List<string>();

            // Local llama-server slots.
            foreach (var port in cfg.InferencePorts)
            {
                var state = await ProbeSlotsAsync($"http://127.0.0.1:{port}", ct);
                if (state != null) parts.Add(state);
            }

            // Remote inference probes ("host:port").
            foreach (var spec in cfg.InferenceHosts)
            {
                var bits = spec.Split(':', 2);
                if (bits.Length != 2 || !int.TryParse(bits[1], out var port)) continue;
                var state = await ProbeSlotsAsync($"http://{bits[0]}:{port}", ct);
                if (state != null) parts.Add($"{bits[0]} {state}");
            }

            // Fleet router model count. RouterUrl may be a comma-separated
            // failover list; the first URL that answers wins. Skip the request
            // when no client token is configured instead of sending 401s.
            var routerToken = cfg.ResolveRouterToken();
            if (!string.IsNullOrWhiteSpace(cfg.RouterUrl) && routerToken.Length > 0)
            {
                foreach (var raw in cfg.RouterUrl.Split(',', StringSplitOptions.RemoveEmptyEntries
                        | StringSplitOptions.TrimEntries))
                {
                    try
                    {
                        using var req = new HttpRequestMessage(
                            HttpMethod.Get, raw.TrimEnd('/') + "/v1/models");
                        req.Headers.Authorization = new AuthenticationHeaderValue("Bearer", routerToken);
                        using var resp = await _http.SendAsync(req, ct).ConfigureAwait(false);
                        if (!resp.IsSuccessStatusCode) continue;
                        var json = await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                        using var doc = JsonDocument.Parse(json);
                        if (doc.RootElement.TryGetProperty("data", out var data)
                            && data.ValueKind == JsonValueKind.Array)
                        {
                            parts.Add($"{data.GetArrayLength()} models");
                            break;
                        }
                    }
                    catch { /* try next */ }
                }
            }

            return parts.Count == 0 ? "" : string.Join("  ·  ", parts);
        }

        private async Task<string?> ProbeSlotsAsync(string baseUrl, CancellationToken ct)
        {
            try
            {
                using var resp = await _http.GetAsync(baseUrl + "/slots", ct);
                if (!resp.IsSuccessStatusCode) return null;
                var json = await resp.Content.ReadAsStringAsync().ConfigureAwait(false);
                using var doc = JsonDocument.Parse(json);
                if (doc.RootElement.ValueKind != JsonValueKind.Array) return null;
                bool anyProcessing = false;
                foreach (var slot in doc.RootElement.EnumerateArray())
                    if (slot.TryGetProperty("is_processing", out var p)
                        && p.ValueKind == JsonValueKind.Number && p.GetDouble() > 0)
                        anyProcessing = true;
                return anyProcessing ? "generating" : "idle";
            }
            catch { return null; }
        }

        public void Dispose() => _http.Dispose();
    }
}
