# Layouts: deploy layout X to deck Y

Status: **implemented** (approved and built 2026-11-30): `bridge/layouts.py`, `bridge/bridge.py`
(`deploy`, `layouts`, `fmt`, multi-deck), `deck/layouts/example.toml`, and the Android app
(`DeckLayout.java`, `Json.java`). Where the build differs from this design it says *As built*.
Not yet checked on the real deck: that needs the new APK installed and a first deploy.

A *layout* is a standalone, named file that describes one deck screen completely: which keys
exist, where they sit, what they look like, and what they do in Home Assistant. A *deck* is a
device running a deck app. Layouts are not owned by a deck: you **deploy** a layout to a deck,
the same layout can run on several decks, and switching a deck to another layout is just another
deploy.

```
deck/layouts/office.toml ──┐
deck/layouts/living.toml ──┼── bridge.py deploy office --device bureau ──► deck "bureau"
                           └── bridge.py deploy office --device keuken ──► deck "keuken"
```

## 1. Files

| File | Holds | Who edits it |
|---|---|---|
| `deck/layouts/<name>.toml` | One layout: grid, keys, tiles, labels, icons, colours, HA actions, feedback, notify entity. No host settings, no secrets. | You |
| `bridge/bridge.toml` | Host settings: HA URL, token file, poll/heartbeat intervals, adb path, language, and the `[devices.<name>]` table (serial, host port, default layout, optional language). | You |
| `bridge/decks.json` | Per deck: the deployed layout, the language in use, and the capabilities and layout/rev the deck last reported in its `hello` (§3). Written by `bridge.py deploy`, the running bridge and the tray app; git-ignored. | The bridge |

The library lives in `deck/layouts/` because `deck/` is already the shared, device-independent
asset folder (icons, fonts) and layouts reference those icons by name.

## 2. Layout file format

TOML, one file per layout, file name = layout id. Everything a deck needs to draw the screen and
everything the bridge needs to act on it is in this one file.

```toml
[layout]
title = "Bureau"            # shown in pickers; the id is the file name (office)
rows = 3
cols = 5
# optional look defaults; a deck uses its own defaults for anything left out
key_color = "#1e1f22"
icon_color = "#c8ccd2"

[notify]                    # optional: one-shot notifications pushed to the deck
entity = "input_text.navdeck_notificatie"

# --- tiles: display only -------------------------------------------------------
[tiles.temp]
row = 0
col = 0
label = "Temp"
icon = "thermometer"        # name of a PNG in deck/icons/ (no path, no extension)
icon_color = "#ff9e64"
entity = "sensor.office_temperature"   # HA part, unchanged from today
decimals = 1
suffix = "°C"

# --- buttons -------------------------------------------------------------------
[buttons.light_boven]
row = 2
col = 0
label = "Licht boven"
icon = "lightbulb"
active_color = "#3a2c10"    # key fill while active_when holds
active_icon_color = "#ffc94a"
type = "service"            # HA part, unchanged from today
service = "light.toggle"
target = { entity_id = "light.office_ceiling" }
state_entity = "light.office_ceiling"
active_when = { state = "on" }

[buttons.ac_temp_up]
row = 1
col = 2
label = "+1°"
style = "step_up"           # optional draw style: "key" (default), "step_up", "step_down"
icon_color = "#ff9e64"
type = "service"
service = "script.office_ac_step"
data = { delta = 1 }

# --- pickers: a local key that swaps its row for a set of choices ------------------
[pickers.modus]
row = 1
col = 0
label = "Modus"
icon = "device_thermostat"
options = ["ac_mode_off", "ac_mode_heat", "ac_mode_cool", "ac_mode_auto"]

[buttons.ac_mode_heat]      # no row/col: only reachable through the picker
label = "Heat"
icon = "heat"
active_color = "#5a2a12"
active_icon_color = "#ff9e64"
type = "service"
service = "climate.set_hvac_mode"
target = { entity_id = "climate.office" }
data = { hvac_mode = "heat" }
state_entity = "climate.office"
active_when = { state = "heat" }
```

Rules:

- **HA keys are exactly today's `[buttons.<id>]` / `[tiles.<id>]` keys** (`type`, `service`,
  `target`, `data`, `webhook`, `on_press`/`on_release`, `cooldown`, `state_entity`,
  `active_when`, `entity`, `decimals`, `suffix`, `format`, `state_labels`, ...). The bridge's
  existing parser handles them, so nothing about HA behaviour changes.
- **Look keys are new:** `row`, `col`, `label`, `icon`, `icon_color`, `color`, `active_color`,
  `active_icon_color`, `style`. `label` already exists for buttons; tiles gain it.
- **Gesture keys** (buttons): `hold`, `confirm` and a dimmer's `flyout`; see "Tap and hold".
- A button or tile with `row`/`col` is on the grid. A button without them must be listed in some
  picker's `options` (else the bridge refuses the layout: it would be unreachable).
- A picker is purely local to the deck: tapping it replaces its row with the option keys (left to
  right) until one is picked or the picker is tapped again. It sends nothing to the bridge. This
  is today's Android "Modus" behaviour made generic.
- Two items on the same cell, a cell outside `rows`×`cols`, an unknown icon name, or a duplicate
  id across `buttons`/`tiles`/`pickers` is a validation error. Validation runs on load, on
  `deploy`, and in `bridge.py --check`.
- `rows`/`cols` are a request: a deck sizes its keys to fit its own screen. The GO 5000 at
  480×272 keeps today's 72 px keys for 3×5.

### Screen keys (`type = "backlight"`)

A button can control the deck's own screen instead of Home Assistant. It never calls HA; the
bridge sends the deck a `backlight_set` ([protocol.md](protocol.md) "Backlight and power").

```toml
[buttons.screen_off]
row = 2
col = 4
label = { en = "Screen off", nl = "Scherm uit" }
icon = "power_settings_new"
type = "backlight"
level = 0          # 0..100; held until the next touch (0 = off)
# toggle = true    # instead: dim to `level` (default 0) when bright, wake when dimmed
```

Without `level` or `toggle` the key just wakes the screen. The next touch after a key dims
it always wakes the screen. On a black screen (level 0) that touch is swallowed, so it never
presses a key; on a dimmed one you can still read, it presses the key too. A screen key is written
in the layout's text; the demo deck only says what it would do. Idle dimming and the night schedule are not layout settings: they
are per PC, in the tray app's Settings ("Deck screen").

### PC keys (`type = "pc"`)

*Implemented* 2026-12-19. A key can act on **the PC the deck is plugged into** instead of Home
Assistant, like a Stream Deck: start a program, press a hotkey, change the volume, mute the
microphone. It never calls HA; the bridge does it on the PC (`bridge/pcaction.py`). The
example layout [`deck/layouts/pc-keys.toml`](../deck/layouts/pc-keys.toml) has one of each.

```toml
[buttons.discord]
label = "Discord"
icon = "forum"
type = "pc"
action = "open"
open = "discord://"          # starts Discord, or brings it to the front

[buttons.mic]
label = "Mic"
icon = "mic_off"
active_color = "#4a1616"     # lit while the microphone is muted
active_icon_color = "#ff5c5c"
type = "pc"
action = "mic_mute"

[buttons.vol_up]
label = "Vol +"
icon = "volume_up"
type = "pc"
action = "volume_up"
steps = 2                    # 2 presses of the volume key: 4% (default 1)
hold = { type = "pc", action = "volume_mute" }
```

