# Recording the deck GIF

The README has a spot for a short GIF of a deck in use: `docs/media/deck.gif`. It isn't
recorded yet. This is how to make one.

## What to show (about 20 seconds)

1. The deck with live values (a few seconds, so people can read it).
2. A tap on a light key: the light's key lights up.
3. A hold on a dimmer key: the fader slides out, a swipe dims the light, it closes again.
4. A tap on the thermostat: the pop-over, one step up, closed.

Use the example layout or a layout with neutral names ("Desk lamp", "Living room"). Nothing
from your own home: no names of people, addresses, camera pictures or entity ids.

## Filming it

A phone on a small tripod, straight above or in front of the deck, works best: the GIF should
show a hand touching the deck, not just the screen.

- Daylight or a lamp from the side, so the screen doesn't reflect it. Turn the deck's
  brightness up.
- Landscape, the deck filling most of the frame.

## Making the GIF

With [ffmpeg](https://ffmpeg.org), from `clip.mp4` (cut to the 20 seconds first):

```powershell
ffmpeg -i clip.mp4 -vf "fps=12,scale=640:-1:flags=lanczos,palettegen" palette.png
ffmpeg -i clip.mp4 -i palette.png -lavfi "fps=12,scale=640:-1:flags=lanczos[x];[x][1:v]paletteuse" docs/media/deck.gif
```

Keep it under about 5 MB (lower `fps` or the width if it's bigger). Then, in `README.md`,
replace the comment above the first picture with the image line it holds.

A screen recording without the hand is a fallback: `adb shell screenrecord` (Android 4.4 and
newer only, so not on a GO 5000 or a Desire Z) or screenshots in a row.
