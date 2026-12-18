# Deck ↔ bridge protocol (v3)

The wire contract between the on-device `deck` app and the host-side
[`bridge`](../bridge/). This is the generic, device-agnostic part of NavDeck — the deck app
([`apps/android/`](../apps/android/), on every device) and any Home Assistant install reachable
by `bridge` speak this.

- Device binary listens on `127.0.0.1:7070` (device side).
- Host: `adb forward tcp:7070 tcp:7070` (or an SSH tunnel, or any other way of reaching that port).
- Newline-delimited JSON, one object per line, both directions on the same TCP connection.
- Deck → host (button events):
  `{"button":"<id>","event":"press"|"release"|"hold","ts":<unix_ms>}`, plus
  `"confirmed":true` when the deck asked first (see *Tap and hold* below).
- Deck → host (`hello`, optional): the first line of every bridge connection, saying what the
  deck can do. Today it carries the deck's sounds; more `caps` fields can be added freely (a
  missing field means "unknown"), and the bridge ignores the ones it doesn't use.
  `{"type":"hello","app":"android","caps":{"sounds":["notifications/Altair.ogg","ui/Effect_Tick_nav4.ogg",…],"sound_defaults":{"notify_sound":"notifications/F1_New_SMS.ogg","click_sound":"ui/Effect_Tick_nav4.ogg"}},"settings":{"notify_sound":"","click_sound":"","language":"nl"}}`
  - A sound id is the deck's own opaque name for a sound (the Android deck uses the path under
    `/system/media/audio`). `settings` is the deck's stored choice (`""` = its default), plus
    `language`: the language its own text is in right now.
  - Decks without a `hello` (older app builds) keep working; the bridge then
    just has no sound list.
  - `build` (optional, additive): which APK the deck runs, as stamped by `apps/android/build.sh`:
    `"build":{"commit":"1a2b3c4d5e","time":"2026-11-30T12:00:00Z","version":"1.2.0"}`. `commit`
    is the git short SHA, with `-dirty` if tracked files differed from it, or `unknown`; `time`
    is the UTC build time; `version` the repo's VERSION (since 2026-12-01, absent before).
    NavDeck installs a newer APK by itself when `time` is older than its own APK's (J16); for
    that the bridge also writes `status.json` `devices.<name>.activity`:
    `{"linked_at","input_at","busy":["camera"|"voice"|"notify"]}` (wall-clock seconds: when the
    link came up, the deck's last input line, and what keeps it busy now). No new message is
    needed: every deck-side overlay closes itself within ~10 s of the last touch. The bridge stores it per deck (`status.json` `devices.<name>.build` and `deck.build`,
    `decks.json` `decks.<name>.reported.build`); the tray app compares it with `main`. Absent in
    apps built before the stamp.
- Host → deck (live state):
  - `{"type":"tile","id":"<tile id>","text":"19.0°C"}` sets a display tile's value text
  - `{"type":"state","id":"<button id>","active":true|false}` lights a button in its `active_color`
  - `{"type":"notify","text":"<message>","ts":<unix_ms>}` is a one-shot push notification (not
    persistent state like `tile`/`state`, and not resent on reconnect) — the device may speak it,
    show it, or both; it's up to the device-specific UI. (The Android deck shows a banner and
    plays a notification chime distinct from its key-tap click.)
  - `{"type":"status","id":"ha","state":"ok"|"down"|"off"}` is link health: `ok` = the bridge's
    live state from Home Assistant works (websocket subscription or poll), `down` = it failed (HA
    unreachable, or HA rejects the token: the host's status file tells those apart, the deck
    doesn't need to), `off` = the bridge isn't reading HA state at all (dry run without a token,
    `--no-state`). It's part of the resync and the periodic re-send (`resend_interval`), and
    the bridge also re-sends it on its own every `heartbeat_interval` (5 s) as the link heartbeat
    (see *Link liveness* below). The Android deck shows it as a red/amber/green traffic light.
  - `{"type":"settings","notify_sound":"<sound id>","click_sound":"<sound id>","language":"en"|"nl"}`
    picks the notification chime, the key-tap click and the language of the deck's own text
    (traffic-light details, local voice banner). Each field is optional (absent = unchanged);
    `""` or an id the deck doesn't list = the deck's default; a language the deck doesn't have
    (not in its `caps.langs`) is ignored. The deck stores it (survives restarts) and applies it
    at once, no restart. The bridge sends it on every connect and whenever a field changes:
    sounds when the tray app supplies them (`--deck-settings`), `language` always (the deck's
    resolved language, docs/layouts.md "Language"), so it always matches the layout's `lang`.
    Additive: a deck that doesn't know `language` ignores it.
  - `{"type":"settings","haptics":true|false}`: the deck's own vibrate-on-press switch (see
    *Haptics* below). Optional like the other fields, and sent in the same `settings` line as
    the sounds when the Windows app supplies its settings (`--deck-settings`; default on).
  - `{"type":"settings","volume":60}` sets the deck's sound volume (see *Volume* below). Only
    in a `settings` of its own, sent once when the tray app changes it, never on (re)connect.
  - `{"type":"play_sound","sound":"<sound id>"}` plays one listed sound once, as a preview.
    One-shot, never resent, and never a button event: it can't trigger Home Assistant.
  - The bridge sends a full resync of every tile and state right after each (re)connect. `notify`
    is explicitly excluded from this resync (it's a one-shot event, not state to restore).
  - Text is UTF-8; the deck must at least render ASCII plus `°`.
  - The deck ignores unknown ids and unknown `type`s and never blocks on a slow client.
- Link liveness: a pulled cable doesn't close the TCP socket over adb-over-network, so neither side
  can rely on EOF alone.
  - The host sends at least one line every 5 s (the bridge's `heartbeat_interval`, which re-sends
    the `status` line; any other line counts too).
  - The deck closes a bridge connection that has received nothing for **15 s** and goes back to
    accepting. The Android deck does this (`Bridge.LINK_TIMEOUT_MS`), and its traffic light already
    turns amber after 10 s of silence.
  - A host that sends nothing for 15 s (e.g. an older bridge with only the 30 s `resend_interval`)
    gets dropped and has to reconnect, which costs it a full resync each time.

## Haptics

A deck with a vibrator gives a short tick (~20 ms) on every press it answers with its click
(keys, pop-over rows, the confirm overlay, strip icons) and on grabbing a fader, and a longer
one (~40 ms) when a hold is reached. A display-only tile (a sensor value, weather) looks
pressed under the finger and ticks too, but plays no click and sends nothing: the tick only
says "the deck felt that". The deck's own switch, not Android's touch-feedback setting (a
tablet used as a deck often has that off).

- Deck → host: `caps.haptics: true` in the `hello` when it can vibrate (`false` or absent: it
  can't, e.g. the TomTom NAV4, and the Windows app hides the switch), and `settings.haptics`
  (its current switch; default `true`).
- Host → deck: `"haptics": true|false` in a `settings` line. The deck stores it (survives
  restarts) and applies it at once. A deck without a vibrator ignores it.

## Voice (push-to-talk)

Optional and additive: a deck without a microphone, or an older bridge, ignores all of this
(unknown `type`s). The audio travels on the same socket as everything else, as base64 inside
NDJSON lines. 16 kHz mono 16-bit PCM is 32 KB/s, about 43 KB/s as base64, which adb forwarding
handles easily, and it needs no second forwarded port. Lines can therefore be up to **64 KiB**
in both directions (`bridge.MAX_LINE_BYTES`); `play_audio` is the one exception and may be
longer (see below).

Host → deck:

- `{"type":"voice_listen"}`: start one push-to-talk utterance. The bridge sends it when a
  button whose action is `type = "voice"` is pressed. A deck already recording ignores it.
- `{"type":"voice_stop"}`: stop recording now (e.g. Home Assistant's own VAD heard the end of
  speech first). The deck then sends `audio_end` with `reason:"stop"`.
- `{"type":"voice_state","state":"listening"|"thinking"|"speaking"|"idle"|"error","text":"..."}`:
  what to show. `text` is optional banner text: the recognised question while `thinking`, the
  answer while `speaking`. `idle` with no text clears the indicator.
- `{"type":"play_audio","format":"mp3"|"wav"|"ogg","data":"<base64>"}`: the bytes of a
  complete audio file (the TTS answer). The deck writes it to its cache and plays it once,
  stopping any earlier answer. One-shot, never resent. The line is as long as the file needs
  (a few seconds of TTS mp3 is 20–60 KB, so 30–80 KB of base64); the bridge refuses files over
  4 MiB, and the deck must accept long lines of this type.

Deck → host:

- `{"type":"audio_start","sid":"<id>","rate":16000,"channels":1,"format":"s16le","ts":<ms>}`
  starts an utterance. `sid` is new for every utterance; frames of an older `sid` are ignored.
- `{"type":"audio","sid":"<id>","seq":<n>,"data":"<base64 PCM>"}`: one chunk of raw
  little-endian PCM in the announced format. The Android deck sends 100 ms chunks (3200 bytes,
  4268 characters of base64).
- `{"type":"audio_end","sid":"<id>","reason":"silence"|"timeout"|"stop"|"no_speech"|"error","ts":<ms>}`
  ends it. `silence`: speech was heard and then 0.9 s of quiet; `timeout`: the 8 s cap;
  `stop`: `voice_stop` from the host; `no_speech`: nothing above the noise floor within 4 s
  (the bridge drops the utterance); `error`: the recorder failed or the link went away.

A typical exchange:

```
host → deck  {"type":"voice_listen"}
deck → host  {"type":"audio_start","sid":"3","rate":16000,"channels":1,"format":"s16le","ts":...}
host → deck  {"type":"voice_state","state":"listening","text":"Luisteren…"}
deck → host  {"type":"audio","sid":"3","seq":0,"data":"..."}      (every 100 ms)
deck → host  {"type":"audio_end","sid":"3","reason":"silence","ts":...}
host → deck  {"type":"voice_state","state":"thinking","text":"Even denken…"}
host → deck  {"type":"voice_state","state":"thinking","text":"“hoe laat is het”"}
host → deck  {"type":"voice_state","state":"speaking","text":"Het is 16:01"}
host → deck  {"type":"play_audio","format":"mp3","data":"..."}
```

The bridge does the speech work with Home Assistant Assist (`bridge/assist.py`). For each
utterance it runs one `assist_pipeline/run` from `stt` to `intent`, forwarding the PCM as
binary websocket frames. It then renders the answer with the pipeline's TTS engine and voice in
a format the deck can decode (`[voice] tts_format`, default `ogg`; the Android deck has no MP3
decoder), downloads it from HA, and pushes it as `play_audio`. `format` names what is actually
sent, so a deck should only be sent formats it can play.

## v3: layouts (backwards compatible)

What a deck shows is a layout the bridge pushes ([layouts.md](layouts.md)). v2 decks and bridges
keep working with v3 ones: they just don't switch layouts.

- Deck → host: the same `hello` as above (one line, first on every connection) gains layout
  fields next to the sound ones:
  `{"type":"hello","app":"android","app_version":"2","proto":3,"layout":"<id>","rev":"<rev>","caps":{"sounds":[…],"sound_defaults":{…},"screen":[480,272],…},"settings":{…}}`.
  `layout`/`rev` are empty while the deck shows its built-in fallback. `caps` (all optional;
  missing = unknown): `screen` [w,h] px, `density` dpi, `orientation`, `max_rows`, `max_cols`,
  `min_key_px`, `styles` (key styles it draws), `pickers` (bool), `icons` (built-in icon names),
  `langs` (languages of its own text), `device` (`{"manufacturer","model","sdk","pnd"}`: which
  device this is, its Android API level, and whether it is a TomTom PND; informational, added
  2026-12-01), `haptics` (bool: it has a vibrator, so `settings.haptics` matters; added
  2026-12-03). A `caps` without these keys (e.g. a sounds-only deck)
  means "unknown": the bridge still pushes and lets the deck's `layout_ack` decide.
- Host → deck: `{"type":"layout","id":"<id>","rev":"<rev>","spec":{...}}`. `spec` is look-only —
  `lang`, `title`, `rows`, `cols`, optional colours (`background`, `key_color`, `icon_color`,
  `text_color`) and `items`: `{"id","kind":"tile"|"button"|"picker","row","col","label","icon",
  "style","color","icon_color","active_color","active_icon_color","options"}` (buttons without
  `row`/`col` are picker options; text already in `lang`). No HA entities, services or tokens.
  `rev` = the first 12 hex chars of SHA-256 over the spec as compact JSON with sorted keys.
- Deck → host: `{"type":"layout_ack","id":"<id>","rev":"<rev>","ok":true}`, or `"ok":false` with
  an `"error"`. On success the deck has stored the layout (it survives reboots) and is drawing it;
  on failure it keeps the previous one.
- The bridge pushes when the `hello` reports a different `(layout, rev)` than the one assigned to
  the deck (or sends no `hello` within 2 s: an old deck), when the assignment or language changes,
  and when the layout file changes what the deck draws. It maps button presses with the layout the
  deck has acknowledged. After an ack it sends a full resync.

Button/tile ids and the Home Assistant mapping live in the layout files
([`deck/layouts/`](../deck/layouts/)), not in this protocol; the repo's example is
[`deck/layouts/example.toml`](../deck/layouts/example.toml).

## Backlight and power (additive)

A deck that sends `caps.backlight` / `caps.power` (`true`) in its hello understands these; any
other deck ignores them as unknown types, and the bridge ignores reports it doesn't know.

How the Android deck drives the GO 5000's backlight: through its own window's brightness
override (`WindowManager.LayoutParams.screenBrightness`). Android's power manager owns
`/sys/class/backlight/tps65217-bl/brightness` (it's `system`-owned, 0–100; Android's 0–255 maps
onto it linearly, so 51 → 20), the app's uid can't write it, and apps have no `su`. The
override needs no root and no bridge, so idle dimming keeps working when the PC is away, and
if the app dies or leaves the foreground the override goes with it and the system brightness
comes back: an idle deck can't get stuck dark. The bridge never writes the sysfs node.
Level 0 is never sent to Android as `0.0`: that is `BRIGHTNESS_OVERRIDE_OFF`, a real screen-off
that lets the device sleep, which drops the USB link and ignores touches. The deck asks for
0.01 instead (Android brightness 2/255, written as 0 to the node) and draws black on top.

Host → deck:

- `{"type":"backlight","idle":true,"idle_s":600,"dim":20,"bright":100,"night":false,"night_level":5,"low_battery_dim":true}`:
  the screen settings, levels 0–100 (`0` = off). `idle`: dim to `dim` after `idle_s` without a
  touch; `bright`: the level while in use (the deck clamps it to at least 10; see below);
  `night`: the
  bridge says it is night now, so after 60 s without a touch (or `idle_s`, if shorter) the
  screen goes to `night_level`; `low_battery_dim`: cap `bright` at `dim` while the deck's
  battery is low. Every field is optional (absent = unchanged). The deck stores the settings
  (not `night`) and keeps using them without a bridge. The bridge sends it on every connect and
  whenever it changes; `night` comes from Home Assistant's `sun.sun` (`below_horizon`) or a
  time window on the PC's clock (the tray app's choice; in `sun` mode without a sun state yet,
  the time window decides). Only when the tray app supplies settings (`--deck-settings`).
  **`bright` is one-shot:** the deck owns its normal level (its sun fader sets it, it stores
  it and reports it as `screen.bright`), so the bridge includes `bright` only once after the
  tray app's value changes while the bridge runs, never on a (re)connect, where it would undo
  the deck's fader. Never below 10: level 0 as the normal level would leave a dark deck.
- `{"type":"backlight_set","level":0}` / `{"type":"backlight_set","toggle":true,"level":0}` /
  `{"type":"backlight_set"}`: a layout key of `type = "backlight"` was pressed
  ([layouts.md](layouts.md)): hold `level` until the next touch / wake if dimmed, else go to
  `level` / wake. One-shot, never resent.

Whatever the level, a touch always wakes the screen to `bright`. On a dimmed screen that can
still be read, the same touch also reaches the key under it (one tap, not two). Only on a
**black screen (level 0) is the waking touch swallowed**: none of its events reach a key. Notifications and the battery warning also
wake a dimmed screen (not at night); the voice recorder does too.

Deck → host:

- `{"type":"power","on_battery":false,"low":false,"plugged":"usb","status":"full","level":100,"voltage_mv":4151,"ts":<unix_ms>}`
  from Android's battery broadcast. `plugged`: `none`/`usb`/`ac`/`other`; `status`:
  `charging`/`discharging`/`not_charging`/`full`/`unknown`; `level` in %, `-1` = unknown;
  `voltage_mv` `-1` = unknown. `on_battery` = nothing plugged in, or plugged but discharging;
  `low` = on battery at ≤ 20 %. Sent right after every connect, on a change of plugged/status/
  level, and every 60 s.
- `{"type":"screen","level":20,"reason":"awake"|"idle"|"night"|"manual"|"battery","bright":100}`:
  the screen's level and why, after every connect and on every change; `bright` (additive) is
  the normal level the deck wakes to (10–100, its sun fader).

The bridge keeps the last of each per deck in `status.json` (`power`, `screen`, and per deck
under `devices.<name>`), with `at` (host time it arrived) and, for `power`, `live` (reported
on the link that is up now). They stay after the link drops: the deck's USB cable is its power
*and* its link, so a pulled cable usually shows up on the PC only as a lost link. The deck
warns on its own screen instead (a banner when it goes on battery or gets low, and a battery
badge under the traffic light while on battery); the tray app says "deck link lost – it may be
unplugged (last seen …)" and toasts once per episode when a live report says on battery or
below its threshold.

## Volume (additive)

The deck has one sound volume for all its sounds (key clicks, the notification chime,
`play_sound` previews and spoken voice answers), 0–100 %, default **60**. 100 % is the loudness
the deck had before the volume existed. It is a loudness, not an amplitude: `p` % plays at
`10·log2(p/100)` dB (perceived loudness doubles per +10 dB), so 60 % = −7.4 dB, 50 % = −10 dB,
0 % = silent. The Android deck applies it as the player volume of its MediaPlayers (the
Android music stream and the codec mixer are left alone).

**The deck owns the level.** It stores it (survives restarts and reboots) and changes it from
its own speaker icon under the traffic light: a tap flies out a vertical fader over the grid's
last column; dragging changes the level live, releasing keeps it, reports it and plays a click
at the new level; a touch outside closes it (and presses nothing), and it closes by itself 5 s
after the last touch. The sun icon below it does the same for the screen's normal brightness
(see *Backlight and power*). Both are local UI like the traffic light: they never send a
button event, so they can't trigger Home Assistant. The first touch on a black screen only
wakes it, also on these icons.

- Deck → host: `settings.volume` in the `hello`, `caps.volume: true`, and
  `{"type":"volume","level":60}` right after every connect and on every change (fader,
  `settings.volume`).
- Host → deck: `{"type":"settings","volume":42}` (integer, clamped to 0–100). The deck applies
  and stores it, plays a click and reports it back. The bridge sends it only when the tray app
  asks (a one-shot request file, like `play_sound`), never as part of a resync: re-sent on every
  reconnect it would undo the deck's fader.

The bridge keeps the deck's last level in `status.json` as `volume: {"level", "at"}` (top
level and per deck under `devices.<name>`); the tray app shows it in its tooltip and its
Settings window.

