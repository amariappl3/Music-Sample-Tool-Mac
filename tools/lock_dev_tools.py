#!/usr/bin/env python3
"""lock_dev_tools.py: pin the developer tools (ruff, mypy, pip-audit) with file hashes.

The tool's own libraries are locked in requirements.lock. The developer tools in
requirements-dev.in are kept out of that lock on purpose, so a normal install carries
only what the tool needs. This script makes the separate lock the install uses for
`pip install --require-hashes -r`: one file per platform, in the same format as the
runtime locks (requirements.lock and requirements-macos.lock):

    name==version --hash=sha256:<one per wheel> --hash=sha256:...

How it works (online, once per release, on any computer):
  1. pip works out what the tools need for Python <version> on each target platform.
     The tool's own lock is passed as constraints, so a library the tool already uses
     (requests, certifi, ...) stays at exactly its locked version.
  2. Every wheel pip would install is downloaded and its SHA-256 recorded. Source
     packages are refused (--only-binary): nothing is built on your computer.
  3. pip, setuptools and wheel are left out: they belong to the runtime, not the lock.

Usage:   python tools/lock_dev_tools.py OUTDIR [--family linux|macos] [--python-version 3.14]
The family decides which of the tool's locks is the constraint file and which platform
files are written: linux -> dev-linux-x86_64.txt, dev-linux-aarch64.txt; macos -> dev-macos.txt
(one file for Apple Silicon and Intel). Copy them over the package's committed locks,
requirements-dev-<platform>.lock (for example dev-macos.txt -> requirements-dev-macos.lock), and commit them.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DEV_IN = PROJECT / "requirements-dev.in"
# Belong to the runtime itself; never pinned here.
RUNTIME_OWN = {"pip", "setuptools", "wheel"}
LOCKS = {"linux": PROJECT / "requirements.lock", "macos": PROJECT / "requirements-macos.lock"}
# output file name -> one list of pip --platform tags per CPU type (merged into the one file)
TARGETS: dict[str, dict[str, list[list[str]]]] = {
    "linux": {
        "dev-linux-x86_64.txt": [["manylinux_2_28_x86_64", "manylinux_2_17_x86_64",
                                  "manylinux2014_x86_64", "linux_x86_64"]],
        "dev-linux-aarch64.txt": [["manylinux_2_28_aarch64", "manylinux_2_17_aarch64",
                                   "manylinux2014_aarch64", "linux_aarch64"]],
    },
    "macos": {
        "dev-macos.txt": [["macosx_14_0_arm64"], ["macosx_14_0_x86_64"]],
    },
}


def canonical(name: str) -> str:
    """A library name as PyPI compares names: lower case, runs of -_. become one -.

    Called by: read_constraints(), wheel_identity().
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def read_constraints(lock: Path) -> list[str]:
    """The `name==version` pins of a lock file (hashes dropped; pip constraints take none).

    Called by: lock_family().
    """
    pins = []
    for line in lock.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "-")) and "==" in line:
            name, version = line.rstrip("\\ ").split("==", 1)
            pins.append(f"{canonical(name)}=={version.split()[0]}")
    return pins


def wheel_identity(wheel: Path) -> tuple[str, str]:
    """(canonical name, version) from a wheel file name: NAME-VERSION-TAGS.whl.

    Called by: resolve_platform().
    """
    name, version = wheel.name.split("-")[:2]
    return canonical(name), version


def sha256_file(path: Path) -> str:
    """The SHA-256 of a file, read in 1 MB pieces.

    Called by: resolve_platform().
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def resolve_platform(platforms: list[str], python_version: str, constraints: Path,
                     scratch: Path) -> dict[str, tuple[str, set[str]]]:
    """Ask pip what the dev tools need on one CPU type; {name: (version, {wheel hashes})}.

    Called by: lock_family().
    """
    major, minor = python_version.split(".")[:2]
    tag = f"cp{major}{minor}"
    cmd = [sys.executable, "-I", "-m", "pip", "download", "--quiet", "--dest", str(scratch),
           "--only-binary=:all:", "--python-version", python_version, "--implementation", "cp",
           "--abi", tag, "--abi", "abi3", "--abi", "none", "-r", str(DEV_IN), "-c", str(constraints)]
    for platform in platforms:
        cmd += ["--platform", platform]
    env = dict(os.environ, PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1", PIP_DISABLE_PIP_VERSION_CHECK="1")
    done = subprocess.run(cmd, capture_output=True, text=True, env=env, check=False)
    if done.returncode:
        raise SystemExit(f"STOPPED: pip could not resolve the developer tools for {platforms[0]}:\n"
                         + done.stderr.strip()[-1500:])
    found: dict[str, tuple[str, set[str]]] = {}
    for wheel in sorted(scratch.glob("*.whl")):
        name, version = wheel_identity(wheel)
        if name in RUNTIME_OWN:
            continue
        old_version, hashes = found.get(name, (version, set()))
        if old_version != version:
            raise SystemExit(f"STOPPED: {name} resolved to two versions ({old_version} and {version}).")
        hashes.add(sha256_file(wheel))
        found[name] = (version, hashes)
    return found


def lock_family(family: str, python_version: str, outdir: Path) -> list[Path]:
    """Write the dev lock file(s) of one family; return the paths written.

    Called by: main().
    """
    lock = LOCKS[family]
    if not lock.is_file():
        raise SystemExit(f"STOPPED: {lock.name} not found; the dev tools are locked against it.")
    written = []
    with tempfile.TemporaryDirectory(prefix="ytm-devlock-") as tmp:
        constraints = Path(tmp) / "constraints.txt"
        constraints.write_text("\n".join(read_constraints(lock)) + "\n", encoding="utf-8")
        for filename, cpu_types in TARGETS[family].items():
            merged: dict[str, tuple[str, set[str]]] = {}
            for index, platforms in enumerate(cpu_types):
                scratch = Path(tmp) / f"{filename}-{index}"
                scratch.mkdir()
                for name, (version, hashes) in resolve_platform(platforms, python_version, constraints,
                                                                scratch).items():
                    old_version, old_hashes = merged.get(name, (version, set()))
                    if old_version != version:
                        raise SystemExit(f"STOPPED: {name} is {old_version} on one CPU type and {version} "
                                         f"on another; the lock file would not fit both.")
                    merged[name] = (version, old_hashes | hashes)
            lines = [f"# {filename}: made by tools/lock_dev_tools.py from requirements-dev.in (Python "
                     f"{python_version}).",
                     "# Exact versions and SHA-256 of every wheel. Install: pip install --require-hashes -r <this file>",
                     ""]
            for name in sorted(merged):
                version, hashes = merged[name]
                lines.append(f"{name}=={version} " + " ".join(f"--hash=sha256:{h}" for h in sorted(hashes)))
            path = outdir / filename
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            written.append(path)
            print(f"{path}: {len(merged)} libraries")
    return written


def main(argv: list[str]) -> int:
    """Command line entry point.

    Called by: the command line.
    """
    parser = argparse.ArgumentParser(description="Pin the developer tools with file hashes.")
    parser.add_argument("outdir", type=Path, help="where to write the dev-<platform>.txt files")
    parser.add_argument("--family", choices=sorted(TARGETS), default="macos" if sys.platform == "darwin" else "linux")
    parser.add_argument("--python-version", default="3.14", help="the runtime's Python (default 3.14)")
    args = parser.parse_args(argv)
    if not DEV_IN.is_file():
        raise SystemExit(f"STOPPED: {DEV_IN} not found.")
    args.outdir.mkdir(parents=True, exist_ok=True)
    lock_family(args.family, args.python_version, args.outdir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
