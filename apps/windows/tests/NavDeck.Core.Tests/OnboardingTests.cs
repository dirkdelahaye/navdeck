using System.Globalization;
using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

/// <summary>The setup wizard's and Add a deck's logic (docs/user-journey.md J5–J8).</summary>
public class OnboardingTests
{
    public OnboardingTests() => Strings.SetLanguage("en");

    [Fact]
    public void StepsInOrderAndUnknownStepIsTheFirst()
    {
        Assert.Equal(["welcome", "ha", "tools", "device", "add", "layout", "done"], Onboarding.Steps);
        Assert.Equal(3, Onboarding.StepIndex("device"));
        Assert.Equal(0, Onboarding.StepIndex("nope"));
        Assert.Equal(0, Onboarding.StepIndex(null));
        foreach (var s in Onboarding.Steps)
            Assert.NotEqual(Onboarding.StepTitleKey(s), Strings.TrIn("en", Onboarding.StepTitleKey(s)));
    }

    [Fact]
    public void WindowsLanguageIsEnglishUnlessDutch()
    {
        Assert.Equal("nl", Onboarding.WindowsLanguage(new CultureInfo("nl-BE")));
        Assert.Equal("en", Onboarding.WindowsLanguage(new CultureInfo("de-DE")));
        Assert.Equal("en", Onboarding.WindowsLanguage(new CultureInfo("en-GB")));
    }

    [Theory]
    [InlineData(false, false, false, true)]   // a fresh install
    [InlineData(false, true, false, true)]    // token, but setup never finished and no deck
    [InlineData(false, true, true, false)]    // a working deck from before the wizard: leave it
    [InlineData(true, true, false, false)]    // finished once: only on request
    [InlineData(true, false, true, true)]     // the token is gone: needs setup again
    public void SetupOpensOnlyOnAFirstRun(bool done, bool token, bool linked, bool open) =>
        Assert.Equal(open, Onboarding.ShouldOpenSetup(done, token, linked));

    [Fact]
    public void NamesAndIds()
    {
        Assert.Equal("Desire Z", Onboarding.SuggestLabel("HTC Desire Z"));
        Assert.Equal("GO 5000", Onboarding.SuggestLabel("TomTom GO 5000"));
        Assert.Equal("Nexus", Onboarding.SuggestLabel("Nexus"));
        Assert.Equal("Deck", Onboarding.SuggestLabel(null));
        Assert.Equal("keuken-deck", Onboarding.DeckId("Keuken deck", []));
        Assert.Equal("cafe", Onboarding.DeckId("Café", []));
        Assert.Equal("desire-z-2", Onboarding.DeckId("Desire Z", ["desire-z", "bureau"]));
        Assert.Equal("deck", Onboarding.DeckId("!!!", []));
        Assert.True(Onboarding.IsValidDeckName(Onboarding.DeckId(new string('x', 80), [])));
        Assert.False(Onboarding.IsValidDeckName("a b"));
        Assert.Equal("http://ha:8123/profile/security", Onboarding.TokenPage(" http://ha:8123/ "));
    }

    private static readonly JsonNode Devices = JsonNode.Parse("""
        {"adb": "C:/pt/adb.exe", "unbound": [], "devices": [
          {"serial": "HT0A", "state": "device", "model": "HTC Vision", "android": "2.3.3", "sdk": 10,
           "root": false, "screen": null, "deck": null, "supported": true, "profile": null,
           "suggested_name": "vision", "transport": "usb"},
          {"serial": "169.254.255.1:5555", "state": "device", "model": "TomTom GO 5000", "android": "4.0.3",
           "sdk": 15, "root": true, "screen": {"width": 800, "height": 480}, "deck": "bureau",
           "supported": true, "profile": {"id": "tomtom-go5000", "label": "TomTom GO 5000"},
           "suggested_name": "go-5000", "transport": "network"},
          {"serial": "ZX", "state": "unauthorized", "model": null, "android": null, "sdk": null, "root": null,
           "screen": null, "deck": null, "supported": null, "profile": null, "suggested_name": "deck",
           "transport": "usb"},
          {"serial": "G1", "state": "device", "model": "T-Mobile G1", "android": "1.6", "sdk": 4, "root": false,
           "screen": null, "deck": null, "supported": false, "profile": null, "suggested_name": "g1",
           "transport": "usb"}
        ]}
        """)!;

    [Fact]
    public void DevicesReadFromTheHost()
    {
        var list = AdbDevice.ListFrom(Devices);
        Assert.Equal(4, list.Count);
        var hz = list[0];
        Assert.True(hz.CanAdd);
        Assert.Null(hz.Blocker);
        Assert.Equal(["Android 2.3.3", "Root: no. Everything works, except switching it off from this PC"], hz.Facts());
        var tt = list[1];
        Assert.False(tt.CanAdd);
        Assert.Equal("Already a deck: bureau", tt.Blocker);
        Assert.Contains("Recognised: TomTom GO 5000. NavDeck applies its settings.", tt.Facts());
        Assert.Contains("Screen 800 × 480", tt.Facts());
        Assert.Equal("Tap Allow on the device's screen first.", list[2].Blocker);
        Assert.Equal("Android device", list[2].DisplayModel);
        Assert.Equal("Android 1.6 is too old: NavDeck needs 2.3 or newer.", list[3].Blocker);
        Assert.Empty(AdbDevice.ListFrom(null));
    }

