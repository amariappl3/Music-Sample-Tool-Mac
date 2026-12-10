"""tests/test_gdrive_upload.py: Drive uploads (gdrive_client.py, gdrive_queue.py, background.py, commands_gdrive.py), no network.

Staging doc "Google Drive Integration", milestone M2. Google Drive is replaced by an in-memory FakeDrive that
speaks the same calls (folder and name queries, resumable sessions, 308 "send more", trash). Covers:
  1. query building: names escaped, control characters refused, IDs strict, numbered names;
  2. folders and same-name handling: made once, found again, a folder ID checked, "(2)" "(3)" suffixes;
  3. the resumable upload: every byte arrives, in parts, with the right Content-Range, no token on the part
     requests, MD5 and size verified, a Location on another host refused before a byte is sent;
  4. rejected copies: a checksum mismatch, a file that changes during the upload, are moved to Drive's trash;
  5. retries: 503 / 429 / rate-limit 403 wait 2, 4, 8 ... and give up after 5; Retry-After honoured; quota
     errors never retried; 401 renews once; a second 401 says sign in again; a network failure is retried;
  6. stop: a wait and a part boundary both end at once with Stopped;
  7. the upload thread: one file at a time, FIFO jobs, notes and failures in the job log (stage and call chain,
     no secret), a fatal error ends the job, a stop abandons the running upload and returns queued jobs;
  8. the downloader session: thread 2 pauses while an upload runs and wakes after, held tracks are placed by the
     new rule, the "upload" request is validated (never trusted), status and idle exit know about uploads;
  9. the command line: sign-in required, confirmation, refusals shown, the request sent, --wait reports.

SAFE ON YOUR OWN MACHINE: a throw-away HOME; no network; no real keyring; ffprobe is replaced by a stand-in.
Run: python3 tests/test_gdrive_upload.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import hashlib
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

_TMP = Path(tempfile.mkdtemp(prefix="t-gup-"))
for sub in ("run", "cfg", "lib"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("YTMUSIC_TRACE", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(PROJECT / "tests"))

constants = importlib.import_module("ytmusic_cli.constants")
hardening = importlib.import_module("ytmusic_cli.hardening")
gdrive_auth = importlib.import_module("ytmusic_cli.gdrive_auth")
client_mod = importlib.import_module("ytmusic_cli.gdrive_client")
queue_mod = importlib.import_module("ytmusic_cli.gdrive_queue")
files_mod = importlib.import_module("ytmusic_cli.gdrive_files")
background = importlib.import_module("ytmusic_cli.background")
commands_gdrive = importlib.import_module("ytmusic_cli.commands_gdrive")
commands_download = importlib.import_module("ytmusic_cli.commands_download")
job_notes = importlib.import_module("ytmusic_cli.job_notes")
convert = importlib.import_module("ytmusic_cli.convert")
Err = constants.YTMusicWrapperError
LIB = _TMP / "lib"
fails: list[str] = []
CANARY = "CANARYuploadID-0123456789abcdef"


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def raises(fn, *a, **k):
    """The exception `fn` raises (any Exception), or None."""
    try:
        fn(*a, **k)
    except (Err, client_mod.Stopped) as exc:
        return exc
    return None


# ------------------------------------------------------------------ FakeDrive
from gdrive_fakes import FakeDrive, FakeResponse, next_call, status_is  # noqa: E402


drive = FakeDrive()
gdrive_auth._session = lambda: drive
tokens = {"calls": 0, "forced": 0}


def token_source(force=False):
    """The access-token stand-in: counts calls and forced renewals."""
    tokens["calls"] += 1
    tokens["forced"] += int(bool(force))
    return "ya29.CANARYtokenForTests0123456789"


def new_client(stop=None):
    """A DriveClient with recorded sleeps and no jitter."""
    waits = []
    stop = stop or threading.Event()
    client = client_mod.DriveClient(stop, token=token_source, sleep=waits.append, jitter=lambda: 0.0)
    client.waits = waits
    return client


def wav(folder, name, size=2000, seed=1):
    """A file with a WAV header and random bytes (ffprobe is replaced below)."""
    rnd = random.Random(seed)
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt " + bytes(rnd.getrandbits(8) for _ in range(size)))
    path.chmod(0o600)
    return path


convert._probe = lambda path: convert._Probe("wav", 60.0, 0, "pcm_s16le", 44100, 2, None, False)


def opened_for(path):
    """An OpenedFile for `path` through the real guards."""
    found = files_mod.collect_files([str(path)], recursive=False, library_root=LIB, allow_outside=False)
    return files_mod.open_checked(found.files[0], LIB, False)


# ---------------------------------------------------------------- 1. queries and names
esc = client_mod.escape_name
check("1a a quote and a backslash are escaped (backslash first)", esc("it's a \\ test") == "it\\'s a \\\\ test")
check("1b a control character is refused", isinstance(raises(esc, "bad\nname"), client_mod.DriveError))
check("1c an empty name and an over-long name are refused", isinstance(raises(esc, ""), Err) and isinstance(raises(esc, "x" * 300), Err))
check("1d an injection attempt stays inside the quotes", esc("a' or name!='") == "a\\' or name!=\\'")
check("1e a folder ID must be strict (a quote or space is refused); root is allowed",
      client_mod.checked_id("root") == "root" and isinstance(raises(client_mod.checked_id, "x' or '1'='1"), Err)
      and isinstance(raises(client_mod.checked_id, "short"), Err))
nn = client_mod.numbered_name
check("1f numbered names go before the extension", nn("a.mp3", 2) == "a (2).mp3" and nn("a.b.mp3", 3) == "a.b (3).mp3"
      and nn("noext", 2) == "noext (2)" and nn(".hidden", 2) == ".hidden (2)")

# ---------------------------------------------------------------- 2. folders and names
drive = FakeDrive()
gdrive_auth._session = lambda: drive
client = new_client()
fid = client.ensure_folder(None)
check("2a the default folder is made when missing", len(drive.files) == 1 and drive.files[fid]["name"] == constants.GDRIVE_DEFAULT_FOLDER)
check("2b ... and found again, not made twice", client.ensure_folder(None) == fid and len(drive.files) == 1)
check("2c the lookup query names the parent and excludes the trash", all("'root' in parents" in c[2]["params"]["q"]
      and "trashed=false" in c[2]["params"]["q"] for c in drive.calls_matching("GET", "/drive/v3/files")))
check("2d a folder name with a quote is escaped in the query, made, and found again", (lambda f: client.ensure_folder("Dad's mix") == f)(client.ensure_folder("Dad's mix")))
check("2e a slash in a folder name is refused (one folder, not a path)", isinstance(raises(client.ensure_folder, "a/b"), client_mod.DriveError))
real_id = drive.new_id("D")
drive.files[real_id] = {"name": "Mine", "parents": ["root"], "trashed": False, "data": b"", "mimeType": "application/vnd.google-apps.folder"}
check("2f a folder ID is verified and used as it is", client.ensure_folder(real_id) == real_id)
trashed_id = drive.new_id("D")
drive.files[trashed_id] = {"name": "Old", "parents": ["root"], "trashed": True, "data": b"", "mimeType": "application/vnd.google-apps.folder"}
check("2g a trashed folder ID is refused", isinstance(raises(client.ensure_folder, trashed_id), client_mod.DriveError))
file_id = drive.new_id("F")
drive.files[file_id] = {"name": "x.mp3", "parents": [fid], "trashed": False, "data": b"x", "mimeType": "audio/mpeg"}
check("2h an ID that is a file, not a folder, is refused", isinstance(raises(client.ensure_folder, file_id), client_mod.DriveError))
check("2i a name that is free is used as it is", client.unique_name(fid, "new.mp3") == ("new.mp3", False))
check("2j a taken name gets (2)", client.unique_name(fid, "x.mp3") == ("x (2).mp3", True))
drive.files[drive.new_id("F")] = {"name": "x (2).mp3", "parents": [fid], "trashed": False, "data": b"", "mimeType": "audio/mpeg"}
check("2k ... and the next free number when (2) is taken too", client.unique_name(fid, "x.mp3") == ("x (3).mp3", True))
drive.files[file_id]["trashed"] = True
check("2l a name in the trash does not count as taken", client.unique_name(fid, "x.mp3") == ("x.mp3", False))

# ---------------------------------------------------------------- 3. the resumable upload
constants_chunk = client_mod.GDRIVE_CHUNK
client_mod.GDRIVE_CHUNK = 64 * 1024
drive = FakeDrive()
gdrive_auth._session = lambda: drive
client = new_client()
folder = client.ensure_folder(None)
big = wav(LIB, "big.wav", size=200_000, seed=7)
want = big.read_bytes()
progress = []
with opened_for(big) as opened:
    result = client.upload(opened, folder, "big.wav", lambda sent, total: progress.append((sent, total)))
copy = drive.files[result.file_id]
check("3a every byte arrived, in order", copy["data"] == want)
check("3b the result carries Drive's ID, name, size and the MD5", result.name == "big.wav" and result.size == len(want)
      and result.md5 == hashlib.md5(want).hexdigest())
puts = drive.calls_matching("PUT", "upload_id=")
check("3c it went up in parts of at most the chunk size", len(puts) == 4 and all(len(c[2]["data"]) <= 64 * 1024 for c in puts), str(len(puts)))
check("3d each part says exactly which bytes it carries", puts[0][2]["headers"]["Content-Range"] == f"bytes 0-65535/{len(want)}"
      and puts[-1][2]["headers"]["Content-Range"].endswith(f"-{len(want) - 1}/{len(want)}"))
check("3e no token is sent with the parts (the session address carries its own key)",
      all("Authorization" not in c[2]["headers"] for c in puts))
check("3f the first call carries the name, the parent and the upload type",
      drive.calls_matching("POST", "/upload/drive/v3/files")[0][2]["json"] == {"name": "big.wav", "parents": [folder]}
      and drive.calls_matching("POST", "/upload/drive/v3/files")[0][2]["headers"]["X-Upload-Content-Type"] == "audio/wav")
check("3g progress is reported up to the full size", progress and progress[-1] == (len(want), len(want)))
check("3h the session address is registered as a secret (hidden from any message)",
      CANARY[:12] not in hardening.redact_secrets(drive.calls_matching("PUT", "upload_id=")[0][1]))
drive.location_host = "evil.example.com"
before = len(drive.calls)
with opened_for(big) as opened:
    err = raises(client.upload, opened, folder, "evil.wav")
check("3i a session address on another host is refused before a byte is sent", isinstance(err, client_mod.DriveError)
      and not [c for c in drive.calls[before:] if c[0] == "PUT"], str(err))
drive.location_host = "www.googleapis.com"
drive.short_range = True
with opened_for(big) as opened:
    result = client.upload(opened, folder, "resumed.wav")
check("3j when Drive keeps fewer bytes than were sent, the rest is re-sent from where Drive says, and the result is still exact",
      drive.files[result.file_id]["data"] == want and result.md5 == hashlib.md5(want).hexdigest())

# ---------------------------------------------------------------- 4. rejected copies go to the trash
drive.bad_md5 = True
with opened_for(big) as opened:
    err = raises(client.upload, opened, folder, "bad.wav")
bad = [f for f in drive.files.values() if f["name"] == "bad.wav"][0]
check("4a a checksum mismatch fails the file and the copy is moved to Drive's trash (never deleted)",
      isinstance(err, client_mod.DriveError) and bad["trashed"] and "trash" in str(err), str(err))
drive.bad_md5 = True
drive.script = [(next_call("PATCH", "/drive/v3/files/"), status_is(400, "badRequest"))]
with opened_for(big) as opened:
    err = raises(client.upload, opened, folder, "bad2.wav")
check("4a2 when even the trash call fails, the message says the copy must be removed by hand",
      isinstance(err, client_mod.DriveError) and "NOT moved to the trash" in str(err), str(err))
drive.script = []
drive.bad_md5 = False
drive.on_put = lambda session, data: os.utime(big, ns=(1, 1))
with opened_for(big) as opened:
    err = raises(client.upload, opened, folder, "moving.wav")
moving = [f for f in drive.files.values() if f["name"] == "moving.wav"][0]
drive.on_put = None
check("4b a file that changes while it is read is rejected and its copy trashed", isinstance(err, client_mod.DriveError)
      and "changed" in str(err) and moving["trashed"], str(err))

# ---------------------------------------------------------------- 5. retries
drive = FakeDrive()
gdrive_auth._session = lambda: drive
client = new_client()
small = wav(LIB, "small.wav", size=500, seed=3)


def one_upload(client_, name="s.wav", folder_=None):
    """Upload `small` once; returns the exception or None."""
    with opened_for(small) as opened:
        return raises(client_.upload, opened, folder_ or client_.ensure_folder(None), name)


drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(503)), (next_call("POST", "/upload/drive/v3/files"), status_is(503))]
check("5a 503 twice then success: it works, waiting 2 s then 4 s", one_upload(client) is None and client.waits == [2.0, 4.0], str(client.waits))
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(429, None, {"Retry-After": "30"}))]
one_upload(client)
check("5b Retry-After is honoured when it is longer", client.waits == [30.0], str(client.waits))
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(429, None, {"Retry-After": "99999"}))]
one_upload(client)
check("5c ... but never more than 5 minutes", client.waits == [300.0], str(client.waits))
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(403, "userRateLimitExceeded"))]
check("5d a rate-limit 403 is retried", one_upload(client) is None and client.waits == [2.0])
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(500)) for _ in range(6)]
err = one_upload(client)
check("5e after 5 retries it gives up with a plain sentence", isinstance(err, client_mod.DriveError) and "5 retries" in str(err)
      and client.waits == [2.0, 4.0, 8.0, 16.0, 32.0], f"{err} {client.waits}")
drive.script = []
check("5f the waits are capped at 64 s", new_client()._delay(10, "") == 64.0)
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(403, "storageQuotaExceeded"))]
err = one_upload(client)
check("5g a full Drive is never retried, says so, and is fatal for the job", isinstance(err, client_mod.DriveError) and err.fatal
      and client.waits == [] and "full" in str(err), str(err))
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(400, "badRequest"))]
err = one_upload(client)
check("5h a plain 400 is not retried and is not fatal", isinstance(err, client_mod.DriveError) and not err.fatal and client.waits == [])
drive.script = []
tokens.update(calls=0, forced=0)
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(401))]
check("5i a 401 renews the token once and carries on", one_upload(client) is None and tokens["forced"] == 1)
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(401)), (next_call("POST", "/upload/drive/v3/files"), status_is(401))]
err = one_upload(client)
check("5j a second 401 says sign in again and is fatal", isinstance(err, client_mod.DriveError) and err.fatal and "gdrive login" in str(err), str(err))
drive.script = []
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), importlib.import_module("requests").exceptions.ConnectionError("x"))]
check("5k a network failure is retried", one_upload(client) is None and client.waits == [2.0])
client = new_client()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), FakeResponse(200, b"<html>proxy error</html>"))]
err = one_upload(client)
check("5l a non-JSON answer is a failed file, not a fatal job", isinstance(err, client_mod.DriveError) and not err.fatal, str(err))
drive.script = []

# ---------------------------------------------------------------- 6. stop
stop = threading.Event()
client = client_mod.DriveClient(stop, token=token_source, jitter=lambda: 0.0)       # real waits: stop.wait
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(503)) for _ in range(3)]
threading.Timer(0.3, stop.set).start()
t0 = time.monotonic()
err = one_upload(client, folder_=folder)
check("6a a stop during a backoff wait ends it at once (not after 2 s)", isinstance(err, client_mod.Stopped) and time.monotonic() - t0 < 1.5, f"{err} {time.monotonic() - t0:.2f}")
drive.script = []
stop = threading.Event()
client = new_client(stop)
drive.on_put = lambda session, data: stop.set()
with opened_for(big) as opened:
    err = raises(client.upload, opened, folder, "stopping.wav")
drive.on_put = None
check("6b a stop between parts abandons the upload (no file is created in Drive)", isinstance(err, client_mod.Stopped)
      and not [f for f in drive.files.values() if f["name"] == "stopping.wav"])

# ---------------------------------------------------------------- 7. the upload thread
client_mod.GDRIVE_CHUNK = constants_chunk
reports, idle_calls = [], []
drive = FakeDrive()
gdrive_auth._session = lambda: drive
job_counter = [100]


def make_queue(factory=None):
    """An UploadQueue with a DriveClient that never sleeps."""
    def default_factory(stop_event):
        return client_mod.DriveClient(stop_event, token=token_source, sleep=lambda s: None, jitter=lambda: 0.0)
    return queue_mod.UploadQueue(report=reports.append, on_change=lambda: idle_calls.append(time.monotonic()),
                                 client_factory=factory or default_factory)


def make_job(paths, folder_name=None):
    """An UploadJob from real files through the real guards."""
    found = files_mod.collect_files([str(p) for p in paths], recursive=False, library_root=LIB, allow_outside=False)
    job_counter[0] += 1
    return queue_mod.UploadJob(job_counter[0], found.files, folder_name, LIB, False)


def wait_for(cond, seconds=8.0):
    """Poll until `cond()` is true or the time is up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


