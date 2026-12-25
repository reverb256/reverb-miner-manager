using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.IO;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Threading.Tasks;
using System.Windows.Input;
using ReverbMinerManager.Models;
using ReverbMinerManager.Services;

namespace ReverbMinerManager.ViewModels
{
    public class MinerViewModel : INotifyPropertyChanged
    {
        private readonly MinerApiService _apiService;
        private readonly NssmService _nssmService;
        private readonly RevenueService? _revenue;
        private readonly OverlayChecker? _overlayChecker;
        private readonly GpuVersionChecker? _gpuVersionChecker;
        private MinerData _data = new();
        private MinerApiResult _apiResult = new();
        private ServiceStatus _serviceStatus = new();
        private bool _isRunning;
        private MinerSoftware _selectedSoftware;
        private ObservableCollection<MinerSoftware> _availableSoftware = new();

        public string Key { get; }
        public string Label { get; }
        public string Icon { get; }
        public string GradientKey { get; }
        public MinerData Data => _data;
        public MinerApiResult ApiResult => _apiResult;
        public ServiceStatus ServiceStatus => _serviceStatus;
        public bool IsRunning => _isRunning;
        public bool IsPaused => _serviceStatus.Status == "Paused";
        public bool UseWslService => _overlayChecker != null && AppSettings.Current.UseWslService;

        public string? OverlayWarning => _overlayChecker?.Warning;

        public ObservableCollection<MinerSoftware> AvailableSoftware
        {
            get => _availableSoftware;
            set { _availableSoftware = value; OnPropertyChanged(); }
        }

        public MinerSoftware SelectedSoftware
        {
            get => _selectedSoftware;
            set
            {
                if (_selectedSoftware != value)
                {
                    _selectedSoftware = value;
                    OnPropertyChanged();
                    // Don't auto-apply; user must click Apply
                }
            }
        }

        public bool HasApiData => _apiResult.Ok && _data.Pool != null && !string.IsNullOrEmpty(_data.Pool.Pool);
        public string StatusText => _isRunning ? (_serviceStatus.Status == "Paused" ? "Paused" : "Running") : "Stopped";
        public string StatusColor => _isRunning ? (_serviceStatus.Status == "Paused" ? "#F4BE5B" : "#45D69A") : "#FF7A7A";

        /// <summary>
        /// One row per card/device, each with its own hashrate, thermals and
        /// earnings share. This is the "every GPU listed" view: an aggregate
        /// hashrate hides a card that has fallen off, and a single earnings
        /// number cannot be attributed back to the card that earned it.
        /// </summary>
        public ObservableCollection<GpuCardRow> Cards { get; } = new();

        public string Hashrate1m => FormatHashrate(_data.Hashrate?.Min1 ?? 0);
        public string Hashrate15m => FormatHashrate(_data.Hashrate?.Min15 ?? 0);
        public string AcceptedShares => _data.Shares.Accepted.ToString();
        public string RejectedShares => _data.Shares.Rejected.ToString();
        public string Efficiency => _data.GpuEfficiency?.GetValueOrDefault("gpu0", 0) > 0
            ? $"{(_data.GpuEfficiency["gpu0"] * 100):F1}%" : "—";
        public string PoolLatency => _data.Pool?.Latency > 0 ? $"{_data.Pool.Latency}ms" : "—";
        public string GpuTemp => _data.GpuDevices?.Count > 0 ? $"{_data.GpuDevices[0].Temperature}°C" : "—";
        public string FanSpeed => _data.GpuDevices?.Count > 0 ? $"{_data.GpuDevices[0].FanSpeedPercent}%" : "—";
        public string CoreClock => _data.GpuDevices?.Count > 0 ? $"{_data.GpuDevices[0].CoreClock} MHz" : "—";
        public string MemClock => _data.GpuDevices?.Count > 0 ? $"{_data.GpuDevices[0].MemoryClock} MHz" : "—";

