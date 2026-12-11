"""tests/test_gdrive_retry.py: the "retry or skip?" question for failed uploads (gdrive_queue.py, background.py,
commands_download.py, commands_gdrive.py, services.py), no network.

Staging doc "Google Drive Integration", the question deferred from M2 and M4. Covers:
  1. which failures are asked about: a Drive error, a full Drive (the files left untried too), signed out, a
     folder that could not be used: yes; a file the guards refused, a stop: never; no question callback: none;
  2. the question: one per job, its row in `download --status`, the answers it takes;
  3. skip, retry (same job number, the files sent again, a second failure asks again), a retry refused while
     stopping, the cap on waiting questions;
  4. convert-then-upload: a retry sends the copy the first try converted, and converts again only if that copy
     changed; --replace still moves the ORIGINAL to the Trash after the retry;
  5. expiry after 6 hours: the files are reported as not uploaded;
  6. the downloader session: report totals across ask / retry / skip, the banner, idle exit, thread 2 not
     paused, stop drops the question, an answer cannot be saved for all, status and answers from many
     threads at once (lock order), and the real answer path through the socket;
  7. what you see: the sentence, the choices, the status line, the window's list, `gdrive upload --wait`.

SAFE ON YOUR OWN MACHINE: a throw-away HOME; no network; no real keyring; ffprobe and ffmpeg are stand-ins.
Run: python3 tests/test_gdrive_retry.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import importlib
import io
import json
import os
import random
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

_TMP = Path(tempfile.mkdtemp(prefix="t-gretry-"))
for sub in ("run", "cfg", "lib"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("XDG_DATA_HOME", None)
os.environ.pop("YTMUSIC_TRACE", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))
from gdrive_fakes import FakeDrive, next_call, status_is  # noqa: E402

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt "

constants = importlib.import_module("ytmusic_cli.constants")
gdrive_auth = importlib.import_module("ytmusic_cli.gdrive_auth")
client_mod = importlib.import_module("ytmusic_cli.gdrive_client")
queue_mod = importlib.import_module("ytmusic_cli.gdrive_queue")
files_mod = importlib.import_module("ytmusic_cli.gdrive_files")
background = importlib.import_module("ytmusic_cli.background")
downloader_client = importlib.import_module("ytmusic_cli.downloader_client")
commands_download = importlib.import_module("ytmusic_cli.commands_download")
commands_gdrive = importlib.import_module("ytmusic_cli.commands_gdrive")
services = importlib.import_module("ytmusic_cli.services")
convert = importlib.import_module("ytmusic_cli.convert")
trash_mod = importlib.import_module("ytmusic_cli.local_trash")
trash_mod._on_mac = lambda: False   # the checks read the freedesktop Trash (test_gdrive_replace 1r-1u: the Mac)
Err = constants.YTMusicWrapperError
LIB = _TMP / "lib"
TRASH = _TMP / ".local" / "share" / "Trash"
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def wait_for(cond, seconds=8.0):
    """Poll until `cond()` is true or the time is up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def wav(folder, name, size=1500, seed=1):
    """A WAV-looking file with random bytes (ffprobe is a stand-in)."""
    rnd = random.Random(seed)
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(WAV + bytes(rnd.getrandbits(8) for _ in range(size)))
    path.chmod(0o600)
    return path


def token_source(force=False):
    """A fixed access token (no keyring)."""
    return "ya29.CANARYtokenForTests0123456789"


def quiet_client(stop_event):
    """A DriveClient that never sleeps between retries."""
    return client_mod.DriveClient(stop_event, token=token_source, sleep=lambda s: None, jitter=lambda: 0.0)


def signed_out(stop_event):
    """A DriveClient whose sign-in is gone."""
    def no_token(force=False):
        raise Err("You are not signed in to Google Drive. Sign in with:  x gdrive login")
    return client_mod.DriveClient(stop_event, token=no_token, sleep=lambda s: None)


convert._probe = lambda path: convert._Probe("wav", 60.0, 0, "pcm_s16le", 44100, 2, None, False)
drive = FakeDrive()
gdrive_auth._session = lambda: drive
queue_mod.DriveClient = quiet_client          # what the session's own queue uses (no keyring in a test)


