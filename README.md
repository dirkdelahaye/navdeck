# NavDeck

**Turn an old sat-nav, phone or tablet into a button deck for Home Assistant.**

An old Android device still has a screen, a touch panel and a speaker. NavDeck puts a small app
on it, connects it to your Windows PC with a USB cable, and shows your Home Assistant lights,
scenes, sensors and thermostats on it as keys and tiles, like a Stream Deck. The NavDeck app on
the PC sets everything up and keeps the decks running from the tray.

<!-- The deck in action, about 20 seconds. Record it as docs/media/deck.gif (docs/deck-gif.md
     says how), then replace this comment with:
     ![A NavDeck deck: a tap on a key switches a light, a dimmer slides out](docs/media/deck.gif) -->

![The example layout on a deck: temperature, humidity, power, car and weather tiles; a thermostat, a scene picker, screen and voice keys; lights with dimmers](docs/img/deck-example.png)

<sub>The [example layout](deck/layouts/example.toml) as the deck draws it (example values).
A tap on the thermostat opens its pop-over:</sub>

![The thermostat pop-over: set point, modes, fan speeds and presets](docs/img/deck-example-thermostat.png)

## Download

**[Download the latest NavDeck for Windows](../../releases/latest)**: `NavDeck-Setup-<version>.exe`
(Windows 10 or 11, 64-bit; installs for your user only, no admin rights needed).

> **Windows may warn you.** The installer isn't code-signed yet, so SmartScreen can say
> "Windows protected your PC". Click **More info**, then **Run anyway**. Each release lists the
> file's SHA-256 in `SHA256SUMS.txt` if you want to check it first.

NavDeck looks for a new version when it starts and once a day, and offers it on its Overview.
You can switch that off in *Settings › General*. Your decks update themselves.

## Your first deck

You need: a Windows 10 or 11 PC, Home Assistant, and an Android device from the list below
with a USB cable that carries data.

1. **Install NavDeck** and start it. The setup opens by itself.
2. **Connect Home Assistant.** NavDeck finds it on your network. It opens the page in Home
   Assistant where you create an access token, and you paste the token back.
3. **Prepare the device.** Switch on USB debugging (the setup shows you where), plug the
   device in and tap **Allow** on its screen. NavDeck can install the Android connection tools
   for you if they're missing.
4. **Add the deck.** NavDeck recognises the device, suggests a name and installs its app.
5. **Fill it.** Pick one or more rooms: NavDeck makes a layout from what's in them. Click a key
   to change it.

More detail: [docs/install.md](docs/install.md) and [docs/adding-a-device.md](docs/adding-a-device.md).

## Which devices work

Any Android device from **2.3.3 (Gingerbread)** up with a touchscreen and USB debugging should
work, phones and tablets alike. The deck itself never needs root.

| Device | Tested | Root | What works |
|---|---|---|---|
| **TomTom sat-navs with Android-based NAV4 software** (GO, Start, Via and Rider models of that generation) | GO 5000 (480×272, Android 4.0.3), in daily use | Needed, to reach the sat-nav over USB at all (a community rooting method) | Keys, tiles, dimmers, thermostat, camera pop-up, voice with Home Assistant Assist, sounds and screen dimming. NavDeck recognises the sat-nav and sets it up by itself. Other NAV4 models: expected to work, not tried yet. |
| **Android phones and tablets, 2.3.3 and newer**, such as the HTC Desire Z | HTC Desire Z (800×480, Android 2.3.3), not rooted | Optional | Keys, tiles, dimmers, thermostat, voice with Home Assistant Assist, sounds and screen dimming. The screen stays on and the deck shows over the lock screen. Without root, NavDeck can't switch it off from the PC: use its power button. |

Tried a device that isn't listed? [Open an issue](../../issues) with what you found; [docs/adding-a-device.md](docs/adding-a-device.md)
says what to look at.

## What a deck can do

- **Keys and tiles** for anything in Home Assistant: lights, switches, scenes, scripts, sensors
  with their units, the weather.
- **Dimmers** with a slide-out fader, **thermostats** with a pop-over, **pickers** that swap a
  row for a set of choices, and a confirmation for keys you don't want to hit by accident.
- **PC keys** for the PC the deck is plugged into, like a Stream Deck: start Discord or any
  program, press a hotkey, volume up and down, mute the speakers or the microphone (lit while
  muted), the media keys ([docs/layouts.md](docs/layouts.md#pc-keys-type--pc)). One switch
  in the app's Settings turns them all off.
- **A camera pop-up** when someone is at the door, **push-to-talk** through Home Assistant
  Assist, notification banners with a chime, and a screen that dims when nobody uses it.
- The deck only needs the USB cable to the PC: no Wi-Fi and no Google account on the device.
- Layouts are plain text files ([docs/layouts.md](docs/layouts.md)), in English or Dutch; one
  layout can run on several decks.

## For developers

```
 deck (Android app)  ── USB ──  NavDeck on the PC (Python host + bridge)  ── HTTPS/WebSocket ──  Home Assistant
                                         ▲
                               NavDeck Windows app (WinUI 3)
```

| Path | What it is |
|---|---|
| [`apps/android/`](apps/android/) | The deck app: one APK (Android 2.3.3 and up) for every deck. |
| [`apps/windows/`](apps/windows/) | The Windows app (WinUI 3, .NET 10) and its installer. |
| [`bridge/`](bridge/) | The PC side in plain Python: decks ↔ Home Assistant, the app's local API, tests. |
| [`deck/`](deck/) | The example layout, icons and the font. |
| [`docs/`](docs/) | [Install](docs/install.md), [layouts](docs/layouts.md), [protocol](docs/protocol.md), [adding a device](docs/adding-a-device.md), [the new-user journey](docs/user-journey.md). |

```powershell
cd bridge
python -m unittest discover -s tests    # the PC side's tests
```

The Windows app: [`apps/windows/README.md`](apps/windows/README.md). Releases come from a `v*`
tag: [docs/install.md › Releases](docs/install.md#releases-github).

## Licence

NavDeck is licensed under the [Apache License 2.0](LICENSE). It bundles the Material Symbols
icons and the Roboto font, both Apache 2.0 by Google; see [NOTICE](NOTICE) for these and for
what the Windows installer bundles. TomTom, HTC and other product names are trademarks of their
owners; NavDeck is not affiliated with them or with Home Assistant.
