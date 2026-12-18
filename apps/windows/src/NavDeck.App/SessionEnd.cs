using System.Runtime.InteropServices;
using NavDeck.Core;

namespace NavDeck.App;

/// <summary>
/// Switches the deck off when Windows ends the session (shut down, restart, sign out).
///
/// A hidden top-level window on its own thread (message-only windows don't get these
/// messages): on WM_QUERYENDSESSION it starts <c>POST /v1/deck/off {shutdown: true}</c> and
/// answers TRUE at once, so shutdown is never blocked or delayed by the question; on
/// WM_ENDSESSION it waits for that call at most <see cref="MaxWait"/>, then lets Windows go on.
/// The host asks the deck for Android's orderly shutdown itself (2 s timeout) and stops sending toasts.
/// </summary>
public sealed partial class SessionEnd : IDisposable
{
    public static readonly TimeSpan MaxWait = TimeSpan.FromSeconds(2.5);
    private const uint WM_QUERYENDSESSION = 0x0011, WM_ENDSESSION = 0x0016, WM_CLOSE = 0x0010;

    private readonly AppState _state;
    private readonly Thread _thread;
    private WndProc? _proc; // kept alive: the window calls it
    private IntPtr _hwnd;
    private Task? _off;

    public SessionEnd(AppState state)
    {
        _state = state;
        _thread = new Thread(Run) { IsBackground = true, Name = "session-end" };
        _thread.SetApartmentState(ApartmentState.STA);
        _thread.Start();
    }

    private void Run()
    {
        _proc = Proc;
        var wc = new WNDCLASSEXW
        {
            cbSize = (uint)Marshal.SizeOf<WNDCLASSEXW>(),
            lpfnWndProc = Marshal.GetFunctionPointerForDelegate(_proc),
            hInstance = GetModuleHandleW(null),
            lpszClassName = "NavDeckSessionEnd",
        };
        RegisterClassExW(ref wc);
        // a normal (never shown) top-level window: message-only ones get no session messages
        _hwnd = CreateWindowExW(0, "NavDeckSessionEnd", "NavDeck session", 0, 0, 0, 0, 0,
                                IntPtr.Zero, IntPtr.Zero, wc.hInstance, IntPtr.Zero);
        while (GetMessageW(out var msg, IntPtr.Zero, 0, 0) > 0)
        {
            TranslateMessage(ref msg);
            DispatchMessageW(ref msg);
        }
    }

    private IntPtr Proc(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam)
    {
        // ENDSESSION_CLOSEAPP: the Restart Manager closes just this app (the installer
        // upgrading it, docs/install.md), Windows isn't ending: leave the deck on
        if (msg is WM_QUERYENDSESSION or WM_ENDSESSION && (lParam.ToInt64() & 0x1) != 0)
        {
            if (msg == WM_ENDSESSION && wParam != IntPtr.Zero) Log.Info("closed by the Restart Manager (an update): deck left on");
            return msg == WM_QUERYENDSESSION ? 1 : IntPtr.Zero;
        }
        switch (msg)
        {
            case WM_QUERYENDSESSION:
                StartOff();
                return 1; // never veto, never wait here
            case WM_ENDSESSION:
                if (wParam != IntPtr.Zero)
                {
                    StartOff(); // in case the query came to someone else first
                    try { _off?.Wait(MaxWait); } catch (AggregateException) { }
                    Log.Info("session ending: deck off " + (_off?.IsCompletedSuccessfully == true ? "sent" : "not confirmed"));
                }
                return IntPtr.Zero;
        }
        return DefWindowProcW(hwnd, msg, wParam, lParam);
    }

    private void StartOff()
    {
        if (_off is not null) return;
        // every deck when the setting is on; otherwise only the decks in full setup (J31)
        var all = AppPrefs.Load().DeckOffAtShutdown;
        if (!all && !_state.Snapshot.Decks.Any(d => d.IsFull)) return;
        var api = _state.Api;
        if (api is null) return;
        Log.Info(all ? "session ending: switching the deck off" : "session ending: switching the fully set up decks off");
        _off = all
            ? Task.Run(() => api.PostAsync("deck/off", new { shutdown = true, timeout = 2.0 }))
            : Task.Run(() => api.PostAsync("deck/off", new { shutdown = true, timeout = 2.0, only_full = true }));
    }

    public void Dispose()
    {
        if (_hwnd != IntPtr.Zero) PostMessageW(_hwnd, WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
    }

    private delegate IntPtr WndProc(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct WNDCLASSEXW
    {
        public uint cbSize, style;
        public IntPtr lpfnWndProc;
        public int cbClsExtra, cbWndExtra;
        public IntPtr hInstance, hIcon, hCursor, hbrBackground;
        public string? lpszMenuName, lpszClassName;
        public IntPtr hIconSm;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct MSG
    {
        public IntPtr hwnd;
        public uint message;
        public IntPtr wParam, lParam;
        public uint time;
        public int x, y;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern ushort RegisterClassExW(ref WNDCLASSEXW wc);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateWindowExW(uint ex, string cls, string name, uint style, int x, int y, int w, int h,
                                                 IntPtr parent, IntPtr menu, IntPtr inst, IntPtr param);
    [DllImport("user32.dll")] private static extern int GetMessageW(out MSG msg, IntPtr hwnd, uint min, uint max);
    [DllImport("user32.dll")] private static extern bool TranslateMessage(ref MSG msg);
    [DllImport("user32.dll")] private static extern IntPtr DispatchMessageW(ref MSG msg);
    [DllImport("user32.dll")] private static extern IntPtr DefWindowProcW(IntPtr hwnd, uint msg, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] private static extern bool PostMessageW(IntPtr hwnd, uint msg, IntPtr w, IntPtr l);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern IntPtr GetModuleHandleW(string? name);
}
