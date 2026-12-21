#!/usr/bin/env python3
"""stress_15_4_6.py — one program that stress-tests everything in 15.4.6.

RUN (as your normal account, in the venv you use for the tool):
    python tests/stress_15_4_6.py                 everything offline (about 3-5 minutes)
    python tests/stress_15_4_6.py --quick         fewer repetitions (about 1-2 minutes)
    python tests/stress_15_4_6.py --real          also the old real-environment check
                                            (real mpv, your runtime folder)
    python tests/stress_15_4_6.py --real --network   ... plus real YouTube: search,
                                            play and one download
    python tests/stress_15_4_6.py --network       also H15: YouTube's sign-in wording
                                            is still one the tool recognises
    python tests/stress_15_4_6.py --offline       use no network at all (skips H14)
    python tests/stress_15_4_6.py --only C,D      just some sections (letters below)
    python tests/stress_15_4_6.py --log out.txt   also save the full report and every
                                            old suite's raw output to a file
Run it from the project folder (YTMusicToolFiles/Final). It finds 15.4.6 by
itself: one folder up from this file (tests/), or this file's own folder.
Your old suites are in tests/legacy (or pass --legacy DIR); the adapter,
compat_single_module.py, is next to this file. tests/legacy/retired holds
suites that newer ones replace; they are not run.

SAFE TO RUN
    Everything happens in throw-away folders (HOME, runtime folder, music
    library), so your real settings, saved logins, keyring, queue, library
    and your own gpg-agent are never touched. One short-lived folder,
    .t13-XXXX, is made inside 15.4.6/ for the checks that need a folder of
    yours outside /tmp. All are deleted at the end. No network is used
    unless you pass --network, with ONE exception: H14 (pip-audit, known
    holes in your libraries) runs whenever pypi.org can be reached, because
    a security check that is skipped by default is easy to forget.
    --offline turns that off too.

SECTIONS (each result line starts with its letter and number)
    S  Setup: what is installed (mpv, yt-dlp, gpg, ...)
    A  Code integrity: entry check, every module on its own and in random
       orders, every function documented, no risky calls
    B  Command line: every 12.2.1 command exists, every help topic prints,
       hundreds of hostile arguments never crash or echo escape codes;
       `convert` refusals (no files, missing file, mistyped ~name, bad
       options) are sentences with the right exit code, never a traceback
    C  Input cleaning under fuzz: thousands of hostile strings through the
       functions that clean titles, file names, links and IDs, and the
       converter's file finder and option checker (C13-C15); what is kept of
       a yt-dlp answer never holds a cookie, the 30-minute lifetime with a
       login, and the demuxer name ffmpeg is pinned to (review L1, L4)
    D  Files under load: many processes writing the queue and the library
       index at once; damaged or hostile files on disk
    E  Logins: `cookies keep` (gpg-agent), repeated and parallel unlocks,
       the built-in self-test, file permissions
    F  Browser check: ownership rules, every program in /usr/bin, long
       symlink chains, the browser start environment
    G  mpv's private folders and sockets, many at once; many yt-dlp
       children at once, each isolated and given only the listed environment
       variables (review L2); the account on the other end of a socket
       (review I3: the Mac refuses another account)
    H  15.4.6_Mac.py refusing code another account could change; libraries
       checked before loading; the launcher refusing a Python another account
       could swap (review L5); ffmpeg refusing playlists and streams posing
       as audio (review L4); the developer tools' committed lock and the CI
       installing from it (review L3); installed libraries match requirements.lock;
       H14 known holes in them (pip-audit, whenever pypi.org is reachable);
       H15 YouTube's sign-in wording still recognised (with --network)
    I  Background downloader: start/stop cycles, many status calls at once
    J  Speed: start-up time per command (and against 12.2.1 if found), and
       that a command loads only the modules it needs
       ... plus tests/test_14_speed.py: a local track starting to play, the
       skip, encoding a 3-minute track, re-tagging (with --network a real
       search and download); slow is a WARN, not a FAIL; and
       tests/test_speed_floor.py: the playback and sign-in speed changes,
       each step timed against its measured floor
    R  Readability: every module and function described, module sizes
    L  Your old suites (tests/legacy), run unchanged through the
       adapter; checks that only applied to an older version are shown as
       OBSOLETE, not FAIL
       ... plus tests/test_14_speed.py: a local track starting to play, the
       skip, encoding a 3-minute track, re-tagging (with --network a real
       search and download); slow is a WARN, not a FAIL
    U  15.4.6: the shared core (tests/test_14_core.py), anonymous-first
       logins (tests/test_14_logins.py) and the window
       (tests/test_14_gui.py, skipped without PySide6), the Mac support
       (tests/test_14_macos.py: simulated on Linux, live on a Mac); YouTube
       Music, yt-dlp and AcoustID answers replayed offline, damaged answers
       included (tests/test_14_youtube.py; a WARN asks you to refresh the
       real recordings: python tools/record_fixtures.py); saved cookie
       profiles, encrypted (tests/test_14_profiles.py) and YTMUSIC_TRACE
       (tests/test_14_trace.py), both 12.1.10's checks brought up to date;
       the review fixes (tests/test_14_fixes.py: silent errors, stray mpv
       cleanup, untrusted input, the mpv version guard);
       the converter with real ffmpeg: every format pair, Keep/Replace
       (tests/test_14_convert.py), its window page (test_14_convert_gui.py)
       and its hardening (test_14_convert_harden.py: the reaper for
       unfinished files, output caps, a swapped source, hostile names,
       fuzz, a real Stop, a SIGKILLed run, several processes at once, the
       per-file lock);
       playing a track also queues it, with a real mpv
       (tests/test_14_play_queue.py: the saved queue and mpv's playlist
       stay one list; `play --no-queue`; a queue that cannot be saved);
       right-click Copy ID / Copy link (tests/test_14_copy.py); the
       installer, help docs, desktop entry and version bump
       (test_14_install.py, test_14_docs.py, test_14_bump.py); the answer words of download questions
       (test_14_answers.py), Ctrl-C and interrupts (test_14_interrupts.py),
       job logs (test_14_job_logs.py), notes (test_14_notes.py), the call
       budget with many programs at once (test_14_tracker.py), podcasts and
       episodes (test_14_podcasts.py) and the
       15.4.6 checks that need a real gpg (tests/test_15_4_6.py); the review
       podcast, --order and security fixes, and the window's popups keeping
       to the screen (tests/test_15_4_6_review.py); the fixes
       of the code review (tests/test_14_review_fixes.py: cookie copies only
       in memory, stop with waiting questions, an unsaved job report, Play
       queue next to an added entry, queue remove and mpv, the installer's
       Python and CPU rules, two downloads of one title, unpredictable
       temporary names, reaping, descriptors, the tracker's errors, threads);
       the update command and its engine (tests/test_updates.py: the gates,
       signed commits only, install of the checked commit, rollback, timeouts,
       exit codes); `gui` without a desktop; the window's code checked at
       start; the command line never loads the window

YOUR POINTS A-D
    The summary ends with a scorecard that adds the sections up under the
    four goals of this project: A works with no silent errors (sections
    A B D I L U), B runs quickly (J), C is easy to follow (R), D is secure
    and hardened (C E F G H).

READING THE OUTPUT
    PASS / FAIL / SKIP / WARN per check, with the time it took. A FAIL
    shows why underneath. WARN is something to look at that is not wrong
    (for example a slow start). The summary table at the end gives the
    totals per section. Exit code 0 only when nothing FAILED.
"""
import argparse
import ast
import contextlib
import io
import json
import os
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

# ---------------------------------------------------------------- options
ap = argparse.ArgumentParser(description="Stress test for 15.4.6 (see the top of this file).")
ap.add_argument("project", nargs="?", help="folder holding 15.4.6_Mac.py and ytmusic_cli/ "
                "(default: one folder up from this file)")
ap.add_argument("--quick", action="store_true", help="fewer repetitions")
ap.add_argument("--real", action="store_true", help="also run the old real-environment check")
ap.add_argument("--network", action="store_true",
                help="also real YouTube checks (H15; with --real, the old suites' too)")
ap.add_argument("--offline", action="store_true",
                help="no network at all: also skip H14 (pip-audit), which otherwise runs when it can")
ap.add_argument("--legacy", help="folder with the old tests (default: tests/legacy)")
ap.add_argument("--only", help="comma-separated section letters, e.g. C,D,L")
ap.add_argument("--log", help="also write the full report (and raw old-suite output) here")
ap.add_argument("--no-color", action="store_true", help="plain text even in a terminal")
ap.add_argument("--seed", type=int, default=13, help="random seed for the fuzz sections (default 13)")
OPT = ap.parse_args()

_HERE = Path(__file__).resolve().parent


def _holds_13(folder: Path) -> bool:
    """True if `folder` has 15.4.6_Mac.py and the ytmusic_cli folder."""
    return (folder / "15.4.6_Mac.py").is_file() and (folder / "ytmusic_cli").is_dir()


# 15.4.6 is the folder given, else this file's own folder, else the one above it.
PROJECT = (Path(OPT.project).resolve() if OPT.project
           else next((f for f in (_HERE, _HERE.parent) if _holds_13(f)), _HERE))
ENTRY = PROJECT / "15.4.6_Mac.py"
# The lock this system uses (14.1.3_Mac): a Mac has its own, made on the Mac.
LOCK_NAME = "requirements-macos.lock" if sys.platform == "darwin" else "requirements.lock"
# The adapter for the old suites: next to this file, or in any tests* folder of the project.
ADAPTER = next((p for p in [_HERE / "compat_single_module.py",
                            *sorted(PROJECT.glob("tests*/compat_single_module.py"))] if p.is_file()),
               PROJECT / "tests" / "compat_single_module.py")
if not _holds_13(PROJECT):
    sys.exit(f"{PROJECT} does not hold 15.4.6_Mac.py and ytmusic_cli/.\n"
             "Pass the folder that does, e.g.:  python tests/stress_15_4_6.py ~/path/to/folder")
if os.getuid() == 0:
    sys.exit("Run this as your normal account, not root: the ownership checks need it.")
ONLY = set((OPT.only or "SABCDEFGHIJRLU").upper().replace(",", ""))
REPS = {"fuzz": 400 if OPT.quick else 3000, "cli_values": 8 if OPT.quick else 24,
        "workers": 4 if OPT.quick else 8, "per_worker": 10 if OPT.quick else 25,
        "unlocks": 8 if OPT.quick else 30, "threads": 3 if OPT.quick else 6,
        "dl_cycles": 1 if OPT.quick else 3, "status_calls": 6 if OPT.quick else 20,
        "timing": 5 if OPT.quick else 10, "mpv_dirs": 15 if OPT.quick else 50}
RNG = random.Random(OPT.seed)
REAL_ENV = dict(os.environ)                       # kept for the old real-environment check

# ---------------------------------------------------------------- output
COLOR = sys.stdout.isatty() and not OPT.no_color
C = {"PASS": "\033[32m", "FAIL": "\033[1;31m", "SKIP": "\033[33m", "WARN": "\033[35m",
     "OBSOLETE": "\033[36m", "H": "\033[1;34m", "DIM": "\033[2m", "END": "\033[0m"}
LOG_LINES: list[str] = []
RAW_LOGS: list[tuple[str, str]] = []
TOTALS: dict[str, dict[str, int]] = {}
SECTION_TIME: dict[str, float] = {}
SECTION_NAME: dict[str, str] = {}
FAILED: list[str] = []
CURRENT = {"letter": "S", "n": 0, "start": time.monotonic()}


def out(text: str = "", color: str = "") -> None:
    """Print a line (coloured in a terminal) and keep a plain copy for --log."""
    LOG_LINES.append(text)
    print(f"{C[color]}{text}{C['END']}" if COLOR and color else text, flush=True)


def section(letter: str, title: str) -> bool:
    """Start a section; False if --only leaves it out."""
    if letter not in ONLY:
        return False
    end_section()
    CURRENT.update(letter=letter, n=0, start=time.monotonic())
    SECTION_NAME[letter] = title
    TOTALS.setdefault(letter, {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0, "OBSOLETE": 0})
    out("")
    out(f"══ {letter}  {title} " + "═" * max(3, 66 - len(title)), "H")
    return True


def end_section() -> None:
    """Record how long the current section took."""
    letter = CURRENT["letter"]
    if letter in TOTALS:
        SECTION_TIME[letter] = SECTION_TIME.get(letter, 0.0) + time.monotonic() - CURRENT["start"]


def result(kind: str, label: str, why: str = "", seconds: float | None = None) -> None:
    """Print one result line: KIND  X12  label .......... 0.12s, and the reason under a FAIL."""
    CURRENT["n"] += 1
    letter = CURRENT["letter"]
    TOTALS.setdefault(letter, {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0, "OBSOLETE": 0})
    TOTALS[letter][kind] += 1
    tag = f"{letter}{CURRENT['n']}"
    label = label if len(label) <= 62 else label[:59] + "..."
    timing = f"{seconds:6.2f}s" if seconds is not None else ""
    line = f"  {kind:<8} {tag:<4} {label:<62} {timing}"
    if COLOR:
        print(f"  {C[kind]}{kind:<8}{C['END']} {tag:<4} {label:<62} {C['DIM']}{timing}{C['END']}", flush=True)
        LOG_LINES.append(line)
    else:
        out(line)
    if why and kind in ("FAIL", "WARN", "SKIP", "OBSOLETE"):
        for piece in textwrap.wrap(str(why), 84)[:6]:
            out(f"                {piece}", "DIM" if kind != "FAIL" else "")
    if kind == "FAIL":
        FAILED.append(f"{tag} {label}: {why}"[:300])


def must(condition: object, message: object = "") -> None:
    """Fail loudly when `condition` is false. Unlike `assert`, this still runs under `python -O`.

    A security check written with `assert` is skipped when Python runs with -O and then
    passes without having checked anything; this one cannot be switched off.
    """
    if not condition:
        raise AssertionError(message)


def check(label: str, ok: bool, why: str = "", seconds: float | None = None) -> bool:
    """PASS if ok, else FAIL with `why`. Returns ok."""
    result("PASS" if ok else "FAIL", label, "" if ok else why, seconds)
    return bool(ok)


@contextlib.contextmanager
def timed(label: str):
    """Run a block as one check: PASS unless it raises (AssertionError text becomes the reason)."""
    start = time.monotonic()
    box = {"ok": True, "why": ""}
    try:
        yield box
    except Exception as exc:  # noqa: BLE001 - every failure must be reported, never hidden
        box["ok"], box["why"] = False, f"{type(exc).__name__}: {exc}"
    check(label, box["ok"], box["why"], time.monotonic() - start)


