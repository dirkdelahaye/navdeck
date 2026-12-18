using System.Text.Json.Nodes;

namespace NavDeck.Core;

public enum Severity { Success, Caution, Critical }

/// <summary>One deck's live state, from <c>GET status</c> <c>decks[]</c>. <see cref="Name"/>
/// is the config id (layouts, logs, the bridge use it); <see cref="Label"/> what the user
/// calls it (settings.json <c>deck_names</c>), shown everywhere the app names a deck.</summary>
public sealed record DeckView(string Name, bool Link, string? Layout, string? Rev,
                              int? Volume, int? ScreenLevel, int? Bright,
                              bool? OnBattery, int? BatteryLevel, string? Error,
                              bool Booting = false, string? Ha = null, string? Label = null,
                              bool Disabled = false, string? Version = null,
                              string UpdateState = "off", bool AppHint = false, bool Asleep = false,
                              string Setup = "simple", bool? FullSetup = null)
{
    /// <summary>J31: a deck in full setup (rooted, the user said yes).</summary>
    public bool IsFull => Setup == "full";

    /// <summary>J31: "Set up fully…" in the ⋯ menu: a simple deck that allows it.</summary>
    public bool CanSetUpFully => !IsFull && FullSetup == true && !Disabled;

    /// <summary>The version row under the deck's details (J16): "1.2.0", plus what its
    /// self-update is doing ("updating…", "update failed", waiting for a quiet moment), or,
    /// in a dev checkout, the quiet hint that it doesn't run main's version.</summary>
    public string VersionText
    {
        get
        {
            var v = Version is { Length: > 0 } x ? x : "—";
            var note = UpdateState switch
            {
                "updating" => Strings.Tr("app_version_updating"),
                "failed" => Strings.Tr("app_version_failed"),
                "pending" => Strings.Tr("app_version_pending"),
                _ => AppHint ? Strings.Tr("app_version_hint") : null,
            };
            return note is null ? v : $"{v} · {note}";
        }
    }

    /// <summary>The self-update stopped after repeated failures: offer "Retry update".</summary>
    public bool CanRetryUpdate => UpdateState == "failed" && !Disabled;

    /// <summary>The name to show: the label, else the id, else "Deck" (single-deck config).</summary>
    public string DisplayName => Label is { Length: > 0 } l ? l : Name.Length > 0 ? Name : "Deck";

    /// <summary>This deck's own health, never the global status: another deck being
    /// unplugged does not make this one "attention".</summary>
    public DeckHealth Health => Disabled ? DeckHealth.Disabled
        : Link ? (Ha == "ok" && Error is null ? DeckHealth.Ok : DeckHealth.Attention)
        : Booting ? DeckHealth.Booting : Asleep ? DeckHealth.Asleep : DeckHealth.Offline;
}

/// <summary>One deck's pill: ✓ all good, ▲ a real problem on this deck (Home Assistant,
/// layout error), starting up, simply not connected, asleep (J28: dropped off on battery right
/// after a link, so its standby turned USB off), or switched off in the app
/// (<c>enabled = false</c>: the bridge doesn't try to reach it).</summary>
public enum DeckHealth { Ok, Attention, Booting, Offline, Disabled, Asleep }

/// <summary>
/// A typed view of <c>GET status</c> (the host's debounced state, same rules as the tray dot).
/// Foundations board: one mapping everywhere — lamp ↔ severity ↔ shape + text.
/// </summary>
public sealed record Snapshot(string State, string Title, string Detail, string Kind,
                              string Language, string BridgeMode, bool BridgeRunning,
                              double? UptimeSeconds, string PowerLine, int? Volume,
                              int? Brightness, string BuildLine, bool BuildDiffers,
                              IReadOnlyList<DeckView> Decks, JsonNode? Raw)
{
    public static readonly Snapshot Starting = new("red", "NavDeck", "", "", Strings.Language,
        "", false, null, "", null, null, "", false, [], null);

    public Severity Severity => State switch
    {
        "green" => Severity.Success,
        "amber" => Severity.Caution,
        _ => Severity.Critical,
    };

    /// <summary>The shape cue next to the colour (never colour alone).</summary>
    public string Glyph => Severity switch
    {
        Severity.Success => "✓",
        Severity.Caution => "▲",
        _ => "●",
    };

    public bool TokenProblem => Kind == "auth";

    /// <summary>A deck's display name by config id (the id itself when unknown).</summary>
    public string Label(string id) => Decks.FirstOrDefault(d => d.Name == id)?.DisplayName ?? id;

    /// <summary>A deck is starting up (adb sees it, no link yet): not a fault.</summary>
    public bool Booting => Kind == "booting" || Decks.Any(d => d.Booting && !d.Link);

    public static Snapshot From(JsonNode? n)
    {
        if (n is null) return Starting;
        static string S(JsonNode? x) => x?.GetValueKind() == System.Text.Json.JsonValueKind.String
            ? x.GetValue<string>() : "";
        static int? I(JsonNode? x) => x?.GetValueKind() == System.Text.Json.JsonValueKind.Number
            ? (int)x.GetValue<double>() : null;
        static bool? B(JsonNode? x) => x?.GetValueKind() switch
        {
            System.Text.Json.JsonValueKind.True => true,
            System.Text.Json.JsonValueKind.False => false,
            _ => null,
        };
        var decks = new List<DeckView>();
        foreach (var d in n["decks"]?.AsArray() ?? [])
        {
            if (d is null) continue;
            decks.Add(new DeckView(S(d["name"]), B(d["link"]) ?? false, S(d["layout"]) is { Length: > 0 } l ? l : null,
                S(d["rev"]) is { Length: > 0 } r ? r : null, I(d["volume"]), I(d["screen"]?["level"]),
                I(d["screen"]?["bright"]), B(d["power"]?["on_battery"]), I(d["power"]?["level"]),
                S(d["error"]) is { Length: > 0 } e ? e : null, B(d["booting"]) ?? false,
                S(d["ha"]) is { Length: > 0 } h ? h : null, S(d["label"]) is { Length: > 0 } lb ? lb : null, B(d["disabled"]) ?? false,
                S(d["version"]) is { Length: > 0 } ver ? ver : null,
                S(d["update"]?["state"]) is { Length: > 0 } us ? us : "off", B(d["app_hint"]) ?? false,
                B(d["asleep"]) ?? false, S(d["setup"]) == "full" ? "full" : "simple", B(d["full_setup"])));
        }
        var up = n["bridge"]?["uptime_s"];
        return new Snapshot(
            S(n["state"]) is { Length: > 0 } st ? st : "red", S(n["title"]), S(n["detail"]), S(n["kind"]),
            S(n["language"]), S(n["bridge"]?["mode"]), B(n["bridge"]?["running"]) ?? false,
            up?.GetValueKind() == System.Text.Json.JsonValueKind.Number ? up.GetValue<double>() : null,
            S(n["power_line"]), I(n["volume"]), I(n["brightness"]), S(n["build"]?["line"]),
            B(n["build"]?["differs"]) ?? false, decks, n["raw"]);
    }

    /// <summary>"3 h", "12 min", "40 s": the bridge's uptime, terse.</summary>
    public static string Duration(double seconds) => seconds switch
    {
        >= 86400 => $"{(int)(seconds / 86400)} d",
        >= 3600 => $"{(int)(seconds / 3600)} h",
        >= 60 => $"{(int)(seconds / 60)} min",
        _ => $"{(int)seconds} s",
    };
}
