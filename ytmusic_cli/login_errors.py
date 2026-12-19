"""ytmusic_cli/login_errors.py: which download and stream errors a login can fix.

Overview: Beginner Guide, chapter "ytmusic_cli/login_errors.py".
"""


import re
import sys
import threading
from typing import Optional

from .constants import (
    _MAX_PROMPT_INVALID,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ToolMessage, _trace, _validate_prompt_input,
)
from .ui import get_ui
from .ui import _PROMPT_LOCK


# State for the sign-in question. _cookie_fallback_for_run becomes True when
# the user answers "yes, for the rest of this run"; from then on every error
# in _LOGIN_ERRORS is retried with the login without asking again.
# The login offered is your SAVED login for downloads when you have one
# (opened once per run, so its password is asked at most once:
# _fallback_opened), else the Firefox login (_COOKIE_FALLBACK_BROWSER).
_COOKIE_FALLBACK_BROWSER = "firefox"
_cookie_fallback_for_run = False
_cookie_hint_shown = False
_fallback_opened: Optional[str] = None
_fallback_open_failed = False

# Every download or stream error is sorted into one of three kinds
# (_classify_error):
#   login    a YouTube login can fix it (_LOGIN_ERRORS): you may be offered one
#   other    a login cannot fix it (_OTHER_ERRORS, or the tool's own message)
#   unknown  in neither table. YouTube may have reworded a message, or yt-dlp
#            may have broken. It is reported LOUDLY (_warn_unrecognised) and
#            then treated like a sign-in error, so you are still offered your
#            login, in case it was a reworded sign-in message.
#            Also unknown: text that matches only _OTHER_ERRORS but still
#            speaks of signing in (_STRONG_SIGN_IN, _WEAK_SIGN_IN), e.g. "Video unavailable.
#            Log in to verify your age". Before, such a reworded sign-in
#            message was quietly reported as "removed or unavailable".
# The tables are checked in order (first match wins, case ignored):
# _NETWORK_FIRST, then _LOGIN_ERRORS, then _OTHER_ERRORS. _LOGIN_ERRORS comes
# before _OTHER_ERRORS, so "Video unavailable ... sign in to confirm you're
# not a bot" counts as a sign-in error. _NETWORK_FIRST comes before both: a
# proxy or firewall that refuses the connection also says "403" ("Tunnel
# connection failed: 403 Forbidden"), and that is no reason to offer a login
#.
# tests/test_14_logins.py (section 8) holds real error wordings that must
# keep sorting correctly; with --network, the stress test (H15) checks that
# a real age-restricted video still gives a wording found here.

# Connection refusals that are not YouTube's: a proxy or firewall in between
# said no. Checked before _LOGIN_ERRORS because these texts can contain "403".
# The wordings: requests/urllib3 ("Unable to connect to proxy", "ProxyError",
# "Tunnel connection failed: 403 Forbidden"), Python's urllib (the same tunnel
# text) and curl ("CONNECT tunnel failed, response 403"); 407 is a proxy that
# wants its own password. Each entry: (regular expression, what went wrong).
_NETWORK_FIRST: tuple[tuple[str, str], ...] = (
    (r"unable to connect to proxy|proxy ?error|tunnel connection failed|connect tunnel failed"
     r"|proxy authentication required|\b407\b",
     "a network problem: a proxy or firewall refused the connection (not YouTube)"),
)

# Errors where signing in can help. Each entry: (regular expression, the
# reason the question shows, a note on when a login really helps, or "").
_LOGIN_ERRORS: tuple[tuple[str, str, str], ...] = (
    (r"\b403\b", "YouTube refused the download (403)", ""),
    (r"confirm your age|inappropriate for some users",
     "YouTube wants to confirm your age",
     "This only works if that account is accepted by YouTube as an adult."),
    (r"confirm you.?re not a bot", "YouTube wants to check that you are not a bot", ""),
    (r"members[- ]only|join this channel|channel.?s members",
     "this track is for channel members only",
     "This only works if that account is a member of the channel."),
    (r"music premium", "this track needs YouTube Music Premium",
     "This only works if that account has Music Premium."),
    (r"private video", "this is a private video",
     "This only works if that account was given access."),
    (r"--cookies-from-browser or --cookies|login required|sign in to",
     "YouTube says this needs a signed-in account", ""),
)

