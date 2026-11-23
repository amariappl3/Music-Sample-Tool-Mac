"""ytmusic_gui/notes_box.py: NotesBox, your note on what you are looking at (14.3.2; reworked in 14.3.3).

It sits at the bottom of the sidebar:

    Notes            [Each track] [Pop out]
    Discovery  (album)
    +---------------------------+
    | the best Daft Punk album  |
    +---------------------------+
    Saved.

What the note is on:
  - an album, playlist or artist that is open (from a link, Open, or the
    Browse page): that whole item's note. Its tracks have notes too, as a
    separate option: press "Each track", and the box follows the track you
    click instead (press it again to go back to the whole list);
  - otherwise (a search, the queue): the row you click.

Typing saves the note about a second after you stop (and when you pick
something else, and when the window closes). The notes are the terminal's
too (`note`), in notes.json in the settings folder: reading and saving need
no connection.

Pop out opens a bigger editor on the same note (it also opens by itself the
first time a note grows past _POP_OUT_AT characters). From there "Open in
text editor" hands the note to a basic text editor of your choice (asked
the first time the pop-out opens; File > Settings changes it): the editor
works on a private copy, and every save there comes back as the note.

Errors are never quiet: a note that cannot be saved says so under the box
and in the message log, and your text stays. A note saved somewhere else
since it was shown (a terminal, another window) is never replaced: you are
told, and your text stays for you to copy.
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout,
    QWidget,
)

from ytmusic_cli import note_editors, services
from ytmusic_cli.notes import _MAX_NOTE_CHARS

from .common import plain_label

_SAVE_AFTER_MS = 900          # save this long after the last key press
_POP_OUT_AT = 600             # characters: a note this long opens the pop-out editor (once per note)
_EDITOR_SETTLE_MS = 400       # an outside editor's save is read this long after its last write
_ROW, _LISTING = "row", "listing"
EditorChoice = Callable[[], Optional[str]]
SaveEditorChoice = Callable[[str], None]


def editor_choices() -> list[tuple[str, str]]:
    """(id, label) of every editor that can be chosen: the built-in one first, then the installed ones."""
    return [(note_editors.BUILT_IN, "Only the built-in editor (no outside program)")] + [
        (e.id, e.label) for e in note_editors.installed_editors()]


class EditorChoiceDialog(QDialog):
    """Which text editor "Open in text editor" uses. Shown the first time the pop-out editor opens."""

    def __init__(self, current: Optional[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Text editor for notes")
        self.choice = QComboBox()
        self.choice.setAccessibleName("Text editor")
        for editor_id, label in editor_choices():
            self.choice.addItem(label, editor_id)
        index = self.choice.findData(current) if current else -1
        self.choice.setCurrentIndex(index if index >= 0 else 0)
        intro = plain_label("The pop-out editor can also open a note in a basic text editor on this "
                            "computer. Which one? (Only installed system programs are listed. You can "
                            "change this later in File > Settings.)")
        intro.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.choice)
        layout.addWidget(buttons)

    def chosen(self) -> str:
        """The id picked (BUILT_IN for none)."""
        return str(self.choice.currentData() or note_editors.BUILT_IN)


class NotesPopout(QDialog):
    """The big editor: the same note as the box (one shared text), plus "Open in text editor"."""

    def __init__(self, box: "NotesBox") -> None:
        super().__init__(box.window())
        self.setWindowTitle("Note")
        self.setModal(False)
        self.resize(560, 460)
        self.subject = plain_label("", stretch=True)
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("Note (pop-out editor)")
        self.text.setDocument(box.text.document())       # the very same text: typing here is typing there
        self.state = plain_label("", stretch=True)
        self.state.setWordWrap(True)
        self.external_button = QPushButton("Open in text editor")
        self.external_button.setToolTip("Edit this note in the text editor chosen in File > Settings; every "
                                        "save there comes back here")
        close = QPushButton("Close")
        buttons = QHBoxLayout()
        buttons.addWidget(self.external_button)
        buttons.addStretch(1)
        buttons.addWidget(close)
        layout = QVBoxLayout(self)
        layout.addWidget(self.subject)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.state)
        layout.addLayout(buttons)
        close.clicked.connect(self.close)
        self.external_button.clicked.connect(box.open_external)


class NotesBox(QWidget):
    """The Notes box. MainWindow tells it what is selected (show_row) and what list is open (show_listing).

    Signal:
        note_saved(key)   a note was saved or deleted (MainWindow refreshes its archival copies)
    """

    note_saved = Signal(str)

    def __init__(self, report: Callable[[str, bool], None], editor_choice: Optional[EditorChoice] = None,
                 save_editor_choice: Optional[SaveEditorChoice] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._report = report
        self._editor_choice = editor_choice or (lambda: note_editors.BUILT_IN)
        self._save_editor_choice = save_editor_choice or (lambda _choice: None)
        # The two things a note can be on: (key, title, kind) of the row and of the list shown.
        self._targets: dict[str, Optional[tuple[str, str, str]]] = {_ROW: None, _LISTING: None}
        self._key: Optional[str] = None          # the note shown now
        self._title = ""
        self._kind = ""
        self._expected: Optional[float] = None   # its `updated` when shown (0.0: none yet); None: not loaded
        self._dirty = False                      # typed since the last save
        self._filling = False                    # setPlainText() below is not typing
        self._popped_for: set[str] = set()       # notes whose pop-out opened by itself already
        self.popout: Optional[NotesPopout] = None
        self._edit_files: dict[str, Path] = {}   # note key -> its private editing copy (open_external)
        # note key -> (the copy's text as last written or taken, the note's `updated` then): a save in
        # the editor is a change only if the copy differs, and it replaces only that version of the note.
        self._edit_seen: dict[str, tuple[str, float]] = {}
        self._watcher = QFileSystemWatcher(self)

        self.each_track = QToolButton()
        self.each_track.setText("Each track")
        self.each_track.setCheckable(True)
        self.each_track.setAutoRaise(True)
        self.each_track.setToolTip("Notes on the tracks of the open album or playlist, one by one: the box "
                                   "follows the track you click. Off: the note on the whole list.")
        self.pop_button = QToolButton()
        self.pop_button.setText("Pop out")
        self.pop_button.setAutoRaise(True)
        self.pop_button.setToolTip("Edit this note in a bigger window (and from there in a text editor)")
        self.subject = plain_label("", stretch=True)
        self.subject.setToolTip("The item this note is on. Notes are kept in notes.json in your settings "
                                "folder (~/.config/ytmusic-cli), plain text, the same as the `note` command's.")
        self.text = QPlainTextEdit()
        self.text.setAccessibleName("Note")
        self.text.setTabChangesFocus(True)       # Tab moves on, as everywhere else in the window
        self.text.setMinimumHeight(70)
        self.state = plain_label("", stretch=True)
        self.state.setObjectName("noteState")    # theme.py: in the warning colour when error="true"
        self.state.setWordWrap(True)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(plain_label("Notes"), 1)
        head.addWidget(self.each_track)
        head.addWidget(self.pop_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(head)
        layout.addWidget(self.subject)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.state)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_SAVE_AFTER_MS)
        self._timer.timeout.connect(self.save)
        self.text.textChanged.connect(self._typed)
        self.each_track.toggled.connect(lambda _on: self._load())
        self.pop_button.clicked.connect(self.pop_out)
        # An editor may save in several writes (empty the file, then fill it): its copy is read
        # only once the writes have stopped for a moment, never half-written.
        self._edit_timer = QTimer(self)
        self._edit_timer.setSingleShot(True)
        self._edit_timer.setInterval(_EDITOR_SETTLE_MS)
        self._edit_timer.timeout.connect(self._take_edit_file)
        self._watcher.fileChanged.connect(lambda _path: self._edit_timer.start())
        self._watcher.directoryChanged.connect(self._edit_dir_changed)
        self._refresh_controls()
        self._load()

    # ---- what the note is on ----------------------------------------------

    def show_row(self, kind: str, item_id: str, title: str) -> None:
        """The selected row changed (kind, ID, title of the row; kind "" for no row)."""
        key = services.note_key_for(kind, item_id) if kind else None
        self._targets[_ROW] = (key, title, "song" if kind == "video" else kind) if key else None
        self._refresh_controls()
        self._load()

    def show_listing(self, listing: Optional[services.Listing]) -> None:
        """A list was opened (or None: a search, related tracks, charts, nothing open).

        A different list starts on its own note: "Each track" goes off.
        """
        key = services.note_key_for_listing(listing) if listing is not None else None
        old = self._targets[_LISTING]
        self._targets[_LISTING] = (key, listing.title, listing.kind) if key and listing is not None else None
        if old is None or key is None or old[0] != key:
            self.each_track.blockSignals(True)
            self.each_track.setChecked(False)
            self.each_track.blockSignals(False)
        self._refresh_controls()
        self._load()

    def _refresh_controls(self) -> None:
        """"Each track" only when a whole list has a note; Pop out only when there is a note to edit."""
        self.each_track.setVisible(self._targets[_LISTING] is not None)

    def _chosen(self) -> Optional[tuple[str, str, str]]:
        """The note to show: the list's (unless "Each track" is on), else the row's."""
        listing = self._targets[_LISTING]
        if listing is not None and not self.each_track.isChecked():
            return listing
        return self._targets[_ROW]

    # ---- showing and saving -------------------------------------------------

    def _load(self) -> None:
        """Save what was typed for the old item, then show the chosen item's note."""
        chosen = self._chosen()
        key, title, kind = chosen if chosen is not None else (None, "", "")
        if key == self._key and key is not None:
            return                                # the same item: nothing to change
        self.save()
        self._key, self._title, self._kind, self._expected = key, title, kind, None
        self._filling = True
        try:
            if key is None:
                self._show_subject("")
                self.text.setPlainText("")
                self.text.setPlaceholderText("Select a song, album, playlist or artist to write a note on it.")
                self._set_editable(False)
                self._set_state("")
                return
            self._show_subject(f"{title or key.split(':', 1)[1]}  ({kind})")
            self.subject.setAccessibleDescription(key)
            self.text.setPlaceholderText("Your note (saved as you type; plain text)")
            try:
                note = services.note_get(key)
            except services.YTMusicWrapperError as exc:
                self.text.setPlainText("")
                self._set_editable(False)             # never type into a note that cannot be saved
                self._set_state(str(exc), error=True)
                self._report(f"Notes: {exc}", True)
                return
            self._set_editable(True)
            self.text.setPlainText(note.text if note else "")
            self._expected = note.updated if note else 0.0
            self._set_state("")
        finally:
            self._filling = False
            self._dirty = False

    def _show_subject(self, text: str) -> None:
        """The item's name, in the box and in the pop-out (plain text: a title is never HTML)."""
        self.subject.setText(text)
        if self.popout is not None:
            self.popout.subject.setText(text)

    def _set_editable(self, on: bool) -> None:
        """Typing allowed or not, in the box and the pop-out alike."""
        self.text.setEnabled(on)
        self.pop_button.setEnabled(on)
        if self.popout is not None:
            self.popout.text.setReadOnly(not on)
            self.popout.external_button.setEnabled(on)

    def _typed(self) -> None:
        """A key was pressed (in the box or the pop-out): save a moment after the typing stops."""
        if self._filling or self._key is None:
            return
        self._dirty = True
        length = len(self.text.toPlainText())
        if length > _MAX_NOTE_CHARS:
            self._set_state(f"Too long to save: {length:,} of at most {_MAX_NOTE_CHARS:,} characters.",
                            error=True)
            self._timer.stop()
            return
        self._set_state("Not saved yet...")
        self._timer.start()
        if length >= _POP_OUT_AT and self._key not in self._popped_for and not self.is_popped_out():
            self._popped_for.add(self._key)       # once per note: closing it is respected
            self.pop_out()

    def save(self) -> None:
        """Save the note shown, if it was changed. Called by: the timer, _load(), MainWindow.closeEvent()."""
        self._timer.stop()
        if not self._dirty or self._key is None or self._expected is None:
            return
        text = self.text.toPlainText()
        if len(text) > _MAX_NOTE_CHARS:
            # Not saved; already said under the box. Said in the log too, since the item is changing.
            self._report(f"Notes: the note on {self._title or self._key} was not saved (over "
                         f"{_MAX_NOTE_CHARS:,} characters).", True)
            self._dirty = False
            return
        try:
            saved = services.note_set(self._key, text, self._title, expected=self._expected)
        except services.YTMusicWrapperError as exc:
            self._set_state(str(exc), error=True)
            self._report(f"Notes: {exc}", True)
            # A NoteChanged keeps failing until the item is shown again (by design: never overwrite).
            return
        self._dirty = False
        self._expected = saved.updated if saved else 0.0
        if self._key in self._edit_seen:                # an editor's copy is open: this is now its base
            self._edit_seen[self._key] = (self._edit_seen[self._key][0], self._expected)
        self._set_state("Saved." if saved else "Note deleted (empty).")
        self.note_saved.emit(self._key)            # MainWindow updates the archival copies (on a worker)

    def _set_state(self, message: str, *, error: bool = False) -> None:
        """The line under the box (and the pop-out): saved, not saved yet, or what went wrong."""
        for label in (self.state, self.popout.state if self.popout is not None else None):
            if label is None:
                continue
            label.setText(message)
            if bool(label.property("error")) != error:
                label.setProperty("error", error)
                label.style().unpolish(label)      # a changed property is drawn only after a re-polish
                label.style().polish(label)

    # ---- the pop-out editor and an outside text editor -------------------------------

    def pop_out(self) -> None:
        """Open the bigger editor on this note. The first time ever, ask which text editor to offer."""
        if self._key is None:
            return
        if self._editor_choice() is None:          # never chosen: ask now (Cancel: the built-in one, ask again later)
            dialog = EditorChoiceDialog(None, self.window())
            if dialog.exec():
                self._save_editor_choice(dialog.chosen())
        if self.popout is None:
            self.popout = NotesPopout(self)
            self.popout.state.setObjectName("noteState")
        self.popout.subject.setText(self.subject.text())
        self.popout.state.setText(self.state.text())
        self.popout.text.setReadOnly(not self.text.isEnabled())
        choice = self._editor_choice()
        self.popout.external_button.setVisible(choice not in (None, note_editors.BUILT_IN))
        self.popout.external_button.setEnabled(self.text.isEnabled())
        self.popout.show()
        self.popout.raise_()
        self.popout.activateWindow()

    def is_popped_out(self) -> bool:
        """True while the pop-out editor is open."""
        return self.popout is not None and self.popout.isVisible()

    def open_external(self) -> None:
        """Open this note in the chosen text editor, on a private copy that is watched for saves."""
        if self._key is None:
            return
        self.save()
        choice = self._editor_choice() or note_editors.BUILT_IN
        editor = note_editors.editor_by_id(choice) if choice != note_editors.BUILT_IN else None
        if editor is None:
            self._set_state("No text editor is chosen or it is not installed: choose one in File > Settings.",
                            error=True)
            return
        text = self.text.toPlainText()
        try:
            path = note_editors.edit_file_for(self._key, text)
            note_editors.open_in_editor(editor, path)
        except (OSError, services.YTMusicWrapperError) as exc:
            self._set_state(f"The text editor could not be opened: {exc}", error=True)
            self._report(f"Notes: the text editor could not be opened: {exc}", True)
            return
        self._edit_files[self._key] = path
        self._edit_seen[self._key] = (text, self._expected if self._expected is not None else 0.0)
        for watched in (str(path), str(path.parent)):
            if watched not in self._watcher.files() + self._watcher.directories():
                self._watcher.addPath(watched)
        self._set_state(f"Open in {editor.label}: save there and the note here follows.")

    def _edit_dir_changed(self, _folder: str) -> None:
        """An editor saved by replacing the file (a new file): watch the new one, then read it."""
        for path in self._edit_files.values():
            if path.exists() and str(path) not in self._watcher.files():
                self._watcher.addPath(str(path))
        self._edit_timer.start()

    def _take_edit_file(self) -> None:
        """The editor's writes have settled: take every copy that changed.

        The copy of the note shown goes into the box (then saved as usual). A
        copy of another note (you saved in the editor after clicking something
        else) is saved straight to notes.json, but only over the version it was
        opened on: if that note changed since, nothing is replaced and you are
        told (your text stays in the editor's copy).
        Called by: the settle timer, close_editing().
        """
        for watched in self._edit_files.values():   # a file replaced by a save is a new file: watch it again
            if watched.exists() and str(watched) not in self._watcher.files():
                self._watcher.addPath(str(watched))
        for key, path in list(self._edit_files.items()):
            try:
                text = note_editors.read_edit_file(path)
            except services.YTMusicWrapperError as exc:
                if key == self._key:
                    self._set_state(f"Not taken from the text editor: {exc}", error=True)
                self._report(f"Notes: not taken from the text editor ({key}): {exc}", True)
                continue
            seen, base = self._edit_seen.get(key, ("", 0.0))
            if text is None or text == seen:
                continue
            if key == self._key:
                self._edit_seen[key] = (text, base)
                if text != self.text.toPlainText():
                    self.text.setPlainText(text)    # counts as typing: saved after the usual pause
                    self._set_state("Taken from the text editor; saving ...")
                continue
            try:
                saved = services.note_set(key, text, expected=base)
            except services.YTMusicWrapperError as exc:
                self._report(f"Notes: your text editor's save of {key} was not taken: {exc}", True)
                continue
            self._edit_seen[key] = (text, saved.updated if saved else 0.0)
            self.note_saved.emit(key)
            self._report(f"Notes: {key} saved from the text editor.", False)

    def reload(self) -> None:
        """Show the note again from notes.json (it was changed by an import). Called by: MainWindow."""
        self.save()
        self._key = None
        self._load()

    def close_editing(self) -> None:
        """The window closes: take the editors' last saves, save, close the pop-out, delete the copies."""
        self._edit_timer.stop()
        self._take_edit_file()                     # a save made in the editor just before closing counts
        self.save()
        if self.popout is not None:
            self.popout.close()
        note_editors.remove_edit_files()

    # ---- for the tests ---------------------------------------------------

    def current_key(self) -> Optional[str]:
        """The key of the note shown (None: none)."""
        return self._key

    def is_saving_pending(self) -> bool:
        """True while typed text waits to be saved."""
        return self._dirty and self._timer.isActive()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Escape leaves the box (the note is saved as usual)."""
        if event.key() == Qt.Key.Key_Escape:
            self.save()
            self.text.clearFocus()
            return
        super().keyPressEvent(event)
