"""ytmusic_cli/library_moves.py: moving a downloaded file into the library, and cleaning up (section 8).

The file moves of a download and their undo, and the sweep that removes leftovers of an interrupted run.
download.py calls it; it never starts yt-dlp.

Overview: Beginner Guide, chapter "ytmusic_cli/library_moves.py".
"""

import contextlib
import ctypes
import ctypes.util
import errno
import os
import re
import secrets
import shutil
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .constants import CONVERT_TEMP_RE, FALLBACK_ALBUM, FALLBACK_ARTIST, YTMusicWrapperError
from .hardening import _clamp_text
from .job_notes import note
from .storage import _normalize_category, LibraryIndex
from .download_types import TrackTask, _TrackNames, _TrackResult


def _category_paths(library_root: Path, artist: str, album: str) -> Path:
    """The folder a track belongs in: <library>/<Artist>/<Album>.

    Called by: _move_into_library().
    """
    return (library_root / _normalize_category(artist, FALLBACK_ARTIST)
            / _normalize_category(album, FALLBACK_ALBUM))


def _move_into_category(src: Path, dest_dir: Path, library_root: Path) -> Path:
    """Move a finished file from staging into its Artist/Album folder.

    Adds " (2)", " (3)" ... instead of overwriting a different file.

    Called by: _move_into_library().
    """
    resolved_dest = dest_dir.resolve(strict=False)
    resolved_root = library_root.resolve(strict=True)
    try:
        resolved_dest.relative_to(resolved_root)
    except ValueError as exc:
        raise YTMusicWrapperError(
            f"Refusing to write outside library root: {dest_dir}"
        ) from exc
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / src.name
    if target.exists() and target.resolve() == src.resolve():
        return target                                  # already in place
    stem, suffix = target.stem, target.suffix
    candidates = [target] + [dest_dir / f"{stem} ({n}){suffix}" for n in range(2, 1000)]
    for candidate in candidates:
        # The name is taken by creating the file (O_EXCL: it fails if anything is there, a link too), so
        # two downloads of the same title that finish together get different names. Checking exists() first
        # and moving after left a gap in which both chose the same free name and the second replaced the first.
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        try:
            shutil.move(str(src), str(candidate))        # replaces only the empty file we just made
        except BaseException:
            with contextlib.suppress(OSError):
                candidate.unlink()
            raise
        return candidate
    raise YTMusicWrapperError(f"Too many collisions for {target.name}")


# A leftover from an interrupted run is removed only once it is this old, so a download
# still running in another terminal is never touched.
_LEFTOVER_AGE_SECONDS = 6 * 60 * 60
_BACKUP_NAME_RE = re.compile(r"^\.(.+)\.[0-9a-f]{8}\.old\Z")   # .<file name>.<8 hex digits>.old
_INDEX_TEMP_NAME_RE = re.compile(r"^\.yt-index-[A-Za-z0-9_]{8}\.json\Z")   # the temp file of a library-index save (tempfile.mkstemp)
_TAG_TEMP_NAME_RE = re.compile(r"\.(?:retag|notetag)\.[A-Za-z0-9]+\Z")  # <stem>.<hex>.retag.<ext> or <stem>.<hex>.notetag.<ext>


@dataclass
class _MoveUndo:
    """What _undo_move() needs to put the library back as it was before one track's move.

    final_path        the new file
    replace_path      the file it replaced, if any; backup is that file, moved aside
    previous          the index entry before the move (None: there was none)
    made_folders      the album and artist folders the move created, album first

    Built by: _download_track().
    """
    video_id: str
    final_path: Path
    replace_path: Optional[Path]
    backup: Optional[Path]
    previous: Optional[dict[str, Any]]
    made_folders: tuple[Path, ...]


def _put_back(backup: Optional[Path], replace_path: Optional[Path]) -> None:
    """Move a replaced file's backup back to its name. A failure is said loudly; the backup is kept.

    Called by: _move_into_library(), _undo_move().
    """
    if backup is None or replace_path is None:
        return
    try:
        os.replace(backup, replace_path)
    except OSError as exc:
        note(f"  [undo] could not put the old file back; it is kept at {backup}: {exc}")


