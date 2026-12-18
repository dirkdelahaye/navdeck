using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// J11 "New layout from Home Assistant": pick rooms (HA areas), tick the proposed keys and
/// tiles while the deck preview follows, name it, create it (and, if asked, show it on the
/// selected deck). The proposal is the host's (<c>POST layouts/starter</c>: layout_ai.starter,
/// sized to the deck's grid); the picture is deckrender.py's (<c>POST render</c>).
/// </summary>
public static class StarterDialog
{
    /// <summary>Returns the new layout's id, or null when nothing was made.</summary>
    public static async Task<string?> ShowAsync(XamlRoot root, HostApi api, string deck, string deckLabel)
    {
        JsonNode? areas;
        try { areas = await api.GetAsync("ha/areas"); }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            await Tell(root, e.Message);
            return null;
        }
        var list = areas?["areas"]?.AsArray() ?? [];
        if (list.Count == 0)
        {
            await Tell(root, Strings.Tr("app_st_no_areas"));
            return null;
        }

        // -- step 1: rooms
        var roomBoxes = new List<CheckBox>();
        var rooms = new StackPanel { Spacing = 2 };
        foreach (var a in list)
        {
            if (a is null) continue;
            var cb = new CheckBox { Content = a["name"]?.GetValue<string>(), Tag = a["id"]?.GetValue<string>() };
            if ((a["count"]?.GetValue<int>() ?? 0) == 0) cb.Opacity = 0.6;
            roomBoxes.Add(cb);
            rooms.Children.Add(cb);
        }
        var step1 = new StackPanel { Spacing = 10, MinWidth = 420 };
        step1.Children.Add(new TextBlock { Text = Strings.Tr("app_st_areas"), TextWrapping = TextWrapping.Wrap });
        step1.Children.Add(new ScrollViewer { Content = rooms, MaxHeight = 360 });
        var step1Status = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["TdBad"] };
        step1.Children.Add(step1Status);

        // -- step 2: keys, preview, name
        var pickHead = new TextBlock { TextWrapping = TextWrapping.Wrap };
        var picks = new StackPanel { Spacing = 2 };
        var more = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = (Microsoft.UI.Xaml.Media.Brush)Application.Current.Resources["TdWarn"] };
        var preview = new Image { Width = 360, Height = 204, Stretch = Microsoft.UI.Xaml.Media.Stretch.Uniform };
        var name = new TextBox { Header = Strings.Tr("app_st_name"), Width = 360 };
        var deploy = new CheckBox { Content = Strings.Tr("app_st_deploy", ("deck", deckLabel)), IsChecked = true };
        var left = new StackPanel { Spacing = 8, Width = 300 };
        left.Children.Add(pickHead);
        left.Children.Add(new ScrollViewer { Content = picks, MaxHeight = 300 });
        left.Children.Add(more);
        var right = new StackPanel { Spacing = 10 };
        right.Children.Add(new Border { Child = preview, Background = new Microsoft.UI.Xaml.Media.SolidColorBrush(Microsoft.UI.Colors.Black), CornerRadius = new CornerRadius(6), HorizontalAlignment = HorizontalAlignment.Left });
        right.Children.Add(name);
        if (deck.Length > 0) right.Children.Add(deploy);
        var step2 = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 20 };
        step2.Children.Add(left);
        step2.Children.Add(right);

        var dlg = new ContentDialog
        {
            XamlRoot = root, Title = Strings.Tr("app_st_title"), Content = step1,
            PrimaryButtonText = Strings.Tr("app_st_next"), CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Primary,
        };
        // a two-column dialog: let it be wider than the default 548 px
        dlg.Resources["ContentDialogMaxWidth"] = 820.0;

        List<string> chosenAreas = [];
        JsonNode? starter = null;
        var busy = false;
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(300) };
        string? made = null;

        async Task Propose(bool withPick)
        {
            var pick = withPick
                ? picks.Children.OfType<CheckBox>().Where(c => c.IsChecked == true).Select(c => (string)c.Tag).ToList()
                : null;
            var title = name.Text.Trim();
            try
            {
                starter = await api.PostAsync("layouts/starter", new
                {
                    areas = chosenAreas, deck, pick, title = withPick && title.Length > 0 ? title : null,
                });
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException)
            {
                more.Text = e.Message;
                return;
            }
            if (starter is null) return;
            busy = true;
            var rows = starter["rows"]!.GetValue<int>();
            var cols = starter["cols"]!.GetValue<int>();
            pickHead.Text = Strings.Tr("app_st_pick", ("rows", rows), ("cols", cols));
            var cands = starter["candidates"]?.AsArray() ?? [];
            if (!withPick)
            {
                picks.Children.Clear();
                foreach (var c in cands)
                {
                    if (c is null) continue;
                    var kind = Strings.Tr("app_st_kind_" + c["kind"]!.GetValue<string>());
                    var cb = new CheckBox
                    {
                        Tag = c["id"]!.GetValue<string>(),
                        Content = new TextBlock
                        {
                            Text = $"{c["label"]}  ·  {kind}\n{c["name"]}" + (c["area"]?.GetValue<string>() is { Length: > 0 } ar ? $" ({ar})" : ""),
                            TextWrapping = TextWrapping.Wrap,
                        },
                    };
                    cb.Checked += (_, _) => { if (!busy) { timer.Stop(); timer.Start(); } };
                    cb.Unchecked += (_, _) => { if (!busy) { timer.Stop(); timer.Start(); } };
                    picks.Children.Add(cb);
                }
                name.Text = starter["title"]?.GetValue<string>() ?? "";
            }
            var byId = cands.Where(c => c is not null).ToDictionary(c => c!["id"]!.GetValue<string>(), c => c!["checked"]?.GetValue<bool>() == true);
            foreach (var cb in picks.Children.OfType<CheckBox>())
                cb.IsChecked = byId.GetValueOrDefault((string)cb.Tag);
            // what doesn't fit: the proposal's extras, or what was ticked beyond the grid
            var placed = byId.Values.Count(v => v);
            var over = withPick ? pick!.Count(byId.ContainsKey) - placed : byId.Count - placed;
            more.Text = over > 0 ? Strings.Tr("app_st_more", ("n", over)) : "";
            busy = false;
            dlg.IsPrimaryButtonEnabled = byId.Values.Any(v => v);
            await Preview();
        }

        async Task Preview()
        {
            if (starter is null) return;
            try
            {
                var check = await api.PostAsync("layouts/check", new { id = starter["id"]!.GetValue<string>(), raw = starter["raw"], deck, lang = Strings.Language });
                var spec = check?["loose_spec"];
                if (spec is null) return;
                var png = await api.PostBytesAsync("render", new { spec, light = "green", deck, zoom = 1 });
                var bmp = new BitmapImage();
                using var ms = new MemoryStream(png);
                await bmp.SetSourceAsync(ms.AsRandomAccessStream());
                preview.Source = bmp;
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException) { more.Text = e.Message; }
        }

        timer.Tick += async (_, _) => { timer.Stop(); await Propose(withPick: true); };
        name.TextChanged += (_, _) => { if (!busy && ReferenceEquals(dlg.Content, step2)) { timer.Stop(); timer.Start(); } };

        dlg.PrimaryButtonClick += async (_, args) =>
        {
            var d = args.GetDeferral();
            try
            {
                if (ReferenceEquals(dlg.Content, step1))
                {
                    args.Cancel = true;
                    chosenAreas = roomBoxes.Where(c => c.IsChecked == true).Select(c => (string)c.Tag).ToList();
                    if (chosenAreas.Count == 0) return;
                    await Propose(withPick: false);
                    if (starter is null) return;
                    if ((starter["candidates"]?.AsArray().Count ?? 0) == 0)
                    {
                        step1Status.Text = Strings.Tr("app_st_none");
                        return;
                    }
                    dlg.Content = step2;
                    dlg.PrimaryButtonText = Strings.Tr("app_st_create");
                    dlg.SecondaryButtonText = Strings.Tr("app_st_back");
                    return;
                }
                // create: make sure the newest ticks and name are in, then save as a new layout
                timer.Stop();
                await Propose(withPick: true);
                if (starter is null) { args.Cancel = true; return; }
                var id = starter["id"]!.GetValue<string>();
                await api.PostAsync("layouts/save", new { id, raw = starter["raw"], @new = true });
                if (deck.Length > 0 && deploy.IsChecked == true)
                    await api.PostAsync("deploy", new { layout = id, deck });
                made = id;
            }
            catch (Exception e) when (e is HostApiException or HttpRequestException)
            {
                args.Cancel = true;
                more.Text = e.Message;
            }
            finally { d.Complete(); }
        };
        dlg.SecondaryButtonClick += (_, args) =>
        {
            args.Cancel = true;
            dlg.Content = step1;
            dlg.PrimaryButtonText = Strings.Tr("app_st_next");
            dlg.SecondaryButtonText = "";
            dlg.IsPrimaryButtonEnabled = true;
        };
        await dlg.ShowAsync();
        timer.Stop();
        return made;
    }

    private static async Task Tell(XamlRoot root, string text)
    {
        var dlg = new ContentDialog
        {
            XamlRoot = root, Title = Strings.Tr("app_st_title"),
            Content = new TextBlock { Text = text, TextWrapping = TextWrapping.Wrap },
            CloseButtonText = Strings.Tr("app_cancel"),
        };
        await dlg.ShowAsync();
    }
}
