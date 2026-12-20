#!/usr/bin/env python3
"""File a verified copy of an old drive into the archive, the card-ingest way.

    tools/import_sort.py /srv/archive/import/t7-2tb              dry run: show the plan, move nothing
    tools/import_sort.py /srv/archive/import/t7-2tb --apply      move the files
    tools/import_sort.py /srv/archive/import/t7-2tb --file-date  use file times when a file has no date
    tools/import_sort.py --undo /srv/archive/import/_manifests/t7-2tb-20261219-101500.csv

The folder must be a copy already on the 8TB drive (ARCHIVE/import/<drive>),
never the drive itself. Files are only moved within the 8TB drive, so every
move is an instant rename. Nothing is ever overwritten or deleted:

  RAW files and camera JPGs     photos/originals/YYYY/YYYY-MM-DD/
  JPGs from editing apps        photos/exports/YYYY/YYYY-MM-DD/    (shown in Immich)
  camera videos + XML/MOI       video/originals/YYYY/YYYY-MM-DD/   (shown in Immich)
  ProRes conversions            video/converted/YYYY/YYYY-MM-DD/
  iPhone photos and videos      import/_phone/<drive>/...          (for the Immich CLI, names kept)
  everything else               left where it is, listed for review

Files are renamed like card copies, 20210603-142210_A7III_DSC01234.ARW, using
card-ingest's own camera names and date rules, so a file that was already
copied from a card (or is on two drives) lands on the same name and is
recognised as a duplicate instead of being filed twice.

Each --apply run writes import/_manifests/<drive>-<time>.csv, which --undo
uses to move everything back, and <drive>-<time>-left-behind.txt.
"""
import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
# On the host the state folder is /var/lib/card-ingest (inside the container it is /state).
os.environ.setdefault("STATE_DIR", "/var/lib/card-ingest")

from ingest import config, guard, scanner  # noqa: E402

RAW_EXTS = {".arw", ".dng", ".rw2", ".pef", ".cr2", ".cr3", ".nef", ".raf"}
PHOTO_EXTS = set(config.PHOTO_EXTS)
VIDEO_EXTS = set(config.VIDEO_EXTS) | {".avi", ".m4v", ".mpg", ".mpeg", ".3gp", ".mkv", ".wmv", ".mxf"}
# Edit and app sidecars that travel with a photo: DSC01234.xmp or DSC01234.ARW.xmp, etc.
PHOTO_SIDECARS = (".xmp", ".rrdata", ".pp3", ".dop")
SIDECAR_EXTS = set(PHOTO_SIDECARS) | {".xml", ".moi", ".aae", ".thm"}
# Camera housekeeping folders: thumbnails and low-resolution proxies of clips kept elsewhere.
CAMERA_INDEX_DIRS = {"thmbnl", "sub", "avf_info"}
JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}

EDITOR = re.compile(
    r"lightroom|photoshop|adobe|rapidraw|capture one|darktable|rawtherapee|affinity|luminar"
    r"|dxo|on1 |pixelmator|gimp|snapseed|vsco|acdsee|picasa", re.I)
PRORES = {"apco", "apcs", "apcn", "apch", "ap4h", "ap4x"}
EXTRA_TAGS = ("Make", "Model", "Software", "CreatorTool", "CompressorID")

CATEGORIES = ("photos/originals", "photos/exports", "video/originals", "video/converted", "import/_phone")


class SortError(Exception):
    pass


@dataclass
class Group:
    """One photo or clip plus the sidecars that move with it."""
    media: Path
    companions: list = field(default_factory=list)
    category: str = ""
    taken: datetime = None
    date_from_file: bool = False
    camera: str = ""
    moves: list = field(default_factory=list)   # (src, dest)

    @property
    def files(self) -> list:
        return [self.media, *self.companions]


@dataclass
class Plan:
    import_dir: Path
    archive: Path
    groups: list = field(default_factory=list)     # groups that will be moved
    left: list = field(default_factory=list)       # (path, reason)

    @property
    def moves(self) -> list:
        return [m for g in self.groups for m in g.moves]


# ---------------------------------------------------------------- finding files