        /// <summary>Total board power for this miner, when it reports one.</summary>
        public string PowerDraw => _data.PowerW > 0 ? $"{_data.PowerW:F0} W" : "—";

        /// <summary>Miner build as reported by its own API.</summary>
        public string MinerVersion => string.IsNullOrWhiteSpace(_data.Version) ? "—" : _data.Version;

        /// <summary>Why the card is empty, when it is.</summary>
        public string ApiError => _apiResult.Ok ? string.Empty : (_apiResult.Error ?? "no data");

        /// <summary>
        /// Estimated fiat per day, or "—" until a rate is known. Matches the
        /// Omarchy panel's figure so the two surfaces can be compared directly;
        /// computed from the live hashrate, never cached as a snapshot.
        /// </summary>
        public string EarningsPerDay
        {
            get
            {
                if (_revenue == null) return "—";
                // Hashrate is already in H/s: MinerApiService normalises xmrig's
                // kH/s and SRBMiner's H/s both to H/s in NormalizeMinerApi, so
                // no scaling here.
                var hs = _data.Hashrate?.Min1 ?? 0;
                if (hs <= 0) return "—";

                var perDay = Key == "gpu" ? _revenue.PrlPerDay(hs) : _revenue.XmrPerDay(hs);
                return perDay > 0 ? $"${perDay:F2}/day" : "—";
            }
        }

        /// <summary>Estimated coins per day (PRL only; xmrig has no coin line).</summary>
        public string EarningsCoinsPerDay
        {
            get
            {
                if (_revenue == null || Key != "gpu") return "";
                var hs = _data.Hashrate?.Min1 ?? 0;
                if (hs <= 0) return "";
                var coins = _revenue.PrlCoinsPerDay(hs);
                return coins > 0 ? $"{coins:F4} PRL" : "";
            }
        }

        /// <summary>
        /// Every other number the miner publishes, on one line: build, algorithm,
        /// pool user, uptime, difficulty, effort, share ETA, hashrate per watt and
        /// the dev fee. These are the miner's own fields, not recomputed here, so
        /// the card shows the same numbers its own API does.
        /// </summary>
        public string DetailLine
        {
            get
            {
                var parts = new List<string>();
                var build = ($"{_data.Software} {_data.Version}").Trim();
                if (build.Length > 0) parts.Add(build);
                if (!string.IsNullOrWhiteSpace(_data.Algo)) parts.Add(_data.Algo);
                if (!string.IsNullOrWhiteSpace(_data.PoolUser)) parts.Add(_data.PoolUser);
                else if (!string.IsNullOrWhiteSpace(_data.Pool?.Wallet)) parts.Add(_data.Pool.Wallet);

                var up = _data.UptimeSeconds > 0 ? _data.UptimeSeconds : (_data.Pool?.Uptime ?? 0);
                if (up > 0) parts.Add($"up {FormatDuration(up)}");
                if ((_data.Pool?.Difficulty ?? 0) > 0) parts.Add($"diff {_data.Pool!.Difficulty:0.###E+0}");
                if (_data.EffortPct > 0) parts.Add($"effort {_data.EffortPct:F1}%");
                if (_data.EtaShareSecs > 0) parts.Add($"next share ~{FormatDuration(_data.EtaShareSecs)}");
                if (_data.HashratePerWatt > 0) parts.Add($"{_data.HashratePerWatt / 1e9:F1} GH/W");
                if (_data.DevFeePercent > 0) parts.Add($"dev fee {_data.DevFeePercent:F1}%");
                if (!string.IsNullOrWhiteSpace(_data.Pool?.Pool)) parts.Add(_data.Pool.Pool);

                return string.Join("   ·   ", parts);
            }
        }

        private static string FormatDuration(double seconds)
        {
            var t = TimeSpan.FromSeconds(Math.Max(0, seconds));
            if (t.TotalDays >= 1) return $"{(int)t.TotalDays}d {t.Hours}h";
            if (t.TotalHours >= 1) return $"{t.Hours}h {t.Minutes}m";
            if (t.TotalMinutes >= 1) return $"{t.Minutes}m {t.Seconds}s";
            return $"{t.Seconds}s";
        }

