using System.Text.Json.Nodes;
using Microsoft.UI;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Microsoft.UI.Xaml.Navigation;
using Microsoft.UI.Xaml.Shapes;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// Layouts: the simple key editor (J12, LayoutsPage.Keys.cs), the layout as text (J29,
/// LayoutsPage.Text.cs) and a demo deck to try it. All logic is behind the host: edits
/// (layouts/edit), the key types (layouts/key, key_types.py), checks (layouts/check), save,
/// deploy and the demo (demo/*). The app draws nothing itself: both decks are deckrender.py
/// pictures (POST render); clicks become cells with DeckGeometry and keys with DeckSpec.
/// Every change is saved at once; Undo/Redo step back through this session's changes.
/// </summary>
public sealed partial class LayoutsPage : Page
{
    private const double AreaW = 480, AreaH = 272;
    private readonly AppState _state = App.Current.State;
    private readonly DispatcherTimer _livePoll = new() { Interval = TimeSpan.FromSeconds(2) };
    private string _id = "";
    private JsonObject _raw = new();
    private JsonNode? _check;
    private JsonNode? _demo;
    private bool _dirty, _loading, _live;
    private string? _selected;
    private (int Row, int Col)? _newCell;
    private string? _dragFrom;
    private string? _openPicker, _pressed;
    private double _holdProgress;           // the pressed key's hold bar, 0..1
    private SpecKey? _down;                 // a key that waits for its hold (or its lift)
    private int _downGen;                   // bumps on every press: stale hold timers stop
    private bool _held;                     // _down's hold already happened
    private (SpecKey Key, bool Hold)? _confirm; // the confirm overlay is open for this key
    private DateTime _confirmAt;
    // An open thermostat pop-over (a WinUI flyout, like the dimmer's), the set point its -/+
    // asked for, and the debounce that sends it (climate.ClimateControl's 1 s).
    private string? _openThermo;
    private double? _thermoPending;
    private readonly DispatcherTimer _thermoSend = new() { Interval = TimeSpan.FromSeconds(1) };
    private long _logSeen;
    private (int Row, int Col) _editCursor, _demoCursor;
    private int _gen;
    private bool _openCameras;              // opened with --page layouts:#cameras

    public LayoutsPage()
    {
        InitializeComponent();
        _livePoll.Tick += async (_, _) => await PollLive();
        _thermoSend.Tick += async (_, _) => await SendThermoTarget();
        InitText();
        InitKeys();
    }

    protected override async void OnNavigatedTo(NavigationEventArgs e)
    {
        if (e.Parameter is "#cameras") _openCameras = true;               // --page layouts:#cameras
        else if (e.Parameter is string item && item.Length > 0) _selected = item; // --page layouts:<key>
        Strings.LanguageChanged += OnLanguage;
        _state.PropertyChanged += OnState;
        Relabel();
        await LoadListsAsync();
    }

    protected override void OnNavigatedFrom(NavigationEventArgs e)
    {
        Strings.LanguageChanged -= OnLanguage;
        _state.PropertyChanged -= OnState;
        _livePoll.Stop();
        StopWatching();
    }

    // NavDeck can start straight onto this page (--page layouts, or the last page) before the
    // host is up: Api is still null then, LoadListsAsync finds nothing and the page stayed empty
    // until the user switched pages. Load once the host is there.
    private bool _listsLoaded, _listsLoading;

