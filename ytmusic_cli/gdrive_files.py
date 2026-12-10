"""ytmusic_cli/gdrive_files.py: which files may be uploaded, and the open file the upload reads (staging doc, section 7).

Overview: Beginner Guide, chapter "ytmusic_cli/gdrive_files.py".

Nothing leaves the machine unless it passes every guard here. In the order they are applied:

    path       absolute, no control characters, no ".." part, no symbolic link in ANY part of it, no hidden
               (dot) part, not inside a refused folder (settings, keyrings, ssh/gpg keys, browser profiles,
               system folders, this program's own folder), and inside your library unless you say otherwise
    file       a regular file you own that others cannot write, not empty, at most GDRIVE_MAX_FILE_BYTES,
               an audio extension, and the first bytes match that kind of audio
    job        at most GDRIVE_MAX_FILES files and GDRIVE_MAX_JOB_BYTES in all; one over the limit refuses the
               WHOLE job before anything is sent, so a job never half-runs into a cap
    the bytes  just before the upload ffprobe (the same locked-down call `convert` uses) must find an audio
               stream, a known container, no real video (a cover picture is fine) and at most 12 hours
    no swap    the file is opened ONCE without following links; its device and inode are compared with what
               was checked; size and modification time are compared again afterwards; the bytes sent are read
               from that same open file

collect_files() does the first three steps for a whole command; open_checked() does the last two for one file.
The downloader runs both itself, so a request that arrives over the socket is never trusted.
"""

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .constants import (
    GDRIVE_MAX_DEPTH, GDRIVE_MAX_FILE_BYTES, GDRIVE_MAX_FILES, GDRIVE_MAX_JOB_BYTES, GDRIVE_MAX_WALK,
    GDRIVE_NAME_MAX_BYTES, GDRIVE_UPLOAD_EXTS, YTMusicWrapperError,
)
from .hardening import _clamp_text, _expand_user, _private_state_dir, _safe_terminal_text, _strip_control


class Refused(Exception):
    """One file or folder is refused; the text is a plain sentence saying why. Never leaves this module's callers."""


@dataclass(frozen=True)
class GuardedFile:
    """A file that passed the stat-level guards: where it is and what it looked like then."""
    path: str
    name: str
    size: int
    mtime_ns: int
    dev: int
    ino: int


@dataclass
class Collected:
    """What collect_files() found.

        files            the files that may be uploaded, in a stable order
        refused          (name, reason) for every file or folder named that was refused
        skipped_hidden   hidden files and folders passed over in a folder walk
        skipped_other    non-audio files passed over in a folder walk
        total_bytes      the size of `files` together
    """
    files: list[GuardedFile]
    refused: list[tuple[str, str]]
    skipped_hidden: int = 0
    skipped_other: int = 0
    total_bytes: int = 0


def _shown(name: str) -> str:
    """A name safe to put in a message (control characters removed, shortened).

    Called by: _walk(), collect_files().
    """
    return _clamp_text(_safe_terminal_text(name), 80)


# ============================================================================
# 1. Folders that never leave the machine
# ============================================================================

def refused_folders() -> list[str]:
    """The folders nothing may be uploaded from, as real (link-free) paths. Flags never lift this.

    Settings and state of this tool, the desktop keyring and trash (~/.local/share), ~/.config (which holds
    browser profiles and more), ssh and gpg keys, certificates, Firefox and snap/flatpak app data, the
    runtime folder, /proc /sys /dev /etc /run, and this program's own folder. On a Mac also ~/Library (the
    Keychains, browser profiles, cookies, Mail), ~/.Trash, /System, /private/etc and /Library/Keychains.
    One list for both systems: a folder that does not exist on this one refuses nothing.
    Called by: check_file().
    """
    home = Path.home()
    names = [home / ".config", home / ".local" / "share", home / ".cache", home / ".ssh", home / ".gnupg",
             home / ".pki", home / ".mozilla", home / ".var", home / "snap", Path("/proc"), Path("/sys"),
             Path("/dev"), Path("/etc"), Path("/run"), Path(__file__).resolve().parent.parent,
             home / "Library", home / ".Trash", Path("/System"), Path("/private/etc"), Path("/Library/Keychains")]
    state = _private_state_dir()
    if state is not None:
        names.append(state)
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime.startswith("/"):
        names.append(Path(runtime))
    config = os.environ.get("XDG_CONFIG_HOME", "")
    if config.startswith("/"):
        names.append(Path(config))
    data = os.environ.get("XDG_DATA_HOME", "")
    if data.startswith("/"):
        names.append(Path(data))
    return sorted({os.path.realpath(str(p)) for p in names})


