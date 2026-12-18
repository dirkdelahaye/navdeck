# deck — shared layout data

Everything here is shared by every deck: the Android app in [`../apps/android/`](../apps/android/), the
bridge, and the Windows app's deck pictures.
Nothing in this folder is tied to one app or one device.

| Path | What it is |
|---|---|
| [`layouts/*.toml`](layouts/) | **The layout library.** Each file is one standalone, deployable deck screen: grid, keys, labels (EN/NL), icons, colours and the Home Assistant mapping. Deploy one with `python bridge/bridge.py deploy <name> --device <deck>`; see [`../docs/layouts.md`](../docs/layouts.md). The repo ships `example.toml` (every feature, example entity ids); your own layouts live in `%APPDATA%\NavDeck\layouts` (an installed NavDeck) or next to it here, git-ignored (a dev checkout). |
| [`icons/`](icons/) | Button/tile icons: Material Symbols SVG sources in `icons/src/`, rasterised to 144×144 white-on-transparent PNGs by `icons/build_icons.sh`. A layout's `icon = "<name>"` is one of these file names. |
| [`fonts/`](fonts/) | The UI font (Roboto Medium), with its license. |

## Who uses what

- [`bridge/`](../bridge/) reads `layouts/*.toml`: it pushes each deck the look of its layout and
  keeps the HA part itself.
- [`apps/android/`](../apps/android/) (the app every deck runs) draws whatever layout the
  bridge pushed and stores it on the device. It bundles `icons/` and `fonts/` as APK assets, so a
  new icon still needs an app rebuild (`apps/android/build.sh`).
- [`bridge/deckrender.py`](../bridge/deckrender.py) draws the same deck on the PC (the Windows app's
  mirror and layout editor) with the same icons and font.
