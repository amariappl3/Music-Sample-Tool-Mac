"""ytmusic_cli/later.py: downloads saved for later (`download --defer`, `download --later`).

YouTube sometimes limits a connection (HTTP 429, "confirm you're not a bot", and then "Requested format is
not available"). Trying the same tracks again at once only makes it worse, so `download --defer` moves the
tracks that failed this way into a list kept in the library folder, with a time before which they are not
tried again; `download --later` queues them once that time has come.

The list is <library>/.yt-later.json. It is read and written the way the play queue is (a lock, a write that
is never half done, no write through a link, a damaged file kept aside), and every track in it is checked
again when it is read, exactly like a track sent to the background downloader.

Overview: Beginner Guide, chapter "ytmusic_cli/later.py".
"""

import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _LATER_MAX_HOURS, _LATER_MAX_TRACKS, _LATER_MIN_HOURS, _LATER_NAME, YTMusicWrapperError,
)
from .download_requests import _task_from_dict    # the one track check (it imports nothing from here: no cycle)
from .download_types import TrackTask
from .hardening import _clamp_text, _ensure_not_symlink, _load_json_status, _trace
from .state_files import _may_replace, _write_json_atomic
from .storage import _file_lock


@dataclass
class LaterList:
    """What is saved for later in one library.

        tasks       the tracks, each one a TrackTask (one per video ID, oldest first)
        not_before  seconds since 1970: they are not queued before this time (0 when the list is empty)
        dropped     how many entries of the file were not kept (damaged, or over the limit)

    Made by: later_load(), later_add(). Read by: commands_download._cmd_download_later(), _cmd_download_status().
    """
    tasks: list[TrackTask] = field(default_factory=list)
    not_before: float = 0.0
    dropped: int = 0


def _later_path(root: Path) -> Path:
    """Where the list of one library is kept: <library>/.yt-later.json.

    Called by: later_load(), later_add(), later_remove(), later_clear(), _read_locked(), _save_locked().
    """
    return root / _LATER_NAME


def later_hours_problem(hours: Any) -> Optional[str]:
    """A sentence naming what is wrong with a wait (in hours), or None when it is usable.

    Only a real number from _LATER_MIN_HOURS to _LATER_MAX_HOURS passes; True/False, text and NaN do not.
    Called by: DownloaderSession.defer(), cli._hours_arg(), later_add(), services.save_for_later().
    """
    if type(hours) not in (int, float) or hours != hours:
        return "the wait must be a number of hours"
    if not _LATER_MIN_HOURS <= hours <= _LATER_MAX_HOURS:
        return f"the wait must be from {_LATER_MIN_HOURS:g} to {_LATER_MAX_HOURS:g} hours"
    return None


def _read_locked(root: Path) -> tuple[str, LaterList]:
    """Read the file: (what the read found, the list). The caller holds the lock.

    The status is _load_json_status()'s ("missing", "ok", "damaged", "unreadable"); a damaged or
    unreadable file gives an empty list. Entries that are not valid tracks are counted in .dropped.
    The time is kept within a week of now, so a hostile or damaged file cannot park the list for ever.
    Called by: later_load(), later_add(), later_remove(), later_clear().
    """
    status, raw = _load_json_status(_later_path(root))
    if status == "ok" and not isinstance(raw, dict):
        status = "damaged"
    if status != "ok" or not isinstance(raw, dict):
        return status, LaterList()
    items = raw.get("tasks")
    tasks: list[TrackTask] = []
    dropped = 0
    seen: set[str] = set()
    for item in items if isinstance(items, list) else []:
        try:
            task = _task_from_dict(item)
        except YTMusicWrapperError:
            dropped += 1
            continue
        if task.video_id in seen:
            dropped += 1
            continue
        if len(tasks) >= _LATER_MAX_TRACKS:
            dropped += 1
            continue
        seen.add(task.video_id)
        tasks.append(replace(task, cookie_source=None))   # a login is chosen when the list is run, never kept
    now = time.time()
    not_before = raw.get("not_before")
    when = (float(not_before) if isinstance(not_before, (int, float)) and not isinstance(not_before, bool)
            and not_before == not_before else 0.0)
    when = min(max(when, 0.0), now + _LATER_MAX_HOURS * 3600.0) if tasks else 0.0
    return status, LaterList(tasks=tasks, not_before=when, dropped=dropped)


def later_load(root: Path) -> LaterList:
    """The list saved for later in `root` (empty when there is none).

    Raises YTMusicWrapperError when the file is there but cannot be read or is damaged, saying where it is:
    an empty answer there would look like "nothing saved" and the next `--defer` could replace the file.
    Called by: commands_download._run_later(), commands_download._saved_for_later_lines(),
    commands_download._cmd_download_status(), services.saved_for_later().
    """
    with _file_lock(_later_path(root).with_name(_LATER_NAME + ".lock")):
        status, found = _read_locked(root)
    if status in ("unreadable", "damaged"):
        raise YTMusicWrapperError(
            f"The list of downloads saved for later ({_later_path(root)}) is {status}. Check the file, or "
            f"remove it to start a new list.")
    return found


