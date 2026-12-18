using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Text.Json.Nodes;
using Microsoft.UI.Dispatching;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// The app's live model: the host process, the API client, the status snapshot (polled every
/// 2 s) and the event stream (long-polled; toasts and change notices).
/// Everything raised here arrives on the UI thread.
/// </summary>
public sealed class AppState : INotifyPropertyChanged
{
    public static AppState Current { get; private set; } = null!;

    private readonly DispatcherQueue _ui;
    private HostLauncher? _launcher;
    private CancellationTokenSource _loops = new();

    public AppState(DispatcherQueue ui)
    {
        _ui = ui;
        Current = this;
        Strings.LanguageChanged += () => Raise(nameof(Language));
    }

    public event PropertyChangedEventHandler? PropertyChanged;

    /// <summary>A toast-worthy event from the host (<c>kind == "toast"</c>), or a change notice.</summary>
    public event Action<JsonObject>? HostEvent;

    public HostApi? Api { get; private set; }
    public Snapshot Snapshot { get; private set; } = Snapshot.Starting;
    public HostState HostState { get; private set; } = new(HostPhase.Starting);
    public string? HostProblem { get; private set; }
    public JsonObject? Settings { get; private set; }
    public string Language => Strings.Language;

    /// <summary>The headline the window, flyout and tray show: the host's own problem first,
    /// then the bridge status.</summary>
    public (string State, string Title, string Detail) Headline
    {
        get
        {
            if (HostProblem is not null)
                return ("red", Strings.Tr("app_not_connected"), Strings.Tr(HostProblem));
            return HostState.Phase switch
            {
                HostPhase.Running when Api is not null && Snapshot.Raw is not null =>
                    (Snapshot.State, Snapshot.Title, Snapshot.Detail),
                HostPhase.Restarting => ("red", Strings.Tr("app_not_connected"),
                    Strings.Tr("app_host_stopped", ("code", HostState.ExitCode), ("wait", HostState.WaitSeconds))),
                HostPhase.Failed => ("red", Strings.Tr("app_not_connected"), HostState.Error ?? ""),
                _ => ("red", "NavDeck", Strings.Tr("app_host_starting")),
            };
        }
    }

    public void Start()
    {
        var loc = HostLauncher.Locate(AppContext.BaseDirectory, out var problem);
        if (loc is null)
        {
            HostProblem = problem;
            Raise(nameof(Headline));
            return;
        }
        _launcher = new HostLauncher(loc);
        _launcher.StateChanged += s => _ui.TryEnqueue(() => OnHostState(s));
        _launcher.Start();
    }

    public void Stop()
    {
        _loops.Cancel();
        try
        {
            Api?.PostAsync("shutdown").Wait(TimeSpan.FromSeconds(2));
        }
        catch (Exception) { /* it is going away anyway */ }
        _launcher?.Dispose();
    }

    public void RestartHost() => _launcher?.Restart();

    private void OnHostState(HostState s)
    {
        HostState = s;
        if (s.Phase == HostPhase.Running && s.Url is not null && s.Token is not null)
        {
            _loops.Cancel();
            Api?.Dispose();
            Api = new HostApi(s.Url, s.Token);
            _loops = new CancellationTokenSource();
            _ = StatusLoop(Api, _loops.Token);
            _ = EventLoop(Api, _loops.Token);
            _ = LoadSettingsAsync();
            if (!_setupChecked) { _setupChecked = true; _ = CheckSetupAsync(); }
        }
        else if (s.Phase != HostPhase.Running)
        {
            _loops.Cancel();
            Api = null;
            Snapshot = Snapshot.Starting;
            Raise(nameof(Snapshot));
        }
        Raise(nameof(HostState));
        Raise(nameof(Headline));
    }

    private bool _setupChecked;

    /// <summary>Raised once on a first run (<see cref="Onboarding.ShouldOpenSetup"/>): no HA
    /// token yet, or setup never finished and no deck known: the app opens the setup wizard.</summary>
    public event Action? NeedsSetup;

    private async Task CheckSetupAsync()
    {
        if (Api is null) return;
        try
        {
            var cfg = await Api.GetAsync("config/homeassistant");
            var token = cfg?["token"]?["present"]?.GetValue<bool>() == true;
            var done = AppPrefs.Load().SetupDone;
            var known = false;
            if (token && !done)
            {   // a deck with its serial, or one that links within a few seconds of the start
                var decks = (await Api.GetAsync("decks"))?["decks"]?.AsArray() ?? [];
                known = decks.Any(d => !string.IsNullOrEmpty(d?["serial"]?.GetValue<string>()));
                for (var i = 0; i < 8 && !known; i++)
                {
                    await Task.Delay(1000);
                    known = Snapshot.Decks.Any(d => d.Link);
                }
            }
            if (Onboarding.ShouldOpenSetup(done, token, known)) NeedsSetup?.Invoke();
        }
        catch (HostApiException e) when (e.Code is "no_config" or "bad_config") { NeedsSetup?.Invoke(); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { }
    }

    public async Task LoadSettingsAsync()
    {
        if (Api is null) return;
        try
        {
            Settings = (await Api.GetAsync("settings"))?.AsObject();
            Strings.SetLanguage(Strings.Effective(Settings?["language"]?.GetValue<string>()));
            Raise(nameof(Settings));
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { }
    }

    /// <summary>PUT settings (partial); updates the cached copy and the language.</summary>
    public async Task<JsonObject?> PutSettingsAsync(object partial)
    {
        if (Api is null) return null;
        if (SettingsDiff.Unchanged(Settings, partial)) return Settings; // a control re-raising its own value
        Settings = (await Api.PutAsync("settings", partial))?.AsObject();
        Strings.SetLanguage(Strings.Effective(Settings?["language"]?.GetValue<string>()));
        Raise(nameof(Settings));
        await RefreshAsync();
        return Settings;
    }

    public async Task RefreshAsync()
    {
        if (Api is null) return;
        try
        {
            Snapshot = await Api.StatusAsync();
            Raise(nameof(Snapshot));
            Raise(nameof(Headline));
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException or TaskCanceledException) { }
    }

    private async Task StatusLoop(HostApi api, CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            await RefreshAsync();
            try { await Task.Delay(2000, ct); } catch (OperationCanceledException) { return; }
        }
    }

    private async Task EventLoop(HostApi api, CancellationToken ct)
    {
        long after;
        try
        {
            (_, after) = await api.EventsAsync(0, 0, ct); // start from now: no replayed toasts
        }
        catch (Exception) { return; }
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var (events, last) = await api.EventsAsync(after, 50, ct);
                after = last;
                foreach (var e in events)
                {
                    var kind = e["kind"]?.GetValue<string>();
                    if (kind is "status" or "settings" or "language" or "config" or "bridge")
                        await RefreshAsync();
                    if (kind is "settings" or "language") await LoadSettingsAsync();
                    HostEvent?.Invoke(e);
                }
            }
            catch (OperationCanceledException) { return; }
            catch (Exception)
            {
                try { await Task.Delay(2000, ct); } catch (OperationCanceledException) { return; }
            }
        }
    }

    /// <summary>A quick action, with errors reported as text (null = fine).</summary>
    public async Task<string?> TryAsync(Func<HostApi, Task> act)
    {
        if (Api is null) return Strings.Tr("app_host_starting");
        try
        {
            await act(Api);
            await RefreshAsync();
            return null;
        }
        catch (HostApiException e) { return e.Message; }
        catch (HttpRequestException e) { return e.Message; }
    }

    private void Raise([CallerMemberName] string? name = null) =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
}
