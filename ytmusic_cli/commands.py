"""ytmusic_cli/commands.py: what each command does (search, play, queue, download, ...).

One _cmd_* function per command; main() in cli.py picks the right one.

Sections in this file (same numbers as in 12.2.1):
    14. COMMAND HANDLERS
"""

import argparse
import contextlib
import difflib
import json
import os
import re
import signal
import socket
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _ALBUM_BROWSE_PREFIX, _ALBUM_FILL_MODES, _DEFAULT_LIBRARY, _JSON_UNSAFE_RE,
    _LOOSE_TITLE_RATIO, _MAX_INPUT, _MAX_PROMPT_INVALID, PROG, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _trace, _validate_prompt_input, extract_id, song_url,
)
from .models import AlbumResolution, QueueEntry
from .secret_files import _acoustid_api_key
from .storage import (
    _clear_last_socket, _first_artist_name, _match_playlist_row, _normalize_title_for_match,
    library_root_from_arg, LibraryIndex, PersistentQueue,
)
from .logins import _hand_over_unlocked
from .download import (
    _build_tasks, _COOKIE_FALLBACK_BROWSER, _PROMPT_LOCK, download_tracks, TrackTask,
)
from .ytmusic_api import YouTubeMusic
from .background import _dl_request, _load_reports, _notice_active, _notice_set, _QUESTION_CHOICES
from .playback import (
    _block_until_idle, _playback_failed_hint, _probe_stream_error, _remove_socket_dir,
    _wait_for_process_exit, MpvSession,
)


# ============================================================================
# 14. COMMAND HANDLERS
# ============================================================================

def _print_partial_matches(yt: YouTubeMusic, query: str, kind: Optional[str]) -> None:
    """Print "No results ... Did you mean:" with the closest matches.

    Called by: _cmd_download(), _resolve_queue_target(), main().
    """
    try:
        matches = yt.partial_matches(query, kind=kind, limit=5)
    except YTMusicWrapperError as exc:
        print(f"No results. (Suggestion lookup failed: {_clamp_text(str(exc), 200)})",
              file=sys.stderr)
        return
    if not matches:
        print(f"No results for {query!r}.", file=sys.stderr)
        return
    print(f"No results for {query!r}. Did you mean:", file=sys.stderr)
    for i, m in enumerate(matches, 1):
        print(f"  {i}. {m}", file=sys.stderr)


def _cmd_skip(args: argparse.Namespace, use_json: bool) -> int:
    """The `skip` command. Returns the exit code (0 = ok, 1 = no session).

        --status   say whether a kept-alive mpv is running
        --quit     quit mpv and remove its folder
        (none)     go to the next track

    Called by: main().
    """
    if args.status:
        session = MpvSession.reconnect()
        if session is None:
            if use_json:
                _print_json({"running": False})
            else:
                print("No kept-alive mpv session is running.")
            return 1
        try:
            playing = session.is_playing()
            if use_json:
                _print_json({"running": True, "playing": playing})
            else:
                print("Kept-alive mpv session is running"
                      + (" and playing." if playing else " (idle)."))
            return 0
        finally:
            session.close()
    if args.quit:
        session = MpvSession.reconnect()
        if session is None:
            if use_json:
                _print_json({"closed": False, "reason": "no session"})
            else:
                print("No kept-alive mpv session to close.", file=sys.stderr)
            return 1
        sock_path = session._sock_path
        try:
            session.quit()
        finally:
            session.close()
            _clear_last_socket()
            if sock_path is not None:
                _remove_socket_dir(sock_path)
        if use_json:
            _print_json({"closed": True})
        else:
            print("Closed kept-alive mpv session.")
        return 0
    session = MpvSession.reconnect()
    if session is None:
        if use_json:
            _print_json({"skipped": False, "reason": "no session"})
        else:
            print(f"No kept-alive mpv session is running. Start one with "
                  f"`{PROG} queue play` first.", file=sys.stderr)
        return 1
    try:
        advanced = session.skip()
    finally:
        session.close()
    if use_json:
        _print_json({"skipped": advanced,
                     **({} if advanced else {"reason": "already at last track"})})
    elif advanced:
        print("Skipped to next track.")
    else:
        print("Already at the last track; nothing to skip to.")
    return 0


def _cmd_pause(args: argparse.Namespace, use_json: bool) -> int:
    """The `pause` command: --on, --off, --status, or toggle when none given.

    Called by: main().
    """
    session = MpvSession.reconnect()
    if session is None:
        if use_json:
            _print_json({"paused": None, "reason": "no session"})
        else:
            print(f"No kept-alive mpv session is running. Start one with "
                  f"`{PROG} queue play` first.", file=sys.stderr)
        return 1
    try:
        if getattr(args, "pause_status", False):
            paused = session.paused()
            if use_json:
                _print_json({"paused": paused})
            else:
                print("paused" if paused else "playing")
            return 0
        if getattr(args, "pause_on", False):
            session.pause_on()
            paused = True
        elif getattr(args, "pause_off", False):
            session.pause_off()
            paused = False
        else:
            was_paused = session.paused()
            (session.pause_off if was_paused else session.pause_on)()
            paused = not was_paused
        if use_json:
            _print_json({"paused": paused})
        else:
            print("Paused." if paused else "Resumed.")
        return 0
    finally:
        session.close()


