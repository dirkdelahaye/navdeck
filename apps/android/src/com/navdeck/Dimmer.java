package com.navdeck;

/**
 * The light-specific half of a dimmer key (docs/layouts.md "Dimmers"). The fly-out itself is
 * the deck's shared fader ({@link Fader}, the one the speaker and the sun open), placed over
 * the dimmer key's own column: the % on top, a pill filled in the lamp's colour, the lamp's
 * icon at the bottom. This class adds what only a light needs: tapping that icon switches the
 * light on or off ({@link #onPower}), what HA last reported and what the finger is doing
 * ({@link Model}), and the "dimmer" lines to the bridge. Plain Java (no Android classes), so the
 * host tests check it (apps/android/test/DimmerTest.java).
 */
public final class Dimmer {
    private Dimmer() { }

    public static final String KIND = "dimmer";  /* the Fader's kind for a dimmer fly-out */
    public static final long SEND_MS = 100;      /* deck -> bridge level lines while dragging */
    public static final long HOLD_MS = 2500;     /* after release, ignore HA's in-between states */
    public static final int CLOSE_AFTER_S = 10;
    public static final int FILL = 0xFFFFC107;   /* default pill colour: HA's warm yellow */

    /** Is (x, y) on the fader's icon (below the pill), the dimmer's on/off button? */
    public static boolean onPower(Fader f, float x, float y) {
        float m = f.hitMargin();
        return x >= f.left - m && x <= f.right + m
            && y > f.trackBottom() && y <= f.bottom + m;
    }

    /** The deck's "dimmer" line (docs/protocol.md "Dimmers"), without the newline. */
    public static String levelJson(String id, int pct, boolean fin) {
        return "{\"type\":\"dimmer\",\"id\":\"" + id + "\",\"level\":" + Fader.clamp(pct)
            + ",\"final\":" + fin + "}";
    }

    public static String powerJson(String id, boolean on) {
        return "{\"type\":\"dimmer\",\"id\":\"" + id + "\",\"on\":" + on + "}";
    }

    /* ------------------------------------------------------------ colour (HA's light card) */

    public static final String CT_KIND = "dimmer_ct"; /* the Fader's kind for the kelvin fader */
    public static final int MAX_COLORS = 6;
    /** The preset column of a colour light (bridge/dimmer.py DEFAULT_COLORS; a layout's
        {@code colors = [...]} overrides it, {@code []} hides it). */
    public static final int[] DEFAULT_COLORS = {
        0xFFFF3B30, 0xFFFF9500, 0xFFFFD60A, 0xFF34C759, 0xFF0A84FF, 0xFFBF5AF2 };
    public static final int KELVIN_STEP = 50;        /* the kelvin fader snaps to this */
    public static final float SWATCH_PAD = 10;       /* swatch column: inset top and bottom */

    public static String kelvinJson(String id, int kelvin, boolean fin) {
        return "{\"type\":\"dimmer\",\"id\":\"" + id + "\",\"kelvin\":" + kelvin
            + ",\"final\":" + fin + "}";
    }

    public static String rgbJson(String id, int rgb) {
        return "{\"type\":\"dimmer\",\"id\":\"" + id + "\",\"rgb\":\"" + hex(rgb) + "\"}";
    }

    public static String hex(int rgb) {
        String h = Integer.toHexString(rgb & 0xFFFFFF);
        while (h.length() < 6) h = "0" + h;
        return "#" + h;
    }

    /** A colour temperature as opaque ARGB: Tanner Helland's fit of the black-body curve,
        the same maths as bridge/dimmer.py kelvin_rgb (a test compares them). */
    public static int kelvinRgb(double kelvin) {
        double t = Math.max(1000, Math.min(40000, kelvin)) / 100;
        double r, g, b;
        if (t <= 66) {
            r = 255;
            g = 99.4708025861 * Math.log(t) - 161.1195681661;
            b = t <= 19 ? 0 : 138.5177312231 * Math.log(t - 10) - 305.0447927307;
        } else {
            r = 329.698727446 * Math.pow(t - 60, -0.1332047592);
            g = 288.1221695283 * Math.pow(t - 60, -0.0755148492);
            b = 255;
        }
        return 0xFF000000 | (ch(r) << 16) | (ch(g) << 8) | ch(b);
    }

