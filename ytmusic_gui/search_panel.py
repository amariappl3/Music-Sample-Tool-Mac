"""ytmusic_gui/search_panel.py: SearchPanel, the search box and its results.

    [ search words ............ ] [Everything v] [25] [Search] [Last search]
    | SONG  | Title (bold)                                       [In library]
    |       | Artist, Artist · Album · 3:07 · 2019
    [Play]  [Add to queue]  [Download]
    More options ▸   (the command line's options for play and queue add)
        Play:  [ ] show video (--video)   [ ] skip the track playing now
               (--skip-current)   [ ] start paused (--pause-at-start)
        Add:   Album gaps: [Ask v] (--album-fill)   Playlist tracks: [100] (--limit)

Each result is drawn on two lines (ResultDelegate, 14.2.0): its kind, the
title in bold, then the artists, album, length and year, in the full text
colour. Marks on the right: "In library" (downloaded; plays from the file)
and "Unavailable" (YouTube Music says it cannot be played). The login for
Play is the window's one login, in the sidebar (14.2.0; --cookies).

Double-clicking a song plays it; double-clicking an album or playlist adds
it to the queue. When a search finds nothing, the closest matches are
offered instead ("Did you mean"). "Last search" shows the saved results of
the last search, from the window or a terminal (what --use-last and
--from-cache reuse); which result is used (--index) is the one you select.
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QModelIndex, QPersistentModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QListWidgetItem, QPushButton, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import _ALBUM_FILL_MODES, _MAX_LIMIT, _MAX_QUERY

from . import theme
from .common import HintList, OptionsSection, clean, number_box, plain_label, primary, text_box
from .workers import CANCELLED, JobRunner

# What the kind box offers, and the search kind each means (None: everything).
_KINDS = [("Everything", None), ("Songs", "songs"), ("Videos", "videos"), ("Albums", "albums"),
          ("Artists", "artists"), ("Playlists", "playlists")]
# How a result type is added to the queue (artists cannot be).
_QUEUE_KIND = {"song": "song", "video": "song", "album": "album", "playlist": "playlist"}
_PLAYABLE = ("song", "video")
# Where a result's marks ("In library", "Unavailable") are kept on its list row.
_MARKS_ROLE = int(Qt.ItemDataRole.UserRole) + 1
IN_LIBRARY, UNAVAILABLE = "In library", "Unavailable"
_EMPTY_HINT = ("Search for a song, album, artist or playlist above.\n"
               "Double-click a song to play it, or an album or playlist to add it to the queue.")


def describe(result: services.SearchResult) -> str:
    """One line for the results list: "Song: Artist - Title (Album, 3:07)".

    The fields were already cleaned by the core; QListWidget shows plain text.
    Called by: SearchPanel.show_results().
    """
    who = ", ".join(a for a in result.artists if a)
    name = f"{who} - {result.title}" if who else result.title
    extra = ", ".join(x for x in (result.album, result.duration, result.year) if x)
    return f"{result.type.capitalize()}: {name}" + (f"  ({extra})" if extra else "")


def marks(result: services.SearchResult, downloaded: set[str]) -> tuple[str, ...]:
    """The marks shown on a result's row: "In library" and/or "Unavailable".

    "Unavailable" only when YouTube Music itself says so (isAvailable is
    False); a missing field means nothing. Called by: SearchPanel.show_results().
    """
    found = []
    if result.id in downloaded:
        found.append(IN_LIBRARY)
    if result.raw.get("isAvailable") is False:
        found.append(UNAVAILABLE)
    return tuple(found)


class ResultDelegate(QStyledItemDelegate):
    """Draws one search result on two lines: kind, bold title, then artists · album · length · year.

    Everything is drawn with QPainter.drawText, which only ever draws plain
    text, and cut to fit with "…" (a long title never widens the window).
    The row's own text (describe()) is still what copying and screen
    readers get. Artist and album use the full text colour (not muted).
    """

    _PAD = 7          # pixels around and between the parts of a row

    def _fonts(self, base: QFont) -> tuple[QFont, QFont]:
        """(bold title font, small bold font for the kind and the marks), from the list's font."""
        title = QFont(base)
        title.setBold(True)
        small = QFont(base)
        small.setBold(True)
        size = base.pointSizeF()
        if size > 0:
            small.setPointSizeF(max(size * 0.78, 7.0))
        return title, small

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex) -> QSize:
        """Two lines of text plus padding."""
        title, _small = self._fonts(option.font)
        height = QFontMetrics(title).height() + option.fontMetrics.height() + 3 * self._PAD
        return QSize(200, height)                      # the width: whatever the list gives

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        """Draw the row: background and selection (Qt's), then the kind, the two lines and the marks."""
        result = index.data(Qt.ItemDataRole.UserRole)
        if not isinstance(result, services.SearchResult):
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""                                  # Qt draws only the background and selection
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        text_color = opt.palette.color(QPalette.ColorRole.HighlightedText if selected
                                       else QPalette.ColorRole.Text)
        colors = theme.colors(widget) if widget is not None else None
        title_font, small_font = self._fonts(opt.font)
        small_fm = QFontMetrics(small_font)
        pad = self._PAD
        area = opt.rect.adjusted(pad + 3, pad, -pad - 3, -pad)
        chip_h = small_fm.height() + 4

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # The kind, in a lavender label of the same width on every row (so titles line up).
        kind = (result.type or "?").upper()[:9]
        chip_w = max(small_fm.horizontalAdvance(word) for word in ("PLAYLIST", "EPISODE", kind)) + 14
        chip = QRect(area.left(), area.center().y() - chip_h // 2, chip_w, chip_h)
        if colors is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colors.chip)
            painter.drawRoundedRect(chip, 4, 4)
            painter.setPen(colors.chip_text)
        else:
            painter.setPen(text_color)
        painter.setFont(small_font)
        painter.drawText(chip, int(Qt.AlignmentFlag.AlignCenter), kind)

        # The marks, from the right edge leftwards, outlined.
        right = area.right()
        for mark in reversed(index.data(_MARKS_ROLE) or ()):
            width = small_fm.horizontalAdvance(mark) + 14
            box = QRect(right - width + 1, chip.top(), width, chip_h)
            if selected or colors is None:
                color = text_color
            else:
                color = colors.warning if mark == UNAVAILABLE else colors.accent
            painter.setPen(QPen(color, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(0, 0, -1, -1), 4, 4)
            painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), mark)
            right = box.left() - pad

        # The two lines: the title (bold), then who, album, length, year.
        left = chip.right() + pad + 4
        width = max(right - left - pad, 10)
        title_fm = QFontMetrics(title_font)
        line1 = QRect(left, area.top(), width, title_fm.height())
        line2 = QRect(left, line1.bottom() + 1 + pad // 2, width, opt.fontMetrics.height())
        who = ", ".join(a for a in result.artists if a)
        details = " \u00b7 ".join(x for x in (who, result.album, result.duration, result.year) if x)
        painter.setPen(text_color)
        painter.setFont(title_font)
        painter.drawText(line1, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         title_fm.elidedText(result.title or "(no title)", Qt.TextElideMode.ElideRight, width))
        painter.setFont(opt.font)
        painter.drawText(line2, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                         opt.fontMetrics.elidedText(details, Qt.TextElideMode.ElideRight, width))
        painter.restore()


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

        self.words = text_box("Search YouTube Music", _MAX_QUERY)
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
        self.heading = plain_label("", stretch=True)
        self.results = HintList(_EMPTY_HINT)
        self.results.setItemDelegate(ResultDelegate(self.results))
        self.results.setAlternatingRowColors(True)
        self.results.setUniformItemSizes(True)        # every row is two lines: faster layout
        # Rows fit the width (long text ends in "…"); never a sideways scroll bar.
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.play_button = primary(QPushButton("Play"))
        self.play_button.setToolTip("Play the selected song now (double-click does the same)")
        self.add_button = QPushButton("Add to queue")
        self.add_button.setToolTip("Add the selected song, album or playlist to the end of the queue")
        self.download_button = QPushButton("Download")
        self.download_button.setToolTip("Download into your library (format: see the Downloads page)")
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
        self.results.clear()
        shown = found or close
        if found:
            self.heading.setText(f"{len(found)} result(s) for {words!r}")
        elif close:
            self.heading.setText(f"No results for {words!r}. Did you mean:")
        else:
            self.heading.setText(f"No results for {words!r}.")
        self.results.set_hint("Nothing found. Try other words, or another kind (Songs, Albums ...)."
                              if not shown else _EMPTY_HINT)
        for result in shown:
            found_marks = marks(result, downloaded or set())
            # The row's text (copying, screen readers) names the marks too; the delegate draws them.
            item = QListWidgetItem(describe(result) + "".join(f"  [{m}]" for m in found_marks))
            item.setData(Qt.ItemDataRole.UserRole, result)   # the result itself travels with its line
            item.setData(_MARKS_ROLE, found_marks)
            self.results.addItem(item)
        if shown:
            self.results.setCurrentRow(0)
        self._update_buttons()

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
                self.heading.setText("No saved search (none yet, or older than 14 days).")
                self.results.clear()
                self._update_buttons()
                return
            self.show_results(saved.query, saved.results, [], downloaded)
            self.heading.setText(f"Last search: {len(saved.results)} result(s) for {saved.query!r}")

        self._work.submit(work, done, lambda message, bug: self._report(message, True), "Last search",
                          discard_on_esc=True)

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
        """Hand the selected song, album or playlist to the Downloads page (download_requested)."""
        chosen = self.selected()
        if chosen is None or self._client is None or chosen.type not in _QUEUE_KIND:
            return
        self.download_requested.emit(chosen.url or chosen.id, _QUEUE_KIND[chosen.type], chosen.title)
