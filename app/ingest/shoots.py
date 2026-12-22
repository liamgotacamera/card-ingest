"""Shoot folders on the archive drive: counts, exports, and the checkout marker.

A shoot being edited on the MacBook has a hidden .checked-out file in its
folder. While it is there, "File to archive" refuses to move the shoot.
"""
import json
import os
import time
from pathlib import Path

from . import config, matching

MARKER = ".checked-out"


def exports_dir(folder_name: str) -> Path:
    return config.PHOTO_EXPORTS / folder_name[:4] / folder_name


def export_names(folder_name: str) -> list:
    """Every export file for a shoot, including ones in subfolders."""
    names = []
    for _, dirs, files in os.walk(exports_dir(folder_name)):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        names += [f for f in files if not f.startswith(".") and matching.ext(f) in matching.EXPORT_EXTS]
    return names


def checkout_info(folder: Path):
    """Who has the shoot checked out: {"id", "by", "since"}, or None."""
    try:
        text = (folder / MARKER).read_text()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
        return {"id": str(data["id"]), "by": str(data["by"]), "since": float(data["since"])}
    except (ValueError, KeyError, TypeError):
        # Damaged marker: still treat the shoot as checked out.
        return {"id": "", "by": "unknown", "since": (folder / MARKER).stat().st_mtime}


def check_out(folder: Path, checkout_id: str, by: str) -> None:
    tmp = folder / (MARKER + ".tmp")
    tmp.write_text(json.dumps({"id": checkout_id, "by": by, "since": time.time()}))
    os.replace(tmp, folder / MARKER)


def release(folder: Path) -> bool:
    try:
        (folder / MARKER).unlink()
        return True
    except FileNotFoundError:
        return False


def summary(folder: Path) -> dict:
    photos, sidecars, size, newest = [], [], 0, 0.0
    with os.scandir(folder) as entries:
        for f in entries:
            if f.name.startswith(".") or not f.is_file():
                continue
            st = f.stat()
            size += st.st_size
            newest = max(newest, st.st_ctime)
            if matching.is_sidecar(f.name):
                sidecars.append(f.name)
            elif matching.ext(f.name) in config.PHOTO_EXTS:
                photos.append(f.name)
    m = matching.DAY.match(folder.name)
    info = {"folder": folder.name, "day": folder.name[:10], "name": (m and m.group(4)) or "",
            "bytes": size, "newest": newest, "checked_out": checkout_info(folder),
            "has_exports": exports_dir(folder.name).is_dir()}
    info.update(matching.count(photos, sidecars, export_names(folder.name)))
    return info
