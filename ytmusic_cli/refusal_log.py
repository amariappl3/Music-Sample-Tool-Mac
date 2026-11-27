"""Refused yt-dlp answers: reading what the launcher recorded, and the saved log.

When the yt-dlp launcher that mpv runs (text in constants._YTDLP_LAUNCHER_FOR_MPV) refuses
an answer, it appends one line to ytdl-refusals.jsonl in mpv's private session folder. This
module turns those lines into three things:

    read_session_refusals()   the refusals of the running mpv session (checked, size-limited)
    plain_refusal()           one sentence a person can act on, instead of the guard's wording
    record() / read_log()     a small log of past refusals in the library folder, so a refusal
                              is still there after mpv has been stopped and its folder deleted

Everything read here comes from files another process wrote, so each value is checked for
type and clamped before use. Nothing here raises for a bad or missing file: a refusal that
cannot be read is the same as no refusal. The one thing that can fail is writing the log,
and that is reported as YTMusicWrapperError for the caller to turn into a warning.

Called by: commands_queue._refused_tracks(), commands_queue._print_refusal_log(),
MpvSession.refusals().
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

from .cookie_files import _atomic_write_private
from .constants import YTMusicWrapperError
from .hardening import _clamp_text, _read_small_file, extract_id

# The session file the launcher appends to, and the saved log in the library folder.
SESSION_FILE = "ytdl-refusals.jsonl"
LOG_NAME = ".yt-refusals.jsonl"
# Size limits for files written by another process: the launcher stops appending at 64 KiB.
_MAX_FILE_BYTES = 128 * 1024
# The saved log keeps this many entries, newest last; older ones are dropped.
MAX_LOG_ENTRIES = 200
_MAX_REASON = 300
_MAX_URL = 300
# A refusal time is seconds since 1970; anything outside 1970 to year 5138 is not a real time.
_MAX_TIME = 1e11


def _entry_from(raw: Any) -> Optional[dict]:
    """One checked refusal {"time", "reason", "url", "video_id"} from a decoded JSON value, or None.

    A refusal needs a number for the time and text for the reason. The link is optional (the
    first versions of the launcher did not record it); without a recognisable video ID the
    refusal cannot be matched to a queue entry, but it still belongs in the log.
    Called by: _entries_from_text().
    """
    if not isinstance(raw, dict):
        return None
    when, reason, url = raw.get("time"), raw.get("reason"), raw.get("url", "")
    if isinstance(when, bool) or not isinstance(when, (int, float)):
        return None
    try:
        when = float(when)              # a huge integer in the file raises OverflowError here
    except OverflowError:
        return None
    if not (0 <= when <= _MAX_TIME):    # also rejects NaN and infinity, which would break sorting and ages
        return None
    if not isinstance(reason, str) or not reason.strip():
        return None
    url = url if isinstance(url, str) else ""
    video_id = ""
    if url:
        try:
            video_id = extract_id(url)
        except YTMusicWrapperError:
            video_id = ""
    return {"time": when, "reason": _clamp_text(reason, _MAX_REASON),
            "url": _clamp_text(url, _MAX_URL), "video_id": video_id}


def _entries_from_text(data: bytes) -> list[dict]:
    """Every well-formed refusal in `data` (one JSON object per line); bad lines are skipped.

    Called by: read_session_refusals(), read_log().
    """
    found: list[dict] = []
    for line in data.decode("utf-8", "replace").splitlines():
        try:
            raw = json.loads(line)
        except (ValueError, RecursionError):
            continue
        entry = _entry_from(raw)
        if entry is not None:
            found.append(entry)
    return found


def read_session_refusals(session_dir: Path) -> list[dict]:
    """The refusals the launcher recorded in this mpv session's folder, oldest first.

    [] when there is no file, it is not a regular file of ours, or it is too large.
    Called by: MpvSession.refusals().
    """
    data = _read_small_file(session_dir / SESSION_FILE, _MAX_FILE_BYTES, require_owner=True)
    return _entries_from_text(data) if data else []


def read_log(root: Path) -> list[dict]:
    """The saved refusal log of the library folder `root`, oldest first ([] if none).

    Called by: record(), commands_queue._print_refusal_log().
    """
    data = _read_small_file(root / LOG_NAME, _MAX_FILE_BYTES, require_owner=True)
    return _entries_from_text(data) if data else []


def record(root: Path, refusals: list[dict]) -> int:
    """Add refusals not yet in the saved log of `root`; return how many were new.

    A refusal is the same one when its time and link match, so reading the same session file
    on every refresh adds nothing. The log is rewritten whole through a private temporary file
    (see _atomic_write_private), keeping the newest MAX_LOG_ENTRIES.
    Raises YTMusicWrapperError when the log cannot be written.
    Called by: commands_queue._refused_tracks().
    """
    known = read_log(root)
    seen = {(round(e["time"], 3), e["url"]) for e in known}
    fresh = [e for e in refusals if (round(e["time"], 3), e["url"]) not in seen]
    if not fresh:
        return 0
    merged = sorted(known + fresh, key=lambda e: e["time"])[-MAX_LOG_ENTRIES:]
    text = "".join(json.dumps({"time": e["time"], "reason": e["reason"], "url": e["url"]}) + "\n"
                   for e in merged)
    _atomic_write_private(root / LOG_NAME, text.encode("utf-8"))
    return len(fresh)


def plain_refusal(reason: str) -> str:
    """One sentence, for a person, about why a track was skipped and what to try.

    The guard's own wording (a control-character injection pattern, a JSON nesting limit) is
    kept in the log and in `queue list --refusals`; this is what queue list and the window show.
    Called by: commands_queue._refused_tracks().
    """
    low = reason.lower()
    if "json" in low or "nests" in low:
        what = "yt-dlp gave an answer that could not be read safely"
    else:
        what = "YouTube's stream link failed the safety check"
    return f"skipped: {what}. Updating yt-dlp usually fixes it."


def age_text(when: float, now: Optional[float] = None) -> str:
    """How long ago `when` was, in a few words ("just now", "5 min ago", "2 h ago", "3 d ago").

    Called by: commands_queue._print_refusal_log().
    """
    seconds = max(0.0, (time.time() if now is None else now) - when)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} d ago"
