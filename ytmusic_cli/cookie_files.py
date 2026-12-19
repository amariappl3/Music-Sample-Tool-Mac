"""ytmusic_cli/cookie_files.py: saved cookie files.

Overview: Beginner Guide, chapter "ytmusic_cli/cookie_files.py".
"""


import contextlib
import json
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path
from collections.abc import Iterator
from typing import Any, Callable, Optional

from .constants import (
    _BROWSERS, _CONTROL_RE, _COOKIE_CONFIG_MAX_BYTES, _COOKIE_CONFIG_NAME, _COOKIE_CONTEXTS,
    _COOKIE_DEFAULT_FOLDER, _COOKIE_DOMAINS, _COOKIE_MAX_BYTES, _MAX_INPUT,
    _MPV_COOKIE_COPY, _PROFILE_NAME_RE, _STATE_DIR_NAME, AUDIO_FORMATS, DEFAULT_AUDIO_FORMAT,
    PROG, default_quality, quality_problem,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_private_dir, _expand_user, _private_ram_dir, _private_state_dir, _read_small_file,
    _strip_control, _trace,
)
from .macos import filevault_on
from .secret_files import _validate_private_file, sanitize_and_validate_auth_path
from .storage import _say_once_a_day
from .ui import get_ui


# ============================================================================
# 5c. SAVED COOKIE FILES
# ============================================================================
# Overview: Beginner Guide, chapter "ytmusic_cli/cookie_files.py".


def _config_dir() -> Path:
    """Return ~/.config/ytmusic-cli (or $XDG_CONFIG_HOME/ytmusic-cli), made 0700.

    It holds cookies.json: your cookie folder and your saved defaults.
    Called by: _load_cookie_config(), _save_cookie_config(), _cookie_folder(), settings._path(),
    gdrive_auth.client_file_path(), NotesStore.path(), gdrive_auth.settings_path().
    """
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg.startswith("/") else Path.home() / ".config"
    return _ensure_private_dir(base / _STATE_DIR_NAME)


def _atomic_write_private(dest: Path, data: bytes) -> None:
    """Write `data` to `dest` so a crash never leaves a half-written file.

    The bytes go to a new temporary file, created 0600 and never through a
    symlink. os.replace() then swaps it into place. Called by: 17 functions, e.g. _save_cookie_config(),
    _cookies_import(), _private_cookie_copy(), cookies_command._encrypt_old_profile(),
    cookies_command._keep_self_test().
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
    Called by: _checked_cookie_file(), signin._extract_signin_cookies(), keyring_logins._open_cookie_profile(),
    keyring_logins._unlock_keyring_login().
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
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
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
    then the size limit (1 MB, after decrypting a saved profile) and the cookies.txt format checks.
    Called by: _cookie_location(), cookies_command._cookies_import(),
    cookies_command._encrypt_old_profile().
    """
    checked = _validate_private_file(path_str, what.removesuffix(" file"))
    path = Path(checked)
    data = _read_small_file(path, _COOKIE_MAX_BYTES * 2, require_owner=True)
    if data is None:
        raise YTMusicWrapperError(f"{what} is missing, larger than 1 MB, or unreadable.")
    if path.suffix == ".enc":
        from .keyring_logins import _open_cookie_profile
        data = _open_cookie_profile(data, path.stem)
    if len(data) > _COOKIE_MAX_BYTES:
        raise YTMusicWrapperError(f"{what} is larger than 1 MB.")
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
    path = _expand_user(clean)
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
    warning. Called by: 29 functions, e.g. _cookie_folder(), _cookie_default(), _store_cookie_default(),
    _cookies_folder(), _cookies_remove().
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

    Called by: 15 functions, e.g. _store_cookie_default(), _cookies_folder(), _cookies_remove(),
    signin._clear_all_logins(), cookies_command._cookies_keep().
    """
    body = (json.dumps(cfg, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _atomic_write_private(_config_dir() / _COOKIE_CONFIG_NAME, body)


def _cookie_defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    """Return the "defaults" part of the settings as a dict (always a dict).

    Called by: _cookie_default(), _store_cookie_default(), cookies_command._cookies_status_lines(),
    cookies_command._cookies_remove(), keyring_logins._delete_keyring_login(),
    signin._clear_all_logins().
    """
    defaults = cfg.get("defaults")
    return defaults if isinstance(defaults, dict) else {}


def saved_download_format() -> str:
    """The audio format downloads use when none is given: the saved one, else m4a.

    Kept in the settings file (cookies.json, "download_format"). A value this
    version does not know (a damaged or hand-edited file) is ignored with a
    warning, never used. Called by: commands_download._save_new_defaults(), commands_download._cmd_download_status(),
    services.start_download(), services.download_format_default().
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
    """Save `value` as the default download format; returns what to say.

    Called by: commands_download._save_new_defaults(), services.set_download_format_default().
    """
    value = _strip_control(str(value or "")).strip().lower()
    if value not in AUDIO_FORMATS:
        raise YTMusicWrapperError(f"Choose a format from: {', '.join(AUDIO_FORMATS)}.")
    cfg = _load_cookie_config()
    if value == DEFAULT_AUDIO_FORMAT:
        cfg.pop("download_format", None)
    else:
        cfg["download_format"] = value
    _save_cookie_config(cfg)
    return f"Downloads now use {value} unless you choose another format for one download."


