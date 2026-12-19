"""ytmusic_cli/ytmusic_api.py: talking to YouTube Music (the YouTubeMusic class).

Overview: Beginner Guide, chapter "ytmusic_cli/ytmusic_api.py".
"""


import difflib
import json
import os
import random
import re
import sys
import time
from pathlib import Path
from collections.abc import Callable
from typing import Any, NamedTuple, Optional

from .constants import (
    _BACKOFF_BASE, _BACKOFF_JITTER, _JITTER_RANGE, _MAX_ATTEMPTS, _MAX_LIMIT, _MAX_QUERY,
    EPISODE_ORDERS, _PODCAST_BROWSE_PREFIX, _RAW_ID_RE, _SEARCH_TITLE_RATIO, _tracker, _ytmusicapi_class, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _extract_ssl_eof, _is_valid_id, _reset_requests_session, _strip_control, _trace, album_url,
    artist_url, extract_id, extract_video_id, normalize_kind, playlist_url, podcast_id, podcast_url, song_url,
)
from .tool_commands import _sanitize_query
from .models import AlbumResolution, QueueEntry, SearchResult
from .secret_files import sanitize_and_validate_auth_path
from .storage import (
    _first_artist_name, _is_transient, _match_playlist_row, _normalize_title_for_match,
    _row_track_number, LastSearch, LastSearchCache, library_root_from_arg, LibraryIndex, PersistentQueue,
)
from .ytdlp_run import _ytdlp_flat_playlist
from .ui import get_ui


# ============================================================================
# 12. YTMUSIC WRAPPER
# ============================================================================


def _expect(answer: Any, kind: type, what: str) -> Any:
    """`answer` if it has the shape this tool reads (a dict = a page, a list = rows); else a clean error.

    YouTube Music changes its answers from time to time, and ytmusicapi
    passes them on as they come. A page where a list should be (or a number,
    or nothing usable) used to crash further down with a bare TypeError; it
    now stops here, saying what was expected.
    Called by: every YouTubeMusic method that reads an answer.
    """
    if isinstance(answer, kind) and not isinstance(answer, bool):
        return answer
    expected = "a page" if kind is dict else "a list"
    raise YTMusicWrapperError(
        f"YouTube Music sent {what} this tool cannot read (expected {expected}, got "
        f"{type(answer).__name__}). YouTube Music may have changed its answers; a newer "
        "ytmusicapi usually fixes this.")


def _rows(value: Any) -> list[dict[str, Any]]:
    """The dict rows of a list-valued field (tracks, other versions ...); [] for anything else.

    Called by: the YouTubeMusic methods that walk tracks or versions.
    """
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _album_track_count(raw: Any) -> Optional[int]:
    """The album page's trackCount as a number, or None when it is missing or not a count.

    YouTube sends an int, or sometimes the digits as text; 0, a negative
    number, True/False or anything else gives None.
    Called by: _album_report_from_page().
    """
    if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0:
        return raw
    if isinstance(raw, str) and raw.isascii() and raw.isdecimal():
        return int(raw) or None
    return None


def _album_artist(raw_artists: Any) -> str:
    """The album's first artist ("" if none): a {"name": ...} row, or plain text.

    Called by: _album_report_from_page().
    """
    if not (isinstance(raw_artists, list) and raw_artists):
        return ""
    first = raw_artists[0]
    if isinstance(first, dict):
        return _clamp_text(first.get("name") or "")
    return _clamp_text(str(first))


def _album_report_from_page(data: dict[str, Any]) -> tuple[AlbumResolution, int]:
    """Step 1 of resolve_album_report: an AlbumResolution from the album page alone.

    Each row's title, track number and artist; its video ID when it is a
    valid one (else the slot is None, to be filled later); how many rows
    YouTube marks unavailable; up to 5 other versions of the album (deluxe,
    explicit, clean ...). With YTMUSIC_DEBUG set, every row without a video
    ID is described on stderr. Returns (the report, the number of rows).
    Called by: YouTubeMusic.resolve_album_report().
    """
    raw_tracks = _rows(data.get("tracks"))
    report = AlbumResolution(
        title=_clamp_text(data.get("title") or ""),
        track_count=_album_track_count(data.get("trackCount")),
        album_artist=_album_artist(data.get("artists") or []),
        slot_titles=[_clamp_text(row.get("title") or "") for row in raw_tracks],
        slot_numbers=[_row_track_number(row) for row in raw_tracks],
        slot_artists=[_first_artist_name(row) for row in raw_tracks],
        slots=[row.get("videoId") if _is_valid_id(row.get("videoId")) else None
               for row in raw_tracks],
    )
    report.unavailable_rows = sum(
        1 for row in raw_tracks
        if not _is_valid_id(row.get("videoId")) and row.get("isAvailable") is False)
    report.other_versions = _album_other_versions(data.get("other_versions"))
    if os.environ.get("YTMUSIC_DEBUG"):
        _debug_missing_rows(report, raw_tracks)
    return report, len(raw_tracks)


def _album_other_versions(raw: Any) -> list[tuple[str, str, str]]:
    """Up to 5 other versions of the album: (browse ID, title, "explicit" / "clean" / "").

    Only versions with a valid browse ID are kept (they are opened later by
    --album-fill versions).
    Called by: _album_report_from_page().
    """
    versions: list[tuple[str, str, str]] = []
    for version in _rows(raw)[:5]:
        if _is_valid_id(version.get("browseId")):
            explicit = version.get("isExplicit")
            label = "explicit" if explicit is True else "clean" if explicit is False else ""
            versions.append((str(version["browseId"]),
                             _clamp_text(version.get("title") or "", 120), label))
    return versions


def _debug_missing_rows(report: AlbumResolution, raw_tracks: list[dict[str, Any]]) -> None:
    """With YTMUSIC_DEBUG: say on stderr what YouTube sent for each row without a video ID.

    Called by: _album_report_from_page().
    """
    for i in report.missing_slots():
        row = raw_tracks[i]
        print(f"[debug] album row #{i + 1} {report.slot_titles[i]!r}: no videoId; "
              f"isAvailable={row.get('isAvailable')!r} isExplicit={row.get('isExplicit')!r} "
              f"videoType={row.get('videoType')!r}", file=sys.stderr)