def _playing_queue_index(entries: list[QueueEntry], root: Path) -> Optional[int]:
    """Which queue entry (0-based) is mpv playing now? None if unknown.

    Called by: _cmd_queue(), _watch_queue().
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
        vid = LibraryIndex(root).lookup_by_path(Path(path))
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

    Called by: _cmd_queue(), _watch_queue().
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

    Called by: _cmd_queue().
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


def _report_album_shortfall(report: AlbumResolution) -> None:
    """Print the "resolved N of M tracks" line when tracks are missing.

    Called by: _cmd_download(), _resolve_queue_target().
    """
    message = report.shortfall_message()
    if message:
        print(message, file=sys.stderr)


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
        print(f"Warning: YTMUSIC_ALBUM_FILL={env!r} is not one of "
              f"{', '.join(_ALBUM_FILL_MODES)}; using 'ask'.", file=sys.stderr)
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
        print("How should the missing album tracks be filled?", file=sys.stderr)
        for number, (_mode, text) in enumerate(options, 1):
            print(f"  [{number}] {text}", file=sys.stderr)
        keys = tuple(str(k) for k in range(1, len(options) + 1))
        invalid = 0
        while True:
            print(f"Choice [{'/'.join(keys)}]: ", end="", file=sys.stderr, flush=True)
            try:
                raw = input()
            except EOFError:
                print("(no input; keeping the tracks that resolved)", file=sys.stderr)
                return "none"
            if raw == "":
                print("(empty input; keeping the tracks that resolved)", file=sys.stderr)
                return "none"
            choice = _validate_prompt_input(raw, keys)
            if choice is not None:
                return options[int(choice) - 1][0]
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print("(too many invalid answers; keeping the tracks that resolved)",
                      file=sys.stderr)
                return "none"
            print(f"Please enter one of {', '.join(keys)}.", file=sys.stderr)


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
        print(f"  album playlist: {report.playlist_note}", file=sys.stderr)
    if report.unavailable_rows and not getattr(yt, "_authed", False):
        # Rows YouTube marks unavailable to a signed-out request: say so in
        # one line and name the two things that usually help. The album's
        # own playlist (--album-fill playlist) is often served even when
        # the single tracks are not.
        print(f"  {report.unavailable_rows} album row(s) are marked unavailable to this "
              "signed-out request. --auth FILE (made with `ytmusicapi browser`) often "
              "makes them available; otherwise `--album-fill playlist` is usually the "
              "only mode that can fill them.", file=sys.stderr)
    # Which mode? Without one, and without a terminal, stop with a hint.
    mode = _album_fill_mode(requested)
    plan = _album_loose_plan(report) if report.playlist_rows else {}
    if mode == "ask" and not interactive:
        print("  To fill the gaps, rerun with --album-fill playlist, loose, versions or "
              "search (or run it in a terminal to choose from a menu).", file=sys.stderr)
        # Nobody may be watching this output: leave a banner for the next command.
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("albumfill", True)
        _trace("_complete_album", "no menu possible: the album-fill banner is set for the next command")
        return report
    if mode == "ask":
        if plan:
            print("  Loose matches the playlist offers for the missing rows:",
                  file=sys.stderr)
            for i, (_vid, how, pl_title) in sorted(plan.items()):
                print(f"    #{i + 1:<3} {report.slot_titles[i] or '(no title)'}  ->  "
                      f"{pl_title or '(no title)'}   [{how}]", file=sys.stderr)
        mode = _prompt_album_fill(report, plan)
    before = len(report.rows)
    _trace("_complete_album", f"fill mode: {mode}")
    # From here: one branch per mode. Each one fills report.slots.
    if mode == "playlist":
        if not report.playlist_rows:
            print("  --album-fill playlist: the album playlist has no usable tracks; "
                  "keeping what resolved.", file=sys.stderr)
            return report
        rows = report.playlist_rows
        report.slot_titles = [_clamp_text(r.get("title") or "") for r in rows]
        report.slot_numbers = list(range(1, len(rows) + 1))
        report.slot_artists = [_first_artist_name(r) for r in rows]
        report.slots = [str(r["videoId"]) for r in rows]
    elif mode == "loose":
        if not plan:
            print("  --album-fill loose: no playlist row could be matched to the "
                  "missing tracks; keeping what resolved.", file=sys.stderr)
            return report
        for i, (vid, _how, _title) in plan.items():
            report.slots[i] = vid
    elif mode == "versions":
        if not report.other_versions:
            print("  --album-fill versions: YouTube Music lists no other release of this "
                  "album; keeping what resolved.", file=sys.stderr)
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
                print(f"    #{i + 1:<3} {title or '(no title)'}: not found - {how}",
                      file=sys.stderr)
                # Stop at the first search FAILURE (network, timeout, budget).
                # find_album_track() already retried 3 times, so the next
                # search would very likely fail the same way. "No match" is
                # not a failure; that row is skipped and the loop goes on.
                if how.startswith("search failed"):
                    print("    (stopping: the search is failing; the rest were "
                          "not tried)", file=sys.stderr)
                    break
                continue
            report.slots[i] = found.id
            used.add(found.id)
            filled_by_search += 1
            where = f" from '{found.album}'" if found.album else ""
            print(f"    #{i + 1:<3} {title}: {found.id}{where} [{how}]", file=sys.stderr)
        # Nothing found by searching, but the album's own playlist has rows:
        # point at --album-fill playlist, which usually works in this case.
        if filled_by_search == 0 and report.playlist_rows:
            print(f"    (search filled nothing; `--album-fill playlist` can "
                  f"still fill {len(report.playlist_rows)} from the album's own "
                  f"playlist, which YouTube Music serves even when the "
                  f"individual tracks are missing from search)", file=sys.stderr)
    else:
        return report
    yt._rebuild_album_rows(report)
    total = report.track_count or len(report.slots)
    print(f"  album '{report.title}': {len(report.rows)} of {total} tracks after "
          f"--album-fill {mode} (was {before}).", file=sys.stderr)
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
    Called by: _cmd_queue(), add branch.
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
        report = yt.resolve_album_report(target)
        _report_album_shortfall(report)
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

    Called by: _cmd_queue().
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
    Called by: _cmd_queue(), play branch.
    """
    playing = session.verify_or_retry_playing(targets, start_index=start_index)
    if playing:
        return True, "", "", ""
    stderr_tail = session.stderr_tail()
    mpv_state = session.debug_state()
    probe_msg = _probe_stream_error(session.current_path() or targets[start_index])
    return False, stderr_tail, mpv_state, probe_msg


