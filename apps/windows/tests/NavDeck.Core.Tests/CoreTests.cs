using System.Net;
using System.Text;
using System.Text.Json.Nodes;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

public class StringsTests
{
    [Fact]
    public void EveryKeyInEveryLanguage()
    {
        var en = Strings.Keys("en").ToHashSet();
        Assert.True(en.SetEquals(Strings.Keys("nl")));
        Assert.Contains("app_nav_overview", en);
    }

    [Fact]
    public void LookupFormatAndFallback()
    {
        Assert.Equal("Quit", Strings.TrIn("en", "menu_quit"));
        Assert.Equal("Afsluiten", Strings.TrIn("nl", "menu_quit"));
        Assert.Equal("connection lost, reconnecting in 4 s",
            Strings.TrIn("en", "sup_restarting", ("code", 2), ("wait", 4)));
        Assert.Equal("no_such_key", Strings.TrIn("nl", "no_such_key"));
        Assert.Equal("nl", Strings.Normalize("NL-be"));
        Assert.Equal(Strings.DefaultLanguage, Strings.Normalize("fr"));
        Assert.Equal("{x} 1", Strings.Format("{x} {y}", ("y", 1)));
    }

    [Fact]
    public void EnglishFirstAndFollowsWindows()
    {
        // J14: English default; no choice in Settings ("") follows the Windows display language
        Assert.Equal("en", Strings.DefaultLanguage);
        var nlBe = new System.Globalization.CultureInfo("nl-BE");
        var de = new System.Globalization.CultureInfo("de-DE");
        Assert.Equal("nl", Strings.SystemLanguage(nlBe));
        Assert.Equal("en", Strings.SystemLanguage(de));
        Assert.Equal("nl", Strings.Effective("", nlBe));
        Assert.Equal("nl", Strings.Effective(null, nlBe));
        Assert.Equal("en", Strings.Effective("", de));
        Assert.Equal("en", Strings.Effective("en", nlBe)); // a pick in Settings wins
        Assert.Equal("nl", Strings.Effective("nl", de));
    }

    [Fact]
    public void PlainWordsForTheKeyPlaces()
    {
        // J27: the tray, Overview and statuses
        Assert.Equal("Reconnect", Strings.TrIn("en", "app_restart"));
        Assert.Equal("Opnieuw verbinden", Strings.TrIn("nl", "app_restart"));
        Assert.Equal("Connected", Strings.TrIn("en", "app_ok"));
        Assert.Equal("Not connected", Strings.TrIn("en", "app_not_connected"));
        Assert.Equal("Asleep", Strings.TrIn("en", "app_screen_dark"));
        foreach (var lang in Strings.Languages)
            foreach (var key in new[] { "app_restart", "app_attached", "app_ha_auth", "app_replace_token", "menu_log", "st_no_device" })
                Assert.DoesNotContain("bridge", Strings.TrIn(lang, key), StringComparison.OrdinalIgnoreCase);
    }
}

public class SnapshotTests
{
    private const string Json = """
        {"state":"amber","title":"NavDeck: Home Assistant problem","detail":"x","kind":"auth",
         "language":"en","bridge":{"mode":"own","running":true,"pid":5,"uptime_s":4000.5,"why":null},
         "build":{"line":"Deck app abc","differs":true},"power_line":"Deck: USB power, 87 %",
         "volume":55,"brightness":80,
         "decks":[{"name":"bureau","link":true,"layout":"office","rev":"r1","volume":55,
                   "screen":{"level":20,"bright":80},"power":{"on_battery":true,"level":42},"error":null}],
         "raw":{"ha":"auth"}}
        """;

    [Fact]
    public void Parses()
    {
        var s = Snapshot.From(JsonNode.Parse(Json));
        Assert.Equal(Severity.Caution, s.Severity);
        Assert.Equal("▲", s.Glyph);
        Assert.True(s.TokenProblem);
        Assert.Equal(4000.5, s.UptimeSeconds);
        Assert.True(s.BuildDiffers);
        var d = Assert.Single(s.Decks);
        Assert.Equal(("bureau", 20, 80, true, 42), (d.Name, d.ScreenLevel, d.Bright, d.OnBattery, d.BatteryLevel));
        Assert.Null(d.Error);
    }

