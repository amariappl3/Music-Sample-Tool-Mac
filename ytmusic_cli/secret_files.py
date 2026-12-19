"""ytmusic_cli/secret_files.py: where secret files may live and how they are opened.

Overview: Beginner Guide, chapter "ytmusic_cli/secret_files.py".
"""


import os
import stat
from pathlib import Path
from typing import Optional

from .constants import _DEFAULT_ACOUSTID_KEY_FILE, _MAX_INPUT, _SAFE_KEY_RE, YTMusicWrapperError
from .hardening import _expand_user, _read_small_file, _strip_control, _trace, register_secret
from .macos import user_temp_dir
from .ui import get_ui


# ============================================================================
# 2. ACOUSTID KEY LOOKUP
# ============================================================================

# None = not looked up yet; "" = looked up, no key; otherwise the key.
_ACOUSTID_KEY_CACHE: Optional[str] = None
# Why a key that was given (variable or key file) could not be used; "" if none was.
_ACOUSTID_KEY_PROBLEM = ""


def _resolve_acoustid_key() -> str:
    """Find the AcoustID API key and remember it for the rest of the run.

    Order: the ACOUSTID_API_KEY environment variable first, then the file
    named by YT_ACOUSTID_KEY_FILE (or the default path). The key file gets
    the same safety checks as --auth (see _validate_private_file): inside
    your home or private runtime folder, yours, not a symlink, made 0600.
    A file that fails prints "Warning: AcoustID key file ignored: ...".
    Returns "" when no usable key exists; that turns tag checking off.
    Called by: _acoustid_api_key(), _acoustid_key_problem().
    """
    global _ACOUSTID_KEY_CACHE, _ACOUSTID_KEY_PROBLEM
    if _ACOUSTID_KEY_CACHE is not None:
        return _ACOUSTID_KEY_CACHE

    problems = []
    env_value = os.environ.get("ACOUSTID_API_KEY", "").strip()
    if env_value and _SAFE_KEY_RE.match(env_value):
        _ACOUSTID_KEY_CACHE, _ACOUSTID_KEY_PROBLEM = env_value, ""
        register_secret(env_value)        # hidden in every trace line, note and report from now on
        return env_value
    if env_value:
        problems.append("ACOUSTID_API_KEY is set but is not an AcoustID key (8 to 64 letters and digits)")

    raw_path = os.environ.get("YT_ACOUSTID_KEY_FILE", str(_DEFAULT_ACOUSTID_KEY_FILE))
    key_file: Optional[Path] = None
    try:
        candidate = _expand_user(raw_path)
        if candidate.is_symlink() or candidate.exists():
            key_file = Path(_validate_private_file(raw_path, "AcoustID key"))
    except YTMusicWrapperError as exc:
        get_ui().say(f"Warning: AcoustID key file ignored: {exc}. Tag checking is off "
              "unless ACOUSTID_API_KEY is set.", error=True)
        problems.append("the AcoustID key file was refused (see the warning above)")
    except (OSError, RuntimeError):
        key_file = None
    data = (_read_small_file(key_file, 4096, require_owner=True)
            if key_file is not None else None)
    if data is not None:
        contents = data.decode("utf-8", "replace").strip().strip("\"' \t\r\n")
        if _SAFE_KEY_RE.match(contents):
            _ACOUSTID_KEY_CACHE, _ACOUSTID_KEY_PROBLEM = contents, ""
            register_secret(contents)
            return contents
        problems.append(f"the AcoustID key file {key_file} does not hold an AcoustID key "
                        "(8 to 64 letters and digits)")

    _ACOUSTID_KEY_CACHE, _ACOUSTID_KEY_PROBLEM = "", "; ".join(problems)
    return ""


def _acoustid_api_key() -> str:
    """Return the AcoustID key, or "" if there is none.

    Called by: _acoustid_ready() (to decide whether to verify tags) and
    _sidecar_verify().
    """
    return _resolve_acoustid_key()


def _acoustid_key_problem() -> str:
    """Why an AcoustID key that was given cannot be used, or "" (none given, or it is fine).

    Called by: tagging._acoustid_ready().
    """
    _resolve_acoustid_key()
    return _ACOUSTID_KEY_PROBLEM


# ============================================================================
# 5b. SECRET FILES (where --auth, the AcoustID key and cookie files may live)
# ============================================================================