    [Fact]
    public void DiagnosisWordsEveryState()
    {
        foreach (var s in Diagnosis.States)
        {
            var d = Diagnosis.From(JsonNode.Parse($$"""{"state": "{{s}}", "devices": []}"""));
            Assert.Equal(s, d.State);
            Assert.DoesNotContain("ob_diag", d.Message);
            Assert.DoesNotContain("ob_diag", d.NextStep);
            // J27: the words the user sees never name the parts inside NavDeck
            foreach (var word in new[] { "adb", "bridge", "APK", "config" })
                Assert.DoesNotContain(word, d.Message + " " + d.NextStep, StringComparison.OrdinalIgnoreCase);
        }
        var ready = JsonNode.Parse(Devices.ToJsonString())!;
        ready["state"] = "ready";
        var r = Diagnosis.From(ready);
        Assert.Equal("Ready: HTC Vision.", r.Message);
        Assert.Equal("ok", r.Severity);
        Assert.Equal(Onboarding.UsbDriverUrl, Diagnosis.From(JsonNode.Parse("""{"state":"no_driver"}""")).HelpUrl);
        Assert.Equal("no_usb", Diagnosis.From(JsonNode.Parse("""{"state":"weird"}""")).State);
    }

    [Fact]
    public void InstallProgressAndPlainFailureReasons()
    {
        string[] started = ["device lock taken (x)", "APK c:/a.apk: build abc", "pm install -r …"];
        Assert.Equal(1, Onboarding.InstallPhase(started));
        Assert.Equal(2, Onboarding.InstallPhase([.. started, "waiting up to 90 s for the deck's hello to report abc …"]));
        Assert.Equal("ob_add_fail_storage", Onboarding.InstallFailureKey([.. started, "error: pm install failed: Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"]));
        Assert.Equal("ob_add_fail_signature", Onboarding.InstallFailureKey(["Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE: ...]"]));
        Assert.Equal("ob_add_fail_busy", Onboarding.InstallFailureKey(["device lock is taken: someone (x)"]));
        Assert.Equal("ob_add_fail_hello", Onboarding.InstallFailureKey(["error: installed, but no hello with build abc within 90 s."]));
        Assert.Null(Onboarding.InstallFailureKey(["error: something new"]));
    }

    [Fact]
    public void AnotherSigningKeyOffersToReplaceTheApp()
    {
        string[] failed = ["device lock taken (x)", "pm install -r …",
            "error: pm install failed: Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"];
        Assert.True(Onboarding.NeedsAppReplace(failed));
        Assert.True(Onboarding.NeedsAppReplace(["Failure [INSTALL_PARSE_FAILED_INCONSISTENT_CERTIFICATES]"]));
        Assert.False(Onboarding.NeedsAppReplace(["error: pm install failed: Failure [INSTALL_FAILED_INSUFFICIENT_STORAGE]"]));
        Assert.False(Onboarding.NeedsAppReplace(["error: something new"]));
        // the words say what to choose, not to uninstall on the device (a sat-nav can't)
        foreach (var lang in Strings.Languages)
            Assert.Contains(Strings.TrIn(lang, "ob_replace_go"), Strings.TrIn(lang, "ob_add_fail_signature"));
        Assert.DoesNotContain("on the device and try again", Strings.TrIn("en", "ob_add_fail_signature"));
    }

    [Fact]
    public void ReplacedAppThatLostItsFullSetupSaysSo()
    {
        string[] fine = ["adb uninstall com.navdeck (the installed app has another signing key) …",
            "full setup: starting with the device is on again"];
        Assert.False(Onboarding.SetupAgain(fine));
        Assert.True(Onboarding.SetupAgain([.. fine, "full setup needed again: bureau is simple now; choose Set up fully in its menu"]));
    }

    [Fact]
    public void OnboardingTextAvoidsInternalWords()
    {
        // J27: the setup wizard speaks the user's language from the start
        foreach (var lang in Strings.Languages)
            foreach (var key in Strings.Keys(lang).Where(k => k.StartsWith("ob_", StringComparison.Ordinal)))
            {
                var text = Strings.TrIn(lang, key);
                foreach (var word in new[] { "bridge", "adb", "APK", "config", "bridge.toml", "serial" })
                    Assert.False(System.Text.RegularExpressions.Regex.IsMatch(text, $@"\b{System.Text.RegularExpressions.Regex.Escape(word)}\b",
                        System.Text.RegularExpressions.RegexOptions.IgnoreCase), $"{lang}/{key}: {text}");
            }
    }
}
