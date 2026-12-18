using System.Text.Json;
using System.Text.Json.Serialization;

namespace NavDeck.Core;

/// <summary>
/// The Windows app's own preferences, in %APPDATA%\NavDeck\winui.json, next to (not in) the
/// shared settings.json that the bridge reads: these mean nothing to the bridge or the deck.
/// </summary>
public sealed class AppPrefs
{
    public const string ThemeSystem = "system", ThemeLight = "light", ThemeDark = "dark";
    public const string CloseToTray = "tray", CloseQuits = "quit";

    [JsonPropertyName("theme")] public string Theme { get; set; } = ThemeSystem;

    /// <summary>What closing the main window does. Default: keep running in the tray (the
    /// app supervises the bridge; quitting stops the deck).</summary>
    [JsonPropertyName("close")] public string Close { get; set; } = CloseToTray;

    /// <summary>Switch the deck off when Windows ends the session (shut down, restart, sign
    /// out); also shows "Turn deck off" in the tray and on the Overview. OFF by default: on the
    /// GO 5000 `reboot -p` restarts the deck instead of switching it off; the orderly-shutdown route is untested
    /// (live test 2026-11-30), so it stays opt-in until a real power-off works.</summary>
    [JsonPropertyName("deck_off_at_shutdown")] public bool DeckOffAtShutdown { get; set; }

    /// <summary>The setup wizard was finished once (J5): it no longer opens by itself, only
    /// from the tray, Settings or the navigation.</summary>
    [JsonPropertyName("setup_done")] public bool SetupDone { get; set; }

    /// <summary>J15: look for a newer NavDeck on GitHub Releases at start and once a day. ON by
    /// default, like other desktop apps (a file from before J15 has no key: on).</summary>
    [JsonPropertyName("update_check")] public bool UpdateCheck { get; set; } = true;

    /// <summary>The newest version a notification was shown for, so a daily check tells about
    /// one release once (the Overview keeps showing it).</summary>
    [JsonPropertyName("update_notified")] public string? UpdateNotified { get; set; }

    public static string DefaultPath => Path.Combine(AppDirs.Config, "winui.json");

    public AppPrefs Validated()
    {
        if (Theme is not (ThemeSystem or ThemeLight or ThemeDark)) Theme = ThemeSystem;
        if (Close is not (CloseToTray or CloseQuits)) Close = CloseToTray;
        return this;
    }

    /// <summary>Never throws: a missing or broken file gives the defaults.</summary>
    public static AppPrefs Load(string? path = null)
    {
        try
        {
            var p = JsonSerializer.Deserialize<AppPrefs>(File.ReadAllText(path ?? DefaultPath));
            return (p ?? new AppPrefs()).Validated();
        }
        catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException)
        {
            return new AppPrefs();
        }
    }

    public void Save(string? path = null)
    {
        path ??= DefaultPath;
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var tmp = path + ".tmp";
        File.WriteAllText(tmp, JsonSerializer.Serialize(Validated(), new JsonSerializerOptions { WriteIndented = true }));
        File.Move(tmp, path, overwrite: true);
    }
}
