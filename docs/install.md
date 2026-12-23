# Installing NavDeck on Windows

`NavDeck-Setup-<version>.exe` installs the NavDeck app on a Windows 10 (19041+) or 11 PC
without the repo, WSL, Python or a .NET SDK. This page is both the design and the how-to.
Building the installer is in [Packaging](#packaging).

## What it installs, and where

| What | Where | Notes |
|---|---|---|
| `NavDeck.exe`: .NET 10 and the Windows App SDK, self-contained | `%LOCALAPPDATA%\Programs\NavDeck\` | Per user, no admin rights. |
| `bridge\`: `bridge.py`, `navdeck_host\` and the other modules, `bridge.example.toml` | `…\NavDeck\bridge\` | Code only. No config, tokens or logs. |
| `deck\`: icons, fonts and the bundled layouts | `…\NavDeck\deck\` | Read-only templates. |
| `python\`: the Windows *embeddable* Python 3.14 with Pillow | `…\NavDeck\python\` | Only the host and the bridge use it. It is not on PATH and not registered. |
| `deck-app\navdeck.apk`: the deck app (Android, minSdk 10), prebuilt and signed | `…\NavDeck\deck-app\` | What "Install deck app" puts on a deck. |
| `VERSION` | `…\NavDeck\VERSION` | The installed version, e.g. `1.0.0+1a2b3c4d5e`. |
| Start menu shortcut **NavDeck** | Start menu (per user) | |
| *Start with Windows* (optional; checked by default) | HKCU `…\CurrentVersion\Run`, value `NavDeck` = `"<install>\NavDeck.exe" --tray` | It is the same value the app's Settings switch changes. |
| Uninstaller | Apps & features ("NavDeck") | HKCU registration. No admin needed. |

**Your data never lives in the install folder:**

| Data | Where |
|---|---|
| Bridge config: `bridge.toml`, `bridge.local.toml`, `decks.json` | `%APPDATA%\NavDeck\` |
| Your layouts | `%APPDATA%\NavDeck\layouts\` (the first run copies the bundled ones there) |
| App settings: `settings.json`, `winui.json` | `%APPDATA%\NavDeck\` (as before) |
| Home Assistant token | `%LOCALAPPDATA%\NavDeck\ha_token` by default (the path is `homeassistant.token_file`). It stays local, not roaming, and is encrypted for your Windows account (DPAPI, `bridge/dpapi.py`): a copy of the file is useless on another PC or account. An older plain-text file still works and is encrypted the next time NavDeck starts. |
| Logs, `status.json`, `api.json`, history, the device lock | `%LOCALAPPDATA%\NavDeck\` |

The **uninstaller removes the program folder, the shortcut and the Run value only if it
points at this install**. It keeps `%APPDATA%\NavDeck` and `%LOCALAPPDATA%\NavDeck` (config,
layouts, token, logs), so a reinstall picks up where you left off. Delete those two folders by
hand to remove everything.

**Upgrade in place:** run a newer setup. It has the same AppId, so it uses the same folder and
Apps & features entry. It closes a NavDeck running *from that folder* first (Restart Manager,
which goes by path, so a dev copy elsewhere keeps running; the app treats that close as "not a
Windows shutdown", so *switch the deck off at shutdown* doesn't fire) and replaces the files.
Files that were in the old version but not in the new one are removed (`[InstallDelete]`
clears `bridge\`, `python\`, `deck\` and `deck-app\` before copying). Your data is untouched.
Start NavDeck again afterwards (the setup offers it; a silent setup doesn't).

## Requirements on the PC

- **adb** (Android platform-tools). It is **not bundled**: platform-tools are distributed by
  Google under the *Android Software Development Kit License Agreement*, which does not allow
  redistributing the SDK. adb's source is Apache 2.0, but the binaries Google ships come with
  the SDK licence. Get it in one of these ways:
  - let the installer do it (below), or
  - `winget install Google.PlatformTools` (it ends up on PATH), or
  - download *SDK Platform-Tools for Windows* from developer.android.com and unzip it anywhere.

  **The installer offers it (J4).** When adb isn't found *and* winget is there, the Tasks page
  shows a checked box: *Install Android connection tools (adb) with winget*, with one line
  saying they're Google's SDK Platform-Tools and installing them means accepting Google's
  licence terms. Ticked, the setup runs, per user and without admin,

  ```powershell
  winget install --id Google.PlatformTools --exact --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity
  ```

  at the end of the install (winget's own window shows its progress). Unticked, it doesn't.
  The box isn't shown when adb is already there or winget is missing. A **silent** setup
  runs winget only when you name the task (`/TASKS="autostart,installadb"` or
  `/MERGETASKS="installadb"`): without a box there's no consent. The choice is remembered for
  upgrades (`UsePreviousTasks`).

  If adb still isn't there at the end (no winget, box unticked, or winget failed), the finish
  page says so with a link to Google's
  [Platform-Tools download](https://developer.android.com/tools/releases/platform-tools)
  (and, with winget, the command above). There is no pop-up.

  The app finds adb on PATH, in the Android SDK (`%LOCALAPPDATA%\Android\Sdk\platform-tools`)
  and in winget's package folder (`%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools_*`),
  every time it starts, so the NavDeck the setup launches finds what winget just installed.
  If it finds none, Setup and Settings › Advanced say so and how to get it. **Settings ›
  Advanced › adb** takes a full path to `adb.exe` (this sets `[bridge] adb_path` in
  `bridge.toml`).
- A USB cable to each deck, with USB debugging on (see [adding-a-device.md](adding-a-device.md)).

## Network: loopback only, so no firewall prompt (J25)

Windows Defender Firewall asks "Allow access?" the first time a program *listens* on a
non-loopback address. NavDeck never does, so a fresh install's first run shows no prompt:

| Listener | Address | Why it stays on loopback |
|---|---|---|
| Host API (`navdeck_host`, the app talks to it) | `127.0.0.1:<random>` | `ApiServer` binds `127.0.0.1`; it also refuses a `Host` header other than `127.0.0.1`/`localhost` (DNS rebinding). |
| Deck link (`[devices.*] port`, e.g. 7070) and the camera stream | `127.0.0.1:<port>` (adb forward) | `adb forward tcp:<port>` / `tcp:0` binds on localhost. The bridge never passes `adb -a` or sets `ADB_SERVER_SOCKET`. |
| adb server | `127.0.0.1:5037` | adb's default (same reason). |
| The WinUI app | none | It's only a client of the host API. |
| Home Assistant discovery (J6, `navdeck_host/mdns.py`) | a LAN adapter's address, port 0 (ephemeral), UDP | Not a listener: one mDNS query with the unicast-response bit, and only its answers come back to that socket. Checked: a never-seen `python.exe` running it got no prompt and no rule. The test allows exactly this socket. |

Everything else is outgoing (Home Assistant, a camera's source), which the firewall doesn't
prompt for. `bridge/tests/test_loopback.py` pins this: the host API's bound address, a static
sweep of every `bind`/server in the shipped Python for a non-loopback or wildcard address, no
`adb -a`, and no listener types in the app's C#.

To check a running install: `Get-NetTCPConnection -State Listen -OwningProcess <pid>` for
NavDeck's `python.exe` and `adb.exe` shows only `127.0.0.1` (and adb's `::1` if IPv6 is on).

## Camera overlay: extra libraries, fetched on first use

The camera overlay ([layouts.md](layouts.md) "Cameras") pulls a camera's live stream from
Home Assistant over **WebRTC** and decodes its H.264 on the PC. That needs two Python
packages the bridge otherwise doesn't: **aiortc** (WebRTC) and **PyAV** (FFmpeg's decoders),
plus their dependencies, 13 wheels, ~33 MB download, ~85 MB unpacked.

**Choice and why.** Three ways were looked at (2026-12-01):

1. **go2rtc's own RTSP/MJPEG endpoints.** HA's WebRTC does run through go2rtc, but the one
   built into HA Core listens on HA's localhost only; reaching it would need a go2rtc add-on
   or a config change in HA, and NavDeck never changes HA. Not used.
2. **An ffmpeg the user installs** (found like adb). ffmpeg can't do HA's WebRTC signalling,
   so it could only read HA's HLS (13–27 s behind: useless for "who just walked in") or the
   camera's own RTSP (needs the camera's password in NavDeck). Not used.
3. **pip wheels: aiortc + PyAV.** WebRTC through HA's normal `camera/webrtc/offer` with the
   token the bridge already has, ~1 s behind real time. **Chosen.**

**Not bundled, fetched instead.** PyAV's Windows wheels contain an FFmpeg built with
libx264/libx265, i.e. under the **GPL**. Shipping it inside the Apache-2.0 installer would
oblige us to ship (or offer) the matching FFmpeg/x264/x265 source with every installer. So
the installer stays as it is, and NavDeck downloads the wheels straight from PyPI
(files.pythonhosted.org), exactly as pip would. **In the Windows app by itself, once a deck
needs it** (J23): when an enabled deck's layout has a camera that your Home Assistant knows, the
host downloads it in the background (about 34 MB, once), and tries again later when that fails. A
PC without cameras on its decks never downloads it. *Layouts › Cameras* says what it is, names
the licences, shows the progress and has a button to download it sooner. The host does this, not
its bridge (which it starts with `NAVDECK_CAMERA_LIBS_ASK=1`). A bridge run by hand still fetches the first time a layout has a
`[camera.*]` table:

- the wheel list, URLs and SHA-256 are pinned in `bridge/camdeps.py` (the same pins as
  `bridge/requirements-camera.txt`); a file with another hash is deleted, never imported;
- wheels are unpacked (no pip, no build step) into
  `%LOCALAPPDATA%\NavDeck\pylibs\camera-<pins>\`, the bundled Python itself isn't changed,
  and a new pin set goes into a new folder;
- by hand: `python bridge.py camera-libs` (fetches if needed and says where they are);
- a Python that already has `aiortc` and `av` (e.g. a dev checkout after
  `pip install --require-hashes -r bridge/requirements-camera.txt`) uses those instead.

The pins are for CPython 3.14 on 64-bit Windows (the bundled Python). Licences: aiortc,
aioice, PyAV, pylibsrtp, pycparser BSD-3-Clause; cryptography Apache-2.0/BSD; pyOpenSSL,
google-crc32c Apache-2.0; cffi MIT-0; pyee, ifaddr MIT; dnspython ISC; typing_extensions
PSF-2.0; FFmpeg inside PyAV GPL-2.0-or-later (see NOTICE). Without the libraries (offline on
first use, or another Python) the bridge logs "camera overlay unavailable" with what to do,
and everything else keeps working.

## First run, config and migration

The host (`navdeck_host`) resolves the bridge config, in this order:

1. **Settings › Advanced › Bridge config**, when set (unchanged).
2. **`%APPDATA%\NavDeck\bridge.toml`**, when it exists.
3. **Migration from a checkout.** If there is no user config yet, but a `bridge.toml` (or a
   legacy `actions.toml`) sits next to `bridge.py`, the host **copies** it to
   `%APPDATA%\NavDeck\`, with `bridge.local.toml` and `decks.json`. Then:
   - it copies the layout library (`deck\layouts\*.toml`) to `%APPDATA%\NavDeck\layouts\`
     and sets `[bridge] layouts_dir = "layouts"`, unless the config already names a
     `layouts_dir`. In that case a relative path is made absolute;
   - it makes relative `token_file` and `decks_file` paths absolute, so they still point at the
     same files;
   - it leaves the originals in place, and writes nothing into the checkout.

   If the copy fails, the host uses the checkout's files and logs why (the repo fallback for
   dev runs).
4. **A fresh install:** it creates `%APPDATA%\NavDeck\bridge.toml` from
   `bridge.example.toml`, with `token_file` set to `%LOCALAPPDATA%\NavDeck\ha_token` and
   `layouts_dir = "layouts"`, and copies the bundled layouts there. Setup then asks for the
   Home Assistant address and token.

`bridge.py` run by hand follows the same order without migrating: `-c` if given, else
`%APPDATA%\NavDeck\bridge.toml`, else `bridge.toml` next to it. `NAVDECK_CONFIG_DIR`
overrides `%APPDATA%\NavDeck` (tests, side-by-side installs).

The repo keeps **`bridge/bridge.example.toml`** with placeholder values. The real
`bridge/bridge.toml` is **no longer tracked** (git-ignored). It held a personal Home Assistant
URL, which is still in older commits of the git history.

## The deck app (APK)

- The installer ships `deck-app\navdeck.apk`, built and signed at packaging time in WSL (see
  below; a GitHub Release builds it on a Linux runner, see [Releases](#releases-github)). Its
  build stamp (`assets/build.txt`: version + commit + time) is what the app compares a deck's
  build with. Its `versionName` is `VERSION`; its `versionCode` stays 1 on purpose, because
  `pm install -r` refuses a lower versionCode and a deck must be able to take an older build.
- **Reinstall** (the deck card's ⋯ menu; `POST /v1/deck/install`, `bridge.py install-apk`):
  - in an **installed copy** (no checkout), it always installs the bundled APK and never
    builds (`--no-build --apk <install>\deck-app\navdeck.apk`). The dialog hides the "build"
    choice;
  - in a **checkout** (`bridge\..\.git` and `apps\android\build.sh` exist), it builds in WSL
    as before. "Install the APK that's already built" installs `[install] apk`, else the
    bundled APK, else build.sh's default output (`deckapp-build\navdeck.apk` next to the
    checkout). If your build.env points `OUT` elsewhere, set `[install] apk` to match.
- **Decks update themselves (J16)**: a deck whose hello reports an older build than the
  bundled APK's stamp (build time, `deckapp.is_older`) gets it installed at a quiet moment:
  right after it connects, or after a minute without input, never during a camera window, a
  voice question or a notification (`navdeck_host/autoupdate.py`). It holds the device lock,
  logs one History line ("Office updated to 1.2.0"), retries with backoff and notifies (with
  Retry) only after three failures in a row, or at once when the deck comes back on its old
  build. Disabled decks (`enabled = false`) are left alone. In a **checkout** it uses
  `[install] apk` if set, else build.sh's output `../deckapp-build/navdeck.apk`, and without
  `[install] apk` it also builds that APK itself in WSL when git `main` moves on (once per
  commit, never while the device lock is taken; docs/user-journey.md J16).
  `[install] auto_update = false` turns it off. There's no "out of date" notification any
  more. While a build or update is due the deck's Version row says "updating…"; only a
  checkout that doesn't build (a pinned `[install] apk`, auto-update off, another branch
  checked out) still shows "not the current version" there (compared with git `main`).
- **Device lock**: in a checkout it is still `<main checkout>\.git\navdeck-device.lock`
  (shared with people and scripts working by hand). Without git it is
  `%LOCALAPPDATA%\NavDeck\navdeck-device.lock`.
- The signing key: an Android upgrade (`pm install -r`) only works when the new APK is signed
  with the same key as the installed one. Released installers carry an APK signed with the
  release key (see "Releases" below); a local `package.ps1` build uses your own key, so a
  deck that switches between the two needs its app replaced once. NavDeck does that from the
  PC when the user agrees ("Changing keys" below). No key is in the repo.

## Choice of installer tool: Inno Setup 6

| | Inno Setup 6 | WiX v5 (MSI) | MSIX |
|---|---|---|---|
| Per-user, no admin | `PrivilegesRequired=lowest`, `{autopf}` = `%LOCALAPPDATA%\Programs` | Possible (`Scope="perUser"`), but per-user MSIs with ~1,000 files need HKCU key paths per component and fight ICE rules | Yes |
| Optional autostart checkbox, "launch now" | `[Tasks]`, `[Run]`: a few lines | Needs custom WixUI dialogs | No Run key. Needs a `StartupTask` extension and package identity |
| Close the running app on upgrade | Restart Manager + `AppMutex` | Restart Manager | Yes |
| Signing | Optional (unsigned works, with a SmartScreen prompt) | Optional | **Required**: the PC must trust the certificate. Not workable for an unsigned open-source app |
| The app as built today (unpackaged WinUI 3, self-contained, starts a Python child that writes to `%APPDATA%`) | Fits as is | Fits | Needs package identity changes; file-system virtualisation of `%APPDATA%` writes from the Python child; no free-form child processes from the install dir in all cases |
| Build tool | `ISCC.exe` (free, `winget install JRSoftware.InnoSetup`) | `dotnet tool install wix` | Windows SDK `makeappx` |

Inno Setup wins on fit and effort: one `.iss` file, LZMA2 compression (≈180 MB of files
become a ≈60 MB setup), per-user with no admin, an uninstaller in Apps & features, and
upgrades in place. MSIX is out because of signing and the unpackaged app model. WiX would work
but is more code for less.

## Packaging

`apps/windows/package.ps1` makes `dist\NavDeck-Setup-<version>.exe`:

1. **Version**: `VERSION` (repo root, e.g. `1.0.0`) plus the git short SHA (`-dirty` if
   tracked files changed) → `1.0.0+1a2b3c4d5e`. It is passed to `dotnet publish`
   (`Version`, `InformationalVersion`) and to the installer, written to `<install>\VERSION`,
   and shown in Settings › Advanced › About.
2. **App**: `dotnet publish` of `NavDeck.App` (Release, `win-x64`, self-contained, Windows App
   SDK self-contained, already trimmed to ≈180 MB) to `dist\stage\`, then `bridge\` and
   `deck\` as `tools/package.ps1` did (code only, never config, logs or tests).
3. **Python**: downloads `python-3.14.10-embed-amd64.zip` (python.org) and
   `pillow-13.0.0-cp314-cp314-win_amd64.whl` (PyPI), checks both against **pinned SHA-256
   hashes** (in the script), unzips them to `stage\python\` and `stage\python\Lib\site-packages\`,
   and writes `python314._pth` with `..\bridge` on the path. Downloads are cached in
   `dist\cache\`.
4. **APK**: `wsl -d Debian -- sh apps/android/build.sh` with `OUT=dist/apk` and the stamp's
   `BUILD_COMMIT` → `stage\deck-app\navdeck.apk`. `-Apk <file>` uses a prebuilt APK instead,
   and `-SkipApk` leaves it out (CI). The keystore comes from build.sh's usual sources (below).
5. **Installer**: `ISCC.exe apps\windows\installer\NavDeck.iss` (from PATH, the usual
   Inno Setup folders, or `-Iscc <path>`). Without ISCC it stops after the stage
   (`-NoInstaller` does that on purpose).

`apps/android/build.sh` has no personal defaults any more:

- `OUT`: the build folder. The default is `<repo>/../deckapp-build`, next to the checkout, so
  Windows can read it under `/mnt/c/...`.
- `KEYSTORE`: the signing key. The default is `~/.config/navdeck/debug.keystore` in WSL.
- Both can be set in `~/.config/navdeck/build.env` (WSL), which build.sh sources first (also
  when the app builds). Example:
  `KEYSTORE=/mnt/c/Users/you/keys/navdeck.keystore`.
- A missing keystore stops the build with the `keytool` command that makes one. A new key
  can't upgrade decks that run an app signed with another key: replace the app once ("Changing
  keys" below), or `bridge.py install-apk --replace`.

`bridge.py install-apk` keeps `[install] apk` (`--no-build`). Its default is now the bundled
APK, else build.sh's default output.

**CI** (`.github/workflows/ci.yml`, job *Windows package*): runs `package.ps1 -SkipApk
-NoInstaller` (publish, fetch and verify Python + Pillow, stage), then starts the staged
host on the bundled Python and checks that it answers `/v1/health`. No secrets, no keystore,
no WSL. The full build (APK + installer) is the release workflow, below.

The installer's publisher, support and update links point at `-RepoUrl`, by default the git
remote `origin` (the release workflow passes its own repository), so a fork or a fresh public
copy links to itself.

## Releases (GitHub)

`.github/workflows/release.yml` builds and publishes a GitHub Release. It works in whatever
repository it runs in (`github.repository`, the built-in `GITHUB_TOKEN`); a fork only needs
its own secret and variable.

### Versioning

One number, `VERSION` at the repo root (`1.2.3`, plain semver, no suffix):

| Where | Shows |
|---|---|
| Git tag | `v1.2.3`, which must equal `VERSION` (the workflow refuses a mismatch) |
| The app (Settings › Advanced › About), `<install>\VERSION`, the exe's file version | `1.2.3+<commit>` (package.ps1) |
| Installer | `NavDeck-Setup-1.2.3.exe`, Apps & features "1.2.3" |
| Deck app | `versionName` 1.2.3; `assets/build.txt` `version=1.2.3`, `commit=<commit>`, `time=…` |

The commit is the same 10-character short SHA in all three builds, so a deck's build stamp
matches the installer's bundled APK.

### What a run does

| Trigger | Mode |
|---|---|
| push a tag `v*` | **publish**: the tag must equal `VERSION`, the signing secret and variable must be set |
| *Run workflow* (`workflow_dispatch`), or push a branch `release-dryrun/<anything>` | **dry run**: everything is built, nothing is published; the files land in the run's `release-dryrun` artifact (7 days) |

Jobs:

1. **Version** (Linux): reads `VERSION`, checks the tag, picks publish or dry run.
2. **Deck app** (Linux): option (a) of the design, the same toolchain as
   [apps/android/README.md](../apps/android/README.md) (Debian `aapt` + `apksigner`, d8 from
   `r8.jar` 8.5.35 and the API 15 `android.jar`, both pinned by SHA-256), running
   `apps/android/build.sh` itself. The keystore comes from the secret, is written to
   `$RUNNER_TEMP` (mode 600) and deleted in an `always()` step. Then the signer's certificate
   SHA-256 is compared with the `NAVDECK_APK_CERT_SHA256` variable: a release signed with any
   other key fails here, because decks would refuse it (`pm install -r`). A dry run without the
   secret signs with a throwaway key and says so.
3. **App + installer** (Windows): `package.ps1 -Version <VERSION> -Apk <that APK> -RepoUrl
   <this repo>` (publish, embeddable Python + Pillow by pinned hash, Inno Setup from the runner
   image or Chocolatey), then the staged host's smoke test on the bundled Python.
4. **Publish** (Linux): `SHA256SUMS.txt` for the installer and the APK, notes from
   `.github/scripts/release-notes.sh` (download line, the SmartScreen note, the commits since
   the previous `v*` tag, the checksums), then `gh release create v<VERSION> --verify-tag`
   with `NavDeck-Setup-<VERSION>.exe`, `navdeck.apk` and `SHA256SUMS.txt`. The only job with
   `contents: write`.

The APK is attached too, for people who sideload it by hand; NavDeck itself installs the copy
inside the installer.

### One-time setup: the release key as a secret

Releases are signed by the workflow only, with the **release key**: a keystore that lives in the
repository's Actions secrets and nowhere on a maintainer's PC. Cutting a release needs write
access to the repo and nothing else, so any maintainer can do it.

The repository owner creates the key once. Run in PowerShell, with `gh` signed in and
`<owner>/<repo>` the repository that publishes; it needs a WSL distribution with a JDK
(`keytool`), here `Debian`. It writes the keystore to your Windows user folder as
`navdeck-release.keystore` and uploads it:

```powershell
wsl -d Debian -u root --exec sh -c 'K=/mnt/c/Users/<you>/navdeck-release.keystore; test -f $K || keytool -genkeypair -keystore $K -storetype PKCS12 -storepass android -keypass android -alias navdeck -keyalg RSA -keysize 4096 -validity 10000 -dname CN=NavDeck 1>&2; base64 -w0 $K' | gh secret set NAVDECK_KEYSTORE_B64 --repo <owner>/<repo>
```

Then pin its certificate (a hash of the *public* certificate, so a variable, not a secret):

```powershell
wsl -d Debian -u root --exec sh -c 'keytool -list -v -keystore /mnt/c/Users/<you>/navdeck-release.keystore -storepass android | grep -m1 SHA256: | sed s/.*SHA256://' | gh variable set NAVDECK_APK_CERT_SHA256 --repo <owner>/<repo>
```

(`--exec` and no double quotes inside: PowerShell would otherwise mangle the quoting.)

Then move `navdeck-release.keystore` from your user folder into a password manager or another
safe place outside GitHub, and delete it from the PC. A secret can't be read back: if the repo
loses the secret, that backup is the only way to keep updating installed decks.

- **Never replace the release key** once a release is out: Android only updates an app signed
  with the same key (`pm install -r`), so a new key means every deck's app has to be replaced
  once (below). The `NAVDECK_APK_CERT_SHA256` check stops a release signed with any other key.
- **Developers don't need the release key.** `apps/android/build.sh` signs local builds with
  your own debug key (`~/.config/navdeck/debug.keystore` in WSL). A test deck that runs your
  build and later a release needs its app replaced once in between, which is normal for
  Android development.
- The key uses build.sh's default password `android`, so no password secret is needed. For a
  key with a real password, also set `NAVDECK_KEYSTORE_PASS` (and `NAVDECK_KEY_PASS`,
  `NAVDECK_KEY_ALIAS` if they differ); build.sh hands passwords to `apksigner` through the
  environment (`env:`), never on its command line.
- GitHub masks secrets in logs, the workflow never echoes them, and it doesn't run on pull
  requests, so a fork's PR can't reach them. Anyone with write access to the repo's workflows
  can, so keep that list short. Optional hardening: move the secret into an environment
  limited to `v*` tags (then dry runs sign with the throwaway key).
- If the repository moves (to an organization, say), set the same secret and variable there
  from the backup.

### Changing keys: a deck whose app has another key

A deck that runs an app signed with another key (a developer's debug key, or the key NavDeck
used before 1.0.0) can't be updated: `pm install -r` fails with
`INSTALL_FAILED_UPDATE_INCOMPATIBLE` (or `INCONSISTENT_CERTIFICATES`). The fix is to uninstall
the app first, and NavDeck does it from the PC, because a TomTom sat-nav has no way to
uninstall an app on the device itself (only `adb uninstall com.navdeck` over its USB network).

- **Add a deck** and the deck's **Reinstall** (its ⋯ menu) recognise the failure, say so in
  words (`ob_add_fail_signature`) and offer **Remove the old app and install**. Its
  confirmation says that the deck's app is replaced and that layouts and settings, which live
  on the PC, are kept.
- On confirm the app runs `POST deck/install {replace: true}`: under the device lock the host
  runs `adb uninstall com.navdeck`, then installs and starts the APK as usual and waits for the
  hello. "Nothing to uninstall" is fine; any other uninstall failure stops before the install.
- **A full setup survives it.** The uninstall resets the one full-setup step that lives in the
  app, `boot_start` (the `pm enable` of its boot receiver, per install). For a deck whose
  config says `setup = "full"`, the host switches it on again right after the install
  (`setupmode.reapply_after_replace`). If that doesn't take, the deck is recorded as simple, so
  its menu offers "Set up fully…" again, and the app tells the user to run it. The other steps
  live outside the app (the boot screen's file, switching off from the PC) and stay.
- Auto-update never replaces an app by itself: on this error it stops after the first try (a
  retry can't help) and its notification points to Reinstall.
- From a checkout: `bridge.py install-apk --replace` does the uninstall too, but not the full
  setup step; run "Set up fully…" again afterwards.

### Cutting a release

1. Set `VERSION` (e.g. `1.0.1`), commit, push `main`.
2. Optional: a dry run (*Actions › Release › Run workflow*), and look at the artifact.
3. Tag the commit and push the tag:

   ```powershell
   git tag -a v1.0.1 -m "NavDeck 1.0.1"
   ```

   ```powershell
   git push origin v1.0.1
   ```

4. The run publishes the release. The README's **Download** link
   (`releases/latest`) points at it at once. If a run fails, fix it, delete the tag
   (`git push origin :v1.0.1`, `git tag -d v1.0.1`) and tag again.

The installer isn't code-signed (J2, a cost decision), so SmartScreen warns; the README and
the release notes say "More info → Run anyway".

### The repository's name: `REPOSITORY`

`REPOSITORY` at the repo root holds `owner/name` of the GitHub repository whose releases are
NavDeck's. It is the one place to change when the repository moves or is renamed:

- the app's update check (below) gets it stamped at build time (`Directory.Build.targets`,
  assembly metadata `NavDeckRepo`);
- `package.ps1` uses it when no `-RepoUrl` is given, and passes it to the app build and to
  `NavDeck.iss` (publisher and support links), which reads the file itself when compiled by hand;
- the release workflow passes its own `github.repository` instead, so a fork's build always
  points at the fork.

Not covered by it (plain data files that can't read it): the layout schema URL in
`bridge/layouts.py` (`SCHEMA_URL`), `docs/layout-schema.json` (`$id`), the `#:schema` line of
`deck/layouts/example.toml` and the test fixtures. Search for the old name when moving.

**Before the first release, set it.** It holds the placeholder `owner/navdeck` until then; put
the real `owner/name` there and in the files listed under "Not covered by it" above
(`git grep -n owner/navdeck` finds every one).

### Updates of NavDeck itself (J15)

The app checks `https://api.github.com/repos/<REPOSITORY>/releases/latest` about 30 seconds
after it starts and then once a day (`apps/windows/src/NavDeck.Core/Updates.cs`,
`NavDeck.App/UpdateService.cs`). *Settings › General › Check for updates automatically* turns
the automatic check off (on by default; `update_check` in `%APPDATA%\NavDeck\winui.json`);
**Check now** works either way. Nothing else is sent: one unauthenticated GET, with the
user agent `NavDeck/<version>`.

- **What counts as newer:** the tag `v<major>.<minor>.<patch>` against the app's stamped
  version, as numbers. Drafts and pre-releases are skipped. A developer build never checks:
  a plain `dotnet build` (version 0.0.0), a `-dirty` build or one without a commit.
- **Quiet:** offline, rate limited (GitHub allows 60 calls an hour per address), no release
  yet (404) or a release without an installer: nothing is shown; *Check now* says it in a line.
- **Found:** the Overview shows "NavDeck 1.2.0 is available" with **Update** and **What's new**
  (the release page), and one notification per version.
- **Update:** downloads `NavDeck-Setup-<version>.exe` to `%LOCALAPPDATA%\NavDeck\updates`, only
  from `https://github.com/<REPOSITORY>/releases/download/…`, with a progress bar. It's checked
  against the asset's SHA-256 (GitHub's asset `digest`, else the release's `SHA256SUMS.txt`); a
  release with neither, or a file that doesn't match, is never run. Then NavDeck runs it with
  `/SILENT /SUPPRESSMSGBOXES /NORESTART /NAVDECKUPDATE=1` and quits. The installer shows only a
  progress window, keeps the tasks of the last install, closes anything left running from its
  folder (Restart Manager) and, because of `/NAVDECKUPDATE=1`, starts NavDeck again at the end.
  The decks reconnect by themselves, and update their own app if the new installer carries a
  newer one (J16).
- **Not checked:** who built the file. The checksum comes from the same GitHub release, so it
  catches a broken or swapped download, not a compromised repository. Code signing (J2) would.
- **Testing without a release:** a Debug build started with `NAVDECK_UPDATE_FAKE=1.2.0`
  pretends to be 1.0.0 with 1.2.0 available (no network); its **Update** fails on purpose after
  a short fake download, to show the error and *Try again*.

## Testing a build side by side with a running NavDeck

```powershell
dist\NavDeck-Setup-1.0.0.exe /CURRENTUSER /DIR="C:\scratch\NavDeckTest" /TASKS="" /SILENT
```

Then start it with its own instance key and data folders, so it never touches the running
app, its autostart or `%APPDATA%\NavDeck`:

```powershell
$env:NAVDECK_INSTANCE = "test"; $env:NAVDECK_CONFIG_DIR = "C:\scratch\cfg"; $env:LOCALAPPDATA = "C:\scratch\local"; & "C:\scratch\NavDeckTest\NavDeck.exe"
```

With `NAVDECK_INSTANCE` set, the app leaves Start with Windows alone. `NAVDECK_CONFIG_DIR`
moves `%APPDATA%\NavDeck`, and `LOCALAPPDATA` moves the runtime folder (logs, `api.json`,
`status.json`). Keep the test config's decks on serials and ports the running bridge doesn't
use. A fake serial is fine.

### Testing the installer's adb task (J4)

This PC probably has adb already, so the box wouldn't show. `NavDeck.iss` has test-only
defines (never set in package.ps1 or the release workflow):

- `/DTestBuild`: another AppId, so a test install never shares the real one's Apps &
  features entry or upgrade path.
- `/DTestAdbMissing=<file>`: adb counts as found only once `<file>` exists.
- `/DTestWinget=<file>`: runs `<file>` instead of winget. A `.cmd` that logs `%*` and creates
  the `TestAdbMissing` file stands in for a real install.

```powershell
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" /DTestBuild /DTestAdbMissing=C:\scratch\adb.marker /DTestWinget=C:\scratch\winget-stub.cmd /DAppVersion=1.0.0 /DStageDir=<repo>\dist\stage\NavDeck /DOutputDir=C:\scratch\setup <repo>\apps\windows\installer\NavDeck.iss
```

Pass the `.iss` as an absolute path: ISCC resolves a relative one against the current folder,
which may be another checkout. Install with `/DIR` in a scratch folder and `/TASKS` without
`autostart` (so the real Run value is never written), then uninstall with
`<dir>\unins000.exe /VERYSILENT`. The setup log (`/LOG=<file>`) says
`adb not found: finish page links to the Platform-Tools download` when the finish-page note shows.

## Switching an existing (dev-folder) NavDeck to the installed one

1. Quit the dev NavDeck (tray › Quit). This stops its host and bridge.
2. Run `NavDeck-Setup-<version>.exe`. Leave *Start with Windows* checked: it re-points the
   `NavDeck` Run value at `%LOCALAPPDATA%\Programs\NavDeck\NavDeck.exe --tray`. The app does
   the same at startup for an existing entry.
3. Migrate the config **before** the first start of the installed copy. An installed copy
   has no checkout next to it, so it can't migrate by itself, and on a first start without
   `%APPDATA%\NavDeck\bridge.toml` it would create a fresh one from the example. Either:
   - run the migration from the checkout (it does nothing if `%APPDATA%\NavDeck\bridge.toml`
     already exists):

     ```powershell
     python bridge\bridge.py migrate-config
     ```

   - **or** start the dev build once after updating the checkout (its host migrates), quit it,
     then start the installed one.
4. The token file path in the config is kept (e.g. `~/.config/navdeck/ha_token`), so
   Home Assistant keeps working.
5. Check Overview: the decks connect, and Settings › Advanced shows the installed version and
   adb.
