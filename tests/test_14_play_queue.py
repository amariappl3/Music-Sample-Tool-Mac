#!/usr/bin/env python3
"""tests/test_14_play_queue.py: playing a track puts it in the saved queue, right after the one playing.

Run:  python3 tests/test_14_play_queue.py
1. PersistentQueue.insert: places, clamping, saving, several processes at once;
2. queue_insert_point: where a played track goes (after the playing entry, else first) with a simulated mpv;
3. queue_entry_for: the entry that is made (and refused for a result with no usable ID);
4. a real mpv (silent output): the saved queue and mpv's playlist stay the same list through every case:
   nothing playing, something playing, repeats, skipping, --skip-current, a track that is not in the queue,
   an empty player with a full queue, a track that fails, "only play" (no queue), and a queue that cannot be
   saved (the track still plays and the problem is reported, never silent);
5. the real command line: `play --json`, the text lines, `--no-queue`, and the same list in mpv.
Part 4 and 5 are skipped when mpv or ffmpeg is not installed.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

SCRATCH = Path(tempfile.mkdtemp(prefix="t14playq-"))
os.environ.update(HOME=str(SCRATCH / "home"), XDG_RUNTIME_DIR=str(SCRATCH / "run"),
                  XDG_CONFIG_HOME=str(SCRATCH / "cfg"))
os.environ.pop("MPV_YTDL_COOKIES", None)
(SCRATCH / "home").mkdir()
(SCRATCH / "run").mkdir(mode=0o700)
(SCRATCH / "cfg" / "mpv").mkdir(parents=True)
(SCRATCH / "cfg" / "mpv" / "mpv.conf").write_text("ao=null\nvo=null\n")      # no sound card needed

from ytmusic_cli import commands_player, commands_queue, services  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.models import QueueEntry, SearchResult  # noqa: E402
from ytmusic_cli.storage import LibraryIndex, PersistentQueue  # noqa: E402

ENTRY_SCRIPT = next(PROJECT.glob("[0-9]*.[0-9]*.[0-9]*_*.py"))
FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def vid(n: int) -> str:
    """A well-formed 11-character video ID for track number n."""
    return f"Trk{n:08d}"


def entry(n: int) -> QueueEntry:
    """A remote queue entry for track n."""
    return QueueEntry(video_id=vid(n), title=f"Song {n}", artist="Band", target=f"https://music.youtube.com/watch?v={vid(n)}",
                      source="remote")


def titles(root: Path) -> list[str]:
    """The saved queue as a list of titles."""
    return [e.title for e in PersistentQueue(root).entries()]


print("1. PersistentQueue.insert")
root = SCRATCH / "lib1"
root.mkdir()
queue = PersistentQueue(root)
check("into an empty queue: place 1 of 1", queue.insert(0, [entry(1)]) == (1, 1))
check("at the end", queue.insert(1, [entry(2)]) == (2, 2))
check("in the middle: the rest move back", queue.insert(1, [entry(3)]) == (2, 3) and titles(root) == ["Song 1", "Song 3", "Song 2"])
check("past the end means the end", queue.insert(99, [entry(4)]) == (4, 4) and titles(root)[-1] == "Song 4")
check("before the start means the start", queue.insert(-5, [entry(5)]) == (1, 5) and titles(root)[0] == "Song 5")
check("it is saved: a new reader sees it", [e.video_id for e in PersistentQueue(root).entries()][0] == vid(5))
root2 = SCRATCH / "lib1b"
root2.mkdir()
code = ("import sys; sys.path.insert(0, sys.argv[1])\n"
        "from pathlib import Path\n"
        "from ytmusic_cli.models import QueueEntry\n"
        "from ytmusic_cli.storage import PersistentQueue\n"
        "q = PersistentQueue(Path(sys.argv[2]))\n"
        "for i in range(5):\n"
        "    n = int(sys.argv[3]) * 10 + i\n"
        "    q.insert(0, [QueueEntry(video_id=f'Trk{n:08d}', title=f'S{n}', target='x', source='remote')])\n")
procs = [subprocess.Popen([sys.executable, "-c", code, str(PROJECT), str(root2), str(k)]) for k in range(6)]
check("six processes inserting five tracks each: every exit is clean", all(p.wait(120) == 0 for p in procs))
seen = [e.video_id for e in PersistentQueue(root2).entries()]
check("... and not one track is lost or doubled", len(seen) == 30 and len(set(seen)) == 30, str(len(seen)))

print("2. queue_insert_point (a simulated mpv)")


class FakeMpv:
    """Just enough of MpvSession for _playing_queue_index."""
    path: str | None = None
    pos = -1

    def current_path(self): return self.path
    def current_position(self): return self.pos
    def close(self): pass


from ytmusic_cli.playback import MpvSession  # noqa: E402

REAL_RECONNECT = MpvSession.__dict__["reconnect"]


def with_mpv(path, pos):
    """Make the queue code see an mpv playing `path` at position `pos` (None path = no mpv at all)."""
    FakeMpv.path, FakeMpv.pos = path, pos
    commands_queue.MpvSession.reconnect = classmethod(lambda cls: None if path is None else FakeMpv())


def link(n: int) -> str:
    """The link mpv reports while playing track n."""
    return f"https://music.youtube.com/watch?v={vid(n)}"


root3 = SCRATCH / "lib2"
root3.mkdir()
for n in (1, 2, 3):
    PersistentQueue(root3).add([entry(n)])
with_mpv(None, -1)
check("no player: first", commands_queue.queue_insert_point(root3) == 0)
with_mpv(link(2), 1)
check("track 2 of 3 playing: right after it (index 2)", commands_queue.queue_insert_point(root3) == 2)
with_mpv(link(3), 2)
check("the last one playing: at the end", commands_queue.queue_insert_point(root3) == 3)
with_mpv(link(99), 0)
check("a track that is not in the queue is playing: first", commands_queue.queue_insert_point(root3) == 0)
with_mpv(None, -1)
commands_queue.MpvSession.reconnect = classmethod(lambda cls: FakeMpv())
FakeMpv.path, FakeMpv.pos = None, -1
check("a player with nothing loaded: first", commands_queue.queue_insert_point(root3) == 0)
PersistentQueue(root3).add([entry(2)])                  # a repeat: 1 2 3 2
with_mpv(link(2), 3)
check("a repeated track: the copy mpv is on decides (right after the second copy)",
      commands_queue.queue_insert_point(root3) == 4)
root3b = SCRATCH / "lib2b"
root3b.mkdir()
with_mpv(link(1), 0)
check("an empty queue: first", commands_queue.queue_insert_point(root3b) == 0)

print("3. queue_entry_for")
song = SearchResult(type="song", id=vid(7), title="Seven", artists=["A", "", "B"], album="Alb")
made = commands_player.queue_entry_for(song, "https://x/y", None)
check("a streamed result: remote entry with joined artists and album",
      made is not None and (made.video_id, made.title, made.artist, made.album, made.source, made.target)
      == (vid(7), "Seven", "A, B", "Alb", "remote", "https://x/y"), repr(made))
made = commands_player.queue_entry_for(song, "/music/seven.m4a", Path("/music/seven.m4a"))
check("a downloaded result: local entry pointing at the file", made is not None and made.source == "local"
      and made.target == "/music/seven.m4a")
check("a result with no usable ID makes no entry (the queue file would refuse it)",
      commands_player.queue_entry_for(SearchResult(type="song", id="bad id!", title="x"), "u", None) is None)
check("an entry's title falls back to the ID",
      commands_player.queue_entry_for(SearchResult(type="song", id=vid(8), title=""), "u", None).title == vid(8))

MPV, FFMPEG = shutil.which("mpv"), shutil.which("ffmpeg")
if not (MPV and FFMPEG):
    print("SKIP: mpv and ffmpeg are needed for parts 4 and 5")
    print(f"\n{'FAILED: ' + str(FAILURES) if FAILURES else 'all passed'}")
    sys.exit(1 if FAILURES else 0)

MpvSession.reconnect = REAL_RECONNECT                                  # undo the simulated mpv
MpvSession.append_and_verify.__kwdefaults__.update(attempt_timeout=2.0, delay=0.2, max_tries=2)   # a failure ends quickly

print("4. a real mpv: the saved queue and mpv's playlist are the same list")
LIB = SCRATCH / "lib"
LIB.mkdir()
FILES: dict[int, Path] = {}
for n in range(1, 12):
    wav = LIB / f"song{n}.wav"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=300",
                    "-ar", "8000", str(wav)], check=True)
    FILES[n] = wav
    LibraryIndex(LIB).record(vid(n), wav, title=f"Song {n}")


def file_entry(n: int) -> QueueEntry:
    """The queue entry for the downloaded copy of track n."""
    return QueueEntry(video_id=vid(n), title=f"Song {n}", target=str(FILES[n]), source="local")


def play(n: int, **kw) -> commands_player.PlayOutcome:
    """Play track n the way the window and `play` do: into the saved queue."""
    return commands_player.play_target(str(FILES[n]), queue_root=LIB, queue_entry=file_entry(n), **kw)


def mpv_list() -> list[int]:
    """mpv's playlist as track numbers."""
    session = MpvSession.reconnect()
    assert session is not None
    try:
        return [int(Path(t).stem.removeprefix("song")) for t in session.playlist_targets()]
    finally:
        session.close()


