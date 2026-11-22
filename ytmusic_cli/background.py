"""ytmusic_cli/background.py: the background downloader.

The separate session process, download threads 1 to 3, one queue entry per
track, parked questions, the two banners and the desktop notice.

Sections in this file (same numbers as in 12.2.1):
    8b. BACKGROUND DOWNLOADER (threads, queues, parked questions, banner)
"""


import contextlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _ALBUMFILL_TEXT, _ATTENTION_TEXT, _CONTROL_RE, _DL_ALBUMFILL_NAME, _DL_ATTENTION_NAME,
    _DL_IDLE_EXIT, _DL_MAX_QUESTIONS, _DL_MAX_REPORTS, _DL_MAX_TRACKS, _DL_MAX_WAITING,
    _DL_NORMAL_THREADS, _DL_NUMBER_MAX, _DL_QUESTION_MAX_AGE, _DL_READ_TIMEOUT,
    _DL_REPORTS_NAME, _DL_REQUEST_MAX, _DL_SOCKET_NAME, _DL_SOCKET_PATH_MAX,
    _DL_START_LOCK_NAME, _DL_START_WAIT, _DL_STOP_WAIT, _DL_TRACE_NAME, _entry_script,
    _MAX_INPUT, _TRUSTED_NOTIFY, AUDIO_FORMATS, DOWNLOAD_KINDS, FALLBACK_ALBUM,
    FALLBACK_ARTIST, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _env_flag, _is_valid_id, _new_staging_dir, _peer_credentials_ok,
    _private_state_dir, _read_small_file, _resolve_tool, _safe_json_load, _set_trace_file,
    _trace, song_url,
)
from .storage import _file_lock, _true_category, LibraryIndex
from .cookie_files import _atomic_write_private
from .keyring_logins import _is_unlocked_copy
from .download import _download_track_safely, _retag_existing, Question, TrackTask


# ============================================================================
# 8b. BACKGROUND DOWNLOADER (threads, queues, parked questions, banner)
# ============================================================================
#
# WHY IT IS A SEPARATE PROCESS
#   A command that exits takes its threads with it. So the first `download`
#   starts a small helper (this same file, run as `_downloader`, the way the
#   look-ahead helper in section 10 is started): the SESSION. Every later
#   `download` talks to it over a private socket and returns at once.
#
# THE THREE DOWNLOAD THREADS (inside the session)
#   thread 1, thread 2   normal downloads. Each owns a first-in-first-out
#                        queue. A `download` command (a song, an album or a
#                        playlist) is split into ONE QUEUE ENTRY PER TRACK, so
#                        the tracks of one album may download on both threads.
#   thread 3             the question queue. A track that needs YOUR answer
#                        (already in the library, a sign-in error, AcoustID
#                        tags that differ) is "parked": thread 1 or 2 puts it
#                        at the END of thread 3's queue and goes on with its
#                        next track. Thread 3 takes the first ANSWERED
#                        question in its queue, skipping unanswered ones.
#
# WHERE A NEW TRACK GOES (DownloaderSession._pick_thread_locked)
#   Each track of a new command, in order, goes to:
#   1. Thread 1, if it is idle (nothing running, nothing waiting).
#   2. Else thread 2, if it is idle.
#   3. Else the end of whichever of the two queues has fewer tracks waiting.
#   4. If both queues are the same length the track is HELD, in order, and
#      placed as soon as one queue becomes shorter. The command that sent
#      it does not wait: it returns at once.
#
# ALBUM LENGTH CHECK (_album_check_note)
#   `download --kind album` sends the track count YouTube Music lists for the
#   album. The session compares it with the tracks it was given, tells the
#   command (shown in the "Queued" message) and saves the result in the
#   report. It cannot find missing tracks itself: that is --album-fill's job,
#   done in your terminal before anything is queued.
#
# TELLING YOU (all of it is fixed text, never a title, path or link)
#   - The first parked question writes a read-only file in your private
#     state folder (_notice_set). Every command you run afterwards
#     prints the sentence in _ATTENTION_TEXT on stderr (the "banner",
#     _show_notice_banners) until every question is answered.
#   - A second banner (_ALBUMFILL_TEXT) is set by _complete_album() when an
#     album has missing tracks and nothing could ask you how to fill them (no
#     terminal, or --yes). It is shown once, on the next command.
#   - It also sends ONE desktop notification (_desktop_notice) per batch of
#     questions, if a desktop session and notify-send are available.
#   - `download --status` lists the questions and asks them in a terminal.
#
# FILES (in <runtime>/ytmusic-cli, see "WHERE THE TOOL KEEPS FILES")
#   downloader.sock, downloader.lock, download-attention,
#   download-albumfill, download-reports.json, downloader.trace (only with YTMUSIC_TRACE=1)

# What each kind of question offers: (answer word, text shown to you).
_QUESTION_CHOICES: dict[str, tuple[tuple[str, str], ...]] = {
    "exists": (("replace", "Replace the track"), ("retag", "Re-tag only"),
               ("skip", "Do nothing")),
    "login": (("login", "Retry with your browser login"),
              ("nologin", "Do not use it (the track stays undownloaded)")),
    "tags": (("keep", "Keep YouTube's tags"), ("acoustid", "Use AcoustID's tags")),
    # Made only when a SAVED answer was tried and did not work (see
    # DownloaderSession._resolve_question). It always waits for you.
    "failed": (("retry", "Try the same answer again"), ("drop", "Give up on this track")),
}


def _question_signature(question: "Question") -> Optional[str]:
    """A short key that is the same for questions about the SAME problem, else None.

    "exists" and "tags" questions are one problem each; a "login" question
    also needs the same reason (age check, 403 ...), because a login may fix
    one and not the other. A "failed" question has no key: it always waits
    for your own answer, so a saved answer is never applied to it.
    Called by: DownloaderSession.answer_question(),
    DownloaderSession._apply_saved_answers_locked(), DownloaderSession.status().
    """
    if question.kind == "failed":
        return None
    if question.kind == "login":
        return "login:" + _clamp_text(str(question.detail.get("reason") or ""), 120)
    return question.kind

# The types a TrackTask must have when it arrives over the socket.
_TASK_FIELD_TYPES: dict[str, type] = {
    "video_id": str, "url": str, "title": str, "artist": str, "album": str,
    "number": int, "total": int, "audio_format": str, "keep_video": bool,
    "library_root": str, "skip_existing": bool, "verify_sidecar": bool,
}
_TASK_OPTIONAL_TYPES: dict[str, type] = {
    "track_number": int, "track_total": int, "cookie_source": str,
}


