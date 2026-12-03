"""yt_tracker.py — Self-imposed rolling call budget for ytmusicapi wrappers.

Overview: Beginner Guide, chapter "Subprocesses/yt_tracker.py".
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator

try:  # POSIX only; without it we fall back to in-process locking.
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)
# A library must not make Python print log records on its own (the "last resort" handler): _warn shows each
# problem once on stderr itself. A program that configures logging still receives every record.
logger.addHandler(logging.NullHandler())


# ============================================================================
# BUDGET LIMITS — the only numbers most users will change
# ============================================================================

LIMIT_STANDARD_UNITS = 10_000
LIMIT_SEARCH_CALLS = 100
LIMIT_UPLOAD_CALLS = 100
SAFETY_BUFFER_PERCENT = 0.90
                                # (unless bypass_buffer=True).
WINDOW_SECONDS = 3600           # Rolling window length in seconds.

# Safety caps on what we will read back from disk. The real file is ~80 KB;
# these only stop a damaged or planted file from eating memory.
_MAX_STATE_BYTES = 4 * 1024 * 1024
_MAX_TIMESTAMPS_PER_BUCKET = 100_000


# ============================================================================
# COST TABLE — how many units each endpoint consumes
# ============================================================================

QUOTA_COSTS: dict[str, int] = {
    "search.list": 1,
    "videos.insert": 1,
    "videos.list": 1,
    "channels.list": 1,
    "playlists.list": 1,
    "commentThreads.list": 1,
    "playlistItems.insert": 50,
    "comments.insert": 50,
    "browse.list": 1,
    "playlistItems.list": 1,
}


# ============================================================================
# EXCEPTIONS
# ============================================================================

class QuotaExceededException(Exception):
    """Raised when an outbound call would exceed the hard window limit."""


class SafetyBufferBreachedException(Exception):
    """Raised when an outbound call would cross the safety threshold.

    The call is refused (no reservation is made); pass bypass_buffer=True
    to record_endpoint_call() to keep going up to the hard limit.
    """


# ============================================================================
# STATE PATH RESOLUTION
# ============================================================================

def _resolve_state_path() -> Path:
    """Work out where the state file lives (see the module docstring)."""
    env_override = os.environ.get("YT_TRACKER_STATE")
    if env_override:
        return Path(env_override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "yt_tracker" / "quota.json"
    return Path.home() / ".local" / "state" / "yt_tracker" / "quota.json"


_STATE_PATH = _resolve_state_path()


# ============================================================================
# IN-MEMORY STATE
# ============================================================================

_BUCKETS = ("search_timestamps", "upload_timestamps", "standard_timestamps")

_lock = threading.Lock()
_quota_state: dict[str, list[float]] = {name: [] for name in _BUCKETS}
# The timestamps THIS process wrote for calls that have been reserved but not yet committed or aborted.
# They are already in _quota_state (and in the file, so other processes count them too); this list only
# remembers which ones to take back if the call fails.
_reserved: dict[str, list[float]] = {name: [] for name in _BUCKETS}
# True while the last save failed: memory then holds changes the file lacks, so it must not be replaced
# by a re-read of the (older) file.
_unsaved = False
# Warnings already shown by _warn, so one broken file does not print the same line for every call.
_warned: set[str] = set()
_loaded_from_disk = False
# (mtime_ns, size) of the state file the last time we read or wrote it;
# None means "file did not exist". Used to notice other processes' writes.
_disk_signature: Any = "unset"


# ============================================================================
# BUCKET AND LIMIT LOOKUPS
# ============================================================================

def _bucket_for(endpoint_key: str) -> str:
    """Name of the timestamp bucket an endpoint is counted in."""
    if endpoint_key == "search.list":
        return "search_timestamps"
    if endpoint_key == "videos.insert":
        return "upload_timestamps"
    return "standard_timestamps"


def _limit_for(endpoint_key: str) -> int:
    """Hard limit (per window) for the bucket an endpoint belongs to."""
    if endpoint_key == "search.list":
        return LIMIT_SEARCH_CALLS
    if endpoint_key == "videos.insert":
        return LIMIT_UPLOAD_CALLS
    return LIMIT_STANDARD_UNITS


# ============================================================================
# PERSISTENCE
# ============================================================================

def _coerce_timestamp_list(raw: Any, now: float) -> list[float]:
    """Accept a JSON array as a sorted list of float timestamps.

    Drops junk (non-numbers, bools, negatives, NaN/inf) and clamps
    timestamps from the future to `now`, so a bad clock or a hand-edited
    file can never block calls for longer than one window.
    """
    if not isinstance(raw, list):
        return []
    out: list[float] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        value = float(item)
        if not math.isfinite(value) or value < 0:
            continue
        out.append(min(value, now))
    out.sort()
    return out[-_MAX_TIMESTAMPS_PER_BUCKET:]


def _why(exc: BaseException) -> str:
    """The reason of an I/O error without file names ("Permission denied"), so one cause gives one warning line."""
    return getattr(exc, "strerror", None) or type(exc).__name__ + ": " + str(exc)


def _warn(msg: str, *args: Any) -> None:
    """Log a warning and show it on stderr, once per distinct text per process.

    A problem with the state file used to reach only the log, so the budget stopped working without a word.
    Now the person sees it (once, so a broken file does not repeat the line before every call).
    """
    text = msg % args if args else msg
    if text in _warned or len(_warned) >= 20:
        return
    _warned.add(text)
    logger.warning("%s", text)
    with contextlib.suppress(Exception):
        print("yt_tracker: " + text, file=sys.stderr)


def _stat_signature() -> Any:
    """(mtime_ns, size) of the state file, None if missing, "?" if unreadable."""
    try:
        st = _STATE_PATH.stat()
    except FileNotFoundError:
        return None
    except OSError:
        return "?"
    return (st.st_mtime_ns, st.st_size)


def _read_state_text() -> str:
    """Return the state file's text, opened safely.

    The file is opened ONCE and checked through that handle (os.fstat),
    so it cannot be swapped between the check and the read.
        O_NOFOLLOW  a symlink at the path is refused (OSError).
        O_NONBLOCK  a FIFO at the path cannot make us wait forever.
    Raises FileNotFoundError / OSError for I/O problems and ValueError
    for content problems (too large, not UTF-8).
    """
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    fd = os.open(_STATE_PATH, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("state path is not a regular file")
        if st.st_size > _MAX_STATE_BYTES:
            raise ValueError(f"state file is larger than {_MAX_STATE_BYTES} bytes")
        chunks = []
        remaining = _MAX_STATE_BYTES + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if len(data) > _MAX_STATE_BYTES:
        raise ValueError(f"state file is larger than {_MAX_STATE_BYTES} bytes")
    return data.decode("utf-8")


def _read_state_file_locked() -> None:
    """Replace in-memory timestamps with the file's contents. Caller holds _lock.

    A missing file means "no history" (memory is emptied). A corrupt file
    is renamed aside and also treated as empty. An I/O error leaves memory
    untouched, because we can't tell what the file says.
    """
    global _loaded_from_disk, _disk_signature
    _loaded_from_disk = True
    _disk_signature = _stat_signature()

    try:
        raw = json.loads(_read_state_text())
    except FileNotFoundError:
        for name in _BUCKETS:
            _quota_state[name] = []
        return
    except OSError as exc:
        _warn("Could not read tracker state at %s: %s", _STATE_PATH, exc)
        return
    except (ValueError, RecursionError) as exc:
        # ValueError covers bad JSON, bad UTF-8 and "too large";
        # RecursionError is JSON nested deep enough to exhaust the stack.
        # Never crash the CLI over a corrupt file — but do not lose it either.
        _warn("Could not read tracker state at %s: %s", _STATE_PATH, exc)
        try:
            backup = _STATE_PATH.with_name(
                f"{_STATE_PATH.name}.corrupt-{int(time.time())}"
            )
            os.replace(_STATE_PATH, backup)
            _warn("Corrupt tracker state moved to %s", backup)
        except OSError as exc2:
            _warn("Could not rename corrupt state file: %s", exc2)
        for name in _BUCKETS:
            _quota_state[name] = []
        return

    if not isinstance(raw, dict):
        _warn("Tracker state at %s is not a JSON object; ignoring it.", _STATE_PATH)
        raw = {}
    now = time.time()
    for name in _BUCKETS:
        _quota_state[name] = _coerce_timestamp_list(raw.get(name), now)


def _load_state_locked() -> None:
    """Load the state file once per process, then follow changes made by
    other processes (detected via the file's mtime and size)."""
    if not _loaded_from_disk:
        _read_state_file_locked()
        return
    sig = _stat_signature()
    if sig != _disk_signature and sig != "?":
        _read_state_file_locked()


@contextlib.contextmanager
def _state_file_lock() -> Iterator[None]:
    """Advisory cross-process lock around read-modify-write of the state.

    Best effort: if the lock file can't be created (read-only directory,
    non-POSIX system) we continue with in-process locking only.
    """
    fd = None
    if fcntl is not None:
        try:
            _STATE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock_path = _STATE_PATH.with_name(_STATE_PATH.name + ".lock")
            # O_NOFOLLOW: never open (or create) through a symlink that
            # someone placed at the lock file's name.
            fd = os.open(lock_path,
                         os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_CLOEXEC", 0), 0o600)
        except OSError:
            fd = None
    try:
        if fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd is not None:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)


def _save_state_locked() -> bool:
    """Atomically write all buckets to disk (temp file + os.replace). True if the file now holds them.

    On failure it warns (visibly, once) and sets _unsaved, so the counts kept in memory are not thrown
    away by the next re-read of an older file.
    """
    global _unsaved
    ok = _write_state_file()
    _unsaved = not ok
    return ok


def _write_state_file() -> bool:
    """The write itself: temp file, then os.replace. True on success. Caller holds _lock."""
    global _disk_signature
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        _warn("Cannot create tracker state directory %s: %s. Calls are counted in memory only.", _STATE_PATH.parent, _why(exc))
        return False

    snapshot = {name: list(_quota_state[name]) for name in _BUCKETS}

    try:
        fd, tmp_path_str = tempfile.mkstemp(
            prefix=".quota-", suffix=".json", dir=str(_STATE_PATH.parent)
        )
    except OSError as exc:
        _warn("Cannot create a temp file in %s: %s. Calls are counted in memory only.", _STATE_PATH.parent, _why(exc))
        return False

    tmp_path = Path(tmp_path_str)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, ensure_ascii=False)
        if os.name == "posix":
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, _STATE_PATH)
        _disk_signature = _stat_signature()
    except (OSError, ValueError) as exc:
        _warn("Failed to write the tracker state %s: %s. Calls are counted in memory only.", _STATE_PATH, _why(exc))
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        return False
    return True