## Dimmers (additive)

A layout button with `type = "dimmer"` ([layouts.md](layouts.md) "Dimmers") dims one light from
a fly-out fader on the deck. A deck that sends `caps.dimmers: true` in its hello opens the
fly-out; any other deck draws the key as a normal button and sends normal press/release
events, which the bridge maps to `light.toggle` on that light.

- Host → deck (layout `spec`): the item stays `"kind":"button"` and gains `"dimmer":true`,
  `"close_after":<s>` (always sent) and optionally `"fill_color"` and `"colors"` (the colour
  presets, `["#rrggbb", ...]`, up to 6; `[]` = none). Still look-only: the light's entity never
  reaches the deck.
- Host → deck (live state, part of the view: resynced on every connect and re-sent every
  `resend_interval`, like `tile`/`state`):
  `{"type":"level","id":"<button id>","value":42,"on":true,"dimmable":true}`.
  `value` 0..100 is HA's `brightness` (0..255) as HA's UI rounds it, 0 while off; `dimmable`
  is false only when HA's `supported_color_modes` is just `onoff` (then the deck treats the key
  as a plain toggle); `"available":false` is added while HA reports the light unavailable or
  unknown. The usual `state` line lights the key while the light is on.
  A light with colour adds (each only when it applies; older decks ignore them):
  `"kmin":2000,"kmax":6535` (it supports `color_temp`: HA's `min_/max_color_temp_kelvin`,
  2000..6500 if it doesn't say), `"kelvin":2700` (on and in colour-temperature mode: HA's
  `color_temp_kelvin`), `"color":true` (it has a colour mode: hs, xy, rgb, rgbw or rgbww) and
  `"rgb":"#ffa757"` (its colour now, HA's `rgb_color`, while on).
- Deck → host, while the fly-out is open:
  - `{"type":"dimmer","id":"<button id>","level":42,"final":false}` while the finger drags
    (at most one per 100 ms, only for a new level), and one with `"final":true` on release.
    The bridge calls `light.turn_on` with `brightness_pct` at most once per the button's
    `throttle` (default 0.3 s; the latest value wins) and always ends with the last value;
    `level` 0 calls `light.turn_off`.
  - `{"type":"dimmer","id":"<button id>","on":true|false}` from the fader's icon (on/off):
    `light.turn_on` / `light.turn_off` at once (a repeat within 0.5 s is ignored; it cancels a
    brightness value still waiting for its throttle window).
  - `{"type":"dimmer","id":"<button id>","kelvin":2700,"final":false}` from the colour
    temperature fader, paced like `level` (one with `"final":true` on release): the bridge calls
    `light.turn_on` with `color_temp_kelvin` (clamped to 1000..12000), throttled like the
    brightness but on its own (a kelvin drag never holds back a brightness value).
  - `{"type":"dimmer","id":"<button id>","rgb":"#ff3b30"}` from a colour preset: `light.turn_on`
    with `rgb_color` at once; it cancels a kelvin value still waiting. The on/off icon cancels
    both.
  - Opening and closing the fly-out send nothing: it is local UI like a picker. A level line
    for an id that isn't a dimmer in the deck's layout is logged and ignored.
- Debug (Android, no screen touch): `adb shell am broadcast -a com.navdeck.DIMMER_OPEN --es id
  <id>`, `... DIMMER_DRAG --ei level 40 [--ez final true]`, `... DIMMER_CLOSE`. A drag broadcast
  sends the same lines as a finger, so it really dims the light. (Opening shows the kelvin
  fader and presets too; there are no debug broadcasts for those.)

## Weather tiles (additive)

A layout tile with `type = "weather"` ([layouts.md](layouts.md) "Weather tiles") shows a
`weather.*` entity. A deck that sends `caps.weather: true` in its hello draws it; any other deck
draws a plain tile with the temperature.

- Host → deck (layout `spec`): the item stays `"kind":"tile"` and gains `"weather":true`. The
  entity never reaches the deck.
- Host → deck (live state, part of the view: resynced on every connect and re-sent every
  `resend_interval`): the usual `{"type":"tile","id":"<tile id>","text":"12°"}` for the
  temperature, plus `{"type":"weather","id":"<tile id>","icon":"rainy","sub":"14°/6°"}`.
  `icon` is a name from `deck/icons/` ("" = keep the layout's icon), `sub` is today's high/low
  ("" = draw the label). A deck ignores a `weather` line for an id that isn't a weather tile.
- The deck sends nothing for it: a weather tile is display-only, like any tile.

## Thermostats (additive)

A layout button with `type = "thermostat"` ([layouts.md](layouts.md) "Thermostats") shows one
climate entity: the room temperature, the setpoint and an action pill on the key, and a
pop-over (the dimmer's panels) with -/+, the HVAC modes, fan modes and presets. A deck that sends
`caps.thermostats: true` draws and opens it; any other deck draws a normal key whose press
only wakes its screen (the bridge maps it to a `backlight` wake, never to HA).

- Host → deck (layout `spec`): the item stays `"kind":"button"` and gains `"thermostat":true`
  and `"close_after":<s>` (always sent; default 15). The entity and the layout's mode lists
  never reach the deck.
- Host → deck (live state, part of the view like `level`), one line per thermostat:

  ```json
  {"type":"climate","id":"ac_thermostat","available":true,"current":20,"target":16,
   "step":1,"min":7,"max":35,"unit":"°C","mode":"heat",
   "modes":[["off","Off"],["heat","Heat"],["cool","Cool"],["heat_cool","Auto"]],
   "action":"heating","action_label":"Heating",
   "preset":"none","presets":[["none","None"],["away","Away"],["eco","Eco"],["boost","Boost"]],
   "fan":"Auto","fans":[["Auto","Auto"],["Silence","Silent"],["1","1"]]}
  ```

  (one line on the wire.) `current`/`target` are numbers or `null`; a dual-setpoint entity
  (`target_temp_low`/`_high`, no `temperature`) adds `low`/`high`, and the deck shows the
  range with -/+ inactive. `step` is HA's `target_temp_step` (default 0.5 °C, 1 °F),
  `min`/`max` its `min_temp`/`max_temp`. `modes`/`presets`/`fans` are `[id, label]` pairs,
  the labels already in the deck's language (the bridge's catalog, `bridge/i18n.py`
  `clim_*`; unknown names as HA spells them); `presets`/`fans` are left out when the entity
  has none or the layout hides them. `action` is HA's `hvac_action` (when the entity has
  none: `off` while off, else `idle`). While HA reports the entity unavailable/unknown the
  line is just `{"type":"climate","id":...,"available":false}`. The usual `state` line lights
  the key while the mode isn't `off`.
- Deck → host, from the pop-over:
  - `{"type":"climate","id":"<button id>","target":17}` on every -/+ press, with the new
    setpoint (the deck steps from what it shows, snaps to `step`, stays inside `min`..`max`,
    and shows it until HA reports it or 6 s pass). The bridge **debounces** these: one
    `climate.set_temperature` 1 s (the button's `debounce`, 0.2..5) after the last press,
    with the last value, and at least every 4 s while presses keep coming.
  - `{"type":"climate","id":"<button id>","hvac_mode":"cool"}`, `"preset_mode":"eco"` or
    `"fan_mode":"2"`: `climate.set_hvac_mode` / `set_preset_mode` / `set_fan_mode` at once
    (the same choice again within 0.5 s is ignored).
  - Opening and closing the pop-over send nothing. A line for an id that isn't a thermostat in
    the deck's layout is logged and ignored. -/+ send nothing while the mode is `off`.
- Debug (Android, no screen touch, nothing sent to HA): `adb shell am broadcast -a
  com.navdeck.THERMO_OPEN --es id <id>` and `... THERMO_CLOSE`, for screenshots.

## Waiting for the PC (deck only)

While no bridge is linked the deck app shows its last layout under a scrim with one panel: a
monitor and "Wacht op pc" / "Waiting for PC" (`waiting_pc` in `Strings.java`; a dot in the
monitor blinks). From the app's start that is at once; after a drop it comes 3 s later (a quick
relink doesn't flash it), and an open pop-over or confirm closes. Touches do nothing while the
link is down, those 3 s included. Nothing goes over the wire for it: a connection ends it.
Debug (looks only): `adb shell am broadcast -a com.navdeck.WAITING_SHOW [--ei s 10]`.

## Tap and hold (additive)

A layout button can have a hold action and ask for confirmation
([layouts.md](layouts.md) "Tap and hold"). No `proto` bump: everything is additive, and the
bridge's guard keeps old decks safe.

- Deck → host (`hello`): `caps.hold: true` = this app tells taps from holds, opens dimmer
  faders on hold (`flyout`) and shows the confirm overlay. A layout-aware deck without it
  (it reports `caps.pickers`) is refused layouts that use `hold`, `confirm` or
  `flyout = "hold"` (`--force` overrides).
- Host → deck (layout `spec`, button items, only when set, so other layouts keep their rev):
  `"hold":true` (has a hold action; which one stays on the bridge), `"hold_confirm":true`,
  `"confirm":true` (the tap), and for dimmers `"flyout":"hold"`.
- Deck → host, events:
  - A key with none of these sends `press` on touch-down and `release` on lift, as always.
  - A key with a hold, a confirm or a fader on hold sends nothing until it knows: a lift
    within 500 ms sends `press` then `release` (a tap); 500 ms down sends
    `{"button":"<id>","event":"hold","ts":…}` and nothing at the lift. A finger sliding off
    the key sends nothing.
  - After the confirm overlay's tick: the same lines, the action's one with
    `"confirmed":true` (`press` for a tap, `hold` for a hold; the `release` after a confirmed
    press carries none).
  - A dimmer with `flyout = "hold"`: the hold opens its fader locally (sends nothing), the tap
    is a `press`/`release`, which the bridge maps to `light.toggle` as for an old deck.
- Bridge: maps `hold` to the button's `hold` table (its own cooldown, apart from the tap's),
  and drops an event whose action has `confirm` unless it says `"confirmed":true`. An older
  bridge rejects the unknown `hold` event as a bad line and ignores `confirmed`.
- Debug (Android, looks only, sends nothing): `adb shell am broadcast -a com.navdeck.CONFIRM_SHOW
  --es id <id> [--ez hold true]` shows that key's confirm overlay (its tick still needs a real
  touch), `... --ei hold_bar 60` draws its hold bar at 60 % for 2 s.

