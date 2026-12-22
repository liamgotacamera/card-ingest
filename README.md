# card-ingest

Copy SD cards into the home archive from a web page.

Put a card in the Mac mini's USB card reader, open `http://192.168.0.127:8090` on the MacBook, and click **Copy new files**. Each photo goes to the inbox and each video goes to the archive. Every file is renamed by capture time and camera and checked against the card before it counts as copied. When you have edited a shoot in RapidRAW, **File to archive** moves it into `photos/originals`.

## Where files go

```
ARCHIVE_DIR/
  inbox/2026-12-20/                          photos waiting to be edited (RapidRAW works here)
  photos/originals/2026/2026-12-20 Name/     filed shoots: RAW + JPG + .rrdata sidecars
  photos/exports/2026/2026-12-20 Name/       finished JPGs
  video/originals/2026/2026-12-20/           videos with their sidecars (.XML, .MOI)
```

Files are named `20261220-143205_A7III_DSC01234.ARW`. That's the capture time, then the camera, then the camera's own name. Because the camera is in the name, the A7 III, A7R II and A6500 can all use `DSC0xxxx` without clashing. Sony clips keep their `M01.XML` and Canon `.MOD` files keep their `.MOI`, both with the same prefix.

Immich indexes `photos/exports` and `video/originals` only. Phone photos go to Immich's own library.

## How it keeps files safe

- **It never writes to the SSD by mistake.** Copying and filing stop unless the archive has the marker file `.card-ingest-archive` and sits on a different drive from `/var/lib/card-ingest`. If the 8TB drive isn't mounted, the page says so and the buttons are disabled.
- **The card is never written to.** The host mounts it read-only, and the container sees it read-only too. Format cards in the camera.
- **Every file is checked.** The app copies to a hidden `.part` file, flushes it to disk, reads it back from the disk and compares SHA-256 hashes. Only then does it get its real name. A copy that fails the check is removed and reported.
- **Nothing is overwritten.** A different file with the same name gets a `-1` suffix. Filing refuses to merge if names clash.
- **Re-inserting a card is safe.** The page remembers what was copied in `STATE_DIR/ingest.db`, so it shows those files as copied, even after they were filed.
- **The page shows when it's safe to format.** It marks a shoot "In the off-site backup" once the nightly backup has run after the files arrived. For this to work, the backup script must run `touch /var/lib/card-ingest/last-backup` after each successful run.

## Try it now, before the hardware arrives

On the Mac mini:

```bash
sudo apt install libimage-exiftool-perl          # for the fake card and the tests
python3 -m unittest discover -s tests            # needs rsync too
dev/make-fake-card.sh /tmp/fake-card             # or: dev/make-fake-card.sh /tmp/fake-card /srv/media-test
sudo mkdir -p /media/ingest /var/lib/card-ingest && sudo chown $USER /var/lib/card-ingest
cp .env.example .env                             # set ARCHIVE_DIR=/srv/archive-test for now
docker compose -f compose.yaml -f compose.test.yaml up --build
```

Then open `http://192.168.0.127:8090` on the MacBook. To start over, delete `/srv/archive-test` and `/var/lib/card-ingest/ingest.db`.

## Install for real (once the card reader and 8TB drive are in)

0. Mount the 8TB drive at `/srv/archive` by UUID with `nofail` in `/etc/fstab`. Lock the bare mount point before mounting, then mark the drive:
   ```bash
   sudo mkdir -p /srv/archive && sudo chattr +i /srv/archive   # while NOT mounted: nothing can be written into the empty folder
   sudo mount /srv/archive
   sudo touch /srv/archive/.card-ingest-archive                 # on the drive itself
   sudo mkdir -p /srv/archive/{inbox,photos/originals,photos/exports,video/originals}
   sudo chown -R $USER: /srv/archive
   ```
1. Plug in the card reader with a card in it, then find its IDs:
   ```bash
   lsblk -o NAME,SIZE,FSTYPE,MODEL
   udevadm info --query=property /dev/sdX1 | grep -E 'ID_VENDOR_ID|ID_MODEL_ID'
   ```