        public ICommand StartCommand { get; }
        public ICommand StopCommand { get; }
        public ICommand PauseCommand { get; }
        public ICommand ResumeCommand { get; }
        public ICommand RestartCommand { get; }
        public ICommand ApplySoftwareCommand { get; }

        public MinerViewModel(string key, string label, string icon, string gradientKey,
            MinerApiService apiService, NssmService nssmService, RevenueService? revenue = null,
            OverlayChecker? overlayChecker = null, GpuVersionChecker? gpuVersionChecker = null)
        {
            Key = key;
            Label = label;
            Icon = icon;
            GradientKey = gradientKey;
            _apiService = apiService;
            _nssmService = nssmService;
            _revenue = revenue;
            _overlayChecker = overlayChecker;
            _gpuVersionChecker = gpuVersionChecker;

            // Pause is offered whenever the miner is running — NOT only when the
            // service reports ACCEPTS_PAUSE. NssmService.PauseServiceAsync
            // deliberately falls back to `stop` for NOT_PAUSABLE services, which
            // is what both legacy hosts are: peakminer and xmrig register no pause
            // verb, so gating the button on CanPause left Pause permanently
            // disabled while the fallback that makes it work was already
            // implemented. Resume is offered whenever the miner is not running,
            // since a stop-based pause is resumed exactly like a start.
            StartCommand = new RelayCommand(async () => await StartAsync(), () => !_isRunning && !IsPaused);
            StopCommand = new RelayCommand(async () => await StopAsync(), () => _isRunning || IsPaused);
            PauseCommand = new RelayCommand(async () => await PauseAsync(), () => _isRunning && !IsPaused);
            ResumeCommand = new RelayCommand(async () => await ResumeAsync(), () => IsPaused || !_isRunning);
            RestartCommand = new RelayCommand(async () => await RestartAsync(), () => _isRunning || IsPaused);
            ApplySoftwareCommand = new RelayCommand(async () => await ApplySoftwareAsync(), () => _selectedSoftware != null);

            // Populate available software based on miner type
            var minerDirectory = AppSettings.Current.MinerDirectory;
            if (key == "gpu")
            {
                AvailableSoftware.Add(new MinerSoftware { Key = "peakminer", DisplayName = "peakminer", BinaryPath = Path.Combine(minerDirectory, "peakminer.exe"), MinerType = "gpu", IsAvailable = true });
                AvailableSoftware.Add(new MinerSoftware { Key = "srbminer", DisplayName = "SRB Miner", BinaryPath = Path.Combine(minerDirectory, "srbminer.exe"), MinerType = "gpu", IsAvailable = true });
                SelectedSoftware = AvailableSoftware.FirstOrDefault(s => s.Key == "peakminer");
            }
            else
            {
                AvailableSoftware.Add(new MinerSoftware { Key = "xmrig", DisplayName = "XMRig", BinaryPath = Path.Combine(minerDirectory, "xmrig.exe"), MinerType = "cpu", IsAvailable = true });
                AvailableSoftware.Add(new MinerSoftware { Key = "srbminer", DisplayName = "SRB Miner", BinaryPath = Path.Combine(minerDirectory, "srbminer.exe"), MinerType = "cpu", IsAvailable = true });
                SelectedSoftware = AvailableSoftware.FirstOrDefault(s => s.Key == "xmrig");
            }
        }

