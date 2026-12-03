#!/usr/bin/env python3
"""tests/test_14_review_fixes.py: the fixes of 15.0.1 (the code review's findings).

Run:  python3 tests/test_14_review_fixes.py
Every test uses throw-away folders for HOME, the runtime folder and the
config, so your real settings, logins and library are never touched.

1. S1  decrypted cookie copies never reach a disk: they go only into the
       runtime folder (memory); a killed run's left-over copies are swept.
2. B3  `download stop` takes the dropped questions off the job's "waiting" count.
3. B4  a job report that cannot be saved is kept, retried, and shown by `download --status`.
4. B5  Play queue refreshes targets without erasing an entry added at the same time.
5. B6  `queue remove` edits mpv's playlist only when it holds exactly the queue it removed from.
6. S5  two downloads of one title that finish together never replace each other.
7. B7-B11  children are reaped, descriptors closed, the tracker's errors wrapped, the
       opened-login list safe across threads, a job that raises SystemExit does not leave the window busy.

15.0.2 (each section is named "15.0.2 <item>" in the output):
   B5  test files exit 0 or 1, never a failure count;   S3  every ffmpeg call opens plain files only
   S2  a typed password lives for one unlock or one seal, never the whole process
   B4  a stopping downloader never runs a video another thread owns
   B2  a playlist that lists a video twice downloads it once
   B3  a private mpv is ended on Ctrl-C and on errors
   B6  report and banner files are written outside the session lock
   B7  no sys.exit at import, non-UTF-8 yt-dlp text, over-long mpv lines, partial `queue add`
   S1  the entry file drops its own folder from the import path and checks the project folder
   notes  what `cookies status` and `help cookies` say matches what the code does
"""

import contextlib
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

SCRATCH = Path(tempfile.mkdtemp(prefix="t1501-"))
HOME = SCRATCH / "home"
RUN = SCRATCH / "run"
HOME.mkdir()
RUN.mkdir(mode=0o700)
os.environ.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUN), XDG_CONFIG_HOME=str(SCRATCH / "cfg"))
os.environ.pop("MPV_YTDL_COOKIES", None)