def _inside(path: str, folder: str) -> bool:
    """True when `path` is `folder` or below it (compared as whole path parts, so /a/bc is not inside /a/b).

    Called by: check_file().
    """
    return path == folder or path.startswith(folder.rstrip("/") + "/")


# ============================================================================
# 2. One path, one file
# ============================================================================

def _clean_path(text: str) -> Path:
    """The absolute path for `text` (after ~), or Refused: no control characters, no "..", no hidden part.

    Called by: check_file(), collect_files().
    """
    if not text or _strip_control(text) != text or "\x00" in text:
        raise Refused("the name has characters that are not allowed")
    try:
        path = _expand_user(text)
    except YTMusicWrapperError as exc:
        raise Refused(str(exc)) from None
    if not path.is_absolute():
        path = Path(os.getcwd()) / path
    parts = path.parts[1:]
    if any(part == ".." for part in parts):
        raise Refused("a path with .. in it is not accepted")
    if any(part.startswith(".") and part != "." for part in parts):
        raise Refused("hidden files and folders (names starting with a dot) are never uploaded")
    return Path(os.path.normpath(str(path)))


def _no_links(path: Path) -> None:
    """Refuse when ANY part of `path` is a symbolic link (a link could point at a private file).

    Called by: check_file(), collect_files().
    """
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        try:
            mode = os.lstat(current).st_mode
        except FileNotFoundError:
            raise Refused("it does not exist") from None
        except OSError as exc:
            raise Refused(f"it cannot be read ({exc.strerror or type(exc).__name__})") from None
        if stat.S_ISLNK(mode):
            raise Refused(f"{_shown(part)} is a link (links are never followed)")


def _magic_ok(ext: str, head: bytes) -> bool:
    """True when the first bytes fit the kind of audio the extension claims (a renamed file is refused).

    Called by: check_file(), open_checked().
    """
    if ext == ".mp3":
        return head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0)
    if ext == ".m4a":
        return head[4:8] == b"ftyp"
    if ext == ".opus":
        return head[:4] == b"OggS"
    if ext == ".flac":
        return head[:4] == b"fLaC"
    if ext == ".wav":
        return head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    return False


