"""tests/test_gdrive_files.py: the upload file guards (ytmusic_cli/gdrive_files.py), no network.

Staging doc "Google Drive Integration", section 7, milestone M2. Each check says what it guards against:
  1. audio by its BYTES: a renamed text file, executable or picture never passes as audio;
  2. paths: no "..", no hidden part, no link anywhere in the path (file, parent folder or the folder named),
     nothing that is not a regular file, nothing empty, over the size cap, or writable by everyone;
  3. refused folders (settings, runtime, this program's own folder): refused even with --allow-outside-library;
  4. the library rule and its flag;
  5. a folder walk: hidden entries and links are not followed, non-audio is counted, --recursive is needed to
     go deeper, one file named twice counts once, a huge tree stops at the entry budget;
  6. caps: one file over the cap is refused alone; too many files or bytes refuses the WHOLE job;
  7. open_checked(): real audio passes; right magic but junk bytes, a video stream, a file changed after the
     check and a file swapped for a link are all refused; reads come from the one open file; MD5 is right;
  8. the refusal lines are bounded.

SAFE ON YOUR OWN MACHINE: everything happens in a throw-away folder (plus one file that is created in this
project's tests/ folder and removed again, to prove the program's own folder is refused). No network.
Run: python3 tests/test_gdrive_files.py   (prints PASS/FAIL; exit = number of failures)
"""
import hashlib
import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="t-gfiles-"))
for sub in ("run", "cfg", "lib", "elsewhere"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("XDG_DATA_HOME", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

files = importlib.import_module("ytmusic_cli.gdrive_files")
constants = importlib.import_module("ytmusic_cli.constants")
convert = importlib.import_module("ytmusic_cli.convert")
Err = constants.YTMusicWrapperError

fails: list[str] = []
LIB = _TMP / "lib"


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


MAGIC = {".mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 64, ".m4a": b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00" + b"\x00" * 64,
         ".opus": b"OggS\x00\x02" + b"\x00" * 64, ".flac": b"fLaC\x00\x00\x00\x22" + b"\x00" * 64,
         ".wav": b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 64}


def make(folder, name, data=None, mode=0o600):
    """A file with the right magic bytes for its extension (not playable: the stat/magic guards only)."""
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if data is not None else MAGIC.get(path.suffix.lower(), b"x" * 50))
    path.chmod(mode)
    return path


def collect(paths, recursive=False, root=LIB, outside=False):
    """collect_files() returning (Collected, None) or (None, error text)."""
    try:
        return files.collect_files([str(p) for p in paths], recursive=recursive, library_root=root,
                                   allow_outside=outside), None
    except Err as exc:
        return None, str(exc)


def reason(path, root=LIB, outside=False):
    """The refusal reason for ONE file named by hand (None if it passed)."""
    found, err = collect([path], root=root, outside=outside)
    return None if found.files else (found.refused[0][1] if found.refused else "nothing")


# ---------------------------------------------------------------- 1. audio by its bytes
for ext in (".mp3", ".m4a", ".opus", ".flac", ".wav"):
    check(f"1a real-looking {ext} bytes pass", reason(make(LIB / "a", f"ok{ext}")) is None)
for ext in (".mp3", ".m4a", ".opus", ".flac", ".wav"):
    check(f"1b a text file renamed {ext} is refused", "not" in (reason(make(LIB / "b", f"fake{ext}", b"hello world, not audio" * 5)) or ""))
check("1c an ELF program renamed .flac is refused", reason(make(LIB / "b", "prog.flac", b"\x7fELF" + b"\x00" * 60)) is not None)
check("1d an mp3 renamed .flac is refused (the bytes must fit the extension)", reason(make(LIB / "b", "swap.flac", MAGIC[".mp3"])) is not None)
check("1e a non-audio extension is refused", "only audio" in (reason(make(LIB / "b", "notes.txt", b"hello")) or ""))
check("1f .webm / .mp4 / .mkv are refused (not on the upload list)", all(
    reason(make(LIB / "b", f"v{e}", b"x" * 40)) is not None for e in (".webm", ".mp4", ".mkv")))
check("1g the extension test ignores case", reason(make(LIB / "b", "LOUD.MP3", MAGIC[".mp3"])) is None)

# ---------------------------------------------------------------- 2. paths and files
good = make(LIB / "p", "song.mp3")
check("2a a good file is accepted with its size recorded", collect([good])[0].files[0].size == good.stat().st_size)
check("2b '..' in a path is refused", "with .. in it" in (reason(str(LIB / "p" / ".." / "p" / "song.mp3")) or ""))
check("2c a hidden file is refused", "hidden" in (reason(make(LIB / "p", ".secret.mp3")) or ""))
check("2d a file in a hidden folder is refused", "hidden" in (reason(make(LIB / ".hid", "x.mp3")) or ""))
os.symlink(good, LIB / "p" / "link.mp3")
check("2e a symlink to a file is refused", "link" in (reason(LIB / "p" / "link.mp3") or ""))
os.symlink(LIB / "p", LIB / "linkdir")
check("2f a file below a symlinked folder is refused", "link" in (reason(LIB / "linkdir" / "song.mp3") or ""))
found, err = collect([LIB / "linkdir"])
check("2g a symlinked folder named as an argument is refused", not found.files and "link" in found.refused[0][1])
check("2h a missing file is refused", "does not exist" in (reason(LIB / "p" / "nope.mp3") or ""))
check("2i control characters in a name are refused", "not allowed" in (reason(str(LIB / "p" / "bad\nname.mp3")) or ""))
fifo = LIB / "p" / "pipe.mp3"
os.mkfifo(fifo)
check("2j a named pipe is refused (and does not block)", "regular" in (reason(fifo) or ""))
(LIB / "p" / "dir.mp3").mkdir()
check("2k a folder named like a file is walked, not uploaded", collect([LIB / "p" / "dir.mp3"])[0].files == [])
check("2l an empty file is refused", "empty" in (reason(make(LIB / "p", "empty.mp3", b"")) or ""))
check("2m a world-writable file is refused", "anyone can change" in (reason(make(LIB / "p", "ww.mp3", mode=0o666)) or ""))
files.GDRIVE_MAX_FILE_BYTES = 100
check("2n a file over the size cap is refused (cap patched small)", "larger than" in (reason(make(LIB / "p", "big.mp3", MAGIC[".mp3"] + b"\x00" * 200)) or ""))
files.GDRIVE_MAX_FILE_BYTES = constants.GDRIVE_MAX_FILE_BYTES
check("2o a name over 255 bytes is refused (before the disk is even asked)", "too long" in (reason(LIB / "p" / ("x" * 300 + ".mp3")) or ""))
cwd = os.getcwd()
os.chdir(LIB / "p")
check("2p a relative name is resolved against the current folder", collect(["song.mp3"])[0].files[0].path == str(good))
os.chdir(cwd)
check("2q the same file named twice counts once", len(collect([good, good, str(good)])[0].files) == 1)

# ---------------------------------------------------------------- 3. refused folders
for label, folder in (("the settings folder (XDG_CONFIG_HOME)", _TMP / "cfg"), ("the runtime folder", _TMP / "run")):
    path = make(folder, "x.mp3")
    check(f"3a a file in {label} is refused", "settings, keys or system" in (reason(path, root=folder) or ""))
    check("3b ... even with --allow-outside-library, even when it is the 'library'",
          "settings, keys or system" in (reason(path, root=_TMP, outside=True) or ""))
inner = PROJECT / "tests" / "zz-guard-test.mp3"
try:
    inner.write_bytes(MAGIC[".mp3"])
    inner.chmod(0o600)
    check("3c a file inside this program's own folder is refused, flag or not",
          "settings, keys or system" in (reason(inner, root=PROJECT, outside=True) or ""))
finally:
    inner.unlink(missing_ok=True)
# Each is refused for one of three reasons: a system folder (Linux), not there (a Mac has no /proc), or a link
# (a Mac's /etc is a link to /private/etc, and links are never followed).
SYSTEM_REFUSALS = ("settings, keys or system", "does not exist", "is a link")
system_reasons = {p: reason(p, root=Path("/"), outside=True) or "" for p in ("/etc/x.mp3", "/proc/x.mp3", "/dev/x.mp3")}
check("3d /etc and /proc style paths are refused",
      all(any(words in why for words in SYSTEM_REFUSALS) for why in system_reasons.values()), str(system_reasons))
folders = files.refused_folders()
check("3e the list names the runtime and settings folders and ~/.ssh ~/.gnupg",
      os.path.realpath(_TMP / "run") in folders and os.path.realpath(_TMP / "cfg") in folders
      and os.path.realpath(_TMP / ".ssh") in folders and os.path.realpath(_TMP / ".gnupg") in folders)
check("3e2 the Mac's private folders are on the same list (~/Library, ~/.Trash, /System, /private/etc)",
      all(os.path.realpath(x) in folders for x in (_TMP / "Library", _TMP / ".Trash", "/System", "/private/etc",
                                                  "/Library/Keychains")))
mac_keychain = make(_TMP / "Library" / "Keychains", "login.mp3")
check("3e3 ... so a file in ~/Library/Keychains is refused even with --allow-outside-library",
      "settings, keys or system" in (reason(mac_keychain, root=Path("/"), outside=True) or ""),
      str(reason(mac_keychain, root=Path("/"), outside=True)))
check("3f a folder whose NAME merely starts the same is not mistaken for a refused one", files._inside("/a/bc/x", "/a/b") is False
      and files._inside("/a/b/x", "/a/b") is True)

# ---------------------------------------------------------------- 4. the library rule
outside = make(_TMP / "elsewhere", "away.mp3")
check("4a a file outside the library is refused by default", "outside your library" in (reason(outside) or ""))
check("4b ... and accepted with --allow-outside-library", reason(outside, outside=True) is None)
check("4c a file in a folder whose name only starts like the library is outside",
      "outside your library" in (reason(make(_TMP / "lib2", "x.mp3")) or ""))

# ---------------------------------------------------------------- 5. folder walks
walk = LIB / "walk"
make(walk, "a.mp3"), make(walk, "b.flac"), make(walk / "sub", "c.wav"), make(walk / "sub" / "deep", "d.opus")
make(walk, ".hidden.mp3"), make(walk / ".hdir", "e.mp3"), make(walk, "readme.txt", b"hi"), make(walk, "cover.jpg", b"\xff\xd8")
os.symlink(good, walk / "viaLink.mp3")
os.symlink(LIB / "p", walk / "dirLink")
found, err = collect([walk])
names = sorted(f.name for f in found.files)
check("5a a folder without --recursive takes only its own audio files", names == ["a.mp3", "b.flac"], str(names))
check("5b hidden entries are skipped and counted", found.skipped_hidden == 2, str(found.skipped_hidden))
check("5c non-audio files are skipped and counted", found.skipped_other == 2, str(found.skipped_other))
check("5d links inside a folder are refused, never followed", sorted(n for n, _ in found.refused) == ["dirLink", "viaLink.mp3"], str(found.refused))
found, err = collect([walk], recursive=True)
check("5e --recursive goes below", sorted(f.name for f in found.files) == ["a.mp3", "b.flac", "c.wav", "d.opus"])
check("5f the total size is the sum", found.total_bytes == sum(f.size for f in found.files))
files.GDRIVE_MAX_DEPTH = 1
found, err = collect([walk], recursive=True)
files.GDRIVE_MAX_DEPTH = constants.GDRIVE_MAX_DEPTH
check("5g the depth limit stops a deep tree", "d.opus" not in [f.name for f in found.files] and "c.wav" in [f.name for f in found.files])
files.GDRIVE_MAX_WALK = 3
found, err = collect([walk], recursive=True)
files.GDRIVE_MAX_WALK = constants.GDRIVE_MAX_WALK
check("5h a huge tree stops at the entry budget with a clear error", found is None and "Too many entries" in (err or ""), err)
check("5i a file listed AND inside a listed folder counts once", len(collect([walk, walk / "a.mp3"])[0].files) == 2)

# ---------------------------------------------------------------- 6. caps
many = LIB / "many"
for i in range(4):
    make(many, f"t{i}.mp3")
files.GDRIVE_MAX_FILES = 3
found, err = collect([many])
files.GDRIVE_MAX_FILES = constants.GDRIVE_MAX_FILES
check("6a too many files refuses the WHOLE job, saying nothing was uploaded", found is None and "Nothing was uploaded" in (err or ""), err)
files.GDRIVE_MAX_JOB_BYTES = 100
found, err = collect([many])
files.GDRIVE_MAX_JOB_BYTES = constants.GDRIVE_MAX_JOB_BYTES
check("6b too many bytes refuses the whole job", found is None and "Nothing was uploaded" in (err or ""), err)
check("6c within the caps it is fine", collect([many])[0] is not None and len(collect([many])[0].files) == 4)

# ---------------------------------------------------------------- 7. open_checked (ffprobe is real here)
have_ffmpeg = shutil.which("ffmpeg") is not None
real_dir = LIB / "real"
real_dir.mkdir()
real_wav = real_dir / "tone.wav"
if have_ffmpeg:
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", str(real_wav)], check=False,
                   stdin=subprocess.DEVNULL, timeout=60)
    real_wav.chmod(0o600)
