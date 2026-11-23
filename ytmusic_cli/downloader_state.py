"""ytmusic_cli/downloader_state.py: the background downloader's small state files and the notice banners (part of section 8b).

_dl_file() names the downloader's files in your private state folder;
the notice functions show, at the start of a command, that downloads
finished or that questions are waiting. Kept apart from background.py so
that commands which only show the banners do not load the downloader.
"""

import contextlib
import sys
from pathlib import Path

from .constants import (
    _ALBUMFILL_TEXT, _ATTENTION_TEXT, _DL_ALBUMFILL_NAME, _DL_ATTENTION_NAME,
    YTMusicWrapperError,
)
from .hardening import _private_state_dir, _read_small_file, _trace
from .storage import _file_lock
from .cookie_files import _atomic_write_private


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
    Called by: _announce_command(), for every command except help, gui and
    `download --status` / `--stop`.
    """
    for kind, (_name, text) in _NOTICES.items():
        if not _notice_active(kind):
            continue
        print("\n" + text + "\n", file=sys.stderr)
        _trace("_show_notice_banners", f"the {kind} banner was shown")
        if kind == "albumfill":
            with contextlib.suppress(YTMusicWrapperError):
                _notice_set("albumfill", False)
