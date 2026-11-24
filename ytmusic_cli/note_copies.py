"""ytmusic_cli/note_copies.py: optional archival copies of your notes, kept with the music (14.4.1).

Your notes live in notes.json (notes.py). For archiving, a song's note can
also be kept with its downloaded file, in either or both of two ways, both
off until you turn them on (`note --copies file|tags|both|none`, or File >
Settings in the window):

    file   a text file beside the track: "<track name> [ID].note.txt",
           with the song's title and link above the note
    tags   the track's comment tag: the note, then the song's link. yt-dlp
           puts that link in the comment when it downloads, so nothing is
           lost: deleting the note puts the link back on its own

Both are copies, written from notes.json and never read back: change a note
in the tool (window or `note`), not in the copy. They are kept in step when
a note is saved, when a song with a note is downloaded, and for every note
at once by `note --copies ...` (which turns them on). Turning a copy off
stops writing it; copies already written stay (they are your archive).
Album, playlist and artist notes have no single file to sit beside; they
are kept in notes.json and in exports (`note --export`).

Safety: the folder is your library; the .note.txt is written atomically,
0600, never through a symlink. The tag is rewritten by ffmpeg into a new
file next to the track (no re-encoding: -c copy), which then replaces it;
the note reaches ffmpeg as one argument of a list, never through a shell.
"""

import contextlib
import os
import subprocess  # nosec B404 - ffmpeg from the trusted list, list arguments, never a shell
import time
from pathlib import Path
from typing import Optional

from .constants import _FFMPEG_TIMEOUT, _TRUSTED_FFMPEG, YTMusicWrapperError
from .cookie_files import _atomic_write_private, _load_cookie_config, _save_cookie_config
from .hardening import _clamp_text, _ensure_not_symlink, _resolve_tool, _trace, song_url
from .notes import Note, NotesStore
from .storage import LibraryIndex

_SETTING = "note_copies"
COPY_CHOICES = ("none", "file", "tags", "both")
_SIDECAR_SUFFIX = ".note.txt"


def copies_setting() -> tuple[bool, bool]:
    """(file, tags): which archival copies are kept. Both False unless you turned them on.

    A damaged setting counts as off (and is replaced at the next change).
    Called by: update_copies(), the `note` command, the window's Settings.
    """
    try:
        raw = _load_cookie_config().get(_SETTING)
    except YTMusicWrapperError:
        return False, False
    if not isinstance(raw, dict):
        return False, False
    return raw.get("file") is True, raw.get("tags") is True


def copies_choice() -> str:
    """The setting as one word: none, file, tags or both."""
    file_on, tags_on = copies_setting()
    return "both" if file_on and tags_on else "file" if file_on else "tags" if tags_on else "none"


def store_copies(choice: str) -> str:
    """Save which copies to keep (none, file, tags, both); returns what to say.

    Called by: the `note` command (--copies), the window's Settings.
    """
    choice = str(choice or "").strip().lower()
    if choice not in COPY_CHOICES:
        raise YTMusicWrapperError(f"Choose from: {', '.join(COPY_CHOICES)}.")
    cfg = _load_cookie_config()
    if choice == "none":
        cfg.pop(_SETTING, None)
    else:
        cfg[_SETTING] = {"file": choice in ("file", "both"), "tags": choice in ("tags", "both")}
    _save_cookie_config(cfg)
    return {"none": "Archival copies of notes are off (copies already written are kept).",
            "file": "Notes are now copied beside each downloaded song (.note.txt).",
            "tags": "Notes are now copied into each downloaded song's comment tag.",
            "both": "Notes are now copied beside each downloaded song (.note.txt) and into its comment tag.",
            }[choice]


def sidecar_path(audio: Path) -> Path:
    """The .note.txt beside a track: "<name> [ID].m4a" -> "<name> [ID].note.txt"."""
    return audio.with_name(audio.stem + _SIDECAR_SUFFIX)


def _sidecar_text(video_id: str, note: Note, title: str = "") -> str:
    """What the .note.txt holds: the song's title and link, when it was saved, then the note."""
    saved = time.strftime("%Y-%m-%d %H:%M", time.localtime(note.updated)) if note.updated else "unknown"
    title = _clamp_text(note.title or title, 300) or video_id
    return (f"YouTube Music note: {title}\n{song_url(video_id)}\n"
            f"(saved {saved}; the record is kept in the tool's notes.json)\n\n{note.text}\n")