def _dl_file(name: str) -> Path:
    """Path of one of the downloader's small files, in the private state folder.

    Raises YTMusicWrapperError when there is no private folder; the
    background downloader cannot run then, and `download --wait` still can.
    Called by: _dl_connect(), _dl_start_session(), _notice_set(),
    _notice_active(), _save_report(), _load_reports(), _downloader_main().
    """
    base = _private_state_dir()
    if base is None:
        raise YTMusicWrapperError(
            "There is no private folder for the background downloader "
            "($XDG_RUNTIME_DIR or ~/.cache). Run the same command with --wait."
        )
    return base / name


def _task_from_dict(data: Any) -> TrackTask:
    """Check one track sent over the socket and turn it into a TrackTask.

    Every field must have the right type, numbers must be in a sensible
    range, the video ID must look like YouTube's and the link must be
    exactly the one song_url() makes from it, so no other address can be
    slipped in. The library folder is checked once per job, by
    _batch_from_request(). Raises YTMusicWrapperError for anything else.
    Called by: _batch_from_request().
    """
    if not isinstance(data, dict):
        raise YTMusicWrapperError("a track in the request is not an object")
    values: dict[str, Any] = {}
    for key, wanted in _TASK_FIELD_TYPES.items():
        value = data.get(key)
        if type(value) is not wanted:
            raise YTMusicWrapperError(f"track field {key!r} has the wrong type")
        values[key] = value
    for key, wanted in _TASK_OPTIONAL_TYPES.items():
        value = data.get(key)
        if value is not None and type(value) is not wanted:
            raise YTMusicWrapperError(f"track field {key!r} has the wrong type")
        values[key] = value
    for key in ("number", "total", "track_number", "track_total"):
        if values[key] is not None and not 0 <= values[key] <= _DL_NUMBER_MAX:
            raise YTMusicWrapperError(f"track field {key!r} is out of range")
    if not _is_valid_id(values["video_id"]):
        raise YTMusicWrapperError("a track has an invalid video ID")
    if values["url"] != song_url(values["video_id"]):
        raise YTMusicWrapperError("a track's link does not match its video ID")
    if values["audio_format"] not in AUDIO_FORMATS:
        raise YTMusicWrapperError("a track has an unknown audio format")
    for key in ("title", "artist", "album"):
        values[key] = _clamp_text(values[key])
    source = values["cookie_source"]
    if source is not None and (len(source) > _MAX_INPUT or _CONTROL_RE.search(source)):
        raise YTMusicWrapperError("a track has an invalid login source")
    return TrackTask(**values)


# ---- the banner file, the desktop notice and the reports -------------------

# The two banners: kind -> (file name, fixed sentence).
_NOTICES: dict[str, tuple[str, str]] = {
    "questions": (_DL_ATTENTION_NAME, _ATTENTION_TEXT),
    "albumfill": (_DL_ALBUMFILL_NAME, _ALBUMFILL_TEXT),
}


def _notice_set(kind: str, on: bool) -> None:
    """Switch one banner ("questions" or "albumfill") on or off.

    ON writes its fixed sentence to a file in the private state folder
    (0700) and makes it read-only (0400); the write is atomic and happens
    under a file lock. OFF deletes the file.
    Called by: DownloaderSession._sync_attention(), _downloader_main(),
    _cmd_download_status(), _show_notice_banners(), _complete_album().
    """
    name, text = _NOTICES[kind]
    path = _dl_file(name)
    with _file_lock(path.with_name(path.name + ".lock")):
        if not on:
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
            return
        _atomic_write_private(path, (text + "\n").encode("utf-8"))
        with contextlib.suppress(OSError):
            path.chmod(0o400)


def _notice_active(kind: str) -> bool:
    """True when the banner's file exists, is ours, and holds exactly its fixed sentence.

    Anything else in that file (a damaged or planted file) is ignored, so
    a banner can never print text that did not come from this program.
    Called by: _show_notice_banners(), _cmd_download_status().
    """
    name, text = _NOTICES[kind]
    try:
        path = _dl_file(name)
    except YTMusicWrapperError:
        return False
    return _read_small_file(path, 1024, require_owner=True) == (text + "\n").encode("utf-8")


def _show_notice_banners() -> None:
    """Print the banners that are on, on stderr.

    "questions" (a download question is waiting) stays on until every
    question is answered. "albumfill" (an album needs --album-fill) is shown
    ONCE and then cleared.
    Called by: main(), for every command except help and `download --status`.
    """
    for kind, (_name, text) in _NOTICES.items():
        if not _notice_active(kind):
            continue
        print("\n" + text + "\n", file=sys.stderr)
        _trace("_show_notice_banners", f"the {kind} banner was shown")
        if kind == "albumfill":
            with contextlib.suppress(YTMusicWrapperError):
                _notice_set("albumfill", False)


