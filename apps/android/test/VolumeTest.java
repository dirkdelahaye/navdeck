import com.navdeck.Volume;

/**
 * Host-side checks for the deck's volume: the loudness mapping and stored/received values.
 * The fly-out fader is FaderTest's.
 * Run: sh apps/android/test/run_host_tests.sh
 */
public class VolumeTest {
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
        parsing();
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("VolumeTest ok");
    }

    static void mapping() {
        check(Volume.DEFAULT == 60, "default is 60 %");
        near(Volume.gain(100), 1.0, 1e-6, "100 % = as loud as before (player volume 1.0)");
        near(Volume.gain(0), 0.0, 1e-6, "0 % = silent");
        near(Volume.db(60), -7.37, 0.01, "60 % loudness = -7.4 dB");
        near(Volume.gain(60), 0.428, 0.002, "60 % = amplitude 0.43");
        near(Volume.db(50), -10.0, 1e-6, "half as loud = -10 dB");
        float prev = -1;
        boolean rising = true;
        for (int p = 0; p <= 100; p++) {
            float g = Volume.gain(p);
            if (g <= prev || g < 0 || g > 1) rising = false;
            prev = g;
        }
        check(rising, "gain rises strictly from 0 to 1");
        near(Volume.gain(150), 1.0, 1e-6, "above 100 clamps");
        near(Volume.gain(-5), 0.0, 1e-6, "below 0 clamps");
    }

    static void parsing() {
        check(Volume.parse(Long.valueOf(45)) == 45, "number");
        check(Volume.parse(" 30 ") == 30, "string");
        check(Volume.parse(Double.valueOf(250)) == 100, "too high clamps");
        check(Volume.parse(Long.valueOf(-3)) == 0, "negative clamps");
        check(Volume.parse("loud") == Volume.DEFAULT, "garbage = default");
        check(Volume.parse(null) == Volume.DEFAULT, "missing = default");
        check(Volume.reportJson(60).equals("{\"type\":\"volume\",\"level\":60}"), "report line");
        check(Volume.reportJson(140).equals("{\"type\":\"volume\",\"level\":100}"), "report clamps");
    }
}
