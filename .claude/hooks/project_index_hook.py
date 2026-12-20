#!/usr/bin/env python3
"""Claude Code hook: use the project index first, and keep it current (see .claude/settings.json).

Claude Code runs this with the event as JSON on stdin and reads JSON from stdout:

  SessionStart       adds the index rules to the session, so every session starts from them.
  PreToolUse         (Grep, Glob) reminds, once per session, to ask the index before searching by hand.
  PostToolUse        (Edit, Write, MultiEdit on a .py file) runs `project_index.py map --check` and,
                     when docs/CODEMAP.md is out of date, says to run `map` (and `callers`).
  PreToolUse (Bash)  before `git commit`, warns when commits would not be signed (see commit_signing_warning()).

It never blocks a tool and never changes a file: a hook that fails prints nothing and exits 0.
Standard library only, the same file in the Linux and Mac copies.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parent.parent.parent)
TOOL = ROOT / "tools" / "project_index.py"

RULES = """Project index rules for this repository (tools/project_index.py, docs/CODEMAP.md):
- Before searching the codebase (grep, find, reading files line by line), ask the index first:
    python3 tools/project_index.py search "words about it" [--in 'ytmusic_gui/*']
    python3 tools/project_index.py def NAME | refs NAME | show FILE:NAME | outline FILE
  or read docs/CODEMAP.md. Search by hand only when the index does not answer.
- Before a planned change: use def, refs and show to find everything it touches (callers, 'Called by' lines).
- During and after the change: keep 'Called by' lines true (python3 tools/project_index.py callers; --fix for plain
  lists); after adding, removing or renaming a function or changing a docstring's first line, run
  python3 tools/project_index.py map and commit docs/CODEMAP.md (map --check must pass); make the same change in
  the other copy (Linux/Mac) and run tools/check_copies.py."""

def commit_signing_warning(command: str) -> str:
    """A warning when a git commit in this command would not be signed; "" when it would be, or it is not a commit.

    Signing is needed on main (a ruleset requires it). This only warns: the commit is never blocked.
    Checks: commit.gpgsign is true, a key is set (user.signingkey), the key file is not empty, and the
    command does not turn signing off (--no-gpg-sign, -c commit.gpgsign=false).
    Called by: main().
    """
    if not re.search(r"\bgit\b.*\bcommit\b", command):
        return ""
    problems = []
    if re.search(r"--no-gpg-sign|commit\.gpgsign=false", command):
        problems.append("this command turns signing off")

    def git_config(key: str) -> str:
        done = subprocess.run(["git", "-C", str(ROOT), "config", "--get", key], capture_output=True, text=True,
                              timeout=10, check=False)
        return done.stdout.strip()

    if git_config("commit.gpgsign") != "true":
        problems.append("commit.gpgsign is not true")
    key = git_config("user.signingkey")
    if not key:
        problems.append("user.signingkey is not set")
    elif not Path(key).expanduser().is_file() or Path(key).expanduser().stat().st_size == 0:
        problems.append(f"the signing key file {key} is missing or empty")
    if not problems:
        return ""
    return ("Warning: this commit would not be signed (" + "; ".join(problems) + "). main requires signed commits "
            "(a ruleset), so a commit left unsigned here must be re-signed before it is merged. Set up the signing key "
            "(see CLAUDE.md, \"Branches, PRs and signing\").")


PRE_SEARCH = ("Reminder (project index): before searching by hand, try python3 tools/project_index.py search "
              "\"words\" (or def NAME / refs NAME), or docs/CODEMAP.md.")


def _answer(event: str, context: str) -> None:
    """Print the JSON Claude Code reads: extra context for the model, nothing else.

    Called by: main().
    """
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}))


def _reminded_file(session: str) -> Path:
    """A marker in the temp folder, so the search reminder is given once per session.

    Called by: main().
    """
    safe = "".join(c for c in session if c.isalnum() or c in "-_")[:80] or "unknown"
    return Path(tempfile.gettempdir()) / f"ytmusic-index-reminded-{os.getuid()}-{safe}"


def _map_is_stale() -> bool:
    """True when `project_index.py map --check` says docs/CODEMAP.md is out of date.

    Called by: main().
    """
    if not TOOL.is_file():
        return False
    done = subprocess.run([sys.executable, "-I", str(TOOL), "--root", str(ROOT), "map", "--check"],
                          capture_output=True, text=True, timeout=60, check=False)
    return done.returncode == 1


def main() -> int:
    """Read the event and answer it; any problem ends quietly with exit 0.

    Called by: the __main__ block (Claude Code, through .claude/settings.json).
    """
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        return 0
    name = event.get("hook_event_name", "")
    if name == "SessionStart":
        _answer(name, RULES)
    elif name == "PreToolUse" and event.get("tool_name") == "Bash":
        command = str((event.get("tool_input") or {}).get("command", ""))
        warning = commit_signing_warning(command)
        if warning:
            _answer(name, warning)
    elif name == "PreToolUse":
        marker = _reminded_file(str(event.get("session_id", "")))
        if not marker.exists():
            try:
                marker.touch()
            except OSError:
                pass
            _answer(name, PRE_SEARCH)
    elif name == "PostToolUse":
        path = str((event.get("tool_input") or {}).get("file_path", ""))
        if path.endswith(".py") and _map_is_stale():
            _answer(name, "docs/CODEMAP.md is now out of date: run python3 tools/project_index.py map (and "
                          "callers, to check the 'Called by' lines), and commit the map with this change.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001 - a hook must never break the session; it only adds reminders
        sys.exit(0)