from ytmusic_cli import cookie_files, hardening  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def dead_pid() -> int:
    """The id of a process that has already ended."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def refused(call) -> str:
    """The message of the YTMusicWrapperError that `call` raises, or '' when it does not raise."""
    try:
        call()
    except YTMusicWrapperError as exc:
        return str(exc)
    return ""


# ---------------------------------------------------------------- 1. S1
print("1. decrypted cookie copies stay in memory")
SECRET = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tsecret\n"
cookie_files._cookie_file_bytes = lambda src: SECRET          # stands in for the gpg step
SAVED = ".enc" if cookie_files._is_encrypted_profile("x.enc") else ".gpg"      # a saved login is .gpg on Linux, .enc on a Mac
profile = SCRATCH / f"work{SAVED}"
profile.write_bytes(b"x")
plain = SCRATCH / "cookies.txt"
plain.write_bytes(SECRET)

copy = cookie_files._private_cookie_copy(str(profile), "run-1.txt")
check("with a runtime folder, a saved profile is copied into it", copy.is_relative_to(RUN) and copy.read_bytes() == SECRET)
check("the copy is 0600", stat.S_IMODE(copy.stat().st_mode) == 0o600)
copy.unlink()

del os.environ["XDG_RUNTIME_DIR"]
real_temp = getattr(hardening, "user_temp_dir", None)
if real_temp is not None:                       # a Mac also has its private per-user temp folder: take it away too
    hardening.user_temp_dir = lambda: None
hardening._private_state_dir.cache_clear()
message = refused(lambda: cookie_files._private_cookie_copy(str(profile), "run-2.txt"))
check("without a runtime folder, a saved profile is refused with a clear message",
      "XDG_RUNTIME_DIR" in message and "desktop session" in message, message)
check("... and nothing was written below the cache folder",
      not (HOME / ".cache").exists() or not any(p.is_file() for p in (HOME / ".cache").rglob("*")))
disk_folder = HOME / ".cache" / "ytmusic-cli" / "mpv" / "ytm-abc"
disk_folder.mkdir(parents=True, mode=0o700)
message = refused(lambda: cookie_files._private_cookie_copy(str(profile), "mpv-cookies.txt", disk_folder))
check("mpv's own folder on disk is refused too (the folder falls back to cache without a runtime folder)",
      "XDG_RUNTIME_DIR" in message and not (disk_folder / "mpv-cookies.txt").exists(), message)
copy = cookie_files._private_cookie_copy(str(plain), "run-3.txt")
check("a plain cookies.txt (already plain text) may still be copied to cache",
      copy.read_bytes() == SECRET and ".cache" in copy.parts)
copy.unlink()
os.environ["XDG_RUNTIME_DIR"] = str(RUN)
if real_temp is not None:
    hardening.user_temp_dir = real_temp
hardening._private_state_dir.cache_clear()

link_target = SCRATCH / "elsewhere"
link_target.mkdir(mode=0o700)
(RUN / "ytmusic-cli" / "mpvlink").symlink_to(link_target)
message = refused(lambda: cookie_files._private_cookie_copy(str(profile), "x.txt", RUN / "ytmusic-cli" / "mpvlink"))
check("a link inside the runtime folder that points out of it is not taken as memory and nothing is written through it",
      bool(message) and not (link_target / "x.txt").exists(), message)

print("   the sweep")
folder = RUN / "ytmusic-cli" / "cookies"
folder.mkdir(parents=True, exist_ok=True, mode=0o700)
gone = dead_pid()
mine = folder / f"run-{os.getpid()}-{'a' * 16}.txt"
stale = folder / f"run-{gone}-{'b' * 16}.txt"
old_format_old = folder / f"run-{'c' * 16}.txt"
old_format_new = folder / f"run-{'d' * 16}.txt"
other_name = folder / "keep-me.txt"
for path in (mine, stale, old_format_old, old_format_new, other_name):
    path.write_bytes(SECRET)
long_ago = time.time() - 7200
os.utime(old_format_old, (long_ago, long_ago))
planted = folder / f"run-{gone}-{'e' * 16}.txt.target"
planted.write_bytes(b"not a cookie copy")
linked = folder / f"run-{gone}-{'f' * 16}.txt"
linked.symlink_to(planted)

count = cookie_files._sweep_cookie_copies()
check("a copy of a run that no longer exists is deleted", not stale.exists())
check("a copy of a run that is still alive is kept", mine.exists())
check("an older-format copy more than an hour old is deleted; a newer one is kept",
      not old_format_old.exists() and old_format_new.exists())
check("a file with another name is never touched", other_name.exists())
check("a link is never followed or deleted", linked.is_symlink() and planted.exists())
check("the sweep says how many it deleted", count == 2, str(count))
check("a second sweep finds nothing", cookie_files._sweep_cookie_copies() == 0)

seen: list[str] = []
real_location = cookie_files._cookie_location
cookie_files._cookie_location = lambda text: ("file", str(plain))
stale2 = folder / f"run-{gone}-{'1' * 16}.txt"
stale2.write_bytes(SECRET)
with cookie_files._cookie_copy("whatever") as chosen:
    path = Path(chosen[1])
    seen.append(path.name)
    inside = path.exists()
check("a run makes its copy as run-<its pid>-<random>.txt and deletes it afterwards",
      inside and seen[0].startswith(f"run-{os.getpid()}-") and not path.exists(), seen[0])
check("starting a run also sweeps the copies of killed runs", not stale2.exists())
cookie_files._cookie_location = real_location


# ---------------------------------------------------------------- 2-3. B3, B4
import errno  # noqa: E402
import threading  # noqa: E402

from ytmusic_cli import background, commands_download, commands_queue, downloader_client  # noqa: E402
from ytmusic_cli.download_types import Question, TrackTask  # noqa: E402
from ytmusic_cli.models import QueueEntry  # noqa: E402
from ytmusic_cli.storage import PersistentQueue  # noqa: E402

background.DownloaderSession._release_unlocked = lambda self, everything=False: None   # no login files here
_REAL_SYNC_ATTENTION = background.DownloaderSession._sync_attention                       # B6 tests the real one
background.DownloaderSession._sync_attention = lambda self: None                        # no banner or notice
background.prune_old_logs = lambda: None
lib = SCRATCH / "library"
lib.mkdir()
task = TrackTask(video_id="AAAAAAAAAAA", url="https://music.youtube.com/watch?v=AAAAAAAAAAA",
                 title="Song", library_root=str(lib), number=1, total=1)


def report_of(job: int) -> dict:
    """The saved report of one job ({} if none)."""
    return next((r for r in downloader_client._load_reports() if r["job"] == job), {})


print("2. download stop and the questions that wait")
session = background.DownloaderSession()
session._report(7, label="song", tracks=1, ok=0, parked=1)         # the job's own report: one question waits
session._park(7, task, Question("exists", {"path": "x"}))
check("before the stop the job says one question waits", report_of(7).get("parked") == 1, str(report_of(7)))
answer = session.stop()
check("stop says one question was dropped", answer.get("discarded_questions") == 1, str(answer))
check("... and the job no longer says it waits for an answer (before: 'waiting' until the report expired)",
      report_of(7).get("parked") == 0, str(report_of(7)))
check("... and the report says why the track has no result",
      any("stopped" in f["error"] for f in report_of(7).get("failed", [])), str(report_of(7).get("failed")))

print("3. a report that cannot be saved")
session = background.DownloaderSession()
real_write = downloader_client._atomic_write_private


def full_disk(path, data):
    """Stands in for a disk that refuses the write."""
    raise OSError(errno.ENOSPC, "No space left on device")


downloader_client._atomic_write_private = full_disk
check("_save_report says False when the disk refuses (before: it hid the failure)",
      downloader_client._save_report({"job": 90, "label": "x", "tracks": 1, "ok": 1, "parked": 0, "answered": 0,
                                      "auto": 0, "notes": [], "failed": [], "when": int(time.time())}) is False)
session._report(31, label="song", tracks=1, ok=1)
check("the session keeps the report it could not write", len(session.unsaved_reports) == 1)
check("the status says so", session.status().get("unsaved_reports") == 1)
lines = commands_download._status_lines({"threads": [], "questions": [], "unsaved_reports": 1})
check("`download --status` shows a warning line", any("could not be written to disk" in line for line in lines), str(lines))
downloader_client._atomic_write_private = real_write
session._report(32, label="song", tracks=1, ok=1)
check("when the disk works again, the kept report is written with the next one",
      report_of(31).get("ok") == 1 and report_of(32).get("ok") == 1 and not session.unsaved_reports,
      f"{report_of(31)} {report_of(32)} {session.unsaved_reports}")
threads = []
for n in range(40, 48):
    threads.append(threading.Thread(target=session._report, args=(n,), kwargs={"label": "song", "tracks": 1, "ok": 1}))
for t in threads:
    t.start()
for t in threads:
    t.join(20)
check("many reports at once all arrive (none lost to the retry list)",
      all(report_of(n).get("ok") == 1 for n in range(40, 48)))

# ---------------------------------------------------------------- 4. B5
print("4. Play queue and an entry added at the same time")
root = SCRATCH / "queue-root"
root.mkdir()


def remote(n: int) -> QueueEntry:
    """A remote queue entry for track n."""
    video = f"Trk{n:08d}"
    return QueueEntry(video_id=video, title=f"Song {n}", artist="Band",
                      target=f"https://music.youtube.com/watch?v={video}", source="remote")


def local_of(entry: QueueEntry, base: Path) -> QueueEntry:
    """The same track after it was downloaded (a real file inside the library folder `base`)."""
    file = base / f"{entry.video_id}.m4a"
    file.write_bytes(b"x")
    return QueueEntry(video_id=entry.video_id, title=entry.title, artist=entry.artist, album=entry.album,
                      target=str(file), source="local")


queue = PersistentQueue(root)
queue.add([remote(1), remote(2)])
seen = queue.entries()
PersistentQueue(root).add([remote(3)])                                   # another terminal, meanwhile
changed = queue.refresh_targets([(seen[0], local_of(seen[0], root))])
now = PersistentQueue(root).entries()
check("the refreshed entry changed", changed == 1 and now[0].source == "local" and now[0].target.endswith(".m4a"))
check("an entry added meanwhile is still there (before: erased by replace_all)",
      [e.video_id for e in now] == [e.video_id for e in (remote(1), remote(2), remote(3))],
      str([e.video_id for e in now]))
PersistentQueue(root).remove(2)                                          # removed meanwhile
check("an entry removed meanwhile is simply skipped",
      queue.refresh_targets([(seen[1], local_of(seen[1], root))]) == 0)
check("the other entries are untouched", [e.video_id for e in PersistentQueue(root).entries()]
      == [remote(1).video_id, remote(3).video_id])

root2 = SCRATCH / "queue-root2"
root2.mkdir()
q2 = PersistentQueue(root2)
q2.add([remote(1), remote(2)])
real_replace_all, real_refresh = PersistentQueue.replace_all, commands_queue._refresh_targets


def refresh_then_race(entries, library):
    """The library search: meanwhile another command adds track 3."""
    PersistentQueue(root2).add([remote(3)])
    return [local_of(entries[0], root2), entries[1]], True


class StubSession:
    """Stands in for mpv: stops queue_start right after the stored queue was refreshed."""

    @classmethod
    def refresh(cls, **kw):
        """Never starts mpv."""
        raise YTMusicWrapperError("stub: mpv not started")

    @classmethod
    def reconnect(cls):
        """No mpv is running."""
        return None


PersistentQueue.replace_all = lambda *a, **k: (_ for _ in ()).throw(AssertionError("queue_start must not replace the whole queue"))
commands_queue._refresh_targets = refresh_then_race
real_mpv = commands_queue.MpvSession
commands_queue.MpvSession = StubSession
try:
    message = refused(lambda: commands_queue.queue_start(root2))
finally:
    commands_queue.MpvSession = real_mpv
    commands_queue._refresh_targets = real_refresh
    PersistentQueue.replace_all = real_replace_all
final = PersistentQueue(root2).entries()
check("queue_start went on to start mpv (the stub's refusal reached us)", "stub: mpv not started" in message, message)
check("queue_start keeps the entry added while it refreshed (3 tracks, the first one now a file)",
      [e.video_id for e in final] == [remote(n).video_id for n in (1, 2, 3)] and final[0].source == "local",
      str([(e.video_id, e.source) for e in final]))

# ---------------------------------------------------------------- 5. B6
print("5. queue remove and mpv's playlist")
root3 = SCRATCH / "queue-root3"
root3.mkdir()
q3 = PersistentQueue(root3)
q3.add([remote(1), remote(2), remote(3)])
gone, before = q3.remove(2)
check("remove returns the entry and the IDs of the queue it removed from",
      gone.video_id == remote(2).video_id and before == [remote(n).video_id for n in (1, 2, 3)], str(before))
message = refused(lambda: q3.remove(1, expected_video_id=remote(9).video_id))
check("a window that saw another track as entry 1 gets 'changed in the meantime', and nothing is removed",
      "changed in the meantime" in message and len(PersistentQueue(root3).entries()) == 2, message)
gone, _ = q3.remove(1, expected_video_id=remote(1).video_id)
check("with the right track it removes", gone.video_id == remote(1).video_id)


class FakeMpv:
    """An mpv whose playlist is the given links; records what was removed."""

    def __init__(self, links):
        self.links = links
        self.removed = []

    def playlist_targets(self):
        """The playlist."""
        return list(self.links)

    def remove_index(self, index0):
        """Remember the removal."""
        self.removed.append(index0)

    def close(self):
        """Nothing to close."""


def link(n: int) -> str:
    """The link mpv holds for track n."""
    return remote(n).target


def run_remove(links, number=2):
    """Queue of tracks 1-3, remove `number` with an mpv holding `links`; returns (result, fake)."""
    root = SCRATCH / f"rm-{secrets_token()}"
    root.mkdir()
    PersistentQueue(root).add([remote(1), remote(2), remote(3)])
    fake = FakeMpv(links)
    real = commands_queue.MpvSession.reconnect
    commands_queue.MpvSession.reconnect = classmethod(lambda cls: fake)
    try:
        return commands_queue.queue_remove(root, number), fake
    finally:
        commands_queue.MpvSession.reconnect = real


def secrets_token() -> str:
    """A short random name for a scratch folder."""
    import secrets
    return secrets.token_hex(4)


result, fake = run_remove([link(1), link(2), link(3)])
check("mpv holds exactly the queue: its entry is removed too", result.synced and fake.removed == [1])
result, fake = run_remove([link(3), link(2), link(1)])
check("mpv holds the same tracks in another order (same length): NOT touched (before: the wrong track was removed)",
      not result.synced and fake.removed == [], str(fake.removed))
result, fake = run_remove([link(1), link(2)])
check("mpv holds fewer tracks: not touched", not result.synced and fake.removed == [])
result, fake = run_remove([link(1), link(2), "https://music.youtube.com/watch?v=Other000001"])
check("mpv holds another track in place of one: not touched", not result.synced and fake.removed == [])
check("the stored queue is changed in every case", result.total == 2)


# ---------------------------------------------------------------- 6. S5
print("6. two downloads of the same title at the same moment")
from ytmusic_cli import library_moves  # noqa: E402

library = SCRATCH / "dl-library"
(library / "Artist" / "Album").mkdir(parents=True)
results: list = []
errors: list = []
barrier = threading.Barrier(12)


def finish(n: int) -> None:
    """One download finishing: its file waits in its own staging folder, then moves into the album folder."""
    stage = SCRATCH / f"stage-{n}"
    stage.mkdir()
    src = stage / "Song.m4a"
    src.write_bytes(f"track {n}".encode())
    barrier.wait()
    try:
        results.append(library_moves._move_into_category(src, library / "Artist" / "Album", library))
    except Exception as exc:  # noqa: BLE001 - the test reports it
        errors.append(exc)


threads = [threading.Thread(target=finish, args=(n,)) for n in range(12)]
for t in threads:
    t.start()
for t in threads:
    t.join(60)
files = sorted((library / "Artist" / "Album").iterdir())
check("12 downloads of the same title at once: no error", not errors, str(errors[:1]))
check("... 12 different files (before: some replaced others)", len(files) == 12 and len(set(results)) == 12,
      f"{len(files)} files, {len(set(results))} names")
check("... and every download's own content is there", sorted(f.read_bytes() for f in files)
      == sorted(f"track {n}".encode() for n in range(12)))
check("... no empty placeholder is left", all(f.stat().st_size > 0 for f in files))
lone = SCRATCH / "lone"
lone.mkdir()
(lone / "Song.m4a").write_bytes(b"x")
there = library_moves._move_into_category(lone / "Song.m4a", library / "Artist" / "Album2", library)
check("a first download keeps its plain name", there.name == "Song.m4a" and there.read_bytes() == b"x")

# ---------------------------------------------------------------- 7. B7-B11
print("7. reaping, descriptors, the tracker, the opened-login list, SystemExit in a job")
import socket  # noqa: E402

from ytmusic_cli import keyring_logins, storage, ytmusic_api  # noqa: E402
from ytmusic_cli.playback import MpvSession  # noqa: E402

child = subprocess.Popen([sys.executable, "-c", "pass"])
hardening._reap_child(child)
deadline = time.monotonic() + 15
while child.returncode is None and time.monotonic() < deadline:     # the reaper thread's wait() sets it
    time.sleep(0.05)
check("B7 a child nobody waits for is collected by the reaper (no <defunct> left)",
      child.returncode == 0)

read_end, write_end = os.pipe()
pipe = os.fdopen(read_end, "rb")
os.close(write_end)
session = MpvSession(None, None, pipe)
session.close()
check("B8 closing an mpv session also closes mpv's stderr pipe (before: one descriptor leaked per mpv)",
      pipe.closed and session._stderr_pipe is None)

closed_by_us: list[bool] = []
real_socket = socket.socket


class Watching(real_socket):
    """A socket that notes whether it was closed on purpose."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.flag = False
        closed_by_us.append(False)
        self.slot = len(closed_by_us) - 1

    def close(self):
        """Close and remember."""
        closed_by_us[self.slot] = True
        super().close()


