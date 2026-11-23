"""ytmusic_gui/search_panel.py: SearchPanel, the search box and its results.

    [ words, or a link ......... ] [Everything v] [25] [Search] [Last search]
    | SONG  | Title (bold)                                       [In library]
    |       | Artist, Artist · Album · 3:07 · 2019
    [Back] [Play] [Add to queue] [Download] [Open]    [Add all] [Download all]
    More options ▸   (the command line's options for play and queue add)
        Play:  [ ] show video (--video)   [ ] skip the track playing now
               (--skip-current)   [ ] start paused (--pause-at-start)
        Add:   Album gaps: [Ask v] (--album-fill)   Playlist tracks: [100] (--limit)

Each result is drawn on two lines (ResultDelegate, 14.2.0): its kind, the
title in bold, then the artists, album, length and year, in the full text
colour. Marks on the right: "In library" (downloaded; plays from the file)
and "Unavailable" (YouTube Music says it cannot be played). The login for
Play is the window's one login, in the sidebar (14.2.0; --cookies).

A YouTube or YouTube Music link (or ID) typed or pasted into the box is not
searched for: what it points to is listed instead (14.3.1): a playlist's or
album's tracks, a song, an artist's page (services.open_link). "Add all" and
"Download all" then act on the whole playlist or album.

The rows, their buttons and Back are a ResultsView (results_view.py),
shared with the Browse page. Double-clicking a song plays it; double-clicking
an album, playlist or artist opens it (lists what it holds; 14.3.1, it
used to add it to the queue). When a search finds nothing, the closest matches are
offered instead ("Did you mean"). "Last search" shows the saved results of
the last search, from the window or a terminal (what --use-last and
--from-cache reuse); which result is used (--index) is the one you select.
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

# What the kind box offers, and the search kind each means (None: everything).
_KINDS = [("Everything", None), ("Songs", "songs"), ("Videos", "videos"), ("Albums", "albums"),
          ("Artists", "artists"), ("Playlists", "playlists")]
_EMPTY_HINT = ("Search for a song, album, artist or playlist above, or paste a YouTube link.\n"
               "Double-click a song to play it, or an album, playlist or artist to see what it holds.")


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
        `login()` is the window's login for Play (the sidebar's; None = anonymous first)."""
        super().__init__(parent)
        self._work, self._report, self._login = work, report, login
        self._client: Optional[services.YouTubeMusic] = None
        self._root: Optional[Path] = None

        # A link can be longer than search words: the box takes either (_MAX_INPUT).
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
        # The rows and their buttons (shared with the Browse page). The names
        # below are kept so the rest of the window (and the tests) find them here.
        self.view = ResultsView(_EMPTY_HINT)
        self.heading, self.results = self.view.heading, self.view.results
        self.play_button, self.add_button = self.view.play_button, self.view.add_button
        self.download_button, self.open_button = self.view.download_button, self.view.open_button
        self.options = OptionsSection()
        self.video = QCheckBox("Show video (--video)")
        self.skip_current = QCheckBox("Skip the track playing now (--skip-current)")
        self.pause_at_start = QCheckBox("Start paused (--pause-at-start)")
        self.album_fill = QComboBox()
        for mode in _ALBUM_FILL_MODES:
            self.album_fill.addItem("Ask (a menu)" if mode == "ask" else mode, mode)
        self.playlist_limit = number_box(1, _MAX_LIMIT, 100)
        for label, widget in (("Play:", self.video), ("", self.skip_current), ("", self.pause_at_start),
                              ("Album gaps (--album-fill):", self.album_fill),
                              ("Playlist tracks to add (--limit):", self.playlist_limit)):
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

    def selected(self) -> Optional[services.SearchResult]:
        """The result selected in the list, or None."""
        return self.view.selected()

    def _update_buttons(self) -> None:
        """Each button only for the rows it can act on (ResultsView.update_buttons)."""
        self.view.update_buttons()

    # ---- searching ------------------------------------------------------

    def search(self) -> None:
        """Search for the words in the box; a link or ID is opened instead (on the work runner)."""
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
            """Search; when nothing is found, also look for close matches; then which are downloaded."""
            found = services.search(client, words, kind, limit=limit)
            close = [] if found else services.did_you_mean(client, words, kind)
            return found, close, services.in_library(client, found or close)

        def failed(message: str, bug: bool) -> None:
            self.search_button.setEnabled(True)
            self.heading.setText("Search cancelled." if message.startswith(CANCELLED) else "Search failed.")
            self._report(message, True)

        self._work.submit(work, lambda found: self.show_results(words, *found), failed, "Search",
                          discard_on_esc=True)

    def show_results(self, words: str, found: list[services.SearchResult],
                     close: list[services.SearchResult], downloaded: Optional[set[str]] = None) -> None:
        """Fill the list with `found`, or with the close matches `close` when nothing was found.

        `downloaded`: the IDs that are in your library (services.in_library).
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
        """List what a link or ID holds: a playlist's or album's tracks, a song, an artist (14.3.1).

        Called by: search() (a link in the box), Open / double-click on an
        album, playlist or artist (remember=True: Back returns to the list).
        """
        client = self._client
        if client is None:
            return
        name = title or target
        limit = self.playlist_limit.value()
        before = self.view.snapshot()           # for Back, taken before the heading changes
        self.heading.setText(f"Opening {name!r} ...")
        self.search_button.setEnabled(False)

        def work() -> tuple[services.Listing, set[str]]:
            listing = services.open_link(client, target, limit)
            return listing, services.in_library(client, listing.results)

        def done(value: tuple[services.Listing, set[str]]) -> None:
            self.search_button.setEnabled(True)
            if remember:
                self.view.remember(before)
            self.view.show_listing(*value)

        def failed(message: str, bug: bool) -> None:
            self.search_button.setEnabled(True)
            self.heading.setText("Cancelled." if message.startswith(CANCELLED) else f"Could not open {name!r}.")
            self._report(message, True)

        self._work.submit(work, done, failed, "Open", discard_on_esc=True)

    def show_last_search(self) -> None:
        """Show the saved results of the last search (window or terminal), if there are fresh ones."""
        client = self._client
        if client is None:
            return

        def work() -> tuple[Optional[services.LastSearch], set[str]]:
            saved = services.last_search(client)
            return saved, services.in_library(client, saved.results) if saved is not None else set()

        def done(value: tuple[Optional[services.LastSearch], set[str]]) -> None:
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

    def _double_clicked(self, *_args: object) -> None:
        """Play a song or video; open an album, playlist or artist (ResultsView)."""
        self.view._double_clicked(self.results.currentItem())

    def play_selected(self) -> None:
        """Play the selected song now (the Play button; ResultsView)."""
        self.view.play_selected()

    def play_result(self, chosen: services.SearchResult) -> None:
        """Play `chosen` now (queued after the current track if one is playing).

        Called by: the Play button and double-click, here and on the Browse page.
        """
        client = self._client
        if client is None or chosen.type not in PLAYABLE:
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
        login = self._login()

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
        """Add the selected song, album or playlist to the end of the queue (ResultsView)."""
        self.view.add_selected()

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
        """Hand the selected song, album or playlist to the Downloads page (download_requested)."""
        self.view.download_selected()
