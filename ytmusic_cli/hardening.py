"""ytmusic_cli/hardening.py: checking and cleaning everything that comes from outside.

Overview: Beginner Guide, chapter "ytmusic_cli/hardening.py".
"""


import contextlib
import difflib
import functools
import json
import os
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from .macos import IS_MAC, peer_uid, user_temp_dir
from .constants import (
    _ALLOWED_HOSTS, _CONTROL_RE, _ID_PREFIXES,
    _INVISIBLE_RE, _KNOWN_CLIENTS, _MAX_INPUT, _MAX_JSON_BYTES, _MAX_METADATA, _MAX_PROMPT, _PODCAST_BROWSE_PREFIX,
    _EPISODE_BROWSE_PREFIX,
    _MAX_STREAM_WAIT, _others_can_write, _RAW_ID_RE, _STATE_DIR_NAME,
    _TRUSTED_YTDLP, _ui, BASE_URL,
    SEARCH_KINDS, YTMusicWrapperError,
)


# ============================================================================
# 3. HARDENING HELPERS
# ============================================================================

def _expand_user(text: str) -> Path:
    """`text` as a Path with a leading ~ or ~/ replaced by the home folder.

    Raises YTMusicWrapperError (a sentence) for "~name" when there is no such user. Path.expanduser() raised
    RuntimeError there, which turned a typo in --outdir into a traceback; leaving the text as it is would be
    worse: "~name/lib" would quietly become a folder called "~name" in the current directory.
    Called by: the places that accept a typed path (storage, cookie_files, secret_files, convert).
    """
    try:
        expanded = os.path.expanduser(text)
    except (ValueError, UnicodeError):
        raise YTMusicWrapperError("That path has characters that cannot be used.") from None
    if expanded.startswith("~"):
        raise YTMusicWrapperError(f"There is no home folder for {_clamp_text(expanded.split('/')[0], 40)!r}; "
                                  "check the ~ at the start of the path.")
    return Path(expanded)


