using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Navigation;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// The setup wizard (docs/user-journey.md J5): welcome and language → Home Assistant (J6) →
/// Android connection tools (J4) → prepare the device (J7) → add the deck (J8) → layout →
/// done. Opens by itself on a first run (<see cref="Onboarding.ShouldOpenSetup"/>), and from
/// the tray, Settings and the navigation. <c>--page setup:&lt;step&gt;</c> opens a step.
/// Every rule is the host's; this page only asks it and draws the answers.
/// </summary>
public sealed partial class SetupPage : Page
{
    private readonly AppState _state = App.Current.State;
    private int _step;
    private readonly DispatcherTimer _poll = new() { Interval = TimeSpan.FromSeconds(3) };
    private Func<Task>? _onPoll;
    private AddDeckFlow? _flow;
    private string? _addedDeck;
    // what's done, for Next and the summary
    private bool _haOk, _toolsOk, _deviceReady;

    public SetupPage()
    {
        InitializeComponent();
        _poll.Tick += async (_, _) => { if (_onPoll is not null) await _onPoll(); };
    }

    protected override void OnNavigatedTo(NavigationEventArgs e)
    {
        Strings.LanguageChanged += OnLanguage;
        _step = Onboarding.StepIndex(e.Parameter as string);
        _ = ShowStepAsync();
    }

    protected override void OnNavigatedFrom(NavigationEventArgs e)
    {
        Strings.LanguageChanged -= OnLanguage;
        StopPolling();
    }

    private void OnLanguage() => DispatcherQueue.TryEnqueue(() => _ = ShowStepAsync());

    private string StepId => Onboarding.Steps[_step];

    private void StopPolling()
    {
        _poll.Stop();
        _onPoll = null;
        _flow?.Stop();
    }

    private void Poll(Func<Task> act)
    {
        _onPoll = act;
        _poll.Start();
        _ = act();
    }

    // -- frame -------------------------------------------------------------------------------

    private async Task ShowStepAsync()
    {
        StopPolling();
        Heading.Text = Strings.Tr("ob_title");
        StepOf.Text = Strings.Tr("ob_step_of", ("n", _step + 1), ("total", Onboarding.Steps.Length));
        Trail.Children.Clear();
        for (var i = 0; i < Onboarding.Steps.Length; i++)
        {
            if (i > 0) Trail.Children.Add(Ui.Text("›", secondary: true));
            var t = Ui.Text(Strings.Tr(Onboarding.StepTitleKey(Onboarding.Steps[i])), "CaptionTextBlockStyle", secondary: i != _step, bold: i == _step);
            Trail.Children.Add(t);
        }
        BackButton.Content = Strings.Tr("ob_back");
        SkipButton.Content = Strings.Tr("ob_skip");
        BackButton.Visibility = _step == 0 ? Visibility.Collapsed : Visibility.Visible;
        var middle = StepId is "ha" or "tools" or "device" or "add" or "layout";
        SkipButton.Visibility = middle ? Visibility.Visible : Visibility.Collapsed;
        NextButton.Visibility = StepId == "done" ? Visibility.Collapsed : Visibility.Visible;
        NextButton.Content = Strings.Tr(StepId == "welcome" ? "ob_start" : "ob_next");
        Body.Children.Clear();
        Scroller.ChangeView(null, 0, null, true);
        if (_state.Api is null)
        {
            Body.Children.Add(Ui.Status("warn", Strings.Tr("app_host_starting")));
            NextButton.IsEnabled = false;
            return;
        }
        switch (StepId)
        {
            case "welcome": Welcome(); break;
            case "ha": await HomeAssistantAsync(); break;
            case "tools": await ToolsAsync(); break;
            case "device": Device(); break;
            case "add": Add(); break;
            case "layout": await LayoutAsync(); break;
            default: Done(); break;
        }
    }

    private void Go(int step)
    {
        _step = Math.Clamp(step, 0, Onboarding.Steps.Length - 1);
        if (StepId == "done") MarkDone();
        _ = ShowStepAsync();
    }

    private void Back_Click(object sender, RoutedEventArgs e) => Go(_step - 1);

