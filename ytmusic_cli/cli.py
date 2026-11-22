"""ytmusic_cli/cli.py: the command line: argparse setup and main().

main() is what 13.0.0.py calls. It parses the arguments, applies the
login choice, runs the command from commands_*.py (or cookies_command.py for
`cookies`), and prints errors cleanly.

Sections in this file (same numbers as in 12.2.1):
    13. ARGPARSE PLUMBING
    15. MAIN
"""


import argparse
import atexit
import contextlib
import difflib
import os
import re
import signal
import sys
import time
from pathlib import Path
from typing import Any, Optional

from .constants import (
    __version__, _ALBUM_FILL_MODES, _BROWSERS, _DEFAULT_LIBRARY, _MAX_INDEX, _MAX_LIMIT,
    _MAX_PARALLEL, _MAX_START, AUDIO_FORMATS, DOWNLOAD_KINDS, PROG, QUEUE_KINDS, SEARCH_KINDS,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _is_valid_id, _looks_like_id_or_url, _safe_terminal_text, _strip_control,
    _trace, _validate_mpv_ytdl_options, _ytdlp_isolated, normalize_kind, song_url,
)
from .help_text import _print_help, HELP_TOPICS
from .secret_files import sanitize_and_validate_auth_path
from .storage import library_root_from_arg, PersistentQueue
from .mpv_cleanup import _reap_orphan_mpv
from .cookie_files import _parse_cookie_source
from .downloader_state import _show_notice_banners
from .signin import _prepare_login
# The modules that do the work of one command (downloading, playback, the
# YouTube Music client, ...) are imported inside main(), in the branch of the
# command that needs them, so a command only loads its own code (13.0.0).


# ============================================================================
# 13. ARGPARSE PLUMBING
# ============================================================================


