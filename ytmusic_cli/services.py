"""ytmusic_cli/services.py: the shared core, everything a front end may call.

Overview: Beginner Guide, chapter "ytmusic_cli/services.py".
"""

import argparse
import contextlib
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from . import updates
from .updates import UpdateError, UpdateStatus
from .constants import (
    __version__, _ALBUM_FILL_MODES, _DEFAULT_LIBRARY, _EPISODE_VIDEO_TYPE, _LATER_DEFAULT_HOURS, _MAX_INPUT, _MAX_LIMIT, _RAW_ID_RE, AUDIO_FORMATS,
    AUDIO_CHANNELS, AUDIO_QUALITIES, AUDIO_SAMPLE_RATES, DOWNLOAD_KINDS, EPISODE_ORDERS, YTMusicWrapperError,
    quality_problem,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _strip_control, _validate_mpv_ytdl_options, album_url, artist_url,
    extract_id, playlist_url, podcast_id, podcast_url, song_url,
)
from .tool_commands import _ytdlp_isolated
from .ytdlp_run import _check_ytdlp_version
from .models import QueueEntry, SearchResult
from .secret_files import sanitize_and_validate_auth_path
from .storage import LastSearch, library_root_from_arg, PersistentQueue
from .mpv_cleanup import _reap_orphan_mpv
from .ui import TerminalUI, get_ui, set_ui
from .ytmusic_api import YouTubeMusic
from .convert import (
    CONVERT_FORMATS, ConvertOptions, ConvertResult, FoundFiles, convert_file, convert_options, find_audio_files,
    replace_setting, store_replace,
)
from .commands_player import (
    _json_text, PlayerStatus, PlayOutcome, play_target, playable_target, queue_entry_for, player_back, player_pause,
    player_quit, player_seek, player_skip, player_status,
)
from .commands_queue import (
    QueueAddResult, QueueClearResult, QueueRemoveResult, QueueShuffleResult, QueueStartResult, QueueState,
    queue_add, queue_clear, queue_remove, queue_shuffle, queue_state, start_queue_with_login,
)
from .cookie_files import (
    _contexts_for, _cookie_folder, _legacy_profiles, _list_profiles, _parse_cookie_source, _keyring_names, _load_cookie_config, _saved_auth_file, _store_auth_file,
    _store_cookie_default, saved_download_format, saved_download_quality,
    store_download_format, store_download_quality,
)
from .keyring_logins import _keep_saved_login_enabled, _sweep_dead_owners
from .signin import _resolve_login, _user_browsers_allowed
from .cookies_command import (
    _cookies_encrypt_old, _cookies_folder, _cookies_import, _cookies_keep, _cookies_login, _cookies_logout,
    _cookies_remove, _cookies_status_lines, _cookies_user_browsers, _keep_self_test, _login_options,
)
from .help_text import _help_text, HELP_TOPICS
from .downloader_client import _dl_request, _load_reports, _QUESTION_CHOICES, question_choices
from .job_notes import read_job_log
from .downloader_state import _notice_active, _notice_set
from .download import _build_tasks
from . import playback as _playback
from .notes import Note, NoteChanged, NotesStore, link_kind, make_key, note_key
from .notes_bundle import BundleReport
from .tagging import _acoustid_ready
from .commands_download import (
    _collect_download, _defer_lines, _defer_request, _describe_question, _login_offered, _not_running_message,
    _queued_lines, _recent_job_lines, _run_later, _send_answer, _send_download, _status_lines, _stop_message,
    _waiting_questions,
)
from .later import describe_wait, later_clear, later_hours_problem, later_load
from . import gdrive_auth
from .commands_gdrive import _gdrive_status_lines, _mode_lines, _prepare_upload, _send_upload, _upload_summary

__all__ = [
    "__version__", "YTMusicWrapperError", "SearchResult", "QueueEntry", "YouTubeMusic",
    "TerminalUI", "get_ui", "set_ui",
    "startup", "make_client", "library_root", "search", "did_you_mean",
    "play_result", "PlayOutcome",
    "PlayerStatus", "player_status", "player_skip", "player_back", "player_pause", "player_seek",
    "player_quit", "in_library",
    "QueueAddResult", "QueueState", "QueueRemoveResult", "QueueClearResult", "QueueStartResult",
    "QueueShuffleResult",
    "queue_add", "queue_state", "queue_remove", "queue_clear", "queue_shuffle", "start_queue",
    "DownloadQuestion", "DownloadStatus", "start_download", "download_status",
    "answer_download_question", "stop_downloader",
    "SavedForLater", "saved_for_later", "save_for_later", "queue_saved_for_later", "clear_saved_for_later",
    "last_search", "LOOKUPS", "lookup", "suggest", "charts", "help_topics", "help_text",
    "Listing", "is_link", "open_link", "lookup_listing", "charts_listing", "LISTING_LOOKUPS",
    "download_format_default", "set_download_format_default", "download_quality_default",
    "set_download_quality_default", "AUDIO_QUALITIES", "quality_problem",
    "AUDIO_SAMPLE_RATES", "AUDIO_CHANNELS",
    "Note", "NoteChanged", "note_key_for", "note_key_for_listing", "note_get", "note_set",
    "BundleReport", "notes_copies_choice", "set_notes_copies", "notes_update_copies", "notes_export", "notes_import",
    "login_import", "login_folder", "login_remove_profile",
    "LoginSettings", "login_settings", "login_overview", "login_choices", "login_use", "login_signin", "login_logout",
    "login_keep", "login_keep_test", "login_user_browsers", "login_set_auth_file",
    "gdrive_status", "gdrive_login", "gdrive_logout", "gdrive_upload",
    "CopyForms", "copy_forms", "listing_item",
    "CONVERT_FORMATS", "ConvertOptions", "ConvertResult", "FoundFiles", "convert_file", "convert_options",
    "find_audio_files", "replace_setting", "store_replace",
    "check_updates", "apply_update", "UpdateStatus", "UpdateError",
]


