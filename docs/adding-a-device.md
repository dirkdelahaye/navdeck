# Adding a device

Every NavDeck deck is an Android device running the same app, [`apps/android/`](../apps/android/)
(`com.navdeck`, one APK). Adding a device means: get adb to it, install the app, give the bridge a
`[devices.<id>]` table, and deploy a layout. No code changes, unless the device has a quirk the
bridge or the app doesn't handle yet (then see "When something is device-specific" below).

## What a device needs

| Needs | Why |
|---|---|
| **Android 2.3 (API 10) or newer** | The APK's `minSdkVersion` is 10. Tested on 2.3.3 (HTC Desire Z) and 4.0.3 (TomTom GO 5000). |
| **adb over USB** | The bridge reaches the deck app with `adb forward tcp:<port> tcp:7070`, installs it with `bridge.py install-apk`, and reads/sets a few things over `adb shell`. USB debugging must be on and the PC's adb key accepted. Either a normal USB adb serial or adb over USB networking (`host:port`, like a TomTom sat-nav's RNDIS link, which the bridge and *Add a deck* `adb connect` by themselves). |
| **A touchscreen, landscape** | The app forces landscape and scales the grid to the screen; it reports what fits (`caps.max_rows`/`max_cols`, keys of at least 56 px) and the bridge refuses a layout that doesn't. |
| **Power from the USB cable** | A deck stays on all day. Battery state is reported to the PC (`power` reports, the Windows app shows it). |
| Root: **optional** | See the table below. Without root a deck runs "simple"; with root NavDeck offers a full setup (J31). |

Nice to have: a speaker (click and notification sounds, voice answers), a microphone (push-to-talk
through Home Assistant Assist), Ogg Vorbis playback (every Android has it; MP3 is not needed).

## What root adds, and other per-device differences