def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def find_groups(import_dir: Path):
    """Walk the copy. Return (groups, left) without reading any metadata."""
    groups, left = [], []
    for root, dirs, files in os.walk(import_dir):
        dirs.sort()
        rootp = Path(root)
        rel_parts = {p.lower() for p in rootp.relative_to(import_dir).parts}
        files = [f for f in sorted(files) if not f.startswith("._") and f.lower() not in JUNK_NAMES]
        if rel_parts & CAMERA_INDEX_DIRS:
            left += [(rootp / f, "camera thumbnail or proxy (not needed)") for f in files]
            continue
        by_lower = {f.lower(): f for f in files}
        claimed = set()
        media = [f for f in files if _ext(f) in PHOTO_EXTS or _ext(f) in VIDEO_EXTS]
        # RAWs first, so DSC01234.xmp goes with the ARW rather than the JPG of the same name.
        media.sort(key=lambda f: (_ext(f) not in RAW_EXTS, f))
        for name in media:
            low = name.lower()
            stem = os.path.splitext(low)[0]
            if _ext(name) in VIDEO_EXTS:
                wanted = [stem + "m01.xml", stem + ".moi", stem + ".thm"]
            else:
                wanted = [x for s in PHOTO_SIDECARS for x in (stem + s, low + s)]
            wanted.append(stem + ".aae")
            comps = []
            for cand in wanted:
                if cand in by_lower and cand not in claimed:
                    claimed.add(cand)
                    comps.append(rootp / by_lower[cand])
            claimed.add(low)
            groups.append(Group(media=rootp / name, companions=comps))
        for name in files:
            if name.lower() in claimed:
                continue
            reason = ("sidecar without its photo or clip" if _ext(name) in SIDECAR_EXTS
                      else "not a photo or video")
            left.append((rootp / name, reason))
    return groups, left


# ---------------------------------------------------------------- metadata