root4 = SCRATCH / "queue-root4"
root4.mkdir()
q4 = PersistentQueue(root4)
q4.add([remote(1)])
q4.set_session_id("old-session")
real_last = storage._read_last_socket
storage._read_last_socket = lambda: SCRATCH / "no-such-mpv.sock"
socket.socket = Watching
try:
    q4.reconcile_on_startup()
finally:
    socket.socket = real_socket
    storage._read_last_socket = real_last
check("B8 the probe socket for a dead mpv is closed even though connect failed",
      closed_by_us == [True] and q4.session_id() is None, str(closed_by_us))


class FakeTracker:
    """A tracker whose bookkeeping breaks in an unexpected way."""

    class SafetyBufferBreachedException(Exception):
        """Never raised here."""

    class QuotaExceededException(Exception):
        """Never raised here."""

    aborted = 0

    @staticmethod
    def record_endpoint_call(key):
        """The tracker's database cannot be written."""
        raise OSError(errno.EIO, "I/O error")

    @classmethod
    def abort_endpoint_call(cls, key):
        """Counts aborts."""
        cls.aborted += 1


client = object.__new__(ytmusic_api.YouTubeMusic)
client._yt_tracker = FakeTracker
client._use_tracker = True
message = refused(lambda: client._call(lambda: "never called", "search.list"))
check("B9 an unexpected tracker error comes out as a YTMusicWrapperError that names the cause and the way out",
      "OSError" in message and "--no-tracker" in message and "call not made" in message, message)
check("... and nothing is aborted that was never reserved", FakeTracker.aborted == 0)

# Q-M7b: every attempt is counted (a retry as much as the first try), and a request that failed stays counted.
# (before: one reservation covered up to 3 requests, and a failed call was given back.)
class CountingTracker:
    """Records what the client asks of the budget."""

    class SafetyBufferBreachedException(Exception):
        """Raised by record when `refuse_after` records have been made."""

    class QuotaExceededException(Exception):
        """Never raised here."""

    def __init__(self, refuse_after=None):
        self.recorded = 0
        self.committed = 0
        self.aborted = 0
        self.refuse_after = refuse_after

    def record_endpoint_call(self, key):
        """Counts a reservation, or refuses."""
        if self.refuse_after is not None and self.recorded >= self.refuse_after:
            raise self.SafetyBufferBreachedException("limit")
        self.recorded += 1

    def commit_endpoint_call(self, key):
        """Counts a commit."""
        self.committed += 1

    def abort_endpoint_call(self, key):
        """Counts an abort."""
        self.aborted += 1


def counted_call(func, refuse_after=None):
    """Run client._call(func) with a CountingTracker and no waiting. Returns (tracker, result or error text)."""
    tracker = CountingTracker(refuse_after)
    api = object.__new__(ytmusic_api.YouTubeMusic)
    api._yt_tracker = tracker
    api._use_tracker = True
    api._yt = None
    saved = (ytmusic_api._JITTER_RANGE, ytmusic_api._BACKOFF_BASE, ytmusic_api._BACKOFF_JITTER)
    ytmusic_api._JITTER_RANGE = ytmusic_api._BACKOFF_JITTER = (0.0, 0.0)
    ytmusic_api._BACKOFF_BASE = 0.0
    try:
        try:
            outcome = api._call(func, "search.list")
        except ytmusic_api.YTMusicWrapperError as exc:
            outcome = f"ERR {exc}"
        except KeyboardInterrupt:
            outcome = "INTERRUPT"
    finally:
        ytmusic_api._JITTER_RANGE, ytmusic_api._BACKOFF_BASE, ytmusic_api._BACKOFF_JITTER = saved
    return tracker, outcome


def always_down():
    """A request that always fails with a temporary error."""
    raise ConnectionError("connection refused")


def rejected():
    """A request that fails with an error that is not worth retrying."""
    raise ValueError("bad request")


def interrupted():
    """A request that Ctrl-C stops."""
    raise KeyboardInterrupt


tracker, outcome = counted_call(lambda: "fine")
check("Q-M7b one good request: one reservation, committed, nothing given back",
      (tracker.recorded, tracker.committed, tracker.aborted, outcome) == (1, 1, 0, "fine"), str((vars(tracker), outcome)))
tracker, outcome = counted_call(always_down)
check("Q-M7b three attempts that fail with a temporary error are three counted requests (before: one)",
      (tracker.recorded, tracker.committed, tracker.aborted) == (3, 3, 0) and outcome.startswith("ERR"), str((vars(tracker), outcome)))
tracker, outcome = counted_call(rejected)
check("Q-M7b a request that failed stays counted (before: it was given back)",
      (tracker.recorded, tracker.committed, tracker.aborted) == (1, 1, 0) and outcome.startswith("ERR"), str((vars(tracker), outcome)))
tracker, outcome = counted_call(interrupted)
check("Q-M7b a request stopped by Ctrl-C stays counted, and Ctrl-C still gets out",
      (tracker.recorded, tracker.committed, tracker.aborted, outcome) == (1, 1, 0, "INTERRUPT"), str((vars(tracker), outcome)))
tracker, outcome = counted_call(always_down, refuse_after=1)
check("Q-M7b a retry the budget refuses is not made, and the error names the failure that caused it",
      (tracker.recorded, tracker.committed) == (1, 1) and "call not made" in outcome and "retry 2" in outcome
      and "connection refused" in outcome, str((vars(tracker), outcome)))

from ytmusic_cli import constants  # noqa: E402

real_here = constants._HERE
broken = SCRATCH / "broken-project"
(broken / "Subprocesses").mkdir(parents=True, mode=0o755)
(broken / "Subprocesses" / "yt_tracker.py").write_text("def record_endpoint_call(key): pass\n", encoding="utf-8")
constants._HERE = broken
try:
    constants._tracker.cache_clear()
    loaded = constants._load_tracker()
finally:
    constants._HERE = real_here
    constants._tracker.cache_clear()
    sys.modules.pop("yt_tracker", None)
check("B9 a tracker file without the names the client uses is not loaded (untracked, with a warning)", loaded is None)

# B10: many threads add and delete opened-login files at the same moment
unlocked = keyring_logins._unlocked_dir()
failures: list = []


def churn(n: int) -> None:
    """Open and delete login files, and sweep, from one thread."""
    try:
        for i in range(25):
            path = unlocked / f"use-{n:04x}{i:012x}.txt"
            path.write_bytes(b"x")
            keyring_logins._track_unlocked(path)
            if i % 3 == 0:
                keyring_logins._delete_unlocked_copy(str(path))
            elif i % 5 == 0:
                keyring_logins._delete_unlocked_copies()
    except BaseException as exc:  # noqa: BLE001 - the test reports it
        failures.append(repr(exc))


threads = [threading.Thread(target=churn, args=(n,)) for n in range(10)]
for t in threads:
    t.start()
for t in threads:
    t.join(60)
keyring_logins._delete_unlocked_copies()
check("B10 ten threads opening and deleting login files together: no error", not failures, str(failures[:2]))
check("... and nothing is left in the list or on disk",
      not keyring_logins._UNLOCKED_COPIES and not [p for p in unlocked.iterdir() if p.name.startswith("use-")])

# B11: a job that raises SystemExit must not leave the window busy
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PySide6.QtCore import QCoreApplication
    from ytmusic_gui.workers import JobRunner
except ImportError:
    print("  SKIP  B11 (PySide6 is not installed)")
else:
    app = QCoreApplication.instance() or QCoreApplication([])
    runner = JobRunner("test")
    outcomes: list = []
    problems: list = []
    runner.problem.connect(lambda text, bug: problems.append((text, bug)))

    def exits():
        """A shared helper that calls sys.exit()."""
        raise SystemExit(3)

    runner.submit(exits, lambda v: outcomes.append(("done", v)), lambda m, bug: outcomes.append(("error", m, bug)), "Exits")
    runner.submit(lambda: "second", lambda v: outcomes.append(("done", v)), None, "Next")
    end = time.monotonic() + 15
    while (runner.busy or len(outcomes) < 2) and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    check("B11 a job that raises SystemExit is reported as a bug, and the next job still runs",
          len(outcomes) == 2 and outcomes[0][0] == "error" and outcomes[0][2] is True and outcomes[1] == ("done", "second"),
          str(outcomes))
    check("... and the window is not left busy", not runner.busy)
    runner.stop()
    check("B10 wait_stopped: the thread ends after stop()", runner.wait_stopped(5.0) is True)