| `action` | what a press does | its own keys |
|---|---|---|
| `open` | opens a program, a shortcut (`.lnk`), a file, a folder, a web address or an app link (`discord://`, `steam://`, `ms-settings:sound`), as a double-click or Win+R would | `open` |
| `run` | starts a program with arguments, without a shell | `run`, `args = ["--flag"]` |
| `keys` | presses a key combination, for an app's own hotkeys | `keys = "ctrl+shift+m"` |
| `volume_up`, `volume_down` | the volume keys (Windows shows its volume pop-up), 2% a step | `steps` (1..50) |
| `volume_mute` | mutes or unmutes the speakers; **lit while muted** | |
| `mic_mute` | mutes or unmutes the default microphone; **lit while muted** | |
| `play_pause`, `next_track`, `previous_track` | the media keys | |

- **Paths** may use `%LOCALAPPDATA%`-style variables and `~`. Forward slashes work.
  Discord, for example: `open = "discord://"`, or
  `run = "%LOCALAPPDATA%/Discord/Update.exe"` with `args = ["--processStart", "Discord.exe"]`.
- **Lit keys:** `volume_mute` and `mic_mute` keys (as the tap) follow the PC: the bridge looks at
  the mute state about once a second, so a mute from Windows or a headset button shows too.
  A `state_entity` on the key replaces that with an HA entity, as on any key.
- **Mic mute** mutes the Windows default recording device, so every app hears silence (Discord
  too, though its own mute icon stays off). To use Discord's own mute instead, set a keybind for
  it in Discord (*Settings > Keybinds*, "Toggle Mute") and put that on a `keys` key, for
  example `keys = "ctrl+shift+f13"`: F13..F24 are on no keyboard, so they never clash.
- **Key names** for `keys`: `ctrl`, `shift`, `alt`, `win`, then one of `a`..`z`, `0`..`9`,
  `f1`..`f24`, `space`, `enter`, `tab`, `esc`, `backspace`, `delete`, `insert`, `home`, `end`,
  `pageup`, `pagedown`, `up`, `down`, `left`, `right`, `printscreen`, `numpad0`..`numpad9`, ...
  Windows doesn't let a program press keys in a window that runs as administrator.
- **Which PC:** the one running NavDeck with this deck on its USB cable. To control another PC,
  plug the deck into that one (and install NavDeck there).
- **Switching them off:** the PC's owner decides, not the layout. In the Windows app,
  *Settings > General > PC keys* (on by default) turns every PC key off at once, live: a press
  then does nothing (the bridge logs "PC key ignored"), mute keys go unlit, and the PC's audio
  isn't read. Without the app, `pc_keys = false` under `[bridge]` in `bridge.toml` does the
  same; the app's switch can't turn it back on. A layout has no say in either: `[bridge]` is
  host-only, so a layout that asks for PC keys just gets dead keys on such a PC.
- **Safety:** the deck only sends the key's id; what it does is in the layout file on the PC,
  so a deck can't make the PC run anything else. Only put layouts from people you trust on a
  deck with PC keys, or switch PC keys off.
- `confirm`, `hold` and `cooldown` work as on any key (`hold` can be a `pc` action too). The
  demo deck only says what a PC key would do (or that PC keys are off), in both modes;
  `--dry-run` logs it.
- Keys, volume and mutes need Windows; `open` and `run` work on any PC. No deck app update is
  needed: a PC key is a plain key to the deck. The new icons (`forum`, `mic_off`,
  `volume_down`, `volume_off`, `headset_mic`, `play_pause`, `skip_next`, `skip_previous`,
  `keyboard`, `rocket_launch`, `open_in_new`) come with the next deck app.

### Tap and hold (`hold`, `confirm`)

*Implemented* 2026-11-30. Like Home Assistant's `tap_action` / `hold_action`, with an
optional confirmation. **No double tap:** the GO 5000's resistive touchscreen isn't good
enough to tell one apart reliably.

```toml
[buttons.light_boven]
type = "service"                 # the tap: the action keys directly on the button, as always
service = "light.toggle"
target = { entity_id = "light.office_ceiling" }
hold = { type = "service", service = "light.turn_on", target = { entity_id = "light.office_ceiling" }, data = { brightness_pct = 100 } }

[buttons.office_off]
type = "service"
service = "light.turn_off"
target = { entity_id = ["light.a", "light.b"] }
confirm = true                   # ask on the deck before the tap's action

[buttons.staanlamp]
type = "dimmer"
target = { entity_id = "light.office_floor_lamp" }
flyout = "hold"                  # hold opens the fader; a tap switches the light on/off
```

- **`hold`**: a table with the tap action's keys (`type`, `service`/`domain`, `target`,
  `data`, `webhook_id`, `include_event`, `level`, `toggle`, `timeout`) plus `confirm`.
  `type` is `service`, `webhook`, `voice`, `backlight` or `pc` (not `dimmer`: a fader opens from its
  own key, see `flyout`). Written inline (one line) by `fmt` and the editor, keys in that order.
- **`confirm = true`** (on the button: the tap; inside `hold`: the hold) asks on the deck
  first. Not on a tap that stays on the deck (a picker, a dimmer whose tap opens its fader).