songs = [wav(LIB / "q", f"s{i}.wav", size=1500, seed=10 + i) for i in range(3)]
queue = make_queue()
check("7a before any job the queue is idle with no thread", not queue.busy and queue.thread is None)
job1 = make_job(songs)
other = [wav(LIB / "q2", f"o{i}.wav", size=1500, seed=30 + i) for i in range(2)]
job2 = make_job(other)
check("7b submitting makes it busy at once (thread 2 will pause)", queue.submit(job1) and queue.busy)
queue.submit(job2)
check("7c both jobs finish and are reported in order", wait_for(lambda: len(reports) == 2 and not queue.busy), str(len(reports)))
check("7d first in, first out", [r.id for r in reports] == [job1.id, job2.id])
check("7e every file arrived (5 uploads, content equal)", len(drive.uploads()) == 5
      and sorted(f["data"] for f in drive.uploads()) == sorted(p.read_bytes() for p in songs + other))
check("7f never two uploads at the same moment", drive.max_in_flight == 1, str(drive.max_in_flight))
check("7g the job counts are right", (job1.ok, job1.done, job1.failed) == (3, 3, []) and job1.state == "done")
check("7h the idle callback fired once, when the queue emptied", wait_for(lambda: len(idle_calls) == 1) and not queue.busy)
check("7i the thread is named for thread 4 and is a daemon", queue.thread.name == "upload-4" and queue.thread.daemon)
# duplicate name, a refused file and a changed file in one job
reports.clear()
dup = wav(LIB / "q3", "s0.wav", size=1500, seed=99)                    # same name as one already uploaded
vanishing = wav(LIB / "q3", "gone.wav", size=1500, seed=98)
job3 = make_job([dup, vanishing])
os.utime(vanishing, ns=(5, 5))                                         # changes after the check
q3 = make_queue()
q3.submit(job3)
wait_for(lambda: len(reports) == 1)
check("7j a same-named file is uploaded with (2) and a note says so", job3.ok == 1 and any("(2)" in n for n in job3.notes), str(job3.notes))
check("7k a file that changed after the check is refused, the job goes on", [f[0] for f in job3.failed] == ["gone.wav"]
      and "changed" in job3.failed[0][1], str(job3.failed))
