"""ytmusic_cli/services.py: the shared core, everything a front end may call.

The command line (cli.py) and the window (ytmusic_gui) are two "front
ends" on the same program. This module is the window's only door into it:
it gathers the functions that do the work and return plain data, so the
window never has to know which module holds what.

    start-up      startup(outdir), make_client(...), library_root(outdir)
    searching     search(yt, words, kind, limit), did_you_mean(yt, words, kind)
    playing       play_result(yt, result), PlayOutcome
    the player    player_status(), player_skip(), player_back(),
                  player_pause(mode), player_quit(), PlayerStatus
    the queue     queue_add(...), queue_state(root), queue_remove(root, n),
                  queue_clear(root, all), start_queue(root, start), and their
                  result classes
    logins        anonymous first: play_result and start_queue open a login
                  only for a new mpv that streams, and offer your saved
                  login only after a sign-in error (commands_player)
    talking to    get_ui(), set_ui(), TerminalUI (see ui.py)
    the user

Rules for every function here:
- It may be slow (network, mpv), so a window calls it from a worker
  thread, never from the thread that draws the window.
- It raises YTMusicWrapperError for an expected problem, with a message
  meant for the user; anything else is a bug.
- Messages and questions go through get_ui(), never print() or input().
"""

import os
from pathlib import Path
from typing import Optional

from .constants import __version__, _DEFAULT_LIBRARY, YTMusicWrapperError
from .hardening import _validate_mpv_ytdl_options, _ytdlp_isolated
from .download import _check_ytdlp_version
from .models import QueueEntry, SearchResult
from .secret_files import sanitize_and_validate_auth_path
from .storage import library_root_from_arg, PersistentQueue
from .mpv_cleanup import _reap_orphan_mpv
from .ui import TerminalUI, get_ui, set_ui
from .ytmusic_api import YouTubeMusic
from .commands_player import (
    PlayerStatus, PlayOutcome, play_target, playable_target, player_back, player_pause,
    player_quit, player_skip, player_status,
)
from .commands_queue import (
    QueueAddResult, QueueClearResult, QueueRemoveResult, QueueStartResult, QueueState,
    queue_add, queue_clear, queue_remove, queue_state, start_queue_with_login,
)

__all__ = [
    "__version__", "YTMusicWrapperError", "SearchResult", "QueueEntry", "YouTubeMusic",
    "TerminalUI", "get_ui", "set_ui",
    "startup", "make_client", "library_root", "search", "did_you_mean",
    "play_result", "PlayOutcome",
    "PlayerStatus", "player_status", "player_skip", "player_back", "player_pause", "player_quit",
    "QueueAddResult", "QueueState", "QueueRemoveResult", "QueueClearResult", "QueueStartResult",
    "queue_add", "queue_state", "queue_remove", "queue_clear", "start_queue",
]


def startup(outdir: str = _DEFAULT_LIBRARY) -> None:
    """The preparation main() does before every command, for a front end that is not main().

    Checks the mpv/yt-dlp settings in your environment, keeps yt-dlp away
    from your own yt-dlp configuration, warns when yt-dlp is too old, stops
    mpv players lost by earlier runs, and forgets a queue session whose mpv
    is gone. Call once, at start.
    Called by: the window, when it opens.
    """
    _validate_mpv_ytdl_options()
    _ytdlp_isolated()
    _check_ytdlp_version()          # warns (through get_ui) when yt-dlp is too old
    _reap_orphan_mpv()
    PersistentQueue(library_root(outdir)).reconcile_on_startup()


def make_client(*, auth: Optional[str] = None, use_tracker: bool = True,
                outdir: str = _DEFAULT_LIBRARY) -> YouTubeMusic:
    """A YouTube Music client, checked the way the command line checks it.

        auth         a ytmusicapi auth file (browser.json), or None; refused
                     unless it is a private file in your home folder
        use_tracker  False is --no-tracker (see `help tracker`)
        outdir       the library folder (to find downloaded copies)

    Called by: the window, once at start.
    """
    checked = sanitize_and_validate_auth_path(auth) if auth else None
    return YouTubeMusic(auth=checked, use_tracker=use_tracker, library_root=outdir)


def library_root(outdir: str = _DEFAULT_LIBRARY) -> Path:
    """The library folder for `outdir` ("~" expanded, checked, created if needed).

    The queue file lives here, so every queue function takes this path.
    Called by: startup(), the window.
    """
    return library_root_from_arg(outdir)


def search(yt: YouTubeMusic, words: str, kind: Optional[str] = None,
           limit: int = 10) -> list[SearchResult]:
    """Search YouTube Music; [] when nothing is found.

    `kind` narrows it: "songs", "albums", "artists", "playlists", "videos"
    (None: everything). The words are cleaned and length-checked by
    YouTubeMusic.search, like on the command line.
    Called by: the window's search box.
    """
    return yt.search(words, kind=kind, limit=limit)


def did_you_mean(yt: YouTubeMusic, words: str, kind: Optional[str] = None,
                 limit: int = 5) -> list[SearchResult]:
    """The closest results to offer when a search found nothing ([] if none, or if the lookup fails).

    Called by: the window, after an empty search.
    """
    try:
        return yt.partial_matches(words, kind=kind, limit=limit)
    except YTMusicWrapperError:
        return []


def _your_mpv_login() -> Optional[str]:
    """MPV_YTDL_COOKIES if you set it yourself before starting the window, else None.

    The window has no --cookies option; this is its only "explicit" login.
    Called by: play_result(), start_queue().
    """
    return os.environ.get("MPV_YTDL_COOKIES") or None


def play_result(yt: YouTubeMusic, result: SearchResult, *, video: bool = False) -> PlayOutcome:
    """Play one search result in the kept-alive mpv (a downloaded copy wins over the stream).

    Albums and artists cannot be played this way (YTMusicWrapperError):
    add them to the queue instead. Another track already playing means the
    new one is queued after it (outcome "queued"). Logins as on the command
    line (play_target): none for a local file or a running player; your
    saved login only after a sign-in error, if you say yes in a dialog
    (with no saved login: "sign in now?" there instead).
    Called by: the window's Play button.
    """
    target, _local = playable_target(yt, result, f"'{result.title}'")
    return play_target(target, video=video, explicit=_your_mpv_login(), may_offer=True)


def start_queue(root: Path, start: int = 1, *, video: bool = False) -> QueueStartResult:
    """Play the stored queue in the kept-alive mpv from entry `start` (1-based).

    Raises YTMusicWrapperError when the queue is empty.
    Called by: the window's "Play queue".
    """
    return start_queue_with_login(root, start=start, video=video,
                                  explicit=_your_mpv_login(), may_offer=True)
