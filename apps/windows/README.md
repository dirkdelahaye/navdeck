# NavDeck for Windows (WinUI 3)

The Windows app for the deck.
A WinUI 3 front end on **.NET 10 LTS** and the Windows App SDK (from NuGet), with the Python
bridge behind a loopback JSON API ([host-api.md](../../docs/host-api.md)). It replaced the
old tkinter tray app (removed 2026-11-30).

```
NavDeck.exe ──starts (Job object, token in env)──► python -m navdeck_host ──► bridge.py
     └──── HTTP 127.0.0.1 /v1/… (status, events, settings, layouts, demo, …) ────┘
```

## Layout

| | |
|---|---|
| `src/NavDeck.Core` | Everything that isn't XAML: the API client (`HostApi`), the host supervisor (`HostLauncher`: Job object, back-off 2→60 s, Python lookup), `Strings` (EN/NL), `Autostart` (HKCU Run), the tray lamp (`TrayLamp`). |
| `src/NavDeck.App` | The WinUI 3 app: `MainWindow` (Mica, NavigationView), `Pages/`, `Tray/` (H.NotifyIcon icon + menu, the left-click flyout window), `Toasts` (App notifications with buttons), single instance (`Program`). |
| `tests/NavDeck.Core.Tests` | xUnit tests, incl. one that starts the real host from this checkout in a temp profile. |
| `tools/gen_strings.py` | Generates `src/NavDeck.Core/Strings.g.cs` from `bridge/i18n.py` (the one catalog). `bridge/tests/test_windows_app.py` fails when it is out of date. |
| `tools/make_icon.py` | Draws `Assets/NavDeck.ico` (needs Pillow). |

## Build and run

Needs the .NET 10 SDK and Python 3.11+ (for the host). `nuget.config` here restores from
nuget.org only; nothing is installed system-wide.

```powershell
dotnet build apps/windows/src/NavDeck.App
dotnet test apps/windows/tests/NavDeck.Core.Tests
apps/windows/src/NavDeck.App/bin/Debug/net10.0-windows10.0.22621.0/win-x64/NavDeck.exe
```

## Installer

```powershell
powershell -ExecutionPolicy Bypass -File apps/windows/package.ps1    # -> dist\NavDeck-Setup-<version>.exe
```

A per-user Inno Setup installer (`installer/NavDeck.iss`) for `%LOCALAPPDATA%\Programs\NavDeck`:
`NavDeck.exe` with .NET 10 and the Windows App SDK (self-contained, ~180 MB before
compression: the Windows App SDK's AI/ML, Search and Widgets parts are left out), `bridge\`
(code only), `deck\`, the embeddable Python 3.14 with Pillow (pinned and hash-checked) and the
prebuilt deck app (built in WSL). Config lives in `%APPDATA%\NavDeck` (migrated from a
checkout on first run). Everything else, including adb, the switch-over from a dev folder and
testing an install next to a running NavDeck, is in [docs/install.md](../../docs/install.md).

CI (`.github/workflows/ci.yml`): job *Windows app* checks the generated files, builds the app
and runs the tests (including the real host); job *Windows package* stages a release
(`package.ps1 -SkipApk -NoInstaller`) and starts its host on the bundled Python.

Arguments: `--tray` (start in the tray only: what Start with Windows uses), `--page
overview|layouts[:key]|activity|settings[:category]|setup[:step]` (a wizard step: `welcome`, `ha`, `tools`, `device`, `add`, `layout`, `done`), `--flyout`, `--snapshot file.png`
(renders the window or flyout to a PNG, also while Windows is locked). To try a second copy (a
package, a dev build) next to the running app, set `NAVDECK_INSTANCE=<anything>`: it gets its own
single-instance key, and its host attaches to the running bridge. A second start hands them to the running app.

It finds `bridge\` by walking up from the exe (a checkout) or next to it (a release folder),
and Python as `python\python.exe` next to the exe, else `py -3` / `python` on PATH / the usual
per-user installs (`NAVDECK_PYTHON` and `NAVDECK_BRIDGE_DIR` override).

## Switching the deck off

**Opt-in, off by default:** on the GO 5000 a working power-off from the PC isn't found
yet. When it's on and Windows ends the session
(shut down, restart or sign out), the app switches the deck off
(`SessionEnd`: a hidden window answers `WM_QUERYENDSESSION` at once and waits at most 2.5 s
in `WM_ENDSESSION` for `POST /v1/deck/off`, so shutdown is never blocked). Settings › General
turns this off. **Turn deck off** in the tray menu and on the Overview does the same by hand,
after a confirmation. Either way the deck needs its power button (about 2 s) to start again,
and the apps show "deck switched off" instead of a warning.

## Start with Windows, a moved install, a bridge already running

Start with Windows is the per-user Run value `NavDeck` (`"<path>\NavDeck.exe" --tray`). The
switch in Settings only changes it when you flip it (and asks first when it points at another
program). At startup the app re-points an existing entry that names another `NavDeck.exe
--tray` that no longer exists (a moved install); it never turns autostart on.

The host starts in `auto` mode: if a bridge is already running (started by hand, say), it
**attaches** (reads its files, never starts a second bridge) and the Overview says so.

Closing the window keeps NavDeck in the tray (it supervises the bridge); Quit is in the tray
menu and the flyout.
