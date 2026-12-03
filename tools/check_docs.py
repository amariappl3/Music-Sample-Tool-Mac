#!/usr/bin/env python3
"""Check that the guides and the help text still agree with the code (the drift checker).

Documentation goes stale quietly: a version number is bumped in one place,
a launcher name changes, a command is renamed, a minimum version moves.
Nothing fails when that happens, so this script looks for it. It checks:

  1. Version numbers: every "Version X", "program version X" and "X_Linux.py"
     or "X_Mac.py" in the guides and help text matches the launcher's own
     version (the entry file's name).
  2. Test and self-check file names mentioned in the docs exist.
  3. File names in backticks in README.md and QUICK START.md exist in the
     package (a name that a generating tool writes is accepted when that
     tool's source names it).
  4. Commands: every `./ytmusic COMMAND` in the guides and every
     `{prog} COMMAND` in the help text is a real top-level command.
  5. Install options: every option named in `python3 install.py --OPTION`
     exists in install.py.
  6. Minimum versions: the mpv minimum and the Python minimum written in the
     docs (including `python3.14 -m venv`, `uv python install 3.14`,
     `python@3.14`) equal the values in the code.
  7. Stale phrases: wording that was once correct and must not come back
     (an upgrade-by-hand command, an old file name, a refusal of newer Python).
  8. pyproject.toml: requires-python, ruff's target and mypy's Python name the
     one Python the lock file was built for, and every folder or file it
     lists exists.

It does not check every sentence. A new kind of drift needs a new check
here, and a test in tests/test_14_docs.py.

Run it from the package folder (or give the folder as an argument):

    python3 tools/check_docs.py [FOLDER]

Exit codes: 0 every check passes, 1 at least one problem, 2 bad arguments.
Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Set, Tuple

# Files whose text is checked. History files (CHANGELOG.md, updates/) are
# left out on purpose: they describe the past and keep old version numbers.
DOC_FILES: Tuple[str, ...] = (
    "README.md",
    "QUICK START.md",
    "VERSIONING.md",
    "ytmusic_cli/help_text.py",
    "install.py",
)
# History documents: they keep old version numbers on purpose. Only the sentence that
# names the current release is checked (see check_document).
HISTORY_DOCS: Tuple[str, ...] = ("VERSIONING.md",)
# The guides a reader follows word for word; file names in backticks are checked here.
READER_DOCS: Tuple[str, ...] = ("README.md", "QUICK START.md")
# Names in backticks that the reader chooses, or that a tool writes to a folder the reader picks.
READER_CHOSEN: Set[str] = {"out.txt"}
# Names that install.py writes into the user's home folder when it runs (never shipped in the
# package). The docs may name them in backticks; the checker accepts them on purpose.
GENERATED_NAMES: Set[str] = {"ytmusic-cli.desktop", "YouTube Music CLI.app"}
# Folders that a run creates; they are never part of the package.
SKIPPED_DIRS: Set[str] = {".venv", "__pycache__", ".git", ".ruff_cache", ".mypy_cache", ".pytest_cache"}

# Wording that was once right and must not come back: (pattern, why).
STALE_PHRASES: Tuple[Tuple[str, str], ...] = (
    (r"pip install -U\b", "upgrading a locked library by hand breaks the hash lock; use the lock tool"),
    (r"pip install --upgrade yt-dlp", "upgrading yt-dlp by hand breaks the hash lock; use the lock tool"),
    (r"requirements\.txt", "the lock file is requirements.lock"),
    (r"\b14\.4\.[34]\b", "an old version number"),
    (r"stress_14_4_4", "the old self-check file name"),
    (r"Python 3\.\d+ or newer", "only the Python the lock file was built for is accepted: say 'Python 3.14', not 'or newer'"),
    (r"(?i)upgrade pip", "the installer does not upgrade pip (an unchecked download would then enforce the hashes)"),
)

# Each check that found a problem is reported as (file, line, message).
Problem = Tuple[str, int, str]


@dataclass
class Facts:
    """Values read from the package, to compare the docs against."""

    root: Path
    version: str                       # the launcher's version, e.g. "15.1.1"
    entry_name: str                    # the entry file, e.g. "15.1.1_Linux.py"
    mpv_minimum: Tuple[int, int, int]  # install.py MIN_MPV
    mpv_constant: Tuple[int, int, int]  # constants.py _MIN_MPV_VERSION
    python_minimum: Tuple[int, int]    # install.py LOCK_PYTHON (the one Python the lock file was built for)
    commands: Set[str]                 # top-level `ytmusic` commands
    install_options: Set[str]          # options install.py accepts
    package_files: Set[str]            # relative paths of every file in the package
    package_names: Set[str]            # bare file names in the package
    source_text: str                   # all tools/*.py source, for generated names
    problems: List[Problem] = field(default_factory=list)


def read(path: Path) -> str:
    """Read a text file as UTF-8, or fail with the path in the message."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SystemExit(f"check_docs: cannot read {path}: {exc}")


