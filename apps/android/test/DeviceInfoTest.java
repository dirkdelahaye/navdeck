package com.navdeck;

/* Host test for DeviceInfo: which devices get phone window flags, and caps.device. */
public class DeviceInfoTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) { failures++; System.out.println("FAIL: " + what); }
    }

    public static void main(String[] args) {
        DeviceInfo tomtom = new DeviceInfo("TomTom", "GO 5000", 15, true);
        check(tomtom.tomtomPnd && !tomtom.phoneWindow(), "the GO 5000 keeps its window flags");
        check(!new DeviceInfo("unknown", "x", 15, true).phoneWindow(), "navapp alone = a PND");
        check(!new DeviceInfo("TOMTOM ", "x", 15, false).phoneWindow(), "manufacturer alone = a PND");
        check(!new DeviceInfo("unknown", "Start 52", 15, false, true).phoneWindow(),
              "the NAV4 boot animation alone = a PND");
        check(new DeviceInfo("HTC", "HTC Vision", 10, false, false).phoneWindow(),
              "no NAV4 trait = a phone");
        check(new DeviceInfo("HTC", "HTC Vision", 10, false).phoneWindow(),
              "no tt_boot_anim on the host: the 4-argument form is a phone");

        DeviceInfo desire = new DeviceInfo("HTC", "HTC Vision", 10, false);
        check(desire.phoneWindow(), "the Desire Z (API 10) gets phone flags, as before");
        DeviceInfo newer = new DeviceInfo("samsung", "GT-I9100", 16, false);
        check(newer.phoneWindow(), "a newer phone gets phone flags too (was: API < 14 only)");

        DeviceInfo nulls = new DeviceInfo(null, null, 9, false);
        check(nulls.manufacturer.equals("") && nulls.model.equals(""), "null Build fields");

        java.util.Map<String, Object> c = desire.caps();
        check("HTC".equals(c.get("manufacturer")) && "HTC Vision".equals(c.get("model")),
              "caps names the device");
        check(Long.valueOf(10).equals(c.get("sdk")) && Boolean.FALSE.equals(c.get("pnd")),
              "caps sdk and pnd");
        String json = Json.write(c);
        check(json.contains("\"sdk\":10") && json.contains("\"pnd\":false"), "caps as JSON: " + json);

        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("DeviceInfoTest OK");
    }
}