def _cmd_queue(args: argparse.Namespace, use_json: bool) -> int:
    """The `queue` command. args.queue_cmd picks the branch below.

        add      resolve the target, append to the stored queue, and to a
                 running mpv
        list     print the queue (--watch keeps printing)
        remove   delete entry N, also from mpv when the two are in step
        clear    empty the queue, keeping the playing track unless --all
        play     (also "sync") copy the stored queue into mpv and start it
    The stored queue is a file; mpv has its own playlist. These branches
    keep the two in step.

    Called by: main().
    """
    outdir = getattr(args, "outdir", _DEFAULT_LIBRARY)
    root = library_root_from_arg(outdir)
    queue = PersistentQueue(root)
    sub = "list" if args.queue_cmd == "show" else args.queue_cmd

    # ---- queue add ----------------------------------------------------
    if sub == "add":
        use_last = bool(getattr(args, "use_last", False))
        refresh = bool(getattr(args, "refresh", False))
        from_cache = bool(getattr(args, "from_cache", False))
        target = _clamp_text(args.target or "", _MAX_INPUT).strip()
        if not target and not use_last and not from_cache:
            raise YTMusicWrapperError(
                "queue add needs a TARGET, --use-last, or --from-cache."
            )
        yt = YouTubeMusic(
            auth=getattr(args, "auth", None),
            use_tracker=not getattr(args, "no_tracker", False),
            library_root=outdir,
        )
        new_entries = _resolve_queue_target(
            yt, target, args.kind, args.index, args.limit,
            use_last=use_last, refresh=refresh, from_cache=from_cache,
            album_fill=getattr(args, "album_fill", None),
            interactive=sys.stdin.isatty(),
        )
        total = queue.add(new_entries)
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
        if use_json:
            _print_json({
                "added": len(new_entries), "total": total,
                "appended_to_mpv": appended_live,
                "entries": [asdict(e) for e in new_entries],
            })
        else:
            print(f"Added {len(new_entries)} track(s). Queue now has {total}.")
            if appended_live:
                print(f"  (also appended {appended_live} to the running mpv session)")
            for e in new_entries:
                print(f"  + {e.label()}  [{e.source or 'remote'}]")
        return 0

    # ---- queue list / show --------------------------------------------
    if sub == "list":
        if getattr(args, "watch", False):
            return _watch_queue(args)
        entries = queue.entries()
        playing_idx = _playing_queue_index(entries, root)
        if use_json:
            _print_json({
                "playing": None if playing_idx is None else playing_idx + 1,
                "entries": [asdict(e) for e in entries],
            })
            return 0
        _print_queue_list(entries, playing_idx)
        return 0

    # ---- queue remove N -----------------------------------------------
    # Removed from mpv too, but only when mpv's playlist has the same
    # length as the stored queue (otherwise position N may be another track).
    if sub == "remove":
        before = len(queue.entries())
        removed = queue.remove(args.index)
        synced = False
        session = MpvSession.reconnect()
        if session is not None:
            try:
                if session.playlist_count() == before:
                    session.remove_index(args.index - 1)
                    synced = True
            except YTMusicWrapperError:
                pass
            finally:
                session.close()
        total = len(queue.entries())
        if use_json:
            _print_json({"removed": asdict(removed), "total": total,
                         "removed_from_mpv": synced})
        else:
            print(f"Removed {removed.label()}. Queue now has {total}.")
            if synced:
                print("  (also removed from the running mpv session)")
        return 0

    # ---- queue clear [--all] ------------------------------------------
    # First deal with mpv (stop it, or keep only the playing track), then
    # rewrite the stored queue to match.
    if sub == "clear":
        clear_all = bool(getattr(args, "clear_all", False))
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
                            keep_video_id = LibraryIndex(root).lookup_by_path(
                                Path(keep_target))
                    if keep_video_id is not None:
                        if 0 <= pos < len(entries) and entries[pos].video_id == keep_video_id:
                            keep_index = pos
                        else:
                            keep_index = next(
                                (i for i, e in enumerate(entries)
                                 if e.video_id == keep_video_id), None)
            except YTMusicWrapperError:
                mpv_action = "error"
                keep_index = None
            finally:
                session.close()

        survivors = [entries[keep_index]] if keep_index is not None else []
        _trace("_cmd_queue", f"queue clear: mpv {mpv_action}; keeping "
               + ("the playing track" if survivors else "nothing"))
        removed_count = len(entries) - len(survivors)
        if survivors:
            queue.replace_all(survivors, session_id=None)
        else:
            queue.clear()

        if use_json:
            _print_json({
                "cleared": removed_count,
                "kept": asdict(survivors[0]) if survivors else None,
                "all": clear_all,
                "mpv": mpv_action,
            })
            return 0
        if survivors:
            print(f"Cleared {removed_count} entr(y/ies); kept "
                  f"{survivors[0].label()} (currently playing).")
            print("  (mpv's playlist cleared too; the current track keeps playing)")
            print(f"  Note: that track is still entry 1, so `{PROG} queue play` "
                  f"starts with it.\n"
                  f"  To remove it as well and stop playback:  {PROG} queue clear --all")
        else:
            print(f"Cleared {removed_count} entr(y/ies)." + (" Queue is empty." if clear_all else ""))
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
        return 0

    # ---- queue play / sync --------------------------------------------
    # 1. refresh targets (local file or link)   2. get an mpv session
    # 3. load the queue into mpv                4. check playback started
    # 5. with --no-keep-alive, wait until the queue ends
    if sub in ("play", "sync"):
        entries = queue.entries()
        if not entries:
            print(
                "Queue is empty.\n"
                f"  Add tracks:  {PROG} queue add TARGET [--kind album]\n"
                f"  Or play once: {PROG} play QUERY",
                file=sys.stderr,
            )
            return 1
        library = LibraryIndex(root)
        refreshed, changed = _refresh_targets(entries, library)
        if changed:
            queue.replace_all(refreshed, session_id=queue.session_id())

        targets = [e.target for e in refreshed]
        start_index = min(max(0, getattr(args, "start", 1) - 1), len(targets) - 1)
        # block is True for --no-keep-alive.
        block = not getattr(args, "keep_alive", True)

        # --cookies only takes effect when mpv starts, so an already running
        # kept-alive mpv is closed first. --no-keep-alive starts its own
        # private mpv, so the kept-alive one is left alone.
        if getattr(args, "mpv_cookies", None) and not block:
            old = MpvSession.reconnect()
            if old is not None:
                _trace("_cmd_queue", "closing the kept-alive mpv so --cookies applies")
                old.shutdown()
                time.sleep(0.5)

        if block:
            session = MpvSession.open_persistent(
                audio_only=not getattr(args, "video", False),
                foreground=True,
            )
            session_state = "started"
        else:
            session, session_state = MpvSession.refresh(
                audio_only=not getattr(args, "video", False),
            )
        had_session = session_state == "reused"
        _trace("_cmd_queue", f"queue play: {len(targets)} track(s) from entry {start_index + 1}; "
               + ("private foreground mpv (--no-keep-alive)" if block
                  else f"kept-alive mpv {session_state}"))
        if session_state == "restarted" and not getattr(args, "mpv_cookies", None):
            print("Note: the previous mpv session was gone or not responding; "
                  "started a fresh one.", file=sys.stderr)
        if not had_session and getattr(args, "no_clear", False):
            print(
                "Note: --no-clear was requested but no mpv session was "
                "running; replacing instead of appending.",
                file=sys.stderr,
            )
        try:
            if getattr(args, "no_clear", False) and had_session:
                _trace("_cmd_queue", "appending the queue to the running playlist (--no-clear)")
                for t in targets:
                    session.append(t)
                if session.current_position() < 0:
                    session._set("playlist-pos", 0)
            else:
                _trace("_cmd_queue", "replacing mpv's playlist with the queue")
                session.replace_playlist(targets, start_index=start_index)
            playing, stderr_tail, mpv_state, probe_msg = _verify_after_start(
                session, targets, start_index=start_index,
            )
            # A reused mpv that will not play gets one fresh start.
            if not playing and had_session and not getattr(args, "no_clear", False):
                print("Existing mpv session did not start playing after "
                      "3 verification attempts; restarting mpv and retrying...",
                      file=sys.stderr)
                old_sock = session._sock_path
                session.quit()
                session.close()
                _clear_last_socket()
                if old_sock is not None:
                    _remove_socket_dir(old_sock)
                time.sleep(0.5)
                session = MpvSession.open_persistent(
                    audio_only=not getattr(args, "video", False)
                )
                session.replace_playlist(targets, start_index=start_index)
                playing, stderr_tail, mpv_state, probe_msg = _verify_after_start(
                    session, targets, start_index=start_index,
                )
            queue.set_session_id(f"pid-{os.getpid()}")

            if use_json:
                _print_json({
                    "queued": len(targets),
                    "start": start_index + 1,
                    "playing": playing,
                    "stderr_tail": stderr_tail or None,
                    "mpv_state": mpv_state or None,
                    "yt_dlp_error": probe_msg or None,
                })
            elif playing:
                print(f"Playing {len(targets)} track(s) from the queue, "
                      f"starting at entry {start_index + 1}.")
                if block:
                    print("Blocking until the queue finishes (Ctrl-C to stop).")
                else:
                    print(f"Use `{PROG} skip` / `{PROG} pause` to control it.")
            else:
                print(f"Queued {len(targets)} track(s), but mpv is not playing.",
                      file=sys.stderr)
                _playback_failed_hint(PROG, stderr_tail, mpv_state, probe_msg)

            if block:
                sock_path = session._sock_path
                try:
                    if playing:
                        _block_until_idle(session)
                finally:
                    try:
                        session.quit()
                    except Exception as exc:  # noqa: BLE001 - mpv may already be gone; it is closed next; traced, not hidden
                        _trace("_cmd_queue", f"quit of the temporary mpv failed: {type(exc).__name__}")
                    session.close()
                    pid = getattr(session, "_pid", None)
                    if pid is not None:
                        if not _wait_for_process_exit(pid, timeout=2.0):
                            with contextlib.suppress(
                                    ProcessLookupError, PermissionError):
                                os.kill(pid, signal.SIGTERM)
                            _wait_for_process_exit(pid, timeout=1.0)
                    if sock_path is not None:
                        _remove_socket_dir(sock_path)
        finally:
            session.close()
        return 0

    raise YTMusicWrapperError(f"Unknown queue subcommand: {sub}")