- **`flyout`** (dimmers only): `"tap"` (default, as before: the tap opens the fader) or
  `"hold"` (the hold opens it and the tap toggles the light, like HA's tile card). A dimmer
  with `flyout = "hold"` can't also have a `hold` action; one with the fader on tap can.
- **On the deck** (`Gesture.java`):
  - A key without `hold` or `confirm` is untouched: press on touch-down, release on lift,
    exactly as before (so hold-to-move `press`/`release` tables in a legacy `actions.toml` keep
    working, and plain keys get no extra delay).
  - A key with a hold waits: lifted within **0.5 s** it is a tap, still down at 0.5 s it is
    the hold, which never also fires the tap. After 0.12 s a thin bar along the key's bottom
    edge fills up to the hold; at the hold the key clicks a second time. Sliding off the key
    cancels both.
  - **The confirm overlay** (Stream Deck terse, no text): a scrim over the deck and three keys
    in the grid's middle row, centred: the key's own icon (what will happen), a cross
    (cancel) and a green tick (go ahead). Never the tick on the key that asked, and touches in
    its first 0.3 s are ignored, so a bouncing finger can't confirm. A tap anywhere else or
    5 s without a touch cancels. Nothing goes to the bridge before the tick.
- **What goes to the bridge** ([protocol.md](protocol.md) "Tap and hold"): a tap of such a key
  is `press` + `release` at the lift, a hold is the new event `hold`, and a confirmed one
  carries `"confirmed":true`. **The bridge refuses** an action marked `confirm` without
  `confirmed` (logged "not confirmed on the deck"), so an older deck app can never skip the
  question. `cooldown` counts the tap and the hold apart.
- **Older deck apps** (no `caps.hold`): `deploy` and the running bridge refuse a layout that
  uses any of this ("the deck app has no hold or confirm; update it first"), as they do for
  other missing caps; `--force` pushes anyway (taps then work, holds and confirm keys don't).
- **Layout editor:** `confirm`, `hold` and a dimmer's `flyout` are written in the text tab (the
  key editor keeps them when you change a label or move a key). The demo deck does the same: hold the mouse button 0.5 s (the
  bar fills), and the confirm overlay is drawn on the demo; click the tick to go ahead,
  anywhere else to cancel. From the keyboard Shift+Space/Enter is the hold, and on the overlay
  Enter goes ahead and Esc cancels. With Live off it logs the call the hold would make
  ("lamp (hold)").

### Dimmers (`type = "dimmer"`)

A button can dim one light, like Home Assistant's dashboard dimmer. *Implemented* 2026-11-30.

```toml
[buttons.staanlamp]
row = 2
col = 1
label = { en = "Floor lamp", nl = "Staanlamp" }
icon = "floor_lamp"
active_color = "#3a2c10"
active_icon_color = "#ffc94a"
type = "dimmer"
target = { entity_id = "light.office_floor_lamp" }   # exactly one light
# fill_color = "#ffc107"   # the pill's fill (default HA's warm yellow)
# close_after = 10         # s without a touch before the fly-out closes (3..120)
# throttle = 0.3           # s between brightness calls while dragging (0.1..5)
# colors = ["#ff3b30", "#ff9500", "#ffd60a", "#34c759", "#0a84ff", "#bf5af2"]
#                          # a colour light's presets (up to 6; these are the default; [] = none)
```

- **The key** looks like a light toggle: lit in `active_color` while the light is on (the
  feedback defaults to `state = "on"` of the target; `state_entity`/`active_when` still
  override it), with the brightness in small type top left ("42%").
- **A tap opens a fly-out** (or a hold, with `flyout = "hold"`: then a tap toggles the light,
  see "Tap and hold"), as a picker opens its row: the deck's shared fly-out fader (the
  one the speaker and the sun under the traffic light open, `Fader.java`), over the dimmer
  key's own column and the full grid height, the rest of the deck behind a dark scrim. Stream
  Deck terse: the % on top ("Off" while off), a pill filled from the bottom in `fill_color`,
  and the key's icon at the bottom, lit while the light is on. Nothing else: no name, no
  "1 uur geleden" (the user found that too much for this UI), no separate buttons.
  - **Drag** anywhere on the pill: the finger's height is the level (absolute, like HA), drawn
    live. **Tap the icon** below the pill to switch the light on or off. **Close**: a tap
    outside the fader (swallowed: it never presses the key under it) or `close_after` seconds
    without a touch. The idle-dim rule still comes first: the first touch on a black screen
    only wakes it (on a dimmed but visible one it opens the fader too).
  - Why one column: it matches the speaker's and sun's faders, the full height gives ~2 px
    per %, enough to hit a level with a finger, and most of the deck stays in view.
- **Colour (HA's light card)**, driven by what HA says the light supports
  (`supported_color_modes`); a brightness-only light keeps the single column. *Implemented*
  2026-11-30.
  - **Colour temperature** (`color_temp`): a second fader in the next column, the same panel
    and size, its track a warm-to-cool gradient (bottom = the light's
    `min_color_temp_kelvin`, top = `max_color_temp_kelvin`) with a white thumb at the current
    temperature and the value on top ("2700K", in 50 K steps). It shows "--" and no thumb while
    the light is off or showing a colour; dragging it switches to that temperature (and on).
  - **Colour presets** (hs/xy/rgb*): a column of round swatches (`colors`, default red,
    orange, yellow, green, blue, purple) instead of a colour wheel: the screen is small and
    a finger is imprecise. A tap sets that colour; the swatch nearest the light's colour
    (within 20 degrees of hue) is ringed.
  - **Where**: the brightness fader stays over the key; the extra columns go to its right
    while they fit, then to its left (the staanlamp at column 1: columns 1, 2, 3).
  - **The key** shows the light's colour subtly: while on, its icon and the lit LED take the
    light's colour (HA's `rgb_color`; while dragging the kelvin fader, that temperature), and
    so does the brightness pill unless `fill_color` is set.
- **What goes to Home Assistant** (the bridge, `bridge/dimmer.py`): while dragging, the deck
  sends a level line at most every 100 ms, and the bridge calls `light.turn_on` with
  `brightness_pct` at most once per `throttle` (latest value wins), always followed by the value
  at release. 0 % calls `light.turn_off`. The on/off icon calls `light.turn_on` /
  `light.turn_off` (a second tap within 0.5 s is ignored). No call is ever queued behind a
  slow HA for long: they go through the bridge's normal dispatcher (stale ones dropped after
  `max_queue_age`).
- **Feedback** comes from the bridge's live HA state (`subscribe_entities`): HA's `brightness`
  (0..255) becomes 0..100 as HA's own UI rounds it, so the fader follows changes made
  elsewhere (the HA app, an automation) whenever it isn't being dragged. After a release the
  deck shows the finger's value for up to 2.5 s or until HA reports it, so the in-between
  states of the throttled calls never make the bar jump back.
- **Lights that can't dim** (HA's `supported_color_modes` is only `onoff`): validation can't
  know that offline, so the deck falls back to a plain toggle (the press maps to
  `light.toggle`), the bridge logs "dimmer can't dim" once, and the layout editor's live mode
  lists it as a warning on the key. Use a `service` button with `light.toggle` for those (the
  office ceiling light `light.office_ceiling` is one).
- **Older deck apps** (no `caps.dimmers`) draw it as a normal key; a press toggles the light.
  `deploy` only warns when a deck reports `"dimmers": false`.
