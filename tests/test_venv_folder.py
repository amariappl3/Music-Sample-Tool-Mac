"""tests/test_venv_folder.py: the updater's exemption for a top-level venv/ folder stays safe.

The updater (ytmusic_cli/updates.py) checks the top-level venv/ folder itself but not what is inside
it, because a Python venv holds links by design. That is safe only while nothing runs a program from
venv/: the launcher and install.py use .venv only. This test checks that, statically (no imports that
run the program, nothing is started):
  1. VENV_FOLDERS in updates.py is exactly (".venv", "venv"), so no other name is exempt;
  2. the launcher (ytmusic) and install.py never name a path under venv/ (only .venv);
  3. no other module under ytmusic_cli/ runs a program from a path under venv/.
A line that is only a comment is not counted. Run: python3 tests/test_venv_folder.py (exit 1 on a FAIL).
"""
import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERN = re.compile(r"""(?<![.\w-])venv(?=[/"'])""")   # venv/ or "venv" , not .venv or my_venv
failed = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or not detail else f"  ({detail})"))
    if not ok:
        failed.append(name)


# Lines that name "venv" but do not run anything from a venv/ folder: the module name given to
# `python -m venv`, and the list of exempt folder names in updates.py.
NOT_A_PATH = re.compile(r'"-m",\s*"venv"|^VENV_FOLDERS\s*=')


def code_lines(path: Path):
    """(line number, text) of every line that is not only a comment and does not only name the venv module."""
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("#") or NOT_A_PATH.search(line.lstrip()):
            continue
        yield number, line


def main() -> int:
    tree = ast.parse((ROOT / "ytmusic_cli" / "updates.py").read_text(encoding="utf-8"))
    names = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "VENV_FOLDERS" for t in node.targets):
            names = ast.literal_eval(node.value)
    check("1. updates.VENV_FOLDERS is exactly ('.venv', 'venv')", names == (".venv", "venv"), str(names))

    for path in [ROOT / "ytmusic", ROOT / "install.py"]:
        hits = [f"{n}: {t.strip()}" for n, t in code_lines(path) if PATTERN.search(t)]
        check(f"2. {path.name} names no path under venv/ (only .venv)", not hits, "; ".join(hits[:3]))

    hits = []
    for path in sorted((ROOT / "ytmusic_cli").glob("*.py")):
        for n, t in code_lines(path):
            if PATTERN.search(t):
                hits.append(f"{path.name}:{n}")
    check("3. no module under ytmusic_cli/ runs a program from venv/", not hits, ", ".join(hits[:5]))

    print("ALL PASSED" if not failed else f"{len(failed)} FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
