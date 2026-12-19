"""ytmusic_cli/commands_queue.py: the `queue` command (section 14).

Overview: Beginner Guide, chapter "ytmusic_cli/commands_queue.py".
"""


import argparse
import contextlib
import json
import os
import random
import signal
import socket
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .constants import (
    _ALBUM_BROWSE_PREFIX, _DEFAULT_LIBRARY, _MAX_INPUT, _PODCAST_BROWSE_PREFIX,
    PROG, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _trace, episode_video_id, extract_id, song_url,
)
from .models import QueueEntry
from .storage import (
    _clear_last_socket, library_root_from_arg, LibraryIndex, PersistentQueue,
)
from .mpv_cleanup import _remove_socket_dir
from .refusal_log import MAX_LOG_ENTRIES, age_text, plain_refusal, read_log, record
from .ytmusic_api import YouTubeMusic
from .playback import (
    _block_until_idle, _playback_failed_hint, _probe_stream_error, _wait_for_process_exit,
    MpvSession,
)
from .commands_album import _album_report, _complete_album
from .commands_player import (
    _episode_order, _login_after_sign_in_error, _mpv_login_env, _podcast_target, _print_json, _print_partial_matches,
    _stream_login, player_status,
)
from .ui import get_ui


# ============================================================================
# 14. COMMAND HANDLERS
# ============================================================================







