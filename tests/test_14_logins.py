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
  9. with no saved login, "sign in now?" is asked only after a sign-in error
     (never at the start), and its three answers do what they say
 10. the numbered menu of `cookies login` (TerminalUI.pick) looks and works
     as before
 11. album lookups: the saved auth file is offered only after YouTube Music
     hides tracks from a signed-out lookup, and kept only if it finds more
 12. album lookups with your saved browser login (14.1.0): its cookies become
     ytmusicapi's sign-in in memory; unsafe cookies are dropped; the opened
     copy is deleted at once; nothing reaches the trace
 13. opened logins left by a crashed run are deleted at the next window start,
     and only those (keyring_logins._sweep_dead_owners)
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
    background, commands_album, commands_download, commands_player, commands_queue, download, keyring_logins,
    login_errors, signin,
)
from ytmusic_cli import cookie_files, ytdlp_run  # noqa: E402
from ytmusic_cli.download_types import Question, TrackTask  # noqa: E402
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

    def append_and_verify(self, target, insert_next=False):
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
    FakeSession.state["started_with"] = cookie_files._login_setting() or None   # what _mpv_cookie_entry reads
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


ytdlp_run._run_ytdlp = fake_ytdlp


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


def fake_track(task, lib, staging, *, mode, answer=None, answer_tags=None):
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
    # A proxy or firewall refusing the connection: a network problem, even with "403" in it (14.2.1).
    ("other", "ERROR: [youtube] abc: Unable to download API page: ('Unable to connect to proxy', "
              "OSError('Tunnel connection failed: 403 Forbidden'))"),
    ("other", "ERROR: Unable to download webpage: <urlopen error Tunnel connection failed: 403 Forbidden>"),
    ("other", "ERROR: [youtube] abc: Unable to download API page: ProxyError: HTTPSConnectionPool(host="
              "'www.youtube.com', port=443): Max retries exceeded"),
    ("other", "ERROR: [youtube] abc: curl: (56) CONNECT tunnel failed, response 403"),
    ("other", "ERROR: unable to download video data: HTTP Error 407: Proxy Authentication Required"),
    # 14.4.3: a connection or server error whose text has a sign-in WORD by chance is not a sign-in
    # request. Before, each of these was reported as unrecognised and offered a login.
    ("other", "ERROR: Unable to download webpage: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] "
              "certificate verify failed: unable to get local issuer certificate (_ssl.c:1000)>"),
    ("other", "ERROR: unable to download video data: HTTP Error 429: Too Many Requests. Read "
              "https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp"),
    ("other", "ERROR: unable to download video data: HTTP Error 503: Service Unavailable. Bot "
              "protection is active for this connection"),
    # ...but a sign-in PHRASE still makes a network-looking error unknown (loud, login offered).
    ("unknown", "ERROR: unable to download video data: HTTP Error 429: Too Many Requests. Log in to "
                "verify you are not a bot"),
    ("unknown", "ERROR: [youtube] abc: Video unavailable. Verify you are human"),
    ("unknown", "ERROR: [youtube] abc: Something new happened on YouTube's side"),
    ("unknown", "KeyError: 'formats'"),
    ("unknown", "yt-dlp failed without saying why"),
    ("other", ""),
]
wrong = [(want, text[:60]) for want, text in WORDINGS if login_errors._classify_error(text)[0] != want]
check(f"all {len(WORDINGS)} wordings sort as login / other / unknown", not wrong, str(wrong))

# Reworded sign-in messages (14.4.3): YouTube changes its wording now and then. A new wording
# that still asks for a sign-in must never pass as a plain "unavailable" video: it is either
# recognised (login) or reported loudly (unknown), and in both cases the login is offered.
REWORDED = [
    "ERROR: [youtube] abc: Video unavailable. Log in to verify your age",
    "ERROR: [youtube] abc: Video unavailable. This video requires you to be logged in",
    "ERROR: [youtube] abc: This video is not available to anonymous users. Log in to watch it.",
    "ERROR: [youtube] abc: Video unavailable. Please sign in to continue",
    "ERROR: [youtube] abc: Age-restricted video. Please log in.",
    "ERROR: [youtube] abc: Video unavailable. Confirm you are not a robot",
    "ERROR: [youtube] abc: Content not available. Verify you are human",
    "ERROR: [youtube] abc: This video is unavailable without cookies",
]
quiet = [text[22:70] for text in REWORDED if login_errors._classify_error(text)[0] == "other"]
check(f"all {len(REWORDED)} reworded sign-in messages are recognised or reported, never passed as 'unavailable'",
      not quiet, str(quiet))
