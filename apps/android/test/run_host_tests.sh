#!/bin/sh
# Host-side tests for the Android deck's plain-Java parts (Json, DeckLayout, Strings, Backlight, Power, Volume, Fader, Dimmer, Thermostat, Gesture, DeviceInfo, CameraOverlay, BuildInfo): no device, no SDK.
#
#   sh apps/android/test/run_host_tests.sh      # WSL Debian, needs a JDK (javac + java)
#
# Optionally also compiles the whole app against the Android API jars (API 15, and the API 10
# audit), if DEXTOOLS has them
# (same default as build.sh), to catch compile errors without building an APK.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
SRC="$HERE/../src/com/navdeck"
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT

javac -source 8 -target 8 -nowarn -encoding UTF-8 -d "$OUT" "$SRC/Json.java" "$SRC/DeckLayout.java" \
    "$SRC/Strings.java" "$SRC/Backlight.java" "$SRC/Power.java" "$SRC/Volume.java" \
    "$SRC/Fader.java" "$SRC/Dimmer.java" "$SRC/Thermostat.java" "$SRC/Gesture.java" \
    "$SRC/DeviceInfo.java" "$SRC/CameraOverlay.java" "$SRC/BuildInfo.java" \
    "$HERE/DeviceInfoTest.java" "$HERE/BuildInfoTest.java" \
    "$HERE/LayoutTest.java" "$HERE/StringsTest.java" "$HERE/BacklightTest.java" \
    "$HERE/VolumeTest.java" "$HERE/DimmerTest.java" "$HERE/FaderTest.java" \
    "$HERE/ThermostatTest.java" "$HERE/GestureTest.java" "$HERE/CameraTest.java"
java -cp "$OUT" LayoutTest
java -cp "$OUT" StringsTest
java -cp "$OUT" BacklightTest
java -cp "$OUT" VolumeTest
java -cp "$OUT" DimmerTest
java -cp "$OUT" FaderTest
java -cp "$OUT" ThermostatTest
java -cp "$OUT" GestureTest
java -cp "$OUT" com.navdeck.DeviceInfoTest
java -cp "$OUT" com.navdeck.CameraTest
java -cp "$OUT" com.navdeck.BuildInfoTest

LIB="${DEXTOOLS:-$HOME/dextools}/android-4.0.1.2.jar"
if [ -f "$LIB" ]; then
    mkdir -p "$OUT/app"
    javac -source 8 -target 8 -nowarn -encoding UTF-8 -classpath "$LIB" -d "$OUT/app" "$SRC"/*.java
    echo "app compiles against $(basename "$LIB")"
fi

# API 10 audit (minSdk 10, the HTC Desire Z): compiled against the Android 2.3.3 jar, the only
# errors allowed are in Compat.java, where every newer call sits behind an SDK_INT check.
# Get the jar once: curl -sL -o ~/dextools/android-2.3.3.jar \
#   https://repo1.maven.org/maven2/com/google/android/android/2.3.3/android-2.3.3.jar
LIB10="${DEXTOOLS:-$HOME/dextools}/android-2.3.3.jar"
if [ -f "$LIB10" ]; then
    mkdir -p "$OUT/app10"
    bad=$(javac -source 8 -target 8 -nowarn -encoding UTF-8 -Xmaxerrs 1000 -classpath "$LIB10" \
        -d "$OUT/app10" "$SRC"/*.java 2>&1 | grep 'error:' | grep -v '/Compat\.java:' || true)
    if [ -n "$bad" ]; then
        echo "API newer than 10 used outside Compat.java:" >&2
        echo "$bad" >&2
        exit 1
    fi
    echo "API 10 audit: newer APIs only in Compat.java"
fi