def _cmd_download(args: argparse.Namespace, use_json: bool) -> int:
    """The `download` command.

    Step 1: build the track list from --kind (song, album or playlist).
    Step 2: queue it with the background downloader and return at once
            (section 8b); with --wait, hand it to download_tracks() and
            wait in this terminal instead.
    Step 3: with --wait, print a summary. Returns 0 if every track
            succeeded, else 1.
    `download --status` and `download --stop` skip steps 1 to 3 and talk to
    the background downloader.

    Called by: main().
    """
    if getattr(args, "status", False):
        return _cmd_download_status(use_json)
    if getattr(args, "stop", False):
        return _cmd_download_stop(use_json)
    outdir = getattr(args, "outdir", _DEFAULT_LIBRARY)
    target = _clamp_text(args.target or "", _MAX_INPUT).strip()
    use_last = bool(getattr(args, "use_last", False))
    refresh = bool(getattr(args, "refresh", False))
    from_cache = bool(getattr(args, "from_cache", False))
    kind = args.kind
    if kind == "song" and not target and not use_last and not from_cache:
        raise YTMusicWrapperError(
            "download needs a TARGET, --use-last, or --from-cache."
        )
    yt = YouTubeMusic(
        auth=getattr(args, "auth", None),
        use_tracker=not getattr(args, "no_tracker", False),
        library_root=outdir,
    )
    tracks: list[tuple[str, str, str]] = []
    artist_map: dict[str, str] = {}
    album_map: dict[str, str] = {}
    track_number_map: dict[str, int] = {}
    album_track_total: Optional[int] = None

    # Step 1a: one song, from an ID/link or from search result --index.
    if kind == "song":
        if _looks_like_id_or_url(target):
            vid = extract_id(target)
            if vid.startswith(_ALBUM_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is an album browse ID, not a song. Use --kind album."
                )
            data = yt.get_song(vid)
            vd = data.get("videoDetails") or {}
            title = _clamp_text((vd.get("title") if isinstance(vd, dict) else "") or vid)
            artist = _clamp_text((vd.get("author") if isinstance(vd, dict) else "") or "")
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = ""
        else:
            results = yt.search_or_reuse(
                target, "songs", max(args.index, 10),
                use_last=use_last, refresh=refresh,
                persist=False, from_cache=from_cache,
            )
            if not results:
                if not use_last:
                    _print_partial_matches(yt, target, "songs")
                raise YTMusicWrapperError("No search results to download.")
            if args.index > len(results):
                raise YTMusicWrapperError(
                    f"Only {len(results)} result(s); --index {args.index} is out of range."
                )
            chosen = results[args.index - 1]
            data = yt.get_song(chosen.id)
            vd = data.get("videoDetails") or {}
            artist = _clamp_text(
                (vd.get("author") if isinstance(vd, dict) else "")
                or ", ".join(chosen.artists) or ""
            )
            tracks.append((chosen.id, song_url(chosen.id), chosen.title))
            artist_map[chosen.id] = artist
            album_map[chosen.id] = chosen.album or ""
    # Step 1b: an album. Missing tracks are handled by _complete_album().
    elif kind == "album":
        report = yt.resolve_album_report(target)
        _report_album_shortfall(report)
        report = _complete_album(
            yt, report, getattr(args, "album_fill", None),
            interactive=sys.stdin.isatty() and not getattr(args, "yes", False),
        )
        album_track_total = report.track_count or len(report.slots) or None
        for pos, (vid, _playable, title, artist, album) in enumerate(report.rows, start=1):
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = album
            # report.track_numbers holds the album's number for this track
            # (see YouTubeMusic._rebuild_album_rows). `pos` is only a safety
            # net; every track in report.rows already has a number.
            track_number_map[vid] = report.track_numbers.get(vid, pos)
        if not tracks:
            print("Album has no playable tracks.", file=sys.stderr)
            return 1
    else:
        # Step 1c: a playlist, numbered in playlist order.
        resolved = yt.resolve_playlist(target, limit=args.limit)
        for pos, (vid, _playable, title, artist, album) in enumerate(resolved, start=1):
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = album
            track_number_map[vid] = pos
        if not tracks:
            print("Playlist has no playable tracks.", file=sys.stderr)
            return 1

    cookie_source = args.cookie_source        # chosen (and opened) by _prepare_login()
    if not getattr(args, "wait", False):
        # Step 2 (default): the background downloader does the work.
        if args.parallel > 1:
            print("Note: --parallel only applies with --wait; background downloads "
                  "use download threads 1 and 2.", file=sys.stderr)
        tasks = _build_tasks(
            tracks, yt.library_root, args.format, artist_map=artist_map,
            album_map=album_map, track_number_map=track_number_map,
            track_total=album_track_total, skip_existing=args.skip_existing,
            keep_video=args.video, cookie_source=cookie_source,
            verify_sidecar=bool(_acoustid_api_key()),
        )
        return _queue_download(
            tasks, kind, album_track_total if kind == "album" else None,
            yes=bool(getattr(args, "yes", False)), use_json=use_json)

    print(
        f"Downloading {len(tracks)} track(s) into {yt.library_root} "
        f"(format={args.format}, parallel={args.parallel}) ...",
        file=sys.stderr,
    )
    # Step 2 (--wait): download here. Each option comes straight from the command line.
    outcomes = download_tracks(
        tracks, yt.library_root, args.format,
        artist_map=artist_map, album_map=album_map,
        track_number_map=track_number_map, track_total=album_track_total,
        parallel=args.parallel, skip_existing=args.skip_existing,
        keep_video=args.video,
        cookie_source=cookie_source,
        library=yt.library, verify_sidecar=bool(_acoustid_api_key()),
        show_progress=not getattr(args, "quiet", False),
        assume_yes=bool(getattr(args, "yes", False)),
    )
    ok = sum(1 for _u, success, _m in outcomes if success)
    failed = [(u, m) for u, success, m in outcomes if not success]
    if use_json:
        _print_json({
            "outdir": str(yt.library_root), "format": args.format,
            "requested": len(tracks), "succeeded": ok,
            "failed": [{"url": _clamp_text(u, 500),
                        "error": _clamp_text(m, 500)} for u, m in failed],
        })
    else:
        print(f"Done: {ok}/{len(tracks)} succeeded.")
        for u, m in failed:
            print(f"  FAILED  {_clamp_text(u, 200)}  ({_clamp_text(m, 200)})",
                  file=sys.stderr)
    return 0 if not failed else 1