def _open_nofollow(path: str) -> int:
    """Open a file read-only without following a link; Refused when it cannot be.

    Called by: check_file(), open_checked().
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise Refused(f"it cannot be opened ({exc.strerror or type(exc).__name__})") from None


def _check_stat(st: os.stat_result) -> None:
    """The stat-level rules: a regular file, yours, not writable by others, not empty, not too big.

    Called by: check_file().
    """
    if not stat.S_ISREG(st.st_mode):
        raise Refused("it is not a regular file")
    if st.st_uid != os.getuid():
        raise Refused("it belongs to another account")
    if st.st_mode & stat.S_IWOTH:
        raise Refused("anyone can change it (world-writable)")
    if st.st_size == 0:
        raise Refused("it is empty")
    if st.st_size > GDRIVE_MAX_FILE_BYTES:
        raise Refused(f"it is larger than {GDRIVE_MAX_FILE_BYTES // 1024 ** 3} GiB")


def _source_suffixes() -> frozenset[str]:
    """The endings a file to be CONVERTED before upload may have (everything `convert` takes from a folder).

    Called by: check_file(), collect_files().
    """
    from .convert import _FOLDER_SUFFIXES
    return frozenset(_FOLDER_SUFFIXES)


def check_file(text: str, library_root: Path, allow_outside: bool, *, source: bool = False) -> GuardedFile:
    """Run the path and file guards on one file; return it, or raise Refused with the reason.

    `source=True` is for a file that will be converted first (it is read by ffmpeg, not uploaded): any audio
    ending that `convert` knows is allowed and the first-bytes test is left to ffprobe; everything else
    (links, hidden, refused folders, library, ownership, size) is the same. What is uploaded is the converted
    file, which passes through here again as a normal upload file.
    Called by: collect_files(), open_checked(), gdrive_queue.UploadQueue._convert_first().
    """
    path = _clean_path(text)
    name = path.name
    if len(name.encode("utf-8", "replace")) > GDRIVE_NAME_MAX_BYTES:
        raise Refused("the file name is too long")
    ext = path.suffix.lower()
    if source:
        if ext not in _source_suffixes():
            raise Refused("only audio files can be converted and uploaded")
    elif ext not in GDRIVE_UPLOAD_EXTS:
        raise Refused("only audio files (" + ", ".join(GDRIVE_UPLOAD_EXTS) + ") can be uploaded")
    _no_links(path)
    real = str(path)
    for folder in refused_folders():
        if _inside(real, folder):
            raise Refused("it is in a folder that holds settings, keys or system files, which are never uploaded")
    root = os.path.realpath(str(library_root))
    if not allow_outside and not _inside(real, root):
        raise Refused("it is outside your library folder (add --allow-outside-library if you mean it)")
    fd = _open_nofollow(real)
    try:
        st = os.fstat(fd)
        _check_stat(st)
        head = os.pread(fd, 16, 0)
    except OSError as exc:
        raise Refused(f"it cannot be read ({exc.strerror or type(exc).__name__})") from None
    finally:
        os.close(fd)
    if not source and not _magic_ok(ext, head):
        raise Refused(f"its contents are not {ext[1:]} audio, whatever its name says")
    return GuardedFile(real, name, st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino)


# ============================================================================
# 3. A whole command: files, folders, caps
# ============================================================================

def _walk(folder: Path, recursive: bool, found: Collected, budget: list[int], suffixes: tuple[str, ...],
          depth: int = 0) -> Iterator[str]:
    """Yield the candidate audio files in `folder` (links and hidden names counted, never followed).

    `budget` holds the entries still allowed to be looked at; running out raises Refused for the folder.
    Called by: collect_files().
    """
    try:
        with os.scandir(folder) as entries:
            listing = sorted(entries, key=lambda e: e.name)
    except OSError as exc:
        found.refused.append((_shown(folder.name), f"the folder cannot be read ({exc.strerror or type(exc).__name__})"))
        return
    for entry in listing:
        budget[0] -= 1
        if budget[0] < 0:
            raise YTMusicWrapperError(f"Too many entries to look at (more than {GDRIVE_MAX_WALK}); "
                                      "name a smaller folder.")
        if entry.name.startswith("."):
            found.skipped_hidden += 1
        elif entry.is_symlink():
            found.refused.append((_shown(entry.name), "it is a link (links are never followed)"))
        elif entry.is_dir(follow_symlinks=False):
            if recursive and depth < GDRIVE_MAX_DEPTH:
                yield from _walk(Path(entry.path), recursive, found, budget, suffixes, depth + 1)
        elif entry.name.lower().endswith(suffixes):
            yield entry.path
        else:
            found.skipped_other += 1


def collect_files(paths: list[str], *, recursive: bool, library_root: Path, allow_outside: bool,
                  source: bool = False) -> Collected:
    """Check every file or folder named, and return what may be uploaded.

    A folder is walked without following links (and only below it with `recursive`). A file named by
    hand that is refused is listed with its reason; a file met in a walk that is not audio is just counted.
    `source=True`: the files will be converted before upload (see check_file()).
    Raises YTMusicWrapperError when the job as a whole is over a cap (count or bytes) or nothing is left:
    nothing is sent in that case.
    Called by: commands_gdrive._prepare_upload(), gdrive_queue.check_upload_request().
    """
    found = Collected([], [])
    suffixes = tuple(sorted(_source_suffixes())) if source else GDRIVE_UPLOAD_EXTS
    budget = [GDRIVE_MAX_WALK]
    seen: set[str] = set()
    for text in paths:
        try:
            path = _clean_path(text)
            _no_links(path)
            if path.is_dir():
                candidates = list(_walk(path, recursive, found, budget, suffixes))
            else:
                candidates = [str(path)]
        except Refused as exc:
            found.refused.append((_shown(os.path.basename(text) or text), str(exc)))
            continue
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            try:
                found.files.append(check_file(candidate, library_root, allow_outside, source=source))
            except Refused as exc:
                found.refused.append((_shown(os.path.basename(candidate)), str(exc)))
    found.total_bytes = sum(f.size for f in found.files)
    if len(found.files) > GDRIVE_MAX_FILES:
        raise YTMusicWrapperError(f"{len(found.files)} files is more than one job may hold ({GDRIVE_MAX_FILES}). "
                                  "Nothing was uploaded; split it into smaller jobs.")
    if found.total_bytes > GDRIVE_MAX_JOB_BYTES:
        raise YTMusicWrapperError(f"These files add up to {found.total_bytes / 1024 ** 3:.1f} GiB, more than one "
                                  f"job may hold ({GDRIVE_MAX_JOB_BYTES // 1024 ** 3} GiB). Nothing was uploaded; "
                                  "split it into smaller jobs.")
    return found


# ============================================================================
# 4. The one open file the upload reads
# ============================================================================

class OpenedFile:
    """A file opened once for upload. Reads come from this descriptor only; use it in a `with` block.

        guarded   what collect_files() saw
        fd        the open descriptor (never followed through a link)
    Made by: open_checked(). Used by: gdrive_client.DriveClient.upload().
    """

    def __init__(self, guarded: GuardedFile, fd: int) -> None:
        """Keep the descriptor. Called by: open_checked()."""
        self.guarded, self.fd = guarded, fd

    def __enter__(self) -> "OpenedFile":
        """Start the `with` block. Called by: Python."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Close the file. Called by: Python."""
        self.close()

    def close(self) -> None:
        """Close the descriptor (safe to call twice). Called by: __exit__()."""
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def read_at(self, offset: int, length: int) -> bytes:
        """Read up to `length` bytes at `offset` from the open file (fewer only at the end).

        Called by: gdrive_client.DriveClient.upload().
        """
        chunks: list[bytes] = []
        while length > 0:
            data = os.pread(self.fd, length, offset)
            if not data:
                break
            chunks.append(data)
            offset += len(data)
            length -= len(data)
        return b"".join(chunks)

    def unchanged(self) -> bool:
        """True when the open file still has the size and modification time it was checked with.

        Called by: open_checked(), gdrive_client.DriveClient._verify().
        """
        st = os.fstat(self.fd)
        g = self.guarded
        return (st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino) == (g.size, g.mtime_ns, g.dev, g.ino)

    def checksum(self) -> str:
        """The MD5 of the whole file, read from the open descriptor (the fallback when an upload had to resume).

        Called by: gdrive_client.DriveClient.upload().
        """
        digest = hashlib.md5(usedforsecurity=False)          # Drive reports MD5; it is a checksum here, not a secret
        offset = 0
        while True:
            data = os.pread(self.fd, 1024 * 1024, offset)
            if not data:
                return digest.hexdigest()
            digest.update(data)
            offset += len(data)


