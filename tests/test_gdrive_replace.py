"""tests/test_gdrive_replace.py: the desktop Trash, --replace-remote, and convert-then-upload (milestone M3), no network.

Covers:
  1. local_trash.trash_file(): the freedesktop layout (files/, info/NAME.trashinfo with the percent-encoded path and
     a date), 0700 folders, unique names, the file only RENAMED (never copied or deleted), a file that is not
     the one checked / a link / a folder refused, a failed rename keeps the file and leaves no .trashinfo, another
     drive uses its own .Trash-UID (path relative to the drive) or a sticky shared .Trash/UID but never a
     link, a Trash folder that is a link refused;
  2. --replace-remote (strict): the new copy is uploaded and VERIFIED first, only then is the old one moved to
     Drive's trash (never deleted); a failed or mismatching upload leaves the old copy alone; a failing trash
     call leaves both and says so; more than 5 same-named copies = nothing happens; without the flag a same
     name just gets "(2)";
  3. convert then upload: the converted file is what is uploaded; the original is kept (--keep, the default);
     --replace moves the ORIGINAL to the Trash only after the upload is verified, never when the upload failed, the
     original changed, or the Trash refuses; a file already in the wanted format goes up as it is and is never
     trashed; a failed conversion fails that file only; the converted file still passes the upload guards; a stop
     ends the conversion; convert never deletes anything itself;
  4. source mode: a file that will be converted may have any audio ending `convert` knows (.ogg ...), but every other
     guard (links, hidden, refused folders, library) is unchanged, and the normal mode still refuses it;
  5. the request: formats and flags are validated, replace/quality need convert_to;
  6. the command line: the options, --keep/--replace exclusive, the plain-words summary before you say yes.

SAFE ON YOUR OWN MACHINE: a throw-away HOME (its own Trash); no network; ffmpeg and ffprobe are replaced by stand-ins.
Run: python3 tests/test_gdrive_replace.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import importlib
import io
import os
import random
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="t-grep-"))
for sub in ("run", "cfg", "lib"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("XDG_DATA_HOME", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))
from gdrive_fakes import FakeDrive, next_call, status_is  # noqa: E402

constants = importlib.import_module("ytmusic_cli.constants")
gdrive_auth = importlib.import_module("ytmusic_cli.gdrive_auth")
client_mod = importlib.import_module("ytmusic_cli.gdrive_client")
queue_mod = importlib.import_module("ytmusic_cli.gdrive_queue")
files_mod = importlib.import_module("ytmusic_cli.gdrive_files")
trash_mod = importlib.import_module("ytmusic_cli.local_trash")
trash_mod._on_mac = lambda: False   # these checks are the freedesktop layout; 1r-1u check the Mac branch
background = importlib.import_module("ytmusic_cli.background")
commands_gdrive = importlib.import_module("ytmusic_cli.commands_gdrive")
convert = importlib.import_module("ytmusic_cli.convert")
Err = constants.YTMusicWrapperError
LIB = _TMP / "lib"
TRASH = _TMP / ".local" / "share" / "Trash"
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def raises(fn, *a, **k):
    """The YTMusicWrapperError `fn` raises, or None."""
    try:
        fn(*a, **k)
    except Err as exc:
        return exc
    return None


def plain(folder, name, data=b"hello"):
    """A plain file (for the Trash tests)."""
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o600)
    return path


# ---------------------------------------------------------------- 1. the Trash
src = plain(LIB / "t", "my song (1).mp3", b"abc")
ident = (src.stat().st_dev, src.stat().st_ino)
where = trash_mod.trash_file(src, ident)
check("1a the file is moved (renamed) into Trash/files and gone from where it was", not src.exists()
      and where == TRASH / "files" / "my song (1).mp3" and where.read_bytes() == b"abc")
info = (TRASH / "info" / "my song (1).mp3.trashinfo").read_text()
check("1b the .trashinfo records the percent-encoded original path and a date", info.startswith("[Trash Info]\n")
      and f"Path={str(src).replace(' ', '%20').replace('(', '%28').replace(')', '%29')}\n" in info.replace("%28", "%28")
      and "DeletionDate=20" in info and info.endswith("\n"), info)
check("1c the Trash folders are private (0700) and yours", all(os.stat(p).st_mode & 0o777 == 0o700 for p in (TRASH, TRASH / "files", TRASH / "info")))
src2 = plain(LIB / "t2", "my song (1).mp3", b"second")
where2 = trash_mod.trash_file(src2)
check("1d a second file with the same name gets a unique name (.1) and its own .trashinfo",
      where2.name == "my song (1).mp3.1" and (TRASH / "info" / "my song (1).mp3.1.trashinfo").exists() and where.exists())
src3 = plain(LIB / "t3", "x.mp3")
err = raises(trash_mod.trash_file, src3, (1, 2))
check("1e a file that is not the one that was checked is refused and stays", err is not None and src3.exists() and "not the one" in str(err), str(err))
os.symlink(src3, LIB / "t3" / "link.mp3")
check("1f a symlink is refused (never moved)", raises(trash_mod.trash_file, LIB / "t3" / "link.mp3") is not None and src3.exists())
check("1g a folder is refused", raises(trash_mod.trash_file, LIB / "t3") is not None)
check("1h a missing file is a clear error", "not there" in str(raises(trash_mod.trash_file, LIB / "nope.mp3")))
real_rename = os.rename
os.rename = lambda a, b: (_ for _ in ()).throw(OSError(18, "Invalid cross-device link"))
err = raises(trash_mod.trash_file, src3)
os.rename = real_rename
check("1i when the rename fails the file is KEPT, no copy is made, and no .trashinfo is left behind",
      err is not None and "kept" in str(err) and src3.exists() and not (TRASH / "info" / "x.mp3.trashinfo").exists(), str(err))
(TRASH / "info" / "x.mp3.trashinfo").write_text("taken")
check("1j a name already reserved in info/ is skipped, not overwritten", trash_mod.trash_file(src3).name == "x.mp3.1"
      and (TRASH / "info" / "x.mp3.trashinfo").read_text() == "taken")
# another drive
drive_top = _TMP / "usb"
drive_top.mkdir()
usb_file = plain(drive_top / "Music", "u.mp3")
trash_mod._mount_point = lambda p: drive_top
trash_mod._device_of = lambda p: -1
other = trash_mod.trash_file(usb_file)
uid = os.getuid()
check("1k a file on another drive goes to that drive's own .Trash-UID, with a path relative to the drive",
      other == drive_top / f".Trash-{uid}" / "files" / "u.mp3"
      and "Path=Music/u.mp3\n" in (drive_top / f".Trash-{uid}" / "info" / "u.mp3.trashinfo").read_text())
shared = drive_top / ".Trash"
shared.mkdir()
shared.chmod(0o1777)
usb_file2 = plain(drive_top / "Music", "v.mp3")
other2 = trash_mod.trash_file(usb_file2)
check("1l a real sticky .Trash on that drive is used (.Trash/UID)", other2 == shared / str(uid) / "files" / "v.mp3")
shared.chmod(0o777)
usb_file3 = plain(drive_top / "Music", "w.mp3")
check("1m a .Trash without the sticky bit is NOT used", trash_mod.trash_file(usb_file3).parent.parent.name == f".Trash-{uid}")
shutil.rmtree(shared)
os.symlink(_TMP / "elsewhere", shared)
usb_file4 = plain(drive_top / "Music", "z.mp3")
check("1n a .Trash that is a link is NOT used", trash_mod.trash_file(usb_file4).parent.parent.name == f".Trash-{uid}")

importlib.reload(trash_mod)
trash_mod._on_mac = lambda: False   # these checks are the freedesktop layout; 1r-1u check the Mac branch
queue_mod.trash_file = trash_mod.trash_file
evil = _TMP / "evilhome"
evil.mkdir()
os.symlink(_TMP / "elsewhere2", evil / "Trash")
src5 = plain(LIB / "t5", "q.mp3")
err = raises(trash_mod.trash_file, src5, None, home_trash=evil / "Trash")
check("1o a Trash folder that is a link is refused and the file stays", err is not None and src5.exists(), str(err))


# a file already sitting in files/ without a .trashinfo is never overwritten
(TRASH / "files" / "orphan.mp3").write_bytes(b"old")
src6 = plain(LIB / "t6", "orphan.mp3", b"new")
w6 = trash_mod.trash_file(src6)
check("1p an existing Trash/files entry is never overwritten (the next name is used)", w6.name == "orphan.mp3.1"
      and (TRASH / "files" / "orphan.mp3").read_bytes() == b"old")
real_getuid = os.getuid
os.getuid = lambda: real_getuid() + 12345
src7 = plain(LIB / "t7", "own.mp3")
err = raises(trash_mod.trash_file, src7, None, home_trash=_TMP / "ownhome" / "Trash")
os.getuid = real_getuid
check("1q a Trash folder that belongs to someone else is refused and the file stays", err is not None and src7.exists(), str(err))

# The Mac branch (one local_trash.py for both copies): ~/.Trash, no .trashinfo, another drive is kept.
trash_mod._on_mac = lambda: True
mac_home = _TMP / "machome"
real_home = Path.home
Path.home = classmethod(lambda cls: mac_home)  # type: ignore[assignment,method-assign]
try:
    mac_default = trash_mod._default_home_trash()
finally:
    Path.home = real_home  # type: ignore[method-assign]
check("1r on a Mac the home Trash is ~/.Trash", mac_default == mac_home / ".Trash", str(mac_default))
mac_trash = _TMP / "mac" / ".Trash"
src8 = plain(LIB / "t8", "mac song.m4a", b"mac")
w8 = trash_mod.trash_file(src8, (src8.stat().st_dev, src8.stat().st_ino), home_trash=mac_trash)
check("1s on a Mac the file is renamed straight into ~/.Trash, with no files/ or info/ folders",
      w8 == mac_trash / "mac song.m4a" and w8.read_bytes() == b"mac" and not src8.exists()
      and not (mac_trash / "info").exists() and not (mac_trash / "files").exists(), str(w8))
src9 = plain(LIB / "t9", "mac song.m4a", b"again")
w9 = trash_mod.trash_file(src9, home_trash=mac_trash)
check("1t ... a second file of that name gets the next name; the first is never overwritten",
      w9.name == "mac song.m4a.1" and (mac_trash / "mac song.m4a").read_bytes() == b"mac")
trash_mod._device_of = lambda p: -1
src10 = plain(LIB / "t10", "far.m4a")
err = raises(trash_mod.trash_file, src10, None, home_trash=mac_trash)
check("1u on a Mac a file on another drive is KEPT, and the message says so",
      err is not None and src10.exists() and "it was kept" in str(err), str(err))
importlib.reload(trash_mod)
trash_mod._on_mac = lambda: False   # these checks are the freedesktop layout; 1r-1u check the Mac branch
queue_mod.trash_file = trash_mod.trash_file


# ---------------------------------------------------------------- shared setup for 2 and 3
def token_source(force=False):
    """Access-token stand-in."""
    return "ya29.CANARYtokenForTests0123456789"


drive = FakeDrive()
gdrive_auth._session = lambda: drive
convert._probe = lambda path: convert._Probe("wav", 60.0, 0, "pcm_s16le", 44100, 2, None, False)
reports: list = []
job_counter = [500]
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "


def wav(folder, name, size=1500, seed=1):
    """A WAV-looking file with random bytes."""
    rnd = random.Random(seed)
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(WAV + bytes(rnd.getrandbits(8) for _ in range(size)))
    path.chmod(0o600)
    return path


def make_queue():
    """An UploadQueue whose client never sleeps."""
    return queue_mod.UploadQueue(
        report=reports.append, on_change=lambda: None,
        client_factory=lambda stop: client_mod.DriveClient(stop, token=token_source, sleep=lambda s: None, jitter=lambda: 0.0))


def run_job(paths, *, source=False, queue=None, wait=10.0, **fields):
    """Collect (through the real guards), queue and wait for one job; returns the finished UploadJob."""
    found = files_mod.collect_files([str(p) for p in paths], recursive=False, library_root=LIB, allow_outside=False, source=source)
    job_counter[0] += 1
    job = queue_mod.UploadJob(job_counter[0], found.files, None, LIB, False, **fields)
    reports.clear()
    q = queue or make_queue()
    q.submit(job)
    end = time.monotonic() + wait
    while not reports and time.monotonic() < end:
        time.sleep(0.02)
    return job


def folder_id():
    """The ID of the default Drive folder (made on first use)."""
    return client_mod.DriveClient(threading.Event(), token=token_source).ensure_folder(None)


def named(name, include_trashed=True):
    """Every Drive file called `name` (upload files only)."""
    return [(fid, f) for fid, f in drive.files.items() if f["name"] == name and f["mimeType"] != "application/vnd.google-apps.folder"
            and (include_trashed or not f["trashed"])]


# ---------------------------------------------------------------- 2. --replace-remote
song = wav(LIB / "r", "song.wav", seed=1)
first = run_job([song])
old = named("song.wav")
check("2a the first upload creates one copy", first.ok == 1 and len(old) == 1 and not old[0][1]["trashed"])
song.write_bytes(song.read_bytes()[:-1] + b"Z")                      # a changed local song
song.chmod(0o600)
second = run_job([song], replace_remote=True)
copies = named("song.wav")
check("2b with --replace-remote the new copy has the SAME name and the old one is in Drive's trash",
      second.ok == 1 and len(copies) == 2 and sorted(f["trashed"] for _, f in copies) == [False, True]
      and [f["data"] for _, f in copies if not f["trashed"]] == [song.read_bytes()], str(second.failed))
check("2c the old copy was not deleted, only trashed (still in Drive's data)", any(f["trashed"] and f["data"] != song.read_bytes() for _, f in copies))
order = [c[0] + c[1].rsplit("/", 1)[-1][:20] for c in drive.calls if c[0] in ("PUT", "PATCH")]
check("2d the old copy was trashed only AFTER the last part of the new one was sent", order.index(next(o for o in order if o.startswith("PATCH"))) > max(i for i, o in enumerate(order) if o.startswith("PUT")) - 0
      and order[-1].startswith("PATCH"), str(order[-3:]))
check("2e the job says so in a note", any("moved to Drive's trash" in n for n in second.notes), str(second.notes))
third = run_job([song])
check("2f without --replace-remote a taken name just gets (2) and nothing is trashed",
      third.ok == 1 and len(named("song (2).wav")) == 1 and sum(1 for _, f in named("song.wav") if not f["trashed"]) == 1)
# failure leaves the old copy alone
before_live = [fid for fid, f in named("song.wav") if not f["trashed"]]
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(400, "badRequest"))]
failed = run_job([song], replace_remote=True)
check("2g an upload that fails leaves the old copy untouched", failed.ok == 0 and [fid for fid, f in named("song.wav") if not f["trashed"]] == before_live)
drive.script = []
drive.bad_md5 = True
bad = run_job([song], replace_remote=True)
drive.bad_md5 = False
check("2h a copy whose checksum does not match is trashed and the OLD copy stays live",
      bad.ok == 0 and [fid for fid, f in named("song.wav") if not f["trashed"]] == before_live)
drive.script = [(next_call("PATCH", "/drive/v3/files/"), status_is(400, "badRequest"))]
partial = run_job([song], replace_remote=True)
drive.script = []
live = [fid for fid, f in named("song.wav") if not f["trashed"]]
check("2i if trashing the old copy fails, the file still counts as uploaded, BOTH copies remain, and a note says so",
      partial.ok == 1 and len(live) == 2 and any("both copies remain" in n for n in partial.notes), str(partial.notes))
for i in range(6):
    fid_ = drive.new_id("F")
    drive.files[fid_] = {"name": "many.wav", "parents": [folder_id()], "trashed": False, "data": b"x", "mimeType": "audio/x"}
many = wav(LIB / "r", "many.wav", seed=5)
puts_before = len(drive.calls_matching("PUT", "upload_id="))
refused = run_job([many], replace_remote=True)
check("2j more than 5 same-named copies: nothing is uploaded and nothing is replaced",
      refused.ok == 0 and len(drive.calls_matching("PUT", "upload_id=")) == puts_before and "nothing was replaced" in refused.failed[0][1])

# ---------------------------------------------------------------- 3. convert then upload
conv_calls = []


def fake_convert(source, options, library_root=None, cancel=None):
    """A stand-in for convert.convert_file: writes <stem>.<format> beside the source with that format's magic bytes."""
    conv_calls.append((Path(source).name, options.format, options.quality, options.replace, cancel))
    if "boom" in Path(source).name:
        return convert.ConvertResult(Path(source), "failed", "boom.ogg: ffmpeg made no audio")
    if "textout" in Path(source).name:
        out = Path(source).with_suffix(".txt")
        out.write_text("not audio")
        return convert.ConvertResult(Path(source), "converted", "ok", output=out)
    magic = {"mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00", "wav": WAV, "flac": b"fLaC\x00\x00\x00\x22"}[options.format]
    out = Path(source).with_suffix("." + options.format)
    out.write_bytes(magic + b"converted:" + Path(source).read_bytes()[:200])
    out.chmod(0o600)
    return convert.ConvertResult(Path(source), "converted", f"{Path(source).name} -> {out.name}", output=out)


