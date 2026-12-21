using System.ComponentModel;
using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Navigation;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// Settings (board 3), grouped: General, Notifications, Sounds, Deck screen (settings.json,
/// applied live, the bridge pushes them to the deck), Voice and Home Assistant (bridge.toml
/// through the host's patcher, Save + bridge restart), Advanced (config, arguments, bridge).
/// </summary>
public sealed partial class SettingsPage : Page
{
    private static readonly string[] Cats = ["general", "notifications", "sounds", "screen", "voice", "ha", "advanced"];
    private static string _lastCat = "general";

    private readonly AppState _state = App.Current.State;
    private readonly Autostart _autostart = new(new HkcuRunKey(), Environment.ProcessPath!);
    private bool _building;
    private string _cat = _lastCat;

    public SettingsPage()
    {
        InitializeComponent();
    }

    protected override void OnNavigatedTo(NavigationEventArgs e)
    {
        if (e.Parameter is string cat && Cats.Contains(cat)) _cat = cat;
        _state.PropertyChanged += OnState;
        Strings.LanguageChanged += OnLanguage;
        BuildCategories();
    }

    protected override void OnNavigatedFrom(NavigationEventArgs e)
    {
        _state.PropertyChanged -= OnState;
        Strings.LanguageChanged -= OnLanguage;
    }

    private void OnLanguage() => DispatcherQueue.TryEnqueue(BuildCategories);

    private void OnState(object? s, PropertyChangedEventArgs e)
    {
        // settings.json pages follow changes made elsewhere (the tray, the deck's own sliders)
        if (e.PropertyName == nameof(AppState.Settings) && _cat is "general" or "notifications" or "screen")
            Show(_cat);
    }

    private void BuildCategories()
    {
        Heading.Text = Strings.Tr("app_nav_settings");
        _building = true;
        Categories.Items.Clear();
        foreach (var c in Cats)
            Categories.Items.Add(new ListViewItem { Content = Strings.Tr("app_cat_" + c), Tag = c });
        Categories.SelectedIndex = Array.IndexOf(Cats, _cat);
        _building = false;
        Show(_cat);
    }

