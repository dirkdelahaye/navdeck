# The new-user journey

How someone with a blank Windows PC, an old Android device and a Home Assistant install gets to a
working deck, and what NavDeck must do to make that frictionless. Each gap is written as a
feature (**J1**, **J2**, …), collected in the [backlog](#feature-backlog) at the end.

Written 2026-12-01, before the first public release.

## Who, and the goal

- **The user:** runs Home Assistant and can create a token in it. Has an old Android phone,
  tablet or sat-nav (Android 2.3+, rooted or not) and a Windows 10/11 PC. Has never used adb and
  shouldn't have to learn it.
- **The goal:** from "found NavDeck on GitHub" to "a deck on the desk that controls my lights" in
  **about 15 minutes**, with **no terminal, no file editing and no reading of docs** beyond the
  README.

## Principles

1. **Detect, don't ask.** NavDeck can see adb devices, their model, Android version, root and
   screen size, and Home Assistant's areas and entities. Ask the user only what it can't know,
   such as a name or a choice.
2. **Every failure has a next step.** No dead ends. A problem is shown in plain words, with a button
   that fixes it or exactly one instruction for the user.
3. **One path for all devices; profiles for the odd ones.** Known quirky device families (TomTom's
   Android-based NAV4 sat-navs) are recognised and handled automatically. Everything else takes the generic path.
4. **Root is optional and never our job.** NavDeck works without root and shows what root would
   add. It doesn't root devices; device pages link to community guides.
5. **Private by default.** Tokens stay on the PC, logs are scrubbed before they're shared, and
   nothing phones home except an opt-out update check against GitHub Releases.
6. **English first.** The app follows the Windows display language: Dutch when Windows is Dutch,
   English otherwise.
7. **Speak the user's language, not ours.** The parts inside NavDeck are none of the user's
   business. The user has **NavDeck** (the app on the PC), **decks** (their devices), their
   **Home Assistant** and **layouts**. Everything else stays behind the scenes, or under
   *Settings › Advanced* for people who want to look (**J27**):

   | Internal | What the user sees instead |
   |---|---|
   | bridge, host, supervisor | nothing: it's NavDeck. A deck is "Connected" or "Not connected". "Restart bridge" becomes **Reconnect**. "Bridge running · 7 h" goes away. |
   | adb, platform-tools | "Android connection tools" during setup (J4, J7). The term "adb" only appears under Advanced. |
   | deck app, APK, build | nothing: decks update themselves (J16). Only "Reinstall" in the ⋯ menu, and a version number under the deck's details. |
   | bridge config, `bridge.toml`, arguments, WSL | Advanced only, as "Developer options", hidden by default |
   | port, serial | never shown, except in the diagnostics zip (scrubbed) |
   | token | "Home Assistant access" during setup; the word token only appears where HA itself uses it |

## The journey

Each stage lists what the user does, what NavDeck does **today**, and the **target**.

### 1. Discover and download

- **User:** finds the repo or a forum post, reads the README, downloads the installer.
- **Today:** the README has a **Download** link to `releases/latest` and the SmartScreen note
  ("More info → Run anyway"). A `v*` tag builds and publishes the release: installer, APK
  signed with the decks' key, `SHA256SUMS.txt`, notes from the commits
  (`.github/workflows/release.yml`, [install.md › Releases](install.md#releases-github)). **J1
  is built**; the first tag is still to be pushed. Not built yet: the GIF's recording (J21 left it a spot) and signing (J2).
- **Target:**
  - The README opens with a 20-second GIF of a deck and a big **Download** link to the latest
    GitHub Release (**J1**). *The GIF's spot is ready (J21); the recording isn't made yet
    ([deck-gif.md](deck-gif.md)).*
  - A device compatibility list says what's known to work (**J21**, done 2026-12-01).
  - Windows SmartScreen will warn about an unsigned installer. Either it's signed (**J2**) or the
    README shows the warning with "More info → Run anyway" so it isn't a surprise.

### 2. Install

- **User:** runs `NavDeck-Setup-x.y.z.exe`.
- **Today:** a per-user install with no admin. It sets up a Start menu entry and an optional
  autostart. When adb is missing and winget is there, it offers a checked "Install Android
  connection tools (adb) with winget" with the licence line, and runs winget only if it stays
  ticked; otherwise the finish page links to Google's download (**J4, installer side, done
  2026-12-01**). **The app does too (J4, app side, done 2026-12-01):** setup's *Connection
  tools* step offers "Install Android connection tools", which runs `winget install
  Google.PlatformTools` after a dialog that names Google's licence, and looks again; without
  winget it links to Google's download and lets the user pick the unzipped folder. Host and
  bridge listen on 127.0.0.1 only, so there's no firewall prompt, and a test pins that
  (**J25, done 2026-12-01**).
- **Target:**
  - The installer offers **"Install adb (Google platform-tools) with winget"** as a checked
    option, with a one-line licence note. It only runs with the user's consent (**J4**). If
    winget isn't available, it links to Google's download.
  - NavDeck opens straight into Setup at the end.
  - Check that the first run triggers no Windows Firewall prompt: the host and bridge listen on
    loopback only (**J25**).

### 3. First run: welcome and Home Assistant

- **User:** connects NavDeck to Home Assistant.
- **Today (J5, J6, J26 done 2026-12-01):** a seven-step setup wizard opens on a first run (no
  token, or never finished and no deck), and from the tray and Settings. Welcome has the
  language (preselected from Windows) and the steps ahead. Home Assistant is found with mDNS,
  "Create a token in Home Assistant" opens `<url>/profile/security`, a pasted token is checked
  at once ("Connected to Home · Home Assistant 2026.11.3"), and the token is stored encrypted
  with DPAPI.
- **Target (J5, J6):**
  - A welcome page with the language (preselected from Windows) and the three steps ahead.
  - **Find Home Assistant automatically** with mDNS (`_home-assistant._tcp`) and list what's
    found. Typing a URL stays possible.
  - **"Create a token in Home Assistant"** opens `<url>/profile/security` in the browser and
    explains the two clicks needed there. NavDeck validates the pasted token straight away and
    shows the HA name and version.
  - The token is stored encrypted for the Windows user with DPAPI, not as a plain file
    (**J26**).

### 4. Prepare the device

- **User:** turns on USB debugging, plugs in the device, and allows the PC.
- **Today (J7 done 2026-12-01):** setup's *Prepare the device* step shows the USB-debugging
  steps for Android 4.2+, 4.0–4.1 and 2.3–3.x with icons and a drawn phone, and diagnoses
  live: no device, no driver (SetupAPI), USB debugging off (file transfer only),
  unauthorized, offline, too old, already a deck, or ready. J10 (recommended device settings)
  was dropped (2026-12-01).
- **Target (J7):**
  - **A guided page with pictures:** "Settings → About → tap Build number 7× → Developer
    options → USB debugging", with variants for Android 2.x/4.x and newer.
  - NavDeck **diagnoses what it sees** and says what to do:

    | Detected | Message |
    |---|---|
    | No USB device at all | "Plug the device in with a data cable (some cables only charge)." |
    | Windows sees an Android device, adb doesn't (no driver) | "Windows needs a driver for this device", with a link to the Google USB driver, or the vendor's for known models. Found by enumerating PnP devices with an ADB interface and no driver. |
    | adb: `unauthorized` | "Tap **Allow** on the device's screen (tick *Always allow*)." |
    | adb: `offline` | "Unplug and replug the device." |
    | adb: `device` | Go on to the next stage. |
  - ~~**Recommended device settings (J10)**~~ (dropped 2026-12-01): NavDeck offers to apply them over adb where the
    Android version allows: stay awake while charging, the longest screen timeout, and no lock
    screen (or explains the manual step). Charging guidance for always-on devices is included,
    and with root, charge limits (**J24**).

### 5. Add the deck

- **User:** says "yes, this one", gives it a name.
- **Today (J8 done 2026-12-01):** *Add a deck* (Overview, and setup's *Add the deck* step)
  lists the devices with model, Android version, root and a recognised model, refuses Android
  older than 2.3, suggests a name, writes the config with a free port, restarts, installs the
  deck app, waits for the hello and offers a layout (`docs/adding-a-device.md`). The J9 hook
  (`devices.profile_for`) gives a TomTom NAV4 sat-nav (matched by family traits, J9 done 2026-12-01) its
  `dismiss_overlays` and mic gain, and a sat-nav that adb doesn't list yet is found on its USB
  network link (Remote NDIS) and connected.
- **Target (J8, J9):**
  - **An "Add a deck" wizard**, also reachable from Overview, as designed in
    `adding-a-device.md`.
    - NavDeck lists the unclaimed adb devices with model and Android version, and refuses
      anything older than 2.3 with a clear message.
    - It suggests a name from the model ("Desire Z") and picks a free port.
    - It writes the config and restarts the bridge itself.
  - **Device profiles:** a known device family applies its own setup automatically. For
    TomTom's NAV4 sat-navs (GO, Start, Via and Rider models on TomTom's Android-based
    software), that means the USB network link, the "connected to your computer" overlay guard and
    mic gain. The user sees "Recognised: TomTom sat-nav; setting up its USB network". The
    profile matches the family (TomTom's boot program and NavKit), not one model. Unknown devices get
    the generic path, and root shows as a capability: "Root: yes, so switching off from the PC
    works".
  - **NavDeck boot screen (J30):** where a profile knows how, Add a deck offers "Show NavDeck
    when the deck starts" as a checkbox, on by default. On a NAV4 sat-nav that swaps the one
    PNG for its screen size, `splash_<w>x<h>.png` in TomTom's content folder (480x272, 800x480,
    480x800 or 908x480; see `bridge/profiles/tomtom-nav4/splash/`). It needs root and no system changes. NavDeck first keeps
    the maker's original on the device (`.orig`), and the deck card's ⋯ menu has "Restore the
    original boot screen". The wizard picks the image matching the device's screen size from a
    small set rendered from the source artwork and the Roboto wordmark.
    - A plain Android phone without root keeps its own boot animation, which would need a
      system-partition change. NavDeck doesn't offer it there.
    - The splash is NavDeck's own trademark-free design. The maker's original never goes into the
      repo.

- **Today (J31 with J30 inside it, built 2026-12-01):** after the install, a rooted device
  gets one question in *Add a deck*: "This device allows a full setup. Let NavDeck set it
  up?", with the list of what that does there, "Set it up" and "Not now". The deck card's
  details say "Full: starts by itself, turns off from this PC" or "Simple: runs while
  connected"; its ⋯ menu has "Set up fully…" (a simple deck that allows it) or "Restore the
  original setup". The steps come from the device profile (`devices.full_setup_for`,
  `navdeck_host/fullsetup.py`): on a NAV4 sat-nav the boot screen (the image for its screen,
  `bridge/profiles/tomtom-nav4/splash/`, the original kept as `.orig` on the device), starting with the device (the
  app's `BootReceiver`, now off until a full setup switches it on) and switching off from the
  PC and at PC shutdown; on any other rooted device the last two. A simple deck's app is
  started by NavDeck when the device connects. The mode is `setup = "full"` in the deck's
  config (`bridge.local.toml`); host API `decks/<name>/setup`. See
  [adding-a-device.md](adding-a-device.md#two-ways-to-run-a-deck-j31). The J30 checkbox below
  became part of the one question.
- **Two ways to run a deck (J31, decided 2026-12-01).** NavDeck splits on root, and the user
  sees it only as one question when the deck is added:
  - **Full setup (rooted devices).** Add a deck asks once, in plain words, something like
    "This device allows a full setup. Let NavDeck set it up?" with a short list of what that
    does. Never "adopt", "root install" or similar jargon. A yes does everything in one go:
    - the NavDeck boot screen on NAV4 sat-navs (J30), keeping the maker's original on the device;
    - the deck app starting by itself when the device starts;
    - switching the deck off from the PC;
    - whatever else the device profile knows for that family.
    The deck card's ⋯ menu can undo it ("Restore the original setup").
  - **Simple (no root).** NavDeck just runs the deck app while the device is connected, and
    starts it when the device connects. Nothing on the device is changed beyond installing the
    app.
  - **Battery:** no charge limit in either mode. A deck never unplugs (USB carries its
    connection), and on a NAV4 sat-nav the charger chip can't be reached; see J24.

### 6. Install the deck app

- **User:** waits.
- **Today:** one click installs the bundled APK and waits for the deck's hello. In *Add a deck*
  it's part of the flow, with steps (saving, setting up the device, waiting for the hello,
  ready) and the common install errors in words.
- **Target:**
  - Part of the wizard, with a progress bar: copying, installing, starting, saying hello.
  - On failure it shows the reason in words, such as storage full, a signature clash with an
    older install, or the install being blocked.
  - The deck shows "Wacht op pc" / "Waiting for PC", then the layout.

### 7. First layout

- **User:** wants their own lights on it, not the example's fake entities.
- **Today:** a new deck gets `example.toml`, whose entities don't exist in the user's HA. The
  layout editor exists.
- **Done (J11, J29, 2026-12-01):** *New layout from Home Assistant…*, and the layout file as
  text: a text tab (Validate, Use), *Show in Explorer*, a reload when the file changes on disk and
  `docs/layout-schema.json`: see docs/layouts.md "A starter layout from Home Assistant" and
  "Editing the file".
- **Done (J12, 2026-12-01):** the key editor replaces the form full of fields: click a **+**
  on the deck picture, pick a thing from HA (search, by area), and NavDeck places the key type
  that suits it (dimming light, on/off, thermostat, camera, show value, weather, run, open/close,
  play/pause), with the other types that fit as cards with a preview. The label is the only
  field; colours, icons, hold actions and the like are text-tab edits, one click away. Saved at
  once, Undo/Redo, Remove without a question: see docs/layouts.md "The key editor".
- **Target (J11, J12):**
  - **A starter layout from their own HA.** The user picks one or more areas ("Office"), and
    NavDeck fills the grid that fits this deck's screen with what's there:
    - lights become dimmer keys;
    - climate becomes a thermostat key;
    - temperature and power become tiles;
    - a weather entity becomes the weather tile;
    - scenes and scripts become keys.

    The user ticks what they want, deploys, and is done.
  - In the editor, **no entity id is ever typed by hand**: pick a place, pick a thing from HA,
    NavDeck picks the key type and its look (J12, done).
  - **The layout file as text (J29).** Many users will edit the file themselves, or have their
    AI do it. So next to the visual editor:
    - **A text tab** shows the layout as it is stored (a plain TOML file), editable, with two
      buttons: **Validate** (the problems in plain words, each with its line: "Key “kitchen” sits
      on row 3, but this deck has rows 0–2", "“light.kitchn” isn't in Home Assistant. Did you
      mean “light.kitchen”?") and **Use** (applies it, only when valid). Nothing AI-specific in
      the UI.
    - **Show in Explorer** selects the file in Windows Explorer, to open it in any editor or hand
      it to an AI; NavDeck reloads it when it changes on disk.
    - **A published schema:** `docs/layout-schema.json` (JSON Schema for the TOML), linked from
      the layout file's first comment line, so editors and AIs can check a layout on their own.

### 8. Extras: camera, voice, sounds

- **Today:**
  - The camera overlay is configured in the layout file, or on the **Cameras** tab of Layouts
    (J13, done 2026-12-01).
  - Its libraries download by themselves once a deck's layout has a camera, with a progress bar
    on the Cameras tab (J23; until 2026-12-23 only after the user agreed).
  - Voice works through HA Assist.
  - There's a "Test camera" menu.
- **Done (J13, J23, 2026-12-01):** *Layouts › Cameras* lists the layout's cameras. *Add a camera*
  picks one from HA; NavDeck suggests what makes it pop up (the camera's own person or motion
  sensor first, then one in the same room) or "only a key opens it", and sets clip length
  (15 s), sound (on), size (Large) and a key on the deck. *Show on the deck now* tests it as set
  there. Quiet hours, cropping and the like stay in the text tab. When live video needs camera
  support, the tab says what it is (about 34 MB, from PyPI, kept on this PC), names the
  licences (BSD; FFmpeg inside PyAV is GPL), shows the download's progress (it starts by itself
  once the camera is on a deck, or with a button), and offers Try again when it fails. See docs/layouts.md "The Cameras tab".
- **Target:**
  - **A camera setup page (J13):** pick a camera and a trigger sensor from lists, test it, and
    set duration, sound and quiet hours. Done in the app, not in TOML.
  - **The camera libraries (J23)** download with consent and a progress bar ("Camera support,
    about 40 MB"), naming the GPL FFmpeg they carry.

### 9. Everyday use

- **Today:**
  - Autostart, reconnect after a replug, a tray icon and the per-deck health.
  - Decks update their app by themselves (J16, done 2026-12-01; see below).
  - Deck-off at PC shutdown, opt-in, where root allows it.
- **Target:**
  - **NavDeck updates itself (J15, done 2026-12-01):** it checks GitHub Releases at start and
    once a day (with a switch to turn that off), shows "NavDeck 1.2.0 is available" on the
    Overview, and **Update** downloads, checks and runs the new installer; NavDeck starts again
    by itself.
  - **The deck app is never the user's job (J16).** When a deck says hello with an older build
    than the one NavDeck carries, NavDeck updates it by itself:
    - It waits for a quiet moment: right after the deck connects, or after a minute without
      touches. Never during a camera overlay, a voice question or a fly-out.
    - It takes the device lock, so it never collides with anything else.
    - Afterwards the activity log gets one line, "Office deck updated to 1.2.0". There's no
      dialog.
    - Only a failure that repeats shows up as a notification, with the reason and a Retry button.

    The "Deck-app bijwerken" button goes away. A **"Reinstall deck app"** in the deck card's ⋯
    menu stays for troubleshooting. A dev checkout updates its decks by itself too: it builds
    main's APK in WSL when main moves on, then rolls it out the same way.

    **Done (2026-12-01).** How it works: the bridge publishes each deck's `activity` in
    status.json (when the link came up, the last input, and `busy`: a camera window, a voice
    question, a notification banner). The deck's own fly-outs, confirms and banners all close
    within ~10 s of the last touch, so "a minute without input" covers them, also on the old
    builds that need the update. The host (`navdeck_host/autoupdate.py`) installs the bundled
    APK (a dev checkout: `[install] apk`, else build.sh's output `../deckapp-build/navdeck.apk`)
    at a quiet moment, under
    the device lock, and writes "Office updated to 1.2.0" to History and host.log. It retries
    after 2 and 10 minutes; the third failure in a row stops it with a notification that has
    **Retry**. A deck that comes back on its old build after the install, or falls back to an
    old build later, stops it at once (no install loops). `[install] auto_update = false`
    turns it off. The ⋯ menu has **Reinstall** (and **Retry update** after a stop); the
    details show **Version** (the build stamp now carries the version). The out-of-date
    notification is gone.

    **Dev checkout (2026-12-07).** A checkout keeps its decks current without anyone pressing
    Reinstall. When git `main` is newer than the target APK's stamp (and its app sources
    changed), the host runs `apps/android/build.sh` in WSL in the background: one build at a
    time, at most once per main commit, never while the device lock is taken, and only while the
    checkout has main checked out (a `-dirty` tree is built as it is and stamped `-dirty`).
    Installs wait for the build, then the new APK rolls out at a quiet moment as above. Build
    failures follow the install rule: quiet retries, one notification after three in a row,
    **Retry update** on the deck builds again. Meanwhile the Version row says "updating…" (or
    "update waits for a quiet moment"). `[install] apk` pins an APK (no building) and
    `[install] auto_update = false` turns it all off; only then does the row keep the quiet "not
    the current version" hint.
  - **Backup and move to a new PC (J19):** export and import of config, layouts and deck names,
    with the token left out.

### 10. When something breaks

- **Today:** logs in `%LOCALAPPDATA%\NavDeck`; the activity page.
- **Target:**
  - ~~A health check page (J18)~~ and ~~"Copy diagnostics" / "Report an issue" (J17)~~:
    **dropped (2026-12-01)**. NavDeck isn't a software company; the errors in the app say what
    to do, and the logs stay where they are.

### Later: beyond one cable

- **Wi-Fi decks (J20):** pair a deck over the network with a pairing code shown on the deck, so
  every deck doesn't need a USB cable to this PC. The bridge listens on the LAN only for paired
  decks.
- **Try before you have a device (J22):** a virtual deck in the app (the editor's demo) that uses
  the user's own HA.

## Feature backlog

**Priority:**
- **P1:** needed for a stranger to get a deck working.
- **P2:** removes friction.
- **P3:** nice to have.

**Size** is rough: S is about a day, M a few days, L a week or more.

| ID | Feature | Stage | Priority | Size | Depends on |
|---|---|---|---|---|---|
| J1 | GitHub Releases: a CI release job (app, installer, prebuilt APK; APK signing key as a CI secret) and a README download link. **Built** (2026-12-01); the first tag waits for the public repo | 1 | P1 | M | — |
| J2 | Code-sign the installer and the exe (certificate or Azure Trusted Signing), or document SmartScreen | 1 | P2 | S–M | J1; **decision: cost** |
| J4 | Installer: optional "install adb with winget", with consent. **Done 2026-12-01** (installer and app) | 2 | P1 | S | — |
| J25 | Check there's no firewall prompt on first run (loopback only). **Done 2026-12-01**: nothing binds wider; `test_loopback.py` pins it | 2 | P1 | S | — |
| J5 | Setup wizard: welcome, language, the step overview, opens after install. **Done 2026-12-01** | 3 | P1 | S | — |
| J6 | HA: mDNS discovery, a "create token" deep link, validation shows HA name and version. **Done 2026-12-01** | 3 | P1 | M | — |
| J26 | Token stored with DPAPI instead of a plain file. **Done 2026-12-01** | 3 | P2 | S | — |
| J7 | Device-prep guide with pictures, and diagnosis: no USB, no driver, unauthorized, offline. **Done 2026-12-01** | 4 | P1 | M | — |
| J10 | ~~"Apply recommended device settings" over adb (stay awake, timeout, lock screen)~~ **Dropped (2026-12-01)** | 4 | — | — | — |
| J30 | NavDeck boot screen from the device profile (NAV4: swap `splash_<w>x<h>.png` for its screen, keep `.orig` on the device), undone from the ⋯ menu, an image per screen size rendered from the source artwork. **Done 2026-12-01 as a step of J31's full setup** (no checkbox of its own; "Restore the original setup" undoes it): `bridge/profiles/tomtom-nav4/splash/navdeck_<size>.png` for 480x272, 908x480, 800x480_par_1135 and 480x800 (`render.py` there); the GO 5000's 800x480 file is `splash_800x480_par_1135.png` (a pixel aspect of 1.135), so the image is drawn 908 wide and squeezed. Only 480x272 is checked on a real screen | 5 | P3 | S | J9 |
| J24 | ~~Charging guidance; charge limit on rooted devices where possible~~ **Parked (2026-12-01).** Guidance is moot: a deck never unplugs, USB carries its connection. On the GO 5000 the charger (TI TPS65217, i2c bus 1, address 0x24) has a charging on/off bit, but nothing can reach it: Android's power-supply files are read only, every writable mount is forced `noexec` (even a fresh tmpfs), `/system` can't change, Java can't do i2c ioctls, and the kernel's regmap debug view is empty. The only path left is a kernel module built from TomTom's GPL kernel source (3.2.0, modules load, no signing): large and risky. A non-rooted phone has no way at all | 4 | — | — | — |
| J8 | "Add a deck" wizard: host API `GET /adb/devices`, `POST /decks`, app UI. **Done 2026-12-01** | 5 | P1 | M | — |
| J9 | Device profiles: known device families get their settings automatically (TomTom NAV4 sat-navs first, matched by family, not by one model). **NAV4 part done 2026-12-01**: `devices.profile_for` matches the family by any one trait (manufacturer TomTom, `tt_boot_anim`, a NAV4 package, the RNDIS serial), id `tomtom-nav4`, shown as "TomTom sat-nav", same keys as the GO 5000 had; *Add a deck* `adb connect`s a sat-nav on the USB network (Remote NDIS adapter at 169.254.255.x). Other families: still open | 5 | P2 | M | J8 |
| J11 | **Done (2026-12-01).** Starter layout from HA areas, sized to the deck's grid | 7 | P1 | M–L | J8 |
| J12 | **Done (2026-12-01).** A simple key editor: pick a cell, pick a thing from HA (search, by area; config/diagnostic/update entities only under "Show all"), NavDeck suggests the key type (`bridge/key_types.py`, shared with J11) and the alternatives as cards with a preview; only the label is typed, the rest is in the text tab; saved at once with Undo/Redo. Replaces the old form of fields | 7 | P2 | M | — |
| J29 | **Done (2026-12-01).** The layout file as text: a text tab with Validate and Use (line-precise problems, "did you mean" for entity ids); *Show in Explorer*; a reload when the file changes on disk; a JSON Schema for the layout format | 7 | P1 | M | — |
| J13 | **Done (2026-12-01).** Camera setup on the *Cameras* tab of Layouts: pick a camera from HA, the trigger NavDeck suggests from the same device or area (or "only a key opens it"), test it on the deck, clip length, sound, size and a key; saved at once with Undo; the rest in the text tab (`bridge/camera_setup.py`, host `ha/cameras`, `layouts/cameras`, `set_camera`, `camera/test`). Quiet hours stay a text-tab edit | 8 | P2 | M | — |
| J23 | **Done (2026-12-01).** Camera support downloads by itself once a deck's layout has a camera of the user's Home Assistant (until 2026-12-23: only with the user's yes). The Cameras tab says what and how big (~34 MB), a licence line, a progress bar, a clear error with Try again (host `camera/libs`; the app's bridge never fetches by itself: `NAVDECK_CAMERA_LIBS_ASK`) | 8 | P2 | S | — |
| J14 | English default; follow the Windows display language. **Done 2026-12-01**: app, host, deck and installer follow Windows (Dutch when Windows is Dutch, else English) until a language is picked in Settings ("Same as Windows" is the default choice); a `[devices.*]`/`[bridge] language` still wins over Windows; the deck falls back to its own locale, then English | 3 | P1 | S | — |
| J28 | Drop the **Wake screen** button. It can't work when it matters: in standby the device turns USB off, so the button can't reach it. A dimmed deck wakes on a touch anyway. While a deck is linked, the deck card shows the screen level only. When a deck drops off right after it was linked and on battery, the card says "Asleep: press its power button" instead of "Not connected". **Done 2026-12-01**: no Wake screen in the fly-out, tray menu or deck card (the host API keeps `deck/wake`); the host flags `asleep` (link dropped, last power report on battery, under 10 min old) and the card, deck list and fly-out say it | 9 | P2 | S | — |
| J27 | Plain-language pass over the app, tray and notifications: no bridge, adb, APK, deck app, config, port or WSL outside *Settings › Advanced* (about 70 strings mention "bridge" today, plus adb, deck app and config). "Restart bridge" becomes "Reconnect"; developer settings move to a hidden Developer section. **Done 2026-12-01**: every EN/NL string, the tray, toasts, host errors and the deck's own texts; *Settings › Advanced* shows Reconnect, the activity log and About, with the bridge config, arguments, adb and the bridge log in a collapsed *Developer options*. `tests/test_i18n.py` `PlainLanguageTests` fails on jargon outside that allow-list | all | P1 | M | — |
| J15 | **Done (2026-12-01).** Update check against GitHub Releases at start and once a day, on by default with a switch and **Check now** in *Settings › General*; a calm notice on the Overview and one notification per version; **Update** downloads the installer with progress, checks its SHA-256 (asset digest or `SHA256SUMS.txt`), runs it silently and NavDeck starts again (`Updates.cs`, `UpdateService.cs`, `NavDeck.iss` `/NAVDECKUPDATE=1`). Developer builds never check. The repository is named once, in `REPOSITORY` ([install.md](install.md#updates-of-navdeck-itself-j15)) | 9 | P2 | M | J1 |
| J16 | **Done (2026-12-01).** Deck app updates itself, quietly and at a safe moment, whenever its build is older than NavDeck's. The button becomes "Reinstall" in the ⋯ menu | 9 | P1 | S–M | — |
| J19 | Export and import config (move to a new PC) | 9 | P3 | S | — |
| J18 | ~~Health check page with Fix buttons~~ **Dropped (2026-12-01)** | 10 | — | — | — |
| J17 | ~~"Copy diagnostics" (scrubbed) and "Report an issue"~~ **Dropped (2026-12-01)** | 10 | — | — | — |
| J21 | **Done (2026-12-01).** The README for a public repo: what NavDeck is, the download link, the first deck in five steps and a device list (NAV4 sat-navs with the GO 5000 tested; Android 2.3.3+ phones and tablets with the Desire Z tested) with what works on each. The GIF has its spot (`docs/media/deck.gif`, commented out until recorded; [deck-gif.md](deck-gif.md) says how) | 1 | P2 | S | J1 |
| J20 | Wi-Fi decks with a pairing code. *Not now (2026-12-01):* NAV4 sat-navs are the main target and they stay on USB | later | P3 | L | J8 |
| J22 | Virtual deck to try NavDeck without a device | later | P3 | M | — |
| J31 | Two ways to run a deck: **full setup** on rooted devices (one plain-language question in Add a deck; boot screen on NAV4, start with the device, switch off from the PC, the profile's extras; undo in the ⋯ menu) and **simple** without root (the app runs while connected). See *5. Add the deck*. **Built 2026-12-01:** the question after the install and in the ⋯ menu ("Set up fully…", "Restore the original setup"), the mode on the deck card and in the config (`setup = "full"`), steps per device profile (`fullsetup.py`, `devices.full_setup_for`), the app's boot start off by default, a simple deck's app started when it connects (`AppStarter`), only fully set-up decks switched off at PC shutdown unless the setting says all; host API `decks/<name>/setup` | 5 | P2 | M | J8, J9; absorbs J30 |

### Suggested order

1. **"First deck without a terminal"** (the public release): J14, J27, J25, J4, J5, J6, J7, J8,
   J11, J29, J16 and J1. After this, a stranger can install, connect HA, add a deck and see their own lights.
2. **"Smooth":** J9, J12, J13, J23, J26, J15 and J21.
3. **"Mature"** (no public release soon): a clean-up of known rough edges, J31 (with J30 inside it), then J19.
4. **Later:** J2 (once the repo goes public and the cost is decided), J20 and J22.

### Decisions needed

- **Code signing (J2):** pay for a certificate or Azure Trusted Signing, or live with the
  SmartScreen warning.
- **Update check (J15):** *Decided 2026-12-01:* on by default, with a switch in Settings to
  turn it off, like other desktop apps do. *Built 2026-12-01.*
- **Dropped (2026-12-01): J10, J17, J18.** NavDeck isn't a software company: no issue
  reporting, no diagnostics zip, no health page, no device-settings step.
- **Licence note for adb via winget (J4):** wording, and whether the installer may run winget at
  all or only the app's first run. *Built as:* the installer runs it, as a checked task with
  the line "They're Google's SDK Platform-Tools; installing them means you accept Google's
  licence terms." Change the wording in `NavDeck.iss` (`AdbTask`) if you want it different.
