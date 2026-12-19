"""ytmusic_cli/job_notes.py: warnings from background download jobs, kept 48 hours (section 8b).

A background job has no terminal, so a warning printed while it works used to
be thrown away. note() keeps each warning two ways: a short copy in the job's
report (shown by `download --status` and the Downloads page) and the full text
in the job's own log file (`download --log JOB`). Outside a job, note() prints
to the terminal exactly as before.

Files: one 0600 log per job in the private state folder, named job-N.log.
Logs and report notes older than _DL_NOTE_LIFETIME are deleted or hidden.
Overview: Beginner Guide, chapter "ytmusic_cli/job_notes.py".
"""

import contextlib
import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Iterator, Optional

from .constants import (
    YTMusicWrapperError, _DL_LOG_MAX_BYTES, _DL_LOG_PREFIX, _DL_LOG_SUFFIX,
    _DL_NOTE_LIFETIME, _DL_NOTES_PER_JOB,
)
from .hardening import _clamp_text, _private_state_dir, _read_small_file, _trace, redact_secrets

_SHORT_NOTE_MAX = 300      # characters of a note kept in the report
_LOG_LINE_MAX = 2000       # characters of one line in the job log
_HIDDEN = "[hidden]"       # what replaces a secret in a note

# Per thread: (job number, track title, collector) while a job runs on it, else absent.
_local = threading.local()


class JobNotes:
    """The short notes one track (or one answered question) of a job produced.

    Holds at most _DL_NOTES_PER_JOB texts; later ones are counted and
    reported as "more notes in the job log", so a report stays small.
    Called by: job_scope(), note().
    """

    def __init__(self) -> None:
        """Start an empty collector.

        Called by: job_scope().
        """
        self.texts: list[str] = []
        self.dropped = 0

    def add(self, text: str) -> None:
        """Keep one short note (or count it as dropped when the list is full).

        Called by: note().
        """
        if len(self.texts) < _DL_NOTES_PER_JOB:
            self.texts.append(text)
        else:
            self.dropped += 1

    def take(self) -> list[str]:
        """The notes to save in the report, plus a line counting any dropped ones.

        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question(), UploadQueue._take().
        """
        out = list(self.texts)
        if self.dropped:
            out.append(f"{self.dropped} more note(s) are in the job log")
        return out


@contextlib.contextmanager
def job_scope(job_id: int, track: str = "") -> Iterator[JobNotes]:
    """Send note() calls made in this block, on this thread, to job `job_id`.

    Yields the JobNotes collector; the caller saves collector.take() in the
    job's report. Restores whatever scope was active before, even on error.
    Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question(), UploadQueue._run_job(),
    UploadQueue._upload_one().
    """
    previous = getattr(_local, "job", None)
    collector = JobNotes()
    _local.job = (int(job_id), _clamp_text(track, 120), collector)
    try:
        yield collector
    finally:
        _local.job = previous


def note(text: str, *, secrets: tuple[str, ...] = ()) -> None:
    """Report one warning: to the terminal, or to the running job's report and log.

    `secrets` are exact strings (such as an AcoustID key) replaced by
    [hidden] before anything is stored; then hardening.redact_secrets() hides
    every registered secret and anything secret-shaped (tokens, cookie and
    Authorization headers, secret URL parameters). A job note that cannot reach its log
    file says why, in the report, so the loss is never silent.
    Called by: tagging._sidecar_fingerprint_lookup(), download._check_tags_with_acoustid().
    """
    redacted = text
    for secret in secrets:
        if len(secret) >= 4:
            redacted = redacted.replace(secret, _HIDDEN)
    redacted = redact_secrets(redacted)
    current = getattr(_local, "job", None)
    if current is None:
        print(redacted, file=sys.stderr)          # no job running: the terminal, with secrets hidden too
        return
    job_id, track, collector = current
    line = _clamp_text(redacted, _LOG_LINE_MAX)
    if not line:
        return
    problem = _append_log(job_id, track, line)
    collector.add(_clamp_text(line, _SHORT_NOTE_MAX))
    if problem:
        collector.add(f"the full job log was not written: {problem}")


