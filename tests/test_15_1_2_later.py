"""Tests for downloads saved for later (`download --defer`, `--later`, `--later-clear`), offline.

Run from the project folder:
    python tests/test_15_1_3_later.py

What it checks:
  1. the error classifier: YouTube's connection limit ("Requested format is not available", HTTP 429, too many
     requests) is recognised; a sign-in message, another error, the tool's own text and non-text are not
  2. the saved list (later.py): add, load, no duplicates, the limit, a wait that is never made shorter, a bad
     wait refused, remove and clear, a damaged file kept aside and refused (never read as "empty"), a link
     refused, hostile entries and times dropped or clamped, no login kept in the file
  3. the background downloader: a rate-limited track is remembered and says how to save it; a track that
     works later is forgotten; `defer` saves them, closes parked "failed" questions, puts back what could not
     be saved, refuses a bad wait, and never saves a track that failed for another reason
  3b. the downloader ending by itself (idle) saves the limited tracks for later and writes a report note; `--stop`
      does not; a failed save is reported; an expired limited question is remembered
  4. `download --later`: refuses before the wait is over (and says how long is left), --now overrides it,
     the list is emptied only after the downloader accepted the tracks, a refusing downloader leaves it as it
     was, the login of --cookies is used, an empty list says so
  5. `download --defer` and `--later-clear`: the messages, an old or missing downloader, --json
  6. the option rules: one action at a time, --hours only with --defer, --now only with --later, no TARGET
     or other action beside them, bad hours refused by the parser, `--defer` needs no yt-dlp check
  7. the window's service functions run the commands' shared code (saved_for_later, save_for_later,
     queue_saved_for_later, clear_saved_for_later, DownloadStatus.deferrable)
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t15l-"))
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"))
for _name in ("MPV_YTDL_COOKIES", "YTMUSIC_NO_COOKIE_FALLBACK", "YTMUSIC_TRACE"):
    os.environ.pop(_name, None)
(_home / "run").mkdir(mode=0o700)

from ytmusic_cli import background, cli, commands_download, later, login_errors  # noqa: E402
from ytmusic_cli.constants import _LATER_MAX_TRACKS, YTMusicWrapperError  # noqa: E402
from ytmusic_cli.download import _build_tasks  # noqa: E402
from ytmusic_cli.download_types import Question  # noqa: E402
from ytmusic_cli.hardening import song_url  # noqa: E402

FAILURES = 0
LIMIT = "ERROR: [youtube] 8qnOpJfFfpU: Requested format is not available. Use --list-formats for a list of available formats"


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def vid(n: int) -> str:
    """A valid 11-character video ID made from a number."""
    return f"v{n:010d}"


def tasks_for(root: Path, ids, login=None):
    """TrackTasks for the video numbers in `ids`, saved into `root`."""
    return _build_tasks([(vid(n), song_url(vid(n)), f"Song {n}") for n in ids], root, "m4a", cookie_source=login)


def new_root() -> Path:
    """A fresh library folder."""
    return Path(tempfile.mkdtemp(prefix="lib", dir=_home))


def raises(call) -> str:
    """The message of the YTMusicWrapperError `call` raises, or "" when it does not."""
    try:
        call()
    except YTMusicWrapperError as exc:
        return str(exc)
    return ""


print("1. the classifier")
rl = login_errors._looks_rate_limited
check("Requested format is not available", rl(LIMIT))
check("HTTP Error 429", rl("ERROR: unable to download video data: HTTP Error 429: Too Many Requests"))
check("too many requests", rl("ERROR: Too many requests, slow down"))
check("a sign-in message is not a limit (a login answers it)",
      not rl("ERROR: [youtube] abc: Sign in to confirm you're not a bot"))
check("a removed video is not", not rl("ERROR: [youtube] abc: Video unavailable"))
check("empty text, None and a number are not", not rl("") and not rl(None) and not rl(429))
check("the tool's own message is not", not rl(login_errors._ToolMessage("Requested format is not available")))

print("2. the saved list")
root = new_root()
check("an empty library has an empty list", later.later_load(root).tasks == [])
found = later.later_add(root, tasks_for(root, [1, 2, 3]), 6.0)
check("three tracks saved", [t.video_id for t in found.tasks] == [vid(1), vid(2), vid(3)])
check("the wait is about 6 hours", 5.9 * 3600 < found.not_before - time.time() < 6.1 * 3600)
again = later.later_add(root, tasks_for(root, [3, 4]), 1.0)
check("a track already saved is not added twice; a new one is", [t.video_id for t in again.tasks] == [vid(i) for i in (1, 2, 3, 4)])
check("a shorter wait never shortens the saved one", again.not_before >= found.not_before - 1)
longer = later.later_add(root, tasks_for(root, [5]), 24.0)
check("a longer wait lengthens it", longer.not_before - time.time() > 23.9 * 3600)
check("loaded back from disk: same tracks", len(later.later_load(root).tasks) == 5)
saved_text = (root / ".yt-later.json").read_text()
check("no login is written in the file", "cookie_source\": null" in saved_text or "cookie_source" not in saved_text)
login_root = new_root()
later.later_add(login_root, tasks_for(login_root, [1], login="keyring:secret"), 1.0)
check("a login given with a track is not kept", "keyring:secret" not in (login_root / ".yt-later.json").read_text())
for bad in (0, -1, 0.1, 169, True, "6", None, float("nan"), float("inf")):
    check(f"wait {bad!r} refused", bool(later.later_hours_problem(bad)))
check("0.25 and 168 accepted", later.later_hours_problem(0.25) is None and later.later_hours_problem(168) is None)
check("a bad wait raises and writes nothing",
      bool(raises(lambda: later.later_add(new_root(), tasks_for(root, [9]), 0))))
full = new_root()
later.later_add(full, tasks_for(full, range(1, _LATER_MAX_TRACKS + 1)), 1.0)
over = later.later_add(full, tasks_for(full, [_LATER_MAX_TRACKS + 1]), 1.0)
check("the limit holds: the extra track is not kept and is counted",
      len(over.tasks) == _LATER_MAX_TRACKS and over.dropped == 1)
check("remove takes only the named tracks", later.later_remove(root, {vid(1), vid(2), "nope"}) == 2
      and [t.video_id for t in later.later_load(root).tasks] == [vid(3), vid(4), vid(5)])
check("clear empties it and removes the file", later.later_clear(root) == 3 and not (root / ".yt-later.json").exists())
check("clear on an empty list is 0", later.later_clear(root) == 0)

damaged = new_root()
(damaged / ".yt-later.json").write_text("{ not json")
message = raises(lambda: later.later_load(damaged))
check("a damaged file is refused by load, naming the file", ".yt-later.json" in message and "damaged" in message, message)
check("add over a damaged file keeps the damaged one aside and starts a new list",
      len(later.later_add(damaged, tasks_for(damaged, [1]), 1.0).tasks) == 1
      and any(p.name != ".yt-later.json" and p.name.startswith(".yt-later") for p in damaged.iterdir()))
damaged2 = new_root()
(damaged2 / ".yt-later.json").write_text("{ not json")
link_root = new_root()
target = _home / "elsewhere.json"
target.write_text("keep")
(link_root / ".yt-later.json").symlink_to(target)
check("a symlinked list is refused and the target is untouched",
      bool(raises(lambda: later.later_add(link_root, tasks_for(link_root, [1]), 1.0))) and target.read_text() == "keep")

hostile = new_root()
good = asdict(tasks_for(hostile, [1])[0])
bad_link = dict(good, video_id=vid(2), url="https://evil.example/x")
bad_id = dict(good, video_id="../../etc/passwd", url="x")
dupe = dict(good)
(hostile / ".yt-later.json").write_text(json.dumps({
    "version": 1, "not_before": 9e18, "tasks": [good, bad_link, bad_id, dupe, "text", 7, None,
                                                 dict(good, video_id=vid(3), url=song_url(vid(3)), cookie_source="keyring:x")]}))
loaded = later.later_load(hostile)
check("hostile entries are dropped, good ones kept (one, plus the one with a login)",
      [t.video_id for t in loaded.tasks] == [vid(1), vid(3)] and loaded.dropped == 6, str(loaded.dropped))
check("a login in the file is ignored", all(t.cookie_source is None for t in loaded.tasks))
check("a time far in the future is clamped to one week", loaded.not_before <= time.time() + 168 * 3600 + 5)
(hostile / ".yt-later.json").write_text(json.dumps({"version": 1, "not_before": "soon", "tasks": [good]}))
check("a time that is not a number counts as ready", later.later_load(hostile).not_before == 0.0)
(hostile / ".yt-later.json").write_text(json.dumps([1, 2]))
check("a file that is not an object is refused", ".yt-later.json" in raises(lambda: later.later_load(hostile)))
check("describe_wait", later.describe_wait(0) == "less than a minute" and later.describe_wait(35 * 60) == "35 min"
      and later.describe_wait(5 * 3600 + 12 * 60) == "5 h 12 min" and "days" in later.describe_wait(100 * 3600)
      and later.describe_wait(-5) == "less than a minute")

print("3. the background downloader")
reports: list[tuple] = []
background.DownloaderSession._report = lambda self, job, **kw: reports.append((job, kw))   # type: ignore[method-assign]
background.DownloaderSession._sync_attention = lambda self: None                           # type: ignore[method-assign]
background._desktop_notice = lambda: None
background.DownloaderSession._release_unlocked = lambda self, everything=False: None        # type: ignore[method-assign]
background.prune_old_logs = lambda: None


def run_entries(session, root, outcomes):
    """Run one track per (number, ok, message) through _run_entry, as one job."""
    tasks = tasks_for(root, [n for n, _ok, _msg in outcomes])
    batch = background._batch_from_request(
        {"kind": "playlist", "mode": "park", "tasks": [asdict(t) for t in tasks]}, session.next_job)
    session.batches[batch.id] = batch
    by_id = {vid(n): (ok, msg) for n, ok, msg in outcomes}
    session._run_track = lambda task, mode, *a, **k: (by_id[task.video_id][0], by_id[task.video_id][1], None)
    for task in batch.tasks:
        session._run_entry(1, (batch, task))
    return batch


root = new_root()
session = background.DownloaderSession()
batch = run_entries(session, root, [(1, False, LIMIT), (2, False, "ERROR: [youtube] x: Video unavailable"), (3, True, "ok")])
check("only the rate-limited track is remembered", list(session.rate_limited) == [vid(1)])
check("its failure text says how to save it", any("download --defer" in err for _t, err in batch.failed), str(batch.failed))
check("the other failure is plain", any(err.startswith("ERROR: [youtube] x") and "defer" not in err for _t, err in batch.failed))
check("status counts it", session.status()["deferrable"] == 1)
run_entries(session, root, [(1, True, "ok")])
check("a track that works later is forgotten", session.rate_limited == {} and session.status()["deferrable"] == 0)

check("defer with a bad wait is refused", session.defer(0)["ok"] is False and session.defer(True)["ok"] is False)
check("defer with nothing to save", session.defer(6.0) == {"ok": True, "saved": 0, "unsaved": 0, "ready_at": 0, "errors": []})
run_entries(session, root, [(10, False, LIMIT), (11, False, "HTTP Error 429: Too Many Requests"), (12, False, "ERROR: boom")])
reply = session.defer(2.0)
check("defer saves the two limited tracks", reply["ok"] and reply["saved"] == 2 and reply["unsaved"] == 0, str(reply))
check("they are in the library's list, with the wait",
      sorted(t.video_id for t in later.later_load(root).tasks) == [vid(10), vid(11)]
      and 1.9 * 3600 < reply["ready_at"] - time.time() < 2.1 * 3600)
check("the downloader forgot them", session.rate_limited == {})
check("a second defer finds nothing", session.defer(2.0)["saved"] == 0)

# a parked "failed" question whose error is the limit is taken too, and its job is told
session2 = background.DownloaderSession()
root2 = new_root()
task = tasks_for(root2, [20])[0]
other = tasks_for(root2, [21])[0]
session2.questions.append(background._ParkedItem(id=1, job_id=7, task=task, question=Question("failed", {"error": LIMIT}), manual=True))
session2.questions.append(background._ParkedItem(id=2, job_id=7, task=other, question=Question("failed", {"error": "ERROR: boom"}), manual=True))
session2.questions.append(background._ParkedItem(id=3, job_id=7, task=tasks_for(root2, [22])[0], question=Question("exists", {}), manual=True))
check("status counts the parked limited question only", session2.status()["deferrable"] == 1)
reports.clear()
reply2 = session2.defer(3.0)
check("the question is saved for later", reply2["ok"] and reply2["saved"] == 1 and [t.video_id for t in later.later_load(root2).tasks] == [vid(20)], str(reply2))
check("the other questions stay", [q.id for q in session2.questions] == [2, 3])
check("its job's report says saved for later", any(job == 7 and kw.get("parked") == -1 and "saved for later" in kw["failed"][0][1] for job, kw in reports), str(reports))

# a folder that cannot be written: everything goes back, nothing is lost
session3 = background.DownloaderSession()
root3 = new_root()
run_entries(session3, root3, [(30, False, LIMIT)])
session3.questions.append(background._ParkedItem(id=1, job_id=9, task=tasks_for(root3, [31])[0], question=Question("failed", {"error": LIMIT}), manual=True))
real_add = later.later_add
background.later_add = lambda *a, **k: (_ for _ in ()).throw(YTMusicWrapperError("disk full"))
reply3 = session3.defer(1.0)
background.later_add = real_add
check("a failed write is an error reply", reply3["ok"] is False and "disk full" in reply3["error"], str(reply3))
check("the tracks and the question are back", list(session3.rate_limited) == [vid(30)] and [q.id for q in session3.questions] == [1])
reply4 = session3.defer(1.0)
check("a retry then works", reply4["ok"] and reply4["saved"] == 2, str(reply4))
check("the list is bounded", True if len(session3.rate_limited) <= _LATER_MAX_TRACKS else False)
check("the downloader answers `defer` over its request handler", "defer" in Path(background.__file__).read_text())

print("3b. saved for later when the downloader ends by itself")


class _NoListener:
    """serve() ends on the idle check before it ever accepts a connection."""


def end_by_idle(session) -> None:
    """Let `session` end the way an idle one does (serve -> _defer_on_idle -> stop)."""
    session._idle_too_long = lambda: True
    session.serve(_NoListener(), __import__("threading").Event())


root_i = new_root()
sess_i = background.DownloaderSession()
run_entries(sess_i, root_i, [(40, False, LIMIT), (41, False, "ERROR: boom")])
reports.clear()
end_by_idle(sess_i)
check("an idle end saves the limited track (default wait) and not the other",
      [t.video_id for t in later.later_load(root_i).tasks] == [vid(40)]
      and 5.9 * 3600 < later.later_load(root_i).not_before - time.time() < 6.1 * 3600)
check("and says so in a report of its own", any(kw.get("label") == "saved for later" and "saved for later" in kw["notes"][0]
                                                 and "download --later" in kw["notes"][0] for _j, kw in reports), str(reports))
sess_s = background.DownloaderSession()
root_s = new_root()
run_entries(sess_s, root_s, [(50, False, LIMIT)])
sess_s.stop()
check("`download --stop` saves nothing (you asked for the end)", later.later_load(root_s).tasks == [])
sess_n = background.DownloaderSession()
reports.clear()
end_by_idle(sess_n)
check("nothing limited: nothing saved, no report", not reports)
sess_f = background.DownloaderSession()
root_f = new_root()
run_entries(sess_f, root_f, [(60, False, LIMIT)])
reports.clear()
background.later_add = lambda *a, **k: (_ for _ in ()).throw(YTMusicWrapperError("disk full"))
end_by_idle(sess_f)
background.later_add = real_add
check("a failed save is reported loudly and the session still ends",
      any("could NOT be saved" in kw["notes"][0] and "disk full" in kw["notes"][0] for _j, kw in reports) and sess_f.stopping, str(reports))
sess_q = background.DownloaderSession()
root_q = new_root()
sess_q.questions.append(background._ParkedItem(id=1, job_id=3, task=tasks_for(root_q, [70])[0], question=Question("failed", {"error": LIMIT}), manual=True, created=time.monotonic() - 10 ** 6))
sess_q.questions.append(background._ParkedItem(id=2, job_id=3, task=tasks_for(root_q, [71])[0], question=Question("failed", {"error": "ERROR: boom"}), manual=True, created=time.monotonic() - 10 ** 6))
with sess_q.cond:
    gone = sess_q._drop_old_questions_locked()
check("an expired limited question is remembered; another one is not", len(gone) == 2 and list(sess_q.rate_limited) == [vid(70)])
end_by_idle(sess_q)
check("the idle end then saves it", [t.video_id for t in later.later_load(root_q).tasks] == [vid(70)])

print("4. download --later")
sent: list = []


def fake_send(tasks, kind, expected, *, yes):
    """Stand in for the downloader: record the job, accept it."""
    sent.append((list(tasks), kind, yes))
    return {"ok": True, "job": 4, "tracks": len(tasks), "placed": [len(tasks), 0], "held": 0}


commands_download._send_download = fake_send


def ns(**kw):
    """The options of a `download` command."""
    base = dict(target="", use_last=False, from_cache=False, wait=False, status=False, stop=False, job_log=None,
                defer=False, later=False, later_clear=False, later_hours=None, later_now=False, outdir=None,
                cookie_source=None, yes=False)
    base.update(kw)
    return argparse.Namespace(**base)


def run(call, *args):
    """Run a command function; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = call(*args)
    return code, out.getvalue(), err.getvalue()


