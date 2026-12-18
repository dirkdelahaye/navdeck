import com.navdeck.DeckLayout;
import com.navdeck.Json;
import com.navdeck.Thermostat;

import java.util.List;
import java.util.Map;

/** Host tests for thermostat keys (Thermostat.java): the model, -/+ stepping and holding, the
 *  pop-over's panels and rows and the "climate" lines. Run by run_host_tests.sh. bridge/tests/
 *  test_climate.py checks deckrender's thermo_panels / thermo_row_at against the same cases. */
public class ThermostatTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    static void eq(Object a, Object b, String what) {
        check(a == null ? b == null : a.equals(b), what + ": " + a + " != " + b);
    }

    /* climate.office as the bridge sends it (the Daikin: 6 modes, 4 presets, 7 fan modes) */
    static final String DAIKIN = "{\"type\":\"climate\",\"id\":\"airco\",\"available\":true,"
        + "\"current\":20,\"target\":16,\"step\":1,\"min\":7,\"max\":35,\"unit\":\"°C\","
        + "\"mode\":\"heat\",\"modes\":[[\"off\",\"Off\"],[\"heat\",\"Heat\"],[\"cool\",\"Cool\"],"
        + "[\"heat_cool\",\"Auto\"]],\"action\":\"heating\",\"action_label\":\"Heating\","
        + "\"preset\":\"none\",\"presets\":[[\"none\",\"None\"],[\"away\",\"Away\"],"
        + "[\"eco\",\"Eco\"],[\"boost\",\"Boost\"]],\"fan\":\"Auto\",\"fans\":[[\"Auto\",\"Auto\"],"
        + "[\"Silence\",\"Silent\"],[\"1\",\"1\"],[\"2\",\"2\"],[\"3\",\"3\"],[\"4\",\"4\"],"
        + "[\"5\",\"5\"]]}";

    public static void main(String[] args) {
        model();
        stepping();
        panels();
        text();
        layout();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("ThermostatTest ok");
    }

    static Thermostat.Model daikin() {
        Thermostat.Model m = new Thermostat.Model();
        m.remote(Json.parseObject(DAIKIN));
        return m;
    }

    static void model() {
        Thermostat.Model m = daikin();
        check(m.known && m.available, "known");
        eq(m.target, 16.0, "target");
        eq(m.current, 20.0, "current");
        eq(m.modes.size(), 4, "modes");
        eq(m.label(m.modes, "heat_cool"), "Auto", "mode label");
        eq(m.fans.size(), 7, "fans");
        check(m.running() && m.canStep(), "heat runs and steps");
        Map<String, Object> off = Json.parseObject(DAIKIN.replace("\"mode\":\"heat\"",
            "\"mode\":\"off\""));
        m.remote(off);
        check(!m.running() && !m.canStep(), "off: no -/+");
        Thermostat.Model u = new Thermostat.Model();
        u.remote(Json.parseObject("{\"type\":\"climate\",\"id\":\"x\",\"available\":false}"));
        check(u.known && !u.available && !u.canStep(), "unavailable");
    }

    static void stepping() {
        Thermostat.Model m = daikin();
        long t = 1000;
        eq(m.bump(1, t), 17.0, "+1");
        eq(m.bump(1, t + 100), 18.0, "+1 again, from the held value");
        eq(m.shownTarget(t + 200), 18.0, "held");
        m.remote(Json.parseObject(DAIKIN));  /* HA still says 16 */
        eq(m.shownTarget(t + 300), 18.0, "HA's old value doesn't win while held");
        eq(m.shownTarget(t + 100 + Thermostat.HOLD_MS + 1), 16.0, "hold ends");
        m.bump(1, t + 10000);
        m.remote(Json.parseObject(DAIKIN.replace("\"target\":16", "\"target\":17")));
        eq(m.shownTarget(t + 10001), 17.0, "HA has it: hold ends early");
        /* clamped, and nothing at the end */
        Thermostat.Model h = new Thermostat.Model();
        h.remote(Json.parseObject(DAIKIN.replace("\"target\":16", "\"target\":35")));
        check(Double.isNaN(h.bump(1, 0)), "at max: nothing to send");
        eq(h.bump(-1, 0), 34.0, "down from max");
        /* half steps snap to the grid */
        Thermostat.Model s = new Thermostat.Model();
        s.remote(Json.parseObject(DAIKIN.replace("\"step\":1", "\"step\":0.5")
            .replace("\"target\":16", "\"target\":20.3")));
        eq(s.bump(1, 0), 21.0, "20.3 + 0.5 snaps to 21");
        eq(s.bump(-1, 1), 20.5, "then 20.5");
    }

    static String kinds(Thermostat.Model m) {
        StringBuilder b = new StringBuilder();
        for (int k : Thermostat.panels(m)) b.append(k);
        return b.toString();
    }

    static void panels() {
        Thermostat.Model m = daikin();
        eq(kinds(m), "0123", "setpoint, modes, fans, presets");
        /* the office deck's pop-over: 8 .. 264 px tall */
        eq(Thermostat.fit(8, 264, Thermostat.FANS, 7), 7, "7 fan modes fit");
        eq(Thermostat.fit(8, 264, Thermostat.MODES, 12), 9, "rows of MIN_ROW at most");
        eq(Thermostat.rowAt(8, 264, Thermostat.MODES, 4, 20), 0, "first mode");
        eq(Thermostat.rowAt(8, 264, Thermostat.MODES, 4, 250), 3, "last mode");
        eq(Thermostat.rowAt(8, 264, Thermostat.MODES, 4, 300), 3, "below: the nearest");
        eq(Thermostat.rowAt(8, 264, Thermostat.FANS, 7, 20), -1, "the fan icon: none");
        eq(Thermostat.rowAt(8, 264, Thermostat.FANS, 7, 50), 0, "first fan mode");
        eq(Math.round(Thermostat.rowCy(8, 264, Thermostat.MODES, 4, 0)), 46, "row centre");
        eq(Thermostat.stepAt(8, 264, 30), 1, "top third: +");
        eq(Thermostat.stepAt(8, 264, 136), 0, "the number: nothing");
        eq(Thermostat.stepAt(8, 264, 250), -1, "bottom third: -");
        m.presets.clear();
        m.fans.clear();
        eq(kinds(m), "01", "no fans, no presets");
        m.modes.clear();
        eq(kinds(m), "0", "setpoint only");
    }

    static void text() {
        eq(Thermostat.fmtTarget(21, 1), "21°", "whole");
        eq(Thermostat.fmtTarget(21.5, 0.5), "21.5°", "half");
        eq(Thermostat.fmtTarget(21.0, 0.5), "21°", "whole at half step");
        eq(Thermostat.fmtCurrent(20.46), "20.5°", "current");
        eq(Thermostat.stepLabel(true, 1), "+1°", "+1");
        eq(Thermostat.stepLabel(false, 0.5), "-0.5°", "-0.5");
        eq(Thermostat.targetJson("airco", 21.5),
            "{\"type\":\"climate\",\"id\":\"airco\",\"target\":21.5}", "target line");
        eq(Thermostat.targetJson("airco", 21.0),
            "{\"type\":\"climate\",\"id\":\"airco\",\"target\":21}", "whole target line");
        eq(Thermostat.choiceJson("airco", "hvac_mode", "cool"),
            "{\"type\":\"climate\",\"id\":\"airco\",\"hvac_mode\":\"cool\"}", "mode line");
        eq(Thermostat.modeIcon("heat"), "heat", "mode icon");
        eq(Thermostat.modeIcon("weird"), Thermostat.OTHER_MODE_ICON, "unknown mode icon");
        eq(Thermostat.actionColor("heating"), Thermostat.actionColor("preheating"), "pills");
    }

    static void layout() {
        String spec = "{\"type\":\"layout\",\"id\":\"t\",\"rev\":\"r\",\"spec\":{\"rows\":3,"
            + "\"cols\":5,\"items\":[{\"id\":\"airco\",\"kind\":\"button\",\"row\":1,\"col\":0,"
            + "\"label\":\"AC\",\"icon\":\"device_thermostat\",\"thermostat\":true,"
            + "\"close_after\":20}]}}";
        DeckLayout l = DeckLayout.parse(spec, null);
        DeckLayout.Item it = l.items.get(0);
        check(it.thermostat, "thermostat flag");
        eq(it.closeAfter, 20, "close_after");
        DeckLayout d = DeckLayout.parse(spec.replace(",\"close_after\":20", ""), null);
        eq(d.items.get(0).closeAfter, Thermostat.CLOSE_AFTER_S, "default close_after");
        boolean refused = false;
        try {
            DeckLayout.parse(spec.replace("\"row\":1,\"col\":0,", ""), null);
        } catch (IllegalArgumentException e) {
            refused = true;
        }
        check(refused, "a thermostat must be on the grid");
    }
}
