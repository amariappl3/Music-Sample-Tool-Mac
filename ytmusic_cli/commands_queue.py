"""ytmusic_cli/commands_queue.py: the `queue` command (section 14).

Adding, listing, removing, syncing and playing the stored queue, and
filling in an album's tracks (the album-fill menu and its helpers).
"""


import argparse
import contextlib
import difflib
import json
import os
import random
import signal
import socket
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

from .constants import (
    _ALBUM_BROWSE_PREFIX, _ALBUM_FILL_MODES, _DEFAULT_LIBRARY, _LOOSE_TITLE_RATIO, _MAX_INPUT,
    PROG, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _trace, extract_id, song_url,
)
from .models import AlbumResolution, QueueEntry
from .storage import (
    _clear_last_socket, _first_artist_name, _match_playlist_row, _normalize_title_for_match,
    library_root_from_arg, LibraryIndex, PersistentQueue,
)
from .mpv_cleanup import _remove_socket_dir
from .downloader_state import _notice_set
from .cookie_files import _saved_auth_file
from .ui import _PROMPT_LOCK
from .ytmusic_api import YouTubeMusic
from .playback import (
    _block_until_idle, _playback_failed_hint, _probe_stream_error, _wait_for_process_exit,
    MpvSession,
)
from .commands_player import (
    _login_after_sign_in_error, _mpv_login_env, _print_json, _print_partial_matches,
    _stream_login, player_status,
)
from .ui import get_ui


# ============================================================================
# 14. COMMAND HANDLERS
# ============================================================================







def _playing_queue_index(entries: list[QueueEntry], root: Path) -> Optional[int]:
    """Which queue entry (0-based) is mpv playing now? None if unknown.

    Called by: queue_state(), _watch_queue().
    """
    session = MpvSession.reconnect()
    if session is None:
        return None
    try:
        path = session.current_path()
        pos = session.current_position()
    except YTMusicWrapperError:
        return None
    finally:
        session.close()
    if not path:
        return None
    try:
        vid: Optional[str] = extract_id(path)
    except YTMusicWrapperError:
        vid = LibraryIndex.shared(root).lookup_by_path(Path(path))   # asked every refresh: kept in memory
    if vid is None:
        return None
    if 0 <= pos < len(entries) and entries[pos].video_id == vid:
        return pos
    for i, e in enumerate(entries):
        if e.video_id == vid:
            return i
    return None


def _print_queue_list(entries: list[QueueEntry], playing_idx: Optional[int]) -> None:
    """Print the queue, marking the playing track with ">".

    Called by: _queue_cmd_list(), _watch_queue().
    """
    if not entries:
        print("Queue is empty.")
        return
    for i, e in enumerate(entries, 1):
        mark = ">" if playing_idx == i - 1 else " "
        print(f"{mark}{i:>3}. {e.label()}  [{e.source or 'remote'}]")
    print(f"{len(entries)} track(s)"
          + ("; '>' marks the track playing now." if playing_idx is not None else "."))


def _watch_queue(args: argparse.Namespace) -> int:
    """`queue list --watch`: reprint the queue whenever mpv's playlist changes.

    mpv is asked to report changes to playlist-pos and playlist-count, so
    nothing is polled.

    Called by: _queue_cmd_list().
    """
    outdir = getattr(args, "outdir", _DEFAULT_LIBRARY)
    root = library_root_from_arg(outdir)
    queue = PersistentQueue(root)
    use_json = bool(getattr(args, "json", False))

    def _render() -> None:
        """Print the queue once, as text or JSON."""
        entries = queue.entries()
        playing_idx = _playing_queue_index(entries, root)
        if use_json:
            _print_json({
                "playing": None if playing_idx is None else playing_idx + 1,
                "entries": [asdict(e) for e in entries],
            })
        else:
            _print_queue_list(entries, playing_idx)

    _render()
    session = MpvSession.reconnect()
    if session is None:
        if not use_json:
            print("(No mpv session is running; --watch is inactive.)",
                  file=sys.stderr)
        return 0
    try:
        session._send(["observe_property", 1, "playlist-pos"])
        session._send(["observe_property", 2, "playlist-count"])
        if not use_json:
            print("(watching queue; Ctrl-C to stop)", file=sys.stderr)
        while True:
            try:
                if session._sock is None:
                    return 0
                session._sock.settimeout(1.0)
                try:
                    chunk = session._sock.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    return 0
                session._rbuf.extend(chunk)
                while b"\n" in session._rbuf:
                    line, _, rest = bytes(session._rbuf).partition(b"\n")
                    session._rbuf = bytearray(rest)
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8"))
                    except ValueError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("event") != "property-change":
                        continue
                    name = msg.get("name")
                    if name not in ("playlist-pos", "playlist-count"):
                        continue
                    _render()
            except KeyboardInterrupt:
                if not use_json:
                    print("\nStopped watching.", file=sys.stderr)
                return 0
            except OSError:
                return 0
    finally:
        session.close()


def _say_library_fill(report: AlbumResolution, filled: int) -> None:
    """Say how many album tracks came from your library (_fill_from_library), if any.

    Called by: _album_report().
    """
    if filled:
        get_ui().say(f"  album '{report.title}': {filled} track(s) YouTube Music gave no "
                     "video ID for are in your library; using your downloaded file(s).")


def _report_album_shortfall(report: AlbumResolution) -> None:
    """Print the "resolved N of M tracks" line when tracks are missing.

    Called by: _album_report().
    """
    message = report.shortfall_message()
    if message:
        get_ui().say(message, error=True)


def _album_login() -> tuple[str, str, Optional[str]]:
    """Which sign-in a signed-in album lookup would use: (kind, words for it, value).

        ("login", "your saved login 'yt' (keyring, ...)", "keyring:yt")  your saved
              login from `cookies login`, `cookies use` or the window (for
              downloads, else for playback); a browser name does not count
        ("auth", "your auth file (/path)", "/path")    `cookies auth FILE`
        ("", "", None)                                 neither is saved
    Your saved login comes first (14.1.0): the same sign-in as streaming and
    downloading, so no separate browser.json is needed.
    Called by: _album_report(), _complete_album().
    """
    from .cookie_files import _describe_cookie_text, _parse_cookie_source
    from .signin import _saved_login
    for context in ("download", "mpv"):
        saved = _saved_login(context)
        if saved is None:
            continue
        try:
            kind, _value = _parse_cookie_source(saved)
        except YTMusicWrapperError:
            continue
        if kind in ("keyring", "profile", "file"):
            return "login", f"your {_describe_cookie_text(saved)}", saved
    auth = _saved_auth_file()
    if auth:
        return "auth", f"your auth file ({auth})", auth
    return "", "", None


