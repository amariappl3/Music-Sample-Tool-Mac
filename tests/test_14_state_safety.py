"""tests/test_14_state_safety.py: a file the tool cannot read is never written over. No network.

Each check names what it guards against. Covers:
  1. the library index: a file that is there but cannot be read is left exactly as it was (it used to be
     treated as empty, and the next save wrote a file with one entry: 300 tracks became 1);
  2. the library index: a damaged file (not valid JSON) is kept as <name>.damaged-..., and a new one is started;
  3. the library index: a big index (over the old 10 MB limit) is read, not mistaken for an empty one;
  4. the saved queue: the same two rules;
  5. the leftover sweep: a backup made by RENAMING an old file looks new (its change time is new), so a
     second copy of the tool cannot restore or delete it while it is in use;
  6. opened logins left by a crashed process: a list naming process 0, a process that cannot exist, or a
     number that a different, newer process now holds, is swept; a list of a live process is not;
  7. start-up checks: a refusal or Ctrl-C there ends in one line (exit 1 / 130), never a traceback;
  8. a parked "login" answer for a track that is in the library by now keeps the file (no internal error);
  9. Convert in Replace mode: an index entry and a queue entry that reach the file through a link are
     pointed at the new file, not left behind;
 10. the index, queue and last-search files are flushed to disk (file and folder) and leave no temp file
     behind when a write fails;
 11. opened logins left by a crash are swept at the start of every command, at no cost to someone who never
     opened one (no folder is made, nothing is printed); on a Mac the FileVault warning is said when a saved
     login is decrypted onto the disk.
 12. libraries are checked before they load (a namespace package too; on a Mac keyring and psutil); the launcher
     looks at the environment's .pth files; the helper programs start with -I.

SAFE ON YOUR OWN MACHINE: a throw-away HOME and library folders under a temporary folder.
Run: python tests/test_14_state_safety.py   (as your normal account; prints PASS/FAIL; exit 1 on a failure)
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from pathlib import Path

if os.name != "posix":
    print("SKIP: these checks use POSIX file behaviour (modes, renames)")
    sys.exit(0)
if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root (root ignores file permissions)")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="t14-state-"))
(ROOT / "home").mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
os.environ.update(HOME=str(ROOT / "home"), XDG_CONFIG_HOME=str(ROOT / "cfg"), XDG_RUNTIME_DIR=str(RUN),
                  TMPDIR=str(ROOT))
sys.path.insert(0, str(PROJECT))

from types import SimpleNamespace  # noqa: E402

from ytmusic_cli import cli, convert, cookie_files, download, keyring_logins, library_moves, storage  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.models import QueueEntry  # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and remember a failure."""
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)


def vid(n: int) -> str:
    """A valid 11-character video id made from a number."""
    return f"V{n:010d}"


def quietly(fn):
    """Run fn() and return (its result, what it printed to stderr)."""
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        result = fn()
    return result, err.getvalue()


# ---- 1. the library index: a file that cannot be read is left alone --------------------------------------
print("1. library index: unreadable")
lib = ROOT / "lib1"
lib.mkdir()
index = storage.LibraryIndex(lib)
for n in range(300):
    index.record(vid(n), lib / f"{n}.m4a", title=f"Song {n}")
path = lib / storage._INDEX_NAME
before = path.read_bytes()
check("setup: 300 entries were saved", len(json.loads(before)) == 300)

path.chmod(0)                                       # the file exists, but this account cannot read it
fresh = storage.LibraryIndex(lib)                   # a new copy of the tool: it reads the file for the first time
_, warned = quietly(lambda: fresh.record(vid(999), lib / "new.m4a", title="New"))
path.chmod(0o600)
check("an unreadable index is not overwritten (300 entries survive)", path.read_bytes() == before)
check("the person is told the change was not saved", "NOT overwritten" in warned, warned[:200])
again = storage.LibraryIndex(lib)
quietly(lambda: again.record(vid(1000), lib / "1000.m4a", title="Later"))
check("once it is readable again, saving works and keeps every old entry",
      len(json.loads(path.read_bytes())) == 301)