# ---------------------------------------------------------------- isolation
# A Unix socket's path may be at most ~104 characters on a Mac (108 on Linux). macOS's own temp folder
# (/var/folders/xx/.../T) is already ~50, so the gpg-agent and mpv sockets below it would not fit.
# On a Mac the throw-away folder therefore goes in the short, real /private/tmp.
SCRATCH = Path(tempfile.mkdtemp(prefix="ytm13-stress-",
                                dir=os.path.realpath("/tmp") if sys.platform == "darwin" else None))
os.chmod(SCRATCH, 0o700)
HOME, RUNTIME = SCRATCH / "home", SCRATCH / "run"
WORK = SCRATCH / "w1" / "w2" / "w3" / "w4"       # deep, so "../../x" arguments stay inside SCRATCH
for folder in (HOME, RUNTIME):
    folder.mkdir(mode=0o700)
WORK.mkdir(mode=0o700, parents=True)
OWN = Path(tempfile.mkdtemp(prefix=".t13-", dir=PROJECT))      # yours, not under /tmp
TEST_ENV = {k: v for k, v in os.environ.items() if not k.startswith(("YTMUSIC_", "MPV_", "XDG_"))}
TEST_ENV.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUNTIME), XDG_CONFIG_HOME=str(HOME / ".config"),
                XDG_DATA_HOME=str(HOME / ".local/share"), XDG_CACHE_HOME=str(HOME / ".cache"),
                YTMUSIC_NO_PREFETCH="1", PYTHONDONTWRITEBYTECODE="1")
if sys.platform == "darwin":
    # The test files make their own temp folders (and mpv sockets in them). macOS's temp folder path is ~56
    # characters, which leaves too little of the ~104 a socket path may have, so they get a short private one.
    SHORT_TMP = SCRATCH / "t"
    SHORT_TMP.mkdir(mode=0o700)
    TEST_ENV["TMPDIR"] = str(SHORT_TMP)
os.environ.clear()
os.environ.update(TEST_ENV)
sys.path.insert(0, str(PROJECT))


def cli(*args: str, timeout: float = 60, cwd: Path = WORK, env: dict | None = None):
    """Run 15.4.6_Mac.py in the throw-away HOME. Returns (exit code, stdout+stderr, seconds)."""
    start = time.monotonic()
    try:
        done = subprocess.run([sys.executable, str(ENTRY), "--no-tracker", *args], capture_output=True,
                              text=True, errors="replace", timeout=timeout, cwd=cwd,
                              stdin=subprocess.DEVNULL, env=env or os.environ)
        return done.returncode, done.stdout + done.stderr, time.monotonic() - start
    except subprocess.TimeoutExpired:
        return -999, f"timed out after {timeout}s", time.monotonic() - start


def has_traceback(text: str) -> bool:
    """True if Python printed a traceback (an unhandled crash)."""
    return "Traceback (most recent call last)" in text


def _is_broad_handler(node: "ast.ExceptHandler") -> bool:
    """True for `except Exception` and `except BaseException` (alone or in a tuple).

    Called by: the R section (the broad-handler check).
    """
    kinds = node.type.elts if isinstance(node.type, ast.Tuple) else [node.type]
    return any(isinstance(k, ast.Name) and k.id in ("Exception", "BaseException") for k in kinds)

def run_test_file(name: str, limit: float, args: tuple[str, ...] = ()) -> None:
    """Run tests/<name> (lines "PASS ..." / "FAIL ..." / "WARN ...") and report it as one check.

    A file that starts with "SKIP:" is a SKIP; each "WARN ..." line is shown
    as a WARN (slow, or worth a look, but not broken). Its raw output goes to
    the --log file. Called by: sections J and U.
    """
    path = PROJECT / "tests" / name
    if not path.is_file():
        result("SKIP", f"{name}: not found in tests/")
        return
    start = time.monotonic()
    try:
        done = subprocess.run([sys.executable, str(path), *args], capture_output=True, text=True,
                              errors="replace", timeout=limit, cwd=PROJECT, env=dict(TEST_ENV),
                              stdin=subprocess.DEVNULL)
        raw, code = done.stdout + done.stderr, done.returncode
    except subprocess.TimeoutExpired as exc:
        raw, code = f"{exc.stdout or ''}\ntimed out after {limit}s", -999
    secs = time.monotonic() - start
    RAW_LOGS.append((name, raw))
    if raw.lstrip().startswith("SKIP:"):
        result("SKIP", f"{name}: " + raw.strip().splitlines()[0][5:].strip(), seconds=secs)
        return
    passes = len(re.findall(r"^\s*PASS\s", raw, re.M))
    fails = [line.strip() for line in raw.splitlines() if re.match(r"^\s*FAIL\s", line)]
    summary = f"{name}: {passes} passed, {len(fails)} failed"
    if code == -999:
        check(summary, False, "timed out", secs)
    elif not fails and code != 0:
        check(summary, False, "crashed: " + (raw.strip().splitlines() or ["(no output)"])[-1][:200], secs)
    else:
        check(summary, not fails and passes > 0, " | ".join(fails[:6]), secs)
    for line in raw.splitlines():
        if re.match(r"^\s*WARN\s", line):
            result("WARN", f"{name}: " + line.strip()[4:].strip())
    # test_14_youtube.py asks for fresh recordings of YouTube Music's real
    # answers when they are missing or old (14.4.3): a WARN, not a failure.
    refresh = [line.strip()[len("REFRESH"):].strip() for line in raw.splitlines()
               if line.strip().startswith("REFRESH ")]
    if refresh:
        result("WARN", "please refresh the recorded YouTube Music answers", refresh[0])


def bind_socket(path: Path) -> socket.socket:
    """Make a listening Unix socket the way mpv does: only you can use it.

    The umask makes the socket file 0700/0600 whatever your account's default
    is (Ubuntu's 002 would make it group-writable, which the tool refuses).
    """
    old = os.umask(0o077)
    try:
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(path))
        return s
    finally:
        os.umask(old)


