using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// Add a deck (J8): the devices adb sees, what NavDeck knows about each (Android version,
/// root, a recognised model), a name, then <c>POST decks</c> and the install job with a
/// four-step progress. Built in code so the setup wizard and Overview's dialog share it.
/// </summary>
public sealed class AddDeckFlow
{
    private readonly AppState _state;
    private readonly StackPanel _list = new() { Spacing = 8 };
    private readonly StackPanel _empty = new() { Spacing = 4, Visibility = Visibility.Collapsed };
    private readonly StackPanel _linked = new() { Spacing = 8, Visibility = Visibility.Collapsed };
    private string? _linkedDeck;
    private readonly TextBox _name = new() { Width = 300, HorizontalAlignment = HorizontalAlignment.Left };
    private readonly Button _add = new() { Style = Ui.St("AccentButtonStyle") };
    private readonly StackPanel _form = new() { Spacing = 10 };
    private readonly StackPanel _progress = new() { Spacing = 8, Visibility = Visibility.Collapsed };
    private readonly List<(ProgressRing Ring, FontIcon Icon, TextBlock Text)> _steps = [];
    private readonly TextBlock _result = new() { TextWrapping = TextWrapping.Wrap };
    private readonly Button _retry = new() { Visibility = Visibility.Collapsed };
    private readonly Button _replace;
    private readonly ListView _log = new() { SelectionMode = ListViewSelectionMode.None, MaxHeight = 200 };
    private readonly Expander _details = new() { HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch };
    private readonly DispatcherTimer _timer = new() { Interval = TimeSpan.FromSeconds(3) };
    private IReadOnlyList<AdbDevice> _devices = [];
    private string _shown = "";
    private string? _selected;
    private bool _busy, _nameEdited, _loading;

    public StackPanel Root { get; } = new() { Spacing = 14 };

    /// <summary>The deck that was added and said hello.</summary>
    public string? AddedDeck { get; private set; }

    /// <summary>After the hello: the new deck's config id.</summary>
    public event Action<string>? Added;

    /// <summary>The only device is already a connected deck (a fresh install's <c>deck</c>
    /// linked to it): nothing to add, the wizard may go on with that deck.</summary>
    public event Action<string>? AlreadyLinked;

    /// <summary>"How?" next to "no device": open the device-prep help (null = no link).</summary>
    public Action? ShowPrep { get; set; }

    public AddDeckFlow(AppState state)
    {
        _state = state;
        Root.Children.Add(Ui.Text(Strings.Tr("ob_add_d"), secondary: true));
        Root.Children.Add(_list);
        var how = new HyperlinkButton { Content = Strings.Tr("ob_add_how"), Padding = new Thickness(0) };
        how.Click += (_, _) => ShowPrep?.Invoke();
        _empty.Children.Add(Ui.Status("warn", Strings.Tr("ob_add_none")));
        _empty.Children.Add(how);
        Root.Children.Add(_empty);
        Root.Children.Add(_linked);

        _name.Header = Strings.Tr("ob_add_name");
        _name.TextChanged += (_, _) => { if (!_loading) _nameEdited = true; UpdateButton(); };
        _add.Content = Strings.Tr("ob_add_go");
        _add.Click += async (_, _) => await AddAsync();
        _form.Children.Add(_name);
        _form.Children.Add(_add);
        Root.Children.Add(_form);

        foreach (var key in new[] { "ob_add_p_config", "ob_add_p_install", "ob_add_p_hello", "ob_add_p_done" })
        {
            var ring = new ProgressRing { Width = 16, Height = 16, IsActive = false, Visibility = Visibility.Collapsed };
            var icon = Ui.Icon("", 16, "TextFillColorTertiaryBrush");
            var text = Ui.Text(Strings.Tr(key), secondary: true);
            text.VerticalAlignment = VerticalAlignment.Center;
            var cell = new Grid { Width = 16, Height = 16 };
            cell.Children.Add(icon);
            cell.Children.Add(ring);
            _steps.Add((ring, icon, text));
            _progress.Children.Add(Ui.Row(10, cell, text));
        }
        _progress.Children.Add(_result);
        _retry.Content = Strings.Tr("ob_add_retry");
        _retry.Click += async (_, _) => { if (AddedDeckPending is { } d) await InstallAsync(d); };
        _replace = ReplaceAppButton.Create(
            () => _state.Snapshot.Label(AddedDeckPending ?? ""),
            async () => { if (AddedDeckPending is { } d) await InstallAsync(d, replace: true); });
        _progress.Children.Add(Ui.Row(8, _retry, _replace));
        _details.Header = Strings.Tr("ob_add_details");
        _details.Content = _log;
        _progress.Children.Add(_details);
        Root.Children.Add(_progress);

        _timer.Tick += async (_, _) => { if (!_busy) await RefreshAsync(); };
        UpdateButton();
    }