def open_checked(guarded: GuardedFile, library_root: Path, allow_outside: bool) -> OpenedFile:
    """Re-run the guards, open the file once, check it is the same file, and have ffprobe judge the bytes.

    Raises Refused (a sentence). The returned OpenedFile must be closed (use `with`).
    Called by: gdrive_queue.UploadQueue._upload_one().
    """
    again = check_file(guarded.path, library_root, allow_outside)
    if (again.size, again.mtime_ns, again.dev, again.ino) != (guarded.size, guarded.mtime_ns, guarded.dev, guarded.ino):
        raise Refused("it changed after it was checked, so it was not uploaded")
    fd = _open_nofollow(guarded.path)
    opened = OpenedFile(guarded, fd)
    try:
        if not opened.unchanged():
            raise Refused("it changed after it was checked, so it was not uploaded")
        if not _magic_ok(Path(guarded.path).suffix.lower(), os.pread(fd, 16, 0)):
            raise Refused("its contents are not the audio its name says")
        from .convert import MAX_SECONDS, _probe
        try:
            probe = _probe(Path(guarded.path))
        except YTMusicWrapperError as exc:
            raise Refused(str(exc)) from None
        if probe.has_video:
            raise Refused("it has a video stream; only audio (with at most a cover picture) is uploaded")
        if probe.duration is not None and probe.duration > MAX_SECONDS:
            raise Refused("it is longer than 12 hours")
        lstat = os.lstat(guarded.path)
        if (lstat.st_dev, lstat.st_ino) != (guarded.dev, guarded.ino) or not opened.unchanged():
            raise Refused("it was replaced while it was being checked, so it was not uploaded")
    except BaseException:
        opened.close()
        raise
    return opened


def describe_refused(refused: list[tuple[str, str]], limit: int = 20) -> list[str]:
    """Lines for the refusals, at most `limit`, then "... and N more". Called by: commands_gdrive._upload_summary(), commands_gdrive._prepare_upload()."""
    lines = [f"  refused {name}: {why}" for name, why in refused[:limit]]
    if len(refused) > limit:
        lines.append(f"  ... and {len(refused) - limit} more refused")
    return lines

