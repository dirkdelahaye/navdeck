using System.Globalization;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace NavDeck.Core;

/// <summary>
/// The setup wizard and Add a deck (docs/user-journey.md J5–J8) without the XAML: the steps,
/// the language to preselect, and typed views of the host's <c>adb/devices</c> and
/// <c>adb/diagnose</c> answers with the words to show for them. The rules (what counts as
/// ready, too old, a known model) are the host's; this only reads them.
/// </summary>
public static class Onboarding
{
    /// <summary>The wizard's steps, in order (the ids are also <c>--page setup:&lt;id&gt;</c>).</summary>
    public static readonly string[] Steps = ["welcome", "ha", "tools", "device", "add", "layout", "done"];

    public static int StepIndex(string? id)
    {
        var i = Array.IndexOf(Steps, id ?? "");
        return i < 0 ? 0 : i;
    }

    public static string StepTitleKey(string id) => "ob_step_" + id;

    /// <summary>The language to preselect on the welcome page: Dutch when Windows shows
    /// Dutch, English otherwise (J14: English first).</summary>
    public static string WindowsLanguage(CultureInfo? ui = null) => Strings.SystemLanguage(ui);

    private static readonly Regex NameRe = new("^[A-Za-z0-9_-]{1,32}$");

    /// <summary>A deck's config id: what the host's <c>POST decks</c> accepts.</summary>
    public static bool IsValidDeckName(string? name) => name is not null && NameRe.IsMatch(name);

    private static readonly string[] Vendors =
        ["htc", "samsung", "tomtom", "lge", "lg", "sony", "motorola", "huawei", "asus", "lenovo",
         "acer", "google", "amazon", "xiaomi", "nokia", "zte"];

    /// <summary>The name to suggest for a new deck: its model without the maker
    /// ("HTC Desire Z" → "Desire Z"; J8: "suggests a name from the model").</summary>
    public static string SuggestLabel(string? model)
    {
        var words = (model ?? "").Split(' ', StringSplitOptions.RemoveEmptyEntries).ToList();
        if (words.Count > 1 && Vendors.Contains(words[0].ToLowerInvariant())) words.RemoveAt(0);
        var s = string.Join(' ', words);
        return s.Length is > 0 and <= 40 ? s : "Deck";
    }

    /// <summary>The config id for a name the user typed: lower case, letters and digits
    /// joined by '-' ("Keuken deck" → "keuken-deck"), unique among <paramref name="taken"/>.
    /// The name itself is kept as the deck's display name.</summary>
    public static string DeckId(string label, IEnumerable<string> taken)
    {
        var used = new HashSet<string>(taken, StringComparer.OrdinalIgnoreCase);
        var norm = label.Normalize(System.Text.NormalizationForm.FormD);
        var plain = new string(norm.Where(c => CharUnicodeInfo.GetUnicodeCategory(c) != UnicodeCategory.NonSpacingMark).ToArray());
        var parts = Regex.Matches(plain.ToLowerInvariant(), "[a-z0-9]+").Select(m => m.Value);
        var id = string.Join('-', parts);
        if (id.Length > 28) id = id[..28].TrimEnd('-');
        if (id.Length == 0) id = "deck";
        var cand = id;
        for (var n = 2; used.Contains(cand); n++) cand = $"{id}-{n}";
        return cand;
    }

    /// <summary>Open the wizard by itself? On a first run: no token yet, or setup was never
    /// finished and no deck has ever connected. Someone with a working deck never gets it
    /// pushed at them.</summary>
    public static bool ShouldOpenSetup(bool setupDone, bool tokenPresent, bool anyDeckLinked) =>
        !tokenPresent || (!setupDone && !anyDeckLinked);

    /// <summary>The Google download page when winget isn't there (J4).</summary>
    public const string PlatformToolsUrl = "https://developer.android.com/tools/releases/platform-tools";
    /// <summary>The Google USB driver (J7, "no driver").</summary>
    public const string UsbDriverUrl = "https://developer.android.com/studio/run/win-usb";
    /// <summary>The licence Google's platform-tools come under (J4's consent dialog).</summary>
    public const string SdkLicenceUrl = "https://developer.android.com/studio/terms";

    /// <summary>The token page of a Home Assistant at <paramref name="url"/>.</summary>
    public static string TokenPage(string url) => url.Trim().TrimEnd('/') + "/profile/security";

    /// <summary>Add a deck's progress from the install job's log (<c>deckapp.Installer</c>'s
    /// lines): 1 = setting up the device (copying, installing, starting), 2 = waiting for the
    /// hello. Step 0 (saving the deck) is done before the job starts.</summary>
    public static int InstallPhase(IEnumerable<string> lines)
    {
        var phase = 1;
        foreach (var l in lines)
            if (l.StartsWith("waiting up to", StringComparison.Ordinal)) phase = 2;
        return phase;
    }

    /// <summary>Why an install failed, in words (J8 stage 6), from Android's install error
    /// codes in the log; null = no known reason (the details show the log).</summary>
    public static string? InstallFailureKey(IEnumerable<string> lines)
    {
        var all = string.Join("\n", lines);
        if (all.Contains("INSUFFICIENT_STORAGE", StringComparison.Ordinal)) return "ob_add_fail_storage";
        if (all.Contains("UPDATE_INCOMPATIBLE", StringComparison.Ordinal) ||
            all.Contains("INCONSISTENT_CERTIFICATES", StringComparison.Ordinal)) return "ob_add_fail_signature";
        if (all.Contains("OLDER_SDK", StringComparison.Ordinal)) return "ob_add_fail_old";
        if (all.Contains("device lock is taken", StringComparison.Ordinal)) return "ob_add_fail_busy";
        if (all.Contains("no hello with build", StringComparison.Ordinal)) return "ob_add_fail_hello";
        if (all.Contains("APK not found", StringComparison.Ordinal)) return "ob_add_fail_missing";
        return null;
    }

