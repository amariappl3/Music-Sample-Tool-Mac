"""tests/test_14_interrupts.py: an interrupted download leaves the library as it was. No network.

Each check names what it guards against. Covers:
  1. a retag cut short (Ctrl-C, or a timeout) removes its temporary copy and leaves the song alone;
  2. Ctrl-C at the metadata prompt after a fresh download removes the new file, its index
     entry and the folders the move created;
  3. Ctrl-C at that prompt after a Replace puts the old file back from its backup and
     restores the old index entry;
  4. option 4 ("Replace") at the prompt undoes the download, downloads again and keeps the result;
  5. the startup sweep removes unfinished folders and retag copies only when they are old
     enough, puts back an old backup whose file is missing, deletes one whose file is back,
     and never follows or removes a link.

SAFE ON YOUR OWN MACHINE: it runs in a throw-away HOME and library folders under a temporary
folder; it never touches your real library.

Run: python tests/test_14_interrupts.py   (as your normal account; prints PASS/FAIL; exit 1 on a failure)
"""
import importlib
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

if os.name != "posix":
    print("SKIP: these checks use POSIX file behaviour (links, modes)")
    sys.exit(0)
if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root (root ignores file permissions)")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="t14-int-"))
(ROOT / "home").mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
for key in [k for k in os.environ if k.startswith(("YTMUSIC_", "MPV_", "XDG_"))]:
    del os.environ[key]
os.environ.update(HOME=str(ROOT / "home"), XDG_RUNTIME_DIR=str(RUN), YTMUSIC_NO_PREFETCH="1")
sys.path.insert(0, str(PROJECT))
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


tagging = importlib.import_module("ytmusic_cli.tagging")
download = importlib.import_module("ytmusic_cli.download")
library_moves = importlib.import_module("ytmusic_cli.library_moves")
download_types = importlib.import_module("ytmusic_cli.download_types")
storage = importlib.import_module("ytmusic_cli.storage")

VID = "AAAAAAAAAAA"
OLD_TIME = time.time() - 7 * 3600   # older than the 6-hour sweep limit