HELD_WHILE_CALLING: list[bool] = []    # one entry per call into the "session": was the queue's own lock held?


class Recorder:
    """The session side of an UploadQueue: question numbers, reports, settled questions, banner changes.

    Every call also records whether the calling thread held the queue's lock at that moment. The real session's
    callbacks take the session lock, and the session takes the queue's lock inside its own (status()), so a
    call made with the queue's lock held is a deadlock waiting to happen, however rarely the timing hits it.
    """

    def __init__(self):
        self.next_id, self.reports, self.settled, self.changes, self.queue = 1000, [], [], 0, None

    def _held(self):
        if self.queue is not None:
            HELD_WHILE_CALLING.append(self.queue._cond._is_owned())

    def new_id(self):
        self._held()
        self.next_id += 1
        return self.next_id

    def on_settled(self, job_id, left, failed, answered):
        self._held()
        self.settled.append((job_id, left, list(failed), answered))

    def on_change(self):
        self._held()
        self.changes += 1


job_counter = [0]


def make_queue(rec, factory=quiet_client, ask=True):
    """An UploadQueue wired to `rec` (ask=False: no question callback, the behaviour before this feature)."""
    queue = queue_mod.UploadQueue(report=rec.reports.append, on_change=lambda: None, client_factory=factory,
                                  new_question_id=rec.new_id if ask else None, settled=rec.on_settled,
                                  questions_changed=rec.on_change)
    rec.queue = queue
    return queue


def make_job(paths, folder=None, source=False, **fields):
    """An UploadJob from real files through the real guards."""
    found = files_mod.collect_files([str(p) for p in paths], recursive=False, library_root=LIB,
                                    allow_outside=False, source=source)
    job_counter[0] += 1
    return queue_mod.UploadJob(job_counter[0], found.files, folder, LIB, False, **fields)


def run(queue, job, rec, reports=1):
    """Submit `job` and wait until `reports` reports have arrived and the queue is idle."""
    queue.submit(job)
    return wait_for(lambda: len(rec.reports) >= reports and not queue.busy)


def uploaded(name):
    """How many live (not trashed) copies called `name` are in the fake Drive."""
    return sum(1 for f in drive.files.values() if f["name"] == name and not f["trashed"]
               and f["mimeType"] != "application/vnd.google-apps.folder")


def start_fails(n=1, code=400, reason="badRequest"):
    """Make the next `n` upload starts fail with HTTP `code`."""
    drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(code, reason)) for _ in range(n)]


# ---------------------------------------------------------------- 1. which failures are asked about
rec = Recorder()
q = make_queue(rec)
files1 = [wav(LIB / "a", f"a{i}.wav", seed=10 + i) for i in range(3)]
start_fails(1)
job1 = make_job(files1)
run(q, job1, rec)
rows = q.question_rows()
check("1a a Drive error on one file of three: the other two upload, ONE question holds the failed one",
      job1.ok == 2 and len(rows) == 1 and rows[0]["detail"]["count"] == 1 and rows[0]["detail"]["files"] == ["a0.wav"],
      str((job1.ok, rows)))
check("1b the report counts it as waiting, not failed (failed_now is empty, held has it)",
      job1.failed_now() == [] and [r.original.name for r in job1.held] == ["a0.wav"] and job1.failed != [])
check("1c the banner is told a question appeared", rec.changes == 1, str(rec.changes))

rec2 = Recorder()
q2 = make_queue(rec2)
start_fails(1, 403, "storageQuotaExceeded")
job2 = make_job([wav(LIB / "b", f"b{i}.wav", seed=20 + i) for i in range(3)])
run(q2, job2, rec2)
rows2 = q2.question_rows()
check("1d a full Drive ends the job: the failed file AND the two never tried are in one question (3 files)",
      len(rows2) == 1 and rows2[0]["detail"]["count"] == 3 and "full" in rows2[0]["detail"]["error"].lower(), str(rows2))

