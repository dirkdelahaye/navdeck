using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// J31: the one question a rooted deck gets ("This device allows a full setup. Let NavDeck
/// set it up?") with what that does, and the job that does it (<c>POST decks/&lt;name&gt;/setup</c>).
/// Shared by Add a deck (after the install) and the deck card's ⋯ menu ("Set up fully…").
/// "Restore the original setup" is <see cref="FullSetupDialog.RestoreAsync"/>.
/// The steps come from the host (the device profile), already in words.
/// </summary>
public sealed class FullSetupPanel
{
    private readonly AppState _state;
    private readonly string _deck;
    private readonly string _mode;
    private readonly StackPanel _ask = new() { Spacing = 8 };
    private readonly Button _yes = new() { Style = Ui.St("AccentButtonStyle") };
    private readonly Button _no = new();
    private readonly ProgressRing _ring = new() { Width = 16, Height = 16, IsActive = false };
    private readonly TextBlock _status = new() { TextWrapping = TextWrapping.Wrap };
    private readonly StackPanel _statusRow = new() { Orientation = Orientation.Horizontal, Spacing = 8, Visibility = Visibility.Collapsed };
    private readonly ListView _log = new() { SelectionMode = ListViewSelectionMode.None, MaxHeight = 180 };
    private readonly Expander _details = new() { HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch, Visibility = Visibility.Collapsed };

    public StackPanel Root { get; } = new() { Spacing = 10 };

    /// <summary>Answered: true = done, false = "Not now" (or failed and left).</summary>
    public event Action<bool>? Finished;

    /// <param name="steps">The host's <c>steps</c> (id, label).</param>
    /// <param name="mode"><c>full</c> asks "Set it up?"; <c>simple</c> runs a restore at once.</param>
    public FullSetupPanel(AppState state, string deck, JsonArray steps, string mode = "full", bool askNotNow = true)
    {
        _state = state;
        _deck = deck;
        _mode = mode;
        if (mode == "full")
        {
            _ask.Children.Add(Ui.Text(Strings.Tr("app_fs_q"), bold: true));
            _ask.Children.Add(Ui.Text(Strings.Tr("app_fs_does"), secondary: true));
            _ask.Children.Add(StepList(steps));
            _ask.Children.Add(Ui.Text(Strings.Tr("app_fs_undo"), "CaptionTextBlockStyle", secondary: true));
            _yes.Content = Strings.Tr("app_fs_yes");
            _no.Content = Strings.Tr("app_fs_no");
            _yes.Click += async (_, _) => await RunAsync();
            _no.Click += (_, _) => { _ask.Visibility = Visibility.Collapsed; Finished?.Invoke(false); };
            var buttons = askNotNow ? Ui.Row(8, _yes, _no) : Ui.Row(8, _yes);
            _ask.Children.Add(buttons);
            Root.Children.Add(_ask);
        }
        _statusRow.Children.Add(_ring);
        _statusRow.Children.Add(_status);
        Root.Children.Add(_statusRow);
        _details.Header = Strings.Tr("ob_add_details");
        _details.Content = _log;
        Root.Children.Add(_details);
    }

    /// <summary>A bulleted list of the steps' labels.</summary>
    public static StackPanel StepList(JsonArray steps)
    {
        var list = new StackPanel { Spacing = 4, Margin = new Thickness(4, 0, 0, 0) };
        foreach (var s in steps)
        {
            var label = s?["label"]?.GetValue<string>();
            if (string.IsNullOrEmpty(label)) continue;
            var dot = Ui.Text("•");
            var t = Ui.Text(label);
            var g = new Grid { ColumnSpacing = 8 };
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
            g.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
            g.Children.Add(dot);
            Grid.SetColumn(t, 1);
            g.Children.Add(t);
            list.Children.Add(g);
        }
        return list;
    }