def _fill_strictly(report: AlbumResolution, used_ids: set[str]) -> None:
    """Step 3 of resolve_album_report: fill missing rows from the album playlist, strictly.

    A missing row is filled only when exactly one playlist row can be it
    (_match_playlist_row: by track number and title, or by title alone),
    and only when that video is not already used by another row and is
    claimed by no other missing row. Updates report.slots and
    report.backfilled, and adds the count to report.playlist_note.
    Called by: YouTubeMusic.resolve_album_report().
    """
    if not report.playlist_rows:
        return
    claims: dict[int, tuple[str, str]] = {}
    for i in report.missing_slots():
        match, how = _match_playlist_row(report.slot_titles[i], report.slot_numbers[i],
                                         report.playlist_rows)
        if match is not None:
            claims[i] = (str(match["videoId"]), how)
    title_claims: dict[str, int] = {}
    all_claims: dict[str, int] = {}
    for vid, how in claims.values():
        all_claims[vid] = all_claims.get(vid, 0) + 1
        if how == "title":
            title_claims[vid] = title_claims.get(vid, 0) + 1
    for i, (vid, _how) in claims.items():
        if vid in used_ids or all_claims[vid] > 1 or title_claims.get(vid, 0) > 1:
            continue
        report.slots[i] = vid
        report.backfilled += 1
    report.playlist_note += f"; strict matching filled {report.backfilled}"



def _debug_line(on: bool, text: str) -> None:
    """Print one "[debug] ..." line to stderr when `on` (YTMUSIC_DEBUG=1).

    Called by: YouTubeMusic.find_album_track().
    """
    if on:
        print(f"[debug] {text}", file=sys.stderr)


class _AlbumCandidate(NamedTuple):
    """What _album_candidate_facts() learned about one search result."""
    title: str
    artists: list[str]
    artist_ok: bool
    title_ok: bool
    excluded: bool
    taken: bool


def _album_candidate_facts(result: SearchResult, want_title: str, want_artist: str,
                           exclude: set[str]) -> _AlbumCandidate:
    """Compare one search result with the missing track: title, artist, id.

    All names are normalised first. An artist matches when either name
    contains the other; a title matches when it is the same, starts with the
    wanted title and a space, or is close enough (_SEARCH_TITLE_RATIO).
    Called by: YouTubeMusic.find_album_track().
    """
    got = _normalize_title_for_match(result.title)
    got_artists = [_normalize_title_for_match(a) for a in result.artists if a]
    artist_ok = not want_artist or any(
        want_artist in a or a in want_artist for a in got_artists)
    title_ok = (
        got == want_title
        or got.startswith(want_title + " ")
        or difflib.SequenceMatcher(None, want_title, got).ratio()
           >= _SEARCH_TITLE_RATIO
    )
    return _AlbumCandidate(got, got_artists, artist_ok, title_ok,
                           result.id in exclude, not _is_valid_id(result.id))


def _print_album_candidate(pos: int, result: SearchResult, want_title: str,
                           facts: _AlbumCandidate) -> None:
    """YTMUSIC_DEBUG only: say why one search result was accepted or rejected.

    Called by: YouTubeMusic.find_album_track().
    """
    ratio = difflib.SequenceMatcher(None, want_title, facts.title).ratio()
    reason = (
        "excluded (already used)" if facts.excluded
        else "no valid id" if facts.taken
        else "artist mismatch" if not facts.artist_ok
        else "title mismatch" if not facts.title_ok
        else "ok"
    )
    print(f"[debug]   #{pos} id={result.id} title={result.title!r} "
          f"-> norm={facts.title!r} artist={result.artists!r} "
          f"-> norm={facts.artists!r} ratio={ratio:.2f} {reason}",
          file=sys.stderr)


def _album_title_match(got: str, want_title: str) -> Optional[tuple[float, str]]:
    """How well a normalised title fits the wanted one: (ratio, wording), or None.

    The same title, or one that starts with it and a space, scores 1.0.
    Otherwise the similarity must reach _SEARCH_TITLE_RATIO.
    Called by: YouTubeMusic.find_album_track().
    """
    if got == want_title or got.startswith(want_title + " "):
        return 1.0, "same title"
    ratio = difflib.SequenceMatcher(None, want_title, got).ratio()
    if ratio < _SEARCH_TITLE_RATIO:
        return None
    return ratio, f"similar title, {ratio:.0%}"


def _reserve_budget(yt_tracker: Any, use_tracker: bool, endpoint_key: str, name: str, attempt: int,
                    previous: Optional[BaseException]) -> bool:
    """Reserve one request in the call budget. True if one was reserved, False when no tracker is in use.

    A refusal (limit, damaged budget file) leaves as YTMusicWrapperError and the request is not made; on a
    retry it also names the error that made the retry necessary.
    Called by: YouTubeMusic._call().
    """
    if not (use_tracker and yt_tracker is not None):
        return False
    retry_note = ""
    if attempt > 1 and previous is not None:
        retry_note = f" (retry {attempt} of {name}, after: {_clamp_text(str(previous), 120)})"
    try:
        yt_tracker.record_endpoint_call(endpoint_key)
    except yt_tracker.SafetyBufferBreachedException as exc:
        raise YTMusicWrapperError(
            f"Budget safety buffer reached, call not made{retry_note}: {exc} "
            f"Wait for older calls to age out, or use --no-tracker."
        ) from exc
    except yt_tracker.QuotaExceededException as exc:
        raise YTMusicWrapperError(
            f"Budget exhausted, call not made{retry_note}: {exc} "
            f"Wait for older calls to age out, or use --no-tracker."
        ) from exc
    except Exception as exc:  # noqa: BLE001 - your own tracker file may fail in any way (its disk, its lock); one clear error
        raise YTMusicWrapperError(
            f"The call budget could not be checked ({type(exc).__name__}: {_clamp_text(str(exc), 200)}); "
            "call not made. Fix the tracker's state file, or use --no-tracker."
        ) from exc
    return True

def _settle_budget(yt_tracker: Any, reserved: bool, endpoint_key: str, name: str) -> None:
    """Commit a reserved request (it stays counted). Does nothing when `reserved` is False.

    A commit that fails is said on stderr and never raised: it must not hide the answer of a call that
    worked, or replace the real error of one that failed.
    Called by: YouTubeMusic._call().
    """
    if not reserved or yt_tracker is None:
        return
    try:
        yt_tracker.commit_endpoint_call(endpoint_key)
    except Exception as commit_exc:  # noqa: BLE001 - your own tracker may fail in any way; said, never raised
        get_ui().say(f"  [tracker] could not commit the reservation for {name}: "
                     f"{_clamp_text(str(commit_exc), 200)}", error=True)


