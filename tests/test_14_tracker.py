"""tests/test_14_tracker.py: the call budget (Subprocesses/yt_tracker.py), alone and with several programs at once. No network.

Each check names what it guards against; "(before: ...)" is what the tracker did before 15.0.2's fix, so a
FAIL there means that problem is back. Covers:
  1. a reserved call is in the file at once (before: it reached the file only after the call, on commit),
     a commit keeps it, an abort gives it back;
  2. several programs at the same moment cannot pass the safety limit together (before: each one saw only
     its own in-flight calls, so twelve programs at 80 of the 90 allowed searches all passed);
  3. the same with several threads in one program;
  4. the limits: the safety buffer, the hard limit, `bypass_buffer`, and calls that aged out of the window;
  5. a state file that cannot be written is said on stderr (once) and the calls are still counted in memory
     (before: the failure reached only a log file, and the next re-read of the old file erased the counts);
  6. a state file that cannot be read as JSON is moved aside and said (before: only a log line).

SAFE ON YOUR OWN MACHINE: every state file is a throw-away one named by YT_TRACKER_STATE; your own budget
(~/.local/state/yt_tracker) is never read or written.

Run: python tests/test_14_tracker.py   (as your normal account; prints PASS/FAIL lines; exit 1 on a failure)
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if os.name != "posix":
    print("SKIP: the tracker's file lock and permission checks are POSIX")
    sys.exit(0)
if os.getuid() == 0:
    print("SKIP: run this as your normal account, not root (root ignores file permissions)")
    sys.exit(0)

PROJECT = Path(__file__).resolve().parent.parent
TRACKER = PROJECT / "Subprocesses" / "yt_tracker.py"
ROOT = Path(tempfile.mkdtemp(prefix="t14-tracker-"))
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


# The code every child runs first: load the tracker file by path, with its state file from the environment.
LOAD = f"""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("yt_tracker", {str(TRACKER)!r})
t = importlib.util.module_from_spec(spec)
sys.modules["yt_tracker"] = t
spec.loader.exec_module(t)
"""


def state_file(name: str) -> Path:
    """A fresh state path in its own folder (the folder is where the lock file goes too)."""
    folder = ROOT / name
    folder.mkdir(mode=0o700)
    return folder / "quota.json"


def child_env(path: Path) -> dict:
    """A clean environment for a child that uses `path` as its state file."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("YT_TRACKER", "YTMUSIC_"))}
    env["YT_TRACKER_STATE"] = str(path)
    return env


def run(code: str, path: Path, timeout: float = 60.0) -> subprocess.CompletedProcess:
    """Run `code` in a fresh Python with the tracker loaded as `t`."""
    return subprocess.run([sys.executable, "-I", "-c", LOAD + code], capture_output=True, text=True,
                          env=child_env(path), timeout=timeout, stdin=subprocess.DEVNULL)


def write_state(path: Path, buckets: dict) -> None:
    """Write a state file by hand (each bucket a list of timestamps)."""
    path.write_text(json.dumps(buckets), encoding="utf-8")


def read_state(path: Path) -> dict:
    """The state file as saved ({} if it was never written, so a missing file is a FAIL line, not a crash)."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


now = time.time()

# ============================================================== 1. reserve, commit, abort
print("1. a reserved call is in the file at once; commit keeps it, abort gives it back")
path = state_file("one")
done = run("""
import json
t.record_endpoint_call("search.list")
def in_file():
    try:
        return len(json.load(open(t.get_state_path()))["search_timestamps"])
    except FileNotFoundError:
        return 0
in_file_after_record = in_file()
t.commit_endpoint_call("search.list")
in_file_after_commit = in_file()
t.record_endpoint_call("search.list")
t.abort_endpoint_call("search.list")
in_file_after_abort = in_file()
t.record_endpoint_call("playlistItems.insert")        # costs 50 units
units = t.get_current_usage()
print(in_file_after_record, in_file_after_commit, in_file_after_abort, units["standard_units"], units["in_flight"]["standard_units"])
t.abort_endpoint_call("playlistItems.insert")
print(t.get_current_usage()["standard_units"], t.get_current_usage()["in_flight"]["standard_units"])
""", path)
lines = done.stdout.split("\n")
check("1a the call is in the file right after record (before: only after commit)", lines[0].split()[:1] == ["1"], done.stdout + done.stderr)
check("1b commit keeps it, and abort takes back only the second call", lines[0].split()[1:3] == ["1", "1"], lines[0])
check("1c a 50-unit call counts 50 while in flight, and gives all 50 back on abort",
      lines[0].split()[3:] == ["50", "50"] and lines[1].split() == ["0", "0"], done.stdout)
check("1d nothing is printed on stderr in normal use", done.stderr == "", done.stderr)
check("1e the state file is private to the account (mode 600) and so is its folder",
      path.exists() and (path.stat().st_mode & 0o077) == 0 and (path.parent.stat().st_mode & 0o077) == 0,
      f"{oct(path.parent.stat().st_mode)}")

# ============================================================== 2. several programs at once
print("2. twelve programs at the same moment cannot pass the safety limit together (90 of 100)")
path = state_file("race")
write_state(path, {"search_timestamps": [now - 60 - i for i in range(80)], "upload_timestamps": [],
                   "standard_timestamps": []})
start_at = time.time() + 4.0
worker = LOAD + f"""
import time
while time.time() < {start_at!r}:
    time.sleep(0.001)
try:
    t.record_endpoint_call("search.list")
    print("OK")
except t.SafetyBufferBreachedException:
    print("REFUSED")
