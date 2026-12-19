"""ytmusic_cli/local_trash.py: move a file to the Trash (Linux: the freedesktop.org Trash specification; Mac: ~/.Trash).

Overview: Beginner Guide, chapter "ytmusic_cli/local_trash.py".

Used when a local original may go once its Drive copy is verified (`gdrive upload --convert-to ... --replace`).
Nothing in this tool ever deletes a file for good: if a file cannot be put in the Trash it is KEPT, and the
caller says so.

The rules of the specification that matter here:
    * a file on the same file system as your home folder goes to $XDG_DATA_HOME/Trash (default
      ~/.local/share/Trash): the file into `files/`, a small `info/NAME.trashinfo` beside it that records the
      original path (percent-encoded) and the date, so a file manager can "Restore" it;
    * a file on another file system (a USB drive) goes to that drive's own trash, never copied across drives:
      `$topdir/.Trash/$uid` when `.Trash` exists, is a real folder (no link) and has the sticky bit, else
      `$topdir/.Trash-$uid`; the recorded path is then relative to $topdir;
    * the name inside the Trash is made unique by creating the .trashinfo with O_EXCL first (so two
      programs never take the same name), then renaming the file; if the rename fails the .trashinfo is removed;
    * the Trash folders are made 0700 and must belong to you and not be links.
The function checks the file is the one the caller saw (device and inode) and a regular file, so a swapped-in
link is never moved.

On a Mac (one file for both copies, so the branch is here): a file on the same drive as your home folder is
renamed into ~/.Trash. macOS keeps no .trashinfo, so Finder's Put Back does not know it; drag it back out to
restore it. A file on another drive is KEPT (macOS's per-drive /Volumes/X/.Trashes folders are made by
Finder, and nothing is copied across drives). If macOS does not let the tool use the Trash (it protects
~/.Trash), the file is kept and the message says why.
"""

import os
import stat
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from .constants import YTMusicWrapperError
from .hardening import _clamp_text

_TRASH_TRIES = 1000                    # "name", "name.1" ... before giving up


def _mount_point(path: Path) -> Path:
    """The top folder of the file system `path` is on. Called by: _trash_folders(), _mac_trash_folder()."""
    current = path.resolve() if path.exists() else path
    while not os.path.ismount(current) and current != current.parent:
        current = current.parent
    return current


def _device_of(path: Path) -> int:
    """The device number of `path`, or of its nearest folder that exists (the Trash may not exist yet).

    Called by: _trash_folders(), _mac_trash_folder().
    """
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return os.stat(current).st_dev


def _private_folder(path: Path) -> Path:
    """Make `path` (0700) if needed and check it is a real folder of yours, not a link; return it.

    Called by: _trash_folders(), _mac_trash_folder().
    """
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(path)
    except OSError as exc:
        raise YTMusicWrapperError(f"the Trash folder cannot be used ({exc.strerror or type(exc).__name__})") from None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise YTMusicWrapperError("the Trash folder is not a folder of yours (or it is a link), so it was not used")
    if info.st_mode & 0o077:
        path.chmod(0o700)
    return path


def _trash_folders(source: Path, home_trash: Path) -> tuple[Path, Path, Optional[Path]]:
    """(files folder, info folder, topdir or None) for `source`: the home Trash, or the drive's own Trash.

    Called by: trash_file().
    """
    topdir = _mount_point(source)
    try:
        same_drive = os.stat(topdir).st_dev == _device_of(home_trash)
    except OSError:
        same_drive = False
    if same_drive:
        base = _private_folder(home_trash)
        return _private_folder(base / "files"), _private_folder(base / "info"), None
    shared = topdir / ".Trash"
    try:
        info = os.lstat(shared)
        usable = stat.S_ISDIR(info.st_mode) and bool(info.st_mode & stat.S_ISVTX) and not stat.S_ISLNK(info.st_mode)
    except OSError:
        usable = False
    base = _private_folder(shared / str(os.getuid())) if usable else _private_folder(topdir / f".Trash-{os.getuid()}")
    return _private_folder(base / "files"), _private_folder(base / "info"), topdir


def _on_mac() -> bool:
    """True on macOS (read each time, so the tests can try both branches). Called by: trash_file(),
    _default_home_trash()."""
    return sys.platform == "darwin"