def parse_triple(text: str) -> Tuple[int, ...]:
    """Turn "0.42" or "0.42.0" into a tuple of ints (no padding)."""
    return tuple(int(part) for part in text.split("."))


def line_of(text: str, position: int) -> int:
    """The 1-based line number of a character position in text."""
    return text.count("\n", 0, position) + 1


def load_facts(root: Path) -> Facts:
    """Read every value the docs are checked against. Fails if the package is incomplete."""
    entries = [p.name for p in root.iterdir()
               if re.fullmatch(r"\d+\.\d+\.\d+_(Linux|Mac)\.py", p.name)]
    if len(entries) != 1:
        raise SystemExit(f"check_docs: expected one entry file like 15.1.1_Linux.py, found {sorted(entries)}")
    entry_name = entries[0]
    version = entry_name.split("_", 1)[0]

    install_src = read(root / "install.py")
    constants_src = read(root / "ytmusic_cli" / "constants.py")
    cli_src = read(root / "ytmusic_cli" / "cli.py")

    mpv_code = re.search(r"^MIN_MPV = \((\d+), (\d+), (\d+)\)", install_src, re.M)
    mpv_const = re.search(r"^_MIN_MPV_VERSION = \((\d+), (\d+), (\d+)\)", constants_src, re.M)
    py_code = re.search(r"^LOCK_PYTHON = \((\d+), (\d+)\)", install_src, re.M)
    if not (mpv_code and mpv_const and py_code):
        raise SystemExit("check_docs: could not read MIN_MPV, _MIN_MPV_VERSION or LOCK_PYTHON")

    # Top-level commands: names given to add_parser(...) and to the lookup helper.
    # Only `sub.add_parser` is top level; `qsub` and `cksub` add the nested ones (queue add, cookies use...).
    commands = set(re.findall(r'\bsub\.add_parser\(\s*"([a-z][a-z-]*)"', cli_src))
    commands |= set(re.findall(r'_add_lookup_subparser\(\s*sub,\s*"([a-z][a-z-]*)"', cli_src))
    commands |= {"selfcheck"}  # not a cli.py command: the launcher (ytmusic) routes it
    if not {"search", "gui", "download"} <= commands:
        raise SystemExit("check_docs: could not read the command names from ytmusic_cli/cli.py")

    # Options: the quoted --names inside install.py's parse_args() function.
    args_body = re.search(r"def parse_args\(.*?(?=\ndef )", install_src, re.S)
    options = set(re.findall(r'"(--?[a-z][a-z-]*)"', args_body.group(0))) if args_body else set()

    files = [p for p in root.rglob("*") if p.is_file() and not _is_skipped(p, root)]
    package_files = {p.relative_to(root).as_posix() for p in files}
    package_names = {p.name for p in files}

    tool_sources = "\n".join(read(p) for p in sorted((root / "tools").glob("*.py")))

    return Facts(
        root=root,
        version=version,
        entry_name=entry_name,
        mpv_minimum=(int(mpv_code.group(1)), int(mpv_code.group(2)), int(mpv_code.group(3))),
        mpv_constant=(int(mpv_const.group(1)), int(mpv_const.group(2)), int(mpv_const.group(3))),
        python_minimum=(int(py_code.group(1)), int(py_code.group(2))),
        commands=commands,
        install_options=options,
        package_files=package_files,
        package_names=package_names,
        source_text=tool_sources,
    )