log = job_notes.read_job_log(job3.id)
check("7l the job log says which stage failed and the chain of calls", "not uploaded [guards]: upload_job > _upload_one > open_checked" in log, log[:300])
# a drive failure writes stage and where
reports.clear()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(400, "badRequest"))]
job4 = make_job([wav(LIB / "q4", "f1.wav", seed=41)])
q4 = make_queue()
q4.submit(job4)
wait_for(lambda: len(reports) == 1)
log = job_notes.read_job_log(job4.id)
check("7m a Drive failure is logged as: stage, call chain, plain sentence", "upload failed [start upload]: upload_job > _upload_one > _api: HTTP 400" in log, log[:400])
check("7n ... and the log holds no secret", "ya29." not in log and CANARY[:12] not in log)
# fatal: quota ends the job
reports.clear()
drive.script = [(next_call("POST", "/upload/drive/v3/files"), status_is(403, "storageQuotaExceeded"))]
starts_before = len(drive.calls_matching("POST", "/upload/drive/v3/files"))
job5 = make_job([wav(LIB / "q5", f"f{i}.wav", seed=50 + i) for i in range(3)])
q5 = make_queue()
q5.submit(job5)
wait_for(lambda: len(reports) == 1)
check("7o a full Drive ends the job: the first fails, the rest are 'not uploaded' with the same reason",
      job5.ok == 0 and len(job5.failed) == 3 and job5.done == 3 and "full" in job5.failed[2][1], str(job5.failed))
