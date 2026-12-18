using System.Net;
using System.Net.Http.Headers;
using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace NavDeck.Core;

/// <summary>A published NavDeck release, as far as the update check needs it.</summary>
public sealed record ReleaseInfo(
    Version Version,
    string Tag,
    string PageUrl,
    string InstallerName,
    string InstallerUrl,
    long InstallerSize,
    string? InstallerSha256,
    string? SumsUrl);

public enum UpdateOutcome
{
    /// <summary>The switch in Settings is off (a background check only).</summary>
    Off,
    /// <summary>A build from a checkout ("dev build", a "-dirty" stamp): it never nags.</summary>
    DevBuild,
    UpToDate,
    Available,
    /// <summary>The repository has no release yet (404), or none with an installer.</summary>
    NoReleases,
    Offline,
    RateLimited,
    Failed,
}

public sealed record UpdateCheck(UpdateOutcome Outcome, ReleaseInfo? Release = null, string? Detail = null);

/// <summary>
/// J15: NavDeck looks for a newer version on GitHub Releases (docs/user-journey.md).
/// Everything here is testable without a network: the HTTP handler is injected.
/// <list type="bullet">
/// <item>The repository is <see cref="Repository"/>, stamped at build time from the repo's
/// <c>REPOSITORY</c> file (Directory.Build.targets; the release workflow passes its own).</item>
/// <item>The installed version is the stamped InformationalVersion, "1.2.3+1a2b3c4d5e".
/// A plain dev build (0.0.0), a "-dirty" stamp or an unknown commit never checks.</item>
/// <item>The download is verified against the asset's SHA-256 (GitHub's asset <c>digest</c>,
/// else the release's <c>SHA256SUMS.txt</c>); without either it is refused.</item>
/// </list>
/// </summary>
public sealed class Updater
{
    public static readonly TimeSpan Interval = TimeSpan.FromDays(1);
    private static readonly Regex InstallerAsset = new(@"^NavDeck-Setup-[0-9][0-9A-Za-z.+-]*\.exe$", RegexOptions.IgnoreCase);
    private static readonly Regex RepoName = new(@"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$");

    private readonly HttpClient _http;

    public Updater(string? repository, string? installed, HttpMessageHandler? handler = null)
    {
        Repo = repository is { } r && RepoName.IsMatch(r.Trim()) ? r.Trim() : null;
        Installed = installed;
        _http = handler is null ? new HttpClient() : new HttpClient(handler, disposeHandler: false);
        _http.Timeout = TimeSpan.FromSeconds(30);
        _http.DefaultRequestHeaders.UserAgent.Add(new ProductInfoHeaderValue("NavDeck", InstalledVersion(installed)?.ToString() ?? "dev"));
    }