    private void OnState(object? sender, System.ComponentModel.PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(AppState.HostState) && Api is not null && !_listsLoaded && !_listsLoading)
            DispatcherQueue.TryEnqueue(async () => await LoadListsAsync());
    }

    private void OnLanguage() => DispatcherQueue.TryEnqueue(async () => { Relabel(); await RefreshAsync(); });

    private static Brush Res(string k) => (Brush)Application.Current.Resources[k];
    private HostApi? Api => _state.Api;

    private void Relabel()
    {
        _loading = true;
        Heading.Text = Strings.Tr("app_nav_layouts");
        CopyAs.Content = Strings.Tr("ed_copy");
        Deploy.Content = Strings.Tr("ed_deploy");
        TryIt.Header = Strings.Tr("app_se_try");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(TryIt, Strings.Tr("app_se_try"));
        Reset.Content = Strings.Tr("ed_reset");
        LogHead.Text = Strings.Tr("app_ed_log");
        ChecksHead.Text = Strings.Tr("ed_checks_head");
        HistoryHead.Text = Strings.Tr("app_history");
        var idx = Mode.SelectedIndex;
        Mode.Items.Clear();
        Mode.Items.Add(Strings.Tr("app_ed_preview"));
        Mode.Items.Add(Strings.Tr("app_ed_live"));
        Mode.SelectedIndex = idx < 0 ? 0 : idx;
        RelabelText();
        RelabelKeys();
        _loading = false;
        ShowLiveLook();
    }

    private void Say(string? error, string? ok = null)
    {
        Message.ActionButton = null;
        Message.Severity = error is null ? InfoBarSeverity.Success : InfoBarSeverity.Error;
        Message.Message = error ?? ok ?? "";
        Message.IsOpen = Message.Message.Length > 0;
    }

    private async Task<JsonNode?> Call(Func<HostApi, Task<JsonNode?>> f)
    {
        if (Api is null) return null;
        try { return await f(Api); }
        catch (HostApiException e) { Say(e.Message); }
        catch (HttpRequestException e) { Say(e.Message); }
        return null;
    }

    // -- lists ------------------------------------------------------------------------------

    private async Task LoadListsAsync()
    {
        if (_listsLoading) return;
        _listsLoading = true;
        try { await LoadListsCoreAsync(); }
        finally { _listsLoading = false; }
    }

    private async Task LoadListsCoreAsync()
    {
        var lays = await Call(a => a.GetAsync("layouts"));
        var decks = await Call(a => a.GetAsync("decks"));
        if (lays is null) return;
        _listsLoaded = true;
        _loading = true;
        LayoutBox.Items.Clear();
        foreach (var l in lays["layouts"]!.AsArray())
            LayoutBox.Items.Add(new ComboBoxItem { Tag = l!["id"]!.GetValue<string>(), Content = $"{l["title"]} ({l["id"]})" });
        DeckBox.Items.Clear();
        string? firstLayout = null;
        foreach (var d in decks?["decks"]?.AsArray() ?? [])
        {
            DeckBox.Items.Add(new ComboBoxItem { Tag = d!["name"]!.GetValue<string>(), Content = _state.Snapshot.Label(d["name"]!.GetValue<string>()) });
            firstLayout ??= d["layout"]?.GetValue<string>();
        }
        DeckBox.SelectedIndex = DeckBox.Items.Count > 0 ? 0 : -1;
        var want = _id.Length > 0 ? _id : firstLayout;
        var i = LayoutBox.Items.Cast<ComboBoxItem>().ToList().FindIndex(x => (string)x.Tag == want);
        LayoutBox.SelectedIndex = Math.Max(0, i);
        _loading = false;
        if (LayoutBox.SelectedItem is ComboBoxItem { Tag: string id }) await OpenAsync(id);
        await LoadHistoryAsync();
    }

    /// <summary>Deploys and deck app installs from this PC, newest first (host history.json).</summary>
    private async Task LoadHistoryAsync()
    {
        var res = await Call(a => a.GetAsync("history"));
        History.Items.Clear();
        var items = res?["history"]?.AsArray() ?? [];
        if (items.Count == 0)
        {
            History.Items.Add(new TextBlock { Text = Strings.Tr("app_history_empty"), Foreground = Res("TextFillColorSecondaryBrush") });
            return;
        }
        foreach (var h in items)
        {
            if (h is null) continue;
            var ok = h["ok"]?.GetValue<bool>() == true;
            var when = DateTimeOffset.FromUnixTimeMilliseconds((long)((h["ts"]?.GetValue<double>() ?? 0) * 1000)).ToLocalTime();
            var what = h["kind"]?.GetValue<string>() switch
            {
                "install" => Strings.Tr("app_hist_install", ("deck", h["deck"]?.ToString())),
                "update" => Strings.Tr("app_hist_update", ("deck", h["deck"]?.ToString())) + (h["version"]?.ToString() is { Length: > 0 } v ? $" {v}" : ""),
                "setup" => Strings.Tr(h["mode"]?.ToString() == "full" ? "app_hist_setup" : "app_hist_restore", ("deck", h["deck"]?.ToString())),
                _ => Strings.Tr("app_hist_deploy", ("layout", h["layout"]?.ToString()), ("deck", h["deck"]?.ToString())),
            };
            var t = new TextBlock { Text = $"{(ok ? "✓" : "●")}  {when:dd-MM HH:mm}  {what}", TextWrapping = TextWrapping.Wrap };
            t.Foreground = ok ? Res("TextFillColorPrimaryBrush") : Res("TdBad");
            var last = h["lines"]?.AsArray().LastOrDefault()?.GetValue<string>();
            if (!string.IsNullOrEmpty(last)) ToolTipService.SetToolTip(t, last);
            History.Items.Add(t);
        }
    }

    private string Deck => (DeckBox.SelectedItem as ComboBoxItem)?.Tag as string ?? "";

    private async Task OpenAsync(string id)
    {
        var lay = await Call(a => a.GetAsync($"layouts/{id}"));
        if (lay is null) return;
        if (_id.Length > 0 && _id != id) _selected = null; // keep a deep-linked key on first open
        if (_id != id) ClearHistory();
        _id = id;
        _raw = lay["raw"]!.AsObject();
        _dirty = false;
        _sync.VisualChanged();
        WatchFile(lay["path"]?.GetValue<string>() ?? "");
        _newCell = null;
        _openPicker = null;
        _openThermo = null;
        _thermoPending = null;
        _logSeen = 0;
        DemoLog.Items.Clear();
        await RefreshAsync();
        await ShowPanelAsync();
        if (_openCameras)
        {
            _openCameras = false;
            EditorTabs.SelectedIndex = 2; // EditorTabs_Changed shows them
        }
        else if (CameraTab) await ShowCamerasAsync();
    }

    // -- refresh: checks, demo, pictures ------------------------------------------------------

    private async Task RefreshAsync()
    {
        if (_id.Length == 0 || Api is null) return;
        SyncGridBoxes();
        var gen = ++_gen;
        var check = await Call(a => a.PostAsync("layouts/check", new { id = _id, raw = _raw, deck = Deck, lang = Strings.Language }));
        var demo = await Call(a => a.PostAsync("demo/load", new { id = _id, raw = _raw, lang = Strings.Language }));
        if (gen != _gen) return;
        _check = check;
        if (demo is not null) _demo = demo;
        var decks = _check?["decks"]?.AsArray().Select(d => _state.Snapshot.Label(d!.GetValue<string>())).ToList() ?? [];
        InUse.Text = (decks.Count > 0 ? Strings.Tr("ed_on_decks", ("decks", string.Join(", ", decks))) : Strings.Tr("ed_on_no_deck"))
                     + (_dirty ? " • " + Strings.Tr("app_ed_unsaved") : "");
        Deploy.IsEnabled = _check?["ok"]?.GetValue<bool>() == true && Deck.Length > 0;
        RenderChecks();
        ShowCanonicalText();
        await RenderEditAsync();
        await RenderDemoAsync();
        AppendLog();
    }

    private (int W, int H) Screen()
    {
        var s = _check?["caps"]?["screen"]?.AsArray();
        return s is { Count: 2 } ? (s[0]!.GetValue<int>(), s[1]!.GetValue<int>()) : DeckGeometry.DefaultScreen;
    }

    private DeckGeometry Geo(JsonNode? spec)
    {
        var (w, h) = Screen();
        return new DeckGeometry(w, h, spec?["rows"]?.GetValue<int>() ?? 1, spec?["cols"]?.GetValue<int>() ?? 1);
    }

    private async Task SetImage(Image target, object body)
    {
        if (Api is null) return;
        try
        {
            var png = await Api.PostBytesAsync("render", body);
            var bmp = new BitmapImage();
            using var ms = new MemoryStream(png);
            await bmp.SetSourceAsync(ms.AsRandomAccessStream());
            target.Source = bmp;
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(e.Message); }
    }

    private double Zoom => Math.Clamp((XamlRoot?.RasterizationScale ?? 1) * AreaW / Screen().W, 0.75, 3);

    private async Task RenderEditAsync()
    {
        var spec = _check?["loose_spec"];
        if (spec is null) return;
        await SetImage(EditImage, new { spec, view = _demo?["view"], light = "green", deck = Deck, zoom = Zoom });
        DrawOverlay(spec);
    }

    private void DrawOverlay(JsonNode spec)
    {
        EditOverlay.Children.Clear();
        var geo = Geo(spec);
        var (w, _) = Screen();
        var k = AreaW / w;
        var errors = (_check?["issues"]?.AsArray() ?? []).Where(i => i?["level"]?.GetValue<string>() == "error")
            .Select(i => i?["item"]?.GetValue<string>()).OfType<string>().ToHashSet();
        foreach (var key in DeckSpec.Keys(spec).Where(x => x.Row >= 0))
        {
            var sel = key.Id == _selected;
            if (!sel && !errors.Contains(key.Id)) continue;
            Box(geo.KeyBox(key.Row, key.Col), sel ? Colors.DeepSkyBlue : Colors.IndianRed);
        }
        var keys = DeckSpec.Keys(spec).Where(x => x.Row >= 0).Select(x => (x.Row, x.Col)).ToHashSet();
        for (var r = 0; r < geo.Rows; r++)
            for (var c0 = 0; c0 < geo.Cols; c0++)
                if (!keys.Contains((r, c0))) Plus(geo.KeyBox(r, c0));
        if (_newCell is { } c) Box(geo.KeyBox(c.Row, c.Col), Colors.DeepSkyBlue);
        if (EditFocus.FocusState != FocusState.Unfocused)
        {
            var cur = geo.KeyBox(Math.Min(_editCursor.Row, geo.Rows - 1), Math.Min(_editCursor.Col, geo.Cols - 1));
            Box(cur, Colors.White, dashed: true);
        }

        void Box((double L, double T, double R, double B) b, Windows.UI.Color color, bool dashed = false)
        {
            var r = CursorBox(b, k, color, dashed);
            EditOverlay.Children.Add(r);
        }

        // an empty cell says what a click does there: add a key
        void Plus((double L, double T, double R, double B) b)
        {
            var size = (b.R - b.L) * k;
            var t = new TextBlock
            {
                Text = "+", FontSize = size * 0.5, Width = size, Height = size, TextAlignment = TextAlignment.Center,
                Foreground = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 0x8A, 0x8F, 0x98)),
                LineHeight = size, LineStackingStrategy = LineStackingStrategy.BlockLineHeight,
            };
            // the deck's own name says "empty cell" to a screen reader (Announce); no "+" noise
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetAccessibilityView(t, Microsoft.UI.Xaml.Automation.Peers.AccessibilityView.Raw);
            Canvas.SetLeft(t, b.L * k);
            Canvas.SetTop(t, b.T * k - size * 0.04);
            EditOverlay.Children.Add(t);
        }
    }

    /// <summary>A 2 px ring around a key box (Foundations: visible focus), in screen DIPs.</summary>
    private static Rectangle CursorBox((double L, double T, double R, double B) b, double k, Windows.UI.Color color, bool dashed)
    {
        var r = new Rectangle
        {
            Width = (b.R - b.L) * k + 6, Height = (b.B - b.T) * k + 6, RadiusX = 9, RadiusY = 9,
            Stroke = new SolidColorBrush(color), StrokeThickness = dashed ? 2 : 2.5,
        };
        if (dashed) r.StrokeDashArray = [3, 2];
        Canvas.SetLeft(r, b.L * k - 3);
        Canvas.SetTop(r, b.T * k - 3);
        return r;
    }

    private static string KindName(string kind) =>
        kind switch
        {
            "tile" => Strings.Tr("ed_kind_tile"),
            "picker" => Strings.Tr("ed_kind_picker"),
            "dimmer" => "dimmer",
            _ => Strings.Tr("ed_kind_button"),
        } is var s && s.IndexOf(" (", StringComparison.Ordinal) is var i and > 0 ? s[..i] : kind;

    /// <summary>Tell Narrator what the keyboard cursor is on (and keep it as the element's name).</summary>
    private void Announce(Control target, JsonNode? spec, (int Row, int Col) at, string? openPicker)
    {
        var text = GridCursor.Describe(at, DeckSpec.At(spec, openPicker, at.Row, at.Col), KindName, Strings.Tr("app_ed_empty_cell"));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(target, text);
        Microsoft.UI.Xaml.Automation.Peers.FrameworkElementAutomationPeer.FromElement(target)?.RaiseNotificationEvent(
            Microsoft.UI.Xaml.Automation.Peers.AutomationNotificationKind.ActionCompleted,
            Microsoft.UI.Xaml.Automation.Peers.AutomationNotificationProcessing.ImportantMostRecent, text, "navdeck-cursor");
    }

    private void Edit_FocusChanged(object sender, RoutedEventArgs e)
    {
        if (_check?["loose_spec"] is { } spec)
        {
            DrawOverlay(spec);
            if (EditFocus.FocusState != FocusState.Unfocused) Announce(EditFocus, spec, _editCursor, null);
        }
    }

    private async void Edit_KeyDown(object sender, KeyRoutedEventArgs e)
    {
        var spec = _check?["loose_spec"];
        if (spec is null) return;
        var geo = Geo(spec);
        var alt = Microsoft.UI.Input.InputKeyboardSource.GetKeyStateForCurrentThread(Windows.System.VirtualKey.Menu)
                  .HasFlag(Windows.UI.Core.CoreVirtualKeyStates.Down);
        (int dr, int dc)? dir = e.Key switch
        {
            Windows.System.VirtualKey.Left => (0, -1), Windows.System.VirtualKey.Right => (0, 1),
            Windows.System.VirtualKey.Up => (-1, 0), Windows.System.VirtualKey.Down => (1, 0),
            _ => null,
        };
        var here = DeckSpec.At(spec, null, _editCursor.Row, _editCursor.Col);
        if (dir is { } d)
        {
            e.Handled = true;
            var to = GridCursor.Move(_editCursor, d.dr, d.dc, geo.Rows, geo.Cols);
            if (alt && here is not null && to != _editCursor)
            {
                _selected = here.Id;
                _editCursor = to;
                await EditAsync(new { op = "move", id = here.Id, row = to.Row, col = to.Col });
            }
            else
            {
                _editCursor = to;
                DrawOverlay(spec);
            }
            Announce(EditFocus, _check?["loose_spec"], _editCursor, null);
            return;
        }
        switch (e.Key)
        {
            case Windows.System.VirtualKey.Enter or Windows.System.VirtualKey.Space:
                e.Handled = true;
                await ShowCellAsync(_editCursor);
                break;
            case Windows.System.VirtualKey.Delete when here is not null:
                e.Handled = true;
                _selected = here.Id;
                await RemoveSelectedAsync();
                EditFocus.Focus(FocusState.Keyboard);
                break;
            case Windows.System.VirtualKey.Escape:
                e.Handled = true;
                _selected = null;
                _newCell = null;
                DrawOverlay(spec);
                await ShowPanelAsync();
                break;
        }
    }

    private void Demo_FocusChanged(object sender, RoutedEventArgs e)
    {
        DrawDemoCursor();
        if (DemoFocus.FocusState != FocusState.Unfocused) Announce(DemoFocus, _demo?["spec"], _demoCursor, _openPicker);
    }

    private void DrawDemoCursor()
    {
        DemoOverlay.Children.Clear();
        var spec = _demo?["spec"];
        if (spec is null || DemoFocus.FocusState == FocusState.Unfocused) return;
        var geo = Geo(spec);
        var (w, _) = Screen();
        DemoOverlay.Children.Add(CursorBox(geo.KeyBox(Math.Min(_demoCursor.Row, geo.Rows - 1), Math.Min(_demoCursor.Col, geo.Cols - 1)),
                                           AreaW / w, Colors.White, dashed: true));
    }

    private async void Demo_KeyDown(object sender, KeyRoutedEventArgs e)
    {
        var spec = _demo?["spec"];
        if (spec is null) return;
        var geo = Geo(spec);
        if (_confirm is not null)
        {
            // the confirm overlay is modal: Enter/Space = the tick, Esc = cancel
            if (e.Key is Windows.System.VirtualKey.Space or Windows.System.VirtualKey.Enter or Windows.System.VirtualKey.Escape)
            {
                e.Handled = true;
                await ConfirmDecide(e.Key != Windows.System.VirtualKey.Escape);
            }
            return;
        }
        (int dr, int dc)? dir = e.Key switch
        {
            Windows.System.VirtualKey.Left => (0, -1), Windows.System.VirtualKey.Right => (0, 1),
            Windows.System.VirtualKey.Up => (-1, 0), Windows.System.VirtualKey.Down => (1, 0),
            _ => null,
        };
        if (dir is { } d)
        {
            e.Handled = true;
            _demoCursor = GridCursor.Move(_demoCursor, d.dr, d.dc, geo.Rows, geo.Cols);
            DrawDemoCursor();
            Announce(DemoFocus, spec, _demoCursor, _openPicker);
            return;
        }
        if (e.Key is Windows.System.VirtualKey.Space or Windows.System.VirtualKey.Enter)
        {
            e.Handled = true;
            var key = DeckSpec.At(spec, _openPicker, _demoCursor.Row, _demoCursor.Col);
            var (w, _) = Screen();
            var box = geo.KeyBox(_demoCursor.Row, _demoCursor.Col);
            var k = AreaW / w;
            var shift = Microsoft.UI.Input.InputKeyboardSource.GetKeyStateForCurrentThread(Windows.System.VirtualKey.Shift)
                .HasFlag(Windows.UI.Core.CoreVirtualKeyStates.Down);
            await ActivateDemoAsync(key, new Windows.Foundation.Point((box.L + box.R) / 2 * k, (box.T + box.B) / 2 * k),
                                    hold: shift); // Shift+Space/Enter = hold
            Announce(DemoFocus, _demo?["spec"], _demoCursor, _openPicker);
        }
        else if (e.Key == Windows.System.VirtualKey.Escape && _openPicker is not null)
        {
            e.Handled = true;
            await ActivateDemoAsync(null, default);
        }
    }

    private async Task RenderDemoAsync()
    {
        var spec = _demo?["spec"];
        if (spec is null) return;
        var state = _demo!;
        var view = state["view"];
        if (_openThermo is not null && _thermoPending is { } pending && view is not null)
        {
            view = view.DeepClone();  // the deck shows the asked set point until HA has it
            if (view["climates"]?[_openThermo] is JsonObject c) c["target"] = pending;
        }
        await SetImage(DemoImage, new
        {
            spec, view, light = state["light"]?.GetValue<string>() ?? "green",
            deck = Deck, zoom = Zoom, open_picker = _openPicker, pressed = _pressed,
            hold_progress = _holdProgress, confirm = _confirm?.Key.Id,
        });
        DrawDemoCursor();
        DemoMode.Text = state["stale"]?.GetValue<bool>() == true ? Strings.Tr("ed_demo_stale")
            : _live ? Strings.Tr("ed_mode_live") : Strings.Tr("ed_mode_looks");
        DemoMode.Foreground = _live ? Res("TdBad") : Res("TextFillColorSecondaryBrush");
    }

    private void AppendLog()
    {
        foreach (var e in _demo?["log"]?.AsArray() ?? [])
        {
            var id = e?["id"]?.GetValue<long>() ?? 0;
            if (id <= _logSeen) continue;
            _logSeen = id;
            Log(e!["text"]?.GetValue<string>() ?? "", e["level"]?.GetValue<string>() == "error");
        }
    }

    private void Log(string text, bool error = false)
    {
        var t = new TextBlock { Text = $"{DateTime.Now:HH:mm:ss}  {text}", FontFamily = new FontFamily("Cascadia Mono, Consolas"), FontSize = 12, TextWrapping = TextWrapping.Wrap };
        if (error) t.Foreground = Res("TdBad");
        DemoLog.Items.Add(t);
        while (DemoLog.Items.Count > 60) DemoLog.Items.RemoveAt(0);
        DemoLog.ScrollIntoView(t);
    }

    private void RenderChecks()
    {
        Checks.Items.Clear();
        // errors and warnings only: the "+" on the deck picture already shows the empty cells
        var issues = (_check?["issues"]?.AsArray() ?? []).Where(i => i?["level"]?.GetValue<string>() is "error" or "warning").ToList();
        if (issues.Count == 0)
        {
            Checks.Items.Add(new TextBlock { Text = "✓ " + Strings.Tr("ed_no_problems"), Foreground = Res("TdOk") });
            return;
        }
        foreach (var i in issues)
        {
            var level = i!["level"]!.GetValue<string>();
            var glyph = level switch { "error" => "●", "warning" => "▲", _ => "i" };
            var t = new TextBlock
            {
                Text = $"{glyph}  {i["message"]}", TextWrapping = TextWrapping.Wrap,
                Tag = i["item"]?.GetValue<string>(),
                Foreground = level switch { "error" => Res("TdBad"), "warning" => Res("TdWarn"), _ => Res("TextFillColorSecondaryBrush") },
            };
            Checks.Items.Add(t);
        }
    }

    private async void Checks_ItemClick(object sender, ItemClickEventArgs e)
    {
        if (e.ClickedItem is TextBlock { Tag: string item })
        {
            _selected = item;
            _newCell = null;
            await RefreshAsync();
            await ShowPanelAsync();
        }
    }

    // -- edits ------------------------------------------------------------------------------

    /// <summary>Apply edits, remember the layout before them (Undo) and save at once. Null:
    /// refused (the message says why), nothing changed.</summary>
    private async Task<JsonNode?> EditAsync(params object[] ops)
    {
        var res = await Call(a => a.PostAsync("layouts/edit", new { id = _id, raw = _raw, ops }));
        if (res is null) return null;
        Remember();
        _raw = res["raw"]!.AsObject();
        _dirty = true;
        _sync.VisualChanged();
        Say(null);
        await SaveNowAsync();
        await RefreshAsync();
        return res;
    }

    private (int Row, int Col)? CellUnder(PointerRoutedEventArgs e, UIElement area, JsonNode? spec)
    {
        var p = e.GetCurrentPoint(area).Position;
        var (w, h) = Screen();
        return Geo(spec).CellAt(p.X * w / AreaW, p.Y * h / AreaH);
    }

    private void Edit_PointerPressed(object sender, PointerRoutedEventArgs e)
    {
        var spec = _check?["loose_spec"];
        var cell = CellUnder(e, EditArea, spec);
        _dragFrom = cell is { } c ? DeckSpec.At(spec, null, c.Row, c.Col)?.Id : null;
        EditArea.CapturePointer(e.Pointer);
    }

    private async void Edit_PointerReleased(object sender, PointerRoutedEventArgs e)
    {
        EditArea.ReleasePointerCapture(e.Pointer);
        var spec = _check?["loose_spec"];
        var cell = CellUnder(e, EditArea, spec);
        if (cell is not { } c) return;
        var at = DeckSpec.At(spec, null, c.Row, c.Col)?.Id;
        if (_dragFrom is not null && at != _dragFrom)
        {
            var from = _dragFrom;
            _dragFrom = null;
            _selected = from;
            _newCell = null;
            _replacing = null;
            await EditAsync(new { op = "move", id = from, row = c.Row, col = c.Col });
            await ShowPanelAsync();
            return;
        }
        _dragFrom = null;
        _editCursor = c;
        await ShowCellAsync(c);
    }

    // -- header actions ---------------------------------------------------------------------

    private async void LayoutBox_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_loading || LayoutBox.SelectedItem is not ComboBoxItem { Tag: string id } || id == _id) return;
        await OpenAsync(id);
    }

    private async void DeckBox_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_loading) await RefreshAsync();
    }

    private async Task<bool> SaveAsync(bool isNew)
    {
        if (!isNew && _sync.UserText && !await CheckTextAsync(use: true)) return false; // edited text: use it first
        var res = await Call(a => a.PostAsync("layouts/save", new { id = _id, raw = _raw, @new = isNew }));
        if (res is null) return false;
        _dirty = false;
        if (res["path"]?.GetValue<string>() == _path) _diskText = ReadDisk(); // our own write: no reload
        Say(null, Strings.Tr("ed_saved", ("path", res["path"]?.GetValue<string>() ?? _id)));
        await LoadListsAsync();
        return true;
    }

    private async Task<bool> Confirm(string text, string yes)
    {
        var dlg = new ContentDialog
        {
            XamlRoot = XamlRoot, Content = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap },
            PrimaryButtonText = yes, CloseButtonText = Strings.Tr("app_cancel"), DefaultButton = ContentDialogButton.Close,
        };
        return await dlg.ShowAsync() == ContentDialogResult.Primary;
    }

    private async void CopyAs_Click(object sender, RoutedEventArgs e)
    {
        var box = new TextBox { PlaceholderText = Strings.Tr("ed_copy_prompt"), Width = 360 };
        var dlg = new ContentDialog
        {
            XamlRoot = XamlRoot, Title = Strings.Tr("ed_copy"), Content = box,
            PrimaryButtonText = Strings.Tr("app_ed_copy_go"), CloseButtonText = Strings.Tr("app_cancel"), DefaultButton = ContentDialogButton.Primary,
        };
        if (await dlg.ShowAsync() != ContentDialogResult.Primary || box.Text.Trim().Length == 0) return;
        var old = _id;
        _id = box.Text.Trim();
        if (!await SaveAsync(isNew: true)) _id = old;
    }

    private async void Deploy_Click(object sender, RoutedEventArgs e)
    {
        var q = _dirty ? Strings.Tr("ed_deploy_save_q", ("layout", _id), ("deck", Deck)) : Strings.Tr("ed_deploy_q", ("layout", _id), ("deck", Deck));
        if (!await Confirm(q, Strings.Tr("app_ed_deploy_go"))) return;
        if (_dirty && !await SaveAsync(false)) return;
        var job = await Call(a => a.PostAsync("deploy", new { layout = _id, deck = Deck }));
        if (job is null) return;
        Say(null, Strings.Tr("ed_deploying", ("layout", _id), ("deck", Deck)));
        Message.Severity = InfoBarSeverity.Informational;
        var jid = job["id"]!.GetValue<string>();
        for (var i = 0; i < 120; i++)
        {
            await Task.Delay(500);
            job = await Call(a => a.GetAsync($"jobs/{jid}"));
            var st = job?["state"]?.GetValue<string>();
            if (st is null or "running") continue;
            var lines = string.Join("\n", job!["lines"]!.AsArray().Select(l => l!.GetValue<string>()));
            if (st == "done") Say(null, Strings.Tr("ed_deploy_ok", ("layout", _id), ("deck", Deck)));
            else Say(Strings.Tr("ed_deploy_failed", ("layout", _id), ("deck", Deck)) + "\n" + lines);
            break;
        }
        await RefreshAsync();
        await LoadHistoryAsync();
    }

    // -- demo deck --------------------------------------------------------------------------

    private async void Mode_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_loading || Api is null) return;
        var wantLive = Mode.SelectedIndex == 1;
        if (wantLive == _live) return;
        if (wantLive)
        {
            var dlg = new ContentDialog
            {
                XamlRoot = XamlRoot, Title = Strings.Tr("app_ed_turn_live"),
                Content = new TextBlock { Text = Strings.Tr("ed_live_q"), TextWrapping = TextWrapping.Wrap },
                PrimaryButtonText = Strings.Tr("app_ed_turn_live"), CloseButtonText = Strings.Tr("app_cancel"),
                DefaultButton = ContentDialogButton.Close,
            };
            if (await dlg.ShowAsync() != ContentDialogResult.Primary)
            {
                _loading = true;
                Mode.SelectedIndex = 0;
                _loading = false;
                return;
            }
        }
        var res = await Call(a => a.PostAsync("demo/live", new { on = wantLive, confirm = wantLive }));
        if (res is null)
        {
            _loading = true;
            Mode.SelectedIndex = _live ? 1 : 0;
            _loading = false;
            return;
        }
        _live = res["live"]?.GetValue<bool>() == true;
        _demo = res;
        if (_live) _livePoll.Start(); else _livePoll.Stop();
        ShowLiveLook();
        AppendLog();
        await RenderDemoAsync();
    }

    /// <summary>LIVE is hard to miss (pain point 14): red frame, red tag, red mode line.</summary>
    private void ShowLiveLook()
    {
        LiveTag.Visibility = _live ? Visibility.Visible : Visibility.Collapsed;
        DemoFrame.BorderBrush = _live ? new SolidColorBrush(Windows.UI.Color.FromArgb(255, 0xC4, 0x2B, 0x1C)) : new SolidColorBrush(Colors.Transparent);
    }

    private async Task PollLive()
    {
        if (!_live) return;
        var st = await Call(a => a.GetAsync("demo"));
        if (st is null) return;
        _demo = st;
        AppendLog();
        await RenderDemoAsync();
    }

    private async void Reset_Click(object sender, RoutedEventArgs e)
    {
        var st = await Call(a => a.PostAsync("demo/reset"));
        if (st is null) return;
        _demo = st;
        _openPicker = null;
        _openThermo = null;
        _thermoPending = null;
        _confirm = null;
        _down = null;
        _downGen++;
        _pressed = null;
        _holdProgress = 0;
        DemoLog.Items.Clear();
        _logSeen = 0;
        await RenderDemoAsync();
    }

    private async void Demo_PointerPressed(object sender, PointerRoutedEventArgs e)
    {
        var spec = _demo?["spec"];
        if (spec is null) return;
        var pt = e.GetCurrentPoint(DemoArea).Position;
        if (await ConfirmClick(e, spec)) return;
        var cell = CellUnder(e, DemoArea, spec);
        if (cell is { } cc) _demoCursor = cc;
        await ActivateDemoAsync(cell is { } c ? DeckSpec.At(spec, _openPicker, c.Row, c.Col) : null, pt, e.Pointer);
    }

    /// <summary>A tap (or Space) on the demo deck: open/close a picker, a dimmer's fly-out,
    /// or press the key; null = a tap on no key (closes an open picker). With a mouse
    /// <paramref name="pointer"/>, a key with a hold or a confirm waits for the lift like the
    /// deck; from the keyboard Space/Enter is the tap and <paramref name="hold"/> (Shift) the hold.</summary>
    private async Task ActivateDemoAsync(SpecKey? key, Windows.Foundation.Point pt,
                                         Microsoft.UI.Xaml.Input.Pointer? pointer = null, bool hold = false)
    {
        var spec = _demo?["spec"];
        if (spec is null) return;
        if (key is null)
        {
            if (_openPicker is not null)
            {
                Log(Strings.Tr("ed_picker_closed", ("picker", _openPicker)));
                _openPicker = null;
                await RenderDemoAsync();
            }
            return;
        }
        if (key.Kind == "picker")
        {
            if (_openPicker == key.Id)
            {
                _openPicker = null;
                Log(Strings.Tr("ed_picker_closed", ("picker", key.Id)));
            }
            else
            {
                _openPicker = key.Id;
                Log(Strings.Tr("ed_picker_open", ("picker", key.Id), ("options", string.Join(", ", key.Options))));
            }
            await RenderDemoAsync();
            return;
        }
        if (key.Kind == "tile") return;
        if (pointer is null)
        {
            // keyboard: Space/Enter is the tap, Shift with it the hold
            if (hold && key.WaitsForHold) await DemoHold(key, pt);
            else await DemoTap(key, pt);
            return;
        }
        if (key.WaitsForHold || key.Confirm)
        {
            // Like the deck (Gesture.java): wait. A lift before HoldMs is the tap
            // (Demo_PointerReleased), still down at HoldMs is the hold, never both.
            DemoArea.CapturePointer(pointer);
            _down = key;
            _held = false;
            _pressed = key.Id;
            _holdProgress = 0;
            var gen = ++_downGen;
            await RenderDemoAsync();
            if (!key.WaitsForHold) return;
            var t0 = DateTime.UtcNow;
            await Task.Delay(DeckGeometry.HoldFeedbackMs);
            while (gen == _downGen && _down == key)
            {
                var ms = (DateTime.UtcNow - t0).TotalMilliseconds;
                if (ms >= DeckGeometry.HoldMs)
                {
                    _held = true;
                    _down = null;
                    _pressed = null;
                    _holdProgress = 0;
                    await DemoHold(key, pt);
                    return;
                }
                _holdProgress = Math.Clamp((ms - DeckGeometry.HoldFeedbackMs) / (DeckGeometry.HoldMs - DeckGeometry.HoldFeedbackMs), 0, 1);
                await RenderDemoAsync();
                await Task.Delay(90);
            }
            return;
        }
        await DemoTap(key, pt);
    }

    private async void Demo_PointerReleased(object sender, PointerRoutedEventArgs e)
    {
        var key = _down;
        if (key is null) return;
        DemoArea.ReleasePointerCapture(e.Pointer);
        var spec = _demo?["spec"];
        var cell = CellUnder(e, DemoArea, spec);
        var still = cell is { } c && c.Row == key.Row && c.Col == key.Col;
        _down = null;
        _downGen++;
        _pressed = null;
        _holdProgress = 0;
        if (!still || _held)
        {
            await RenderDemoAsync();
            return;
        }
        await DemoTap(key, e.GetCurrentPoint(DemoArea).Position);
    }

    private async void Demo_PointerExited(object sender, PointerRoutedEventArgs e)
    {
        if (_down is null || DemoArea.PointerCaptures?.Count > 0) return;
        _down = null; // slid off: nothing happens, like the deck
        _downGen++;
        _pressed = null;
        _holdProgress = 0;
        await RenderDemoAsync();
    }

    /// <summary>The tap: a dimmer's fader (unless it opens on hold), a thermostat's fly-out,
    /// the confirm overlay, or a press.</summary>
    private async Task DemoTap(SpecKey key, Windows.Foundation.Point pt)
    {
        if (key.Dimmer && !key.FlyoutOnHold) { DimmerFlyout(key.Id, pt); return; }
        if (key.Thermostat) { ThermoFlyout(key, pt); return; }
        if (key.Confirm) { await OpenConfirm(key, false); return; }
        await DemoPress(key, "press", false);
    }

    private async Task DemoHold(SpecKey key, Windows.Foundation.Point pt)
    {
        if (key.FlyoutOnHold) { await RenderDemoAsync(); DimmerFlyout(key.Id, pt); return; }
        if (key.HoldConfirm) { await OpenConfirm(key, true); return; }
        await DemoPress(key, "hold", false);
    }

    /// <summary>One press (tap) or hold to the demo, as the deck sends it.</summary>
    private async Task DemoPress(SpecKey key, string ev, bool confirmed)
    {
        var spec = _demo?["spec"];
        var wasOption = _openPicker is not null && key.Row >= 0 && DeckSpec.Keys(spec).FirstOrDefault(k => k.Id == _openPicker)?.Options.Contains(key.Id) == true;
        var res = await Call(a => a.PostAsync("demo/press", new { button = key.Id, @event = ev, confirmed }));
        if (res is null) return;
        _demo = res["state"];
        if (wasOption) _openPicker = null;
        _pressed = key.Id;
        AppendLog();
        await RenderDemoAsync();
        await Task.Delay(140); // the deck's press flash
        _pressed = null;
        await RenderDemoAsync();
    }

    /// <summary>The deck's confirm overlay, drawn by deckrender: the key's icon, a cross and a
    /// tick in the middle row. The next click decides (the tick: go ahead, else cancel).</summary>
    private async Task OpenConfirm(SpecKey key, bool hold)
    {
        _confirm = (key, hold);
        _confirmAt = DateTime.UtcNow;
        await Note(Strings.Tr("ed_confirm_open", ("button", hold ? Strings.Tr("ed_held", ("button", key.Id)) : key.Id)));
        await RenderDemoAsync();
    }

    /// <summary>A click while the confirm overlay is open. True: it was the overlay's.</summary>
    private async Task<bool> ConfirmClick(PointerRoutedEventArgs e, JsonNode spec)
    {
        if (_confirm is not { } cf) return false;
        if ((DateTime.UtcNow - _confirmAt).TotalMilliseconds < 300) return true; // bounce, as the deck
        int rows = spec["rows"]?.GetValue<int>() ?? 1, cols = spec["cols"]?.GetValue<int>() ?? 1;
        var cells = DeckGeometry.ConfirmCells(rows, cols, cf.Key.Row, cf.Key.Col);
        var cell = CellUnder(e, DemoArea, spec);
        await ConfirmDecide(cell is { } c && c.Row == cells.Row && c.Col == cells.Ok);
        return true;
    }

    /// <summary>The overlay's answer: the tick (or Enter) sends the action as confirmed,
    /// anything else (or Esc) cancels.</summary>
    private async Task ConfirmDecide(bool ok)
    {
        if (_confirm is not { } cf) return;
        _confirm = null;
        if (ok)
        {
            await RenderDemoAsync();
            if (cf.Hold && cf.Key.FlyoutOnHold) return;
            await DemoPress(cf.Key, cf.Hold ? "hold" : "press", true);
        }
        else
        {
            await Note(Strings.Tr("ed_confirm_cancel", ("button", cf.Key.Id)));
            await RenderDemoAsync();
        }
    }

    private async Task Note(string text)
    {
        var st = await Call(a => a.PostAsync("demo/note", new { text }));
        if (st is null) { Log(text); return; }
        _demo = st;
        AppendLog();
    }

    /// <summary>A thermostat key: the deck's pop-over as a WinUI flyout over the demo, its
    /// columns as on the deck: the set point with -/+ (sent 1 s after the last press, like the
    /// bridge), the HVAC modes, the fan modes and the presets (sent at once). A click outside
    /// closes it, sending a set point still waiting.</summary>
    private void ThermoFlyout(SpecKey key, Windows.Foundation.Point at)
    {
        var id = key.Id;
        _openThermo = id;
        _thermoPending = null;
        JsonNode? Clim() => _demo?["view"]?["climates"]?[id];
        double Num(string k, double d) => Clim()?[k] is JsonValue v && v.TryGetValue<double>(out var x) ? x : d;
        double? Target() => _thermoPending ?? (Clim()?["target"] is JsonValue tv && tv.TryGetValue<double>(out var t) ? t : null);
        static string Deg(double v) => v.ToString(Math.Abs(v - Math.Round(v)) < 0.05 ? "0" : "0.0", System.Globalization.CultureInfo.InvariantCulture) + "°";
        var setText = new TextBlock { FontSize = 28, HorizontalAlignment = HorizontalAlignment.Center };
        var curText = new TextBlock { HorizontalAlignment = HorizontalAlignment.Center, Foreground = Res("TextFillColorSecondaryBrush") };
        var actText = new TextBlock { HorizontalAlignment = HorizontalAlignment.Center, FontSize = 12 };
        var up = new Button { Content = "+", Width = 64, HorizontalAlignment = HorizontalAlignment.Center };
        var down = new Button { Content = "−", Width = 64, HorizontalAlignment = HorizontalAlignment.Center };
        var setCol = new StackPanel { Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        foreach (var el in new FrameworkElement[] { up, curText, setText, actText, down }) setCol.Children.Add(el);
        var cols = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 16 };
        void Refresh()
        {
            var c = Clim();
            setText.Text = Target() is { } t ? Deg(t) : "--";
            curText.Text = c?["current"] is JsonValue cv && cv.TryGetValue<double>(out var cur) ? Deg(cur) : "--";
            actText.Text = c?["action_label"]?.GetValue<string>() ?? "";
            var can = c?["mode"]?.GetValue<string>() is { } m && m != "off" && Target() is not null;
            up.IsEnabled = down.IsEnabled = can;
            while (cols.Children.Count > 1) cols.Children.RemoveAt(1);
            foreach (var (list, field, sel) in new[] { ("modes", "hvac_mode", "mode"), ("fans", "fan_mode", "fan"), ("presets", "preset_mode", "preset") })
            {
                var choices = DeckSpec.Choices(c, list);
                if (choices.Count == 0) continue;
                var col = new StackPanel { Spacing = 4 };
                var active = c?[sel]?.GetValue<string>();
                foreach (var (cid, label) in choices)
                {
                    var b = new Button { Content = label, MinWidth = 72, HorizontalAlignment = HorizontalAlignment.Stretch };
                    if (cid == active) b.Style = (Style)Application.Current.Resources["AccentButtonStyle"];
                    b.Click += async (_, _) =>
                    {
                        await SendClimate(new JsonObject { ["button"] = id, [field] = cid });
                        Refresh();
                    };
                    col.Children.Add(b);
                }
                cols.Children.Add(col);
            }
        }
        async Task Step(int dir)
        {
            if (Target() is not { } from) return;  // no single set point: -/+ do nothing
            var next = DeckSpec.Bump(from, dir, Num("step", 0.5), Num("min", 7), Num("max", 35));
            if (next is null) return;
            _thermoPending = next;
            _thermoSend.Stop();
            _thermoSend.Start();
            Log(Strings.Tr("ed_thermo_held", ("thermostat", id), ("target", next.Value.ToString(System.Globalization.CultureInfo.InvariantCulture)), ("s", 1)));
            Refresh();
            await RenderDemoAsync();
        }
        up.Click += async (_, _) => await Step(1);
        down.Click += async (_, _) => await Step(-1);
        cols.Children.Add(setCol);
        Refresh();
        var sp = new StackPanel { Spacing = 8 };
        sp.Children.Add(new TextBlock { Text = key.Label.Length > 0 ? key.Label : id, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
        sp.Children.Add(cols);
        var fly = new Flyout { Content = sp };
        fly.Closed += async (_, _) => await CloseThermo("click outside");
        fly.ShowAt(DemoArea, new FlyoutShowOptions { Position = at });
        Log(Strings.Tr("ed_thermo_open", ("thermostat", id)));
    }

    private async Task SendThermoTarget()
    {
        _thermoSend.Stop();
        if (_openThermo is null && _thermoPending is null) return;
        var id = _openThermo;
        var t = _thermoPending;
        if (id is null || t is null) return;
        await SendClimate(new JsonObject { ["button"] = id, ["target"] = t.Value });
        _thermoPending = null;
        await RenderDemoAsync();
    }

    private async Task SendClimate(JsonObject body)
    {
        var res = await Call(a => a.PostAsync("demo/climate", body));
        if (res is null) return;
        _demo = res["state"];
        AppendLog();
        await RenderDemoAsync();
    }

    private async Task CloseThermo(string why)
    {
        if (_openThermo is null) return;
        if (_thermoPending is not null) await SendThermoTarget();  // closing never loses a set point
        Log(Strings.Tr("ed_thermo_closed", ("thermostat", _openThermo), ("why", why)));
        _openThermo = null;
        await RenderDemoAsync();
    }

    /// <summary>A dimmer key: the fly-out's fader and on/off, as a WinUI flyout over the demo
    /// (drags throttled like dimmer.Throttle: at most one call per 300 ms, the last one always).
    /// A light with colour temperature also gets a kelvin slider, one with colour the preset
    /// swatches (DimmerLook: the deck's kelvin fader and preset column).</summary>
    private void DimmerFlyout(string button, Windows.Foundation.Point at)
    {
        var level = _demo?["view"]?["levels"]?[button];
        var item = _demo?["spec"]?["items"]?.AsArray().FirstOrDefault(i => i?["id"]?.GetValue<string>() == button);
        var look = DimmerLook.Of(level, item);
        var slider = new Slider { Minimum = 0, Maximum = 100, Value = level?["value"]?.GetValue<double>() ?? 0, Orientation = Orientation.Vertical, Height = 180 };
        var on = new Button { Content = Strings.Tr("app_ed_dimmer_on") };
        var off = new Button { Content = Strings.Tr("app_ed_dimmer_off") };
        var throttle = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(300) };
        int? pending = null;
        async Task Send(object body)
        {
            var res = await Call(a => a.PostAsync("demo/dimmer", body));
            if (res is null) return;
            _demo = res["state"];
            AppendLog();
            await RenderDemoAsync();
        }
        throttle.Tick += async (_, _) =>
        {
            throttle.Stop();
            if (pending is { } v) { pending = null; await Send(new { button, level = v }); }
        };
        slider.ValueChanged += (_, e) => { pending = (int)e.NewValue; if (!throttle.IsEnabled) throttle.Start(); };
        on.Click += async (_, _) => await Send(new { button, on = true });
        off.Click += async (_, _) => await Send(new { button, on = false });
        var sp = new StackPanel { Spacing = 8, HorizontalAlignment = HorizontalAlignment.Center };
        sp.Children.Add(new TextBlock { Text = button, FontWeight = Microsoft.UI.Text.FontWeights.SemiBold });
        var faders = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 16, HorizontalAlignment = HorizontalAlignment.Center };
        faders.Children.Add(slider);
        if (look.HasCt)
        {
            // warm at the bottom, cool on top, as on the deck
            var kText = new TextBlock { Text = look.Kelvin is { } k0 ? $"{k0}K" : "--", HorizontalAlignment = HorizontalAlignment.Center };
            var ct = new Slider { Minimum = look.KelvinMin!.Value, Maximum = look.KelvinMax!.Value, StepFrequency = DimmerLook.KelvinStep, Value = look.Kelvin ?? look.KelvinMin!.Value, Orientation = Orientation.Vertical, Height = 156 };
            var kThrottle = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(300) };
            int? pendingK = null;
            kThrottle.Tick += async (_, _) =>
            {
                kThrottle.Stop();
                if (pendingK is { } k) { pendingK = null; await Send(new { button, kelvin = k }); }
            };
            ct.ValueChanged += (_, e) =>
            {
                var k = look.Snap(e.NewValue);
                kText.Text = $"{k}K";
                pendingK = k;
                if (!kThrottle.IsEnabled) kThrottle.Start();
            };
            var col = new StackPanel { Spacing = 4 };
            col.Children.Add(kText);
            col.Children.Add(ct);
            faders.Children.Add(col);
        }
        if (look.Presets.Count > 0)
        {
            var swatches = new StackPanel { Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
            foreach (var hex in look.Presets)
            {
                var c = Convert.ToUInt32(hex[1..], 16);
                var sw = new Button
                {
                    Width = 26, Height = 26, Padding = new Thickness(0), CornerRadius = new CornerRadius(13),
                    Background = new SolidColorBrush(Windows.UI.Color.FromArgb(255, (byte)(c >> 16), (byte)(c >> 8), (byte)c)),
                };
                ToolTipService.SetToolTip(sw, hex);
                sw.Click += async (_, _) => await Send(new { button, rgb = hex });
                swatches.Children.Add(sw);
            }
            faders.Children.Add(swatches);
        }
        sp.Children.Add(faders);
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        row.Children.Add(on);
        row.Children.Add(off);
        sp.Children.Add(row);
        var fly = new Flyout { Content = sp };
        fly.ShowAt(DemoArea, new FlyoutShowOptions { Position = at });
        Log(Strings.Tr("ed_dimmer_open", ("dimmer", button), ("s", 10)));
    }
}
