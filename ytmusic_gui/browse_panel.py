"""ytmusic_gui/browse_panel.py: BrowsePanel, the Browse page (14.1.0; lists since 14.3.1).

    Look up: [Playlist v] [ ID or link ............. ] tracks [100] [Look up]
    Suggest: [ start of a search ..... ] [Suggest]
    Charts:  country [US] [Charts]
    [ ] Show the raw answer (as the terminal prints it)
    (rows you can act on, or the lyrics / suggestions)

The terminal's lookup commands, in the window: song, album, artist,
playlist (--limit), lyrics, related (--limit), suggest, and charts
(--country). Since 14.3.1 their answers are rows, as on the Listen page
(a ResultsView): Play, Add to queue, Download, Open (an album, playlist or
artist: list what it holds; Back returns), and Add all / Download all for
a whole album or playlist. Lyrics are text. Suggestions are a list:
double-click one to search for it on the Listen page.

"Show the raw answer" gives the old view: the same text the terminal
prints (JSON). Everything is shown as plain text only, so nothing in it can
format itself or open a link.
"""

from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QListWidgetItem, QPlainTextEdit, QPushButton, QStackedWidget,
    QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import _MAX_LIMIT, _MAX_QUERY

from .common import HintList, clean, number_box, plain_label, text_box
from .results_view import ResultsView
from .workers import CANCELLED, JobRunner

# The --limit default of the lookups that take one (as on the command line).
_LIMIT_DEFAULT = {"playlist": 100, "related": 25}
_EMPTY_HINT = ("Look up a link or ID, or press Charts.\n"
               "Double-click a song to play it, or an album, playlist or artist to see what it holds.")
# The three things the answer area can show (QStackedWidget pages).
_ROWS, _TEXT, _SUGGESTIONS = 0, 1, 2