@contextmanager
def patched(module, **replacements):
    """Replace module attributes for one block, then put them back, even after an error."""
    saved = {name: getattr(module, name) for name in replacements}
    for name, value in replacements.items():
        setattr(module, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(module, name, value)


def make_task(library_root: Path, *, skip_existing: bool = True) -> "download.TrackTask":
    """One track, as the download command builds it (AcoustID check on).

    skip_existing=False is --no-skip-existing: a track already in the library goes straight to
    the replace step, without the "already downloaded" question first.
    """
    return download_types.TrackTask(
        video_id=VID, url=f"https://music.youtube.com/watch?v={VID}", title="Around the World",
        artist="Daft Punk", album="Homework", track_number=1, track_total=None,
        library_root=str(library_root), verify_sidecar=True, skip_existing=skip_existing)


def staged(staging: Path, data: bytes) -> Path:
    """Write the file yt-dlp would leave in the staging folder."""
    staging.mkdir(parents=True, exist_ok=True)
    path = staging / f"Around the World [{VID}].m4a"
    path.write_bytes(data)
    return path


OTHER = {"artist": "Daft Punk", "album": "Musique Vol. 1", "title": "Around The World (Edit)",
         "track_number": None, "score": 0.88}   # AcoustID disagrees, so the prompt is shown

# ---- 1. a retag cut short ---------------------------------------------------
retag_dir = ROOT / "retag"
retag_dir.mkdir()
song = retag_dir / "Song.m4a"
song.write_bytes(b"OLD")
temps = lambda: sorted(retag_dir.glob("Song.*.retag.m4a"))      # the temporary copy has a random name
seen: list = []


def ffmpeg_then(exc):
    """A fake ffmpeg that writes the temporary copy and then fails with `exc`."""
    def run(cmd, **kwargs):
        seen.append(cmd)
        Path(cmd[-1].removeprefix("file:")).write_bytes(b"partial")
        raise exc
    return run


with patched(tagging, _resolve_tool=lambda *a, **k: "/bin/true"):
    real_run = subprocess.run
    try:
        subprocess.run = ffmpeg_then(KeyboardInterrupt())
        interrupted = False
        try:
            tagging._retag_existing(song, "A", "B", "C", 1, None)
        except KeyboardInterrupt:
            interrupted = True
        subprocess.run = ffmpeg_then(subprocess.TimeoutExpired(["ffmpeg"], 1))
        ok, msg = tagging._retag_existing(song, "A", "B", "C", 1, None)
    finally:
        subprocess.run = real_run
check("retag cut short by Ctrl-C: the temporary copy is removed", interrupted and not temps())
check("retag timed out: reported as a failure, temporary copy removed",
      ok is False and "retag failed" in msg and not temps(), f"{ok!r} {msg!r}")
check("the temporary copy had an unpredictable name, and ffmpeg was told never to overwrite (-n, not -y)",
      len(seen) == 2 and seen[0][-1] != seen[1][-1] and "-n" in seen[0] and "-y" not in seen[0]
      and re.fullmatch(r"Song\.[0-9a-f]{12}\.retag\.m4a", Path(seen[0][-1]).name) is not None, str(seen))
check("a retag that did not finish leaves the song as it was", song.read_bytes() == b"OLD")

# ---- 2. Ctrl-C at the prompt after a fresh download -------------------------
fresh_root = ROOT / "fresh"
fresh_root.mkdir()
fresh_lib = storage.LibraryIndex(fresh_root)
fresh_staging = fresh_root / ".yt-staging-fresh"


def interrupt_prompt(default, sidecar):
    raise KeyboardInterrupt


with patched(download, _download_to_staging=lambda task, staging, names, *, mode, answer:
             (None, staged(staging, b"NEW")),
             _sidecar_verify=lambda path: OTHER,
             _prompt_conflict_resolution=interrupt_prompt):
    try:
        download._download_track(make_task(fresh_root), fresh_lib, fresh_staging, mode="ask", answer=None)
        fresh_interrupted = False
    except KeyboardInterrupt:
        fresh_interrupted = True
check("Ctrl-C at the prompt after a fresh download: interrupted", fresh_interrupted)
check("... the new file is deleted and the folders it made are removed",
      not (fresh_root / "Daft Punk").exists(), str(sorted(p.name for p in fresh_root.iterdir())))
check("... the index has no entry for it", storage.LibraryIndex(fresh_root).lookup(VID) is None)

# ---- 3. Ctrl-C at the prompt after a Replace --------------------------------
replace_root = ROOT / "replace"
album = replace_root / "Daft Punk" / "Homework"
album.mkdir(parents=True)
old_song = album / f"Around the World [{VID}].m4a"
old_song.write_bytes(b"OLD")
replace_lib = storage.LibraryIndex(replace_root)
replace_lib.record(VID, old_song, artist="Daft Punk", album="Homework", title="Around the World")
entry_before = storage.LibraryIndex(replace_root).entry_copy(VID)

with patched(download, _download_to_staging=lambda task, staging, names, *, mode, answer:
             (None, staged(staging, b"NEW")),
             _sidecar_verify=lambda path: OTHER,
             _prompt_conflict_resolution=interrupt_prompt):
    try:
        download._download_track(make_task(replace_root, skip_existing=False), replace_lib, replace_root / ".yt-staging-r",
                                 mode="ask", answer=None)
        replace_interrupted = False
    except KeyboardInterrupt:
        replace_interrupted = True
check("Ctrl-C at the prompt after a Replace: interrupted", replace_interrupted)
check("... the old file is back at its name, with its own content",
      old_song.exists() and old_song.read_bytes() == b"OLD")
check("... no new file or backup is left in the folder",
      sorted(p.name for p in album.iterdir()) == [old_song.name],
      str(sorted(p.name for p in album.iterdir())))
check("... the index entry is the old one again",
      storage.LibraryIndex(replace_root).entry_copy(VID) == entry_before)

# ---- 4. option 4 ("Replace") at the prompt ----------------------------------
again_root = ROOT / "again"
again_album = again_root / "Daft Punk" / "Homework"
again_album.mkdir(parents=True)
again_old = again_album / f"Around the World [{VID}].m4a"
again_old.write_bytes(b"OLD")
again_lib = storage.LibraryIndex(again_root)
again_lib.record(VID, again_old, artist="Daft Punk", album="Homework", title="Around the World")
downloads = iter([b"NEW1", b"NEW2"])
answers = iter([("replace", None), ("nothing", None)])


def fake_download(task, staging, names, *, mode, answer):
    return None, staged(staging, next(downloads))


with patched(download, _download_to_staging=fake_download, _sidecar_verify=lambda path: OTHER,
             _prompt_conflict_resolution=lambda default, sidecar: next(answers)):
    result = download._download_track(make_task(again_root, skip_existing=False), again_lib, again_root / ".yt-staging-a",
                                      mode="ask", answer=None)
kept = list(again_album.iterdir())
check("option 4 Replace: the track is downloaded again and kept",
      result[1] is True and len(kept) == 1 and kept[0].read_bytes() == b"NEW2",
      f"result={result!r} files={[p.name for p in kept]}")
check("... the index points at the kept file", storage.LibraryIndex(again_root).lookup(VID) == kept[0])

# ---- 5. the startup sweep ----------------------------------------------------
# An item's age is the LATER of its modification time and its change time: a rename keeps the old modification
# time, so a backup made by renaming a month-old song must still look new (REVIEW H2). A test cannot set a change
# time, so the "old" items are made first, then the "recent" ones a moment later, and the sweep is told to
# act as if its cutoff fell between the two groups.
sweep_root = ROOT / "sweep"
sweep_root.mkdir()
old_staging = sweep_root / ".yt-staging-oldone"
old_staging.mkdir()
(old_staging / "partial.m4a").write_bytes(b"x")
os.utime(old_staging, (OLD_TIME, OLD_TIME))
sweep_album = sweep_root / "Artist" / "Album"
sweep_album.mkdir(parents=True)
old_retag = sweep_album / "Song.retag.m4a"
old_retag.write_bytes(b"x")
os.utime(old_retag, (OLD_TIME, OLD_TIME))
orphan = sweep_album / ".Lost.m4a.deadbeef.old"        # the file it replaced is missing
orphan.write_bytes(b"LOST")
os.utime(orphan, (OLD_TIME, OLD_TIME))
done = sweep_album / ".Kept.m4a.cafebabe.old"          # the file is back in place
done.write_bytes(b"OLD")
os.utime(done, (OLD_TIME, OLD_TIME))
(sweep_album / "Kept.m4a").write_bytes(b"NEW")
outside = ROOT / "outside"
outside.mkdir()
(outside / "keep.txt").write_bytes(b"x")
link = sweep_root / ".yt-staging-link"
os.symlink(outside, link)
os.utime(link, (OLD_TIME, OLD_TIME), follow_symlinks=False)
time.sleep(2.0)                                         # the recent items below get a later change time
new_staging = sweep_root / ".yt-staging-newone"
new_staging.mkdir()
new_retag = sweep_album / "Other.retag.m4a"
new_retag.write_bytes(b"x")
recent_backup = sweep_album / ".Fresh.m4a.00000001.old"   # too new to touch
recent_backup.write_bytes(b"x")

# cutoff = now - age = one second ago: the old items (changed 2 s ago or more) are over it, the recent ones are not
actions = library_moves.sweep_leftovers(sweep_root, now=time.time() - 1.0 + library_moves._LEFTOVER_AGE_SECONDS)
check("sweep: an old unfinished download folder is deleted, a recent one kept",
      not old_staging.exists() and new_staging.exists())
check("sweep: an old retag copy is deleted, a recent one kept",
      not old_retag.exists() and new_retag.exists())
check("sweep: a backup whose file is missing is put back as the file",
      (sweep_album / "Lost.m4a").read_bytes() == b"LOST" and not orphan.exists())
check("sweep: a backup whose file is back in place is deleted",
      not done.exists() and (sweep_album / "Kept.m4a").read_bytes() == b"NEW")
check("sweep: a recent backup is left alone", recent_backup.exists())
check("sweep: a link is never followed or removed",
      link.is_symlink() and (outside / "keep.txt").read_bytes() == b"x")
check("sweep: reports what it did", len(actions) == 4, f"{len(actions)} actions: {actions}")

# ---- 6. S-L8: the sweep touches only what you own, and never overwrites ------------------------------------
from unittest import mock  # noqa: E402

foreign_root = ROOT / "sweep-foreign"
(foreign_root / "A").mkdir(parents=True)
foreign_staging = foreign_root / ".yt-staging-theirs"
foreign_staging.mkdir()
foreign_retag = foreign_root / "A" / "Song.retag.m4a"
foreign_retag.write_bytes(b"x")
for item in (foreign_staging, foreign_retag):
    os.utime(item, (OLD_TIME, OLD_TIME))
far_future = time.time() + 7 * 86400 + library_moves._LEFTOVER_AGE_SECONDS
with mock.patch.object(os, "geteuid", lambda: os.getuid() + 1):             # every item now looks like another account's
    foreign_actions = library_moves.sweep_leftovers(foreign_root, now=far_future)
check("S-L8 sweep: an old folder and an old retag copy that another account owns are left alone",
      not foreign_actions and foreign_staging.exists() and foreign_retag.exists())
mine_actions = library_moves.sweep_leftovers(foreign_root, now=far_future)
check("S-L8 sweep: the same items, owned by you, are cleaned up",
      len(mine_actions) == 2 and not foreign_staging.exists() and not foreign_retag.exists())

import errno  # noqa: E402

state_files = importlib.import_module("ytmusic_cli.state_files")
real_link, real_open, real_renameat2 = os.link, os.open, state_files._renameat2()


def no_link(src, dst, **kwargs):
    """A file system without hard links (exFAT, vfat, SMB)."""
    raise OSError(errno.EPERM, "Operation not permitted")


@contextmanager
def move_step(step, race=None):
    """Make _move_no_replace use only `step` ("renameat2", "link" or "placeholder"); `race(dst)` runs just before it."""
    def rename2(fd1, src, fd2, dst, flags):
        if race:
            race(os.fsdecode(dst))
        return real_renameat2(fd1, src, fd2, dst, flags)

    def link(src, dst, **kwargs):
        if race:
            race(dst)
        return real_link(src, dst, **kwargs)

    def open_(path, flags, *args):
        if race and step == "placeholder" and flags & os.O_EXCL and not Path(path).name.startswith("."):
            race(path)   # only the placeholder for the final name, not a hidden temporary file
        return real_open(path, flags, *args)
    with mock.patch.object(state_files, "_renameat2", lambda: rename2 if step == "renameat2" else None), \
         mock.patch.object(os, "link", link if step == "link" else no_link), \
         mock.patch.object(os, "open", open_):
        yield


steps = ["link", "placeholder"] + (["renameat2"] if real_renameat2 is not None else [])
for step in steps:
    race_root = ROOT / f"sweep-race-{step}"
    race_root.mkdir()
    race_backup = race_root / ".Song.m4a.0badc0de.old"
    race_backup.write_bytes(b"OLD-FILE")
    with move_step(step, race=lambda dst: Path(dst).write_bytes(b"NEW-FILE")):
        race_actions = library_moves.sweep_leftovers(race_root, now=far_future)
    check(f"S-L8 sweep ({step}): a file that took the original name meanwhile is NOT overwritten by the backup",
          (race_root / "Song.m4a").read_bytes() == b"NEW-FILE" and not race_backup.exists()
          and len(race_actions) == 1, f"{race_actions}")

    plain_root = ROOT / f"sweep-restore-{step}"
    plain_root.mkdir()
    plain_backup = plain_root / ".Song.m4a.0badc0de.old"
    plain_backup.write_bytes(b"OLD-FILE")
    with move_step(step):
        plain_actions = library_moves.sweep_leftovers(plain_root, now=far_future)
    check(f"R1 sweep ({step}): a backup whose name is free is put back (also without hard links)",
          (plain_root / "Song.m4a").read_bytes() == b"OLD-FILE" and not plain_backup.exists()
          and plain_actions == [f"put the old file back at {plain_root / 'Song.m4a'}"], f"{plain_actions}")

    undo_dir = ROOT / f"put-back-{step}"
    undo_dir.mkdir()
    old_copy, name = undo_dir / ".Song.m4a.0badc0de.old", undo_dir / "Song.m4a"
    old_copy.write_bytes(b"OLD-FILE")
    with move_step(step, race=lambda dst: Path(dst).write_bytes(b"OTHER-JOB")):
        library_moves._put_back(old_copy, name)
    check(f"L1 undo ({step}): putting a backup back never overwrites a file that took the name",
          name.read_bytes() == b"OTHER-JOB" and old_copy.read_bytes() == b"OLD-FILE")
    name.unlink()
    with move_step(step):
        library_moves._put_back(old_copy, name)
    check(f"L1 undo ({step}): with the name free the backup is put back",
          name.read_bytes() == b"OLD-FILE" and not old_copy.exists())

from ytmusic_cli import notes_bundle  # noqa: E402

check("S-L8 bundle: a plain track path is accepted", notes_bundle._rel_ok("Artist/Album/01 Song.m4a"))
for bad in (".hidden/Song.m4a", "Artist/.Song.m4a.0badc0de.old", ".yt-staging-x/Song.m4a",
            "Artist/Song.retag.m4a", "Artist/Song.notetag.mp3", "Artist/.Song.m4a"):
    check(f"S-L8 bundle: {bad!r} is refused (hidden part or the tool's own temporary name)",
          not notes_bundle._rel_ok(bad))

import io  # noqa: E402
import zipfile  # noqa: E402

bundle_bytes = io.BytesIO()
with zipfile.ZipFile(bundle_bytes, "w") as zf:
    zf.writestr("tracks/Song.m4a", b"FROM-BUNDLE")
for step in steps:
    bundle_dir = ROOT / f"bundle-{step}"
    bundle_dir.mkdir()
    with zipfile.ZipFile(bundle_bytes) as zf, move_step(step, race=lambda dst: Path(dst).write_bytes(b"MINE")):
        try:
            notes_bundle._copy_member(zf, zf.getinfo("tracks/Song.m4a"), bundle_dir / "Song.m4a", 1 << 20)
            raced = None
        except notes_bundle.YTMusicWrapperError as exc:
            raced = str(exc)
    check(f"L2 bundle ({step}): a file that appears while importing is never overwritten",
          raced is not None and (bundle_dir / "Song.m4a").read_bytes() == b"MINE"
          and [p.name for p in bundle_dir.iterdir()] == ["Song.m4a"], f"{raced}")
    (bundle_dir / "Song.m4a").unlink()
    with zipfile.ZipFile(bundle_bytes) as zf, move_step(step):
        size = notes_bundle._copy_member(zf, zf.getinfo("tracks/Song.m4a"), bundle_dir / "Song.m4a", 1 << 20)
    check(f"L2 bundle ({step}): an import with the name free writes the track",
          size == 11 and (bundle_dir / "Song.m4a").read_bytes() == b"FROM-BUNDLE"
          and [p.name for p in bundle_dir.iterdir()] == ["Song.m4a"])

print("all passed" if not fails else f"{len(fails)} failed: {fails}", flush=True)
sys.exit(1 if fails else 0)
