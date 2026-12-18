using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Microsoft.Windows.AppLifecycle;
using NavDeck.App.Tray;

namespace NavDeck.App;

public partial class App : Application
{
    private readonly bool _startInTray;
    private MainWindow? _window;
    private TrayService? _tray;
    private Toasts? _toasts;
    private SessionEnd? _sessionEnd;
    private UpdateService? _updates;
    private bool _quitting;

    public App(string[] args)
    {
        _startInTray = args.Contains("--tray", StringComparer.OrdinalIgnoreCase);
        InitializeComponent();
        UnhandledException += (_, e) => Log.Error("unhandled " + e.Exception);
        AppDomain.CurrentDomain.UnhandledException += (_, e) => Log.Error("unhandled (domain) " + e.ExceptionObject);
        TaskScheduler.UnobservedTaskException += (_, e) => { Log.Error("unobserved task " + e.Exception); e.SetObserved(); };
#if DEBUG
        // NAVDECK_GC_STRESS=1: collect twice a second, so a native callback whose delegate
        // nothing keeps alive fails at once instead of hours later (how the tray crash showed)
        if (Environment.GetEnvironmentVariable("NAVDECK_GC_STRESS") == "1")
            _gcStress = new Timer(_ => { GC.Collect(); GC.WaitForPendingFinalizers(); GC.Collect(); }, null, 1000, 500);
#endif
    }

#if DEBUG
    private static Timer? _gcStress;
#endif

    public static new App Current => (App)Application.Current;

    public AppState State { get; private set; } = null!;
    public MainWindow? MainWindow => _window;
    public TrayService? Tray => _tray;
    public Toasts? Toasts => _toasts;
    public UpdateService? Updates => _updates;

