using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using NavDeck.Core;

namespace NavDeck.App.Pages;

/// <summary>
/// J13: the layout's cameras, next to its keys and its text. Each camera has the few choices
/// that matter: which camera, what makes it pop up (a sensor NavDeck suggests from the same
/// device or room, or nothing: a key only), the clip length, sound, size on the deck, and a
/// key that opens it. "Show on the deck now" tests it as it is set here. Everything else (quiet
/// hours, cropping, cooldown) is in the text, one click away. Like the key editor, every change
/// is saved at once and Undo steps back. The host does the work: <c>layouts/cameras</c>,
/// <c>ha/cameras</c>, the <c>set_camera</c>/<c>remove_camera</c> edits (camera_setup.py) and
/// <c>camera/test</c>.
/// J23: live video needs camera support (aiortc, PyAV) that the host downloads by itself once
/// a deck's layout has a camera: the card says what and how big, shows the progress, and has a
/// button to download it sooner or retry.
/// </summary>
public sealed partial class LayoutsPage
{
    private bool CameraTab => EditorTabs.SelectedIndex == 2;
    private JsonNode? _haCams;              // ha/cameras (cached for the page's life)
    private string? _haCamsError;
    private bool _addingCamera;
    private int _camGen;
    private string? _libsJob;               // a download this page follows
    private bool _libsJustReady;            // downloaded here: say so once it's done

