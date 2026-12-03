"""ytmusic_cli/state_files.py: saving the tool's small state files without losing data (section 9).

One safe way to write a JSON state file (the library index, the saved queue, the last search): flushed to
disk before the swap, so a crash or a power cut leaves the old file or the new one, never half of one. Also
the rule that a file the program could not read is never written over, and the file-identity test that
finds an entry through a link. storage.py uses it; it holds no state of its own.

Overview: Beginner Guide, chapter "ytmusic_cli/state_files.py".
"""

import contextlib
import ctypes
import errno
import functools
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .ui import get_ui

_AT_FDCWD = -100
_RENAME_NOREPLACE = 1      # Linux renameat2()
_RENAME_EXCL = 0x00000004  # macOS renamex_np()
#: errno values meaning "this file system (or system) cannot do that kind of move": try the next way.
_NOT_SUPPORTED = frozenset({errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM,
                            errno.EMLINK})


@functools.cache
def _renameat2() -> Optional[Callable[[int, bytes, int, bytes, int], int]]:
    """The system's exclusive rename as renameat2(olddirfd, old, newdirfd, new, flags), or None where there is none.

    Linux: renameat2() with RENAME_NOREPLACE. macOS: renamex_np() with RENAME_EXCL, wrapped to the same
    shape (the directory arguments are always AT_FDCWD here). None on an old glibc or anything else.
    Called by: _move_no_replace().
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            native = libc.renamex_np
            native.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
            native.restype = ctypes.c_int
            return lambda _fd1, old, _fd2, new, _flags: int(native(old, new, _RENAME_EXCL))
        func = libc.renameat2
    except (OSError, AttributeError):
        return None
    func.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    func.restype = ctypes.c_int
    return func


def _move_no_replace(src: Path, dst: Path) -> None:
    """Rename `src` to `dst`, never overwriting: FileExistsError when `dst` is taken, the file stays at `src`.

    os.replace overwrites whatever took `dst` in the meantime (another job, another program). In order:
      1. the system's exclusive rename (Linux renameat2 RENAME_NOREPLACE, macOS renamex_np RENAME_EXCL):
         one atomic step that fails if the name is taken;
      2. a hard link to `dst` (fails if taken), then `src` is removed;
      3. for a file system with neither (exFAT, vfat, SMB, some FUSE): `dst` is claimed with an empty
         file made new (O_EXCL, fails if taken), and `src` then replaces that placeholder.
    Step 3 can only lose against a program that itself overwrites the placeholder. Any other OSError is
    raised as it is, with `src` left in place.
    Called by: library_moves._put_back(), library_moves.sweep_leftovers(), notes_bundle._copy_member().
    """
    func = _renameat2()
    if func is not None:
        if func(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE) == 0:
            return
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(err, os.strerror(err), str(dst))
        if err not in _NOT_SUPPORTED:
            raise OSError(err, os.strerror(err), str(src))
    try:
        os.link(src, dst, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _NOT_SUPPORTED:
            raise
    else:
        with contextlib.suppress(OSError):   # if this fails both names hold the file; the sweep removes the extra
            src.unlink()
        return
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        placeholder = os.fstat(fd)
    finally:
        os.close(fd)
    try:
        os.replace(src, dst)
    except BaseException:
        with contextlib.suppress(OSError):   # remove only our own empty placeholder, never a file put there since
            st = os.lstat(dst)
            if (st.st_dev, st.st_ino, st.st_size) == (placeholder.st_dev, placeholder.st_ino, 0):
                dst.unlink()
        raise


def _write_json_atomic(path: Path, payload: Any, *, prefix: str) -> None:
    """Write `payload` as JSON to `path`: a crash leaves the old file or the new one, never half of one.

    The data is written to a temporary file in the same folder, flushed to the disk (fsync), swapped into
    place with os.replace, and the folder is flushed too, so a power cut right after cannot bring back the
    old file or leave an empty one. Before 15.0.2 only the cookie files were flushed; an index or queue
    that came back empty after a power cut was then read as "no downloads" (see _may_replace).
    The temporary file is removed when anything fails. Raises OSError or ValueError, like json.dump.
    Called by: LibraryIndex._save_locked(), PersistentQueue._save_locked(), LastSearchCache.save().
    """
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=str(path.parent))
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
    with contextlib.suppress(OSError):          # best effort: some systems cannot flush a folder
        folder_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(folder_fd)
        finally:
            os.close(folder_fd)


def _same_file(path: str, identity: Optional[tuple[int, int]]) -> bool:
    """True when `path` is the very file `identity` (device, inode) names, however the path is spelled.

    A link in the path, or another spelling of it (letter case on a Mac's APFS), still reaches the same file.
    Called by: LibraryIndex.repoint(), PersistentQueue.retarget().
    """
    if identity is None or not path.startswith("/"):
        return False
    try:
        st = os.stat(path)
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == identity


def _file_identity(path: Path) -> Optional[tuple[int, int]]:
    """(device, inode) of the file at `path`, or None when it cannot be looked at.

    Called by: LibraryIndex.repoint(), PersistentQueue.retarget().
    """
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _may_replace(path: Path, status: str, label: str) -> bool:
    """True when a state file may be written over; False (after a warning) when that would lose data.

    `status` is what _load_json_status() said when the file was last read:
      "unreadable"  the file is there but could not be read, so what it holds is unknown. Nothing is
                    written; the person is told, and the change is not saved (the file is left as it is).
      "damaged"     the file is not valid JSON. It is moved aside as <name>.damaged-<time>-<pid> (kept, so it
                    can be looked at or repaired by hand) and a new file may be started.
      anything else the file is ours to replace.
    Before 15.0.2 an index that could not be read was treated as empty and the next save wrote a file with
    one entry, so a library of 300 tracks silently became 1.
    Called by: LibraryIndex._save_locked(), PersistentQueue._save_locked().
    """
    if status == "unreadable":
        get_ui().say(f"Warning: the {label} ({path}) could not be read, so it was NOT overwritten and this change "
                     "was not saved. Check that the file is a normal file you can read, then run the command again.",
                     error=True)
        return False
    if status == "damaged":
        stem = f"{path.name}.damaged-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        aside = path.with_name(stem)
        for number in range(1, 100):         # never replace an earlier damaged copy, even from the same second
            if not os.path.lexists(aside):
                break
            aside = path.with_name(f"{stem}-{number}")
        try:
            os.replace(path, aside)
        except FileNotFoundError:
            return True                      # another copy of the tool moved it first
        except OSError as exc:
            get_ui().say(f"Warning: the {label} ({path}) is damaged and could not be moved aside ({exc.strerror}), "
                         "so this change was not saved.", error=True)
            return False
        get_ui().say(f"Warning: the {label} was damaged (it is not valid JSON). It was kept as {aside}; "
                     "a new one is started, so earlier entries are missing until you restore them from it.",
                     error=True)
    return True