check("7p ... and only ONE upload request was made to Drive for it",
      len(drive.calls_matching("POST", "/upload/drive/v3/files")) - starts_before == 1)
# folder cannot be used
reports.clear()
job6 = make_job([wav(LIB / "q6", "a.wav", seed=60)], "a/b")
q6 = make_queue()
q6.submit(job6)
wait_for(lambda: len(reports) == 1)
check("7q a destination that cannot be used fails every file with the reason, nothing sent",
      job6.ok == 0 and job6.failed and "folder" in job6.failed[0][1], str(job6.failed))
# not signed in
reports.clear()


def signed_out_factory(stop_event):
    def no_token(force=False):
        raise Err("You are not signed in to Google Drive. Sign in with:  x gdrive login")
    return client_mod.DriveClient(stop_event, token=no_token, sleep=lambda s: None)


job7 = make_job([wav(LIB / "q7", f"a{i}.wav", seed=70 + i) for i in range(2)])
q7 = make_queue(signed_out_factory)
q7.submit(job7)
wait_for(lambda: len(reports) == 1)
check("7r not signed in: the job fails at once with the sign-in sentence for every file",
      job7.ok == 0 and len(job7.failed) == 2 and "not signed in" in job7.failed[0][1], str(job7.failed))
# status while running + stop mid-upload
reports.clear()
gate = threading.Event()
seen = {}
drive.script = []
drive.on_put = lambda session, data: (seen.setdefault("status", q8.status()), gate.wait(5))
job8 = make_job([wav(LIB / "q8", "a.wav", seed=80), wav(LIB / "q8", "b.wav", seed=81)])
job9 = make_job([wav(LIB / "q9", "c.wav", seed=82)])
q8 = make_queue()
q8.submit(job8)
q8.submit(job9)
wait_for(lambda: "status" in seen)
check("7s status shows the file being sent, the job and the jobs waiting", seen["status"]["running"] == "a.wav"
      and seen["status"]["job"] == job8.id and seen["status"]["waiting_jobs"] == 1 and seen["status"]["busy"], str(seen))
