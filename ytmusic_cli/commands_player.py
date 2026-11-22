"""ytmusic_cli/commands_player.py: commands that control the running player (section 14).

`skip` and `pause`, plus two small output helpers used by other commands
(_print_partial_matches, _print_json).
"""


import argparse
import json
import sys
from typing import Any, Optional

from .constants import _JSON_UNSAFE_RE, PROG, YTMusicWrapperError
from .hardening import _clamp_text
from .storage import _clear_last_socket
from .mpv_cleanup import _remove_socket_dir
from .ytmusic_api import YouTubeMusic
from .ui import get_ui
from .playback import MpvSession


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


# (13.0.0: moved here from section 13. Argparse plumbing, so that no module has to
# import from a module above it.)
def _print_json(data: Any) -> None:
    """Print data as JSON, escaping invisible characters.

    Called by: 6 functions, e.g. _cmd_download(), _cmd_pause(),
    _cmd_queue().
    """
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    print(_JSON_UNSAFE_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", text))
