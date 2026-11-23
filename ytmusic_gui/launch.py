"""ytmusic_gui/launch.py: open the window, after checking that PySide6 can be loaded safely.

This file imports no Qt at the top. That way the checks below run before
any PySide6 code is loaded, and a missing PySide6 is a clear message
instead of an ImportError traceback.

Before the window opens (14.1.0):
  - it refuses to run as root (also through sudo): a window running as
    root would read your logins and write your files as root, and Qt
    loads plugins and settings that a root window should never trust;
  - only one window may be open at a time: two windows would answer the
    same downloader questions and fight over the player. A lock file in
    your private runtime folder (window.lock, 0600) holds it; the lock
    ends with the process, so a crash never leaves it stuck.
"""

import fcntl
import os
import sys
from typing import Optional

from ytmusic_cli.constants import YTMusicWrapperError, _check_libraries_for
from ytmusic_cli.hardening import _private_state_dir

_LOCK_NAME = "window.lock"
_lock_fd: Optional[int] = None          # kept open while the window runs; closing it frees the lock


def _running_as_root() -> bool:
    """True when this process runs as root (directly or through sudo). Called by: run()."""
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _take_window_lock() -> bool:
    """Hold the one-window lock; False if another window holds it.

    The lock file is opened without following a symlink (O_NOFOLLOW) in your
    private state folder, 0600. Without that folder there is no lock (a
    message says so) rather than no window.
    Called by: run().
    """
    global _lock_fd
    folder = _private_state_dir()
    if folder is None:
        print("Warning: no private folder for the one-window lock; another window could "
              "open at the same time.", file=sys.stderr)
        return True
    try:
        fd = os.open(folder / _LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        print(f"Warning: the one-window lock could not be opened ({exc.strerror}).", file=sys.stderr)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _lock_fd = fd
    return True


def _no_display() -> bool:
    """True on Linux when there is no desktop session to open a window in.

    Without one, Qt stops the whole program with a low-level message, so
    this is checked first. QT_QPA_PLATFORM set (e.g. "offscreen" in tests)
    counts as a display.
    Called by: run().
    """
    if not sys.platform.startswith("linux"):
        return False
    return not any(os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"))


def run(*, outdir: str, auth: Optional[str], use_tracker: bool) -> int:
    """Check PySide6, then open the window and wait until it closes. Returns the exit code.

        outdir       the library folder (--outdir)
        auth         a checked ytmusicapi auth file (--auth), or None
        use_tracker  False for --no-tracker

    Called by: ytmusic_cli.cli._open_window() for the `gui` command.
    """
    if _running_as_root():
        print("Error: the window does not run as root (or through sudo). Open it as your "
              "normal account.", file=sys.stderr)
        return 1
    if _no_display():
        print("Error: the window needs a desktop session (no DISPLAY or WAYLAND_DISPLAY "
              "here). Run it from your desktop, or use the commands instead.", file=sys.stderr)
        return 1
    try:
        # Refuse a PySide6 that another account could change, before loading it.
        _check_libraries_for("PySide6")
    except YTMusicWrapperError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    try:
        import PySide6  # noqa: F401 - only to find out whether it is installed
    except ImportError:
        print("Error: the window needs PySide6, which is not installed in this Python.\n"
              "Install it in your .venv:  pip install --require-hashes -r requirements.lock\n"
              "(after locking it with: python tools/lock_dependencies.py)", file=sys.stderr)
        return 1
    if not _take_window_lock():
        print("Error: the window is already open. Use that one (only one window at a time).",
              file=sys.stderr)
        return 1
    from .app import main
    return main(outdir=outdir, auth=auth, use_tracker=use_tracker)
