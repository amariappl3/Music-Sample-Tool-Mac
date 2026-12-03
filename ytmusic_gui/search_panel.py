"""ytmusic_gui/search_panel.py: SearchPanel, the search box and its results.

Overview: Beginner Guide, chapter "ytmusic_gui/search_panel.py".
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from ytmusic_cli import services
from ytmusic_cli.constants import _ALBUM_FILL_MODES, _MAX_INPUT, _MAX_LIMIT, _MAX_QUERY

from .common import OptionsSection, clean, number_box, primary, text_box
from .results_view import (  # noqa: F401 - re-exported: the names the tests and older code import from here
    _MARKS_ROLE, IN_LIBRARY, PLAYABLE, QUEUE_KIND, UNAVAILABLE, ResultDelegate, ResultsView, describe, marks,
)
from .workers import CANCELLED, JobRunner

_KINDS = [("Everything", None), ("Songs", "songs"), ("Videos", "videos"), ("Albums", "albums"),
          ("Artists", "artists"), ("Playlists", "playlists"), ("Podcasts", "podcasts"),
          ("Episodes", "episodes")]
_EMPTY_HINT = ("Search for a song, album, artist, playlist or podcast above, or paste a YouTube link.\n"
               "Double-click a song or episode to play it, or an album, playlist, podcast or artist to see what it holds.")


class SearchPanel(QWidget):
    """The search box, the results list, and Play / Add to queue.

    Signals:
        queue_changed()                  something was added to the queue (the queue
                                         panel refreshes)
        download_requested(target, kind, title)
                                         Download was pressed (the Downloads page
                                         queues it, in its chosen format)
    """

    queue_changed = Signal()
    download_requested = Signal(str, str, str)

    def __init__(self, work: JobRunner, report: Callable[[str, bool], None],
                 login: Callable[[], Optional[str]], parent: QWidget | None = None) -> None:
        """`work` runs searches and actions; `report(message, is_error)` shows results;
        `login()` is the window's login for Play (the sidebar's; None = anonymous first).
        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self._work, self._report, self._login = work, report, login
        self._client: Optional[services.YouTubeMusic] = None
        self._root: Optional[Path] = None

        self.words = text_box("Search YouTube Music, or paste a YouTube link", _MAX_INPUT)
        self.kind = QComboBox()
        for label, _value in _KINDS:
            self.kind.addItem(label)
        self.limit = number_box(1, _MAX_LIMIT, 25)
        self.limit.setToolTip("How many results (--limit)")
        self.kind.setToolTip("What kind of result to look for")
        self.search_button = primary(QPushButton("Search"))
        self.search_button.setToolTip("Search YouTube Music (Enter in the box; Ctrl+F jumps to the box)")
        self.last_button = QPushButton("Last search")
        self.last_button.setToolTip("Show the saved results of the last search (--use-last / --from-cache)")
        self.view = ResultsView(_EMPTY_HINT, report)
        self.heading, self.results = self.view.heading, self.view.results
        self.play_button, self.add_button = self.view.play_button, self.view.add_button
        self.download_button, self.open_button = self.view.download_button, self.view.open_button
        self.options = OptionsSection()
        self.video = QCheckBox("Show video (--video)")
        self.skip_current = QCheckBox("Skip the track playing now (--skip-current)")
        self.pause_at_start = QCheckBox("Start paused (--pause-at-start)")
        self.no_queue = QCheckBox("Only play it, do not add it to the queue (--no-queue)")
        self.album_fill = QComboBox()
        for mode in _ALBUM_FILL_MODES:
            self.album_fill.addItem("Ask (a menu)" if mode == "ask" else mode, mode)
        self.playlist_limit = number_box(1, _MAX_LIMIT, 100)
        for label, widget in (("Play:", self.video), ("", self.skip_current), ("", self.pause_at_start),
                              ("", self.no_queue), ("Album gaps (--album-fill):", self.album_fill),
                              ("Playlist tracks / podcast episodes (--limit):", self.playlist_limit)):
            self.options.add_row(label, widget)

        top = QHBoxLayout()
        top.addWidget(self.words, 1)
        top.addWidget(self.kind)
        top.addWidget(self.limit)
        top.addWidget(self.search_button)
        top.addWidget(self.last_button)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.options)

        self.words.returnPressed.connect(self.search)
        self.search_button.clicked.connect(self.search)
        self.last_button.clicked.connect(self.show_last_search)
        self.view.play_requested.connect(self.play_result)
        self.view.add_requested.connect(lambda target, kind, title: self.add(target, kind, 1, title))
        self.view.download_requested.connect(self.download_requested)
        self.view.open_requested.connect(self.open_target)
        self.set_ready(None, None)

    def set_ready(self, client: Optional[services.YouTubeMusic], root: Optional[Path]) -> None:
        """Called by MainWindow once the YouTube Music client is ready (None: not yet)."""
        self._client, self._root = client, root
        for widget in (self.words, self.kind, self.limit, self.search_button, self.last_button):
            widget.setEnabled(client is not None)
        self.view.set_ready(client is not None)

    # ---- searching ------------------------------------------------------

    def search(self) -> None:
        """Search for the words in the box; a link or ID is opened instead (on the work runner).

        Called by: MainWindow.search_for(), and Qt (a slot connected in SearchPanel.__init__()).
        """
        typed = clean(self.words.text(), _MAX_INPUT)
        client = self._client
        if not typed or client is None:
            return
        if services.is_link(typed):
            self.view.forget()
            self.open_target(typed, "", remember=False)
            return
        words = typed[:_MAX_QUERY]
        kind = _KINDS[self.kind.currentIndex()][1]
        limit = self.limit.value()
        self.heading.setText(f"Searching for {words!r} ...")
        self.search_button.setEnabled(False)

        def work() -> tuple[list[services.SearchResult], list[services.SearchResult], set[str]]:
            """Search; when nothing is found, also look for close matches; then which are downloaded.

            Called by: JobRunner, on its background thread, as the job that SearchPanel.search() submitted.
            """
            found = services.search(client, words, kind, limit=limit)
            close = [] if found else services.did_you_mean(client, words, kind)
            return found, close, services.in_library(client, found or close)

        def failed(message: str, bug: bool) -> None:
            """Window part: re-enable the search button, show 'cancelled' or 'failed', and report the message.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.search() submitted fails.
            """
            self.search_button.setEnabled(True)
            self.heading.setText("Search cancelled." if message.startswith(CANCELLED) else "Search failed.")
            self._report(message, True)

        self._work.submit(work, lambda found: self.show_results(words, *found), failed, "Search",
                          discard_on_esc=True)

    def show_results(self, words: str, found: list[services.SearchResult],
                     close: list[services.SearchResult], downloaded: Optional[set[str]] = None) -> None:
        """Fill the list with `found`, or with the close matches `close` when nothing was found.

        `downloaded`: the IDs that are in your library (services.in_library).

        Called by: SearchPanel.search(), SearchPanel.show_last_search().
        """
        self.search_button.setEnabled(True)
        shown = found or close
        if found:
            heading = f"{len(found)} result(s) for {words!r}"
        elif close:
            heading = f"No results for {words!r}. Did you mean:"
        else:
            heading = f"No results for {words!r}."
        self.view.forget()
        self.view.show_rows(heading, shown, downloaded,
                            hint="" if shown else "Nothing found. Try other words, or another kind "
                                                  "(Songs, Albums ...).")

    def open_target(self, target: str, title: str = "", *, remember: bool = True) -> None:
        """List what a link or ID holds: a playlist's or album's tracks, a song, an artist.

        Called by: search() (a link in the box), Open / double-click on an
        album, playlist or artist (remember=True: Back returns to the list).
        """
        client = self._client
        if client is None:
            return
        name = title or target
        limit = self.playlist_limit.value()
        before = self.view.snapshot()
        self.heading.setText(f"Opening {name!r} ...")
        self.search_button.setEnabled(False)

        def work() -> tuple[services.Listing, set[str]]:
            """Worker part: open the link and find which of its results are already in the library.

            Called by: JobRunner, on its background thread, as the job that SearchPanel.open_target() submitted.
            """
            listing = services.open_link(client, target, limit)
            return listing, services.in_library(client, listing.results)

        def done(value: tuple[services.Listing, set[str]]) -> None:
            """Window part: re-enable the search button, remember the view when asked, and show the listing.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.open_target() submitted ends.
            """
            self.search_button.setEnabled(True)
            if remember:
                self.view.remember(before)
            self.view.show_listing(*value)

        def failed(message: str, bug: bool) -> None:
            """Window part: re-enable the search button, show 'cancelled' or 'could not open', and report.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.open_target() submitted fails.
            """
            self.search_button.setEnabled(True)
            self.heading.setText("Cancelled." if message.startswith(CANCELLED) else f"Could not open {name!r}.")
            self._report(message, True)

        self._work.submit(work, done, failed, "Open", discard_on_esc=True)

    def show_last_search(self) -> None:
        """Show the saved results of the last search (window or terminal), if there are fresh ones.

        Called by: Qt (a slot connected in SearchPanel.__init__()).
        """
        client = self._client
        if client is None:
            return

        def work() -> tuple[Optional[services.LastSearch], set[str]]:
            """Worker part: read the last saved search and which of its results are in the library.

            Called by: JobRunner, on its background thread, as the job that SearchPanel.show_last_search() submitted.
            """
            saved = services.last_search(client)
            return saved, services.in_library(client, saved.results) if saved is not None else set()

        def done(value: tuple[Optional[services.LastSearch], set[str]]) -> None:
            """Window part: show the saved search, or say that there is none.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.show_last_search() submitted
            ends.
            """
            saved, downloaded = value
            if saved is None or not saved.results:
                self.view.forget()
                self.view.show_rows("No saved search (none yet, or older than 14 days).", [])
                return
            self.show_results(saved.query, saved.results, [], downloaded)
            self.heading.setText(f"Last search: {len(saved.results)} result(s) for {saved.query!r}")

        self._work.submit(work, done, lambda message, bug: self._report(message, True), "Last search",
                          discard_on_esc=True)

    # ---- acting on a result --------------------------------------------

    def play_result(self, chosen: services.SearchResult) -> None:
        """Play `chosen` now (queued after the current track if one is playing).

        Called by: the Play button and double-click, here and on the Browse page.
        """
        client = self._client
        if client is None or chosen.type not in PLAYABLE:
            return

        def done(outcome: services.PlayOutcome) -> None:
            """Window part: report a login retry, then the play outcome.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.play_result() submitted ends.
            """
            if outcome.login_retry:
                self._report("The player was restarted with your saved login; it keeps "
                             "that login until it is stopped.", False)
            if outcome.outcome == "failed":
                self._report(f"mpv could not play {chosen.title!r}. "
                             + services.playback_reason(outcome.stderr_tail, outcome.probe_msg), True)
            elif outcome.outcome == "queued":
                place = f" (number {outcome.queued_at} in the queue)" if outcome.queued_at else ""
                self._report(f"Another track is playing, so {chosen.title!r} plays next{place}. "
                             "Press Next to jump ahead.", False)
            else:
                place = f" (number {outcome.queued_at} in the queue)" if outcome.queued_at else ""
                self._report(f"Playing {chosen.title!r}{place}.", False)
            if outcome.queued_at:
                self.queue_changed.emit()
            if outcome.queue_problem:
                self._report(f"{chosen.title!r} is playing, but {outcome.queue_problem}.", True)

        video, skip, paused, queue = (self.video.isChecked(), self.skip_current.isChecked(),
                                      self.pause_at_start.isChecked(), not self.no_queue.isChecked())
        login = self._login()

        def done_with_notes(outcome: services.PlayOutcome) -> None:
            """Window part: show the play outcome, then the paused and skip notes when they apply.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.play_result() submitted ends.
            """
            done(outcome)
            if outcome.paused:
                self._report("Started paused. Press Play/Pause to start it.", False)
            if skip and outcome.skipped is False:
                self._report("Nothing to skip to (already at the last track).", False)

        self._report(f"Starting {chosen.title!r} ...", False)
        self._work.submit(lambda: services.play_result(client, chosen, video=video, skip_current=skip,
                                                       pause_at_start=paused, login=login,
                                                       add_to_queue=queue),
                          done_with_notes, lambda message, bug: self._report(message, True), "Play")

    def add(self, target: str, kind: str, index: int = 1, label: str = "") -> None:
        """`queue add TARGET --kind --index`, with the album-fill and playlist-limit options set here.

        Called by: Qt (a slot connected in MainWindow._connect_signals(), SearchPanel.__init__()).
        """
        client, root = self._client, self._root
        if client is None or root is None:
            return
        name = label or target

        def done(added: services.QueueAddResult) -> None:
            """Window part: report how many tracks were added and the new queue length.

            Called by: JobRunner, on the window's thread, when the job that SearchPanel.add() submitted ends.
            """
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