check("7t the status rows show the running and queued jobs with direction 'up'",
      [r["direction"] for r in q8.jobs_summary()] == ["up", "up"] and q8.jobs_summary()[0]["kind"] == "upload")
dropped = q8.stop()
gate.set()
wait_for(lambda: len(reports) == 1)
drive.on_put = None
check("7u stop returns the queued job that never started", [j.id for j in dropped] == [job9.id] and dropped[0].stopped)
check("7v a stop is honoured at the next part or file: the part in flight finishes, the next file is NOT started, "
      "the job is marked stopped, local files untouched",
      job8.stopped and job8.ok == 1 and job8.done == 2 and [f[0] for f in job8.failed] == ["b.wav"]
      and "stopped" in job8.failed[0][1] and (LIB / "q8" / "a.wav").exists() and (LIB / "q8" / "b.wav").exists(), str(job8.failed))
check("7w after a stop new jobs are refused", q8.submit(make_job([wav(LIB / "q10", "z.wav", seed=90)])) is False)

# ---------------------------------------------------------------- 8. the session
session = background.DownloaderSession()
check("8a no upload thread exists until the first upload request", session.uploader is None and not session._upload_busy())
check("8b without uploads the placement rule is the old one (idle thread 1 first)", session._pick_thread_locked() == 1)
session.uploader = make_queue()
session.uploader._busy = True
check("8c while an upload runs and thread 1 is idle, held tracks go to thread 1", session._pick_thread_locked() == 1)
session.running[0] = ("b", "t")
check("8d ... but when thread 1 is busy they stay held (thread 2 is paused)", session._pick_thread_locked() is None)
session.queues[0].append(("b", "t"))
session.running[0] = None
check("8e ... also when thread 1 has tracks queued", session._pick_thread_locked() is None)
session.queues[0].clear()
session.uploader._busy = False
session.running[0] = ("b", "t")
check("8f when the upload ends the old rule is back (idle thread 2 first)", session._pick_thread_locked() == 2)
session.running[0] = None
# thread 2 pause and wake
ran = []
session2 = background.DownloaderSession()
session2.uploader = make_queue()
session2._run_entry = lambda number, entry: ran.append(number)         # type: ignore[method-assign]
entry = (SimpleNamespace(state="queued"), SimpleNamespace(title="t"))
session2.uploader._busy = True
session2.queues[1].append(entry)
t2 = threading.Thread(target=session2._normal_thread, args=(2,), daemon=True)
t2.start()
time.sleep(0.4)
check("8g thread 2 takes nothing new while an upload runs", ran == [] and len(session2.queues[1]) == 1)
session2.queues[0].append(entry)
t1 = threading.Thread(target=session2._normal_thread, args=(1,), daemon=True)
t1.start()
check("8h thread 1 keeps working meanwhile", wait_for(lambda: ran == [1]))
session2.uploader._busy = False
session2._uploads_idle()
check("8i when the upload ends thread 2 takes its track", wait_for(lambda: 2 in ran))
with session2.cond:
    session2.stopping = True
    session2.cond.notify_all()