def startup(outdir: str = _DEFAULT_LIBRARY) -> None:
    """The preparation main() does before every command, for a front end that is not main().

    Checks the mpv/yt-dlp settings in your environment, keeps yt-dlp away
    from your own yt-dlp configuration, warns when yt-dlp is too old, stops
    mpv players lost by earlier runs, deletes opened logins that a crashed
    run left behind (keyring_logins._sweep_dead_owners), and forgets a
    queue session whose mpv is gone. Call once, at start.
    Called by: the window, when it opens.
    """
    _validate_mpv_ytdl_options()
    _ytdlp_isolated()
    _check_ytdlp_version()
    _reap_orphan_mpv()
    _sweep_dead_owners()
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


def in_library(yt: YouTubeMusic, results: list[SearchResult]) -> set[str]:
    """The IDs of the songs and videos in `results` you have downloaded (their file is there).

    Only the library index and one file check per song are read (no
    network). A record whose file is gone is removed and said, as
    everywhere (LibraryIndex.lookup).
    Called by: the window's search results.
    """
    return {result.id for result in results
            if result.type in ("song", "video") and yt.library.lookup(result.id) is not None}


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


def _checked_login(login: Optional[str]) -> Optional[str]:
    """A login chosen in the window for one action (like --cookies), checked; None = anonymous first.

    The same check as --cookies on the command line (its shape only; a
    file is checked when it is used). "none" means: no login, and never ask.
    Called by: play_result(), start_queue(), start_download(), queue_saved_for_later().
    """
    if login is None:
        return None
    text = _strip_control(login).strip()
    _parse_cookie_source(text)
    return text


def play_result(yt: YouTubeMusic, result: SearchResult, *, video: bool = False,
                skip_current: bool = False, pause_at_start: bool = False,
                login: Optional[str] = None, add_to_queue: bool = True) -> PlayOutcome:
    """Play one search result in the kept-alive mpv (a downloaded copy wins over the stream).

        video           show video (only when mpv has to be started)   --video
        skip_current    then skip the track that was playing           --skip-current
        pause_at_start  start it paused                                --pause-at-start
        login           a login for this playback, or None             --cookies
        add_to_queue    also put it in the saved queue (default)       --no-queue turns it off
    The track goes right after the one playing (first when none is), in mpv and in the saved
    queue alike, once it plays; the outcome says where (queued_at) or why not (queue_problem).
    Albums and artists cannot be played this way (YTMusicWrapperError):
    add them to the queue instead. Another track already playing means the
    new one plays next (outcome "queued"). Logins as on the command
    line (play_target): none for a local file or a running player; your
    saved login only after a sign-in error, if you say yes in a dialog
    (with no saved login: "sign in now?" there instead).
    Called by: the window's Play button and double-click (search_panel.play_result()).
    """
    target, local = playable_target(yt, result, f"'{result.title}'")
    chosen = _checked_login(login)
    return play_target(target, video=video, skip_current=skip_current,
                       pause_at_start=pause_at_start, explicit=chosen or _your_mpv_login(),
                       may_offer=chosen != "none", cookies_given=chosen is not None,
                       queue_root=yt.library_root if add_to_queue else None,
                       queue_entry=queue_entry_for(result, target, local) if add_to_queue else None)


def start_queue(root: Path, start: int = 1, *, video: bool = False, no_clear: bool = False,
                login: Optional[str] = None) -> QueueStartResult:
    """Play the stored queue in the kept-alive mpv from entry `start` (1-based).

        video     show video (only when mpv has to be started)    --video
        no_clear  add to mpv's running playlist, do not replace   --no-clear
        login     a login for this playback, or None              --cookies
    Raises YTMusicWrapperError when the queue is empty.
    Called by: the window's "Play queue".
    """
    chosen = _checked_login(login)
    return start_queue_with_login(root, start=start, video=video, no_clear=no_clear,
                                  explicit=chosen or _your_mpv_login(),
                                  may_offer=chosen != "none", cookies_given=chosen is not None)


def last_search(yt: YouTubeMusic) -> Optional[LastSearch]:
    """The saved results of the last search (from the window or `search`), or None if none or too old.

    What --use-last and --from-cache reuse on the command line.
    Called by: the window's "Last search" button.
    """
    return yt.last_search()


