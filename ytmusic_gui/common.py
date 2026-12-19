"""ytmusic_gui/common.py: small helpers the panels share.

Overview: Beginner Guide, chapter "ytmusic_gui/common.py".
"""

from typing import Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QGuiApplication, QKeyEvent, QPaintEvent, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame, QLabel,
    QLineEdit, QListView, QListWidget, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout,
    QWidget,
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


# Popups (a download's question, a login choice, a sign-in prompt) open at a reading width and never larger
# than a share of the screen they are on. Their text comes from elsewhere (a track title, yt-dlp's reason, a
# login's name) and is often one long line: unwrapped, it stretched a dialog past the screen's edge.
_DIALOG_WIDTH = 560              # pixels: the width a popup opens at, when the screen allows it
_DIALOG_SCREEN_SHARE = 0.8       # a popup never takes more than this share of its screen's width or height
_DIALOG_TEXT_SHARE = 0.4         # the question may take this share of the screen's height, then it scrolls
_DIALOG_LIST_ROWS = 8            # a list of choices shows at most this many rows before it scrolls


def _screen_size(widget: Optional[QWidget]) -> QSize:
    """The usable size of the screen `widget` is on (the main screen when it has none yet).

    Falls back to 1024 x 768 when Qt knows no screen at all, so the sizes below stay sensible.
    Called by: fit_dialog(), dialog_text(), _dialog_width().
    """
    screen = widget.screen() if widget is not None else None
    screen = screen or QGuiApplication.primaryScreen()
    return screen.availableGeometry().size() if screen is not None else QSize(1024, 768)


def _dialog_width(widget: Optional[QWidget]) -> int:
    """The width a popup opens at: _DIALOG_WIDTH, narrower on a screen too small for it.

    Called by: fit_dialog(), dialog_text().
    """
    return min(_DIALOG_WIDTH, int(_screen_size(widget).width() * _DIALOG_SCREEN_SHARE))