def _artist_matches(wanted: list[str], have: str) -> bool:
    """True if the downloaded track's artist is one of the album's artists.

    `wanted` are the names YouTube Music gave (the track's, the album's).
    Names are compared like titles, as whole words: "J. Cole" also matches
    a download credited "J. Cole, Kendrick Lamar", but "Cole" never
    matches "Coleman". An empty name matches nothing.
    Called by: _fill_from_library().
    """
    have_norm = f" {_normalize_title_for_match(have)} "
    for name in wanted:
        norm = _normalize_title_for_match(name)
        if norm and f" {norm} " in have_norm:
            return True
    return False


def _fill_from_library(yt: YouTubeMusic, report: AlbumResolution) -> int:
    """Fill missing album tracks with files you already downloaded. -> how many (14.1.2)

    YouTube Music sometimes lists a track but gives no video ID for it
    (Premium-only, or hidden from a signed-out lookup). A file in your
    library is used when the library's record of it has the same album,
    the same title, and one of the album's artists (_artist_matches). This
    needs no network and opens no login, so it runs before any sign-in is
    offered. Each file is checked with LibraryIndex.lookup (inside your
    library, still on disk) and used once; with several copies of one
    title, the newest download wins. Called by: _album_report().
    """
    missing = report.missing_slots()
    if not missing or not report.title:
        return 0
    library = LibraryIndex(Path(yt.library_root))
    candidates = library.album_entries(report.title)
    if not candidates:
        return 0
    used = {vid for vid in report.slots if vid is not None}
    filled = 0
    for i in missing:
        title = report.slot_titles[i] if i < len(report.slot_titles) else ""
        want_title = _normalize_title_for_match(title)
        if not want_title:
            continue
        artist = report.slot_artists[i] if i < len(report.slot_artists) else ""
        wanted = [name for name in (artist, report.album_artist) if name]
        for vid, entry in candidates:
            if (vid in used or _normalize_title_for_match(entry.get("title")) != want_title
                    or not _artist_matches(wanted, entry.get("artist") or "")):
                continue
            if library.lookup(vid) is None:        # outside the library, or the file is gone
                continue
            report.slots[i] = vid
            used.add(vid)
            filled += 1
            break
    if filled:
        yt._rebuild_album_rows(report)
        # Rows YouTube hides that a local file now covers are no longer "hidden".
        report.unavailable_rows = min(report.unavailable_rows, len(report.missing_slots()))
    _trace("_fill_from_library", f"'{report.title}': {filled} of {len(missing)} missing track(s) "
                                 f"from {len(candidates)} library record(s) of this album")
    return filled


def _album_report(yt: YouTubeMusic, target: str) -> tuple[YouTubeMusic, AlbumResolution]:
    """Look an album up signed out; if YouTube Music hides tracks from that, offer a signed-in lookup.

    Anonymous first: the lookup is signed out. Tracks it gives no video ID
    for are then looked for in your library (_fill_from_library, 14.1.2),
    and the "resolved N of M tracks" line is shown for what is still
    missing (_report_album_shortfall). Only when YouTube Music marks rows
    unavailable to that signed-out request, some are still missing, a sign-in is saved
    (_album_login: your saved login, else your auth file) and a person can
    answer, you are asked whether to look the album up again signed in. A
    saved keyring login asks its password then; its cookies become
    ytmusicapi's sign-in in memory only (signin._ytmusic_login_headers).
    The signed-in result is kept only if it resolved more tracks.
    Returns (the client to use from here on, the album report): the
    signed-in client only when its result was kept, so filling the
    remaining gaps by search is signed in too.
    Called by: _resolve_queue_target(), _collect_download() (commands_download).
    """
    report = yt.resolve_album_report(target)
    _say_library_fill(report, _fill_from_library(yt, report))
    _report_album_shortfall(report)
    if not report.unavailable_rows or not report.missing_slots() or getattr(yt, "_authed", False):
        return yt, report
    kind, words, value = _album_login()
    ui = get_ui()
    if value is None or not ui.interactive():
        return yt, report
    with _PROMPT_LOCK:
        choice = ui.choose(
            f"YouTube Music hides {report.unavailable_rows} track(s) of this album from a "
            f"signed-out lookup.\nLook the album up again signed in, with {words}?",
            ["Yes, look it up signed in", "No, keep the signed-out result"],
            on_no_answer="keeping the signed-out result")
    if choice != 0:
        _trace("_album_report", "tracks hidden signed out: you kept the signed-out result")
        return yt, report
    try:
        if kind == "login":
            from .signin import _ytmusic_login_headers
            signed_in = YouTubeMusic(auth_headers=_ytmusic_login_headers(value),
                                     use_tracker=yt._use_tracker, library_root=str(yt.library_root))
        else:
            signed_in = YouTubeMusic(auth=value, use_tracker=yt._use_tracker,
                                     library_root=str(yt.library_root))
        again = signed_in.resolve_album_report(target)
        from_library = _fill_from_library(signed_in, again)   # compared on equal terms
    except YTMusicWrapperError as exc:
        ui.say(f"  The signed-in lookup failed: {exc} Keeping the signed-out result.", error=True)
        return yt, report
    total = again.track_count or len(again.slots)
    if len(again.rows) <= len(report.rows):
        ui.say(f"  Signed in, YouTube Music gave {len(again.rows)} of {total} tracks (signed "
               f"out: {len(report.rows)}); keeping the signed-out result.", error=True)
        _trace("_album_report", "signed-in lookup found no more tracks")
        return yt, report
    ui.say(f"  Signed in: {len(again.rows)} of {total} tracks resolved "
           f"(signed out: {len(report.rows)}).", error=True)
    _say_library_fill(again, from_library)
    _report_album_shortfall(again)
    _trace("_album_report", "signed-in lookup found more tracks: using it")
    return signed_in, again


