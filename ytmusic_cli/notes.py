"""ytmusic_cli/notes.py: your notes on songs, albums, playlists, podcasts and artists.

Overview: Beginner Guide, chapter "ytmusic_cli/notes.py".
"""

import contextlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from .constants import _CONTROL_RE, _MAX_INPUT, _PODCAST_BROWSE_PREFIX, YTMusicWrapperError
from .cookie_files import _atomic_write_private, _config_dir
from .hardening import (
    _clamp_text, _is_valid_id, _read_small_file, _strip_control, episode_video_id, extract_id, podcast_id,
)
from .storage import _file_lock

_NOTES_NAME = "notes.json"
_MAX_NOTE_CHARS = 10_000
_MAX_NOTES = 5_000
_MAX_NOTES_BYTES = 8 * 1024 * 1024
NOTE_KINDS = ("song", "album", "playlist", "podcast", "artist")
_KEEP_IN_NOTES = {"\n", "\t"}


class NoteChanged(YTMusicWrapperError):
    """The note was saved somewhere else after it was shown (NotesStore.set's `expected`)."""


@dataclass(frozen=True)
class Note:
    """One saved note.

        key       "kind:ID" (note_key)
        title     what the item was called when the note was last saved ("" if unknown)
        text      the note itself
        updated   when it was last saved (seconds since 1970)
    """
    key: str
    title: str
    text: str
    updated: float

    @property
    def kind(self) -> str:
        """song, album, playlist, podcast or artist.

        Called by: _note_json(), update_all_copies(), export_bundle().
        """
        return self.key.split(":", 1)[0]

    @property
    def item_id(self) -> str:
        """The YouTube Music ID part of the key.

        Called by: _note_json(), update_all_copies(), export_bundle().
        """
        return self.key.split(":", 1)[1]


def _valid_key(key: str) -> bool:
    """True if `key` is "kind:ID" with a known kind and an ID of that kind's shape.

    Called by: make_key(), NotesStore._read() (every key read back from the file).
    """
    kind, _, item_id = key.partition(":")
    if kind not in NOTE_KINDS or not item_id or len(item_id) > 64:
        return False
    if kind == "song":
        return _is_valid_id(item_id)
    if kind == "album":
        return item_id.startswith("MPREb_") and item_id.replace("_", "").replace("-", "").isalnum()
    if kind == "artist":
        return item_id.startswith("UC") and item_id.replace("_", "").replace("-", "").isalnum()
    return item_id.replace("_", "").replace("-", "").isalnum()


def make_key(kind: str, item_id: str) -> str:
    """The note key for a kind and an ID already known (a result row); raises if they do not fit.

    A playlist's "VL" browse prefix is dropped, so a playlist has one key
    however its ID was written (a podcast's "MPSP", the same). A video or an episode is noted as a
    song (the same ID).
    Called by: note_key(), commands_notes._resolve_key(), the window (a selected row, through
    services.note_key_for()).
    """
    kind = "song" if kind in ("video", "episode") else kind
    item_id = _strip_control(str(item_id or "")).strip()
    if kind == "playlist" and item_id.startswith("VL"):
        item_id = item_id[2:]
    elif kind == "podcast":
        item_id = podcast_id(item_id)
    key = f"{kind}:{item_id}"
    if not _valid_key(key):
        raise YTMusicWrapperError(f"Notes are for songs, episodes, albums, playlists, podcasts and artists; {kind!r} "
                                  f"{_clamp_text(item_id, 40)!r} is not one.")
    return key


def _is_podcast_link(text: str) -> bool:
    """True when the link's path (not its query or fragment) is a /podcast/ page. Called by: link_kind()."""
    try:
        return urlparse(text if "://" in text else "https://" + text).path.startswith("/podcast/")
    except ValueError:
        return False