def _log_path(job_id: int) -> Optional[Path]:
    """Path of job `job_id`'s log in the private state folder; None when there is no such folder.

    Called by: _append_log(), read_job_log().
    """
    base = _private_state_dir()
    if base is None:
        return None
    return base / f"{_DL_LOG_PREFIX}{int(job_id)}{_DL_LOG_SUFFIX}"


def _append_log(job_id: int, track: str, line: str) -> Optional[str]:
    """Add one timestamped line to the job's log; return None, or why it could not be written.

    The file is opened without following links, must be a regular file owned
    by us, is kept 0600, and stops growing at _DL_LOG_MAX_BYTES.
    Called by: note().
    """
    path = _log_path(job_id)
    if path is None:
        return "there is no private folder"
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    label = f" [{track}]" if track else ""
    record = memoryview(f"{stamp}{label} {line}\n".encode("utf-8"))
    flags = (os.O_WRONLY | os.O_CREAT | os.O_APPEND
             | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        return f"could not open it ({type(exc).__name__})"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return "the log file is not a private file of yours"
        if st.st_mode & 0o077:
            os.fchmod(fd, 0o600)
        if st.st_size >= _DL_LOG_MAX_BYTES:
            return "the log has reached its size limit"
        while record:
            written = os.write(fd, record)
            record = record[written:]
        return None
    except OSError as exc:
        return f"could not write it ({type(exc).__name__})"
    finally:
        os.close(fd)


def prune_old_logs(now: Optional[float] = None) -> int:
    """Delete every job log not written for _DL_NOTE_LIFETIME; return how many were deleted.

    Only regular files named job-N.log are touched; links and other files
    are left alone. A file that cannot be deleted is traced (YTMUSIC_TRACE=1)
    and tried again at the next pruning.
    Called by: _downloader_main(), DownloaderSession._report_batch(), read_job_log(),
    DownloaderSession._report_upload().
    """
    base = _private_state_dir()
    if base is None:
        return 0
    cutoff = (time.time() if now is None else now) - _DL_NOTE_LIFETIME
    removed = 0
    try:
        entries = list(base.iterdir())
    except OSError as exc:
        _trace("prune_old_logs", f"could not list the folder ({type(exc).__name__})")
        return 0
    for entry in entries:
        name = entry.name
        if not (name.startswith(_DL_LOG_PREFIX) and name.endswith(_DL_LOG_SUFFIX)):
            continue
        try:
            st = os.lstat(entry)
            if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                os.unlink(entry)
                removed += 1
        except OSError as exc:
            _trace("prune_old_logs", f"could not delete {name} ({type(exc).__name__})")
    return removed


def read_job_log(job_id: int) -> str:
    """The text of job `job_id`'s log. Raises YTMusicWrapperError when there is none or it has expired.

    A log older than 48 hours is deleted here as well and reported as expired.
    The text was cleaned when it was written (no terminal control codes).
    Called by: _cmd_download_log() (commands_download), services.download_job_log() (the window's job log).
    """
    path = _log_path(job_id)
    if path is None:
        raise YTMusicWrapperError("There is no private folder, so there are no job logs. Run the job with --wait.")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise YTMusicWrapperError(
            f"Job {job_id} has no log: it had no warnings, or its log is older than 48 hours.") from None
    except OSError as exc:
        raise YTMusicWrapperError(f"Job {job_id}'s log cannot be read ({type(exc).__name__}).") from None
    if time.time() - st.st_mtime > _DL_NOTE_LIFETIME:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise YTMusicWrapperError(f"Job {job_id}'s log is older than 48 hours and has been deleted.")
    data = _read_small_file(path, _DL_LOG_MAX_BYTES + 4096, require_owner=True)
    if data is None:
        raise YTMusicWrapperError(f"Job {job_id}'s log could not be read safely (it is not a private file of yours).")
    prune_old_logs()
    return data.decode("utf-8", "replace")
