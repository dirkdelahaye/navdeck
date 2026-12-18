using Microsoft.Win32;

namespace NavDeck.Core;

public enum AutostartOwner { None, ThisApp, OtherApp }

/// <summary>Registry access, swappable in tests.</summary>
public interface IRunKey
{
    string? Get(string name);
    void Set(string name, string command);
    void Delete(string name);
}

public sealed class HkcuRunKey : IRunKey
{
    public const string Path = @"Software\Microsoft\Windows\CurrentVersion\Run";

    public string? Get(string name)
    {
        using var k = Registry.CurrentUser.OpenSubKey(Path);
        return k?.GetValue(name) as string;
    }

    public void Set(string name, string command)
    {
        using var k = Registry.CurrentUser.CreateSubKey(Path, writable: true);
        k.SetValue(name, command, RegistryValueKind.String);
    }

    public void Delete(string name)
    {
        using var k = Registry.CurrentUser.OpenSubKey(Path, writable: true);
        k?.DeleteValue(name, throwOnMissingValue: false);
    }
}

/// <summary>
/// Start with Windows through the per-user Run value <c>NavDeck</c> (a moved install re-points
/// it, see <see cref="Refresh"/>).
/// This class never turns it on by itself: <see cref="Enable"/> and <see cref="Disable"/> run
/// only when the person asks, and the app asks first when the value points at another program.
/// </summary>
public sealed class Autostart(IRunKey key, string exePath)
{
    public const string ValueName = "NavDeck";

    public string Command => $"\"{exePath}\" --tray";

    public string? Current => key.Get(ValueName);

    public AutostartOwner Owner
    {
        get
        {
            var cur = Current;
            if (string.IsNullOrWhiteSpace(cur)) return AutostartOwner.None;
            return ExeOf(cur) is { } exe &&
                   string.Equals(System.IO.Path.GetFullPath(exe), System.IO.Path.GetFullPath(exePath),
                                 StringComparison.OrdinalIgnoreCase)
                ? AutostartOwner.ThisApp
                : AutostartOwner.OtherApp;
        }
    }

    public void Enable() => key.Set(ValueName, Command);

    /// <summary>
    /// Keeps an existing autostart working after a move (inventory 1.8): re-points the value
    /// at this exe when it names a NavDeck.exe started with <c>--tray</c> (this app) and that
    /// program <b>no longer exists</b> (the folder moved). A second copy that still exists (a dev build, a
    /// package next to an install) is left alone: starting it must not take autostart over.
    /// Never turns autostart on. True when it rewrote the value.
    /// </summary>
    public bool Refresh(Func<string, bool>? exists = null)
    {
        exists ??= File.Exists;
        var cur = Current;
        if (string.IsNullOrWhiteSpace(cur) || Owner == AutostartOwner.ThisApp) return false;
        var c = cur.Trim();
        var exe = ExeOf(c) ?? "";
        if (!c.EndsWith(" --tray", StringComparison.Ordinal) ||
            !System.IO.Path.GetFileName(exe).Equals("NavDeck.exe", StringComparison.OrdinalIgnoreCase) ||
            exists(exe)) return false;
        Enable();
        return true;
    }

    public void Disable() => key.Delete(ValueName);

    /// <summary>The executable of a Run command: the first quoted or space-delimited token.</summary>
    public static string? ExeOf(string command)
    {
        var c = command.Trim();
        if (c.Length == 0) return null;
        if (c[0] == '"')
        {
            var end = c.IndexOf('"', 1);
            return end > 1 ? c[1..end] : null;
        }
        var sp = c.IndexOf(' ');
        return sp < 0 ? c : c[..sp];
    }
}
