"""ytmusic_cli/logins.py: everything about logins (cookies).

Saved cookie files and defaults, signing in with a browser (including the
root-ownership check of the browser program, 13.0.0), logins saved
encrypted in the keyring, gpg-agent holding a password for 15 minutes
(`cookies keep`, 13.0.0), and the `cookies` command itself.

Sections in this file (same numbers as in 12.2.1):
    5c. SAVED COOKIE FILES (added in 12.1.9)
    5c-2. SIGN IN WITH A BROWSER, AND LOGINS SAVED IN THE KEYRING
    14b. COOKIES COMMAND (added in 12.1.9)
"""

import argparse
import atexit
import contextlib
import getpass
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from .constants import (
    _BROWSERS, _CONTROL_RE, _COOKIE_CONFIG_MAX_BYTES, _COOKIE_CONFIG_NAME, _COOKIE_CONTEXTS,
    _COOKIE_DEFAULT_FOLDER, _COOKIE_DOMAINS, _COOKIE_MAX_BYTES, _MAX_INPUT,
    _MAX_PROMPT_INVALID, _MPV_COOKIE_COPY, _others_can_write, _PROFILE_NAME_RE,
    _STATE_DIR_NAME, PROG, UntrustedProgramError, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_private_dir, _private_state_dir, _read_small_file, _resolve_tool,
    _strip_control, _trace,
)
from .secret_files import _validate_private_file


# ============================================================================
# 5c. SAVED COOKIE FILES (added in 12.1.9)
# ============================================================================
#
# A "cookie source" is one of these, written the same way on the command line
# and in cookies.json:
#   a browser name     firefox, chrome ...       yt-dlp reads that browser
#   a profile name     work                      a NAME.txt in the cookie folder
#   a file path        ~/Downloads/cookies.txt   any Netscape cookies.txt file
#   none               no login (overrides a saved default for one run)
# Files are only read through _checked_cookie_file(). yt-dlp only ever sees
# a private temporary copy of them (see _cookie_copy()), so it cannot rewrite
# the file you saved.


def _config_dir() -> Path:
    """Return ~/.config/ytmusic-cli (or $XDG_CONFIG_HOME/ytmusic-cli), made 0700.

    It holds cookies.json: your cookie folder and your saved defaults.
    Called by: _load_cookie_config(), _save_cookie_config(), _cookie_folder().
    """
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg.startswith("/") else Path.home() / ".config"
    return _ensure_private_dir(base / _STATE_DIR_NAME)


def _atomic_write_private(dest: Path, data: bytes) -> None:
    """Write `data` to `dest` so a crash never leaves a half-written file.

    The bytes go to a new temporary file, created 0600 and never through a
    symlink. os.replace() then swaps it into place. Called by:
    _save_cookie_config(), _cookies_import(), _private_cookie_copy().
    """
    if dest.is_symlink():
        raise YTMusicWrapperError(f"Refusing to write through a symlink: {dest.name}")
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, dest)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise YTMusicWrapperError(
            f"Could not write {dest.name}: {exc.strerror or exc}"
        ) from exc


def _check_cookie_text(data: bytes, what: str) -> tuple[int, int]:
    """Check that `data` is a Netscape cookies.txt file with YouTube/Google cookies.

    Returns (number of cookies, number of YouTube/Google cookies). Only line
    numbers and field counts appear in error messages, never cookie values.
    Called by: _checked_cookie_file().
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise YTMusicWrapperError(f"{what} is not a text file.") from None
    if _CONTROL_RE.search(text.replace("\t", "").replace("\r", "").replace("\n", "")):
        raise YTMusicWrapperError(f"{what} contains control characters.")
    total = ours = 0
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue  # a comment, such as the "# Netscape HTTP Cookie File" header
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]  # an HttpOnly cookie line, same format
        fields = line.split("\t")
        if len(fields) != 7:
            raise YTMusicWrapperError(
                f"{what} is not a Netscape cookies.txt file: line {lineno} has "
                f"{len(fields)} tab-separated fields, expected 7. Export it as "
                "'Netscape cookies.txt' from a cookie extension."
            )
        total += 1
        domain = fields[0].lstrip(".").lower()
        if any(domain == d or domain.endswith("." + d) for d in _COOKIE_DOMAINS):
            ours += 1
    if total == 0:
        raise YTMusicWrapperError(f"{what} contains no cookies.")
    if ours == 0:
        raise YTMusicWrapperError(
            f"{what} contains no YouTube or Google cookies, so it cannot help."
        )
    return total, ours


def _checked_cookie_file(path_str: str, what: str) -> tuple[str, int, int]:
    """Check one cookie file before it is used: (full path, cookies, YouTube/Google).

    First the secret-file checks of _validate_private_file() (home or
    private runtime folder, regular file, not a symlink, yours, made 0600),
    then the size limit (1 MB) and the cookies.txt format checks.
    Called by: _cookie_location(), _cookies_import(), _cookies_status().
    """
    # _validate_private_file adds the word "file" itself ("Cookie file ...").
    checked = _validate_private_file(path_str, what.removesuffix(" file"))
    data = _read_small_file(Path(checked), _COOKIE_MAX_BYTES, require_owner=True)
    if data is None:
        raise YTMusicWrapperError(f"{what} is missing, larger than 1 MB, or unreadable.")
    total, ours = _check_cookie_text(data, what)
    return checked, total, ours


def _checked_cookie_folder(raw: str, create: bool) -> Path:
    """Check a cookie folder path and return it. Creates it only when `create`.

    It must be an absolute path (or start with ~), inside your home folder,
    not a symlink, owned by you, and not writable by group or others.
    Called by: _cookie_folder(), _cookies_folder().
    """
    clean = _strip_control(str(raw or "")).strip()
    if not clean or len(clean) > _MAX_INPUT:
        raise YTMusicWrapperError("Cookie folder path is empty or too long.")
    path = Path(clean).expanduser()
    if not path.is_absolute():
        raise YTMusicWrapperError("Cookie folder must be an absolute path or start with ~/.")
    if path.is_symlink():
        raise YTMusicWrapperError(f"Cookie folder is a symlink: {path}")
    home = Path.home().resolve()
    try:
        path.resolve(strict=False).relative_to(home)
    except ValueError:
        raise YTMusicWrapperError(
            f"Cookie folder must be inside your home folder ({home})."
        ) from None
    if create and not path.exists():
        try:
            path.mkdir(mode=0o700, parents=True)
        except OSError as exc:
            raise YTMusicWrapperError(
                f"Cannot create the cookie folder {path}: {exc.strerror or exc}"
            ) from None
    if not path.is_dir():
        raise YTMusicWrapperError(
            f"Cookie folder does not exist: {path}. Create it, or go back to the "
            f"default with: {PROG} cookies folder default"
        )
    st = path.stat()
    if st.st_uid != os.getuid():
        raise YTMusicWrapperError(f"Cookie folder is owned by another user: {path}")
    if st.st_mode & 0o022:
        raise YTMusicWrapperError(
            f"Cookie folder can be changed by other accounts. Fix it with: chmod go-w {path}"
        )
    return path.resolve()


def _load_cookie_config() -> dict[str, Any]:
    """Read cookies.json (your cookie folder and saved defaults). {} if missing.

    A file that is not yours, is too big, or is damaged is ignored with a
    warning. Called by: _cookie_folder(), _cookie_default(),
    _store_cookie_default(), _cookies_folder(), _cookies_remove().
    """
    path = _config_dir() / _COOKIE_CONFIG_NAME
    if not os.path.lexists(path):
        return {}
    data = _read_small_file(path, _COOKIE_CONFIG_MAX_BYTES, require_owner=True)
    try:
        cfg = json.loads(data.decode("utf-8")) if data is not None else None
    except (ValueError, RecursionError):
        cfg = None
    if not isinstance(cfg, dict):
        print(f"Warning: {path} is unreadable, not yours, or damaged; "
              "using the defaults.", file=sys.stderr)
        return {}
    return cfg


def _save_cookie_config(cfg: dict[str, Any]) -> None:
    """Write cookies.json atomically with 0600 permissions.

    Called by: _store_cookie_default(), _cookies_folder(), _cookies_remove().
    """
    body = (json.dumps(cfg, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_private(_config_dir() / _COOKIE_CONFIG_NAME, body)


def _cookie_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return the "defaults" part of the settings as a dict (always a dict).

    Called by: _cookie_default(), _store_cookie_default(), _cookies_status(),
    _cookies_remove().
    """
    defaults = cfg.get("defaults")
    return defaults if isinstance(defaults, dict) else {}


def _cookie_folder(create: bool = False) -> Path:
    """Return the folder that holds saved profiles: yours if set, else the default.

    With create=True the default folder is made (0700) if it is missing.
    Called by: _cookie_location(), _cookies_status(), _cookies_import(),
    _cookies_choose(), _cookies_folder(), _cookies_remove().
    """
    raw = _load_cookie_config().get("folder")
    if isinstance(raw, str) and raw:
        return _checked_cookie_folder(raw, create=create)
    default = _config_dir() / _COOKIE_DEFAULT_FOLDER
    return _ensure_private_dir(default) if create else default


def _list_profiles(folder: Path) -> list[str]:
    """Return the names of the saved profiles in `folder`, sorted.

    A profile is a plain NAME.txt file (not a symlink) whose NAME matches
    _PROFILE_NAME_RE. Called by: _cookies_status(), _cookies_choose().
    """
    if not folder.is_dir():
        return []
    names = [
        entry.stem for entry in folder.iterdir()
        if entry.suffix == ".txt" and _PROFILE_NAME_RE.match(entry.stem)
        and entry.is_file() and not entry.is_symlink()
    ]
    return sorted(names)


def _parse_cookie_source(text: str) -> tuple[str, str]:
    """Sort user text into (kind, value): ('off', ''), ('browser', name),
    ('keyring', name), ('profile', name) or ('file', path). Raises
    YTMusicWrapperError otherwise.

    Rules, in order: "none" turns the login off; a browser name is a browser;
    "keyring:NAME" is a login saved (encrypted) in the keyring by `cookies
    login`; text with a "/" or starting with "~" is a file path; letters,
    digits, _ and - alone name a saved profile. Called by: _cookie_location(),
    _cookie_source_arg(), _store_cookie_default(), _describe_cookie_text().
    """
    raw = _strip_control(str(text or "")).strip()
    if not raw or len(raw) > _MAX_INPUT:
        raise YTMusicWrapperError("Cookie source is empty or too long.")
    low = raw.lower()
    if low == "none":
        return ("off", "")
    if low in _BROWSERS:
        return ("browser", low)
    if low.startswith(_KEYRING_PREFIX):
        name = raw[len(_KEYRING_PREFIX):]
        if not _PROFILE_NAME_RE.match(name):
            raise YTMusicWrapperError("A saved login name uses 1-40 letters, digits, _ or -.")
        return ("keyring", name)
    if "/" in raw or raw.startswith("~"):
        return ("file", raw)
    if _PROFILE_NAME_RE.match(raw):
        return ("profile", raw)
    raise YTMusicWrapperError(
        f"'{raw}' is not a browser ({', '.join(_BROWSERS)}), keyring:NAME, a saved "
        "profile name (letters, digits, _ and -), a file path (it contains /), or 'none'."
    )


