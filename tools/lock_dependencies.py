#!/usr/bin/env python3
"""Write requirements.lock: the exact version and file hash of every library the tool runs.

RUN (in the venv you use for the tool, from the project folder):
    python tools/lock_dependencies.py              needs the internet (downloads
                                                   each package once to hash it)
    python tools/lock_dependencies.py --check      offline: does what is installed
                                                   still match requirements.lock?
Then install exactly what was locked, on this or another computer, with:
    pip install --require-hashes -r requirements.lock
pip then refuses any package file whose hash differs, so a tampered or
silently replaced version cannot be installed.

HOW IT WORKS
    1. Reads requirements.in (the libraries the tool needs directly).
    2. Follows their requirements through what is installed in this Python,
       so the lock holds the versions you actually use and tested.
    3. Downloads each of those exact versions with pip (no install) into a
       temporary folder and records the SHA-256 hash of the file pip picked
       for this computer.
    4. Writes requirements.lock, sorted, with a header saying when and where.
Nothing is installed or removed. Run it again after upgrading a library.
"""
import argparse
import hashlib
import importlib.metadata as metadata
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import InvalidVersion, Version
except ImportError:                      # pip always carries its own copy
    from pip._vendor.packaging.requirements import Requirement  # type: ignore[no-redef,assignment]
    from pip._vendor.packaging.utils import canonicalize_name  # type: ignore[no-redef,assignment]
    from pip._vendor.packaging.version import InvalidVersion, Version  # type: ignore[no-redef,assignment]

PROJECT = Path(__file__).resolve().parent.parent
REQUIREMENTS_IN = PROJECT / "requirements.in"
# One lock per system: a library's files (and so their hashes) differ between
# Linux and a Mac, and a Mac needs two more libraries (psutil, keyring). 14.1.3_Mac.
LOCK = PROJECT / ("requirements-macos.lock" if sys.platform == "darwin" else "requirements.lock")
# A user's own lock (git-ignored, never touched by an update): requirements.local.in -> requirements.local.lock.
LOCAL_IN = PROJECT / "requirements.local.in"
LOCAL_LOCK = PROJECT / "requirements.local.lock"
MAIN_HASH_PREFIX = "# main-requirements-sha256: "      # records which requirements.in a local lock was made from


def check_target() -> Path:
    """The file --check compares with: the file YTMUSIC_LOCK_FILE names if it names a regular file, else requirements.lock.

    The packaged tool (ytmusictool_linux / ytmusictool_mac) builds its own
    runtime and keeps yt-dlp up to date. It records exactly what it installed
    and names that file in YTMUSIC_LOCK_FILE, so the self-check (H13) compares
    with what is really meant to be installed. Anything but an absolute path
    to a regular file (not a link) is reported and ignored.
    Called by: main() (--check).
    """
    named = os.environ.get("YTMUSIC_LOCK_FILE", "")
    if named:
        path = Path(named)
        if path.is_absolute() and path.is_file() and not path.is_symlink():
            return path
        print(f"YTMUSIC_LOCK_FILE names {named!r}, which is not a regular file; using the project's lock.")
    if LOCAL_LOCK.is_file() and not LOCAL_LOCK.is_symlink():
        return LOCAL_LOCK                                   # order: YTMUSIC_LOCK_FILE, local lock, requirements.lock
    return LOCK


def read_requirements_in(path: Path) -> list[Requirement]:
    """The requirements listed in requirements.in (comments and blank lines skipped).

    A line whose marker does not apply here (for example `; sys_platform ==
    "darwin"` on Linux) is left out, so each system locks only what it runs.
    """
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        out.append(req)
    return out


def pip_version(version: str) -> str:
    """A version as pip spells it (PEP 440's normal form): "2026.12.06" -> "2026.12.6".

    A library's own metadata may spell its version otherwise (yt-dlp writes 2026.12.06); install.py compares
    with `pip list`, which prints the normal form, so the lock is written in that form. A version that is not
    PEP 440 is kept as it is: pip then refuses to install it, which names the problem.
    Called by: installed_closure(), check().
    """
    try:
        return str(Version(version))
    except InvalidVersion:
        return version


def installed_closure(roots: list[Requirement]) -> tuple[dict[str, str], list[str]]:
    """{canonical name: installed version} for the roots and everything they need here.

    Requirements whose marker does not apply to this Python/platform are
    skipped. Returns (pins, problems): a needed library that is not
    installed is a problem, so the lock never silently leaves one out.
    """
    pins: dict[str, str] = {}
    problems: list[str] = []
    queue: list[tuple[Requirement, set[str]]] = [(r, set(r.extras)) for r in roots]
    seen: set[tuple[str, frozenset[str]]] = set()
    while queue:
        req, extras = queue.pop()
        name = str(canonicalize_name(req.name))
        key = (name, frozenset(extras))
        if key in seen:
            continue
        seen.add(key)
        try:
            dist = metadata.distribution(req.name)
        except metadata.PackageNotFoundError:
            problems.append(f"{req.name} is needed but not installed")
            continue
        if req.specifier and dist.version not in req.specifier:
            problems.append(f"{req.name} {dist.version} does not satisfy {req.specifier}")
        pins[name] = pip_version(dist.version)
        for raw in dist.requires or []:
            sub = Requirement(raw)
            if sub.marker is not None:
                applies = (any(sub.marker.evaluate({"extra": e}) for e in extras) if extras
                           else sub.marker.evaluate({"extra": ""}))
                if not applies:
                    continue
            queue.append((sub, set(sub.extras)))
    return pins, problems


