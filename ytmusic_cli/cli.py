"""ytmusic_cli/cli.py: the command line: argparse setup and main().

Overview: Beginner Guide, chapter "ytmusic_cli/cli.py".
"""


import argparse
import atexit
import contextlib
import difflib
import os
import re
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, Optional

from .constants import (
    __version__, _ALBUM_FILL_MODES, _BROWSERS, _DEFAULT_LIBRARY, _DL_NUMBER_MAX, _MAX_INDEX, _MAX_LIMIT,
    _MAX_PARALLEL, _MAX_START, ALL_AUDIO_QUALITIES, ALL_CHANNELS, ALL_SAMPLE_RATES, AUDIO_FORMATS, DOWNLOAD_KINDS, EPISODE_ORDERS, PROG, QUEUE_KINDS,
    SEARCH_KINDS, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _safe_terminal_text, _strip_control, _trace,
    _validate_mpv_ytdl_options, normalize_kind,
)
from .tool_commands import _ytdlp_isolated
from .help_text import _print_help, HELP_TOPICS
from .secret_files import sanitize_and_validate_auth_path
from .storage import library_root_from_arg, PersistentQueue
from .keyring_logins import _sweep_dead_owners
from .mpv_cleanup import _reap_orphan_mpv
from .cookie_files import _parse_cookie_source
from .downloader_state import _show_notice_banners
from .signin import _prepare_login
# The modules that do the work of one command (downloading, playback, the
# YouTube Music client, ...) are imported inside main(), in the branch of the
# command that needs them, so a command only loads its own code.
if TYPE_CHECKING:                       # for the type hints only: no import at run time
    from .commands_player import PlayOutcome
    from .ytmusic_api import YouTubeMusic


# ============================================================================
# 13. ARGPARSE PLUMBING
# ============================================================================