def _is_skipped(path: Path, root: Path) -> bool:
    """True when the path is inside a folder that a run creates (see SKIPPED_DIRS)."""
    return any(part in SKIPPED_DIRS for part in path.relative_to(root).parts)


def add(facts: Facts, name: str, text: str, pos: int, message: str) -> None:
    """Record one problem against a document, at the line where it was found."""
    facts.problems.append((name, line_of(text, pos), message))


def check_document(facts: Facts, name: str, text: str) -> int:
    """Run every check on one document. Returns how many checks were made."""
    checks = 0
    version = facts.version
    history = name in HISTORY_DOCS
    # For a history document, only the "current release" sentence is in scope.
    scope = (0, len(text))
    if history:
        current = re.search(r"The current release is.*?\.(?=\s)", text, re.S)
        scope = current.span() if current else (0, 0)

    def in_scope(match: "re.Match[str]") -> bool:
        return scope[0] <= match.start() < scope[1]

    # 1. Version numbers.
    for m in re.finditer(r"(?:program version|\bVersion) (\d+\.\d+\.\d+)\b", text):
        if not in_scope(m):
            continue
        checks += 1
        if m.group(1) != version:
            add(facts, name, text, m.start(1),
                f"version {m.group(1)} does not match the launcher's {version}")
    for m in re.finditer(r"\b(\d+\.\d+\.\d+)_(?:Linux|Mac)\b", text):
        if not in_scope(m):
            continue
        checks += 1
        if m.group(1) != version:
            add(facts, name, text, m.start(1),
                f"launcher name uses {m.group(1)}; the entry file is {facts.entry_name}")

    # 2. Test and self-check file names.
    for m in re.finditer(r"\b(?:stress|test)_14_[a-z0-9_]+\.py\b", text):
        checks += 1
        if f"tests/{m.group(0)}" not in facts.package_files:
            add(facts, name, text, m.start(), f"{m.group(0)} is not in tests/")
    for m in re.finditer(r"\bstress_(\d+)_(\d+)_(\d+)\.py\b", text):
        checks += 1
        stress_version = ".".join(m.groups())
        if stress_version != version:
            add(facts, name, text, m.start(),
                f"self-check file is for {stress_version}; the launcher is {version}")

    # 3. File names in backticks (reader docs only).
    if name in READER_DOCS:
        for m in re.finditer(r"`([^`\n]+)`", text):
            for word in m.group(1).split():
                # A file name: letters before a dot-and-letters extension (requirements.lock, mpv.conf).
                # Version numbers such as 0.42.0 do not match, because their extension starts with a digit.
                if not re.fullmatch(r"[\w./-]*\w\.[A-Za-z]\w{0,9}", word):
                    continue
                if word in READER_CHOSEN or word in GENERATED_NAMES:
                    continue
                checks += 1
                if word == facts.entry_name or re.fullmatch(r"\d+\.\d+\.\d+_(?:Linux|Mac)\.py", word):
                    if word != facts.entry_name:
                        add(facts, name, text, m.start(),
                            f"{word} is not the entry file ({facts.entry_name})")
                    continue
                if "/" in word:
                    found = word in facts.package_files
                else:
                    found = word in facts.package_names
                # A file a tool writes into a folder the reader picks: the tool's source names it.
                if not found and word not in facts.source_text:
                    add(facts, name, text, m.start(), f"{word} is not in the package")

    # 4. Commands.
    if name in READER_DOCS:
        for m in re.finditer(r"\./ytmusic ([a-z][a-z-]*)", text):
            checks += 1
            if m.group(1) not in facts.commands:
                add(facts, name, text, m.start(1), f"`./ytmusic {m.group(1)}` is not a command")
    if name == "ytmusic_cli/help_text.py":
        for m in re.finditer(r"\{prog\} ([a-z][a-z-]*)", text):
            checks += 1
            if m.group(1) not in facts.commands:
                add(facts, name, text, m.start(1), f"`{{prog}} {m.group(1)}` is not a command")

    # 5. Install options.
    for m in re.finditer(r"python3? install\.py\s+(--?[a-z][a-z-]*)", text):
        checks += 1
        if m.group(1) not in facts.install_options:
            add(facts, name, text, m.start(1), f"install.py has no option {m.group(1)}")

    # 6. Minimum versions.
    for m in re.finditer(r"mpv[^.]{0,80}?(\d+\.\d+(?:\.\d+)?)\s+or newer", text):
        checks += 1
        shown = tuple(int(x) for x in (m.group(1).split(".") + ["0"])[:3])
        if shown != facts.mpv_minimum:
            add(facts, name, text, m.start(1),
                f"mpv minimum {m.group(1)} does not match install.py ({'.'.join(map(str, facts.mpv_minimum))})")
    py_minor = facts.python_minimum[1]
    py_text = f"{facts.python_minimum[0]}.{py_minor}"
    for pattern, what in (
        (r"\bpython3\.(\d+)\s+-m\s+venv", "python3.N -m venv"),
        (r"\bpython3\.(\d+)-venv\b", "python3.N-venv"),
        (r"uv python install (\d+\.\d+)", "uv python install"),
        (r"python@(\d+\.\d+)", "python@"),
        (r"[Ii]nstall Python (\d+\.\d+)", "install Python"),
        (r"Python (\d+\.\d+)\s+or newer", "Python or newer"),
    ):
        for m in re.finditer(pattern, text):
            checks += 1
            said = m.group(1)
            wanted = py_text if "." in said else str(py_minor)
            if said != wanted:
                add(facts, name, text, m.start(1),
                    f"{what} says {said}; the minimum Python is {py_text}")

    # 7. Stale phrases (not in history documents, which quote old wording on purpose).
    for pattern, why in ([] if history else STALE_PHRASES):
        for m in re.finditer(pattern, text):
            checks += 1
            add(facts, name, text, m.start(), f"stale wording ({why}): {m.group(0)!r}")

    return checks


