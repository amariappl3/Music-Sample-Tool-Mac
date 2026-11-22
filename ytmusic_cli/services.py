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
                  login (or, with none, "sign in now?") only after a
                  sign-in error (commands_player)
    downloads     start_download(...), download_status(), DownloadStatus,
    (14.0.1)      DownloadQuestion, answer_download_question(...),
                  stop_downloader(): the background downloader, as the
                  `download` command and `download --status` use it
    login         login_overview(), login_choices(), login_use(...),
    settings      login_signin(), login_logout(...), login_keep(...),
    (14.0.1)      login_keep_test(), login_user_browsers(...),
                  login_set_auth_file(...): what the `cookies` command does
    talking to    get_ui(), set_ui(), TerminalUI (see ui.py)
    the user

Rules for every function here:
- It may be slow (network, mpv), so a window calls it from a worker
  thread, never from the thread that draws the window.
- It raises YTMusicWrapperError for an expected problem, with a message
  meant for the user; anything else is a bug.
- Messages and questions go through get_ui(), never print() or input().
"""

import argparse
import contextlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .constants import (
    __version__, _DEFAULT_LIBRARY, _MAX_INPUT, AUDIO_FORMATS, DOWNLOAD_KINDS, YTMusicWrapperError,
)
from .hardening import _clamp_text, _validate_mpv_ytdl_options, _ytdlp_isolated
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
from .cookie_files import (
    _contexts_for, _keyring_names, _load_cookie_config, _saved_auth_file, _store_auth_file,
    _store_cookie_default,
)
from .keyring_logins import _keep_saved_login_enabled
from .signin import _resolve_login, _user_browsers_allowed
from .cookies_command import (
    _cookies_keep, _cookies_login, _cookies_logout, _cookies_status_lines, _cookies_user_browsers,
    _keep_self_test, _login_options,
)
from .downloader_client import _dl_request, _load_reports, _QUESTION_CHOICES
from .downloader_state import _notice_active, _notice_set
from .download import _build_tasks
from .secret_files import _acoustid_api_key
from .commands_download import (
    _collect_download, _describe_question, _login_offered, _queued_lines, _recent_job_lines,
    _send_answer, _send_download, _status_lines, _stop_message, _waiting_questions,
)

__all__ = [
    "__version__", "YTMusicWrapperError", "SearchResult", "QueueEntry", "YouTubeMusic",
    "TerminalUI", "get_ui", "set_ui",
    "startup", "make_client", "library_root", "search", "did_you_mean",
    "play_result", "PlayOutcome",
    "PlayerStatus", "player_status", "player_skip", "player_back", "player_pause", "player_quit",
    "QueueAddResult", "QueueState", "QueueRemoveResult", "QueueClearResult", "QueueStartResult",
    "queue_add", "queue_state", "queue_remove", "queue_clear", "start_queue",
    "DownloadQuestion", "DownloadStatus", "start_download", "download_status",
    "answer_download_question", "stop_downloader",
    "LoginSettings", "login_settings", "login_overview", "login_choices", "login_use", "login_signin", "login_logout",
    "login_keep", "login_keep_test", "login_user_browsers", "login_set_auth_file",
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


# ---- downloads: the window's Downloads tab (14.0.1) -----------------------
# The window always uses the background downloader (never --wait): a track
# that needs your answer waits on download thread 3, and the Downloads tab
# lists those questions for you to answer, as `download --status` does.

@dataclass
class DownloadQuestion:
    """One question the background downloader is waiting for you to answer.

        id        the downloader's number for it (sent back with the answer)
        kind      "exists", "login", "tags" or "failed"
        text      one plain sentence about it (_describe_question)
        choices   (answer word, label) for each answer offered
        can_save  True when the answer may be saved for every question
                  with the same problem
        raw       the downloader's own record (needed to send the answer)
    """
    id: Any
    kind: str
    text: str
    choices: list[tuple[str, str]]
    can_save: bool
    raw: dict[str, Any] = field(repr=False)


@dataclass
class DownloadStatus:
    """What `download --status` shows, as data for the window.

        running    the background downloader is running
        summary    the status lines (threads, questions, saved answers, jobs)
        recent     the newest job reports ([] when there are none)
        questions  the questions waiting for your answer
    """
    running: bool
    summary: list[str]
    recent: list[str]
    questions: list[DownloadQuestion]


def start_download(yt: YouTubeMusic, target: str, kind: str = "song", *,
                   audio_format: str = "m4a", index: int = 1, limit: int = 100) -> list[str]:
    """Queue a song, album or playlist with the background downloader; return what to say.

        target        a link or ID, or (for a song) search words
        kind          "song", "album" or "playlist"
        audio_format  "m4a", "opus", "mp3" or "best"
    The same steps as `download`: the track list (_collect_download; an
    album is looked up signed out first, and missing tracks are filled the
    way you choose in a dialog), then the queue. Anonymous first: only a
    "use once" sign-in is used from the start; your saved login is offered
    only after a sign-in error, as a waiting question. Tracks already in
    your library wait as a question too.
    Called by: the window's Downloads tab.
    """
    target = _clamp_text(target, _MAX_INPUT).strip()
    if not target:
        raise YTMusicWrapperError("Type a link, an ID, or (for a song) what to search for.")
    if kind not in DOWNLOAD_KINDS:
        raise YTMusicWrapperError(f"Choose one of: {', '.join(DOWNLOAD_KINDS)}.")
    if audio_format not in AUDIO_FORMATS:
        raise YTMusicWrapperError(f"Choose a format from: {', '.join(AUDIO_FORMATS)}.")
    yt, plan = _collect_download(yt, target, kind, index=index, limit=limit,
                                 interactive=get_ui().interactive())
    if not plan.tracks:
        raise YTMusicWrapperError(f"{kind.capitalize()} has no playable tracks.")
    tasks = _build_tasks(
        plan.tracks, yt.library_root, audio_format, artist_map=plan.artist_map,
        album_map=plan.album_map, track_number_map=plan.track_number_map,
        track_total=plan.track_total, skip_existing=True,
        cookie_source=_resolve_login("download", None),
        verify_sidecar=bool(_acoustid_api_key()))
    reply = _send_download(tasks, kind, plan.track_total if kind == "album" else None, yes=False)
    return _queued_lines(reply)


def download_status() -> DownloadStatus:
    """The background downloader's state, recent jobs and waiting questions. Never starts it.

    If it is not running but its "questions waiting" banner is still set
    (it crashed), the banner is removed, as `download --status` does.
    Called by: the window's Downloads tab, on a timer.
    """
    reply = _dl_request({"op": "status"}, start=False)
    if reply is None and _notice_active("questions"):
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("questions", False)
    questions: list[DownloadQuestion] = []
    for q in _waiting_questions(reply):
        kind = q.get("kind")
        if not isinstance(kind, str) or kind not in _QUESTION_CHOICES:
            continue
        choices = [(key, f"Retry with {_login_offered()[0]}" if key == "login" else label)
                   for key, label in _QUESTION_CHOICES[kind]]
        questions.append(DownloadQuestion(q.get("id"), kind, _describe_question(q), choices,
                                          isinstance(q.get("same_as"), str), q))
    reports = _load_reports()
    return DownloadStatus(reply is not None, _status_lines(reply),
                          _recent_job_lines(reports) if reports else [], questions)


def answer_download_question(question: DownloadQuestion, key: str,
                             apply_all: bool = False) -> tuple[bool, str]:
    """Send your answer to a waiting question. Returns (recorded, what to say).

    `key` must be one of question.choices. "Retry with your saved login"
    opens it here (its password is asked in a dialog) and sends only the
    opened copy. `apply_all` saves the answer for every question with the
    same problem (only where question.can_save).
    Called by: the window's Downloads tab.
    """
    if key not in {word for word, _label in question.choices}:
        raise YTMusicWrapperError("That is not one of the answers offered.")
    outcome, message = _send_answer(question.raw, key, apply_all and question.can_save)
    return outcome == "ok", message


def stop_downloader() -> str:
    """Stop the background downloader (a track being downloaded finishes first); return what to say.

    Called by: the window's Downloads tab.
    """
    return _stop_message(_dl_request({"op": "stop"}, start=False))


# ---- login settings: the window's Logins tab (14.0.1) ---------------------
# The same actions as the `cookies` command. Their messages go through
# get_ui(), so the window shows them in its log; questions (a password, the
# browser to use, what to do with a new login) become dialogs.

@dataclass
class LoginSettings:
    """The login settings the window's Logins tab shows as checkboxes and lists.

        keep           gpg-agent holds a saved login's password for 15 minutes
        user_browsers  sign-in browsers owned by you (not root) are allowed
        auth_file      the auth file for album lookups, or None
        saved_logins   the names of the logins saved in the keyring
    """
    keep: bool
    user_browsers: bool
    auth_file: Optional[str]
    saved_logins: list[str]


def login_settings() -> LoginSettings:
    """The current login settings (read from cookies.json; nothing is opened).

    Called by: the window's Logins tab.
    """
    return LoginSettings(_keep_saved_login_enabled(), _user_browsers_allowed(),
                         _saved_auth_file(), _keyring_names(_load_cookie_config()))


def login_overview() -> list[str]:
    """The lines of `cookies status`. Called by: the window's Logins tab."""
    return _cookies_status_lines()