# Failures of the connection or the server, not of the video: a dropped connection,
# a TLS (certificate) error, or an HTTP 5xx / 429 from the server. Their text can
# still contain a sign-in WORD by chance: a certificate error says "verify", a 429
# can link yt-dlp's cookies FAQ, a 503 can say "bot protection". So these stay
# "other" even then (see _classify_error). A sign-in PHRASE still makes them unknown.
_TRANSPORT_ERRORS = (r"timed? ?out|name resolution|name or service not known|connection (reset|refused|aborted)"
                     r"|network is unreachable|getaddrinfo|ssl|certificate|remote end closed|incompleteread"
                     r"|http error 5\d\d|http error 429|too many requests|unable to download webpage"
                     r"|did not get any data|fragment")

_OTHER_ERRORS: tuple[tuple[str, str], ...] = (
    (r"in your country|geo.?restrict", "blocked in your country"),
    (r"requested format is not available|unable to extract|signature|\bnsig\b"
     r"|js.?runtime|player response",
     "yt-dlp found no playable audio (most often YouTube is limiting this connection; "
     "else an old yt-dlp or no JavaScript runtime)"),
    (r"video unavailable|no longer available|has been removed|been terminated"
     r"|not available|copyright|http error 404",
     "the video is removed or unavailable"),
    (r"live event will begin|premieres? in|is_upcoming|live stream recording",
     "the video is not out yet, or is a live stream"),
    (_TRANSPORT_ERRORS, "a network problem, or YouTube is limiting requests"),
    (r"ffmpeg|ffprobe|postprocess|conversion failed",
     "converting the audio failed (ffmpeg)"),
    (r"no space left|read-only file system|permission denied",
     "the file could not be written"),
    (r"unsupported url|not a valid url|incomplete youtube id",
     "the link is not one yt-dlp can use"),
)

# Words of a sign-in request. An error that matches _OTHER_ERRORS but also uses
# one of these may be a reworded sign-in message, so it is treated as unknown
# (loud, and the login is offered). "account" is left out on purpose: "the
# account associated with this video has been terminated" is a real "other".
# Split in two. A PHRASE ("log in", "sign in", "age restricted") always counts.
# A plain WORD ("verify", "cookies", "bot", "human", "anonymous") also appears in
# network and server errors, so it counts only for video errors, never for
# _TRANSPORT_ERRORS (see _classify_error).
_STRONG_SIGN_IN = r"\blog(?:ged)?[- ]?in\b|\bsign(?:ed)?[- ]?in\b|\bage[- ]?restrict"
_WEAK_SIGN_IN = r"\bverify\b|\b(?:ro)?bot\b|\bhuman\b|\bcookies?\b|\banonymous\b"

_UNRECOGNISED = ("YouTube or yt-dlp gave an error this tool does not recognise",
                 "A login helps only if this was a reworded sign-in message.")
# Put in front of the message of a track that failed with an unknown error,
# so a failure list (and `download --status`) shows it too.
_UNRECOGNISED_TAG = "[unrecognised error: update yt-dlp]"
_warned_unrecognised: set[str] = set()
_WARN_LOCK = threading.Lock()


# What YouTube's connection limit looks like in yt-dlp's text. "Sign in to confirm you're not a bot" is NOT
# here: that is a login question, answered by signing in, not by waiting.
_RATE_LIMITED = (r"requested format is not available|http error 429|\b429\b.{0,30}too many requests|"
                 r"too many requests|rate[- ]?limit")


def _looks_rate_limited(message: object) -> bool:
    """True when a download error looks like YouTube limiting this connection (a wait helps, a retry now does not).

    Matches "Requested format is not available" (what yt-dlp says when YouTube offers no audio to a limited
    connection), HTTP 429 and "too many requests". Text this tool wrote itself never matches, and neither
    does anything but text. Never raises.
    Called by: DownloaderSession._note_rate_limited_locked(), DownloaderSession._claimable_questions_locked().
    """
    if isinstance(message, _ToolMessage) or not isinstance(message, str):
        return False
    return re.search(_RATE_LIMITED, message[:2000], re.IGNORECASE) is not None