def _strip_control(value: str) -> str:
    """Remove control characters (newlines, escape codes ...) from text.

    Called by: the code that shows text from outside (titles, file names, replies), in cli, convert,
        cookie_files, hardening, models, notes, secret_files, services, storage, tool_commands, ytmusic_api.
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
        """The escape code for one unsafe character.

        Called by: _safe_terminal_text(), through re.sub, once per unsafe character.
        """
        code = ord(match.group())
        return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"
    return _TERMINAL_UNSAFE_RE.sub(visible, str(value))


def _strip_invisible(value: str) -> str:
    """Remove zero-width and text-direction characters that hide in titles.

    Called by: _clamp_text(), _looks_like_id_or_url(), extract_id(), sanitize_fs_component(), _sanitize_query().
    """
    return _INVISIBLE_RE.sub("", value or "")


def _safe_int(value: Any, default: int = 0) -> int:
    """Turn `value` into an int; return `default` if that is not possible.

    Called by: LastSearchCache.load(), LibraryIndex._load_locked(), commands_download._status_lines().
    """
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp_text(value: str, limit: int = _MAX_METADATA) -> str:
    """Clean a piece of text and cut it to at most `limit` characters.

    This is the one function nearly all outside text passes through
    (titles, artist names, error messages) before it is stored or printed.

    Called by: almost every module that takes in text from outside, to cap its length; most often ytmusic_api,
        commands_download, storage.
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

        Called by: _check_tags_with_acoustid(), _tag_values(), QueueEntry.label(), SearchResult.__str__(),
        _prompt_conflict_resolution_locked(), _retag_existing(), ytdlp_run._postprocessor_classes().
    """
    cleaned = _clamp_text(value)
    return "_" + cleaned[1:] if cleaned.startswith("-") else cleaned


def _is_valid_id(value: Any) -> bool:
    """True if `value` looks like a YouTube ID (6-128 letters, digits, _ or -).

        Called by: 18 functions, e.g. _task_from_dict(), playable_target(), queue_entry_for(),
        _ytdlp_flat_playlist(), _valid_key().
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
    ~/.cache/ytmusic-cli/mpv, and only then to the temp folder.
    Called by: playback.MpvSession._open_persistent_now(), _mpv_parent_dirs().
    """
    state = _private_state_dir()
    if state is not None:
        with contextlib.suppress(YTMusicWrapperError):
            return _ensure_private_dir(state / "mpv")
    _trace("_mpv_parent_dir", "no private folder; using the temp folder for mpv")
    return Path(tempfile.gettempdir())


def _mpv_parent_dirs() -> tuple[Path, ...]:
    """Every folder an mpv socket of ours may be in: the current one, and the temp
    folder.
    Called by: _safe_socket_path(), mpv_cleanup._in_our_mpv_area().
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
    Mac: asks LOCAL_PEERCRED (macos.peer_uid); another account is refused,
    and said once per run; no answer is allowed with a trace line, since
    every socket is in a folder only you can open (_mac_peer_check).
    Elsewhere (no way to ask): True.

    Called by: MpvSession._connect(), _dl_connect(), DownloaderSession._handle().
    """
    if not hasattr(socket, "SO_PEERCRED"):
        if IS_MAC:
            return _mac_peer_check(sock)
        return True
    try:
        creds = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
        )
    except OSError:
        return False
    _pid, uid, _gid = struct.unpack("3i", creds)
    return uid == os.getuid()


_mac_peer_warned = False


def _mac_peer_check(sock: socket.socket) -> bool:
    """The Mac peer check: ask macOS who is on the other end; False (refuse) for another account.

    Another account: refused, and said once per run. macOS gave no answer: allowed, with a trace line;
    the socket sits in a folder only you can open (0700), and test_14_macos.py checks on a real Mac
    that macOS does answer. Called by: _peer_credentials_ok().
    """
    global _mac_peer_warned
    uid = peer_uid(sock)
    if uid is None:
        _trace("_peer_credentials_ok", "macOS did not say who is on the other end; allowed (0700 folder)")
        return True
    if uid == os.getuid():
        return True
    _trace("_peer_credentials_ok", "another account is on the other end; refused")
    if not _mac_peer_warned:
        _mac_peer_warned = True
        _ui().say(f"Warning: a program running as another account (uid {uid}) tried to use this tool's "
                  "mpv or downloader socket, and was refused. If you did not expect this, stop the player "
                  "(skip --quit) and the downloader (download --stop).", error=True)
    return False


def _read_small_file(path: Path, limit: int, *, follow_symlinks: bool = False,
                     require_owner: bool = False) -> Optional[bytes]:
    """Read a whole small file safely; return its bytes, or None.

    Refuses anything that is not a regular file or is larger than `limit`.
    follow_symlinks=False refuses a symlink; require_owner=True refuses a
    file owned by someone else. The file is opened once and checked through
    that handle, so it cannot be swapped between the check and the read.

    Called by: _checked_cookie_file(), _cookie_file_bytes(), _cookie_location(), _load_cookie_config(),
        _cookies_import(), _cookies_remove(), _encrypt_old_profile(), _load_json_status(), _notice_active(), _safe_json_load(),
        read_job_log(), read_edit_file(), NotesStore._read(), read_log(), read_session_refusals(),
        _resolve_acoustid_key(), load(), _clear_all_logins(), _read_last_socket_text().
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


def _load_json_status(path: Path, limit: int = _MAX_JSON_BYTES) -> tuple[str, Optional[Any]]:
    """Read a JSON state file and say what became of it: (status, data).

    status is one of
      "missing"     there is no such file (a first run); data is None,
      "unreadable" the file is there but could not be read (too large, a link, no permission, a
                   passing read error); data is None,
      "damaged"    it was read but is not valid JSON (a half-written file after a crash); data is None,
      "ok"         data is whatever JSON holds.
    _safe_json_load() folds all three bad cases into None. A file that holds our own data must not: a
    caller that mistakes "unreadable" for "empty" saves over it and the data is gone.
    Called by: LibraryIndex._load_locked(), PersistentQueue._load_locked(), later._read_locked(),
    gdrive_auth.gdrive_settings().
    """
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "unreadable", None
    data = _read_small_file(path, limit)
    if data is None:
        return "unreadable", None
    try:
        return "ok", json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):      # UnicodeDecodeError is a ValueError
        return "damaged", None


