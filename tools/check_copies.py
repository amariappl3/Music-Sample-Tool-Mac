#!/usr/bin/env python3
"""Check that the Linux and Mac copies of the YouTube Music CLI still agree.

Most files are the same in both copies, byte for byte. A few differ on
purpose (the keyring, the mpv cleanup, cookie encryption and so on), and
one file exists only on the Mac. This script keeps that split honest:

  1. Every file is on both copies, unless it is listed as one-copy-only.
  2. Every file that is not listed as different is byte-identical.
  3. The listed platform differences are reported with their size, so a
     change to them is visible; a listed file that has become identical
     is reported too (the list is then out of date).
  4. Both copies declare the same version, and both have the launcher
     named after that version.

Run it from either copy, giving the Linux copy and then the Mac copy:

    python3 tools/check_copies.py /path/to/linux /path/to/mac

Exit codes: 0 every check passes, 1 at least one check fails, 2 bad
arguments. Standard library only, so it runs before any dependency is
installed. Add a file to a list below when a change is deliberate, and
say why in its reason.
"""

from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
from pathlib import Path

# Which files count as "part of a copy": what git tracks, plus new files git would
# track (untracked and not ignored). So .venv, REVIEW.md, the staging documents and
# anything else in .gitignore are skipped without a hand-kept list. The lists below
# are the fallback for a copy that is not a git checkout (or when git cannot run),
# and are also applied on top of git's answer.
IGNORED_DIRS = {".git", ".venv", ".ruff_cache", ".mypy_cache", ".pytest_cache", "__pycache__"}
IGNORED_NAMES = {"probe-keyring-report.txt", "REVIEW.md"}   # REVIEW.md: a git-ignored scratch review, kept on one copy
IGNORED_SUFFIXES = {".pyc"}

# Files that exist on one copy only, by design.
LINUX_ONLY: dict[str, str] = {
    "requirements.lock": "Linux pins (the Mac has requirements-macos.lock)",
    "assets/ytmusic-cli.svg": "the application menu icon (install.py --desktop; Linux desktops only)",
    "tests/test_14_desktop.py": "the Linux application menu checks (install.py --desktop)",
    "tests/probe_keyring_14_4_4.py": "the Ubuntu keyring probe for review item 5a (secret-tool)",
    "requirements-dev-linux-x86_64.lock": "the developer tools' Linux pins (tools/lock_dev_tools.py --family linux)",
    "requirements-dev-linux-aarch64.lock": "the developer tools' Linux pins for ARM",
    "docs/beginner-guide-updates.md": "outline chapters for the Linux Beginner Guide (the Mac guide is authored separately)",
    "site/index.md": "the project site's home page (GitHub Pages is published from this repository only)",
    "site/_config.yml": "the project site's Jekyll settings (published from this repository only)",
    ".github/workflows/pages.yml": "publishes the project site (home page, PRIVACY.md, TERMS.md); this repository only",
    "tests/test_speed_floor.py": "checks the 15.4.5_Linux playback and sign-in speed changes (not on the Mac copy yet)",
}
MAC_ONLY: dict[str, str] = {
    "ytmusic_cli/macos.py": "the Mac-only checks and Keychain helpers",
    "requirements-macos.lock": "the Mac pins",
    "requirements-dev-macos.lock": "the developer tools' Mac pins, installed by stress-mac.yml (review L3)",
    "tests/test_14_macos.py": "the live Mac checks",
    "tests/test_14_keychain_retry.py": "the Keychain retry checks",
    "tests/test_keychain_secrets.py": "the Drive token in the Keychain (keyring_logins' named secrets, Mac branch)",
    "tests/test_14_app.py": "the macOS application bundle checks (install.py --app)",
    "updates/staged-mac-ram-disk-for-logins.md": "a staged idea for a Mac in-memory disk (not built; needs testing on a Mac)",
    ".github/workflows/stress-mac.yml": "runs the stress test on GitHub's Macs (the one deliberate Mac-only workflow)",
}