t1.join(3), t2.join(3)
check("8j a stop wakes a paused thread 2 (it ends)", not t2.is_alive() and not t1.is_alive())
# the request
session3 = background.DownloaderSession()
session3._uploads = lambda: (setattr(session3, "uploader", make_queue()), session3.uploader)[1] if session3.uploader is None else session3.uploader  # type: ignore[method-assign]
audio = wav(LIB / "r1", "ok.wav", seed=5)
good_request = {"op": "upload", "paths": [str(audio)], "recursive": False, "folder": None, "library_root": str(LIB), "allow_outside": False}
bad_requests = {"no paths": {**good_request, "paths": []}, "paths not a list": {**good_request, "paths": str(audio)},
                "path not text": {**good_request, "paths": [5]}, "too many": {**good_request, "paths": ["x"] * 1001},
                "folder a number": {**good_request, "folder": 5}, "relative root": {**good_request, "library_root": "lib"},
                "missing root": {**good_request, "library_root": str(_TMP / "nope")}, "flag as text": {**good_request, "recursive": "yes"},
                "huge name": {**good_request, "paths": ["x" * 5000]}}
for label, req in bad_requests.items():
    check(f"8k request refused: {label}", isinstance(raises(session3.add_upload, req), Err))
reply = session3.add_upload({**good_request, "paths": [str(_TMP / "elsewhere-file.mp3")]})
check("8l a request where no file passes the guards is refused with the reasons", reply["ok"] is False and reply["refused"])
reply = session3.add_upload({**good_request, "paths": ["/etc/passwd", str(audio)]})
check("8m the downloader re-checks every file itself (a path it should never read is refused, the good one goes)",
      reply["ok"] and reply["files"] == 1 and reply["refused_total"] == 1 and reply["refused"][0]["name"] == "passwd", str(reply))
