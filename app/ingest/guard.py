"""Refuse to write unless the archive really is the 8TB drive.

If the drive fails to mount, ARCHIVE_DIR on the host is just an empty folder
on the SSD, and anything written there would quietly fill the SSD. Two checks:

1. A marker file, created once on the drive itself:
       touch /srv/archive/.card-ingest-archive
   An empty mount point has no marker. (Lock the bare mount point with
   chattr +i so nothing can create one there by accident.)
2. The archive must be on a different filesystem from the state folder,
   which lives on the SSD in /var/lib/card-ingest.

Both checks are skipped when ARCHIVE_REQUIRE_DRIVE=0 (test mode only).
"""
import os

from . import config

MARKER_NAME = ".card-ingest-archive"


def archive_problem() -> str:
    """Return a sentence describing why writing is unsafe, or "" if it is safe."""
    if not config.ARCHIVE_REQUIRE_DRIVE:
        return ""
    archive = config.ARCHIVE_DIR
    if not (archive / MARKER_NAME).is_file():
        return (
            "The archive drive is not connected or not mounted, so nothing will be copied "
            f"(no {MARKER_NAME} file in the archive folder). Check the 8TB drive and run: findmnt /srv/archive"
        )
    try:
        if os.stat(archive).st_dev == os.stat(config.STATE_DIR).st_dev:
            return (
                "The archive folder is on the same drive as the server's system files, "
                "not on the 8TB drive. Nothing will be copied until the drive is mounted."
            )
    except OSError as exc:
        return f"The archive folder cannot be read: {exc}"
    return ""