def _classify_error(message: str) -> tuple[str, str, str]:
    """Sort a download or stream error: (kind, reason, note). Prints nothing.

        kind     "login", "other" or "unknown" (see the tables above)
        reason   e.g. "YouTube wants to confirm your age"
        note     when a login really helps, or ""
    Example: "ERROR: [youtube] x: Video unavailable" -> ("other", "the video
    is removed or unavailable", ""). A _ToolMessage (written by this tool,
    not YouTube) is always "other". Empty text is no error at all, so
    "other" too; a failure without text is reported by _download_one() as
    "yt-dlp failed without saying why", which is "unknown".
    Called by: _login_problem(), _download_to_staging(), commands_player._login_after_sign_in_error(),
    commands_download._describe_question(), _residual_note().
    """
    if isinstance(message, _ToolMessage):
        return "other", "this tool stopped the download", ""
    text = str(message or "")
    if not text.strip():
        return "other", "no error was given", ""
    for pattern, reason in _NETWORK_FIRST:
        if re.search(pattern, text, re.IGNORECASE):
            return "other", reason, ""
    for pattern, reason, note in _LOGIN_ERRORS:
        if re.search(pattern, text, re.IGNORECASE):
            return "login", reason, note
    for pattern, reason in _OTHER_ERRORS:
        if re.search(pattern, text, re.IGNORECASE):
            if re.search(_STRONG_SIGN_IN, text, re.IGNORECASE):
                break
            if pattern == _TRANSPORT_ERRORS:
                return "other", reason, ""
            if re.search(_WEAK_SIGN_IN, text, re.IGNORECASE):
                break
            return "other", reason, ""
    return "unknown", *_UNRECOGNISED


def _residual_note(message: str) -> str:
    """A one-line note for a connection or server error that also has a sign-in WORD, else "".

    Such an error is "other" (no login is offered), so the user is told here why,
    instead of a silent non-offer. Empty for every other error, and for an error with a
    sign-in PHRASE (that one is "unknown" and loud on its own).
    Called by: playback._playback_failed_hint(), download._download_to_staging().
    """
    if _classify_error(message)[0] != "other" or re.search(_STRONG_SIGN_IN, message, re.IGNORECASE):
        return ""
    if not re.search(_TRANSPORT_ERRORS, message, re.IGNORECASE):
        return ""
    word = re.search(_WEAK_SIGN_IN, message, re.IGNORECASE)
    if word is None:
        return ""
    return ("Note: this is a connection or server problem, not a sign-in request. "
            "Its text contains the word '%s', so no login was offered." % word.group(0).lower())


def _warn_unrecognised(message: str) -> None:
    """Say LOUDLY that an error was not recognised, and what to do. Once per wording per run.

    The message itself is shown (cleaned and cut short) so you can see
    what changed; the trace gets only the fact, never the text.
    "Wording" ignores the video ID, links and numbers, so a whole album
    failing the same way gives one warning, not one per track.
    Called by: _login_problem(), commands_player._login_after_sign_in_error().
    """
    text = _clamp_text(str(message or ""), 300) or "(yt-dlp gave no error text)"
    key = re.sub(r"https?://\S+|\[[^\]]*\]\s*[\w-]+:|\d+", "#", text.lower())[:120]
    with _WARN_LOCK:
        if key in _warned_unrecognised:
            return
        _warned_unrecognised.add(key)
    _trace("_warn_unrecognised", "an error this tool does not recognise (see the warning)")
    get_ui().say(
        "\n!! UNRECOGNISED ERROR from YouTube or yt-dlp:\n"
        f"!!   {text}\n"
        "!! This tool cannot tell whether signing in would help. YouTube may have\n"
        "!! reworded a message, or yt-dlp may be out of date. What to do:\n"
        "!!   1. Update yt-dlp:  python -m pip install --upgrade yt-dlp\n"
        "!!      then re-lock:   python tools/lock_dependencies.py\n"
        "!!   2. If it happens again, add the wording to ytmusic_cli/login_errors.py:\n"
        "!!      _LOGIN_ERRORS if a login fixes it, else _OTHER_ERRORS.\n", error=True)


