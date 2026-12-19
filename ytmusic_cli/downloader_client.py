"""ytmusic_cli/downloader_client.py: talking to the background downloader.

Overview: Beginner Guide, chapter "ytmusic_cli/downloader_client.py".
"""

import json
import os
import socket
import stat
import subprocess
import sys
import time
from typing import Any, Optional

from .answers import menu_keys, menu_label
from .constants import (
    _ATTENTION_TEXT, _DL_MAX_REPORTS,
    _DL_MAX_TRACKS, _DL_NOTE_LIFETIME, _DL_READ_TIMEOUT, _DL_REPORTS_NAME, _DL_REQUEST_MAX, _DL_SOCKET_NAME, _DL_SOCKET_PATH_MAX,
    _DL_START_LOCK_NAME, _DL_START_WAIT, _entry_script,
    _TRUSTED_NOTIFY, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _peer_credentials_ok, _reap_child,
    _resolve_tool, _safe_json_load, _trace, redact_tree,
)
from .macos import IS_MAC, desktop_notice
from .storage import _file_lock
from .cookie_files import _atomic_write_private
from .downloader_state import _dl_file


# Every answer word each question kind accepts, with its label. The numbered
# menus come from answers.MENU (the same list the terminal menu prints).
_QUESTION_CHOICES: dict[str, tuple[tuple[str, str], ...]] = {
    "exists": tuple((key, menu_label(key)) for key in menu_keys(acoustid_on=True)),
    "login": (("login", "Retry with a login"),
              ("nologin", "Do not use one (the track stays undownloaded)")),
    "tags": tuple((key, menu_label(key)) for key in menu_keys(acoustid_on=True)),
    # Made only when a SAVED answer was tried and did not work (see
    # DownloaderSession._resolve_question). It always waits for you.
    "failed": (("retry", "Try the same answer again"), ("drop", "Give up on this track")),
    # An upload job's files that failed for a reason that may pass (gdrive_queue.UploadQueue._ask).
    # One question per job; the answer cannot be saved for all.
    "upload": (("retry", "Try uploading them again"),
               ("skip", "Skip them (they stay on this computer, not in Drive)")),
}


def question_choices(kind: str, offered: Optional[list[str]] = None) -> list[tuple[str, str]]:
    """The (word, label) answers for a question: only those the question offers, in menu order.

    `offered` is the list the downloader sent with the question (the menu
    without option 5 when AcoustID cannot run). None means every choice of the kind.
    Called by: services.download_status(), commands_download._ask_waiting_questions().
    """
    choices = list(_QUESTION_CHOICES.get(kind, ()))
    if offered is None:
        return choices
    return [(word, label) for word, label in choices if word in offered]


# ---- the banner file, the desktop notice and the reports -------------------


def _desktop_notice() -> None:
    """Show ONE desktop notification with the fixed sentence, when that is possible.

    Safeguards: it is skipped unless a desktop session is reachable
    (DISPLAY, WAYLAND_DISPLAY or DBUS_SESSION_BUS_ADDRESS is set); notify-send
    is run only from a trusted place (_resolve_tool) and only with a fixed
    list of arguments, never through a shell; it gets 5 seconds; and any
    failure is ignored. Who calls it once per batch: _sync_attention().
    On a Mac (14.1.3_Mac) the notification is macOS's own (macos.desktop_notice).
    Called by: DownloaderSession._sync_attention().
    """
    if IS_MAC:
        sent = desktop_notice("YouTube Music downloads", _ATTENTION_TEXT)
        _trace("_desktop_notice", "notification sent" if sent else "osascript failed: no notification")
        return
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


def _timed_text(value: Any, default_when: int) -> tuple[Optional[int], Optional[str]]:
    """Read one saved note or failure: (when, text). Older saves kept plain text, with the report's time.

    Returns (None, None) for anything else, so it is skipped.
    Called by: _load_reports().
    """
    if isinstance(value, str):
        return default_when, value
    if isinstance(value, dict):
        when, text = value.get("when"), value.get("text")
        if type(when) is int and when >= 0 and isinstance(text, str):
            return when, text
    return None, None


def _drop_expired(report: dict[str, Any], cutoff: int) -> dict[str, Any]:
    """Remove the notes and failure texts of one report that are older than `cutoff` (in place).

    Called by: _save_report().
    """
    report["notes"] = [n for n in report["notes"] if n["when"] >= cutoff]
    report["failed"] = [f for f in report["failed"] if f["when"] >= cutoff]
    return report