def _refresh_locked() -> None:
    """Read the file again, always (not only when its time or size changed). Caller holds _lock and the file lock.

    Skipped while _unsaved: memory is then newer than the file, and a re-read would erase calls that were
    counted but could not be written.
    """
    if not _unsaved:
        _read_state_file_locked()


def reload_from_disk() -> None:
    """Force a re-read of the state file, dropping any counts that could not be saved. Safe to call anytime."""
    global _unsaved
    with _lock:
        _read_state_file_locked()
        _unsaved = False


# ============================================================================
# PRUNE — the heart of the rolling window
# ============================================================================

def _prune_locked(bucket: str, now: float) -> int:
    """
    Drop timestamps older than (now - WINDOW_SECONDS) from `bucket`, and
    return the number that remain. Caller must hold _lock.
    """
    cutoff = now - WINDOW_SECONDS
    bucket_list = _quota_state[bucket]
    if not bucket_list or bucket_list[0] >= cutoff:
        return len(bucket_list)
    _quota_state[bucket] = [t for t in bucket_list if t >= cutoff]
    return len(_quota_state[bucket])


def _prune_all_locked(now: float) -> dict[str, int]:
    """Prune all three buckets and return their post-prune counts."""
    return {
        "search_calls": _prune_locked("search_timestamps", now),
        "upload_calls": _prune_locked("upload_timestamps", now),
        "standard_units": _prune_locked("standard_timestamps", now),
    }