def _album_loose_plan(report: AlbumResolution) -> dict[int, tuple[str, str, str]]:
    """Plan --album-fill loose: missing position -> (video_id, how, title).

    For each missing track: the same title, else the single most similar
    title (80% or more), else the row at the same position when the
    playlist and the album have the same length. Nothing is changed here.

    Called by: _complete_album().
    """
    rows = report.playlist_rows
    used = {vid for vid in report.slots if vid is not None}
    titles = {str(r["videoId"]): _clamp_text(r.get("title") or "") for r in rows}
    same_length = len(rows) == len(report.slots)
    plan: dict[int, tuple[str, str, str]] = {}
    for i in report.missing_slots():
        wanted = report.slot_titles[i]
        choice: Optional[tuple[str, str]] = None
        match, _how = _match_playlist_row(wanted, report.slot_numbers[i], rows)
        if match is not None and str(match["videoId"]) not in used:
            choice = (str(match["videoId"]), "same title")
        norm = _normalize_title_for_match(wanted)
        if choice is None and norm:
            scored = sorted(
                ((difflib.SequenceMatcher(None, norm, _normalize_title_for_match(r.get("title"))).ratio(),
                  str(r["videoId"])) for r in rows if str(r["videoId"]) not in used),
                reverse=True,
            )
            if (scored and scored[0][0] >= _LOOSE_TITLE_RATIO
                    and (len(scored) == 1 or scored[1][0] < scored[0][0])):
                choice = (scored[0][1], f"similar title, {scored[0][0]:.0%}")
        if choice is None and same_length:
            vid = str(rows[i]["videoId"])
            if vid not in used:
                choice = (vid, "same position")
        if choice is not None:
            used.add(choice[0])
            plan[i] = (choice[0], choice[1], titles.get(choice[0], ""))
    return plan


def _album_fill_mode(requested: Optional[str]) -> str:
    """Pick the fill mode: --album-fill, else YTMUSIC_ALBUM_FILL, else "ask".

    Called by: _complete_album().
    """
    if requested:
        return requested
    env = os.environ.get("YTMUSIC_ALBUM_FILL", "").strip().lower()
    if env in _ALBUM_FILL_MODES:
        return env
    if env:
        get_ui().say(f"Warning: YTMUSIC_ALBUM_FILL={env!r} is not one of "
              f"{', '.join(_ALBUM_FILL_MODES)}; using 'ask'.", error=True)
    return "ask"


def _prompt_album_fill(report: AlbumResolution,
                       plan: dict[int, tuple[str, str, str]]) -> str:
    """Show the "how should the missing tracks be filled?" menu.

    Only choices that can do something are listed. Returns the mode name.

    Called by: _complete_album().
    """
    missing = len(report.missing_slots())
    options: list[tuple[str, str]] = []
    if report.playlist_rows:
        options.append(("playlist",
                        f"Use the album's playlist as the track list: "
                        f"{len(report.playlist_rows)} track(s) (what YouTube Music "
                        f"plays for this album)"))
    if plan:
        options.append(("loose", f"Fill only the gaps from the playlist, loosely: "
                                 f"{len(plan)} of {missing} gap(s), as previewed above"))
    if missing and report.other_versions:
        labels = ", ".join(sorted({lab for _b, _t, lab in report.other_versions if lab})) or "other"
        options.append(("versions", f"Fill the gaps from another release of this album "
                                    f"({len(report.other_versions)} found: {labels})"))
    if missing:
        options.append(("search", f"Search YouTube Music for each missing track "
                                  f"({missing} search(es))"))
    options.append(("none", f"Keep the {len(report.rows)} track(s) that resolved"))
    with _PROMPT_LOCK:
        picked = get_ui().choose("How should the missing album tracks be filled?",
                                 [text for _mode, text in options],
                                 on_no_answer="keeping the tracks that resolved")
    return "none" if picked is None else options[picked][0]


def _complete_album(yt: YouTubeMusic, report: AlbumResolution, requested: Optional[str],
                    *, interactive: bool) -> AlbumResolution:
    """Fill an album's missing tracks in the way the user chose.

        requested     the --album-fill value, or None
        interactive   True when a menu may be shown
    Modes: playlist (use the album playlist as the track list), loose
    (_album_loose_plan), versions (fill_from_other_versions), search
    (find_album_track per gap), none. Ends by rebuilding report.rows.
    When a fill is needed but no menu is possible (no terminal, or --yes),
    it sets the "albumfill" banner (_notice_set) for the next command.
    Called by: _resolve_queue_target() and _cmd_download().
    """
    if not report.needs_fill():
        return report
    if report.playlist_note:
        get_ui().say(f"  album playlist: {report.playlist_note}", error=True)
    if report.unavailable_rows and not getattr(yt, "_authed", False):
        # Rows YouTube marks unavailable to a signed-out request: say so in
        # one line and name the two things that usually help. The album's
        # own playlist (--album-fill playlist) is often served even when
        # the single tracks are not.
        if _album_login()[2] is None:
            get_ui().say(f"  {report.unavailable_rows} album row(s) are marked unavailable to "
                         "this signed-out request. Signing in often makes them available: sign "
                         f"in once with `{PROG} cookies login` (or the window's Logins tab) and "
                         "save the login, and you are offered a signed-in lookup next time; "
                         "or pass --auth FILE. Otherwise `--album-fill playlist` is usually "
                         "the only mode that can fill them.", error=True)
    # Which mode? Without one, and without a terminal, stop with a hint.
    mode = _album_fill_mode(requested)
    plan = _album_loose_plan(report) if report.playlist_rows else {}
    if mode == "ask" and not interactive:
        get_ui().say("  To fill the gaps, rerun with --album-fill playlist, loose, versions or "
              "search (or run it in a terminal to choose from a menu).", error=True)
        # Nobody may be watching this output: leave a banner for the next command.
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("albumfill", True)
        _trace("_complete_album", "no menu possible: the album-fill banner is set for the next command")
        return report
    if mode == "ask":
        if plan:
            get_ui().say("  Loose matches the playlist offers for the missing rows:", error=True)
            for i, (_vid, how, pl_title) in sorted(plan.items()):
                get_ui().say(f"    #{i + 1:<3} {report.slot_titles[i] or '(no title)'}  ->  "
                      f"{pl_title or '(no title)'}   [{how}]", error=True)
        mode = _prompt_album_fill(report, plan)
    before = len(report.rows)
    _trace("_complete_album", f"fill mode: {mode}")
    # From here: one branch per mode. Each one fills report.slots.
    if mode == "playlist":
        if not report.playlist_rows:
            get_ui().say("  --album-fill playlist: the album playlist has no usable tracks; "
                  "keeping what resolved.", error=True)
            return report
        rows = report.playlist_rows
        report.slot_titles = [_clamp_text(r.get("title") or "") for r in rows]
        report.slot_numbers = list(range(1, len(rows) + 1))
        report.slot_artists = [_first_artist_name(r) for r in rows]
        report.slots = [str(r["videoId"]) for r in rows]
    elif mode == "loose":
        if not plan:
            get_ui().say("  --album-fill loose: no playlist row could be matched to the "
                  "missing tracks; keeping what resolved.", error=True)
            return report
        for i, (vid, _how, _title) in plan.items():
            report.slots[i] = vid
    elif mode == "versions":
        if not report.other_versions:
            get_ui().say("  --album-fill versions: YouTube Music lists no other release of this "
                  "album; keeping what resolved.", error=True)
            return report
        yt.fill_from_other_versions(report)
    elif mode == "search":
        used = {vid for vid in report.slots if vid is not None}
        filled_by_search = 0
        for i in report.missing_slots():
            title = report.slot_titles[i]
            found, how = yt.find_album_track(title, report.slot_artists[i] or report.album_artist,
                                             report.title, used)
            if found is None:
                get_ui().say(f"    #{i + 1:<3} {title or '(no title)'}: not found - {how}", error=True)
                # Stop at the first search FAILURE (network, timeout, budget).
                # find_album_track() already retried 3 times, so the next
                # search would very likely fail the same way. "No match" is
                # not a failure; that row is skipped and the loop goes on.
                if how.startswith("search failed"):
                    get_ui().say("    (stopping: the search is failing; the rest were "
                          "not tried)", error=True)
                    break
                continue
            report.slots[i] = found.id
            used.add(found.id)
            filled_by_search += 1
            where = f" from '{found.album}'" if found.album else ""
            get_ui().say(f"    #{i + 1:<3} {title}: {found.id}{where} [{how}]", error=True)
        # Nothing found by searching, but the album's own playlist has rows:
        # point at --album-fill playlist, which usually works in this case.
        if filled_by_search == 0 and report.playlist_rows:
            get_ui().say(f"    (search filled nothing; `--album-fill playlist` can "
                  f"still fill {len(report.playlist_rows)} from the album's own "
                  f"playlist, which YouTube Music serves even when the "
                  f"individual tracks are missing from search)", error=True)
    else:
        return report
    yt._rebuild_album_rows(report)
    total = report.track_count or len(report.slots)
    get_ui().say(f"  album '{report.title}': {len(report.rows)} of {total} tracks after "
          f"--album-fill {mode} (was {before}).", error=True)
    return report


