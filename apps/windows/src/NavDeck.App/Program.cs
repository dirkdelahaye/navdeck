using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Microsoft.Windows.AppLifecycle;

namespace NavDeck.App;

/// <summary>
/// Single instance: a second start hands its activation to the running app (which shows its
/// window) and exits. If a bridge is already running when the app starts (started by hand),
/// the host attaches to it instead of starting a second one.
/// </summary>
public static partial class Program
{
    [System.Runtime.InteropServices.LibraryImport("user32.dll")]
    [return: System.Runtime.InteropServices.MarshalAs(System.Runtime.InteropServices.UnmanagedType.Bool)]
    private static partial bool AllowSetForegroundWindow(uint pid);

    public const string InstanceKey = "NavDeck.WinUI";

    [STAThread]
    public static int Main(string[] args)
    {
        WinRT.ComWrappersSupport.InitializeComWrappers();
        // NAVDECK_INSTANCE: a separate instance for testing a second copy (a package, a dev
        // build) next to the running app; its host then attaches to the running bridge.
        var suffix = Environment.GetEnvironmentVariable("NAVDECK_INSTANCE");
        var me = AppInstance.FindOrRegisterForKey(string.IsNullOrWhiteSpace(suffix) ? InstanceKey : $"{InstanceKey}.{suffix.Trim()}");
        if (!me.IsCurrent)
        {
            var act = AppInstance.GetCurrent().GetActivatedEventArgs();
            // let the running instance bring its window (or flyout) to the front
            AllowSetForegroundWindow((uint)me.ProcessId);
            me.RedirectActivationToAsync(act).AsTask().Wait();
            return 0;
        }
        Application.Start(p =>
        {
            var ctx = new DispatcherQueueSynchronizationContext(DispatcherQueue.GetForCurrentThread());
            SynchronizationContext.SetSynchronizationContext(ctx);
            _ = new App(args);
        });
        return 0;
    }
}