def _safe_json_load(path: Path) -> Optional[Any]:
    """Load a JSON file with _read_small_file(); None if missing or damaged.

    For the library index and the queue use _load_json_status(), which says WHY there is no data.
    Called by: the last-search cache and the background downloader's state file.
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

    Called by: _prepare_run() once per run, services.startup() when the window opens. It only prints; it
    changes nothing.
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


_RESOLVED_TOOLS: dict[str, str] = {}


def _safe_executable(path: Path) -> bool:
    """True when `path` is a program we may run: a safe regular file, or a link that leads to one.

    Homebrew puts every program in its bin folder as a LINK into its Cellar
    (/opt/homebrew/bin/gpg -> ../Cellar/gnupg/2.4/bin/gpg), so on a Mac a link
    has to be accepted. It is, only when the link itself is ours or root's, every
    folder on the way to the link is safe (so nobody else can point it somewhere
    else), and the file it leads to passes the full rule for a regular file.
    Called by: _resolve_tool(), _safe_script_interpreter().
    """
    if not path.is_absolute():
        return False
    try:
        st = path.lstat()
    except OSError:
        return False
    if not stat.S_ISLNK(st.st_mode):
        return _safe_regular_executable(path)
    if st.st_uid not in (0, os.getuid()) or not _safe_folder_chain(path.parent):
        return False
    try:
        target = Path(os.path.realpath(path, strict=True))     # every link on the way followed
    except OSError:
        return False
    return target != path and _safe_regular_executable(target)


def _safe_regular_executable(path: Path) -> bool:
    """True when `path` and every parent to / are safe executable locations.

    A tool is executed after this check, so both the file and the folders that
    name it must be regular, owned by root or this account, and not writable
    by another account (_others_can_write: a group private to you is fine; on a
    Mac the admin group, which Homebrew's folders use, counts as private to you
    when only you and root are in it). A link, as the file or as a folder on the
    way, is refused (lstat), so the path checked is the path run.
    Called by: _safe_executable().
    """
    return _chain_is_safe(path, want_file=True)


def _safe_folder_chain(folder: Path) -> bool:
    """True when `folder` and every parent to / are real folders that no other account can change.

    Called by: _safe_executable().
    """
    return _chain_is_safe(folder, want_file=False)


def _chain_is_safe(start: Path, want_file: bool) -> bool:
    """Walk from `start` up to /: each step a real file or folder, ours or root's, not writable by others.

    Called by: _safe_regular_executable(), _safe_folder_chain().
    """
    current = start
    while True:
        try:
            st = current.lstat()
        except OSError:
            return False
        if current == start and want_file:
            if not stat.S_ISREG(st.st_mode):
                return False
        elif not stat.S_ISDIR(st.st_mode):
            return False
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
    A bare `env` is refused for the same reason.
    Called by: _resolve_tool().
    """
    shebang = first_line[2:].strip()
    if not shebang or len(shebang) > 127:
        return False
    try:
        words = shebang.decode("utf-8", "strict").split()
    except UnicodeDecodeError:
        return False
    if len(words) != 1:
        return False
    program = Path(words[0])
    if program.name == "env":
        return False           # env searches PATH, so it is not an interpreter we can trust
    return _safe_executable(program)


def _resolve_tool(name: str, allowlist: tuple[str, ...],
                  prefer: tuple[str, ...] = ()) -> str:
    """Find a program (mpv, ffmpeg, yt-dlp, fpcalc) we are willing to run.

    Looks in `prefer`, then `allowlist`, then PATH. A candidate is accepted
    only if _safe_executable() passes (the owner and permission rules are there; it also
    accepts Homebrew-style links to safe programs) and, for a script,
    _safe_script_interpreter() passes. Raises YTMusicWrapperError when nothing passes. The answer is
    remembered in _RESOLVED_TOOLS.

        Called by: 21 functions, e.g. _probe(), _run_ffmpeg(), _mpv_version_answered(), _reencode(),
        _ydl_base_options().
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

    Called by: _isolation_settings(), _trace(), _downloader_main(), _download_one(), _download_to_staging(),
    MpvSession._drain_stderr().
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

    Called by: almost every module, at its decision points; most often background, download, keyring_logins.
    """
    if not _env_flag("YTMUSIC_TRACE"):
        return
    with contextlib.suppress(Exception):
        # Redact BEFORE clamping: clamping first could cut a secret in half and leave a
        # fragment that no longer matches the pattern that would have hidden it.
        text = _clamp_text(redact_secrets(str(what)), 200)
        if "/" in text or "\\" in text or "http" in text.lower():
            text = "(detail withheld)"
        print(f"[trace] {_clamp_text(redact_secrets(str(where)), 80)}: {text}",
              file=_TRACE_FILE or sys.stderr, flush=True)