# ============================================================================
# PUBLIC API
# ============================================================================

def record_endpoint_call(endpoint_key: str, bypass_buffer: bool = False) -> None:
    """
    Pre-flight quota check AND reservation, as one step under the cross-process file lock.

    It takes the file lock, reads the file afresh (so calls made by other programs a moment ago are seen),
    prunes the bucket, and checks that adding `cost` would not cross the soft or hard limit. If not, it writes
    the call into the file right away. Writing it BEFORE the call is what makes the check hold across programs:
    the window and a terminal can no longer both pass the check at 94 of 100, because the second one finds the
    first one's call already counted. A program that dies mid-call leaves it counted, which is the safe side.

    The reservation is settled by `commit_endpoint_call` (success) or `abort_endpoint_call` (failure) -
    exactly one of them, once.

    `bypass_buffer=True` skips the 90% safety check but never the hard limit.

    Raises QuotaExceededException or SafetyBufferBreachedException; when either is raised nothing was
    reserved and the call must not be made. Problems with the state file are warned about (see _warn) and
    never raised: the budget then counts in memory for this program only.
    """
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    limit = _limit_for(endpoint_key)
    bucket = _bucket_for(endpoint_key)

    with _lock, _state_file_lock():
        now = time.time()                       # after the locks: another program's entry can be newer than a time read before them
        _refresh_locked()
        count = _prune_locked(bucket, now)      # every call in the window, including other programs' in-flight ones
        projected = count + cost

        if projected > limit:
            raise QuotaExceededException(
                f"Hard Block: '{endpoint_key}' would exceed limit of {limit} "
                f"in the last {WINDOW_SECONDS // 60} minutes "
                f"(counted {count}, adding {cost})."
            )
        if not bypass_buffer and projected > (limit * SAFETY_BUFFER_PERCENT):
            raise SafetyBufferBreachedException(
                f"Buffer Block: '{endpoint_key}' reached safety threshold "
                f"({count}/{limit} counted, adding {cost}, "
                f"last {WINDOW_SECONDS // 60} minutes)."
            )

        stamps = [now] * cost
        _quota_state[bucket].extend(stamps)
        _quota_state[bucket].sort()             # a clock stepped back must not leave the list out of order
        _reserved[bucket].extend(stamps)
        _save_state_locked()


