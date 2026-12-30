#!/usr/bin/env bash
# Copies the globe page of Lizard Sat for Android to websat/static/globe/, so that both show exactly the same.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
android="${ANDROID_SAT:-$root/../Android-sat}"
src="$android/app/src/main/assets/globe"
dst="$root/websat/static/globe"

[ -f "$src/globe.js" ] || { echo "no globe page in $src" >&2; exit 1; }
[ -d "$src/lib" ] || "$android/tools/fetch_globe.sh"

mkdir -p "$dst"
for f in index.html globe.js globe.css README.md; do
    [ ! -f "$src/$f" ] || cp "$src/$f" "$dst/"
done
rm -rf "$dst/lib"
cp -r "$src/lib" "$dst/lib"
echo "globe copied to $dst ($(du -sh "$dst" | cut -f1))"