# ---- secret redaction --------------------------------------------------------
# Every line the tool writes for a human or a log (trace lines, job notes, job
# reports) passes through redact_secrets(). It removes secrets two ways:
#   1. exact values the running process has registered with register_secret()
#      (a token it loaded, an API key it read); this catches a secret in ANY form;
#   2. patterns for secrets the process never saw as a value: Authorization and
#      Cookie headers, bearer tokens, Google OAuth tokens and client secrets, and
#      secret-bearing URL parameters (a resumable-upload link's upload_id, an OAuth
#      code). Each pattern keeps its label ("access_token=") and hides only the value,
#      so a reader can still see WHAT was hidden.
# Redaction is a second guard: callers must still never pass a secret on purpose.

_REDACTED = "[hidden]"
_SECRET_MIN_LEN = 8                      # shorter values are too likely to match ordinary text
_SECRET_MAX_REGISTERED = 64              # a process holds a handful of secrets; more means a bug
_registered_secrets: set[str] = set()
_registered_lock = threading.Lock()

# Labels whose VALUE is a secret. _SECRET_KEYS is unambiguous and is matched in any
# form ("k: v", "k=v", JSON "k": "v"). _SECRET_URL_KEYS adds short, common words
# ("code", "key", "token") that are hidden ONLY as URL query parameters (?code=...),
# so ordinary messages such as "exit code=1" stay readable for failure tracing.
_SECRET_KEYS = (r"access_token|refresh_token|id_token|client_secret|upload_id|code_verifier|"
                r"api_key|apikey|password|passwd")
_SECRET_URL_KEYS = _SECRET_KEYS + r"|code|key|sig|signature|token|secret"
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # "Authorization: Bearer abc", "Proxy-Authorization: Basic abc" (the whole value).
    (re.compile(r"(?i)\b((?:proxy-)?authorization\s*[:=]\s*)(?:[A-Za-z]+\s+)?[^\s\"',;]+"), r"\1" + _REDACTED),
    # "Cookie: a=b; c=d" (to the end of the line or a closing quote).
    (re.compile(r"(?i)\b((?:set-)?cookie\s*:\s*)[^\r\n\"]+"), r"\1" + _REDACTED),
    # A bare bearer token anywhere.
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/-]+=*"), r"\1" + _REDACTED),
    # Google OAuth access tokens (ya29.), refresh tokens (1//), client secrets (GOCSPX-).
    (re.compile(r"\bya29\.[A-Za-z0-9._-]+"), _REDACTED),
    (re.compile(r"(?<![A-Za-z0-9])1//[A-Za-z0-9._-]{10,}"), _REDACTED),
    (re.compile(r"\bGOCSPX-[A-Za-z0-9_-]+"), _REDACTED),
    # YouTube's login cookies by name, wherever they appear ("SAPISID=abc").
    (re.compile(r"\b((?:__Secure-[0-9A-Za-z-]+|SAPISID|APISID|HSID|SSID|SID|LOGIN_INFO)=)[^;\s\"']+"),
     r"\1" + _REDACTED),
    # Secret query parameters: "?upload_id=abc&x=1" keeps "?upload_id=" and "&x=1".
    (re.compile(r"(?i)([?&](?:" + _SECRET_URL_KEYS + r")=)[^&\s#\"']+"), r"\1" + _REDACTED),
    # "refresh_token: abc", "client_secret=abc", '"access_token": "abc"'.
    (re.compile(r"(?i)\b(\"?(?:" + _SECRET_KEYS + r")\"?\s*[:=]\s*\"?)(?!\[hidden\])[^\s\"&,;}]+"),
     r"\1" + _REDACTED),
)