if real_wav.exists():
    guarded = collect([real_wav])[0].files[0]
    with files.open_checked(guarded, LIB, False) as opened:
        data = real_wav.read_bytes()
        check("7a a real audio file passes the ffprobe check", True)
        check("7b read_at returns exactly the bytes asked, from the open file", opened.read_at(10, 20) == data[10:30]
              and opened.read_at(len(data) - 5, 50) == data[-5:])
        check("7c checksum() equals the file's MD5", opened.checksum() == hashlib.md5(data).hexdigest())
        check("7d unchanged() is true for a quiet file", opened.unchanged())
        real_wav.write_bytes(data + b"\x00")
        check("7e unchanged() turns false when the file grows", not opened.unchanged())
    check("7f the file descriptor is closed after the with block", opened.fd == -1)
    real_wav.write_bytes(data)
    real_wav.chmod(0o600)
    guarded = collect([real_wav])[0].files[0]
    time.sleep(0.01)
    os.utime(real_wav, ns=(guarded.mtime_ns + 5_000_000_000, guarded.mtime_ns + 5_000_000_000))
    try:
        files.open_checked(guarded, LIB, False)
        check("7g a file changed after the check is refused", False)
    except files.Refused as exc:
        check("7g a file changed after the check is refused", "changed" in str(exc), str(exc))
    real_wav.write_bytes(data)
    real_wav.chmod(0o600)
    guarded = collect([real_wav])[0].files[0]
    real_wav.unlink()
    os.symlink(good, real_wav)
    try:
        files.open_checked(guarded, LIB, False)
        check("7h a file swapped for a link after the check is refused", False)
    except files.Refused as exc:
        check("7h a file swapped for a link after the check is refused", "link" in str(exc) or "changed" in str(exc), str(exc))
    real_wav.unlink()
