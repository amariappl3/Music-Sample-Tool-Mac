"""tests/test_project_index.py: tools/project_index.py, the search tool and code map. No network.

Covers:
  1. the word splitter: snake_case and CamelCase are split, plurals folded, stopwords dropped;
  2. the real package: every Python file is cut into pieces, a known function is found by
     `def`, by `search` (first among the results) and by `show`, and `refs` finds its caller;
  3. docs/CODEMAP.md is up to date (`map --check`), so the map a reader opens is the code's;
  4. the 'Called by' audit on a small made-up package: a caller that is missing from the line
     and a listed function that no longer calls are both found, a name that only appears in a
     string is not a call, and --fix rewrites the line (and leaves a line with prose alone);
  5. the Word reader returns [] for a file that is not a Word file;
  6. the Claude Code hook (.claude/hooks/project_index_hook.py): the rules at session start, one search
     reminder per session, a stale-map warning after a .py edit (and none when the map is current), a
     warning (never a block) before a git commit that would not be signed, and quiet exit 0 on bad input.

Run: python tests/test_project_index.py   (prints PASS/FAIL per check; exit 1 on a failure)
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType

PROJECT = Path(__file__).resolve().parent.parent
TOOL = PROJECT / "tools" / "project_index.py"
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print PASS or FAIL for one check and remember failures for the exit code."""
    if ok:
        print(f"PASS {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL {name}" + (f"  [{detail[:600]}]" if detail else ""))


def load_tool() -> ModuleType:
    """Import tools/project_index.py as a module, without running main()."""
    spec = importlib.util.spec_from_file_location("project_index", TOOL)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load tools/project_index.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["project_index"] = module      # dataclasses look the module up by name
    spec.loader.exec_module(module)
    return module


def run(*args: str, root: Path = PROJECT) -> subprocess.CompletedProcess:
    """Run the tool with this interpreter on root."""
    return subprocess.run([sys.executable, "-I", str(TOOL), "--root", str(root), *args],
                          capture_output=True, text=True, timeout=120, check=False)


SMALL_PACKAGE = {
    "ytmusic_cli/__init__.py": '"""A made-up package for the audit."""\n',
    "ytmusic_cli/alpha.py": '''"""alpha: the function being called."""


def target_function():
    """Do the job.

    Called by: old_caller(), first_caller().
    """
    return 1


def prose_target():
    """Another job.

    Called by: first_caller(), when the window starts.
    """
    return 2
''',
    "ytmusic_cli/beta.py": '''"""beta: who calls it."""
from .alpha import prose_target, target_function


def first_caller():
    """Calls both."""
    return target_function() + prose_target()


def second_caller():
    """Calls target_function too, but its 'Called by' line does not say so."""
    return target_function()


def old_caller():
    """Used to call target_function; now only names it in a trace label."""
    return "target_function"


def third_caller():
    """Calls prose_target, which the prose line does not name."""
    return prose_target()
''',
}


