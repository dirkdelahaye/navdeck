using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// "Install deck app update" (inventory 9: install-apk had no UI). Asks first (it rebuilds and
/// restarts the deck app and holds the device lock), then runs <c>POST /v1/deck/install</c> and
/// shows the job's log live. Closing the dialog doesn't stop the job; History records it.
/// </summary>
public static class InstallDialog
{
    public static async Task ShowAsync(XamlRoot root, AppState state, string deck)
    {
        var prebuilt = new CheckBox { Content = Strings.Tr("app_install_prebuilt") };
        var ask = new StackPanel { Spacing = 12 };
        // an installed NavDeck has no checkout to build from: it installs its bundled APK
        // (docs/install.md); the host never builds there, whatever we ask
        System.Text.Json.Nodes.JsonNode? paths = null;
        try { if (state.Api is not null) paths = await state.Api.GetAsync("paths"); }
        catch (Exception e) when (e is HostApiException or HttpRequestException) { }
        if (paths?["checkout"]?.GetValue<bool>() == false)
        {
            var b = paths["bundled_apk"]?["commit"]?.GetValue<string>() ?? "?";
            ask.Children.Add(new TextBlock { Text = Strings.Tr("app_install_q_bundled", ("deck", deck), ("build", b)), TextWrapping = TextWrapping.Wrap });
            prebuilt.IsChecked = true;
        }
        else
        {
            ask.Children.Add(new TextBlock { Text = Strings.Tr("app_install_q", ("deck", deck)), TextWrapping = TextWrapping.Wrap });
            ask.Children.Add(prebuilt);
        }
        var q = new ContentDialog
        {
            XamlRoot = root,
            Title = Strings.Tr("app_install_q_title"),
            Content = ask,
            PrimaryButtonText = Strings.Tr("app_install_go"),
            CloseButtonText = Strings.Tr("app_cancel"),
            DefaultButton = ContentDialogButton.Close,
        };
        if (await q.ShowAsync() != ContentDialogResult.Primary || state.Api is null) return;
        Log.Info($"deck app install on {deck} (build: {prebuilt.IsChecked != true})");

        var lines = new ListView { SelectionMode = ListViewSelectionMode.None, Height = 260 };
        var status = new TextBlock { Text = Strings.Tr("app_install_running", ("deck", deck)), TextWrapping = TextWrapping.Wrap };
        var ring = new ProgressRing { IsActive = true, Width = 20, Height = 20 };
        var head = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        head.Children.Add(ring);
        head.Children.Add(status);
        var body = new StackPanel { Spacing = 10, MinWidth = 520 };
        body.Children.Add(head);
        body.Children.Add(lines);
        var run = new ContentDialog
        {
            XamlRoot = root,
            Title = Strings.Tr("app_install"),
            Content = body,
            CloseButtonText = Strings.Tr("app_close"),
        };
        var replace = ReplaceAppButton.Create(() => state.Snapshot.Label(deck),
            () => RunAsync(state, deck, build: false, replace: true, ring, status, lines, null));
        body.Children.Add(replace);
        _ = run.ShowAsync();
        await RunAsync(state, deck, build: prebuilt.IsChecked != true, replace: false, ring, status, lines, replace);
    }

    /// <summary>One install job, its log shown live. When it failed because the app on the
    /// device has another signing key, <paramref name="offer"/> (Remove the old app and
    /// install) shows; the replace run itself never offers it again.</summary>
    private static async Task RunAsync(AppState state, string deck, bool build, bool replace,
                                       ProgressRing ring, TextBlock status, ListView lines, Button? offer)
    {
        if (state.Api is null) return;
        ring.IsActive = true;
        status.Text = Strings.Tr("app_install_running", ("deck", deck));
        status.ClearValue(TextBlock.ForegroundProperty);
        lines.Items.Clear();
        try
        {
            var job = await state.Api.PostAsync("deck/install", new { deck, build, replace });
            var id = job!["id"]!.GetValue<string>();
            var all = new List<string>();
            var shown = 0;
            while (true)
            {
                job = await state.Api.GetAsync($"jobs/{id}");
                all = job?["lines"]?.AsArray().Select(l => l?.GetValue<string>() ?? "").ToList() ?? [];
                for (; shown < all.Count; shown++)
                {
                    var t = new TextBlock { Text = all[shown], FontFamily = new FontFamily("Cascadia Mono, Consolas"), FontSize = 12, TextWrapping = TextWrapping.Wrap };
                    lines.Items.Add(t);
                    lines.ScrollIntoView(t);
                }
                var st = job?["state"]?.GetValue<string>();
                if (st is not null and not "running")
                {
                    ring.IsActive = false;
                    var ok = st == "done";
                    var severity = ok ? "TdOk" : "TdBad";
                    status.Text = ok ? Strings.Tr("app_install_ok", ("deck", deck)) : Strings.Tr("app_install_failed");
                    if (ok && Onboarding.SetupAgain(all))
                    {
                        status.Text += " " + Strings.Tr("ob_replace_setup_again", ("deck", state.Snapshot.Label(deck)));
                        severity = "TdWarn";
                    }
                    if (!ok && Onboarding.NeedsAppReplace(all))
                    {
                        status.Text = Strings.Tr("ob_add_fail_signature");
                        if (offer is not null) offer.Visibility = Visibility.Visible;
                    }
                    status.Foreground = (Brush)Application.Current.Resources[severity];
                    break;
                }
                await Task.Delay(1000);
            }
        }
        catch (Exception e) when (e is HostApiException or HttpRequestException)
        {
            ring.IsActive = false;
            status.Text = e.Message;
            status.Foreground = (Brush)Application.Current.Resources["TdBad"];
        }
    }
}