    /// <summary>Saved in the config, install not (yet) done: Retry installs again.</summary>
    private string? AddedDeckPending { get; set; }

    public void Start()
    {
        _timer.Start();
        _ = RefreshAsync();
    }

    public void Stop() => _timer.Stop();

    public async Task RefreshAsync()
    {
        if (_state.Api is null || AddedDeckPending is not null) return;
        try { _devices = AdbDevice.ListFrom(await _state.Api.GetAsync("adb/devices")); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { return; }
        var addable = _devices.Where(d => d.CanAdd).ToList();
        var linked = addable.Count == 0
            ? _devices.FirstOrDefault(d => d.State == "device" && d.Deck is { } n && _state.Snapshot.Decks.Any(x => x.Name == n && x.Link))
            : null;
        var sig = string.Join("|", _devices.Select(d => $"{d.Serial}:{d.State}:{d.Deck}:{d.Supported}")) + "|" + linked?.Deck;
        if (sig == _shown) return;
        _shown = sig;
        _list.Children.Clear();
        if (_selected is null || addable.All(d => d.Serial != _selected)) _selected = addable.FirstOrDefault()?.Serial;
        foreach (var d in _devices.OrderBy(d => d.CanAdd ? 0 : 1)) _list.Children.Add(DeviceCard(d));
        _empty.Visibility = addable.Count == 0 && linked is null ? Visibility.Visible : Visibility.Collapsed;
        ShowLinked(linked);
        _form.Visibility = addable.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        SuggestName();
        UpdateButton();
    }

    /// <summary>The only device is already a connected deck: say so, let the wizard go on,
    /// and offer to install the NavDeck app on it again (it may run an older or a developer's
    /// version; a foreign signature then gets "Remove the old app and install").</summary>
    private void ShowLinked(AdbDevice? d)
    {
        _linked.Children.Clear();
        _linked.Visibility = d is null ? Visibility.Collapsed : Visibility.Visible;
        if (d?.Deck is not { } deck) return;
        _linked.Children.Add(Ui.Status("ok", Strings.Tr("ob_add_linked", ("model", d.DisplayModel), ("deck", _state.Snapshot.Label(deck)))));
        var again = new Button { Content = Strings.Tr("ob_add_reinstall") };
        again.Click += async (_, _) =>
        {
            again.IsEnabled = false;
            _linked.Visibility = Visibility.Collapsed;
            AddedDeckPending = deck;
            _progress.Visibility = Visibility.Visible;
            for (var i = 0; i < _steps.Count; i++) SetStep(i, "pending");
            SetStep(0, "done");
            await InstallAsync(deck);
        };
        _linked.Children.Add(again);
        if (_linkedDeck != deck)
        {
            _linkedDeck = deck;
            AlreadyLinked?.Invoke(deck);
        }
    }

    private UIElement DeviceCard(AdbDevice d)
    {
        var lines = new StackPanel { Spacing = 2 };
        var head = Ui.Text(d.DisplayModel, bold: true);
        lines.Children.Add(head);
        var facts = d.Facts().ToList();
        facts.Insert(0, Strings.Tr(d.Transport == "network" ? "ob_add_network" : "ob_add_usb"));
        foreach (var f in facts) lines.Children.Add(Ui.Text(f, "CaptionTextBlockStyle", secondary: true));
        if (d.Blocker is { } why)
        {
            var w = Ui.Text(why, "CaptionTextBlockStyle");
            w.Foreground = Ui.Res(d.Deck is not null ? "TextFillColorSecondaryBrush" : "TdWarn");
            lines.Children.Add(w);
        }
        var phone = Ui.Icon("", 24, d.CanAdd ? "AccentTextFillColorPrimaryBrush" : "TextFillColorDisabledBrush");
        phone.VerticalAlignment = VerticalAlignment.Top;
        var content = Ui.Row(12, phone, lines);
        var rb = new RadioButton
        {
            GroupName = "adddeck-" + GetHashCode(), Content = content, IsEnabled = d.CanAdd && !_busy,
            IsChecked = d.Serial == _selected, Tag = d.Serial, HorizontalAlignment = HorizontalAlignment.Stretch,
        };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(rb, d.DisplayModel);
        rb.Checked += (_, _) =>
        {
            _selected = d.Serial;
            SuggestName();
            UpdateButton();
        };
        return Ui.Card(rb);
    }

    private void SuggestName()
    {
        if (_nameEdited && _name.Text.Length > 0) return;
        var d = _devices.FirstOrDefault(x => x.Serial == _selected);
        _loading = true;
        _name.Text = d is null ? "" : Onboarding.SuggestLabel(d.Model);
        _loading = false;
        _nameEdited = false;
    }

    private void UpdateButton() =>
        _add.IsEnabled = !_busy && _selected is not null && _name.Text.Trim().Length is > 0 and <= 40;

    private void SetStep(int i, string state)
    {
        var (ring, icon, text) = _steps[i];
        ring.IsActive = state == "running";
        ring.Visibility = state == "running" ? Visibility.Visible : Visibility.Collapsed;
        icon.Visibility = state == "running" ? Visibility.Collapsed : Visibility.Visible;
        (icon.Glyph, icon.Foreground) = state switch
        {
            "done" => ("", Ui.Res("TdOk")),
            "failed" => ("", Ui.Res("TdBad")),
            _ => ("", Ui.Res("TextFillColorTertiaryBrush")),
        };
        text.Foreground = Ui.Res(state is "running" or "done" or "failed" ? "TextFillColorPrimaryBrush" : "TextFillColorSecondaryBrush");
    }

    private void Fail(int step, string message)
    {
        SetStep(step, "failed");
        _result.Text = message;
        _result.Foreground = Ui.Res("TdBad");
    }

    private async Task AddAsync()
    {
        if (_state.Api is null || _selected is null) return;
        _busy = true;
        UpdateButton();
        foreach (var c in _list.Children.OfType<Border>()) if (c.Child is Control ctl) ctl.IsEnabled = false;
        _name.IsEnabled = false;
        _progress.Visibility = Visibility.Visible;
        for (var i = 0; i < _steps.Count; i++) SetStep(i, "pending");
        SetStep(0, "running");
        _result.Text = "";
        _retry.Visibility = Visibility.Collapsed;
        var label = _name.Text.Trim();
        var taken = _state.Snapshot.Decks.Select(d => d.Name).ToList();
        string? deck = null;
        try
        {
            // the host refuses a taken id (409 exists): try the next one, as SuggestName would
            for (var attempt = 0; attempt < 5 && deck is null; attempt++)
            {
                var id = Onboarding.DeckId(label, taken);
                try
                {
                    var r = await _state.Api.PostAsync("decks", new { name = id, serial = _selected, label });
                    deck = r?["name"]?.GetValue<string>() ?? id;
                }
                catch (HostApiException e) when (e.Code == "exists") { taken.Add(id); }
            }
            if (deck is null) throw new HostApiException(409, "exists", Strings.Tr("ob_err_exists", ("deck", label)));
            Log.Info($"deck added: {deck}");
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            Fail(0, e.Message);
            _busy = false;
            _name.IsEnabled = true;
            _shown = "";
            await RefreshAsync();
            UpdateButton();
            return;
        }
        SetStep(0, "done");
        AddedDeckPending = deck;
        await InstallAsync(deck);
    }

    /// <summary>The existing install flow (<c>POST deck/install</c>, as the deck card's
    /// install does): an installed NavDeck installs the deck app it carries, a checkout the
    /// last build; never a build here (that's a developer's step). <paramref name="replace"/>:
    /// the user agreed to remove an app signed with another key first.</summary>
    private async Task InstallAsync(string deck, bool replace = false)
    {
        if (_state.Api is null) return;
        _busy = true;
        _retry.Visibility = Visibility.Collapsed;
        _replace.Visibility = Visibility.Collapsed;
        _result.Text = "";
        _log.Items.Clear();
        SetStep(1, "running");
        SetStep(2, "pending");
        SetStep(3, "pending");
        var lines = new List<string>();
        string? state = null;
        try
        {
            var job = await _state.Api.PostAsync("deck/install", new { deck, build = false, replace });
            var id = job!["id"]!.GetValue<string>();
            while (true)
            {
                job = await _state.Api.GetAsync($"jobs/{id}");
                var all = job?["lines"]?.AsArray().Select(l => l?.GetValue<string>() ?? "").ToList() ?? [];
                for (var i = lines.Count; i < all.Count; i++)
                    _log.Items.Add(new TextBlock { Text = all[i], FontFamily = new FontFamily("Cascadia Mono, Consolas"), FontSize = 12, TextWrapping = TextWrapping.Wrap });
                lines = all;
                if (Onboarding.InstallPhase(lines) == 2) { SetStep(1, "done"); SetStep(2, "running"); }
                state = job?["state"]?.GetValue<string>();
                if (state is not null and not "running") break;
                await Task.Delay(1000);
            }
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            lines.Add(e.Message);
            state = "failed";
        }
        _busy = false;
        if (state == "done")
        {
            SetStep(1, "done");
            SetStep(2, "done");
            SetStep(3, "done");
            _result.Text = Strings.Tr("ob_add_done", ("deck", _state.Snapshot.Label(deck)));
            _result.Foreground = Ui.Res("TdOk");
            if (Onboarding.SetupAgain(lines))
            {
                _result.Text += " " + Strings.Tr("ob_replace_setup_again", ("deck", _state.Snapshot.Label(deck)));
                _result.Foreground = Ui.Res("TdWarn");
            }
            AddedDeckPending = null;
            AddedDeck = deck;
            _form.Visibility = Visibility.Collapsed;
            _list.Visibility = Visibility.Collapsed;
            // J31: a device that allows it gets one question; the layout comes after the answer
            var info = await FullSetupPanel.InfoAsync(_state, deck);
            if (info?["available"]?.GetValue<bool>() == true && info["mode"]?.GetValue<string>() != "full")
            {
                var panel = new FullSetupPanel(_state, deck, info["steps"]!.AsArray());
                Root.Children.Add(panel.Root);
                panel.Finished += _ => Added?.Invoke(deck);
                return;
            }
            Added?.Invoke(deck);
            return;
        }
        var phase = Onboarding.InstallPhase(lines);
        if (phase == 2) SetStep(1, "done");
        var why = Onboarding.InstallFailureKey(lines);
        Fail(phase, Strings.Tr("ob_add_failed") + (why is null ? "" : " " + Strings.Tr(why)));
        _retry.Visibility = Visibility.Visible;
        if (Onboarding.NeedsAppReplace(lines)) _replace.Visibility = Visibility.Visible;
        _details.IsExpanded = why is null;
    }
}

/// <summary>
/// The first layout for a deck (J8's last step). Until J11's starter layout from the user's
/// own Home Assistant exists, it offers the layout library with <c>example</c> preselected,
/// and says that its entities are made up.
/// J11 hook: put the starter-layout picker in front of <see cref="Root"/>'s library choice
/// (e.g. when <c>GET layouts/starter</c> answers) and preselect what it saved.
/// </summary>
public sealed class LayoutOffer
{
    private readonly AppState _state;
    private readonly ComboBox _decks = new() { MinWidth = 200 };
    private readonly ComboBox _layouts = new() { MinWidth = 260 };
    private readonly TextBlock _note = new() { TextWrapping = TextWrapping.Wrap, Foreground = Ui.Res("TextFillColorSecondaryBrush") };
    private readonly Button _put = new() { Style = Ui.St("AccentButtonStyle") };
    private readonly StackPanel _status = new();