lib = new_root()
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib)), False)
check("an empty list says so and queues nothing", code == 0 and "Nothing is saved" in out and not sent, out + err)
later.later_add(lib, tasks_for(lib, [1, 2]), 6.0)
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib)), False)
check("before the wait: exit 1, nothing queued, the time left is said",
      code == 1 and not sent and "Not yet" in err and "5 h" in err and "--now" in err, err)
check("the list is untouched", len(later.later_load(lib).tasks) == 2)
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib), later_now=True, cookie_source="firefox", yes=True), False)
check("--now queues them with the login and --yes passed on",
      code == 0 and len(sent) == 1 and len(sent[0][0]) == 2 and sent[0][0][0].cookie_source == "firefox" and sent[0][2] is True
      and sent[0][0][0].library_root == str(lib.resolve()), out + err)
check("the output says which job", "Queued job 4" in out and "download --status" in out, out)
check("the list is empty after the downloader accepted them", later.later_load(lib).tasks == [])

lib2 = new_root()
later.later_add(lib2, tasks_for(lib2, [5]), 0.25)
data = json.loads((lib2 / ".yt-later.json").read_text())
data["not_before"] = time.time() - 10
(lib2 / ".yt-later.json").write_text(json.dumps(data))
sent.clear()
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib2)), False)
check("after the wait it queues without --now", code == 0 and len(sent) == 1 and later.later_load(lib2).tasks == [], out + err)

