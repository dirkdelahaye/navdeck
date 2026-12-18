using System.Text.Json.Nodes;
using Microsoft.UI.Dispatching;
using Microsoft.Windows.AppNotifications;
using Microsoft.Windows.AppNotifications.Builder;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// Toasts with action buttons (Notifications board). The host decides WHEN (debounce, quiet
/// period, once per episode, notification mode); this only shows them and routes the button:
/// <c>show_deck</c> → Overview, <c>replace_token</c> → Settings, <c>open_log</c> → the log,
/// <c>retry_update</c> → retry a deck's self-update that kept failing (J16; the toast carries
/// the deck), <c>install_update</c> → Overview (older hosts), <c>app_update</c> → NavDeck's own
/// update (J15: the Overview, and the update starts).
/// </summary>
public sealed class Toasts : IDisposable
{
    private readonly DispatcherQueue _ui;
    private readonly bool _registered;

    private readonly AppState _state;

    public Toasts(AppState state, DispatcherQueue ui)
    {
        _ui = ui;
        _state = state;
        try
        {
            AppNotificationManager.Default.NotificationInvoked += OnInvoked;
            AppNotificationManager.Default.Register();
            _registered = true;
        }
        catch (Exception e)
        {
            Log.Error("toasts unavailable", e);
        }
        state.HostEvent += e =>
        {
            if (e["kind"]?.GetValue<string>() == "toast") Show(e);
        };
    }

    public static string ButtonKey(string action) => action switch
    {
        "show_deck" => "app_toast_show_deck",
        "install_update" => "app_toast_install",
        "retry_update" => "app_toast_retry",
        "replace_token" => "app_toast_replace_token",
        "app_update" => "upd_update",
        _ => "app_toast_open_log",
    };

    /// <summary>A toast from the app itself (Settings › Test notification).</summary>
    public void ShowLocal(string title, string body) =>
        Show(new JsonObject { ["title"] = title, ["body"] = body, ["action"] = "show_deck" });

    /// <summary>J15: a newer NavDeck, with "Update".</summary>
    public void ShowUpdate(string title, string body) =>
        Show(new JsonObject { ["title"] = title, ["body"] = body, ["action"] = "app_update" });

    private void Show(JsonObject e)
    {
        if (!_registered) return;
        var action = e["action"]?.GetValue<string>() ?? "show_deck";
        var deck = e["deck"]?.GetValue<string>() ?? "";
        var b = new AppNotificationBuilder()
            .AddText(e["title"]?.GetValue<string>() ?? "NavDeck")
            .AddText(e["body"]?.GetValue<string>() ?? "")
            .AddArgument("action", action)
            .AddArgument("deck", deck)
            .AddButton(new AppNotificationButton(Strings.Tr(ButtonKey(action))).AddArgument("action", action).AddArgument("deck", deck))
            .AddButton(new AppNotificationButton(Strings.Tr("app_toast_dismiss")).AddArgument("action", "dismiss"));
        try
        {
            AppNotificationManager.Default.Show(b.BuildNotification());
        }
        catch (Exception ex)
        {
            Log.Error("toast failed", ex);
        }
    }

    private void OnInvoked(AppNotificationManager sender, AppNotificationActivatedEventArgs args)
    {
        args.Arguments.TryGetValue("action", out var action);
        args.Arguments.TryGetValue("deck", out var deck);
        _ui.TryEnqueue(() =>
        {
            switch (action)
            {
                case "dismiss":
                    return;
                case "retry_update" when !string.IsNullOrEmpty(deck):
                    Log.Info($"update retry for {deck} (notification)");
                    _ = _state.TryAsync(a => a.PostAsync("deck/update/retry", new { deck }));
                    App.Current.ShowWindow("overview");
                    return;
                case "replace_token":
                    App.Current.ShowWindow("settings");
                    return;
                case "app_update":
                    App.Current.ShowWindow("overview");
                    _ = App.Current.Updates?.UpdateAsync();
                    return;
                case "open_log":
                    App.Current.ShowWindow("activity");
                    return;
                default:
                    App.Current.ShowWindow("overview");
                    return;
            }
        });
    }

    public void Dispose()
    {
        if (_registered)
        {
            try { AppNotificationManager.Default.Unregister(); } catch (Exception) { }
        }
    }
}
