package com.navdeck;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * A thermostat key (docs/layouts.md "Thermostats"): one Home Assistant climate entity, close to
 * HA's thermostat card but Stream Deck terse. The key shows the current temperature, the
 * setpoint and an action pill (heating / cooling / idle). A tap opens a pop-over in the dimmer's
 * style (Fader.java's panels, Dimmer.columns): key-column-wide panels over the grid, a tap
 * outside closes it.
 * <pre>
 *   [ setpoint ]  [ modes ]  [ fan ]  [ presets ]     (fan / presets only if the entity has them)
 *       ^          (o) Uit    Auto      Geen
 *      19°         (o) Warm   Laag      Weg
 *     18.6°        (o) Koel   Hoog      Eco
 *       v          (o) Auto             Boost
 * </pre>
 * Plain Java (no Android classes) so the host tests check it (ThermostatTest);
 * MainActivity draws it, bridge/deckrender.py mirrors it (thermo_panels, the constants; a test
 * compares them).
 */
public final class Thermostat {
    private Thermostat() { }

    public static final long HOLD_MS = 6000;     /* after a -/+ press, ignore HA's old value */
    public static final int CLOSE_AFTER_S = 15;

    /* Pop-over panels, left to right. */
    public static final int SETPOINT = 0, MODES = 1, FANS = 2, PRESETS = 3;

    /* Panel geometry, design units (drawn at the deck's scale, like the keys). */
    public static final float PAD = 8;        /* above the first and below the last row */
    public static final float HEAD_H = 28;    /* the fan panel's icon */
    public static final float MIN_ROW = 26;   /* choices that don't fit are left out */
    public static final float CHOICE_H = 30;  /* a fan/preset pill's height (at most) */
    public static final int UP_COLOR = 0xFFFF9E64, DOWN_COLOR = 0xFF6CB6FF;
    public static final int CHOICE_FILL = 0xFF2F5F8F;   /* the active fan/preset pill */
    public static final int CHOICE_IDLE = 0x1FFFFFFF;   /* the others (and idle modes) */

    /* Key face, design px inside the 72 px key. */
    public static final float PILL_TOP = 50, PILL_BOTTOM = 64, PILL_INSET = 9;

    /* Per HVAC mode: icon, lit fill, lit icon colour (the office's old mode keys). */
    static final String[] MODE_IDS = { "off", "heat", "cool", "heat_cool", "auto", "dry", "fan_only" };
    static final String[] MODE_ICONS = { "power_settings_new", "heat", "ac_unit", "thermostat",
        "thermostat", "humidity_percentage", "mode_fan" };
    static final int[] MODE_FILLS = { 0xFF18314F, 0xFF5A2A12, 0xFF1F5FAE, 0xFF1B4A40, 0xFF1B4A40,
        0xFF4A3F12, 0xFF24323F };
    static final int[] MODE_ICON_COLORS = { 0xFF6CB6FF, 0xFFFF9E64, 0xFFCFEAFF, 0xFF7FE0C8,
        0xFF7FE0C8, 0xFFF5D061, 0xFF9FD8FF };
    public static final String OTHER_MODE_ICON = "device_thermostat";
    public static final int OTHER_FILL = 0xFF263A52, OTHER_ICON_COLOR = 0xFF9CC4FF;

    /* hvac_action -> pill colour. */
    static final String[] ACTIONS = { "heating", "preheating", "cooling", "defrosting", "drying",
        "fan", "idle", "off" };
    static final int[] ACTION_COLORS = { 0xFFD9692F, 0xFFD9692F, 0xFF2F7FE0, 0xFF2F7FE0,
        0xFFB8901C, 0xFF3D9AA6, 0xFF464B53, 0xFF2C2F35 };
    public static final int OTHER_ACTION_COLOR = 0xFF464B53;

    static int indexOf(String[] a, String s) {
        for (int i = 0; i < a.length; i++) if (a[i].equals(s)) return i;
        return -1;
    }

    public static String modeIcon(String mode) {
        int i = indexOf(MODE_IDS, mode);
        return i >= 0 ? MODE_ICONS[i] : OTHER_MODE_ICON;
    }

    public static int modeFill(String mode) {
        int i = indexOf(MODE_IDS, mode);
        return i >= 0 ? MODE_FILLS[i] : OTHER_FILL;
    }

    public static int modeIconColor(String mode) {
        int i = indexOf(MODE_IDS, mode);
        return i >= 0 ? MODE_ICON_COLORS[i] : OTHER_ICON_COLOR;
    }

    public static int actionColor(String action) {
        int i = indexOf(ACTIONS, action);
        return i >= 0 ? ACTION_COLORS[i] : OTHER_ACTION_COLOR;
    }

    /* ------------------------------------------------------------------ text */

    /** "21°" / "21.5°": as many decimals as the step needs (at most one). */
    public static String fmtTarget(double v, double step) {
        boolean whole = step >= 1 && Math.abs(step - Math.rint(step)) < 1e-6;
        if (whole || Math.abs(v - Math.rint(v)) < 0.05) return Math.round(v) + "°";
        return String.format(Locale.US, "%.1f°", v);
    }

    /** The current temperature: one decimal unless it is whole. */
    public static String fmtCurrent(double v) {
        if (Math.abs(v - Math.rint(v)) < 0.05) return Math.round(v) + "°";
        return String.format(Locale.US, "%.1f°", v);
    }

    /** The -/+ keys' label: "-1°", "+0.5°". */
    public static String stepLabel(boolean up, double step) {
        return (up ? "+" : "-") + num(step) + "°";
    }

    static String num(double v) {
        double r = Math.round(v * 100) / 100.0;
        return r == Math.rint(r) ? Long.toString((long) r) : Double.toString(r);
    }

    /** The deck's "climate" lines (docs/protocol.md "Thermostats"), without the newline. */
    public static String targetJson(String id, double target) {
        return "{\"type\":\"climate\",\"id\":" + Json.quote(id) + ",\"target\":" + num(target)
            + "}";
    }

    /** kind: "hvac_mode", "preset_mode" or "fan_mode". */
    public static String choiceJson(String id, String kind, String value) {
        return "{\"type\":\"climate\",\"id\":" + Json.quote(id) + "," + Json.quote(kind) + ":"
            + Json.quote(value) + "}";
    }

    /* ------------------------------------------------------------------ model */

    /** One choice: HA's id and the label in the deck's language (the bridge translates). */
    public static final class Choice {
        public final String id, label;
        public Choice(String id, String label) { this.id = id; this.label = label; }
    }

    /**
     * One thermostat's state on the deck: what HA last said (the bridge's "climate" lines) and
     * the setpoint the finger asked for. After a -/+ press the asked setpoint is shown for
     * HOLD_MS (the bridge debounces the presses into one call, and HA reports the old value
     * meanwhile), or until HA reports it.
     */
    public static final class Model {
        public boolean known, available;
        public double current = Double.NaN, target = Double.NaN;
        public double low = Double.NaN, high = Double.NaN;  /* a dual setpoint */
        public double step = 0.5, min = 7, max = 35;
        public String unit = "°C", mode = "", action = "", actionLabel = "";
        public String preset = "", fan = "";
        public final List<Choice> modes = new ArrayList<Choice>();
        public final List<Choice> presets = new ArrayList<Choice>();
        public final List<Choice> fans = new ArrayList<Choice>();
        double local = Double.NaN;
        long holdUntil;

        static double dbl(Object o, double dflt) {
            return o instanceof Number ? ((Number) o).doubleValue() : dflt;
        }

        static String str(Object o, String dflt) {
            return o instanceof String ? (String) o : dflt;
        }

        @SuppressWarnings("unchecked")
        static void choices(Object o, List<Choice> out) {
            out.clear();
            if (!(o instanceof List)) return;
            for (Object e : (List<Object>) o) {
                if (e instanceof List && ((List<Object>) e).size() >= 2) {
                    List<Object> p = (List<Object>) e;
                    if (p.get(0) instanceof String) {
                        out.add(new Choice((String) p.get(0), str(p.get(1), (String) p.get(0))));
                    }
                }
            }
        }

        /** A "climate" line from the bridge, parsed (Json.parseObject). */
        public void remote(Map<String, Object> m) {
            known = true;
            available = !Boolean.FALSE.equals(m.get("available"));
            current = dbl(m.get("current"), Double.NaN);
            target = dbl(m.get("target"), Double.NaN);
            low = dbl(m.get("low"), Double.NaN);
            high = dbl(m.get("high"), Double.NaN);
            double s = dbl(m.get("step"), 0.5);
            step = s > 0 ? s : 0.5;
            min = dbl(m.get("min"), 7);
            max = dbl(m.get("max"), 35);
            unit = str(m.get("unit"), "°C");
            mode = str(m.get("mode"), "");
            action = str(m.get("action"), "");
            actionLabel = str(m.get("action_label"), action);
            preset = str(m.get("preset"), "");
            fan = str(m.get("fan"), "");
            choices(m.get("modes"), modes);
            choices(m.get("presets"), presets);
            choices(m.get("fans"), fans);
            if (!Double.isNaN(local) && !Double.isNaN(target) && Math.abs(target - local) < 1e-3) {
                holdUntil = 0;  /* HA has it: stop holding */
            }
        }

        public boolean running() {
            return known && available && mode.length() > 0 && !"off".equals(mode);
        }

        /** -/+ do something: a single setpoint, and not switched off (HA's card hides it). */
        public boolean canStep() {
            return known && available && !Double.isNaN(target) && !"off".equals(mode);
        }

        /** The setpoint to show now (NaN = none). */
        public double shownTarget(long now) {
            return !Double.isNaN(local) && now < holdUntil ? local : target;
        }

        /** A -/+ press (dir -1 / +1): the new setpoint to send, or NaN when it can't step or is
            already at the end. Snaps to the step grid and stays inside min..max. */
        public double bump(int dir, long now) {
            if (!canStep()) return Double.NaN;
            double base = shownTarget(now);
            double v = Math.round((base + dir * step) / step) * step;
            v = Math.round(v * 100) / 100.0;
            if (v < min) v = min;
            if (v > max) v = max;
            if (Math.abs(v - base) < 1e-6) return Double.NaN;
            local = v;
            holdUntil = now + HOLD_MS;
            return v;
        }

        public String label(List<Choice> list, String id) {
            for (Choice c : list) if (c.id.equals(id)) return c.label;
            return id;
        }
    }

    /* ------------------------------------------------------------------ pop-over */

    /** The panels it has, left to right: the setpoint always, the rest when HA lists any. */
    public static int[] panels(Model m) {
        int n = 1 + (m.modes.isEmpty() ? 0 : 1) + (m.fans.isEmpty() ? 0 : 1)
            + (m.presets.isEmpty() ? 0 : 1);
        int[] out = new int[n];
        int i = 0;
        out[i++] = SETPOINT;
        if (!m.modes.isEmpty()) out[i++] = MODES;
        if (!m.fans.isEmpty()) out[i++] = FANS;
        if (!m.presets.isEmpty()) out[i] = PRESETS;
        return out;
    }

    /** The choices a panel lists (none for the setpoint). */
    public static List<Choice> choices(Model m, int panel) {
        return panel == MODES ? m.modes : panel == FANS ? m.fans : panel == PRESETS ? m.presets
            : new ArrayList<Choice>();
    }

    /** The active choice's id of a panel. */
    public static String active(Model m, int panel) {
        return panel == MODES ? m.mode : panel == FANS ? m.fan : panel == PRESETS ? m.preset : "";
    }

    /** The panel's header height: the fan panel has its icon on top. */
    public static float head(int panel) {
        return panel == FANS ? HEAD_H : 0;
    }

    /** How many of n choices fit a panel from top to bottom (rows at least MIN_ROW). */
    public static int fit(float top, float bottom, int panel, int n) {
        float h = bottom - top - head(panel) - 2 * PAD;
        return Math.max(0, Math.min(n, (int) Math.floor(h / MIN_ROW)));
    }

    /** The height of one row when n rows are shown. */
    public static float rowH(float top, float bottom, int panel, int n) {
        return (bottom - top - head(panel) - 2 * PAD) / Math.max(1, n);
    }

    /** The centre y of row i of n. */
    public static float rowCy(float top, float bottom, int panel, int n, int i) {
        return top + head(panel) + PAD + rowH(top, bottom, panel, n) * (i + 0.5f);
    }

    /** Which row (0..n-1) y is on, the nearest one (a slightly-off tap still counts); -1 on
        the header. */
    public static int rowAt(float top, float bottom, int panel, int n, float y) {
        if (n <= 0 || y < top + head(panel)) return -1;
        int i = (int) Math.floor((y - top - head(panel) - PAD) / rowH(top, bottom, panel, n));
        return i < 0 ? 0 : i >= n ? n - 1 : i;
    }

    /** The setpoint panel: +1 in its top third (the up chevron), -1 in the bottom third, 0 on
        the number in between. */
    public static int stepAt(float top, float bottom, float y) {
        float third = (bottom - top) / 3f;
        return y < top + third ? 1 : y > bottom - third ? -1 : 0;
    }
}
