#!/usr/bin/env python3
"""Change the version name wherever it is the current version, and check the result.

A release is named in many places: the launcher (`X.Y.Z_Linux.py`), the self-check and
test files, the README, docstrings, the code that reports its version. Changing them by
hand misses one, and a blind search-and-replace rewrites history (an old CHANGELOG entry,
a "(added in X.Y.Z)" note). This tool does it by rule, shows what it will do first, and
undoes everything if its own checks fail afterwards.

    python3 tools/bump_version.py NEW_VERSION --dry-run     # list the plan, change nothing
    python3 tools/bump_version.py NEW_VERSION               # do it
    python3 tools/bump_version.py NEW_VERSION --dry-run --diff   # show every changed line

NEW_VERSION has three numbers, like the current one (the drift checker needs that).
Run it in each copy (Linux, then Mac); tools/check_copies.py then confirms they agree.

WHAT CHANGES (the four kinds of mention):
  1. NAMES that are always the current version: `X.Y.Z_Linux`, `X.Y.Z_Mac`, `stress_X_Y_Z`,
     `test_X_Y_Z`. Replaced in every tracked text file except the history files below.
  2. FILES named for the version are renamed with `git mv`, and every mention inside them
     changes: the launcher `X.Y.Z_<OS>.py`, `tests/stress_X_Y_Z.py`, `tests/test_X_Y_Z.py`.
  3. BARE SPOTS: a plain "X.Y.Z" that is the current version, listed one by one in SPOTS
     (and PLATFORM_SPOTS, for text only one copy has): the README's "Version X.Y.Z.", a
     docstring, a test fixture. Each must match; if
     one no longer does, the tool stops before changing anything (the table is out of date).
  4. CHANGELOG.md gets a new, empty section above the current one. Older sections stay.

WHAT NEVER CHANGES (history): CHANGELOG.md's older sections, everything under updates/,
and a bare "(X.Y.Z)" that says when something was added. After the plan, the tool lists
the lines that still name the old version, so a person can look at each.

SAFETY: refuses to run on a tree with uncommitted changes (--allow-dirty overrides),
refuses unless the document checker passes first, edits through a temporary file and an
atomic replace, skips links, binary files and files over 5 MB, and never pushes or commits.
If anything fails after the first edit, every edit and rename is undone (--no-rollback
keeps the changes so a failure can be looked at). Standard library only.

Exit codes: 0 done (or dry run), 1 refused or failed, 2 bad arguments.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import stat
import subprocess  # nosec B404 - git, sh and this interpreter only; list arguments, never a shell
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VERSION_TEXT = re.compile(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}")
ENTRY_FILE = re.compile(r"([0-9]+\.[0-9]+\.[0-9]+)_(Linux|Mac)\.py")
MAX_FILE_BYTES = 5 * 1024 * 1024
CHECK_TIMEOUT = 180            # seconds for the document checker
GIT_TIMEOUT = 60

# --- the rules (data, so each one can be read, tested and changed on its own) ---------------
# In a template, @V@ stands for the version with dots (1.2.3) and @U@ with underscores (1_2_3).

# Never rewritten by name or spot rules (CHANGELOG gets its own new section instead).
HISTORY_FILES = frozenset({"CHANGELOG.md"})
HISTORY_PREFIXES = ("updates/",)
# Its history may name any release, so only the SPOTS line below changes.
NO_NAME_RULES = frozenset({"VERSIONING.md"})

# Kind 1: a mention that can only be the current version.
NAME_RULES: tuple[tuple[str, str], ...] = (
    ("the launcher's name", r"(?<![0-9.])@V@(?=_(?:Linux|Mac)\b)"),
    ("self-check and test file names", r"(?<![A-Za-z0-9])(?:stress|test)_@U@(?![0-9])"),
)

# Kind 2: a file with one of these names is renamed and rewritten entirely.
# The test pattern also takes a lowercase suffix (test_1_2_3_sync.py): kind 1 rewrites every
# mention of `test_1_2_3_sync`, so a file that kept its old name would no longer be found by the
# stress runner. Before 15.4.0 the suffix was missing here and three suites silently stopped running.
VERSION_NAMED_FILES: tuple[str, ...] = (r"@V@_(?:Linux|Mac)\.py", r"(?:stress|test)_@U@(?:_[a-z][a-z0-9_]*)?\.py")

# Kind 3: file -> templates for a bare current version. Each must match at least once.
SPOTS: dict[str, tuple[str, ...]] = {
    "README.md": (r"Version @V@\.",),
    "VERSIONING.md": (r"^The current release is[^\n]*",),
    "tests/compat_single_module.py": (r"makes the @V@ package", r"runs @V@'s main"),
    "tests/test_14_install.py": (r'f"@V@\{entry_suffix',),
    "tools/check_docs.py": (r'e\.g\. "@V@"',),
    "ytmusic_cli/__init__.py": (r"^@V@ — YouTube Music CLI", r"MODULE MAP \(@V@\)"),
}

# The same, for text that exists in only one platform's copy (each must match in that copy).
PLATFORM_SPOTS: dict[str, dict[str, tuple[str, ...]]] = {
    "Mac": {"ytmusic_cli/help_text.py": (r"program version @V@\)",)},
    "Linux": {},
}

NEW_SECTION = (
    "## CHANGES IN {new} (over {old}) — TODO: one line saying what this release is\n"
    "\n"
    "- TODO  List the changes here (NEW / CHG / SEC / FIX / HELP, as in the sections below), then delete this line.\n"
    "\n"
)


class BumpError(Exception):
    """A step failed in a way the person should read about (not a bug in this tool)."""


@dataclass
class Plan:
    """Everything the tool will do, worked out before anything is changed."""

    old: str
    new: str
    platform: str                                              # "Linux" or "Mac"
    texts: dict[str, str] = field(default_factory=dict)        # tracked text files, as they are now
    edits: dict[str, str] = field(default_factory=dict)        # path (current name) -> new text
    changes: dict[str, int] = field(default_factory=dict)      # path -> how many replacements
    renames: list[tuple[str, str]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)          # reasons to stop before changing anything
    left_alone: list[tuple[str, int, str]] = field(default_factory=list)   # (path, line number, text)


# --- small pure helpers ---------------------------------------------------------------------

def underscored(version: str) -> str:
    """1.2.3 -> 1_2_3, the form used in file names."""
    return version.replace(".", "_")


def version_key(version: str) -> tuple[int, ...]:
    """1.2.3 -> (1, 2, 3), so versions compare as numbers (1.2.10 is after 1.2.9)."""
    return tuple(int(part) for part in version.split("."))


def expand(template: str, old: str) -> re.Pattern[str]:
    """Turn a template into a regular expression for `old` (see the note above the rules)."""
    return re.compile(template.replace("@V@", re.escape(old)).replace("@U@", re.escape(underscored(old))), re.M)


def form_patterns(old: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
    """The two spellings of a version as whole numbers: 1.2.3 (not 1.2.30 or 1.2.3.1) and 1_2_3."""
    dotted = re.compile(r"(?<![0-9.])" + re.escape(old) + r"(?![0-9]|\.[0-9])")
    under = re.compile(r"(?<![0-9])" + re.escape(underscored(old)) + r"(?![0-9])")
    return dotted, under


def swap_forms(text: str, old: str, new: str) -> tuple[str, int]:
    """Replace both spellings of `old` in `text`; return the new text and how many were replaced."""
    dotted, under = form_patterns(old)
    text, first = dotted.subn(new, text)
    text, second = under.subn(underscored(new), text)
    return text, first + second


def swap_in_spans(text: str, pattern: re.Pattern[str], old: str, new: str) -> tuple[str, int]:
    """Replace the version only inside the parts of `text` that `pattern` matches."""
    count = 0

    def swap(match: re.Match[str]) -> str:
        nonlocal count
        replaced, made = swap_forms(match.group(0), old, new)
        count += made
        return replaced

    return pattern.sub(swap, text), count


def is_version_named(name: str, old: str) -> bool:
    """True for a file whose own name carries the current version (see VERSION_NAMED_FILES)."""
    return any(expand(template, old).fullmatch(name) for template in VERSION_NAMED_FILES)


def is_history(rel: str) -> bool:
    """True for files that record the past and are never rewritten."""
    return rel in HISTORY_FILES or rel.startswith(HISTORY_PREFIXES)


def with_new_changelog_section(text: str, old: str, new: str) -> str | None:
    """Put a new, empty section above the current version's section; None if that heading is missing."""
    heading = re.search(rf"^## CHANGES IN {re.escape(old)}\b", text, re.M)
    if heading is None:
        return None
    return text[: heading.start()] + NEW_SECTION.format(old=old, new=new) + text[heading.start():]


