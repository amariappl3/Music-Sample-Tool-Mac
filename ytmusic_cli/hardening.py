"""ytmusic_cli/hardening.py: checking and cleaning everything that comes from outside.

Text from the network or the command line, program paths (mpv, yt-dlp,
ffmpeg), private folders, the trace output (_trace), mpv's start options, and
the URL helpers that turn IDs into YouTube links and back. Most other modules
build on these helpers.

Sections in this file (same numbers as in 12.2.1):
    3. HARDENING HELPERS
    5. URL HELPERS
"""


import contextlib
import difflib
import functools
import json
import os
import re
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional
from urllib.parse import parse_qs, urlparse

from .macos import IS_MAC, peer_uid, user_temp_dir
from .constants import (
    _ALLOWED_HOSTS, _AUDIO_EXTS, _CONTROL_RE, _DEFAULT_YTDL_OPTIONS, _ID_PREFIXES,
    _INVISIBLE_RE, _KNOWN_CLIENTS, _MAX_INPUT, _MAX_JSON_BYTES, _MAX_METADATA, _MAX_PROMPT,
    _MAX_STREAM_WAIT, _MIN_YTDLP_VERSION, _others_can_write, _RAW_ID_RE, _STATE_DIR_NAME,
    _TRUSTED_MPV, _TRUSTED_YTDLP, _yt_dlp_installed, _YTDL_ARG_VALUE_RE,
    _YTDL_EXTRACTOR_ARG_KEYS, _YTDLP_BOOTSTRAP, _YTDLP_LAUNCHER_FOR_MPV, BASE_URL,
    SEARCH_KINDS, YTMusicWrapperError,
)


# ============================================================================
# 3. HARDENING HELPERS
# ============================================================================

def _strip_control(value: str) -> str:
    """Remove control characters (newlines, escape codes ...) from text.

    Text from YouTube or from a file could contain terminal escape codes.
    Stripping them keeps output and file names safe.

    Called by: 22 functions, e.g. LastSearch.matches(),
    SearchResult.__str__(), YouTubeMusic.get_charts().
    """
    return _CONTROL_RE.sub("", value or "")


# Characters that can change how a terminal shows text: control codes
# (escape sequences, carriage return ...) and zero-width / text-direction
# marks (U+202E can show "exe.txt" as "txt.exe"). Newline and tab are kept.
_TERMINAL_UNSAFE_RE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")


def _safe_terminal_text(value: Any) -> str:
    """Text safe to print in a terminal: unsafe characters become visible codes.

    Each control or text-direction character is shown as \\xNN or \\uNNNN
    instead of being printed, so an error message about a file name such as
    "\\u202eevil" shows what is really there and cannot reorder or recolour
    your terminal. Newlines and tabs are kept (some messages have several lines).
    Called by: main() and _FriendlyParser.error() (cli.py), for every error message.
    """
    def visible(match: "re.Match[str]") -> str:
        """The escape code for one unsafe character."""
        code = ord(match.group())
        return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"
    return _TERMINAL_UNSAFE_RE.sub(visible, str(value))


def _strip_invisible(value: str) -> str:
    """Remove zero-width and text-direction characters that hide in titles.

    Called by: 5 functions, e.g. _clamp_text(), _looks_like_id_or_url(),
    _sanitize_query().
    """
    return _INVISIBLE_RE.sub("", value or "")