def _resolve_queue_target(yt: YouTubeMusic, target: str, kind: str,
                          index: int, limit: int, *,
                          use_last: bool = False, refresh: bool = False,
                          from_cache: bool = False, album_fill: Optional[str] = None,
                          interactive: bool = False) -> list[QueueEntry]:
    """Turn what the user typed into the QueueEntry list to add.

        kind "song"       an ID/link, or search and take result --index
        kind "album"      resolve_album_report() + _complete_album()
        kind "playlist"   resolve_playlist(), up to --limit tracks
    Called by: queue_add().
    """
    entries: list[QueueEntry] = []
    if kind == "song":
        # An ID or a link: no search needed.
        if _looks_like_id_or_url(target):
            vid = extract_id(target)
            if vid.startswith(_ALBUM_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is an album browse ID, not a song. Use --kind album."
                )
            entries.append(yt.resolve_song_entry(target))
            return entries
        results = yt.search_or_reuse(
            target, "songs", max(index, 10),
            use_last=use_last, refresh=refresh, from_cache=from_cache,
        )
        if not results:
            if not use_last:
                _print_partial_matches(yt, target, "songs")
            raise YTMusicWrapperError("No search results for target.")
        if index > len(results):
            raise YTMusicWrapperError(
                f"Only {len(results)} result(s); --index {index} is out of range."
            )
        chosen = results[index - 1]
        entry = yt.resolve_song_entry(chosen.id)
        if not entry.title or entry.title == chosen.id:
            entry.title = chosen.title
        if not entry.artist:
            entry.artist = ", ".join(chosen.artists)
        if not entry.album:
            entry.album = chosen.album or ""
        entries.append(entry)
        return entries
    if kind == "album":
        yt, report = _album_report(yt, target)
        report = _complete_album(yt, report, album_fill, interactive=interactive)
        for vid, playable, title, artist, album in report.rows:
            source = "local" if not playable.startswith(("http://", "https://")) else "remote"
            entries.append(QueueEntry(video_id=vid, title=title, artist=artist,
                                      album=album, target=playable, source=source))
        if not entries:
            raise YTMusicWrapperError("Album has no playable tracks.")
        return entries
    for vid, playable, title, artist, album in yt.resolve_playlist(target, limit=limit):
        source = "local" if not playable.startswith(("http://", "https://")) else "remote"
        entries.append(QueueEntry(video_id=vid, title=title, artist=artist,
                                  album=album, target=playable, source=source))
    if not entries:
        raise YTMusicWrapperError("Playlist has no playable tracks.")
    return entries


def _refresh_targets(entries: list[QueueEntry], library: LibraryIndex) -> tuple[list[QueueEntry], bool]:
    """Point each queue entry at the local file if it has been downloaded
    since (or back at the link if the file is gone). -> (entries, changed)

    Called by: queue_start(), start_queue_with_login().
    """
    refreshed: list[QueueEntry] = []
    changed = False
    for e in entries:
        local = library.lookup(e.video_id)
        if local is not None:
            new_target, new_source = str(local), "local"
        elif e.target.startswith(("http://", "https://")):
            new_target, new_source = e.target, e.source or "remote"
        else:
            new_target, new_source = song_url(e.video_id), "remote"
        if new_target != e.target or new_source != e.source:
            changed = True
            refreshed.append(QueueEntry(
                video_id=e.video_id, title=e.title, artist=e.artist,
                album=e.album, target=new_target, source=new_source,
            ))
        else:
            refreshed.append(e)
    return refreshed, changed


def _verify_after_start(session: MpvSession, targets: list[str], *,
                        start_index: int = 0,
                        label: str = "") -> tuple[bool, str, str, str]:
    """Check that playback started; collect diagnostics if it did not.

    Returns (playing, mpv_errors, mpv_state, yt_dlp_reason).
    Called by: queue_start().
    """
    playing = session.verify_or_retry_playing(targets, start_index=start_index)
    if playing:
        return True, "", "", ""
    stderr_tail = session.stderr_tail()
    mpv_state = session.debug_state()
    probe_msg = _probe_stream_error(session.current_path() or targets[start_index])
    return False, stderr_tail, mpv_state, probe_msg


# ---- The queue as data (used by `queue` below and by the window) --------
# Each function does one queue operation, keeps the stored queue and the
# kept-alive mpv in step, and returns plain data. Notes about mpv go
# through the user interface (get_ui().say); nothing else is printed.

@dataclass
class QueueAddResult:
    """What queue_add() did: the entries added, the new queue length, how many mpv got too."""
    entries: list[QueueEntry]
    total: int
    appended_live: int


