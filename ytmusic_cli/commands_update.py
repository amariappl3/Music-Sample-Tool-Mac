"""ytmusic_cli/commands_update.py: the `update` command (updates.py does the work).

Overview: Beginner Guide, chapter "ytmusic_cli/updates.py".

    update             check, ask, install
    update --check     check only; exit 10 when an update is waiting
    update --dry-run   check, then run every gate apply_update() runs, without changing anything
    update --yes       install without asking (needed when there is no terminal, and with --json)

Exit codes: 0 up to date, installed or cancelled; 2 refused (nothing changed); 3 failed;
10 an update is waiting (--check only). 1 stays what it is for every command: an error.
With --json, progress lines go to stderr and one JSON object goes to stdout at the end.
"""

import argparse
import sys

from .constants import YTMusicWrapperError
from .hardening import _safe_terminal_text
from .ui import get_ui
from . import updates

EXIT_AVAILABLE = 10


def _confirm_update(status: updates.UpdateStatus, assume_yes: bool) -> bool:
    """True when the user agrees to install (or gave --yes); refuses without a terminal.

    Called by: _cmd_update().
    """
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise YTMusicWrapperError("An update is waiting, but there is no terminal to ask; "
                                  "add --yes to install it, or --check to only report.")
    try:
        answer = get_ui().ask_line(f"Install {status.latest} (commit {(status.commit or '')[:12]}; "
                                   f"now {status.current})? [y/N] ")
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


def _cmd_update(args: argparse.Namespace, use_json: bool) -> int:
    """Check, ask, install; see the top of this file for the options and exit codes.

    Called by: _run_command().
    """
    check_only, dry_run, assume_yes = args.check, args.dry_run, args.yes
    if use_json and not (check_only or dry_run or assume_yes):
        raise YTMusicWrapperError("--json cannot ask before installing; add --check, --dry-run or --yes.")
    out = sys.stderr if use_json else sys.stdout

    def say(line: str) -> None:
        """One progress line, made safe for the terminal.

        Called by: _cmd_update(), and updates.check and updates.apply_update (passed as their log= callback).
        """
        print(_safe_terminal_text(line), file=out, flush=True)

    status = updates.check(log=say)
    code = 2 if status.blocked_reason else 0
    if code == 0 and status.behind:
        if check_only:
            code = EXIT_AVAILABLE
        elif dry_run or _confirm_update(status, assume_yes):
            code = updates.apply_update(status, log=say, dry_run=dry_run)
        else:
            say("Cancelled; nothing was changed.")
    if use_json:
        from .commands_player import _print_json
        _print_json({**status.as_dict(), "exit": code})
    return code