| Capability | Needs | TomTom GO 5000 (`bureau`) | HTC Desire Z (`desirez`) | A new device |
|---|---|---|---|---|
| The deck itself: layouts, touch, fly-outs, sounds, backlight dimming, battery reports, voice | nothing (a normal app) | yes | yes | yes |
| Switch it off from the PC (`bridge.py deck-off`, the Windows app at PC shutdown) | a **root** adb shell (`ACTION_REQUEST_SHUTDOWN` needs `android.permission.SHUTDOWN`) | yes (rooted) | no: skipped with one log line; use its power button | found out on first use: a non-root deck is reported as "can't be switched off from the PC" |
| Full setup (J31): starts with the device, switches off from the PC, the profile's extras (a NAV4 sat-nav: the NavDeck boot screen) | a **root** adb shell, and the user's yes | yes | no: simple (the app runs while connected, started when it connects) | offered when its adb shell is root (`devices.full_setup_for`) |
| Mic gain over adb (`mic_gain`) | a codec control the adb shell can set (`alsa_amixer`, the GO 5000's `TT Mic Gain`) | `48` (from `[voice] mic_gain`; at 0 the mic is nearly silent) | `-1` (leave it: no such control, its mic is fine) | leave it out or `-1`; a deck without `alsa_amixer` is noticed once and left alone anyway |
| Dismiss a stock overlay that steals the screen (`dismiss_overlays`) | adb `input keyevent` (no root) | `true` (TomTom's "Aangesloten op je computer" screen) | off | off. Only switch it on for a device with a known nameless full-screen overlay: it presses *back* whenever the focused window has no name. |
| Show over the lock screen, keep the screen on | nothing; decided by the app (`DeviceInfo.java`) | no (a PND: no keyguard, own sleep button) | yes | yes (every device but a TomTom sat-nav, NAV4 family) |
| Screenshots over adb | `screencap` (Android 4+), else the `framebuffer:` service | `screencap` | `adb exec-out` framebuffer (portrait, rotate it) | either |

Everything else is measured by the app and reported in its `hello` (`caps`, [protocol.md](protocol.md)):
screen size and density, the largest grid that fits, the sounds it has, its icons and languages,
and the device itself (`caps.device`: manufacturer, model, Android API level). Sounds fall back to
stock Android ones when a device lacks the defaults (`Sounds.java`).

## Steps

The Windows app's *Add a deck* does steps 1, 3, 4 and 5 for you (see [below](#adding-a-deck-from-the-windows-app)); these are the steps by hand.

1. **USB debugging.** On the device: Settings → (About → tap *Build number* 7× on newer Android)
   → Developer options → USB debugging on. Plug it in, accept the PC's key, and check:

   ```powershell
   adb devices -l
   ```

   Note its serial (the first column). Older phones may need the vendor's USB driver on Windows.
   On a device that sleeps when idle, keep it on the charger and set its screen timeout to the
   longest; the app keeps the screen on while it is in front.

2. **Write down what you find** (Android version, screen, root, quirks); an issue with those
   notes helps the next person with the same device.

3. **Add the deck to the bridge.** In `bridge/bridge.toml`, a table with a friendly name (letters,
   digits, `_`, `-`) and a host port no other deck uses:

   ```toml
   [devices.keuken]
   # Samsung Galaxy Tab 2 (Android 4.2, not rooted)
   port = 7072
   layout = "example"     # any layout in deck/layouts/, until a deploy says otherwise
   language = "nl"        # optional
   # mic_gain = -1        # optional, see the table above
   # dismiss_overlays = true   # optional, only for a known overlay
   ```

   The adb **serial goes in `bridge/bridge.local.toml`** (git-ignored, laid over `bridge.toml`
   table by table), not in the public repo:

   ```toml
   [devices.keuken]
   serial = "<serial from adb devices>"
   ```

   With more than one deck every deck needs a serial. `enabled = false` in `bridge.local.toml`
   keeps a deck in the config without ever reaching it (the Windows app's *Disable* does this).

4. **Install the app.** From `bridge/`, with the bridge running (the Windows app runs it), so the
   install can wait for the deck's `hello`:

   ```powershell
   python bridge.py install-apk --device keuken
   ```

   It takes the device lock, builds the APK in WSL (`apps/android/build.sh`; `--no-build`
   installs the last build), installs it with `pm install -r`, starts it and waits until the deck
   reports the new build. The bridge starts the app whenever the deck connects and it isn't
   running; only a deck in full setup (below) also starts it at boot (`BOOT_COMPLETED`).

5. **Pick a layout.** The app shows its built-in office layout until the bridge pushes the
   assigned one (it does so on every connection when they differ). To assign another:

   ```powershell
   python bridge.py layouts                       # the library, checked, and which deck uses what
   python bridge.py deploy example --device keuken
   ```

   or use the Windows app's Layouts page. A layout that doesn't fit the deck's screen is refused
   (`--force` pushes anyway). Layouts are described in [layouts.md](layouts.md).

6. **Check it.** The Windows app's Overview shows the deck with its link, Home Assistant state,
   battery and a mirror of its screen. On the deck, the traffic light right of the grid is green
   when the bridge and Home Assistant are both reachable (tap it for details).
   `adb logcat -s NavDeck` shows the app's side (`device …` and `build …` at start).

## When something is device-specific

Keep the generic parts generic and put the difference where it belongs:

- **Something the PC does differently per device:** a key in `[devices.<id>]` (parsed in
  `bridge.py`'s `parse_host` / `DeviceSpec`, tested in `bridge/tests/test_bridge.py`
  `DeviceCapabilityTests`), documented in the table above. Prefer detecting it at runtime (as
  `deck-off` and `mic_gain` already do) over a key the user has to know about.
- **Something the app does differently:** first ask whether it can be measured (screen, sounds and
  grid size are). If it really depends on the kind of device, decide it in
  [`DeviceInfo.java`](../apps/android/src/com/navdeck/DeviceInfo.java) (plain Java, host-tested);
  an API newer than 10 goes behind a version check in `Compat.java`, which the host tests audit.
  Something new the app can do goes in its `hello` `caps` so the bridge and the Windows app can
  tell decks apart.

## Adding a deck from the Windows app

The Windows app does steps 1, 3, 4 and 5 for you: **Overview › Add a deck**, or the setup
wizard's *Add the deck* step (docs/user-journey.md J7, J8). By hand (above) still works, and is
what a developer does for a device the app doesn't know yet.

1. **Prepare the device** (setup's *Prepare the device*): USB-debugging steps per Android
   version, and a live diagnosis from the host's `GET adb/diagnose`: no USB device, Windows
   sees an ADB interface without a driver (SetupAPI: USB class ff/42/01 with a device problem),
   only file transfer (USB debugging off), `unauthorized`, `offline`, too old, or ready.
2. **Choose the device** (`GET adb/devices`, docs/host-api.md): every device adb sees with its
   model, Android version (from the API level: some vendors put their own build number in
   `ro.build.version.release`), root, its screen when known, and which deck already has it.
   `unauthorized` says "tap Allow on the device"; Android older than 2.3 is refused. Root shows
   as a capability: "Root: yes, so NavDeck can switch it off from this PC".
3. **Name it.** The name is suggested from the model ("HTC Desire Z" → "Desire Z"); the config
   id is made from the name (`desire-z`), the name itself becomes the deck's display name.
4. **`POST decks`** writes `[devices.<id>]` (next free port from 7070, layout `example`, a
   known model's profile keys) to `bridge.toml`, the serial to `bridge.local.toml`, and
   restarts the bridge. A fresh install's serial-less placeholder deck (`deck`, from
   `userconfig.seed`) is replaced by the first real one, or adopts its device when it is
   already linked to it.
5. **Install** runs the existing install flow (`POST deck/install`, `build: false`: an installed
   NavDeck installs the deck app it carries, a checkout its last build), with a progress of
   saving → setting up the device → waiting for the hello → ready, and Android's install errors
   in words (storage full, an older app with another signature, …). An app signed with another
   key (a developer's debug key, the pre-1.0.0 key: `INSTALL_FAILED_UPDATE_INCOMPATIBLE`,
   `INCONSISTENT_CERTIFICATES`) gets **Remove the old app and install**: after the user
   confirms, the host runs `adb uninstall com.navdeck` under the device lock and installs again
   (`POST deck/install {replace: true}`). The device needs no way to uninstall apps itself (a
   TomTom sat-nav has none), and a deck in full setup gets its start with the device switched
   on again (see [install.md](install.md), "Changing keys").
6. **Full setup (J31), rooted devices only:** one question, "This device allows a full setup.
   Let NavDeck set it up?", with what that does on this device (from `GET decks/<name>/setup`).
   A yes runs `POST decks/<name>/setup {mode: "full"}`; "Not now" leaves it simple. Either way
   the layout comes next. Later, the deck card's ⋯ menu has "Set up fully…" or "Restore the
   original setup", and its details say which of the two it is.
7. **A layout**: the library with `example` preselected and a note that its entities are made
   up. J11 (a starter layout from the user's own Home Assistant) replaces this step.

## Two ways to run a deck (J31)

| | Simple | Full |
|---|---|---|
| Who | every deck; the only way without root | a rooted deck whose user said yes |
| The deck app | runs while the device is connected; the bridge starts it when the device connects and it isn't running (`bridge.AppStarter`) | the same, and it starts with the device (its `BootReceiver`, switched on with `pm enable com.navdeck/.BootReceiver`) |
| Switching off | the power button | also from the PC: "Turn off" on the deck card, and when Windows shuts down |
| On the device | nothing beyond the installed app | the profile's steps; on a NAV4 sat-nav also the NavDeck boot screen (the maker's original kept as `.orig` on the device) |
| Kept as | no `setup` key | `setup = "full"` in `[devices.<name>]` of `bridge.local.toml` (this PC) |

The steps live in `bridge/navdeck_host/fullsetup.py` (`STEPS`, each with `apply` and
`restore`), and the device profile names the ones its family gets (`devices.py`:
`GENERIC_FULL_SETUP` for any rooted device, a profile's `full_setup` for a known family). For
a new family: write its step (what it changes on the device, and how to put it back exactly
as it was; keep anything copyrighted, like a maker's boot screen, on the device only), add a
`fs_step_<id>` line to `bridge/i18n.py` in plain words, and list it in the profile. Respect the
device's limits: on a NAV4 sat-nav nothing may be executed
from `/data` (noexec) or written to `/system`, and its shell has no `cp`, `grep`, `head` or
`which`.

Rules (product owner, 2026-12-01):
- **Per family, never per model.** A profile and its steps cover a device family (`tomtom-nav4`,
  plain Android); one tested unit (the GO 5000) is just an example. Detect what a unit has
  (its screen size, which splash files exist, whether a mixer control like `TT Mic Gain`
  exists: `set_mic_gain` notices a missing one once and leaves it alone) instead of assuming.
- **Runtime files live in `bridge/profiles/<family>/`** (the NAV4 boot screens:
  `bridge/profiles/tomtom-nav4/splash/`, pointed to by the profile's `splash_dir`), shipped
  by `apps/windows/package.ps1`. Nothing NavDeck runs reads anything outside the
  shipped folders (`tests/test_fullsetup.py` checks it).

Why the app doesn't simply start at boot everywhere: J31 says a simple deck changes nothing on
the device beyond the app, and starting at boot is a choice the user makes with the full setup.
The receiver itself needs no root (any app may listen for `BOOT_COMPLETED`, and Android 3.1+
only delivers it to an app started once since its install, which the install does); switching
it on is done with the root shell during the full setup.

**Device profiles (J9) hook:** `navdeck_host/devices.py` `profile_for(info)` gets what the
probe read (manufacturer, model, device, boot animation, packages, serial) and returns extra
`[devices.<id>]` keys (and, J31, its full-setup steps: `full_setup_for(info)`) for a known
device family, or `None` for the generic path. Today it knows
TomTom's NAV4 sat-navs (profile `tomtom-nav4`, shown as "TomTom sat-nav": `dismiss_overlays =
true`, `mic_gain = 48`), recognised by family traits rather than one model. Such a sat-nav's adb runs over its USB
network link (RNDIS), so adb doesn't list it until `adb connect 169.254.255.1:5555`: the device
listing (`RndisDiscovery`) does that when Windows has a "Remote NDIS" adapter up with a
169.254.255.x address and adb doesn't list the sat-nav yet.

**A deck that skipped *Add a deck*** (a fresh config's `deck` links by itself when adb already
knows the device) is completed by the host: `self_setup` in `navdeck_host/onboarding.py`, from
the status poll. It writes the serial once it's certain which device it is, and the profile keys
the table doesn't have, to `bridge.local.toml`. A key that is there is never changed.

Still decided by hand: whether a deck goes in the shared `bridge.toml` at all (the app writes
the table there and only the serial in `bridge.local.toml`, as before), and `mic_gain` /
`dismiss_overlays` for a model without a profile (advanced settings with the defaults above).
