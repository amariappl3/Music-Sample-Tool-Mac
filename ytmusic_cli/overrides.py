"""ytmusic_cli/overrides.py: the user's own setup that survives updates, and how it is reported.

Overview: Beginner Guide, chapter "ytmusic_cli/overrides.py".

Two things can be customised, and ONLY these two:

    ~/.config/ytmusic-cli/overrides.toml     (read with the standard tomllib)
        mpv_min_version = "0.38.0"     the oldest mpv install.py accepts (lowest allowed: 0.34.0)
        python_version  = "3.15"       the Python install.py builds with (lowest allowed: 3.13; any other
                                       Python than 3.14 also needs a local lock, see below)
    requirements.local.in -> requirements.local.lock    a user lock (tools/lock_dependencies.py --local)

Never overridable, and named as such if asked for: hash pinning, refusing to run as root, the link and
permission rules, the allowed-hosts list, the secret rules.

The file must be a regular file (no link), yours, and 0600 (no group or other permission), small; otherwise
it is IGNORED and the reason is printed, never silently dropped. An unknown key, a malformed value or a value
below its lowest allowed value is refused by name; the rest of the file still applies.

Everything active is listed by active_customisations(), shown by `transfer --status`, `download --status`
(also with --json), the window's Downloads page and the self-check, so a bug report always shows it.
Below mpv 0.42.0 the "playlist injection" warning at every mpv start is NOT switched off by any override
(0.42.0 refuses control characters in playlist entries; older mpv does not).

install.py cannot import this module (it runs before the environment exists), so it holds its own small
reader; tests/test_14_install.py checks that the two agree.
"""

import contextlib
import hashlib
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .constants import _MIN_MPV_VERSION

OVERRIDES_NAME = "overrides.toml"
MPV_FLOOR = (0, 34, 0)            # lowest allowed mpv minimum (a policy choice, see the staging document)
PYTHON_FLOOR = (3, 13)            # lowest allowed Python (3.13 run against the full offline suite; older untested)
LOCAL_IN = "requirements.local.in"
LOCAL_LOCK = "requirements.local.lock"
MAIN_HASH_PREFIX = "# main-requirements-sha256: "
_MAX_BYTES = 4096
_PROTECTED = frozenset({"hash_pinning", "require_hashes", "allow_root", "allow_symlinks", "permissions",
                        "allowed_hosts", "hosts", "secrets", "keyring"})
_VERSION_RE = re.compile(r"^(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?\Z")
PROJECT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Overrides:
    """What overrides.toml asks for.

        mpv_min     the lowered mpv minimum as (major, minor, patch), or None
        python      the Python as (major, minor), or None
        problems    one sentence per thing that was ignored or refused (shown, never silent)
    """
    mpv_min: Optional[tuple[int, int, int]] = None
    python: Optional[tuple[int, int]] = None
    problems: list[str] = field(default_factory=list)


