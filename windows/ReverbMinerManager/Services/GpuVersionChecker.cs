using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Threading.Tasks;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Detects the installed NVIDIA GPU generation and checks whether a given
    /// peakminer version is known to crash on it.
    ///
    /// Known incompatibility (2026-12-11):
    ///   * peakminer v2.22.5 crashes with 0xC0000005 access violation on
    ///     RTX 50xx cards (win-b's RTX 5060 Ti).
    ///   * v2.22.2 and v2.22.3 work on RTX 40xx and 50xx.
    ///
    /// The check reads `nvidia-smi --query-gpu=name --format=csv,noheader` and
    /// parses the model number from the GPU name string.
    /// </summary>
    public sealed class GpuVersionChecker
    {
        /// <summary>Major RTX generation, or null when unreadable.</summary>
        public async Task<int?> DetectRtxGenerationAsync()
        {
            try
            {
                var startInfo = new ProcessStartInfo
                {
                    FileName = "nvidia-smi",
                    Arguments = "--query-gpu=name --format=csv,noheader",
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
                if (process.ExitCode != 0) return null;

                foreach (var line in output.Split('\n', StringSplitOptions.RemoveEmptyEntries))
                {
                    var gen = ParseGeneration(line.Trim());
                    if (gen.HasValue) return gen.Value;
                }
                return null;
            }
            catch
            {
                return null;
            }
        }

        /// <summary>
        /// Returns an incompatibility warning when <paramref name="minerVersion"/>
        /// is known to crash on the detected GPU generation, or null when safe.
        /// </summary>
        public async Task<string?> CheckVersionAsync(string minerVersion)
        {
            var gen = await DetectRtxGenerationAsync();
            if (!gen.HasValue) return null;

            // v2.22.5 crashes on RTX 50xx with 0xC0000005.
            if (gen >= 50 && IsVersionAtLeast(minerVersion, 2, 22, 5))
                return $"peakminer {minerVersion} is known to crash (0xC0000005) on RTX {gen}xx cards. Use v2.22.3 or earlier.";

            return null;
        }

        private static int? ParseGeneration(string gpuName)
        {
            var upper = gpuName.ToUpperInvariant();
            // Match "RTX 4060", "RTX 5060 Ti", "RTX 3090", etc.
            var idx = upper.IndexOf("RTX ");
            if (idx < 0) return null;
            var after = upper.Substring(idx + 4).Trim();
            // Extract the leading digits
            var digits = "";
            foreach (var c in after)
            {
                if (char.IsDigit(c)) digits += c;
                else break;
            }
            if (digits.Length >= 2 && int.TryParse(digits, out var gen))
                return gen / 10; // 4060 -> 40, 5060 -> 50, 3090 -> 30
            return null;
        }

        /// <summary>True when <paramref name="version"/> is >= <paramref name="major"/>.<paramref name="minor"/>.<paramref name="build"/>.</summary>
        private static bool IsVersionAtLeast(string version, int major, int minor, int build)
        {
            var parts = version.Split('.');
            if (parts.Length < 3) return false;
            if (int.TryParse(parts[0], out var vMaj))
            {
                if (vMaj > major) return true;
                if (vMaj < major) return false;
            }
            if (int.TryParse(parts[1], out var vMin))
            {
                if (vMin > minor) return true;
                if (vMin < minor) return false;
            }
            if (int.TryParse(parts[2], out var vBld))
                return vBld >= build;
            return false;
        }

        public void Dispose() { }
    }
}
