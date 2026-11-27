"""Tests for the shared core added in 14.0.0 (ui.py, services.py), without mpv or the internet.

Run from the project folder:
    python tests/test_14_core.py

What it checks:
  1. TerminalUI.choose(): numbered menu on stderr, retries, every "no answer" case
  2. set_ui(): only accepts a TerminalUI (or subclass); messages reach the installed one
  3. player_status() and friends: plain data from a simulated mpv; None/False with no mpv
  4. logins for the window: anonymous first (play_target); your own
     MPV_YTDL_COOKIES is used and restored (all the rules: test_14_logins.py)
  5. play_result(): albums are refused with a clear message; songs reach mpv
  6. start_queue(): an empty queue is a clear error; a full one is loaded from entry N
  7. did_you_mean(): a failing lookup gives [] instead of an error
  8. downloads for the window (14.0.1): the status as data, start, answer, stop
  9. login settings for the window (14.0.1): status, choices, use, settings, the
     `cookies` messages reach the window's interface
 10. nothing in the shared core reads the terminal directly (no input()/getpass
     outside ui.py), except the questions of `download --wait` and of
     `download --status` in a terminal
 11. every terminal option the window offers reaches the same code as the
     command line, checked the same way (14.1.0)
 12. album tracks YouTube Music gives no video ID for are taken from your
     library when you downloaded them before (14.1.2)
 13. a library record whose file is gone is removed, and that is said once,
     safely (14.1.3)
 14. the playing file is found fast, with the same answers; one shared
     library record per folder, re-read when the file changes, even with a
     coarse clock (14.2.1)
 15. code that must survive `python -O` (no assert) and SHA-1 marked as not
     for security (14.2.1)
 16. external tool paths: no symlink, writable parent, or PATH-based shebang
     can bypass the fixed-argument subprocess checks (14.4.0)
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import ast
import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t14-"))
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"))
os.environ.pop("MPV_YTDL_COOKIES", None)
(_home / "run").mkdir(mode=0o700)

from ytmusic_cli import commands_album, commands_player, commands_queue, hardening, services  # noqa: E402
from ytmusic_cli.models import QueueEntry, SearchResult  # noqa: E402
from ytmusic_cli.ui import TerminalUI, get_ui, set_ui  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


class Recorder(TerminalUI):
    """A user interface that records messages and gives scripted answers."""
    def __init__(self, secrets=()):
        self.said: list[tuple[str, bool]] = []
        self.secrets = list(secrets)
        self.secret_prompts: list[str] = []

    def interactive(self) -> bool:
        return True

    def say(self, text: str = "", *, error: bool = False) -> None:
        self.said.append((text, error))

    def ask_secret(self, prompt: str) -> str:
        self.secret_prompts.append(prompt)
        if not self.secrets:
            raise EOFError
        return self.secrets.pop(0)


class FakeSession:
    """A simulated mpv: a playlist, a pause flag; records what it is asked to do."""
    state = {}

    def __init__(self):
        self._sock_path = None
        self._pid = None

    def close(self): pass
    def is_playing(self): return self.state["playing"]
    def paused(self): return self.state["paused"]
    def media_title(self): return "A Title"
    def current_position(self): return self.state["pos"]
    def playlist_count(self): return len(self.state["list"])
    def progress(self): return (5.0, 60.0)
    def skip(self): return False
    def back(self): return False
    def pause_on(self): self.state["paused"] = True
    def pause_off(self): self.state["paused"] = False
    def append_and_verify(self, target):
        self.state["list"].append(target)
        self.state["cookies_seen"] = os.environ.get("MPV_YTDL_COOKIES")
        return "playing"
    def replace_playlist(self, targets, *, start_index=0):
        self.state["list"][:] = list(targets)
        self.state["pos"] = start_index
        self.state["cookies_seen"] = os.environ.get("MPV_YTDL_COOKIES")
    def stderr_tail(self): return ""
    def debug_state(self): return ""
    def playlist_targets(self): return list(self.state["list"])
    def move(self, index_from, index_to):
        """mpv's playlist-move: the entry takes the place of entry index_to; the playing one stays playing."""
        if self.state.get("move_fails"):
            raise YTMusicWrapperError("mpv did not answer")
        items = self.state["list"]
        playing = items[self.state["pos"]] if 0 <= self.state["pos"] < len(items) else None
        playing_slot = self.state["pos"]
        item = items.pop(index_from)
        items.insert(index_to if index_from > index_to else index_to - 1, item)
        if playing is not None:            # follow the playing entry by its slot (IDs may repeat)
            if playing_slot == index_from:
                self.state["pos"] = index_to if index_from > index_to else index_to - 1
            elif index_from > index_to and index_to <= playing_slot < index_from:
                self.state["pos"] = playing_slot + 1
            elif index_from < index_to and index_from < playing_slot < index_to:
                self.state["pos"] = playing_slot - 1


def simulate_mpv(running: bool, **extra) -> None:
    """Make MpvSession.reconnect/refresh return FakeSession (or None when not running)."""
    FakeSession.state = dict(running=running, playing=running, paused=False, pos=0, list=[], cookies_seen=None)
    FakeSession.state.update(extra)
    for mod in (commands_player, commands_queue):
        mod.MpvSession.reconnect = classmethod(lambda cls: FakeSession() if FakeSession.state["running"] else None)
        mod.MpvSession.refresh = classmethod(lambda cls, audio_only=True: (FakeSession(), "started"))


print("1. TerminalUI.choose()")
term = TerminalUI()
def menu(feed: str):
    """Run the terminal menu with `feed` as the typed answers."""
    old = sys.stdin
    sys.stdin, err, out = io.StringIO(feed), io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            got = term.choose("Q?", ["a", "b", "c"], on_no_answer="keeping X")
    finally:
        sys.stdin = old
    return got, err.getvalue(), out.getvalue()
got, err, out = menu("x\n2\n")
check("an invalid answer is asked again; '2' picks index 1", got == 1 and "Please enter one of 1, 2, 3." in err)
check("the menu goes to stderr, nothing to stdout", "[3] c" in err and out == "")
check("Enter means no answer", menu("\n")[0] is None and "(empty input; keeping X)" in menu("\n")[1])
check("Ctrl-D means no answer", menu("")[0] is None and "(no input; keeping X)" in menu("")[1])
check("five invalid answers stop asking", menu("9\n" * 5)[0] is None)

print("2. set_ui()")
try:
    set_ui(object())  # type: ignore[arg-type]
    check("a non-TerminalUI object is refused", False)
except TypeError:
    check("a non-TerminalUI object is refused", True)
rec = Recorder()
set_ui(rec)
get_ui().say("hello", error=True)
check("messages reach the installed interface", rec.said == [("hello", True)])

print("3. the player as data")
simulate_mpv(False)
check("no mpv: player_status().running is False", services.player_status().running is False)
check("no mpv: skip/back/pause give None, quit gives False",
      (services.player_skip(), services.player_back(), services.player_pause(), services.player_quit()) == (None, None, None, False))
simulate_mpv(True, pos=1, list=["a", "b"])
st = services.player_status()
check("with mpv: title, position, count, progress", (st.running, st.title, st.position, st.count, st.played, st.length)
      == (True, "A Title", 1, 2, 5.0, 60.0), repr(st))
check("pause toggles and reports the new state", services.player_pause() is True and services.player_pause() is False)
check("pause 'status' changes nothing", services.player_pause("status") is False and FakeSession.state["paused"] is False)
try:
    services.player_pause("sideways")
    check("an unknown pause mode is refused", False)
except ValueError:
    check("an unknown pause mode is refused", True)

print("4. logins for the window (details: tests/test_14_logins.py)")
from ytmusic_cli import signin  # noqa: E402
signin._saved_login = lambda context: "keyring:tester"      # a saved login exists
def fake_open(text):
    """Stand in for _open_login: 'asks the password' through the user interface."""
    get_ui().ask_secret("Password: ")
    return text
signin._open_login = fake_open
rec = Recorder(secrets=["pw"])
set_ui(rec)
simulate_mpv(False)
song_url = "https://music.youtube.com/watch?v=CCCCCCCCCCC"
out = commands_player.play_target(song_url)
check("a stream that plays starts anonymously: no password, mpv gets no login",
      out.playing and rec.secret_prompts == [] and FakeSession.state["cookies_seen"] is None)
os.environ["MPV_YTDL_COOKIES"] = "firefox"
simulate_mpv(False)
commands_player.play_target(song_url, explicit="firefox")
check("your own MPV_YTDL_COOKIES is used for a new mpv and restored",
      FakeSession.state["cookies_seen"] == "firefox" and os.environ.get("MPV_YTDL_COOKIES") == "firefox")
os.environ.pop("MPV_YTDL_COOKIES")

print("5. play_result()")
class FakeYT:
    """Only what play_result and did_you_mean need."""
    def library_lookup(self, vid): return None
    def partial_matches(self, *a, **k): raise services.YTMusicWrapperError("network down")
album = SearchResult(type="album", id="MPREb_abcdefg", title="An Album")
try:
    services.play_result(FakeYT(), album)  # type: ignore[arg-type]
    check("an album is refused with a clear message", False)
except services.YTMusicWrapperError as exc:
    check("an album is refused with a clear message", "cannot stream" in str(exc), str(exc))
simulate_mpv(False)
song = SearchResult(type="song", id="AAAAAAAAAAA", title="Song", url="https://music.youtube.com/watch?v=AAAAAAAAAAA")
out = services.play_result(FakeYT(), song)  # type: ignore[arg-type]
check("a song reaches mpv and plays", out.playing and FakeSession.state["list"] == [song.url])

print("6. start_queue()")
root = services.library_root(str(_home / "Music"))
try:
    services.start_queue(root)
    check("an empty queue is a clear error", False)
except services.YTMusicWrapperError as exc:
    check("an empty queue is a clear error", "empty" in str(exc))
from ytmusic_cli.storage import PersistentQueue  # noqa: E402
PersistentQueue(root).add([QueueEntry(video_id=v, title=v, artist="B", target=f"https://music.youtube.com/watch?v={v}", source="remote")
                          for v in ("DDDDDDDDDDD", "EEEEEEEEEEE")])
commands_queue._verify_after_start = lambda session, targets, start_index=0: (True, "", "", "")
commands_queue._refresh_targets = lambda entries, library: (entries, False)
simulate_mpv(False)
res = services.start_queue(root, start=2)
check("the queue is loaded and starts at entry 2", res.playing and res.count == 2 and res.start_index == 1
      and FakeSession.state["pos"] == 1 and res.session is None, repr(res))
state = services.queue_state(root)
check("queue_state lists the stored entries", [e.video_id for e in state.entries] == ["DDDDDDDDDDD", "EEEEEEEEEEE"])

print("7. did_you_mean()")
check("a failing lookup gives [] instead of an error", services.did_you_mean(FakeYT(), "x") == [])  # type: ignore[arg-type]

print("8. downloads for the window (14.0.1)")
from ytmusic_cli import commands_download, cookie_files  # noqa: E402
from ytmusic_cli.download import TrackTask  # noqa: E402
SENT: list = []
STATUS = {"ok": True, "threads": [{"thread": 1, "running": "Song", "waiting": 2}],
          "questions": [{"id": 3, "kind": "exists", "title": "Song", "answered": False,
                         "detail": {"path": "/m/a.m4a"}, "same_as": "exists",
                         "choices": ["nothing", "youtube", "custom", "replace"]},
                        {"id": 4, "kind": "tags", "title": "Other", "answered": True}]}


