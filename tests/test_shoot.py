"""End-to-end tests for shoots: mac/shoot against tools/shoot_remote.py, and filing.

A fake ssh on the PATH runs every "remote" command on this machine, so pull and
push go through the real rsync and the real server script. Needs rsync.
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

TMP = Path(tempfile.mkdtemp(prefix="shoot-test-"))
ENV = {"STATE_DIR": str(TMP / "state"), "ARCHIVE_DIR": str(TMP / "archive"), "ARCHIVE_REQUIRE_DRIVE": "0",
       "CARD_DIR": str(TMP / "card"), "CARD_REQUIRE_MOUNT": "0"}
for k, v in ENV.items():
    os.environ.setdefault(k, v)      # test_ingest may have set these already

from ingest import config, inbox, matching, shoots  # noqa: E402

A, B = "20261218-101502_A7III_DSC01234", "20261218-101503_A7III_DSC01235"
C = "20261219-090000_A6500_DSC00001"


def load_shoot():
    loader = importlib.machinery.SourceFileLoader("shoot_cli", str(ROOT / "mac" / "shoot"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("shoot_cli", loader))
    writes, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = writes
    return module


class MatchingTests(unittest.TestCase):
    def test_variants_belong_to_their_photo(self):
        stems = {A, B}
        for name in (f"{A}.jpg", f"{A}-bw.jpg", f"{A}_edited.jpg", f"{A} (2).jpg", f"{A}.ARW.rrdata", f"{A}.xmp"):
            self.assertEqual(matching.owner(name, stems), A, name)

    def test_other_numbers_and_days_do_not_match(self):
        for name in (f"{A}5.jpg", f"{C}.jpg", "IMG_0001.jpg", ".jpg"):
            self.assertEqual(matching.owner(name, {A, B}), "", name)

    def test_clash_suffix_goes_to_the_longest_match(self):
        self.assertEqual(matching.owner(f"{A}-1.jpg", {A, f"{A}-1"}), f"{A}-1")

    def test_raw_plus_jpg_counts_once(self):
        c = matching.count([f"{A}.ARW", f"{A}.JPG", f"{B}.ARW"], [f"{A}.ARW.rrdata", f"{A}.JPG.rrdata"],
                           [f"{A}.jpg", f"{A}-bw.jpg"])
        self.assertEqual((c["photos"], c["raws"], c["edited"], c["exported"]), (3, 2, 1, 1))


class ArchiveCase(unittest.TestCase):
    def setUp(self):
        self.archive = config.ARCHIVE_DIR
        shutil.rmtree(self.archive, ignore_errors=True)
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)
        self.put("inbox/2026-12-18", {f"{A}.ARW": os.urandom(300_000), f"{B}.ARW": os.urandom(200_000)})
        self.put("inbox/2026-12-19", {f"{C}.ARW": os.urandom(100_000)})

    def put(self, folder, files):
        d = self.archive / folder
        d.mkdir(parents=True, exist_ok=True)
        for name, data in files.items():
            (d / name).write_bytes(data)
        return d


class FilingTests(ArchiveCase):
    def test_exports_follow_the_shoot_name(self):
        self.put("photos/exports/2026/2026-12-18", {f"{A}.jpg": b"jpg"})
        inbox.file_shoot("2026-12-18", "Copenhagen")
        self.assertTrue((self.archive / f"photos/exports/2026/2026-12-18 Copenhagen/{A}.jpg").exists())
        self.assertFalse((self.archive / "photos/exports/2026/2026-12-18").exists())

    def test_export_clash_stops_filing_before_anything_moves(self):
        self.put("photos/exports/2026/2026-12-18", {f"{A}.jpg": b"new"})
        old = self.put("photos/exports/2026/2026-12-18 Copenhagen", {f"{A}.jpg": b"old"})
        with self.assertRaises(inbox.FileError):
            inbox.file_shoot("2026-12-18", "Copenhagen")
        self.assertEqual((old / f"{A}.jpg").read_bytes(), b"old")
        self.assertTrue((self.archive / f"inbox/2026-12-18/{A}.ARW").exists())

    def test_another_shoot_from_the_same_day_keeps_its_exports(self):
        self.put("photos/originals/2026/2026-12-18", {"20261218-080000_LX7_P1.RW2": b"r"})
        shared = self.put("photos/exports/2026/2026-12-18", {f"{A}.jpg": b"a", "20261218-080000_LX7_P1.jpg": b"p"})
        inbox.file_shoot("2026-12-18", "Copenhagen")
        self.assertEqual([f.name for f in shared.iterdir()], ["20261218-080000_LX7_P1.jpg"])
        self.assertTrue((self.archive / f"photos/exports/2026/2026-12-18 Copenhagen/{A}.jpg").exists())

    def test_checked_out_shoot_is_not_filed_until_released(self):
        shoots.check_out(self.archive / "inbox/2026-12-18", "id1", "MacBook")
        with self.assertRaisesRegex(inbox.FileError, "checked out to MacBook"):
            inbox.file_shoot("2026-12-18", "Copenhagen")
        self.assertEqual(inbox.list_inbox()[1]["checked_out"]["by"], "MacBook")
        inbox.release("2026-12-18")
        inbox.file_shoot("2026-12-18", "Copenhagen")

    def test_damaged_marker_still_blocks_filing(self):
        (self.archive / "inbox/2026-12-18" / shoots.MARKER).write_text("{")
        with self.assertRaises(inbox.FileError):
            inbox.file_shoot("2026-12-18", "")


class RemoteTests(ArchiveCase):
    def run_remote(self, *args, **req):
        return subprocess.run([sys.executable, str(ROOT / "tools/shoot_remote.py"), *args], input=json.dumps(req),
                              capture_output=True, text=True, env={**os.environ, "ARCHIVE_DIR": str(self.archive)})

    def test_paths_outside_shoots_are_rejected(self):
        for bad in ("", "inbox", "../x", "inbox/../photos", "photos/originals/2025/2026-12-18", "/etc", "inbox/2026-12-18/.."):
            self.assertEqual(self.run_remote("release", path=bad).returncode, 1, bad)

    def test_refuses_without_the_archive_drive(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools/shoot_remote.py"), "status"], input="{}", text=True,
                           capture_output=True, env={**os.environ, "ARCHIVE_DIR": str(self.archive), "ARCHIVE_REQUIRE_DRIVE": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("not connected", r.stderr)

    def test_exports_check_renames_only_with_apply(self):
        inbox.file_shoot("2026-12-18", "Copenhagen")
        old = self.put("photos/exports/2026/2026-12-18", {f"{A}.jpg": b"a"})
        self.assertIn("mv -n", self.run_remote("exports-check").stdout)
        self.assertTrue(old.exists())
        self.run_remote("exports-check", "--apply")
        self.assertTrue((self.archive / f"photos/exports/2026/2026-12-18 Copenhagen/{A}.jpg").exists())
        self.assertIn("matches", self.run_remote("exports-check").stdout)


@unittest.skipUnless(shutil.which("rsync"), "rsync not installed")
class MacTests(ArchiveCase):
    @classmethod
    def setUpClass(cls):
        bin_dir = Path(tempfile.mkdtemp(dir=TMP))
        ssh = bin_dir / "ssh"
        # Skip options, refuse the "home" host while the flag file exists, run the rest here like sshd does.
        ssh.write_text('#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift 2; done\nhost="$1"; shift\n'
                       f'[ -e "{TMP}/offline" ] && exit 255\n'
                       f'[ "$host" = fake-home ] && [ -e "{TMP}/away" ] && exit 255\n'
                       'exec sh -c "$*"\n')
        ssh.chmod(0o755)
        cls.old_env = dict(os.environ)
        os.environ.update(PATH=f"{bin_dir}:{os.environ['PATH']}", SHOOT_HOME_HOST="fake-home", SHOOT_TS_HOST="fake-ts",
                          SHOOT_ARCHIVE=str(config.ARCHIVE_DIR), SHOOT_REPO=str(ROOT), SHOOT_WORK=str(TMP / "work"))
        cls.sh = load_shoot()
        cls.sh.RETRY_WAIT = 0
        cls.sh.SPARE = 0

    @classmethod
    def tearDownClass(cls):
        os.environ.clear()
        os.environ.update(cls.old_env)

    def setUp(self):
        super().setUp()
        self.work = self.sh.WORK
        shutil.rmtree(self.work, ignore_errors=True)
        for flag in ("away", "offline"):
            (TMP / flag).unlink(missing_ok=True)

    def run_shoot(self, *args, ok=True):
        lines, job_class = [], self.sh.Job
        out, err = tempfile.TemporaryFile("w+"), tempfile.TemporaryFile("w+")
        saved = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = out, err
        try:
            code = self.sh.main(list(args))
        finally:
            sys.stdout, sys.stderr = saved
        for f in (out, err):
            f.seek(0)
            lines.append(f.read())
            f.close()
        self.assertEqual(code == 0, ok, lines)
        return "".join(lines)

    def edit(self, day, name, data=b"edit"):
        (self.work / day / name).write_bytes(data)

    def marker(self, folder="inbox/2026-12-18"):
        return shoots.checkout_info(self.archive / folder)

    def test_several_days_there_and_back(self):
        self.run_shoot("pull", "2026-12-17..2026-12-19")
        self.assertEqual((self.work / "2026-12-18" / f"{A}.ARW").read_bytes(),
                         (self.archive / "inbox/2026-12-18" / f"{A}.ARW").read_bytes())
        self.assertTrue((self.work / "2026-12-19" / f"{C}.ARW").exists())
        self.assertTrue(self.marker())
        with self.assertRaises(inbox.FileError):
            inbox.file_shoot("2026-12-18", "Copenhagen")

        self.edit("2026-12-18", f"{A}.ARW.rrdata")
        self.edit("2026-12-18", f"exports/{A}.jpg", b"jpeg")
        self.assertIn("2 file(s) to push", self.run_shoot("list"))
        self.run_shoot("push", "--all")
        self.assertEqual((self.archive / f"inbox/2026-12-18/{A}.ARW.rrdata").read_bytes(), b"edit")
        self.assertEqual((self.archive / f"photos/exports/2026/2026-12-18/{A}.jpg").read_bytes(), b"jpeg")
        self.assertIsNone(self.marker())
        self.assertTrue(self.marker("inbox/2026-12-19"))      # nothing to push there, so still checked out
        self.assertIn("Nothing to push", self.run_shoot("push", "--all"))

        inbox.file_shoot("2026-12-18", "Copenhagen")
        self.edit("2026-12-18", f"exports/{B}.jpg", b"later")
        self.run_shoot("push", "2026-12-18")                   # finds the shoot under its new name
        done = self.archive / "photos/exports/2026/2026-12-18 Copenhagen"
        self.assertEqual(sorted(f.name for f in done.iterdir()), [f"{A}.jpg", f"{B}.jpg"])
        self.run_shoot("remove", "2026-12-18")
        self.assertFalse((self.work / "2026-12-18").exists())
        self.assertTrue((self.archive / f"photos/originals/2026/2026-12-18 Copenhagen/{A}.ARW").exists())

    def test_folder_names_with_spaces_and_old_rsync(self):
        inbox.file_shoot("2026-12-18", "New York")
        self.put("photos/exports/2026/2026-12-18 New York", {f"{A}.jpg": b"old"})
        for escape in (False, True):
            with self.subTest(escape=escape):
                self.sh._escape = escape
                if escape:
                    os.environ["RSYNC_OLD_ARGS"] = "1"        # makes a new rsync behave like the macOS one
                try:
                    self.run_shoot("pull", "2026-12-18")
                    self.assertEqual((self.work / "2026-12-18 New York" / "exports" / f"{A}.jpg").read_bytes(), b"old")
                    self.edit("2026-12-18 New York", f"{B}.ARW.rrdata", str(escape).encode())
                    self.run_shoot("push", "2026-12-18 New York")
                    self.assertEqual((self.archive / f"photos/originals/2026/2026-12-18 New York/{B}.ARW.rrdata")
                                     .read_bytes(), str(escape).encode())
                finally:
                    os.environ.pop("RSYNC_OLD_ARGS", None)
                    self.sh._escape = None
                shutil.rmtree(self.work)

    def test_export_in_the_wrong_day_is_held_back(self):
        self.run_shoot("pull", "2026-12-18")
        self.edit("2026-12-18", f"exports/{A}.jpg")
        self.edit("2026-12-18", f"exports/{C}.jpg")
        self.assertIn("held back", self.run_shoot("push", "2026-12-18", ok=False))
        done = self.archive / "photos/exports/2026/2026-12-18"
        self.assertEqual([f.name for f in done.iterdir()], [f"{A}.jpg"])
        self.assertTrue(self.marker())
        self.run_shoot("push", "2026-12-18", "--all-exports")
        self.assertTrue((done / f"{C}.jpg").exists())
        self.assertIsNone(self.marker())

    def test_newer_edit_wins_in_both_directions(self):
        server = self.archive / f"inbox/2026-12-18/{A}.ARW.rrdata"
        server.write_bytes(b"first")
        self.run_shoot("pull", "2026-12-18")
        mine = self.work / "2026-12-18" / server.name
        now = time.time()
        mine.write_bytes(b"mine, newer")
        os.utime(mine, (now + 10, now + 10))
        self.run_shoot("pull", "2026-12-18")                   # pulling again keeps the newer local edit
        self.assertEqual(mine.read_bytes(), b"mine, newer")
        server.write_bytes(b"server, newest")
        os.utime(server, (now + 60, now + 60))
        self.assertIn("newer version", self.run_shoot("push", "2026-12-18"))
        self.assertEqual(server.read_bytes(), b"server, newest")

    def test_damaged_local_photo_is_copied_again(self):
        self.run_shoot("pull", "2026-12-18")
        photo, original = self.work / "2026-12-18" / f"{A}.ARW", self.archive / f"inbox/2026-12-18/{A}.ARW"
        st = photo.stat()
        photo.write_bytes(b"x" * st.st_size)
        os.utime(photo, ns=(st.st_atime_ns, st.st_mtime_ns))   # same size and time: only the hash can tell
        self.assertIn("copying those again", self.run_shoot("pull", "2026-12-18"))
        self.assertEqual(photo.read_bytes(), original.read_bytes())

    def test_remove_refuses_while_something_is_only_here(self):
        self.run_shoot("pull", "2026-12-18")
        self.edit("2026-12-18", f"{A}.ARW.rrdata")
        self.assertIn("not removed", self.run_shoot("remove", "2026-12-18", ok=False))
        self.edit("2026-12-18", "poster.psd")
        self.run_shoot("push", "2026-12-18")
        self.assertIn("poster.psd", self.run_shoot("remove", "2026-12-18", ok=False))
        self.assertTrue((self.work / "2026-12-18" / f"{A}.ARW").exists())

    def test_another_mac_cannot_take_or_push_it(self):
        self.run_shoot("pull", "2026-12-18")
        shutil.rmtree(self.work)
        self.assertIn("already checked out", self.run_shoot("pull", "2026-12-18", ok=False))
        self.assertTrue(self.marker())

    def test_failed_pull_checks_the_shoot_back_in(self):
        real, self.sh.Job.rsync = self.sh.Job.rsync, lambda *a, **k: (_ for _ in ()).throw(self.sh.ShootError("no"))
        try:
            self.run_shoot("pull", "2026-12-18", ok=False)
        finally:
            self.sh.Job.rsync = real
        self.assertIsNone(self.marker())

    def test_refuses_when_the_mac_is_too_full(self):
        self.sh.SPARE = 10 ** 18
        try:
            self.assertIn("Not enough space", self.run_shoot("pull", "2026-12-18", ok=False))
        finally:
            self.sh.SPARE = 0
        self.assertIsNone(self.marker())

    def test_uses_tailscale_when_home_does_not_answer(self):
        (TMP / "away").touch()
        self.assertIn("home upload", self.run_shoot("pull", "2026-12-18"))
        (TMP / "offline").touch()
        self.assertIn("Cannot reach the server", self.run_shoot("push", "2026-12-18", ok=False))

    def test_page_needs_its_token_and_runs_a_pull(self):
        page = self.sh.Page()
        server = self.sh.ThreadingHTTPServer(("127.0.0.1", 0), None)
        port = server.server_address[1]
        server.RequestHandlerClass = self.sh.make_handler(page, port)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def call(path, body=None, token=page.token, host=None):
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"X-Shoot": token},
                                         data=json.dumps(body).encode() if body is not None else None)
            if host:
                req.add_header("Host", host)
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())

        def wait(test):
            for _ in range(200):
                state = call("/api/state")
                if test(state):
                    return state
                time.sleep(0.05)
            self.fail(f"timed out: {state}")
        try:
            for kw in ({"token": "wrong"}, {"host": "evil.example"}):
                with self.assertRaises(urllib.error.HTTPError):
                    call("/api/state", **kw)
            call("/api/refresh", {})
            wait(lambda s: len(s["shoots"]) == 2 and not s["loading"])
            call("/api/pull", {"paths": ["inbox/2026-12-18", "inbox/2026-12-19"]})
            state = wait(lambda s: s["job"]["status"] == "done" and not s["loading"] and all(r["local"] for r in s["shoots"]))
            self.assertTrue(all(r["mine"] for r in state["shoots"]))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
