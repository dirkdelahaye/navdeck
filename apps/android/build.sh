#!/bin/sh
# Build navdeck.apk from this repo's sources (run in WSL Debian; toolchain per README.md).
#
#   sh apps/android/build.sh            # -> $OUT/navdeck.apk
#
# Scratch output and the signing key stay outside the repo (project convention):
#   OUT       build dir      (default: deckapp-build next to this checkout, so Windows can
#             read it when the checkout is under /mnt/c)
#   KEYSTORE  signing key    (default ~/.config/navdeck/debug.keystore). Keep using the key
#             the decks' app was signed with: `pm install -r` refuses an APK signed with
#             another one. Store and key password: "android" (a debug key).
#   DEXTOOLS  r8.jar + android-4.0.1.2.jar (default ~/dextools)
#   KEYSTORE_PASS / KEY_PASS / KEY_ALIAS  store password, key password, key alias (default
#             "android", "android" and the keystore's only key: the debug key above). The
#             release workflow passes these from repository secrets (docs/install.md).
# Each can also be set in ~/.config/navdeck/build.env (sourced first; NAVDECK_BUILD_ENV names
# another file), which is how the Windows app's "Install deck app" build picks them up.
# Variables set in the environment win over that file.
#   BUILD_COMMIT  build stamp commit (default: git short SHA of the repo, "-dirty" if tracked
#             files differ from HEAD, else "unknown"). `bridge.py install-apk` passes it from
#             Windows git, because git in WSL can't read a worktree checked out by Windows git.
#
# The stamp lands in the APK as assets/build.txt ("commit=...", "time=<UTC ISO>" and
# "version=<the repo's VERSION>" lines), and VERSION is also the APK's versionName. versionCode stays
# the manifest's 1 on purpose: `pm install -r` refuses a lower versionCode, and a deck must be
# able to take an older build (another checkout, a rollback). The
# deck reports it in its hello ("build", docs/protocol.md), the tray app shows it.
#
# Icons (deck/icons/*.png) and the font (deck/fonts/Roboto-Medium.ttf) are packaged as APK
# *assets* (aapt -A), read at runtime with AssetManager -- no res/ tree or R.java needed.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
_OUT=${OUT:-} _KEYSTORE=${KEYSTORE:-} _DEXTOOLS=${DEXTOOLS:-}
BUILD_ENV=${NAVDECK_BUILD_ENV:-$HOME/.config/navdeck/build.env}
# shellcheck disable=SC1090
[ -f "$BUILD_ENV" ] && . "$BUILD_ENV"
OUT=${_OUT:-${OUT:-$(dirname "$REPO")/deckapp-build}}
KEYSTORE=${_KEYSTORE:-${KEYSTORE:-$HOME/.config/navdeck/debug.keystore}}
DEXTOOLS=${_DEXTOOLS:-${DEXTOOLS:-$HOME/dextools}}
KEYSTORE_PASS=${KEYSTORE_PASS:-android}
KEY_PASS=${KEY_PASS:-$KEYSTORE_PASS}
LIB="$DEXTOOLS/android-4.0.1.2.jar"

if [ ! -f "$KEYSTORE" ]; then
    echo "no signing key at $KEYSTORE. Set KEYSTORE (or put KEYSTORE=... in $BUILD_ENV)," >&2
    echo "or make a debug key (a new key can't upgrade an app signed with another one):" >&2
    echo "  mkdir -p \"$(dirname "$KEYSTORE")\" && keytool -genkeypair -keystore \"$KEYSTORE\" \\" >&2
    echo "    -storepass android -keypass android -alias androiddebugkey -keyalg RSA \\" >&2
    echo "    -keysize 2048 -validity 10000 -dname 'CN=Android Debug,O=Android,C=US'" >&2
    exit 2
fi

rm -rf "$OUT/obj" "$OUT/apk" "$OUT/assets"
mkdir -p "$OUT/obj" "$OUT/apk" "$OUT/assets/icons" "$OUT/assets/fonts"

if [ -z "${BUILD_COMMIT:-}" ]; then
    if BUILD_COMMIT=$(git -C "$REPO" rev-parse --short=10 HEAD 2>/dev/null); then
        if [ -n "$(git -C "$REPO" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
            BUILD_COMMIT="$BUILD_COMMIT-dirty"
        fi
    else
        BUILD_COMMIT=unknown
    fi
fi
BUILD_VERSION=$(tr -d " \r\n" < "$REPO/VERSION" 2>/dev/null || true)
{
    echo "commit=$BUILD_COMMIT"
    echo "time=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    if [ -n "$BUILD_VERSION" ]; then echo "version=$BUILD_VERSION"; fi
} > "$OUT/assets/build.txt"
echo "build stamp: $(paste -sd' ' "$OUT/assets/build.txt")" >&2

cp "$REPO"/deck/icons/*.png "$OUT/assets/icons/"
cp "$REPO/deck/fonts/Roboto-Medium.ttf" "$OUT/assets/fonts/"

javac -source 8 -target 8 -nowarn -classpath "$LIB" -d "$OUT/obj" "$HERE"/src/com/navdeck/*.java
(cd "$OUT/obj" && jar cf ../classes-input.jar .)
java -cp "$DEXTOOLS/r8.jar" com.android.tools.r8.D8 --min-api 10 --lib "$LIB" \
    --output "$OUT/apk" "$OUT/classes-input.jar"
# -0 ttf: store the font uncompressed (old AssetManager can't open big compressed assets).
aapt package -f -0 ttf ${BUILD_VERSION:+--version-name "$BUILD_VERSION" --replace-version} -M "$HERE/AndroidManifest.xml" -I "$LIB" -A "$OUT/assets" \
    -F "$OUT/navdeck-unsigned.apk" "$OUT/apk"
# passwords go through the environment (env:NAME), so they never show in a process list or log
export KEYSTORE_PASS KEY_PASS
apksigner sign --ks "$KEYSTORE" --ks-pass env:KEYSTORE_PASS --key-pass env:KEY_PASS \
    ${KEY_ALIAS:+--ks-key-alias "$KEY_ALIAS"} \
    --min-sdk-version 10 --v1-signing-enabled true --v2-signing-enabled false \
    --v3-signing-enabled false --out "$OUT/navdeck.apk" "$OUT/navdeck-unsigned.apk"
echo "$OUT/navdeck.apk"