    static int ch(double v) {
        long c = Math.round(v);
        return (int) (c < 0 ? 0 : c > 255 ? 255 : c);
    }

    /** The kelvin fader's track, bottom (warm, kmin) to top (cool, kmax). */
    public static int[] kelvinGradient(int kmin, int kmax) {
        int[] g = new int[5];
        for (int i = 0; i < g.length; i++) g[i] = kelvinRgb(kmin + (kmax - kmin) * i / 4.0);
        return g;
    }

    /** The fader value 0..1 -> kelvin, snapped to KELVIN_STEP, within kmin..kmax. */
    public static int kelvinAt(float value, int kmin, int kmax) {
        int k = Math.round((kmin + (kmax - kmin) * value) / KELVIN_STEP) * KELVIN_STEP;
        return k < kmin ? kmin : k > kmax ? kmax : k;
    }

    public static float kelvinValue(int kelvin, int kmin, int kmax) {
        if (kmax <= kmin) return 0f;
        return Fader.clamp01((kelvin - kmin) / (float) (kmax - kmin));
    }

    /**
     * The grid columns of a dimmer fly-out's panels: [0] the brightness fader over the key's
     * own column, then the extra panels (kelvin fader, colour presets) to its right while
     * they fit, then to its left. Fewer than {@code n} if the grid has fewer columns.
     */
    public static int[] columns(int col, int cols, int n) {
        n = Math.max(1, Math.min(n, cols));
        int[] out = new int[n];
        out[0] = col;
        int i = 1;
        for (int c = col + 1; c < cols && i < n; c++) out[i++] = c;
        for (int c = col - 1; c >= 0 && i < n; c--) out[i++] = c;
        return out;
    }

    /** The centre y of swatch i of n in a swatch column from top to bottom. */
    public static float swatchCy(float top, float bottom, int n, int i) {
        float step = (bottom - top - 2 * SWATCH_PAD) / n;
        return top + SWATCH_PAD + step * (i + 0.5f);
    }

    /** The swatches' radius: fits the column's width and its share of the height. */
    public static float swatchR(float left, float top, float right, float bottom, int n) {
        float step = (bottom - top - 2 * SWATCH_PAD) / Math.max(1, n);
        return Math.max(4f, Math.min((right - left) / 2f - 12, step / 2f - 5));
    }

    /** Which swatch (0..n-1) a touch at (x, y) is on, or -1: the nearest row's, anywhere in
        the column (plus Fader.HIT), so a slightly-off tap still counts. */
    public static int swatchAt(float left, float top, float right, float bottom, int n,
                               float x, float y) {
        if (n <= 0 || !Fader.hit(x, y, left, top, right, bottom, Fader.HIT)) return -1;
        float step = (bottom - top - 2 * SWATCH_PAD) / n;
        int i = (int) Math.floor((y - top - SWATCH_PAD) / step);
        return i < 0 ? 0 : i >= n ? n - 1 : i;
    }

    /** The preset that matches the light's colour (hue within 20 degrees, saturated), or -1:
        it gets a ring. HA reports a colour back through its own gamut, so never exactly. */
    public static int presetFor(int rgb, int[] presets) {
        if (rgb == 0 || presets == null) return -1;
        float[] c = hsv(rgb);
        if (c[1] < 0.3f) return -1;
        int best = -1;
        float bestD = 20f;
        for (int i = 0; i < presets.length; i++) {
            float[] p = hsv(presets[i]);
            float d = Math.abs(p[0] - c[0]);
            d = Math.min(d, 360f - d);
            if (d <= bestD) { bestD = d; best = i; }
        }
        return best;
    }

