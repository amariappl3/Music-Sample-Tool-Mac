"""ytmusic_cli/commands_notes.py: the `note` command (14.3.2).

    note TARGET              show the note on a song, album, playlist or artist
    note TARGET TEXT ...     save TEXT as its note (replaces the old one)
    note TARGET --clear      delete its note
    note --list              every note, newest first

TARGET is a link or an ID (the same as `queue add` takes); the note's key
is worked out from it offline (notes.note_key). Only an album link in its
playlist form (OLAK5uy_...) asks YouTube Music for the album's own ID, so
both forms share one note. The notes are the window's too (the Notes box
in the sidebar): same file, ~/.config/ytmusic-cli/notes.json.
"""

import argparse
from typing import Optional

from .constants import _MAX_INPUT, PROG, YTMusicWrapperError
from .hardening import _clamp_text, _safe_terminal_text, extract_id
from .notes import Note, NotesStore, make_key, note_key


def _resolve_key(target: str, auth_path: Optional[str]) -> str:
    """The note key for TARGET; an album's playlist-form ID is looked up (needs a connection).

    Called by: _cmd_note().
    """
    key, needs_lookup = note_key(target)
    if not needs_lookup:
        return key
    from .ytmusic_api import YouTubeMusic             # only for this case: a connection is needed
    yt = YouTubeMusic(auth=auth_path, use_tracker=False)
    browse_id = extract_id(str(yt.get_album(key.split(":", 1)[1]).get("url") or ""))
    if not browse_id.startswith("MPREb_"):
        raise YTMusicWrapperError("YouTube Music did not name the album this playlist link belongs to; "
                                  "use the album's own link (music.youtube.com/browse/MPREb_...).")
    return make_key("album", browse_id)


def _note_json(note: Note) -> dict[str, object]:
    """One note as JSON (--json). Called by: _cmd_note()."""
    return {"key": note.key, "kind": note.kind, "id": note.item_id, "title": note.title,
            "text": note.text, "updated": note.updated}


def _show(note: Optional[Note], key: str) -> None:
    """Print one note (or say there is none), as safe terminal text. Called by: _cmd_note()."""
    if note is None:
        print(f"No note for {key}. Add one: {PROG} note TARGET \"your text\"")
        return
    print(f"{key}" + (f"  ({_safe_terminal_text(note.title)})" if note.title else ""))
    for line in note.text.splitlines() or [""]:
        print("  " + _safe_terminal_text(line))


def _cmd_note(args: argparse.Namespace, use_json: bool, auth_path: Optional[str] = None) -> int:
    """Show, save, clear or list notes (see the top of this file).

    auth_path: the checked --auth file (cli.main), used only to look up an
    album's own ID from its playlist form. Called by: _run_command().
    """
    from .commands_player import _print_json
    store = NotesStore()
    if getattr(args, "list", False):
        notes = store.all()
        if use_json:
            _print_json([_note_json(n) for n in notes])
        elif not notes:
            print(f"No notes yet. Add one: {PROG} note TARGET \"your text\"")
        else:
            for each in notes:
                first = (each.text.splitlines() or [""])[0]
                label = _safe_terminal_text(_clamp_text(each.title, 40)) or "-"
                print(f"{each.key:44} {label:40} {_safe_terminal_text(_clamp_text(first, 60))}")
        return 0
    target = _clamp_text(args.target or "", _MAX_INPUT).strip()
    if not target:
        raise YTMusicWrapperError(f"note needs a link or ID, or --list. See: {PROG} note --help")
    key = _resolve_key(target, auth_path)
    if getattr(args, "clear", False):
        removed = store.get(key) is not None
        store.set(key, "")
        if use_json:
            _print_json({"key": key, "cleared": removed})
        else:
            print(f"Note for {key} deleted." if removed else f"There was no note for {key}.")
        return 0
    if args.text:
        saved = store.set(key, " ".join(args.text))
        if use_json:
            _print_json(_note_json(saved) if saved else {"key": key, "cleared": True})
        else:
            print(f"Saved the note for {key}." if saved else f"Empty text: the note for {key} was deleted.")
        return 0
    note = store.get(key)
    if use_json:
        _print_json(_note_json(note) if note else None)
    else:
        _show(note, key)
    return 0
