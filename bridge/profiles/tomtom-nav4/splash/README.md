# NavDeck boot screen for TomTom NAV4 sat-navs

What the `tomtom-nav4` device profile installs during a full setup (J31,
`bridge/navdeck_host/fullsetup.py` `Nav4BootScreen`; the profile points here with
`NAV4_PROFILE["splash_dir"]` in `navdeck_host/devices.py`). Runtime files live here, per device
family.

## How a NAV4 sat-nav draws its boot screen

TomTom's own boot program (`tt_boot_anim`, in `/system`) draws it from a plain PNG on the
writable data partition, one file per screen size:

```
/data/ttcontent/common/installed/splash_<w>x<h>[_par_<n>].png
```

The GO 5000 (the tested unit, 480×272) has `splash_480x272.png`, `splash_480x800.png`,
`splash_908x480.png` and `splash_800x480_par_1135.png`. The `_par_1135` one carries a pixel
aspect ratio of 1.135 (908/800): the 908×480 picture squeezed to 800 wide, for a panel with wide
pixels. Other NAV4 models may have other sizes, so the step **detects** both the unit's screen
(`dumpsys window`, the `raw=` size) and which `splash_*.png` files it has, and swaps only the
one that matches and has an image here. A unit with no match fails with a plain message and is
left as it was.

Swapping needs a root shell; nothing in `/system`, the bootloader or the kernel changes, and
nothing runs from `/data` (it is `noexec`). The file is copied with `cat a > b` (the shell has no
`cp`), which keeps its owner and mode. TomTom's `filecheck.md5` lists the file, so a TomTom
content update could put the original back. The maker's original is copyrighted: it never
comes into the repo; it stays on the device as `<file>.orig`, made before the first swap (never
from a file that is already NavDeck's), and "Restore the original setup" copies it back and
keeps it.

## Files

| File | What |
|---|---|
| `navdeck_<size>.png` | One per NAV4 size, named after the device's `splash_<size>.png`: `480x272` (in use on the GO 5000 since 2026-12-01), `908x480`, `800x480_par_1135`, `480x800` (rendered, not yet seen on a real screen). Shipped with NavDeck (`apps/windows/package.ps1`). |
| `source-artwork_1920x1088.png` | Their artwork without text (AI-generated, no logos or trademarks); the wordmark is Roboto Medium (`deck/fonts`), white with a soft shadow. Repo only. |
| `render.py` | Renders the sizes from the artwork: `python bridge/profiles/tomtom-nav4/splash/render.py` (`--all` redoes 480x272 too). Repo only. |

## By hand (take the device lock first)

```powershell
adb -s 169.254.255.1:5555 push bridge\profiles\tomtom-nav4\splash\navdeck_480x272.png /data/local/tmp/splash.png
adb -s 169.254.255.1:5555 shell "cd /data/ttcontent/common/installed && [ -f splash_480x272.png.orig ] || cat splash_480x272.png > splash_480x272.png.orig"
adb -s 169.254.255.1:5555 shell "cat /data/local/tmp/splash.png > /data/ttcontent/common/installed/splash_480x272.png && sync"
```

To restore: `cat splash_480x272.png.orig > splash_480x272.png` in that folder. It shows from the
next start.