def register_secret(value: Optional[str]) -> None:
    """Remember an exact secret value so redact_secrets() hides it wherever it appears.

    Values shorter than _SECRET_MIN_LEN are ignored (they would hide ordinary
    words). The set is capped at _SECRET_MAX_REGISTERED: a process registering
    more is leaking registrations, and the oldest are NOT dropped (dropping one
    could reveal it), so further values are refused and a trace line says so.
    Called by: secret_files._resolve_acoustid_key(), keyring_logins._register_secret_text(),
    gdrive_auth._load_client(), gdrive_auth._pkce_pair(), gdrive_auth._token_from_response(),
    gdrive_auth.access_token(), _LoopbackHandler.do_GET(), gdrive_auth.login(), DriveClient.upload().
    """
    if not isinstance(value, str) or len(value) < _SECRET_MIN_LEN:
        return
    with _registered_lock:
        if value in _registered_secrets:
            return
        if len(_registered_secrets) >= _SECRET_MAX_REGISTERED:
            full = True
        else:
            _registered_secrets.add(value)
            full = False
    if full:
        _trace("register_secret", "refused: too many registered secrets")


def forget_secret(value: Optional[str]) -> None:
    """Stop hiding `value` (after the secret is deleted, e.g. on logout).

    Called by: keyring_logins.delete_secret(), gdrive_auth.logout().
    """
    if isinstance(value, str):
        with _registered_lock:
            _registered_secrets.discard(value)


def redact_secrets(text: str) -> str:
    """Return `text` with every registered secret and every secret-shaped value replaced by [hidden].

    Pure and cheap: patterns are compiled once, and registered values are
    replaced longest first (so a secret that contains another is hidden whole).
    Never raises on a str; anything else is converted with str() first.
    Called by: _trace(), job_notes.note(), redact_tree(), gdrive_auth._google_error().
    """
    result = str(text)
    with _registered_lock:
        known = sorted(_registered_secrets, key=len, reverse=True)
    for value in known:
        if value in result:
            result = result.replace(value, _REDACTED)
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact_tree(value: Any) -> Any:
    """redact_secrets() applied to every string inside nested lists, tuples and dicts (keys too).

    Used on structured records (a job report) so a secret is hidden inside each
    string, instead of running the patterns over serialized JSON, where a pattern
    could run across a closing quote and damage the file.
    Called by: downloader_client._save_report().
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {redact_tree(k) if isinstance(k, str) else k: redact_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(redact_tree(item) for item in value)
    return value


def _new_staging_dir(library_root: Path) -> Path:
    """Create the staging folder (.yt-staging-*) inside the library.

    Downloads land here first and are moved into <Artist>/<Album> only when
    complete, so a broken download never sits among finished tracks. The
    folder is removed when the track (or the --wait download) is finished.

    Called by: download_tracks(), DownloaderSession._run_track().
    """
    return Path(tempfile.mkdtemp(prefix=".yt-staging-", dir=str(library_root)))


def _unpredictable_sibling(path: Path, tag: str) -> Path:
    """A name beside `path` that nobody can guess: <name>.<12 random hex>.<tag><extension>.

    ffmpeg writes its result to a new file and the result then replaces the
    original. A fixed name (Song.retag.m4a) let another account that can write
    into a shared library plant a link under that name and have ffmpeg follow
    it. Nobody can plant a link at a name that is only chosen at this moment.
    The name still ends in .<tag>.<extension>, so the start-up sweep that deletes
    unfinished copies (*.retag.* and *.notetag.*) still finds a leftover.
    Called by: tagging._retag_existing(), note_copies._write_comment().
    """
    return path.with_name(f"{path.stem}.{secrets.token_hex(6)}.{tag}{path.suffix}")


def _ensure_not_symlink(path: Path, description: str) -> None:
    """Raise if `path` is a symlink, so we never write through a planted link.

    Nothing there yet (or a missing folder on the way) is fine: there is no
    link to follow. Any other failure to look (no permission, an I/O error)
    is refused, because "could not check" must not count as "checked".
    Called by: LastSearchCache.save(), LibraryIndex._save_locked(), PersistentQueue._save_locked(),
    _retag_existing(), convert._place(), ytdlp_run._reencode(), note_copies._write_comment(),
    note_copies._write_sidecar().
    """
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return
    except (OSError, ValueError) as exc:
        raise YTMusicWrapperError(
            f"Refusing to write the {description}: it could not be checked "
            f"({type(exc).__name__})") from None
    if stat.S_ISLNK(st.st_mode):
        raise YTMusicWrapperError(
            f"Refusing to overwrite symlinked {description}: {path}"
        )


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


def _ensure_private_dir(path: Path) -> Path:
    """Create `path` if needed as a folder only you can change, and return it.

    Refuses a symlink or a folder owned by someone else. Tightens the
    permissions to 0700. Any problem raises YTMusicWrapperError.
    Called by: _config_dir(), _cookie_folder(), _private_cookie_copy(), note_editors._edit_dir(),
    cookies_command._keep_self_test(), _mpv_parent_dir(), signin._run_signin_browser(),
    keyring_logins._tool_gnupg_home(), keyring_logins._unlocked_dir().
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


