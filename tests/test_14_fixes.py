"""tests/test_14_fixes.py: the review fixes of 14.4.3 (silent errors, stray mpv cleanup, untrusted input). No network.

Each check names what it guards against; "(before: ...)" is what the code did
before the fix, so a FAIL there means that problem is back. Covers:
  1. mpv's yt-dlp launcher: a failed options save is traced (never on
     stdout, which mpv reads), leaves no .tmp file, and an answer whose
     a field mpv reads holds a control character (the ytdl_hook playlist-
     injection pattern on an old mpv) or is not readable JSON, is refused;
  2. the mpv version check says so when the version cannot be read;
  3. the symlink guard refuses a path it cannot check;
  4. stray mpv cleanup stops only our own players: the exact name mpv, a
     ytm-* folder of ours, the same process (start time / pidfd), and
     never one whose age is unknown;
  5. note bundles: hostile paths never land outside the library;
  6. the fixture recorder refuses answers with login or cookie data;
  7. the change log lives in CHANGELOG.md;
  8. deleting saved logins: a keyring that does not delete is said, the
     login stays listed, and signing out of everything still removes the
     rest (opened logins are decrypted cookies) before naming what is left.
  9. AcoustID: a key that is set (variable or key file) but cannot be used
     (not a key, no pyacoustid library, no trusted fpcalc) is said before the
     download starts, in the terminal and in the window, and the check is
     not asked for (before: every download skipped it without a word);
     pyacoustid is a locked library, and everything it loads is checked first.

SAFE ON YOUR OWN MACHINE: it runs in a throw-away HOME and runtime folder,
and its fake mpv players carry a test-only tag, so the cleanup under test
can never see (let alone stop) a real player of yours.

Run: python tests/test_14_fixes.py   (as your normal account; prints PASS/FAIL lines; exit 1 on a failure)
"""
import importlib
import importlib.util
import io
import json
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root (root ignores file permissions)")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
ROOT = Path(tempfile.mkdtemp(prefix="t14-fixes-"))
(ROOT / "home").mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
for key in [k for k in os.environ if k.startswith(("YTMUSIC_", "MPV_", "XDG_"))]:
    del os.environ[key]
os.environ.update(HOME=str(ROOT / "home"), XDG_RUNTIME_DIR=str(RUN), TMPDIR=str(RUN),
                  YTMUSIC_NO_PREFETCH="1")             # TMPDIR: where a Mac keeps opened logins
sys.path.insert(0, str(PROJECT))
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


constants = importlib.import_module("ytmusic_cli.constants")
hardening = importlib.import_module("ytmusic_cli.hardening")
download = importlib.import_module("ytmusic_cli.download")
ytdlp_run = importlib.import_module("ytmusic_cli.ytdlp_run")
tool_commands = importlib.import_module("ytmusic_cli.tool_commands")
cleanup = importlib.import_module("ytmusic_cli.mpv_cleanup")
bundles = importlib.import_module("ytmusic_cli.notes_bundle")
notes = importlib.import_module("ytmusic_cli.notes")
Err = constants.YTMusicWrapperError

# ============================================================== 1. the launcher
print("1. mpv's yt-dlp launcher")
here = ROOT / "launcher-dir"
here.mkdir()
SOURCE = tool_commands._ytdl_launcher_source(here, 0.0, constants._YTDLP_BOOTSTRAP, [])
script = here / "launcher.py"
script.write_text(SOURCE)
defs: dict = {}
exec(compile(SOURCE, "launcher-definitions", "exec"), defs)          # __name__ is not "__main__": nothing runs
OPTS = ["-J", "--no-warnings"]


def launcher_run(answer: str, *, trace: bool, read_only: bool = False):
    """Run the launcher for a link whose answer is already cached (no network). Returns the process."""
    url = f"https://music.youtube.com/watch?v={secrets.token_hex(5)}x"
    Path(defs["cache_file"](OPTS, url)).write_text(json.dumps({"created": time.time(), "ready_at": 0,
                                                               "text": answer}))
    if read_only:
        here.chmod(0o500)
    try:
        env = dict(os.environ, YTMUSIC_TRACE="1" if trace else "0")
        return subprocess.run([sys.executable, str(script), *OPTS, "--", url], capture_output=True,
                              env=env, timeout=60)
    finally:
        here.chmod(0o700)


# 14.4.3: checks of refused answers. Each launcher gets its own folder, and its yt-dlp call is replaced
# by a fixed answer, so no network is used. A refused answer kept in the cache is deleted, and a fresh
# answer is asked for again, so a refusal check cannot use the real yt-dlp.
def fake_launcher(name: str, answer: str, timeout: float = 90.0, boot_override: str = ""):
    """A launcher whose yt-dlp call prints `answer`. Returns (script, cache_file function)."""
    folder = ROOT / name
    folder.mkdir()
    (folder / "answer.txt").write_text(answer, encoding="utf-8")   # a file: no limit on the answer's size
    boot = boot_override or "import sys; sys.stdout.write(open(%r, encoding='utf-8').read())" % str(folder / "answer.txt")
    source = tool_commands._ytdl_launcher_source(folder, 0.0, boot, [], timeout)
    script_path = folder / "launcher.py"
    script_path.write_text(source)
    (folder / "ytdl-args.json").write_text(json.dumps(OPTS))
    names: dict = {}
    exec(compile(source, "launcher-definitions", "exec"), names)
    return script_path, names["cache_file"]


def fresh_run(answer: str) -> subprocess.CompletedProcess:
    """Run a launcher whose yt-dlp answer is `answer` (a fresh answer, nothing kept)."""
    script_path, _ = fake_launcher("answer-" + secrets.token_hex(4), answer)
    url = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "f"
    return subprocess.run([sys.executable, str(script_path), *OPTS, "--", url], capture_output=True, timeout=60)


CLEAN = json.dumps({"id": "x", "url": "https://rr1.googlevideo.com/a", "webpage_url": "https://www.youtube.com/watch?v=x"})
quiet = launcher_run(CLEAN, trace=False, read_only=True)
loud = launcher_run(CLEAN, trace=True, read_only=True)
check("launcher: stdout is exactly the answer, so mpv's JSON is untouched",
      quiet.stdout == CLEAN.encode() and loud.stdout == CLEAN.encode(), (quiet.stdout[:80], loud.stdout[:80]))
check("launcher: a failed options save does not stop playback (exit 0)",
      quiet.returncode == loud.returncode == 0, (quiet.returncode, loud.returncode))
check("launcher: without YTMUSIC_TRACE nothing is printed to stderr", quiet.stderr == b"", quiet.stderr[:200])
check("launcher: with YTMUSIC_TRACE=1 the failed save is traced by error type, no path (before: silent)",
      b"[trace] ytdl-launcher: could not save the options" in loud.stderr and b"PermissionError" in loud.stderr
      and str(here).encode() not in loud.stderr, loud.stderr[:300])
(here / "is-a-dir").mkdir()
try:
    defs["save"](str(here / "is-a-dir"), ["x"])
    raised = False
except OSError:
    raised = True
check("launcher save(): a failed rename still raises", raised)
check("launcher save(): no .tmp file is left behind (before: left)", not list(here.glob("is-a-dir.tmp*")),
      [p.name for p in here.iterdir()])
NL, CR, TAB = chr(10), chr(13), chr(9)
# 14.4.3: every string mpv could read is checked, lists included, and an unreadable answer is refused.
for label, answer in (
        ("a line break in an entry's url", {"_type": "playlist", "entries": [{"url": "https://a" + NL + "file:///etc/passwd"}]}),
        ("a carriage return in webpage_url", {"id": "x", "webpage_url": "https://www.youtube.com/x" + CR + "av://lavfi"}),
        ("a line break deep in a nested format list", {"formats": [{"fragments": [{"url": "https://a" + NL + "b"}]}]}),
        ("a line break in a list of strings (before: passed)", {"entries": ["https://a" + NL + "file:///etc/passwd"]}),
        ("a line break in an id (before: passed)", {"id": "x" + NL + "av://lavfi", "url": "https://rr1.googlevideo.com/a"}),
        ("a line break in the title (mpv writes titles into playlists)", {"title": "a" + NL + "b", "url": "https://a"}),
        ("a tab in a url (mpv refuses every control character)", {"webpage_url": "https://www.youtube.com/x" + TAB + "y"})):
    proc = fresh_run(json.dumps(answer))
    check(f"launcher refuses an answer with {label} (ytdl_hook playlist injection)",
          proc.returncode == 1 and proc.stdout == b"" and b"control character" in proc.stderr
          and b"playlist-injection" in proc.stderr and b"CVE-" not in proc.stderr,
          (proc.returncode, proc.stdout[:60], proc.stderr[:160]))