"""
procs = [subprocess.Popen([sys.executable, "-I", "-c", worker], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, env=child_env(path), stdin=subprocess.DEVNULL) for _ in range(12)]
outputs = [proc.communicate(timeout=60) for proc in procs]
oks = sum(out.strip() == "OK" for out, _ in outputs)
refused = sum(out.strip() == "REFUSED" for out, _ in outputs)
errors = [err for _, err in outputs if err.strip()]
check("2a exactly 10 of 12 passed (80 + 10 = the 90 of 100 limit) and 2 were refused (before: all 12 passed)",
      (oks, refused) == (10, 2), f"{oks} passed, {refused} refused")
check("2b the file holds exactly 90 searches, none lost and none counted twice",
      len(read_state(path).get("search_timestamps", [])) == 90, str(len(read_state(path).get("search_timestamps", []))))
check("2c no program printed an error", not errors, " | ".join(errors)[:300])

# ============================================================== 3. several threads in one program
print("3. the same with twelve threads in one program")
path = state_file("threads")
write_state(path, {"search_timestamps": [now - 60 - i for i in range(80)], "upload_timestamps": [],
                   "standard_timestamps": []})
done = run("""
import threading
results = []
barrier = threading.Barrier(12)
def work():
    barrier.wait()
    try:
        t.record_endpoint_call("search.list")
        results.append("OK")
    except t.SafetyBufferBreachedException:
        results.append("REFUSED")
threads = [threading.Thread(target=work) for _ in range(12)]
for th in threads: th.start()
for th in threads: th.join()
print(results.count("OK"), results.count("REFUSED"))
""", path)
check("3a exactly 10 of 12 threads passed", done.stdout.split() == ["10", "2"], done.stdout + done.stderr)

# ============================================================== 4. the limits
print("4. the limits")
path = state_file("limits")
write_state(path, {"search_timestamps": [], "upload_timestamps": [],
                   "standard_timestamps": [now - 60] * 8_980})
done = run("""
def attempt(**kw):
    try:
        t.record_endpoint_call("playlistItems.insert", **kw)
        return "OK"
    except t.SafetyBufferBreachedException:
        return "BUFFER"
    except t.QuotaExceededException:
        return "HARD"
print(attempt())                       # 8980 + 50 = 9030 > 9000
print(attempt(bypass_buffer=True))     # allowed up to the hard limit: 9030
""", path)
check("4a over the 90% buffer is refused, and bypass_buffer lets it through", done.stdout.split() == ["BUFFER", "OK"],
      done.stdout + done.stderr)
write_state(path, {"search_timestamps": [], "upload_timestamps": [], "standard_timestamps": [now - 60] * 9_960})
done = run("""
try:
    t.record_endpoint_call("playlistItems.insert", bypass_buffer=True)    # 9960 + 50 > 10000
    print("OK")
except t.QuotaExceededException as exc:
    print("HARD", exc)
print(t.get_current_usage()["standard_units"])
""", path)
check("4b the hard limit is never bypassed, and a refused call is not counted",
      done.stdout.startswith("HARD") and done.stdout.split()[-1] == "9960", done.stdout + done.stderr)
write_state(path, {"search_timestamps": [now - 3601 - i for i in range(100)], "upload_timestamps": [],
                   "standard_timestamps": []})
done = run("""
t.record_endpoint_call("search.list")
print(t.get_current_usage()["search_calls"])
""", path)
check("4c calls older than an hour no longer count (100 old ones, then 1 new: 1)", done.stdout.split() == ["1"],
      done.stdout + done.stderr)
write_state(path, {"search_timestamps": [now + 99_999], "upload_timestamps": [True, "x", -5, float("nan")],
                   "standard_timestamps": "junk"})
done = run("""
print(t.get_current_usage())
""", path)
check("4d a hand-edited file (a time far in the future, junk entries) cannot block the budget for long",
      "'search_calls': 1" in done.stdout and "'upload_calls': 0" in done.stdout and "'standard_units': 0" in done.stdout,
      done.stdout + done.stderr)

# ============================================================== 5. a file that cannot be written
print("5. a state file that cannot be written is said once, and the calls are still counted")
path = state_file("readonly")
path.parent.chmod(0o500)               # readable and enterable, not writable: no temp file can be made
try:
    done = run("""
for _ in range(3):
    t.record_endpoint_call("search.list")
print(t.get_current_usage()["search_calls"])
t.abort_endpoint_call("search.list")
print(t.get_current_usage()["search_calls"])
""", path)
finally:
    path.parent.chmod(0o700)
said = done.stderr.count("Calls are counted in memory only")
check("5a the failure is said on stderr (before: only in a log), and only once for the three calls",
      said == 1, done.stderr)
check("5b all three calls are counted in memory, not forgotten by a re-read (before: the count stayed at 1)",
      done.stdout.split() == ["3", "2"], done.stdout + done.stderr)
check("5c abort does not raise when the file cannot be written", done.returncode == 0, done.stderr)

# ============================================================== 6. a file that cannot be read
print("6. a damaged state file is moved aside and said")
path = state_file("damaged")
path.write_text("{not json", encoding="utf-8")
done = run("""
t.record_endpoint_call("search.list")
print(t.get_current_usage()["search_calls"])
""", path)
moved = sorted(p.name for p in path.parent.glob("quota.json.corrupt-*"))
check("6a the damaged file is kept under another name, the count starts again, and it is said on stderr",
      done.stdout.split() == ["1"] and len(moved) == 1 and "Corrupt tracker state moved to" in done.stderr,
      f"{done.stdout!r} {moved} {done.stderr!r}")
check("6b the new file is valid JSON with the one call", len(read_state(path).get("search_timestamps", [])) == 1)

print()
if fails:
    print(f"{len(fails)} FAILED:", "; ".join(fails))
    sys.exit(1)
print("all passed")