    public StackPanel Root { get; } = new() { Spacing = 12 };

    /// <summary>A layout reached a deck: (deck, layout).</summary>
    public event Action<string, string>? Deployed;

    public LayoutOffer(AppState state)
    {
        _state = state;
        _decks.Header = Strings.Tr("ob_lay_deck");
        _layouts.Header = Strings.Tr("ob_lay_layout");
        _layouts.SelectionChanged += (_, _) => UpdateNote();
        _put.Content = Strings.Tr("ob_lay_put");
        _put.Click += async (_, _) => await PutAsync();
        Root.Children.Add(Ui.Text(Strings.Tr("ob_lay_d"), secondary: true));
        var row = Ui.Row(12, _decks, _layouts);
        row.HorizontalAlignment = HorizontalAlignment.Left;
        Root.Children.Add(row);
        Root.Children.Add(_note);
        Root.Children.Add(_put);
        Root.Children.Add(_status);
    }

    public async Task LoadAsync(string? deck)
    {
        _decks.Items.Clear();
        _layouts.Items.Clear();
        if (_state.Api is null) return;
        try
        {
            foreach (var d in (await _state.Api.GetAsync("decks"))?["decks"]?.AsArray() ?? [])
            {
                var n = d!["name"]!.GetValue<string>();
                _decks.Items.Add(new ComboBoxItem { Tag = n, Content = _state.Snapshot.Label(n) });
            }
            foreach (var l in (await _state.Api.GetAsync("layouts"))?["layouts"]?.AsArray() ?? [])
                _layouts.Items.Add(new ComboBoxItem { Tag = l!["id"]!.GetValue<string>(), Content = l["title"]?.ToString() ?? l["id"]!.ToString() });
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say("bad", e.Message); }
        Select(_decks, deck);
        Select(_layouts, "example");
        _put.IsEnabled = _decks.Items.Count > 0 && _layouts.Items.Count > 0;
        if (_decks.Items.Count == 0) Say("warn", Strings.Tr("ob_lay_no_deck"));
        UpdateNote();
    }

