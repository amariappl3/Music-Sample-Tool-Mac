"""tests/test_14_bump.py: tools/bump_version.py, the tool that changes the version name.

Every check runs the tool on a throwaway git copy of this package, never on the real
folder, so it is safe to run on your own computer. Covers:
  1. the pure pieces: whole-number matching (1.2.30 is not 1.2.3), the new CHANGELOG section,
     which files count as version-named, and version ordering (1.2.10 is after 1.2.9);
  2. a dry run changes nothing and says so;
  3. refusals, each leaving the folder exactly as it was: a bad or equal or older version,
     uncommitted changes, a SPOTS rule that no longer matches, a rename target that exists,
     and a document checker that already fails;
  4. a real patch bump: files renamed, the code reports the new version, old CHANGELOG
     sections and updates/ untouched, history lines left alone, the document checker passes;
  5. a real major bump (the series names test_14_* are not renamed) and a second bump on the
     first one's result;
  6. links, binary files, file modes and Windows line endings survive;
  7. a failed check undoes everything (and --no-rollback keeps the changes);
  8. the bumped copy still runs: it reports its version, and the document tests pass there.

Run: python tests/test_14_bump.py   (prints PASS/FAIL per check; exit 1 on a failure)
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

PROJECT = Path(__file__).resolve().parent.parent
FAILURES: list[str] = []
ENV = dict(os.environ, GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="test@example.invalid",
           GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="test@example.invalid",
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def must(condition: object, message: object = "") -> None:
    """Fail loudly when `condition` is false. Unlike `assert`, this still runs under `python -O`.

    A security check written with `assert` is skipped when Python runs with -O and then
    passes without having checked anything; this one cannot be switched off.
    """
    if not condition:
        raise AssertionError(message)


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print PASS or FAIL for one check and remember failures for the exit code."""
    if ok:
        print(f"PASS {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}" + (f"  [{detail[:600]}]" if detail else ""))


def load_tool() -> ModuleType:
    """Import tools/bump_version.py as a module, without running it."""
    spec = importlib.util.spec_from_file_location("bump_version_under_test", PROJECT / "tools" / "bump_version.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load tools/bump_version.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git in a test folder with a fixed identity and no personal settings."""
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True, env=ENV, check=False)


def head(folder: Path) -> str:
    """The commit the folder is at."""
    return git(folder, "rev-parse", "HEAD").stdout.strip()


def porcelain(folder: Path) -> str:
    """Uncommitted changes, one per line (empty when the folder is clean)."""
    return git(folder, "status", "--porcelain").stdout


def commit_all(folder: Path, message: str) -> None:
    """Commit everything in the folder."""
    git(folder, "add", "-A")
    done = git(folder, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)
    if done.returncode != 0:
        raise RuntimeError(f"commit failed: {done.stderr}")