# ---- downloads: the window's Downloads tab -----------------------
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
        deferrable how many failed tracks YouTube's limit stopped: "Save failed for later" can keep them
    """
    running: bool
    summary: list[str]
    recent: list[str]
    questions: list[DownloadQuestion]
    deferrable: int = 0


def download_format_default() -> str:
    """The format downloads use unless one is chosen for a single download.

    Called by: the window's Downloads page.
    """
    return saved_download_format()


def set_download_format_default(audio_format: str) -> str:
    """`download --default-format FORMAT`: save it for every later download; returns what to say.

    Called by: the window's Downloads page ("Make default").
    """
    return store_download_format(audio_format)


def download_quality_default(audio_format: str) -> str:
    """The quality `audio_format` downloads use unless one is chosen for a single download.

    Called by: the window's Downloads page.
    """
    return saved_download_quality(audio_format)


def set_download_quality_default(audio_format: str, quality: str) -> str:
    """`download --format F --default-quality Q`: save Q for F's later downloads; returns what to say.

    Called by: the window's Downloads page ("Make default").
    """
    return store_download_quality(audio_format, quality)


def start_download(yt: YouTubeMusic, target: str, kind: str = "song", *,
                   audio_format: Optional[str] = None, audio_quality: Optional[str] = None,
                   index: int = 1, limit: int = 100,
                   album_fill: Optional[str] = None, video: bool = False,
                   skip_existing: bool = True, never_ask: bool = False,
                   login: Optional[str] = None, order: Optional[str] = None) -> list[str]:
    """Queue a song, an episode, an album, a playlist or a podcast with the background downloader; return what to say.

        target         a link or ID, or (for a song or podcast) search words
        kind           "song", "album", "playlist" or "podcast"    --kind
        audio_format   one of AUDIO_FORMATS; None: the saved default   --format
        audio_quality  one of AUDIO_QUALITIES[format]; None: saved     --quality
        index          which search result (song search)             --index
        limit          most tracks of a playlist, or episodes of a podcast  --limit
        album_fill     how to fill album gaps (None: ask)            --album-fill
        video          keep the video stream too                     --video
        skip_existing  False: download again and replace             --no-skip-existing
        never_ask      True: never ask (keep existing, keep tags,
                       no login offered)                             --yes
        login          a login from the start, or None               --cookies
        order          podcasts only: "newest" or "oldest" episodes first (None: newest)   --order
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
    audio_format = audio_format or saved_download_format()
    if audio_format not in AUDIO_FORMATS:
        raise YTMusicWrapperError(f"Choose a format from: {', '.join(AUDIO_FORMATS)}.")
    audio_quality = audio_quality or saved_download_quality(audio_format)
    problem = quality_problem(audio_format, audio_quality)
    if problem:
        raise YTMusicWrapperError(problem)
    if album_fill is not None and album_fill not in _ALBUM_FILL_MODES:
        raise YTMusicWrapperError(f"Choose an album fill from: {', '.join(_ALBUM_FILL_MODES)}.")
    if order is not None and order not in EPISODE_ORDERS:
        raise YTMusicWrapperError(f"Choose an episode order from: {', '.join(EPISODE_ORDERS)}.")
    if order and kind != "podcast":
        raise YTMusicWrapperError(f"The episode order applies only to a podcast (this download is a {kind}).")
    chosen = _checked_login(login)
    verify_tags, tag_note = _acoustid_ready()
    yt, plan = _collect_download(yt, target, kind, index=index, limit=limit, album_fill=album_fill,
                                 interactive=get_ui().interactive() and not never_ask,
                                 order=order or "newest")
    if not plan.tracks:
        raise YTMusicWrapperError(f"{kind.capitalize()} has no playable tracks.")
    tasks = _build_tasks(
        plan.tracks, yt.library_root, audio_format, artist_map=plan.artist_map,
        album_map=plan.album_map, track_number_map=plan.track_number_map,
        track_total=plan.track_total, skip_existing=skip_existing, keep_video=video,
        cookie_source=_resolve_login("download", chosen),
        verify_sidecar=verify_tags, audio_quality=audio_quality, podcast_ids=plan.podcast_ids)
    reply = _send_download(tasks, kind, plan.track_total if kind == "album" else None,
                           yes=never_ask)
    return _queued_lines(reply) + ([f"Note: {tag_note}"] if tag_note else [])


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
                   for key, label in question_choices(kind, q.get("choices"))]
        questions.append(DownloadQuestion(q.get("id"), kind, _describe_question(q), choices,
                                          isinstance(q.get("same_as"), str), q))
    reports = _load_reports()
    deferrable = reply.get("deferrable") if reply is not None else 0
    return DownloadStatus(reply is not None, _status_lines(reply),
                          _recent_job_lines(reports) if reports else [], questions,
                          deferrable if type(deferrable) is int else 0)


def answer_download_question(question: DownloadQuestion, key: str,
                             apply_all: bool = False,
                             tags: Optional[dict[str, Any]] = None) -> tuple[bool, str]:
    """Send your answer to a waiting question. Returns (recorded, what to say).

    `key` must be one of question.choices. `tags` (only with "custom") are the
    typed artist, album, title and track number. "Retry with your saved login"
    opens it here (its password is asked in a dialog) and sends only the
    opened copy. `apply_all` saves the answer for every question with the
    same problem (only where question.can_save).
    Called by: the window's Downloads tab.
    """
    if key not in {word for word, _label in question.choices}:
        raise YTMusicWrapperError("That is not one of the answers offered.")
    outcome, message = _send_answer(question.raw, key, apply_all and question.can_save, tags)
    return outcome == "ok", message


def download_job_logs() -> list[tuple[int, str]]:
    """The jobs whose warnings can be shown, oldest first: (job number, kind), from the reports kept 48 hours.

    Only jobs with at least one warning are listed (a job with none has no log).
    Called by: ytmusic_gui.job_logs (the Show logs window).
    """
    return [(r["job"], r["label"] or "download") for r in _load_reports() if r["notes"]]


def download_job_log(job_id: int) -> str:
    """The text of one job's log. Raises YTMusicWrapperError when it has none or it has expired.

    Called by: ytmusic_gui.job_logs (the Show logs window).
    """
    return read_job_log(job_id)


def playback_reason(stderr_tail: str = "", probe: str = "") -> str:
    """Why playback failed, in one line (a yt-dlp safety refusal first). See playback.playback_reason().

    Called by: QueuePanel.play_queue() and SearchPanel.play_result() (their done callbacks).
    """
    return _playback.playback_reason(stderr_tail, probe)


def stop_downloader() -> str:
    """Stop the background downloader (a track being downloaded finishes first); return what to say.

    Called by: the window's Downloads tab.
    """
    return _stop_message(_dl_request({"op": "stop"}, start=False))


# ---- saved for later: the window's Downloads tab ------------------------
# The same actions as `download --defer`, `--later` and `--later-clear` (they share the code in commands_download).

@dataclass
class SavedForLater:
    """The list of downloads saved for later in the library, as data for the window.

        tracks        how many tracks are saved
        ready         True when their wait is over (--later would queue them without --now)
        seconds_left  the wait left (0 when ready or when nothing is saved)
        lines         the status line(s) to show ([] when nothing is saved; a WARNING line when the file is damaged)
    """
    tracks: int = 0
    ready: bool = False
    seconds_left: float = 0.0
    lines: list[str] = field(default_factory=list)


def saved_for_later(yt: Optional[YouTubeMusic]) -> SavedForLater:
    """What is saved for later in the library of `yt`. Never raises: a bad file gives a WARNING line.

    Called by: the window's Downloads tab, on a timer.
    """
    root = getattr(yt, "library_root", None)
    if not isinstance(root, Path):
        return SavedForLater()
    try:
        found = later_load(root)
    except YTMusicWrapperError as exc:
        return SavedForLater(lines=[f"WARNING: {_clamp_text(str(exc), 300)}"])
    if not found.tasks:
        return SavedForLater()
    left = max(found.not_before - time.time(), 0.0)
    when = "ready: Queue saved downloads now" if left <= 0 else f"ready in {describe_wait(left)}"
    return SavedForLater(len(found.tasks), left <= 0, left, [f"Saved for later: {len(found.tasks)} track(s); {when}."])