def _move_into_library(task: TrackTask, lib: "LibraryIndex", names: _TrackNames, produced: Path, *,
                       replace_path: Optional[Path]) -> tuple[Optional[_TrackResult], Path, Optional[Path]]:
    """Step 3: move the file to <library>/<Artist>/<Album>/. The index is not changed here.

    Returns (None, the new file's path, the backup of the file it replaced or None), or
    (the failed result, Path(), None). When replacing (replace_path), the old file is first
    renamed to a hidden backup. A failed move puts it back, and so does Ctrl-C during the move.
    _finish_move() removes the backup once the track is finished.
    Called by: _download_track().
    """
    library_root = Path(task.library_root)
    backup: Optional[Path] = None
    if replace_path is not None:
        backup = replace_path.with_name(f".{replace_path.name}.{secrets.token_hex(4)}.old")
        try:
            os.replace(replace_path, backup)
        except OSError:
            backup = None
    try:
        dest_dir = _category_paths(library_root, names.folder_artist, names.folder_album)
        final_path = _move_into_category(produced, dest_dir, library_root)
    except (OSError, YTMusicWrapperError) as exc:
        _put_back(backup, replace_path)
        return (task.url, False, f"move failed: {_clamp_text(str(exc), 200)}", None), Path(), None
    except BaseException:
        _put_back(backup, replace_path)   # Ctrl-C during the move: the old file comes back
        raise
    return None, final_path, backup


def _finish_move(undo: _MoveUndo) -> None:
    """The track is finished, so the replaced file's backup is no longer needed and is removed.

    Called by: _download_track().
    """
    if undo.backup is None:
        return
    try:
        undo.backup.unlink(missing_ok=True)
    except OSError as exc:
        note(f"  [undo] could not remove the old file's backup {undo.backup}: {exc}")


def _undo_move(lib: "LibraryIndex", undo: _MoveUndo) -> None:
    """Put the library back as it was before the track was moved in.

    Used when the tag step is cut short (Ctrl-C or an error), or when the user chose
    "Replace": the index entry is restored, the new file is deleted, the replaced file
    is moved back from its backup, and the folders the move created are removed if empty.
    A step that fails is said loudly. Called by: _download_track().
    """
    lib.restore_entry(undo.video_id, undo.previous)
    try:
        undo.final_path.unlink(missing_ok=True)
    except OSError as exc:
        note(f"  [undo] could not delete {undo.final_path}: {exc}")
    _put_back(undo.backup, undo.replace_path)
    for folder in undo.made_folders:
        with contextlib.suppress(OSError):
            folder.rmdir()   # succeeds only when the folder is empty


# A hard link is refused, not failed, on drives that have none (exFAT, FAT32, many SMB shares).
_NO_LINK_ERRNOS = frozenset(e for e in (errno.EPERM, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", None),
                                        errno.EXDEV, errno.EMLINK) if e is not None)


def _rename_no_replace(src: Path, dst: Path) -> None:
    """Rename `src` to `dst`, raising FileExistsError instead of overwriting a file already there.

    For drives without hard links. Uses the system's own exclusive rename (macOS renamex_np with
    RENAME_EXCL, Linux renameat2 with RENAME_NOREPLACE), so the "is the name free" check and the rename
    are one step. Where neither is offered by the system or the drive, it checks then renames: a file
    appearing in that instant could be replaced, which only a second program writing the same hidden
    name at once could cause.
    Called by: _restore_backup().
    """
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    src_b, dst_b = os.fsencode(src), os.fsencode(dst)
    result: Optional[int] = None
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(src_b, dst_b, ctypes.c_uint(0x00000004))              # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src_b, -100, dst_b, ctypes.c_uint(1))           # AT_FDCWD, RENAME_NOREPLACE
    if result is not None:
        if result == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, os.strerror(err), str(dst))
        if err not in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)):
            raise OSError(err, os.strerror(err), str(src))
    if os.path.lexists(dst):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    os.rename(src, dst)


