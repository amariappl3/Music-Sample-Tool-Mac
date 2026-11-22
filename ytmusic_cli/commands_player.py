"""ytmusic_cli/commands_player.py: commands that control the running player (section 14).

`skip` and `pause`, plus two small output helpers used by other commands
(_print_partial_matches, _print_json).

The player itself is reached through small functions that return data
(player_status, player_skip, player_back, player_pause, player_quit). The
commands print what they return; the window (ytmusic_gui) shows it. Both
reach them through ytmusic_cli/services.py.
"""


import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .constants import _JSON_UNSAFE_RE, PROG, YTMusicWrapperError
from .hardening import _clamp_text, _is_valid_id, _trace, song_url
from .models import SearchResult
from .storage import _clear_last_socket
from .mpv_cleanup import _remove_socket_dir
from .ytmusic_api import YouTubeMusic
from .ui import get_ui
from .playback import MpvSession, _probe_stream_error


def _print_partial_matches(yt: YouTubeMusic, query: str, kind: Optional[str]) -> None:
    """Print "No results ... Did you mean:" with the closest matches.

    Called by: _cmd_download(), _resolve_queue_target(), main().
    """
    try:
        matches = yt.partial_matches(query, kind=kind, limit=5)
    except YTMusicWrapperError as exc:
        get_ui().say(f"No results. (Suggestion lookup failed: {_clamp_text(str(exc), 200)})", error=True)
        return
    if not matches:
        get_ui().say(f"No results for {query!r}.", error=True)
        return
    get_ui().say(f"No results for {query!r}. Did you mean:", error=True)
    for i, m in enumerate(matches, 1):
        get_ui().say(f"  {i}. {m}", error=True)


# ---- The player as data (used by the commands below and by the window) ----
# Each function connects to the kept-alive mpv, does one thing, closes the
# connection and returns plain data. None means "no kept-alive mpv is running".

@dataclass
class PlayerStatus:
    """What the kept-alive mpv is doing. Built by player_status().

    position is the 0-based playlist entry (-1: none); played and length
    are seconds (None when unknown, e.g. between tracks).
    """
    running: bool
    playing: bool = False
    paused: bool = False
    title: Optional[str] = None
    position: int = -1
    count: int = 0
    played: Optional[float] = None
    length: Optional[float] = None


def player_status(*, details: bool = True) -> PlayerStatus:
    """Whether a kept-alive mpv runs and, with `details`, what it plays.

    `details=False` only asks "is it playing?" (what `skip --status`
    needs). If mpv stops answering half-way, the details read so far are
    returned and the rest stay at their defaults (traced, not hidden).
    Called by: _cmd_skip(), the window's player bar (several times a second).
    """
    session = MpvSession.reconnect()
    if session is None:
        return PlayerStatus(running=False)
    try:
        status = PlayerStatus(running=True, playing=session.is_playing())
        if details:
            try:
                status.paused = session.paused()
                status.title = session.media_title()
                status.position = session.current_position()
                status.count = session.playlist_count()
                status.played, status.length = session.progress()
            except YTMusicWrapperError as exc:
                _trace("player_status", f"mpv stopped answering: {_clamp_text(str(exc), 120)}")
        return status
    finally:
        session.close()


def player_skip() -> Optional[bool]:
    """Go to the next track. True if it moved, False at the last track, None if no mpv runs.

    Called by: _cmd_skip(), the window's Next button.
    """
    session = MpvSession.reconnect()
    if session is None:
        return None
    try:
        return session.skip()
    finally:
        session.close()


def player_back() -> Optional[bool]:
    """Go to the previous track. True if it moved, False at the first, None if no mpv runs.

    Called by: the window's Previous button.
    """
    session = MpvSession.reconnect()
    if session is None:
        return None
    try:
        return session.back()
    finally:
        session.close()


def player_pause(mode: str = "toggle") -> Optional[bool]:
    """Pause or resume: mode "on", "off", "toggle" or "status" (change nothing).

    Returns True if paused afterwards, False if playing, None if no mpv runs.
    Called by: _cmd_pause(), the window's Play/Pause button.
    """
    if mode not in ("on", "off", "toggle", "status"):
        raise ValueError(f"unknown pause mode: {mode!r}")
    session = MpvSession.reconnect()
    if session is None:
        return None
    try:
        if mode == "status":
            return session.paused()
        if mode == "on":
            session.pause_on()
            return True
        if mode == "off":
            session.pause_off()
            return False
        was_paused = session.paused()
        (session.pause_off if was_paused else session.pause_on)()
        return not was_paused
    finally:
        session.close()


def player_quit() -> bool:
    """Close the kept-alive mpv and remove its folder. False if none was running.

    Called by: _cmd_skip(), the window's Stop button.
    """
    session = MpvSession.reconnect()
    if session is None:
        return False
    sock_path = session._sock_path
    try:
        session.quit()
    finally:
        session.close()
        _clear_last_socket()
        if sock_path is not None:
            _remove_socket_dir(sock_path)
    return True


# ---- Playing one track (used by `play` and by the window) ----------------

