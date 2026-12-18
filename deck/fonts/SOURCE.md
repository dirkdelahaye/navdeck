# Fonts

`Roboto-Medium.ttf` is **Roboto** (Medium weight) by Christian Robertson / Google, licensed
under the **Apache License 2.0** (`LICENSE`). It was taken unmodified from Debian's
`fonts-roboto-unhinted` package (2:0~20170802-4,
`/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Medium.ttf`), whose
`copyright` file states Apache-2.0. Upstream: https://github.com/googlefonts/roboto

The deck app ships it as an APK asset (`apps/android/build.sh`) and draws all key text with it;
the PC-side renderer (`bridge/deckrender.py`) uses the same file, so the mirror matches the deck.
If the asset is missing, the app falls back to Android's default bold font.