def download_hash(name: str, version: str, folder: Path) -> tuple[str, str]:
    """Download name==version with pip (no dependencies, nothing installed); return (file name, sha256)."""
    target = folder / name
    target.mkdir()
    try:
        done = subprocess.run([sys.executable, "-m", "pip", "download", "--no-deps", "--prefer-binary",
                               "--disable-pip-version-check", "--dest", str(target), f"{name}=={version}"],
                              capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"Could not download {name}=={version}: pip took over 10 minutes "
                         "(check the network); requirements.lock was NOT changed.") from None
    except OSError as exc:
        raise SystemExit(f"Could not run pip for {name}=={version}: {exc}; "
                         "requirements.lock was NOT changed.") from None
    files = sorted(target.iterdir())
    if done.returncode != 0 or len(files) != 1:
        raise SystemExit(f"Could not download {name}=={version}:\n{done.stdout[-400:]}{done.stderr[-400:]}")
    digest = hashlib.sha256(files[0].read_bytes()).hexdigest()
    return files[0].name, digest


def write_lock(pins: dict[str, str], hashes: dict[str, tuple[str, str]], target: Path = LOCK,
               source: Path = REQUIREMENTS_IN) -> None:
    """Write `target` (requirements.lock, or with --local requirements.local.lock) as `pip install --require-hashes` reads it.

    A local lock also records the sha256 of requirements.in, so an update can tell when the main list changed under it.
    """
    lines = [
        f"# {target.name}: exact versions and file hashes of every library this tool runs.",
        f"# Written by tools/lock_dependencies.py from {source.name}. Do not edit by hand:",
        "# run that tool again after upgrading a library.",
        f"# Made {time.strftime('%Y-%m-%d %H:%M')} with Python {platform.python_version()} "
        f"on {platform.system()} {platform.machine()}.",
        f"# Install exactly this:  pip install --require-hashes -r {target.name}",
        *([f"{MAIN_HASH_PREFIX}{hashlib.sha256(REQUIREMENTS_IN.read_bytes()).hexdigest()}"] if target != LOCK else []),
        "",
    ]
    for name in sorted(pins):
        file_name, digest = hashes[name]
        lines.append(f"{name}=={pins[name]} \\")
        lines.append(f"    --hash=sha256:{digest}")
        lines.append(f"    # {file_name}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_lock(path: Path) -> dict[str, str]:
    """{canonical name: version} from requirements.lock."""
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "--")) and "==" in line:
            name, version = line.rstrip("\\ ").split("==", 1)
            pins[str(canonicalize_name(name))] = version.strip()
    return pins


def check(lock: Path) -> int:
    """--check: compare what is installed with requirements.lock (offline). 0 if they match."""
    if not lock.is_file():
        print(f"No {lock.name} yet. Make it with:  python tools/lock_dependencies.py")
        return 1
    locked = read_lock(lock)
    pins, problems = installed_closure(read_requirements_in(REQUIREMENTS_IN))
    for name, version in sorted(locked.items()):
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            problems.append(f"{name}: locked {version}, not installed")
            continue
        if pip_version(have) != pip_version(version):          # 2026.12.06 and 2026.12.6 are one release
            problems.append(f"{name}: locked {version}, installed {have}")
    for name in sorted(set(pins) - set(locked)):
        problems.append(f"{name} {pins[name]} is needed but not in {lock.name}")
    for p in problems:
        print("MISMATCH", p)
    if not problems:
        print(f"OK: all {len(locked)} locked libraries are installed in exactly the locked versions.")
    return 1 if problems else 0


def main() -> int:
    """Lock or check, as the command line says."""
    ap = argparse.ArgumentParser(description="Write or check requirements.lock (see the top of this file).")
    ap.add_argument("--check", action="store_true", help="offline: compare what is installed with the lock")
    ap.add_argument("--local", action="store_true",
                    help="make requirements.local.lock from requirements.local.in (your own setup; git-ignored; "
                         "install.py then uses it instead of requirements.lock)")
    opt = ap.parse_args()
    if opt.check:
        return check(check_target())
    source, target = (LOCAL_IN, LOCAL_LOCK) if opt.local else (REQUIREMENTS_IN, LOCK)
    if opt.local and not source.is_file():
        print(f"{source.name} is missing. Make it first: list the libraries you want (start from requirements.in).")
        return 1
    pins, problems = installed_closure(read_requirements_in(source))
    if problems:
        print("Fix these first (install what requirements.in needs):")
        for p in problems:
            print("  -", p)
        return 1
    print(f"Locking {len(pins)} libraries: {', '.join(f'{n}=={v}' for n, v in sorted(pins.items()))}")
    hashes = {}
    with tempfile.TemporaryDirectory(prefix="ytm-lock-") as tmp:
        for name, version in sorted(pins.items()):
            hashes[name] = download_hash(name, version, Path(tmp))
            print(f"  {name}=={version}  {hashes[name][1][:16]}...  ({hashes[name][0]})")
    write_lock(pins, hashes, target, source)
    if opt.local:
        # install.py refuses a local lock that others could change, and the file was written with the usual
        # permissions (often group-writable), so the next step names chmod first.
        print(f"Wrote {target}. It is yours: git ignores it and updates leave it alone.\n"
              f"Next:  chmod 600 {target.name}   then:  python3 install.py   "
              "(with --force when overrides.toml asks for another Python)")
    else:
        print(f"Wrote {target}. Commit it, then install with:  pip install --require-hashes -r {target.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