def mpv_pos() -> int:
    """The position mpv plays now."""
    session = MpvSession.reconnect()
    assert session is not None
    try:
        return session.current_position()
    finally:
        session.close()


def saved() -> list[int]:
    """The saved queue as track numbers."""
    return [int(e.title.split()[-1]) for e in PersistentQueue(LIB).entries()]


def same(label: str) -> None:
    """The two lists are the same list."""
    a, b = saved(), mpv_list()
    check(f"{label}: saved queue {a} = mpv's playlist {b}", a == b)


try:
    out = play(1)
    check("nothing playing, empty queue: plays, is number 1 of 1",
          out.outcome == "playing" and (out.queued_at, out.queue_size, out.queue_problem) == (1, 1, ""), repr(out))
    same("after the first")
    out = play(2)
    check("a track is playing: the new one plays next, number 2 of 2",
          out.outcome == "queued" and (out.queued_at, out.queue_size) == (2, 2), repr(out))
    out = play(3)
    check("another: goes in right after the PLAYING one (number 2), ahead of track 2",
          (out.outcome, out.queued_at, out.queue_size) == ("queued", 2, 3) and saved() == [1, 3, 2], repr(out))
    same("after the third")
    out = play(1)
    check("the same track again is added again, right after the playing copy",
          saved() == [1, 1, 3, 2] and out.queued_at == 2, str(saved()))
    same("after the repeat")
    check("mpv is still on the first track", mpv_pos() == 0)
    state = services.queue_state(LIB)
    check("the Queue page's playing marker is on entry 1", state.playing_index == 0, str(state.playing_index))
    check("player_skip moves on to the track that was added", services.player_skip() is True and mpv_pos() == 1)
    out = play(4)
    check("after skipping to the repeat, the next one goes after THAT copy",
          saved() == [1, 1, 4, 3, 2] and out.queued_at == 3, str(saved()))
    same("after skipping and adding")
    check("the playing marker follows mpv's position, not the first copy", services.queue_state(LIB).playing_index == 1)
    out = play(5, skip_current=True)
    check("--skip-current jumps straight to the new track (it is the next one now)",
          out.skipped is True and mpv_pos() == 2 and saved() == [1, 1, 5, 4, 3, 2], f"{out.skipped} {mpv_pos()} {saved()}")
    same("after skip-current")

    before = saved()
    out = commands_player.play_target(str(FILES[6]), queue_root=None)
    check("only play (no queue): added at the END of mpv, the saved queue is untouched",
          out.outcome == "queued" and out.queued_at is None and saved() == before and mpv_list()[-1] == 6, repr(out))

    ghost = QueueEntry(video_id=vid(50), title="Ghost 50", target="x", source="local")
    before = saved()
    try:
        commands_player.play_target(str(SCRATCH / "no" / "such.wav"), queue_root=LIB, queue_entry=ghost)
        check("a file that is gone is refused with a sentence", False)
    except YTMusicWrapperError as exc:
        check("a file that is gone is refused with a sentence, and nothing is added", "missing" in str(exc)
              and saved() == before, str(exc))
    services.player_quit()
    for number in (7, 8):                                      # a full queue, an empty player
        PersistentQueue(LIB).add([file_entry(number)])
    junk = LIB / "junk.wav"
    junk.write_text("this is not audio at all")
    before = saved()
    out = commands_player.play_target(str(junk), queue_root=LIB, queue_entry=ghost)
    check("a track mpv cannot play (nothing else playing): NOT added to the saved queue",
          not out.playing and out.queued_at is None and saved() == before, repr(out))
    check("... and nothing was said about the queue (the failure is the news)", out.queue_problem == "")
    services.player_quit()
    old = saved()
    out = play(9)
    check("an empty player and a full queue: the track goes FIRST and plays now",
          out.outcome == "playing" and saved() == [9, *old] and out.queued_at == 1, f"{saved()} {out}")
    check("... mpv has just that track (the two lists differ until Play queue; that is expected)",
          mpv_list() == [9] and mpv_pos() == 0)
    check("... and the Queue page marks it as playing", services.queue_state(LIB).playing_index == 0)

    services.player_quit()
    PersistentQueue(LIB).clear()
    out = commands_player.play_target(str(FILES[10]), queue_root=None)
    PersistentQueue(LIB).add([file_entry(7), file_entry(8)])
    out = play(11)
    check("a track playing that is not in the queue: the new one goes first in the queue and next in mpv",
          saved() == [11, 7, 8] and mpv_list() == [10, 11] and out.queued_at == 1, f"{saved()} {mpv_list()}")

    real_insert = PersistentQueue.insert
    PersistentQueue.insert = lambda self, position, new: (_ for _ in ()).throw(OSError(28, "No space left on device"))
    before = saved()
    out = play(2)
    check("a queue that cannot be saved: the track still plays, the problem is reported in words",
          out.playing and out.queued_at is None and "could not be added to the saved queue" in out.queue_problem
          and "No space" in out.queue_problem, repr(out))
    check("... and the saved queue is as it was", saved() == before)
    PersistentQueue.insert = real_insert
    real_point = commands_queue.queue_insert_point
    commands_queue.queue_insert_point = lambda root: (_ for _ in ()).throw(YTMusicWrapperError("queue file damaged"))
    out = play(3)
    check("a queue that cannot be read: the track plays, and says why it was not added",
          out.playing and out.queued_at is None and "could not be read" in out.queue_problem
          and "damaged" in out.queue_problem, repr(out))
    commands_queue.queue_insert_point = real_point
    out = commands_player.play_target(str(FILES[4]), queue_root=LIB, queue_entry=None)
    check("a result with no usable ID: it plays, and says it is not in the queue",
          out.playing and "no usable video ID" in out.queue_problem, repr(out))