def _safe_int(value: Any, default: int = 0) -> int:
    """Turn `value` into an int; return `default` if that is not possible.

    Called by: LastSearchCache.load(), LibraryIndex._load_locked().
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp_text(value: str, limit: int = _MAX_METADATA) -> str:
    """Clean a piece of text and cut it to at most `limit` characters.

    This is the one function nearly all outside text passes through
    (titles, artist names, error messages) before it is stored or printed.

    Called by: 46 functions, e.g. LastSearchCache.load(),
    LastSearchCache.save(), LibraryIndex._load_locked().
    """
    return _strip_control(_strip_invisible(str(value or ""))).strip()[:limit]


class _ToolMessage(str):
    """A failure message written by this tool itself, not by yt-dlp or YouTube.

    It behaves exactly like a normal string (printed, stored, compared).
    Only its type differs, and login_errors._classify_error() checks that type,
    so the tool's own messages ("refusing a file outside the staging
    folder", a cookie file that cannot be read, ...) are never mistaken for
    an unrecognised YouTube error. Rebuilding the text (an f-string,
    .strip()) gives a plain str again; such a message is then sorted by its
    wording, so at worst it is reported loudly, never hidden.
    Used by: download._run_ytdlp(), _download_once(), _download_one(),
    playback._probe_stream_error().
    """
    __slots__ = ()


def _safe_metadata_value(value: str) -> str:
    """Clean a tag value and make sure it cannot start with "-".

    A value starting with "-" could be mistaken for a command-line option
    by ffmpeg, so the dash is replaced with "_".

    Called by: 6 functions, e.g. QueueEntry.label(), SearchResult.__str__(),
    _download_once().
    """
    cleaned = _clamp_text(value)
    return "_" + cleaned[1:] if cleaned.startswith("-") else cleaned


def _is_valid_id(value: Any) -> bool:
    """True if `value` looks like a YouTube ID (6-128 letters, digits, _ or -).

    Called by: 8 functions, e.g. LastSearchCache.load(),
    LibraryIndex._load_locked(), PersistentQueue._load_locked().
    """
    return isinstance(value, str) and bool(_RAW_ID_RE.match(value))


def _validate_prompt_input(raw: str, choices: tuple[str, ...]) -> Optional[str]:
    """Check one typed answer against the allowed `choices`.

    Returns the cleaned answer, or None if it is not one of the choices.
    Called by: every interactive prompt in this file.
    """
    cleaned = _strip_control(raw).strip().lower()
    if len(cleaned) > _MAX_PROMPT:
        return None
    return cleaned if cleaned in choices else None


def _mpv_parent_dir() -> Path:
    """Where mpv's private ytm-* folders are made: $XDG_RUNTIME_DIR/ytmusic-cli/mpv.

    That runtime folder is in memory and only you can open it; other users
    cannot even see the ytm-* names, unlike in /tmp. Falls back to
    ~/.cache/ytmusic-cli/mpv, and only then to the temp folder (as 12.2.1 did).
    Called by: MpvSession.open_persistent(), _mpv_parent_dirs().
    """
    state = _private_state_dir()
    if state is not None:
        with contextlib.suppress(YTMusicWrapperError):
            return _ensure_private_dir(state / "mpv")
    _trace("_mpv_parent_dir", "no private folder; using the temp folder for mpv")
    return Path(tempfile.gettempdir())


def _mpv_parent_dirs() -> tuple[Path, ...]:
    """Every folder an mpv socket of ours may be in: the current one, and the temp
    folder (an mpv started by 12.2.1 may still be running from there).
    Called by: _safe_socket_path(), _remove_socket_dir().
    """
    return tuple(dict.fromkeys((_mpv_parent_dir().resolve(), Path(tempfile.gettempdir()).resolve())))


def _safe_socket_path(path: Path) -> bool:
    """True if `path` is an mpv socket that only we could have created.

    It must be a socket inside one of _mpv_parent_dirs() (mpv's private ytm-*
    folders are made there by open_persistent), owned by us, and neither it
    nor its folder may be writable by other users.
    Called by: _read_last_socket(), _prefetch_loop().
    """
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if not any(resolved.is_relative_to(parent) for parent in _mpv_parent_dirs()):
        return False
    try:
        st = resolved.stat()
    except OSError:
        return False
    if not stat.S_ISSOCK(st.st_mode):
        return False
    if st.st_uid != os.getuid():
        return False
    if st.st_mode & 0o022:
        return False
    try:
        parent = resolved.parent.stat()
    except OSError:
        return False
    if parent.st_uid != os.getuid() or parent.st_mode & 0o022:
        return False
    return True


def _peer_credentials_ok(sock: socket.socket) -> bool:
    """True if the process on the other end of the socket runs as us.

    Linux: asks SO_PEERCRED; another account, or no answer, is refused.
    Mac (14.2.2, "shadow" stage): asks LOCAL_PEERCRED (macos.peer_uid)
    but still allows the connection; another account is warned about once
    per run, no answer is a trace line (_mac_peer_shadow). The stages are
    explained in ytmusic_cli/macos.py, "WHO IS ON THE OTHER END OF A SOCKET".
    Elsewhere (no way to ask): True.

    Called by: MpvSession._connect(), _dl_connect(), DownloaderSession._handle().
    """
    if not hasattr(socket, "SO_PEERCRED"):
        if IS_MAC:
            _mac_peer_shadow(sock)      # stage 3 (enforce) will be: return peer_uid(sock) == os.getuid()
        return True
    try:
        creds = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
        )
    except OSError:
        return False
    _pid, uid, _gid = struct.unpack("3i", creds)
    return uid == os.getuid()


_mac_peer_warned = False        # the shadow warning is shown once per run


def _mac_peer_shadow(sock: socket.socket) -> None:
    """The Mac's "shadow" peer check: ask macOS who is on the other end, report, never refuse.

    Another account: a warning (once per run; it would be refused at stage
    3). macOS gave no answer: a trace line only, since that is what stage 1
    (test_14_macos.py on a real Mac) is there to rule out.
    Called by: _peer_credentials_ok().
    """
    global _mac_peer_warned
    uid = peer_uid(sock)
    if uid is None:
        _trace("_peer_credentials_ok", "macOS did not say who is on the other end; allowed (shadow check)")
    elif uid != os.getuid():
        _trace("_peer_credentials_ok", "another account is on the other end; allowed (shadow check)")
        if not _mac_peer_warned:
            _mac_peer_warned = True
            _ui().say(f"Warning: a program running as another account (uid {uid}) is on the other "
                      "end of this tool's mpv or downloader socket. It was allowed this time (the "
                      "Mac check only reports so far). If you did not expect this, stop the player "
                      "(skip --quit) and the downloader (download --stop).", error=True)


def _read_small_file(path: Path, limit: int, *, follow_symlinks: bool = False,
                     require_owner: bool = False) -> Optional[bytes]:
    """Read a whole small file safely; return its bytes, or None.

    Refuses anything that is not a regular file or is larger than `limit`.
    follow_symlinks=False refuses a symlink; require_owner=True refuses a
    file owned by someone else. The file is opened once and checked through
    that handle, so it cannot be swapped between the check and the read.

    Called by: 7 functions, e.g. _checked_cookie_file(), _cookies_import(),
    _load_cookie_config().
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    if not follow_symlinks:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        if require_owner and st.st_uid != os.getuid():
            return None
        # Read at most limit + 1 bytes: one extra byte proves "too large".
        chunks: list[bytes] = []
        remaining = limit + 1
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        return data if len(data) <= limit else None
    except OSError:
        return None
    finally:
        os.close(fd)


def _safe_json_load(path: Path) -> Optional[Any]:
    """Load a JSON file with _read_small_file(); None if missing or damaged.

    Called by: the library index, the queue and the last-search cache.
    """
    data = _read_small_file(path, _MAX_JSON_BYTES)
    if data is None:
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return None


def _validate_mpv_ytdl_options() -> None:
    """Warn when MPV_YTDL_OPTIONS names a YouTube client we do not know.

    Called by: _prepare_run(), once per run. It only prints; it changes nothing.
    """
    raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip()
    if not raw:
        return
    match = re.search(r"player_client=([a-z_,]+)", raw)
    if not match:
        return
    unknown = [c for c in match.group(1).split(",") if c and c not in _KNOWN_CLIENTS]
    if unknown:
        _ui().say(f"Warning: MPV_YTDL_OPTIONS names unknown YouTube client(s): "
            f"{', '.join(unknown)}. Known: {', '.join(sorted(_KNOWN_CLIENTS))}. "
            "Unknown values are silently ignored by yt-dlp.", error=True)


# Small memory so each helper program is searched for only once.
_RESOLVED_TOOLS: dict[str, str] = {}
_MPV_YTDL_SUPPORT_CACHE: dict[tuple[str, float], bool] = {}


