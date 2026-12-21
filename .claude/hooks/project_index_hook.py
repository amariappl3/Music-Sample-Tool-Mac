#!/usr/bin/env python3
"""Claude Code hook: use the project index first, and keep it current (see .claude/settings.json).

Claude Code runs this with the event as JSON on stdin and reads JSON from stdout:

  SessionStart       adds the index rules to the session, so every session starts from them.
  PreToolUse         (Grep, Glob) reminds, once per session, to ask the index before searching by hand.
  PostToolUse        (Edit, Write, MultiEdit on a .py file) runs `project_index.py map --check` and,
                     when docs/CODEMAP.md is out of date, says to run `map` (and `callers`).
  PreToolUse (Bash)  before `git commit`, DENIES the commit when it would not be signed (see commit_signing_warning()),
                     and before a squash merge of a PR (see squash_refusal()).

The only block is an unsigned git commit (PreToolUse deny). It never changes a file: a hook that fails prints nothing and exits 0.
Standard library only, the same file in the Linux and Mac copies.
"""

from __future__ import annotations

import json
import os
import re
import shlex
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

_SHELLS = ("sh", "bash", "zsh", "dash", "ksh")


def _git_subcommand_is_commit(command: str, depth: int = 0) -> bool:
    """True when a git command in the line runs the `commit` subcommand (not, say, `git log --grep=commit`).

    The line is split at shell separators; in each piece that starts with git, git's own options (-C DIR,
    -c KEY=VAL and --flags) are skipped and the first word after them is the subcommand. A piece that runs
    a shell with -c (sh -c '...', bash -c "...") or eval is checked again, inside, up to 3 levels deep.
    Called by: commit_signing_warning(), itself (the inner commands).
    """
    for piece in re.split(r"[;&|()\n]+", command):
        try:
            words = shlex.split(piece)
        except ValueError:
            words = piece.split()
        if words and depth < 3:
            inner = None
            if os.path.basename(words[0]) in _SHELLS and "-c" in words[1:]:
                at = words.index("-c", 1)
                inner = words[at + 1] if at + 1 < len(words) else None
            elif words[0] == "eval":
                inner = " ".join(words[1:])
            if inner and _git_subcommand_is_commit(inner, depth + 1):
                return True
        if not words or words[0] != "git":
            continue
        i = 1
        while i < len(words) and words[i].startswith("-"):
            i += 2 if words[i] in ("-C", "-c") else 1
        if i < len(words) and words[i] == "commit":
            return True
    return False


SQUASH_RE = re.compile(r"gh\s+pr\s+merge\b[^;&|\n]*--squash|merge_method\W{0,3}squash\b")


def squash_refusal(command: str) -> str:
    """The reason a command squash-merges a PR, or "" when it does not.

    A squash merge on GitHub gives a commit that GitHub signs with its own OpenPGP key, and the updater
    refuses those (it accepts only the release key's SSH signature), so no PR is merged by squash here.
    Checks `gh pr merge --squash` and the merge_method=squash field of `gh api` calls.
    Called by: main().
    """
    if SQUASH_RE.search(command):
        return ("Squash merges are refused in this project: GitHub signs a squash commit with its own key, "
                "and the updater refuses it. Merge with a merge commit or a fast-forward of a locally signed "
                "commit instead, and ask Amari.")
    return ""


def commit_signing_warning(command: str) -> str:
    """The reason a git commit in this command must be refused, or "" when it may run (or it is not a commit).

    Signing is needed on main (a ruleset requires it). Checks: the command does not turn signing off
    (--no-gpg-sign, -c commit.gpgsign=false), commit.gpgsign is true, and a signing key is set
    (user.signingkey; a file, a key ID or an SSH key literal), and user.email is a GitHub no-reply address
    (it is not written here, so no personal ID is kept in the repo). The key file itself is not read: git
    refuses to commit when signing fails, so that case needs no check here.
    Called by: main().
    """
    if not _git_subcommand_is_commit(command):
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
    if not git_config("user.email").endswith("@users.noreply.github.com"):
        problems.append("user.email is not a GitHub no-reply address")
    key = git_config("user.signingkey")
    if not key:
        problems.append("user.signingkey is not set")
    if not problems:
        return ""
    return ("This commit is refused (" + "; ".join(problems) + "). main requires signed commits "
            "(a ruleset), so an unsigned commit is refused here. Set up the signing key "
            "(see CLAUDE.md, \"Branches, PRs and signing\").")


PRE_SEARCH = ("Reminder (project index): before searching by hand, try python3 tools/project_index.py search "
              "\"words\" (or def NAME / refs NAME), or docs/CODEMAP.md.")


def _answer(event: str, context: str) -> None:
    """Print the JSON Claude Code reads: extra context for the model, nothing else.

    Called by: main().
    """
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": context}}))


def _deny(event: str, reason: str) -> None:
    """Refuse the tool call and say why: Claude Code shows the reason and does not run the command.

    Called by: main().
    """
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))


def _reminded_file(session: str) -> Path:
    """A marker in the temp folder, so the search reminder is given once per session.

    Called by: _remind_once().
    """
    safe = "".join(c for c in session if c.isalnum() or c in "-_")[:80] or "unknown"
    return Path(tempfile.gettempdir()) / f"ytmusic-index-reminded-{os.getuid()}-{safe}"


def _remind_once(session: str) -> bool:
    """True the first time this session is asked about; False after that, or when the marker cannot be made.

    O_EXCL never follows a symlink and never reuses an existing file, so a file another user planted at the
    marker's name only means "already reminded" and is never written to.
    Called by: main().
    """
    try:
        fd = os.open(_reminded_file(session), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except OSError:
        return False
    os.close(fd)
    return True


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
        warning = squash_refusal(command) or commit_signing_warning(command)
        if warning:
            _deny(name, warning)
    elif name == "PreToolUse":
        if _remind_once(str(event.get("session_id", ""))):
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
