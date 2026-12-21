"""ytmusic_cli/macos.py: what the tool does differently on a Mac (14.1.3_Mac).

Overview: Beginner Guide, chapter "ytmusic_cli/macos.py".
"""

import functools
import os
import socket
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .constants import YTMusicWrapperError, _check_libraries_for

IS_MAC = sys.platform == "darwin"

# The Keychain entry's "service" (like secret-tool's "application" attribute).
KEYCHAIN_SERVICE = "ytmusic-cli"
# Longest wait for one Keychain answer: time enough to read and answer macOS's
# "allow access" window, short enough that a stuck Keychain cannot hang the tool.
_KEYCHAIN_TIMEOUT = 100.0
# After a timeout: wait this long, then check whether the change happened anyway
# (the Keychain may answer late, or the change may have been made). Each check is
# bounded too. After _KEYCHAIN_ATTEMPTS timeouts the tool stops and prints a box.
_KEYCHAIN_RECHECK_WAIT = 5.0
_KEYCHAIN_RECHECK_TIMEOUT = 15.0
_KEYCHAIN_ATTEMPTS = 3
# macOS socket paths are limited to 104 bytes (Linux: 108). A temp folder
# longer than this leaves too little room for ".../ytmusic-cli/mpv/ytm-XXXXXXXX/mpv.sock".
_MAX_TEMP_DIR_LEN = 60

# LOCAL_PEERCRED: who is on the other end of a local socket (peer_uid). hardening._mac_peer_check refuses
# another account; when macOS gives no answer it refuses the connection (a 0700 folder is not enough on its own).
SOL_LOCAL = 0
LOCAL_PEERCRED = 0x001
_XUCRED_SIZE = 76
_XUCRED_VERSION = 0         # the only layout macOS has used

# Apple's tools, at their fixed paths (they are part of macOS).
_CODESIGN = "/usr/bin/codesign"
_SPCTL = "/usr/sbin/spctl"
_FDESETUP = "/usr/bin/fdesetup"
_OSASCRIPT = "/usr/bin/osascript"

# Sign-in browsers on a Mac: the Linux program name (signin._SIGNIN_BROWSERS)
# -> (the app's folder name, the program inside Contents/MacOS).
_BROWSER_APPS = {
    "firefox": ("Firefox.app", "firefox"),
    "mullvad-browser": ("Mullvad Browser.app", "firefox"),
    "chromium": ("Chromium.app", "Chromium"),
    "brave-browser": ("Brave Browser.app", "Brave Browser"),
    "vivaldi": ("Vivaldi.app", "Vivaldi"),
    "microsoft-edge": ("Microsoft Edge.app", "Microsoft Edge"),
    "opera": ("Opera.app", "Opera"),
    "google-chrome": ("Google Chrome.app", "Google Chrome"),
}


def _system_tool(path: str) -> Optional[str]:
    """`path` if it is one of macOS's own tools we may run, else None.

    It must be a regular file owned by root that no other account can
    change. If `path` is a link, the link itself must be root's too, so a link
    another account made cannot point us at a program of its choosing.
    Called by: app_signature_ok(), filevault_on(), desktop_notice().
    """
    try:
        made_by = os.lstat(path)
        st = os.stat(path)
    except OSError:
        return None
    if stat.S_ISLNK(made_by.st_mode) and made_by.st_uid != 0:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
        return None
    return path


