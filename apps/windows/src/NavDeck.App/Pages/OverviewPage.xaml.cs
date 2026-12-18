using System.ComponentModel;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Navigation;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>Overview (board 1): every deck with its live mirror and status, quick actions
/// (edit layout, wake, restart, volume, brightness), and recent activity.</summary>
public sealed partial class OverviewPage : Page
{
    private readonly AppState _state = App.Current.State;
    private readonly Dictionary<string, DeckCard> _cards = new();
    private readonly DispatcherTimer _recentTimer = new() { Interval = TimeSpan.FromSeconds(10) };

    public OverviewPage()
    {
        InitializeComponent();
        _recentTimer.Tick += async (_, _) => await LoadRecentAsync();
    }

    /// <summary>One deck's name when opened from its navigation entry; null = every deck.</summary>
    public string? Filter { get; private set; }

    protected override void OnNavigatedTo(NavigationEventArgs e)
    {
        Filter = e.Parameter is string { Length: > 0 } deck ? deck : null;
        _state.PropertyChanged += OnState;
        Strings.LanguageChanged += OnLanguage;
        if (App.Current.Updates is { } u) u.Changed += RenderUpdate;
        Render();
        _recentTimer.Start();
        _ = LoadRecentAsync();
    }

    protected override void OnNavigatedFrom(NavigationEventArgs e)
    {
        _state.PropertyChanged -= OnState;
        Strings.LanguageChanged -= OnLanguage;
        if (App.Current.Updates is { } u) u.Changed -= RenderUpdate;
        _recentTimer.Stop();
    }

    private void OnLanguage() => DispatcherQueue.TryEnqueue(() =>
    {
        foreach (var c in _cards.Values) c.Relabel();
        Render();
        _ = LoadRecentAsync();
    });

