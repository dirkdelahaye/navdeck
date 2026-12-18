#!/bin/sh
# Release notes for a GitHub Release (.github/workflows/release.yml), in Markdown on stdout:
# a download line, the Windows SmartScreen note, the commits since the previous v* tag, and the
# checksums.
#
#   sh .github/scripts/release-notes.sh <ref> <version> <repo url> [SHA256SUMS.txt]
#
# <ref> is the release commit (HEAD in CI). The previous release is the newest v* tag that is
# an ancestor of <ref>^, so re-running on the tagged commit doesn't count the tag itself.
set -eu
REF=$1 VERSION=$2 REPO_URL=$3 SUMS=${4:-}
MAX=200

prev=$(git describe --tags --abbrev=0 --match 'v[0-9]*' "$REF^" 2>/dev/null || true)
if [ -n "$prev" ]; then
    range="$prev..$REF"
else
    range="$REF"
fi

echo "## NavDeck $VERSION"
echo
echo "**Download:** \`NavDeck-Setup-$VERSION.exe\` below (Windows 10/11, 64-bit; installs for your"
echo "user only, no admin). \`navdeck.apk\` is the deck app; NavDeck installs it on your decks for you."
echo
echo "> **Windows may warn.** The installer isn't code-signed yet, so SmartScreen can show"
echo "> \"Windows protected your PC\". Click **More info**, then **Run anyway**. Check the file"
echo "> against \`SHA256SUMS.txt\` first if you like: \`Get-FileHash NavDeck-Setup-$VERSION.exe\`."
echo
if [ -n "$prev" ]; then
    echo "### Changes since $prev"
else
    echo "### Changes"
fi
echo
n=$(git rev-list --no-merges --count "$range")
git log --no-merges --format='- %s (%h)' -n "$MAX" "$range"
if [ "$n" -gt "$MAX" ]; then
    echo "- … and $((n - MAX)) more: $REPO_URL/commits/v$VERSION"
fi
if [ -n "$prev" ]; then
    echo
    echo "Full diff: $REPO_URL/compare/$prev...v$VERSION"
fi
if [ -n "$SUMS" ] && [ -f "$SUMS" ]; then
    echo
    echo "### SHA-256"
    echo
    echo '```'
    cat "$SUMS"
    echo '```'
fi