def _cookie_location(text: str) -> Optional[tuple[str, str]]:
    """Check a cookie source and return ('browser', name), ('file', checked path),
    or None for "none". Raises YTMusicWrapperError if the source is unusable.

    Called by: _cookie_copy(), _mpv_cookie_entry(), _store_cookie_default().
    """
    kind, value = _parse_cookie_source(text)
    if kind == "off":
        return None
    if kind == "browser":
        return ("browser", value)
    if kind == "keyring":
        # Only _prepare_login() opens a saved login (it asks the password), at
        # the start of a command; everything after it gets the opened copy.
        raise YTMusicWrapperError(
            f"The saved login '{value}' is locked in the keyring. It is opened, with "
            "its password, at the start of a download or play command in a terminal."
        )
    if kind == "profile":
        path = _cookie_folder(create=False) / f"{value}.txt"
        if not os.path.lexists(path):
            raise YTMusicWrapperError(
                f"No saved profile named '{value}'. See `cookies status`."
            )
        return ("file", _checked_cookie_file(str(path), f"Saved profile '{value}'")[0])
    return ("file", _checked_cookie_file(value, "Cookie file")[0])


def _cookie_default(context: str) -> Optional[str]:
    """Return the saved default text for "download" or "mpv", or None.

    A settings folder or file that cannot be read gives a warning and None,
    so playback and downloads go on without a saved login.
    Called by: _prepare_login().
    """
    try:
        cfg = _load_cookie_config()
    except YTMusicWrapperError as exc:
        print(f"Warning: saved cookie settings ignored: {exc}", file=sys.stderr)
        return None
    value = _cookie_defaults(cfg).get(context)
    _trace("_cookie_default", f"saved {context} default: "
           + _login_kind(value if isinstance(value, str) else None))
    return value if isinstance(value, str) and value else None


def _login_kind(text: Optional[str]) -> str:
    """The KIND of a cookie source, for trace lines: never its path or profile name.

    Returns "none", "browser <name>", "saved profile", "cookie file" or
    "unreadable setting".

    Called by: _cookie_default(), _prepare_login().
    """
    if not text:
        return "none"
    try:
        kind, value = _parse_cookie_source(text)
    except YTMusicWrapperError:
        return "unreadable setting"
    return {"off": "none", "browser": f"browser {value}", "profile": "saved profile",
            "keyring": "saved keyring login", "file": "cookie file"}[kind]


def _describe_cookie_text(text: Optional[str]) -> str:
    """Say in words what a cookie source is, for messages. Never shows cookie values.

    Called by: _cookies_status(), _store_cookie_default().
    """
    if not text:
        return "none"
    try:
        kind, value = _parse_cookie_source(text)
    except YTMusicWrapperError:
        return "(unreadable setting)"
    if kind == "off":
        return "none"
    if kind == "browser":
        return f"browser {value}"
    if kind == "profile":
        return f"saved profile '{value}'"
    if kind == "keyring":
        return f"saved login '{value}' (keyring, asks its password)"
    return f"file {value}"


def _store_cookie_default(text: Optional[str], contexts: tuple[str, ...]) -> str:
    """Save `text` as the default for each context (None turns it off). Returns a message.

    The source is checked first, so a broken default is never stored. Files are
    stored by their full path, profiles and browsers by name, saved logins
    as "keyring:NAME".
    Called by: _cookies_use(), _cookies_choose(), _cookies_import(), _signin_flow().
    """
    kind, value = _parse_cookie_source(text or "none")
    stored: Optional[str]
    if kind == "keyring":
        # A saved login is checked by name only: opening it would need its password.
        if value not in _keyring_names(_load_cookie_config()):
            raise YTMusicWrapperError(f"No saved login named '{value}'. See `{PROG} cookies status`.")
        stored = _KEYRING_PREFIX + value
    else:
        location = _cookie_location(text or "none")
        if location is None:
            stored = None
        elif kind == "file":
            stored = location[1]
        else:
            stored = value
    cfg = _load_cookie_config()
    defaults = _cookie_defaults(cfg)
    for context in contexts:
        if stored:
            defaults[context] = stored
        else:
            defaults.pop(context, None)
    cfg["defaults"] = defaults
    _save_cookie_config(cfg)
    return f"Default for {', '.join(contexts)}: {_describe_cookie_text(stored)}"


def _contexts_for(choice: str) -> tuple[str, ...]:
    """Turn "download", "mpv" or "both" into a tuple of contexts.

    Called by: _cookies_import(), _cookies_use(), _cookies_choose().
    """
    return _COOKIE_CONTEXTS if choice == "both" else (choice,)


def _private_cookie_copy(src: str, name: str, folder: Optional[Path] = None) -> Path:
    """Copy a checked cookie file into a private folder; return the copy's path.

    folder   where the copy goes. None means the "cookies" folder inside your
             private state folder (the runtime folder, or cache/ytmusic-cli).
    The copy is 0600 inside a 0700 folder. The source is read again through
    an owner-checked handle, so it cannot be swapped during the copy.
    Called by: _cookie_copy() (no folder) and _mpv_cookie_entry() (mpv's
    private ytm-* folder).
    """
    if folder is None:
        base = _private_state_dir()
        if base is None:
            raise YTMusicWrapperError("No private folder is available for a cookie copy.")
        folder = _ensure_private_dir(base / "cookies")
    data = _read_small_file(Path(src), _COOKIE_MAX_BYTES, require_owner=True)
    if data is None:
        raise YTMusicWrapperError("The cookie file could not be read for the copy.")
    dest = folder / name
    _atomic_write_private(dest, data)
    return dest


@contextlib.contextmanager
def _cookie_copy(text: Optional[str]):
    """Give yt-dlp the login you chose for ONE run.

    Yields None (no login), ("browser", name), or ("file", path of a private
    copy). The copy is deleted when the `with` block ends, so yt-dlp can
    rewrite it freely without touching your saved file. Raises
    YTMusicWrapperError if the source is unusable. Called by: _run_ytdlp(),
    _ytdlp_flat_playlist(), _probe_stream_error().
    """
    location = _cookie_location(text) if text else None
    if location is None or location[0] == "browser":
        yield location
        return
    copy = _private_cookie_copy(location[1], f"run-{secrets.token_hex(8)}.txt")
    try:
        yield ("file", str(copy))
    finally:
        with contextlib.suppress(OSError):
            copy.unlink()


def _ydl_cookie_opts(chosen: Optional[tuple[str, str]]) -> dict[str, Any]:
    """Turn a _cookie_copy() value into yt-dlp Python API options.

    A browser becomes cookiesfrombrowser, a file becomes cookiefile.
    Called by: _download_once(), _ytdlp_flat_playlist().
    """
    if chosen is None:
        return {}
    kind, value = chosen
    if kind == "browser":
        return {"cookiesfrombrowser": (value,)}
    return {"cookiefile": value}


def _mpv_cookie_entry(private_dir: Path) -> Optional[tuple[str, str]]:
    """Turn MPV_YTDL_COOKIES into the yt-dlp option mpv should receive, or None.

    A browser becomes ("cookies-from-browser", name). A profile or file is
    copied to mpv-cookies.txt inside `private_dir` (the new mpv's own 0700
    ytm-* folder) and becomes ("cookies", path). The copy is deleted with
    that folder when the mpv closes. A problem prints a warning and leaves
    the login off. Called by: _ytdl_options_arg().
    """
    text = os.environ.get("MPV_YTDL_COOKIES", "").strip()
    if not text:
        return None
    try:
        location = _cookie_location(text)
        if location is None:
            return None
        if location[0] == "browser":
            _trace("_mpv_cookie_entry", f"this mpv uses the {location[1]} browser login")
            return ("cookies-from-browser", location[1])
        copy = _private_cookie_copy(location[1], _MPV_COOKIE_COPY, private_dir)
    except YTMusicWrapperError as exc:
        print(f"Warning: MPV_YTDL_COOKIES ignored: {exc}", file=sys.stderr)
        return None
    _trace("_mpv_cookie_entry", "this mpv got its own private cookie copy")
    return ("cookies", str(copy))

# ============================================================================
# 5c-2. SIGN IN WITH A BROWSER, AND LOGINS SAVED IN THE KEYRING
# ============================================================================
#
# `cookies login` (and the question at the start of a command that has no
# login) opens a NEW, EMPTY browser profile used only for this. You sign in
# to YouTube there yourself: the tool never sees your Google password. When
# you close that browser, its YouTube/Google cookies are read (with
# yt-dlp's own cookie reader) and the profile folder is deleted.
#
# Then the login is either
#   used once   kept only in your in-memory runtime folder, then deleted, or
#   saved      ENCRYPTED with a password you choose (gpg, AES-256), and the
#              encrypted text stored in your desktop keyring (secret-tool).
#              The password is never stored on disk. It is asked every time a
#              saved login is opened, unless `cookies keep on` is set: then the
#              tool's OWN gpg-agent (not yours) holds the password in its memory
#              for at most 15 minutes (_KEEP_SECONDS), and the opened login is
#              still deleted when each command ends. The encrypted text alone
#              cannot be read without the password, not even by root.
#
# An opened ("unlocked") login is a 0600 file in
# $XDG_RUNTIME_DIR/ytmusic-cli/unlocked/, which is in memory, never on disk.
# It is deleted when the command ends or, for a background download, when
# the downloader no longer needs it (DownloaderSession._release_unlocked).

