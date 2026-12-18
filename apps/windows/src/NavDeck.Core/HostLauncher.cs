using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

namespace NavDeck.Core;

public enum HostPhase { Starting, Running, Restarting, Failed, Stopped }

/// <summary>What the app shows about its Python host.</summary>
public sealed record HostState(HostPhase Phase, Uri? Url = null, string? Token = null,
                               int? ExitCode = null, int WaitSeconds = 0, string? Error = null);

/// <summary>2 s, 4 s, 8 s … 60 s between restarts; back to 2 s after a run of 60 s or more
/// (the same rule as navdeck_host.supervisor.RestartDelay, which restarts the bridge).</summary>
public sealed class RestartDelay(double lo = 2, double hi = 60, double healthyAfter = 60)
{
    private readonly double _lo = lo;
    private double _cur = lo;

    public double AfterExit(double ranForSeconds)
    {
        if (ranForSeconds >= healthyAfter) _cur = _lo;
        var d = _cur;
        _cur = Math.Min(hi, _cur * 2);
        return d;
    }

    public void Reset() => _cur = _lo;
}

/// <summary>Where the host's Python and the bridge folder are.</summary>
public sealed record HostLocation(string Python, string BridgeDir);

/// <summary>
/// Runs <c>python -m navdeck_host</c> (docs/host-api.md) as a child in a Job object
/// with KILL_ON_JOB_CLOSE, so it never outlives the app, passes the API token through the
/// environment (never the command line), reads the URL from its ready line, and restarts it
/// with back-off when it exits.
/// </summary>
public sealed class HostLauncher : IDisposable
{
    public const string ReadyPrefix = "NAVDECK_HOST_READY ";

    private readonly HostLocation _where;
    private readonly IReadOnlyDictionary<string, string> _extraEnv;
    private readonly string[] _extraArgs;
    private readonly RestartDelay _delay = new();
    private readonly object _lock = new();
    private readonly JobObject? _job = OperatingSystem.IsWindows() ? JobObject.TryCreate() : null;
    private Process? _proc;
    private CancellationTokenSource _cts = new();
    private bool _wanted;

    public HostLauncher(HostLocation where, IReadOnlyDictionary<string, string>? extraEnv = null,
                        params string[] extraArgs)
    {
        _where = where;
        _extraEnv = extraEnv ?? new Dictionary<string, string>();
        _extraArgs = extraArgs;
    }

    public HostState State { get; private set; } = new(HostPhase.Stopped);

    public event Action<HostState>? StateChanged;

    /// <summary>NAVDECK_BRIDGE_DIR / NAVDECK_PYTHON win; else <c>bridge\</c> and
    /// <c>python\</c> next to the app (a packaged build), else the source checkout above it
    /// and Python from PATH. Returns null with a reason when something is missing.</summary>
    public static HostLocation? Locate(string baseDir, out string? problem,
                                       Func<string, string?>? env = null,
                                       Func<string, string?>? probe = null)
    {
        env ??= Environment.GetEnvironmentVariable;
        probe ??= Probe;
        problem = null;
        string? bridge = env("NAVDECK_BRIDGE_DIR");
        if (string.IsNullOrEmpty(bridge))
        {
            for (var d = new DirectoryInfo(baseDir); d is not null; d = d.Parent)
            {
                var cand = Path.Combine(d.FullName, "bridge");
                if (File.Exists(Path.Combine(cand, "navdeck_host", "__init__.py")))
                {
                    bridge = cand;
                    break;
                }
            }
        }
        if (string.IsNullOrEmpty(bridge) || !File.Exists(Path.Combine(bridge, "navdeck_host", "__init__.py")))
        {
            problem = "app_host_no_bridge";
            return null;
        }
        var python = env("NAVDECK_PYTHON");
        if (string.IsNullOrEmpty(python))
        {
            var bundled = Path.Combine(baseDir, "python", "python.exe");
            python = File.Exists(bundled) ? bundled : null;
            foreach (var cand in python is null ? Candidates(env) : [])
            {
                python = probe(cand);
                if (python is not null) break;
            }
        }
        if (string.IsNullOrEmpty(python) || !File.Exists(python))
        {
            problem = "app_host_no_python";
            return null;
        }
        return new HostLocation(python, bridge);
    }