    [Fact]
    public void MissingPartsAreSafe()
    {
        var s = Snapshot.From(JsonNode.Parse("""{"decks":[{}]}"""));
        Assert.Equal(Severity.Critical, s.Severity);
        Assert.Equal("", Assert.Single(s.Decks).Name);
        Assert.Equal(Snapshot.Starting, Snapshot.From(null));
        Assert.False(s.Booting);
    }

    [Fact]
    public void Booting()
    {
        var s = Snapshot.From(JsonNode.Parse("""{"state":"amber","kind":"booting","decks":[{"name":"bureau","link":false,"booting":true}]}"""));
        Assert.True(s.Booting);
        Assert.True(Assert.Single(s.Decks).Booting);
        // one of two decks starting: that card says so, the headline is the host's
        var two = Snapshot.From(JsonNode.Parse("""{"state":"red","decks":[{"name":"a","link":false},{"name":"b","link":false,"booting":true}]}"""));
        Assert.True(two.Booting);
        Assert.False(two.Decks[0].Booting);
        // linked: started, whatever the flag says
        Assert.False(Snapshot.From(JsonNode.Parse("""{"state":"green","decks":[{"link":true,"booting":true}]}""")).Booting);
    }

    [Fact]
    public void AsleepDeckIsNotNotConnected()
    {
        // J28: the host flags a deck that dropped off on battery right after a link
        var s = Snapshot.From(JsonNode.Parse("""
            {"state":"red","decks":[{"name":"a","link":false,"asleep":true},{"name":"b","link":false},
             {"name":"c","link":true,"ha":"ok","asleep":true}]}
            """));
        Assert.Equal([DeckHealth.Asleep, DeckHealth.Offline, DeckHealth.Ok], s.Decks.Select(d => d.Health).ToArray());
        Assert.Equal("Asleep: press its power button", Strings.TrIn("en", "app_asleep"));
        Assert.Equal("app_wake", Strings.TrIn("en", "app_wake")); // J28: the key is gone
    }

    [Fact]
    public void FullSetupModeAndOffer()
    {
        // J31: the deck's mode, and "Set up fully…" only for a simple deck that allows it
        var s = Snapshot.From(JsonNode.Parse("""
            {"state":"green","decks":[{"name":"a","link":true,"setup":"full","full_setup":true},
             {"name":"b","link":true,"setup":"simple","full_setup":true},
             {"name":"c","link":true,"full_setup":false},{"name":"d","link":false},
             {"name":"e","link":false,"disabled":true,"full_setup":true}]}
            """));
        Assert.Equal([true, false, false, false, false], s.Decks.Select(d => d.IsFull).ToArray());
        Assert.Equal([false, true, false, false, false], s.Decks.Select(d => d.CanSetUpFully).ToArray());
        Assert.Equal("This device allows a full setup. Let NavDeck set it up?", Strings.TrIn("en", "app_fs_q"));
    }

    [Fact]
    public void BuildStampIsStampedAtBuildTime()
    {
        // Directory.Build.targets stamps the commit this assembly was built from
        Assert.Matches("^[0-9a-f]{7}(-dirty)?$", AppDirs.BuildCommit ?? "");
        Assert.Matches(@"^\d+\.\d+\.\d+ · [0-9a-f]{7}(-dirty)?$", AppDirs.BuildStamp);
        Assert.Equal("1.0.0 · 8dc6b14", AppDirs.FormatStamp("1.0.0", "8dc6b14"));
        Assert.Equal("8dc6b14-dirty", AppDirs.FormatStamp(null, "8dc6b14-dirty"));
    }

    [Fact]
    public void PerDeckHealthIgnoresTheOtherDeck()
    {
        // one cable, two decks: the global state is the host's, each pill is the deck's own
        var s = Snapshot.From(JsonNode.Parse("""
            {"state":"red","decks":[{"name":"bureau","link":false,"ha":"ok"},
             {"name":"desirez","label":"Desire Z","link":true,"ha":"ok"},
             {"name":"c","link":true,"ha":"down"},{"name":"d","link":true,"ha":"ok","error":"bad layout"},
             {"name":"e","link":false,"booting":true}]}
            """));
        Assert.Equal([DeckHealth.Offline, DeckHealth.Ok, DeckHealth.Attention, DeckHealth.Attention, DeckHealth.Booting],
            s.Decks.Select(d => d.Health).ToArray());
        Assert.Equal(("Desire Z", "bureau", "Deck"), (s.Decks[1].DisplayName, s.Decks[0].DisplayName, new DeckView("", true, null, null, null, null, null, null, null, null).DisplayName));
        Assert.Equal(("Desire Z", "gone"), (s.Label("desirez"), s.Label("gone")));
        var off = Snapshot.From(JsonNode.Parse("""{"decks":[{"name":"a","link":false,"disabled":true}]}"""));
        Assert.Equal(DeckHealth.Disabled, Assert.Single(off.Decks).Health);
    }

