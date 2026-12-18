package com.navdeck;

/**
 * Host-side checks for the build stamp (assets/build.txt) the deck reports in its hello.
 * Run: sh apps/android/test/run_host_tests.sh
 */
public class BuildInfoTest {
    static int failures = 0;

    static void check(boolean ok, String what) {
        if (!ok) {
            failures++;
            System.out.println("FAIL " + what);
        }
    }

    public static void main(String[] args) {
        BuildInfo b = BuildInfo.parse("commit=1a2b3c4d5e\ntime=2026-12-01T10:00:00Z\nversion=1.2.0\n");
        check(b.commit.equals("1a2b3c4d5e"), "commit");
        check(b.time.equals("2026-12-01T10:00:00Z"), "time");
        check(b.version.equals("1.2.0"), "version");
        BuildInfo old = BuildInfo.parse("commit=abc\ntime=2026-11-30T12:00:00Z\n");
        check(old.version.equals(""), "a stamp without version: empty");
        BuildInfo none = BuildInfo.parse(null);
        check(none.commit.equals(BuildInfo.UNKNOWN) && none.version.equals(""), "no stamp: unknown");
        check(BuildInfo.parse("junk\nversion = 2.0.0\n").version.equals("2.0.0"), "spaces trimmed");
        if (failures > 0) {
            System.out.println(failures + " failure(s)");
            System.exit(1);
        }
        System.out.println("BuildInfoTest ok");
    }
}