    private void Skip_Click(object sender, RoutedEventArgs e) => Go(_step + 1);

    private void Next_Click(object sender, RoutedEventArgs e)
    {
        // nothing to do on the tools step when they're there: the device step says so too
        Go(_step + 1);
    }

    private static void MarkDone()
    {
        var p = AppPrefs.Load();
        if (p.SetupDone) return;
        p.SetupDone = true;
        p.Save();
    }

    private void Head(string titleKey, string descKey)
    {
        Body.Children.Add(Ui.Text(Strings.Tr(titleKey), "SubtitleTextBlockStyle"));
        Body.Children.Add(Ui.Text(Strings.Tr(descKey), secondary: true));
    }

    // -- 1 · welcome and language (J5) ---------------------------------------------------------

    private void Welcome()
    {
        Body.Children.Add(Ui.Text(Strings.Tr("ob_welcome_title"), "SubtitleTextBlockStyle"));
        Body.Children.Add(Ui.Text(Strings.Tr("ob_welcome_d")));
        var lang = new ComboBox { Header = Strings.Tr("ob_language"), MinWidth = 200 };
        foreach (var (code, name) in new[] { ("en", "English"), ("nl", "Nederlands") })
            lang.Items.Add(new ComboBoxItem { Tag = code, Content = name });
        // first run: what Windows shows; later: what NavDeck already uses
        var want = AppPrefs.Load().SetupDone ? Strings.Language : Onboarding.WindowsLanguage();
        lang.SelectedItem = lang.Items.OfType<ComboBoxItem>().First(i => (string)i.Tag == want);
        if (want != Strings.Language) _ = SetLanguageAsync(want);
        lang.SelectionChanged += (_, _) => { if (lang.SelectedItem is ComboBoxItem { Tag: string c }) _ = SetLanguageAsync(c); };
        Body.Children.Add(lang);

        Body.Children.Add(Ui.Text(Strings.Tr("ob_ahead"), "BodyStrongTextBlockStyle"));
        var list = new StackPanel { Spacing = 10 };
        foreach (var (glyph, t, d) in new[]
                 {
                     ("", "ob_ahead_ha", "ob_ahead_ha_d"), ("", "ob_ahead_device", "ob_ahead_device_d"),
                     ("", "ob_ahead_deck", "ob_ahead_deck_d"), ("", "ob_ahead_layout", "ob_ahead_layout_d"),
                 })
        {
            var text = new StackPanel { Spacing = 0 };
            text.Children.Add(Ui.Text(Strings.Tr(t), bold: true));
            text.Children.Add(Ui.Text(Strings.Tr(d), secondary: true));
            var icon = Ui.Icon(glyph, 20, "AccentTextFillColorPrimaryBrush");
            icon.VerticalAlignment = VerticalAlignment.Top;
            icon.Margin = new Thickness(0, 2, 0, 0);
            list.Children.Add(Ui.Row(14, icon, text));
        }
        Body.Children.Add(Ui.Card(list));
        NextButton.IsEnabled = true;
    }

    private async Task SetLanguageAsync(string code)
    {
        if (code == Strings.Language) return;
        if (await _state.TryAsync(a => a.PutAsync("settings", new { language = code })) is null)
            Strings.SetLanguage(code); // the host's settings event says the same a moment later
    }

    // -- 2 · Home Assistant (J6) ----------------------------------------------------------------