rec3 = Recorder()
q3 = make_queue(rec3, factory=signed_out)
job3 = make_job([wav(LIB / "c", f"c{i}.wav", seed=30 + i) for i in range(2)])
run(q3, job3, rec3)
check("1e signed out: both files wait in one question (sign in again, then retry)",
      [r["detail"]["count"] for r in q3.question_rows()] == [2])

rec4 = Recorder()
q4 = make_queue(rec4)
job4 = make_job([wav(LIB / "d", "d.wav", seed=40)], folder="a/b")
run(q4, job4, rec4)
check("1f a Drive folder that could not be used: the file waits in a question",
      [r["detail"]["count"] for r in q4.question_rows()] == [1] and "folder" in q4.question_rows()[0]["detail"]["error"])

rec5 = Recorder()
q5 = make_queue(rec5)
good5, changed5 = wav(LIB / "e", "ok.wav", seed=50), wav(LIB / "e", "changed.wav", seed=51)
job5 = make_job([good5, changed5])
os.utime(changed5, ns=(5, 5))                    # changes after the check: the guards refuse it
run(q5, job5, rec5)
check("1g a file the guards refused is NOT asked about (trying again gives the same answer); it is reported failed",
      q5.question_rows() == [] and [f[0] for f in job5.failed_now()] == ["changed.wav"] and rec5.changes == 0)

rec6 = Recorder()
q6 = make_queue(rec6, ask=False)
start_fails(1)
job6 = make_job([wav(LIB / "f", "f.wav", seed=60)])
run(q6, job6, rec6)
check("1h with no question callback nothing is asked and the failure is reported as before",
      q6.question_rows() == [] and job6.held == [] and len(job6.failed_now()) == 1)

rec7 = Recorder()
q7 = make_queue(rec7)
gate, entered = threading.Event(), threading.Event()
drive.on_put = lambda session, data: (entered.set(), gate.wait(5))
job7 = make_job([wav(LIB / "g", f"g{i}.wav", seed=70 + i) for i in range(2)])
q7.submit(job7)
entered.wait(5)
q7.stop()
gate.set()
wait_for(lambda: len(rec7.reports) == 1)
drive.on_put = None
check("1i a stop is never asked about: the files are reported as stopped, no question",
      q7.question_rows() == [] and job7.held == [] and job7.retryable == [] and job7.stopped and rec7.changes == 0,
      str(job7.failed))

# ---------------------------------------------------------------- 2. the question
row = rows[0]
check("2a the row has the same shape as a download question (kind 'upload', choices retry/skip, never saved)",
      row["kind"] == "upload" and row["choices"] == ["retry", "skip"] and row["same_as"] is None
      and row["answered"] is False and row["covered"] is False and row["manual"] is False and row["id"] == 1001, str(row))
check("2b the detail names the job, the count, the files and the error", row["detail"]["job"] == job1.id
      and "HTTP 400" in row["detail"]["error"], str(row["detail"]))
check("2c a number that is not an upload question gives None (the session then says 'no such question')",
      q.answer(99999, "skip") is None)
check("2d a choice that is not retry or skip is refused and the question stays",
      q.answer(row["id"], "drop") == {"ok": False, "error": "that is not one of the choices"} and len(q.question_rows()) == 1)
many = Recorder()
qmany = make_queue(many)
qmany_jobs = []
for i in range(7):
    start_fails(1)
    jm = make_job([wav(LIB / "m", f"m{i}.wav", seed=200 + i)])
    qmany_jobs.append(jm)
    run(qmany, jm, many, reports=i + 1)
names_shown = [wav(LIB / "n", f"n{i}.wav", seed=300 + i) for i in range(8)]
start_fails(1, 403, "storageQuotaExceeded")
jn = make_job(names_shown)
run(qmany, jn, many, reports=8)
rown = [r for r in qmany.question_rows() if r["detail"]["job"] == jn.id][0]
check("2e one question per JOB, however many files (eight files, one question, five names shown, count 8)",
      len(qmany.question_rows()) == 8 and rown["detail"]["count"] == 8 and len(rown["detail"]["files"]) == 5)