def fake_request(payload, *, start):
    """The background downloader: answers status, add, answer and stop."""
    SENT.append((payload, start))
    if payload["op"] == "status":
        return STATUS
    if payload["op"] == "add4":                     # 14.4.2: "add" plus quality, sample rate, channels
        return {"ok": True, "job": 5, "tracks": len(payload["tasks"]), "placed": [1, 0], "held": 0}
    if payload["op"] == "answer":
        return {"ok": True, "saved": payload["apply_all"]}
    return {"ok": True, "discarded_tracks": 1, "discarded_questions": 0}


services._dl_request = fake_request
commands_download._dl_request = fake_request
services._load_reports = lambda: []
set_ui(Recorder())
status = services.download_status()
check("the status is data: running, the summary lines, and only the questions still waiting",
      status.running and any("Download thread 1" in line for line in status.summary)
      and [q.id for q in status.questions] == [3] and status.questions[0].can_save, repr(status))
check("... never starts the downloader", all(start is False for _p, start in SENT))
question = status.questions[0]
check("a question lists only the answers it offers, in menu order",
      [k for k, _l in question.choices] == ["nothing", "youtube", "custom", "replace"], repr(question.choices))
try:
    services.answer_download_question(question, "login")
    check("an answer that is not offered is refused", False)
except services.YTMusicWrapperError:
    check("an answer that is not offered is refused", True)
recorded, message = services.answer_download_question(question, "nothing", apply_all=True)
check("an answer is sent (saved for the same problem when asked)",
      recorded and SENT[-1][0] == {"op": "answer", "id": 3, "choice": "nothing", "apply_all": True}, repr(SENT[-1]))
plan = commands_download.DownloadPlan(tracks=[("AAAAAAAAAAA", "https://x/a", "A")])
services._collect_download = lambda yt, target, kind, **kw: (yt, plan)
yt = type("YT", (), {"library_root": _home})()
lines = services.start_download(yt, "song words", "song", audio_format="opus")  # type: ignore[arg-type]
added = SENT[-1][0]
check("start_download queues the tracks with the background downloader (starting it)",
      added["op"] == "add4" and SENT[-1][1] is True and added["mode"] == "park"
      and TrackTask(**added["tasks"][0]).audio_format == "opus"
      and added["tasks"][0]["audio_quality"] == "96k" and added["tasks"][0]["sample_rate"] == "auto",
      repr(added)[:200])
check("... anonymous: no login is attached", added["tasks"][0]["cookie_source"] is None)
check("... and says where the tracks went", lines[0].startswith("Queued job 5: 1 track(s)"), repr(lines))
for bad in (("", "song", "m4a"), ("x", "artist", "m4a"), ("x", "song", "aiff")):
    try:
        services.start_download(yt, bad[0], bad[1], audio_format=bad[2])  # type: ignore[arg-type]
        check(f"start_download refuses {bad}", False)
    except services.YTMusicWrapperError:
        check(f"start_download refuses {bad}", True)
plan.tracks.clear()
try:
    services.start_download(yt, "an album", "album")  # type: ignore[arg-type]
    check("an album with nothing playable is a clear error", False)
except services.YTMusicWrapperError as exc:
    check("an album with nothing playable is a clear error", "no playable tracks" in str(exc))
check("stop_downloader says what was dropped", services.stop_downloader().startswith("Stopping. Dropped 1"))

print("9. login settings for the window (14.0.1)")
rec = Recorder()
set_ui(rec)
check("the status is the `cookies status` lines", services.login_overview()[0].startswith("Cookie folder:"))
check("the choices start with 'none' and list the browsers",
      services.login_choices()[0] == ("none (no login)", "none")
      and ("browser: firefox", "firefox") in services.login_choices())
check("login_use sets a default", "firefox" in services.login_use("firefox", "mpv")
      and cookie_files._cookie_default("mpv") == "firefox")
try:
    services.login_use("firefox", "everywhere")
    check("login_use refuses an unknown use", False)
except services.YTMusicWrapperError:
    check("login_use refuses an unknown use", True)
services.login_keep(True)
check("login_keep on is saved, and its explanation reaches the window's interface",
      services.login_settings().keep and any("On:" in text for text, _e in rec.said), repr(rec.said[-1:]))
services.login_keep(False)
check("login_keep off", not services.login_settings().keep)
settings = services.login_settings()
check("the settings are data", settings.auth_file is None and settings.saved_logins == []
      and settings.user_browsers is False, repr(settings))

print("11. every option the window offers, checked like the command line (14.1.0)")
seen: dict = {}
services.play_target = lambda target, **kw: (seen.update(play=kw), services.PlayOutcome(
    outcome="playing", session_state="started"))[1]
services.playable_target = lambda yt, result, label: ("https://music.youtube.com/watch?v=AAAAAAAAAAA", None)
services.play_result(None, SearchResult(type="song", id="AAAAAAAAAAA", title="T"),  # type: ignore[arg-type]
                     video=True, skip_current=True, pause_at_start=True, login="keyring:yt")
check("play: --video, --skip-current, --pause-at-start, --cookies reach play_target",
      seen["play"] == {"video": True, "skip_current": True, "pause_at_start": True,
                       "explicit": "keyring:yt", "may_offer": True, "cookies_given": True}, str(seen))
services.play_result(None, SearchResult(type="song", id="AAAAAAAAAAA", title="T"), login="none")  # type: ignore[arg-type]
check("play --cookies none: no login and no 'sign in now?'",
      seen["play"]["explicit"] == "none" and seen["play"]["may_offer"] is False)
try:
    services.play_result(None, SearchResult(type="song", id="AAAAAAAAAAA", title="T"),  # type: ignore[arg-type]
                         login="keyring:no spaces allowed!")
    check("a login text --cookies would refuse is refused", False)
except services.YTMusicWrapperError:
    check("a login text --cookies would refuse is refused", True)
services.start_queue_with_login = lambda root, **kw: (seen.update(start=kw), services.QueueStartResult(1, 0, True))[1]
services.start_queue(_home, 2, video=True, no_clear=True, login="firefox")
check("queue play: --start, --video, --no-clear, --cookies reach start_queue_with_login",
      seen["start"] == {"start": 2, "video": True, "no_clear": True, "explicit": "firefox",
                        "may_offer": True, "cookies_given": True}, str(seen))
got: dict = {}
services._collect_download = lambda yt, target, kind, **kw: (got.update(collect=kw), (yt, plan))[1]
plan.tracks[:] = [("AAAAAAAAAAA", "https://x/a", "A")]
services._resolve_login = lambda context, explicit: explicit
services.start_download(yt, "words", "song", audio_format="mp3", index=3, limit=9,  # type: ignore[arg-type]
                        album_fill="loose", video=True, skip_existing=False, never_ask=True, login="firefox")
added = SENT[-1][0]
task = added["tasks"][0]
check("download: --index, --limit, --album-fill reach the track list; --yes means no menu",
      got["collect"] == {"index": 3, "limit": 9, "album_fill": "loose", "interactive": False}, str(got))
check("... --format, --video, --no-skip-existing, --cookies reach the track; --yes is mode 'yes'",
      task["audio_format"] == "mp3" and task["keep_video"] is True and task["skip_existing"] is False
      and task["cookie_source"] == "firefox" and added["mode"] == "yes", str(task)[:200])
try:
    services.start_download(yt, "words", "song", album_fill="sideways")  # type: ignore[arg-type]
    check("an unknown --album-fill is refused", False)
except services.YTMusicWrapperError:
    check("an unknown --album-fill is refused", True)


class LookupYT:
    """Records the lookups the window asks for."""
    def get_playlist(self, target, limit=100):
        return {"title": "P\u202eX", "limit": limit}
    def get_related_tracks(self, target, limit=25):
        return [{"limit": limit}]
    def get_lyrics(self, target):
        return ""
    def suggestions(self, words):
        return ["a", "b"]
    def get_charts(self, country):
        return {"country": country}


lk = LookupYT()
check("playlist --limit 7 -> JSON text, invisible characters escaped",
      '"limit": 7' in services.lookup(lk, "playlist", "PLx", 7) and "\\u202e" in services.lookup(lk, "playlist", "PLx"))  # type: ignore[arg-type]
check("related defaults to --limit 25", '"limit": 25' in services.lookup(lk, "related", "x"))  # type: ignore[arg-type]
check("lyrics without lyrics says so, as the terminal does",
      services.lookup(lk, "lyrics", "x") == "No lyrics available for this track.")  # type: ignore[arg-type]
for bad in (("video", "x", None), ("song", "  ", None), ("playlist", "x", 0), ("playlist", "x", 501)):
    try:
        services.lookup(lk, *bad)  # type: ignore[arg-type]
        check(f"lookup refuses {bad}", False)
    except services.YTMusicWrapperError:
        check(f"lookup refuses {bad}", True)
check("suggest and charts (--country, upper-cased)", services.suggest(lk, "da") == ["a", "b"]  # type: ignore[arg-type]
      and '"country": "GB"' in services.charts(lk, "gb"))  # type: ignore[arg-type]
from ytmusic_cli.help_text import _print_help  # noqa: E402
printed = io.StringIO()
with contextlib.redirect_stdout(printed):
    _print_help("cookies")
check("help text in the window is exactly what `help cookies` prints",
      services.help_text("cookies") + "\n" == printed.getvalue())
check("help topics: overview first", services.help_topics()[0] == "overview")
try:
    services.help_text("nonsense")
    check("an unknown help topic is refused", False)
except services.YTMusicWrapperError:
    check("an unknown help topic is refused", True)

print("12. album tracks with no video ID come from your library (14.1.2)")
import json as _json  # noqa: E402
from ytmusic_cli.models import AlbumResolution  # noqa: E402
from ytmusic_cli.storage import LibraryIndex  # noqa: E402

_lib = _home / "lib12"
_lib.mkdir()
_outside = _home / "outside12"
_outside.mkdir()
_records = {}


def _record(vid, title, *, artist="J. Cole", album="4 Your Eyez Only", when=1000, exists=True, where=None):
    """One download in the test library's index (the file is made unless exists=False)."""
    path = (where or _lib) / f"{title} [{vid}].m4a"
    if exists:
        path.write_text("audio")
    _records[vid] = {"path": str(path), "artist": artist, "album": album, "title": title,
                     "downloaded_at": when}


_record("LIBTRACK001", "For Whom The Bell Tolls")
_record("LIBTRACK002", "She's Mine, Pt. 1")                     # punctuation differs
_record("LIBTRACK003", "Immortal", artist="Nat King Cole")      # another artist
_record("LIBTRACK004", "Deja Vu", exists=False)                 # file deleted since
_record("LIBTRACK005", "Change", album="KOD")                   # another album
_record("LIBTRACK006", "Ville Mentality", where=_outside)       # outside the library
_record("LIBTRACK007", "Foldin Clothes", artist="J. Cole, Kendrick Lamar", when=1000)
_record("LIBTRACK008", "foldin clothes", when=2000)             # the same title, newer
_record("LIBTRACK009", "4 Your Eyez Only", artist="Coleman")    # "Cole" is not a whole word
(_lib / ".yt-index.json").write_text(_json.dumps(_records))
_TITLES = ["For Whom The Bell Tolls", "Immortal", "Deja Vu", "Ville Mentality", "She's Mine Pt. 1",
           "Change", "Neighbors", "Foldin Clothes", "She's Mine Pt. 2", "4 Your Eyez Only"]


def _eyez(album_artist="J. Cole", title="4 Your Eyez Only"):
    """The album as YouTube Music gives it without Premium: only #7 has a video ID."""
    rep = AlbumResolution(title=title, track_count=10, unavailable_rows=9, album_artist=album_artist)
    rep.slot_titles, rep.slot_artists = list(_TITLES), [""] * 10
    rep.slot_numbers = list(range(1, 11))
    rep.slots = [None] * 6 + ["NEIGHBORS01"] + [None] * 3
    return rep


