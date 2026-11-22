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
    logins        mpv_login() (used by play_result and start_queue)
    talking to    get_ui(), set_ui(), TerminalUI (see ui.py)
    the user

Rules for every function here:
- It may be slow (network, mpv), so a window calls it from a worker
  thread, never from the thread that draws the window.
- It raises YTMusicWrapperError for an expected problem, with a message
  meant for the user; anything else is a bug.
- Messages and questions go through get_ui(), never print() or input().
"""

import contextlib
import os
from pathlib import Path
from typing import Iterator, Optional

from .constants import __version__, _DEFAULT_LIBRARY, YTMusicWrapperError
from .hardening import _validate_mpv_ytdl_options, _ytdlp_isolated
from .download import _check_ytdlp_version
from .models import QueueEntry, SearchResult
from .secret_files import sanitize_and_validate_auth_path
from .storage import library_root_from_arg, PersistentQueue
from .mpv_cleanup import _reap_orphan_mpv
from .ui import TerminalUI, get_ui, set_ui
from .ytmusic_api import YouTubeMusic
from .keyring_logins import _delete_unlocked_copies
from .signin import _resolve_login
from .commands_player import (
    PlayerStatus, PlayOutcome, play_kept_alive, playable_target, player_back, player_pause,
    player_quit, player_skip, player_status,
)
from .commands_queue import (
    QueueAddResult, QueueClearResult, QueueRemoveResult, QueueStartResult, QueueState,
    queue_add, queue_clear, queue_remove, queue_start, queue_state,
)

__all__ = [
    "__version__", "YTMusicWrapperError", "SearchResult", "QueueEntry", "YouTubeMusic",
    "TerminalUI", "get_ui", "set_ui",
    "startup", "make_client", "library_root", "search", "did_you_mean",
    "play_result", "PlayOutcome", "mpv_login",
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


@contextlib.contextmanager
def mpv_login() -> Iterator[None]:
    """Give a NEW mpv your saved login, and remove the opened copy as soon as mpv has its own.

    mpv fixes its login when it starts (it copies the login into its own
    private folder), so this only matters when no mpv is running yet. A
    saved keyring login is opened with its password, asked through the
    user interface; the opened copy is deleted when the block ends, not
    when the program ends. A login you set yourself in MPV_YTDL_COOKIES
    wins, as on the command line. Not here (yet): the "sign in now?" offer.
    Called by: play_result(), start_queue().
    """
    if player_status(details=False).running:
        yield
        return
    yours = os.environ.get("MPV_YTDL_COOKIES")
    text = _resolve_login("mpv", yours or None, may_offer=False)
    if text:
        os.environ["MPV_YTDL_COOKIES"] = text
    try:
        yield
    finally:
        if yours is None:
            os.environ.pop("MPV_YTDL_COOKIES", None)
        else:
            os.environ["MPV_YTDL_COOKIES"] = yours
        _delete_unlocked_copies()


def play_result(yt: YouTubeMusic, result: SearchResult, *, video: bool = False) -> PlayOutcome:
    """Play one search result in the kept-alive mpv (a downloaded copy wins over the stream).

    Albums and artists cannot be played this way (YTMusicWrapperError):
    add them to the queue instead. Another track already playing means the
    new one is queued after it (outcome "queued").
    Called by: the window's Play button.
    """
    target, _local = playable_target(yt, result, f"'{result.title}'")
    with mpv_login():
        return play_kept_alive(target, video=video)


def start_queue(root: Path, start: int = 1, *, video: bool = False) -> QueueStartResult:
    """Play the stored queue in the kept-alive mpv from entry `start` (1-based).

    Raises YTMusicWrapperError when the queue is empty.
    Called by: the window's "Play queue".
    """
    with mpv_login():
        return queue_start(root, start=start, video=video)
