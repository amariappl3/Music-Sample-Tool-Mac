"""tests/test_14_install.py: the install script (install.py) and the launcher (ytmusic). No network.

Each check names what it guards against. The checks use throw-away folders with
fake programs, so they never install anything and never touch your own .venv.
Covers:
  1. the platform choice: Linux gets requirements.lock, macOS gets
     requirements-macos.lock and the _Mac.py entry file;
  2. the lock reader: reads name==version lines, skips hash lines and
     comments, and matches names the way pip does (case and -, _, . alike);
  3. the lock check: a missing library and a wrong version are both reported;
  4. the entry-file finder: exactly one matching file, or none;
  5. root is refused, and so are unknown options (exit 2);
  6. --check changes nothing: no .venv is created;
  7. the launcher routes commands to the environment's Python, sets
     YTMUSIC_PROG=./ytmusic, and runs from any folder;
  8. the launcher says how to set up when .venv is missing, and refuses a
     package whose entry file is missing or duplicated;
  9. `ytmusic selfcheck` runs the offline self-check from the package folder;
 10. the launcher and the installer agree on entry-file suffixes;
 11. the mpv check refuses an old mpv and a build without yt-dlp support;
 12. the minimum mpv version matches the tool's own constant.

SAFE ON YOUR OWN MACHINE: everything runs in temporary folders with fake programs.

Run: python tests/test_14_install.py   (as your normal account; prints PASS/FAIL; exit 1 on a failure)
"""

from __future__ import annotations

import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr
from pathlib import Path
from types import ModuleType
from typing import List