    /** {hue 0..360, saturation 0..1, value 0..1} (android.graphics.Color.RGBToHSV's maths). */
    public static float[] hsv(int rgb) {
        float r = ((rgb >> 16) & 0xFF) / 255f, g = ((rgb >> 8) & 0xFF) / 255f,
            b = (rgb & 0xFF) / 255f;
        float max = Math.max(r, Math.max(g, b)), min = Math.min(r, Math.min(g, b));
        float d = max - min, h;
        if (d == 0) h = 0;
        else if (max == r) h = 60 * (((g - b) / d) % 6);
        else if (max == g) h = 60 * ((b - r) / d + 2);
        else h = 60 * ((r - g) / d + 4);
        if (h < 0) h += 360;
        return new float[] { h, max == 0 ? 0 : d / max, max };
    }

    /**
     * The colour half of a light, from the bridge's "level" line (docs/protocol.md "Dimmers"):
     * its kelvin range (a light with colour temperature), the kelvin now (in that mode), its
     * colour now (0 = none: off, or not reported) and whether it takes any colour (presets).
     */
    public static final class Look {
        public int kmin, kmax;          /* 0 = no colour temperature */
        public int kelvin = -1;         /* -1 = not in colour-temperature mode / unknown */
        public int rgb;                 /* ARGB, 0 = none */
        public boolean color;

        public boolean hasCt() { return kmin > 0 && kmax > kmin; }

        static final java.util.regex.Pattern KMIN = num("kmin"), KMAX = num("kmax"),
            KELVIN = num("kelvin");
        static final java.util.regex.Pattern RGB =
            java.util.regex.Pattern.compile("\"rgb\"\\s*:\\s*\"#([0-9a-fA-F]{6})\"");
        static final java.util.regex.Pattern COLOR =
            java.util.regex.Pattern.compile("\"color\"\\s*:\\s*true");

        static java.util.regex.Pattern num(String k) {
            return java.util.regex.Pattern.compile("\"" + k + "\"\\s*:\\s*(\\d{1,6})");
        }

        static int find(java.util.regex.Pattern p, String line, int dflt) {
            java.util.regex.Matcher m = p.matcher(line);
            return m.find() ? Integer.parseInt(m.group(1)) : dflt;
        }

        /** From a raw "level" line; missing fields = a light without colour. */
        public static Look parse(String line) {
            Look l = new Look();
            l.kmin = find(KMIN, line, 0);
            l.kmax = find(KMAX, line, 0);
            l.kelvin = find(KELVIN, line, -1);
            java.util.regex.Matcher m = RGB.matcher(line);
            if (m.find()) l.rgb = 0xFF000000 | Integer.parseInt(m.group(1), 16);
            l.color = COLOR.matcher(line).find();
            return l;
        }
    }

    /**
     * The finger on the kelvin fader, like {@link Model} does it for the brightness: at most
     * one line per SEND_MS while dragging, the release always, and the finger's value held
     * for HOLD_MS after it (or until HA reports it).
     */
    public static final class Temp {
        public boolean dragging;
        int local = -1;
        long holdUntil;
        int lastSent = -1;
        long lastSentAt = Long.MIN_VALUE / 2;

        /** HA reported a kelvin (or -1): ends the hold if it's the finger's. */
        public void remote(int kelvin) {
            if (!dragging && local >= 0 && Math.abs(kelvin - local) <= KELVIN_STEP) holdUntil = 0;
        }

        /** The kelvin to show: the finger's while held, else HA's ({@code remote}, -1 = none). */
        public int shown(int remote, long now) {
            return local >= 0 && (dragging || now < holdUntil) ? local : remote;
        }

        public int start(int kelvin, long now) {
            dragging = true;
            return drag(kelvin, now);
        }

        public int drag(int kelvin, long now) {
            local = kelvin;
            if (local == lastSent || now - lastSentAt < SEND_MS) return -1;
            lastSent = local;
            lastSentAt = now;
            return local;
        }