# Files on both copies that are expected to differ, with the reason.
# "to be recorded" means the difference is known but not yet explained.
PLATFORM_DIFFERENT: dict[str, str] = {
    "ytmusic_cli/keyring_logins.py": "Linux: secret-tool and gpg; Mac: the macOS Keychain",
    "ytmusic_cli/mpv_cleanup.py": "Linux: /proc and pidfd; Mac: psutil start times",
    "ytmusic_cli/cookie_files.py": "Linux: gpg .gpg profiles; Mac: AES-GCM .enc profiles",
    "ytmusic_cli/cookies_command.py": "the profile commands follow cookie_files.py",
    "ytmusic_cli/signin.py": "browsers and the sign-in store differ by platform",
    "ytmusic_cli/hardening.py": ("trusted browser folders and the temp folder differ; the Mac accepts Homebrew's links to "
                                 "its programs and checks socket peers with LOCAL_PEERCRED (_mac_peer_check)"),
    "ytmusic_cli/constants.py": "tool search paths differ by platform",
    "ytmusic_cli/secret_files.py": ("the private temp-folder fallback: Linux uses $XDG_RUNTIME_DIR or the temp folder; "
                                    "the Mac adds its private per-user temp folder (macos.user_temp_dir)"),
    "ytmusic_cli/storage.py": "to be recorded",
    "ytmusic_cli/playback.py": "to be recorded",
    "ytmusic_cli/tagging.py": "to be recorded",
    "ytmusic_cli/tool_commands.py": ("15.4.5_Linux: the yt-dlp launcher is tested while mpv starts, and written with "
                                     "--no-plugin-dirs without loading yt-dlp's option parser (not on the Mac copy yet)"),
    "ytmusic_cli/ytdl_launcher.py": ("15.4.5_Linux: no half-second wait when YouTube asks for none "
                                     "(not on the Mac copy yet)"),
    "ytmusic_cli/help_text.py": "to be recorded",
    "ytmusic_cli/__init__.py": "the Mac copy lists macos.py in its module table",
    "ytmusic_cli/downloader_client.py": "the Mac desktop notice goes through macos.desktop_notice",
    "requirements.in": "Mac-only libraries and their markers (psutil, keyring, pycryptodomex)",
    "updates/14.4.9-install-and-updates.md": "the release note names this platform; only the Linux note mentions the application menu entry",
    "tests/stress_15_4_5.py": "Mac branches: keyring stand-in, Homebrew programs, desktop-session check",
    "tests/test_15_4_5.py": "the Mac checks AES-GCM profiles with a Keychain key; Linux checks gpg profiles",
    "tests/test_14_core.py": "Mac stand-ins for the Keychain; .enc profile names instead of .gpg",
    "tests/test_14_fixes.py": "the stray-mpv checks are Linux-only (the Mac checks run in test_14_macos.py)",
    "install.py": "the macOS application bundle (--app, --remove-app); the Linux copy has the menu entry (--desktop) instead",
    "README.md": "the Linux copy has an uninstall section (the Mac copy has none yet)",
    "QUICK START.md": "each copy has its own setup steps (lock file, system programs, commands)",
    "CHANGELOG.md": "each copy records its own platform changes",
    "VERSIONING.md": "the release history names the Mac lock file on the Mac only",
    "pyproject.toml": "names its own launcher (the type-check file list)",
    "ytmusic_cli/cli.py": "its messages name its own launcher",
    "tests/test_14_speed.py": "names its own launcher",
    "updates/14.4.0-cookie-profile-hardening.md": "each copy describes its own encryption",
    "updates/14.4.1-notes-quality-and-review.md": "the Mac review is marked (Mac) in its title",
    "updates/14.4.4-refusal-reason-and-checks.md": "the Mac lock file and Keychain retry",
}

VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"', re.MULTILINE)
# The launcher is named after its version and OS, e.g. 15.4.5_Linux.py: check 4 covers it.
LAUNCHER_RE = re.compile(r"^\d+\.\d+\.\d+_(Linux|Mac)\.py$")
VERSION_FILE = "ytmusic_cli/constants.py"


def _git_files(root: Path) -> set[str] | None:
    """The files git counts as part of the copy at root (tracked, or new and not ignored), or None.

    None means "ask the filesystem instead": root is not a git checkout, git is
    not installed, or git failed. git runs with every GIT_* variable removed and
    with fsmonitor off, so neither the environment nor the repository's own
    settings can make this listing run another program.
    Called by: list_files().
    """
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    try:
        done = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root),
             "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, env=env, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    names = done.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return {name for name in names if name}


def list_files(root: Path) -> set[str]:
    """Every file of the copy at root, as posix paths (see _git_files), minus the folders a run creates."""
    tracked = _git_files(root)
    found: set[str] = set()
    candidates = (root / name for name in tracked) if tracked is not None else root.rglob("*")
    for path in candidates:
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if any(part in IGNORED_DIRS for part in parts):
            continue
        if path.name in IGNORED_NAMES or path.suffix in IGNORED_SUFFIXES:
            continue
        if LAUNCHER_RE.match(path.name) and len(parts) == 1:
            continue
        found.add(path.relative_to(root).as_posix())
    return found


def diff_lines(a: Path, b: Path) -> int:
    """How many lines differ between two text files (0 when they are the same)."""
    left = a.read_text(encoding="utf-8", errors="replace").splitlines()
    right = b.read_text(encoding="utf-8", errors="replace").splitlines()
    changed = difflib.unified_diff(left, right, lineterm="", n=0)
    return sum(1 for line in changed if line.startswith(("+", "-")) and not line.startswith(("+++", "---")))


