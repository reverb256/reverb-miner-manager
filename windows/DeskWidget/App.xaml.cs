using System;
using System.Threading;
using System.Windows;

namespace DeskWidget
{
    public partial class App : Application
    {
        private Mutex? _mutex;

        protected override void OnStartup(StartupEventArgs e)
        {
            bool createdNew;
            _mutex = new Mutex(true, "DeskWidget-SingleInstance", out createdNew);
            if (!createdNew)
            {
                Shutdown();
                return;
            }

            base.OnStartup(e);
            var window = new WidgetWindow();
            window.Show();
            SessionEnding += (_, _) => Shutdown();
        }

        protected override void OnExit(ExitEventArgs e)
        {
            // A duplicate instance never owns the mutex; releasing it there
            // throws ApplicationException and crashes the process on exit.
            try { _mutex?.ReleaseMutex(); } catch { }
            _mutex?.Dispose();
            base.OnExit(e);
        }
    }
}
