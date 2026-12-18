import com.navdeck.DeckLayout;
import com.navdeck.Gesture;

/** Host tests for tap, hold and confirm (Gesture.java) and their layout fields: run by
 *  run_host_tests.sh. */
public class GestureTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    static void eq(long a, long b, String what) {
        check(a == b, what + ": " + a + " != " + b);
    }

    public static void main(String[] args) {
        plainKeyUnchanged();
        tapAndHold();
        holdNeverAlsoTaps();
        confirm();
        localTap();
        cancel();
        progress();
        cells();
        json();
        layout();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("GestureTest ok");
    }

    static Gesture.Key key(boolean local, boolean hold, boolean ct, boolean ch) {
        return new Gesture.Key("k", local, hold, ct, ch);
    }

    /* Today's keys: press the moment the finger lands, release when it lifts. */
    static void plainKeyUnchanged() {
        Gesture g = new Gesture();
        eq(g.down(key(false, false, false, false), 0), Gesture.PRESS_NOW, "plain down");
        eq(g.tick(2000), Gesture.NONE, "plain never holds");
        eq(g.up(3000), Gesture.RELEASE, "plain up, even after a long press");
        eq(g.up(3001), Gesture.NONE, "second up");
    }

    static void tapAndHold() {
        Gesture g = new Gesture();
        eq(g.down(key(false, true, false, false), 1000), Gesture.NONE, "hold key down: wait");
        eq(g.tick(1000 + Gesture.HOLD_MS - 1), Gesture.NONE, "not yet");
        eq(g.up(1000 + Gesture.HOLD_MS - 1), Gesture.TAP, "short = tap");
        g.down(key(false, true, false, false), 0);
        eq(g.tick(Gesture.HOLD_MS), Gesture.HOLD, "hold at 500 ms");
        check(g.held(), "held");
        eq(g.tick(Gesture.HOLD_MS + 50), Gesture.NONE, "hold fires once");
    }

    static void holdNeverAlsoTaps() {
        Gesture g = new Gesture();
        g.down(key(false, true, false, false), 0);
        eq(g.tick(600), Gesture.HOLD, "hold");
        eq(g.up(900), Gesture.NONE, "the lift after a hold does nothing");
        /* the timer hadn't run yet when the finger lifted late: still a hold, once */
        g.down(key(false, true, false, false), 0);
        eq(g.up(700), Gesture.HOLD, "late lift = hold");
        eq(g.up(701), Gesture.NONE, "and only once");
    }

    static void confirm() {
        Gesture g = new Gesture();
        eq(g.down(key(false, false, true, false), 0), Gesture.NONE, "confirm key waits");
        eq(g.up(100), Gesture.CONFIRM_TAP, "tap asks");
        eq(g.down(key(false, false, true, false), 0), Gesture.NONE, "again");
        eq(g.up(2000), Gesture.CONFIRM_TAP, "no hold: a long tap is still a tap");
        g.down(key(false, true, false, true), 0);
        eq(g.up(100), Gesture.TAP, "hold-confirm key: the tap doesn't ask");
        g.down(key(false, true, false, true), 0);
        eq(g.tick(500), Gesture.CONFIRM_HOLD, "the hold asks");
        eq(g.up(800), Gesture.NONE, "lift after asking");
        check(!new Gesture.Key("x", false, false, false, true).confirmHold,
            "no hold, no hold confirm");
    }

    /* Pickers and a dimmer's fader: the tap stays local and can't be confirmed. */
    static void localTap() {
        Gesture g = new Gesture();
        Gesture.Key k = key(true, false, true, false);
        check(!k.confirmTap, "local tap never asks");
        eq(g.down(k, 0), Gesture.NONE, "local: nothing on down");
        eq(g.up(50), Gesture.TAP, "local tap");
        g.down(key(true, true, false, false), 0);  /* a dimmer with a hold action */
        eq(g.tick(500), Gesture.HOLD, "local tap, hold action");
    }

    static void cancel() {
        Gesture g = new Gesture();
        g.down(key(false, false, false, false), 0);
        eq(g.cancel(), Gesture.RELEASE, "plain slid off: release");
        g.down(key(false, true, false, false), 0);
        eq(g.cancel(), Gesture.NONE, "hold key slid off: nothing");
        eq(g.tick(800), Gesture.NONE, "and no hold later");
        eq(g.up(900), Gesture.NONE, "nor a tap");
    }

    static void progress() {
        Gesture g = new Gesture();
        g.down(key(false, false, false, false), 0);
        check(g.progress(400) == 0f, "no bar without a hold");
        g.down(key(false, true, false, false), 0);
        check(g.progress(Gesture.FEEDBACK_MS - 1) == 0f, "hidden at first");
        float mid = g.progress((Gesture.FEEDBACK_MS + Gesture.HOLD_MS) / 2);
        check(mid > 0.45f && mid < 0.55f, "half way: " + mid);
        check(g.progress(Gesture.HOLD_MS) == 1f, "full at the hold");
        g.tick(Gesture.HOLD_MS);
        check(g.progress(5000) == 1f, "full once held");
    }

    static void cells() {
        int[] c = Gesture.confirmCells(3, 5, 2, 3);
        check(c[0] == 1 && c[1] == 1 && c[2] == 2 && c[3] == 3, "3x5 middle row: icon, x, ok");
        c = Gesture.confirmCells(3, 5, 1, 3);
        check(c[2] == 3 && c[3] == 2, "ok never on the asking key: swapped");
        c = Gesture.confirmCells(2, 2, 0, 0);
        check(c[0] == 1 && c[1] == -1 && c[2] == 0 && c[3] == 1, "2x2");
        c = Gesture.confirmCells(1, 1, 0, 0);
        check(c[0] == 0 && c[1] == -1 && c[2] == -1 && c[3] == 0, "1x1: just ok");
        c = Gesture.confirmCells(4, 6, 0, 0);
        check(c[0] == 2 && c[1] == 1 && c[2] == 2 && c[3] == 3, "4x6");
    }

    static void json() {
        check(Gesture.eventJson("a\"b", "hold", true, 5).equals(
            "{\"button\":\"a\\\"b\",\"event\":\"hold\",\"confirmed\":true,\"ts\":5}"),
            "event json: " + Gesture.eventJson("a\"b", "hold", true, 5));
        check(Gesture.eventJson("k", "press", false, 7).equals(
            "{\"button\":\"k\",\"event\":\"press\",\"ts\":7}"), "unconfirmed: no field");
    }

    static void layout() {
        String msg = "{\"type\":\"layout\",\"id\":\"t\",\"rev\":\"r\",\"spec\":{\"rows\":2,"
            + "\"cols\":3,\"items\":["
            + "{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0,\"hold\":true,"
            + "\"hold_confirm\":true},"
            + "{\"id\":\"b\",\"kind\":\"button\",\"row\":0,\"col\":1,\"confirm\":true},"
            + "{\"id\":\"c\",\"kind\":\"button\",\"row\":0,\"col\":2,\"dimmer\":true,"
            + "\"flyout\":\"hold\"},"
            + "{\"id\":\"d\",\"kind\":\"button\",\"row\":1,\"col\":0}]}}";
        DeckLayout l = DeckLayout.parse(msg, null);
        DeckLayout.Item a = l.byId.get("a"), b = l.byId.get("b"), c = l.byId.get("c"),
            d = l.byId.get("d");
        check(a.hold && a.holdConfirm && !a.confirm, "a: hold + confirm");
        check(!b.hold && b.confirm, "b: confirm tap");
        check(c.flyoutOnHold && !c.hold, "c: fader on hold");
        check(!d.hold && !d.confirm && !d.flyoutOnHold, "d: plain");
        try {
            DeckLayout.parse(msg.replace("\"flyout\":\"hold\"", "\"flyout\":\"double\""), null);
            check(false, "bad flyout accepted");
        } catch (IllegalArgumentException expected) {
            /* ok */
        }
    }
}