finally:
    services.player_quit()

print("5. the `play` command (a stand-in search, real mpv and queue)")
from ytmusic_cli import cli  # noqa: E402

CLI_LIB = SCRATCH / "clilib"
CLI_LIB.mkdir()
FOUND = []
for n in (1, 2, 3):
    shutil.copy(FILES[n], CLI_LIB / FILES[n].name)               # the library only plays files inside its folder
    LibraryIndex(CLI_LIB).record(vid(n), CLI_LIB / FILES[n].name, title=f"Song {n}")
    FOUND.append(SearchResult(type="song", id=vid(n), title=f"Song {n}", artists=["Band"]))


class StandInYT:
    """The few parts of YouTubeMusic that `play` touches: the saved search and the library."""
    library_root = CLI_LIB

    def search_or_reuse(self, *args, **kw): return list(FOUND)
    def library_lookup(self, video_id): return LibraryIndex(CLI_LIB).lookup(video_id)


parser = cli._build_parser()


def run_play(*extra: str, as_json: bool = False) -> tuple[int, str, str]:
    """Run `play --use-last ...` through the real parser and handler; returns (exit code, stdout, stderr)."""
    args = parser.parse_args(["play", "--use-last", *extra])
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli._cmd_play(StandInYT(), args, as_json)
    return code, out.getvalue(), err.getvalue()


