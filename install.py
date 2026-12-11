#!/usr/bin/env python3
"""install.py: set up the YouTube Music CLI on a new machine (option 2 of QUICK START.md).

What it does, in order:

  1. Refuses to run as root (a private setup must belong to your account).
  2. Finds the entry file and the lock file for this system (Linux or Mac).
  3. Checks the system programs and window libraries, and says what is
     missing with the command that installs it. It never runs sudo or
     Homebrew itself: those change the whole system, so you run them.
  4. Finds Python 3.14 (re-running itself with it if needed). Only 3.14: the
     lock file holds wheels built for it, so another version is refused here,
     before anything is created. On Linux the computer must be x86_64 too.
  5. Creates the private environment, .venv, next to this file. pip is the
     one that comes with Python: it is not upgraded, because an upgrade
     would download an unchecked program that then enforces the hashes.
  6. Installs exactly the libraries in the lock file, refusing any file
     whose SHA-256 hash does not match (pip --require-hashes).
  7. Checks that the installed versions are the locked ones (pip list),
     and that the installed libraries have no broken requirements (pip check).
  8. Makes the ytmusic launcher executable and, with --selfcheck, runs the
     offline self-check.
 9. Linux only, with --desktop: adds an entry to your application menu
     (a .desktop file in ~/.local/share/applications). --remove-desktop
     deletes that entry. Only a file this script wrote is ever changed.
 11. macOS only, with --app: writes "YouTube Music CLI.app" into ~/Applications.
     The app starts the window from this folder. It is an ordinary local
     bundle, not a signed or notarised app, so no Apple developer account is
     needed. --remove-app deletes that bundle. Only a bundle this script wrote
     is ever changed.

Usage (from the folder that holds this file):

    python3 install.py                  install (safe to run again)
    python3 install.py --check          report only; change nothing
    python3 install.py --force          delete .venv and build it again
    python3 install.py --selfcheck      also run the offline self-check
    python3 install.py --desktop        also add the application menu entry (Linux)
    python3 install.py --remove-desktop remove the application menu entry (Linux)
    python3 install.py --app            write the app into ~/Applications (macOS)
    python3 install.py --remove-app     remove that app (macOS)

Exit codes: 0 done, 1 something is missing or failed, 2 bad arguments.

Standard library only, and written to run on older Pythons too, so that it
can say "install Python 3.14" instead of failing with a syntax error.
"""

from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from xml.parsers.expat import ExpatError
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
LOCK_PYTHON = (3, 14)      # exactly this Python: the lock file holds wheels built for it (cp314)
# The launcher and the lock file for each system. The entry file is found by
# its suffix, so the version number in its name does not matter here.
SYSTEMS = {
    "linux": {"suffix": "_Linux.py", "lock": "requirements.lock", "label": "Linux"},
    "macos": {"suffix": "_Mac.py", "lock": "requirements-macos.lock", "label": "macOS"},
}
# The computers the lock file was built for (platform.machine() in lower case); None = not checked.
# Some Linux wheels in the lock are x86_64 only, so another CPU would fail halfway through the install.
CPUS = {"linux": ("x86_64", "amd64"), "macos": None}
# Where the tool looks for each program (the same trusted places as constants.py).
TRUSTED = {
    "linux": {
        "mpv": ("/usr/bin/mpv", "/usr/local/bin/mpv", "/snap/bin/mpv"),
        "ffmpeg": ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"),
        "fpcalc": ("/usr/bin/fpcalc", "/usr/local/bin/fpcalc"),
        "gpg": ("/usr/bin/gpg",),
        "secret-tool": ("/usr/bin/secret-tool",),
        "notify-send": ("/usr/bin/notify-send", "/usr/local/bin/notify-send"),
        "pgrep": ("/usr/bin/pgrep",),
        "firefox": ("/usr/bin/firefox",),
    },
    "macos": {
        "mpv": ("/opt/homebrew/bin/mpv", "/usr/local/bin/mpv"),
        "ffmpeg": ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"),
        "fpcalc": ("/opt/homebrew/bin/fpcalc", "/usr/local/bin/fpcalc"),
        "gpg": ("/opt/homebrew/bin/gpg", "/usr/local/bin/gpg"),
    },
}
# Install commands printed when something is missing (never run by this script).
HINTS = {
    "linux": {
        "mpv": "sudo apt install mpv   (Ubuntu 24.04 ships 0.37, too old: see QUICK START.md step 1)",
        "ffmpeg": "sudo apt install ffmpeg",
        "fpcalc": "sudo apt install libchromaprint-tools",
        "gpg": "sudo apt install gnupg",
        "secret-tool": "sudo apt install libsecret-tools",
        "notify-send": "sudo apt install libnotify-bin",
        "pgrep": "sudo apt install procps",
        "firefox": "sudo apt install firefox",
        "window": "sudo apt install libxcb-cursor0 libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 libdbus-1-3",
    },
    "macos": {
        "mpv": "brew install mpv",
        "ffmpeg": "brew install ffmpeg",
        "fpcalc": "brew install chromaprint",
        "gpg": "brew install gnupg",
    },
}
# Programs the tool cannot run without. Everything else only switches a feature off.
REQUIRED = {"mpv"}
# The oldest mpv the tool accepts (0.42.0 refuses control characters in ytdl_hook playlist entries). The same value
# as constants.py _MIN_MPV_VERSION; tests/test_14_install.py checks that they agree.
MIN_MPV = (0, 42, 0)
# The user's own setup (ytmusic_cli/overrides.py describes it; this script cannot import that module, because it
# runs before the environment exists, so it holds a small reader of its own that tests/test_14_install.py compares).
MPV_FLOOR = (0, 34, 0)     # the lowest mpv minimum overrides.toml may ask for
PYTHON_FLOOR = (3, 13)            # lowest allowed Python (3.13 run against the full offline suite; older untested)
LOCAL_LOCK_NAME = "requirements.local.lock"
_wanted_python = LOCK_PYTHON          # set by main() when a local lock and overrides.toml ask for another Python
_wanted_mpv = MIN_MPV                 # set by main() from overrides.toml
# Shared libraries the window (PySide6) loads. Qt 6.5 and later need libxcb-cursor.
WINDOW_LIBRARIES = ("libxcb-cursor.so.0", "libEGL.so.1", "libGL.so.1",
                    "libxkbcommon.so.0", "libxkbcommon-x11.so.0", "libdbus-1.so.3")


