# NavDeck bridge: Android decks ↔ Home Assistant

Runs on the PC. It turns button presses on the decks (the Android app, `apps/android`, on any
device) into Home Assistant service calls, and pushes live HA state (tile texts, lit buttons)
back to each deck on the same connection. The examples below use the first deck, the TomTom
GO 5000 (`bureau`); adding another device: [`../docs/adding-a-device.md`](../docs/adding-a-device.md).

```
deck app ⇄ NDJSON on device 127.0.0.1:7070 ⇄ adb forward ⇄ PC 127.0.0.1:7070 ⇄ bridge.py
  deck → host  {"button":"ac_21","event":"press","ts":...}   → POST /api/services/<domain>/<service>
  host → deck  {"type":"tile","id":"temp","text":"19.0°C"}    ← HA websocket subscribe_entities (polled if it is down)
               {"type":"state","id":"ac_21","active":true}
```

This is protocol v3 (see [`../docs/protocol.md`](../docs/protocol.md)). What a deck shows and
does is a **layout** ([`../deck/layouts/<name>.toml`](../deck/layouts/)), a standalone file you
*deploy* to a deck; the same layout can run on several decks
([`../docs/layouts.md`](../docs/layouts.md)). The bridge pushes the layout's look to the deck and
keeps its Home Assistant part (actions, feedback, tile formats) to itself.

Python 3.11 or newer. The bridge itself is standard library only; the Windows app's host
(section 4) needs `Pillow` (`requirements-app.txt`) to draw the deck.

| File | Purpose |
|---|---|
| `bridge.py` | the bridge, plus the `deploy`, `layouts` and `fmt` commands |
| `layouts.py` | layout parsing, validation, EN/NL text, the deck spec and `fmt` |
| `bridge.toml` | **host settings**: HA URL, token file, timings, adb, and the decks (read by default) |
| `bridge.example.toml` | the same with every option explained |
| `decks.json` | machine-written, git-ignored: which layout/language each deck has, and what it reports |
| `actions.example.toml` | the pre-layout single-file format (still accepted with `-c`), documents every HA option |
| `mock_device.py` | fake deck: sends button events, prints what it receives; `--hello` = layout-capable |
| `tests/fake_ha.py` | fake HA REST API: records service calls, serves `/api/states` fixtures |
| `tests/test_bridge.py`, `tests/test_layouts.py` | unit and integration tests (fixture configs only) |
| `navdeck_host/` | the Windows app's Python host: loopback API, bridge supervisor, status rules, settings, sounds (`docs/host-api.md`) |
| `requirements-app.txt` | pinned dependency of the host (Pillow) |
| `tests/test_app.py`, `tests/test_host.py` | tests for the host's shared logic and its API |

## 1. Set the token (once)

Create a long-lived access token in HA: **Profile → Security → Long-lived
access tokens → Create token**. Store it **outside this project folder**:
the bridge refuses to read a token file that lives inside the project.

Option A: environment variable (wins if both are set):

```powershell
$env:HA_TOKEN = Read-Host -MaskInput "HA token"
```

To keep it across sessions: `setx HA_TOKEN "<token>"`. Note that this stores it
in your user environment in plain text.

Option B: token file, e.g. `%USERPROFILE%\.config\navdeck\ha_token`:

```powershell
New-Item -ItemType Directory -Force "$HOME\.config\navdeck" | Out-Null
Read-Host -MaskInput "HA token" | Set-Content -NoNewline "$HOME\.config\navdeck\ha_token"
```

Then in `bridge.toml`:

```toml
[homeassistant]
url = "http://homeassistant.local:8123"     # your HA base URL
token_file = "~/.config/navdeck/ha_token"
```

The file may hold the plain token (as above) or one line `dpapi:v1:<base64>`: the token
encrypted for the Windows user (`dpapi.py`). The Windows app writes it encrypted and
encrypts an existing plain file when it starts the bridge; `bridge.py` reads both.

