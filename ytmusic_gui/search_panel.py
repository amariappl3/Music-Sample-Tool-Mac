"""ytmusic_gui/search_panel.py: SearchPanel, the search box and its results.

    [ search words ............ ] [Everything v] [25] [Search] [Last search]
    results, one per line
    [Play]  [Add to queue]  [Download]
    More options ▸   (the command line's options for play and queue add)
        Play:  [ ] show video (--video)   [ ] skip the track playing now
               (--skip-current)   [ ] start paused (--pause-at-start)
               Login: [Anonymous first v] (--cookies)
        Add:   Album gaps: [Ask v] (--album-fill)   Playlist tracks: [100] (--limit)

Double-clicking a song plays it; double-clicking an album or playlist adds
it to the queue. When a search finds nothing, the closest matches are
offered instead ("Did you mean"). "Last search" shows the saved results of
the last search, from the window or a terminal (what --use-last and
--from-cache reuse); which result is used (--index) is the one you select.
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QListWidget, QListWidgetItem,
    QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import _ALBUM_FILL_MODES, _MAX_LIMIT, _MAX_QUERY

from .common import LoginBox, OptionsSection, clean, number_box, plain_label, text_box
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

        self.words = text_box("Search YouTube Music", _MAX_QUERY)
        self.kind = QComboBox()
        for label, _value in _KINDS:
            self.kind.addItem(label)
        self.limit = number_box(1, _MAX_LIMIT, 25)
        self.limit.setToolTip("How many results (--limit)")
        self.search_button = QPushButton("Search")
        self.last_button = QPushButton("Last search")
        self.last_button.setToolTip("Show the saved results of the last search (--use-last / --from-cache)")
        self.heading = plain_label("", stretch=True)
        self.results = QListWidget()
        self.results.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.play_button = QPushButton("Play")
        self.add_button = QPushButton("Add to queue")
        self.download_button = QPushButton("Download")
        self.download_button.setToolTip("Download into your library (format: see the Downloads tab)")
        self.options = OptionsSection()
        self.video = QCheckBox("Show video (--video)")
        self.skip_current = QCheckBox("Skip the track playing now (--skip-current)")
        self.pause_at_start = QCheckBox("Start paused (--pause-at-start)")
        self.login = LoginBox()
        self.album_fill = QComboBox()
        for mode in _ALBUM_FILL_MODES:
            self.album_fill.addItem("Ask (a menu)" if mode == "ask" else mode, mode)
        self.playlist_limit = number_box(1, _MAX_LIMIT, 100)
        for label, widget in (("Play:", self.video), ("", self.skip_current), ("", self.pause_at_start),
                              ("Login for Play (--cookies):", self.login),
                              ("Album gaps (--album-fill):", self.album_fill),
                              ("Playlist tracks to add (--limit):", self.playlist_limit)):
            self.options.add_row(label, widget)

        top = QHBoxLayout()
        top.addWidget(self.words, 1)
        top.addWidget(self.kind)
        top.addWidget(self.limit)
        top.addWidget(self.search_button)
        top.addWidget(self.last_button)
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
        layout.addWidget(self.options)

        self.words.returnPressed.connect(self.search)
        self.search_button.clicked.connect(self.search)
        self.last_button.clicked.connect(self.show_last_search)
        self.play_button.clicked.connect(self.play_selected)
        self.add_button.clicked.connect(self.add_selected)
        self.download_button.clicked.connect(self.download_selected)
        self.results.itemDoubleClicked.connect(self._double_clicked)
        self.results.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.set_ready(None, None)

    def set_ready(self, client: Optional[services.YouTubeMusic], root: Optional[Path]) -> None:
        """Called by MainWindow once the YouTube Music client is ready (None: not yet)."""
        self._client, self._root = client, root
        for widget in (self.words, self.kind, self.limit, self.search_button, self.last_button):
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
        words = clean(self.words.text(), _MAX_QUERY)
        client = self._client
        if not words or client is None:
            return
        kind = _KINDS[self.kind.currentIndex()][1]
        limit = self.limit.value()
        self.heading.setText(f"Searching for {words!r} ...")
        self.search_button.setEnabled(False)

        def work() -> tuple[list[services.SearchResult], list[services.SearchResult]]:
            """Search; when nothing is found, also look for close matches."""
            found = services.search(client, words, kind, limit=limit)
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

    def show_last_search(self) -> None:
        """Show the saved results of the last search (window or terminal), if there are fresh ones."""
        client = self._client
        if client is None:
            return

        def done(saved: Optional[services.LastSearch]) -> None:
            if saved is None or not saved.results:
                self.heading.setText("No saved search (none yet, or older than 14 days).")
                self.results.clear()
                self._update_buttons()
                return
            self.show_results(saved.query, saved.results, [])
            self.heading.setText(f"Last search: {len(saved.results)} result(s) for {saved.query!r}")

        self._work.submit(lambda: services.last_search(client), done,
                          lambda message, bug: self._report(message, True), "Last search")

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

        video, skip, paused = (self.video.isChecked(), self.skip_current.isChecked(),
                               self.pause_at_start.isChecked())
        login = self.login.value()

        def done_with_notes(outcome: services.PlayOutcome) -> None:
            done(outcome)
            if outcome.paused:
                self._report("Started paused. Press Play/Pause to start it.", False)
            if skip and outcome.skipped is False:
                self._report("Nothing to skip to (already at the last track).", False)

        self._report(f"Starting {chosen.title!r} ...", False)
        self._work.submit(lambda: services.play_result(client, chosen, video=video, skip_current=skip,
                                                       pause_at_start=paused, login=login),
                          done_with_notes, lambda message, bug: self._report(message, True), "Play")

    def add_selected(self) -> None:
        """Add the selected song, album or playlist to the end of the queue."""
        chosen = self.selected()
        if chosen is None or chosen.type not in _QUEUE_KIND:
            return
        self.add(chosen.url or chosen.id, _QUEUE_KIND[chosen.type], 1, chosen.title)

    def add(self, target: str, kind: str, index: int = 1, label: str = "") -> None:
        """`queue add TARGET --kind --index`, with the album-fill and playlist-limit options set here.

        Called by: add_selected(), and MainWindow for the queue panel's "Add".
        """
        client, root = self._client, self._root
        if client is None or root is None:
            return
        name = label or target

        def done(added: services.QueueAddResult) -> None:
            note = f"; {added.appended_live} also given to the player" if added.appended_live else ""
            self._report(f"Added {len(added.entries)} track(s) from {name!r}. "
                         f"Queue now has {added.total}{note}.", False)
            self.queue_changed.emit()

        album_fill = self.album_fill.currentData()
        fill = None if album_fill == "ask" else str(album_fill)
        limit = self.playlist_limit.value()
        self._report(f"Adding {name!r} to the queue ...", False)
        self._work.submit(lambda: services.queue_add(client, root, target, kind, index, limit,
                                                     album_fill=fill),
                          done, lambda message, bug: self._report(message, True), "Add to queue")

    def download_selected(self) -> None:
        """Hand the selected song, album or playlist to the Downloads tab (download_requested)."""
        chosen = self.selected()
        if chosen is None or self._client is None or chosen.type not in _QUEUE_KIND:
            return
        self.download_requested.emit(chosen.url or chosen.id, _QUEUE_KIND[chosen.type], chosen.title)