def _positive_int(value: str, maximum: int) -> int:
    """Turn option text into a whole number from 1 to `maximum`.

    argparse shows the ArgumentTypeError text to the user.

    Called by: _index_arg(), _limit_arg(), _parallel_arg(), _start_arg().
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
    """Check --kind for `queue add`: song, album or playlist.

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
    """Check --kind for `download`: song, album or playlist.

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
    """Check --format: m4a, opus, mp3 or best.

    Used by: argparse, for the options set up in _build_parser().
    """
    key = _strip_control(value).strip().lower()
    if key not in AUDIO_FORMATS:
        raise argparse.ArgumentTypeError(
            f"invalid --format: '{value}'. Choose from: {', '.join(AUDIO_FORMATS)}"
        )
    return key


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
    def error(self, message: str):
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
        message = _safe_terminal_text(message)       # it can quote what you typed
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

    Both land in args.mpv_cookies; main() copies it to MPV_YTDL_COOKIES.
    Called by: _build_parser() for play, queue play and queue sync.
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
                    help="song, album or playlist (default: song)")
    qa.add_argument("--index", type=_index_arg, default=1,
                    help="Which search result to add, 1-based (default: 1)")
    qa.add_argument("--limit", type=_limit_arg, default=100,
                    help="Max playlist tracks to add (default: 100)")
    _add_album_fill_opt(qa)
    _add_search_reuse_opts(qa, allow_from_cache=True)
    _add_library_opts(qa)
    _add_output_opts(qa)

    ql = qsub.add_parser("list", aliases=["show"],
                         help="Print the queue (marks the track playing now)")
    ql.add_argument("--watch", action="store_true",
                    help="Subscribe to mpv's playlist and reprint the queue "
                         "whenever it changes. Ctrl-C stops.")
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

    qp = qsub.add_parser("play", help="Sync the queue to a running mpv session")
    _add_queue_play_opts(qp)
    qs = qsub.add_parser("sync", help="Alias for `queue play` (same options)")
    _add_queue_play_opts(qs)

    dl = sub.add_parser("download", help="Download a song, album, or playlist")
    dl.add_argument("target", nargs="?",
                    help="Search phrase, ID or URL (omit with --use-last / --from-cache)")
    dl.add_argument("--kind", type=_download_kind_arg, metavar="KIND", default="song",
                    help="song, album or playlist (default: song)")
    dl.add_argument("--index", type=_index_arg, default=1,
                    help="Which search result to download, 1-based (default: 1)")
    dl.add_argument("--limit", type=_limit_arg, default=100,
                    help="Max playlist tracks to download (default: 100)")
    _add_album_fill_opt(dl)
    dl.add_argument("--format", type=_audio_format_arg, default="m4a",
                    help="Audio format: " + ", ".join(AUDIO_FORMATS) + " (default: m4a)")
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
    dl.add_argument("--stop", action="store_true",
                    help="End the background downloader (a track in progress finishes first)")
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
    _add_lookup_subparser(sub, "lyrics", "Get song lyrics")
    _add_lookup_subparser(sub, "related", "Get related / up-next tracks", limit_default=25)

    g = sub.add_parser("suggest", help="Search autocomplete suggestions")
    g.add_argument("query", nargs="+")
    _add_output_opts(g)

    c = sub.add_parser("charts", help="Top charts")
    c.add_argument("--country", default="US")
    _add_output_opts(c)

    return p


# ============================================================================
# 15. MAIN
# ============================================================================

def main(argv: Optional[list[str]] = None) -> int:
    """Program entry point. Returns the exit code (0 = success).

    Order of work:
      1. `_prefetch <socket>` is the internal look-ahead helper, and
         `_downloader` is the background downloader (section 8b).
      2. Parse the command line (_build_parser).
      3. Check --auth, apply the security settings, clean up stray mpv
         processes, forget a dead queue session.
      4. Run the command (see the table at the top of this file).
      5. Turn any error into a short message, unless YTMUSIC_DEBUG is set.

    Called by: the `if __name__ == "__main__":` line at the end of the file.
    """
    raw_args = sys.argv[1:] if argv is None else list(argv)
    # 1. Internal helper mode (started by _spawn_prefetcher, not by users).
    if len(raw_args) == 2 and raw_args[0] == "_prefetch":
        from .playback import _prefetch_loop
        return _prefetch_loop(Path(raw_args[1]))
    if raw_args == ["_downloader"]:
        from .background import _downloader_main
        return _downloader_main()
    # 2. Parse the command line. `args` now holds every option as an attribute.
    args = _build_parser().parse_args(argv)
    _trace("main", "command: " + (" ".join(str(part) for part in (
        args.command, getattr(args, "queue_cmd", None), getattr(args, "cookies_cmd", None))
        if part) or "(none: overview help)"))
    # A download question is waiting, or an album needs --album-fill: say so
    # (stderr), on every command but help and `download --status`.
    if args.command not in (None, "help") and not (
            args.command == "download"
            and (getattr(args, "status", False) or getattr(args, "stop", False))):
        _show_notice_banners()
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception as exc:  # noqa: BLE001 - output then keeps the terminal's own encoding; traced, not hidden
                _trace("main", f"switching output to UTF-8 failed: {type(exc).__name__}")
    # getattr(args, "x", default) is used because not every command defines
    # every option.
    debug = bool(os.environ.get("YTMUSIC_DEBUG"))
    use_json = getattr(args, "json", False)
    auth_path = getattr(args, "auth", None)
    use_tracker = not getattr(args, "no_tracker", False)
    outdir_arg = getattr(args, "outdir", _DEFAULT_LIBRARY)
    # 3. Preparation that every real command needs.
    if auth_path and args.command not in (None, "help"):
        try:
            auth_path = sanitize_and_validate_auth_path(auth_path)
        # 5. Errors. Expected problems print one line. YTMUSIC_DEBUG=1 shows the
        # full traceback instead.
        except YTMusicWrapperError as exc:
            print(f"Error: {_safe_terminal_text(exc)}", file=sys.stderr)
            return 1
    if args.command not in (None, "help"):
        atexit.register(_reap_orphan_mpv)

    def _on_sigterm(signum: int, _frame: Any) -> None:
        """Turn a polite kill signal into a normal exit so cleanup still runs."""
        raise SystemExit(128 + signum)

    with contextlib.suppress(ValueError, OSError):
        signal.signal(signal.SIGTERM, _on_sigterm)

    if args.command not in (None, "help"):
        _validate_mpv_ytdl_options()
        _ytdlp_isolated()

    needs_ytdlp_check = (
        (args.command == "download"
         and not (getattr(args, "status", False) or getattr(args, "stop", False)))
        or args.command == "play"
        or (args.command == "queue" and getattr(args, "queue_cmd", None) in ("play", "sync"))
    )
    if needs_ytdlp_check:
        from .download import _check_ytdlp_version
        _check_ytdlp_version()

    if args.command not in (None, "help"):
        _reap_orphan_mpv()
        try:
            PersistentQueue(library_root_from_arg(outdir_arg)).reconcile_on_startup()
        except Exception as exc:
            if debug:
                print(f"[debug] queue reconciliation skipped: {exc!r}", file=sys.stderr)

    try:
        # 4. Run the command. skip, pause, queue and download have their own
        # functions; the rest are short enough to live below.
        if args.command in (None, "help"):
            _print_help(getattr(args, "topic", None))
            return 0
        # The login for download / play / queue play|sync: --cookies, a "use
        # once" sign-in or your saved default (a saved keyring login asks its
        # password here); with none, a terminal is asked whether to sign in.
        # mpv's helpers read it from MPV_YTDL_COOKIES.
        _prepare_login(args, use_json)
        if args.command == "skip":
            from .commands_player import _cmd_skip
            return _cmd_skip(args, use_json)
        if args.command == "pause":
            from .commands_player import _cmd_pause
            return _cmd_pause(args, use_json)
        if args.command == "queue":
            from .commands_queue import _cmd_queue
            return _cmd_queue(args, use_json)
        if args.command == "download":
            from .commands_download import _cmd_download
            return _cmd_download(args, use_json)
        if args.command == "cookies":
            from .cookies_command import _cmd_cookies
            return _cmd_cookies(args, use_json)
        # Every command below talks to YouTube Music.
        from .commands_player import _print_json, _print_partial_matches
        from .ytmusic_api import YouTubeMusic
        yt = YouTubeMusic(auth=auth_path, use_tracker=use_tracker,
                          library_root=outdir_arg)
        if args.command == "search":
            results = yt.search(" ".join(args.query), kind=args.kind,
                                limit=args.limit)
            if not results:
                if not _looks_like_id_or_url(" ".join(args.query)):
                    _print_partial_matches(yt, " ".join(args.query), args.kind)
                else:
                    print("No results.", file=sys.stderr)
                return 1
            if use_json:
                _print_json([r.to_dict() for r in results])
            else:
                for i, r in enumerate(results, 1):
                    print(f"{i:>2}. {r}")
        # ---- play ----------------------------------------------------------
        # a. find the track (search, or reuse the saved search)
        # b. choose the local file if downloaded, else the stream link
        # c. keep-alive: add it to the shared mpv and check it
        #    --no-keep-alive: play it in a private mpv and wait
        elif args.command == "play":
            from .playback import (
                _playback_failed_hint, _probe_stream_error, MpvSession, play_with_mpv,
            )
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
            if chosen.type in ("album", "artist"):
                raise YTMusicWrapperError(
                    f"Result #{args.index} is an {chosen.type}, which mpv cannot "
                    f"stream directly. Use `{PROG} queue add <link> --kind album` "
                    f"then `{PROG} queue play`, or pick a song."
                )
            local = yt.library_lookup(chosen.id)
            if local is not None:
                target = str(local)
                where = f"local file: {local}"
            else:
                url = chosen.url
                if not url and chosen.type in ("song", "video") and _is_valid_id(chosen.id):
                    url = song_url(chosen.id)
                if not url:
                    raise YTMusicWrapperError(
                        f"Result #{args.index} has no playable URL."
                    )
                target = url
                where = "stream"

            session_before: Optional[MpvSession] = None
            was_playing_before = False
            # For --skip-current: note whether something was playing BEFORE we add
            # the new track.
            if args.keep_alive and args.skip_current:
                session_before = MpvSession.reconnect()
                if session_before is not None:
                    try:
                        was_playing_before = session_before.is_playing()
                    except YTMusicWrapperError:
                        was_playing_before = False
                    finally:
                        session_before.close()
                        session_before = None

            if use_json:
                _print_json({
                    "playing": chosen.to_dict(),
                    "source": "local" if local else "remote",
                    "target": target,
                    "keep_alive": bool(args.keep_alive),
                    "paused": bool(args.pause_at_start),
                })
            else:
                try:
                    print(f"\u25b6  {chosen}  [{where}]")
                except UnicodeEncodeError:
                    print(f">  {chosen}  [{where}]")

            if args.keep_alive:
                session, session_state = MpvSession.refresh(
                    audio_only=not args.video,
                )
                if session_state == "restarted":
                    print("Note: the previous mpv session was gone or not "
                          "responding; started a fresh one.", file=sys.stderr)
                elif session_state == "reused" and getattr(args, "mpv_cookies", None):
                    # The login is fixed when mpv starts, and `play` adds to the
                    # running mpv rather than restarting it.
                    print("Note: --cookies applies when mpv starts. The running mpv "
                          "keeps the login it started with; to change it, run "
                          f"`{PROG} skip --quit` first.", file=sys.stderr)
                try:
                    outcome = session.append_and_verify(target)
                    playing = outcome != "failed"
                    stderr_tail = mpv_state = probe_msg = ""
                    if not playing:
                        stderr_tail = session.stderr_tail()
                        mpv_state = session.debug_state()
                        probe_msg = _probe_stream_error(target)
                    elif (outcome == "queued" and not args.skip_current
                          and not use_json):
                        print("Another track is playing, so this one is queued "
                              f"after it. Run `{PROG} skip` to jump ahead.")
                    if args.pause_at_start and playing:
                        time.sleep(0.3)
                        session.pause_on()
                        if not use_json:
                            print(f"Started paused. Resume with "
                                  f"`{PROG} pause --off`.")
                    if args.skip_current:
                        if was_playing_before and playing:
                            time.sleep(0.4)
                            advanced = session.skip()
                            if not use_json:
                                if advanced:
                                    print("Skipped the track that was playing.")
                                else:
                                    print("Nothing to skip to (already at last).")
                        elif not use_json:
                            print("--skip-current had nothing to skip: nothing "
                                  "was playing when the command started. "
                                  "(The new track is now playing.)",
                                  file=sys.stderr)
                    if not playing and not use_json:
                        print("Queued the track, but mpv is not playing.",
                              file=sys.stderr)
                        _playback_failed_hint(PROG, stderr_tail, mpv_state, probe_msg)
                finally:
                    session.close()
            else:
                if args.skip_current or args.pause_at_start:
                    print("Note: --skip-current and --pause-at-start only "
                          "apply to kept-alive sessions; ignored because "
                          "--no-keep-alive was passed.", file=sys.stderr)
                play_with_mpv(target, audio_only=not args.video)
        elif args.command == "suggest":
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
            # The simple lookup commands share one pattern: pick the matching
            # get_* method from this table, call it, print the result as JSON.
            getter = {
                "song": lambda: yt.get_song(args.id),
                "album": lambda: yt.get_album(args.id),
                "artist": lambda: yt.get_artist(args.id),
                "playlist": lambda: yt.get_playlist(args.id, limit=args.limit),
                "related": lambda: yt.get_related_tracks(args.id, limit=args.limit),
            }[args.command]
            _print_json(getter())
    except YTMusicWrapperError as exc:
        if debug:
            raise
        print(f"Error: {_safe_terminal_text(_clamp_text(str(exc), 500))}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    # Output was piped into a program that stopped reading (e.g. `| head`).
    # Not an error: point stdout at nothing so Python exits quietly.
    except BrokenPipeError:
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
    except Exception as exc:
        if debug:
            raise
        print(f"Unexpected error ({type(exc).__name__}): "
              f"{_clamp_text(str(exc), 500)}\n"
              "Set YTMUSIC_DEBUG=1 to see technical details.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
