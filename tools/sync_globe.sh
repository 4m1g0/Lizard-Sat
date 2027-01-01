#!/usr/bin/env bash
# Copies the globe page of Lizard Sat for Android to websat/static/globe/, so that both show exactly the same.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
android="${ANDROID_SAT:-$root/../Lizard-Sat-Android}"
src="$android/app/src/main/assets/globe"
dst="$root/websat/static/globe"

[ -f "$src/globe.js" ] || { echo "no globe page in $src" >&2; exit 1; }
[ -d "$src/lib" ] || "$android/tools/fetch_globe.sh"

mkdir -p "$dst"
for f in index.html globe.js globe.css README.md; do
    [ ! -f "$src/$f" ] || cp "$src/$f" "$dst/"
done
# In the browser it is a page with its own title and icon; in the Android app it has neither.
sed -i -e 's|<title>Globe</title>|<title>Globe · Lizard Sat</title>|' \
    -e 's|<link rel="icon" href="data:,">|<link rel="icon" type="image/svg+xml" href="../favicon.svg">|' "$dst/index.html"
rm -rf "$dst/lib"
cp -r "$src/lib" "$dst/lib"
echo "globe copied to $dst ($(du -sh "$dst" | cut -f1))"