def save_for_later(hours: Optional[float] = None) -> list[str]:
    """Save the tracks YouTube's limit stopped for later (`download --defer`); return what to say.

    `hours` is the wait (None: the default, 6). Raises YTMusicWrapperError when the downloader is not
    running, is too old, or refuses.
    Called by: the window's Downloads tab.
    """
    wait = _LATER_DEFAULT_HOURS if hours is None else hours
    problem = later_hours_problem(wait)
    if problem:
        raise YTMusicWrapperError(problem)
    result = _defer_request(wait)
    if result is None:
        raise YTMusicWrapperError(_not_running_message())
    out, warn = _defer_lines(result)
    return out + warn


def queue_saved_for_later(yt: YouTubeMusic, *, now: bool = False, login: Optional[str] = None,
                          never_ask: bool = False) -> list[str]:
    """Queue everything saved for later in the library (`download --later`); return what to say.

    Before the wait is over (and not `now`) nothing is queued and the answer says how long is left.
    `login` is a login for these downloads (like --cookies), `never_ask` is --yes.
    Raises YTMusicWrapperError when the list is damaged or the downloader cannot start or refuses.
    Called by: the window's Downloads tab.
    """
    chosen = _checked_login(login)
    run = _run_later(yt.library_root, now=now, cookie_source=_resolve_login("download", chosen),
                     yes=never_ask)
    if not run.tracks:
        return ["Nothing is saved for later."]
    if not run.queued:
        return [f"Not yet: {run.tracks} track(s) can be queued in {describe_wait(run.seconds_left)}."]
    return _queued_lines(run.reply or {}) + ([run.warning] if run.warning else [])


def clear_saved_for_later(yt: YouTubeMusic) -> str:
    """Forget everything saved for later in the library (`download --later-clear`); return what to say.

    Called by: the window's Downloads tab.
    """
    count = later_clear(yt.library_root)
    return f"Cleared {count} track(s) from the saved-for-later list." if count else "Nothing was saved for later."


# ---- login settings: the window's Logins tab ---------------------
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
        profiles       the names of the saved cookie profiles (`cookies import`)
        legacy         older unencrypted profiles not used any more (`cookies encrypt-old`)
    """
    keep: bool
    user_browsers: bool
    auth_file: Optional[str]
    saved_logins: list[str]
    profiles: list[str] = field(default_factory=list)
    legacy: list[str] = field(default_factory=list)


def login_settings() -> LoginSettings:
    """The current login settings (read from cookies.json; nothing is opened).

    Called by: the window's Logins tab.
    """
    folder = _cookie_folder(create=False)
    return LoginSettings(_keep_saved_login_enabled(), _user_browsers_allowed(),
                         _saved_auth_file(), _keyring_names(_load_cookie_config()),
                         _list_profiles(folder), _legacy_profiles(folder))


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


def login_import(path: str, name: Optional[str] = None, *, force: bool = False,
                 use_for: Optional[str] = None) -> None:
    """`cookies import PATH [--name] [--force] [--for]`: copy a cookies.txt file in as a saved profile.

    The file is checked like every cookie file (yours, private, in your
    home folder, a real Netscape cookies.txt with YouTube cookies); your
    original is left alone. Messages go to the log.
    Called by: the window's Logins tab.
    """
    if use_for is not None and use_for not in ("download", "mpv", "both"):
        raise YTMusicWrapperError("Use it for download, mpv or both.")
    _cookies_import(argparse.Namespace(path=_strip_control(path).strip(),
                                       name=(_strip_control(name).strip() or None) if name else None,
                                       force=force, use_for=use_for))


def login_encrypt_old() -> int:
    """`cookies encrypt-old`: encrypt the older plain profiles (password asked); 0 when all were done.

    Messages (and each failure) go to the log. Called by: the window's Logins tab.
    """
    return _cookies_encrypt_old(argparse.Namespace())


def login_folder(path: Optional[str] = None) -> None:
    """`cookies folder [PATH|default]`: show (None), set, or reset ("default") the profile folder.

    A new folder must be inside your home folder. Messages go to the log.
    Called by: the window's Logins tab.
    """
    _cookies_folder(argparse.Namespace(path=_strip_control(path).strip() if path else None))


def login_remove_profile(name: str) -> None:
    """`cookies remove NAME --yes`: delete a saved cookie profile. Ask the user first.

    Called by: the window's Logins tab.
    """
    _cookies_remove(argparse.Namespace(name=_strip_control(name).strip(), yes=True))


# ---- Google Drive sign-in: the window's Logins tab (the same code as `gdrive status|login|logout`) ----

def gdrive_status() -> tuple[list[str], bool]:
    """The `gdrive status` lines, and whether Drive can be used on this machine at all.

    No keyring (Linux: no secret-tool or no desktop session; Mac: the Keychain cannot be reached) is not an
    error here: the lines say so and the window greys the buttons. Reads the keyring only; no network.
    Called by: the window's Logins tab.
    """
    problem = gdrive_auth.keyring_problem()
    if problem is not None:
        return ["Google Drive: not available on this machine.", problem], False
    return _gdrive_status_lines(gdrive_auth.status()), True


def gdrive_login(cancel: Optional[threading.Event] = None) -> list[str]:
    """`gdrive login`: browser sign-in; the progress lines (including the address) reach the window's log.

    Blocks until you finish in the browser (3 minutes at most), so the window runs it on a background
    thread. Returns the status lines after sign-in.
    Called by: the window's Logins tab.
    """
    info = gdrive_auth.login(say=get_ui().say, cancel=cancel)
    return _gdrive_status_lines(info)


def gdrive_default_folder() -> Optional[str]:
    """The saved default Drive folder, or None (the built-in name). Called by: the window's Settings dialog."""
    return gdrive_auth.default_folder()


def gdrive_set_default_folder(name: Optional[str]) -> None:
    """Save (or with None/empty, forget) the default Drive folder; raises a sentence if it is not usable.

    Called by: the window's Settings dialog (OK).
    """
    gdrive_auth.set_default_folder(name)


