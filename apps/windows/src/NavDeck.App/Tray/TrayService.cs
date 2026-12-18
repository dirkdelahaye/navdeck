using System.ComponentModel;
using System.Diagnostics;
using System.Windows.Input;
using H.NotifyIcon;
using H.NotifyIcon.Core;
using Microsoft.UI.Xaml.Controls;
using NavDeck.Core;

namespace NavDeck.App.Tray;

/// <summary>A menu command. The native tray menu calls it from its own message loop, so the
/// action is queued on the UI thread it was made on (and an exception is logged, not fatal).</summary>
internal sealed class Command(Action run) : ICommand
{
    private readonly Microsoft.UI.Dispatching.DispatcherQueue? _ui =
        Microsoft.UI.Dispatching.DispatcherQueue.GetForCurrentThread();
#pragma warning disable CS0067
    public event EventHandler? CanExecuteChanged;
#pragma warning restore CS0067
    public bool CanExecute(object? parameter) => true;

    public void Execute(object? parameter)
    {
        void Safe()
        {
            try { run(); }
            catch (Exception e) { Log.Error("tray command " + e); }
        }
        if (_ui is null || !_ui.TryEnqueue(Safe)) Safe();
    }
}

/// <summary>
/// The tray icon (board 4): the lamp, a left-click flyout, the right-click menu with every
/// item the old tray had (Notifications board), double-click opens the window.
/// The right-click menu is a native Win32 menu (<see cref="ContextMenuMode.PopupMenu"/>): it
/// sizes to its items and follows the system theme. H.NotifyIcon's SecondWindow mode clipped
/// every item to a few letters, and subclassed a hidden window with a delegate nothing kept
/// alive, which crashed the app at a later garbage collection (FailFast "callback was made on
/// a garbage collected delegate ... SUBCLASSPROC").
/// </summary>
public sealed class TrayService : IDisposable
{
    private readonly AppState _state;
    private readonly TaskbarIcon _icon;
    private readonly Autostart _autostart = new(new HkcuRunKey(), Environment.ProcessPath!);
    private FlyoutWindow? _flyout;
    private string _shownState = "";
    private System.Drawing.Icon? _current;
    private ToggleMenuFlyoutItem? _autoItem;

    public TrayService(AppState state)
    {
        _state = state;
        _icon = new TaskbarIcon
        {
            ToolTipText = "NavDeck",
            ContextMenuMode = ContextMenuMode.PopupMenu,
            NoLeftClickDelay = true,
            LeftClickCommand = new Command(ToggleFlyout),
            DoubleClickCommand = new Command(() => App.Current.ShowWindow()),
        };
        _icon.ContextFlyout = BuildMenu();
        UpdateIcon();
        _icon.ForceCreate(enablesEfficiencyMode: false);
        _state.PropertyChanged += OnState;
        Strings.LanguageChanged += () => _icon.DispatcherQueue.TryEnqueue(() =>
        {
            _icon.ContextFlyout = BuildMenu();
            UpdateIcon(force: true);
        });
    }

    private void OnState(object? s, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(AppState.Headline) or nameof(AppState.Snapshot)) UpdateIcon();
    }

    private void UpdateIcon(bool force = false)
    {
        var (state, title, detail) = _state.Headline;
        var tip = $"{title}\n{detail}";
        _icon.ToolTipText = tip.Length <= 127 ? tip : tip[..126] + "…";
        // the native menu is built from the items each time it opens, without Opening
        if (_autoItem is not null) _autoItem.IsChecked = SafeOwner() == AutostartOwner.ThisApp;
        if (state == _shownState && !force) return;
        _shownState = state;
        var old = _current;
        _current = NativeIcon.Lamp(state);
        _icon.Icon = _current;
        old?.Dispose();
    }

    private MenuFlyout BuildMenu()
    {
        var m = new MenuFlyout();
        MenuFlyoutItem Item(string text, Action run)
        {
            var i = new MenuFlyoutItem { Text = text, Command = new Command(run) };
            m.Items.Add(i);
            return i;
        }
        Item(Strings.Tr("app_open"), () => App.Current.ShowWindow());
        Item(Strings.Tr("app_layouts_menu"), () => App.Current.ShowWindow("layouts"));
        Item(Strings.Tr("app_fr_open"), () => App.Current.ShowWindow("setup"));
        Item(Strings.Tr("app_restart"), () => _ = _state.TryAsync(a => a.PostAsync("bridge/restart")));
        if (AppPrefs.Load().DeckOffAtShutdown) Item(Strings.Tr("app_deck_off"), () => _ = DeckOffFromTray());
        m.Items.Add(new MenuFlyoutSeparator());
        // J27: Activity instead of the raw bridge log; the bridge config only under
        // Settings › Advanced › Developer options
        Item(Strings.Tr("menu_log"), () => App.Current.ShowWindow("activity"));
        m.Items.Add(new MenuFlyoutSeparator());
        var auto = new ToggleMenuFlyoutItem
        {
            Text = Strings.Tr("app_autostart"),
            IsChecked = SafeOwner() == AutostartOwner.ThisApp,
            // never switched from here: the Settings page asks first when the old app owns it
            Command = new Command(() => App.Current.ShowWindow("settings")),
        };
        m.Items.Add(auto);
        _autoItem = auto;
        Item(Strings.Tr("app_nav_settings"), () => App.Current.ShowWindow("settings"));
        m.Items.Add(new MenuFlyoutSeparator());
        Item(Strings.Tr("app_quit"), () => App.Current.Quit());
        return m;
    }

    private async Task DeckOffFromTray()
    {
        var err = await App.Current.ConfirmDeckOffAsync();
        if (err is not null) App.Current.Toasts?.ShowLocal("NavDeck", err);
    }

    public void RebuildMenu() => _icon.ContextFlyout = BuildMenu();

    private AutostartOwner SafeOwner()
    {
        try { return _autostart.Owner; } catch (Exception) { return AutostartOwner.None; }
    }

    /// <summary>Open a file the host names in <c>GET paths</c> (log, config) with its app;
    /// TOML has no association on most PCs, so it goes to Notepad.</summary>
    public async Task OpenPath(string key)
    {
        if (_state.Api is null) return;
        try
        {
            var paths = await _state.Api.GetAsync("paths");
            var p = paths?[key]?.GetValue<string>();
            if (string.IsNullOrEmpty(p) || !File.Exists(p)) return;
            try
            {
                Process.Start(new ProcessStartInfo(p) { UseShellExecute = true });
            }
            catch (System.ComponentModel.Win32Exception)
            {
                Process.Start(new ProcessStartInfo("notepad.exe", $"\"{p}\"") { UseShellExecute = false });
            }
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            Log.Error("open path", e);
        }
    }

    public FlyoutWindow? ShowFlyout()
    {
        try
        {
            _flyout ??= new FlyoutWindow(_state, this);
            _flyout.ShowNearCursor();
        }
        catch (Exception e)
        {
            Log.Error("flyout " + e);
        }
        return _flyout;
    }

    private void ToggleFlyout()
    {
        if (_flyout is { IsOpen: true })
        {
            _flyout.Hide();
            return;
        }
        ShowFlyout();
    }

    public void Dispose()
    {
        _flyout?.Close();
        _icon.Dispose();
        _current?.Dispose();
    }
}