    private void OnState(object? s, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(AppState.Snapshot) or nameof(AppState.Headline) or nameof(AppState.HostState))
            Render();
    }

    private void Render()
    {
        Heading.Text = Strings.Tr("app_nav_overview");
        RecentHead.Text = Strings.Tr("app_recent");
        ViewAll.Content = Strings.Tr("app_view_all");
        RestartButton.Content = Strings.Tr("app_restart");
        AddDeckText.Text = Strings.Tr("ob_add_button");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(AddDeckButton, AddDeckText.Text);
        AddDeckButton.IsEnabled = _state.Api is not null;
        RestartButton.IsEnabled = _state.Api is not null && _state.Snapshot.BridgeMode == "own";
        if (Recent.Children.Count == 0 && _state.Api is not null) _ = LoadRecentAsync();
        var snap = _state.Snapshot;
        var (state, title, detail) = _state.Headline;
        BridgeLine.Text = ""; // J27: "Bridge running · 7 h" went away; Connected/Not connected says it

        Problem.IsOpen = state != "green";
        // a deck starting up (after Deck off, or its power button) is news, not a fault
        Problem.Severity = snap.Booting && state == "amber" ? InfoBarSeverity.Informational
            : state == "amber" ? InfoBarSeverity.Warning : InfoBarSeverity.Error;
        Problem.Title = title;
        Problem.Message = detail;
        Problem.ActionButton = snap.TokenProblem
            ? new Button { Content = Strings.Tr("app_replace_token"), Command = new Tray.Command(() => App.Current.ShowWindow("settings")) }
            : snap.BridgeMode == "own" && !snap.Booting
                ? new Button { Content = Strings.Tr("app_restart"), Command = new Tray.Command(() => _ = _state.TryAsync(a => a.PostAsync("bridge/restart"))) }
                : null;

        Note.IsOpen = snap.BridgeMode == "attach";
        Note.Message = Strings.Tr("app_attached");
        RenderUpdate();
        RenderGuidance(snap);

        var decks = Filter is null ? snap.Decks : snap.Decks.Where(d => d.Name == Filter).ToList();
        if (Filter is not null) Heading.Text = snap.Label(Filter);
        var names = decks.Select(d => d.Name).ToList();
        foreach (var gone in _cards.Keys.Except(names).ToList())
        {
            Decks.Children.Remove(_cards[gone].Root);
            _cards.Remove(gone);
        }
        foreach (var d in decks)
        {
            if (!_cards.TryGetValue(d.Name, out var card))
            {
                card = new DeckCard(d.Name, _state);
                _cards[d.Name] = card;
                Decks.Children.Add(card.Root);
            }
            card.Update(d, snap);
        }
        // the bridge's order, also for a deck that comes back after it was gone
        for (var i = 0; i < decks.Count; i++)
        {
            var root = _cards[decks[i].Name].Root;
            var at = Decks.Children.IndexOf(root);
            if (at == i) continue;
            Decks.Children.RemoveAt(at);
            Decks.Children.Insert(i, root);
        }
    }

    // -- J15: a newer NavDeck ---------------------------------------------------------------

    /// <summary>Closed by the person: hidden until the next version (or the next start).</summary>
    private static Version? _updateClosed;
    private string _updKey = "";
    private ProgressBar? _updProgress;

    private void UpdateBar_Closed(InfoBar sender, InfoBarClosedEventArgs args)
    {
        if (App.Current.Updates is { State: not (UpdateService.Phase.Downloading or UpdateService.Phase.Installing) } u)
            _updateClosed = u.Available?.Version;
    }

    private void RenderUpdate()
    {
        var u = App.Current.Updates;
        if (u?.Available is not { } rel || (_updateClosed == rel.Version && u.State == UpdateService.Phase.Idle))
        {
            UpdateBar.IsOpen = false;
            _updKey = "";
            return;
        }
        // rebuilt only when something shown changes (Render runs every 2 s with the status)
        var key = $"{rel.Version}|{u.State}|{u.Error}|{Strings.Language}";
        if (key == _updKey && UpdateBar.IsOpen)
        {
            if (_updProgress is not null && u.State == UpdateService.Phase.Downloading) _updProgress.Value = u.Progress * 100;
            return;
        }
        _updKey = key;
        _updProgress = null;
        UpdateBar.Title = Strings.Tr("upd_available_title", ("version", rel.Version));
        UpdateBar.IsClosable = u.State is not (UpdateService.Phase.Downloading or UpdateService.Phase.Installing);
        UpdateBar.Content = null;
        UpdateBar.ActionButton = null;
        switch (u.State)
        {
            case UpdateService.Phase.Downloading:
                UpdateBar.Severity = InfoBarSeverity.Informational;
                UpdateBar.Message = Strings.Tr("upd_downloading", ("version", rel.Version));
                UpdateBar.Content = _updProgress = new ProgressBar { Value = u.Progress * 100, Maximum = 100, Width = 320, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 0, 0, 12) };
                break;
            case UpdateService.Phase.Installing:
                UpdateBar.Severity = InfoBarSeverity.Informational;
                UpdateBar.Message = Strings.Tr("upd_installing");
                UpdateBar.Content = new ProgressBar { IsIndeterminate = true, Width = 320, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(0, 0, 0, 12) };
                break;
            case UpdateService.Phase.Failed:
                UpdateBar.Severity = InfoBarSeverity.Warning;
                UpdateBar.Message = Strings.Tr(u.Error ?? "upd_err_download", ("error", u.ErrorDetail ?? ""));
                UpdateBar.ActionButton = new Button { Content = Strings.Tr("upd_try_again"), Command = new Tray.Command(() => _ = u.UpdateAsync()) };
                if (u.Error == "upd_err_unverified")
                    UpdateBar.ActionButton = new HyperlinkButton { Content = Strings.Tr("upd_whats_new"), NavigateUri = new Uri(rel.PageUrl) };
                break;
            default:
                UpdateBar.Severity = InfoBarSeverity.Informational;
                UpdateBar.Message = Strings.Tr("upd_available", ("installed", u.Installed?.ToString() ?? "?"));
                var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
                row.Children.Add(new Button { Content = Strings.Tr("upd_update"), Style = (Style)Application.Current.Resources["AccentButtonStyle"], Command = new Tray.Command(() => _ = u.UpdateAsync()) });
                if (Uri.TryCreate(rel.PageUrl, UriKind.Absolute, out var page))
                    row.Children.Add(new HyperlinkButton { Content = Strings.Tr("upd_whats_new"), NavigateUri = page });
                UpdateBar.ActionButton = null;
                UpdateBar.Content = row;
                row.Margin = new Thickness(0, 0, 0, 12);
                break;
        }
        UpdateBar.IsOpen = true;
    }

    private string? _haUrl;
    private string _guidanceKey = "";

    /// <summary>Errors say what happens and what to do (README copy decisions): a deck that
    /// isn't connected gets the recovery steps from hardware.md (stock menu items stay Dutch),
    /// an unreachable Home Assistant gets what was tried.</summary>
    private void RenderGuidance(Snapshot snap)
    {
        var deckDown = _state.Api is not null && snap.Raw is not null && snap.Kind != "off" && !snap.Booting && snap.Decks.Count > 0 && snap.Decks.All(d => !d.Link);
        var haDown = !deckDown && snap.Raw?["ha"]?.ToString() == "down";
        var key = $"{deckDown}|{haDown}|{Strings.Language}|{_haUrl}";
        Guidance.Visibility = deckDown || haDown ? Visibility.Visible : Visibility.Collapsed;
        if (key == _guidanceKey) return;
        _guidanceKey = key;
        GuidanceBody.Children.Clear();
        TextBlock T(string text, string? style = null, bool secondary = false)
        {
            var t = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap };
            if (style is not null) t.Style = (Style)Application.Current.Resources[style];
            if (secondary) t.Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"];
            GuidanceBody.Children.Add(t);
            return t;
        }
        if (deckDown)
        {
            T(Strings.Tr("app_pb_wake_head"), "BodyStrongTextBlockStyle");
            T(Strings.Tr("app_pb_deck_body"), secondary: true);
            var steps = new[] { "app_pb_step1", "app_pb_step2", "app_pb_step3", "app_pb_step4" };
            for (var i = 0; i < steps.Length; i++)
            {
                T($"{i + 1}.  {Strings.Tr(steps[i])}");
                if (i == 1) T("     " + Strings.Tr("app_pb_step2_note"), secondary: true);
            }
            T(Strings.Tr("app_pb_forced"), "CaptionTextBlockStyle", secondary: true);
            T(Strings.Tr("app_pb_waiting"), "CaptionTextBlockStyle", secondary: true);
        }
        else if (haDown)
        {
            T(Strings.Tr("app_pb_ha_title"), "BodyStrongTextBlockStyle");
            T(Strings.Tr("app_pb_ha_body"), secondary: true);
            T(Strings.Tr("app_pb_tried"), "BodyStrongTextBlockStyle");
            if (_haUrl is null) _ = LoadHaUrlAsync();
            else T(Strings.Tr("app_pb_tried_url", ("url", _haUrl)));
            T(Strings.Tr("app_pb_log_hint"), "CaptionTextBlockStyle", secondary: true);
            var test = new Button { Content = Strings.Tr("app_test") };
            var result = new TextBlock { TextWrapping = TextWrapping.Wrap };
            test.Click += async (_, _) =>
            {
                try
                {
                    var r = await _state.Api!.PostAsync("config/homeassistant/test");
                    result.Text = r?["ok"]?.GetValue<bool>() == true
                        ? Strings.Tr("app_ha_test_ok", ("version", r["version"]?.ToString() ?? "?"), ("ms", r["ms"]?.ToString() ?? "?"))
                        : r?["message"]?.GetValue<string>() ?? "";
                }
                catch (Exception e) when (e is HostApiException or HttpRequestException) { result.Text = e.Message; }
            };
            GuidanceBody.Children.Add(test);
            GuidanceBody.Children.Add(result);
        }
    }

    private async Task LoadHaUrlAsync()
    {
        try
        {
            var cfg = await _state.Api!.GetAsync("config/homeassistant");
            _haUrl = cfg?["values"]?["url"]?.GetValue<string>() ?? "?";
            _guidanceKey = "";
            Render();
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { _haUrl = "?"; }
    }

    private async Task LoadRecentAsync()
    {
        if (_state.Api is null) return;
        try
        {
            var logs = await _state.Api.GetAsync("logs?name=bridge&lines=400&level=INFO");
            // the per-second tile pushes are noise here; the rest is what happened
            var entries = (logs?["entries"]?.AsArray() ?? []).OfType<System.Text.Json.Nodes.JsonNode>()
                .Where(e => !(e["msg"]?.GetValue<string>() ?? "").StartsWith("push ", StringComparison.Ordinal))
                .TakeLast(6).ToList();
            Recent.Children.Clear();
            foreach (var e in entries)
            {
                var ts = e["ts"]?.GetValue<string>() ?? "";
                var g = new Grid { ColumnSpacing = 12 };
                g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(64) });
                g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
                g.Children.Add(new TextBlock
                {
                    Text = ts.Length >= 19 ? ts[11..19] : ts, FontSize = 12,
                    Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"],
                    FontFamily = new FontFamily("Cascadia Mono, Consolas"),
                });
                // J27: never a serial, port or process id on the Overview (Activity has the details)
                var fields = e["fields"]?.AsObject().Where(kv => !HiddenField(kv.Key)).Select(kv => $"{kv.Key}={kv.Value}") ?? [];
                var msg = new TextBlock
                {
                    Text = string.Join(" ", new[] { e["msg"]?.GetValue<string>() ?? "" }.Concat(fields)),
                    FontSize = 12, TextTrimming = TextTrimming.CharacterEllipsis,
                    FontFamily = new FontFamily("Cascadia Mono, Consolas"),
                };
                Grid.SetColumn(msg, 1);
                g.Children.Add(msg);
                Recent.Children.Add(g);
            }
        }
        catch (Exception ex) when (ex is HostApiException or HttpRequestException) { }
    }

    private static bool HiddenField(string key) =>
        key.Contains("serial", StringComparison.OrdinalIgnoreCase) || key.Contains("port", StringComparison.OrdinalIgnoreCase)
        || key is "pid" or "addr" or "host" or "url" or "path";

    private void ViewAll_Click(object sender, RoutedEventArgs e) => App.Current.ShowWindow("activity");

    private async void Restart_Click(object sender, RoutedEventArgs e)
    {
        RestartButton.IsEnabled = false;
        await _state.TryAsync(a => a.PostAsync("bridge/restart"));
        RestartButton.IsEnabled = true;
    }

    /// <summary>J8: the same flow as the setup wizard's "Add the deck", in a dialog.</summary>
    private async void AddDeck_Click(object sender, RoutedEventArgs e)
    {
        if (XamlRoot is null) return;
        AddDeckButton.IsEnabled = false;
        try { await AddDeckDialog.ShowAsync(XamlRoot, _state); }
        finally { AddDeckButton.IsEnabled = _state.Api is not null; }
    }
}

