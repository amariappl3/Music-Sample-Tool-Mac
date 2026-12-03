"""ytmusic_cli/storage.py: files the program keeps between runs.

Overview: Beginner Guide, chapter "ytmusic_cli/storage.py".
"""


import contextlib
import json
import os
import random
import re
import socket
import stat
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _AUDIO_EXTS, _CONTROL_RE, _DEFAULT_LIBRARY, _INDEX_NAME, _LAST_SEARCH_NAME,
    _LAST_SEARCH_TTL, _MAX_FS_COMPONENT_BYTES, _MAX_INDEX_FILE_BYTES, _MAX_INPUT, _MAX_QUERY, _QUEUE_NAME, _RAW_ID_RE,
    _START_LOCK_NAME, _START_LOCK_WAIT, _TRANSIENT_MARKERS, _UNSAFE_FS_CHARS,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_not_symlink, _expand_user, _is_valid_id, _load_json_status, _private_state_dir,
    _read_small_file,
    _safe_int, _safe_json_load, _safe_socket_path, _safe_terminal_text, _strip_control,
    _strip_invisible, _trace,
    normalize_kind, song_url,
)
from .models import QueueEntry, SearchResult
from .ui import get_ui

try:
    import fcntl
except ImportError:  # pragma: no cover - only on non-POSIX systems
    # An error the tool can show, not sys.exit(): importing this module must never end the program by itself.
    raise YTMusicWrapperError("This tool needs Linux or macOS ('fcntl' is unavailable here).") from None


# ============================================================================
# 5d. RETRIES, FILE LOCKS, PRIVATE STATE AND THE "WHICH MPV IS OURS" RECORD
# ============================================================================

def _is_transient(exc: BaseException) -> bool:
    """True if an error is worth retrying (rate limit, timeout, server error).

    Called by: YouTubeMusic._call().
    """
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    if isinstance(exc, (TimeoutError, ConnectionError, socket.timeout)):
        return True
    if isinstance(exc, (FileNotFoundError, PermissionError, ValueError, KeyError, TypeError)):
        return False
    if isinstance(exc, OSError):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


