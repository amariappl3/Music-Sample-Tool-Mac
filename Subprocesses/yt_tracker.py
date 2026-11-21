"""
yt_tracker.py — Self-imposed rolling call budget for ytmusicapi wrappers.

BEGINNER GUIDE
==============
This module is a local rate limiter. It counts how many API calls you have
made in the last 60 minutes and refuses to let you make more than a fixed
limit. It is NOT Google's official quota — ytmusicapi talks to YouTube
Music's internal web client, which does not publish per-call quota numbers.
The limits here are self-imposed: they exist so a runaway loop cannot get
you rate-limited or banned. (The endpoint names in QUOTA_COSTS borrow the
YouTube Data API's vocabulary purely as labels.)

Two exceptions are raised by record_endpoint_call(). In BOTH cases the
call is refused: nothing is reserved and you must not make the request.

    SafetyBufferBreachedException
        The call would take you past 95% of a limit. It is refused unless
        you pass bypass_buffer=True, which lets you keep working until
        the hard limit. Treat it as "slow down, or use cached data".

    QuotaExceededException
        The call would cross the hard limit. It is refused until old calls
        age out of the rolling window (they expire automatically, 60
        minutes after they were made).

INTEGRATION PATTERN (two-phase, reservation-based)
==================================================
    import yt_tracker

    yt_tracker.record_endpoint_call("search.list")   # reserves, may raise
    try:
        result = do_network_call()
    except Exception:
        yt_tracker.abort_endpoint_call("search.list")   # release reservation
        raise
    else:
        yt_tracker.commit_endpoint_call("search.list")  # finalize

Every record_endpoint_call() that did not raise must be matched by exactly
ONE commit_endpoint_call() or abort_endpoint_call(). Calling both for the
same call releases the reservation twice and can free another thread's
reservation.

The reservation means a second thread cannot pass its own
record_endpoint_call() check while the first thread is still waiting for
its network call to finish. This closes the classic check-then-commit
race window. Unknown endpoint names cost 1 unit in the standard bucket.

MEMORY AND PERSISTENCE
======================
State is persisted to a JSON file after every successful commit, so the
budget survives across process restarts. Each bucket holds at most LIMIT
timestamps (plus transient overshoot during a burst). With LIMIT=10000 the
file tops out around 80 KB.

File location, in order of precedence:

    1. $YT_TRACKER_STATE         (full path; overrides everything)
    2. $XDG_STATE_HOME/yt_tracker/quota.json
    3. ~/.local/state/yt_tracker/quota.json

Writes are atomic (temp file + os.replace). On POSIX the file is chmod 0o600
and its directory is created 0o700. The file is read without following a
symlink, without blocking on a FIFO, and only up to 4 MB; anything else is
treated as unreadable or corrupt.
A corrupt or unreadable file is treated as empty state with a loud warning,
and the corrupt file is renamed to quota.json.corrupt-<epoch> so you can
recover it manually instead of silently losing your history. Timestamps in
the file that lie in the future (clock changes, hand edits) are clamped to
"now" so they can never block you for longer than one window.

THREADING AND MULTIPLE PROCESSES
================================
Threads: all state mutations are protected by a single threading.Lock.
File I/O happens under that lock. Fine at CLI scale; for thousands of
commits per second, batch them and call reset_counters_now() at the end.

Processes: each commit takes an advisory file lock (quota.json.lock, POSIX
only), re-reads the file, appends, and saves, so two CLI invocations
running at once do not overwrite each other's history. Checks re-read the
file whenever another process changed it. In-flight reservations are
per-process: another process cannot see them until they are committed.

COMMAND LINE
============
    python yt_tracker.py status [--json]   show usage against the limits
    python yt_tracker.py path              print the state file location
    python yt_tracker.py reset [--yes]     forget all recorded calls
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


# ============================================================================
# BUDGET LIMITS — the only numbers most users will change
# ============================================================================

LIMIT_STANDARD_UNITS = 10_000   # Units of ordinary calls in any 60-minute window.
LIMIT_SEARCH_CALLS = 100        # search.list specifically, in any 60-minute window.
LIMIT_UPLOAD_CALLS = 100        # videos.insert specifically, in any 60-minute window.
SAFETY_BUFFER_PERCENT = 0.95    # Calls that would pass 95% of a limit are refused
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
# In-flight reservations per bucket. Reset on commit/abort and on process exit.
_pending: dict[str, int] = {name: 0 for name in _BUCKETS}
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
    return out[-_MAX_TIMESTAMPS_PER_BUCKET:]   # keep the newest


def _warn(msg: str, *args: Any) -> None:
    """Log a warning and echo to stderr when YTMUSIC_DEBUG is set."""
    logger.warning(msg, *args)
    if os.environ.get("YTMUSIC_DEBUG"):
        with contextlib.suppress(Exception):
            print("yt_tracker: " + (msg % args if args else msg), file=sys.stderr)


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
    return data.decode("utf-8")   # UnicodeDecodeError is a ValueError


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


def _save_state_locked() -> None:
    """Atomically write all buckets to disk (temp file + os.replace)."""
    global _disk_signature
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        _warn("Cannot create tracker state directory: %s", exc)
        return

    snapshot = {name: list(_quota_state[name]) for name in _BUCKETS}

    try:
        fd, tmp_path_str = tempfile.mkstemp(
            prefix=".quota-", suffix=".json", dir=str(_STATE_PATH.parent)
        )
    except OSError as exc:
        _warn("Cannot create temp file for tracker state: %s", exc)
        return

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
        _warn("Failed to persist tracker state: %s", exc)
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)


def reload_from_disk() -> None:
    """Force a re-read of the state file. Safe to call anytime."""
    with _lock:
        _read_state_file_locked()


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
    Pre-flight quota check AND reservation. Prunes the bucket, verifies
    that adding `cost` would not cross either the soft or hard limit, and
    then adds `cost` to the in-flight `_pending` counter for that bucket.

    The reservation is held until `commit_endpoint_call` (success) or
    `abort_endpoint_call` (failure) — exactly one of them, once. A second
    thread calling this function while the first is in flight will see
    the reservation and be blocked in the same way it would be blocked by
    a committed call.

    `bypass_buffer=True` skips the 95% safety check but never the hard
    limit.

    Raises QuotaExceededException or SafetyBufferBreachedException; when
    either is raised nothing was reserved and the call must not be made.
    """
    now = time.time()
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    limit = _limit_for(endpoint_key)
    bucket = _bucket_for(endpoint_key)

    with _lock:
        _load_state_locked()
        count = _prune_locked(bucket, now)
        reserved = _pending.get(bucket, 0)
        projected = count + reserved + cost

        if projected > limit:
            raise QuotaExceededException(
                f"Hard Block: '{endpoint_key}' would exceed limit of {limit} "
                f"in the last {WINDOW_SECONDS // 60} minutes "
                f"(committed {count}, in-flight {reserved}, adding {cost})."
            )
        if not bypass_buffer and projected > (limit * SAFETY_BUFFER_PERCENT):
            raise SafetyBufferBreachedException(
                f"Buffer Block: '{endpoint_key}' reached safety threshold "
                f"({count}/{limit} committed, {reserved} in-flight, "
                f"adding {cost}, last {WINDOW_SECONDS // 60} minutes)."
            )

        _pending[bucket] = reserved + cost


