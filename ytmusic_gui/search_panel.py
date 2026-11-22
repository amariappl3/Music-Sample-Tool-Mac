"""ytmusic_gui/search_panel.py: SearchPanel, the search box and its results.

    [ search words ............ ] [Everything v] [Search]
    results, one per line
    [Play]  [Add to queue]  [Download]

Double-clicking a song plays it; double-clicking an album or playlist adds
it to the queue. When a search finds nothing, the closest matches are
offered instead ("Did you mean").
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import _MAX_QUERY

from .common import plain_label
from .workers import JobRunner

# What the kind box offers, and the search kind each means (None: everything).
_KINDS = [("Everything", None), ("Songs", "songs"), ("Videos", "videos"), ("Albums", "albums"),
          ("Artists", "artists"), ("Playlists", "playlists")]
# How a result type is added to the queue (artists cannot be).
_QUEUE_KIND = {"song": "song", "video": "song", "album": "album", "playlist": "playlist"}
_PLAYABLE = ("song", "video")


def describe(result: services.SearchResult) -> str:
    """One line for the results list: "Song: Artist - Title (Album, 3:07)".

    The fields were already cleaned by the core; QListWidget shows plain text.
    Called by: SearchPanel.show_results().
    """
    who = ", ".join(a for a in result.artists if a)
    name = f"{who} - {result.title}" if who else result.title
    extra = ", ".join(x for x in (result.album, result.duration, result.year) if x)
    return f"{result.type.capitalize()}: {name}" + (f"  ({extra})" if extra else "")


class SearchPanel(QWidget):
    """The search box, the results list, and Play / Add to queue.

    Signals:
        queue_changed()                  something was added to the queue (the queue
                                         panel refreshes)
        download_requested(target, kind, title)
                                         Download was pressed (the Downloads tab
                                         queues it, in its chosen format)
    """

    queue_changed = Signal()
    download_requested = Signal(str, str, str)

    def __init__(self, work: JobRunner, report: Callable[[str, bool], None],
                 parent: QWidget | None = None) -> None:
        """`work` runs searches and actions; `report(message, is_error)` shows results."""
        super().__init__(parent)
        self._work, self._report = work, report
        self._client: Optional[services.YouTubeMusic] = None
        self._root: Optional[Path] = None

        self.words = QLineEdit()
        self.words.setPlaceholderText("Search YouTube Music")
        self.words.setMaxLength(_MAX_QUERY)
        self.kind = QComboBox()
        for label, _value in _KINDS:
            self.kind.addItem(label)
        self.search_button = QPushButton("Search")
        self.heading = plain_label("", stretch=True)
        self.results = QListWidget()
        self.results.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.play_button = QPushButton("Play")
        self.add_button = QPushButton("Add to queue")
        self.download_button = QPushButton("Download")
        self.download_button.setToolTip("Download into your library (format: see the Downloads tab)")

        top = QHBoxLayout()
        top.addWidget(self.words, 1)
        top.addWidget(self.kind)
        top.addWidget(self.search_button)
        actions = QHBoxLayout()
        actions.addWidget(self.play_button)
        actions.addWidget(self.add_button)
        actions.addWidget(self.download_button)
        actions.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.heading)
        layout.addWidget(self.results, 1)
        layout.addLayout(actions)

        self.words.returnPressed.connect(self.search)
        self.search_button.clicked.connect(self.search)
        self.play_button.clicked.connect(self.play_selected)
        self.add_button.clicked.connect(self.add_selected)
        self.download_button.clicked.connect(self.download_selected)
        self.results.itemDoubleClicked.connect(self._double_clicked)
        self.results.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.set_ready(None, None)

    def set_ready(self, client: Optional[services.YouTubeMusic], root: Optional[Path]) -> None:
        """Called by MainWindow once the YouTube Music client is ready (None: not yet)."""
        self._client, self._root = client, root
        for widget in (self.words, self.kind, self.search_button):
            widget.setEnabled(client is not None)
        self._update_buttons()

    def selected(self) -> Optional[services.SearchResult]:
        """The result selected in the list, or None."""
        item = self.results.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_buttons(self) -> None:
        """Play only for songs and videos; Add and Download for anything but artists."""
        chosen = self.selected() if self._client is not None else None
        self.play_button.setEnabled(chosen is not None and chosen.type in _PLAYABLE)
        self.add_button.setEnabled(chosen is not None and chosen.type in _QUEUE_KIND)
        self.download_button.setEnabled(chosen is not None and chosen.type in _QUEUE_KIND)

    # ---- searching ------------------------------------------------------

    def search(self) -> None:
        """Search for the words in the box (on the work runner)."""
        words = self.words.text().strip()
        client = self._client
        if not words or client is None:
            return
        kind = _KINDS[self.kind.currentIndex()][1]
        self.heading.setText(f"Searching for {words!r} ...")
        self.search_button.setEnabled(False)

        def work() -> tuple[list[services.SearchResult], list[services.SearchResult]]:
            """Search; when nothing is found, also look for close matches."""
            found = services.search(client, words, kind, limit=25)
            return found, ([] if found else services.did_you_mean(client, words, kind))

        def failed(message: str, bug: bool) -> None:
            self.search_button.setEnabled(True)
            self.heading.setText("Search failed.")
            self._report(message, True)

        self._work.submit(work, lambda found: self.show_results(words, *found), failed, "Search")

    def show_results(self, words: str, found: list[services.SearchResult],
                     close: list[services.SearchResult]) -> None:
        """Fill the list with `found`, or with the close matches `close` when nothing was found."""
        self.search_button.setEnabled(True)
        self.results.clear()
        shown = found or close
        if found:
            self.heading.setText(f"{len(found)} result(s) for {words!r}")
        elif close:
            self.heading.setText(f"No results for {words!r}. Did you mean:")
        else:
            self.heading.setText(f"No results for {words!r}.")
        for result in shown:
            item = QListWidgetItem(describe(result))
            item.setData(Qt.ItemDataRole.UserRole, result)   # the result itself travels with its line
            self.results.addItem(item)
        if shown:
            self.results.setCurrentRow(0)
        self._update_buttons()

    # ---- acting on a result --------------------------------------------

    def _double_clicked(self, _item: QListWidgetItem) -> None:
        """Play a song or video; add an album or playlist to the queue."""
        chosen = self.selected()
        if chosen is None:
            return
        if chosen.type in _PLAYABLE:
            self.play_selected()
        elif chosen.type in _QUEUE_KIND:
            self.add_selected()

    def play_selected(self) -> None:
        """Play the selected song now (queued after the current track if one is playing)."""
        chosen, client = self.selected(), self._client
        if chosen is None or client is None or chosen.type not in _PLAYABLE:
            return

        def done(outcome: services.PlayOutcome) -> None:
            if outcome.login_retry:
                self._report("The player was restarted with your saved login; it keeps "
                             "that login until it is stopped.", False)
            if outcome.outcome == "failed":
                self._report(f"mpv could not play {chosen.title!r}. "
                             + (outcome.probe_msg or outcome.stderr_tail or ""), True)
            elif outcome.outcome == "queued":
                self._report(f"Another track is playing, so {chosen.title!r} is queued "
                             "after it. Press Next to jump ahead.", False)
            else:
                self._report(f"Playing {chosen.title!r}.", False)

        self._report(f"Starting {chosen.title!r} ...", False)
        self._work.submit(lambda: services.play_result(client, chosen), done,
                          lambda message, bug: self._report(message, True), "Play")

    def add_selected(self) -> None:
        """Add the selected song, album or playlist to the end of the queue."""
        chosen, client, root = self.selected(), self._client, self._root
        if chosen is None or client is None or root is None or chosen.type not in _QUEUE_KIND:
            return
        target = chosen.url or chosen.id
        kind = _QUEUE_KIND[chosen.type]

        def done(added: services.QueueAddResult) -> None:
            note = f"; {added.appended_live} also given to the player" if added.appended_live else ""
            self._report(f"Added {len(added.entries)} track(s) from {chosen.title!r}. "
                         f"Queue now has {added.total}{note}.", False)
            self.queue_changed.emit()

        self._report(f"Adding {chosen.title!r} to the queue ...", False)
        self._work.submit(lambda: services.queue_add(client, root, target, kind),
                          done, lambda message, bug: self._report(message, True), "Add to queue")

    def download_selected(self) -> None:
        """Hand the selected song, album or playlist to the Downloads tab (download_requested)."""
        chosen = self.selected()
        if chosen is None or self._client is None or chosen.type not in _QUEUE_KIND:
            return
        self.download_requested.emit(chosen.url or chosen.id, _QUEUE_KIND[chosen.type], chosen.title)
