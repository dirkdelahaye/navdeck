using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// "Remove the old app and install": shown when installing the deck app failed because the app
/// on the device has another signing key (<see cref="Onboarding.NeedsAppReplace"/>). The
/// confirmation is a flyout, not a dialog: Add a deck and Reinstall already sit in a
/// ContentDialog, and WinUI shows one at a time. Confirming runs <c>POST deck/install</c> with
/// <c>replace: true</c> (the host uninstalls com.navdeck, installs, and switches a full setup's
/// start with the device on again).
/// </summary>
public static class ReplaceAppButton
{
    public static Button Create(Func<string> deckLabel, Func<Task> replace)
    {
        var text = Ui.Text("");
        text.MaxWidth = 380;
        var go = new Button { Content = Strings.Tr("ob_replace_confirm"), Style = Ui.St("AccentButtonStyle") };
        var cancel = new Button { Content = Strings.Tr("app_cancel") };
        var buttons = Ui.Row(8, go, cancel);
        buttons.HorizontalAlignment = HorizontalAlignment.Right;
        var body = new StackPanel { Spacing = 12 };
        body.Children.Add(text);
        body.Children.Add(buttons);
        var flyout = new Flyout { Content = body, Placement = FlyoutPlacementMode.Bottom };
        flyout.Opening += (_, _) => text.Text = Strings.Tr("ob_replace_q", ("deck", deckLabel()));
        var button = new Button { Content = Strings.Tr("ob_replace_go"), Flyout = flyout, Visibility = Visibility.Collapsed };
        cancel.Click += (_, _) => flyout.Hide();
        go.Click += async (_, _) =>
        {
            flyout.Hide();
            button.Visibility = Visibility.Collapsed;
            Log.Info($"deck app replace on {deckLabel()} (another signing key)");
            await replace();
        };
        return button;
    }
}
