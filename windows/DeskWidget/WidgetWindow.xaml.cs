using System;
using System.Collections.ObjectModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Threading;
using DeskWidget.Services;

namespace DeskWidget
{
    public partial class WidgetWindow : Window
    {
        private readonly WidgetConfig _cfg;
        private readonly MinerPoller _minerPoller = new();
        private readonly AiPoller _aiPoller = new();
        private readonly ObservableCollection<MinerRow> _rows = new();
        private readonly DispatcherTimer _timer;
        private readonly CancellationTokenSource _cts = new();
        private DateTime _configChecked = DateTime.UtcNow;

        [DllImport("user32.dll")] private static extern IntPtr FindWindow(string cls, string title);
        [DllImport("user32.dll")] private static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string cls, string title);
        [DllImport("user32.dll")] private static extern IntPtr SendMessage(IntPtr hwnd, int msg, IntPtr wp, IntPtr lp);
        [DllImport("user32.dll")] private static extern IntPtr SetParent(IntPtr child, IntPtr parent);
        [DllImport("user32.dll", SetLastError = true)] private static extern int SetWindowLong(IntPtr hwnd, int index, int value);
        [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr hwnd, int index);

        public WidgetWindow()
        {
            InitializeComponent();
            _cfg = WidgetConfig.Load();
            MinerList.ItemsSource = _rows;
            Opacity = _cfg.Opacity;

            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(_cfg.PollSeconds) };
            _timer.Tick += async (_, _) => await RefreshAsync();
        }

        private async void WindowLoaded(object sender, RoutedEventArgs e) { }

        protected override void OnSourceInitialized(EventArgs e)
        {
            base.OnSourceInitialized(e);
            var hwnd = new WindowInteropHelper(this).Handle;

            // Embed on the desktop background (WorkerW) so the widget lives
            // behind every window, like a desktop gadget. Fall back to a
            // non-topmost window when the WorkerW trick is unavailable.
            try
            {
                IntPtr progman = FindWindow("Progman", null);
                SendMessage(progman, 0x052C, new IntPtr(0xD), new IntPtr(0x1));
                IntPtr workerw = IntPtr.Zero;
                IntPtr enumHwnd = FindWindowEx(IntPtr.Zero, IntPtr.Zero, null, null);
                while (enumHwnd != IntPtr.Zero)
                {
                    IntPtr defView = FindWindowEx(enumHwnd, IntPtr.Zero, "SHELLDLL_DefView", null);
                    if (defView != IntPtr.Zero)
                        workerw = FindWindowEx(IntPtr.Zero, IntPtr.Zero, "WorkerW", null);
                    enumHwnd = FindWindowEx(IntPtr.Zero, enumHwnd, null, null);
                }
                if (workerw != IntPtr.Zero) SetParent(hwnd, workerw);
            }
            catch { /* keep as normal window */ }

            if (_cfg.ClickThrough)
            {
                int ex = GetWindowLong(hwnd, -20);
                SetWindowLong(hwnd, -20, (int)(ex | 0x80000080)); // WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            }

            _timer.Start();
            _ = RefreshAsync();
        }

        protected override void OnContentRendered(EventArgs e)
        {
            base.OnContentRendered(e);
            PositionOnScreen();
        }

        private void PositionOnScreen()
        {
            var wa = SystemParameters.WorkArea;
            double margin = 24;
            double x = _cfg.Corner switch
            {
                "BottomLeft" => wa.Left + margin,
                "TopRight" => wa.Right - Width - margin,
                "TopLeft" => wa.Left + margin,
                _ => wa.Right - Width - margin,
            };
            double y = _cfg.Corner is "TopRight" or "TopLeft"
                ? wa.Top + margin
                : wa.Bottom - Height - margin;
            Left = x; Top = y;
        }

        private async Task RefreshAsync()
        {
            try
            {
                // Hot-reload the config when the file changes on disk.
                if ((DateTime.UtcNow - _configChecked).TotalSeconds > 30)
                {
                    _configChecked = DateTime.UtcNow;
                    var fresh = WidgetConfig.Load();
                    // Only the display config is swapped; pollers keep their pools.
                    CopyDisplayFields(fresh);
                }

                var rows = await _minerPoller.PollAsync(_cfg.Fleet, _cfg.GpuApiPath, _cts.Token);
                Dispatcher.Invoke(() =>
                {
                    _rows.Clear();
                    foreach (var r in rows) _rows.Add(r);
                });

                var ai = await _aiPoller.PollAsync(_cfg, _cts.Token);
                Log($"rows={string.Join(";", rows.Select(r => $"{r.Label}:{r.State}:{r.Hashrate}:{r.Power}:{r.Temp}"))} ai={ai}");
                Dispatcher.Invoke(() =>
                {
                    AiText.Text = ai;
                    AiBorder.Visibility = string.IsNullOrWhiteSpace(ai)
                        ? Visibility.Collapsed : Visibility.Visible;
                    ClockText.Text = DateTime.Now.ToString("HH:mm");
                });
            }
            catch (Exception ex) { Log($"tick failed: {ex.Message}"); }
        }

        /// <summary>Append-only poll log under %TEMP%\DeskWidget (rotates at 256 KB).
        /// Lets the widget be verified headlessly over ssh.</summary>
        private static void Log(string line)
        {
            try
            {
                var dir = Path.Combine(Path.GetTempPath(), "DeskWidget");
                Directory.CreateDirectory(dir);
                var path = Path.Combine(dir, "poll.log");
                if (File.Exists(path) && new FileInfo(path).Length > 256 * 1024)
                    File.Delete(path);
                File.AppendAllText(path, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {line}{Environment.NewLine}");
            }
            catch { }
        }

        private void CopyDisplayFields(WidgetConfig fresh)
        {
            _cfg.Corner = fresh.Corner;
            _cfg.ClickThrough = fresh.ClickThrough;
            _cfg.Fleet = fresh.Fleet;
            _cfg.GpuApiPath = fresh.GpuApiPath;
            _cfg.InferencePorts = fresh.InferencePorts;
            _cfg.InferenceHosts = fresh.InferenceHosts;
            _cfg.RouterUrl = fresh.RouterUrl;
            _cfg.RouterTokenFile = fresh.RouterTokenFile;
            _cfg.RouterTokenEnv = fresh.RouterTokenEnv;
        }

        protected override void OnClosed(EventArgs e)
        {
            _cts.Cancel();
            _timer.Stop();
            _minerPoller.Dispose();
            _aiPoller.Dispose();
            base.OnClosed(e);
        }
    }
}