    private async Task<JsonNode?> HaCamerasAsync()
    {
        if (_haCams is not null || Api is null) return _haCams;
        try
        {
            _haCams = await Api.GetAsync("ha/cameras");
            _haCamsError = null;
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { _haCamsError = e.Message; }
        return _haCams;
    }

    private JsonNode? HaCamera(string entity) =>
        _haCams?["cameras"]?.AsArray().FirstOrDefault(c => c?["entity_id"]?.GetValue<string>() == entity);

    private Dictionary<string, string> SensorNames()
    {
        var d = new Dictionary<string, string>();
        foreach (var s in _haCams?["sensors"]?.AsArray() ?? [])
            if (s?["entity_id"]?.GetValue<string>() is { } id) d[id] = s["name"]?.GetValue<string>() ?? id;
        return d;
    }

    /// <summary>The Cameras tab: support (when needed), the layout's cameras, Add.</summary>
    private async Task ShowCamerasAsync()
    {
        if (_id.Length == 0 || Api is null) return;
        var gen = ++_camGen;
        var res = await Call(a => a.PostAsync("layouts/cameras", new { id = _id, raw = _raw }));
        await HaCamerasAsync();
        if (res is null || gen != _camGen) return;
        CameraPanel.Children.Clear();
        CameraPanel.Children.Add(Head(Strings.Tr("app_ed_tab_cameras")));
        CameraPanel.Children.Add(Ui.Text(Strings.Tr("app_cam_intro"), secondary: true));

        var cams = res["cameras"]?.AsArray() ?? [];
        var libs = res["libs"]?.GetValue<string>() ?? "ready";
        if ((libs != "ready" && (cams.Count > 0 || _addingCamera || _libsJob is not null)) || _libsJustReady)
            CameraPanel.Children.Add(await LibsCardAsync());

        if (_addingCamera)
        {
            CameraPanel.Children.Add(CameraPicker());
            return;
        }
        if (cams.Count == 0)
            CameraPanel.Children.Add(Ui.Text(Strings.Tr("app_cam_none"), secondary: true));
        var windows = res["window_sizes"]?.AsArray().Select(v => v!.GetValue<double>()).ToList() ?? [1.0, 0.9, 0.75, 0.6];
        var durations = res["durations"]?.AsArray().Select(v => v!.GetValue<double>()).ToList() ?? [10, 15, 20, 30, 60];
        foreach (var c in cams)
            if (c is not null) CameraPanel.Children.Add(CameraEditor(c, windows, durations));
        var add = new Button { Content = Strings.Tr("app_cam_add") };
        add.Click += async (_, _) => { _addingCamera = true; await ShowCamerasAsync(); };
        CameraPanel.Children.Add(add);
    }

    // -- add: pick a camera from Home Assistant ---------------------------------------------------

    private FrameworkElement CameraPicker()
    {
        var sp = new StackPanel { Spacing = 8 };
        sp.Children.Add(Ui.Text(Strings.Tr("app_cam_new_head"), "BodyStrongTextBlockStyle"));
        var list = new ListView { SelectionMode = ListViewSelectionMode.None, IsItemClickEnabled = true, MaxHeight = 320 };
        var ha = _haCams?["cameras"]?.AsArray() ?? [];
        if (_haCamsError is not null)
            sp.Children.Add(new TextBlock { Text = Strings.Tr("app_se_no_ha", ("error", _haCamsError)), TextWrapping = TextWrapping.Wrap, Foreground = Res("TdBad") });
        else if (ha.Count == 0)
            sp.Children.Add(Ui.Text(Strings.Tr("app_cam_no_cameras"), secondary: true));
        foreach (var c in ha)
        {
            if (c?["entity_id"]?.GetValue<string>() is not { } eid) continue;
            var name = c["name"]?.GetValue<string>() ?? eid;
            var area = c["area"]?.GetValue<string>() ?? "";
            var row = EntityRow(eid, name, area, "videocam", false);
            list.Items.Add(row);
        }
        list.ItemClick += async (_, e) =>
        {
            if (e.ClickedItem is not FrameworkElement { Tag: string eid }) return;
            var cam = HaCamera(eid);
            var setup = new JsonObject
            {
                ["entity"] = eid, ["trigger"] = new JsonArray(CameraChoices.DefaultTrigger(cam).Select(t => (JsonNode)t).ToArray()),
                ["duration"] = 15, ["sound"] = true, ["window"] = 0.9, ["key"] = true,
            };
            if (await EditAsync(new { op = "set_camera", camera = setup }) is null) return;
            _addingCamera = false;
            await ShowCamerasAsync();
        };
        sp.Children.Add(list);
        var back = new Button { Content = Strings.Tr("app_cancel") };
        back.Click += async (_, _) => { _addingCamera = false; await ShowCamerasAsync(); };
        sp.Children.Add(back);
        return sp;
    }

    // -- one camera ---------------------------------------------------------------------------------

    private FrameworkElement CameraEditor(JsonNode c, List<double> windows, List<double> durations)
    {
        var id = c["id"]!.GetValue<string>();
        var entity = c["entity"]?.GetValue<string>() ?? "";
        var name = c["name"]?.GetValue<string>() is { Length: > 0 } n ? n : entity;
        var triggers = c["trigger"]?.AsArray().Select(t => t!.GetValue<string>()).ToList() ?? [];
        var duration = c["duration"]?.GetValue<double>() ?? 15;
        var sound = c["sound"]?.GetValue<bool>() ?? true;
        var window = c["window"]?.GetValue<double>() ?? 0.9;
        var hasKey = (c["keys"]?.AsArray().Count ?? 0) > 0;
        var haCam = HaCamera(entity);

        var sp = new StackPanel { Spacing = 10 };
        sp.Children.Add(Head(name));
        var area = haCam?["area"]?.GetValue<string>() ?? "";
        sp.Children.Add(new TextBlock
        {
            Text = (area.Length > 0 ? area + " · " : "") + entity, Foreground = Res("TextFillColorSecondaryBrush"),
            Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"],
        });

        // what makes it pop up
        var names = SensorNames();
        var trigNames = c["trigger_names"]?.AsArray().Select(t => t?.GetValue<string>() ?? "").ToList() ?? [];
        for (var i = 0; i < triggers.Count && i < trigNames.Count; i++)
            if (trigNames[i].Length > 0) names.TryAdd(triggers[i], trigNames[i]);
        var trigChoices = CameraChoices.Triggers(haCam, triggers, names);
        var trig = new ComboBox { Header = Strings.Tr("app_cam_trigger"), MinWidth = 280, MaxWidth = 420 };
        foreach (var t in trigChoices) trig.Items.Add(t.Label);
        trig.SelectedIndex = CameraChoices.IndexOf(trigChoices, triggers);
        sp.Children.Add(trig);
        if (haCam?["suggested"]?.AsArray().Count > 0)
            sp.Children.Add(new TextBlock { Text = Strings.Tr("app_cam_trigger_hint"), Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"], Foreground = Res("TextFillColorSecondaryBrush"), TextWrapping = TextWrapping.Wrap });
        var keyOnly = triggers.Count == 0;

        // clip length, sound, size
        var durChoices = CameraChoices.Durations(durations, duration);
        var dur = new ComboBox { Header = Strings.Tr("app_cam_length"), MinWidth = 180 };
        foreach (var d in durChoices) dur.Items.Add(d.Label);
        dur.SelectedIndex = durChoices.ToList().FindIndex(d => d.Value == duration);
        var winChoices = CameraChoices.Windows(windows, window);
        var win = new ComboBox { Header = Strings.Tr("app_cam_window"), MinWidth = 180 };
        foreach (var w in winChoices) win.Items.Add(w.Label);
        win.SelectedIndex = winChoices.ToList().FindIndex(w => Math.Abs(w.Value - window) < 0.001);
        sp.Children.Add(Ui.Row(12, dur, win));
        var snd = new CheckBox { Content = Strings.Tr("app_cam_sound"), IsChecked = sound, Visibility = keyOnly ? Visibility.Collapsed : Visibility.Visible };
        sp.Children.Add(snd);
        var key = new CheckBox { Content = Strings.Tr("app_cam_key"), IsChecked = hasKey || keyOnly, IsEnabled = !keyOnly };
        sp.Children.Add(key);
        if (keyOnly) sp.Children.Add(new TextBlock { Text = Strings.Tr("app_cam_key_always"), Style = (Style)Application.Current.Resources["CaptionTextBlockStyle"], Foreground = Res("TextFillColorSecondaryBrush"), TextWrapping = TextWrapping.Wrap });

        JsonObject Setup() => new()
        {
            ["id"] = id, ["entity"] = entity,
            ["trigger"] = new JsonArray(trigChoices[Math.Max(0, trig.SelectedIndex)].Value.Select(t => (JsonNode)t).ToArray()),
            ["duration"] = durChoices[Math.Max(0, dur.SelectedIndex)].Value,
            ["sound"] = snd.IsChecked == true,
            ["window"] = winChoices[Math.Max(0, win.SelectedIndex)].Value,
            ["key"] = key.IsChecked == true,
        };
        async Task Apply()
        {
            if (await EditAsync(new { op = "set_camera", camera = Setup() }) is not null) await ShowCamerasAsync();
        }
        trig.SelectionChanged += async (_, _) => await Apply();
        dur.SelectionChanged += async (_, _) => await Apply();
        win.SelectionChanged += async (_, _) => await Apply();
        snd.Click += async (_, _) => await Apply();
        key.Click += async (_, _) => await Apply();

        // test, remove
        var test = new Button { Content = Strings.Tr("app_cam_test"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        test.Click += async (_, _) => await TestCameraAsync(Setup(), name);
        var remove = new Button { Content = Strings.Tr("app_cam_remove") };
        remove.Click += async (_, _) =>
        {
            if (await EditAsync(new { op = "remove_camera", id }) is null) return;
            await ShowCamerasAsync();
            Message.Severity = InfoBarSeverity.Informational;
            Message.Message = Strings.Tr("app_cam_removed", ("name", name));
            var undo = new Button { Content = Strings.Tr("app_se_undo") };
            undo.Click += async (_, _) => { Message.ActionButton = null; Message.IsOpen = false; await StepAsync(_undo, _redo); };
            Message.ActionButton = undo;
            Message.IsOpen = true;
        };
        sp.Children.Add(Ui.Row(8, test, remove));

        // everything else lives in the text
        var custom = c["custom"]?.AsArray().Select(k => k!.GetValue<string>()).ToList() ?? [];
        var more = new StackPanel();
        if (custom.Count > 0)
            more.Children.Add(Ui.Text(Strings.Tr("app_cam_custom", ("keys", string.Join(", ", custom.Select(KeyName)))), secondary: true));
        more.Children.Add(Ui.Text(Strings.Tr("app_cam_more"), secondary: true));
        var link = new HyperlinkButton { Content = Strings.Tr("app_cam_edit_text"), Padding = new Thickness(0, 4, 0, 4) };
        var c0 = c["kind"]?.GetValue<string>() == "popup" ? ("camera", id) : ("buttons", id);
        link.Click += (_, _) => OpenTextAt(c0.Item1, c0.Item2);
        more.Children.Add(link);
        sp.Children.Add(more);

        var card = new Border
        {
            Child = sp, Padding = new Thickness(12), CornerRadius = new CornerRadius(6), BorderThickness = new Thickness(1),
            BorderBrush = Res("CardStrokeColorDefaultBrush"),
        };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(card, name);
        return card;
    }

    /// <summary>A key set by hand in a camera table, in plain words where there are some.</summary>
    private static string KeyName(string key) =>
        Strings.Tr("app_cam_k_" + key) is var t && t != "app_cam_k_" + key ? t : key;

    private async Task TestCameraAsync(JsonObject setup, string name)
    {
        if (Api is null) return;
        setup["label"] = name;
        try
        {
            await Api.PostAsync("camera/test", new { camera = setup, device = Deck });
            Message.ActionButton = null;
            Message.Severity = InfoBarSeverity.Success;
            Message.Message = Strings.Tr("app_cam_test_sent");
            Message.IsOpen = true;
        }
        catch (HostApiException e) when (e.Code == "camera_libs")
        {
            Say(e.Message);
            _libsJob ??= "";   // show the support card even without cameras listed
            await ShowCamerasAsync();
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say(e.Message); }
    }

    // -- J23: camera support ------------------------------------------------------------------------

    private async Task<FrameworkElement> LibsCardAsync()
    {
        var info = await Call(a => a.GetAsync("camera/libs"));
        var sp = new StackPanel { Spacing = 8 };
        var card = Ui.Card(sp);
        sp.Children.Add(Ui.Text(Strings.Tr("app_cam_libs_head"), "BodyStrongTextBlockStyle"));
        var state = info?["state"]?.GetValue<string>() ?? "missing";
        var mb = info?["mb"]?.GetValue<int>() ?? 34;
        if (state == "ready")
        {
            sp.Children.Add(Ui.Status("ok", Strings.Tr("app_cam_libs_ready")));
            return card;
        }
        if (state == "unsupported")
        {
            sp.Children.Add(Ui.Status("warn", Strings.Tr("app_cam_libs_unsupported")));
            return card;
        }
        sp.Children.Add(Ui.Text(Strings.Tr("app_cam_libs_body", ("mb", mb))));
        var licence = Ui.Row(6, Ui.Text(Strings.Tr("app_cam_libs_licence"), "CaptionTextBlockStyle", secondary: true),
                             Ui.Link(Strings.Tr("app_cam_libs_licence_link"), info?["licence_url"]?.GetValue<string>() ?? "https://github.com/aiortc/aiortc"));
        sp.Children.Add(licence);
        var bar = new ProgressBar { Maximum = 100, Visibility = Visibility.Collapsed, MaxWidth = 420, HorizontalAlignment = HorizontalAlignment.Left, Width = 420 };
        var line = Ui.Text("", "CaptionTextBlockStyle");
        line.Visibility = Visibility.Collapsed;
        var go = new Button { Content = Strings.Tr("app_cam_libs_download", ("mb", mb)), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        if (info?["error"] is not null && state != "downloading")
        {
            sp.Children.Add(Ui.Status("bad", Strings.Tr("app_cam_libs_failed")));
            go.Content = Strings.Tr("app_cam_libs_retry");
        }
        sp.Children.Add(go);
        sp.Children.Add(bar);
        sp.Children.Add(line);
        go.Click += async (_, _) =>
        {
            go.IsEnabled = false;
            var job = await Call(a => a.PostAsync("camera/libs", new { confirm = true }));
            if (job?["id"]?.GetValue<string>() is { } jid) await FollowLibsAsync(jid, bar, line, go);
            else go.IsEnabled = true;
        };
        if (state == "downloading" && info?["job"]?.GetValue<string>() is { } running)
        {
            go.IsEnabled = false;
            _ = FollowLibsAsync(running, bar, line, go);
        }
        return card;
    }

    /// <summary>Follows the download: a bar and "Downloading… 12 of 34 MB" until done; then the
    /// tab again (ready, or the error with Try again).</summary>
    private async Task FollowLibsAsync(string jid, ProgressBar bar, TextBlock line, Button go)
    {
        _libsJob = jid;
        bar.Visibility = Visibility.Visible;
        line.Visibility = Visibility.Visible;
        while (_libsJob == jid)
        {
            var job = await Call(a => a.GetAsync($"jobs/{jid}"));
            if (job is null) break;
            var p = job["progress"];
            var (done, total, pct) = CameraChoices.Progress(p?["done"]?.GetValue<long>() ?? 0, p?["total"]?.GetValue<long>() ?? 0);
            bar.Value = pct;
            line.Text = Strings.Tr("app_cam_libs_progress", ("done", done), ("total", total));
            if (job["state"]?.GetValue<string>() != "running") break;
            await Task.Delay(400);
        }
        if (_libsJob != jid) return;
        _libsJob = null;
        _libsJustReady = true;
        await ShowCamerasAsync();
    }
}