class _LibYT:
    """Just enough of YouTubeMusic: the library folder, rows rebuilt like the real one."""
    _authed = False
    library_root = str(_lib)

    def __init__(self, report=None):
        self.report = report

    def resolve_album_report(self, target):
        return self.report

    def _rebuild_album_rows(self, report):
        lib = LibraryIndex(_lib)
        report.rows = []
        for i, vid in enumerate(report.slots):
            if vid is not None:
                local = lib.lookup(vid)
                report.rows.append((vid, str(local) if local else f"https://x/{vid}",
                                    report.slot_titles[i], report.album_artist, report.title))


rep = _eyez(title="4 your eyez only!")
filled = commands_album._fill_from_library(_LibYT(), rep)
check("same album (case and punctuation ignored), same title, same artist: filled from the library",
      rep.slots[0] == "LIBTRACK001" and rep.slots[4] == "LIBTRACK002", str(rep.slots))
check("... another artist, another album, a deleted file, a file outside the library, and a "
      "part-word artist ('Coleman') are never used",
      rep.slots[1] is None and rep.slots[5] is None and rep.slots[2] is None
      and rep.slots[3] is None and rep.slots[9] is None, str(rep.slots))
check("... two copies of one title: the newest download is used", rep.slots[7] == "LIBTRACK008",
      str(rep.slots))
check("... the rows point at the local files; the hidden count drops to what is still missing",
      filled == 3 and len(rep.rows) == 4 and all(not r[1].startswith("https") for r in rep.rows
                                                   if r[0] != "NEIGHBORS01")
      and rep.unavailable_rows == 6, f"{filled} {rep.rows} {rep.unavailable_rows}")
rep = _eyez(album_artist="")
check("no artist known for the album: nothing is filled (a title alone is not enough)",
      commands_album._fill_from_library(_LibYT(), rep) == 0 and rep.slots.count(None) == 9)
check("a damaged library index fills nothing and does not crash",
      (_home / "lib12b").mkdir() is None
      and ((_home / "lib12b" / ".yt-index.json").write_text("{not json") or True)
      and commands_album._fill_from_library(type("Y", (_LibYT,), {"library_root": str(_home / "lib12b")})(),
                                            _eyez()) == 0)

# Through _album_report: the library comes first; the sign-in is offered only for what is left.
for vid, title in (("LIBTRACK010", "Immortal"), ("LIBTRACK011", "Deja Vu"),
                   ("LIBTRACK012", "Ville Mentality"), ("LIBTRACK013", "Change"),
                   ("LIBTRACK014", "She's Mine Pt. 2"), ("LIBTRACK015", "4 Your Eyez Only")):
    _record(vid, title, when=3000)
(_lib / ".yt-index.json").write_text(_json.dumps(_records))
_asked: list = []


class _AskUI(Recorder):
    """Records whether the signed-in lookup is offered."""
    def interactive(self):
        return True

    def choose(self, question, options, **kwargs):
        _asked.append(question)
        return 1


_saved_album_login = commands_album._album_login
commands_album._album_login = lambda: ("login", "your saved login 'x'", "keyring:x")
ui12 = _AskUI()
set_ui(ui12)
yt12, rep = commands_album._album_report(_LibYT(_eyez()), "album")
said = " ".join(text for text, _err in ui12.said)
check("every missing track is in your library: all 10 queued, no sign-in offered, no "
      "'resolved 1 of 10' warning", len(rep.rows) == 10 and not _asked
      and "9 track(s) YouTube Music gave no video ID for are in your library" in said
      and "resolved" not in said, f"{len(rep.rows)} {_asked} {said[:200]}")
del _records["LIBTRACK015"]
(_lib / ".yt-index.json").write_text(_json.dumps(_records))
_asked.clear()
yt12, rep = commands_album._album_report(_LibYT(_eyez()), "album")
check("one still missing: the sign-in is offered for 1 hidden track, not 9",
      len(rep.rows) == 9 and len(_asked) == 1 and "hides 1 track(s)" in _asked[0], str(_asked))
commands_album._album_login = _saved_album_login
set_ui(TerminalUI())

print("13. a library record whose file is gone is removed, and that is said (14.1.3)")
_lib13 = _home / "lib13"
_lib13.mkdir()
_gone = _lib13 / "Unknown Album" / "Immortal [GONETRACK01].m4a"
_kept = _lib13 / "Change [KEPTTRACK01].m4a"
_kept.write_text("audio")
(_lib13 / ".yt-index.json").write_text(_json.dumps({
    "GONETRACK01": {"path": str(_gone), "artist": "J. Cole", "album": "4 Your Eyez Only",
                    "title": "Immortal\u202e\x1b[31m", "downloaded_at": 1},
    "KEPTTRACK01": {"path": str(_kept), "artist": "J. Cole", "album": "4 Your Eyez Only",
                    "title": "Change", "downloaded_at": 1}}))
ui13 = Recorder()
set_ui(ui13)
_index13 = LibraryIndex(_lib13)
first = _index13.lookup("GONETRACK01")
second = _index13.lookup("GONETRACK01")
warnings13 = [text for text, err in ui13.said if "its file is gone" in text]
check("a file that is gone: None, and one warning naming the track, the album and the old path",
      first is None and len(warnings13) == 1 and "Immortal" in warnings13[0]
      and "(4 Your Eyez Only)" in warnings13[0] and str(_gone) in warnings13[0]
      and all(err for text, err in ui13.said if "its file is gone" in text), str(ui13.said))
check("... said once: the record is removed, so the next lookup says nothing",
      second is None and len([t for t, _e in ui13.said if "its file is gone" in t]) == 1)
check("... text from the index cannot reach the terminal raw (escape and direction codes shown as codes)",
      "\x1b" not in warnings13[0] and "\u202e" not in warnings13[0], repr(warnings13))
on_disk = _json.loads((_lib13 / ".yt-index.json").read_text())
check("... the record is gone from the index file; the other record is untouched",
      "GONETRACK01" not in on_disk and "KEPTTRACK01" in on_disk)
check("a file that is still there: returned, nothing said",
      _index13.lookup("KEPTTRACK01") == _kept and len(ui13.said) == 1, str(ui13.said))
set_ui(TerminalUI())

print("14. finding the playing file: fast, same answers, one shared record (14.2.1)")
import time  # noqa: E402
from ytmusic_cli.storage import LibraryIndex  # noqa: E402
lib_root = _home / "Music14"
(lib_root / "A").mkdir(parents=True)
song = lib_root / "A" / "t.m4a"
song.write_bytes(b"x")
other = lib_root / "A" / "u.m4a"
other.write_bytes(b"y")
LibraryIndex(lib_root).record("AAAAAAAAAAA", song, artist="a", album="b", title="t")
link = _home / "link14.m4a"
link.symlink_to(song)
index = LibraryIndex(lib_root)
check("the exact path mpv plays is found", index.lookup_by_path(song) == "AAAAAAAAAAA")
check("... and through a link, or another spelling of the path (the full search still runs)",
      index.lookup_by_path(link) == "AAAAAAAAAAA"
      and index.lookup_by_path(Path(str(lib_root / "A" / ".." / "A" / "t.m4a"))) == "AAAAAAAAAAA")
check("a file that is not in the library is not claimed", index.lookup_by_path(other) is None)
check("LibraryIndex.shared() keeps one record per library folder",
      LibraryIndex.shared(lib_root) is LibraryIndex.shared(Path(str(lib_root) + "/")) is not None)
