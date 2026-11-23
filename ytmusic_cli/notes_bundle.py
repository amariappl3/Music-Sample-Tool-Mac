"""ytmusic_cli/notes_bundle.py: notes exported as a bundle, with their tracks, and imported back (14.3.3).

A bundle is one .zip file you can copy anywhere (another computer, a USB
stick, a backup):

    manifest.json          what is in it: every note (key, title, text, when
                           saved) and, for a song whose track you have, the
                           track's place in the library and its names
    notes/<kind>_<ID>.txt  each note as plain text, readable without the tool
    audio/<Artist>/<Album>/<track [ID].ext>
                           the downloaded tracks of the song notes (unless
                           exported with --no-audio)

Your notes stay in notes.json; the bundle is a copy. Importing adds its notes
to yours (a note you already have with different text is kept as yours and
counted, unless --replace) and, unless --no-audio, puts each track that is
not in your library yet at the same place in your library and records it.
An existing file is never overwritten.

A bundle is read as untrusted, whoever made it: only manifest.json and the
audio files it names are read, never extracted as a whole; every name is
checked (no absolute paths, no "..", no links, only audio file types) and
must land inside your library; sizes are capped (the manifest, each track,
the total) and checked while reading, not trusted from the zip's own
headers; every note goes through the same checks as one you type.

    export_bundle(path, library_root, keys=None, with_audio=True) -> BundleReport
    import_bundle(path, library_root, replace=False, with_audio=True) -> BundleReport
"""

import contextlib
import json
import os
import shutil
import stat
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from .constants import _AUDIO_EXTS, _CONTROL_RE, YTMusicWrapperError
from .hardening import _clamp_text, _trace
from .notes import _MAX_NOTE_CHARS, _MAX_NOTES, Note, NoteChanged, NotesStore, _valid_key, clean_note_text
from .storage import LibraryIndex

_FORMAT = "ytmusic-notes-bundle"
_VERSION = 1
_MANIFEST = "manifest.json"
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024
_MAX_TRACK_BYTES = 1024 * 1024 * 1024          # 1 GB: a long track in wav
_MAX_TOTAL_BYTES = 50 * 1024 * 1024 * 1024     # 50 GB for one bundle
_MAX_REL_PATH = 600
_AUDIO_ONLY = tuple(e for e in _AUDIO_EXTS if e not in (".mkv", ".mp4"))
_CHUNK = 1024 * 1024
_FREE_MARGIN = 200 * 1024 * 1024               # an import always leaves this much space on the disk
_FREE_CHECK_EVERY = 64 * 1024 * 1024           # ... checked again after every 64 MB written
# What reading a member of a damaged or unusual zip can raise: a bad checksum or header
# (BadZipFile), a password-protected member (RuntimeError), an unknown compression
# (NotImplementedError), a cut-off file (EOFError) or a damaged deflate stream (zlib.error).
_ZIP_READ_ERRORS: tuple[type[BaseException], ...] = (zipfile.BadZipFile, RuntimeError, NotImplementedError,
                                                     EOFError, zlib.error)


@dataclass
class BundleReport:
    """What an export or import did, to say to you.

        notes        notes written (export) or added/replaced (import)
        tracks       tracks written or imported
        kept         import: notes you already had with other text (kept as yours)
        skipped      tracks not imported, and why (one line each)
        path         the bundle file
    """
    notes: int = 0
    tracks: int = 0
    kept: int = 0
    skipped: list[str] = field(default_factory=list)
    path: Optional[Path] = None


def _note_file_name(key: str) -> str:
    """notes/<kind>_<ID>.txt for a checked key."""
    return f"notes/{key.replace(':', '_')}.txt"


def _rel_ok(rel: str) -> bool:
    """True if `rel` is a safe relative path for a track: plain names, no "..", an audio file type."""
    if not rel or len(rel) > _MAX_REL_PATH or "\\" in rel or _CONTROL_RE.search(rel):
        return False
    path = PurePosixPath(rel)
    if path.is_absolute() or not path.parts:
        return False
    if any(part in ("", ".", "..") or len(part.encode("utf-8")) > 255 for part in path.parts):
        return False
    return path.suffix.lower() in _AUDIO_ONLY


