"""ytmusic_cli/signin.py: signing in with a browser, and choosing the login for a command (section 5c-2).

Overview: Beginner Guide, chapter "ytmusic_cli/signin.py".
"""


import argparse
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from .constants import (
    _BROWSERS, _COOKIE_CONTEXTS, _COOKIE_DOMAINS, _COOKIE_MAX_BYTES, _others_can_write, PROG,
    UntrustedProgramError, YTMusicWrapperError,
)
from .ui import get_ui
from .hardening import _clamp_text, _ensure_private_dir, _read_small_file, _trace
from . import macos
from .cookie_files import (
    _sweep_cookie_copies, _atomic_write_private, _check_cookie_text, _cookie_default, _cookie_defaults,
    _cookie_folder, _cookie_question, _keyring_names, _KEYRING_PREFIX, _list_profiles,
    _load_cookie_config, _login_kind, _parse_cookie_source, _save_cookie_config,
    _store_cookie_default,
)
from .keyring_logins import (
    _delete_keyring_login, _forget_kept_passwords, _ONCE_NAME, _save_keyring_login,
    _take_once_login, _unlock_keyring_login, _unlocked_dir, _write_unlocked,
)


_SIGNIN_TIMEOUT = 1200.0             # seconds the sign-in window may stay open


_SIGNIN_COOKIES = ("SAPISID", "__Secure-3PSID")


# Where the sign-in window opens: Google's sign-in, which then signs in to
# YouTube and goes on to YouTube Music (what YouTube's own button does).
_SIGNIN_URL = "https://accounts.google.com/ServiceLogin?" + urlencode({
    "service": "youtube",
    "continue": "https://www.youtube.com/signin?" + urlencode(
        {"action_handle_signin": "true", "next": "https://music.youtube.com/"}),
})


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


