"""Find photos and videos on a card and read their capture date and camera.

Nothing here writes anything. The card is mounted read-only on the server
as an extra safeguard.
"""
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import config

DATE_TAGS = ("SubSecDateTimeOriginal", "DateTimeOriginal", "CreationDateValue", "CreateDate")
SKIP_DIRS = {".trashes", ".spotlight-v100", ".fseventsd", "system volume information"}


@dataclass
class Item:
    src: Path                 # file on the card
    kind: str                 # "photo" or "video"
    taken: datetime           # capture time, camera's local time
    subsec: str               # fraction of a second, "" if unknown
    date_from_file: bool      # True when no usable date was in the metadata
    camera: str               # short camera name used in file names
    size: int
    companions: list = field(default_factory=list)  # sidecars copied with it
    model: str = ""           # model string as found in the file ("" if none)

    @property
    def key(self) -> str:
        """Identifies a shot across card reinserts, independent of mount path."""
        stamp = self.taken.strftime("%Y%m%d%H%M%S") + (f".{self.subsec}" if self.subsec else "")
        return f"{self.model}|{stamp}|{self.src.name}|{self.size}"

    @property
    def total_size(self) -> int:
        return self.size + sum(p.stat().st_size for p in self.companions)


def camera_name(model: str, fallback: str) -> str:
    model = (model or "").strip()
    if not model:
        return fallback
    if model in config.CAMERA_NAMES:
        return config.CAMERA_NAMES[model]
    return re.sub(r"[^A-Za-z0-9]+", "", model) or fallback


def parse_date(value) -> tuple:
    """Return (datetime, subsec) from an exiftool date string, or (None, "")."""
    if not isinstance(value, str) or len(value) < 19:
        return None, ""
    try:
        dt = datetime.strptime(value[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None, ""
    # Cameras with an unset clock write dates like 2000-01-01; treat as unknown.
    if dt.year < 2001 or dt.year > datetime.now().year + 1:
        return None, ""
    m = re.match(r"\.(\d+)", value[19:])
    return dt, (m.group(1) if m else "")


SONY_XML_DATE = re.compile(r'<CreationDate\s+value="(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})')
SONY_XML_MODEL = re.compile(r'modelName="([^"]+)"')


def read_sony_xml(path: Path) -> tuple:
    """Sony clip sidecars hold the local recording time and the camera model."""
    try:
        text = path.read_text(errors="replace")[:20000]
    except OSError:
        return None, ""
    when, model = None, ""
    if m := SONY_XML_DATE.search(text):
        when, _ = parse_date(m.group(1).replace("-", ":").replace("T", " "))
    if m := SONY_XML_MODEL.search(text):
        model = m.group(1)
    return when, model


def find_media(card: Path) -> list:
    """Walk the card and return (media path, companion paths) pairs."""
    found = []
    for root, dirs, files in os.walk(card):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in SKIP_DIRS]
        by_lower = {f.lower(): f for f in files if not f.startswith(".")}
        for lower, name in sorted(by_lower.items()):
            ext = os.path.splitext(lower)[1]
            if ext not in config.PHOTO_EXTS and ext not in config.VIDEO_EXTS:
                continue
            stem = os.path.splitext(lower)[0]
            companions = []
            # Sony: C0001.MP4 has C0001M01.XML. Canon camcorder: MOV001.MOD has MOV001.MOI.
            for candidate in (stem + "m01.xml", stem + ".moi"):
                if candidate in by_lower:
                    companions.append(Path(root) / by_lower[candidate])
            found.append((Path(root) / name, companions))
    return found


def read_metadata(paths: list) -> dict:
    """Run exiftool once over all files; return {path string: tags}."""
    if not paths:
        return {}
    cmd = [
        "exiftool", "-json", "-fast2", "-q", "-q",
        "-api", "QuickTimeUTC=1",          # convert video UTC times to local time (TZ)
        "-charset", "filename=utf8",
        *[f"-{t}" for t in DATE_TAGS], "-Model",
        "-@", "-",
    ]
    proc = subprocess.run(
        cmd, input="\n".join(str(p) for p in paths), capture_output=True, text=True, timeout=1800,
    )
    # exiftool exits non-zero when a single file is unreadable, but still
    # prints JSON for the others, so parse whatever came back.
    try:
        rows = json.loads(proc.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"exiftool output could not be read: {proc.stderr.strip()[:300]}") from exc
    return {row.get("SourceFile"): row for row in rows}


def scan(card: Path) -> list:
    media = find_media(card)
    lookup = [m for m, _ in media]
    # Canon .MOD files carry no date of their own; it lives in the .MOI file.
    lookup += [c for _, comps in media for c in comps if c.suffix.lower() == ".moi"]
    meta = read_metadata(lookup)
    if (card / "SD_VIDEO").is_dir():
        layout_default = "CanonFS"
    elif (card / "PRIVATE" / "M4ROOT").is_dir():
        layout_default = "Sony"
    else:
        layout_default = "Camera"

    items = []
    for path, companions in media:
        tags = meta.get(str(path), {})
        moi = next((c for c in companions if c.suffix.lower() == ".moi"), None)
        if moi is not None:
            tags = {**meta.get(str(moi), {}), **{k: v for k, v in tags.items() if v}}
        taken, subsec, model = None, "", tags.get("Model", "")
        xml = next((c for c in companions if c.suffix.lower() == ".xml"), None)
        if xml is not None:
            taken, xml_model = read_sony_xml(xml)
            model = model or xml_model
        if taken is None:
            for tag in DATE_TAGS:
                taken, subsec = parse_date(tags.get(tag))
                if taken:
                    break
        st = path.stat()
        from_file = taken is None
        if from_file:
            taken = datetime.fromtimestamp(st.st_mtime)
        ext = path.suffix.lower()
        items.append(Item(
            src=path,
            kind="photo" if ext in config.PHOTO_EXTS else "video",
            taken=taken,
            subsec=subsec,
            date_from_file=from_file,
            camera=camera_name(model, ""),
            size=st.st_size,
            companions=companions,
            model=model,
        ))
    # Files without a model (some videos) get the card's only camera, if there is one.
    known = {i.camera for i in items if i.camera}
    fallback = next(iter(known)) if len(known) == 1 else layout_default
    for i in items:
        if not i.camera:
            i.camera = fallback
    items.sort(key=lambda i: (i.taken, i.src.name))
    return items
