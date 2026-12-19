"""ytmusic_cli/keyring_logins.py: logins saved encrypted in your keyring (section 5c-2).

Overview: Beginner Guide, chapter "ytmusic_cli/keyring_logins.py".
"""


import atexit
import base64
import contextlib
import json
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Optional

from .constants import (
    _aes, _BROWSERS, _COOKIE_MAX_BYTES, _MAX_PROMPT_INVALID, _PROFILE_NAME_RE, _STATE_DIR_NAME, _TRUSTED_GPG_DIRS, PROG,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_private_dir, _private_state_dir, _resolve_tool, _trace, forget_secret, register_secret,
)
from .mpv_cleanup import _start_marker
from .macos import IS_MAC, keychain_delete, keychain_lookup, keychain_store, user_temp_dir
from .ui import get_ui
from .cookie_files import (
    _atomic_write_private, _check_cookie_text, _cookie_defaults, _cookie_question,
    _keyring_names, _KEYRING_PREFIX, _load_cookie_config, _pid_is_gone, _save_cookie_config,
    _warn_disk_not_encrypted,
)


# ============================================================================
# 5c-2. SIGN IN WITH A BROWSER, AND LOGINS SAVED IN THE KEYRING
# ============================================================================
# Overview: Beginner Guide, chapter "ytmusic_cli/keyring_logins.py".

_KEYRING_APP = "ytmusic-cli"
_UNLOCKED_DIR_NAME = "unlocked"
_ONCE_NAME = "once.txt"
_ONCE_MAX_AGE = 1800.0               # seconds a "use once" login may wait
_PASSWORD_MIN = 10                   # characters, for a new saved-login password
_PASSWORD_MAX = 1024
_PASSWORD_TRIES = 3
_KEEP_SECONDS = 900
_OLD_KEEP_PREFIX = "keep-"
_GPG_HOME_NAME = "gnupg"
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
_GPG_SALT_RE = re.compile(rb"\bsalt ([0-9A-Fa-f]{16})\b")
_UNLOCKED_COPIES: list[Path] = []    # opened-login files this command must delete
_UNLOCKED_LOCK = threading.RLock()   # the window's jobs and its closing all change that list from different threads
# Each process that holds opened logins lists them in .owner-<pid>.list in the
# same folder, so the copies of a process that crashed (no atexit)
# can be deleted later by _sweep_dead_owners().
_OWNER_LIST_RE = re.compile(r"^\.owner-(\d{1,10})\.list\Z")
_OPENED_NAME_RE = re.compile(r"^use-[0-9a-f]{16}\.txt\Z")
_COOKIE_PROFILE_MAGIC = b"YTMCOOKIE1"
# A typed password is kept in this process ONLY inside _hold_typed_password(): one seal and its check-open
# (`cookies encrypt-old`). Everywhere else it is used once and forgotten, so a window that stays open for hours
# never holds one, and a new password is never taken from an earlier unlock.
_SESSION_PASSWORD: bytearray = bytearray()
_HELD = threading.local()                  # .depth > 0 while this thread is inside _hold_typed_password()
# One thread at a time may hold a typed password (the buffer above is shared, so two holders would mix their
# passwords, and a thread that holds nothing must never be handed one). _HOLDER is that thread's id, or None.
_HOLD_LOCK = threading.RLock()
_HOLDER: Optional[int] = None
# Which thread opened each file in _UNLOCKED_COPIES, so a job that finishes deletes its own logins and not those
# another job (another thread of the window) has just opened.
_COPY_OWNERS: dict[Path, int] = {}


def _wipe_session_password() -> None:
    """Overwrite the in-process password copy, whoever holds it.

    Called by: atexit, _clear_session_password(), _hold_typed_password().
    """
    for index in range(len(_SESSION_PASSWORD)):
        _SESSION_PASSWORD[index] = 0
    _SESSION_PASSWORD.clear()


def _clear_session_password() -> None:
    """Wipe the password held by this thread (the password is wrong, or a new one is about to be typed).

    A thread that is not the holder leaves another thread's password alone.
    Called by: _ask_new_password(), _open_cookie_profile(), _unlock_keyring_login(), _forget_kept_passwords().
    """
    holder = _HOLDER
    if holder is not None and holder != threading.get_ident():
        return
    _wipe_session_password()


atexit.register(_wipe_session_password)


@contextlib.contextmanager
def _hold_typed_password() -> Iterator[None]:
    """Keep the password typed inside the block for the steps inside it; wipe it when the block ends.

    Used where one password serves two steps in a row: a profile is sealed, then opened again to prove
    it works (`cookies encrypt-old`), and the person types the new password once (twice to confirm),
    not a third time. Outside such a block, nothing typed is kept.
    Called by: cookies_command._encrypt_old_profile().
    """
    global _HOLDER
    outermost = getattr(_HELD, "depth", 0) == 0
    if outermost:
        _HOLD_LOCK.acquire()                  # another thread's block must finish first
        _HOLDER = threading.get_ident()
    _HELD.depth = getattr(_HELD, "depth", 0) + 1
    try:
        yield
    finally:
        _HELD.depth -= 1
        _wipe_session_password()
        if outermost:
            _HOLDER = None
            _HOLD_LOCK.release()