def _upload_args(paths: list[str], *, recursive: bool, folder: Optional[str], allow_outside: bool,
                 convert_to: Optional[str], quality: Optional[str], replace_local: bool,
                 replace_remote: bool) -> argparse.Namespace:
    """The `gdrive upload` arguments the window's choices stand for (the same names the parser makes).

    Paths and the folder name are passed on exactly as given, as the command line does: removing a control
    character from a path could name a DIFFERENT file, so the guards (gdrive_files.py, gdrive_client.py)
    refuse such a path or name with a reason instead. An empty folder means the saved default.
    Called by: gdrive_upload_preview(), gdrive_upload().
    """
    return argparse.Namespace(paths=[str(p) for p in paths], recursive=recursive,
                              remote_folder=folder or None,
                              allow_outside_library=allow_outside, convert_to=convert_to, quality=quality,
                              replace=replace_local, replace_remote=replace_remote)


def gdrive_upload_preview(paths: list[str], *, recursive: bool = False, folder: Optional[str] = None,
                          allow_outside: bool = False, outdir: Optional[str] = None, convert_to: Optional[str] = None,
                          quality: Optional[str] = None, replace_local: bool = False,
                          replace_remote: bool = False) -> list[str]:
    """`gdrive upload` up to its question: check the sign-in and every file; return the lines to confirm.

    Nothing is queued and nothing leaves the machine. The lines are the ones the command prints before
    "Upload these files to your Google Drive? [y/N]": how many files, their size, the Drive folder (the saved
    default when `folder` is empty), what happens to your files, and every refusal with its reason. Raises
    YTMusicWrapperError when nothing may be uploaded (not signed in, no audio, a cap hit).
    Called by: the window's Downloads page (DownloadsPanel.upload_to_drive()).
    """
    args = _upload_args(paths, recursive=recursive, folder=folder, allow_outside=allow_outside,
                        convert_to=convert_to, quality=quality, replace_local=replace_local,
                        replace_remote=replace_remote)
    found = _prepare_upload(args, library_root_from_arg(outdir))
    return _upload_summary(found, args.remote_folder, _mode_lines(args))


def gdrive_upload(paths: list[str], *, recursive: bool = False, folder: Optional[str] = None,
                  allow_outside: bool = False, outdir: Optional[str] = None, convert_to: Optional[str] = None,
                  quality: Optional[str] = None, replace_local: bool = False, replace_remote: bool = False) -> list[str]:
    """`gdrive upload --yes`: check every file, queue the job with the background downloader; return what to say.

    Ask the user first, with the lines gdrive_upload_preview() returns; this does not ask again. The checks
    run again here (the files or the sign-in may have changed since), and the downloader runs them a third
    time itself, so what was confirmed is never trusted on its own.
    Called by: the window's Downloads page (DownloadsPanel.upload_to_drive()).
    """
    args = _upload_args(paths, recursive=recursive, folder=folder, allow_outside=allow_outside,
                        convert_to=convert_to, quality=quality, replace_local=replace_local,
                        replace_remote=replace_remote)
    root = library_root_from_arg(outdir)
    found = _prepare_upload(args, root)
    reply = _send_upload(args, root)
    # args.remote_folder, not `folder`: _prepare_upload() filled in the saved default when none was given.
    return [*_upload_summary(found, args.remote_folder, _mode_lines(args)),
            f"Queued as job {reply['job']}: {reply['files']} file(s)."]


def gdrive_logout() -> str:
    """`gdrive logout --yes`: revoke and delete; returns what to say. Ask the user first.

    Called by: the window's Logins tab.
    """
    result = gdrive_auth.logout()
    return ("Signed out. " if result.was_signed_in else "") + result.note


# ---- updates: the window's Update button ----------------------------------
# The same checks and the same install as `./ytmusic update` (updates.py decides everything).

def check_updates(log: Callable[[str], None]) -> UpdateStatus:
    """updates.check() for this copy: whether a newer, signed version is waiting; every line to `log`.

    A refusal is in status.blocked_reason; UpdateError is raised only when git breaks.
    Called by: MainWindow.update_app() (its check_work()).
    """
    return updates.check(log=log)


def apply_update(status: UpdateStatus, log: Callable[[str], None]) -> int:
    """updates.apply_update(): install the commit `status` names; 0 done, 2 refused, 3 failed.

    The window has already asked. Called by: apply_work() (main_window.py).
    """
    return updates.apply_update(status, log=log)


# ---- lookups, suggestions, charts and help: the window's Browse and Help tabs

LOOKUPS = ("song", "album", "artist", "playlist", "podcast", "lyrics", "related")


def _checked_limit(limit: int) -> int:
    """A --limit value from 1 to 500, as the command line accepts. Called by: lookup(), _podcast_listing(),
    lookup_listing(), open_link()."""
    if not isinstance(limit, int) or not 1 <= limit <= _MAX_LIMIT:
        raise YTMusicWrapperError(f"The limit must be a whole number from 1 to {_MAX_LIMIT}.")
    return limit


def lookup(yt: YouTubeMusic, what: str, target: str, limit: Optional[int] = None) -> str:
    """`song|album|artist|playlist|podcast|lyrics|related ID_OR_URL [--limit N]`: the result as text.

    The same text the command line prints: the lyrics themselves, or
    JSON for the others (invisible characters escaped). `limit` counts for
    playlist and podcast (default 100) and related (default 25).
    Called by: the window's Browse tab.
    """
    if what not in LOOKUPS:
        raise YTMusicWrapperError(f"Choose one of: {', '.join(LOOKUPS)}.")
    target = _clamp_text(target, _MAX_INPUT).strip()
    if not target:
        raise YTMusicWrapperError("Type an ID or a YouTube Music link.")
    if what == "lyrics":
        text = yt.get_lyrics(target)
        return text if text else "No lyrics available for this track."
    if what == "playlist":
        return _json_text(yt.get_playlist(target, limit=_checked_limit(100 if limit is None else limit)))
    if what == "podcast":
        return _json_text(yt.get_podcast(target, limit=_checked_limit(100 if limit is None else limit)))
    if what == "related":
        return _json_text(yt.get_related_tracks(target, limit=_checked_limit(25 if limit is None else limit)))
    getter = {"song": yt.get_song, "album": yt.get_album, "artist": yt.get_artist}[what]
    return _json_text(getter(target))



