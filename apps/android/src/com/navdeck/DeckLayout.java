package com.navdeck;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * A deck layout as pushed by the bridge (docs/layouts.md, protocol v3):
 * {"type":"layout","id":..,"rev":..,"spec":{lang,title,rows,cols,colours,items:[...]}}.
 * The spec is look-only: no Home Assistant data ever reaches the deck.
 *
 * Plain Java, no Android imports (colours are ARGB ints), so it can be compiled and tested on a
 * host JVM. The deck keeps the last accepted message in files/layout.json and falls back to
 * {@link #builtin()} (today's office screen) when it has none.
 */
public final class DeckLayout {
    public static final int KIND_TILE = 0, KIND_BUTTON = 1, KIND_PICKER = 2;
    public static final String[] STYLES = { "key", "step_up", "step_down" };
    public static final int MAX_GRID = 12;

    public static final class Item {
        public String id;
        public int kind;
        public int row = -1, col = -1;      /* -1/-1: off-grid (a picker option) */
        public String label = "";
        public String icon;                 /* name in assets/icons/, or null */
        public String style = "key";
        public Integer color, iconColor, activeColor, activeIconColor;  /* null = default */
        public List<String> options = Collections.emptyList();          /* pickers */
        public boolean dimmer;              /* a light dimmer: tap opens the fly-out fader */
        public Integer fillColor;           /* dimmers: the bar's fill (null = default) */
        public int closeAfter = 10;         /* dimmers: s without a touch before it closes */
        public boolean weather;             /* a weather tile: the bridge's "weather" lines
                                               swap in the condition icon and high/low */
        public int[] colors;                /* dimmers: colour presets (null = default) */
        public boolean thermostat;          /* a climate entity: tap opens the thermostat */
        public boolean flyoutOnHold;        /* dimmers: hold opens the fader, a tap toggles */
        public boolean hold;                /* has a hold action (the bridge knows which) */
        public boolean confirm, holdConfirm; /* ask on the deck before the tap / the hold */

        public boolean onGrid() { return row >= 0; }
    }

    public String id = "";       /* "" = the built-in fallback */
    public String rev = "";
    public String lang = "nl";
    public String title = "";
    public int rows, cols;
    public Integer background, keyColor, iconColor, textColor;
    public final List<Item> items = new ArrayList<Item>();
    public final Map<String, Item> byId = new HashMap<String, Item>();
    /** The raw message, re-serialised: what gets written to files/layout.json. */
    public String json = "";

    /**
     * Parses and validates a layout message. {@code icons} = icon names the app has (null: don't
     * check). Throws IllegalArgumentException with a short reason on anything wrong.
     */
    @SuppressWarnings("unchecked")
    public static DeckLayout parse(String messageJson, Set<String> icons) {
        Map<String, Object> msg = Json.parseObject(messageJson);
        Object specObj = msg.get("spec");
        if (!(specObj instanceof Map)) throw new IllegalArgumentException("no spec");
        Map<String, Object> spec = (Map<String, Object>) specObj;
        DeckLayout l = new DeckLayout();
        l.id = str(msg.get("id"), "");
        l.rev = str(msg.get("rev"), "");
        l.lang = str(spec.get("lang"), "en");
        l.title = str(spec.get("title"), l.id);
        l.rows = intIn(spec.get("rows"), 1, MAX_GRID, "rows");
        l.cols = intIn(spec.get("cols"), 1, MAX_GRID, "cols");
        l.background = color(spec.get("background"), "background");
        l.keyColor = color(spec.get("key_color"), "key_color");
        l.iconColor = color(spec.get("icon_color"), "icon_color");
        l.textColor = color(spec.get("text_color"), "text_color");
        Object itemsObj = spec.get("items");
        if (!(itemsObj instanceof List)) throw new IllegalArgumentException("no items");
        Set<String> cells = new HashSet<String>();
        for (Object o : (List<Object>) itemsObj) {
            if (!(o instanceof Map)) throw new IllegalArgumentException("item is not an object");
            Map<String, Object> m = (Map<String, Object>) o;
            Item it = new Item();
            it.id = str(m.get("id"), "");
            if (it.id.length() == 0) throw new IllegalArgumentException("item without id");
            if (l.byId.containsKey(it.id)) throw new IllegalArgumentException("duplicate id " + it.id);
            String kind = str(m.get("kind"), "");
            if ("tile".equals(kind)) it.kind = KIND_TILE;
            else if ("button".equals(kind)) it.kind = KIND_BUTTON;
            else if ("picker".equals(kind)) it.kind = KIND_PICKER;
            else throw new IllegalArgumentException(it.id + ": unknown kind '" + kind + "'");
            if (m.containsKey("row") || m.containsKey("col")) {
                it.row = intIn(m.get("row"), 0, l.rows - 1, it.id + ".row");
                it.col = intIn(m.get("col"), 0, l.cols - 1, it.id + ".col");
                if (!cells.add(it.row + "," + it.col)) {
                    throw new IllegalArgumentException(it.id + ": cell already used");
                }
            } else if (it.kind != KIND_BUTTON) {
                throw new IllegalArgumentException(it.id + ": needs row and col");
            }
            it.label = str(m.get("label"), "");
            it.icon = m.get("icon") == null ? null : str(m.get("icon"), null);
            if (it.icon != null && icons != null && !icons.contains(it.icon)) {
                throw new IllegalArgumentException("unknown icon '" + it.icon + "'");
            }
            it.style = str(m.get("style"), "key");
            boolean styleOk = false;
            for (String st : STYLES) if (st.equals(it.style)) styleOk = true;
            if (!styleOk) throw new IllegalArgumentException(it.id + ": unknown style " + it.style);
            it.color = color(m.get("color"), it.id + ".color");
            it.iconColor = color(m.get("icon_color"), it.id + ".icon_color");
            it.activeColor = color(m.get("active_color"), it.id + ".active_color");
            it.activeIconColor = color(m.get("active_icon_color"), it.id + ".active_icon_color");
            if (Boolean.TRUE.equals(m.get("dimmer"))) {
                if (it.kind != KIND_BUTTON || !it.onGrid()) {
                    throw new IllegalArgumentException(it.id + ": a dimmer must be a grid button");
                }
                it.dimmer = true;
                it.fillColor = color(m.get("fill_color"), it.id + ".fill_color");
                if (m.containsKey("close_after")) {
                    it.closeAfter = intIn(m.get("close_after"), 3, 120, it.id + ".close_after");
                }
                Object cs = m.get("colors");
                if (cs != null) {
                    if (!(cs instanceof List) || ((List<Object>) cs).size() > 6) {
                        throw new IllegalArgumentException(it.id + ".colors: up to 6 colours");
                    }
                    List<Object> lst = (List<Object>) cs;
                    it.colors = new int[lst.size()];
                    for (int i = 0; i < lst.size(); i++) {
                        Integer c = color(lst.get(i), it.id + ".colors");
                        if (c == null) throw new IllegalArgumentException(it.id + ".colors: null");
                        it.colors[i] = c;
                    }
                }
            }
            if (Boolean.TRUE.equals(m.get("weather"))) {
                if (it.kind != KIND_TILE) {
                    throw new IllegalArgumentException(it.id + ": only a tile can be a weather tile");
                }
                it.weather = true;
            }
            if (Boolean.TRUE.equals(m.get("thermostat"))) {
                if (it.kind != KIND_BUTTON || !it.onGrid()) {
                    throw new IllegalArgumentException(it.id + ": a thermostat must be a grid button");
                }
                it.thermostat = true;
                it.closeAfter = Thermostat.CLOSE_AFTER_S;
                if (m.containsKey("close_after")) {
                    it.closeAfter = intIn(m.get("close_after"), 3, 120, it.id + ".close_after");
                }
            }
            if (it.kind == KIND_BUTTON) {  /* tap and hold (Gesture.java) */
                it.hold = Boolean.TRUE.equals(m.get("hold"));
                it.holdConfirm = it.hold && Boolean.TRUE.equals(m.get("hold_confirm"));
                it.confirm = Boolean.TRUE.equals(m.get("confirm"));
                Object fo = m.get("flyout");
                if (fo != null && !"tap".equals(fo) && !"hold".equals(fo)) {
                    throw new IllegalArgumentException(it.id + ": unknown flyout " + fo);
                }
                it.flyoutOnHold = it.dimmer && "hold".equals(fo);
            }
            if (it.kind == KIND_PICKER) {
                Object opts = m.get("options");
                if (!(opts instanceof List) || ((List<Object>) opts).isEmpty()) {
                    throw new IllegalArgumentException(it.id + ": picker without options");
                }
                it.options = new ArrayList<String>();
                for (Object x : (List<Object>) opts) it.options.add(str(x, ""));
                if (it.options.size() > l.cols) {
                    throw new IllegalArgumentException(it.id + ": too many options");
                }
            }
            l.items.add(it);
            l.byId.put(it.id, it);
        }
        for (Item it : l.items) {
            if (it.kind != KIND_PICKER) continue;
            for (String o : it.options) {
                Item opt = l.byId.get(o);
                if (opt == null || opt.kind != KIND_BUTTON || opt.onGrid()) {
                    throw new IllegalArgumentException(it.id + ": bad option " + o);
                }
            }
        }
        l.json = Json.write(msg);
        return l;
    }

    /** The grid items, i.e. everything except picker options. */
    public List<Item> gridItems() {
        List<Item> out = new ArrayList<Item>();
        for (Item it : items) if (it.onGrid()) out.add(it);
        return out;
    }

    private static String str(Object o, String dflt) {
        return o instanceof String ? (String) o : dflt;
    }

    private static int intIn(Object o, int lo, int hi, String what) {
        if (!(o instanceof Long)) throw new IllegalArgumentException(what + " must be an integer");
        long v = (Long) o;
        if (v < lo || v > hi) throw new IllegalArgumentException(what + " out of range");
        return (int) v;
    }

    /** "#rrggbb" / "#aarrggbb" -> ARGB, null stays null. */
    static Integer color(Object o, String what) {
        if (o == null) return null;
        if (!(o instanceof String)) throw new IllegalArgumentException(what + ": bad colour");
        String s = (String) o;
        if (!s.startsWith("#") || (s.length() != 7 && s.length() != 9)) {
            throw new IllegalArgumentException(what + ": bad colour " + s);
        }
        try {
            long v = Long.parseLong(s.substring(1), 16);
            if (s.length() == 7) v |= 0xFF000000L;
            return (int) v;
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(what + ": bad colour " + s);
        }
    }

    /**
     * The original office screen: a layout's spec
     * in Dutch, frozen into the app so a fresh install looks right before the first deploy.
     * id/rev are empty on purpose (the hello then tells the bridge this is the fallback, and it
     * pushes the real layout). Regenerate from a layout file with:
     *   python -c "import sys; sys.path.insert(0,'bridge'); import layouts as L, json;
     *     print(json.dumps(L.spec(L.load_layout(L.DEFAULT_LAYOUTS_DIR/'<name>.toml'),'nl')))"
     */
    static final String BUILTIN_SPEC = "{\"lang\":\"nl\",\"title\":\"Bureau\",\"rows\":3,\"cols\":5,"
        + "\"key_color\":\"#1e1f22\",\"icon_color\":\"#c8ccd2\",\"items\":["
        + "{\"id\":\"temp\",\"kind\":\"tile\",\"row\":0,\"col\":0,\"label\":\"Temp\",\"icon\":\"thermometer\",\"icon_color\":\"#ff9e64\"},"
        + "{\"id\":\"humidity\",\"kind\":\"tile\",\"row\":0,\"col\":1,\"label\":\"Vocht\",\"icon\":\"humidity_percentage\",\"icon_color\":\"#6cb6ff\"},"
        + "{\"id\":\"pc_power\",\"kind\":\"tile\",\"row\":0,\"col\":2,\"label\":\"PC\",\"icon\":\"bolt\",\"icon_color\":\"#f5d061\"},"
        + "{\"id\":\"ac_status\",\"kind\":\"tile\",\"row\":0,\"col\":3,\"label\":\"Airco\",\"icon\":\"ac_unit\",\"icon_color\":\"#7fd4f5\"},"
        + "{\"id\":\"modus\",\"kind\":\"picker\",\"row\":1,\"col\":0,\"label\":\"Modus\",\"icon\":\"device_thermostat\",\"options\":[\"ac_mode_off\",\"ac_mode_heat\",\"ac_mode_cool\",\"ac_mode_auto\"]},"
        + "{\"id\":\"ac_temp_down\",\"kind\":\"button\",\"row\":1,\"col\":1,\"label\":\"-1°\",\"style\":\"step_down\",\"icon_color\":\"#6cb6ff\"},"
        + "{\"id\":\"ac_temp_up\",\"kind\":\"button\",\"row\":1,\"col\":2,\"label\":\"+1°\",\"style\":\"step_up\",\"icon_color\":\"#ff9e64\"},"
        + "{\"id\":\"light_boven\",\"kind\":\"button\",\"row\":2,\"col\":0,\"label\":\"Licht boven\",\"icon\":\"lightbulb\",\"active_color\":\"#3a2c10\",\"active_icon_color\":\"#ffc94a\"},"
        + "{\"id\":\"staanlamp\",\"kind\":\"button\",\"row\":2,\"col\":1,\"label\":\"Staanlamp\",\"icon\":\"floor_lamp\",\"active_color\":\"#3a2c10\",\"active_icon_color\":\"#ffc94a\"},"
        + "{\"id\":\"werkmodus\",\"kind\":\"button\",\"row\":2,\"col\":2,\"label\":\"Werkmodus\",\"icon\":\"work\",\"icon_color\":\"#e0b97a\"},"
        + "{\"id\":\"office_off\",\"kind\":\"button\",\"row\":2,\"col\":3,\"label\":\"Bureau uit\",\"icon\":\"light_off\"},"
        + "{\"id\":\"ac_mode_off\",\"kind\":\"button\",\"label\":\"Uit\",\"icon\":\"power_settings_new\",\"active_color\":\"#18314f\",\"active_icon_color\":\"#6cb6ff\"},"
        + "{\"id\":\"ac_mode_heat\",\"kind\":\"button\",\"label\":\"Heat\",\"icon\":\"heat\",\"active_color\":\"#5a2a12\",\"active_icon_color\":\"#ff9e64\"},"
        + "{\"id\":\"ac_mode_cool\",\"kind\":\"button\",\"label\":\"Cool\",\"icon\":\"ac_unit\",\"active_color\":\"#1f5fae\",\"active_icon_color\":\"#cfeaff\"},"
        + "{\"id\":\"ac_mode_auto\",\"kind\":\"button\",\"label\":\"Auto\",\"icon\":\"thermostat\",\"active_color\":\"#1b4a40\",\"active_icon_color\":\"#7fe0c8\"}"
        + "]}";

    public static DeckLayout builtin() {
        return parse("{\"type\":\"layout\",\"id\":\"\",\"rev\":\"\",\"spec\":" + BUILTIN_SPEC + "}",
            null);
    }
}
