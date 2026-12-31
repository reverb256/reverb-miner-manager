using System;
using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Threading;
using DeskWidget.Services;
using Ellipse = System.Windows.Shapes.Ellipse;

namespace DeskWidget
{
    public partial class WidgetWindow : Window
    {
        private readonly WidgetConfig _cfg;
        private readonly MinerPoller _minerPoller = new();
        private readonly AiPoller _aiPoller = new();
        private readonly ObservableCollection<MinerRow> _rows = new();
        private readonly DispatcherTimer _timer;
        private readonly DispatcherTimer _uiTimer;
        private readonly CancellationTokenSource _cts = new();
        private DateTime _configChecked = DateTime.UtcNow;
        private DateTime _lastPollUtc = DateTime.MinValue;
        private bool _everPolled;
        private bool _pulsing;
        private IntPtr _hwnd = IntPtr.Zero;

        private const int GWL_EXSTYLE = -20;
        private const int WS_EX_TRANSPARENT = 0x00000020;
        private const int WS_EX_TOOLWINDOW = 0x00000080;
        private const int WS_EX_NOACTIVATE = 0x08000000;
        private const uint SWP_NOSIZE = 0x0001;
        private const uint SWP_NOMOVE = 0x0002;
        private const uint SWP_NOZORDER = 0x0004;
        private const uint SWP_NOACTIVATE = 0x0010;
        private const uint SWP_FRAMECHANGED = 0x0020;
        private const double TempAlarmC = 80.0;

        [DllImport("user32.dll", SetLastError = true)]
        private static extern int SetWindowLong(IntPtr hwnd, int index, int value);
        [DllImport("user32.dll")]
        private static extern int GetWindowLong(IntPtr hwnd, int index);
        [DllImport("user32.dll")]
        private static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y,
            int cx, int cy, uint flags);

