"""Where each file goes and what it is called.

Photos:  inbox/2026-12-20/20261220-143205_A7III_DSC01234.ARW
Videos:  video/originals/2026/2026-12-20/20261220-143205_A7III_C0001.MP4
Sidecars keep the same prefix, so C0001M01.XML stays next to its clip.
The camera's own file name stays at the end, so it can always be traced back.
"""
from pathlib import Path

from . import config


def inbox_folder_for(day: str) -> Path:
    """Reuse an inbox folder for that day even if it was renamed, e.g. '2026-12-20 Copenhagen'."""
    if config.INBOX_DIR.is_dir():
        for entry in sorted(config.INBOX_DIR.iterdir()):
            if entry.is_dir() and (entry.name == day or entry.name.startswith(day + " ")):
                return entry
    return config.INBOX_DIR / day


def prefix(item) -> str:
    return f"{item.taken.strftime('%Y%m%d-%H%M%S')}_{item.camera}_"


def dest_folder(item) -> Path:
    day = item.taken.strftime("%Y-%m-%d")
    if item.kind == "photo":
        return inbox_folder_for(day)
    return config.VIDEO_ORIGINALS / item.taken.strftime("%Y") / day


def destinations(item) -> list:
    """(source, destination) pairs: the media file first, then its sidecars."""
    folder, pre = dest_folder(item), prefix(item)
    pairs = [(item.src, folder / (pre + item.src.name))]
    pairs += [(c, folder / (pre + c.name)) for c in item.companions]
    return pairs