def _playing_queue_index(entries: list[QueueEntry], root: Path) -> Optional[int]:
    """Which queue entry (0-based) is mpv playing now? None if unknown.

    Called by: queue_state(), _render_queue(), queue_insert_point().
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
        vid = LibraryIndex.shared(root).lookup_by_path(Path(path))
    if vid is None:
        return None
    if 0 <= pos < len(entries) and entries[pos].video_id == vid:
        return pos
    for i, e in enumerate(entries):
        if e.video_id == vid:
            return i
    return None


def queue_insert_point(root: Path) -> int:
    """Where (0-based) in the saved queue a track that should play right after the current one goes.

    Right after the entry mpv plays now; the front when nothing is playing or the track playing is not in
    the saved queue.
    Called by: commands_player._queue_place().
    """
    entries = PersistentQueue(root).entries()
    playing = _playing_queue_index(entries, root)
    return 0 if playing is None else playing + 1


_refusal_warned = False     # the "could not save the refusal log" warning is printed once per run


def _refused_tracks(root: Path, entries: list[QueueEntry],
                    playing_idx: Optional[int]) -> dict[str, str]:
    """Which queue entries had their stream link refused in the running mpv session, and why.

    Returns {video ID: one-sentence reason}. The launcher mpv uses records each refusal with the
    track's link (see refusal_log); mpv has already moved on to the next track, so nothing else
    says why a track was skipped. New refusals are also added to the saved log of the library
    folder, so they outlive the session. The track playing now is never marked: it was refused
    earlier and plays now (for example after yt-dlp was updated). A log that cannot be written
    is reported once on stderr, then only traced, because the window asks every few seconds.
    Called by: queue_state(), _render_queue().
    """
    global _refusal_warned
    session = MpvSession.reconnect()
    if session is None:
        return {}
    try:
        refusals = session.refusals()
    finally:
        session.close()
    if not refusals:
        return {}
    try:
        record(root, refusals)
    except YTMusicWrapperError as exc:
        _trace("_refused_tracks", f"refusal log not saved: {exc}")
        if not _refusal_warned:
            _refusal_warned = True
            print(f"Warning: the refusal log could not be saved: {_clamp_text(str(exc), 300)}",
                  file=sys.stderr)
    playing = entries[playing_idx].video_id if playing_idx is not None else None
    in_queue = {e.video_id for e in entries} - {playing}
    latest: dict[str, str] = {}
    for item in refusals:               # oldest first, so the newest reason wins
        if item["video_id"] in in_queue:
            latest[item["video_id"]] = plain_refusal(item["reason"])
    return latest


def _print_queue_list(entries: list[QueueEntry], playing_idx: Optional[int],
                      refused: Optional[dict[str, str]] = None) -> None:
    """Print the queue, marking the playing track with ">" and a refused track with its reason.

    `refused` maps a video ID to the one-sentence reason its stream link was refused (see
    _refused_tracks); mpv has skipped such a track, so the line says so.
    Called by: _queue_cmd_list(), _render_queue().
    """
    if not entries:
        print("Queue is empty.")
        return
    for i, e in enumerate(entries, 1):
        mark = ">" if playing_idx == i - 1 else " "
        note = f"  ({refused[e.video_id]})" if refused and e.video_id in refused else ""
        print(f"{mark}{i:>3}. {e.label()}  [{e.source or 'remote'}]{note}")
    print(f"{len(entries)} track(s)"
          + ("; '>' marks the track playing now." if playing_idx is not None else "."))


def _render_queue(queue: PersistentQueue, root: Path, use_json: bool) -> None:
    """Print the queue once, as text or JSON.

    Called by: _watch_queue().
    """
    entries = queue.entries()
    playing_idx = _playing_queue_index(entries, root)
    refused = _refused_tracks(root, entries, playing_idx)
    if use_json:
        _print_json({
            "playing": None if playing_idx is None else playing_idx + 1,
            "entries": [asdict(e) for e in entries],
            "refused": refused,
        })
    else:
        _print_queue_list(entries, playing_idx, refused)


def _read_mpv_lines(session: MpvSession) -> Optional[list[bytes]]:
    """Wait up to a second for mpv to speak; return the complete lines it sent.

    None means stop watching (no connection, or mpv closed it); an empty
    list means nothing arrived in time. A half line stays in the session's
    buffer for the next call.
    Called by: _watch_queue().
    """
    if session._sock is None:
        return None
    session._sock.settimeout(1.0)
    try:
        chunk = session._sock.recv(4096)
    except socket.timeout:
        return []
    if not chunk:
        return None
    session._rbuf.extend(chunk)
    lines: list[bytes] = []
    while b"\n" in session._rbuf:
        line, _, rest = bytes(session._rbuf).partition(b"\n")
        session._rbuf = bytearray(rest)
        lines.append(line)
    return lines


def _is_queue_change(line: bytes) -> bool:
    """True when one line from mpv reports a change of playlist-pos or playlist-count.

    Blank lines, text that is not JSON and other events are not changes.
    Called by: _watch_queue().
    """
    if not line.strip():
        return False
    try:
        msg = json.loads(line.decode("utf-8"))
    except ValueError:
        return False
    return (isinstance(msg, dict) and msg.get("event") == "property-change"
            and msg.get("name") in ("playlist-pos", "playlist-count"))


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

    _render_queue(queue, root, use_json)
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
                lines = _read_mpv_lines(session)
                if lines is None:
                    return 0
                for line in lines:
                    if _is_queue_change(line):
                        _render_queue(queue, root, use_json)
            except KeyboardInterrupt:
                if not use_json:
                    print("\nStopped watching.", file=sys.stderr)
                return 0
            except OSError:
                return 0
    finally:
        session.close()


def _resolve_queue_target(yt: YouTubeMusic, target: str, kind: str,
                          index: int, limit: int, *,
                          use_last: bool = False, refresh: bool = False,
                          from_cache: bool = False, album_fill: Optional[str] = None,
                          interactive: bool = False, order: Optional[str] = None) -> list[QueueEntry]:
    """Turn what the user typed into the QueueEntry list to add.

        kind "song"       an ID/link, or search and take result --index
        kind "album"      resolve_album_report() + _complete_album()
        kind "playlist"   resolve_playlist(), up to --limit tracks
        kind "podcast"    resolve_podcast(), up to --limit episodes; `order` (newest or oldest first) is asked when None
    Called by: queue_add().
    """
    entries: list[QueueEntry] = []
    if kind == "song":
        if _looks_like_id_or_url(target):
            vid = extract_id(target)
            if vid.startswith(_ALBUM_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is an album browse ID, not a song. Use --kind album."
                )
            if vid.startswith(_PODCAST_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is a podcast, not a song or an episode. Use --kind podcast."
                )
            target = episode_video_id(vid) or target                # an episode's browse ID: its video ID plays it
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
    if kind == "podcast":
        podcast = _podcast_target(yt, target, index, use_last=use_last, refresh=refresh, from_cache=from_cache)
        rows = yt.resolve_podcast(podcast, limit=limit, order=_episode_order(order, ask=interactive))
        what = "Podcast has no playable episodes."
    else:
        rows = yt.resolve_playlist(target, limit=limit)
        what = "Playlist has no playable tracks."
    for vid, playable, title, artist, album in rows:
        source = "local" if not playable.startswith(("http://", "https://")) else "remote"
        entries.append(QueueEntry(video_id=vid, title=title, artist=artist,
                                  album=album, target=playable, source=source))
    if not entries:
        raise YTMusicWrapperError(what)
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
    """The stored queue, which entry (0-based) mpv is playing now (or None), whether a shuffle can be undone,
    and the entries whose stream link was refused (video ID -> one-sentence reason; see _refused_tracks)."""
    entries: list[QueueEntry]
    playing_index: Optional[int]
    shuffle_saved: bool = False
    refused: dict[str, str] = field(default_factory=dict)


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
              from_cache: bool = False, album_fill: Optional[str] = None,
              order: Optional[str] = None, ask: bool = True) -> QueueAddResult:
    """Resolve `target` (search words, ID or link) and append its tracks to the queue, and to mpv.

    kind is "song", "album", "playlist" or "podcast"; index picks the search result;
    limit caps a playlist or the episodes of a podcast. An album with gaps may ask how to fill them
    (get_ui().choose) when the user interface can ask questions; a podcast asks which episodes go first
    ("newest" or "oldest") unless `order` says. `ask=False` (--json: a script reads the output) never asks.
    Called by: _queue_cmd_add(), the window's "Add to queue" (SearchPanel.add()).
    """
    target = _clamp_text(target or "", _MAX_INPUT).strip()
    if not target and not use_last and not from_cache:
        raise YTMusicWrapperError("queue add needs a TARGET, --use-last, or --from-cache.")
    new_entries = _resolve_queue_target(
        yt, target, kind, index, limit,
        use_last=use_last, refresh=refresh, from_cache=from_cache,
        album_fill=album_fill, interactive=ask and get_ui().interactive(), order=order,
    )
    total = PersistentQueue(root).add(new_entries)
    session = MpvSession.reconnect()
    appended_live = 0
    if session is not None:
        try:
            for entry in new_entries:
                session.append(entry.target)
                appended_live += 1
        except YTMusicWrapperError as exc:
            # mpv stopped answering part way: the tracks it already took stay counted (they ARE in its playlist).
            _trace("queue_add", f"mpv took {appended_live} of {len(new_entries)} track(s) before it failed: "
                                f"{type(exc).__name__}")
        finally:
            session.close()
    return QueueAddResult(new_entries, total, appended_live)


def queue_state(root: Path) -> QueueState:
    """The stored queue and the entry mpv plays now (None if none).

    Called by: _queue_cmd_list(), the window's queue list (refreshed every few seconds).
    """
    queue = PersistentQueue(root)
    entries = queue.entries()
    playing_idx = _playing_queue_index(entries, root)
    return QueueState(entries, playing_idx, queue.shuffle_saved(),
                      _refused_tracks(root, entries, playing_idx))


def queue_remove(root: Path, number: int, *, expected_video_id: Optional[str] = None) -> QueueRemoveResult:
    """Delete entry `number` (1-based) from the queue, and from mpv when the two are in step.

    mpv's entry is removed only when its playlist holds exactly the tracks
    of the queue as it was when this removed from it (same tracks, same
    order); a playlist of the same length in another order, or one a
    terminal changed, is left alone, because position N could be another
    track there. `expected_video_id`: the track the window showed as entry
    N; if the queue changed so N is another track, nothing is removed.
    Called by: _queue_cmd_remove(), the window's "Remove" (QueuePanel.remove_selected()).
    """
    queue = PersistentQueue(root)
    removed, ids_before = queue.remove(number, expected_video_id)
    synced = False
    session = MpvSession.reconnect()
    if session is not None:
        try:
            if [_target_video_id(t, root) for t in session.playlist_targets()] == ids_before:
                session.remove_index(number - 1)
                synced = True
        except YTMusicWrapperError as exc:
            _trace("queue_remove", f"mpv was not kept in sync: {exc}")
        finally:
            session.close()
    return QueueRemoveResult(removed, len(queue.entries()), synced)


def _target_video_id(target: str, root: Path) -> Optional[str]:
    """The video ID of a playlist target: from a link, else the library's record of a file.

    Called by: queue_shuffle(), queue_remove().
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
    now = list(range(len(order)))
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
    Called by: _queue_cmd_clear(), the window's "Clear" (QueuePanel.clear()).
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
                       the result then holds the open session. If starting fails or
                       is interrupted (Ctrl-C), that private mpv is ended here, not left playing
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
        # Only the entries whose target changed are updated, inside the lock: an entry another command
        # added (or removed) while the library was searched stays as it is.
        queue.refresh_targets([(old, new) for old, new in zip(entries, refreshed) if new is not old])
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
        if block:
            _end_private_mpv(session)       # Ctrl-C or an error: a private mpv nobody waits for must not go on playing
        else:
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
                       sign-in error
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
    try:
        retry = _login_after_sign_in_error(result.probe_msg, result.stderr_tail,
                                           explicit=explicit or text, may_offer=may_offer)
    except BaseException:
        if result.session is not None:      # Ctrl-C at "sign in now?": the private mpv started above is still running
            _end_private_mpv(result.session)
        raise
    if retry is None:
        return result
    if result.session is not None:
        _end_private_mpv(result.session)
    with _mpv_login_env(retry):
        result = queue_start(root, start=start, video=video, block=block,
                             cookies_given=not block)
    result.login_retry = True
    return result