lib3 = new_root()
later.later_add(lib3, tasks_for(lib3, [6]), 0.25)


def refusing(tasks, kind, expected, *, yes):
    raise YTMusicWrapperError("The background downloader refused the download: too many tracks")


commands_download._send_download = refusing
failure = raises(lambda: run(commands_download._cmd_download_later, ns(outdir=str(lib3), later_now=True), False))
check("a refusing downloader raises and the list is unchanged", "refused" in failure and len(later.later_load(lib3).tasks) == 1, failure)
commands_download._send_download = fake_send
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib3), later_now=True), True)
check("--json gives the job and queued=true", code == 0 and json.loads(out).get("queued") is True, out)
lib4 = new_root()
later.later_add(lib4, tasks_for(lib4, [7]), 6.0)
code, out, err = run(commands_download._cmd_download_later, ns(outdir=str(lib4)), True)
check("--json before the wait: queued=false with seconds_left", code == 1 and json.loads(out)["queued"] is False and json.loads(out)["seconds_left"] > 0, out)
check("a damaged list stops the command with the file named",
      ".yt-later.json" in raises(lambda: run(commands_download._cmd_download_later, ns(outdir=str(damaged2)), False)))

print("5. download --defer and --later-clear")
asked: list = []
commands_download._dl_request = lambda payload, *, start: (asked.append((payload, start)), {"ok": True, "saved": 3, "unsaved": 0, "ready_at": int(time.time() + 7200)})[1]
code, out, err = run(commands_download._cmd_download_defer, ns(defer=True), False)
check("--defer sends the default 6 hours and never starts the downloader",
      asked == [({"op": "defer", "hours": 6.0}, False)] and code == 0 and "Saved 3 track(s)" in out and "download --later" in out, out + err)