# ---- 2. the library index: a damaged file is kept aside --------------------------------------------------
print("2. library index: damaged")
lib = ROOT / "lib2"
lib.mkdir()
path = lib / storage._INDEX_NAME
path.write_bytes(b'{"V0000000001": {"path": "/x/1.m4a", "artist": ')    # cut off, as after a crash
damaged_bytes = path.read_bytes()
index = storage.LibraryIndex(lib)
_, warned = quietly(lambda: index.record(vid(5), lib / "5.m4a", title="Five"))
kept = sorted(lib.glob(storage._INDEX_NAME + ".damaged-*"))
check("the damaged file is kept next to the new one", len(kept) == 1 and kept[0].read_bytes() == damaged_bytes,
      str(kept))
check("a new index holding the new entry was started", list(json.loads(path.read_bytes())) == [vid(5)])
check("the person is told where the old file went", "was damaged" in warned and ".damaged-" in warned, warned[:200])
quiet2 = quietly(lambda: storage.LibraryIndex(lib).record(vid(6), lib / "6.m4a", title="Six"))[1]
check("a second save does not move anything else aside",
      len(list(lib.glob(storage._INDEX_NAME + ".damaged-*"))) == 1 and quiet2 == "")

path.write_bytes(b"[1, 2, 3]")                      # valid JSON, but not an index
index = storage.LibraryIndex(lib)
quietly(lambda: index.record(vid(8), lib / "8.m4a", title="Eight"))
check("valid JSON of the wrong shape counts as damaged too", len(list(lib.glob(storage._INDEX_NAME + ".damaged-*"))) == 2)

# ---- 3. the library index: a big file is read ----------------------------------------------------------------
print("3. library index: bigger than the old 10 MB limit")
lib = ROOT / "lib3"
lib.mkdir()
big = {vid(n): {"path": f"/music/{n}.m4a", "artist": "A" * 120, "album": "B" * 120, "title": "T" * 120,
                "downloaded_at": 1700000000} for n in range(45000)}
(lib / storage._INDEX_NAME).write_text(json.dumps(big, indent=2))
size = (lib / storage._INDEX_NAME).stat().st_size
check("setup: the file is over 10 MB", size > 10 * 1024 * 1024, f"{size} bytes")
index = storage.LibraryIndex(lib)
quietly(lambda: index.record(vid(99999), lib / "x.m4a", title="X"))
saved = json.loads((lib / storage._INDEX_NAME).read_text())
check("a big index is loaded whole, and the new entry is added to it", len(saved) == 45001,
      f"{len(saved)} entries; damaged copies: {list(lib.glob('*.damaged-*'))}")

# ---- 4. the saved queue --------------------------------------------------------------------------------------------
print("4. the saved queue")
lib = ROOT / "lib4"
lib.mkdir()
queue = storage.PersistentQueue(lib)
queue.add([QueueEntry(video_id=vid(n), title=f"Q{n}") for n in range(20)])
qpath = lib / storage._QUEUE_NAME
qbefore = qpath.read_bytes()
qpath.chmod(0)
_, warned = quietly(lambda: storage.PersistentQueue(lib).add([QueueEntry(video_id=vid(77), title="late")]))
qpath.chmod(0o600)
check("an unreadable queue is not overwritten", qpath.read_bytes() == qbefore)
check("the person is told the change was not saved", "NOT overwritten" in warned, warned[:200])

qpath.write_bytes(b'{"version": 1, "entries": [')
damaged_q = qpath.read_bytes()
_, warned = quietly(lambda: storage.PersistentQueue(lib).add([QueueEntry(video_id=vid(78), title="after")]))
kept = sorted(lib.glob(storage._QUEUE_NAME + ".damaged-*"))
check("a damaged queue is kept aside and a new one started",
      len(kept) == 1 and kept[0].read_bytes() == damaged_q
      and [e.video_id for e in storage.PersistentQueue(lib).entries()] == [vid(78)])

