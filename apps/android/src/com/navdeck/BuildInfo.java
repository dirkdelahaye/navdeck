package com.navdeck;

/**
 * Which build this APK is: the git commit, build time and NavDeck version that build.sh stamps
 * into the {@code build.txt} asset ("commit=&lt;short sha&gt;[-dirty]", "time=&lt;ISO UTC&gt;"
 * and "version=1.2.0" lines; version since 2026-12-01, "" in older stamps).
 * The deck reports it in its hello ({@code "build":{"commit":…,"time":…,"version":…}}, docs/protocol.md),
 * so the bridge and the tray app can tell which APK the deck runs. Plain Java, no Android
 * imports (host-testable); a missing or unreadable stamp is "unknown".
 */
final class BuildInfo {
    static final String UNKNOWN = "unknown";

    final String commit;
    final String time;
    final String version;

    BuildInfo(String commit, String time) {
        this(commit, time, null);
    }

    BuildInfo(String commit, String time, String version) {
        this.commit = commit == null || commit.length() == 0 ? UNKNOWN : commit;
        this.time = time == null ? "" : time;
        this.version = version == null ? "" : version;
    }

    /** Parses build.txt; unknown keys and malformed lines are ignored. */
    static BuildInfo parse(String text) {
        String commit = null, time = null, version = null;
        if (text != null) {
            for (String line : text.split("\n")) {
                int eq = line.indexOf('=');
                if (eq <= 0) continue;
                String k = line.substring(0, eq).trim(), v = line.substring(eq + 1).trim();
                if (k.equals("commit")) commit = v;
                else if (k.equals("time")) time = v;
                else if (k.equals("version")) version = v;
            }
        }
        return new BuildInfo(commit, time, version);
    }

    @Override
    public String toString() {
        return time.length() == 0 ? commit : commit + " " + time;
    }
}
