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
    public class UpdateViewModel : INotifyPropertyChanged
    {
        private readonly MinerUpdateService _updateService;
        private readonly MainViewModel _mainViewModel;
        
        private string _gpuStatus = "Checking...";
        private string _cpuStatus = "Checking...";
        private string _gpuCurrentVersion = "—";
        private string _cpuCurrentVersion = "—";
        private string _gpuLatestVersion = "—";
        private string _cpuLatestVersion = "—";
        private bool _gpuUpdateAvailable = false;
        private bool _cpuUpdateAvailable = false;
        private string _gpuReleaseNotes = string.Empty;
        private string _cpuReleaseNotes = string.Empty;
        private DateTime? _gpuPublishedAt;
        private DateTime? _cpuPublishedAt;
        private bool _isChecking = false;
        private bool _isUpdatingGpu = false;
        private bool _isUpdatingCpu = false;
        private string _gpuProgress = string.Empty;
        private string _cpuProgress = string.Empty;
        private string _lastCheck = "Never";

        public string GpuStatus
        {
            get => _gpuStatus;
            set { _gpuStatus = value; OnPropertyChanged(); }
        }

        public string CpuStatus
        {
            get => _cpuStatus;
            set { _cpuStatus = value; OnPropertyChanged(); }
        }

        public string GpuCurrentVersion
        {
            get => _gpuCurrentVersion;
            set { _gpuCurrentVersion = value; OnPropertyChanged(); }
        }

        public string CpuCurrentVersion
        {
            get => _cpuCurrentVersion;
            set { _cpuCurrentVersion = value; OnPropertyChanged(); }
        }

        public string GpuLatestVersion
        {
            get => _gpuLatestVersion;
            set { _gpuLatestVersion = value; OnPropertyChanged(); }
        }

        public string CpuLatestVersion
        {
            get => _cpuLatestVersion;
            set { _cpuLatestVersion = value; OnPropertyChanged(); }
        }

        public bool GpuUpdateAvailable
        {
            get => _gpuUpdateAvailable;
            set { _gpuUpdateAvailable = value; OnPropertyChanged(); }
        }

        public bool CpuUpdateAvailable
        {
            get => _cpuUpdateAvailable;
            set { _cpuUpdateAvailable = value; OnPropertyChanged(); }
        }

        public string GpuReleaseNotes
        {
            get => _gpuReleaseNotes;
            set { _gpuReleaseNotes = value; OnPropertyChanged(); }
        }

        public string CpuReleaseNotes
        {
            get => _cpuReleaseNotes;
            set { _cpuReleaseNotes = value; OnPropertyChanged(); }
        }

        public DateTime? GpuPublishedAt
        {
            get => _gpuPublishedAt;
            set { _gpuPublishedAt = value; OnPropertyChanged(); }
        }

        public DateTime? CpuPublishedAt
        {
            get => _cpuPublishedAt;
            set { _cpuPublishedAt = value; OnPropertyChanged(); }
        }

        public bool IsChecking
        {
            get => _isChecking;
            set { _isChecking = value; OnPropertyChanged(); }
        }

        public bool IsUpdatingGpu
        {
            get => _isUpdatingGpu;
            set { _isUpdatingGpu = value; OnPropertyChanged(); }
        }

        public bool IsUpdatingCpu
        {
            get => _isUpdatingCpu;
            set { _isUpdatingCpu = value; OnPropertyChanged(); }
        }

        public string GpuProgress
        {
            get => _gpuProgress;
            set { _gpuProgress = value; OnPropertyChanged(); }
        }

        public string CpuProgress
        {
            get => _cpuProgress;
            set { _cpuProgress = value; OnPropertyChanged(); }
        }

        public string LastCheck
        {
            get => _lastCheck;
            set { _lastCheck = value; OnPropertyChanged(); }
        }

        public ICommand CheckUpdatesCommand { get; }
        public ICommand UpdateGpuCommand { get; }
        public ICommand UpdateCpuCommand { get; }
        public ICommand ViewReleaseNotesCommand { get; }

        public UpdateViewModel(MinerUpdateService updateService, MainViewModel mainViewModel)
        {
            _updateService = updateService;
            _mainViewModel = mainViewModel;

            CheckUpdatesCommand = new RelayCommand(async () => await CheckUpdatesAsync(), () => !IsChecking);
            UpdateGpuCommand = new RelayCommand(async () => await UpdateGpuAsync(), () => GpuUpdateAvailable && !IsUpdatingGpu);
            UpdateCpuCommand = new RelayCommand(async () => await UpdateCpuAsync(), () => CpuUpdateAvailable && !IsUpdatingCpu);
            ViewReleaseNotesCommand = new RelayCommand(async () => { /* TODO: show release notes dialog */ await Task.CompletedTask; });
        }

        public async Task CheckUpdatesAsync()
        {
            IsChecking = true;
            GpuStatus = "Checking...";
            CpuStatus = "Checking...";
            
            try
            {
                var info = await _updateService.CheckForUpdatesAsync();
                
                if (info?.Error != null)
                {
                    GpuStatus = $"Error: {info.Error}";
                    CpuStatus = $"Error: {info.Error}";
                    return;
                }

                if (info.Peakminer != null)
                {
                    GpuCurrentVersion = info.Peakminer.CurrentVersion;
                    GpuLatestVersion = info.Peakminer.LatestVersion;
                    GpuUpdateAvailable = info.Peakminer.UpdateAvailable;
                    GpuReleaseNotes = info.Peakminer.ReleaseNotes ?? string.Empty;
                    GpuPublishedAt = info.Peakminer.PublishedAt;
                    
                    GpuStatus = info.Peakminer.UpdateAvailable 
                        ? $"Update available: {info.Peakminer.LatestVersion}" 
                        : "Up to date";
                }

                if (info.Xmrig != null)
                {
                    CpuCurrentVersion = info.Xmrig.CurrentVersion;
                    CpuLatestVersion = info.Xmrig.LatestVersion;
                    CpuUpdateAvailable = info.Xmrig.UpdateAvailable;
                    CpuReleaseNotes = info.Xmrig.ReleaseNotes ?? string.Empty;
                    CpuPublishedAt = info.Xmrig.PublishedAt;
                    
                    CpuStatus = info.Xmrig.UpdateAvailable 
                        ? $"Update available: {info.Xmrig.LatestVersion}" 
                        : "Up to date";
                }

                LastCheck = DateTime.Now.ToString("HH:mm:ss");
            }
            catch (Exception ex)
            {
                GpuStatus = $"Error: {ex.Message}";
                CpuStatus = $"Error: {ex.Message}";
            }
            finally
            {
                IsChecking = false;
            }
        }

        public async Task UpdateGpuAsync()
        {
            IsUpdatingGpu = true;
            GpuProgress = "Downloading...";
            GpuStatus = "Updating...";

            try
            {
                var result = await _updateService.UpdateMinerAsync("peakminer");
                
                if (result.Success)
                {
                    GpuProgress = "Complete";
                    GpuStatus = $"Updated to {result.Version}";
                    GpuCurrentVersion = result.Version;
                    GpuUpdateAvailable = false;
                    
                    // Refresh main view model
                    await _mainViewModel.GpuMiner.RefreshAsync();
                }
                else
                {
                    GpuProgress = "Failed";
                    GpuStatus = $"Failed: {result.Error}";
                }
            }
            catch (Exception ex)
            {
                GpuProgress = "Error";
                GpuStatus = $"Error: {ex.Message}";
            }
            finally
            {
                IsUpdatingGpu = false;
                ((RelayCommand)UpdateGpuCommand).RaiseCanExecuteChanged();
            }
        }

        public async Task UpdateCpuAsync()
        {
            IsUpdatingCpu = true;
            CpuProgress = "Downloading...";
            CpuStatus = "Updating...";

            try
            {
                var result = await _updateService.UpdateMinerAsync("xmrig");
                
                if (result.Success)
                {
                    CpuProgress = "Complete";
                    CpuStatus = $"Updated to {result.Version}";
                    CpuCurrentVersion = result.Version;
                    CpuUpdateAvailable = false;
                    
                    // Refresh main view model
                    await _mainViewModel.CpuMiner.RefreshAsync();
                }
                else
                {
                    CpuProgress = "Failed";
                    CpuStatus = $"Failed: {result.Error}";
                }
            }
            catch (Exception ex)
            {
                CpuProgress = "Error";
                CpuStatus = $"Error: {ex.Message}";
            }
            finally
            {
                IsUpdatingCpu = false;
                ((RelayCommand)UpdateCpuCommand).RaiseCanExecuteChanged();
            }
        }

        public event PropertyChangedEventHandler? PropertyChanged;
        protected virtual void OnPropertyChanged([CallerMemberName] string? propertyName = null)
        {
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(propertyName));
        }
    }
}