_PER_FORMAT_SETTINGS: dict[str, tuple[str, str, Callable[[str, str], Optional[str]], Callable[[str], str]]] = {
    "quality": ("download_quality", "quality", quality_problem, default_quality),
}


def _saved_per_format(setting: str, audio_format: str) -> str:
    """The saved value of a per-format setting, else its built-in default.

    A saved value the format cannot take is ignored with a warning (never used).
    Called by: saved_download_quality().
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

    Called by: store_download_quality().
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
        saved.pop(audio_format, None)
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
    nothing to mp3. Called by: commands_download._fill_and_check_encoding(), commands_download._cmd_download_status(),
    services.start_download(), services.download_quality_default().
    """
    return _saved_per_format("quality", audio_format)


def store_download_quality(audio_format: str, value: str) -> str:
    """Save `value` as the default quality for `audio_format`; returns what to say.

    Called by: commands_download._save_new_defaults(), services.set_download_quality_default().
    """
    return _store_per_format("quality", audio_format, value)


def _saved_auth_file() -> Optional[str]:
    """The ytmusicapi auth file saved for album lookups, or None.

    Set with `cookies auth FILE` or in the window's Logins tab; stored as a
    path ("ytmusic_auth" in cookies.json), never the file's contents. The
    file is checked again (sanitize_and_validate_auth_path) each time it is
    used, so one that was changed or moved since is refused then.
    Called by: commands_album._album_login(), cookies_command._cookies_status_lines(),
    cookies_command._cookies_auth(), services.login_settings().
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
    Called by: _cookie_location(), cookies_command._cookies_status_lines(), cookies_command._cookies_import(),
    cookies_command._cookies_encrypt_old(), cookies_command._login_options(), cookies_command._cookies_folder(),
    cookies_command._cookies_remove(), signin._clear_all_logins(), services.login_settings().
    """
    raw = _load_cookie_config().get("folder")
    if isinstance(raw, str) and raw:
        return _checked_cookie_folder(raw, create=create)
    default = _config_dir() / _COOKIE_DEFAULT_FOLDER
    return _ensure_private_dir(default) if create else default