/// <summary>One deck: the mirror on the left, rows and actions on the right. Offline, the
/// mirror holds still (last picture dimmed, "Not connected") and the rows say "last seen".</summary>
internal sealed class DeckCard
{
    private readonly AppState _state;
    private readonly string _name;
    private readonly DeckMirror _mirror;
    private readonly Button _rename = new()
    {
        Content = new FontIcon { Glyph = "\uE70F", FontSize = 14 }, Width = 32, Height = 32, Padding = new Thickness(0),
        Background = new SolidColorBrush(Microsoft.UI.Colors.Transparent), BorderThickness = new Thickness(0),
        VerticalAlignment = VerticalAlignment.Center,
    };
    private string _label;
    private readonly TextBlock _title = new() { Style = (Style)Application.Current.Resources["SubtitleTextBlockStyle"] };
    private readonly Border _pill = new() { CornerRadius = new CornerRadius(10), Padding = new Thickness(8, 1, 8, 1), VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _pillText = new() { FontSize = 12, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold };
    private readonly Grid _rows = new() { ColumnSpacing = 12, RowSpacing = 6 };
    private readonly Slider _volume = new() { Minimum = 0, Maximum = 100, StepFrequency = 1, MinWidth = 160 };
    private readonly Slider _bright = new() { Minimum = DeckGeometry.MinBright, Maximum = 100, StepFrequency = 1, MinWidth = 160 };
    private readonly TextBlock _volLabel = new() { VerticalAlignment = VerticalAlignment.Center, Width = 90 };
    private readonly TextBlock _brightLabel = new() { VerticalAlignment = VerticalAlignment.Center, Width = 90 };
    private readonly Button _edit = new(), _off = new(), _enable = new(); // J28: no "Wake screen"
    private readonly Button _more = new() { Content = new FontIcon { Glyph = "\uE712", FontSize = 14 } };
    private readonly MenuFlyoutItem _toggleItem = new(), _deleteItem = new(), _reinstallItem = new(), _retryItem = new();
    private readonly MenuFlyoutItem _fullItem = new() { Visibility = Visibility.Collapsed }, _restoreItem = new() { Visibility = Visibility.Collapsed };
    private readonly StackPanel _sliders = new() { Spacing = 2 };
    private bool _disabled, _offPref, _full;
    private readonly TextBlock _mirrorCaption = new() { FontSize = 12, Foreground = (Brush)Application.Current.Resources["TextFillColorSecondaryBrush"], HorizontalAlignment = HorizontalAlignment.Center };
    private readonly InfoBar _message = new() { IsClosable = true, Severity = InfoBarSeverity.Error };
    private bool _setting;
    private int? _pendingVol, _pendingBright;
    private readonly DispatcherTimer _send = new() { Interval = TimeSpan.FromMilliseconds(350) };

    public DeckCard(string name, AppState state)
    {
        _name = name;
        _label = name;
        _state = state;
        _mirror = new DeckMirror { Deck = name, HorizontalAlignment = HorizontalAlignment.Left };
        _mirror.SetWidth(480);
        var left = new StackPanel { Spacing = 6 };
        left.Children.Add(_mirror);
        left.Children.Add(_mirrorCaption);

        var head = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        _pill.Child = _pillText;
        head.Children.Add(_title);
        head.Children.Add(_rename);
        head.Children.Add(_pill);
        _rename.Click += async (_, _) => await RenameAsync();
        // a single unnamed deck ("") has no id to hang a name on
        _rename.Visibility = name.Length > 0 ? Visibility.Visible : Visibility.Collapsed;

        _rows.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        _rows.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

        var sliders = _sliders;
        sliders.Children.Add(SliderRow(_volLabel, _volume));
        sliders.Children.Add(SliderRow(_brightLabel, _bright));
        _volume.ValueChanged += (_, e) => { if (!_setting) { _pendingVol = (int)e.NewValue; _send.Start(); } };
        _bright.ValueChanged += (_, e) => { if (!_setting) { _pendingBright = (int)e.NewValue; _send.Start(); } };
        _send.Tick += async (_, _) => { _send.Stop(); await SendLevels(); };

        // wraps: at a normal window width the four actions do not fit on one line
        var buttons = new WrapPanel();
        _edit.Click += (_, _) => App.Current.ShowWindow("layouts");
        _off.Click += async (_, _) => Show(await App.Current.ConfirmDeckOffAsync(_name.Length > 0 ? _name : null));
        // J16: the deck updates itself; Reinstall in the menu is for troubleshooting
        _reinstallItem.Click += async (_, _) => { if (Root?.XamlRoot is { } xr) await InstallDialog.ShowAsync(xr, _state, _name); };
        _retryItem.Click += async (_, _) => Show(await _state.TryAsync(a => a.PostAsync("deck/update/retry", new { deck = _name })));
        _enable.Style = (Style)Application.Current.Resources["AccentButtonStyle"];
        _enable.Click += async (_, _) => await SetEnabledAsync(true);
        _toggleItem.Click += async (_, _) => await SetEnabledAsync(_disabled);
        _deleteItem.Click += async (_, _) => await DeleteAsync();
        // J31: full setup of a rooted deck, and undoing it
        _fullItem.Click += async (_, _) => { if (Root?.XamlRoot is { } xr) await FullSetupDialog.ShowAsync(xr, _state, _name); };
        _restoreItem.Click += async (_, _) => { if (Root?.XamlRoot is { } xr) await FullSetupDialog.RestoreAsync(xr, _state, _name); };
        var menu = new MenuFlyout();
        menu.Items.Add(_retryItem);
        menu.Items.Add(_fullItem);
        menu.Items.Add(_restoreItem);
        menu.Items.Add(_reinstallItem);
        menu.Items.Add(_toggleItem);
        menu.Items.Add(_deleteItem);
        _more.Flyout = menu;
        _more.Visibility = name.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        buttons.Children.Add(_enable);
        buttons.Children.Add(_edit);
        buttons.Children.Add(_off);
        buttons.Children.Add(_more);

        var right = new StackPanel { Spacing = 12, MinWidth = 300 };
        right.Children.Add(head);
        right.Children.Add(_rows);
        right.Children.Add(sliders);
        right.Children.Add(buttons);
        right.Children.Add(_message);

        // Side by side when there is room; otherwise the details go under the deck view.
        // (Squeezed next to the 480 px view, the details column was cut off on the right,
        // taking "Switch off" and the right half of every row with it.)
        var grid = new Grid { ColumnSpacing = 28, RowSpacing = 20 };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        grid.Children.Add(left);
        grid.Children.Add(right);
        var stacked = (bool?)null;
        void Fit(double width)
        {
            var stack = width < 480 + 28 + right.MinWidth;
            if (stacked == stack) return;
            stacked = stack;
            Grid.SetColumn(right, stack ? 0 : 1);
            Grid.SetRow(right, stack ? 1 : 0);
            Grid.SetColumnSpan(right, stack ? 2 : 1);
        }
        Fit(double.PositiveInfinity);
        grid.SizeChanged += (_, e) => Fit(e.NewSize.Width);
        Root = new Border { Style = (Style)Application.Current.Resources["TdCard"], Padding = new Thickness(20), Child = grid };
        _mirror.Refreshed += () => { if (_mirror.IsLive) _mirrorCaption.Text = Strings.Tr("app_mirror"); };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(Root, name);
        Relabel();
    }

    public Border Root { get; }

    private static StackPanel SliderRow(TextBlock label, Slider s)
    {
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        sp.Children.Add(label);
        sp.Children.Add(s);
        return sp;
    }

    public void Relabel()
    {
        _edit.Content = Strings.Tr("app_edit_layout");
        _off.Content = Strings.Tr("app_deck_off");
        _reinstallItem.Text = Strings.Tr("app_reinstall");
        _fullItem.Text = Strings.Tr("app_fs_menu");
        _restoreItem.Text = Strings.Tr("app_fs_restore");
        _retryItem.Text = Strings.Tr("app_update_retry");
        _offPref = AppPrefs.Load().DeckOffAtShutdown;
        _off.Visibility = (_offPref || _full) && !_disabled ? Visibility.Visible : Visibility.Collapsed;
        _volLabel.Text = Strings.Tr("app_row_volume");
        _brightLabel.Text = Strings.Tr("app_brightness");
        _enable.Content = Strings.Tr("app_deck_enable");
        _toggleItem.Text = Strings.Tr(_disabled ? "app_deck_enable" : "app_deck_disable");
        _deleteItem.Text = Strings.Tr("app_deck_delete");
        ToolTipService.SetToolTip(_more, Strings.Tr("app_deck_more"));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(_more, Strings.Tr("app_deck_more"));
        ToolTipService.SetToolTip(_rename, Strings.Tr("app_rename"));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(_rename, Strings.Tr("app_rename"));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(_volume, Strings.Tr("app_row_volume"));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(_bright, Strings.Tr("app_brightness"));
    }

    private void Show(string? error)
    {
        _message.Message = error ?? "";
        _message.IsOpen = error is not null;
    }

    private async Task SendLevels()
    {
        if (_pendingVol is { } v)
        {
            _pendingVol = null;
            Show(await _state.TryAsync(a => a.PostAsync("deck/volume", new { level = v })));
        }
        if (_pendingBright is { } b)
        {
            _pendingBright = null;
            Show(await _state.TryAsync(a => a.PostAsync("deck/brightness", new { level = b })));
        }
    }

    /// <summary>The display name lives in settings.json <c>deck_names</c> (shared with the
    /// host, which hands it out as each deck's <c>label</c>); the config id never changes.</summary>
    private async Task RenameAsync()
    {
        if (Root.XamlRoot is null || _state.Api is null) return;
        var box = new TextBox { Text = _label == _name ? "" : _label, PlaceholderText = _name, MaxLength = 40 };
        var body = new StackPanel { Spacing = 8 };
        body.Children.Add(box);
        body.Children.Add(new TextBlock
        {
            Text = Strings.Tr("app_rename_hint", ("id", _name)), TextWrapping = TextWrapping.Wrap,
            FontSize = 12, Foreground = Res("TextFillColorSecondaryBrush"),
        });
        var dlg = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, Title = Strings.Tr("app_rename_title"), Content = body,
            PrimaryButtonText = Strings.Tr("app_save"), CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Primary,
        };
        box.Loaded += (_, _) => { box.Focus(FocusState.Programmatic); box.SelectAll(); };
        if (await dlg.ShowAsync() != ContentDialogResult.Primary) return;
        var names = new Dictionary<string, string>();
        if (_state.Settings?["deck_names"] is System.Text.Json.Nodes.JsonObject cur)
            foreach (var kv in cur)
                if (kv.Value?.GetValueKind() == System.Text.Json.JsonValueKind.String) names[kv.Key] = kv.Value.GetValue<string>();
        var want = box.Text.Trim();
        if (want.Length == 0 || want == _name) names.Remove(_name);
        else names[_name] = want;
        Show(await _state.TryAsync(_ => _state.PutSettingsAsync(new { deck_names = names })));
    }

