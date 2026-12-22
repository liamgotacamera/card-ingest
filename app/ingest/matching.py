"""Which sidecar or export belongs to which photo, decided by file name alone.

Used on the server (card page, tools/shoot_remote.py) and on the MacBook
(mac/shoot), so all of them count the same way. Keep it free of other imports
from this package and compatible with Python 3.9, the version macOS ships.

An export belongs to a photo when its name starts with the photo's name:
    20261220-143205_A7III_DSC01234.ARW
    20261220-143205_A7III_DSC01234.jpg        yes
    20261220-143205_A7III_DSC01234-bw.jpg     yes, a variant
    20261220-143205_A7III_DSC012345.jpg       no, a different number
"""
import os
import re

RAW_EXTS = {".arw", ".dng", ".rw2", ".pef", ".cr2", ".cr3", ".nef", ".raf"}
PHOTO_EXTS = RAW_EXTS | {".jpg", ".jpeg", ".hif", ".heic"}
SIDECAR_EXTS = {".rrdata", ".xmp"}
EXPORT_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".avif", ".jxl", ".heic"}

# A shoot folder: "2026-12-20" or "2026-12-20 Copenhagen".
DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?: ([^/\\]+))?$")


def ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def stem(name: str) -> str:
    return os.path.splitext(name)[0]


def is_sidecar(name: str) -> bool:
    return ext(name) in SIDECAR_EXTS


def owner(name: str, stems) -> str:
    """The photo (by stem) that a sidecar or export belongs to, or "" if none.

    stems is a set of photo names without extension. The longest match wins,
    so DSC1-1.jpg goes to DSC1-1.ARW when both DSC1 and DSC1-1 exist.
    """
    base = stem(name)
    while base:
        if base in stems:
            return base
        # Step back to the previous separator: "x_DSC1-bw" -> "x_DSC1".
        cut = max(base.rfind(c) for c in "-_. ()")
        if cut <= 0:
            return ""
        base = base[:cut]
    return ""


def count(photo_names, sidecar_names, export_names) -> dict:
    """Totals for one shoot. RAW + JPG of the same shot count as one edited or exported shot."""
    stems = {stem(n) for n in photo_names}
    edited = {owner(n, stems) for n in sidecar_names} - {""}
    exported = {owner(n, stems) for n in export_names} - {""}
    return {
        "photos": len(photo_names),
        "raws": sum(ext(n) in RAW_EXTS for n in photo_names),
        "edited": len(edited),
        "exported": len(exported),
    }