    private static void Select(ComboBox box, string? tag)
    {
        var item = box.Items.OfType<ComboBoxItem>().FirstOrDefault(i => (string)i.Tag == tag);
        box.SelectedItem = item ?? box.Items.FirstOrDefault();
    }

    private void UpdateNote()
    {
        var example = _layouts.SelectedItem is ComboBoxItem { Tag: "example" };
        _note.Text = example ? Strings.Tr("ob_lay_example_note") : "";
        _note.Visibility = example ? Visibility.Visible : Visibility.Collapsed;
    }

    private void Say(string severity, string text)
    {
        _status.Children.Clear();
        if (text.Length > 0) _status.Children.Add(Ui.Status(severity, text));
    }

    private async Task PutAsync()
    {
        if (_state.Api is null || _decks.SelectedItem is not ComboBoxItem { Tag: string deck }
            || _layouts.SelectedItem is not ComboBoxItem { Tag: string lid, Content: var title }) return;
        var lname = title?.ToString() ?? lid;
        var dname = _state.Snapshot.Label(deck);
        _put.IsEnabled = false;
        _status.Children.Clear();
        var ring = new ProgressRing { IsActive = true, Width = 16, Height = 16 };
        _status.Children.Add(Ui.Row(8, ring, Ui.Text(Strings.Tr("ob_lay_putting", ("layout", lname), ("deck", dname)))));
        try
        {
            var job = await _state.Api.PostAsync("deploy", new { layout = lid, deck });
            var jid = job!["id"]!.GetValue<string>();
            string? st = "running";
            for (var i = 0; i < 120 && st == "running"; i++)
            {
                await Task.Delay(500);
                st = (await _state.Api.GetAsync($"jobs/{jid}"))?["state"]?.GetValue<string>();
            }
            if (st == "done")
            {
                Say("ok", Strings.Tr("ob_lay_ok", ("deck", dname), ("layout", lname)));
                Deployed?.Invoke(deck, lid);
            }
            else Say("bad", Strings.Tr("ob_lay_failed", ("layout", lname), ("deck", dname)));
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { Say("bad", e.Message); }
        _put.IsEnabled = true;
    }
}

/// <summary>Overview's "Add a deck": <see cref="AddDeckFlow"/>, then <see cref="LayoutOffer"/>,
/// in a dialog.</summary>
public static class AddDeckDialog
{
    public static async Task ShowAsync(XamlRoot root, AppState state)
    {
        var flow = new AddDeckFlow(state);
        var body = new StackPanel { Spacing = 12, MinWidth = 560 };
        body.Children.Add(flow.Root);
        var scroll = new ScrollViewer { Content = body, MaxHeight = 560 };
        var dlg = new ContentDialog
        {
            XamlRoot = root,
            Title = Strings.Tr("ob_add_title"),
            Content = scroll,
            CloseButtonText = Strings.Tr("app_close"),
        };
        dlg.Resources["ContentDialogMaxWidth"] = 760.0;
        flow.ShowPrep = () => { dlg.Hide(); App.Current.ShowWindow("setup:device"); };
        flow.Added += async deck =>
        {
            var offer = new LayoutOffer(state);
            body.Children.Add(new Border { Height = 1, Background = Ui.Res("DividerStrokeColorDefaultBrush"), Margin = new Thickness(0, 4, 0, 4) });
            body.Children.Add(Ui.Text(Strings.Tr("ob_lay_title"), "SubtitleTextBlockStyle"));
            body.Children.Add(offer.Root);
            await offer.LoadAsync(deck);
        };
        flow.Start();
        try { await dlg.ShowAsync(); }
        finally { flow.Stop(); }
    }
}