# ---------------------------------------------------------------- 3. skip, retry, cap
reply = q.answer(row["id"], "skip")
check("3a skip: the reply is ok and not saved; the question is gone", reply == {"ok": True, "saved": False}
      and q.question_rows() == [])
check("3b skip: the report loses the waiting file and gains it as failed, counted as answered",
      rec.settled == [(job1.id, 1, [("a0.wav", rec.settled[0][2][0][1])], True)]
      and "you skipped it" in rec.settled[0][2][0][1] and "HTTP 400" in rec.settled[0][2][0][1], str(rec.settled))
check("3c skip: nothing more is uploaded", uploaded("a0.wav") == 0 and not q.busy)

retry_id = q2.question_rows()[0]["id"]
reports_before = len(rec2.reports)
check("3d retry: the reply is ok", q2.answer(retry_id, "retry") == {"ok": True, "saved": False})
check("3e retry: the files are sent again as the SAME job number, marked as a retry",
      wait_for(lambda: len(rec2.reports) == reports_before + 1 and not q2.busy)
      and rec2.reports[-1].id == job2.id and rec2.reports[-1].is_retry and rec2.reports[-1].ok == 3)
check("3f retry: all three are now in Drive, and the report was told the three no longer wait",
      all(uploaded(f"b{i}.wav") == 1 for i in range(3)) and rec2.settled == [(job2.id, 3, [], True)], str(rec2.settled))
check("3g retry: no new question when everything went", q2.question_rows() == [])

start_fails(1)
row3 = q3.question_rows()[0]
q3._client_factory = quiet_client               # signed in again (a new thread would make a new client)
q3.stop_event.set()
check("3h retry is refused while the downloader stops (the question stays to be dropped with it)",
      q3.answer(row3["id"], "retry")["ok"] is False and len(q3.question_rows()) == 1)

rec8 = Recorder()
q8 = make_queue(rec8)
start_fails(1)
job8 = make_job([wav(LIB / "h", "h.wav", seed=80)])
run(q8, job8, rec8)
start_fails(1)                                  # the retry fails too
q8.answer(q8.question_rows()[0]["id"], "retry")
check("3i a retry that fails again asks again (a new question for the same job)",
      wait_for(lambda: len(rec8.reports) == 2 and len(q8.question_rows()) == 1)
      and q8.question_rows()[0]["detail"]["job"] == job8.id and rec8.reports[-1].held != [])
q8.answer(q8.question_rows()[0]["id"], "retry")
check("3j ... and the third try works", wait_for(lambda: len(rec8.reports) == 3 and not q8.busy) and uploaded("h.wav") == 1)

saved_cap = queue_mod._MAX_QUESTIONS
queue_mod._MAX_QUESTIONS = 1
rec9 = Recorder()
q9 = make_queue(rec9)
for i in range(2):
    start_fails(1)
    run(q9, make_job([wav(LIB / "k", f"k{i}.wav", seed=90 + i)]), rec9, reports=i + 1)
queue_mod._MAX_QUESTIONS = saved_cap
check("3k past the cap on waiting questions a job's failures are simply reported as failed",
      len(q9.question_rows()) == 1 and rec9.reports[1].held == [] and len(rec9.reports[1].failed_now()) == 1)

# ---------------------------------------------------------------- 4. convert then upload
conv_calls = []


def fake_convert(source, options, library_root=None, cancel=None):
    """A stand-in for convert.convert_file: writes <stem>.<format> beside the source."""
    conv_calls.append(Path(source).name)
    out = Path(source).with_suffix("." + options.format)
    if out.exists():                            # the real one never overwrites: it numbers the name
        out = out.with_name(out.stem + " (1)" + out.suffix)
    out.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00converted:" + Path(source).read_bytes()[:200])
    out.chmod(0o600)
    return convert.ConvertResult(Path(source), "converted", f"{Path(source).name} -> {out.name}", output=out)


