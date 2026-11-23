"""ytmusic_gui/common.py: small helpers the panels share.

plain_label()  a QLabel that never reads its text as HTML
format_time()  seconds -> "3:07" (or "1:02:03")
ask_yes_no()   a yes/no question in a dialog, with plain text
ask_choice()   pick one item from a list in a dialog, optionally with a checkbox
clean()        what was typed or pasted: control characters removed, cut to a limit
text_box()     a one-line text box with a length limit (pasted text is limited too)
OptionsSection a "More options" button that shows or hides a group of options
LoginBox       pick the login for one action (like --cookies): anonymous first by default
number_box()   a whole-number box with a range (like --limit, --index)
HintList       a list that shows a hint while it is empty (14.2.0)
primary()      mark a button as the main one of its row (lavender; theme.py)
"""

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeyEvent, QPaintEvent, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
    QLineEdit, QListWidget, QMessageBox, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from ytmusic_cli.constants import _MAX_INPUT
from ytmusic_cli.hardening import _clamp_text


def plain_label(text: str = "", *, stretch: bool = False) -> QLabel:
    """A QLabel that shows `text` exactly as written, never as HTML.

    QLabel's default ("AutoText") guesses: text that looks like HTML is
    drawn as HTML, so a track titled "<img src=...>" could load an image or
    change the layout. Plain text cannot. With `stretch`, a long text does
    not widen the window (the label just gets cut off).
    Called by: every panel that shows text from YouTube or from files.
    """
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setOpenExternalLinks(False)
    label.setText(text)
    if stretch:
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def format_time(seconds: Optional[float]) -> str:
    """Seconds as "m:ss" or "h:mm:ss"; "--:--" when unknown.

    Called by: PlayerBar.show_status().
    """
    if seconds is None:
        return "--:--"
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def ask_yes_no(parent: QWidget, title: str, text: str) -> bool:
    """Ask a yes/no question; True only for an explicit Yes (closing the dialog is No).

    The text is shown as plain text (see plain_label()).
    Called by: QueuePanel (Clear, Clear all).
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.exec()
    # Ask which button was clicked (an enum compared with an enum). exec()'s own
    # return value is a plain number in PySide6, which need not equal the enum.
    return box.standardButton(box.clickedButton()) == QMessageBox.StandardButton.Yes


def ask_choice(parent: QWidget, title: str, text: str, options: list[str], *,
               check_text: str = "") -> Optional[tuple[int, bool]]:
    """Ask the user to pick one of `options`; None for Cancel.

        text        the question, shown as plain text above the list
        check_text  if given, a checkbox under the list (off at first)
    Returns (0-based index chosen, checkbox ticked). Every text is plain
    text: a question may hold a title or a file name from elsewhere.
    Called by: DownloadsPanel.answer_selected(), LoginsPanel.log_out().
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setModal(True)
    layout = QVBoxLayout(dialog)
    layout.addWidget(plain_label(text))
    choices = QListWidget()
    choices.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    for option in options:
        choices.addItem(_clamp_text(option, 300))        # list items are plain text
    choices.setCurrentRow(0)
    choices.itemDoubleClicked.connect(lambda _item: dialog.accept())
    layout.addWidget(choices)
    check: Optional[QCheckBox] = None
    if check_text:
        check = QCheckBox(check_text)
        layout.addWidget(check)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    accepted = bool(dialog.exec())          # 1 for OK, 0 for Cancel or closing it
    row, ticked = choices.currentRow(), check is not None and check.isChecked()
    dialog.deleteLater()
    if not accepted or row < 0:
        return None
    return row, ticked


def clean(text: str, limit: int = _MAX_INPUT) -> str:
    """What was typed or pasted, safe to use: control and invisible characters removed, cut to `limit`.

    A paste can carry characters a text box does not show (escape codes,
    text-direction marks, line breaks). The core checks its input again;
    this keeps such characters out of what the window sends and shows.
    Called by: every panel, before it uses what was typed.
    """
    return _clamp_text(text, limit).strip()


def text_box(placeholder: str = "", limit: int = _MAX_INPUT) -> QLineEdit:
    """A one-line text box that takes at most `limit` characters, typed or pasted.

    Called by: the panels, for every text they ask for.
    """
    box = QLineEdit()
    box.setMaxLength(limit)
    box.setPlaceholderText(placeholder)
    return box