convert.convert_file = fake_convert
ogg = plain(LIB / "c", "tune.ogg", b"OggS" + b"\x00" * 300)
files_normal = files_mod.collect_files([str(ogg)], recursive=False, library_root=LIB, allow_outside=False)
check("3a normal mode refuses a .ogg (not on the upload list)", files_normal.files == [] and "only audio" in files_normal.refused[0][1])
files_source = files_mod.collect_files([str(ogg)], recursive=False, library_root=LIB, allow_outside=False, source=True)
check("3b source mode accepts it (ffmpeg and ffprobe judge it), still checking the path and the file", len(files_source.files) == 1)
hidden = plain(LIB / "c" / ".h", "h.ogg", b"OggS")
os.symlink(ogg, LIB / "c" / "ln.ogg")
check("3c source mode still refuses hidden, links and a file outside the library",
      files_mod.collect_files([str(hidden), str(LIB / "c" / "ln.ogg"), str(plain(_TMP, "out.ogg"))], recursive=False,
                              library_root=LIB, allow_outside=False, source=True).files == [])
job = run_job([ogg], source=True, convert=("mp3", None))
out = LIB / "c" / "tune.mp3"
check("3d the CONVERTED file is what is uploaded", job.ok == 1 and [f["data"] for _, f in named("tune.mp3")] == [out.read_bytes()], str(job.failed))
check("3e convert was asked for the right format, with replace=False (convert itself never deletes), and a cancel hook",
      conv_calls[-1][:4] == ("tune.ogg", "mp3", "192k", False) and callable(conv_calls[-1][4]))
