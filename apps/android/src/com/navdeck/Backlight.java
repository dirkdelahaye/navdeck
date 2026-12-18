package com.navdeck;

import java.util.Map;

/**
 * When the deck's screen is bright, dimmed or dark (plain Java, no Android imports, so the host
 * tests can drive it with a fake clock). MainActivity feeds it touches and the clock, and sets
 * the window's brightness override to {@link #target}.
 *
 * Levels are 0..100, the same scale as the GO 5000's /sys/class/backlight/tps65217-bl node.
 *
 * - Awake: {@link #bright} (capped at {@link #dim} while the battery is low and
 *   {@link #lowBatteryDim} is on).
 * - Idle: no touch for {@link #idleMs} -> {@link #dim} (0 = screen off).
 * - Night (the bridge says so, from sun.sun or a time window): after {@link #NIGHT_IDLE_MS}
 *   without a touch -> {@link #nightLevel}.
 * - Manual: a layout key of type "backlight" (via the bridge) sets a level until the next touch.
 *
 * Whatever the level, a touch always wakes the screen. On a dimmed screen that you can still
 * read, that same touch also presses the key under it (one tap, not two). Only a black screen
 * (level 0) swallows the waking touch, since nothing on it can be seen: {@link #onTouch} then
 * returns true for every event of that gesture. Awake can never be dark ({@link #MIN_BRIGHT}),
 * so the deck can't get stuck with a black screen.
 */
public final class Backlight {
    /* Same values as android.view.MotionEvent.ACTION_*. */
    public static final int DOWN = 0, UP = 1, MOVE = 2, CANCEL = 3;

    public static final int MIN_BRIGHT = 10;
    public static final long MIN_IDLE_MS = 10000;
    /* At night the screen goes back to the night level this long after a waking touch (or
       sooner, if the idle timeout is shorter). */
    public static final long NIGHT_IDLE_MS = 60000;

    /* Settings: the bridge's "backlight" message (docs/protocol.md), else these defaults. */
    public boolean idleEnabled = true;
    public long idleMs = 600000;      /* 10 min */
    public int dim = 20;
    public int bright = 100;
    public int nightLevel = 5;
    public boolean lowBatteryDim = true;
    /* Live inputs. */
    public boolean night = false;
    public boolean batteryLow = false;
    /* Debug: a shorter idle timeout for testing on the device (0 = none). Not persisted. */
    public long testIdleMs = 0;

    long lastTouch;
    int manual = -1;
    boolean swallowing = false;

    public Backlight(long now) {
        lastTouch = now;
    }

    static int clamp(long v, int lo, int hi) {
        return (int) Math.max(lo, Math.min(hi, v));
    }

    /** Level while someone is using it. */
    public int awakeLevel() {
        int b = clamp(bright, MIN_BRIGHT, 100);
        if (batteryLow && lowBatteryDim) b = Math.min(b, Math.max(MIN_BRIGHT, dim));
        return b;
    }

    long idleTimeout() {
        return testIdleMs > 0 ? testIdleMs : Math.max(MIN_IDLE_MS, idleMs);
    }

    /** The level the screen should have now. */
    public int target(long now) {
        if (manual >= 0) return manual;
        int level = awakeLevel();
        long idle = now - lastTouch;
        boolean idleOn = idleEnabled || testIdleMs > 0;
        if (idleOn && idle >= idleTimeout()) level = Math.min(level, clamp(dim, 0, 100));
        long nightAfter = idleOn ? Math.min(idleTimeout(), NIGHT_IDLE_MS) : NIGHT_IDLE_MS;
        if (night && idle >= nightAfter) level = Math.min(level, clamp(nightLevel, 0, 100));
        return level;
    }

    /** Why the screen has its level: awake / idle / night / manual / battery. */
    public String reason(long now) {
        if (manual >= 0) return "manual";
        int t = target(now);
        int awake = awakeLevel();
        if (t >= awake) return awake < clamp(bright, MIN_BRIGHT, 100) ? "battery" : "awake";
        long idle = now - lastTouch;
        boolean idleOn = idleEnabled || testIdleMs > 0;
        boolean idleDim = idleOn && idle >= idleTimeout();
        /* both apply: the darker one names it (a tie counts as idle) */
        if (idleDim && clamp(dim, 0, 100) <= t) return "idle";
        return night ? "night" : "idle";
    }