    /// <summary>The install failed because the app on the device has another signing key (a
    /// developer's debug key, the pre-1.0.0 key): offer "Remove the old app and install"
    /// (<c>POST deck/install</c> with <c>replace: true</c>, after the user agreed). The device
    /// can't do it by itself: a TomTom sat-nav has no way to uninstall an app.</summary>
    public static bool NeedsAppReplace(IEnumerable<string> lines) =>
        InstallFailureKey(lines) == "ob_add_fail_signature";

    /// <summary>The host's line (<c>setupmode.SETUP_AGAIN</c>) when a replaced app's deck
    /// was in full setup and starting with the device couldn't be switched on again: the deck
    /// is simple now and has to be set up fully again.</summary>
    public const string SetupAgainLine = "full setup needed again";

    public static bool SetupAgain(IEnumerable<string> lines) =>
        lines.Any(l => l.StartsWith(SetupAgainLine, StringComparison.Ordinal));
}

/// <summary>One device adb sees (<c>GET adb/devices</c>).</summary>
public sealed record AdbDevice(
    string Serial, string State, string? Model, string? Android, int? Sdk, bool? Root,
    int? ScreenW, int? ScreenH, string? Deck, bool? Supported, string? ProfileLabel,
    string SuggestedName, string Transport)
{
    public static AdbDevice From(JsonNode n)
    {
        int? I(JsonNode? v) => v is JsonValue jv && jv.TryGetValue<int>(out var i) ? i : null;
        bool? B(JsonNode? v) => v is JsonValue jv && jv.TryGetValue<bool>(out var b) ? b : null;
        string? S(JsonNode? v) => v is JsonValue jv && jv.TryGetValue<string>(out var s) ? s : null;
        return new AdbDevice(
            S(n["serial"]) ?? "", S(n["state"]) ?? "", S(n["model"]), S(n["android"]), I(n["sdk"]),
            B(n["root"]), I(n["screen"]?["width"]), I(n["screen"]?["height"]), S(n["deck"]),
            B(n["supported"]), S(n["profile"]?["label"]), S(n["suggested_name"]) ?? "deck",
            S(n["transport"]) ?? "usb");
    }

    public static IReadOnlyList<AdbDevice> ListFrom(JsonNode? root) =>
        root?["devices"]?.AsArray().OfType<JsonNode>().Select(From).ToList() ?? [];

    /// <summary>Can it become a deck now? Ready, Android 2.3+ (or not known yet), no deck yet.</summary>
    public bool CanAdd => State == "device" && Deck is null && Supported != false;

    public string DisplayModel => Model ?? Strings.Tr("ob_diag_device");

    /// <summary>Why it can't be added, in words; null when it can.</summary>
    public string? Blocker => Deck is not null ? Strings.Tr("ob_add_already", ("deck", Deck))
        : State == "unauthorized" ? Strings.Tr("ob_add_unauthorized")
        : State is "offline" or "connecting" or "authorizing" ? Strings.Tr("ob_add_offline")
        : Supported == false ? Strings.Tr("ob_add_too_old", ("version", Android ?? Sdk?.ToString() ?? "?"))
        : State != "device" ? Strings.Tr("ob_add_offline")
        : null;

    /// <summary>What NavDeck knows about it, one fact per line (shown, never asked: J8).</summary>
    public IEnumerable<string> Facts()
    {
        if (Android is not null) yield return Strings.Tr("ob_add_android", ("version", Android));
        if (ProfileLabel is not null) yield return Strings.Tr("ob_add_known", ("model", ProfileLabel));
        if (Root is not null) yield return Strings.Tr(Root.Value ? "ob_add_root_yes" : "ob_add_root_no");
        if (ScreenW is not null && ScreenH is not null)
            yield return Strings.Tr("ob_add_screen", ("w", ScreenW), ("h", ScreenH));
    }
}

/// <summary>The device-prep page's one message (<c>GET adb/diagnose</c>).</summary>
public sealed record Diagnosis(string State, string? Model)
{
    public static readonly string[] States =
        ["no_tools", "no_usb", "debugging_off", "no_driver", "unauthorized", "offline", "too_old", "claimed", "ready"];

    public static Diagnosis From(JsonNode? n)
    {
        var state = n?["state"]?.GetValue<string>() ?? "no_usb";
        if (!States.Contains(state)) state = "no_usb";
        var model = state == "ready"
            ? AdbDevice.ListFrom(n).FirstOrDefault(d => d.CanAdd)?.Model
            : null;
        return new Diagnosis(state, model);
    }

    public bool Ready => State == "ready";

    /// <summary>"Ready" / a problem, with the colour to draw it in.</summary>
    public string Severity => State switch
    {
        "ready" => "ok",
        "unauthorized" or "offline" or "claimed" => "warn",
        _ => "bad",
    };

    public string Message => State == "ready"
        ? Strings.Tr("ob_diag_ready", ("model", Model ?? Strings.Tr("ob_diag_device")))
        : Strings.Tr("ob_diag_" + State);

    public string NextStep => Strings.Tr("ob_diag_" + State + "_do");

    /// <summary>A link that helps, if any (the Google USB driver).</summary>
    public string? HelpUrl => State == "no_driver" ? Onboarding.UsbDriverUrl : null;
}