def _queue_download(tasks: list[TrackTask], kind: str, expected: Optional[int], *,
                    yes: bool, use_json: bool) -> int:
    """Hand a download to the background downloader and say where its tracks went.

    mode "park" lets a track that needs your answer wait on thread 3;
    mode "yes" (--yes) never asks and never parks.
    Called by: _cmd_download().
    """
    reply = _dl_request({
        "op": "add", "kind": kind, "mode": "yes" if yes else "park",
        "expected": expected, "tasks": [asdict(task) for task in tasks],
    }, start=True)
    if reply is None:
        raise YTMusicWrapperError(
            "The background downloader could not be started. Run the same "
            "command with --wait to download in this window."
        )
    if not reply.get("ok"):
        raise YTMusicWrapperError(
            f"The background downloader refused the download: "
            f"{_clamp_text(str(reply.get('error')), 200)}"
        )
    if tasks:                                  # the downloader now owns an opened login
        _hand_over_unlocked(tasks[0].cookie_source)
    if use_json:
        _print_json(reply)
        return 0
    parts = [f"{count} on download thread {number}"
             for number, count in enumerate(reply.get("placed") or [], start=1) if count]
    if reply.get("held"):
        parts.append(f"{reply['held']} waiting for a free spot")
    print(f"Queued job {reply.get('job')}: {reply.get('tracks')} track(s): "
          + ", ".join(parts) + ".")
    if reply.get("album_check"):
        print("  " + _clamp_text(str(reply["album_check"]), 300))
    print(f"Follow it with: {PROG} download --status")
    return 0


