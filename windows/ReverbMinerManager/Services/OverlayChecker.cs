using System;
using System.IO;

namespace ReverbMinerManager.Services
{
    /// <summary>
    /// Detects the peakminer.overlay.json conflict that causes native Windows
    /// miners (v2.22.2 / v2.22.3) to exit immediately after printing the banner.
    ///
    /// The overlay file is written by some external tool and tells peakminer
    /// "--api-control config is off -- ignored". When present alongside a
    /// native (non-WSL) peakminer launch, the miner prints the warning and
    /// exits without mining. RMM should surface this so the operator can
    /// delete or rename the file before starting a native miner.
    /// </summary>
    public sealed class OverlayChecker
    {
        private readonly string _overlayPath;
        private readonly string _fileName;

        public OverlayChecker(string minerDirectory, string overlayFileName = "miner.overlay.json")
        {
            _fileName = string.IsNullOrWhiteSpace(overlayFileName) ? "miner.overlay.json" : overlayFileName;
            _overlayPath = Path.Combine(minerDirectory, _fileName);
        }

        /// <summary>True when the overlay file exists.</summary>
        public bool Exists => File.Exists(_overlayPath);

        /// <summary>Human-readable warning, or null when no conflict.</summary>
        public string? Warning => Exists
            ? $"{_overlayPath} exists. Delete or rename it before starting a native Windows miner; the configured miner may exit immediately."
            : null;

        /// <summary>Backs up and removes the overlay file. Returns the backup path.</summary>
        public string? Quarantine()
        {
            if (!Exists) return null;
            var backup = _overlayPath + ".bak-" + DateTime.UtcNow.ToString("yyyyMMddHHmmss");
            try
            {
                File.Move(_overlayPath, backup);
                return backup;
            }
            catch
            {
                return null;
            }
        }

        public void Dispose() { }
    }
}
