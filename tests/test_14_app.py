"""tests/test_14_app.py: the macOS application bundle (install.py --app, --remove-app). Mac only.

Each check names what it guards against. The checks write only to temporary
folders that stand in for your home folder and the package folder, so they
never change your real ~/Applications. Covers:
  1. the bundle is written with the identifier, name, version and executable;
  2. the program is a valid shell script that starts the launcher, quoted;
  3. a second write replaces this tool's bundle;
  4. a bundle this tool did not write is never overwritten;
  5. a link at the bundle's place is never written through;
  6. a link on the way to ~/Applications is refused;
  7. removal deletes only this tool's bundle, and says when there is none;
  8. Linux is refused, for writing and for removing;
  9. a missing set-up or launcher is refused, with the fix named;
 10. the program shows a message and exits 1 when its launcher has gone (no silent failure);
 11. a folder name with an apostrophe is quoted safely;
 12. an oversized Info.plist is not treated as this tool's bundle;
 13. the command line writes and removes in a fake home (on macOS), or refuses (elsewhere).

SAFE ON YOUR OWN MACHINE: temporary folders only; your real home is never used.

Run: python tests/test_14_app.py   (as your normal account; prints PASS/FAIL; exit 1 on a failure)
"""

from __future__ import annotations

import importlib.util
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import List

