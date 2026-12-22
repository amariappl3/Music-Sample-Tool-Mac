"""tests/test_overrides_buttons.py: the Revert and Apply buttons for overrides.toml (ytmusic_cli/overrides.py), no network.

Covers:
  1. apply_overrides() writes a private (0600) overrides.toml that load_overrides() reads back;
  2. a value below its floor is refused, and the file already there is left as it was;
  3. a Python override is refused without a local lock, and saved with one; the local lock is never changed;
  4. revert_overrides() removes overrides.toml, says so when there is none, and keeps the local lock;
  5. a blank pair of values is refused with a clear reason.

SAFE ON YOUR OWN MACHINE: throw-away HOME and project folders; nothing is installed or downloaded.
Run: python3 tests/test_overrides_buttons.py   (prints PASS/FAIL; exit = number of failures)
"""
import importlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="t-ovrbtn-"))
for sub in ("cfg", "proj"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"))
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

overrides = importlib.import_module("ytmusic_cli.overrides")
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


target = _TMP / "cfg" / "ytmusic-cli" / "overrides.toml"
proj = _TMP / "proj"

# 1. Apply a valid mpv minimum: private file, read back by the loader.
reason = overrides.apply_overrides("0.40.0", "", path=target, project=proj)
check("apply: valid mpv value saved", reason == "", reason)
check("apply: file is 0600", target.is_file() and stat.S_IMODE(target.stat().st_mode) == 0o600)
check("apply: loader reads the value back", overrides.load_overrides(target).mpv_min == (0, 40, 0))

# 2. A value below the floor is refused and the old file stays.
before = target.read_bytes()
reason = overrides.apply_overrides("0.30.0", "", path=target, project=proj)
check("apply: below-floor mpv refused", reason != "" and "below" in reason, reason)
check("apply: old file kept after a refusal", target.read_bytes() == before)

# 3. Python needs a local lock; with one, it is saved and the lock is untouched.
reason = overrides.apply_overrides("", "3.15", path=target, project=proj)
check("apply: python refused without a local lock", reason != "" and "local lock" in reason, reason)
lock = proj / overrides.LOCAL_LOCK
lock.write_text("# local lock test\n", encoding="utf-8")
lock.chmod(0o600)
lock_before = lock.read_bytes()
reason = overrides.apply_overrides("", "3.15", path=target, project=proj)
check("apply: python saved with a local lock", reason == "", reason)
check("apply: python read back", overrides.load_overrides(target).python == (3, 15))
check("apply: local lock unchanged", lock.read_bytes() == lock_before)

# 4. Blank values are refused with a reason.
reason = overrides.apply_overrides(" ", " ", path=target, project=proj)
check("apply: blank values refused", reason != "" and "Nothing to save" in reason, reason)

# 5. Revert removes the file, keeps the local lock, and says what happened.
msg = overrides.revert_overrides(path=target)
check("revert: file removed", not target.exists(), msg)
check("revert: local lock kept", lock.is_file() and lock.read_bytes() == lock_before)
msg = overrides.revert_overrides(path=target)
check("revert: nothing to remove is said", "No overrides.toml" in msg, msg)

shutil.rmtree(_TMP, ignore_errors=True)
print(f"{len(fails)} failure(s)")
sys.exit(len(fails))