def cli_saved() -> list[str]:
    """The CLI library's saved queue, as titles."""
    return titles(CLI_LIB)


try:
    check("--no-queue is a known option, off by default",
          parser.parse_args(["play", "x"]).no_queue is False and parser.parse_args(["play", "x", "--no-queue"]).no_queue)
    code, out, err = run_play("--index", "1", as_json=True)
    try:
        data = json.loads(out)
    except ValueError:
        data = {}
    check("play --json: one JSON object that says it was queued as number 1 of 1",
          code == 0 and data.get("outcome") == "playing" and data.get("queued_at") == 1
          and data.get("queue_size") == 1 and data.get("queue") is True and data.get("queue_problem") == "",
          out[:200] + err[:200])
    code, out, err = run_play("--index", "2")
    check("play (text): says it plays next and its place in the saved queue",
          code == 0 and "plays next" in out and "Saved queue: number 2 of 2." in out, out + err)
    code, out, err = run_play("--index", "3")
    check("a third: number 2 of 3 (after the one playing, ahead of the second)",
          "Saved queue: number 2 of 3." in out and cli_saved() == ["Song 1", "Song 3", "Song 2"], out + str(cli_saved()))
    code, out, err = run_play("--index", "1", "--no-queue", as_json=True)
    data = json.loads(out) if out.strip().startswith("{") else {}
    check("--no-queue: plays, adds nothing, and the JSON says so",
          code == 0 and data.get("queue") is False and data.get("queued_at") is None
          and cli_saved() == ["Song 1", "Song 3", "Song 2"], out + err)
    code, out, err = run_play("--index", "2", "--no-queue")
    check("--no-queue (text): no 'Saved queue' line, and the old 'queued after it' wording",
          "Saved queue" not in out and "is queued after it" in out, out)
    session = MpvSession.reconnect()
    seen = [Path(t).stem for t in session.playlist_targets()] if session else []
    if session:
        session.close()
    check("mpv's list: the three queued tracks in queue order, then the two --no-queue ones at the end",
          seen[:3] == ["song1", "song3", "song2"] and seen[3:] == ["song1", "song2"], str(seen))
    PersistentQueue.insert = lambda self, position, new: (_ for _ in ()).throw(OSError(13, "Permission denied"))
    code, out, err = run_play("--index", "1")
    check("a queue that cannot be saved: exit 0 (it plays) but a warning in words on stderr",
          code == 0 and "the track is playing, but it could not be added to the saved queue" in err
          and "Permission denied" in err, err)
    code, out, err = run_play("--index", "1", as_json=True)
    data = json.loads(out) if out.strip().startswith("{") else {}
    check("... and in --json the problem is in the object", "Permission denied" in data.get("queue_problem", ""), out)
    PersistentQueue.insert = real_insert