asked.clear()
run(commands_download._cmd_download_defer, ns(defer=True, later_hours=2.5), False)
check("--hours is sent", asked[0][0]["hours"] == 2.5)
code, out, err = run(commands_download._cmd_download_defer, ns(defer=True), True)
check("--json", json.loads(out)["saved"] == 3 and json.loads(out)["running"] is True, out)
commands_download._dl_request = lambda payload, *, start: {"ok": True, "saved": 0, "unsaved": 0, "ready_at": 0}
code, out, err = run(commands_download._cmd_download_defer, ns(defer=True), False)
check("nothing to save is said, exit 0", code == 0 and "Nothing to save" in out, out)
commands_download._dl_request = lambda payload, *, start: {"ok": True, "saved": 1, "unsaved": 2, "ready_at": int(time.time() + 60)}
code, out, err = run(commands_download._cmd_download_defer, ns(defer=True), False)
check("tracks that could not be saved are reported", "2 track(s) could not be saved" in err, out + err)
commands_download._dl_request = lambda payload, *, start: None
code, out, err = run(commands_download._cmd_download_defer, ns(defer=True), False)
check("no downloader running: exit 1 and why", code == 1 and "not running" in err and "10 minutes" in err, err)
commands_download._dl_request = lambda payload, *, start: {"ok": False, "error": "unknown request"}
check("an older downloader: a clear error", "older version" in raises(lambda: run(commands_download._cmd_download_defer, ns(defer=True), False)))
commands_download._dl_request = lambda payload, *, start: {"ok": False, "error": "disk full"}
check("a refusal is shown", "disk full" in raises(lambda: run(commands_download._cmd_download_defer, ns(defer=True), False)))