def _default_home_trash() -> Path:
    """The Trash a file on the home drive goes to: ~/.Trash on a Mac, else $XDG_DATA_HOME/Trash.

    Called by: trash_file().
    """
    if _on_mac():
        return Path.home() / ".Trash"
    data = os.environ.get("XDG_DATA_HOME", "")
    return (Path(data) if data.startswith("/") else Path.home() / ".local" / "share") / "Trash"


def _mac_trash_folder(source: Path, home_trash: Path) -> Path:
    """The folder a Mac file goes to: `home_trash` when `source` is on the same drive, else YTMusicWrapperError.

    Called by: trash_file().
    """
    try:
        same_drive = os.stat(_mount_point(source)).st_dev == _device_of(home_trash)
    except OSError:
        same_drive = False
    if not same_drive:
        raise YTMusicWrapperError("on a Mac only files on the same drive as your home folder are moved to the "
                                  "Trash; it was kept")
    return _private_folder(home_trash)


def _info_text(recorded: str) -> bytes:
    """The text of a .trashinfo: the original path (percent-encoded) and the local date and time.

    Called by: trash_file().
    """
    when = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    return f"[Trash Info]\nPath={quote(recorded, safe='/')}\nDeletionDate={when}\n".encode("ascii")


def trash_file(path: Path, expect: Optional[tuple[int, int]] = None, *, home_trash: Optional[Path] = None) -> Path:
    """Move the regular file `path` into the Trash and return where it went; raise YTMusicWrapperError if it cannot.

    `expect` is (device, inode) of the file the caller checked; a different file, a link or a non-regular
    file is refused. The file is never copied and never deleted: it is renamed into the Trash on its own
    file system or it stays where it is.
    Called by: gdrive_queue.UploadQueue._replace_local().
    """
    absolute = Path(os.path.abspath(path))
    try:
        before = os.lstat(absolute)
    except OSError:
        raise YTMusicWrapperError("the file is not there to be moved to the Trash") from None
    if not stat.S_ISREG(before.st_mode):
        raise YTMusicWrapperError("only an ordinary file (not a link) is moved to the Trash")
    if expect is not None and (before.st_dev, before.st_ino) != expect:
        raise YTMusicWrapperError("the file is not the one that was checked, so it was not moved to the Trash")
    if home_trash is None:
        home_trash = _default_home_trash()
    info_dir: Optional[Path]
    if _on_mac():
        files_dir, info_dir, payload = _mac_trash_folder(absolute, home_trash), None, b""
    else:
        files_dir, info_dir, topdir = _trash_folders(absolute, home_trash)
        payload = _info_text(str(absolute.relative_to(topdir)) if topdir is not None else str(absolute))
    for number in range(_TRASH_TRIES):
        name = absolute.name if number == 0 else f"{absolute.name}.{number}"
        info_path = info_dir / f"{name}.trashinfo" if info_dir is not None else None
        if info_path is not None:
            try:
                fd = os.open(info_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except FileExistsError:
                continue
            except OSError as exc:
                raise YTMusicWrapperError(f"the Trash could not be written ({exc.strerror or type(exc).__name__})") from None
        try:
            if info_path is not None:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
            target = files_dir / name
            if os.path.lexists(target):
                _forget(info_path)
                continue
            now = os.lstat(absolute)
            if (now.st_dev, now.st_ino) != (before.st_dev, before.st_ino):
                raise YTMusicWrapperError("the file changed just before it was moved, so it was not moved to the Trash")
            os.rename(absolute, target)
        except YTMusicWrapperError:
            _forget(info_path)
            raise
        except OSError as exc:
            _forget(info_path)
            raise YTMusicWrapperError(f"the file could not be moved to the Trash ({exc.strerror or type(exc).__name__}); "
                                      f"it was kept: {_clamp_text(absolute.name, 80)}") from None
        return target
    raise YTMusicWrapperError("the Trash already holds too many files with that name")


def _forget(info_path: Optional[Path]) -> None:
    """Remove a .trashinfo that was reserved but not used (its file was not moved); None (a Mac) does nothing.

    Called by: trash_file().
    """
    if info_path is None:
        return
    try:
        os.unlink(info_path)
    except OSError:
        pass
