import com.navdeck.DeckLayout;
import com.navdeck.Dimmer;
import com.navdeck.Fader;

/** Host tests for a dimmer key's light-specific half (Dimmer.java) on the shared Fader:
 *  run by run_host_tests.sh. GO 5000 numbers: the staanlamp at col 1 opens its fader over
 *  x 98..170, y 8..260 (the pill from 34 to 230, the lamp icon below it). */
public class DimmerTest {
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
        staticMath();
        power();
        model();
        layout();
        color();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("DimmerTest ok");
    }

    static void staticMath() {
        eq(Fader.levelAt(110, 10, 110, 0, -1), 0, "bottom = 0");
        eq(Fader.levelAt(10, 10, 110, 0, -1), 100, "top = 100");
        eq(Fader.levelAt(60, 10, 110, 10, -1), 50, "pad keeps the middle");
        for (int v = 0; v <= 100; v++) {
            eq(Fader.levelAt(Fader.yFor(v, 14, 254, 0), 14, 254, 0, -1), v, "round trip " + v);
        }
    }

    static Fader staanlamp() {
        return new Fader(Dimmer.KIND, "floor_lamp", 0xFFFFC107, 0f, 0f).at(98, 8, 170, 260);
    }

    static void power() {
        Fader f = staanlamp();
        check(Dimmer.onPower(f, 134, 245), "the lamp icon is the on/off button");
        check(Dimmer.onPower(f, 134, 231), "just below the pill");
        check(!Dimmer.onPower(f, 134, 200), "the pill drags, it isn't on/off");
        check(!Dimmer.onPower(f, 134, 20), "the value text isn't on/off");
        check(!Dimmer.onPower(f, 40, 245), "another column");
        check(f.contains(134, 200), "the pill is the fader's");
        f.drag(f.trackBottom() - (f.trackBottom() - f.trackTop()) * 0.3f);
        eq(f.percent(), 30, "a touch at 30 % of the pill");
    }

    static void model() {
        Dimmer.Model m = new Dimmer.Model();
        check(!m.known, "unknown at first");
        m.remote(80, true, true, true);
        check(m.known, "known after a level");
        eq(m.shown(1000), 80, "shows HA's value");
        /* drag: first value goes at once, then at most one per SEND_MS, only new values */
        eq(m.start(40, 2000), 40, "finger down sends");
        eq(m.drag(41, 2050), -1, "too soon");
        eq(m.drag(42, 2100), 42, "after SEND_MS");
        eq(m.drag(42, 2300), -1, "same value: nothing");
        m.remote(60, true, true, true);
        eq(m.shown(2310), 42, "HA's in-between value ignored while dragging");
        eq(m.release(30, 2320), 30, "release always sends");
        check(!m.dragging, "not dragging after release");
        m.remote(42, true, true, true);
        eq(m.shown(2400), 30, "held after release");
        m.remote(30, true, true, true);
        eq(m.shown(2500), 30, "HA confirms");
        m.remote(55, true, true, true);
        eq(m.shown(2600), 55, "confirmed: follows HA again (someone dimmed elsewhere)");
        /* hold expires without a confirmation */
        m.start(10, 5000);
        m.release(10, 5000);
        m.remote(77, true, true, true);
        eq(m.shown(5100), 10, "still held");
        eq(m.shown(5000 + Dimmer.HOLD_MS), 77, "hold over: HA wins");
        /* off / on */
        m.remote(0, false, true, true);
        eq(m.shown(9000), 0, "off shows 0");
        check(!m.shownOn(9000), "off");
        check(m.togglePower(9100), "power on asks for on");
        check(!m.shownOn(9100), "on waits for HA");
        m.remote(64, true, true, true);
        check(!m.togglePower(9300), "power off asks for off");
        check(!m.shownOn(9300), "off shows at once");
        eq(m.shown(9300), 0, "empty pill at once");
        /* cancel */
        m.remote(64, true, true, true);
        m.start(5, 20000);
        m.cancel();
        eq(m.shown(20001), 64, "cancel: back to HA");
        /* wire lines */
        check(Dimmer.levelJson("staanlamp", 42, false)
            .equals("{\"type\":\"dimmer\",\"id\":\"staanlamp\",\"level\":42,\"final\":false}"),
            "level line");
        check(Dimmer.levelJson("x", 140, true).contains("\"level\":100,\"final\":true"),
            "level clamped");
        check(Dimmer.powerJson("x", false).equals("{\"type\":\"dimmer\",\"id\":\"x\",\"on\":false}"),
            "power line");
    }

    static void layout() {
        String base = "{\"type\":\"layout\",\"id\":\"t\",\"rev\":\"r\",\"spec\":{\"rows\":3,"
            + "\"cols\":5,\"items\":[";
        DeckLayout l = DeckLayout.parse(base + "{\"id\":\"lamp\",\"kind\":\"button\",\"row\":2,"
            + "\"col\":1,\"dimmer\":true,\"fill_color\":\"#ffc107\",\"close_after\":15}]}}", null);
        DeckLayout.Item it = l.byId.get("lamp");
        check(it.dimmer, "dimmer parsed");
        eq(it.fillColor, 0xFFFFC107, "fill colour");
        eq(it.closeAfter, 15, "close_after");
        DeckLayout plain = DeckLayout.parse(base + "{\"id\":\"b\",\"kind\":\"button\",\"row\":0,"
            + "\"col\":0}]}}", null);
        check(!plain.byId.get("b").dimmer, "plain button");
        eq(plain.byId.get("b").closeAfter, Dimmer.CLOSE_AFTER_S, "default close_after");
        boolean threw = false;
        try {
            DeckLayout.parse(base + "{\"id\":\"t\",\"kind\":\"tile\",\"row\":0,\"col\":0,"
                + "\"dimmer\":true}]}}", null);
        } catch (IllegalArgumentException e) {
            threw = true;
        }
        check(threw, "a tile can't be a dimmer");
    }

    static void color() {
        /* the "level" line's colour half (docs/protocol.md "Dimmers") */
        Dimmer.Look l = Dimmer.Look.parse("{\"type\":\"level\",\"id\":\"lamp\",\"value\":80,"
            + "\"on\":true,\"dimmable\":true,\"kmin\":2000,\"kmax\":6535,\"kelvin\":2702,"
            + "\"rgb\":\"#ffa757\",\"color\":true}");
        eq(l.kmin, 2000, "kmin");
        eq(l.kmax, 6535, "kmax");
        eq(l.kelvin, 2702, "kelvin");
        eq(l.rgb, 0xFFFFA757, "rgb");
        check(l.color && l.hasCt(), "colour + ct");
        Dimmer.Look plain = Dimmer.Look.parse("{\"type\":\"level\",\"id\":\"x\",\"value\":5}");
        check(!plain.hasCt() && !plain.color && plain.rgb == 0 && plain.kelvin == -1,
            "brightness-only light");

        /* kelvin <-> fader value, snapped to 50 K */
        eq(Dimmer.kelvinAt(0f, 2000, 6535), 2000, "bottom = warmest");
        eq(Dimmer.kelvinAt(1f, 2000, 6535), 6535, "top = coolest (clamped, not snapped past)");
        eq(Dimmer.kelvinAt(Dimmer.kelvinValue(2700, 2000, 6500), 2000, 6500), 2700, "round trip");
        /* kelvinRgb: the bridge's kelvin_rgb (test_dimmer compares a table) */
        eq(Dimmer.kelvinRgb(6600), 0xFFFFFFFD, "6600 K is (nearly) white");
        check(((Dimmer.kelvinRgb(2000) >> 16) & 0xFF) == 255
            && (Dimmer.kelvinRgb(2000) & 0xFF) < 60, "2000 K is orange");
        eq(Dimmer.kelvinGradient(2000, 6500).length, 5, "gradient stops");

        /* panel columns: right while they fit, then left */
        int[] c = Dimmer.columns(1, 5, 3);
        check(c.length == 3 && c[0] == 1 && c[1] == 2 && c[2] == 3, "col 1: 1,2,3");
        c = Dimmer.columns(4, 5, 3);
        check(c[0] == 4 && c[1] == 3 && c[2] == 2, "last col: 4,3,2");
        c = Dimmer.columns(3, 5, 3);
        check(c[0] == 3 && c[1] == 4 && c[2] == 2, "col 3: 3,4,2");
        eq(Dimmer.columns(0, 2, 3).length, 2, "a 2-column grid has room for 2");

        /* swatches: the nearest row, inside the column (+ HIT) */
        eq(Dimmer.swatchAt(0, 0, 72, 252, 6, 36, Dimmer.swatchCy(0, 252, 6, 0)), 0, "first");
        eq(Dimmer.swatchAt(0, 0, 72, 252, 6, 36, Dimmer.swatchCy(0, 252, 6, 5)), 5, "last");
        eq(Dimmer.swatchAt(0, 0, 72, 252, 6, 36, 251), 5, "bottom edge");
        eq(Dimmer.swatchAt(0, 0, 72, 252, 6, 100, 100), -1, "beside the column");
        check(Dimmer.swatchR(0, 0, 72, 252, 6) >= 12, "swatches big enough to hit");
        /* the light's colour finds its preset (HA reports it through its gamut) */
        eq(Dimmer.presetFor(0xFFFF4A35, Dimmer.DEFAULT_COLORS), 0, "red-ish -> red");
        eq(Dimmer.presetFor(0xFF1E88FF, Dimmer.DEFAULT_COLORS), 4, "blue-ish -> blue");
        eq(Dimmer.presetFor(0xFFFFF4E8, Dimmer.DEFAULT_COLORS), -1, "white: no preset");
        eq(Dimmer.presetFor(0, Dimmer.DEFAULT_COLORS), -1, "no colour");

        /* lines to the bridge */
        check(Dimmer.kelvinJson("lamp", 2700, true).equals(
            "{\"type\":\"dimmer\",\"id\":\"lamp\",\"kelvin\":2700,\"final\":true}"), "kelvin line");
        check(Dimmer.rgbJson("lamp", 0xFF0A84FF).equals(
            "{\"type\":\"dimmer\",\"id\":\"lamp\",\"rgb\":\"#0a84ff\"}"), "rgb line");

        /* the finger on the kelvin fader: throttled, release always, held, then HA */
        Dimmer.Model m = new Dimmer.Model();
        m.remoteLook(l);
        eq(m.shownKelvin(0), 2702, "HA's kelvin");
        eq(m.temp.start(3000, 1000), 3000, "first value goes");
        eq(m.temp.drag(3100, 1050), -1, "throttled");
        eq(m.temp.drag(3200, 1200), 3200, "after SEND_MS");
        eq(m.shownKelvin(1200), 3200, "finger's while dragging");
        eq(m.temp.release(3300, 1250), 3300, "release always goes");
        eq(m.shownKelvin(1250 + Dimmer.HOLD_MS - 1), 3300, "held after release");
        eq(m.shownKelvin(1250 + Dimmer.HOLD_MS), 2702, "then HA's again");
        eq(m.tint(1260), Dimmer.kelvinRgb(3300), "key tint follows the finger");
        eq(m.tint(1250 + Dimmer.HOLD_MS), 0xFFFFA757, "then the light's colour");
        m.temp.release(4000, 5000);
        Dimmer.Look later = Dimmer.Look.parse("{\"kmin\":2000,\"kmax\":6535,\"kelvin\":4000}");
        m.remoteLook(later);
        eq(m.shownKelvin(5001), 4000, "HA confirmed: hold ends");

        /* layout: colors */
        String base = "{\"type\":\"layout\",\"id\":\"t\",\"rev\":\"r\",\"spec\":{\"rows\":3,"
            + "\"cols\":5,\"items\":[";
        DeckLayout dl = DeckLayout.parse(base + "{\"id\":\"lamp\",\"kind\":\"button\",\"row\":2,"
            + "\"col\":1,\"dimmer\":true,\"colors\":[\"#ff0000\",\"#00ff00\"]}]}}", null);
        int[] cs = dl.byId.get("lamp").colors;
        check(cs != null && cs.length == 2 && cs[1] == 0xFF00FF00, "colors parsed");
        dl = DeckLayout.parse(base + "{\"id\":\"lamp\",\"kind\":\"button\",\"row\":2,"
            + "\"col\":1,\"dimmer\":true,\"colors\":[]}]}}", null);
        eq(dl.byId.get("lamp").colors.length, 0, "colors = [] (no presets)");
        check(DeckLayout.parse(base + "{\"id\":\"lamp\",\"kind\":\"button\",\"row\":2,"
            + "\"col\":1,\"dimmer\":true}]}}", null).byId.get("lamp").colors == null,
            "no colors: the default");
    }
}