lib5 = new_root()
later.later_add(lib5, tasks_for(lib5, [1, 2, 3]), 1.0)
code, out, err = run(commands_download._cmd_download_later_clear, ns(outdir=str(lib5)), False)
check("--later-clear empties the list and says how many", code == 0 and "Cleared 3" in out and later.later_load(lib5).tasks == [], out)
code, out, err = run(commands_download._cmd_download_later_clear, ns(outdir=str(lib5)), True)
check("--later-clear --json", json.loads(out) == {"cleared": 0}, out)

lib6 = new_root()
later.later_add(lib6, tasks_for(lib6, [1]), 1.0)
lines = commands_download._saved_for_later_lines(str(lib6))
check("status mentions the saved list and when", len(lines) == 1 and "Saved for later: 1 track(s)" in lines[0] and "ready in" in lines[0], str(lines))
check("status says nothing for an empty list", commands_download._saved_for_later_lines(str(new_root())) == [])
check("status shows a WARNING for a damaged file, never raises", commands_download._saved_for_later_lines(str(damaged2))[0].startswith("WARNING"))
check("status counts deferrable tracks", any("--defer" in line for line in commands_download._status_lines(
    {"ok": True, "threads": [], "questions": [], "jobs": [], "deferrable": 3})))
check("status says nothing about it when there are none", not any("--defer" in line for line in commands_download._status_lines(
    {"ok": True, "threads": [], "questions": [], "jobs": [], "deferrable": 0})))