else:
    print("SKIP 7a-7h need ffmpeg to make a real audio file")
swap_dir = LIB / "swap"
swapped = make(swap_dir, "inside.mp3")
guarded_swap = collect([swapped])[0].files[0]
shutil.move(str(swap_dir), str(LIB / "swap-real"))
os.symlink(LIB / "swap-real", swap_dir)
try:
    files.open_checked(guarded_swap, LIB, False)
    check("7h2 a folder swapped for a link after the check is refused at open time", False)
except files.Refused as exc:
    check("7h2 a folder swapped for a link after the check is refused at open time", "link" in str(exc), str(exc))
junk = make(real_dir, "junk.mp3", MAGIC[".mp3"] + b"\x00" * 500)
try:
    files.open_checked(collect([junk])[0].files[0], LIB, False)
    check("7i right magic but junk inside: ffprobe refuses it", False)
except files.Refused as exc:
    check("7i right magic but junk inside: ffprobe refuses it", True, str(exc))
vid = real_dir / "video.m4a"
if have_ffmpeg:
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-f", "lavfi", "-i", "sine=d=1",
                    "-c:v", "mpeg4", "-c:a", "aac", "-f", "mp4", str(vid)], check=False, stdin=subprocess.DEVNULL, timeout=60)
if vid.exists() and vid.stat().st_size:
    vid.chmod(0o600)
    try:
        files.open_checked(collect([vid])[0].files[0], LIB, False)
        check("7j a file with a real video stream is refused", False)
    except files.Refused as exc:
        check("7j a file with a real video stream is refused", "video" in str(exc), str(exc))
else:
    print("SKIP 7j needs ffmpeg with an mpeg4 encoder")
saved_probe = convert._probe
convert._probe = lambda path: convert._Probe("mp3", 13 * 3600.0, 0, "mp3", 44100, 2, None, False)
try:
    files.open_checked(collect([make(real_dir, "long.mp3")])[0].files[0], LIB, False)
    check("7k audio longer than 12 hours is refused", False)
except files.Refused as exc:
    check("7k audio longer than 12 hours is refused", "12 hours" in str(exc), str(exc))
convert._probe = saved_probe

# ---------------------------------------------------------------- 8. refusal lines
lines = files.describe_refused([(f"f{i}", "why") for i in range(30)])
check("8a refusal lines are bounded with a count of the rest", len(lines) == 21 and "10 more" in lines[-1], str(lines[-1]))
check("8b a name with an escape code is made printable", "\x1b" not in files._shown("a\x1b[31mb"))

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
shutil.rmtree(_TMP, ignore_errors=True)
sys.exit(len(fails))