def _unlocked_dir() -> Path:
    """The private folder for opened logins: $XDG_RUNTIME_DIR/ytmusic-cli/unlocked.

    On Linux an opened login is never written to disk. Without
    $XDG_RUNTIME_DIR (a folder in memory that only you can open, emptied
    when you log out) this refuses with YTMusicWrapperError.
    On a Mac (14.1.3_Mac), which has no such folder, it is macOS's private
    per-user temp folder ($TMPDIR, only you, wiped at reboot) - on disk,
    so a warning says so (once a day) when FileVault is not on. The opened
    copy is still deleted as soon as it was handed over.
    Called by: _write_unlocked(), _take_once_login(), _is_unlocked_copy(), _clear_all_logins(), _signin_flow(),
    cookies_command._keep_self_test(), _remove_old_kept_files(), _write_owner_list().
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    state = _private_state_dir()
    mac_temp = user_temp_dir()
    if IS_MAC and mac_temp is not None and state is not None and state.parent == mac_temp:
        _warn_disk_not_encrypted()
        return _ensure_private_dir(state / _UNLOCKED_DIR_NAME)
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
    with _UNLOCKED_LOCK:
        if not _UNLOCKED_COPIES:
            atexit.register(_delete_unlocked_copies)
        _UNLOCKED_COPIES.append(path)
        _COPY_OWNERS[path] = threading.get_ident()
    _write_owner_list()


def _write_owner_list() -> None:
    """Write (or, with nothing open, remove) this process's .owner-<pid>.list of opened logins.

    Only file names are written, never contents. A failure is traced and
    ignored: the list only helps clean up after a crash.
    Called by: _track_unlocked(), _delete_unlocked_copies(), _delete_unlocked_copy(),
    _hand_over_unlocked().
    """
    with _UNLOCKED_LOCK:
        open_now = list(_UNLOCKED_COPIES)
    if not open_now:
        # Nothing open: only remove an old list. Never create the folders just to look
        # (at exit they may be gone already; making them again left empty folders behind).
        # The folder is $XDG_RUNTIME_DIR/ytmusic-cli/unlocked, or on a Mac the same under $TMPDIR.
        runtime = os.environ.get("XDG_RUNTIME_DIR", "")
        bases = [Path(runtime)] if runtime.startswith("/") else []
        mac_temp = user_temp_dir() if IS_MAC else None
        if mac_temp is not None:
            bases.append(mac_temp)
        for base in bases:
            owner = base / _STATE_DIR_NAME / _UNLOCKED_DIR_NAME / f".owner-{os.getpid()}.list"
            try:
                owner.unlink(missing_ok=True)
            except OSError as exc:
                _trace("_write_owner_list", f"could not remove the list of opened logins: {type(exc).__name__}")
        return
    try:
        folder = _unlocked_dir()
    except YTMusicWrapperError:
        return
    owner = folder / f".owner-{os.getpid()}.list"
    names = [p.name for p in open_now if p.parent == folder and _OPENED_NAME_RE.match(p.name)]
    try:
        if names:
            # First line: when this process started, so a later process that reuses the id is not mistaken for it.
            marker = _start_marker(os.getpid())
            head = f"start={marker!r}\n" if marker is not None else ""
            _atomic_write_private(owner, (head + "\n".join(names) + "\n").encode("ascii"))
        else:
            owner.unlink(missing_ok=True)
    except (OSError, YTMusicWrapperError) as exc:
        _trace("_write_owner_list", f"could not update the list of opened logins: {type(exc).__name__}")


def _owner_has_ended(pid: int, words: list[str]) -> bool:
    """True when the process that wrote an owner list is gone, or its id now belongs to another process.

    An id that cannot exist (0, or too large) counts as gone (os.kill(0, 0) would signal our own process
    group and report success, so such a list was never swept). The list's `start=` line holds when its
    writer started; a running process with the same id but a different start time is a newer process
    that was given the id after the writer ended. A list without that line (an older one) is judged by
    the id alone. A process of another account counts as alive.
    Called by: _sweep_dead_owners_in().
    """
    if _pid_is_gone(pid):
        return True
    recorded: Optional[float] = None
    for word in words:
        if word.startswith("start="):
            with contextlib.suppress(ValueError):
                recorded = float(word[6:])
    if recorded is None:
        return False
    current = _start_marker(pid)
    return current is not None and abs(current - recorded) > 0.5


def _existing_unlocked_dirs() -> list[Path]:
    """The folders of opened logins that already exist and are ours (0700); nothing is created or warned about.

    The sweep at start-up must be free for someone who never opened a login, so unlike _unlocked_dir()
    it never makes a folder and never prints the FileVault warning.
    Called by: _sweep_dead_owners().
    """
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    bases = [Path(runtime)] if runtime.startswith("/") else []
    mac_temp = user_temp_dir() if IS_MAC else None
    if mac_temp is not None:
        bases.append(mac_temp)
    found: list[Path] = []
    for base in bases:
        folder = base / _STATE_DIR_NAME / _UNLOCKED_DIR_NAME
        try:
            st = folder.lstat()
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077:
            found.append(folder)
    return found


def _sweep_dead_owners() -> int:
    """Delete the opened logins of processes that ended without cleaning up (a crash). Returns how many.

    For each .owner-<pid>.list whose process is gone, the files it names
    are deleted, but only real files with an opened-login name (use-*.txt)
    that you own; then the list itself. A process that is still running
    (or belongs to another account) is left alone.
    Never creates a folder and never raises: it runs at the start of every command and of the window.
    Called by: services.startup() (when the window opens), cli._prepare_run().
    """
    removed = 0
    for folder in _existing_unlocked_dirs():
        removed += _sweep_dead_owners_in(folder)
    if removed:
        _trace("_sweep_dead_owners", f"deleted {removed} opened login(s) left by a process that ended")
    return removed


def _sweep_dead_owners_in(folder: Path) -> int:
    """The sweep of one folder of opened logins (see _sweep_dead_owners). Returns how many logins were deleted.

    Called by: _sweep_dead_owners().
    """
    removed = 0
    try:
        owners = list(folder.iterdir())
    except OSError:
        return 0
    for owner in owners:
        match = _OWNER_LIST_RE.match(owner.name)
        if not match or int(match.group(1)) == os.getpid():
            continue
        try:
            names = owner.read_text(encoding="ascii", errors="replace").split()
        except OSError:
            names = []
        if not _owner_has_ended(int(match.group(1)), names):
            continue
        for name in names:
            target = folder / name
            if not _OPENED_NAME_RE.match(name):
                continue
            with contextlib.suppress(OSError):
                st = target.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid():
                    target.unlink()
                    removed += 1
        with contextlib.suppress(OSError):
            owner.unlink()
    return removed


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


def _delete_unlocked_copies(*, mine_only: bool = False) -> None:
    """Delete the opened-login files of this command: all of them (at exit, window closing), or with
    `mine_only` just those this thread opened (a job in the window ending while other jobs are running).

    Called by: atexit, registered by _track_unlocked(); early, once mpv has its own copy, by
    _mpv_login_env() (commands_player, mine_only); and by MainWindow.closeEvent() (ytmusic_gui).
    """
    me = threading.get_ident()
    while True:
        with _UNLOCKED_LOCK:                      # take one at a time: another thread may be emptying the list too
            path = next((p for p in reversed(_UNLOCKED_COPIES)
                         if not mine_only or _COPY_OWNERS.get(p) == me), None)
            if path is None:
                break
            _UNLOCKED_COPIES.remove(path)
            _COPY_OWNERS.pop(path, None)
        with contextlib.suppress(OSError):
            path.unlink()
    _write_owner_list()


def _delete_unlocked_copy(text: str) -> None:
    """Delete one opened-login file now, if this command opened it (other paths are left alone).

    Called by: _ytmusic_login_headers() (signin), as soon as the login is read.
    """
    with _UNLOCKED_LOCK:
        mine = [path for path in _UNLOCKED_COPIES if str(path) == text]
        for path in mine:
            _UNLOCKED_COPIES.remove(path)
            _COPY_OWNERS.pop(path, None)
    for path in mine:
        with contextlib.suppress(OSError):
            path.unlink()
    _write_owner_list()


def _hand_over_unlocked(text: Optional[str]) -> None:
    """The background downloader now owns this opened-login file: do not delete it at exit.

    Called by: commands_download._send_download(), commands_download._send_answer().
    """
    with _UNLOCKED_LOCK:
        for path in [path for path in _UNLOCKED_COPIES if str(path) == text]:
            _UNLOCKED_COPIES.remove(path)
            _COPY_OWNERS.pop(path, None)
    _write_owner_list()


def _is_unlocked_copy(text: Optional[str]) -> bool:
    """True if `text` is the path of an opened-login file (so it must be deleted after use).

    Called by: DownloaderSession.add_job(), DownloaderSession.answer_question().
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
    Called by: _resolve_login().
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










