    private async Task HomeAssistantAsync()
    {
        Head("ob_ha_title", "ob_ha_d");
        var url = new TextBox { Header = Strings.Tr("ob_ha_url"), PlaceholderText = "http://homeassistant.local:8123", Width = 440, HorizontalAlignment = HorizontalAlignment.Left };
        var found = new StackPanel { Spacing = 6 };
        var again = new HyperlinkButton { Content = Strings.Tr("ob_ha_search_again"), Padding = new Thickness(0) };
        Body.Children.Add(found);
        Body.Children.Add(again);
        Body.Children.Add(url);

        var access = new StackPanel { Spacing = 10 };
        access.Children.Add(Ui.Text(Strings.Tr("ob_ha_access"), "BodyStrongTextBlockStyle"));
        access.Children.Add(Ui.Text(Strings.Tr("ob_ha_access_d"), secondary: true));
        var create = new Button { Content = Ui.Row(8, Ui.Icon("", 14), Ui.Text(Strings.Tr("ob_ha_create"))) };
        access.Children.Add(create);
        access.Children.Add(Ui.Text(Strings.Tr("ob_ha_create_how"), "CaptionTextBlockStyle", secondary: true));
        var token = new PasswordBox { Header = Strings.Tr("ob_ha_token"), PlaceholderText = Strings.Tr("ob_ha_token_ph"), Width = 440, HorizontalAlignment = HorizontalAlignment.Left };
        access.Children.Add(token);
        var check = new Button { Content = Strings.Tr("ob_ha_check") };
        var result = new StackPanel();
        access.Children.Add(check);
        access.Children.Add(result);
        Body.Children.Add(Ui.Card(access));

        var hasToken = false;
        try
        {
            var cfg = await _state.Api!.GetAsync("config/homeassistant");
            var saved = cfg?["values"]?["url"]?.GetValue<string>() ?? "";
            // the seeded config's placeholder address isn't a choice the user made
            if (saved.Length > 0 && !saved.Contains("homeassistant.local:8123", StringComparison.Ordinal)) url.Text = saved;
            hasToken = cfg?["token"]?["present"]?.GetValue<bool>() == true;
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { }
        if (hasToken)
        {
            token.PlaceholderText = "••••••••••••";
            access.Children.Insert(4, Ui.Text(Strings.Tr("ob_ha_kept"), "CaptionTextBlockStyle", secondary: true));
        }
        NextButton.IsEnabled = _haOk || hasToken;
        create.IsEnabled = url.Text.Trim().StartsWith("http", StringComparison.OrdinalIgnoreCase);
        url.TextChanged += (_, _) => create.IsEnabled = url.Text.Trim().StartsWith("http", StringComparison.OrdinalIgnoreCase);
        create.Click += (_, _) => Ui.OpenUrl(Onboarding.TokenPage(url.Text));

        void Result(string sev, string text)
        {
            result.Children.Clear();
            if (text.Length > 0) result.Children.Add(Ui.Status(sev, text));
        }

        async Task Discover()
        {
            found.Children.Clear();
            found.Children.Add(Ui.Row(8, new ProgressRing { IsActive = true, Width = 16, Height = 16 }, Ui.Text(Strings.Tr("ob_ha_searching"), secondary: true)));
            again.IsEnabled = false;
            JsonArray list = [];
            try { list = (await _state.Api!.GetAsync("ha/discover?timeout=2"))?["found"]?.AsArray() ?? []; }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { }
            found.Children.Clear();
            again.IsEnabled = true;
            if (list.Count == 0)
            {
                found.Children.Add(Ui.Status("warn", Strings.Tr("ob_ha_found_none")));
                return;
            }
            foreach (var f in list.OfType<JsonNode>())
            {
                var u = f["url"]?.GetValue<string>() ?? "";
                var lines = new StackPanel();
                lines.Children.Add(Ui.Text(f["name"]?.GetValue<string>() ?? u, bold: true));
                var sub = f["version"] is { } v ? $"{u} · {Strings.Tr("ob_ha_found_version", ("version", v.ToString()))}" : u;
                lines.Children.Add(Ui.Text(sub, "CaptionTextBlockStyle", secondary: true));
                var rb = new RadioButton { GroupName = "ha-found", Content = Ui.Row(12, Ui.Icon("", 20, "AccentTextFillColorPrimaryBrush"), lines), IsChecked = u == url.Text.Trim().TrimEnd('/') };
                rb.Checked += (_, _) => url.Text = u;
                found.Children.Add(Ui.Card(rb));
            }
            if (url.Text.Trim().Length == 0 && list.Count == 1 && found.Children[0] is Border { Child: RadioButton first })
                first.IsChecked = true;
        }
        again.Click += async (_, _) => await Discover();

        async Task Check()
        {
            var u = url.Text.Trim().TrimEnd('/');
            var t = token.Password.Trim();
            if (u.Length == 0) { Result("bad", Strings.Tr("ob_ha_need_url")); return; }
            if (t.Length == 0 && !hasToken) { Result("bad", Strings.Tr("ob_ha_need_token")); return; }
            check.IsEnabled = false;
            result.Children.Clear();
            result.Children.Add(Ui.Row(8, new ProgressRing { IsActive = true, Width = 16, Height = 16 }, Ui.Text(Strings.Tr("ob_ha_checking"), secondary: true)));
            try
            {
                var body = t.Length > 0 ? (object)new { url = u, token = t } : new { url = u };
                var r = await _state.Api!.PostAsync("config/homeassistant/test", body);
                if (r?["ok"]?.GetValue<bool>() == true)
                {
                    // checked: save it (the token goes to its encrypted file, never to JSON)
                    var values = new Dictionary<string, object?> { ["url"] = u };
                    if (t.Length > 0) values["token"] = t;
                    await _state.Api.PutAsync("config/homeassistant", new { values });
                    token.Password = "";
                    hasToken = true;
                    _haOk = true;
                    var name = r["name"]?.GetValue<string>();
                    var ver = r["version"]?.ToString() ?? "?";
                    Result("ok", name is { Length: > 0 } ? Strings.Tr("ob_ha_ok", ("name", name), ("version", ver)) : Strings.Tr("ob_ha_ok_noname", ("version", ver)));
                    NextButton.IsEnabled = true;
                }
                else
                {
                    var code = r?["code"]?.GetValue<string>();
                    Result("bad", code switch
                    {
                        "ha_auth" => Strings.Tr("ob_ha_bad_token"),
                        "ha_unreachable" or "ha_http" => Strings.Tr("ob_ha_unreachable"),
                        "no_token" => Strings.Tr("ob_ha_need_token"),
                        "no_url" => Strings.Tr("ob_ha_need_url"),
                        _ => r?["message"]?.GetValue<string>() ?? "?",
                    });
                }
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { Result("bad", e.Message); }
            check.IsEnabled = true;
        }
        check.Click += async (_, _) => await Check();
        // a pasted token is checked straight away (HA's tokens are long JWTs)
        var pasteTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(600) };
        pasteTimer.Tick += async (_, _) => { pasteTimer.Stop(); await Check(); };
        token.PasswordChanged += (_, _) =>
        {
            pasteTimer.Stop();
            if (token.Password.Trim().Length >= 100) pasteTimer.Start();
        };
        await Discover();
    }

    // -- 3 · Android connection tools (J4, app side) -------------------------------------------

    private async Task ToolsAsync()
    {
        Head("ob_tools_title", "ob_tools_d");
        var status = new StackPanel { Spacing = 10 };
        Body.Children.Add(Ui.Card(status));
        await RenderTools(status);
    }

    private async Task RenderTools(StackPanel box)
    {
        box.Children.Clear();
        JsonNode? info = null;
        try { info = await _state.Api!.GetAsync("adb/tools"); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { box.Children.Add(Ui.Status("bad", e.Message)); return; }
        _toolsOk = info?["adb"] is JsonValue;
        NextButton.IsEnabled = _toolsOk;
        if (_toolsOk)
        {
            box.Children.Add(Ui.Status("ok", Strings.Tr("ob_tools_ok")));
            return;
        }
        box.Children.Add(Ui.Status("warn", Strings.Tr("ob_tools_missing")));
        var recheck = new Button { Content = Strings.Tr("ob_tools_recheck") };
        recheck.Click += async (_, _) => await RenderTools(box);
        if (info?["winget"]?.GetValue<bool>() == true)
        {
            var install = new Button { Content = Strings.Tr("ob_tools_install"), Style = Ui.St("AccentButtonStyle") };
            install.Click += async (_, _) => await InstallToolsAsync(box);
            box.Children.Add(Ui.Row(8, install, recheck));
        }
        else
        {
            box.Children.Add(Ui.Text(Strings.Tr("ob_tools_no_winget")));
            var dl = new Button { Content = Strings.Tr("ob_tools_download") };
            dl.Click += (_, _) => Ui.OpenUrl(Onboarding.PlatformToolsUrl);
            var pick = new Button { Content = Strings.Tr("ob_tools_pick") };
            pick.Click += async (_, _) => await PickToolsFolderAsync(box);
            box.Children.Add(Ui.Row(8, dl, pick, recheck));
        }
    }

    /// <summary>J4: an explicit yes that names Google's licence, then winget, then look again.</summary>
    private async Task InstallToolsAsync(StackPanel box)
    {
        var text = new StackPanel { Spacing = 10, MaxWidth = 480 };
        text.Children.Add(Ui.Text(Strings.Tr("ob_tools_q")));
        text.Children.Add(Ui.Link(Strings.Tr("ob_tools_licence"), Onboarding.SdkLicenceUrl));
        var dlg = new ContentDialog
        {
            XamlRoot = XamlRoot,
            Title = Strings.Tr("ob_tools_q_title"),
            Content = text,
            PrimaryButtonText = Strings.Tr("ob_tools_agree"),
            CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Close,
        };
        if (await dlg.ShowAsync() != ContentDialogResult.Primary) return;
        Log.Info("platform-tools: the user agreed to Google's licence; winget install");
        box.Children.Clear();
        box.Children.Add(Ui.Row(8, new ProgressRing { IsActive = true, Width = 16, Height = 16 }, Ui.Text(Strings.Tr("ob_tools_installing"))));
        string? st = null;
        try
        {
            var job = await _state.Api!.PostAsync("adb/install-tools", new { confirm = true });
            var id = job!["id"]!.GetValue<string>();
            for (st = "running"; st == "running";)
            {
                await Task.Delay(1500);
                st = (await _state.Api.GetAsync($"jobs/{id}"))?["state"]?.GetValue<string>();
            }
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Log.Error("tools install", e); }
        await RenderTools(box);
        if (st != "done" && !_toolsOk)
        {
            box.Children.Insert(0, Ui.Status("bad", Strings.Tr("ob_tools_failed")));
            box.Children.Add(Ui.Link(Strings.Tr("ob_tools_download"), Onboarding.PlatformToolsUrl));
        }
    }

    /// <summary>No winget: the user downloaded Google's zip; point NavDeck at the folder.</summary>
    private async Task PickToolsFolderAsync(StackPanel box)
    {
        var picker = new Windows.Storage.Pickers.FolderPicker();
        picker.FileTypeFilter.Add("*");
        if (App.Current.MainWindow is { } w)
            WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(w));
        var folder = await picker.PickSingleFolderAsync();
        if (folder is null) return;
        var exe = new[] { Path.Combine(folder.Path, "adb.exe"), Path.Combine(folder.Path, "platform-tools", "adb.exe") }
            .FirstOrDefault(File.Exists);
        if (exe is null)
        {
            await RenderTools(box);
            box.Children.Insert(0, Ui.Status("bad", Strings.Tr("ob_tools_pick_bad")));
            return;
        }
        var err = await _state.TryAsync(a => a.PutAsync("config/bridge", new { values = new { adb_path = exe } }));
        await RenderTools(box);
        if (err is not null) box.Children.Insert(0, Ui.Status("bad", err));
    }

    // -- 4 · prepare the device (J7) -------------------------------------------------------------

    private void Device()
    {
        Head("ob_dev_title", "ob_dev_d");
        var grid = new Grid { ColumnSpacing = 20 };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(3, GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(2, GridUnitType.Star) });

        // left: the steps per Android version, each with an icon, and a drawn phone
        var guide = new StackPanel { Spacing = 12 };
        var versions = new SelectorBar();
        var steps = new StackPanel { Spacing = 12 };
        var variants = new (string Key, (string Glyph, string Text)[] Steps)[]
        {
            ("ob_dev_v42", [("", "ob_dev_v42_1"), ("", "ob_dev_v42_2"), ("", "ob_dev_v42_3")]),
            ("ob_dev_v4", [("", "ob_dev_v4_1"), ("", "ob_dev_v4_2")]),
            ("ob_dev_v2", [("", "ob_dev_v2_1"), ("", "ob_dev_v2_2")]),
        };
        void ShowVariant(int v)
        {
            steps.Children.Clear();
            var all = variants[v].Steps.Concat([("", "ob_dev_plug"), ("", "ob_dev_allow")]).ToList();
            for (var i = 0; i < all.Count; i++)
            {
                var badge = new Border
                {
                    Width = 32, Height = 32, CornerRadius = new CornerRadius(16), Background = Ui.Res("AccentFillColorDefaultBrush"),
                    Child = new FontIcon { Glyph = all[i].Item1, FontSize = 15, Foreground = Ui.Res("TextOnAccentFillColorPrimaryBrush") },
                };
                var t = Ui.Text($"{i + 1}.  {Strings.Tr(all[i].Item2)}");
                t.VerticalAlignment = VerticalAlignment.Center;
                t.MaxWidth = 440;
                steps.Children.Add(Ui.Row(12, badge, t));
            }
        }
        foreach (var (key, _) in variants) versions.Items.Add(new SelectorBarItem { Text = Strings.Tr(key) });
        versions.SelectionChanged += (s, _) => ShowVariant(versions.Items.IndexOf(versions.SelectedItem));
        versions.SelectedItem = versions.Items[0];
        ShowVariant(0);
        guide.Children.Add(versions);
        guide.Children.Add(steps);
        grid.Children.Add(Ui.Card(guide));

        // right: what NavDeck sees, live, and a phone with the switch that matters
        var right = new StackPanel { Spacing = 14 };
        var diag = new StackPanel { Spacing = 8 };
        var diagCard = new StackPanel { Spacing = 10 };
        diagCard.Children.Add(Ui.Text(Strings.Tr("ob_diag_title"), "BodyStrongTextBlockStyle"));
        diagCard.Children.Add(diag);
        diag.Children.Add(Ui.Row(8, new ProgressRing { IsActive = true, Width = 16, Height = 16 }, Ui.Text(Strings.Tr("ob_diag_checking"), secondary: true)));
        right.Children.Add(Ui.Card(diagCard));
        right.Children.Add(PhoneSketch());
        Grid.SetColumn(right, 1);
        grid.Children.Add(right);
        Body.Children.Add(grid);

        NextButton.IsEnabled = _deviceReady;
        string last = "";
        Poll(async () =>
        {
            Diagnosis d;
            try { d = Diagnosis.From(await _state.Api!.GetAsync("adb/diagnose")); }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { return; }
            var sig = d.State + d.Model;
            if (sig == last) return;
            last = sig;
            diag.Children.Clear();
            diag.Children.Add(Ui.Status(d.Severity, d.Message));
            diag.Children.Add(Ui.Text(d.NextStep, secondary: true));
            if (d.HelpUrl is { } url) diag.Children.Add(Ui.Link(Strings.Tr("ob_diag_driver_link"), url));
            if (d.State == "no_tools")
            {
                var back = new HyperlinkButton { Content = Strings.Tr("ob_step_tools"), Padding = new Thickness(0) };
                back.Click += (_, _) => Go(Onboarding.StepIndex("tools"));
                diag.Children.Add(back);
            }
            _deviceReady = d.Ready;
            NextButton.IsEnabled = d.Ready;
        });
    }