    [Fact]
    public void VersionRowFollowsTheSelfUpdate()
    {
        // J16: a version under the deck's details, plus what its self-update is doing
        var lang = Strings.Language;
        Strings.SetLanguage("en");
        try
        {
            var s = Snapshot.From(JsonNode.Parse("""
                {"decks":[{"name":"a","link":true,"version":"1.2.0","update":{"state":"current"}},
                 {"name":"b","link":true,"version":"1a2b3c4","update":{"state":"updating"}},
                 {"name":"c","link":true,"version":"1a2b3c4","update":{"state":"failed","error":"x"}},
                 {"name":"d","link":true,"version":"1a2b3c4","update":{"state":"pending"}},
                 {"name":"e","link":true,"version":"a67952a-dirty","update":{"state":"off"},"app_hint":true},
                 {"name":"f","link":false}]}
                """));
            Assert.Equal(["1.2.0", "1a2b3c4 · updating…", "1a2b3c4 · update failed",
                          "1a2b3c4 · update waits for a quiet moment",
                          "a67952a-dirty · not the current version (Reinstall updates it)", "—"],
                s.Decks.Select(d => d.VersionText).ToArray());
            Assert.Equal([false, false, true, false, false, false], s.Decks.Select(d => d.CanRetryUpdate).ToArray());
            Assert.Equal("off", s.Decks[5].UpdateState);
            Assert.False((s.Decks[2] with { Disabled = true }).CanRetryUpdate);
        }
        finally { Strings.SetLanguage(lang); }
    }

    [Theory]
    [InlineData(40, "40 s")]
    [InlineData(600, "10 min")]
    [InlineData(4000, "1 h")]
    [InlineData(200000, "2 d")]
    public void Duration(double s, string want) => Assert.Equal(want, Snapshot.Duration(s));
}

public class AutostartTests
{
    private sealed class FakeKey : IRunKey
    {
        public readonly Dictionary<string, string> Values = new();
        public string? Get(string name) => Values.GetValueOrDefault(name);
        public void Set(string name, string command) => Values[name] = command;
        public void Delete(string name) => Values.Remove(name);
    }