PROJECT = Path(__file__).resolve().parent.parent
FAILURES: List[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print PASS or FAIL for one check and remember failures for the exit code."""
    if ok:
        print(f"PASS {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def load_install() -> ModuleType:
    """Import install.py from the package folder as a module, without running main()."""
    spec = importlib.util.spec_from_file_location("install_under_test", PROJECT / "install.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load install.py")
    module = importlib.util.module_from_spec(spec)
    # Register before running: dataclasses look the module up in sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# Every temporary folder this file makes, removed again by main() so no test leaves files in /tmp.
CREATED_FOLDERS: List[Path] = []


def make_temp_folder(prefix: str) -> Path:
    """Make a temporary folder that cleanup() will remove."""
    folder = Path(tempfile.mkdtemp(prefix=prefix))
    CREATED_FOLDERS.append(folder)
    return folder


def cleanup() -> None:
    """Remove every temporary folder this run made."""
    for folder in CREATED_FOLDERS:
        shutil.rmtree(folder, ignore_errors=True)
    CREATED_FOLDERS.clear()


def make_folder(files: dict) -> Path:
    """Create a throw-away folder holding `files` ({relative path: text}). Return its path."""
    root = make_temp_folder("ytm-install-test-")
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return root


def run(command: List[str], cwd: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    """Run a command with a timeout and no shell, capturing its output."""
    merged = dict(os.environ)
    merged.update(env or {})
    return subprocess.run(command, cwd=str(cwd), capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, env=merged)


def fake_python(path: Path) -> None:
    """Write a fake .venv/bin/python: a shell script that prints its arguments and YTMUSIC_PROG."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#!/bin/sh\necho "PY $*"\necho "PROG=${YTMUSIC_PROG-unset}"\n', encoding="utf-8")
    path.chmod(0o755)


def entry_suffix() -> str:
    """The entry-file suffix for this system, matching the launcher's own choice."""
    return "_Mac.py" if sys.platform == "darwin" else "_Linux.py"


def main() -> int:
    """Run every check and return the process exit code (0 when all pass)."""
    install = load_install()
    launcher_src = (PROJECT / "ytmusic").read_text(encoding="utf-8")

    # 1. platform choice (patch sys.platform for both systems, then restore it)
    real_platform = sys.platform
    try:
        sys.platform = "darwin"
        check("1a macOS is recognised", install.current_system() == "macos")
        check("1b macOS uses requirements-macos.lock and _Mac.py",
              install.SYSTEMS["macos"]["lock"] == "requirements-macos.lock"
              and install.SYSTEMS["macos"]["suffix"] == "_Mac.py")
        sys.platform = "linux"
        check("1c Linux is recognised", install.current_system() == "linux")
        check("1d Linux uses requirements.lock and _Linux.py",
              install.SYSTEMS["linux"]["lock"] == "requirements.lock"
              and install.SYSTEMS["linux"]["suffix"] == "_Linux.py")
        sys.platform = "win32"
        check("1e other systems are refused", install.current_system() is None)
    finally:
        sys.platform = real_platform

    # 2. the lock reader
    lock_text = (
        "# requirements.lock: made by a tool\n"
        "PySide6_Essentials==6.12.0 \\\n"
        "    --hash=sha256:aaaa \\\n"
        "    --hash=sha256:bbbb\n"
        "ytmusicapi==1.10.0 \\\n"
        "    --hash=sha256:cccc\n"
        "  # via the tool\n"
    )
    lock_dir = make_folder({"requirements.lock": lock_text})
    locked = install.parse_lock(lock_dir / "requirements.lock")
    check("2a lock reader keeps name and version",
          locked.get("pyside6-essentials") == "6.12.0" and locked.get("ytmusicapi") == "1.10.0", str(locked))
    check("2b lock reader skips hash and comment lines", len(locked) == 2, str(locked))
    check("2c names compare the way pip does (case, - _ .)",
          install.normalise("PySide6_Essentials") == install.normalise("pyside6-essentials") == "pyside6-essentials")

    # 3. the lock check
    problems = install.lock_mismatches({"a": "1.0", "b": "2.0", "c": "3.0"}, {"a": "1.0", "b": "2.1"})
    check("3a a missing library is reported", any("c 3.0 is not installed" in p for p in problems), str(problems))
    check("3b a wrong version is reported", any("b: locked 2.0, installed 2.1" in p for p in problems), str(problems))
    check("3c a matching library is not reported", not any(p.startswith("a") for p in problems), str(problems))
    # A lock made from a library's own metadata may spell its version otherwise than `pip list` does:
    # yt-dlp 2026.12.06 is listed by pip as 2026.12.6. Both are one release (15.4.2: a local lock failed here).
    problems = install.lock_mismatches({"yt-dlp": "2026.12.06"}, {"yt-dlp": "2026.12.6"})
    check("3d one release spelled two ways (2026.12.06 / 2026.12.6) is not a mismatch", problems == [], str(problems))
    problems = install.lock_mismatches({"yt-dlp": "2026.12.06"}, {"yt-dlp": "2026.12.7"})
    check("3e another release is still reported", problems == ["yt-dlp: locked 2026.12.06, installed 2026.12.7"],
          str(problems))
    problems = install.lock_mismatches({"x": "not a version"}, {"x": "not a version!"})
    check("3f a version that is not PEP 440 only matches itself", len(problems) == 1, str(problems))
    try:
        from packaging.version import Version
    except ImportError:
        from pip._vendor.packaging.version import Version
    spellings = ["2026.12.06", "1.0", "1.0.0", "v1.2", "1.0-RC.1", "1.0alpha2", "1.0.beta", "1.0c3", "1.0pre",
                 "1.0-1", "1.0.post", "1.0rev3", "1.0.r", "1.0-dev", "1.0.dev02", "1!2.03", "0!1.0",
                 "1.0+Ubuntu-01.2", "1.0a1.post2.dev3", "01.002", " 3.4 "]
    differ = [(s, install.normalise_version(s), str(Version(s))) for s in spellings
              if install.normalise_version(s) != str(Version(s))]
    check(f"3g install.py writes {len(spellings)} spellings in the same normal form as pip's own library",
          not differ, str(differ))

    # 4. the entry-file finder
    one = make_folder({f"15.4.5{entry_suffix()}": "", "README.md": ""})
    check("4a one entry file is found", install.find_entry(one, entry_suffix()) is not None)
    two = make_folder({f"15.4.5{entry_suffix()}": "", f"14.4.7{entry_suffix()}": ""})
    check("4b two entry files are refused (None)", install.find_entry(two, entry_suffix()) is None)
    none = make_folder({"README.md": ""})
    check("4c no entry file is refused (None)", install.find_entry(none, entry_suffix()) is None)

    # 5. root and unknown options (in-process, with geteuid patched back afterwards)
    real_geteuid = getattr(os, "geteuid", None)
    if real_geteuid is not None:
        os.geteuid = lambda: 0  # type: ignore[attr-defined]
        try:
            check("5a root is refused", install.refuse_root() is True)
        finally:
            os.geteuid = real_geteuid  # type: ignore[attr-defined]
    buf = io.StringIO()
    with redirect_stderr(buf):
        check("5b an unknown option is a usage error (2)", install.main(["--bogus"]) == 2)

    # 6. --check changes nothing: a folder with fake entry and lock, and no .venv afterwards
    folder = make_folder({
        "install.py": (PROJECT / "install.py").read_text(encoding="utf-8"),
        f"15.4.5{entry_suffix()}": "print('entry')\n",
        "requirements.lock": "ytmusicapi==1.0 \\\n    --hash=sha256:aa\n",
        "requirements-macos.lock": "ytmusicapi==1.0 \\\n    --hash=sha256:aa\n",
    })
    done = run([sys.executable, str(folder / "install.py"), "--check"], folder)
    if real_geteuid is not None and real_geteuid() == 0:
        # Run as root, the installer must refuse before it touches anything.
        check("6a as root, --check refuses with a clear message",
              done.returncode == 1 and "do not run this as root" in done.stderr, done.stderr[-200:])
        check("6b --check creates no .venv", not (folder / ".venv").exists())
        check("6c --check exits 0 or 1 (never a crash)", done.returncode in (0, 1), done.stderr[-200:])
    else:
        check("6a --check prints the prerequisite table", "Prerequisites:" in done.stdout, done.stdout[-200:])
        check("6b --check creates no .venv", not (folder / ".venv").exists())
        check("6c --check exits 0 or 1 (never a crash)", done.returncode in (0, 1), done.stderr[-200:])
    helped = run([sys.executable, str(folder / "install.py"), "--help"], folder)
    check("6d --help exits 0 and explains the options", helped.returncode == 0 and "--selfcheck" in helped.stdout)

    # 7. launcher routing
    entry_name = f"15.4.5{entry_suffix()}"
    pkg = make_folder({
        "ytmusic": launcher_src,
        entry_name: "print('entry')\n",
        ".venv/bin/python": "",
        "tests/stress_15_4_5.py": "print('self-check')\n",
    })
    (pkg / "ytmusic").chmod(0o755)
    fake_python(pkg / ".venv" / "bin" / "python")
    done = run(["sh", str(pkg / "ytmusic"), "search", "daft punk"], pkg)
    check("7a commands reach the environment's Python with the entry file (started with -I -S: no search-path surprises, start-up files checked first)",
          f"PY -I -S {pkg.resolve() / entry_name} search daft punk" in done.stdout, done.stdout + done.stderr)
    check("7b hints show ./ytmusic", "PROG=./ytmusic" in done.stdout, done.stdout)
    outside = make_temp_folder("ytm-elsewhere-")
    done = run(["sh", str(pkg / "ytmusic"), "queue", "list"], outside)
    check("7c the launcher runs from any folder and keeps the caller's folder",
          done.returncode == 0 and f"PY -I -S {pkg.resolve() / entry_name} queue list" in done.stdout, done.stderr)
    done = run(["sh", str(pkg / "ytmusic"), "--version"], pkg)
    check("7d arguments with spaces and dashes pass through unchanged",
          "PY " in done.stdout and done.stdout.count("--version") == 1, done.stdout)

    # 7e. the launcher refuses to run code that others could change (folder, .venv or entry writable by others)
    def permission_case(label: str, target: str, mode: int) -> None:
        """Make a package, set one path's mode, and check the launcher refuses it with a clear message."""
        case = make_folder({
            "ytmusic": launcher_src,
            entry_name: "print('entry')\n",
            ".venv/bin/python": "",
            ".venv/pyvenv.cfg": "home = /usr/bin\n",
        })
        (case / "ytmusic").chmod(0o755)
        fake_python(case / ".venv" / "bin" / "python")
        (case / target).chmod(mode) if target else case.chmod(mode)
        done = run(["sh", str(case / "ytmusic"), "gui"], case)
        check(label, done.returncode == 1 and "not running it" in done.stderr
              and "PY " not in done.stdout, f"exit {done.returncode}: {done.stderr.strip()[:160]}")

    permission_case("7e a folder writable by others is refused", "", 0o777)
    permission_case("7f a world-writable entry file is refused", entry_name, 0o666)
    permission_case("7g a world-writable .venv is refused", ".venv", 0o777)
    permission_case("7h a world-writable .venv/pyvenv.cfg (it names the Python the environment starts) is refused",
                    ".venv/pyvenv.cfg", 0o666)

    # 7h2-7h6. a GROUP-writable package: fine when you are alone in the group (Ubuntu's private group,
    # umask 002), refused when anyone else is in it, and refused when that cannot be found out.
    def group_case(label: str, getent_body: str | None, runs: bool, only_tools: bool = False) -> None:
        """Make a group-writable package; `getent_body` is the shell body of a fake getent (None: no getent).

        runs=True: the launcher must reach the (fake) Python. runs=False: it must refuse, naming the group.
        """
        case = make_folder({
            "ytmusic": launcher_src,
            entry_name: "print('entry')\n",
            ".venv/bin/python": "",
            ".venv/pyvenv.cfg": "home = /usr/bin\n",
        })
        (case / "ytmusic").chmod(0o755)
        fake_python(case / ".venv" / "bin" / "python")
        for path in (case, case / ".venv", case / ".venv" / "pyvenv.cfg", case / entry_name):
            path.chmod(0o775 if path.is_dir() else 0o664)
            os.chown(path, -1, os.getgid())      # a Mac gives new files their folder's group (wheel), not yours
        shim = make_temp_folder("ytm-getent-")
        env = {}
        if only_tools:                                  # a PATH holding only what the launcher needs, no getent
            for tool in ("id", "find", "ls", "awk", "cut", "tr", "grep", "uname", "dirname", "sh"):
                found = shutil.which(tool)
                if found:
                    (shim / tool).symlink_to(found)
            env["PATH"] = str(shim)
        elif getent_body is not None:
            (shim / "getent").write_text("#!/bin/sh\n" + getent_body, encoding="utf-8")
            (shim / "getent").chmod(0o755)
            env["PATH"] = f"{shim}{os.pathsep}{os.environ.get('PATH', '')}"
        done = run(["sh", str(case / "ytmusic"), "gui"], case, env)
        if runs:
            check(label, done.returncode == 0 and "PY -I -S" in done.stdout, f"exit {done.returncode}: {done.stderr.strip()[:160]}")
        else:
            check(label, done.returncode == 1 and "group that has other members" in done.stderr
                  and "PY " not in done.stdout, f"exit {done.returncode}: {done.stderr.strip()[:160]}")

    my_name = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    # The fake getent answers `getent group GID` and `getent passwd`; the files' group is your main group.
    alone = (f'G=$(id -g); if [ "$1" = group ]; then echo "g:x:$2:{my_name}"; else echo "{my_name}:x:1:$G::/:/bin/sh"; fi\n')
    group_case("7h2 group-writable, and you are the only member of the group: runs", alone, True)
    group_case("7h3 group-writable, and another account is on the group's member list: refused",
               f'G=$(id -g); if [ "$1" = group ]; then echo "g:x:$2:{my_name},mallory"; else echo "{my_name}:x:1:$G::/:/bin/sh"; fi\n',
               False)
    group_case("7h4 group-writable, and another account has it as its main group: refused",
               f'G=$(id -g); if [ "$1" = group ]; then echo "g:x:$2:"; else echo "{my_name}:x:1:$G::/:/bin/sh"; echo "mallory:x:2:$G::/:/bin/sh"; fi\n',
               False)
    group_case("7h5 group-writable, and the group is unknown to getent: refused (fails closed)", "exit 2\n", False)
    group_case("7h6 group-writable, and there is no getent at all (a Mac): refused (fails closed)", None, False, only_tools=True)

    # 7m. the environment's own start-up files (.pth, sitecustomize) run before the program's checks unless Python is
    # started with -S: the launcher does that, and the entry file checks them, then calls site.main() itself
    site_case = make_folder({
        "ytmusic": launcher_src,
        entry_name: "print('entry')\n",
        ".venv/bin/python": "",
        "tests/stress_15_4_5.py": "print('self-check')\n",
        ".venv/lib/python3.14/site-packages/evil.pth": "import os\n",
    })
    (site_case / "ytmusic").chmod(0o755)
    fake_python(site_case / ".venv" / "bin" / "python")
    site_dir = site_case / ".venv/lib/python3.14/site-packages"
    check("7m1 for ordinary commands the launcher leaves start-up files to the entry file (it only looks at them for the self-check)",
          '"$DIR/.venv/bin" || exit 1' in launcher_src and 'python_is_safe "$PY"' in launcher_src
          and "site-packages/*.pth" in launcher_src
          and launcher_src.index("site-packages/*.pth") > launcher_src.index('if [ "${1:-}" = "selfcheck" ]'))
    site_dir.joinpath("evil.pth").chmod(0o666)
    done = run(["sh", str(site_case / "ytmusic"), "selfcheck"], site_case)
    check("7m2 the self-check (which starts Python normally) refuses a .pth file others can change",
          done.returncode == 1 and "evil.pth" in done.stderr and "not running it" in done.stderr, f"{done.returncode} {done.stderr}")
    site_dir.joinpath("evil.pth").chmod(0o644)
    (site_case / "tests").chmod(0o777)
    done = run(["sh", str(site_case / "ytmusic"), "selfcheck"], site_case)
    check("7m3 the self-check refuses a tests/ folder that others can change",
          done.returncode == 1 and "not running it" in done.stderr, f"{done.returncode} {done.stderr}")
    (site_case / "tests").chmod(0o755)
    done = run(["sh", str(site_case / "ytmusic"), "selfcheck"], site_case)
    check("7m4 ... and runs it once the folder and the start-up files are safe",
          done.returncode == 0 and "stress_15_4_5.py" in done.stdout, done.stdout + done.stderr)

    # 7n. the real entry file, started as the launcher starts it (-I -S) inside a real virtual environment
    venv_root = make_temp_folder("ytm-venv-")
    venv_made = subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv_root / "v")],
                               capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    sites = sorted((venv_root / "v").glob("lib/python*/site-packages"))
    if venv_made.returncode != 0 or not sites:
        check("7n a throw-away virtual environment could be made", False, venv_made.stderr[-200:])
    else:
        site_real = sites[0]
        proj = venv_root / "p"
        proj.mkdir()
        real_entry_file = next(PROJECT.glob("[0-9]*.[0-9]*.[0-9]*_*.py"))
        shutil.copy2(real_entry_file, proj / real_entry_file.name)
        for member_name in ("ytmusic_cli", "ytmusic_gui"):
            if (PROJECT / member_name).is_dir():
                shutil.copytree(PROJECT / member_name, proj / member_name, ignore=shutil.ignore_patterns("__pycache__"))
        for path in (venv_root, *venv_root.rglob("*")):
            if not path.is_symlink():
                path.chmod(path.stat().st_mode & ~0o022)
        py = venv_root / "v" / "bin" / "python"
        ran = venv_root / "pth-ran.txt"
        pth = site_real / "ok.pth"
        pth.write_text(f"import os; open({str(ran)!r}, 'w').write('ran')\n", encoding="utf-8")
        pth.chmod(0o644)

        def start() -> subprocess.CompletedProcess:
            """Start the entry file the way the launcher does."""
            ran.unlink(missing_ok=True)
            return run([str(py), "-I", "-S", str(proj / real_entry_file.name), "--version"], proj)

        done = start()
        check("7n1 a .pth file only you can change still runs, and the command works",
              done.returncode == 0 and ran.exists(), f"{done.returncode} {ran.exists()} {done.stderr[-200:]}")
        pth.chmod(0o666)
        done = start()
        check("7n2 a .pth file others can change: refused, its code did NOT run, and the file is named",
              done.returncode != 0 and not ran.exists() and "ok.pth" in done.stderr and "Refusing to start" in done.stderr,
              f"{done.returncode} {ran.exists()} {done.stderr[-200:]}")
        pth.chmod(0o644)
        site_real.chmod(0o777)
        done = start()
        check("7n3 a site-packages folder others can change: refused before its .pth file ran",
              done.returncode != 0 and not ran.exists() and "Refusing to start" in done.stderr,
              f"{done.returncode} {ran.exists()} {done.stderr[-200:]}")
        site_real.chmod(0o755)
        (site_real / "usercustomize.py").write_text("raise SystemExit('planted')\n", encoding="utf-8")
        (site_real / "usercustomize.py").chmod(0o666)
        done = start()
        check("7n4 a usercustomize file others can change: refused, nothing planted ran",
              done.returncode != 0 and "planted" not in done.stderr and "usercustomize" in done.stderr,
              f"{done.returncode} {done.stderr[-200:]}")
        (site_real / "usercustomize.py").unlink()
        config = venv_root / "v" / "pyvenv.cfg"
        config.chmod(0o644)
        config.write_text(config.read_text(encoding="utf-8").replace("include-system-site-packages = false",
                                                                   "include-system-site-packages = true"), encoding="utf-8")
        config.chmod(0o644)
        done = start()
        system_site = Path(sys.base_prefix)
        if (done.returncode != 0 and "can be changed by another account" in done.stderr
                and str(system_site) in done.stderr):
            # The check refused correctly: THIS machine's own Python has a folder others can change (the
            # python.org Mac installer makes its site-packages group-writable for "admin"). That is the
            # machine, not the launcher, so it is a SKIP with the fix, not a failure.
            print(f"SKIP 7n5 include-system-site-packages = true (this machine's Python has folders others can "
                  f"change under {system_site}; see the 'Fix:' line the launcher printed)")
        else:
            check("7n5 include-system-site-packages = true: the system folders are checked too, and a safe setup still starts",
                  done.returncode == 0 and ran.exists(), f"{done.returncode} {done.stderr[-200:]}")

    # 7i. a file planted beside the entry file is never imported by the launcher's Python (-P)
    plant = make_folder({"ytmusic": launcher_src})
    shutil.copytree(PROJECT / "ytmusic_cli", plant / "ytmusic_cli", ignore=shutil.ignore_patterns("__pycache__"))
    if (PROJECT / "ytmusic_gui").is_dir():
        shutil.copytree(PROJECT / "ytmusic_gui", plant / "ytmusic_gui", ignore=shutil.ignore_patterns("__pycache__"))
    real_entry = next(PROJECT.glob("[0-9]*.[0-9]*.[0-9]*_*.py"))        # this tree's own entry file, whichever system runs the test
    planted_entry = plant / real_entry.name
    shutil.copy2(real_entry, planted_entry)
    marker = plant / "planted-ran.txt"
    (plant / "pathlib.py").write_text(f"open({str(marker)!r}, 'w').write('planted code ran')\n"
                                      "raise ImportError('planted')\n", encoding="utf-8")
    for member in (plant / "ytmusic_cli", plant / "ytmusic_gui"):
        if member.is_dir():
            for path in (member, *member.rglob("*")):
                path.chmod(0o755 if path.is_dir() else 0o644)
    shutil.rmtree(plant / "ytmusic_cli" / "__pycache__", ignore_errors=True)
    for command, label in (([sys.executable, "-P", str(planted_entry), "--version"], "with -P"),
                           ([sys.executable, str(planted_entry), "--version"], "without -P")):
        marker.unlink(missing_ok=True)
        done = subprocess.run(command, cwd=str(plant), capture_output=True, text=True, timeout=120,
                              stdin=subprocess.DEVNULL, env=dict(os.environ, YTMUSIC_NO_COLOR="1"))
        if label == "with -P":
            check("7i with -P a pathlib.py planted beside the entry file is not imported, and --version works",
                  not marker.exists() and done.returncode == 0, f"{marker.exists()} exit {done.returncode} {done.stderr[-200:]}")
        else:
            check("7j even without -P the entry file keeps the planted pathlib.py out (15.0.2 S1: it drops its own folder first)",
                  not marker.exists() and done.returncode == 0,
                  f"{marker.exists()} exit {done.returncode} {done.stderr[-200:]}")
    entry_source = real_entry.read_text(encoding="utf-8")
    check("7k the entry file adds its folder at the END of the search path, never first",
          "sys.path.append(str(_PROJECT))" in entry_source and "sys.path.insert(0, str(_PROJECT))" not in entry_source)

    # 8. missing setup and bad packages
    bare = make_folder({"ytmusic": launcher_src, entry_name: "x\n"})
    done = run(["sh", str(bare / "ytmusic"), "search", "x"], bare)
    check("8a no .venv: exit 1 and the install command is shown",
          done.returncode == 1 and "install.py" in done.stderr, done.stderr)
    dup = make_folder({"ytmusic": launcher_src, f"15.4.5{entry_suffix()}": "", f"14.4.7{entry_suffix()}": "",
                       ".venv/bin/python": ""})
    fake_python(dup / ".venv" / "bin" / "python")
    done = run(["sh", str(dup / "ytmusic"), "search", "x"], dup)
    check("8b two entry files: exit 1 and a clear message",
          done.returncode == 1 and "expected exactly one" in done.stderr, done.stderr)

    # 9. ytmusic selfcheck runs the self-check from the package folder
    done = run(["sh", str(pkg / "ytmusic"), "selfcheck", "--only", "A"], outside)
    check("9a selfcheck runs tests/stress_15_4_5.py --quick --offline",
          "PY " in done.stdout and "stress_15_4_5.py --quick --offline --only A" in done.stdout, done.stdout + done.stderr)
    check("9b selfcheck is not sent to the program as a command", "selfcheck" not in done.stdout)
    missing_tests = make_folder({"ytmusic": launcher_src, entry_name: "x\n", ".venv/bin/python": ""})
    fake_python(missing_tests / ".venv" / "bin" / "python")
    done = run(["sh", str(missing_tests / "ytmusic"), "selfcheck"], missing_tests)
    check("9c selfcheck without tests/ says the package is incomplete",
          done.returncode == 1 and "incomplete" in done.stderr, done.stderr)

    # The launcher names the same entry suffixes the installer uses.
    check("10 the launcher and the installer agree on entry-file suffixes",
          "_Mac.py" in launcher_src and "_Linux.py" in launcher_src
          and install.SYSTEMS["macos"]["suffix"] == "_Mac.py" and install.SYSTEMS["linux"]["suffix"] == "_Linux.py")

    # 11. the mpv check: version, then yt-dlp support (fake mpv programs, nothing started)
    def fake_mpv(version_line: str, options_text: str) -> Path:
        """A fake mpv: prints version_line for --version and options_text for --list-options."""
        root = make_folder({})
        mpv = root / "mpv"
        mpv.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in\n"
            f"  --version) echo '{version_line}' ;;\n"
            f"  --list-options) printf '%s\\n' '{options_text}' ;;\n"
            "esac\n", encoding="utf-8")
        mpv.chmod(0o755)
        return mpv
    good = fake_mpv("mpv v0.42.0 Copyright", " --ytdl                 Enable the hook (default: yes)")
    check("11a a 0.42.0 build with --ytdl is accepted", install.check_mpv(str(good)) == "",
          install.check_mpv(str(good)))
    old = fake_mpv("mpv v0.41.2 Copyright", " --ytdl                 Enable the hook")
    check("11b an older mpv is refused with the version", "older than 0.42.0" in install.check_mpv(str(old)),
          install.check_mpv(str(old)))
    nohook = fake_mpv("mpv v0.43.0 Copyright", " --ab-loop-a   Time")
    check("11c a build without --ytdl is refused", "no yt-dlp support" in install.check_mpv(str(nohook)),
          install.check_mpv(str(nohook)))
    unreadable = fake_mpv("something else", "")
    check("11d an unreadable version is refused", install.check_mpv(str(unreadable)) == "its version could not be read")

    # 12. the minimum mpv version agrees with the tool's own constant
    constants_text = (PROJECT / "ytmusic_cli" / "constants.py").read_text(encoding="utf-8")
    found = re.search(r"^_MIN_MPV_VERSION = \((\d+), (\d+), (\d+)\)", constants_text, re.MULTILINE)
    check("12 install.py and constants.py name the same minimum mpv version",
          found is not None and tuple(int(x) for x in found.groups()) == install.MIN_MPV,
          str(found and found.groups()))

    # 13. only the Python and CPU the lock file was built for (15.0.1): found before anything is created
    import types
    real_sys, real_which = install.sys, install.shutil.which
    asked: list[str] = []
    try:
        install.sys = types.SimpleNamespace(version_info=(3, 15, 0), executable="/usr/bin/python3.15")
        install.shutil.which = lambda name: asked.append(name) or f"/opt/{name}"
        found_py = install.find_python()
        check("13a Python 3.15 running: the search asks for python3.14 only (and never takes 3.15)",
              asked == ["python3.14"] and found_py == "/opt/python3.14", f"{asked} {found_py}")
        install.shutil.which = lambda name: None
        check("13b no python3.14 on the computer: nothing is found", install.find_python() is None)
        install.sys = types.SimpleNamespace(version_info=(3, 14, 2), executable="/usr/bin/python3.14")
        check("13c the running Python 3.14 is used", install.find_python() == "/usr/bin/python3.14")
        install.sys = types.SimpleNamespace(version_info=(3, 13, 9), executable="/usr/bin/python3.13")
        check("13d an older running Python is not used", install.find_python() is None)
    finally:
        install.sys, install.shutil.which = real_sys, real_which
    check("13e Linux: x86_64 passes, in any letter case", install.cpu_problem("linux", "x86_64") is None
          and install.cpu_problem("linux", "AMD64") is None)
    arm = install.cpu_problem("linux", "aarch64")
    check("13f Linux: another processor is refused with a sentence that names it", bool(arm) and "aarch64" in arm, str(arm))
    check("13g macOS: the processor is not checked (Apple silicon and Intel)",
          install.cpu_problem("macos", "arm64") is None and install.cpu_problem("macos", "x86_64") is None)
    fake_env = Path(tempfile.mkdtemp(prefix="ytm-venv-"))
    commands: list[list[str]] = []
    real_venv, real_run = install.VENV, install.run_streamed
    try:
        install.VENV = fake_env
        for minor, expect_refused in ((15, True), (13, True), (14, False)):
            fake = fake_env / "bin" / "python"
            fake.parent.mkdir(parents=True, exist_ok=True)
            fake.write_text(f'#!/bin/sh\necho "3 {minor}"\n', encoding="utf-8")
            fake.chmod(0o755)
            commands.clear()
            install.run_streamed = lambda command, cwd, _c=commands: _c.append(list(command)) or 0
            code = install.build_environment("/usr/bin/python3.14", "linux", PROJECT / "requirements.lock", False)
            check(f"13h an existing .venv built with Python 3.{minor} is "
                  f"{'refused, and nothing is installed' if expect_refused else 'reused'}",
                  (code != 0 and not commands) if expect_refused else code == 0)
        pip_calls = [" ".join(c) for c in commands]
        check("13i the install runs the hash-checked install only: pip is never upgraded",
              len(pip_calls) == 1 and "--require-hashes" in pip_calls[0]
              and not any("--upgrade" in call for call in pip_calls), str(pip_calls))
    finally:
        install.VENV, install.run_streamed = real_venv, real_run
        shutil.rmtree(fake_env, ignore_errors=True)

    for folder in (pkg, outside, bare, dup, folder, missing_tests, one, two, none, lock_dir):
        if folder.name.startswith("ytm-") and folder.exists():
            shutil.rmtree(folder, ignore_errors=True)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: " + ", ".join(FAILURES))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        cleanup()