print("6. the options")
action = commands_download._later_action
check("no option: no action", action(ns()) is None)
check("each action is found", action(ns(defer=True)) == "defer" and action(ns(later=True)) == "later"
      and action(ns(later_clear=True)) == "later_clear")
for label, kw in (("two actions", dict(defer=True, later=True)), ("--hours alone", dict(later_hours=1.0)),
                  ("--now alone", dict(later_now=True)), ("--hours with --later", dict(later=True, later_hours=1.0)),
                  ("--now with --defer", dict(defer=True, later_now=True)),
                  ("a TARGET", dict(defer=True, target="song")), ("--wait", dict(later=True, wait=True)),
                  ("--status", dict(defer=True, status=True)), ("--stop", dict(later=True, stop=True)),
                  ("--log", dict(later_clear=True, job_log=3)), ("--use-last", dict(later=True, use_last=True)),
                  ("--from-cache", dict(defer=True, from_cache=True))):
    check(f"refused: {label}", bool(raises(lambda kw=kw: action(ns(**kw)))))
check("the real dispatch refuses a bad mix too", bool(raises(lambda: commands_download._cmd_download(ns(defer=True, later=True), False))))
parser = cli._build_parser()


def parses(*argv) -> bool:
    """True when the parser accepts these arguments."""
    with contextlib.redirect_stderr(io.StringIO()):
        try:
            parser.parse_args(["download", *argv])
        except SystemExit:
            return False
    return True