def _list_profiles(folder: Path) -> list[str]:
    """Return the names of the saved profiles in `folder`, sorted.

    A profile is an encrypted NAME.enc file (not a symlink) whose NAME matches
    _PROFILE_NAME_RE. Called by: cookies_command._cookies_status_lines(), cookies_command._login_options(),
    services.login_settings(), signin._clear_all_logins().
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
    """The names of older unencrypted profiles (NAME.txt) in `folder`, sorted.

    stopped using them (saved profiles are encrypted now);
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
    digits, _ and - alone name a saved profile. Called by: _cookie_location(), _cookie_source_arg(),
    _store_cookie_default(), _describe_cookie_text(), commands_album._album_login(), services._checked_login(),
    _login_kind(), signin._open_login(), signin._saved_login().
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

    Called by: _cookie_copy(), _mpv_cookie_entry(), _store_cookie_default(), signin._ytmusic_login_headers().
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

    Called by: _cookie_default(), signin._resolve_login().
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

    Called by: commands_album._album_login(), commands_download._login_offered(),
    commands_player._login_after_sign_in_error(), cookies_command._cookies_status_lines(),
    login_errors._ask_cookie_fallback(), _store_cookie_default().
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
    Called by: _cookies_use(), _cookies_choose(), _cookies_import(), _signin_flow(), services.login_use().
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

    Called by: _cookies_import(), _cookies_use(), _cookies_choose(), services.login_use().
    """
    return _COOKIE_CONTEXTS if choice == "both" else (choice,)


_RUN_COPY_RE = re.compile(r"^run-(?:(\d{1,10})-)?[0-9a-f]{16}\.txt\Z")   # run-<pid>-<hex>.txt (older: run-<hex>.txt)
_OLD_COPY_SECONDS = 3600                     # an older-format copy has no pid: it is stale after an hour


def _is_encrypted_profile(src: str) -> bool:
    """True when `src` is a saved, encrypted profile (.enc): reading it yields decrypted cookies.

    Called by: _private_cookie_copy(), _cookie_file_bytes().
    """
    return Path(src).suffix == ".enc"


def _in_private_ram_dir(folder: Path) -> bool:
    """True when `folder` is inside the in-memory private folder (_private_ram_dir), resolved so a link cannot fake it.

    Called by: _private_cookie_copy().
    """
    ram = _private_ram_dir()
    if ram is None:
        return False
    try:
        folder.resolve(strict=True).relative_to(ram.resolve(strict=True))
    except (OSError, ValueError):
        return False
    return True


def _warn_disk_not_encrypted() -> None:
    """Say (once a day) that an opened login is about to sit on a disk that FileVault does not encrypt.

    A Mac has no folder that lives only in memory, so an opened login is kept for a moment in the
    private temp folder ($TMPDIR), on disk. With FileVault on, that disk is encrypted; without it (or when
    that cannot be checked) the login is readable from the disk by anyone who gets at the disk or a backup.
    A RAM disk would remove the problem: see updates/staged-mac-ram-disk-for-logins.md (staged, not built).
    Called by: _private_cookie_copy(), keyring_logins._unlocked_dir().
    """
    state = filevault_on()
    if state is True:
        return
    _say_once_a_day("filevault", (
        "Warning: on a Mac an opened login is kept for a moment in your private temp "
        "folder, which is on disk, and FileVault "
        + ("is off" if state is False else "could not be checked")
        + ": turn FileVault on (System Settings > Privacy & Security) so that disk "
        "is encrypted."))


def _private_cookie_copy(src: str, name: str, folder: Optional[Path] = None) -> Path:
    """Copy a checked cookie file into a private folder; return the copy's path.

    folder   where the copy goes. None means the "cookies" folder inside your
             private state folder (the runtime folder, or cache/ytmusic-cli).
    The copy is 0600 inside a 0700 folder. The source is read again through
    an owner-checked handle, so it cannot be swapped during the copy.
    A saved profile (.enc) is decrypted into the copy. On Linux that goes only
    into $XDG_RUNTIME_DIR (a folder in memory) and the call refuses anywhere
    else. A Mac has no such folder, so the copy goes into the private temp
    folder ($TMPDIR, on disk, 0700, emptied at reboot); it is deleted when the
    run ends (the mpv copy: when that player closes), a crash leaves it for
    the next start-up sweep, and _warn_disk_not_encrypted() says so when
    FileVault is off. With no private folder at all (ssh, cron) the call
    refuses, never falling back to the cache folder.
    A plain cookies.txt is already plain text, so its copy may use cache.
    Called by: _cookie_copy() (no folder) and _mpv_cookie_entry() (mpv's
    private ytm-* folder).
    """
    encrypted = _is_encrypted_profile(src)
    if folder is None:
        base = _private_ram_dir() if encrypted else _private_state_dir()
        if base is None:
            raise YTMusicWrapperError(_NO_RAM_DIR_MESSAGE if encrypted
                                      else "No private folder is available for a cookie copy.")
        folder = _ensure_private_dir(base / "cookies")
    elif encrypted and not _in_private_ram_dir(folder):
        raise YTMusicWrapperError(_NO_RAM_DIR_MESSAGE)
    data = _cookie_file_bytes(src)
    if encrypted:
        _warn_disk_not_encrypted()      # only once the copy is really going to be written
    dest = folder / name
    _atomic_write_private(dest, data)
    return dest


_NO_RAM_DIR_MESSAGE = (
    "A saved login is only opened into a private folder, and none is available here: "
    "$XDG_RUNTIME_DIR is not set and the per-user temp folder cannot be used (ssh or cron, "
    "for example). Run this in your desktop session, or use a plain cookies file or a "
    "browser login.")


def _pid_is_gone(pid: int) -> bool:
    """True when no process has this id (a process of another account counts as alive).

    An id that cannot exist (0, or too large for the system to accept) counts as
    gone, so a copy with such a name is removed instead of crashing the sweep.
    Called by: _sweep_cookie_copies(), keyring_logins._owner_has_ended().
    """
    if pid <= 0:
        return True                              # os.kill(0, 0) would signal our own group
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return True
    except OSError:                              # PermissionError: it exists
        return False
    return False


def _sweep_cookie_copies() -> int:
    """Delete run-*.txt cookie copies that a killed run left behind; return how many.

    A copy is left behind only when its run died without cleaning up (SIGKILL,
    the out-of-memory killer, power loss). Its name holds the id of the run that
    made it: it is deleted when that run is gone. An older-format name has no id,
    so it goes after an hour. A file that is not a plain file of ours is left alone.
    Called by: _cookie_copy(), signin._clear_all_logins().
    """
    removed = 0
    now = time.time()
    folders: dict[Path, None] = {}
    for base in (_private_ram_dir(), _private_state_dir()):
        if base is not None:
            folders[base / "cookies"] = None
    for folder in folders:
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for entry in names:
            match = _RUN_COPY_RE.match(entry)
            if match is None:
                continue
            path = folder / entry
            try:
                st = path.lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                    continue
                if match.group(1) is not None:
                    stale = _pid_is_gone(int(match.group(1)))
                else:
                    stale = now - st.st_mtime > _OLD_COPY_SECONDS
                if stale:
                    path.unlink()
                    removed += 1
            except OSError as exc:
                _trace("_sweep_cookie_copies", f"could not remove {entry}: {type(exc).__name__}")
    if removed:
        _trace("_sweep_cookie_copies", f"removed {removed} left-over cookie copy file(s)")
    return removed


def _cookie_file_bytes(src: str) -> bytes:
    """The Netscape text of a cookie file: a saved profile (.enc) is decrypted (password asked).

    The one way the tool reads a cookie file's contents, so every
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
    if _is_encrypted_profile(src):
        from .keyring_logins import _open_cookie_profile
        return _open_cookie_profile(data, path.stem)
    if len(data) > _COOKIE_MAX_BYTES:
        raise YTMusicWrapperError("The cookie file is larger than 1 MB.")
    return data