    /// <summary>A simple drawn phone (no screenshots): Developer options with USB debugging
    /// switched on, the one setting this page is about.</summary>
    private static UIElement PhoneSketch()
    {
        var screen = new StackPanel { Spacing = 6, Padding = new Thickness(10) };
        screen.Children.Add(Ui.Row(6, Ui.Icon("", 10), Ui.Text(Strings.Tr("ob_sketch_title"), "CaptionTextBlockStyle", bold: true)));
        screen.Children.Add(new Border { Height = 1, Background = Ui.Res("DividerStrokeColorDefaultBrush") });
        foreach (var (label, on) in new[] { ("ob_sketch_awake", false), ("ob_sketch_usb", true) })
        {
            var row = new Grid();
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            row.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            var t = Ui.Text(Strings.Tr(label), "CaptionTextBlockStyle", bold: on);
            t.VerticalAlignment = VerticalAlignment.Center;
            row.Children.Add(t);
            var pill = new Border
            {
                Width = 28, Height = 14, CornerRadius = new CornerRadius(7),
                Background = Ui.Res(on ? "AccentFillColorDefaultBrush" : "ControlStrongFillColorDisabledBrush"),
                Child = new Border { Width = 10, Height = 10, CornerRadius = new CornerRadius(5), Background = Ui.Res("TextOnAccentFillColorPrimaryBrush"), HorizontalAlignment = on ? HorizontalAlignment.Right : HorizontalAlignment.Left, Margin = new Thickness(2, 0, 2, 0) },
            };
            Grid.SetColumn(pill, 1);
            row.Children.Add(pill);
            screen.Children.Add(row);
        }
        var phone = new Border
        {
            Width = 200, Height = 210, CornerRadius = new CornerRadius(16), BorderThickness = new Thickness(6),
            BorderBrush = Ui.Res("ControlStrongStrokeColorDefaultBrush"), Background = Ui.Res("CardBackgroundFillColorDefaultBrush"),
            HorizontalAlignment = HorizontalAlignment.Center, Child = screen,
        };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAccessibilityView(phone, Microsoft.UI.Xaml.Automation.Peers.AccessibilityView.Raw);
        return phone;
    }