def link_kind(text: str) -> tuple[str, str]:
    """(kind, ID) of a link or ID: "album", "artist", "playlist", "podcast", "episode" or "song" (offline).

    A link with a list= part is a playlist (or an album's playlist form,
    OLAK5uy_..., reported as "album"); otherwise the ID's shape decides. A podcast is a
    /podcast/ link or an MPSP... ID (reported by its playlist ID); an episode an MPED... ID
    (reported by its video ID). A plain video link cannot say whether it is an episode: it is a "song".
    Raises YTMusicWrapperError for anything that is not a YouTube link or
    ID (extract_id's checks).
    Called by: note_key(), services._link_kind (Open a link in the window).
    """
    text = _clamp_text(str(text or ""), _MAX_INPUT).strip()
    has_list = "list=" in text
    item_id = extract_id(text, prefer="list")
    if item_id.startswith(("MPREb_", "OLAK5uy_")):
        return "album", item_id
    episode = episode_video_id(item_id)
    if episode is not None:
        return "episode", episode
    if item_id.startswith(_PODCAST_BROWSE_PREFIX) or _is_podcast_link(text):
        return "podcast", podcast_id(item_id)
    if item_id.startswith("UC") and not has_list:
        return "artist", item_id
    if has_list or item_id.startswith(("VL", "PL", "RD", "OL", "FL")) or len(item_id) > 11:
        return "playlist", item_id
    return "song", item_id


def note_key(text: str) -> tuple[str, bool]:
    """(key, needs_lookup) for a pasted link or ID, worked out offline.

    needs_lookup is True for an album in its playlist form (OLAK5uy_...):
    the caller turns it into the album's own ID (services.note_key_online)
    so both forms share one note. Raises YTMusicWrapperError for anything
    that is not a YouTube link or ID (extract_id's checks).
    Called by: commands_notes._resolve_key(), services.note_key_for_listing().
    """
    kind, item_id = link_kind(text)
    if item_id.startswith("OLAK5uy_"):
        return make_key("playlist", item_id), True
    return make_key(kind, item_id), False


def clean_note_text(text: str) -> str:
    """A note as it is saved: control characters removed (new lines and tabs kept), cut to the limit.

    Called by: NotesStore.set(), notes_bundle.import_bundle(), note_editors.read_edit_file().
    """
    text = "".join(c for c in str(text or "") if c in _KEEP_IN_NOTES or not _CONTROL_RE.match(c))
    text = text.replace("\r\n", "\n").strip()
    if len(text) > _MAX_NOTE_CHARS:
        raise YTMusicWrapperError(f"A note can be at most {_MAX_NOTE_CHARS:,} characters "
                                  f"(this one has {len(text):,}).")
    return text


def _next_stamp(old: Optional[dict[str, Any]]) -> float:
    """The `updated` time for a new save of a note whose stored entry is `old` (None: a new note).

    The stamp is also the note's version: a window saves only if it still matches (NotesStore.set's
    `expected`). The clock in milliseconds alone gave two saves in the same millisecond the same stamp,
    so a change made elsewhere went unnoticed (207 of 300 back-to-back saves in a test). So the stamp is
    the clock, but always at least 1 ms after the old one (also when the clock was set back). The caller
    holds the notes lock, so no two saves can read the same old stamp.
    Called by: NotesStore.set().
    """
    now = round(time.time(), 3)
    before = (old or {}).get("updated")
    if isinstance(before, (int, float)) and not isinstance(before, bool) and now <= before:
        return round(before + 0.001, 3)
    return now


