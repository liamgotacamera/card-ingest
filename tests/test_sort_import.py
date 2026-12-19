"""Tests for tools/import_sort.py: filing an old drive's copy without losing or overwriting anything.

Run from the repo root:  python3 -m unittest discover -s tests   (needs exiftool)
"""
import base64
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="sort-test-"))
os.environ.setdefault("ARCHIVE_REQUIRE_DRIVE", "0")
os.environ.setdefault("STATE_DIR", str(TMP / "state"))

spec = importlib.util.spec_from_file_location("import_sort", ROOT / "tools" / "import_sort.py")
import_sort = importlib.util.module_from_spec(spec)
spec.loader.exec_module(import_sort)
config = import_sort.config

TINY = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABALDA4MChAODQ4SERATGCgaGBYWGDEjJR0oOjM9PDkzODdASFxOQERXRTc4UG1RV19iZ2hn"
    "Pk1xeXBkeFxlZ2P/2wBDARESEhgVGC8aGi9jQjhCY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2NjY2Nj"
    "Y2P/wAARCAAIAAgDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQID"
    "AAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlq"
    "c3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3"
    "+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEI"
    "FEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImK"
    "kpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwCS"
    "iiitjE//2Q==")


def photo(path: Path, when=None, model=None, make=None, software=None, salt=b"") -> Path:
    """A tiny JPEG with the given metadata (also used as a stand-in RAW)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    work = path.with_name(".tmp-" + path.stem + ".jpg")   # exiftool writes by file type; RAWs are stand-ins
    work.write_bytes(TINY)
    args = []
    if when:
        args.append(f"-DateTimeOriginal={when}")
    if model:
        args.append(f"-Model={model}")
    if make:
        args.append(f"-Make={make}")
    if software:
        args.append(f"-Software={software}")
    if salt:
        args.append(f"-ImageDescription={salt.decode()}")
    if args:
        subprocess.run(["exiftool", "-q", "-overwrite_original", *args, str(work)], check=True)
    work.rename(path)
    return path


@unittest.skipUnless(shutil.which("exiftool"), "exiftool not installed")
class SortTests(unittest.TestCase):
    def setUp(self):
        self.archive = Path(tempfile.mkdtemp(dir=TMP))
        self.drive = self.archive / "import" / "t7-2tb"
        d = self.drive
        # Sony RAW + JPG pair with a Lightroom XMP, and a second camera reusing the number.
        photo(d / "DCIM/100MSDCF/DSC01234.ARW", "2021:06:03 14:22:10", "ILCE-7M3", "SONY")
        photo(d / "DCIM/100MSDCF/DSC01234.JPG", "2021:06:03 14:22:10", "ILCE-7M3", "SONY", salt=b"jpg")
        (d / "DCIM/100MSDCF/DSC01234.xmp").write_text("<x:xmpmeta/>")
        photo(d / "DCIM/101MSDCF/DSC01234.ARW", "2021:06:03 14:22:10", "ILCE-7RM2", "SONY", salt=b"r2")
        # An export from Lightroom.
        photo(d / "Exports/Holiday-1.jpg", "2021:06:03 14:22:10", "ILCE-7M3", "SONY",
              "Adobe Photoshop Lightroom Classic 13.0 (Macintosh)", salt=b"export")
        # iPhone photo.
        photo(d / "Phone/IMG_0001.JPG", "2022:01:02 10:00:00", "iPhone 13 mini", "Apple")
        # Sony clip with its XML.
        clip = d / "PRIVATE/M4ROOT/CLIP/C0001.MP4"
        clip.parent.mkdir(parents=True)
        clip.write_bytes(os.urandom(5000))
        (d / "PRIVATE/M4ROOT/CLIP/C0001M01.XML").write_text(
            '<?xml version="1.0"?><NonRealTimeMeta><CreationDate value="2021-06-03T15:02:11+02:00"/>'
            '<Device manufacturer="Sony" modelName="ILCE-7M3"/></NonRealTimeMeta>')
        thumb = d / "PRIVATE/M4ROOT/THMBNL/C0001T01.JPG"
        thumb.parent.mkdir(parents=True)
        thumb.write_bytes(TINY)
        # Things that stay for review.
        photo(d / "Misc/screenshot.jpg")                                    # no camera, no date
        photo(d / "Misc/nodate.jpg", model="ILCE-6500", make="SONY")        # camera, no date
        (d / "Misc/receipt.pdf").write_bytes(b"%PDF-1.4")
        (d / "Misc/orphan.xmp").write_text("<x:xmpmeta/>")
        (d / ".DS_Store").write_bytes(b"junk")

    def plan(self, **kw):
        return import_sort.build_plan(self.drive, **kw)

    def dests(self, plan):
        return {str(s.relative_to(self.drive)): str(t.relative_to(self.archive)) for s, t in plan.moves}

    def left(self, plan):
        return {str(p.relative_to(self.drive)): r for p, r in plan.left}

    def test_dry_run_plans_card_names_and_moves_nothing(self):
        before = sorted(p for p in self.drive.rglob("*"))
        plan = self.plan()
        d = self.dests(plan)
        day = "photos/originals/2021/2021-06-03/"
        self.assertEqual(d["DCIM/100MSDCF/DSC01234.ARW"], day + "20210603-142210_A7III_DSC01234.ARW")
        self.assertEqual(d["DCIM/100MSDCF/DSC01234.xmp"], day + "20210603-142210_A7III_DSC01234.xmp")
        self.assertEqual(d["DCIM/100MSDCF/DSC01234.JPG"], day + "20210603-142210_A7III_DSC01234.JPG")
        self.assertEqual(d["DCIM/101MSDCF/DSC01234.ARW"], day + "20210603-142210_A7RII_DSC01234.ARW")
        self.assertEqual(d["Exports/Holiday-1.jpg"],
                         "photos/exports/2021/2021-06-03/20210603-142210_A7III_Holiday-1.jpg")
        self.assertEqual(d["Phone/IMG_0001.JPG"], "import/_phone/t7-2tb/Phone/IMG_0001.JPG")
        self.assertEqual(d["PRIVATE/M4ROOT/CLIP/C0001.MP4"],
                         "video/originals/2021/2021-06-03/20210603-150211_A7III_C0001.MP4")
        self.assertEqual(d["PRIVATE/M4ROOT/CLIP/C0001M01.XML"],
                         "video/originals/2021/2021-06-03/20210603-150211_A7III_C0001M01.XML")
        self.assertEqual(sorted(p for p in self.drive.rglob("*")), before)
        self.assertFalse((self.archive / "photos").exists())
        self.assertIn("Dry run", import_sort.report(plan))

    def test_things_left_for_review(self):
        left = self.left(self.plan())
        self.assertIn("no camera info", left["Misc/screenshot.jpg"])
        self.assertIn("no capture date", left["Misc/nodate.jpg"])
        self.assertEqual(left["Misc/receipt.pdf"], "not a photo or video")
        self.assertEqual(left["Misc/orphan.xmp"], "sidecar without its photo or clip")
        self.assertIn("thumbnail", left["PRIVATE/M4ROOT/THMBNL/C0001T01.JPG"])
        self.assertNotIn(".DS_Store", left)

    def test_file_date_files_undated_camera_photos(self):
        os.utime(self.drive / "Misc/nodate.jpg", (1_600_000_000, 1_600_000_000))
        d = self.dests(self.plan(file_date=True))
        self.assertTrue(d["Misc/nodate.jpg"].startswith("photos/originals/2020/2020-09-13/"))
        self.assertIn("_A6500_nodate.jpg", d["Misc/nodate.jpg"])

    def test_apply_then_undo_puts_everything_back(self):
        originals = {p: p.read_bytes() for p in self.drive.rglob("*") if p.is_file()}
        moved, problems, manifest, leftfile = import_sort.apply(self.plan())
        self.assertEqual(problems, [])
        self.assertEqual(moved, 8)
        self.assertTrue((self.archive / "photos/originals/2021/2021-06-03/20210603-142210_A7III_DSC01234.ARW").is_file())
        self.assertFalse((self.drive / "DCIM/100MSDCF/DSC01234.ARW").exists())
        self.assertIn("Misc/receipt.pdf", leftfile.read_text())
        back, problems = import_sort.undo(manifest)
        self.assertEqual((back, problems), (8, []))
        for p, data in originals.items():
            self.assertEqual(p.read_bytes(), data)

    def test_same_file_already_filed_is_a_duplicate(self):
        import_sort.apply(self.plan())
        second = self.archive / "import" / "t7-1tb"
        photo(second / "DSC01234.ARW", "2021:06:03 14:22:10", "ILCE-7M3", "SONY")   # identical bytes
        plan = import_sort.build_plan(second)
        self.assertEqual(plan.moves, [])
        reasons = [r for _, r in plan.left]
        self.assertEqual(reasons, ["duplicate of photos/originals/2021/2021-06-03/20210603-142210_A7III_DSC01234.ARW"])

    def test_different_file_with_the_same_name_is_never_overwritten(self):
        import_sort.apply(self.plan())
        second = self.archive / "import" / "t7-1tb"
        photo(second / "DSC01234.ARW", "2021:06:03 14:22:10", "ILCE-7M3", "SONY", salt=b"other")
        (second / "DSC01234.xmp").write_text("<other/>")
        d = {s.name: t.name for s, t in import_sort.build_plan(second).moves}
        self.assertEqual(d["DSC01234.ARW"], "20210603-142210_A7III-1_DSC01234.ARW")
        self.assertEqual(d["DSC01234.xmp"], "20210603-142210_A7III-1_DSC01234.xmp")   # stays paired

    def test_named_shoot_folder_for_the_day_is_reused(self):
        named = self.archive / "photos/originals/2021/2021-06-03 Bornholm"
        named.mkdir(parents=True)
        d = self.dests(self.plan())
        self.assertTrue(d["DCIM/100MSDCF/DSC01234.ARW"].startswith("photos/originals/2021/2021-06-03 Bornholm/"))

    def test_prores_conversions_go_to_converted(self):
        mov = self.drive / "Canon/MOV001.mov"
        mov.parent.mkdir(parents=True)
        mov.write_bytes(os.urandom(1000))
        real = import_sort.read_metadata

        def fake(paths, embedded=False, progress=None):
            meta = real(paths, embedded, progress)
            meta[str(mov)] = {"SourceFile": str(mov), "CompressorID": "apcn", "CreateDate": "2009:07:01 12:00:00"}
            return meta
        import_sort.read_metadata = fake
        try:
            d = self.dests(self.plan())
        finally:
            import_sort.read_metadata = real
        self.assertTrue(d["Canon/MOV001.mov"].startswith("video/converted/2009/2009-07-01/"))

    def test_only_drive_copies_in_the_import_folder_are_accepted(self):
        for bad in (self.archive, self.archive / "photos", self.archive / "import" / "_phone"):
            bad.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(import_sort.SortError):
                import_sort.build_plan(bad)

    def test_apply_refuses_without_the_drive_marker(self):
        saved = config.ARCHIVE_REQUIRE_DRIVE
        config.ARCHIVE_REQUIRE_DRIVE = True
        try:
            with self.assertRaises(import_sort.SortError):
                import_sort.apply(self.plan())
        finally:
            config.ARCHIVE_REQUIRE_DRIVE = saved
        self.assertTrue((self.drive / "DCIM/100MSDCF/DSC01234.ARW").exists())


if __name__ == "__main__":
    unittest.main()
