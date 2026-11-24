"""ytmusic_cli/macos.py: what the tool does differently on a Mac (14.1.3_Mac).

Everything Mac-only is in this one file, so the rest of the code reads the
same on Linux and a Mac, and a Linux reader can skip it. Each function is
safe to call on Linux too: it answers "not here" (None, False, []) instead
of failing, so callers never need their own platform checks for it.

WHAT A MAC NEEDS INSTEAD OF A LINUX PART
    Linux                          Mac (this file)
    $XDG_RUNTIME_DIR (in memory)   user_temp_dir(): macOS's private per-user
                                   temp folder ($TMPDIR, /var/folders/../T),
                                   0700 and wiped at reboot, but on disk;
                                   filevault_on() says whether that disk is
                                   encrypted
    secret-tool (desktop keyring)  keychain_store/lookup/delete(): the macOS
                                   Keychain, through the keyring library,
                                   which must really be the Keychain
    browsers in /usr/bin, root's   browser_apps() + app_signature_ok(): apps
                                   in /Applications, trusted when macOS
                                   confirms their maker's signature
                                   (codesign) and Gatekeeper accepts them (spctl)
    notify-send                    desktop_notice(): macOS notifications,
                                   with the text passed as data, never as
                                   AppleScript code
    /proc (orphan reaper)          the psutil library (mpv_cleanup.py)

SAFETY RULES KEPT HERE
    - Apple's own tools (codesign, spctl, fdesetup, osascript) are run only
      from their fixed system paths and only when root owns them and nobody
      else can change them (_system_tool); never through PATH.
    - Every tool runs with a fixed argument list (no shell), a timeout, and
      text from outside only ever as a separate argument.
    - The Keychain is used only when keyring's active backend IS the macOS
      Keychain: a plain-text "keyring" some other library installed is
      refused (keychain_backend_ok).

COOKIE PROFILE SECURITY (14.4.0)
    Imported `cookies.txt` profiles use AES-GCM in private `.enc` files. A
    random profile key is wrapped by the shared AES-256 GPG password and that
    ciphertext is stored in the macOS Keychain. Browser-login ciphertext is
    stored there too. Decrypted temporary copies are private and removed when the
    command or player session ends. The app asks for the password once per
    GUI session; it does not save it to disk. Older `.txt` profiles remain
    plaintext until the user re-imports them and removes the old files.

WHO IS ON THE OTHER END OF A SOCKET (14.2.2; fix 7 of the 14.2.1 audit)
    hardening._peer_credentials_ok() asks Linux (SO_PEERCRED) which account
    runs the program on the other end of the mpv and downloader sockets, and
    refuses any other account. macOS has no SO_PEERCRED; it has
    LOCAL_PEERCRED, read here by peer_uid(). It is brought in in three
    stages, because the Mac version has not yet run on a real Mac and a
    wrong reading would cut it off from its own player:

      1. report  (done)  tests/test_14_macos.py, section 9, asks macOS on a
                         real Mac and checks the answer is your own account.
      2. shadow  (now)   on a Mac, _peer_credentials_ok() asks peer_uid()
                         but still allows the connection: another account
                         on the other end is WARNED about (once per run);
                         no answer is a trace line (YTMUSIC_TRACE=1).
      3. enforce (next)  once section 9 has passed on a real Mac: refuse
                         when peer_uid() is not your account, as on Linux.
                         The change is one line in _peer_credentials_ok().

    Until stage 3, what protects a Mac: the sockets are in the private temp
    folder (0700, user_temp_dir), and the side that connects checks that
    the socket file is yours (S_ISSOCK, st_uid).

    What macOS provides (<sys/un.h>, <sys/ucred.h>):
        SOL_LOCAL = 0, LOCAL_PEERCRED = 0x001     (Python names neither)
        struct xucred {                            76 bytes
            u_int  cr_version;     offset 0   must be XUCRED_VERSION (0)
            uid_t  cr_uid;         offset 4   the account to compare with os.getuid()
            short  cr_ngroups;     offset 8   (+2 bytes padding)
            gid_t  cr_groups[16];  offset 12  (not needed)
        };

This module imports only from constants.py, so every other module may use it.
"""