def main() -> int:
    """Run every check; return the exit code."""
    tool = load_tool()

    # 1. words
    got = tool.words("apply_update MainWindow the playlists entries")
    check("1a snake_case is split and kept whole", {"apply", "update", "apply_update"} <= set(got), str(got))
    check("1b CamelCase is split", {"main", "window"} <= set(got), str(got))
    check("1c plurals folded, stopwords dropped", "playlist" in got and "entry" in got and "the" not in got,
          str(got))

    # 2. the real package
    index = tool.build_index(PROJECT)
    py_files = {p.path for p in index.pieces if p.path.endswith(".py")}
    check("2a every package module is indexed", {"ytmusic_cli/updates.py", "ytmusic_gui/main_window.py",
                                                 "install.py", "tools/project_index.py"} <= py_files)
    found = run("def", "_cmd_update")
    check("2b def finds a function with its file and lines",
          found.returncode == 0 and "ytmusic_cli/commands_update.py:" in found.stdout, found.stdout + found.stderr)
    found = run("search", "install the commit check found", "-n", "3", "--in", "ytmusic_cli/*")
    first = found.stdout.splitlines()[0] if found.stdout else ""
    check("2c search ranks the right function first", "apply_update" in first, found.stdout)
    found = run("refs", "apply_update")
    check("2d refs finds a caller", "ytmusic_cli/commands_update.py" in found.stdout, found.stdout)
    found = run("show", "ytmusic_cli/updates.py:apply_update")
    check("2e show prints the function with line numbers", found.returncode == 0 and "def apply_update" in found.stdout,
          found.stdout[:300])
    found = run("show", "ytmusic_cli/updates.py:999999")
    check("2f show says when nothing is there", found.returncode == 1, found.stdout)

    # 3. the map
    found = run("map", "--check")
    check("3 docs/CODEMAP.md is up to date (else run: python3 tools/project_index.py map)",
          found.returncode == 0, found.stdout + found.stderr)

    # 4. the audit, on a made-up package (not a git checkout: the tool lists the folder)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in SMALL_PACKAGE.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text, encoding="utf-8")
        found = run("callers", root=root)
        out = found.stdout
        check("4a a missing caller is found", "target_function: missing second_caller()" in out, out)
        check("4b a listed non-caller is found (a name in a string is not a call)",
              "target_function: not a caller old_caller()" in out, out)
        check("4c a prose line is still checked", "prose_target: missing third_caller()" in out, out)
        found = run("callers", "--fix", root=root)
        text = (root / "ytmusic_cli/alpha.py").read_text(encoding="utf-8")
        check("4d --fix rewrites a plain list", "Called by: first_caller(), beta.second_caller()." in text, text)
        check("4e --fix leaves prose for a person",
              "Called by: first_caller(), when the window starts." in text and "prose_target" in found.stdout,
              found.stdout)
        found = run("callers", root=root)
        check("4f after --fix only the prose line is reported", found.stdout.count("missing") == 1
              and "not a caller" not in found.stdout, found.stdout)

    # 5. a damaged Word file
    with tempfile.TemporaryDirectory() as tmp:
        fake = Path(tmp) / "guide.docx"
        fake.write_bytes(b"not a zip file")
        check("5 a file that is not a Word file gives no paragraphs", tool.docx_paragraphs(fake) == [])

    # 6. the Claude Code hook
    hook = PROJECT / ".claude" / "hooks" / "project_index_hook.py"
    settings = json.loads((PROJECT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    named = {event: json.dumps(entries) for event, entries in settings.get("hooks", {}).items()}
    check("6a settings.json runs the hook at SessionStart, before Grep/Glob and after edits",
          all("project_index_hook.py" in named.get(e, "") for e in ("SessionStart", "PreToolUse", "PostToolUse"))
          and "Grep|Glob" in named["PreToolUse"] and "Edit|Write|MultiEdit" in named["PostToolUse"], str(named)[:300])

    def call_hook(event: dict, root: Path = PROJECT) -> subprocess.CompletedProcess:
        """Run the hook as Claude Code does: the event on stdin, the project folder in CLAUDE_PROJECT_DIR."""
        return subprocess.run([sys.executable, "-I", str(hook)], input=json.dumps(event), capture_output=True,
                              text=True, timeout=120, check=False, env=dict(os.environ, CLAUDE_PROJECT_DIR=str(root)))

    def deny_reason(done: subprocess.CompletedProcess) -> str:
        """The permissionDecisionReason when the hook denied the call, or ""."""
        try:
            out = json.loads(done.stdout)["hookSpecificOutput"] if done.stdout.strip() else {}
        except (ValueError, KeyError):
            return ""
        return out.get("permissionDecisionReason", "") if out.get("permissionDecision") == "deny" else ""

    def context(done: subprocess.CompletedProcess) -> str:
        """The additionalContext the hook answered, or ""."""
        try:
            return json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"] if done.stdout.strip() else ""
        except (ValueError, KeyError):
            return "<not JSON: " + done.stdout[:100] + ">"

    done = call_hook({"hook_event_name": "SessionStart"})
    check("6b session start gives the index rules", done.returncode == 0 and "project_index.py search" in context(done)
          and "map --check" in context(done), done.stdout[:300])
    session = f"test-{os.getpid()}"
    first = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Grep", "session_id": session})
    second = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Grep", "session_id": session})
    check("6c a search gets one reminder per session", "project_index.py search" in context(first)
          and context(second) == "", first.stdout + " | " + second.stdout)
    done = call_hook({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                      "tool_input": {"file_path": str(PROJECT / "ytmusic_cli" / "models.py")}})
    check("6d no warning while docs/CODEMAP.md is current", done.returncode == 0 and context(done) == "", done.stdout)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "tools").mkdir()
        shutil.copy(TOOL, root / "tools" / "project_index.py")
        (root / "ytmusic_cli").mkdir()
        (root / "ytmusic_cli" / "new.py").write_text('"""new."""\n\n\ndef added():\n    """New."""\n', encoding="utf-8")
        done = call_hook({"hook_event_name": "PostToolUse", "tool_name": "Write",
                          "tool_input": {"file_path": str(root / "ytmusic_cli" / "new.py")}}, root)
        check("6e a .py edit that makes the map stale says to run map", "project_index.py map" in context(done),
              done.stdout + done.stderr)
    commit = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "git commit --no-gpg-sign -m x"}})
    check("6g a commit that turns signing off is denied with the reason",
          commit.returncode == 0 and "turns signing off" in deny_reason(commit), commit.stdout)
    status = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                        "tool_input": {"command": "git status"}})
    check("6h other commands get no signing warning", status.returncode == 0 and "signed" not in context(status),
          status.stdout)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        subprocess.run(["git", "init", "-q", str(root)], check=False, capture_output=True)
        subprocess.run(["git", "-C", str(root), "config", "commit.gpgsign", "true"], check=False)
        subprocess.run(["git", "-C", str(root), "config", "user.signingkey", "ABCD1234EF567890"], check=False)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "1+test@users.noreply.github.com"], check=False)
        keyid = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                           "tool_input": {"command": "git commit -m x"}}, root)
        check("6i a GPG key ID counts as a set key (no key-file warning)",
              keyid.returncode == 0 and context(keyid) == "", keyid.stdout)
        grep = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                          "tool_input": {"command": "git -C . log --grep=commit"}}, root)
        check("6j git log --grep=commit is not a commit", grep.returncode == 0 and context(grep) == "", grep.stdout)
        for label, cmd in (("6l squash merge with gh is denied", "gh pr merge 9 --squash"),
                           ("6m squash merge through gh api is denied", "gh api -X PUT repos/o/r/pulls/9/merge -f merge_method=squash")):
            sq = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}}, root)
            check(label, sq.returncode == 0 and "Squash merges are refused" in deny_reason(sq), sq.stdout)
        merge = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                           "tool_input": {"command": "gh pr merge 9 --merge"}}, root)
        check("6n a merge commit is not refused as a squash", merge.returncode == 0 and deny_reason(merge) == "",
              merge.stdout)
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "victim"
        target.write_text("keep", encoding="utf-8")
        session = f"link{os.getpid()}"
        marker = Path(tempfile.gettempdir()) / f"ytmusic-index-reminded-{os.getuid()}-{session}"
        marker.symlink_to(target)
        try:
            planted = call_hook({"hook_event_name": "PreToolUse", "tool_name": "Grep", "session_id": session})
            check("6k a symlink planted at the marker is not followed or written",
                  planted.returncode == 0 and context(planted) == "" and target.read_text(encoding="utf-8") == "keep",
                  planted.stdout)
        finally:
            marker.unlink(missing_ok=True)
    done = subprocess.run([sys.executable, "-I", str(hook)], input="not json", capture_output=True, text=True,
                          timeout=60, check=False)
    check("6f bad input: nothing printed, exit 0", done.returncode == 0 and not done.stdout, done.stdout)

    print(f"\n{'ALL PASSED' if not FAILURES else str(len(FAILURES)) + ' FAILED'}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