_KEYRING_PREFIX = "keyring:"        # how a saved login is named in --cookies and defaults
_KEYRING_APP = "ytmusic-cli"         # the keyring entry's "application" attribute
_UNLOCKED_DIR_NAME = "unlocked"      # folder for opened logins, inside the runtime folder
_ONCE_NAME = "once.txt"              # a "use once" login waiting for the next command
_ONCE_MAX_AGE = 1800.0               # seconds a "use once" login may wait
_SIGNIN_TIMEOUT = 1200.0             # seconds the sign-in window may stay open
_PASSWORD_MIN = 10                   # characters, for a new saved-login password
_PASSWORD_MAX = 1024
_PASSWORD_TRIES = 3
_KEEP_SECONDS = 900                  # `cookies keep on`: gpg-agent holds a saved login's password this long (15 min)
_OLD_KEEP_PREFIX = "keep-"           # 12.2.1 left opened logins as keep-<name>.txt; any left over is deleted
_GPG_HOME_NAME = "gnupg"             # the tool's own gpg folder: ~/.local/share/ytmusic-cli/gnupg
# The tool's own gpg-agent settings. default- and max-cache-ttl together mean a
# password is held at most 15 minutes after it was typed, however often it is used.
# allow-preset-passphrase lets the tool hand over a password it has just checked.
_GPG_AGENT_CONF = (
    "# Written by ytmusic-cli. Changes are overwritten.\n"
    f"default-cache-ttl {_KEEP_SECONDS}\n"
    f"max-cache-ttl {_KEEP_SECONDS}\n"
    "allow-preset-passphrase\n"
    "allow-loopback-pinentry\n"
).encode("ascii")
_GPG_SALT_RE = re.compile(rb"\bsalt ([0-9A-Fa-f]{16})\b")   # in `gpg --list-packets` output
# Cookies that only exist after a real YouTube sign-in.
_SIGNIN_COOKIES = ("SAPISID", "__Secure-3PSID")
# Where the sign-in window opens: Google's sign-in, which then signs in to
# YouTube and goes on to YouTube Music (what YouTube's own button does).
_SIGNIN_URL = "https://accounts.google.com/ServiceLogin?" + urlencode({
    "service": "youtube",
    "continue": "https://www.youtube.com/signin?" + urlencode(
        {"action_handle_signin": "true", "next": "https://music.youtube.com/"}),
})
# (name yt-dlp uses, what you see, program names to look for, Chromium-based?)
_SIGNIN_BROWSERS: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    ("firefox", "Firefox (recommended)", ("firefox",), False),
    # Mullvad Browser is a hardened Firefox build: same profile and cookie format,
    # so it is read as "firefox". Its launcher is a shell script in /usr/lib.
    ("firefox", "Mullvad Browser", ("mullvad-browser",), False),
    ("chromium", "Chromium", ("chromium", "chromium-browser"), True),
    ("brave", "Brave", ("brave-browser", "brave"), True),
    ("vivaldi", "Vivaldi", ("vivaldi", "vivaldi-stable"), True),
    ("edge", "Microsoft Edge", ("microsoft-edge", "microsoft-edge-stable"), True),
    ("opera", "Opera", ("opera",), True),
    ("chrome", "Google Chrome (NOT recommended: see below)",
     ("google-chrome", "google-chrome-stable"), True),
)
_CHROME_WARNING = (
    "Note: Google Chrome is NOT recommended for privacy and security. It is\n"
    "Google's own closed-source browser and shares more of your browsing with\n"
    "Google than the others. Firefox is the recommended choice."
)
_UNLOCKED_COPIES: list[Path] = []    # opened-login files this command must delete


