package com.navdeck;

import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/**
 * The deck app's own text in English and Dutch (plain Java, no Android imports, so the host
 * tests can check it). Layout labels are not here: the bridge resolves those per language
 * (docs/layouts.md "Translatable text"). Voice banners while the bridge is involved come from
 * the bridge's catalog (bridge/i18n.py); this has the deck's local ones.
 *
 * Which language: the bridge's "settings" message carries "language" (docs/protocol.md); the
 * app keeps it in SharedPreferences and redraws. Before one ever arrived it follows the
 * layout's "lang", then the device's own language (Dutch or English), then English (J14).
 *
 * Every key must be in both tables: test/StringsTest.java fails otherwise. At runtime a gap
 * falls back to English, then to the key itself.
 */
public final class Strings {
    private Strings() {}

    public static final String[] LANGS = { "en", "nl" };
    public static final String DEFAULT_LANG = "en";

    /* {0}, {1}... are replaced by get()'s arguments. */
    static final String[][] EN = {
        { "light_ok", "Connected · Home Assistant ok" },
        { "light_silent", "Connected, but silent for {0} s" },
        { "light_ha_down", "Connected · Home Assistant unreachable" },
        { "light_ha_off", "Connected · no live Home Assistant data" },
        { "light_waiting", "Connected · waiting for status" },
        { "light_none", "Not connected to the PC" },
        { "voice_listening", "Listening…" },
        { "voice_thinking", "Thinking…" },
        { "voice_speaking", "Speaking…" },
        { "voice_error", "Voice error" },
        { "battery_on", "On battery ({0}%) · check the USB cable" },
        { "battery_low", "Battery low ({0}%) · connect USB power" },
        { "dimmer_off", "Off" },
        { "waiting_pc", "Waiting for PC" },
    };

    static final String[][] NL = {
        { "light_ok", "Verbonden · Home Assistant ok" },
        { "light_silent", "Verbonden, maar al {0} s stil" },
        { "light_ha_down", "Verbonden · Home Assistant onbereikbaar" },
        { "light_ha_off", "Verbonden · geen live gegevens van Home Assistant" },
        { "light_waiting", "Verbonden · wacht op status" },
        { "light_none", "Niet verbonden met de pc" },
        { "voice_listening", "Luisteren…" },
        { "voice_thinking", "Even denken…" },
        { "voice_speaking", "Aan het praten…" },
        { "voice_error", "Spraakfout" },
        { "battery_on", "Op batterij ({0}%) · controleer de USB-kabel" },
        { "battery_low", "Batterij bijna leeg ({0}%) · sluit USB-stroom aan" },
        { "dimmer_off", "Uit" },
        { "waiting_pc", "Wacht op pc" },
    };

    private static final Map<String, Map<String, String>> TABLES =
        new HashMap<String, Map<String, String>>();
    static {
        TABLES.put("en", table(EN));
        TABLES.put("nl", table(NL));
    }

    private static Map<String, String> table(String[][] rows) {
        Map<String, String> m = new HashMap<String, String>();
        for (String[] r : rows) m.put(r[0], r[1]);
        return m;
    }

    /** "NL", "nl-BE", "nl_NL" -> "nl"; null or unsupported -> null. */
    public static String normalize(String lang) {
        if (lang == null) return null;
        String code = lang.trim().toLowerCase(java.util.Locale.US).replace('_', '-');
        int dash = code.indexOf('-');
        if (dash >= 0) code = code.substring(0, dash);
        return TABLES.containsKey(code) ? code : null;
    }

    /** J14: the language to use when neither the PC nor a layout set one: the device's own
     *  language when we have it (e.g. Locale.getDefault().getLanguage()), else English. */
    public static String fallback(String deviceLang) {
        String l = normalize(deviceLang);
        return l != null ? l : DEFAULT_LANG;
    }

    public static boolean has(String key) {
        return TABLES.get("en").containsKey(key);
    }

    public static String get(String lang, String key, Object... args) {
        String l = normalize(lang);
        Map<String, String> t = TABLES.get(l != null ? l : DEFAULT_LANG);
        String s = t.get(key);
        if (s == null) s = TABLES.get("en").get(key);
        if (s == null) s = key;
        for (int i = 0; i < args.length; i++) s = s.replace("{" + i + "}", String.valueOf(args[i]));
        return s;
    }

    /** Keys present in one language but not in another (empty = complete). */
    public static Set<String> missing() {
        Set<String> all = new TreeSet<String>();
        for (Map<String, String> t : TABLES.values()) all.addAll(t.keySet());
        Set<String> out = new TreeSet<String>();
        for (Map.Entry<String, Map<String, String>> e : TABLES.entrySet()) {
            for (String k : all) {
                if (!e.getValue().containsKey(k)) out.add(e.getKey() + ":" + k);
            }
        }
        return out;
    }
}