def _reap_child(proc: "subprocess.Popen[Any]") -> None:
    """Collect `proc`'s exit in a background thread, so it never stays <defunct> (a zombie) while we run on.

    A child nobody waits for stays in the process table after it ends until the
    program that started it exits. A command ends quickly, but the window runs for
    days, and every background downloader, look-ahead helper or mpv it started
    would pile up. The thread only sleeps in waitpid; it ends with the child, and
    never keeps the program from exiting (daemon).
    Called by: downloader_client._dl_start_session(), playback._spawn_prefetcher(),
    MpvSession._open_persistent_now(), gdrive_auth._open_in_browser().
    """
    threading.Thread(target=proc.wait, name="child-reaper", daemon=True).start()


def _private_dir_at(cand: Path) -> Optional[Path]:
    """Make `cand` (0700) if needed and return it when it is a real folder of ours, else None.

    Called by: _private_state_dir(), _private_ram_dir().
    """
    try:
        cand.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = cand.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            return None
        if st.st_mode & 0o077:
            cand.chmod(0o700)
        return cand
    except OSError:
        return None


def _private_ram_dir() -> Optional[Path]:
    """The private folder for secrets: $XDG_RUNTIME_DIR/ytmusic-cli, or on a Mac the per-user temp folder.

    Unlike _private_state_dir() there is NO fallback to ~/.cache.
    Secrets that must never be left in the home folder (an opened login) go only
    here: over ssh or from cron there may be no such folder, and the caller then
    refuses instead. On a Mac the per-user temp folder (macos.user_temp_dir) is
    private to the user and is where keyring_logins keeps opened logins too.
    NOTE: on a Mac this is on disk (not memory): see cookie_files._warn_disk_not_encrypted().
    Called by: cookie_files._private_cookie_copy(), cookie_files._sweep_cookie_copies(),
    cookie_files._in_private_ram_dir().
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime.startswith("/"):
        found = _private_dir_at(Path(runtime) / _STATE_DIR_NAME)
        if found is not None:
            return found
    mac_temp = user_temp_dir()
    if mac_temp is not None:
        return _private_dir_at(mac_temp / _STATE_DIR_NAME)
    return None


@functools.lru_cache(maxsize=1)
def _private_state_dir() -> Optional[Path]:
    """Find (or create) a folder only we can read, for small state files.

    Tries $XDG_RUNTIME_DIR/ytmusic-cli (Linux), then on a Mac the private
    per-user temp folder (macos.user_temp_dir, 14.1.3_Mac), then
    ~/.cache/ytmusic-cli. The last is on disk in the home folder, so only data that is already plain text may go there (a plain cookies.txt
    copy); secrets and encrypted profiles never do: see _private_ram_dir().

    Called by: 14 functions, e.g. _last_socket_file(), _private_cookie_copy(), downloader_state._dl_file(),
    note_editors._edit_dir(), job_notes._log_path().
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
        found = _private_dir_at(cand)
        if found is not None:
            return found
    return None


def _version_tuple(text: str) -> tuple[int, int, int, int]:
    """Turn "2026.06.09" into (2026, 6, 9, 0) so versions can be compared.

    Called by: _check_ytdlp_version(), _mpv_common_args(), _warn_if_ytdlp_old(), tool_commands._ytdlp_for_mpv().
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

        Called by: 19 functions, e.g. _task_from_dict(), _collect_download(), playable_target(), _refresh_targets(),
        _sidecar_text().
    """
    return f"{BASE_URL}/watch?v={video_id}"


