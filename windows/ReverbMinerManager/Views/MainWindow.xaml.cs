using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Forms;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using ReverbMinerManager.ViewModels;
using ReverbMinerManager.Converters;
using ReverbMinerManager.Services;
using ReverbMinerManager.Models;
using Drawing = System.Drawing;
using Media = System.Windows.Media;
using Forms = System.Windows.Forms;

namespace ReverbMinerManager.Views
{
    public partial class MainWindow : Window
    {
        private readonly MainViewModel _viewModel;
        private readonly NssmService _nssmService;
        private readonly Services.AutoPauseService _autoPause;
        private Forms.NotifyIcon _trayIcon;
        private bool _isMinimizedToTray = false;
        private bool _micaApplied = false;
        private bool _warmUpForTray = false;
        private double _centeredLeft = 0;
        private double _centeredTop = 0;

        // ── Windows 11 visuals via DWM ────────────────────────────────────
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 19; // Win10 1809+
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE_21H1 = 20;
        private const int DWMWA_SYSTEMBACKDROP_TYPE = 38; // Win11 22523+
        private const int DWMSBT_MAINWINDOW = 2; // Mica
        private const int DWMWA_MICA_EFFECT = 1029; // legacy, pre-22523

        private enum DWM_WINDOW_CORNER_PREFERENCE
        {
            DWMWCP_DEFAULT = 0,
            DWMWCP_DONOTROUND = 1,
            DWMWCP_ROUND = 2,
            DWMWCP_ROUNDSMALL = 3
        }

        // HRESULT-returning on purpose: a rejected attribute is a normal
        // outcome on older Windows, not an exception that should abort the
        // rest of the chrome setup.
        [DllImport("dwmapi.dll", CharSet = CharSet.Unicode)]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int pvAttribute, uint cbAttribute);