@contextlib.contextmanager
def _cookie_copy(text: Optional[str]) -> Iterator[Optional[tuple[str, str]]]:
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
    _sweep_cookie_copies()
    copy = _private_cookie_copy(location[1], f"run-{os.getpid()}-{secrets.token_hex(8)}.txt")
    try:
        yield ("file", str(copy))
    finally:
        with contextlib.suppress(OSError):
            copy.unlink()


def _ydl_cookie_opts(chosen: Optional[tuple[str, str]]) -> dict[str, Any]:
    """Turn a _cookie_copy() value into yt-dlp Python API options.

    Called by: _download_once(), _ytdlp_flat_playlist().
    """
    if chosen is None:
        return {}
    kind, value = chosen
    if kind == "browser":
        return {"cookiesfrombrowser": (value,)}
    return {"cookiefile": value}


# The login a job is about to hand to the mpv it starts. Held per thread, NOT in os.environ: in the window several
# jobs run at once, and a process-wide variable let one job pick up (or put back) another job's login.
_LOGIN_OVERRIDE = threading.local()      # .text: this thread's setting while inside _mpv_login_env(); else unset


def _login_setting() -> str:
    """The MPV_YTDL_COOKIES value this thread should use, "" for none.

    Inside _mpv_login_env() (commands_player) it is that block's own login ("" when your saved login was
    hidden for the block); otherwise it is the variable as you set it.
    Called by: _mpv_cookie_entry(), _probe_stream_error() (playback), _ytdlp_flat_playlist() (ytdlp_run).
    """
    override = getattr(_LOGIN_OVERRIDE, "text", None)
    return os.environ.get("MPV_YTDL_COOKIES", "") if override is None else override


def _mpv_cookie_entry(private_dir: Path) -> Optional[tuple[str, str]]:
    """Turn MPV_YTDL_COOKIES into the yt-dlp option mpv should receive, or None.

    A browser becomes ("cookies-from-browser", name). A profile or file is
    copied to mpv-cookies.txt inside `private_dir` (the new mpv's own 0700
    ytm-* folder) and becomes ("cookies", path). The copy is deleted with
    that folder when the mpv closes. A problem prints a warning and leaves
    the login off. Called by: _ytdl_options_arg().
    """
    text = _login_setting().strip()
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
_KEYRING_PREFIX = "keyring:"


def _keyring_names(cfg: dict[str, Any]) -> list[str]:
    """The names of the logins saved in the keyring (kept in cookies.json; never a password).

    Called by: _store_cookie_default(), keyring_logins._save_keyring_login(),
    keyring_logins._unlock_keyring_login(), keyring_logins._delete_keyring_login(), _clear_all_logins(),
    cookies_command._cookies_status_lines(), cookies_command._login_options(), cookies_command._cookies_logout(),
    services.login_settings().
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