finally:
    services.player_quit()
    PersistentQueue.insert = real_insert

# ---------------------------------------------------------------- skip waits for a just-started track (15.4.1)
# A playlist-next within ~50 ms of a track starting, while a client polls, can leave mpv's next file half-opened
# (found with tests/test_14_speed.py). skip() first lets the current track reach _SKIP_SETTLE_POS, briefly.
import time as _time  # noqa: E402

from ytmusic_cli import constants as _constants  # noqa: E402


def scripted_session(times, playing=None):
    """A real MpvSession whose replies come from a script: time-pos follows `times`, then stays at the last one."""
    session = object.__new__(MpvSession)
    sent, reads = [], iter(times)
    last = [None]
    playing_pos = [0] if playing is None else playing

    def fake_send(command):
        sent.append(command)
        if command[:2] == ["get_property", "time-pos"]:
            last[0] = next(reads, last[0])
            return {"data": last[0]}
        if command[:2] in (["get_property", "playlist-pos"], ["get_property", "playlist-playing-pos"]):
            return {"data": playing_pos[0] if command[1] == "playlist-playing-pos" else 0}
        if command[:2] == ["get_property", "playlist-count"]:
            return {"data": 3}
        return {"data": None}
    session._send = fake_send
    return session, sent


def on_fake_clock(action):
    """Run `action` with playback's clock replaced: each sleep moves it on by exactly the time asked for.

    The checks that COUNT reads use it, so a slow machine (a busy CI Mac, where a 20 ms sleep can take far longer)
    cannot reach _SKIP_SETTLE_MAX early and change the count. The checks that measure the real wait do not.
    """
    import types
    from ytmusic_cli import playback as _playback
    now = [0.0]
    real = _playback.time
    _playback.time = types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    try:
        return action()
    finally:
        _playback.time = real


