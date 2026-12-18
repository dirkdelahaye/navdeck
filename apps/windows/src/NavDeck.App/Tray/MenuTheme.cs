using System.Runtime.InteropServices;

namespace NavDeck.App.Tray;

/// <summary>
/// Light or dark for the native tray menu, after the app's own theme setting. Win32 menus
/// stay light unless the process opts in through uxtheme's SetPreferredAppMode (ordinal 135,
/// Windows 10 1903 and later; what Explorer and Notepad use). Not documented, so every failure
/// is ignored: the menu then stays light.
/// </summary>
internal static partial class MenuTheme
{
    private const int AllowDark = 1, ForceDark = 2, ForceLight = 3;

    public static void Apply(string theme)
    {
        try
        {
            SetPreferredAppMode(theme switch
            {
                NavDeck.Core.AppPrefs.ThemeLight => ForceLight,
                NavDeck.Core.AppPrefs.ThemeDark => ForceDark,
                _ => AllowDark,
            });
            FlushMenuThemes();
        }
        catch (Exception e) when (e is EntryPointNotFoundException or DllNotFoundException)
        {
        }
    }

    [LibraryImport("uxtheme.dll", EntryPoint = "#135")]
    private static partial int SetPreferredAppMode(int mode);

    [LibraryImport("uxtheme.dll", EntryPoint = "#136")]
    private static partial void FlushMenuThemes();
}