The token never goes in `bridge.toml` or a layout (the bridge rejects a `token` key) and
never appears in logs: it is not passed to the logger, and a redaction filter
scrubs it as a backstop. It is sent only to `/api/services/...` and
`/api/states/...`, never to webhooks, which HA does not authenticate.
`.gitignore` excludes `*token*`, `*secret*`, `.env` and similar files as an
extra safeguard.

Check config and token without running:

```powershell
python bridge.py --check
```

## 2. Try it without a deck

### Mock deck + bridge in dry-run (no HA at all)

```powershell
python mock_device.py
```

```powershell
python bridge.py --dry-run --no-adb
```

With no token, nothing is polled: the mock receives a resync with every tile
`--` and every button off. Type commands in the mock's terminal:

| Command | Effect |
|---|---|
| `ac_21` | tap (press, then release after 80 ms) |
| `ac_21 hold 2` | press, wait 2 s, release |
| `ac_21 press` / `ac_21 release` | a single event |
| `show` | print the current tiles and button states |
| `raw not json` | send a malformed line |
| `drop` | close the connection (simulates a USB unplug; the bridge reconnects and resyncs) |
| `quit` | stop |

Scripted instead of interactive:

```powershell
python mock_device.py --sequence ac_21,light_boven --interval 2 --repeat 0
```

### Mock deck + bridge + fake HA (live state, still safe)

```powershell
python tests/fake_ha.py --port 18123 --token test-token
```

```powershell
$env:HA_TOKEN = "test-token"; python bridge.py --dry-run --no-adb --ha-url http://127.0.0.1:18123 --poll-interval 1
```

```powershell
python mock_device.py
```

`fake_ha.py` starts with realistic office states (19.0 °C, 54 %, 14 W, airco
off, lights off). Change them by typing in its terminal and watch the mock print
only what changed:

```
set climate.office heat temperature=21      ->  tile ac_status "Heat 21°", ac_21 ON, ac_off off
set light.office_ceiling on        ->  light_boven ON
set sensor.office_temperature unavailable   ->  temp "--"
down / up                                   ->  HA answers 503: every tile "--", every button off
list
```

With `--dry-run` the bridge still reads states (GET only) but only logs the
service calls. Drop `--dry-run` to send the calls to the fake HA too: it
prints each request with the auth header masked.

## 3. With a real deck

1. Make sure `adb devices` lists the deck and the deck app is running on it.
2. Set `[homeassistant] url`, and set the token (section 1).
3. Start in dry-run first. State polling is read-only, so the tiles show real
   values, while presses are only logged. Check the ids line up:
   ```powershell
   python bridge.py --dry-run
   ```
4. Then for real:
   ```powershell
   python bridge.py
   ```

With `adb_forward = true` (default), the bridge runs
`adb [-s <serial>] forward tcp:7070 tcp:7070` before every connect attempt, so
it recovers on its own after an unplug and replug. If `adb` is not on PATH, set
`adb_path` to the full path of `adb.exe`. To manage the forward yourself, pass
`--no-adb` or set `adb_forward = false`.

Reconnects use exponential backoff (`backoff_min` up to `backoff_max`, ±20%
jitter). While no device is attached, adb accepts the TCP connection and then
closes it at once. A link therefore only counts as up once a line arrives or
it has stayed open for 1 s, and only then is the backoff reset.

While adb itself can't see the deck (unplugged, or its USB network still coming
up), the bridge skips the backoff and tries again every 2 s. A forward is cheap,
so a replugged deck links within seconds. For a network serial such as the GO
5000's `169.254.255.1:5555`, the bridge runs `adb connect` only after a 1 s TCP
probe of that port succeeds. While the deck's USB network is down, `adb connect`
would otherwise hang for 15 s on every try. An absent deck's repeated
`adb forward failed` line is logged once, then at most every 5 minutes.
Recovering a deck stuck `offline` never runs `adb kill-server` while another
deck is linked, because that would drop the other deck too. It resets only that
deck instead (`adb disconnect` + `connect`).

## Layouts and decks

The full design is in [`../docs/layouts.md`](../docs/layouts.md). In short:

```powershell
python bridge.py layouts                          # the library, validated
python bridge.py deploy office --device bureau    # by friendly name ...
python bridge.py deploy office -d 169.254.255.1:5555   # ... or adb serial
python bridge.py deploy --lang en -d bureau       # switch the deck's language
python bridge.py deploy --list                    # each deck: layout, language, what it reports
python bridge.py fmt office                       # rewrite a layout in canonical form
```

### Installing the deck app

```powershell
python bridge.py install-apk --device bureau     # build in WSL, install, start, confirm
python bridge.py install-apk --no-build          # install the APK already built
```

`install-apk` replaces the manual build/push/install steps
([`../apps/android/README.md`](../apps/android/README.md)):

1. takes the device lock: the directory `.git/navdeck-device.lock` of the main checkout (also when
   run from a worktree) with an `owner` file `<name> <ISO time> <what>`; the same lock people and
   sessions take by hand. If it's taken, it prints the owner and stops (exit 3). `--owner NAME`
   (or `NAVDECK_LOCK_OWNER`) sets the name, `--lock-dir` the directory;
2. builds with `wsl -d Debian -- env BUILD_COMMIT=<sha> bash -lc 'cd <repo> && sh
   apps/android/build.sh'`; the commit (`-dirty` if tracked files changed) comes from Windows git,
   because WSL's git can't read a worktree that Windows git checked out;
3. `adb -s <serial> push` to `/data/local/tmp/navdeck.apk`, `pm install -r` (180/120 s timeouts:
   `pm install` can hang, then `adb reboot` and retry), `am start -n com.navdeck/.MainActivity`;
4. waits (90 s, `--hello-timeout`, `--no-wait`) until the running bridge reports the deck's `hello`
   with exactly the build in the APK (commit and build time), via the app's `status.json`
   or `decks.json`. So the app's bridge must be running;
5. releases the lock, also when a step fails.