    private void Categories_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (_building || Categories.SelectedItem is not ListViewItem { Tag: string c }) return;
        Show(c);
    }

    private void Show(string cat)
    {
        _cat = _lastCat = cat;
        Body.Children.Clear();
        Body.Children.Add(new TextBlock { Text = Strings.Tr("app_cat_" + cat), Style = St("SubtitleTextBlockStyle"), Margin = new Thickness(0, 0, 0, 8) });
        switch (cat)
        {
            case "general": General(); break;
            case "notifications": Notifications(); break;
            case "sounds": _ = Sounds(); break;
            case "screen": Screen(); break;
            case "voice": _ = Voice(); break;
            case "ha": _ = HomeAssistant(); break;
            case "advanced": _ = Advanced(); break;
        }
    }

    // -- building blocks ------------------------------------------------------------------

    private static Style St(string k) => (Style)Application.Current.Resources[k];
    private static Brush Res(string k) => (Brush)Application.Current.Resources[k];

    /// <summary>A settings card: header + description on the left, the control on the right;
    /// <paramref name="sub"/> = an indented card that belongs to the one above.</summary>
    private Border Card(string header, string? desc, FrameworkElement? control, bool sub = false, bool below = false)
    {
        var text = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
        text.Children.Add(new TextBlock { Text = header, TextWrapping = TextWrapping.Wrap });
        if (!string.IsNullOrEmpty(desc))
            text.Children.Add(new TextBlock { Text = desc, Style = St("CaptionTextBlockStyle"), Foreground = Res("TextFillColorSecondaryBrush"), TextWrapping = TextWrapping.Wrap });
        FrameworkElement content;
        if (control is null) content = text;
        else if (below)
        {
            var sp = new StackPanel { Spacing = 10 };
            sp.Children.Add(text);
            sp.Children.Add(control);
            content = sp;
        }
        else
        {
            var g = new Grid { ColumnSpacing = 16 };
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            g.Children.Add(text);
            control.VerticalAlignment = VerticalAlignment.Center;
            Grid.SetColumn(control, 1);
            g.Children.Add(control);
            content = g;
        }
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(control ?? (FrameworkElement)text, header);
        var b = new Border
        {
            Style = St("TdCard"),
            Padding = sub ? new Thickness(52, 10, 16, 10) : new Thickness(16, 12, 16, 12),
            MinHeight = sub ? 52 : 64,
            Child = content,
            Margin = new Thickness(0, sub ? -2 : 0, 0, 0),
        };
        Body.Children.Add(b);
        return b;
    }

    private void Foot(string text) =>
        Body.Children.Add(new TextBlock { Text = text, Style = St("CaptionTextBlockStyle"), Foreground = Res("TextFillColorSecondaryBrush"), TextWrapping = TextWrapping.Wrap, Margin = new Thickness(2, 8, 0, 0) });

    private InfoBar Bar(InfoBarSeverity sev = InfoBarSeverity.Informational)
    {
        var bar = new InfoBar { Severity = sev, IsClosable = true, IsOpen = false, Margin = new Thickness(0, 8, 0, 0) };
        Body.Children.Add(bar);
        return bar;
    }

    private static void Say(InfoBar bar, string? error, string? ok = null)
    {
        bar.Severity = error is null ? InfoBarSeverity.Success : InfoBarSeverity.Error;
        bar.Message = error ?? ok ?? "";
        bar.IsOpen = bar.Message.Length > 0;
    }

    private JsonObject S => _state.Settings ?? new JsonObject();

    private T Get<T>(string key, T dflt)
    {
        try { return S[key] is { } n ? n.GetValue<T>() : dflt; }
        catch (Exception) { return dflt; }
    }

    private async Task Put(object partial, InfoBar? bar = null)
    {
        if (_state.Api is null) return;
        try
        {
            await _state.PutSettingsAsync(partial);
            if (bar is not null) Say(bar, null);
        }
        catch (HostApiException e)
        {
            if (bar is not null) Say(bar, e.Message);
        }
    }

    private static ComboBox Combo(IEnumerable<(string Tag, string Text)> items, string current, double width = 260)
    {
        var c = new ComboBox { MinWidth = width };
        foreach (var (tag, text) in items) c.Items.Add(new ComboBoxItem { Tag = tag, Content = text });
        c.SelectedIndex = Math.Max(0, items.Select(i => i.Tag).ToList().IndexOf(current));
        return c;
    }

    private static string TagOf(ComboBox c) => (c.SelectedItem as ComboBoxItem)?.Tag as string ?? "";

    /// <summary>A slider with its value next to it; <paramref name="commit"/> runs 350 ms after the last move.</summary>
    private StackPanel SliderWithValue(double min, double max, double value, string unit, Action<int> commit, double width = 220)
    {
        var s = new Slider { Minimum = min, Maximum = max, Value = value, StepFrequency = 1, Width = width };
        var t = new TextBlock { Text = $"{(int)value}{unit}", Width = 52, VerticalAlignment = VerticalAlignment.Center, TextAlignment = TextAlignment.Right };
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(350) };
        timer.Tick += (_, _) => { timer.Stop(); commit((int)s.Value); };
        s.ValueChanged += (_, e) => { t.Text = $"{(int)e.NewValue}{unit}"; if (!_building) { timer.Stop(); timer.Start(); } };
        var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        sp.Children.Add(s);
        sp.Children.Add(t);
        return sp;
    }

    // -- General ----------------------------------------------------------------------------

    private void General()
    {
        var bar = Bar(InfoBarSeverity.Error);
        Body.Children.Remove(bar);
        // J14: "" = follow the Windows display language until the user picks one
        var sys = Strings.SystemLanguage() == "nl" ? "Nederlands" : "English";
        var picked = Get("language", "");
        var lang = Combo([("", Strings.Tr("app_lang_system", ("lang", sys))), ("en", "English"), ("nl", "Nederlands")],
            picked is "en" or "nl" ? picked : "", 240);
        lang.SelectionChanged += async (_, _) => await Put(new { language = TagOf(lang) }, bar);
        lang.IsEnabled = _state.Api is not null;
        Card(Strings.Tr("set_language").TrimEnd(':'), Strings.Tr("app_set_lang_d"), lang);

        var owner = SafeOwner();
        var auto = new ToggleSwitch { IsOn = owner == AutostartOwner.ThisApp, OnContent = "", OffContent = "", MinWidth = 0 };
        auto.Toggled += async (_, _) => await ToggleAutostart(auto, bar);
        Card(Strings.Tr("app_autostart"), owner == AutostartOwner.OtherApp
            ? Strings.Tr("app_autostart_other") : Strings.Tr("app_set_auto_d"), auto);

        var prefs = AppPrefs.Load();
        var theme = Combo([(AppPrefs.ThemeSystem, Strings.Tr("app_theme_system")), (AppPrefs.ThemeLight, Strings.Tr("app_theme_light")),
                           (AppPrefs.ThemeDark, Strings.Tr("app_theme_dark"))], prefs.Theme);
        theme.SelectionChanged += (_, _) =>
        {
            var p = AppPrefs.Load();
            p.Theme = TagOf(theme);
            p.Save();
            App.Current.ApplyTheme();
        };
        Card(Strings.Tr("app_set_theme"), Strings.Tr("app_set_theme_d"), theme);

        var close = Combo([(AppPrefs.CloseToTray, Strings.Tr("app_close_tray")), (AppPrefs.CloseQuits, Strings.Tr("app_close_quit"))], prefs.Close);
        close.SelectionChanged += (_, _) =>
        {
            var p = AppPrefs.Load();
            p.Close = TagOf(close);
            p.Save();
        };
        Card(Strings.Tr("app_set_close"), Strings.Tr("app_set_close_d"), close);

        var off = new ToggleSwitch { IsOn = prefs.DeckOffAtShutdown, OnContent = "", OffContent = "", MinWidth = 0 };
        off.Toggled += (_, _) =>
        {
            var p = AppPrefs.Load();
            p.DeckOffAtShutdown = off.IsOn;
            p.Save();
            App.Current.Tray?.RebuildMenu();
        };
        Card(Strings.Tr("app_set_off_at_shutdown"), Strings.Tr("app_set_off_at_shutdown_d"), off);

        // PC keys (type = "pc"): the owner's say, whatever a layout asks for
        var pcKeys = new ToggleSwitch { IsOn = Get("pc_keys", true), OnContent = "", OffContent = "", MinWidth = 0 };
        pcKeys.Toggled += async (_, _) => await Put(new { pc_keys = pcKeys.IsOn }, bar);
        pcKeys.IsEnabled = _state.Api is not null;
        Card(Strings.Tr("app_set_pc_keys"), Strings.Tr("app_set_pc_keys_d"), pcKeys);

        UpdateCard(prefs);

        var setup = new Button { Content = Strings.Tr("ob_set_setup_go") };
        setup.Click += (_, _) => App.Current.ShowWindow("setup");
        Card(Strings.Tr("ob_set_setup"), Strings.Tr("ob_set_setup_d"), setup);
        Body.Children.Add(bar);
    }

    /// <summary>J15: "Check for updates automatically" (on by default) with "Check now", and
    /// what the last check said underneath.</summary>
    private void UpdateCard(AppPrefs prefs)
    {
        var u = App.Current.Updates;
        var sw = new ToggleSwitch { IsOn = prefs.UpdateCheck, OnContent = "", OffContent = "", MinWidth = 0 };
        sw.Toggled += (_, _) =>
        {
            var p = AppPrefs.Load();
            p.UpdateCheck = sw.IsOn;
            p.Save();
            Log.Info("update check " + (sw.IsOn ? "on" : "off"));
        };
        var now = new Button { Content = Strings.Tr("upd_check_now") };
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12 };
        row.Children.Add(now);
        row.Children.Add(sw);
        var card = Card(Strings.Tr("upd_set"), Strings.Tr("upd_set_d"), row);
        var status = new TextBlock { Style = St("CaptionTextBlockStyle"), TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
        var go = new HyperlinkButton { Content = Strings.Tr("upd_update"), Visibility = Visibility.Collapsed, Padding = new Thickness(4, 0, 4, 0) };
        go.Click += (_, _) =>
        {
            App.Current.ShowWindow("overview");
            _ = u?.UpdateAsync();
        };
        var line = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(2, 4, 0, 4) };
        line.Children.Add(status);
        line.Children.Add(go);
        Body.Children.Insert(Body.Children.IndexOf(card) + 1, line);

        void ShowStatus(UpdateCheck? c)
        {
            status.Text = c?.Outcome switch
            {
                null => "",
                UpdateOutcome.DevBuild => Strings.Tr("upd_dev"),
                UpdateOutcome.UpToDate => Strings.Tr("upd_uptodate", ("version", u?.Installed?.ToString() ?? "")),
                UpdateOutcome.Available => Strings.Tr("upd_available_title", ("version", c.Release!.Version)),
                UpdateOutcome.NoReleases => Strings.Tr("upd_none"),
                UpdateOutcome.Offline => Strings.Tr("upd_offline"),
                UpdateOutcome.RateLimited => Strings.Tr("upd_ratelimited"),
                UpdateOutcome.Failed => Strings.Tr("upd_failed", ("detail", c.Detail ?? "?")),
                _ => "",
            };
            line.Visibility = status.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            go.Visibility = c?.Outcome == UpdateOutcome.Available ? Visibility.Visible : Visibility.Collapsed;
        }
        ShowStatus(u?.IsDevBuild == true ? new UpdateCheck(UpdateOutcome.DevBuild) : u?.LastCheck);
        now.IsEnabled = u is not null && !u.IsDevBuild;
        now.Click += async (_, _) =>
        {
            if (u is null) return;
            now.IsEnabled = false;
            status.Text = Strings.Tr("upd_checking");
            go.Visibility = Visibility.Collapsed;
            line.Visibility = Visibility.Visible;
            var c = await u.CheckAsync(manual: true);
            ShowStatus(c);
            now.IsEnabled = true;
        };
    }

    private AutostartOwner SafeOwner()
    {
        try { return _autostart.Owner; } catch (Exception) { return AutostartOwner.None; }
    }

    /// <summary>Only on the person's click. If the Run value names another program, ask
    /// first: turning this on replaces it.</summary>
    private async Task ToggleAutostart(ToggleSwitch sw, InfoBar bar)
    {
        if (_building) return;
        try
        {
            if (sw.IsOn)
            {
                if (SafeOwner() == AutostartOwner.OtherApp)
                {
                    var dlg = new ContentDialog
                    {
                        XamlRoot = XamlRoot,
                        Title = Strings.Tr("app_autostart_q_title"),
                        Content = Strings.Tr("app_autostart_q"),
                        PrimaryButtonText = Strings.Tr("app_autostart_yes"),
                        CloseButtonText = Strings.Tr("app_cancel"),
                        DefaultButton = ContentDialogButton.Close,
                    };
                    if (await dlg.ShowAsync() != ContentDialogResult.Primary)
                    {
                        Show("general");
                        return;
                    }
                }
                _autostart.Enable();
                Log.Info("autostart on");
            }
            else if (SafeOwner() == AutostartOwner.ThisApp)
            {
                _autostart.Disable();
                Log.Info("autostart off");
            }
        }
        catch (Exception ex) when (ex is UnauthorizedAccessException or System.Security.SecurityException or IOException)
        {
            Say(bar, Strings.Tr("err_autostart", ("error", ex.Message)));
        }
        Show("general");
    }

    // -- Notifications ------------------------------------------------------------------------

    private void Notifications()
    {
        var bar = Bar(InfoBarSeverity.Error);
        Body.Children.Remove(bar);
        var modes = new RadioButtons();
        foreach (var (tag, key) in new[] { ("off", "set_notify_off"), ("problems", "set_notify_problems"), ("all", "set_notify_all") })
            modes.Items.Add(new RadioButton { Content = Strings.Tr(key), Tag = tag });
        var mode = Get("notify", "problems");
        _building = true;
        modes.SelectedIndex = mode switch { "off" => 0, "all" => 2, _ => 1 };
        _building = false;
        modes.SelectionChanged += async (_, _) =>
        {
            if (!_building && modes.SelectedItem is RadioButton { Tag: string m }) await Put(new { notify = m }, bar);
        };
        Card(Strings.Tr("set_notify_head"), Strings.Tr("app_set_status_d"), modes, below: true);

        // (J16) no "out of date" notification any more: decks update themselves
        Card(Strings.Tr("app_set_battery"), Strings.Tr("app_set_battery_d"),
            SliderWithValue(1, 99, Get("battery_warn_pct", 20), " %", v => _ = Put(new { battery_warn_pct = v }, bar)));

        var test = new Button { Content = Strings.Tr("app_set_test_btn") };
        test.Click += (_, _) =>
        {
            var (_, title, detail) = _state.Headline;
            App.Current.Toasts?.ShowLocal(title, Strings.Tr("test_notification", ("detail", detail)));
        };
        Card(Strings.Tr("app_set_test"), Strings.Tr("app_set_test_d"), test);
        Body.Children.Add(bar);
    }

    // -- Sounds -----------------------------------------------------------------------------

    private async Task Sounds()
    {
        var info = Bar();
        var bar = Bar(InfoBarSeverity.Error);
        if (_state.Api is null) return;
        JsonNode? snd;
        try { snd = await _state.Api.GetAsync("sounds"); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(bar, e.Message); return; }
        if (_cat != "sounds") return;
        var note = snd?["note"]?.GetValue<string>() ?? "";
        var deck = _state.Snapshot.Decks.FirstOrDefault()?.DisplayName ?? "deck";
        var n = snd?["pickers"]?["notify_sound"]?["choices"]?.AsArray().Count - 1 ?? 0;
        info.Severity = InfoBarSeverity.Informational;
        info.Message = note.Length > 0 ? note : Strings.Tr("app_set_sounds_info", ("deck", deck), ("n", n));
        info.IsOpen = true;
        info.IsClosable = false;
        Body.Children.Remove(bar);
        foreach (var (key, title, desc) in new[] { ("notify_sound", "snd_notify_sound", "app_set_notify_sound_d"), ("click_sound", "snd_click_sound", "app_set_click_d") })
        {
            var p = snd?["pickers"]?[key];
            var choices = (p?["choices"]?.AsArray() ?? []).Select(c => (c!["id"]!.GetValue<string>(), c["label"]!.GetValue<string>())).ToList();
            var combo = Combo(choices, p?["current"]?.GetValue<string>() ?? "", 280);
            combo.SelectionChanged += async (_, _) => await Put(new Dictionary<string, string> { [key] = TagOf(combo) }, bar);
            var play = new Button { Content = Strings.Tr("app_play") };
            play.Click += async (_, _) => Say(bar, await _state.TryAsync(a => a.PostAsync("deck/sound", new { sound = TagOf(combo), key })));
            var sp = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
            sp.Children.Add(combo);
            sp.Children.Add(play);
            Card(Strings.Tr(title).TrimEnd(':'), Strings.Tr(desc), sp);
        }
        if (snd?["haptics"]?["available"]?.GetValue<bool>() == true)  // only a deck that can vibrate
        {
            var buzz = new ToggleSwitch { IsOn = snd["haptics"]?["on"]?.GetValue<bool>() ?? true, OnContent = "", OffContent = "", MinWidth = 0 };
            buzz.Toggled += async (_, _) => await Put(new { haptics = buzz.IsOn }, bar);
            Card(Strings.Tr("app_set_haptics"), Strings.Tr("app_set_haptics_d"), buzz);
        }
        var vol = _state.Snapshot.Volume;
        if (vol is not null)
            Card(Strings.Tr("app_row_volume"), Strings.Tr("app_set_volume_d"),
                SliderWithValue(0, 100, vol.Value, " %", v => _ = _state.TryAsync(a => a.PostAsync("deck/volume", new { level = v }))));
        else
            Card(Strings.Tr("app_row_volume"), Strings.Tr("snd_volume_unknown"), null);
        Body.Children.Add(bar);
        Foot(Strings.Tr("app_set_sounds_foot"));
    }

    // -- Deck screen --------------------------------------------------------------------------

    private void Screen()
    {
        var bar = Bar(InfoBarSeverity.Error);
        Body.Children.Remove(bar);
        void P(string k, object v) => _ = Put(new Dictionary<string, object> { [k] = v }, bar);
        Card(Strings.Tr("app_brightness"), Strings.Tr("app_set_bright_d"),
            SliderWithValue(DeckGeometry.MinBright, 100, Get("backlight_bright", 100), " %", v => P("backlight_bright", v)));

        var idle = new ToggleSwitch { IsOn = Get("backlight_idle", true), OnContent = "", OffContent = "", MinWidth = 0 };
        idle.Toggled += (_, _) => P("backlight_idle", idle.IsOn);
        Card(Strings.Tr("app_set_idle"), Strings.Tr("app_set_idle_d"), idle);
        var after = new NumberBox { Minimum = 1, Maximum = 240, Value = Get("backlight_idle_min", 10.0), SpinButtonPlacementMode = NumberBoxSpinButtonPlacementMode.Compact, Width = 120 };
        after.ValueChanged += (_, e) => { if (!double.IsNaN(e.NewValue)) P("backlight_idle_min", e.NewValue); };
        Card(Strings.Tr("app_set_after"), null, after, sub: true);
        Card(Strings.Tr("app_set_dim_to"), Strings.Tr("app_set_dim_to_d"),
            SliderWithValue(0, 100, Get("backlight_dim", 20), " %", v => P("backlight_dim", v)), sub: true);

        var night = Combo([("off", Strings.Tr("app_night_off")), ("sun", Strings.Tr("app_night_sun")), ("time", Strings.Tr("app_night_time"))],
                          Get("backlight_night", "off"), 300);
        night.SelectionChanged += (_, _) => P("backlight_night", TagOf(night));
        Card(Strings.Tr("app_set_night"), Strings.Tr("app_set_night_d"), night);
        var times = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        foreach (var key in new[] { "backlight_night_start", "backlight_night_end" })
        {
            var tp = new TimePicker { ClockIdentifier = "24HourClock", MinuteIncrement = 5 };
            if (TimeSpan.TryParse(Get(key, key.EndsWith("start") ? "22:00" : "07:00"), out var ts)) tp.SelectedTime = ts;
            tp.SelectedTimeChanged += (_, e) => { if (e.NewTime is { } t) P(key, $"{t.Hours:00}:{t.Minutes:00}"); };
            times.Children.Add(tp);
        }
        Card(Strings.Tr("app_set_night_times"), null, times, sub: true);
        Card(Strings.Tr("app_set_night_level"), null,
            SliderWithValue(0, 100, Get("backlight_night_level", 5), " %", v => P("backlight_night_level", v)), sub: true);

        var low = new ToggleSwitch { IsOn = Get("backlight_low_battery_dim", true), OnContent = "", OffContent = "", MinWidth = 0 };
        low.Toggled += (_, _) => P("backlight_low_battery_dim", low.IsOn);
        Card(Strings.Tr("app_set_lowbat"), Strings.Tr("app_set_lowbat_d"), low);
        Body.Children.Add(bar);
        Foot(Strings.Tr("app_set_screen_foot"));
    }

    // -- bridge.toml pages ------------------------------------------------------------------

    private async Task<JsonNode?> LoadConfig(string table, InfoBar bar)
    {
        if (_state.Api is null) return null;
        try { return await _state.Api.GetAsync("config/" + table); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(bar, e.Message); return null; }
    }

    private async Task SaveConfig(string table, Dictionary<string, object?> values, InfoBar bar)
    {
        if (_state.Api is null) return;
        try
        {
            await _state.Api.PutAsync("config/" + table, new { values });
            Say(bar, null, Strings.Tr("app_saved"));
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(bar, e.Message); }
    }

    private string ConfigFoot(JsonNode? cfg)
    {
        var file = Path.GetFileName(cfg?["path"]?.GetValue<string>() ?? "bridge.toml");
        return Strings.Tr(_state.Snapshot.BridgeMode == "attach" ? "app_set_attached_foot" : "app_set_bridge_toml_foot", ("file", file));
    }

    private async Task Voice()
    {
        var bar = Bar(InfoBarSeverity.Error);
        var cfg = await LoadConfig("voice", bar);
        if (cfg is null || _cat != "voice") return;
        Body.Children.Remove(bar);
        var v = cfg["values"]!;
        var enabled = new ToggleSwitch { IsOn = v["enabled"]?.GetValue<bool>() ?? true, OnContent = "", OffContent = "", MinWidth = 0 };
        Card(Strings.Tr("app_set_ptt"), Strings.Tr("app_set_ptt_d"), enabled);
        var pipeline = new TextBox { Text = v["pipeline"]?.GetValue<string>() ?? "", Width = 280 };
        Card(Strings.Tr("app_set_pipeline"), Strings.Tr("app_set_pipeline_d"), pipeline);
        var timeout = new NumberBox { Minimum = 5, Maximum = 300, Value = v["timeout"]?.GetValue<double>() ?? 30, SpinButtonPlacementMode = NumberBoxSpinButtonPlacementMode.Compact, Width = 120 };
        Card(Strings.Tr("app_set_answer_within"), null, timeout);
        var gain = v["mic_gain"]?.GetValue<int>() ?? 48;
        var mic = new Slider { Minimum = 0, Maximum = 64, Value = Math.Max(0, gain), StepFrequency = 1, Width = 200, IsEnabled = gain >= 0 };
        var micText = new TextBlock { Text = $"{(int)mic.Value} / 64", Width = 56, VerticalAlignment = VerticalAlignment.Center };
        mic.ValueChanged += (_, e) => micText.Text = $"{(int)e.NewValue} / 64";
        var leave = new CheckBox { Content = Strings.Tr("app_set_mic_leave"), IsChecked = gain < 0 };
        leave.Checked += (_, _) => mic.IsEnabled = false;
        leave.Unchecked += (_, _) => mic.IsEnabled = true;
        var micPanel = new StackPanel { Spacing = 4 };
        var micRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        micRow.Children.Add(mic);
        micRow.Children.Add(micText);
        micPanel.Children.Add(micRow);
        micPanel.Children.Add(leave);
        Card(Strings.Tr("app_set_mic"), Strings.Tr("app_set_mic_d"), micPanel);
        var format = Combo([("", Strings.Tr("app_format_default")), ("ogg", "OGG"), ("wav", "WAV"), ("flac", "FLAC"), ("mp3", "MP3")],
                           v["tts_format"]?.GetValue<string>() ?? "", 200);
        Card(Strings.Tr("app_set_format"), Strings.Tr("app_set_format_d"), format);
        var save = new Button { Content = Strings.Tr("app_save"), Style = St("AccentButtonStyle"), Margin = new Thickness(0, 8, 0, 0) };
        save.Click += async (_, _) => await SaveConfig("voice", new Dictionary<string, object?>
        {
            ["enabled"] = enabled.IsOn,
            ["pipeline"] = pipeline.Text.Trim(),
            ["timeout"] = double.IsNaN(timeout.Value) ? null : timeout.Value,
            ["mic_gain"] = leave.IsChecked == true ? -1 : (int)mic.Value,
            ["tts_format"] = TagOf(format).Length > 0 ? TagOf(format) : null,
        }, bar);
        Body.Children.Add(save);
        Body.Children.Add(bar);
        Foot(ConfigFoot(cfg));
    }

    private async Task HomeAssistant()
    {
        var bar = Bar(InfoBarSeverity.Error);
        var cfg = await LoadConfig("homeassistant", bar);
        var state = await LoadConfig("state", bar);
        if (cfg is null || state is null || _cat != "ha") return;
        Body.Children.Remove(bar);
        var v = cfg["values"]!;
        var url = new TextBox { Text = v["url"]?.GetValue<string>() ?? "", Width = 300 };
        var test = new Button { Content = Strings.Tr("app_test") };
        test.Click += async (_, _) =>
        {
            try
            {
                var r = await _state.Api!.PostAsync("config/homeassistant/test");
                if (r?["ok"]?.GetValue<bool>() == true)
                    Say(bar, null, Strings.Tr("app_ha_test_ok", ("version", r["version"]?.ToString() ?? "?"), ("ms", r["ms"]?.ToString() ?? "?")));
                else Say(bar, r?["message"]?.GetValue<string>() ?? "?");
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(bar, e.Message); }
        };
        var urlRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        urlRow.Children.Add(url);
        urlRow.Children.Add(test);
        Card(Strings.Tr("app_set_url"), null, urlRow);

        var tok = cfg["token"];
        var tokDesc = tok?["source"]?.GetValue<string>() switch
        {
            "env" => Strings.Tr("app_set_token_env"),
            "file" when tok?["present"]?.GetValue<bool>() == true => Strings.Tr("app_set_token_d", ("path", tok["path"]?.GetValue<string>() ?? "")),
            _ => Strings.Tr("app_set_token_none"),
        };
        var replace = new Button { Content = Strings.Tr("app_replace") };
        replace.Click += async (_, _) => await ReplaceToken(bar);
        Card(Strings.Tr("app_set_token"), tokDesc, replace);
        Card(Strings.Tr("app_set_token_where"), Strings.Tr("app_set_token_where_d"), null);

        var tls = new ToggleSwitch { IsOn = v["verify_tls"]?.GetValue<bool>() ?? true, OnContent = "", OffContent = "", MinWidth = 0 };
        Card(Strings.Tr("app_set_tls"), null, tls);
        var sv = state["values"]!;
        var source = Combo([("auto", Strings.Tr("app_source_auto")), ("websocket", Strings.Tr("app_source_ws")), ("poll", Strings.Tr("app_source_poll"))],
                           sv["source"]?.GetValue<string>() ?? "auto", 300);
        Card(Strings.Tr("app_set_source"), Strings.Tr("app_set_source_d"), source);
        var poll = new NumberBox { Minimum = 0.5, Maximum = 600, Value = sv["poll_interval"]?.GetValue<double>() ?? 2, SpinButtonPlacementMode = NumberBoxSpinButtonPlacementMode.Compact, Width = 120, SmallChange = 0.5 };
        Card(Strings.Tr("app_set_poll"), null, poll, sub: true);

        var save = new Button { Content = Strings.Tr("app_save"), Style = St("AccentButtonStyle"), Margin = new Thickness(0, 8, 0, 0) };
        save.Click += async (_, _) =>
        {
            await SaveConfig("homeassistant", new Dictionary<string, object?> { ["url"] = url.Text.Trim(), ["verify_tls"] = tls.IsOn }, bar);
            if (bar.Severity == InfoBarSeverity.Success)
                await SaveConfig("state", new Dictionary<string, object?>
                {
                    ["source"] = TagOf(source),
                    ["poll_interval"] = double.IsNaN(poll.Value) ? null : poll.Value,
                }, bar);
        };
        Body.Children.Add(save);
        Body.Children.Add(bar);
        Foot(ConfigFoot(cfg));
    }

    /// <summary>The token goes straight to the host, which writes it to the token file; it is
    /// never shown, kept in the app, or logged.</summary>
    private async Task ReplaceToken(InfoBar bar)
    {
        var box = new PasswordBox { PlaceholderText = Strings.Tr("app_set_token_new"), Width = 380 };
        var dlg = new ContentDialog
        {
            XamlRoot = XamlRoot,
            Title = Strings.Tr("app_set_token"),
            Content = box,
            PrimaryButtonText = Strings.Tr("app_save"),
            CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Primary,
        };
        if (await dlg.ShowAsync() != ContentDialogResult.Primary || box.Password.Trim().Length == 0) return;
        await SaveConfig("homeassistant", new Dictionary<string, object?> { ["token"] = box.Password.Trim() }, bar);
        box.Password = "";
        if (bar.Severity == InfoBarSeverity.Success) Show("ha");
    }

    // -- Advanced -----------------------------------------------------------------------------

    /// <summary>Advanced (J27): Reconnect, the activity log and About in plain words; the
    /// internals (the bridge config, its arguments, adb, the bridge log) only under a collapsed
    /// "Developer options".</summary>
    private async Task Advanced()
    {
        var bar = Bar(InfoBarSeverity.Error);
        Body.Children.Remove(bar);
        var snap = _state.Snapshot;
        var restart = new Button { Content = Strings.Tr("app_restart"), IsEnabled = snap.BridgeMode == "own" };
        restart.Click += async (_, _) => Say(bar, await _state.TryAsync(a => a.PostAsync("bridge/restart")));
        Card(Strings.Tr("app_set_connection"),
            snap.BridgeMode == "attach" ? Strings.Tr("app_attached") : Strings.Tr("app_set_connection_d"), restart);
        var log = new HyperlinkButton { Content = Strings.Tr("app_open_activity") };
        log.Click += (_, _) => App.Current.ShowWindow("activity");
        Card(Strings.Tr("app_set_activity"), Strings.Tr("app_set_activity_d"), log);
        Body.Children.Add(bar);

        // About and the adb path need the host
        JsonNode? bcfg = null, paths = null;
        if (_state.Api is not null)
        {
            try
            {
                bcfg = await _state.Api.GetAsync("config/bridge");
                paths = await _state.Api.GetAsync("paths");
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(bar, e.Message); }
            if (_cat != "advanced") return; // the user moved on while we waited
        }
        Body.Children.Remove(bar);

        var dir = AppContext.BaseDirectory.TrimEnd('\\');
        var ver = NavDeck.Core.AppDirs.Version ?? paths?["version"]?.GetValue<string>();
        var about = ver is null || paths?["checkout"]?.GetValue<bool>() == true
            ? Strings.Tr("app_set_about_dev", ("dir", dir))
            : Strings.Tr("app_set_about_d", ("version", ver), ("dir", dir));
        if (paths?["bundled_apk"] is JsonObject apk)
            about += Environment.NewLine + Strings.Tr("app_set_about_apk",
                ("build", $"{apk["commit"]} · {apk["time"]?.GetValue<string>().Replace('T', ' ').TrimEnd('Z')}"));
        if (NavDeck.Core.AppDirs.BuildStamp is { Length: > 0 } stamp)
            about = Strings.Tr("app_set_build", ("build", stamp)) + Environment.NewLine + about;
        Card(Strings.Tr("app_set_about"), about, null);

        // -- Developer options: built as ordinary cards, then moved into a collapsed expander
        var first = Body.Children.Count;
        var dflt = Get("config_default", "bridge.toml");
        var cfgBox = new TextBox { Text = Get("config_path", ""), PlaceholderText = dflt, Width = 340 };
        var browse = new Button { Content = Strings.Tr("app_browse") };
        browse.Click += async (_, _) =>
        {
            var picker = new Windows.Storage.Pickers.FileOpenPicker();
            picker.FileTypeFilter.Add(".toml");
            WinRT.Interop.InitializeWithWindow.Initialize(picker, WinRT.Interop.WindowNative.GetWindowHandle(App.Current.MainWindow!));
            var f = await picker.PickSingleFileAsync();
            if (f is not null) cfgBox.Text = f.Path;
        };
        var open = new Button { Content = Strings.Tr("app_open_file") };
        open.Click += async (_, _) => await App.Current.Tray!.OpenPath("config");
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        row.Children.Add(cfgBox);
        row.Children.Add(browse);
        row.Children.Add(open);
        Card(Strings.Tr("app_set_config"), Strings.Tr("app_set_config_d", ("path", dflt)), row, below: true);

        var args = new TextBox { Text = Get("bridge_args", ""), Width = 340 };
        Card(Strings.Tr("app_set_args"), Strings.Tr("app_set_args_d"), args, below: true);
        var save = new Button { Content = Strings.Tr("app_save"), Style = St("AccentButtonStyle") };
        save.Click += async (_, _) => await Put(new { config_path = cfgBox.Text.Trim(), bridge_args = args.Text.Trim() }, bar);
        Body.Children.Add(save);

        var state = snap.BridgeMode == "attach" ? Strings.Tr("app_attached")
            : snap.BridgeRunning ? Strings.Tr("app_set_bridge_own", ("pid", snap.Raw?["pid"]?.ToString() ?? "?"), ("time", Snapshot.Duration(snap.UptimeSeconds ?? 0)))
            : Strings.Tr("app_set_bridge_down", ("why", _state.Headline.Detail));
        Card(Strings.Tr("app_set_bridge"), state, null);
        var openLog = new Button { Content = Strings.Tr("app_open_file") };
        openLog.Click += async (_, _) => await App.Current.Tray!.OpenPath("bridge_log");
        Card(Strings.Tr("app_set_log"), @"%LOCALAPPDATA%\NavDeck\bridge.log", openLog);

        if (_state.Api is not null)
        {
            var adbFound = bcfg?["adb"]?.GetValue<string>();
            var adbBox = new TextBox { Text = bcfg?["values"]?["adb_path"]?.GetValue<string>() ?? "adb", PlaceholderText = "adb", Width = 340 };
            var adbSave = new Button { Content = Strings.Tr("app_save") };
            adbSave.Click += async (_, _) =>
            {
                var v = adbBox.Text.Trim();
                await SaveConfig("bridge", new Dictionary<string, object?> { ["adb_path"] = v.Length == 0 || v == "adb" ? null : v }, bar);
                if (bar.Severity != InfoBarSeverity.Success) return;
                await _state.TryAsync(a => a.PostAsync("bridge/restart"));
                if (_cat == "advanced") Show("advanced");
            };
            var adbRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
            adbRow.Children.Add(adbBox);
            adbRow.Children.Add(adbSave);
            Card(Strings.Tr("app_set_adb"), adbFound is null ? Strings.Tr("app_set_adb_missing") : Strings.Tr("app_set_adb_found", ("path", adbFound)),
                adbRow, below: true);
        }

        var dev = new StackPanel { Spacing = 4 };
        while (Body.Children.Count > first)
        {
            var c = Body.Children[first];
            Body.Children.RemoveAt(first);
            dev.Children.Add(c);
        }
        var head = new StackPanel { Padding = new Thickness(0, 6, 0, 6) };
        head.Children.Add(new TextBlock { Text = Strings.Tr("app_dev_options") });
        head.Children.Add(new TextBlock { Text = Strings.Tr("app_dev_options_d"), Style = St("CaptionTextBlockStyle"), Foreground = Res("TextFillColorSecondaryBrush"), TextWrapping = TextWrapping.Wrap });
        var expander = new Expander
        {
            Header = head, Content = dev, IsExpanded = false, Margin = new Thickness(0, 12, 0, 0),
            HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
        };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(expander, Strings.Tr("app_dev_options"));
        Body.Children.Add(expander);
        Body.Children.Add(bar);
    }
}
