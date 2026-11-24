"""ytmusic_cli/cookie_files.py: saved cookie files (section 5c, added in 12.1.9).

Where cookie files are kept and how they are checked, the settings file
(cookies.json) with the default login for downloads and for mpv, the
private per-run copies handed to yt-dlp and mpv, the ytmusicapi auth
file saved for album lookups (14.0.1), and the one-line question the
cookie actions ask (_cookie_question; numbered menus are get_ui().pick()).
"""


import contextlib
import json
import os
import secrets
from pathlib import Path
from typing import Any, Callable, Optional

from .constants import (
    _BROWSERS, _CONTROL_RE, _COOKIE_CONFIG_MAX_BYTES, _COOKIE_CONFIG_NAME, _COOKIE_CONTEXTS,
    _COOKIE_DEFAULT_FOLDER, _COOKIE_DOMAINS, _COOKIE_MAX_BYTES, _MAX_INPUT,
    _MPV_COOKIE_COPY, _PROFILE_NAME_RE, _STATE_DIR_NAME, AUDIO_FORMATS, DEFAULT_AUDIO_FORMAT,
    DEFAULT_CHANNELS, DEFAULT_SAMPLE_RATE, PROG, channels_problem, default_quality, encoding_problem,
    quality_problem, sample_rate_problem,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_private_dir, _private_state_dir, _read_small_file, _strip_control, _trace,
)
from .secret_files import _validate_private_file, sanitize_and_validate_auth_path
from .ui import get_ui


# ============================================================================
# 5c. SAVED COOKIE FILES (added in 12.1.9)
# ============================================================================
#
# A "cookie source" is one of these, written the same way on the command line
# and in cookies.json:
#   a browser name     firefox, chrome ...       yt-dlp reads that browser
#   a profile name     work                      an AES-GCM NAME.enc profile; its wrapped key is in Keychain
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
    path = Path(checked)
    data = _read_small_file(path, _COOKIE_MAX_BYTES * 2, require_owner=True)
    if data is None:
        raise YTMusicWrapperError(f"{what} is missing, larger than 1 MB, or unreadable.")
    if path.suffix == ".enc":
        from .keyring_logins import _open_cookie_profile
        data = _open_cookie_profile(data, path.stem)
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
        get_ui().say(f"Warning: {path} is unreadable, not yours, or damaged; "
              "using the defaults.", error=True)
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


def saved_download_format() -> str:
    """The audio format downloads use when none is given (14.3.1): the saved one, else m4a.

    Kept in the settings file (cookies.json, "download_format"). A value this
    version does not know (a damaged or hand-edited file) is ignored with a
    warning, never used. Called by: _cmd_download(), services.download_format_default().
    """
    try:
        value = _load_cookie_config().get("download_format")
    except YTMusicWrapperError as exc:
        get_ui().say(f"Warning: saved download format ignored: {exc}", error=True)
        return DEFAULT_AUDIO_FORMAT
    if value is None:
        return DEFAULT_AUDIO_FORMAT
    if value not in AUDIO_FORMATS:
        get_ui().say(f"Warning: the saved download format {_clamp_text(str(value), 20)!r} is not one of "
                     f"{', '.join(AUDIO_FORMATS)}; using {DEFAULT_AUDIO_FORMAT}.", error=True)
        return DEFAULT_AUDIO_FORMAT
    return str(value)


def store_download_format(value: str) -> str:
    """Save `value` as the default download format; returns what to say (14.3.1).

    Called by: _cmd_download() (--default-format), services.set_download_format_default().
    """
    value = _strip_control(str(value or "")).strip().lower()
    if value not in AUDIO_FORMATS:
        raise YTMusicWrapperError(f"Choose a format from: {', '.join(AUDIO_FORMATS)}.")
    cfg = _load_cookie_config()
    if value == DEFAULT_AUDIO_FORMAT:
        cfg.pop("download_format", None)      # the built-in default: nothing to keep
    else:
        cfg["download_format"] = value
    _save_cookie_config(cfg)
    return f"Downloads now use {value} unless you choose another format for one download."


# Settings kept per format (14.3.2 quality, 14.4.1 sample rate, 14.4.2 channels): the key in the
# settings file, what the setting is called, its check and its built-in default.
_PER_FORMAT_SETTINGS: dict[str, tuple[str, str, Callable[[str, str], Optional[str]], Callable[[str], str]]] = {
    "quality": ("download_quality", "quality", quality_problem, default_quality),
    "sample_rate": ("download_sample_rate", "sample rate", sample_rate_problem, lambda _fmt: DEFAULT_SAMPLE_RATE),
    "channels": ("download_channels", "channels", channels_problem, lambda _fmt: DEFAULT_CHANNELS),
}