convert.convert_file = fake_convert
rec10 = Recorder()
q10 = make_queue(rec10)
ogg = LIB / "conv" / "tune.ogg"
ogg.parent.mkdir(parents=True)
ogg.write_bytes(b"OggS" + bytes(300))
ogg.chmod(0o600)
start_fails(1)
job10 = make_job([ogg], source=True, convert=("mp3", None), replace_local=True)
run(q10, job10, rec10)
held = job10.held[0] if job10.held else None
check("4a the converted copy made before the failure is kept with the question; the original stays",
      held is not None and held.converted is not None and held.converted.name == "tune.mp3" and ogg.exists())
q10.answer(q10.question_rows()[0]["id"], "retry")
wait_for(lambda: len(rec10.reports) == 2 and not q10.busy)
check("4b retry uploads the copy the first try converted: converted ONCE, no 'tune (1).mp3' made",
      conv_calls == ["tune.ogg"] and uploaded("tune.mp3") == 1 and not (LIB / "conv" / "tune (1).mp3").exists(),
      str(conv_calls))
check("4c --replace still moves the ORIGINAL (not the converted copy) to the Trash after the retry",
      not ogg.exists() and (LIB / "conv" / "tune.mp3").exists() and any(TRASH.rglob("tune.ogg")))
check("4d the retry's note says the earlier copy was used", any("converted by the first try is uploaded" in n
                                                                for n in rec10.reports[-1].notes), str(rec10.reports[-1].notes))
conv_calls.clear()
ogg2 = LIB / "conv2" / "song.ogg"
ogg2.parent.mkdir(parents=True)
ogg2.write_bytes(b"OggS" + bytes(300))
ogg2.chmod(0o600)
start_fails(1)
job11 = make_job([ogg2], source=True, convert=("mp3", None))
run(q10, job11, rec10, reports=3)
mp3 = LIB / "conv2" / "song.mp3"
mp3.write_bytes(mp3.read_bytes() + b"tampered")  # the converted copy changes while the question waits
mp3.chmod(0o600)
q10.answer(q10.question_rows()[0]["id"], "retry")
wait_for(lambda: len(rec10.reports) == 4 and not q10.busy)
check("4e a converted copy that changed meanwhile is NOT sent: the original is converted again",
      conv_calls == ["song.ogg", "song.ogg"] and any("changed or is gone" in n for n in rec10.reports[-1].notes)
      and not any(b"tampered" in f["data"] for f in drive.files.values() if "data" in f), str(conv_calls))

# ---------------------------------------------------------------- 5. expiry
rec12 = Recorder()
q12 = make_queue(rec12)
start_fails(1)
job12 = make_job([wav(LIB / "x", "x.wav", seed=120)])
run(q12, job12, rec12)
q12._questions[0].created -= constants._DL_QUESTION_MAX_AGE + 1
check("5a after 6 hours with no answer the upload thread drops the question (it checks every second)",
      wait_for(lambda: q12.question_rows() == [], 5))
check("5b ... and reports the file as not uploaded, NOT as answered, with the last error",
      len(rec12.settled) == 1 and rec12.settled[0][:2] == (job12.id, 1) and rec12.settled[0][3] is False
      and "no answer within 6 hours" in rec12.settled[0][2][0][1] and "HTTP 400" in rec12.settled[0][2][0][1],
      str(rec12.settled))
check("5c ... and the banner is told", rec12.changes == 2, str(rec12.changes))
check("5d lock order: in every call above from the queue into the session (question numbers, settled, banner),"
      " the queue's own lock was NOT held", len(HELD_WHILE_CALLING) >= 40 and not any(HELD_WHILE_CALLING),
      f"{len(HELD_WHILE_CALLING)} calls, {sum(HELD_WHILE_CALLING)} with the lock held")

# ---------------------------------------------------------------- 6. the downloader session
notices = []
background._desktop_notice = lambda: notices.append(1)


def report_for(job_id):
    """The saved report of `job_id` (summed over every entry), or {}."""
    return next((r for r in downloader_client._load_reports() if r.get("job") == job_id), {})


s = background.DownloaderSession()
three = [wav(LIB / "s", f"s{i}.wav", seed=400 + i) for i in range(3)]
start_fails(2)
reply = s.add_upload({"paths": [str(p) for p in three], "folder": None, "library_root": str(LIB),
                      "recursive": False, "allow_outside": False})