check("3f --keep (the default): the original and the converted file both stay", ogg.exists() and out.exists())
check("3g nothing was put in the Trash", not (TRASH / "files" / "tune.ogg").exists())
ogg2 = plain(LIB / "c2", "two.ogg", b"OggS" + b"\x01" * 300)
job = run_job([ogg2], source=True, convert=("mp3", None), replace_local=True)
trashed = TRASH / "files" / "two.ogg"
check("3h --replace: after the verified upload the ORIGINAL is moved to the Trash (not deleted); the converted file stays",
      job.ok == 1 and not ogg2.exists() and trashed.exists() and (LIB / "c2" / "two.mp3").exists(), str(job.notes))
check("3i the Trash record says where it came from", str(ogg2).replace(" ", "%20") in (TRASH / "info" / "two.ogg.trashinfo").read_text())
check("3j a note says the original went to the Trash", any("moved to your Trash" in n for n in job.notes), str(job.notes))
ogg3 = plain(LIB / "c3", "three.ogg", b"OggS" + b"\x02" * 300)
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(400, "badRequest"))]
job = run_job([ogg3], source=True, convert=("mp3", None), replace_local=True)
drive.script = []
check("3k --replace with a FAILED upload: the original is NOT touched", job.ok == 0 and ogg3.exists() and not (TRASH / "files" / "three.ogg").exists())
drive.bad_md5 = True
ogg4 = plain(LIB / "c4", "four.ogg", b"OggS" + b"\x03" * 300)
job = run_job([ogg4], source=True, convert=("mp3", None), replace_local=True)
drive.bad_md5 = False
check("3l --replace with an unverified upload (checksum mismatch): the original stays", job.ok == 0 and ogg4.exists())
# original changes during the upload
ogg5 = plain(LIB / "c5", "five.ogg", b"OggS" + b"\x04" * 300)
drive.on_put = lambda session, data: os.utime(ogg5, ns=(7, 7))
job = run_job([ogg5], source=True, convert=("mp3", None), replace_local=True)
drive.on_put = None
check("3m --replace when the original changed meanwhile: uploaded, but the original is kept and a note says so",
      job.ok == 1 and ogg5.exists() and any("original changed" in n for n in job.notes), str(job.notes))