def _describe_question(q: dict[str, Any]) -> str:
    """One plain sentence about a waiting question, for `download --status`.

    Called by: _cmd_download_status(), _ask_waiting_questions().
    """
    title = _clamp_text(q.get("title") or "(untitled)", 120)
    raw_detail = q.get("detail")
    detail = raw_detail if isinstance(raw_detail, dict) else {}
    if q.get("kind") == "failed":
        return (f'"{title}": the answer you saved for questions like this did not work '
                f'({_clamp_text(detail.get("error") or "unknown error", 200)}).')
    if q.get("manual"):
        title += " (a saved answer did not work here; it waits for your own answer)"
    if q.get("kind") == "exists":
        return f'"{title}" is already in your library ({_clamp_text(detail.get("path") or "", 200)}).'
    if q.get("kind") == "login":
        reason = _clamp_text(detail.get("reason") or "YouTube wants a sign-in", 200)
        note = _clamp_text(detail.get("note") or "", 200)
        return (f'"{title}" was not downloaded: {reason}. '
                + (note + " " if note else "")
                + f"Retrying uses your {_COOKIE_FALLBACK_BROWSER} login.")
    return (f'"{title}": AcoustID names different tags than YouTube Music '
            f'(artist "{_clamp_text(detail.get("artist") or "", 120)}", '
            f'album "{_clamp_text(detail.get("album") or "", 120)}", '
            f'title "{_clamp_text(detail.get("title") or "", 120)}").')


