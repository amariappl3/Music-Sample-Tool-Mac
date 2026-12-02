"""tests/test_14_docs.py: the drift checker (tools/check_docs.py). No network.

The checker compares the guides and the help text with the code. These checks
guard against the checker itself going blind:
  1. the real package passes every check, through the module and the command line;
  2. the command names the checker reads from cli.py equal the parser's real names;
  3. a wrong version number, a wrong launcher name and a wrong minimum are reported;
  4. a `./ytmusic` command that does not exist is reported;
  5. a file name in backticks that is not in the package is reported;
  6. an install.py option that does not exist is reported;
  7. a wrong Python version in a venv command is reported;
  8. a stale phrase (an upgrade-by-hand command, a refused Python) is reported;
  8e. pyproject.toml naming another Python, or listing a folder that is gone, is reported;
  9. a history document keeps its old version numbers without a report;
 10. the command line exits 2 for a folder that does not exist.

The checks change nothing: they read the package and test edited copies of its
text in memory. Nothing is installed and no file is written.

Run: python tests/test_14_docs.py   (prints PASS/FAIL; exit 1 on a failure)
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import List, Tuple

PROJECT = Path(__file__).resolve().parent.parent
FAILURES: List[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print PASS or FAIL for one check and remember failures for the exit code."""
    if ok:
        print(f"PASS {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}" + (f"  [{detail}]" if detail else ""))


def load_checker() -> ModuleType:
    """Import tools/check_docs.py as a module, without running main()."""
    spec = importlib.util.spec_from_file_location("check_docs_under_test", PROJECT / "tools" / "check_docs.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load tools/check_docs.py")
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up in sys.modules while it is being built.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def problems_for(checker: ModuleType, facts, name: str, text: str) -> List[Tuple[str, int, str]]:
    """Run one document's checks on edited text, with a clean problem list."""
    facts.problems.clear()
    checker.check_document(facts, name, text)
    return list(facts.problems)


def replaced(label: str, text: str, old: str, new: str) -> str:
    """Edit a copy of a document for one test. A missing text is a failed test, not a silent pass."""
    if old not in text:
        check(f"{label} (test setup: the text to change is not in the document)", False, repr(old[:50]))
        return text
    return text.replace(old, new, 1)


def mentions(problems: List[Tuple[str, int, str]], fragment: str) -> bool:
    """True when one of the problems contains the fragment."""
    return any(fragment in message for _, _, message in problems)