# ---- 15.0.2 ------------------------------------------------------------------------------------------------
print("15.0.2 B5. a test file's exit code is 0 or 1, never the count of failures")
import re  # noqa: E402

_bad_exit = []
for _test_file in sorted((PROJECT / "tests").glob("*.py")):
    for _line_no, _line in enumerate(_test_file.read_text(encoding="utf-8").splitlines(), 1):
        if re.fullmatch(r"\s*sys\.exit\((FAILURES|fails|failed)\)\s*", _line):
            _bad_exit.append(f"{_test_file.name}:{_line_no}")
check("B5 no test file ends with sys.exit(<count>) (256 failures would exit 0, a pass)",
      not _bad_exit, ", ".join(_bad_exit))

print("15.0.2 S3. every ffmpeg call reads and writes plain files only")
from unittest import mock  # noqa: E402

from ytmusic_cli import note_copies as _nc, tagging as _tg  # noqa: E402
from ytmusic_cli import ytdlp_run as _dl_run  # noqa: E402

_s3_src = SCRATCH / "s3-source.m4a"
_s3_src.write_bytes(b"not audio")


def _s3_record(call):
    """Run `call` with subprocess.run replaced by a recorder; return the ffmpeg command it built."""
    seen: list[list[str]] = []

    def fake_run(cmd, *_args, **_kwargs):
        seen.append([str(part) for part in cmd])
        raise subprocess.CalledProcessError(1, cmd, stderr=b"")

    with mock.patch.object(subprocess, "run", fake_run), contextlib.suppress(YTMusicWrapperError):
        call()
    return seen[0] if seen else []


def _s3_ok(cmd):
    """True when the command allows only the file protocol before -i, and names its files with 'file:'."""
    if not cmd or "-i" not in cmd or "-protocol_whitelist" not in cmd:
        return False
    at = cmd.index("-protocol_whitelist")
    return (cmd[at + 1] == "file" and at < cmd.index("-i")
            and cmd[cmd.index("-i") + 1].startswith("file:") and cmd[-1].startswith("file:"))


with mock.patch.object(_dl_run, "_resolve_tool", lambda *_a: "/usr/bin/ffmpeg"):
    _s3_dl = _s3_record(lambda: _dl_run._reencode(_s3_src, "opus", ("-c:a", "libopus", "-b:a", "96k")))
with mock.patch.object(_tg, "_resolve_tool", lambda *_a: "/usr/bin/ffmpeg"):
    _s3_tg = _s3_record(lambda: _tg._retag_existing(_s3_src, "a", "b", "c", 1, 2))
with mock.patch.object(_nc, "_resolve_tool", lambda *_a: "/usr/bin/ffmpeg"):
    _s3_nc = _s3_record(lambda: _nc._write_comment(_s3_src, "AAAAAAAAAAA", None))
check("S3 download's re-encode: only the file protocol, input and output named with 'file:'", _s3_ok(_s3_dl), str(_s3_dl))
check("S3 re-tagging: only the file protocol, input and output named with 'file:'", _s3_ok(_s3_tg), str(_s3_tg))
check("S3 a note written into the tags: only the file protocol, input and output named with 'file:'",
      _s3_ok(_s3_nc), str(_s3_nc))

print("15.0.2 S2. a typed password lives for one unlock or one seal, not for the whole process")
from ytmusic_cli import ui as _ui_module  # noqa: E402


class _PasswordUI(_ui_module.TerminalUI):
    """A terminal stand-in that hands out typed passwords from a list and records each prompt."""

    def __init__(self, typed):
        self.typed, self.prompts = list(typed), []

    def interactive(self):
        return True

    def say(self, text="", *, error=False):
        pass

    def ask_secret(self, prompt):
        self.prompts.append(prompt)
        return self.typed.pop(0)


_s2_saved_ui = _ui_module.get_ui()
try:
    keyring_logins._clear_session_password()
    # a) two unlocks one after the other: the second is asked too (no hidden cache between them)
    _s2_ui = _PasswordUI(["first-password-1", "second-password-2"])
    _ui_module.set_ui(_s2_ui)
    _s2_a = (keyring_logins._ask_password("one: "), keyring_logins._ask_password("two: "))
    check("S2 a second unlock asks again; the first password is not silently reused",
          _s2_a == ("first-password-1", "second-password-2") and len(_s2_ui.prompts) == 2, str(_s2_a))
    check("... and nothing is left in the process after the unlocks", not keyring_logins._SESSION_PASSWORD)
    keyring_logins._clear_session_password()
    # b) a NEW password is typed twice, whatever was typed before
    _s2_ui = _PasswordUI(["old-unlock-pw-1", "brand-new-pass-9", "brand-new-pass-9"])
    _ui_module.set_ui(_s2_ui)
    keyring_logins._ask_password("unlock: ")
    _s2_new = keyring_logins._ask_new_password()
    check("S2 a new password is typed twice, never taken from an earlier unlock",
          _s2_new == "brand-new-pass-9" and len(_s2_ui.prompts) == 3
          and _s2_ui.prompts[1].startswith("New password") and _s2_ui.prompts[2].startswith("Type it again"),
          f"{_s2_new!r} {_s2_ui.prompts}")
    keyring_logins._clear_session_password()
    # c) one seal and its check-open (cookies encrypt-old): one new password, no third question, then wiped
    _s2_hold = getattr(keyring_logins, "_hold_typed_password", None)
    _s2_ui = _PasswordUI(["batch-secret-77", "batch-secret-77", "must-not-be-asked"])
    _ui_module.set_ui(_s2_ui)
    _s2_ok = False
    if _s2_hold is not None:
        with _s2_hold():
            keyring_logins._ask_new_password()
            _s2_open = keyring_logins._ask_password("check: ")
        _s2_ok = (_s2_open == "batch-secret-77" and len(_s2_ui.prompts) == 2
                  and not keyring_logins._SESSION_PASSWORD)
    check("S2 inside one seal-and-check the password is asked once (twice to confirm), and wiped after it",
          _s2_ok, str(_s2_ui.prompts))
    keyring_logins._clear_session_password()
    # d) `cookies keep off` / log out: forgetting the kept passwords also wipes this process's copy
    _s2_ui = _PasswordUI(["held-password-33", "held-password-33"])
    _ui_module.set_ui(_s2_ui)
    if _s2_hold is not None:
        with _s2_hold():
            keyring_logins._ask_new_password()
            with mock.patch.object(keyring_logins, "_tool_gnupg_home", side_effect=YTMusicWrapperError("none")), \
                    mock.patch.object(keyring_logins, "_remove_old_kept_files", lambda: None):
                keyring_logins._forget_kept_passwords()
            _s2_wiped = not keyring_logins._SESSION_PASSWORD
    else:
        _s2_wiped = False
    check("S2 forgetting the kept passwords wipes the password held in this process too", _s2_wiped)
finally:
    _ui_module.set_ui(_s2_saved_ui)
    keyring_logins._clear_session_password()

print("15.0.2 B4. a stopping downloader never runs a video another thread owns")
_b4 = background.DownloaderSession()
_b4_ran = []
_b4_real_safely = background._download_track_safely
background._download_track_safely = lambda *a, **k: (_b4_ran.append(1), ("u", True, "ok", None))[1]
try:
    with _b4.cond:
        _b4.active_ids.add("AAAAAAAAAAA")             # another thread owns this video
    _b4_result = []
    _b4_thread = threading.Thread(target=lambda: _b4_result.append(_b4._run_track(task, "normal")))
    _b4_thread.start()
    time.sleep(0.2)                                     # let it reach the wait
    with _b4.cond:
        _b4.stopping = True
        _b4.cond.notify_all()
    _b4_thread.join(5)
    check("B4 the waiting thread gives up with 'stopped' and runs nothing",
          not _b4_thread.is_alive() and not _b4_ran
          and _b4_result and _b4_result[0][0] is False and "stopped" in _b4_result[0][1], str(_b4_result))
    check("B4 ... and the owner's claim on the video is still there",
          "AAAAAAAAAAA" in _b4.active_ids, str(_b4.active_ids))
finally:
    background._download_track_safely = _b4_real_safely

print("15.0.2 B2. a playlist that lists one video twice downloads it once")
from ytmusic_cli import download as _b2_dl  # noqa: E402
_b2_calls = []
_b2_real = _b2_dl._download_track_safely
_b2_dl._download_track_safely = lambda t, *a, **k: (_b2_calls.append(t.video_id), (t.url, True, "downloaded", None))[1]
try:
    _b2_tracks = [("AAAAAAAAAAA", "https://music.youtube.com/watch?v=AAAAAAAAAAA", "One"),
                  ("BBBBBBBBBBB", "https://music.youtube.com/watch?v=BBBBBBBBBBB", "Two"),
                  ("AAAAAAAAAAA", "https://music.youtube.com/watch?v=AAAAAAAAAAA", "One again")]
    for _b2_parallel in (1, 3):
        _b2_calls.clear()
        _b2_out = _b2_dl.download_tracks(_b2_tracks, lib, "m4a", parallel=_b2_parallel, assume_yes=True,
                                         show_progress=False)
        check(f"B2 (parallel {_b2_parallel}) the repeated video is downloaded once",
              sorted(_b2_calls) == ["AAAAAAAAAAA", "BBBBBBBBBBB"], str(_b2_calls))
        check(f"B2 (parallel {_b2_parallel}) there is still one result per listed track, the repeat said to be skipped",
              len(_b2_out) == 3 and _b2_out[0][2] == "downloaded" and _b2_out[2][1] is True
              and "listed twice" in _b2_out[2][2], str(_b2_out))
