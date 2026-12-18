package com.navdeck;

/**
 * Tap, hold and confirm on one key (docs/layouts.md "Tap and hold"). Plain Java, no Android
 * imports, so it runs in the host tests (GestureTest); MainActivity feeds it the finger and does
 * what it answers. No double tap: the GO 5000's resistive touchscreen isn't good enough for it.
 *
 * - A key without a hold and without a confirm works as it always has: "press" goes to the
 *   bridge the moment the finger lands and "release" when it lifts (hold-to-move covers need
 *   that), so nothing about today's keys changes or gets slower.
 * - A key with a hold (or a confirm, or a local tap such as a picker) waits for the finger:
 *   lifted before {@link #HOLD_MS} it is a tap, still down at {@link #HOLD_MS} it is a hold.
 *   A hold never also fires the tap. The tap then goes out as press + release together.
 * - A confirm opens the confirm overlay instead of sending; only its ✓ sends, with
 *   "confirmed":true (the bridge refuses a confirm key's action without it).
 */
public final class Gesture {
    public static final long HOLD_MS = 500;
    /** The hold bar appears only after this, so an ordinary tap never flashes it. */
    public static final long FEEDBACK_MS = 120;
    /** The confirm overlay closes by itself (= cancel) after this without a touch. */
    public static final long CONFIRM_TIMEOUT_MS = 5000;
    /** Touches on the overlay this soon after it opened are ignored (a bouncing finger). */
    public static final long CONFIRM_ARM_MS = 300;

    /** What the finger on a key turned out to be. */
    public static final int NONE = 0,
        PRESS_NOW = 1,      /* plain key: send "press" now (finger down) */
        RELEASE = 2,        /* plain key: send "release" (finger up or cancelled) */
        TAP = 3,            /* do the tap: local (picker, fader) or press + release */
        HOLD = 4,           /* do the hold: local (fader) or "hold" */
        CONFIRM_TAP = 5,    /* ask first, then the tap */
        CONFIRM_HOLD = 6;   /* ask first, then the hold */

    /** What one key can do, from its layout item (see MainActivity.keyOf). */
    public static final class Key {
        public final String id;
        public final boolean localTap;     /* the tap stays in the app (picker, dimmer fader) */
        public final boolean hold;         /* has a hold (an action or the dimmer's fader) */
        public final boolean confirmTap, confirmHold;

        public Key(String id, boolean localTap, boolean hold, boolean confirmTap,
                   boolean confirmHold) {
            this.id = id;
            this.localTap = localTap;
            this.hold = hold;
            this.confirmTap = confirmTap && !localTap;
            this.confirmHold = confirmHold && hold;
        }

        /** Today's key: press on touch, release on lift. */
        public boolean plain() { return !localTap && !hold && !confirmTap; }
    }

    private Key key;
    private long downAt;
    private boolean held;

    public Key key() { return key; }
    public boolean active() { return key != null; }
    public boolean held() { return held; }

    public int down(Key k, long now) {
        key = k;
        downAt = now;
        held = false;
        return k.plain() ? PRESS_NOW : NONE;
    }

    /** Call on a timer while the finger is down; answers HOLD/CONFIRM_HOLD once, at HOLD_MS. */
    public int tick(long now) {
        if (key == null || !key.hold || held || now - downAt < HOLD_MS) return NONE;
        held = true;
        return key.confirmHold ? CONFIRM_HOLD : HOLD;
    }

    public int up(long now) {
        Key k = key;
        if (k == null) return NONE;
        int late = tick(now);  /* the timer may not have run yet: the finger still held */
        key = null;
        if (late != NONE) return late;
        if (held) return NONE;  /* the hold already happened: the lift does nothing */
        if (k.plain()) return RELEASE;
        return k.confirmTap ? CONFIRM_TAP : TAP;
    }

    /** The finger slid off the key or the gesture was cancelled: nothing happens. */
    public int cancel() {
        Key k = key;
        key = null;
        return k != null && k.plain() ? RELEASE : NONE;
    }

    /** 0..1: how far the hold bar is filled; 0 while hidden. */
    public float progress(long now) {
        if (key == null || !key.hold) return 0f;
        if (held) return 1f;
        long t = now - downAt;
        if (t < FEEDBACK_MS) return 0f;
        return Math.min(1f, (float) (t - FEEDBACK_MS) / (HOLD_MS - FEEDBACK_MS));
    }

    /* ---------------------------------------------------------------- confirm overlay */

    /**
     * Where the confirm overlay puts its keys, in grid cells: {row, iconCol, cancelCol, okCol}
     * (-1 = not shown). The grid's middle row, centred: the key's icon (what will happen), ✕,
     * ✓. Never ✓ on the key that asked, so a bouncing finger can't confirm. Mirrored in
     * bridge/deckrender.py (confirm_cells) and the Windows app's DeckGeometry.ConfirmCells.
     */
    public static int[] confirmCells(int rows, int cols, int keyRow, int keyCol) {
        int row = rows / 2;
        int icon = -1, cancel = -1, ok;
        if (cols >= 3) {
            int c0 = (cols - 3) / 2;
            icon = c0;
            cancel = c0 + 1;
            ok = c0 + 2;
        } else if (cols == 2) {
            cancel = 0;
            ok = 1;
        } else {
            ok = 0;
        }
        if (row == keyRow && ok == keyCol && cancel >= 0) {
            int t = ok;
            ok = cancel;
            cancel = t;
        }
        return new int[] { row, icon, cancel, ok };
    }

    /** The deck → bridge line for an event; "confirmed" only when the overlay said yes. */
    public static String eventJson(String id, String event, boolean confirmed, long ts) {
        return "{\"button\":" + Json.quote(id) + ",\"event\":\"" + event + "\""
            + (confirmed ? ",\"confirmed\":true" : "") + ",\"ts\":" + ts + "}";
    }
}