def _safe_executable(path: Path) -> bool:
    """True when `path` and every parent to / are safe executable locations.

    A tool is executed after this check, so both the file and the folders that
    name it must be regular, owned by root or this account, and not writable
    by another account (_others_can_write: a group private to you is fine).
    A symlinked file is refused; a symlinked folder on the way is refused too
    (lstat), so the path checked is the path run.
    Called by: _resolve_tool().
    """
    if not path.is_absolute():
        return False
    current = path
    while True:
        try:
            st = current.lstat()
        except OSError:
            return False
        if current == path:
            if not stat.S_ISREG(st.st_mode):
                return False
        elif not stat.S_ISDIR(st.st_mode):
            return False
        # Group-writable is fine for a group private to you (Ubuntu's normal setup, where the
        # tool's own ffmpeg/mpv folders are 775); _others_can_write is the one rule for this.
        if st.st_uid not in (0, os.getuid()) or _others_can_write(st):
            return False
        if current == current.parent:
            return True
        current = current.parent


def _safe_script_interpreter(first_line: bytes) -> bool:
    """True for a direct, trusted interpreter in a tool script's shebang.

    `/usr/bin/env python` is intentionally rejected: it searches PATH, which
    would let an environment variable select code outside this check. A tool
    script must name one absolute interpreter and no interpreter arguments.
    Called by: _resolve_tool().
    """
    shebang = first_line[2:].strip()
    if not shebang or len(shebang) > 127:
        return False
    try:
        words = shebang.decode("utf-8", "strict").split()
    except UnicodeDecodeError:
        return False
    return len(words) == 1 and _safe_executable(Path(words[0]))


def _resolve_tool(name: str, allowlist: tuple[str, ...],
                  prefer: tuple[str, ...] = ()) -> str:
    """Find a program (mpv, ffmpeg, yt-dlp, fpcalc) we are willing to run.

    Looks in `prefer`, then `allowlist`, then PATH. A candidate is accepted
    only if it is a regular file owned by root or by us and not writable by
    others. Raises YTMusicWrapperError when nothing passes. The answer is
    remembered in _RESOLVED_TOOLS.

    Called by: 7 functions, e.g. MpvSession._open_persistent_now(),
    _check_mpv_version(), _download_once().
    """
    if name in _RESOLVED_TOOLS:
        return _RESOLVED_TOOLS[name]
    candidates = list(prefer) + list(allowlist)
    found = shutil.which(name)
    if found:
        candidates.append(found)
    for cand in candidates:
        p = Path(cand)
        if not _safe_executable(p):
            continue
        try:
            with open(cand, "rb") as fh:
                first = fh.readline(256)
        except OSError:
            continue
        if first.startswith(b"#!") and not _safe_script_interpreter(first):
            continue
        _RESOLVED_TOOLS[name] = str(p)
        return str(p)
    # On a Mac the usual source is Homebrew; some programs come in a package
    # with another name (gpg in "gnupg", fpcalc in "chromaprint"). 14.1.3_Mac.
    mac_hint = (f" On a Mac: brew install {_BREW_PACKAGES.get(name, name)}"
                if IS_MAC and name in _BREW_PACKAGES else "")
    raise YTMusicWrapperError(
        f"{name} not found in a trusted location. Install it via your package manager, "
        f"or check its shebang line if it's a script.{mac_hint}"
    )


_BREW_PACKAGES = {"mpv": "mpv", "ffmpeg": "ffmpeg", "yt-dlp": "yt-dlp", "fpcalc": "chromaprint",
                  "gpg": "gnupg", "gpgconf": "gnupg", "gpg-connect-agent": "gnupg"}


def _resolve_ytdlp() -> str:
    """Find the yt-dlp program, preferring the copy in our virtual environment.

    Called by: _playback_failed_hint(), _ytdlp_command(), _ytdlp_for_mpv().
    """
    venv_copy = str(Path(sys.executable).parent / "yt-dlp")
    return _resolve_tool("yt-dlp", _TRUSTED_YTDLP, prefer=(venv_copy,))