@dataclass
class QueueState:
    """The stored queue, which entry (0-based) mpv is playing now (or None), and whether a shuffle can be undone."""
    entries: list[QueueEntry]
    playing_index: Optional[int]
    shuffle_saved: bool = False


@dataclass
class QueueShuffleResult:
    """What queue_shuffle() did.

        entries      the queue in its new order
        undone       True for an undo (--undo), False for a shuffle
        mpv_action   "none" (no mpv running), "reordered" (mpv's playlist got the
                     same order; the playing track kept playing), "out-of-step"
                     (mpv's playlist was not the queue, so it was left alone) or
                     "error" (mpv did not answer; its playlist was left alone)
        added_since / removed_since   for an undo: tracks added or removed since the shuffle
    """
    entries: list[QueueEntry]
    undone: bool
    mpv_action: str
    added_since: int = 0
    removed_since: int = 0


@dataclass
class QueueRemoveResult:
    """What queue_remove() did: the entry removed, the new length, whether mpv was changed too."""
    removed: QueueEntry
    total: int
    synced: bool


@dataclass
class QueueClearResult:
    """What queue_clear() did.

        removed_count  entries deleted
        kept           the playing entry kept as entry 1, or None
        mpv_action     "none" (no mpv), "stopped", "reset" (nothing was
                       playing), "kept" (the current track plays on) or
                       "error" (mpv did not answer; its playlist was left alone)
    """
    removed_count: int
    kept: Optional[QueueEntry]
    mpv_action: str


@dataclass
class QueueStartResult:
    """What queue_start() did.

    `session` is the mpv session, still open, only when block=True: the
    caller waits for it and then closes it. Otherwise it is None (closed).
    stderr_tail, mpv_state and probe_msg say why mpv did not play.
    login_retry is True when the player was started again with your saved
    login after a sign-in error (start_queue_with_login).
    """
    count: int
    start_index: int
    playing: bool
    stderr_tail: str = ""
    mpv_state: str = ""
    probe_msg: str = ""
    session: Optional[MpvSession] = None
    login_retry: bool = False


def queue_add(yt: YouTubeMusic, root: Path, target: str, kind: str = "song", index: int = 1,
              limit: int = 100, *, use_last: bool = False, refresh: bool = False,
              from_cache: bool = False, album_fill: Optional[str] = None) -> QueueAddResult:
    """Resolve `target` (search words, ID or link) and append its tracks to the queue, and to mpv.

    kind is "song", "album" or "playlist"; index picks the search result;
    limit caps a playlist. An album with gaps may ask how to fill them
    (get_ui().choose) when the user interface can ask questions.
    Called by: _queue_cmd_add(), the window's "Add to queue".
    """
    target = _clamp_text(target or "", _MAX_INPUT).strip()
    if not target and not use_last and not from_cache:
        raise YTMusicWrapperError("queue add needs a TARGET, --use-last, or --from-cache.")
    new_entries = _resolve_queue_target(
        yt, target, kind, index, limit,
        use_last=use_last, refresh=refresh, from_cache=from_cache,
        album_fill=album_fill, interactive=get_ui().interactive(),
    )
    total = PersistentQueue(root).add(new_entries)
    session = MpvSession.reconnect()
    appended_live = 0
    if session is not None:
        try:
            for entry in new_entries:
                session.append(entry.target)
                appended_live += 1
        except YTMusicWrapperError:
            appended_live = 0
        finally:
            session.close()
    return QueueAddResult(new_entries, total, appended_live)


def queue_state(root: Path) -> QueueState:
    """The stored queue and the entry mpv plays now (None if none).

    Called by: _queue_cmd_list(), the window's queue list (refreshed every few seconds).
    """
    queue = PersistentQueue(root)
    entries = queue.entries()
    return QueueState(entries, _playing_queue_index(entries, root), queue.shuffle_saved())


def queue_remove(root: Path, number: int) -> QueueRemoveResult:
    """Delete entry `number` (1-based) from the queue, and from mpv when the two are in step.

    mpv's entry is removed only when its playlist has the same length as the
    stored queue; otherwise position N could be another track.
    Called by: _queue_cmd_remove(), the window's "Remove".
    """
    queue = PersistentQueue(root)
    before = len(queue.entries())
    removed = queue.remove(number)
    synced = False
    session = MpvSession.reconnect()
    if session is not None:
        try:
            if session.playlist_count() == before:
                session.remove_index(number - 1)
                synced = True
        except YTMusicWrapperError:
            pass
        finally:
            session.close()
    return QueueRemoveResult(removed, len(queue.entries()), synced)


def _target_video_id(target: str, root: Path) -> Optional[str]:
    """The video ID of a playlist target: from a link, else the library's record of a file.

    Called by: queue_shuffle().
    """
    try:
        return extract_id(target)
    except YTMusicWrapperError:
        return LibraryIndex.shared(root).lookup_by_path(Path(target)) if target else None


def _reorder_mpv(session: MpvSession, order: list[int]) -> None:
    """Give mpv's playlist the new order: entry k of the new order is old entry order[k].

    One playlist-move per entry that is not yet in place; the playing track
    keeps playing. Works through the list front to back, so every move takes
    an entry from behind position k to position k.
    Called by: queue_shuffle().
    """
    now = list(range(len(order)))            # now[i]: the old position of the entry at i
    for k, old in enumerate(order):
        at = now.index(old)
        if at != k:
            session.move(at, k)
            now.insert(k, now.pop(at))


def queue_shuffle(root: Path, *, undo: bool = False,
                  rng: Optional[random.Random] = None) -> QueueShuffleResult:
    """Shuffle the queue (the playing track first), or put back the order from before (`undo`).

    mpv's playlist gets the same new order, without interrupting the track
    playing, when it holds exactly the queue (same tracks, same order).
    Otherwise only the stored queue changes and mpv_action says why; Play
    queue then loads the new order.
    Called by: _queue_cmd_shuffle(), the window's "Shuffle" and "Undo shuffle".
    """
    queue = PersistentQueue(root)
    entries = queue.entries()
    expected = [e.video_id for e in entries]
    session = MpvSession.reconnect()
    mpv_action, in_step, playing = "none", False, None
    if session is not None:
        try:
            targets = session.playlist_targets()
            position = session.current_position()
            in_step = [_target_video_id(t, root) for t in targets] == expected
            mpv_action = "reordered" if in_step else "out-of-step"
            if in_step and 0 <= position < len(entries):
                playing = position
        except YTMusicWrapperError:
            mpv_action = "error"
    try:
        if undo:
            new, order, added, removed = queue.undo_shuffle(expected)
        else:
            new, order = queue.shuffle(expected, playing, rng or random.Random())
            added = removed = 0
        if session is not None and in_step:
            try:
                _reorder_mpv(session, order)
            except YTMusicWrapperError:
                mpv_action = "error"
    finally:
        if session is not None:
            session.close()
    _trace("queue_shuffle", ("undo" if undo else "shuffle") + f": {len(new)} track(s); mpv {mpv_action}")
    return QueueShuffleResult(new, undo, mpv_action, added, removed)


