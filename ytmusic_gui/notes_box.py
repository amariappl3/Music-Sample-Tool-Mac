"""ytmusic_gui/notes_box.py: NotesBox, your note on the item you selected (14.3.2).

It sits at the bottom of the sidebar:

    Notes  [the row selected v]        <- or "the album shown" (when a list is open)
    Blue in Green  (song)
    +---------------------------+
    | great bass line at 2:10   |
    +---------------------------+
    Saved.

One click on a row (a search result, a track of an album or playlist, an
entry of the queue) shows that item's note; typing saves it about a second
after you stop (and when you pick something else, and when the window
closes). The notes are the terminal's too (`note`), in notes.json in the
settings folder: reading and saving are local and need no connection.

Errors are never quiet: a note that cannot be saved says so under the box
and in the message log, and your text stays in the box. If the same note
was saved somewhere else since it was shown (a terminal, another window),
it is not replaced: you are told, and your text stays for you to copy.
"""

from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from ytmusic_cli import services
from ytmusic_cli.notes import _MAX_NOTE_CHARS

from .common import plain_label

_SAVE_AFTER_MS = 900          # save this long after the last key press
_ROW, _LISTING = "row", "listing"


class NotesBox(QWidget):
    """The Notes box. MainWindow tells it what is selected (show_row) and what list is open (show_listing)."""

    def __init__(self, report: Callable[[str, bool], None], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._report = report
        # The two things a note can be for: (key, title, kind) of the row and of the list shown.
        self._targets: dict[str, Optional[tuple[str, str, str]]] = {_ROW: None, _LISTING: None}
        self._key: Optional[str] = None          # the note shown now
        self._title = ""
        self._expected: Optional[float] = None   # its `updated` when shown (0.0: none yet); None: not loaded
        self._dirty = False                      # typed since the last save
        self._filling = False                    # setPlainText() below is not typing

        self.target = QComboBox()
        self.target.setAccessibleName("Note for")
        self.target.setToolTip("Which item the note is for: the row you selected, or the album, "
                               "playlist or artist whose list is open")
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
        head.addWidget(plain_label("Notes"))
        head.addWidget(self.target, 1)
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
        self.target.currentIndexChanged.connect(lambda _i: self._load())
        self._fill_targets()

    # ---- what the note is for ---------------------------------------------

    def show_row(self, kind: str, item_id: str, title: str) -> None:
        """The selected row changed (kind, ID, title of the row; kind "" for no row)."""
        key = services.note_key_for(kind, item_id) if kind else None
        self._targets[_ROW] = (key, title, "song" if kind == "video" else kind) if key else None
        self._fill_targets(prefer=_ROW)

    def show_listing(self, listing: Optional[services.Listing]) -> None:
        """A list was opened (or None: a search, related tracks, charts, nothing open)."""
        key = services.note_key_for_listing(listing) if listing is not None else None
        self._targets[_LISTING] = (key, listing.title, listing.kind) if key and listing is not None else None
        self._fill_targets()

    def _fill_targets(self, prefer: Optional[str] = None) -> None:
        """Offer the targets there are; keep the chosen one (or `prefer`), then load its note."""
        current = self.target.currentData() if prefer is None else prefer
        self.target.blockSignals(True)
        self.target.clear()
        names = {_ROW: "the row selected", _LISTING: "the list shown"}
        for which in (_ROW, _LISTING):
            if self._targets[which] is not None:
                self.target.addItem(names[which], which)
        index = self.target.findData(current)
        self.target.setCurrentIndex(index if index >= 0 else 0)
        self.target.setVisible(self.target.count() > 1)
        self.target.blockSignals(False)
        self._load()

    # ---- showing and saving -------------------------------------------------

    def _load(self) -> None:
        """Save what was typed for the old item, then show the chosen item's note."""
        chosen = self._targets.get(self.target.currentData() or "") if self.target.count() else None
        key, title, kind = chosen if chosen is not None else (None, "", "")
        if key == self._key and key is not None:
            return                                # the same item: nothing to change
        self.save()
        self._key, self._title, self._expected = key, title, None
        self._filling = True
        try:
            if key is None:
                self.subject.setText("")
                self.text.setPlainText("")
                self.text.setPlaceholderText("Select a song, album, playlist or artist to write a note on it.")
                self.text.setEnabled(False)
                self._set_state("")
                return
            self.subject.setText(f"{title or key.split(':', 1)[1]}  ({kind})")
            # The subject's text (plain: a title is never read as HTML) names the item; the tooltip
            # is fixed text, since Qt draws a tooltip that looks like HTML as HTML.
            self.subject.setAccessibleDescription(key)
            self.text.setPlaceholderText("Your note (saved as you type; plain text)")
            try:
                note = services.note_get(key)
            except services.YTMusicWrapperError as exc:
                self.text.setPlainText("")
                self.text.setEnabled(False)          # never type into a note that cannot be saved
                self._set_state(str(exc), error=True)
                self._report(f"Notes: {exc}", True)
                return
            self.text.setEnabled(True)
            self.text.setPlainText(note.text if note else "")
            self._expected = note.updated if note else 0.0
            self._set_state("")
        finally:
            self._filling = False
            self._dirty = False

    def _typed(self) -> None:
        """A key was pressed in the box: save a moment after the typing stops."""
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
        self._set_state("Saved." if saved else "Note deleted (empty).")

    def _set_state(self, message: str, *, error: bool = False) -> None:
        """The line under the box: saved, not saved yet, or what went wrong (in the error colour)."""
        self.state.setText(message)
        if bool(self.state.property("error")) != error:
            self.state.setProperty("error", error)
            self.state.style().unpolish(self.state)      # a changed property is drawn only after a re-polish
            self.state.style().polish(self.state)

    def current_key(self) -> Optional[str]:
        """The key of the note shown (None: none). Called by: the tests."""
        return self._key

    def is_saving_pending(self) -> bool:
        """True while typed text waits to be saved. Called by: the tests."""
        return self._dirty and self._timer.isActive()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Escape leaves the box (the note is saved as usual)."""
        if event.key() == Qt.Key.Key_Escape:
            self.save()
            self.text.clearFocus()
            return
        super().keyPressEvent(event)