wait_for(lambda: s.uploader is not None and not s.uploader.busy and s.uploader.waiting_questions == 1)
r = report_for(reply["job"])
check("6a fail 2 of 3: the report says 3 tracks, 1 ok, 2 waiting, none failed",
      (r.get("tracks"), r.get("ok"), r.get("parked"), len(r.get("failed", []))) == (3, 1, 2, 0), str(r))
state = s.status()
up = [x for x in state["questions"] if x["kind"] == "upload"]
check("6b status lists the upload question beside the download ones, numbered from the shared counter",
      len(up) == 1 and up[0]["id"] == 1 and s.next_question == 2)
check("6c the banner is on and ONE desktop notice was sent", s.banner_on and len(notices) == 1)
s.idle_since = time.monotonic() - 10_000
check("6d the downloader does not idle out while an upload question waits", not s._idle_too_long())
check("6e thread 2 is NOT paused by a waiting question (only by a running upload)", not s._upload_busy())
check("6f an upload answer cannot be saved for all",
      "cannot be saved" in s.answer_question(up[0]["id"], "retry", True).get("error", "") and s.uploader.waiting_questions == 1)
check("6g a download word (or a login) is not an upload answer",
      s.answer_question(up[0]["id"], "nothing")["ok"] is False
      and s.answer_question(up[0]["id"], "retry", login="/x")["ok"] is False and s.uploader.waiting_questions == 1)
start_fails(1)                                  # of the two retried, one fails again
check("6h retry through the session's answer", s.answer_question(up[0]["id"], "retry") == {"ok": True, "saved": False})
wait_for(lambda: not s.uploader.busy and s.uploader.waiting_questions == 1)
r = report_for(reply["job"])
check("6i after the retry (1 of 2 went): 3 tracks, 2 ok, 1 waiting, none failed, 1 answered (not counted twice)",
      (r.get("tracks"), r.get("ok"), r.get("parked"), len(r.get("failed", [])), r.get("answered")) == (3, 2, 1, 0, 1), str(r))
again = [x for x in s.status()["questions"] if x["kind"] == "upload"][0]
check("6j the new question has a new number", again["id"] == 2)
s.answer_question(again["id"], "skip")
r = report_for(reply["job"])
check("6k skip: 3 tracks, 2 ok, 0 waiting, 1 failed (named), 2 answered",
      (r.get("tracks"), r.get("ok"), r.get("parked"), len(r.get("failed", [])), r.get("answered")) == (3, 2, 0, 1, 2)
      and r["failed"][0]["title"] in {"s0.wav", "s1.wav", "s2.wav"}, str(r))
check("6l the banner goes off when no question is left", wait_for(lambda: not s.banner_on, 2))
s.idle_since = time.monotonic() - 10_000
check("6m ... and the downloader may idle out again", s._idle_too_long())
check("6n an answered question cannot be answered twice", "no such question" in s.answer_question(again["id"], "skip")["error"])

start_fails(1)
reply2 = s.add_upload({"paths": [str(wav(LIB / "t", "t.wav", seed=500))], "folder": None,
                       "library_root": str(LIB), "recursive": False, "allow_outside": False})
wait_for(lambda: not s.uploader.busy and s.uploader.waiting_questions == 1)
stop_reply = s.stop()
r = report_for(reply2["job"])
check("6o stop drops the upload question: counted in discarded_questions, the file reported as dropped",
      stop_reply["discarded_questions"] == 1 and s.uploader.waiting_questions == 0 and r.get("parked") == 0
      and "dropped when the downloads were stopped" in r["failed"][0]["error"], str((stop_reply, r)))
check("6p the banner is off after the stop", not s.banner_on)

# lock order: status and answers from many threads while questions come and go. The first 18 upload starts
# fail (the 12 jobs, then 6 of the retries), so at least 12 questions are certainly raised, and retry and skip
# both race. A deadlock shows as a FAIL after 20 seconds, not as a hang (every thread here is a daemon).
s2 = background.DownloaderSession()
errors, stop_hammer = [], threading.Event()