_MAX_LINK_HOPS = 40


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
    On a Mac (14.1.3_Mac), a browser inside an .app is judged by Apple's
    signature checks instead (_mac_app_trust): /Applications is writable by
    every admin and apps there are usually yours, so ownership says little.
    Called by: _signin_browser_scan(), _check_browser_program(), itself (interpreters), note_editors._find()
    and note_editors.open_in_editor() (the text editors).
    """
    if macos.IS_MAC and _depth == 0 and macos.app_bundle(os.path.abspath(path)) is not None:
        return _mac_app_trust(os.path.abspath(path))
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


def _mac_app_refusal(program: str) -> str:
    """Why a Mac browser program is refused whatever its signature says, or "" (cheap: one stat).

    Called by: _mac_app_trust(), _signin_browser_scan().
    """
    try:
        st = os.stat(program)
    except OSError as exc:
        return f"{program}: {exc.strerror or exc}"
    if not stat.S_ISREG(st.st_mode) or not os.access(program, os.X_OK):
        return f"{program} is not a program"
    if st.st_uid not in (0, os.getuid()):
        return f"{program} is owned by another account (uid {st.st_uid})"
    return ""


def _mac_app_trust(program: str) -> tuple[str, str]:
    """A Mac browser app: ("root", "") when Apple's checks pass, else ("user", why). 14.1.3_Mac.

    "root" here means "as trusted as a root-owned program": macOS confirms
    every file of the app is exactly as its maker signed it (codesign) and
    Gatekeeper accepts that maker (spctl). An app that fails is treated like
    a program owned by you: offered only with `cookies user-browsers on`,
    with the warning every time. A program that is not a regular,
    executable file, or not yours or root's, is refused outright.
    The check runs again right before the browser starts (_check_browser_program).
    Called by: _program_trust().
    """
    refused = _mac_app_refusal(program)
    if refused:
        return ("no", refused)
    ok, why = macos.app_signature_ok(program)
    if ok:
        return ("root", "")
    return ("user", f"{macos.app_bundle(program)}: {why}")


def _user_browsers_allowed() -> bool:
    """True if `cookies user-browsers on` is set (off by default).

    Only the exact JSON value true counts, so a damaged setting stays off.
    Called by: _signin_browser_scan(), _check_browser_program(),
    cookies_command._cookies_user_browsers(), cookies_command._cookies_status_lines(),
    services.login_settings().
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
    Called by: _choose_signin_browser().
    """
    allow_user = _user_browsers_allowed()
    found: list[tuple[str, str, str, bool]] = []
    skipped: list[tuple[str, str]] = []
    for name, label, programs, chromium in _SIGNIN_BROWSERS:
        base_label = label.split(" (")[0]
        by_kind: dict[str, tuple[str, str]] = {}
        seen: set[str] = set()
        for program in programs:
            candidates = [f"/usr/bin/{program}", f"/snap/bin/{program}", *macos.browser_apps(program)]
            on_path = shutil.which(program)
            if on_path:
                candidates.append(on_path)
            for candidate in candidates:
                real = os.path.realpath(candidate)
                if real in seen or not os.path.exists(candidate):
                    continue
                seen.add(real)
                # A Mac app: only the cheap checks here, so the menu opens at once. Apple's signature
                # checks run on the one you pick, right before it starts (_check_browser_program).
                unchecked = macos.IS_MAC and macos.app_bundle(os.path.abspath(candidate)) is not None
                if unchecked:
                    why = _mac_app_refusal(os.path.abspath(candidate))
                    level = "no" if why else "root"
                else:
                    level, why = _program_trust(candidate)
                if level == "no" or (level == "user" and not allow_user):
                    hint = (f" (allow programs owned by you with: {PROG} cookies user-browsers on)"
                            if level == "user" else "")
                    skipped.append((f"{base_label} at {candidate}", why + hint))
                    continue
                kind = "snap" if _is_snap_program(candidate) else "package"
                by_kind.setdefault(kind, (candidate, "unchecked" if unchecked else level))
        recommended = "(recommended)" in label
        for kind in ("package", "snap"):
            if kind not in by_kind:
                continue
            program, level = by_kind[kind]
            text = ("snap package" if kind == "snap" else
                    "app, signature checked before it opens" if level == "unchecked"
                    else "installed package")
            if len(by_kind) == 1 and recommended:
                text += ", recommended"
            if level == "user":
                text += ", OWNED BY YOU: see warning"
            found.append((name, f"{base_label} ({text})", program, chromium))
    return found, skipped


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
        get_ui().say(_user_browser_warning(label, why), error=True)
        return
    hint = (f" To allow browsers owned by you (less safe): {PROG} cookies user-browsers on"
            if level == "user" else "")
    raise UntrustedProgramError(f"UNTRUSTED-BROWSER: {label} was not started: {why}.{hint}")


def _browser_launch_env() -> dict[str, str]:
    """The environment a sign-in browser starts with: yours, minus code-loading variables.

    Every LD_* variable (Linux) and DYLD_* variable (the Mac's equivalent,
    14.1.3_Mac) and _UNSAFE_LAUNCH_ENV are removed, and PATH is only
    the _TRUSTED_PATH_DIRS that are root-owned, so a launcher script cannot
    be steered to a program in your home folder.
    Called by: _run_signin_browser(), gdrive_auth._open_in_browser(), note_editors.open_in_editor().
    """
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("LD_", "DYLD_")) and key not in _UNSAFE_LAUNCH_ENV}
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
            "Edge, Opera or Chrome). Install Firefox: "
            + ("download it from mozilla.org (or: brew install --cask firefox)" if macos.IS_MAC
               else "sudo apt install firefox")
        )
    notes = [f"  (not offered, UNTRUSTED-BROWSER) {where}: {why}" for where, why in skipped]
    if any(browser[0] == "chrome" for browser in browsers):
        notes.append(_CHROME_WARNING)
    picked = get_ui().pick(
        "\nWhich installed browser should open the sign-in window?\n"
        "(It opens a NEW, EMPTY profile that is deleted afterwards. "
        "Your normal browser is not touched.)",
        [label for _name, label, _program, _chromium in browsers],
        default=1, notes="\n".join(notes))
    choice = browsers[picked]
    if choice[0] == "chrome":
        get_ui().say("You chose Google Chrome, which is not recommended (see the note above).")
    return choice


def _is_snap_program(program: str) -> bool:
    """True if `program` runs a snap package (Ubuntu's /usr/bin/firefox is a launcher for one).

    Checks the path itself, where it really points, and for a small text
    launcher script whether it hands over to snap. Reads at most 8 KB.
    Called by: _signin_profile_base(), _signin_browser_scan().
    """
    if program.startswith("/snap/") or os.path.realpath(program) in ("/usr/bin/snap", "/snap/bin/snap"):
        return True
    real = os.path.realpath(program)
    try:
        if os.path.getsize(real) > 8192:
            return False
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
    Called by: _run_signin_browser(), _all_signin_profile_bases().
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
        command = [program, "--no-remote", "--new-instance", "--profile", str(profile), _SIGNIN_URL]
    if macos.IS_MAC and macos.app_bundle(program) is not None:
        get_ui().say(f"\nChecking {label.split(' (')[0]}'s signature (a few seconds) ...")
    _check_browser_program(program, label)
    get_ui().say(f"\nOpening {label.split(' (')[0]} ...")
    get_ui().say("  1. Sign in with the account for this tool (a throwaway account is best).")
    get_ui().say("  2. Wait until YouTube Music shows your account picture (top right).")
    get_ui().say("  3. Quit the browser (Cmd+Q; closing the window is not enough on a Mac). "
                 "The tool then continues by itself." if macos.IS_MAC else
                 "  3. Close the browser window. The tool then continues by itself.")
    _trace("_run_signin_browser", f"sign-in window opened ({name})")
    proc: Optional[subprocess.Popen] = None
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, env=_browser_launch_env(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _preload_cookie_reader()
        proc.wait(timeout=_SIGNIN_TIMEOUT)
        _trace("_run_signin_browser", "the sign-in window was closed")
        if not _profile_has_data(profile):
            # The launcher returned without the browser using our profile. Report
            # that plainly instead of a misleading "cookies could not be read".
            raise YTMusicWrapperError(
                f"{label.split(' (')[0]} exited without opening the sign-in profile. A copy "
                "of it was probably already running and did not take the new window (for "
                f"example, one that is not responding). Close every {name} window, check "
                f"with: pgrep {'-l' if macos.IS_MAC else '-a'} {name}   then try again.")
        return _extract_signin_cookies(name, profile, chromium)
    except subprocess.TimeoutExpired:
        raise YTMusicWrapperError("The sign-in window was open for 20 minutes; cancelled.") from None
    except OSError as exc:
        raise YTMusicWrapperError(f"The browser could not be started: {exc.strerror or exc}") from None
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)            # SIGKILL cannot be refused; this only reaps it
                except subprocess.TimeoutExpired:
                    _trace("_run_signin_browser", "the browser did not exit after SIGKILL; left to the system")
        shutil.rmtree(profile, ignore_errors=True)


def _preload_cookie_reader() -> None:
    """Load yt-dlp's cookie reader in the background while you sign in (Linux 15.4.5, Mac 15.4.6).

    Loading it takes about a fifth of a second (most of yt-dlp comes with it), which was spent after you
    closed the window; the window is open far longer. Only the import moves: _extract_signin_cookies()
    imports it again (at once when it is loaded) and reports a failure as before. A failure here is traced.
    Called by: _run_signin_browser(), right after the browser starts.
    """
    def load() -> None:
        """Import yt-dlp's cookie reader; trace a failure (the real use reports it)."""
        try:
            import yt_dlp.cookies  # noqa: F401
        except Exception as exc:  # noqa: BLE001 - reported again, properly, by _extract_signin_cookies()
            _trace("_preload_cookie_reader", f"loading yt-dlp's cookie reader failed: {type(exc).__name__}")

    threading.Thread(target=load, name="cookie-reader-preload", daemon=True).start()


def _extract_signin_cookies(name: str, profile: Path, chromium: bool) -> bytes:
    """Read the YouTube/Google cookies of the sign-in profile; return them as cookies.txt bytes.

    Uses yt-dlp's own cookie reader (loaded while the window was open:
    _preload_cookie_reader). Only cookies for _COOKIE_DOMAINS are kept, in
    the Netscape cookies.txt format, then checked like any cookie file. Raises YTMusicWrapperError when no YouTube login is in it (the
    window was closed before signing in). Never prints a cookie value.
    Called by: _run_signin_browser().
    """
    try:
        from yt_dlp.cookies import extract_cookies_from_browser
    except ImportError:
        raise YTMusicWrapperError("yt-dlp is needed to read the sign-in: pip install yt-dlp") from None
    try:
        # yt-dlp turns the keyring NAME into its own enum; its type hints say enum, so Any.
        keyring: Any = "BASICTEXT" if chromium else None
        jar = extract_cookies_from_browser(name, str(profile), keyring=keyring)
    except Exception as exc:  # noqa: BLE001 - yt-dlp's cookie reader raises many types; turned into one clean error
        _trace("_extract_signin_cookies", f"reading the sign-in cookies failed: {type(exc).__name__}")
        raise YTMusicWrapperError(
            f"The sign-in cookies could not be read: {_clamp_text(str(exc), 200)}") from None
    lines = ["# Netscape HTTP Cookie File"]
    signed_in = False
    for cookie in jar:
        domain = str(cookie.domain or "")
        bare = domain.lstrip(".").lower()
        if not any(bare == d or bare.endswith("." + d) for d in _COOKIE_DOMAINS):
            continue
        fields = [domain, "TRUE" if domain.startswith(".") else "FALSE",
                  str(cookie.path or "/"), "TRUE" if cookie.secure else "FALSE",
                  str(int(cookie.expires or 0)), str(cookie.name), str(cookie.value or "")]
        if any(ch in field for field in fields for ch in "\t\r\n"):
            continue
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


def _clear_all_logins() -> list[str]:
    """Delete every login this tool keeps; return a list of what was deleted.

    That is: logins saved in the keyring, saved cookie profiles (`cookies
    import`), opened logins in memory, left-over sign-in profiles, and the
    defaults that pointed at them. Defaults naming a browser (e.g.
    "firefox") stay: your normal browsers' own logins are never touched.
    Every step runs even when an earlier one fails, so one stuck item never
    leaves the rest behind (opened logins are decrypted cookies). A cookie
    profile's file is deleted even if its key cannot be taken out of the
    Keychain (the key alone opens nothing). Anything that could not be
    deleted is then raised as one YTMusicWrapperError that also says what WAS
    deleted. Before, such failures were passed over, and a Keychain error
    stopped the whole clean-up half way.
    Called by: _signin_flow(), _cookies_logout().
    """
    from .keyring_logins import _cookie_profile_key_id, _discard_cookie_profile_key
    removed: list[str] = []
    failed: list[str] = []
    stuck: set[str] = set()          # keyring logins still in the keyring: their defaults must stay
    for name in _keyring_names(_load_cookie_config()):
        try:
            _delete_keyring_login(name)
            removed.append(f"saved login '{name}'")
        except YTMusicWrapperError as exc:
            stuck.add(name)
            failed.append(_clamp_text(str(exc), 300))
    folder = _cookie_folder(create=False)
    for name in _list_profiles(folder):
        path = folder / f"{name}.enc"
        try:
            data = _read_small_file(path, _COOKIE_MAX_BYTES * 2, require_owner=True) or b""
            _discard_cookie_profile_key(name, _cookie_profile_key_id(data))
        except (YTMusicWrapperError, OSError) as exc:
            failed.append(f"the key of cookie profile '{name}' ({_clamp_text(str(exc), 160)})")
        try:
            path.unlink(missing_ok=True)
            removed.append(f"cookie profile '{name}'")
        except OSError as exc:
            failed.append(f"cookie profile '{name}' ({exc.strerror or type(exc).__name__})")
    try:
        opened = [entry for entry in _unlocked_dir().iterdir()
                  if entry.is_file() and not entry.is_symlink()]
    except (YTMusicWrapperError, OSError):
        opened = []
    count = 0
    for entry in opened:
        try:
            entry.unlink(missing_ok=True)
            count += not entry.name.startswith(".owner-")
        except OSError as exc:
            failed.append(f"an opened login ({exc.strerror or type(exc).__name__})")
    if count:
        removed.append(f"{count} opened login(s)")
    leftovers = _sweep_cookie_copies()
    if leftovers:
        removed.append(f"{leftovers} cookie copy file(s) left by a run that was killed")
    for base in _all_signin_profile_bases():
        if base.is_dir() and not base.is_symlink():
            for entry in base.glob("profile-*"):
                shutil.rmtree(entry, ignore_errors=True)
                if entry.exists():
                    failed.append(f"a sign-in browser profile ({entry.name})")
    _forget_kept_passwords()
    cfg = _load_cookie_config()
    # A default is kept when it names a browser (never ours to delete), or a
    # saved login that is still in the keyring: switching that off would hide
    # a login that still exists.
    cfg["defaults"] = {context: value for context, value in _cookie_defaults(cfg).items()
                       if isinstance(value, str) and (
                           value.lower() in _BROWSERS
                           or (value.startswith(_KEYRING_PREFIX) and value[len(_KEYRING_PREFIX):] in stuck))}
    _save_cookie_config(cfg)
    _trace("_clear_all_logins", f"{len(removed)} kind(s) of saved login deleted, {len(failed)} not")
    if failed:
        store = "Keychain" if macos.IS_MAC else "keyring"
        raise YTMusicWrapperError(
            "Deleted: " + (", ".join(removed) if removed else "nothing") + ". NOT deleted: "
            + "; ".join(failed) + f". Fix that (for example, unlock the {store}) and run "
            f"`{PROG} cookies logout --all` again.")
    return removed


def _print_login_commands(name: str) -> None:
    """Show the commands that change or remove a saved login.

    Called by: _signin_flow().
    """
    get_ui().say(f"\nSaved as '{name}' and set as the login for downloads and playback.")
    get_ui().say("Commands for your logins:")
    for command, what in (
        ("cookies status", "which login is used where"),
        ("cookies use none --for both", "stop using a login (it stays saved)"),
        (f"cookies use {_KEYRING_PREFIX}{name} --for both", "use it again (download, mpv or both)"),
        ("cookies login", "sign in again (a fresh login or another account)"),
        (f"cookies logout {name}", "delete this saved login"),
        ("cookies logout --all", "delete every login this tool keeps"),
    ):
        get_ui().say(f"  {PROG} {command:<44} {what}")


def _signin_flow(for_command: bool) -> Optional[str]:
    """Sign in with a browser, then [1] use once, [2] save, or [3] clear everything and sign in again.

    for_command=True: a command is waiting for this login (it was offered
    after a sign-in error); the opened login's path is returned for it.
    for_command=False (`cookies login`): "use once" keeps the login for your
    next download or play command (30 minutes at most); returns None.
    After [3] only [1] and [2] are offered. No answer cancels (YTMusicWrapperError).
    Called by: _offer_signin_after_error(), _cookies_login(), and the window's
    Logins tab (services.login_signin).
    """
    browser = _choose_signin_browser()
    data = _run_signin_browser(browser)
    once = ("for this command only; nothing is kept" if for_command else
            "for your next download or play command, within 30 minutes; nothing is kept")
    options = [f"Use it once ({once})",
               "Save it until you change it (encrypted in your keyring; offered only when YouTube "
               "asks for a sign-in, and asks its password each time it is used)",
               "Clear ALL logins this tool keeps, then sign in again"]
    cleared = False
    while True:
        shown = options[:2] if cleared else options
        choice = get_ui().pick("\nSigned in. What should the tool do with this login?", shown) + 1
        if choice != 3:
            break
        if _cookie_question("Delete every saved login, cookie profile and opened login of "
                            "this tool? [y/N] ").lower() not in ("y", "yes"):
            get_ui().say("Nothing was deleted.")
            continue
        try:
            removed = _clear_all_logins()
            get_ui().say("Deleted: " + (", ".join(removed) if removed else "nothing was saved") + ".")
        except YTMusicWrapperError as exc:
            # Said loudly, then the menu goes on: sign in again, with the rest deleted.
            get_ui().say(f"NOT ALL DELETED: {exc}", error=True)
        get_ui().say("Your normal browsers' own logins were not touched. Now sign in again.")
        cleared = True
        data = _run_signin_browser(browser)
    if choice == 1:
        if for_command:
            return str(_write_unlocked(data))
        _atomic_write_private(_unlocked_dir() / _ONCE_NAME, data)
        get_ui().say("It will be used by your next download or play command (within 30 "
              "minutes), then deleted.")
        return None
    name = _save_keyring_login(data)
    _store_cookie_default(_KEYRING_PREFIX + name, _COOKIE_CONTEXTS)
    _print_login_commands(name)
    return str(_write_unlocked(data)) if for_command else None


def _offer_signin_after_error(context: str, reason: str) -> Optional[str]:
    """YouTube refused with a sign-in error and NO login is saved: offer to sign in now.

        context  "mpv" (playback) or "download"
        reason   why YouTube refused, e.g. "YouTube wants to confirm your age"
    Anonymous first: this used to be asked at the START of a
    download or stream; now only after YouTube actually refuses. Asked only
    when a menu can be shown (get_ui().can_show_menus()) and you have not
    turned it off. Answers: [1] sign in now (_signin_flow), [2] not now,
    [3] never ask again ("ask_signin": false in cookies.json; `cookies
    login` turns it back on). No answer means "not now".
    Returns the opened login for this command, or None.
    Called by: _login_after_sign_in_error() (commands_player).
    """
    cfg = _load_cookie_config()
    if cfg.get("ask_signin", True) is False or not get_ui().can_show_menus():
        return None
    job = "downloads" if context == "download" else "playback"
    choice = get_ui().choose(
        f"{reason[:1].upper()}{reason[1:]}, and no login is saved for {job}.\n"
        "Sign in now? A NEW, EMPTY browser profile opens. Use an account made just for\n"
        "this tool (a throwaway), never your main account.",
        ["Sign in now", "Not now",
         f"No, and do not ask again (sign in later with: {PROG} cookies login)"],
        on_no_answer="not signing in")
    if choice == 0:
        return _signin_flow(for_command=True)
    if choice == 2:
        cfg["ask_signin"] = False
        _save_cookie_config(cfg)
        get_ui().say(f"OK. Sign in any time with: {PROG} cookies login")
    return None


def _saved_login(context: str) -> Optional[str]:
    """Your saved login for "download" or "mpv" (cookies use / choose / login), or None.

    The text as stored ("keyring:NAME", a browser, a profile or a file); it
    is NOT opened here, so no password is asked. "none" counts as no login.
    Since a saved login is not used up front: downloads and streams
    start anonymously, and this login is offered only after YouTube asks
    for a sign-in (see _open_login and its callers).
    Called by: commands_album._album_login(), commands_download._login_offered(),
    commands_player._login_after_sign_in_error(), download._download_one().
    """
    text = _cookie_default(context)
    if not text:
        return None
    try:
        kind, _value = _parse_cookie_source(text)
    except YTMusicWrapperError:
        return text
    return None if kind == "off" else text


def _open_login(text: str) -> str:
    """Make a login ready to hand over: a saved keyring login is opened (asks its password).

    Returns the opened copy's path for "keyring:NAME" (deleted when the
    program ends, or earlier by _delete_unlocked_copies()); any other
    source (browser, profile, file) is returned unchanged.
    Raises YTMusicWrapperError when the login cannot be opened (wrong
    password three times, no keyring, ...).
    Called by: _resolve_login(), commands_player._login_after_sign_in_error(),
    login_errors._fallback_login(), commands_download._send_answer(), _ytmusic_login_headers().
    """
    if text.lower().startswith(_KEYRING_PREFIX):
        _kind, name = _parse_cookie_source(text)
        return str(_unlock_keyring_login(name))
    return text


def _resolve_login(context: str, explicit: Optional[str]) -> Optional[str]:
    """The login a command uses FROM THE START: a browser name, a cookie file path, or None.

        context    "download" or "mpv"
        explicit   a login named for this command (--cookies), or None

    Order: `explicit`, then a "use once" sign-in (both are choices you made
    for this command). Your saved login is NOT used here: it waits until
    YouTube asks for a sign-in. Nothing is asked here: with no
    login at all, signing in is offered only after a sign-in error
    (_offer_signin_after_error). A saved keyring login named here is opened
    with its password (_open_login). None means: anonymous.
    Called by: _prepare_login(), _stream_login() (commands_player), services.start_download(),
    services.queue_saved_for_later().
    """
    text = explicit or _take_once_login()
    if text:
        text = _open_login(text)
    _trace("_resolve_login", f"{context} login: {_login_kind(text)}")
    return text


def _prepare_login(args: argparse.Namespace, use_json: bool) -> None:
    """Note, at the start of a command, which login it may use. Nothing is opened for playback here.

    `download` (not --status/--stop): --cookies or a "use once" sign-in is
    opened now and used from the start (args.cookie_source). Your SAVED
    login is not: downloads start anonymously, and the saved login is
    offered only after a sign-in error (ytdlp_run.py, _download_one and the
    background downloader's "login" question).
    `play` and `queue play|sync`: nothing is opened here. Whether a login
    is needed is known only once the tracks are: a login is opened only
    when a NEW mpv will stream from YouTube (commands_player._stream_login),
    so playing local files, or playing into a running player, never asks a
    password. The choices are kept on args for that moment:
        args.mpv_explicit   --cookies, or MPV_YTDL_COOKIES you set yourself
        args.may_offer      whether "sign in now?" may be asked AFTER a
                            sign-in error, when no login is saved
    Called by: _run_command().
    """
    may_offer = (sys.stdin.isatty() and sys.stdout.isatty() and not use_json
                 and not getattr(args, "yes", False))
    if args.command == "download" and not (getattr(args, "status", False)
                                           or getattr(args, "stop", False)):
        args.cookie_source = _resolve_login("download", getattr(args, "cookie_source", None))
    elif args.command == "play" or (args.command == "queue"
                                    and getattr(args, "queue_cmd", None) in ("play", "sync")):
        args.mpv_explicit = (getattr(args, "mpv_cookies", None)
                             or os.environ.get("MPV_YTDL_COOKIES") or None)
        args.may_offer = may_offer


# ---- a saved login for YouTube Music lookups ---------------------
# Album lookups go through ytmusicapi, not yt-dlp. ytmusicapi signs in with
# request headers (a "browser.json"), not a cookies.txt file. These turn
# the login `cookies login` saved into those headers, IN MEMORY: nothing
# is written to disk, and nothing about them reaches the trace or the log.

# Cookie names and values that may go into a request header: no spaces,
# quotes, semicolons, commas, backslashes or control characters, so a
# damaged cookie file cannot add a header line of its own.
_COOKIE_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,128}\Z")
_COOKIE_VALUE_RE = re.compile(r"^[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{0,4096}\Z")
_YTM_ORIGIN = "https://music.youtube.com"
# The browser ytmusicapi's requests say they come from (YouTube Music
# refuses requests without one). A plain, current desktop Firefox.
_YTM_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


