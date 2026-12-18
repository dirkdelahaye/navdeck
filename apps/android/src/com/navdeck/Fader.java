package com.navdeck;

/**
 * Every vertical fader the deck draws: the shared math (static: a track from {@code top} to
 * {@code bottom}, inset by {@code pad} at both ends, bottom = 0 %, top = 100 %, absolute: the
 * finger's y is the level) and, as an instance, the fly-out fader of the speaker (volume) and
 * the sun (screen brightness) under the traffic light, and of a dimmer key (over the key's own
 * column; Dimmer.java adds the light: on/off on the icon, HA's state, the "dimmer" lines). Plain Java (no Android classes), so the host tests check it (FaderTest,
 * DimmerTest); MainActivity draws it ({@code drawFader}), bridge/deckrender.py mirrors both
 * (fader_level_at / fader_y and its Fader class; a test compares the constants).
 *
 * <p>The fly-out: a key-style panel with a pill filled from the bottom to the value (Home
 * Assistant tile-dimmer look), the value as text on top and the icon below. With a
 * {@link #gradient} the whole track is coloured and a thumb marks the value instead (a dimmer's
 * colour temperature, next to its brightness fader). Build one with the
 * panel's screen rect, a value 0..1 and a floor ({@link #min}, e.g. 0.1 for brightness, which
 * must never reach 0), then feed it touches:
 * <pre>
 *   if (fader.contains(x, y)) { fader.drag(y); listener.onChange(fader.value); }   // DOWN/MOVE
 *   fader.release(); listener.onRelease(fader.value);                               // UP
 * </pre>
 * Touches outside the panel are the owner's business (the deck closes the fly-out without
 * pressing anything underneath).
 */
public final class Fader {
    /* ---------------------------------------------------------------- shared math */

    /** Clamp to 0..100. */
    public static int clamp(int pct) {
        return pct < 0 ? 0 : pct > 100 ? 100 : pct;
    }

    /** The level (0..100) for a touch at y; clamped outside the track. {@code dflt} if the
        track has no height. */
    public static int levelAt(float y, float top, float bottom, float pad, int dflt) {
        float t0 = top + pad, t1 = bottom - pad;
        if (t1 <= t0) return dflt;
        return clamp(Math.round((t1 - y) / (t1 - t0) * 100f));
    }

    /** The y of a level's edge on the track (inverse of levelAt). */
    public static float yFor(int pct, float top, float bottom, float pad) {
        float t0 = top + pad, t1 = bottom - pad;
        return t1 - (t1 - t0) * clamp(pct) / 100f;
    }

    /** Is (x, y) on the fader's box, grown by {@code margin} on every side? */
    public static boolean hit(float x, float y, float left, float top, float right, float bottom,
                              float margin) {
        return x >= left - margin && x <= right + margin
            && y >= top - margin && y <= bottom + margin;
    }

    /* ---------------------------------------------------------------- the fly-out */

    /** Called by the owner (MainActivity), not by Fader itself. */
    public interface Listener {
        /** The value while dragging (apply it live). */
        void onChange(float value);
        /** The finger lifted: keep the value (store it, report it, give feedback). */
        void onRelease(float value);
    }

    /* Geometry inside the panel, in design units: times {@link #scale} on the screen, like the
       keys and the light (the deck's scale(); exactly 1 on the GO 5000's 480x272). */
    public static final float LABEL_H = 26;    /* value text above the track */
    public static final float ICON_H = 30;     /* icon below the track */
    public static final float TRACK_W = 30;    /* the pill's width */
    public static final float RADIUS = 10;     /* panel corner radius */
    public static final float HIT = 10;        /* extra touch margin around the panel */
    public static final long CLOSE_MS = 5000;  /* the fly-out closes this long after a touch */

    public float left, top, right, bottom;    /* the panel, screen px */
    public float scale = 1f;                   /* the deck's scale(): design units -> px */
    public float value;                        /* 0..1, never below min */
    public final float min;
    public boolean dragging;
    public final String kind;                  /* the owner's tag: "volume", "brightness" */
    public final String icon;                  /* icon asset name, e.g. "volume_up" */
    public int accent;                         /* ARGB fill colour (a dimmer: the light's) */
    public String text;                        /* shown instead of "42%" (a dimmer: "Uit") */
    public boolean iconLit;                    /* icon in the accent colour (a dimmer: on) */
    /** Not null: the whole track is this gradient (bottom to top) with a thumb at the value,
        instead of a pill filled to it (a dimmer's colour temperature: warm to cool). */
    public int[] gradient;
    public boolean blank;                      /* no value to show: no fill, no thumb */
    public static final float THUMB_H = 6;     /* a gradient fader's thumb */

    public Fader(String kind, String icon, int accent, float value, float min) {
        this.kind = kind;
        this.icon = icon;
        this.accent = accent;
        this.min = clamp01(min);
        this.value = clampValue(value);
    }

    /** Place the panel (screen px). */
    public Fader at(float left, float top, float right, float bottom) {
        this.left = left;
        this.top = top;
        this.right = right;
        this.bottom = bottom;
        return this;
    }

    static float clamp01(float v) {
        return v < 0f ? 0f : v > 1f ? 1f : v;
    }

    float clampValue(float v) {
        v = clamp01(v);
        return v < min ? min : v;
    }

    public float trackLeft() { return (left + right) / 2f - TRACK_W * scale / 2f; }
    public float trackRight() { return (left + right) / 2f + TRACK_W * scale / 2f; }
    public float trackTop() { return top + LABEL_H * scale; }
    public float trackBottom() { return bottom - ICON_H * scale; }

    /** The touch margin around the panel, screen px. */
    public float hitMargin() { return HIT * scale; }

    /** Top of the filled part for the current value. */
    public float fillTop() {
        return trackBottom() - (trackBottom() - trackTop()) * value;
    }

    /** Is (x, y) on the panel (with a small margin)? */
    public boolean contains(float x, float y) {
        return hit(x, y, left, top, right, bottom, hitMargin());
    }

    /** The value for a touch at y (clamped to min..1); the shared math, unrounded. */
    public float valueAt(float y) {
        float h = trackBottom() - trackTop();
        if (h <= 0) return value;
        return clampValue((trackBottom() - y) / h);
    }

    /** A touch at y (down or move): the value follows. Returns true if it changed. */
    public boolean drag(float y) {
        dragging = true;
        float v = valueAt(y);
        if (v == value) return false;
        value = v;
        return true;
    }

    public void release() { dragging = false; }

    /** Percent 0..100 (what the deck shows and stores). */
    public int percent() { return Math.round(value * 100f); }

    public static float fromPercent(int pct) { return pct / 100f; }
}