def check_workflows(root: Path) -> Tuple[int, List[Problem]]:
    """Check each GitHub workflow in .github/workflows (only the Mac copy has one; no folder: nothing to check).

    1. Every `uses:` names a full 40-character commit, not a tag a maintainer can move.
    2. No workflow starts on `pull_request_target` (it would give a fork's code the repository's token).
    3. Each workflow sets `permissions:` (otherwise the token gets the repository's wide default).
    4. A tests/<name>.py a workflow runs exists (it is renamed by tools/bump_version.py with each version).
    Called by: check_package().
    """
    checks = 0
    problems: List[Problem] = []
    folder = root / ".github" / "workflows"
    if not folder.is_dir():
        return 0, problems
    for path in sorted(folder.glob("*.y*ml")):
        name = path.relative_to(root).as_posix()
        text = read(path)
        for m in re.finditer(r"^\s*(?:-\s*)?uses:\s*(\S+)", text, re.M):
            checks += 1
            if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", m.group(1)):
                problems.append((name, line_of(text, m.start()),
                                 f"`uses: {m.group(1)}` is not pinned to a full commit (40 hex digits)"))
        checks += 1
        if re.search(r"^\s*pull_request_target\s*:", text, re.M):
            problems.append((name, 0, "uses pull_request_target, which gives a fork's code the repository's token"))
        checks += 1
        if not re.search(r"^permissions\s*:", text, re.M):
            problems.append((name, 0, "has no top-level `permissions:` (the token would get the wide default)"))
        for m in re.finditer(r"\btests/([\w.-]+\.py)\b", text):
            checks += 1
            if not (root / "tests" / m.group(1)).is_file():
                problems.append((name, line_of(text, m.start()), f"runs tests/{m.group(1)}, which does not exist"))
    return checks, problems