    /// <summary>"owner/name" of the GitHub repository whose releases are NavDeck's.</summary>
    public static string? Repository =>
        typeof(Updater).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == "NavDeckRepo")?.Value is { Length: > 0 } v ? v.Trim() : null;

    public string? Repo { get; }
    public string? Installed { get; }

    /// <summary>"1.2.3" from "v1.2.3", "1.2.3", "1.2.3+abc": three numbers, nothing else. A
    /// pre-release ("1.2.3-beta") or anything else gives null, so it is never offered.</summary>
    public static Version? ParseVersion(string? s)
    {
        if (string.IsNullOrWhiteSpace(s)) return null;
        s = s.Trim();
        if (s.StartsWith('v') || s.StartsWith('V')) s = s[1..];
        var plus = s.IndexOf('+');
        if (plus >= 0) s = s[..plus];
        var m = Regex.Match(s, @"^(\d{1,9})\.(\d{1,9})\.(\d{1,9})$");
        return m.Success ? new Version(int.Parse(m.Groups[1].Value), int.Parse(m.Groups[2].Value), int.Parse(m.Groups[3].Value)) : null;
    }

    /// <summary>The installed version, or null for a build that must not check: a plain dev
    /// build (no stamp, 0.0.0), a "-dirty" build, an unknown commit.</summary>
    public static Version? InstalledVersion(string? informational)
    {
        if (string.IsNullOrWhiteSpace(informational)) return null;
        var build = informational.Contains('+') ? informational[(informational.IndexOf('+') + 1)..] : "";
        if (build.Contains("dirty", StringComparison.OrdinalIgnoreCase) || build.Contains("unknown", StringComparison.OrdinalIgnoreCase)) return null;
        var v = ParseVersion(informational);
        return v is null || v == new Version(0, 0, 0) ? null : v;
    }

    public static bool IsNewer(Version available, Version installed) => available.CompareTo(installed) > 0;

    /// <summary>Reads GitHub's <c>releases/latest</c> answer. Null for a draft, a pre-release,
    /// a tag that isn't a version, or a release without a NavDeck installer.</summary>
    public static ReleaseInfo? ParseRelease(string json, string? repo = null)
    {
        JsonNode? root;
        try { root = JsonNode.Parse(json); }
        catch (JsonException) { return null; }
        if (root is not JsonObject r) return null;
        if (Bool(r["draft"]) || Bool(r["prerelease"])) return null;
        var tag = Str(r["tag_name"]);
        var version = ParseVersion(tag);
        if (tag is null || version is null) return null;
        if (r["assets"] is not JsonArray assets) return null;
        JsonObject? installer = null;
        string? sums = null;
        foreach (var a in assets.OfType<JsonObject>())
        {
            var name = Str(a["name"]);
            var url = Str(a["browser_download_url"]);
            if (name is null || url is null || !TrustedUrl(url, repo)) continue;
            if (name.Equals("SHA256SUMS.txt", StringComparison.OrdinalIgnoreCase)) sums = url;
            else if (installer is null && InstallerAsset.IsMatch(name)) installer = a;
        }
        if (installer is null) return null;
        string? sha = null;
        if (Str(installer["digest"]) is { } d && d.StartsWith("sha256:", StringComparison.OrdinalIgnoreCase))
            sha = NormalizeSha(d["sha256:".Length..]);
        long size = installer["size"] is JsonValue sv && sv.TryGetValue<long>(out var n) ? n : 0;
        var page = Str(r["html_url"]) ?? (repo is null ? "" : $"https://github.com/{repo}/releases/tag/{tag}");
        return new ReleaseInfo(version, tag, page, Str(installer["name"])!, Str(installer["browser_download_url"])!, size, sha, sums);
    }

    /// <summary>The SHA-256 a <c>sha256sum</c> file gives for <paramref name="file"/>, or null.</summary>
    public static string? ShaFromSums(string sums, string file)
    {
        foreach (var raw in sums.Split('\n'))
        {
            var line = raw.Trim();
            var m = Regex.Match(line, @"^([0-9A-Fa-f]{64})\s+\*?(.+)$");
            if (m.Success && m.Groups[2].Value.Trim() == file) return NormalizeSha(m.Groups[1].Value);
        }
        return null;
    }

    /// <summary>Only files from this repository's own release downloads.</summary>
    public static bool TrustedUrl(string url, string? repo)
    {
        if (!Uri.TryCreate(url, UriKind.Absolute, out var u) || u.Scheme != Uri.UriSchemeHttps) return false;
        if (!u.Host.Equals("github.com", StringComparison.OrdinalIgnoreCase)) return false;
        return repo is null || u.AbsolutePath.StartsWith($"/{repo}/releases/download/", StringComparison.OrdinalIgnoreCase);
    }

    private static string? NormalizeSha(string s)
    {
        s = s.Trim().ToLowerInvariant();
        return Regex.IsMatch(s, "^[0-9a-f]{64}$") ? s : null;
    }

    private static string? Str(JsonNode? n) => n is JsonValue v && v.TryGetValue<string>(out var s) && s.Length > 0 ? s : null;
    private static bool Bool(JsonNode? n) => n is JsonValue v && v.TryGetValue<bool>(out var b) && b;

    /// <summary>Whether a check should run at all. <paramref name="manual"/> = "Check now":
    /// it runs with the switch off too.</summary>
    public UpdateOutcome? Skip(bool automatic, bool manual)
    {
        if (InstalledVersion(Installed) is null || Repo is null) return UpdateOutcome.DevBuild;
        if (!manual && !automatic) return UpdateOutcome.Off;
        return null;
    }

    /// <summary>Asks GitHub for the latest release. Never throws for network trouble: offline,
    /// rate limited or no release all come back as an outcome, for a quiet background check.</summary>
    public async Task<UpdateCheck> CheckAsync(bool automatic, bool manual, CancellationToken ct = default)
    {
        if (Skip(automatic, manual) is { } skip) return new UpdateCheck(skip);
        var installed = InstalledVersion(Installed)!;
        using var req = new HttpRequestMessage(HttpMethod.Get, $"https://api.github.com/repos/{Repo}/releases/latest");
        req.Headers.Accept.Add(new MediaTypeWithQualityHeaderValue("application/vnd.github+json"));
        req.Headers.Add("X-GitHub-Api-Version", "2022-11-28");
        try
        {
            using var resp = await _http.SendAsync(req, ct);
            if (resp.StatusCode == HttpStatusCode.NotFound) return new UpdateCheck(UpdateOutcome.NoReleases);
            if (resp.StatusCode == (HttpStatusCode)429
                || (resp.StatusCode == HttpStatusCode.Forbidden && resp.Headers.TryGetValues("x-ratelimit-remaining", out var rem) && rem.FirstOrDefault() == "0"))
                return new UpdateCheck(UpdateOutcome.RateLimited);
            if (!resp.IsSuccessStatusCode) return new UpdateCheck(UpdateOutcome.Failed, Detail: $"HTTP {(int)resp.StatusCode}");
            var release = ParseRelease(await resp.Content.ReadAsStringAsync(ct), Repo);
            if (release is null) return new UpdateCheck(UpdateOutcome.NoReleases);
            return IsNewer(release.Version, installed)
                ? new UpdateCheck(UpdateOutcome.Available, release)
                : new UpdateCheck(UpdateOutcome.UpToDate, release);
        }
        catch (HttpRequestException e) { return new UpdateCheck(UpdateOutcome.Offline, Detail: e.Message); }
        catch (TaskCanceledException) when (!ct.IsCancellationRequested) { return new UpdateCheck(UpdateOutcome.Offline, Detail: "timeout"); }
    }

    /// <summary>Downloads the installer into <paramref name="dir"/> and checks its SHA-256.
    /// Returns the file's path; throws <see cref="UpdateException"/> (plain words) when the
    /// download fails or doesn't match. <paramref name="progress"/> gets 0..1.</summary>
    public async Task<string> DownloadAsync(ReleaseInfo r, string dir, IProgress<double>? progress = null, CancellationToken ct = default)
    {
        if (!TrustedUrl(r.InstallerUrl, Repo)) throw new UpdateException("upd_err_source");
        try
        {
            var want = r.InstallerSha256;
            if (want is null && r.SumsUrl is { } sumsUrl && TrustedUrl(sumsUrl, Repo))
                want = ShaFromSums(await _http.GetStringAsync(sumsUrl, ct), r.InstallerName);
            if (want is null) throw new UpdateException("upd_err_unverified");

            Directory.CreateDirectory(dir);
            var file = Path.Combine(dir, Path.GetFileName(r.InstallerName));
            var part = file + ".part";
            using (var resp = await _http.GetAsync(r.InstallerUrl, HttpCompletionOption.ResponseHeadersRead, ct))
            {
                resp.EnsureSuccessStatusCode();
                var total = resp.Content.Headers.ContentLength ?? r.InstallerSize;
                await using var src = await resp.Content.ReadAsStreamAsync(ct);
                await using (var dst = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None))
                using (var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
                {
                    var buf = new byte[81920];
                    long done = 0;
                    int n;
                    while ((n = await src.ReadAsync(buf, ct)) > 0)
                    {
                        await dst.WriteAsync(buf.AsMemory(0, n), ct);
                        sha.AppendData(buf, 0, n);
                        done += n;
                        if (total > 0) progress?.Report(Math.Min(1.0, (double)done / total));
                    }
                    var got = Convert.ToHexString(sha.GetHashAndReset()).ToLowerInvariant();
                    if (got != want)
                    {
                        dst.Close();
                        File.Delete(part);
                        throw new UpdateException("upd_err_mismatch");
                    }
                }
            }
            File.Move(part, file, overwrite: true);
            progress?.Report(1.0);
            return file;
        }
        catch (HttpRequestException) { throw new UpdateException("upd_err_download"); }
        catch (TaskCanceledException) when (!ct.IsCancellationRequested) { throw new UpdateException("upd_err_download"); }
        catch (IOException) { throw new UpdateException("upd_err_disk"); }
        catch (UnauthorizedAccessException) { throw new UpdateException("upd_err_disk"); }
    }

    /// <summary>The installer's arguments for an update the app runs (NavDeck.iss, J15).</summary>
    public const string InstallerArgs = "/SILENT /SUPPRESSMSGBOXES /NORESTART /NAVDECKUPDATE=1";
}

/// <summary>A download or verification failure; <see cref="Exception.Message"/> is a string key.</summary>
public sealed class UpdateException(string key) : Exception(key)
{
    public string Key { get; } = key;
}