def commit_endpoint_call(endpoint_key: str) -> None:
    """
    Move an in-flight reservation into the committed ledger and persist.
    Must be paired with a preceding record_endpoint_call that did not
    raise, and must not also be followed by abort_endpoint_call.

    Takes the cross-process file lock and re-reads the file first, so
    calls committed by other processes in the meantime are kept.
    """
    now = time.time()
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    bucket = _bucket_for(endpoint_key)

    with _lock, _state_file_lock():
        # Pick up commits made by other processes since we last looked.
        _read_state_file_locked()
        # Release this reservation; clamp at 0 to defend against
        # mismatched commit/abort pairs in user code.
        reserved = _pending.get(bucket, 0)
        _pending[bucket] = max(0, reserved - cost)
        _quota_state[bucket].extend([now] * cost)
        _save_state_locked()


def abort_endpoint_call(endpoint_key: str) -> None:
    """
    Release an in-flight reservation without recording a committed call.
    Never raises; it simply floors the counter at 0 if called too often.
    Do not call it after commit_endpoint_call for the same call.
    """
    cost = QUOTA_COSTS.get(endpoint_key, 1)
    bucket = _bucket_for(endpoint_key)
    with _lock:
        reserved = _pending.get(bucket, 0)
        _pending[bucket] = max(0, reserved - cost)


def get_current_usage() -> dict[str, Any]:
    """Return post-prune counts (excluding in-flight) for all three buckets,
    plus in-flight reservations, the limits and the window length."""
    with _lock:
        _load_state_locked()
        now = time.time()
        counts = _prune_all_locked(now)
        return {
            **counts,
            "in_flight": {
                "search_calls": _pending["search_timestamps"],
                "upload_calls": _pending["upload_timestamps"],
                "standard_units": _pending["standard_timestamps"],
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
            _pending[bucket] = 0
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
    # reset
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