rec = Recorder()
set_ui(rec)
login_errors._warned_unrecognised.clear()
problem = login_errors._login_problem(REWORDED[0])
check("... and such a message offers the login with the loud warning",
      problem == login_errors._UNRECOGNISED and any("UNRECOGNISED ERROR" in s for s in rec.said), str(rec.said))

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


ytdlp_run._run_ytdlp = odd_ytdlp
new_run()
login_errors._warned_unrecognised.clear()
ok, out, _err = wait_download(["1"])
check("download --wait, unrecognised error: warned, asked, and Yes retries with the saved login",
      ok and calls[1] == str(OPENED[-1]) and "RECOGNISE" in out.upper()
      and any("UNRECOGNISED ERROR" in s for s in rec.said), out[-300:])
ytdlp_run._run_ytdlp = fake_ytdlp
new_run()
wait_download(["2"])
ytdlp_run._run_ytdlp = odd_ytdlp
ok, out, _err = wait_download(["3"])
check("'yes for the rest of this run' (given for an age check) does not cover an unrecognised error",
      not ok and "RECOGNISE" in out.upper() and calls == [None], str(calls))
ytdlp_run._run_ytdlp = lambda *a, **k: (False, Path(), "", {})
rec.said.clear()
ok, out, _err = wait_download(["3"])
check("a failure with no error text at all is reported loudly, not passed over",
      not ok and any("failed without saying why" in s for s in rec.said), str(rec.said))
ytdlp_run._run_ytdlp = fake_ytdlp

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

print("9. no login saved: \"sign in now?\" only after a sign-in error (14.0.1)")

from ytmusic_cli.models import AlbumResolution  # noqa: E402


class MenuRecorder(Recorder):
    """A Recorder that can also show the numbered menus a sign-in needs."""
    def can_show_menus(self) -> bool:
        return self.can_ask


signed_in: list = []


def fake_signin_flow(for_command):
    """Stand in for the browser sign-in: 'opens' a login and returns it for the command."""
    signed_in.append(for_command)
    return fake_open("keyring:new")


signin._signin_flow = fake_signin_flow
SAVED.pop("mpv")
OPENED.clear()
rec = MenuRecorder(choices=[0])
set_ui(rec)
check("the start of a command asks nothing, even with no login at all",
      signin._resolve_login("mpv", None) is None and not rec.asked)
simulate(needs_login=True)
out = commands_player.play_target(STREAM, may_offer=True)
check("a sign-in error with no saved login: \"sign in now?\" is asked, naming the reason",
      len(rec.asked) == 1 and "confirm your age" in rec.asked[0] and "no login is saved" in rec.asked[0],
      str(rec.asked))
check("... 'Sign in now' signs in and restarts the player with that login",
      signed_in == [True] and out.playing and out.login_retry
      and FakeSession.state["logins_seen"] == [None, str(OPENED[0])], str(FakeSession.state))
check("... and the opened copy is deleted afterwards", not opened_left())
rec = MenuRecorder(choices=[1])
set_ui(rec)
simulate(needs_login=True)
out = commands_player.play_target(STREAM, may_offer=True)
check("'Not now': no sign-in, no restart", len(rec.asked) == 1 and not out.login_retry and signed_in == [True])
rec = MenuRecorder(choices=[2])
set_ui(rec)
simulate(needs_login=True)
commands_player.play_target(STREAM, may_offer=True)
check("'Do not ask again' is saved", cookie_files._load_cookie_config().get("ask_signin") is False)
rec = MenuRecorder(choices=[0])
set_ui(rec)
simulate(needs_login=True)
commands_player.play_target(STREAM, may_offer=True)
check("... and then it is not asked any more", not rec.asked)
cfg = cookie_files._load_cookie_config()
cfg.pop("ask_signin")
cookie_files._save_cookie_config(cfg)
simulate(needs_login=True)
commands_player.play_target(STREAM, may_offer=False)
check("may_offer False (--json, --yes, no full terminal): not asked", not rec.asked)
simulate(needs_login=True, why=GONE)
commands_player.play_target(STREAM, may_offer=True)
check("an error a login cannot fix: not asked", not rec.asked)
rec = MenuRecorder(choices=[0], can_ask=False)
set_ui(rec)
simulate(needs_login=True)
commands_player.play_target(STREAM, may_offer=True)
check("no one to answer: not asked", not rec.asked)


