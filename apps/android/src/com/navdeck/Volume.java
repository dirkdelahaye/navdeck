package com.navdeck;

/**
 * The deck's own sound volume (0..100 %), set from the speaker's fly-out fader (Fader.java)
 * under the traffic light. Plain Java
 * (no Android classes), so the host tests can check it (apps/android/test/VolumeTest.java).
 *
 * <p>One level for every deck sound: key clicks, the notification chime, sound previews and
 * spoken voice answers. It is a player volume (MediaPlayer.setVolume) on top of
 * the Android music stream, not the stream itself and not the codec mixer: it only touches
 * the deck's own sounds, needs no root, can't be undone by the TomTom audio HAL (which writes
 * the codec's PCM control from the stream volume on every playback) and is fine-grained
 * where the music stream only has 15 steps.
 *
 * <p>100 % = the loudness before this existed (player volume 1.0). The percentage is a
 * loudness, not an amplitude: perceived loudness roughly doubles per +10 dB, so p % is
 * 10*log2(p/100) dB, and the default 60 % is -7.4 dB (amplitude 0.43). A linear amplitude
 * of 0.6 would only be -4.4 dB, which still sounds ~75 % as loud.
 */
public final class Volume {
    private Volume() { }

    public static final int DEFAULT = 60;
    public static final String PREF_KEY = "volume";

    /** Clamp to 0..100. */
    public static int clamp(int pct) {
        return pct < 0 ? 0 : pct > 100 ? 100 : pct;
    }

    /** Player volume (0..1, for MediaPlayer.setVolume) for a level. */
    public static float gain(int pct) {
        pct = clamp(pct);
        if (pct == 0) return 0f;
        if (pct == 100) return 1f;
        double db = 10.0 * Math.log(pct / 100.0) / Math.log(2.0);
        return (float) Math.pow(10.0, db / 20.0);
    }

    /** The same in dB (0 = as loud as before; -inf for 0 %). */
    public static double db(int pct) {
        pct = clamp(pct);
        return pct == 0 ? Double.NEGATIVE_INFINITY : 10.0 * Math.log(pct / 100.0) / Math.log(2.0);
    }

    /** A stored or received level: anything unusable gives the default. */
    public static int parse(Object v) {
        if (v instanceof Number) return clamp(((Number) v).intValue());
        if (v instanceof String) {
            try {
                return clamp(Integer.parseInt(((String) v).trim()));
            } catch (NumberFormatException e) {
                return DEFAULT;
            }
        }
        return DEFAULT;
    }

    /** The deck's "volume" report (docs/protocol.md), without the newline. */
    public static String reportJson(int pct) {
        return "{\"type\":\"volume\",\"level\":" + clamp(pct) + "}";
    }
}
