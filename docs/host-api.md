# NavDeck host API (`bridge/navdeck_host`)

The Windows app (`apps/windows/`) talks to a small Python process, the **host**, over a loopback
JSON API. The host supervises `bridge.py` and holds every rule in Python (status colours,
debounce and toasts, sounds, settings clamping, the layout editor, the demo deck, deploy). C# never re-implements those rules; it draws them.

```
NavDeck.exe (WinUI 3) ──HTTP 127.0.0.1──► python -m navdeck_host ──Job object──► bridge.py
         │                                   │ reads/writes
         └──── reads api.json ◄───────────── %LOCALAPPDATA%\NavDeck\{api,status}.json, logs
                                             %APPDATA%\NavDeck\settings.json, bridge.toml
```

## Why a separate host process (not inside `bridge.py`)

- The API stays up while the bridge restarts or crashes, so the app can say "bridge stopped,
  restarting in 4 s" and offer Restart.
- Settings, the layout editor, logs and config editing work without a running bridge.
- `bridge.py` stays stdlib-only and unchanged, apart from one new one-shot key (`backlight`, below).
- The host's own modules (`navdeck_host.status`, `settings`, `sounds`, `supervisor`, `paths`,
  formerly the tkinter tray app's) and `layout_editor.py` hold the rules, tested in Python.

## Running it

```
python -m navdeck_host [--mode auto|own|attach] [--port 0] [--parent-pid PID] [--api-file PATH]
```

(from `bridge/`). The app starts it with `--parent-pid <its pid>` and the token in the
environment variable `NAVDECK_API_TOKEN`; the host exits within 2 s once the app is gone.

| Mode | What it does |
|---|---|
| `own` | Runs `bridge.py` as its child (Job object, back-off 2 → 60 s). |
| `attach` | Never starts a bridge; reads the files of one someone else runs. Restart answers 409. |
| `auto` (default) | `attach` if a fresh `status.json` from a live process exists at startup (a bridge started by hand), else `own`. Two bridges never fight over the deck. |

## Security

- Binds `127.0.0.1` only, on an ephemeral port.
- Every request needs `Authorization: Bearer <token>` (≥ 16 chars, compared with
  `hmac.compare_digest`). The app generates the token and passes it through the environment,
  never on the command line. Without one the host generates it.
- Discovery file `%LOCALAPPDATA%\NavDeck\api.json` = `{version, url, token, pid}`: per-user
  (the folder is only readable by the user). Removed on exit.
- Refuses a `Host` header other than `127.0.0.1:<port>` / `localhost:<port>` (DNS rebinding)
  and any request carrying an `Origin` header (a browser page: CSRF).
- Request bodies are capped at 2 MB. The HA token is write-only: it goes to the token file and
  is never returned, logged or stored in JSON. The token file is encrypted for the Windows user
  (DPAPI, `bridge/dpapi.py`, J26); a plain file from before is still read, and the host encrypts
  it when it starts its own bridge (`own` mode).

## Conventions

JSON in, JSON out, UTF-8. Errors: HTTP status + `{"error": {"code", "message"}}`, where
`message` is in the current language when it comes from `bridge/i18n.py`. Codes used:
`unauthorized`, `bad_host`, `origin`, `too_large`, `bad_json`, `bad_request`, `unknown_key`,
`bad_value`, `not_found`, `method`, `attached`, `no_link`, `no_config`, `bad_config`,
`patch_failed`, `token_in_project`, `ha_auth`, `ha_http`, `ha_unreachable`, `no_url`,
`no_token`, `bad_layout`, `bad_edit`, `exists`, `no_demo`, `demo_invalid`, `confirm`,
`live_unavailable`, `camera_libs`, `bad_camera`, `unsupported`, `internal`, and for onboarding `no_winget`, `exists`, `serial_used`,
`too_old`, `unbound_deck`, `legacy_config`.

## Endpoints (`/v1/...`)

### Status and bridge

