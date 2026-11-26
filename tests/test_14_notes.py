"""tests/test_14_notes.py: background job warnings (job_notes.py, report expiry, download --log). No network.

Each check names what it guards against. A FAIL means that problem is back. Covers:
  1. outside a job, a warning still prints to the terminal (nothing is logged);
  2. inside a job, a warning is kept in the report and in the job's own log;
  3. the AcoustID key is hidden in every note and log line;
  4. terminal control codes never reach the log or the report;
  5. a log is private (0600, a regular file of ours); a symlink is refused and
     said so in the report, and the file it points to is not touched;
  6. a full log stops growing and says so;
  7. a job keeps at most 20 notes in its report and counts the rest;
  8. nested job scopes restore the outer scope when they end;
  9. logs and report notes older than 48 hours are deleted or hidden, newer
     ones kept; damaged or unexpected files are left alone;
 10. a report saved by an older version (plain-text notes) still reads;
 11. the AcoustID tag check routes its warnings through the job notes;
 12. `download --log JOB` parses, rejects a bad job number, and reads a log.

SAFE ON YOUR OWN MACHINE: it runs in a throw-away HOME and runtime folder.
Run: python tests/test_14_notes.py   (as your normal account; exit 1 on a failure)
"""
import contextlib
import importlib
import io
import json
import os
import secrets
import stat
import sys
import tempfile
import time
from pathlib import Path

if os.name != "posix":
    print("SKIP: these checks use POSIX file modes and symlinks")
    sys.exit(0)
if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root (root ignores file permissions)")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="t14-notes-"))
(ROOT / "home").mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
for key in [k for k in os.environ if k.startswith(("YTMUSIC_", "MPV_", "XDG_"))]:
    del os.environ[key]
os.environ.update(HOME=str(ROOT / "home"), XDG_RUNTIME_DIR=str(RUN), YTMUSIC_NO_PREFETCH="1")
sys.path.insert(0, str(PROJECT))
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


constants = importlib.import_module("ytmusic_cli.constants")
job_notes = importlib.import_module("ytmusic_cli.job_notes")
downloader_client = importlib.import_module("ytmusic_cli.downloader_client")
tagging = importlib.import_module("ytmusic_cli.tagging")
cli = importlib.import_module("ytmusic_cli.cli")
DIR = RUN / constants._STATE_DIR_NAME
LIFETIME = constants._DL_NOTE_LIFETIME


def log_of(job: int) -> Path:
    """The path of a job's log in the test's private folder."""
    return DIR / f"{constants._DL_LOG_PREFIX}{job}{constants._DL_LOG_SUFFIX}"


def captured(func, *args, **kwargs):
    """Run func and return (result, what it printed to stderr)."""
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        result = func(*args, **kwargs)
    return result, buf.getvalue()


# ============================================================ 1. outside a job
print("1. outside a job")
_, err = captured(job_notes.note, "  [sidecar] plain warning")
check("a warning outside a job prints to the terminal", err == "  [sidecar] plain warning\n", repr(err))
check("a warning outside a job writes no log", not DIR.exists() or not any(DIR.glob("job-*.log")))

# ============================================================ 2. inside a job
print("2. inside a job")
KEY = secrets.token_hex(16)
with job_notes.job_scope(7, "Track A") as collected:
    _, err = captured(job_notes.note, f"  [sidecar] AcoustID error: bad key {KEY}", secrets=(KEY,))
check("inside a job nothing is printed (the daemon's stderr is discarded)", err == "", repr(err))
check("the job's report gets a short note", len(collected.texts) == 1, repr(collected.texts))
check("the report note is kept as text", "AcoustID error" in collected.texts[0] if collected.texts else False)
check("the job log exists", log_of(7).is_file())
log_text = log_of(7).read_text(encoding="utf-8") if log_of(7).is_file() else ""
check("the log line names the track", "[Track A]" in log_text, log_text[:120])
check("the log line has the warning", "AcoustID error" in log_text)

# ============================================================ 3. the key is hidden
print("3. secrets")
check("the key is absent from the log", KEY not in log_text, "the key was written to the log")
check("the key is absent from the report note", all(KEY not in t for t in collected.texts))
check("the key is replaced by [hidden] in the log", "[hidden]" in log_text)