def login_choices() -> list[tuple[str, str]]:
    """Every login you can choose as a default: (label, value), "none" first.

    Called by: the window's Logins tab.
    """
    return _login_options()


def login_use(value: str, use_for: str = "both") -> str:
    """Make `value` (from login_choices) the default for "download", "mpv" or "both"; return what to say.

    Anonymous first: a default is offered only after a sign-in error.
    Called by: the window's Logins tab.
    """
    if use_for not in ("download", "mpv", "both"):
        raise YTMusicWrapperError("Use it for download, mpv or both.")
    return _store_cookie_default(value, _contexts_for(use_for))


def login_signin() -> None:
    """Sign in with a browser (`cookies login`): pick a browser, sign in, then use once or save.

    The browser and the choices are asked in dialogs; a new password for
    a saved login too. Blocks until the sign-in browser is closed, so the
    window runs it on a background thread.
    Called by: the window's Logins tab.
    """
    _cookies_login(argparse.Namespace())


def login_logout(name: Optional[str] = None, *, everything: bool = False) -> None:
    """Delete one saved login (`name`), or with `everything` every login this tool keeps.

    Ask the user first: this does not ask again (`cookies logout --yes`).
    Called by: the window's Logins tab.
    """
    _cookies_logout(argparse.Namespace(name=name, all=everything, yes=True))


def login_keep(on: bool) -> None:
    """`cookies keep on|off`: let gpg-agent hold a saved login's password for 15 minutes, or not.

    Called by: the window's Logins tab.
    """
    _cookies_keep(argparse.Namespace(state="on" if on else "off"))


def login_keep_test() -> bool:
    """`cookies keep test`: run the self-test; its steps go to the log. True if all passed.

    Called by: the window's Logins tab.
    """
    return _keep_self_test() == 0


def login_user_browsers(on: bool) -> None:
    """`cookies user-browsers on|off`: allow sign-in browsers owned by you, not root (less safe).

    Called by: the window's Logins tab.
    """
    _cookies_user_browsers(argparse.Namespace(state="on" if on else "off"))


def login_set_auth_file(path: Optional[str]) -> str:
    """`cookies auth FILE|none`: save or forget the auth file for album lookups; return what to say.

    Called by: the window's Logins tab.
    """
    return _store_auth_file(path)