    /// <summary>Runs the setup (or the restore) as a host job and shows how it went.</summary>
    public async Task<bool> RunAsync()
    {
        if (_state.Api is null) return false;
        var name = _state.Snapshot.Label(_deck);
        var full = _mode == "full";
        _yes.IsEnabled = _no.IsEnabled = false;
        _statusRow.Visibility = Visibility.Visible;
        _ring.IsActive = true;
        _ring.Visibility = Visibility.Visible;
        _status.Foreground = Ui.Res("TextFillColorPrimaryBrush");
        _status.Text = Strings.Tr(full ? "app_fs_running" : "app_fs_restoring", ("deck", name));
        _log.Items.Clear();
        _details.Visibility = Visibility.Visible;
        string? state = null;
        try
        {
            var job = await _state.Api.PostAsync($"decks/{Uri.EscapeDataString(_deck)}/setup", new { mode = _mode });
            var id = job!["id"]!.GetValue<string>();
            var shown = 0;
            while (true)
            {
                job = await _state.Api.GetAsync($"jobs/{id}");
                var all = job?["lines"]?.AsArray().Select(l => l?.GetValue<string>() ?? "").ToList() ?? [];
                for (; shown < all.Count; shown++)
                    _log.Items.Add(new TextBlock { Text = all[shown], FontFamily = new FontFamily("Cascadia Mono, Consolas"), FontSize = 12, TextWrapping = TextWrapping.Wrap });
                state = job?["state"]?.GetValue<string>();
                if (state is not null and not "running") break;
                await Task.Delay(700);
            }
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            // the host's own words (not connected, not possible): already plain
            _log.Items.Add(new TextBlock { Text = e.Message, TextWrapping = TextWrapping.Wrap });
            state = "refused";
            _status.Text = e.Message;
        }
        _ring.IsActive = false;
        _ring.Visibility = Visibility.Collapsed;
        var ok = state == "done";
        if (state != "refused")
            _status.Text = ok
                ? Strings.Tr(full ? "app_fs_done" : "app_fs_restored", ("deck", name))
                : Strings.Tr(full ? "app_fs_failed" : "app_fs_restore_failed");
        _status.Foreground = Ui.Res(ok ? "TdOk" : "TdBad");
        _details.IsExpanded = false;
        if (ok)
        {
            _ask.Visibility = Visibility.Collapsed;
            await _state.RefreshAsync();
            Finished?.Invoke(true);
        }
        else
        {
            _yes.IsEnabled = _no.IsEnabled = true;
            _yes.Content = Strings.Tr("app_fs_retry");
        }
        Log.Info($"deck {_deck} setup {_mode}: {state}");
        return ok;
    }

    /// <summary><c>GET decks/&lt;name&gt;/setup</c>, or null when the host can't say.</summary>
    public static async Task<JsonNode?> InfoAsync(AppState state, string deck)
    {
        if (state.Api is null) return null;
        try { return await state.Api.GetAsync($"decks/{Uri.EscapeDataString(deck)}/setup"); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { return null; }
    }
}

/// <summary>The ⋯ menu's "Set up fully…" and "Restore the original setup".</summary>
public static class FullSetupDialog
{
    public static async Task ShowAsync(XamlRoot root, AppState state, string deck)
    {
        var info = await FullSetupPanel.InfoAsync(state, deck);
        var dlg = new ContentDialog { XamlRoot = root, Title = Strings.Tr("app_fs_title"), CloseButtonText = Strings.Tr("app_close") };
        if (info?["available"]?.GetValue<bool>() != true)
        {
            dlg.Content = Ui.Text(Strings.Tr(info?["connected"]?.GetValue<bool>() == false ? "fs_err_not_connected" : "fs_err_not_possible"));
            await dlg.ShowAsync();
            return;
        }
        var panel = new FullSetupPanel(state, deck, info["steps"]!.AsArray(), "full", askNotNow: false);
        dlg.Content = new ScrollViewer { Content = new StackPanel { MinWidth = 480, Children = { panel.Root } }, MaxHeight = 520 };
        await dlg.ShowAsync();
    }

    public static async Task RestoreAsync(XamlRoot root, AppState state, string deck)
    {
        var name = state.Snapshot.Label(deck);
        var info = await FullSetupPanel.InfoAsync(state, deck);
        var body = new StackPanel { Spacing = 8, MinWidth = 480 };
        body.Children.Add(Ui.Text(Strings.Tr("app_fs_restore_q", ("deck", name)), bold: true));
        if (info?["steps"] is JsonArray steps && steps.Count > 0) body.Children.Add(FullSetupPanel.StepList(steps));
        body.Children.Add(Ui.Text(Strings.Tr("app_fs_restore_keep"), secondary: true));
        var ask = new ContentDialog
        {
            XamlRoot = root, Title = Strings.Tr("app_fs_restore"), Content = body,
            PrimaryButtonText = Strings.Tr("app_fs_restore_go"), CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Close,
        };
        if (await ask.ShowAsync() != ContentDialogResult.Primary) return;
        var panel = new FullSetupPanel(state, deck, [], "simple");
        var run = new ContentDialog
        {
            XamlRoot = root, Title = Strings.Tr("app_fs_restore"),
            Content = new StackPanel { MinWidth = 480, Children = { panel.Root } },
            CloseButtonText = Strings.Tr("app_close"),
        };
        _ = run.ShowAsync();
        await panel.RunAsync();
    }
}
