"""tests/test_speed_floor.py: the playback and sign-in speed changes (Linux 15.4.5, Mac 15.4.6) still work,
and how close each step is to its floor.

Offline: nothing here reaches YouTube. A stand-in yt-dlp (a few lines of Python, put where the launcher
runs yt-dlp) plays a failing stream. Checks, each "PASS", "WARN" (slower than its target: worth a look,
not broken) or "FAIL" (it did not work):
  1. starting mpv: the launcher is tested while mpv starts, so the start takes about as long as the
     launcher test alone; the floor is Python loading yt-dlp, measured here first
  2. the launcher is written with --ignore-config --no-plugin-dirs without asking yt-dlp's option parser;
     a yt-dlp older than 2025.03.21 gets a launcher without --no-plugin-dirs, as before
  3. a launcher that does not work: mpv is started again with the yt-dlp program (or none is left behind)
  4. a stream that fails is reported as soon as mpv has left it, not after 25 s per attempt
     (`play` and `play --no-keep-alive` / `queue play`)
  5. the launcher hands over a link at once when YouTube asks for no wait, and still waits when it does
  6. sign-in: yt-dlp's cookie reader is loaded while the window is open, so reading the login after you
     close it takes milliseconds

Needs mpv for 1, 3 and 4 (skipped without it). Runs in a throw-away HOME; mpv plays to a null output.
Run: python tests/test_speed_floor.py   (as your normal account; exit 1 on a FAIL)
"""
import importlib
import importlib.util
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="t-speed-floor-"))
HOME, RUN, MPV_HOME = ROOT / "home", ROOT / "run", ROOT / "mpv-home"
for folder in (HOME, RUN, MPV_HOME):
    folder.mkdir(mode=0o700)
(MPV_HOME / "mpv.conf").write_text("ao=null\n")
for key in [k for k in os.environ if k.startswith(("YTMUSIC_", "MPV_", "XDG_"))]:
    del os.environ[key]
os.environ.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUN), MPV_HOME=str(MPV_HOME), YTMUSIC_NO_PREFETCH="1")
sys.path.insert(0, str(PROJECT))
fails: list[str] = []
# Not a real YouTube video: only the stand-in yt-dlp ever sees it.
FAKE_URL = "https://www.youtube.com/watch?v=AAAAAAAAAAA"


def result(ok: bool, name: str, detail: str = "") -> None:
    """Print PASS or FAIL (it did not work)."""
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  [{detail}]" if detail and not ok else ""), flush=True)
    if not ok:
        fails.append(name)


def timing(name: str, ms: float, target_ms: float, floor: str = "") -> None:
    """Print PASS when `ms` is within `target_ms`, else WARN (slow is not broken), with the floor it is held to."""
    kind = "PASS" if ms <= target_ms else "WARN"
    print(f"{kind} {name}  {ms:.0f} ms" + (f"  (floor: {floor})" if floor else "")
          + ("" if kind == "PASS" else f"  [target {target_ms:.0f} ms]"), flush=True)


def median_ms(command: list[str], runs: int = 5) -> float:
    """The median wall time of `command`, in milliseconds."""
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


constants = importlib.import_module("ytmusic_cli.constants")
hardening = importlib.import_module("ytmusic_cli.hardening")
tool_commands = importlib.import_module("ytmusic_cli.tool_commands")
Err = constants.YTMusicWrapperError

try:
    hardening._resolve_tool("mpv", constants._TRUSTED_MPV)
    have_mpv = True
except Err as exc:
    print(f"SKIP mpv checks (1, 3, 4): no usable mpv ({exc})")
    have_mpv = False


def mpv_processes(folder: Path) -> list[str]:
    """Process ids of mpv programs started for `folder` (their command line names its socket). Linux and Mac."""
    listing = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True,
                             check=False).stdout
    wanted = "--input-ipc-server=" + str(folder)
    return [line.split(None, 1)[0] for line in listing.splitlines() if wanted in line and "mpv" in line]