        public int release(int kelvin, long now) {
            local = kelvin;
            dragging = false;
            holdUntil = now + HOLD_MS;
            lastSent = local;
            lastSentAt = now;
            return local;
        }

        public void cancel() {
            dragging = false;
            local = -1;
            holdUntil = 0;
        }
    }

    /**
     * One dimmer's state on the deck: what HA last said (the bridge's "level" lines) and the
     * finger's value. While dragging, and for HOLD_MS after release, the finger's value is
     * shown: the throttled calls make HA report in-between levels for a moment, and the fader
     * must not jump back to one of them. A report that matches the finger ends the hold early.
     * Otherwise HA's value is shown, so the fader follows changes made elsewhere.
     */
    public static final class Model {
        public int value;              /* HA's brightness, 0..100 (0 while off) */
        public boolean on;
        public boolean dimmable = true;
        public boolean available = true;
        public boolean known;          /* any "level" line yet */
        public boolean dragging;
        public Look look = new Look(); /* its colour (temperature), from the same lines */
        public final Temp temp = new Temp();  /* the finger on the kelvin fader */
        int local = -1;                /* the finger's level */
        long holdUntil;
        int lastSent = -1;
        long lastSentAt = Long.MIN_VALUE / 2;

        public void remote(int v, boolean isOn, boolean canDim, boolean avail) {
            value = Fader.clamp(v);
            on = isOn;
            dimmable = canDim;
            available = avail;
            known = true;
            if (!dragging && local >= 0 && (isOn ? value : 0) == local) holdUntil = 0;
        }

        /** The colour half of the same "level" line. */
        public void remoteLook(Look l) {
            look = l != null ? l : new Look();
            temp.remote(look.kelvin);
        }

        /** The kelvin the fader shows (-1 = none: not in colour-temperature mode). */
        public int shownKelvin(long now) {
            return temp.shown(look.kelvin, now);
        }

        /** The colour the key's icon shows while on (0 = its own active colour): the light's
            colour, or while the finger holds a kelvin, that kelvin's. */
        public int tint(long now) {
            int k = temp.shown(-1, now);
            return k > 0 ? kelvinRgb(k) : look.rgb;
        }

        boolean holding(long now) {
            return local >= 0 && (dragging || now < holdUntil);
        }

        /** The level the fader shows now. */
        public int shown(long now) {
            return holding(now) ? local : (on ? value : 0);
        }

        public boolean shownOn(long now) {
            return holding(now) ? local > 0 : on;
        }

        /** Finger down on the pill. Returns the level to send now, or -1. */
        public int start(int level, long now) {
            dragging = true;
            return drag(level, now);
        }

        /** Finger moved. At most one line per SEND_MS, and only for a new level; -1 = none. */
        public int drag(int level, long now) {
            local = Fader.clamp(level);
            if (local == lastSent || now - lastSentAt < SEND_MS) return -1;
            lastSent = local;
            lastSentAt = now;
            return local;
        }

        /** Finger up: the final level, always sent (the bridge makes sure HA gets it). */
        public int release(int level, long now) {
            local = Fader.clamp(level);
            dragging = false;
            holdUntil = now + HOLD_MS;
            lastSent = local;
            lastSentAt = now;
            return local;
        }

        /** Gesture cancelled: back to HA's value. */
        public void cancel() {
            dragging = false;
            local = -1;
            holdUntil = 0;
        }

        /** The on/off icon; returns the state to ask for. Off shows an empty pill at once
            (held like a release until HA confirms); on waits for HA, which brings the light
            back at its own last brightness, a level the deck doesn't know yet. */
        public boolean togglePower(long now) {
            boolean target = !shownOn(now);
            dragging = false;
            if (target) {
                local = -1;
                holdUntil = 0;
            } else {
                local = 0;
                holdUntil = now + HOLD_MS;
            }
            return target;
        }
    }
}