def _ask_waiting_questions() -> None:
    """Ask the waiting questions one after another in this terminal and send each answer.

    Before EACH question the downloader is asked again what is waiting, so
      - questions that came up while you were answering (tracks later in the
        queue) are asked too, one after another;
      - a question your saved answer already covers is never asked;
      - Enter leaves a question for later (not asked again this time).
    After each answer you may SAVE it for every question about the same
    problem (_question_signature). Five wrong answers in a row, or the end
    of the input, stop the asking.
    Called by: _cmd_download_status().
    """
    invalid, asked = 0, 0
    later: set[Any] = set()                    # questions you left for later this time
    while True:
        status = _dl_request({"op": "status"}, start=False)
        if status is None:
            print("(the background downloader has stopped)", file=sys.stderr)
            return
        q = next((q for q in status.get("questions") or []
                  if isinstance(q, dict) and not q.get("answered") and not q.get("covered")
                  and q.get("id") not in later and isinstance(q.get("kind"), str)
                  and q["kind"] in _QUESTION_CHOICES), None)
        if q is None:
            if asked:
                print("\nNo more questions waiting.")
            return
        choices = _QUESTION_CHOICES[q["kind"]]
        numbers = tuple(str(i) for i in range(1, len(choices) + 1))
        print("\n" + "=" * 60)
        print("A DOWNLOAD NEEDS YOUR ANSWER")
        print("=" * 60)
        print(_describe_question(q))
        for number, (_key, label) in zip(numbers, choices):
            print(f"  [{number}] {label}")
        while True:
            try:
                raw = input(f"Choice [{'/'.join(numbers)}, or Enter to decide later]: ")
            except EOFError:
                print("(no input; leaving the rest for later)", file=sys.stderr)
                return
            if raw == "":
                later.add(q.get("id"))
                break
            choice = _validate_prompt_input(raw, numbers)
            if choice is None:
                invalid += 1
                if invalid >= _MAX_PROMPT_INVALID:
                    print("(too many invalid answers; leaving the rest for later)", file=sys.stderr)
                    return
                print(f"Please enter {', '.join(numbers)}, or press Enter.")
                continue
            invalid, asked = 0, asked + 1
            apply_all = False
            if isinstance(q.get("same_as"), str):
                try:
                    more = input("Use this answer for every question with the same problem, "
                                 "now and later in this session? [y/N]: ")
                except EOFError:
                    more = ""
                apply_all = more.strip().lower() in ("y", "yes")
            reply = _dl_request({"op": "answer", "id": q.get("id"),
                                 "choice": choices[int(choice) - 1][0],
                                 "apply_all": apply_all}, start=False)
            error = str((reply or {}).get("error") or "the downloader is gone")
            if reply is not None and reply.get("ok"):
                print("Answered and saved: questions with the same problem are answered for you."
                      if reply.get("saved") else "Answered. Download thread 3 will carry it out.")
            elif "already answered" in error:
                print("(already answered by your saved answer)")
            else:
                print("That answer was not recorded: " + _clamp_text(error, 200), file=sys.stderr)
            break


# Common yt-dlp troubles, in plain words: (text found in the error, plain name).
# Matching ones are grouped together in `download --status`.
_PLAIN_ERRORS: tuple[tuple[str, str], ...] = (
    ("name resolution", "no internet connection (YouTube's address could not be looked up)"),
    ("failed to resolve", "no internet connection (YouTube's address could not be looked up)"),
    ("network is unreachable", "no internet connection"),
    ("timed out", "the connection timed out"),
    ("connection refused", "the connection was refused"),
    ("connection reset", "the connection was cut off"),
    ("http error 403", "YouTube refused the download (403)"),
    ("removed by the uploader", "the video was removed"),
    ("private video", "the video is private"),
    ("video unavailable", "the video is unavailable"),
)


def _short_error(message: str) -> str:
    """A short, plain reason for a failure, so tracks with the same problem group together.

    The "ERROR: [youtube] <video id>:" start of a yt-dlp message is dropped,
    common problems get a plain name (_PLAIN_ERRORS), anything else is cut
    to 90 characters.
    Called by: _print_recent_jobs().
    """
    text = _clamp_text(message, 500)
    text = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*)?([A-Za-z0-9_-]{11}:\s*)?", "", text)
    low = text.lower()
    for needle, plain in _PLAIN_ERRORS:
        if needle in low:
            return plain
    return text[:90] + ("..." if len(text) > 90 else "")