def queue_clear(root: Path, clear_all: bool = False) -> QueueClearResult:
    """Empty the queue. Keeps the playing track as entry 1 unless `clear_all`, which also stops mpv.

    First mpv is dealt with (stopped, or emptied except its current track),
    then the stored queue is rewritten to match.
    Called by: _queue_cmd_clear(), the window's "Clear".
    """
    queue = PersistentQueue(root)
    entries = queue.entries()
    keep_index: Optional[int] = None
    mpv_action = "none"
    session = MpvSession.reconnect()
    if session is not None:
        try:
            has_track = session.has_current_track()
            if clear_all or not has_track:
                session.stop()
                mpv_action = "stopped" if has_track else "reset"
            else:
                keep_target = session.current_path()
                pos = session.current_position()
                session.clear_playlist()
                mpv_action = "kept"
                keep_video_id: Optional[str] = None
                if keep_target:
                    try:
                        keep_video_id = extract_id(keep_target)
                    except YTMusicWrapperError:
                        keep_video_id = LibraryIndex(root).lookup_by_path(Path(keep_target))
                if keep_video_id is not None:
                    if 0 <= pos < len(entries) and entries[pos].video_id == keep_video_id:
                        keep_index = pos
                    else:
                        keep_index = next((i for i, e in enumerate(entries)
                                           if e.video_id == keep_video_id), None)
        except YTMusicWrapperError:
            mpv_action = "error"
            keep_index = None
        finally:
            session.close()
    survivors = [entries[keep_index]] if keep_index is not None else []
    _trace("queue_clear", f"queue clear: mpv {mpv_action}; keeping "
           + ("the playing track" if survivors else "nothing"))
    if survivors:
        queue.replace_all(survivors, session_id=None)
    else:
        queue.clear()
    return QueueClearResult(len(entries) - len(survivors),
                            survivors[0] if survivors else None, mpv_action)


def queue_start(root: Path, *, start: int = 1, video: bool = False, no_clear: bool = False,
                block: bool = False, cookies_given: bool = False) -> QueueStartResult:
    """Copy the stored queue into mpv and check that it starts playing.

        start          the 1-based entry to begin with
        video          show video (only when mpv has to be started)
        no_clear       add to mpv's running playlist instead of replacing it
        block          start a private mpv the caller waits for (--no-keep-alive);
                       the result then holds the open session
        cookies_given  a login was chosen: the kept-alive mpv is restarted so it applies

    Steps: 1. refresh each entry's target (local file or link)  2. get an
    mpv session  3. load the queue into it  4. check playback started (a
    reused mpv that will not play gets one fresh start).
    Called by: start_queue_with_login() (`queue play|sync` and the window's "Play queue").
    """
    queue = PersistentQueue(root)
    entries = queue.entries()
    if not entries:
        raise YTMusicWrapperError("The queue is empty.")
    refreshed, changed = _refresh_targets(entries, LibraryIndex(root))
    if changed:
        queue.replace_all(refreshed, session_id=queue.session_id())
    targets = [e.target for e in refreshed]
    start_index = min(max(0, start - 1), len(targets) - 1)

    # A login only takes effect when mpv starts, so a running kept-alive mpv
    # is closed first. A blocking play starts its own private mpv anyway.
    if cookies_given and not block:
        old = MpvSession.reconnect()
        if old is not None:
            _trace("queue_start", "closing the kept-alive mpv so --cookies applies")
            old.shutdown()
            time.sleep(0.5)
    if block:
        session = MpvSession.open_persistent(audio_only=not video, foreground=True)
        session_state = "started"
    else:
        session, session_state = MpvSession.refresh(audio_only=not video)
    had_session = session_state == "reused"
    _trace("queue_start", f"queue play: {len(targets)} track(s) from entry {start_index + 1}; "
           + ("private foreground mpv (--no-keep-alive)" if block
              else f"kept-alive mpv {session_state}"))
    if session_state == "restarted" and not cookies_given:
        get_ui().say("Note: the previous mpv session was gone or not responding; "
                     "started a fresh one.", error=True)
    if not had_session and no_clear:
        get_ui().say("Note: --no-clear was requested but no mpv session was "
                     "running; replacing instead of appending.", error=True)
    try:
        if no_clear and had_session:
            _trace("queue_start", "appending the queue to the running playlist (--no-clear)")
            for t in targets:
                session.append(t)
            if session.current_position() < 0:
                session._set("playlist-pos", 0)
        else:
            _trace("queue_start", "replacing mpv's playlist with the queue")
            session.replace_playlist(targets, start_index=start_index)
        playing, stderr_tail, mpv_state, probe_msg = _verify_after_start(
            session, targets, start_index=start_index)
        # A reused mpv that will not play gets one fresh start.
        if not playing and had_session and not no_clear:
            get_ui().say("Existing mpv session did not start playing after "
                         "3 verification attempts; restarting mpv and retrying...", error=True)
            old_sock = session._sock_path
            session.quit()
            session.close()
            _clear_last_socket()
            if old_sock is not None:
                _remove_socket_dir(old_sock)
            time.sleep(0.5)
            session = MpvSession.open_persistent(audio_only=not video)
            session.replace_playlist(targets, start_index=start_index)
            playing, stderr_tail, mpv_state, probe_msg = _verify_after_start(
                session, targets, start_index=start_index)
        queue.set_session_id(f"pid-{os.getpid()}")
    except BaseException:
        session.close()
        raise
    result = QueueStartResult(len(targets), start_index, playing,
                              stderr_tail, mpv_state, probe_msg)
    if block:
        result.session = session
    else:
        session.close()
    return result