# ---- 5. the leftover sweep and a backup made by a rename ------------------------------------------------
print("5. leftover sweep: a backup made by renaming an old file")
sweep_root = ROOT / "sweep"
album = sweep_root / "Artist" / "Album"
album.mkdir(parents=True)
LONG_AGO = time.time() - 30 * 24 * 3600
song = album / "Song.m4a"
song.write_bytes(b"OLD SONG")
os.utime(song, (LONG_AGO, LONG_AGO))                 # a month-old track ...
backup = album / ".Song.m4a.0badf00d.old"
os.replace(song, backup)                              # ... renamed into a backup name, as a Replace does
st = backup.lstat()
check("setup: the backup's modification time is a month old, its change time is not",
      st.st_mtime < time.time() - 7 * 24 * 3600 and st.st_ctime > time.time() - 60,
      f"mtime {st.st_mtime}, ctime {st.st_ctime}")
actions = library_moves.sweep_leftovers(sweep_root)
check("a second copy's sweep leaves the fresh backup alone (no restore, no delete)",
      backup.exists() and not song.exists() and actions == [], f"actions={actions}")
later = library_moves.sweep_leftovers(sweep_root, now=time.time() + 30 * 24 * 3600)
check("a month later the same backup is old enough, and is put back as the song",
      song.exists() and song.read_bytes() == b"OLD SONG" and not backup.exists(), f"actions={later}")

# ---- 6. opened logins left by a process that is gone ---------------------------------------------------------------------
print("6. opened logins left by a crashed process")
folder = keyring_logins._unlocked_dir()
name_a, name_b, name_c, name_d = (f"use-{n:016x}.txt" for n in (1, 2, 3, 4))
for name in (name_a, name_b, name_c, name_d):
    (folder / name).write_text("# Netscape HTTP Cookie File\n")
(folder / ".owner-0.list").write_text(name_a + "\n")                          # process 0 cannot exist
(folder / ".owner-4194304999.list").write_text(name_b + "\n")                 # too large for any system
parent = os.getppid()                                                           # a live process that is not us
(folder / f".owner-{parent}.list").write_text(name_c + "\n")                   # an older list: no start line
removed = keyring_logins._sweep_dead_owners()
check("lists of process 0 and of an impossible process are swept, with the logins they name",
      not (folder / ".owner-0.list").exists() and not (folder / name_a).exists()
      and not (folder / ".owner-4194304999.list").exists() and not (folder / name_b).exists(), f"removed={removed}")
check("a list with no start line, of a live process, is left alone",
      (folder / f".owner-{parent}.list").exists() and (folder / name_c).exists())

(folder / f".owner-{parent}.list").write_text("start=1.0\n" + name_d + "\n")  # the id is live, but a different process
(folder / name_c).unlink()
removed = keyring_logins._sweep_dead_owners()
check("a live process id that started at another time is a newer process: the old list is swept",
      not (folder / f".owner-{parent}.list").exists() and not (folder / name_d).exists(), f"removed={removed}")

(folder / name_d).write_text("# Netscape HTTP Cookie File\n")
keyring_logins._UNLOCKED_COPIES.append(folder / name_d)
keyring_logins._write_owner_list()
mine = folder / f".owner-{os.getpid()}.list"
words = mine.read_text().split() if mine.exists() else []
check("this process's own list is written, names its login, and is judged as a live process",
      bool(words) and name_d in words and keyring_logins._owner_has_ended(os.getpid(), words) is False, str(words))
keyring_logins._UNLOCKED_COPIES.clear()
with contextlib.suppress(OSError):
    mine.unlink()

# ---- 7. start-up checks end in one line ---------------------------------------------------------------------------------
print("7. start-up errors and Ctrl-C")
real_prepare = cli._prepare_run
try:
    def refuse(args, debug):
        """Stand in for the start-up checks: refuse, as a folder another account can write to does."""
        raise YTMusicWrapperError("the library folder can be changed by another account")

    cli._prepare_run = refuse
    code, err = quietly(lambda: cli.main(["help"]))
    check("a refused start-up check prints one 'Error:' line and exits 1",
          code == 1 and err.strip().startswith("Error:") and "Traceback" not in err, f"{code} {err[:150]!r}")

    def interrupted(args, debug):
        """Stand in for the start-up checks when the person presses Ctrl-C during them."""
        raise KeyboardInterrupt

    cli._prepare_run = interrupted
    code, err = quietly(lambda: cli.main(["help"]))
    check("Ctrl-C during the start-up checks says 'Cancelled.' and exits 130",
          code == 130 and "Cancelled" in err and "Traceback" not in err, f"{code} {err[:150]!r}")