def _stream_wait_seconds() -> Optional[float]:
    """Read YTMUSIC_STREAM_WAIT: seconds to pause before mpv opens a stream.

    Returns None when unset or invalid (meaning "decide automatically"),
    otherwise a number between 0 and 30.

    Called by: _ytdlp_for_mpv().
    """
    raw = os.environ.get("YTMUSIC_STREAM_WAIT", "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    if value != value:
        return None
    return max(0.0, min(value, _MAX_STREAM_WAIT))


def _env_flag(name: str) -> bool:
    """True if environment variable `name` is switched on.

    Empty, 0, false, no and off count as off; anything else is on.

    Called by: _isolation_settings(), _trace(), _downloader_main(),
    _download_one(), _download_to_staging().
    """
    return os.environ.get(name, "").strip().lower() not in ("", "0", "false", "no", "off")


# Set only inside the background downloader, which has no terminal: its trace
# lines go to this private file instead of stderr (see _downloader_main()).
_TRACE_FILE: Optional[Any] = None


def _set_trace_file(handle: Any) -> None:
    """Send this process's trace lines to `handle` instead of stderr.

    A function (not `global _TRACE_FILE` elsewhere) so it works from any
    module: assigning the name in another module would not change this one.
    Called by: _downloader_main().
    """
    global _TRACE_FILE
    _TRACE_FILE = handle


def _trace(where: str, what: str) -> None:
    """Print one "[trace] where: what" line to stderr when YTMUSIC_TRACE=1.

    The trace shows the decisions a run takes, so you can follow it in this
    file: `where` is the function to read, `what` the decision it made.
    It is off by default and changes nothing about what the program does.
    Safety rules (see "FOLLOWING A RUN LIVE" at the top of the file):
      - callers pass only fixed words, counts, states, browser names and
        error type names; never a path, link, ID, title, profile name or
        cookie value;
      - as a second guard, a message containing "/", "\\" or "http" is
        replaced by "(detail withheld)";
      - a failure to print is ignored, so tracing can never stop a run;
      - inside the background downloader the line goes to its private
        trace file (<runtime>/ytmusic-cli/downloader.trace), not stderr.

    Called by: most functions that take a decision, e.g.
    MpvSession.append_and_verify(), MpvSession._open_persistent_now(),
    DownloaderSession._run_entry().
    """
    if not _env_flag("YTMUSIC_TRACE"):
        return
    with contextlib.suppress(Exception):
        text = _clamp_text(str(what), 200)
        if "/" in text or "\\" in text or "http" in text.lower():
            text = "(detail withheld)"
        print(f"[trace] {where}: {text}", file=_TRACE_FILE or sys.stderr, flush=True)


def _isolation_settings() -> tuple[bool, bool]:
    """Read the hardening switches. Returns (isolate_ytdlp, mpv_no_config).

    YTMUSIC_STRICT=1 turns both on and 0 turns both off. Otherwise
    isolate_ytdlp is on unless YTMUSIC_YTDLP_USER_CONFIG is set, and
    mpv_no_config is off unless YTMUSIC_MPV_NO_CONFIG is set.
    Called by: _ytdlp_isolated(), _mpv_no_config().
    """
    strict = os.environ.get("YTMUSIC_STRICT", "").strip().lower()
    if strict in ("1", "true", "yes", "on"):
        return True, True
    if strict in ("0", "false", "no", "off"):
        return False, False
    return (not _env_flag("YTMUSIC_YTDLP_USER_CONFIG"),
            _env_flag("YTMUSIC_MPV_NO_CONFIG"))


def _config_locations(kind: str) -> list[Path]:
    """List the places yt-dlp (kind="yt-dlp") or mpv (kind="mpv") reads
    settings, scripts and plugins from. Used by _untrusted_config().

    Called by: _untrusted_config().
    """
    try:
        home = Path.home()
    except RuntimeError:
        return []
    xdg_raw = os.environ.get("XDG_CONFIG_HOME", "")
    xdg = Path(xdg_raw) if xdg_raw.startswith("/") else home / ".config"
    if kind == "mpv":
        mpv_home = os.environ.get("MPV_HOME", "")
        if mpv_home.startswith("/"):
            return [Path(mpv_home)]
        return [xdg / "mpv", home / ".mpv"]
    return [xdg / "yt-dlp", xdg / "yt-dlp.conf", xdg / "yt-dlp-plugins",
            home / ".yt-dlp", home / "yt-dlp.conf", home / "yt-dlp-plugins"]


@functools.lru_cache(maxsize=4)
def _untrusted_config(kind: str) -> Optional[Path]:
    """Return the first config path another account could change, else None.

    A config file, script or plugin is code that runs as you. If someone
    else can write to it, they can run code as you. This walks each config
    location (and the folders above it, up to your home) looking for
    anything owned by another user or writable by others.
    Called by: _ytdlp_isolated(), _mpv_no_config().
    """
    me = os.getuid()

    def unsafe(path: Path) -> bool:
        """True if `path` exists and another account owns it or can change it."""
        try:
            st = path.stat()
        except OSError:
            return False
        return st.st_uid not in (0, me) or _others_can_write(st)

    try:
        home: Optional[Path] = Path.home()
    except RuntimeError:
        home = None
    budget = 2000
    for top in _config_locations(kind):
        if not top.exists():
            continue
        if home is not None and home in top.parents:
            for parent in top.parents:
                if unsafe(parent):
                    return parent
                if parent == home:
                    break
        if unsafe(top):
            return top
        if not top.is_dir():
            continue
        for folder, dirs, files in os.walk(top):
            for name in dirs + files:
                budget -= 1
                if budget < 0:
                    return None
                inner = Path(folder) / name
                if unsafe(inner):
                    return inner
    return None


@functools.lru_cache(maxsize=1)
def _ytdlp_isolated() -> bool:
    """Decide, once per run, whether yt-dlp must ignore your config and plugins.

    True by default. When it is True this also sets YTDLP_NO_PLUGINS=1 in
    our environment, which yt-dlp itself obeys; every yt-dlp we start
    later inherits it. If you opted out but the config could be changed by
    another account, isolation is forced on and a warning is printed.
    Called by: _prepare_run(), _download_once(), _ytdlp_flat_playlist(),
    _ytdlp_for_mpv(), _mpv_common_args().
    """
    isolate, _no_config = _isolation_settings()
    if not isolate:
        bad = _untrusted_config("yt-dlp")
        if bad is not None:
            _ui().say(f"Warning: {bad} can be changed by another account, so your "
                  "yt-dlp config and plugins are being ignored for safety.", error=True)
            isolate = True
    _trace("_ytdlp_isolated", "your yt-dlp config and plugins are "
           + ("ignored" if isolate else "allowed"))
    if isolate:
        os.environ["YTDLP_NO_PLUGINS"] = "1"
    return isolate


@functools.lru_cache(maxsize=1)
def _mpv_no_config() -> bool:
    """Decide, once per run, whether mpv is started with --no-config.

    False by default (your mpv.conf and scripts load). Forced to True, with
    a warning, when another account could change your mpv config folder.
    Called by: _mpv_common_args().
    """
    _isolate, no_config = _isolation_settings()
    if not no_config:
        bad = _untrusted_config("mpv")
        if bad is not None:
            _ui().say(f"Warning: {bad} can be changed by another account, so mpv is "
                  "started with --no-config (your mpv settings and scripts are "
                  "not loaded).", error=True)
            no_config = True
    _trace("_mpv_no_config", "mpv starts " + ("without" if no_config else "with")
           + " your mpv.conf and scripts")
    return no_config


@functools.lru_cache(maxsize=1)
def _ytdlp_module_isolation_flags() -> tuple[str, ...]:
    """The yt-dlp options that switch off its config file and plugins.

    --no-plugin-dirs is added only when the installed yt-dlp knows it. If the
    check itself fails, a warning says so (once per run, thanks to the cache):
    without that flag, yt-dlp may load plugins from your plugin folders.

    Called by: _ytdlp_for_mpv().
    """
    flags = ["--ignore-config"]
    try:
        from yt_dlp.options import create_parser
        has_flag = create_parser().has_option("--no-plugin-dirs")
    except ImportError as exc:
        _ui().say(f"Warning: could not load yt-dlp's option list ({exc}); yt-dlp plugins "
              "are not switched off for playback.", error=True)
        _trace("_ytdlp_module_isolation_flags", f"yt_dlp.options import failed: {exc!r}")
        return tuple(flags)
    except Exception as exc:  # noqa: BLE001 - any yt-dlp internal change lands here; reported, not hidden
        _ui().say(f"Warning: could not check yt-dlp's options ({type(exc).__name__}: {exc}); "
              "yt-dlp plugins are not switched off for playback.", error=True)
        _trace("_ytdlp_module_isolation_flags", f"option check failed: {exc!r}")
        return tuple(flags)
    if has_flag:
        flags.append("--no-plugin-dirs")
    else:
        _trace("_ytdlp_module_isolation_flags",
               "this yt-dlp has no --no-plugin-dirs; plugins may load (update yt-dlp)")
    return tuple(flags)


def _ytdlp_for_mpv(private_dir: Path) -> str:
    """Decide which yt-dlp mpv should run, and return its path.

    Preferred: write a small launcher script into mpv's private folder.
    The launcher (text in _YTDLP_LAUNCHER_FOR_MPV) runs the yt-dlp of THIS
    Python, adds the isolation options, waits before handing over a fresh
    stream link, and keeps answers for the look-ahead helper.
    Fallback: the system yt-dlp program, when the module is missing or the
    launcher does not start.
    Called by: MpvSession._open_persistent_now().
    """
    if _yt_dlp_installed():
        launcher = private_dir / "yt-dlp"
        bootstrap = (_YTDLP_LAUNCHER_FOR_MPV
                     .replace("__DIR__", repr(str(private_dir)))
                     .replace("__WAIT__", repr(_stream_wait_seconds()))
                     .replace("__BOOT__", repr(_YTDLP_BOOTSTRAP))
                     .replace("__EXTRA__", repr(
                         list(_ytdlp_module_isolation_flags())
                         if _ytdlp_isolated() else [])))
        script = (f'#!/bin/sh\nexec {shlex.quote(sys.executable)} '
                  f'-c {shlex.quote(bootstrap)} "$@"\n')
        try:
            fd = os.open(launcher, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o700)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(script)
            # Try the launcher once. If it cannot print a version, fall back below.
            probe = subprocess.run([str(launcher), "--version"],
                                   capture_output=True, text=True, timeout=30.0,
                                   cwd=str(private_dir))
            if probe.returncode == 0 and probe.stdout.strip():
                return str(launcher)
            _trace("_ytdlp_for_mpv", f"launcher test failed (exit {probe.returncode}); "
                   "using the yt-dlp program instead")
        except (OSError, subprocess.TimeoutExpired) as exc:
            _trace("_ytdlp_for_mpv", f"launcher could not run ({exc!r}); "
                   "using the yt-dlp program instead")
    path = _resolve_ytdlp()
    _warn_if_ytdlp_old(path)
    return path


def _ytdlp_command() -> list[str]:
    """The command (as a list) that runs yt-dlp for our own subprocess calls.

    Called by: _probe_stream_error().
    """
    if _yt_dlp_installed():
        return [sys.executable, "-c", _YTDLP_BOOTSTRAP]
    return [_resolve_ytdlp()]


@functools.lru_cache(maxsize=4)
def _ytdlp_binary_version(path: str) -> str:
    """Ask a yt-dlp program for its version; "" if it cannot be run.

    Called by: _mpv_common_args(), _playback_failed_hint(),
    _warn_if_ytdlp_old().
    """
    try:
        out = subprocess.run([path, "--version"], capture_output=True,
                             text=True, timeout=10.0)
        return (out.stdout or "").strip().splitlines()[0] if out.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _warn_if_ytdlp_old(path: str) -> None:
    """Print a warning when the system yt-dlp is older than the minimum.

    Called by: _ytdlp_for_mpv().
    """
    version = _ytdlp_binary_version(path)
    if version and _version_tuple(version) < _version_tuple(_MIN_YTDLP_VERSION):
        _ui().say(f"Warning: mpv will use {path} (yt-dlp {version}), which is older "
            f"than {_MIN_YTDLP_VERSION}. Old yt-dlp often fails on YouTube "
            f"with 'Requested format is not available'. Update it "
            f"(pip install -U yt-dlp inside your venv) or remove the old copy.", error=True)


def _mpv_supports_ytdl_raw_options(mpv_bin: str) -> bool:
    """True if this mpv understands --ytdl-raw-options (very old ones do not).

    Called by: _mpv_common_args().
    """
    try:
        key = (mpv_bin, Path(mpv_bin).stat().st_mtime)
    except OSError:
        return False
    if key in _MPV_YTDL_SUPPORT_CACHE:
        return _MPV_YTDL_SUPPORT_CACHE[key]
    try:
        result = subprocess.run(
            [mpv_bin, "--list-options"],
            capture_output=True, text=True, timeout=5.0,
        )
        supported = "ytdl-raw-options" in (result.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        supported = False
    _MPV_YTDL_SUPPORT_CACHE[key] = supported
    return supported


def _safe_mpv_ytdl_option(raw: str) -> Optional[tuple[str, str]]:
    """Accept only one harmless form of MPV_YTDL_OPTIONS.

    Allowed: extractor-args=youtube:NAME=VALUE[;NAME=VALUE] with NAME from
    _YTDL_EXTRACTOR_ARG_KEYS. Anything else (exec, proxy ...) returns None,
    so the environment variable cannot be used to run commands.

    Called by: _probe_stream_error(), _ytdl_options_arg().
    """
    key, sep, value = raw.partition("=")
    if not sep or key.strip().lower() != "extractor-args":
        return None
    extractor, sep, arg_text = value.strip().partition(":")
    if not sep or extractor.lower() not in ("youtube", "youtubetab"):
        return None
    for part in arg_text.split(";"):
        name, _, arg_value = part.partition("=")
        if name.lower().replace("-", "_") not in _YTDL_EXTRACTOR_ARG_KEYS:
            return None
        if not _YTDL_ARG_VALUE_RE.match(arg_value):
            return None
    return "extractor-args", f"{extractor.lower()}:{arg_text}"


def _ytdl_options_arg(private_dir: Path,
                      extra_flags: tuple[str, ...] = ()) -> Optional[str]:
    """Build the value for mpv's --ytdl-raw-options, or None if empty.

    Combines MPV_YTDL_OPTIONS (or the android default), the login from
    MPV_YTDL_COOKIES (browser, saved profile or file; see _mpv_cookie_entry())
    and any `extra_flags` (value-less yt-dlp options). `private_dir` is the
    new mpv's own folder, where a cookie file copy is put.
    Each value is written as %LENGTH%VALUE, mpv's way of quoting.
    Called by: _mpv_common_args().
    """
    # Imported here, not at the top: cookie_files imports this module, and the
    # name is only needed when this runs.
    from .cookie_files import _mpv_cookie_entry
    entries: list[tuple[str, str]] = [(flag, "") for flag in extra_flags]
    raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip() or _DEFAULT_YTDL_OPTIONS
    if raw.lower() not in ("", "none", "off", "default"):
        option = _safe_mpv_ytdl_option(raw)
        if option is None:
            _ui().say("Warning: MPV_YTDL_OPTIONS ignored. Only this form is accepted: "
                  "extractor-args=youtube:NAME=VALUE[;NAME=VALUE] with NAME one of: "
                  f"{', '.join(sorted(_YTDL_EXTRACTOR_ARG_KEYS))}.", error=True)
        else:
            entries.append(option)
    cookie = _mpv_cookie_entry(private_dir)
    if cookie is not None:
        entries.append(cookie)
    if not entries:
        return None
    return ",".join(f"{k}=%{len(v.encode('utf-8'))}%{v}" for k, v in entries)


def _sanitize_query(query: str) -> str:
    """Clean a search phrase before it is sent to YouTube Music.

    Punctuation becomes spaces, except apostrophes and hyphens inside
    words (don't, lo-fi). Called by: YouTubeMusic.search() and friends.
    """
    raw = _strip_invisible(_strip_control(str(query or ""))).strip()
    if not raw:
        return raw
    # Trick: swap in-word apostrophes and hyphens for placeholder characters,
    # strip all other punctuation, then swap the placeholders back.
    apos, hyph = "\x01", "\x02"
    protected = re.sub(r"(?<=\w)'(?=\w)", apos, raw)
    protected = re.sub(r"(?<=\w)-(?=\w)", hyph, protected)
    cleaned = re.sub(r"[^A-Za-z0-9 _\u0080-\U0010ffff\x01\x02]", " ", protected)
    cleaned = cleaned.replace(apos, "'").replace(hyph, "-")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or re.sub(r"\s+", " ", raw).strip()


def _mpv_safe_url(url: str) -> str:
    """The single gate for everything handed to mpv. Returns the safe target.

    Accepts only (a) an http(s) YouTube link, rewritten to
    https://www.youtube.com/..., or (b) an existing audio file given by
    absolute path. Anything else raises YTMusicWrapperError.
    Called by: MpvSession.append(), MpvSession.replace_playlist(), play_with_mpv().
    """
    if not isinstance(url, str) or not url:
        raise YTMusicWrapperError("Refusing an empty playback target.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise YTMusicWrapperError(
            "Refusing a playback target containing newlines or control characters."
        )
    # Case (a): a web link. Must be YouTube; always sent as https://www...
    if url.startswith(("http://", "https://")):
        _validate_host(url)
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if url.startswith("https://music.youtube.com/"):
            return "https://www.youtube.com/" + url[len("https://music.youtube.com/"):]
        return url
    # Case (b): a local file. Must be an absolute path to an existing audio file.
    path = Path(url)
    if not path.is_absolute() or path.suffix.lower() not in _AUDIO_EXTS:
        raise YTMusicWrapperError(
            "Refusing a playback target that is neither a YouTube link nor "
            "a downloaded audio file."
        )
    try:
        is_regular = stat.S_ISREG(path.stat().st_mode)
    except OSError:
        is_regular = False
    if not is_regular:
        raise YTMusicWrapperError(f"Local track is missing: {path.name}")
    return str(path)


def _mpv_common_args(ytdl_bin: Optional[str], audio_only: bool,
                     private_dir: Path, ytdl_is_launcher: bool = False) -> list[str]:
    """Build the mpv options that do not depend on the socket.

        audio_only        True adds --no-video (False when --video was given)
        ytdl_bin          path from _ytdlp_for_mpv()
        private_dir       the new mpv's own ytm-* folder (for a cookie copy)
        ytdl_is_launcher  True when ytdl_bin is our own launcher script,
                          which adds the isolation options itself
    Also adds --no-config (see _mpv_no_config), MPV_AUDIO_DEVICE, and the
    three "normal end of track" options explained below.
    Called by: MpvSession._open_persistent_now().
    """
    args: list[str] = []
    if _mpv_no_config():
        args.append("--no-config")
    # The tool runs the playlist itself, so mpv must do the usual thing when a
    # track ends: go on to the next one, and go idle after the last one.
    # Three mpv.conf settings stop that: keep-open (pause on the last frame),
    # loop-file and loop-playlist (never end). With them, `--no-keep-alive`
    # would wait forever and queued tracks would never start. Options given
    # on the command line win over mpv.conf, so only these three are
    # overridden; the rest of your mpv.conf still applies.
    args.extend(["--keep-open=no", "--loop-file=no", "--loop-playlist=no"])
    if audio_only:
        args.append("--no-video")
    audio_device = os.environ.get("MPV_AUDIO_DEVICE", "").strip()
    if audio_device:
        if re.match(r"^[A-Za-z0-9_./:@+-]{1,256}$", audio_device):
            args.append(f"--audio-device={audio_device}")
        else:
            _ui().say(f"Warning: MPV_AUDIO_DEVICE={audio_device!r} contains "
                "unsupported characters; using the system default.", error=True)
    if ytdl_bin is not None:
        args.append("--script-opts=ytdl_hook-ytdl_path="
                    f"%{len(ytdl_bin.encode('utf-8'))}%{ytdl_bin}")
        extra_flags: tuple[str, ...] = ()
        if _ytdlp_isolated() and not ytdl_is_launcher:
            extra_flags = ("ignore-config",)
            if (_version_tuple(_ytdlp_binary_version(ytdl_bin))
                    >= _version_tuple(_MIN_YTDLP_VERSION)):
                extra_flags += ("no-plugin-dirs",)
        if _mpv_supports_ytdl_raw_options(_resolve_tool("mpv", _TRUSTED_MPV)):
            options = _ytdl_options_arg(private_dir, extra_flags)
            if options:
                args.append(f"--ytdl-raw-options={options}")
    return args


def _new_staging_dir(library_root: Path) -> Path:
    """Create the staging folder (.yt-staging-*) inside the library.

    Downloads land here first and are moved into <Artist>/<Album> only when
    complete, so a broken download never sits among finished tracks. The
    folder is removed when the track (or the --wait download) is finished.

    Called by: download_tracks(), DownloaderSession._run_track().
    """
    return Path(tempfile.mkdtemp(prefix=".yt-staging-", dir=str(library_root)))


def _ensure_not_symlink(path: Path, description: str) -> None:
    """Raise if `path` is a symlink, so we never write through a planted link.

    Called by: LastSearchCache.save(), LibraryIndex._save_locked(),
    PersistentQueue._save_locked(), _retag_existing().
    """
    try:
        if path.is_symlink():
            raise YTMusicWrapperError(
                f"Refusing to overwrite symlinked {description}: {path}"
            )
    except OSError:
        pass


def _reset_requests_session(session: Any) -> bool:
    """Drop the HTTP connections ytmusicapi keeps open, after a network error.

    Called by: YouTubeMusic._call().
    """
    if session is None:
        return False
    adapters = getattr(session, "adapters", None)
    if not isinstance(adapters, dict):
        return False
    for adapter in adapters.values():
        poolmanager = getattr(adapter, "poolmanager", None)
        if poolmanager is not None:
            try:
                poolmanager.clear()
            except Exception as exc:  # noqa: BLE001 - a fresh session is made anyway; traced, not hidden
                _trace("_reset_requests_session", f"clearing the connection pool failed: {type(exc).__name__}")
        close = getattr(adapter, "close", None)
        if callable(close):
            try:
                close()
            except Exception as exc:  # noqa: BLE001 - a fresh session is made anyway; traced, not hidden
                _trace("_reset_requests_session", f"closing an adapter failed: {type(exc).__name__}")
    close_session = getattr(session, "close", None)
    if callable(close_session):
        try:
            close_session()
        except Exception as exc:  # noqa: BLE001 - a fresh session is made anyway; traced, not hidden
            _trace("_reset_requests_session", f"closing the session failed: {type(exc).__name__}")
    return True


def _extract_ssl_eof(exc: BaseException) -> bool:
    """True if an error (or the error that caused it) is an SSL "unexpected EOF".

    Called by: YouTubeMusic._call().
    """
    seen: set[int] = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        text = f"{type(cur).__name__}: {cur}".lower()
        if (
            "ssleof" in text
            or "unexpected_eof" in text
            or "eof occurred in violation" in text
        ):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


# (13.0.0: moved here from section 5c. Saved cookie files, so that no module has to
# import from a module above it.)
def _ensure_private_dir(path: Path) -> Path:
    """Create `path` if needed as a folder only you can change, and return it.

    Refuses a symlink or a folder owned by someone else. Tightens the
    permissions to 0700. Any problem raises YTMusicWrapperError.
    Called by: _config_dir(), _cookie_folder(), _private_cookie_copy().
    """
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise YTMusicWrapperError(f"Not a folder owned by you: {path}")
        if st.st_mode & 0o077:
            path.chmod(0o700)
    except OSError as exc:
        raise YTMusicWrapperError(
            f"Cannot use the folder {path}: {exc.strerror or exc}"
        ) from None
    return path


# (13.0.0: moved here from section 5d. Retries, locks, state, so that no module has to
# import from a module above it.)
@functools.lru_cache(maxsize=1)
def _private_state_dir() -> Optional[Path]:
    """Find (or create) a folder only we can read, for small state files.

    Tries $XDG_RUNTIME_DIR/ytmusic-cli (Linux), then on a Mac the private
    per-user temp folder (macos.user_temp_dir, 14.1.3_Mac), then
    ~/.cache/ytmusic-cli.

    Called by: _last_socket_file(), _private_cookie_copy().
    """
    candidates: list[Path] = []
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime.startswith("/"):
        candidates.append(Path(runtime) / _STATE_DIR_NAME)
    mac_temp = user_temp_dir()
    if mac_temp is not None:
        candidates.append(mac_temp / _STATE_DIR_NAME)
    with contextlib.suppress(RuntimeError):
        candidates.append(Path.home() / ".cache" / _STATE_DIR_NAME)
    for cand in candidates:
        try:
            cand.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = cand.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
                continue
            if st.st_mode & 0o077:
                cand.chmod(0o700)
            return cand
        except OSError:
            continue
    return None


# (13.0.0: moved here from section 8. Download, so that no module has to
# import from a module above it.)
def _version_tuple(text: str) -> tuple[int, int, int, int]:
    """Turn "2026.06.09" into (2026, 6, 9, 0) so versions can be compared.

    Called by: _check_ytdlp_version(), _mpv_common_args(),
    _warn_if_ytdlp_old().
    """
    parts = [int(p) for p in re.findall(r"\d+", str(text))[:4]]
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts)  # type: ignore[return-value]



# ============================================================================
# 5. URL HELPERS
# ============================================================================

def song_url(video_id: str) -> str:
    """The YouTube Music link for a video ID.

    Called by: 12 functions, e.g. YouTubeMusic._rebuild_album_rows(),
    YouTubeMusic._to_result(), YouTubeMusic.get_album().
    """
    return f"{BASE_URL}/watch?v={video_id}"


def playlist_url(playlist_id: str) -> str:
    """The YouTube Music link for a playlist ID (a leading "VL" is dropped).

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_playlist().
    """
    return f"{BASE_URL}/playlist?list={re.sub(r'^VL', '', playlist_id)}"


def album_url(browse_id: str) -> str:
    """The YouTube Music link for an album browse ID.

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_album().
    """
    return f"{BASE_URL}/browse/{browse_id}"


def artist_url(channel_id: str) -> str:
    """The YouTube Music link for an artist channel ID.

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_artist().
    """
    return f"{BASE_URL}/channel/{channel_id}"


def _reject_handles(value: str) -> None:
    """Raise for @handle links, which this tool cannot resolve.

    Called by: extract_id().
    """
    if "@" in value:
        raise YTMusicWrapperError(
            "@handle links are not supported. Search for the artist and copy "
            "the link from the results instead."
        )


def _validate_host(url: str) -> None:
    """Raise unless `url` is a plain http(s) link to YouTube or YouTube Music.

    Rejects other hosts, user names, ports, backslashes, spaces and "..".
    Called by: _mpv_safe_url(), extract_id(), _safe_remote_url().
    """
    if "\\" in url or any(ch.isspace() for ch in url):
        raise YTMusicWrapperError("URL contains a backslash or whitespace and is rejected.")
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError as exc:
        raise YTMusicWrapperError("URL is malformed and is rejected.") from exc
    if parsed.scheme not in ("http", "https"):
        raise YTMusicWrapperError("Only http(s) YouTube links are accepted.")
    if "@" in parsed.netloc or port is not None:
        raise YTMusicWrapperError("URLs with a username or a port are rejected.")
    host = (parsed.hostname or "").lower()
    if not any(host == h or host.endswith("." + h) for h in _ALLOWED_HOSTS):
        raise YTMusicWrapperError(
            f"Refusing host {host!r}. Only YouTube and YouTube Music URLs are accepted."
        )
    if ".." in parsed.path:
        raise YTMusicWrapperError("URL path contains '..' and is rejected.")


def _safe_remote_url(value: Any) -> Optional[str]:
    """Return `value` if it is a safe YouTube link, else None (never raises).

    Called by: SearchResult.from_dict(), _prefetch_loop().
    """
    if not isinstance(value, str) or not value or len(value) > _MAX_INPUT:
        return None
    if _CONTROL_RE.search(value) or not value.startswith(("http://", "https://")):
        return None
    try:
        _validate_host(value)
    except YTMusicWrapperError:
        return None
    return value


def extract_id(value: str, prefer: str = "v") -> str:
    """Pull the ID out of whatever the user typed: a bare ID or a YouTube link.

    `prefer` chooses between ?v= (video) and ?list= (playlist) when a link
    has both. Raises YTMusicWrapperError when no ID can be found.
    Called by: every get_* / resolve_* method of YouTubeMusic.
    """
    value = _strip_control(_strip_invisible(str(value or ""))).strip().strip("\"'<>")
    if not value:
        raise YTMusicWrapperError("No ID or URL was given.")
    if len(value) > _MAX_INPUT:
        raise YTMusicWrapperError(f"Given ID or URL exceeds {_MAX_INPUT} characters.")
    _reject_handles(value)
    # No http(s) prefix: either a link typed without it, or a bare ID.
    if not value.startswith(("http://", "https://")):
        first_piece = value.split("/")[0].lower()
        if "youtube.com" in first_piece or "youtu.be" in first_piece:
            value = "https://" + value
        elif _RAW_ID_RE.match(value):
            return value
        else:
            raise YTMusicWrapperError(
                "That does not look like a valid ID or YouTube link. "
                "Search for it and copy the link from the results."
            )
    _validate_host(value)
    parsed = urlparse(value)
    query = parse_qs(parsed.query)
    # From here on it is a link: try ?v= / ?list=, then youtu.be/ID, then
    # paths such as /browse/ID or /channel/ID.
    for key in (("list", "v") if prefer == "list" else ("v", "list")):
        if query.get(key) and _RAW_ID_RE.match(query[key][0]):
            return query[key][0]
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.hostname and parsed.hostname.lower().endswith("youtu.be") and parts:
        if _RAW_ID_RE.match(parts[0]):
            return parts[0]
    if len(parts) >= 2 and parts[0] in {
        "channel", "browse", "shorts", "embed", "live", "v",
    } and _RAW_ID_RE.match(parts[1]):
        return parts[1]
    raise YTMusicWrapperError(
        f"Could not extract an ID from URL: {value}\n"
        "Tip: search for it and copy the link from the results."
    )


def _is_plain_word(token: str) -> bool:
    """True if `token` looks like an ordinary word rather than an ID.

    Called by: _looks_like_bare_id().
    """
    return token.isalpha() and (
        token.islower() or token.isupper() or token[1:].islower()
    )


def _looks_like_bare_id(token: str) -> bool:
    """Guess whether a single word is a YouTube ID and not a search word.

    Called by: _looks_like_id_or_url().
    """
    if not _RAW_ID_RE.match(token) or _is_plain_word(token):
        return False
    if len(token) == 11:
        return True
    return (
        len(token) >= 13
        and token.startswith(_ID_PREFIXES)
        and re.search(r"[0-9_]", token) is not None
    )


def _looks_like_id_or_url(value: str) -> bool:
    """True if the text should be treated as an ID or link, not searched for.

    Called by: _resolve_queue_target(), _cmd_download(), _cmd_search(), _cmd_play().
    """
    v = _strip_control(_strip_invisible(str(value or ""))).strip().strip("\"'<>")
    if not v:
        return False
    if not v.startswith(("http://", "https://")):
        first_piece = v.split("/")[0].lower()
        if "youtube.com" in first_piece or "youtu.be" in first_piece:
            v = "https://" + v
        else:
            return _looks_like_bare_id(v)
    try:
        _validate_host(v)
    except YTMusicWrapperError:
        return False
    return True


def normalize_kind(kind: Optional[str]) -> Optional[str]:
    """Turn a --kind value into one of SEARCH_KINDS ("song" -> "songs").

    Raises YTMusicWrapperError, with a "did you mean", for unknown kinds.

    Called by: LastSearchCache.load(), YouTubeMusic.search(),
    YouTubeMusic.search_or_reuse(), _kind_arg().
    """
    if kind is None:
        return None
    key = _strip_control(kind).strip().lower().replace("-", "_").replace(" ", "_")
    if key not in SEARCH_KINDS and key + "s" in SEARCH_KINDS:
        key += "s"
    if key not in SEARCH_KINDS:
        close = difflib.get_close_matches(key, SEARCH_KINDS, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else ""
        raise YTMusicWrapperError(
            f"Invalid kind '{kind}'.{hint} Choose from: {', '.join(SEARCH_KINDS)}"
        )
    return key


if TYPE_CHECKING:                       # for the type hint only: no import at run time
    from .ui import TerminalUI


def _ui() -> "TerminalUI":
    """The user interface in use (ui.get_ui()), imported when first needed.

    ui.py imports this module, so this module cannot import ui.py at the
    top; the import here happens only when a warning is shown, by then
    both are loaded. Messages then reach the window too, not only a terminal.
    Called by: the warnings in this module.
    """
    from .ui import get_ui
    return get_ui()
