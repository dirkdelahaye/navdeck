# The deck app (`apps/android`)

`com.navdeck` is the deck: a normal, installed Android app that every NavDeck device runs. One
APK (minSdk 10, target 15) draws the layout the bridge pushed, handles touch, fly-outs, sounds,
push-to-talk and the backlight, and speaks [`docs/protocol.md`](../../docs/protocol.md) over an
`adb forward`ed TCP port. It needs no root; a few PC-side extras do (see
[`docs/adding-a-device.md`](../../docs/adding-a-device.md)).

Devices it runs on: the TomTom GO 5000 (Android 4.0.3, rooted) and the HTC Desire Z (Android
2.3.3, stock). Much of this README is the history of bringing it up on the GO 5000, the first
deck.

Per-device behaviour in the app is kept to a minimum: newer-than-API-10 calls go through
`Compat.java`, and the one "which kind of device is this" switch (phone window flags) through
`DeviceInfo.java`, which also reports the device in the `hello` (`caps.device`). Everything else
(screen size, density, sounds, grid limits) is measured at runtime and reported in `caps`.

## Toolchain (all free/standard tools, nothing device-specific, not in this repo)

Set up once, in WSL Debian:

```sh
apt-get install -y default-jdk-headless aapt apksigner
mkdir -p ~/dextools
curl -sL -o ~/dextools/r8.jar 'https://dl.google.com/dl/android/maven2/com/android/tools/r8/8.5.35/r8-8.5.35.jar'
curl -sL -o ~/dextools/android-4.0.1.2.jar 'https://repo1.maven.org/maven2/com/google/android/android/4.0.1.2/android-4.0.1.2.jar'
```

- `r8.jar` provides `d8`, Google's own DEX compiler (`com.android.tools.r8.D8`).
- `android-4.0.1.2.jar` is a **public-API-only compile-time stub** matching this device's Android
  4.0.3/API 15 closely (from Maven Central's `com.google.android:android` historical artifacts —
  used by e.g. Robolectric for the same purpose). It does **not** contain hidden/`@hide` APIs
  (tried `android.view.SurfaceControl` for a lower-level approach first; not present in the public
  jar, hence the Activity/View/Canvas approach instead).
- A debug signing key (self-signed, `keytool -genkeypair ...`) — **this old `PackageManager` only
  understands the v1/JAR signing scheme**: sign with
  `apksigner sign --v1-signing-enabled true --v2-signing-enabled false --v3-signing-enabled false`.

Per the project's convention, the actual keystore and any scratch build output stay outside this
repo (build.sh: `OUT`, `KEYSTORE`, or `~/.config/navdeck/build.env` in WSL) — only the real source
(`MainActivity.java`, `Bridge.java`, `DeckLayout.java`, `Json.java`, `AndroidManifest.xml`), the
host tests in `test/` and this doc are tracked here.

## Layouts (pushed by the bridge)

The app no longer hardcodes its screen. It draws whatever layout the bridge deployed
([`docs/layouts.md`](../../docs/layouts.md), protocol v3 in [`docs/protocol.md`](../../docs/protocol.md)):

- On every bridge connection it first sends a `hello`: the layout id/rev it shows, plus its
  capabilities (screen size, density, the largest grid with keys of at least 56 px, key styles,
  pickers, the icon names in `assets/icons/`, and `en`/`nl` for its own text).
- A `layout` message is parsed and checked by `DeckLayout` (plain Java, with the tiny `Json`
  parser), written atomically to `files/layout.json`, swapped in on the UI thread, and answered
  with `layout_ack` (or `ok:false` + the reason, keeping the old layout).