## Camera overlay (additive)

A layout's `[camera.<id>]` ([layouts.md](layouts.md) "Cameras") shows a short live camera clip
in a window on the deck when a sensor fires (or a `type = "camera"` key is tapped). A deck that sends
`caps.camera: true` in its hello gets it; any other deck is skipped (the bridge logs that).
The picture doesn't travel on the main link: the deck listens on a second port, **device
`127.0.0.1:7071`**, which the bridge reaches with its own `adb forward tcp:0 tcp:7071` (adb
picks the host port; one per deck, reused). Neither deck's Android has `adb reverse`, and the
Desire Z has no USB network, so the deck can't fetch a URL from the PC: the bridge pushes.

Host → deck (main link):

- `{"type":"camera_overlay","id":"garage","label":"Garage","duration":15,"sound":"","port":7071,"w":352,"h":206,"window":0.9}`:
  open the camera window now. `label` is the title bar text (already in the deck's language);
  `duration` the seconds of live picture the bridge will send; `sound` a sound id from the
  deck's `caps.sounds`, `""` = its notification chime, `"none"` = silent (a camera key);
  `w`/`h` the video size that follows: the window's inner size, which the bridge works out from
  the deck's `caps.screen`, `window` (its share of the screen, informational) and the
  window's chrome: a title bar `round(0.12 * screen height)` px high and a border of
  `round(0.015 * screen height)` px (`TITLE_FRAC`/`BORDER_FRAC` in camera.py and
  CameraOverlay.java). The deck centres the window and draws the video 1:1; a `w`/`h` too big
  for a window (an older bridge sent the whole screen) is scaled down to fit. The same `id`
  again while it shows (a new trigger or key) extends it, with no second chime; another `id`
  replaces it (the old one reports `closed`, `replaced`).
- `{"type":"camera_close","id":"garage"}`: close it (after `duration` s of live picture).

Host → deck (camera port, one connection per overlay):

- First line `TDCAM1 {"id":"garage","w":480,"h":272}\n`, then frames: a 4-byte big-endian
  length and that many bytes of baseline JPEG, `w`x`h`, already cropped and scaled by the
  bridge. Length 0 = end of stream; over 512 KiB = refused (the deck drops the stream). Until
  the first live frame the bridge may send HA's still snapshot as the first frame.
- The deck accepts one stream at a time; a stream whose `id` isn't the open (or just
  announced) overlay within 3 s is dropped. The two sockets race, so the deck takes the id
  from the `camera_overlay` line the moment it reads it.

