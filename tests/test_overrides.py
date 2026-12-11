"""tests/test_overrides.py: the user's own setup (overrides.toml and a local lock) and how it is shown (milestone M5), no network.

Covers:
  1. overrides.toml reader (ytmusic_cli/overrides.py): none, good, private-file rules (0644, link, folder, too big),
     bad TOML, unknown and protected keys named and ignored while good keys still apply, floors (mpv 0.34.0,
     Python 3.14) accepted exactly at the floor and refused below, malformed versions, "3.14.1" refused;
  2. install.py's own reader gives the same answers for the same files (it cannot import the package);
  3. the local lock: local_lock_state() (in use, hash recorded and matching / changed / missing),
     install.py refuses a link, a foreign or group/world-writable local lock, and picks it over requirements.lock
     otherwise; a Python override without a local lock is refused; mpv/Python overrides reach the checks;
  4. tools/lock_dependencies.py: lock order (YTMUSIC_LOCK_FILE, local lock, requirements.lock), a local lock records
     the sha256 of requirements.in and the main lock does not, --local without requirements.local.in is a clear error;
  5. reporting: `transfer --status` text and --json, the window's status text (services.download_status) and the
     self-check list every customisation; mpv below 0.42.0 STILL warns at every start whatever the override says;
  6. the update path never cleans ignored files (no `git clean`), and .gitignore holds both local-lock names.

SAFE ON YOUR OWN MACHINE: throw-away HOME and project folders; nothing is installed or downloaded.
Run: python3 tests/test_overrides.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import hashlib
import importlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="t-ovr-"))
for sub in ("run", "cfg", "proj"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("YTMUSIC_LOCK_FILE", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

overrides = importlib.import_module("ytmusic_cli.overrides")
commands_download = importlib.import_module("ytmusic_cli.commands_download")
ytdlp_run = importlib.import_module("ytmusic_cli.ytdlp_run")
fails: list[str] = []


def load_module(name: str, path: Path):
    """Import a script that is not in a package (install.py, tools/lock_dependencies.py) under `name`."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)          # type: ignore[arg-type]
    sys.modules[name] = module
    spec.loader.exec_module(module)                          # type: ignore[union-attr]
    return module


install = load_module("install_under_test", PROJECT / "install.py")
locker = load_module("locker_under_test", PROJECT / "tools" / "lock_dependencies.py")


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def toml(text: str, mode: int = 0o600, name: str = "o.toml") -> Path:
    """Write an overrides file with `mode`."""
    path = _TMP / name
    if path.exists() or path.is_symlink():
        path.unlink()
    path.write_text(text)
    path.chmod(mode)
    return path


def answers(path: Path):
    """What both readers say about the file: (mpv, python, number of ignored-things sentences)."""
    mine = overrides.load_overrides(path)
    theirs = install.read_overrides(path)
    return (mine.mpv_min, mine.python, len(mine.problems)), (theirs[0], theirs[1], len(theirs[2]))


# ---------------------------------------------------------------- 1 and 2: the reader, and install.py's twin
cases = {
    "good": ('mpv_min_version = "0.38.0"\npython_version = "3.14"\n', 0o600, (0, 38, 0), (3, 14), 0),
    "short mpv": ('mpv_min_version = "0.38"\n', 0o600, (0, 38, 0), None, 0),
    "mpv at the floor": ('mpv_min_version = "0.34.0"\n', 0o600, (0, 34, 0), None, 0),
    "mpv below the floor": ('mpv_min_version = "0.33.9"\n', 0o600, None, None, 1),
    "mpv not a version": ('mpv_min_version = "new"\n', 0o600, None, None, 1),
    "mpv a number": ("mpv_min_version = 38\n", 0o600, None, None, 1),
    "python at the floor": ('python_version = "3.13"\n', 0o600, None, (3, 13), 0),
    "python newer": ('python_version = "3.15"\n', 0o600, None, (3, 15), 0),
    "python below": ('python_version = "3.12"\n', 0o600, None, None, 1),
    "python with a patch": ('python_version = "3.14.1"\n', 0o600, None, None, 1),
    "unknown key": ('colour = "red"\nmpv_min_version = "0.40.0"\n', 0o600, (0, 40, 0), None, 1),
    "protected key": ("require_hashes = false\nallow_root = true\n", 0o600, None, None, 2),
    "bad toml": ("mpv_min_version = \n", 0o600, None, None, 1),
    "readable by the group": ('mpv_min_version = "0.40.0"\n', 0o640, None, None, 1),
    "writable by others": ('mpv_min_version = "0.40.0"\n', 0o602, None, None, 1),
    "too big": ("# " + "x" * 5000 + '\nmpv_min_version = "0.40.0"\n', 0o600, None, None, 1),
}
for label, (text, mode, want_mpv, want_py, want_problems) in cases.items():
    mine, theirs = answers(toml(text, mode))
    check(f"1 {label}", mine == (want_mpv, want_py, want_problems), str(mine))
    check(f"2 install.py agrees: {label}", theirs == mine, f"{theirs} vs {mine}")
