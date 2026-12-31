using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Threading.Tasks;
using System.Windows.Input;
using ReverbMinerManager.Models;
using ReverbMinerManager.Services;

namespace ReverbMinerManager.ViewModels
{
    public class FleetMinerViewModel : INotifyPropertyChanged
    {
        public string Name { get; set; } = string.Empty;
        public string Host { get; set; } = string.Empty;
        public string Gpu { get; set; } = string.Empty;
        public string Hashrate => FormatHashrate(Data?.Hashrate?.Min1 ?? 0);
        public string Temp => Data?.GpuDevices?.Count > 0 ? $"{Data.GpuDevices[0].Temperature}°C" : "—";
        public string Accepted => Data?.Shares.Accepted.ToString() ?? "0";
        private bool IsUp => Data?.Pool != null &&
            (Data.Pool.Connected || !string.IsNullOrEmpty(Data.Pool.TimeConnected) ||
             (Data.Hashrate?.Min1 ?? 0) > 0);
        public string Status => IsUp ? "Up" : "Down";
        public string StatusColor => IsUp ? "#45D69A" : "#FF7A7A";
        public bool IsLocal { get; set; }

        public MinerData Data { get; set; } = new();

        public FleetMinerViewModel(FleetMiner miner)
        {
            Name = miner.Name;
            Host = miner.Host;
            Gpu = miner.Gpu;
            Data = miner.GpuData;
            IsLocal = miner.Local;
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

    public class GpuSensorViewModel : INotifyPropertyChanged
    {
        public int Index { get; set; }
        public string Name { get; set; } = string.Empty;
        public string Temp => $"{Sensor.TempC}°C";
        public string Util => $"{Sensor.UtilPct}%";
        public string Fan => $"{Sensor.FanPct}%";
        public string Power => Sensor.PowerDrawW.HasValue && Sensor.PowerLimitW.HasValue
            ? $"{Sensor.PowerDrawW:F0}W / {Sensor.PowerLimitW:F0}W"
            : (Sensor.PowerDrawW.HasValue ? $"{Sensor.PowerDrawW:F0}W" : "—");
        public string CoreClock => $"{Sensor.ClockSmMHz} MHz";
        public string MemClock => $"{Sensor.ClockMemMHz} MHz";

        public GpuSensor Sensor { get; set; } = new();

        public GpuSensorViewModel(GpuSensor sensor)
        {
            Sensor = sensor;
            Index = sensor.Index;
            Name = sensor.Name;
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }

    public class SessionViewModel : INotifyPropertyChanged
    {
        public string User { get; set; } = string.Empty;
        public string Session { get; set; } = string.Empty;
        public string State { get; set; } = string.Empty;
        public string StateColor => State == "Active" ? "#45D69A" : "#F4BE5B";
        public string Idle { get; set; } = string.Empty;
        public string Logon { get; set; } = string.Empty;

        public SessionViewModel(SessionInfo session)
        {
            User = session.User;
            Session = session.Session;
            State = session.State;
            Idle = session.Idle;
            Logon = session.Logon;
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }

    public class LlmLaneViewModel : INotifyPropertyChanged
    {
        public LlmLaneStatus Data { get; }
        public string Id => Data.Id;
        public string Name { get; }
        public string Endpoint => Data.Endpoint;
        public string Status { get; }
        public string StatusColor { get; }
        public string Detail { get; }
        public string Error => Data.Error;
        public bool HasError => !string.IsNullOrWhiteSpace(Data.Error);
        public bool CanControl { get; }
        public bool CanStart { get; }
        public bool CanStop { get; }
        public ICommand StartCommand { get; }
        public ICommand StopCommand { get; }
        public ICommand RestartCommand { get; }

        public LlmLaneViewModel(LlmLaneStatus data, Func<string, string, Task<bool>> control, bool busy)
        {
            Data = data;
            Name = string.IsNullOrWhiteSpace(data.Name) ? data.Id : data.Name;
            Status = data.Up ? "Up" : "Down";
            StatusColor = data.Up ? "#45D69A" : "#FF7A7A";
            var model = string.IsNullOrWhiteSpace(data.Model) ? "no model" : data.Model;
            var context = data.Context > 0 ? $"{data.Context:N0} ctx" : "ctx —";
            Detail = $"{model} · {context}";
            CanControl = data.CanControl && !busy;
            CanStart = CanControl && !data.Up;
            CanStop = CanControl && data.Up;
            StartCommand = new RelayCommand(async () => { await control(Id, "start"); });
            StopCommand = new RelayCommand(async () => { await control(Id, "stop"); });
            RestartCommand = new RelayCommand(async () => { await control(Id, "restart"); });
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }

    public class MainViewModel : INotifyPropertyChanged
    {
        private readonly MinerApiService _apiService;
        private readonly NvidiaSmiService _nvidiaSmiService;
        private readonly NssmService _nssmService;
        private readonly RevenueService _revenueService;
        private readonly QuUserService _quserService;
        private readonly FleetService _fleetService;
        private readonly MinerUpdateService _updateService;
        private readonly WslService _wslService;
        private readonly OverlayChecker _overlayChecker;
        private readonly GpuVersionChecker _gpuVersionChecker;
        private readonly HealthMonitor _healthMonitor;
        private readonly LlmLaneService _llmService;
        private readonly HashSet<string> _llmBusy = new(StringComparer.OrdinalIgnoreCase);

        public MinerViewModel GpuMiner { get; }
        public MinerViewModel CpuMiner { get; }
        public UpdateViewModel UpdateManager { get; }
        public ObservableCollection<FleetMinerViewModel> FleetMiners { get; } = new();
        public ObservableCollection<LlmLaneViewModel> LlmLanes { get; } = new();
        public ObservableCollection<GpuSensorViewModel> GpuSensors { get; } = new();
        public ObservableCollection<SessionViewModel> Sessions { get; } = new();
        public ObservableCollection<HealthAlertViewModel> HealthAlerts { get; } = new();

        private string _lastUpdate = "—";
        public string LastUpdate
        {
            get => _lastUpdate;
            set { _lastUpdate = value; OnPropertyChanged(); }
        }

        private string _apiStatus = "Connecting...";
        public string ApiStatus
        {
            get => _apiStatus;
            set { _apiStatus = value; OnPropertyChanged(); }
        }

        private string _apiStatusColor = "#F4BE5B";
        public string ApiStatusColor
        {
            get => _apiStatusColor;
            set { _apiStatusColor = value; OnPropertyChanged(); }
        }

        public ICommand RefreshCommand { get; }

        // The configuration card reads live pool identity from the miners
        // themselves. These were previously bound to properties that never
        // existed (Wallet, GpuWorker, GpuPowerLimit), so the whole card rendered
        // blank. Computed properties give the card a real fallback character.
        public string Wallet => Display(GpuMiner.Data.Pool.Wallet);
        public string GpuPool => Display(GpuMiner.Data.Pool.Pool);
        public string CpuPool => Display(CpuMiner.Data.Pool.Pool);
        public string GpuWorker => Display(GpuMiner.Data.Pool.Worker);
        public string CpuWorker => Display(CpuMiner.Data.Pool.Worker);
        public string GpuPower => GpuSensors.Count > 0 ? GpuSensors[0].Power : "—";

        private static string Display(string? value) =>
            string.IsNullOrWhiteSpace(value) ? "—" : value;

        public MainViewModel()
        {
            _apiService = new MinerApiService();
            _nvidiaSmiService = new NvidiaSmiService();
            _nssmService = new NssmService();
            _wslService = new WslService();
            _overlayChecker = new OverlayChecker(AppSettings.Current.MinerDirectory);
            _gpuVersionChecker = new GpuVersionChecker();
            _healthMonitor = new HealthMonitor();
            _revenueService = new RevenueService();
            _quserService = new QuUserService();
            _fleetService = new FleetService(_apiService);
            _llmService = new LlmLaneService();
            _updateService = new MinerUpdateService(_nssmService, _apiService);

            GpuMiner = new MinerViewModel("gpu", "GPU Miner", "◆", "GpuGradientBrush",
                _apiService, _nssmService, _revenueService, _overlayChecker, _gpuVersionChecker);
            CpuMiner = new MinerViewModel("cpu", "CPU Miner", "⬢", "CpuGradientBrush",
                _apiService, _nssmService, _revenueService);
            UpdateManager = new UpdateViewModel(_updateService, this);

            RefreshCommand = new RelayCommand(async () => await RefreshAllAsync());

            // Initial refresh
            _ = RefreshAllAsync();
        }

        public async Task RefreshAllAsync()
        {
            try
            {
                ApiStatus = "Updating...";
                ApiStatusColor = "#6FB6FF";

                // Refresh local miners and the earnings rates together. The
                // revenue call self-caches for ten minutes, so a 10 s UI poll
                // costs one network request per ten minutes, not one per tick.
                // It never throws; a dead pool leaves the previous rate in place.
                await Task.WhenAll(
                    GpuMiner.RefreshAsync(),
                    CpuMiner.RefreshAsync(),
                    _revenueService.RefreshAsync()
                );

                // Refresh GPU sensors
                var sensors = await _nvidiaSmiService.GetGpuSensorsAsync();
                GpuSensors.Clear();
                foreach (var s in sensors)
                    GpuSensors.Add(new GpuSensorViewModel(s));

                // Refresh sessions
                var sessions = await _quserService.GetSessionsAsync();
                Sessions.Clear();
                foreach (var s in sessions)
                    Sessions.Add(new SessionViewModel(s));

                // Refresh fleet
                var fleet = await _fleetService.GetFleetSnapshotAsync();
                FleetMiners.Clear();
                foreach (var kvp in fleet.OrderBy(x => x.Key))
                    FleetMiners.Add(new FleetMinerViewModel(kvp.Value));

                // LLM serving lanes configured in LlmLanes.
                await RefreshLlmLanesAsync();

                // Health monitoring + alerts
                var gpuAlerts = _healthMonitor.Evaluate("gpu", GpuMiner.Data, GpuMiner.ServiceStatus, _gpuVersionChecker);
                var cpuAlerts = _healthMonitor.Evaluate("cpu", CpuMiner.Data, CpuMiner.ServiceStatus);
                HealthAlerts.Clear();
                foreach (var a in gpuAlerts.Concat(cpuAlerts))
                    HealthAlerts.Add(new HealthAlertViewModel(a));

                // The configuration card is composed from miner and sensor
                // state, so refresh it on the same tick that filled them.
                OnPropertyChanged(nameof(Wallet));
                OnPropertyChanged(nameof(GpuPool));
                OnPropertyChanged(nameof(CpuPool));
                OnPropertyChanged(nameof(GpuWorker));
                OnPropertyChanged(nameof(CpuWorker));
                OnPropertyChanged(nameof(GpuPower));

                LastUpdate = DateTime.Now.ToString("HH:mm:ss");
                ApiStatus = "Connected";
                ApiStatusColor = "#45D69A";
            }
            catch (Exception ex)
            {
                ApiStatus = $"Error: {ex.Message}";
                ApiStatusColor = "#FF7A7A";
            }
        }

        public async Task RefreshLlmLanesAsync()
        {
            try
            {
                var lanes = await _llmService.GetAllStatusAsync();
                LlmLanes.Clear();
                foreach (var lane in lanes)
                    LlmLanes.Add(new LlmLaneViewModel(lane, ControlLlmLaneAsync, _llmBusy.Contains(lane.Id)));
            }
            catch (Exception ex)
            {
                AutoPauseService.Log("LLM lanes refresh failed: " + ex.Message);
            }
        }

        public async Task<bool> ControlLlmLaneAsync(string laneId, string action)
        {
            if (string.IsNullOrWhiteSpace(laneId) || !_llmBusy.Add(laneId)) return false;
            try
            {
                var result = await _llmService.ControlAsync(laneId, action);
                var ok = result.TryGetValue("ok", out var value) && value is bool flag && flag;
                if (!ok && result.TryGetValue("error", out var error) && error is string message)
                    AutoPauseService.Log($"LLM lane {laneId} {action} failed: {message}");
                return ok;
            }
            catch (Exception ex)
            {
                AutoPauseService.Log($"LLM lane {laneId} {action} failed: {ex.Message}");
                return false;
            }
            finally
            {
                _llmBusy.Remove(laneId);
                await RefreshLlmLanesAsync();
            }
        }

        /// <summary>Thread-safe snapshot for the embedded MCP status tool.</summary>
        public Dictionary<string, object?> GetMcpSnapshot()
        {
            return new Dictionary<string, object?>
            {
                ["apiStatus"] = ApiStatus,
                ["lastUpdate"] = LastUpdate,
                ["gpu"] = new Dictionary<string, object?>
                {
                    ["status"] = GpuMiner.StatusText,
                    ["running"] = GpuMiner.IsRunning,
                    ["paused"] = GpuMiner.IsPaused,
                    ["hashrate1m"] = GpuMiner.Hashrate1m,
                    ["hashrate15m"] = GpuMiner.Hashrate15m,
                    ["acceptedShares"] = GpuMiner.AcceptedShares,
                    ["rejectedShares"] = GpuMiner.RejectedShares,
                    ["pool"] = GpuPool,
                    ["worker"] = GpuWorker,
                    ["version"] = GpuMiner.MinerVersion,
                    ["apiError"] = GpuMiner.ApiError
                },
                ["cpu"] = new Dictionary<string, object?>
                {
                    ["status"] = CpuMiner.StatusText,
                    ["running"] = CpuMiner.IsRunning,
                    ["paused"] = CpuMiner.IsPaused,
                    ["hashrate1m"] = CpuMiner.Hashrate1m,
                    ["hashrate15m"] = CpuMiner.Hashrate15m,
                    ["acceptedShares"] = CpuMiner.AcceptedShares,
                    ["rejectedShares"] = CpuMiner.RejectedShares,
                    ["pool"] = CpuPool,
                    ["worker"] = CpuWorker,
                    ["version"] = CpuMiner.MinerVersion,
                    ["apiError"] = CpuMiner.ApiError
                },
                ["gpus"] = GpuSensors.Select(s => new Dictionary<string, object?>
                {
                    ["name"] = s.Name,
                    ["temp"] = s.Temp,
                    ["util"] = s.Util,
                    ["fan"] = s.Fan,
                    ["power"] = s.Power,
                    ["coreClock"] = s.CoreClock,
                    ["memClock"] = s.MemClock
                }).ToList(),
                ["fleet"] = FleetMiners.Select(f => new Dictionary<string, object?>
                {
                    ["name"] = f.Name,
                    ["host"] = f.Host,
                    ["gpu"] = f.Gpu,
                    ["status"] = f.Status,
                    ["hashrate"] = f.Hashrate,
                    ["temp"] = f.Temp,
                    ["accepted"] = f.Accepted
                }).ToList(),
                ["llm"] = new Dictionary<string, object?>
                {
                    ["lanes"] = LlmLanes.Select(l => new Dictionary<string, object?>
                    {
                        ["id"] = l.Data.Id,
                        ["name"] = l.Name,
                        ["host"] = l.Data.Host,
                        ["port"] = l.Data.Port,
                        ["local"] = l.Data.Local,
                        ["up"] = l.Data.Up,
                        ["state"] = l.Data.State,
                        ["model"] = l.Data.Model,
                        ["context"] = l.Data.Context,
                        ["expectedModel"] = l.Data.ExpectedModel,
                        ["expectedContext"] = l.Data.ExpectedContext,
                        ["modelMatch"] = l.Data.ModelMatch,
                        ["contextMatch"] = l.Data.ContextMatch,
                        ["canControl"] = l.Data.CanControl,
                        ["error"] = l.Data.Error
                    }).ToList()
                },
                ["alerts"] = HealthAlerts.Select(a => new Dictionary<string, object?>
                {
                    ["miner"] = a.Miner,
                    ["level"] = a.Level,
                    ["message"] = a.Message,
                    ["timestamp"] = a.Timestamp
                }).ToList()
            };
        }

        public void Dispose()
        {
            IsDisposed = true;
            _apiService?.Dispose();
            _nvidiaSmiService?.Dispose();
            _nssmService?.Dispose();
            _wslService?.Dispose();
            _overlayChecker?.Dispose();
            _gpuVersionChecker?.Dispose();
            _healthMonitor?.Dispose();
            _quserService?.Dispose();
            _fleetService?.Dispose();
            _updateService?.Dispose();
            _revenueService?.Dispose();
            _llmService?.Dispose();
        }

        public bool IsDisposed { get; private set; } = false;

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }

    public class HealthAlertViewModel : INotifyPropertyChanged
    {
        public string Miner { get; }
        public string Level { get; }
        public string Message { get; }
        public string Timestamp { get; }
        public string LevelColor => Level.ToLower() switch
        {
            "critical" => "#FF7A7A",
            "warning" => "#F4BE5B",
            _ => "#45D69A"
        };

        public HealthAlertViewModel(HealthAlert alert)
        {
            Miner = alert.Miner;
            Level = alert.Level;
            Message = alert.Message;
            Timestamp = alert.Timestamp.ToString("HH:mm:ss");
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }
}