    // -- 5 · add the deck (J8) --------------------------------------------------------------------

    private void Add()
    {
        Body.Children.Add(Ui.Text(Strings.Tr("ob_add_title"), "SubtitleTextBlockStyle"));
        _flow = new AddDeckFlow(_state) { ShowPrep = () => Go(Onboarding.StepIndex("device")) };
        _flow.Added += deck =>
        {
            _addedDeck = deck;
            NextButton.IsEnabled = true;
            NextButton.Content = Strings.Tr("ob_add_next_layout");
        };
        _flow.AlreadyLinked += deck =>
        {
            _addedDeck ??= deck;
            NextButton.IsEnabled = true;
            NextButton.Content = Strings.Tr("ob_add_next_layout");
        };
        Body.Children.Add(_flow.Root);
        NextButton.IsEnabled = _addedDeck is not null;
        _flow.Start();
    }

    // -- 6 · layout (J11 hooks in here: LayoutOffer) ------------------------------------------------

    private async Task LayoutAsync()
    {
        Body.Children.Add(Ui.Text(Strings.Tr("ob_lay_title"), "SubtitleTextBlockStyle"));
        var offer = new LayoutOffer(_state);
        Body.Children.Add(offer.Root);
        NextButton.IsEnabled = true;
        await offer.LoadAsync(_addedDeck ?? _state.Snapshot.Decks.FirstOrDefault(d => d.Link)?.Name);
    }