def _private_runtime_dir() -> Optional[Path]:
    """Your private runtime folder (for example /run/user/1000), or None.

    On a Mac: the private per-user temp folder (macos.user_temp_dir).
    Linux gives every logged-in user a folder that lives in memory, that
    only that user can open, and that is emptied at logout. Its path is in
    the XDG_RUNTIME_DIR environment variable (or /run/user/<your uid> when
    that variable is missing, e.g. in a cron job). It is accepted only if it
    is a real folder owned by you with no access for anyone else (0700).
    Called by: _secret_roots().
    """
    candidates = []
    raw = os.environ.get("XDG_RUNTIME_DIR", "")
    if raw.startswith("/"):
        candidates.append(Path(raw))
    candidates.append(Path(f"/run/user/{os.getuid()}"))
    # A Mac has no such folder; its private per-user temp folder is the
    # nearest thing (only you, wiped at reboot, but on disk). 14.1.3_Mac.
    mac_temp = user_temp_dir()
    if mac_temp is not None:
        candidates.append(mac_temp)
    for cand in candidates:
        try:
            resolved = cand.resolve(strict=True)
            st = resolved.stat()
        except (OSError, RuntimeError):
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077:
            return resolved
    return None


def _secret_roots() -> list[Path]:
    """The folders a secret file may live in: home first, then the runtime folder.

    The shared temp folder (/tmp) is NOT one of them: every account on the
    computer can create files there, and a file saved there by a browser or
    an editor is usually readable by everyone until it is moved.
    Called by: _validate_private_file().
    """
    roots = [Path.home().resolve()]
    runtime = _private_runtime_dir()
    if runtime is not None and runtime not in roots:
        roots.append(runtime)
    return roots


def _validate_private_file(path_str: str, what: str = "Auth") -> str:
    """Check a file that holds a secret; return its full path or raise.

    Used for the --auth file, the AcoustID key file and every cookie file.
    The checks, in order (each one stops with YTMusicWrapperError):
      1. the path is not empty and not a symlink;
      2. it is an existing regular file;
      3. it is inside your home folder or your private runtime folder
         (_secret_roots); checked BEFORE anything is changed, so a file
         elsewhere is never touched;
      4. you own it;
      5. its permissions are tightened to 0600 (only you can read it), through
         one opened file, so a link swapped in meanwhile is refused.
    Called by: sanitize_and_validate_auth_path(), _resolve_acoustid_key(), _checked_cookie_file(),
    cookie_files._cookie_location().
    """
    raw = _strip_control(str(path_str or "")).strip()
    if not raw or len(raw) > _MAX_INPUT:
        raise YTMusicWrapperError(f"{what} path is empty or too long.")
    path = _expand_user(raw)
    if path.is_symlink():
        raise YTMusicWrapperError(f"{what} path is a symlink: {path.name}")
    try:
        resolved = path.resolve(strict=True)
    except FileNotFoundError:
        raise YTMusicWrapperError(f"{what} file not found: {path}") from None
    except (OSError, RuntimeError) as exc:
        raise YTMusicWrapperError(
            f"{what} file could not be opened ({type(exc).__name__}): {path.name}"
        ) from exc
    if not resolved.is_file():
        raise YTMusicWrapperError(f"{what} path is not a regular file: {resolved.name}")
    roots = _secret_roots()
    if not any(resolved == root or root in resolved.parents for root in roots):
        where = f"your home folder ({roots[0]})"
        if len(roots) > 1:
            where += f" or your private runtime folder ({roots[1]})"
        raise YTMusicWrapperError(
            f"{what} file must be inside {where}, not {resolved.parent}. "
            "Move it there and try again."
        )
    if os.name == "posix":
        # One opened file does the owner check AND the permission change, so a link swapped in
        # after the checks above cannot send the change to another file (O_NOFOLLOW refuses it).
        try:
            fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        except OSError as exc:
            raise YTMusicWrapperError(
                f"{what} file could not be opened to check it (a link, or it changed): {resolved.name}"
            ) from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise YTMusicWrapperError(f"{what} path is not a regular file: {resolved.name}")
            if st.st_uid != os.getuid():
                raise YTMusicWrapperError(
                    f"{what} file is owned by another user: {resolved.name}"
                )
            if st.st_mode & 0o077:
                os.fchmod(fd, 0o600)
                st = os.fstat(fd)
        except OSError as exc:
            raise YTMusicWrapperError(
                f"{what} file permissions could not be tightened: {resolved.name}"
            ) from exc
        finally:
            os.close(fd)
        if st.st_mode & 0o077:
            raise YTMusicWrapperError(
                f"{what} file remains group/other-readable: {resolved}"
            )
    _trace("_validate_private_file",
           ("auth" if what == "Auth" else "AcoustID key" if what.startswith("AcoustID")
            else "cookie") + " file accepted, in your "
           + ("home folder" if roots[0] in resolved.parents else "runtime folder"))
    return str(resolved)


def sanitize_and_validate_auth_path(auth_path_str: str) -> str:
    """Check the --auth file; return its full path. Raises if it is unsafe.

    The rules are those of _validate_private_file().
    Called by: main(), YouTubeMusic.__init__(), cookie_files._store_auth_file(), settings.check_auth(),
    services.make_client().
    """
    return _validate_private_file(auth_path_str, "Auth")
