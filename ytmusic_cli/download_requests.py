"""ytmusic_cli/download_requests.py: check a `download` request that arrives over the socket, and the job it becomes.

Overview: Beginner Guide, chapter "ytmusic_cli/download_requests.py".

The background downloader (background.py) trusts nothing a command sends it. Every "add" request goes through
_batch_from_request(), which checks the job's kind, mode and album length and hands each track to
_task_from_dict(): every field must have the right type and range, the video ID must look like YouTube's, and
the link must be exactly the one song_url() makes from it, so no other address can be slipped in. The result
is a _Batch, the session's record of one command.

later.py uses _task_from_dict() too, to check the tracks saved for later before they are queued again. This
module imports nothing from background.py, so both can import it without a cycle.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _CONTROL_RE, _DL_MAX_TRACKS, _DL_NUMBER_MAX, _MAX_INPUT, AUDIO_FORMATS, DOWNLOAD_KINDS, YTMusicWrapperError,
    quality_problem,
)
from .download_types import TrackTask
from .hardening import _clamp_text, _is_valid_id, song_url


_TASK_FIELD_TYPES: dict[str, type] = {
    "video_id": str, "url": str, "title": str, "artist": str, "album": str,
    "number": int, "total": int, "audio_format": str, "keep_video": bool,
    "library_root": str, "skip_existing": bool, "verify_sidecar": bool, "audio_quality": str,
}
_TASK_OPTIONAL_TYPES: dict[str, type] = {
    "track_number": int, "track_total": int, "cookie_source": str,
}


def _task_from_dict(data: Any) -> TrackTask:
    """Check one track sent over the socket and turn it into a TrackTask.

    Every field must have the right type, numbers must be in a sensible
    range, the video ID must look like YouTube's and the link must be
    exactly the one song_url() makes from it, so no other address can be
    slipped in. The library folder is checked once per job, by
    _batch_from_request(). Raises YTMusicWrapperError for anything else.
    Called by: _batch_from_request(), later._read_locked().
    """
    if not isinstance(data, dict):
        raise YTMusicWrapperError("a track in the request is not an object")
    values: dict[str, Any] = {}
    for key, wanted in _TASK_FIELD_TYPES.items():
        value = data.get(key)
        if type(value) is not wanted:
            raise YTMusicWrapperError(f"track field {key!r} has the wrong type")
        values[key] = value
    flag = data.get("podcast", False)               # absent from a request made by an older version: not a podcast
    if type(flag) is not bool:
        raise YTMusicWrapperError("track field 'podcast' has the wrong type")
    values["podcast"] = flag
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
    problem = quality_problem(values["audio_format"], values["audio_quality"])
    if problem:
        raise YTMusicWrapperError("a track's encoding settings cannot be used: " + _clamp_text(problem, 160))
    for key in ("title", "artist", "album"):
        values[key] = _clamp_text(values[key])
    source = values["cookie_source"]
    if source is not None and (len(source) > _MAX_INPUT or _CONTROL_RE.search(source)):
        raise YTMusicWrapperError("a track has an invalid login source")
    return TrackTask(**values)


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
        """How many tracks the command had.

        Read by: DownloaderSession.add_job(), _complete_locked(), _report_batch(), status().
        """
        return len(self.tasks)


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