def _output_path(path: Path) -> Path:
    """The bundle to write: a .zip that does not exist yet, in a folder that does."""
    path = Path(os.path.expanduser(str(path)))
    if path.suffix.lower() != ".zip":
        path = path.with_name(path.name + ".zip")
    if path.exists() or path.is_symlink():
        raise YTMusicWrapperError(f"{path} already exists; choose a new name (nothing is overwritten).")
    if not path.parent.is_dir():
        raise YTMusicWrapperError(f"The folder {path.parent} does not exist.")
    return path


def export_bundle(path: Path, library_root: Path, keys: Optional[list[str]] = None, *,
                  with_audio: bool = True, store: Optional[NotesStore] = None) -> BundleReport:
    """Write the notes (all, or `keys`) and, unless with_audio is False, their songs' tracks to a new .zip.

    The bundle is built in a private temporary file next to the target and
    takes its name only when complete, so a failed export leaves nothing.
    Called by: the `note` command (--export), the window (File > Export notes).
    """
    store = store or NotesStore()
    notes = store.all()
    if keys is not None:
        wanted = set(keys)
        notes = [n for n in notes if n.key in wanted]
        missing = wanted - {n.key for n in notes}
        if missing:
            raise YTMusicWrapperError(f"No note for: {', '.join(sorted(missing))}")
    if not notes:
        raise YTMusicWrapperError("There are no notes to export.")
    target = _output_path(path)
    library = LibraryIndex(library_root)
    root = library_root.resolve()
    report = BundleReport(path=target)
    manifest: dict[str, Any] = {"format": _FORMAT, "version": _VERSION, "created": round(time.time(), 3),
                                "notes": {}, "audio": {}}
    tmp = target.with_name(f".{target.name}.part")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        raise YTMusicWrapperError(f"{tmp} is left from an export that did not finish; delete it, "
                                  "then export again.") from None
    try:
        with os.fdopen(fd, "wb") as raw, zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as bundle:
            total = 0
            for note in notes:
                manifest["notes"][note.key] = {"title": note.title, "text": note.text, "updated": note.updated}
                bundle.writestr(_note_file_name(note.key), f"{note.title or note.key}\n\n{note.text}\n")
                report.notes += 1
                if not with_audio or note.kind != "song":
                    continue
                audio = library.lookup(note.item_id)
                if audio is None or not audio.is_file() or audio.is_symlink():
                    continue
                size = audio.stat().st_size
                total += size
                if size > _MAX_TRACK_BYTES or total > _MAX_TOTAL_BYTES:
                    report.skipped.append(f"{audio.name}: too big for one bundle")
                    continue
                try:
                    rel = audio.resolve().relative_to(root).as_posix()
                except ValueError:
                    rel = audio.name                 # outside the library: kept by its name alone
                if not _rel_ok(rel):
                    report.skipped.append(f"{audio.name}: a name the bundle cannot carry")
                    continue
                entry = library.entry(note.item_id) or {}
                manifest["audio"][note.key] = {
                    "path": rel, "artist": str(entry.get("artist") or ""), "album": str(entry.get("album") or ""),
                    "title": str(entry.get("title") or note.title), "bytes": size}
                bundle.write(audio, f"audio/{rel}", compress_type=zipfile.ZIP_STORED)   # already compressed
                report.tracks += 1
            bundle.writestr(_MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _trace("export_bundle", f"{report.notes} note(s), {report.tracks} track(s)")
    return report


def _read_manifest(bundle: zipfile.ZipFile) -> dict[str, Any]:
    """The bundle's manifest, read with a size cap (the zip header's own size is not trusted)."""
    try:
        member = bundle.getinfo(_MANIFEST)
    except KeyError:
        raise YTMusicWrapperError("This is not a notes bundle (it has no manifest.json).") from None
    try:
        data = _read_member(bundle, member, _MAX_MANIFEST_BYTES)
    except _ZIP_READ_ERRORS as exc:
        raise YTMusicWrapperError(f"The bundle is damaged and cannot be read: {type(exc).__name__}") from None
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise YTMusicWrapperError(f"The bundle's manifest is damaged: {exc}") from None
    if not isinstance(manifest, dict) or manifest.get("format") != _FORMAT:
        raise YTMusicWrapperError("This is not a notes bundle (its manifest says otherwise).")
    if not isinstance(manifest.get("version"), int) or manifest["version"] > _VERSION:
        raise YTMusicWrapperError("This bundle was made by a newer version of the tool; update it first.")
    if not isinstance(manifest.get("notes"), dict) or not isinstance(manifest.get("audio", {}), dict):
        raise YTMusicWrapperError("The bundle's manifest is damaged (no notes).")
    if len(manifest["notes"]) > _MAX_NOTES:
        raise YTMusicWrapperError(f"The bundle holds more than {_MAX_NOTES:,} notes; it is not imported.")
    return manifest


def _read_member(bundle: zipfile.ZipFile, member: zipfile.ZipInfo, limit: int) -> bytes:
    """One small member's bytes, never more than `limit` (counted while reading)."""
    if stat.S_ISLNK(member.external_attr >> 16):
        raise YTMusicWrapperError(f"{member.filename}: a link inside a bundle is never followed.")
    out = bytearray()
    with bundle.open(member) as stream:
        while chunk := stream.read(_CHUNK):
            out += chunk
            if len(out) > limit:
                raise YTMusicWrapperError(f"{member.filename} in the bundle is too big.")
    return bytes(out)


def _copy_member(bundle: zipfile.ZipFile, member: zipfile.ZipInfo, dest: Path, room: int) -> int:
    """Copy one track out of the bundle into a new file `dest` (never overwriting); returns its size.

    Written to a temporary name first (created new, never through a link),
    renamed only when complete and within the caps. The bytes are counted as
    they are read (the zip's own size field is not trusted): more than
    min(_MAX_TRACK_BYTES, room), or the disk getting nearly full, stops it.
    """
    if stat.S_ISLNK(member.external_attr >> 16):
        raise YTMusicWrapperError("a link inside a bundle is never followed")
    tmp = dest.with_name(f".{dest.name}.import")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    written = 0
    try:
        with os.fdopen(fd, "wb") as out, bundle.open(member) as stream:
            limit = min(_MAX_TRACK_BYTES, room)
            next_check = 0
            while chunk := stream.read(_CHUNK):
                written += len(chunk)
                if written > limit:
                    raise YTMusicWrapperError("the track is too big (or the bundle's size limit is reached)")
                if written >= next_check:
                    if shutil.disk_usage(dest.parent).free < len(chunk) + _FREE_MARGIN:
                        raise YTMusicWrapperError("not enough free space")
                    next_check = written + _FREE_CHECK_EVERY
                out.write(chunk)
        if dest.exists() or dest.is_symlink():
            raise YTMusicWrapperError("a file of that name appeared meanwhile")
        os.replace(tmp, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return written


def _safe_destination(library_root: Path, rel: str) -> Path:
    """Where a track goes: library_root/rel. Each folder on the way is made one at a time and must be a
    real folder (never a link), so nothing is ever made or written outside the library."""
    root = library_root.resolve()
    root.mkdir(parents=True, exist_ok=True)         # your library itself (the --outdir you gave)
    parts = PurePosixPath(rel).parts
    folder = root
    for name in parts[:-1]:
        folder = folder / name
        try:
            folder.mkdir(mode=0o755)
        except FileExistsError:
            pass
        st = folder.lstat()
        if not stat.S_ISDIR(st.st_mode):           # a link (even to a folder) or a file: refused
            raise YTMusicWrapperError(f"{folder.relative_to(root)} in your library is not a plain folder")
    return folder / parts[-1]


def import_bundle(path: Path, library_root: Path, *, replace: bool = False, with_audio: bool = True,
                  store: Optional[NotesStore] = None) -> BundleReport:
    """Add a bundle's notes to yours and (unless with_audio is False) its tracks to your library.

    Notes: one you do not have is added; one you have with the same text is
    left; one you have with other text is kept as yours (counted in `kept`)
    unless `replace`. Tracks: only for songs not in your library already,
    only into a new file. Raises YTMusicWrapperError for a file that is not
    a valid bundle; a single bad note or track is skipped and listed.
    Called by: the `note` command (--import), the window (File > Import notes).
    """
    store = store or NotesStore()
    path = Path(os.path.expanduser(str(path)))
    report = BundleReport(path=path)
    if not path.is_file():                          # not a folder, a device or a pipe
        raise YTMusicWrapperError(f"{path} is not a bundle file.")
    try:
        bundle = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise YTMusicWrapperError(f"{path} cannot be read as a bundle: {exc}") from None
    with bundle:
        manifest = _read_manifest(bundle)
        mine = {n.key: n for n in store.all()}
        for key, entry in manifest["notes"].items():
            if (not isinstance(key, str) or not _valid_key(key) or not isinstance(entry, dict)
                    or not isinstance(entry.get("text"), str)):
                report.skipped.append(f"{_clamp_text(str(key), 40)!r}: not a note this tool can keep")
                continue
            try:
                text = clean_note_text(entry["text"][:_MAX_NOTE_CHARS + 1])
            except YTMusicWrapperError as exc:
                report.skipped.append(f"{key}: {exc}")
                continue
            if not text:
                continue
            title = _clamp_text(str(entry.get("title") or ""), 300)
            have: Optional[Note] = mine.get(key)
            if have is not None and have.text == text:
                continue
            if have is not None and not replace:
                report.kept += 1
                continue
            try:
                store.set(key, text, title, expected=have.updated if have else 0.0)
            except NoteChanged:
                report.kept += 1                    # changed meanwhile somewhere else: yours wins
                continue
            except YTMusicWrapperError as exc:      # e.g. you have the most notes kept: said, the rest go on
                report.skipped.append(f"{key}: {_clamp_text(str(exc), 200)}")
                continue
            report.notes += 1
        if with_audio:
            _import_tracks(bundle, manifest, library_root, report)
    _trace("import_bundle", f"{report.notes} note(s), {report.tracks} track(s), {report.kept} kept")
    return report


def _import_tracks(bundle: zipfile.ZipFile, manifest: dict[str, Any], library_root: Path,
                   report: BundleReport) -> None:
    """Copy the bundle's tracks that are not in the library yet into it, and record them."""
    library = LibraryIndex(library_root)
    total = 0
    for key, entry in manifest.get("audio", {}).items():
        kind, _, video_id = str(key).partition(":")
        if kind != "song" or not _valid_key(str(key)) or not isinstance(entry, dict):
            continue
        rel = entry.get("path")
        if not isinstance(rel, str) or not _rel_ok(rel):
            report.skipped.append(f"{key}: an unsafe or unknown file name; not imported")
            continue
        if library.lookup(video_id) is not None:
            continue                                  # you have it already
        try:
            member = bundle.getinfo(f"audio/{rel}")
        except KeyError:
            report.skipped.append(f"{key}: its track is missing from the bundle")
            continue
        if total >= _MAX_TOTAL_BYTES:
            report.skipped.append(f"{key}: over the bundle size limit; not imported")
            continue
        try:
            dest = _safe_destination(library_root, rel)
            if dest.exists() or dest.is_symlink():
                report.skipped.append(f"{key}: {rel} already exists in your library; not overwritten")
                continue
            total += _copy_member(bundle, member, dest, _MAX_TOTAL_BYTES - total)   # real bytes, not the header's
        except (OSError, YTMusicWrapperError) + _ZIP_READ_ERRORS as exc:
            report.skipped.append(f"{key}: {_clamp_text(str(exc) or type(exc).__name__, 200)}")
            continue
        library.record(video_id, dest, artist=str(entry.get("artist") or ""),
                       album=str(entry.get("album") or ""), title=str(entry.get("title") or ""))
        report.tracks += 1