real_trash = queue_mod.trash_file
queue_mod.trash_file = lambda *a, **k: (_ for _ in ()).throw(Err("Trash is full"))
ogg6 = plain(LIB / "c6", "six.ogg", b"OggS" + b"\x05" * 300)
job = run_job([ogg6], source=True, convert=("mp3", None), replace_local=True)
queue_mod.trash_file = real_trash
check("3n --replace when the Trash refuses: the file is uploaded, the original is KEPT (never deleted instead), a note says so",
      job.ok == 1 and ogg6.exists() and any("could not be moved to the Trash" in n and "kept" in n for n in job.notes), str(job.notes))
mp3 = plain(LIB / "c7", "already.mp3", b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x07" * 300)
calls_before = len(conv_calls)
job = run_job([mp3], source=True, convert=("mp3", None), replace_local=True)
check("3o a file already in the wanted format is uploaded as it is, convert is not run, and it is never trashed",
      job.ok == 1 and len(conv_calls) == calls_before and mp3.exists() and [f["data"] for _, f in named("already.mp3")] == [mp3.read_bytes()]
      and any("already mp3" in n for n in job.notes), str(job.notes))
boom = plain(LIB / "c8", "boom.ogg", b"OggS" + b"\x08" * 300)
fine = plain(LIB / "c8", "fine.ogg", b"OggS" + b"\x09" * 300)
job = run_job([boom, fine], source=True, convert=("mp3", None))
check("3p a failed conversion fails that file only, with the reason; the next file goes on",
      job.ok == 1 and [f[0] for f in job.failed] == ["boom.ogg"] and "ffmpeg made no audio" in job.failed[0][1], str(job.failed))
skipme = plain(LIB / "c9b", "skipme.ogg", b"OggS" + b"\x0c" * 300)
_orig_fc = convert.convert_file
convert.convert_file = lambda source, options, library_root=None, cancel=None: convert.ConvertResult(
    Path(source), "skipped", "skipme.ogg: another conversion is already working on this file", output=Path(source))
job = run_job([skipme], source=True, convert=("mp3", None))
convert.convert_file = _orig_fc
check("3q2 a conversion that did not happen ('skipped') is never uploaded as if it had", job.ok == 0 and job.failed and not named("skipme.ogg"), str(job.failed))
textout = plain(LIB / "c9", "textout.ogg", b"OggS" + b"\x0a" * 300)
job = run_job([textout], source=True, convert=("mp3", None))
check("3q a conversion result that is not uploadable audio is refused by the normal guards", job.ok == 0 and "only audio" in job.failed[0][1], str(job.failed))
slow = plain(LIB / "c10", "slow.ogg", b"OggS" + b"\x0b" * 300)
q_stop = make_queue()
stopper = {}


def stopping_convert(source, options, library_root=None, cancel=None):
    """Sets the stop flag while 'ffmpeg' runs, then reports the way convert does when cancelled."""
    q_stop.stop()
    stopper["cancel"] = cancel()
    return convert.ConvertResult(Path(source), "failed", "stopped")


convert.convert_file = stopping_convert
job = run_job([slow], source=True, convert=("mp3", None), queue=q_stop, wait=6)
convert.convert_file = fake_convert
check("3r a stop reaches the conversion (its cancel hook turns true) and the job ends stopped", stopper.get("cancel") is True and job.stopped, str(stopper))
check("3s after a stop nothing was uploaded for it and the original is untouched", slow.exists() and not named("slow.mp3"))

# ---------------------------------------------------------------- 5. the request
session = background.DownloaderSession()
session._uploads = lambda: (setattr(session, "uploader", make_queue()), session.uploader)[1] if session.uploader is None else session.uploader  # type: ignore[method-assign]
base = {"op": "upload", "paths": [str(plain(LIB / "q", "r1.ogg", b"OggS" + b"\x00" * 100))], "recursive": False, "folder": None,
        "library_root": str(LIB), "allow_outside": False}
for label, extra in {"an unknown format": {"convert_to": "aiff"}, "best is not a format": {"convert_to": "best"},
                     "a number as the format": {"convert_to": 5}, "a quality that format cannot have": {"convert_to": "mp3", "quality": "16bit"},
                     "quality as a number": {"convert_to": "mp3", "quality": 192}, "an endless quality": {"convert_to": "mp3", "quality": "9" * 50},
                     "replace_local without convert_to": {"replace_local": True}, "quality without convert_to": {"quality": "192k"},
                     "replace_local as text": {"convert_to": "mp3", "replace_local": "yes"}, "replace_remote as text": {"replace_remote": "yes"}}.items():
    check(f"5a request refused: {label}", isinstance(raises(session.add_upload, {**base, **extra}), Err))
reply = session.add_upload({**base, "convert_to": "mp3", "quality": "192k", "replace_local": True, "replace_remote": True})
check("5b a good convert request is accepted (a .ogg passes in source mode)", reply["ok"] and reply["files"] == 1, str(reply))
reply = session.add_upload({**base, "paths": [base["paths"][0]]})
check("5c the same .ogg without convert_to is refused by the guards", reply["ok"] is False and reply["refused"])
session.uploader.stop_event.set()

# ---------------------------------------------------------------- 6. the command line
parser = importlib.import_module("ytmusic_cli.cli")._build_parser()
ns = parser.parse_args(["gdrive", "upload", "a.ogg", "--convert-to", "mp3", "--quality", "192k", "--replace", "--replace-remote"])
check("6a the parser takes --convert-to, --quality, --replace and --replace-remote",
      ns.convert_to == "mp3" and ns.quality == "192k" and ns.replace and ns.replace_remote and not ns.keep)
with contextlib.redirect_stderr(io.StringIO()):
    try:
        parser.parse_args(["gdrive", "upload", "a.ogg", "--keep", "--replace"])
        both = False
    except SystemExit:
        both = True
check("6b --keep and --replace cannot be given together", both)
commands_gdrive.library_root_from_arg = lambda value: LIB
gdrive_auth.status = lambda: gdrive_auth.SignInInfo(True, "a@b.c", constants.GDRIVE_SCOPE, None, False)
err = raises(commands_gdrive._prepare_upload, parser.parse_args(["gdrive", "upload", str(ogg), "--replace"]), LIB)
check("6c --replace without --convert-to is refused with a sentence", err is not None and "--convert-to" in str(err), str(err))
err = raises(commands_gdrive._prepare_upload, parser.parse_args(["gdrive", "upload", str(ogg), "--convert-to", "mp3", "--quality", "16bit"]), LIB)
check("6d a quality the format cannot have is refused before anything is sent", err is not None, str(err))
args = parser.parse_args(["gdrive", "upload", str(ogg), "--convert-to", "mp3", "--replace", "--replace-remote", "--yes"])
sent = []
commands_gdrive._dl_request = lambda payload, start: (sent.append(payload), {"ok": True, "job": 9, "files": 1})[1]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    commands_gdrive._gdrive_upload(args, False)
text = buf.getvalue()
check("6e the summary says in plain words that ORIGINALS go to the Trash and that old Drive copies are trashed, never deleted",
      "ORIGINAL files will be moved to your Trash" in text and "never deleted" in text and "converted to mp3" in text, text)
check("6f the request carries every option", sent[0]["convert_to"] == "mp3" and sent[0]["replace_local"] is True
      and sent[0]["replace_remote"] is True and sent[0]["quality"] is None)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    commands_gdrive._gdrive_upload(parser.parse_args(["gdrive", "upload", str(ogg), "--convert-to", "mp3", "--yes"]), False)
check("6g without --replace the summary says the originals are kept", "The original files are kept." in buf.getvalue()
      and sent[-1]["replace_local"] is False)

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
shutil.rmtree(_TMP, ignore_errors=True)
sys.exit(len(fails))