def check_pyproject(root: Path, facts: Facts) -> Tuple[int, List[Problem]]:
    """Check pyproject.toml against the Python the lock file was built for and against the folders on disk.

    1. `requires-python` is exactly that Python (`==3.14.*`): the lock file holds wheels for no other.
    2. ruff's `target-version` and mypy's `python_version` name it too.
    3. Every `extend-exclude` entry (ruff) and every `files` entry (mypy) exists, so a renamed or
       removed folder cannot leave a check silently looking at nothing.
    A missing pyproject.toml is one problem; so is one that cannot be read.
    Called by: check_package().
    """
    name = "pyproject.toml"
    path = root / name
    if not path.is_file():
        return 1, [(name, 0, "file is missing")]
    try:
        data = tomllib.loads(read(path))
    except tomllib.TOMLDecodeError as exc:
        return 1, [(name, 0, f"cannot be read as TOML: {exc}")]
    major, minor = facts.python_minimum
    checks = 0
    problems: List[Problem] = []

    def need(found: object, wanted: str, what: str) -> None:
        """Count one check; report `what` when `found` is not `wanted`."""
        nonlocal checks
        checks += 1
        if found != wanted:
            problems.append((name, 0, f"{what} is {found!r}; it must be {wanted!r} (the Python the lock file was built for)"))

    need(data.get("project", {}).get("requires-python"), f"=={major}.{minor}.*", "requires-python")
    need(data.get("tool", {}).get("ruff", {}).get("target-version"), f"py{major}{minor}", "[tool.ruff] target-version")
    need(data.get("tool", {}).get("mypy", {}).get("python_version"), f"{major}.{minor}", "[tool.mypy] python_version")
    listed = [("[tool.ruff] extend-exclude", entry) for entry in data.get("tool", {}).get("ruff", {}).get("extend-exclude", [])]
    listed += [("[tool.mypy] files", entry) for entry in data.get("tool", {}).get("mypy", {}).get("files", [])]
    for where, entry in listed:
        checks += 1
        if not (root / entry).exists():
            problems.append((name, 0, f"{where} lists {entry!r}, which does not exist"))
    return checks, problems


def check_package(root: Path) -> Tuple[int, List[Problem]]:
    """Check every document in DOC_FILES. Returns (checks made, problems)."""
    facts = load_facts(root)
    if facts.mpv_minimum != facts.mpv_constant:
        facts.problems.append(("install.py", 0,
                               f"MIN_MPV {facts.mpv_minimum} differs from constants.py "
                               f"_MIN_MPV_VERSION {facts.mpv_constant}"))
    total = 0
    for name in DOC_FILES:
        path = root / name
        if not path.is_file():
            facts.problems.append((name, 0, "file is missing"))
            continue
        total += check_document(facts, name, read(path))
    flow_checks, flow_problems = check_workflows(root)
    toml_checks, toml_problems = check_pyproject(root, facts)
    return total + flow_checks + toml_checks, facts.problems + flow_problems + toml_problems


def main(argv: List[str]) -> int:
    """Run the checks on the folder given (default: the folder this script lives in)."""
    if len(argv) > 2 or any(a in ("-h", "--help") for a in argv[1:]):
        print(__doc__.strip().splitlines()[0])
        print("usage: python3 tools/check_docs.py [FOLDER]")
        return 0 if len(argv) == 2 else 2
    root = Path(argv[1]).resolve() if len(argv) == 2 else Path(__file__).resolve().parent.parent
    if not root.is_dir():
        print(f"check_docs: not a folder: {root}", file=sys.stderr)
        return 2
    checks, problems = check_package(root)
    for file_name, line, message in problems:
        where = f"{file_name}:{line}" if line else file_name
        print(f"FAIL {where}: {message}")
    if problems:
        print(f"\n{len(problems)} problem(s) in {checks} checks. Fix the docs (or the code) and run again.")
        return 1
    print(f"all {checks} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