    /// <summary>A step title inside a sentence ("Add the deck" → "add the deck").</summary>
    private static string Lower(string s) => s.Length > 0 ? char.ToLowerInvariant(s[0]) + s[1..] : s;

    // -- 7 · done ------------------------------------------------------------------------------------

    private void Done()
    {
        Body.Children.Add(Ui.Text(Strings.Tr("ob_done_title"), "SubtitleTextBlockStyle"));
        var missing = new List<string>();
        if (_state.Snapshot.TokenProblem) missing.Add(Strings.Tr("ob_step_ha"));
        if (!_state.Snapshot.Decks.Any(d => d.Link) && _addedDeck is null) missing.Add(Lower(Strings.Tr("ob_step_add")));
        Body.Children.Add(missing.Count == 0
            ? Ui.Status("ok", Strings.Tr("ob_done_d"))
            : Ui.Status("warn", Strings.Tr("ob_done_missing", ("what", string.Join(", ", missing)))));
        var overview = new Button { Content = Strings.Tr("ob_done_overview"), Style = Ui.St("AccentButtonStyle") };
        overview.Click += (_, _) => App.Current.ShowWindow("overview");
        var layouts = new Button { Content = Strings.Tr("ob_done_layouts") };
        layouts.Click += (_, _) => App.Current.ShowWindow("layouts");
        Body.Children.Add(Ui.Row(8, overview, layouts));
    }
}