real_uid = os.getuid
os.getuid = lambda: real_uid() + 4242              # as if the file belonged to someone else
foreign = answers(toml('mpv_min_version = "0.40.0"\n'))
os.getuid = real_uid
check("1 a file owned by someone else is ignored (and install.py agrees)", foreign[0] == (None, None, 1) and foreign[1] == foreign[0], str(foreign))
real = toml('mpv_min_version = "0.40.0"\n')
link = _TMP / "link.toml"
link.symlink_to(real)
mine, theirs = answers(link)
check("1 a link is refused (and install.py agrees)", mine == (None, None, 1) and theirs == mine, str(mine))
folder = _TMP / "dir.toml"
folder.mkdir(exist_ok=True)
check("1 a folder is refused", answers(folder)[0] == (None, None, 1))
check("1 a missing file means no overrides and no complaint",
      overrides.load_overrides(_TMP / "none.toml") == overrides.Overrides() and install.read_overrides(_TMP / "none.toml") == (None, None, []))
check("1 the problems name what was refused", "colour" in " ".join(overrides.load_overrides(toml('colour = "red"\n')).problems)
      and "cannot be overridden" in " ".join(overrides.load_overrides(toml("allowed_hosts = []\n")).problems))
check("1 floors match between the two modules", install.MPV_FLOOR == overrides.MPV_FLOOR and install.PYTHON_FLOOR == overrides.PYTHON_FLOOR)

# ---------------------------------------------------------------- 3: the local lock
proj = _TMP / "proj"
(proj / "requirements.in").write_text("ytmusicapi\n")
main_hash = hashlib.sha256((proj / "requirements.in").read_bytes()).hexdigest()
check("3 no local lock: nothing said", overrides.local_lock_state(proj) is None)
lock = proj / "requirements.local.lock"
lock.write_text(f"# x\n{overrides.MAIN_HASH_PREFIX}{main_hash}\nfoo==1 \\\n    --hash=sha256:00\n")
state = overrides.local_lock_state(proj)
check("3 in use and up to date", state is not None and "in use" in state and "CHANGED" not in state, str(state))
(proj / "requirements.in").write_text("ytmusicapi\nyt-dlp\n")
check("3 requirements.in changed underneath it: said, with the fix", "CHANGED" in (overrides.local_lock_state(proj) or "")
      and "--local" in (overrides.local_lock_state(proj) or ""))
lock.write_text("# no hash recorded\n")
check("3 a lock that records no hash says to re-make it", "re-make" in (overrides.local_lock_state(proj) or ""))
check("3 the constants agree with the lock tool and install.py",
      locker.MAIN_HASH_PREFIX == overrides.MAIN_HASH_PREFIX and install.LOCAL_LOCK_NAME == overrides.LOCAL_LOCK == locker.LOCAL_LOCK.name)

safe = proj / "ok.lock"
safe.write_text("x")
safe.chmod(0o644)
check("3 install: your own 0644 lock is fine", install.local_lock_problem(safe) == "")
safe.chmod(0o664)
check("3 install: group-writable lock is refused", "other users" in install.local_lock_problem(safe))
safe.chmod(0o646)
check("3 install: world-writable lock is refused", "other users" in install.local_lock_problem(safe))
(proj / "lnk.lock").symlink_to(safe)
check("3 install: a link is refused", "not an ordinary file" in install.local_lock_problem(proj / "lnk.lock"))
check("3 install: a missing lock is a sentence, not a crash", install.local_lock_problem(proj / "nope.lock") != "")

# install.main with everything outside the lock decision replaced
said: list[str] = []
built: dict = {}
install.say = said.append
install.fail = lambda text: (said.append("FAIL: " + text), 1)[1]
install.refuse_root = lambda: False
install.current_system = lambda: "linux"
install.find_entry = lambda folder, suffix: Path("entry")
install.check_prerequisites = lambda system: []
install.print_prerequisites = lambda checks: True
install.cpu_problem = lambda system, machine: None
install.find_python = lambda: sys.executable
install.build_environment = lambda python, system, lock_, force: built.update(lock=lock_, python=python) or 0
install.verify_environment = lambda lock_, venv: 0
install.make_launcher_executable = lambda: None
install.parse_args = lambda argv: {"check": False, "force": False, "desktop": False, "remove_desktop": False, "selfcheck": False,
                                   "app": False, "remove_app": False}   # the Mac installer also has --app
install.HERE = proj
(proj / "requirements.lock").write_text("main\n")