def cancelled_signin(for_command):
    """A sign-in that was cancelled (no answer in its menus)."""
    raise download.YTMusicWrapperError("No answer given; nothing was changed.")


signin._signin_flow = cancelled_signin
rec = MenuRecorder(choices=[0])
set_ui(rec)
simulate(needs_login=True)
out = commands_player.play_target(STREAM, may_offer=True)
check("a cancelled sign-in is reported, and nothing restarts",
      not out.login_retry and any("Not signed in" in s for s in rec.said), str(rec.said))
SAVED["mpv"] = "keyring:tester"

print("10. the numbered menu (TerminalUI.pick)")
term = TerminalUI()
for typed, default, want in ((["2"], None, 1), ([""], 2, 1), (["x", "9", "3"], None, 2)):
    feed = iter(typed)
    term.ask_line = lambda prompt, feed=feed: next(feed)        # type: ignore[method-assign]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        got = term.pick("Intro", ["a", "b", "c"], default=default, notes="Note")
    check(f"typed {typed} (Enter = {default}) -> option {want + 1}", got == want, f"{got}")
check("... shows the intro, '  [1] a' ... and the notes, as the old menus did",
      out.getvalue().splitlines()[:5] == ["Intro", "  [1] a", "  [2] b", "  [3] c", "Note"], out.getvalue())


def eof(prompt):
    raise EOFError


term.ask_line = eof                                          # type: ignore[method-assign]
try:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        term.pick("", ["a"])
    check("no answer (Ctrl-D) cancels the action", False)
except download.YTMusicWrapperError as exc:
    check("no answer (Ctrl-D) cancels the action", "nothing was changed" in str(exc))

print("11. album lookups: the auth file only after signed-out gaps (14.0.1)")
auth_file = _home / "browser.json"
auth_file.write_text("{}")
auth_file.chmod(0o600)


def album(found, hidden):
    """An album report with `found` of 10 tracks resolved and `hidden` rows unavailable signed out."""
    rep = AlbumResolution(title="A", track_count=10, unavailable_rows=hidden)
    rep.rows = [(f"V{i:010d}", f"https://x/{i}", f"T{i}", "Artist", "A") for i in range(found)]
    rep.slots = [r[0] for r in rep.rows] + [None] * (10 - found)
    return rep


class FakeYT:
    """A signed-out (or, with auth, signed-in) YouTube Music client with a scripted album."""
    made: list = []
    signed_in_found = 10

    def __init__(self, auth=None, use_tracker=None, library_root=None):
        self._authed, self._use_tracker, self.library_root = bool(auth), use_tracker, _home
        FakeYT.made.append(auth)

    def resolve_album_report(self, target):
        return album(FakeYT.signed_in_found, 0) if self._authed else album(1, 9)


commands_album.YouTubeMusic = FakeYT                         # type: ignore[misc]
SAVED_BEFORE = dict(SAVED)
SAVED.clear()                                                # this section: no saved login
rec = Recorder(choices=[0])
set_ui(rec)
yt, rep = commands_album._album_report(FakeYT(), "album")
check("no auth file saved: nothing asked, signed-out result kept", not rec.asked and len(rep.rows) == 1)
check("cookies auth FILE: a private file in your home is accepted",
      "browser.json" in cookie_files._store_auth_file(str(auth_file)))
FakeYT.made.clear()
yt, rep = commands_album._album_report(FakeYT(), "album")
check("signed-out gaps + an auth file: asked, naming how many tracks are hidden",
      len(rec.asked) == 1 and "hides 9 track(s)" in rec.asked[0], str(rec.asked))
check("... Yes: looked up again signed in, and that result (and client) is used",
      len(rep.rows) == 10 and yt._authed and os.path.realpath(FakeYT.made[-1]) == os.path.realpath(auth_file), str(FakeYT.made))
rec = Recorder(choices=[1])
set_ui(rec)
yt, rep = commands_album._album_report(FakeYT(), "album")
check("No: the signed-out result is kept, no signed-in client made", len(rep.rows) == 1 and not yt._authed)
rec = Recorder(choices=[0])
set_ui(rec)
FakeYT.signed_in_found = 1
yt, rep = commands_album._album_report(FakeYT(), "album")
check("signed in found no more tracks: the signed-out result is kept, and it says so",
      not yt._authed and any("keeping the signed-out result" in s for s in rec.said), str(rec.said))
