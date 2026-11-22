"""Tests for "anonymous first" logins (14.0.0), without mpv, yt-dlp, a keyring or the internet.

Run from the project folder:
    python tests/test_14_logins.py

What it checks (a saved login is set up for every check unless it says otherwise):
  1. play_target(): local files, a running player and a stream that plays never
     open a login or ask a password; --cookies / MPV_YTDL_COOKIES is used from the
     start for a new mpv that streams; a locked "keyring:" you set yourself is
     hidden from mpv when it is not needed
  2. play_target() after a sign-in error: asks first; Yes opens the saved login
     (password now), restarts the player with it and deletes the opened copy;
     No, a non-login error, no saved login, --cookies, and no one to ask: no restart
  3. play_private() (--no-keep-alive): the same, for a private mpv
  4. start_queue_with_login(): a queue of local files never asks; a stream that
     fails with a sign-in error restarts with the saved login after Yes
  5. download --wait (_download_one): tried without a login first; the saved login
     is offered after a sign-in error, opened once per run; --yes never uses it
  6. the background downloader: a "login" answer may carry an opened login; a
     locked keyring name and a login with another answer are refused; the track
     retries with that login; a saved answer reuses it; the opened copy is kept
     while a saved answer may need it, and deleted when the session ends
  7. download --status: answering "login" opens the saved login in the terminal
     and sends only the opened copy, which the downloader then owns
  8. real error wordings sort as login / other / unrecognised; an unrecognised
     one is warned about loudly (once per wording, never in the trace), tagged
     in failure lists, and still offers the login (download --wait, background,
     play); the tool's own messages and mpv-only failures never do
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import builtins
import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t14l-"))
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"))
for _name in ("MPV_YTDL_COOKIES", "YTMUSIC_NO_COOKIE_FALLBACK", "YTMUSIC_TRACE"):
    os.environ.pop(_name, None)
(_home / "run").mkdir(mode=0o700)

from ytmusic_cli import (  # noqa: E402
    background, commands_download, commands_player, commands_queue, download, keyring_logins, login_errors,
    signin,
)
from ytmusic_cli.download import Question, TrackTask  # noqa: E402
from ytmusic_cli.models import QueueEntry  # noqa: E402
from ytmusic_cli.storage import PersistentQueue  # noqa: E402
from ytmusic_cli.ui import TerminalUI, set_ui  # noqa: E402

FAILURES = 0
AGE = "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate for some users."
GONE = "ERROR: [youtube] abc: Video unavailable. This video has been removed by the uploader"


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


class Recorder(TerminalUI):
    """A user interface with scripted menu answers that records what it is asked."""
    def __init__(self, choices=(), can_ask=True):
        self.choices = list(choices)
        self.asked: list[str] = []
        self.said: list[str] = []
        self.can_ask = can_ask

    def interactive(self) -> bool:
        return self.can_ask

    def say(self, text: str = "", *, error: bool = False) -> None:
        self.said.append(text)

    def choose(self, question, options, *, on_no_answer):
        self.asked.append(question)
        return self.choices.pop(0) if self.choices else None


# ---- a saved login that "asks its password" when opened -------------------
OPENED: list[Path] = []          # every opened copy made, in order
SAVED = {"mpv": "keyring:tester", "download": "keyring:tester"}


def fake_saved(context: str):
    """Stand in for _saved_login: what `cookies use` would have stored."""
    return SAVED.get(context)


def fake_open(text: str) -> str:
    """Stand in for _open_login: a keyring login 'asks its password' and becomes a file."""
    if not text.startswith("keyring:"):
        return text
    path = keyring_logins._unlocked_dir() / f"use-test{len(OPENED)}.txt"
    path.write_text("# Netscape HTTP Cookie File\n")
    keyring_logins._track_unlocked(path)
    OPENED.append(path)
    return str(path)


signin._saved_login = fake_saved
signin._open_login = fake_open


# ---- a simulated mpv -------------------------------------------------------
class FakeSession:
    """A simulated mpv. A stream 'needs a login' when state['needs_login'] is set:
    it then plays only if mpv was started with MPV_YTDL_COOKIES."""
    state: dict = {}

    def __init__(self):
        self._sock_path = None
        self._pid = None

    def close(self): pass
    def quit(self): self.state["quits"] += 1; self.state["running"] = False
    def shutdown(self): self.quit()
    def is_playing(self): return self.state["running"]
    def stderr_tail(self): return ""
    def debug_state(self): return ""
    def current_path(self): return self.state["list"][0] if self.state["list"] else None

    def _plays(self, targets):
        streams = any(t.startswith("https://") for t in targets)
        logged_in = self.state["started_with"] not in (None, "", "none")    # "none" = no login
        return not (streams and self.state["needs_login"] and not logged_in)

    def append_and_verify(self, target):
        self.state["list"].append(target)
        return "playing" if self._plays([target]) else "failed"

    def replace_playlist(self, targets, *, start_index=0):
        self.state["list"][:] = list(targets)

    def verify_or_retry_playing(self, targets, start_index=0):
        return self._plays(targets)


def start_mpv(cls, audio_only=True, foreground=False):
    """What starting mpv does here: note the login it was given (read at start, as mpv does)."""
    FakeSession.state["started"] += 1
    FakeSession.state["running"] = not foreground or FakeSession.state["running"]
    FakeSession.state["started_with"] = os.environ.get("MPV_YTDL_COOKIES")
    FakeSession.state["logins_seen"].append(FakeSession.state["started_with"])
    return FakeSession()


def refresh(cls, audio_only=True):
    """MpvSession.refresh: reuse a running mpv, else start one."""
    if FakeSession.state["running"]:
        return FakeSession(), "reused"
    return start_mpv(cls, audio_only), "started"


def simulate(running=False, needs_login=False, why=AGE):
    """Reset the simulated mpv. `why` is what yt-dlp says when a stream fails."""
    FakeSession.state = dict(running=running, needs_login=needs_login, started=0, quits=0,
                             list=[], started_with=None, logins_seen=[])
    for mod in (commands_player, commands_queue):
        mod.MpvSession.reconnect = classmethod(lambda cls: FakeSession() if FakeSession.state["running"] else None)
        mod.MpvSession.refresh = classmethod(refresh)
        mod.MpvSession.open_persistent = classmethod(start_mpv)
    commands_player._probe_stream_error = lambda url: why
    commands_queue._probe_stream_error = lambda url: why


commands_player._clear_last_socket = lambda: None
commands_queue._clear_last_socket = lambda: None
commands_queue.time.sleep = lambda s: None
commands_player.time.sleep = lambda s: None
STREAM = "https://music.youtube.com/watch?v=AAAAAAAAAAA"
LOCAL = str(_home / "Music" / "a.m4a")
(_home / "Music").mkdir()
Path(LOCAL).write_bytes(b"\0" * 16)


def opened_left() -> list[Path]:
    """Opened copies that still exist."""
    return [p for p in OPENED if p.exists()]


print("1. play_target(): when a login is opened at all")
rec = Recorder()
set_ui(rec)
simulate()
out = commands_player.play_target(LOCAL)
check("a local file: nothing opened, no question, mpv starts without a login",
      out.playing and not OPENED and not rec.asked and FakeSession.state["started_with"] is None)
simulate(running=True)
out = commands_player.play_target(STREAM, explicit="firefox")
check("a running player: nothing opened, even with --cookies (it keeps its own login)",
      out.playing and not OPENED and FakeSession.state["started"] == 0)
simulate()
out = commands_player.play_target(STREAM)
check("a stream that plays anonymously: no login, no password, no question",
      out.playing and not OPENED and not rec.asked and FakeSession.state["started_with"] is None)
simulate()
out = commands_player.play_target(STREAM, explicit="keyring:tester")
check("--cookies keyring:NAME for a new mpv that streams: opened and given to mpv from the start",
      out.playing and len(OPENED) == 1 and FakeSession.state["started_with"] == str(OPENED[0]))
check("... and the opened copy is deleted once mpv has its own", not opened_left())
check("... and MPV_YTDL_COOKIES is not left behind", "MPV_YTDL_COOKIES" not in os.environ)
OPENED.clear()
os.environ["MPV_YTDL_COOKIES"] = "keyring:tester"
simulate()
out = commands_player.play_target(LOCAL, explicit="keyring:tester")
check("your own MPV_YTDL_COOKIES=keyring:NAME with a local file: not opened, hidden from mpv",
      out.playing and not OPENED and FakeSession.state["started_with"] is None)
check("... and put back afterwards", os.environ.get("MPV_YTDL_COOKIES") == "keyring:tester")
os.environ.pop("MPV_YTDL_COOKIES")

print("2. play_target(): after a sign-in error")
rec = Recorder(choices=[0])
set_ui(rec)
simulate(needs_login=True)
out = commands_player.play_target(STREAM)
check("the question is asked once, naming the reason and the saved login",
      len(rec.asked) == 1 and "confirm your age" in rec.asked[0] and "tester" in rec.asked[0], str(rec.asked))
check("Yes: the saved login is opened only now (one password)", len(OPENED) == 1)
check("Yes: the player is stopped, restarted WITH the login, and plays",
      out.playing and out.login_retry and FakeSession.state["logins_seen"] == [None, str(OPENED[0])])
check("Yes: the opened copy is deleted afterwards", not opened_left())
OPENED.clear()
rec = Recorder(choices=[1])
set_ui(rec)
simulate(needs_login=True)
out = commands_player.play_target(STREAM)
check("No: nothing opened, no restart, the failure is reported as before",
      not out.playing and not out.login_retry and not OPENED and FakeSession.state["started"] == 1)
rec = Recorder(choices=[0])
set_ui(rec)
simulate(needs_login=True, why=GONE)
out = commands_player.play_target(STREAM)
check("an error a login cannot fix (removed video): no question", not out.playing and not rec.asked)
simulate(needs_login=True)
SAVED.pop("mpv")
out = commands_player.play_target(STREAM)
check("no saved login: no question (the usual hint suggests --cookies)", not out.playing and not rec.asked)
SAVED["mpv"] = "keyring:tester"
simulate(needs_login=True)
out = commands_player.play_target(STREAM, explicit="none")
check("--cookies none: no login and no question", not out.playing and not rec.asked and not OPENED)
rec = Recorder(choices=[0], can_ask=False)
set_ui(rec)
simulate(needs_login=True)
out = commands_player.play_target(STREAM)
check("no one to ask: no question, nothing opened, and a message says the saved login was not used",
      not out.playing and not rec.asked and not OPENED and any("was not used" in s for s in rec.said), str(rec.said))

print("3. play_private() (--no-keep-alive)")
commands_player.play_with_mpv.__globals__["_block_until_idle"] = lambda session, poll=1.0: None
commands_player.play_with_mpv.__globals__["_wait_for_process_exit"] = lambda pid, timeout=2.0: True
commands_player.play_with_mpv.__globals__["_remove_socket_dir"] = lambda path: None
commands_player.play_with_mpv.__globals__["MpvSession"] = commands_player.MpvSession
commands_player.play_with_mpv.__globals__["_probe_stream_error"] = lambda url: AGE
rec = Recorder(choices=[0])
set_ui(rec)
OPENED.clear()
simulate(needs_login=True)
err = io.StringIO()
with contextlib.redirect_stderr(err):
    commands_player.play_private(STREAM)
check("a private mpv that hits a sign-in error: asks, then starts again with the saved login",
      len(rec.asked) == 1 and FakeSession.state["logins_seen"] == [None, str(OPENED[0])], str(FakeSession.state))
rec = Recorder(choices=[1])
set_ui(rec)
simulate(needs_login=True)
err = io.StringIO()
try:
    with contextlib.redirect_stderr(err):
        commands_player.play_private(STREAM)
    check("No: the usual failure is printed and raised", False)
except commands_player.ForegroundStartFailed:
    check("No: the usual failure is printed and raised", "did not start playing" in err.getvalue())
simulate()
commands_player.play_private(LOCAL)
check("a private mpv for a local file: no login, no question", FakeSession.state["logins_seen"] == [None])

print("4. start_queue_with_login()")
root = _home / "Music"
root.mkdir(exist_ok=True)   # made above, with the local file
queue = PersistentQueue(root)
queue.replace_all([QueueEntry(video_id="AAAAAAAAAAA", title="A", target=LOCAL, source="local")])
commands_queue._refresh_targets = lambda entries, library: (entries, False)
commands_queue._end_private_mpv = lambda session: None
OPENED.clear()
rec = Recorder(choices=[0])
set_ui(rec)
simulate()
res = commands_queue.start_queue_with_login(root, explicit="keyring:tester", cookies_given=True)
check("a queue of local files: nothing opened, even with --cookies; no restart for it",
      res.playing and not OPENED and FakeSession.state["logins_seen"] == [None])
queue.replace_all([QueueEntry(video_id="AAAAAAAAAAA", title="A", target=LOCAL, source="local"),
                   QueueEntry(video_id="BBBBBBBBBBB", title="B", target=STREAM, source="remote")])
simulate(running=True, needs_login=False)
res = commands_queue.start_queue_with_login(root)
check("a running player: nothing opened, no restart", res.playing and not OPENED and FakeSession.state["started"] == 0)
simulate(needs_login=True)
res = commands_queue.start_queue_with_login(root)
check("a stream in the queue with a sign-in error: asked, then restarted with the saved login",
      res.playing and res.login_retry and len(rec.asked) == 1
      and FakeSession.state["logins_seen"] == [None, str(OPENED[0])], repr(res))
check("... and the opened copy is deleted afterwards", not opened_left())
simulate(needs_login=True)
rec = Recorder(choices=[1])
set_ui(rec)
res = commands_queue.start_queue_with_login(root, start=2, block=True)
check("--no-keep-alive and No: no restart, the failure is returned", not res.playing and not res.login_retry)

print("5. download --wait: tried without a login first")
calls: list = []


def fake_ytdlp(url, outdir, fmt, *, cookie_source=None, **kw):
    """Fail with the age check unless a login is given."""
    calls.append(cookie_source)
    if cookie_source and cookie_source != "none":      # "none" = no login, as in _cookie_copy
        return True, Path("/x.m4a"), "ok", {}
    return False, Path(), AGE, {}


download._run_ytdlp = fake_ytdlp


def wait_download(answers=(), interactive=True, cookie_source=None):
    """One _download_one call with typed answers; returns (ok, stdout, stderr)."""
    calls.clear()
    feed = iter(answers)
    real = builtins.input
    builtins.input = lambda prompt="": next(feed)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ok, *_ = download._download_one(STREAM, _home, "m4a", ask_cookies=interactive,
                                            cookie_source=cookie_source)
    finally:
        builtins.input = real
    return ok, out.getvalue(), err.getvalue()


def new_run():
    """Forget the answers and the opened login of the previous run."""
    login_errors._cookie_fallback_for_run = False
    login_errors._cookie_hint_shown = False
    login_errors._fallback_opened = None
    login_errors._fallback_open_failed = False
    OPENED.clear()


new_run()
ok, out, err = wait_download(answers=["2"])
check("the first try has no login; the question offers the SAVED login (not Firefox)",
      calls[0] is None and "saved login" in out and "tester" in out and "firefox" not in out.lower(), out)
check("[2] yes for the run: opened once, the track retried with it", ok and len(OPENED) == 1 and calls[1] == str(OPENED[0]))
ok, out, err = wait_download()
check("a second track with the same problem: no question, no second password", ok and len(OPENED) == 1 and "[1]" not in out)
new_run()
ok, out, err = wait_download(answers=["3"])
check("[3] no: nothing opened, no retry", not ok and not OPENED and calls == [None])
new_run()
ok, out, err = wait_download(interactive=False)
check("--yes / no terminal: not used; the hint names the saved login and --cookies",
      not ok and not OPENED and "saved login" in err and "--cookies keyring:tester" in err, err)
new_run()
ok, out, err = wait_download(cookie_source="none")
check("--cookies none: no question, no retry", not ok and "[1]" not in out and calls == ["none"])
new_run()
SAVED.pop("download")
ok, out, err = wait_download(answers=["1"])
check("no saved login: the Firefox question, exactly as before", ok and "FIREFOX" in out.upper() and calls == [None, "firefox"])
SAVED["download"] = "keyring:tester"
new_run()


def broken_open(text):
    """A saved login whose password is wrong three times."""
    raise download.YTMusicWrapperError("wrong password")


signin._open_login = broken_open
ok, out, err = wait_download(answers=["2"])
ok2, out2, err2 = wait_download()
check("a saved login that cannot be opened: said once, no retry, not asked again in the run",
      not ok and not ok2 and "could not be opened" in err and "could not be opened" not in err2, err + err2)
signin._open_login = fake_open

print("6. the background downloader")
seen: list = []


def fake_track(task, lib, staging, *, mode, answer=None):
    """What a download of `task` would do: record the login it got."""
    seen.append((answer, task.cookie_source))
    return task.url, True, "ok", None


background._download_track_safely = fake_track
background._new_staging_dir = lambda root: Path(tempfile.mkdtemp(dir=_home))
background.DownloaderSession._sync_attention = lambda self: None
background.DownloaderSession._report = lambda self, *a, **k: None
session = background.DownloaderSession()
task = TrackTask(video_id="AAAAAAAAAAA", url=STREAM, title="T", library_root=str(root))
question = Question("login", {"reason": "YouTube wants to confirm your age", "note": ""})
session._park(1, task, question)
session._park(1, task, question)
first, second = session.questions
opened_copy = fake_open("keyring:tester")
keyring_logins._hand_over_unlocked(opened_copy)
reply = session.answer_question(first.id, "login", False, "keyring:tester")
check("a locked keyring name is refused (the downloader cannot ask a password)",
      not reply["ok"] and "opened" in reply["error"], str(reply))
reply = session.answer_question(first.id, "nologin", False, opened_copy)
check("a login with another answer is refused", not reply["ok"], str(reply))
reply = session.answer_question(first.id, "login", True, "bad\x1bname")
check("a login with control codes is refused", not reply["ok"], str(reply))
reply = session.answer_question(first.id, "login", True, opened_copy)
check("a 'login' answer with the opened copy is accepted and saved for the same problem",
      reply["ok"] and reply["saved"] and first.login == opened_copy and opened_copy in session.unlocked)
with session.cond:
    session._apply_saved_answers_locked()
check("the saved answer fills in the second question with the same login", second.login == opened_copy and second.by_rule)
session._resolve_question(first)
check("the track retries with that login", seen[-1] == ("login", opened_copy), str(seen))
session.questions.remove(first)
session._release_unlocked()
check("the opened copy is kept while the saved answer may need it", Path(opened_copy).exists())
session._release_unlocked(everything=True)
check("... and deleted when the session ends", not Path(opened_copy).exists())
session2 = background.DownloaderSession()
session2._park(1, task, question)
reply = session2.answer_question(session2.questions[0].id, "login", False)
session2._resolve_question(session2.questions[0])
check("a 'login' answer with no login sent still means Firefox, as before",
      reply["ok"] and seen[-1] == ("login", None))

print("7. download --status: answering a login question")
sent: list = []
asked_ids: list = []


def fake_request(payload, *, start):
    """The downloader: one login question, answered once."""
    if payload["op"] == "status":
        waiting = [] if sent else [{"id": 7, "kind": "login", "title": "T", "answered": False,
                                    "detail": {"reason": "YouTube wants to confirm your age", "note": ""},
                                    "same_as": "login:x"}]
        return {"ok": True, "questions": waiting}
    sent.append(payload)
    return {"ok": True, "saved": False}


commands_download._dl_request = fake_request
commands_download._open_login = fake_open
commands_download._saved_login = fake_saved
OPENED.clear()
feed = iter(["1", "n"])
real_input = builtins.input
builtins.input = lambda prompt="": next(feed)
out = io.StringIO()
try:
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        commands_download._ask_waiting_questions()
finally:
    builtins.input = real_input
check("the choice names your saved login", "Retry with your saved login" in out.getvalue(), out.getvalue())
check("the answer carries the OPENED copy, never the keyring name",
      len(sent) == 1 and sent[0]["choice"] == "login" and sent[0]["login"] == str(OPENED[0]), str(sent))
check("the downloader owns it now: this command will not delete it at exit",
      Path(OPENED[0]) not in keyring_logins._UNLOCKED_COPIES)
Path(OPENED[0]).unlink()

print("8. errors are sorted, and an unrecognised one is never quiet")
from ytmusic_cli.hardening import _ToolMessage  # noqa: E402
from ytmusic_cli.storage import LibraryIndex  # noqa: E402
# Real wordings from yt-dlp and YouTube. If one stops sorting as listed,
# a table in login_errors.py was broken by an edit.
WORDINGS = [
    ("login", AGE),
    ("login", "ERROR: [youtube] abc: Sign in to confirm you\u2019re not a bot. Use --cookies-from-browser "
              "or --cookies for the authentication."),
    ("login", "ERROR: [youtube] abc: Join this channel to get access to members-only content like this video."),
    ("login", "ERROR: [youtube] abc: This video is available to this channel's members on level: Fan "
              "(or any higher level)."),
    ("login", "ERROR: [youtube] abc: This video is only available to Music Premium members"),
    ("login", "ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video"),
    ("login", "ERROR: unable to download video data: HTTP Error 403: Forbidden"),
    ("other", GONE),
    ("other", "ERROR: [youtube] abc: Video unavailable. The uploader has not made this video available "
              "in your country"),
    ("other", "ERROR: [youtube] abc: Video unavailable. This video is no longer available because the "
              "YouTube account associated with this video has been terminated."),
    ("other", "ERROR: [youtube] abc: This live event will begin in 3 hours."),
    ("other", "ERROR: [youtube] abc: Requested format is not available. Use --list-formats for a list"),
    ("other", "ERROR: Unable to download webpage: <urlopen error [Errno -3] Temporary failure in "
              "name resolution>"),
    ("other", "ERROR: unable to download video data: HTTP Error 429: Too Many Requests"),
    ("other", "ERROR: Postprocessing: audio conversion failed: Conversion failed!"),
    ("other", _ToolMessage("Cookie file not found: sign in to.txt (403)")),
    ("unknown", "ERROR: [youtube] abc: Something new happened on YouTube's side"),
    ("unknown", "KeyError: 'formats'"),
    ("unknown", "yt-dlp failed without saying why"),
    ("other", ""),
]
wrong = [(want, text[:60]) for want, text in WORDINGS if login_errors._classify_error(text)[0] != want]
check(f"all {len(WORDINGS)} wordings sort as login / other / unknown", not wrong, str(wrong))

rec = Recorder()
set_ui(rec)
login_errors._warned_unrecognised.clear()
os.environ["YTMUSIC_TRACE"] = "1"
err = io.StringIO()
with contextlib.redirect_stderr(err):
    first = login_errors._login_problem("ERROR: [youtube] abc: Something new happened on YouTube's side")
    login_errors._login_problem("ERROR: [youtube] xyz: Something new happened on YouTube's side")
    login_errors._login_problem("ERROR: [youtube] abc: A different new thing")
os.environ.pop("YTMUSIC_TRACE")
loud = [s for s in rec.said if "UNRECOGNISED ERROR" in s]
check("an unrecognised error still offers the login (returns a reason)", first == login_errors._UNRECOGNISED)
check("... with a loud warning naming the error and the fix",
      bool(loud) and "Something new happened" in loud[0] and "--upgrade yt-dlp" in loud[0], str(rec.said))
check("... once per wording: the same error for another video is not repeated; a new wording is",
      len(loud) == 2, str(len(loud)))
check("... the trace records the fact, never the error text",
      "_warn_unrecognised" in err.getvalue() and "Something new" not in err.getvalue(), err.getvalue())
rec.said.clear()
check("a recognised error gives no warning", login_errors._login_problem(AGE) is not None and not rec.said)

UNKNOWN = "ERROR: [youtube] abc: Yet another new wording"


def odd_ytdlp(url, outdir, fmt, *, cookie_source=None, **kw):
    """Fail with an unrecognised error unless a login is given."""
    calls.append(cookie_source)
    if cookie_source and cookie_source != "none":
        return True, Path("/x.m4a"), "ok", {}
    return False, Path(), UNKNOWN, {}


download._run_ytdlp = odd_ytdlp
new_run()
login_errors._warned_unrecognised.clear()
ok, out, _err = wait_download(["1"])
check("download --wait, unrecognised error: warned, asked, and Yes retries with the saved login",
      ok and calls[1] == str(OPENED[-1]) and "RECOGNISE" in out.upper()
      and any("UNRECOGNISED ERROR" in s for s in rec.said), out[-300:])
download._run_ytdlp = fake_ytdlp
new_run()
wait_download(["2"])
download._run_ytdlp = odd_ytdlp
ok, out, _err = wait_download(["3"])
check("'yes for the rest of this run' (given for an age check) does not cover an unrecognised error",
      not ok and "RECOGNISE" in out.upper() and calls == [None], str(calls))
download._run_ytdlp = lambda *a, **k: (False, Path(), "", {})
rec.said.clear()
ok, out, _err = wait_download(["3"])
check("a failure with no error text at all is reported loudly, not passed over",
      not ok and any("failed without saying why" in s for s in rec.said), str(rec.said))
download._run_ytdlp = fake_ytdlp

real_one = download._download_one
download._download_one = lambda *a, **k: (False, Path(), UNKNOWN, {})
lib = LibraryIndex(root)
task8 = TrackTask(video_id="CCCCCCCCCCC", url=STREAM, title="T", library_root=str(root))
_url, ok, msg, q = download._download_track(task8, lib, _home, mode="yes")
check("a track that failed with an unrecognised error is tagged in its failure message",
      not ok and msg.startswith(login_errors._UNRECOGNISED_TAG) and q is None, msg)
_url, ok, msg, q = download._download_track(task8, lib, _home, mode="park")
check("a background track with an unrecognised error parks a login question naming it",
      q is not None and q.kind == "login" and q.detail["reason"] == login_errors._UNRECOGNISED[0], repr(q))
download._download_one = lambda *a, **k: (False, Path(), _ToolMessage("refusing a file outside the staging folder"), {})
_url, ok, msg, q = download._download_track(task8, lib, _home, mode="park")
check("the tool's own message is not tagged and parks no question", not ok and q is None
      and not msg.startswith(login_errors._UNRECOGNISED_TAG), msg)
download._download_one = real_one

login_errors._warned_unrecognised.clear()
OPENED.clear()
rec = Recorder(choices=[0])
set_ui(rec)
simulate(needs_login=True, why=UNKNOWN)
out = commands_player.play_target(STREAM)
check("a stream with an unrecognised yt-dlp error: loud warning, then the login is offered",
      out.login_retry and len(rec.asked) == 1 and any("UNRECOGNISED ERROR" in s for s in rec.said),
      str(rec.said))
rec = Recorder(choices=[0])
set_ui(rec)
login_errors._warned_unrecognised.clear()
simulate(needs_login=True, why=UNKNOWN)
commands_player.play_target(STREAM, explicit="none")
check("--cookies none: still warned, never asked", not rec.asked
      and any("UNRECOGNISED ERROR" in s for s in rec.said), str(rec.said))
rec = Recorder(choices=[0])
set_ui(rec)
simulate(needs_login=True, why=_ToolMessage("probe could not run: timed out"))
commands_player.play_target(STREAM)
check("a probe that could not run: no warning, no question", not rec.asked and not rec.said, str(rec.said))
FakeSession.stderr_tail = lambda self: "[ffmpeg] https: HTTP error 403 Forbidden"
simulate(needs_login=True, why="")
out = commands_player.play_target(STREAM)
check("yt-dlp had no complaint but mpv got a 403: the login is offered", len(rec.asked) == 1)
rec = Recorder(choices=[0])
set_ui(rec)
FakeSession.stderr_tail = lambda self: "Failed to recognize file format."
simulate(needs_login=True, why="")
commands_player.play_target(STREAM)
check("yt-dlp had no complaint and mpv's own error is not a sign-in one: no warning, no question",
      not rec.asked and not rec.said, str(rec.said))
FakeSession.stderr_tail = lambda self: ""

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(FAILURES)