adb runs without console windows and with `MSYS_NO_PATHCONV=1` (Git Bash leaves `/data/...`
alone). Optional `[install]` table in `bridge.toml`: `apk` (the APK for `--no-build`; default
the bundled `deck-app\navdeck.apk` of an installed NavDeck, else build.sh's default output
`deckapp-build\navdeck.apk` next to the checkout), `wsl_distro` (`Debian`), `wsl_repo` (this
repo as WSL sees it; default derived from the Windows path). An installed NavDeck (no
checkout) never builds and keeps its device lock in `%LOCALAPPDATA%\NavDeck`; see
[docs/install.md](../docs/install.md). The config itself lives in `%APPDATA%\NavDeck\bridge.toml`
(`bridge.py migrate-config` copies a checkout's files there).

- Decks are the `[devices.<name>]` tables in `bridge.toml`: an adb `serial`, a host `port` (unique
  per deck; the deck app always listens on device port 7070), a default `layout` and optionally a
  `language`. One `bridge.py` serves all of them; `--device <name>` runs just one. Per-device
  keys for what differs between device models: `mic_gain` (overrides `[voice] mic_gain`; -1 =
  leave the mic alone) and `dismiss_overlays` (the TomTom's USB overlay; off by default), plus
  `enabled = false`. See [`../docs/adding-a-device.md`](../docs/adding-a-device.md).
- `bridge.local.toml` next to `bridge.toml` (git-ignored) is laid over it: its tables merge key by
  key, `[devices.<name>]` per deck. Keep what must not go into the public repo there, e.g. a
  phone's adb serial: `[devices.desirez]` / `serial = "..."`. Edits to it are picked up like
  edits to `bridge.toml`.
- Switching decks off (`bridge.py deck-off`, the Windows app) needs a root adb shell; a stock
  phone (such as the HTC Desire Z) refuses it. Such a deck is skipped with one log line: switching
  every deck off still succeeds for the others, naming only that deck fails with the reason.
- `deploy` validates the layout, records it in `decks.json`, and then either lets the running bridge
  push it (it watches `decks.json`) or, with no bridge running, connects once itself. It waits for
  the deck's `layout_ack` and says whether it worked. A layout that doesn't fit what the deck
  reported (grid size, icons, key styles) is refused; `--force` pushes anyway.
- The deck stores the last layout it got, so it survives reboots. On every connection it sends a
  `hello` with its layout, `rev` and capabilities; if that isn't the assigned layout, the bridge
  pushes it. Button presses are mapped with the layout the deck has confirmed, never one it
  hasn't drawn yet.
- Saving a deployed layout file pushes the change to every deck running it (when what the deck
  draws changed; HA-only edits apply without a push).
- Language: `decks.json` (set by `deploy --lang` or the Windows app) beats `bridge.toml`
  (`[devices.<name>] language`, then `[bridge] language`), default `en`. The bridge resolves
  `label = { en = "...", nl = "..." }` texts before pushing, so a language switch is a re-push.
- An old deck app (no `hello`) ignores pushed layouts and keeps its built-in screen; the bridge
  then maps presses with the assigned layout, exactly as before.

## Live state (host → deck)

- **Live updates.** The bridge keeps one websocket to HA (`/api/websocket`) and
  subscribes (`subscribe_entities`) to the watched entities: all tile entities, all
  `state_entity`s and the notify entity, deduplicated. The first event is the initial
  state; after that HA pushes every change and the deck gets it at once (about 0.1 s
  instead of up to `poll_interval`). A layout reload that changes the entities is
  resubscribed on the fly. A quiet websocket is pinged every 30 s, so a dead link is
  noticed within 40 s.
- **Polling fallback.** While the websocket is down, or if it can't connect at all (e.g. a
  proxy that doesn't pass websockets), the bridge polls `GET /api/states/<entity_id>`
  for each watched entity every `[state] poll_interval` seconds (default 5) and retries the
  websocket with backoff (1 s up to 60 s). `[state] source = "poll"` forces polling.
- **Resync, then changes only.** Right after every (re)connect the deck gets
  every tile and state. After that only values that changed are sent.
- **Periodic re-send.** Every `resend_interval` seconds (default 30, `0` = off)
  everything is sent again. The deck greys tiles that get no update for 60 s,
  so on a healthy link this keeps them from going grey even when nothing changes.
- **Heartbeat.** Every `heartbeat_interval` seconds (default 5, `0` = off) the
  bridge re-sends just the `status` line. The deck drops a link that has been
  silent for 15 s (over adb-over-network a pulled cable doesn't close the
  socket), so keep this well under 15. With `0`, the link only stays up if
  `resend_interval` is under 15 too.
- **HA unreachable** (connection error, timeout, 5xx): every tile shows
  `--` and every button goes unlit. One error is logged per outage, and
  values come back on the first good poll or websocket event. An entity that doesn't
  exist only affects its own tile or button.
- **Token invalid or missing** (REST 401/403, websocket `auth_invalid`, no `HA_TOKEN` and
  no readable `token_file`): the same `--` and unlit buttons, but its own status (`ha:
  "auth"` in `status.json`; the app says "Home Assistant token invalid or missing – check
  <token file>" and notifies once). The bridge then leaves HA alone: it retries every
  `[state] auth_retry` seconds (default 300), or at once when the token file changes, so
  fixing the file is enough, no restart. A missing token at startup is the same state, not
  a crash (only `--check` exits with an error), so the app doesn't restart-loop.
- **Notify entity.** Only real changes are pushed. The first value after a start, a
  reconnect or an outage is a baseline and never fires.
- **Wire format.** Text is sent as raw UTF-8 (`°` is the byte pair C2 B0, not
  `°`).

## 4. Windows app (tray icon, start with Windows)

For everyday use, run the bridge through the NavDeck Windows app, `NavDeck.exe` (WinUI 3,
[`apps/windows`](../apps/windows/README.md)), instead of a console window. It starts the bridge
in the background through its Python host (`python -m navdeck_host`, this folder), restarts it
if it crashes, and puts a lamp in the notification area with the same red/amber/green as the
deck's own traffic light:

| lamp | meaning |
|---|---|
| red | bridge not running (or not updating its status for 10 s), or running with no device link |
| amber | device link up, Home Assistant unreachable or not polled, or the HA token is invalid/missing |
| green | device link up, Home Assistant ok |

The window has an Overview (every deck with a live mirror of its screen, power, volume,
brightness, the deck app build), Layouts (the layout editor and demo deck), Activity (the logs)
and Settings. Left-click the lamp for a flyout, right-click for the menu (open, layouts, wake
screen, restart bridge, open log, open config, start with Windows, settings, quit). When the
deck app isn't the current `main` build, the app says so once per build (install it with
`python bridge.py install-apk`, below).

### Install and start

Build it once (needs the .NET 10 SDK; see [`apps/windows/README.md`](../apps/windows/README.md)
for a self-contained folder instead), with Python 3.11+ and Pillow for the host:

```powershell
python -m pip install -r requirements-app.txt
dotnet build ..\apps\windows\src\NavDeck.App -c Release
..\apps\windows\src\NavDeck.App\bin\Release\net10.0-windows10.0.22621.0\win-x64\NavDeck.exe
```

Use a regular Python install (python.org or the `py` install manager), not the Microsoft Store
stub. Set the HA token first (section 1), or let the app's Setup page write it.

**Start with Windows**: Settings › General (it starts in the tray, `NavDeck.exe --tray`). Windows
11 puts new tray icons in the hidden overflow (^) at first: drag the lamp onto the taskbar to
keep it visible. If the entry still points at an old install (a moved folder), the app
re-points it at itself when it starts; it never turns autostart on by itself.

### Settings and language

Settings are grouped (General, Notifications, Sounds, Deck screen, Voice, Home Assistant,
Advanced); see [`apps/windows/README.md`](../apps/windows/README.md). Those the deck uses
(language, sounds, the screen) are stored in `%APPDATA%\NavDeck\settings.json`, which the bridge
watches and pushes to the deck right away; Voice and Home Assistant edit `bridge.toml` (and
restart the bridge); the app's own choices (theme, closing the window) are in `winui.json`.

One switch, *Taal / Language*, sets the language of everything: the app, its notifications and
the deck (the bridge re-pushes every deck's layout in that language and sends the deck a
`settings` message, no restart). It wins over the per-deck `language` in `bridge.toml` /
`decks.json` for the decks this PC serves; the full rule is in
[`docs/layouts.md`](../docs/layouts.md) ("Language: which one a deck gets"). Default: Dutch. All
text is in one catalog, [`i18n.py`](i18n.py) (`TEXT["en"]` / `TEXT["nl"]`), generated into the app
by `apps/windows/tools/gen_strings.py`; `tests/test_i18n.py` fails if a key is missing in either
language. Layout labels live in the layout files, the deck app's own text in
`apps/android/src/com/navdeck/Strings.java`.

### Layout editor and demo deck

The app's Layouts page; its logic is [`layout_editor.py`](layout_editor.py) and
[`key_types.py`](key_types.py) (what a Home Assistant thing becomes as a key: the key editor and
the starter layout), its drawing [`deckrender.py`](deckrender.py), all through the host. *Keys*:
click a **+**, pick a thing, NavDeck picks the key type and look; *Text*: everything else. Edits never drop fields the editor has
no control for, saving writes the canonical form (`bridge.py fmt --check` passes), and the demo
deck is looks-only until you switch it to Live (which asks first, then really calls Home
Assistant, with a red LIVE frame). *Deploy* runs the same deploy as
`bridge.py deploy <layout> --device <deck>`.

### Files

| file | what |
|---|---|
| `%LOCALAPPDATA%\NavDeck\bridge.log` | the bridge's log; rotated to `bridge.log.1` at 5 MB |
| `%LOCALAPPDATA%\NavDeck\host.log` | the app's Python host (API, supervisor) |
| `%LOCALAPPDATA%\NavDeck\winui.log` | the Windows app's own log |
| `%LOCALAPPDATA%\NavDeck\status.json` | the bridge's health file, read by the app |
| `%LOCALAPPDATA%\NavDeck\api.json` | how the app finds its host (URL and token; per user) |
| `%APPDATA%\NavDeck\settings.json` | settings; the bridge also reads the deck keys (`--deck-settings`) |
| `%LOCALAPPDATA%\NavDeck\play_sound.json` | a one-shot request (play a sound, volume, wake, deck off); the bridge acts on it and deletes it (`--play-request`) |

Nothing is written into the repo folder. The bridge's own CLI (`python bridge.py ...`) works
the same.

### Why an app at logon and not a Windows service

A service runs in session 0, which has no desktop, so it can't show a tray icon or
notifications. It would also run as another account, without your `HA_TOKEN`, your `adb` keys or
your token file. So the app is a normal per-user program that starts when you sign in, through
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (value `NavDeck`): no admin rights, it shows
up in Task Manager under *Startup apps*, and the switch in Settings reads that value back.

The bridge runs as a child of the host, which runs as a child of the app, each in a Windows Job
object: a bridge crash can't take the app down, the host restarts it (after 2 s, backing off to
60 s), and nothing outlives the app, even if it is killed.

### Status file

The app reads `status.json`, which `bridge.py` rewrites (atomically) every 2 s and removes on a
clean exit:
`{"ts": <unix s>, "pid": ..., "link": true|false, "ha": "ok"|"down"|"auth"|"off", "connections": n}`.
With `"ha": "auth"` (token invalid or missing) it also has `"token_file"`: where the token is
read (the configured path, or `HA_TOKEN`), never the token.
With layouts it also has `"devices": {"<deck>": {"link": ..., "ha": ..., "layout": ..., "rev": ..., "language": ...,
"reported_layout": ..., "reported_rev": ..., "error": ..., "view": ..., "powered_off": ..., "booting": ...}}`; the
top-level fields describe the first deck, so readers that don't know about `devices` keep working.
`view` is what the bridge tells the deck to show (the app's live mirror); `powered_off` means the
deck was switched off on purpose; `booting` means adb sees the deck, there is no link yet and
its Android started less than 5 minutes ago (a deck starting up, not a fault). Once the deck has sent its `hello`, it also has
`"deck": {"app": ..., "sounds": [...], "sound_defaults": {...}, "settings": {...}}`, which the
Sounds settings use for their lists.
Run from the CLI, it goes next to the config (`[bridge] status_file`, `""` turns it off); the app
passes `--status-file` to put it under `%LOCALAPPDATA%\NavDeck`.

## Mapping (the HA part of a layout)

A layout's `[buttons.<id>]` and `[tiles.<id>]` tables carry two kinds of keys: the **look**
(`row`, `col`, `label`, `icon`, `style`, colours; see [`../docs/layouts.md`](../docs/layouts.md))
and the **Home Assistant part** below, which never leaves the PC. The same keys work in the
legacy single-file `actions.toml` format.

### Buttons

```toml
[buttons.light_boven]                 # button id
label = "Licht boven"                 # shown on the deck; or { en = "...", nl = "..." }
cooldown = 0.5                        # optional, seconds; per button+event
type = "service"                      # shorthand = action on press
service = "light.toggle"              # or: domain = "light" + service = "toggle"
target = { entity_id = "light.office_ceiling" }   # entities / areas
data = { }                            # service parameters
timeout = 15                          # optional; default homeassistant.timeout
state_entity = "light.office_ceiling"             # optional feedback
active_when = { state = "on" }        # default when state_entity is set

[buttons.ac_19]                       # a script with fields: call it directly
type = "service"
service = "script.office_ac_set"
data = { temperatuur = 19 }
state_entity = "climate.office"
active_when = { state_not = "off", attributes = { temperature = 19 } }

[buttons.b5.press]                    # separate press / release actions
type = "service"
service = "cover.open_cover"
target = { entity_id = "cover.living_blind_left" }
[buttons.b5.release]
type = "service"
service = "cover.stop_cover"
target = { entity_id = "cover.living_blind_left" }

[buttons.b10]
type = "webhook"
webhook_id = "navdeck-b10"        # POST /api/webhook/<id>
data = { extra = "value" }            # body = data + {button, event, ts}
include_event = true                  # default; false = send only data
```

- `target` holds the entities and `data` the parameters, as in HA YAML. The
  REST API wants both at the top level of one JSON body, so the bridge merges
  them; a key in both is a config error.
- `active_when` keys: `state` (string or list: state must be one of them),
  `state_not` (string or list), and `attributes` (table: each attribute must
  equal the value; numbers compare numerically, so `19 == 19.0`). All given
  conditions must hold. No data, `unavailable` and `unknown` always mean unlit.
- Without a `release` action, release events are ignored. Without an
  explicit event, the action runs on press.
- Unknown button ids are logged as a warning the first time. They are never fatal.
- `[bridge] default_cooldown` applies to buttons that don't set `cooldown`.
- HA calls run on a worker thread, in order. A press that waited longer than
  `max_queue_age` seconds (for example while HA was down) is dropped.

### Tiles

```toml
[tiles.temp]
entity = "sensor.office_temperature"
decimals = 1
suffix = "°C"                         # 19.0°C   (unit = ... is an alias)

[tiles.ac_status]
entity = "climate.office"
state_labels = { heat = "Heat", heat_cool = "Auto", cool = "Cool", dry = "Dry", fan_only = "Fan" }
format = "{label} {attr_temperature:.0f}°"     # Heat 21° / Auto 21° / Cool 23°
off_text = "Uit"                               # = state_formats.off
state_formats = { dry = "{label}", fan_only = "{label}" }   # Dry / Fan
```

| Key | Meaning |
|---|---|
| `entity` | entity id (required) |
| `attribute` | use this attribute instead of the state as `{value}` |
| `decimals` | round numeric values; non-numeric values are shown as-is |
| `suffix` / `unit` | used by the default format `{value}{suffix}` |
| `format` | Python format string. Fields: `value` (rounded), `raw`, `state`, `label`, `suffix`, `attr_<name>` for each attribute |
| `state_labels` | state → `{label}` (unlisted states use the raw state) |
| `state_formats` | state → format that replaces `format` for that state |
| `off_text` | shorthand for `state_formats.off` |
| `unavailable_text` | default `--`. Used for unavailable/unknown, missing data, HA unreachable, or a format that can't be filled (e.g. no `temperature` attribute) |
| `formatter` | code hook from `bridge.FORMATTERS` (built in: `climate`, same output as the `ac_status` example) |

Format fields must be plain names (`{attr_temperature:.0f}`). Attribute and
index access such as `{value.x}` or `{value[0]}` is rejected.

### Reloading

A deck's mapping reloads automatically when you save its layout file, `bridge.toml` or
`decks.json` (checked on every event, every poll and twice a second). If the new file is
invalid, the old mapping stays and an error is logged. Link settings (`[bridge]` ports,
`[homeassistant]`) and the CLI overrides need a restart.

### Voice (push-to-talk)

A button with `type = "voice"` (example: `[buttons.b11]` in `actions.example.toml`) makes the
deck record one question. `assist.py` runs it through Home Assistant Assist and pushes the
spoken answer back (`docs/protocol.md` "Voice"). It's on whenever the bridge has an HA token
and isn't in `--dry-run`; the `[voice]` section is optional:

| key | default | meaning |
|---|---|---|
| `enabled` | `true` | |
| `pipeline` | `""` | Assist pipeline id; `""` = HA's preferred pipeline |
| `timeout` | `30` | seconds for one utterance |
| `tts_format` | `"ogg"` | answer file format. The TomTom ROM can't decode mp3, so the bridge renders the answer itself with the pipeline's TTS engine and voice; `""` = the pipeline's own mp3 |
| `mic_gain` | `48` | GO 5000 codec `TT Mic Gain` (0..64), set over adb on every link; it sits at 0, which makes the mic nearly silent; `-1` = leave it alone |

Stdlib only: the websocket client is in `assist.py`. Test HA without a deck:

```sh
python assist.py --wav question-16k-mono.wav --out answer.ogg
```

Trigger one utterance on the deck without a key: `adb shell am broadcast -a com.navdeck.VOICE_LISTEN`.
The log shows `voice: heard text=...` and `voice: done ... answer_s=` (seconds from the end of
the recording to the answer going out).

## Options

```
python bridge.py [-c bridge.toml] [--device NAME|SERIAL ...] [--dry-run] [--no-adb] [--no-state]
                 [--host H] [--port P] [--ha-url URL] [--poll-interval S] [--status-file PATH]
                 [--check] [--deck-settings FILE] [--play-request FILE]
                 [--log-level DEBUG|INFO|WARNING|ERROR] [--log-format text|json]
python bridge.py deploy [LAYOUT] [--device D] [--lang L] [--force] [--list] [--no-adb]
python bridge.py layouts
python bridge.py fmt LAYOUT... [--check]
python bridge.py install-apk [--device D] [--no-build] [--apk FILE] [--no-wait] [--owner NAME]
```

Without `-c` the bridge reads `bridge.toml`, or the legacy `actions.toml` if there is no
`bridge.toml`. An old `-c actions.toml` shortcut keeps working: when that file is gone the bridge
uses `bridge.toml` next to it.

- `--dry-run`: never calls services or webhooks, only logs them. State is
  still read if a token is available, which is read-only.
- `--no-state`: no live state at all (no websocket, no polling). Tiles show `--`, buttons stay
  unlit.
- `--check`: validate the config (and the token unless `--dry-run`), print
  the mapping, then exit.
- `--deck-settings FILE`: a JSON file with `notify_sound`/`click_sound` (the Windows app passes its
  `settings.json`). Watched for changes and pushed to the deck as a `settings` message, also
  after every reconnect. Without it the bridge sends no settings and the deck keeps its own.
- `--play-request FILE`: when `{"sound": "<id>", "ts": <unix s>}` appears there, play that sound
  on the deck (`play_sound`) and delete the file. Requests older than 10 s are dropped.

Logs are structured: `key=value` text by default, or one JSON object per
line with `--log-format json`. They go to stderr, as UTF-8. Changed pushes
log at info level; resync and periodic re-send details log at debug level.

## Tests

```powershell
python -m unittest discover -s tests -v
```

Tests read only fixture files (`tests/fixtures/`), never `bridge.toml`, `decks.json` or
`deck/layouts/`, and talk only to the mock deck and the fake HA.

`test_layouts.py` covers the layout format (validation, EN/NL fallback, canonical `fmt` round
trip), the look-only spec and its `rev`, host config and `decks.json`, the live handshake over the
mock deck (push on connect, no push when the deck already has it, refusals, old decks, language
switch and file edits re-pushing, mapping switching only after the ack, two decks), and
`deploy` with and without a running bridge.

`tests/test_app.py` covers the host's shared logic (`navdeck_host`): settings load/save
(missing, corrupt and partial files), the status rules, the notification modes and debounce, the
bridge command line, log rotation, restart backoff, the supervisor (crash, restart, stop), and, on
Windows, that stopping the bridge also ends a grandchild process. It also covers the deck sound
lists built from `status.json` and the one-shot request file. `tests/test_host.py` covers the
host's API (security, every endpoint, the poll loop); `tests/test_windows_app.py` keeps the app's
generated strings and deck geometry in step.

`test_editor.py` covers the layout editor without a GUI: editing a fixture copy and saving it
(canonical, `fmt --check` clean, unknown keys kept), moves/renames/deletes, validation errors
with the key they're about, the form fields, the call preview, the demo's Live gate (with live
off a fake HA client/reader is never even created), live reads/calls/404s through fakes,
cooldown, the checks, deploy (one-shot push, and hand-over to a running bridge through the
app's status file), and the renderer (its constants are compared with `MainActivity.java`).

`test_bridge.py` has the bridge's own tests. They cover event parsing and line splitting, config validation
(buttons, tiles, feedback), token loading, mapping and cooldown, request
building (including `target` merging and the office service calls), real HTTP
against the fake HA, and tile formatting: every office tile, unavailable → `--`,
all `ac_status` modes, and the climate hook matching the declarative config.
They also cover feedback rules, state polling (batch per cycle, HA down/back,
bad token, missing entity), pushes (resync on connect and reconnect, change-only,
periodic re-send, raw UTF-8), and full runs of fake HA → poller → bridge →
mock deck with live changes and a press.