| | |
|---|---|
| `GET health` | `{ok, version, mode}` |
| `GET status` | `state` (red/amber/green, debounced like the tray dot), `title`, `detail`, `kind` (`auth`), `language`, `bridge {mode, running, pid, uptime_s, why}`, `build {line, tooltip, differs, text}`, `power_line`, `power`, `screen`, `volume` (0–100), `brightness` (the sun's level, 10–100), `decks[]` (per deck: link, layout, rev, reported layout/rev, error, power, screen, volume, build, `setup` (`simple`/`full`, J31) and `full_setup` (whether the device allows a full setup: `true`/`false`, `null` until known; read once per serial, in the background, while the deck is linked)), `raw` (status.json as is). |
| `GET events?after=N&wait=S` | Long poll (≤ 60 s). `{events: [...], last}`. Kinds: `status` (state/title/detail), `toast` (`title`, `body`, `severity`, `action` = `show_deck` / `install_update` / `replace_token` / `open_log`), `settings`, `language`, `config`, `bridge`, `layout_saved`, `job`. |
| `POST bridge/restart` | Restart the bridge (15 s without status toasts). 409 `attached` in attach mode. |
| `POST shutdown` | Stop the host (and its bridge). |

Toast rules are the tray's: a colour change has to hold two polls (~4 s); nothing for 15 s after
a start or restart; a token problem once per episode even while quiet; "deck app out of date"
once per (build, main) pair; on-battery and battery-low once per episode; notification mode
`off` silences all of them.

### Settings, sounds and the deck

| | |
|---|---|
| `GET settings` | Every `settings.json` key + `config_default`. (Start with Windows is the app's own: `NavDeck.Core.Autostart`.) |
| `PUT settings` | Partial merge, validated with `Settings.validated()` (same clamping as the bridge). Unknown keys: 400. `language` switches the host's text at once; `config_path`/`bridge_args` restart the bridge. |
| `GET sounds` | Per picker (`notify_sound`, `click_sound`): `current`, `effective`, `choices [{id, label}]`; `known`, `linked`, `note`. |
| `POST deck/sound {sound, key}` | Plays a sound on the deck (`""` = that picker's default). Never presses a key. 409 `no_link` without a deck. |
| `POST deck/volume {level}` | Sets the deck's volume once (the deck keeps it). |
| `POST deck/brightness {level}` | The sun's level: `settings.json` `backlight_bright` (10–100, never 0). |
| `POST deck/wake` | Wakes the deck's screen (`backlight: {level: null}`, linked decks only). |
| `GET cameras` | `{cameras: [{id, label, layouts, decks}]}`: the `[camera.<id>]` tables of the layouts decks use (docs/layouts.md "Cameras"). |
| `POST deck/camera {camera, device?}` | Shows that camera on the linked decks now (`camera` request; ignores cooldown and quiet hours). 409 `no_link` without a deck. |
| `POST deck/off {deck?, shutdown?, timeout?}` | Powers the deck(s) off now (Android's orderly shutdown: `adb shell am start -a android.intent.action.ACTION_REQUEST_SHUTDOWN`, as TomTom's power menu does; not `reboot -p`, which hangs and reboots the GO 5000) from the host, in parallel, timeout ≤ 5 s, default 2 s), then tells the bridge (`deck_off` request) so it waits quietly. `shutdown: true` (the app at Windows session end) stops all toasts from then on. `only_full: true` limits it to the decks in full setup (J31; the app at session end when *Switch decks off when Windows shuts down* is off); with none, nothing is sent. `{ok, results: {deck: {ok, rc, error}}}`. |

The one-shot requests share `play_sound.json`; the host *merges* with a request the bridge
hasn't consumed yet (under a lock, ≤ 10 s old), so two quick requests never overwrite each other.

### Config (`bridge.toml`), files, decks, icons

| | |
|---|---|
| `GET config/{homeassistant,voice,state}` | `{path, values}`; Home Assistant adds `token {source: env/file/none, path, present, encrypted}` (never the token). |
| `PUT config/{...} {values}` | Typed and range-checked per key (below); `null` removes a key. Edits with `tomlpatch` (keeps comments and layout; every result re-parsed). `homeassistant` accepts `token`: written to `token_file` (default `%LOCALAPPDATA%\NavDeck\ha_token`; refused inside the project). Restarts the bridge (it reads `bridge.toml` at start). |
| `POST config/homeassistant/test {url?, token?}` | `GET /api/` and `/api/config` with the bridge's token and TLS settings, or with the `url` / `token` in the body before they are saved (Setup checks a pasted token at once): `{ok, name, version, ms}` (`name` = HA's location name) or `{ok: false, code, message}`. |
| `GET paths` | Runtime folder, settings, status, logs, config (+ exists), layouts folder. |
| `GET logs?name=bridge\|host\|app&lines=&level=&q=` | Parsed lines `{ts, level, msg, fields}`; a traceback line keeps its record's level. Reads at most the last 2 MB. |
| `GET decks` | From `bridge.toml` + `decks.json` + status: name, serial, port, assigned layout, language, caps, live status. |
| `GET icons`, `GET icons/<name>.png` | `deck/icons`. |

Editable keys: `homeassistant` `url` (http/https), `timeout` (1–120), `verify_tls`;
`voice` `enabled`, `pipeline`, `timeout` (5–300), `tts_format` (""/ogg/wav/mp3/flac), `mic_gain`
(−1–64); `state` `source` (auto/websocket/poll), `poll_interval`, `auth_retry`,
`resend_interval`, `heartbeat_interval` (0–14).

### Onboarding: Home Assistant on the network, Android connection tools, devices, Add a deck

The setup wizard and *Add a deck* (docs/user-journey.md J4–J8; `navdeck_host/onboarding.py`,
`mdns.py`, `devices.py`). Reading devices is read-only (`adb devices -l`, `getprop`, `id`, `wm
size`): nothing is installed or started, so no device lock.

| | |
|---|---|
| `GET ha/discover?timeout=` | `{found: [{name, url, version, host, address, port}]}`: Home Assistant instances answering mDNS `_home-assistant._tcp` (0.5–5 s, default 2). One "legacy unicast" query per LAN adapter from an ephemeral port (RFC 6762 §6.7): the answers come back to that socket, so nothing binds 5353 or listens on the LAN and Windows Firewall doesn't ask (J25). The URL is HA's `internal_url`, else `base_url`, else the A record and port. |
| `GET adb/tools` | `{adb, winget, package, download_url}`: the adb in use (`null` = none), whether winget is there, Google's download page. |
| `POST adb/install-tools {confirm: true}` → job | `winget install --id Google.PlatformTools --exact --accept-package-agreements --accept-source-agreements`, only with `confirm: true` (428 `confirm` otherwise; the app shows Google's licence first and the user agrees). 409 `no_winget` without winget. Then adb is looked up again (PATH, the SDK, winget's folder), put on PATH and the bridge restarted; the job is `done` when adb is found. |
| `GET adb/devices` | `{adb, devices: [...], unbound: [deck]}`. Per device: `serial`, `state` (`device`/`unauthorized`/`offline`/…), `transport` (`usb`/`network`: a `host:port` serial such as the GO 5000's RNDIS link), `model`, `manufacturer`, `android` (the version for its API level), `sdk`, `root` (`id` says uid 0), `screen {width, height}` (Android 4.3+ `wm size`, or a known deck's hello), `deck` (the deck with this serial; the one serial-less deck when it is linked and this is the only device), `supported` (`sdk >= 10`; `null` until it's allowed), `profile {id, label}` (a known model, `devices.profile_for`), `suggested_name`. Probes are cached 30 s per serial. `unbound`: enabled decks without a serial. |
| `GET adb/diagnose` | `{state, devices, adb, usb}`, `state` the one thing to tell the user (J7), best news first: `ready` (a free device, Android 2.3+), `too_old`, `unauthorized`, `offline`, `no_driver` (Windows sees an ADB interface, USB class ff/42/01, with a device problem), `debugging_off` (only a file-transfer/MTP interface), `claimed` (every device is already a deck), `no_usb`, `no_tools`. `usb {adb_ok, adb_no_driver, file_transfer}`: present USB devices from SetupAPI (~40 ms), `null` off Windows. |
| `POST decks {name, serial, layout?, language?, label?}` | Adds a deck: `[devices.<name>]` in `bridge.toml` with the next free host port (7070 up), `layout` (default `example`), `language` and the profile's keys (GO 5000: `dismiss_overlays = true`, `mic_gain = 48`); the serial in `bridge.local.toml` (this PC only); `label` as its display name; then the bridge restarts (own mode). Refuses a bad name (400), a taken name (409 `exists`), a serial another deck has (409 `serial_used`) and Android older than 2.3 (422 `too_old`, when the device answers). A config whose one deck has no serial (a fresh install's `deck`): if that deck is linked and this is the only device, it *adopts* the serial (`adopted: true`, the deck keeps its name, and a known model's profile keys that its table doesn't set yet are added, e.g. a TomTom's `dismiss_overlays`). The host also does that adoption by itself (`claim_linked_deck`): once, in the background, when the status shows such a deck linked, and before `POST deck/install` for it, so Reinstall, the self-update and the full setup have a serial; if it never linked (no deploy state, no caps), it was a placeholder and is *replaced* (`replaced: "deck"`); otherwise 409 `unbound_deck`. Returns `{ok, restarted, name, port, layout, replaced, adopted, profile, root, android}`. The app then runs `POST deck/install` (below) and offers a layout. |
| `GET decks/<name>/setup` | J31, the two ways to run a deck. `{deck, mode, connected, available, steps: [{id, label}]}`: `mode` is `simple` or `full` (`setup` in the deck's config), `connected` whether adb sees its device now, `available` whether that device allows a full setup (a root adb shell), `steps` what a full setup does there, in the user's language (`devices.full_setup_for`: a NAV4 sat-nav `boot_screen`, `boot_start`, `power_off`; another rooted device `boot_start`, `power_off`; none without root). 404 for an unknown deck. |
| `POST decks/<name>/setup {mode}` | `mode: "full"` runs the steps, `"simple"` undoes them in reverse ("Restore the original setup"), as a job (`GET jobs/<id>`: `lines`, `progress {done, total, mode, step}`) under the device lock (`navdeck_host/fullsetup.py`). On success the mode is written to `bridge.local.toml` (`setup = "full"`, or the key removed) without restarting the bridge, and History gets a `setup` entry with `mode`. Refused with 409 `not_connected` (the device isn't there) or `not_possible` (full on a device without root); 400 for another mode. A step that fails stops the job (`failed`, the reason in its lines); the steps before it stay done, and running it again is safe. |

### Layouts and deploy (stateless: the client holds the raw layout table)

| | |
|---|---|
| `GET layouts`, `GET layouts/<id>` | The library; one layout's raw table and the decks using it. |
| `POST layouts/edit {id, raw, ops}` | `set_item` (form `values` as in `layout_editor.FIELDS`, or a `table`; `old_id` renames), `delete`, `move`, `set_grid`, `set_field`, `unique_id`. J12: `place {entity, type?, row, col, label?, old_id?}` (a key in NavDeck's standard look, `type` defaults to the suggestion; `old_id` puts it in that key's place; returns `placed`, its id), `set_type {id, type}` (same entity, cell, label and notes), `set_label {id, label, lang?}` (a translated label keeps its other languages), `set_entity {id, entity}` (another entity for a key: same cell, its type when that still fits, hand-made settings kept, the old entity id replaced everywhere in the key: `key_types.rebind`; returns `placed`, the key's id, which follows the entity when it was made from the old one). Returns the new `raw`. |
| `POST layouts/key {id, raw, item? \| entity, lang?}` | J12: one key for the key editor. `{item, group, entity, name, area, domain, known, type, suggested, label, types [{id, name, hint, group, preview}]}`: `type` = the key's type, null when made by hand (a picker, a webhook key: then `entity` is null too and `types` empty); `types` = the types that fit this grid, the suggestion first, each with a base64 PNG `preview` of the key (null without Pillow). |
| `POST layouts/item {id, raw, item}` | One item's form fields and values. |
| `POST layouts/check {id, raw, deck, lang}` | `ok`, `issues [{level, message, item, cell}]` (parser errors, caps, label fit, empty cells, live: unknown entities and dimmers that can't dim), `specs {en, nl}`, `loose_spec` (draws even when invalid), canonical `text`, `caps`, `decks`. |
| `POST layouts/save {id, raw, new?}` | Validates and writes canonical TOML. |
| `POST layouts/new {id, copy_of? \| rows, cols, title}` | A new raw table (not saved). |
| `POST layouts/starter {areas, deck?, rows?, cols?, pick?, title?, id?}` | J11: a starter layout for HA areas (ids or names), sized to the deck's grid (`caps.max_rows`/`max_cols` from its hello, else 3 × 5; `rows`/`cols` override). `{id, rows, cols, title, exists, candidates [{id, kind, group, entity, name, area, label, checked}], raw, text}`; `text` is the canonical TOML. `pick` = the candidate ids to place (default: as many as fit). Without `id`, a free one is made from the title. Not saved: `layouts/save` with `new`. |
| `POST layouts/text {id, text, deck?}` | J29: checks a layout text (the editor's text tab: Validate, Use). `{ok, raw, text, canonical, ha_checked, problems [{level, message, line, item, hint}]}`: lines refer to `text`; keys outside the grid and a grid bigger than the deck in plain words; unknown entity ids are warnings with a "did you mean" (`ha_checked: false` when HA can't be asked). |
| `POST deploy {layout, deck}` → job; `GET jobs/<id>` | `bridge.deploy` in a thread; `{state: running/done/failed, lines, code}`. |
| `POST deck/install {deck, build?, replace?}` → job | The deck app install/update: `deckapp.Installer` (build in WSL unless `build: false`, adb push, `pm install`, start, wait for the hello with the new build), with the same device lock as `bridge.py install-apk`. The job's `lines` are the log. `replace: true` (only after the user agreed, when an install failed because the app on the device has another signing key): `adb uninstall com.navdeck` first; a deck in full setup then gets `boot_start` again, and if that fails it is recorded as simple and a line starting `full setup needed again` asks for "Set up fully…" (see [install.md](install.md), "Changing keys"). `replace` that isn't a bool: 400 `bad_value`. |
| `POST deck/update/retry {deck}` | Retry a deck's self-update (J16) that stopped after repeated failures or a deck that kept its old build: forgets the failures; it runs again at the next quiet moment. The notification's Retry button calls it. `404 no_deck` for an unknown deck. |
| `GET history` | Deploys, installs and self-updates from this PC, newest first (`history.json`, last 50): `{ts, kind: deploy/install/update, ok, layout?, deck, version?, lines}`. An `update`'s last line is the one shown, e.g. "Office updated to 1.2.0". |

### Demo deck (one per host)

| | |
|---|---|
| `POST demo/load {id, raw, lang}` | Loads or updates the demo (keeps its states and live mode for the same layout; an invalid layout keeps the last valid one: `stale`). |
| `GET demo` | `{layout, lang, ok, errors, stale, live, light, ha_ok, spec, view {tiles, states, levels}, unknown, dimmer_warnings, log}` |
| `POST demo/press {button, event}` | `{outcome: preview/sent/voice/backlight/cooldown/none/error, call, status, state}`. |
| `POST demo/dimmer {button, level \| on}` | A dimmer fly-out's level or on/off (the app throttles drags like `dimmer.Throttle`). |
| `POST demo/climate {button, target \| hvac_mode \| preset_mode \| fan_mode}` | A thermostat pop-over's set point or choice (the app debounces -/+ like `climate.ClimateControl`). |
| `POST demo/live {on, confirm}` | Live needs `confirm: true` (428 `confirm` otherwise): the app asks first. Live polls HA every 2 s. |
| `POST demo/reset`, `POST demo/poll` | |

### The deck as a picture (`deckrender.py`)

| | |
|---|---|
| `GET render?deck=<name>&zoom=` | PNG of the deck's current layout with the view the bridge is pushing (status.json `view`, below), its light (link + HA), speaker and sun levels. A bridge from before the `view` key gives "--" values, like a deck that just connected. |
| `POST render {spec, view?, light?, volume?, brightness?, lang?, deck? \| caps?, zoom?, open_picker?, open_thermo?, pressed?, banner?}` | PNG of any spec (the editor grid, the demo). `open_thermo`: a thermostat key's id, drawn with its pop-over panels over the grid (the app's demo uses a WinUI flyout instead). |

One renderer: the app never draws the deck itself, so the mirror, the editor and the demo
look exactly like `deckrender.py` (which a test keeps in step with the deck app's Java). The
app ports only the geometry (`NavDeck.Core.DeckGeometry`, for clicks), checked against
`apps/windows/tests/NavDeck.Core.Tests/deck_geometry.json` (written from `deckrender.py`;
`bridge/tests/test_windows_app.py` fails when it is stale). Needs Pillow (501 `no_pillow`).

### Cameras (J13, J23)

The *Cameras* tab of Layouts (`bridge/camera_setup.py`, `navdeck_host/cameras.py`).

| | |
|---|---|
| `GET ha/cameras` | `{cameras: [{entity_id, name, area, suggested, triggers}], sensors: [{entity_id, name, area}]}`: HA's cameras by area; `triggers` = HA's motion, person, occupancy and presence binary sensors in the order the page offers them (the camera's own device first, then its area; person before motion), `suggested` = those of the same device or area. |
| `POST layouts/cameras {id, raw}` | The layout's cameras as the page shows them: `{cameras: [{id, kind: popup/key, entity, name, trigger [ids], trigger_names, duration, sound (bool), window, label, keys, key_cells, custom [keys set by hand]}], window_sizes, durations, libs, free_cell}`. A `popup` is a `[camera.<id>]` table; a `key` is a `type = "camera"` key with its own `entity` (no pop-up). |
| `layouts/edit` op `set_camera {camera: {id?, entity, trigger [ids], duration, sound, window, key, cell?}}` | Writes one camera (`camera_setup.apply`); returns `camera`, its id. An empty `trigger` = key only (the table goes, the key carries `entity`/`window`/`duration`); a trigger makes it a table and its keys `camera = "<id>"`. Keys the page doesn't set stay. 422 `bad_edit` in plain words (no free cell for the key, bad duration, ...). |
| `layouts/edit` op `remove_camera {id}` | The table and the keys that open it. |
| `POST camera/test {camera, device?}` | Shows the camera as the page has it now (saved or not): the bridge's `camera_test` request (below). 409 `no_link` without a deck, 409 `camera_libs` while camera support isn't there, 422 `bad_camera`. |
| `GET camera/libs` | `{state: ready/missing/unsupported/downloading, bytes, mb, job, error, licence_url}` (`camdeps.state`, the pinned wheels' total size). |
| `POST camera/libs {confirm: true}` → job | Downloads camera support (`camdeps.fetch`) into `pylibs`, only with `confirm: true` (428 `confirm` otherwise: the app has said what, how big and under which licences). The job has `progress {done, total}` in bytes; `failed` with the reason in `lines` (and in `GET camera/libs` `error`) until a retry works. 409 `unsupported` on a Python the pins don't fit. |

The host starts its bridge with `NAVDECK_CAMERA_LIBS_ASK=1`: that bridge never downloads by
itself (`camdeps.ensure` raises "not downloaded yet") and picks the libraries up once the app
has fetched them, without a restart.

### Home Assistant pickers

`GET ha/entities?q=&limit=`, `GET ha/services?q=&limit=`: REST with the bridge's token, cached
30 s.

`GET ha/areas`: `{areas: [{id, name, count}]}` (`count`: things a starter layout can use there).

`GET ha/deck_entities[?all=1][&type=T | &domain=D]`: J12's list, `{entities: [{entity_id, name, area, domain, icon, type, more, fits?}], more}`, sorted by area (no area last), then name. Without `all`, only what makes sense on a deck (`key_types.deck_worthy`); `more` = how many `all` adds (config, diagnostic, hidden entities and domains such as `update`), flagged `more: true` per entity. With `type` (a key type) or `domain` (a key made by hand), each entity says whether it `fits` that key (`key_types.fits_key`): the editor lists those first when a key gets another entity.
HA's area, device and entity registries and its states, read over the websocket with four
read-only list commands (`config/{area,device,entity}_registry/list`, `get_states`), cached 30 s.

## Changes to `bridge.py`

- status.json gains `view` (top level and per deck): what the bridge tells the deck to show,
  `{"tiles": {id: text}, "states": {id: bool}, "levels": {id: {...}}}` (`bridge.view_json`).
- status.json gains `powered_off` (top level and per deck): the deck was switched off on
  purpose; the forward loop waits quietly (no adb recovery) until it is back.
- status.json gains `booting` (top level and per deck): adb sees the deck, no link yet, and
  its Android has been up less than `BOOT_WINDOW_S` (300 s; `cat /proc/uptime` over adb at most
  every 10 s, only while that lasts). `GET status` then says `state: "amber"`,
  `kind: "booting"` ("deck is starting…, takes about 2 minutes"), never a toast; `decks[]`
  entries carry `booting` too.
- `play_sound.json` accepts `"deck_off": true` (`"done": true` = already switched off, just
  note it), and `bridge.py deck-off [--device NAME]` powers decks off from the command line.
- `play_sound.json` accepts `"camera_test": {entity, duration?, window?, sound?, label?}` (J13):
  a camera shown now on the linked decks (`device` limits it), as a pop-up with that spec,
  without a layout table, cooldown or quiet hours.
- J31: the bridge starts the deck app (`am start -n com.navdeck/.MainActivity`) when adb sees
  the deck but its app doesn't link (`AppStarter`: after 6 s, once `sys.boot_completed` is 1,
  at most once a minute, never for a deck switched off on purpose). `[devices.<name>] setup`
  (`simple`/`full`) is accepted and checked, but only the host uses it.
- `play_sound.json` accepts `"backlight": {"level": null}` (wake) or a level: sent as
`backlight_set` to every *linked* deck (`DeckSettingsWatcher._check_play`).

## Tests

`bridge/tests/test_host.py` (server on port 0, fixtures, fake supervisor, fake Run key, fake HA),
`bridge/tests/test_onboarding.py` (mDNS parsing, device listing and diagnosis, DPAPI, the
onboarding endpoints with a fake adb and winget) and `bridge/tests/test_tomlpatch.py`.