def start_queue_with_login(root: Path, *, start: int = 1, video: bool = False,
                           no_clear: bool = False, block: bool = False,
                           explicit: Optional[str] = None, may_offer: bool = False,
                           cookies_given: bool = False) -> QueueStartResult:
    """queue_start() with the right login: anonymous first.

        explicit       --cookies, or MPV_YTDL_COOKIES you set yourself
        may_offer      with NO saved login, "sign in now?" may be asked after a
                       sign-in error (14.0.1: no longer at the start)
        cookies_given  --cookies was given: a running kept-alive mpv is
                       restarted so the login applies (only if one was opened)
        (the rest as in queue_start)

    1. A login is opened only for a NEW mpv (none running, a private one
       with block, or the restart above) AND only if the queue, from
       `start` on, holds a stream (_stream_login). A queue of local files,
       or a player that is already running, never asks for a password.
    2. If the queue then fails to start with a sign-in error, you may start
       it again with your saved login (_login_after_sign_in_error).
    Called by: _queue_cmd_play() (queue play|sync), services.start_queue() (the window).
    """
    entries = PersistentQueue(root).entries()
    if not entries:
        raise YTMusicWrapperError("The queue is empty.")
    refreshed, _changed = _refresh_targets(entries, LibraryIndex(root))
    first = min(max(0, start - 1), len(refreshed) - 1)
    upcoming = [e.target for e in refreshed[first:]]
    running = not block and player_status(details=False).running
    new_mpv = block or not running or cookies_given
    text = _stream_login(upcoming, explicit=explicit, new_mpv=new_mpv)
    with _mpv_login_env(text):
        result = queue_start(root, start=start, video=video, no_clear=no_clear, block=block,
                             cookies_given=cookies_given and bool(text))
    if result.playing:
        return result
    retry = _login_after_sign_in_error(result.probe_msg, result.stderr_tail,
                                       explicit=explicit or text, may_offer=may_offer)
    if retry is None:
        return result
    if result.session is not None:            # the private mpv that failed
        _end_private_mpv(result.session)
    with _mpv_login_env(retry):
        # block: a new private mpv; otherwise the kept-alive one is restarted.
        result = queue_start(root, start=start, video=video, block=block,
                             cookies_given=not block)
    result.login_retry = True
    return result


def _end_private_mpv(session: MpvSession) -> None:
    """Quit a private (--no-keep-alive) mpv, make sure its process is gone, remove its folder.

    Called by: _queue_cmd_play(), start_queue_with_login().
    """
    sock_path = session._sock_path
    try:
        session.quit()
    except Exception as exc:  # noqa: BLE001 - mpv may already be gone; it is closed next; traced, not hidden
        _trace("_end_private_mpv", f"quit of the temporary mpv failed: {type(exc).__name__}")
    session.close()
    pid = getattr(session, "_pid", None)
    if pid is not None:
        if not _wait_for_process_exit(pid, timeout=2.0):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
            _wait_for_process_exit(pid, timeout=1.0)
    if sock_path is not None:
        _remove_socket_dir(sock_path)


def _cmd_queue(args: argparse.Namespace, use_json: bool) -> int:
    """The `queue` command: picks the subcommand's function and runs it.

        add      resolve the target, append to the stored queue, and to a
                 running mpv                         (_queue_cmd_add -> queue_add)
        list     print the queue (--watch keeps printing)
                                                     (_queue_cmd_list -> queue_state)
        remove   delete entry N, also from mpv when the two are in step
                                                     (_queue_cmd_remove -> queue_remove)
        clear    empty the queue, keeping the playing track unless --all
                                                     (_queue_cmd_clear -> queue_clear)
        play     (also "sync") copy the stored queue into mpv and start it
                                                     (_queue_cmd_play -> start_queue_with_login)
        shuffle  random order, the playing track first; --undo puts back
                 the order from before                (_queue_cmd_shuffle -> queue_shuffle)
    The functions after the arrow do the work and return data; the
    _queue_cmd_* functions print it. The window calls the same workers.
    Each _queue_cmd_* takes (args, root, use_json) and returns the exit code.

    Called by: _run_module_command().
    """
    outdir = getattr(args, "outdir", _DEFAULT_LIBRARY)
    root = library_root_from_arg(outdir)
    sub = "list" if args.queue_cmd == "show" else args.queue_cmd
    run = _QUEUE_COMMANDS.get(sub)
    if run is None:
        raise YTMusicWrapperError(f"Unknown queue subcommand: {sub}")
    return run(args, root, use_json)