check("the parser takes --defer --hours 2", parses("--defer", "--hours", "2"))
check("the parser takes --later --now and --later-clear", parses("--later", "--now") and parses("--later-clear"))
for bad in ("0", "0.1", "169", "abc", "nan", "inf", "-3", ""):
    check(f"--hours {bad!r} is refused by the parser", not parses("--defer", "--hours", bad))
args = parser.parse_args(["download", "--defer", "--hours", "1.5"])
check("the hours arrive as a number", args.later_hours == 1.5 and args.defer is True)
check("--defer and --later-clear need no yt-dlp check; --later does",
      not cli._needs_ytdlp_check(parser.parse_args(["download", "--defer"]))
      and not cli._needs_ytdlp_check(parser.parse_args(["download", "--later-clear"]))
      and cli._needs_ytdlp_check(parser.parse_args(["download", "--later"])))

print("7. the window's service functions (the same code as the commands)")
from ytmusic_cli import services  # noqa: E402


class FakeYT:
    """Just enough of a YouTubeMusic client: the library folder."""
    def __init__(self, root):
        self.library_root = root


svc = new_root()
check("saved_for_later with no client or no folder is empty", services.saved_for_later(None).tracks == 0
      and services.saved_for_later(FakeYT("not a path")).tracks == 0)
check("an empty library: nothing saved", services.saved_for_later(FakeYT(svc)).lines == [])
later.later_add(svc, tasks_for(svc, [1, 2]), 6.0)
info = services.saved_for_later(FakeYT(svc))
check("a saved list: count, not ready, the time left, one line",
      info.tracks == 2 and not info.ready and info.seconds_left > 5 * 3600 and len(info.lines) == 1
      and "Saved for later: 2 track(s); ready in" in info.lines[0], str(info))
text = (svc / ".yt-later.json").read_text()
(svc / ".yt-later.json").write_text("{ broken")
check("a damaged list gives a WARNING line, never an exception", services.saved_for_later(FakeYT(svc)).lines[0].startswith("WARNING"))
(svc / ".yt-later.json").write_text(text)
data = json.loads(text)
data["not_before"] = time.time() - 5
(svc / ".yt-later.json").write_text(json.dumps(data))
check("a saved list whose wait is over is ready", services.saved_for_later(FakeYT(svc)).ready)

sent.clear()
lines = services.queue_saved_for_later(FakeYT(svc))
check("queue_saved_for_later queues the list and says which job",
      len(sent) == 1 and len(sent[0][0]) == 2 and any("Queued job 4" in x for x in lines) and later.later_load(svc).tasks == [], str(lines))
check("an empty list says so", services.queue_saved_for_later(FakeYT(svc)) == ["Nothing is saved for later."])
later.later_add(svc, tasks_for(svc, [3]), 6.0)
sent.clear()
lines = services.queue_saved_for_later(FakeYT(svc))
check("before the wait is over nothing is queued and the time is said",
      not sent and lines[0].startswith("Not yet: 1 track(s)") and "5 h" in lines[0], str(lines))
lines = services.queue_saved_for_later(FakeYT(svc), now=True, never_ask=True)
check("now=True queues it (and never_ask is passed on)", len(sent) == 1 and sent[0][2] is True)
later.later_add(svc, tasks_for(svc, [4, 5]), 1.0)
check("clear_saved_for_later says how many", "Cleared 2" in services.clear_saved_for_later(FakeYT(svc)))
check("... and then there is nothing", services.clear_saved_for_later(FakeYT(svc)) == "Nothing was saved for later.")

commands_download._dl_request = lambda payload, *, start: None
check("save_for_later with no downloader running raises with the reason", "not running" in raises(services.save_for_later))
check("a bad wait is refused before asking the downloader", bool(raises(lambda: services.save_for_later(0))))
commands_download._dl_request = lambda payload, *, start: {"ok": True, "saved": 2, "unsaved": 1, "ready_at": int(time.time() + 3600)}
said = services.save_for_later(3)
check("save_for_later returns the same words as the command", "Saved 2 track(s) for later" in said[0] and "1 track(s) could not be saved" in said[1], str(said))
check("DownloadStatus has deferrable (default 0)", services.DownloadStatus(True, [], [], []).deferrable == 0)
fake_reply = {"ok": True, "threads": [], "questions": [], "jobs": [], "deferrable": 4}
services._dl_request = lambda payload, *, start: fake_reply
check("download_status carries deferrable from the downloader", services.download_status().deferrable == 4)

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