shared = LibraryIndex.shared(lib_root)
shared.lookup("AAAAAAAAAAA")                                   # read once
LibraryIndex(lib_root).record("BBBBBBBBBBB", other, artist="a", album="b", title="u")
check("the shared record sees a download another process recorded", shared.lookup("BBBBBBBBBBB") == other)
# A coarse clock: the next save keeps the same size and the same modification
# time (as on FAT/exFAT); only the file's identity changes. It must be seen.
before = os.stat(shared.index_path)
text = shared.index_path.read_text(encoding="utf-8")
swapped = text.replace('"title": "u"', '"title": "v"')
assert len(swapped) == len(text)
tmp_index = shared.index_path.with_suffix(".tmp14")
tmp_index.write_text(swapped, encoding="utf-8")
os.utime(tmp_index, ns=(before.st_atime_ns, before.st_mtime_ns))
os.replace(tmp_index, shared.index_path)
after = os.stat(shared.index_path)
check("a save with the same size and time (a coarse clock) is still noticed (the file's identity changed)",
      (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
      and (shared.entry("BBBBBBBBBBB") or {}).get("title") == "v")
big_root = _home / "Music14big"
big_root.mkdir()
big = LibraryIndex(big_root)
for i in range(2000):
    f = big_root / f"{i:05d}.m4a"
    f.write_bytes(b"x")
    big._data[f"C{i:010d}"] = {
        "path": str(f), "artist": "", "album": "", "title": "", "downloaded_at": i}
with big._lock:
    big._save_locked()
last = big_root / "01999.m4a"
start = time.perf_counter()
for _ in range(20):
    found = LibraryIndex.shared(big_root).lookup_by_path(last)
per_call = (time.perf_counter() - start) / 20 * 1000
check("with 2,000 downloads, finding the playing file takes under 10 ms (was ~50 ms)",
      found == "C0000001999" and per_call < 10, f"{per_call:.1f} ms, found {found}")

print("15. survives `python -O`; SHA-1 marked as not for security (14.2.1)")
asserts, sha = [], []
for folder in ("ytmusic_cli", "ytmusic_gui"):
    for path in sorted((PROJECT / folder).glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Assert):
                asserts.append(f"{folder}/{path.name}:{node.lineno}")
            if (isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("sha1", "md5")
                    and not any(k.arg == "usedforsecurity" for k in node.keywords)):
                sha.append(f"{folder}/{path.name}:{node.lineno}")
check("no assert in the program's code (python -O would drop the check)", not asserts, ", ".join(asserts))
check("every SHA-1/MD5 says usedforsecurity=False (they only fill a protocol field)", not sha, ", ".join(sha))

print("16. queue shuffle and its undo (packaged 14.2.2)")
import argparse  # noqa: E402
import json  # noqa: E402
import random  # noqa: E402

from ytmusic_cli import cli  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.storage import PersistentQueue  # noqa: E402

def track(letter: str) -> QueueEntry:
    """A queue entry whose video ID is the letter eleven times."""
    vid = letter * 11
    return QueueEntry(video_id=vid, title=f"Song {letter}", artist="A", album="B",
                      target=f"https://music.youtube.com/watch?v={vid}", source="remote")

shuffle_root = Path(tempfile.mkdtemp(prefix="shuffle-"))
queue6 = [track(c) for c in "ABCDEF"]
ids = lambda entries: "".join(e.video_id[0] for e in entries)   # noqa: E731
PersistentQueue(shuffle_root).replace_all(queue6)
simulate_mpv(False)
first = commands_queue.queue_shuffle(shuffle_root, rng=random.Random(7))
stored = PersistentQueue(shuffle_root).entries()
check("no mpv: the queue gets a new order of the same tracks, and mpv is not involved",
      sorted(ids(stored)) == list("ABCDEF") and ids(stored) != "ABCDEF" and ids(first.entries) == ids(stored)
      and first.mpv_action == "none", ids(stored))
check("... and the shuffle can be undone (queue_state says so)",
      commands_queue.queue_state(shuffle_root).shuffle_saved is True)
commands_queue.queue_shuffle(shuffle_root, rng=random.Random(8))
undone = commands_queue.queue_shuffle(shuffle_root, undo=True)
check("undo after two shuffles puts back YOUR order (from before the first shuffle)",
      ids(PersistentQueue(shuffle_root).entries()) == "ABCDEF" and undone.undone
      and commands_queue.queue_state(shuffle_root).shuffle_saved is False)
try:
    commands_queue.queue_shuffle(shuffle_root, undo=True)
    check("undo with nothing to undo is refused", False)
except YTMusicWrapperError as exc:
    check("undo with nothing to undo is refused, with a clear message", "Nothing to undo" in str(exc))

commands_queue.queue_shuffle(shuffle_root, rng=random.Random(3))
q = PersistentQueue(shuffle_root)
q.add([track("G")])
q.remove(next(i for i, e in enumerate(q.entries(), 1) if e.video_id[0] == "C"))
undone = commands_queue.queue_shuffle(shuffle_root, undo=True)
check("undo keeps a track added since at the end and a removed one removed (and says so)",
      ids(PersistentQueue(shuffle_root).entries()) == "ABDEFG"
      and (undone.added_since, undone.removed_since) == (1, 1), ids(PersistentQueue(shuffle_root).entries()))

PersistentQueue(shuffle_root).replace_all(queue6)
simulate_mpv(True, pos=3, list=[e.target for e in queue6])
playing_target = queue6[3].target
done = commands_queue.queue_shuffle(shuffle_root, rng=random.Random(11))
check("with mpv holding the queue: the playing track goes first and mpv gets the same order",
      done.mpv_action == "reordered" and ids(done.entries)[0] == "D"
      and FakeSession.state["list"] == [e.target for e in done.entries], ids(done.entries))
check("... while the same track keeps playing (mpv's position follows it)",
      FakeSession.state["list"][FakeSession.state["pos"]] == playing_target)
commands_queue.queue_shuffle(shuffle_root, undo=True)
check("undo gives mpv the old order back too, and the track still plays",
      FakeSession.state["list"] == [e.target for e in queue6]
      and FakeSession.state["list"][FakeSession.state["pos"]] == playing_target)

simulate_mpv(True, pos=0, list=["https://music.youtube.com/watch?v=" + "Z" * 11])
done = commands_queue.queue_shuffle(shuffle_root, rng=random.Random(5))
check("mpv playing something else: only the queue changes; mpv is left alone and that is said",
      done.mpv_action == "out-of-step" and FakeSession.state["list"] == ["https://music.youtube.com/watch?v=" + "Z" * 11])
commands_queue.queue_shuffle(shuffle_root, undo=True)

simulate_mpv(True, pos=0, list=[e.target for e in queue6], move_fails=True)
done = commands_queue.queue_shuffle(shuffle_root, rng=random.Random(5))
check("mpv not answering a move: reported as 'error' (the queue itself is shuffled)",
      done.mpv_action == "error" and ids(PersistentQueue(shuffle_root).entries()) == ids(done.entries))
commands_queue.queue_shuffle(shuffle_root, undo=True)

simulate_mpv(False)
try:
    PersistentQueue(shuffle_root).shuffle(list("stale"), None, random.Random(1))
    check("a queue changed in the meantime is not shuffled", False)
except YTMusicWrapperError as exc:
    check("a queue changed in the meantime is not shuffled", "changed in the meantime" in str(exc))
PersistentQueue(shuffle_root).replace_all([track("A")])
try:
    commands_queue.queue_shuffle(shuffle_root)
    check("one track: nothing to shuffle, said clearly", False)
except YTMusicWrapperError as exc:
    check("one track: nothing to shuffle, said clearly", "fewer than 2" in str(exc))

dupes = [track("A"), track("B"), track("A"), track("C")]
PersistentQueue(shuffle_root).replace_all(dupes)
commands_queue.queue_shuffle(shuffle_root, rng=random.Random(2))
commands_queue.queue_shuffle(shuffle_root, undo=True)
check("a track that is in the queue twice comes back in both places",
      ids(PersistentQueue(shuffle_root).entries()) == "ABAC")

commands_queue.queue_shuffle(shuffle_root, rng=random.Random(2))
raw = json.loads((shuffle_root / ".yt-queue.json").read_text())
raw["before_shuffle"].append({"video_id": "../../etc/passwd", "target": "/etc/passwd"})
raw["before_shuffle"].append("not an entry")
(shuffle_root / ".yt-queue.json").write_text(json.dumps(raw))
commands_queue.queue_shuffle(shuffle_root, undo=True)
check("the saved order is read as carefully as the queue (bad entries are dropped)",
      ids(PersistentQueue(shuffle_root).entries()) == "ABAC")

args = argparse.Namespace(undo=False)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = commands_queue._queue_cmd_shuffle(args, shuffle_root, False)
check("`queue shuffle` prints what it did and how to undo it",
      code == 0 and "Shuffled 4 track(s)" in out.getvalue() and "queue shuffle --undo" in out.getvalue(),
      out.getvalue())
out = io.StringIO()
with contextlib.redirect_stdout(out):
    commands_queue._queue_cmd_shuffle(argparse.Namespace(undo=True), shuffle_root, True)
answer = json.loads(out.getvalue())
check("`queue shuffle --undo --json` answers in JSON", answer["undone"] is True and answer["total"] == 4)
parsed = cli._build_parser().parse_args(["queue", "shuffle", "--undo"])
check("the command line knows `queue shuffle --undo`", parsed.queue_cmd == "shuffle" and parsed.undo is True)

print("17. the download format: saved default, one download, the command line (14.3.1)")
from ytmusic_cli.constants import AUDIO_FORMATS, DEFAULT_AUDIO_FORMAT  # noqa: E402
check("flac and wav can be downloaded too", {"flac", "wav"} <= set(AUDIO_FORMATS)
      and DEFAULT_AUDIO_FORMAT == "m4a")
check("with nothing saved, downloads use m4a", cookie_files.saved_download_format() == "m4a")
said = cookie_files.store_download_format("FLAC ")
check("a format can be saved (case and spaces forgiven), and what changed is said",
      cookie_files.saved_download_format() == "flac" and "flac" in said)
for bad in ("aiff", "", "../m4a", "m4a; rm", "\x1b[31mwav"):
    try:
        cookie_files.store_download_format(bad)
        check(f"an unknown format is refused: {bad!r}", False)
    except services.YTMusicWrapperError:
        check(f"an unknown format is refused: {bad!r}", cookie_files.saved_download_format() == "flac")
cookie_files.store_download_format("m4a")
check("saving m4a (the built-in default) leaves nothing in the settings file",
      "download_format" not in cookie_files._load_cookie_config())
cfg = cookie_files._load_cookie_config()
cfg["download_format"] = "<script>"
cookie_files._save_cookie_config(cfg)
recorder = Recorder()
set_ui(recorder)
check("a damaged saved format is ignored with a warning, never used",
      cookie_files.saved_download_format() == "m4a"
      and any("not one of" in text and error for text, error in recorder.said), str(recorder.said))
set_ui(TerminalUI())
cookie_files.store_download_format("mp3")
parser = cli._build_parser()
parsed = parser.parse_args(["download", "--default-format", "opus"])
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = commands_download._cmd_download(parsed, False)
check("`download --default-format opus` alone saves it, says so and downloads nothing",
      code == 0 and cookie_files.saved_download_format() == "opus" and "opus" in out.getvalue(), out.getvalue())
parsed = parser.parse_args(["download", "x", "--format", "wav"])
check("`download --format wav` is for that download only (the saved default is unchanged)",
      parsed.format == "wav" and parsed.default_format is None and cookie_files.saved_download_format() == "opus")
check("without --format, the parser leaves the choice to the saved default",
      parser.parse_args(["download", "x"]).format is None)
try:
    with contextlib.redirect_stderr(io.StringIO()):
        parser.parse_args(["download", "x", "--format", "aiff"])
    check("--format refuses an unknown format", False)
except SystemExit:
    check("--format refuses an unknown format", True)
real_saved = services.saved_download_format
services.saved_download_format = lambda: "not-a-format"       # proves which value is used
try:
    services.start_download(yt, "x", "song", audio_format=None)
    check("services.start_download with no format uses the saved default (and still checks it)", False)
except services.YTMusicWrapperError as exc:
    check("services.start_download with no format uses the saved default (and still checks it)",
          "Choose a format" in str(exc), str(exc))
finally:
    services.saved_download_format = real_saved
cookie_files.store_download_format("m4a")

print("18. download quality and sample rate: per format, checked everywhere (14.3.2, 14.4.1)")
from dataclasses import asdict  # noqa: E402
from ytmusic_cli import background, download  # noqa: E402
from ytmusic_cli.constants import (  # noqa: E402
    AUDIO_QUALITIES, AUDIO_SAMPLE_RATES, DEFAULT_AUDIO_QUALITIES, quality_problem, sample_rate_problem,
)
check("every format has 'auto' first; best has nothing else; the same formats everywhere",
      all(q[0] == "auto" for q in AUDIO_QUALITIES.values()) and AUDIO_QUALITIES["best"] == ("auto",)
      and set(AUDIO_QUALITIES) == set(AUDIO_FORMATS) == set(AUDIO_SAMPLE_RATES) == set(DEFAULT_AUDIO_QUALITIES))
check("lower bitrates are offered (m4a 64k, mp3 64k, opus 32k)",
      "64k" in AUDIO_QUALITIES["m4a"] and "64k" in AUDIO_QUALITIES["mp3"] and "32k" in AUDIO_QUALITIES["opus"])
check("each built-in default is one of its format's own choices",
      all(quality_problem(f, q) is None for f, q in DEFAULT_AUDIO_QUALITIES.items()))
check("pairings: mp3 320k yes, flac 320k no, m4a 16bit no, best auto only, opus 44.1k no",
      quality_problem("mp3", "320k") is None and quality_problem("flac", "320k")
      and quality_problem("m4a", "16bit") and quality_problem("best", "auto") is None
      and "no quality setting" in quality_problem("best", "128k")
      and sample_rate_problem("opus", "44.1k") and sample_rate_problem("wav", "44.1k") is None)
check("with nothing saved: the balanced defaults (m4a 128k, mp3 192k, opus 96k, flac/wav 16bit); rate auto",
      {f: cookie_files.saved_download_quality(f) for f in AUDIO_FORMATS} == DEFAULT_AUDIO_QUALITIES
      and DEFAULT_AUDIO_QUALITIES == {"m4a": "128k", "mp3": "192k", "opus": "96k", "flac": "16bit",
                                      "wav": "16bit", "best": "auto"}
      and all(cookie_files.saved_sample_rate(f) == "auto" for f in AUDIO_FORMATS))
cookie_files.store_download_quality("mp3", " 320K ")
cookie_files.store_download_quality("flac", "24bit")
cookie_files.store_download_quality("m4a", "auto")
cookie_files.store_sample_rate("wav", "44.1K")
check("each format keeps its own (case and spaces forgiven); 'auto' is kept when it is not the default",
      cookie_files.saved_download_quality("mp3") == "320k" and cookie_files.saved_download_quality("flac") == "24bit"
      and cookie_files.saved_download_quality("m4a") == "auto" and cookie_files.saved_download_quality("opus") == "96k"
      and cookie_files.saved_sample_rate("wav") == "44.1k" and cookie_files.saved_sample_rate("flac") == "auto")
for fmt, bad in (("flac", "320k"), ("mp3", "16bit"), ("best", "128k"), ("mp3", "999k"), ("mp3", "../x"),
                 ("aiff", "auto"), ("mp3", "\x1b[31m")):
    try:
        cookie_files.store_download_quality(fmt, bad)
        check(f"refused: {fmt} at {bad!r}", False)
    except services.YTMusicWrapperError:
        check(f"refused: {fmt} at {bad!r}", cookie_files.saved_download_quality("mp3") == "320k")
for fmt, bad in (("opus", "44.1k"), ("mp3", "96k"), ("wav", "22k")):
    try:
        cookie_files.store_sample_rate(fmt, bad)
        check(f"refused: sample rate {bad!r} for {fmt}", False)
    except services.YTMusicWrapperError:
        check(f"refused: sample rate {bad!r} for {fmt}", True)
cookie_files.store_download_quality("flac", "16bit")
cookie_files.store_download_quality("m4a", "128k")
cookie_files.store_sample_rate("wav", "auto")
check("saving a format's built-in default removes its entry",
      cookie_files._load_cookie_config().get("download_quality") == {"mp3": "320k"}
      and "download_sample_rate" not in cookie_files._load_cookie_config())
cfg = cookie_files._load_cookie_config()
cfg["download_quality"] = {"mp3": "16bit", "wav": ["x"], "evil": "320k"}
cfg["download_sample_rate"] = {"opus": "44.1k"}
cookie_files._save_cookie_config(cfg)
recorder = Recorder()
set_ui(recorder)
check("a damaged saved value is ignored with a warning, never used (the built-in default instead)",
      cookie_files.saved_download_quality("mp3") == "192k" and cookie_files.saved_download_quality("wav") == "16bit"
      and cookie_files.saved_sample_rate("opus") == "auto"
      and any(error for _text, error in recorder.said), str(recorder.said))
set_ui(TerminalUI())
cfg["download_quality"] = "not a dict"
cookie_files._save_cookie_config(cfg)
check("... even when it is not a dict", cookie_files.saved_download_quality("mp3") == "192k")
cookie_files.store_download_quality("mp3", "192k")
cookie_files.store_sample_rate("opus", "auto")
check("... and saving over it leaves a clean file", "download_quality" not in cookie_files._load_cookie_config()
      and "download_sample_rate" not in cookie_files._load_cookie_config())
plan = download._encoding_plan("mp3", "192k")
check("mp3: a bitrate is yt-dlp's preferredquality (kbps), its own conversion",
      plan.extract_quality == "192" and not plan.own and plan.extract_args == ())
plan = download._encoding_plan("mp3", "128k", "44.1k")
check("... with a sample rate: -ar 44100", plan.extract_args == ("-ar", "44100"))
check("flac/wav: fixed bit-depth options (flac 16bit: s16; wav 24bit: pcm_s24le), plus a rate",
      download._encoding_plan("flac", "16bit").extract_args == ("-sample_fmt", "s16")
      and download._encoding_plan("wav", "24bit", "48k").extract_args == ("-c:a", "pcm_s24le", "-ar", "48000"))
plan = download._encoding_plan("m4a", "96k")
check("m4a/opus with a bitrate: the tool re-encodes itself (yt-dlp would copy and ignore it)",
      plan.own and plan.own_args == ("-c:a", "aac", "-b:a", "96k")
      and download._encoding_plan("opus", "32k").own_args == ("-c:a", "libopus", "-b:a", "32k"))
check("m4a/opus at auto: YouTube's stream, untouched (no own step)",
      download._encoding_plan("m4a", "auto") == download._EncodingPlan()
      and download._encoding_plan("m4a", "auto", "44.1k").own_args == ("-c:a", "aac", "-ar", "44100"))
for args in (("m4a", "24bit"), ("opus", "96k", "44.1k"), ("mp3", "999k")):
    try:
        download._encoding_plan(*args)
        check(f"a bad pairing is refused again just before yt-dlp runs {args}", False)
    except services.YTMusicWrapperError:
        check(f"a bad pairing is refused again just before yt-dlp runs {args}", True)
task = download.TrackTask(video_id="AAAAAAAAAAA", url="https://music.youtube.com/watch?v=AAAAAAAAAAA",
                          title="t", audio_format="flac", audio_quality="24bit", sample_rate="44.1k")
got = background._task_from_dict(asdict(task))
check("the background downloader takes a quality and rate that fit the format",
      got.audio_quality == "24bit" and got.sample_rate == "44.1k")
old = asdict(task)
old.pop("audio_quality")
old.pop("sample_rate")
got = background._task_from_dict(old)
check("... a track sent without them (an older client) gets 'auto'", got.audio_quality == got.sample_rate == "auto")
check("... a quality or rate sent as null counts as 'auto' (an optional field left out)",
      background._task_from_dict(dict(asdict(task), audio_quality=None, sample_rate=None)).sample_rate == "auto")
for field, bad in (("audio_quality", "320k"), ("audio_quality", 24), ("audio_quality", ["24bit"]),
                   ("audio_quality", "x" * 500), ("sample_rate", "96k"), ("sample_rate", 44100)):
    try:
        background._task_from_dict(dict(asdict(task), **{field: bad}))
        check(f"... refused: {field}={str(bad)[:12]!r}", False)
    except services.YTMusicWrapperError:
        check(f"... refused: {field}={str(bad)[:12]!r}", True)
parsed = parser.parse_args(["download", "x", "--format", "mp3", "--quality", "64k", "--sample-rate", "44.1k"])
check("`download --quality 64k --sample-rate 44.1k` is parsed (one download only)",
      parsed.quality == "64k" and parsed.sample_rate == "44.1k" and parsed.default_quality is None
      and parsed.default_sample_rate is None)
for bad in (["--quality", "999k"], ["--sample-rate", "96k"]):
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(["download", "x", *bad])
        check(f"refused by the parser: {bad}", False)
    except SystemExit:
        check(f"refused by the parser: {bad}", True)
cookie_files.store_download_format("flac")
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = commands_download._cmd_download(parser.parse_args(
        ["download", "--default-quality", "24bit", "--default-sample-rate", "44.1k"]), False)
check("`download --default-quality 24bit --default-sample-rate 44.1k` saves both for the default format",
      code == 0 and cookie_files.saved_download_quality("flac") == "24bit"
      and cookie_files.saved_sample_rate("flac") == "44.1k", out.getvalue())
try:
    with contextlib.redirect_stdout(io.StringIO()):
        commands_download._cmd_download(parser.parse_args(["download", "--default-format", "m4a",
                                                           "--default-quality", "16bit"]), False)
    check("--default-quality that does not fit the format is refused", False)
except services.YTMusicWrapperError as exc:
    check("--default-quality that does not fit the format is refused", "m4a" in str(exc), str(exc))
for kw in ({"audio_quality": "24bit"}, {"sample_rate": "96k"}):
    try:
        services.start_download(yt, "x", "song", audio_format="mp3", **kw)
        check(f"services.start_download refuses {kw}", False)
    except services.YTMusicWrapperError as exc:
        check(f"services.start_download refuses {kw}", "mp3" in str(exc), str(exc))
real_request = commands_download._dl_request
commands_download._dl_request = lambda payload, start: {"ok": False, "error": "unknown request"}
try:
    commands_download._send_download([task], "song", 1, yes=True)
    check("an older downloader still running is named, with what to do", False)
except services.YTMusicWrapperError as exc:
    check("an older downloader still running is named, with what to do",
          "older version" in str(exc) and "--stop" in str(exc), str(exc))
finally:
    commands_download._dl_request = real_request
cookie_files.store_download_quality("flac", "16bit")
cookie_files.store_sample_rate("flac", "auto")
cookie_files.store_download_format("m4a")

print("19. notes: keys from links, limits, a damaged or hostile file (14.3.2)")
from ytmusic_cli import notes  # noqa: E402


def _raises(action):
    """The exception `action()` raised, or None."""
    try:
        action()
    except Exception as exc:  # noqa: BLE001  (the test looks at which one)
        return exc
    return None


for text, key in (("https://music.youtube.com/watch?v=AAAAAAAAAAA", "song:AAAAAAAAAAA"),
                  ("https://youtu.be/AAAAAAAAAAA", "song:AAAAAAAAAAA"),
                  ("https://music.youtube.com/watch?v=AAAAAAAAAAA&list=PLabcdefgh", "playlist:PLabcdefgh"),
                  ("https://music.youtube.com/browse/VLPLabcdefgh", "playlist:PLabcdefgh"),
                  ("https://music.youtube.com/browse/MPREb_abcdefg", "album:MPREb_abcdefg"),
                  ("https://music.youtube.com/channel/UCabcdefghij", "artist:UCabcdefghij")):
    check(f"note key of {text[24:]}: {key}", notes.note_key(text) == (key, False), str(notes.note_key(text)))
check("an album's playlist form asks for a lookup (one note for both forms)",
      notes.note_key("https://music.youtube.com/playlist?list=OLAK5uy_abcdefghijklmnopqrstuvwxyz0123456")[1] is True)
for bad in ("https://evil.com/watch?v=AAAAAAAAAAA", "", "javascript:alert(1)", "a" * 5000):
    try:
        notes.note_key(bad)
        check(f"not a YouTube link: refused ({bad[:20]!r})", False)
    except services.YTMusicWrapperError:
        check(f"not a YouTube link: refused ({bad[:20]!r})", True)
check("row keys: a video is a song; odd kinds and IDs have none",
      services.note_key_for("video", "AAAAAAAAAAA") == "song:AAAAAAAAAAA"
      and services.note_key_for("episode", "AAAAAAAAAAA") is None
      and services.note_key_for("song", "../../etc") is None
      and services.note_key_for("album", "MPREb_a/b") is None
      and services.note_key_for("album", "OLAK5uy_abc") is None)
folder = _home / "notes-test"
store = notes.NotesStore(folder)
check("no file yet: no notes, nothing written by reading", store.all() == [] and not folder.exists())
store.set("song:AAAAAAAAAAA", "  one\r\ntwo\x1b]52;c;evil\x07  ", "Title\x1b[31m")
got = store.get("song:AAAAAAAAAAA")
check("saved: control characters (escape codes) removed, new lines kept, title cleaned",
      got is not None and got.text == "one\ntwo]52;c;evil" and got.title == "Title[31m", repr(got))
check("the file and its lock are private (0600)", (store.path.stat().st_mode & 0o777) == 0o600
      and ((folder / ".notes.lock").stat().st_mode & 0o777) == 0o600)
try:
    store.set("song:AAAAAAAAAAA", "x" * (notes._MAX_NOTE_CHARS + 1))
    check("a note over the limit is refused, the old one kept", False)
except services.YTMusicWrapperError:
    check("a note over the limit is refused, the old one kept", store.get("song:AAAAAAAAAAA").text.startswith("one"))
for bad_key in ("song:../x", "file:AAAAAAAAAAA", "song:", "AAAAAAAAAAA"):
    try:
        store.set(bad_key, "x")
        check(f"a bad key is refused: {bad_key!r}", False)
    except services.YTMusicWrapperError:
        check(f"a bad key is refused: {bad_key!r}", True)
first = store.get("song:AAAAAAAAAAA")
try:
    store.set("song:AAAAAAAAAAA", "stale", expected=first.updated - 1)
    check("a save based on an older version raises NoteChanged and writes nothing", False)
except notes.NoteChanged:
    check("a save based on an older version raises NoteChanged and writes nothing",
          store.get("song:AAAAAAAAAAA").text == first.text)
check("a save based on the version shown works", store.set("song:AAAAAAAAAAA", "new", expected=first.updated)
      is not None and store.get("song:AAAAAAAAAAA").text == "new")
check("expected=0.0 means 'there was none': refused when one exists",
      isinstance(_raises(lambda: store.set("song:AAAAAAAAAAA", "z", expected=0.0)), notes.NoteChanged))
check("empty text deletes", store.set("song:AAAAAAAAAAA", "  ") is None and store.get("song:AAAAAAAAAAA") is None)
import json as _json  # noqa: E402
store.path.write_text(_json.dumps({"format": 1, "notes": {
    "song:BBBBBBBBBBB": {"text": "kept", "title": "t", "updated": 5},
    "song:../../x": {"text": "bad key"}, "song:CCCCCCCCCCC": {"text": 7},
    "album:MPREb_abcdefg": {"text": "y" * (notes._MAX_NOTE_CHARS + 1)}}}), encoding="utf-8")
check("entries with a bad key or bad fields are left out", [n.key for n in store.all()] == ["song:BBBBBBBBBBB"])
store.path.write_text("{oops", encoding="utf-8")
check("a damaged file: reading says so and names it; saving refuses and leaves it as it is",
      "damaged" in str(_raises(lambda: store.get("song:BBBBBBBBBBB")))
      and isinstance(_raises(lambda: store.set("song:BBBBBBBBBBB", "x")), services.YTMusicWrapperError)
      and store.path.read_text(encoding="utf-8") == "{oops")
store.path.unlink()
target = _home / "elsewhere.json"
target.write_text('{"notes": {}}', encoding="utf-8")
store.path.symlink_to(target)
check("a notes file that is a link is refused (never followed, never written through)",
      isinstance(_raises(lambda: store.set("song:BBBBBBBBBBB", "x")), services.YTMusicWrapperError)
      and target.read_text(encoding="utf-8") == '{"notes": {}}')
store.path.unlink()
store.set("song:BBBBBBBBBBB", "a")
reader = notes.NotesStore(folder)
reader.get("song:BBBBBBBBBBB")
notes.NotesStore(folder).set("song:BBBBBBBBBBB", "changed by another writer")
check("the read cache sees another writer's change", reader.get("song:BBBBBBBBBBB").text == "changed by another writer")
start = time.perf_counter()
for i in range(400):
    store.set(f"song:{i:011d}", f"note {i}")
saved_secs = time.perf_counter() - start
start = time.perf_counter()
for i in range(2000):
    reader.get(f"song:{i % 400:011d}")
read_secs = time.perf_counter() - start
check(f"fast: 400 saves {saved_secs:.2f}s; 2,000 reads (one click each) {read_secs * 1000:.0f} ms",
      saved_secs < 8 and read_secs < 1.0)
out = io.StringIO()
real_dir = notes._config_dir
notes._config_dir = lambda: folder
try:
    with contextlib.redirect_stdout(out):
        cli.main(["note", "https://youtu.be/DDDDDDDDDDD", "from", "the", "terminal"])
        cli.main(["note", "DDDDDDDDDDD"])
        cli.main(["note", "--list"])
        cli.main(["note", "DDDDDDDDDDD", "--clear"])
    said = out.getvalue()
    check("`note TARGET TEXT`, `note TARGET`, `note --list`, `note TARGET --clear`",
          "Saved the note for song:DDDDDDDDDDD" in said and "  from the terminal" in said
          and "deleted" in said and store.get("song:DDDDDDDDDDD") is None, said[-400:])
finally:
    notes._config_dir = real_dir

print("21. archival copies of notes, and notes bundles (14.4.1)")
import json as _json2  # noqa: E402
import shutil as _shutil  # noqa: E402
import subprocess as _sp  # noqa: E402
import zipfile  # noqa: E402
from ytmusic_cli import note_copies, notes_bundle  # noqa: E402
from ytmusic_cli.storage import LibraryIndex  # noqa: E402
lib_root = _home / "copies-lib"
(lib_root / "Art" / "Alb").mkdir(parents=True)
track = lib_root / "Art" / "Alb" / "Song [CCCCCCCCCCC].m4a"
ffmpeg_bin = _shutil.which("ffmpeg")
if ffmpeg_bin:
    _sp.run([ffmpeg_bin, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=duration=1", "-metadata",
             "comment=https://music.youtube.com/watch?v=CCCCCCCCCCC", "-metadata", "artist=Art", str(track)],
            check=True, timeout=60)
else:
    track.write_bytes(b"\0" * 2048)
LibraryIndex(lib_root).record("CCCCCCCCCCC", track, artist="Art", album="Alb", title="Song")
nstore = notes.NotesStore()
nstore.set("song:CCCCCCCCCCC", "keep this one")
check("copies are off until turned on: nothing is written with the music",
      note_copies.copies_setting() == (False, False)
      and note_copies.update_copies("song:CCCCCCCCCCC", lib_root) == []
      and not note_copies.sidecar_path(track).exists())
said = note_copies.store_copies("file")
done = note_copies.update_copies("song:CCCCCCCCCCC", lib_root)
side = note_copies.sidecar_path(track)
check("file: a .note.txt beside the track, with the song's name and link, then the note (0600)",
      "beside" in said and side.name == "Song [CCCCCCCCCCC].note.txt"
      and side.read_text(encoding="utf-8").startswith("YouTube Music note: Song\nhttps://music.youtube.com/watch?v=CCCCCCCCCCC")
      and side.read_text(encoding="utf-8").rstrip().endswith("keep this one")
      and (side.stat().st_mode & 0o777) == 0o600, str(done))


def comment_of(path):
    """The comment tag of a file, read with ffprobe."""
    out = _sp.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment", "-of", "csv=p=0", str(path)],
                  capture_output=True, text=True, timeout=60).stdout.strip()
    return out.strip('"')


