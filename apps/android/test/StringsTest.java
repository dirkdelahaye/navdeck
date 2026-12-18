import com.navdeck.Strings;

/**
 * Host-side checks for the deck's EN/NL catalog: every key in both languages, lookups,
 * fallbacks and language-code normalisation. Run: sh apps/android/test/run_host_tests.sh
 */
public class StringsTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    public static void main(String[] args) {
        check(Strings.missing().isEmpty(), "keys missing in a language: " + Strings.missing());
        check(Strings.get("en", "light_none").equals("Not connected to the PC"), "en lookup");
        check(Strings.get("nl", "light_none").equals("Niet verbonden met de pc"), "nl lookup");
        check(Strings.get("en", "light_silent", 12L).equals("Connected, but silent for 12 s"),
              "argument substitution");
        check(Strings.get("nl", "voice_listening").equals("Luisteren…"), "nl voice banner");
        check(Strings.get("en", "voice_listening").equals("Listening…"), "en voice banner");
        check(Strings.get(null, "light_ok").equals(Strings.get("en", "light_ok")),
              "no language = English (the default, J14)");
        check(Strings.get("fr", "light_ok").equals(Strings.get("en", "light_ok")),
              "unsupported language = default");
        check("nl".equals(Strings.fallback("nl")), "J14: a Dutch device falls back to Dutch");
        check("en".equals(Strings.fallback("fr")), "J14: any other device language = English");
        check("en".equals(Strings.fallback(null)), "J14: no device language = English");
        for (String l : Strings.LANGS) {
            for (String k : new String[] { "light_ok", "light_silent", "light_ha_down", "light_ha_off",
                                           "light_waiting", "light_none" }) {
                check(!Strings.get(l, k).toLowerCase(java.util.Locale.US).contains("bridge"),
                      "J27: " + l + " " + k + " doesn't say bridge");
            }
        }
        check(Strings.get("en", "no_such_key").equals("no_such_key"), "unknown key = the key");
        check("nl".equals(Strings.normalize("NL")), "normalize NL");
        check("nl".equals(Strings.normalize("nl_BE")), "normalize nl_BE");
        check("en".equals(Strings.normalize(" en-GB ")), "normalize en-GB");
        check(Strings.normalize("fr") == null, "normalize fr = null");
        check(Strings.normalize(null) == null, "normalize null = null");
        for (String l : Strings.LANGS) {
            check(!Strings.get(l, "light_ok").equals("light_ok"), l + " has light_ok");
        }
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("StringsTest ok");
    }
}