    [Fact]
    public void RefreshRepointsOnlyWhatIsGone()
    {
        var key = new FakeKey();
        var a = new Autostart(key, @"C:\New\NavDeck.exe");
        var gone = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { @"C:\Old\NavDeck.exe", @"C:\Gone\thing.exe" };
        bool Exists(string p) => !gone.Contains(p);
        Assert.False(a.Refresh(Exists)); // off stays off
        key.Values["NavDeck"] = @"""C:\Old\NavDeck.exe"" --tray";
        Assert.True(a.Refresh(Exists)); // moved: the old exe is gone
        Assert.Equal(@"""C:\New\NavDeck.exe"" --tray", key.Values["NavDeck"]);
        Assert.False(a.Refresh(Exists)); // already ours
        key.Values["NavDeck"] = @"""C:\Install\NavDeck.exe"" --tray";
        Assert.False(a.Refresh(Exists)); // another copy that still exists: never taken over
        Assert.Equal(@"""C:\Install\NavDeck.exe"" --tray", key.Values["NavDeck"]);
        key.Values["NavDeck"] = @"""C:\Gone\thing.exe"" --tray";
        Assert.False(a.Refresh(Exists)); // another program, even one that is gone
        key.Values["NavDeck"] = @"""C:\Other\thing.exe""";
        Assert.False(a.Refresh(Exists)); // not ours: left alone
    }

    [Fact]
    public void OwnerAndCommands()
    {
        var key = new FakeKey();
        var a = new Autostart(key, @"C:\Apps\NavDeck\NavDeck.exe");
        Assert.Equal(AutostartOwner.None, a.Owner);
        key.Values["NavDeck"] = "\"C:\\Other\\thing.exe\" --tray";
        Assert.Equal(AutostartOwner.OtherApp, a.Owner);
        a.Enable();
        Assert.Equal("\"C:\\Apps\\NavDeck\\NavDeck.exe\" --tray", key.Values["NavDeck"]);
        Assert.Equal(AutostartOwner.ThisApp, a.Owner);
        a.Disable();
        Assert.Equal(AutostartOwner.None, a.Owner);
    }

    [Theory]
    [InlineData("\"C:\\a b\\x.exe\" --tray", "C:\\a b\\x.exe")]
    [InlineData("C:\\a\\x.exe --tray", "C:\\a\\x.exe")]
    [InlineData("", null)]
    public void ExeOf(string cmd, string? want) => Assert.Equal(want, Autostart.ExeOf(cmd));
}

public class LauncherTests
{
    [Fact]
    public void RestartDelayBacksOffAndResets()
    {
        var d = new RestartDelay();
        Assert.Equal([2, 4, 8, 16, 32, 60, 60], Enumerable.Range(0, 7).Select(_ => d.AfterExit(1)).ToArray());
        Assert.Equal(2, d.AfterExit(61));
    }

    [Fact]
    public void ReadyLine()
    {
        Assert.Equal(new Uri("http://127.0.0.1:5000"), HostLauncher.ParseReady("NAVDECK_HOST_READY http://127.0.0.1:5000"));
        Assert.Null(HostLauncher.ParseReady("NAVDECK_HOST_READY http://example.com:5000"));
        Assert.Null(HostLauncher.ParseReady("hello"));
        Assert.Null(HostLauncher.ParseReady(null));
    }

    [Fact]
    public void TokensAreLongAndUrlSafe()
    {
        var t = HostLauncher.NewToken();
        Assert.True(t.Length >= 40);
        Assert.DoesNotContain('+', t);
        Assert.NotEqual(t, HostLauncher.NewToken());
    }

    [Fact]
    public void LocateFindsBridgeAboveAndProbesPython()
    {
        var root = Directory.CreateTempSubdirectory();
        try
        {
            var host = Directory.CreateDirectory(Path.Combine(root.FullName, "bridge", "navdeck_host"));
            File.WriteAllText(Path.Combine(host.FullName, "__init__.py"), "");
            var bin = Directory.CreateDirectory(Path.Combine(root.FullName, "apps", "windows", "bin"));
            var py = Path.Combine(root.FullName, "fakepy", "python.exe");
            Directory.CreateDirectory(Path.GetDirectoryName(py)!);
            File.WriteAllText(py, "");
            string? Env(string k) => k == "PATH" ? Path.GetDirectoryName(py) : null;
            var loc = HostLauncher.Locate(bin.FullName, out var problem, Env, c => c == py ? py : null);
            Assert.Null(problem);
            Assert.Equal(Path.Combine(root.FullName, "bridge"), loc!.BridgeDir);
            Assert.Equal(py, loc.Python);
            Assert.Null(HostLauncher.Locate(bin.FullName, out problem, Env, _ => null));
            Assert.Equal("app_host_no_python", problem);
            Assert.Null(HostLauncher.Locate(root.Parent!.FullName, out problem, _ => null, _ => py));
            Assert.Equal("app_host_no_bridge", problem);
        }
        finally
        {
            root.Delete(true);
        }
    }
}

public class TrayLampTests
{
    [Theory]
    [InlineData(16)]
    [InlineData(24)]
    [InlineData(32)]
    public void RendersEachStateDistinctly(int size)
    {
        var r = TrayLamp.Render(size, "red");
        var a = TrayLamp.Render(size, "amber");
        var g = TrayLamp.Render(size, "green");
        Assert.Equal(size * size * 4, g.Length);
        Assert.NotEqual(r, a);
        Assert.NotEqual(a, g);
        int Px(byte[] p, int x, int y) => (y * size + x) * 4;
        Assert.Equal(0, g[Px(g, 0, 0) + 3]); // corner transparent
        var c = Px(g, size / 2 - size / 5, size / 2 + size / 4); // lamp area, off the cue
        Assert.Equal(255, g[c + 3]);
        Assert.True(g[c + 1] > g[c + 2]); // green channel dominates
    }

    [Fact]
    public void CueOnlyFrom20Px()
    {
        // at 16 px green has a highlight but no check mark: the centre pixel is lamp-coloured
        var small = TrayLamp.Render(16, "green");
        var i = (8 * 16 + 8) * 4;
        Assert.True(small[i + 1] > 150);
    }
}

public class HostApiTests
{
    private sealed class Fake(Func<HttpRequestMessage, HttpResponseMessage> f) : HttpMessageHandler
    {
        public readonly List<HttpRequestMessage> Seen = [];
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage r, CancellationToken ct)
        {
            Seen.Add(r);
            return Task.FromResult(f(r));
        }
    }

    private static HttpResponseMessage Json(HttpStatusCode code, string body) =>
        new(code) { Content = new StringContent(body, Encoding.UTF8, "application/json") };

    [Fact]
    public async Task SendsTokenAndParses()
    {
        var h = new Fake(_ => Json(HttpStatusCode.OK, """{"ok":true,"version":1}"""));
        using var api = new HostApi(new Uri("http://127.0.0.1:1"), "tok", h);
        var n = await api.GetAsync("health");
        Assert.True(n!["ok"]!.GetValue<bool>());
        Assert.Equal("Bearer tok", h.Seen[0].Headers.Authorization!.ToString());
        Assert.Equal("http://127.0.0.1:1/v1/health", h.Seen[0].RequestUri!.ToString());
    }

    [Fact]
    public async Task ErrorsCarryCodeAndMessage()
    {
        var h = new Fake(_ => Json(HttpStatusCode.Conflict, """{"error":{"code":"no_link","message":"Deck not connected"}}"""));
        using var api = new HostApi(new Uri("http://127.0.0.1:1"), "tok", h);
        var e = await Assert.ThrowsAsync<HostApiException>(() => api.PostAsync("deck/wake"));
        Assert.Equal((409, "no_link", "Deck not connected"), (e.Status, e.Code, e.Message));
    }

    [Fact]
    public async Task EventsCursor()
    {
        var h = new Fake(_ => Json(HttpStatusCode.OK, """{"events":[{"id":3,"kind":"toast"}],"last":3}"""));
        using var api = new HostApi(new Uri("http://127.0.0.1:1"), "tok", h);
        var (ev, last) = await api.EventsAsync(2, 5);
        Assert.Equal(3, last);
        Assert.Equal("toast", ev[0]["kind"]!.GetValue<string>());
        Assert.Contains("after=2&wait=5", h.Seen[0].RequestUri!.Query);
    }
}

public class CultureTests
{
    private sealed class Capture : HttpMessageHandler
    {
        public Uri? Last;
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage r, CancellationToken ct)
        {
            Last = r.RequestUri;
            return Task.FromResult(new HttpResponseMessage(System.Net.HttpStatusCode.OK)
            {
                Content = new StringContent("""{"events":[],"last":0}""", System.Text.Encoding.UTF8, "application/json"),
            });
        }
    }

    [Fact]
    public async Task QueryNumbersAreInvariantUnderDutch()
    {
        var old = System.Globalization.CultureInfo.CurrentCulture;
        System.Globalization.CultureInfo.CurrentCulture = new System.Globalization.CultureInfo("nl-BE");
        try
        {
            var h = new Capture();
            using var api = new HostApi(new Uri("http://127.0.0.1:1"), "t", h);
            await api.EventsAsync(1, 0.5);
            Assert.Contains("wait=0.5", h.Last!.Query);
        }
        finally
        {
            System.Globalization.CultureInfo.CurrentCulture = old;
        }
    }
}

public class AppPrefsTests
{
    [Fact]
    public void DefaultsRoundTripAndBadValues()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var path = Path.Combine(dir.FullName, "x", "winui.json");
            var p = AppPrefs.Load(path);
            Assert.Equal((AppPrefs.ThemeSystem, AppPrefs.CloseToTray), (p.Theme, p.Close));
            Assert.False(p.DeckOffAtShutdown); // opt-in until a real power-off works
            p.Theme = AppPrefs.ThemeDark;
            p.Close = AppPrefs.CloseQuits;
            p.Save(path);
            var q = AppPrefs.Load(path);
            Assert.Equal((AppPrefs.ThemeDark, AppPrefs.CloseQuits), (q.Theme, q.Close));
            File.WriteAllText(path, """{"theme":"purple","close":7}""");
            Assert.Equal(AppPrefs.ThemeSystem, AppPrefs.Load(path).Theme);
            File.WriteAllText(path, """{"theme":"light","close":"nope"}""");
            var r = AppPrefs.Load(path);
            Assert.Equal((AppPrefs.ThemeLight, AppPrefs.CloseToTray), (r.Theme, r.Close));
        }
        finally
        {
            dir.Delete(true);
        }
    }
}

public class DeckSpecTests
{
    // climate.office as the bridge sends it; the same cases as ThermostatTest.java
    private static readonly JsonNode Daikin = JsonNode.Parse("""
        {"mode":"heat","modes":[["off","Off"],["heat","Heat"],["cool","Cool"],["heat_cool","Auto"]],
         "presets":[["none","None"],["away","Away"],["eco","Eco"],["boost","Boost"]],
         "fans":[["Auto","Auto"],["Silence","Silent"],["1","1"],["2","2"],["3","3"],["4","4"],["5","5"]]}
        """)!;

    [Fact]
    public void ThermostatPopoverMatchesTheDeck()
    {
        Assert.Equal(["off", "heat", "cool", "heat_cool"], DeckSpec.ChoiceIds(Daikin, "modes"));
        Assert.Equal(("Silence", "Silent"), DeckSpec.Choices(Daikin, "fans")[1]);
        Assert.Equal(4, DeckSpec.Choices(Daikin, "presets").Count);
        Assert.Empty(DeckSpec.Choices(Daikin, "nothing"));
        Assert.Equal(17, DeckSpec.Bump(16, 1, 1, 7, 35));
        Assert.Null(DeckSpec.Bump(35, 1, 1, 7, 35));
        Assert.Equal(21, DeckSpec.Bump(20.3, 1, 0.5, 7, 35));
        var spec = JsonNode.Parse("""{"rows":3,"cols":5,"items":[{"id":"ac","kind":"button","row":1,"col":0,"thermostat":true}]}""");
        Assert.True(DeckSpec.At(spec, null, 1, 0)!.Thermostat);
    }

    private static readonly JsonNode Spec = JsonNode.Parse("""
        {"rows":3,"cols":5,"items":[
          {"id":"t","kind":"tile","row":0,"col":0},
          {"id":"p","kind":"picker","row":1,"col":0,"options":["a","b","zz"]},
          {"id":"x","kind":"button","row":1,"col":3},
          {"id":"d","kind":"button","row":2,"col":1,"dimmer":true},
          {"id":"a","kind":"button"},{"id":"b","kind":"button"}]}
        """)!;

    [Fact]
    public void GridAndOpenPicker()
    {
        Assert.Equal("t", DeckSpec.At(Spec, null, 0, 0)!.Id);
        Assert.Equal("x", DeckSpec.At(Spec, null, 1, 3)!.Id);
        Assert.Null(DeckSpec.At(Spec, null, 1, 1));
        Assert.True(DeckSpec.At(Spec, null, 2, 1)!.Dimmer);
        // open: the picker's row shows its options from the left; unknown ids are skipped
        Assert.Equal("a", DeckSpec.At(Spec, "p", 1, 0)!.Id);
        Assert.Equal("b", DeckSpec.At(Spec, "p", 1, 1)!.Id);
        Assert.Null(DeckSpec.At(Spec, "p", 1, 3));
        Assert.Equal("t", DeckSpec.At(Spec, "p", 0, 0)!.Id);
    }

    [Fact]
    public void TapHoldAndConfirm()
    {
        var spec = JsonNode.Parse("""
            {"rows":3,"cols":5,"items":[
              {"id":"h","kind":"button","row":0,"col":0,"hold":true,"hold_confirm":true},
              {"id":"c","kind":"button","row":0,"col":1,"confirm":true},
              {"id":"d","kind":"button","row":0,"col":2,"dimmer":true,"flyout":"hold"},
              {"id":"n","kind":"button","row":0,"col":3},
              {"id":"t","kind":"tile","row":0,"col":4,"hold":true}]}
            """)!;
        var h = DeckSpec.At(spec, null, 0, 0)!;
        Assert.True(h.Hold && h.HoldConfirm && h.WaitsForHold && !h.Confirm);
        var c = DeckSpec.At(spec, null, 0, 1)!;
        Assert.True(c.Confirm && !c.WaitsForHold);
        var d = DeckSpec.At(spec, null, 0, 2)!;
        Assert.True(d.FlyoutOnHold && d.WaitsForHold && !d.Hold);
        var n = DeckSpec.At(spec, null, 0, 3)!;
        Assert.False(n.Hold || n.Confirm || n.WaitsForHold);
        Assert.False(DeckSpec.At(spec, null, 0, 4)!.Hold); // tiles have no gestures
        Assert.Equal((1, 1, 2, 3), DeckGeometry.ConfirmCells(3, 5, 2, 3));
        Assert.Equal((1, 1, 3, 2), DeckGeometry.ConfirmCells(3, 5, 1, 3)); // never ok on the key
    }
}

public class SettingsDiffTests
{
    [Fact]
    public void OnlyRealChangesWrite()
    {
        var cur = JsonNode.Parse("""{"notify":"problems","backlight_dim":20,"language":"nl"}""")!.AsObject();
        Assert.True(SettingsDiff.Unchanged(cur, new { notify = "problems" }));
        Assert.True(SettingsDiff.Unchanged(cur, new { notify = "problems", backlight_dim = 20 }));
        Assert.False(SettingsDiff.Unchanged(cur, new { notify = "all" }));
        Assert.False(SettingsDiff.Unchanged(cur, new { backlight_dim = 21 }));
        Assert.False(SettingsDiff.Unchanged(cur, new { autostart = true }));
        Assert.False(SettingsDiff.Unchanged(null, new { notify = "problems" }));
        Assert.True(SettingsDiff.Unchanged(cur, new Dictionary<string, object> { ["language"] = "nl" }));
    }
}

public class DeckNavTests
{
    private static DeckView D(string name, bool link) => new(name, link, null, null, null, null, null, null, null, null);

    [Fact]
    public void OnlyWithTwoOrMoreNamedDecks()
    {
        Assert.Empty(DeckNav.Entries([D("bureau", true)]));
        Assert.Empty(DeckNav.Entries([D("", true), D("bureau", true)]));
        var two = DeckNav.Entries([D("bureau", true), D("keuken", false)]);
        Assert.Equal(["bureau", "keuken"], two.Select(d => d.Name));
        Assert.False(two[1].Link); // offline decks get an entry too
    }
}

public class GridCursorTests
{
    [Fact]
    public void MovesAndClamps()
    {
        Assert.Equal((0, 1), GridCursor.Move((0, 0), 0, 1, 3, 5));
        Assert.Equal((0, 0), GridCursor.Move((0, 0), -1, -1, 3, 5));
        Assert.Equal((2, 4), GridCursor.Move((2, 4), 1, 1, 3, 5));
        Assert.Equal((0, 0), GridCursor.Move((0, 0), 1, 1, 1, 1));
    }

    [Fact]
    public void DescribesForScreenReaders()
    {
        var spec = JsonNode.Parse("""{"items":[{"id":"b","kind":"button","row":1,"col":0,"label":"Light"},{"id":"d","kind":"button","row":0,"col":0,"dimmer":true}]}""");
        string Kind(string k) => k == "button" ? "button" : k;
        Assert.Equal("Row 2, column 1: Light, button", GridCursor.Describe((1, 0), DeckSpec.At(spec, null, 1, 0), Kind, "empty"));
        Assert.Equal("Row 1, column 1: d, dimmer", GridCursor.Describe((0, 0), DeckSpec.At(spec, null, 0, 0), Kind, "empty"));
        Assert.Equal("Row 3, column 5: empty", GridCursor.Describe((2, 4), null, Kind, "empty"));
    }
}

public class DimmerLookTests
{
    [Fact]
    public void ColourTemperatureAndPresets()
    {
        var level = JsonNode.Parse("""{"value":50,"on":true,"kmin":2000,"kmax":6535,"kelvin":2700,"color":true,"rgb":"#ffa757"}""");
        var look = DimmerLook.Of(level, JsonNode.Parse("""{"id":"lamp"}"""));
        Assert.True(look.HasCt);
        Assert.Equal(2700, look.Kelvin);
        Assert.Equal("#ffa757", look.Rgb);
        Assert.Equal(DimmerLook.DefaultColors, look.Presets);
        Assert.Equal(2700, look.Snap(2712));
        Assert.Equal(6535, look.Snap(9000));
        var own = DimmerLook.Of(level, JsonNode.Parse("""{"id":"lamp","colors":["#ff0000"]}"""));
        Assert.Equal(["#ff0000"], own.Presets);
        Assert.Empty(DimmerLook.Of(level, JsonNode.Parse("""{"id":"lamp","colors":[]}""")).Presets);
    }

    [Fact]
    public void BrightnessOnlyLight()
    {
        var look = DimmerLook.Of(JsonNode.Parse("""{"value":50,"on":true}"""), null);
        Assert.False(look.HasCt);
        Assert.Empty(look.Presets);
        Assert.False(DimmerLook.Of(null, null).HasCt);
    }
}