def _restore_backup(path: Path, original: Path) -> None:
    """Put the backup `path` back at `original` without ever overwriting a file that took that name since.

    A hard link is tried first (it fails if the name is taken); on a drive without hard links, an
    exclusive rename. Raises FileExistsError when `original` exists, OSError on other failures.
    Called by: sweep_leftovers().
    """
    try:
        os.link(path, original, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _NO_LINK_ERRNOS:
            raise
        _rename_no_replace(path, original)
        return
    path.unlink()


def _is_convert_leftover(path: Path) -> bool:
    """True when `path` is an unfinished `convert` temporary file this user owns (name pattern, ordinary file).

    Called by: sweep_leftovers(), convert.sweep_temp_files().
    """
    if not CONVERT_TEMP_RE.match(path.name):
        return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()


def sweep_leftovers(library_root: Path, *, now: Optional[float] = None) -> list[str]:
    """Clean up what an interrupted run left in the library, if it is old enough.

    Only items older than _LEFTOVER_AGE_SECONDS are touched:
      * .yt-staging-* folders (a download that never finished) are deleted;
      * *.retag.<ext> and *.notetag.<ext> files (a retag or note-tag copy cut short) are deleted;
      * .<hex>.converting.<format> files (a `convert` that was cut short) you own are deleted;
      * .yt-index-XXXXXXXX.json files in the library folder itself (an index save cut short) are deleted;
      * .<name>.<hex>.old backups (a replaced file moved aside): if the original name is
        free, the backup is put back; if it is in use, the new file is there and the
        backup is deleted.
    Only items YOU own are touched (a file with such a name made by another account is left, and said so).
    Putting a backup back never overwrites: it links the backup to the original name, which fails if that
    name has been taken in the meantime (then the new file stays and the backup is deleted).
    Links are never followed or removed. Every action and every failure is reported with
    note(). Returns the actions taken. Called by: download_tracks(), DownloaderSession._sweep_once().
    """
    actions: list[str] = []
    if not library_root.is_dir():
        return actions
    cutoff = (time.time() if now is None else now) - _LEFTOVER_AGE_SECONDS

    def old_enough(path: Path) -> bool:
        """True when `path` was last changed or renamed before the cutoff; False if it cannot be read.

        Both times are used: renaming a file (os.replace into a backup name) keeps its old modification
        time but sets its change time (st_ctime), so a backup made a second ago of a month-old track must
        not look a month old.
        Called by: sweep_leftovers() (every leftover candidate).
        """
        try:
            st = os.lstat(path)
            return max(st.st_mtime, st.st_ctime) <= cutoff
        except OSError:
            return False

    me = os.geteuid()

    def foreign(path: Path) -> bool:
        """True when `path` is owned by another account (or cannot be read): the sweep leaves it alone.

        Called by: sweep_leftovers() (before every deletion or restore).
        """
        try:
            return os.lstat(path).st_uid != me
        except OSError:
            return True

    for dirpath, dirnames, filenames in os.walk(library_root):
        here = Path(dirpath)
        for name in list(dirnames):
            path = here / name
            if not name.startswith(".yt-staging-") or not old_enough(path):
                continue
            dirnames.remove(name)   # never walk into a leftover
            if path.is_symlink():
                note(f"  [cleanup] left {path}: it is a link, not a folder the tool made")
                continue
            if foreign(path):
                note(f"  [cleanup] left {path}: it belongs to another account")
                continue
            try:
                shutil.rmtree(path)
                actions.append(f"deleted the unfinished download folder {path}")
            except OSError as exc:
                note(f"  [cleanup] could not delete {path}: {exc}")
        for name in filenames:
            path = here / name
            backup = _BACKUP_NAME_RE.match(name)
            index_temp = here == library_root and _INDEX_TEMP_NAME_RE.match(name) is not None
            if not (backup or index_temp or _TAG_TEMP_NAME_RE.search(name) or _is_convert_leftover(path)) or not old_enough(path):
                continue
            if path.is_symlink():
                note(f"  [cleanup] left {path}: it is a link, not a file the tool made")
                continue
            if foreign(path):
                note(f"  [cleanup] left {path}: it belongs to another account")
                continue
            try:
                if backup is not None:
                    original = here / backup.group(1)
                    try:
                        # Never overwrites: a file that took the name since is kept and the backup deleted.
                        _restore_backup(path, original)
                    except FileExistsError:
                        path.unlink()
                        actions.append(f"deleted the leftover {path}")
                    else:
                        actions.append(f"put the old file back at {original}")
                else:
                    path.unlink()
                    actions.append(f"deleted the leftover {path}")
            except OSError as exc:
                note(f"  [cleanup] could not clean up {path}: {exc}")
    for line in actions:
        note(f"  [cleanup] {line}")
    return actions