def main() -> int:
    checker = load_checker()
    facts = checker.load_facts(PROJECT)
    quick = (PROJECT / "QUICK START.md").read_text(encoding="utf-8")
    readme = (PROJECT / "README.md").read_text(encoding="utf-8")
    versioning = (PROJECT / "VERSIONING.md").read_text(encoding="utf-8")

    # 1. The real package passes, in the module and on the command line.
    total, problems = checker.check_package(PROJECT)
    check("1a the package passes every documentation check", not problems,
          "; ".join(f"{f}:{n}: {m}" for f, n, m in problems[:3]))
    check("1b the checker made many checks", total >= 150, f"only {total} checks")
    cli = subprocess.run([sys.executable, str(PROJECT / "tools" / "check_docs.py"), str(PROJECT)],
                         capture_output=True, text=True)
    check("1c the command line exits 0 on the package", cli.returncode == 0,
          cli.stdout[-200:] + cli.stderr[-200:])

    # 2. The command names the checker reads from cli.py are the parser's real names.
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from ytmusic_cli import cli; p = cli._build_parser(); "
            "print(' '.join(sorted(next(a.choices for a in p._actions "
            "if isinstance(a.choices, dict)))))")
    real = subprocess.run([sys.executable, "-c", code, str(PROJECT)], capture_output=True, text=True)
    if real.returncode != 0:
        check("2 the parser can be read (needs the .venv's libraries)", False, real.stderr.strip()[-200:])
    else:
        real_names = set(real.stdout.split())
        static = facts.commands - {"selfcheck"}  # the launcher's own command, not in cli.py
        check("2 the command names match the parser", static == real_names,
              f"only in checker: {sorted(static - real_names)}; only in parser: {sorted(real_names - static)}")

    # 3. Wrong version, launcher name and minimum are reported.
    bad = replaced("3a", readme, f"Version {facts.version}", "Version 14.4.1")
    check("3a a wrong version in the README is reported",
          mentions(problems_for(checker, facts, "README.md", bad), "does not match the launcher"))
    bad = replaced("3b", quick, facts.entry_name, facts.entry_name[:-3] + ".txt")
    check("3b a wrong launcher name is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "is not in the package"))
    bad = replaced("3c", quick, "mpv, version 0.42.0 or newer", "mpv, version 0.41.0 or newer")
    check("3c a wrong mpv minimum is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "mpv minimum 0.41.0"))

    # 4. A command that does not exist.
    bad = replaced("4", quick, "./ytmusic search", "./ytmusic serach")
    check("4 an unknown ./ytmusic command is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "`./ytmusic serach` is not a command"))

    # 5. A file name in backticks that is not in the package.
    lock_ref = re.search(r"`(requirements[\w.-]*\.lock)`", quick)
    bad = replaced("5", quick, f"`{lock_ref.group(1) if lock_ref else 'none'}`",
                   f"`{lock_ref.group(1) if lock_ref else 'none'}d`")
    check("5 a missing file name in backticks is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "is not in the package"))

    # 6. An install.py option that does not exist.
    bad = replaced("6", readme, "python3 install.py", "python3 install.py --forse")
    check("6 an unknown install.py option is reported",
          mentions(problems_for(checker, facts, "README.md", bad), "install.py has no option --forse"))

    # 7. A venv command for the wrong Python version.
    bad = replaced("7", quick, "python3.14 -m venv .venv", "python3.13 -m venv .venv")
    check("7 a wrong Python version in a venv command is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "the minimum Python is 3.14"))

    # 8. Stale phrases.
    bad = readme + "\nTo upgrade, run `pip install -U yt-dlp`.\n"
    check("8a an upgrade-by-hand command is reported",
          mentions(problems_for(checker, facts, "README.md", bad), "stale wording"))
    bad = replaced("8b", quick, "**Python 3.14.**", "**Python 3.14 or newer.**")
    check("8b 'or newer' after the Python version is reported (only the locked version is accepted)",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "only the Python the lock file was built for"))
    bad = replaced("8c", quick, "5. installs", "5. upgrade pip, then installs")
    check("8c an installer step that upgrades pip is reported",
          mentions(problems_for(checker, facts, "QUICK START.md", bad), "does not upgrade pip"))

    # 8d. GitHub workflows (only the Mac copy has one; the check is the same code in both).
    import tempfile
    with tempfile.TemporaryDirectory(prefix="ytm-flow-") as scratch:
        flow_root = Path(scratch)
        (flow_root / ".github" / "workflows").mkdir(parents=True)
        (flow_root / "tests").mkdir()
        (flow_root / "tests" / "stress_1_0_0.py").write_text("", encoding="utf-8")
        flow = flow_root / ".github" / "workflows" / "x.yml"
        good = ("on: [push]\npermissions:\n  contents: read\njobs:\n  j:\n    steps:\n"
                "      - uses: actions/checkout@" + "a" * 40 + "  # v1\n      - run: python tests/stress_1_0_0.py\n")
        flow.write_text(good, encoding="utf-8")
        n, found = checker.check_workflows(flow_root)
        check("8d a workflow pinned to commits, with permissions, running a real test file is accepted",
              n >= 4 and not found, str(found))
        for label, text, needle in (
                ("a tag instead of a commit", good.replace("a" * 40, "v4"), "not pinned"),
                ("pull_request_target", good.replace("on: [push]", "on:\n  pull_request_target:"), "pull_request_target"),
                ("no permissions", good.replace("permissions:\n  contents: read\n", ""), "permissions"),
                ("a test file that is gone", good.replace("stress_1_0_0", "stress_9_9_9"), "does not exist")):
            flow.write_text(text, encoding="utf-8")
            _, found = checker.check_workflows(flow_root)
            check(f"8d a workflow with {label} is reported", any(needle in m for _, _, m in found), str(found))
    check("8d a tree with no workflow folder has nothing to check", checker.check_workflows(PROJECT / "ytmusic_gui")[0] == 0)

    # 8e. pyproject.toml names the same Python as the lock file, and lists only folders that exist.
    check_pyproject = getattr(checker, "check_pyproject", None)
    check("8e the checker has a pyproject rule", check_pyproject is not None)
    if check_pyproject is not None:
        with tempfile.TemporaryDirectory(prefix="ytm-toml-") as scratch:
            toml_root = Path(scratch)
            for folder in ("ytmusic_cli", "ytmusic_gui", "tools", "tests"):
                (toml_root / folder).mkdir()
            (toml_root / facts.entry_name).write_text("", encoding="utf-8")
            good = ('[project]\nname = "ytmusic"\nrequires-python = "==3.14.*"\ndynamic = ["version"]\n\n'
                    '[tool.ruff]\ntarget-version = "py314"\nextend-exclude = ["tests"]\n\n'
                    '[tool.mypy]\npython_version = "3.14"\n'
                    f'files = ["ytmusic_cli", "{facts.entry_name}"]\n')
            toml = toml_root / "pyproject.toml"
            toml.write_text(good, encoding="utf-8")
            n, found = check_pyproject(toml_root, facts)
            check("8e a pyproject that names Python 3.14 and only real folders is accepted",
                  n >= 5 and not found, str(found))
            for label, text, needle in (
                    ("no requires-python", good.replace('requires-python = "==3.14.*"\n', ""), "requires-python"),
                    ("an open-ended requires-python", good.replace("==3.14.*", ">=3.14"), "requires-python"),
                    ("another ruff target", good.replace("py314", "py313"), "target-version"),
                    ("another mypy Python", good.replace('"3.14"', '"3.13"'), "python_version"),
                    ("an excluded folder that is gone", good.replace('["tests"]', '["OldFolder"]'), "does not exist"),
                    ("a checked file that is gone", good.replace(facts.entry_name, "9.9.9_Linux.py"), "does not exist")):
                toml.write_text(text, encoding="utf-8")
                _, found = check_pyproject(toml_root, facts)
                check(f"8e a pyproject with {label} is reported", any(needle in m for _, _, m in found), str(found))
            toml.write_text("not = [valid", encoding="utf-8")
            _, found = check_pyproject(toml_root, facts)
            check("8e a pyproject that cannot be read is reported", any("cannot be read" in m for _, _, m in found), str(found))

    # 9. A history document keeps its old version numbers without a report.
    bad = versioning + "\nThe 14.4.4 release was the first with a Mac name.\n"
    check("9 history text with old version numbers is not reported",
          not problems_for(checker, facts, "VERSIONING.md", bad))

    # 10. The command line refuses a folder that does not exist.
    missing = subprocess.run([sys.executable, str(PROJECT / "tools" / "check_docs.py"),
                              str(PROJECT / "no-such-folder")], capture_output=True, text=True)
    check("10 a missing folder exits 2", missing.returncode == 2, f"exit {missing.returncode}")

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: " + ", ".join(FAILURES))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
