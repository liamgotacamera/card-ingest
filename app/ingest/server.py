"""The web page and its small JSON API. Standard library only.

GET  /                  the page
GET  /api/state         card contents, copy progress, inbox
POST /api/rescan        read the card again
POST /api/copy          copy everything not yet copied
POST /api/eject         unmount the card (done by the host, see host/)
POST /api/file          {"folder": "2026-12-20", "name": "Copenhagen"}
POST /api/release       {"folder": "2026-12-20"}  forget that a shoot is checked out
"""
import json
import os
import shutil
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config, copier, db, guard, inbox, scanner, shoots

STATIC = Path(__file__).parent / "static"


class Card:
    """Watches the card folder and keeps the last scan in memory."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items = []
        self.fingerprint = None
        self.scanning = False
        self.error = ""
        self.scanned_at = None
        self.eject_requested = False
        self.wake = threading.Event()

    def present(self) -> bool:
        d = config.CARD_DIR
        try:
            if config.CARD_REQUIRE_MOUNT:
                return os.path.ismount(d)
            return d.is_dir() and any(d.iterdir())
        except OSError:
            return False

    def _fingerprint(self):
        st = os.stat(config.CARD_DIR)
        if not config.CARD_REQUIRE_MOUNT:
            # A test folder shares a drive with other files; use Rescan instead.
            return (st.st_dev, st.st_ino)
        vfs = os.statvfs(config.CARD_DIR)
        return (st.st_dev, vfs.f_blocks, vfs.f_bfree)

    def watch(self):
        while True:
            try:
                if self.present():
                    fp = self._fingerprint()
                    if fp != self.fingerprint:
                        self.rescan(fp)
                else:
                    with self.lock:
                        if self.fingerprint is not None or self.items:
                            self.items, self.fingerprint, self.error = [], None, ""
                        self.eject_requested = False
            except Exception as exc:
                with self.lock:
                    self.error = f"Could not read the card: {exc}"
            self.wake.wait(2)
            self.wake.clear()

    def rescan(self, fp=None):
        with self.lock:
            self.scanning, self.error = True, ""
        try:
            items = scanner.scan(config.CARD_DIR)
            with self.lock:
                self.items = items
                self.fingerprint = fp or self._fingerprint()
                self.scanned_at = time.time()
        except Exception as exc:
            with self.lock:
                self.items, self.error = [], f"Could not read the card: {exc}"
                self.fingerprint = fp
        finally:
            with self.lock:
                self.scanning = False

    def summary(self) -> dict:
        with self.lock:
            items = list(self.items)
            info = {
                "present": self.present(),
                "scanning": self.scanning,
                "error": self.error,
                "eject_requested": self.eject_requested,
            }
        done = db.copied_keys(i.key for i in items)
        days = {}
        for i in items:
            d = days.setdefault(i.taken.strftime("%Y-%m-%d"), {
                "day": i.taken.strftime("%Y-%m-%d"), "weekday": i.taken.strftime("%A"),
                "photos": 0, "videos": 0, "new": 0, "copied": 0, "new_bytes": 0, "guessed_dates": 0,
            })
            d["photos" if i.kind == "photo" else "videos"] += 1
            if i.key in done:
                d["copied"] += 1
            else:
                d["new"] += 1
                d["new_bytes"] += i.total_size
            d["guessed_dates"] += i.date_from_file
        info["days"] = sorted(days.values(), key=lambda d: d["day"], reverse=True)
        info["cameras"] = sorted({i.camera for i in items})
        info["new_files"] = sum(d["new"] for d in info["days"])
        info["new_bytes"] = sum(d["new_bytes"] for d in info["days"])
        return info

    def new_items(self) -> list:
        with self.lock:
            items = list(self.items)
        done = db.copied_keys(i.key for i in items)
        return [i for i in items if i.key not in done]


CARD = Card()
JOB = copier.CopyJob()


def rescan_immich():
    note = copier.trigger_immich_scan()
    if note:
        print(note, flush=True)


def state() -> dict:
    try:
        free = shutil.disk_usage(config.ARCHIVE_DIR).free
    except OSError:
        free = None
    try:
        backup = datetime.fromtimestamp(config.BACKUP_STAMP.stat().st_mtime).isoformat(timespec="minutes")
    except OSError:
        backup = None
    return {
        "card": CARD.summary(),
        "job": JOB.snapshot(),
        "inbox": inbox.list_inbox(),
        "archive_free": free,
        "archive_problem": guard.archive_problem(),
        "last_backup": backup,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "card-ingest"

    def log_message(self, fmt, *args):
        if not self.path.startswith("/api/state"):
            super().log_message(fmt, *args)

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data):
        self._send(code, json.dumps(data).encode(), "application/json")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/state":
            self._json(200, state())
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):
        # Only the page's own script sends this header, so another website
        # open in the browser cannot trigger actions here.
        if self.headers.get("X-Ingest") != "1":
            return self._json(403, {"error": "Missing X-Ingest header"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except json.JSONDecodeError:
            return self._json(400, {"error": "Body is not JSON"})

        if self.path == "/api/rescan":
            if not CARD.present():
                return self._json(409, {"error": "No card is inserted"})
            threading.Thread(target=CARD.rescan, daemon=True).start()
            return self._json(200, {"ok": True})

        if self.path == "/api/copy":
            if not CARD.present():
                return self._json(409, {"error": "No card is inserted"})
            problem = guard.archive_problem()
            if problem:
                return self._json(409, {"error": problem})
            items = CARD.new_items()
            if not items:
                return self._json(409, {"error": "Everything on this card is already copied"})
            try:
                JOB.start(items)
            except copier.CopyError as exc:
                return self._json(409, {"error": str(exc)})
            return self._json(200, {"ok": True, "files": len(items)})

        if self.path == "/api/eject":
            if JOB.running:
                return self._json(409, {"error": "Wait for the copy to finish before ejecting"})
            if not config.CARD_REQUIRE_MOUNT:
                return self._json(409, {"error": "Test mode: there is no real card to eject"})
            config.STATE_DIR.mkdir(parents=True, exist_ok=True)
            config.EJECT_REQUEST.write_text(str(time.time()))
            with CARD.lock:
                CARD.eject_requested = True
            return self._json(200, {"ok": True})

        if self.path == "/api/file":
            try:
                target = inbox.file_shoot(body.get("folder", ""), body.get("name", ""))
            except (inbox.FileError, OSError) as exc:
                return self._json(409, {"error": str(exc)})
            if shoots.exports_dir(Path(target).name).is_dir():
                # Its exports may have moved to the shoot's new name.
                threading.Thread(target=rescan_immich, daemon=True).start()
            return self._json(200, {"ok": True, "path": target})

        if self.path == "/api/release":
            try:
                inbox.release(body.get("folder", ""))
            except (inbox.FileError, OSError) as exc:
                return self._json(409, {"error": str(exc)})
            return self._json(200, {"ok": True})

        return self._json(404, {"error": "Not found"})


def main():
    threading.Thread(target=CARD.watch, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", config.PORT), Handler)
    print(f"card-ingest listening on port {config.PORT}; card folder {config.CARD_DIR}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