FakeYT.signed_in_found = 10
rec = Recorder(choices=[0])
set_ui(rec)
authed = FakeYT(auth=str(auth_file))
authed.resolve_album_report = lambda target: album(1, 9)          # type: ignore[method-assign]
commands_album._album_report(authed, "album")
check("already signed in (--auth): nothing asked", not rec.asked)
rec = Recorder(choices=[0], can_ask=False)
set_ui(rec)
commands_album._album_report(FakeYT(), "album")
check("no one to answer: nothing asked", not rec.asked)
loose = _home / "loose.json"
loose.write_text("{}")
loose.chmod(0o644)
cookie_files._store_auth_file(str(loose))
check("an auth file others could read is made private (0600), as --auth does",
      loose.stat().st_mode & 0o777 == 0o600, oct(loose.stat().st_mode))
outside = Path(tempfile.mkdtemp(prefix="t14auth-", dir="/tmp")) / "browser.json"
outside.write_text("{}")
try:
    cookie_files._store_auth_file(str(outside))
    check("an auth file outside your home (e.g. /tmp) is refused", False)
except download.YTMusicWrapperError:
    check("an auth file outside your home (e.g. /tmp) is refused", True)
check("cookies auth none: forgotten", "signed out" in cookie_files._store_auth_file("none")
      and cookie_files._saved_auth_file() is None)

print("12. album lookups with your saved browser login, in memory (14.1.0)")
SAVED.update(SAVED_BEFORE)                                   # keyring:tester for downloads
GOOD = ("# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\t__Secure-3PAPISID\tabcDEF123/xyz-_\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tLOGIN_INFO\tAFmmF2sw:QUQ3\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tBAD\tvalue with space\n"
        ".youtube.com\tTRUE\t/\tTRUE\t0\tEVIL\tx;Extra=1\n"
        ".google.com\tTRUE\t/\tTRUE\t0\tSID\tgoogleonly\n")


def open_with(content):
    """A keyring login that 'asks its password' and opens to `content`."""
    def opener(text):
        path = keyring_logins._unlocked_dir() / f"use-yt{len(OPENED)}.txt"
        path.write_text(content)
        path.chmod(0o600)
        keyring_logins._track_unlocked(path)
        OPENED.append(path)
        return str(path)
    return opener


made: list = []


class HeaderYT(FakeYT):
    """FakeYT that also records the sign-in headers it was given."""
    def __init__(self, auth=None, use_tracker=None, library_root=None, auth_headers=None):
        super().__init__(auth=auth or (auth_headers and "headers"), use_tracker=use_tracker,
                         library_root=library_root)
        made.append(auth_headers)


commands_album.YouTubeMusic = HeaderYT                       # type: ignore[misc]
signin._open_login = open_with(GOOD)
OPENED.clear()
rec = Recorder(choices=[0])
set_ui(rec)
yt, rep = commands_album._album_report(FakeYT(), "album")
check("hidden tracks + a saved login: asked, naming your saved login (and that it asks its password)",
      len(rec.asked) == 1 and "saved login 'tester'" in rec.asked[0] and "password" in rec.asked[0],
      str(rec.asked))
headers = made[-1] if made else {}
check("... Yes: the saved login is opened once and used as ytmusicapi's sign-in",
      len(OPENED) == 1 and len(rep.rows) == 10 and yt._authed and isinstance(headers, dict), repr(made))
check("... the headers carry the YouTube cookies and a SAPISIDHASH signature",
      "__Secure-3PAPISID=abcDEF123/xyz-_" in headers.get("cookie", "")
      and "LOGIN_INFO=AFmmF2sw:QUQ3" in headers.get("cookie", "")
      and headers.get("authorization", "").startswith("SAPISIDHASH ")
      and headers.get("origin") == "https://music.youtube.com", repr(headers)[:300])
check("... unsafe cookies (a space, a ';') and other sites' cookies are left out",
      "BAD" not in headers.get("cookie", "") and "EVIL" not in headers.get("cookie", "")
      and "googleonly" not in headers.get("cookie", ""))
check("... no header holds a line break (no header can be added through a cookie)",
      not any("\n" in v or "\r" in v for v in headers.values()))