def run_install(overrides_text, local):
    """Run install.main() in `proj` with an overrides file and a local lock (None: none, else (text, mode))."""
    said.clear()
    built.clear()
    install._wanted_python, install._wanted_mpv = install.LOCK_PYTHON, install.MIN_MPV
    cfg = _TMP / "cfg" / "ytmusic-cli"
    cfg.mkdir(exist_ok=True)
    target = cfg / "overrides.toml"
    if target.exists():
        target.unlink()
    if overrides_text is not None:
        target.write_text(overrides_text)
        target.chmod(0o600)
    lk = proj / "requirements.local.lock"
    if lk.is_symlink() or lk.exists():
        lk.unlink()
    if local == "link":
        lk.symlink_to(proj / "requirements.lock")
    elif local is not None:
        lk.write_text(local[0])
        lk.chmod(local[1])
    return install.main([])


code = run_install(None, None)
check("3 no local lock: requirements.lock is installed", code == 0 and built["lock"].name == "requirements.lock", str(said))
code = run_install(None, ("# mine\n", 0o600))
check("3 a safe local lock replaces it, loudly", code == 0 and built["lock"].name == "requirements.local.lock"
      and any("YOUR lock" in line for line in said), str(said))
code = run_install(None, ("# mine\n", 0o666))
check("3 a world-writable local lock stops the install before anything is built", code == 1 and not built
      and any("NOT used" in line for line in said), str(said))
code = run_install(None, "link")
check("3 a linked local lock stops the install", code == 1 and not built)
code = run_install('python_version = "3.15"\n', None)
check("3 a Python override without a local lock is refused", code == 1 and not built and any("local lock" in line for line in said), str(said))
code = run_install('python_version = "3.15"\n', ("# mine\n", 0o600))
check("3 with a local lock the Python override reaches the build", code == 0 and install._wanted_python == (3, 15))
code = run_install('mpv_min_version = "0.38.0"\n', None)
check("3 an mpv override reaches check_mpv and says mpv under 0.42.0 still warns",
      install._wanted_mpv == (0, 38, 0) and any("still warns" in line for line in said), str(said))
code = run_install('mpv_min_version = "0.20.0"\ncolour = 1\n', None)
check("3 refused overrides are said at install time", any("[ignored]" in line for line in said) and install._wanted_mpv == install.MIN_MPV, str(said))


class FakeRun:
    """What subprocess.run returns for mpv."""
    def __init__(self, out):
        self.stdout = out
        self.returncode = 0


real_run = install.subprocess.run
install.subprocess.run = lambda cmd, **k: FakeRun("mpv v0.37.0 Copyright\n" if "--version" in cmd else " --ytdl   Flag\n")
install._wanted_mpv = (0, 42, 0)
refused = install.check_mpv("/usr/bin/mpv")
install._wanted_mpv = (0, 36, 0)
accepted = install.check_mpv("/usr/bin/mpv")
install.subprocess.run = real_run
check("3 check_mpv uses the user's minimum (0.37 refused at 0.42, accepted at 0.36)", "older than 0.42.0" in refused and accepted == "", f"{refused!r} {accepted!r}")

# ---------------------------------------------------------------- 4: the lock tool
locker.LOCK = _TMP / "main.lock"
locker.LOCAL_LOCK = _TMP / "local.lock"
locker.REQUIREMENTS_IN = proj / "requirements.in"
locker.LOCK.write_text("m")
check("4 without a local lock the main lock is the target", locker.check_target() == locker.LOCK)
locker.LOCAL_LOCK.write_text("l")
check("4 a local lock comes before the main lock", locker.check_target() == locker.LOCAL_LOCK)
named = _TMP / "named.lock"
named.write_text("n")
os.environ["YTMUSIC_LOCK_FILE"] = str(named)
check("4 YTMUSIC_LOCK_FILE comes before both", locker.check_target() == named)
os.environ.pop("YTMUSIC_LOCK_FILE")
locker.LOCAL_LOCK.unlink()
locker.LOCAL_LOCK.symlink_to(locker.LOCK)
check("4 a LINKED local lock is not used", locker.check_target() == locker.LOCK)
locker.LOCAL_LOCK.unlink()
out_lock = _TMP / "out.local.lock"
locker.write_lock({"foo": "1.0"}, {"foo": ("foo-1.0.whl", "ab" * 32)}, out_lock, proj / "requirements.in")
text = out_lock.read_text()
check("4 a local lock records the sha256 of requirements.in and is hash-pinned",
      f"{locker.MAIN_HASH_PREFIX}{hashlib.sha256((proj / 'requirements.in').read_bytes()).hexdigest()}" in text
      and "--hash=sha256:" + "ab" * 32 in text and "foo==1.0" in text)