import functools
import os
import socket
import stat
import struct
import subprocess
import sys
from pathlib import Path
from typing import Optional

from .constants import YTMusicWrapperError

IS_MAC = sys.platform == "darwin"

# The Keychain entry's "service" (like secret-tool's "application" attribute).
KEYCHAIN_SERVICE = "ytmusic-cli"
# macOS socket paths are limited to 104 bytes (Linux: 108). A temp folder
# longer than this leaves too little room for ".../ytmusic-cli/mpv/ytm-XXXXXXXX/mpv.sock".
_MAX_TEMP_DIR_LEN = 60

# LOCAL_PEERCRED (see "WHO IS ON THE OTHER END OF A SOCKET" above).
SOL_LOCAL = 0
LOCAL_PEERCRED = 0x001
_XUCRED_SIZE = 76           # sizeof(struct xucred)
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
    change. Called by: app_signature_ok(), filevault_on(), desktop_notice().
    """
    try:
        st = os.stat(path)
    except OSError:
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
    Called by: _private_state_dir() (hardening), _private_runtime_dir()
    (secret_files), _unlocked_dir() (keyring_logins).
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
    Called by: _unlocked_dir() (keyring_logins), for its warning.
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
    plain file, so the active backend's module is checked by name.
    Called by: keychain_store(), keychain_lookup(), keychain_delete().
    """
    try:
        import keyring
    except ImportError:
        return False, ("Saved logins on a Mac need the keyring library (the Keychain). Install "
                       "it in your .venv: pip install keyring  (see requirements.in)")
    backend = keyring.get_keyring()
    module = type(backend).__module__
    if not module.startswith("keyring.backends.macOS"):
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


def keychain_store(name: str, sealed: bytes) -> None:
    """Save a login's ENCRYPTED text (gpg's armored output) in the Keychain.

    Raises YTMusicWrapperError if the Keychain refuses (for example, locked).
    Called by: _keyring_store() (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError
    try:
        keyring.set_password(KEYCHAIN_SERVICE, f"login:{name}",           # type: ignore[attr-defined]
                             sealed.decode("ascii"))
    except (KeyringError, UnicodeDecodeError) as exc:
        raise YTMusicWrapperError(f"The Keychain did not take the login: {type(exc).__name__}; "
                                  "nothing was saved.") from None


def keychain_lookup(name: str) -> Optional[bytes]:
    """A login's encrypted text from the Keychain, or None if there is none.

    macOS may ask you to allow access (the first time, or after Python was
    updated). Called by: _keyring_lookup() (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError
    try:
        value = keyring.get_password(KEYCHAIN_SERVICE, f"login:{name}")    # type: ignore[attr-defined]
    except KeyringError as exc:
        raise YTMusicWrapperError(f"The Keychain could not be read: {type(exc).__name__} "
                                  "(is it locked, or was access denied?).") from None
    return value.encode("ascii", "replace") if isinstance(value, str) else None


def keychain_delete(name: str) -> bool:
    """Remove a login from the Keychain. True if one was removed, False if there was none.

    Called by: _keyring_delete() (keyring_logins).
    """
    keyring = _keychain()
    from keyring.errors import KeyringError, PasswordDeleteError
    try:
        keyring.delete_password(KEYCHAIN_SERVICE, f"login:{name}")         # type: ignore[attr-defined]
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
    Called by: _browser_candidates() (signin).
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

    Called by: app_signature_ok(), _program_trust() (signin).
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
    Otherwise (False, why). It is NOT remembered: it runs when the browsers
    are listed and again right before the chosen one starts, so an app
    changed in between is caught (a deep check takes a few seconds).
    Called by: _program_trust() (signin).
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
    Called by: hardening._peer_credentials_ok() (on a Mac); test_14_macos.py.
    """
    try:
        data = sock.getsockopt(SOL_LOCAL, LOCAL_PEERCRED, _XUCRED_SIZE)
    except (OSError, ValueError, TypeError):
        return None
    return parse_xucred(data)