def _login_problem(message: str) -> Optional[tuple[str, str]]:
    """If a login might fix this error: (reason, note). If a login cannot: None.

    Example: "Sign in to confirm your age" -> ("YouTube wants to confirm your
    age", "This only works if that account is accepted ... as an adult.").
    "not available in your country" -> None (a login does not help there).
    An unrecognised error is warned about loudly (_warn_unrecognised) and
    returns _UNRECOGNISED, so the login is still offered.
    Called by: _download_one(), _download_to_staging().
    """
    kind, reason, note = _classify_error(message)
    if kind == "other":
        return None
    if kind == "unknown":
        _warn_unrecognised(message)
    return reason, note


def _ask_cookie_fallback(interactive: bool,
                         problem: tuple[str, str] = ("YouTube refused the download (403)", ""),
                         saved: Optional[str] = None) -> bool:
    """After a sign-in error: may this download retry with a login?

        interactive   False without a terminal or with --yes: never ask
        problem       (reason, note) from _login_problem(), shown in the
                      question, e.g. ("YouTube wants to confirm your age",
                      "This only works if that account is accepted ...")
        saved         your saved login for downloads, or None; when given it
                      is the login offered, else the Firefox login is
    A login is never used unasked. Three answers: yes for this track, yes
    for the rest of this run (every later recognised sign-in error is then
    retried without asking; an unrecognised error is still asked about
    each time, as it may not need a login at all), no. Without a terminal (or with --yes) the answer is
    no, and a one-time hint says how to allow it.

    Called by: _download_one().
    """
    global _cookie_fallback_for_run, _cookie_hint_shown
    browser = _COOKIE_FALLBACK_BROWSER
    reason, note = problem
    if saved is not None:
        from .cookie_files import _describe_cookie_text
        which = f"your saved login ({_describe_cookie_text(saved)})"
        allow = f"--cookies {saved}"
    else:
        which, allow = f"your {browser} login", f"--cookies {browser} (or a saved cookie profile)"
    with _PROMPT_LOCK:
        if _cookie_fallback_for_run and problem != _UNRECOGNISED:
            return True
        if not interactive:
            if not _cookie_hint_shown:
                _cookie_hint_shown = True
                print(f"  [login] {reason}. {which[:1].upper()}{which[1:]} was NOT used. To allow "
                      f"it, rerun with {allow}, or run in a terminal to be asked.", file=sys.stderr)
            return False
        print("\n" + "=" * 60)
        print(reason.upper())
        print("=" * 60)
        if saved is not None:
            print(f"  The download was tried without a login. Retrying with {which}")
            print("  often works (a saved keyring login asks its password once per run).")
        else:
            print(f"  Retrying with your {browser} login often works. It lets yt-dlp read")
            print(f"  {browser}'s YouTube cookies and send them to YouTube: the Google")
            print(f"  account signed in to YouTube in the {browser} profile you used last.")
        if note:
            print(f"  {note}")
        print("  [1] Yes, for this track  [2] Yes, for the rest of this run  [3] No")
        invalid = 0
        while True:
            try:
                raw = input("Choice [1/2/3]: ")
            except EOFError:
                print("(no input; not using the login)", file=sys.stderr)
                return False
            if raw == "":
                print("(empty input; not using the login)", file=sys.stderr)
                return False
            choice = _validate_prompt_input(raw, ("1", "2", "3"))
            if choice is None:
                invalid += 1
                if invalid >= _MAX_PROMPT_INVALID:
                    print("(too many invalid answers; not using the login)",
                          file=sys.stderr)
                    return False
                print("Please enter 1, 2, or 3.")
                continue
            if choice == "2":
                _cookie_fallback_for_run = True
            return choice in ("1", "2")


def _fallback_login(saved: Optional[str]) -> Optional[str]:
    """The login to retry with, ready for yt-dlp: the Firefox login, or your saved one opened.

    A saved keyring login is opened once per run (its password asked once)
    and reused for every later retry; if it cannot be opened, that is said
    once and no retry is made for the rest of the run (None).
    Called by: _download_one().
    """
    global _fallback_opened, _fallback_open_failed
    if saved is None:
        return _COOKIE_FALLBACK_BROWSER
    from .signin import _open_login
    with _PROMPT_LOCK:
        if _fallback_opened is None and not _fallback_open_failed:
            try:
                _fallback_opened = _open_login(saved)
            except YTMusicWrapperError as exc:
                _fallback_open_failed = True
                print(f"  [login] your saved login could not be opened: {exc}", file=sys.stderr)
        return _fallback_opened