class _Joined:
    """The login modules seen as one (they were one file, logins.py, before 13.1.0's split).

    Reading a name finds it in whichever module defines it. Replacing a name
    (as the tests do with the fake keyring) replaces it in every module that
    holds it, so code in the other modules sees the replacement too.
    """

    def __init__(self, *modules):
        object.__setattr__(self, "_modules", modules)

    def __getattr__(self, name):
        for module in self._modules:
            if name in vars(module):
                return vars(module)[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        holders = [m for m in sys.modules.values()
                   if getattr(m, "__name__", "").startswith("ytmusic_cli.") and name in vars(m)]
        if not holders:
            raise AttributeError(f"no ytmusic_cli module has {name}")
        for module in holders:
            setattr(module, name, value)


def checker_command(tool: str) -> list[str] | None:
    """How to run ruff or mypy: as a module of this Python, or a program on PATH; None if neither."""
    import importlib.util as ilu
    if ilu.find_spec(tool):
        return [sys.executable, "-m", tool]
    found = shutil.which(tool)
    return [found] if found else None


# Packages that make up the .venv itself rather than libraries the tool runs.
# They are not in requirements.lock; the fix is to upgrade them in place.
_VENV_TOOLS = {"pip", "setuptools", "wheel"}


def audit_summary(stdout: str, stderr: str) -> str:
    """Turn pip-audit's JSON report into one short line per flagged package, plus the fix.

    Example: "pip 25.1.1: 12 known (fixed in 26.2.0) -- fix: python -m pip
    install --upgrade pip". The fix depends on what is flagged: the venv's
    own tools (pip, setuptools, wheel) are just upgraded; a locked library
    is upgraded and then re-locked, so H13 stays in step. If the report
    cannot be read (an old pip-audit, or an error), the end of the raw
    output is shown instead, so nothing is hidden.
    Called by: section H (H14).
    """
    try:
        report = json.loads(stdout)
        deps = report["dependencies"] if isinstance(report, dict) else report
        flagged = [d for d in deps if d.get("vulns")]
    except (ValueError, KeyError, TypeError, AttributeError):
        return (stdout + "\n" + stderr).strip()[-400:]
    if not flagged:
        return (stderr.strip() or "pip-audit failed without naming a package")[-400:]

    def version_key(text: str) -> tuple[int, ...]:
        """'26.1.2' -> (26, 1, 2); letters are ignored, so '26.0rc1' sorts as 26.0.1."""
        return tuple(int(part) for part in re.findall(r"\d+", text))

    parts = []
    for dep in flagged:
        ids = {v.get("id") for v in dep["vulns"]}
        fixes = [f for v in dep["vulns"] for f in v.get("fix_versions") or []]
        fixed_in = f"fixed in {max(fixes, key=version_key)}" if fixes else "no fixed version yet"
        parts.append(f"{dep.get('name')} {dep.get('version')}: {len(ids)} known ({fixed_in})")
    names = sorted(str(d.get("name", "")).lower() for d in flagged)
    if set(names) <= _VENV_TOOLS:
        fix = "python -m pip install --upgrade " + " ".join(names)
    else:
        fix = ("python -m pip install --upgrade " + " ".join(names)
               + "  then  python tools/lock_dependencies.py")
    return "; ".join(parts) + " -- fix: " + fix


def internet_reachable(host: str = "pypi.org", port: int = 443, timeout: float = 3.0) -> bool:
    """True if a connection to `host` opens within `timeout` seconds (through your proxy if set).

    Only opens and closes a connection: nothing is sent. With HTTPS_PROXY
    set, the proxy is tried instead, since that is the way pip-audit goes
    out. Used to decide whether H14 can run; any failure just means "no".
    Called by: section H (H14).
    """
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy:
        from urllib.parse import urlsplit
        parts = urlsplit(proxy if "://" in proxy else "http://" + proxy)
        try:
            host, port = parts.hostname or host, parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:                  # a port that is not a number
            return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# H15's test videos: age-restricted, so YouTube should refuse them without
# a login. One that gives a recognised sign-in error is enough; several
# are tried so that one video changing (removed, or no longer age-checked)
# does not make the check useless. If H15 warns that none gave a sign-in
# error, replace the ones it names with other age-restricted videos.
CANARY_URLS = (
    "https://www.youtube.com/watch?v=HtVdAasjOgU",
    "https://www.youtube.com/watch?v=Tq92D6wQ1mg",
    "https://www.youtube.com/watch?v=LeAltgu_pbM",
)


def canary_answers(probe, classify) -> list[tuple[str, str, str]]:
    """Ask yt-dlp about every CANARY_URLS video, anonymously: [(url, kind, what it said)].

        probe     playback._probe_stream_error (the program's own check)
        classify  login_errors._classify_error
    kind is "played" (no error), "could not run" (the check itself failed,
    e.g. no yt-dlp), or what classify() says: "login", "other", "unknown".
    yt-dlp uses its own default clients (MPV_YTDL_OPTIONS=none), as the
    player does by default; a forced client (android, say) can get past the
    age check, so it would never show the sign-in error. Your
    MPV_YTDL_COOKIES and MPV_YTDL_OPTIONS are put back afterwards.
    Called by: section H (H15).
    """
    from ytmusic_cli.hardening import _ToolMessage
    saved = {name: os.environ.pop(name, None) for name in ("MPV_YTDL_COOKIES", "MPV_YTDL_OPTIONS")}
    os.environ["MPV_YTDL_OPTIONS"] = "none"
    answers = []
    try:
        for url in CANARY_URLS:
            said = probe(url)
            if not said:
                answers.append((url, "played", ""))
            elif isinstance(said, _ToolMessage):
                answers.append((url, "could not run", str(said)))
            else:
                answers.append((url, classify(said)[0], str(said)))
    finally:
        for name, value in saved.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value
    return answers


def call_problems(project: Path) -> tuple[list[str], int]:
    """Check every call to the program's own functions against that function's parameters.

    The kind of mistake behind an old crash (a function called with one
    argument too few). Covers calls by plain name to a function defined at
    the top of any ytmusic_cli module, whether defined in the same module or
    imported from another. Returns (problems, number of calls checked).
    """
    import ast
    sigs: dict[tuple[str, str], ast.arguments] = {}
    trees = {}
    for path in sorted((project / "ytmusic_cli").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        trees[path.stem] = tree
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sigs[(path.stem, node.name)] = node.args
    problems, checked = [], 0

    def judge(where: str, call: ast.Call, args: ast.arguments, name: str) -> None:
        positional = args.posonlyargs + args.args
        n_defaults = len(args.defaults)
        required = [a.arg for a in positional[:len(positional) - n_defaults]]
        names = {a.arg for a in positional} | {a.arg for a in args.kwonlyargs}
        given_pos = len(call.args)
        star_args = any(isinstance(a, ast.Starred) for a in call.args)
        star_kwargs = any(k.arg is None for k in call.keywords)
        given_kw = {k.arg for k in call.keywords if k.arg}
        if not star_args and given_pos > len(positional) and args.vararg is None:
            problems.append(f"{where}: {name}() takes {len(positional)} positional, given {given_pos}")
        for kw in given_kw:
            if kw not in names and args.kwarg is None:
                problems.append(f"{where}: {name}() has no parameter '{kw}'")
        if not star_args and not star_kwargs:
            missing = [r for r in required[given_pos:] if r not in given_kw]
            missing += [a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is None and a.arg not in given_kw]
            if missing:
                problems.append(f"{where}: {name}() missing {', '.join(missing)}")

    for mod, tree in trees.items():
        imported: dict[str, tuple[str, str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
                for a in node.names:
                    imported[a.asname or a.name] = (node.module, a.name)
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        local_names: dict[int, set[str]] = {}
        for func in functions:
            own = {a.arg for a in func.args.posonlyargs + func.args.args + func.args.kwonlyargs}
            own |= {x.id for x in ast.walk(func) if isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store)}
            for sub in functions:
                if sub is not func and any(sub is x for x in ast.walk(func)):
                    own.add(sub.name)
            local_names[id(func)] = own
        for func in [None] + functions:
            scope = func if func is not None else tree
            own = local_names.get(id(func), set()) if func is not None else set()
            for node in ast.walk(scope):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                if func is None and any(node in set(ast.walk(f)) for f in functions):
                    continue
                name = node.func.id
                if name in own:
                    continue
                target = (mod, name) if (mod, name) in sigs else imported.get(name)
                if target in sigs:
                    checked += 1
                    judge(f"{mod}.py:{node.lineno}", node, sigs[target], name)
    return sorted(set(problems)), checked


def which(name: str) -> str | None:
    """shutil.which, but only in the system's program folders (and Homebrew's, on a Mac)."""
    found = shutil.which(name, path="/usr/local/bin:/usr/bin:/bin:/snap/bin:/opt/homebrew/bin")
    return found


TOOLS = {name: which(name) for name in ("mpv", "yt-dlp", "ffmpeg", "gpg", "gpg-connect-agent",
                                         "gpgconf", "secret-tool", "fpcalc", "pgrep")}
VENV_YTDLP = Path(sys.executable).parent / "yt-dlp"
HAS_YTDLP = bool(TOOLS["yt-dlp"]) or VENV_YTDLP.exists()
HAS_GPG = all(TOOLS[t] for t in ("gpg", "gpg-connect-agent", "gpgconf"))
MODULES = sorted(p.stem for p in (PROJECT / "ytmusic_cli").glob("*.py") if p.stem != "__init__")
EXPECTED_COMMANDS = {
    "", "album", "artist", "charts", "cookies", "cookies choose", "cookies folder", "cookies import",
    "cookies keep", "cookies login", "cookies logout", "cookies remove", "cookies status",
    "cookies use", "download", "help", "lyrics", "pause", "play", "playlist", "queue", "queue add",
    "queue clear", "queue list", "queue play", "queue remove", "queue show", "queue sync", "related",
    "search", "skip", "song", "suggest"}
# Old suites: tests/legacy, or (older layouts) a "Security & Testing..." folder.
LEGACY_DIR = Path(OPT.legacy).resolve() if OPT.legacy else next(
    (p for p in [PROJECT / "tests" / "legacy",
                 *(q for base in (PROJECT, PROJECT.parent) for q in sorted(base.glob("Security & Testing*")))]
     if p.is_dir() and any(p.glob("test_*.py"))), None)
OLD_PROGRAM = next((p for p in (PROJECT / "12.2.1.py", PROJECT.parent / "12.2.1.py") if p.is_file()), None)

# ====================================================================== S
try:
    if section("S", "Setup"):
        out(f"  15.4.6 at   {PROJECT}")
        out(f"  Python      {sys.version.split()[0]} ({sys.executable})")
        out(f"  Mode        {'quick' if OPT.quick else 'full'}{', real' if OPT.real else ''}"
            f"{', network' if OPT.network else ''}; seed {OPT.seed}")
        out(f"  Throw-away  {SCRATCH}")
        out(f"  Old suites  {LEGACY_DIR or 'not found (section L is skipped)'}")
        out(f"  Adapter     {ADAPTER if ADAPTER.is_file() else 'not found (section L is skipped)'}")
        out(f"  12.2.1.py   {OLD_PROGRAM or 'not found (no speed comparison)'}")
        for name, path in TOOLS.items():
            if name == "yt-dlp" and not path and VENV_YTDLP.exists():
                path = str(VENV_YTDLP)
            out(f"  {name:<20}{path or '-- not installed --'}", "" if path else "DIM")
        import importlib.util as ilu
        for mod in ("ytmusicapi", "yt_dlp", "acoustid"):
            out(f"  {('python: ' + mod):<20}{'installed' if ilu.find_spec(mod) else '-- not installed --'}")
        check("gpg, gpg-connect-agent and gpgconf are installed (needed by E)", HAS_GPG,
              "install: sudo apt install gnupg")

    # ====================================================================== A
    if section("A", "Code integrity"):
        code, text, secs = cli("--version")
        check("15.4.6_Mac.py starts and reports 15.4.6", code == 0 and "15.4.6" in text, text.strip()[:200], secs)
        for name in MODULES:
            start = time.monotonic()
            done = subprocess.run([sys.executable, "-c", f"import ytmusic_cli.{name}"], cwd=PROJECT,
                                  capture_output=True, text=True, timeout=60)
            check(f"ytmusic_cli.{name} imports on its own", done.returncode == 0,
                  done.stderr.strip()[-300:], time.monotonic() - start)
        bad_orders = []
        start = time.monotonic()
        for _ in range(4 if OPT.quick else 10):
            order = MODULES[:]
            RNG.shuffle(order)
            done = subprocess.run([sys.executable, "-c", "; ".join(f"import ytmusic_cli.{m}" for m in order)],
                                  cwd=PROJECT, capture_output=True, text=True, timeout=60)
            if done.returncode != 0:
                bad_orders.append(order)
        check(f"modules import in {4 if OPT.quick else 10} random orders", not bad_orders,
              f"failed order: {bad_orders[:1]}", time.monotonic() - start)
        import ast
        undocumented, risky, silent = [], [], []
        for path in sorted((PROJECT / "ytmusic_cli").glob("*.py")) + [ENTRY]:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                        and not ast.get_docstring(node):
                    undocumented.append(f"{path.name}:{node.name}")
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and getattr(kw.value, "value", None) is True:
                            risky.append(f"{path.name}:{node.lineno} shell=True")
                    if getattr(node.func, "id", "") in ("eval", "exec"):
                        risky.append(f"{path.name}:{node.lineno} {node.func.id}()")
                if isinstance(node, ast.ExceptHandler) and node.type is None:
                    silent.append(f"{path.name}:{node.lineno} bare except")
        check("no shell=True, eval() or exec()", not risky, ", ".join(risky[:8]))
        check("no bare `except:`", not silent, ", ".join(silent[:8]))
        import ytmusic_cli
        check("ytmusic_cli.__version__ is 15.4.6_Mac", ytmusic_cli.__version__ == "15.4.6_Mac", ytmusic_cli.__version__)
        start = time.monotonic()
        problems, calls = call_problems(PROJECT)
        check(f"every call to the program's own functions fits its parameters ({calls} calls)", not problems,
              "; ".join(problems[:5]), time.monotonic() - start)
        ignored = []
        for path in sorted((PROJECT / "ytmusic_cli").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for func in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
                if func.name == "_trace":
                    continue
                for node in ast.walk(func):
                    if isinstance(node, ast.withitem) and "suppress(Exception)" in ast.unparse(node.context_expr):
                        ignored.append(f"{path.name}:{node.context_expr.lineno} in {func.name}")
        check("no error is ignored without a trace line (only _trace itself may)", not ignored,
              ", ".join(sorted(set(ignored))[:6]))
        for tool, args in (("ruff", ["check", "--no-cache", "--output-format", "concise"]),
                           ("mypy", ["--no-color-output", "--cache-dir", str(SCRATCH / "mypy-cache")])):
            runner = checker_command(tool)
            if runner is None:
                result("SKIP", f"{tool} (code checker) is not installed in the tool's own Python",
                       f"install it with:  {sys.executable} -m pip install {tool}   (see QUICK START.md)")
                continue
            start = time.monotonic()
            done = subprocess.run([*runner, *args], cwd=PROJECT, capture_output=True, text=True, timeout=900,
                                  env=os.environ)
            found = [ln for ln in (done.stdout + done.stderr).splitlines()
                     if re.search(r":\d+:\d*:? ?(error|[A-Z]\d+)", ln) or " error: " in ln]
            check(f"{tool} finds no problems (settings: pyproject.toml)", done.returncode == 0,
                  f"{len(found)} problem(s): " + " | ".join(found[:4]) if found else
                  (done.stdout + done.stderr).strip()[-300:], time.monotonic() - start)

    # import the package in this process (after HOME was replaced)
    from ytmusic_cli import cli as climod, downloader_client, hardening, models, playback, storage, tool_commands  # noqa: E402
    from ytmusic_cli import cookie_files, cookies_command, keyring_logins, signin  # noqa: E402
    logins = _Joined(signin, keyring_logins, cookie_files, cookies_command)
    from ytmusic_cli.constants import BASE_URL, UntrustedProgramError, YTMusicWrapperError  # noqa: E402

    # ====================================================================== B
    if section("B", "Command line"):
        def walk(parser, path=()):
            """Every (command path, parser) in the argparse tree."""
            found = [(" ".join(path), parser)]
            for action in parser._actions:
                if isinstance(action, argparse._SubParsersAction):
                    for sub_name, sub in action.choices.items():
                        found += walk(sub, (*path, sub_name))
            return found
        tree = walk(climod._build_parser())
        have = {p for p, _ in tree}
        check(f"all {len(EXPECTED_COMMANDS)} commands of 12.2.1 present", EXPECTED_COMMANDS <= have,
              f"missing: {sorted(EXPECTED_COMMANDS - have)}")
        check("new commands present: cookies user-browsers, cookies keep test",
              "cookies user-browsers" in have)
        broken = []
        for path, parser in tree:
            try:
                parser.format_help()
            except Exception as exc:  # noqa: BLE001
                broken.append(f"{path}: {exc}")
        check(f"--help text builds for all {len(tree)} commands", not broken, "; ".join(broken[:4]))
        from ytmusic_cli import help_text
        bad = []
        start = time.monotonic()
        for topic in help_text.HELP_TOPICS:
            code, text, _ = cli("help", topic)
            if code != 0 or not text.strip() or has_traceback(text):
                bad.append(topic)
        check(f"all {len(help_text.HELP_TOPICS)} help topics print", not bad, f"failed: {bad}",
              time.monotonic() - start)
        # Hostile values for commands that never use the network.
        hostile = ["", " ", "-", "--", "..", "../../etc/passwd", "/etc/shadow", "~", "$(id)", "`id`",
                   "; rm -rf ~", "a" * 5000, "‮evil", "\x1b[31mRED\x1b[0m", "名前", "😀" * 40,
                   "%s%n%x", "{0}{1}", "null", "-1", "0", "99999999999999999999", "file:///etc/passwd",
                   "http://evil.example/watch?v=dQw4w9WgXcQ", "\t\r\n", "' OR 1=1 --", "\\\\server\\share"]
        values = hostile[:REPS["cli_values"]]
        targets = [("help", "{}"), ("queue remove", "{}"), ("cookies remove", "{} --yes"),
                   ("cookies use", "{} --for both"), ("cookies use", "none --for {}"),
                   ("cookies import", "{} --name stress"), ("cookies folder", "{}"),
                   ("cookies logout", "{} --yes"), ("cookies keep", "{}"), ("cookies user-browsers", "{}"),
                   ("--outdir", "{} queue list"), ("--auth", "{} queue list"), ("--outdir", "{} download --status")]
        crashes, escapes, slow, wrong_code = [], [], [], []
        tmp_before = set(os.listdir("/tmp"))
        start = time.monotonic()
        for command, pattern in targets:
            for value in values:
                tail = [value if part == "{}" else part for part in pattern.split(" ")]
                argv = command.split(" ") + tail
                code, text, secs = cli(*argv, timeout=30)
                where = f"{command} {pattern.replace('{}', repr(value)[:30])}"
                if has_traceback(text) or code == -999:
                    crashes.append(where)
                if ("\x1b" in value and "\x1b" in text) or ("‮" in value and "‮" in text):
                    escapes.append(where)
                if code not in (0, 1, 2, -999):
                    wrong_code.append(f"{where} -> {code}")
                if secs > 15:
                    slow.append(where)
        total = len(targets) * len(values)
        secs = time.monotonic() - start
        check(f"{total} hostile offline commands: no crash, no hang", not crashes, "; ".join(crashes[:5]), secs)
        check("hostile text is never echoed with raw escape/RTL codes", not escapes,
              "echoed raw: " + "; ".join(escapes[:5]) + " -- the error message prints the value "
              "unescaped (also in 12.2.1; low risk: it can only reorder how your own terminal shows text)")
        check("exit codes are 0, 1 or 2 only", not wrong_code, "; ".join(wrong_code[:5]))
        if slow:
            result("WARN", f"{len(slow)} hostile commands took over 15 s", "; ".join(slow[:5]))
        # Parse-level fuzz for every command, including network ones: argparse rejects these
        # before anything runs, so no network is used.
        cases = []
        for path, parser in tree:
            for action in parser._actions:
                if action.option_strings and (action.choices or action.type in (int, float)):
                    cases.append((path, [action.option_strings[0], "zz_not_valid"]))
                elif not action.option_strings and action.choices and \
                        not isinstance(action, argparse._SubParsersAction):
                    cases.append((path, ["zz_not_valid"]))
            if path:
                cases.append((path, ["--zz-unknown-option"]))
        rejected_wrong, crashed = [], []
        start = time.monotonic()
        for path, extra in cases:
            code, text, _ = cli(*(path.split(" ") if path else []), *extra, timeout=30)
            if has_traceback(text):
                crashed.append(f"{path} {extra}")
            elif code != 2:
                rejected_wrong.append(f"{path} {extra} -> {code}")
        check(f"{len(cases)} invalid options/choices rejected cleanly (exit 2)",
              not rejected_wrong and not crashed, "; ".join((crashed + rejected_wrong)[:5]),
              time.monotonic() - start)
        stray = sorted(set(os.listdir("/tmp")) - tmp_before - {SCRATCH.name})
        check("no command left stray files in /tmp", not stray, ", ".join(stray[:8]))
        blank = SCRATCH / "blank"
        blank.mkdir()
        code, text, secs = cli("--outdir", "   ", "queue", "list", cwd=blank)
        made = sorted(p.name for p in blank.iterdir())
        check("a blank --outdir is refused (not taken as the current folder)", code != 0 and not made,
              f"exit {code}; created here: {made} -- user-error gap in library_root_from_arg() "
              "(storage.py), also in 12.2.1: text that is only spaces becomes '.'", secs)

        # 15.0.1: `convert` through the real launcher: refusals are sentences with the right exit code.
        convert_home = SCRATCH / "convert-b"
        convert_home.mkdir()
        for label, args, want_code, want_text in (
                ("no files: a sentence, exit 1", ("convert", "--format", "mp3"), 1, "Give at least one"),
                ("a missing file: named, exit 1", ("convert", str(convert_home / "nope.wav"), "--format", "mp3"), 1, "Not found"),
                ("a mistyped ~name: a sentence, no traceback", ("convert", "~nosuchuser/a.wav", "--format", "mp3"), 1, "Not found"),
                ("both --keep and --replace: refused by the parser", ("convert", "x", "--format", "mp3", "--keep", "--replace"), 2, ""),
                ("a format YouTube never sends but is not allowed (best)", ("convert", "x", "--format", "best"), 1, "Choose a format"),
                ("a bitrate the format cannot make", ("convert", "x", "--format", "mp3", "--quality", "16bit"), 1, "mp3 can be saved"),
                ("--replace in a script without --yes", ("convert", str(convert_home), "--format", "mp3", "--replace"), 1, "")):
            code, text, _ = cli(*args, timeout=60)
            check(f"convert: {label}", not has_traceback(text) and code == want_code and want_text in text,
                  f"exit {code}: {text.strip()[:160]}")
        code, text, _ = cli("download", "x", "--sample-rate", "44.1k", timeout=60)
        check("download --sample-rate: refused with a pointer to convert (removed in 15.0.1)",
              code == 1 and "convert" in text and not has_traceback(text), text.strip()[:160])
        code, text, _ = cli("--outdir", "~nosuchuser/lib", "queue", "list", timeout=60)
        check("a mistyped ~name in --outdir: a sentence, nothing created", code != 0 and not has_traceback(text)
              and not (Path.cwd() / "~nosuchuser").exists(), text.strip()[:160])

    # ====================================================================== C
    if section("C", "Input cleaning under fuzz"):
        Err = YTMusicWrapperError
        pieces = ["\x00", "\x1b[2J", "\x07", "\r", "\n", "\t", "‮", "​", "﻿", " ",
                  "/", "\\", "..", ".", "-", "--", "~", "$", "`", "'", '"', ";", "|", "&", "%n", "%00",
                  "名", "😀", "é", "ﬁ", "Ⅸ", " ", "http://", "https://", "youtube.com", "@", ":", "?v=",
                  "&list=", "#", "A" * 300, "dQw4w9WgXcQ", "PLabcdefghij", "music.youtube.com"]

        def hostile_text() -> str:
            """A random mix of hostile pieces and random characters."""
            parts = [RNG.choice(pieces) if RNG.random() < 0.7 else chr(RNG.randrange(0, 0x3000))
                     for _ in range(RNG.randrange(0, 25))]
            return "".join(parts)
        samples = [hostile_text() for _ in range(REPS["fuzz"])]
        bad_ctrl = re.compile(r"[\x00-\x08\x0b-\x1f\x7f‪-‮⁦-⁩]")

        def fuzz(label, fn, verify, allowed=(Err,)):
            """Run fn on every sample; verify(input, output) must hold; only `allowed` errors."""
            start = time.monotonic()
            problems = []
            for sample in samples:
                try:
                    value = fn(sample)
                except allowed:
                    continue
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"{type(exc).__name__} on {sample[:40]!r}")
                    continue
                why = verify(sample, value)
                if why:
                    problems.append(f"{why} for {sample[:40]!r}")
                if len(problems) > 5:
                    break
            secs = time.monotonic() - start
            rate = len(samples) / secs if secs else 0
            check(f"{label} ({len(samples)} inputs, {rate:,.0f}/s)", not problems, "; ".join(problems[:4]), secs)

        fuzz("_clamp_text: no control codes, never too long", lambda s: hardening._clamp_text(s, 200),
             lambda s, v: ("too long" if len(v) > 200 else "control code kept" if bad_ctrl.search(v) else ""))
        fuzz("_strip_control: no control codes left", hardening._strip_control,
             lambda s, v: "control code kept" if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", v) else "")
        fuzz("_safe_metadata_value: never starts with '-'", hardening._safe_metadata_value,
             lambda s, v: "starts with -" if v.startswith("-") else "")
        fuzz("sanitize_fs_component: one safe file name",
             storage.sanitize_fs_component,
             lambda s, v: ("contains /" if "/" in v else "contains NUL" if "\x00" in v else
                           "dot name" if v in (".", "..") or v.startswith(".") else
                           "too long" if len(v.encode()) > 180 else "empty" if not v else ""))
        fuzz("_sanitize_query: no control codes", tool_commands._sanitize_query,
             lambda s, v: "control code kept" if re.search(r"[\x00-\x1f\x7f]", v) else "")
        id_re = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
        fuzz("extract_id: a clean ID or a clean error", hardening.extract_id,
             lambda s, v: "" if id_re.match(v) else f"bad id {v[:30]!r}")
        yt_https = re.compile(r"^https://(www\.|music\.)youtube\.com(/|$)")
        yt_any = re.compile(r"^https?://((www\.|music\.|m\.)?youtube\.com|youtu\.be)(/|$)")
        fuzz("_mpv_safe_url: only https YouTube links or a clean error", tool_commands._mpv_safe_url,
             lambda s, v: "" if (yt_https.match(v) or Path(v).is_file()) else f"let through {v[:40]!r}")
        fuzz("_safe_remote_url: never raises, only YouTube links", hardening._safe_remote_url,
             lambda s, v: "" if v is None or yt_any.match(v) else f"let through {v[:40]!r}", allowed=())
        fuzz("_is_valid_id: never raises", lambda s: hardening._is_valid_id(s),
             lambda s, v: "" if isinstance(v, bool) else "not a bool", allowed=())
        attacks = ["http://evil.example/watch?v=dQw4w9WgXcQ", "https://youtube.com.evil.example/watch?v=x",
                   "https://user:pw@www.youtube.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com:8080/watch?v=x",
                   "https://www.youtube.com\\@evil.example/", "https://www.youtube.com/../../etc/passwd",
                   "javascript:alert(1)", "file:///etc/passwd", "ftp://www.youtube.com/x",
                   "https://www.youtube.com /watch?v=x", "https://www.yоutube.com/watch?v=dQw4w9WgXcQ",
                   "//www.youtube.com/watch?v=x", "https://evil.example#www.youtube.com"]
        let_through = []
        for url in attacks:
            try:
                hardening._validate_host(url)
                let_through.append(url)
            except Err:
                pass
            except Exception as exc:  # noqa: BLE001
                let_through.append(f"{url} ({type(exc).__name__})")
        check(f"_validate_host refuses {len(attacks)} known attack links", not let_through, "; ".join(let_through))
        good = ["https://www.youtube.com/watch?v=dQw4w9WgXcQ", "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
                "https://youtu.be/dQw4w9WgXcQ"]
        refused = []
        for url in good:
            try:
                hardening._validate_host(url)
            except Exception as exc:  # noqa: BLE001
                refused.append(f"{url} ({exc})")
        check("_validate_host accepts normal YouTube links", not refused, "; ".join(refused))
        long_ok = True
        try:
            hardening._clamp_text("x" * 5_000_000, 512)
            storage.sanitize_fs_component("y" * 1_000_000)
        except Exception:  # noqa: BLE001
            long_ok = False
        check("5 MB title and 1 MB file name are handled", long_ok)

        from ytmusic_cli import convert as convert_mod
        fuzz("_expand_user: a path, or a clean error, never a RuntimeError", lambda s: hardening._expand_user("~" + s),
             lambda s, v: "" if isinstance(v, Path) else "not a path", allowed=(Err,))
        fuzz("convert.find_audio_files: no crash, no control code in what it says, never a file for a made-up name",
             lambda s: convert_mod.find_audio_files([s, s + ".wav", "~" + s], False),
             lambda s, v: ("control code kept" if any(bad_ctrl.search(p) for p in v.problems)
                           else "" if os.path.lexists(s) or s.startswith("~") or not v.files else "a file for a made-up name"),
             allowed=())
        fuzz("convert.convert_options: a clean error or settings the tables allow",
             lambda s: convert_mod.convert_options(RNG.choice(["mp3", "m4a", s]), RNG.choice([None, "128k", s]),
                                                   RNG.choice(["auto", "16k", s]), RNG.choice(["auto", "mono", s])),
             lambda s, v: "" if v.format in convert_mod.CONVERT_FORMATS else "unknown format let through")

        # Review L1 and L4: what is kept of a yt-dlp answer, and the demuxer ffmpeg is pinned to.
        from ytmusic_cli import ytdl_launcher

        def hostile_answer(depth: int = 0):
            """A random yt-dlp-like answer: nested dicts and lists of hostile text, cookies hidden anywhere."""
            if depth > 6 or RNG.random() < 0.25:
                return hostile_text()
            if RNG.random() < 0.5:
                return [hostile_answer(depth + 1) for _ in range(RNG.randrange(0, 4))]
            node = {hostile_text()[:20]: hostile_answer(depth + 1) for _ in range(RNG.randrange(0, 4))}
            if RNG.random() < 0.4:
                node["cookies"] = "SID=" + hostile_text()
            if RNG.random() < 0.4:
                node["http_headers"] = {RNG.choice(["Cookie", "cookie", "COOKIE"]): "SID=x", "User-Agent": "UA"}
            return node

        def cookie_left(value) -> bool:
            """True when a cookies field or a Cookie header is still anywhere in `value`."""
            if isinstance(value, dict):
                return any(k == "cookies" or (k == "http_headers" and isinstance(v, dict)
                                              and any(str(h).lower() == "cookie" for h in v))
                           or cookie_left(v) for k, v in value.items())
            return isinstance(value, list) and any(cookie_left(v) for v in value)
        fuzz("without_cookies: no cookies field or Cookie header survives, at any depth",
             lambda s: ytdl_launcher.without_cookies(hostile_answer()),
             lambda s, v: "a cookie was kept" if cookie_left(v) else "", allowed=())
        deep: object = "end"
        for _ in range(ytdl_launcher.MAX_ANSWER_DEPTH + 20):
            deep = {"cookies": "SID=x", "a": deep}
        check("without_cookies: an answer nested deeper than the limit gives nothing to keep, never a crash",
              json.dumps(ytdl_launcher.without_cookies(deep)).count("SID") == 0)
        login_opts = ["--cookies", "--cookies-from-browser", "--cookies=x", "--cookies-from-browser=firefox"]
        fuzz("keep_ttl: 30 minutes exactly when a login option is given",
             lambda s: (lambda opts: (opts, ytdl_launcher.keep_ttl(opts)))(
                 [RNG.choice([s, "-J", "--format", "bestaudio"] + login_opts * RNG.randrange(0, 2))
                  for _ in range(RNG.randrange(0, 6))]),
             lambda s, v: "" if (v[1] == ytdl_launcher.LOGIN_TTL) == any(
                 o in ("--cookies", "--cookies-from-browser") or o.startswith(("--cookies=", "--cookies-from-browser="))
                 for o in v[0]) else f"wrong lifetime for {v[0]!r}", allowed=())
        demuxer_name = re.compile(r"\A[a-z0-9_]+(,[a-z0-9_]+)*\Z")
        fuzz("convert._demuxer_whitelist: a plain known demuxer list, or a clean error",
             lambda s: convert_mod._demuxer_whitelist(convert_mod._Probe(
                 container=RNG.choice([s, "mov,mp4," + s, s.lower(), "matroska,webm"]), duration=1.0, audio_index=0,
                 codec="aac", sample_rate=44100, channels=2, cover_index=None, has_video=False)),
             lambda s, v: "" if demuxer_name.match(v) and set(v.split(",")) & convert_mod._CONTAINERS
             else f"let through {v[:40]!r}")

    # ====================================================================== D
    if section("D", "Files under load"):
        lib = SCRATCH / "lib"
        lib.mkdir()
        worker = textwrap.dedent(f"""
            import sys, time
            from pathlib import Path
            sys.path.insert(0, {str(PROJECT)!r})
            from ytmusic_cli.storage import PersistentQueue, LibraryIndex
            from ytmusic_cli.models import QueueEntry
            from ytmusic_cli.hardening import song_url
            what, w, n = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
            go = Path({str(SCRATCH / 'go')!r})
            while not go.exists():
                time.sleep(0.005)
            root = Path({str(lib)!r})
            if what == "add":
                q = PersistentQueue(root)
                for i in range(n):
                    vid = f"W{{w:02d}}N{{i:04d}}x"
                    q.add([QueueEntry(video_id=vid, title=f"t{{w}}-{{i}}", target=song_url(vid), source="remote")])
            elif what == "remove":
                q = PersistentQueue(root)
                for i in range(n):
                    q.remove(1)
            elif what == "index":
                idx = LibraryIndex(root)
                for i in range(n):
                    idx.record(f"I{{w:02d}}N{{i:04d}}x", root / f"f{{w}}-{{i}}.m4a", title=f"t{{i}}")
            """)
        script = SCRATCH / "worker.py"
        script.write_text(worker)

        def swarm(what, workers, per):
            """Start `workers` processes that all begin at the same moment; return failures."""
            go = SCRATCH / "go"
            go.unlink(missing_ok=True)
            procs = [subprocess.Popen([sys.executable, str(script), what, str(w), str(per)],
                                      stderr=subprocess.PIPE, text=True) for w in range(workers)]
            time.sleep(0.5)
            go.touch()
            errors = []
            for p in procs:
                _, err = p.communicate(timeout=300)
                if p.returncode != 0:
                    errors.append(err.strip()[-200:])
            return errors
        W, N = REPS["workers"], REPS["per_worker"]
        start = time.monotonic()
        errors = swarm("add", W, N)
        q = storage.PersistentQueue(lib)
        count = len(q.entries())
        check(f"{W} processes add {W * N} queue entries at once: none lost",
              not errors and count == W * N, f"errors={errors[:2]} entries={count}", time.monotonic() - start)
        ids = [e.video_id for e in q.entries()]
        check("no entry duplicated", len(ids) == len(set(ids)), f"{len(ids) - len(set(ids))} duplicates")
        start = time.monotonic()
        errors = swarm("remove", W, N // 2)
        count = len(storage.PersistentQueue(lib).entries())
        check(f"{W} processes remove {W * (N // 2)} entries at once",
              not errors and count == W * N - W * (N // 2), f"errors={errors[:2]} entries={count}",
              time.monotonic() - start)
        start = time.monotonic()
        errors = swarm("index", W, N)
        idx = storage.LibraryIndex(lib)
        recorded = sum(1 for w in range(W) for i in range(N) if idx.entry(f"I{w:02d}N{i:04d}x"))
        check(f"{W} processes write the library index at once: none lost",
              not errors and recorded == W * N, f"errors={errors[:2]} recorded={recorded}", time.monotonic() - start)
        temp_left = [p.name for p in lib.iterdir() if p.name.startswith((".yt-queue-", ".yt-index-"))]
        check("no half-written temp files left behind", not temp_left, ", ".join(temp_left[:5]))
        code, text, secs = cli("--outdir", str(lib), "queue", "list")
        check("`queue list` reads the stressed queue", code == 0 and not has_traceback(text), text[-300:], secs)
        # Damaged and hostile files on disk.
        qfile = lib / ".yt-queue.json"
        cases = {
            "random bytes": os.urandom(4096),
            "not JSON": b"{{{{ nope",
            "wrong types": json.dumps({"entries": [1, "x", None, {"video_id": 5}, {"video_id": "../../etc"}]}).encode(),
            "hostile titles": json.dumps({"entries": [{"video_id": "dQw4w9WgXcQ", "title": "\x1b[2J" * 50,
                                                       "target": "file:///etc/passwd"}]}).encode(),
            "too big (11 MB)": b'{"entries": [' + b'{"video_id":"dQw4w9WgXcQ"},' * 400000 + b'{}]}',
        }
        for label, data in cases.items():
            qfile.write_bytes(data)
            start = time.monotonic()
            try:
                entries = storage.PersistentQueue(lib).entries()
                ok = all(e.target.startswith(BASE_URL + "/watch?v=") or e.target.startswith(str(lib))
                         for e in entries) and all("\x1b" not in e.title for e in entries)
                why = "" if ok else "unsafe entry kept"
            except Exception as exc:  # noqa: BLE001
                ok, why = False, f"{type(exc).__name__}: {exc}"
            check(f"queue file with {label}: read safely", ok, why, time.monotonic() - start)
        qfile.unlink()
        qfile.symlink_to("/etc/passwd")
        try:
            storage.PersistentQueue(lib).add([models.QueueEntry(video_id="dQw4w9WgXcQ", title="x")])
            check("a queue file that is a symlink is refused", False, "it was written through")
        except YTMusicWrapperError:
            check("a queue file that is a symlink is refused", True)
        except Exception as exc:  # noqa: BLE001
            check("a queue file that is a symlink is refused", False, f"{type(exc).__name__}: {exc}")
        qfile.unlink()

    # ====================================================================== E
    if section("E", "Logins and cookies keep"):
        if not HAS_GPG:
            result("SKIP", "gpg tools not installed",
                   "brew install gnupg" if sys.platform == "darwin" else "sudo apt install gnupg")
        else:
            cookies = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tstress\n"
            sealed = logins._gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                                  "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                                 cookies, "stress-password").stdout
            # The keyring itself is simulated (secret-tool on Linux, the Keychain
            # on a Mac): this section tests gpg, the password and `cookies keep`.
            logins._keyring_lookup = lambda name: sealed
            asked: list[str] = []
            ask_lock = threading.Lock()
            answers = {"queue": []}

            def fake_ask(prompt):
                """Counts password questions; answers from the queue, else the right password."""
                with ask_lock:
                    asked.append(prompt)
                    return answers["queue"].pop(0) if answers["queue"] else "stress-password"
            logins._ask_password = fake_ask

            def set_keep(on):
                """Turn `cookies keep` on or off in the throw-away settings."""
                cfg = logins._load_cookie_config()
                cfg.update(keyring_logins=["youtube"], keep_saved_login=on)
                logins._save_cookie_config(cfg)
            set_keep(False)
            with timed(f"keep off: asked every time ({REPS['unlocks'] // 3} unlocks)"):
                asked.clear()
                for _ in range(REPS["unlocks"] // 3):
                    must(logins._unlock_keyring_login("youtube").read_bytes() == cookies)
                must(len(asked) == REPS["unlocks"] // 3, f"asked {len(asked)} times")
            set_keep(True)
            logins._forget_kept_passwords()
            times = []
            with timed(f"keep on: asked once for {REPS['unlocks']} unlocks"):
                asked.clear()
                for _ in range(REPS["unlocks"]):
                    t = time.monotonic()
                    must(logins._unlock_keyring_login("youtube").read_bytes() == cookies)
                    times.append(time.monotonic() - t)
                must(len(asked) == 1, f"asked {len(asked)} times")
            if len(times) > 2:
                out(f"                first unlock {times[0]:.2f}s, held-password unlock median "
                    f"{statistics.median(times[1:]):.2f}s", "DIM")
            logins._forget_kept_passwords()
            errors, contents = [], []

            def unlock_thread():
                """One parallel unlock."""
                try:
                    contents.append(logins._unlock_keyring_login("youtube").read_bytes())
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{type(exc).__name__}: {exc}")
            with timed(f"{REPS['threads']} unlocks at the same moment: all correct, no errors"):
                asked.clear()
                threads = [threading.Thread(target=unlock_thread) for _ in range(REPS["threads"])]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(120)
                must(not errors, errors[:2])
                must(contents == [cookies] * REPS["threads"], "wrong or missing content")
                asked.clear()
                logins._unlock_keyring_login("youtube")
                must(not asked, "asked again after the parallel unlocks")
            with timed("wrong, wrong, right password: asked 3 times, then opens"):
                logins._forget_kept_passwords()
                asked.clear()
                answers["queue"] = ["bad1", "bad2"]
                with contextlib.redirect_stderr(io.StringIO()):
                    logins._unlock_keyring_login("youtube")
                must(len(asked) == 3, f"asked {len(asked)} times")
            with timed("three wrong passwords: stays locked with a clean error"):
                logins._forget_kept_passwords()
                answers["queue"] = ["x1", "x2", "x3"]
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        logins._unlock_keyring_login("youtube")
                    raise AssertionError("it opened")
                except YTMusicWrapperError:
                    pass
            with timed("opened logins are deleted at the end of a command"):
                copies = [logins._unlock_keyring_login("youtube") for _ in range(3)]
                logins._delete_unlocked_copies()
                must(not any(p.exists() for p in copies), "a copy is still there")
            with timed("a left-over 12.2.1 keep-*.txt file is deleted"):
                old = logins._unlocked_dir() / "keep-youtube.txt"
                old.write_bytes(cookies)
                old.chmod(0o600)
                logins._remove_old_kept_files()
                must(not old.exists())
            with timed("gpg folder 0700 and gpg-agent.conf 0600 with the 15-minute limit"):
                home = logins._tool_gnupg_home()
                conf = home / "gpg-agent.conf"
                must(home.stat().st_mode & 0o777 == 0o700, oct(home.stat().st_mode))
                must(conf.stat().st_mode & 0o777 == 0o600, oct(conf.stat().st_mode))
                text = conf.read_text()
                must("default-cache-ttl 900" in text and "max-cache-ttl 900" in text)
            with timed("a tampered gpg-agent.conf is rewritten"):
                conf.write_text("default-cache-ttl 999999\nmax-cache-ttl 999999\n")
                logins._tool_gnupg_home()
                must("max-cache-ttl 900" in conf.read_text())
            with timed("`cookies keep off` makes gpg-agent forget at once"):
                logins._unlock_keyring_login("youtube")
                code, text, _ = cli("cookies", "keep", "off")
                must(code == 0, text)
                set_keep(True)
                asked.clear()
                logins._unlock_keyring_login("youtube")
                must(len(asked) == 1, "the password was still held")
            logins._stop_tool_agent(logins._tool_gnupg_home())
            code, text, secs = cli("cookies", "keep", "test", timeout=120)
            check("`cookies keep test` (built-in self-test) passes", code == 0,
                  text.strip().splitlines()[-1] if text.strip() else "", secs)
            code, text, secs = cli("cookies", "status")
            check("`cookies status` shows the keep and browser settings",
                  code == 0 and "15 minutes" in text and "Sign-in browsers" in text, text[-300:], secs)

    # ====================================================================== F
    if section("F", "Browser check"):
        trust = logins._program_trust
        # A root-owned system program (a Mac has no /usr/bin/gpg: Homebrew keeps it elsewhere).
        system_program = "/bin/sh" if sys.platform == "darwin" else "/usr/bin/gpg"
        check(f"{system_program} is root-owned (pass)", trust(system_program)[0] == "root",
              str(trust(system_program)))
        start = time.monotonic()
        counts = {"root": 0, "user": 0, "no": 0}
        crashed = []
        system_files = [p for d in ("/usr/bin", "/snap/bin") if os.path.isdir(d) for p in Path(d).iterdir()]
        for p in system_files:
            try:
                counts[trust(str(p))[0]] += 1
            except Exception as exc:  # noqa: BLE001
                crashed.append(f"{p}: {type(exc).__name__}")
        check(f"judged all {len(system_files)} programs in /usr/bin and /snap/bin without an error",
              not crashed, "; ".join(crashed[:4]), time.monotonic() - start)
        out(f"                root-owned {counts['root']}, refused {counts['no']} "
            f"(directories, non-executables, ...), yours {counts['user']}", "DIM")
        mine = OWN / "mybrowser"
        mine.write_text("#!/bin/sh\nexit 0\n")
        mine.chmod(0o755)
        check("a program in your own folder is 'yours' (user level)", trust(str(mine))[0] == "user",
              str(trust(str(mine))))
        for mode, label in ((0o757, "world-writable"), (0o644, "not executable")):
            mine.chmod(mode)
            check(f"{label} program is refused", trust(str(mine))[0] == "no", str(trust(str(mine))))
        mine.chmod(0o755)
        chain = OWN / "chain"
        chain.mkdir()
        previous = mine
        for k in range(45):
            link = chain / f"l{k}"
            link.symlink_to(previous)
            previous = link
        check("a 45-link symlink chain is refused (limit 40)", trust(str(previous))[0] == "no",
              str(trust(str(previous))))
        check("a 10-link chain to your program is still judged 'yours'", trust(str(chain / "l9"))[0] == "user",
              str(trust(str(chain / "l9"))))
        loop = chain / "loop"
        loop.symlink_to(loop)
        check("a symlink loop is refused", trust(str(loop))[0] == "no")
        envopt = OWN / "envopt"
        envopt.write_text("#!/usr/bin/env -S sh -e\n")
        envopt.chmod(0o755)
        check("'#!/usr/bin/env -S ...' launcher is refused", trust(str(envopt))[0] == "no")
        envok = OWN / "envok"
        envok.write_text("#!/usr/bin/env sh\nexit 0\n")
        envok.chmod(0o755)
        check("'#!/usr/bin/env sh' launcher resolves sh in root folders only", trust(str(envok))[0] == "user",
              str(trust(str(envok))))
        bad_interp = OWN / "badinterp"
        bad_interp.write_text(f"#!{mine}\n")
        bad_interp.chmod(0o755)
        check("a launcher whose interpreter is yours is only 'yours'", trust(str(bad_interp))[0] == "user")
        with tempfile.TemporaryDirectory(dir="/tmp") as shared:
            os.chmod(shared, 0o755)
            in_tmp = Path(shared) / "b"
            in_tmp.write_text("#!/bin/sh\n")
            in_tmp.chmod(0o755)
            check("a program under /tmp is refused", trust(str(in_tmp))[0] == "no")
        cfg = logins._load_cookie_config()
        cfg["allow_user_browsers"] = False
        logins._save_cookie_config(cfg)
        try:
            logins._check_browser_program(str(mine), "MyBrowser")
            check("setting off: your own browser -> UNTRUSTED-BROWSER", False, "it was allowed")
        except UntrustedProgramError as exc:
            check("setting off: your own browser -> UNTRUSTED-BROWSER", str(exc).startswith("UNTRUSTED-BROWSER:"),
                  str(exc))
        cfg["allow_user_browsers"] = True
        logins._save_cookie_config(cfg)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            logins._check_browser_program(str(mine), "MyBrowser")
        check("setting on: allowed, with a WARNING every time", "WARNING" in err.getvalue())
        mine.chmod(0o757)
        try:
            logins._check_browser_program(str(mine), "MyBrowser")
            check("changed to world-writable after the menu: refused at start", False, "it was allowed")
        except UntrustedProgramError:
            check("changed to world-writable after the menu: refused at start", True)
        mine.chmod(0o755)
        cfg["allow_user_browsers"] = False
        logins._save_cookie_config(cfg)
        saved = {k: os.environ.get(k) for k in ("LD_PRELOAD", "LD_LIBRARY_PATH", "BASH_ENV", "GTK_MODULES")}
        os.environ.update(LD_PRELOAD="/x.so", LD_LIBRARY_PATH="/x", BASH_ENV="/x", GTK_MODULES="x")
        env = logins._browser_launch_env()
        for k, v in saved.items():
            os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
        check("browser starts without LD_*, BASH_ENV, GTK_MODULES",
              not any(k.startswith("LD_") for k in env) and "BASH_ENV" not in env and "GTK_MODULES" not in env)
        check("browser PATH holds only root-owned folders",
              all(logins._root_folder_ok(d) for d in env["PATH"].split(":")) and str(HOME) not in env["PATH"],
              env["PATH"])
        start = time.monotonic()
        found, skipped = logins._signin_browser_scan()
        result("PASS", f"your browsers: {len(found)} offered, {len(skipped)} refused",
               seconds=time.monotonic() - start)
        for _n, label, program, _c in found:
            out(f"                offered: {label} -> {program}", "DIM")
        for where, why in skipped:
            out(f"                refused: {where}: {why}", "DIM")

    # ====================================================================== G
    if section("G", "mpv folders and sockets"):
        parent = hardening._mpv_parent_dir()
        check("mpv folders go in the runtime folder, 0700",
              str(parent).startswith(str(RUNTIME)) and parent.stat().st_mode & 0o777 == 0o700, str(parent))
        start = time.monotonic()
        made, problems = [], []
        for _ in range(REPS["mpv_dirs"]):
            folder = Path(tempfile.mkdtemp(prefix="ytm-", dir=parent))
            sock_path = folder / "mpv.sock"
            s = bind_socket(sock_path)
            made.append((folder, sock_path, s))
            if not hardening._safe_socket_path(sock_path):
                problems.append(f"refused {sock_path}")
        for folder, sock_path, s in made:
            s.close()
            sock_path.unlink()
            playback._remove_socket_dir(sock_path)
            if folder.exists():
                problems.append(f"not removed {folder}")
        check(f"{REPS['mpv_dirs']} mpv folders: sockets accepted and folders removed", not problems,
              "; ".join(problems[:3]), time.monotonic() - start)
        other = Path(tempfile.mkdtemp(prefix="ytm-", dir=OWN))
        sp = other / "mpv.sock"
        s = bind_socket(sp)
        check("a socket outside the allowed folders is refused", not hardening._safe_socket_path(sp))
        s.close()
        sp.unlink()
        playback._remove_socket_dir(sp)
        check("a folder outside the allowed folders is never deleted", other.exists())
        link_dir = parent / "ytm-linked"
        link_dir.symlink_to(other)
        check("a ytm-* symlink to another folder is refused",
              not hardening._safe_socket_path(link_dir / "mpv.sock"))
        link_dir.unlink()
        shared = Path(tempfile.mkdtemp(prefix="ytm-", dir=parent))
        shared.chmod(0o777)
        sp = shared / "mpv.sock"
        s = bind_socket(sp)
        check("a socket in a folder others can write is refused", not hardening._safe_socket_path(sp))
        s.close()
        group = Path(tempfile.mkdtemp(prefix="ytm-", dir=parent))
        sp = group / "mpv.sock"
        s = socket.socket(socket.AF_UNIX)
        old_mask = os.umask(0o002)
        try:
            s.bind(str(sp))
        finally:
            os.umask(old_mask)
        check("a group-writable socket is refused (mpv never makes one)", not hardening._safe_socket_path(sp))
        s.close()
        shutil.rmtree(group, ignore_errors=True)
        shutil.rmtree(shared, ignore_errors=True)

        # Review L2: every yt-dlp mpv's launcher starts is isolated (-I) and gets only the listed variables,
        # many at once, whatever is in the environment it inherits from mpv.
        from ytmusic_cli import constants as g_constants, ytdl_launcher as g_launcher
        hostile_env = {"PYTHONPATH": str(OWN), "PYTHONSTARTUP": str(OWN / "x.py"), "NODE_OPTIONS": "--require /x.js",
                       "BASH_ENV": "/x", "DYLD_LIBRARY_PATH": "/nonexistent", "LD_LIBRARY_PATH": "/nonexistent",
                       "YTM_STRESS_SECRET": "x", "HTTPS_PROXY": "http://proxy.invalid:1", "LC_ALL": "C"}
        saved_env = dict(os.environ)
        saved_boot = (g_launcher.BOOT, g_launcher.EXTRA, g_launcher.FIXED_WAIT, g_launcher.RESOLVE_TIMEOUT)
        os.environ.update(hostile_env)
        g_launcher.BOOT = ("import json, os, sys; print(json.dumps({'env': sorted(os.environ), "
                           "'isolated': sys.flags.isolated}))")
        g_launcher.EXTRA, g_launcher.FIXED_WAIT, g_launcher.RESOLVE_TIMEOUT = [], 0.0, 60.0
        answers: list = []

        def one_resolve() -> None:
            """Resolve one made-up link through the launcher's real code; keep what the child saw."""
            code, text, _ready = g_launcher.resolve(["-J"], "https://music.youtube.com/watch?v=aaaaaaaaaa1")
            answers.append(json.loads(text) if code == 0 else {"code": code})
        start = time.monotonic()
        try:
            workers = [threading.Thread(target=one_resolve) for _ in range(8 if OPT.quick else 24)]
            for w in workers:
                w.start()
            for w in workers:
                w.join(120)
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
            g_launcher.BOOT, g_launcher.EXTRA, g_launcher.FIXED_WAIT, g_launcher.RESOLVE_TIMEOUT = saved_boot
        allowed_env = set(g_constants._YTDLP_ENV_KEYS)
        # macOS itself puts __CF_USER_TEXT_ENCODING (the account's number and text encoding) into every new
        # process, whatever the parent passed; it is not the tool's doing and holds nothing secret.
        os_added = {"__CF_USER_TEXT_ENCODING"} if sys.platform == "darwin" else set()
        leaks = sorted({k for a in answers for k in a.get("env", [])
                        if k not in allowed_env and k not in os_added
                        and not k.startswith(g_constants._YTDLP_ENV_PREFIXES)})
        check(f"{len(answers)} yt-dlp children at once: each isolated (-I), none sees a variable off the list",
              len(answers) == len(workers) and all(a.get("isolated") == 1 for a in answers) and not leaks
              and all("HTTPS_PROXY" in a.get("env", []) for a in answers),
              f"leaked: {leaks}" if leaks else str(answers[:2]), time.monotonic() - start)
        check("the launcher's variable list is the same as constants' (two copies, one list)",
              tuple(g_launcher.CHILD_ENV_KEYS) == tuple(g_constants._YTDLP_ENV_KEYS))

        # Review I3 (and Linux's SO_PEERCRED): the account on the other end of a socket.
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with left, right:
            check("a socket with you on the other end is accepted", hardening._peer_credentials_ok(left))
        if hasattr(hardening, "_mac_peer_check"):
            saved_peer = (hardening.peer_uid, hardening._mac_peer_warned)
            refused_all, said = True, []
            saved_ui_say = hardening._ui().say
            try:
                hardening._ui().say = lambda text="", **_k: said.append(text)   # type: ignore[method-assign]
                for other in (0, os.getuid() + 1, os.getuid() + 4242, 2**31 - 1):
                    if other == os.getuid():
                        continue
                    hardening.peer_uid = lambda _s, u=other: u                   # type: ignore[assignment]
                    refused_all &= not hardening._mac_peer_check(object())        # type: ignore[arg-type]
                hardening.peer_uid = lambda _s: None                              # type: ignore[assignment]
                no_answer = hardening._mac_peer_check(object())                   # type: ignore[arg-type]
            finally:
                hardening.peer_uid, hardening._mac_peer_warned = saved_peer       # type: ignore[assignment]
                hardening._ui().say = saved_ui_say                                # type: ignore[method-assign]
            check("Mac peer check: every other account (root included) is refused, and said once",
                  refused_all and len([s for s in said if "another account" in s]) == 1, str(said))
            check("Mac peer check: no answer from macOS is refused (no 0700 folder is enough on its own)", not no_answer)

    # ====================================================================== H
    if section("H", "15.4.6_Mac.py protects its code"):
        copy = SCRATCH / "copy"
        shutil.copytree(PROJECT / "ytmusic_cli", copy / "ytmusic_cli", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ENTRY, copy / "15.4.6_Mac.py")

        def start_copy():
            """Run the copied 15.4.6_Mac.py --version."""
            env = dict(os.environ)
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            done = subprocess.run([sys.executable, str(copy / "15.4.6_Mac.py"), "--version"],
                                  capture_output=True, text=True, timeout=60, env=env)
            return done.returncode, done.stdout + done.stderr
        code, text = start_copy()
        check("starts normally (and builds its __pycache__)", code == 0 and "15.4.6" in text, text.strip())
        pkg = copy / "ytmusic_cli"
        pkg_mode = pkg.stat().st_mode
        cases = [("a module others can write", lambda: (pkg / "signin.py").chmod(0o646),
                  lambda: (pkg / "signin.py").chmod(0o644)),
                 ("the code folder others can write", lambda: pkg.chmod(0o757), lambda: pkg.chmod(pkg_mode))]
        pyc = sorted((pkg / "__pycache__").glob("*.pyc"))
        if pyc:
            cases.append(("a cached .pyc others can write", lambda: pyc[0].chmod(0o646), lambda: pyc[0].chmod(0o644)))
            cases.append(("__pycache__ others can write", lambda: (pkg / "__pycache__").chmod(0o757),
                          lambda: (pkg / "__pycache__").chmod(0o755)))
        for label, break_it, fix_it in cases:
            break_it()
            code, text = start_copy()
            fix_it()
            check(f"{label}: refuses to start", code != 0 and "Refusing to start" in text, text.strip()[:200])
        real = copy / "models.real"
        shutil.move(pkg / "models.py", real)
        (pkg / "models.py").symlink_to(real)
        code, text = start_copy()
        check("a module replaced by a symlink: refuses", code != 0 and "symlink" in text, text.strip()[:200])
        (pkg / "models.py").unlink()
        shutil.move(real, pkg / "models.py")
        code, text = start_copy()
        check("starts again once fixed", code == 0, text.strip()[:200])
        libs = OWN / "libs" / "site-packages"
        libs.mkdir(parents=True)
        (libs / "extra.pth").write_text("# test\n")
        env_libs = dict(os.environ, PYTHONPATH=f"{libs}:{os.environ.get('PYTHONPATH', '')}")
        env_libs.pop("PYTHONDONTWRITEBYTECODE", None)

        def start_with_libs():
            """Run the copied 15.4.6_Mac.py with the test library folder on Python's path."""
            done = subprocess.run([sys.executable, str(copy / "15.4.6_Mac.py"), "--version"], capture_output=True,
                                  text=True, timeout=60, env=env_libs)
            return done.returncode, done.stdout + done.stderr
        code, text = start_with_libs()
        check("a safe library folder with a .pth file: starts", code == 0, text.strip()[:200])
        (libs / "extra.pth").chmod(0o646)
        code, text = start_with_libs()
        (libs / "extra.pth").chmod(0o644)
        check("a .pth file others can write: refuses (Python runs .pth files)",
              code != 0 and "Refusing to start" in text, text.strip()[:200])
        from ytmusic_cli import constants as ytm_constants
        fake = OWN / "fakelib"
        (fake / "sub").mkdir(parents=True)
        for k in range(200):
            (fake / "sub" / f"m{k}.py").write_text("x = 1\n")
        check("a library with only safe files passes the load-time check",
              ytm_constants._library_problem(fake) is None)
        (fake / "sub" / "m150.py").chmod(0o646)
        found = ytm_constants._library_problem(fake)
        check("a library file others can write is found before loading",
              found is not None and found[0].name == "m150.py", str(found))
        (fake / "sub" / "m150.py").chmod(0o644)
        (fake / "sub" / "link.py").symlink_to("/etc/hostname")
        found = ytm_constants._library_problem(fake)
        check("a symlink inside a library is found before loading",
              found is not None and found[1] == "is a symlink", str(found))
        from ytmusic_cli.overrides import active_customisations
        for line in active_customisations():                      # a user's own setup is a warning, never a failure
            result("WARN", "customised: " + line)
        locker = PROJECT / "tools" / "lock_dependencies.py"
        if not locker.is_file():
            result("SKIP", "tools/lock_dependencies.py not found")
        elif not ((PROJECT / LOCK_NAME).is_file() or (PROJECT / "requirements.local.lock").is_file()):
            result("SKIP", f"no {LOCK_NAME} yet (pinned library versions and hashes)",
                   "make it once, online:  python tools/lock_dependencies.py")
        else:
            start = time.monotonic()
            done = subprocess.run([sys.executable, str(locker), "--check"], capture_output=True, text=True,
                                  timeout=120, cwd=PROJECT, env=REAL_ENV)
            check("installed libraries match the lock in use exactly (versions)", done.returncode == 0,
                  " | ".join(ln for ln in done.stdout.splitlines() if ln.startswith("MISMATCH"))[:400]
                  + " -- if you upgraded on purpose: python tools/lock_dependencies.py",
                  time.monotonic() - start)
        auditor = checker_command("pip_audit") or ([shutil.which("pip-audit")] if shutil.which("pip-audit") else None)
        # H14 runs whenever it can (the one network use allowed by default).
        audit_label = "pip-audit (known vulnerabilities in your libraries)"
        if OPT.offline:
            result("SKIP", audit_label, "--offline was given")
        elif auditor is None:
            result("SKIP", audit_label, "pip-audit is not installed in the tool's own Python; install it with:  "
                   f"{sys.executable} -m pip install pip-audit   (see QUICK START.md)")
        elif not internet_reachable():
            result("SKIP", audit_label, "no internet: pypi.org could not be reached. It runs on its own "
                   "the next time it can.")
        else:
            start = time.monotonic()
            done = subprocess.run([*auditor, "--progress-spinner", "off", "--format", "json"],
                                  capture_output=True, text=True, timeout=900, cwd=PROJECT, env=REAL_ENV)
            check("pip-audit: no known vulnerabilities in the installed libraries", done.returncode == 0,
                  audit_summary(done.stdout, done.stderr), time.monotonic() - start)
        # H15: does YouTube still word its sign-in refusal in a way the tool knows?
        canary_label = "YouTube's sign-in error for an age-restricted video is still recognised"
        if not OPT.network:
            result("SKIP", canary_label, "runs with --network")
        else:
            from ytmusic_cli.login_errors import _classify_error
            from ytmusic_cli.playback import _probe_stream_error
            start = time.monotonic()
            answers = canary_answers(_probe_stream_error, _classify_error)
            took = time.monotonic() - start
            unknown = [(url, said) for url, kind, said in answers if kind == "unknown"]
            if unknown:
                url, said = unknown[0]
                check(canary_label, False, f"{url[-11:]}: yt-dlp said: {said[:300]} -- update yt-dlp "
                      "(python -m pip install --upgrade yt-dlp); if this stays, add the wording to "
                      "_LOGIN_ERRORS in ytmusic_cli/login_errors.py", took)
            elif any(kind == "login" for _url, kind, _said in answers):
                check(canary_label, True, "", took)
            elif all(kind == "could not run" for _url, kind, _said in answers):
                result("WARN", canary_label, f"the check could not run: {answers[0][2][:300]}", took)
            elif all(kind == "other" and _classify_error(said)[1].startswith("a network problem")
                     for _url, kind, said in answers):
                # Not a pass: YouTube was never reached, so its wording was not tested (14.4.3).
                result("WARN", canary_label, "could not reach YouTube, so this tested nothing "
                       f"(check the internet connection, a proxy or a firewall): {answers[0][2][:300]}", took)
            else:
                summary = "; ".join(f"{url[-11:]} {kind}" + (f" ({said[:80]})" if said else "")
                                    for url, kind, said in answers)
                result("WARN", canary_label, "none of the test videos gave a sign-in error, so this "
                       f"tested nothing: {summary}. Replace them in CANARY_URLS", took)

        # Review L5: the launcher follows .venv/bin/python and refuses a Python another account could swap.
        launcher_src = PROJECT / "ytmusic"
        if not launcher_src.is_file():
            result("SKIP", "the launcher's Python checks", "no ytmusic launcher in the package")
        else:
            # In the scratch folder, never inside the package: later sections search the package for audio files.
            pkg5 = Path(tempfile.mkdtemp(prefix="t-launch-", dir=SCRATCH))
            shutil.copy2(launcher_src, pkg5 / "ytmusic")
            fake_entry = "1.0.0_Mac.py" if sys.platform == "darwin" else "1.0.0_Linux.py"
            (pkg5 / fake_entry).write_text('print("ENTRY RAN")\n', encoding="utf-8")
            bin5 = pkg5 / ".venv" / "bin"
            bin5.mkdir(parents=True)
            (pkg5 / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
            for p in (pkg5, pkg5 / ".venv", bin5, pkg5 / "ytmusic", pkg5 / fake_entry):
                p.chmod(p.stat().st_mode & ~0o022)
            real_python = Path(os.path.realpath(sys.executable))

            def launch5() -> tuple[int, str]:
                """Run the launcher copy: (exit code, everything it printed)."""
                done = subprocess.run(["sh", str(pkg5 / "ytmusic")], capture_output=True, text=True, timeout=60,
                                      env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, cwd=str(pkg5))
                return done.returncode, done.stdout + done.stderr

            def point_python(target: Path, hops: int = 0) -> None:
                """Make .venv/bin/python reach `target` through `hops` extra links in a folder of yours."""
                py = bin5 / "python"
                if py.is_symlink() or py.exists():
                    py.unlink()
                chain = Path(tempfile.mkdtemp(prefix="chain-", dir=pkg5))
                current = target
                for n in range(hops):
                    link = chain / f"py{n}"
                    link.symlink_to(current)
                    current = link
                py.symlink_to(current)
            point_python(real_python, 3)
            code, text = launch5()
            check("launcher: a Python reached through 3 links of yours starts", code == 0 and "ENTRY RAN" in text,
                  text[-200:])
            point_python(real_python, 20)
            code, text = launch5()
            check("launcher: a chain of more than 16 links is refused", code == 1 and "ENTRY RAN" not in text,
                  text[-200:])
            point_python(pkg5 / "nothing-here")
            code, text = launch5()
            check("launcher: a link to nothing is refused", code == 1 and "ENTRY RAN" not in text, text[-200:])
            open5 = Path(tempfile.mkdtemp(prefix="open-", dir=pkg5))
            (open5 / "python3").write_text("#!/bin/sh\necho SWAPPED\n", encoding="utf-8")
            (open5 / "python3").chmod(0o755)
            for label, setup, undo in (
                    ("a Python in a folder anyone can write", lambda: open5.chmod(0o777), lambda: open5.chmod(0o700)),
                    ("a Python file anyone can write", lambda: (open5 / "python3").chmod(0o777),
                     lambda: (open5 / "python3").chmod(0o755)),
                    (".venv/bin that anyone can write", lambda: bin5.chmod(0o777), lambda: bin5.chmod(0o755))):
                point_python(open5 / "python3", 1)
                setup()
                try:
                    code, text = launch5()
                finally:
                    undo()
                check(f"launcher: {label} is refused", code == 1 and "SWAPPED" not in text and "ENTRY RAN" not in text,
                      text[-200:])
            shutil.rmtree(pkg5, ignore_errors=True)

        # Review L4: ffmpeg reads library files only with the expected demuxers (real files, real ffmpeg).
        ffmpeg5 = shutil.which("ffmpeg")
        if ffmpeg5 is None:
            result("SKIP", "ffmpeg's format whitelist", "ffmpeg is not installed")
        else:
            from ytmusic_cli import constants as h_constants
            ff = Path(tempfile.mkdtemp(prefix="t-ff-", dir=SCRATCH))
            subprocess.run([ffmpeg5, "-v", "error", "-f", "lavfi", "-i", "sine=d=0.3", str(ff / "a.wav")], check=True,
                           timeout=60)
            real_files = [ff / "a.wav"]
            for suffix in ("m4a", "mp3", "opus", "flac", "mkv", "mp4"):
                made_file = ff / f"a.{suffix}"
                if subprocess.run([ffmpeg5, "-v", "error", "-i", str(ff / "a.wav"), str(made_file)],
                                  timeout=60).returncode == 0:
                    real_files.append(made_file)
            fakes = {"an ffconcat playlist named .m4a": "ffconcat version 1.0\nfile " + str(ff / "a.wav") + "\n",
                     "an HLS playlist named .mp3": "#EXTM3U\n#EXTINF:1,\n" + str(ff / "a.wav") + "\n",
                     "an SDP file named .flac": "v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nc=IN IP4 127.0.0.1\n"
                                                "t=0 0\nm=audio 5004 RTP/AVP 0\n"}
            for (label, body), suffix in zip(fakes.items(), ("m4a", "mp3", "flac")):
                (ff / f"fake-{len(label)}.{suffix}").write_text(body, encoding="utf-8")

            def ffmpeg_reads(path: Path) -> bool:
                """True when ffmpeg, run as the tool runs it, opens `path`."""
                return subprocess.run([ffmpeg5, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                                       "-format_whitelist", h_constants._LIBRARY_DEMUXERS, "-i", f"file:{path}",
                                       "-f", "null", "-"], capture_output=True, timeout=60).returncode == 0
            unread = [p.name for p in real_files if not ffmpeg_reads(p)]
            check(f"ffmpeg whitelist: all {len(real_files)} library formats are read", not unread, str(unread))
            opened = [label for (label, _b), suffix in zip(fakes.items(), ("m4a", "mp3", "flac"))
                      if ffmpeg_reads(ff / f"fake-{len(label)}.{suffix}")]
            check(f"ffmpeg whitelist: {len(fakes)} playlist and stream files posing as audio are refused",
                  not opened, str(opened))
            shutil.rmtree(ff, ignore_errors=True)

        # Review L3: the developer tools come from a committed, hash-pinned lock (the Mac CI installs from it).
        dev_lock = PROJECT / ("requirements-dev-macos.lock" if sys.platform == "darwin" or (PROJECT / "requirements-dev-macos.lock").is_file()
                              else "requirements-dev-linux-x86_64.lock")
        if not dev_lock.is_file():
            check("the developer tools' lock is committed", False, f"{dev_lock.name} is missing")
        else:
            pins = [ln for ln in dev_lock.read_text(encoding="utf-8").splitlines() if ln and not ln.startswith("#")]
            unhashed = [ln.split()[0] for ln in pins if "==" not in ln or "--hash=sha256:" not in ln]
            check(f"{dev_lock.name}: {len(pins)} tools pinned to one version, each with its hashes",
                  bool(pins) and not unhashed, str(unhashed[:5]))
        workflow = PROJECT / ".github" / "workflows" / "stress-mac.yml"
        if workflow.is_file():
            run_lines = [ln.strip() for ln in workflow.read_text(encoding="utf-8").splitlines()
                         if ln.strip() and not ln.strip().startswith("#")]
            check("stress-mac.yml installs the developer tools from the committed lock, not one made during the run",
                  any("--require-hashes" in ln and "-r requirements-dev-macos.lock" in ln for ln in run_lines)
                  and not any("tools/lock_dev_tools.py" in ln for ln in run_lines),
                  "copy the updated stress-mac.yml into .github/workflows/")

    # ====================================================================== I
    if section("I", "Background downloader"):
        import __main__
        __main__.__file__ = str(ENTRY)

        def downloader_pids():
            """PIDs of downloader processes started from this 15.4.6_Mac.py."""
            done = subprocess.run(["pgrep", "-f", f"{ENTRY} _downloader"], capture_output=True, text=True)
            return done.stdout.split()
        if not TOOLS["pgrep"]:
            result("SKIP", "pgrep not installed")
        else:
            for cycle in range(1, REPS["dl_cycles"] + 1):
                start = time.monotonic()
                downloader_client._dl_start_session()
                deadline = time.monotonic() + 10
                code, text = 1, ""
                while time.monotonic() < deadline:
                    code, text, _ = cli("download", "--status")
                    if "running" in text:
                        break
                    time.sleep(0.3)
                check(f"cycle {cycle}: starts from 15.4.6_Mac.py and reports 'running'", "running" in text,
                      text.strip()[:200], time.monotonic() - start)
                if cycle == 1:
                    results_box: list = []

                    def status_call(as_json):
                        """One parallel status call."""
                        args = ("--json", "download", "--status") if as_json else ("download", "--status")
                        results_box.append((as_json, *cli(*args)))
                    start = time.monotonic()
                    threads = [threading.Thread(target=status_call, args=(k % 2 == 0,))
                               for k in range(REPS["status_calls"])]
                    for t in threads:
                        t.start()
                    for t in threads:
                        t.join(120)
                    bad = []
                    for as_json, code, text, _ in results_box:
                        if code != 0 or has_traceback(text):
                            bad.append(f"exit {code}: {text.strip()[:80]}")
                        elif as_json:
                            try:
                                json.loads(text)
                            except ValueError:
                                bad.append(f"not JSON: {text.strip()[:80]}")
                    check(f"{REPS['status_calls']} status calls at once (half --json): all answered",
                          not bad and len(results_box) == REPS["status_calls"], "; ".join(bad[:3]),
                          time.monotonic() - start)
                start = time.monotonic()
                cli("download", "--stop")
                deadline = time.monotonic() + 15
                while downloader_pids() and time.monotonic() < deadline:
                    time.sleep(0.3)
                check(f"cycle {cycle}: stops when asked, no process left", not downloader_pids(),
                      f"still running: {downloader_pids()}", time.monotonic() - start)
            code, text, secs = cli("download", "--status")
            check("status when stopped: clean answer", code == 0 and not has_traceback(text), text[:200], secs)

    # ====================================================================== J
    if section("J", "Speed"):
        commands = [["--version"], ["cookies", "status"], ["download", "--status"], ["queue", "list"],
                    ["help", "overview"]]
        cli("--version")
        env_cache = dict(os.environ)
        env_cache.pop("PYTHONDONTWRITEBYTECODE", None)

        def median_ms(program, args):
            """Median wall time of starting `program args`."""
            times = []
            for _ in range(REPS["timing"]):
                t = time.monotonic()
                subprocess.run([sys.executable, str(program), *args], capture_output=True, cwd=WORK,
                               env=env_cache, stdin=subprocess.DEVNULL, timeout=120)
                times.append(time.monotonic() - t)
            return statistics.median(times) * 1000
        for args in commands:
            new = median_ms(ENTRY, args)
            text = f"{' '.join(args):<18} 15.4.6 {new:5.0f} ms"
            if OLD_PROGRAM:
                old = median_ms(OLD_PROGRAM, args)
                text += f"   12.2.1 {old:5.0f} ms   ({100 * (1 - new / old):+.0f}% faster)"
            result("PASS" if new < 400 else "WARN", text,
                   "" if new < 400 else "over 400 ms: check `python -X importtime 15.4.6_Mac.py ...`")
        done = subprocess.run([sys.executable, "-X", "importtime", str(ENTRY), "cookies", "status"],
                              capture_output=True, text=True, cwd=WORK, env=env_cache)
        heavy = [m for m in ("ytmusicapi", "yt_dlp", "acoustid") if re.search(rf"\|\s+{m}$", done.stderr, re.M)]
        check("ytmusicapi, yt-dlp, acoustid are NOT loaded by `cookies status`", not heavy, f"loaded: {heavy}")
        own_loaded = set(re.findall(r"ytmusic_cli\.([a-z_]+)$", done.stderr, re.M))
        not_needed = {"download", "playback", "background", "ytmusic_api", "commands_player",
                      "commands_queue", "commands_download", "commands_album"} & own_loaded
        check("`cookies status` loads none of the download/playback/player modules", not not_needed,
              f"loaded: {sorted(not_needed)}")
        check("`cookies status` does not load logging (only parallel downloads need it)",
              not re.search(r"\|\s+logging$", done.stderr, re.M),
              "something imported logging; run: python -X importtime 15.4.6_Mac.py cookies status")
        probe = ("import sys; sys.argv = ['15.4.6_Mac.py', 'cookies', 'status']; sys.path.insert(0, %r); "
                 "from ytmusic_cli.cli import main; main(['cookies', 'status']); "
                 "print('TRACKER-LOADED' if 'yt_tracker' in sys.modules else 'TRACKER-NOT-LOADED')" % str(PROJECT))
        done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, cwd=WORK, env=env_cache)
        check("`cookies status` does not load yt_tracker.py (only YouTube commands need it)",
              "TRACKER-NOT-LOADED" in done.stdout, (done.stdout + done.stderr).strip()[-200:])
        # Playback start, skip, encoding and tags (and with --network a real search and
        # download), timed by tests/test_14_speed.py; a slow one is a WARN, not a FAIL.
        run_test_file("test_14_speed.py", 900, ("--network",) if OPT.network else ())
        # The playback and sign-in speed changes (Mac 15.4.6): each still works, and each step against its floor.
        run_test_file("test_speed_floor.py", 300)

    # ====================================================================== R
    if section("R", "Readability"):
        import ast
        undocumented, nodoc_modules, sizes, called_by, functions = [], [], {}, 0, 0
        unexplained_handlers: list[str] = []
        for path in sorted((PROJECT / "ytmusic_cli").glob("*.py")) + [ENTRY]:
            text = path.read_text(encoding="utf-8")
            tree = ast.parse(text)
            sizes[path.name] = text.count("\n")
            if not ast.get_docstring(tree):
                nodoc_modules.append(path.name)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    doc = ast.get_docstring(node)
                    if not doc:
                        undocumented.append(f"{path.name}:{node.name}")
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        functions += 1
                        called_by += any(w in doc for w in ("Called by", "Used by", "Read by"))
                elif isinstance(node, ast.ExceptHandler) and _is_broad_handler(node):
                    reraises = any(isinstance(inner, ast.Raise) for inner in ast.walk(node))
                    if not reraises and "noqa: BLE001" not in text.splitlines()[node.lineno - 1]:
                        unexplained_handlers.append(f"{path.name}:{node.lineno}")
        for gui_path in sorted((PROJECT / "ytmusic_gui").glob("*.py")):
            gui_text = gui_path.read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(gui_text)):
                if (isinstance(node, ast.ExceptHandler) and _is_broad_handler(node)
                        and not any(isinstance(inner, ast.Raise) for inner in ast.walk(node))
                        and "noqa: BLE001" not in gui_text.splitlines()[node.lineno - 1]):
                    unexplained_handlers.append(f"{gui_path.name}:{node.lineno}")
        check("every broad `except Exception` either re-raises or says why on its line (noqa: BLE001 - reason)",
              not unexplained_handlers, ", ".join(unexplained_handlers[:8]))
        check(f"every module starts with a description of what it holds ({len(sizes)} files)", not nodoc_modules,
              ", ".join(nodoc_modules))
        check("every function and class has a description", not undocumented, ", ".join(undocumented[:8]))
        biggest = sorted(sizes.items(), key=lambda kv: -kv[1])[:3]
        too_big = [f"{n} ({c} lines)" for n, c in biggest if c > 1300 and n != "help_text.py" and n != "__init__.py"]
        result("PASS" if not too_big else "WARN", "no code module is over 1,300 lines (easy to find things)",
               "largest: " + ", ".join(too_big) if too_big else "")
        out("                largest: " + ", ".join(f"{n} {c}" for n, c in biggest)
            + " lines (help_text and __init__ are mostly text)", "DIM")
        share = 100 * called_by / functions if functions else 0
        result("PASS" if share >= 90 else "WARN", f"{share:.1f}% of functions say who calls them ('Called by' / 'Used by')",
               "aim for 90% or more" if share < 90 else "")
        map_text = (PROJECT / "ytmusic_cli" / "__init__.py").read_text(encoding="utf-8")
        unmapped = [n for n in sizes if n not in ("__init__.py", "15.4.6_Mac.py") and n not in map_text]
        check("the module map in ytmusic_cli/__init__.py lists every module", not unmapped, ", ".join(unmapped))

        # A "Called by" line that names a function that is gone, or one that no longer mentions this
        # function, misleads the reader more than no line at all (the 15.0.1 audit found ~90 after the splits).
        import re as _re
        idents: dict[str, list[set]] = {}
        docs_with_callers: list[tuple[str, str, str]] = []
        for path in (sorted((PROJECT / "ytmusic_cli").glob("*.py")) + sorted((PROJECT / "ytmusic_gui").glob("*.py"))
                     + [ENTRY]):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                    names |= {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}
                    idents.setdefault(node.name, []).append(names)
                    doc = ast.get_docstring(node) or ""
                    found = _re.search(r"Called by:(.*?)(?:\n\s*\n|\Z)", doc, _re.S)
                    if found and not _re.match(r"\s*\d+ functions?, e\.g\.", found.group(1)):
                        for token in _re.findall(r"([A-Za-z_][\w\.]*)\(\)", found.group(1)):
                            docs_with_callers.append((path.name, node.name, token.split(".")[-1]))
        stale_callers = [f"{f}:{fn} names {caller}" for f, fn, caller in docs_with_callers
                         if not fn.startswith("__") and caller in idents
                         and not any(fn in names for names in idents[caller])
                         and len(idents.get(fn, [])) == 1]
        missing_callers = [f"{f}:{fn} names {caller}" for f, fn, caller in docs_with_callers
                           if caller not in idents and caller not in ("main", "run", "app")]
        check("every function named in a 'Called by' line exists and still mentions the function it is listed for",
              not stale_callers and not missing_callers, "; ".join((stale_callers + missing_callers)[:5]))

    # ====================================================================== L
    if section("L", "Your old suites (unchanged, through the adapter)"):
        if not LEGACY_DIR:
            result("SKIP", "old suites not found", "they belong in tests/legacy (or pass --legacy DIR)")
        elif not ADAPTER.is_file():
            result("SKIP", "compat_single_module.py not found",
                   "put it next to this file or in a tests folder inside the 15.4.6 folder")
        else:
            patch_runner = ("import os,re,sys; f=sys.argv[1]; s=open(f).read(); "
                            "s2=re.sub(r'Path\\(__file__\\)\\.resolve\\(\\)\\.parent / \"12\\.1\\.\\d+\\.py\"', "
                            "'os.environ[\"YTM_PROGRAM\"]', s); assert s2 != s, 'program line not found'; "
                            "sys.argv=[f]; exec(compile(s2, f, 'exec'), {'__name__': '__main__', '__file__': f})")
            OBSOLETE = {"A1 --version prints 12.1.10": "15.4.6 prints 15.4.6"}
            # Crashes that only happen because a suite calls an older version's API.
            OBSOLETE_CRASH = {
                "test_cookies_129.py": (
                    "_ytdl_options_arg() missing 1 required positional argument: 'private_dir'",
                    "written for 12.1.9, before _ytdl_options_arg() took a folder (12.2.1 crashes here "
                    "too); tests/test_14_profiles.py runs the same checks with the new call"),
            }
            # test_cookies_1210.py and test_trace_1210.py were retired in 14.4.2: they expect a
            # plain NAME.txt profile, and since 14.4.0 profiles are encrypted. Their checks run,
            # brought up to date, as tests/test_14_profiles.py and tests/test_14_trace.py (U).
            suites = [
                ("test_login_question.py", "arg", None, 600),
                ("test_play_false_positive.py", "arg", "mpv", 600),
                ("test_ytm_12_0_4.py", "arg", "mpv", 900),
            ]
            if OPT.real:
                suites.append(("real_env_check_12_1_10.py", "real", "mpv", 1800))
            ck = Path("/tmp/ck129")                     # fixed folder the two old cookie tests use
            ck_blocked = ck.exists() and ck.stat().st_uid != os.getuid()
            for name, how, needs, limit in suites:
                path = LEGACY_DIR / name
                if how == "patched" and ck_blocked:
                    result("SKIP", f"{name}: /tmp/ck129 belongs to another account",
                           "it was left by a run as another user; remove it: sudo rm -rf /tmp/ck129")
                    continue
                if not path.is_file():
                    result("SKIP", f"{name}: not found in {LEGACY_DIR.name}")
                    continue
                if needs and not TOOLS[needs]:
                    result("SKIP", f"{name}: needs {needs}", f"sudo apt install {needs}")
                    continue
                env = dict(TEST_ENV)
                env.update(YTM_PROGRAM=str(ADAPTER), YTM_PACKAGE_DIR=str(PROJECT))
                if how == "patched":
                    cmd = [sys.executable, "-c", patch_runner, str(path)]
                elif how == "arg":
                    cmd = [sys.executable, str(path), str(ADAPTER)]
                else:
                    env = dict(REAL_ENV)
                    env.update(YTM_PACKAGE_DIR=str(PROJECT))
                    cmd = [sys.executable, str(path), "--program", str(ADAPTER)] + (["--network"] if OPT.network else [])
                start = time.monotonic()
                try:
                    done = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=limit,
                                          cwd=LEGACY_DIR, env=env, stdin=subprocess.DEVNULL)
                    raw, code = done.stdout + done.stderr, done.returncode
                except subprocess.TimeoutExpired as exc:
                    raw, code = f"{exc.stdout or ''}\ntimed out after {limit}s", -999
                secs = time.monotonic() - start
                RAW_LOGS.append((name, raw))
                passes, fails, skips, obsolete = 0, [], 0, []
                for line in raw.splitlines():
                    m = re.match(r"^(PASS|FAIL|SKIP)\s+(.*?)(\s{3}\[.*)?$", line.strip())
                    bug = re.match(r"^\[(BUG REPRODUCED|not reproduced)\]\s+(.*)$", line.strip())
                    if m:
                        kind, label = m.group(1), m.group(2).strip()
                        if kind == "PASS":
                            passes += 1
                        elif kind == "SKIP":
                            skips += 1
                        elif label in OBSOLETE:
                            obsolete.append(label)
                        else:
                            fails.append(line.strip())
                    elif bug:
                        if bug.group(1) == "not reproduced":
                            passes += 1
                        else:
                            fails.append("BUG REPRODUCED: " + bug.group(2))
                    elif line.startswith("BUG REPRODUCED"):
                        fails.append(line.strip())
                    elif line.strip() == "not reproduced":      # test_play_false_positive's pass line
                        passes += 1
                crashed = has_traceback(raw) and not fails
                missing = re.search(r"ModuleNotFoundError: No module named '(yt_dlp|ytmusicapi|acoustid)'", raw)
                summary = f"{name}: {passes} passed, {len(fails)} failed" + (f", {skips} skipped" if skips else "")
                if code == -999:
                    check(summary, False, "timed out", secs)
                elif crashed and name in OBSOLETE_CRASH and OBSOLETE_CRASH[name][0] in raw:
                    result("PASS", summary + " (then stops: older API)", seconds=secs)
                    result("OBSOLETE", f"{name}: the rest calls 12.1.9's API", OBSOLETE_CRASH[name][1])
                elif crashed and missing:
                    result("SKIP", summary + " (stopped early)",
                           f"the rest needs the Python module {missing.group(1)}, not installed in this "
                           f"Python: pip install {missing.group(1).replace('_', '-')}", secs)
                elif crashed:
                    check(summary, False, "the suite crashed: " + raw.strip().splitlines()[-1][:200], secs)
                elif passes == 0 and not fails:
                    check(summary, code == 0, f"no results parsed; exit {code}; last line: "
                          + (raw.strip().splitlines()[-1][:150] if raw.strip() else "(no output)"), secs)
                else:
                    check(summary, not fails, " | ".join(fails[:6]), secs)
                for label in obsolete:
                    result("OBSOLETE", f"{name}: {label}", OBSOLETE[label])

    # ====================================================================== U
    if section("U", "15.4.6: the shared core and the window"):
        # U1-U8: the test files of 14.x, each line "PASS ..." / "FAIL ..." (indented or not).
        # test_14_macos.py (14.1.3_Mac) simulates a Mac on Linux and checks macOS itself on a Mac.
        for name, limit in (("test_14_core.py", 300), ("test_14_logins.py", 300),
                            ("test_14_gui.py", 300), ("test_14_macos.py", 300),
                            ("test_14_youtube.py", 300), ("test_14_profiles.py", 600),
                            ("test_14_trace.py", 600), ("test_14_fixes.py", 300),
                            ("test_14_install.py", 120), ("test_14_docs.py", 120),
                            ("test_14_app.py", 120), ("test_14_bump.py", 900),
                            ("test_14_copy.py", 120),
                            ("test_14_convert.py", 300), ("test_14_convert_gui.py", 300),
                            ("test_14_convert_harden.py", 900),
                            ("test_14_play_queue.py", 300),
                            ("test_14_answers.py", 120), ("test_14_interrupts.py", 300),
                            ("test_14_job_logs.py", 120), ("test_14_notes.py", 300),
                            ("test_14_tracker.py", 120), ("test_14_podcasts.py", 120), ("test_15_4_6_review.py", 120),
                            ("test_15_4_6.py", 600), ("test_14_review_fixes.py", 300), ("test_15_4_6_later.py", 120), ("test_15_4_6_sync.py", 120),
                            ("test_updates.py", 300), ("test_14_state_safety.py", 300),
                            ("test_secrets_redaction.py", 300), ("test_gdrive_auth.py", 300),
                            ("test_gdrive_files.py", 300), ("test_gdrive_upload.py", 300),
                            ("test_gdrive_replace.py", 300),
                            ("test_gdrive_window.py", 300), ("test_gdrive_retry.py", 300),
                            ("test_overrides.py", 300), ("test_keychain_secrets.py", 120)):
            run_test_file(name, limit)

        # U5: `gui` without a desktop session: one clear line, no Qt crash.
        # (Linux only: a Mac always has its desktop, so `gui` would open a window.)
        if sys.platform == "darwin":
            result("SKIP", "`gui` without a desktop session", "a Mac always has its desktop session")
        else:
            env = {k: v for k, v in TEST_ENV.items()
                   if k not in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")}
            done = subprocess.run([sys.executable, str(ENTRY), "gui"], capture_output=True, text=True,
                                  timeout=60, cwd=WORK, env=env, stdin=subprocess.DEVNULL)
            text = done.stdout + done.stderr
            check("`gui` without a desktop session: a clear message, exit 1",
                  done.returncode == 1 and "needs a desktop session" in text and not has_traceback(text),
                  text.strip()[:200])

        # U6: the window's code is checked at start like the program's own.
        gui_dir = PROJECT / "ytmusic_gui"
        if gui_dir.is_dir():
            copy = SCRATCH / "copy-gui"
            shutil.copytree(PROJECT / "ytmusic_cli", copy / "ytmusic_cli", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(gui_dir, copy / "ytmusic_gui", ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(ENTRY, copy / ENTRY.name)
            victim = copy / "ytmusic_gui" / "bridge.py"
            victim.chmod(0o646)
            done = subprocess.run([sys.executable, str(copy / ENTRY.name), "--version"], capture_output=True,
                                  text=True, timeout=60, env=dict(TEST_ENV))
            check("a window module others can write stops every command",
                  done.returncode != 0 and "Refusing to start" in done.stderr and "bridge.py" in done.stderr,
                  (done.stdout + done.stderr).strip()[:200])
            victim.chmod(0o644)
            shutil.rmtree(copy, ignore_errors=True)
        else:
            result("SKIP", "the window's folder (ytmusic_gui) is not there")

        # U7: the command line never loads the window or PySide6.
        probe = ("import sys; sys.argv = ['15.4.6_Mac.py', 'cookies', 'status']; sys.path.insert(0, %r); "
                 "from ytmusic_cli.cli import main\ntry:\n    main()\nexcept SystemExit:\n    pass\n"
                 "print('LOADED:', sorted(m for m in sys.modules if m.split('.')[0] in "
                 "('PySide6', 'shiboken6', 'ytmusic_gui')))" % str(PROJECT))
        done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, cwd=WORK,
                              env=dict(TEST_ENV), timeout=60)
        check("commands other than `gui` never load the window or PySide6",
              "LOADED: []" in done.stdout, (done.stdout + done.stderr).strip()[-200:])
finally:
    end_section()
    with contextlib.suppress(Exception):
        logins._stop_tool_agent(logins._tool_gnupg_home())
    with contextlib.suppress(Exception):
        subprocess.run([sys.executable, str(ENTRY), "download", "--stop"], capture_output=True, timeout=30)
    shutil.rmtree(SCRATCH, ignore_errors=True)
    shutil.rmtree(OWN, ignore_errors=True)

# ---------------------------------------------------------------- summary
out("")
out("══ SUMMARY " + "═" * 70, "H")
out(f"  {'section':<44}{'PASS':>6}{'FAIL':>6}{'SKIP':>6}{'WARN':>6}{'OLD':>5}{'time':>9}")
grand = {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN": 0, "OBSOLETE": 0}
for letter, counts in TOTALS.items():
    for k in grand:
        grand[k] += counts[k]
    line = (f"  {letter}  {SECTION_NAME.get(letter, '')[:40]:<41}{counts['PASS']:>6}{counts['FAIL']:>6}"
            f"{counts['SKIP']:>6}{counts['WARN']:>6}{counts['OBSOLETE']:>5}{SECTION_TIME.get(letter, 0):>8.1f}s")
    out(line, "FAIL" if counts["FAIL"] else "")
total_time = sum(SECTION_TIME.values())
out(f"  {'TOTAL':<44}{grand['PASS']:>6}{grand['FAIL']:>6}{grand['SKIP']:>6}{grand['WARN']:>6}"
    f"{grand['OBSOLETE']:>5}{total_time:>8.1f}s")
out("")
POINTS = [("A", "works, with no silent errors", "ABDILU"), ("B", "runs quickly", "J"),
          ("C", "easy to follow", "R"), ("D", "secure and hardened", "CEFGH")]
out("  YOUR POINTS A-D                               PASS  FAIL  SKIP  WARN   sections", "H")
for point, title, letters in POINTS:
    sums = {k: sum(TOTALS.get(x, {}).get(k, 0) for x in letters) for k in ("PASS", "FAIL", "SKIP", "WARN")}
    ran = [x for x in letters if x in TOTALS]
    if not ran:
        continue
    out(f"  Point {point}: {title:<36}{sums['PASS']:>6}{sums['FAIL']:>6}{sums['SKIP']:>6}{sums['WARN']:>6}"
        f"   {' '.join(ran)}", "FAIL" if sums["FAIL"] else "")
out("")
if grand["FAIL"]:
    out(f"RESULT: {grand['FAIL']} FAILED", "FAIL")
    for line in FAILED:
        out(f"  - {line}")
else:
    out(f"RESULT: ALL {grand['PASS']} CHECKS PASSED" + (f" ({grand['WARN']} warnings)" if grand["WARN"] else ""),
        "PASS")
if OPT.log:
    with open(OPT.log, "w", encoding="utf-8") as fh:
        fh.write("\n".join(LOG_LINES) + "\n")
        for name, raw in RAW_LOGS:
            fh.write(f"\n\n{'=' * 30} raw output of {name} {'=' * 30}\n{raw}")
    print(f"Full report written to {OPT.log}")
sys.exit(1 if grand["FAIL"] else 0)