    /// <summary>Keep an existing Start with Windows pointing at this install (inventory 1.8).</summary>
    private void StartupChecks(DispatcherQueue ui)
    {
        // a test copy (NAVDECK_INSTANCE, next to the running app) never takes autostart over
        if (!string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable("NAVDECK_INSTANCE")))
            Log.Info("test instance: autostart left alone");
        else try
        {
            if (new NavDeck.Core.Autostart(new NavDeck.Core.HkcuRunKey(), Environment.ProcessPath!).Refresh())
                Log.Info("autostart re-pointed to this install");
        }
        catch (Exception e) when (e is UnauthorizedAccessException or System.Security.SecurityException or IOException)
        {
            Log.Error("autostart re-point failed", e);
        }
    }

    /// <summary>"Turn deck off" (tray menu, Overview): asks first, because the deck then needs
    /// its power button. Returns null when done or cancelled, else the error to show.</summary>
    public async Task<string?> ConfirmDeckOffAsync(string? deck = null)
    {
        ShowWindow();
        if (_window?.Content is not FrameworkElement root || root.XamlRoot is null) return null;
        var dlg = new Microsoft.UI.Xaml.Controls.ContentDialog
        {
            XamlRoot = root.XamlRoot,
            Title = NavDeck.Core.Strings.Tr("app_deck_off_q_title"),
            Content = NavDeck.Core.Strings.Tr("app_deck_off_q"),
            PrimaryButtonText = NavDeck.Core.Strings.Tr("app_deck_off"),
            CloseButtonText = NavDeck.Core.Strings.Tr("app_cancel"),
            DefaultButton = Microsoft.UI.Xaml.Controls.ContentDialogButton.Close,
        };
        if (await dlg.ShowAsync() != Microsoft.UI.Xaml.Controls.ContentDialogResult.Primary) return null;
        Log.Info("deck off by hand");
        string? failed = null;
        var err = await State.TryAsync(async a =>
        {
            var r = await a.PostAsync("deck/off", deck is null ? new { } : new { deck });
            if (r?["ok"]?.GetValue<bool>() != true)
                failed = string.Join("; ", r?["results"]?.AsObject().Select(kv => $"{kv.Key}: {kv.Value?["error"]}") ?? []);
        });
        err ??= failed;
        return err is null ? null : NavDeck.Core.Strings.Tr("app_deck_off_failed", ("error", err));
    }

    /// <summary>Light / dark / Windows (Settings › General › App theme).</summary>
    public void ApplyTheme()
    {
        var theme = NavDeck.Core.AppPrefs.Load().Theme;
        MenuTheme.Apply(theme); // the tray's native menu
        if (_window?.Content is not FrameworkElement root) return;
        root.RequestedTheme = theme switch
        {
            NavDeck.Core.AppPrefs.ThemeLight => ElementTheme.Light,
            NavDeck.Core.AppPrefs.ThemeDark => ElementTheme.Dark,
            _ => ElementTheme.Default,
        };
    }

    protected override void OnLaunched(LaunchActivatedEventArgs args)
    {
        var ui = DispatcherQueue.GetForCurrentThread();
        State = new AppState(ui);
        MenuTheme.Apply(NavDeck.Core.AppPrefs.Load().Theme);
        _tray = new TrayService(State);
        _toasts = new Toasts(State, ui);
        _sessionEnd = new SessionEnd(State);
        _updates = new UpdateService(ui);
        AppInstance.GetCurrent().Activated += (_, e) =>
        {
            var a = e.Kind == ExtendedActivationKind.Launch && e.Data is Windows.ApplicationModel.Activation.ILaunchActivatedEventArgs l
                ? l.Arguments : "";
            Log.Info($"activated {e.Kind} args={a} data={e.Data?.GetType().Name}");
            ui.TryEnqueue(() => HandleArgs(SplitArgs(a)));
        };
        _ = Task.Run(() => StartupChecks(ui));
        State.NeedsSetup += () => ui.TryEnqueue(() => ShowWindow("setup"));
        State.Start();
        _updates.Start();
        if (!_startInTray) HandleArgs(Environment.GetCommandLineArgs().Skip(1).ToArray());
    }

    private static string[] SplitArgs(string s) =>
        s.Split(' ', StringSplitOptions.RemoveEmptyEntries).Select(x => x.Trim('"')).ToArray();

    /// <summary><c>--tray</c> (sign-in: tray only), <c>--page overview|layouts|activity|settings</c>,
    /// <c>--flyout</c> (the tray flyout); a plain start shows the window.</summary>
    private void HandleArgs(string[] a)
    {
        var snap = Array.IndexOf(a, "--snapshot");
        var snapPath = snap >= 0 && snap + 1 < a.Length ? a[snap + 1] : null;
        if (a.Contains("--flyout"))
        {
            var fly = _tray?.ShowFlyout();
            if (snapPath is not null && fly?.Content is UIElement fc) Later(() => _ = SnapshotWriter.WriteAsync(fc, snapPath));
            return;
        }
        var i = Array.IndexOf(a, "--page");
        if (a.Contains("--tray") && i < 0) return;
        ShowWindow(i >= 0 && i + 1 < a.Length ? a[i + 1] : null);
        if (snapPath is not null && _window?.Content is UIElement wc) Later(() => _ = SnapshotWriter.WriteAsync(wc, snapPath));
    }

    private static void Later(Action act)
    {
        var t = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2.5) };
        t.Tick += (_, _) => { t.Stop(); act(); };
        t.Start();
    }

    /// <summary>Open the main window (create it, or restore and focus it), on a page.</summary>
    public void ShowWindow(string? page = null)
    {
        if (_window is null)
        {
            _window = CreateWindow();
            ApplyTheme();
        }
        _window.ShowAndFocus();
        if (page is not null) _window.Navigate(page);
    }

    private MainWindow CreateWindow()
    {
        var w = new MainWindow(State);
        // Closing the window keeps NavDeck in the tray: the app supervises the bridge, and
        // the deck stops working without it. Quit is in the tray menu and the flyout.
        w.AppWindow.Closing += (_, e) =>
        {
            if (_quitting) return;
            e.Cancel = true;
            if (NavDeck.Core.AppPrefs.Load().Close == NavDeck.Core.AppPrefs.CloseQuits) Quit();
            else w.AppWindow.Hide();
        };
        return w;
    }

    public void Quit()
    {
        _quitting = true;
        _tray?.Dispose();
        _toasts?.Dispose();
        _sessionEnd?.Dispose();
        _updates?.Dispose();
        State.Stop();
        _window?.Close();
        Exit();
    }
}