# ============================================================ 4. control codes
print("4. control codes")
with job_notes.job_scope(7, "") as collected:
    job_notes.note("  [sidecar] bad\x1b[2J text\x07 with\nnewline")
log_text = log_of(7).read_text(encoding="utf-8")
check("no escape character reaches the log", "\x1b" not in log_text)
check("no bell character reaches the log", "\x07" not in log_text)
check("no newline is injected into a log line", log_text.count("\n") == 2, repr(log_text[-200:]))
check("no escape character reaches the report note", all("\x1b" not in t for t in collected.texts))

# ============================================================ 5. privacy of the log
print("5. private log files")
mode = stat.S_IMODE(os.stat(log_of(7)).st_mode)
check("the log is 0600", mode == 0o600, oct(mode))
target = ROOT / "victim.txt"
target.write_text("keep me\n")
link = log_of(8)
os.symlink(target, link)
with job_notes.job_scope(8, "") as collected:
    job_notes.note("  [sidecar] a warning for a linked log")
check("a symlinked log is not written through", target.read_text() == "keep me\n")
check("a symlinked log is reported in the report", any("not written" in t for t in collected.texts), repr(collected.texts))
link.unlink()

# ============================================================ 6. size cap
print("6. log size cap")
big = log_of(9)
big.write_bytes(b"x" * (constants._DL_LOG_MAX_BYTES + 1))
size_before = big.stat().st_size
with job_notes.job_scope(9, "") as collected:
    job_notes.note("  [sidecar] one more")
check("a full log does not grow", big.stat().st_size == size_before)
check("a full log says so in the report", any("size limit" in t for t in collected.texts), repr(collected.texts))
big.unlink()

# ============================================================ 7. note count cap
print("7. notes per job")
with job_notes.job_scope(10, "") as collected:
    for n in range(25):
        job_notes.note(f"  [sidecar] note {n}")
taken = collected.take()
check("a job keeps at most 20 notes in its report", len(collected.texts) == constants._DL_NOTES_PER_JOB,
      str(len(collected.texts)))
check("the rest are counted, not lost", taken[-1] == "5 more note(s) are in the job log", repr(taken[-1:]))
check("every note is still in the log", log_of(10).read_text().count("[sidecar] note ") == 25)

# ============================================================ 8. nested scopes
print("8. nested scopes")
with job_notes.job_scope(11, "") as outer:
    with job_notes.job_scope(12, "") as inner:
        job_notes.note("  [sidecar] inner")
    job_notes.note("  [sidecar] outer again")
check("the inner scope gets its own note", len(inner.texts) == 1)
check("the outer scope is back after the inner one", outer.texts == ["[sidecar] outer again"], repr(outer.texts))

# ============================================================ 9. 48-hour expiry
print("9. 48-hour expiry")
old_log = log_of(20)
old_log.write_text("2026-01-01 00:00:00 old\n")
os.utime(old_log, (time.time() - LIFETIME - 3600, time.time() - LIFETIME - 3600))
fresh_log = log_of(21)
fresh_log.write_text("2026-11-26 08:00:00 fresh\n")
other = DIR / "notes-other.txt"
other.write_text("not ours to delete\n")
os.utime(other, (time.time() - 10 * LIFETIME, time.time() - 10 * LIFETIME))
removed = job_notes.prune_old_logs()
check("prune deletes a log older than 48 hours", not old_log.exists())
check("prune keeps a fresh log", fresh_log.exists())
check("prune leaves files that are not job logs alone", other.exists())
check("prune reports how many it deleted", removed == 1, str(removed))
os.utime(fresh_log, (time.time() - LIFETIME - 60, time.time() - LIFETIME - 60))
try:
    job_notes.read_job_log(21)
    check("read_job_log refuses an expired log", False, "it returned text")
except constants.YTMusicWrapperError as exc:
    check("read_job_log refuses an expired log", "older than 48 hours" in str(exc), str(exc))
check("read_job_log deletes the expired log it refused", not fresh_log.exists())
fresh_log.write_text("2026-11-26 08:00:00 [Track] hello\n")
check("read_job_log returns a fresh log", "hello" in job_notes.read_job_log(21))
try:
    job_notes.read_job_log(99)
    check("read_job_log names a job with no log", False)