- **Rules:** a dimmer needs `row`/`col` (it can't be a picker option), `target.entity_id` must be
  one `light.*` entity, `service`/`data`/`press`/`release` are not allowed on it, and the grid
  needs at least 2 rows. `colors` is a list of up to 6 `"#rrggbb"` colours. `fill_color`,
  `close_after`, `throttle` and `colors` are refused on other buttons.
- **Layout editor:** *Dimming light* in the key editor; `fill_color`, `close_after`, `throttle`
  and `colors` in the text tab. The demo deck opens the same fly-out (the Windows app: a brightness slider,
  a kelvin slider and the preset swatches when the light has them); with Live off a drag only
  logs the `light.turn_on` calls it would make (throttled like the bridge) and the sample light
  (a colour lamp at 2700 K) follows; with Live on it really changes the light.
- **Out of scope (follow-ups):** a full colour wheel, effects (`effect_list`, e.g. Hue's
  colorloop), a dimmer as a picker option, and dimming several lights from one key.

### Weather tiles (`type = "weather"`)

A tile can show a Home Assistant `weather.*` entity, like HA's weather card but Stream Deck
terse: the condition as an icon, the current temperature, and today's high/low in the label's
place. No condition text, no wind, no "updated x min ago". *Implemented* 2026-11-30.

```toml
[tiles.weer]
row = 2
col = 4
label = { en = "Weather", nl = "Weer" }   # shown until the high/low arrives
icon = "partly_cloudy_day"                # shown until the first condition arrives
icon_color = "#f5d061"
type = "weather"
entity = "weather.openweathermap"
# forecast = "none"   # "today" (default): high/low under the temperature; "none": the label
# decimals = 1        # the temperature's decimals (default 0: "12°")
```

- **The icon** follows HA's condition (`sunny`, `rainy`, `pouring`, `clear-night`, ...), mapped
  to Material Symbols icons in `deck/icons/` (`bridge.WEATHER_ICONS`, table in
  `deck/icons/SOURCE.md`), tinted with `icon_color`. An unknown condition, an unavailable entity
  or a deck without that icon keeps the layout's `icon`.
- **The temperature** is the entity's `temperature` attribute with a `°` ("12°", never "-0°");
  `--` while HA or the entity is unavailable, grey while the link is down, like any tile.
- **Today's high/low** ("14°/6°") comes from HA's `weather.get_forecasts` service (daily), which
  answers from the weather integration's own cache, so it costs no call to the weather service.
  The bridge asks once for all weather tiles, then at most every 30 min, at once when the layout
  gains a weather entity or the day changes, and 5 min after a failure. A failure is logged once
  and only drops the high/low; the icon and temperature come from the normal live state
  (`subscribe_entities`, REST polling as fallback) and never wait for it. Entities that have no
  daily forecast just show the label.
- **Rules:** `entity` must be one `weather.*` entity; `attribute`, `format`, `state_labels`,
  `state_formats`, `off_text` and `formatter` are refused on a weather tile (it draws itself);
  `forecast` is refused on other tiles. `type` on a tile is `"weather"` or left out.
- **Older deck apps** (no `caps.weather`) ignore the deck's `weather` lines and draw a plain
  tile with the temperature. `deploy` only warns when a deck reports `"weather": false`.
- **Editors:** the key editor offers *Weather* for a `weather.*` entity; `forecast` is set in the
  text tab. The looks-only demo shows a sample (12°, partly cloudy, 14°/6°), Live shows the real values.
- **Out of scope:** an hourly hint ("rain in 2 h"), a tap action (more-info), °F conversion
  (the entity's own unit is shown as a bare °).

### Thermostats (`type = "thermostat"`)

A button can be one climate entity, close to Home Assistant's thermostat card but Stream Deck
terse. *Implemented* 2026-11-30 (`bridge/climate.py`, `Thermostat.java`).

```toml
[buttons.ac_thermostat]
row = 1
col = 0
label = { en = "AC", nl = "Airco" }
icon = "device_thermostat"
type = "thermostat"
target = { entity_id = "climate.office" }        # exactly one climate entity
hvac_modes = ["off", "heat", "cool", "heat_cool"] # optional: which modes, in this order
# preset_modes = []        # optional; [] hides them (default: all the entity has)
# fan_modes = ["Auto", "1", "3", "5"]
# debounce = 1.0           # s after the last -/+ before set_temperature goes (0.2..5)
# close_after = 15         # s without a touch before the pop-over closes (3..120)
```

- **The key:** the room temperature large in the middle, the setpoint small top left (only
  while it runs) and an **action pill** at the bottom from HA's `hvac_action`: orange
  *Heating*, blue *Cooling*, yellow *Drying*, teal *Fan*, grey *Idle*/*Off*. Lit (fill and
  LED) in the current mode's colour while the mode isn't `off`. No name on the key: the pill
  replaces the label. Until the first `climate` line it is drawn as a plain key (icon, label).
- **A tap opens a pop-over** in the dimmer's style (*reworked 2026-12-01*: the first version
  took over the whole grid with keys): a scrim over the deck and key-column-wide panels as
  tall as the dimmer's, the first over the key, the rest to its right (to the left where
  they don't fit, as the dimmer's):

  | panel | content |
  |---|---|
  | setpoint | **+** (top third), the room temperature small, the setpoint large, the action pill, **−** (bottom third) |
  | modes | the HVAC modes as round icons with their name; the current one in its colour, ringed |
  | fan | a fan icon, then the fan modes as pills (the current one filled), if the entity has any |
  | presets | the presets as pills (the current one filled), if the entity has any |

  Choices that don't fit a panel (rows of at least 26 px) are left out: narrow them with
  `hvac_modes` / `preset_modes` / `fan_modes`. −/+ step by HA's `target_temp_step` inside
  `min_temp`..`max_temp`; the deck shows the new setpoint at once and the bridge sends one
  `climate.set_temperature` 1 s after the last press (docs/protocol.md "Thermostats"). They
  do nothing (greyed) while the mode is `off` (as HA's card hides the control) or for a
  dual-setpoint entity (which shows its range; out of scope for now). A tap outside the
  panels closes it (and presses nothing), as do `close_after` s without a touch and a
  layout change.
- **Labels** come from the bridge in the deck's language (`clim_*` in `bridge/i18n.py`:
  HA's standard modes, actions, presets and fan speeds); anything else is shown as HA names
  it.
- **Older deck apps** (no `caps.thermostats`) draw a plain key; a press only wakes the
  screen. `deploy` warns when a deck reports `"thermostats": false`.
- **Rules:** a thermostat needs `row`/`col` (not a picker option) and a grid of at least
  2 rows × 4 columns; `target.entity_id` is one `climate.*` entity; `service`, `data`,
  `press`/`release`, `fill_color` and `throttle` are refused on it, and `hvac_modes`,
  `preset_modes`, `fan_modes` and `debounce` on other buttons.
- **Layout editor (Windows app):** *Thermostat* in the key editor; those keys in the text tab. The demo
  deck opens the same columns as a flyout (as it does for a dimmer); −/+ are debounced like
  the bridge,
  and with Live off it only logs the `climate.*` calls it would make while a sample entity
  follows; with Live on it really changes the thermostat.
- **Out of scope (follow-ups):** dual setpoints (`target_temp_low`/`high`), swing modes,
  humidity targets, and a fader for the setpoint (−/+ keys were chosen: a 1 ° step on a
  7–35 ° range is 28 positions, which −/+ hit exactly and a 250 px fader doesn't).

### Cameras (`[camera.<id>]`)

#### The Cameras tab (Windows app)

*Layouts › Cameras* sets cameras up without the text (J13). *Add a camera* lists HA's cameras;
picking one adds it at once with NavDeck's choices, each changeable on the card:

- **Pops up when:** HA's motion, person and occupancy sensors, the camera's own (same device)
  first, then those in the same area, then the rest. Or **Never: only a key on the deck opens
  it**: then there is no `[camera.*]` table, just a `type = "camera"` key with its own `entity`.
- **Clip length** (`duration`, 15 s), **Size on the deck** (`window`: Full screen 1.0, Large
  0.9, Medium 0.75, Small 0.6; another value from the text shows as "98 % of the screen"),
  **Play a sound when it pops up** (off writes `sound = "none"`; a sound chosen in the text
  stays), **A key on the deck opens it** (a camera key in the first free cell, `camera = "<id>"`).
- **Show on the deck now:** shows it as set on the card, saved or not, on the deck chosen at the
  top (with its sound; ignores cooldown and quiet hours).
- **Remove camera:** the table and its keys; Undo brings them back.

Everything else in the table (`quiet_hours`, `crop`, `cooldown`, `early`, ...) is kept and
listed under "Also set by hand"; *Edit this camera in the text* opens the text tab on it.
Live video needs camera support (aiortc and PyAV, see [install.md](install.md) "Camera
overlay"); the tab offers the download when it isn't there yet.

#### The table

A camera table shows a short **live clip of a Home Assistant camera in a window on the deck,
when a sensor fires**: e.g. 15 s of the garage camera when it detects a person, with a chime,
like a notification. Then the deck comes back exactly as it was. The table itself isn't a key:
it takes no grid cell, and the deck's layout `spec` (and its rev) doesn't change. A
`type = "camera"` key (below) opens the same window by hand.

**The camera window:** the deck stays visible behind it, dimmed; the window has a frame in the
keys' style, a title bar with "● Garage" (the dot is grey until the picture is live, then red)
and an **X** in its corner. **Any tap closes it** (the X, the video, or the dimmed deck
around it): simple to hit on a small screen, and no touch ever reaches a key while it shows,
so no Home Assistant action can fire by accident. It closes by itself after `duration` s of
live picture.

```toml
[camera.garage]
entity = "camera.garage_fluent"              # the camera (HA streams it over WebRTC)
trigger = "binary_sensor.garage_person"      # show when this turns on (or a list)
early = "binary_sensor.garage_motion"        # optional: open the stream already on this
label = { en = "Garage", nl = "Garage" }     # the badge: "● Garage"
crop = [0, 0.41, 1, 1]                       # the part to show: left, top, right, bottom (0..1)
window = 0.9                                 # the window's share of the screen
duration = 15                                # seconds of live picture
sound = ""                                   # "" = the deck's chime, "none", or a sound id
cooldown = 60                                # don't show it again within 60 s of the last one
quiet_hours = ""                             # e.g. "23:00-07:00": triggers then are ignored
```

| key | default | |
|---|---|---|
| `entity` | (required) | a `camera.*` entity that HA can stream over WebRTC (its dashboard's live view works) |
| `trigger` | (required) | entity id or list; fires on a change **to** one of `trigger_states` (default `["on"]`), never on the value seen at (re)connect |
| `early` | none | entity id or list: when it turns on, the bridge opens the camera's stream already (warm), so the picture is there at once when `trigger` follows; kept open while it is on and `warm_s` (30) after |
| `keep_warm` | `false` | keep the stream open all the time (instant, but HA and the camera stream continuously) |
| `label` | the id | translatable; the badge text |
| `crop` | `[0, 0, 1, 1]` | the region of the camera picture, as fractions. For a ceiling fisheye, the lower band (`[0, 0.41, 1, 1]`) is where people walk |
| `window` | `0.9` | 0.5..1: the window's size as a share of the screen. The video inside keeps `crop`'s shape (on the GO 5000 the garage band is 352x206 in a 360x243 window; on the Desire Z 622x366) |
| `view` | `"fill"` | how the picture fills the video area: `fill` (cut to its shape, centred) or `fit` (letterboxed). The area already has `crop`'s shape, so this only matters when the camera's size isn't known yet |
| `duration` | `15` | 3..300 s of live picture (a new trigger while it shows extends it, without a second chime) |
| `sound` | `""` | `""` = the deck's notification chime (its Settings choice), `"none"`, or a sound id the deck lists |
| `cooldown` | `60` | 0..86400 s after a show starts in which new triggers don't show it again |
| `quiet_hours` | `""` | `"HH:MM-HH:MM"` (may cross midnight) on the PC's clock: triggers are ignored then |
| `fps` | `10` | at most this many frames per second to the deck |
| `quality` | `70` | JPEG quality 20..95 (~20 kB per 480x272 frame at 70) |
| `snapshot` | `true` | send HA's still picture first while the live stream is still opening (cold start) |
| `notes` | | free text |

- **Each deck gets its own size:** the bridge crops and scales to the window on the screen the
  deck reports (480x272 on the TomTom GO 5000, 800x480 on the Desire Z), using the camera's
  picture size, which it learns from one snapshot when the layout loads. Several decks showing
  one camera share one stream from HA.
- **Timing** (TomTom, measured 2026-12-01): a cold stream (HA opens the camera) shows the
  snapshot after ~1.4 s and live video after ~2.5–4.5 s; a warm one (`early` or `keep_warm`,
  or a trigger within 10 s of the last show) shows live video in ~0.3 s. About 1 s behind real
  time, 9–10 fps, ~25–30 % of the deck's CPU.
- **Nothing in HA changes:** the bridge reads states, the camera's snapshot and its WebRTC
  stream, as HA's own dashboard does. It needs extra libraries, fetched on first use (see
  [install.md](install.md) "Camera overlay").
- **Test without a sensor:** `python bridge.py camera garage [--device bureau]` (the Windows
  app's Activity page has a "Test camera" button) shows it now, ignoring cooldown and quiet
  hours. The bridge's log (Activity) has a line per trigger, skip and end, with the timings.
- Decks whose app has no `caps.camera` are skipped; a deck that isn't linked is skipped too
  (the other decks still show it).

#### Camera keys (`type = "camera"`)

A key that opens the same camera window on a tap: **no sound**, no trigger, no cooldown,
no quiet hours. A tap while another camera shows replaces it; a tap on the same camera's key
while it shows starts its `duration` again.

```toml
[buttons.camera_garage]
row = 1
col = 1
label = "Garage"
icon = "videocam"
type = "camera"
camera = "garage"            # a [camera.<id>] of this layout (its crop, window, duration)
# or, without a [camera.*] table:
# entity = "camera.garage_fluent"
# crop = [0, 0.41, 1, 1]     # optional, as in [camera.*]
# duration = 15              # optional (default: the [camera.*]'s, else 15)
# window = 0.9               # optional
```

- Set `camera` **or** `entity`, not both. `camera` must name a `[camera.<id>]` in the same
  layout; `crop`, `window` and `duration` on the key win over the table's.
- The key is an ordinary key on the deck (any icon; `videocam` is there for it). The bridge
  does the work, so it needs no newer deck app than the camera window itself.
- **Timing:** a tap shows HA's still picture after ~0.7 s and live video after ~2 s while the
  stream is cold (HA opens the camera); within 10 s of an earlier clip, or with `keep_warm`
  on its `[camera.*]`, live video comes at once. Keeping a stream open all day just for a key
  costs HA and the camera a constant stream, so it's off by default.
- Test without a tap: `python bridge.py camera camera_garage --key` (only ever runs a
  camera key's action, never an HA call).

### Translatable text (EN/NL)

Every user-visible string in a layout can be a plain string or a table of languages:

```toml
label = "Temp"                                   # same in every language
label = { en = "Ceiling light", nl = "Licht boven" }
title = { en = "Office", nl = "Bureau" }
state_labels = { heat = { en = "Heat", nl = "Verwarmen" }, cool = "Cool" }
off_text = { en = "Off", nl = "Uit" }
```

- Translatable keys: `title`, `label` (tiles, buttons, pickers; picker options are buttons, so
  they're covered too), `state_labels` values, `off_text`, and `suffix`. Ids, entities, services,
  colours and `format` strings are never translated (`format` only places the already-translated
  `{label}`).
- **Fallback:** the requested language, then `en`, then the first language listed in the table.
  A plain string is used for every language. Validation warns (not errors) when a table lacks
  `en`.
- **The bridge resolves the language before pushing.** The deck only ever gets plain strings, so
  it stays dumb and the pushed `spec` stays small. The language is part of the `spec`
  (`"lang":"nl"`), so it's part of the `rev`: changing the language changes the rev, and the
  bridge's normal "rev differs → push" rule re-pushes on its own. The deck's own built-in text
  (traffic-light details, the local voice banner) comes from the strings compiled into the app
  (`Strings.java`), in the language the bridge sends in its `settings` message
  (docs/protocol.md); before one ever arrived, the layout's `lang`.
- Tile values rendered by the bridge (`state_labels`, `off_text`) switch on the next poll; the
  voice banners the bridge composes ("Listening…") follow the deck's language at once.

#### Language: which one a deck gets

The first match wins, per deck:

1. **The tray app's toggle** (Settings → "Language / Taal", `language` in
   `%APPDATA%\NavDeck\settings.json`). The tray starts the bridge with `--deck-settings` on that
   file; when it has a `language` key, that language applies to **every deck this bridge (this
   PC) serves**. Saving the setting re-pushes each layout in the new language and sends the deck
   a `settings` message with `language`, all live.
2. `decks.json`, per deck, then its global `language` (what `bridge.py deploy --lang` writes).
3. `bridge.toml`: `[devices.<name>] language`, then `[bridge] language`.
4. `en`.

Why the toggle wins: it is the one switch the user sees, and a toggle that silently did nothing
because of an old per-deck value elsewhere would be worse than losing per-deck languages. Multiple
decks stay fine: each PC's tray app sets the language of the decks *it* serves. Decks with
different languages on one PC are still possible by running that bridge outside the tray app (or
without `--deck-settings`), where steps 2-4 decide. A settings.json without a `language` key
(older tray app) also leaves it to steps 2-4. The default is `nl`, so nothing changes until the
user toggles. `bridge.py decks`/`deploy` print the language from steps 2-4 only: they don't read
the tray's file.
- `notify` text comes from Home Assistant (`input_text.navdeck_notificatie`), so it's whatever
  language HA wrote. Translating it is HA's job, not the layout's.

### Editor-friendly format

A layout editor in the tray app (a follow-up, §7) must be able to read a layout, change it and
write it back without losing anything. So:

- **No meaning lives in comments.** Free text that should survive an edit goes in a `notes = "..."`
  key (allowed on `[layout]` and every item). Hand-written comments are fine but a program-written
  file may drop them.
- **One canonical order,** which `bridge.py fmt <layout>` writes and the editor uses: `[layout]`,
  `[notify]`, then `[tiles.*]`, `[pickers.*]`, `[buttons.*]`, `[camera.*]`; each group sorted by (row, col) with
  off-grid buttons last in picker-option order, then by id. Inside each table the keys follow a
  fixed order (look keys first: `row`, `col`, `label`, `icon`, `style`, colours; then HA keys);
  `target`, `data`, `active_when` and translated strings are inline tables.
  `fmt` on an already-formatted file changes nothing, and a test checks parse → write → parse gives
  the same layout.
- Unknown keys are kept (with a warning) instead of dropped, so a newer editor's fields survive an
  older bridge.
- **The first line points at the schema:** `#:schema <url of docs/layout-schema.json>`, which
  editors such as Taplo / Even Better TOML read to check and complete a layout as you type.

### The key editor (J12)

*Layouts › Keys* is the simple way to change a layout: pick a place, pick a thing from Home
Assistant, done. The page shows the deck as it looks (deckrender.py), sized to the deck's grid.

1. **Pick a place.** Every free cell shows a **+**. Click it (or move there with the arrow keys
   and press Enter) to add a key; click a key to change or remove it. Drag a key onto another
   cell to move it (onto a key: they swap), or use the *Move* arrows next to it (keyboard:
   Alt+arrows).
2. **Pick a thing.** A search box over what Home Assistant has, by area (no area last), each
   with its name, area, entity id and the icon its key would get. Typing filters on every word
   (name, id or area); Enter takes the first match. Things that make no sense on a deck are
   left out: config and diagnostic entities, hidden ones, and domains such as `update`,
   `automation`, `zone` or `number`. **Show all** lists them too (they can still show their
   state on a tile).
3. **What it does.** NavDeck places a key of the type that suits it at once, and offers the
   others that fit as cards with a tiny preview:

   | thing | suggested | also offered |
   |---|---|---|
   | light with brightness (any colour mode but `onoff`) | **Dimming light** (`type = "dimmer"`: tap on/off, hold for the brightness / colour panel) | On/off, Show value |
   | light without brightness, switch, fan, input_boolean | **On/off** (`<domain>.toggle`, lit while on) | Show value |
   | climate | **Thermostat** (needs a grid of 2 × 4 or more) | Show value |
   | camera | **Camera** (`type = "camera"`) | |
   | sensor, binary_sensor | **Show value** (a tile; on/off states in words: Open/Closed, Yes/No, On/Off) | |
   | weather | **Weather** (the weather tile) | Show value |
   | scene, script, button | **Run** (`scene.turn_on`, `script.turn_on`, `button.press`) | |
   | cover | **Open/close** (`cover.toggle`, lit while open) | Show value |
   | media_player that can pause | **Play/pause** (`media_player.media_play_pause`, lit while playing) | Show value |

   The label starts as the thing's name made short, Stream Deck style: the area's name and
   words such as "light" are dropped (the icon and the deck say those), at most about 12
   characters. Icon and colours are NavDeck's standard for that type and domain.
4. **The label** is the only field to type. Nothing else is in this editor: colours, the icon, a
   hold action, asking first (`confirm`), service data and the like are edits in the text.
   *Edit this key in the text* opens the text tab with the key's table selected. Changing the
   type of a key keeps its cell, label and `notes`; the rest becomes the new type's standard.
   A key made by hand that isn't one of these types (a picker, a step key, a webhook, a service
   with `data`) says so; it can still be moved, removed or relabelled.
5. **Another thing for the key.** *Change* next to the thing's name (under the key's name)
   opens the same search, with what fits the key first (*Fits this key*: for a thermostat the
   climate entities, for a dimmer the lights with brightness, ...; for a key made by hand, the
   same domain) and everything else below it. The key keeps its cell. When its type fits the
   new thing it stays that type, and whatever was still NavDeck's standard (the label made from
   the old name, the icon) follows the new thing, while a label typed by hand, colours, a hold
   action, `confirm`, `notes` and the like stay; the old entity id is replaced by the new one
   wherever the key mentions it (its target, a hold action's service data, a template). A thing
   that doesn't fit gets the suggested type, as a new key would, keeping a typed label and the
   `notes`. The key's id follows the entity when it was made from the old one
   (`office` → `attic`), else it stays.

Every change is saved at once, in the canonical form (so the other keys, with whatever was
written by hand, stay exactly as they were) and, like any save, shows on the decks that use the
layout. **Remove** asks nothing: **Undo** / **Redo** (Ctrl+Z / Ctrl+Y) step through this
session's changes, text-tab *Use* included. *Deploy to deck* puts the layout on another deck,
as before. *Try it* (folded away under the deck) is the demo deck.

One place decides all of this: [`bridge/key_types.py`](../bridge/key_types.py) (which types fit,
the suggestion, the label, the standard look, reading a key back). The starter layout (below)
builds its keys through it too. Host API: `GET ha/deck_entities`, `POST layouts/key`, and the
`place` / `set_type` / `set_label` / `set_entity` edit ops (docs/host-api.md).

### A starter layout from Home Assistant

*Layouts › New layout from Home Assistant…* (and the "Add a deck" wizard, through
`POST /v1/layouts/starter`, docs/host-api.md) builds a first layout from your own Home Assistant:

1. Pick one or more rooms (HA areas; an entity counts for its device's area when it has none of
   its own). NavDeck reads HA's area, device and entity registries over the websocket, read-only.
2. NavDeck proposes keys and tiles for this deck's grid (rows × cols from the deck's hello, else
   3 × 5): weather, temperature, humidity and power tiles first, then a thermostat per climate
   entity, a dimmer per light with brightness (an on/off key for one without), toggles for
   covers and switches, scene and script keys, a camera key per camera: the key editor's
   suggestions (`bridge/key_types.py`). Labels are short (the room's name and words like "light" are left out: the icon
   and the deck say those), with fitting icons and colours. Hidden, disabled, config and
   diagnostic entities are skipped. What doesn't fit is offered unticked.
3. Tick what you want; the preview follows. Name it and create it; tick *Show it on … now* to
   deploy it to the selected deck at once.

The proposal is `bridge/layout_ai.py` (`starter`); it's a normal layout file afterwards.

### Editing the file (by hand, or with an AI)

A layout is a plain text file, so any editor or AI can change it:

- **Layouts › Text** shows the file as it's stored, next to the deck picture. Edit it there, then
  **Validate** (lists the problems, each with its line, or says OK) or **Use** (puts it in the
  editor and saves it, only if it's valid; Undo goes back). Unknown entity ids get a "did you
  mean" from Home Assistant.
- **Show in Explorer** opens the layouts folder with the file selected. Open it in any editor, or
  give it to your AI, and save: the Layouts page reloads it (or asks first when it has unsaved
  changes), and the bridge re-pushes it to the decks that use it.
- The file's first line links [`docs/layout-schema.json`](layout-schema.json), a JSON Schema
  generated from `bridge/layouts.py` (`python bridge/bridge.py schema`; a test keeps them in step).
  Editors such as Taplo / Even Better TOML, and AIs, can check a layout with it. It's a little
  stricter than the parser (it refuses unknown keys, which do nothing); the parser still checks
  more (cells used twice, picker options, icons, the deck's size).

## 3. Wire protocol additions (protocol v3, backwards compatible)

Host → deck, new:

```json
{"type":"layout","id":"office","rev":"3f9c2a1b7d04","spec":{ ...look-only JSON... }}
```

`spec` is the layout with the HA parts stripped (no entities, services or tokens go to the
deck): `lang`, `title`, `rows`, `cols`, look defaults, and for every tile/button/picker its id,
position, label, icon, colours, style and (pickers) options, with every string already resolved
to `lang`. `rev` is the first 12 hex chars of the SHA-256 of the canonical `spec` JSON, so it
changes exactly when what the deck draws changes (including a language switch).

Deck → host, new:

```json
{"type":"hello","app":"android","app_version":"1.3","proto":3,
 "layout":"office","rev":"3f9c2a1b7d04",
 "caps":{"screen":[480,272],"density":160,"orientation":"landscape",
         "max_rows":4,"max_cols":6,"min_key_px":56,
         "styles":["key","step_up","step_down"],"pickers":true,
         "icons":["ac_unit","bolt","lightbulb","..."],"langs":["en","nl"]}}
{"type":"layout_ack","id":"office","rev":"3f9c2a1b7d04","ok":true}
{"type":"layout_ack","id":"office","rev":"3f9c2a1b7d04","ok":false,"error":"unknown icon 'foo'"}
```

(`hello` is one line on the wire; it is wrapped here for reading.)

- The deck sends `hello` as the first line of every bridge connection. `layout`/`rev` are empty
  when it is still on its built-in fallback.
- `caps` describes what the deck can show, so the bridge (and later the layout editor) can work
  without knowing the device model:
  - `screen`: usable pixels in the current orientation; `density`: dpi; `orientation`.
  - `max_rows`/`max_cols`/`min_key_px`: the largest grid the deck thinks is still tappable.
  - `styles`, `pickers`: which key styles and features this app version draws.
  - `icons`: the icon names built into this app; `langs`: languages of its built-in text.
  All fields are optional; a missing one means "unknown", never "unsupported". New fields can be
  added without bumping `proto`.
- The bridge stores the last `hello` per deck in `decks.json`, so caps are known even when the
  deck is offline (which the editor needs). `deploy` checks the layout against them: a grid bigger
  than `max_rows`×`max_cols`, an icon not in `icons`, or a `style` not in `styles` is refused
  with a clear message (`--force` overrides; the deck then falls back to label-only / plain key).
- On a `layout` message the deck validates it, writes it to its private storage (Android:
  `files/layout.json`, written to a temp file then renamed, so a power cut never leaves half a
  file), redraws, and answers `layout_ack`. On error it keeps the previous layout.
- On start the deck loads `files/layout.json` if present, else its built-in layout (today's
  office layout, compiled in). So a deployed layout survives reboots, app restarts and bridge
  restarts with no bridge connected at all.
- Old decks ignore `layout` (unknown type), and the bridge already ignores non-button lines from
  the deck, so old/new combinations keep working: they just don't switch layouts.
- `tile`/`state` ids that are not in the current layout are ignored, as today.

## 4. Deploying

"Deploy layout X to deck Y" means: record `Y → X` in `decks.json`, then make sure deck Y
shows X and the bridge maps Y's button presses with X's actions.

```
bridge.py deploy office --device bureau      # by friendly name
bridge.py deploy office --device 169.254.255.1:5555   # or by adb serial
bridge.py deploy --list                      # decks, their assigned and reported layouts
bridge.py layouts                            # the library, validated
```

What `deploy` does, step by step:

1. Load and validate `deck/layouts/office.toml`. Abort on any error, deck untouched.
2. Write `bureau → office` to `decks.json`.
3. If a bridge is running for that deck (its status file is fresh), stop there: the running
   bridge notices the change (it already watches its config for reloads), pushes the layout and
   switches its mapping. `deploy` waits up to 10 s for the status file to report the new rev and
   prints success or the deck's error.
4. If no bridge is running, `deploy` opens a one-shot connection itself (adb forward + connect),
   pushes the layout, waits for `layout_ack`, and disconnects. The deck now shows the layout and
   the next bridge start uses it.

The running bridge, per deck:

- On connect it reads the deck's `hello`. If the reported `rev` differs from the assigned
  layout's rev (or there is no `hello`: old deck), it pushes the assigned layout.
- It maps presses with the layout the deck has acknowledged. Until then it uses the layout named in
  `hello` if that is in the library, else the assigned one. This way a press during a switch never
  fires an action from the wrong layout.
- Editing a layout file that is deployed somewhere reloads it (as `actions.toml` does today) and,
  if its rev changed, re-pushes it. Saving `office.toml` updates every deck running `office`.
- Which layout is active on a deck: the bridge **asks the deck** (`hello`/`layout_ack`), and
  `decks.json` records what *should* be there. `deploy --list` and the status file show
  both, so a mismatch (e.g. deck offline during a deploy) is visible.

**Windows app** (`apps/windows`): its Layouts page has a deck picker and *Deploy*, which runs
the same deploy code through the host (it imports `bridge.py`, no separate implementation).

## 5. Multiple decks

```toml
# bridge/bridge.toml
[devices.bureau]
serial = "169.254.255.1:5555"   # adb -s serial
port = 7070                     # host side of adb forward; unique per deck
layout = "office"               # default when decks.json has no entry

[devices.keuken]
serial = "HT0BXRT01234"
port = 7071
layout = "living"
```

- A deck is addressed by its friendly name (the table key) or its adb serial; `--device` accepts
  either. With exactly one deck configured, `--device` is optional.
- The deck app always listens on device port 7070; each deck gets its own **host** port
  (`adb -s <serial> forward tcp:<port> tcp:7070`).
- One `bridge.py` process serves all configured decks: one link + poller per deck, sharing the HA
  client and token. `bridge.py --device bureau` runs just one. A deck that's unplugged just
  backs off and retries, as today, without affecting the others.
- The status file gets a `devices` map (link, HA status, assigned and reported layout per deck).
  Its existing top-level fields keep describing the first deck, so today's `tray.ps1` keeps
  working.

## 6. Migration

- `bridge/actions.toml` is split into `bridge/bridge.toml` (its `[bridge]`, `[homeassistant]`,
  `[state]` sections plus one `[devices.bureau]` entry using today's `adb_serial`/`port`) and
  `deck/layouts/office.toml` (its `[buttons]`, `[tiles]`, `[notify]`, plus the positions, icons
  and colours currently hardcoded in `MainActivity.java`). Same ids, same HA calls.
- `bridge.py` with no arguments uses `bridge.toml` if it exists, else `actions.toml`.
- **Legacy mode:** a config with `[buttons]`/`[tiles]` and no `[devices]` (today's
  `actions.toml`, or `-c some-old-file.toml`) still runs exactly as now: one deck, that inline
  mapping, nothing pushed. *As built:* `bridge.example.toml` was added; `actions.example.toml`
  stays as the reference for every HA option (and a valid legacy file). *Since 2026-12-01* the
  repo ships `deck/layouts/example.toml` (every feature, example entity ids) instead of the
  author's own `office.toml`; other `deck/layouts/*.toml` files are git-ignored, and an installed
  NavDeck keeps its library in `%APPDATA%\NavDeck\layouts`.
- *As built:* `bridge/actions.toml` is removed from the repo. An old `-c actions.toml` shortcut
  falls back to `bridge.toml` next to it, with a warning.
- The Android app keeps today's office layout compiled in as its fallback, so a fresh install
  shows the office screen before any deploy, and installing the new APK changes nothing visible
  until a layout is deployed.
- The first real deploy (`deploy office --device bureau`) should look identical to today; that's
  the acceptance check on the live deck.

## 7. Out of scope (follow-ups)

- **Pushing icon images:** layouts reference icons by name from the set built into the deck app
  (`deck/icons/`). A new icon still needs an app rebuild.
- **Multiple pages per layout,** per-layout poll intervals, and layout inheritance.
- **Layout editor**: *implemented* (2026-11-30), now the Windows app's Layouts page
  (`apps/windows`, through `bridge/navdeck_host`), `bridge/layout_editor.py` (logic, tested without a
  GUI in `tests/test_editor.py`), `bridge/deckrender.py` (drawing). User guide:
  `bridge/README.md` "Layout editor and demo deck". A grid sized from the chosen deck's stored
  `caps` (fallback: the GO 5000's), the icon folder as the palette (icons the deck didn't report
  are flagged by the caps check), and the real parser + canonical writer as load/save, so every
  saved file passes `fmt --check`. Nothing in the design above changed for it.
  - **Virtual demo before deploying** (asked 2026-11-30), *implemented*:
    - **Rendering:** at that deck's size from its stored `caps`, in the tray's language, from the
      same look-only `spec` the bridge pushes and the same `view` (`compute_view`) it sends.
      `deckrender.py` is the single PC-side copy of the deck's drawing rules (a port of
      `MainActivity.DeckView`); a test compares its constants with the Java so the two can't
      drift silently. Side by side with a `screencap` of the real deck showing `office` it matches
      key for key (positions, colours, icons, font, label fitting, lit keys, the picker's
      "Modus · Uit", the traffic light).
    - **Intentional differences:** text is FreeType (Pillow) instead of Skia: same font and sizes,
      slightly different anti-aliasing and hinting, and label fitting measures unhinted widths
      (so it can differ from the deck by a pixel right at the edge of fitting). The demo draws at
      1.5x with supersampling, so it is sharper than the panel. No sounds, no notification
      cycling, no "link quiet" timer; the traffic light shows the demo's own state (green in
      looks-only mode, HA's real reachability in live mode). The status and voice banners use the
      editor's text, not the deck's `Strings.java`.
    - **One Live toggle** decides what the demo does:
      - **Off (default), looks only:** placeholder/sample values, no HA traffic at all (the
        demo never creates an HA client or reader; a test asserts it with fakes). Pressing a key
        logs the exact service call it *would* make (domain, service, target, data, built by the
        bridge's own `build_request`) and changes the sample state, so toggles light up and
        picker options become active.
      - **On, real functionality:** tiles and button feedback come from the real HA states, and
        presses really call HA, exactly as the deck would (the bridge's `HAClient` /
        `HAStateReader`, the bridge's token). Confirmed once per window; a red border and a red
        "LIVE" tag mark it. Voice keys stay simulated in both modes.
    - **Validation:** flags parser errors per key (red outline), empty cells, unknown entities
      (404, live mode), cooldown (a press inside it logs "ignored (cooldown)"), picker behaviour
      (opens in place of its row, closes on a choice), and text that doesn't fit the key.
    - **Then deploy:** from the same window, to the chosen deck, through `bridge.deploy` (the
      code behind `bridge.py deploy`, which gained `--status-file` so it finds the tray's bridge,
      whose status file is `%LOCALAPPDATA%\NavDeck\status.json`, not `bridge/status.json`). The
      running bridge already reloads on `decks.json`/layout-file changes and re-pushes, so no
      restart is needed.
    - **Reuse, don't duplicate:** done as above; `mock_device.py` stays the text mock for tests.

## 8. Tests

- Tests use fixture files only: `bridge/tests/fixtures/layouts/*.toml` and a fixture
  `bridge.toml`. No test reads `deck/layouts/` or the real `bridge.toml`/`actions.toml`, and none
  talks to a real deck or HA (the existing `fake_ha.py` and `mock_device.py` stand in).
- Covered: layout parsing and validation errors, `spec` stripping (no HA data in it) and stable
  `rev`, legacy `actions.toml` still loading, `deploy` writing `decks.json` and pushing over
  a mock deck, ack/nack handling, `hello`-driven re-push on reconnect, mapping switching only after
  the ack, two mock decks on two ports with different layouts, and status-file shape.
- Also: language resolution and fallback (`nl` → `en` → first), a language change changing the
  rev and triggering a re-push, `caps` stored in `decks.json` and the caps check on `deploy`, and
  `fmt` being idempotent with a parse → write → parse round trip giving the same layout.
- `mock_device.py` learns `hello`, `layout` and `layout_ack`, and persists its layout to a temp
  file, so the reboot case is testable on the host.
- Android: the layout JSON parsing/validation is a plain Java class with no Android imports, so
  it can be unit-tested with `javac` on the host. The real-deck check (deploying `office`) only
  happens with your OK.