def _print_recent_jobs(reports: list[dict[str, Any]], limit: int = 3) -> None:
    """Print the newest `limit` job reports, short: one line per job, failures grouped by reason.

    Each reason is printed once, with how many tracks it hit and up to two
    titles. Everything else (older jobs, full error texts) is in
    `download --status --json`.
    Called by: _cmd_download_status().
    """
    print("\nRecent jobs:")
    hidden = len(reports) > limit
    for r in reports[-limit:]:
        parts = [f"{r['ok']} of {r['tracks']} ok" if r["tracks"] else f"{r['ok']} ok"]
        if r["failed"]:
            parts.append(f"{len(r['failed'])} failed")
        if r["parked"] > 0:
            parts.append(f"{r['parked']} waiting for an answer")
        if r["answered"] or r["auto"]:
            parts.append(f"{r['answered'] + r['auto']} question(s) answered"
                         + (f" ({r['auto']} by a saved answer)" if r["auto"] else ""))
        print(f"  Job {r['job']} ({r['label'] or 'download'}): " + ", ".join(parts))
        for note in r["notes"][:2]:
            print(f"    {note}")
        groups: dict[str, list[str]] = {}
        for f in r["failed"]:
            groups.setdefault(_short_error(f["error"]), []).append(f["title"])
        for reason, titles in list(groups.items())[:3]:
            examples = ", ".join(f'"{title}"' for title in titles[:2])
            more = f" and {len(titles) - 2} more" if len(titles) > 2 else ""
            print(f"    {len(titles)} failed: {reason} ({examples}{more})")
        hidden = hidden or len(groups) > 3
    if hidden:
        print(f"  (older jobs and the full error texts: {PROG} --json download --status)")


def _cmd_download_status(use_json: bool) -> int:
    """`download --status`: a short summary of the threads, questions and recent jobs.

    In a terminal it then asks the waiting questions one after another
    (_ask_waiting_questions). If the downloader is gone but the banner file
    is still there (a crash), it removes the banner. --json prints everything.
    Called by: _cmd_download().
    """
    reply = _dl_request({"op": "status"}, start=False)
    reports = _load_reports()
    if reply is None and _notice_active("questions"):
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("questions", False)
    if use_json:
        _print_json({"running": reply is not None,
                     "status": ({k: v for k, v in reply.items() if k != "ok"} if reply else None),
                     "reports": reports})
        return 0
    waiting: list[dict[str, Any]] = []
    if reply is None:
        print("The background downloader is not running, so nothing is queued.")
    else:
        print("Background downloader: running")
        for thread in reply.get("threads") or []:
            running = thread.get("running")
            state = f'downloading "{_clamp_text(str(running), 120)}"' if running else "idle"
            print(f"  Download thread {thread.get('thread')}: {state}; "
                  f"{thread.get('waiting', 0)} track(s) waiting")
        questions = [q for q in reply.get("questions") or [] if isinstance(q, dict)]
        waiting = [q for q in questions if not q.get("answered") and not q.get("covered")]
        queued = len(questions) - len(waiting)
        print(f"  Download thread 3: {len(waiting)} question(s) waiting for your answer"
              + (f"; {queued} answered and queued" if queued else ""))
        if reply.get("held"):
            print(f"  {reply['held']} track(s) waiting for a free spot")
        for rule in reply.get("saved_answers") or []:
            if isinstance(rule, dict):
                print(f"  Saved answer: {_clamp_text(str(rule.get('answer')), 20)} for every "
                      f"\"{_clamp_text(str(rule.get('same_as')), 140)}\" question")
        for job in reply.get("jobs") or []:
            print(f"  Job {job.get('id')} ({_clamp_text(str(job.get('kind')), 20)}): "
                  f"{job.get('done')} of {job.get('total')} tracks finished"
                  + (f", {job.get('parked')} waiting for an answer" if job.get("parked") else ""))
    if reports:
        _print_recent_jobs(reports)
    if waiting:
        if sys.stdin.isatty():
            _ask_waiting_questions()
        else:
            print("\nQuestions waiting (run this in a terminal to answer them):")
            for q in waiting:
                print(f"  [{q.get('id')}] {_describe_question(q)}")
    return 0


def _cmd_download_stop(use_json: bool) -> int:
    """`download --stop`: end the background downloader.

    Tracks not started yet and unanswered questions are dropped; a track
    being downloaded right now is allowed to finish.
    Called by: _cmd_download().
    """
    reply = _dl_request({"op": "stop"}, start=False)
    if use_json:
        _print_json({"running": reply is not None, "reply": reply})
        return 0
    if reply is None:
        print("The background downloader is not running.")
        return 0
    print(f"Stopping. Dropped {reply.get('discarded_tracks', 0)} track(s) that had not "
          f"started and {reply.get('discarded_questions', 0)} waiting question(s); "
          "tracks being downloaded right now will finish first.")
    return 0


# (13.0.0: moved here from section 13. Argparse plumbing, so that no module has to
# import from a module above it.)
def _print_json(data: Any) -> None:
    """Print data as JSON, escaping invisible characters.

    Called by: 6 functions, e.g. _cmd_download(), _cmd_pause(),
    _cmd_queue().
    """
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    print(_JSON_UNSAFE_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", text))