def _save_locked(root: Path, status: str, found: LaterList) -> None:
    """Write the list (or remove the file when it is empty). The caller holds the lock.

    Raises YTMusicWrapperError when the file cannot be written; nothing is lost then, because the callers
    change their own lists only after this returns.
    Called by: later_add(), later_remove(), later_clear().
    """
    path = _later_path(root)
    _ensure_not_symlink(path, "list of downloads saved for later")
    if not _may_replace(path, status, "list of downloads saved for later"):
        raise YTMusicWrapperError(f"The list of downloads saved for later ({path}) could not be changed.")
    if not found.tasks:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise YTMusicWrapperError(f"Could not remove {path}: {exc.strerror or exc}") from None
        return
    payload = {"version": 1, "not_before": found.not_before, "updated_at": int(time.time()),
               "tasks": [asdict(replace(task, cookie_source=None)) for task in found.tasks]}
    try:
        root.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(path, payload, prefix=".yt-later-")
    except (OSError, ValueError) as exc:
        raise YTMusicWrapperError(f"Could not save the list of downloads saved for later: {exc}") from None


def later_add(root: Path, tasks: list[TrackTask], hours: float) -> LaterList:
    """Add tracks to the list and make the wait at least `hours` from now. Returns the new list.

    A track already in the list is not added twice. Past _LATER_MAX_TRACKS the extra tracks are not kept
    (counted in .dropped). The wait is never made shorter by a later call: it is the later of the old
    time and now + hours. Raises YTMusicWrapperError for a wait outside the limits, or a file that cannot
    be read or written.
    Called by: DownloaderSession.defer().
    """
    problem = later_hours_problem(hours)
    if problem:
        raise YTMusicWrapperError(problem)
    with _file_lock(_later_path(root).with_name(_LATER_NAME + ".lock")):
        status, found = _read_locked(root)
        if status == "unreadable":
            raise YTMusicWrapperError(
                f"The list of downloads saved for later ({_later_path(root)}) could not be read, so it was not "
                f"changed. Check the file, then run the command again.")
        have = {task.video_id for task in found.tasks}
        dropped = 0
        for task in tasks:
            if task.video_id in have:
                continue
            if len(found.tasks) >= _LATER_MAX_TRACKS:
                dropped += 1
                continue
            have.add(task.video_id)
            found.tasks.append(replace(task, cookie_source=None))
        found.not_before = max(found.not_before, time.time() + hours * 3600.0)
        found.dropped = dropped
        _save_locked(root, status, found)
    _trace("later_add", f"{len(tasks)} track(s) offered, {len(found.tasks)} in the list, {dropped} over the limit")
    return found


def later_remove(root: Path, video_ids: set[str]) -> int:
    """Take the tracks with these IDs out of the list. Returns how many were removed.

    Called by: commands_download._run_later(), after the downloader accepted them.
    """
    with _file_lock(_later_path(root).with_name(_LATER_NAME + ".lock")):
        status, found = _read_locked(root)
        if status in ("unreadable", "damaged"):
            raise YTMusicWrapperError(
                f"The list of downloads saved for later ({_later_path(root)}) is {status}; it was not changed.")
        kept = [task for task in found.tasks if task.video_id not in video_ids]
        removed = len(found.tasks) - len(kept)
        if removed:
            found.tasks = kept
            _save_locked(root, status, found)
    return removed


def later_clear(root: Path) -> int:
    """Empty the list. Returns how many tracks it held.

    A damaged file is moved aside by _may_replace() (and kept), then the list is empty.
    Called by: commands_download._cmd_download_later_clear(), services.clear_saved_for_later().
    """
    with _file_lock(_later_path(root).with_name(_LATER_NAME + ".lock")):
        status, found = _read_locked(root)
        if status == "unreadable":
            raise YTMusicWrapperError(
                f"The list of downloads saved for later ({_later_path(root)}) could not be read, so it was not "
                f"cleared.")
        count = len(found.tasks)
        _save_locked(root, status, LaterList())
    return count


def describe_wait(seconds: float) -> str:
    """A short phrase for a wait: "5 h 12 min", "35 min", or "less than a minute".

    Called by: commands_download._cmd_download_later(), commands_download._defer_lines(),
    commands_download._saved_for_later_lines(), services.saved_for_later(), services.queue_saved_for_later(),
    DownloadsPanel.queue_saved().
    """
    minutes = int(max(seconds, 0.0) // 60)
    if minutes < 1:
        return "less than a minute"
    hours, minutes = divmod(minutes, 60)
    if hours >= 48:
        return f"{hours // 24} days {hours % 24} h"
    return f"{hours} h {minutes} min" if hours else f"{minutes} min"


def later_summary(found: LaterList, now: Optional[float] = None) -> dict[str, Any]:
    """The list as plain facts for --json and `download --status`: tracks, ready_at, ready (True/False), seconds_left.

    Called by: commands_download._cmd_download_status().
    """
    moment = time.time() if now is None else now
    left = max(found.not_before - moment, 0.0)
    return {"tracks": len(found.tasks), "ready_at": int(found.not_before) if found.tasks else None,
            "ready": bool(found.tasks) and left <= 0.0, "seconds_left": int(left) if found.tasks else 0,
            "titles": [_clamp_text(task.title, 80) for task in found.tasks[:5]]}