@contextlib.contextmanager
def _file_lock(lock_path: Path):
    """Hold an exclusive lock on `lock_path` for the length of a `with` block.

    Called by: _dl_start_session(), _save_report(), _notice_set(), NotesStore.set(), LastSearchCache.load(),
        LastSearchCache.save(), LibraryIndex.entry_copy(), LibraryIndex.lookup(), LibraryIndex.record(),
        LibraryIndex.repoint(), LibraryIndex.restore_entry(), PersistentQueue.add(), PersistentQueue.clear(),
        PersistentQueue.entries(), PersistentQueue.insert(), PersistentQueue.reconcile_on_startup(),
        PersistentQueue.refresh_targets(), PersistentQueue.remove(), PersistentQueue.replace_all(),
        PersistentQueue.retarget(), PersistentQueue.session_id(), PersistentQueue.set_session_id(),
        PersistentQueue.shuffle(), PersistentQueue.shuffle_saved(), PersistentQueue.undo_shuffle().
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    # O_NOFOLLOW: a symlink planted where the lock file should be makes the
    # open fail instead of locking (or creating) some other file.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags, 0o600)
    except OSError:
        if lock_path.is_symlink():
            raise YTMusicWrapperError(
                f"Refusing to use symlinked lock file: {lock_path.name}"
            ) from None
        raise
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


# Within one process the lock may be taken twice (refresh() calls
# open_persistent()); a second flock() on a new file handle would wait for
# itself forever, so nested uses only count up.
_start_lock_depth = 0
_start_lock_guard = threading.RLock()


@contextlib.contextmanager
def _mpv_start_lock():
    """Let only one copy of the tool at a time start the kept-alive mpv.

    The problem it solves: two commands run at the same moment, both see
    that no kept-alive mpv is running, and both start one. Inside this
    `with` block, "is one running? if not, start it and record it" happens
    as one step; a second copy waits here, then finds the first copy's mpv
    and reuses it.

    How: an exclusive flock() on <private state folder>/mpv-start.lock.
      - The operating system frees the lock if the holder exits or crashes,
        so it can never stay stuck.
      - A copy waits at most _START_LOCK_WAIT (30 s); then it prints a
        warning and goes ahead without the lock (the old behaviour) rather
        than hanging.
      - Taking it again inside the same process just counts up (refresh()
        holds it while it calls open_persistent()).
      - With no private state folder there is no lock (the old behaviour).
      - The time limit is for other COPIES of the tool. A second thread of this same process
        waits at the in-process lock until the first thread leaves the block, with no time limit
        of its own; the first thread's work (starting or finding mpv) is itself time-bounded.
    Called by: MpvSession.refresh(), MpvSession.open_persistent() (kept-alive
    mode only).
    """
    global _start_lock_depth
    with _start_lock_guard:
        if _start_lock_depth:
            _start_lock_depth += 1
            try:
                yield
            finally:
                _start_lock_depth -= 1
            return
        fd = None
        base = _private_state_dir()
        if base is not None:
            with contextlib.suppress(OSError):
                fd = os.open(base / _START_LOCK_NAME,
                             os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if fd is not None:
            deadline = time.monotonic() + _START_LOCK_WAIT
            told = False
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if not told:
                        _trace("_mpv_start_lock",
                               "another copy of the tool is starting mpv: waiting for it")
                        told = True
                    if time.monotonic() >= deadline:
                        get_ui().say(f"Warning: waited {_START_LOCK_WAIT:.0f} s for another copy of "
                              "the tool to finish starting mpv; going ahead without "
                              "waiting.", error=True)
                        os.close(fd)
                        fd = None
                        break
                    time.sleep(0.1)
        _start_lock_depth = 1
        try:
            yield
        finally:
            _start_lock_depth = 0
            if fd is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)


def _last_socket_file() -> Optional[Path]:
    """Path of the file that remembers which mpv socket is "ours".

    Called by: _clear_last_socket(), _read_last_socket_text(),
    _write_last_socket().
    """
    base = _private_state_dir()
    return base / "last-socket" if base is not None else None


def _write_last_socket(sock_path: Path) -> None:
    """Remember `sock_path` as the kept-alive mpv. Called after mpv starts.

    Called by: MpvSession._open_persistent_now(), MpvSession.refresh().
    """
    record = _last_socket_file()
    if record is None:
        return
    try:
        fd, tmp = tempfile.mkstemp(prefix=".last-", dir=str(record.parent))
    except OSError:
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(sock_path))
        os.replace(tmp, record)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


_ONCE_A_DAY_KEY_RE = re.compile(r"^[a-z][a-z-]{0,30}\Z")


def _say_once_a_day(key: str, message: str) -> None:
    """Say a warning about a lasting condition at most once a day (per `key`). 14.1.3_Mac.

    Some problems last (psutil missing on a Mac, FileVault off). Saying them
    on every command would bury everything else; never saying them would
    be a silent error. So the warning is said, and a stamp file
    (.said-<key> in your private state folder, 0600) remembers when; it is
    said again after 24 hours. Without a private folder it is said every time.
    Called by: cookie_files._warn_disk_not_encrypted(), mpv_cleanup._orphan_scan().
    """
    if not _ONCE_A_DAY_KEY_RE.match(key):
        raise ValueError(f"bad once-a-day key: {key!r}")
    base = _private_state_dir()
    stamp = base / f".said-{key}" if base is not None else None
    now = time.time()
    if stamp is not None:
        with contextlib.suppress(OSError):
            st = os.lstat(stamp)
            if stat.S_ISREG(st.st_mode) and now - st.st_mtime < 24 * 3600:
                return
    get_ui().say(message, error=True)
    if stamp is None:
        return
    try:
        fd = os.open(stamp, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        os.utime(stamp, (now, now))
    except OSError as exc:
        _trace("_say_once_a_day", f"could not stamp {key}: {exc.strerror or exc}")


def _read_last_socket_text() -> Optional[str]:
    """Read the remembered socket path as text, or None.

    Called by: MpvSession.refresh(), _read_last_socket().
    """
    record = _last_socket_file()
    data = None
    if record is not None:
        data = _read_small_file(record, _MAX_INPUT * 4, require_owner=True)
    if data is None:
        return None
    return data.decode("utf-8", "replace").strip() or None


def _read_last_socket() -> Optional[Path]:
    """Return the remembered socket path if it still passes _safe_socket_path().

    Called by: playback.MpvSession.reconnect(), PersistentQueue.reconcile_on_startup(),
    mpv_cleanup._reachable_live_socket().
    """
    text = _read_last_socket_text()
    if not text or len(text) > _MAX_INPUT or _CONTROL_RE.search(text):
        return None
    p = Path(text)
    return p if _safe_socket_path(p) else None


def _clear_last_socket() -> None:
    """Forget the remembered mpv socket.

    Called by: player_quit(), queue_start(), MpvSession.reconnect(), MpvSession.refresh(),
        MpvSession.shutdown().
    """
    record = _last_socket_file()
    if record is not None:
        with contextlib.suppress(OSError):
            record.unlink(missing_ok=True)


# ============================================================================
# 5f. LIBRARY FOLDER, FILE NAMES AND ALBUM MATCHING
# ============================================================================

def sanitize_fs_component(name: str, fallback: str = "_") -> str:
    """Make text safe to use as one file or folder name.

    Called by: _normalize_category().
    """
    name = _strip_control(_strip_invisible(str(name or ""))).strip()
    name = _UNSAFE_FS_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ")
    if name.startswith("."):
        name = "_" + name[1:]
    name = (name.encode("utf-8")[:_MAX_FS_COMPONENT_BYTES]
            .decode("utf-8", "ignore").rstrip(". "))
    return fallback if name in ("", ".", "..") else (name or fallback)


_WARNED_ROOTS: set[str] = set()


def library_root_from_arg(value: Optional[str]) -> Path:
    """Turn --outdir into the library folder, creating it if needed.

    Refuses very shallow paths such as "/" or "/home". Warns when the
    folder belongs to someone else or is writable by everyone.

    Called by: YouTubeMusic.__init__(), _cmd_queue(), _watch_queue(),
    _prepare_run(), services.library_root().
    """
    if value is not None and not _strip_control(str(value)).strip():
        raise YTMusicWrapperError(
            "--outdir is empty. Give a folder, or leave --outdir out to use "
            f"{_DEFAULT_LIBRARY}.")
    raw = _strip_control(str(value)).strip() if value else _DEFAULT_LIBRARY
    if len(raw) > _MAX_INPUT:
        raise YTMusicWrapperError("Library root path is too long.")
    p = _expand_user(raw)
    try:
        p = p.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise YTMusicWrapperError(f"Library root is invalid: {exc}") from exc
    if str(p) in ("/", ""):
        raise YTMusicWrapperError("Library root cannot be the filesystem root.")
    try:
        parts = p.parts
    except OSError:
        parts = ()
    if len(parts) < 4:
        raise YTMusicWrapperError(
            f"Library root {p} is too shallow; use at least /home/<you>/<dir>."
        )
    try:
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as exc:
        raise YTMusicWrapperError(f"Cannot create library root {p}: {exc}") from exc
    with contextlib.suppress(OSError):
        st = p.stat()
        if (st.st_uid != os.getuid() or st.st_mode & 0o002) and str(p) not in _WARNED_ROOTS:
            _WARNED_ROOTS.add(str(p))
            get_ui().say(f"Warning: library folder {p} is "
                  + ("owned by another user" if st.st_uid != os.getuid()
                     else "writable by every user on this computer")
                  + "; others could alter the queue and index stored in it.", error=True)
    return p


def _normalize_category(value: str, fallback: str) -> str:
    """Folder-name form of an artist or album; `fallback` if it comes out empty.

    Called by: _category_paths(), _TrackNames.of().
    """
    cleaned = sanitize_fs_component(value or "", fallback="")
    return cleaned if cleaned else fallback


def _true_category(value: str, fallback: str) -> str:
    """Tag form of an artist or album (original punctuation kept).

    Called by: _TrackNames.of(), DownloaderSession._apply_tag_answer().
    """
    cleaned = _clamp_text(value or "")
    return cleaned if cleaned else fallback


_TITLE_FOLD = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-",
})


def _normalize_title_for_match(title: Any) -> str:
    """Reduce a title to a comparable form: lower case, no punctuation.

    Called by: YouTubeMusic.fill_from_other_versions(),
    YouTubeMusic.find_album_track(), _album_loose_plan(),
    _match_playlist_row().
    """
    text = _clamp_text(str(title or ""), 400).casefold().translate(_TITLE_FOLD)
    text = text.replace("-", " ")
    text = re.sub(r"[!-/:-@\[-`{-~]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _row_track_number(row: dict[str, Any]) -> Optional[int]:
    """The positive track number of an album or playlist row, or None.

    Called by: _album_report_from_page(), _match_playlist_row().
    """
    value = row.get("trackNumber")
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    return value if isinstance(value, int) and value > 0 else None


def _first_artist_name(row: dict[str, Any]) -> str:
    """The first artist's name from a ytmusicapi row, or "".

    Called by: ytmusic_api._album_report_from_page(), commands_album._fill_from_playlist().
    """
    artists = row.get("artists")
    if isinstance(artists, list) and artists and isinstance(artists[0], dict):
        return _clamp_text(artists[0].get("name") or "")
    return ""


def _match_playlist_row(title: Any, track_number: Optional[int],
                        playlist_rows: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], str]:
    """Find the ONE playlist row that is certainly this album track.

    Returns (row, how). how is "number" (same title and track number) or
    "title" (the only row with that title). Returns (None, "") when the
    match would be a guess. Called by: _fill_strictly() and
    _album_loose_plan().
    """
    norm = _normalize_title_for_match(title)
    if not norm:
        return None, ""
    same_title = [r for r in playlist_rows
                  if _normalize_title_for_match(r.get("title")) == norm]
    if not same_title:
        return None, ""
    if track_number is not None:
        numbered = [r for r in same_title if _row_track_number(r) == track_number]
        if len(numbered) == 1:
            return numbered[0], "number"
        if len(numbered) > 1:
            return None, ""
    if len(same_title) == 1:
        row_number = _row_track_number(same_title[0])
        if row_number is None or track_number is None or row_number == track_number:
            return same_title[0], "title"
    return None, ""


# ============================================================================
# 9. PERSISTENT STATE (library index, last-search cache, queue)
# ============================================================================

def _say_record_removed(video_id: str, entry: dict[str, Any]) -> None:
    """Say that a library record was removed because its file is gone.

    Every part comes from the index file, so each is made safe to show
    (_safe_terminal_text) and the path is shortened if very long.
    Called by: LibraryIndex.lookup().
    """
    title = entry.get("title") or video_id
    album = f" ({entry['album']})" if entry.get("album") else ""
    path = _clamp_text(str(entry.get("path") or ""), 300)
    get_ui().say(_safe_terminal_text(
        f"Warning: \"{title}\"{album} was in your library, but its file is gone: {path}; "
        "removed from the library record (download it again to get it back)."), error=True)
    _trace("LibraryIndex.lookup", f"record {video_id} removed: its file is gone")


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


class LibraryIndex:
    """The record of what has been downloaded: video ID -> file on disk.

    Stored in <library>/.yt-index.json. It lets `play` and the queue use a
    local file instead of streaming.
    """
    _SHARED: "dict[str, LibraryIndex]" = {}
    _SHARED_LOCK = threading.Lock()

    @classmethod
    def shared(cls, root: Path) -> "LibraryIndex":
        """The one LibraryIndex this process keeps for `root` (made on first use).

        For code that asks again and again (the window's queue refresh, every
        3 seconds): the index is read once and then only when the file
        changed on disk (_load_locked compares _file_stamp), instead of being
        read anew on every call (~15 ms at 5,000 downloads). Its methods take
        its own lock, so threads may share it.
        Called by: _playing_queue_index(), _target_video_id().
        """
        key = os.path.abspath(root)
        with cls._SHARED_LOCK:
            index = cls._SHARED.get(key)
            if index is None:
                index = cls._SHARED[key] = cls(Path(key))
            return index

    def __init__(self, root: Path) -> None:
        """Set up paths; the file is read on first use, not here.

        Called by: LibraryIndex.shared() (through cls(...)), and the direct LibraryIndex(...) calls in
        background, commands_album, commands_queue, convert, download, note_copies, notes_bundle and ytmusic_api.
        """
        self.root = root
        self.index_path = root / _INDEX_NAME
        self._flock_path = root / (_INDEX_NAME + ".lock")
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self._loaded = False
        # (modification time, size) of the index file when it was last read
        # or written. The background downloader lives for minutes, so it
        # re-reads the file when another copy of the tool has changed it.
        self._stamp: Optional[tuple[int, int, int]] = None
        # What the last read found: "missing", "unreadable", "damaged" or "ok" (see _load_json_status).
        self._status = "missing"

    def _file_stamp(self) -> Optional[tuple[int, int, int]]:
        """(file identity, modification time, size) of the index file, or None if it is missing.

        Every save writes a new file and renames it into place, so the file
        identity (inode) changes on each save. That catches a change even on
        a drive whose clock is coarse (FAT and exFAT keep 2-second times, so
        two saves of the same size could look alike by time and size alone).
        Called by: LibraryIndex._load_locked(), LibraryIndex._save_locked().
        """
        try:
            st = os.stat(self.index_path)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _inside_root(self, path: Path) -> bool:
        """True if `path` is inside the library (guards a hand-edited index).

        Called by: LibraryIndex.lookup().
        """
        try:
            path.resolve(strict=False).relative_to(self.root.resolve(strict=False))
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    def _reload_locked(self) -> None:
        """Throw away what is in memory and read the index file again.

        Called by: LibraryIndex.lookup(), LibraryIndex.record().
        """
        self._loaded = False
        self._load_locked()

    def _load_locked(self) -> None:
        """Read the index file, keeping only well-formed entries.

        It is read again only when it changed on disk since the last read
        (one cheap stat() per call), so repeated lookups stay fast.

        Called by: LibraryIndex._reload_locked(), entry(), lookup(), lookup_by_path().
        """
        stamp = self._file_stamp()
        if self._loaded and stamp == self._stamp:
            return
        self._data.clear()
        self._loaded = True
        self._stamp = stamp
        status, raw = _load_json_status(self.index_path, _MAX_INDEX_FILE_BYTES)
        if status == "ok" and not isinstance(raw, dict):
            status = "damaged"
        self._status = status
        if status != "ok" or not isinstance(raw, dict):
            return
        for vid, entry in raw.items():
            if not _is_valid_id(vid):
                continue
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            self._data[vid] = {
                "path": entry["path"],
                "artist": _clamp_text(entry.get("artist") or ""),
                "album": _clamp_text(entry.get("album") or ""),
                "title": _clamp_text(entry.get("title") or ""),
                "downloaded_at": _safe_int(entry.get("downloaded_at")),
            }

    def _save_locked(self) -> None:
        """Write the index to a temp file, then swap it into place.

        Called by: LibraryIndex.lookup(), record().
        """
        self.root.mkdir(parents=True, exist_ok=True)
        _ensure_not_symlink(self.index_path, "library index")
        if not _may_replace(self.index_path, self._status, "library index"):
            return
        try:
            _write_json_atomic(self.index_path, self._data, prefix=".yt-index-")
            self._stamp = self._file_stamp()
            self._status = "ok"
        except (OSError, ValueError) as exc:
            get_ui().say(f"Warning: failed to persist library index: {exc}", error=True)

    def lookup(self, video_id: str) -> Optional[Path]:
        """Return the downloaded file for a video ID, or None.

        An entry whose file has been deleted (or moved) is removed from the
        index, and that is said once, naming the track and the old path, so a track that "disappears" from
        your library is never a mystery.

        Called by: _fill_from_library(), _refresh_targets(), _download_track(), update_all_copies(),
            update_copies(), _import_tracks(), export_bundle(), in_library(), YouTubeMusic._rebuild_album_rows(),
            YouTubeMusic.get_album(), YouTubeMusic.get_playlist(), YouTubeMusic.get_related_tracks(),
            YouTubeMusic.get_song(), YouTubeMusic.library_lookup(), YouTubeMusic.resolve_playlist(),
            YouTubeMusic.resolve_song_entry().
        """
        if not _RAW_ID_RE.match(video_id):
            return None
        with self._lock:
            self._load_locked()
            entry = self._data.get(video_id)
            if not entry:
                return None
            path = Path(entry["path"])
            if not self._inside_root(path):
                return None
            if path.is_file():
                return path
            with _file_lock(self._flock_path):
                self._reload_locked()
                removed = self._data.pop(video_id, None)
                if removed is not None:
                    self._save_locked()
        # Said outside the lock: a message may go to the window, which must
        # never wait on the library index. Only the process that removed the
        # record says it (another one may have removed it first).
        if removed is not None:
            _say_record_removed(video_id, removed)
        return None

    def lookup_by_path(self, path: Path) -> Optional[str]:
        """The reverse lookup: which video ID does this file belong to?

        Fast path: mpv plays the very path text the index holds, so
        the stored texts are compared first, in memory, and only that one
        file is checked on disk. Only when no text matches (a link, another
        spelling of the path) is every file resolved, as before. At 5,000
        downloads that took ~110 ms per call; it ran on every queue refresh.
        Called by: queue_clear(), _playing_queue_index().
        """
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        with self._lock:
            self._load_locked()
            wanted = str(path)
            for vid, entry in self._data.items():
                if entry["path"] == wanted:
                    try:
                        if Path(entry["path"]).resolve(strict=True) == resolved:
                            return vid
                    except (OSError, RuntimeError) as exc:
                        _trace("LibraryIndex.lookup", f"record {vid} skipped: {exc!r}")
            for vid, entry in self._data.items():
                try:
                    if Path(entry["path"]).resolve(strict=True) == resolved:
                        return vid
                except (OSError, RuntimeError) as exc:
                    _trace("LibraryIndex.lookup", f"record {vid} skipped: {exc!r}")
        return None

    def album_entries(self, album: str) -> list[tuple[str, dict[str, Any]]]:
        """Every download recorded for this album: [(video ID, its details)], newest first.

        Albums are compared like titles (_normalize_title_for_match), so case
        and punctuation do not matter. Only the index is read here; the
        caller checks each file with lookup() before using it.
        Called by: _fill_from_library() (commands_album).
        """
        want = _normalize_title_for_match(album)
        if not want:
            return []
        with self._lock:
            self._load_locked()
            found = [(vid, dict(entry)) for vid, entry in self._data.items()
                     if _normalize_title_for_match(entry.get("album")) == want]
        found.sort(key=lambda item: item[1].get("downloaded_at") or 0, reverse=True)
        return found

    def entry(self, video_id: str) -> Optional[dict[str, Any]]:
        """The stored details (artist, album, title ...) for a video ID.

        Called by: YouTubeMusic.resolve_song_entry().
        """
        with self._lock:
            self._load_locked()
            return dict(self._data[video_id]) if video_id in self._data else None

    def record(self, video_id: str, path: Path, *, artist: str = "",
               album: str = "", title: str = "") -> None:
        """Add or update the entry for a downloaded track.

        Called by: _settle_existing_track(), _check_tags_with_acoustid(),
        DownloaderSession._apply_tag_answer().
        """
        if not _RAW_ID_RE.match(video_id):
            return
        with self._lock, _file_lock(self._flock_path):
            self._reload_locked()
            self._data[video_id] = {
                "path": str(path),
                "artist": _clamp_text(artist),
                "album": _clamp_text(album),
                "title": _clamp_text(title),
                "downloaded_at": int(time.time()),
            }
            self._save_locked()

    def repoint(self, old: Path, new: Path) -> list[str]:
        """Make every entry whose file is `old` point at `new`; returns the video IDs changed.

        The entry's other details and its download time are kept. Called by: convert._follow_in_library().
        """
        changed: list[str] = []
        identity = _file_identity(old)
        with self._lock, _file_lock(self._flock_path):
            self._reload_locked()
            exact = [vid for vid, entry in self._data.items() if entry["path"] == str(old)]
            # No entry spells the path the way the caller does (the entry went through a link, or its letter
            # case differs on a Mac's APFS): find the entries by the file itself, and keep their own spelling.
            same_file = [] if exact else [vid for vid, entry in self._data.items() if _same_file(entry["path"], identity)]
            for video_id in exact:
                self._data[video_id]["path"] = str(new)
                changed.append(video_id)
            for video_id in same_file:
                self._data[video_id]["path"] = str(Path(self._data[video_id]["path"]).with_name(new.name))
                changed.append(video_id)
            if changed:
                self._save_locked()
        return changed

    def entry_copy(self, video_id: str) -> Optional[dict[str, Any]]:
        """A copy of this video ID's entry (None if there is none), so it can be put back later.

        Called by: _download_track().
        """
        if not _RAW_ID_RE.match(video_id):
            return None
        with self._lock, _file_lock(self._flock_path):
            self._reload_locked()
            entry = self._data.get(video_id)
            return dict(entry) if entry is not None else None

    def restore_entry(self, video_id: str, entry: Optional[dict[str, Any]]) -> None:
        """Put back an entry from entry_copy(): the old entry, or None for "no entry at all".

        Called by: _undo_move().
        """
        if not _RAW_ID_RE.match(video_id):
            return
        with self._lock, _file_lock(self._flock_path):
            self._reload_locked()
            if entry is None:
                self._data.pop(video_id, None)
            else:
                self._data[video_id] = dict(entry)
            self._save_locked()


@dataclass
class LastSearch:
    """The saved results of the most recent `search`."""
    query: str
    kind: Optional[str]
    results: list[SearchResult]
    created_at: int = field(default_factory=lambda: int(time.time()))

    def matches(self, query: str, kind: Optional[str]) -> bool:
        """True if this saved search was for the same query and kind.

        Called by: YouTubeMusic.search_or_reuse().
        """
        return (
            _strip_control(self.query).strip().lower()
            == _strip_control(query).strip().lower()
            and (self.kind or None) == (kind or None)
        )

    def is_stale(self, now: Optional[int] = None) -> bool:
        """True if the saved search is older than 14 days (or dated in the future).

        Called by: LastSearchCache.load().
        """
        age = (time.time() if now is None else now) - float(self.created_at or 0)
        return age > _LAST_SEARCH_TTL or age < -300


class LastSearchCache:
    """Reads and writes <library>/.yt-last-search.json.
    """
    def __init__(self, root: Path) -> None:
        """Set up the paths of the cache file and its lock.

        Called by: YouTubeMusic.__init__().
        """
        self.root = root
        self.path = root / _LAST_SEARCH_NAME
        self.lock_path = root / (_LAST_SEARCH_NAME + ".lock")
        self._lock = threading.Lock()

    def load(self) -> Optional[LastSearch]:
        """Return the saved search, or None if missing, damaged or stale.

        Called by: YouTubeMusic.search_or_reuse().
        """
        with self._lock, _file_lock(self.lock_path):
            raw = _safe_json_load(self.path)
        if not isinstance(raw, dict):
            return None
        items = raw.get("results")
        if not isinstance(items, list):
            return None
        results = [r for r in (SearchResult.from_dict(d) for d in items[:100]
                               if isinstance(d, dict))
                   if _is_valid_id(r.id)]
        raw_kind = raw.get("kind")
        try:
            kind = normalize_kind(raw_kind) if isinstance(raw_kind, str) and raw_kind else None
        except YTMusicWrapperError:
            kind = None
        snapshot = LastSearch(
            query=_clamp_text(raw.get("query") or "", _MAX_QUERY),
            kind=kind,
            results=results[:100],
            created_at=_safe_int(raw.get("created_at")),
        )
        if snapshot.is_stale():
            return None
        return snapshot

    def save(self, query: str, kind: Optional[str], results: list[SearchResult]) -> None:
        """Store a query and its results (at most 100).

        Called by: YouTubeMusic.search().
        """
        with self._lock, _file_lock(self.lock_path):
            self.root.mkdir(parents=True, exist_ok=True)
            _ensure_not_symlink(self.path, "last-search cache")
            payload = {
                "query": _clamp_text(query, _MAX_QUERY),
                "kind": kind,
                "created_at": int(time.time()),
                "results": [r.to_dict() for r in results[:100]],
            }
            try:
                _write_json_atomic(self.path, payload, prefix=".yt-last-search-")
            except (OSError, ValueError) as exc:
                get_ui().say(f"Warning: failed to persist last-search cache: {exc}", error=True)


def _sanitize_queue_target(target: str, video_id: str,
                           root: Optional[Path] = None) -> str:
    """Re-check a queue entry's target that was read from disk.

    Keeps a local audio file inside the library; anything else becomes the
    plain YouTube link for the video ID.

    Called by: PersistentQueue._entries_from().
    """
    if root is not None and target.startswith("/"):
        path = Path(target)
        if path.suffix.lower() in _AUDIO_EXTS:
            try:
                path.resolve(strict=False).relative_to(root.resolve(strict=False))
                return target
            except (ValueError, OSError, RuntimeError):
                pass
    return song_url(video_id)


class PersistentQueue:
    """The stored play queue, in <library>/.yt-queue.json.

    Every public method re-reads the file under a lock first, so several
    commands running at once do not lose each other's changes.
    """
    def __init__(self, root: Path) -> None:
        """Set up paths; the file is read by each method when needed.

        Called by: YouTubeMusic.__init__().
        """
        self.root = root
        self.path = root / _QUEUE_NAME
        self.lock_path = root / (_QUEUE_NAME + ".lock")
        self._lock = threading.Lock()
        self._entries: list[QueueEntry] = []
        self._loaded = False
        self._status = "missing"             # what the last read of the file found (see _load_json_status)
        self._session_id: Optional[str] = None
        self._before_shuffle: Optional[list[QueueEntry]] = None

    def _load_locked(self) -> None:
        """Read the queue file once, keeping only well-formed entries.

        Called by: PersistentQueue._reload_from_disk_locked().
        """
        if self._loaded:
            return
        self._loaded = True
        status, raw = _load_json_status(self.path)
        if status == "ok" and not isinstance(raw, dict):
            status = "damaged"
        self._status = status
        if status != "ok" or not isinstance(raw, dict):
            return
        self._session_id = _clamp_text(raw.get("session_id") or "", 128) or None
        self._entries = self._entries_from(raw.get("entries"))
        if isinstance(raw.get("before_shuffle"), list):
            self._before_shuffle = self._entries_from(raw.get("before_shuffle"))

    def _entries_from(self, items: object) -> list[QueueEntry]:
        """Queue entries from the file's JSON, keeping only well-formed ones (bad IDs dropped).

        Called by: PersistentQueue._load_locked() (the queue, and the order before a shuffle).
        """
        if not isinstance(items, list):
            return []
        entries = []
        for item in items:
            if not isinstance(item, dict):
                continue
            vid = item.get("video_id")
            if not isinstance(vid, str) or not _is_valid_id(vid):
                continue
            entries.append(QueueEntry(
                video_id=vid,
                title=_clamp_text(item.get("title") or ""),
                artist=_clamp_text(item.get("artist") or ""),
                album=_clamp_text(item.get("album") or ""),
                target=_sanitize_queue_target(
                    _clamp_text(item.get("target") or "", 2048), vid, self.root),
                source=_clamp_text(item.get("source") or "", 16),
            ))
        return entries

    def _save_locked(self) -> None:
        """Write the queue to a temp file, then swap it into place.

        Called by: PersistentQueue.add(), PersistentQueue.clear(), PersistentQueue.insert(),
            PersistentQueue.reconcile_on_startup(), PersistentQueue.refresh_targets(), PersistentQueue.remove(),
            PersistentQueue.replace_all(), PersistentQueue.retarget(), PersistentQueue.set_session_id(),
            PersistentQueue.shuffle(), PersistentQueue.undo_shuffle().
        """
        self.root.mkdir(parents=True, exist_ok=True)
        _ensure_not_symlink(self.path, "queue file")
        if not _may_replace(self.path, self._status, "saved queue"):
            return
        payload = {
            "version": 1,
            "session_id": self._session_id,
            "updated_at": int(time.time()),
            "entries": [asdict(e) for e in self._entries],
        }
        if self._before_shuffle is not None:
            payload["before_shuffle"] = [asdict(e) for e in self._before_shuffle]
        try:
            _write_json_atomic(self.path, payload, prefix=".yt-queue-")
            self._status = "ok"
        except (OSError, ValueError) as exc:
            get_ui().say(f"Warning: failed to persist queue: {exc}", error=True)

    def _reload_from_disk_locked(self) -> None:
        """Forget what is in memory and read the queue file again.

        Called by: PersistentQueue.add(), PersistentQueue.clear(), PersistentQueue.entries(),
            PersistentQueue.insert(), PersistentQueue.reconcile_on_startup(), PersistentQueue.refresh_targets(),
            PersistentQueue.remove(), PersistentQueue.replace_all(), PersistentQueue.retarget(),
            PersistentQueue.session_id(), PersistentQueue.set_session_id(), PersistentQueue.shuffle(),
            PersistentQueue.shuffle_saved(), PersistentQueue.undo_shuffle().
        """
        self._entries.clear()
        self._session_id = None
        self._before_shuffle = None
        self._loaded = False
        self._load_locked()

    def entries(self) -> list[QueueEntry]:
        """Return the queue as a list (a copy; changing it changes nothing).

        Called by: queue_state(), queue_start(), _queue_cmd_play(), commands_queue._playing_queue_index(),
        commands_queue._refused_tracks(), commands_queue._print_queue_list(),
        commands_queue._render_queue(), commands_queue._resolve_queue_target(),
        commands_queue._refresh_targets(), commands_queue.queue_insert_point().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            return list(self._entries)

    def session_id(self) -> Optional[str]:
        """The ID of the mpv session the queue was last synced to, if any.

        Called by: the tests. (Starting the queue no longer needs it: refreshed entries are saved without
        touching the stored ID.)
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            return self._session_id

    def add(self, new_entries: list[QueueEntry]) -> int:
        """Append entries and save. Returns the new queue length.

        Called by: queue_add().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            self._entries.extend(new_entries)
            self._save_locked()
            return len(self._entries)

    def insert(self, position: int, new_entries: list[QueueEntry]) -> tuple[int, int]:
        """Put entries at `position` (0-based; past the end means the end) and save.

        Returns (the 1-based place of the first new entry, the new queue length).
        Called by: commands_player._record_in_queue() (a played track goes in right after the one playing).
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            at = max(0, min(position, len(self._entries)))
            self._entries[at:at] = new_entries
            self._save_locked()
            return at + 1, len(self._entries)

    def remove(self, index_1based: int,
               expected_video_id: Optional[str] = None) -> tuple[QueueEntry, list[str]]:
        """Remove entry N (1-based). Returns (the entry, the video IDs of the whole queue BEFORE the removal).

        The IDs come from the same locked read as the removal, so a caller
        that also edits mpv's playlist compares it with exactly the queue
        this removed from. `expected_video_id`: the track the caller saw as
        entry N (a window that drew the list earlier). If another command
        changed the queue so N is another track now, nothing is removed and
        YTMusicWrapperError says so. Raises too when N is out of range.
        Called by: queue_remove().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            if not (1 <= index_1based <= len(self._entries)):
                raise YTMusicWrapperError(
                    f"Queue has {len(self._entries)} entries; index {index_1based} is out of range."
                )
            if expected_video_id is not None and self._entries[index_1based - 1].video_id != expected_video_id:
                raise YTMusicWrapperError("The queue changed in the meantime; nothing was removed. "
                                          "Select the track again.")
            before = [e.video_id for e in self._entries]
            removed = self._entries.pop(index_1based - 1)
            self._save_locked()
            return removed, before

    def refresh_targets(self, changes: list[tuple[QueueEntry, QueueEntry]]) -> int:
        """Point entries at their new target (a downloaded file, or the link again) without touching anything else.

        `changes` holds (the entry as the caller read it, the same track with
        its new target and source). Each is matched in the CURRENT queue (and
        in the order saved before a shuffle) by track, target and source, so
        an entry another command added or removed since the caller read the
        queue stays exactly as it is. Replacing the whole queue with the
        caller's older copy erased such an entry without a word. Returns how
        many entries of the current queue changed.
        Called by: queue_start().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            current = 0
            for group_number, group in enumerate((self._entries, self._before_shuffle or [])):
                taken: set[int] = set()
                for old, new in changes:
                    for at, entry in enumerate(group):
                        if (at not in taken and entry.video_id == old.video_id
                                and entry.target == old.target and entry.source == old.source):
                            group[at] = QueueEntry(video_id=entry.video_id, title=entry.title,
                                                   artist=entry.artist, album=entry.album,
                                                   target=new.target, source=new.source)
                            taken.add(at)
                            break
                if group_number == 0:
                    current = len(taken)
            if current or self._before_shuffle:
                self._save_locked()
            return current

    def replace_all(self, new_entries: list[QueueEntry],
                    session_id: Optional[str] = None) -> None:
        """Replace the whole queue with `new_entries` and save.

        Called by: queue_clear().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            self._entries = list(new_entries)
            if session_id is not None:
                self._session_id = session_id
            self._save_locked()

    def retarget(self, old: Path, new: Path) -> int:
        """Make every queue entry (and the order saved before a shuffle) that plays the file `old` play `new`.

        Returns how many entries were changed. Called by: convert._follow_in_library().
        """
        identity = _file_identity(old)
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            changed = 0
            for group in (self._entries, self._before_shuffle or []):
                for entry in group:
                    if entry.target == str(old):
                        entry.target = str(new)
                        changed += 1
                    elif _same_file(entry.target, identity):     # the same file, reached through a link
                        entry.target = str(Path(entry.target).with_name(new.name))
                        changed += 1
            if changed:
                self._save_locked()
            return changed

    def clear(self) -> int:
        """Empty the queue. Returns how many entries were removed.

        Called by: queue_clear().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            n = len(self._entries)
            self._entries.clear()
            self._save_locked()
            return n

    def _check_unchanged_locked(self, expected: list[str]) -> None:
        """Raise if the queue is no longer `expected` (its video IDs, in order).

        The caller read the queue before deciding (e.g. with mpv's playlist);
        acting on a queue another command changed meanwhile would mix them up.
        Called by: PersistentQueue.shuffle(), PersistentQueue.undo_shuffle().
        """
        if [e.video_id for e in self._entries] != expected:
            raise YTMusicWrapperError("The queue changed in the meantime; nothing was changed. "
                                      "Try again.")

    def shuffle(self, expected: list[str], playing: Optional[int],
                rng: random.Random) -> tuple[list[QueueEntry], list[int]]:
        """Put the queue in a random order; the playing entry (0-based `playing`) goes first.

        The order before the FIRST shuffle is kept until undone, so undo always
        returns to your own order, however often you shuffled. Returns (the new
        queue, the old position of each new entry). `expected` must be the
        queue as the caller saw it (_check_unchanged_locked).
        Called by: queue_shuffle().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            self._check_unchanged_locked(expected)
            if len(self._entries) < 2:
                raise YTMusicWrapperError("Nothing to shuffle: the queue has fewer than 2 tracks.")
            first = [playing] if playing is not None and 0 <= playing < len(self._entries) else []
            rest = [i for i in range(len(self._entries)) if i not in first]
            rng.shuffle(rest)
            order = first + rest
            if self._before_shuffle is None:
                self._before_shuffle = list(self._entries)
            self._entries = [self._entries[i] for i in order]
            self._save_locked()
            return list(self._entries), order

    def undo_shuffle(self, expected: list[str]) -> tuple[list[QueueEntry], list[int], int, int]:
        """Put back the order from before the first shuffle.

        Entries are matched by video ID (a repeated track by its n-th
        occurrence). Tracks added since the shuffle stay at the end, in their
        current order; tracks removed since stay removed. Returns (the new
        queue, the old position of each new entry, how many were added since,
        how many were removed since). Raises when there is nothing to undo.
        Called by: queue_shuffle().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            self._check_unchanged_locked(expected)
            if self._before_shuffle is None:
                raise YTMusicWrapperError("Nothing to undo: the queue has not been shuffled "
                                          "(or the shuffle was already undone).")
            used = [False] * len(self._entries)
            order: list[int] = []
            for saved in self._before_shuffle:
                match = next((i for i, e in enumerate(self._entries)
                              if not used[i] and e.video_id == saved.video_id), None)
                if match is not None:
                    used[match] = True
                    order.append(match)
            removed_since = len(self._before_shuffle) - len(order)
            added_since = [i for i in range(len(self._entries)) if not used[i]]
            order += added_since
            self._entries = [self._entries[i] for i in order]
            self._before_shuffle = None
            self._save_locked()
            return list(self._entries), order, len(added_since), removed_since

    def shuffle_saved(self) -> bool:
        """True when there is a shuffle to undo.

        Called by: queue_state().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            return self._before_shuffle is not None

    def set_session_id(self, session_id: Optional[str]) -> None:
        """Record which mpv session the queue is synced to.

        Called by: queue_start().
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            self._session_id = _clamp_text(session_id or "", 128) or None
            self._save_locked()

    def reconcile_on_startup(self) -> None:
        """Forget the stored session ID if that mpv is no longer running.

        Called by: _prepare_run(), at the start of every command.
        """
        with self._lock, _file_lock(self.lock_path):
            self._reload_from_disk_locked()
            if self._session_id is None:
                return
            sock_path = _read_last_socket()
            alive = False
            if sock_path is not None:
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:   # closed even when connect fails
                        s.settimeout(0.5)
                        s.connect(str(sock_path))
                    alive = True
                except OSError:
                    alive = False
            if alive:
                return
            self._session_id = None
            self._save_locked()