def _positive_int(value: str, maximum: int) -> int:
    """Turn option text into a whole number from 1 to `maximum`.

    Called by: _index_arg(), _limit_arg(), _parallel_arg(), _start_arg(), _job_arg().
    """
    try:
        number = int(_strip_control(value).strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from None
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer (>= 1)")
    if number > maximum:
        raise argparse.ArgumentTypeError(f"must be <= {maximum}")
    return number


def _limit_arg(value: str) -> int:
    """Check a --limit value (1 to 500).

    Used by: argparse, for the options set up in _add_lookup_subparser(),
    _build_parser().
    """
    return _positive_int(value, _MAX_LIMIT)


def _parallel_arg(value: str) -> int:
    """Check a --parallel value (1 to 16).

    Used by: argparse, for the options set up in _build_parser().
    """
    return _positive_int(value, _MAX_PARALLEL)


def _index_arg(value: str) -> int:
    """Check an --index value (1 to 500).

    Used by: argparse, for the options set up in _build_parser().
    """
    return _positive_int(value, _MAX_INDEX)


def _job_arg(value: str) -> int:
    """Check a job number for --log (1 to _DL_NUMBER_MAX).

    Used by: argparse, for the options set up in _build_parser().
    """
    return _positive_int(value, _DL_NUMBER_MAX)


def _hours_arg(value: str) -> float:
    """Check a --hours value: a number from _LATER_MIN_HOURS to _LATER_MAX_HOURS (fractions allowed).

    Used by: argparse, for the options set up in _build_parser().
    """
    try:
        number = float(_strip_control(value).strip())
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number of hours: {value!r}") from None
    from .later import later_hours_problem     # only when --hours is given: later.py costs ~10 ms to load
    problem = later_hours_problem(number)
    if problem:
        raise argparse.ArgumentTypeError(problem)
    return number


def _start_arg(value: str) -> int:
    """Check a --start value or a queue position (1 to 10000).

    Used by: argparse, for the options set up in _add_queue_play_opts(),
    _build_parser().
    """
    return _positive_int(value, _MAX_START)


def _kind_arg(value: str) -> Optional[str]:
    """Check --kind for `search` and `play`.

    Used by: argparse, for the options set up in _build_parser().
    """
    try:
        return normalize_kind(value)
    except YTMusicWrapperError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _queue_kind_arg(value: str) -> str:
    """Check --kind for `queue add`: song, album, playlist or podcast.

    Used by: argparse, for the options set up in _build_parser().
    """
    key = _strip_control(value).strip().lower().rstrip("s")
    if key not in QUEUE_KINDS:
        close = difflib.get_close_matches(key, QUEUE_KINDS, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else ""
        raise argparse.ArgumentTypeError(
            f"invalid --kind for queue: '{value}'.{hint} Choose from: {', '.join(QUEUE_KINDS)}"
        )
    return key


def _download_kind_arg(value: str) -> str:
    """Check --kind for `download`: song, album, playlist or podcast.

    Used by: argparse, for the options set up in _build_parser().
    """
    key = _strip_control(value).strip().lower().rstrip("s")
    if key not in DOWNLOAD_KINDS:
        close = difflib.get_close_matches(key, DOWNLOAD_KINDS, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else ""
        raise argparse.ArgumentTypeError(
            f"invalid --kind for download: '{value}'.{hint} Choose from: {', '.join(DOWNLOAD_KINDS)}"
        )
    return key


def _audio_format_arg(value: str) -> str:
    """Check --format / --default-format: one of AUDIO_FORMATS (m4a, mp3, opus, flac, wav, best).

    Used by: argparse, for the options set up in _build_parser().
    """
    key = _strip_control(value).strip().lower()
    if key not in AUDIO_FORMATS:
        raise argparse.ArgumentTypeError(
            f"invalid --format: '{value}'. Choose from: {', '.join(AUDIO_FORMATS)}"
        )
    return key


def _audio_quality_arg(value: str) -> str:
    """Check --quality / --default-quality: one of the qualities any format takes.

    Whether it suits the chosen format is checked by _cmd_download()
    (quality_problem), which can name the format's own choices.
    Called by: _build_parser().
    """
    value = _strip_control(value).strip().lower()
    if value not in ALL_AUDIO_QUALITIES:
        raise argparse.ArgumentTypeError(f"choose from: {', '.join(ALL_AUDIO_QUALITIES)}")
    return value


def _sample_rate_arg(value: str) -> str:
    """Check convert's --sample-rate: auto, 48k, 44.1k, 32k, 22.05k or 16k.

    Whether the format takes it is checked by convert.convert_options() (encoding_problem).
    Called by: _build_parser().
    """
    value = _strip_control(value).strip().lower()
    if value not in ALL_SAMPLE_RATES:
        raise argparse.ArgumentTypeError(f"choose from: {', '.join(ALL_SAMPLE_RATES)}")
    return value


def _channels_arg(value: str) -> str:
    """Check convert's --channels: auto, stereo or mono.

    Whether the format takes it is checked by convert.convert_options() (encoding_problem).
    Called by: _build_parser().
    """
    value = _strip_control(value).strip().lower()
    if value not in ALL_CHANNELS:
        raise argparse.ArgumentTypeError(f"choose from: {', '.join(ALL_CHANNELS)}")
    return value


def _browser_arg(value: str) -> str:
    """Check a --cookies-from-browser value against the known browsers.

    Used by: argparse, for the options set up in _add_mpv_cookie_opt(),
    _build_parser().
    """
    key = _strip_control(value).strip().lower()
    if key not in _BROWSERS:
        raise argparse.ArgumentTypeError(
            f"invalid --cookies-from-browser: '{value}'. Choose from: {', '.join(_BROWSERS)}"
        )
    return key


def _cookie_source_arg(value: str) -> str:
    """argparse check for --cookies: a browser, a saved profile, a file path or none.

    Only the shape is checked here. A file is checked when it is used.
    Called by argparse for download, play and queue play/sync.
    """
    try:
        _parse_cookie_source(value)
    except YTMusicWrapperError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None
    return _strip_control(value).strip()


def _cookie_use_arg(value: str) -> str:
    """argparse check for --for: download, mpv or both.

    Called by argparse for cookies import, use and choose.
    """
    low = value.strip().lower()
    if low not in ("download", "mpv", "both"):
        raise argparse.ArgumentTypeError("--for must be download, mpv or both")
    return low


# Words people type after "queue" that are really player commands,
# mapped to the command they meant. Used by _FriendlyParser.error().
_QUEUE_MISPLACED = {
    "skip": "skip", "next": "skip",
    "pause": "pause", "resume": "pause --off",
    "stop": "skip --quit", "quit": "skip --quit",
    "status": "skip --status",
}


class _FriendlyParser(argparse.ArgumentParser):
    """An argparse parser with more helpful error messages."""
    def error(self, message: str) -> NoReturn:
        """Print the error plus a hint, e.g. "queue skip" -> "run: skip".

        Called by: argparse, when the command line cannot be understood.
        """
        hint = ""
        match = re.search(r"invalid choice: '([^']*)'", message)
        if match:
            word = match.group(1)
            options = [str(c) for a in self._actions if a.choices for c in a.choices]
            close = difflib.get_close_matches(word, options, n=1)
            if self.prog.endswith(" queue") and word.lower() in _QUEUE_MISPLACED:
                hint = (f"\n'{word}' is not a queue command; it controls the "
                        f"player. Run:  {PROG} {_QUEUE_MISPLACED[word.lower()]}")
            elif close:
                hint = f"\nDid you mean '{close[0]}'?"
        self.print_usage(sys.stderr)
        message = _safe_terminal_text(message)
        self.exit(2, f"{self.prog}: error: {message}{hint}\nNeed help? Run:  {PROG} help\n")


def _add_output_opts(sp: argparse.ArgumentParser) -> None:
    """Add --json and --auth to a subcommand.

    default=SUPPRESS means "leave the value alone if not given here", so
    the same options given before the command name still count.

    Called by: _add_lookup_subparser(), _add_queue_play_opts(),
    _build_parser().
    """
    sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                    help="Output raw JSON")
    sp.add_argument("--auth", default=argparse.SUPPRESS,
                    help="Path to ytmusicapi auth file")


def _add_library_opts(sp: argparse.ArgumentParser) -> None:
    """Add --outdir to a subcommand.

    Called by: _add_lookup_subparser(), _add_queue_play_opts(),
    _build_parser().
    """
    sp.add_argument("--outdir", default=argparse.SUPPRESS,
                    help=f"Local library root (default: {_DEFAULT_LIBRARY})")


def _add_keepalive_opts(sp: argparse.ArgumentParser) -> None:
    """Add --keep-alive / --no-keep-alive. Both set args.keep_alive.

    Called by: _add_queue_play_opts(), _build_parser().
    """
    sp.add_argument("--keep-alive", action="store_true", default=True,
                    help="Leave mpv running after the CLI exits (default)")
    sp.add_argument("--no-keep-alive", action="store_false", dest="keep_alive",
                    help="Block until mpv exits")


def _add_search_reuse_opts(sp: argparse.ArgumentParser, *,
                            allow_from_cache: bool = False) -> None:
    """Add --use-last, --refresh and (optionally) --from-cache.

    Called by: _build_parser().
    """
    sp.add_argument("--use-last", action="store_true",
                    help="Reuse the last `search` results")
    sp.add_argument("--refresh", action="store_true",
                    help="Force a fresh search even if cached results exist")
    if allow_from_cache:
        sp.add_argument("--from-cache", action="store_true", dest="from_cache",
                        help="Reuse the last `search` list; --index refers to that list")


def _add_mpv_cookie_opt(sp: argparse.ArgumentParser) -> None:
    """Add --cookies and --cookies-from-browser for commands that start mpv.

    Both land in args.mpv_cookies. _prepare_login() keeps the choice
    (args.mpv_explicit); it reaches mpv as MPV_YTDL_COOKIES only when a new
    mpv streams (commands_player._mpv_login_env).
    Called by: _build_parser() for play, _add_queue_play_opts() for queue play and queue sync.
    """
    sp.add_argument("--cookies", type=_cookie_source_arg, default=None,
                    dest="mpv_cookies", metavar="SOURCE",
                    help="Login for yt-dlp inside mpv: a browser name, a saved "
                         "profile, a cookie file path, or none. Applies when mpv "
                         "starts; run `skip --quit` first if a session is running.")
    sp.add_argument("--cookies-from-browser", type=_browser_arg, default=None,
                    dest="mpv_cookies",
                    help="Same as --cookies, but only for a browser name.")


def _album_fill_arg(value: str) -> str:
    """Check an --album-fill value against _ALBUM_FILL_MODES.

    Used by: argparse, for the options set up in _add_album_fill_opt().
    """
    key = _strip_control(value).strip().lower()
    if key not in _ALBUM_FILL_MODES:
        raise argparse.ArgumentTypeError(
            f"invalid --album-fill: '{value}'. Choose from: {', '.join(_ALBUM_FILL_MODES)}"
        )
    return key


def _add_album_fill_opt(sp: argparse.ArgumentParser) -> None:
    """Add --album-fill to a subcommand.

    Called by: _build_parser().
    """
    sp.add_argument("--album-fill", type=_album_fill_arg, default=None, metavar="MODE",
                    help="When album tracks have no video ID: ask (menu, default), "
                         "playlist (use the album's playlist), loose (fill gaps from "
                         "it), search (search each one), versions (fill from another "
                         "release of the album), none (keep what resolved)")


def _add_queue_play_opts(sp: argparse.ArgumentParser) -> None:
    """Add the options shared by `queue play` and `queue sync`.

    Called by: _build_parser().
    """
    _add_mpv_cookie_opt(sp)
    sp.add_argument("--video", action="store_true",
                    help="Show video instead of audio only")
    sp.add_argument("--start", type=_start_arg, default=1, metavar="N",
                    help="Start at queue entry N, 1-based (default: 1)")
    sp.add_argument("--no-clear", action="store_true",
                    help="Append to the running playlist instead of replacing")
    _add_keepalive_opts(sp)
    _add_library_opts(sp)
    _add_output_opts(sp)


def _add_lookup_subparser(sub: Any, name: str, helptext: str,
                          limit_default: Optional[int] = None,
                          add_library: bool = False) -> None:
    """Add a simple "look this ID up" command such as `song` or `album`.

    Called by: _build_parser().
    """
    sp = sub.add_parser(name, help=helptext)
    sp.add_argument("id", help="ID or full YouTube Music URL")
    if limit_default is not None:
        sp.add_argument("--limit", type=_limit_arg, default=limit_default)
    if add_library:
        _add_library_opts(sp)
    _add_output_opts(sp)


def _build_parser() -> argparse.ArgumentParser:
    """Define every command and option. Returns the parser main() uses.

    Read this to see what a command accepts. The value of an option ends
    up as an attribute on `args`, named after the option unless dest= says
    otherwise (for example --no-keep-alive sets args.keep_alive to False).

    Called by: main().
    """
    p = _FriendlyParser(
        description="YouTube Music CLI with a persistent queue",
        epilog=f"New here? Run:  {PROG} help   (topics: {', '.join(HELP_TOPICS)})",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--json", action="store_true", help="Output raw JSON")
    p.add_argument("--auth", help="Path to ytmusicapi auth file")
    p.add_argument("--no-tracker", action="store_true",
                   help="Disable the yt_tracker.py call-budget checks (see `help tracker`)")
    p.add_argument("--outdir", default=_DEFAULT_LIBRARY,
                   help=f"Local library root (default: {_DEFAULT_LIBRARY})")
    sub = p.add_subparsers(dest="command", required=False)

    h = sub.add_parser("help", help="Beginner guide (topics: " + ", ".join(HELP_TOPICS) + ")")
    h.add_argument("topic", nargs="?", type=str.lower, choices=list(HELP_TOPICS))
    _add_output_opts(h)

    s = sub.add_parser("search", help="Search YouTube Music")
    s.add_argument("query", nargs="+", help="What to search for")
    s.add_argument("--kind", type=_kind_arg, metavar="KIND",
                   help="Filter: " + ", ".join(SEARCH_KINDS))
    s.add_argument("--limit", type=_limit_arg, default=10)
    _add_output_opts(s)

    pl = sub.add_parser("play", help="Play a result (local file preferred)")
    pl.add_argument("query", nargs="*", help="What to search for")
    pl.add_argument("--kind", type=_kind_arg, metavar="KIND", default="songs",
                    help="Result type to play (default: songs)")
    pl.add_argument("--index", type=_index_arg, default=1,
                    help="Which result to play, 1-based (default: 1)")
    pl.add_argument("--video", action="store_true",
                    help="Show video instead of audio only")
    pl.add_argument("--skip-current", action="store_true",
                    help="Skip the track that was playing when the command "
                         "started. Does nothing if nothing was playing.")
    pl.add_argument("--pause-at-start", action="store_true",
                    help="Start paused; resume with `pause --off` (keep-alive only)")
    pl.add_argument("--no-queue", action="store_true",
                    help="Only play it: do not add the track to the saved queue. Without this the track "
                         "goes into the queue right after the one playing (first when none is)")
    _add_search_reuse_opts(pl, allow_from_cache=True)
    _add_keepalive_opts(pl)
    _add_mpv_cookie_opt(pl)
    _add_library_opts(pl)
    _add_output_opts(pl)

    q = sub.add_parser("queue", help="Persistent, editable queue")
    qsub = q.add_subparsers(dest="queue_cmd", required=True)

    qa = qsub.add_parser("add", help="Resolve TARGET and append its tracks")
    qa.add_argument("target", nargs="?",
                    help="Search phrase, ID or URL (omit with --use-last / --from-cache)")
    qa.add_argument("--kind", type=_queue_kind_arg, metavar="KIND", default="song",
                    help="song, album, playlist or podcast (default: song)")
    qa.add_argument("--index", type=_index_arg, default=1,
                    help="Which search result to add, 1-based (default: 1)")
    qa.add_argument("--limit", type=_limit_arg, default=100,
                    help="Max playlist tracks or podcast episodes to add (default: 100)")
    qa.add_argument("--order", choices=EPISODE_ORDERS, default=None,
                    help="For a podcast: newest or oldest episodes first (default: ask, or newest with no one to ask)")
    _add_album_fill_opt(qa)
    _add_search_reuse_opts(qa, allow_from_cache=True)
    _add_library_opts(qa)
    _add_output_opts(qa)

    ql = qsub.add_parser("list", aliases=["show"],
                         help="Print the queue (marks the track playing now)")
    ql.add_argument("--watch", action="store_true",
                    help="Subscribe to mpv's playlist and reprint the queue "
                         "whenever it changes. Ctrl-C stops.")
    ql.add_argument("--refusals", action="store_true",
                    help="Print the saved log of stream links that yt-dlp's safety "
                         "check refused (time, link, reason) instead of the queue.")
    _add_library_opts(ql)
    _add_output_opts(ql)

    qr = qsub.add_parser("remove", help="Delete the Nth entry")
    qr.add_argument("index", type=_start_arg)
    _add_library_opts(qr)
    _add_output_opts(qr)

    qc = qsub.add_parser(
        "clear",
        help="Delete every queue entry except the current track (--all: that one too)",
        description="Empty the queue without asking. By default the track that is "
                    "playing or paused is kept as entry 1; if nothing is playing, "
                    "everything is removed and mpv's playlist is reset.",
    )
    qc.add_argument("--all", action="store_true", dest="clear_all",
                    help="Also remove the track that is playing, and stop mpv")
    _add_library_opts(qc)
    _add_output_opts(qc)

    qsh = qsub.add_parser(
        "shuffle",
        help="Shuffle the queue (the track playing first); --undo puts back the order",
        description="Put the queue in a random order. The track playing now becomes entry 1 "
                    "and keeps playing; mpv's playlist gets the same order when it holds the "
                    "queue. The order from before the first shuffle is kept: --undo puts it "
                    "back (tracks added since stay at the end).",
    )
    qsh.add_argument("--undo", action="store_true",
                     help="Put back the order from before the shuffle")
    _add_library_opts(qsh)
    _add_output_opts(qsh)

    qp = qsub.add_parser("play", help="Sync the queue to a running mpv session")
    _add_queue_play_opts(qp)
    qs = qsub.add_parser("sync", help="Alias for `queue play` (same options)")
    _add_queue_play_opts(qs)

    dl = sub.add_parser("download", help="Download a song, album, or playlist")
    dl.add_argument("target", nargs="?",
                    help="Search phrase, ID or URL (omit with --use-last / --from-cache)")
    dl.add_argument("--kind", type=_download_kind_arg, metavar="KIND", default="song",
                    help="song, album, playlist or podcast (default: song); episodes go to Podcasts/<show>/")
    dl.add_argument("--index", type=_index_arg, default=1,
                    help="Which search result to download, 1-based (default: 1)")
    dl.add_argument("--limit", type=_limit_arg, default=100,
                    help="Max playlist tracks or podcast episodes to download (default: 100)")
    dl.add_argument("--order", choices=EPISODE_ORDERS, default=None,
                    help="For --kind podcast only: newest or oldest episodes first (default: newest)")
    _add_album_fill_opt(dl)
    dl.add_argument("--format", type=_audio_format_arg, default=None,
                    help="Audio format for this download only: " + ", ".join(AUDIO_FORMATS)
                         + " (default: your saved default, else m4a)")
    dl.add_argument("--quality", type=_audio_quality_arg, default=None, metavar="QUALITY",
                    help="Quality for this download only: a bitrate for m4a/mp3/opus (32k ... 320k) "
                         "or a bit depth for flac/wav (16bit, 24bit); auto: YouTube's stream or the "
                         "encoder's choice (default: your saved quality for the format, else a "
                         "balanced one: m4a 128k, mp3 192k, opus 96k, flac/wav 16bit)")
    dl.add_argument("--default-quality", type=_audio_quality_arg, default=None, metavar="QUALITY",
                    help="Save QUALITY as the default for the format in use (each format keeps its own)")
    for removed in ("--sample-rate", "--default-sample-rate", "--channels", "--default-channels"):
        # Removed in 15.0.0 (see `convert`); still parsed, so _cmd_download() can say what to do instead.
        dl.add_argument(removed, default=None, metavar="X", help=argparse.SUPPRESS)
    dl.add_argument("--default-format", type=_audio_format_arg, default=None, metavar="FORMAT",
                    help="Save FORMAT as the default for every later download "
                         "(alone, it only saves; with a TARGET it also downloads)")
    dl.add_argument("--parallel", type=_parallel_arg, default=1,
                    help=f"Simultaneous downloads with --wait, 1-{_MAX_PARALLEL} (default: 1)")
    dl.add_argument("--skip-existing", action="store_true", default=True,
                    help="Ask what to do with tracks already downloaded (default)")
    dl.add_argument("--no-skip-existing", action="store_false", dest="skip_existing",
                    help="Re-download tracks already in the library and replace them")
    dl.add_argument("--yes", action="store_true",
                    help="Never ask and never park a question: keep existing tracks, keep "
                         "YouTube tags on AcoustID mismatch, do not use the browser login")
    dl.add_argument("--wait", action="store_true",
                    help="Download in this terminal and wait (asks questions here) "
                         "instead of using the background downloader")
    dl.add_argument("--status", action="store_true",
                    help="Show the background downloader, its waiting questions and the "
                         "latest reports; in a terminal, answer the questions")
    dl.add_argument("--log", type=_job_arg, default=None, dest="job_log", metavar="JOB",
                    help="Show the warnings a background job logged (kept 48 hours; job numbers "
                         "are in --status)")
    dl.add_argument("--stop", action="store_true",
                    help="End the background downloader (a track in progress finishes first)")
    dl.add_argument("--defer", action="store_true",
                    help="Save the tracks YouTube's limit stopped (\"Requested format is not available\", "
                         "HTTP 429) for later, instead of trying them again now (see --later)")
    dl.add_argument("--hours", type=_hours_arg, default=None, dest="later_hours", metavar="N",
                    help="With --defer: how long the saved tracks wait before --later queues them "
                         "(0.25 to 168; default 6)")
    dl.add_argument("--later", action="store_true",
                    help="Queue everything saved for later in this library, once its wait is over "
                         "(says how long is left if not)")
    dl.add_argument("--now", action="store_true", dest="later_now",
                    help="With --later: queue the saved list even if its wait is not over yet")
    dl.add_argument("--later-clear", action="store_true", dest="later_clear",
                    help="Forget everything saved for later in this library")
    dl.add_argument("--video", action="store_true",
                    help="Keep the video stream too")
    dl.add_argument("--cookies", type=_cookie_source_arg, default=None,
                    dest="cookie_source", metavar="SOURCE",
                    help="Login for this download: a browser name, a saved profile, "
                         "a cookie file path, or none. Default: your saved download "
                         "choice (see `cookies status`).")
    dl.add_argument("--cookies-from-browser", type=_browser_arg, default=None,
                    dest="cookie_source",
                    help="Use cookies from this browser (" + ", ".join(_BROWSERS) + ")")
    dl.add_argument("-q", "--quiet", action="store_true",
                    help="With --wait: suppress the per-track [i/N] progress lines")
    _add_search_reuse_opts(dl, allow_from_cache=True)
    _add_library_opts(dl)
    _add_output_opts(dl)

    tr = sub.add_parser("transfer", help="Downloads and Drive uploads: status, log, stop (same as download --status/--log/--stop)",
                        description="The background downloader runs downloads (threads 1 to 3) and Google Drive uploads "
                                    "(thread 4). This shows or stops it. `download --status`, `--log` and `--stop` do the same.")
    tr_mode = tr.add_mutually_exclusive_group()
    tr_mode.add_argument("--status", action="store_true", help="Threads, uploads, waiting questions and recent jobs (the default)")
    tr_mode.add_argument("--log", type=_job_arg, default=None, dest="job_log", metavar="JOB",
                         help="The warnings a job logged (kept 48 hours; job numbers are in --status)")
    tr_mode.add_argument("--stop", action="store_true", help="End the background downloader (a file in progress finishes first)")
    _add_library_opts(tr)
    _add_output_opts(tr)

    ck = sub.add_parser("cookies", help="Save, choose and import YouTube cookie files")
    cksub = ck.add_subparsers(dest="cookies_cmd", metavar="ACTION")
    cksub.add_parser("status", help="Show the cookie folder, saved profiles and defaults (default)")
    ci = cksub.add_parser("import", help="Copy a cookies.txt export into the cookie folder")
    ci.add_argument("path", help="Path to a Netscape cookies.txt file")
    ci.add_argument("--name", help="Profile name: letters, digits, _ and - (default: file name)")
    ci.add_argument("--force", action="store_true", help="Replace a profile with the same name")
    ci.add_argument("--for", dest="use_for", type=_cookie_use_arg, default=None, metavar="WHERE",
                    help="Also make it the default for: download, mpv or both")
    cu = cksub.add_parser("use", help="Set the default login for download, mpv or both")
    cu.add_argument("source", help="A browser name, a saved profile name, a file path, or none")
    cu.add_argument("--for", dest="use_for", type=_cookie_use_arg, default="both", metavar="WHERE",
                    help="download, mpv or both (default: both)")
    cc = cksub.add_parser("choose", help="Pick a login from a numbered list (needs a terminal)")
    cc.add_argument("--for", dest="use_for", type=_cookie_use_arg, default=None, metavar="WHERE",
                    help="download, mpv or both (asked if omitted)")
    cf = cksub.add_parser("folder", help="Show or change the folder for saved profiles")
    cf.add_argument("path", nargs="?",
                    help="New folder inside your home folder, or 'default' (no argument: show it)")
    cksub.add_parser("encrypt-old", help="Encrypt older unencrypted profiles (NAME.txt) with your password, "
                                         "then delete the plain copies")
    cr = cksub.add_parser("remove", help="Delete a saved profile")
    cr.add_argument("name", help="Profile name")
    cr.add_argument("--yes", action="store_true", help="Delete without asking")
    cksub.add_parser("login", help="Sign in with a browser; use the login once or save it "
                                   "(encrypted, in your keyring)")
    clo = cksub.add_parser("logout", help="Delete a saved login, or --all: every login this tool keeps")
    clo.add_argument("name", nargs="?", help="Name of a saved login (see `cookies status`)")
    clo.add_argument("--all", action="store_true", help="Delete every login this tool keeps")
    clo.add_argument("--yes", action="store_true", help="Delete without asking")
    ck_ub = cksub.add_parser("user-browsers", help="Allow sign-in browsers owned by you, not root "
                                                   "(on/off; off by default; less safe)")
    ck_ub.add_argument("state", nargs="?", choices=["on", "off"], help="on or off")
    ck_keep = cksub.add_parser("keep", help="Let gpg-agent hold a saved login's password 15 minutes "
                                            "(on/off; off by default; no argument shows it)")
    ck_keep.add_argument("state", nargs="?", choices=["on", "off", "test"],
                         help="on, off, or test (checks it works here)")
    ck_auth = cksub.add_parser("auth", help="Show, set or forget (none) the ytmusicapi auth file "
                                            "offered when an album lookup is missing tracks")
    ck_auth.add_argument("path", nargs="?",
                         help="A browser.json made with `ytmusicapi browser`, or none "
                              "(no argument: show it)")

    gd = sub.add_parser("gdrive", help="Sign in to Google Drive (see `help gdrive`)",
                        description="Google Drive sign-in. One permission only: drive.file (files this "
                                    "tool creates). Needs the Keychain; tokens are never kept in a file.")
    gdsub = gd.add_subparsers(dest="gdrive_cmd", metavar="ACTION")
    gdsub.add_parser("status", help="Show who is signed in and when the sign-in lapses (default)")
    gdsub.add_parser("login", help="Sign in with your browser")
    gdo = gdsub.add_parser("logout", help="Revoke the token at Google and delete it here")
    gdo.add_argument("--yes", action="store_true", help="Sign out without asking")
    gfo = gdsub.add_parser("folder", help="Show, set or forget the default Drive folder for uploads")
    gfo.add_argument("name", nargs="?", help="A folder name or ID (omit to show the current one)")
    gfo.add_argument("--clear", action="store_true", help="Forget it (uploads use the built-in name again)")
    gup = gdsub.add_parser("upload", help="Upload audio files (or a folder) to your Google Drive",
                           description="Every file is checked first: audio only, no links, no hidden files, "
                                       "inside your library, at most 2 GiB each, 1000 files and 20 GiB a job. "
                                       "The background downloader does the upload, one file at a time.")
    gup.add_argument("paths", nargs="+", metavar="PATH", help="Files or folders to upload")
    gup.add_argument("--recursive", action="store_true", help="Also go into folders below a folder")
    gup.add_argument("--remote-folder", metavar="NAME_OR_ID", default=None,
                     help="Drive folder to put them in (a name, made if missing, or a folder ID); default: ytmusic-cli")
    gup.add_argument("--allow-outside-library", action="store_true",
                     help="Allow files outside your library folder (every other check still applies)")
    gup.add_argument("--convert-to", dest="convert_to", type=_audio_format_arg, default=None, metavar="FORMAT",
                     help="Convert each file first and upload the converted file: "
                          + ", ".join(f for f in AUDIO_FORMATS if f != "best"))
    gup.add_argument("--quality", type=_audio_quality_arg, default=None, metavar="QUALITY",
                     help="(--convert-to) a bitrate for m4a/mp3/opus or a bit depth for flac/wav")
    keep = gup.add_mutually_exclusive_group()
    keep.add_argument("--keep", action="store_true", help="(--convert-to) keep the local originals (the default)")
    keep.add_argument("--replace", action="store_true",
                      help="(--convert-to) move the local ORIGINALS to your Trash once Drive's copy is verified")
    gup.add_argument("--replace-remote", dest="replace_remote", action="store_true",
                     help="Move an earlier upload of the same name to Drive's trash once the new one is verified")
    gup.add_argument("--yes", action="store_true", help="Upload without asking")
    gup.add_argument("--wait", action="store_true", help="Stay until the upload has finished")
    _add_output_opts(gd)

    sk = sub.add_parser("skip", help="Advance the kept-alive mpv")
    sk.add_argument("--status", action="store_true")
    sk.add_argument("--quit", action="store_true")
    _add_output_opts(sk)

    pz = sub.add_parser("pause", help="Pause / resume the kept-alive mpv")
    mode = pz.add_mutually_exclusive_group()
    mode.add_argument("--on", dest="pause_on", action="store_true")
    mode.add_argument("--off", dest="pause_off", action="store_true")
    mode.add_argument("--status", dest="pause_status", action="store_true")
    _add_output_opts(pz)

    _add_lookup_subparser(sub, "song", "Get song metadata", add_library=True)
    _add_lookup_subparser(sub, "album", "Get album + tracks")
    _add_lookup_subparser(sub, "artist", "Get artist page")
    _add_lookup_subparser(sub, "playlist", "Get playlist + tracks", limit_default=100)
    _add_lookup_subparser(sub, "podcast", "Get podcast + episodes", limit_default=100)
    _add_lookup_subparser(sub, "lyrics", "Get song lyrics")
    _add_lookup_subparser(sub, "related", "Get related / up-next tracks", limit_default=25)

    g = sub.add_parser("suggest", help="Search autocomplete suggestions")
    g.add_argument("query", nargs="+")
    _add_output_opts(g)

    c = sub.add_parser("charts", help="Top charts")
    c.add_argument("--country", default="US")
    _add_output_opts(c)

    nt = sub.add_parser("note", help="Your note on a song, episode, album, playlist, podcast or artist",
                        description="Show, save or delete your note on a song, episode, album, playlist, "
                                    "podcast or artist, named by a link or ID. The window's Notes box shows the same "
                                    "notes. Kept in ~/.config/ytmusic-cli/notes.json (plain text, not "
                                    "encrypted).")
    nt.add_argument("target", nargs="?", help="A link or ID (song, episode, album, playlist, podcast or artist)")
    nt.add_argument("text", nargs="*", help="The note to save (replaces the old one); none: show it")
    nt.add_argument("--clear", action="store_true", help="Delete the note")
    nt.add_argument("--list", action="store_true", help="Every note, newest first")
    nt.add_argument("--copies", choices=("none", "file", "tags", "both"), default=None,
                    help="Archival copies with each downloaded song: a .note.txt beside it (file), its "
                         "comment tag (tags), both, or none (the default); turning them on writes them now")
    nt.add_argument("--export", default=None, metavar="FILE.zip",
                    help="Write your notes (all, or the TARGETs given) and their songs' tracks to a new bundle")
    nt.add_argument("--import", dest="import_from", default=None, metavar="FILE.zip",
                    help="Add a bundle's notes to yours, and its tracks to your library")
    nt.add_argument("--replace", action="store_true",
                    help="(--import) take the bundle's text for a note you have with other text")
    nt.add_argument("--no-audio", action="store_true", help="(--export/--import) notes only, no tracks")
    _add_library_opts(nt)
    _add_output_opts(nt)

    cv = sub.add_parser("convert", help="Change audio files to another format (mp3, m4a, opus, flac, wav)",
                        description="Convert audio files, or the audio files in folders, to another format by "
                                    "re-encoding them with ffmpeg. The new file goes beside the original with the "
                                    "new ending. With --replace the original is deleted, but only after the new "
                                    "file has been checked. Tags and cover art are kept. Converting between lossy "
                                    "formats loses a little quality each time; nothing adds detail that was not there.")
    cv.add_argument("paths", nargs="*", metavar="FILE_OR_FOLDER",
                    help="Files, or folders (their audio files; --recursive for subfolders too)")
    cv.add_argument("--format", type=_audio_format_arg, default=None,
                    help="Convert to: " + ", ".join(f for f in AUDIO_FORMATS if f != "best"))
    cv.add_argument("--quality", type=_audio_quality_arg, default=None, metavar="QUALITY",
                    help="A bitrate for m4a/mp3/opus or a bit depth for flac/wav; auto: the encoder's choice "
                         "(default: m4a 128k, mp3 192k, opus 96k, flac/wav 16bit)")
    cv.add_argument("--sample-rate", type=_sample_rate_arg, default=None, metavar="RATE",
                    help="48k, 44.1k, or lower for smaller files; auto keeps the file's (default: auto)")
    cv.add_argument("--channels", type=_channels_arg, default=None, metavar="CH",
                    help="stereo or mono; auto keeps the file's (default: auto)")
    cv.add_argument("--recursive", action="store_true", help="Also take the audio files in subfolders")
    mode = cv.add_mutually_exclusive_group()
    mode.add_argument("--keep", action="store_true", help="Keep the originals (this run only)")
    mode.add_argument("--replace", action="store_true",
                      help="Delete each original once its new file has been checked (this run only)")
    cv.add_argument("--default-mode", choices=("keep", "replace"), default=None,
                    help="Save keep or replace as the choice for every later run (alone, it only saves)")
    cv.add_argument("--yes", action="store_true", help="Do not ask before Replace deletes originals (for scripts)")
    _add_library_opts(cv)
    _add_output_opts(cv)

    gw = sub.add_parser("gui", help="Open the window (needs PySide6; see `help overview`)",
                        description="Open the YouTube Music window: search, play, the player "
                                    "and the queue. Uses --outdir, --auth and --no-tracker "
                                    "like every command.")
    _add_library_opts(gw)

    up = sub.add_parser("update", help="Check for and install a new version (see `help update`)",
                        description="Fetch the newest version from the project's fixed address, and "
                                    "install it (after asking) only when it is newer and signed by a "
                                    "known key. Exit codes: 0 up to date / installed / cancelled, "
                                    "2 refused, 3 failed, 10 an update is waiting (--check).")
    up_mode = up.add_mutually_exclusive_group()
    up_mode.add_argument("--check", action="store_true",
                         help="Only report; exit 10 when an update is waiting")
    up_mode.add_argument("--dry-run", action="store_true", dest="dry_run",
                         help="Run every check the install runs, then stop; change nothing")
    up.add_argument("--yes", action="store_true",
                    help="Install without asking (needed with --json or without a terminal)")
    _add_output_opts(up)

    return p


# ============================================================================
# 15. MAIN
# ============================================================================

def main(argv: Optional[list[str]] = None) -> int:
    """Program entry point. Returns the exit code (0 = success).

    Order of work (each step is one function below):
      1. _internal_mode(): `_prefetch <socket>` is the internal look-ahead
         helper, and `_downloader` the background downloader (section 8b).
      2. Parse the command line (_build_parser), then _announce_command():
         the trace line, the waiting-question banners, UTF-8 output.
      3. Check --auth, then _prepare_run(): the security settings, stray mpv
         processes, the yt-dlp checks, a dead queue session.
      4. _run_command() runs the command (see the table at the top of the file).
      5. Turn any error into a short message, unless YTMUSIC_DEBUG is set
         (then the full traceback). Ctrl-C exits with 130; output piped into
         a program that stopped reading is not an error (_quiet_closed_pipe).

    Called by: 15.4.6_Mac.py, and this file when run as a program (the last line).
    """
    raw_args = sys.argv[1:] if argv is None else list(argv)
    internal = _internal_mode(raw_args)
    if internal is not None:
        return internal
    args = _build_parser().parse_args(argv)
    _announce_command(args)
    debug = bool(os.environ.get("YTMUSIC_DEBUG"))
    use_json = getattr(args, "json", False)
    auth_path = getattr(args, "auth", None)
    if auth_path and args.command not in (None, "help"):
        try:
            auth_path = sanitize_and_validate_auth_path(auth_path)
        except YTMusicWrapperError as exc:
            print(f"Error: {_safe_terminal_text(exc)}", file=sys.stderr)
            return 1
    # 3-4. Prepare the run, then run the command; 5. errors. Expected problems print one line, and that
    # includes the start-up checks (they used to run before this try, so a refused folder or Ctrl-C there
    # ended in a traceback). YTMUSIC_DEBUG=1 shows the full traceback instead.
    try:
        _prepare_run(args, debug)
        return _run_command(args, use_json, auth_path)
    except YTMusicWrapperError as exc:
        if debug:
            raise
        print(f"Error: {_safe_terminal_text(_clamp_text(str(exc), 500))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        return _quiet_closed_pipe()
    except Exception as exc:  # noqa: BLE001 - the last net: one clean line, exit 1; YTMUSIC_DEBUG re-raises
        if debug:
            raise
        print(f"Unexpected error ({type(exc).__name__}): "
              f"{_clamp_text(str(exc), 500)}\n"
              "Set YTMUSIC_DEBUG=1 to see technical details.", file=sys.stderr)
        return 1


def _internal_mode(raw_args: list[str]) -> Optional[int]:
    """Run an internal helper mode and return its exit code; None for a normal command.

    `_prefetch <socket>` (started by _spawn_prefetcher) and `_downloader`
    (started by _spawn_downloader) are this program starting itself in
    another role; users never type them.
    Called by: main().
    """
    if len(raw_args) == 2 and raw_args[0] == "_prefetch":
        from .playback import _prefetch_loop
        return _prefetch_loop(Path(raw_args[1]))
    if raw_args == ["_downloader"]:
        from .background import _downloader_main
        return _downloader_main()
    return None


def _announce_command(args: argparse.Namespace) -> None:
    """Before a command runs: its trace line, the banners, and UTF-8 output.

    The banners say that a download question is waiting, or that an album
    needs --album-fill (stderr), on every command but help, gui and
    `download --status` / `--stop`. (The window shows its questions itself,
    and started from a shortcut it has no terminal, where the one-time
    album notice would be used up unseen.) Output is switched to UTF-8 (characters
    the terminal cannot show become "?"); if that fails, the terminal's own
    encoding stays and a trace line says so.
    Called by: main().
    """
    _trace("main", "command: " + (" ".join(str(part) for part in (
        args.command, getattr(args, "queue_cmd", None), getattr(args, "cookies_cmd", None))
        if part) or "(none: overview help)"))
    if args.command not in (None, "help", "gui") and not (
            args.command in ("download", "transfer")
            and (getattr(args, "status", False) or getattr(args, "stop", False)
                 or (args.command == "transfer" and getattr(args, "job_log", None) is None))):
        _show_notice_banners()
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError) as exc:  # output then keeps the terminal's own encoding; traced, not hidden
                _trace("main", f"switching output to UTF-8 failed: {type(exc).__name__}")


def _on_sigterm(signum: int, _frame: Any) -> None:
    """Turn a polite kill signal into a normal exit so cleanup still runs. Set by: _prepare_run().
    Called by: _prepare_run().
    """
    raise SystemExit(128 + signum)


def _needs_ytdlp_check(args: argparse.Namespace) -> bool:
    """True for the commands that run yt-dlp: download (not --status/--stop/--defer/--later-clear), play, queue play|sync.

    Called by: _prepare_run().
    """
    return (
        (args.command == "download"
         and not (getattr(args, "status", False) or getattr(args, "stop", False)
                  or getattr(args, "defer", False) or getattr(args, "later_clear", False)))
        or args.command == "play"
        or (args.command == "queue" and getattr(args, "queue_cmd", None) in ("play", "sync"))
    )


def _prepare_run(args: argparse.Namespace, debug: bool) -> None:
    """Step 3: the preparation every real command needs (help needs none).

    Clean-up of lost mpv players at exit (atexit) and now; SIGTERM ends the
    program normally, so clean-up still runs; MPV_YTDL_OPTIONS and yt-dlp's
    isolation are checked; commands that run yt-dlp check its version; a
    queue session whose mpv is gone is forgotten (reconcile_on_startup; a
    failure there never stops a command, but one warning line says so; a
    refused --outdir gets its own line naming the folder problem).
    Called by: main().
    """
    real_command = args.command not in (None, "help")
    if real_command:
        atexit.register(_reap_orphan_mpv)
    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, _on_sigterm)
    if real_command:
        _validate_mpv_ytdl_options()
        _ytdlp_isolated()
    if _needs_ytdlp_check(args):
        from .ytdlp_run import _check_ytdlp_version
        _check_ytdlp_version()
    if real_command:
        _reap_orphan_mpv()
        _sweep_dead_owners()        # opened logins a crashed run left behind (free when there are none)
        outdir_arg = getattr(args, "outdir", _DEFAULT_LIBRARY)
        try:
            queue_root = library_root_from_arg(outdir_arg)
        except YTMusicWrapperError as exc:
            # A refused --outdir is not a queue fault: say what is wrong with the folder. The
            # command itself still reports the same error and stops; this line only makes
            # sure the warning never blames the saved queue for it.
            _trace("_prepare_run", "library folder refused, queue not checked")
            print(f"Warning: the saved queue was not checked at start: {_clamp_text(str(exc), 300)}",
                  file=sys.stderr)
            return
        try:
            PersistentQueue(queue_root).reconcile_on_startup()
        except Exception as exc:  # noqa: BLE001 - the command still runs; the user is told, not left guessing
            _trace("_prepare_run", f"queue reconciliation failed: {type(exc).__name__}")
            print("Warning: could not check the saved queue at start "
                  f"({type(exc).__name__}); `queue list` shows what is saved.", file=sys.stderr)
            if debug:
                print(f"[debug] queue reconciliation skipped: {exc!r}", file=sys.stderr)


def _run_command(args: argparse.Namespace, use_json: bool, auth_path: Optional[str]) -> int:
    """Step 4: run the command and return its exit code. Errors are left to main().

    help prints; the window (gui) chooses its logins itself; every other
    command first gets its login prepared (_prepare_login). skip, pause,
    queue, download and cookies live in their own modules
    (_run_module_command); the rest talk to YouTube Music
    (_run_youtube_command).
    Called by: main().
    """
    if args.command in (None, "help"):
        _print_help(getattr(args, "topic", None))
        return 0
    outdir_arg = getattr(args, "outdir", _DEFAULT_LIBRARY)
    use_tracker = not getattr(args, "no_tracker", False)
    if args.command == "gui":
        return _open_window(outdir_arg, auth_path, use_tracker)
    if args.command == "convert":
        # Local files only (ffmpeg): no login is prepared and nothing is asked of YouTube.
        from .commands_convert import _cmd_convert
        return _cmd_convert(args, use_json)
    if args.command == "update":
        # git and install.py only: no login is prepared and nothing is asked of YouTube.
        from .commands_update import _cmd_update
        return _cmd_update(args, use_json)
    if args.command == "note":
        # Local (notes.json): no login is prepared. auth_path is the checked --auth.
        from .commands_notes import _cmd_note
        return _cmd_note(args, use_json, auth_path)
    # Logins, anonymous first: `download` opens --cookies or a "use once"
    # sign-in here; play and queue play|sync only note your choices, and
    # open a login later, only for a new mpv that streams. Your saved
    # login is offered only after YouTube asks for a sign-in.
    _prepare_login(args, use_json)
    code = _run_module_command(args, use_json)
    if code is not None:
        return code
    from .ytmusic_api import YouTubeMusic
    yt = YouTubeMusic(auth=auth_path, use_tracker=use_tracker, library_root=outdir_arg)
    return _run_youtube_command(yt, args, use_json)


def _open_window(outdir_arg: str, auth_path: Optional[str], use_tracker: bool) -> int:
    """`gui`: open the window and return its exit code.

    The window chooses logins itself (services.play_result and
    services.start_queue, through the same functions as play) and asks its
    questions in dialogs, so it skips _prepare_login. This is the one place
    this package imports the window's package, and only here, so commands
    that never open a window never load PySide6. A missing ytmusic_gui
    folder gives a clear error; any other import problem is raised.
    Called by: _run_command().
    """
    try:
        from ytmusic_gui.launch import run as run_window
    except ImportError as exc:
        if getattr(exc, "name", "") not in ("ytmusic_gui", "ytmusic_gui.launch"):
            raise
        print("Error: the window's code folder (ytmusic_gui) is missing. "
              "Keep it next to 15.4.6_Mac.py.", file=sys.stderr)
        return 1
    return run_window(outdir=outdir_arg, auth=auth_path, use_tracker=use_tracker)


def _run_module_command(args: argparse.Namespace, use_json: bool) -> Optional[int]:
    """Run skip, pause, queue, download, cookies or gdrive (each in its own module); None for any other command.

    Each module is imported only here, when its command runs, so a command
    loads only its own code.
    Called by: _run_command().
    """
    if args.command == "skip":
        from .commands_player import _cmd_skip
        return _cmd_skip(args, use_json)
    if args.command == "pause":
        from .commands_player import _cmd_pause
        return _cmd_pause(args, use_json)
    if args.command == "queue":
        from .commands_queue import _cmd_queue
        return _cmd_queue(args, use_json)
    if args.command == "transfer":
        from .commands_download import _cmd_transfer
        return _cmd_transfer(args, use_json)
    if args.command == "download":
        from .commands_download import _cmd_download
        return _cmd_download(args, use_json)
    if args.command == "cookies":
        from .cookies_command import _cmd_cookies
        return _cmd_cookies(args, use_json)
    if args.command == "gdrive":
        from .commands_gdrive import _cmd_gdrive
        return _cmd_gdrive(args, use_json)
    return None


def _run_youtube_command(yt: "YouTubeMusic", args: argparse.Namespace, use_json: bool) -> int:
    """Run search, play, suggest, lyrics, charts or a lookup (song, album, artist, playlist, podcast, related).

    Called by: _run_command().
    """
    if args.command == "search":
        return _cmd_search(yt, args, use_json)
    if args.command == "play":
        return _cmd_play(yt, args, use_json)
    from .commands_player import _print_json
    if args.command == "suggest":
        out = yt.suggestions(" ".join(args.query))
        if use_json:
            _print_json(out)
        else:
            print("\n".join(out) if out else "No suggestions.")
    elif args.command == "lyrics":
        text = yt.get_lyrics(args.id)
        if use_json:
            _print_json({"lyrics": text})
        else:
            print(text if text else "No lyrics available for this track.")
    elif args.command == "charts":
        _print_json(yt.get_charts(args.country))
    else:
        getter = {
            "song": lambda: yt.get_song(args.id),
            "album": lambda: yt.get_album(args.id),
            "artist": lambda: yt.get_artist(args.id),
            "playlist": lambda: yt.get_playlist(args.id, limit=args.limit),
            "podcast": lambda: yt.get_podcast(args.id, limit=args.limit),
            "related": lambda: yt.get_related_tracks(args.id, limit=args.limit),
        }[args.command]
        _print_json(getter())
    return 0


def _cmd_search(yt: "YouTubeMusic", args: argparse.Namespace, use_json: bool) -> int:
    """`search`: print the numbered results (or JSON); exit code 1 when there are none.

    With no results, a query that is not an ID or link gets "did you mean"
    suggestions (_print_partial_matches).
    Called by: _run_youtube_command().
    """
    from .commands_player import _print_json, _print_partial_matches
    query = " ".join(args.query)
    results = yt.search(query, kind=args.kind, limit=args.limit)
    if not results:
        if not _looks_like_id_or_url(query):
            _print_partial_matches(yt, query, args.kind)
        else:
            print("No results.", file=sys.stderr)
        return 1
    if use_json:
        _print_json([r.to_dict() for r in results])
    else:
        for i, r in enumerate(results, 1):
            print(f"{i:>2}. {r}")
    return 0


def _cmd_play(yt: "YouTubeMusic", args: argparse.Namespace, use_json: bool) -> int:
    """`play`: find the track, choose the local file or the stream, and play it.

      a. find the track (search, or reuse the saved search)
      b. choose the local file if downloaded, else the stream link
         (playable_target); an album, podcast or artist result cannot be streamed (an episode can)
      c. keep-alive: add it to the shared mpv, right after the track playing now, and to the saved
         queue at the same place, and check it (play_target, then _report_kept_alive_play);
         --no-queue plays without touching the saved queue; --no-keep-alive: play it in a
         private mpv and wait (play_private), which never uses the saved queue
    The login (if any) is chosen inside play_target / play_private: only a
    NEW mpv that will stream gets one, your saved login only after a
    sign-in error. Exit code 1 when there is nothing to play.
    Called by: _run_youtube_command().
    """
    from .commands_player import (_print_json, _print_partial_matches, play_private, play_target,
                                  playable_target, queue_entry_for)
    query_str = " ".join(args.query)
    use_last = bool(getattr(args, "use_last", False))
    refresh = bool(getattr(args, "refresh", False))
    from_cache = bool(getattr(args, "from_cache", False))
    if not query_str and not use_last and not from_cache:
        print(
            "Error: play needs a query, --use-last, or --from-cache.\n"
            f"Hint: to resume the persistent queue, run: {PROG} queue play",
            file=sys.stderr,
        )
        return 1
    results = yt.search_or_reuse(
        query_str, args.kind, max(args.index, 10),
        use_last=use_last, refresh=refresh, from_cache=from_cache,
        persist=False,
    )
    if not results:
        if not use_last and not _looks_like_id_or_url(query_str):
            _print_partial_matches(yt, query_str, args.kind)
        else:
            print("No results to play.", file=sys.stderr)
        return 1
    if args.index > len(results):
        raise YTMusicWrapperError(
            f"Only {len(results)} result(s); --index {args.index} is out of range."
        )
    chosen = results[args.index - 1]
    if chosen.type in ("album", "artist", "podcast"):
        raise YTMusicWrapperError(
            f"Result #{args.index} is {'an' if chosen.type != 'podcast' else 'a'} {chosen.type}, which mpv cannot "
            f"stream directly. Use `{PROG} queue add <link> --kind {'podcast' if chosen.type == 'podcast' else 'album'}` "
            f"then `{PROG} queue play`, or pick a song."
        )
    target, local = playable_target(yt, chosen, f"Result #{args.index}")
    where = f"local file: {local}" if local is not None else "stream"
    queueing = bool(args.keep_alive) and not args.no_queue
    payload: dict[str, Any] = {
        "playing": chosen.to_dict(),
        "source": "local" if local else "remote",
        "target": target,
        "keep_alive": bool(args.keep_alive),
        "paused": bool(args.pause_at_start),
        "queue": queueing,
    }
    if use_json:
        if not args.keep_alive:
            _print_json(payload)
    else:
        try:
            print(f"▶  {chosen}  [{where}]")
        except UnicodeEncodeError:
            print(f">  {chosen}  [{where}]")
    explicit = getattr(args, "mpv_explicit", None)
    may_offer = bool(getattr(args, "may_offer", False))
    if args.keep_alive:
        outcome = play_target(
            target, video=args.video, skip_current=args.skip_current,
            pause_at_start=args.pause_at_start,
            explicit=explicit, may_offer=may_offer,
            cookies_given=bool(getattr(args, "mpv_cookies", None)),
            queue_root=yt.library_root if queueing else None,
            queue_entry=queue_entry_for(chosen, target, local) if queueing else None,
        )
        if use_json:
            payload.update(outcome=outcome.outcome, queued_at=outcome.queued_at,
                           queue_size=outcome.queue_size, queue_problem=outcome.queue_problem)
            _print_json(payload)
        else:
            _report_kept_alive_play(outcome, args)
    else:
        if args.skip_current or args.pause_at_start:
            print("Note: --skip-current and --pause-at-start only "
                  "apply to kept-alive sessions; ignored because "
                  "--no-keep-alive was passed.", file=sys.stderr)
        play_private(target, video=args.video, explicit=explicit,
                     may_offer=may_offer)
    return 0


def _report_kept_alive_play(outcome: "PlayOutcome", args: argparse.Namespace) -> None:
    """Say what `play` did in the kept-alive mpv: restarted with a login, queued, paused, skipped, not playing.

    Called by: _cmd_play() (not with --json).
    """
    from .playback import _playback_failed_hint
    if outcome.login_retry:
        print("The player was restarted with your saved login; it keeps "
              f"that login until it closes (`{PROG} skip --quit`).",
              file=sys.stderr)
    if outcome.outcome == "queued" and not args.skip_current:
        print("Another track is playing, so this one "
              + ("plays next" if outcome.queued_at else "is queued after it")
              + f". Run `{PROG} skip` to jump ahead.")
    if outcome.queued_at:
        print(f"Saved queue: number {outcome.queued_at} of {outcome.queue_size}.")
    if outcome.queue_problem:
        print(f"Warning: the track is playing, but {outcome.queue_problem}.", file=sys.stderr)
    if outcome.paused:
        print(f"Started paused. Resume with `{PROG} pause --off`.")
    if args.skip_current:
        if outcome.skipped is True:
            print("Skipped the track that was playing.")
        elif outcome.skipped is False:
            print("Nothing to skip to (already at last).")
        else:
            print("--skip-current had nothing to skip: nothing "
                  "was playing when the command started. "
                  "(The new track is now playing.)",
                  file=sys.stderr)
    if not outcome.playing:
        print("Queued the track, but mpv is not playing.",
              file=sys.stderr)
        _playback_failed_hint(PROG, outcome.stderr_tail,
                              outcome.mpv_state, outcome.probe_msg)


def _quiet_closed_pipe() -> int:
    """Output was piped into a program that stopped reading (e.g. `| head`): exit quietly with 0.

    Not an error. stdout is pointed at /dev/null so Python's own exit does
    not complain about the closed pipe; a failure on the way is traced.
    Called by: main().
    """
    try:
        sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 - the reader of the output went away; traced, not hidden
        _trace("main", f"flushing output failed: {type(exc).__name__}")
    try:
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull_fd, sys.stdout.fileno())
        finally:
            os.close(devnull_fd)
    except Exception as exc:  # noqa: BLE001 - the reader of the output went away; traced, not hidden
        _trace("main", f"redirecting output to /dev/null failed: {type(exc).__name__}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