def _write_sidecar(audio: Path, video_id: str, note: Optional[Note], title: str = "") -> str:
    """Write (or, for a deleted note, remove) the .note.txt beside `audio`; returns what was done."""
    path = sidecar_path(audio)
    _ensure_not_symlink(path, "note copy")
    if note is None:
        if path.is_file():
            path.unlink()
            return f"removed {path.name}"
        return ""
    _atomic_write_private(path, _sidecar_text(video_id, note, title).encode("utf-8"))
    return f"wrote {path.name}"


def _write_comment(audio: Path, video_id: str, note: Optional[Note]) -> str:
    """Set the track's comment tag to the note and the song's link (the link alone for no note).

    ffmpeg copies every stream as it is (-map 0 -c copy, keeping the other
    tags and any cover picture) into a new file beside the track, which then
    replaces it. Raises YTMusicWrapperError when ffmpeg fails.
    """
    # The note was cleaned when saved (no control characters but new lines and tabs); it goes to
    # ffmpeg inside the one argument "comment=...", so it can never be read as an option.
    comment = f"{note.text}\n\n{song_url(video_id)}" if note else song_url(video_id)
    ffmpeg = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    tmp = audio.with_name(f"{audio.stem}.notetag{audio.suffix}")
    _ensure_not_symlink(tmp, "tag temp file")
    _ensure_not_symlink(audio, "track")
    # For Ogg (opus) the comment belongs to the audio stream; elsewhere to the file.
    target = ["-metadata:s:a:0"] if audio.suffix.lower() == ".opus" else ["-metadata"]
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio),
           "-map", "0", "-c", "copy", "-map_metadata", "0", *target, f"comment={comment}", str(tmp)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, shell=False,  # nosec B603
                       timeout=_FFMPEG_TIMEOUT)
    except subprocess.CalledProcessError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        detail = _clamp_text((exc.stderr or b"").decode("utf-8", "replace").strip(), 300)
        raise YTMusicWrapperError(f"the note could not be written into {audio.name}'s tags: {detail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise YTMusicWrapperError(f"the note could not be written into {audio.name}'s tags: "
                                  f"{type(exc).__name__}") from None
    os.replace(tmp, audio)
    return f"tagged {audio.name}"


def update_copies(key: str, library_root: Path, *, store: Optional[NotesStore] = None,
                  audio: Optional[Path] = None) -> list[str]:
    """Bring the archival copies of note `key` in step with notes.json; returns what was done.

    Only a song's note, only when its track is in your library, and only the
    copies you turned on. `audio`: the track's file when already known (just
    downloaded); otherwise the library index finds it. Raises
    YTMusicWrapperError for a copy that could not be written (the note
    itself is safe in notes.json either way).
    Called by: the `note` command, the window (after a save), download (after a track).
    """
    file_on, tags_on = copies_setting()
    kind, _, video_id = key.partition(":")
    if kind != "song" or not (file_on or tags_on):
        return []
    library = LibraryIndex(library_root)
    if audio is None:
        audio = library.lookup(video_id)
    if audio is None or not audio.is_file():
        return []
    title = str((library.entry(video_id) or {}).get("title") or "")   # for a note saved without one
    note = (store or NotesStore()).get(key)
    done = []
    if file_on:
        done.append(_write_sidecar(audio, video_id, note, title))
    if tags_on:
        done.append(_write_comment(audio, video_id, note))
    _trace("update_copies", f"{key}: {', '.join(d for d in done if d) or 'nothing to do'}")
    return [d for d in done if d]


def update_all_copies(library_root: Path) -> tuple[int, list[str]]:
    """Write the copies of every song note whose track is downloaded; returns (how many, problems).

    One failure does not stop the rest; each is listed. Called by: `note --copies`, the window's Settings.
    """
    store = NotesStore()
    library = LibraryIndex(library_root)
    count, problems = 0, []
    for note in store.all():
        if note.kind != "song":
            continue
        audio = library.lookup(note.item_id)
        if audio is None:
            continue
        try:
            if update_copies(note.key, library_root, store=store, audio=audio):
                count += 1
        except (OSError, YTMusicWrapperError) as exc:
            problems.append(f"{note.key}: {_clamp_text(str(exc), 200)}")
    return count, problems
