import com.navdeck.DeckLayout;
import com.navdeck.Json;

import java.util.Arrays;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * Host-side checks for the deck's layout parsing (Json + DeckLayout have no Android imports).
 * Run: sh apps/android/test/run_host_tests.sh   (WSL Debian, a JDK on PATH)
 */
public class LayoutTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    static void refuses(String msg, String why) {
        try {
            DeckLayout.parse(msg, null);
            check(false, "accepted: " + why);
        } catch (IllegalArgumentException e) {
            /* expected */
        }
    }

    static String msg(String items) {
        return "{\"type\":\"layout\",\"id\":\"t\",\"rev\":\"abc\",\"spec\":{\"lang\":\"en\","
            + "\"rows\":2,\"cols\":3,\"items\":[" + items + "]}}";
    }

    public static void main(String[] args) {
        /* the built-in office screen */
        DeckLayout b = DeckLayout.builtin();
        check(b.rows == 3 && b.cols == 5, "builtin grid 3x5");
        check(b.id.isEmpty() && b.rev.isEmpty(), "builtin has empty id/rev");
        check(b.items.size() == 15, "builtin item count " + b.items.size());
        check(b.byId.get("modus").kind == DeckLayout.KIND_PICKER, "modus is a picker");
        check(b.byId.get("modus").options.size() == 4, "modus has 4 options");
        check(!b.byId.get("ac_mode_off").onGrid(), "picker option is off-grid");
        check("-1\u00b0".equals(b.byId.get("ac_temp_down").label), "degree sign survives");
        check("step_down".equals(b.byId.get("ac_temp_down").style), "step style");
        check(b.byId.get("light_boven").activeColor == 0xFF3A2C10, "colour parsing");
        check(b.keyColor == 0xFF1E1F22, "layout key colour");
        check(b.gridItems().size() == 11, "grid items " + b.gridItems().size());

        /* a weather tile: the flag only goes on tiles */
        DeckLayout wx = DeckLayout.parse(msg(
            "{\"id\":\"w\",\"kind\":\"tile\",\"row\":0,\"col\":0,\"label\":\"Weer\","
            + "\"weather\":true},{\"id\":\"t\",\"kind\":\"tile\",\"row\":0,\"col\":1}"), null);
        check(wx.byId.get("w").weather, "weather tile flag");
        check(!wx.byId.get("t").weather, "plain tile has no weather flag");
        refuses(msg("{\"id\":\"b\",\"kind\":\"button\",\"row\":0,\"col\":0,\"weather\":true}"),
                "weather on a button");

        /* persisted form round-trips */
        DeckLayout again = DeckLayout.parse(b.json, null);
        check(again.items.size() == b.items.size(), "json round trip");

        /* a pushed layout */
        DeckLayout l = DeckLayout.parse(msg(
            "{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0,\"label\":\"Licht \\\"x\\\"\"},"
            + "{\"id\":\"p\",\"kind\":\"picker\",\"row\":1,\"col\":0,\"options\":[\"o1\",\"o2\"]},"
            + "{\"id\":\"o1\",\"kind\":\"button\"},{\"id\":\"o2\",\"kind\":\"button\","
            + "\"active_color\":\"#80112233\"}"), null);
        check("t".equals(l.id) && "abc".equals(l.rev), "id/rev");
        check("Licht \"x\"".equals(l.byId.get("a").label), "escaped quotes");
        check(l.byId.get("o2").activeColor == 0x80112233, "argb colour");

        /* refusals */
        refuses(msg("{\"id\":\"a\",\"kind\":\"button\",\"row\":2,\"col\":0}"), "row out of range");
        refuses(msg("{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0},"
            + "{\"id\":\"b\",\"kind\":\"tile\",\"row\":0,\"col\":0}"), "same cell");
        refuses(msg("{\"id\":\"a\",\"kind\":\"tile\"}"), "tile off grid");
        refuses(msg("{\"id\":\"a\",\"kind\":\"knob\",\"row\":0,\"col\":0}"), "unknown kind");
        refuses(msg("{\"id\":\"p\",\"kind\":\"picker\",\"row\":0,\"col\":0,\"options\":[\"x\"]}"),
            "picker option missing");
        refuses(msg("{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0,\"color\":\"red\"}"),
            "bad colour");
        refuses(msg("{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0,\"style\":\"x\"}"),
            "bad style");
        refuses("{\"type\":\"layout\"}", "no spec");
        refuses("{\"type\":\"layout\",", "broken json");
        Set<String> icons = new HashSet<String>(Arrays.asList("bolt"));
        try {
            DeckLayout.parse(msg("{\"id\":\"a\",\"kind\":\"button\",\"row\":0,\"col\":0,"
                + "\"icon\":\"lightbulb\"}"), icons);
            check(false, "accepted an unknown icon");
        } catch (IllegalArgumentException e) {
            check(e.getMessage().contains("lightbulb"), "unknown icon message");
        }

        /* Json basics */
        Map<String, Object> m = Json.parseObject("{\"a\":[1,2.5,true,null,\"\\u00e9\"]}");
        check("{\"a\":[1,2.5,true,null,\"\u00e9\"]}".equals(Json.write(m)), "json write");

        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("LayoutTest: all ok");
    }
}