def read_metadata(paths: list, embedded: bool = False, progress=None) -> dict:
    """exiftool in batches, with the same options card-ingest uses. {path: tags}."""
    out = {}
    tags = [*scanner.DATE_TAGS, *EXTRA_TAGS]
    for i in range(0, len(paths), 1000):
        batch = paths[i:i + 1000]
        cmd = ["exiftool", "-json", "-fast2", "-q", "-q", "-api", "QuickTimeUTC=1",
               "-charset", "filename=utf8", *(["-ee"] if embedded else []),
               *[f"-{t}" for t in tags], "-@", "-"]
        proc = subprocess.run(cmd, input="\n".join(str(p) for p in batch),
                              capture_output=True, text=True)
        try:
            rows = json.loads(proc.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise SortError(f"exiftool output could not be read: {proc.stderr.strip()[:300]}") from exc
        out.update({row.get("SourceFile"): row for row in rows})
        if progress:
            progress(min(i + 1000, len(paths)), len(paths))
    return out


def _first_date(tags: dict):
    for tag in scanner.DATE_TAGS:
        taken, _ = scanner.parse_date(tags.get(tag))
        if taken:
            return taken
    return None


def classify(groups: list, file_date: bool, progress=None) -> list:
    """Fill in category, date and camera for each group. Returns (path, reason) for groups left behind."""
    lookup = [g.media for g in groups]
    lookup += [c for g in groups for c in g.companions if c.suffix.lower() == ".moi"]
    meta = read_metadata(lookup, progress=progress)
    # AVCHD .MTS clips keep their date in the video stream, which needs -ee to read.
    mts = [g.media for g in groups if g.media.suffix.lower() in (".mts", ".m2ts")
           and not _first_date(meta.get(str(g.media), {}))]
    if mts:
        meta.update(read_metadata(mts, embedded=True))

    left = []
    for g in groups:
        tags = dict(meta.get(str(g.media), {}))
        moi = next((c for c in g.companions if c.suffix.lower() == ".moi"), None)
        if moi is not None:
            tags = {**meta.get(str(moi), {}), **{k: v for k, v in tags.items() if v}}
        xml = next((c for c in g.companions if c.suffix.lower() == ".xml"), None)
        taken, xml_model = (scanner.read_sony_xml(xml) if xml is not None else (None, ""))
        make = str(tags.get("Make") or "").strip()
        model = str(tags.get("Model") or "").strip() or xml_model
        software = f"{tags.get('Software') or ''} {tags.get('CreatorTool') or ''}"
        apple = make.lower().startswith("apple") or model.lower().startswith(("iphone", "ipad"))
        ext = g.media.suffix.lower()
        is_video = ext in VIDEO_EXTS

        if is_video:
            if ext == ".mov" and str(tags.get("CompressorID") or "").lower() in PRORES:
                g.category = "video/converted"
            elif apple:
                g.category = "import/_phone"
            else:
                g.category = "video/originals"
        else:
            if apple:
                g.category = "import/_phone"
            elif ext not in RAW_EXTS and EDITOR.search(software):
                # A RAW stays an original even if a converter touched it (Adobe DNG Converter).
                g.category = "photos/exports"
            elif not (make or model):
                left += [(f, "no camera info (screenshot, download or scan?)") for f in g.files]
                g.category = ""
                continue
            else:
                g.category = "photos/originals"

        if g.category == "import/_phone":
            continue                       # names and folders are kept; Immich reads the dates itself

        g.taken = taken or _first_date(tags)
        if g.taken is None:
            if not file_date:
                left += [(f, "no capture date (try --file-date)") for f in g.files]
                g.category = ""
                continue
            g.taken = datetime.fromtimestamp(g.media.stat().st_mtime)
            g.date_from_file = True

        if g.category == "photos/exports":
            fallback = "Edit"
        elif is_video:
            parts = {p.lower() for p in g.media.parts}
            fallback = ("Sony" if "m4root" in parts
                        else "CanonFS" if ("sd_video" in parts or ext == ".mod") else "Video")
        else:
            fallback = scanner.camera_name(make, "Camera")
        g.camera = scanner.camera_name(model, fallback)
    return left


# ---------------------------------------------------------------- destinations

class DayFolders:
    """photos/originals/2026/2026-12-20 Name: reuse a day's folder even if it has a shoot name."""

    def __init__(self):
        self.cache = {}

    def get(self, base: Path, taken: datetime, reuse_named: bool) -> Path:
        year_dir = base / taken.strftime("%Y")
        day = taken.strftime("%Y-%m-%d")
        if not reuse_named:
            return year_dir / day
        if year_dir not in self.cache:
            self.cache[year_dir] = sorted(d.name for d in year_dir.iterdir() if d.is_dir()) if year_dir.is_dir() else []
        for name in self.cache[year_dir]:
            if name == day or name.startswith(day + " "):
                return year_dir / name
        self.cache[year_dir].append(day)
        return year_dir / day


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.stat().st_size == b.stat().st_size and _sha256(a) == _sha256(b)
    except OSError:
        return False


def plan_destinations(plan: Plan, drive: str) -> None:
    """Choose every destination. Duplicates are left behind; name clashes get a new name."""
    days = DayFolders()
    taken_by = {}                                   # planned destination -> source
    keep = []
    for g in plan.groups:
        if g.category == "import/_phone":
            base = plan.archive / "import" / "_phone" / drive
            g.moves = [(f, base / f.relative_to(plan.import_dir)) for f in g.files]
            if any(d.exists() or d in taken_by for _, d in g.moves):
                plan.left += [(f, "already in import/_phone") for f in g.files]
                continue
        else:
            folder = days.get(plan.archive / g.category, g.taken,
                              reuse_named=g.category.startswith("photos/"))
            stamp = g.taken.strftime("%Y%m%d-%H%M%S")
            n = 0
            while True:
                tag = g.camera if n == 0 else f"{g.camera}-{n}"
                moves = [(f, folder / f"{stamp}_{tag}_{f.name}") for f in g.files]
                main_dest = moves[0][1]
                other = taken_by.get(main_dest) or (main_dest if main_dest.exists() else None)
                if other is not None and _same_file(g.media, other):
                    g.moves = []
                    shown = main_dest.relative_to(plan.archive)
                    plan.left += [(f, f"duplicate of {shown}") for f in g.files]
                    break
                if all(not d.exists() and d not in taken_by for _, d in moves):
                    g.moves = moves
                    break
                n += 1                       # a different file with the same name: never overwrite
            if not g.moves:
                continue
        for src, dest in g.moves:
            taken_by[dest] = src
        keep.append(g)
    plan.groups = keep


def build_plan(import_dir: Path, file_date: bool = False, progress=None) -> Plan:
    import_dir = import_dir.resolve()
    if import_dir.parent.name != "import" or import_dir.name.startswith("_"):
        raise SortError(f"{import_dir} is not a drive copy in ARCHIVE/import/ (e.g. /srv/archive/import/t7-2tb)")
    if not import_dir.is_dir():
        raise SortError(f"{import_dir} does not exist")
    plan = Plan(import_dir=import_dir, archive=import_dir.parent.parent)
    groups, left = find_groups(import_dir)
    plan.left += left
    plan.left += classify(groups, file_date, progress)
    plan.groups = [g for g in groups if g.category]
    plan_destinations(plan, import_dir.name)
    return plan


# ---------------------------------------------------------------- safety

def check_archive(archive: Path) -> None:
    """Same rule as the card page: only write to the real 8TB drive."""
    saved = config.ARCHIVE_DIR
    config.ARCHIVE_DIR = archive
    try:
        problem = guard.archive_problem()
    finally:
        config.ARCHIVE_DIR = saved
    if problem:
        raise SortError(problem)


def check_same_drive(plan: Plan) -> None:
    if os.stat(plan.import_dir).st_dev != os.stat(plan.archive).st_dev:
        raise SortError("The import folder and the archive are on different drives; not moving across drives")


# ---------------------------------------------------------------- moving

def _move(src: Path, dest: Path) -> None:
    """Rename that refuses to overwrite: link first (fails if dest exists), then unlink."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.link(src, dest)
    os.unlink(src)


def apply(plan: Plan) -> tuple:
    check_archive(plan.archive)
    check_same_drive(plan)
    mdir = plan.archive / "import" / "_manifests"
    mdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    manifest = mdir / f"{plan.import_dir.name}-{stamp}.csv"
    leftfile = mdir / f"{plan.import_dir.name}-{stamp}-left-behind.txt"
    moved, problems = 0, []
    with open(manifest, "x", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["source", "destination", "category"])
        for g in plan.groups:
            for src, dest in g.moves:
                try:
                    _move(src, dest)
                except OSError as exc:
                    problems.append((src, f"not moved: {exc}"))
                    continue
                w.writerow([str(src), str(dest), g.category])
                fh.flush()
                moved += 1
        os.fsync(fh.fileno())
    with open(leftfile, "x") as fh:
        for path, reason in sorted(plan.left + problems, key=lambda x: (x[1], str(x[0]))):
            fh.write(f"{reason}\t{path.relative_to(plan.import_dir)}\n")
    os.sync()
    return moved, problems, manifest, leftfile


def undo(manifest: Path) -> tuple:
    manifest = manifest.resolve()
    if manifest.parent.name != "_manifests" or manifest.parent.parent.name != "import":
        raise SortError(f"{manifest} is not a manifest in ARCHIVE/import/_manifests/")
    check_archive(manifest.parent.parent.parent)
    with open(manifest, newline="") as fh:
        rows = list(csv.DictReader(fh))
    back, problems = 0, []
    for row in reversed(rows):
        src, dest = Path(row["source"]), Path(row["destination"])
        if src.exists():
            problems.append(f"{src} already exists again; left {dest} where it is")
            continue
        if not dest.exists():
            problems.append(f"{dest} is gone (moved or deleted since?)")
            continue
        try:
            _move(dest, src)
            back += 1
        except OSError as exc:
            problems.append(f"{dest}: {exc}")
    os.sync()
    return back, problems


# ---------------------------------------------------------------- report

def _gb(n: int) -> str:
    return f"{n / 1e9:,.1f} GB"


def _size(paths) -> int:
    total = 0
    for p in paths:
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def report(plan: Plan, applied: bool = False) -> str:
    rel = lambda p: str(p.relative_to(plan.import_dir))          # noqa: E731
    arel = lambda p: str(p.relative_to(plan.archive))             # noqa: E731
    lines = []
    by_cat = defaultdict(list)
    for g in plan.groups:
        by_cat[g.category].append(g)
    n_files = sum(len(g.moves) for g in plan.groups) + len(plan.left)
    lines.append(f"{'Moved' if applied else 'Dry run, nothing moved'}: {plan.import_dir}")
    lines.append(f"Files looked at: {n_files:,}")
    lines.append("")
    lines.append("To be filed:" if not applied else "Filed:")
    for cat in CATEGORIES:
        gs = by_cat.get(cat, [])
        if not gs:
            continue
        files = [s for g in gs for s, _ in g.moves]
        extras = len(files) - len(gs)
        years = sorted(g.taken.year for g in gs if g.taken)
        span = (f"  {years[0]}" if years[0] == years[-1] else f"  {years[0]}–{years[-1]}") if years else ""
        side = f" + {extras:,} sidecars" if extras else ""
        lines.append(f"  {cat:<18} {len(gs):>7,} files{side:<20} {_gb(_size(files)):>10}{span}")
    lines.append("")
    reasons = Counter(r if not r.startswith("duplicate of") else "duplicate (same file already filed)"
                      for _, r in plan.left)
    lines.append(f"Left in place for review: {len(plan.left):,} files")
    for r, n in reasons.most_common():
        lines.append(f"  {r:<48} {n:>7,}")
    from_file = sum(g.date_from_file for g in plan.groups)
    if from_file:
        lines.append("")
        lines.append(f"Dates taken from file timestamps (--file-date): {from_file:,} files")
    years = Counter(g.taken.year for g in plan.groups if g.taken)
    if years:
        lines.append("")
        lines.append("Files per year: " + "  ".join(f"{y}: {n:,}" for y, n in sorted(years.items())))
    lines.append("")
    lines.append("Samples (check the dates against shoots you remember):")
    for cat in CATEGORIES:
        gs = by_cat.get(cat, [])
        if not gs:
            continue
        lines.append(f"  {cat}:")
        step = max(1, len(gs) // 6)
        for g in gs[::step][:6]:
            src, dest = g.moves[0]
            flag = "  (date from file time)" if g.date_from_file else ""
            lines.append(f"    {rel(src)}\n      -> {arel(dest)}{flag}")
    if plan.left:
        lines.append("  left in place:")
        shown = Counter()
        for path, reason in plan.left:
            key = reason if not reason.startswith("duplicate of") else "duplicate"
            if shown[key] < 3:
                shown[key] += 1
                lines.append(f"    {rel(path)}   [{reason}]")
    if not applied:
        lines.append("")
        lines.append("Nothing has been moved. Run again with --apply to file them.")
    return "\n".join(lines)


# ---------------------------------------------------------------- command line

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="File a drive copy from ARCHIVE/import/<drive> into the archive.")
    ap.add_argument("folder", nargs="?", help="the drive copy, e.g. /srv/archive/import/t7-2tb")
    ap.add_argument("--apply", action="store_true", help="move the files (default: dry run)")
    ap.add_argument("--file-date", action="store_true", help="use the file time when a file has no capture date")
    ap.add_argument("--undo", metavar="MANIFEST", help="move the files of an earlier --apply run back")
    args = ap.parse_args(argv)

    if os.geteuid() == 0:
        print("Run this as yourself, not with sudo, so the archive stays owned by you.", file=sys.stderr)
        return 2
    try:
        if args.undo:
            back, problems = undo(Path(args.undo))
            print(f"Moved {back:,} files back.")
            for p in problems:
                print("  " + p)
            print("Empty folders are left behind; remove them with: find <folder> -type d -empty -delete")
            return 1 if problems else 0
        if not args.folder:
            ap.error("give the drive copy folder, or --undo MANIFEST")

        def progress(done, total):
            print(f"\rReading metadata: {done:,} / {total:,}", end="", file=sys.stderr, flush=True)

        plan = build_plan(Path(args.folder), args.file_date, progress)
        print(file=sys.stderr)
        if not args.apply:
            print(report(plan))
            return 0
        moved, problems, manifest, leftfile = apply(plan)
        print(report(plan, applied=True))
        print()
        print(f"Moved {moved:,} files. Undo with: tools/import_sort.py --undo {manifest}")
        print(f"Left-behind list: {leftfile}")
        if problems:
            print(f"{len(problems)} files could not be moved; they are listed at the top of the left-behind list.")
            return 1
        return 0
    except SortError as exc:
        print(f"import_sort: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