finally:
    cli._prepare_run = real_prepare

# ---- 8. a login answer for a track that is already in the library -------------------------------------------
print("8. a parked login answer after the track was downloaded")
lib8 = ROOT / "lib8"
lib8.mkdir()
here = lib8 / "Artist" / "Album" / "Song.m4a"
here.parent.mkdir(parents=True)
here.write_bytes(b"AUDIO")
task8 = SimpleNamespace(number=1, total=1, url="https://music.youtube.com/watch?v=V0000000001", video_id=vid(1))
result8 = download._settle_existing_track(task8, None, None, here, mode="ask", answer="login")
check("the file is kept and the track counts as done (it used to raise 'internal error: no such answer')",
      result8 is not None and result8[1] is True and "kept" in result8[2], str(result8))
try:
    download._settle_existing_track(task8, None, None, here, mode="ask", answer="nonsense")
    raised = False
except RuntimeError:
    raised = True
check("an answer that does not exist is still refused loudly", raised)

# ---- 9. Convert in Replace mode, through a link -----------------------------------------------------------------------
print("9. convert replace: the index and the queue follow the new file through a link")
real9 = ROOT / "real9"
real9.mkdir()
(real9 / "a.m4a").write_bytes(b"OLD")
(real9 / "a.opus").write_bytes(b"NEW")
link9 = ROOT / "link9"
os.symlink(real9, link9)
index9 = storage.LibraryIndex(real9)
index9.record(vid(1), real9 / "a.m4a", title="A")                     # the index spells the path one way ...
queue9 = storage.PersistentQueue(real9)
queue9.add([QueueEntry(video_id=vid(1), title="A", target=str(link9 / "a.m4a"), source="local")])   # ... the queue another
convert._follow_in_library(link9 / "a.m4a", link9 / "a.opus", real9.resolve())   # and convert a third
entry9 = json.loads((real9 / storage._INDEX_NAME).read_text())[vid(1)]
check("the index entry now names the converted file", Path(entry9["path"]).name == "a.opus", entry9["path"])
targets9 = [e.target for e in storage.PersistentQueue(real9).entries()]
check("the queue entry now plays the converted file", [Path(t).name for t in targets9] == ["a.opus"], str(targets9))
check("nothing still points at the original", not any(Path(t).name == "a.m4a" for t in targets9)
      and Path(entry9["path"]).name != "a.m4a")

# ---- 10. writes are flushed, and a failed write leaves no temp file ------------------------------------------
print("10. durable writes")
lib10 = ROOT / "lib10"
lib10.mkdir()
synced: list[int] = []
real_fsync = os.fsync
os.fsync = lambda fd: (synced.append(fd), real_fsync(fd))[1]
try:
    storage.LibraryIndex(lib10).record(vid(1), lib10 / "x.m4a", title="X")
finally:
    os.fsync = real_fsync
check("saving the index flushes the file and its folder (two fsync calls)", len(synced) >= 2, f"{len(synced)} calls")
before10 = (lib10 / storage._INDEX_NAME).read_bytes()
try:
    storage._write_json_atomic(lib10 / storage._INDEX_NAME, {"bad": object()}, prefix=".yt-index-")
    failed10 = False
except (TypeError, ValueError):
    failed10 = True
check("a value that cannot be written raises, leaves the old file as it was, and leaves no temp file",
      failed10 and (lib10 / storage._INDEX_NAME).read_bytes() == before10
      and not [p for p in lib10.iterdir() if p.name.startswith(".yt-index-")],
      str(sorted(p.name for p in lib10.iterdir())))

# ---- 11. the start-up sweep of opened logins, and the Mac disk warning ---------------------------------------
print("11. start-up sweep of opened logins")
rt11 = ROOT / "rt11"
tmp11 = ROOT / "tmp11"
for folder in (rt11, tmp11):
    folder.mkdir(mode=0o700)