check("... the opened copy is deleted as soon as it was read (nothing written elsewhere)",
      not opened_left())
set_ui(Recorder(choices=[0]))
os.environ["YTMUSIC_TRACE"] = "1"
err = io.StringIO()
with contextlib.redirect_stderr(err):
    commands_album._album_report(FakeYT(), "album")
os.environ.pop("YTMUSIC_TRACE")
check("... the trace never shows a cookie value", "abcDEF123" not in err.getvalue()
      and "login headers made" in err.getvalue(), err.getvalue()[-300:])
signin._open_login = open_with(".youtube.com\tTRUE\t/\tTRUE\t0\tVISITOR_INFO1_LIVE\tx\n")
rec = Recorder(choices=[0])
set_ui(rec)
yt, rep = commands_album._album_report(FakeYT(), "album")
check("a login without the sign-in cookie (expired): a clear message, signed-out result kept",
      not yt._authed and any("SAPISID" in text and "cookies login" in text for text in rec.said), str(rec.said))
check("... and its opened copy is deleted too", not opened_left())
SAVED["download"] = "firefox"
SAVED["mpv"] = "firefox"
rec = Recorder(choices=[0])
set_ui(rec)
commands_album._album_report(FakeYT(), "album")
check("a browser name as default is not used for lookups (no browser cookie store is read)",
      not rec.asked)
SAVED.update(SAVED_BEFORE)
signin._open_login = fake_open
try:
    import ytmusicapi
except ImportError:
    ytmusicapi = None
if ytmusicapi is None or not getattr(ytmusicapi, "__version__", None):
    print("  SKIP  the real ytmusicapi is not installed here; its acceptance of the headers is "
          "checked where it is")
else:
    # X-Goog-Visitor-Id is given so ytmusicapi does not fetch one from YouTube Music
    # while the client is made: this check stays offline (14.2.1; it used to need the internet).
    probe = ytmusicapi.YTMusic(__import__("json").dumps({
        "cookie": "__Secure-3PAPISID=abc; SAPISID=abc", "authorization": "SAPISIDHASH 1_x",
        "x-goog-authuser": "0", "origin": "https://music.youtube.com",
        "user-agent": "x", "content-type": "application/json", "accept": "*/*",
        "X-Goog-Visitor-Id": "offline-test"}))
    kind = getattr(getattr(probe, "auth_type", None), "name", "")
    try:
        renewed = str(dict(probe.headers).get("authorization", ""))   # recomputed for a browser sign-in
    except Exception as exc:  # noqa: BLE001 - an older ytmusicapi without .headers: shown below
        renewed = f"(no headers: {type(exc).__name__})"
    check(f"ytmusicapi {ytmusicapi.__version__} accepts in-memory sign-in headers as a browser sign-in",
          kind == "BROWSER" or (renewed.startswith("SAPISIDHASH ") and renewed != "SAPISIDHASH 1_x"),
          f"auth_type {kind or 'unknown'}, authorization {renewed[:24]!r}")

print("13. opened logins of a crashed run are deleted at the next window start (14.1.0)")
import subprocess as _subprocess  # noqa: E402
folder = keyring_logins._unlocked_dir()
copy = keyring_logins._write_unlocked(b"# Netscape HTTP Cookie File\n")
mine = folder / f".owner-{os.getpid()}.list"
check("an opened login is listed (by name only) in this process's .owner-<pid>.list",
      mine.exists() and [w for w in mine.read_text().split() if not w.startswith("start=")] == [copy.name]
      and mine.stat().st_mode & 0o777 == 0o600)   # a start= line (when this process started) is not a login
keyring_logins._delete_unlocked_copies()
check("... and the list goes when its logins are deleted", not copy.exists() and not mine.exists())
gone = _subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"],
                       capture_output=True, text=True).stdout.strip()   # a process that has ended
left = folder / "use-00112233445566aa.txt"
left.write_text("x")
victim = _home / "victim.txt"
victim.write_text("keep me")
(folder / "use-ffffffffffffffff.txt").symlink_to(victim)
(folder / f".owner-{gone}.list").write_text("use-00112233445566aa.txt\n../victim.txt\n"
                                           "use-ffffffffffffffff.txt\nonce.txt\n")