LISTING_LOOKUPS = ("song", "album", "artist", "playlist", "podcast", "related")
# How YouTube Music's videoType maps to a row's kind: an "ATV" is the
# official audio track (a song); music videos and uploads are videos.
_VIDEO_TYPES = {"MUSIC_VIDEO_TYPE_OMV": "video", "MUSIC_VIDEO_TYPE_UGC": "video"}


@dataclass
class Listing:
    """A list of rows to show: a playlist's or album's tracks, an artist's page, related tracks, charts.

        kind         "playlist", "album", "song", "episode", "podcast", "artist", "related" or "charts"
        title        what it is called ("" if unknown)
        subtitle     a short second line: owner, artists, year, how many tracks
        target       a link to it: what "Add all" / "Download all" pass on ("" if none)
        whole_kind   "album", "playlist" or "podcast" when the whole thing can be queued or
                     downloaded as one ("" otherwise)
        results      the rows, in order
        unavailable  tracks YouTube Music listed without a playable link (not shown)
    """
    kind: str
    title: str
    subtitle: str
    target: str
    whole_kind: str
    results: list[SearchResult] = field(default_factory=list)
    unavailable: int = 0


def is_link(text: str) -> bool:
    """True if `text` is a YouTube or YouTube Music link or ID, not words to search for.

    The same test the terminal uses (`search`, `play`, `queue add`): only
    youtube.com, music.youtube.com and youtu.be links, or an ID-shaped word.
    Called by: the window's search box.
    """
    return _looks_like_id_or_url(text)


_link_kind = link_kind


def _track_rows(yt: YouTubeMusic, rows: Any, *, album: str = "", artists: Optional[list[str]] = None,
                rtype: Optional[str] = None) -> tuple[list[SearchResult], int]:
    """Rows of tracks as SearchResults, and how many had no playable video ID.

    `album` / `artists` fill in what album pages leave out of each track;
    `rtype` forces the kind (else the videoType decides: song or video).
    Called by: open_link(), lookup_listing(), charts_listing(), _artist_listing(), _podcast_listing().
    """
    found: list[SearchResult] = []
    missing = 0
    for row in (row for row in (rows if isinstance(rows, list) else []) if isinstance(row, dict)):
        row = dict(row)
        row["resultType"] = rtype or _VIDEO_TYPES.get(str(row.get("videoType") or ""), "song")
        if row["resultType"] in ("song", "video") and not row.get("videoId"):
            missing += 1
            continue
        if album and not row.get("album"):
            row["album"] = album
        if artists and not row.get("artists"):
            row["artists"] = [{"name": name} for name in artists]
        result = yt._to_result(row)
        if result is None:
            missing += 1
        else:
            found.append(result)
    return found, missing


def _section(value: Any) -> list[Any]:
    """The rows of an artist-page or charts section: a list, or a dict holding "results"/"items".

    Called by: _artist_listing(), charts_listing().
    """
    if isinstance(value, dict):
        value = value.get("results", value.get("items"))
    return value if isinstance(value, list) else []


def _names_of(raw: Any) -> list[str]:
    """Artist names from ytmusicapi's [{"name": ...}] or a plain string. Called by: the listings."""
    if isinstance(raw, str):
        return [_clamp_text(raw)] if raw.strip() else []
    return [_clamp_text(a["name"]) for a in raw or [] if isinstance(a, dict) and isinstance(a.get("name"), str)]


def _artist_listing(yt: YouTubeMusic, artist_id: str) -> Listing:
    """An artist's page as rows: songs, then albums, singles and videos. Called by: open_link(), lookup_listing()."""
    data = yt.get_artist(artist_id)
    name = _clamp_text(str(data.get("name") or ""))
    rows: list[SearchResult] = []
    for key, rtype in (("songs", "song"), ("albums", "album"), ("singles", "album"), ("videos", "video")):
        found, _missing = _track_rows(yt, _section(data.get(key)), artists=[name] if name else None, rtype=rtype)
        rows += found
    return Listing("artist", name, "Artist", artist_url(artist_id), "", rows)


def _podcast_listing(yt: YouTubeMusic, podcast: str, limit: int = 100) -> Listing:
    """A podcast's page as rows: its episodes, newest first. Called by: open_link(), lookup_listing()."""
    data = yt.get_podcast(podcast, limit=_checked_limit(limit))
    title = _clamp_text(str(data.get("title") or ""))
    author = data.get("author")
    author_name = _clamp_text(str(author.get("name") or "")) if isinstance(author, dict) else ""
    who = author_name or title
    found, missing = _track_rows(yt, data.get("episodes"), album=title, artists=[who] if who else None, rtype="episode")
    subtitle = " · ".join(p for p in ("Podcast", author_name, f"{len(found)} episode(s) shown") if p)
    return Listing("podcast", title, subtitle, str(data.get("url") or podcast_url(podcast_id(podcast))), "podcast",
                   found, missing)


