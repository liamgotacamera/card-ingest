"""Tests for the parts that must never lose or overwrite a file.

Run from the repo root:  python3 -m unittest discover -s tests
(the card scan test needs exiftool installed)
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

TMP = Path(tempfile.mkdtemp(prefix="ingest-test-"))
os.environ.update(
    ARCHIVE_DIR=str(TMP / "archive"), STATE_DIR=str(TMP / "state"),
    CARD_DIR=str(TMP / "card"), CARD_REQUIRE_MOUNT="0", ARCHIVE_REQUIRE_DRIVE="0",
)

from ingest import config, copier, guard, inbox, scanner  # noqa: E402


class CopyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.src = self.dir / "DSC01234.ARW"
        self.src.write_bytes(os.urandom(100_000))

    def test_copy_is_identical_and_leaves_no_part_file(self):
        dest = self.dir / "out" / "a.ARW"
        final, digest = copier.copy_verified(self.src, dest)
        self.assertEqual(final, dest)
        self.assertEqual(dest.read_bytes(), self.src.read_bytes())
        self.assertEqual(list(dest.parent.glob(".*.part")), [])

    def test_same_file_already_there_is_kept(self):
        dest = self.dir / "a.ARW"
        shutil.copy(self.src, dest)
        final, _ = copier.copy_verified(self.src, dest)
        self.assertEqual(final, dest)
        self.assertEqual(len(list(self.dir.glob("a*.ARW"))), 1)

    def test_different_file_with_same_name_is_never_overwritten(self):
        dest = self.dir / "a.ARW"
        dest.write_bytes(b"something else")
        final, _ = copier.copy_verified(self.src, dest)
        self.assertEqual(final.name, "a-1.ARW")
        self.assertEqual(dest.read_bytes(), b"something else")

    def test_bad_copy_is_detected_and_removed(self):
        real = copier._sha256_of

        def corrupt(path):
            return "0" * 64  # read-back never matches
        copier._sha256_of = corrupt
        try:
            with self.assertRaises(copier.CopyError):
                copier.copy_verified(self.src, self.dir / "b.ARW")
        finally:
            copier._sha256_of = real
        self.assertFalse((self.dir / "b.ARW").exists())
        self.assertEqual(list(self.dir.glob(".*.part")), [])


class InboxTests(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(TMP / "archive", ignore_errors=True)
        self.day = Path(os.environ["ARCHIVE_DIR"]) / "inbox" / "2026-12-20"
        self.day.mkdir(parents=True)
        (self.day / "x_DSC1.ARW").write_bytes(b"1")

    def test_filing_moves_and_names(self):
        target = Path(inbox.file_shoot("2026-12-20", "Copenhagen"))
        self.assertEqual(target.name, "2026-12-20 Copenhagen")
        self.assertTrue((target / "x_DSC1.ARW").exists())
        self.assertFalse(self.day.exists())

    def test_filing_refuses_to_overwrite(self):
        target = Path(inbox.file_shoot("2026-12-20", "Trip"))
        self.day.mkdir()
        (self.day / "x_DSC1.ARW").write_bytes(b"2")
        with self.assertRaises(inbox.FileError):
            inbox.file_shoot("2026-12-20", "Trip")
        self.assertEqual((target / "x_DSC1.ARW").read_bytes(), b"1")

    def test_paths_outside_the_inbox_are_rejected(self):
        for bad in ("../photos", "2026-12-20/../../x", ""):
            with self.assertRaises(inbox.FileError):
                inbox.file_shoot(bad, "")


class ArchiveDriveGuardTests(unittest.TestCase):
    """With the drive check on, nothing is written to a bare folder on the SSD."""

    def setUp(self):
        self.saved = (config.ARCHIVE_REQUIRE_DRIVE, config.ARCHIVE_DIR)
        config.ARCHIVE_REQUIRE_DRIVE = True
        config.ARCHIVE_DIR = Path(tempfile.mkdtemp(dir=TMP))   # same disk as STATE_DIR
        config.STATE_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        config.ARCHIVE_REQUIRE_DRIVE, config.ARCHIVE_DIR = self.saved

    def test_missing_marker_blocks_writing(self):
        self.assertIn("not connected", guard.archive_problem())

    def test_marker_on_the_system_drive_is_not_enough(self):
        (config.ARCHIVE_DIR / guard.MARKER_NAME).touch()
        self.assertIn("same drive", guard.archive_problem())

    def test_real_drive_with_marker_is_accepted(self):
        other = Path("/dev/shm")
        if not other.is_dir() or os.stat(other).st_dev == os.stat(config.STATE_DIR).st_dev:
            self.skipTest("no second filesystem to stand in for the 8TB drive")
        config.ARCHIVE_DIR = Path(tempfile.mkdtemp(dir=other))
        (config.ARCHIVE_DIR / guard.MARKER_NAME).touch()
        self.assertEqual(guard.archive_problem(), "")
        shutil.rmtree(config.ARCHIVE_DIR)

    def test_copy_job_refuses_and_writes_nothing(self):
        src = config.ARCHIVE_DIR.parent / "guard-src.ARW"
        src.write_bytes(b"x" * 10)
        item = scanner.Item(src=src, kind="photo", taken=__import__("datetime").datetime(2026, 12, 20, 14, 0),
                            subsec="", date_from_file=False, camera="A7III", size=10)
        job = copier.CopyJob()
        job.start([item])
        for _ in range(50):
            if not job.running:
                break
            __import__("time").sleep(0.05)
        state = job.snapshot()
        self.assertEqual(state["status"], "error")
        self.assertEqual(list(config.ARCHIVE_DIR.rglob("*")), [])

    def test_filing_refuses(self):
        with self.assertRaises(inbox.FileError):
            inbox.file_shoot("2026-12-20", "Trip")


@unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
class CardScanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.card = TMP / "fake-card"
        subprocess.run([str(ROOT / "dev" / "make-fake-card.sh"), str(cls.card)], check=True, capture_output=True)
        cls.items = scanner.scan(cls.card)

    def test_finds_everything(self):
        self.assertEqual(sum(i.kind == "photo" for i in self.items), 18)
        self.assertEqual(sum(i.kind == "video" for i in self.items), 1)

    def test_clip_takes_date_and_camera_from_xml_and_keeps_sidecar(self):
        clip = next(i for i in self.items if i.kind == "video")
        self.assertEqual(clip.taken.strftime("%Y-%m-%d %H:%M:%S"), "2026-12-20 15:02:11")
        self.assertEqual(clip.camera, "A7III")
        self.assertEqual([c.name for c in clip.companions], ["C0001M01.XML"])

    def test_same_file_names_from_two_cameras_get_different_keys(self):
        names = [i for i in self.items if i.src.name == "DSC01001.ARW"]
        self.assertEqual(len(names), 2)
        self.assertNotEqual(names[0].key, names[1].key)


if __name__ == "__main__":
    unittest.main()
