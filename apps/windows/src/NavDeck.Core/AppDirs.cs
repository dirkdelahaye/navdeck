using System.Reflection;

namespace NavDeck.Core;

/// <summary>
/// The app's folders, the same rules as the Python host (bridge/navdeck_host/paths.py,
/// bridge/userconfig.py, docs/install.md):
/// config <c>%APPDATA%\NavDeck</c> (or <c>NAVDECK_CONFIG_DIR</c>), runtime
/// <c>%LOCALAPPDATA%\NavDeck</c>. The environment variables win over the known folders so a
/// test copy can be pointed at scratch folders, as the host already is.
/// </summary>
public static class AppDirs
{
    public static string Config => ConfigFor(Environment.GetEnvironmentVariable);

    public static string Runtime => RuntimeFor(Environment.GetEnvironmentVariable);

    public static string ConfigFor(Func<string, string?> env)
    {
        var over = env("NAVDECK_CONFIG_DIR");
        if (!string.IsNullOrWhiteSpace(over)) return over.Trim();
        var appData = env("APPDATA");
        return Path.Combine(string.IsNullOrEmpty(appData)
            ? Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData) : appData, "NavDeck");
    }

    public static string RuntimeFor(Func<string, string?> env)
    {
        var local = env("LOCALAPPDATA");
        return Path.Combine(string.IsNullOrEmpty(local)
            ? Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData) : local, "NavDeck");
    }

    private static string? Meta(string key) =>
        typeof(AppDirs).Assembly.GetCustomAttributes<AssemblyMetadataAttribute>()
            .FirstOrDefault(a => a.Key == key)?.Value is { Length: > 0 } v ? v.Trim() : null;

    /// <summary>The commit this exe was built from, stamped at build time
    /// (Directory.Build.targets): "8dc6b14", "8dc6b14-dirty", or null.</summary>
    public static string? BuildCommit => Meta("NavDeckCommit") is { } c && c != "unknown" ? c : null;

    /// <summary>What the main window and Settings › About show so everyone knows which build
    /// they look at: "1.0.0 · 8dc6b14" (VERSION + the build's commit).</summary>
    public static string BuildStamp => FormatStamp(Meta("NavDeckVersion"), BuildCommit);

    public static string FormatStamp(string? version, string? commit) =>
        string.Join(" · ", new[] { version, commit }.Where(x => !string.IsNullOrWhiteSpace(x)));

    /// <summary>"1.0.0+1a2b3c4d5e" from a packaged build (package.ps1 sets Version and
    /// InformationalVersion from VERSION + git); a plain dev build (0.0.0) says null.</summary>
    public static string? Version
    {
        get
        {
            var v = typeof(AppDirs).Assembly.GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion;
            return string.IsNullOrWhiteSpace(v) || v.StartsWith("0.0.0", StringComparison.Ordinal) ? null : v;
        }
    }
}
