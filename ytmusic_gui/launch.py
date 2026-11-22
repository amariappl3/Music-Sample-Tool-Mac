"""ytmusic_gui/launch.py: open the window, after checking that PySide6 can be loaded safely.

This file imports no Qt at the top. That way the checks below run before
any PySide6 code is loaded, and a missing PySide6 is a clear message
instead of an ImportError traceback.
"""

import os
import sys
from typing import Optional

from ytmusic_cli.constants import YTMusicWrapperError, _check_libraries_for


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

    Called by: ytmusic_cli.cli.main() for the `gui` command.
    """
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
    from .app import main
    return main(outdir=outdir, auth=auth, use_tracker=use_tracker)
