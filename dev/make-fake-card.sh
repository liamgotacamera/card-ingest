#!/bin/bash
# Build a folder that looks like a Sony SD card, for testing without hardware.
#
#   dev/make-fake-card.sh /tmp/fake-card                 tiny generated files
#   dev/make-fake-card.sh /tmp/fake-card /srv/media-test  real files from a folder
#
# Then run the app with CARD_DIR=/tmp/fake-card CARD_REQUIRE_MOUNT=0.
set -euo pipefail
CARD="${1:?usage: make-fake-card.sh CARD_FOLDER [SOURCE_FOLDER]}"
SRC="${2:-}"
command -v exiftool >/dev/null || { echo "exiftool is needed: sudo apt install libimage-exiftool-perl" >&2; exit 1; }

DCIM="$CARD/DCIM/100MSDCF"
CLIP="$CARD/PRIVATE/M4ROOT/CLIP"
mkdir -p "$DCIM" "$CLIP"

if [ -n "$SRC" ]; then
  # Copy real files into card-like folders (photos to DCIM, Sony clips to CLIP).
  find "$SRC" -type f \( -iname '*.arw' -o -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.heic' -o -iname '*.dng' \) -exec cp -p {} "$DCIM/" \;
  find "$SRC" -type f \( -iname '*.mp4' -o -iname '*.mov' -o -iname '*m01.xml' \) -exec cp -p {} "$CLIP/" \;
  echo "Fake card ready at $CARD (copied from $SRC)"
  exit 0
fi

# Generated: two days of RAW+JPG pairs from two cameras, with clashing file
# names (both cameras use DSC0xxxx), plus one Sony clip with its XML sidecar.
TINY="/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hnPk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCSiiitjE//2Q=="
n=0
for spec in "2026:12:19 10:15:0X|ILCE-7M3|1000" "2026:12:20 14:32:0X|ILCE-7M3|1003" "2026:12:20 14:40:0X|ILCE-7RM2|1000"; do
  IFS="|" read -r when model base <<< "$spec"
  for i in 1 2 3; do
    num=$(printf "DSC0%04d" "$((base + i))")   # the A7RII reuses the A7III's numbers on purpose
    tmpdir="$CARD/.tmp-$model"; mkdir -p "$tmpdir"
    echo "$TINY" | base64 -d > "$tmpdir/$num.JPG"
    exiftool -q -overwrite_original "-DateTimeOriginal=${when/X/$i}" "-Model=$model" "-Make=Sony" "$tmpdir/$num.JPG"
    cp "$tmpdir/$num.JPG" "$tmpdir/$num.ARW"   # stand-in RAW, same metadata
    n=$((n + 2))
  done
done
# Cards from two cameras can't share a folder with clashing names, so put the
# second camera in its own DCIM folder, as a camera with a new folder would.
mkdir -p "$CARD/DCIM/101MSDCF"
mv "$CARD/.tmp-ILCE-7M3/"* "$DCIM/"
mv "$CARD/.tmp-ILCE-7RM2/"* "$CARD/DCIM/101MSDCF/"
rm -rf "$CARD"/.tmp-*

head -c 2000000 /dev/urandom > "$CLIP/C0001.MP4"     # not a real video; its date and camera come from the XML
touch -d "2026-12-20 15:02:11" "$CLIP/C0001.MP4"
printf '<?xml version="1.0"?><NonRealTimeMeta><CreationDate value="2026-12-20T15:02:11+01:00"/><Device manufacturer="Sony" modelName="ILCE-7M3"/></NonRealTimeMeta>\n' > "$CLIP/C0001M01.XML"
echo "Fake card ready at $CARD ($n photos, 1 clip)"
