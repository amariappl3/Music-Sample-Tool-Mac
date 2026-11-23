"""ytmusic_gui/browse_panel.py: BrowsePanel, the Browse page (14.1.0).

    Look up: [Song v] [ ID or link ............. ] tracks [100] [Look up]
    Suggest: [ start of a search ..... ] [Suggest]
    Charts:  country [US] [Charts]
    (the answer, as plain text)

The terminal's lookup commands, in the window: song, album, artist,
playlist (--limit), lyrics, related (--limit), suggest, and charts
(--country). The answer is the same text the terminal prints: the lyrics,
the suggestions one per line, and JSON for the others. It is shown as
plain text only, so nothing in it can format itself or open a link.
"""

from typing import Callable, Optional

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from ytmusic_cli import services
from ytmusic_cli.constants import _MAX_LIMIT, _MAX_QUERY

from .common import clean, number_box, plain_label, text_box
from .workers import JobRunner

# The --limit default of the lookups that take one (as on the command line).
_LIMIT_DEFAULT = {"playlist": 100, "related": 25}


class BrowsePanel(QWidget):
    """Look up a song, album, artist, playlist, lyrics or related tracks; suggestions; charts."""

    def __init__(self, work: JobRunner, report: Callable[[str, bool], None],
                 parent: Optional[QWidget] = None) -> None:
        """`work` runs the lookups; `report(message, is_error)` shows problems."""
        super().__init__(parent)
        self._work, self._report = work, report
        self._client: Optional[services.YouTubeMusic] = None

        self.what = QComboBox()
        for what in services.LOOKUPS:
            self.what.addItem(what.capitalize(), what)
        self.target = text_box("An ID or a YouTube Music link")
        self.limit = number_box(1, _MAX_LIMIT, 100)
        self.limit.setToolTip("How many tracks, for a playlist or related tracks (--limit)")
        self.lookup_button = QPushButton("Look up")
        self.words = text_box("The start of a search", _MAX_QUERY)
        self.suggest_button = QPushButton("Suggest")
        self.country = text_box("US", 8)
        self.country.setText("US")
        self.charts_button = QPushButton("Charts")
        self.answer = QPlainTextEdit()
        self.answer.setReadOnly(True)

        rows: list[tuple[str, list[QWidget]]] = [
            ("Look up:", [self.what, self.target, plain_label("tracks"), self.limit, self.lookup_button]),
            ("Suggest:", [self.words, self.suggest_button]),
            ("Charts:", [plain_label("country (ZZ = worldwide)"), self.country, self.charts_button]),
        ]
        layout = QVBoxLayout(self)
        for label, widgets in rows:
            row = QHBoxLayout()
            row.addWidget(plain_label(label))
            for widget in widgets:
                row.addWidget(widget, 1 if widget in (self.target, self.words) else 0)
            layout.addLayout(row)
        layout.addWidget(self.answer, 1)

        self.what.currentIndexChanged.connect(self._kind_changed)
        self.lookup_button.clicked.connect(self.look_up)
        self.target.returnPressed.connect(self.look_up)
        self.suggest_button.clicked.connect(self.suggest)
        self.words.returnPressed.connect(self.suggest)
        self.charts_button.clicked.connect(self.charts)
        self._kind_changed()
        self.set_ready(None)

    def set_ready(self, client: Optional[services.YouTubeMusic]) -> None:
        """Called by MainWindow once the YouTube Music client is ready (None: not yet)."""
        self._client = client
        for button in (self.lookup_button, self.suggest_button, self.charts_button):
            button.setEnabled(client is not None)

    def _kind_changed(self, *_args: object) -> None:
        """--limit only counts for playlist and related; show their default."""
        what = str(self.what.currentData())
        self.limit.setEnabled(what in _LIMIT_DEFAULT)
        self.limit.setValue(_LIMIT_DEFAULT.get(what, 100))

    def _show(self, work: Callable[[], str], label: str) -> None:
        """Run `work` on the work runner and show its text (or the problem)."""
        self.answer.setPlainText(f"{label} ...")

        def failed(message: str, bug: bool) -> None:
            self.answer.setPlainText("")
            self._report(message, True)

        self._work.submit(work, self.answer.setPlainText, failed, label)

    def look_up(self) -> None:
        """song|album|artist|playlist|lyrics|related ID_OR_URL [--limit N]."""
        client, target = self._client, clean(self.target.text())
        if client is None or not target:
            return
        what = str(self.what.currentData())
        limit = self.limit.value() if what in _LIMIT_DEFAULT else None
        self._show(lambda: services.lookup(client, what, target, limit), f"Looking up the {what}")

    def suggest(self) -> None:
        """suggest QUERY: one suggestion per line."""
        client, words = self._client, clean(self.words.text(), _MAX_QUERY)
        if client is None or not words:
            return
        self._show(lambda: "\n".join(services.suggest(client, words)) or "No suggestions.",
                   "Asking for suggestions")

    def charts(self) -> None:
        """charts --country CODE."""
        client, country = self._client, clean(self.country.text(), 8) or "US"
        if client is not None:
            self._show(lambda: services.charts(client, country), "Reading the charts")