check("8n the job takes the next job number and the upload thread is joined at stop",
      reply["job"] == 1 and session3.next_job == 2 and session3.uploader.thread in session3.threads)
state = session3.status()
check("8o status has an 'uploads' block (and no upload job row once it is done)",
      set(state["uploads"]) == {"busy", "running", "percent", "waiting_jobs", "job"})
wait_for(lambda: not session3.uploader.busy)
session3.uploader.stop_event.set()
a, b = socket.socketpair()
with contextlib.closing(a), contextlib.closing(b):
    a.settimeout(5)
    b.settimeout(5)
    a.sendall(json.dumps(good_request).encode() + b"\n")
    session4 = background.DownloaderSession()
    session4._uploads = lambda: (setattr(session4, "uploader", make_queue()), session4.uploader)[1] if session4.uploader is None else session4.uploader  # type: ignore[method-assign]
    session4._handle(b)
    answer = json.loads(a.recv(65536).decode())
check("8q the 'upload' operation works through the socket handler", answer["ok"] and answer["files"] == 1, str(answer))
session4.uploader.stop_event.set()
idle = background.DownloaderSession()
idle.uploader = make_queue()
idle.idle_since = time.monotonic() - 10_000
check("8r with nothing queued the session may idle out", idle._idle_too_long())
idle.idle_since = time.monotonic() - 10_000
idle.uploader._busy = True
check("8s ... but never while an upload is queued or running", not idle._idle_too_long())
stopper = background.DownloaderSession()
stopper.uploader = make_queue()
stopper.uploader.submit(make_job([wav(LIB / "q11", "x.wav", seed=111)]))
stopper.uploader._jobs.append(make_job([wav(LIB / "q12", "y.wav", seed=112)]))
stopper.stop()
check("8t the session's stop stops the upload queue too", stopper.uploader.stop_event.is_set())