finally:
    _b2_dl._download_track_safely = _b2_real

print("15.0.2 B3. a private mpv is ended on Ctrl-C and on errors")
import argparse  # noqa: E402
from ytmusic_cli.playback import MpvSession as _B3Mpv  # noqa: E402

_b3_root = SCRATCH / "b3-root"
_b3_root.mkdir()
PersistentQueue(_b3_root).add([remote(1)])


class _B3Session:
    """A stand-in private mpv: only has to be handed around and closed."""
    _sock_path = None
    _pid = None

    def __init__(self):
        self.closed = 0

    def close(self):
        """Count the closes."""
        self.closed += 1


_b3_ended = []
_b3_open = _B3Mpv.__dict__["open_persistent"]          # the classmethod object itself, to put back as it was
_b3_saved = (commands_queue._end_private_mpv, commands_queue._verify_after_start,
             commands_queue._login_after_sign_in_error, commands_queue.queue_start,
             commands_queue._stream_login, commands_queue._print_play_result,
             commands_queue.start_queue_with_login)
commands_queue._end_private_mpv = lambda session: _b3_ended.append(session)
try:
    # 1. Ctrl-C while queue_start checks that playback began (the private mpv is already running)
    _b3_session = _B3Session()
    _b3_session.replace_playlist = lambda targets, start_index=0: None
    _B3Mpv.open_persistent = classmethod(lambda cls, *a, **k: _b3_session)

    def _b3_interrupt(*a, **k):
        """Ctrl-C."""
        raise KeyboardInterrupt
    commands_queue._verify_after_start = _b3_interrupt
    _b3_ended.clear()
    try:
        commands_queue.queue_start(_b3_root, block=True)
    except KeyboardInterrupt:
        pass
    check("B3 Ctrl-C inside queue_start (private mpv) ends that mpv",
          _b3_ended == [_b3_session], str(_b3_ended))

    # 2. Ctrl-C at the "sign in now?" question after a failed start: the first private mpv is still running
    _b3_result = commands_queue.QueueStartResult(1, 0, False, "", "", "Sign in to confirm")
    _b3_result.session = _b3_session
    commands_queue.queue_start = lambda *a, **k: _b3_result
    commands_queue._stream_login = lambda *a, **k: ""
    commands_queue._login_after_sign_in_error = _b3_interrupt
    _b3_ended.clear()
    try:
        commands_queue.start_queue_with_login(_b3_root, block=True, may_offer=True)
    except KeyboardInterrupt:
        pass
    check("B3 Ctrl-C at the sign-in question ends the private mpv that was started",
          _b3_ended == [_b3_session], str(_b3_ended))

    # 3. printing the result fails (closed pipe): the private mpv must still be ended
    _b3_playing = commands_queue.QueueStartResult(1, 0, True, "", "", "")
    _b3_playing.session = _b3_session
    commands_queue.start_queue_with_login = lambda *a, **k: _b3_playing
    commands_queue._print_play_result = lambda *a, **k: (_ for _ in ()).throw(BrokenPipeError())
    _b3_ended.clear()
    _b3_args = argparse.Namespace(keep_alive=False, start=1, video=False, no_clear=False, mpv_explicit=None,
                                  may_offer=False, mpv_cookies=None)
    try:
        commands_queue._queue_cmd_play(_b3_args, _b3_root, False)
    except BrokenPipeError:
        pass
    check("B3 an error while printing the result still ends the private mpv",
          _b3_ended == [_b3_session], str(_b3_ended))
finally:
    _B3Mpv.open_persistent = _b3_open
    (commands_queue._end_private_mpv, commands_queue._verify_after_start,
     commands_queue._login_after_sign_in_error, commands_queue.queue_start,
     commands_queue._stream_login, commands_queue._print_play_result,
     commands_queue.start_queue_with_login) = _b3_saved

print("15.0.2 B6. file writes and desktop notices happen outside the session lock")


def _b6_status_is_quick(session) -> bool:
    """True when status() answers within 2 seconds although a file write is stuck."""
    done = threading.Event()
    threading.Thread(target=lambda: (session.status(), done.set()), daemon=True).start()
    return done.wait(2.0)


_b6_gate, _b6_entered = threading.Event(), threading.Event()
_b6_real_save, _b6_real_notice = background._save_report, background._notice_set


def _b6_slow_save(entry):
    """A report write stuck on a slow disk until the test lets it go."""
    _b6_entered.set()
    _b6_gate.wait(10)
    return True


def _b6_slow_notice(name, on):
    """A banner file write stuck on a slow disk until the test lets it go."""
    _b6_entered.set()
    _b6_gate.wait(10)


try:
    # a) an expired question is dropped: its report is written while the lock is free
    _b6 = background.DownloaderSession()
    _b6_item = background._ParkedItem(id=1, job_id=7, task=task, question=Question("failed", {"error": "x"}))
    _b6_item.created = time.monotonic() - background._DL_QUESTION_MAX_AGE - 5
    _b6.questions.append(_b6_item)
    background._save_report = _b6_slow_save
    _b6_thread = threading.Thread(target=_b6._next_answered_question, daemon=True)
    _b6_thread.start()
    check("B6 the expired question's report starts being written", _b6_entered.wait(3))
    check("B6 ... and status() still answers while that write is stuck", _b6_status_is_quick(_b6))
    with _b6.cond:
        _b6.stopping = True
        _b6.cond.notify_all()
    _b6_gate.set()
    _b6_thread.join(5)
    background._save_report = _b6_real_save

    # b) the banner file is written outside the lock too
    _b6_gate.clear()
    _b6_entered.clear()
    _b6b = background.DownloaderSession()
    _b6b.questions.append(background._ParkedItem(id=2, job_id=8, task=task, question=Question("failed", {"error": "x"})))
    background._notice_set = _b6_slow_notice
    real_notice_sender, background._desktop_notice = background._desktop_notice, lambda: None
    _b6_sync = threading.Thread(target=lambda: _REAL_SYNC_ATTENTION(_b6b), daemon=True)
    _b6_sync.start()
    check("B6 the banner file starts being written", _b6_entered.wait(3))
    check("B6 ... and status() still answers while that write is stuck", _b6_status_is_quick(_b6b))
    _b6_gate.set()
    _b6_sync.join(5)
    background._desktop_notice = real_notice_sender
finally:
    _b6_gate.set()
    background._save_report, background._notice_set = _b6_real_save, _b6_real_notice

print("15.0.2 B7. small fixes")
# a) a system without fcntl: a clear error from the tool, not sys.exit() at import
_b7_run = subprocess.run(
    [sys.executable, "-I", "-c",
     "import sys; sys.path.insert(0, sys.argv[1]); sys.modules['fcntl'] = None\n"
     "from ytmusic_cli import storage", str(PROJECT)],
    capture_output=True, text=True, timeout=60, cwd=str(SCRATCH))
check("B7 no fcntl: the import raises YTMusicWrapperError (not SystemExit)",
      "YTMusicWrapperError" in _b7_run.stderr and "SystemExit" not in _b7_run.stderr, _b7_run.stderr[-300:])

# b) yt-dlp's explanation with bytes that are not UTF-8 does not crash the failure path
from ytmusic_cli import playback as _b7_playback  # noqa: E402
_b7_saved_cmd = _b7_playback._ytdlp_command
_b7_playback._ytdlp_command = lambda: [
    sys.executable, "-I", "-c", "import sys; sys.stderr.buffer.write(b'ERROR: bad \\xff byte\\n'); sys.exit(1)"]
try:
    _b7_text = _b7_playback._probe_stream_error("https://music.youtube.com/watch?v=AAAAAAAAAAA")
    check("B7 yt-dlp output that is not UTF-8 is read with replacement characters",
          "bad" in _b7_text and "byte" in _b7_text, repr(_b7_text))
except Exception as exc:  # noqa: BLE001 - this is the failure being tested
    check("B7 yt-dlp output that is not UTF-8 is read with replacement characters", False, repr(exc))
finally:
    _b7_playback._ytdlp_command = _b7_saved_cmd

# c) a mpv line longer than 1 MiB is skipped to its end; the reply after it is still found
class _B7Sock:
    """A socket that hands out the given chunks, then times out."""

    def __init__(self, chunks):
        self.chunks = list(chunks)

    def sendall(self, data):
        """Accept what is sent."""

    def recv(self, size):
        """The next chunk."""
        if not self.chunks:
            raise socket.timeout
        return self.chunks.pop(0)


_b7_big = [b"x" * 65536] * 17 + [b"tail-of-the-long-line\n" + b'{"request_id": 1, "data": 42}\n']
_b7_mpv = _b7_playback.MpvSession(_B7Sock(_b7_big))
try:
    _b7_reply = _b7_mpv._send(["get_property", "pause"])
    check("B7 the reply after an over-long line is still found", _b7_reply.get("data") == 42, str(_b7_reply))
except YTMusicWrapperError as exc:
    check("B7 the reply after an over-long line is still found", False, str(exc))

# d) queue add: tracks that reached mpv before it failed are counted
_b7_entries = [remote(n) for n in (1, 2, 3)]
_b7_root = SCRATCH / "b7-root"
_b7_root.mkdir()