def bump(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the folder's own tools/bump_version.py with this interpreter."""
    return subprocess.run([sys.executable, "-I", "tools/bump_version.py", *args], cwd=folder,
                          capture_output=True, text=True, env=ENV, timeout=600, check=False)


def copy_of(source: Path, parent: Path, name: str) -> Path:
    """A full copy of a folder, git history included."""
    target = parent / name
    shutil.copytree(source, target, symlinks=True)
    return target


def replace_in(path: Path, old: str, new: str) -> None:
    """Edit a file in a test copy; fails loudly if the text is not there."""
    text = path.read_bytes().decode("utf-8")
    if old not in text:
        raise RuntimeError(f"{path.name}: {old!r} not found")
    path.write_bytes(text.replace(old, new).encode("utf-8"))


def make_base(parent: Path) -> Path:
    """A clean git copy of the package, committed once."""
    base = parent / "base"
    shutil.copytree(PROJECT, base, symlinks=True, ignore=shutil.ignore_patterns(
        ".git", ".venv", "__pycache__", "*.pyc", ".mypy_cache", ".ruff_cache", ".pytest_cache"))
    git(base, "init", "-q", "-b", "main")
    commit_all(base, "base")
    return base


def entry_of(folder: Path) -> tuple[str, str]:
    """(version, platform) from the folder's one entry file."""
    names = [p.name for p in folder.iterdir() if re.fullmatch(r"\d+\.\d+\.\d+_(Linux|Mac)\.py", p.name)]
    match = re.fullmatch(r"(\d+\.\d+\.\d+)_(Linux|Mac)\.py", names[0])
    must(len(names) == 1 and match is not None)
    return match.group(1), match.group(2)


def unchanged(folder: Path, before: str) -> bool:
    """True when the folder is clean and still at the commit it was at."""
    return porcelain(folder) == "" and head(folder) == before


def main() -> int:
    if git(PROJECT, "--version").returncode != 0:
        print("SKIP: git is not installed; these checks need it")
        return 0
    tool = load_tool()
    old, platform = entry_of(PROJECT)
    major, minor, patch = (int(part) for part in old.split("."))
    patch_version = f"{major}.{minor}.{patch + 1}"
    major_version = f"{major + 1}.0.0"
    under = old.replace(".", "_")

    # ---- 1. the pure pieces ----
    text, count = tool.swap_forms("a 1.2.3, 1.2.30, 1.2.3.1, 11.2.3, v1.2.3. and 1_2_3 and 1_2_30", "1.2.3", "9.9.9")
    check("1a whole numbers only: 1.2.3 and 1_2_3 change; 1.2.30, 1.2.3.1, 11.2.3 and 1_2_30 do not",
          text == "a 9.9.9, 1.2.30, 1.2.3.1, 11.2.3, v9.9.9. and 9_9_9 and 1_2_30" and count == 3, text)
    changelog = "intro\n\n## CHANGES IN 1.2.3 (over 1.2.2) - x\n\n- a\n\n## CHANGES IN 1.2.2 (over 1.2.1) - y\n"
    made = tool.with_new_changelog_section(changelog, "1.2.3", "1.2.4")
    check("1b the new section goes above the current one; older text is kept as it was",
          made is not None and made.index("CHANGES IN 1.2.4") < made.index("CHANGES IN 1.2.3")
          and made.endswith(changelog[changelog.index("## CHANGES IN 1.2.3"):]) and "TODO" in made, str(made))
    check("1c no section is made when the current heading is missing",
          tool.with_new_changelog_section("## CHANGES IN 9.9.9 (over 1)\n", "1.2.3", "1.2.4") is None)
    check("1d version-named files are the entry file and the stress/test files, and nothing else",
          tool.is_version_named("1.2.3_Linux.py", "1.2.3") and tool.is_version_named("1.2.3_Mac.py", "1.2.3")
          and tool.is_version_named("stress_1_2_3.py", "1.2.3") and tool.is_version_named("test_1_2_3.py", "1.2.3")
          and not tool.is_version_named("test_14_gui.py", "1.2.3") and not tool.is_version_named("1.2.30_Linux.py", "1.2.3")
          and not tool.is_version_named("README.md", "1.2.3"))
    check("1d2 a suffixed test file (test_1_2_3_sync.py) is renamed too, as its mentions are rewritten",
          tool.is_version_named("test_1_2_3_sync.py", "1.2.3") and tool.is_version_named("test_1_2_3_later.py", "1.2.3")
          and not tool.is_version_named("test_1_2_30_sync.py", "1.2.3") and not tool.is_version_named("test_1_2_3_X.py", "1.2.3")
          and not tool.is_version_named("test_1_2_3_.py", "1.2.3"))
    check("1e versions compare as numbers", tool.version_key("1.2.10") > tool.version_key("1.2.9")
          and tool.version_key("2.0.0") > tool.version_key("1.99.99"))
    check("1f updates/ and CHANGELOG.md are history; other files are not",
          tool.is_history("updates/x.md") and tool.is_history("CHANGELOG.md") and not tool.is_history("README.md"))

    scratch = Path(tempfile.mkdtemp(prefix="ytmusic-bump-test-"))
    try:
        base = make_base(scratch)
        # A history note like "(X)" in the ones a real release leaves in its tests, planted here so the checks below
        # do not depend on which release the package is at.
        with (base / "tests" / "test_14_gui.py").open("a", encoding="utf-8") as fixture:
            fixture.write(f"\n# fixture: an old history note ({old}) that a bump must leave alone\n")
        git(base, "add", "-A")
        git(base, "commit", "-q", "-m", "fixture: history note")
        base_head = head(base)
        original_updates = {p.name: p.read_bytes() for p in (base / "updates").iterdir()}
        original_changelog = (base / "CHANGELOG.md").read_text(encoding="utf-8")

        # ---- 2. a dry run changes nothing ----
        work = copy_of(base, scratch, "dry")
        done = bump(work, patch_version, "--dry-run")
        check("2a a dry run succeeds and says nothing was changed",
              done.returncode == 0 and "Nothing was changed" in done.stdout, done.stdout + done.stderr)
        check("2b a dry run leaves the folder exactly as it was", unchanged(work, base_head))
        check("2c the plan names the launcher rename and the history lines it leaves alone",
              f"{old}_{platform}.py -> {patch_version}_{platform}.py" in done.stdout and "Left as history" in done.stdout,
              done.stdout)
        shown = bump(work, patch_version, "--dry-run", "--diff")
        check("2d --diff shows changed lines", shown.returncode == 0 and f"Version {patch_version}." in shown.stdout and "+++ b/README.md" in shown.stdout,
              shown.stdout[-400:])

        # ---- 3. refusals: each leaves the folder as it was ----
        for label, args in (("the same version", [old]), ("an older version", [f"{major}.{minor}.{max(patch - 1, 0)}"]),
                            ("two numbers", [f"{major + 1}.0"]), ("a leading v", [f"v{patch_version}"]),
                            ("a trailing space", [patch_version + " "]), ("an injected command", [patch_version + ";ls"]),
                            ("four digits", ["1500.0.0"])):
            work = copy_of(base, scratch, "refuse")
            done = bump(work, *args)
            check(f"3a refuses {label}, changing nothing", done.returncode == 1 and unchanged(work, base_head),
                  f"exit {done.returncode} {done.stderr}")
            shutil.rmtree(work)
        work = copy_of(base, scratch, "dirty")
        (work / "README.md").write_text((work / "README.md").read_text(encoding="utf-8") + "\nedit\n", encoding="utf-8")
        before = porcelain(work)
        done = bump(work, patch_version)
        check("3b refuses a folder with uncommitted changes and does not touch it",
              done.returncode == 1 and "uncommitted" in done.stderr and porcelain(work) == before, done.stderr)
        shutil.rmtree(work)
        work = copy_of(base, scratch, "spot")
        replace_in(work / "README.md", f"Version {old}.", "Version one.")
        commit_all(work, "spot gone")
        spot_head = head(work)
        done = bump(work, patch_version)
        check("3c a SPOTS rule that no longer matches stops the run before any change",
              done.returncode == 1 and "README.md" in done.stderr and "SPOTS" in done.stderr
              and unchanged(work, spot_head), done.stderr)
        shutil.rmtree(work)
        work = copy_of(base, scratch, "target")
        (work / "tests" / f"test_{patch_version.replace('.', '_')}.py").write_text("x = 1\n", encoding="utf-8")
        commit_all(work, "target exists")
        target_head = head(work)
        done = bump(work, patch_version)
        check("3d refuses when a rename target already exists", done.returncode == 1 and "already exists" in done.stderr
              and unchanged(work, target_head), done.stderr)
        shutil.rmtree(work)
        work = copy_of(base, scratch, "baseline")
        replace_in(work / "README.md", f"Version {old}.", f"Version {old}. See `no_such_file.py`.")
        commit_all(work, "doc drift")
        drift_head = head(work)
        done = bump(work, patch_version)
        check("3e refuses when the document checker already fails",
              done.returncode == 1 and "document checker fails before" in done.stderr and unchanged(work, drift_head),
              done.stderr)
        shutil.rmtree(work)

        # ---- 4. a real patch bump ----
        work = copy_of(base, scratch, "patch")
        new_under = patch_version.replace(".", "_")
        done = bump(work, patch_version)
        check("4a a patch bump succeeds and its own checks pass", done.returncode == 0 and "checks passed" in done.stdout,
              done.stdout[-500:] + done.stderr)
        check("4b the launcher and the self-check and test files are renamed",
              (work / f"{patch_version}_{platform}.py").is_file() and not (work / f"{old}_{platform}.py").exists()
              and (work / "tests" / f"stress_{new_under}.py").is_file() and not (work / "tests" / f"stress_{under}.py").exists()
              and (work / "tests" / f"test_{new_under}.py").is_file() and not (work / "tests" / f"test_{under}.py").exists())
        constants = (work / "ytmusic_cli" / "constants.py").read_text(encoding="utf-8")
        check("4c the code reports the new version and entry file name",
              f'__version__ = "{patch_version}_{platform}"' in constants
              and '_ENTRY_NAME = f"{__version__}.py"' in constants
              and '__version__ = "' not in (work / "ytmusic_cli" / "__init__.py").read_text(encoding="utf-8"))
        launcher = (work / "ytmusic").read_text(encoding="utf-8")
        check("4d the launcher runs the renamed self-check", f"stress_{new_under}.py" in launcher
              and f"stress_{under}.py" not in launcher)
        new_changelog = (work / "CHANGELOG.md").read_text(encoding="utf-8")
        heading = f"## CHANGES IN {old}"
        check("4e CHANGELOG has a new section above the old ones, and every older line is unchanged",
              f"## CHANGES IN {patch_version} (over {old})" in new_changelog
              and new_changelog.endswith(original_changelog[original_changelog.index(heading):])
              and new_changelog.startswith(original_changelog[: original_changelog.index(heading)]))
        check("4f updates/ is untouched",
              {p.name: p.read_bytes() for p in (work / "updates").iterdir()} == original_updates)
        gui_test = (work / "tests" / "test_14_gui.py").read_text(encoding="utf-8")
        check("4g a history note like '(added in X)' keeps the old version", f"({old})" in gui_test)
        versioning = (work / "VERSIONING.md").read_text(encoding="utf-8").splitlines()
        original_versioning = (base / "VERSIONING.md").read_text(encoding="utf-8").splitlines()
        changed = [i for i, (a, b) in enumerate(zip(original_versioning, versioning)) if a != b]
        check("4h VERSIONING.md changes only the 'current release' line",
              len(changed) == 1 and versioning[changed[0]].startswith("The current release is")
              and len(versioning) == len(original_versioning), str(changed))
        checker = subprocess.run([sys.executable, "-I", "tools/check_docs.py"], cwd=work, capture_output=True,
                                 text=True, env=ENV, check=False)
        check("4i the document checker passes on the bumped copy", checker.returncode == 0, checker.stdout[-300:])
        check("4j the launcher keeps its executable bit", os.access(work / "ytmusic", os.X_OK) == os.access(base / "ytmusic", os.X_OK))
        baseline_version = subprocess.run([sys.executable, "-I", str(PROJECT / f"{old}_{platform}.py"), "--version"],
                                          capture_output=True, text=True, env=ENV, check=False)
        if baseline_version.returncode == 0:
            bumped = subprocess.run([sys.executable, "-I", str(work / f"{patch_version}_{platform}.py"), "--version"],
                                    capture_output=True, text=True, env=ENV, check=False)
            check("4k the bumped program reports the new version", f"{patch_version}_{platform}" in bumped.stdout,
                  bumped.stdout + bumped.stderr)
        else:
            print("SKIP 4k the program cannot start in this environment, so its version cannot be checked here")
        docs_tests = subprocess.run([sys.executable, "-I", "tests/test_14_docs.py"], cwd=work, capture_output=True,
                                    text=True, env=ENV, timeout=900, check=False)
        check("4l the document tests pass on the bumped copy", docs_tests.returncode == 0, docs_tests.stdout[-400:])
        if os.geteuid() != 0:
            version_tests = subprocess.run([sys.executable, "-I", f"tests/test_{new_under}.py"], cwd=work,
                                           capture_output=True, text=True, env=ENV, timeout=900, check=False)
            failed_after = sorted(line.strip() for line in version_tests.stdout.splitlines() if line.strip().startswith(("FAIL", "[FAIL]")))
            if version_tests.returncode != 0:
                # Some checks depend on where the copy lives (a folder under /tmp is world-writable). So
                # the bump is judged by whether it ADDS failures: run the same test on the unbumped copy.
                before = subprocess.run([sys.executable, "-I", f"tests/test_{under}.py"], cwd=base,
                                        capture_output=True, text=True, env=ENV, timeout=900, check=False)
                failed_before = sorted(line.strip() for line in before.stdout.splitlines() if line.strip().startswith(("FAIL", "[FAIL]")))
            else:
                failed_before = []
            check("4m the renamed version test fails nothing the unbumped copy passes",
                  version_tests.returncode == 0 or (bool(failed_after) and failed_after == failed_before),
                  version_tests.stdout[-400:])
        else:
            print("SKIP 4m the renamed version test refuses to run as root; run this file as your normal account")

        # ---- 5. a major bump, and a bump on a bump ----
        work2 = copy_of(base, scratch, "major")
        done = bump(work2, major_version)
        check("5a a major bump succeeds", done.returncode == 0, done.stdout[-400:] + done.stderr)
        check("5b the series names test_<major>_* are not renamed, only the version-named files",
              (work2 / "tests" / "test_14_gui.py").is_file() and (work2 / "tests" / "test_14_core.py").is_file()
              and (work2 / "tests" / f"test_{major_version.replace('.', '_')}.py").is_file())
        check("5c the README names the new version", f"Version {major_version}." in (work2 / "README.md").read_text(encoding="utf-8"))
        commit_all(work, "first bump")
        # The renamed test file and entry file are now the current ones; bump again from that result.
        second = f"{major}.{minor}.{patch + 2}"
        done = bump(work, second)
        check("5d a second bump on the first one's result succeeds", done.returncode == 0, done.stdout[-400:] + done.stderr)
        check("5e ... and only the newest version-named files are left",
              (work / f"{second}_{platform}.py").is_file() and not (work / f"{patch_version}_{platform}.py").exists()
              and (work / "tests" / f"test_{second.replace('.', '_')}.py").is_file())
        check("5f ... and both earlier CHANGELOG sections are kept",
              f"## CHANGES IN {patch_version} (over {old})" in (work / "CHANGELOG.md").read_text(encoding="utf-8")
              and f"## CHANGES IN {second} (over {patch_version})" in (work / "CHANGELOG.md").read_text(encoding="utf-8"))
        shutil.rmtree(work2)
        shutil.rmtree(work)

        # ---- 6. links, binary files, modes and line endings survive ----
        work = copy_of(base, scratch, "special")
        (work / "assets").mkdir(exist_ok=True)
        blob = b"\x00\x01" + f"{old}_{platform}".encode() + b"\xff\xfe"
        (work / "assets" / "blob.bin").write_bytes(blob)
        os.symlink("README.md", work / "readme-link.txt")
        readme = work / "README.md"
        readme.write_bytes(readme.read_bytes().replace(b"\n", b"\r\n"))
        commit_all(work, "special files")
        done = bump(work, patch_version)
        check("6a the bump succeeds with a binary file, a link and CRLF text present",
              done.returncode == 0, done.stdout[-300:] + done.stderr)
        check("6b a binary file is left byte for byte", (work / "assets" / "blob.bin").read_bytes() == blob)
        check("6c a link stays a link, pointing where it did", (work / "readme-link.txt").is_symlink()
              and os.readlink(work / "readme-link.txt") == "README.md")
        data = readme.read_bytes()
        check("6d a file with Windows line endings keeps them, and gets the new version",
              data.count(b"\r\n") == data.count(b"\n") and f"Version {patch_version}.".encode() in data)
        shutil.rmtree(work)

        # ---- 7. a failed check undoes everything ----
        work = copy_of(base, scratch, "rollback")
        replace_in(work / "ytmusic_cli" / "constants.py", f'__version__ = "{old}_{platform}"',
                   f'__version__ = ("{old}_{platform}")')
        commit_all(work, "version line in another shape")
        broken_head = head(work)
        done = bump(work, patch_version)
        check("7a when its own check fails, the tool exits 1 and says it put everything back",
              done.returncode == 1 and "put back" in done.stderr and "__version__" in done.stderr, done.stderr)
        check("7b ... and the folder is exactly as it was (no renames, no edits left)",
              unchanged(work, broken_head) and (work / f"{old}_{platform}.py").is_file()
              and not (work / f"{patch_version}_{platform}.py").exists())
        done = bump(work, patch_version, "--no-rollback")
        check("7c --no-rollback keeps the changes so the failure can be looked at",
              done.returncode == 1 and (work / f"{patch_version}_{platform}.py").is_file() and porcelain(work) != "",
              done.stderr)
        shutil.rmtree(work)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    if FAILURES:
        print(f"\n{len(FAILURES)} check(s) failed: " + ", ".join(FAILURES))
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
