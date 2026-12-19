using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Auto-pause policy for a Windows miner host (win-a / win-b).
    ///
    /// The app already pauses and resumes a miner by hand (NssmService.Pause /
    /// Resume, MinerViewModel.PauseCommand). This adds the two conditions an
    /// unattended rig needs, and nothing else:
    ///
    ///   * a GAME is running on this machine, and/or
    ///   * the llama-server on this machine is GENERATING (llama.cpp /slots,
    ///     is_processing on any slot).
    ///
    /// While either is true the GPU miner is paused; once neither has been true
    /// for AutoPauseIdleSeconds it is resumed. Both are per-host settings: the
    /// 4060 on win-a serves its Bonsai on :21584, the 5060 Ti on win-b on
    /// :21584 as well (verified 2026-12-02; this comment used to say :21585),
    /// and the game list is whatever that machine actually runs.
    ///
    /// Three rules keep this from fighting the operator:
    ///   1. It only resumes a pause IT made. A pause the operator made (button,
    ///      service, any other owner) is left alone - the same rule the Linux
    ///      broker applies to a lease it did not write.
    ///   2. If the operator resumes while we hold the pause, we drop our claim
    ///      instead of re-pausing on the next tick.
    ///   3. Every probe fails OPEN: an unreachable llama port, an exception, a
    ///      missing process list - all count as "no activity", so a broken probe
    ///      can never leave a card dark.
    /// </summary>
    public sealed class AutoPauseService : IDisposable
    {
        /// <summary>
        /// One line per decision, in %APPDATA%\ReverbMinerManager\autopause.log,
        /// capped at 512 KiB. The policy runs unattended on a rig, so the log is
        /// the only way to tell "never probed" from "probed and failed open".
        /// Never throws - a broken log path must not break the miner.
        /// </summary>
        public static void Log(string line)
        {
            try
            {
                // Next to the exe, not %APPDATA%: the first breadcrumb proved
                // that a roaming-profile path can silently swallow the write on
                // a rig whose profile is not fully loaded (no file appeared).
                var dir = AppContext.BaseDirectory;
                var file = Path.Combine(dir, "autopause.log");
                var info = new FileInfo(file);
                if (info.Exists && info.Length > 512 * 1024) info.Delete();
                File.AppendAllText(file,
                    DateTime.UtcNow.ToString("u") + " " + line + Environment.NewLine);
            }
            catch { }
        }

        private readonly NssmService _nssm;
        private readonly HttpClient _http;
        private readonly AppSettings _settings;
        private readonly MinerApiService _apiService;

        // True only while THIS service is the reason the miner is paused.
        private bool _pausedByUs;
        private DateTime _lastBusyUtc = DateTime.MinValue;
        private string _lastReason = string.Empty;

        public AutoPauseService(NssmService? nssm = null, AppSettings? settings = null, MinerApiService? apiService = null)
        {
            _settings = settings ?? AppSettings.Current;
            _nssm = nssm ?? new NssmService();
            _apiService = apiService ?? new MinerApiService();
            // UseProxy=false: loopback must never go through a system proxy.
            // Measured 2026-12-02: the probe returned null every tick while
            // llama-server answered /slots from the same machine (a 2 s timeout
            // with the default proxy could not reach 127.0.0.1).
            _http = new HttpClient(new HttpClientHandler { UseProxy = false })
            {
                Timeout = TimeSpan.FromSeconds(5)
            };
        }

        /// <summary>Why the miner is currently held, for the UI/tray tooltip.</summary>
        public string LastReason => _lastReason;

        /// <summary>True while this service owns the pause.</summary>
        public bool PausedByUs => _pausedByUs;

        /// <summary>
        /// One policy pass. Returns a short human reason when state changed,
        /// otherwise null. Safe to call every few seconds; each call is bounded
        /// by the HttpClient timeout and never throws.
        /// </summary>
        public async Task<string?> TickAsync(CancellationToken ct = default)
        {
            try
            {
                if (!_settings.AutoPauseEnabled)
                {
                    // Policy turned off mid-pause: give the card back rather than
                    // leaving it dark because we stopped looking.
                    if (_pausedByUs)
                    {
                        _pausedByUs = false;
                        await _nssm.ResumeGpuMinerAsync();
                        _lastReason = string.Empty;
                        return "auto-pause disabled - miner resumed";
                    }
                    return null;
                }

                var reasons = new List<string>();
                if (_settings.AutoPauseOnGame)
                {
                    var game = DetectGame();
                    if (game != null) reasons.Add("game:" + game);
                }
                if (_settings.AutoPauseOnInference)
                {
                    // Local ports
                    var localBusy = await DetectLocalInferenceAsync(ct);
                    if (localBusy != null) reasons.Add(localBusy);
                    // Remote hosts (alpha runs llama-swap while legacy mines)
                    var remoteBusy = await _apiService.DetectRemoteInferenceAsync(ct);
                    if (remoteBusy != null) reasons.Add(remoteBusy);
                    if (localBusy != null || remoteBusy != null)
                        Log("detected " + string.Join(",", reasons.Where(r => r != null)));
                }

                var busyNow = reasons.Count > 0;
                if (busyNow) _lastBusyUtc = DateTime.UtcNow;

                if (busyNow)
                {
                    if (_pausedByUs) { _lastReason = string.Join(",", reasons); return null; }

                    var status = await _nssm.GetGpuServiceStatusAsync();
                    if (status.Status == "Paused")
                    {
                        // Somebody else owns this pause (operator, another tool).
                        _lastReason = "held by another owner";
                        return null;
                    }
                    if (status.Status != "Running") return null;   // already stopped

                    if (await _nssm.PauseGpuMinerAsync())
                    {
                        _pausedByUs = true;
                        _lastReason = string.Join(",", reasons);
                        Log("paused: " + _lastReason);
                        if (_settings.AutoPauseCpu) await _nssm.PauseCpuMinerAsync();
                        return "paused: " + _lastReason;
                    }
                    return null;
                }

                if (!_pausedByUs) return null;
                if ((DateTime.UtcNow - _lastBusyUtc).TotalSeconds < _settings.AutoPauseIdleSeconds)
                    return null;

                if (!await _nssm.ResumeGpuMinerAsync())
                {
                    Log("resume call failed");
                    return null;
                }
                _pausedByUs = false;
                Log("resumed after idle " + (DateTime.UtcNow - _lastBusyUtc).TotalSeconds.ToString("F0") + "s");
                _lastReason = string.Empty;
                if (_settings.AutoPauseCpu) await _nssm.ResumeCpuMinerAsync();
                return "resumed: idle";
            }
            catch (Exception ex)
            {
                // Fail open and say so once; never let the policy crash the app.
                Debug.WriteLine("AutoPause tick failed: " + ex);
                Log("tick failed: " + ex.GetType().Name + ": " + ex.Message);
                return null;
            }
        }

        /// <summary>
        /// Name of the first running process that matches the configured game
        /// list, or null. Matching is on the image name without ".exe" and is
        /// case-insensitive; a prefix match covers build variants
        /// (FlightSimulator / FlightSimulator2024).
        /// </summary>
        private string? DetectGame()
        {
            if (_settings.GameProcessNames.Count == 0) return null;
            foreach (var p in Process.GetProcesses())
            {
                try
                {
                    var name = p.ProcessName;
                    foreach (var want in _settings.GameProcessNames)
                    {
                        if (string.IsNullOrWhiteSpace(want)) continue;
                        if (name.Equals(want, StringComparison.OrdinalIgnoreCase) ||
                            name.StartsWith(want, StringComparison.OrdinalIgnoreCase))
                            return name;
                    }
                }
                catch (Exception)
                {
                    // A process can exit between enumeration and lookup.
                }
                finally
                {
                    p.Dispose();
                }
            }
            return null;
        }

        /// <summary>
        /// "llama:<port>" when a configured local llama-server reports a slot
        /// with is_processing true. A loaded-but-idle model, an open connection
        /// and a closed port all read as no activity (fail open).
        /// </summary>
        private async Task<string?> DetectLocalInferenceAsync(CancellationToken ct)
        {
            foreach (var port in _settings.InferencePorts)
            {
                if (port <= 0) continue;
                try
                {
                    using var resp = await _http.GetAsync(
                        $"http://127.0.0.1:{port}/slots", ct).ConfigureAwait(false);
                    if (!resp.IsSuccessStatusCode)
                    {
                        Log("probe " + port + " -> HTTP " + (int)resp.StatusCode);
                        continue;
                    }
                    await using var stream = await resp.Content.ReadAsStreamAsync(ct).ConfigureAwait(false);
                    using var doc = await JsonDocument.ParseAsync(stream, default, ct).ConfigureAwait(false);
                    if (doc.RootElement.ValueKind != JsonValueKind.Array) continue;
                    foreach (var slot in doc.RootElement.EnumerateArray())
                    {
                        if (slot.ValueKind == JsonValueKind.Object &&
                            slot.TryGetProperty("is_processing", out var busy) &&
                            busy.ValueKind == JsonValueKind.True)
                            return "llama:" + port;
                    }
                }
                catch (Exception ex)
                {
                    // Unreachable/again-not-JSON = no activity on this port.
                    Log("probe " + port + " failed: " + ex.GetType().Name +
                        " " + ex.Message);
                }
            }
            return null;
        }

        public void Dispose()
        {
            _http.Dispose();
            _nssm.Dispose();
            _apiService.Dispose();
        }
    }
}