    private async Task<bool> ConfirmAsync(string title, string body, string primary)
    {
        if (Root.XamlRoot is null) return false;
        var dlg = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, Title = title,
            Content = new TextBlock { Text = body, TextWrapping = TextWrapping.Wrap },
            PrimaryButtonText = primary, CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Close,
        };
        return await dlg.ShowAsync() == ContentDialogResult.Primary;
    }

    /// <summary>A deck change through the host; the host refuses the last enabled deck
    /// (<c>last_deck</c>) and says why, and only a second, explicit yes goes ahead.</summary>
    private async Task DeckCallAsync(string action, Func<HostApi, bool, Task> call)
    {
        Show(await _state.TryAsync(async api =>
        {
            try { await call(api, false); }
            catch (HostApiException e) when (e.Code == "last_deck")
            {
                if (await ConfirmAsync(action, e.Message, Strings.Tr("app_deck_anyway"))) await call(api, true);
            }
        }));
    }

    private async Task SetEnabledAsync(bool enabled)
    {
        var action = Strings.Tr(enabled ? "app_deck_enable" : "app_deck_disable");
        if (!enabled && !await ConfirmAsync(action, Strings.Tr("app_deck_disable_q", ("name", _label)), action)) return;
        await DeckCallAsync(action, (api, force) =>
            api.PostAsync($"decks/{Uri.EscapeDataString(_name)}/enabled", new { enabled, force }));
    }

    private async Task DeleteAsync()
    {
        var action = Strings.Tr("app_deck_delete");
        if (!await ConfirmAsync(Strings.Tr("app_deck_delete_q_title", ("name", _label)),
                Strings.Tr("app_deck_delete_q", ("id", _name)), action)) return;
        await DeckCallAsync(action, (api, force) =>
            api.DeleteAsync($"decks/{Uri.EscapeDataString(_name)}" + (force ? "?force=1" : "")));
    }

    private static Brush Res(string k) => (Brush)Application.Current.Resources[k];

    public void Update(DeckView d, Snapshot snap)
    {
        _label = d.DisplayName;
        _title.Text = _label;
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(Root, _label);
        // this deck's own health: another deck being unplugged doesn't turn it amber
        var health = !d.Link && snap.Kind == "booting" && snap.Decks.Count == 1 ? DeckHealth.Booting : d.Health;
        var booting = health == DeckHealth.Booting;
        _disabled = d.Disabled;
        _toggleItem.Text = Strings.Tr(_disabled ? "app_deck_enable" : "app_deck_disable");
        var (bg, fg, text) = health switch
        {
            DeckHealth.Disabled => ("SubtleFillColorSecondaryBrush", "TextFillColorSecondaryBrush", Strings.Tr("app_deck_disabled")),
            DeckHealth.Ok => ("TdOkBg", "TdOk", "✓ " + Strings.Tr("app_all_good")),
            DeckHealth.Attention => ("TdWarnBg", "TdWarn", "▲ " + Strings.Tr("app_attention")),
            DeckHealth.Booting => ("TdWarnBg", "TdWarn", Strings.Tr("app_booting")),
            DeckHealth.Asleep => ("SubtleFillColorSecondaryBrush", "TextFillColorSecondaryBrush", Strings.Tr("app_screen_dark")),
            _ => ("TdBadBg", "TdBad", Strings.Tr("app_not_connected")),
        };
        _pill.Background = Res(bg);
        _pillText.Foreground = Res(fg);
        _pillText.Text = text;

        // not connected: a still frame, no polling (it used to flash "live mirror" every 2 s)
        var asleep = health == DeckHealth.Asleep;
        _mirror.SetIdle(d.Link ? null : Strings.Tr(d.Disabled ? "app_deck_disabled"
            : booting ? "app_booting_screen" : asleep ? "app_asleep" : "app_not_connected"));
        // switched off in the app: greyed out, only "Enable" (and the menu) left to do
        _mirror.Opacity = _rows.Opacity = d.Disabled ? 0.45 : 1;
        _sliders.Visibility = d.Disabled ? Visibility.Collapsed : Visibility.Visible;
        _full = d.IsFull;
        // J31: a deck in full setup can always be switched off from here
        _off.Visibility = (_offPref || d.IsFull) && !d.Disabled ? Visibility.Visible : Visibility.Collapsed;
        _enable.Visibility = d.Disabled ? Visibility.Visible : Visibility.Collapsed;
        if (!d.Link) _mirrorCaption.Text = d.Disabled ? Strings.Tr("app_deck_disabled_body") : "";

        var power = d.BatteryLevel is { } lvl
            ? Strings.Tr(d.OnBattery == true ? "pw_battery" : "pw_usb", ("level", $"{lvl} %")) : "—";
        var ha = (d.Ha ?? snap.Raw?["ha"]?.ToString()) switch
        {
            "ok" => Strings.Tr("app_ha_ok"),
            "down" => Strings.Tr("app_ha_down"),
            "auth" => Strings.Tr("app_ha_auth"),
            _ => Strings.Tr("app_ha_off"),
        };
        var rows = new List<(string, string)>
        {
            (Strings.Tr("app_row_link"), d.Link ? Strings.Tr("app_link_usb") : d.Disabled ? Strings.Tr("app_deck_disabled") : booting ? Strings.Tr("app_booting_screen") : asleep ? Strings.Tr("app_asleep") : Strings.Tr("app_not_connected")),
            (Strings.Tr("app_row_ha"), ha),
            (Strings.Tr("app_row_layout"), d.Layout is null ? "—" : d.Rev is null ? d.Layout : $"{d.Layout} · {d.Rev[..Math.Min(8, d.Rev.Length)]}"),
            (Strings.Tr("app_row_version"), (d.AppHint || d.UpdateState == "failed" ? "⚠ " : "") + d.VersionText),
            (Strings.Tr("app_row_setup"), Strings.Tr(d.IsFull ? "app_setup_full" : "app_setup_simple")),
            (d.Link ? Strings.Tr("app_row_power") : Strings.Tr("app_last_seen"), power),
            (Strings.Tr("app_row_screen"), d.ScreenLevel is { } sl ? Strings.Tr("app_screen_value", ("level", sl), ("bright", d.Bright ?? 100)) : "—"),
        };
        _rows.Children.Clear();
        _rows.RowDefinitions.Clear();
        for (var i = 0; i < rows.Count; i++)
        {
            _rows.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            var k = new TextBlock { Text = rows[i].Item1, Foreground = Res("TextFillColorSecondaryBrush") };
            var v = new TextBlock { Text = rows[i].Item2, TextWrapping = TextWrapping.Wrap };
            Grid.SetRow(k, i);
            Grid.SetRow(v, i);
            Grid.SetColumn(v, 1);
            _rows.Children.Add(k);
            _rows.Children.Add(v);
        }

        _setting = true;
        if (_pendingVol is null && d.Volume is { } vol) _volume.Value = vol;
        if (_pendingBright is null && d.Bright is { } br) _bright.Value = br;
        _setting = false;
        _volume.IsEnabled = _bright.IsEnabled = _off.IsEnabled = d.Link && _state.Api is not null;
        _reinstallItem.IsEnabled = d.Link && !d.Disabled && _state.Api is not null && d.UpdateState != "updating";
        _retryItem.Visibility = d.CanRetryUpdate ? Visibility.Visible : Visibility.Collapsed;
        _fullItem.Visibility = d.CanSetUpFully ? Visibility.Visible : Visibility.Collapsed;
        _fullItem.IsEnabled = d.Link && _state.Api is not null;
        _restoreItem.Visibility = d.IsFull && !d.Disabled ? Visibility.Visible : Visibility.Collapsed;
        _restoreItem.IsEnabled = d.Link && _state.Api is not null;
    }
}