    /** True while the screen is darker than awake: the next touch only wakes it. */
    public boolean isDimmed(long now) {
        return target(now) < awakeLevel();
    }

    /** True while the screen is black: a touch only wakes it and presses nothing. */
    public boolean isDark(long now) {
        return isDimmed(now) && target(now) <= 0;
    }

    /** A touch event (DOWN/UP/MOVE/CANCEL). Returns true if it must not reach the keys. */
    public boolean onTouch(int action, long now) {
        if (action == DOWN) {
            boolean dark = isDark(now);
            lastTouch = now;
            manual = -1;
            swallowing = dark;
            return dark;
        }
        lastTouch = now;
        if (swallowing) {
            if (action == UP || action == CANCEL) swallowing = false;
            return true;
        }
        return false;
    }

    /** Wake without a touch (a debug broadcast, a notification). */
    public void wake(long now) {
        lastTouch = now;
        manual = -1;
    }

    /** "backlight_set" with a level: hold it until the next touch. */
    public void set(int level, long now) {
        manual = clamp(level, 0, 100);
        if (manual >= awakeLevel()) {   /* "brighten" = just wake */
            manual = -1;
            lastTouch = now;
        }
    }

    /** "backlight_set" with toggle: wake when dimmed, else go to level. */
    public void toggle(int level, long now) {
        if (isDimmed(now)) wake(now);
        else set(level, now);
    }

    /** Apply a "backlight" settings message (docs/protocol.md). Absent fields stay. */
    public void applySettings(Map<String, Object> msg) {
        Object v;
        if ((v = msg.get("idle")) instanceof Boolean) idleEnabled = (Boolean) v;
        if ((v = msg.get("idle_s")) instanceof Number) {
            idleMs = Math.max(MIN_IDLE_MS, ((Number) v).longValue() * 1000L);
        }
        if ((v = msg.get("dim")) instanceof Number) dim = clamp(((Number) v).longValue(), 0, 100);
        if ((v = msg.get("bright")) instanceof Number) {
            bright = clamp(((Number) v).longValue(), MIN_BRIGHT, 100);
        }
        if ((v = msg.get("night_level")) instanceof Number) {
            nightLevel = clamp(((Number) v).longValue(), 0, 100);
        }
        if ((v = msg.get("night")) instanceof Boolean) night = (Boolean) v;
        if ((v = msg.get("low_battery_dim")) instanceof Boolean) lowBatteryDim = (Boolean) v;
    }

    /** Apply a "backlight_set" command: {"level":N} or {"toggle":true,"level":N}. */
    public void applyCommand(Map<String, Object> msg, long now) {
        Object lv = msg.get("level");
        int level = lv instanceof Number ? clamp(((Number) lv).longValue(), 0, 100) : 0;
        if (Boolean.TRUE.equals(msg.get("toggle"))) toggle(level, now);
        else if (lv instanceof Number) set(level, now);
        else wake(now);
    }

    /** Lowest window brightness we ever ask for. Never 0: 0.0f is Android's
     *  BRIGHTNESS_OVERRIDE_OFF, which turns the screen off for real -- the power manager then
     *  lets the device sleep, which on the GO 5000 drops the USB link (adb, bridge) and
     *  stops touches from waking it (found on the device 2026-11-30). 0.01 is Android
     *  brightness 2 of 255, which the lights HAL writes as 0 to the 0..100 sysfs node: the
     *  backlight is dark while Android still thinks the screen is on. */
    public static final float MIN_WINDOW_BRIGHTNESS = 0.01f;

    /** Window brightness (0..1) for a level; WindowManager.LayoutParams.screenBrightness. */
    public static float windowBrightness(int level) {
        return Math.max(MIN_WINDOW_BRIGHTNESS, clamp(level, 0, 100) / 100f);
    }
}