def open_link(yt: YouTubeMusic, text: str, limit: int = 100) -> Listing:
    """What a pasted link or ID holds, as rows: a playlist's or album's tracks, a podcast's episodes, a song, an
    episode, an artist.

    `limit` caps a playlist's tracks or a podcast's episodes (--limit). Raises YTMusicWrapperError
    for anything that is not a YouTube link or ID, or when YouTube Music
    has no such item.
    Called by: the window's search box (a link instead of words), and Open.
    """
    text = _clamp_text(text, _MAX_INPUT).strip()
    kind, item_id = _link_kind(text)
    if kind == "artist":
        return _artist_listing(yt, item_id)
    if kind == "podcast":
        return _podcast_listing(yt, item_id, limit)
    if kind in ("song", "episode"):
        data = yt.get_song(item_id)
        raw_details = data.get("videoDetails")
        details = raw_details if isinstance(raw_details, dict) else {}
        is_episode = details.get("musicVideoType") == _EPISODE_VIDEO_TYPE
        row: dict[str, Any] = {"videoId": item_id, "title": details.get("title") or item_id,
                               "artist": details.get("author") or "", "resultType": "episode" if is_episode else "song"}
        if is_episode:   # the page's "author" is the channel; the show is looked up, as a download names it
            row["podcast"] = {"name": yt.episode_show(item_id) or details.get("author") or ""}
        found = [r for r in [yt._to_result(row)] if r is not None]
        what = "episode" if is_episode else "song"
        return Listing(what, found[0].title if found else item_id, what.capitalize(), song_url(item_id), "", found)
    if kind == "album":
        data = yt.get_album(item_id)
        title = _clamp_text(str(data.get("title") or ""))
        artists = _names_of(data.get("artists"))
        found, missing = _track_rows(yt, data.get("tracks"), album=title, artists=artists, rtype="song")
        year = _clamp_text(str(data.get("year") or ""), 8)
        subtitle = " · ".join(p for p in ("Album", ", ".join(artists), year, f"{len(found)} track(s)") if p)
        return Listing("album", title, subtitle, str(data.get("url") or album_url(item_id)), "album",
                       found, missing)
    data = yt.get_playlist(item_id, limit=_checked_limit(limit))
    title = _clamp_text(str(data.get("title") or ""))
    owner = data.get("author")
    owner_name = ", ".join(_names_of(owner if isinstance(owner, (list, str)) else [owner]))
    found, missing = _track_rows(yt, data.get("tracks"))
    subtitle = " · ".join(p for p in ("Playlist", owner_name, f"{len(found)} track(s) shown") if p)
    return Listing("playlist", title, subtitle, str(data.get("url") or playlist_url(item_id)), "playlist",
                   found, missing)


def lookup_listing(yt: YouTubeMusic, what: str, target: str, limit: Optional[int] = None) -> Listing:
    """`song|album|artist|playlist|related ID_OR_URL` as rows.

    The same lookups as lookup(), but rows you can play, queue, download or
    open, instead of JSON. Called by: the window's Browse page.
    """
    if what not in LISTING_LOOKUPS:
        raise YTMusicWrapperError(f"Choose one of: {', '.join(LISTING_LOOKUPS)}.")
    target = _clamp_text(target, _MAX_INPUT).strip()
    if not target:
        raise YTMusicWrapperError("Type an ID or a YouTube Music link.")
    if what == "related":
        found, missing = _track_rows(yt, yt.get_related_tracks(
            target, limit=_checked_limit(25 if limit is None else limit)))
        return Listing("related", "Related tracks", f"{len(found)} track(s)", "", "", found, missing)
    if what == "artist":
        return _artist_listing(yt, extract_id(target))
    if what == "podcast":
        return _podcast_listing(yt, extract_id(target, prefer="list"), 100 if limit is None else limit)
    if what == "playlist":
        return open_link(yt, target if "list=" in target else extract_id(target, prefer="list"),
                         100 if limit is None else limit)
    listing = open_link(yt, target)
    if listing.kind != what and not (what == "song" and listing.kind == "episode"):
        raise YTMusicWrapperError(f"That is a link to a {listing.kind}, not a {what}. "
                                  f"Choose {listing.kind.capitalize()} and look it up again.")
    return listing


def charts_listing(yt: YouTubeMusic, country: str = "US") -> Listing:
    """`charts [--country CODE]` as rows: the chart's songs, videos and artists.

    Called by: the window's Browse page.
    """
    country = _strip_control(country).strip().upper() or "US"
    data = yt.get_charts(country)
    data = data if isinstance(data, dict) else {}
    rows: list[SearchResult] = []
    # Recorded answers (2026): "videos" and "genres" are chart playlists, and
    # "artists" rows can carry an album's MPREb_ ID; each row gets the kind
    # its ID really is, so Open and Add do the right thing.
    for key, rtype in (("songs", "song"), ("trending", "video"), ("videos", "playlist"),
                       ("genres", "playlist"), ("artists", "artist")):
        section = _section(data.get(key))
        if key == "artists":
            section = [dict(row, resultType="album") if isinstance(row, dict)
                       and str(row.get("browseId") or "").startswith("MPREb_") else row for row in section]
        for row in section:
            found, _missing = _track_rows(yt, [row], rtype=row.get("resultType", rtype)
                                          if isinstance(row, dict) else rtype)
            rows += found
    return Listing("charts", f"Charts: {country}", f"{len(rows)} entries", "", "", rows)


def suggest(yt: YouTubeMusic, words: str) -> list[str]:
    """`suggest QUERY`: YouTube Music's search-box suggestions. Called by: the window's Browse tab."""
    words = _clamp_text(words, _MAX_INPUT).strip()
    if not words:
        raise YTMusicWrapperError("Type the start of a search.")
    return yt.suggestions(words)


def charts(yt: YouTubeMusic, country: str = "US") -> str:
    """`charts [--country CODE]`: the top charts as JSON text. Called by: the window's Browse tab."""
    country = _strip_control(country).strip().upper() or "US"
    return _json_text(yt.get_charts(country))


def help_topics() -> list[str]:
    """The names of the `help` topics, overview first. Called by: the window's Help tab."""
    return list(HELP_TOPICS)


def help_text(topic: Optional[str] = None) -> str:
    """The text of one `help` topic, as the command line prints it. Called by: the window's Help tab."""
    if topic is not None and topic not in HELP_TOPICS:
        raise YTMusicWrapperError(f"No help topic named {topic!r}.")
    return _help_text(topic)


# ---- notes ----------------------------------------------------------
# One store for the whole window: it keeps the last read in memory, so selecting
# rows does not parse notes.json again unless it changed (see notes.NotesStore).
_NOTES = NotesStore()
_NOTABLE = {"song": "song", "video": "song", "episode": "song", "album": "album", "playlist": "playlist",
            "podcast": "podcast", "artist": "artist"}