def hammer():
    """Ask for status and answer upload questions as fast as possible.

    The answer is "retry" while scripted failures are left, then "skip". Only a retry uses up a failure, so a
    random answer could skip every question before all 18 failures were used: the check then waited 20 seconds
    and failed (15.4.2: about 1 run in 3). This way all 18 are used, and the last questions are still skipped
    while the other threads ask and answer, so both answers race.
    """
    while not stop_hammer.is_set():
        try:
            for x in s2.status()["questions"]:
                if x["kind"] == "upload":
                    s2.answer_question(x["id"], "retry" if drive.script else "skip")
            s2._sync_attention()
            s2._idle_too_long()
        except Exception as exc:  # noqa: BLE001 - any error is a failure of the check below
            errors.append(repr(exc))


drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(400, "badRequest")) for _ in range(18)]
workers = [threading.Thread(target=hammer, daemon=True) for _ in range(4)]
for w in workers:
    w.start()
jobs_u = [s2.add_upload({"paths": [str(wav(LIB / "u", f"u{i}.wav", seed=600 + i))], "folder": None,
                         "library_root": str(LIB), "recursive": False, "allow_outside": False})["job"] for i in range(12)]
settled = wait_for(lambda: not s2.uploader.busy and s2.uploader.waiting_questions == 0 and not drive.script, 20)
stop_hammer.set()
for w in workers:
    w.join(5)
answered_total = sum(report_for(j).get("answered", 0) for j in jobs_u)
check("6q twelve jobs, 18 failed tries, four threads asking status and answering at once: no deadlock, no error",
      settled and not any(w.is_alive() for w in workers) and errors == [], str((settled, errors[:3])))
check("6r ... and the race really happened: at least 18 questions were raised and answered",
      s2.next_question - 1 >= 18 and answered_total >= 18, str((s2.next_question, answered_total)))
if settled:
    s2.stop()

# the real answer path: _send_answer -> the socket -> the session's "answer" op -> the upload queue
s3 = background.DownloaderSession()
start_fails(1)
job_r = s3.add_upload({"paths": [str(wav(LIB / "v", "v.wav", seed=700))], "folder": None,
                       "library_root": str(LIB), "recursive": False, "allow_outside": False})["job"]
wait_for(lambda: s3.uploader is not None and s3.uploader.waiting_questions == 1 and not s3.uploader.busy)


def via_socket(request, start=False):
    """Send `request` to s3 through a real socket pair and its connection handler."""
    a, b = socket.socketpair()
    with contextlib.closing(a), contextlib.closing(b):
        a.settimeout(5)
        b.settimeout(5)
        a.sendall(json.dumps(request).encode() + b"\n")
        s3._handle(b)
        return json.loads(a.recv(65536).decode())


saved_request = commands_download._dl_request
commands_download._dl_request = via_socket
row_r = [x for x in via_socket({"op": "status"})["questions"] if x["kind"] == "upload"][0]
outcome, message = commands_download._send_answer(row_r, "retry", False)
check("6s the real answer path (socket, 'answer' op) retries an upload question and says thread 4 does it",
      outcome == "ok" and "Upload thread 4" in message and "Download thread 3" not in message
      and wait_for(lambda: not s3.uploader.busy and uploaded("v.wav") == 1) and s3.uploader.waiting_questions == 0,
      message)
r = report_for(job_r)
check("6t ... and the report: 1 track, 1 ok, nothing waiting or failed, 1 answered",
      (r.get("tracks"), r.get("ok"), r.get("parked"), len(r.get("failed", [])), r.get("answered")) == (1, 1, 0, 0, 1), str(r))
start_fails(1)
job_r2 = s3.add_upload({"paths": [str(wav(LIB / "v", "w.wav", seed=701))], "folder": None,
                        "library_root": str(LIB), "recursive": False, "allow_outside": False})["job"]
wait_for(lambda: s3.uploader.waiting_questions == 1 and not s3.uploader.busy)
row_s = [x for x in via_socket({"op": "status"})["questions"] if x["kind"] == "upload"][0]
outcome, message = commands_download._send_answer(row_s, "skip", False)
check("6u skip through the real path says the files are reported as not uploaded",
      outcome == "ok" and message.startswith("Skipped") and report_for(job_r2).get("parked") == 0
      and len(report_for(job_r2).get("failed", [])) == 1, message)