class NotesStore:
    """notes.json: read on every call (the window and a terminal may both write it), written atomically.

    `folder` is for the tests; normally the settings folder (_config_dir()).
    """

    def __init__(self, folder: Optional[Path] = None) -> None:
        """A store for notes.json in `folder` (None: the settings folder, looked up at each use).

        Called by: _cmd_note(), _refresh_copies(), _cmd_note_files(), update_copies(), update_all_copies(),
        export_bundle(), import_bundle(), and once for the window's store (services._NOTES).
        """
        self._folder = folder
        # The last file read: (device, inode, size, modified time) -> its notes. Selecting a
        # row reads the notes; this skips parsing the file again when it has not changed.
        self._cache: Optional[tuple[tuple[int, int, int, int], dict[str, dict[str, Any]]]] = None

    @property
    def path(self) -> Path:
        """Where the notes are kept.

        Called by: NotesStore._read(), commands_notes._cmd_note_files(), notes_bundle.import_bundle(),
        NotesStore.set().
        """
        return (self._folder or _config_dir()) / _NOTES_NAME

    def _read(self) -> dict[str, dict[str, Any]]:
        """Every valid note in the file, by key. {} when there is no file yet.

        A file that is a link, not yours, too big or not valid JSON raises
        YTMusicWrapperError: it is never read past, and never overwritten.
        Entries with a bad key or bad fields are left out (not shown, and
        dropped at the next save; the file stays valid JSON either way).
        Called by: NotesStore.all(), NotesStore.get(), NotesStore.set().
        """
        path = self.path
        try:
            st = path.lstat()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise YTMusicWrapperError(f"Your notes file cannot be read ({path}: {exc.strerror}).") from None
        stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
        if self._cache is not None and self._cache[0] == stamp:
            return {key: dict(entry) for key, entry in self._cache[1].items()}
        data = _read_small_file(path, _MAX_NOTES_BYTES, require_owner=True)
        if data is None:
            raise YTMusicWrapperError(f"Your notes file cannot be read safely ({path}): it is a link, "
                                      f"not yours, or over {_MAX_NOTES_BYTES // (1024 * 1024)} MB. "
                                      "Move it away to start a new one.")
        try:
            raw = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise YTMusicWrapperError(f"Your notes file is damaged ({path}: {exc}). Notes are not saved "
                                      "until it is fixed or moved away.") from None
        notes = raw.get("notes") if isinstance(raw, dict) else None
        if not isinstance(notes, dict):
            raise YTMusicWrapperError(f"Your notes file is damaged ({path}: no notes in it). "
                                      "Move it away to start a new one.")
        kept: dict[str, dict[str, Any]] = {}
        for key, entry in list(notes.items())[:_MAX_NOTES]:
            if (isinstance(key, str) and _valid_key(key) and isinstance(entry, dict)
                    and isinstance(entry.get("text"), str) and len(entry["text"]) <= _MAX_NOTE_CHARS):
                updated = entry.get("updated")
                kept[key] = {"title": _clamp_text(str(entry.get("title") or ""), 300),
                             "text": entry["text"],
                             "updated": float(updated) if isinstance(updated, (int, float)) else 0.0}
        self._cache = (stamp, kept)
        return {key: dict(entry) for key, entry in kept.items()}

    def get(self, key: str) -> Optional[Note]:
        """The note for `key`, or None. Raises only for an unreadable notes file.

        Called by: services.note_get(), _cmd_note(), update_copies(), NotesStore._read(),
        notes_bundle.export_bundle(), notes_bundle.import_bundle(), NotesStore.set().
        """
        entry = self._read().get(key)
        return Note(key, entry["title"], entry["text"], entry["updated"]) if entry else None

    def all(self) -> list[Note]:
        """Every note, newest first.

        Called by: _cmd_note(), update_all_copies(), export_bundle(), import_bundle().
        """
        notes = [Note(k, e["title"], e["text"], e["updated"]) for k, e in self._read().items()]
        return sorted(notes, key=lambda n: n.updated, reverse=True)

    def set(self, key: str, text: str, title: str = "", *,
            expected: Optional[float] = None) -> Optional[Note]:
        """Save `text` as the note for `key` (empty text deletes it); returns the saved note or None.

        Read, changed and written under one lock, so two writers never lose
        each other's notes. `expected` (the window): the `updated` time of
        the note as it was shown (0.0: there was none). If the note changed
        since (a terminal or another window saved it), NoteChanged is raised
        and nothing is written, so one never silently replaces the other.
        Raises YTMusicWrapperError for a bad key, a note over the limit, too
        many notes, or a notes file that cannot be read.

        Called by: services.note_set(), _cmd_note(), import_bundle().
        """
        if not _valid_key(key):
            raise YTMusicWrapperError("That is not something a note can be kept for.")
        text = clean_note_text(text)
        title = _clamp_text(_strip_control(str(title or "")), 300)
        path = self.path
        with _file_lock(path.with_name(".notes.lock")):
            notes = self._read()
            if expected is not None and notes.get(key, {}).get("updated", 0.0) != expected:
                raise NoteChanged("This note was changed somewhere else (a terminal or another window) "
                                  "since it was shown; your text was not saved. Copy it, then select the "
                                  "item again to see the other version.")
            if not text:
                if notes.pop(key, None) is None:
                    return None
                saved = None
            else:
                old = notes.get(key)
                if old is None and len(notes) >= _MAX_NOTES:
                    raise YTMusicWrapperError(f"You have {_MAX_NOTES:,} notes, the most kept. "
                                              "Delete some first.")
                notes[key] = {"title": title or (old or {}).get("title", ""), "text": text,
                              "updated": _next_stamp(old)}
                saved = Note(key, notes[key]["title"], text, notes[key]["updated"])
            body = (json.dumps({"format": 1, "notes": notes}, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
            if len(body) > _MAX_NOTES_BYTES:
                raise YTMusicWrapperError("Your notes would be too big to keep in one file. Delete some first.")
            _atomic_write_private(path, body)
        with contextlib.suppress(OSError):
            path.chmod(0o600)
        return saved
