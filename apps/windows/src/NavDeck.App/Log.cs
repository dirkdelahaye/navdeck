namespace NavDeck.App;

/// <summary>%LOCALAPPDATA%\NavDeck\winui.log: the Windows app's own log (the host writes
/// host.log, the bridge bridge.log). No tokens or bodies ever go in here.</summary>
public static class Log
{
    private static readonly object Lock = new();

    public static string Path { get; } = System.IO.Path.Combine(NavDeck.Core.AppDirs.Runtime, "winui.log");

    public static void Info(string msg) => Write("INFO", msg);

    public static void Error(string msg, Exception? e = null) =>
        Write("ERROR", e is null ? msg : $"{msg}: {e.GetType().Name}: {e.Message}");

    private static void Write(string level, string msg)
    {
        try
        {
            lock (Lock)
            {
                Directory.CreateDirectory(System.IO.Path.GetDirectoryName(Path)!);
                var fi = new FileInfo(Path);
                if (fi.Exists && fi.Length > 1_000_000) File.Move(Path, Path + ".1", overwrite: true);
                File.AppendAllText(Path, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss},000 {level} {msg}{Environment.NewLine}");
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}