def overrides_path() -> Path:
    """Where overrides.toml is. Not created. Called by: load_overrides(), apply_overrides(), revert_overrides()."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg.startswith("/") else Path.home() / ".config"
    return base / "ytmusic-cli" / OVERRIDES_NAME


def _read_private(path: Path) -> tuple[Optional[bytes], Optional[str]]:
    """(bytes, None) for a usable file, (None, None) when there is none, (None, reason) when it must be ignored.

    Opened once without following links and judged through that handle: a regular file, yours, no group or
    other permission, at most 4 KiB.
    Called by: load_overrides().
    """
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"{OVERRIDES_NAME} could not be opened ({exc.strerror or type(exc).__name__}; a link is refused)"
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, f"{OVERRIDES_NAME} is not an ordinary file"
        if info.st_uid != os.getuid():
            return None, f"{OVERRIDES_NAME} belongs to someone else"
        if info.st_mode & 0o077:
            return None, f"{OVERRIDES_NAME} must be private (chmod 600), because it changes safety limits"
        if info.st_size > _MAX_BYTES:
            return None, f"{OVERRIDES_NAME} is bigger than {_MAX_BYTES} bytes"
        return os.read(fd, _MAX_BYTES + 1), None
    finally:
        os.close(fd)


def _version(text: object, parts: int) -> Optional[tuple[int, ...]]:
    """'0.38' / '0.38.0' / '3.14' as numbers (`parts` long), or None when it is not a version.

    Called by: load_overrides().
    """
    match = _VERSION_RE.match(text) if isinstance(text, str) else None
    if match is None:
        return None
    nums = tuple(int(g or 0) for g in match.groups())
    return nums[:parts] if parts == 2 and nums[2] == 0 else (nums if parts == 3 else None)


def load_overrides(path: Optional[Path] = None) -> Overrides:
    """Read overrides.toml (the file, or `path`). A missing file is no overrides; a bad one is ignored WITH a reason.

    Called by: active_customisations(), SettingsDialog.__init__(), apply_overrides().
    """
    target = path or overrides_path()
    raw, why = _read_private(target)
    if why:
        return Overrides(problems=[why + "; ignored."])
    if raw is None:
        return Overrides()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return Overrides(problems=[f"{OVERRIDES_NAME} is not valid TOML ({type(exc).__name__}); ignored."])
    problems: list[str] = []
    mpv_min: Optional[tuple[int, int, int]] = None
    python: Optional[tuple[int, int]] = None
    for key, value in data.items():
        if key == "mpv_min_version":
            got = _version(value, 3)
            if got is None:
                problems.append(f"mpv_min_version {value!r} is not a version like \"0.38.0\"; ignored.")
            elif got < MPV_FLOOR:
                problems.append(f"mpv_min_version {value} is below the lowest allowed "
                                f"{'.'.join(map(str, MPV_FLOOR))}; ignored.")
            else:
                mpv_min = got  # type: ignore[assignment]
        elif key == "python_version":
            got = _version(value, 2)
            if got is None:
                problems.append(f"python_version {value!r} is not a version like \"3.14\"; ignored.")
            elif got < PYTHON_FLOOR:
                problems.append(f"python_version {value} is below the lowest allowed "
                                f"{'.'.join(map(str, PYTHON_FLOOR))}; ignored.")
            else:
                python = got  # type: ignore[assignment]
        elif str(key).lower() in _PROTECTED:
            problems.append(f"'{key}' cannot be overridden (hash pinning, root, links and permissions, allowed hosts "
                            "and secrets are never configurable); ignored.")
        else:
            problems.append(f"unknown key '{str(key)[:40]}'; only mpv_min_version and python_version are allowed; ignored.")
    return Overrides(mpv_min, python, problems)


def local_lock_state(project: Path = PROJECT) -> Optional[str]:
    """None when no local lock exists, else a sentence saying it is in use (and if requirements.in changed since).

    Called by: active_customisations(), SettingsDialog.__init__(), SettingsDialog._apply_overrides(),
    SettingsDialog._revert_overrides(), apply_overrides().
    """
    lock = project / LOCAL_LOCK
    if not os.path.lexists(lock):
        return None
    try:
        head = lock.read_text(encoding="utf-8")[:2000]
    except OSError as exc:
        return f"{LOCAL_LOCK} exists but cannot be read ({exc.strerror or type(exc).__name__})"
    text = f"a local lock ({LOCAL_LOCK}) is in use instead of requirements.lock"
    recorded = next((line[len(MAIN_HASH_PREFIX):].strip() for line in head.splitlines()
                     if line.startswith(MAIN_HASH_PREFIX)), None)
    try:
        current = hashlib.sha256((project / "requirements.in").read_bytes()).hexdigest()
    except OSError:
        return text
    if recorded is None:
        return text + "; it does not record which requirements.in it was made from, so re-make it"
    if recorded != current:
        return text + "; requirements.in has CHANGED since it was made: run  python tools/lock_dependencies.py --local"
    return text


def active_customisations(path: Optional[Path] = None, project: Path = PROJECT) -> list[str]:
    """Every customisation in force, and every override that was ignored, as plain sentences ([] when none).

    Called by: commands_download._status_lines(), commands_download._cmd_download_status().
    """
    found = load_overrides(path)
    lines: list[str] = []
    if found.mpv_min is not None:
        shown = ".".join(map(str, found.mpv_min))
        lines.append(f"mpv minimum set to {shown} (default {'.'.join(map(str, _MIN_MPV_VERSION))})"
                     + ("; mpv older than 0.42.0 still warns at every start (playlist injection)"
                        if found.mpv_min < _MIN_MPV_VERSION else ""))
    if found.python is not None:
        lines.append(f"Python {found.python[0]}.{found.python[1]} is asked for (needs a local lock)")
    state = local_lock_state(project)
    if state:
        lines.append(state)
    lines.extend(found.problems)
    return lines


def apply_overrides(mpv_min: str, python: str, path: Optional[Path] = None, project: Path = PROJECT) -> str:
    """Write overrides.toml from the two values (blank = leave that one out). Returns "" when saved, else the reason.

    Each value is checked by load_overrides() before the file is replaced, so a file the program would ignore
    is never written. A Python override is refused unless a local lock exists: install.py needs one for it.
    The local lock itself is never changed here, and updates never touch it.
    Called by: settings.SettingsDialog._apply_overrides().
    """
    from .cookie_files import _atomic_write_private  # imported here: cookie_files imports more than this module needs
    from .constants import YTMusicWrapperError
    lines = []
    if mpv_min.strip():
        lines.append(f'mpv_min_version = "{mpv_min.strip()}"')
    if python.strip():
        if local_lock_state(project) is None:
            return "A Python version needs a local lock first (python tools/lock_dependencies.py --local). Nothing was saved."
        lines.append(f'python_version = "{python.strip()}"')
    target = path or overrides_path()
    if not lines:
        return "Nothing to save: fill in a value, or use Revert."
    text = "\n".join(lines) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    checked = target.with_name(f".{OVERRIDES_NAME}.check")   # checked first; the real file is replaced only if fine
    try:
        _atomic_write_private(checked, text.encode("utf-8"))
    except YTMusicWrapperError as exc:
        return str(exc)
    problems = load_overrides(checked).problems
    if problems:
        with contextlib.suppress(OSError):
            checked.unlink()
        return problems[0]
    os.replace(checked, target)
    return ""


def revert_overrides(path: Optional[Path] = None) -> str:
    """Delete overrides.toml, so the defaults come back. Returns a sentence saying what happened.

    The local lock is left alone: when one exists, install.py keeps using it after every update.
    Called by: settings.SettingsDialog._revert_overrides().
    """
    target = path or overrides_path()
    if not os.path.lexists(target):
        return "No overrides.toml to remove; the defaults are in use."
    if target.is_symlink() or not target.is_file():
        return f"{OVERRIDES_NAME} is not an ordinary file, so it was NOT removed."
    target.unlink()
    return "Removed overrides.toml; the defaults are back. A local lock, if you have one, is still used."