@dataclass
class PlayOutcome:
    """What happened when a track was handed to the kept-alive mpv. Built by play_kept_alive().

        outcome        "playing", "queued" (another track plays first) or "failed"
        session_state  "reused", "started" or "restarted" (mpv was gone or frozen)
        skipped        with skip_current: True/False = moved on or not;
                       None = nothing was playing before, so nothing to skip
        paused         True if the track was started paused
        stderr_tail, mpv_state, probe_msg   why it failed (outcome "failed" only)
    """
    outcome: str
    session_state: str
    skipped: Optional[bool] = None
    paused: bool = False
    stderr_tail: str = ""
    mpv_state: str = ""
    probe_msg: str = ""

    @property
    def playing(self) -> bool:
        """True unless mpv failed to play the track."""
        return self.outcome != "failed"


def playable_target(yt: YouTubeMusic, chosen: SearchResult,
                    label: str = "This result") -> tuple[str, Optional[Path]]:
    """What mpv should open for `chosen`: (target, local file or None).

    A downloaded copy in your library wins; otherwise the result's link,
    or a link built from a song/video ID. `label` names the result in
    errors ("Result #3"). Albums and artists cannot be streamed.
    Called by: main() (`play`), the window's Play button.
    """
    if chosen.type in ("album", "artist"):
        raise YTMusicWrapperError(f"{label} is an {chosen.type}, which mpv cannot stream "
                                  "directly. Add it to the queue instead, or pick a song.")
    local = yt.library_lookup(chosen.id)
    if local is not None:
        return str(local), local
    url = chosen.url
    if not url and chosen.type in ("song", "video") and _is_valid_id(chosen.id):
        url = song_url(chosen.id)
    if not url:
        raise YTMusicWrapperError(f"{label} has no playable URL.")
    return url, None


def play_kept_alive(target: str, *, video: bool = False, skip_current: bool = False,
                    pause_at_start: bool = False, cookies_given: bool = False) -> PlayOutcome:
    """Add `target` to the kept-alive mpv (starting it if needed) and check that it plays.

        video           show video (only when mpv has to be started)
        skip_current    then skip the track that was playing before
        pause_at_start  then pause it
        cookies_given   a login was chosen for this command (mpv keeps the
                        login it started with; a note says so)

    Notes about mpv itself go to the user interface (get_ui().say); the
    rest is in the returned PlayOutcome.
    Called by: main() (`play`), the window's Play button.
    """
    was_playing_before = False
    # For skip_current: note whether something was playing BEFORE the new track.
    if skip_current:
        before = MpvSession.reconnect()
        if before is not None:
            try:
                was_playing_before = before.is_playing()
            except YTMusicWrapperError:
                was_playing_before = False
            finally:
                before.close()
    session, session_state = MpvSession.refresh(audio_only=not video)
    if session_state == "restarted":
        get_ui().say("Note: the previous mpv session was gone or not "
                     "responding; started a fresh one.", error=True)
    elif session_state == "reused" and cookies_given:
        # The login is fixed when mpv starts, and play adds to the running mpv.
        get_ui().say("Note: --cookies applies when mpv starts. The running mpv "
                     "keeps the login it started with; to change it, run "
                     f"`{PROG} skip --quit` first.", error=True)
    try:
        result = PlayOutcome(outcome=session.append_and_verify(target),
                             session_state=session_state)
        if not result.playing:
            result.stderr_tail = session.stderr_tail()
            result.mpv_state = session.debug_state()
            result.probe_msg = _probe_stream_error(target)
        if pause_at_start and result.playing:
            time.sleep(0.3)
            session.pause_on()
            result.paused = True
        if skip_current and was_playing_before and result.playing:
            time.sleep(0.4)
            result.skipped = session.skip()
        return result
    finally:
        session.close()


# ---- The commands -------------------------------------------------------

def _cmd_skip(args: argparse.Namespace, use_json: bool) -> int:
    """The `skip` command. Returns the exit code (0 = ok, 1 = no session).

        --status   say whether a kept-alive mpv is running
        --quit     quit mpv and remove its folder
        (none)     go to the next track

    Called by: main().
    """
    if args.status:
        status = player_status(details=False)
        if not status.running:
            if use_json:
                _print_json({"running": False})
            else:
                print("No kept-alive mpv session is running.")
            return 1
        if use_json:
            _print_json({"running": True, "playing": status.playing})
        else:
            print("Kept-alive mpv session is running"
                  + (" and playing." if status.playing else " (idle)."))
        return 0
    if args.quit:
        if not player_quit():
            if use_json:
                _print_json({"closed": False, "reason": "no session"})
            else:
                print("No kept-alive mpv session to close.", file=sys.stderr)
            return 1
        if use_json:
            _print_json({"closed": True})
        else:
            print("Closed kept-alive mpv session.")
        return 0
    advanced = player_skip()
    if advanced is None:
        if use_json:
            _print_json({"skipped": False, "reason": "no session"})
        else:
            print(f"No kept-alive mpv session is running. Start one with "
                  f"`{PROG} queue play` first.", file=sys.stderr)
        return 1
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
    if getattr(args, "pause_status", False):
        mode = "status"
    elif getattr(args, "pause_on", False):
        mode = "on"
    elif getattr(args, "pause_off", False):
        mode = "off"
    else:
        mode = "toggle"
    paused = player_pause(mode)
    if paused is None:
        if use_json:
            _print_json({"paused": None, "reason": "no session"})
        else:
            print(f"No kept-alive mpv session is running. Start one with "
                  f"`{PROG} queue play` first.", file=sys.stderr)
        return 1
    if use_json:
        _print_json({"paused": paused})
    elif mode == "status":
        print("paused" if paused else "playing")
    else:
        print("Paused." if paused else "Resumed.")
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