outcome, message = commands_download._send_answer(row_s, "skip", False)
check("6v answering it again through the real path is refused (not recorded)", outcome == "error"
      and "no such question" in message, message)
commands_download._dl_request = saved_request
s3.stop()

# ---------------------------------------------------------------- 7. what you see
q_row = {"id": 7, "kind": "upload", "title": "upload job 4: 7 file(s) not uploaded", "answered": False, "covered": False,
         "same_as": None, "choices": ["retry", "skip"],
         "detail": {"job": 4, "count": 7, "files": ["a.mp3", "b.mp3", "c.mp3", "d.mp3", "e.mp3"],
                    "error": "Your Google Drive is full."}}
text = commands_download._describe_question(q_row)
check("7a the sentence names the job, the count, the reason and the files (five, then 'and 2 more')",
      "Upload job 4: 7 file(s) were not uploaded (Your Google Drive is full.)" in text and '"e.mp3" and 2 more' in text, text)
check("7b the choices are retry and skip, with plain labels",
      [k for k, _ in downloader_client.question_choices("upload", ["retry", "skip"])] == ["retry", "skip"]
      and "stay on this computer" in dict(downloader_client.question_choices("upload"))["skip"])
lines = commands_download._status_lines({"threads": [], "questions": [q_row], "jobs": []})
check("7c the status lines count it under upload thread 4, not download thread 3",
      any("Download thread 3: 0 question(s)" in line for line in lines)
      and any("Upload thread 4: 1 job(s) with files that were not uploaded" in line for line in lines), str(lines))
services._dl_request = lambda request, start=True: {"ok": True, "threads": [], "questions": [q_row], "jobs": []}
st = services.download_status()
check("7d the window's Downloads list gets it, with retry/skip and no 'save for all' box",
      len(st.questions) == 1 and st.questions[0].kind == "upload" and not st.questions[0].can_save
      and [k for k, _ in st.questions[0].choices] == ["retry", "skip"])
asked = []
commands_download._dl_request = lambda request, start=True: {"ok": True, "threads": [], "questions":
                                                             [q_row] if not asked else [], "jobs": []}
commands_download._send_answer = lambda q, key, apply_all, tags: (asked.append((q["id"], key, apply_all)), ("ok", "done"))[1]
inputs = iter(["2"])
builtins_input = __builtins__.input if hasattr(__builtins__, "input") else __builtins__["input"]
import builtins  # noqa: E402
builtins.input = lambda prompt="": next(inputs)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    commands_download._ask_waiting_questions()
builtins.input = builtins_input
check("7e the terminal asks it under 'AN UPLOAD NEEDS YOUR ANSWER', sends 'skip', never asks to save it",
      "AN UPLOAD NEEDS YOUR ANSWER" in out.getvalue() and asked == [(7, "skip", False)], out.getvalue()[-400:])
commands_gdrive._prepare_upload = lambda args, root: SimpleNamespace(files=[1], refused=[], total_bytes=0)
commands_gdrive._upload_summary = lambda found, folder, modes: ["(summary)"]
commands_gdrive._send_upload = lambda args, root: {"ok": True, "job": 9, "files": 3}
commands_gdrive._follow_upload = lambda job, use_json: {"job": 9, "tracks": 3, "ok": 2, "parked": 1, "failed": []}
args = SimpleNamespace(outdir=str(LIB), remote_folder=None, yes=True, wait=True)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = commands_gdrive._gdrive_upload(args, False)
check("7f gdrive upload --wait says files wait for your answer and where, and exits 1",
      code == 1 and "1 file(s) failed for a reason that may pass and wait for your answer" in out.getvalue()
      and "download --status" in out.getvalue(), out.getvalue())

shutil.rmtree(_TMP, ignore_errors=True)
print(f"\n{'all passed' if not fails else str(len(fails)) + ' check(s) failed: ' + ', '.join(fails)}")
sys.exit(len(fails))