def commit_endpoint_call(endpoint_key: str) -> None:
    """
    Settle a reservation as a real call. The call was already written to the file by `record_endpoint_call`,
    so this only forgets that it could still be taken back.
    Must be paired with a preceding record_endpoint_call that did not raise, and must not also be followed
    by abort_endpoint_call. Never touches the disk, so it cannot fail after the call has already been made.
    """
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    bucket = _bucket_for(endpoint_key)
    with _lock:
        del _reserved[bucket][max(0, len(_reserved[bucket]) - cost):]    # clamp: a mismatched pair cannot go below 0


def abort_endpoint_call(endpoint_key: str) -> None:
    """
    Take back a reservation: the call was not made (or failed), so it no longer counts.
    Never raises. If the file cannot be updated the call stays counted (the safe side) and a warning is shown.
    Do not call it after commit_endpoint_call for the same call.
    """
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    bucket = _bucket_for(endpoint_key)
    try:
        with _lock, _state_file_lock():
            taken = _reserved[bucket][max(0, len(_reserved[bucket]) - cost):]
            del _reserved[bucket][max(0, len(_reserved[bucket]) - cost):]
            if not taken:
                return                          # nothing was reserved (a mismatched pair): nothing to give back
            _refresh_locked()
            ledger = _quota_state[bucket]
            for stamp in taken:
                with contextlib.suppress(ValueError):   # already aged out of the window, or gone from the file
                    ledger.remove(stamp)
            _save_state_locked()
    except Exception as exc:  # noqa: BLE001 - the documented promise is "never raises"; the cause is shown
        _warn("Could not release a reserved call (%s: %s); it stays counted.", type(exc).__name__, exc)


def get_current_usage() -> dict[str, Any]:
    """Return post-prune counts for all three buckets (every call in the window, in-flight ones included,
    from every program), this program's own in-flight reservations, the limits and the window length."""
    with _lock:
        _load_state_locked()
        now = time.time()
        counts = _prune_all_locked(now)
        return {
            **counts,
            "in_flight": {
                "search_calls": len(_reserved["search_timestamps"]),
                "upload_calls": len(_reserved["upload_timestamps"]),
                "standard_units": len(_reserved["standard_timestamps"]),
            },
            "window_seconds": WINDOW_SECONDS,
            "safety_buffer_percent": SAFETY_BUFFER_PERCENT,
            "limits": {
                "search_calls": LIMIT_SEARCH_CALLS,
                "upload_calls": LIMIT_UPLOAD_CALLS,
                "standard_units": LIMIT_STANDARD_UNITS,
            },
        }


def get_state_path() -> Path:
    """Return the path of the persisted state file. Useful for diagnostics."""
    return _STATE_PATH


def reset_counters_now(persist: bool = True) -> None:
    """Zero all committed counters AND in-flight reservations. Persists by default."""
    with _lock, _state_file_lock():
        for bucket in _BUCKETS:
            _quota_state[bucket] = []
            _reserved[bucket] = []
        if persist:
            _save_state_locked()


# ============================================================================
# COMMAND LINE — `python yt_tracker.py status | path | reset`
# ============================================================================

def _main(argv: list[str] | None = None) -> int:
    """Tiny CLI for inspecting and resetting the budget. Returns an exit code."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="python yt_tracker.py",
        description="Inspect or reset the local YouTube Music call budget.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status", help="show usage against the limits")
    st.add_argument("--json", action="store_true", help="machine-readable output")
    sub.add_parser("path", help="print the state file location")
    rs = sub.add_parser("reset", help="forget all recorded calls")
    rs.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args(argv)

    if args.cmd == "path":
        print(get_state_path())
        return 0
    if args.cmd == "status":
        usage = get_current_usage()
        if args.json:
            print(json.dumps(usage, indent=2))
            return 0
        lim = usage["limits"]
        minutes = usage["window_seconds"] // 60
        print(f"Call budget, rolling {minutes}-minute window "
              f"(refusal at {int(usage['safety_buffer_percent'] * 100)}% of each limit):")
        for label, key in (("searches", "search_calls"),
                           ("uploads", "upload_calls"),
                           ("other units", "standard_units")):
            print(f"  {label:<12} {usage[key]:>6} / {lim[key]}")
        print(f"State file: {get_state_path()}")
        return 0
    if not args.yes:
        try:
            answer = input(f"Erase all recorded calls in {get_state_path()}? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1
    reset_counters_now()
    print("Call budget reset.")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