class Report:
    """Collects findings and prints them at the end."""

    def __init__(self) -> None:
        self.failures: list[str] = []
        self.notes: list[str] = []
        self.passed = 0

    def ok(self) -> None:
        self.passed += 1

    def fail(self, message: str) -> None:
        self.failures.append(message)

    def note(self, message: str) -> None:
        self.notes.append(message)

    def print(self) -> int:
        for note in self.notes:
            print(f"  info  {note}")
        for failure in self.failures:
            print(f"  FAIL  {failure}")
        print(f"checked {self.passed + len(self.failures)}: {self.passed} passed, {len(self.failures)} failed")
        return 1 if self.failures else 0


def check_inventory(linux: Path, mac: Path, files_l: set[str], files_m: set[str], rep: Report) -> None:
    """Check 1: every file is on both copies unless it is declared one-copy-only, and the declarations are current."""
    for name in sorted(files_l - files_m):
        if name in LINUX_ONLY:
            rep.ok()
        else:
            rep.fail(f"only on Linux, not declared: {name}")
    for name in sorted(files_m - files_l):
        if name in MAC_ONLY:
            rep.ok()
        else:
            rep.fail(f"only on Mac, not declared: {name}")
    for name in LINUX_ONLY:
        if name in files_l and name not in files_m:
            rep.ok()
        else:
            rep.fail(f"LINUX_ONLY lists {name}, which is not only on Linux (update the list)")
    for name in MAC_ONLY:
        if name in files_m and name not in files_l:
            rep.ok()
        else:
            rep.fail(f"MAC_ONLY lists {name}, which is not only on the Mac (update the list)")


def check_shared(linux: Path, mac: Path, common: set[str], rep: Report) -> None:
    """Check 2: files not listed as different are byte-identical."""
    for name in sorted(common - set(PLATFORM_DIFFERENT)):
        if (linux / name).read_bytes() == (mac / name).read_bytes():
            rep.ok()
        else:
            rep.fail(f"differs but is not listed as a platform difference: {name} ({diff_lines(linux / name, mac / name)} lines)")


def check_platform(linux: Path, mac: Path, common: set[str], rep: Report) -> None:
    """Check 3: listed platform differences are reported; a listed file that is now identical is flagged."""
    for name, reason in sorted(PLATFORM_DIFFERENT.items()):
        if name not in common:
            rep.fail(f"PLATFORM_DIFFERENT lists {name}, which is not on both copies (update the list)")
            continue
        if (linux / name).read_bytes() == (mac / name).read_bytes():
            rep.fail(f"PLATFORM_DIFFERENT lists {name}, which is now identical (remove it from the list)")
        else:
            rep.note(f"{name}: {diff_lines(linux / name, mac / name)} differing lines ({reason})")
            rep.ok()


def check_versions(linux: Path, mac: Path, rep: Report) -> None:
    """Check 4: each copy's version names its OS, both have the same base version, and each launcher is named after its version."""
    expected_suffix = {"Linux": "_Linux", "Mac": "_Mac"}
    found: dict[str, str] = {}
    for side, root in (("Linux", linux), ("Mac", mac)):
        source = (root / VERSION_FILE).read_text(encoding="utf-8")
        match = VERSION_RE.search(source)
        if not match:
            rep.fail(f"{side}: no __version__ in {VERSION_FILE}")
            return
        version = match.group(1)
        if version.endswith(expected_suffix[side]):
            rep.ok()
        else:
            rep.fail(f"{side}: version {version} does not end in {expected_suffix[side]}")
        found[side] = version
        launcher = root / f"{version}.py"
        if launcher.is_file():
            rep.ok()
        else:
            rep.fail(f"{side}: no launcher named {version}.py")
    bases = {version.rsplit("_", 1)[0] for version in found.values()}
    if len(bases) == 1:
        rep.ok()
    else:
        rep.fail(f"base versions differ: {found['Linux']} and {found['Mac']}")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    linux, mac = Path(argv[1]).resolve(), Path(argv[2]).resolve()
    for side, root in (("Linux", linux), ("Mac", mac)):
        if not (root / VERSION_FILE).is_file():
            print(f"not a copy of the app ({side}): {root}")
            return 2
    if (linux / "ytmusic_cli/macos.py").exists() or not (mac / "ytmusic_cli/macos.py").is_file():
        print("the arguments are the wrong way round: the Mac copy is the one with ytmusic_cli/macos.py")
        return 2
    files_l, files_m = list_files(linux), list_files(mac)
    common = files_l & files_m
    rep = Report()
    check_inventory(linux, mac, files_l, files_m, rep)
    check_shared(linux, mac, common, rep)
    check_platform(linux, mac, common, rep)
    check_versions(linux, mac, rep)
    print(f"Linux: {linux}\nMac:   {mac}")
    return rep.print()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
