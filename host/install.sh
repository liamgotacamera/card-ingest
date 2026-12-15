#!/bin/bash
# Install the host side of card-ingest on the Mac mini.
#
#   sudo host/install.sh VENDOR_ID MODEL_ID
#
# Find the IDs with the card reader plugged in and a card inserted:
#   lsblk -o NAME,SIZE,FSTYPE,MODEL          (find the card, e.g. sdc1)
#   udevadm info --query=property /dev/sdc1 | grep -E 'ID_VENDOR_ID|ID_MODEL_ID'
set -euo pipefail
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo" >&2; exit 1; }
VENDOR="${1:?usage: sudo host/install.sh VENDOR_ID MODEL_ID}"
MODEL="${2:?usage: sudo host/install.sh VENDOR_ID MODEL_ID}"
USER_NAME="${SUDO_USER:-$(logname)}"
UID_NUM="$(id -u "$USER_NAME")"; GID_NUM="$(id -g "$USER_NAME")"
HERE="$(cd "$(dirname "$0")" && pwd)"

# Refuse IDs that belong to a disk that is plugged in permanently.
for dev in /dev/sd?; do
  [ -b "$dev" ] || continue
  props="$(udevadm info --query=property "$dev")"
  if grep -qx "ID_VENDOR_ID=$VENDOR" <<<"$props" && grep -qx "ID_MODEL_ID=$MODEL" <<<"$props" \
     && lsblk -no MOUNTPOINT "$dev" | grep -q .; then
    echo "$dev matches $VENDOR:$MODEL and is mounted. That looks like a drive, not the card reader." >&2
    exit 1
  fi
done

mkdir -p /media/ingest/card /var/lib/card-ingest
chown "$UID_NUM:$GID_NUM" /var/lib/card-ingest

sed -e "s/@VENDOR@/$VENDOR/g" -e "s/@MODEL@/$MODEL/g" -e "s/@UID@/$UID_NUM/g" -e "s/@GID@/$GID_NUM/g" \
  "$HERE/99-card-ingest.rules.in" > /etc/udev/rules.d/99-card-ingest.rules
install -m 644 "$HERE/card-ingest-eject.path" "$HERE/card-ingest-eject.service" /etc/systemd/system/

udevadm control --reload
systemctl daemon-reload
systemctl enable --now card-ingest-eject.path
echo "Installed. Insert a card and check:  findmnt /media/ingest/card"
