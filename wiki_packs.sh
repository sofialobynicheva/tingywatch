#!/bin/sh
# Download the offline packs (ZIM files) into ~/wiki, resumable, and verify each one.
#
# Each file downloads as NAME.zim.part (wget -c resumes it after a dropout or reboot) and only
# becomes NAME.zim once its SHA-256 matches the .sha256 file Kiwix publishes next to it,
# so the app never opens a half-downloaded or corrupt pack. Run it on wall power:
#   nohup sh ~/tingywatch/wiki_packs.sh > ~/wiki/packs.log 2>&1 &
# Progress: tail -f ~/wiki/packs.log
set -u
DIR=~/wiki
BASE=https://download.kiwix.org/zim
PACKS="
ifixit/ifixit_en_all_2026-12.zim
other/mdwiki_en_all_maxi_2025-11.zim
wikipedia/wikipedia_en_mathematics_nopic_2026-09.zim
wikipedia/wikipedia_en_physics_nopic_2026-10.zim
wikipedia/wikipedia_en_chemistry_nopic_2026-10.zim
wikipedia/wikipedia_en_top_nopic_2026-09.zim
wikipedia/wikipedia_en_all_mini_2026-09.zim
"
MIN_FREE_GB=5

mkdir -p "$DIR"
cd "$DIR" || exit 1
for p in $PACKS; do
  f=$(basename "$p")
  if [ -f "$f" ]; then echo "have $f"; continue; fi
  free=$(df -BG --output=avail . | tail -1 | tr -dc 0-9)
  if [ "$free" -lt $((MIN_FREE_GB + 5)) ]; then echo "STOP: only ${free} GB free"; exit 1; fi
  echo "$(date +%H:%M) get $f"
  wget -q --show-progress --progress=dot:giga -c -O "$f.part" "$BASE/$p" || { echo "FAIL download $f"; continue; }
  wget -q -O "$f.sha256" "$BASE/$p.sha256" || { echo "FAIL no checksum for $f"; continue; }
  want=$(cut -d' ' -f1 "$f.sha256")
  got=$(sha256sum "$f.part" | cut -d' ' -f1)
  if [ "$want" = "$got" ]; then
    mv "$f.part" "$f" && echo "$(date +%H:%M) ok $f"
  else
    mv "$f.part" "$f.bad" && echo "FAIL checksum $f (kept as $f.bad)"
  fi
done
echo "$(date +%H:%M) done"; ls -la "$DIR"; df -h / | tail -1