class _B7Mpv:
    """An mpv that takes two tracks, then fails."""

    def __init__(self):
        self.taken = []

    def append(self, target):
        """Take two, then fail."""
        if len(self.taken) == 2:
            raise YTMusicWrapperError("mpv stopped answering")
        self.taken.append(target)

    def close(self):
        """Nothing to close."""


_b7_saved = (commands_queue._resolve_queue_target, commands_queue.MpvSession.__dict__["reconnect"])
commands_queue._resolve_queue_target = lambda *a, **k: _b7_entries
commands_queue.MpvSession.reconnect = classmethod(lambda cls: _B7Mpv())
try:
    _b7_added = commands_queue.queue_add(None, _b7_root, "anything")
    check("B7 queue add counts the 2 tracks mpv took before it failed", _b7_added.appended_live == 2,
          str(_b7_added.appended_live))
finally:
    commands_queue._resolve_queue_target, commands_queue.MpvSession.reconnect = _b7_saved

print("15.0.2 S1. the entry file does not trust the folder it sits in")
import shutil  # noqa: E402

_s1_entry = sorted(PROJECT.glob("[0-9]*.py"))[0]
_s1_dir = SCRATCH / "s1"
_s1_dir.mkdir()
_s1_marker = _s1_dir / "planted-ran.txt"
# a) a file named like a standard module, planted beside a COPY of the entry, must never run
_s1_copy_dir = _s1_dir / "copy"
_s1_copy_dir.mkdir()
shutil.copy2(_s1_entry, _s1_copy_dir / _s1_entry.name)
(_s1_copy_dir / "pathlib.py").write_text(f"open({str(_s1_marker)!r}, 'w').write('ran')\n"
                                         "raise SystemExit('planted pathlib ran')\n")
_s1_run = subprocess.run([sys.executable, str(_s1_copy_dir / _s1_entry.name), "--version"],
                         capture_output=True, text=True, timeout=60, cwd=str(_s1_dir))
check("S1 a pathlib.py planted beside the entry never runs", not _s1_marker.exists(),
      (_s1_run.stdout + _s1_run.stderr)[-200:])

# b) a project folder another account can write to is refused (a planted file could be run by any import)
_s1_project = _s1_dir / "project"
shutil.copytree(PROJECT, _s1_project, symlinks=True, ignore=shutil.ignore_patterns(
    ".git", "__pycache__", "tests", ".*_cache", "docs", "updates", "tools",
    ".venv", ".t13-*", ".tupd-*"))        # the private environment and other tests' scratch folders
_s1_project.chmod(0o755)

# c) a symlink loop anywhere in the tree is copied as a link, never followed (the copy used to fail on it)
_loop_src = _s1_dir / "loop-src"
(_loop_src / "chain").mkdir(parents=True)
os.symlink(_loop_src / "chain" / "loop", _loop_src / "chain" / "loop")   # a link that points at itself
_loop_copy_ok, _loop_copy_detail = True, ""
try:
    shutil.copytree(_loop_src, _s1_dir / "loop-copy", symlinks=True)
except shutil.Error as _loop_err:
    _loop_copy_ok, _loop_copy_detail = False, str(_loop_err)[:200]
check("S1 a copy of a tree with a symlink loop succeeds (links copied, not followed)", _loop_copy_ok, _loop_copy_detail)
_s1_ok = subprocess.run([sys.executable, str(_s1_project / _s1_entry.name), "--version"],
                        capture_output=True, text=True, timeout=60, cwd=str(_s1_dir))
check("S1 control: the copied project starts normally", _s1_ok.returncode == 0, (_s1_ok.stdout + _s1_ok.stderr)[-200:])
_s1_project.chmod(0o777)
_s1_bad = subprocess.run([sys.executable, str(_s1_project / _s1_entry.name), "--version"],
                         capture_output=True, text=True, timeout=60, cwd=str(_s1_dir))
check("S1 a project folder anyone can write to is refused, naming the folder",
      _s1_bad.returncode != 0 and "Refusing to start" in _s1_bad.stderr and str(_s1_project) in _s1_bad.stderr,
      (_s1_bad.stdout + _s1_bad.stderr)[-200:])
_s1_project.chmod(0o755)

print("15.0.2 notes. what the program tells you matches what it does")
_notes_status = (PROJECT / "ytmusic_cli" / "cookies_command.py").read_text(encoding="utf-8")
check("notes `cookies status` no longer says the password is held until the window closes",
      "held in GUI memory until the window closes" not in _notes_status)
_notes_help = (PROJECT / "ytmusic_cli" / "help_text.py").read_text(encoding="utf-8")
check("notes `help cookies` says each encrypt-old profile asks for its own new password",
      "its own new password" in _notes_help)

check("notes `help cookies` explains `cookies keep` where it says a saved login asks every time",
      "unless you turn on `cookies keep on`" in " ".join(_notes_help.split()))
import ast as _doc_ast  # noqa: E402
import glob as _doc_glob  # noqa: E402
import re as _doc_re  # noqa: E402

_doc_files = sorted(_doc_glob.glob(str(PROJECT / "ytmusic_cli" / "*.py"))
                    + _doc_glob.glob(str(PROJECT / "ytmusic_gui" / "*.py")))
_doc_undocumented = []
_doc_defs = {}
for _doc_path in _doc_files:
    _doc_tree = _doc_ast.parse(Path(_doc_path).read_text(encoding="utf-8"))
    for _doc_node in _doc_ast.walk(_doc_tree):
        if isinstance(_doc_node, (_doc_ast.FunctionDef, _doc_ast.AsyncFunctionDef, _doc_ast.ClassDef)):
            if not _doc_ast.get_docstring(_doc_node):
                _doc_undocumented.append(f"{Path(_doc_path).name}:{_doc_node.name}")
            if isinstance(_doc_node, (_doc_ast.FunctionDef, _doc_ast.AsyncFunctionDef)):
                _doc_defs.setdefault(_doc_node.name, []).append(_doc_node)
check("15.0.2 every function and class in ytmusic_cli AND ytmusic_gui has a description (the stress check covers the CLI only)",
      not _doc_undocumented, ", ".join(_doc_undocumented[:8]))


def _doc_refers(fn, name):
    """True when `fn` calls or names `name` (a call, an attribute or a plain name)."""
    for node in _doc_ast.walk(fn):
        if isinstance(node, _doc_ast.Attribute) and node.attr == name:
            return True
        if isinstance(node, _doc_ast.Name) and node.id == name:
            return True
    return False


_doc_stale = []
for _doc_name, _doc_fns in _doc_defs.items():
    for _doc_fn in _doc_fns:
        _doc_text = _doc_ast.get_docstring(_doc_fn) or ""
        _doc_match = _doc_re.search(r"Called by:?\s*(.*?)(?:\n\s*\n|\Z)", _doc_text, _doc_re.S)
        if not _doc_match or "e.g." in _doc_match.group(1):
            continue                    # a partial list ("e.g.") is not checked for completeness
        for caller in _doc_re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\(\)", _doc_match.group(1)):
            if caller not in _doc_defs:
                _doc_stale.append(f"{_doc_name} names {caller}(), which does not exist")
            elif _doc_name != "__init__" and not any(_doc_refers(c, _doc_name) for c in _doc_defs[caller]):
                _doc_stale.append(f"{_doc_name} names {caller}(), which never refers to it")
check("15.0.2 every 'Called by' line names a function that exists and really refers to the one it documents",
      not _doc_stale, "; ".join(_doc_stale[:6]))

for _notes_name in ("ytmusic_cli/help_text.py", "QUICK START.md", "README.md"):
    _notes_text = " ".join((PROJECT / _notes_name).read_text(encoding="utf-8").split())
    check(f"notes {_notes_name} no longer says the macOS parts were never run on a real Mac",
          "by simulating macOS" not in _notes_text and "not been run on a real Mac" not in _notes_text
          and "checked on Linux only" not in _notes_text)

# ---------------------------------------------------------------- 15.0.2 deeper read (batch)
# Found by reading hardening.py and keyring_logins.py closely. Each check fails on the code as it
# was before this batch and passes after it.
from ytmusic_cli import download as _deep_download  # noqa: E402
from ytmusic_cli import library_moves as _deep_download_moves  # noqa: E402
from ytmusic_cli import keyring_logins as _deep_keyring  # noqa: E402


def _deep_doc(obj) -> str:
    """The docstring of `obj` with every run of whitespace (line breaks included) made one space."""
    return " ".join((obj.__doc__ or "").split())


check("15.0.2 deeper read: _private_state_dir no longer says nothing secret may go to ~/.cache (plain cookie copies do)",
      "nothing secret may go there" not in _deep_doc(hardening._private_state_dir)
      and "plain text" in _deep_doc(hardening._private_state_dir))
check("15.0.2 deeper read: _resolve_tool states its real rule (_safe_executable and the script check)",
      "_safe_executable()" in _deep_doc(hardening._resolve_tool)
      and "only if it is a regular file" not in _deep_doc(hardening._resolve_tool))
check("15.0.2 deeper read: a shebang naming bare env is refused (env is not an interpreter)",
      not hardening._safe_script_interpreter(b"#!/usr/bin/env\n")
      and not hardening._safe_script_interpreter(b"#!/bin/env\n"))
check("15.0.2 deeper read: _seal_cookie_profile lists _encrypt_old_profile() as a caller",
      "_encrypt_old_profile()" in _deep_doc(_deep_keyring._seal_cookie_profile))