PROJECT = Path(__file__).resolve().parent.parent
FAILURES: List[str] = []
FAKE_VERSION = "1.2.3"      # the stand-in package's version; it never has to match the real one


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print PASS or FAIL for one check and remember failures for the exit code."""
    if ok:
        print(f"PASS {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def load_install() -> ModuleType:
    """Import install.py from the package folder as a module, without running main()."""
    spec = importlib.util.spec_from_file_location("install_app_under_test", PROJECT / "install.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load install.py")
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up in sys.modules while it is being built.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def make_package(root: Path, launcher_mode: int = 0o755, folder_name: str = "package") -> Path:
    """A stand-in package folder: a launcher, a set-up Python, and the entry file that gives the version."""
    package = root / folder_name
    package.mkdir(parents=True, exist_ok=True)
    launcher = package / "ytmusic"
    launcher.write_text("#!/bin/sh\necho stand-in\n", encoding="utf-8")
    os.chmod(launcher, launcher_mode)
    python = package / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("#!/bin/sh\n", encoding="utf-8")
    os.chmod(python, 0o755)
    (package / f"{FAKE_VERSION}_Mac.py").write_text("# stand-in entry file\n", encoding="utf-8")
    return package


def read_plist(bundle: Path) -> dict:
    """The Info.plist of a bundle as a dict."""
    with (bundle / "Contents" / "Info.plist").open("rb") as handle:
        return plistlib.load(handle)


def main() -> int:
    install = load_install()
    scratch = Path(tempfile.mkdtemp(prefix="ytmusic-app-test-"))
    try:
        package = make_package(scratch)
        install.HERE = package          # the functions read the package folder from HERE
        home = scratch / "home"
        home.mkdir()
        bundle = install.app_bundle_path(home)
        script = bundle / "Contents" / "MacOS" / install.APP_EXECUTABLE

        # 1. The bundle, its identifier, name, version and executable.
        code = install.write_app_bundle(home, "macos")
        check("1a writing the bundle succeeds", code == 0, f"exit {code}")
        check("1b the bundle is in ~/Applications", bundle.is_dir(), str(bundle))
        info = read_plist(bundle) if bundle.is_dir() else {}
        check("1c the identifier is this tool's", info.get("CFBundleIdentifier") == install.APP_BUNDLE_ID, str(info))
        check("1d the version comes from the entry file",
              info.get("CFBundleShortVersionString") == FAKE_VERSION and info.get("CFBundleVersion") == FAKE_VERSION, str(info))
        check("1e the executable named in Info.plist exists", script.is_file() and info.get("CFBundleExecutable") == "ytmusic-gui")

        # 2. The program is a valid shell script that starts the launcher, with every path quoted.
        text = script.read_text(encoding="utf-8") if script.is_file() else ""
        check("2a the program is executable", script.is_file() and stat.S_IMODE(script.stat().st_mode) == 0o755)
        syntax = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
        check("2b the program passes the shell syntax check", syntax.returncode == 0, syntax.stderr)
        check("2c the program starts the window through the launcher",
              'exec "$LAUNCHER" gui' in text and f"LAUNCHER={package / 'ytmusic'}" in text, text)
        check("2d the program logs its errors", "Library/Logs/" + install.APP_LOG_NAME in text)

        # 3. A second write replaces this tool's bundle.
        code = install.write_app_bundle(home, "macos")
        check("3a a second write succeeds", code == 0 and install._is_our_bundle(bundle), f"exit {code}")

        # 4. A bundle this tool did not write is never overwritten.
        other = scratch / "other"
        other_bundle = install.app_bundle_path(other)
        (other_bundle / "Contents").mkdir(parents=True)
        plistlib.dump({"CFBundleIdentifier": "com.someone.else"}, (other_bundle / "Contents" / "Info.plist").open("wb"))
        (other_bundle / "Contents" / "keep.txt").write_text("keep me", encoding="utf-8")
        code = install.write_app_bundle(other, "macos")
        check("4a a foreign bundle is refused", code == 1, f"exit {code}")
        check("4b the foreign bundle is unchanged", (other_bundle / "Contents" / "keep.txt").read_text(encoding="utf-8") == "keep me")

        # 5. A link at the bundle's place is never written through.
        link_home = scratch / "linkhome"
        target = scratch / "target-folder"
        target.mkdir()
        (link_home / "Applications").mkdir(parents=True)
        os.symlink(target, install.app_bundle_path(link_home))
        code = install.write_app_bundle(link_home, "macos")
        check("5a a link at the bundle's place is refused", code == 1, f"exit {code}")
        check("5b the link's target is untouched", list(target.iterdir()) == [])

        # 6. A link on the way to ~/Applications is refused.
        chain_home = scratch / "chainhome"
        chain_home.mkdir()
        os.symlink(target, chain_home / "Applications")
        code = install.write_app_bundle(chain_home, "macos")
        check("6a a link to ~/Applications is refused", code == 1, f"exit {code}")
        check("6b nothing was written through that link", list(target.iterdir()) == [])

        # 7. Removal deletes only this tool's bundle.
        code = install.remove_app_bundle(home, "macos")
        check("7a removal succeeds", code == 0 and not bundle.exists(), f"exit {code}")
        code = install.remove_app_bundle(home, "macos")
        check("7b removal with nothing to remove succeeds", code == 0)
        code = install.remove_app_bundle(other, "macos")
        check("7c a foreign bundle is refused for removal", code == 1 and other_bundle.is_dir(), f"exit {code}")

        # 8. Linux is refused, for writing and for removing.
        check("8a writing is refused on Linux", install.write_app_bundle(home, "linux") == 1)
        check("8b removing is refused on Linux", install.remove_app_bundle(home, "linux") == 1)

        # 9. A missing set-up or launcher is refused, with the fix named.
        no_venv = make_package(scratch, folder_name="no-venv")
        shutil.rmtree(no_venv / ".venv")
        install.HERE = no_venv
        check("9a a missing environment is refused", install.write_app_bundle(home, "macos") == 1)
        not_exec = make_package(scratch, launcher_mode=0o644, folder_name="not-exec")
        install.HERE = not_exec
        check("9b a launcher that is not executable is refused", install.write_app_bundle(home, "macos") == 1)
        install.HERE = package

        # 10. The program shows a message and exits 1 when its launcher has gone.
        code = install.write_app_bundle(home, "macos")
        shutil.rmtree(package)
        # The program would show a window ("display alert") that waits for a click: with nobody at the
        # screen (a test runner) it waits for ever. A stand-in osascript, first on PATH, only records it.
        fake_bin = scratch / "fakebin"
        fake_bin.mkdir()
        (fake_bin / "osascript").write_text('#!/bin/sh\necho "osascript $*" >&2\n', encoding="utf-8")
        (fake_bin / "osascript").chmod(0o755)
        run = subprocess.run(["sh", str(script)], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
        check("10a the program exits 1 when the package is gone", run.returncode == 1, f"exit {run.returncode}")
        check("10b the program says why, on its error output", "could not start" in run.stderr.lower(), run.stderr)
        package = make_package(scratch)
        install.HERE = package

        # 11. A folder name with an apostrophe is quoted safely.
        tricky = make_package(scratch, folder_name="it's a tool")
        tricky_text = install.app_script_text(tricky / "ytmusic", tricky / ".venv" / "bin" / "python")
        tricky_file = scratch / "tricky-script.sh"
        tricky_file.write_text(tricky_text, encoding="utf-8")
        syntax = subprocess.run(["sh", "-n", str(tricky_file)], capture_output=True, text=True)
        check("11a an apostrophe in the folder name is quoted", syntax.returncode == 0, syntax.stderr)
        # Let the shell evaluate the LAUNCHER line itself and compare what it gets with the real path.
        launcher_line = next(line for line in tricky_text.splitlines() if line.startswith("LAUNCHER="))
        echoed = subprocess.run(["sh", "-c", f'{launcher_line}; printf %s "$LAUNCHER"'],
                                capture_output=True, text=True)
        check("11b the shell reads the apostrophe path back unchanged",
              echoed.stdout == str(tricky / "ytmusic"), f"{echoed.stdout!r} / {echoed.stderr!r}")

        # 12. An oversized Info.plist is not treated as this tool's bundle.
        big_home = scratch / "bighome"
        big = install.app_bundle_path(big_home)
        (big / "Contents").mkdir(parents=True)
        (big / "Contents" / "Info.plist").write_bytes(b"x" * (install.MAX_PLIST_BYTES + 10))
        check("12a an oversized Info.plist is not ours", not install._is_our_bundle(big))
        check("12b an oversized Info.plist is left alone", install.write_app_bundle(big_home, "macos") == 1 and big.is_dir())

        # 13. The command line writes and removes in a fake home on macOS; elsewhere it refuses.
        cli_home = scratch / "clihome"
        cli_home.mkdir()
        env = dict(os.environ, HOME=str(cli_home))
        if sys.platform == "darwin":
            write = subprocess.run([sys.executable, str(PROJECT / "install.py"), "--app"],
                                   capture_output=True, text=True, env=env, cwd=str(PROJECT))
            check("13a the command line writes the app on macOS",
                  write.returncode == 0 and install.app_bundle_path(cli_home).is_dir(), write.stdout + write.stderr)
            remove = subprocess.run([sys.executable, str(PROJECT / "install.py"), "--remove-app"],
                                    capture_output=True, text=True, env=env, cwd=str(PROJECT))
            check("13b the command line removes the app on macOS",
                  remove.returncode == 0 and not install.app_bundle_path(cli_home).exists(), remove.stdout + remove.stderr)
        else:
            refused = subprocess.run([sys.executable, str(PROJECT / "install.py"), "--app"],
                                     capture_output=True, text=True, env=env, cwd=str(PROJECT))
            # As root the run stops at the root check first; either refusal is correct.
            reason = refused.stdout + refused.stderr
            check("13c the command line refuses --app off macOS",
                  refused.returncode == 1 and ("macOS only" in reason or "do not run" in reason), reason)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: " + ", ".join(FAILURES))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
