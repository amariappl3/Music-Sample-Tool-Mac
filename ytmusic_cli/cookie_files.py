"""ytmusic_cli/cookie_files.py: saved cookie files (section 5c, added in 12.1.9).

Where cookie files are kept and how they are checked, the settings file
(cookies.json) with the default login for downloads and for mpv, the
private per-run copies handed to yt-dlp and mpv, and the small number
menu used by the cookie questions (_pick_number).
"""


import contextlib
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _BROWSERS, _CONTROL_RE, _COOKIE_CONFIG_MAX_BYTES, _COOKIE_CONFIG_NAME, _COOKIE_CONTEXTS,
    _COOKIE_DEFAULT_FOLDER, _COOKIE_DOMAINS, _COOKIE_MAX_BYTES, _MAX_INPUT,
    _MAX_PROMPT_INVALID, _MPV_COOKIE_COPY, _PROFILE_NAME_RE, _STATE_DIR_NAME, PROG,
    YTMusicWrapperError,
)
from .hardening import (
    _ensure_private_dir, _private_state_dir, _read_small_file, _strip_control, _trace,
)
from .secret_files import _validate_private_file
from .ui import get_ui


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
    Called by: _saved_login() (signin).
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

    Called by: _cookies_status(), _store_cookie_default(), _ask_cookie_fallback(),
    _login_after_sign_in_error(), _login_offered().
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
        get_ui().say(f"Warning: MPV_YTDL_COOKIES ignored: {exc}", error=True)
        return None
    _trace("_mpv_cookie_entry", "this mpv got its own private cookie copy")
    return ("cookies", str(copy))
_KEYRING_PREFIX = "keyring:"        # how a saved login is named in --cookies and defaults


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


def _keyring_names(cfg: dict[str, Any]) -> list[str]:
    """The names of the logins saved in the keyring (kept in cookies.json; never a password).

    Called by: _store_cookie_default(), _save_keyring_login(), _unlock_keyring_login(),
    _delete_keyring_login(), _clear_all_logins(), _cookies_status(), _cookies_choose(),
    _cookies_logout().
    """
    raw = cfg.get("keyring_logins")
    names = raw if isinstance(raw, list) else []
    return sorted({n for n in names if isinstance(n, str) and _PROFILE_NAME_RE.match(n)})
def _cookie_question(prompt: str) -> str:
    """Ask one question for a `cookies` action. Ctrl-D cancels with a clean message.

    Called by: _cookies_choose(), _cookies_remove(), _cookies_logout(),
    _pick_number(), _save_keyring_login(), _signin_flow().
    """
    try:
        return get_ui().ask_line(prompt).strip()
    except EOFError:
        print(file=sys.stderr)
        raise YTMusicWrapperError("No answer given; nothing was changed.") from None
