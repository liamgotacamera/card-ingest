"""The inbox: shoots copied off a card and waiting to be edited.

"File to archive" moves a shoot from inbox/2026-12-20 to
photos/originals/2026/2026-12-20 Name. Both are on the same drive, so it is
an instant rename, and RapidRAW's .rrdata sidecars move along with the photos.
Its exports get the same name: photos/exports/2026/2026-12-20 becomes
photos/exports/2026/2026-12-20 Name. A shoot that is checked out to the
MacBook is not filed until its edits are back.
"""
import os
from pathlib import Path

from . import config, guard, matching, shoots

DAY = matching.DAY


class FileError(Exception):
    pass


def _backup_time():
    try:
        return config.BACKUP_STAMP.stat().st_mtime
    except OSError:
        return None


def list_inbox() -> list:
    result = []
    if not config.INBOX_DIR.is_dir():
        return result
    backup = _backup_time()
    for entry in sorted(config.INBOX_DIR.iterdir(), reverse=True):
        if not entry.is_dir() or not DAY.match(entry.name):
            continue
        info = shoots.summary(entry)
        newest = info.pop("newest")
        # Off-site once the last successful backup ran after the newest file arrived.
        info["backed_up"] = bool(backup and newest and backup > newest)
        result.append(info)
    return result


def _inbox_folder(folder: str) -> Path:
    src = config.INBOX_DIR / (folder or "")
    if not DAY.match(folder or "") or src.parent != config.INBOX_DIR or not src.is_dir():
        raise FileError(f"No inbox folder called {folder!r}")
    return src


def release(folder: str) -> None:
    """Forget that a shoot is checked out. Edits on the MacBook can still be pushed later."""
    problem = guard.archive_problem()
    if problem:
        raise FileError(problem)
    shoots.release(_inbox_folder(folder))


def _plan_exports(src: Path, target: Path) -> list:
    """(from, to) moves that put this shoot's exports under the filed name.

    Exports made before filing sit in a folder named like the inbox folder.
    If another shoot from the same day shares that folder, only the exports
    whose names match this shoot's photos are taken.
    """
    old, new = shoots.exports_dir(src.name), shoots.exports_dir(target.name)
    if old == new or not old.is_dir():
        return []
    entries = [e for e in sorted(old.iterdir()) if not e.name.startswith(".")]
    if (target.parent / src.name).is_dir():
        stems = {matching.stem(f.name) for f in src.iterdir() if matching.ext(f.name) in config.PHOTO_EXTS}
        entries = [e for e in entries if e.is_file() and matching.owner(e.name, stems)]
    moves = [(e, new / e.name) for e in entries]
    clashes = [to.name for _, to in moves if to.exists()]
    if clashes:
        raise FileError(f"The exports folder {new.name} already has {len(clashes)} item(s) with the same names, "
                        f"e.g. {clashes[0]}. Nothing was moved")
    return moves


def _move_exports(moves: list) -> None:
    if not moves:
        return
    old, new = moves[0][0].parent, moves[0][1].parent
    new.mkdir(parents=True, exist_ok=True)
    for a, b in moves:
        os.rename(a, b)
    # Finder may leave a .DS_Store behind; the folder is removed only if nothing else is left.
    (old / ".DS_Store").unlink(missing_ok=True)
    if not any(old.iterdir()):
        old.rmdir()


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
    src = _inbox_folder(folder)
    out = shoots.checkout_info(src)
    if out:
        raise FileError(f"{folder} is checked out to {out['by']}. Push the edits first, or release it")
    m = DAY.match(folder)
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

    exports = _plan_exports(src, target)
    if not target.exists():
        os.rename(src, target)
        _move_exports(exports)
        return str(target)

    # Merge file by file, never overwriting anything.
    clashes = [f.name for f in src.iterdir() if (target / f.name).exists()]
    if clashes:
        raise FileError(f"{target.name} already has {len(clashes)} file(s) with the same names, e.g. {clashes[0]}")
    for f in src.iterdir():
        os.rename(f, target / f.name)
    src.rmdir()
    _move_exports(exports)
    return str(target)