def _saved_per_format(setting: str, audio_format: str) -> str:
    """The saved value of a per-format setting, else its built-in default.

    A saved value the format cannot take is ignored with a warning (never used).
    Called by: saved_download_quality(), saved_sample_rate(), saved_channels().
    """
    key, name, problem, builtin = _PER_FORMAT_SETTINGS[setting]
    try:
        saved = _load_cookie_config().get(key)
    except YTMusicWrapperError as exc:
        get_ui().say(f"Warning: saved download {name} ignored: {exc}", error=True)
        return builtin(audio_format)
    value = saved.get(audio_format) if isinstance(saved, dict) else None
    if value is None:
        return builtin(audio_format)
    if not isinstance(value, str) or problem(audio_format, value):
        get_ui().say(f"Warning: the saved {name} for {audio_format} ({_clamp_text(str(value), 20)!r}) "
                     f"cannot be used; using {builtin(audio_format)}.", error=True)
        return builtin(audio_format)
    return value


def _store_per_format(setting: str, audio_format: str, value: str) -> str:
    """Save `value` for `audio_format`; the built-in default removes the entry. Returns what to say.

    Called by: store_download_quality(), store_sample_rate(), store_channels().
    """
    key, name, problem, builtin = _PER_FORMAT_SETTINGS[setting]
    value = _strip_control(str(value or "")).strip().lower()
    found = problem(audio_format, value)
    if found:
        raise YTMusicWrapperError(found)
    cfg = _load_cookie_config()
    saved = cfg.get(key)
    saved = {k: v for k, v in saved.items() if k in AUDIO_FORMATS} if isinstance(saved, dict) else {}
    if value == builtin(audio_format):
        saved.pop(audio_format, None)         # the built-in default: nothing to keep
    else:
        saved[audio_format] = value
    if saved:
        cfg[key] = saved
    else:
        cfg.pop(key, None)
    _save_cookie_config(cfg)
    return f"{audio_format} downloads now use {name} {value} unless you choose another for one download."


def saved_download_quality(audio_format: str) -> str:
    """The quality downloads in `audio_format` use when none is given: the saved one, else the balanced default.

    Each format keeps its own ("download_quality": {"mp3": "320k", ...} in the
    settings file), because a bitrate means nothing to flac and a bit depth
    nothing to mp3. Called by: _cmd_download(), services.download_quality_default().
    """
    return _saved_per_format("quality", audio_format)


def store_download_quality(audio_format: str, value: str) -> str:
    """Save `value` as the default quality for `audio_format`; returns what to say.

    Called by: _cmd_download() (--default-quality), services.set_download_quality_default().
    """
    return _store_per_format("quality", audio_format, value)


def saved_sample_rate(audio_format: str) -> str:
    """The sample rate downloads in `audio_format` use when none is given (14.4.1): saved, else "auto".

    Called by: _cmd_download(), services.download_sample_rate_default().
    """
    return _saved_per_format("sample_rate", audio_format)


def store_sample_rate(audio_format: str, value: str) -> str:
    """Save `value` as the default sample rate for `audio_format` (14.4.1); returns what to say.

    Called by: _cmd_download() (--default-sample-rate), services.set_download_sample_rate_default().
    """
    return _store_per_format("sample_rate", audio_format, value)


def saved_channels(audio_format: str) -> str:
    """The channels downloads in `audio_format` use when none are given (14.4.2): saved, else "auto".

    Called by: _cmd_download(), services.download_channels_default().
    """
    return _saved_per_format("channels", audio_format)


def store_channels(audio_format: str, value: str) -> str:
    """Save `value` as the default channels for `audio_format` (14.4.2); returns what to say.

    Called by: _cmd_download() (--default-channels), services.set_download_channels_default().
    """
    return _store_per_format("channels", audio_format, value)


def saved_settings_problem(audio_format: str) -> Optional[str]:
    """Why the saved quality, sample rate and channels of `audio_format` cannot make a file together, or None.

    Each one is checked alone when it is saved; this checks them together
    (14.4.2), so saving a low sample rate can warn that the saved bitrate
    no longer fits it, instead of every later download being refused
    without notice. Called by: _cmd_download(), services.download_defaults_problem().
    """
    return encoding_problem(audio_format, saved_download_quality(audio_format),
                            saved_sample_rate(audio_format), saved_channels(audio_format))


def _saved_auth_file() -> Optional[str]:
    """The ytmusicapi auth file saved for album lookups, or None (14.0.1).

    Set with `cookies auth FILE` or in the window's Logins tab; stored as a
    path ("ytmusic_auth" in cookies.json), never the file's contents. The
    file is checked again (sanitize_and_validate_auth_path) each time it is
    used, so one that was changed or moved since is refused then.
    Called by: _album_report() (commands_queue), _cookies_status(),
    services.login_overview().
    """
    value = _load_cookie_config().get("ytmusic_auth")
    return value if isinstance(value, str) and value.strip() else None