if ffmpeg_bin and _shutil.which("ffprobe"):
    note_copies.store_copies("both")
    note_copies.update_copies("song:CCCCCCCCCCC", lib_root)
    check("tags: the comment holds the note, then the song's link; the other tags stay",
          comment_of(track) == "keep this one\n\nhttps://music.youtube.com/watch?v=CCCCCCCCCCC"
          and "Art" in _sp.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=artist", "-of", "csv=p=0",
                                str(track)], capture_output=True, text=True).stdout, comment_of(track))
    nstore.set("song:CCCCCCCCCCC", "")
    note_copies.update_copies("song:CCCCCCCCCCC", lib_root)
    check("a deleted note: the .note.txt goes, and the comment is the link alone again (nothing lost)",
          not side.exists() and comment_of(track) == "https://music.youtube.com/watch?v=CCCCCCCCCCC")
    nstore.set("song:CCCCCCCCCCC", "back again")
    trap = track.with_name(f"{track.stem}.notetag{track.suffix}")
    trap.symlink_to(_home / "tag-elsewhere.m4a")
    try:
        note_copies.update_copies("song:CCCCCCCCCCC", lib_root)
        check("a temporary tag file that is a link is refused (nothing written through it)", False)
    except services.YTMusicWrapperError:
        check("a temporary tag file that is a link is refused (nothing written through it)",
              not (_home / "tag-elsewhere.m4a").exists())
    trap.unlink()
