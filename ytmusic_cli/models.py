"""ytmusic_cli/models.py: the small data containers passed between modules

Overview: Beginner Guide, chapter "ytmusic_cli/models.py".
"""


from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from .constants import FALLBACK_ARTIST
from .hardening import _clamp_text, _safe_metadata_value, _safe_remote_url, _strip_control


# ============================================================================
# 4. DATA CONTAINERS
# ============================================================================

@dataclass
class SearchResult:
    """One search result, in the shape the rest of the program uses.

    Built by YouTubeMusic._to_result() from ytmusicapi's raw dictionary.
    `id` is a video, browse or playlist ID depending on `type`.
    """
    type: str
    id: str
    title: str
    artists: list[str] = field(default_factory=list)
    album: Optional[str] = None
    duration: Optional[str] = None
    year: Optional[str] = None
    url: Optional[str] = None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    def __str__(self) -> str:
        """The one-line text shown by `search`, e.g. "[song] Artist - Title  URL".

        Called by: Python's built-in str, through print and f-strings, where _cmd_search, _cmd_play and
        _print_partial_matches show one result's line (no direct call).
        """
        who = ", ".join(_safe_metadata_value(a) for a in self.artists if a)
        label = f"{who} - {_safe_metadata_value(self.title)}" if who else _safe_metadata_value(self.title)
        url = _strip_control(self.url or "")
        return f"[{self.type}] {label}" + (f"  {url}" if url else "")

    def to_dict(self, include_raw: bool = False) -> dict[str, Any]:
        """Turn the result into a plain dict (for JSON and for the cache file).

        Called by: LastSearchCache.save(), _cmd_search(), _cmd_play().
        """
        d = asdict(self)
        if not include_raw:
            d.pop("raw", None)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SearchResult":
        """Rebuild a result from the cache file, cleaning every field again.

        Called by: LastSearchCache.load().
        """
        artists_raw = d.get("artists")
        return cls(
            type=_clamp_text(d.get("type") or "unknown", 32),
            id=_clamp_text(d.get("id") or "", 128),
            title=_clamp_text(d.get("title") or ""),
            artists=([_clamp_text(a) for a in artists_raw if a]
                     if isinstance(artists_raw, list) else []),
            album=_clamp_text(d["album"]) if d.get("album") else None,
            duration=_clamp_text(d["duration"], 32) if d.get("duration") else None,
            year=_clamp_text(d["year"], 8) if d.get("year") else None,
            url=_safe_remote_url(d.get("url")),
        )


@dataclass
class QueueEntry:
    """One track in the stored queue.

    `target` is what mpv is given: a YouTube link, or the path of the
    downloaded file. `source` is "remote" or "local" to match.
    """
    video_id: str
    title: str
    artist: str = ""
    album: str = ""
    target: str = ""
    source: str = ""

    def label(self) -> str:
        """The "Artist - Title" text shown by `queue list`.

        Called by: _queue_cmd_add(), _queue_cmd_remove(), _print_clear_result(),
        _print_queue_list().
        """
        who = _safe_metadata_value(self.artist) or FALLBACK_ARTIST
        title = _safe_metadata_value(self.title) or self.video_id
        return f"{who} - {title}"


@dataclass
class AlbumResolution:
    """Everything known about an album's tracks while they are being resolved.

    A "slot" is one position in the album. slots[i] is that track's video
    ID, or None while it is still missing. slot_titles / slot_numbers /
    slot_artists describe the same positions. `rows` is the finished list
    of playable tracks, rebuilt from the slots by
    YouTubeMusic._rebuild_album_rows(). Built by resolve_album_report() and
    completed by _complete_album().
    """
    title: str
    rows: list[tuple[str, str, str, str, str]] = field(default_factory=list)
    track_numbers: dict[str, int] = field(default_factory=dict)
    track_count: Optional[int] = None
    backfilled: int = 0
    album_artist: str = ""
    slot_titles: list[str] = field(default_factory=list)
    slot_numbers: list[Optional[int]] = field(default_factory=list)
    slot_artists: list[str] = field(default_factory=list)
    slots: list[Optional[str]] = field(default_factory=list)
    playlist_rows: list[dict[str, Any]] = field(default_factory=list)
    playlist_note: str = ""
    other_versions: list[tuple[str, str, str]] = field(default_factory=list)
    unavailable_rows: int = 0

    def missing_slots(self) -> list[int]:
        """Positions (0-based) that still have no video ID.

        Called by: _fill_from_library(), _album_report(), _album_loose_plan(),
        _prompt_album_fill(), _fill_by_search(), AlbumResolution.needs_fill(),
        _debug_missing_rows(), _fill_strictly(), YouTubeMusic.fill_from_other_versions().
        """
        return [i for i, vid in enumerate(self.slots) if vid is None]

    def needs_fill(self) -> bool:
        """True if some tracks are missing, so --album-fill has work to do.

        Called by: _complete_album().
        """
        return bool(self.missing_slots()) or self.shortfall_message() is not None

    def shortfall_message(self) -> Optional[str]:
        """The "resolved N of M tracks" line, or None when nothing is missing.

        Called by: AlbumResolution.needs_fill(), _report_album_shortfall().
        """
        if self.track_count is None or len(self.rows) >= self.track_count:
            return None
        return (f"album '{self.title}' resolved {len(self.rows)} of "
                f"{self.track_count} tracks; the rest have no video ID from "
                "YouTube Music")
