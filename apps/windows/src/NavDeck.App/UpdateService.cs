using System.Diagnostics;
using Microsoft.UI.Dispatching;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// J15: NavDeck's own update. Checks GitHub Releases quietly a little after start and then once
/// a day (Settings › General has the switch, on by default, and "Check now"). A newer version
/// shows on the Overview and as one notification per version; "Update" downloads the installer
/// with progress, checks its SHA-256, runs it silently and quits so it can be replaced
/// (NavDeck.iss starts NavDeck again). A background check never shows an error.
/// Everything raised here arrives on the UI thread.
/// </summary>
public sealed class UpdateService : IDisposable
{
    public enum Phase { Idle, Checking, Downloading, Installing, Failed }

    private static readonly TimeSpan FirstDelay = TimeSpan.FromSeconds(30);

    private readonly DispatcherQueue _ui;
    private readonly Updater _updater;
    private readonly Timer _timer;
    private CancellationTokenSource? _download;

    public UpdateService(DispatcherQueue ui)
    {
        _ui = ui;
        var installed = AppDirs.Version;
        var repo = Updater.Repository;
#if DEBUG
        // NAVDECK_UPDATE_FAKE=1.2.0 (debug builds only): pretend this is 1.0.0 and a release
        // 1.2.0 exists, so the notice can be looked at without a release or a network
        _fake = Environment.GetEnvironmentVariable("NAVDECK_UPDATE_FAKE") is { Length: > 0 } f ? Updater.ParseVersion(f) : null;
        if (_fake is not null) { installed = "1.0.0+fake"; repo ??= "owner/repo"; }
#endif
        _updater = new Updater(repo, installed);
        _timer = new Timer(_ => _ui.TryEnqueue(() => _ = CheckAsync(manual: false)), null, Timeout.Infinite, Timeout.Infinite);
    }

#if DEBUG
    private readonly Version? _fake;
#endif

    public event Action? Changed;

    public Phase State { get; private set; } = Phase.Idle;
    /// <summary>The newer release found, if any.</summary>
    public ReleaseInfo? Available { get; private set; }
    /// <summary>What the last check said (for Settings › Check now).</summary>
    public UpdateCheck? LastCheck { get; private set; }
    public double Progress { get; private set; }
    /// <summary>The string key of a failed update (download, verify, run).</summary>
    public string? Error { get; private set; }
    public string? ErrorDetail { get; private set; }
    public Version? Installed => Updater.InstalledVersion(_updater.Installed);
    public bool IsDevBuild => _updater.Skip(automatic: true, manual: true) == UpdateOutcome.DevBuild;

    public void Start()
    {
        if (IsDevBuild)
        {
            Log.Info("update check: developer build, never checks");
            return;
        }
        _timer.Change(FirstDelay, Updater.Interval);
    }

    /// <summary>A check; <paramref name="manual"/> = "Check now" (runs with the switch off).</summary>
    public async Task<UpdateCheck> CheckAsync(bool manual)
    {
        if (State is Phase.Checking or Phase.Downloading or Phase.Installing) return LastCheck ?? new UpdateCheck(UpdateOutcome.Failed);
        var auto = AppPrefs.Load().UpdateCheck;
        UpdateCheck result;
#if DEBUG
        if (_fake is not null)
        {
            result = new UpdateCheck(UpdateOutcome.Available, new ReleaseInfo(_fake, $"v{_fake}",
                $"https://github.com/owner/repo/releases/tag/v{_fake}", $"NavDeck-Setup-{_fake}.exe",
                $"https://github.com/owner/repo/releases/download/v{_fake}/NavDeck-Setup-{_fake}.exe", 1, null, null));
            Finish(result, manual);
            return result;
        }
#endif
        if (_updater.Skip(auto, manual) is { } skip)
        {
            result = new UpdateCheck(skip);
            if (manual) Finish(result, manual);
            return result;
        }
        State = Phase.Checking;
        Raise();
        try
        {
            result = await Task.Run(() => _updater.CheckAsync(auto, manual));
        }
        catch (Exception e)
        {
            result = new UpdateCheck(UpdateOutcome.Failed, Detail: e.GetType().Name);
        }
        Log.Info($"update check ({(manual ? "by hand" : "daily")}): {result.Outcome}"
                 + (result.Release is { } r ? $" latest {r.Version}" : "") + (result.Detail is { } d ? $" ({d})" : ""));
        State = Phase.Idle;
        Finish(result, manual);
        return result;
    }

    private void Finish(UpdateCheck result, bool manual)
    {
        LastCheck = result;
        if (result.Outcome == UpdateOutcome.Available) Available = result.Release;
        else if (result.Outcome == UpdateOutcome.UpToDate) Available = null;
        // offline, rate limited, no release: keep what an earlier check found, say nothing
        if (Available is { } rel && !manual)
        {
            var prefs = AppPrefs.Load();
            if (prefs.UpdateNotified != rel.Version.ToString())
            {
                prefs.UpdateNotified = rel.Version.ToString();
                prefs.Save();
                App.Current.Toasts?.ShowUpdate(Strings.Tr("upd_available_title", ("version", rel.Version)), Strings.Tr("upd_toast_body"));
            }
        }
        Raise();
    }

    /// <summary>"Update": download, verify, run the installer, quit. Errors stay on the
    /// Overview with Try again; nothing is installed unless the download checks out.</summary>
    public async Task UpdateAsync()
    {
        if (Available is not { } rel || State is Phase.Downloading or Phase.Installing) return;
        Error = ErrorDetail = null;
        Progress = 0;
        State = Phase.Downloading;
        Raise();
        _download = new CancellationTokenSource();
        var progress = new Progress<double>(p =>
        {
            // Progress<T> posts to the UI thread it was made on
            if (Math.Abs(p - Progress) < 0.01 && p < 1) return;
            Progress = p;
            Raise();
        });
        string file;
        try
        {
#if DEBUG
            if (_fake is not null)
            {
                for (var i = 1; i <= 20; i++) { await Task.Delay(100); ((IProgress<double>)progress).Report(i / 40.0); }
                throw new UpdateException("upd_err_download");
            }
#endif
            var dir = Path.Combine(AppDirs.Runtime, "updates");
            file = await Task.Run(() => _updater.DownloadAsync(rel, dir, progress, _download.Token));
        }
        catch (UpdateException e)
        {
            Fail(e.Key, null);
            return;
        }
        catch (Exception e) when (e is OperationCanceledException)
        {
            State = Phase.Idle;
            Raise();
            return;
        }
        Log.Info($"update {rel.Version} downloaded and verified: {Path.GetFileName(file)}");
        State = Phase.Installing;
        Raise();
        try
        {
            Process.Start(new ProcessStartInfo(file, Updater.InstallerArgs) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(file)! });
        }
        catch (Exception e) when (e is System.ComponentModel.Win32Exception or InvalidOperationException or IOException)
        {
            Fail("upd_err_run", e.Message);
            return;
        }
        Log.Info($"update {rel.Version}: installer started, quitting");
        // the installer waits for this folder's NavDeck to close (Restart Manager) and starts
        // it again at the end; quit cleanly first so the host and the decks stop in order
        _ui.TryEnqueue(() => App.Current.Quit());
    }

    private void Fail(string key, string? detail)
    {
        Log.Error($"update failed: {key} {detail}");
        Error = key;
        ErrorDetail = detail;
        State = Phase.Failed;
        Raise();
    }

    private void Raise() => _ui.TryEnqueue(() => Changed?.Invoke());

    public void Dispose()
    {
        _timer.Dispose();
        _download?.Cancel();
    }
}