side_trap = note_copies.sidecar_path(track)
side_trap.unlink(missing_ok=True)
side_trap.symlink_to(_home / "side-elsewhere.txt")
note_copies.store_copies("file")
try:
    note_copies.update_copies("song:CCCCCCCCCCC", lib_root)
    check("a .note.txt that is a link is refused (never written through)", False)
except services.YTMusicWrapperError:
    check("a .note.txt that is a link is refused (never written through)",
          not (_home / "side-elsewhere.txt").exists())
side_trap.unlink()
for bad in ("all", "", "../x"):
    try:
        note_copies.store_copies(bad)
        check(f"--copies refuses {bad!r}", False)
    except services.YTMusicWrapperError:
        check(f"--copies refuses {bad!r}", True)
note_copies.store_copies("none")
check("off again: the setting is gone, copies already written are left", "note_copies" not in
      cookie_files._load_cookie_config())
nstore.set("album:MPREb_abcdefg", "an album note")
bundle = _home / "export-one"
report = notes_bundle.export_bundle(bundle, lib_root, store=nstore)
zpath = _home / "export-one.zip"
with zipfile.ZipFile(zpath) as z:
    names = sorted(z.namelist())
    manifest = _json2.loads(z.read("manifest.json"))
check("export: a new .zip with the manifest, every note as text, and the song's track",
      report.notes == 2 and report.tracks == 1 and zpath.is_file() and (zpath.stat().st_mode & 0o777) == 0o600
      and "audio/Art/Alb/Song [CCCCCCCCCCC].m4a" in names and "notes/album_MPREb_abcdefg.txt" in names
      and manifest["audio"]["song:CCCCCCCCCCC"]["artist"] == "Art", str(names))
try:
    notes_bundle.export_bundle(zpath, lib_root, store=nstore)
    check("export never overwrites a file", False)
except services.YTMusicWrapperError:
    check("export never overwrites a file", not list(_home.glob(".export-one.zip.part")))
other_cfg = _home / "other-cfg"
other_lib = _home / "other-lib"
other_store = notes.NotesStore(other_cfg)
other_store.set("album:MPREb_abcdefg", "their own album note")
saved_cfg_env = os.environ["XDG_CONFIG_HOME"]
report = notes_bundle.import_bundle(zpath, other_lib, store=other_store)
check("import: new notes added, a note you have with other text kept as yours, the track placed and recorded",
      report.notes == 1 and report.kept == 1 and report.tracks == 1
      and other_store.get("album:MPREb_abcdefg").text == "their own album note"
      and other_store.get("song:CCCCCCCCCCC").text == "back again"
      and (LibraryIndex(other_lib).lookup("CCCCCCCCCCC") or Path("/")).resolve()
      == (other_lib / "Art" / "Alb" / "Song [CCCCCCCCCCC].m4a").resolve(), str(report))
report = notes_bundle.import_bundle(zpath, other_lib, replace=True, store=other_store)
check("import --replace takes the bundle's text; a track you have is not copied again",
      other_store.get("album:MPREb_abcdefg").text == "an album note" and report.tracks == 0)


def hostile(name, files, manifest_audio=None, notes_part=None):
    """A bundle made to attack: `files` {name: bytes}, a manifest naming them."""
    path = _home / f"hostile-{name}.zip"
    with zipfile.ZipFile(path, "w") as z:
        for member, data in files.items():
            if member.startswith("LINK:"):
                info = zipfile.ZipInfo(member[5:])
                info.external_attr = (0o120777 << 16)
                z.writestr(info, data)
            else:
                z.writestr(member, data)
        z.writestr("manifest.json", _json2.dumps({"format": "ytmusic-notes-bundle", "version": 1,
                                                  "notes": notes_part or {}, "audio": manifest_audio or {}}))
    return path


lib3 = _home / "lib3"
for label, rel in (("dotdot", "../../escape.m4a"), ("absolute", "/tmp/escape.m4a"), ("backslash", "..\\x.m4a"),
                   ("script", "Art/run.sh"), ("control", "Art/\x1b[31m.m4a")):
    path = hostile(label, {f"audio/{rel}": b"x" * 100},
                   {"song:DDDDDDDDDDD": {"path": rel, "artist": "A", "album": "B", "title": "T"}})
    report = notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / f"cfg-{label}"))
    check(f"hostile bundle ({label}): the track is refused and nothing lands outside the library",
          report.tracks == 0 and report.skipped and not (_home / "escape.m4a").exists()
          and not Path("/tmp/escape.m4a").exists(), str(report.skipped))
path = hostile("link", {"LINK:audio/Art/l.m4a": b"/etc/passwd"},
               {"song:DDDDDDDDDDD": {"path": "Art/l.m4a"}})
report = notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-link"))
check("hostile bundle (a link inside the zip): never followed or made",
      report.tracks == 0 and not (lib3 / "Art" / "l.m4a").exists(), str(report.skipped))
(lib3 / "Art").mkdir(parents=True, exist_ok=True)
(lib3 / "Out").symlink_to(_home)
path = hostile("symlinked-folder", {"audio/Out/escape2.m4a": b"x" * 100},
               {"song:EEEEEEEEEEE": {"path": "Out/escape2.m4a"}})
report = notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-sf"))
check("hostile bundle (a library folder that is a link out): refused", report.tracks == 0
      and not (_home / "escape2.m4a").exists(), str(report.skipped))
path = hostile("notes", {}, None, {"song:../x": {"text": "a"}, "evil:AAAAAAAAAAA": {"text": "b"},
                                   "song:FFFFFFFFFFF": {"text": "ok\x1b]52;c;x\x07"},
                                   "song:GGGGGGGGGGG": {"text": "y" * (notes._MAX_NOTE_CHARS + 5)}})
st = notes.NotesStore(_home / "cfg-notes")
report = notes_bundle.import_bundle(path, lib3, store=st)
check("hostile bundle (bad notes): bad keys and over-long notes skipped; text cleaned like a typed note",
      report.notes == 1 and st.get("song:FFFFFFFFFFF").text == "ok]52;c;x" and len(report.skipped) == 3,
      str(report.skipped))
bomb = _home / "bomb.zip"
with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("manifest.json", b" " * (notes_bundle._MAX_MANIFEST_BYTES + 10))
try:
    notes_bundle.import_bundle(bomb, lib3, store=notes.NotesStore(_home / "cfg-bomb"))
    check("a manifest bigger than its cap (a zip bomb) is refused while reading", False)
except services.YTMusicWrapperError as exc:
    check("a manifest bigger than its cap (a zip bomb) is refused while reading", "too big" in str(exc), str(exc))
fake = _home / "fake.zip"
with zipfile.ZipFile(fake, "w") as z:
    z.writestr("manifest.json", '{"format": "something-else", "notes": {}}')
for label, path in (("another kind of zip", fake), ("not a zip at all", zpath.with_name("plain.txt"))):
    if label == "not a zip at all":
        path.write_text("hello", encoding="utf-8")
    try:
        notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-fake"))
        check(f"refused: {label}", False)
    except services.YTMusicWrapperError:
        check(f"refused: {label}", True)

# Takeover review (14.4.1): damaged zips are refused with a message, sizes are counted as read.
def damaged(name, manifest_audio, files, flip):
    """A stored (uncompressed) bundle with one byte changed in the member named `flip` (a bad checksum)."""
    path = _home / f"damaged-{name}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:
        for member, data in files.items():
            z.writestr(member, data)
        z.writestr("manifest.json", _json2.dumps({"format": "ytmusic-notes-bundle", "version": 1,
                                                  "notes": {"song:HHHHHHHHHHH": {"text": "fine"}},
                                                  "audio": manifest_audio}))
    raw = bytearray(path.read_bytes())
    marker = b'"fine"' if flip == "manifest.json" else files[flip][:16]
    at = raw.index(marker) + 2
    raw[at] ^= 0x01
    path.write_bytes(bytes(raw))
    return path


path = damaged("manifest", {}, {}, "manifest.json")
try:
    notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-dm"))
    check("a bundle whose manifest fails its checksum is refused with a message (no crash)", False)
except services.YTMusicWrapperError as exc:
    check("a bundle whose manifest fails its checksum is refused with a message (no crash)",
          "damaged" in str(exc), str(exc))
path = damaged("track", {"song:IIIIIIIIIII": {"path": "Art/bad.m4a"}},
               {"audio/Art/bad.m4a": b"TRACKDATA-" * 50}, "audio/Art/bad.m4a")
report = notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-dt"))
check("... a track that fails its checksum is skipped and named; nothing half-written is left",
      report.tracks == 0 and report.notes == 1 and any("IIIIIIIIIII" in s for s in report.skipped)
      and not (lib3 / "Art" / "bad.m4a").exists() and not list((lib3 / "Art").glob(".*.import")),
      str(report.skipped))
real_total = notes_bundle._MAX_TOTAL_BYTES
notes_bundle._MAX_TOTAL_BYTES = 1500
try:
    path = hostile("total", {"audio/Big/one.m4a": b"a" * 1000, "audio/Big/two.m4a": b"b" * 1000},
                   {"song:JJJJJJJJJJJ": {"path": "Big/one.m4a"}, "song:KKKKKKKKKKK": {"path": "Big/two.m4a"}})
    report = notes_bundle.import_bundle(path, lib3, store=notes.NotesStore(_home / "cfg-total"))
    check("the bundle's size limit counts the bytes really written (the second track stops, nothing left of it)",
          report.tracks == 1 and len(report.skipped) == 1 and not list((lib3 / "Big").glob(".*.import")),
          str(report.skipped))
finally:
    notes_bundle._MAX_TOTAL_BYTES = real_total
try:
    notes_bundle.import_bundle(_home, lib3, store=notes.NotesStore(_home / "cfg-dir"))
    check("importing a folder (not a file) is refused", False)
except services.YTMusicWrapperError:
    check("importing a folder (not a file) is refused", True)

print("20. leaving no empty folders behind at exit (14.3.2)")
from ytmusic_cli import keyring_logins  # noqa: E402
gone = _home / "gone-runtime"
saved_rt, saved_copies = os.environ.get("XDG_RUNTIME_DIR"), list(keyring_logins._UNLOCKED_COPIES)
os.environ["XDG_RUNTIME_DIR"] = str(gone)
keyring_logins._UNLOCKED_COPIES.clear()
try:
    keyring_logins._write_owner_list()
    check("with nothing open, the list of opened logins makes no folders", not gone.exists())
    folder = gone / "ytmusic-cli" / "unlocked"
    folder.mkdir(parents=True)
    stale = folder / f".owner-{os.getpid()}.list"
    stale.write_text("use-0123456789abcdef.txt\n")
    keyring_logins._write_owner_list()
    check("... and an old list of this process is still removed", not stale.exists() and folder.is_dir())
finally:
    keyring_logins._UNLOCKED_COPIES[:] = saved_copies
    if saved_rt is None:
        os.environ.pop("XDG_RUNTIME_DIR", None)
    else:
        os.environ["XDG_RUNTIME_DIR"] = saved_rt

print("22. external tool locations and script interpreters (14.4.0)")
tool_dir = Path(tempfile.mkdtemp(prefix=".tool-path-", dir=PROJECT))
tool = tool_dir / "safe-tool"
link = tool_dir / "tool-link"
try:
    tool.write_text("not a script\n", encoding="utf-8")
    tool.chmod(0o700)
    link.symlink_to(tool)
    check("a private regular tool is accepted and its symlink alias is refused",
          hardening._safe_executable(tool) and not hardening._safe_executable(link))
    check("PATH-based and argument-bearing script interpreters are refused",
          not hardening._safe_script_interpreter(b"#!/usr/bin/env python\n")
          and not hardening._safe_script_interpreter(b"#!/usr/bin/python3 -O\n"))
finally:
    link.unlink(missing_ok=True)
    tool.unlink(missing_ok=True)
    tool_dir.rmdir()

print("23. 14.4.1: tool folders, encrypted profiles everywhere, older profiles encrypted")
import grp as _grp  # noqa: E402
import pwd as _pwd  # noqa: E402
from ytmusic_cli import cookies_command, hardening, keyring_logins  # noqa: E402
# Under your home folder, not /tmp: every folder up to / is checked, and /tmp is anyone's.
mine = os.getuid()
_me = _pwd.getpwuid(mine)
upg_root = Path(tempfile.mkdtemp(prefix=".t14-upg-", dir=_me.pw_dir))   # the account's real home (HOME is a test folder)
tool_dir = upg_root / "env" / "bin"
tool_dir.mkdir(parents=True)
tool = tool_dir / "faketool"
tool.write_bytes(b"\x7fELF-not-really")
private_group = (not any(m not in (_me.pw_name, "root") for m in _grp.getgrgid(_me.pw_gid).gr_mem)
                 and not any(a.pw_gid == _me.pw_gid and a.pw_uid not in (mine, 0) for a in _pwd.getpwall()))
for folder in (upg_root, upg_root / "env", tool_dir):
    os.chmod(folder, 0o775)
os.chmod(tool, 0o775)
if private_group and mine != 0:
    walk = []
    for part in (tool, *tool.parents):
        st_part = part.lstat()
        walk.append(f"{part}:{oct(st_part.st_mode)}:{st_part.st_uid}")
    check("a tool in folders writable only by you and your private group is accepted (Ubuntu's normal 775)",
          hardening._safe_executable(tool), " ".join(walk))
else:
    print("  SKIP  private-group tool check (this account has no private group, or is root)")
os.chmod(tool_dir, 0o777)
check("... a folder anyone can write is still refused", not hardening._safe_executable(tool))
os.chmod(tool_dir, 0o755)
link = tool_dir / "linked"
link.symlink_to(tool)
check("... and a symlinked tool is still refused", not hardening._safe_executable(link))
_shutil.rmtree(upg_root)
real_resolve = keyring_logins._resolve_tool
keyring_logins._resolve_tool = lambda *a, **k: (_ for _ in ()).throw(services.YTMusicWrapperError("not found"))
try:
    try:
        keyring_logins._gpg_base(_home)
        check("without GPG, the encrypted features say how to install it", False)
    except services.YTMusicWrapperError as exc:
        check("without GPG, the encrypted features say how to install it",
              "GPG" in str(exc) and "install" in str(exc), str(exc))
finally:
    keyring_logins._resolve_tool = real_resolve

from ytmusic_cli import macos as _macos  # noqa: E402
_KEYCHAIN: dict = {}
_saved_keychain = (_macos.keychain_store, _macos.keychain_lookup, _macos.keychain_delete)
_macos.keychain_store = lambda key, value: _KEYCHAIN.__setitem__(key, value)   # a stand-in Keychain
_macos.keychain_lookup = lambda key: _KEYCHAIN.get(key)
_macos.keychain_delete = lambda key: _KEYCHAIN.pop(key, None)
real_ask, real_new = keyring_logins._ask_password, keyring_logins._ask_new_password
keyring_logins._ask_password = lambda prompt: "test password 14.4.1"
keyring_logins._ask_new_password = lambda: "test password 14.4.1"
try:
    folder = cookie_files._cookie_folder(create=True)
    plain_cookies = (b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSAPISID\tSECRETVALUE\n"
                     b".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc\n")
    (folder / "old1.txt").write_bytes(plain_cookies)
    os.chmod(folder / "old1.txt", 0o600)
    (folder / "broken.txt").write_bytes(b"not a cookie file")
    os.chmod(folder / "broken.txt", 0o600)
    check("older plain profiles are listed (status and the Logins button use this)",
          cookie_files._legacy_profiles(folder) == ["broken", "old1"])
    lines = "\n".join(cookies_command._cookies_status_lines())
    check("... and status names the command that encrypts them", "cookies encrypt-old" in lines)
    recorder = Recorder()
    set_ui(recorder)
    code = cookies_command._cookies_encrypt_old(argparse.Namespace())
    set_ui(TerminalUI())
    sealed_bytes = (folder / "old1.enc").read_bytes() if (folder / "old1.enc").exists() else b""
    check("encrypt-old: a good profile is encrypted (no cookie value in it) and opens to the same cookies",
          b"SECRETVALUE" not in sealed_bytes and sealed_bytes != b"" and keyring_logins._open_cookie_profile(sealed_bytes, 'old1') == plain_cookies,
          str(recorder.said)[-300:])
    check("... its plain copy is deleted only after that", not (folder / "old1.txt").exists())
    check("... a broken one is named, left as it was, and the command reports a failure (1)",
          code == 1 and (folder / "broken.txt").read_bytes() == b"not a cookie file"
          and any("broken" in text and error for text, error in recorder.said), str(recorder.said))
    (folder / "old1.txt").write_bytes(plain_cookies)
    os.chmod(folder / "old1.txt", 0o600)
    set_ui(recorder)
    cookies_command._cookies_encrypt_old(argparse.Namespace())
    set_ui(TerminalUI())
    check("... a plain copy whose encrypted profile already exists is left alone (never overwritten)",
          (folder / "old1.txt").exists() and (folder / "old1.enc").read_bytes() == sealed_bytes)
    (folder / "old1.txt").unlink()
    (folder / "broken.txt").unlink()
    check("a saved profile is decrypted for every use: the bytes album lookups sign in with",
          cookie_files._cookie_file_bytes(str(folder / "old1.enc")) == plain_cookies)
    from ytmusic_cli import signin as _signin  # noqa: E402
    headers = _signin._ytmusic_login_headers("old1")
    check("... album-lookup sign-in works with an encrypted profile (14.4.0 said 'expired')",
          headers.get("authorization", "").startswith("SAPISIDHASH "), str(headers)[:120])
    big = _home / "big.txt"
    big.write_bytes(b"# Netscape HTTP Cookie File\n" + b"x" * (1024 * 1024 + 10))
    os.chmod(big, 0o600)
    try:
        cookie_files._cookie_file_bytes(str(big))
        check("a plain cookies.txt over 1 MB is still refused", False)
    except services.YTMusicWrapperError:
        check("a plain cookies.txt over 1 MB is still refused", True)