TEXT_FIELD = json.dumps({"id": "x", "url": "https://rr1.googlevideo.com/a", "description": "two" + NL + "lines",
                         "tags": ["a" + NL + "b"], "comments": [{"text": "x" + NL + "y"}]})
proc = launcher_run(TEXT_FIELD, trace=False)
check("launcher passes line breaks in free text (description, tags, comments) unchanged",
      proc.returncode == 0 and proc.stdout == TEXT_FIELD.encode(), (proc.returncode, proc.stderr[:120]))
proc = fresh_run("not json at all")
check("launcher refuses an answer that is not JSON (before: passed; fail closed)",
      proc.returncode == 1 and proc.stdout == b"" and b"not valid JSON" in proc.stderr,
      (proc.returncode, proc.stdout[:60], proc.stderr[:120]))
deep = {"a": 0}
for _ in range(60):
    deep = {"a": deep}
proc = fresh_run(json.dumps(deep))
check("launcher refuses an answer nested deeper than 50 levels (before: passed)",
      proc.returncode == 1 and b"nests deeper than 50 levels" in proc.stderr, (proc.returncode, proc.stderr[:120]))
proc = fresh_run("[" * 100000 + "]" * 100000)
check("launcher refuses an answer too deep for the JSON reader (before: passed; fail closed)",
      proc.returncode == 1 and (b"nests too deeply" in proc.stderr or b"nests deeper than 50 levels" in proc.stderr),
      (proc.returncode, proc.stderr[:120]))      # which message depends on the Python build; both refuse

# 14.4.3: a refused answer is never kept or played (see fake_launcher above).
BAD_ANSWER = json.dumps({"entries": ["https://a" + NL + "file:///etc/passwd"]})
bad_script, bad_cache = fake_launcher("refused-bad", BAD_ANSWER)
clean_script, clean_cache = fake_launcher("refused-clean", CLEAN)
url_refused = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "r"
kept_path = Path(bad_cache(OPTS, url_refused))
kept_path.write_text(json.dumps({"created": time.time(), "ready_at": 0, "text": BAD_ANSWER}))
proc = subprocess.run([sys.executable, str(bad_script), *OPTS, "--", url_refused], capture_output=True, timeout=60)
check("a kept answer that is refused is deleted and not played (before: kept for up to 2 hours)",
      proc.returncode == 1 and proc.stdout == b"" and not kept_path.exists(),
      (proc.returncode, proc.stdout[:60], kept_path.exists()))

url_clean = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "c"
kept_clean = Path(clean_cache(OPTS, url_clean))
kept_clean.write_text(json.dumps({"created": time.time(), "ready_at": 0, "text": BAD_ANSWER}))
proc = subprocess.run([sys.executable, str(clean_script), *OPTS, "--", url_clean], capture_output=True, timeout=60)
check("a refused kept answer is replaced by a fresh clean one, and the refused copy is gone",
      proc.returncode == 0 and proc.stdout == CLEAN.encode() and not kept_clean.exists(),
      (proc.returncode, proc.stdout[:60], kept_clean.exists()))

url_look = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "p"
look_path = Path(bad_cache(OPTS, url_look))
proc = subprocess.run([sys.executable, str(bad_script), "--ytm-prefetch", url_look], capture_output=True, timeout=60)
check("look-ahead: a refused answer is not saved (before: saved and later played)",
      proc.returncode == 1 and not look_path.exists(), (proc.returncode, proc.stderr[:120]))
look_clean = Path(clean_cache(OPTS, url_look))
proc = subprocess.run([sys.executable, str(clean_script), "--ytm-prefetch", url_look], capture_output=True, timeout=60)
check("look-ahead: a clean answer is still saved, so the look-ahead keeps working",
      proc.returncode == 0 and look_clean.exists(), (proc.returncode, proc.stderr[:120]))

# 14.4.3: an answer that is not JSON is refused and nothing is kept, on either path.
NOT_JSON = "not json at all"
nj_script, nj_cache = fake_launcher("refused-not-json", NOT_JSON)
url_nj = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "n"
nj_path = Path(nj_cache(OPTS, url_nj))
proc = subprocess.run([sys.executable, str(nj_script), "--ytm-prefetch", url_nj], capture_output=True, timeout=60)
check("look-ahead: an answer that is not JSON is refused and nothing is kept (before: saved)",
      proc.returncode == 1 and not nj_path.exists(), (proc.returncode, proc.stderr[:120], nj_path.exists()))
proc = subprocess.run([sys.executable, str(nj_script), *OPTS, "--", url_nj], capture_output=True, timeout=60)
check("playback: an answer that is not JSON is refused, nothing is printed, nothing is kept",
      proc.returncode == 1 and proc.stdout == b"" and not nj_path.exists(), (proc.returncode, proc.stdout[:60]))
nj_path.write_text(json.dumps({"created": time.time(), "ready_at": 0, "text": NOT_JSON}))
proc = subprocess.run([sys.executable, str(nj_script), *OPTS, "--", url_nj], capture_output=True, timeout=60)
check("a kept answer that is not JSON is deleted, and the fresh answer is refused too",
      proc.returncode == 1 and not nj_path.exists(), (proc.returncode, nj_path.exists()))

# ============================================================== 2. mpv version check
# 15.0.2 Q-M5: the launcher is a real module (checked by ruff and mypy) and its yt-dlp call has a time limit.
import unittest.mock  # noqa: E402

check("Q-M5 the launcher text has exactly the five filled-in lines and compiles",
      all(f"{name} = " in SOURCE and "# SET-BY-LOADER" not in SOURCE.split(f"{name} = ", 1)[1].split("\n", 1)[0]
          for name in ("HERE", "FIXED_WAIT", "BOOT", "EXTRA", "RESOLVE_TIMEOUT"))
      and defs["RESOLVE_TIMEOUT"] == 90.0 and defs["FIXED_WAIT"] == 0.0 and defs["EXTRA"] == [])
check("Q-M5 the default time limit is the one constants names", defs["RESOLVE_TIMEOUT"] == constants._YTDLP_RESOLVE_TIMEOUT)
real_text = Path(tool_commands.__file__).with_name("ytdl_launcher.py").read_text(encoding="utf-8")
for label, damaged in (("a missing line", real_text.replace('BOOT: str = ""  # SET-BY-LOADER', "")),
                       ("a line twice", real_text + '\nHERE: str = ""  # SET-BY-LOADER\n')):
    try:
        with unittest.mock.patch.object(Path, "read_text", return_value=damaged):
            tool_commands._ytdl_launcher_source(here, 0.0, "x", [])
        refused = False
    except Err as exc:
        refused = "damaged" in str(exc)
    check(f"Q-M5 a launcher file with {label} is refused loudly, never used", refused)
try:
    with unittest.mock.patch.object(Path, "read_text", side_effect=FileNotFoundError(2, "No such file")):
        tool_commands._ytdl_launcher_source(here, 0.0, "x", [])
    refused = False
except Err as exc:
    refused = "missing or unreadable" in str(exc)
check("Q-M5 a missing launcher file is a clear error, not a quiet fall back", refused)

stuck_dir = ROOT / "stuck"
stuck_dir.mkdir()
child_pid_file = stuck_dir / "grandchild.pid"
# A yt-dlp that never answers, and has started a helper of its own (as yt-dlp does for JavaScript challenges).
(stuck_dir / "stuck_child.py").write_text(
    "import os, time\nopen(%r, 'w').write(str(os.getpid()))\ntime.sleep(120)\n" % str(child_pid_file), encoding="utf-8")
stuck_boot = ("import subprocess, sys, time\n"
              "subprocess.Popen([sys.executable, %r])\n"
              "time.sleep(120)\n") % str(stuck_dir / "stuck_child.py")
stuck_script, _ = fake_launcher("stuck-answer", "{}", timeout=1.5, boot_override=stuck_boot)
url_stuck = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "s"


