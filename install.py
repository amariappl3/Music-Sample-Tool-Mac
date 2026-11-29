#!/usr/bin/env python3
"""install.py: set up the YouTube Music CLI on a new machine (option 2 of QUICK START.md).

What it does, in order:

  1. Refuses to run as root (a private setup must belong to your account).
  2. Finds the entry file and the lock file for this system (Linux or Mac).
  3. Checks the system programs and window libraries, and says what is
     missing with the command that installs it. It never runs sudo or
     Homebrew itself: those change the whole system, so you run them.
  4. Finds Python 3.14 or newer (re-running itself with it if needed).
  5. Creates the private environment, .venv, next to this file.
  6. Upgrades pip inside that environment.
  7. Installs exactly the libraries in the lock file, refusing any file
     whose SHA-256 hash does not match (pip --require-hashes).
  8. Checks that the installed versions are the locked ones (pip list),
     and that the installed libraries have no broken requirements (pip check).
  9. Makes the ytmusic launcher executable and, with --selfcheck, runs the
     offline self-check.

Usage (from the folder that holds this file):

    python3 install.py              install (safe to run again)
    python3 install.py --check      report only; change nothing
    python3 install.py --force      delete .venv and build it again
    python3 install.py --selfcheck  also run the offline self-check

Exit codes: 0 done, 1 something is missing or failed, 2 bad arguments.

Standard library only, and written to run on older Pythons too, so that it
can say "install Python 3.14" instead of failing with a syntax error.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
VENV = HERE / ".venv"
MIN_PYTHON = (3, 14)
# The launcher and the lock file for each system. The entry file is found by
# its suffix, so the version number in its name does not matter here.
SYSTEMS = {
    "linux": {"suffix": "_Linux.py", "lock": "requirements.lock", "label": "Linux"},
    "macos": {"suffix": "_Mac.py", "lock": "requirements-macos.lock", "label": "macOS"},
}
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
# The oldest mpv the tool accepts (CVE-2026-123095 is fixed from 0.42.0). The same value
# as constants.py _MIN_MPV_VERSION; tests/test_14_install.py checks that they agree.
MIN_MPV = (0, 42, 0)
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
    if version < MIN_MPV:
        return (f"version {shown} is older than {'.'.join(str(p) for p in MIN_MPV)}; "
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


def find_python() -> Optional[str]:
    """Return a Python 3.14 or newer to build the environment with, or None.

    The running Python is used when it is new enough. Otherwise the search
    looks for python3.14 on PATH (Homebrew and python.org put it there).
    """
    if sys.version_info[:2] >= MIN_PYTHON:
        return sys.executable
    for name in ("python3.14", "python3.15", "python3.16"):
        found = shutil.which(name)
        if found:
            return found
    return None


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
    """Return a readable line for each locked library that is missing or has another version."""
    problems = []
    for name, version in sorted(locked.items()):
        have = installed.get(name)
        if have is None:
            problems.append(f"{name} {version} is not installed")
        elif have != version:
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
    """Create .venv (or reuse it), upgrade pip, and install the lock file. Return 0 on success."""
    venv_python = VENV / "bin" / "python"
    if VENV.exists() and force:
        say("Removing the old .venv (--force).")
        remove_venv(VENV)
    if VENV.exists():
        version = venv_version(venv_python)
        if version is None or version < MIN_PYTHON:
            return fail(f".venv was built with Python {version}, which is older than "
                        f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}. Run again with --force to rebuild it.")
        say("Reusing .venv (built with the right Python).")
    else:
        say(f"Creating .venv with {python}.")
        code = run_streamed([python, "-m", "venv", str(VENV)], HERE)
        if code != 0:
            return fail("could not create .venv. On Debian or Ubuntu, install the venv "
                        "module first: sudo apt install python3.14-venv")
    # pip is not in the lock file. Upgrading it is the usual first step of any install.
    if run_streamed([str(venv_python), "-m", "pip", "install", "--upgrade", "pip",
                     "--disable-pip-version-check", "--no-input"], HERE) != 0:
        return fail("could not upgrade pip inside .venv (see the messages above)")
    # --require-hashes: pip refuses any download whose hash does not match the lock file.
    if run_streamed([str(venv_python), "-m", "pip", "install", "--require-hashes",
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


def parse_args(argv: List[str]) -> Optional[Dict[str, bool]]:
    """Read the options. Returns a dict of flags, or None after printing a usage error."""
    flags = {"check": False, "force": False, "selfcheck": False}
    for arg in argv:
        if arg in ("--check", "--force", "--selfcheck"):
            flags[arg[2:]] = True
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
    entry = find_entry(HERE, SYSTEMS[system]["suffix"])
    if entry is None:
        return fail(f"no single {SYSTEMS[system]['suffix']} entry file found next to install.py")
    lock = HERE / SYSTEMS[system]["lock"]
    if not lock.is_file():
        return fail(f"{lock.name} is missing; the package is incomplete")

    say(f"YouTube Music CLI setup on {SYSTEMS[system]['label']} ({HERE})")
    programs_ok = print_prerequisites(check_prerequisites(system))
    python = find_python()
    if python is None:
        say(f"  [MISSING] Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer. Install it "
            "(python.org, Homebrew, or: uv python install 3.14), then run this again.")
    else:
        say(f"  [ok]      Python for the environment: {python}")
    if flags["check"]:
        venv_python = VENV / "bin" / "python"
        if VENV.exists():
            say(f"  .venv exists; Python {venv_version(venv_python)}")
        else:
            say("  .venv does not exist yet (run without --check to create it)")
        return 0 if (programs_ok and python is not None) else 1
    if not programs_ok:
        return fail("install the required program(s) above, then run this again")
    if python is None:
        return fail(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is needed")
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
    say("")
    say("Setup complete. Try:")
    say('  ./ytmusic search "daft punk"')
    say("  ./ytmusic gui")
    say("  ./ytmusic selfcheck     (runs the offline self-check)")
    say("Guide: QUICK START.md (troubleshooting, updates, removal). Overview: README.md")
    if flags["selfcheck"]:
        self_test = HERE / "tests" / "stress_14_4_8.py"
        if not self_test.is_file():
            return fail("tests/stress_14_4_8.py is missing; the package is incomplete")
        say("")
        say("Running the offline self-check ...")
        return run_streamed([str(VENV / "bin" / "python"), str(self_test), "--quick", "--offline"], HERE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