- On start it loads `files/layout.json`; without one (fresh install) it shows
  `DeckLayout.builtin()`, a frozen Dutch copy of the original office layout, with an empty id so
  the bridge pushes the real one on first connect. While no bridge is linked it draws a
  "Wacht op pc" / "Waiting for PC" panel (a monitor, a blinking dot) over the grid and ignores
  touches: at once from the start (a booting deck doesn't look broken), 3 s after a later drop
  (docs/protocol.md "Waiting for the PC");
  `am broadcast -a com.navdeck.WAITING_SHOW` shows it for a screenshot. The TomTom's stock
  "Aangesloten op je computer" overlay is a separate thing, cleared by the bridge
  (`dismiss_overlays`).
- The grid is drawn in 72 px design units and scaled as a whole to the screen (scale 1 for the
  3×5 office grid on 480×272); the traffic light keeps its own strip on the right.
- Pickers are generic: any `[pickers.<id>]` key opens its options in its own row, shows the
  active option's icon and `label · option`, and sends nothing itself.
- The deck's own strings (traffic-light details, the local "Listening…" banner) are in
  `Strings.java`, English and Dutch. Which one: the `language` field of the bridge's `settings`
  message (docs/protocol.md), stored in SharedPreferences (`navdeck` / `language`) and applied
  at once with a redraw; before one ever arrived, the layout's `lang`, else Dutch. The deck
  reports the language in use in its `hello` (`settings.language`) and the ones it has in
  `caps.langs`. The toggle itself is in the Windows tray app (bridge/README.md "Language").
  Adding a string: add the key to both `EN` and `NL`; `test/StringsTest.java` fails otherwise.
  To see the status text without tapping (taps fire real HA actions):
  `adb shell am broadcast -a com.navdeck.SHOW_STATUS` shows the traffic-light banner, local only.

Host tests (no device, no SDK beyond a JDK; also compiles the whole app against the Android jar
when `~/dextools` has it):

```sh
sh apps/android/test/run_host_tests.sh   # in WSL Debian
```

## Android 2.3 (API 10): one APK for the TomTom and the HTC Desire Z

`minSdkVersion` is 10 (the Desire Z),
`targetSdkVersion` stays 15, and `build.sh` runs d8 with `--min-api 10`. Everything newer than
API 10 is in [`Compat.java`](src/com/navdeck/Compat.java), behind a `Build.VERSION.SDK_INT`
check, in a nested class 2.3 never loads (so its verifier logs nothing): today that is
`setSystemUiVisibility` (immersive sticky from API 19, so a phone's or tablet's navigation
bar stays hidden while the deck is touched; the TomTom's API 15 keeps hide-navigation +
low-profile) and the `TextToSpeech` constructor that names an engine. The host tests
audit it: with `~/dextools/android-2.3.3.jar` present they compile the app against Android 2.3.3
and fail if anything outside `Compat.java` needs a newer API.

On a phone or tablet (any device but a TomTom PND, `DeviceInfo.phoneWindow()`; this was
`API < 14` until 2026-12-01) the activity also shows over the lock screen, dismisses a
non-secure one, turns the screen on and keeps it on; the TomTom keeps its old window flags. The activity is
landscape-only and handles keyboard/orientation changes itself (the Desire Z's slide-out
keyboard would otherwise restart it).

## Build → install → launch

One command on Windows, from `bridge/` (device already connected over adb):

```powershell
python bridge.py install-apk --device bureau     # add --no-build to install the last build
```

It takes the device lock (`.git/navdeck-device.lock`), builds in WSL Debian, pushes, runs
`pm install -r` with a timeout, starts `com.navdeck/.MainActivity`, waits until the deck's `hello`
reports the new build, and releases the lock, also on failure. Details:
[`bridge/README.md`](../../bridge/README.md) "Installing the deck app".

`build.sh` (in WSL; output and keystore stay outside the repo, see the script's header) runs javac →
d8 → `aapt package` (with the icon/font assets) → v1 `apksigner`, and stamps the build:
`assets/build.txt` holds `commit=<short sha>[-dirty]`, `time=<UTC>` and `version=<VERSION>`. The
app logs it at start (`adb logcat -s NavDeck`: `build …`) and reports it in its `hello`
(`"build"`), the bridge stores it, and the Windows app shows the version and, in a checkout,
a quiet hint when it isn't `main`. An installed NavDeck updates a deck whose build is older
than its bundled APK by itself (J16, docs/install.md). Run by hand,
`sh apps/android/build.sh` takes the commit from WSL's git (`unknown` where that can't read the
repo, e.g. a worktree; set `BUILD_COMMIT` then).

**Known gotcha:** `pm install` can hang indefinitely (blocked on a binder reply from
`system_server`) if the runtime is in a degraded state (e.g. after manually restarting
`surfaceflinger` outside of `init`'s supervision — never do that). Fix: a plain
`adb reboot` (safe — no filesystem changes involved) clears it; retry install after.

## Touch input + audio feedback

Standard `View.onTouchEvent()` works exactly like any other Android app — `ACTION_DOWN` on a
button tile presses it (dimmed fill: 70%
brightness per channel) and sends a `press` event to the bridge; `ACTION_UP` on the same tile
sends `release`; dragging off cancels (also sending `release`).

**Haptics** (`Haptics.java`, docs/protocol.md "Haptics"): where the device has a vibrator
(phones, tablets, the Desire Z) every press the deck answers with its click also gives a ~20 ms
tick, a fader grab a tick without a click, and a reached hold a ~40 ms one. It drives the
`Vibrator` directly (`VIBRATE` permission), not `performHapticFeedback`, so Android's own
touch-feedback setting doesn't matter (the Huawei test tablet has it off): the deck has its own
switch, `settings.haptics` from the Windows app (default on, stored in SharedPreferences
`haptics`). `Vibrator.hasVibrator` is API 11, so it goes through `Compat`; on API 10 a vibrator
service counts as one. The hello reports `caps.haptics` so the Windows app shows the switch only
for decks that can vibrate.

**Display-only tiles** (sensor values, weather: no tap action) answer a touch too, so the deck
never looks dead: the same 92 % press scale and dimming as a key, and the haptic tick, but no
click and nothing sent to the bridge.

**No vibration motor on the TomTom NAV4** (GO 5000 confirmed: no `android.hardware.vibrate`
feature, no `/sys/class/timed_output`): there audio is the only tap feedback. Plays one of the device's
own stock UI tick sounds, `/system/media/audio/ui/Effect_Tick_nav4.ogg` (picked by ear from the
files in that folder), rather than `ToneGenerator` (tried first — silently produced no sound).
The click is **one long-lived, prepared `MediaPlayer`**, restarted (`seekTo(0)` + `start()`) on
every tap; a one-shot player is only the fallback while it prepares.

**Sound output: one sound at a time, and a new player must wait ~0.4 s** (measured 2026-11-30
with the `CLICK_BURST` debug broadcast, `dumpsys media.audio_flinger` and logcat). TomTom's audio
policy gives *every* AudioTrack its own direct output, whatever the stream type (music, system)
or format (16 kHz mono, 44.1 kHz mono or stereo); the primary mixer output is never used, so
nothing is ever mixed. The HAL has a single PCM device that an output keeps open until it goes
to standby, about 0.4 s after its sound ends, and an AudioTrack started in that time fails
(`audio_hw_primary: pcm out is already opened`) and is silent. That is why quick taps "didn't
overlap": a `MediaPlayer` per tap and ICS's `SoundPool` (a new AudioTrack per play, whatever
`maxStreams`) both make a new track per click. 4 clicks 300 ms apart through a 4-stream
SoundPool: 1 PCM open, 8 failures; through the reused player: 1 open, 0 failures, also at
60 ms. The same applies to the chime, previews and voice answers: one started within ~0.4 s
of another deck sound is lost.

**Sounds are chosen from the bridge app** (`Sounds.java`): on every bridge connection the deck
sends a `hello` listing every `.ogg`/`.mp3`/`.wav` under `/system/media/audio/{notifications,ui,
ringtones,alarms}` as ids like `ui/Effect_Tick_nav4.ogg`. A `settings` message picks the
notification chime and the key-tap click (stored in SharedPreferences, so it survives restarts);
`play_sound` previews one. Only listed ids are ever played; `""`, an unknown id or a file that
has gone missing falls back to the defaults below. See [docs/protocol.md](../../docs/protocol.md).

**Audio was muted by default on this device — fix needed once, not an app bug:**
`alsa_amixer sget PCM` showed `0%` (silent) out of the box. Fixed with
`alsa_amixer sset PCM 100%` (`input keyevent 24` — volume-up — also works as the normal in-app
way to adjust it). A second mixer control, `TT Scenario` (the audio routing/power mode), looked
relevant too but is a red herring — it's managed automatically by the audio policy layer around
each playback, not something to set manually. **Open question:** whether the `PCM` volume fix
persists across a real reboot, or needs reapplying — relevant once autostart exists and nobody's
there to run it by hand.

**Volume** (`Volume.java`, docs/protocol.md "Volume"): one level, 0–100 %, default 60 %, for
every deck sound, as the *player* volume (`MediaPlayer.setVolume`); a
speaker icon under the traffic light opens a fly-out fader for it (`Fader.java`, shared with
the sun icon for the screen's normal brightness and the dimmer key; the bridge/tray can set
it too). State found on the device
(2026-11-30) before it existed: everything played at player volume 1.0 on `STREAM_MUSIC`,
whose stream volume was 11 of 15 (`volume_music` in the settings DB; this ROM also keeps a
`volume_music_DEVICE_CATEGORY_SPEAKER` of 85), and the codec's `PCM Playback Volume` stood at
111/127 (`alsa_amixer contents`, read-only), so it is no longer at the 0 % or 100 % of the note
above: TomTom's audio HAL writes it from the stream volume. Neither the stream nor the mixer is
touched by the app: the stream is global with 15 coarse steps and the HAL owns the mixer. The
key click (`ui/Effect_Tick_nav4.ogg`) is a 27 ms, 16 kHz mono sample.

## Bridge connectivity

`Bridge.java` implements [`../../docs/protocol.md`](../../docs/protocol.md) directly: a
background-thread `ServerSocket` on `127.0.0.1:7070` (deck is the listener, the host connects).
Newline-delimited JSON, hand-rolled on both sides (`org.json` isn't in this old API's public
surface, and the message shapes are small/fixed, so a regex-based parse and manual string-building
for sends avoids depending on a class that might not even exist at runtime). Sends
`{"button":"<id>","event":"press"|"release","ts":<ms>}` on tap down/up; handles incoming
`{"type":"tile",...}` (sets a stat tile's value text) and `{"type":"state",...}` (sets a button's
`active` flag, drawn in the tile's own `active_color`, from the layout). Requires
`android.permission.INTERNET` (needed even for loopback sockets).

**Ids are bare**, matching what `bridge/actions.toml`'s
`[buttons.<id>]`/`[tiles.<id>]` expect — e.g. `ac_21`, not `button.ac_21`. Got this wrong once
(prefixed ids, silently never matched anything in `actions.toml`); fixed before the first real
bridge run. Don't reintroduce the prefix.

Confirmed working **live, end to end**: `bridge/actions.toml`'s `[state] poll_interval` lowered to
`2` (from the default `5`) for a more responsive refresh; `python bridge.py` (not `--dry-run`)
connected to the device, pushed live tile values and button states every ~2s, and real taps
actually controlled real Home Assistant devices (confirmed: a light toggled from a tap on the
device).

The bridge runs from the NavDeck Windows app (`NavDeck.exe`, see `bridge/README.md` section 4
and `apps/windows/README.md`), which starts with Windows itself.

## Climate control: a real mode picker, not fixed presets

*Superseded 2026-11-30:* the office now has a **thermostat key** (`type = "thermostat"`,
`Thermostat.java`, docs/layouts.md "Thermostats"): room temperature, set point and action pill on
the key; a tap opens a pop-over in the dimmer's style: setpoint with -/+, modes, fan modes, presets
(reworked 2026-12-01; the first version took over the whole grid). The picker below is
still a generic layout feature; this section is kept for the history of the HA side.

Replaced the original 3 fixed-temperature preset buttons (19°/21°/23°) with something closer to a
real climate card: a **"Modus" tile that opens an in-app mode picker**, plus **+1°/-1° temperature
step buttons**. `climate.office` (the local Daikin integration) supports
`[fan_only, dry, cool, heat, heat_cool, off]` — only `off`/`heat`/`cool`/`heat_cool` ("Auto") are
exposed, skipping the two uncommon ones.

**Why the picker lives in the app, not HA:** cycling through modes via one server-side script
(tap → advance to the next mode) was considered and rejected — the app should show the actual
choice, not blindly cycle. So HA only has 4 plain, direct `climate.set_hvac_mode` buttons
(`ac_mode_off/heat/cool/auto`, each with `active_when` feedback) — no mode-switching logic lives
in HA at all. `DeckView` holds two tile-sets for row 1: `row1Normal` (Modus toggle + temp
step) and `row1Picker` (the 4 modes); tapping the Modus tile just flips `showModePicker` and
redraws that row with the other set — no bridge event sent for that tap itself, only for the
actual mode chosen afterward (which also closes the picker). Modus is a `Tile.isLocal = true`
entry: `onTouchEvent` never calls `bridge.sendEvent()` for it.

**Why the temp step buttons needed one new HA script:** relative math ("current target + 1") is
something `bridge/actions.toml`'s static button config can't template — a button's `data` is fixed
JSON, not computed per-tap. `script.office_ac_step` (takes a `delta` field, `+1` or
`-1`) does the add/clamp (16–30°C) server-side and calls `climate.set_temperature`; the two
buttons (`ac_temp_up`/`ac_temp_down`) just call it with a fixed `delta`.

Confirmed correct via `bridge.err.log` (not yet visually confirmed — tested while the user was
remote from the device): resync pushed `ac_mode_off active=true` with the other three `false`,
matching `climate.office`'s real `off` state exactly.

## Push notifications: audio cue + a transient ticker banner

A new one-shot message type, `notify` (added to [`../../docs/protocol.md`](../../docs/protocol.md)
alongside the existing `tile`/`state` types), lets HA push a notification to the deck — not
persistent state, no resync on reconnect, just `{"type":"notify","text":"<message>","ts":<ms>}`.

**HA side reuses the existing "speak in the office" chokepoint** rather than adding a parallel
path: `script.office_announce` (every announcement already goes through it — today just the
AC mode/temp one, `script.office_ac_announce`) got one extra step that sets
`input_text.navdeck_notificatie` to the same text it sends to a phone via TTS. An arrival
automation (someone comes home while someone else already is) calls that same script — so both
triggers, and anything else routed through that script later, reach the deck for free.

`bridge/bridge.py`'s `StatePoller` polls `input_text.navdeck_notificatie` the same way it polls
tiles (`[notify]` section in `actions.toml`), but only pushes on a real *change* — the first value
it ever sees after a (re)start is treated as a baseline, never fired, so a stale leftover value
from before a restart doesn't replay. `Bridge.push_notify()` sends it immediately over the existing
socket, outside the tile/state view-diffing system.

`MainActivity.java`'s `DeckView` keeps the last 3 notification texts in memory and shows the most
recent one as a transient banner across the top of the screen (not part of the tile grid — chosen
over a permanent strip since the 3-row grid already nearly fills this device's 480×272 screen),
auto-dismissing after 6s; tapping it while visible cycles back through the small history and
resets the timer.

**TTS speech is implemented but disabled (`DeckView.SPEAK_NOTIFICATIONS = false`) — both public
Android TTS synthesis paths were tried against this device's own TTS engine
(`com.tomtom.audio.tts.vocalizer`, which binds/connects fine and has a real installed Dutch voice,
"Xander") and both fail, confirmed on the physical device via `adb logcat`:**

- `tts.speak()` (streaming): `FATAL EXCEPTION` in `AudioPlaybackHandler.createStreamingAudioTrack`,
  every time (3/3 tries). Root-caused to a bug in this ROM's generic `android.speech.tts`
  *streaming* audio-effect setup (`Tagc`/`AudioEffect: bad parameter value`) — not the Vocalizer
  engine itself, and not fixable from app code (confirmed: it's framework code every engine's
  streaming path goes through on this ROM, not an engine-specific issue).
- `tts.synthesizeToFile()` (non-streaming, writes a WAV instead of playing live — the natural
  thing to try next since it skips `AudioPlaybackHandler` entirely): returns `TextToSpeech.ERROR`
  (-1) **immediately**, confirmed with and without an `utteranceId` param — this engine simply
  doesn't implement file synthesis, it's not a parameters/usage issue.

Both failure modes were confirmed via temporary `Log.i` instrumentation around `onInit`/`speak()`/
`synthesizeToFile()` (removed again before shipping) — `TextToSpeech` does init successfully
(`onInit` status `SUCCESS`, `setLanguage(nl)` returns `LANG_COUNTRY_AVAILABLE`), so the engine
itself is healthy; it just can't be driven through either public synthesis API on this ROM. The
engine only works through TomTom's own private `SpeechQueryService` interface (what NavKit uses
for voice guidance) — not reachable from a third-party app. Until/unless that changes, a
notification plays a short chime as its audio cue instead of speaking the text — the banner
still shows the full text visually. The chime (`playNotifySound()`, same one-shot `MediaPlayer`
pattern as `playClick()`) is the stock `/system/media/audio/notifications/F1_New_SMS.ogg`, deliberately
different from the key-tap tick (`Effect_Tick_nav4.ogg`); if that file is missing it uses `Altair.ogg`
from the same folder, and if playback fails it falls back to the tap click.

**If real speech is wanted later, the realistic path is pre-rendered audio clips**, not live
synthesis: fixed phrases (e.g. "Iemand is thuis") are trivial to pre-render off-device and play via
the same proven `MediaPlayer` mechanism; the AC announcement's dynamic temperature number would
need either several pre-rendered variants or splicing in a separately recorded digit clip — real
engineering, not yet started.

Confirmed working end-to-end on the physical device, audio-cue version: triggering
`script.office_announce` (via `ha_call_service`) updated `input_text.navdeck_notificatie`,
`bridge.err.log` showed `push notify text="..."` within one poll interval, and `adb logcat` showed
no crash — confirmed 1/1 try with the fix (3/3 tries crashed before disabling `speak()`). **Not yet
visually/audibly confirmed on-device** (user was remote) — verify the banner actually renders and
the notification chime plays once there's physical access.

## Visual design: icons, keys, traffic light

![The example layout on a deck](../../docs/img/deck-example.png)

- **Icons** are the Material Symbols PNGs from `deck/icons/` (white on transparent), shipped as
  APK **assets** (`aapt -A`), not Android resources, so no `res/` tree or `R.java` is needed.
  `DeckView.loadIcon()` reads them with `AssetManager` and tints each with a `SRC_IN` colour filter.
  The font is `deck/fonts/Roboto-Medium.ttf`, also an asset (stored uncompressed, `aapt -0 ttf`).
  `build.sh` copies both into the build dir, so nothing is duplicated in the repo.
- **Keys**: rounded faces with a soft vertical gradient and a faint bevel rim. Lit (active) keys
  fill with their own `active_color`, get a rim and a small LED dot in their `active_icon_color`,
  and tint the icon the same way. A pressed key shrinks to 92% and dims to 70%. Empty slots are drawn as faint flat keys (`empty_keys = yes`).
  Stat tiles: small coloured icon, a large value (auto-shrinks to fit, e.g. "Heat 18°"), and a grey label.
- **Climate row**: the temperature steps are drawn chevrons (blue down, orange up). The Modus key
  shows the icon and name of the mode that's actually on ("Modus · Heat"). In the picker, each
  mode has its own active colour (Heat orange-brown, Cool blue, Auto teal, Uit dim navy). This
  departs on purpose from the old shared `#1f5fae`, so the current mode reads at a glance.
- **Strip right of the grid** (x 440–480 on the GO 5000): `LIGHT_STRIP` = 40 design units,
  scaled like the keys, so `scale = min(W / (gridW + 40), H / gridH)`. Everything in it, and the
  fly-out faders and the banner, is in design units times that scale: exactly 1 on the GO 5000
  with the 3x5 office grid (pixel-identical to before), 4 on a 1920x1200 tablet.
- **Bridge traffic light**: a mini three-lamp light in the free strip right of the grid
  (x 440–480). **Red** = no bridge connected. **Amber** = bridge connected but Home Assistant
  `down`/`off`, no `status` received yet (e.g. an older `bridge.py`), or nothing received for 10 s
  (2× the bridge's 5 s `heartbeat_interval`). After 15 s of silence the deck drops the link
  (`Bridge.LINK_TIMEOUT_MS`), which turns it red until the bridge reconnects. **Green** = connected and HA ok. Driven by the new `status`
  message (`docs/protocol.md`), checked once a second. Tap it to see a one-line explanation in
  the top banner. While it isn't green, stat values are drawn in the layout's stale colour.

**Known quirk (not new, API 14-18 only):** the first touch after the app gains focus is
swallowed by Android 4.0's `SYSTEM_UI_FLAG_HIDE_NAVIGATION` (it's used to "reveal" the hidden nav bar) and never
reaches the app. Confirmed on-device with `adb shell input tap`: tap 1 didn't arrive, taps 2+ did.

## Autostart at boot

**Since J31 (2026-12-01) only for a deck in full setup.** The receiver ships switched off
(`android:enabled="false"` in the manifest); NavDeck's full setup switches it on over adb with
`pm enable com.navdeck/.BootReceiver` (root shell), "Restore the original setup" with `pm
disable`. The component state lives in Android's package settings and survives app updates.
Every other deck is "simple": the bridge starts the app when the deck connects
(`bridge.AppStarter`).

`BootReceiver` listens for `android.intent.action.BOOT_COMPLETED`
(`RECEIVE_BOOT_COMPLETED` permission added) and calls `startActivity` on `MainActivity` with
`FLAG_ACTIVITY_NEW_TASK` — the standard pattern for launching an activity from a non-activity
context. This runs **alongside** the stock UI, not instead of it: `com.tomtom.pnd.navapp` and
`com.tomtom.systemui` are never touched (a hard rule: never disable or force-stop them),
and `com.navdeck` is not registered as the default home/launcher — it's just an extra launch on
top of whatever's already running after boot, exactly like running `am start` by hand.

**Known Android gotcha this hit once:** a freshly installed app must be launched at least once
(clears its "stopped" component state) before it will receive `BOOT_COMPLETED` — this project's
install/deploy sequence already does `am start` right after `pm install -r`, so this is handled,
but worth remembering if autostart ever silently stops working after a reinstall.

## Microphone and push-to-talk voice

Phase 1 of a "hey HAL" voice assistant: tap (later: wake word on the PC), speak, and Home
Assistant Assist answers out loud on the deck. Protocol: [`docs/protocol.md`](../../docs/protocol.md)
"Voice"; bridge side: [`bridge/assist.py`](../../bridge/assist.py).

**The microphone works, and nothing stock holds it.** Checked on 2026-11-30 with the stock
TomTom software running normally: `dumpsys media.audio_flinger` shows no input thread or
record client, `dumpsys media.audio_policy` has an empty "Inputs dump", and no process has
`/dev/snd/pcmC0D0c` (the codec's only capture device, `tlv320aic3x`) open. Whatever voice
control the stock software has doesn't keep the mic open while idle (Android only holds it
during an active recording). So **no stock component was disabled or stopped**;
`navapp`/`systemui` are untouched.

- `AudioRecord` accepts every rate from 8 to 48 kHz mono 16-bit (`getMinBufferSize` 8192 bytes
  at 16 kHz). `MIC` and `VOICE_RECOGNITION` behave the same: while recording, the TomTom audio
  HAL switches the codec's `TT Scenario` control from `Off` to `ASR`.
- **The capture gain is the catch.** The codec control `TT Mic Gain` (0..64) sits at **0**, and
  then speech at desk distance comes in at about −60 dBFS (RMS ≈ 10 of 32768): technically a
  recording, but too quiet to recognize. At **48** it is about −30 dBFS with no clipping, and
  Home Assistant's cloud STT got "Hoe laat is het?" word for word from a laptop speaker over
  YouTube background audio. At 64 loud parts clip. The app's uid can't write ALSA controls, so
  the bridge sets it over adb (`alsa_amixer cset name='TT Mic Gain' 48`, `[voice] mic_gain`, or
  per deck `[devices.<name>] mic_gain`) on every device link. The HAL leaves the value alone between recordings. Whether it survives a
  reboot doesn't matter, since the bridge re-sets it on reconnect.
- `Voice.java` records 100 ms chunks and streams them to the bridge as they come. It stops after
  0.9 s of quiet once speech was heard (level > max(350, 2.5 × the noise floor of the first
  300 ms)), after 8 s, or on `voice_stop`. If it hears nothing in 4 s it still sends the audio,
  marked `no_speech`, and HA's STT decides: the level detector once missed a real question
  over loud YouTube audio.

**Playing the answer: Ogg Vorbis, not MP3.** This ROM ships no MP3 (or AAC) decoder at all:
`/system/lib` has only `libstagefright_soft_{vorbis,g711,vpx}dec`. HA's TTS stage always makes
mp3 (`setDataSourceFD failed`, "Unable to create media player"), and `assist_pipeline/run` has
no option to ask for another format. So the bridge runs the pipeline from STT to intent only,
then renders the answer with the pipeline's own TTS engine, language and voice through
`/api/tts_get_url` with `preferred_format: ogg` (HA converts with ffmpeg). The ~14 KB `.ogg`
arrives as `play_audio`, and the deck writes it to its cache and plays it with `MediaPlayer`.
Two more gotchas along the way: `mediaserver` can't open a file in the app's private cache by
path (`Prepare failed: status=0x1`), so `Voice.play()` passes a file descriptor. And HA's cloud
mp3 starts with two ID3 tags back to back, which the bridge strips (`strip_id3`) in case mp3 is
ever used (`[voice] tts_format = ""`).

**…and 44.1 kHz stereo, or it plays silently.** Until 2026-11-30 the answers never made a sound,
even though the deck logged `voice: playing`. The audio HAL opens the codec at the track's own
sample rate and rejects anything it can't set: HA's TTS defaults to 24 kHz mono, and logcat shows
`audio_hw_primary: Unable to set PLAYBACK sample rate to 24000` / `cannot open pcm_out driver`.
The ROM's own sounds are 44.1 kHz stereo, so the bridge asks for that too
(`preferred_sample_rate: 44100`, `preferred_sample_channels: 2`). The answer is then about 20 KB.
**Check audibility in logcat, not by the app's own log line:** a working playback shows
`pcm_open: Initialized ALSA PLAYBACK device: 'default_speaker'`. Confirmed by ear on the device.

**On screen**: the top banner shows the voice state, with a red dot for "Luisteren…", amber for
"Even denken…" followed by the recognised question, and green for the answer text while it
plays (10 s, tap to dismiss).

**Trigger.** A key whose bridge action is `type = "voice"` (see `bridge/actions.example.toml`;
the live layout has none yet). For testing without tapping keys (taps fire real HA actions):

```sh
adb shell am broadcast -a com.navdeck.VOICE_LISTEN          # one push-to-talk utterance
adb shell am broadcast -a com.navdeck.VOICE_RECORD_TEST --ei ms 5000   # 5 s -> cache/voice_test.wav
```

The second one logs the supported rates and the recording's mean/peak RMS (`adb logcat -s NavDeck`).
Pull the file with `adb pull /data/data/com.navdeck/cache/voice_test.wav`. Never commit such a
recording: it's the room.

**Measured on the device (2026-11-30)**, from the end of the spoken question to the answer:
0.5–0.7 s inside the bridge (STT result about 0.1 s after the deck stops, then the agent and
an OGG TTS of 0.3–0.5 s, less when HA's TTS cache has the sentence). The deck's silence wait
adds 0.9 s on top. End of speech → answer audio was about **1.0 s** typical, 0.6 s with a
cached answer, and 1.9 s once when background audio kept the deck listening longer.

## Backlight and power

The deck dims itself: after 10 min without a touch to 20 (of 100), at night (when the bridge
says so) to the night level, and a `type = "backlight"` key can turn the screen off. It sets its
window's brightness override (`Backlight.java`); Android's power manager owns the sysfs node
and the app can't write it, so this needs no root, works without the bridge, and lets go of the
screen if the app dies. The touch that wakes a dimmed screen never reaches a key
(`dispatchTouchEvent`). The battery state (`Power.java`, from `ACTION_BATTERY_CHANGED`) goes to
the bridge as `power` reports; on battery the deck shows a banner and a battery badge under the
traffic light. Settings come from the tray app via the bridge (docs/protocol.md "Backlight and
power"). Debug broadcasts (no touch needed):

```sh
adb shell am broadcast -a com.navdeck.BACKLIGHT_TEST --ei idle_s 20   # short idle timeout (0 = off)
adb shell am broadcast -a com.navdeck.BACKLIGHT_TEST --ei level 0     # what a screen-off key does; wakes again after 15 s (--ei for_s N)
adb shell am broadcast -a com.navdeck.BACKLIGHT_WAKE                  # wake like a touch
adb shell am broadcast -a com.navdeck.POWER_SIM --ei plugged 0 --ei level 15   # fake battery
adb shell am broadcast -a com.navdeck.POWER_SIM --ez clear true                # real one again
```

## Camera overlay

A live camera clip in a framed window over the dimmed deck when a sensor fires, or when a
`type = "camera"` key is tapped (docs/layouts.md "Cameras", docs/protocol.md "Camera overlay").
The window's geometry is `CameraOverlay.layout` (title bar with "<dot> label" and an X; any tap
closes it); the bridge sends the video at the window's inner size. `camera_overlay` on the main link opens it; the frames come
on a second port, **7071** (`CameraStream.java`), which the bridge reaches with its own
`adb forward`: neither Android here has `adb reverse`, and the Desire Z has no USB network, so
the deck can't fetch a URL from the PC. The rules (timeouts, reports, header) are plain Java in
`CameraOverlay.java` (host-tested by `CameraTest`).

- **Decoding:** JPEGs with `BitmapFactory` on the stream thread, RGB_565, two bitmaps (on screen
  / being decoded). From API 11 the decoder reuses the previous bitmap (`inBitmap`, in
  `Compat.Hc`); on API 10 each frame is a new bitmap and the old back one is recycled at once,
  so native memory stays at two frames (~1.5 MB at 800x480) on the Desire Z's 32 MB heap.
- **Measured on the GO 5000** (480x272, ~20 kB frames): 9–10 fps drawn, 23–32 % CPU, ~37 MB
  RSS; trigger → HA's snapshot on screen ~0.7 s, → live video ~2 s (cold) / ~0.3 s (warm).
- The overlay swallows the whole touch (a tap closes it; a press already on a key is ended as a
  cancelled touch), wakes the screen (also at night) and keeps it awake, plays the chime through
  `Sounds` at the deck's volume, and leaves the deck under it untouched.
- Debug: `am broadcast -a com.navdeck.CAMERA_OPEN --es id garage` / `CAMERA_CLOSE`.

## Still to do

- **Voice, next phases:** the wake word ("hey HAL", openWakeWord on the PC, which then sends
  `voice_listen`). A mic icon and a voice key in a real layout. A shorter silence wait, or
  stopping on HA's own `stt-vad-end`, to shave the 0.9 s off.

- **Real spoken notifications** (see the notifications section above) — both public Android TTS
  APIs are confirmed dead ends on this engine/ROM, so this means pre-rendered audio clips, not a
  code fix. Notifications currently play a chime instead of speaking the text. **Dropped
  for now per explicit user decision** — not a blocker, just not pursued further at this time.