class BrowsePanel(QWidget):
    """Look up a song, album, artist, playlist, lyrics or related tracks; suggestions; charts.

    Signals (MainWindow connects them to the Listen page and the Downloads page):
        view.play_requested / view.add_requested / view.download_requested
                                         the rows' buttons (see ResultsView)
        search_requested(words)          a suggestion was double-clicked
    """

    search_requested = Signal(str)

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
        self.raw = QCheckBox("Show the raw answer (as the terminal prints it)")
        self.raw.setToolTip("The text `song`, `album`, `playlist` ... and `charts` print in a terminal (JSON)")
        self.view = ResultsView(_EMPTY_HINT)
        self.answer = QPlainTextEdit()
        self.answer.setReadOnly(True)
        self.suggestions = HintList("No suggestions yet.")
        self.suggestions.setToolTip("Double-click a suggestion to search for it on the Listen page")
        self.area = QStackedWidget()
        for page in (self.view, self.answer, self.suggestions):     # _ROWS, _TEXT, _SUGGESTIONS
            self.area.addWidget(page)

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
        layout.addWidget(self.raw)
        layout.addWidget(self.area, 1)

        self.what.currentIndexChanged.connect(self._kind_changed)
        self.lookup_button.clicked.connect(self.look_up)
        self.target.returnPressed.connect(self.look_up)
        self.suggest_button.clicked.connect(self.suggest)
        self.words.returnPressed.connect(self.suggest)
        self.charts_button.clicked.connect(self.charts)
        self.view.open_requested.connect(self.open_target)
        self.suggestions.itemDoubleClicked.connect(self._suggestion_chosen)
        self._kind_changed()
        self.set_ready(None)

    def set_ready(self, client: Optional[services.YouTubeMusic]) -> None:
        """Called by MainWindow once the YouTube Music client is ready (None: not yet)."""
        self._client = client
        for button in (self.lookup_button, self.suggest_button, self.charts_button):
            button.setEnabled(client is not None)
        self.view.set_ready(client is not None)

    def _kind_changed(self, *_args: object) -> None:
        """--limit only counts for playlist and related; show their default."""
        what = str(self.what.currentData())
        self.limit.setEnabled(what in _LIMIT_DEFAULT)
        self.limit.setValue(_LIMIT_DEFAULT.get(what, 100))

    # ---- running a lookup -------------------------------------------------

    def _failed(self, message: str, bug: bool) -> None:
        """A lookup did not work: say so in the heading and in the log."""
        self.view.heading.setText("Cancelled." if message.startswith(CANCELLED) else "That did not work.")
        self.answer.setPlainText("")
        self._report(message, True)

    def _show_text(self, work: Callable[[], str], label: str) -> None:
        """Run `work` on the work runner and show its text (lyrics, the raw answer)."""
        self.area.setCurrentIndex(_TEXT)
        self.answer.setPlainText(f"{label} ...")
        self._work.submit(work, self.answer.setPlainText, self._failed, label, discard_on_esc=True)

    def _show_rows(self, work: Callable[[], services.Listing], label: str, *, remember: bool = False) -> None:
        """Run `work` on the work runner and show its rows (with the "In library" marks)."""
        client = self._client
        if client is None:
            return
        self.area.setCurrentIndex(_ROWS)
        before = self.view.snapshot()           # for Back, taken before the heading changes
        self.view.heading.setText(f"{label} ...")

        def rows() -> tuple[services.Listing, set[str]]:
            listing = work()
            return listing, services.in_library(client, listing.results)

        def done(value: tuple[services.Listing, set[str]]) -> None:
            if remember:
                self.view.remember(before)
            else:
                self.view.forget()
            self.view.show_listing(*value)

        self._work.submit(rows, done, self._failed, label, discard_on_esc=True)

    def look_up(self) -> None:
        """song|album|artist|playlist|lyrics|related ID_OR_URL [--limit N]."""
        client, target = self._client, clean(self.target.text())
        if client is None or not target:
            return
        what = str(self.what.currentData())
        limit = self.limit.value() if what in _LIMIT_DEFAULT else None
        if what == "lyrics" or self.raw.isChecked():
            self._show_text(lambda: services.lookup(client, what, target, limit), f"Looking up the {what}")
        else:
            self._show_rows(lambda: services.lookup_listing(client, what, target, limit),
                            f"Looking up the {what}")

    def open_target(self, target: str, title: str = "") -> None:
        """Open (or double-click) on an album, playlist or artist row: list what it holds; Back returns."""
        client = self._client
        if client is not None:
            limit = self.limit.value()
            self._show_rows(lambda: services.open_link(client, target, limit), f"Opening {title or target!r}",
                            remember=True)

    def suggest(self) -> None:
        """suggest QUERY: the suggestions as a list (double-click one to search for it)."""
        client, words = self._client, clean(self.words.text(), _MAX_QUERY)
        if client is None or not words:
            return
        self.area.setCurrentIndex(_SUGGESTIONS)
        self.suggestions.clear()
        self.suggestions.set_hint("Asking for suggestions ...")

        def done(found: list[str]) -> None:
            self.suggestions.set_hint("No suggestions.")
            for text in found:
                self.suggestions.addItem(QListWidgetItem(text))

        self._work.submit(lambda: services.suggest(client, words), done, self._failed,
                          "Asking for suggestions", discard_on_esc=True)

    def _suggestion_chosen(self, item: QListWidgetItem) -> None:
        """Double-click on a suggestion: search for it on the Listen page (search_requested)."""
        words = clean(item.text(), _MAX_QUERY)
        if words:
            self.search_requested.emit(words)

    def charts(self) -> None:
        """charts --country CODE."""
        client, country = self._client, clean(self.country.text(), 8) or "US"
        if client is None:
            return
        if self.raw.isChecked():
            self._show_text(lambda: services.charts(client, country), "Reading the charts")
        else:
            self._show_rows(lambda: services.charts_listing(client, country), "Reading the charts")
