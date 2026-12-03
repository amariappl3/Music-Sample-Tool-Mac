"""ytmusic_gui/sidebar.py: Sidebar, the page list on the left and the window's one login.

Overview: Beginner Guide, chapter "ytmusic_gui/sidebar.py".
"""

from typing import Optional

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QListWidget, QVBoxLayout, QWidget

from ytmusic_cli import services

from .common import LoginBox, ThemedWidget, plain_label
from .icons import make_icon

PAGES: tuple[tuple[str, str], ...] = (
    ("Listen", "listen"), ("Downloads", "downloads"), ("Logins", "logins"), ("Browse", "browse"),
    ("Convert", "convert"), ("Help", "help"),
)
LISTEN, DOWNLOADS, LOGINS, BROWSE, CONVERT, HELP = range(len(PAGES))
_WIDTH = 210              # pixels: wide enough for "Downloads (99)" and the login box


class Sidebar(ThemedWidget):
    """The page list and the login box.

    Signal:
        page_chosen(index)   a page was picked (click, arrow keys or select())
    """

    page_chosen = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """Pages first, the login box at the bottom. Starts on Listen.

        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self.setFixedWidth(_WIDTH)
        self.pages = QListWidget()
        self.pages.setObjectName("sidebar")
        self.pages.setIconSize(QSize(20, 20))
        self.pages.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pages.setAccessibleName("Pages")
        for name, _kind in PAGES:
            self.pages.addItem(name)
        self._paint_icons()
        self.login = LoginBox()
        self.login.setToolTip("The login Play, Play queue and Download use (--cookies). Anonymous first: "
                              "no login up front; your saved login is offered after a sign-in error.")
        self.login.setAccessibleName("Login for this window")

        title = plain_label("YouTube Music")
        title.setObjectName("pageTitle")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 12, 8, 12)
        layout.addWidget(title)
        layout.addWidget(plain_label(f"version {services.__version__}"))
        layout.addSpacing(6)
        layout.addWidget(self.pages)
        layout.addWidget(plain_label("Login for this window"))
        layout.addWidget(self.login)
        note = plain_label("Used by Play, Play queue and Download.")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._layout = layout
        rows = self.pages.sizeHintForRow(0) * self.pages.count() + 2 * self.pages.frameWidth() + 4
        self.pages.setFixedHeight(max(rows, 120))

        self.pages.currentRowChanged.connect(self.page_chosen.emit)
        self.pages.setCurrentRow(LISTEN)

    def add_notes(self, box: QWidget) -> None:
        """Put the Notes box at the bottom, taking the height left. Called by: MainWindow."""
        self._layout.addSpacing(10)
        self._layout.addWidget(box, 1)

    def _paint_icons(self) -> None:
        """(Re)draw the page icons in the palette's colours (the selected page's in the accent's text colour).

        Called by: Sidebar.__init__(), ThemedWidget.changeEvent().
        """
        pal = self.palette()
        text = pal.color(QPalette.ColorRole.WindowText)
        off = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        on_accent = pal.color(QPalette.ColorRole.HighlightedText)
        for index, (_name, kind) in enumerate(PAGES):
            item = self.pages.item(index)
            if item is not None:
                item.setIcon(make_icon(kind, text, off, selected=on_accent))

    def select(self, index: int) -> None:
        """Show page `index` (as if it was clicked). Called by: MainWindow's menu and shortcuts."""
        self.pages.setCurrentRow(index)

    def current(self) -> int:
        """The page shown now.

        Called by: the GUI tests (tests/test_14_gui.py); the program itself does not use it.
        """
        return self.pages.currentRow()

    def set_count(self, index: int, count: int) -> None:
        """Show a count after a page's name ("Downloads (2)"); 0 shows the name alone.

        Called by: MainWindow._show_waiting().
        """
        name = PAGES[index][0]
        item = self.pages.item(index)
        if item is not None:
            item.setText(f"{name} ({count})" if count else name)

    def text(self, index: int) -> str:
        """A page's name as shown now (with its count). Called by: the tests."""
        item = self.pages.item(index)
        return item.text() if item is not None else ""