main_out = _TMP / "out.main.lock"
real_lock = locker.LOCK
locker.LOCK = main_out
locker.write_lock({"foo": "1.0"}, {"foo": ("foo-1.0.whl", "ab" * 32)}, main_out)
check("4 the main lock records no such line", locker.MAIN_HASH_PREFIX not in main_out.read_text())
locker.LOCK = real_lock
locker.LOCAL_IN = _TMP / "missing.local.in"
sys.argv = ["lock_dependencies", "--local"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = locker.main()
check("4 --local without requirements.local.in is a clear error (nothing written)", code == 1 and "is missing" in buf.getvalue()
      and not locker.LOCAL_LOCK.exists())

# A library's own metadata may spell its version otherwise than pip (yt-dlp: 2026.12.06, pip: 2026.12.6). The lock
# must hold pip's spelling, since install.py compares with `pip list`; --check must accept either (15.4.1).
_real = (locker.metadata.distribution, locker.metadata.version, locker.installed_closure, locker.read_requirements_in)
locker.metadata.distribution = lambda name: type("Dist", (), {"version": "2026.12.06", "requires": []})()
pins, problems = locker.installed_closure([locker.Requirement("yt-dlp")])
check("4 the lock holds the version as pip spells it (2026.12.06 -> 2026.12.6)", pins == {"yt-dlp": "2026.12.6"},
      str(pins))
spelled_lock = _TMP / "spelled.lock"
spelled_lock.write_text("yt-dlp==2026.12.6 \\\n    --hash=sha256:" + "ab" * 32 + "\n")
locker.read_requirements_in = lambda path: []
locker.installed_closure = lambda roots: ({"yt-dlp": "2026.12.6"}, [])
for installed_as, want, label in (("2026.12.06", 0, "one release spelled two ways matches"),
                                  ("2026.12.7", 1, "another release is still a mismatch")):
    locker.metadata.version = lambda name, v=installed_as: v
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = locker.check(spelled_lock)
    check(f"4 --check: {label} (installed {installed_as}, locked 2026.12.6)", code == want, buf.getvalue().strip())
(locker.metadata.distribution, locker.metadata.version, locker.installed_closure, locker.read_requirements_in) = _real

# ---------------------------------------------------------------- 5: reporting
(proj / "requirements.local.lock").write_text("# mine\n")
cfg_file = _TMP / "cfg" / "ytmusic-cli" / "overrides.toml"
cfg_file.write_text('mpv_min_version = "0.38.0"\ncolour = 1\n')
cfg_file.chmod(0o600)
custom = overrides.active_customisations(project=proj)
joined = " | ".join(custom)
check("5 every customisation and every ignored override is listed", "mpv minimum set to 0.38.0" in joined and "local lock" in joined
      and "colour" in joined, joined)
check("5 mpv below 0.42.0 says it still warns", "still warns at every start" in joined)
commands_download.active_customisations = lambda: custom
lines = commands_download._status_lines(None)
check("5 the status text (CLI and window) shows them", any(line.startswith("Customised: mpv minimum") for line in lines), str(lines))
lines = commands_download._status_lines({"ok": True, "threads": [], "questions": 0})
check("5 also when the downloader is running", any(line.startswith("Customised:") for line in lines))
sent = []
commands_download._dl_request = lambda payload, start=False: None
commands_download._load_reports = lambda: []
commands_download.later_summary = lambda x: {}
commands_download.later_load = lambda root: None
commands_download.library_root_from_arg = lambda o: _TMP
commands_download._print_json = lambda obj: sent.append(obj)
sys.modules["ytmusic_cli.commands_player"]._print_json = commands_download._print_json
commands_download._cmd_download_status(True, None)
check("5 --json carries them too", sent and sent[0].get("customisations") == custom, str(sent)[:200])

warned = []
ytdlp_run.get_ui = lambda: type("UI", (), {"say": staticmethod(lambda text, error=False: warned.append(text))})()
ytdlp_run._resolve_tool = lambda name, trusted: "/usr/bin/mpv"
ytdlp_run.subprocess.run = lambda cmd, **k: FakeRun("mpv v0.40.0 Copyright\n")
ytdlp_run._mpv_version_answered()
check("5 mpv 0.40 STILL warns (injection) even though the user's minimum is 0.38", any("playlist" in w for w in warned), str(warned))
ytdlp_run.subprocess.run = real_run

# ---------------------------------------------------------------- 6: updates and .gitignore
source = (PROJECT / "ytmusic_cli" / "updates.py").read_text()
check("6 the update path never cleans ignored files", '"clean"' not in source and "'clean'" not in source and " -x" not in source)
ignore = (PROJECT / ".gitignore").read_text()
check("6 .gitignore holds both local-lock names", "requirements.local.in" in ignore and "requirements.local.lock" in ignore)

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
shutil.rmtree(_TMP, ignore_errors=True)
sys.exit(len(fails))