Deck → host (main link):

- `{"type":"camera","id":"garage","state":"shown","first_frame_ms":420}`: the first frame is
  on screen, `first_frame_ms` after the deck read `camera_overlay`.
- `{"type":"camera","id":"garage","state":"closed","reason":"close","frames":148,"fps":9.3}`:
  it closed. `reason`: `close` (camera_close), `tap` (a touch: the whole touch is swallowed,
  no key sees it), `stalled` (no new frame for 5 s after the first), `no_picture` (nothing
  15 s after opening), `timeout` (10 s past its time without camera_close), `link_down`,
  `replaced` (another camera opened). The bridge ends that stream; after a `tap` it sends no
  `camera_close`.

On the deck the camera window sits over the dimmed deck (which isn't touched and comes back as
it was): a frame in the keys' style, a title bar with a dot (grey until live, red once live),
the label and an X, and the video. **Any touch closes it** (`tap`: the X, the video or the
dimmed deck), and the whole touch is swallowed, so no key and no HA action fires while it
shows. It wakes a dimmed screen, also at night (quiet hours are the bridge's job), keeps it
awake while it shows, and plays the sound at the deck's volume. Frames are
decoded off the UI thread with `BitmapFactory` into RGB_565 bitmaps, two at a time, reused
from API 11 (Compat).

Debug (Android, nothing to HA): `adb shell am broadcast -a com.navdeck.CAMERA_OPEN --es id
garage [--es label Garage] [--ei duration 15] [--es sound none] [--ei w 352 --ei h 206]`
opens the window as the
line would (the picture comes from whoever connects to 7071), `... CAMERA_CLOSE` closes it.