def note_key_for(kind: str, item_id: str) -> Optional[str]:
    """The note key of a row (a search result, a listing's track, a queue entry), or None.

    An episode (or a video) is noted as a song, a podcast as a podcast. None for a row that cannot
    have a note (a kind with no notes, a damaged ID): the window then shows the Notes box switched
    off. An album row in its playlist form (OLAK5uy_) has no key here: opening it gives the album's
    own ID, which does.
    Called by: the window's Notes box.
    """
    kind = _NOTABLE.get(kind, "")
    if not kind or str(item_id or "").startswith("OLAK5uy_"):
        return None
    try:
        return make_key(kind, item_id)
    except YTMusicWrapperError:
        return None


@dataclass(frozen=True)
class CopyForms:
    """What a row's right-click menu can copy: the bare ID and the link, both checked.

        id    the ID alone, in the form other tools take (a playlist without the "VL" browse prefix)
        link  the YouTube Music link built from it (never taken from the row)
    """
    id: str
    link: str


_SONG_ID_LENGTH = 11
_ALBUM_BROWSE_PREFIX = "MPREb_"        # an album's own ID; its playlist form starts OLAK5uy_
_ALBUM_PLAYLIST_PREFIX = "OLAK5uy_"


def copy_forms(kind: str, item_id: str) -> Optional[CopyForms]:
    """The ID and link of a song, video, episode, album, playlist, podcast or artist, or None when they cannot be trusted.

    This is the one place that decides what the window may put on the clipboard. The ID
    must be made only of letters, digits, "-" and "_" and be the right shape for its
    kind (checked with fullmatch, so a trailing line break is refused too); the link is
    BUILT from the ID, never copied from the row. A playlist's "VL" browse prefix is dropped:
    the playlist's own ID is what links and other tools expect (notes.make_key does the same).
    Called by: the window's right-click menus (ytmusic_gui/copy_menu.py).
    """
    clean_id = str(item_id or "")
    if kind == "playlist" and clean_id.startswith("VL"):
        clean_id = clean_id[2:]
    if kind == "podcast":
        clean_id = podcast_id(clean_id)
    if not _RAW_ID_RE.fullmatch(clean_id):
        return None
    if kind in ("song", "video", "episode"):
        return CopyForms(clean_id, song_url(clean_id)) if len(clean_id) == _SONG_ID_LENGTH else None
    if kind == "album":
        if clean_id.startswith(_ALBUM_BROWSE_PREFIX):
            return CopyForms(clean_id, album_url(clean_id))
        if clean_id.startswith(_ALBUM_PLAYLIST_PREFIX):
            return CopyForms(clean_id, playlist_url(clean_id))
        return None
    if kind == "playlist":
        return CopyForms(clean_id, playlist_url(clean_id))
    if kind == "podcast":
        return CopyForms(clean_id, podcast_url(clean_id))
    if kind == "artist":
        return CopyForms(clean_id, artist_url(clean_id))
    return None


def listing_item(listing: Optional["Listing"]) -> Optional[tuple[str, str]]:
    """(kind, ID) of the one thing a list shows (an album, playlist, artist or song), or None.

    None for a search, related tracks, charts and anything without a link. Worked out
    offline from the list's link, like note_key_for_listing.
    Called by: the window's right-click menu on a list's heading.
    """
    if listing is None or not listing.target:
        return None
    try:
        return _link_kind(listing.target)
    except YTMusicWrapperError:
        return None


def note_key_for_listing(listing: "Listing") -> Optional[str]:
    """The note key of a whole listing (the album, playlist, podcast, artist, song or episode shown), or None.

    None for related tracks and charts (not one item), or a listing
    without a link. Worked out offline from its link (notes.note_key).
    Called by: the window's Notes box ("the list shown").
    """
    if listing.kind not in ("album", "playlist", "podcast", "artist", "song", "episode") or not listing.target:
        return None
    try:
        key, needs_lookup = note_key(listing.target)
    except YTMusicWrapperError:
        return None
    return None if needs_lookup else key


def note_get(key: str) -> Optional[Note]:
    """The note for `key`, or None. Raises YTMusicWrapperError for an unreadable notes file.

    Called by: NotesBox._load().
    """
    return _NOTES.get(key)


def note_set(key: str, text: str, title: str = "", *, expected: Optional[float] = None) -> Optional[Note]:
    """Save (or, with empty text, delete) the note for `key`; see NotesStore.set (NoteChanged).

    Called by: NotesBox.save(), NotesBox._take_edit_file().
    """
    return _NOTES.set(key, text, title, expected=expected)


# ---- notes: archival copies and bundles ------------------------------

def notes_copies_choice() -> str:
    """Which archival copies are kept: none, file, tags or both (note_copies.py).

    Called by: SettingsDialog.__init__().
    """
    from .note_copies import copies_choice
    return copies_choice()


def set_notes_copies(choice: str, root: Path) -> tuple[str, int, list[str]]:
    """Save which copies to keep and write them for every note now; (what to say, how many, problems).

    Called by: the window (File > Settings), on a worker (it can rewrite many files).
    """
    from .note_copies import store_copies, update_all_copies
    message = store_copies(choice)
    count, problems = update_all_copies(root) if choice != "none" else (0, [])
    return message, count, problems


def notes_update_copies(keys: list[str], root: Path) -> list[str]:
    """Bring the copies of `keys` in step; returns the problems (one line each). Called by: the window."""
    from .note_copies import copies_setting, update_copies
    if copies_setting() == (False, False):
        return []
    problems = []
    for key in keys:
        try:
            update_copies(key, root, store=_NOTES)
        except (OSError, YTMusicWrapperError) as exc:
            problems.append(f"{key}: {_clamp_text(str(exc), 200)}")
    return problems


def notes_export(path: str, root: Path, *, with_audio: bool = True) -> BundleReport:
    """Every note (and its songs' tracks) to a new bundle. Called by: the window (File > Export notes)."""
    from .notes_bundle import export_bundle
    return export_bundle(Path(path), root, with_audio=with_audio, store=_NOTES)


def notes_import(path: str, root: Path, *, replace: bool = False, with_audio: bool = True) -> BundleReport:
    """A bundle's notes and tracks into yours. Called by: the window (File > Import notes)."""
    from .notes_bundle import import_bundle
    return import_bundle(Path(path), root, replace=replace, with_audio=with_audio, store=_NOTES)
