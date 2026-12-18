package com.navdeck;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Vibrator;
import android.util.Log;

/**
 * A short vibration on every press the deck answers (keys, pop-over rows, fader grabs, strip
 * icons, and display-only tiles, which get no click), on devices that have a vibrator. The
 * TomTom NAV4 has none: there this does nothing.
 *
 * <p>The deck's own on/off ("haptics" in the bridge's settings, docs/protocol.md), not the
 * system's touch-feedback setting: a tablet used as a deck often has that off. So this drives
 * the Vibrator directly (VIBRATE permission, a normal one) rather than
 * View.performHapticFeedback, which follows the system setting on some Androids even with
 * FLAG_IGNORE_GLOBAL_SETTING. Vibrator.vibrate(long) exists since API 1.
 */
final class Haptics {
    static final String PREF_KEY = "haptics";
    /** A press: a tick you feel rather than a buzz you hear. */
    static final long TAP_MS = 20;
    /** A hold reached (the second click): a little longer, so it reads as "held". */
    static final long HOLD_MS = 40;

    private final Vibrator vibrator;   /* null: no vibrator on this device */
    private final SharedPreferences prefs;
    private volatile boolean on;

    Haptics(Context ctx, SharedPreferences prefs) {
        this.prefs = prefs;
        Vibrator v = null;
        try {
            v = (Vibrator) ctx.getSystemService(Context.VIBRATOR_SERVICE);
        } catch (RuntimeException e) {
            Log.w("NavDeck", "no vibrator service: " + e);
        }
        vibrator = v != null && Compat.hasVibrator(v) ? v : null;
        on = prefs.getBoolean(PREF_KEY, true);
        Log.i("NavDeck", "haptics: " + (vibrator == null ? "no vibrator" : on ? "on" : "off"));
    }

    /** The device can vibrate (hello caps.haptics). */
    boolean available() { return vibrator != null; }

    /** The deck's own setting (hello settings.haptics); default on. */
    boolean on() { return on; }

    /** "settings" haptics from the bridge: keep it (survives restarts). */
    void set(boolean value) {
        if (value == on) return;
        on = value;
        prefs.edit().putBoolean(PREF_KEY, value).commit();
        Log.i("NavDeck", "haptics " + (value ? "on" : "off"));
    }

    void tap() { buzz(TAP_MS); }

    void hold() { buzz(HOLD_MS); }

    private void buzz(long ms) {
        Vibrator v = vibrator;
        if (v == null || !on) return;
        try {
            v.vibrate(ms);
        } catch (RuntimeException e) {  /* SecurityException without the permission, etc. */
            Log.w("NavDeck", "vibrate failed: " + e);
        }
    }
}