def _ask_password(prompt: str) -> str:
    """Read one password without showing it. Needs a terminal.

    Normally it asks every time. Inside _hold_typed_password() a password already
    typed in the block is handed back instead, and a newly typed one is kept for the block.
    Called by: _unlock_keyring_login(), _open_cookie_profile().
    """
    if _SESSION_PASSWORD and getattr(_HELD, "depth", 0) > 0:      # only the thread that holds it is handed it
        return _SESSION_PASSWORD.decode("utf-8")
    password = _read_secret(prompt)
    if getattr(_HELD, "depth", 0) > 0:
        _SESSION_PASSWORD.extend(password.encode("utf-8"))
    return password


def _read_secret(prompt: str) -> str:
    """Ask the terminal (or the window) for one password: no copy is kept. Needs someone to answer.

    Called by: _ask_password(), _ask_new_password().
    """
    if not get_ui().interactive():
        raise YTMusicWrapperError(
            "Your password is needed (for a saved login or a saved cookie profile), and "
            "this is not a terminal. Run the command in a terminal (or use the window), "
            "or add --cookies none to go without a login."
        )
    try:
        password = get_ui().ask_secret(prompt)
    except EOFError:
        raise YTMusicWrapperError("No password given; nothing was changed.") from None
    if len(password) > _PASSWORD_MAX:
        raise YTMusicWrapperError("That password is too long.")
    return password


def _ask_new_password() -> str:
    """Ask for a new password twice: at least _PASSWORD_MIN characters, both the same.

    Always asked, whatever was typed before (an earlier unlock never becomes a new password).
    Inside _hold_typed_password() the confirmed password is kept for the block.
    Called by: _save_keyring_login(), _seal_cookie_profile().
    """
    _clear_session_password()
    for _ in range(_PASSWORD_TRIES):
        first = _read_secret(f"New password (at least {_PASSWORD_MIN} characters): ")
        if len(first) < _PASSWORD_MIN:
            get_ui().say(f"Too short: use at least {_PASSWORD_MIN} characters.")
            continue
        second = _read_secret("Type it again: ")
        if second != first:
            get_ui().say("The two passwords are different.")
            continue
        if getattr(_HELD, "depth", 0) > 0:
            _SESSION_PASSWORD.extend(first.encode("utf-8"))
        return first
    raise YTMusicWrapperError("No usable password was given; nothing was saved.")


def _cookie_profile_key_id(sealed: bytes) -> Optional[str]:
    """Return the Keychain key id in a Mac AES-GCM profile header, if valid.

    Called by: cookie_files._cookie_location(), cookies_command._cookies_import(),
    cookies_command._encrypt_old_profile(), cookies_command._cookies_remove(),
    signin._clear_all_logins(), _open_cookie_profile().
    """
    if len(sealed) < len(_COOKIE_PROFILE_MAGIC) + 16 + 12 + 16 or not sealed.startswith(_COOKIE_PROFILE_MAGIC):
        return None
    key_id = sealed[len(_COOKIE_PROFILE_MAGIC):len(_COOKIE_PROFILE_MAGIC) + 16]
    try:
        return key_id.decode("ascii") if re.fullmatch(rb"[0-9a-f]{16}", key_id) else None
    except UnicodeDecodeError:
        return None


def _discard_cookie_profile_key(name: str, key_id: Optional[str]) -> None:
    """Delete one wrapped profile key from Keychain after replacement/removal.

    Called by: _cookies_import(), _cookies_remove(), _clear_all_logins(), cookies_command._encrypt_old_profile().
    """
    if key_id:
        from .macos import keychain_delete
        keychain_delete(f"profile:{name}:{key_id}")


def _seal_cookie_profile(data: bytes, name: str) -> bytes:
    """Encrypt one profile with AES-GCM; store its password-wrapped key in Keychain.

    Called by: _cookies_import() and _encrypt_old_profile() (cookies_command).
    """
    AES = _aes()
    from .macos import keychain_store
    password = _ask_new_password()
    key_id = secrets.token_hex(8)
    key = secrets.token_bytes(32)
    nonce = secrets.token_bytes(12)
    aad = _COOKIE_PROFILE_MAGIC + key_id.encode("ascii")
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=16)
    cipher.update(aad)
    encrypted, tag = cipher.encrypt_and_digest(data)
    wrapped = _gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                    "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                   key, password)
    if wrapped.returncode != 0 or not wrapped.stdout.startswith(b"-----BEGIN PGP MESSAGE-----"):
        raise YTMusicWrapperError("gpg could not protect the profile key; nothing was saved.")
    keychain_store(f"profile:{name}:{key_id}", wrapped.stdout)
    return aad + nonce + tag + encrypted