def _run(arguments: list[str], timeout: float) -> Optional[subprocess.CompletedProcess]:
    """Run a fixed argument list (no shell); None if it could not run or took too long.

    Called by: app_signature_ok(), filevault_on(), desktop_notice().
    """
    try:
        return subprocess.run(arguments, capture_output=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None


# ---- the private temp folder ------------------------------------------------

def user_temp_dir() -> Optional[Path]:
    """macOS's private per-user temp folder, or None (not a Mac, or not safe).

    macOS gives each user a folder under /var/folders that only that user
    can open (0700) and that is emptied at reboot; its path is in $TMPDIR.
    It is accepted only if it is an absolute path to a real folder owned by
    you with no access for anyone else, and short enough for socket paths.
    A $TMPDIR pointing anywhere else fails those checks and is not used.
    Called by: _private_state_dir() and _private_ram_dir() (hardening), _private_runtime_dir()
    (secret_files), _unlocked_dir(), _write_owner_list() and _existing_unlocked_dirs() (keyring_logins),
    _keep_self_test() (cookies_command).
    """
    if not IS_MAC:
        return None
    raw = os.environ.get("TMPDIR", "")
    if not raw.startswith("/"):
        return None
    try:
        resolved = Path(raw).resolve(strict=True)
        st = resolved.stat()
    except (OSError, RuntimeError):
        return None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        return None
    if len(str(resolved)) > _MAX_TEMP_DIR_LEN:
        return None
    return resolved


@functools.lru_cache(maxsize=1)
def filevault_on() -> Optional[bool]:
    """True if FileVault encrypts this Mac's disk, False if not, None if unknown.

    Asked once per run (`fdesetup status` needs no admin rights).
    Called by: _warn_disk_not_encrypted() (cookie_files), for its warning.
    """
    tool = _system_tool(_FDESETUP) if IS_MAC else None
    if tool is None:
        return None
    done = _run([tool, "status"], timeout=10)
    if done is None or done.returncode != 0:
        return None
    text = done.stdout.decode("utf-8", "replace")
    if "FileVault is On" in text:
        return True
    if "FileVault is Off" in text:
        return False
    return None


# ---- the Keychain ---------------------------------------------------------------

def keychain_backend_ok() -> tuple[bool, str]:
    """(True, "") if the keyring library is installed and really uses the macOS Keychain.

    Otherwise (False, what to do). keyring picks the "best" backend it can
    find; another installed library could add one that keeps passwords in a
    plain file, so the active backend's module is checked by its exact name.
    Called by: _keychain(), keyring_logins._require_keyring_tools().
    """
    try:
        _check_libraries_for("keyring")
    except YTMusicWrapperError as exc:
        return False, str(exc)
    try:
        import keyring
    except ImportError:
        return False, ("Saved logins on a Mac need the keyring library (the Keychain). Install "
                       "it in your .venv: pip install keyring  (see requirements.in)")
    backend = keyring.get_keyring()
    module = type(backend).__module__
    if module != "keyring.backends.macOS":
        return False, (f"keyring would use '{type(backend).__name__}' ({module}), not the macOS "
                       "Keychain; refusing to store a login there. Remove the library that "
                       "adds it, or set PYTHON_KEYRING_BACKEND=keyring.backends.macOS.Keyring")
    return True, ""


def _keychain() -> "object":
    """The keyring module, once keychain_backend_ok() agrees; else YTMusicWrapperError.

    Called by: keychain_store(), keychain_lookup(), keychain_delete().
    """
    ok, why = keychain_backend_ok()
    if not ok:
        raise YTMusicWrapperError(why)
    import keyring
    return keyring


def _start_helper(action: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    """Run `action` on a daemon helper thread; return the thread and the dict its answer lands in.

    The helper is a daemon, so a call that never answers cannot keep the tool
    from exiting. Called by: _bounded_call(), _keychain_call().
    """
    outcome: dict[str, Any] = {}

    def run() -> None:
        """The call itself; its result or its exception is handed back through `outcome`.

        Called by: the helper thread that _start_helper() starts (it is the thread's target).
        """
        try:
            outcome["value"] = action()
        except BaseException as exc:     # noqa: BLE001 - re-raised in the caller's thread
            outcome["error"] = exc

    helper = threading.Thread(target=run, name="keychain-call", daemon=True)
    helper.start()
    return helper, outcome


def _bounded_call(action: Callable[[], Any], limit: float) -> tuple[bool, Any]:
    """Run `action` for at most `limit` seconds. Return (answered, value); re-raise its own errors.

    Called by: _keychain_call() (the recheck).
    """
    helper, outcome = _start_helper(action)
    helper.join(limit)
    if helper.is_alive():
        return False, None
    if "error" in outcome:
        raise outcome["error"]
    return True, outcome.get("value")


def _failure_box(lines: list[str]) -> str:
    """Print a boxed failure window to stderr (the user cannot miss it) and return its text.
    Called by: _keychain_call().
    """
    width = max(len(line) for line in lines) + 4
    rows = ["+" + "-" * width + "+"]
    rows += [f"|  {line.ljust(width - 2)}|" for line in lines]
    rows.append("+" + "-" * width + "+")
    text = "\n".join(rows)
    print(text, file=sys.stderr)
    return text


def _keychain_call(action: Callable[[], Any], doing: str,
                   verify: Optional[Callable[[], bool]] = None) -> Any:
    """Run one Keychain call with a time limit and a bounded recheck; return its result or raise.

    The call runs on a helper thread (keyring talks to macOS inside this
    process, so it cannot be given a timeout itself). If no answer comes
    within _KEYCHAIN_TIMEOUT: wait _KEYCHAIN_RECHECK_WAIT seconds, take a late
    answer if one came, else ask `verify()` (True = the change is already in
    place, so the call is done). Otherwise try again, up to _KEYCHAIN_ATTEMPTS
    times. After the last try, a boxed failure is printed and
    YTMusicWrapperError is raised. `doing` says what was being done.
    Called by: keychain_store(), keychain_lookup(), keychain_delete().
    """
    for attempt in range(1, _KEYCHAIN_ATTEMPTS + 1):
        helper, outcome = _start_helper(action)
        helper.join(_KEYCHAIN_TIMEOUT)
        if not helper.is_alive():
            if "error" in outcome:
                raise outcome["error"]
            return outcome.get("value")
        time.sleep(_KEYCHAIN_RECHECK_WAIT)
        if not helper.is_alive():                       # a late answer is the real answer
            if "error" in outcome:
                raise outcome["error"]
            return outcome.get("value")
        if verify is not None:
            answered, done = _bounded_call(verify, _KEYCHAIN_RECHECK_TIMEOUT)
            if answered and done:
                print(f"  The Keychain did not answer while {doing}, but the change is in place.",
                      file=sys.stderr)
                return None
        print(f"  The Keychain did not answer while {doing} (try {attempt} of {_KEYCHAIN_ATTEMPTS}).",
              file=sys.stderr)
    _failure_box([
        f"KEYCHAIN FAILED while {doing}.",
        f"No answer after {_KEYCHAIN_ATTEMPTS} tries of {_KEYCHAIN_TIMEOUT:.0f} s each.",
        "If a Keychain window is waiting (for example \"allow access\"), answer it.",
        "Nothing was changed by this tool after the last try. Run the command again.",
    ])
    raise YTMusicWrapperError(f"The Keychain did not answer while {doing}, after {_KEYCHAIN_ATTEMPTS} "
                              "tries. Details are in the box above; nothing was changed.")


def keychain_store(name: str, sealed: bytes) -> None:
    """Save a login's ENCRYPTED text (gpg's armored output) in the Keychain.

    Raises YTMusicWrapperError if the Keychain refuses (for example, locked)
    or does not answer in time (_keychain_call).
    Called by: _keyring_store(), _seal_cookie_profile() and save_secret() (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError
    try:
        text = sealed.decode("ascii")
        _keychain_call(lambda: keyring.set_password(KEYCHAIN_SERVICE, f"login:{name}",  # type: ignore[attr-defined]
                                                    text), "saving the login",
                       verify=lambda: _stored_text(keyring, name) == text)
    except (KeyringError, UnicodeDecodeError) as exc:
        raise YTMusicWrapperError(f"The Keychain did not take the login: {type(exc).__name__}; "
                                  "nothing was saved.") from None


def _stored_text(keyring: Any, name: str) -> Optional[str]:
    """The Keychain's text for a login name, read without the recheck (used by the verify steps).
    Called by: keychain_delete(), keychain_store().
    """
    return keyring.get_password(KEYCHAIN_SERVICE, f"login:{name}")  # type: ignore[attr-defined]


def keychain_lookup(name: str) -> Optional[bytes]:
    """A login's encrypted text from the Keychain, or None if there is none.

    macOS may ask you to allow access (the first time, or after Python was
    updated); an unanswered request stops after _KEYCHAIN_TIMEOUT (_keychain_call).
    Called by: _keyring_lookup(), _open_cookie_profile() and load_secret() (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError
    try:
        value = _keychain_call(lambda: keyring.get_password(KEYCHAIN_SERVICE,  # type: ignore[attr-defined]
                                                            f"login:{name}"), "reading the login")
    except KeyringError as exc:
        raise YTMusicWrapperError(f"The Keychain could not be read: {type(exc).__name__} "
                                  "(is it locked, or was access denied?).") from None
    return value.encode("ascii", "replace") if isinstance(value, str) else None


def keychain_delete(name: str) -> bool:
    """Remove a login from the Keychain. True if the login is gone afterwards, False if the Keychain had none.

    After a Keychain timeout the result comes from a recheck (_keychain_call):
    True then means only "the login is not in the Keychain now", because the
    recheck cannot tell whether this call removed it or it was already gone.
    Raises YTMusicWrapperError if the Keychain refuses or does not answer in
    time (_keychain_call). Called by: _keyring_delete(), _discard_cookie_profile_key() and delete_secret()
    (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError, PasswordDeleteError
    try:
        _keychain_call(lambda: keyring.delete_password(KEYCHAIN_SERVICE,  # type: ignore[attr-defined]
                                                       f"login:{name}"), "deleting the login",
                       verify=lambda: _stored_text(keyring, name) is None)
    except PasswordDeleteError:
        return False
    except KeyringError as exc:
        raise YTMusicWrapperError(f"The Keychain could not delete the login: "
                                  f"{type(exc).__name__}.") from None
    return True


# ---- sign-in browsers --------------------------------------------------------

def browser_apps(program: str) -> list[str]:
    """Where a sign-in browser's program would be on a Mac (it may not exist).

    /Applications first, then your own ~/Applications.
    `program` is the Linux name from signin._SIGNIN_BROWSERS.
    Called by: signin._signin_browser_scan().
    """
    if not IS_MAC or program not in _BROWSER_APPS:
        return []
    app, inner = _BROWSER_APPS[program]
    folders = [Path("/Applications")]
    try:
        folders.append(Path.home() / "Applications")
    except RuntimeError:
        pass
    return [str(folder / app / "Contents" / "MacOS" / inner) for folder in folders]


def app_bundle(program: str) -> Optional[Path]:
    """The .app folder that `program` is inside (…/X.app/Contents/MacOS/x), or None.

    Called by: app_signature_ok(), signin._mac_app_trust(), signin._program_trust(), signin._run_signin_browser(),
    signin._signin_browser_scan().
    """
    path = Path(program)
    if len(path.parts) >= 4 and path.parent.name == "MacOS" and path.parent.parent.name == "Contents" \
            and path.parent.parent.parent.suffix == ".app":
        return path.parent.parent.parent
    return None


def app_signature_ok(program: str) -> tuple[bool, str]:
    """(True, "") if macOS confirms the app around `program` is signed and unmodified.

    Two of Apple's checks must both pass:
      codesign --verify --deep --strict APP   every file is exactly as its
                                              maker signed it
      spctl --assess --type execute APP       Gatekeeper accepts it (signed
                                              by a known developer, notarized)
    Otherwise (False, why). It is NOT remembered: it runs right before the
    chosen browser starts, every time (a deep check takes seconds, and can
    take a minute). The two run one after the other: side by side they were
    measured to take as long as both, and to push spctl toward its timeout.
    Called by: signin._mac_app_trust().
    """
    if not IS_MAC:
        return False, "not a Mac"
    bundle = app_bundle(program)
    if bundle is None:
        return False, "not inside an .app"
    # The path goes to Apple's tools as one argument; it is absolute (starts
    # with "/"), so it can never be read as an option.
    if not str(bundle).startswith("/"):
        return False, "not an absolute path"
    codesign, spctl = _system_tool(_CODESIGN), _system_tool(_SPCTL)
    if codesign is None or spctl is None:
        return False, "Apple's codesign/spctl tools were not found where macOS keeps them"
    verified = _run([codesign, "--verify", "--deep", "--strict", str(bundle)], timeout=60)
    if verified is None or verified.returncode != 0:
        return False, "its code signature does not verify (modified, or not signed)"
    assessed = _run([spctl, "--assess", "--type", "execute", str(bundle)], timeout=60)
    if assessed is None or assessed.returncode != 0:
        return False, "Gatekeeper does not accept it (not from an identified, notarized developer)"
    return True, ""


# ---- notifications -------------------------------------------------------------

# The AppleScript is fixed; the title and text reach it only as `argv` items,
# so nothing in a song title can become AppleScript code.
_NOTICE_SCRIPT = ("on run argv", "display notification (item 2 of argv) with title (item 1 of argv)",
                  "end run")


def desktop_notice(title: str, text: str) -> bool:
    """Show a macOS notification. True if osascript ran and succeeded.

    Called by: _desktop_notice() (downloader_client).
    """
    tool = _system_tool(_OSASCRIPT) if IS_MAC else None
    if tool is None:
        return False
    arguments = [tool]
    for line in _NOTICE_SCRIPT:
        arguments += ["-e", line]
    # osascript reads a leading "-" as an option, so the texts never start
    # with one; they stay separate arguments, never part of the script.
    done = _run(arguments + [title[:200].lstrip("-") or "ytmusic-cli",
                             text[:500].lstrip("-") or "(no text)"], timeout=10)
    return done is not None and done.returncode == 0


def parse_xucred(data: object) -> Optional[int]:
    """The uid in a struct xucred as macOS returns it; None if it is not one.

    Only the first 8 bytes are read: cr_version (must be 0, the one layout
    macOS has) and cr_uid, both 32-bit in the machine's own byte order.
    Anything shorter, or another version, gives None ("macOS did not say")
    rather than a guess. Example: struct.pack("=II", 0, 501) -> 501.
    Called by: peer_uid(); tests/test_14_macos.py.
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 8:
        return None
    version, uid = struct.unpack_from("=II", data)
    return uid if version == _XUCRED_VERSION else None


def peer_uid(sock: socket.socket) -> Optional[int]:
    """The account (uid) of the program on the other end of a local socket; None if macOS does not say.

    Asks macOS with getsockopt(SOL_LOCAL, LOCAL_PEERCRED). On Linux those
    numbers mean something else, which fails or gives no xucred, so this
    answers None there; Linux uses SO_PEERCRED instead.
    Called by: hardening._mac_peer_check().
    """
    try:
        data = sock.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, _XUCRED_SIZE)
    except (OSError, ValueError, TypeError):
        return None
    return parse_xucred(data)