def playlist_url(playlist_id: str) -> str:
    """The YouTube Music link for a playlist ID (a leading "VL" is dropped).

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_playlist(), services.copy_forms(), services.open_link().
    """
    return f"{BASE_URL}/playlist?list={re.sub(r'^VL', '', playlist_id)}"


def podcast_id(value: str) -> str:
    """A podcast's playlist ID ("PL..."): the "MPSP" browse prefix, when there is one, is dropped.

    A podcast has one ID however it was written, as a playlist has (the "VL" prefix).
    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_podcast(), notes.link_kind(), notes.make_key(),
    services.copy_forms(), services._podcast_listing(), podcast_url(), YouTubeMusic.episode_show().
    """
    return value[len(_PODCAST_BROWSE_PREFIX):] if value.startswith(_PODCAST_BROWSE_PREFIX) else value


_VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")


def episode_video_id(value: str) -> Optional[str]:
    """The video ID inside an episode's browse ID ("MPED" + 11 characters), or None for anything else.

    An episode plays, downloads and is noted by its video ID; this is the one place that turns one into the other.
    Called by: extract_video_id(), _looks_like_bare_id(), notes.link_kind(),
    commands_download._collect_download(), commands_queue._resolve_queue_target().
    """
    if not isinstance(value, str) or not value.startswith(_EPISODE_BROWSE_PREFIX):
        return None
    rest = value[len(_EPISODE_BROWSE_PREFIX):]
    return rest if _VIDEO_ID_RE.fullmatch(rest) else None


def extract_video_id(value: str) -> str:
    """extract_id() for a song or an episode: an episode's "MPED..." browse ID becomes its video ID.

    Called by: YouTubeMusic.get_song(), get_lyrics(), get_related_tracks(), resolve_song_entry(),
    library_lookup().
    """
    vid = extract_id(value)
    return episode_video_id(vid) or vid


def podcast_url(playlist_id: str) -> str:
    """The YouTube Music link for a podcast (its playlist ID, without the "MPSP" browse prefix).

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_podcast(), services.copy_forms(),
    services._podcast_listing().
    """
    return f"{BASE_URL}/podcast/{podcast_id(playlist_id)}"


def album_url(browse_id: str) -> str:
    """The YouTube Music link for an album browse ID.

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_album(), services.copy_forms(), services.open_link().
    """
    return f"{BASE_URL}/browse/{browse_id}"


def artist_url(channel_id: str) -> str:
    """The YouTube Music link for an artist channel ID.

    Called by: YouTubeMusic._to_result(), YouTubeMusic.get_artist(), services._artist_listing(),
    services.copy_forms().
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
    Called by: _mpv_safe_url(), extract_id(), _safe_remote_url(), _looks_like_id_or_url(),
    playback._probe_stream_error().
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
    for key in (("list", "v") if prefer == "list" else ("v", "list")):
        if query.get(key) and _RAW_ID_RE.match(query[key][0]):
            return query[key][0]
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.hostname and parsed.hostname.lower().endswith("youtu.be") and parts:
        if _RAW_ID_RE.match(parts[0]):
            return parts[0]
    if len(parts) >= 2 and parts[0] in {
        "channel", "browse", "podcast", "shorts", "embed", "live", "v",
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
    if not _RAW_ID_RE.match(token):
        return False
    if episode_video_id(token) is not None:
        return True     # an episode's ID is "MPED" + a video ID, which may hold no digit or "_"
    if _is_plain_word(token):
        return False
    if len(token) == 11:
        return True
    if token.startswith(_PODCAST_BROWSE_PREFIX) and len(token) >= 13:
        return True
    return (
        len(token) >= 13
        and token.startswith(_ID_PREFIXES)
        and re.search(r"[0-9_]", token) is not None
    )


def _looks_like_id_or_url(value: str) -> bool:
    """True if the text should be treated as an ID or link, not searched for.

    Called by: commands_queue._resolve_queue_target(), cli._cmd_search(), cli._cmd_play(),
    commands_download._collect_download(), services.is_link(), commands_player._podcast_target().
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