class YouTubeMusic:
    """Everything that talks to YouTube Music, through the ytmusicapi library.

    Holds the library index, the stored queue and the last-search cache
    for one library folder. Every network call goes through _call(), which
    adds the budget check, a short random pause and retries.
    """
    def __init__(self, auth: Optional[str] = None, language: str = "en",
                 location: Optional[str] = None,
                 use_tracker: Optional[bool] = None,
                 library_root: Optional[str] = None,
                 auth_headers: Optional[dict[str, str]] = None) -> None:
        """Connect to YouTube Music and open the library.

            auth           path of the --auth file, or None for signed-out use
            auth_headers   instead of a file: sign-in headers made in memory
                           from your saved login (signin._ytmusic_login_headers);
                           handed to ytmusicapi as JSON text, never written to
                           disk
            use_tracker    False for --no-tracker
            library_root   the --outdir value

        Called by: _run_command(), _album_report(), _cmd_download(), _resolve_key(), _queue_cmd_add(),
        services.make_client().
        """
        if not isinstance(language, str) or not language.strip():
            raise YTMusicWrapperError("Language must be a non-empty string.")
        if location is not None and (not isinstance(location, str) or not location.strip()):
            raise YTMusicWrapperError("Location must be a non-empty string or None.")
        kwargs: dict[str, Any] = {"language": _clamp_text(language, 16)}
        if location:
            kwargs["location"] = _clamp_text(location, 64)
        if auth and auth_headers:
            raise YTMusicWrapperError("Give an auth file or sign-in headers, not both.")
        self._authed = bool(auth or auth_headers)
        sanitized_auth = sanitize_and_validate_auth_path(auth) if auth else None
        if auth_headers:
            sanitized_auth = json.dumps(auth_headers)
        yt_tracker = _tracker() if use_tracker is not False else None
        self._yt_tracker = yt_tracker
        self._use_tracker = bool(yt_tracker) if use_tracker is None else bool(use_tracker)
        if self._use_tracker and yt_tracker is not None:
            try:
                yt_tracker.get_current_usage()
            except Exception as exc:  # noqa: BLE001 - yt_tracker.py is your own helper; any error is traced
                _trace("YouTubeMusic.__init__", f"yt_tracker.get_current_usage failed: {exc!r}")
        self._library_root = library_root_from_arg(library_root)
        self._library = LibraryIndex(self._library_root)
        self._queue = PersistentQueue(self._library_root)
        self._last_search = LastSearchCache(self._library_root)
        YTMusic = _ytmusicapi_class()
        try:
            self._yt = YTMusic(sanitized_auth, **kwargs) if sanitized_auth else YTMusic(**kwargs)
        except (ValueError, TypeError, FileNotFoundError, PermissionError) as exc:
            if auth_headers:                    # the message could quote a header: never shown
                raise YTMusicWrapperError("ytmusicapi did not accept the sign-in made from your "
                                          f"saved login ({type(exc).__name__}).") from None
            raise YTMusicWrapperError(f"YTMusic configuration error: {exc}") from exc
        except Exception as exc:
            if auth_headers:
                raise YTMusicWrapperError("ytmusicapi could not start with the sign-in made from "
                                          f"your saved login ({type(exc).__name__}).") from None
            raise YTMusicWrapperError(f"Failed to initialise YTMusic: {exc}") from exc

    @property
    def library(self) -> LibraryIndex:
        """The LibraryIndex for this library folder.

        Called by: _download_and_wait(), services.in_library().
        """
        return self._library

    @property
    def library_root(self) -> Path:
        """The library folder as a Path.

        Called by: services.play_result(), services.start_download(), _cmd_play(), _fill_from_library(),
        _album_report(), _download_in_background(), _download_and_wait().
        """
        return self._library_root

    def library_lookup(self, video_id_or_url: str) -> Optional[Path]:
        """The downloaded file for an ID or link, or None.

        Called by: playable_target().
        """
        try:
            vid = extract_video_id(video_id_or_url)
        except YTMusicWrapperError:
            return None
        return self._library.lookup(vid)

    def _call(self, func: Callable[..., Any], endpoint_key: str, *args: Any, **kwargs: Any) -> Any:
        """Make one ytmusicapi call with budget check, pause and retries.

            func           the ytmusicapi method to call
            endpoint_key   the budget label, e.g. "search.list"
        Steps, for each attempt (up to 3): wait a moment; reserve the call with
        yt_tracker (it may refuse); call. Every attempt is counted, a retry as
        much as the first try, and a request that failed stays counted too:
        YouTube may have received it. On a temporary error wait longer and
        retry. Every error leaves here as YTMusicWrapperError.

        Called by: 13 functions, e.g. YouTubeMusic.search(), suggestions(), partial_matches(), get_song(),
        get_album().
        """
        name = endpoint_key or getattr(func, "__name__", "request")
        last_exc: Optional[BaseException] = None
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            time.sleep(random.uniform(*_JITTER_RANGE))
            reserved = _reserve_budget(self._yt_tracker, self._use_tracker, endpoint_key, name, attempt, last_exc)
            try:
                result = func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - kept as last_exc; retried or raised after the loop
                last_exc = exc
                if _extract_ssl_eof(exc):
                    reset = _reset_requests_session(getattr(self._yt, "_session", None))
                    get_ui().say("  [network] SSL EOF detected"
                        + (" — pool cleared" if reset else "")
                        + f"; retrying ({attempt}/{_MAX_ATTEMPTS})...", error=True)
                _trace("YouTubeMusic._call", f"{name} attempt {attempt} of {_MAX_ATTEMPTS} "
                       f"failed ({type(exc).__name__}); "
                       + ("retrying" if _is_transient(exc) and attempt < _MAX_ATTEMPTS
                          else "giving up"))
                if not _is_transient(exc) or attempt == _MAX_ATTEMPTS:
                    break
                delay = _BACKOFF_BASE * (2 ** (attempt - 1)) + random.uniform(*_BACKOFF_JITTER)
                time.sleep(delay)
            else:
                return result
            finally:
                # The request was (or may have been) sent, even if it failed or Ctrl-C stopped it, so it stays counted.
                _settle_budget(self._yt_tracker, reserved, endpoint_key, name)
        if last_exc is None:              # a real check: `python -O` would drop an assert
            raise YTMusicWrapperError(f"{name} failed without an error to report (a bug).")
        if _is_transient(last_exc):
            raise YTMusicWrapperError(
                f"{name} failed after {_MAX_ATTEMPTS} attempts: "
                f"{_clamp_text(str(last_exc), 200)} (network issue or rate limit)"
            ) from last_exc
        raise YTMusicWrapperError(
            f"{name} failed: {_clamp_text(str(last_exc), 200)}"
        ) from last_exc

    @staticmethod
    def _names(items: Any) -> list[str]:
        """Pull the "name" out of a list of ytmusicapi artist dictionaries.

        Anything that is not a list (a damaged answer: True, a number, a
        dict) gives no names rather than a crash; a name must be text.
        Called by: YouTubeMusic._to_result().
        """
        if not isinstance(items, list):
            return []
        return [_clamp_text(i["name"]) for i in items
                if isinstance(i, dict) and isinstance(i.get("name"), str) and i["name"]]

    def _to_result(self, item: dict[str, Any]) -> Optional[SearchResult]:
        """Turn one raw ytmusicapi search row into a SearchResult, or None.

        Called by: YouTubeMusic.partial_matches(), YouTubeMusic.search(), services._track_rows(),
        services.open_link().
        """
        if not isinstance(item, dict):
            return None
        rtype = item.get("resultType") or item.get("category") or "unknown"
        title = item.get("title") or item.get("artist") or ""
        if item.get("videoId"):
            rid = str(item["videoId"])
            if not _RAW_ID_RE.match(rid):
                return None
            url = song_url(rid)
        elif rtype == "artist" and item.get("browseId"):
            rid = str(item["browseId"])
            if not _RAW_ID_RE.match(rid):
                return None
            url = artist_url(rid)
        elif rtype == "album" and item.get("browseId"):
            rid = str(item["browseId"])
            if not _RAW_ID_RE.match(rid):
                return None
            url = album_url(rid)
        elif rtype == "podcast" and (item.get("browseId") or item.get("playlistId")):
            rid = podcast_id(str(item.get("browseId") or item.get("playlistId")))
            if not _RAW_ID_RE.match(rid):
                return None
            url = podcast_url(rid)
        elif item.get("playlistId") or rtype == "playlist":
            rid = str(item.get("playlistId") or item.get("browseId") or "")
            if not rid or not _RAW_ID_RE.match(re.sub(r'^VL', '', rid)):
                return None
            url = playlist_url(rid)
        else:
            return None
        artists = self._names(item.get("artists"))
        if not artists and item.get("artist"):
            artists = [_clamp_text(item["artist"])]
        if not artists and item.get("author"):
            artists = [_clamp_text(item["author"])]
        album = item.get("album")
        album_name = (
            _clamp_text(album.get("name") or "")
            if isinstance(album, dict)
            else _clamp_text(album or "")
        )
        if rtype == "episode":                 # the show is the episode's "album", and its artist when none is named
            show = item.get("podcast")
            show_name = _clamp_text(show.get("name") or "") if isinstance(show, dict) else ""
            album_name = album_name or show_name
            artists = artists or ([show_name] if show_name else [])
        return SearchResult(
            type=_clamp_text(str(rtype), 32),
            id=rid,
            title=_clamp_text(str(title)),
            artists=artists,
            album=album_name or None,
            duration=_clamp_text(str(item.get("duration") or ""), 32) or None,
            year=_clamp_text(str(item.get("year") or ""), 8) or None,
            url=url,
            raw=dict(item),
        )

    def search(self, query: str, kind: Optional[str] = None,
               limit: int = 20, *, persist: bool = True) -> list[SearchResult]:
        """Search YouTube Music. Returns up to `limit` SearchResult objects.

            kind      one of SEARCH_KINDS, or None for everything
            persist   True saves the results for --use-last / --from-cache

        Called by: services.search(), cli._cmd_search(), YouTubeMusic.search_or_reuse(),
        YouTubeMusic.partial_matches(), YouTubeMusic.find_album_track().
        """
        query = _sanitize_query(_clamp_text(query, _MAX_QUERY).strip())
        if not query:
            raise YTMusicWrapperError("Search query is empty after sanitization.")
        kind = normalize_kind(kind)
        if kind == "uploads" and not self._authed:
            raise YTMusicWrapperError("Searching 'uploads' needs a login. Provide --auth FILE.")
        if not isinstance(limit, int) or limit < 1:
            raise YTMusicWrapperError("Limit must be a positive integer.")
        limit = min(limit, _MAX_LIMIT)
        if kind == "uploads":
            raw = self._call(self._yt.search, "search.list", query,
                             scope="uploads", limit=limit)
        else:
            raw = self._call(self._yt.search, "search.list", query,
                             filter=kind, limit=limit)
        rows = _expect(raw or [], list, "search results")
        results = [r for r in (self._to_result(i) for i in rows) if r is not None][:limit]
        if persist:
            self._last_search.save(query, kind, results)
        return results

    def last_search(self) -> Optional[LastSearch]:
        """The saved results of the last search, or None when there are none or they are too old.

        Called by: services.last_search() (the window's "Last search").
        """
        return self._last_search.load()

    def search_or_reuse(self, query: str, kind: Optional[str], limit: int, *,
                        use_last: bool = False, refresh: bool = False,
                        persist: bool = True,
                        from_cache: bool = False) -> list[SearchResult]:
        """Search, or reuse the saved search when the options ask for it.

            from_cache   use the saved list; error if its query differs
            use_last     use the saved list whatever its query was
            refresh      never reuse; always search again
        Without any of these, the saved list is reused only when the query and
        kind are the same. A stale or missing cache falls back to a live search.

        Called by: cli._cmd_play(), commands_download._collect_download(), commands_queue._resolve_queue_target(),
        commands_player._podcast_target().
        """
        if use_last and refresh:
            raise YTMusicWrapperError("--use-last and --refresh are mutually exclusive.")
        if from_cache and refresh:
            raise YTMusicWrapperError("--from-cache and --refresh are mutually exclusive.")
        kind_norm = normalize_kind(kind)
        limit = min(max(1, limit), _MAX_LIMIT)
        sanitized = _sanitize_query(_clamp_text(query, _MAX_QUERY).strip())

        if from_cache:
            cached = self._last_search.load()
            if cached is None or not cached.results:
                if not sanitized:
                    raise YTMusicWrapperError(
                        "the cached search has expired and no query was given; "
                        "run `search ...` first, or pass a target to this command."
                    )
                get_ui().say("Note: no fresh cached search; running a live search "
                    "(the last cached search is older than 14 days or absent).", error=True)
                return self.search(sanitized, kind_norm, limit, persist=persist)
            if sanitized and _strip_control(cached.query).strip().lower() != sanitized.strip().lower():
                raise YTMusicWrapperError(
                    f"--from-cache query {sanitized!r} does not match cached "
                    f"search {cached.query!r}. Run `search {sanitized}` first."
                )
            _trace("YouTubeMusic.search_or_reuse", "using the saved search (--from-cache)")
            return cached.results[:limit]

        if not refresh:
            cached = self._last_search.load()
            if cached is not None:
                if use_last and cached.results:
                    _trace("YouTubeMusic.search_or_reuse", "using the saved search (--use-last)")
                    return cached.results[:limit]
                if sanitized and cached.matches(sanitized, kind_norm):
                    _trace("YouTubeMusic.search_or_reuse", "same query as the saved search: reusing it")
                    return cached.results[:limit]
        if use_last and not sanitized:
            raise YTMusicWrapperError(
                "--use-last needs a prior `search`; none is stored or it is older "
                "than 14 days."
            )
        _trace("YouTubeMusic.search_or_reuse", "searching YouTube Music now")
        return self.search(sanitized or query, kind_norm, limit, persist=persist)

    def suggestions(self, query: str) -> list[str]:
        """Autocomplete suggestions for a partly typed query.

        Called by: _run_youtube_command(), BrowsePanel.__init__(), services.suggest().
        """
        q = _sanitize_query(_clamp_text(query, _MAX_QUERY).strip())
        if not q:
            raise YTMusicWrapperError("Suggestion text cannot be empty.")
        raw = _expect(self._call(self._yt.get_search_suggestions, "search.list", q) or [], list, "suggestions")
        return [_clamp_text(s, 200) for s in raw if isinstance(s, str)]

    def partial_matches(self, query: str, kind: Optional[str] = None,
                        limit: int = 5) -> list[SearchResult]:
        """The closest results for a query that found nothing ("did you mean").

        Called by: _print_partial_matches(), services.did_you_mean().
        """
        q = _sanitize_query(_clamp_text(query, _MAX_QUERY).strip())
        if not q:
            return []
        limit = min(max(1, limit), 50)
        raw = self._call(self._yt.search, "search.list", q, filter=None,
                         limit=max(limit * 3, 10))
        results = [r for r in (self._to_result(i) for i in _expect(raw or [], list, "search results"))
                   if r is not None]
        if not results:
            return []
        q_norm = q.lower()
        results.sort(
            key=lambda r: difflib.SequenceMatcher(
                None, q_norm, f"{r.title} {' '.join(r.artists)}".lower()
            ).ratio(),
            reverse=True,
        )
        return results[:limit]

    def get_song(self, video_id_or_url: str) -> dict[str, Any]:
        """Fetch a song's details; adds "url" and, if downloaded, "local_path".

        Called by: YouTubeMusic.resolve_song_entry(), cli._run_youtube_command(),
        commands_download._collect_download(), services.lookup(), services.open_link().
        """
        vid = extract_video_id(video_id_or_url)
        data = self._call(self._yt.get_song, "videos.list", vid)
        if not data:
            raise YTMusicWrapperError(f"get_song returned no data for {vid!r}")
        data = _expect(data, dict, "a song page")
        data["url"] = song_url(vid)
        local = self._library.lookup(vid)
        if local is not None:
            data["local_path"] = str(local)
        return data

    def get_album(self, browse_id_or_url: str) -> dict[str, Any]:
        """Fetch an album and its track rows.

        An OLAK5uy... playlist-style ID is first converted to a browse ID.

        Called by: YouTubeMusic.fill_from_other_versions(), YouTubeMusic.resolve_album_report(),
        _run_youtube_command(), commands_notes._resolve_key(), services.lookup(), services.open_link().
        """
        bid = extract_id(browse_id_or_url)
        converter = getattr(self._yt, "get_album_browse_id", None)
        if bid.startswith("OLAK5uy") and converter:
            converted = self._call(converter, "browse.list", bid)
            if converted and _RAW_ID_RE.match(str(converted)):
                bid = str(converted)
        data = self._call(self._yt.get_album, "browse.list", bid)
        if not data:
            raise YTMusicWrapperError(f"get_album returned no data for {bid!r}")
        data = _expect(data, dict, "an album page")
        data["url"] = album_url(bid)
        for t in _rows(data.get("tracks")):
            if _is_valid_id(t.get("videoId")):
                t["url"] = song_url(str(t["videoId"]))
                local = self._library.lookup(str(t["videoId"]))
                if local is not None:
                    t["local_path"] = str(local)
        return data

    def get_artist(self, channel_id_or_url: str) -> dict[str, Any]:
        """Fetch an artist page.

        Called by: _run_youtube_command(), services._artist_listing(), services.lookup().
        """
        cid = extract_id(channel_id_or_url)
        data = self._call(self._yt.get_artist, "channels.list", cid)
        if not data:
            raise YTMusicWrapperError(f"get_artist returned no data for {cid!r}")
        data = _expect(data, dict, "an artist page")
        data["url"] = artist_url(cid)
        return data

    def get_podcast(self, podcast_id_or_url: str, limit: int = 100) -> dict[str, Any]:
        """Fetch a podcast and up to `limit` of its episodes (newest first, as YouTube Music lists them).

        Adds "url" for the podcast and for each episode (and "local_path" for one already downloaded).
        Called by: YouTubeMusic.resolve_podcast(), _run_youtube_command(), services.lookup(),
        services._podcast_listing(), YouTubeMusic.episode_show().
        """
        if not isinstance(limit, int) or limit < 1:
            raise YTMusicWrapperError("Podcast limit must be a positive integer.")
        limit = min(limit, _MAX_LIMIT)
        pid = podcast_id(extract_id(podcast_id_or_url, prefer="list"))
        data = self._call(self._yt.get_podcast, "browse.list", pid, limit=limit)
        if not data:
            raise YTMusicWrapperError(f"get_podcast returned no data for {pid!r}")
        data = _expect(data, dict, "a podcast page")
        # ytmusicapi treats `limit` as a minimum and returns the whole first page, so cut it here.
        data["episodes"] = _rows(data.get("episodes"))[:limit]
        data["url"] = podcast_url(pid)
        for e in _rows(data.get("episodes")):
            if _is_valid_id(e.get("videoId")):
                e["url"] = song_url(str(e["videoId"]))
                local = self._library.lookup(str(e["videoId"]))
                if local is not None:
                    e["local_path"] = str(local)
        return data

    def episode_show(self, video_id: str) -> Optional[str]:
        """The title of the podcast (show) an episode belongs to, or None when YouTube Music does not say.

        A song page names the channel as "author", not the show, so the episode's own page is read for its
        podcast, and that podcast's page for its title: the same "album" resolve_podcast() gives it, so a
        single episode is saved in the same Podcasts/<show>/ folder as the whole show. Never raises.
        Called by: commands_download._mark_episode(), services.open_link().
        """
        getter = getattr(self._yt, "get_episode", None)
        if getter is None or not _is_valid_id(video_id):
            return None
        try:
            page = self._call(getter, "browse.list", video_id)
            page = page if isinstance(page, dict) else {}
            author = page.get("author")
            pid = page.get("playlistId") or (author.get("id") if isinstance(author, dict) else None)
            if not isinstance(pid, str) or not pid.startswith(_PODCAST_BROWSE_PREFIX) or not _is_valid_id(pid):
                return None
            show = self._call(self._yt.get_podcast, "browse.list", podcast_id(pid), limit=1)
        except YTMusicWrapperError as exc:
            _trace("YouTubeMusic.episode_show", f"no show: {type(exc).__name__}")   # never the ID
            return None
        title = _clamp_text(str(show.get("title") or "")) if isinstance(show, dict) else ""
        return title or None

    def resolve_podcast(self, podcast_id_or_url: str, limit: int = 100,
                        order: str = "newest") -> list[tuple[str, str, str, str, str]]:
        """The playable episodes of a podcast: (video_id, target, title, artist, album).

        The show is the "album" and the author (or the show, if none is named) the "artist". `order` is
        "newest" (as YouTube Music lists them) or "oldest": for oldest, up to _MAX_LIMIT episodes are fetched
        and turned around first, so a long show starts at its real beginning, then `limit` are kept.
        Called by: commands_download._collect_download(), commands_queue._resolve_queue_target().
        """
        if order not in EPISODE_ORDERS:
            raise YTMusicWrapperError(f"Choose the order from: {', '.join(EPISODE_ORDERS)}.")
        data = self.get_podcast(podcast_id_or_url, limit=_MAX_LIMIT if order == "oldest" else limit)
        show = _clamp_text(str(data.get("title") or ""))
        author = data.get("author")
        author_name = _clamp_text(str(author.get("name") or "")) if isinstance(author, dict) else ""
        out: list[tuple[str, str, str, str, str]] = []
        for e in _rows(data.get("episodes")):
            vid = e.get("videoId")
            if not isinstance(vid, str) or not _RAW_ID_RE.match(vid):
                continue
            local = self._library.lookup(vid)
            out.append((vid, str(local) if local else song_url(vid), _clamp_text(str(e.get("title") or "")),
                        author_name or show, show))
        if order == "oldest":
            out.reverse()
        return out[:limit]

    def get_playlist(self, playlist_id_or_url: str, limit: int = 100) -> dict[str, Any]:
        """Fetch a playlist and up to `limit` of its tracks.

        Called by: YouTubeMusic._fetch_album_playlist(), YouTubeMusic.resolve_playlist(), _run_youtube_command(),
        services.lookup(), services.open_link().
        """
        if not isinstance(limit, int) or limit < 1:
            raise YTMusicWrapperError("Playlist limit must be a positive integer.")
        limit = min(limit, _MAX_LIMIT)
        pid = extract_id(playlist_id_or_url, prefer="list")
        data = self._call(self._yt.get_playlist, "playlists.list", pid, limit=limit)
        if not data:
            raise YTMusicWrapperError(f"get_playlist returned no data for {pid!r}")
        data = _expect(data, dict, "a playlist page")
        data["url"] = playlist_url(pid)
        for t in _rows(data.get("tracks")):
            if _is_valid_id(t.get("videoId")):
                t["url"] = song_url(str(t["videoId"]))
                local = self._library.lookup(str(t["videoId"]))
                if local is not None:
                    t["local_path"] = str(local)
        return data

    def get_related_tracks(self, video_id_or_url: str, limit: int = 25) -> list[dict]:
        """Fetch the "up next" tracks for a song.

        Called by: _run_youtube_command(), services.lookup(), services.lookup_listing().
        """
        if not isinstance(limit, int) or limit < 1:
            raise YTMusicWrapperError("Related tracks limit must be a positive integer.")
        limit = min(limit, 200)
        vid = extract_video_id(video_id_or_url)
        data = self._call(self._yt.get_watch_playlist, "playlistItems.list",
                          videoId=vid, limit=limit)
        tracks = _rows(_expect(data or {}, dict, "the 'up next' list").get("tracks"))
        for t in tracks:
            if _is_valid_id(t.get("videoId")):
                t["url"] = song_url(str(t["videoId"]))
                local = self._library.lookup(str(t["videoId"]))
                if local is not None:
                    t["local_path"] = str(local)
        return tracks

    def get_lyrics(self, video_id_or_url: str) -> Optional[str]:
        """Fetch a song's lyrics as text, or None if there are none.

        Called by: _run_youtube_command(), services.lookup().
        """
        vid = extract_video_id(video_id_or_url)
        watch = self._call(self._yt.get_watch_playlist, "videos.list", videoId=vid)
        browse_id = _expect(watch or {}, dict, "the song's 'up next' page").get("lyrics")
        if isinstance(browse_id, dict):
            browse_id = browse_id.get("browseId")
        if not browse_id or not _RAW_ID_RE.match(str(browse_id)):
            return None
        lyrics = self._call(self._yt.get_lyrics, "browse.list", browse_id)
        if not isinstance(lyrics, dict):
            return None
        text = lyrics.get("lyrics")
        if not isinstance(text, str):
            return None
        return "\n".join(_clamp_text(line, 2000)
                         for line in text[:100000].split("\n")).strip("\n") or None

    def get_charts(self, country: str = "US") -> dict[str, Any]:
        """Fetch the charts for a two-letter country code (ZZ = worldwide).

        Called by: _run_youtube_command(), services.charts(), services.charts_listing().
        """
        code = _strip_control(country or "").strip().upper()
        if code in {"GLOBAL", "WORLD", "WORLDWIDE"}:
            code = "ZZ"
        if not (len(code) == 2 and code.isalpha()):
            raise YTMusicWrapperError(
                f"Invalid country '{country}'. Use a two-letter code (ZZ = worldwide)."
            )
        return self._call(self._yt.get_charts, "browse.list", country=code)

    def resolve_song_entry(self, video_id_or_url: str) -> QueueEntry:
        """Build the QueueEntry for one song (local file if downloaded).

        Called by: _resolve_queue_target().
        """
        vid = extract_video_id(video_id_or_url)
        local = self._library.lookup(vid)
        if local is not None:
            entry = self._library.entry(vid) or {}
            return QueueEntry(
                video_id=vid,
                title=_clamp_text(entry.get("title") or "") or local.stem,
                artist=_clamp_text(entry.get("artist") or ""),
                album=_clamp_text(entry.get("album") or ""),
                target=str(local),
                source="local",
            )
        data = self.get_song(vid)
        vd = data.get("videoDetails") if isinstance(data, dict) else None
        vd = vd if isinstance(vd, dict) else {}
        return QueueEntry(
            video_id=vid,
            title=_clamp_text(vd.get("title") or "") or vid,
            artist=_clamp_text(vd.get("author") or ""),
            album="",
            target=song_url(vid),
            source="remote",
        )

    def resolve_album_report(self, browse_id_or_url: str) -> AlbumResolution:
        """Work out an album's track list. Returns an AlbumResolution.

        Step 1: take each album row's video ID when YouTube Music gives one
                (_album_report_from_page).
        Step 2: if any are missing, or fewer than the album's track count,
                read the album's own playlist once (_read_album_playlist).
        Step 3: strict matching - fill a missing row only when exactly one
                playlist row can be it (_match_playlist_row), and never use
                one video for two rows (_fill_strictly).
        Looser filling is the user's choice and happens in commands_album._fill_from_versions().
        Called by: commands_album._album_report().
        """
        data = self.get_album(browse_id_or_url)
        report, row_count = _album_report_from_page(data)
        used_ids = {vid for vid in report.slots if vid is not None}
        short = report.track_count is not None and len(used_ids) < report.track_count
        if None in report.slots or short:
            self._read_album_playlist(report, data.get("audioPlaylistId"), row_count)
        _fill_strictly(report, used_ids)
        _trace("YouTubeMusic.resolve_album_report",
               f"{sum(v is not None for v in report.slots)} of {len(report.slots)} album rows "
               f"have a video ID ({report.backfilled} filled from the album playlist)")
        self._rebuild_album_rows(report)
        return report

    def _read_album_playlist(self, report: AlbumResolution, audio_pl_id: Any, row_count: int) -> None:
        """Step 2 of resolve_album_report: read the album's own playlist into report.playlist_rows.

        audio_pl_id is the album page's audioPlaylistId (anything, as
        YouTube sent it): without a usable one there is nothing to read,
        which report.playlist_note says. At most max(track count, rows, 1)
        tracks are asked for; the rows kept are those with a valid video ID.
        report.playlist_note says how it was read, or why it could not be.
        Called by: resolve_album_report().
        """
        if not (isinstance(audio_pl_id, str)
                and _RAW_ID_RE.match(re.sub(r"^VL", "", audio_pl_id))):
            report.playlist_note = ("the album has no audioPlaylistId, so there is "
                                    "no album playlist to fill from")
            return
        track_count = report.track_count
        limit = min(max(track_count or 0, row_count, 1), _MAX_LIMIT)
        all_rows, how, problems = self._fetch_album_playlist(audio_pl_id, limit)
        if track_count and how != "get_playlist" and len(all_rows) > track_count:
            all_rows = all_rows[:track_count]
        report.playlist_rows = [row for row in all_rows
                                if _is_valid_id(row.get("videoId"))]
        tried = f" (after: {'; '.join(problems)})" if problems else ""
        if how:
            report.playlist_note = (
                f"{audio_pl_id} read with {how}: {len(all_rows)} track(s), "
                f"{len(report.playlist_rows)} with a video ID{tried}")
        else:
            report.playlist_note = (f"{audio_pl_id} could not be read: "
                                    f"{'; '.join(problems)}")

    def _fetch_album_playlist(self, playlist_id: str,
                              limit: int) -> tuple[list[dict[str, Any]], str, list[str]]:
        """Read an album's playlist, trying three ways. -> (rows, how, problems)

        get_playlist, then get_watch_playlist, then yt-dlp's listing. The
        first one that returns any rows wins. `how` names it; `problems` lists
        what failed before it.

        Called by: YouTubeMusic._read_album_playlist().
        """
        problems: list[str] = []
        try:
            data = self.get_playlist(playlist_id, limit=limit)
            rows = _rows(data.get("tracks"))
            if rows:
                return rows, "get_playlist", problems
            problems.append("get_playlist: no tracks")
        except YTMusicWrapperError as exc:
            problems.append(f"get_playlist failed: {_clamp_text(str(exc), 90)}")
        try:
            data = self._call(self._yt.get_watch_playlist, "playlistItems.list",
                              playlistId=playlist_id, limit=max(limit, 25))
            rows = _rows(_expect(data or {}, dict, "an album's 'up next' list").get("tracks"))
            if rows:
                return rows, "get_watch_playlist", problems
            problems.append("get_watch_playlist: no tracks")
        except YTMusicWrapperError as exc:
            problems.append(f"get_watch_playlist failed: {_clamp_text(str(exc), 90)}")
        rows, why = _ytdlp_flat_playlist(playlist_id)
        if rows:
            return rows, "yt-dlp", problems
        problems.append(f"yt-dlp: {why}")
        return [], "", problems

    def fill_from_other_versions(self, report: AlbumResolution) -> int:
        """Fill missing tracks from other releases of the album, matched by title.

        This is --album-fill versions. Returns how many slots were filled.

        Called by: commands_album._fill_from_versions().
        """
        used = {vid for vid in report.slots if vid is not None}
        filled = 0
        for browse_id, version_title, label in report.other_versions[:3]:
            missing = report.missing_slots()
            if not missing:
                break
            name = version_title or browse_id
            if label:
                name += f" ({label})"
            try:
                data = self.get_album(browse_id)
            except YTMusicWrapperError as exc:
                get_ui().say(f"    {name}: could not be read ({_clamp_text(str(exc), 90)})", error=True)
                continue
            by_title: dict[str, list[str]] = {}
            for row in _rows(data.get("tracks")):
                if _is_valid_id(row.get("videoId")):
                    by_title.setdefault(_normalize_title_for_match(row.get("title")),
                                        []).append(str(row["videoId"]))
            got = 0
            for i in missing:
                ids = [v for v in by_title.get(_normalize_title_for_match(report.slot_titles[i]), [])
                       if v not in used]
                if len(ids) == 1:
                    report.slots[i] = ids[0]
                    used.add(ids[0])
                    got += 1
            get_ui().say(f"    {name}: filled {got}", error=True)
            filled += got
        return filled

    def _rebuild_album_rows(self, report: AlbumResolution) -> None:
        """Recompute report.rows / track_numbers from report.slots.

        Track numbers: a filled position gets the album's own trackNumber
        for that row when get_album reported one, otherwise its position
        in the album (i + 1). A track found by --album-fill (search, loose,
        versions, playlist) therefore takes the number of the place it
        fills, never the number it had on the playlist it came from. Each
        position is used once, so no two tracks share a number.

        Called by: YouTubeMusic.resolve_album_report(), commands_album._fill_from_library(),
        commands_album._complete_album().
        """
        rows: list[tuple[str, str, str, str, str]] = []
        numbers: dict[str, int] = {}
        seen: set[str] = set()
        for i, vid in enumerate(report.slots):
            if vid is None or vid in seen:
                continue
            seen.add(vid)
            local = self._library.lookup(vid)
            target = str(local) if local else song_url(vid)
            rows.append((vid, target, report.slot_titles[i],
                         report.slot_artists[i] or report.album_artist, report.title))
            own_number = report.slot_numbers[i]
            numbers[vid] = own_number if own_number is not None else (i + 1)
        report.rows, report.track_numbers = rows, numbers

    def find_album_track(self, title: str, artist: str, album_name: str,
                         exclude: set[str]) -> tuple[Optional[SearchResult], str]:
        """Search for one missing album track. Returns (result or None, reason).

        This is the per-track step of --album-fill search. A result is
        accepted when the artist matches and the title is the same or nearly
        the same; a result from the same album is preferred. YTMUSIC_DEBUG=1
        prints why each candidate was accepted or rejected.

        Called by: commands_album._fill_by_search().
        """
        debug = bool(os.environ.get("YTMUSIC_DEBUG"))
        want_title = _normalize_title_for_match(title)
        if not want_title:
            _debug_line(debug, f"find_album_track({title!r}): empty title; not searched")
            return None, "the album row has no title to search for"
        query = f"{artist} {title}".strip()
        _debug_line(debug, f"find_album_track({title!r}): query={query!r} "
                           f"artist={artist!r} album={album_name!r}")
        try:
            results = self.search(query, "songs", limit=5, persist=False)
        except YTMusicWrapperError as exc:
            _debug_line(debug, f"  search raised: {_clamp_text(str(exc), 200)}")
            return None, f"search failed: {_clamp_text(str(exc), 160)}"
        if not results:
            _debug_line(debug, "  search returned 0 results")
            return None, f"no results for {query!r}"
        want_artist = _normalize_title_for_match(artist)
        want_album = _normalize_title_for_match(album_name)
        best: Optional[tuple[int, float, SearchResult, str]] = None
        for pos, result in enumerate(results, 1):
            facts = _album_candidate_facts(result, want_title, want_artist, exclude)
            if debug:
                _print_album_candidate(pos, result, want_title, facts)
            if facts.excluded or facts.taken:
                continue
            if want_artist and not facts.artist_ok:
                continue
            match = _album_title_match(facts.title, want_title)
            if match is None:
                continue
            ratio, how = match
            same_album = int(bool(want_album)
                             and _normalize_title_for_match(result.album or "") == want_album)
            if same_album:
                how += ", same album"
            if best is None or (same_album, ratio) > (best[0], best[1]):
                best = (same_album, ratio, result, how)
        if best is not None:
            _debug_line(debug, f"  selected id={best[2].id} ({best[3]})")
            return best[2], best[3]
        top = results[0]
        _debug_line(debug, "  no candidate passed both checks; closest: "
                           f"title={top.title!r} artist={top.artists!r}")
        return None, (f"{len(results)} result(s), none by this artist with this title; "
                      f"closest: '{top.title}' by {', '.join(top.artists) or 'unknown'}")

    def resolve_playlist(self, playlist_id_or_url: str, limit: int = 100) -> list[tuple[str, str, str, str, str]]:
        """The playable rows of a playlist: (video_id, target, title, artist, album).

        Called by: commands_download._collect_download(), commands_queue._resolve_queue_target().
        """
        data = self.get_playlist(playlist_id_or_url, limit=limit)
        out: list[tuple[str, str, str, str, str]] = []
        for t in _rows(data.get("tracks")):
            vid = t.get("videoId")
            if not isinstance(vid, str) or not _RAW_ID_RE.match(vid):
                continue
            artists = t.get("artists") or []
            artist = (
                _clamp_text(artists[0].get("name") or "")
                if artists and isinstance(artists[0], dict)
                else ""
            )
            album_field = t.get("album")
            album = ""
            if isinstance(album_field, dict):
                album = _clamp_text(album_field.get("name") or "")
            elif isinstance(album_field, str):
                album = _clamp_text(album_field)
            title = _clamp_text(t.get("title") or "")
            local = self._library.lookup(vid)
            target = str(local) if local else song_url(vid)
            out.append((vid, target, title, artist, album))
        return out
