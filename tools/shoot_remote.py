#!/usr/bin/env python3
"""The server's half of mac/shoot. The MacBook runs it over SSH; it needs no container.

    tools/shoot_remote.py status < {"filed": false, "days": []}      shoots with counts
    tools/shoot_remote.py checkout < {"path": ..., "id": ..., "by": ...}
    tools/shoot_remote.py release < {"path": ...}
    tools/shoot_remote.py files < {"path": ..., "hash": "all"}       sizes and SHA-256, one JSON line per file
    tools/shoot_remote.py mkexports < {"path": ...}                  make the shoot's exports folder
    tools/shoot_remote.py scan                                       ask Immich to look for new exports

These read their input as JSON on stdin and answer in JSON. By hand:

    tools/shoot_remote.py exports-check             exports folders whose name differs from their shoot
    tools/shoot_remote.py exports-check --apply     rename them (never overwrites)

Paths are relative to the archive: "inbox/2026-12-20" or
"photos/originals/2026/2026-12-20 Copenhagen". Nothing here deletes a photo,
a sidecar or an export.
"""
import hashlib
import json
import os
import shlex
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
os.environ.setdefault("ARCHIVE_DIR", "/srv/archive")
os.environ.setdefault("STATE_DIR", "/var/lib/card-ingest")


def _load_immich_settings():
    """The container gets these from .env; on the host, read them from the same file."""
    try:
        lines = (ROOT / ".env").read_text().splitlines()
    except OSError:
        return
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and key.startswith("IMMICH_"):
            os.environ.setdefault(key, value.strip().strip("'\""))


_load_immich_settings()

from ingest import config, copier, guard, matching, shoots  # noqa: E402


class RemoteError(Exception):
    pass


def shoot_folder(path) -> Path:
    """Turn a relative path into a shoot folder, refusing anything else."""
    parts = str(path or "").split("/")
    ok = matching.DAY.match(parts[-1]) and (
        parts[:-1] == ["inbox"] or parts[:-1] == ["photos", "originals", parts[-1][:4]])
    folder = config.ARCHIVE_DIR.joinpath(*parts)
    if not ok or not folder.is_dir() or folder.is_symlink():
        raise RemoteError(f"No shoot at {path!r} on the server")
    return folder


def status(req) -> dict:
    """Inbox shoots; with "filed", also filed ones (this year and last, or just the given days)."""
    days = req.get("days") or []
    folders = [config.INBOX_DIR]
    if req.get("filed"):
        years = {d[:4] for d in days} or {str(date.today().year), str(date.today().year - 1)}
        folders += [config.PHOTO_ORIGINALS / y for y in sorted(years, reverse=True)]
    found = []
    for parent in folders:
        if not parent.is_dir():
            continue
        for entry in sorted(parent.iterdir(), reverse=True):
            if not entry.is_dir() or not matching.DAY.match(entry.name):
                continue
            if days and entry.name[:10] not in days:
                continue
            info = shoots.summary(entry)
            info.pop("newest")
            info["path"] = str(entry.relative_to(config.ARCHIVE_DIR))
            found.append(info)
    return {"shoots": found}


def checkout(req) -> dict:
    folder = shoot_folder(req.get("path"))
    current = shoots.checkout_info(folder)
    if current and current["id"] != req["id"]:
        raise RemoteError(f"{folder.name} is already checked out to {current['by']}. "
                          "Push it from there, or release it on the card page")
    if not current:
        shoots.check_out(folder, str(req["id"]), str(req["by"]))
    return {"new": not current}


def release(req) -> dict:
    return {"released": shoots.release(shoot_folder(req.get("path")))}


def mkexports(req) -> dict:
    target = shoots.exports_dir(shoot_folder(req.get("path")).name)
    target.mkdir(parents=True, exist_ok=True)
    return {"path": str(target)}


def _walk(base: Path, prefix: str, skip=()):
    for root, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not (Path(root) == base and d in skip))
        for name in sorted(names):
            if not name.startswith("."):
                full = Path(root) / name
                yield prefix + str(full.relative_to(base)), full


def files(req) -> None:
    """List a shoot as mac/shoot lays it out: photos and sidecars, then exports/..."""
    folder = shoot_folder(req.get("path"))
    everything = req.get("hash") == "all"
    listing = list(_walk(folder, "", skip=("exports",))) + list(_walk(shoots.exports_dir(folder.name), "exports/"))
    for rel, full in listing:
        st = full.stat()
        row = {"file": rel, "size": st.st_size, "mtime": st.st_mtime}
        if everything or matching.is_sidecar(rel) or rel.startswith("exports/"):
            h = hashlib.sha256()
            with open(full, "rb") as f:
                while chunk := f.read(8 * 1024 * 1024):
                    h.update(chunk)
            row["sha256"] = h.hexdigest()
        print(json.dumps(row), flush=True)
    print(json.dumps({"end": len(listing)}), flush=True)


def scan(req) -> dict:
    if not config.IMMICH_API_KEY:
        return {"note": "No Immich key in .env, so Immich will pick the exports up in its nightly scan."}
    return {"note": copier.trigger_immich_scan()}


def exports_check(apply: bool) -> int:
    """Exports made before filing also renamed them can still have a date-only name."""
    problems = 0
    for year in sorted(config.PHOTO_EXPORTS.glob("[0-9][0-9][0-9][0-9]")):
        for folder in sorted(year.iterdir()):
            if not folder.is_dir() or not matching.DAY.match(folder.name) or len(folder.name) != 10:
                continue
            originals = config.PHOTO_ORIGINALS / year.name
            same_day = [d for d in (sorted(originals.iterdir()) if originals.is_dir() else [])
                        if d.is_dir() and d.name[:10] == folder.name]
            if not same_day or folder.name in [d.name for d in same_day] or (config.INBOX_DIR / folder.name).is_dir():
                continue
            problems += 1
            if len(same_day) > 1:
                print(f"# {folder.name}: several shoots that day, sort by hand: {', '.join(d.name for d in same_day)}")
                continue
            target = folder.with_name(same_day[0].name)
            if target.exists():
                print(f"# {folder.name}: {target.name} already exists in exports, merge by hand")
                continue
            print(f"mv -n {shlex.quote(str(folder))} {shlex.quote(str(target))}")
            if apply:
                os.rename(folder, target)
    if not problems:
        print("Every exports folder matches its shoot.")
    elif apply:
        print("Done. Now run a Scan in Immich (Administration, External Libraries, Archive).")
    else:
        print("Dry run. Immich sees a renamed folder as new files, so albums and favourites on them are lost.\n"
              "Run again with --apply to rename.")
    return 0


COMMANDS = {"status": status, "checkout": checkout, "release": release,
            "mkexports": mkexports, "files": files, "scan": scan}


def main(argv) -> int:
    cmd = argv[0] if argv else ""
    if cmd not in COMMANDS and cmd != "exports-check":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    try:
        problem = guard.archive_problem()
        if problem:
            raise RemoteError(problem)
        if cmd == "exports-check":
            return exports_check("--apply" in argv[1:])
        text = sys.stdin.read()
        answer = COMMANDS[cmd](json.loads(text) if text.strip() else {})
        if answer is not None:
            print(json.dumps(answer))
        return 0
    except (RemoteError, OSError, KeyError, ValueError) as exc:
        print(f"{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