# ---------------------------------------------------------------- 9. the command line
parser = importlib.import_module("ytmusic_cli.cli")._build_parser()
ns = parser.parse_args(["gdrive", "upload", "a.mp3", "dir", "--recursive", "--remote-folder", "Music", "--allow-outside-library", "--yes", "--wait"])
check("9a the parser takes paths and every option", ns.paths == ["a.mp3", "dir"] and ns.recursive and ns.remote_folder == "Music"
      and ns.allow_outside_library and ns.yes and ns.wait and ns.gdrive_cmd == "upload")
sent = []
commands_gdrive._dl_request = lambda payload, start: (sent.append(payload), {"ok": True, "job": 7, "files": 1})[1]
commands_gdrive.library_root_from_arg = lambda value: LIB
args = parser.parse_args(["gdrive", "upload", str(audio), "--yes"])
signed = gdrive_auth.SignInInfo(True, "a@b.c", constants.GDRIVE_SCOPE, None, False)
gdrive_auth.status = lambda: gdrive_auth.SignInInfo(False)
check("9b not signed in: a clear error before anything is sent", "gdrive login" in str(raises(commands_gdrive._gdrive_upload, args, False)) and not sent)
gdrive_auth.status = lambda: signed
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = commands_gdrive._gdrive_upload(args, False)
check("9c with --yes it checks, sends the job and says how to follow it", code == 0 and sent and sent[0]["op"] == "upload"
      and sent[0]["paths"] == [str(audio)] and sent[0]["library_root"] == str(LIB) and "job 7" in buf.getvalue() and "1 file(s)" in buf.getvalue(), buf.getvalue())
sent.clear()
check("9d without --yes and without a terminal it refuses instead of guessing", "--yes" in str(raises(
    commands_gdrive._gdrive_upload, parser.parse_args(["gdrive", "upload", str(audio)]), False)) and not sent)
bad = parser.parse_args(["gdrive", "upload", "/etc/passwd", "--yes"])
err = raises(commands_gdrive._gdrive_upload, bad, False)
check("9e nothing to upload: the refusals are listed, nothing is sent", err is not None and "passwd" in str(err) and not sent, str(err))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    commands_gdrive._gdrive_upload(parser.parse_args(["--json", "gdrive", "upload", str(audio), "--yes"]), True)
check("9f --json prints one JSON object", json.loads(buf.getvalue())["queued"]["job"] == 7)
refusal = {"ok": False, "error": "no file can be uploaded", "refused": [{"name": "x.mp3", "why": "it is empty"}]}
commands_gdrive._dl_request = lambda payload, start: refusal
check("9g a refusal from the downloader is shown with its reasons", "it is empty" in str(raises(commands_gdrive._send_upload, args, LIB)))
commands_gdrive._dl_request = lambda payload, start: {"ok": False, "error": "unknown request"}
check("9h an older downloader gets the 'stop it and try again' message", "older version" in str(raises(commands_gdrive._send_upload, args, LIB)))
commands_gdrive._dl_request = lambda payload, start: None
check("9i no downloader at all is a clear error", "could not be started" in str(raises(commands_gdrive._send_upload, args, LIB)))
lines = commands_download._status_lines({"threads": [], "uploads": {"busy": True, "running": "a.mp3", "percent": 42, "waiting_jobs": 1},
                                         "jobs": [{"id": 3, "kind": "upload", "done": 1, "total": 4, "parked": 0, "direction": "up"}]})
check("9j download --status shows the upload thread, the file, the percent and the job in files",
      any("Upload thread 4" in x and "a.mp3" in x and "42%" in x for x in lines) and any("1 of 4 files" in x for x in lines), str(lines))

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
shutil.rmtree(_TMP, ignore_errors=True)
sys.exit(len(fails))
