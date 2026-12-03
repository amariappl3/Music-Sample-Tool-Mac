"""ytmusic_cli/commands_convert.py: the `convert` command.

Overview: Beginner Guide, chapter "ytmusic_cli/commands_convert.py".
"""

import argparse
import sys
from pathlib import Path
from typing import Optional

from .commands_player import _print_json
from .constants import PROG, YTMusicWrapperError
from .convert import (
    ConvertResult, convert_files, convert_options, find_audio_files, replace_setting, store_replace,
)
from .hardening import _safe_terminal_text
from .storage import library_root_from_arg
from .ui import get_ui

_LABELS = {"converted": "OK     ", "skipped": "SKIPPED", "failed": "FAILED "}


def _confirm_replace(count: int, assume_yes: bool) -> None:
    """Ask before originals are deleted; refuses in a script unless --yes was given.

    Raises YTMusicWrapperError when the answer is not a clear yes. Called by: _cmd_convert().
    """
    if assume_yes:
        return
    if not sys.stdin.isatty():
        raise YTMusicWrapperError(f"Replace deletes the original of each converted file ({count} file(s)); here, "
                                  "with no terminal to ask, add --yes to allow it, or use --keep.")
    try:
        answer = get_ui().ask_line(f"Replace mode: each original is deleted after its new file is checked "
                                   f"({count} file(s)). Continue? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes"):
        raise YTMusicWrapperError("Cancelled: nothing was converted.")


def _result_json(result: ConvertResult) -> dict[str, object]:
    """One result as JSON (--json). Called by: _cmd_convert()."""
    return {"source": str(result.source), "status": result.status, "message": result.message,
            "output": str(result.output) if result.output is not None else None, "replaced": result.replaced}


def _cmd_convert(args: argparse.Namespace, use_json: bool) -> int:
    """Convert the files and folders named (see the top of this file); returns 0, or 1 when any file failed.

    Without files, `--default-mode keep|replace` only saves the choice. A run in Replace mode (given
    with --replace, or saved) asks first, as _confirm_replace says.
    Called by: _run_command().
    """
    saved: Optional[str] = None
    if args.default_mode is not None:
        saved = store_replace(args.default_mode == "replace")
        if not args.paths:
            print(saved)
            return 0
    if not args.paths:
        raise YTMusicWrapperError(f"Give at least one file or folder: {PROG} convert FILE_OR_FOLDER ... --format mp3")
    if args.format is None:
        raise YTMusicWrapperError("Choose the format to convert to with --format (m4a, mp3, opus, flac or wav).")
    replace = args.replace or (not args.keep and replace_setting())
    options = convert_options(args.format, args.quality, args.sample_rate or "auto", args.channels or "auto", replace)
    found = find_audio_files(args.paths, args.recursive)
    for problem in found.problems:
        print(f"Note: {_safe_terminal_text(problem)}", file=sys.stderr)
    if not found.files:
        raise YTMusicWrapperError("Nothing to convert.")
    if saved:
        print(saved)
    if replace:
        _confirm_replace(len(found.files), args.yes)
    library = library_root_from_arg(getattr(args, "outdir", None))
    results: list[ConvertResult] = []

    def show(done: int, total: int, result: ConvertResult) -> None:
        """Remember one finished file and print its line (not with --json).

        Called by: convert.convert_files, once per finished file (passed as progress=).
        """
        results.append(result)
        if not use_json:
            print(f"[{done}/{total}] {_LABELS[result.status]} {_safe_terminal_text(result.message)}")

    convert_files(found.files, options, Path(library), progress=show)
    failed = sum(1 for r in results if r.status == "failed")
    converted = sum(1 for r in results if r.status == "converted")
    if use_json:
        _print_json({"converted": converted, "skipped": len(results) - converted - failed, "failed": failed,
                     "problems": found.problems, "results": [_result_json(r) for r in results]})
    else:
        print(f"Done: {converted} converted, {len(results) - converted - failed} skipped, {failed} failed.")
    return 1 if failed else 0