        public WidgetWindow()
        {
            InitializeComponent();
            _cfg = WidgetConfig.Load();
            MinerList.ItemsSource = _rows;
            Opacity = _cfg.Opacity;
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(_cfg.PollSeconds) };
            _timer.Tick += async (_, _) => await RefreshAsync();
            _uiTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
            _uiTimer.Tick += (_, _) => UpdateClockAndAge();
        }

        protected override void OnSourceInitialized(EventArgs e)
        {
            base.OnSourceInitialized(e);
            _hwnd = new WindowInteropHelper(this).Handle;
            ApplyExtendedStyles();
            _timer.Start();
            _uiTimer.Start();
            UpdateClockAndAge();
            _ = RefreshAsync();
        }

        protected override void OnContentRendered(EventArgs e)
        {
            base.OnContentRendered(e);
            PositionOnScreen();
        }

        /// <summary>
        /// Keep the widget out of Alt-Tab. Click-through mode adds transparent
        /// and no-activate; normal mode keeps mouse input so the card can drag.
        /// </summary>
        private void ApplyExtendedStyles()
        {
            if (_hwnd == IntPtr.Zero) return;
            int ex = GetWindowLong(_hwnd, GWL_EXSTYLE);
            ex |= WS_EX_TOOLWINDOW;
            if (_cfg.ClickThrough)
                ex |= WS_EX_TRANSPARENT | WS_EX_NOACTIVATE;
            else
                ex &= ~(WS_EX_TRANSPARENT | WS_EX_NOACTIVATE);
            SetWindowLong(_hwnd, GWL_EXSTYLE, ex);
            SetWindowPos(_hwnd, IntPtr.Zero, 0, 0, 0, 0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
        }

        private void Card_MouseLeftButtonDown(object sender, MouseButtonEventArgs e)
        {
            if (_cfg.ClickThrough || e.LeftButton != MouseButtonState.Pressed) return;
            try { DragMove(); } catch (InvalidOperationException) { }
            WidgetConfig.SavePosition(Left, Top);
        }

        private void PositionOnScreen()
        {
            double vx = SystemParameters.VirtualScreenLeft;
            double vy = SystemParameters.VirtualScreenTop;
            double vw = SystemParameters.VirtualScreenWidth;
            double vh = SystemParameters.VirtualScreenHeight;
            var saved = WidgetConfig.LoadPosition();
            if (saved.HasValue)
            {
                double sx = saved.Value.X;
                double sy = saved.Value.Y;
                // Keep the card reachable: at least 40 px inside the virtual desktop.
                bool visible = sx + Width >= vx + 40 && sx <= vx + vw - 40
                    && sy + Height >= vy + 40 && sy <= vy + vh - 40;
                if (visible)
                {
                    Left = sx;
                    Top = sy;
                    return;
                }
            }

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
            Left = x;
            Top = y;
        }

        private async Task RefreshAsync()
        {
            try
            {
                // Hot-reload display config when the file changes on disk.
                if ((DateTime.UtcNow - _configChecked).TotalSeconds > 30)
                {
                    _configChecked = DateTime.UtcNow;
                    var fresh = WidgetConfig.Load();
                    bool clickChanged = fresh.ClickThrough != _cfg.ClickThrough;
                    bool pollChanged = fresh.PollSeconds != _cfg.PollSeconds;
                    bool opacityChanged = Math.Abs(fresh.Opacity - _cfg.Opacity) > 0.001;
                    CopyDisplayFields(fresh);
                    if (clickChanged) ApplyExtendedStyles();
                    if (pollChanged) _timer.Interval = TimeSpan.FromSeconds(_cfg.PollSeconds);
                    if (opacityChanged) Opacity = _cfg.Opacity;
                }

                var rows = await _minerPoller.PollAsync(_cfg.Fleet, _cfg.GpuApiPath, _cts.Token);
                var ai = await _aiPoller.PollAsync(_cfg, _cts.Token);
                _lastPollUtc = DateTime.UtcNow;
                _everPolled = true;

                double totalHash = 0, totalPower = 0, maxTemp = 0;
                int online = 0, idle = 0, down = 0;
                foreach (var r in rows)
                {
                    totalHash += r.HashrateValue;
                    totalPower += r.PowerValue;
                    if (r.TempValue > maxTemp) maxTemp = r.TempValue;
                    if (r.State == "online") online++;
                    else if (r.State == "idle") idle++;
                    else down++;
                }
                foreach (var r in rows)
                {
                    r.ShareText = totalHash > 0 && r.HashrateValue > 0
                        ? Math.Round(100.0 * r.HashrateValue / totalHash) + "% of fleet"
                        : "—";
                }

                Log($"rows={string.Join(";", rows.Select(r => $"{r.Label}:{r.State}:{r.Hashrate}:{r.Power}:{r.Temp}"))} ai={ai}");
                Dispatcher.Invoke(() =>
                {
                    _rows.Clear();
                    foreach (var r in rows) _rows.Add(r);
                    WaitingText.Visibility = rows.Count == 0
                        ? Visibility.Visible : Visibility.Collapsed;
                    TotalHashrateText.Text = rows.Count == 0 ? "—" : FormatHashrate(totalHash);
                    PowerText.Text = totalPower > 0 ? $"{totalPower:F0}W" : "—";
                    PowerText.Foreground = GetBrush(totalPower > 0 ? "TextPrimaryBrush" : "TextMutedBrush");
                    HotTempText.Text = maxTemp > 0 ? $"{maxTemp:F0}°C" : "—";
                    HotTempText.Foreground = GetBrush(maxTemp >= TempAlarmC
                        ? "ErrorBrush" : (maxTemp > 0 ? "TextPrimaryBrush" : "TextMutedBrush"));
                    RenderChips(online, idle, down, rows.Count > 0);
                    var alerts = rows.Where(r => r.TempValue >= TempAlarmC)
                        .Select(r => $"{r.Label} {r.TempValue:F0}°C").ToList();
                    AlertText.Text = string.Join("  ·  ", alerts);
                    AlertBorder.Visibility = alerts.Count > 0
                        ? Visibility.Visible : Visibility.Collapsed;
                    AiText.Text = ai;
                    AiSection.Visibility = string.IsNullOrWhiteSpace(ai)
                        ? Visibility.Collapsed : Visibility.Visible;
                    UpdateClockAndAge();
                });
            }
            catch (Exception ex) { Log($"tick failed: {ex.Message}"); }
        }

        private Brush GetBrush(string key) => (Brush)FindResource(key);

        private void RenderChips(int online, int idle, int down, bool hasRows)
        {
            StatusChipsPanel.Children.Clear();
            if (!hasRows) return;
            AddChip($"{online} online", "Accent");
            if (idle > 0) AddChip($"{idle} idle", "Dim");
            if (down > 0) AddChip($"{down} down", "Urgent");
        }

        private void AddChip(string text, string tone)
        {
            string fill, dot, fg;
            switch (tone)
            {
                case "Accent":
                    fill = "ChipAccentFillBrush"; dot = "AccentBrush"; fg = "TextPrimaryBrush"; break;
                case "Urgent":
                    fill = "ChipUrgentFillBrush"; dot = "ErrorBrush"; fg = "ErrorBrush"; break;
                default:
                    fill = "ChipDimFillBrush"; dot = "TextMutedBrush"; fg = "TextMutedBrush"; break;
            }
            var content = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center,
            };
            content.Children.Add(new Ellipse
            {
                Width = 5, Height = 5, Fill = GetBrush(dot),
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 4, 0),
            });
            content.Children.Add(new TextBlock
            {
                Text = text, FontSize = 11, FontWeight = FontWeights.Bold,
                Foreground = GetBrush(fg),
                VerticalAlignment = VerticalAlignment.Center,
            });
            StatusChipsPanel.Children.Add(new Border
            {
                CornerRadius = new CornerRadius(10), Height = 20,
                Padding = new Thickness(8, 0, 8, 0),
                Margin = new Thickness(0, 0, 6, 0),
                Background = GetBrush(fill),
                Child = content,
            });
        }

        private void UpdateClockAndAge()
        {
            ClockText.Text = DateTime.Now.ToString("HH:mm");
            if (!_everPolled)
            {
                PollAgeText.Text = "waiting";
                PollAgeText.Foreground = GetBrush("TextMutedBrush");
                LiveDot.Fill = GetBrush("TextMutedBrush");
                StopPulse();
                return;
            }
            double age = Math.Max(0, (DateTime.UtcNow - _lastPollUtc).TotalSeconds);
            bool stale = age > Math.Max(30, 3 * _cfg.PollSeconds);
            PollAgeText.Text = FormatAgo(age);
            PollAgeText.Foreground = GetBrush(stale ? "ErrorBrush" : "TextMutedBrush");
            LiveDot.Fill = GetBrush(stale ? "ErrorBrush" : "AccentBrush");
            if (stale) StopPulse(); else StartPulse();
        }

        private void StartPulse()
        {
            if (_pulsing) return;
            _pulsing = true;
            var anim = new DoubleAnimation(1.0, 0.35, TimeSpan.FromSeconds(1.6))
            {
                AutoReverse = true,
                RepeatBehavior = RepeatBehavior.Forever,
                EasingFunction = new SineEase { EasingMode = EasingMode.EaseInOut },
            };
            LiveDot.BeginAnimation(UIElement.OpacityProperty, anim);
        }

        private void StopPulse()
        {
            if (!_pulsing) return;
            _pulsing = false;
            LiveDot.BeginAnimation(UIElement.OpacityProperty, null);
            LiveDot.Opacity = 1.0;
        }

        private static string FormatAgo(double seconds)
        {
            if (seconds < 15) return "just now";
            if (seconds < 90) return Math.Round(seconds) + "s ago";
            if (seconds < 3600) return Math.Round(seconds / 60) + "m ago";
            return Math.Round(seconds / 3600) + "h ago";
        }

        private static string FormatHashrate(double value)
        {
            if (double.IsNaN(value) || double.IsInfinity(value) || value <= 0) return "—";
            string[] units = { "H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s" };
            int tier = 0;
            double rate = value;
            while (rate >= 1000 && tier < units.Length - 1)
            {
                rate /= 1000;
                tier++;
            }
            string fmt = rate < 10 ? "F2" : (rate < 100 ? "F1" : "F0");
            return rate.ToString(fmt, CultureInfo.InvariantCulture) + " " + units[tier];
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
            _cfg.PollSeconds = fresh.PollSeconds;
            _cfg.Corner = fresh.Corner;
            _cfg.Opacity = fresh.Opacity;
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
            _uiTimer.Stop();
            _minerPoller.Dispose();
            _aiPoller.Dispose();
            base.OnClosed(e);
        }
    }
}