        [DllImport("dwmapi.dll")]
        private static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd, ref MARGINS margins);

        [StructLayout(LayoutKind.Sequential)]
        private struct MARGINS
        {
            public int cxLeftWidth;
            public int cxRightWidth;
            public int cyTopHeight;
            public int cyBottomHeight;
        }

        private static bool TrySetDwm(IntPtr hwnd, int attribute, int value)
        {
            try
            {
                return DwmSetWindowAttribute(hwnd, attribute, ref value, sizeof(int)) == 0;
            }
            catch
            {
                return false;
            }
        }

        private void ApplyWindowChrome()
        {
            try
            {
                var helper = new WindowInteropHelper(this);
                helper.EnsureHandle();
                var hwnd = helper.Handle;

                // Rounded corners (Windows 11). Older builds ignore this.
                TrySetDwm(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                    (int)DWM_WINDOW_CORNER_PREFERENCE.DWMWCP_ROUND);

                // Immersive dark title bar. 19 covers Win10 1809+, 20 covers
                // 21H1+; trying both is what makes the title bar dark on every
                // supported build.
                TrySetDwm(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1);
                TrySetDwm(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_21H1, 1);

                // Mica needs two things: the frame extended into the client
                // area, and a supported backdrop attribute. The old code only
                // set the attribute, so the 85%-opaque shell had nothing behind
                // it and the backdrop never appeared.
                bool mica = false;
                var build = Environment.OSVersion.Version.Build;
                if (build >= 22000)
                {
                    var margins = new MARGINS
                    {
                        cxLeftWidth = -1,
                        cxRightWidth = -1,
                        cyTopHeight = -1,
                        cyBottomHeight = -1
                    };
                    var extended = DwmExtendFrameIntoClientArea(hwnd, ref margins) == 0;
                    if (extended)
                    {
                        mica = build >= 22621
                            ? TrySetDwm(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, DWMSBT_MAINWINDOW)
                            : TrySetDwm(hwnd, DWMWA_MICA_EFFECT, 1);
                    }
                }

                _micaApplied = mica;
                if (!mica)
                {
                    // Windows 10, or DWM rejected the material. Drop the
                    // translucency so the solid shell is intentional.
                    RootShell.Background = (Media.Brush)FindResource("AppBackgroundSolidBrush");
                }
            }
            catch
            {
                _micaApplied = false;
                RootShell.Background = (Media.Brush)FindResource("AppBackgroundSolidBrush");
            }
        }

        private Process? _gpuMinerProcess;
        private Process? _cpuMinerProcess;
        private readonly object _gpuLogLock = new();
        private readonly object _cpuLogLock = new();
        private string _gpuLogBuffer = "";
        private string _cpuLogBuffer = "";
        private bool _autoScrollGpu = true;
        private bool _autoScrollCpu = true;

        public MainWindow()
        {
            Services.AutoPauseService.Log("MainWindow ctor");
            InitializeComponent();

            ApplyWindowChrome();

            // Load embedded window icon
            try
            {
                var assembly = System.Reflection.Assembly.GetExecutingAssembly();
                using var iconStream = assembly.GetManifestResourceStream("ReverbMinerManager.reverbminer.ico");
                if (iconStream != null)
                    this.Icon = System.Windows.Media.Imaging.BitmapFrame.Create(iconStream);
            }
            catch { }

            _viewModel = (MainViewModel)DataContext;
            _nssmService = new NssmService();

            // Auto-pause policy owner, held for the window's lifetime so the
            // "we paused this" claim survives every refresh tick.
            _autoPause = new Services.AutoPauseService(new Services.NssmService());

            Loaded += MainWindow_Loaded;
            Closed += MainWindow_Closed;
            StateChanged += Window_StateChanged;
            Closing += Window_Closing;

            InitializeTrayIcon();

            // Start minimized to tray when launched with /tray flag.
            //
            // The window must complete one layout and render pass before it is
            // hidden. Hiding it first (the old BeginInvoke at Normal priority
            // ran before WPF's Render/Loaded pass) left the visual tree
            // unrealized, so the first tray restore showed a blank white client
            // area for about a second while WPF built the dashboard. Park the
            // window off-screen and out of the taskbar for that one frame,
            // then hide it with the normal centered position restored.
            var app = (App)System.Windows.Application.Current;
            if (app.StartMinimizedToTray)
            {
                _warmUpForTray = true;
                WindowStartupLocation = WindowStartupLocation.Manual;
                ShowInTaskbar = false;
                var area = SystemParameters.WorkArea;
                _centeredLeft = area.Left + Math.Max(0, (area.Width - Width) / 2);
                _centeredTop = area.Top + Math.Max(0, (area.Height - Height) / 2);
                Left = area.Left - Width - 100;
                Top = area.Top - Height - 100;
                ContentRendered += (s, e) => FinishTrayWarmUp();
                Loaded += (s, e) =>
                {
                    if (!_warmUpForTray) return;
                    // Safety net in case an off-screen window never raises
                    // ContentRendered: still hide to the tray shortly after
                    // load instead of staying parked off-screen.
                    var fallback = new System.Windows.Threading.DispatcherTimer
                    {
                        Interval = TimeSpan.FromMilliseconds(1500)
                    };
                    fallback.Tick += (ts, te) =>
                    {
                        fallback.Stop();
                        FinishTrayWarmUp();
                    };
                    fallback.Start();
                };
            }

            InitializeTerminalCapture();

            // Start the refresh + auto-pause clock HERE, not only in Loaded:
            // the policy clock must not depend on the window being shown (a
            // /tray launch hides it again right after the first rendered
            // frame). Measured 2026-12-02: with the clock owned by Loaded, not
            // one /slots probe reached llama-server while a completion was
            // running.
            StartPolicyLoop();
        }

        private void StartPolicyLoop()
        {
            Services.AutoPauseService.Log("policy loop started (10 s clock) ports=" +
                string.Join(",", Services.AppSettings.Current.InferencePorts));
            var timer = new System.Windows.Threading.DispatcherTimer
            {
                Interval = TimeSpan.FromSeconds(10)
            };
            timer.Tick += async (s, e) =>
            {
                Services.AutoPauseService.Log("tick");
                await _viewModel.RefreshAllAsync();

                // Auto-pause policy (2026-12-02). ONE timer on purpose: the
                // policy rides the refresh tick instead of adding a second
                // clock that could disagree with it. Pause/resume goes through
                // NssmService, i.e. the miner's own control API first and a
                // service stop only as the fallback - never a third mechanism.
                await _autoPause.TickAsync();
                UpdateAutoPauseChip();
            };
            timer.Start();
            UpdateAutoPauseChip();
        }

        /// <summary>
        /// Finish the /tray start after the off-screen warm-up frame: put the
        /// window back at its centered position, restore the taskbar entry,
        /// and hide it to the tray. Safe to call more than once.
        /// </summary>
        private void FinishTrayWarmUp()
        {
            if (!_warmUpForTray) return;
            _warmUpForTray = false;
            Left = _centeredLeft;
            Top = _centeredTop;
            ShowInTaskbar = true;
            Services.AutoPauseService.Log("tray warm-up rendered");
            MinimizeToTray();
        }

        /// <summary>
        /// One glanceable state for the auto-pause policy: off / watching /
        /// paused-by-a-game-or-llama. The chip and the tray tooltip share the
        /// same text so the two never disagree.
        /// </summary>
        private void UpdateAutoPauseChip()
        {
            try
            {
                var settings = Services.AppSettings.Current;
                string text;
                Media.Brush dot;
                if (!settings.AutoPauseEnabled)
                {
                    text = "Auto-pause off";
                    dot = (Media.Brush)FindResource("TextMutedBrush");
                }
                else if (_autoPause.PausedByUs)
                {
                    text = "Miner paused · " + _autoPause.LastReason;
                    dot = (Media.Brush)FindResource("WarningBrush");
                }
                else
                {
                    text = "Auto-pause on";
                    dot = (Media.Brush)FindResource("SuccessBrush");
                }

                AutoPauseText.Text = text;
                AutoPauseDot.Fill = dot;
                AutoPauseText.Foreground = dot;
                AutoPauseChip.ToolTip = text + "\nGame detection: " +
                    (settings.AutoPauseOnGame ? "on" : "off") +
                    " · inference ports: " +
                    (settings.InferencePorts.Count == 0
                        ? "none"
                        : string.Join(",", settings.InferencePorts)) +
                    " · idle delay: " + settings.AutoPauseIdleSeconds + "s" +
                    "\nClick to toggle auto-pause.";
                if (_trayIcon != null) _trayIcon.Text = "Reverb Miner Manager\n" + text;
            }
            catch
            {
                // The dashboard must not fail because a chip could not update.
            }
        }

        private async void AutoPauseChip_Click(object sender, MouseButtonEventArgs e)
        {
            var settings = AppSettings.Current;
            settings.AutoPauseEnabled = !settings.AutoPauseEnabled;
            try
            {
                var saved = AppSettings.Save();
                AutoPauseService.Log("auto-pause toggled " + (settings.AutoPauseEnabled ? "on" : "off") + " saved=" + saved);
            }
            catch (Exception ex)
            {
                AutoPauseService.Log("auto-pause save failed: " + ex.Message);
            }
            UpdateAutoPauseChip();
            await _autoPause.TickAsync();
            UpdateAutoPauseChip();
        }

        private async void MainWindow_Loaded(object sender, RoutedEventArgs e)
        {
            // Initial refresh. The policy clock is already running (ctor).
            await _viewModel.RefreshAllAsync();

            // Update terminal status from service status
            UpdateTerminalStatusFromServices();
        }

        private void MainWindow_Closed(object? sender, EventArgs e)
        {
            _autoPause.Dispose();
            _viewModel.Dispose();
            CleanupTrayIcon();
            StopMinerLogCapture();
        }

        private void Window_StateChanged(object? sender, EventArgs e)
        {
            if (WindowState == WindowState.Minimized && !_isMinimizedToTray)
            {
                MinimizeToTray();
            }
        }

        private void Window_Closing(object? sender, System.ComponentModel.CancelEventArgs e)
        {
            try
            {
                // If user clicks X, minimize to tray instead of closing.
                // Guard against null/disposed view model during App shutdown.
                if (!_isMinimizedToTray && _viewModel is { IsDisposed: false })
                {
                    e.Cancel = true;
                    MinimizeToTray();
                }
            }
            catch
            {
                // Never let a close handler block or crash shutdown.
            }
        }

        #region System Tray

        private void InitializeTrayIcon()
        {
            _trayIcon = new Forms.NotifyIcon
            {
                Icon = CreateTrayIcon(),
                Visible = true,
                Text = "Reverb Miner Manager",
                ContextMenuStrip = CreateTrayContextMenu()
            };

            _trayIcon.DoubleClick += (s, e) => RestoreFromTray();
            _trayIcon.MouseClick += (s, e) =>
            {
                if (e.Button == Forms.MouseButtons.Left)
                    RestoreFromTray();
            };
        }

        private Drawing.Icon CreateTrayIcon()
        {
            // Create a simple icon programmatically
            var bitmap = new Drawing.Bitmap(32, 32);
            using (var g = Drawing.Graphics.FromImage(bitmap))
            {
                g.Clear(Drawing.Color.FromArgb(11, 13, 18)); // #0B0D12
                // Draw a simple miner icon - diamond shape
                using (var brush = new Drawing.SolidBrush(Drawing.Color.FromArgb(124, 156, 255))) // #7C9CFF
                {
                    var points = new[]
                    {
                        new Drawing.Point(16, 4),
                        new Drawing.Point(28, 16),
                        new Drawing.Point(16, 28),
                        new Drawing.Point(4, 16)
                    };
                    g.FillPolygon(brush, points);
                }
            }
            return Drawing.Icon.FromHandle(bitmap.GetHicon());
        }

        private Forms.ContextMenuStrip CreateTrayContextMenu()
        {
            var menu = new Forms.ContextMenuStrip();

            var showItem = new Forms.ToolStripMenuItem("Show Dashboard", null, (s, e) => RestoreFromTray());
            var sep1 = new Forms.ToolStripSeparator();

            var startGpuItem = new Forms.ToolStripMenuItem("Start GPU Miner", null, async (s, e) => await StartGpuMinerAsync());
            var stopGpuItem = new Forms.ToolStripMenuItem("Stop GPU Miner", null, async (s, e) => await StopGpuMinerAsync());
            var startCpuItem = new Forms.ToolStripMenuItem("Start CPU Miner", null, async (s, e) => await StartCpuMinerAsync());
            var stopCpuItem = new Forms.ToolStripMenuItem("Stop CPU Miner", null, async (s, e) => await StopCpuMinerAsync());

            var sep2 = new Forms.ToolStripSeparator();
            var exitItem = new Forms.ToolStripMenuItem("Exit", null, (s, e) =>
            {
                _isMinimizedToTray = false;
                System.Windows.Application.Current.Shutdown();
            });

            menu.Items.AddRange(new Forms.ToolStripItem[]
            {
                showItem, sep1,
                startGpuItem, stopGpuItem,
                startCpuItem, stopCpuItem,
                sep2, exitItem
            });

            return menu;
        }

        private void MinimizeToTray()
        {
            _isMinimizedToTray = true;
            Hide();
            _trayIcon.Visible = true;
            _trayIcon.ShowBalloonTip(1000, "Reverb Miner Manager", "Running in background. Double-click to restore.", Forms.ToolTipIcon.Info);
        }

        private void RestoreFromTray()
        {
            _isMinimizedToTray = false;
            Show();
            WindowState = WindowState.Normal;
            Activate();
            _trayIcon.Visible = false;
        }

        private void CleanupTrayIcon()
        {
            if (_trayIcon != null)
            {
                _trayIcon.Visible = false;
                _trayIcon.Dispose();
                _trayIcon = null!;
            }
        }

        #endregion

        #region Miner Log Capture

        private void InitializeTerminalCapture()
        {
            // We'll capture output from the NSSM-managed services by polling the log files
            // or by starting our own process wrappers for live output
            Task.Run(async () => await PollMinerLogsAsync());
        }

        private async Task PollMinerLogsAsync()
        {
            while (!_viewModel.IsDisposed)
            {
                try
                {
                    await UpdateGpuMinerLogAsync();
                    await UpdateCpuMinerLogAsync();
                    UpdateTerminalStatusFromServices();
                }
                catch { }

                await Task.Delay(2000);
            }
        }

        /// <summary>
        /// Resolve the newest miner log without assuming a user name or drive.
        /// The configured directory wins; otherwise standard per-user
        /// application-data locations are checked.
        /// </summary>
        private static string? ResolveLatestLog(
            string configuredFile, string configuredDirectory,
            string vendorFolder, string minerFolder, string logName)
        {
            // An exact path wins: it is the only setting that can name a log
            // written by `--log-file` outside the miner's own directory.
            try
            {
                if (!string.IsNullOrWhiteSpace(configuredFile) && File.Exists(configuredFile))
                    return configuredFile;
            }
            catch { }

            var configured = FindNewestLog(configuredDirectory, logName);
            if (configured != null) return configured;

            // The miner's own directory, then one level down (a versioned
            // staging folder is common: C:\miners\2.22.1\).
            var beside = FindNewestLog(AppSettings.Current.MinerDirectory, logName);
            if (beside != null) return beside;

            foreach (var root in new[]
            {
                Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)
            })
            {
                if (string.IsNullOrEmpty(root)) continue;
                var found = FindNewestLog(Path.Combine(root, vendorFolder, "miners", minerFolder), logName);
                if (found != null) return found;
            }

            return null;
        }

        private static string? FindNewestLog(string directory, string logName)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(directory) || !Directory.Exists(directory)) return null;

                var direct = Directory.GetFiles(directory, logName, SearchOption.TopDirectoryOnly)
                    .FirstOrDefault();
                if (direct != null && File.Exists(direct)) return direct;

                var latest = new DirectoryInfo(directory).GetDirectories()
                    .OrderByDescending(d => d.LastWriteTime)
                    .FirstOrDefault();
                return latest?.GetFiles("*.log").FirstOrDefault()?.FullName;
                // NOTE: one level down only. Recursing here would walk a
                // staging tree full of old releases and pick a stale log.
            }
            catch
            {
                return null;
            }
        }

        /// <summary>
        /// Read a log the miner is still writing. File.ReadAllLinesAsync opens
        /// with FileShare.Read, which conflicts with the writer's handle and
        /// leaves the terminal on its placeholder; the miner keeps the file
        /// open, so the reader must allow write sharing too.
        /// </summary>
        private static async Task<string[]> ReadSharedLinesAsync(string path)
        {
            using var stream = new FileStream(
                path, FileMode.Open, FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete, 4096,
                FileOptions.Asynchronous | FileOptions.SequentialScan);
            using var reader = new StreamReader(stream);
            var lines = new List<string>();
            string? line;
            while ((line = await reader.ReadLineAsync()) != null)
            {
                lines.Add(line);
            }
            return lines.ToArray();
        }

        private async Task UpdateGpuMinerLogAsync()
        {
            try
            {
                var logPath = ResolveLatestLog(
                    AppSettings.Current.GpuLogFile, AppSettings.Current.GpuLogDirectory,
                    "Kryptex", "peakminer", "peakminer.log");

                if (logPath != null && File.Exists(logPath))
                {
                    var lines = await ReadSharedLinesAsync(logPath);
                    var recent = lines.Length > 50 ? lines[^50..] : lines;
                    var text = string.Join(Environment.NewLine, recent);

                    lock (_gpuLogLock)
                    {
                        _gpuLogBuffer = text;
                    }

                    Dispatcher.Invoke(() =>
                    {
                        GpuTerminalOutput.Text = _gpuLogBuffer;
                        if (_autoScrollGpu)
                            GpuTerminalScroll.ScrollToBottom();
                    });
                }
                else
                {
                    Dispatcher.Invoke(() =>
                    {
                        GpuTerminalOutput.Text = "[Monitoring GPU miner via NSSM service...]\n" +
                            $"Service: {_viewModel.GpuMiner.ServiceStatus.Status}\n" +
                            $"API: {(_viewModel.GpuMiner.ApiResult.Ok ? "Connected" : "Disconnected")}\n" +
                            $"Hashrate: {_viewModel.GpuMiner.Hashrate1m}\n" +
                            $"Accepted: {_viewModel.GpuMiner.AcceptedShares} | Rejected: {_viewModel.GpuMiner.RejectedShares}";
                    });
                }
            }
            catch { }
        }

        private async Task UpdateCpuMinerLogAsync()
        {
            try
            {
                var logPath = ResolveLatestLog(
                    AppSettings.Current.CpuLogFile, AppSettings.Current.CpuLogDirectory,
                    "Kryptex", "xmrig", "xmrig.log");

                if (logPath != null && File.Exists(logPath))
                {
                    var lines = await ReadSharedLinesAsync(logPath);
                    var recent = lines.Length > 50 ? lines[^50..] : lines;
                    var text = string.Join(Environment.NewLine, recent);

                    lock (_cpuLogLock)
                    {
                        _cpuLogBuffer = text;
                    }

                    Dispatcher.Invoke(() =>
                    {
                        CpuTerminalOutput.Text = _cpuLogBuffer;
                        if (_autoScrollCpu)
                            CpuTerminalScroll.ScrollToBottom();
                    });
                }
                else
                {
                    Dispatcher.Invoke(() =>
                    {
                        CpuTerminalOutput.Text = "[Monitoring CPU miner via NSSM service...]\n" +
                            $"Service: {_viewModel.CpuMiner.ServiceStatus.Status}\n" +
                            $"API: {(_viewModel.CpuMiner.ApiResult.Ok ? "Connected" : "Disconnected")}\n" +
                            $"Hashrate: {_viewModel.CpuMiner.Hashrate1m}\n" +
                            $"Accepted: {_viewModel.CpuMiner.AcceptedShares} | Rejected: {_viewModel.CpuMiner.RejectedShares}";
                    });
                }
            }
            catch { }
        }

        private void UpdateTerminalStatusFromServices()
        {
            Dispatcher.Invoke(() =>
            {
                var gpuRunning = _viewModel.GpuMiner.IsRunning;
                GpuTerminalStatus.Text = gpuRunning ? "\u2713 Running" : "\u2717 Stopped";
                GpuTerminalStatus.Foreground = gpuRunning ?
                    new SolidColorBrush(Media.Color.FromRgb(0x45, 0xD6, 0x9A)) :
                    new SolidColorBrush(Media.Color.FromRgb(0xFF, 0x7A, 0x7A));

                var cpuRunning = _viewModel.CpuMiner.IsRunning;
                CpuTerminalStatus.Text = cpuRunning ? "\u2713 Running" : "\u2717 Stopped";
                CpuTerminalStatus.Foreground = cpuRunning ?
                    new SolidColorBrush(Media.Color.FromRgb(0x45, 0xD6, 0x9A)) :
                    new SolidColorBrush(Media.Color.FromRgb(0xFF, 0x7A, 0x7A));
            });
        }

        private void StopMinerLogCapture()
        {
            // Cleanup handled by IsDisposed check
        }

        #endregion

        #region Terminal UI Events

        private void TerminalToggle_Checked(object sender, RoutedEventArgs e)
        {
            TerminalPanel.Visibility = Visibility.Visible;
            TerminalPanel.Height = 300;
            TerminalToggleBtn.Content = "Close logs";
        }

        private void TerminalToggle_Unchecked(object sender, RoutedEventArgs e)
        {
            TerminalPanel.Visibility = Visibility.Collapsed;
            TerminalPanel.Height = 0;
            TerminalToggleBtn.Content = "Terminals";
        }

        private void GpuTerminalClear_Click(object sender, RoutedEventArgs e)
        {
            lock (_gpuLogLock)
            {
                _gpuLogBuffer = "";
            }
            GpuTerminalOutput.Text = "";
        }

        private void CpuTerminalClear_Click(object sender, RoutedEventArgs e)
        {
            lock (_cpuLogLock)
            {
                _cpuLogBuffer = "";
            }
            CpuTerminalOutput.Text = "";
        }

        private void GpuTerminalScrollToBottom_Click(object sender, RoutedEventArgs e)
        {
            GpuTerminalScroll.ScrollToBottom();
            _autoScrollGpu = true;
        }

        private void CpuTerminalScrollToBottom_Click(object sender, RoutedEventArgs e)
        {
            CpuTerminalScroll.ScrollToBottom();
            _autoScrollCpu = true;
        }

        private void GpuTerminalScroll_ScrollChanged(object sender, ScrollChangedEventArgs e)
        {
            _autoScrollGpu = e.VerticalOffset >= e.ExtentHeight - e.ViewportHeight - 10;
        }

        private void CpuTerminalScroll_ScrollChanged(object sender, ScrollChangedEventArgs e)
        {
            _autoScrollCpu = e.VerticalOffset >= e.ExtentHeight - e.ViewportHeight - 10;
        }

        #endregion

        #region Tray Menu Actions

        private async Task StartGpuMinerAsync()
        {
            await _nssmService.StartGpuMinerAsync();
            await _viewModel.GpuMiner.RefreshAsync();
            UpdateTerminalStatusFromServices();
        }

        private async Task StopGpuMinerAsync()
        {
            await _nssmService.StopGpuMinerAsync();
            await _viewModel.GpuMiner.RefreshAsync();
            UpdateTerminalStatusFromServices();
        }

        private async Task StartCpuMinerAsync()
        {
            await _nssmService.StartCpuMinerAsync();
            await _viewModel.CpuMiner.RefreshAsync();
            UpdateTerminalStatusFromServices();
        }

        private async Task StopCpuMinerAsync()
        {
            await _nssmService.StopCpuMinerAsync();
            await _viewModel.CpuMiner.RefreshAsync();
            UpdateTerminalStatusFromServices();
        }

        #endregion
    }
}
