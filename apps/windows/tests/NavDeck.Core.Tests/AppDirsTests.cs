using NavDeck.Core;

namespace NavDeck.Core.Tests;

/// <summary>The app's folders follow the same environment rules as the Python host
/// (docs/install.md), so a test copy can be pointed at scratch folders.</summary>
public class AppDirsTests
{
    private static Func<string, string?> Env(params (string K, string V)[] kv) =>
        k => kv.FirstOrDefault(p => p.K == k).V;

    [Fact]
    public void ConfigDirOverrideWins()
    {
        Assert.Equal(@"C:\scratch\cfg", AppDirs.ConfigFor(Env(("NAVDECK_CONFIG_DIR", @" C:\scratch\cfg "), ("APPDATA", @"C:\roam"))));
        Assert.Equal(Path.Combine(@"C:\roam", "NavDeck"), AppDirs.ConfigFor(Env(("APPDATA", @"C:\roam"))));
    }

    [Fact]
    public void RuntimeDirFollowsLocalAppData()
    {
        Assert.Equal(Path.Combine(@"C:\loc", "NavDeck"), AppDirs.RuntimeFor(Env(("LOCALAPPDATA", @"C:\loc"))));
        Assert.EndsWith("NavDeck", AppDirs.RuntimeFor(Env()));
    }

    [Fact]
    public void DevBuildHasNoVersion() => Assert.Null(AppDirs.Version); // 0.0.0 outside package.ps1
}