def _open_cookie_profile(sealed: bytes, name: str) -> bytes:
    """Open a Mac AES-GCM profile using its GPG-wrapped Keychain key.

    Called by: cookie_files._checked_cookie_file(), cookie_files._cookie_file_bytes(),
    cookies_command._encrypt_old_profile().
    """
    AES = _aes()
    from .macos import keychain_lookup
    key_id = _cookie_profile_key_id(sealed)
    if not key_id:
        raise YTMusicWrapperError("The saved profile is not in the encrypted format; re-import it.")
    aad = _COOKIE_PROFILE_MAGIC + key_id.encode("ascii")
    offset = len(aad)
    nonce, tag, encrypted = sealed[offset:offset + 12], sealed[offset + 12:offset + 28], sealed[offset + 28:]
    if len(encrypted) > _COOKIE_MAX_BYTES:
        raise YTMusicWrapperError("The saved profile is larger than 1 MB.")
    wrapped = keychain_lookup(f"profile:{name}:{key_id}")
    if wrapped is None:
        raise YTMusicWrapperError("The profile key is missing from macOS Keychain; the profile cannot be opened.")
    for _ in range(_PASSWORD_TRIES):
        password = _ask_password("Password for your saved cookies: ")
        result = _gpg(["--max-output", "32", "--decrypt", "--output", "-"], wrapped, password)
        if result.returncode == 0 and len(result.stdout) == 32:
            try:
                cipher = AES.new(result.stdout, AES.MODE_GCM, nonce=nonce, mac_len=16)
                cipher.update(aad)
                clear = cipher.decrypt_and_verify(encrypted, tag)
            except (ValueError, KeyError):
                raise YTMusicWrapperError("The saved profile failed its integrity check.") from None
            from .cookie_files import _check_cookie_text
            _check_cookie_text(clear, "The saved cookie profile")
            return clear
        _clear_session_password()
        get_ui().say("Wrong password (or the saved profile is damaged).", error=True)
    raise YTMusicWrapperError("Three wrong passwords; the saved profile stays locked.")


def _gpg_tool_paths(name: str) -> tuple[str, ...]:
    """Where a gpg program may be: the system's, then Homebrew's (a Mac). 14.1.3_Mac.

    Called by: _gpg_base(), _agent_command(), _stop_tool_agent().
    """
    return tuple(f"{folder}/{name}" for folder in _TRUSTED_GPG_DIRS)


def _tool_gnupg_home(home: Optional[Path] = None) -> Path:
    """The tool's own gpg folder (0700), with the gpg-agent.conf from _GPG_AGENT_CONF.

    ~/.local/share/ytmusic-cli/gnupg (or under $XDG_DATA_HOME). Using our own
    folder means your ~/.gnupg (keys, settings, cached passwords) is never
    read or changed, and our gpg-agent holds only this tool's passwords.
    If the settings file had to be (re)written, a running agent of ours is
    stopped so the next one starts with the 15-minute limit.
    `home` is for the self-test, which uses a temporary folder.
    Called by: _gpg(), _gpg_cached_decrypt(), _saved_login_salt(), _agent_hold_password(), _forget_kept_passwords(),
    _keep_self_test(), cookies_command._cookies_keep().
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
    try:
        gpg = _resolve_tool("gpg", _gpg_tool_paths("gpg"))
    except YTMusicWrapperError:
        raise YTMusicWrapperError("Saved logins and saved cookie profiles are encrypted with GPG (GNU "
                                  "Privacy Guard), which was not found. To use them, install Homebrew (brew.sh), then run: brew install gnupg") from None
    return [gpg, "--homedir", str(home),
            "--batch", "--quiet", "--no-tty", "--no-options"]


def _gpg(arguments: list[str], data: bytes, password: str,
         home: Optional[Path] = None) -> subprocess.CompletedProcess:
    """Run gpg on `data` with `password`. The password goes through a private pipe, never the command line.

    --pinentry-mode loopback  gpg takes the password from us, not its own window
    --no-symkey-cache         gpg-agent does NOT remember it here; only
                              _agent_hold_password() hands it over, and only
                              with `cookies keep on`, after it proved correct
    Called by: _seal_cookie_profile(), _open_cookie_profile(), _save_keyring_login(),
    _unlock_keyring_login(), _keep_self_test().
    """
    base = _gpg_base(_tool_gnupg_home(home))
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, password.encode("utf-8") + b"\n")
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


# What gpg prints when it is asked for a password and gets an empty answer: no password is held.
_GPG_NO_PASSWORD_MARKER = "cancelled by user"


def _gpg_cached_decrypt(sealed: bytes, home: Optional[Path] = None) -> tuple[Optional[bytes], str]:
    """Decrypt `sealed` with a password gpg-agent still holds. Returns (plaintext, problem).

    No password is given: gpg's question for one gets an empty answer (an
    empty pipe), so without a held password this fails at once instead of
    waiting. The result is one of three:
      (text, "")        the agent held the password; the text is decrypted
      (None, "")        no password is held: the normal case, the password is asked
      (None, reason)    gpg could not be asked, or it failed for another reason;
                        the caller says the reason, so the password prompt that
                        follows is never unexplained
    Called by: _unlock_keyring_login(), _keep_self_test().
    """
    base = _gpg_base(_tool_gnupg_home(home))
    read_end, write_end = os.pipe()
    os.close(write_end)
    try:
        done = subprocess.run(
            [*base, "--pinentry-mode", "loopback", "--command-fd", str(read_end),
             "--max-output", str(_COOKIE_MAX_BYTES), "--decrypt", "--output", "-"],
            input=sealed, capture_output=True, pass_fds=(read_end,), timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"gpg did not run: {_clamp_text(str(exc), 200)}"
    finally:
        os.close(read_end)
    if done.returncode == 0 and done.stdout:
        return done.stdout, ""
    stderr = _clamp_text(done.stderr.decode("utf-8", "replace").strip(), 200)
    if done.returncode != 0 and _GPG_NO_PASSWORD_MARKER in stderr:
        return None, ""
    return None, f"gpg said: {stderr or 'nothing'}" if done.returncode != 0 else "gpg returned nothing"


def _agent_command(home: Path, command: str) -> bool:
    """Send one command to our gpg-agent (started if needed); True if it answered OK.

    The command goes through gpg-connect-agent's input pipe, never its
    command line, because a command line can be read by every program on
    this computer (ps). Called by: _agent_hold_password().
    """
    tool = _resolve_tool("gpg-connect-agent", _gpg_tool_paths("gpg-connect-agent"))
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
    (`cookies keep off`, `cookies logout`), or when you log out. A failure
    returns False, and the password is then asked again next time. Normal use prints
    a note; the keep self-test reports its own steps.
    Called by: _unlock_keyring_login(), _keep_self_test().
    """
    if not re.fullmatch(r"[0-9A-F]{16}", salt):
        return False
    held = _agent_command(_tool_gnupg_home(home),
                          f"PRESET_PASSPHRASE S{salt} -1 {password.encode('utf-8').hex().upper()}")
    if not held and home is None:
        get_ui().say("Note: gpg-agent did not take the password, so it will be asked again next "
              f"time. Check with: {PROG} cookies keep test", error=True)
    return held


