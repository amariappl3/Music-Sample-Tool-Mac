"""Tests for the shared core added in 14.0.0 (ui.py, services.py), without mpv or the internet.

Run from the project folder:
    python tests/test_14_core.py

What it checks:
  1. TerminalUI.choose(): numbered menu on stderr, retries, every "no answer" case
  2. set_ui(): only accepts a TerminalUI (or subclass); messages reach the installed one
  3. player_status() and friends: plain data from a simulated mpv; None/False with no mpv
  4. mpv_login(): a saved login is opened only for a NEW mpv, handed over through
     MPV_YTDL_COOKIES, and the opened copy is deleted when the block ends; your own
     MPV_YTDL_COOKIES is restored
  5. play_result(): albums are refused with a clear message; songs reach mpv
  6. start_queue(): an empty queue is a clear error; a full one is loaded from entry N
  7. did_you_mean(): a failing lookup gives [] instead of an error
  8. nothing in the shared core reads the terminal directly (no input()/getpass outside ui.py)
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

from ytmusic_cli import commands_player, commands_queue, keyring_logins, services  # noqa: E402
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

print("4. mpv_login()")
opened = _home / "run" / "opened-login.txt"
def fake_resolve(context, explicit, *, may_offer):
    """Stand in for _resolve_login: 'open' a saved login after asking its password."""
    assert context == "mpv" and may_offer is False
    if explicit:
        return explicit
    get_ui().ask_secret("Password: ")
    opened.write_text("cookie")
    keyring_logins._track_unlocked(opened)
    return str(opened)
services._resolve_login = fake_resolve
rec = Recorder(secrets=["pw"])
set_ui(rec)
simulate_mpv(False)
with services.mpv_login():
    inside = os.environ.get("MPV_YTDL_COOKIES")
check("a new mpv gets the opened login through MPV_YTDL_COOKIES", inside == str(opened))
check("the password was asked through the user interface", rec.secret_prompts == ["Password: "])
check("the opened copy is deleted when the block ends", not opened.exists())
check("MPV_YTDL_COOKIES is removed again", "MPV_YTDL_COOKIES" not in os.environ)
rec = Recorder(secrets=["pw"])
set_ui(rec)
simulate_mpv(True)
with services.mpv_login():
    pass
check("a running mpv keeps its login: nothing opened, no password asked", rec.secret_prompts == [])
os.environ["MPV_YTDL_COOKIES"] = "firefox"
simulate_mpv(False)
with services.mpv_login():
    inside = os.environ.get("MPV_YTDL_COOKIES")
check("your own MPV_YTDL_COOKIES wins and is restored", inside == "firefox" and os.environ.get("MPV_YTDL_COOKIES") == "firefox")
os.environ.pop("MPV_YTDL_COOKIES")
simulate_mpv(False)
try:
    with services.mpv_login():
        raise RuntimeError("boom")
except RuntimeError:
    pass
check("the opened copy is deleted even when playing fails", not opened.exists() and "MPV_YTDL_COOKIES" not in os.environ)

print("5. play_result()")
services._resolve_login = lambda context, explicit, *, may_offer: None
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

print("8. no terminal reads outside ui.py")
offenders = []
for path in sorted((PROJECT / "ytmusic_cli").glob("*.py")):
    if path.name == "ui.py":
        continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if name in ("input", "getpass"):
                offenders.append(f"{path.name}:{node.lineno}")
# Still reading the terminal directly (moved in a later round): the download questions.
EXPECTED = {"download.py", "commands_download.py"}
others = [o for o in offenders if o.split(":")[0] not in EXPECTED]
check("only the download questions (next round) still read the terminal", not others, ", ".join(others))

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(FAILURES)