    /// <summary>Interpreters to try, best first: the py launcher, python.exe on PATH (an
    /// app-execution alias from the Python Install Manager works; the Store stub fails the
    /// probe), then the usual per-user installs.</summary>
    public static IEnumerable<string> Candidates(Func<string, string?> env)
    {
        foreach (var dir in (env("PATH") ?? "").Split(Path.PathSeparator))
        {
            if (string.IsNullOrWhiteSpace(dir)) continue;
            foreach (var exe in new[] { "py.exe", "python.exe" })
            {
                var p = Path.Combine(dir.Trim(), exe);
                if (File.Exists(p)) yield return p;
            }
        }
        var local = env("LOCALAPPDATA");
        if (string.IsNullOrEmpty(local)) yield break;
        foreach (var root in new[] { Path.Combine(local, "Python"), Path.Combine(local, "Programs", "Python") })
        {
            if (!Directory.Exists(root)) continue;
            foreach (var d in Directory.GetDirectories(root).OrderDescending(StringComparer.OrdinalIgnoreCase))
            {
                var p = Path.Combine(d, "python.exe");
                if (File.Exists(p)) yield return p;
            }
        }
    }

    /// <summary>Run a candidate once: the real interpreter's path if it is Python 3.11+.</summary>
    public static string? Probe(string candidate)
    {
        try
        {
            var psi = new ProcessStartInfo(candidate)
            {
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true,
                RedirectStandardError = true,
            };
            if (Path.GetFileName(candidate).Equals("py.exe", StringComparison.OrdinalIgnoreCase))
                psi.ArgumentList.Add("-3");
            psi.ArgumentList.Add("-c");
            psi.ArgumentList.Add("import sys; print(sys.version_info >= (3, 11)); print(sys.executable)");
            using var p = Process.Start(psi);
            if (p is null) return null;
            var outp = p.StandardOutput.ReadToEnd();
            if (!p.WaitForExit(10_000)) { p.Kill(); return null; }
            var lines = outp.Split((char)10, StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            return p.ExitCode == 0 && lines.Length >= 2 && lines[0] == "True" && File.Exists(lines[1])
                ? lines[1] : null;
        }
        catch (Exception e) when (e is Win32Exception or InvalidOperationException or IOException)
        {
            return null;
        }
    }

    public static string NewToken() =>
        Convert.ToBase64String(RandomNumberGenerator.GetBytes(32)).TrimEnd('=').Replace('+', '-').Replace('/', '_');

    public static Uri? ParseReady(string? line) =>
        line is not null && line.StartsWith(ReadyPrefix, StringComparison.Ordinal) &&
        Uri.TryCreate(line[ReadyPrefix.Length..].Trim(), UriKind.Absolute, out var u) &&
        u.IsLoopback ? u : null;

    public void Start()
    {
        lock (_lock)
        {
            if (_wanted) return;
            _wanted = true;
            _delay.Reset();
            _cts = new CancellationTokenSource();
        }
        _ = Task.Run(() => RunAsync(_cts.Token));
    }

    /// <summary>Kill the current host now; the loop starts a new one at once.</summary>
    public void Restart()
    {
        _delay.Reset();
        KillCurrent();
    }

    public void Stop()
    {
        lock (_lock)
        {
            _wanted = false;
            _cts.Cancel();
        }
        KillCurrent();
        Set(new HostState(HostPhase.Stopped));
    }

    private void Set(HostState s)
    {
        State = s;
        StateChanged?.Invoke(s);
    }

    private async Task RunAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            Set(new HostState(HostPhase.Starting));
            var token = NewToken();
            var started = Stopwatch.StartNew();
            int code;
            try
            {
                code = await RunOnceAsync(token, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                return;
            }
            catch (Exception e) when (e is Win32Exception or IOException or InvalidOperationException)
            {
                Set(new HostState(HostPhase.Failed, Error: e.Message));
                code = -1;
            }
            if (ct.IsCancellationRequested) return;
            var wait = (int)Math.Round(_delay.AfterExit(started.Elapsed.TotalSeconds));
            Set(new HostState(HostPhase.Restarting, ExitCode: code, WaitSeconds: wait));
            try
            {
                await Task.Delay(TimeSpan.FromSeconds(wait), ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                return;
            }
        }
    }

    private async Task<int> RunOnceAsync(string token, CancellationToken ct)
    {
        var psi = new ProcessStartInfo(_where.Python)
        {
            WorkingDirectory = _where.BridgeDir,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            RedirectStandardInput = true,
            StandardOutputEncoding = System.Text.Encoding.UTF8,
            StandardErrorEncoding = System.Text.Encoding.UTF8,
        };
        foreach (var a in new[] { "-u", "-m", "navdeck_host", "--parent-pid",
                     Environment.ProcessId.ToString(System.Globalization.CultureInfo.InvariantCulture) })
            psi.ArgumentList.Add(a);
        foreach (var a in _extraArgs) psi.ArgumentList.Add(a);
        psi.Environment["NAVDECK_API_TOKEN"] = token;
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";
        foreach (var (k, v) in _extraEnv) psi.Environment[k] = v;

        var p = Process.Start(psi) ?? throw new InvalidOperationException("python did not start");
        _job?.Assign(p);
        lock (_lock) _proc = p;
        p.StandardInput.Close();
        var ready = new TaskCompletionSource<Uri>(TaskCreationOptions.RunContinuationsAsynchronously);
        p.OutputDataReceived += (_, e) =>
        {
            if (ParseReady(e.Data) is { } u) ready.TrySetResult(u);
        };
        p.ErrorDataReceived += (_, e) => LastError = e.Data ?? LastError;
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();
        var exited = p.WaitForExitAsync(ct);
        var first = await Task.WhenAny(ready.Task, exited, Task.Delay(TimeSpan.FromSeconds(30), ct))
            .ConfigureAwait(false);
        if (first == ready.Task)
        {
            Set(new HostState(HostPhase.Running, ready.Task.Result, token));
            await exited.ConfigureAwait(false);
        }
        else if (first != exited)
        {
            KillCurrent(); // no ready line in 30 s
            await exited.ConfigureAwait(false);
        }
        ct.ThrowIfCancellationRequested();
        lock (_lock) _proc = null;
        return p.ExitCode;
    }

    /// <summary>The host's last stderr line (shown in problem states).</summary>
    public string? LastError { get; private set; }

    private void KillCurrent()
    {
        Process? p;
        lock (_lock) p = _proc;
        try
        {
            if (p is { HasExited: false }) p.Kill(entireProcessTree: true);
        }
        catch (InvalidOperationException) { }
        catch (Win32Exception) { }
    }

    public void Dispose()
    {
        Stop();
        _job?.Dispose();
    }
}

/// <summary>A Windows Job object with KILL_ON_JOB_CLOSE: closing it (or the app dying) ends
/// every process in it.</summary>
internal sealed partial class JobObject : IDisposable
{
    private IntPtr _handle;