def _desktop_notice() -> None:
    """Show ONE desktop notification with the fixed sentence, when that is possible.

    Safeguards: it is skipped unless a desktop session is reachable
    (DISPLAY, WAYLAND_DISPLAY or DBUS_SESSION_BUS_ADDRESS is set); notify-send
    is run only from a trusted place (_resolve_tool) and only with a fixed
    list of arguments, never through a shell; it gets 5 seconds; and any
    failure is ignored. Who calls it once per batch: _sync_attention().
    Called by: DownloaderSession._sync_attention().
    """
    if not any(os.environ.get(name) for name in
               ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")):
        _trace("_desktop_notice", "no desktop session here: no notification")
        return
    try:
        tool = _resolve_tool("notify-send", _TRUSTED_NOTIFY)
    except YTMusicWrapperError:
        _trace("_desktop_notice", "notify-send is not installed in a trusted place: no notification")
        return
    try:
        subprocess.run(
            [tool, "--app-name=YTMusic CLI", "--expire-time=20000",
             "YouTube Music downloads", _ATTENTION_TEXT],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5.0, check=False, shell=False,
        )
        _trace("_desktop_notice", "notification sent")
    except (OSError, subprocess.TimeoutExpired):
        _trace("_desktop_notice", "notify-send failed: no notification")


def _load_reports() -> list[dict[str, Any]]:
    """Read the saved job reports, oldest first (one report per job).

    An empty list when there are none or the file is damaged. Each report is
    rebuilt field by field (whole numbers, cleaned short texts), so a
    damaged or hand-edited file can never put odd values or terminal
    control codes on your screen.
        job, label        job number and kind (song, album, playlist)
        tracks, ok        tracks in the job, tracks downloaded
        failed            [{title, error}] for each track that did not work
        parked            questions of this job still waiting
        answered, auto    questions answered by you / by a saved answer
        notes             e.g. the album length check when tracks are missing
    Called by: _save_report(), _cmd_download_status(), DownloaderSession.__init__().
    """
    try:
        path = _dl_file(_DL_REPORTS_NAME)
    except YTMusicWrapperError:
        return []
    raw = _safe_json_load(path)
    if not isinstance(raw, list):
        return []
    whole = lambda value: value if type(value) is int and value >= 0 else 0
    signed = lambda value: value if type(value) is int else 0
    listed = lambda value: value if isinstance(value, list) else []
    reports: list[dict[str, Any]] = []
    for r in raw[-_DL_MAX_REPORTS:]:
        if not isinstance(r, dict):
            continue
        failed = [f for f in listed(r.get("failed")) if isinstance(f, dict)]
        reports.append({
            "job": whole(r.get("job")), "label": _clamp_text(str(r.get("label") or ""), 30),
            "tracks": whole(r.get("tracks")), "ok": whole(r.get("ok")),
            "parked": signed(r.get("parked")), "when": whole(r.get("when")),
            "answered": whole(r.get("answered")), "auto": whole(r.get("auto")),
            "notes": [_clamp_text(str(n), 300) for n in listed(r.get("notes"))
                      if isinstance(n, str)][:10],
            "failed": [{"title": _clamp_text(str(f.get("title") or ""), 120),
                        "error": _clamp_text(str(f.get("error") or ""), 300)}
                       for f in failed][:_DL_MAX_TRACKS],
        })
    return reports


def _save_report(entry: dict[str, Any]) -> None:
    """Add results to the job's report, keeping the newest _DL_MAX_REPORTS jobs.

    There is ONE report per job: an answered question adds its result to
    the report of the job it came from (numbers are added up, failures and
    notes appended), and that report moves to the end as the newest. It may
    arrive before the job's own report; the sums come out the same.
    Called by: DownloaderSession._report().
    """
    with contextlib.suppress(YTMusicWrapperError, OSError):
        path = _dl_file(_DL_REPORTS_NAME)
        with _file_lock(path.with_name(path.name + ".lock")):
            reports = _load_reports()
            old = next((r for r in reports if r["job"] == entry["job"]), None)
            if old is not None:
                reports.remove(old)
                for key in ("tracks", "ok", "parked", "answered", "auto"):
                    entry[key] = old[key] + entry[key]
                entry["label"] = entry["label"] or old["label"]
                entry["notes"] = old["notes"] + entry["notes"]
                entry["failed"] = old["failed"] + entry["failed"]
            reports = (reports + [entry])[-_DL_MAX_REPORTS:]
            _atomic_write_private(path, json.dumps(reports).encode("utf-8"))


# ---- talking to the session -------------------------------------------------

def _dl_read_line(sock: socket.socket) -> bytes:
    """Read one newline-ended message from a socket.

    Limits: at most _DL_REQUEST_MAX bytes, and _DL_READ_TIMEOUT seconds in
    total, so a client that sends a byte now and then cannot hold the
    downloader up forever. (The socket's own timeout covers each single read.)
    Called by: _dl_request(), DownloaderSession._handle().
    """
    data = bytearray()                      # grows in place: no copy per chunk
    deadline = time.monotonic() + _DL_READ_TIMEOUT
    while b"\n" not in data:
        if time.monotonic() > deadline:
            raise YTMusicWrapperError("message took too long to arrive")
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
        if len(data) > _DL_REQUEST_MAX:
            raise YTMusicWrapperError("message too large")
    return bytes(data)


def _dl_connect() -> Optional[socket.socket]:
    """Connect to the running downloader session, or return None if there is none.

    The socket file must be a socket owned by you, and (on Linux) the
    process answering must run as you.
    Called by: _dl_request(), _dl_start_session(), _downloader_main().
    """
    try:
        path = _dl_file(_DL_SOCKET_NAME)
        st = path.lstat()
    except (YTMusicWrapperError, OSError):
        return None
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(5.0)
    try:
        sock.connect(str(path))
    except OSError:
        sock.close()
        return None
    if not _peer_credentials_ok(sock):
        sock.close()
        return None
    return sock


def _dl_start_session() -> Optional[socket.socket]:
    """Start the downloader session and return a connection to it (None if it would not start).

    Only one copy of the tool does this at a time (a file lock): two
    commands started together make ONE session, and the second reuses it.
    Called by: _dl_request().
    """
    lock_path = _dl_file(_DL_START_LOCK_NAME)
    if len(str(lock_path.with_name(_DL_SOCKET_NAME))) > _DL_SOCKET_PATH_MAX:
        _trace("_dl_start_session", "the socket path would be too long: not starting")
        return None
    with _file_lock(lock_path):
        sock = _dl_connect()
        if sock is not None:
            return sock
        _trace("_dl_start_session", "no session is running: starting one")
        try:
            subprocess.Popen(
                [sys.executable, str(_entry_script()), "_downloader"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, cwd=str(lock_path.parent),
                start_new_session=True, close_fds=True,
            )
        except OSError:
            _trace("_dl_start_session", "the session could not be started")
            return None
        deadline = time.monotonic() + _DL_START_WAIT
        while time.monotonic() < deadline:
            sock = _dl_connect()
            if sock is not None:
                return sock
            time.sleep(0.1)
    _trace("_dl_start_session", "the session did not answer in time")
    return None


def _dl_request(payload: dict[str, Any], *, start: bool) -> Optional[dict[str, Any]]:
    """Send one request to the session and return its reply.

    Returns None when no session is running (and start is False, or one
    could not be started). start=True starts a session first.
    Called by: _queue_download(), _cmd_download_status(),
    _ask_waiting_questions(), _cmd_download_stop().
    """
    sock = _dl_connect()
    if sock is None and start:
        sock = _dl_start_session()
    if sock is None:
        return None
    try:
        sock.sendall(json.dumps(payload).encode("utf-8") + b"\n")
        raw = _dl_read_line(sock)
    except OSError as exc:
        raise YTMusicWrapperError(
            f"The background downloader stopped answering: {exc.strerror or exc}"
        ) from None
    finally:
        sock.close()
    try:
        reply = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        reply = None
    if not isinstance(reply, dict):
        raise YTMusicWrapperError("The background downloader sent an answer that could not be read.")
    return reply


# ---- the session itself -----------------------------------------------------

@dataclass
class _Batch:
    """One `download` command, from the moment the session receives it.

    The command is split into one queue entry per track; the batch counts
    how many of them are finished so one report can be written at the end.
    state: "queued", "running" or "done". expected is the album's track
    count according to YouTube Music (None for a song or playlist).
    Made by: _batch_from_request(). Used by: DownloaderSession.
    """
    id: int
    kind: str
    mode: str
    tasks: list[TrackTask]
    expected: Optional[int] = None
    state: str = "queued"
    done: int = 0
    ok: int = 0
    parked: int = 0
    stopped: bool = False
    failed: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        """How many tracks the command had."""
        return len(self.tasks)


@dataclass
class _ParkedItem:
    """One question waiting on thread 3, with the track it belongs to.

    answer stays None until you answer it with `download --status` (or
    thread 3 fills in a saved answer).
        by_rule        True when the answer came from a saved answer, not from you
        manual         True after a saved answer did not work: saved answers
                       are then never used for it again; it waits for YOU
        retry_question, retry_answer
                       for a "failed" question: what was tried, so "retry"
                       can try the same thing again
    Made by: DownloaderSession._park(). Used by: DownloaderSession.
    """
    id: int
    job_id: int
    task: TrackTask
    question: Question
    created: float = field(default_factory=time.monotonic)   # a clock change cannot expire it early
    answer: Optional[str] = None
    by_rule: bool = False
    manual: bool = False
    retry_question: Optional[Question] = None
    retry_answer: Optional[str] = None


def _album_check_note(kind: str, expected: Optional[int], queued: int) -> Optional[str]:
    """One sentence comparing an album's listed length with the tracks queued, else None.

    Called by: DownloaderSession.add_job(), DownloaderSession._report_batch().
    """
    if kind != "album" or not expected:
        return None
    if queued == expected:
        return f"album length check: all {expected} tracks YouTube Music lists were queued"
    return (f"album length check: YouTube Music lists {expected} tracks but {queued} "
            f"were queued; the other {max(expected - queued, 0)} need --album-fill")


def _batch_from_request(request: dict[str, Any], job_id: int) -> _Batch:
    """Check an "add" request from a `download` command and make the _Batch.

    Called by: DownloaderSession.add_job().
    """
    kind = request.get("kind")
    if kind not in DOWNLOAD_KINDS:
        raise YTMusicWrapperError("unknown download kind")
    mode = request.get("mode")
    if mode not in ("park", "yes"):
        raise YTMusicWrapperError("unknown download mode")
    expected = request.get("expected")
    if expected is not None and (type(expected) is not int or not 1 <= expected <= 10000):
        raise YTMusicWrapperError("the expected album length is not a sensible number")
    raw_tasks = request.get("tasks")
    if not isinstance(raw_tasks, list) or not 1 <= len(raw_tasks) <= _DL_MAX_TRACKS:
        raise YTMusicWrapperError(f"a job needs between 1 and {_DL_MAX_TRACKS} tracks")
    tasks = [_task_from_dict(item) for item in raw_tasks]
    roots = {task.library_root for task in tasks}
    if len(roots) != 1:
        raise YTMusicWrapperError("all tracks in a job must use the same library folder")
    root = Path(roots.pop())
    if not root.is_absolute() or not root.is_dir():
        raise YTMusicWrapperError("the library folder is not an existing absolute path")
    return _Batch(id=job_id, kind=str(kind), mode=str(mode), tasks=tasks, expected=expected)


class DownloaderSession:
    """The background downloader: three threads, their queues, held tracks and questions.

    One lock (self.cond, a threading.Condition) guards every list below, so
    the threads and the socket loop never change them at the same moment.
    Every queue entry is ONE track, written (batch, track).

        queues[0], queues[1]   the queues of download threads 1 and 2
        running[0], running[1] the entry each of them is working on (or None)
        held                   entries that have no thread yet (rule above)
        active_ids             video IDs being downloaded right now, so the
                               same track never downloads twice at once
        batches                the commands that still have tracks to finish
        questions              thread 3's queue, oldest first
        saved_answers          "same problem" key -> the answer you chose to use
                               for every question like it (until the session ends)
        resolving              the question thread 3 is carrying out now

    Made by: _downloader_main().
    """

    def __init__(self) -> None:
        """Set up empty queues. The threads start in start_threads()."""
        self.cond = threading.Condition()
        self.queues: list[list[tuple[_Batch, TrackTask]]] = [[] for _ in range(_DL_NORMAL_THREADS)]
        self.running: list[Optional[tuple[_Batch, TrackTask]]] = [None] * _DL_NORMAL_THREADS
        self.held: list[tuple[_Batch, TrackTask]] = []
        self.batches: dict[int, _Batch] = {}
        self.questions: list[_ParkedItem] = []
        self.resolving: Optional[_ParkedItem] = None
        self.libraries: dict[str, "LibraryIndex"] = {}
        # Job numbers carry on from the saved reports, so "Job 7" is never two different jobs.
        self.next_job = 1 + max((r["job"] for r in _load_reports() if isinstance(r.get("job"), int)), default=0)
        self.next_question = 1
        self.active_ids: set[str] = set()     # video IDs being downloaded right now
        self.saved_answers: dict[str, str] = {}
        self.unlocked: set[str] = set()       # opened-login files handed to this session
        self.stopping = False
        self.banner_on = False                 # is the "questions" banner file on?
        self.idle_since = time.monotonic()
        self.threads: list[threading.Thread] = []

    def start_threads(self) -> None:
        """Start download threads 1 and 2 and the question thread (thread 3).

        Called by: _downloader_main().
        """
        for number in range(1, _DL_NORMAL_THREADS + 1):
            self.threads.append(threading.Thread(
                target=self._normal_thread, args=(number,),
                name=f"download-{number}", daemon=True))
        self.threads.append(threading.Thread(
            target=self._question_thread, name="download-3", daemon=True))
        for thread in self.threads:
            thread.start()

    def wait_for_threads(self, timeout: float) -> None:
        """Wait up to `timeout` seconds in total for the threads to finish.

        Called by: _downloader_main().
        """
        deadline = time.monotonic() + timeout
        for thread in self.threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    # ---- placing tracks -----------------------------------------------------

    def _pick_thread_locked(self) -> Optional[int]:
        """Where the oldest held track should go: 1, 2, or None (keep holding it).

        The rule is in the section header above. "Shorter" counts the
        tracks waiting in a queue, not the one being downloaded. The
        caller holds self.cond.
        Called by: DownloaderSession._dispatch_locked().
        """
        for index in range(_DL_NORMAL_THREADS):
            if self.running[index] is None and not self.queues[index]:
                return index + 1
        lengths = [len(queue) for queue in self.queues]
        if len(set(lengths)) == 1:
            return None
        return lengths.index(min(lengths)) + 1

    def _dispatch_locked(self) -> None:
        """Place held tracks, oldest first, for as long as the rule names a thread.

        Runs whenever a queue may have become shorter. The caller holds self.cond.
        Called by: DownloaderSession.add_job(), DownloaderSession._normal_thread().
        """
        while self.held:
            number = self._pick_thread_locked()
            if number is None:
                _trace("_dispatch_locked", f"{len(self.held)} track(s) held: both queues are equally long")
                return
            entry = self.held.pop(0)
            self.queues[number - 1].append(entry)      # the END of that queue
            _trace("_dispatch_locked",
                   f"track {entry[1].number} of job {entry[0].id} placed on download thread {number}")
            self.cond.notify_all()

    def add_job(self, request: dict[str, Any]) -> dict[str, Any]:
        """Handle an "add" request: check it, split it into one entry per track, place them.

        Called by: DownloaderSession._handle().
        """
        with self.cond:
            if self.stopping:
                return {"ok": False, "error": "the downloader is shutting down; try again in a moment"}
            batch = _batch_from_request(request, self.next_job)
            waiting = len(self.held) + sum(len(queue) for queue in self.queues)
            if waiting + batch.total > _DL_MAX_WAITING:
                return {"ok": False, "error": f"too many tracks are already waiting "
                        f"({waiting}); try again when some have finished"}
            self.next_job += 1
            self.batches[batch.id] = batch
            self.unlocked.update(task.cookie_source for task in batch.tasks
                                 if task.cookie_source and _is_unlocked_copy(task.cookie_source))
            for task in batch.tasks:
                self.held.append((batch, task))
            self._dispatch_locked()
            return {
                "ok": True, "job": batch.id, "tracks": batch.total,
                "placed": [sum(1 for b, _t in queue if b is batch) for queue in self.queues],
                "held": sum(1 for b, _t in self.held if b is batch),
                "album_check": _album_check_note(batch.kind, batch.expected, batch.total),
            }

    # ---- threads 1 and 2 ----------------------------------------------------

    def _normal_thread(self, number: int) -> None:
        """Body of download thread 1 or 2: take the first track in its queue, download it, repeat.

        Called by: DownloaderSession.start_threads() (as a thread).
        """
        index = number - 1
        while True:
            with self.cond:
                while not self.queues[index] and not self.stopping:
                    self.cond.wait()
                if self.stopping:
                    return
                entry = self.queues[index].pop(0)      # first in, first out
                entry[0].state = "running"
                self.running[index] = entry
                self._dispatch_locked()                # this queue just got shorter
            try:
                self._run_entry(number, entry)
            except Exception as exc:                   # never let one track end the thread
                _trace("_normal_thread", f"download thread {number}: unexpected {type(exc).__name__}")
            finally:
                with self.cond:
                    self.running[index] = None
                    self.idle_since = time.monotonic()
                    self._dispatch_locked()            # this thread may be idle now

    def _library_for(self, root: Path) -> "LibraryIndex":
        """The one LibraryIndex the whole session shares for a library folder.

        Sharing it lets two threads see each other's new files at once.
        Called by: DownloaderSession._run_track(), DownloaderSession._apply_tag_answer().
        """
        with self.cond:
            lib = self.libraries.get(str(root))
            if lib is None:
                lib = self.libraries[str(root)] = LibraryIndex(root)
            return lib

    def _run_track(self, task: TrackTask, mode: str,
                   answer: Optional[str] = None) -> tuple[bool, str, Optional[Question]]:
        """Download one track in its own staging folder. Returns (ok, message, question).

        If the same video is already being downloaded by another thread, this
        waits for it first (then the library check sees the finished file),
        so one track is never downloaded twice at the same time.
        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question().
        """
        vid = task.video_id
        with self.cond:
            while vid in self.active_ids and not self.stopping:
                self.cond.wait()
            self.active_ids.add(vid)
        staging: Optional[Path] = None
        try:
            root = Path(task.library_root)
            staging = _new_staging_dir(root)
            _url, ok, msg, question = _download_track_safely(
                task, self._library_for(root), staging, mode=mode, answer=answer)
            return ok, msg, question
        except Exception as exc:                   # e.g. the library folder vanished
            return False, f"could not run: {_clamp_text(str(exc), 200)}", None
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
            with self.cond:
                self.active_ids.discard(vid)
                self.cond.notify_all()

    def _run_entry(self, number: int, entry: tuple[_Batch, TrackTask]) -> None:
        """Download ONE track, or park its question on thread 3, and record the result.

        A track that needs an answer does not hold anything up: it is added
        to the end of thread 3's queue and the thread takes its next track.
        When this was the last track of its command, the report is saved.
        Called by: DownloaderSession._normal_thread().
        """
        batch, task = entry
        title = _clamp_text(task.title, 120)
        _trace("_run_entry", f"download thread {number}: track {task.number} of {task.total} of job {batch.id} started")
        ok, msg, question = self._run_track(task, batch.mode)
        parked = question is not None and self._park(batch.id, task, question)
        with self.cond:
            batch.done += 1
            if parked:
                batch.parked += 1
            elif question is not None:
                batch.failed.append((title, "needed your answer, but the question queue was "
                                            "full or the downloader was stopping; not downloaded"))
            elif ok:
                batch.ok += 1
            else:
                batch.failed.append((title, _clamp_text(msg, 300)))
            complete = self._complete_locked(batch)
        _trace("_run_entry", f"download thread {number}: track {task.number} of job {batch.id} "
               + ("parked" if parked else "ok" if ok and question is None else "failed"))
        if complete:
            self._report_batch(batch)

    def _complete_locked(self, batch: _Batch) -> bool:
        """True exactly once: when every track of the batch is finished, parked or dropped.

        The caller holds self.cond and then calls _report_batch().
        Called by: DownloaderSession._run_entry(), DownloaderSession.stop().
        """
        if batch.state == "done" or batch.done < batch.total:
            return False
        batch.state = "done"
        self.batches.pop(batch.id, None)
        return True

    def _report_batch(self, batch: _Batch) -> None:
        """Save the report of a finished command, with the album length check.

        Called by: DownloaderSession._run_entry(), DownloaderSession.stop().
        """
        notes = []
        check = _album_check_note(batch.kind, batch.expected, batch.total)
        if check and batch.expected != batch.total:    # only worth keeping when tracks are missing
            notes.append(check)
        if batch.stopped:
            notes.append("stopped before every track was downloaded")
        self._report(batch.id, label=batch.kind, tracks=batch.total, ok=batch.ok,
                     failed=batch.failed, parked=batch.parked, notes=notes)
        self._release_unlocked()
        _trace("_report_batch", f"job {batch.id} finished: {batch.ok} ok, "
               f"{len(batch.failed)} failed, {batch.parked} waiting for an answer")

    def _report(self, job_id: int, *, label: str = "", tracks: int = 0, ok: int = 0,
                failed: Optional[list[tuple[str, str]]] = None, parked: int = 0,
                notes: Optional[list[str]] = None, answered: int = 0, auto: int = 0) -> None:
        """Add what a command (or one answered question) did to its job's report.

        The numbers are ADDED to the job's report (_save_report): parked=-1
        means "one question of this job is no longer waiting".
        Called by: DownloaderSession._report_batch(),
        DownloaderSession._resolve_question(),
        DownloaderSession._drop_old_questions_locked().
        """
        _save_report({
            "job": job_id, "label": label, "tracks": tracks, "ok": ok,
            "parked": parked, "notes": notes or [], "answered": answered, "auto": auto,
            "failed": [{"title": title, "error": error} for title, error in failed or []],
            "when": int(time.time()),
        })

    # ---- thread 3: the question queue ----------------------------------------

    def _park(self, job_id: int, task: TrackTask, question: Question, *,
              manual: bool = False, retry: Optional[tuple[Question, str]] = None) -> bool:
        """Add a question to the END of thread 3's queue.

        manual=True marks it as "a saved answer did not work here": saved
        answers are never used for it again. retry is what was tried (for a
        "failed" question). Returns False if the queue is full or the session
        is stopping (a question parked then would be lost when the process
        ends, with its banner on). Then makes sure the banner is on and sends
        the one desktop notice.
        Called by: DownloaderSession._run_entry(), DownloaderSession._resolve_question().
        """
        with self.cond:
            if self.stopping or len(self.questions) >= _DL_MAX_QUESTIONS:
                return False
            item = _ParkedItem(id=self.next_question, job_id=job_id, task=task,
                               question=question, manual=manual)
            if retry is not None:
                item.retry_question, item.retry_answer = retry
            self.next_question += 1
            self.questions.append(item)
            self.cond.notify_all()                 # thread 3 may have a saved answer for it
            _trace("_park", f"question {item.id} ({question.kind}) added to the end of thread 3's queue"
                   + (", waiting for your own answer" if manual else ""))
        self._sync_attention()
        return True

    def _needs_you_locked(self, item: _ParkedItem) -> bool:
        """True when a question waits for YOU: unanswered and not covered by a saved answer.

        A question your saved answer covers is answered by thread 3 as soon
        as it is free, so it does not keep the banner on and is not asked.
        The caller holds self.cond.
        Called by: DownloaderSession._sync_attention(), DownloaderSession.status().
        """
        if item.answer is not None:
            return False
        return item.manual or _question_signature(item.question) not in self.saved_answers

    def _sync_attention(self) -> None:
        """Make the banner file match the questions: on while any question is unanswered.

        Runs only when something changed (a question parked, answered,
        finished or expired), and rewrites the file each time, so a deleted
        or tampered banner file is repaired at the next change. The desktop
        notice is sent only on the change from "nothing waiting" to
        "something waiting", so a batch of questions causes ONE notice. The
        check and the write happen under self.cond, so two threads can never
        leave the file in the wrong state.
        Called by: DownloaderSession._park(), answer_question(), stop(),
        _question_thread(), _drop_old_questions_locked().
        """
        with self.cond:
            waiting = any(self._needs_you_locked(item) for item in self.questions)
            send_notice = waiting and not self.banner_on
            self.banner_on = waiting
            with contextlib.suppress(YTMusicWrapperError, OSError):
                _notice_set("questions", waiting)
        if send_notice:
            _desktop_notice()

    def answer_question(self, item_id: Any, choice: Any, apply_all: Any = False) -> dict[str, Any]:
        """Handle an "answer" request: record the answer so thread 3 can carry on.

        apply_all=True also SAVES the answer for this problem (see
        _question_signature): thread 3 then uses it for every other question
        about the same problem, waiting now or parked later in this session,
        except those marked manual.
        Called by: DownloaderSession._handle().
        """
        if type(item_id) is not int:           # not True/False, which Python treats as 1/0
            return {"ok": False, "error": "a question number is needed"}
        if type(apply_all) is not bool:
            return {"ok": False, "error": "apply_all must be true or false"}
        with self.cond:
            item = next((q for q in self.questions if q.id == item_id), None)
            if item is None:
                return {"ok": False, "error": "no such question (it may have been answered or expired)"}
            allowed = [key for key, _label in _QUESTION_CHOICES.get(item.question.kind, ())]
            if choice not in allowed:
                return {"ok": False, "error": "that is not one of the choices"}
            if item.answer is not None:
                return {"ok": False, "error": "that question is already answered"}
            item.answer = str(choice)
            item.by_rule = False
            _trace("answer_question", f"question {item.id} ({item.question.kind}) answered: {item.answer}")
            key = _question_signature(item.question)
            if apply_all and key is not None:
                self.saved_answers[key] = item.answer
                _trace("answer_question", f"answer {item.answer} saved for every {item.question.kind} question")
            self.cond.notify_all()                 # wake thread 3: it applies saved answers
        self._sync_attention()
        return {"ok": True, "saved": bool(apply_all and key is not None)}

    def _drop_old_questions_locked(self) -> None:
        """Remove questions nobody answered within _DL_QUESTION_MAX_AGE, and say so in the reports.

        The caller holds self.cond.
        Called by: DownloaderSession._next_answered_question().
        """
        now = time.monotonic()
        expired = [item for item in self.questions
                   if item.answer is None and now - item.created > _DL_QUESTION_MAX_AGE]
        for item in expired:
            self.questions.remove(item)
            _trace("_drop_old_questions_locked", f"question {item.id} expired unanswered")
            self._report(item.job_id, parked=-1,
                         failed=[(_clamp_text(item.task.title, 120), "no answer within 6 hours; dropped")])
        if expired:
            self._sync_attention()

    def _next_answered_question(self) -> Optional[_ParkedItem]:
        """Wait for the first ANSWERED question in thread 3's queue and return it.

        Unanswered questions are skipped, not waited for. Returns None
        when the session is stopping.
        Called by: DownloaderSession._question_thread().
        """
        with self.cond:
            while not self.stopping:
                self._drop_old_questions_locked()
                if self._apply_saved_answers_locked():
                    self._sync_attention()
                for item in self.questions:          # oldest first
                    if item.answer is not None:
                        self.resolving = item
                        return item
                self.cond.wait(timeout=30.0)
        return None

    def _apply_saved_answers_locked(self) -> bool:
        """Fill in your saved answer for every unanswered question about the same problem.

        Runs on thread 3. Questions marked manual (a saved answer already
        failed there) are skipped. Returns True if any answer was filled in.
        The caller holds self.cond.
        Called by: DownloaderSession._next_answered_question().
        """
        if not self.saved_answers:
            return False
        filled = False
        for item in self.questions:
            if item.answer is not None or item.manual:
                continue
            key = _question_signature(item.question)
            if key in self.saved_answers:
                item.answer, item.by_rule = self.saved_answers[key], True
                filled = True
                _trace("_apply_saved_answers_locked", f"question {item.id} ({item.question.kind}): "
                       f"your saved answer {item.answer} is used")
        return filled

    def _question_thread(self) -> None:
        """Body of download thread 3: carry out answered questions, oldest first.

        Called by: DownloaderSession.start_threads() (as a thread).
        """
        while True:
            item = self._next_answered_question()
            if item is None:
                return
            try:
                self._resolve_question(item)
            except Exception as exc:                   # never let one question end the thread
                _trace("_question_thread", f"question {item.id}: unexpected {type(exc).__name__}")
            finally:
                with self.cond:
                    if item in self.questions:
                        self.questions.remove(item)
                    self.resolving = None
                    self.idle_since = time.monotonic()
            self._sync_attention()
            self._release_unlocked()

    def _resolve_question(self, item: _ParkedItem) -> None:
        """Carry out one answered question and save the result as a report.

        A "tags" question only re-tags a file already in the library. The
        others run the normal download steps again with the answer. A
        "failed" question either gives up ("drop") or tries the same answer
        again ("retry"). If an answer that thread 3 filled in from your SAVED
        answers does not work (another question comes up, or it fails), the
        track goes back to the end of the queue marked manual.
        Called by: DownloaderSession._question_thread().
        """
        question, task, choice = item.question, item.task, item.answer or ""
        _trace("_resolve_question", f"question {item.id} ({question.kind}): carrying out the answer {choice}"
               + (" (saved answer)" if item.by_rule else ""))
        title = _clamp_text(task.title, 120)
        if question.kind == "failed":
            if choice == "drop" or item.retry_question is None or item.retry_answer is None:
                self._report(item.job_id, parked=-1, answered=1,
                             failed=[(title, "you gave up on this track")])
                return
            question, choice = item.retry_question, item.retry_answer   # try the same thing again
        follow_up: Optional[Question] = None
        try:
            if question.kind == "tags":
                ok, msg = self._apply_tag_answer(task, question.detail, choice)
            else:
                ok, msg, follow_up = self._run_track(task, "park", choice)
        except Exception as exc:                   # still write a report for this question
            ok, msg = False, f"unexpected error: {_clamp_text(str(exc), 200)}"
        if item.by_rule and (follow_up is not None or not ok):
            # A SAVED answer did not work for this track. It goes back to the
            # END of thread 3's queue, marked manual, so no saved answer is
            # tried on it again until you answer it yourself.
            back = follow_up or Question("failed", {"error": _clamp_text(msg, 300)})
            retry = None if follow_up is not None else (question, choice)
            if self._park(item.job_id, task, back, manual=True, retry=retry):
                _trace("_resolve_question", f"question {item.id}: the saved answer did not work; "
                       "back to the end of the queue for your own answer")
                self._report(item.job_id, auto=1)     # still waiting, now for you
                return
        parked_again = follow_up is not None and self._park(item.job_id, task, follow_up)
        failed = [] if ok or parked_again else [(title, _clamp_text(msg, 300))]
        self._report(item.job_id, ok=1 if ok and not parked_again else 0, failed=failed,
                     parked=0 if parked_again else -1,
                     answered=0 if item.by_rule else 1, auto=1 if item.by_rule else 0)

    def _apply_tag_answer(self, task: TrackTask, detail: dict[str, Any],
                          choice: str) -> tuple[bool, str]:
        """Carry out the answer to a "tags" question. Returns (ok, message).

        "keep" changes nothing. "acoustid" re-tags the file with AcoustID's
        artist, album and title (the file must still be inside the library).
        detail is the question's detail (the file and AcoustID's tags).
        Called by: DownloaderSession._resolve_question().
        """
        if choice == "keep":
            return True, "kept YouTube's tags"
        root = Path(task.library_root)
        path = Path(str(detail.get("path") or ""))
        try:
            path.resolve(strict=True).relative_to(root.resolve(strict=True))
        except (OSError, ValueError, RuntimeError):
            return False, "the file is no longer inside the library"
        artist = _true_category(str(detail.get("artist") or ""), _true_category(task.artist, FALLBACK_ARTIST))
        album = _true_category(str(detail.get("album") or ""), _true_category(task.album, FALLBACK_ALBUM))
        title = _true_category(str(detail.get("title") or ""), _true_category(task.title, task.video_id))
        ok, msg = _retag_existing(path, artist, album, title, task.track_number, task.track_total)
        if ok:
            self._library_for(root).record(task.video_id, path, artist=artist, album=album, title=title)
        return ok, msg

    # ---- the socket side ------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """Handle a "status" request: the threads, the commands still running and every waiting question.

        Called by: DownloaderSession._handle().
        """
        with self.cond:
            return {
                "ok": True,
                "threads": [
                    {"thread": index + 1,
                     "running": (_clamp_text(self.running[index][1].title, 120)
                                 if self.running[index] is not None else None),
                     "waiting": len(self.queues[index])}
                    for index in range(_DL_NORMAL_THREADS)],
                "held": len(self.held),
                "jobs": [{"id": b.id, "kind": b.kind, "state": b.state, "done": b.done,
                          "total": b.total,
                          "parked": sum(1 for q in self.questions          # waiting for YOU
                                        if q.job_id == b.id and self._needs_you_locked(q))}
                         for b in self.batches.values()],
                "questions": [{"id": q.id, "kind": q.question.kind,
                               "title": _clamp_text(q.task.title, 120),
                               "detail": q.question.detail,
                               "answered": q.answer is not None,
                               "same_as": _question_signature(q.question),
                               "manual": q.manual,
                               "covered": q.answer is None and not self._needs_you_locked(q)}
                              for q in self.questions],
                "saved_answers": [{"same_as": key, "answer": answer}
                                  for key, answer in self.saved_answers.items()],
            }

    def stop(self) -> dict[str, Any]:
        """Handle a "stop" request: drop what has not started and let running tracks finish.

        Called by: DownloaderSession._handle(), DownloaderSession.serve(),
        _downloader_main().
        """
        with self.cond:
            dropped = [entry for queue in self.queues for entry in queue] + list(self.held)
            waiting = len(self.questions)
            self.stopping = True
            for queue in self.queues:
                queue.clear()
            self.held.clear()
            self.questions.clear()
            touched: dict[int, _Batch] = {}
            for batch, _task in dropped:
                batch.stopped = True
                batch.done += 1
                touched[batch.id] = batch
            complete = [b for b in touched.values() if self._complete_locked(b)]
            self.cond.notify_all()
        self._sync_attention()
        for batch in complete:
            self._report_batch(batch)
        self._release_unlocked()
        _trace("stop", f"stopping: {len(dropped)} track(s) and {waiting} question(s) dropped")
        return {"ok": True, "discarded_tracks": len(dropped), "discarded_questions": waiting}

    def _release_unlocked(self, everything: bool = False) -> None:
        """Delete opened-login files that no waiting track or question needs any more.

        A download command hands its opened login to this session
        (_hand_over_unlocked); this is where it ends. everything=True (the
        session is ending) deletes them all.
        Called by: DownloaderSession._report_batch(), _question_thread(), stop(),
        _downloader_main().
        """
        with self.cond:
            needed: set[str] = set()
            if not everything:
                needed = {task.cookie_source or "" for batch in self.batches.values()
                          for task in batch.tasks}
                needed |= {item.task.cookie_source or "" for item in self.questions}
            done = [path for path in self.unlocked if path not in needed]
            self.unlocked.difference_update(done)
        for path in done:
            with contextlib.suppress(OSError):
                Path(path).unlink()
        if done:
            _trace("_release_unlocked", f"{len(done)} opened login file(s) deleted")

    def _idle_too_long(self) -> bool:
        """True when nothing has been queued, running or waiting for _DL_IDLE_EXIT seconds.

        Called by: DownloaderSession.serve().
        """
        with self.cond:
            busy = (any(entry is not None for entry in self.running)
                    or any(self.queues) or bool(self.held)
                    or bool(self.questions) or self.resolving is not None)
            if busy:
                self.idle_since = time.monotonic()
                return False
            return time.monotonic() - self.idle_since > _DL_IDLE_EXIT

    def _handle(self, conn: socket.socket) -> None:
        """Answer one connection: read a JSON request, run it, send a JSON reply.

        Called by: DownloaderSession.serve().
        """
        conn.settimeout(5.0)
        if not _peer_credentials_ok(conn):
            return
        try:
            request = json.loads(_dl_read_line(conn).decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("request is not an object")
            op = request.get("op")
            if op == "add":
                reply = self.add_job(request)
            elif op == "status":
                reply = self.status()
            elif op == "answer":
                reply = self.answer_question(request.get("id"), request.get("choice"),
                                             request.get("apply_all", False))
            elif op == "stop":
                reply = self.stop()
            else:
                reply = {"ok": False, "error": "unknown request"}
        except (OSError, ValueError, RecursionError, YTMusicWrapperError) as exc:
            reply = {"ok": False, "error": _clamp_text(str(exc), 200)}
        except Exception as exc:                       # a bad request never ends the session
            _trace("_handle", f"unexpected {type(exc).__name__} while answering a request")
            reply = {"ok": False, "error": "the request could not be handled"}
        with contextlib.suppress(OSError):
            conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")

    def serve(self, listener: socket.socket, stop_requested: threading.Event) -> None:
        """Answer requests until a stop is asked for, or the session has been idle too long.

        Called by: _downloader_main().
        """
        while True:
            if stop_requested.is_set() and not self.stopping:
                self.stop()
            if self.stopping:
                return
            if self._idle_too_long():
                _trace("serve", "nothing to do for a long time: the session ends")
                self.stop()
                return
            try:
                conn, _addr = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                self._handle(conn)


def _downloader_main() -> int:
    """The background downloader process: bind the private socket and serve until told to stop.

    Output goes nowhere. With YTMUSIC_TRACE=1 the trace goes to
    <runtime>/ytmusic-cli/downloader.trace (private, emptied at each start).
    Exits quietly when another session is already running.
    Called by: main() for the internal `_downloader` command. That command
    is started as a separate process by _dl_start_session; you never run it yourself.
    """
    try:
        sock_path = _dl_file(_DL_SOCKET_NAME)
    except YTMusicWrapperError:
        return 1
    if _env_flag("YTMUSIC_TRACE"):
        with contextlib.suppress(OSError):
            fd = os.open(sock_path.with_name(_DL_TRACE_NAME),
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.fchmod(fd, 0o600)                # also when the file already existed
            _set_trace_file(os.fdopen(fd, "w", encoding="utf-8"))
    with contextlib.suppress(OSError):          # no terminal: all output goes nowhere
        devnull = os.open(os.devnull, os.O_RDWR)
        for stream_fd in (0, 1, 2):
            os.dup2(devnull, stream_fd)
        if devnull > 2:
            os.close(devnull)
    if len(str(sock_path)) > _DL_SOCKET_PATH_MAX:
        _trace("_downloader_main", "the socket path is too long for a unix socket")
        return 1
    live = _dl_connect()
    if live is not None:
        live.close()
        _trace("_downloader_main", "another session is already running: this one ends")
        return 0
    try:
        st = sock_path.lstat()
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
            return 1
        sock_path.unlink()                      # a leftover from a session that crashed
    except FileNotFoundError:
        pass
    except OSError:
        return 1
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)                 # the socket file is made 0600
    try:
        listener.bind(str(sock_path))
    except OSError:
        listener.close()
        return 1
    finally:
        os.umask(old_umask)
    listener.listen(8)
    listener.settimeout(1.0)
    stop_requested = threading.Event()
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, lambda _signum, _frame: stop_requested.set())
    # A new session has no questions yet: a banner left by a session that
    # crashed is stale, so it is removed now.
    with contextlib.suppress(YTMusicWrapperError, OSError):
        _notice_set("questions", False)
    session = DownloaderSession()
    session.start_threads()
    _trace("_downloader_main", "the background downloader is running")
    try:
        session.serve(listener, stop_requested)
    finally:
        listener.close()
        with contextlib.suppress(OSError):
            sock_path.unlink()
        if not session.stopping:                # e.g. the listener broke: stop cleanly
            session.stop()                      # (this also turns the banner off)
        session.wait_for_threads(_DL_STOP_WAIT)
        session._release_unlocked(everything=True)     # no opened login outlives the session
        _trace("_downloader_main", "the background downloader has ended")
    return 0
