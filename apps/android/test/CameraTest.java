package com.navdeck;

/**
 * Host-side checks for the camera overlay's rules (CameraOverlay.java): the message, the
 * stream header, frame lengths, when the deck closes it by itself, and its reports.
 * Run: sh apps/android/test/run_host_tests.sh
 */
public class CameraTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    public static void main(String[] args) {
        message();
        header();
        lengths();
        timing();
        reports();
        window();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("CameraTest ok");
    }

    static void message() {
        CameraOverlay o = CameraOverlay.parse("{\"type\":\"camera_overlay\",\"id\":\"garage\","
            + "\"label\":\"Garage\",\"duration\":15,\"sound\":\"\",\"port\":7071,\"w\":480,"
            + "\"h\":272}", 1000);
        check("garage".equals(o.id), "id");
        check("Garage".equals(o.label), "label");
        check(o.durationMs == 15000, "duration in ms");
        check("".equals(o.sound), "sound \"\" = the deck's chime");
        CameraOverlay d = CameraOverlay.parse("{\"type\":\"camera_overlay\",\"id\":\"x\"}", 0);
        check("x".equals(d.label) && d.durationMs == 15000, "defaults: label = id, 15 s");
        check(CameraOverlay.parse("{\"id\":\"x\",\"duration\":99999}", 0).durationMs == 600000,
            "duration capped at 10 min");
        boolean threw = false;
        try {
            CameraOverlay.parse("{\"type\":\"camera_overlay\"}", 0);
        } catch (IllegalArgumentException e) {
            threw = true;
        }
        check(threw, "no id: refused");
    }

    static void header() {
        Object[] h = CameraOverlay.parseHeader("TDCAM1 {\"id\":\"garage\",\"w\":800,\"h\":480}");
        check(h != null && "garage".equals(h[0]) && (Integer) h[1] == 800 && (Integer) h[2] == 480,
            "header parsed");
        check(CameraOverlay.parseHeader("GET / HTTP/1.0") == null, "not our stream");
        check(CameraOverlay.parseHeader("TDCAM1 {\"id\":\"g\",\"w\":5,\"h\":480}") == null,
            "silly size refused");
        check(CameraOverlay.parseHeader("TDCAM1 {bad") == null, "bad json refused");
        check(CameraOverlay.parseHeader(null) == null, "no header line");
    }

    static void lengths() {
        check(CameraOverlay.frameLength(0, 0, 0, 0) == 0, "0 = end of stream");
        check(CameraOverlay.frameLength(0, 0, 0x27, 0x10) == 10000, "big-endian length");
        check(CameraOverlay.frameLength(0, 0x08, 0, 1) == -1, "over 512 KB refused");
        check(CameraOverlay.frameLength(0xff, 0xff, 0xff, 0xff) == -1, "negative refused");
    }

    static void timing() {
        CameraOverlay o = new CameraOverlay("g", "G", "", 15000, 0);
        check(o.closeReason(14000) == null, "waiting for the first frame");
        check("no_picture".equals(o.closeReason(CameraOverlay.FIRST_WAIT_MS + 1)),
            "no picture for 15 s: close");
        check(o.frame(3000), "first frame reported");
        check(!o.frame(3100), "second frame isn't 'first'");
        check(o.closeReason(3100 + CameraOverlay.STALL_MS - 1) == null, "still fresh");
        check("stalled".equals(o.closeReason(3100 + CameraOverlay.STALL_MS + 1)), "stall: close");
        for (long t = 3200; t <= 60000; t += 100) o.frame(t);
        check(o.closeReason(28000) == null, "the bridge closes it, not the deck, at 15 s");
        check("timeout".equals(o.closeReason(3000 + 15000 + CameraOverlay.GRACE_MS + 1)),
            "far past its time with no camera_close: close");
        CameraOverlay e = new CameraOverlay("g", "G", "", 15000, 0);
        e.frame(2000);
        long before = e.deadline;
        e.extend(new CameraOverlay("g", "G2", "", 15000, 10000), 10000);
        check(e.deadline > before && "G2".equals(e.label), "a retrigger extends it");
    }

    static void window() {
        int[] c = CameraOverlay.chrome(272);
        check(c[0] == 33 && c[1] == 4, "chrome at 272 px (= bridge camera.chrome)");
        c = CameraOverlay.chrome(480);
        check(c[0] == 58 && c[1] == 7, "chrome at 480 px");
        /* the garage band on the GO 5000, as the bridge sizes it: 352x206 */
        int[] g = CameraOverlay.layout(480, 272, 352, 206);
        check(g[6] - g[4] == 352 && g[7] - g[5] == 206, "video drawn 1:1");
        check(g[0] >= 0 && g[1] >= 0 && g[2] <= 480 && g[3] <= 272, "window on screen");
        check(g[0] + g[2] == 480 || g[0] + g[2] == 479, "centred across");
        check(g[5] - g[1] == 33, "title bar above the video");
        check(g[10] == g[2] - 4 && g[11] - g[9] == 29 && g[10] - g[8] == 29,
            "the X: a 29 px square in the bar's right corner");
        check(g[8] > g[4] + 100, "the X leaves room for the label");
        /* an older bridge sends the whole screen: scaled down to fit, shape kept */
        g = CameraOverlay.layout(480, 272, 480, 272);
        check(g[2] - g[0] <= 480 && g[3] - g[1] <= 272, "full-screen video fitted in a window");
        float a = (g[6] - g[4]) / (float) (g[7] - g[5]);
        check(Math.abs(a - 480 / 272f) < 0.02, "shape kept: " + a);
        g = CameraOverlay.layout(800, 480, 622, 366);
        check(g[6] - g[4] == 622 && g[3] <= 480, "Desire Z window");
        CameraOverlay o = CameraOverlay.parse("{\"id\":\"g\",\"w\":352,\"h\":206}", 0);
        check(o.w == 352 && o.h == 206, "w/h from camera_overlay");
    }

    static void reports() {
        CameraOverlay o = new CameraOverlay("garage", "G", "", 15000, 1000);
        o.frame(4500);
        check(o.shownJson(4500).equals("{\"type\":\"camera\",\"id\":\"garage\",\"state\":\"shown\","
            + "\"first_frame_ms\":3500}"), "shown report: " + o.shownJson(4500));
        for (int i = 1; i <= 100; i++) o.frame(4500 + i * 100);
        String c = o.closedJson("tap", 14500);
        check(c.startsWith("{\"type\":\"camera\",\"id\":\"garage\",\"state\":\"closed\","
            + "\"reason\":\"tap\",\"frames\":101,"), "closed report: " + c);
        check(c.contains("\"fps\":10.0"), "fps in the closed report: " + c);
    }
}