check("15.0.2 deeper read: _gpg lists its callers _seal_cookie_profile() and _open_cookie_profile()",
      all(name in _deep_doc(_deep_keyring._gpg) for name in ("_seal_cookie_profile()", "_open_cookie_profile()")))
check("15.0.2 deeper read: _agent_hold_password says it returns False on failure, not that it is never hidden",
      "returns False" in _deep_doc(_deep_keyring._agent_hold_password)
      and "never hidden" not in _deep_doc(_deep_keyring._agent_hold_password))

_deep_lib = SCRATCH / "deep-library"
_deep_lib.mkdir(parents=True, exist_ok=True)
_deep_track = _deep_lib / "Song.m4a"
_deep_track.write_bytes(b"finished track")
_deep_notetag = hardening._unpredictable_sibling(_deep_track, "notetag")
_deep_notetag.write_bytes(b"note copy cut short by a crash")
_deep_retag = hardening._unpredictable_sibling(_deep_track, "retag")
_deep_retag.write_bytes(b"retag cut short by a crash")
_deep_download_moves.sweep_leftovers(_deep_lib, now=time.time() + 86400)
check("15.0.2 deeper read: a note-tag copy cut short by a crash is swept, as a retag copy is",
      not _deep_notetag.exists())
check("15.0.2 deeper read: the sweep still removes a retag copy cut short by a crash", not _deep_retag.exists())
check("15.0.2 deeper read: the sweep never deletes a finished track", _deep_track.exists())
check("15.0.2 deeper read: the sweep and the temp-name rule both name *.notetag.* copies",
      "notetag" in _deep_doc(_deep_download_moves.sweep_leftovers)
      and "*.notetag.*" in _deep_doc(hardening._unpredictable_sibling))

# ---------------------------------------------------------------- 15.0.2 security read: files and names
import ast as _sec_ast  # noqa: E402
import glob as _sec_glob  # noqa: E402

from ytmusic_cli import constants as _sec_constants  # noqa: E402
from ytmusic_cli import secret_files as _sec_secret_files  # noqa: E402
from ytmusic_cli import signin as _sec_signin  # noqa: E402
from ytmusic_cli import storage as _sec_storage  # noqa: E402

# 1) a name that ends in a line break must fail every pattern that guards a name, id or key
_sec_hex16, _sec_hex8 = "0123456789abcdef", "01234567"
_sec_patterns = {
    "_PROFILE_NAME_RE": (_sec_constants._PROFILE_NAME_RE, "work"),
    "_RAW_ID_RE": (_sec_constants._RAW_ID_RE, "abcdef12345"),
    "_SAFE_KEY_RE": (_sec_constants._SAFE_KEY_RE, "abcdefgh12"),
    "_YTDL_ARG_VALUE_RE": (_sec_constants._YTDL_ARG_VALUE_RE, "a=b"),
    "_COOKIE_NAME_RE": (_sec_signin._COOKIE_NAME_RE, "SID"),
    "_COOKIE_VALUE_RE": (_sec_signin._COOKIE_VALUE_RE, "abc123"),
    "_OWNER_LIST_RE": (keyring_logins._OWNER_LIST_RE, ".owner-12.list"),
    "_OPENED_NAME_RE": (keyring_logins._OPENED_NAME_RE, f"use-{_sec_hex16}.txt"),
    "_RUN_COPY_RE": (cookie_files._RUN_COPY_RE, f"run-12-{_sec_hex16}.txt"),
    "_BACKUP_NAME_RE": (_deep_download_moves._BACKUP_NAME_RE, f".song.m4a.{_sec_hex8}.old"),
}
if hasattr(_sec_storage, "_ONCE_A_DAY_KEY_RE"):          # the Mac tree only
    _sec_patterns["_ONCE_A_DAY_KEY_RE"] = (_sec_storage._ONCE_A_DAY_KEY_RE, "update-note")
_sec_wrong = [name for name, (rx, good) in _sec_patterns.items()
              if not rx.match(good) or rx.match(good + "\n")]
check("15.0.2 security: every name, id and key pattern accepts a good value and refuses one ending in a line break",
      not _sec_wrong, ", ".join(_sec_wrong))

_sec_dollar = []
for _sec_file in sorted(_sec_glob.glob(str(PROJECT / "ytmusic_cli" / "*.py"))
                        + _sec_glob.glob(str(PROJECT / "ytmusic_gui" / "*.py"))):
    for _sec_node in _sec_ast.walk(_sec_ast.parse(Path(_sec_file).read_text(encoding="utf-8"))):
        if (isinstance(_sec_node, _sec_ast.Call) and isinstance(_sec_node.func, _sec_ast.Attribute)
                and _sec_node.func.attr in {"compile", "match", "search", "fullmatch", "sub", "findall"}
                and isinstance(_sec_node.func.value, _sec_ast.Name) and _sec_node.func.value.id == "re"
                and _sec_node.args and isinstance(_sec_node.args[0], _sec_ast.Constant)
                and isinstance(_sec_node.args[0].value, str)):
            _sec_pattern = _sec_node.args[0].value
            if _sec_pattern.endswith("$") and not _sec_pattern.endswith("\\$"):
                _sec_dollar.append(f"{Path(_sec_file).name}:{_sec_node.lineno}")
check("15.0.2 security: no regular expression in the program ends in a bare $ (it would allow a trailing line break)",
      not _sec_dollar, ", ".join(_sec_dollar))

# 2) a leftover cookie copy whose name holds an impossible process id is removed, not a crash
try:
    _sec_gone = [cookie_files._pid_is_gone(9999999999), cookie_files._pid_is_gone(0)]
except Exception as exc:  # noqa: BLE001 - the test reports whatever it was
    _sec_gone = [type(exc).__name__]
check("15.0.2 security: a process id too large to exist, or 0, counts as gone (no OverflowError)",
      _sec_gone == [True, True], str(_sec_gone))
_sec_ram = hardening._private_state_dir()
_sec_cookies = hardening._ensure_private_dir(_sec_ram / "cookies")
_sec_planted = _sec_cookies / f"run-9999999999-{_sec_hex16}.txt"
_sec_planted.write_bytes(b"x")
try:
    _sec_removed = cookie_files._sweep_cookie_copies()
    _sec_error = ""
except Exception as exc:  # noqa: BLE001 - the test reports whatever it was
    _sec_removed, _sec_error = -1, type(exc).__name__
check("15.0.2 security: sweeping cookie copies survives a planted impossible process id and removes that copy",
      not _sec_planted.exists() and _sec_removed >= 1, _sec_error)
_sec_planted.unlink(missing_ok=True)

# 3) a plain cookie file over 1 MB is refused where it is checked, not later where it is used
HOME.mkdir(parents=True, exist_ok=True)


def _sec_cookie_file(name: str, lines: int) -> Path:
    """Write a valid Netscape cookie file of `lines` cookies into the test home; mode 0600."""
    target = HOME / name
    row = "\t".join([".youtube.com", "TRUE", "/", "TRUE", "0", "NAME{}", "v" * 100])
    target.write_text("\n".join(row.format(i) for i in range(lines)) + "\n", encoding="utf-8")
    target.chmod(0o600)
    return target


_sec_small = _sec_cookie_file("small-cookies.txt", 300)
_sec_big = _sec_cookie_file("big-cookies.txt", 11000)
check("15.0.2 security: test cookie files have the sizes intended (small < 1 MB < big < 2 MB)",
      _sec_small.stat().st_size < 1048576 < _sec_big.stat().st_size < 2097152)
check("15.0.2 security: a plain cookie file under 1 MB is accepted",
      cookie_files._checked_cookie_file(str(_sec_small), "Cookie file")[1] == 300)
check("15.0.2 security: a plain cookie file over 1 MB is refused when it is checked",
      "1 MB" in refused(lambda: cookie_files._checked_cookie_file(str(_sec_big), "Cookie file")))

# 5) the permission fix goes through one opened file, so a link swapped in cannot redirect it
_sec_victim = HOME / "victim.txt"
_sec_victim.write_text("not a secret\n")
_sec_victim.chmod(0o644)
_sec_target = HOME / "secret-key.txt"
_sec_target.write_text("abcdefgh12\n")
_sec_target.chmod(0o644)
_sec_real_roots = _sec_secret_files._secret_roots


def _sec_swap_then_roots():
    """Called between the file being found and its permissions being changed: swap in a link."""
    _sec_target.unlink()
    _sec_target.symlink_to(_sec_victim)
    return _sec_real_roots()


_sec_secret_files._secret_roots = _sec_swap_then_roots
try:
    _sec_message = refused(lambda: _sec_secret_files._validate_private_file(str(_sec_target), "AcoustID key"))
finally:
    _sec_secret_files._secret_roots = _sec_real_roots
check("15.0.2 security: a link swapped in after the check cannot make us change another file's permissions",
      stat.S_IMODE(_sec_victim.stat().st_mode) == 0o644, oct(stat.S_IMODE(_sec_victim.stat().st_mode)))
check("15.0.2 security: ... and the swapped-in link is refused with a message", bool(_sec_message))
_sec_plain = HOME / "plain-key.txt"
_sec_plain.write_text("abcdefgh12\n")
_sec_plain.chmod(0o644)
_sec_secret_files._validate_private_file(str(_sec_plain), "AcoustID key")
check("15.0.2 security: a normal file with loose permissions is still tightened to 0600",
      stat.S_IMODE(_sec_plain.stat().st_mode) == 0o600)

# ---------------------------------------------------------------- 15.0.2 threading read
import signal as _thr_signal  # noqa: E402
import io as _thr_io  # noqa: E402
import threading as _thr_threading  # noqa: E402