def dialog_text(text: str, parent: Optional[QWidget]) -> QScrollArea:
    """A popup's question: plain text (plain_label), wrapped at the popup's width, scrolling when very long.

    The text can be selected and copied (an error message, a file name). The scroll area takes the text's
    full height up to _DIALOG_TEXT_SHARE of the screen, so a short question never gets a scroll bar.
    Called by: ask_choice(), bridge.QtUI.show_dialog().
    """
    label = plain_label(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    area = QScrollArea()
    area.setWidget(label)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    # The dialog's own margins (about 11 px a side) and a scroll bar's width are left for.
    needed = label.heightForWidth(_dialog_width(parent) - 40) + 4
    area.setMinimumHeight(min(needed, int(_screen_size(parent).height() * _DIALOG_TEXT_SHARE)))
    area.setMaximumHeight(needed)
    return area


def choice_list(options: list[str], current: int) -> QListWidget:
    """The list of choices in a popup: each choice wrapped (never one wide line), at most _DIALOG_LIST_ROWS tall.

    Called by: ask_choice(), bridge.QtUI.show_dialog().
    """
    choices = QListWidget()
    choices.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    choices.setWordWrap(True)
    choices.setResizeMode(QListView.ResizeMode.Adjust)
    choices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    for option in options:
        choices.addItem(_clamp_text(option, 300))
    choices.setCurrentRow(current)
    row = choices.fontMetrics().lineSpacing() + 6
    choices.setMaximumHeight(row * 2 * min(max(len(options), 1), _DIALOG_LIST_ROWS) + 6)
    return choices


def fit_dialog(dialog: QDialog) -> None:
    """Size `dialog` before it is shown: _DIALOG_WIDTH wide (less on a small screen), its height from its
    contents, and never more than _DIALOG_SCREEN_SHARE of the screen. The user can still make it larger.

    Called by: ask_choice(), bridge.QtUI.show_dialog(), UploadDialog.__init__().
    """
    screen = _screen_size(dialog.parentWidget() or dialog)
    width = _dialog_width(dialog.parentWidget() or dialog)
    dialog.setMinimumWidth(min(width, 360))
    dialog.resize(width, min(dialog.sizeHint().height(), int(screen.height() * _DIALOG_SCREEN_SHARE)))


def format_time(seconds: Optional[float]) -> str:
    """Seconds as "m:ss" or "h:mm:ss"; "--:--" when unknown.

    Called by: PlayerBar.show_status(), PlayerBar.__init__().
    """
    if seconds is None:
        return "--:--"
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def ask_yes_no(parent: QWidget, title: str, text: str) -> bool:
    """Ask a yes/no question; True only for an explicit Yes (closing the dialog is No).

    The text is shown as plain text (see plain_label()). QMessageBox wraps its own text and keeps to the
    screen, so it needs no fit_dialog().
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
    Called by: DownloadsPanel.answer_selected(), LoginsPanel.log_out(), LoginsPanel.remove_profile().
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setModal(True)
    layout = QVBoxLayout(dialog)
    layout.addWidget(dialog_text(text, parent))
    choices = choice_list(options, 0)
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
    fit_dialog(dialog)
    accepted = bool(dialog.exec())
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


class DeferredRefresh:
    """Mixin for a panel with refresh() and a `_again` flag (a refresh that waited for the poller).

    When the poller is free again (_poll_idle with busy False), a refresh that
    had to wait runs now. Used by: DownloadsPanel, PlayerBar, QueuePanel.
    """

    _again: bool

    def refresh(self) -> None:
        """Redraw this panel from the current state. Each panel overrides this.

        Called by: DeferredRefresh._poll_idle() (each panel's own refresh method replaces this default).
        """
        raise NotImplementedError

    def _poll_idle(self, busy: bool) -> None:
        """The poller is free again: run a refresh that had to wait.

        Called by: Qt (a slot connected in DownloadsPanel.__init__(), PlayerBar.__init__(), QueuePanel.__init__()).
        """
        if not busy and self._again:
            self.refresh()


class ThemedWidget(QWidget):
    """A widget with icons that must be redrawn when the light/dark theme changes.

    Qt sends a PaletteChange event when the theme changes; icons drawn in the old
    colours would then be hard to see. A subclass defines _paint_icons() (draw
    every icon from the current palette) and calls it once when it is built.
    Used by: Sidebar, PlayerBar.
    """

    def _paint_icons(self) -> None:
        """Redraw this panel's icons. Each panel overrides this.

        Called by: PlayerBar.__init__(), Sidebar.__init__(), ThemedWidget.changeEvent().
        """
        raise NotImplementedError

    def changeEvent(self, event: QEvent) -> None:
        """The theme (palette) changed: redraw the icons in the new colours.

        Called by: Qt, when the widget's palette or style changes.
        """
        if event.type() == QEvent.Type.PaletteChange:
            self._paint_icons()
        super().changeEvent(event)


class OptionsSection(QWidget):
    """A "More options" button and, under it, a group of options it shows or hides.

    The options are the command line's for that action; they start hidden
    so the window stays simple. Add rows with add_row(label, widget).
    """

    def __init__(self, title: str = "More options", parent: Optional[QWidget] = None) -> None:
        """The button starts closed ("More options ▸").

        Called by: DownloadsPanel._build_widgets(), LoginsPanel._build_widgets(), QueuePanel.__init__(),
        SearchPanel.__init__().
        """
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
        """Add one option: a plain-text label and its widget.

        Called by: DownloadsPanel._build_widgets(), LoginsPanel._build_layout(), QueuePanel.__init__(),
        SearchPanel.__init__().
        """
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
        """Starts with the two fixed entries; set_choices() adds the rest.

        Called by: Sidebar.__init__().
        """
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
        """None for "anonymous first", else the login text (as --cookies takes it).

        Read by: MainWindow._create_panels().
        """
        data = self.currentData()
        return str(data) if data is not None else None


class HintList(QListWidget):
    """A one-choice list that, while empty, shows a short hint in its middle.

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
        """Single selection; `hint` is shown while the list has no rows.

        Called by: BrowsePanel.__init__(), ConvertPanel._build_widgets(), DownloadsPanel._build_widgets(),
        QueuePanel.__init__(), ResultsView.__init__(), UploadDialog._build_widgets().
        """
        super().__init__(parent)
        self._hint = hint
        self.space_plays = False
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Space (no Ctrl/Shift/Alt) -> space_pressed, when space_plays; every other key as usual.

        Called by: Qt, for each key pressed while this widget has the focus.
        """
        if (self.space_plays and event.key() == Qt.Key.Key_Space
                and event.modifiers() == Qt.KeyboardModifier.NoModifier):
            self.space_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def set_hint(self, hint: str) -> None:
        """Show `hint` while the list is empty.

        Called by: BrowsePanel.suggest(), ConvertPanel.start(), ResultsView._fill().
        """
        if hint != self._hint:
            self._hint = hint
            self.viewport().update()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw the rows; with none, the hint (word-wrapped, centred).

        Called by: Qt, whenever the widget has to be drawn.
        """
        super().paintEvent(event)
        if self.count() or not self._hint:
            return
        painter = QPainter(self.viewport())
        painter.setPen(self.palette().color(QPalette.ColorRole.PlaceholderText))
        area = self.viewport().rect().adjusted(24, 24, -24, -24)
        painter.drawText(area, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), self._hint)
        painter.end()


def primary(button: QPushButton) -> QPushButton:
    """Mark `button` as the main action of its row; theme.py colours it lavender. Returns it.

    Called by: ConvertPanel._build_widgets(), DownloadsPanel._build_widgets(), QueuePanel.__init__(),
    ResultsView.__init__(), SearchPanel.__init__().
    """
    button.setProperty("primary", True)
    return button