def number_box(low: int, high: int, value: int) -> QSpinBox:
    """A whole-number box from `low` to `high`, starting at `value` (like --limit or --index).

    Called by: the panels' option groups.
    """
    box = QSpinBox()
    box.setRange(low, high)
    box.setValue(value)
    return box


class OptionsSection(QWidget):
    """A "More options" button and, under it, a group of options it shows or hides.

    The options are the command line's for that action; they start hidden
    so the window stays simple. Add rows with add_row(label, widget).
    """

    def __init__(self, title: str = "More options", parent: Optional[QWidget] = None) -> None:
        """The button starts closed ("More options ▸")."""
        super().__init__(parent)
        self._title = title
        self.toggle = QPushButton(f"{title} \u25b8")
        self.toggle.setCheckable(True)
        self.body = QWidget()
        self.form = QFormLayout(self.body)
        self.body.setVisible(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.toggle)
        layout.addWidget(self.body)
        self.toggle.toggled.connect(self.set_open)

    def set_open(self, open_: bool) -> None:
        """Show or hide the options. Called by: the button."""
        self.body.setVisible(open_)
        self.toggle.setText(f"{self._title} {'\u25be' if open_ else '\u25b8'}")

    def add_row(self, label: str, widget: QWidget) -> None:
        """Add one option: a plain-text label and its widget."""
        self.form.addRow(plain_label(label), widget)


class LoginBox(QComboBox):
    """Pick the login for one action, like --cookies. The first entry, anonymous first, is the default.

        "Anonymous first (default)"     no login up front; your saved login
                                        is offered only after a sign-in error
        "None (never use a login)"      --cookies none
        then every saved login, profile and browser (set_choices)
    value() is None for the default, else what --cookies would get.
    """

    _DEFAULT = "Anonymous first (default)"

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """Starts with the two fixed entries; set_choices() adds the rest."""
        super().__init__(parent)
        self.set_choices([])

    def set_choices(self, choices: list[tuple[str, str]]) -> None:
        """Offer `choices` ((label, value) from services.login_choices), keeping the current pick.

        Called by: MainWindow, whenever the Logins page has read them.
        """
        current = self.currentData()
        self.clear()
        self.addItem(self._DEFAULT, None)
        self.addItem("None (never use a login, never ask)", "none")
        for label, value in choices:
            if value != "none":
                self.addItem(label, value)
        index = self.findData(current) if current is not None else 0
        self.setCurrentIndex(max(index, 0))

    def value(self) -> Optional[str]:
        """None for "anonymous first", else the login text (as --cookies takes it)."""
        data = self.currentData()
        return str(data) if data is not None else None


class HintList(QListWidget):
    """A one-choice list that, while empty, shows a short hint in its middle (14.2.0).

    The hint is fixed text written by this program, drawn as plain text in
    the palette's placeholder colour. set_hint() changes it (e.g. "No
    results"). Called by: the search results, the queue, the download questions.

    Signal:
        space_pressed()   Space was pressed in the list, if `space_plays` is set
                          (MainWindow: play / pause). Handled here, not with a
                          QShortcut: Qt fires neither of two Space shortcuts on
                          two lists, and a window-wide one would take Space away
                          from a focused button.
    """

    space_pressed = Signal()

    def __init__(self, hint: str, parent: Optional[QWidget] = None) -> None:
        """Single selection; `hint` is shown while the list has no rows."""
        super().__init__(parent)
        self._hint = hint
        self.space_plays = False
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Space (no Ctrl/Shift/Alt) -> space_pressed, when space_plays; every other key as usual."""
        if (self.space_plays and event.key() == Qt.Key.Key_Space
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.space_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_hint(self, hint: str) -> None:
        """Show `hint` while the list is empty."""
        if hint != self._hint:
            self._hint = hint
            self.viewport().update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw the rows; with none, the hint (word-wrapped, centred)."""
        super().paintEvent(event)
        if self.count() or not self._hint:
            return
        painter = QPainter(self.viewport())
        painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
        area = self.viewport().rect().adjusted(24, 24, -24, -24)
        painter.drawText(area, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self._hint)
        painter.end()


def primary(button: QPushButton) -> QPushButton:
    """Mark `button` as the main action of its row; theme.py colours it lavender. Returns it."""
    button.setProperty("primary", True)
    return button