def _queue_cmd_add(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue add`: resolve the target (or reuse the last search), add it, print what was added.

    Called by: _cmd_queue().
    """
    use_last = bool(getattr(args, "use_last", False))
    from_cache = bool(getattr(args, "from_cache", False))
    if not _clamp_text(args.target or "", _MAX_INPUT).strip() and not use_last and not from_cache:
        raise YTMusicWrapperError(
            "queue add needs a TARGET, --use-last, or --from-cache."
        )
    yt = YouTubeMusic(
        auth=getattr(args, "auth", None),
        use_tracker=not getattr(args, "no_tracker", False),
        library_root=getattr(args, "outdir", _DEFAULT_LIBRARY),
    )
    added = queue_add(
        yt, root, args.target or "", args.kind, args.index, args.limit,
        use_last=use_last, refresh=bool(getattr(args, "refresh", False)),
        from_cache=from_cache, album_fill=getattr(args, "album_fill", None),
    )
    if use_json:
        _print_json({
            "added": len(added.entries), "total": added.total,
            "appended_to_mpv": added.appended_live,
            "entries": [asdict(e) for e in added.entries],
        })
    else:
        print(f"Added {len(added.entries)} track(s). Queue now has {added.total}.")
        if added.appended_live:
            print(f"  (also appended {added.appended_live} to the running mpv session)")
        for e in added.entries:
            print(f"  + {e.label()}  [{e.source or 'remote'}]")
    return 0


def _queue_cmd_list(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue list` (alias `show`): print the queue once, or keep printing with --watch.

    Called by: _cmd_queue().
    """
    if getattr(args, "watch", False):
        return _watch_queue(args)
    state = queue_state(root)
    if use_json:
        _print_json({
            "playing": None if state.playing_index is None else state.playing_index + 1,
            "entries": [asdict(e) for e in state.entries],
        })
        return 0
    _print_queue_list(state.entries, state.playing_index)
    return 0


def _queue_cmd_remove(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue remove N`: delete entry N (also from mpv when the two are in step).

    Called by: _cmd_queue().
    """
    gone = queue_remove(root, args.index)
    if use_json:
        _print_json({"removed": asdict(gone.removed), "total": gone.total,
                     "removed_from_mpv": gone.synced})
    else:
        print(f"Removed {gone.removed.label()}. Queue now has {gone.total}.")
        if gone.synced:
            print("  (also removed from the running mpv session)")
    return 0


def _queue_cmd_clear(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue clear [--all]`: empty the queue (the playing track stays unless --all).

    Called by: _cmd_queue().
    """
    clear_all = bool(getattr(args, "clear_all", False))
    cleared = queue_clear(root, clear_all)
    if use_json:
        _print_json({
            "cleared": cleared.removed_count,
            "kept": asdict(cleared.kept) if cleared.kept else None,
            "all": clear_all,
            "mpv": cleared.mpv_action,
        })
        return 0
    _print_clear_result(cleared, clear_all)
    return 0


def _print_clear_result(cleared: QueueClearResult, clear_all: bool) -> None:
    """Say what `queue clear` did to the queue and to mpv (the text form of queue_clear's result).

    cleared.mpv_action is one of "stopped", "reset", "kept", "error" or
    another value meaning mpv needed nothing; see queue_clear().
    Called by: _queue_cmd_clear().
    """
    mpv_action = cleared.mpv_action
    if cleared.kept:
        print(f"Cleared {cleared.removed_count} entr(y/ies); kept "
              f"{cleared.kept.label()} (currently playing).")
        print("  (mpv's playlist cleared too; the current track keeps playing)")
        print(f"  Note: that track is still entry 1, so `{PROG} queue play` "
              f"starts with it.\n"
              f"  To remove it as well and stop playback:  {PROG} queue clear --all")
        return
    print(f"Cleared {cleared.removed_count} entr(y/ies)." + (" Queue is empty." if clear_all else ""))
    if mpv_action == "stopped":
        print("  (mpv stopped and its playlist emptied; it stays open, idle)")
    elif mpv_action == "reset":
        print("  (nothing was playing, so mpv's leftover playlist was reset too)")
    elif mpv_action == "kept":
        print("  (mpv keeps playing its current track, which is not in the "
              f"queue;\n   `{PROG} queue clear --all` stops it)")
    elif mpv_action == "error":
        print("  Warning: mpv did not answer, so its playlist was left alone.\n"
              f"  Run `{PROG} skip --quit` to close it, or `{PROG} queue play` "
              "to resync.", file=sys.stderr)


def _queue_cmd_play(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue play` (alias `sync`): copy the stored queue into mpv and start it.

    Anonymous first: a login only for a new mpv that streams, and your
    saved login only after a sign-in error (start_queue_with_login).
    With --no-keep-alive (block) it waits here until the queue ends, then
    closes the private mpv it started.
    Called by: _cmd_queue().
    """
    if not PersistentQueue(root).entries():
        print(
            "Queue is empty.\n"
            f"  Add tracks:  {PROG} queue add TARGET [--kind album]\n"
            f"  Or play once: {PROG} play QUERY",
            file=sys.stderr,
        )
        return 1
    # block is True for --no-keep-alive: wait here until the queue ends.
    block = not getattr(args, "keep_alive", True)
    started = start_queue_with_login(
        root, start=getattr(args, "start", 1), video=getattr(args, "video", False),
        no_clear=getattr(args, "no_clear", False), block=block,
        explicit=getattr(args, "mpv_explicit", None),
        may_offer=bool(getattr(args, "may_offer", False)),
        cookies_given=bool(getattr(args, "mpv_cookies", None)),
    )
    if started.login_retry and not use_json:
        print("The player was started again with your saved login"
              + ("." if block else f"; it keeps that login until it closes "
                                   f"(`{PROG} skip --quit`)."), file=sys.stderr)
    session = started.session
    try:
        if use_json:
            _print_json({
                "queued": started.count,
                "start": started.start_index + 1,
                "playing": started.playing,
                "stderr_tail": started.stderr_tail or None,
                "mpv_state": started.mpv_state or None,
                "yt_dlp_error": started.probe_msg or None,
            })
        else:
            _print_play_result(started, block)
        if session is not None:
            try:
                if started.playing:
                    _block_until_idle(session)
            finally:
                _end_private_mpv(session)
    finally:
        if session is not None:
            session.close()
    return 0


def _queue_cmd_shuffle(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue shuffle [--undo]`: shuffle the queue, or put back the order from before.

    Called by: _cmd_queue().
    """
    undo = bool(getattr(args, "undo", False))
    result = queue_shuffle(root, undo=undo)
    if use_json:
        _print_json({"undone": result.undone, "total": len(result.entries), "mpv": result.mpv_action,
                     "added_since": result.added_since, "removed_since": result.removed_since,
                     "entries": [asdict(e) for e in result.entries]})
        return 0
    if undo:
        print(f"Put the queue back in its order from before the shuffle ({len(result.entries)} track(s)).")
        if result.added_since:
            print(f"  {result.added_since} track(s) added since the shuffle stay at the end.")
        if result.removed_since:
            print(f"  {result.removed_since} track(s) removed since the shuffle stay removed.")
    else:
        print(f"Shuffled {len(result.entries)} track(s)"
              + (" (the track playing now is first)." if result.mpv_action == "reordered" else ".")
              + f" Undo with: {PROG} queue shuffle --undo")
    if result.mpv_action == "reordered":
        print("  (mpv's playlist has the new order too; the current track keeps playing)")
    elif result.mpv_action == "out-of-step":
        print(f"  Note: mpv's playlist is not the queue, so it was left alone; `{PROG} queue play` "
              "plays the new order.", file=sys.stderr)
    elif result.mpv_action == "error":
        print(f"  Warning: mpv did not answer, so its playlist was left alone; `{PROG} queue play` "
              "plays the new order.", file=sys.stderr)
    return 0


def _print_play_result(started: QueueStartResult, block: bool) -> None:
    """Say whether `queue play` got mpv playing, and what to do if not.

    Called by: _queue_cmd_play().
    """
    if started.playing:
        print(f"Playing {started.count} track(s) from the queue, "
              f"starting at entry {started.start_index + 1}.")
        if block:
            print("Blocking until the queue finishes (Ctrl-C to stop).")
        else:
            print(f"Use `{PROG} skip` / `{PROG} pause` to control it.")
    else:
        print(f"Queued {started.count} track(s), but mpv is not playing.",
              file=sys.stderr)
        _playback_failed_hint(PROG, started.stderr_tail, started.mpv_state,
                              started.probe_msg)


# The queue subcommands and their functions ("show" becomes "list" first).
_QUEUE_COMMANDS: dict[str, Callable[[argparse.Namespace, Path, bool], int]] = {
    "add": _queue_cmd_add,
    "list": _queue_cmd_list,
    "remove": _queue_cmd_remove,
    "clear": _queue_cmd_clear,
    "play": _queue_cmd_play,
    "sync": _queue_cmd_play,
    "shuffle": _queue_cmd_shuffle,
}