def _youtube_cookies(data: bytes) -> dict[str, str]:
    """The YouTube cookies (name -> value) in Netscape cookies.txt text; unusable lines are skipped.

    Only cookies for youtube.com and its subdomains, with a safe name and
    value (_COOKIE_NAME_RE, _COOKIE_VALUE_RE). Never logged.
    Called by: _ytmusic_login_headers().
    """
    cookies: dict[str, str] = {}
    for line in data.decode("utf-8", "replace").splitlines():
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#") or not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            continue
        domain, name, value = fields[0].lstrip(".").lower(), fields[5], fields[6].strip()
        if not (domain == "youtube.com" or domain.endswith(".youtube.com")):
            continue
        if _COOKIE_NAME_RE.match(name) and _COOKIE_VALUE_RE.match(value):
            cookies[name] = value
    return cookies


def _ytmusic_login_headers(text: str) -> dict[str, str]:
    """Turn a saved login into the request headers ytmusicapi signs in with. In memory only.

        text   your saved login as stored: "keyring:NAME" (its password is
               asked now), a saved profile name, or a cookies.txt path
    A browser name is refused: this tool never reads your browsers' own
    cookie stores for lookups; sign in with `cookies login` instead.
    The opened copy of a keyring login is deleted as soon as it is read.
    The headers carry the cookies and a fresh SAPISIDHASH signature (the
    one ytmusicapi itself would compute); ytmusicapi renews it on each
    request. Raises YTMusicWrapperError when the login has no YouTube
    sign-in cookie (SAPISID), e.g. it expired.
    Called by: _album_report() (commands_album).
    """
    from .cookie_files import _cookie_file_bytes, _cookie_location
    from .keyring_logins import _delete_unlocked_copy
    opened = _open_login(text) if text.lower().startswith(_KEYRING_PREFIX) else None
    try:
        location = _cookie_location(opened or text)
        if location is None or location[0] == "browser":
            raise YTMusicWrapperError(
                "A browser's own cookies are not used for album lookups. Sign in with "
                f"`{PROG} cookies login` (or the window's Logins tab) and save the login.")
        data = _cookie_file_bytes(location[1])
    finally:
        if opened is not None:
            _delete_unlocked_copy(opened)
    cookies = _youtube_cookies(data or b"")
    sapisid = cookies.get("__Secure-3PAPISID") or cookies.get("SAPISID")
    if not sapisid:
        raise YTMusicWrapperError(
            "This login has no YouTube sign-in cookie (SAPISID), so YouTube Music would "
            f"treat it as signed out. It may have expired: sign in again with `{PROG} cookies login`.")
    stamp = str(int(time.time()))
    # SHA-1 is what Google's SAPISIDHASH format requires; it signs nothing of ours.
    # usedforsecurity=False says so, so Pythons in FIPS mode allow it too.
    digest = hashlib.sha1(f"{stamp} {sapisid} {_YTM_ORIGIN}".encode(), usedforsecurity=False).hexdigest()
    _trace("_ytmusic_login_headers", f"login headers made from {len(cookies)} YouTube cookies")
    return {
        "accept": "*/*",
        "content-type": "application/json",
        "user-agent": _YTM_USER_AGENT,
        "origin": _YTM_ORIGIN,
        "x-origin": _YTM_ORIGIN,
        "x-goog-authuser": "0",
        "cookie": "; ".join(f"{name}={value}" for name, value in cookies.items()),
        "authorization": f"SAPISIDHASH {stamp}_{digest}",
    }
