"""The inbox: shoots copied off a card and waiting to be edited.

"File to archive" moves a shoot from inbox/2026-12-20 to
photos/originals/2026/2026-12-20 Name. Both are on the same drive, so it is
an instant rename, and RapidRAW's .rrdata sidecars move along with the photos.
"""
import os
import re
from pathlib import Path

from . import config, guard

DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?: (.+))?$")
SIDECAR_EXTS = (".rrdata", ".xmp")


class FileError(Exception):
    pass


def _backup_time():
    try:
        return config.BACKUP_STAMP.stat().st_mtime
    except OSError:
        return None


def list_inbox() -> list:
    shoots = []
    if not config.INBOX_DIR.is_dir():
        return shoots
    backup = _backup_time()
    for entry in sorted(config.INBOX_DIR.iterdir(), reverse=True):
        m = DAY.match(entry.name)
        if not entry.is_dir() or not m:
            continue
        photos = raws = edited = size = 0
        newest = 0.0
        for f in entry.iterdir():
            if f.name.startswith(".") or not f.is_file():
                continue
            low = f.name.lower()
            st = f.stat()
            size += st.st_size
            newest = max(newest, st.st_ctime)
            ext = os.path.splitext(low)[1]
            if ext in config.PHOTO_EXTS:
                photos += 1
                raws += ext in (".arw", ".dng", ".rw2", ".pef", ".cr2", ".cr3", ".nef", ".raf")
            elif low.endswith(".rrdata"):
                edited += 1
        shoots.append({
            "folder": entry.name,
            "day": entry.name[:10],
            "name": m.group(4) or "",
            "photos": photos,
            "raws": raws,
            "edited": edited,
            "bytes": size,
            # Off-site once the last successful backup ran after the newest file arrived.
            "backed_up": bool(backup and newest and backup > newest),
        })
    return shoots


def clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if any(c in name for c in '/\\:*?"<>|') or name.startswith("."):
        raise FileError("Use letters, numbers, spaces and dashes in the shoot name")
    if len(name) > 60:
        raise FileError("Keep the shoot name under 60 characters")
    return name


def file_shoot(folder: str, name: str) -> str:
    """Move an inbox folder into photos/originals. Returns the new path."""
    problem = guard.archive_problem()
    if problem:
        raise FileError(problem)
    m = DAY.match(folder or "")
    src = config.INBOX_DIR / (folder or "")
    if not m or src.parent != config.INBOX_DIR or not src.is_dir():
        raise FileError(f"No inbox folder called {folder!r}")
    name = clean_name(name) if name else (m.group(4) or "")
    day = folder[:10]
    year_dir = config.PHOTO_ORIGINALS / m.group(1)
    year_dir.mkdir(parents=True, exist_ok=True)
    if os.stat(src).st_dev != os.stat(year_dir).st_dev:
        raise FileError("The inbox and the archive are on different drives; not moving across drives")

    # If this day was filed before (a second card from the same day), add to it.
    existing = [d for d in sorted(year_dir.iterdir()) if d.is_dir() and (d.name == day or d.name.startswith(day + " "))]
    if existing and not name:
        target = existing[0]
    else:
        target = year_dir / (f"{day} {name}" if name else day)

    if not target.exists():
        os.rename(src, target)
        return str(target)

    # Merge file by file, never overwriting anything.
    clashes = [f.name for f in src.iterdir() if (target / f.name).exists()]
    if clashes:
        raise FileError(f"{target.name} already has {len(clashes)} file(s) with the same names, e.g. {clashes[0]}")
    for f in src.iterdir():
        os.rename(f, target / f.name)
    src.rmdir()
    return str(target)
