"""ytmusic_cli/note_editors.py: opening a note in a basic text editor of your choice (14.3.3).

The window's pop-out notes editor can hand a note to an outside text editor
(gedit, Kate, Mousepad, TextEdit ...). Which one is your choice, asked the
first time the pop-out editor opens and changeable in File > Settings.

Only programs from the fixed list below are offered, and only when they are
installed in a root-owned system folder (the same ownership check the
sign-in browser passes, signin._program_trust): a program in your home
folder, or one another account could replace, is never started. It starts
without a shell, with the code-loading variables (LD_*, GTK_MODULES ...)
removed from its environment, and is given exactly one argument: the file.

The editor works on a private copy of the note (edit_file_for), in your
private runtime folder ($XDG_RUNTIME_DIR/ytmusic-cli/note-edits, 0700, or on
a Mac your private temp folder). The window watches that copy and takes
every save back as the note (read_edit_file: small files you own only,
cleaned like any note). notes.json stays the one real record.

    installed_editors()        the editors on this computer, as Editor
    editor_by_id(id)           one of them, or None
    open_in_editor(editor, path)
    edit_file_for(key, text)   write the private copy; returns its path
    read_edit_file(path)       the copy's text, or None
"""

import os
import subprocess  # nosec B404 - fixed program list, list arguments, never a shell
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .constants import YTMusicWrapperError
from .cookie_files import _atomic_write_private
from .hardening import _ensure_private_dir, _private_state_dir, _read_small_file, _trace
from .notes import _MAX_NOTE_CHARS, clean_note_text
from .signin import _TRUSTED_PATH_DIRS, _browser_launch_env, _program_trust

IS_MAC = sys.platform == "darwin"
# (id, what you see, program name or absolute path, options before the file).
# Fixed: nothing typed or read from a file is ever started.
_LINUX_EDITORS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("system", "Your system's default for text files (xdg-open)", "xdg-open", ()),
    ("gnome-text-editor", "GNOME Text Editor", "gnome-text-editor", ()),
    ("gedit", "gedit", "gedit", ()),
    ("kate", "Kate", "kate", ()),
    ("kwrite", "KWrite", "kwrite", ()),
    ("mousepad", "Mousepad", "mousepad", ()),
    ("xed", "Xed", "xed", ()),
    ("pluma", "Pluma", "pluma", ()),
    ("featherpad", "FeatherPad", "featherpad", ()),
    ("l3afpad", "L3afpad", "l3afpad", ()),
    ("leafpad", "Leafpad", "leafpad", ()),
    ("geany", "Geany", "geany", ()),
)
_MAC_EDITORS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("textedit", "TextEdit", "/usr/bin/open", ("-e",)),
    ("system", "Your Mac's default text editor", "/usr/bin/open", ("-t",)),
)
BUILT_IN = "built-in"                 # the choice "no outside editor"
_EDIT_DIR_NAME = "note-edits"
# A note is at most _MAX_NOTE_CHARS characters; in UTF-8 that is at most 4 bytes each.
_MAX_EDIT_BYTES = _MAX_NOTE_CHARS * 4 + 4096


@dataclass(frozen=True)
class Editor:
    """One installed text editor: its id, its name, the program found and the options before the file."""
    id: str
    label: str
    program: str
    options: tuple[str, ...] = ()


def _table() -> tuple[tuple[str, str, str, tuple[str, ...]], ...]:
    """The fixed editor list of this kind of computer."""
    return _MAC_EDITORS if IS_MAC else _LINUX_EDITORS


def _find(program: str) -> Optional[str]:
    """The trusted path of `program`: an absolute one as given, else looked up in the system folders only."""
    candidates = [program] if os.path.isabs(program) else [os.path.join(d, program) for d in _TRUSTED_PATH_DIRS]
    for path in candidates:
        if os.path.isfile(path) and _program_trust(path)[0] == "root":
            return path
    return None


def installed_editors() -> list[Editor]:
    """The editors of the fixed list that are installed and pass the ownership check, in list order.

    Called by: the window (the editor choice, File > Settings).
    """
    found = []
    for editor_id, label, program, options in _table():
        path = _find(program)
        if path is not None:
            found.append(Editor(editor_id, label, path, options))
    return found


def editor_by_id(editor_id: str) -> Optional[Editor]:
    """The installed editor called `editor_id`, or None (not on the list, or not installed)."""
    return next((e for e in installed_editors() if e.id == editor_id), None)


def known_editor_ids() -> tuple[str, ...]:
    """Every id the settings may hold: the fixed list's, and BUILT_IN."""
    return (BUILT_IN,) + tuple(row[0] for row in _table())


def open_in_editor(editor: Editor, path: Path) -> None:
    """Start `editor` on `path`, detached; raises YTMusicWrapperError if it cannot start.

    The program is checked again right before it starts (it could have been
    replaced since the list was made). The finished process is collected by
    a small background thread, so it never lingers as a zombie.
    Called by: the window's pop-out notes editor.
    """
    if _program_trust(editor.program)[0] != "root":
        raise YTMusicWrapperError(f"{editor.label} ({editor.program}) is no longer a trusted system program; "
                                  "choose another editor in File > Settings.")
    try:
        proc = subprocess.Popen(  # nosec B603 - a checked program from a fixed list, one file argument
            [editor.program, *editor.options, str(path)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_browser_launch_env(),
            start_new_session=True, close_fds=True)
    except OSError as exc:
        raise YTMusicWrapperError(f"{editor.label} could not be started: {exc.strerror or exc}") from None
    threading.Thread(target=proc.wait, name="note-editor-reaper", daemon=True).start()
    _trace("open_in_editor", f"started {editor.id}")


def _edit_dir() -> Path:
    """The private folder for the editors' copies; raises YTMusicWrapperError when there is none."""
    state = _private_state_dir()
    if state is None:
        raise YTMusicWrapperError("There is no private folder for a note's editing copy on this computer.")
    return _ensure_private_dir(state / _EDIT_DIR_NAME)


def edit_file_for(key: str, text: str) -> Path:
    """Write `text` to the private editing copy of note `key` (0600, atomic); returns its path.

    The name comes from the key ("song:ID" -> song_ID.txt), which notes.make_key
    has already checked: only letters, digits, "_" and "-".
    Called by: the window, before open_in_editor().
    """
    name = key.replace(":", "_")
    if not name.replace("_", "").replace("-", "").isalnum():
        raise YTMusicWrapperError("That note cannot be opened in an editor.")
    path = _edit_dir() / f"{name}.txt"
    _atomic_write_private(path, text.encode("utf-8"))
    return path


def read_edit_file(path: Path) -> Optional[str]:
    """The editing copy's text, cleaned like any note; None if it is gone, not yours, a link or too big.

    Raises YTMusicWrapperError when the text is over the note limit (said to you).
    Called by: the window, when the copy changes.
    """
    data = _read_small_file(path, _MAX_EDIT_BYTES, require_owner=True)
    if data is None:
        return None
    return clean_note_text(data.decode("utf-8", "replace"))


def remove_edit_files() -> None:
    """Delete every editing copy (the window closes). Errors are traced, never fatal."""
    try:
        folder = _edit_dir()
    except YTMusicWrapperError:
        return
    for path in folder.glob("*.txt"):
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError as exc:
            _trace("remove_edit_files", f"{path.name}: {type(exc).__name__}")
