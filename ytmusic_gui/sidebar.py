"""ytmusic_gui/sidebar.py: Sidebar, the page list on the left and the window's one login (14.2.0).

    YouTube Music
    14.2.0
    > Listen
      Downloads (2)          the number of download questions waiting
      Logins
      Browse
      Help

    Login for this window
    [Anonymous first (default) v]
    Used by Play, Play queue and Download.

    Notes  [the row selected v]    your note on the item selected (14.3.2;
    ...                            notes_box.py), added by MainWindow

The login box replaces the three per-action login lists of 14.1.x (Play,
Play queue and Download each had one, under "More options"). It is the
GUI's --cookies: chosen once, used by every action that can take a login.
Anonymous first stays the default, and nothing chosen here is saved: the
saved "Default login" (the Logins page) is a different thing, offered only
after a sign-in error.
"""

from typing import Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QListWidget, QVBoxLayout, QWidget

from ytmusic_cli import services

from .common import LoginBox, plain_label
from .icons import make_icon

# The pages, in order: (name, icon kind in icons.py).
PAGES: tuple[tuple[str, str], ...] = (
    ("Listen", "listen"), ("Downloads", "downloads"), ("Logins", "logins"), ("Browse", "browse"),
    ("Help", "help"),
)
LISTEN, DOWNLOADS, LOGINS, BROWSE, HELP = range(len(PAGES))
_WIDTH = 210              # pixels: wide enough for "Downloads (99)" and the login box


class Sidebar(QWidget):
    """The page list and the login box.

    Signal:
        page_chosen(index)   a page was picked (click, arrow keys or select())
    """

    page_chosen = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """Pages first, the login box at the bottom. Starts on Listen."""
        super().__init__(parent)
        self.setFixedWidth(_WIDTH)
        self.pages = QListWidget()
        self.pages.setObjectName("sidebar")            # theme.py styles it by this name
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
        # The page list is only as tall as its rows, so the Notes box below gets the rest.
        rows = self.pages.sizeHintForRow(0) * self.pages.count() + 2 * self.pages.frameWidth() + 4
        self.pages.setFixedHeight(max(rows, 120))

        self.pages.currentRowChanged.connect(self.page_chosen.emit)
        self.pages.setCurrentRow(LISTEN)

    def add_notes(self, box: QWidget) -> None:
        """Put the Notes box at the bottom, taking the height left. Called by: MainWindow."""
        self._layout.addSpacing(10)
        self._layout.addWidget(box, 1)

    def _paint_icons(self) -> None:
        """(Re)draw the page icons in the palette's colours (the selected page's in the accent's text colour)."""
        pal = self.palette()
        text = pal.color(QPalette.ColorRole.WindowText)
        off = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        on_accent = pal.color(QPalette.ColorRole.HighlightedText)
        for index, (_name, kind) in enumerate(PAGES):
            item = self.pages.item(index)
            if item is not None:
                item.setIcon(make_icon(kind, text, off, selected=on_accent))

    def changeEvent(self, event: QEvent) -> None:
        """The theme (palette) changed: redraw the icons in the new colours."""
        if event.type() == QEvent.Type.PaletteChange:
            self._paint_icons()
        super().changeEvent(event)

    def select(self, index: int) -> None:
        """Show page `index` (as if it was clicked). Called by: MainWindow's menu and shortcuts."""
        self.pages.setCurrentRow(index)

    def current(self) -> int:
        """The page shown now."""
        return self.pages.currentRow()

    def set_count(self, index: int, count: int) -> None:
        """Show a count after a page's name ("Downloads (2)"); 0 shows the name alone."""
        name = PAGES[index][0]
        item = self.pages.item(index)
        if item is not None:
            item.setText(f"{name} ({count})" if count else name)

    def text(self, index: int) -> str:
        """A page's name as shown now (with its count). Called by: the tests."""
        item = self.pages.item(index)
        return item.text() if item is not None else ""
