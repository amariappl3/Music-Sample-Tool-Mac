"""Tests that the window's service functions match the command line (15.1.2), offline.

Run from the project folder:
    python tests/test_15_4_1_sync.py

What it checks:
  1. services.start_download takes the podcast episode order (download --order): "newest" or "oldest" reaches the
     lookup, no order means newest, an unknown order and an order for a song, album or playlist are refused
     before anything is looked up
  2. notes_import takes with_audio (note --import --no-audio) and passes it on
  3. every `gdrive upload` option is in the window's Upload to Drive dialog (ytmusic_gui/upload_dialog.py) or
     listed as terminal-only below AND on the window's Help page; a new flag that is in neither fails here
     (this is how a missing window action is caught: Drive upload once had no window button at all)
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t15s-"))
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"))
(_home / "run").mkdir(mode=0o700)

from ytmusic_cli import notes_bundle, services  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def message_of(call) -> str:
    """The YTMusicWrapperError text `call` raises, or "" when it raises none."""
    try:
        call()
    except YTMusicWrapperError as exc:
        return str(exc)
    return ""


print("1. start_download: the podcast order")
seen: list[dict] = []


class _Plan:
    tracks: list = []


def fake_collect(yt, target, kind, **kw):
    """Record the lookup's options; an empty plan ends start_download with its 'no playable tracks' error."""
    seen.append({"kind": kind, **kw})
    return yt, _Plan()


services._collect_download = fake_collect
yt = object()
message_of(lambda: services.start_download(yt, "MPSPPLabcdefghij", "podcast", order="oldest"))
message_of(lambda: services.start_download(yt, "MPSPPLabcdefghij", "podcast", order="newest"))
message_of(lambda: services.start_download(yt, "MPSPPLabcdefghij", "podcast"))
check("oldest, newest and no order reach the lookup (no order = newest)",
      [s["order"] for s in seen] == ["oldest", "newest", "newest"], str(seen))
seen.clear()
check("an unknown order is refused before any lookup", "episode order" in message_of(
    lambda: services.start_download(yt, "x", "podcast", order="random")) and not seen)
for kind in ("song", "album", "playlist"):
    check(f"an order for a {kind} is refused before any lookup",
          "podcast" in message_of(lambda kind=kind: services.start_download(yt, "x", kind, order="oldest")) and not seen)
message_of(lambda: services.start_download(yt, "x", "song"))
check("a song with no order still works (reaches the lookup with newest)", seen and seen[-1]["order"] == "newest")

print("2. notes_import: with_audio")
calls: list[dict] = []
notes_bundle.import_bundle = lambda path, root, **kw: (calls.append(kw), None)[1]
services.notes_import("a.zip", Path(_home), replace=True, with_audio=False)
services.notes_import("a.zip", Path(_home))
check("with_audio=False reaches the importer (--no-audio); the default is True",
      calls[0]["with_audio"] is False and calls[0]["replace"] is True and calls[1]["with_audio"] is True, str(calls))

print("3. gdrive upload: every option is in the window or declared terminal-only")
import argparse  # noqa: E402
import dataclasses  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from ytmusic_cli import cli  # noqa: E402
from ytmusic_gui import help_panel, upload_dialog  # noqa: E402

# flag -> the UploadChoices field that carries it (--keep is the unticked --replace box)
UPLOAD_IN_WINDOW = {"paths": "paths", "--recursive": "recursive", "--remote-folder": "folder",
                    "--allow-outside-library": "allow_outside", "--convert-to": "convert_to", "--quality": "quality",
                    "--keep": "replace_local", "--replace": "replace_local", "--replace-remote": "replace_remote"}
# flag -> the words the Help page's terminal-only list must contain for it
UPLOAD_TERMINAL_ONLY = {"--yes": "gdrive upload --yes", "--wait": "gdrive upload --wait",
                        "--json": "--json", "-h": None}


def subparser(parser: argparse.ArgumentParser, *names: str) -> argparse.ArgumentParser:
    """The parser of `names` (e.g. "gdrive", "upload") under `parser`."""
    for name in names:
        action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        parser = action.choices[name]
    return parser


upload = subparser(cli._build_parser(), "gdrive", "upload")
flags = {(a.option_strings[0] if a.option_strings else a.dest) for a in upload._actions}
flags |= {s for a in subparser(cli._build_parser(), "gdrive")._actions for s in a.option_strings if s == "--json"}
unplaced = sorted(flags - set(UPLOAD_IN_WINDOW) - set(UPLOAD_TERMINAL_ONLY))
check("every gdrive upload option is in the window or declared terminal-only", not unplaced, f"neither: {unplaced}")
fields = {f.name for f in dataclasses.fields(upload_dialog.UploadChoices)}
check("every option said to be in the window is a field of the dialog's choices",
      set(UPLOAD_IN_WINDOW.values()) <= fields, str(set(UPLOAD_IN_WINDOW.values()) - fields))
missing = [words for words in UPLOAD_TERMINAL_ONLY.values() if words and words not in help_panel.TERMINAL_ONLY]
check("the Help page's terminal-only list names each terminal-only upload option", not missing, str(missing))
gone = sorted(set(UPLOAD_IN_WINDOW) - flags - {"paths"})
check("no option in the lists above has left the command (the lists are not stale)", not gone, str(gone))

print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