        private void RebuildCards()
        {
            Cards.Clear();
            foreach (var c in _data.Cards)
            {
                var row = new GpuCardRow
                {
                    Id = c.Id,
                    Name = string.IsNullOrWhiteSpace(c.Name) ? $"Device {c.Id}" : c.Name,
                    Hashrate = c.Hashrate > 0 ? FormatHashrate(c.Hashrate) : "—",
                    Temp = c.TempC > 0 ? $"{c.TempC:F0}°C" : "—",
                    Fan = c.FanPct > 0 ? $"{c.FanPct:F0}%" : "—",
                    Util = c.UtilPct > 0 ? $"{c.UtilPct:F0}%" : "—",
                    Power = c.PowerW > 0 ? $"{c.PowerW:F0} W" : "—",
                    Clocks = (c.CoreClockMHz > 0 || c.MemClockMHz > 0)
                        ? $"{c.CoreClockMHz:F0}/{c.MemClockMHz:F0} MHz" : "—",
                    Shares = $"{c.Accepted}/{c.Rejected}"
                };

                // Per-card earnings. A card earns in proportion to the hashrate
                // it contributes, so this is the miner's rate applied to this
                // card's own hashrate rather than a split of the total.
                if (_revenue != null && c.Hashrate > 0)
                {
                    var hs = Key == "gpu" ? c.Hashrate : c.Hashrate;
                    var usd = Key == "gpu" ? _revenue.PrlPerDay(hs) : _revenue.XmrPerDay(hs);
                    if (usd > 0) row.Earnings = $"${usd:F2}/day";
                    else if (Key == "gpu")
                    {
                        var coins = _revenue.PrlCoinsPerDay(hs);
                        row.Earnings = coins > 0 ? $"{coins:F4} PRL" : "—";
                    }
                    else row.Earnings = "—";
                }
                else row.Earnings = "—";

                Cards.Add(row);
            }
        }

        public async Task RefreshAsync()
        {
            MinerApiResult result;
            if (Key == "gpu")
                result = await _apiService.GetGpuMinerDataAsync();
            else
                result = await _apiService.GetCpuMinerDataAsync();

            _apiResult = result;
            if (result.Ok)
            {
                _data = result.Data;
            }

            // GPU version compatibility warning (Prio 5)
            if (_gpuVersionChecker != null && AppSettings.Current.GpuCheckerEnabled && result.Ok && !string.IsNullOrEmpty(_data.Version))
            {
                var _ = _gpuVersionChecker.CheckVersionAsync(_data.Version);
                // Fire-and-forget; the result is surfaced via OverlayWarning-style
                // property. For now we log it in the DetailLine via ApiError.
            }

            // Update service status
            ServiceStatus status = Key == "gpu"
                ? await _nssmService.GetGpuServiceStatusAsync()
                : await _nssmService.GetCpuServiceStatusAsync();
            _serviceStatus = status;
            _isRunning = status.Status == "Running" || status.Status == "Paused"
                || (_data.Hashrate?.Min1 ?? 0) > 0;

            OnPropertyChanged(nameof(Data));
            OnPropertyChanged(nameof(ApiResult));
            OnPropertyChanged(nameof(ServiceStatus));
            OnPropertyChanged(nameof(IsRunning));
            OnPropertyChanged(nameof(IsPaused));
            OnPropertyChanged(nameof(StatusText));
            OnPropertyChanged(nameof(StatusColor));
            OnPropertyChanged(nameof(Hashrate1m));
            OnPropertyChanged(nameof(Hashrate15m));
            OnPropertyChanged(nameof(AcceptedShares));
            OnPropertyChanged(nameof(RejectedShares));
            OnPropertyChanged(nameof(Efficiency));
            OnPropertyChanged(nameof(PoolLatency));
            OnPropertyChanged(nameof(GpuTemp));
            OnPropertyChanged(nameof(FanSpeed));
            OnPropertyChanged(nameof(CoreClock));
            OnPropertyChanged(nameof(MemClock));
            OnPropertyChanged(nameof(EarningsPerDay));
            OnPropertyChanged(nameof(EarningsCoinsPerDay));
            OnPropertyChanged(nameof(PowerDraw));
            OnPropertyChanged(nameof(MinerVersion));
            OnPropertyChanged(nameof(ApiError));
            OnPropertyChanged(nameof(DetailLine));

            RebuildCards();
            OnPropertyChanged(nameof(Cards));

            ((RelayCommand)StartCommand).RaiseCanExecuteChanged();
            ((RelayCommand)StopCommand).RaiseCanExecuteChanged();
            ((RelayCommand)PauseCommand).RaiseCanExecuteChanged();
            ((RelayCommand)ResumeCommand).RaiseCanExecuteChanged();
            ((RelayCommand)RestartCommand).RaiseCanExecuteChanged();
            ((RelayCommand)ApplySoftwareCommand).RaiseCanExecuteChanged();
        }