def _load_reports(keep_times: bool = False) -> list[dict[str, Any]]:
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
    A job record not saved for _DL_NOTE_LIFETIME (48 hours) is left out here,
    and so are the notes and failure texts older than that. keep_times=True keeps each note's and failure's time (the saving
    code needs it); otherwise notes are plain texts and failures have no time.
    Called by: _save_report(), _cmd_download_status(), DownloaderSession.__init__(), services.download_status(),
    commands_gdrive._follow_upload(), services.download_job_logs().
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
    cutoff = int(time.time()) - int(_DL_NOTE_LIFETIME)
    reports: list[dict[str, Any]] = []
    for r in raw[-_DL_MAX_REPORTS:]:
        if not isinstance(r, dict):
            continue
        report_when = whole(r.get("when"))
        if report_when < cutoff:
            continue                    # the whole job record expires after 48 hours
        notes: list[dict[str, Any]] = []
        for item in listed(r.get("notes")):
            when, text = _timed_text(item, report_when)
            if when is not None and text is not None and when >= cutoff:
                notes.append({"when": when, "text": _clamp_text(text, 300)})
        failed: list[dict[str, Any]] = []
        for item in listed(r.get("failed")):
            if not isinstance(item, dict):
                continue
            when = whole(item.get("when")) if "when" in item else report_when
            if when < cutoff:
                continue
            failed.append({"title": _clamp_text(str(item.get("title") or ""), 120),
                           "error": _clamp_text(str(item.get("error") or ""), 300),
                           "when": when})
        notes = notes[-10:]
        failed = failed[-_DL_MAX_TRACKS:]
        reports.append({
            "job": whole(r.get("job")), "label": _clamp_text(str(r.get("label") or ""), 30),
            "tracks": whole(r.get("tracks")), "ok": whole(r.get("ok")),
            "parked": signed(r.get("parked")), "when": report_when,
            "answered": whole(r.get("answered")), "auto": whole(r.get("auto")),
            "notes": notes if keep_times else [n["text"] for n in notes],
            "failed": failed if keep_times else [{"title": f["title"], "error": f["error"]}
                                                 for f in failed],
        })
    return reports


def _save_report(entry: dict[str, Any]) -> bool:
    """Add results to the job's report, keeping the newest _DL_MAX_REPORTS jobs. True when saved.

    A report that cannot be saved (a full disk, a folder that changed owner)
    returns False and leaves a trace line; it no longer vanishes without a
    word. DownloaderSession._report keeps such a report and tries again.

    There is ONE report per job: an answered question adds its result to
    the report of the job it came from (numbers are added up, failures and
    notes appended), and that report moves to the end as the newest. It may
    arrive before the job's own report; the sums come out the same. Expired
    notes and failures are dropped on every save (_load_reports).
    Called by: DownloaderSession._report().
    """
    try:
        path = _dl_file(_DL_REPORTS_NAME)
        with _file_lock(path.with_name(path.name + ".lock")):
            reports = _load_reports(keep_times=True)
            old = next((r for r in reports if r["job"] == entry["job"]), None)
            # Secrets hidden in every string of the new results; `entry` itself stays as made, for a retry.
            clean = redact_tree(dict(entry))
            merged = dict(clean)
            if old is not None:
                reports.remove(old)
                for key in ("tracks", "ok", "parked", "answered", "auto"):
                    merged[key] = old[key] + clean[key]
                merged["label"] = clean["label"] or old["label"]
                merged["notes"] = old["notes"] + clean["notes"]
                merged["failed"] = old["failed"] + clean["failed"]
            cutoff = int(time.time()) - int(_DL_NOTE_LIFETIME)
            reports = [_drop_expired(r, cutoff) for r in (reports + [merged])[-_DL_MAX_REPORTS:]]
            _atomic_write_private(path, json.dumps(reports).encode("utf-8"))
    except (YTMusicWrapperError, OSError) as exc:
        _trace("_save_report", f"the report of job {entry.get('job')} could not be saved: {type(exc).__name__}")
        return False
    return True


# ---- talking to the session -------------------------------------------------

def _dl_read_line(sock: socket.socket) -> bytes:
    """Read one newline-ended message from a socket.

    Limits: at most _DL_REQUEST_MAX bytes, and _DL_READ_TIMEOUT seconds in
    total, so a client that sends a byte now and then cannot hold the
    downloader up forever. (The socket's own timeout covers each single read.)
    Called by: _dl_request(), DownloaderSession._handle().
    """
    data = bytearray()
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
    Called by: _dl_request(), _dl_start_session(), _downloader_main(), updates._downloader_running().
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
            _reap_child(subprocess.Popen(
                # -I -S, as the `ytmusic` launcher starts the program (see playback._spawn_prefetcher).
                [sys.executable, "-I", "-S", str(_entry_script()), "_downloader"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, cwd=str(lock_path.parent),
                start_new_session=True, close_fds=True,
            ))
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
    Called by: commands_download._send_download(), commands_download._ask_waiting_questions(),
    commands_download._send_answer(), commands_download._cmd_download_status(),
    commands_download._cmd_download_stop(), services.download_status(), commands_download._defer_request(),
    commands_gdrive._follow_upload(), commands_gdrive._send_upload(), services.stop_downloader().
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