(folder / "once.txt").write_text("a use-once login")
alive = folder / "use-0000000000000001.txt"
alive.write_text("x")
(folder / f".owner-{os.getppid()}.list").write_text("use-0000000000000001.txt\n")
removed = keyring_logins._sweep_dead_owners()
check("a crashed process's opened login is deleted, and its list", removed == 1 and not left.exists()
      and not (folder / f".owner-{gone}.list").exists(), str(removed))
check("... but nothing outside the folder, no symlink target, no 'use once' login",
      victim.read_text() == "keep me" and (folder / "once.txt").exists())
check("... and nothing of a process that is still running", alive.exists())

print("14. a connection error that has a sign-in word is told why (14.4.3)")
import contextlib
import io
from ytmusic_cli.login_errors import _classify_error as classify_error, _residual_note
from ytmusic_cli.playback import _playback_failed_hint

RESIDUAL = (
    ("ERROR: Unable to download webpage: certificate verify failed: unable to get local issuer", "verify"),
    ("ERROR: unable to download video data: HTTP Error 429: Too Many Requests. Read "
     "https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp", "cookies"),
    ("ERROR: unable to download video data: HTTP Error 503: Service Unavailable. Bot protection is active", "bot"),
)
for text_, word in RESIDUAL:
    note = _residual_note(text_)
    check(f"a connection or server error with '{word}' is 'other' and its note names the word",
          classify_error(text_)[0] == "other" and f"'{word}'" in note and "no login was offered" in note, note)
check("a connection error with a sign-in PHRASE: no residual note (it is unknown and loud)",
      _residual_note("ERROR: unable to download video data: HTTP Error 429: Too Many Requests. Log in to "
                     "verify you are not a bot") == "")
check("a video error with a sign-in word: no residual note (unknown and loud)",
      _residual_note("ERROR: [youtube] abc: Video unavailable. Verify you are human") == "")
check("a plain 'other' error with no sign-in word: no note", _residual_note("ERROR: [youtube] abc: Video unavailable") == "")
check("an empty error: no note", _residual_note("") == "")
shown = io.StringIO()
with contextlib.redirect_stderr(shown):
    _playback_failed_hint("ytmusic", "", "", RESIDUAL[1][0])
check("the playback hint prints the note and not the sign-in advice for it (429 that links cookies)",
      "connection or server problem" in shown.getvalue() and "signed-in YouTube session" not in shown.getvalue(),
      shown.getvalue()[:200])

print("15. the sign-in advice matches whole words only (14.4.3)")
def advice_shown(probe_text):
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        _playback_failed_hint("ytmusic", "", "", probe_text)
    return "signed-in YouTube session" in buf.getvalue()

for text_ in ("ERROR: [youtube] abc: Sign in to confirm your age",
              "ERROR: [youtube] abc: This video is age-restricted",
              "ERROR: [youtube] abc: Please log in to continue",
              "ERROR: [youtube] abc: use --cookies-from-browser"):
    check(f"advice shown: {text_[-40:]}", advice_shown(text_))
for text_ in ("ERROR: unable to parse message from server",
              "ERROR: no storage available",
              "ERROR: page not found",
              "ERROR: [youtube] abc: Video unavailable"):
    check(f"advice NOT shown (word only inside another word): {text_[-40:]}", not advice_shown(text_))

print("16. a format error names its likely cause (YouTube limiting the connection)")
_fmt = "ERROR: [youtube] abc: Requested format is not available. Use --list-formats for a list of available formats"
_kind, _reason, _ = classify_error(_fmt)
check("'Requested format is not available' stays 'other' and names the connection limit",
      _kind == "other" and "limiting this connection" in _reason, _reason)
from ytmusic_cli.commands_download import _describe_question  # noqa: E402
_line = _describe_question({"kind": "failed", "title": "Song", "detail": {"error": _fmt}})
check("the status line for a failed saved answer names the likely cause too",
      "Requested format is not available" in _line and "Likely cause:" in _line and "limiting" in _line, _line)
_line = _describe_question({"kind": "failed", "title": "Song", "detail": {}})
check("... and still works when no error text was kept", "unknown error" in _line and "Likely cause:" in _line, _line)
_shown = io.StringIO()
with contextlib.redirect_stderr(_shown):
    _playback_failed_hint("ytmusic", "", "", _fmt)
check("the playback hint puts the connection limit before 'update yt-dlp'",
      0 <= _shown.getvalue().find("limiting this connection") < _shown.getvalue().find("update yt-dlp"),
      _shown.getvalue()[:300])

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