    private JobObject(IntPtr h) => _handle = h;

    public static JobObject? TryCreate()
    {
        var h = CreateJobObjectW(IntPtr.Zero, null);
        if (h == IntPtr.Zero) return null;
        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        var size = Marshal.SizeOf<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>();
        var ptr = Marshal.AllocHGlobal(size);
        try
        {
            Marshal.StructureToPtr(info, ptr, false);
            if (!SetInformationJobObject(h, 9, ptr, (uint)size))
            {
                CloseHandle(h);
                return null;
            }
        }
        finally
        {
            Marshal.FreeHGlobal(ptr);
        }
        return new JobObject(h);
    }

    public bool Assign(Process p) => _handle != IntPtr.Zero && AssignProcessToJobObject(_handle, p.Handle);

    public void Dispose()
    {
        if (_handle != IntPtr.Zero)
        {
            CloseHandle(_handle);
            _handle = IntPtr.Zero;
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [LibraryImport("kernel32.dll", SetLastError = true, StringMarshalling = StringMarshalling.Utf16)]
    private static partial IntPtr CreateJobObjectW(IntPtr attrs, string? name);

    [LibraryImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool SetInformationJobObject(IntPtr job, int cls, IntPtr info, uint size);

    [LibraryImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [LibraryImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool CloseHandle(IntPtr h);
}