def read_text(path: Path) -> str | None:
    """The file as text, or None for a link, a non-file, a binary or oversize file."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
        return None
    data = path.read_bytes()
    if b"\0" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def write_atomic(path: Path, text: str) -> None:
    """Write `text` (as UTF-8, line endings untouched) so a reader sees the old file or the new one."""
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".bump-")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(text.encode("utf-8"))
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def run(root: Path, command: list[str], timeout: int = GIT_TIMEOUT) -> subprocess.CompletedProcess[str]:
    """Run a command in `root` (no shell); a command that cannot start is a BumpError."""
    try:
        return subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=timeout,  # nosec B603
                              check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BumpError(f"could not run {' '.join(command[:3])}: {exc}") from exc


def git(root: Path, *args: str) -> str:
    """Run git in `root` and return its output; a failure is a BumpError carrying git's message."""
    done = run(root, ["git", *args])
    if done.returncode != 0:
        raise BumpError(f"git {' '.join(args[:2])} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def check_docs(root: Path) -> list[str]:
    """Run the document checker; return its complaint lines (empty when it passes or is absent)."""
    script = root / "tools" / "check_docs.py"
    if not script.is_file():
        return []
    done = run(root, [sys.executable, "-I", str(script)], timeout=CHECK_TIMEOUT)
    if done.returncode == 0:
        return []
    lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
    return lines[:15] or [f"tools/check_docs.py exited with {done.returncode}"]


# --- the plan -------------------------------------------------------------------------------

def build_plan(root: Path, old: str, new: str, platform: str, tracked: list[str]) -> Plan:
    """Work out every edit and rename. Changes nothing on disk; problems stop the run."""
    plan = Plan(old=old, new=new, platform=platform)
    for rel in tracked:
        text = read_text(root / rel)
        if text is not None:
            plan.texts[rel] = text

    spots = {rel: list(templates) for rel, templates in SPOTS.items()}
    for rel, templates in PLATFORM_SPOTS.get(platform, {}).items():
        spots[rel] = spots.get(rel, []) + list(templates)
    spot_patterns = {rel: [expand(t, old) for t in templates] for rel, templates in spots.items()}
    name_patterns = [expand(template, old) for _label, template in NAME_RULES]

    for rel, patterns in spot_patterns.items():                  # kind 3 must still exist
        text = plan.texts.get(rel)
        if text is None:
            plan.problems.append(f"{rel}: listed in SPOTS but not a tracked text file")
            continue
        for pattern in patterns:
            if not pattern.search(text):
                plan.problems.append(f"{rel}: no match for {pattern.pattern!r} (update SPOTS in this tool)")

    for rel, text in plan.texts.items():
        if is_history(rel):
            continue
        updated, count = text, 0
        if is_version_named(Path(rel).name, old):                # kind 2: everything inside changes
            updated, count = swap_forms(updated, old, new)
        else:
            for pattern in spot_patterns.get(rel, []):           # kind 3
                updated, made = swap_in_spans(updated, pattern, old, new)
                count += made
            if rel not in NO_NAME_RULES:                          # kind 1
                for pattern in name_patterns:
                    updated, made = swap_in_spans(updated, pattern, old, new)
                    count += made
        if updated != text:
            plan.edits[rel] = updated
            plan.changes[rel] = count

    for rel in tracked:                                          # kind 2: the renames
        name = Path(rel).name
        if is_history(rel) or not is_version_named(name, old):
            continue
        target = str(Path(rel).with_name(swap_forms(name, old, new)[0]))
        if target in tracked or (root / target).exists():
            plan.problems.append(f"{target} already exists; cannot rename {rel} to it")
        else:
            plan.renames.append((rel, target))

    changelog = plan.texts.get("CHANGELOG.md")                   # kind 4
    section = with_new_changelog_section(changelog, old, new) if changelog is not None else None
    if section is None:
        plan.problems.append(f"CHANGELOG.md: no heading '## CHANGES IN {old}' to put the new section above")
    else:
        plan.edits["CHANGELOG.md"] = section
        plan.changes["CHANGELOG.md"] = 1

    dotted, under = form_patterns(old)                           # what still names the old version
    for rel, text in plan.texts.items():
        if is_history(rel):
            continue
        for number, line in enumerate(plan.edits.get(rel, text).splitlines(), 1):
            if dotted.search(line) or under.search(line):
                plan.left_alone.append((rel, number, line.strip()[:110]))
    return plan


def print_plan(plan: Plan, show_diff: bool) -> None:
    """Say what will change, and which lines are left as history."""
    print(f"bump_version: {plan.old} -> {plan.new} ({plan.platform})")
    renamed = dict(plan.renames)
    for rel in sorted(plan.edits):
        note = "new section" if rel == "CHANGELOG.md" else f"{plan.changes[rel]} change(s)"
        move = f" -> {renamed[rel]}" if rel in renamed else ""
        print(f"  edit    {rel}{move}  ({note})")
    for old_name, new_name in plan.renames:
        if old_name not in plan.edits:
            print(f"  rename  {old_name} -> {new_name}")
    if show_diff:
        for rel in sorted(plan.edits):
            diff = difflib.unified_diff(plan.texts[rel].splitlines(), plan.edits[rel].splitlines(),
                                        f"a/{rel}", f"b/{rel}", n=0, lineterm="")
            print("\n".join(diff))
    if plan.left_alone:
        print(f"Left as history ({len(plan.left_alone)} line(s) still name {plan.old}; look at each):")
        for rel, number, line in plan.left_alone[:25]:
            print(f"  {rel}:{number}: {line}")
        if len(plan.left_alone) > 25:
            print(f"  ... and {len(plan.left_alone) - 25} more")


# --- doing it, checking it, undoing it ------------------------------------------------------

def verify(root: Path, plan: Plan) -> list[str]:
    """Check the changed tree. Returns problems; an empty list means the bump is sound."""
    problems: list[str] = []
    renamed = dict(plan.renames)
    entry = f"{plan.new}_{plan.platform}.py"
    found = sorted(p.name for p in root.iterdir() if ENTRY_FILE.fullmatch(p.name))
    if found != [entry]:
        problems.append(f"expected exactly one entry file, {entry}; found {found}")
    for rel, text in plan.edits.items():                          # what is on disk is what was planned
        path = root / renamed.get(rel, rel)
        if read_text(path) != text:
            problems.append(f"{path.relative_to(root)} does not hold the planned text")
        elif path.suffix == ".py":
            try:
                compile(text, str(path), "exec")
            except SyntaxError as exc:
                problems.append(f"{path.relative_to(root)} no longer compiles: {exc}")
    launcher = root / "ytmusic"
    if "ytmusic" in plan.edits and run(root, ["sh", "-n", str(launcher)]).returncode != 0:
        problems.append("the ytmusic launcher no longer passes the shell syntax check")
    constants = read_text(root / "ytmusic_cli" / "constants.py")
    if constants is None:
        problems.append("ytmusic_cli/constants.py is missing or unreadable")
    else:
        match = re.search(r'^__version__ = "([^"]+)"', constants, re.M)
        want = f"{plan.new}_{plan.platform}"
        if match is None:
            problems.append("constants.py: could not read __version__")
        elif match.group(1) != want:
            problems.append(f"constants.py: __version__ is {match.group(1)!r}, expected {want!r}")
        # The entry file's name and the package's version are worked out from __version__, never typed again.
        if not re.search(r'^_ENTRY_NAME = f"\{__version__\}\.py"$', constants, re.M):
            problems.append('constants.py: _ENTRY_NAME is no longer f"{__version__}.py"')
    init_text = read_text(root / "ytmusic_cli" / "__init__.py")
    if init_text is None or re.search(r'^__version__\s*=', init_text, re.M):
        problems.append("ytmusic_cli/__init__.py must import __version__ from constants.py, not set its own")
    problems.extend(f"document checker: {line}" for line in check_docs(root))
    return problems


def rollback(root: Path, plan: Plan, edited: list[str], moved: list[tuple[str, str]]) -> list[str]:
    """Undo what was done, newest first. Returns anything that could not be undone."""
    failed: list[str] = []
    for old_name, new_name in reversed(moved):
        try:
            git(root, "mv", "--", new_name, old_name)
        except BumpError:
            try:
                os.replace(root / new_name, root / old_name)
            except OSError as exc:
                failed.append(f"could not move {new_name} back to {old_name}: {exc}")
    for rel in edited:
        try:
            write_atomic(root / rel, plan.texts[rel])
        except OSError as exc:
            failed.append(f"could not restore {rel}: {exc}")
    return failed


def apply_plan(root: Path, plan: Plan, keep_on_failure: bool) -> int:
    """Make the edits and renames, verify, and undo everything if verification fails."""
    edited: list[str] = []
    moved: list[tuple[str, str]] = []
    problems: list[str] = []
    try:
        for rel, text in plan.edits.items():
            write_atomic(root / rel, text)
            edited.append(rel)
        for old_name, new_name in plan.renames:
            git(root, "mv", "--", old_name, new_name)
            moved.append((old_name, new_name))
        problems = verify(root, plan)
    except (OSError, BumpError) as exc:
        problems = [str(exc)]
    except BaseException:                                         # Ctrl-C and anything unexpected
        if not keep_on_failure:
            rollback(root, plan, edited, moved)
        raise
    if not problems:
        return 0
    print("bump_version: the result did not pass its own checks:", file=sys.stderr)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    if keep_on_failure:
        print("The changes were kept (--no-rollback). Undo them with: git restore --staged --worktree .",
              file=sys.stderr)
        return 1
    leftovers = rollback(root, plan, edited, moved)
    if leftovers:
        print("Some changes could not be undone:", file=sys.stderr)
        for line in leftovers:
            print(f"  - {line}", file=sys.stderr)
        print("Look at `git status`; to put everything back: git restore --staged --worktree .", file=sys.stderr)
    else:
        print("Everything was put back as it was.", file=sys.stderr)
    return 1


# --- the command line -----------------------------------------------------------------------

def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Read the command line."""
    parser = argparse.ArgumentParser(
        description="Change the version name everywhere it is the current version (see the top of this file).")
    parser.add_argument("version", help="the new version, three numbers like 1.2.3")
    parser.add_argument("--dry-run", action="store_true", help="show the plan and change nothing")
    parser.add_argument("--diff", action="store_true", help="also show every changed line")
    parser.add_argument("--allow-dirty", action="store_true", help="run even with uncommitted changes")
    parser.add_argument("--allow-older", action="store_true", help="allow a version lower than the current one")
    parser.add_argument("--no-rollback", action="store_true", help="keep the changes when a check fails")
    parser.add_argument("--root", default=str(ROOT), help="the package folder (default: this tool's folder's parent)")
    return parser.parse_args(argv)


def refuse(message: str) -> int:
    """Print why the tool stopped, and return the failure exit code."""
    print(f"bump_version: {message}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Plan the bump, show it, and (unless --dry-run) do it. Called by: the command line."""
    args = parse_args(argv)
    new = args.version
    if not VERSION_TEXT.fullmatch(new):
        return refuse(f"{new!r} is not a version of three numbers, like 1.2.3")
    root = Path(args.root).resolve()
    try:
        entries = sorted(p.name for p in root.iterdir() if ENTRY_FILE.fullmatch(p.name))
        if len(entries) != 1:
            return refuse(f"expected exactly one entry file like 1.2.3_Linux.py in {root}; found {entries}")
        entry_match = ENTRY_FILE.fullmatch(entries[0])
        assert entry_match is not None                            # the list above only holds matches
        old, platform = entry_match.group(1), entry_match.group(2)
        if new == old:
            return refuse(f"{new} is already the current version")
        if version_key(new) < version_key(old) and not args.allow_older:
            return refuse(f"{new} is older than {old}; add --allow-older if that is what you want")
        top = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
        if top != root:
            return refuse(f"{root} is not the top folder of a git repository (that is {top})")
        dirty = git(root, "status", "--porcelain").splitlines()
        if dirty and not args.allow_dirty:
            shown = "\n".join(f"  {line}" for line in dirty[:10])
            return refuse(f"the folder has uncommitted changes; commit or stash them first:\n{shown}")
        baseline = check_docs(root)
        if baseline:
            return refuse("the document checker fails before any change; fix this first:\n"
                          + "\n".join(f"  {line}" for line in baseline))
        tracked = [name for name in git(root, "ls-files", "-z").split("\0") if name]
        plan = build_plan(root, old, new, platform, tracked)
    except BumpError as exc:
        return refuse(str(exc))
    if plan.problems:
        return refuse("stopped before changing anything:\n" + "\n".join(f"  - {p}" for p in plan.problems))
    print_plan(plan, args.diff)
    if args.dry_run:
        print("Nothing was changed (dry run).")
        return 0
    code = apply_plan(root, plan, args.no_rollback)
    if code == 0:
        print(f"Done. {len(plan.edits)} file(s) edited, {len(plan.renames)} renamed, checks passed.")
        print("Next: fill in the TODO in CHANGELOG.md, write updates/<version>-....md if the release needs a note,")
        print("then run the tests and commit. This tool never commits or pushes.")
    return code


if __name__ == "__main__":
    sys.exit(main())