except constants.YTMusicWrapperError as exc:
    check("read_job_log names a job with no log", "has no log" in str(exc), str(exc))

now = int(time.time())
report_entry = {"job": 30, "label": "song", "tracks": 1, "ok": 0, "parked": 0, "answered": 0, "auto": 0,
                "when": now,
                "notes": [{"when": now - LIFETIME - 3600, "text": "an old warning"},
                          {"when": now, "text": "a new warning"}],
                "failed": [{"title": "old", "error": "old failure", "when": now - LIFETIME - 3600},
                           {"title": "new", "error": "new failure", "when": now}]}
downloader_client._save_report(report_entry)
reports = downloader_client._load_reports()
job30 = next((r for r in reports if r["job"] == 30), None)
check("an expired note is hidden from the report", job30 is not None and job30["notes"] == ["a new warning"],
      repr(job30 and job30["notes"]))
check("an expired failure is hidden from the report",
      job30 is not None and [f["error"] for f in job30["failed"]] == ["new failure"])
saved = json.loads((DIR / constants._DL_REPORTS_NAME).read_text())
saved30 = next(r for r in saved if r["job"] == 30)
check("a save drops the expired note from the file too",
      [n["text"] for n in saved30["notes"]] == ["a new warning"], repr(saved30["notes"]))

# ============================================================ 10. older reports
print("10. reports saved by an older version")
legacy = [{"job": 40, "label": "song", "tracks": 1, "ok": 1, "parked": 0, "answered": 0, "auto": 0,
           "when": now, "notes": ["an old-format note"], "failed": [{"title": "t", "error": "e"}]},
          {"job": 41, "label": "song", "tracks": 1, "ok": 1, "parked": 0, "answered": 0, "auto": 0,
           "when": now - LIFETIME - 60, "notes": ["expired old-format note"], "failed": []}]
(DIR / constants._DL_REPORTS_NAME).write_text(json.dumps(legacy))
reports = downloader_client._load_reports()
by_job = {r["job"]: r for r in reports}
check("an old-format note still reads", by_job.get(40, {}).get("notes") == ["an old-format note"],
      repr(by_job.get(40, {}).get("notes")))
check("an old-format note of an expired report is hidden", 41 not in by_job or by_job[41]["notes"] == [])

# ============================================================ 11. AcoustID warnings
print("11. the AcoustID tag check routes its warnings")


class _NoBackend(Exception):
    """Stands in for pyacoustid's NoBackendError."""


class _FakeAcoustid:
    """Stands in for the pyacoustid module: no fingerprint program is installed."""
    NoBackendError = _NoBackend
    FingerprintGenerationError = type("FingerprintGenerationError", (Exception,), {})
    WebServiceError = type("WebServiceError", (Exception,), {})

    @staticmethod
    def fingerprint_file(_path):
        """Raise as a missing fingerprint program would."""
        raise _FakeAcoustid.NoBackendError("no backend")


saved_acoustid, saved_harden = tagging._acoustid, tagging._harden_acoustid
tagging._acoustid = lambda: _FakeAcoustid
tagging._harden_acoustid = lambda: True
try:
    with job_notes.job_scope(50, "") as collected:
        result = tagging._sidecar_fingerprint_lookup(ROOT / "x.m4a", "a" * 32)
    check("a missing fingerprint program gives no match", result is None)
    check("the missing program is reported in the job's report",
          any("Chromaprint not found" in t for t in collected.texts), repr(collected.texts))
    check("the missing program is in the job's log", "Chromaprint not found" in log_of(50).read_text())
finally:
    tagging._acoustid, tagging._harden_acoustid = saved_acoustid, saved_harden

# ============================================================ 12. the command
print("12. download --log")
parser = cli._build_parser()
args = parser.parse_args(["download", "--log", "3"])
check("--log parses a job number", getattr(args, "job_log", None) == 3, repr(getattr(args, "job_log", None)))
for bad in ("0", "-2", "abc", str(constants._DL_NUMBER_MAX + 1)):
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(["download", "--log", bad])
        check(f"--log rejects {bad!r}", False)
    except SystemExit:
        check(f"--log rejects {bad!r}", True)

print()
if fails:
    print(f"{len(fails)} FAILED: " + ", ".join(fails))
    sys.exit(1)
print("all passed")