from ytmusic_cli import job_notes as _thr_job_notes  # noqa: E402
from ytmusic_cli import storage as _thr_storage  # noqa: E402

# A) Ctrl-C during `download --wait --parallel N` must not leave the queued tracks to download anyway
_thr_started: list[int] = []
_thr_real_safely = _deep_download._download_track_safely


def _thr_slow_track(task, lib, staging, **kwargs):
    """A stand-in for one download: note that it started, take 0.3 s, succeed."""
    _thr_started.append(task.number)
    time.sleep(0.3)
    return task.url, True, "ok", None


_thr_tracks = [(f"vid{i:08d}", f"https://music.youtube.com/watch?v=vid{i:08d}", f"T{i}") for i in range(12)]
_thr_lib = SCRATCH / "thr-library"
_thr_lib.mkdir(parents=True, exist_ok=True)
_deep_download._download_track_safely = _thr_slow_track
# A real SIGINT sent to the main thread, like Ctrl-C: it wakes a thread that is waiting on a lock
# (_thread.interrupt_main() would only be noticed at the next track's end).
_thr_timer = _thr_threading.Timer(0.4, lambda: _thr_signal.pthread_kill(
    _thr_threading.main_thread().ident, _thr_signal.SIGINT))
_thr_timer.start()
_thr_began = time.monotonic()
try:
    _deep_download.download_tracks(_thr_tracks, _thr_lib, parallel=2, assume_yes=True, show_progress=False)
    _thr_interrupted = False
except KeyboardInterrupt:
    _thr_interrupted = True
finally:
    _deep_download._download_track_safely = _thr_real_safely
    _thr_timer.cancel()
_thr_took = time.monotonic() - _thr_began
check("15.0.2 threads: Ctrl-C reaches the caller during a parallel download", _thr_interrupted)
check("15.0.2 threads: Ctrl-C drops the tracks that had not started (at most 5 of 12 started)",
      len(_thr_started) <= 5, f"{len(_thr_started)} of 12 started, {_thr_took:.1f} s")
check("15.0.2 threads: ... and no staging folder is left behind",
      not list(_thr_lib.glob(".yt-staging-*")))

# B) a warning's secrets are hidden in the terminal path too (no background job active)
_thr_stderr = _thr_io.StringIO()
with contextlib.redirect_stderr(_thr_stderr):
    _thr_job_notes.note("lookup failed: https://api.acoustid.org/v2/lookup?client=SECRETKEY99&x=1",
                        secrets=("SECRETKEY99",))
_thr_shown = _thr_stderr.getvalue()
check("15.0.2 threads: a secret is hidden in a warning printed in the terminal (no job running)",
      "SECRETKEY99" not in _thr_shown and "[hidden]" in _thr_shown and "lookup failed" in _thr_shown, _thr_shown)

# D) an index save cut short by a crash leaves .yt-index-XXXXXXXX.json; the sweep removes it when old enough
_thr_index_root = SCRATCH / "thr-index"
_thr_index_root.mkdir(parents=True, exist_ok=True)
_thr_real_index = _thr_index_root / _thr_storage._INDEX_NAME
_thr_real_index.write_text("{}")
_thr_lock_file = _thr_index_root / (_thr_storage._INDEX_NAME + ".lock")
_thr_lock_file.write_text("")
_thr_leftover = _thr_index_root / ".yt-index-ab12_cd9.json"
_thr_leftover.write_text("{}")
_thr_similar = _thr_index_root / ".yt-index-notes.json"          # not a temp name the tool makes
_thr_similar.write_text("{}")
_deep_download_moves.sweep_leftovers(_thr_index_root)
check("15.0.2 threads: a recent index temp file is left alone (a save may be in progress)",
      _thr_leftover.exists())
_deep_download_moves.sweep_leftovers(_thr_index_root, now=time.time() + 86400)
check("15.0.2 threads: an old index temp file from a crashed save is swept",
      not _thr_leftover.exists())
check("15.0.2 threads: the real index, its lock file and a similar name are never swept",
      _thr_real_index.exists() and _thr_lock_file.exists() and _thr_similar.exists())
check("15.0.2 threads: the sweep description names the index temp files",
      ".yt-index-" in _deep_doc(_deep_download_moves.sweep_leftovers))

# C) the mpv start lock's description says what a second thread of the same process does
check("15.0.2 threads: _mpv_start_lock says a second thread in the same process waits without the time limit",
      "second thread" in _deep_doc(_thr_storage._mpv_start_lock))

# ============================================================== S-L2: one job's login is never another job's
# In the window several jobs run at once. The login handed to an mpv is held for the thread that starts it (not in
# os.environ), the opened-login files are deleted by the thread that opened them, and a typed password is only
# ever handed to the thread that holds it.
import threading as _sl2_threading  # noqa: E402

from ytmusic_cli import commands_player as _sl2_player  # noqa: E402
from ytmusic_cli import cookie_files as _sl2_cookies  # noqa: E402
from ytmusic_cli import keyring_logins as _sl2_keyring  # noqa: E402


def _sl2_in_thread(function):
    """Run `function` in another thread and return what it returned (re-raising its error)."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = function()
        except BaseException as exc:  # noqa: BLE001 - handed back to the test
            box["error"] = exc
    thread = _sl2_threading.Thread(target=run)
    thread.start()
    thread.join(10)
    if "error" in box:
        raise box["error"]
    return box.get("value")


os.environ.pop("MPV_YTDL_COOKIES", None)
with _sl2_player._mpv_login_env("/run/user/1000/ytmusic-cli/unlocked/use-aaaa.txt"):
    check("S-L2 inside the block, this thread's mpv gets the opened login",
          _sl2_cookies._login_setting().endswith("use-aaaa.txt"))
    check("S-L2 ... another thread (another job) does not see it",
          _sl2_in_thread(_sl2_cookies._login_setting) == "")
    check("S-L2 ... and the process environment never holds it",
          "MPV_YTDL_COOKIES" not in os.environ)
check("S-L2 after the block the thread's setting is put back", _sl2_cookies._login_setting() == "")

os.environ["MPV_YTDL_COOKIES"] = "keyring:work"
with _sl2_player._mpv_login_env(None):
    check("S-L2 a saved login that was not opened is hidden for this block only",
          _sl2_cookies._login_setting() == "" and _sl2_in_thread(_sl2_cookies._login_setting) == "keyring:work")
check("S-L2 ... and is back after it", _sl2_cookies._login_setting() == "keyring:work"
      and os.environ["MPV_YTDL_COOKIES"] == "keyring:work")
os.environ.pop("MPV_YTDL_COOKIES", None)

_sl2_dir = RUN / "ytmusic-cli" / "unlocked"
_sl2_dir.mkdir(parents=True, exist_ok=True)
_sl2_mine, _sl2_other = _sl2_dir / "use-1111111111111111.txt", _sl2_dir / "use-2222222222222222.txt"
for _sl2_path in (_sl2_mine, _sl2_other):
    _sl2_path.write_text("x")
_sl2_keyring._track_unlocked(_sl2_mine)
_sl2_in_thread(lambda: _sl2_keyring._track_unlocked(_sl2_other))          # opened by another job's thread
_sl2_keyring._delete_unlocked_copies(mine_only=True)
check("S-L2 a job that ends deletes the logins it opened ...", not _sl2_mine.exists())
check("S-L2 ... and not those another job has just opened", _sl2_other.exists())
_sl2_keyring._delete_unlocked_copies()
check("S-L2 closing the window (or exit) deletes every one",
      not _sl2_other.exists() and not _sl2_keyring._UNLOCKED_COPIES and not _sl2_keyring._COPY_OWNERS)

_sl2_asked: list[str] = []
_sl2_real_read = _sl2_keyring._read_secret
_sl2_keyring._read_secret = lambda prompt: (_sl2_asked.append(prompt), "typed-by-other")[1]
try:
    with _sl2_keyring._hold_typed_password():
        _sl2_keyring._SESSION_PASSWORD.extend(b"held-password")
        check("S-L2 the thread that holds a password is handed it",
              _sl2_keyring._ask_password("pw: ") == "held-password")
        check("S-L2 another thread is not: it is asked itself",
              _sl2_in_thread(lambda: _sl2_keyring._ask_password("pw: ")) == "typed-by-other" and len(_sl2_asked) == 1)
        _sl2_in_thread(_sl2_keyring._clear_session_password)
        check("S-L2 another thread cannot wipe a held password", bytes(_sl2_keyring._SESSION_PASSWORD) == b"held-password")
        _sl2_second_in = _sl2_threading.Event()

        def _sl2_second_holder() -> None:
            """Try to hold a password of its own while the first holder still does."""
            with _sl2_keyring._hold_typed_password():
                _sl2_second_in.set()
        _sl2_thread = _sl2_threading.Thread(target=_sl2_second_holder)
        _sl2_thread.start()
        check("S-L2 a second holder waits until the first has finished", not _sl2_second_in.wait(0.4))
    _sl2_thread.join(10)
    check("S-L2 ... and then goes ahead", _sl2_second_in.is_set() and not _sl2_keyring._SESSION_PASSWORD)
finally:
    _sl2_keyring._read_secret = _sl2_real_read

print(f"\n{'FAILED: ' + str(FAILURES) if FAILURES else 'all passed'}")
with contextlib.suppress(OSError):
    import shutil
    shutil.rmtree(SCRATCH, ignore_errors=True)
sys.exit(1 if FAILURES else 0)
