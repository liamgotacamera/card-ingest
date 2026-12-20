"""Settings, all read from environment variables (see compose.yaml and .env.example)."""
import os
from pathlib import Path


def _flag(name: str, default: str) -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


# Where the SD card's filesystem appears inside the container.
CARD_DIR = Path(os.environ.get("CARD_DIR", "/media/ingest/card"))
# On the server the card is a real mount point. For testing with a plain
# folder that pretends to be a card, set CARD_REQUIRE_MOUNT=0.
CARD_REQUIRE_MOUNT = _flag("CARD_REQUIRE_MOUNT", "1")

# Root of the archive on the 8TB drive.
ARCHIVE_DIR = Path(os.environ.get("ARCHIVE_DIR", "/archive"))
# Refuse to write unless the archive is really the 8TB drive (see guard.py).
# Only turn this off for testing with a folder on the SSD.
ARCHIVE_REQUIRE_DRIVE = _flag("ARCHIVE_REQUIRE_DRIVE", "1")
INBOX_DIR = ARCHIVE_DIR / "inbox"
PHOTO_ORIGINALS = ARCHIVE_DIR / "photos" / "originals"
VIDEO_ORIGINALS = ARCHIVE_DIR / "video" / "originals"

# Small persistent state: the copy log database and the eject request file.
STATE_DIR = Path(os.environ.get("STATE_DIR", "/state"))
DB_PATH = STATE_DIR / "ingest.db"
EJECT_REQUEST = STATE_DIR / "eject-request"
# The nightly backup script touches this file after every successful run.
BACKUP_STAMP = Path(os.environ.get("BACKUP_STAMP", str(STATE_DIR / "last-backup")))

# Optional: ask Immich to rescan after new videos arrive.
IMMICH_URL = os.environ.get("IMMICH_URL", "").rstrip("/")
IMMICH_API_KEY = os.environ.get("IMMICH_API_KEY", "")
IMMICH_LIBRARY_ID = os.environ.get("IMMICH_LIBRARY_ID", "")

PORT = int(os.environ.get("PORT", "8090"))

# Friendly camera names used in file names. Anything not listed falls back
# to the model string from the file, with spaces and punctuation removed.
CAMERA_NAMES = {
    "ILCE-7M3": "A7III",
    "ILCE-7RM2": "A7RII",
    "ILCE-6500": "A6500",
}

PHOTO_EXTS = {".arw", ".dng", ".rw2", ".pef", ".jpg", ".jpeg", ".hif", ".heic", ".cr2", ".cr3", ".nef", ".raf"}
VIDEO_EXTS = {".mp4", ".mov", ".mts", ".m2ts", ".mod"}
