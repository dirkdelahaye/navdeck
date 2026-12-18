import com.navdeck.Backlight;
import com.navdeck.Fader;

/**
 * Host-side checks for the fly-out fader (volume, brightness, the dimmer key): value mapping,
 * the floor, hit-testing, drag/release. GO 5000 numbers: the fly-out over the 3x5 grid's last
 * column, x 368..440, y 8..260.
 * Run: sh apps/android/test/run_host_tests.sh
 */
public class FaderTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    static void near(double got, double want, double tol, String what) {
        check(Math.abs(got - want) <= tol, what + ": got " + got + ", want " + want);
    }

    public static void main(String[] args) {
        mapping();
        floor();
        hits();
        dragging();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("FaderTest ok");
    }

    static Fader volume(float v) {
        return new Fader("volume", "volume_up", 0xFF6CB6FF, v, 0f).at(368, 8, 440, 260);
    }

    static void mapping() {
        Fader f = volume(0.6f);
        near(f.trackTop(), 8 + Fader.LABEL_H, 1e-4, "track starts under the value text");
        near(f.trackBottom(), 260 - Fader.ICON_H, 1e-4, "track ends above the icon");
        near(f.trackLeft(), 404 - Fader.TRACK_W / 2, 1e-4, "track centred");
        check(f.percent() == 60, "percent");
        near(f.valueAt(f.trackTop()), 1.0, 1e-4, "top = 1");
        near(f.valueAt(f.trackBottom()), 0.0, 1e-4, "bottom = 0");
        near(f.valueAt(f.top - 50), 1.0, 1e-4, "above clamps");
        near(f.valueAt(f.bottom + 50), 0.0, 1e-4, "below clamps");
        for (int p = 0; p <= 100; p += 10) {
            f.value = p / 100f;
            near(f.valueAt(f.fillTop()), p / 100.0, 1e-4, "valueAt(fillTop) " + p);
        }
        near(Fader.fromPercent(45), 0.45, 1e-6, "fromPercent");
        near(volume(1.7f).value, 1.0, 1e-6, "construct clamps high");
        near(volume(-1f).value, 0.0, 1e-6, "construct clamps low");

        /* a 1920x1200 tablet: scale 4, the same panel four times bigger (deckrender agrees) */
        Fader t = new Fader("volume", "volume_up", 0xFF6CB6FF, 0.5f, 0f)
            .at(1472, 32, 1760, 1040);
        t.scale = 4f;
        near(t.trackLeft(), 1556, 1e-3, "scaled track left");
        near(t.trackRight(), 1676, 1e-3, "scaled track right");
        near(t.trackTop(), 136, 1e-3, "scaled track top");
        near(t.trackBottom(), 920, 1e-3, "scaled track bottom");
        check(t.contains(1472 - 40, 500) && !t.contains(1472 - 41, 500), "scaled hit margin");
        near(volume(0.5f).hitMargin(), Fader.HIT, 1e-6, "scale 1: the design margin");
    }

    static void floor() {
        float min = Backlight.MIN_BRIGHT / 100f;
        check(min > 0f, "brightness floor above 0 (0 sleeps the device)");
        Fader b = new Fader("brightness", "light_mode", 0xFFFFC94D, 0.05f, min).at(368, 8, 440, 260);
        near(b.value, min, 1e-6, "starts at the floor");
        b.drag(b.bottom + 40);
        near(b.value, min, 1e-6, "can't drag below the floor");
        check(b.percent() >= Backlight.MIN_BRIGHT, "percent never under MIN_BRIGHT");
    }

    static void hits() {
        Fader f = volume(0.5f);
        check(f.contains(404, 130), "inside");
        check(f.contains(362, 4), "touch margin");
        check(!f.contains(300, 130), "a key to the left");
        check(!f.contains(470, 130), "the strip to the right");
    }

    static void dragging() {
        Fader f = volume(0.5f);
        check(!f.dragging, "idle");
        check(f.drag(f.trackTop()), "drag changes");
        check(f.dragging, "dragging");
        near(f.value, 1.0, 1e-6, "dragged to the top");
        check(!f.drag(f.trackTop()), "same spot: no change");
        f.release();
        check(!f.dragging, "released");
    }
}