def _stop_tool_agent(home: Path) -> bool:
    """Stop our own gpg-agent (only the one for `home`); every password it held is gone.

    It starts again by itself when next needed. Never touches your own gpg-agent.
    Called by: _tool_gnupg_home(), _forget_kept_passwords(), _keep_self_test().
    """
    try:
        tool = _resolve_tool("gpgconf", _gpg_tool_paths("gpgconf"))
        done = subprocess.run([tool, "--homedir", str(home), "--kill", "gpg-agent"],
                              capture_output=True, timeout=30, check=False)
    except (YTMusicWrapperError, OSError, subprocess.TimeoutExpired) as exc:
        _trace("_stop_tool_agent", f"could not stop gpg-agent: {exc!r}")
        return False
    return done.returncode == 0


def _forget_kept_passwords() -> None:
    """Make our gpg-agent forget every saved-login password it holds, and delete left-overs.

    If stopping the agent fails, say so with the command that does it by
    hand (the password would otherwise stay up to 15 minutes).
    The password typed in this process, if one is still held, is wiped too.
    Called by: _delete_keyring_login(), _clear_all_logins(), _cookies_keep().
    """
    _clear_session_password()
    _remove_old_kept_files()
    try:
        home = _tool_gnupg_home()
    except YTMusicWrapperError as exc:
        get_ui().say(f"Note: could not reach this tool's gpg folder ({exc}).", error=True)
        return
    if not _stop_tool_agent(home):
        get_ui().say("Note: could not stop this tool's gpg-agent; a held password expires within "
              f"15 minutes, or run: gpgconf --homedir '{home}' --kill gpg-agent", error=True)