def _unlocked_dir() -> Path:
    """The in-memory folder for opened logins: $XDG_RUNTIME_DIR/ytmusic-cli/unlocked.

    An opened login is never written to disk. Without $XDG_RUNTIME_DIR (a
    folder in memory that only you can open, emptied when you log out)
    this refuses with YTMusicWrapperError.
    Called by: _write_unlocked(), _take_once_login(), _is_unlocked_copy(),
    _clear_all_logins(), _signin_flow().
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    state = _private_state_dir()
    if not runtime.startswith("/") or state is None or state.parent != Path(runtime):
        raise YTMusicWrapperError(
            "A login is only opened into your in-memory runtime folder, and "
            "$XDG_RUNTIME_DIR is not set here. Run this in your desktop session."
        )
    return _ensure_private_dir(state / _UNLOCKED_DIR_NAME)


def _track_unlocked(path: Path) -> None:
    """Remember an opened-login file so it is deleted when this command ends.

    Called by: _write_unlocked(), _take_once_login().
    """
    if not _UNLOCKED_COPIES:
        atexit.register(_delete_unlocked_copies)
    _UNLOCKED_COPIES.append(path)


def _write_unlocked(data: bytes) -> Path:
    """Write an opened login to a new 0600 file in _unlocked_dir(); return its path.

    It is deleted when this command ends (unless the background downloader
    takes it over: _hand_over_unlocked).
    Called by: _signin_flow(), _unlock_keyring_login().
    """
    path = _unlocked_dir() / f"use-{secrets.token_hex(8)}.txt"
    _atomic_write_private(path, data)
    _track_unlocked(path)
    return path


def _delete_unlocked_copies() -> None:
    """Delete the opened-login files of this command. Runs at exit (atexit).

    Called by: atexit, registered by _track_unlocked().
    """
    while _UNLOCKED_COPIES:
        with contextlib.suppress(OSError):
            _UNLOCKED_COPIES.pop().unlink()


def _hand_over_unlocked(text: Optional[str]) -> None:
    """The background downloader now owns this opened-login file: do not delete it at exit.

    Called by: _queue_download().
    """
    for path in list(_UNLOCKED_COPIES):
        if str(path) == text:
            _UNLOCKED_COPIES.remove(path)


def _is_unlocked_copy(text: Optional[str]) -> bool:
    """True if `text` is the path of an opened-login file (so it must be deleted after use).

    Called by: DownloaderSession.add_job().
    """
    if not text:
        return False
    try:
        path = Path(text)
        return path.parent == _unlocked_dir() and path.name.startswith("use-")
    except (YTMusicWrapperError, OSError, ValueError):
        return False


def _take_once_login() -> Optional[str]:
    """Take the "use once" login that `cookies login` left for the next command, or None.

    It becomes this command's own file (deleted when the command ends), so
    it is used exactly once. One older than 30 minutes is deleted unused.
    Called by: _prepare_login().
    """
    try:
        folder = _unlocked_dir()
    except YTMusicWrapperError:
        return None
    once = folder / _ONCE_NAME
    try:
        st = once.lstat()
    except OSError:
        return None
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
            or time.time() - st.st_mtime > _ONCE_MAX_AGE):
        with contextlib.suppress(OSError):
            once.unlink()
        return None
    path = folder / f"use-{secrets.token_hex(8)}.txt"
    try:
        os.replace(once, path)
    except OSError:
        return None
    _track_unlocked(path)
    _trace("_take_once_login", "using the sign-in you chose to use once")
    return str(path)


def _pick_number(count: int, default: Optional[int] = None) -> int:
    """Read a number from 1 to `count` (Enter = `default`). Five wrong answers or Ctrl-D cancel.

    Called by: _choose_signin_browser(), _signin_flow(), _offer_signin().
    """
    hint = f"[1-{count}" + (f", Enter = {default}]" if default else "]")
    for _ in range(_MAX_PROMPT_INVALID):
        raw = _cookie_question(f"Choice {hint}: ")
        if not raw and default:
            return default
        if raw.isdigit() and 1 <= int(raw) <= count:
            return int(raw)
        print(f"Please enter a number from 1 to {count}.")
    raise YTMusicWrapperError("Too many invalid answers; nothing was changed.")


# Folders a browser's launcher may find programs in (PATH while it runs). Only
# those that pass _root_folder_ok() are used, so ~/bin and the like never are.
_TRUSTED_PATH_DIRS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin",
                      "/sbin", "/bin", "/snap/bin")
# Environment variables that make a program load extra code (libraries,
# shell start-up files, GUI modules). Removed before a browser starts, along
# with every LD_* variable. Side effect: GTK_MODULES add-ons (for example a
# screen-reader bridge) are not loaded into the sign-in window.
_UNSAFE_LAUNCH_ENV = frozenset({
    "BASH_ENV", "ENV", "GCONV_PATH", "GTK_MODULES", "GTK3_MODULES", "GTK_PATH",
    "GTK_EXE_PREFIX", "GIO_EXTRA_MODULES", "QT_PLUGIN_PATH", "PYTHONPATH",
    "PYTHONSTARTUP", "PERL5LIB", "PERL5OPT", "RUBYOPT", "NODE_OPTIONS",
})
_MAX_LINK_HOPS = 40                   # symlinks followed before giving up (the kernel's own limit)


def _owner_verdict(path: str, st: os.stat_result) -> tuple[str, str]:
    """Judge one file or folder: ("root", ""), ("user", why) or ("no", why).

    root  owned by root and nobody else can write it (no group/other write bit)
    user  owned by you, and no other account can write it (_others_can_write)
    no    anything else: owned by another account, or writable by others
    Symlinks are judged by their folder only (a link itself cannot be edited).
    Called by: _program_trust(), _root_folder_ok().
    """
    if stat.S_ISLNK(st.st_mode):
        return ("root", "")
    if st.st_uid == 0:
        if st.st_mode & 0o022:
            return ("no", f"{path} is owned by root but others can write to it")
        return ("root", "")
    if st.st_uid == os.getuid():
        if _others_can_write(st):
            return ("no", f"{path} is yours but another account can write to it")
        return ("user", f"{path} is owned by you, not by root")
    return ("no", f"{path} is owned by another account (uid {st.st_uid})")


_TRUST_ORDER = {"root": 0, "user": 1, "no": 2}


def _worse(a: tuple[str, str], b: tuple[str, str]) -> tuple[str, str]:
    """The less trusted of two verdicts (root < user < no). Called by: _program_trust()."""
    return b if _TRUST_ORDER[b[0]] > _TRUST_ORDER[a[0]] else a


def _root_folder_ok(folder: str) -> bool:
    """True if `folder` and every folder above it are root-owned and not writable by others.

    Called by: _browser_launch_env(), _program_trust().
    """
    real = os.path.realpath(folder)
    current = Path("/")
    try:
        for part in Path(real).parts:
            current = current / part if part != "/" else current
            st = os.lstat(current)
            if not stat.S_ISDIR(st.st_mode) or _owner_verdict(str(current), st)[0] != "root":
                return False
    except OSError:
        return False
    return True


def _program_trust(path: str, _depth: int = 0) -> tuple[str, str]:
    """How far the program at `path` can be trusted: ("root", ""), ("user", why) or ("no", why).

    Follows every symlink (e.g. /usr/bin/vivaldi -> /etc/alternatives/vivaldi
    -> /opt/vivaldi/vivaldi) and judges, at each step, every folder from /
    down and the file itself (_owner_verdict). For a script (#!), the
    program that runs it is judged the same way; "#!/usr/bin/env NAME" is
    looked up only in _TRUSTED_PATH_DIRS, which is also the PATH it runs with.
    "root" means no account but root can change anything on the way, so the
    program cannot be swapped between this check and its start.
    Called by: _signin_browser_scan(), _check_browser_program(), itself (interpreters).
    """
    if _depth > 3:
        return ("no", f"{path}: too many interpreters in a row")
    verdict: tuple[str, str] = ("root", "")
    current = os.path.abspath(path)
    try:
        for _ in range(_MAX_LINK_HOPS):
            parent = os.path.realpath(os.path.dirname(current))
            name = os.path.basename(current)
            if name in ("", ".", ".."):
                return ("no", f"{path}: unusable link target")
            folder = Path("/")
            for part in Path(parent).parts:
                folder = folder / part if part != "/" else folder
                st = os.lstat(folder)
                if not stat.S_ISDIR(st.st_mode):
                    return ("no", f"{folder} is not a folder")
                verdict = _worse(verdict, _owner_verdict(str(folder), st))
            target = os.path.join(parent, name)
            st = os.lstat(target)
            if stat.S_ISLNK(st.st_mode):
                link = os.readlink(target)
                current = link if os.path.isabs(link) else os.path.join(parent, link)
                continue
            break
        else:
            return ("no", f"{path}: too many symlinks")
        if not stat.S_ISREG(st.st_mode):
            return ("no", f"{target} is not a regular file")
        verdict = _worse(verdict, _owner_verdict(target, st))
        if not os.access(target, os.X_OK):
            return ("no", f"{target} is not executable")
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            first = fh.readline(256)
    except OSError as exc:
        return ("no", f"{path}: {exc.strerror or exc}")
    if verdict[0] == "no" or not first.startswith(b"#!"):
        return verdict
    words = first[2:].decode("utf-8", "replace").split()
    if not words:
        return ("no", f"{target}: empty #! line")
    interpreter = words[0]
    if os.path.basename(interpreter) == "env":
        if len(words) < 2 or words[1].startswith("-"):
            return ("no", f"{target}: '#!{interpreter}' with options cannot be checked")
        verdict = _worse(verdict, _program_trust(interpreter, _depth + 1))
        found = next((os.path.join(d, words[1]) for d in _TRUSTED_PATH_DIRS
                      if _root_folder_ok(d) and os.path.isfile(os.path.join(d, words[1]))), None)
        if found is None:
            return ("no", f"{target}: '{words[1]}' (from #!env) is not in a root-owned folder")
        interpreter = found
    return _worse(verdict, _program_trust(interpreter, _depth + 1))


def _user_browsers_allowed() -> bool:
    """True if `cookies user-browsers on` is set (off by default).

    Only the exact JSON value true counts, so a damaged setting stays off.
    Called by: _signin_browser_scan(), _check_browser_program(), _cookies_user_browsers(),
    _cookies_status().
    """
    return _load_cookie_config().get("allow_user_browsers") is True


def _user_browser_warning(label: str, why: str) -> str:
    """The warning shown whenever a browser owned by you (not root) is used. Called by: _check_browser_program()."""
    return (f"WARNING: {label} is not protected by root ({why}).\n"
            "Any program running as you could have replaced it, and it would then see the\n"
            "Google sign-in. Allowed only because `cookies user-browsers on` is set.")


def _signin_browser_scan() -> tuple[list[tuple[str, str, str, bool]], list[tuple[str, str]]]:
    """Find the sign-in browsers. Returns (usable, skipped).

    usable   (yt-dlp name, label, program, Chromium-based?), one per kind of
             install (a .deb/package copy and a snap are separate entries;
             Ubuntu's /usr/bin/firefox launches the snap, so it is the snap kind)
    skipped  (label + program, reason): found but refused by _program_trust(),
             so the menu can say why instead of hiding them
    Root-owned programs are always usable; programs owned by you only with
    `cookies user-browsers on`.
    Called by: _installed_signin_browsers(), _choose_signin_browser().
    """
    allow_user = _user_browsers_allowed()
    found: list[tuple[str, str, str, bool]] = []
    skipped: list[tuple[str, str]] = []
    for name, label, programs, chromium in _SIGNIN_BROWSERS:
        base_label = label.split(" (")[0]
        by_kind: dict[str, tuple[str, str]] = {}      # "package"/"snap" -> (program, level)
        seen: set[str] = set()
        for program in programs:
            candidates = [f"/usr/bin/{program}", f"/snap/bin/{program}"]
            on_path = shutil.which(program)
            if on_path:
                candidates.append(on_path)
            for candidate in candidates:
                real = os.path.realpath(candidate)
                if real in seen or not os.path.exists(candidate):
                    continue
                seen.add(real)
                level, why = _program_trust(candidate)
                if level == "no" or (level == "user" and not allow_user):
                    hint = (f" (allow programs owned by you with: {PROG} cookies user-browsers on)"
                            if level == "user" else "")
                    skipped.append((f"{base_label} at {candidate}", why + hint))
                    continue
                kind = "snap" if _is_snap_program(candidate) else "package"
                by_kind.setdefault(kind, (candidate, level))
        recommended = "(recommended)" in label
        for kind in ("package", "snap"):
            if kind not in by_kind:
                continue
            program, level = by_kind[kind]
            text = "snap package" if kind == "snap" else "installed package"
            if len(by_kind) == 1 and recommended:
                text += ", recommended"
            if level == "user":
                text += ", OWNED BY YOU: see warning"
            found.append((name, f"{base_label} ({text})", program, chromium))
    return found, skipped


def _installed_signin_browsers() -> list[tuple[str, str, str, bool]]:
    """The usable sign-in browsers (see _signin_browser_scan). Called by: other code needing only the list."""
    return _signin_browser_scan()[0]


def _check_browser_program(program: str, label: str) -> None:
    """Check `program` again right before it starts; raise UntrustedProgramError if it now fails.

    For a root-owned program nothing can change between this check and the
    start (only root could change it). For a program owned by you (allowed
    with `cookies user-browsers on`) the warning is printed every time.
    Called by: _run_signin_browser().
    """
    level, why = _program_trust(program)
    if level == "root":
        return
    if level == "user" and _user_browsers_allowed():
        print(_user_browser_warning(label, why), file=sys.stderr)
        return
    hint = (f" To allow browsers owned by you (less safe): {PROG} cookies user-browsers on"
            if level == "user" else "")
    raise UntrustedProgramError(f"UNTRUSTED-BROWSER: {label} was not started: {why}.{hint}")


def _browser_launch_env() -> dict[str, str]:
    """The environment a sign-in browser starts with: yours, minus code-loading variables.

    Every LD_* variable and _UNSAFE_LAUNCH_ENV are removed, and PATH is only
    the _TRUSTED_PATH_DIRS that are root-owned, so a launcher script cannot
    be steered to a program in your home folder.
    Called by: _run_signin_browser().
    """
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("LD_") and key not in _UNSAFE_LAUNCH_ENV}
    env["PATH"] = ":".join(d for d in _TRUSTED_PATH_DIRS if _root_folder_ok(d))
    return env


def _choose_signin_browser() -> tuple[str, str, str, bool]:
    """Ask which installed browser opens the sign-in window. Firefox is recommended; Chrome is warned against.

    Called by: _signin_flow().
    """
    browsers, skipped = _signin_browser_scan()
    if not browsers and skipped:
        raise UntrustedProgramError(
            "UNTRUSTED-BROWSER: every browser found failed the ownership check:\n"
            + "\n".join(f"  {where}: {why}" for where, why in skipped))
    if not browsers:
        raise YTMusicWrapperError(
            "No supported browser was found (Firefox, Mullvad, Chromium, Brave, Vivaldi, "
            "Edge, Opera or Chrome). Install Firefox: sudo apt install firefox"
        )
    print("\nWhich installed browser should open the sign-in window?")
    print("(It opens a NEW, EMPTY profile that is deleted afterwards. "
          "Your normal browser is not touched.)")
    for number, (_name, label, _program, _chromium) in enumerate(browsers, 1):
        print(f"  [{number}] {label}")
    for where, why in skipped:
        print(f"  (not offered, UNTRUSTED-BROWSER) {where}: {why}")
    if any(browser[0] == "chrome" for browser in browsers):
        print(_CHROME_WARNING)
    choice = browsers[_pick_number(len(browsers), default=1) - 1]
    if choice[0] == "chrome":
        print("You chose Google Chrome, which is not recommended (see the note above).")
    return choice


def _is_snap_program(program: str) -> bool:
    """True if `program` runs a snap package (Ubuntu's /usr/bin/firefox is a launcher for one).

    Checks the path itself, where it really points, and for a small text
    launcher script whether it hands over to snap. Reads at most 8 KB.
    Called by: _signin_profile_base().
    """
    if program.startswith("/snap/") or os.path.realpath(program) in ("/usr/bin/snap", "/snap/bin/snap"):
        return True
    real = os.path.realpath(program)
    try:
        if os.path.getsize(real) > 8192:
            return False                    # a real program, not a launcher script
        with open(real, "rb") as fh:
            head = fh.read(8192)
    except OSError:
        return False
    return head.startswith(b"#!") and (b"snap run" in head or b"/snap/" in head)


def _signin_profile_base(program: str) -> Path:
    """Folder for the throw-away sign-in profiles of this browser program.

    A snap browser (Ubuntu's Firefox is one) may only write inside
    ~/snap/<name>/common, so its profile goes there; others use
    ~/.local/share/ytmusic-cli/signin.
    Called by: _run_signin_browser(), _clear_all_logins().
    """
    if _is_snap_program(program):
        return Path.home() / "snap" / Path(program).name / "common" / "ytmusic-cli-signin"
    return Path.home() / ".local" / "share" / "ytmusic-cli" / "signin"


def _all_signin_profile_bases() -> list[Path]:
    """Every folder that may hold throw-away sign-in profiles: the package folder,
    and the snap folder of each browser that has a snap program name.

    Used by the logout cleanup, so leftovers from a snap install are removed
    even after switching to a .deb install (or the reverse).
    Called by: _clear_all_logins().
    """
    programs = {program for _n, _l, names, _c in _SIGNIN_BROWSERS for program in names}
    bases = {_signin_profile_base("/usr/bin/tool")}
    bases.update(_signin_profile_base(f"/snap/bin/{program}") for program in programs)
    return sorted(bases)


def _profile_has_data(profile: Path) -> bool:
    """True if the browser wrote anything into its sign-in profile folder.

    An empty folder means the browser never opened it: a launcher handed the
    request to a copy that was already running (and may be stuck).
    Called by: _run_signin_browser().
    """
    try:
        return any(profile.iterdir())
    except OSError:
        return False


def _run_signin_browser(browser: tuple[str, str, str, bool]) -> bytes:
    """Open a fresh profile of `browser` at the sign-in page; return the login as cookies.txt bytes.

    Steps: 1. make a new, empty profile folder (0700); 2. start the browser
    with it as its own process, so the tool can see when you close it;
    3. wait until you close the window (20 minutes at most; Ctrl-C cancels);
    4. read the YouTube/Google cookies (_extract_signin_cookies);
    5. delete the profile folder, whatever happened.
    The browser gets a fixed list of arguments (no shell).
    Called by: _signin_flow().
    """
    name, label, program, chromium = browser
    base = _ensure_private_dir(_signin_profile_base(program))
    profile = Path(tempfile.mkdtemp(prefix="profile-", dir=base))   # new, empty, 0700
    if chromium:
        # --password-store=basic: cookies are not tied to your desktop keyring,
        # so yt-dlp can read them. The profile is deleted right after.
        command = [program, f"--user-data-dir={profile}", "--no-first-run",
                   "--no-default-browser-check", "--password-store=basic", _SIGNIN_URL]
    else:
        # --no-remote --new-instance: a separate Firefox even if one is open.
        command = [program, "--no-remote", "--new-instance", "--profile", str(profile), _SIGNIN_URL]
    _check_browser_program(program, label)          # again, right before it starts
    print(f"\nOpening {label.split(' (')[0]} ...")
    print("  1. Sign in with the account for this tool (a throwaway account is best).")
    print("  2. Wait until YouTube Music shows your account picture (top right).")
    print("  3. Close the browser window. The tool then continues by itself.")
    _trace("_run_signin_browser", f"sign-in window opened ({name})")
    proc: Optional[subprocess.Popen] = None
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, env=_browser_launch_env(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        proc.wait(timeout=_SIGNIN_TIMEOUT)
        _trace("_run_signin_browser", "the sign-in window was closed")
        if not _profile_has_data(profile):
            # The launcher returned without the browser using our profile. Report
            # that plainly instead of a misleading "cookies could not be read".
            raise YTMusicWrapperError(
                f"{label.split(' (')[0]} exited without opening the sign-in profile. A copy "
                "of it was probably already running and did not take the new window (for "
                f"example, one that is not responding). Close every {name} window, check "
                f"with: pgrep -a {name}   then try again.")
        return _extract_signin_cookies(name, profile, chromium)
    except subprocess.TimeoutExpired:
        raise YTMusicWrapperError("The sign-in window was open for 20 minutes; cancelled.") from None
    except OSError as exc:
        raise YTMusicWrapperError(f"The browser could not be started: {exc.strerror or exc}") from None
    finally:
        if proc is not None and proc.poll() is None:        # cancelled: close the browser
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        shutil.rmtree(profile, ignore_errors=True)


def _extract_signin_cookies(name: str, profile: Path, chromium: bool) -> bytes:
    """Read the YouTube/Google cookies of the sign-in profile; return them as cookies.txt bytes.

    Uses yt-dlp's own cookie reader. Only cookies for _COOKIE_DOMAINS are
    kept, in the Netscape cookies.txt format, then checked like any cookie
    file. Raises YTMusicWrapperError when no YouTube login is in it (the
    window was closed before signing in). Never prints a cookie value.
    Called by: _run_signin_browser().
    """
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
    except ImportError:
        raise YTMusicWrapperError("yt-dlp is needed to read the sign-in: pip install yt-dlp") from None
    try:
        jar = extract_cookies_from_browser(
            name, str(profile), **({"keyring": "BASICTEXT"} if chromium else {}))
    except Exception as exc:
        raise YTMusicWrapperError(
            f"The sign-in cookies could not be read: {_clamp_text(str(exc), 200)}") from None
    lines = ["# Netscape HTTP Cookie File"]
    signed_in = False
    for cookie in jar:
        domain = str(cookie.domain or "")
        bare = domain.lstrip(".").lower()
        if not any(bare == d or bare.endswith("." + d) for d in _COOKIE_DOMAINS):
            continue                       # not YouTube or Google: not kept
        fields = [domain, "TRUE" if domain.startswith(".") else "FALSE",
                  str(cookie.path or "/"), "TRUE" if cookie.secure else "FALSE",
                  str(int(cookie.expires or 0)), str(cookie.name), str(cookie.value or "")]
        if any(ch in field for field in fields for ch in "\t\r\n"):
            continue                       # would break the file's format
        lines.append("\t".join(fields))
        if cookie.name in _SIGNIN_COOKIES and bare.endswith("youtube.com"):
            signed_in = True
    if not signed_in:
        raise YTMusicWrapperError(
            "No YouTube login was found in the sign-in window. Sign in, wait until "
            "YouTube Music shows your account picture, then close the window."
        )
    data = ("\n".join(lines) + "\n").encode("utf-8")
    if len(data) > _COOKIE_MAX_BYTES:
        raise YTMusicWrapperError("The sign-in has more cookies than a login can have (1 MB).")
    _check_cookie_text(data, "The sign-in")
    return data


def _ask_password(prompt: str) -> str:
    """Read one password without showing it. Needs a terminal.

    Called by: _ask_new_password(), _unlock_keyring_login().
    """
    if not sys.stdin.isatty():
        raise YTMusicWrapperError(
            "A saved login needs its password, and this is not a terminal. Run the "
            "command in a terminal, or add --cookies none."
        )
    try:
        password = getpass.getpass(prompt)
    except EOFError:
        raise YTMusicWrapperError("No password given; nothing was changed.") from None
    if len(password) > _PASSWORD_MAX:
        raise YTMusicWrapperError("That password is too long.")
    return password


def _ask_new_password() -> str:
    """Ask for a new password twice: at least _PASSWORD_MIN characters, both the same.

    Called by: _save_keyring_login().
    """
    for _ in range(_PASSWORD_TRIES):
        first = _ask_password(f"New password (at least {_PASSWORD_MIN} characters): ")
        if len(first) < _PASSWORD_MIN:
            print(f"Too short: use at least {_PASSWORD_MIN} characters.")
            continue
        if _ask_password("Type it again: ") != first:
            print("The two passwords are different.")
            continue
        return first
    raise YTMusicWrapperError("No usable password was given; nothing was saved.")


def _tool_gnupg_home(home: Optional[Path] = None) -> Path:
    """The tool's own gpg folder (0700), with the gpg-agent.conf from _GPG_AGENT_CONF.

    ~/.local/share/ytmusic-cli/gnupg (or under $XDG_DATA_HOME). Using our own
    folder means your ~/.gnupg (keys, settings, cached passwords) is never
    read or changed, and our gpg-agent holds only this tool's passwords.
    If the settings file had to be (re)written, a running agent of ours is
    stopped so the next one starts with the 15-minute limit.
    `home` is for the self-test, which uses a temporary folder.
    Called by: _gpg(), _gpg_cached_decrypt(), _saved_login_salt(),
    _agent_hold_password(), _forget_kept_passwords(), _keep_self_test().
    """
    if home is not None:
        return home
    xdg = os.environ.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg.startswith("/") else Path.home() / ".local" / "share"
    _ensure_private_dir(base / _STATE_DIR_NAME)
    home = _ensure_private_dir(base / _STATE_DIR_NAME / _GPG_HOME_NAME)
    conf = home / "gpg-agent.conf"
    try:
        current = conf.read_bytes() if conf.is_file() and not conf.is_symlink() else None
    except OSError:
        current = None
    if current != _GPG_AGENT_CONF:
        _atomic_write_private(conf, _GPG_AGENT_CONF)
        _stop_tool_agent(home)       # an agent still running with old settings must not keep them
    return home


def _gpg_base(home: Path) -> list[str]:
    """The fixed start of every gpg command line this tool runs.

    --homedir      our own gpg folder (see _tool_gnupg_home)
    --no-options   no gpg.conf can change what happens
    --batch/--no-tty  never stop to ask on the terminal
    Called by: _gpg(), _gpg_cached_decrypt(), _saved_login_salt().
    """
    return [_resolve_tool("gpg", ("/usr/bin/gpg",)), "--homedir", str(home),
            "--batch", "--quiet", "--no-tty", "--no-options"]


def _gpg(arguments: list[str], data: bytes, password: str,
         home: Optional[Path] = None) -> subprocess.CompletedProcess:
    """Run gpg on `data` with `password`. The password goes through a private pipe, never the command line.

    --pinentry-mode loopback  gpg takes the password from us, not its own window
    --no-symkey-cache         gpg-agent does NOT remember it here; only
                              _agent_hold_password() hands it over, and only
                              with `cookies keep on`, after it proved correct
    Called by: _save_keyring_login(), _unlock_keyring_login(), _keep_self_test().
    """
    base = _gpg_base(_tool_gnupg_home(home))
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, password.encode("utf-8") + b"\n")   # small: fits the pipe
    finally:
        os.close(write_end)
    try:
        return subprocess.run(
            [*base, "--pinentry-mode", "loopback",
             "--no-symkey-cache", "--passphrase-fd", str(read_end), *arguments],
            input=data, capture_output=True, pass_fds=(read_end,), timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise YTMusicWrapperError(f"gpg could not run: {_clamp_text(str(exc), 200)}") from None
    finally:
        os.close(read_end)


def _saved_login_salt(sealed: bytes, home: Optional[Path] = None) -> Optional[str]:
    """The 16-hex-digit salt of a saved login's password check, or None.

    gpg-agent files a held password under "S" + this salt, so it is what
    _agent_hold_password() and the later decrypt both use. Read with
    `gpg --list-packets`, which needs no password (--no-symkey-cache makes
    sure it does not decrypt anything). None, if the text has no single
    salted password packet: then the password is simply asked every time.
    Called by: _unlock_keyring_login(), _keep_self_test().
    """
    try:
        listed = subprocess.run(
            [*_gpg_base(_tool_gnupg_home(home)), "--pinentry-mode", "error",
             "--no-symkey-cache", "--list-packets"],
            input=sealed, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _trace("_saved_login_salt", f"gpg --list-packets failed: {exc!r}")
        return None
    salts = {m.group(1).decode("ascii").upper() for m in _GPG_SALT_RE.finditer(listed.stdout)}
    return salts.pop() if len(salts) == 1 else None


def _gpg_cached_decrypt(sealed: bytes, home: Optional[Path] = None) -> Optional[bytes]:
    """Decrypt `sealed` with a password gpg-agent still holds; None if it holds none.

    No password is given: gpg's question for one gets an empty answer (an
    empty pipe), so without a held password this fails at once instead of
    waiting. Called by: _unlock_keyring_login(), _keep_self_test().
    """
    base = _gpg_base(_tool_gnupg_home(home))
    read_end, write_end = os.pipe()
    os.close(write_end)                      # nothing to read: "no password from us"
    try:
        done = subprocess.run(
            [*base, "--pinentry-mode", "loopback", "--command-fd", str(read_end),
             "--decrypt", "--output", "-"],
            input=sealed, capture_output=True, pass_fds=(read_end,), timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _trace("_gpg_cached_decrypt", f"gpg failed to run: {exc!r}")
        return None
    finally:
        os.close(read_end)
    return done.stdout if done.returncode == 0 and done.stdout else None


def _agent_command(home: Path, command: str) -> bool:
    """Send one command to our gpg-agent (started if needed); True if it answered OK.

    The command goes through gpg-connect-agent's input pipe, never its
    command line, because a command line can be read by every program on
    this computer (ps). Called by: _agent_hold_password().
    """
    tool = _resolve_tool("gpg-connect-agent", ("/usr/bin/gpg-connect-agent",))
    try:
        done = subprocess.run([tool, "--homedir", str(home), "--no-ext-connect"],
                              input=(command + "\n/bye\n").encode("ascii"),
                              capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        _trace("_agent_command", f"gpg-connect-agent failed to run: {exc!r}")
        return False
    lines = [ln.strip() for ln in done.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
    return done.returncode == 0 and lines == ["OK"]


def _agent_hold_password(salt: str, password: str, home: Optional[Path] = None) -> bool:
    """Hand a password that has just opened a saved login to our gpg-agent for _KEEP_SECONDS.

    gpg-agent drops it after 15 minutes (max-cache-ttl), when it is stopped
    (`cookies keep off`, `cookies logout`), or when you log out. A failure is
    reported, never hidden: the password is then asked again next time.
    Called by: _unlock_keyring_login(), _keep_self_test().
    """
    if not re.fullmatch(r"[0-9A-F]{16}", salt):
        return False
    held = _agent_command(_tool_gnupg_home(home),
                          f"PRESET_PASSPHRASE S{salt} -1 {password.encode('utf-8').hex().upper()}")
    if not held and home is None:
        print("Note: gpg-agent did not take the password, so it will be asked again next "
              f"time. Check with: {PROG} cookies keep test", file=sys.stderr)
    return held


def _stop_tool_agent(home: Path) -> bool:
    """Stop our own gpg-agent (only the one for `home`); every password it held is gone.

    It starts again by itself when next needed. Never touches your own gpg-agent.
    Called by: _tool_gnupg_home(), _forget_kept_passwords(), _keep_self_test().
    """
    try:
        tool = _resolve_tool("gpgconf", ("/usr/bin/gpgconf",))
        done = subprocess.run([tool, "--homedir", str(home), "--kill", "gpg-agent"],
                              capture_output=True, timeout=30, check=False)
    except (YTMusicWrapperError, OSError, subprocess.TimeoutExpired) as exc:
        _trace("_stop_tool_agent", f"could not stop gpg-agent: {exc!r}")
        return False
    return done.returncode == 0


def _forget_kept_passwords() -> None:
    """Make our gpg-agent forget every saved-login password it holds, and delete 12.2.1 left-overs.

    If stopping the agent fails, say so with the command that does it by
    hand (the password would otherwise stay up to 15 minutes).
    Called by: _delete_keyring_login(), _clear_all_logins(), _cookies_keep().
    """
    _remove_old_kept_files()
    try:
        home = _tool_gnupg_home()
    except YTMusicWrapperError as exc:
        print(f"Note: could not reach this tool's gpg folder ({exc}).", file=sys.stderr)
        return
    if not _stop_tool_agent(home):
        print("Note: could not stop this tool's gpg-agent; a held password expires within "
              f"15 minutes, or run: gpgconf --homedir '{home}' --kill gpg-agent", file=sys.stderr)


def _remove_old_kept_files() -> None:
    """Delete opened logins that 12.2.1 kept as keep-<name>.txt (13.0.0 never writes them).

    Called by: _unlock_keyring_login(), _forget_kept_passwords().
    """
    with contextlib.suppress(OSError, YTMusicWrapperError):
        for entry in _unlocked_dir().iterdir():
            if (entry.name.startswith(_OLD_KEEP_PREFIX) and entry.is_file()
                    and not entry.is_symlink()):
                entry.unlink()
                _trace("_remove_old_kept_files", "deleted a 12.2.1 kept login")


def _secret_tool(arguments: list[str], data: bytes = b"") -> subprocess.CompletedProcess:
    """Run secret-tool (the desktop keyring's command-line tool) with a fixed argument list.

    Called by: _save_keyring_login(), _unlock_keyring_login(), _delete_keyring_login().
    """
    try:
        tool = _resolve_tool("secret-tool", ("/usr/bin/secret-tool",))
    except YTMusicWrapperError:
        raise YTMusicWrapperError(
            "Saved logins need the keyring tool secret-tool. Install it with: "
            "sudo apt install libsecret-tools"
        ) from None
    try:
        return subprocess.run([tool, *arguments], input=data, capture_output=True,
                              timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise YTMusicWrapperError(f"secret-tool could not run: {_clamp_text(str(exc), 200)}") from None


def _keyring_names(cfg: dict[str, Any]) -> list[str]:
    """The names of the logins saved in the keyring (kept in cookies.json; never a password).

    Called by: _store_cookie_default(), _save_keyring_login(), _unlock_keyring_login(),
    _delete_keyring_login(), _clear_all_logins(), _cookies_status(), _cookies_choose(),
    _cookies_logout().
    """
    raw = cfg.get("keyring_logins")
    names = raw if isinstance(raw, list) else []
    return sorted({n for n in names if isinstance(n, str) and _PROFILE_NAME_RE.match(n)})


def _save_keyring_login(data: bytes) -> str:
    """Save a login in the keyring, encrypted with a new password. Returns its name.

    Steps: 1. a name; 2. a new password, typed twice; 3. gpg encrypts the
    login with it (AES-256, with a slow password check so guessing is
    expensive); 4. secret-tool stores the ENCRYPTED text in the keyring;
    5. the name (never the password) is added to cookies.json.
    Called by: _signin_flow().
    """
    names = _keyring_names(_load_cookie_config())
    for _ in range(_MAX_PROMPT_INVALID):
        name = _cookie_question("Name for this saved login [youtube]: ") or "youtube"
        if not _PROFILE_NAME_RE.match(name) or name.lower() in _BROWSERS + ("none",):
            print("Use 1-40 letters, digits, _ or - (not a browser name or 'none').")
            continue
        if name in names and _cookie_question(
                f"A saved login '{name}' exists. Replace it? [y/N] ").lower() not in ("y", "yes"):
            continue
        break
    else:
        raise YTMusicWrapperError("Too many invalid names; nothing was saved.")
    print("Choose a password for this saved login. It is asked every time the login is used\n"
          "(or once every 15 minutes with `cookies keep on`) and is never saved to disk.\n"
          "Use a new one, not your Google or computer password.")
    password = _ask_new_password()
    sealed = _gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                   "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                  data, password)
    if sealed.returncode != 0 or not sealed.stdout.startswith(b"-----BEGIN PGP MESSAGE-----"):
        raise YTMusicWrapperError("gpg could not encrypt the login; nothing was saved.")
    stored = _secret_tool(["store", "--label", f"ytmusic-cli login {name}",
                           "application", _KEYRING_APP, "login", name], sealed.stdout)
    if stored.returncode != 0:
        raise YTMusicWrapperError(
            "The keyring did not take the login (is it unlocked?); nothing was saved.")
    cfg = _load_cookie_config()
    cfg["keyring_logins"] = sorted(set(_keyring_names(cfg)) | {name})
    _save_cookie_config(cfg)
    _trace("_save_keyring_login", "a login was saved, encrypted, in the keyring")
    return name


def _keep_saved_login_enabled() -> bool:
    """True if `cookies keep on` is set. Off by default: the password is asked every time.

    Only the exact JSON value true counts, so a damaged setting stays off.
    Called by: _unlock_keyring_login(), _cookies_keep(), _cookies_status().
    """
    return _load_cookie_config().get("keep_saved_login") is True


def _unlock_keyring_login(name: str) -> Path:
    """Open a saved login; return the path of the opened copy (in memory, deleted when the command ends).

    Normally the password is asked every time. With `cookies keep on` (off
    by default), a correct password is handed to this tool's own gpg-agent,
    which holds it in memory for up to 15 minutes; until then the login is
    opened without asking. No opened login is kept between commands. Three
    wrong passwords stop. The keyring only ever holds the encrypted text.
    Called by: _prepare_login().
    """
    if name not in _keyring_names(_load_cookie_config()):
        raise YTMusicWrapperError(f"No saved login named '{name}'. See `{PROG} cookies status`.")
    _remove_old_kept_files()
    found = _secret_tool(["lookup", "application", _KEYRING_APP, "login", name])
    if found.returncode != 0 or not found.stdout.strip():
        raise YTMusicWrapperError(
            f"The keyring has no saved login '{name}' (or it is locked). Sign in again "
            f"with: {PROG} cookies login")
    salt = None
    if _keep_saved_login_enabled():
        salt = _saved_login_salt(found.stdout)
        if salt is None:
            print(f"Note: gpg-agent cannot hold the password of '{name}' (unexpected format); "
                  "it is asked every time.", file=sys.stderr)
        else:
            held = _gpg_cached_decrypt(found.stdout)
            if held is not None:
                _check_cookie_text(held, f"The saved login '{name}'")
                _trace("_unlock_keyring_login", "gpg-agent still held the password (none asked)")
                return _write_unlocked(held)
    for _ in range(_PASSWORD_TRIES):
        password = _ask_password(f"Password for the saved login '{name}': ")
        opened = _gpg(["--decrypt", "--output", "-"], found.stdout, password)
        if opened.returncode == 0:
            _check_cookie_text(opened.stdout, f"The saved login '{name}'")
            if salt is not None and _agent_hold_password(salt, password):
                _trace("_unlock_keyring_login", "password handed to gpg-agent for 15 minutes")
            _trace("_unlock_keyring_login", "a saved login was opened for this command")
            return _write_unlocked(opened.stdout)
        print("Wrong password (or the saved login is damaged).", file=sys.stderr)
    raise YTMusicWrapperError("Three wrong passwords; the saved login stays locked.")


def _delete_keyring_login(name: str) -> None:
    """Remove a saved login from the keyring and cookies.json; defaults that used it are turned off.

    Called by: _cookies_logout(), _clear_all_logins().
    """
    _secret_tool(["clear", "application", _KEYRING_APP, "login", name])
    _forget_kept_passwords()
    cfg = _load_cookie_config()
    cfg["keyring_logins"] = [n for n in _keyring_names(cfg) if n != name]
    cfg["defaults"] = {context: value for context, value in _cookie_defaults(cfg).items()
                       if value != _KEYRING_PREFIX + name}
    _save_cookie_config(cfg)


def _clear_all_logins() -> list[str]:
    """Delete every login this tool keeps; return a list of what was deleted.

    That is: logins saved in the keyring, saved cookie profiles (`cookies
    import`), opened logins in memory, left-over sign-in profiles, and the
    defaults that pointed at them. Defaults naming a browser (e.g.
    "firefox") stay: your normal browsers' own logins are never touched.
    Called by: _signin_flow(), _cookies_logout().
    """
    removed: list[str] = []
    for name in _keyring_names(_load_cookie_config()):
        _delete_keyring_login(name)
        removed.append(f"saved login '{name}'")
    folder = _cookie_folder(create=False)
    for name in _list_profiles(folder):
        with contextlib.suppress(OSError):
            (folder / f"{name}.txt").unlink()
            removed.append(f"cookie profile '{name}'")
    with contextlib.suppress(YTMusicWrapperError, OSError):
        opened = [entry for entry in _unlocked_dir().iterdir()
                  if entry.is_file() and not entry.is_symlink()]
        for entry in opened:
            entry.unlink()
        if opened:
            removed.append(f"{len(opened)} opened login(s)")
    for base in _all_signin_profile_bases():     # every install's folder, installed or not
        if base.is_dir() and not base.is_symlink():
            for entry in base.glob("profile-*"):
                shutil.rmtree(entry, ignore_errors=True)
    _forget_kept_passwords()
    cfg = _load_cookie_config()
    cfg["defaults"] = {context: value for context, value in _cookie_defaults(cfg).items()
                       if isinstance(value, str) and value.lower() in _BROWSERS}
    _save_cookie_config(cfg)
    _trace("_clear_all_logins", f"{len(removed)} kind(s) of saved login deleted")
    return removed


def _print_login_commands(name: str) -> None:
    """Show the commands that change or remove a saved login.

    Called by: _signin_flow().
    """
    print(f"\nSaved as '{name}' and set as the login for downloads and playback.")
    print("Commands for your logins:")
    for command, what in (
        ("cookies status", "which login is used where"),
        ("cookies use none --for both", "stop using a login (it stays saved)"),
        (f"cookies use {_KEYRING_PREFIX}{name} --for both", "use it again (download, mpv or both)"),
        ("cookies login", "sign in again (a fresh login or another account)"),
        (f"cookies logout {name}", "delete this saved login"),
        ("cookies logout --all", "delete every login this tool keeps"),
    ):
        print(f"  {PROG} {command:<44} {what}")


def _signin_flow(for_command: bool) -> Optional[str]:
    """Sign in with a browser, then [1] use once, [2] save, or [3] clear everything and sign in again.

    for_command=True: a command is waiting for this login (the question at
    its start); the opened login's path is returned for it.
    for_command=False (`cookies login`): "use once" keeps the login for your
    next download or play command (30 minutes at most); returns None.
    After [3] only [1] and [2] are offered.
    Called by: _offer_signin(), _cookies_login().
    """
    browser = _choose_signin_browser()
    data = _run_signin_browser(browser)
    once = ("for this command only; nothing is kept" if for_command else
            "for your next download or play command, within 30 minutes; nothing is kept")
    options = [f"Use it once ({once})",
               "Save it until you change it (encrypted in your keyring; asks its password each time)",
               "Clear ALL logins this tool keeps, then sign in again"]
    cleared = False
    while True:
        shown = options[:2] if cleared else options
        print("\nSigned in. What should the tool do with this login?")
        for number, text in enumerate(shown, 1):
            print(f"  [{number}] {text}")
        choice = _pick_number(len(shown))
        if choice != 3:
            break
        if _cookie_question("Delete every saved login, cookie profile and opened login of "
                            "this tool? [y/N] ").lower() not in ("y", "yes"):
            print("Nothing was deleted.")
            continue
        removed = _clear_all_logins()
        print("Deleted: " + (", ".join(removed) if removed else "nothing was saved") + ".")
        print("Your normal browsers' own logins were not touched. Now sign in again.")
        cleared = True
        data = _run_signin_browser(browser)
    if choice == 1:
        if for_command:
            return str(_write_unlocked(data))
        _atomic_write_private(_unlocked_dir() / _ONCE_NAME, data)
        print("It will be used by your next download or play command (within 30 "
              "minutes), then deleted.")
        return None
    name = _save_keyring_login(data)
    _store_cookie_default(_KEYRING_PREFIX + name, _COOKIE_CONTEXTS)
    _print_login_commands(name)
    return str(_write_unlocked(data)) if for_command else None


def _offer_signin(context: str) -> Optional[str]:
    """At the start of a command with no login: ask whether to sign in now.

    [1] sign in now, [2] not now, [3] never ask again ("ask_signin": false
    in cookies.json; `cookies login` still works any time).
    Returns the login for this command, or None.
    Called by: _prepare_login().
    """
    job = "downloads" if context == "download" else "playback"
    print(f"No login is set for {job}. Some tracks (age-restricted, members-only ...)\n"
          "need a signed-in YouTube account. Use an account made just for this tool\n"
          "(a throwaway), never your main account.")
    print("  [1] Sign in now")
    print("  [2] Not now")
    print(f"  [3] No, and do not ask again (sign in later with: {PROG} cookies login)")
    choice = _pick_number(3, default=2)
    if choice == 1:
        return _signin_flow(for_command=True)
    if choice == 3:
        cfg = _load_cookie_config()
        cfg["ask_signin"] = False
        _save_cookie_config(cfg)
        print(f"OK. Sign in any time with: {PROG} cookies login")
    return None


def _prepare_login(args: argparse.Namespace, use_json: bool) -> None:
    """Choose the login for this command, open a saved one, and maybe offer to sign in.

    Only `download` (not --status/--stop), `play` and `queue play|sync` use a
    login. Order: --cookies (or MPV_YTDL_COOKIES you set yourself), then a
    "use once" sign-in, then your saved default. With none of them, in a
    terminal, you are asked whether to sign in (_offer_signin). A saved
    login ("keyring:NAME") is opened with its password; the command gets
    the opened copy's path, deleted when the command ends.
    Called by: main().
    """
    if args.command == "download" and not (getattr(args, "status", False)
                                           or getattr(args, "stop", False)):
        context, explicit = "download", getattr(args, "cookie_source", None)
    elif args.command == "play" or (args.command == "queue"
                                    and getattr(args, "queue_cmd", None) in ("play", "sync")):
        context = "mpv"
        explicit = getattr(args, "mpv_cookies", None) or os.environ.get("MPV_YTDL_COOKIES") or None
    else:
        return
    text = explicit or _take_once_login() or _cookie_default(context)
    if (text is None and sys.stdin.isatty() and sys.stdout.isatty() and not use_json
            and not getattr(args, "yes", False)
            and _load_cookie_config().get("ask_signin", True) is not False):
        text = _offer_signin(context)
    if text and text.lower().startswith(_KEYRING_PREFIX):
        _kind, name = _parse_cookie_source(text)        # checks the name
        text = str(_unlock_keyring_login(name))
    _trace("_prepare_login", f"{context} login: {_login_kind(text)}")
    if context == "download":
        args.cookie_source = text
    elif text:
        os.environ["MPV_YTDL_COOKIES"] = text


# ============================================================================
# 14b. COOKIES COMMAND (added in 12.1.9)
# ============================================================================
# `cookies` manages saved login files. Nothing here starts a download or mpv.

def _cookie_question(prompt: str) -> str:
    """Ask one question for a `cookies` action. Ctrl-D cancels with a clean message.

    Called by: _cookies_choose(), _cookies_remove(), _cookies_logout(),
    _pick_number(), _save_keyring_login(), _signin_flow().
    """
    try:
        return input(prompt).strip()
    except EOFError:
        print(file=sys.stderr)
        raise YTMusicWrapperError("No answer given; nothing was changed.") from None


def _cmd_cookies(args: argparse.Namespace, use_json: bool) -> int:
    """Run `cookies` and its action (status when none is given). Called by: main()."""
    actions = {
        "status": _cookies_status,
        "import": _cookies_import,
        "use": _cookies_use,
        "choose": _cookies_choose,
        "folder": _cookies_folder,
        "remove": _cookies_remove,
        "login": _cookies_login,
        "logout": _cookies_logout,
        "user-browsers": _cookies_user_browsers,
        "keep": _cookies_keep,
    }
    action = getattr(args, "cookies_cmd", None) or "status"
    return actions[action](args)


def _cookies_status(args: argparse.Namespace) -> int:
    """Print the cookie folder, each saved profile, and the defaults. Never prints cookie values.

    Called by: _cmd_cookies().
    """
    folder = _cookie_folder(create=False)
    print(f"Cookie folder: {folder}")
    names = _list_profiles(folder)
    if not names:
        print(f"Saved profiles: none yet. Add one with: {PROG} cookies import FILE")
    else:
        print("Saved profiles:")
        for name in names:
            try:
                _path, total, ours = _checked_cookie_file(
                    str(folder / f"{name}.txt"), f"Profile '{name}'")
                print(f"  {name:<20} {total} cookies, {ours} for YouTube/Google")
            except YTMusicWrapperError as exc:
                print(f"  {name:<20} NOT USABLE: {exc}")
    cfg = _load_cookie_config()
    saved = _keyring_names(cfg)
    print("Saved logins (keyring, encrypted): " + (", ".join(saved) if saved else
          f"none yet. Sign in with: {PROG} cookies login"))
    defaults = _cookie_defaults(cfg)
    for context in _COOKIE_CONTEXTS:
        value = defaults.get(context)
        text = value if isinstance(value, str) else None
        print(f"Default for {context:<9}: {_describe_cookie_text(text)}")
    print("Sign-in browsers owned by you (not root): " + ("allowed, with a warning (cookies user-browsers)"
          if _user_browsers_allowed() else "not allowed (root-owned browsers only)"))
    print("Saved login password: " + ("held by this tool's gpg-agent for 15 minutes (cookies keep)"
          if _keep_saved_login_enabled() else f"asked every time (set {PROG} cookies keep on to change)"))
    if cfg.get("ask_signin", True) is False:
        print(f"The sign-in question at the start of a command is off ({PROG} cookies login still works).")
    print("Browsers you can use: " + ", ".join(_BROWSERS))
    print("Nothing is read from a browser or a file until a command needs it.")
    print("Downloads and mpv get private copies of a cookie file, deleted when they finish.")
    return 0


def _cookies_import(args: argparse.Namespace) -> int:
    """Copy a checked cookies.txt file into the cookie folder as NAME.txt (0600).

    Your original file is left alone. Called by: _cmd_cookies().
    """
    folder = _cookie_folder(create=True)
    source, total, ours = _checked_cookie_file(args.path, "Cookie file")
    name = args.name or Path(source).stem
    if not _PROFILE_NAME_RE.match(name):
        raise YTMusicWrapperError(
            "Profile names use 1-40 letters, digits, _ or -. Pick one with --name."
        )
    if name.lower() in _BROWSERS:
        raise YTMusicWrapperError(f"'{name}' is a browser name. Pick another with --name.")
    data = _read_small_file(Path(source), _COOKIE_MAX_BYTES, require_owner=True)
    if data is None:
        raise YTMusicWrapperError("The cookie file could not be read again for the import.")
    dest = folder / f"{name}.txt"
    if os.path.lexists(dest) and not args.force:
        raise YTMusicWrapperError(
            f"A profile named '{name}' already exists. Add --force to replace it."
        )
    _atomic_write_private(dest, data)
    print(f"Saved profile '{name}' in {folder}: {total} cookies, "
          f"{ours} for YouTube/Google.")
    print("Your original file was not deleted. Delete it yourself once you no longer need it.")
    if args.use_for:
        print(_store_cookie_default(name, _contexts_for(args.use_for)))
    return 0


def _cookies_use(args: argparse.Namespace) -> int:
    """Set (or with `none`, clear) the default login for download, mpv or both.

    Called by: _cmd_cookies().
    """
    print(_store_cookie_default(args.source, _contexts_for(args.use_for)))
    return 0


def _cookies_choose(args: argparse.Namespace) -> int:
    """Pick a login from a numbered menu and save it as a default. Needs a terminal.

    Called by: _cmd_cookies().
    """
    if not sys.stdin.isatty():
        raise YTMusicWrapperError(
            f"`cookies choose` needs a terminal. Use `{PROG} cookies use SOURCE` instead."
        )
    options: list[tuple[str, Optional[str]]] = [("none (no login)", "none")]
    for name in _keyring_names(_load_cookie_config()):
        options.append((f"saved login '{name}' (keyring)", _KEYRING_PREFIX + name))
    for name in _list_profiles(_cookie_folder(create=False)):
        options.append((f"saved profile '{name}'", name))
    for browser in _BROWSERS:
        options.append((f"browser: {browser}", browser))
    options.append(("a cookies.txt file (you type its path)", None))
    print("Choose a login:")
    for number, (label, _text) in enumerate(options, 1):
        print(f"  {number:>2}) {label}")
    raw = _cookie_question(f"Number [1-{len(options)}]: ")
    if not raw.isdigit() or not 1 <= int(raw) <= len(options):
        raise YTMusicWrapperError("That is not a number from the list.")
    _label, text = options[int(raw) - 1]
    if text is None:
        text = _cookie_question("Path to a cookies.txt file: ")
    choice = args.use_for
    if choice is None:
        answer = _cookie_question("Use it for: [1] download  [2] mpv (playback)  [3] both [3]: ") or "3"
        choice = {"1": "download", "2": "mpv", "3": "both"}.get(answer)
        if choice is None:
            raise YTMusicWrapperError("Answer 1, 2 or 3.")
    print(_store_cookie_default(text, _contexts_for(choice)))
    return 0


def _cookies_folder(args: argparse.Namespace) -> int:
    """Show, set, or reset (`default`) the folder where saved profiles live.

    Profiles in the old folder are not moved. Called by: _cmd_cookies().
    """
    cfg = _load_cookie_config()
    if args.path is None:
        folder = _cookie_folder(create=False)
        kind = "set by you" if cfg.get("folder") else "default"
        print(f"Cookie folder ({kind}): {folder}")
        if not folder.is_dir():
            print("  (not created yet; `cookies import` creates it)")
        return 0
    if args.path.strip().lower() == "default":
        cfg.pop("folder", None)
        _save_cookie_config(cfg)
        print(f"Cookie folder reset to the default: {_cookie_folder(create=False)}")
        return 0
    folder = _checked_cookie_folder(args.path, create=True)
    cfg["folder"] = str(folder)
    _save_cookie_config(cfg)
    print(f"Cookie folder set to {folder}.")
    print("Profiles in the previous folder were not moved. Copy any you want here.")
    return 0


def _cookies_remove(args: argparse.Namespace) -> int:
    """Delete one saved profile (asks first unless --yes). Clears defaults that used it.

    Called by: _cmd_cookies().
    """
    name = args.name
    if not _PROFILE_NAME_RE.match(name):
        raise YTMusicWrapperError("Profile names use 1-40 letters, digits, _ or -.")
    folder = _cookie_folder(create=False)
    path = folder / f"{name}.txt"
    if not os.path.lexists(path):
        raise YTMusicWrapperError(f"No saved profile named '{name}' in {folder}.")
    if not args.yes:
        if not sys.stdin.isatty():
            raise YTMusicWrapperError("Add --yes to delete without a question.")
        answer = _cookie_question(f"Delete the saved cookie profile '{name}'? [y/N] ").lower()
        if answer not in ("y", "yes"):
            print("Kept.")
            return 0
    path.unlink()
    cfg = _load_cookie_config()
    defaults = _cookie_defaults(cfg)
    cleared = [context for context, value in defaults.items() if value == name]
    for context in cleared:
        defaults.pop(context)
    cfg["defaults"] = defaults
    _save_cookie_config(cfg)
    message = f"Deleted '{name}'."
    if cleared:
        message += f" It was the default for {', '.join(cleared)}; those are now off."
    print(message)
    return 0


def _cookies_login(args: argparse.Namespace) -> int:
    """`cookies login`: sign in with a browser; use the login once, save it, or clear all first.

    Needs a terminal. It also turns the sign-in question back on.
    Called by: _cmd_cookies().
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise YTMusicWrapperError("`cookies login` needs a terminal.")
    _signin_flow(for_command=False)
    cfg = _load_cookie_config()
    if cfg.pop("ask_signin", None) is not None:
        _save_cookie_config(cfg)
    return 0


def _cookies_keep(args: argparse.Namespace) -> int:
    """`cookies keep [on|off|test]`: let gpg-agent hold a saved login's password for 15 minutes.

    Off by default. With no argument, shows the setting. `off` also makes
    gpg-agent forget every held password at once. `test` runs
    _keep_self_test() and returns 1 if any step failed.
    Called by: _cmd_cookies().
    """
    state = getattr(args, "state", None)
    if state == "test":
        return _keep_self_test()
    if state is None:
        print("gpg-agent holds a saved login's password for 15 minutes: "
              + ("on" if _keep_saved_login_enabled() else "off (the password is asked every time)"))
        return 0
    cfg = _load_cookie_config()
    cfg["keep_saved_login"] = state == "on"
    _save_cookie_config(cfg)
    if state == "off":
        _forget_kept_passwords()
        print("Off: a saved login's password is asked every time; gpg-agent forgot any it held.")
    else:
        home = _tool_gnupg_home()
        print("On: after a saved login's password is typed, this tool's own gpg-agent holds it\n"
              f"in memory for up to 15 minutes (settings: {home}/gpg-agent.conf).\n"
              "Opened logins are still deleted when each command ends. Any program running as\n"
              "you could ask that gpg-agent for the password during those 15 minutes.\n"
              f"Check it works here with: {PROG} cookies keep test")
    return 0


def _keep_self_test() -> int:
    """`cookies keep test`: check, step by step, that gpg-agent holding passwords works here.

    Uses a throw-away gpg folder in the in-memory runtime folder with a
    3-second limit, a made-up text and a random password, so your saved
    logins, keyring and real gpg-agent are not touched. Steps:
      1. encrypt a test text the way a saved login is encrypted
      2. read its salt (needed to file the password)
      3. before handing the password over, a decrypt must FAIL
      4. hand the password to gpg-agent
      5. now a decrypt without any password must SUCCEED
      6. after the time limit, a decrypt must FAIL again
      7. a wrong password handed over must NOT decrypt
      8. this tool's real gpg-agent.conf has the 15-minute limit
    Prints PASS/FAIL per step; returns 0 if all passed, else 1.
    Called by: _cookies_keep().
    """
    results: list[tuple[str, bool, str]] = []
    def check(label: str, ok: bool, detail: str = "") -> bool:
        """Record and print one step's PASS/FAIL; return `ok`."""
        results.append((label, ok, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ""))
        return ok
    print("Checking that gpg-agent can hold a saved login's password (about 6 seconds) ...")
    test_ttl = 3
    test_home = _ensure_private_dir(_unlocked_dir() / f"keeptest-{secrets.token_hex(6)}")
    try:
        conf = _GPG_AGENT_CONF.replace(f"cache-ttl {_KEEP_SECONDS}".encode(),
                                       f"cache-ttl {test_ttl}".encode())
        _atomic_write_private(test_home / "gpg-agent.conf", conf)
        password = secrets.token_urlsafe(18)
        plain = b"ytmusic-cli keep self-test " + secrets.token_hex(8).encode()
        sealed = _gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                       "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                      plain, password, home=test_home)
        if check("1. encrypt a test text", sealed.returncode == 0 and bool(sealed.stdout)):
            salt = _saved_login_salt(sealed.stdout, home=test_home)
            if check("2. read its salt", salt is not None):
                check("3. nothing held yet: decrypt fails",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home) is None)
                check("4. hand the password to gpg-agent",
                      _agent_hold_password(salt, password, home=test_home))
                check("5. decrypt without a password works",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home) == plain)
                time.sleep(test_ttl + 1.5)
                check(f"6. after the time limit ({test_ttl}s here) decrypt fails",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home) is None)
                _agent_hold_password(salt, password + "x", home=test_home)
                check("7. a wrong password held does not decrypt",
                      _gpg_cached_decrypt(sealed.stdout, home=test_home) is None)
        try:
            real_conf = (_tool_gnupg_home() / "gpg-agent.conf").read_bytes()
        except (OSError, YTMusicWrapperError) as exc:
            real_conf, why = b"", str(exc)
        else:
            why = ""
        check("8. this tool's gpg-agent.conf has the 15-minute limit",
              real_conf == _GPG_AGENT_CONF, why)
    except YTMusicWrapperError as exc:
        check("the test could run", False, str(exc))
    finally:
        _stop_tool_agent(test_home)
        shutil.rmtree(test_home, ignore_errors=True)
    failed = [label for label, ok, _ in results if not ok]
    if failed:
        print(f"{len(failed)} step(s) FAILED. Keep `cookies keep off` until this passes.")
        return 1
    print("All steps passed: `cookies keep on` works on this computer.")
    return 0


def _cookies_user_browsers(args: argparse.Namespace) -> int:
    """`cookies user-browsers [on|off]`: allow sign-in browsers owned by you, not root (off by default).

    Off, only browsers whose program and folders root alone can change are
    offered (others are listed as UNTRUSTED-BROWSER). On, programs owned by
    you are offered too, with a warning each time. With no argument, shows it.
    Called by: _cmd_cookies().
    """
    state = getattr(args, "state", None)
    if state is None:
        print("Sign-in browsers owned by you (not root): "
              + ("allowed, with a warning" if _user_browsers_allowed() else "not allowed"))
        return 0
    cfg = _load_cookie_config()
    cfg["allow_user_browsers"] = state == "on"
    _save_cookie_config(cfg)
    if state == "on":
        print("On: browsers installed as you (for example in your home folder) are offered.\n"
              "WARNING: any program running as you could replace such a browser and see the\n"
              "Google sign-in. Root-owned browsers (apt, snap, /opt) do not have this risk.")
    else:
        print("Off: only browsers that root alone can change are offered.")
    return 0


def _cookies_logout(args: argparse.Namespace) -> int:
    """`cookies logout NAME` deletes a saved login; `--all` deletes every login this tool keeps.

    Asks first unless --yes. Your normal browsers' logins are never touched.
    Called by: _cmd_cookies().
    """
    if bool(args.all) == bool(args.name):
        raise YTMusicWrapperError("Give a saved login's name, or --all (not both).")
    if args.all:
        what = "EVERY login this tool keeps (saved logins, cookie profiles, opened logins)"
    elif args.name not in _keyring_names(_load_cookie_config()):
        raise YTMusicWrapperError(f"No saved login named '{args.name}'. See `{PROG} cookies status`.")
    else:
        what = f"the saved login '{args.name}'"
    if not args.yes:
        if not sys.stdin.isatty():
            raise YTMusicWrapperError("Add --yes to delete without a question.")
        if _cookie_question(f"Delete {what}? [y/N] ").lower() not in ("y", "yes"):
            print("Kept.")
            return 0
    if args.all:
        removed = _clear_all_logins()
        print("Deleted: " + (", ".join(removed) if removed else "nothing was saved") + ".")
    else:
        _delete_keyring_login(args.name)
        print(f"Deleted the saved login '{args.name}'. Defaults that used it are now off.")
    print("Your normal browsers' own logins were not touched.")
    return 0