def alive(pid: int) -> bool:
    """True while a process with this id exists and is not a zombie."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    status = Path(f"/proc/{pid}/status")
    if status.exists():
        return "State:\tZ" not in status.read_text()
    return True


def run_bounded(command: list, limit: float = 20.0):
    """Run a command for at most `limit` seconds. Returns (exit code, stdout, stderr, hung).

    The output goes to files, not pipes: a launcher that fails to stop its yt-dlp leaves a helper holding
    the output open, and waiting for a pipe to close would then wait for ever. This one gives up after
    `limit`, ends the launcher's own process group, and reports hung=True: a plain FAIL line, not a stuck test.
    """
    out_path, err_path = ROOT / "bounded.out", ROOT / "bounded.err"
    with open(out_path, "wb") as out_file, open(err_path, "wb") as err_file:
        proc = subprocess.Popen(command, stdout=out_file, stderr=err_file, start_new_session=True)
        try:
            proc.wait(timeout=limit)
            hung = False
        except subprocess.TimeoutExpired:
            hung = True
            try:
                os.killpg(proc.pid, 9)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)
    return proc.returncode, out_path.read_bytes(), err_path.read_bytes(), hung


def kill_helper() -> int:
    """End the helper the fake yt-dlp started, if it is still there (a failed run leaves it). Returns its id."""
    pid = int(child_pid_file.read_text()) if child_pid_file.exists() and child_pid_file.read_text().strip() else 0
    if pid > 0 and alive(pid):
        os.kill(pid, 9)
    return pid


started = time.monotonic()
code, out, err, hung = run_bounded([sys.executable, str(stuck_script), *OPTS, "--", url_stuck])
took = time.monotonic() - started
check("Q-M5 a yt-dlp that never answers is stopped: exit 124, no output, within a few seconds",
      not hung and code == 124 and out == b"" and took < 20, ("hung" if hung else code, out[:50], round(took, 1)))
check("Q-M5 ... and a line on stderr says so (mpv's log shows it)",
      b"gave no answer within 1.5 seconds and was stopped" in err, err[:200])
grandchild = int(child_pid_file.read_text()) if child_pid_file.exists() and child_pid_file.read_text().strip() else 0
time.sleep(0.3)
helper_gone = grandchild > 0 and not alive(grandchild)
kill_helper()                                      # tidy up first, whatever the check says
check("Q-M5 ... and the helper yt-dlp had started is gone too (the whole group was stopped)",
      helper_gone, f"helper {grandchild} was still running" if grandchild else "the helper never started")
child_pid_file.unlink(missing_ok=True)
code, out, err, hung = run_bounded([sys.executable, str(stuck_script), "--ytm-prefetch", url_stuck])
kept = list(stuck_script.parent.glob("resolved-*.json"))
kill_helper()
check("Q-M5 the look-ahead call that times out keeps nothing and exits 124",
      not hung and code == 124 and not kept, ("hung" if hung else code, kept))
slow_ok = fresh_run("{\"id\": \"x\", \"url\": \"https://rr1.googlevideo.com/a\"}")
check("Q-M5 a yt-dlp that answers in time is unaffected by the limit", slow_ok.returncode == 0 and b"googlevideo" in slow_ok.stdout)

print("2. the mpv version check")
fake = ROOT / "fake-mpv"


def version_output(first_line: str, resolve_ok: bool = True) -> str:
    """What _check_mpv_version() prints for an mpv whose --version starts with `first_line`."""
    fake.write_text(f"#!/bin/sh\necho '{first_line}'\n")
    fake.chmod(0o755)
    ytdlp_run._MPV_VERSION_SETTLED = False
    saved = ytdlp_run._resolve_tool

    def resolve(name, trusted):
        """Stand-in for _resolve_tool: the fake mpv, or the error a missing mpv gives."""
        if not resolve_ok:
            raise Err("mpv not found")
        return str(fake)
    ytdlp_run._resolve_tool = resolve
    buf = io.StringIO()
    try:
        with redirect_stderr(buf):
            ytdlp_run._check_mpv_version()
    finally:
        ytdlp_run._resolve_tool = saved
    return buf.getvalue()


check("version: 0.41.0 gets the old-mpv warning",
      "mpv 0.41.0 does not refuse control characters" in version_output("mpv v0.41.0 Copyright"))
check("version: '0.37.0' (no v) gets the old-mpv warning",
      "mpv 0.37.0 does not refuse control characters" in version_output("mpv 0.37.0 Copyright"))
check("version: 0.42.0 prints nothing", version_output("mpv v0.42.0 Copyright") == "")
said = version_output("something else entirely")
check("version: an unreadable version is said (before: silent)", "could not read mpv's version" in said, said)
check("version: a missing mpv prints nothing here (starting it reports that)", version_output("", resolve_ok=False) == "")

# A slow mpv: its own warning, and the check is NOT settled, so the next start asks again (before: cached forever)
slow = ROOT / "slow-mpv"
slow.write_text("#!/bin/sh\nsleep 5\necho 'mpv v0.42.0'\n")
slow.chmod(0o755)
saved_fake, saved_timeout = fake, None
ytdlp_run._MPV_VERSION_SETTLED = False
saved = ytdlp_run._resolve_tool
ytdlp_run._resolve_tool = lambda name, trusted: str(slow)
_real_run = ytdlp_run.subprocess.run


def _short_run(*args, **kwargs):
    """Same as subprocess.run, but the wait is 0.3 s so the test stays quick."""
    kwargs["timeout"] = 0.3
    return _real_run(*args, **kwargs)


ytdlp_run.subprocess.run = _short_run
buf = io.StringIO()
try:
    with redirect_stderr(buf):
        ytdlp_run._check_mpv_version()
    first_settled = ytdlp_run._MPV_VERSION_SETTLED
    with redirect_stderr(buf):
        ytdlp_run._check_mpv_version()
finally:
    ytdlp_run.subprocess.run = _real_run
    ytdlp_run._resolve_tool = saved
said = buf.getvalue()
check("version: a slow mpv gets its own warning (not 'could not read')",
      "did not answer" in said and "could not read" not in said, said)
check("version: a slow mpv is not settled, so the next start asks again", first_settled is False)


# ============================================================== 3. symlink guard
print("3. the symlink guard")
area = ROOT / "guard"
area.mkdir()
(area / "plain").write_text("x")
(area / "link").symlink_to(area / "plain")


def guard(path: Path) -> str:
    """'ok', or the refusal message of _ensure_not_symlink."""
    try:
        hardening._ensure_not_symlink(path, "test file")
        return "ok"
    except Err as exc:
        return str(exc)


check("guard: a file that does not exist yet is fine", guard(area / "new") == "ok")
check("guard: a missing folder on the way is fine", guard(area / "nope" / "new") == "ok")
check("guard: a plain file is fine", guard(area / "plain") == "ok")
check("guard: a symlink is refused", "symlinked" in guard(area / "link"))
locked = area / "locked"
locked.mkdir()
locked.chmod(0o000)
try:
    res = guard(locked / "file")
finally:
    locked.chmod(0o700)
check("guard: a path that cannot be checked is refused (before: allowed)",
      "could not be checked" in res and "PermissionError" in res, res)

# ============================================================== 4. stray mpv cleanup
print("4. stray mpv cleanup")
if not sys.platform.startswith("linux"):
    print("SKIP stray mpv cleanup: on a Mac it is checked by tests/test_14_macos.py, section 8")
else:
    # A tag only this test uses: the cleanup under test sees our fake players and nothing of yours.
    cleanup._MPV_TAG_ENV = f"YTMUSIC_TEST_TAG_{secrets.token_hex(4)}"
    cleanup._ORPHAN_MIN_AGE = 0                          # the 15-second grace would only slow the test
    parent = hardening._mpv_parent_dir()
    parent.mkdir(parents=True, exist_ok=True)
    SLEEPER = ("import os, signal, time\n"
               "if 'IGNTERM' in os.environ: signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
               "time.sleep(300)")
    started: list[subprocess.Popen] = []


    def fake_player(name: str = "mpv", tagged: bool = True, folder: Path | None = None, ignore_term: bool = False):
        """A process that looks like an mpv of ours: argv[0] is `name`, with --input-ipc-server in `folder`."""
        folder = folder or Path(tempfile.mkdtemp(prefix="ytm-", dir=parent))
        env = {k: v for k, v in os.environ.items() if not k.startswith("YTMUSIC_TEST_TAG_")}
        if tagged:
            env[cleanup._MPV_TAG_ENV] = "1"
        if ignore_term:
            env["IGNTERM"] = "1"
        proc = subprocess.Popen(["bash", "-c", 'exec -a "$0" "$1" -c "$2" "$3"', name, sys.executable, SLEEPER,
                                 f"--input-ipc-server={folder / 'mpv.sock'}"], env=env, start_new_session=True)
        started.append(proc)
        time.sleep(0.4)
        return proc, folder


    def alive(proc: subprocess.Popen) -> bool:
        """True while the process runs."""
        return proc.poll() is None


    try:
        elsewhere = ROOT / "home" / "not-a-ytm-folder"
        elsewhere.mkdir()
        link_folder = parent / "ytm-linked"
        link_folder.symlink_to(elsewhere)
        ours = fake_player()
        foreign = fake_player(folder=elsewhere)
        lookalike = fake_player(name="mpvpaper")
        untagged = fake_player(tagged=False)
        stubborn = fake_player(ignore_term=True)
        linked = fake_player(folder=link_folder)
        start = time.monotonic()
        cleanup._reap_orphan_mpv()
        took = time.monotonic() - start
        time.sleep(0.3)
        check("cleanup: our stray mpv is stopped", not alive(ours[0]))
        check("cleanup: its ytm-* folder is removed", not ours[1].exists())
        check("cleanup: a tagged mpv whose socket is not in a ytm-* folder of ours is left alone (before: stopped)",
              alive(foreign[0]))
        check("cleanup: a program merely named like mpv ('mpvpaper') is left alone (before: stopped)", alive(lookalike[0]))
        check("cleanup: an untagged mpv is left alone", alive(untagged[0]))
        check("cleanup: a ytm-* folder that is a symlink does not count as ours", alive(linked[0]))
        check("cleanup: an mpv that ignores SIGTERM is forced (SIGKILL) after about 2 s",
              not alive(stubborn[0]) and took < 6, f"took {took:.1f} s")
        victim, _ = fake_player(folder=elsewhere)
        ticks = cleanup._proc_start_ticks(victim.pid)
        check("kill: a process whose start time changed is not signalled (a reused process number)",
              cleanup._kill_with_escalation(victim.pid, (ticks or 0) + 1) is False and alive(victim))
        sent = cleanup._kill_with_escalation(victim.pid, ticks)
        time.sleep(0.2)
        check("kill: the same process (start time matches) is stopped", sent and not alive(victim))
        if hasattr(os, "pidfd_open"):
            saved_open = os.pidfd_open
            del os.pidfd_open
            try:
                victim, _ = fake_player(folder=elsewhere, ignore_term=True)
                sent = cleanup._kill_with_escalation(victim.pid, cleanup._proc_start_ticks(victim.pid))
                time.sleep(0.2)
                check("kill without pidfd (an older kernel): still stopped, by start-time checks", sent and not alive(victim))
            finally:
                os.pidfd_open = saved_open
        gone = subprocess.Popen(["true"])
        gone.wait()
        check("kill: a process that has ended is not signalled", cleanup._kill_with_escalation(gone.pid, 1) is False)
        saved_age = cleanup._proc_age_seconds
        cleanup._proc_age_seconds = lambda pid, start=None: None
        try:
            unknown_age = fake_player()
            cleanup._reap_orphan_mpv()
        finally:
            cleanup._proc_age_seconds = saved_age
        check("cleanup: an mpv whose age cannot be read is left alone (before: stopped)", alive(unknown_age[0]))
    finally:
        for proc in started:
            if alive(proc):
                proc.kill()
                proc.wait()

# ============================================================== 5. note bundles
print("5. note bundles read as untrusted")
lib = ROOT / "library"
lib.mkdir()
outside = ROOT / "outside"
outside.mkdir()
(lib / "planted").symlink_to(outside)                # a library folder that really points elsewhere
store = notes.NotesStore(ROOT / "notes-store")


def bundle_with(rel: str, n: int, link: bool = False) -> Path:
    """A bundle whose manifest names one track at `rel`."""
    zpath = ROOT / f"bundle{n}.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": "ytmusic-notes-bundle", "version": 1, "notes": {},
                                                "audio": {f"song:abcdefghij{chr(65 + n)}": {"path": rel}}}))
        info = zipfile.ZipInfo(f"audio/{rel}")
        if link:
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(info, b"\x00" * 64)
    return zpath


HOSTILE = ["../escape.mp3", "/tmp/absolute.mp3", "a\\..\\b.mp3", "sub/../../x.mp3", "planted/inside.mp3",
           "ok/evil.sh", "bad\x1bname.mp3"]
reports = [(rel, bundles.import_bundle(bundle_with(rel, n), lib, store=store)) for n, rel in enumerate(HOSTILE)]
reports.append(("a symlink member", bundles.import_bundle(bundle_with("linkme.mp3", 20, link=True), lib, store=store)))
check(f"bundles: none of {len(reports)} hostile tracks is imported", all(r.tracks == 0 for _, r in reports),
      [rel for rel, r in reports if r.tracks])
check("bundles: each one is listed as skipped", all(r.skipped for _, r in reports),
      [rel for rel, r in reports if not r.skipped])
check("bundles: nothing is written outside the library", not list(outside.iterdir())
      and not list(ROOT.glob("escape.mp3")) and not Path("/tmp/absolute.mp3").exists())
report = bundles.import_bundle(bundle_with("Artist/Album/01 song.mp3", 21), lib, store=store)
check("bundles: a normal track still imports", report.tracks == 1 and (lib / "Artist/Album/01 song.mp3").is_file(),
      report.skipped)

# ============================================================== 6. fixture recorder
print("6. the fixture recorder keeps logins out of git")
spec = importlib.util.spec_from_file_location("record_fixtures", PROJECT / "tools" / "record_fixtures.py")
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)
for name in ("youtube_live.json", "youtube_recordings.json"):
    path = PROJECT / "tests" / "fixtures" / name
    if path.is_file():
        found = recorder.secret_markers(json.loads(path.read_text(encoding="utf-8")))
        check(f"recorder: the committed {name} holds no login or cookie data", not found, found[:3])
planted = {"a": [{"Cookie": "x"}], "b": "SAPISID=abc; __Secure-3PSID=def", "e": {"LOGIN_INFO": 1},
           "d": "Authorization: Bearer ya29.abcdefghijklmnopqrstuvwxyz0123"}
found = sorted(set(recorder.secret_markers(planted)))
check("recorder: planted cookie names, keys and a Bearer token are all found", len(found) == 5, found)
check("recorder: a found token is named by kind, never printed", not any("ya29" in f for f in found), found)
check("recorder: ordinary words ('Cookie Jar', 'Bearer of bad news') are not mistaken for logins",
      recorder.secret_markers({"title": "Cookie Jar", "lyrics": "Bearer of bad news"}) == [])

# ============================================================== 7. change log
print("7. the change log")
changelog = PROJECT / "CHANGELOG.md"
init_doc = importlib.import_module("ytmusic_cli").__doc__ or ""
check("CHANGELOG.md exists and holds every version back to 11.6.10",
      changelog.is_file() and "## CHANGES IN 14.4.2" in changelog.read_text(encoding="utf-8")
      and "## CHANGES IN 11.6.10" in changelog.read_text(encoding="utf-8"))
check("ytmusic_cli/__init__.py keeps the guide and points to CHANGELOG.md, without the old entries",
      "MODULE MAP" in init_doc and "CHANGELOG.md" in init_doc and "CHANGES IN " not in init_doc)

# Q-M6: the version is written once. (Before: __init__.py and constants.py each held a copy and the entry
# file's name a third, so a hand edit could make `ytmusic_cli.__version__` differ from what --version prints.)
package = importlib.import_module("ytmusic_cli")
check("Q-M6 ytmusic_cli.__version__ is the very same string as constants.__version__",
      package.__version__ is constants.__version__ and constants.__version__.startswith(("1", "2", "3", "4", "5", "6", "7", "8", "9")),
      f"{package.__version__!r} vs {constants.__version__!r}")
init_source = (PROJECT / "ytmusic_cli" / "__init__.py").read_text(encoding="utf-8")
check("Q-M6 __init__.py passes the version on and does not type a second copy",
      "from .constants import __version__" in init_source
      and not [line for line in init_source.splitlines() if line.startswith("__version__")])
check("Q-M6 the entry file's name is worked out from the version, and that file exists next to the package",
      constants._ENTRY_NAME == f"{constants.__version__}.py" and (constants._HERE / constants._ENTRY_NAME).is_file(),
      f"{constants._ENTRY_NAME!r} in {constants._HERE}")

# Q-M8: the cleanup's age floor outlasts the wait for a new mpv's socket (a player still starting is not yet
# remembered as the live session, so its age is all that protects it).
check("Q-M8 the cleanup's age floor is longer than the time open_persistent waits for mpv's socket",
      constants._ORPHAN_MIN_AGE > constants._MPV_SOCKET_WAIT, f"{constants._ORPHAN_MIN_AGE} vs {constants._MPV_SOCKET_WAIT}")
playback_source = (PROJECT / "ytmusic_cli" / "playback.py").read_text(encoding="utf-8")
check("Q-M8 open_persistent waits for _MPV_SOCKET_WAIT, not a number typed again",
      "+ _MPV_SOCKET_WAIT" in playback_source and "time.monotonic() + 20" not in playback_source)

# ============================================================== 8. deleting saved logins
print("8. deleting saved logins never fails quietly")
keyring_logins = importlib.import_module("ytmusic_cli.keyring_logins")
cookie_files = importlib.import_module("ytmusic_cli.cookie_files")
signin = importlib.import_module("ytmusic_cli.signin")
# Stand-ins: no real keyring, no real gpg-agent. Each name's answer to "clear" and "lookup" is set per check.
ANSWERS: dict[str, dict[str, tuple[int, bytes, bytes]]] = {}


def fake_secret_tool(arguments, data=b""):
    """Answer like secret-tool would, from ANSWERS[name][action] (default: success, nothing found)."""
    action, name = arguments[0], arguments[-1]
    code, out, err = ANSWERS.get(name, {}).get(action, (0, b"", b""))
    return subprocess.CompletedProcess(arguments, code, out, err)


keyring_logins._secret_tool = fake_secret_tool
keyring_logins._forget_kept_passwords = lambda: None
signin._forget_kept_passwords = lambda: None
# The secret-tool branch is checked here, so the real Keychain of a Mac is never touched.
MAC_VERSION = hasattr(keyring_logins, "_keyring_delete")      # the Mac version keeps a Keychain branch
if MAC_VERSION:
    keyring_logins.IS_MAC = False


def listed(*names):
    """Make exactly `names` the saved logins in cookies.json."""
    cfg = cookie_files._load_cookie_config()
    cfg["keyring_logins"] = list(names)
    cookie_files._save_cookie_config(cfg)


def delete(name):
    """'ok', or the error _delete_keyring_login raised."""
    try:
        keyring_logins._delete_keyring_login(name)
        return "ok"
    except Err as exc:
        return str(exc)


def still_listed():
    """The saved logins cookies.json lists now."""
    return cookie_files._keyring_names(cookie_files._load_cookie_config())


listed("alpha")
check("delete: a login the keyring removes is unlisted", delete("alpha") == "ok" and still_listed() == [])
listed("alpha")
ANSWERS["alpha"] = {"clear": (1, b"", b"Cannot unlock collection"), "lookup": (0, b"SEALED", b"")}
res = delete("alpha")
check("delete: a login the keyring could NOT remove raises and stays listed (before: unlisted, still stored)",
      "could not be removed" in res and "Cannot unlock collection" in res and still_listed() == ["alpha"], res)
ANSWERS["alpha"] = {"clear": (1, b"", b""), "lookup": (1, b"", b"")}
check("delete: a failed clear of a login that is already gone counts as done",
      delete("alpha") == "ok" and still_listed() == [])
listed("alpha")
ANSWERS["alpha"] = {"clear": (1, b"", b""), "lookup": (1, b"", b"Cannot autolaunch D-Bus")}
res = delete("alpha")
check("delete: when the keyring cannot even be asked, it is not taken for success",
      "could not be removed" in res and still_listed() == ["alpha"], res)

# Sign out of everything with one stuck login: the rest is still deleted, and the stuck one is named.
listed("alpha", "beta")
ANSWERS["alpha"] = {"clear": (1, b"", b"Cannot unlock collection"), "lookup": (0, b"SEALED", b"")}
ANSWERS["beta"] = {}
profiles = cookie_files._cookie_folder(create=True)
PROFILE = profiles / ("work.enc" if MAC_VERSION else "work.gpg")   # the Mac version keeps .enc
PROFILE.write_bytes(b"sealed")
opened_dir = keyring_logins._unlocked_dir()
opened_files = [opened_dir / "use-aaaa.txt", opened_dir / "use-bbbb.txt"]
for path in opened_files:
    path.write_bytes(b"decrypted cookies")
try:
    signin._clear_all_logins()
    res = "no error"
except Err as exc:
    res = str(exc)
check("sign out with one stuck login: it is named as NOT deleted, with what WAS deleted (before: silent)",
      "NOT deleted" in res and "alpha" in res.split("NOT deleted")[1] and "saved login 'beta'" in res, res)
check("... and the rest still went: the other login, the cookie profile and every opened login",
      still_listed() == ["alpha"] and not PROFILE.exists()
      and not any(p.exists() for p in opened_files), (still_listed(), [p.name for p in opened_dir.iterdir()]))

if MAC_VERSION:
    # The Keychain branch, with a stand-in Keychain that refuses (locked, or no answer in time).
    def refusing_keychain(name):
        """A Keychain that will not delete."""
        raise Err("The Keychain did not answer within 120 s while deleting the login.")
    keyring_logins.IS_MAC = True
    keyring_logins.keychain_delete = refusing_keychain
    listed("gamma")
    res = delete("gamma")
    keyring_logins.IS_MAC = False
    check("delete on a Mac: a Keychain that refuses or does not answer is said, and the login stays listed",
          "could not be removed from the Keychain" in res and "did not answer" in res and still_listed() == ["gamma"],
          res)

# ============================================================== 9. AcoustID: a key the check cannot use is said
print("9. AcoustID: a key that is set but cannot be used is said, never skipped quietly")
secret_files = importlib.import_module("ytmusic_cli.secret_files")
tagging = importlib.import_module("ytmusic_cli.tagging")
services = importlib.import_module("ytmusic_cli.services")
real_find_spec = importlib.util.find_spec
real_resolve = tagging._resolve_tool
GOOD_KEY = "AbCdEf1234"
key_file = ROOT / "home" / "acoustid-key.txt"


def ready(env_key=None, file_text=None, library=True, fpcalc=True):
    """_acoustid_ready() with this key setup, library and fpcalc; the key lookup starts fresh."""
    os.environ.pop("ACOUSTID_API_KEY", None)
    if env_key is not None:
        os.environ["ACOUSTID_API_KEY"] = env_key
    if file_text is None:
        key_file.unlink(missing_ok=True)
    else:
        key_file.write_text(file_text)
        key_file.chmod(0o600)
    os.environ["YT_ACOUSTID_KEY_FILE"] = str(key_file)
    secret_files._ACOUSTID_KEY_CACHE = None

    def find_spec(name, *a, **k):
        """Stand-in: says whether the optional acoustid library is installed."""
        if name == "acoustid":
            return object() if library else None
        return real_find_spec(name, *a, **k)

    def resolve(name, allow, prefer=()):
        """Stand-in for _resolve_tool: a trusted fpcalc, or the error a missing one gives."""
        if name == "fpcalc" and not fpcalc:
            raise Err("fpcalc not found in a trusted location.")
        return "/usr/bin/" + name
    importlib.util.find_spec, tagging._resolve_tool = find_spec, resolve
    try:
        return tagging._acoustid_ready()
    finally:
        importlib.util.find_spec, tagging._resolve_tool = real_find_spec, real_resolve


verify, note = ready()
check("no key at all: no check and nothing to say", (verify, note) == (False, ""), (verify, note))
verify, note = ready(env_key="abc")
check("ACOUSTID_API_KEY that is not a key: said, check off (before: treated as no key, silently)",
      not verify and "ACOUSTID_API_KEY is set but is not an AcoustID key" in note, note)
verify, note = ready(file_text="not a key!")
check("a key file that holds no key: said with its path, check off (before: silent)",
      not verify and "does not hold an AcoustID key" in note and str(key_file) in note, note)
verify, note = ready(env_key=GOOD_KEY, library=False)
check("a key but no pyacoustid library: said, check off (before: every download skipped it silently)",
      not verify and "pyacoustid library is not installed" in note and GOOD_KEY not in note, note)
verify, note = ready(file_text=GOOD_KEY, fpcalc=False)
check("a key but no trusted fpcalc: said with how to install it, check off",
      not verify and "no trusted fpcalc program was found" in note and "install:" in note, note)
verify, note = ready(env_key=GOOD_KEY, library=False, fpcalc=False)
check("both missing: one note names both", "pyacoustid" in note and "fpcalc" in note, note)
verify, note = ready(env_key=GOOD_KEY)
check("a key, the library and fpcalc: the check runs and nothing is said", (verify, note) == (True, ""), (verify, note))
verify, note = ready(env_key=GOOD_KEY, file_text="not a key!")
check("a good ACOUSTID_API_KEY wins over a bad key file: no note", (verify, note) == (True, ""), (verify, note))

# The window: services.start_download shows the note and does not ask for the check.
built = {}


class _Plan:
    """The smallest download plan start_download reads."""
    tracks = [object()]
    artist_map = album_map = track_number_map = {}
    track_total = None
    podcast_ids: set[str] = set()


class _YT:
    library_root = ROOT / "home" / "Music"


saved = {name: getattr(services, name) for name in
         ("_checked_login", "_collect_download", "_build_tasks", "_send_download", "_resolve_login",
          "_acoustid_ready")}
services._checked_login = lambda login: None
services._collect_download = lambda yt, *a, **k: (yt, _Plan())
services._resolve_login = lambda *a, **k: None
services._send_download = lambda tasks, *a, **k: {"job": 7, "tracks": 1, "placed": [1]}
services._build_tasks = lambda *a, **k: built.update(k) or ["task"]
services._acoustid_ready = lambda: (False, "an AcoustID key is set, but AcoustID tag checks are off "
                                           "for this download: the pyacoustid library is not installed.")
try:
    lines = services.start_download(_YT(), "dQw4w9WgXcQ", "song", never_ask=True)
finally:
    for name, value in saved.items():
        setattr(services, name, value)
check("window: the download's lines include the note", any(line.startswith("Note: an AcoustID key is set")
                                                          for line in lines), lines)
check("window: the download does not ask for a check that cannot run", built.get("verify_sidecar") is False,
      built.get("verify_sidecar"))

# The command line: both ways of downloading use the same answer, and the note is printed first.
cmd_source = Path(PROJECT / "ytmusic_cli" / "commands_download.py").read_text(encoding="utf-8")
check("command line: background and --wait downloads both use _acoustid_ready()",
      cmd_source.count("verify_sidecar=verify_tags") == 2 and "bool(_acoustid_api_key())" not in cmd_source
      and 'print(f"Note: {tag_note}", file=sys.stderr)' in cmd_source)
os.environ.pop("ACOUSTID_API_KEY", None)
os.environ.pop("YT_ACOUSTID_KEY_FILE", None)
secret_files._ACOUSTID_KEY_CACHE = None

# pyacoustid is a locked library, and everything it loads is checked before it loads.
# The Mac package always ships requirements-macos.lock; the Linux lock is requirements.lock.
LOCK_NAME = "requirements-macos.lock" if (PROJECT / "requirements-macos.lock").is_file() else "requirements.lock"
lock_text = (PROJECT / LOCK_NAME).read_text(encoding="utf-8")
in_text = (PROJECT / "requirements.in").read_text(encoding="utf-8")
needed = ("pyacoustid==", "audioread==", "standard-aifc==", "standard-sunau==", "standard-chunk==", "audioop-lts==")
check(f"pyacoustid and the five libraries it runs are pinned with a hash in {LOCK_NAME}",
      "\npyacoustid\n" in in_text and all(("\n" + n) in lock_text for n in needed),
      [n for n in needed if ("\n" + n) not in lock_text])
group = set(constants._LIBRARY_GROUPS["acoustid"])
check("before acoustid loads, its own files and every library it runs are checked (before: two of eleven)",
      {"acoustid", "audioread", "aifc", "sunau", "chunk", "audioop", "requests", "urllib3", "certifi", "idna",
       "charset_normalizer"} <= group, sorted(group))

# Round 6: a refused yt-dlp answer leaves its reason where the player can show it.
def refusal_run(answer: str):
    """Run a launcher whose yt-dlp answer is `answer`; return (process, the launcher's session folder)."""
    script_path, _ = fake_launcher("refusal-" + secrets.token_hex(4), answer)
    url = "https://music.youtube.com/watch?v=" + secrets.token_hex(5) + "r"
    proc = subprocess.run([sys.executable, str(script_path), *OPTS, "--", url], capture_output=True, timeout=60)
    return proc, script_path.parent


bad_proc, bad_folder = refusal_run(json.dumps({"id": "x", "url": "https://a" + chr(10) + "file:///etc/passwd"}))
note_file = bad_folder / "ytdl-refusal.json"
note = json.loads(note_file.read_text(encoding="utf-8")) if note_file.exists() else {}
check("refusal: the launcher records the reason in the session folder (before: only stderr)",
      bad_proc.returncode == 1 and "control character" in str(note.get("reason", "")), (bad_proc.returncode, note))
check("refusal: the reason file is private (mode 0600)",
      note_file.exists() and stat.S_IMODE(note_file.stat().st_mode) == 0o600,
      oct(stat.S_IMODE(note_file.stat().st_mode)) if note_file.exists() else "missing")
good_proc, good_folder = refusal_run(CLEAN)
check("refusal: a clean answer writes no reason file",
      good_proc.returncode == 0 and not (good_folder / "ytdl-refusal.json").exists())

from ytmusic_cli.playback import MpvSession  # noqa: E402  (imported here so the check above stands alone)
player_dir = Path(tempfile.mkdtemp(prefix="refusal-player-", dir=ROOT))
(player_dir / "ytdl-refusal.json").write_text(json.dumps({"time": time.time(), "reason": "a test reason"}))
shown = MpvSession(None, player_dir / "mpv.sock", None).stderr_tail()
check("player: stderr_tail shows the refusal reason first (before: only mpv's own log)",
      shown.startswith("yt-dlp answer refused by the safety check: a test reason"), shown[:120])
old_dir = Path(tempfile.mkdtemp(prefix="refusal-old-", dir=ROOT))
(old_dir / "ytdl-refusal.json").write_text(json.dumps({"time": time.time() - 600, "reason": "an old reason"}))
check("player: a refusal from ten minutes ago is not shown (a kept-alive mpv plays many tracks)",
      MpvSession(None, old_dir / "mpv.sock", None).refusal_note() == "")
quiet_dir = Path(tempfile.mkdtemp(prefix="refusal-none-", dir=ROOT))
check("player: a session with no reason file shows no refusal text",
      MpvSession(None, quiet_dir / "mpv.sock", None).refusal_note() == "")

# Round 6 follow-up: a refused answer is not described as a timing problem.
from ytmusic_cli.playback import _playback_failed_hint  # noqa: E402


def hint_text(tail: str) -> str:
    """What the playback failure hint prints for the given mpv tail."""
    buf = io.StringIO()
    with redirect_stderr(buf):
        _playback_failed_hint("ytmusic", tail, "idle", "")
    return buf.getvalue()


refused_hint = hint_text(MpvSession(None, player_dir / "mpv.sock", None).stderr_tail())
check("hint: a refused answer is named and not described as a timing problem (before: 'Link used too soon')",
      "yt-dlp refused this track" in refused_hint and "Link used too soon" not in refused_hint
      and "probably failed to resolve" not in refused_hint, refused_hint[:200])
plain_hint = hint_text("mpv said nothing useful")
check("hint: other failures keep the timing and client advice",
      "Link used too soon" in plain_hint and "yt-dlp refused" not in plain_hint)

print("10. AcoustID: a library that cannot be loaded is said once, with the reason, never skipped quietly")
_saved_acoustid = sys.modules.get("acoustid", "absent")
sys.modules["acoustid"] = None          # an import of acoustid now raises ImportError
_said = []
_real_note = tagging.note
def _clear_acoustid_cache():
    constants._acoustid.cache_clear()
    tagging._harden_acoustid.cache_clear()
    tagging._say_acoustid_missing.cache_clear()
    constants._ACOUSTID_IMPORT_ERROR.clear()
_clear_acoustid_cache()
tagging.note = lambda text, **kwargs: _said.append(text)
try:
    _first = tagging._sidecar_fingerprint_lookup(Path("/nonexistent/first.flac"), GOOD_KEY)
    _second = tagging._sidecar_fingerprint_lookup(Path("/nonexistent/second.flac"), GOOD_KEY)
finally:
    tagging.note = _real_note
    if _saved_acoustid == "absent":
        sys.modules.pop("acoustid", None)
    else:
        sys.modules["acoustid"] = _saved_acoustid
    _clear_acoustid_cache()
check("a library that cannot be loaded: one note with the reason and the fix, check skipped (before: silent)",
      _first is None and _second is None and len(_said) == 1
      and "could not be loaded" in _said[0] and "QUICK START.md" in _said[0], _said)

# ============================================================== 11. broad handlers (broad-handler audit)
print("11. a crash inside the downloader's bookkeeping or at start-up is reported, never lost")
import argparse                                                       # noqa: E402
import threading                                                      # noqa: E402
from ytmusic_cli import background, cli                               # noqa: E402
from ytmusic_cli.download_types import Question, TrackTask  # noqa: E402

_reports: list = []
background.DownloaderSession._sync_attention = lambda self: None
background.DownloaderSession._release_unlocked = lambda self: None
background.prune_old_logs = lambda: None
background.DownloaderSession._report = lambda self, job_id, **kw: _reports.append((job_id, kw))
_hroot = ROOT / "handlers-library"
_hroot.mkdir()
_htask = TrackTask(video_id="AAAAAAAAAAA", url="https://music.youtube.com/watch?v=AAAAAAAAAAA",
                   title="T", library_root=str(_hroot), number=1, total=1)


def _fresh_session():
    """A downloader session with one batch of one track, as _handle() would make it."""
    session = background.DownloaderSession()
    batch = background._Batch(id=1, kind="song", mode="park", tasks=[_htask])
    session.batches[1] = batch
    return session, batch


# a) the bookkeeping crashes BEFORE the track is counted (here: parking its question)
session, batch = _fresh_session()
session._run_track = lambda task, mode, *a, **k: (False, "", Question("exists", {"path": "x"}))
session._park = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
try:
    session._run_entry(1, (batch, _htask))
    _raised = None
except Exception as exc:                                              # noqa: BLE001 - the test reports it
    _raised = exc
check("a crash before the track is counted: the track is counted as failed, not lost (before: batch never finished)",
      _raised is None and batch.done == 1 and batch.state == "done" and len(batch.failed) == 1,
      f"raised={_raised!r} done={batch.done} state={batch.state} failed={batch.failed}")
check("the failure names the error's type, and the report is written once",
      batch.failed and "internal error (RuntimeError)" in batch.failed[0][1]
      and sum(1 for _j, kw in _reports if kw.get("label") == "song") == 1, repr(batch.failed))

# b) a crash AFTER the track is counted must not count it twice
session, batch = _fresh_session()
session._run_track = lambda task, mode, *a, **k: (True, "ok", None)
session._report_batch = lambda b: (_ for _ in ()).throw(OSError("disk full"))
try:
    session._run_entry(1, (batch, _htask))
    _raised = None
except OSError as exc:
    _raised = exc
check("a crash after counting is passed on (the thread traces it) and never counts the track twice",
      isinstance(_raised, OSError) and batch.done == 1 and batch.ok == 1 and not batch.failed,
      f"raised={_raised!r} done={batch.done} ok={batch.ok}")

# c) a normal track is counted exactly as before
session, batch = _fresh_session()
session._run_track = lambda task, mode, *a, **k: (True, "ok", None)
session._run_entry(1, (batch, _htask))
check("a normal track still counts once as ok and finishes the batch",
      batch.done == 1 and batch.ok == 1 and batch.state == "done" and not batch.failed)

# d) the question thread: a crash is reported on the job, and the thread goes on
session = background.DownloaderSession()
session._park(1, _htask, Question("exists", {"path": "x"}))
_item = session.questions[0]
_handed = [_item]
session._next_answered_question = lambda: _handed.pop() if _handed else None
session._resolve_question = lambda item: (_ for _ in ()).throw(ValueError("boom"))
_reports.clear()
_t = threading.Thread(target=session._question_thread)
_t.start()
_t.join(10)
check("a question that crashes is taken off the queue, and its job is told (before: 'waiting' forever)",
      not _t.is_alive() and _item not in session.questions
      and any(j == 1 and kw.get("parked") == -1 and kw.get("failed")
              and "internal error (ValueError)" in kw["failed"][0][1] for j, kw in _reports), repr(_reports))
session._report = lambda *a, **k: (_ for _ in ()).throw(OSError("disk full"))
try:
    session._report_question_crash(_item, ValueError("boom"))
    _raised = None
except Exception as exc:                                              # noqa: BLE001 - the test reports it
    _raised = exc
check("if even that report cannot be saved, the thread still does not crash", _raised is None, repr(_raised))

# e) start-up: a queue that cannot be checked is said once, and the command still runs
for _name in ("_validate_mpv_ytdl_options", "_ytdlp_isolated", "_reap_orphan_mpv"):
    setattr(cli, _name, lambda *a, **k: None)
cli._needs_ytdlp_check = lambda args: False
cli.PersistentQueue = lambda root: type("Q", (), {"reconcile_on_startup":
                                                  lambda self: (_ for _ in ()).throw(PermissionError("nope"))})()
_err = io.StringIO()
with redirect_stderr(_err):
    cli._prepare_run(argparse.Namespace(command="queue", outdir=str(_hroot)), False)
check("a queue that cannot be checked at start gives one warning line with the error type, and does not stop "
      "the command (before: silent unless YTMUSIC_DEBUG)",
      _err.getvalue().count("Warning: could not check the saved queue") == 1
      and "PermissionError" in _err.getvalue() and str(_hroot) not in _err.getvalue(), _err.getvalue())

# e2) a refused --outdir is named as the cause; it is not blamed on the saved queue
_err = io.StringIO()
with redirect_stderr(_err):
    cli._prepare_run(argparse.Namespace(command="queue", outdir="/"), False)
check("a refused --outdir gets one warning that names the folder problem, not the queue "
      "(before: 'could not check the saved queue (YTMusicWrapperError)')",
      _err.getvalue().count("Warning: the saved queue was not checked at start:") == 1
      and "Library root" in _err.getvalue() and "YTMusicWrapperError" not in _err.getvalue()
      and "could not check the saved queue" not in _err.getvalue(), _err.getvalue())

# f) one track's crash is reported with its type
download._download_track = lambda *a, **k: (_ for _ in ()).throw(KeyError("boom"))
_res = download._download_track_safely(_htask, None, ROOT, mode="park")
check("a track that crashes is reported as failed, with the error's type",
      _res[1] is False and "unexpected error (KeyError)" in _res[2], repr(_res))

# ---------------------------------------------------------------------------
print()
print("12. a handler catches the failures it expects; a bug of another kind is no longer swallowed")
from ytmusic_cli.constants import YTMusicWrapperError                  # noqa: E402
from ytmusic_cli.playback import MpvSession                            # noqa: E402

_ms = object.__new__(MpvSession)


def _quit_with(error):
    """Run MpvSession.quit() when mpv's reply fails with `error`; return what escaped, or None."""
    def boom(_command):
        raise error
    _ms._send = boom                                                    # type: ignore[method-assign]
    try:
        _ms.quit()
    except Exception as exc:                                            # noqa: BLE001 - the test reports it
        return exc
    return None


_expected = _quit_with(YTMusicWrapperError("mpv closed the IPC connection."))
check("quit() on an mpv that is already gone is quietly accepted", _expected is None, repr(_expected))
_bug = _quit_with(RuntimeError("a bug in the sending code"))
check("quit() no longer hides a bug of another kind (before: swallowed, only traced)",
      isinstance(_bug, RuntimeError), repr(_bug))


class _Stream:
    """A stream whose reconfigure() fails with a chosen error."""
    def __init__(self, error):
        self.error = error

    def reconfigure(self, **_kw):
        raise self.error

    def write(self, _text):
        return 0

    def flush(self):
        return None


def _announce_with(error):
    """Run cli._announce_command() with both streams failing to switch to UTF-8."""
    saved = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _Stream(error), _Stream(error)
    try:
        cli._announce_command(argparse.Namespace(command="help"))
    except Exception as exc:                                            # noqa: BLE001 - the test reports it
        return exc
    finally:
        sys.stdout, sys.stderr = saved
    return None


_ok = _announce_with(OSError("not a terminal"))
check("a stream that cannot switch to UTF-8 (OSError) keeps its own encoding, and the command goes on",
      _ok is None, repr(_ok))
_ok2 = _announce_with(ValueError("cannot reconfigure"))
check("... also for a ValueError", _ok2 is None, repr(_ok2))
_bug2 = _announce_with(TypeError("a bug in the stream code"))
check("a bug of another kind while switching to UTF-8 is no longer swallowed",
      isinstance(_bug2, TypeError), repr(_bug2))

# ============================================================== 13. refused answers in the queue (14.4.9)
from ytmusic_cli import commands_queue as cq, refusal_log as rl  # noqa: E402
from ytmusic_cli.models import QueueEntry  # noqa: E402

# The launcher keeps a list, not only the latest refusal, and records which link it was.
VID_A, VID_B = "AAAAAAAAAAA", "BBBBBBBBBBB"
two_script, _ = fake_launcher("refusal-two-" + secrets.token_hex(4), json.dumps({"id": "x", "url": "https://a" + chr(10) + "b"}))
for vid in (VID_A, VID_B):
    subprocess.run([sys.executable, str(two_script), *OPTS, "--", "https://music.youtube.com/watch?v=" + vid],
                   capture_output=True, timeout=60)
two_file = two_script.parent / "ytdl-refusals.jsonl"
two_lines = two_file.read_text(encoding="utf-8").splitlines() if two_file.exists() else []
check("refusals: the launcher keeps one line per refusal, with the link (before: only the latest, no link)",
      len(two_lines) == 2 and VID_A in two_lines[0] and VID_B in two_lines[1], two_lines)
check("refusals: that list is private (mode 0600)",
      two_file.exists() and stat.S_IMODE(two_file.stat().st_mode) == 0o600)
got = rl.read_session_refusals(two_script.parent)
check("refusals: read_session_refusals gives both, oldest first, with video IDs",
      [g["video_id"] for g in got] == [VID_A, VID_B], got)

# Bad content from another process never gets through, and never raises.
junk = Path(tempfile.mkdtemp(prefix="refusal-junk-", dir=ROOT))
(junk / rl.SESSION_FILE).write_text("\n".join([
    "not json", json.dumps([1]), json.dumps({"time": True, "reason": "x"}), json.dumps({"time": 1.0, "reason": ""}),
    json.dumps({"time": float("nan"), "reason": "x"}), json.dumps({"time": 5, "reason": "ok", "url": 7}),
    json.dumps({"time": 6, "reason": "r" * 5000, "url": "https://music.youtube.com/watch?v=" + VID_A})]) + "\n")
parsed = rl.read_session_refusals(junk)
check("refusals: lines that are not objects, have a bad time, no reason or a non-text link are skipped",
      [p["time"] for p in parsed] == [5.0, 6.0], parsed)
check("refusals: a very long reason is cut", len(parsed[1]["reason"]) <= 300 and parsed[1]["video_id"] == VID_A)
big = Path(tempfile.mkdtemp(prefix="refusal-big-", dir=ROOT))
(big / rl.SESSION_FILE).write_bytes(b"x" * (200 * 1024))
check("refusals: a file over 128 KiB is ignored", rl.read_session_refusals(big) == [])
check("refusals: a missing folder gives an empty list", rl.read_session_refusals(ROOT / "nope") == [])
odd = Path(tempfile.mkdtemp(prefix="refusal-odd-", dir=ROOT))
(odd / rl.SESSION_FILE).write_text("\n".join([
    '{"time": Infinity, "reason": "x"}', '{"time": -Infinity, "reason": "x"}', '{"time": NaN, "reason": "x"}',
    '{"time": 1' + "0" * 400 + ', "reason": "x"}', '{"time": -5, "reason": "x"}', '{"time": 1e12, "reason": "x"}',
    json.dumps({"time": 1.7e9, "reason": "fine"})]) + "\n")
odd_got = rl.read_session_refusals(odd)
check("refusals: infinite, NaN, negative, absurdly large and out-of-range times are rejected (no crash later)",
      [o["reason"] for o in odd_got] == ["fine"], odd_got)
check("age: a time far in the past or future never raises", rl.age_text(1.7e9) .endswith("ago") and rl.age_text(1e11, 0.0) == "just now")
secret = Path(tempfile.mkdtemp(prefix="refusal-secret-", dir=ROOT)) / "secret.jsonl"
secret.write_text(json.dumps({"time": 1.7e9, "reason": "from a file that is not ours"}) + "\n")
linked = Path(tempfile.mkdtemp(prefix="refusal-link-", dir=ROOT))
(linked / rl.SESSION_FILE).symlink_to(secret)
check("refusals: a symlink in place of the session file is not followed", rl.read_session_refusals(linked) == [])
linked_lib = Path(tempfile.mkdtemp(prefix="refusal-linklib-", dir=ROOT))
(linked_lib / rl.LOG_NAME).symlink_to(secret)
before = secret.read_text()
try:
    rl.record(linked_lib, [{"time": time.time(), "reason": "r", "url": "u", "video_id": ""}])
    wrote = True
except Exception as exc:                                              # noqa: BLE001 - the test records the type
    wrote = not isinstance(exc, constants.YTMusicWrapperError)
check("log: a symlink in place of the log is never written through (the target is left unchanged)",
      not wrote and secret.read_text() == before and rl.read_log(linked_lib) == [])
trap_script, _ = fake_launcher("refusal-trap-" + secrets.token_hex(4), json.dumps({"id": "x", "url": "https://a" + chr(10) + "b"}))
trap_target = trap_script.parent / "victim.txt"
trap_target.write_text("untouched")
(trap_script.parent / "ytdl-refusals.jsonl").symlink_to(trap_target)
subprocess.run([sys.executable, str(trap_script), *OPTS, "--", "https://music.youtube.com/watch?v=" + VID_A],
               capture_output=True, timeout=60)
check("launcher: a symlink planted where it appends is not written through", trap_target.read_text() == "untouched")

# The saved log: no repeats, private, capped.
lib = Path(tempfile.mkdtemp(prefix="refusal-lib-", dir=ROOT))
check("log: new refusals are added", rl.record(lib, got) == 2)
check("log: the same refusals again add nothing (the window asks every 3 seconds)", rl.record(lib, got) == 0)
check("log: it is private (mode 0600)", stat.S_IMODE((lib / rl.LOG_NAME).stat().st_mode) == 0o600)
many = [{"time": time.time() + 10 + i, "reason": "r", "url": f"https://x/{i}", "video_id": ""} for i in range(250)]
rl.record(lib, many)
kept = rl.read_log(lib)
check("log: only the newest 200 are kept", len(kept) == 200 and kept[-1]["url"] == "https://x/249", len(kept))

# Wording.
plain = rl.plain_refusal("contains a line break or control character in a field mpv reads (the CVE-2026-123095 injection pattern)")
check("wording: a person gets a sentence and a next step, not the CVE pattern",
      plain.startswith("skipped:") and "yt-dlp" in plain and "CVE" not in plain and "control" not in plain, plain)
check("wording: an unreadable answer is described differently",
      "could not be read" in rl.plain_refusal("is not valid JSON, or nests too deeply"))
check("age: just now / minutes / hours / days",
      [rl.age_text(100.0, 130.0), rl.age_text(100.0, 400.0), rl.age_text(0.0, 7300.0), rl.age_text(0.0, 200000.0)]
      == ["just now", "5 min ago", "2 h ago", "2 d ago"])


class _FakeSession:
    """What _refused_tracks asks of a running mpv session: refusals() and close()."""
    def __init__(self, items):
        self.items = items

    def refusals(self):
        return self.items

    def close(self):
        pass


queue_entries = [QueueEntry(video_id=v, title=v, artist="Band", target="x") for v in (VID_A, VID_B, "CCCCCCCCCCC")]
real_reconnect = cq.MpvSession.reconnect
try:
    cq.MpvSession.reconnect = classmethod(lambda cls: _FakeSession(got))
    lib2 = Path(tempfile.mkdtemp(prefix="refusal-q-", dir=ROOT))
    marked = cq._refused_tracks(lib2, queue_entries, None)
    check("queue: refused entries are marked, others are not", set(marked) == {VID_A, VID_B}, marked)
    check("queue: the refusals reached the saved log", len(rl.read_log(lib2)) == 2)
    check("queue: the track playing now is not marked (it plays now)",
          set(cq._refused_tracks(lib2, queue_entries, 0)) == {VID_B})
    buf = io.StringIO()
    with redirect_stdout(buf):
        cq._print_queue_list(queue_entries, None, marked)
    lines_out = buf.getvalue().splitlines()
    check("queue list: a refused track says why on its line; a normal one is unchanged",
          "(skipped:" in lines_out[0] and "(skipped:" in lines_out[1] and "(" not in lines_out[2], lines_out)
    buf = io.StringIO()
    with redirect_stdout(buf):
        cq._print_queue_list(queue_entries, None)
    check("queue list: the old output is unchanged when nothing was refused", "skipped" not in buf.getvalue())
    cq.MpvSession.reconnect = classmethod(lambda cls: None)
    check("queue: no running mpv means nothing is marked", cq._refused_tracks(lib2, queue_entries, None) == {})
    # A log that cannot be written is said once, not silently and not every refresh.
    cq.MpvSession.reconnect = classmethod(lambda cls: _FakeSession(got))
    blocked = Path(tempfile.mkdtemp(prefix="refusal-ro-", dir=ROOT))
    (blocked / rl.LOG_NAME).mkdir()                      # a folder where the log file should be
    cq._refusal_warned = False
    err = io.StringIO()
    with redirect_stderr(err):
        cq._refused_tracks(blocked, queue_entries, None)
        cq._refused_tracks(blocked, queue_entries, None)
    check("queue: a log that cannot be saved is warned about once", err.getvalue().count("refusal log could not be saved") == 1,
          err.getvalue())
finally:
    cq.MpvSession.reconnect = real_reconnect

# queue list --refusals
buf = io.StringIO()
with redirect_stdout(buf):
    cq._print_refusal_log(lib, False)
check("queue list --refusals: prints the saved log with the guard's own reason",
      "refusal(s) on record" in buf.getvalue() and "https://x/249" in buf.getvalue())
buf = io.StringIO()
with redirect_stdout(buf):
    cq._print_refusal_log(Path(tempfile.mkdtemp(prefix="refusal-empty-", dir=ROOT)), False)
check("queue list --refusals: an empty log is a plain statement", "No refused stream links" in buf.getvalue())
buf = io.StringIO()
with redirect_stdout(buf):
    cq._print_refusal_log(lib, True)
check("queue list --refusals --json: valid JSON with a refusals list", len(json.loads(buf.getvalue())["refusals"]) == 200)

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
sys.exit(1 if fails else 0)
