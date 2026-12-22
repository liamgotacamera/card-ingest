"""Copy new files off the card, verifying every one.

For each file: copy to a hidden .part file while hashing the card's data,
flush it to disk, drop it from the memory cache, read it back from the disk
and compare hashes, and only then give it its real name and log it.
A file is never overwritten, and nothing on the card is ever changed.
"""
import hashlib
import json
import os
import shutil
import threading
import time
import urllib.request
from pathlib import Path

from . import config, db, guard, naming

CHUNK = 8 * 1024 * 1024


class CopyError(Exception):
    pass


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_verified(src: Path, dest: Path, progress=None) -> tuple:
    """Copy src to dest and verify it. Returns (final path, sha256)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        # Same file already there (for example the log was lost): keep it.
        digest = _sha256_of(src)
        if dest.stat().st_size == src.stat().st_size and _sha256_of(dest) == digest:
            if progress:
                progress(src.stat().st_size)
            return dest, digest
        n = 1
        while (alt := dest.with_name(f"{dest.stem}-{n}{dest.suffix}")).exists():
            n += 1
        dest = alt

    tmp = dest.with_name(f".{dest.name}.part")
    h = hashlib.sha256()
    try:
        with open(src, "rb") as fin, open(tmp, "wb") as fout:
            while chunk := fin.read(CHUNK):
                h.update(chunk)
                fout.write(chunk)
                if progress:
                    progress(len(chunk))
            fout.flush()
            os.fsync(fout.fileno())
            # Make the read-back below come from the disk, not from memory.
            os.posix_fadvise(fout.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        digest = h.hexdigest()
        if _sha256_of(tmp) != digest:
            raise CopyError(f"{src.name}: the copy on disk does not match the card")
        st = src.stat()
        os.utime(tmp, (st.st_atime, st.st_mtime))
        if dest.exists():
            raise CopyError(f"{dest.name} appeared while copying; not overwriting it")
        os.rename(tmp, dest)
        _fsync_dir(dest.parent)
        return dest, digest
    finally:
        if tmp.exists():
            tmp.unlink()


class CopyJob:
    """One copy run at a time, executed in a background thread."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = {"status": "idle"}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    @property
    def running(self) -> bool:
        return self.snapshot().get("status") == "running"

    def _update(self, **kw):
        with self._lock:
            self._state.update(kw)

    def start(self, items: list) -> None:
        with self._lock:
            if self._state.get("status") == "running":
                raise CopyError("A copy is already running")
            total = sum(i.total_size for i in items)
            self._state = {
                "status": "running", "files_total": len(items), "files_done": 0,
                "bytes_total": total, "bytes_done": 0, "current": "", "errors": [],
                "started": time.time(), "finished": None,
                "photos": 0, "videos": 0,
            }
        threading.Thread(target=self._run, args=(items,), daemon=True).start()

    def _add_bytes(self, n: int):
        with self._lock:
            self._state["bytes_done"] += n

    def _run(self, items: list):
        try:
            problem = guard.archive_problem()
            if problem:
                raise CopyError(problem)
            need = sum(i.total_size for i in items)
            free = shutil.disk_usage(config.ARCHIVE_DIR).free
            if free < need * 1.02 + 1024 ** 3:
                raise CopyError(
                    f"Not enough space on the archive drive: need {need / 1e9:.1f} GB, {free / 1e9:.1f} GB free"
                )
            videos = 0
            for item in items:
                if guard.archive_problem():
                    raise CopyError("The archive drive disappeared during the copy. "
                                    "Files copied so far are safe; reconnect the drive and copy again.")
                self._update(current=item.src.name)
                try:
                    main_dest, main_hash = None, None
                    for src, dest in naming.destinations(item):
                        final, digest = copy_verified(src, dest, self._add_bytes)
                        if main_dest is None:
                            main_dest, main_hash = final, digest
                    db.record(item.key, str(main_dest), main_hash, item.size)
                    with self._lock:
                        self._state["files_done"] += 1
                        self._state["photos" if item.kind == "photo" else "videos"] += 1
                    videos += item.kind == "video"
                except (OSError, CopyError) as exc:
                    with self._lock:
                        self._state["errors"].append(f"{item.src.name}: {exc}")
            if videos:
                note = trigger_immich_scan()
                if note:
                    with self._lock:
                        self._state["errors"].append(note)
            errors = self.snapshot()["errors"]
            self._update(status="error" if errors else "done", current="", finished=time.time())
        except Exception as exc:  # keep the page informative instead of hanging
            with self._lock:
                self._state["errors"].append(str(exc))
            self._update(status="error", current="", finished=time.time())


def trigger_immich_scan() -> str:
    """Ask Immich to rescan the archive library. Returns an error note or ""."""
    if not (config.IMMICH_URL and config.IMMICH_API_KEY and config.IMMICH_LIBRARY_ID):
        return ""
    url = f"{config.IMMICH_URL}/api/libraries/{config.IMMICH_LIBRARY_ID}/scan"
    req = urllib.request.Request(
        url, data=json.dumps({}).encode(), method="POST",
        headers={"x-api-key": config.IMMICH_API_KEY, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15):
            return ""
    except Exception as exc:
        return f"The files are in the archive, but Immich could not be asked to rescan ({exc}). Run a scan in Immich."