# ---------------------------------------------------------------- 1. starting mpv
print("1. starting mpv (the launcher test runs while mpv starts)")
floor_import = median_ms([sys.executable, "-I", "-c", "import yt_dlp"])
floor_python = median_ms([sys.executable, "-I", "-c", "pass"])
print(f"     measured floor: Python starts in {floor_python:.0f} ms, Python loading yt-dlp {floor_import:.0f} ms")
playback = importlib.import_module("ytmusic_cli.playback") if have_mpv else None
if playback is not None:
    opens = []
    for _ in range(3):
        start = time.perf_counter()
        session = playback.MpvSession.open_persistent(audio_only=True, foreground=True)
        opens.append((time.perf_counter() - start) * 1000)
        session.shutdown()
    # The launcher test is one Python loading yt-dlp plus a shell; mpv's own start (~60 ms) runs beside it.
    timing("mpv started and answering (median of 3)", statistics.median(opens), floor_import * 1.25 + 150,
           f"Python loading yt-dlp, {floor_import:.0f} ms")

# ---------------------------------------------------------------- 2. isolation options
print("2. the launcher's isolation options")
tool_commands._ytdlp_module_isolation_flags.cache_clear()
folder = Path(tempfile.mkdtemp(prefix="ytm-", dir=RUN))
path = tool_commands._ytdlp_for_mpv(folder)
text = (folder / "yt-dlp").read_text(encoding="utf-8")
result(path == str(folder / "yt-dlp"), "the launcher works and is used", path)
result("--ignore-config" in text and "--no-plugin-dirs" in text,
       "the launcher passes --ignore-config --no-plugin-dirs")
result(tool_commands._ytdlp_module_isolation_flags.cache_info().misses == 0,
       "yt-dlp's option parser was not loaded in this process to find them")
shutil.rmtree(folder)
# A yt-dlp older than 2025.03.21 has no --no-plugin-dirs. --version cannot show that (yt-dlp prints its version
# before it checks the other options), so the version it prints decides: here every version counts as old, and
# the option parser (stood in for) knows only --ignore-config.
saved = (tool_commands._NO_PLUGIN_DIRS_SINCE, tool_commands._ytdlp_module_isolation_flags)
tool_commands._NO_PLUGIN_DIRS_SINCE = "2999.01.01"
tool_commands._ytdlp_module_isolation_flags = lambda: ("--ignore-config",)
folder = Path(tempfile.mkdtemp(prefix="ytm-", dir=RUN))
try:
    path = tool_commands._ytdlp_for_mpv(folder)
    text = (folder / "yt-dlp").read_text(encoding="utf-8")
    result(path == str(folder / "yt-dlp") and "--ignore-config" in text and "--no-plugin-dirs" not in text,
           "an older yt-dlp: the launcher is written again without --no-plugin-dirs, and used")
finally:
    tool_commands._NO_PLUGIN_DIRS_SINCE, tool_commands._ytdlp_module_isolation_flags = saved
    shutil.rmtree(folder)

# ---------------------------------------------------------------- 3. a launcher that does not work
print("3. a launcher that does not work")
if playback is not None:
    saved_source, saved_program = tool_commands._ytdl_launcher_source, tool_commands._resolve_ytdlp
    tool_commands._ytdl_launcher_source = lambda *_args, **_kw: "import sys; sys.exit(3)"
    try:
        # With no trusted yt-dlp program to fall back on, mpv cannot be started at all.
        tool_commands._resolve_ytdlp = lambda: (_ for _ in ()).throw(Err("no trusted yt-dlp program (test)"))
        try:
            playback.MpvSession.open_persistent(audio_only=True, foreground=True).shutdown()
            result(False, "no yt-dlp to fall back on: mpv is not started", "it started")
        except Err:
            left = [p for p in RUN.glob("ytm-*") if mpv_processes(p)]
            result(not left and not list(RUN.glob("ytm-*")),
                   "no yt-dlp to fall back on: no mpv is left running and its folder is removed")
        # With one (a stand-in), the mpv started for the launcher is replaced by one that runs it.
        program = ROOT / "yt-dlp-program"
        program.write_text("#!/bin/sh\necho 2099.01.01\n")
        program.chmod(0o700)
        tool_commands._resolve_ytdlp = lambda: str(program)
        session = playback.MpvSession.open_persistent(audio_only=True, foreground=True)
        folder = Path(session._sock_path).parent
        running = mpv_processes(folder)
        result(session.ping() and len(running) == 1,
               "mpv runs the yt-dlp program instead, and only one mpv is running", f"{len(running)} mpv")
        session.shutdown()
    finally:
        tool_commands._ytdl_launcher_source, tool_commands._resolve_ytdlp = saved_source, saved_program

