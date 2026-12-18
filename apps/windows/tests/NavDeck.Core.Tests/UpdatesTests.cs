using System.Net;
using System.Security.Cryptography;
using System.Text;
using NavDeck.Core;

namespace NavDeck.Core.Tests;

/// <summary>J15: the update check, without a network (a fake HTTP handler).</summary>
public class UpdatesTests
{
    private const string Repo = "owner/navdeck";

    private sealed class FakeHttp(Func<HttpRequestMessage, HttpResponseMessage> answer) : HttpMessageHandler
    {
        public List<string> Asked { get; } = [];

        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage req, CancellationToken ct)
        {
            Asked.Add(req.RequestUri!.ToString());
            return Task.FromResult(answer(req));
        }
    }

    private static HttpResponseMessage Ok(string body) => new(HttpStatusCode.OK) { Content = new StringContent(body) };
    private static HttpResponseMessage Ok(byte[] body) => new(HttpStatusCode.OK) { Content = new ByteArrayContent(body) };

    private static string Sha(byte[] b) => Convert.ToHexString(SHA256.HashData(b)).ToLowerInvariant();

    private static string ReleaseJson(string tag = "v1.2.0", string? digest = null, bool draft = false, bool pre = false,
                                      string repo = Repo, bool sums = true) =>
        $$"""
        {
          "tag_name": "{{tag}}", "name": "NavDeck {{tag}}", "draft": {{(draft ? "true" : "false")}},
          "prerelease": {{(pre ? "true" : "false")}},
          "html_url": "https://github.com/{{repo}}/releases/tag/{{tag}}",
          "assets": [
            { "name": "navdeck.apk", "size": 10, "browser_download_url": "https://github.com/{{repo}}/releases/download/{{tag}}/navdeck.apk" },
            { "name": "NavDeck-Setup-{{tag.TrimStart('v')}}.exe", "size": 5,
              {{(digest is null ? "" : $"\"digest\": \"sha256:{digest}\",")}}
              "browser_download_url": "https://github.com/{{repo}}/releases/download/{{tag}}/NavDeck-Setup-{{tag.TrimStart('v')}}.exe" }
              {{(sums ? $", {{ \"name\": \"SHA256SUMS.txt\", \"size\": 1, \"browser_download_url\": \"https://github.com/{repo}/releases/download/{tag}/SHA256SUMS.txt\" }}" : "")}}
          ]
        }
        """;

    // -- versions ---------------------------------------------------------------------------

    [Theory]
    [InlineData("v1.2.3", "1.2.3")]
    [InlineData("1.2.3", "1.2.3")]
    [InlineData("1.2.3+1a2b3c4d5e", "1.2.3")]
    [InlineData(" V10.0.1 ", "10.0.1")]
    public void ParsesVersions(string s, string want) => Assert.Equal(Version.Parse(want), Updater.ParseVersion(s));

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("1.2")]
    [InlineData("1.2.3-beta")]
    [InlineData("v1.2.3.4")]
    [InlineData("latest")]
    public void RefusesWhatIsNotAVersion(string? s) => Assert.Null(Updater.ParseVersion(s));

    [Theory]
    [InlineData("1.0.1", "1.0.0", true)]
    [InlineData("1.10.0", "1.9.0", true)]   // numbers, not text
    [InlineData("2.0.0", "1.99.99", true)]
    [InlineData("1.0.0", "1.0.0", false)]
    [InlineData("1.0.0", "1.0.1", false)]
    public void ComparesVersions(string available, string installed, bool newer) =>
        Assert.Equal(newer, Updater.IsNewer(Version.Parse(available), Version.Parse(installed)));

    [Theory]
    [InlineData("1.0.0+1a2b3c4d5e", "1.0.0")]   // a release build (package.ps1)
    [InlineData("1.2.0", "1.2.0")]
    [InlineData(null, null)]                    // a plain dotnet build: no stamp
    [InlineData("0.0.0", null)]                 // the dev default (Directory.Build.props)
    [InlineData("0.0.0+abc", null)]
    [InlineData("1.0.0+1a2b3c4d5e-dirty", null)] // built from changed files
    [InlineData("1.0.0+unknown", null)]          // built without git
    public void DevBuildsHaveNoVersion(string? info, string? want) =>
        Assert.Equal(want is null ? null : Version.Parse(want), Updater.InstalledVersion(info));

    // -- the release JSON -------------------------------------------------------------------

    [Fact]
    public void ParsesTheLatestRelease()
    {
        var digest = new string('A', 64);
        var r = Updater.ParseRelease(ReleaseJson(digest: digest), Repo)!;
        Assert.Equal(new Version(1, 2, 0), r.Version);
        Assert.Equal("v1.2.0", r.Tag);
        Assert.Equal("NavDeck-Setup-1.2.0.exe", r.InstallerName);
        Assert.Equal($"https://github.com/{Repo}/releases/download/v1.2.0/NavDeck-Setup-1.2.0.exe", r.InstallerUrl);
        Assert.Equal(5, r.InstallerSize);
        Assert.Equal(new string('a', 64), r.InstallerSha256);
        Assert.EndsWith("/SHA256SUMS.txt", r.SumsUrl);
        Assert.Equal($"https://github.com/{Repo}/releases/tag/v1.2.0", r.PageUrl);
    }

    [Fact]
    public void ReleasesThatAreNotOffered()
    {
        Assert.Null(Updater.ParseRelease(ReleaseJson(draft: true), Repo));
        Assert.Null(Updater.ParseRelease(ReleaseJson(pre: true), Repo));
        Assert.Null(Updater.ParseRelease(ReleaseJson(tag: "nightly"), Repo));
        Assert.Null(Updater.ParseRelease("""{"tag_name": "v1.2.0", "assets": []}""", Repo));
        Assert.Null(Updater.ParseRelease("not json", Repo));
        Assert.Null(Updater.ParseRelease("[]", Repo));
        // an installer from another repository is never picked
        Assert.Null(Updater.ParseRelease(ReleaseJson(repo: "someone/else"), Repo));
    }

    [Fact]
    public void ReadsTheChecksumFile()
    {
        var a = new string('b', 64);
        var sums = $"{a}  NavDeck-Setup-1.2.0.exe\n{new string('c', 64)} *navdeck.apk\r\n";
        Assert.Equal(a, Updater.ShaFromSums(sums, "NavDeck-Setup-1.2.0.exe"));
        Assert.Equal(new string('c', 64), Updater.ShaFromSums(sums, "navdeck.apk"));
        Assert.Null(Updater.ShaFromSums(sums, "NavDeck-Setup-1.1.0.exe"));
    }

    [Theory]
    [InlineData("https://github.com/owner/navdeck/releases/download/v1.2.0/x.exe", true)]
    [InlineData("http://github.com/owner/navdeck/releases/download/v1.2.0/x.exe", false)]
    [InlineData("https://example.com/owner/navdeck/releases/download/v1.2.0/x.exe", false)]
    [InlineData("https://github.com/other/navdeck/releases/download/v1.2.0/x.exe", false)]
    public void OnlyThisRepositorysDownloads(string url, bool ok) => Assert.Equal(ok, Updater.TrustedUrl(url, Repo));

    // -- the check --------------------------------------------------------------------------

    [Fact]
    public async Task FindsANewerVersion()
    {
        var http = new FakeHttp(_ => Ok(ReleaseJson()));
        var c = await new Updater(Repo, "1.0.0+1a2b3c4d5e", http).CheckAsync(automatic: true, manual: false);
        Assert.Equal(UpdateOutcome.Available, c.Outcome);
        Assert.Equal(new Version(1, 2, 0), c.Release!.Version);
        Assert.Equal([$"https://api.github.com/repos/{Repo}/releases/latest"], http.Asked);
    }

    [Fact]
    public async Task SameOrOlderIsUpToDate()
    {
        var http = new FakeHttp(_ => Ok(ReleaseJson("v1.2.0")));
        Assert.Equal(UpdateOutcome.UpToDate, (await new Updater(Repo, "1.2.0+abc", http).CheckAsync(true, false)).Outcome);
        Assert.Equal(UpdateOutcome.UpToDate, (await new Updater(Repo, "1.3.0+abc", http).CheckAsync(true, false)).Outcome);
    }

    [Fact]
    public async Task TheSwitchOffStopsTheBackgroundCheckButNotCheckNow()
    {
        var http = new FakeHttp(_ => Ok(ReleaseJson()));
        var u = new Updater(Repo, "1.0.0+abc", http);
        Assert.Equal(UpdateOutcome.Off, (await u.CheckAsync(automatic: false, manual: false)).Outcome);
        Assert.Empty(http.Asked);
        Assert.Equal(UpdateOutcome.Available, (await u.CheckAsync(automatic: false, manual: true)).Outcome);
        Assert.Single(http.Asked);
    }

    [Theory]
    [InlineData(null)]
    [InlineData("0.0.0")]
    [InlineData("1.0.0+abc-dirty")]
    public async Task DevBuildsNeverAsk(string? installed)
    {
        var http = new FakeHttp(_ => Ok(ReleaseJson("v9.0.0")));
        var u = new Updater(Repo, installed, http);
        Assert.Equal(UpdateOutcome.DevBuild, (await u.CheckAsync(true, false)).Outcome);
        Assert.Equal(UpdateOutcome.DevBuild, (await u.CheckAsync(true, manual: true)).Outcome);
        Assert.Empty(http.Asked);
    }

    [Fact]
    public async Task NoRepositoryMeansNoCheck()
    {
        var http = new FakeHttp(_ => Ok(ReleaseJson()));
        Assert.Equal(UpdateOutcome.DevBuild, (await new Updater(null, "1.0.0+abc", http).CheckAsync(true, true)).Outcome);
        Assert.Equal(UpdateOutcome.DevBuild, (await new Updater("not a repo", "1.0.0+abc", http).CheckAsync(true, true)).Outcome);
        Assert.Empty(http.Asked);
    }

    [Fact]
    public async Task FailuresAreQuietOutcomes()
    {
        async Task<UpdateOutcome> With(Func<HttpRequestMessage, HttpResponseMessage> a) =>
            (await new Updater(Repo, "1.0.0+abc", new FakeHttp(a)).CheckAsync(true, false)).Outcome;

        Assert.Equal(UpdateOutcome.NoReleases, await With(_ => new HttpResponseMessage(HttpStatusCode.NotFound)));
        Assert.Equal(UpdateOutcome.NoReleases, await With(_ => Ok(ReleaseJson(pre: true))));
        Assert.Equal(UpdateOutcome.RateLimited, await With(_ =>
        {
            var r = new HttpResponseMessage(HttpStatusCode.Forbidden);
            r.Headers.Add("x-ratelimit-remaining", "0");
            return r;
        }));
        Assert.Equal(UpdateOutcome.RateLimited, await With(_ => new HttpResponseMessage((HttpStatusCode)429)));
        Assert.Equal(UpdateOutcome.Failed, await With(_ => new HttpResponseMessage(HttpStatusCode.InternalServerError)));
        Assert.Equal(UpdateOutcome.Offline, await With(_ => throw new HttpRequestException("no route")));
    }

    // -- the download -----------------------------------------------------------------------

    private static string TempDir()
    {
        var d = Path.Combine(Path.GetTempPath(), "navdeck-upd-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(d);
        return d;
    }

    [Fact]
    public async Task DownloadIsVerifiedByTheAssetDigest()
    {
        var exe = Encoding.ASCII.GetBytes("pretend installer");
        var r = Updater.ParseRelease(ReleaseJson(digest: Sha(exe)), Repo)!;
        var http = new FakeHttp(req => req.RequestUri!.AbsolutePath.EndsWith(".exe") ? Ok(exe) : new HttpResponseMessage(HttpStatusCode.NotFound));
        var dir = TempDir();
        try
        {
            var seen = new List<double>();
            var file = await new Updater(Repo, "1.0.0+abc", http).DownloadAsync(r, dir, new SyncProgress(seen.Add));
            Assert.Equal(exe, File.ReadAllBytes(file));
            Assert.Equal("NavDeck-Setup-1.2.0.exe", Path.GetFileName(file));
            Assert.Equal(1.0, seen.Last());
            Assert.DoesNotContain(http.Asked, u => u.EndsWith("SHA256SUMS.txt")); // the digest was enough
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public async Task DownloadFallsBackToTheChecksumFile()
    {
        var exe = Encoding.ASCII.GetBytes("pretend installer");
        var r = Updater.ParseRelease(ReleaseJson(), Repo)!;
        Assert.Null(r.InstallerSha256);
        var http = new FakeHttp(req => req.RequestUri!.AbsolutePath.EndsWith("SHA256SUMS.txt")
            ? Ok($"{Sha(exe)}  NavDeck-Setup-1.2.0.exe\n") : Ok(exe));
        var dir = TempDir();
        try
        {
            var file = await new Updater(Repo, "1.0.0+abc", http).DownloadAsync(r, dir);
            Assert.True(File.Exists(file));
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public async Task ADamagedDownloadIsThrownAway()
    {
        var r = Updater.ParseRelease(ReleaseJson(digest: new string('0', 64)), Repo)!;
        var http = new FakeHttp(_ => Ok(Encoding.ASCII.GetBytes("something else")));
        var dir = TempDir();
        try
        {
            var e = await Assert.ThrowsAsync<UpdateException>(() => new Updater(Repo, "1.0.0+abc", http).DownloadAsync(r, dir));
            Assert.Equal("upd_err_mismatch", e.Key);
            Assert.Empty(Directory.GetFiles(dir));
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public async Task NoChecksumNoInstall()
    {
        var r = Updater.ParseRelease(ReleaseJson(sums: false), Repo)!;
        var http = new FakeHttp(_ => Ok(Encoding.ASCII.GetBytes("x")));
        var dir = TempDir();
        try
        {
            var e = await Assert.ThrowsAsync<UpdateException>(() => new Updater(Repo, "1.0.0+abc", http).DownloadAsync(r, dir));
            Assert.Equal("upd_err_unverified", e.Key);
            Assert.Empty(http.Asked);
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public void TheSwitchIsOnByDefault()
    {
        var dir = TempDir();
        try
        {
            var p = Path.Combine(dir, "winui.json");
            Assert.True(AppPrefs.Load(p).UpdateCheck);                 // no file
            File.WriteAllText(p, """{"theme": "dark"}""");            // a file from before J15
            Assert.True(AppPrefs.Load(p).UpdateCheck);
            var prefs = AppPrefs.Load(p);
            prefs.UpdateCheck = false;
            prefs.Save(p);
            Assert.False(AppPrefs.Load(p).UpdateCheck);
        }
        finally { Directory.Delete(dir, true); }
    }

    [Fact]
    public void TheBuildKnowsItsRepository()
    {
        // stamped from the repo's REPOSITORY file (Directory.Build.targets)
        var root = Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", "..", "..", ".."));
        var file = File.ReadAllText(Path.Combine(root, "REPOSITORY")).Trim();
        Assert.Equal(file, Updater.Repository);
        Assert.Matches("^[^/]+/[^/]+$", file);
    }

    private sealed class SyncProgress(Action<double> report) : IProgress<double>
    {
        public void Report(double value) => report(value);
    }
}
