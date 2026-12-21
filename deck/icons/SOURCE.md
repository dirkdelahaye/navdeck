# Icons

`src/*.svg` are from **Google Material Symbols**, Rounded style, filled (`FILL 1`), 48 px
variants, downloaded on 2026-11-21 from
`https://github.com/google/material-design-icons/tree/master/symbols/web/<name>/materialsymbolsrounded/<name>_fill1_48px.svg`.
They are licensed under the **Apache License 2.0** (see `LICENSE`, copied from that
repository). They are unmodified except for renaming (`<name>_fill1_48px.svg` →
`<name>.svg`).

`*.png` are generated from them by `build_icons.sh`, which paints the paths white and
rasterises them to 144×144 PNGs with an alpha channel using `rsvg-convert`. The deck tints
the white icons at runtime (`icon_color`, `active_icon_color`) and scales them down
to the key size.

The office layout's first keys:

| key | icon |
|---|---|
| temp | thermometer |
| humidity | humidity_percentage |
| pc_power | bolt |
| ac_status | ac_unit |
| ac_off | power_settings_new |
| light_boven | lightbulb |
| staanlamp | floor_lamp |
| werkmodus | work |
| office_off | light_off |

Exception: `src/mic.svg` (the office layout's `hal` push-to-talk key) is not from Material
Symbols; it was drawn for this project (simple paths in the same 960-unit viewBox).

Status tiles (car battery, bike range): `electric_car` and `electric_bike`, and the gaming key's `sports_esports`,
Material Symbols Rounded, filled, downloaded on 2026-12-01 the same way (rasterised with headless
Edge, as `rsvg-convert` wasn't on that PC; same 144×144 white-on-transparent result).

Extras for other layouts: thermostat, device_thermostat, mode_fan, heat, power,
electrical_services, desk.

Used by the deck app itself (not a layout): `volume_up` (the speaker under the traffic light,
the volume fader) and `light_mode` (the sun, the screen-brightness fader), Material Symbols
Rounded, filled, downloaded on 2026-11-30 the same way.

Weather tile (`type = "weather"`, docs/layouts.md): the bridge picks one of these per Home
Assistant condition, Material Symbols Rounded, filled, downloaded on 2026-11-30 the same way:

| HA condition | icon |
|---|---|
| sunny | sunny |
| clear-night | clear_night |
| partlycloudy | partly_cloudy_day |
| cloudy | cloud |
| fog | foggy |
| rainy | rainy |
| pouring | rainy_heavy |
| snowy | weather_snowy |
| snowy-rainy | rainy_snow |
| hail | weather_hail |
| lightning, lightning-rainy | thunderstorm |
| windy, windy-variant | air |
| exceptional | warning |

To add an icon, put another Material Symbols SVG (or any single-colour SVG) in `src/`
and run `sh build_icons.sh`. Any RGBA PNG can be used directly as well. Coloured PNGs
also work, because tinting multiplies the colours, so leave `icon_color` white for those.

Camera key (`type = "camera"`, docs/layouts.md "Cameras"): `videocam`, Material Symbols Rounded,
filled, downloaded on 2026-12-01 the same way (rasterised with `rsvg-convert` in WSL).

PC keys (`type = "pc"`, docs/layouts.md "PC keys"): `mic_off`, `volume_down`, `volume_off`,
`headset_mic`, `play_pause`, `skip_next`, `skip_previous`, `keyboard`, `rocket_launch`, `forum`,
`open_in_new`, Material Symbols Rounded, filled, downloaded on 2026-12-19 the same way (rasterised
with `rsvg-convert` from `librsvg2-bin`, via the exact `build_icons.sh` commands, only for these new SVGs).