def _store_auth_file(raw: Optional[str]) -> str:
    """Save the auth file for album lookups (or forget it: None, "" or "none"). Returns what to show.

    The file must pass the same checks as --auth (yours, private, in your
    home or runtime folder, not /tmp); YTMusicWrapperError otherwise.
    Anonymous first: it is used only after YouTube Music hides album
    tracks from a signed-out lookup, and only if you say yes then.
    Called by: _cookies_auth(), services.login_set_auth_file().
    """
    cfg = _load_cookie_config()
    if raw is None or raw.strip().lower() in ("", "none", "off"):
        cfg.pop("ytmusic_auth", None)
        _save_cookie_config(cfg)
        return "No auth file: album lookups stay signed out."
    checked = sanitize_and_validate_auth_path(raw.strip())
    cfg["ytmusic_auth"] = checked
    _save_cookie_config(cfg)
    return (f"Auth file for album lookups: {checked}\n"
            "It is offered only when YouTube Music hides album tracks from a signed-out "
            "lookup, and used only if you say yes.")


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

    A profile is an encrypted NAME.enc file (not a symlink) whose NAME matches
    _PROFILE_NAME_RE. Called by: _cookies_status(), _cookies_choose().
    """
    if not folder.is_dir():
        return []
    names = [
        entry.stem for entry in folder.iterdir()
        if entry.suffix == ".enc" and _PROFILE_NAME_RE.match(entry.stem)
        and entry.is_file() and not entry.is_symlink()
    ]
    return sorted(names)


def _legacy_profiles(folder: Path) -> list[str]:
    """The names of older unencrypted profiles (NAME.txt) in `folder`, sorted (14.4.1).

    14.4.0 stopped using them (saved profiles are encrypted now);
    `cookies encrypt-old` turns them into encrypted ones.
    Called by: _cookies_status_lines(), _cookies_encrypt_old(), services.login_settings().
    """
    if not folder.is_dir():
        return []
    return sorted(entry.stem for entry in folder.iterdir()
                  if entry.suffix == ".txt" and _PROFILE_NAME_RE.match(entry.stem)
                  and entry.is_file() and not entry.is_symlink())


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
        # A saved login is opened (its password asked) by _open_login() only,
        # where a person can answer; everything after it gets the opened copy.
        raise YTMusicWrapperError(
            f"The saved login '{value}' is locked in the keyring. It is opened, with "
            "its password, when a command or the window needs it and you can answer."
        )
    if kind == "profile":
        path = _cookie_folder(create=False) / f"{value}.enc"
        if not os.path.lexists(path):
            raise YTMusicWrapperError(
                f"No saved profile named '{value}'. See `cookies status`."
            )
        checked = _validate_private_file(str(path), f"Saved profile '{value}'")
        sealed = _read_small_file(Path(checked), _COOKIE_MAX_BYTES * 2, require_owner=True)
        from .keyring_logins import _cookie_profile_key_id
        if sealed is None or not _cookie_profile_key_id(sealed):
            raise YTMusicWrapperError(f"Saved profile '{value}' is missing or damaged; re-import it.")
        return ("file", checked)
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
        get_ui().say(f"Warning: saved cookie settings ignored: {exc}", error=True)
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
    data = _cookie_file_bytes(src)
    dest = folder / name
    _atomic_write_private(dest, data)
    return dest


def _cookie_file_bytes(src: str) -> bytes:
    """The Netscape text of a cookie file: a saved profile (.enc) is decrypted (password asked).

    The one way the tool reads a cookie file's contents (14.4.1), so every
    use of a saved profile decrypts it: the yt-dlp and mpv copies
    (_private_cookie_copy) and album-lookup sign-in (signin). A plain
    cookies.txt keeps its 1 MB limit; an encrypted profile may be up to
    twice that before decrypting, and no more than 1 MB after.
    Raises YTMusicWrapperError when it cannot be read or opened.
    Called by: _private_cookie_copy(), signin._ytmusic_login_headers().
    """
    path = Path(src)
    data = _read_small_file(path, _COOKIE_MAX_BYTES * 2, require_owner=True)
    if data is None:
        raise YTMusicWrapperError("The cookie file could not be read (missing, not yours, or too big).")
    if path.suffix == ".enc":
        from .keyring_logins import _open_cookie_profile
        return _open_cookie_profile(data, path.stem)
    if len(data) > _COOKIE_MAX_BYTES:
        raise YTMusicWrapperError("The cookie file is larger than 1 MB.")
    return data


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
    _save_keyring_login(), _signin_flow().
    """
    try:
        return get_ui().ask_line(prompt).strip()
    except EOFError:
        get_ui().say("", error=True)
        raise YTMusicWrapperError("No answer given; nothing was changed.") from None