saved_env = {k: os.environ.get(k) for k in ("XDG_RUNTIME_DIR", "TMPDIR")}
os.environ["XDG_RUNTIME_DIR"], os.environ["TMPDIR"] = str(rt11), str(tmp11)
try:
    swept = keyring_logins._sweep_dead_owners()
    check("with no folder of opened logins the sweep does nothing and makes no folder",
          swept == 0 and not list(rt11.iterdir()) and not list(tmp11.iterdir()),
          str([p.name for p in list(rt11.iterdir()) + list(tmp11.iterdir())]))
    calls11: list[str] = []
    real_sweep = cli._sweep_dead_owners
    saved_cli = (cli._reap_orphan_mpv, cli._validate_mpv_ytdl_options, cli._ytdlp_isolated,
                 cli._needs_ytdlp_check, cli.library_root_from_arg)
    cli._sweep_dead_owners = lambda: calls11.append("sweep") or 0
    cli._reap_orphan_mpv = lambda: None
    cli._validate_mpv_ytdl_options = lambda: None
    cli._ytdlp_isolated = lambda: None
    cli._needs_ytdlp_check = lambda args: False

    def refuse_folder(arg):
        """Stand in for the library folder check: refuse, so _prepare_run stops right after the sweep."""
        raise YTMusicWrapperError("refused for this test")

    cli.library_root_from_arg = refuse_folder
    try:
        quietly(lambda: cli._prepare_run(SimpleNamespace(command="status", outdir="x"), False))
        quietly(lambda: cli._prepare_run(SimpleNamespace(command="help", outdir="x"), False))
    finally:
        cli._sweep_dead_owners = real_sweep
        (cli._reap_orphan_mpv, cli._validate_mpv_ytdl_options, cli._ytdlp_isolated,
         cli._needs_ytdlp_check, cli.library_root_from_arg) = saved_cli
    check("a real command sweeps leftover logins at start; `help` does not", calls11 == ["sweep"], str(calls11))
    if hasattr(cookie_files, "_warn_disk_not_encrypted"):               # the Mac copy only
        said11: list[str] = []
        real_said, real_fv = cookie_files._say_once_a_day, cookie_files.filevault_on
        cookie_files._say_once_a_day = lambda key, message: said11.append(message)
        try:
            cookie_files.filevault_on = lambda: False
            cookie_files._warn_disk_not_encrypted()
            cookie_files.filevault_on = lambda: None
            cookie_files._warn_disk_not_encrypted()
            cookie_files.filevault_on = lambda: True
            cookie_files._warn_disk_not_encrypted()
        finally:
            cookie_files._say_once_a_day, cookie_files.filevault_on = real_said, real_fv
        check("FileVault off or unknown: the warning is said; FileVault on: it is not",
              len(said11) == 2 and "is off" in said11[0] and "could not be checked" in said11[1], str(said11))
finally:
    for key, value in saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

# ---- 12. libraries and the launcher, checked before they run ------------------------------------------------------
print("12. library checks, launcher, child flags")
import importlib  # noqa: E402
import inspect  # noqa: E402
import subprocess  # noqa: E402
import sys as _sys  # noqa: E402

from ytmusic_cli import constants as _constants, downloader_client, playback  # noqa: E402

lib12 = ROOT / "lib12"
(lib12 / "nspkg_a" / "inner").mkdir(parents=True)
(lib12 / "nspkg_a" / "inner" / "mod.py").write_text("X = 1\n")             # a namespace package: no __init__.py
(lib12 / "plainpkg").mkdir()
(lib12 / "plainpkg" / "__init__.py").write_text("X = 1\n")
_sys.path.insert(0, str(lib12))
importlib.invalidate_caches()
try:
    _constants._check_library.cache_clear()
    _constants._check_library("plainpkg")
    _constants._check_library("nspkg_a")
    check("a package and a namespace package that only you can change pass", True)
    os.chmod(lib12 / "nspkg_a" / "inner" / "mod.py", 0o666)
    _constants._check_library.cache_clear()
    try:
        _constants._check_library("nspkg_a")
        refused12 = ""
    except YTMusicWrapperError as exc:
        refused12 = str(exc)
    check("a namespace package with a file others can change is refused (it was skipped before)",
          "Refusing to load nspkg_a" in refused12, refused12)
finally:
    _sys.path.remove(str(lib12))
    _constants._check_library.cache_clear()