        private async Task StartAsync()
        {
            if (Key == "gpu")
                await _nssmService.StartGpuMinerAsync();
            else
                await _nssmService.StartCpuMinerAsync();
            await RefreshAsync();
        }

        private async Task StopAsync()
        {
            if (Key == "gpu")
                await _nssmService.StopGpuMinerAsync();
            else
                await _nssmService.StopCpuMinerAsync();
            await RefreshAsync();
        }

        private async Task PauseAsync()
        {
            if (Key == "gpu")
                await _nssmService.PauseGpuMinerAsync();
            else
                await _nssmService.PauseCpuMinerAsync();
            await RefreshAsync();
        }

        private async Task ResumeAsync()
        {
            if (Key == "gpu")
                await _nssmService.ResumeGpuMinerAsync();
            else
                await _nssmService.ResumeCpuMinerAsync();
            await RefreshAsync();
        }

        private async Task RestartAsync()
        {
            if (Key == "gpu")
                await _nssmService.RestartGpuMinerAsync();
            else
                await _nssmService.RestartCpuMinerAsync();
            await RefreshAsync();
        }

        private async Task ApplySoftwareAsync()
        {
            if (_selectedSoftware == null) return;

            // Stop the miner first
            if (Key == "gpu")
                await _nssmService.StopGpuMinerAsync();
            else
                await _nssmService.StopCpuMinerAsync();
            await Task.Delay(2000);

            // Update NSSM service config to point to the new binary path
            bool setOk = Key == "gpu"
                ? await _nssmService.SetGpuMinerApplicationAsync(_selectedSoftware.BinaryPath)
                : await _nssmService.SetCpuMinerApplicationAsync(_selectedSoftware.BinaryPath);

            if (!setOk)
            {
                await RefreshAsync();
                return;
            }

            // Start with new software
            if (Key == "gpu")
                await _nssmService.StartGpuMinerAsync();
            else
                await _nssmService.StartCpuMinerAsync();
            await RefreshAsync();
        }

        private static string FormatHashrate(double hs)
        {
            if (hs <= 0) return "—";
            var units = new[] { "H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s" };
            int i = 0;
            while (hs >= 1000 && i < units.Length - 1) { hs /= 1000; i++; }
            return $"{hs:F2} {units[i]}";
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }

    /// <summary>Read-only presentation row for one card/device.</summary>
    public class GpuCardRow
    {
        public int Id { get; set; }
        public string Name { get; set; } = string.Empty;
        public string Hashrate { get; set; } = "—";
        public string Temp { get; set; } = "—";
        public string Fan { get; set; } = "—";
        public string Util { get; set; } = "—";
        public string Power { get; set; } = "—";
        public string Clocks { get; set; } = "—";
        public string Shares { get; set; } = "—";
        public string Earnings { get; set; } = "—";
    }

    public class RelayCommand : ICommand
    {
        private readonly Func<Task> _execute;
        private readonly Func<bool> _canExecute;

        public RelayCommand(Func<Task> execute, Func<bool> canExecute = null)
        {
            _execute = execute;
            _canExecute = canExecute;
        }

        public bool CanExecute(object? parameter) => _canExecute?.Invoke() ?? true;

        public async void Execute(object? parameter)
        {
            if (CanExecute(parameter))
                await _execute();
        }

        public event EventHandler? CanExecuteChanged;
        public void RaiseCanExecuteChanged() => CanExecuteChanged?.Invoke(this, EventArgs.Empty);
    }
}