def _end_private_mpv(session: MpvSession) -> None:
    """Quit a private (--no-keep-alive) mpv, make sure its process is gone, remove its folder.

    Called by: queue_start(), _queue_cmd_play(), start_queue_with_login().
    """
    sock_path = session._sock_path
    try:
        session.quit()
    except YTMusicWrapperError as exc:  # mpv may already be gone; it is closed next; traced, not hidden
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

    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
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
        order=getattr(args, "order", None), ask=not use_json,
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

    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
    """
    if getattr(args, "refusals", False):
        return _print_refusal_log(root, use_json)
    if getattr(args, "watch", False):
        return _watch_queue(args)
    state = queue_state(root)
    if use_json:
        _print_json({
            "playing": None if state.playing_index is None else state.playing_index + 1,
            "entries": [asdict(e) for e in state.entries],
            "refused": state.refused,
        })
        return 0
    _print_queue_list(state.entries, state.playing_index, state.refused)
    return 0


def _print_refusal_log(root: Path, use_json: bool) -> int:
    """`queue list --refusals`: print the saved log of refused stream links, newest last.

    Each line gives the age, the track's link and the guard's own reason (the technical wording
    that the queue list shortens). An empty log is a normal answer, not an error.
    Called by: _queue_cmd_list().
    """
    items = read_log(root)
    if use_json:
        _print_json({"refusals": items})
        return 0
    if not items:
        print("No refused stream links are on record.")
        return 0
    for item in items:
        link = item["url"] or "(link not recorded)"
        print(f"{age_text(item['time']):>12}  {link}\n{'':>14}{item['reason']}")
    print(f"{len(items)} refusal(s) on record (the newest {MAX_LOG_ENTRIES} are kept).")
    return 0


def _queue_cmd_remove(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue remove N`: delete entry N (also from mpv when the two are in step).

    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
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

    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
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
    ends the private mpv it started (also on Ctrl-C or an error).
    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
    """
    if not PersistentQueue(root).entries():
        print(
            "Queue is empty.\n"
            f"  Add tracks:  {PROG} queue add TARGET [--kind album]\n"
            f"  Or play once: {PROG} play QUERY",
            file=sys.stderr,
        )
        return 1
    block = not getattr(args, "keep_alive", True)
    started = start_queue_with_login(
        root, start=getattr(args, "start", 1), video=getattr(args, "video", False),
        no_clear=getattr(args, "no_clear", False), block=block,
        explicit=getattr(args, "mpv_explicit", None),
        may_offer=bool(getattr(args, "may_offer", False)),
        cookies_given=bool(getattr(args, "mpv_cookies", None)),
    )
    session = started.session
    try:
        if started.login_retry and not use_json:
            print("The player was started again with your saved login"
                  + ("." if block else f"; it keeps that login until it closes "
                                       f"(`{PROG} skip --quit`)."), file=sys.stderr)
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
        if session is not None and started.playing:
            _block_until_idle(session)
    finally:
        if session is not None:
            _end_private_mpv(session)       # on every way out: done, Ctrl-C, or an error while printing
    return 0


def _queue_cmd_shuffle(args: argparse.Namespace, root: Path, use_json: bool) -> int:
    """`queue shuffle [--undo]`: shuffle the queue, or put back the order from before.

    Called by: _cmd_queue (through the _QUEUE_COMMANDS table, by sub-command name).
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


_QUEUE_COMMANDS: dict[str, Callable[[argparse.Namespace, Path, bool], int]] = {
    "add": _queue_cmd_add,
    "list": _queue_cmd_list,
    "remove": _queue_cmd_remove,
    "clear": _queue_cmd_clear,
    "play": _queue_cmd_play,
    "sync": _queue_cmd_play,
    "shuffle": _queue_cmd_shuffle,
}