# ---------------------------------------------------------------- 4. a stream that fails
print("4. a stream that fails is reported at once")
# The stand-in yt-dlp the launcher runs for each lookup: it fails after 0.4 s (as a refused video does).
FAILING_YTDLP = ("import sys, time\n"
                 "time.sleep(0.4); print('ERROR: [youtube] AAAAAAAAAAA: Video unavailable', file=sys.stderr)\n"
                 "sys.exit(1)\n")
if playback is not None:
    saved_boot = tool_commands._YTDLP_BOOTSTRAP
    tool_commands._YTDLP_BOOTSTRAP = FAILING_YTDLP
    try:
        session = playback.MpvSession.open_persistent(audio_only=True, foreground=True)
        try:
            start = time.perf_counter()
            state = session.append_and_verify(FAKE_URL, attempt_timeout=25.0, delay=0.2, max_tries=2)
            took = time.perf_counter() - start
            result(state == "failed", "`play`: the failed track is reported as failed", state)
            # Two attempts of 0.4 s each and one 0.2 s pause; before these changes each attempt waited 25 s.
            result(took < 6.0, f"`play`: reported after {took:.1f} s (2 attempts), not 50 s", f"{took:.1f} s")
            start = time.perf_counter()
            session.replace_playlist([FAKE_URL])
            ok = session.verify_or_retry_playing([FAKE_URL], attempt_timeout=25.0, delay=0.2, max_tries=2)
            took = time.perf_counter() - start
            result(not ok, "`play --no-keep-alive` / `queue play`: the failure is reported")
            result(took < 6.0, f"`play --no-keep-alive` / `queue play`: reported after {took:.1f} s, not 50 s",
                   f"{took:.1f} s")
        finally:
            session.shutdown()
    finally:
        tool_commands._YTDLP_BOOTSTRAP = saved_boot

# ---------------------------------------------------------------- 5. the launcher's wait
print("5. the launcher's wait before handing over a link")
spec = importlib.util.spec_from_file_location("ytdl_launcher_copy", PROJECT / "ytmusic_cli" / "ytdl_launcher.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
launcher.FIXED_WAIT = None
for label, ahead, expect_wait in (("no wait asked (yt-dlp gives the current second)", 0, False),
                                  ("a 5 s wait asked (an ad before the video)", 5, True)):
    launcher.BOOT = ("import json, time, math; "
                     f"print(json.dumps({{'available_at': (math.ceil(time.time()) + {ahead}) if {ahead} "
                     "else int(time.time())}))")
    code, _text, ready = launcher.resolve([], FAKE_URL)
    wait = ready - time.time()
    result(code == 0 and ((wait > 4.0) if expect_wait else (wait <= 0.0)),
           f"{label}: waits {max(wait, 0):.1f} s", f"exit {code}, wait {wait:.2f} s")

# ---------------------------------------------------------------- 6. sign-in
print("6. reading the sign-in after the window closes")
signin = importlib.import_module("ytmusic_cli.signin")
profile = ROOT / "profile"
profile.mkdir(mode=0o700)
con = sqlite3.connect(profile / "cookies.sqlite")
con.execute("CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, originAttributes TEXT DEFAULT '', name TEXT, "
            "value TEXT, host TEXT, path TEXT, expiry INTEGER, isSecure INTEGER)")
con.executemany("INSERT INTO moz_cookies (name, value, host, path, expiry, isSecure) VALUES (?, ?, ?, ?, ?, ?)",
                [(name, "x", ".youtube.com", "/", int(time.time()) + 3600, 1) for name in ("SAPISID", "__Secure-3PSID")])
con.commit()
con.close()
already = "yt_dlp.cookies" in sys.modules
signin._preload_cookie_reader()
for thread in threading.enumerate():
    if thread.name == "cookie-reader-preload":
        thread.join(30)
result(already or "yt_dlp.cookies" in sys.modules, "the cookie reader is loaded in the background")
start = time.perf_counter()
data = signin._extract_signin_cookies("firefox", profile, False)
took = (time.perf_counter() - start) * 1000
result(b"SAPISID" in data, "the login is read from the profile")
timing("reading the login after the window closes", took, 60, "reading the browser's cookie database")

shutil.rmtree(ROOT, ignore_errors=True)
print("\nall worked" if not fails else f"\n{len(fails)} FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