finally:
    keyring_logins._ask_password, keyring_logins._ask_new_password = real_ask, real_new
    keyring_logins._clear_session_password()
    _macos.keychain_store, _macos.keychain_lookup, _macos.keychain_delete = _saved_keychain

print("24. 14.4.2: lower sample rates and mono, on purpose; impossible pairings refused, never lowered quietly")
from ytmusic_cli.constants import (  # noqa: E402
    AUDIO_CHANNELS, SAMPLE_RATE_HZ, channels_problem, encoding_problem,
)
check("m4a, mp3, flac and wav offer 48k, 44.1k, 32k, 22.05k and 16k; opus and best only auto",
      all(AUDIO_SAMPLE_RATES[f] == ("auto", "48k", "44.1k", "32k", "22.05k", "16k") for f in ("m4a", "mp3", "flac", "wav"))
      and AUDIO_SAMPLE_RATES["opus"] == AUDIO_SAMPLE_RATES["best"] == ("auto",)
      and set(SAMPLE_RATE_HZ) == set(AUDIO_SAMPLE_RATES["mp3"]) - {"auto"}
      and all(v.isdigit() for v in SAMPLE_RATE_HZ.values()))
check("every format but best offers auto, stereo and mono; best only auto; the same formats everywhere",
      all(AUDIO_CHANNELS[f] == ("auto", "stereo", "mono") for f in AUDIO_FORMATS if f != "best")
      and AUDIO_CHANNELS["best"] == ("auto",) and set(AUDIO_CHANNELS) == set(AUDIO_FORMATS)
      and channels_problem("best", "mono") and channels_problem("mp3", "surround")
      and channels_problem("aiff", "mono"))
for args, ok in ((("mp3", "160k", "16k", "mono"), True), (("mp3", "192k", "22.05k"), False),
                 (("mp3", "320k", "32k"), True), (("mp3", "auto", "16k", "mono"), True),
                 (("m4a", "96k", "16k", "mono"), True), (("m4a", "128k", "16k", "mono"), False),
                 (("m4a", "192k", "16k"), True), (("m4a", "256k", "16k", "stereo"), False),
                 (("m4a", "256k", "22.05k"), True), (("m4a", "160k", "22.05k", "mono"), False),
                 (("m4a", "256k", "48k", "mono"), True), (("opus", "160k", "auto", "mono"), True),
                 (("opus", "32k", "16k"), False), (("flac", "24bit", "16k", "mono"), True),
                 (("wav", "16bit", "22.05k", "mono"), True), (("best", "auto", "auto", "mono"), False)):
    found = encoding_problem(*args)
    check(f"{'allowed' if ok else 'refused'}: {' '.join(args)}", (found is None) == ok, str(found))
found = encoding_problem("m4a", "128k", "16k", "mono") or ""
check("a refusal says the limit and what to change", "96k" in found and "stereo" in found, found)
check("mp3: rate and channels go to yt-dlp's conversion (-ar 16000 -ac 1)",
      download._encoding_plan("mp3", "64k", "16k", "mono") == download._EncodingPlan(
          extract_quality="64", extract_args=("-ar", "16000", "-ac", "1")))
check("flac: bit depth, then rate, then channels",
      download._encoding_plan("flac", "16bit", "22.05k", "stereo").extract_args
      == ("-sample_fmt", "s16", "-ar", "22050", "-ac", "2"))
check("m4a/opus at auto quality but mono: the tool re-encodes (yt-dlp would copy and ignore it)",
      download._encoding_plan("m4a", "auto", "auto", "mono").own_args == ("-c:a", "aac", "-ac", "1")
      and download._encoding_plan("opus", "32k", "auto", "mono").own_args
      == ("-c:a", "libopus", "-b:a", "32k", "-ac", "1"))
try:
    download._encoding_plan("mp3", "320k", "16k")
    check("an impossible pairing is refused again just before yt-dlp runs", False)
except services.YTMusicWrapperError as exc:
    check("an impossible pairing is refused again just before yt-dlp runs", "160k" in str(exc), str(exc))
task = download.TrackTask(video_id="AAAAAAAAAAA", url="https://music.youtube.com/watch?v=AAAAAAAAAAA",
                          title="t", audio_format="mp3", audio_quality="96k", sample_rate="22.05k",
                          channels="mono")
got = background._task_from_dict(asdict(task))
check("the background downloader takes channels and a low rate",
      got.channels == "mono" and got.sample_rate == "22.05k")
old = asdict(task)
old.pop("channels")
check("... a track sent without channels (an older client) gets 'auto'",
      background._task_from_dict(old).channels == "auto"
      and background._task_from_dict(dict(asdict(task), channels=None)).channels == "auto")
for field, bad in (("channels", "surround"), ("channels", 1), ("channels", ["mono"]),
                   ("audio_quality", "256k"), ("sample_rate", "8k")):
    try:
        background._task_from_dict(dict(asdict(task), **{field: bad}))
        check(f"... refused: {field}={bad!r}", False)
    except services.YTMusicWrapperError:
        check(f"... refused: {field}={bad!r}", True)
parsed = parser.parse_args(["download", "x", "--format", "mp3", "--sample-rate", "22.05k", "--channels", "MONO"])
check("`download --sample-rate 22.05k --channels mono` is parsed (case forgiven)",
      parsed.sample_rate == "22.05k" and parsed.channels == "mono" and parsed.default_channels is None)
for bad in (["--channels", "5.1"], ["--sample-rate", "22k"], ["--default-channels", "left"]):
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(["download", "x", *bad])
        check(f"refused by the parser: {bad}", False)
    except SystemExit:
        check(f"refused by the parser: {bad}", True)
check("with nothing saved: channels auto for every format",
      all(cookie_files.saved_channels(f) == "auto" for f in AUDIO_FORMATS))
cookie_files.store_download_format("mp3")
out, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    code = commands_download._cmd_download(parser.parse_args(
        ["download", "--default-sample-rate", "16k", "--default-channels", "mono"]), False)
check("`download --default-sample-rate 16k --default-channels mono` saves both for the default format",
      code == 0 and cookie_files.saved_sample_rate("mp3") == "16k" and cookie_files.saved_channels("mp3") == "mono"
      and cookie_files.saved_channels("flac") == "auto", out.getvalue())
check("... and warns that the saved 192k no longer fits 16k (never a silent refusal later)",
      "do not fit together" in err.getvalue() and "160k" in err.getvalue(), err.getvalue())
try:
    commands_download._cmd_download(parser.parse_args(["download", "x"]), False)
    check("a download with the clashing saved settings is refused before anything starts", False)
except services.YTMusicWrapperError as exc:
    check("a download with the clashing saved settings is refused before anything starts", "160k" in str(exc))
out, err = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    code = commands_download._cmd_download(parser.parse_args(["download", "--default-quality", "96k"]), False)
check("saving a fitting quality clears the warning", code == 0 and not err.getvalue()
      and cookie_files.saved_settings_problem("mp3") is None, err.getvalue())
try:
    commands_download._cmd_download(parser.parse_args(["download", "x", "--quality", "320k"]), False)
    check("a download whose quality the saved rate cannot take is refused before anything starts", False)
except services.YTMusicWrapperError as exc:
    check("a download whose quality the saved rate cannot take is refused before anything starts",
          "160k" in str(exc), str(exc))
try:
    cookie_files.store_channels("best", "mono")
    check("best cannot keep a saved channel choice", False)
except services.YTMusicWrapperError:
    check("best cannot keep a saved channel choice", True)
real_collect = services._collect_download
one_song = commands_download.DownloadPlan(tracks=[("AAAAAAAAAAA", "https://x/a", "A")])
services._collect_download = lambda yt, target, kind, **kw: (yt, one_song)
lines = services.start_download(yt, "song words", "song")  # type: ignore[arg-type]
sent = SENT[-1][0]["tasks"][0]
check("services.start_download uses the saved rate and channels",
      SENT[-1][0]["op"] == "add4" and sent["sample_rate"] == "16k" and sent["channels"] == "mono"
      and sent["audio_quality"] == "96k" and sent["audio_format"] == "mp3", repr(sent)[:200])
lines = services.start_download(yt, "song words", "song", channels="stereo",  # type: ignore[arg-type]
                                sample_rate="auto")
sent = SENT[-1][0]["tasks"][0]
check("... a choice for one download wins", sent["channels"] == "stereo" and sent["sample_rate"] == "auto")
try:
    services.start_download(yt, "x", "song", audio_format="m4a", audio_quality="256k",  # type: ignore[arg-type]
                            sample_rate="16k", channels="mono")
    check("services.start_download refuses an impossible pairing", False)
except services.YTMusicWrapperError as exc:
    check("services.start_download refuses an impossible pairing", "96k" in str(exc), str(exc))
services._collect_download = real_collect
cfg = cookie_files._load_cookie_config()
cfg["download_channels"] = {"mp3": "surround"}
cookie_files._save_cookie_config(cfg)
recorder = Recorder()
set_ui(recorder)
check("a damaged saved channel choice is ignored with a warning (auto instead)",
      cookie_files.saved_channels("mp3") == "auto" and any(error for _t, error in recorder.said))
set_ui(TerminalUI())
cookie_files.store_channels("mp3", "auto")
cookie_files.store_sample_rate("mp3", "auto")
cookie_files.store_download_quality("mp3", "192k")
cookie_files.store_download_format("m4a")
check("... and the built-in defaults leave a clean file",
      all(k not in cookie_files._load_cookie_config()
          for k in ("download_channels", "download_sample_rate", "download_quality")))

print("10. no terminal reads outside ui.py")
offenders = []
for path in sorted((PROJECT / "ytmusic_cli").glob("*.py")):
    if path.name == "ui.py":
        continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("input", "getpass"):
                offenders.append(f"{path.name}:{node.lineno}")
# Still reading the terminal directly: the questions of `download --wait` and
# `download --status` in a terminal (the window answers the background
# downloader's questions through services instead). 14.0.1 moved some of
# them from download.py to tagging.py and login_errors.py.
EXPECTED = {"download.py", "tagging.py", "login_errors.py", "commands_download.py"}
others = [o for o in offenders if o.split(":")[0] not in EXPECTED]
check("only the terminal questions of `download --wait` / `--status` read the terminal directly",
      not others, ", ".join(others))

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(FAILURES)