groups12 = _constants._LIBRARY_GROUPS
if hasattr(cookie_files, "_warn_disk_not_encrypted"):                    # the Mac copy only
    check("keyring (with jaraco and more_itertools) and psutil are checked before they load",
          groups12.get("keyring") == ("keyring", "jaraco", "more_itertools") and groups12.get("psutil") == ("psutil",),
          str(sorted(groups12)))

source = inspect.getsource(downloader_client)
check("the background downloader starts Python with -I -S (no PYTHON* variable, user folder or unchecked .pth file)",
      '[sys.executable, "-I", "-S", str(_entry_script())' in source and '[sys.executable, "-P"' not in source)
# Review L2: the look-ahead helper starts as the launcher starts the program, -I -S. (15.0.2 had kept it on -P after
# a flaky speed test with -I on one laptop; the speed test now runs with YTMUSIC_NO_PREFETCH, and -I -S starts as
# fast as -P: about 100 ms either way.)
check("the look-ahead helper starts Python with -I -S",
      '[sys.executable, "-I", "-S", str(_entry_script()), "_prefetch"' in inspect.getsource(playback))

launcher = Path(__file__).resolve().parent.parent / "ytmusic"
text12 = launcher.read_text()
check("the launcher starts the program with -I -S (the entry file checks .pth and sitecustomize files, then runs them)",
      'exec "$PY" -I -S "$ENTRY"' in text12 and 'exec "$PY" -P "$ENTRY"' not in text12)
check("the self-check starts the stress script with -P (its own folder is not put first on the search path)",
      'exec "$PY" -P "$DIR/tests/stress_' in text12)
# S-L1 / review L2: the Python programs started around mpv (yt-dlp's launcher, the helper that runs it) use -I,
# which includes -P: with -c Python would put the current folder first on the search path, and -I also ignores
# PYTHON* variables (mpv passes on its whole environment) and the user site folder.
import ytmusic_cli.tool_commands as _tool_commands12, ytmusic_cli.ytdl_launcher as _ytdl_launcher12  # noqa: E402
check("yt-dlp's launcher script for mpv starts Python with -I -c",
      "-I -c {shlex.quote(bootstrap)}" in inspect.getsource(_tool_commands12._ytdlp_for_mpv))
check("our own yt-dlp calls start Python with -I -c", '[sys.executable, "-I", "-c", _YTDLP_BOOTSTRAP]'
      in inspect.getsource(_tool_commands12._ytdlp_command))
check("the launcher program's yt-dlp child starts Python with -I -c and a short environment",
      '[sys.executable, "-I", "-c", BOOT]' in inspect.getsource(_ytdl_launcher12.resolve)
      and "env=child_env()" in inspect.getsource(_ytdl_launcher12.resolve))
check("the self-check, which starts Python normally, refuses unsafe .pth and sitecustomize files first",
      "site-packages/*.pth" in text12 and "sitecustomize.*" in text12 and "usercustomize.*" in text12)
check("the self-check checks tests/ before running it",
      'paths_are_safe refuse "$DIR/tests" "$DIR/tests/stress_15_4_1.py"' in text12)
shell12 = subprocess.run(["sh", "-n", str(launcher)], capture_output=True, text=True)
check("the launcher is valid shell", shell12.returncode == 0, shell12.stderr)

# the optional tracker's byte-code folder is checked like the tracker file itself
here12 = ROOT / "here12"
(here12 / "Subprocesses" / "__pycache__").mkdir(parents=True)
(here12 / "Subprocesses" / "yt_tracker.py").write_text("# a tracker with none of the expected names\n")
real_here = _constants._HERE
_constants._HERE = here12
try:
    os.chmod(here12 / "Subprocesses" / "__pycache__", 0o777)
    _, err_unsafe = quietly(_constants._load_tracker)
    os.chmod(here12 / "Subprocesses" / "__pycache__", 0o700)
    _, err_safe = quietly(_constants._load_tracker)
finally:
    _constants._HERE = real_here
check("a __pycache__ folder others can change stops the tracker from loading, and the warning names it",
      "__pycache__" in err_unsafe and "Running untracked" in err_unsafe, err_unsafe)
check("... a safe one does not (the tracker is then judged on its own content)",
      "__pycache__" not in err_safe, err_safe)

print("all passed" if not fails else f"{len(fails)} failed: {fails}", flush=True)
sys.exit(1 if fails else 0)