s_play, sent_play = scripted_session([42.0])
start = _time.monotonic()
check("15.4.1 skip on a track already playing: one time-pos read, then playlist-next at once",
      s_play.skip() is True and sent_play[-1] == ["playlist-next"] and _time.monotonic() - start < 0.05
      and sum(c[:2] == ["get_property", "time-pos"] for c in sent_play) == 1)
s_new, sent_new = scripted_session([None, 0.01, 0.04, 0.12])
check("15.4.1 skip on a track that just started waits until it has played 0.1 s, then skips",
      on_fake_clock(s_new.skip) is True and sent_new[-1] == ["playlist-next"]
      and sum(c[:2] == ["get_property", "time-pos"] for c in sent_new) == 4)
s_stuck, sent_stuck = scripted_session([None])
start = _time.monotonic()
s_stuck.skip()
waited = _time.monotonic() - start
check("15.4.1 a stream still loading (no time-pos) is waited for at most _SKIP_SETTLE_MAX, then skipped anyway",
      sent_stuck[-1] == ["playlist-next"] and _constants._SKIP_SETTLE_MAX - 0.01 <= waited < _constants._SKIP_SETTLE_MAX + 1.0,
      f"{waited:.3f}s")
s_stale, sent_stale = scripted_session([0.3], playing=[-1])
start = _time.monotonic()
s_stale.skip()
check("15.4.1 a position left over from the track before (playlist-playing-pos not yet this entry) does not count",
      sent_stale[-1] == ["playlist-next"] and _time.monotonic() - start >= _constants._SKIP_SETTLE_MAX - 0.01)
s_back, sent_back = scripted_session([None, 0.05, 0.15], playing=[1])
s_back._send = (lambda real: (lambda c: {"data": 1} if c[:2] == ["get_property", "playlist-pos"] else real(c)))(s_back._send)
check("15.4.1 back (playlist-prev) waits the same way for a track that just started",
      on_fake_clock(s_back.back) is True and sent_back[-1] == ["playlist-prev"]
      and sum(c[:2] == ["get_property", "time-pos"] for c in sent_back) == 3, str(sent_back[-4:]))
s_last, sent_last = scripted_session([0.0])
s_last._send = (lambda real: (lambda c: {"data": 2} if c[:2] == ["get_property", "playlist-pos"] else real(c)))(s_last._send)
check("15.4.1 at the last track skip still returns False without waiting or sending playlist-next",
      s_last.skip() is False and ["playlist-next"] not in sent_last)

shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{'FAILED: ' + str(FAILURES) if FAILURES else 'all passed'}")
sys.exit(1 if FAILURES else 0)
