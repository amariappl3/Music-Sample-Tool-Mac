"""ytmusic_cli/commands_player.py: commands that control the running player (section 14).

Overview: Beginner Guide, chapter "ytmusic_cli/commands_player.py".
"""


import argparse
import contextlib
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

from .constants import _JSON_UNSAFE_RE, PROG, YTMusicWrapperError
from .hardening import _clamp_text, _is_valid_id, _looks_like_id_or_url, _trace, song_url
from .models import QueueEntry, SearchResult
from .storage import PersistentQueue, _clear_last_socket
from .mpv_cleanup import _remove_socket_dir
from .ytmusic_api import YouTubeMusic
from .ui import get_ui
from .playback import ForegroundStartFailed, MpvSession, _probe_stream_error, play_with_mpv


def _print_partial_matches(yt: YouTubeMusic, query: str, kind: Optional[str]) -> None:
    """Print "No results ... Did you mean:" with the closest matches.

    Called by: cli._cmd_search(), cli._cmd_play(), commands_download._collect_download(),
    commands_queue._resolve_queue_target(), _podcast_target().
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
    Called by: _cmd_skip(), the window's player bar (PlayerBar.refresh(), several times a second),
    play_target() and start_queue_with_login() (is a player running?).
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

    Called by: _cmd_skip(), the window's Next button (PlayerBar.next_track()).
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
    Called by: _cmd_pause(), the window's Play/Pause button (PlayerBar.play_pause()).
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


def player_seek(seconds: float) -> Optional[float]:
    """Jump to `seconds` into the current track. Returns where it jumped to, None if no mpv runs.

    `seconds` must be a finite number, 0 or more; it is kept inside the
    track (MpvSession.seek_to). Raises YTMusicWrapperError when the track
    cannot be jumped in.
    Called by: the window's progress slider (PlayerBar).
    """
    if (isinstance(seconds, bool) or not isinstance(seconds, (int, float))
            or not math.isfinite(seconds) or seconds < 0):
        raise YTMusicWrapperError("A time to jump to must be a number of seconds, 0 or more.")
    session = MpvSession.reconnect()
    if session is None:
        return None
    try:
        return session.seek_to(float(seconds))
    finally:
        session.close()


def player_quit() -> bool:
    """Close the kept-alive mpv and remove its folder. False if none was running.

    Called by: _cmd_skip(), the window's Stop button (PlayerBar.stop_player()), play_target() (restart with a login).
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
        login_retry    True when the player was restarted with your saved
                       login after a sign-in error (play_target)
        queued_at      the 1-based place of the track in the saved queue (it goes in right
                       after the one playing, or first when none is); None = not added
        queue_size     how many tracks the saved queue holds after that
        queue_problem  why it was NOT added to the saved queue, when it should have been ("" = fine)
    """
    outcome: str
    session_state: str
    skipped: Optional[bool] = None
    paused: bool = False
    stderr_tail: str = ""
    mpv_state: str = ""
    probe_msg: str = ""
    login_retry: bool = False
    queued_at: Optional[int] = None
    queue_size: int = 0
    queue_problem: str = ""

    @property
    def playing(self) -> bool:
        """True unless mpv failed to play the track.

        Called by: _report_kept_alive_play(), play_target(), play_kept_alive().
        """
        return self.outcome != "failed"


def _podcast_target(yt: YouTubeMusic, target: str, index: int, *, use_last: bool = False, refresh: bool = False,
                    from_cache: bool = False, persist: bool = True) -> str:
    """The podcast to open: `target` itself when it is an ID or link, else result `index` of a podcast search.

    Raises YTMusicWrapperError when nothing is found or the chosen result is not a podcast.
    Called by: commands_download._collect_download(), commands_queue._resolve_queue_target().
    """
    if _looks_like_id_or_url(target):
        return target
    results = yt.search_or_reuse(target, "podcasts", max(index, 10), use_last=use_last, refresh=refresh,
                                 from_cache=from_cache, persist=persist)
    if not results:
        if not use_last:
            _print_partial_matches(yt, target, "podcasts")
        raise YTMusicWrapperError("No podcasts found for that search.")
    if index > len(results):
        raise YTMusicWrapperError(f"Only {len(results)} result(s); --index {index} is out of range.")
    chosen = results[index - 1]
    if chosen.type != "podcast":
        article = "an" if chosen.type[:1] in "aeiou" else "a"
        raise YTMusicWrapperError(f"Result #{index} is {article} {chosen.type}, not a podcast.")
    return chosen.id


def _episode_order(order: Optional[str], *, ask: bool) -> str:
    """"newest" or "oldest": the order given (--order), else asked with a menu when `ask`, else newest with a note.

    `ask` is the caller's "a person can answer" (False for a script or --json, see queue_add). The window
    answers the menu with a dialog. With no one to ask, the newest episodes go first, as YouTube Music lists
    them, and a line (on stderr) says how to start at the beginning.
    Called by: commands_queue._resolve_queue_target().
    """
    if order:
        return order
    ui = get_ui()
    if ask:
        picked = ui.choose("Which episodes should go first?",
                           ["Newest first (as YouTube Music lists them)", "Oldest first (from episode 1)"],
                           on_no_answer="newest first")
        return "oldest" if picked == 1 else "newest"
    ui.say("Note: no one to ask, so the newest episodes go first (--order oldest starts at the beginning).", error=True)
    return "newest"


def playable_target(yt: YouTubeMusic, chosen: SearchResult,
                    label: str = "This result") -> tuple[str, Optional[Path]]:
    """What mpv should open for `chosen`: (target, local file or None).

    A downloaded copy in your library wins; otherwise the result's link,
    or a link built from a song/video ID. `label` names the result in
    errors ("Result #3"). Albums, podcasts and artists cannot be streamed (an episode can).
    Called by: _cmd_play() (`play`), the window's Play button (services.play_result()).
    """
    if chosen.type in ("album", "artist", "podcast"):
        raise YTMusicWrapperError(f"{label} is {'an' if chosen.type != 'podcast' else 'a'} {chosen.type}, which mpv "
                                  "cannot stream directly. Add it to the queue instead, or pick a song.")
    local = yt.library_lookup(chosen.id)
    if local is not None:
        return str(local), local
    url = chosen.url
    if not url and chosen.type in ("song", "video", "episode") and _is_valid_id(chosen.id):
        url = song_url(chosen.id)
    if not url:
        raise YTMusicWrapperError(f"{label} has no playable URL.")
    return url, None


# ---- Logins for playback: anonymous first ------------------------
# mpv fixes its login when it starts (it copies it into its own private
# folder), so a login only matters for a NEW mpv that will stream from
# YouTube. Local files and a player that is already running never need one,
# so they never ask for a password. Your SAVED login is not used up front:
# a stream starts anonymously, and only if YouTube answers with a sign-in
# error are you asked whether to restart the player with it.
# signin and download are imported inside these functions, so `skip` and
# `pause` (which also load this module) do not pay for them.

def _streams(targets: list[str]) -> bool:
    """True if any target is a link (streamed by mpv's yt-dlp), not a local file.

    Called by: _stream_login().
    """
    return any(t.startswith(("http://", "https://")) for t in targets)


def _stream_login(targets: list[str], *, explicit: Optional[str], new_mpv: bool) -> Optional[str]:
    """The login to give the mpv about to start, opened and ready; None = anonymous.

        targets    what will play (local file paths or links)
        explicit   --cookies, or MPV_YTDL_COOKIES you set yourself
        new_mpv    True when a new mpv will start (none is running, or it
                   is about to be restarted)

    Nothing is opened, and no password asked, unless a new mpv will start
    AND something in `targets` is a stream. Then only `explicit` or a "use
    once" sign-in is used; your saved login waits for a sign-in error
    (_login_after_sign_in_error).
    Called by: play_target(), play_private(), start_queue_with_login() (commands_queue).
    """
    if not (new_mpv and _streams(targets)):
        _trace("_stream_login", "no login needed: " + (
            "nothing streams" if new_mpv else "the running player keeps its own"))
        return None
    from .signin import _resolve_login
    return _resolve_login("mpv", explicit)


@contextlib.contextmanager
def _mpv_login_env(text: Optional[str]) -> Iterator[None]:
    """Hand `text` (an opened login, or None) to an mpv started inside this block.

    mpv's start-up code reads the login through _login_setting() (_mpv_cookie_entry).
    The text is held for THIS thread only (cookie_files._LOGIN_OVERRIDE), not put in the
    environment: in the window other jobs run at the same time and must not see it.
    With None, a saved login you named in MPV_YTDL_COOKIES ("keyring:NAME") is
    hidden for the block, since it was not opened and mpv could not read it.
    Afterwards the thread's setting is put back as it was, and the opened copies
    this thread made are deleted at once (mpv already has its own copy).
    Called by: play_target(), play_private(), start_queue_with_login() (commands_queue).
    """
    from .cookie_files import _KEYRING_PREFIX, _LOGIN_OVERRIDE
    from .keyring_logins import _delete_unlocked_copies
    before = getattr(_LOGIN_OVERRIDE, "text", None)
    yours = os.environ.get("MPV_YTDL_COOKIES")
    if text:
        _LOGIN_OVERRIDE.text = text
    elif yours and yours.strip().lower().startswith(_KEYRING_PREFIX):
        _LOGIN_OVERRIDE.text = ""
    try:
        yield
    finally:
        _LOGIN_OVERRIDE.text = before
        _delete_unlocked_copies(mine_only=True)


def _login_after_sign_in_error(probe: str, stderr_tail: str, *, explicit: Optional[str],
                               may_offer: bool = False) -> Optional[str]:
    """After a stream failed: offer to restart the player with your saved login.

        probe        what yt-dlp said when asked directly (_probe_stream_error);
                     "" for a local file, or when yt-dlp could read the link
        stderr_tail  the end of what mpv printed
        explicit     the login chosen for, or already used by, this command
                     (a login, or "none"); then nothing is offered, but an
                     unrecognised error is still warned about
        may_offer    with NO saved login: "sign in now?" may be asked
                     (_offer_signin_after_error; False for --json, --yes,
                     and without a full terminal or the window)

    yt-dlp's answer decides (login_errors._classify_error). When it had none,
    only a sign-in wording in mpv's own output counts (e.g. a 403 from
    YouTube's servers), so a local file that fails is never a login matter.
    An unrecognised answer is warned about loudly (_warn_unrecognised) and
    then treated as a possible sign-in error.
    Asked only when all of these hold: a login might fix it, no login was
    chosen for this command, and a person can answer (get_ui().interactive()).
    With a saved login for mpv: restart with it? With none (and may_offer):
    sign in now? Returns the opened login (a saved one asks its password
    now), or None. A login that cannot be opened, or a sign-in that is
    cancelled, is reported and None returned.
    Called by: play_target(), play_private(), start_queue_with_login() (commands_queue).
    """
    from .cookie_files import _describe_cookie_text
    from .login_errors import _classify_error, _warn_unrecognised
    from .signin import _offer_signin_after_error, _open_login, _saved_login
    if probe:
        kind, reason, note = _classify_error(probe)
    else:
        kind, reason, note = _classify_error(stderr_tail)
        if kind != "login":
            kind = "other"
    if kind == "unknown":
        _warn_unrecognised(probe)
    if kind == "other" or explicit:
        return None
    saved = _saved_login("mpv")
    ui = get_ui()
    if saved is None and may_offer and ui.interactive():
        try:
            text = _offer_signin_after_error("mpv", reason)
        except YTMusicWrapperError as exc:
            ui.say(f"Not signed in: {exc}", error=True)
            return None
        if text:
            _trace("_login_after_sign_in_error", "sign-in error: you signed in; restarting the player")
        return text
    if saved is None or not ui.interactive():
        if saved is not None:
            ui.say(f"Your saved login ({_describe_cookie_text(saved)}) was not used: "
                   "playback starts without a login, and there is no one here to ask.",
                   error=True)
        return None
    question = (f"{reason[:1].upper()}{reason[1:]}. Playback started without a login.\n"
                + (f"{note}\n" if note else "")
                + f"Restart the player with your saved login ({_describe_cookie_text(saved)})? "
                  "This stops what is playing now.")
    choice = ui.choose(question, ["Yes, restart it with my saved login", "No"],
                       on_no_answer="not using the login")
    if choice != 0:
        _trace("_login_after_sign_in_error", "sign-in error: you kept playing without a login")
        return None
    try:
        text = _open_login(saved)
    except YTMusicWrapperError as exc:
        ui.say(f"Your saved login could not be opened: {exc}", error=True)
        return None
    _trace("_login_after_sign_in_error", "sign-in error: restarting the player with your saved login")
    return text


def queue_entry_for(chosen: SearchResult, target: str, local: Optional[Path]) -> Optional[QueueEntry]:
    """The saved-queue entry for a played result (what `queue add` would have made), or None.

    None when the result has no usable video ID: the queue file would refuse such an entry.
    Called by: cli._cmd_play(), services.play_result().
    """
    if not _is_valid_id(chosen.id):
        return None
    return QueueEntry(video_id=chosen.id, title=_clamp_text(chosen.title or "") or chosen.id,
                      artist=_clamp_text(", ".join(a for a in chosen.artists if a)),
                      album=_clamp_text(chosen.album or ""), target=target,
                      source="remote" if local is None else "local")


def _queue_place(root: Path) -> tuple[Optional[int], str]:
    """(where in the saved queue the played track goes, "") or (None, why that cannot be known).

    Called by: play_target().
    """
    from .commands_queue import queue_insert_point
    try:
        return queue_insert_point(root), ""
    except (YTMusicWrapperError, OSError) as exc:
        return None, f"the saved queue could not be read ({_clamp_text(str(exc), 200)})"


def _record_in_queue(outcome: PlayOutcome, root: Path, entry: Optional[QueueEntry],
                     at: Optional[int], problem: str) -> None:
    """Put the track that is playing into the saved queue at `at`; any failure goes in outcome.queue_problem.

    Called by: play_target().
    """
    if entry is None:
        outcome.queue_problem = "this result has no usable video ID, so it is not in the saved queue"
        return
    if at is None:
        outcome.queue_problem = problem
        return
    try:
        outcome.queued_at, outcome.queue_size = PersistentQueue(root).insert(at, [entry])
    except (YTMusicWrapperError, OSError) as exc:
        outcome.queue_problem = f"it could not be added to the saved queue ({_clamp_text(str(exc), 200)})"


def play_target(target: str, *, video: bool = False, skip_current: bool = False,
                pause_at_start: bool = False, explicit: Optional[str] = None,
                may_offer: bool = False, cookies_given: bool = False,
                queue_root: Optional[Path] = None,
                queue_entry: Optional[QueueEntry] = None) -> PlayOutcome:
    """Play `target` in the kept-alive mpv with the right login: anonymous first.

        explicit       --cookies, or MPV_YTDL_COOKIES you set yourself
        may_offer      with NO saved login, "sign in now?" may be asked after a
                       sign-in error
        cookies_given  --cookies was given (as in play_kept_alive: a note
                       says a running mpv keeps its own login)
        queue_root     the library folder whose saved queue the track joins: right after the track
                       playing now (first when none is), in mpv's playlist and in the saved queue alike,
                       but only once it plays. None = play only, add nothing (`play --no-queue`)
        queue_entry    what to put in the saved queue (queue_entry_for)
        (the rest as in play_kept_alive)

    1. A login is given only to a NEW mpv that will stream (_stream_login),
       so a local file or a running player never asks for a password.
    2. If the track then fails with a sign-in error, you may restart the
       player with your saved login (_login_after_sign_in_error); the
       result then has login_retry=True.
    Called by: _cmd_play() (`play`), services.play_result() (the window).
    """
    new_mpv = not player_status(details=False).running
    text = _stream_login([target], explicit=explicit, new_mpv=new_mpv)
    queueing = queue_root is not None
    at, problem = _queue_place(queue_root) if queue_root is not None else (None, "")
    with _mpv_login_env(text):
        outcome = play_kept_alive(target, video=video, skip_current=skip_current,
                                  pause_at_start=pause_at_start, cookies_given=cookies_given,
                                  insert_next=queueing)
    if outcome.playing:
        if queue_root is not None:
            _record_in_queue(outcome, queue_root, queue_entry, at, problem)
        return outcome
    retry = _login_after_sign_in_error(outcome.probe_msg, outcome.stderr_tail,
                                       explicit=explicit or text, may_offer=may_offer)
    if retry is None:
        return outcome
    player_quit()
    with _mpv_login_env(retry):
        outcome = play_kept_alive(target, video=video, pause_at_start=pause_at_start, insert_next=queueing)
    outcome.login_retry = True
    if outcome.playing and queue_root is not None:
        _record_in_queue(outcome, queue_root, queue_entry, 0, "")      # a new player: nothing was playing
    return outcome


def play_private(target: str, *, video: bool = False, explicit: Optional[str] = None,
                 may_offer: bool = False) -> None:
    """`play --no-keep-alive`: play `target` in a private mpv and wait, anonymous first.

    A private mpv is always new, so a login is opened only if `target` is
    a stream (_stream_login). If it fails with a sign-in error, you may
    start it again with your saved login. Otherwise the usual explanation
    is printed and ForegroundStartFailed (a YTMusicWrapperError) raised.
    Called by: _cmd_play() (`play --no-keep-alive`).
    """
    text = _stream_login([target], explicit=explicit, new_mpv=True)
    try:
        with _mpv_login_env(text):
            play_with_mpv(target, audio_only=not video, report=False)
        return
    except ForegroundStartFailed as failed:
        retry = _login_after_sign_in_error(failed.probe, failed.stderr_tail,
                                           explicit=explicit or text, may_offer=may_offer)
        if retry is None:
            failed.report()
            raise
    get_ui().say("Starting the private mpv again with your saved login...", error=True)
    with _mpv_login_env(retry):
        play_with_mpv(target, audio_only=not video)


def play_kept_alive(target: str, *, video: bool = False, skip_current: bool = False,
                    pause_at_start: bool = False, cookies_given: bool = False,
                    insert_next: bool = False) -> PlayOutcome:
    """Add `target` to the kept-alive mpv (starting it if needed) and check that it plays.

        video           show video (only when mpv has to be started)
        skip_current    then skip the track that was playing before
        pause_at_start  then pause it
        cookies_given   a login was chosen for this command (mpv keeps the
                        login it started with; a note says so)
        insert_next     put it right after the track playing now instead of at the end of
                        mpv's playlist

    Notes about mpv itself go to the user interface (get_ui().say); the
    rest is in the returned PlayOutcome.
    Called by: play_target() (`play` and the window's Play button).
    """
    was_playing_before = False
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
        result = PlayOutcome(outcome=session.append_and_verify(target, insert_next=insert_next),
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

    Called by: _run_module_command().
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

    Called by: _run_module_command().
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


def _print_json(data: Any) -> None:
    """Print data as JSON, escaping invisible characters.

    Called by: the commands that have a --json mode, in cli, commands_convert, commands_download,
        commands_notes, commands_player, commands_queue, commands_update.
    """
    print(_json_text(data))


def _json_text(data: Any) -> str:
    """`data` as indented JSON text, with invisible characters escaped (as --json prints it).

    Called by: _print_json(), services.lookup() and services.charts() (the window).
    """
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    return _JSON_UNSAFE_RE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)