@dataclass
class Check:
    """The result of looking for one program or library."""
    name: str
    required: bool
    found: Optional[str]          # the path found, or None when missing
    hint: str                     # the command that installs it (may be "")
    note: str = ""                # why it matters, shown when it is missing
    problem: str = ""             # set when the program is found but cannot be used


def say(text: str = "") -> None:
    """Print one line. Kept in one place so the output style stays the same."""
    print(text, flush=True)


def fail(text: str) -> int:
    """Print an error to stderr and return the exit code 1 for the caller to return."""
    print(f"ERROR: {text}", file=sys.stderr, flush=True)
    return 1


def current_system() -> Optional[str]:
    """Return "linux", "macos", or None for a system this package does not support."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    return None


def refuse_root() -> bool:
    """True when the script runs as root. A private setup must belong to your own account."""
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def find_entry(folder: Path, suffix: str) -> Optional[Path]:
    """Return the one entry file in `folder` whose name ends with `suffix`, or None."""
    matches = sorted(p for p in folder.glob(f"[0-9]*{suffix}") if p.is_file())
    return matches[0] if len(matches) == 1 else None


_LOCK_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")


def parse_lock(path: Path) -> Dict[str, str]:
    """Read a lock file and return {normalised name: version}.

    Only lines that start at the beginning of a line and read `name==version`
    count. Hash lines are indented, and comments start with '#', so both are
    skipped.
    """
    locked: Dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _LOCK_LINE.match(line)
        if match:
            locked[normalise(match.group(1))] = match.group(2)
    return locked


def normalise(name: str) -> str:
    """Package names compare equal when they differ only in case or in - _ . (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


# PEP 440's version pattern (the one pip's `packaging` uses), so a version can be compared the way pip
# compares it without importing anything: install.py runs before the environment exists.
_VERSION_RE = re.compile(r"""
    v?
    (?:(?P<epoch>[0-9]+)!)?
    (?P<release>[0-9]+(?:\.[0-9]+)*)
    (?P<pre>[-_.]?(?P<pre_l>alpha|beta|preview|pre|rc|a|b|c)[-_.]?(?P<pre_n>[0-9]+)?)?
    (?P<post>(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?
    (?P<dev>[-_.]?dev[-_.]?(?P<dev_n>[0-9]+)?)?
    (?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?
""", re.VERBOSE)
_PRE_LABELS = {"alpha": "a", "a": "a", "beta": "b", "b": "b", "c": "rc", "rc": "rc", "pre": "rc", "preview": "rc"}


def normalise_version(version: str) -> str:
    """A version in PEP 440's normal form, as `pip list` prints it: "2026.12.06" -> "2026.12.6".

    A lock made from a library's own metadata can spell a version differently from pip ("2026.12.06" is
    yt-dlp's own spelling); both mean the same release. A version that is not PEP 440 is returned as it is
    (only stripped and lower-cased), so it can only ever match itself: a mismatch is then reported, never hidden.
    Called by: lock_mismatches().
    """
    text = version.strip().lower()
    found = _VERSION_RE.fullmatch(text)
    if found is None:
        return text
    epoch = int(found["epoch"] or 0)
    out = (f"{epoch}!" if epoch else "") + ".".join(str(int(part)) for part in found["release"].split("."))
    if found["pre"]:
        out += _PRE_LABELS[found["pre_l"]] + str(int(found["pre_n"] or 0))
    if found["post"]:
        out += ".post" + str(int(found["post_n1"] or found["post_n2"] or 0))
    if found["dev"]:
        out += ".dev" + str(int(found["dev_n"] or 0))
    if found["local"]:
        out += "+" + ".".join(str(int(part)) if part.isdigit() else part
                              for part in re.split(r"[-_.]", found["local"]))
    return out


def find_program(system: str, name: str) -> Optional[str]:
    """Return the first trusted path that exists for `name`, else None."""
    for candidate in TRUSTED[system].get(name, ()):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_window_libraries() -> List[str]:
    """Return the window libraries that are missing. Empty when all are present or unknown.

    Uses ldconfig's cache. When ldconfig cannot be run, the libraries are
    treated as present, and the window check says so instead of guessing.
    """
    ldconfig = shutil.which("ldconfig") or "/sbin/ldconfig"
    try:
        done = subprocess.run([ldconfig, "-p"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    cache = done.stdout
    # Each cache line starts with a tab and then "libname.so.N (...) => path".
    return [lib for lib in WINDOW_LIBRARIES
            if not re.search(r"^\s*" + re.escape(lib) + r"\s", cache, re.MULTILINE)]


def check_mpv(path: str) -> str:
    """Return "" when this mpv can be used, otherwise the reason it cannot.

    Two things are checked: the version (the tool needs MIN_MPV or newer), and
    that the build has yt-dlp support. The tool hands mpv its stream answers
    through the --ytdl options, so a build without them cannot play YouTube.
    Both checks only read output; no player is started.
    """
    try:
        version_run = subprocess.run([path, "--version"], capture_output=True, text=True,
                                     timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"could not run it ({exc})"
    match = re.search(r"mpv v(\d+)\.(\d+)(?:\.(\d+))?", version_run.stdout)
    if match is None:
        return "its version could not be read"
    version = (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))
    shown = ".".join(str(part) for part in version)
    if version < _wanted_mpv:
        return (f"version {shown} is older than {'.'.join(str(p) for p in _wanted_mpv)}; "
                "install a newer mpv (see QUICK START.md, step 1)")
    try:
        options_run = subprocess.run([path, "--list-options"], capture_output=True, text=True,
                                     timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"could not list its options ({exc})"
    if re.search(r"^ --ytdl\s", options_run.stdout, re.MULTILINE) is None:
        return "this build has no yt-dlp support (no --ytdl option); use a standard build"
    return ""


def check_prerequisites(system: str) -> List[Check]:
    """Look for every program and window library this system uses."""
    results: List[Check] = []
    for name in TRUSTED[system]:
        if name == "firefox" and system == "linux":
            note = "needed only to take cookies from Firefox (help cookies)"
        elif name == "pgrep":
            note = "used to find stray players at exit"
        elif name in ("secret-tool", "gpg") and system == "linux":
            note = "saved logins are kept in the system keyring or encrypted with gpg"
        else:
            note = {
                "mpv": "plays the music (required)",
                "ffmpeg": "writes tags into downloaded files",
                "fpcalc": "checks downloads with AcoustID (only when a key is set)",
                "gpg": "encrypts saved cookie profiles",
                "notify-send": "desktop notifications when a download finishes",
            }.get(name, "")
        found = find_program(system, name)
        problem = check_mpv(found) if (name == "mpv" and found) else ""
        results.append(Check(name, name in REQUIRED, found,
                             HINTS[system].get(name, ""), note, problem))
    if system == "linux":
        missing = find_window_libraries()
        results.append(Check("window libraries", False, None if missing else "present",
                             HINTS["linux"]["window"],
                             "the window needs these: " + ", ".join(missing) if missing else ""))
    return results


def print_prerequisites(checks: List[Check]) -> bool:
    """Print the prerequisite table. Return True when every required program is found."""
    ok = True
    say("Prerequisites:")
    for c in checks:
        if c.found and c.problem:
            if c.required:
                ok = False
            say(f"  [{'PROBLEM' if c.required else 'problem'}] {c.name:<17} {c.found}: {c.problem}")
        elif c.found:
            say(f"  [ok]      {c.name:<17} {c.found}")
        elif c.required:
            ok = False
            say(f"  [MISSING] {c.name:<17} required. Install: {c.hint}")
        else:
            say(f"  [missing] {c.name:<17} optional, {c.note}. Install: {c.hint}")
    return ok


def _overrides_file() -> Path:
    """Where overrides.toml is (not created)."""
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    base = Path(xdg) if xdg.startswith("/") else Path.home() / ".config"
    return base / "ytmusic-cli" / "overrides.toml"


def read_overrides(path: Optional[Path] = None) -> Tuple[Optional[Tuple[int, ...]], Optional[Tuple[int, ...]], List[str]]:
    """(mpv minimum or None, Python or None, one sentence per thing ignored) from overrides.toml.

    The same rules as ytmusic_cli/overrides.py: a regular file you own, 0600, at most 4 KiB, no link; only the keys
    mpv_min_version and python_version; a value below its lowest allowed value is ignored with a sentence. Never raises.
    """
    target = path or _overrides_file()
    try:
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None, None, []
    except OSError as exc:
        return None, None, [f"overrides.toml could not be opened ({exc.strerror}; a link is refused); ignored."]
    try:
        info = os.fstat(fd)
        why = ("is not an ordinary file" if not stat.S_ISREG(info.st_mode)
               else "belongs to someone else" if info.st_uid != os.getuid()
               else "must be private (chmod 600), because it changes safety limits" if info.st_mode & 0o077
               else "is bigger than 4096 bytes" if info.st_size > 4096 else "")
        if why:
            return None, None, [f"overrides.toml {why}; ignored."]
        raw = os.read(fd, 4097)
    finally:
        os.close(fd)
    try:
        import tomllib
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001 - a bad file is ignored with a sentence, whatever its way of being bad
        return None, None, ["overrides.toml is not valid TOML; ignored."]
    notes: List[str] = []
    mpv: Optional[Tuple[int, ...]] = None
    python: Optional[Tuple[int, ...]] = None
    for key, value in data.items():
        match = re.match(r"^(\d{1,3})\.(\d{1,3})(?:\.(\d{1,3}))?\Z", value) if isinstance(value, str) else None
        if key == "mpv_min_version":
            got = tuple(int(g or 0) for g in match.groups()) if match else None
            if got is None:
                notes.append(f"mpv_min_version {value!r} is not a version like \"0.38.0\"; ignored.")
            elif got < MPV_FLOOR:
                notes.append(f"mpv_min_version {value} is below the lowest allowed {'.'.join(map(str, MPV_FLOOR))}; ignored.")
            else:
                mpv = got
        elif key == "python_version":
            got2 = tuple(int(g or 0) for g in match.groups()) if match else None
            if got2 is None or got2[2] != 0:
                notes.append(f"python_version {value!r} is not a version like \"3.14\"; ignored.")
            elif got2[:2] < PYTHON_FLOOR:
                notes.append(f"python_version {value} is below the lowest allowed {'.'.join(map(str, PYTHON_FLOOR))}; ignored.")
            else:
                python = got2[:2]
        elif str(key).lower() in ("hash_pinning", "require_hashes", "allow_root", "allow_symlinks", "permissions",
                                  "allowed_hosts", "hosts", "secrets", "keyring"):
            notes.append(f"'{key}' cannot be overridden (hash pinning, root, links and permissions, allowed hosts and "
                         "secrets are never configurable); ignored.")
        else:
            notes.append(f"unknown key '{str(key)[:40]}'; only mpv_min_version and python_version are allowed; ignored.")
    return mpv, python, notes


def local_lock_problem(lock: Path) -> str:
    """"" when the user's own lock may be trusted, else why not.

    It replaces the committed pins, so whoever can write it chooses what gets installed: it must be a regular
    file (no link), yours, and not writable by group or others.
    """
    try:
        info = os.lstat(lock)
    except OSError as exc:
        return f"cannot be read ({exc.strerror})"
    if not stat.S_ISREG(info.st_mode):
        return "is not an ordinary file (a link is refused)"
    if info.st_uid != os.getuid():
        return "belongs to someone else"
    if info.st_mode & 0o022:
        return "can be changed by other users (chmod go-w it)"
    return ""


def find_python() -> Optional[str]:
    """Return a Python 3.14 to build the environment with, or None.

    The running Python is used when it is 3.14. Otherwise the search looks
    for python3.14 on PATH (Homebrew and python.org put it there). A newer
    Python is not taken: the lock file's wheels are built for 3.14, so pip
    would fail partway through, after .venv was created.
    """
    if sys.version_info[:2] == _wanted_python:
        return sys.executable
    found = shutil.which(f"python{_wanted_python[0]}.{_wanted_python[1]}")
    return found if found else None


def cpu_problem(system: str, machine: str) -> Optional[str]:
    """A sentence when the lock file for `system` was not built for this CPU, else None.

    `machine` is platform.machine(). Called by: main().
    """
    allowed = CPUS.get(system)
    if allowed is None or machine.lower() in allowed:
        return None
    return (f"this computer's processor is {machine or 'unknown'}, but the libraries in the lock file are built "
            f"for {' or '.join(allowed[:1])} only; installing would fail partway through.")


def venv_version(venv_python: Path) -> Optional[Tuple[int, int]]:
    """Return the (major, minor) version of the environment's Python, or None if unreadable."""
    try:
        done = subprocess.run([str(venv_python), "-c",
                               "import sys; print(sys.version_info[0], sys.version_info[1])"],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    parts = done.stdout.split()
    if done.returncode != 0 or len(parts) != 2:
        return None
    return int(parts[0]), int(parts[1])


def installed_versions(venv_python: Path) -> Optional[Dict[str, str]]:
    """Return {normalised name: version} for the environment, or None if pip cannot list it."""
    try:
        done = subprocess.run([str(venv_python), "-m", "pip", "list", "--format=json",
                               "--disable-pip-version-check"],
                              capture_output=True, text=True, timeout=120)
        rows = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    if rows is None:
        return None
    return {normalise(row["name"]): row["version"] for row in rows}


def lock_mismatches(locked: Dict[str, str], installed: Dict[str, str]) -> List[str]:
    """Return a readable line for each locked library that is missing or has another version.

    Versions compare in PEP 440's normal form, as pip compares them: a lock saying 2026.12.06 matches an
    installed 2026.12.6 (the same release, spelled two ways).
    Called by: verify_environment().
    """
    problems = []
    for name, version in sorted(locked.items()):
        have = installed.get(name)
        if have is None:
            problems.append(f"{name} {version} is not installed")
        elif normalise_version(have) != normalise_version(version):
            problems.append(f"{name}: locked {version}, installed {have}")
    return problems


def remove_venv(path: Path) -> None:
    """Delete the environment folder. Refuses anything that is not a real folder inside HERE.

    A symbolic link is removed as a link only, never followed, so a link cannot
    make this delete something elsewhere.
    """
    if path.is_symlink():
        path.unlink()
        return
    if path.parent != HERE or path.name != ".venv":
        raise RuntimeError(f"refusing to delete {path}")
    shutil.rmtree(path)


def run_streamed(command: List[str], cwd: Path) -> int:
    """Run a command and let its output show on the terminal. Return its exit code."""
    say("  $ " + " ".join(command))
    return subprocess.call(command, cwd=str(cwd))


def build_environment(python: str, system: str, lock: Path, force: bool) -> int:
    """Create .venv (or reuse it) and install the lock file. Return 0 on success."""
    venv_python = VENV / "bin" / "python"
    if VENV.exists() and force:
        say("Removing the old .venv (--force).")
        remove_venv(VENV)
    if VENV.exists():
        version = venv_version(venv_python)
        if version != _wanted_python:
            built = f"{version[0]}.{version[1]}" if version else "a version that could not be read"
            return fail(f".venv was built with Python {built}, not {_wanted_python[0]}.{_wanted_python[1]}. "
                        "Run again with --force to rebuild it.")
        say("Reusing .venv (built with the right Python).")
    else:
        say(f"Creating .venv with {python}.")
        code = run_streamed([python, "-m", "venv", str(VENV)], HERE)
        if code != 0:
            return fail("could not create .venv. On Debian or Ubuntu, install the venv "
                        "module first: sudo apt install python3.14-venv")
    # pip is NOT upgraded: the pip that came with Python is the one that checks the hashes below, and
    # an upgrade of pip would first download an unchecked program from whatever index is set
    # (PIP_INDEX_URL, pip.conf) and then trust it to enforce --require-hashes.
    # --require-hashes: pip refuses any download whose hash does not match the lock file.
    # --only-binary=:all:: pip never builds a library from source, because a build would first download
    # build tools (setuptools, wheel ...) that the lock file does not hash. Every locked library has a wheel.
    if run_streamed([str(venv_python), "-m", "pip", "install", "--require-hashes", "--only-binary=:all:",
                     "--disable-pip-version-check", "--no-input", "-r", str(lock)], HERE) != 0:
        return fail(f"installing {lock.name} failed (see the messages above). Nothing else was changed.")
    return 0


def verify_environment(lock: Path, venv_python: Path) -> int:
    """Check the installed libraries against the lock file and pip's own consistency check. Return 0 if fine."""
    locked = parse_lock(lock)
    installed = installed_versions(venv_python)
    if installed is None:
        return fail("could not list the installed libraries in .venv")
    problems = lock_mismatches(locked, installed)
    if problems:
        for line in problems:
            say(f"  [MISMATCH] {line}")
        return fail("the installed libraries do not match the lock file")
    say(f"  [ok] all {len(locked)} locked libraries are installed at the locked versions")
    if run_streamed([str(venv_python), "-m", "pip", "check"], HERE) != 0:
        return fail("pip check found broken requirements (see above)")
    return 0


def make_launcher_executable() -> None:
    """Make ./ytmusic runnable. Zip files and some copies lose this bit."""
    launcher = HERE / "ytmusic"
    if launcher.is_file() and not launcher.is_symlink():
        launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# ---- Application menu entry (Linux only) -----------------------------------
#
# A desktop entry is a small text file in ~/.local/share/applications. The
# desktop reads it to show the app in its menu. It is written for your own
# account only (no sudo). The file carries a marker line, so this script can
# tell its own file from one you made, and it never overwrites or deletes the
# other kind.

DESKTOP_FILE_NAME = "ytmusic-cli.desktop"
DESKTOP_MARKER = "Written by install.py (YouTube Music CLI)"
ICON_FILE_NAME = "ytmusic-cli.svg"
# Characters a .desktop Exec or Path line cannot carry safely. They are refused
# rather than escaped, so a folder with one of them in its name gets a clear message.
UNSAFE_DESKTOP_CHARACTERS = "\n\r\x00\"\\`$%"


def desktop_entry_path(home: Path) -> Path:
    """Where the application menu entry lives for this user."""
    return home / ".local" / "share" / "applications" / DESKTOP_FILE_NAME


def home_folder() -> Optional[Path]:
    """The user's home folder, or None when the system does not name one."""
    try:
        home = Path.home()
    except RuntimeError:
        return None
    return home if home.is_dir() else None


# The largest entry file this script will open to read its marker. A real entry is about 400 bytes.
MAX_ENTRY_BYTES = 64 * 1024


def _is_ours(path: Path) -> bool:
    """True when the file exists, is a plain file of sane size, and carries this script's marker.

    The size is checked before reading, so a huge file planted at the entry's place
    is never loaded into memory.
    """
    if path.is_symlink() or not path.is_file():
        return False
    try:
        if path.stat().st_size > MAX_ENTRY_BYTES:
            return False
        return DESKTOP_MARKER in path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def _folder_chain_is_safe(home: Path, folder: Path) -> Optional[str]:
    """Return why the folder chain from home to folder cannot be used, or None when it is safe.

    Every folder that exists on the way must be a real folder (not a link) that
    belongs to your account, so nothing outside your home is written to.
    """
    uid = os.getuid() if hasattr(os, "getuid") else None
    current = home
    for part in folder.relative_to(home).parts:
        current = current / part
        if current.is_symlink():
            return f"{current} is a link"
        if current.exists():
            if not current.is_dir():
                return f"{current} is not a folder"
            if uid is not None and current.stat().st_uid != uid:
                return f"{current} belongs to another account"
    return None


def _refresh_menu(folder: Path) -> None:
    """Ask the desktop to re-read the applications folder, if the tool for it is installed."""
    tool = shutil.which("update-desktop-database")
    if tool is None:
        say("  (update-desktop-database is not installed, so the menu may take a while to show the entry)")
        return
    done = subprocess.run([tool, str(folder)], capture_output=True, text=True, timeout=60)
    if done.returncode != 0:
        say(f"  [warning] update-desktop-database failed: {done.stderr.strip() or 'no message'}")


def desktop_entry_text(folder: Path, launcher: Path, icon: Path) -> str:
    """The text of the .desktop file. Every value is checked first by write_desktop_entry."""
    # Exec takes the launcher in double quotes; the unsafe characters were refused already.
    return "\n".join([
        "[Desktop Entry]",
        f"# {DESKTOP_MARKER}. Remove it with: python3 install.py --remove-desktop",
        "Type=Application",
        "Name=YouTube Music CLI",
        "Comment=Search, play and download from YouTube Music",
        f'Exec="{launcher}" gui',
        f"Path={folder}",
        f"Icon={icon}",
        "Terminal=false",
        "StartupNotify=false",
        "Categories=Audio;Music;",
        "",
    ])


def write_desktop_entry(home: Path, system: str) -> int:
    """Write the application menu entry for this package. Return 0 on success."""
    if system != "linux":
        return fail("the application menu entry is for Linux desktops only")
    launcher = HERE / "ytmusic"
    icon = HERE / "assets" / ICON_FILE_NAME
    if not launcher.is_file():
        return fail("the ytmusic launcher is missing; the package is incomplete")
    if not os.access(launcher, os.X_OK):
        return fail("ytmusic is not executable; run: chmod +x ytmusic (or python3 install.py)")
    if not icon.is_file():
        return fail(f"assets/{ICON_FILE_NAME} is missing; the package is incomplete")
    for value in (str(HERE), str(launcher), str(icon)):
        bad = sorted(set(value) & set(UNSAFE_DESKTOP_CHARACTERS))
        if bad:
            return fail(f"the folder path {value!r} has characters an application menu entry cannot "
                        f"hold ({' '.join(repr(c) for c in bad)}); move the package to a plainer path")
    dest = desktop_entry_path(home)
    unsafe = _folder_chain_is_safe(home, dest.parent)
    if unsafe:
        return fail(f"{unsafe}; the menu entry was not written. Fix that folder, then run this again")
    if dest.is_symlink():
        return fail(f"{dest} is a link; it was left alone. Remove it yourself, then run this again")
    if dest.exists() and not _is_ours(dest):
        return fail(f"{dest} exists and was not written by this tool; it was left alone")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".ytmusic-cli-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(desktop_entry_text(HERE, launcher, icon))
            os.chmod(temp_name, 0o644)
            os.replace(temp_name, dest)
        except BaseException:
            # Never leave a half-written temporary file behind.
            if os.path.exists(temp_name):
                os.unlink(temp_name)
            raise
    except OSError as exc:
        return fail(f"could not write {dest}: {exc}")
    say(f"  [ok]      Application menu entry written: {dest}")
    _refresh_menu(dest.parent)
    return 0


def remove_desktop_entry(home: Path, system: str) -> int:
    """Delete the application menu entry this script wrote. Return 0 when it is gone or was never there."""
    if system != "linux":
        return fail("the application menu entry is for Linux desktops only")
    dest = desktop_entry_path(home)
    unsafe = _folder_chain_is_safe(home, dest.parent)
    if unsafe:
        return fail(f"{unsafe}; nothing was removed")
    if dest.is_symlink():
        return fail(f"{dest} is a link; it was left alone. Remove it yourself")
    if not dest.exists():
        say("  No application menu entry to remove.")
        return 0
    if not _is_ours(dest):
        return fail(f"{dest} was not written by this tool; it was left alone")
    try:
        dest.unlink()
    except OSError as exc:
        return fail(f"could not remove {dest}: {exc}")
    say(f"  [ok]      Removed the application menu entry: {dest}")
    _refresh_menu(dest.parent)
    return 0


# ---- macOS application bundle (--app, --remove-app) ------------------------
#
# A macOS app is a folder whose name ends in .app, with a fixed layout. This
# writes a small one into ~/Applications. Its program is a short shell script
# that starts the window through this package's launcher, so the app always
# runs the code you updated with git.
#
# No developer account, signature or notarisation is used. A bundle made on
# your own Mac is not marked as downloaded, so macOS opens it directly. A copy
# sent to another Mac is marked as downloaded, and macOS will ask for approval
# there (QUICK START.md explains it).
#
# Info.plist carries this script's bundle identifier. That is how the script
# tells its bundle from one you made, so it never changes or deletes the other kind.

APP_NAME = "YouTube Music CLI.app"
APP_BUNDLE_ID = "local.ytmusic-cli.launcher"
APP_EXECUTABLE = "ytmusic-gui"
APP_LOG_NAME = "ytmusic-cli-app.log"
APP_MESSAGE = ("Could not start. The package folder may have moved, or its setup may be "
               "incomplete. Run python3 install.py in the package folder, then install.py --app again.")
# The largest Info.plist this script will open to read its identifier.
MAX_PLIST_BYTES = 64 * 1024


def app_bundle_path(home: Path) -> Path:
    """Where the application bundle lives for this user."""
    return home / "Applications" / APP_NAME


def package_version() -> Optional[str]:
    """The three-number version at the start of the macOS entry file's name, or None."""
    entry = find_entry(HERE, SYSTEMS["macos"]["suffix"])
    if entry is None:
        return None
    stem = entry.name[: -len(SYSTEMS["macos"]["suffix"])]
    return stem if re.fullmatch(r"\d+(\.\d+)+", stem) else None


def app_info_plist(version: str) -> Dict[str, object]:
    """The contents of Info.plist. The identifier is what this script checks for."""
    return {
        "CFBundleName": "YouTube Music CLI",
        "CFBundleDisplayName": "YouTube Music CLI",
        "CFBundleIdentifier": APP_BUNDLE_ID,
        "CFBundleExecutable": APP_EXECUTABLE,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSApplicationCategoryType": "public.app-category.music",
        "NSHighResolutionCapable": True,
    }


def app_script_text(launcher: Path, python: Path) -> str:
    """The app's program. Every path is shell-quoted; a missing setup shows a dialog, never silence."""
    log = '"$HOME/Library/Logs/' + APP_LOG_NAME + '"'
    return "\n".join([
        "#!/bin/sh",
        "# Written by install.py (YouTube Music CLI). Starts the window from the package folder.",
        "# Remove it with: python3 install.py --remove-app",
        f"LAUNCHER={shlex.quote(str(launcher))}",
        f"PYTHON={shlex.quote(str(python))}",
        'if [ ! -x "$LAUNCHER" ] || [ ! -x "$PYTHON" ]; then',
        f'    echo "YouTube Music CLI: {APP_MESSAGE}" >&2',
        f"    osascript -e 'display alert \"YouTube Music CLI\" message \"{APP_MESSAGE}\"' "
        ">/dev/null 2>&1 || true",
        "    exit 1",
        "fi",
        "# Errors from the window go to a log, because Finder hides a program's output.",
        f"exec \"$LAUNCHER\" gui 2>>{log}",
        "",
    ])


def _is_our_bundle(path: Path) -> bool:
    """True when path is a real folder whose Info.plist carries this script's bundle identifier.

    The size is checked before reading, so a huge file is never loaded.
    """
    if path.is_symlink() or not path.is_dir():
        return False
    plist = path / "Contents" / "Info.plist"
    if plist.is_symlink() or not plist.is_file():
        return False
    try:
        if plist.stat().st_size > MAX_PLIST_BYTES:
            return False
        with plist.open("rb") as handle:
            data = plistlib.load(handle)
    except (OSError, ValueError, ExpatError):
        return False
    return isinstance(data, dict) and data.get("CFBundleIdentifier") == APP_BUNDLE_ID


def write_app_bundle(home: Path, system: str) -> int:
    """Write the macOS application bundle into ~/Applications. Return 0 on success."""
    if system != "macos":
        return fail("the application bundle is for macOS only")
    launcher = HERE / "ytmusic"
    # Read from HERE at call time (not the module-level VENV), so the package folder is always the one in use.
    python = HERE / ".venv" / "bin" / "python"
    if not launcher.is_file():
        return fail("the ytmusic launcher is missing; the package is incomplete")
    if not os.access(launcher, os.X_OK):
        return fail("ytmusic is not executable; run: chmod +x ytmusic (or python3 install.py)")
    if not python.is_file():
        return fail("the private environment is not set up; run python3 install.py first, then run --app again")
    version = package_version()
    if version is None:
        return fail("the entry file name does not give a version (NNN_Mac.py); the package is incomplete")
    if any(char in str(HERE) for char in "\n\r\x00"):
        return fail("the package path has a line break in it; move the package to a plainer path")
    dest = app_bundle_path(home)
    unsafe = _folder_chain_is_safe(home, dest.parent)
    if unsafe:
        return fail(f"{unsafe}; the app was not written. Fix that folder, then run this again")
    if dest.is_symlink():
        return fail(f"{dest} is a link; it was left alone. Remove it yourself, then run this again")
    if os.path.lexists(dest) and not _is_our_bundle(dest):
        return fail(f"{dest} exists and was not written by this tool; it was left alone")
    temp: Optional[Path] = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Build the whole bundle in a new folder first, then swap it in, so a
        # failure part-way never leaves a broken app behind.
        temp = Path(tempfile.mkdtemp(dir=str(dest.parent), prefix=".ytmusic-app-"))
        contents = temp / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        with (contents / "Info.plist").open("wb") as handle:
            plistlib.dump(app_info_plist(version), handle)
        script = contents / "MacOS" / APP_EXECUTABLE
        script.write_text(app_script_text(launcher, python), encoding="utf-8")
        os.chmod(script, 0o755)
        os.chmod(temp, 0o755)
        if os.path.lexists(dest):
            shutil.rmtree(dest)
        os.replace(temp, dest)
        temp = None
    except OSError as exc:
        return fail(f"could not write {dest}: {exc}")
    finally:
        if temp is not None:
            shutil.rmtree(temp, ignore_errors=True)
    say(f"  [ok]      App written: {dest}")
    say(f"  Open it from Finder or Spotlight. If it does not open, read ~/Library/Logs/{APP_LOG_NAME}")
    return 0


def remove_app_bundle(home: Path, system: str) -> int:
    """Delete the application bundle this script wrote. Return 0 when it is gone or was never there."""
    if system != "macos":
        return fail("the application bundle is for macOS only")
    dest = app_bundle_path(home)
    unsafe = _folder_chain_is_safe(home, dest.parent)
    if unsafe:
        return fail(f"{unsafe}; nothing was removed")
    if dest.is_symlink():
        return fail(f"{dest} is a link; it was left alone. Remove it yourself")
    if not os.path.lexists(dest):
        say("  No application to remove.")
        return 0
    if not _is_our_bundle(dest):
        return fail(f"{dest} was not written by this tool; it was left alone")
    try:
        shutil.rmtree(dest)
    except OSError as exc:
        return fail(f"could not remove {dest}: {exc}")
    say(f"  [ok]      Removed the application: {dest}")
    return 0


def parse_args(argv: List[str]) -> Optional[Dict[str, bool]]:
    """Read the options. Returns a dict of flags, or None after printing a usage error."""
    flags = {"check": False, "force": False, "selfcheck": False,
             "desktop": False, "remove_desktop": False, "app": False, "remove_app": False}
    for arg in argv:
        if arg in ("--check", "--force", "--selfcheck", "--desktop", "--app"):
            flags[arg[2:]] = True
        elif arg == "--remove-desktop":
            flags["remove_desktop"] = True
        elif arg == "--remove-app":
            flags["remove_app"] = True
        elif arg in ("-h", "--help"):
            say(__doc__ or "")
            raise SystemExit(0)
        else:
            print(f"ERROR: unknown option {arg!r}. Use --help.", file=sys.stderr)
            return None
    return flags


def main(argv: List[str]) -> int:
    """Run the whole install. Return the exit code."""
    flags = parse_args(argv)
    if flags is None:
        return 2
    if refuse_root():
        return fail("do not run this as root (sudo). Run it as your own user; "
                    "the private setup must belong to your account.")
    system = current_system()
    if system is None:
        return fail(f"this package supports Linux and macOS, not {sys.platform}")
    if flags["app"] or flags["remove_app"]:
        if system != "macos":
            return fail("--app and --remove-app are for macOS only")
        home = home_folder()
        if home is None:
            return fail("could not find your home folder (HOME is not set to a folder)")
        if flags["remove_app"]:
            return remove_app_bundle(home, system)
        return write_app_bundle(home, system)
    if flags["desktop"] or flags["remove_desktop"]:
        if system != "linux":
            return fail("--desktop and --remove-desktop are for Linux desktops only")
        home = home_folder()
        if home is None:
            return fail("could not find your home folder (HOME is not set to a folder)")
        if flags["remove_desktop"]:
            return remove_desktop_entry(home, system)
    entry = find_entry(HERE, SYSTEMS[system]["suffix"])
    if entry is None:
        return fail(f"no single {SYSTEMS[system]['suffix']} entry file found next to install.py")
    lock = HERE / SYSTEMS[system]["lock"]
    if not lock.is_file():
        return fail(f"{lock.name} is missing; the package is incomplete")
    global _wanted_python, _wanted_mpv
    mpv_override, python_override, override_notes = read_overrides()
    for line in override_notes:
        say(f"  [ignored] {line}")
    local = HERE / LOCAL_LOCK_NAME
    if os.path.lexists(local):
        bad = local_lock_problem(local)
        if bad:
            return fail(f"{local.name} {bad}, so it was NOT used. Fix it or delete it, then run this again.")
        lock = local
        say(f"  [YOURS]   installing from YOUR lock {local.name}, not the project's {SYSTEMS[system]['lock']} "
            "(hashes are still required; updates never change it)")
    if python_override is not None:
        if lock is not local:
            return fail("overrides.toml asks for another Python, which needs a local lock of your own "
                        "(python tools/lock_dependencies.py --local). Nothing was changed.")
        _wanted_python = (python_override[0], python_override[1])
        say(f"  [YOURS]   Python {_wanted_python[0]}.{_wanted_python[1]} (overrides.toml)")
    if mpv_override is not None:
        _wanted_mpv = (mpv_override[0], mpv_override[1], mpv_override[2])
        say(f"  [YOURS]   mpv minimum {'.'.join(map(str, _wanted_mpv))} (overrides.toml)"
            + ("; mpv older than 0.42.0 still warns at every start" if _wanted_mpv < MIN_MPV else ""))

    say(f"YouTube Music CLI setup on {SYSTEMS[system]['label']} ({HERE})")
    programs_ok = print_prerequisites(check_prerequisites(system))
    python = find_python()
    if python is None:
        say(f"  [MISSING] Python {_wanted_python[0]}.{_wanted_python[1]} (another version does not work with the lock file). Install it "
            "(python.org, Homebrew, or: uv python install 3.14), then run this again.")
    else:
        say(f"  [ok]      Python for the environment: {python}")
    cpu = cpu_problem(system, platform.machine())
    if cpu is not None:
        say(f"  [WRONG]   {cpu}")
    if flags["check"]:
        venv_python = VENV / "bin" / "python"
        if VENV.exists():
            say(f"  .venv exists; Python {venv_version(venv_python)}")
        else:
            say("  .venv does not exist yet (run without --check to create it)")
        return 0 if (programs_ok and python is not None and cpu is None) else 1
    if not programs_ok:
        return fail("install the required program(s) above, then run this again")
    if python is None:
        return fail(f"Python {_wanted_python[0]}.{_wanted_python[1]} is needed")
    if cpu is not None:
        return fail(cpu)
    if python != sys.executable:
        # Run the rest with the newer Python, so the environment is built with it.
        return subprocess.call([python, str(Path(__file__).resolve()), *argv], cwd=str(HERE))

    code = build_environment(python, system, lock, flags["force"])
    if code != 0:
        return code
    code = verify_environment(lock, VENV / "bin" / "python")
    if code != 0:
        return code
    make_launcher_executable()
    if flags["desktop"]:
        code = write_desktop_entry(home, system)
        if code != 0:
            return code
    say("")
    say("Setup complete. Try:")
    say('  ./ytmusic search "daft punk"')
    say("  ./ytmusic gui")
    say("  ./ytmusic selfcheck     (runs the offline self-check)")
    say("Guide: QUICK START.md (troubleshooting, updates, removal). Overview: README.md")
    if flags["selfcheck"]:
        self_test = HERE / "tests" / "stress_15_4_1.py"
        if not self_test.is_file():
            return fail("tests/stress_15_4_1.py is missing; the package is incomplete")
        say("")
        say("Running the offline self-check ...")
        return run_streamed([str(VENV / "bin" / "python"), str(self_test), "--quick", "--offline"], HERE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
