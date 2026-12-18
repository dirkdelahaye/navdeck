import com.navdeck.Backlight;
import com.navdeck.Json;
import com.navdeck.Power;

/**
 * Host-side checks for the deck's backlight state machine (idle, night, manual, low battery,
 * wake-touch swallowing) and its power reading. Fake clock, no device.
 * Run: sh apps/android/test/run_host_tests.sh
 */
public class BacklightTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    static void eq(long got, long want, String what) {
        check(got == want, what + ": got " + got + ", want " + want);
    }

    static final long MIN = 60000;

    public static void main(String[] args) {
        idle();
        idleOff();
        swallow();
        night();
        manual();
        lowBattery();
        settings();
        power();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("BacklightTest ok");
    }

    static void idle() {
        Backlight b = new Backlight(0);
        eq(b.target(0), 100, "awake at start");
        eq(b.target(10 * MIN - 1), 100, "still awake just before the timeout");
        eq(b.target(10 * MIN), 20, "dim after 10 min");
        check("idle".equals(b.reason(10 * MIN)), "reason idle");
        check(b.isDimmed(10 * MIN), "dimmed");
        b.dim = 0;
        eq(b.target(10 * MIN), 0, "dim level 0 = screen off");
        b.testIdleMs = 20000;
        eq(b.target(20000), 0, "debug idle timeout wins");
    }

    static void idleOff() {
        Backlight b = new Backlight(0);
        b.idleEnabled = false;
        eq(b.target(1000 * MIN), 100, "idle dimming off: never dims");
        check("awake".equals(b.reason(1000 * MIN)), "reason awake");
    }

    static void swallow() {
        /* dimmed but visible (dim 20): the waking touch also reaches the keys */
        Backlight a = new Backlight(0);
        long t0 = 10 * MIN;
        check(a.isDimmed(t0), "dimmed before the touch");
        check(!a.isDark(t0), "dimmed is not dark");
        check(!a.onTouch(Backlight.DOWN, t0), "DOWN on a dimmed screen reaches the keys");
        eq(a.target(t0), 100, "and wakes it");
        check(!a.onTouch(Backlight.UP, t0 + 100), "its UP too");
        /* black screen (dim 0): the waking gesture is swallowed */
        Backlight b = new Backlight(0);
        b.dim = 0;
        long t = 10 * MIN;
        check(b.isDark(t), "dark before the touch");
        check(b.onTouch(Backlight.DOWN, t), "waking DOWN swallowed");
        eq(b.target(t), 100, "woken by the touch");
        check(b.onTouch(Backlight.MOVE, t + 50), "MOVE of the waking gesture swallowed");
        check(b.onTouch(Backlight.UP, t + 100), "UP of the waking gesture swallowed");
        check(!b.onTouch(Backlight.DOWN, t + 500), "next DOWN reaches the keys");
        check(!b.onTouch(Backlight.UP, t + 600), "its UP too");
        /* a cancelled waking gesture also ends swallowing */
        long t2 = t + 600 + 10 * MIN;
        check(b.onTouch(Backlight.DOWN, t2), "DOWN on dark screen swallowed");
        check(b.onTouch(Backlight.CANCEL, t2 + 10), "CANCEL swallowed");
        check(!b.onTouch(Backlight.DOWN, t2 + 20), "after CANCEL, keys work");
        /* touches keep it awake */
        Backlight c = new Backlight(0);
        c.onTouch(Backlight.DOWN, 9 * MIN);
        c.onTouch(Backlight.UP, 9 * MIN + 100);
        eq(c.target(10 * MIN), 100, "a touch restarts the idle timer");
        eq(c.target(19 * MIN + 100), 20, "dims 10 min after the last touch");
        /* an awake screen never swallows */
        Backlight d = new Backlight(0);
        check(!d.onTouch(Backlight.DOWN, 1000), "awake: DOWN passes");
    }

    static void night() {
        Backlight b = new Backlight(0);
        b.night = true;
        b.nightLevel = 0;
        eq(b.target(MIN - 1), 100, "night: bright right after a touch");
        eq(b.target(MIN), 0, "night: dark after a minute");
        check("night".equals(b.reason(MIN)), "reason night");
        check(b.onTouch(Backlight.DOWN, 2 * MIN), "night: waking touch swallowed");
        b.onTouch(Backlight.UP, 2 * MIN + 100);
        eq(b.target(2 * MIN + 200), 100, "night: a touch wakes it fully");
        eq(b.target(3 * MIN + 100), 0, "and it goes dark again");
        b.night = false;
        eq(b.target(3 * MIN + 100), 100, "night over: awake again");
        /* night level above the idle level: after the idle timeout, the darker one wins */
        Backlight c = new Backlight(0);
        c.night = true;
        c.nightLevel = 40;
        eq(c.target(MIN), 40, "night level");
        eq(c.target(10 * MIN), 20, "idle dim is darker");
        check("idle".equals(c.reason(10 * MIN)), "reason idle when idle is darker");
        /* shorter idle than a minute: night follows it */
        Backlight d = new Backlight(0);
        d.night = true;
        d.nightLevel = 5;
        d.testIdleMs = 20000;
        eq(d.target(20000), 5, "night follows a shorter idle timeout");
    }

    static void manual() {
        Backlight b = new Backlight(0);
        b.set(0, 1000);
        eq(b.target(1000), 0, "manual off");
        check("manual".equals(b.reason(1000)), "reason manual");
        eq(b.target(100 * MIN), 0, "manual holds");
        check(b.onTouch(Backlight.DOWN, 100 * MIN), "touch on manual-off screen swallowed");
        eq(b.target(100 * MIN), 100, "touch clears manual");
        b.onTouch(Backlight.UP, 100 * MIN + 10);
        /* toggle */
        long t = 100 * MIN + 1000;
        b.toggle(0, t);
        eq(b.target(t), 0, "toggle from awake = off");
        b.toggle(0, t + 1);
        eq(b.target(t + 1), 100, "toggle from off = wake");
        /* asking for full brightness just wakes */
        Backlight c = new Backlight(0);
        c.set(100, 10 * MIN);
        eq(c.target(10 * MIN), 100, "set(100) wakes a dimmed screen");
        eq(c.target(20 * MIN), 20, "and normal idle dimming carries on");
        /* a command while the finger is still down: the gesture is not swallowed */
        Backlight d = new Backlight(0);
        check(!d.onTouch(Backlight.DOWN, 1000), "press the off key");
        d.set(0, 1050);
        check(!d.onTouch(Backlight.UP, 1100), "its release still reaches the key");
        eq(d.target(1100), 0, "and the screen stays off");
        check(d.onTouch(Backlight.DOWN, 5000), "next touch only wakes");
        /* wake() */
        Backlight e = new Backlight(0);
        e.wake(10 * MIN);
        eq(e.target(10 * MIN), 100, "wake");
    }

    static void lowBattery() {
        Backlight b = new Backlight(0);
        b.batteryLow = true;
        eq(b.awakeLevel(), 20, "low battery caps awake at the dim level");
        check(!b.isDimmed(0), "not dimmed at the cap: touches go through");
        check("battery".equals(b.reason(0)), "reason battery");
        b.dim = 0;
        eq(b.awakeLevel(), Backlight.MIN_BRIGHT, "awake never goes below MIN_BRIGHT");
        b.lowBatteryDim = false;
        eq(b.awakeLevel(), 100, "low-battery dimming off");
        Backlight c = new Backlight(0);
        c.bright = 0;
        eq(c.awakeLevel(), Backlight.MIN_BRIGHT, "bright 0 is clamped: never dark while awake");
    }

    static void settings() {
        Backlight b = new Backlight(0);
        b.applySettings(Json.parseObject("{\"type\":\"backlight\",\"idle\":true,\"idle_s\":120,"
            + "\"dim\":15,\"bright\":80,\"night\":true,\"night_level\":0,\"low_battery_dim\":false}"));
        eq(b.idleMs, 120000, "idle_s");
        eq(b.dim, 15, "dim");
        eq(b.bright, 80, "bright");
        check(b.night, "night");
        eq(b.nightLevel, 0, "night_level");
        check(!b.lowBatteryDim, "low_battery_dim");
        b.applySettings(Json.parseObject("{\"type\":\"backlight\",\"dim\":500,\"idle_s\":1}"));
        eq(b.dim, 100, "dim clamped");
        eq(b.idleMs, Backlight.MIN_IDLE_MS, "idle_s clamped to the minimum");
        eq(b.bright, 80, "absent fields unchanged");
        b.applySettings(Json.parseObject("{\"type\":\"backlight\",\"bright\":0}"));
        eq(b.bright, Backlight.MIN_BRIGHT, "bright clamped");
        Backlight c = new Backlight(0);
        c.applyCommand(Json.parseObject("{\"type\":\"backlight_set\",\"level\":0}"), 1000);
        eq(c.target(1000), 0, "command level 0");
        c.applyCommand(Json.parseObject("{\"type\":\"backlight_set\",\"toggle\":true,\"level\":0}"), 2000);
        eq(c.target(2000), 100, "command toggle wakes");
        c.applyCommand(Json.parseObject("{\"type\":\"backlight_set\",\"toggle\":true,\"level\":30}"), 3000);
        eq(c.target(3000), 30, "command toggle dims to level");
        c.applyCommand(Json.parseObject("{\"type\":\"backlight_set\"}"), 4000);
        eq(c.target(4000), 100, "command without level wakes");
        check(Backlight.windowBrightness(20) == 0.2f, "window brightness 20 -> 0.2");
        check(Backlight.windowBrightness(0) == Backlight.MIN_WINDOW_BRIGHTNESS && Backlight.windowBrightness(0) > 0f,
            "window brightness 0 -> never 0.0 (BRIGHTNESS_OVERRIDE_OFF would put the device to sleep)");
        check(Backlight.windowBrightness(1) == 0.01f, "window brightness 1 -> 0.01");
        check(Backlight.windowBrightness(150) == 1f, "window brightness clamped");
    }

    static void power() {
        Power usbFull = Power.of(Power.PLUGGED_USB, Power.STATUS_FULL, 100, 100, 4151);
        check(!usbFull.onBattery(), "USB + full = not on battery");
        check(!usbFull.low(), "not low");
        check(usbFull.json(5).equals("{\"type\":\"power\",\"on_battery\":false,\"low\":false,"
            + "\"plugged\":\"usb\",\"status\":\"full\",\"level\":100,\"voltage_mv\":4151,\"ts\":5}"),
            "power json: " + usbFull.json(5));
        Power unplugged = Power.of(Power.PLUGGED_NONE, Power.STATUS_DISCHARGING, 57, 100, 3900);
        check(unplugged.onBattery(), "unplugged = on battery");
        check(!unplugged.low(), "57% not low");
        Power low = Power.of(Power.PLUGGED_NONE, Power.STATUS_DISCHARGING, 20, 100, 3600);
        check(low.low(), "20% on battery = low");
        Power weakUsb = Power.of(Power.PLUGGED_USB, Power.STATUS_DISCHARGING, 80, 100, 3950);
        check(weakUsb.onBattery(), "plugged but discharging = on battery");
        Power lowCharging = Power.of(Power.PLUGGED_USB, Power.STATUS_CHARGING, 5, 100, 3500);
        check(!lowCharging.low(), "low level while charging is not 'low'");
        eq(Power.of(0, 3, 128, 255, 0).level, 50, "level scaled to percent");
        eq(Power.of(0, 3, 128, 255, 0).voltageMv, -1, "voltage 0 = unknown");
        eq(Power.of(0, 3, -1, 100, 0).level, -1, "level unknown");
        check(Power.of(Power.PLUGGED_AC, 2, 1, 1, 1).pluggedName().equals("ac"), "ac");
        check(Power.of(4, 4, 1, 1, 1).pluggedName().equals("other"), "wireless = other");
        check(Power.of(4, 4, 1, 1, 1).statusName().equals("not_charging"), "not_charging");
        check(Power.of(4, 1, 1, 1, 1).statusName().equals("unknown"), "unknown status");
        Power same = Power.of(Power.PLUGGED_USB, Power.STATUS_FULL, 100, 100, 4140);
        check(!usbFull.differs(same), "voltage wobble alone doesn't count");
        check(usbFull.differs(unplugged), "unplug counts");
        check(usbFull.differs(null), "first reading counts");
        check(unplugged.differs(Power.of(0, 3, 56, 100, 3900)), "a level change counts");
    }
}