def _remove_old_kept_files() -> None:
    """Delete opened logins that kept as keep-<name>.txt.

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

    Called by: _keyring_store(), _keyring_lookup(), _keyring_still_holds(), _keyring_delete(), delete_secret(),
    load_secret(), save_secret().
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




# ---- where the encrypted text is kept: the desktop keyring (Linux) or the Keychain (Mac) ----

_SECRET_SERVICE_NAME = "org.freedesktop.secrets"
_LOGIN_COLLECTION_PATH = "/org/freedesktop/secrets/collection/login"


def _keyring_locked() -> bool:
    """True if the login keyring is locked, False if it is unlocked. Stops with an error if unreadable.

    secret-tool exits 1 both when a login is missing and when the keyring is
    locked, and says nothing either way. The keyring itself reports the
    difference: its Locked flag, read over D-Bus with gdbus. That flag is
    asked after every such exit 1. Any answer other than a clear true or
    false is an error, never a guess.
    Called by: _keyring_unavailable() (the Linux branch of the named secrets; a Mac uses the Keychain).
    """
    try:
        tool = _resolve_tool("gdbus", ("/usr/bin/gdbus",))
    except YTMusicWrapperError:
        raise YTMusicWrapperError(
            "Cannot tell whether the keyring is locked: gdbus is not installed "
            "(sudo apt install libglib2.0-bin). Nothing was changed.") from None
    try:
        done = subprocess.run(
            [tool, "call", "--session", "--dest", _SECRET_SERVICE_NAME,
             "--object-path", _LOGIN_COLLECTION_PATH,
             "--method", "org.freedesktop.DBus.Properties.Get",
             "org.freedesktop.Secret.Collection", "Locked"],
            capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise YTMusicWrapperError(
            f"Cannot tell whether the keyring is locked (gdbus could not run: "
            f"{_clamp_text(str(exc), 160)}). Nothing was changed.") from None
    return _parse_locked_answer(done.returncode, done.stdout.decode("utf-8", "replace"))


def _parse_locked_answer(returncode: int, text: str) -> bool:
    """Read gdbus's answer about the Locked flag: True, False, or YTMusicWrapperError.

    Kept apart from _keyring_locked() so it can be tested without D-Bus.
    Called by: _keyring_locked().
    """
    answer = text.strip()
    if returncode == 0 and answer == "(<true>,)":
        return True
    if returncode == 0 and answer == "(<false>,)":
        return False
    detail = _clamp_text(answer or f"gdbus exit {returncode}", 160)
    raise YTMusicWrapperError(
        f"Cannot tell whether the keyring is locked (its answer: {detail}). Nothing was changed.")


def _keyring_store(name: str, sealed: bytes) -> None:
    """Keep a login's encrypted text: secret-tool on Linux, the Keychain on a Mac (14.1.3_Mac).

    Raises YTMusicWrapperError when it was not kept. Called by: _save_keyring_login().
    """
    if IS_MAC:
        keychain_store(name, sealed)
        return
    stored = _secret_tool(["store", "--label", f"ytmusic-cli login {name}",
                           "application", _KEYRING_APP, "login", name], sealed)
    if stored.returncode != 0:
        raise YTMusicWrapperError(
            "The keyring did not take the login (is it unlocked?); nothing was saved.")


def _keyring_lookup(name: str) -> Optional[bytes]:
    """A login's encrypted text, or None if there is none (or the keyring is locked).

    Called by: _unlock_keyring_login().
    """
    if IS_MAC:
        return keychain_lookup(name)
    found = _secret_tool(["lookup", "application", _KEYRING_APP, "login", name])
    if found.returncode != 0 or not found.stdout.strip():
        return None
    return found.stdout


def _keyring_still_holds(name: str) -> bool:
    """Linux, after a failed `secret-tool clear`: True unless the keyring clearly no longer has the login.

    "Clearly gone" is a lookup that finds nothing and reports no error.
    Anything else (found, or an error such as a locked keyring) counts as
    still there, so a failure is never taken for success.
    Called by: _keyring_delete().
    """
    found = _secret_tool(["lookup", "application", _KEYRING_APP, "login", name])
    if found.returncode == 0:
        return bool(found.stdout.strip())
    return bool(found.stderr.strip())


def _keyring_delete(name: str) -> None:
    """Remove a login's encrypted text. A missing one is not an error; a failure is raised.

    A Mac: keychain_delete() raises when the Keychain refuses (or does not
    answer in time). Linux: a failed `secret-tool clear` is raised unless the
    login is clearly gone already (before, that failure was ignored).
    Called by: _delete_keyring_login().
    """
    if IS_MAC:
        keychain_delete(name)
        return
    cleared = _secret_tool(["clear", "application", _KEYRING_APP, "login", name])
    if cleared.returncode != 0 and _keyring_still_holds(name):
        detail = _clamp_text(cleared.stderr.decode("utf-8", "replace").strip(), 160)
        raise YTMusicWrapperError(f"the keyring did not delete it ({detail or f'secret-tool exit {cleared.returncode}'})")


def _save_keyring_login(data: bytes) -> str:
    """Save a login in the keyring, encrypted with a new password. Returns its name.

    Steps: 1. a name; 2. a new password, typed twice; 3. gpg encrypts the
    login with it (AES-256, with a slow password check so guessing is
    expensive); 4. the ENCRYPTED text is stored in the keyring (secret-tool;
    on a Mac the Keychain: _keyring_store);
    5. the name (never the password) is added to cookies.json.
    Called by: _signin_flow().
    """
    names = _keyring_names(_load_cookie_config())
    for _ in range(_MAX_PROMPT_INVALID):
        name = _cookie_question("Name for this saved login [youtube]: ") or "youtube"
        if not _PROFILE_NAME_RE.match(name) or name.lower() in _BROWSERS + ("none",):
            get_ui().say("Use 1-40 letters, digits, _ or - (not a browser name or 'none').")
            continue
        if name in names and _cookie_question(
                f"A saved login '{name}' exists. Replace it? [y/N] ").lower() not in ("y", "yes"):
            continue
        break
    else:
        raise YTMusicWrapperError("Too many invalid names; nothing was saved.")
    get_ui().say("Choose a password for this saved login. It is asked every time the login is used\n"
          "(or once every 15 minutes with `cookies keep on`) and is never saved to disk.\n"
          "Use a new one, not your Google or computer password.")
    password = _ask_new_password()
    sealed = _gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                   "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                  data, password)
    if sealed.returncode != 0 or not sealed.stdout.startswith(b"-----BEGIN PGP MESSAGE-----"):
        raise YTMusicWrapperError("gpg could not encrypt the login; nothing was saved.")
    _keyring_store(name, sealed.stdout)
    cfg = _load_cookie_config()
    cfg["keyring_logins"] = sorted(set(_keyring_names(cfg)) | {name})
    _save_cookie_config(cfg)
    _trace("_save_keyring_login", "a login was saved, encrypted, in the keyring")
    return name


def _keep_saved_login_enabled() -> bool:
    """True if `cookies keep on` is set. Off by default: the password is asked every time.

    Only the exact JSON value true counts, so a damaged setting stays off.
    Called by: _unlock_keyring_login(), cookies_command._cookies_keep(),
    cookies_command._cookies_status_lines(), services.login_settings().
    """
    return _load_cookie_config().get("keep_saved_login") is True


def _unlock_keyring_login(name: str) -> Path:
    """Open a saved login; return the path of the opened copy (in memory, deleted when the command ends).

    Normally the password is asked every time. With `cookies keep on` (off
    by default), a correct password is handed to this tool's own gpg-agent,
    which holds it in memory for up to 15 minutes; until then the login is
    opened without asking. No opened login is kept between commands. Three
    wrong passwords stop. The keyring only ever holds the encrypted text.
    Called by: _open_login() (signin).
    """
    if name not in _keyring_names(_load_cookie_config()):
        raise YTMusicWrapperError(f"No saved login named '{name}'. See `{PROG} cookies status`.")
    _remove_old_kept_files()
    sealed = _keyring_lookup(name)
    if not sealed:
        raise YTMusicWrapperError(
            f"The keyring has no saved login '{name}' (or it is locked). Sign in again "
            f"with: {PROG} cookies login")
    salt = None
    if _keep_saved_login_enabled():
        salt = _saved_login_salt(sealed)
        if salt is None:
            get_ui().say(f"Note: gpg-agent cannot hold the password of '{name}' (unexpected format); "
                  "it is asked every time.", error=True)
        else:
            held, problem = _gpg_cached_decrypt(sealed)
            if problem:
                get_ui().say(f"Note: gpg-agent could not be asked for the password of '{name}' "
                             f"({problem}); the password is asked instead.", error=True)
            if held is not None:
                _check_cookie_text(held, f"The saved login '{name}'")
                _trace("_unlock_keyring_login", "gpg-agent still held the password (none asked)")
                return _write_unlocked(held)
    for _ in range(_PASSWORD_TRIES):
        password = _ask_password(f"Password for the saved login '{name}': ")
        opened = _gpg(["--max-output", str(_COOKIE_MAX_BYTES), "--decrypt", "--output", "-"],
                      sealed, password)
        if opened.returncode == 0:
            _check_cookie_text(opened.stdout, f"The saved login '{name}'")
            if salt is not None and _agent_hold_password(salt, password):
                _trace("_unlock_keyring_login", "password handed to gpg-agent for 15 minutes")
            _trace("_unlock_keyring_login", "a saved login was opened for this command")
            return _write_unlocked(opened.stdout)
        get_ui().say("Wrong password (or the saved login is damaged).", error=True)
        _clear_session_password()
    raise YTMusicWrapperError("Three wrong passwords; the saved login stays locked.")


def _delete_keyring_login(name: str) -> None:
    """Remove a saved login from the keyring and cookies.json; defaults that used it are turned off.

    If the keyring (or on a Mac the Keychain) does not delete it, YTMusicWrapperError
    is raised and the login stays listed, so the list never claims a login is gone
    while it is still stored. Kept passwords are forgotten either way.
    Called by: _cookies_logout(), _clear_all_logins().
    """
    try:
        _keyring_delete(name)
    except YTMusicWrapperError as exc:
        _forget_kept_passwords()
        raise YTMusicWrapperError(
            f"The saved login '{name}' could not be removed from the "
            f"{'Keychain' if IS_MAC else 'keyring'}: {_clamp_text(str(exc), 200)}. It is still listed; "
            f"unlock the {'Keychain' if IS_MAC else 'keyring'} and try again.") from None
    _forget_kept_passwords()
    cfg = _load_cookie_config()
    cfg["keyring_logins"] = [n for n in _keyring_names(cfg) if n != name]
    cfg["defaults"] = {context: value for context, value in _cookie_defaults(cfg).items()
                       if value != _KEYRING_PREFIX + name}
    _save_cookie_config(cfg)


# ============================================================================
# 5c-3. NAMED SECRETS (the platform-neutral API: save_secret / load_secret / delete_secret)
# ============================================================================
# New features keep their secrets (an OAuth token, for example) through these three
# functions only. Their signatures are the same on Linux and the Mac, so a feature
# module that calls nothing else can be byte-identical in both copies; only this
# file differs (Linux: the desktop keyring through secret-tool; Mac: the Keychain, through the same
# macos.keychain_* helpers as saved logins, under the name "secret:<name>"; a saved login's name has no
# colon, so the two never collide).
#
# Rules shared by both platforms:
#   - a secret is bytes, at most _NAMED_SECRET_MAX_BYTES, with a name matching
#     _NAMED_SECRET_RE (lowercase; it is part of the keyring entry's attributes);
#   - entries are told apart from saved logins by their attribute ("secret", not
#     "login"), so a secret can never be mistaken for, or overwrite, a login;
#   - every value loaded or saved is registered with hardening.register_secret(),
#     so it is hidden in trace lines, job notes and reports from then on;
#   - read-modify-write sequences (an OAuth token refresh) hold secret_lock(name),
#     a lock shared by every process of this user (the window, the background
#     downloader, a command), with a time limit: never an endless wait.
#   - nothing here ever writes a secret to a file, and there is NO file fallback
#     (decided 2026-12-08, staging doc section 8.2, option a): features that keep a
#     secret need the desktop keyring (Mac: the Keychain). Without one (no secret-tool,
#     no desktop session bus as over SSH, a keyring service that does not answer; on a
#     Mac a keyring library that would not use the Keychain) every call fails with one
#     clear message, and nothing is saved.

_NAMED_SECRET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")
_NAMED_SECRET_MAX_BYTES = 64 * 1024
_NAMED_SECRET_ATTR = "secret"              # keyring attribute; saved logins use "login"
_SECRET_LOCK_WAIT = 10.0                   # seconds secret_lock() waits for another process
_SECRET_LOCK_POLL = 0.05
_NO_KEYRING_HELP = (
    "This needs the desktop keyring: run it in your desktop session with the login keyring unlocked "
    "(if it is missing: sudo apt install libsecret-tools gnome-keyring). Without a keyring, for example "
    "over SSH, it is not available; the tool never stores the secret in a file instead")
_NO_KEYCHAIN_HELP = (
    "This needs the Keychain: run it in your own logged-in Mac session with the login keychain unlocked. "
    "Without it, for example over SSH, it is not available; the tool never stores the secret in a file instead")
_KEYCHAIN_SECRET_PREFIX = "secret:"        # Keychain name of a secret (saved logins have no colon)


def _session_bus_present() -> bool:
    """True if this process can reach a desktop session bus (where the keyring service lives).

    The address variable is what libsecret uses; without it, the bus socket at
    $XDG_RUNTIME_DIR/bus is the standard fallback. Over SSH usually neither exists.
    No program is started: this is a cheap first check.
    Called by: _require_keyring_tools().
    """
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS", "").strip():
        return True
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not runtime.startswith("/"):
        return False
    with contextlib.suppress(OSError):
        return stat.S_ISSOCK(os.stat(os.path.join(runtime, "bus")).st_mode)
    return False


def _require_keyring_tools() -> None:
    """Raise the "needs the desktop keyring" (Mac: "needs the Keychain") error now if it clearly cannot be reached.

    Linux, without starting a program: secret-tool is installed and a session
    bus exists. A keyring that is present but locked or silent is found when
    secret-tool fails (see _keyring_unavailable()), so a working keyring costs
    no extra process. Mac: the keyring library is installed and really uses the
    macOS Keychain (macos.keychain_backend_ok(), the check saved logins use); a
    locked Keychain is found by the first read, which macOS may answer with a
    prompt.
    Called by: save_secret(), load_secret(), delete_secret(), gdrive_auth.keyring_problem(),
    gdrive_auth._check_keyring_first(), gdrive_auth.access_token(), gdrive_auth.logout(), gdrive_auth.status().
    """
    if IS_MAC:
        from .macos import keychain_backend_ok
        ok, why = keychain_backend_ok()
        if not ok:
            raise YTMusicWrapperError(f"{_NO_KEYCHAIN_HELP} ({why})")
        return
    try:
        _resolve_tool("secret-tool", ("/usr/bin/secret-tool",))
    except YTMusicWrapperError:
        raise YTMusicWrapperError(f"{_NO_KEYRING_HELP} (secret-tool is not installed).") from None
    if not _session_bus_present():
        raise YTMusicWrapperError(f"{_NO_KEYRING_HELP} (there is no desktop session here).")


def _keyring_unavailable(action: str) -> Optional[YTMusicWrapperError]:
    """After secret-tool failed: the error for a locked or silent keyring, or None if it is usable.

    secret-tool says the same (exit 1, no text) for "locked", "no service" and
    "not found"; the keyring's Locked flag tells them apart. If even that flag
    cannot be read, the service is not answering: the "needs the keyring" error.
    None means the keyring is reachable and unlocked, so the failure was the
    request itself (for a lookup: the entry does not exist).
    Called by: save_secret(), load_secret(), delete_secret().
    """
    try:
        locked = _keyring_locked()
    except YTMusicWrapperError:
        return YTMusicWrapperError(f"{_NO_KEYRING_HELP} (the keyring service does not answer). {action}")
    if locked:
        return YTMusicWrapperError(f"The login keyring is locked; unlock it and try again. {action}")
    return None


def _check_secret_name(name: str) -> str:
    """Return `name` if it is a valid secret name, else raise YTMusicWrapperError.

    Called by: save_secret(), load_secret(), delete_secret(), secret_lock().
    """
    if not isinstance(name, str) or not _NAMED_SECRET_RE.match(name):
        raise YTMusicWrapperError("internal error: invalid secret name")
    return name


def _register_secret_text(text: str) -> None:
    """Register a loaded/saved secret, and each long string inside it when it is a JSON object.

    A token file is JSON; registering only the whole text would not hide the
    refresh token when it is printed on its own. Strings of 16+ characters are
    registered (shorter ones are field values such as "Bearer").
    Called by: save_secret(), load_secret().
    """
    register_secret(text)
    with contextlib.suppress(ValueError, TypeError):
        data = json.loads(text)
        if isinstance(data, dict):
            for value in data.values():
                if isinstance(value, str) and len(value) >= 16:
                    register_secret(value)


@contextlib.contextmanager
def secret_lock(name: str) -> Iterator[None]:
    """Hold the cross-process lock for secret `name` for the length of a `with` block.

    The lock file lives in the private runtime folder (memory, 0700) and is
    opened without following links. The wait is bounded by _SECRET_LOCK_WAIT:
    if another process holds the lock longer, YTMusicWrapperError says so
    (a stuck holder never freezes the window or the downloader).
    Called by: feature code that refreshes or replaces a stored secret.
    """
    import fcntl                                   # Linux/Mac only; imported here so the module loads anywhere
    _check_secret_name(name)
    base = _private_state_dir()
    if base is None:
        raise YTMusicWrapperError("there is no private folder for the secret's lock")
    path = base / f".secret-{name}.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise YTMusicWrapperError(f"the secret's lock file cannot be opened ({type(exc).__name__})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            raise YTMusicWrapperError("the secret's lock file is not a private file of yours")
        deadline = time.monotonic() + _SECRET_LOCK_WAIT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise YTMusicWrapperError(
                        "another part of the tool has held a secret for too long; try again") from None
                time.sleep(_SECRET_LOCK_POLL)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def save_secret(name: str, data: bytes) -> None:
    """Store `data` as secret `name` in the desktop keyring (Mac: the Keychain), replacing any earlier value.

    The bytes are stored base64-encoded (secret-tool and the Keychain helpers take text). Raises
    YTMusicWrapperError when the keyring is missing, locked or refuses.
    Called by: feature code (e.g. the Drive sign-in); hold secret_lock(name) around a read-modify-write.
    """
    _check_secret_name(name)
    if not isinstance(data, (bytes, bytearray)) or not data or len(data) > _NAMED_SECRET_MAX_BYTES:
        raise YTMusicWrapperError("internal error: a secret must be 1 byte to 64 KiB")
    _require_keyring_tools()
    _register_secret_text(bytes(data).decode("utf-8", "replace"))
    encoded = base64.b64encode(bytes(data))
    if IS_MAC:
        try:
            keychain_store(_KEYCHAIN_SECRET_PREFIX + name, encoded)
        except YTMusicWrapperError as exc:
            raise YTMusicWrapperError(f"The Keychain did not keep the secret: {exc}") from None
        _trace("save_secret", "a secret was saved in the Keychain")
        return
    stored = _secret_tool(["store", "--label", f"ytmusic-cli {name}",
                           "application", _KEYRING_APP, _NAMED_SECRET_ATTR, name], encoded)
    if stored.returncode != 0:
        raise (_keyring_unavailable("Nothing was saved.")
               or YTMusicWrapperError("The keyring refused to store the secret. Nothing was saved."))
    _trace("save_secret", "a secret was saved in the keyring")


def load_secret(name: str) -> Optional[bytes]:
    """Return secret `name` from the keyring (Mac: the Keychain), or None when there is no such entry.

    A locked keyring is an error, never "no secret" (the two look the same to
    secret-tool; _keyring_locked() tells them apart). Damaged entries (not
    base64, too large) are errors too, so a broken token is never used.
    Called by: feature code (e.g. the Drive client before each request).
    """
    _check_secret_name(name)
    _require_keyring_tools()
    if IS_MAC:
        try:
            kept = keychain_lookup(_KEYCHAIN_SECRET_PREFIX + name)   # None only when there is no entry
        except YTMusicWrapperError as exc:
            raise YTMusicWrapperError(f"The secret could not be read from the Keychain: {exc}") from None
        if kept is None or not kept.strip():
            return None
        text = kept.decode("ascii", "replace").strip()
    else:
        found = _secret_tool(["lookup", "application", _KEYRING_APP, _NAMED_SECRET_ATTR, name])
        if found.returncode != 0 or not found.stdout.strip():
            if found.returncode != 0:
                # exit 1 means "not found" only when the keyring is reachable and unlocked
                error = _keyring_unavailable("The secret could not be read.")
                if error is not None:
                    raise error
            return None
        text = found.stdout.strip()
    if len(text) > (_NAMED_SECRET_MAX_BYTES * 4) // 3 + 4:
        raise YTMusicWrapperError("the stored secret is larger than allowed; it was not used")
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, TypeError):
        raise YTMusicWrapperError("the stored secret is damaged; it was not used") from None
    _register_secret_text(data.decode("utf-8", "replace"))
    _trace("load_secret", "a secret was read from the keyring")
    return data


def delete_secret(name: str) -> None:
    """Remove secret `name` from the keyring (Mac: the Keychain). Succeeds when it is already gone.

    Raises YTMusicWrapperError if the keyring still holds it afterwards (locked,
    refused), so a caller never reports "signed out" while the token remains.
    Called by: feature code (e.g. the Drive sign-out).
    """
    _check_secret_name(name)
    _require_keyring_tools()
    current: Optional[bytes] = None
    with contextlib.suppress(YTMusicWrapperError):
        current = load_secret(name)
    if IS_MAC:
        try:
            keychain_delete(_KEYCHAIN_SECRET_PREFIX + name)    # False (none there) is fine: it is gone
        except YTMusicWrapperError as exc:
            raise YTMusicWrapperError(f"The Keychain did not delete the secret; it may still be stored: {exc}") from None
        if current is not None:
            forget_secret(current.decode("utf-8", "replace"))
        _trace("delete_secret", "a secret was removed from the Keychain")
        return
    cleared = _secret_tool(["clear", "application", _KEYRING_APP, _NAMED_SECRET_ATTR, name])
    if cleared.returncode != 0:
        again = _secret_tool(["lookup", "application", _KEYRING_APP, _NAMED_SECRET_ATTR, name])
        if again.returncode == 0 and again.stdout.strip():
            raise YTMusicWrapperError("The keyring did not delete the secret; it is still stored.")
        if again.returncode != 0:
            error = _keyring_unavailable("The secret may still be stored.")
            if error is not None:
                raise error
    if current is not None:
        forget_secret(current.decode("utf-8", "replace"))
    _trace("delete_secret", "a secret was removed from the keyring")