2. Run `sudo host/install.sh VENDOR_ID MODEL_ID`. This installs the udev rule that mounts cards read-only at `/media/ingest/card`, plus the systemd units behind the Eject button.
3. Pull the card out, put it back in, and check that `findmnt /media/ingest/card` shows it mounted with `ro`.
4. Set `ARCHIVE_DIR` in `.env` to the real archive and run `docker compose up -d --build`.

The rule matches only that reader's IDs, so it never touches the 8TB drive or the T7s. The installer refuses IDs that belong to a mounted drive. The Mac mini's built-in SD slot doesn't work under Linux, so use a USB reader.

## Editing

**At home:** connect to the Samba share in Finder, open `inbox` in RapidRAW, and pin it. Use the Unedited filter to see what's left. Export into `photos/exports/YEAR/<the inbox folder's name>/`, for example `photos/exports/2026/2026-12-20/`. **File to archive** gives the exports the shoot's name along with the originals.

**Away from home:** check the days out to the MacBook, edit there, and push the edits back.

```bash
ln -s "$PWD/mac/shoot" /usr/local/bin/shoot   # once, from the MacBook's checkout of this repo (sudo if asked)
shoot ui                                      # the page: tick days, Pull, Push
```

The same from the command line:

```bash
shoot list                                    # what is on the server and on this Mac
shoot pull 2026-12-18..2026-12-20             # or single days, separated by spaces
shoot push 2026-12-18                         # or: shoot push --all
shoot remove 2026-12-18                       # frees the space, once the server has every file
```

Pulled days are in `~/Pictures/shoots/<day>/` (or `SHOOT_WORK`). Export into the `exports` folder inside the day. Keep the original file name at the start of each export: that is how exports are counted and matched to their RAW, so `..._DSC01234.jpg` and `..._DSC01234-bw.jpg` both belong to `..._DSC01234.ARW`.

- **A pulled day is checked out.** The card page shows who has it, and won't file it until it is pushed. If a checkout is stale, use Release there.
- **Every copy is checked by SHA-256,** in both directions. A dropped connection is retried, and running the same pull again continues it.
- **Nothing on the server is deleted.** Push sends only sidecars and exports, and a newer edit on either side is kept.
- **Misplaced exports are held back.** An export that matches no photo in its day is reported and not sent, in case it was exported into the wrong day.
- **Immich is asked to rescan** after a push with exports, using the key in the server's `.env`.

Exports that were made before filing also renamed them can still have a date-only folder. On the server, `tools/shoot_remote.py exports-check` lists them, and `--apply` renames them. Immich sees renamed files as new ones, so file a shoot before adding its photos to albums or favourites.

## Importing old drives (T7s, SanDisk)

Copy each drive verbatim into `ARCHIVE_DIR/import/<drive>/` and verify it first (see the planning doc). Then, from `/opt/stacks/card-ingest`, as yourself (not sudo):

```bash
tools/import_sort.py /srv/archive/import/t7-2tb            # dry run: the plan, samples, and what stays behind
tools/import_sort.py /srv/archive/import/t7-2tb --apply    # move the files
tools/import_sort.py --undo /srv/archive/import/_manifests/t7-2tb-<time>.csv
```

It files RAWs and camera JPGs into `photos/originals`, edited JPGs into `photos/exports`, camera clips into `video/originals`, ProRes conversions into `video/converted`, and iPhone files into `import/_phone/<drive>/` for the Immich CLI. Names and camera labels match card copies, so a file that is already in the archive shows up as a duplicate. It only renames files within the 8TB drive, never overwrites, refuses to run unless the archive drive is mounted, and writes a manifest for `--undo`. Files with no date, no camera info, PDFs and other leftovers stay where they are and are listed in `import/_manifests/<drive>-<time>-left-behind.txt`. Add `--file-date` to date undated camera files by their file time.

## Updating

```bash
cd /opt/stacks/card-ingest && git pull
python3 -m unittest discover -s tests && docker compose up -d --build
```

Do it while no copy is running, because it restarts the page. `mac/shoot` uses `tools/shoot_remote.py` from the server's checkout, so update both sides together.

## Not done yet

- Copying a card straight to the MacBook while travelling, with the same file names.
- Thumbnails on the card page. Sony RAWs carry an embedded JPEG that exiftool can extract.
- Converting Canon `.MOD` files automatically (convertCanonFiles.py).
- A Home Assistant notification when a copy finishes.
