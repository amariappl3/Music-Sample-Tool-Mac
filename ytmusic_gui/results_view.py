"""ytmusic_gui/results_view.py: ResultsView, the list of result rows the Listen and Browse pages share.

Overview: Beginner Guide, chapter "ytmusic_gui/results_view.py".
"""

from typing import Callable, Optional

from PySide6.QtCore import QModelIndex, QPoint, QPersistentModelIndex, QRect, QSize, Qt, Signal, SignalInstance
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QListWidgetItem, QPushButton, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QVBoxLayout, QWidget,
)

from ytmusic_cli import services

from . import copy_menu, theme
from .common import HintList, plain_label, primary

QUEUE_KIND = {"song": "song", "video": "song", "episode": "song", "album": "album", "playlist": "playlist",
              "podcast": "podcast"}
PLAYABLE = ("song", "video", "episode")
OPENABLE = ("album", "playlist", "artist", "podcast")
_MARKS_ROLE = int(Qt.ItemDataRole.UserRole) + 1
IN_LIBRARY, UNAVAILABLE = "In library", "Unavailable"
_BACK_DEPTH = 10


def describe(result: services.SearchResult) -> str:
    """One line for the results list: "Song: Artist - Title (Album, 3:07)".

    The fields were already cleaned by the core; QListWidget shows plain text.
    Called by: ResultsView._fill().
    """
    who = ", ".join(a for a in result.artists if a)
    name = f"{who} - {result.title}" if who else result.title
    extra = ", ".join(x for x in (result.album, result.duration, result.year) if x)
    return f"{result.type.capitalize()}: {name}" + (f"  ({extra})" if extra else "")


def marks(result: services.SearchResult, downloaded: set[str]) -> tuple[str, ...]:
    """The marks shown on a result's row: "In library" and/or "Unavailable".

    "Unavailable" only when YouTube Music itself says so (isAvailable is
    False); a missing field means nothing. Called by: ResultsView.show_rows().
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
        """(bold title font, small bold font for the kind and the marks), from the list's font.

        Called by: ResultDelegate.paint(), ResultDelegate.sizeHint().
        """
        title = QFont(base)
        title.setBold(True)
        small = QFont(base)
        small.setBold(True)
        size = base.pointSizeF()
        if size > 0:
            small.setPointSizeF(max(size * 0.78, 7.0))
        return title, small

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex) -> QSize:
        """Two lines of text plus padding.

        Called by: Qt, whenever the list lays out a row.
        """
        title, _small = self._fonts(option.font)
        height = QFontMetrics(title).height() + option.fontMetrics.height() + 3 * self._PAD
        return QSize(200, height)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex | QPersistentModelIndex) -> None:
        """Draw the row: background and selection (Qt's), then the kind, the two lines and the marks.

        Called by: Qt, once for each visible row when the list is drawn.
        """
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


class ResultsView(QWidget):
    """A heading, the rows, and the buttons that act on the selected row (or on the whole list).

    Signals (the owning page does the work):
        play_requested(result)                 Play / double-click on a song or video
        add_requested(target, kind, title)     Add to queue, or Add all
        download_requested(target, kind, title)
                                               Download, or Download all
        open_requested(target, title)          Open / double-click on an album,
                                               playlist or artist: list what it holds
        focus_changed()                        the selected row or the list shown changed
    """

    play_requested = Signal(object)
    add_requested = Signal(str, str, str)
    download_requested = Signal(str, str, str)
    open_requested = Signal(str, str)
    focus_changed = Signal()

    def __init__(self, empty_hint: str, report: Callable[[str, bool], None], parent: Optional[QWidget] = None) -> None:
        """`empty_hint` shows while the list is empty; `report(message, is_error)` shows what copying did.

        Called by: BrowsePanel.__init__(), SearchPanel.__init__().
        """
        super().__init__(parent)
        self._empty_hint = empty_hint
        self._ready = False
        self.listing: Optional[services.Listing] = None
        self._history: list[tuple[str, list[tuple[services.SearchResult, tuple[str, ...]]],
                                  Optional[services.Listing]]] = []
        self.heading = plain_label("", stretch=True)
        self.results = HintList(empty_hint)
        self.results.setItemDelegate(ResultDelegate(self.results))
        self.results.setAlternatingRowColors(True)
        self.results.setUniformItemSizes(True)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.back_button = QPushButton("Back")
        self.back_button.setToolTip("Show the list you had before Open")
        self.play_button = primary(QPushButton("Play"))
        self.play_button.setToolTip("Play the selected song now (double-click does the same)")
        self.add_button = QPushButton("Add to queue")
        self.add_button.setToolTip("Add the selected song, episode, album, playlist or podcast to the end of the queue")
        self.download_button = QPushButton("Download")
        self.download_button.setToolTip("Download into your library (format: see the Downloads page)")
        self.open_button = QPushButton("Open")
        self.open_button.setToolTip("List the tracks of the selected album or playlist, a podcast's episodes, "
                                    "or an artist's page (double-click does the same)")
        self.add_all_button = QPushButton("Add all")
        self.add_all_button.setToolTip("Add the whole album, playlist or podcast shown to the queue")
        self.download_all_button = QPushButton("Download all")
        self.download_all_button.setToolTip("Download the whole album, playlist or podcast shown")

        actions = QHBoxLayout()
        for button in (self.back_button, self.play_button, self.add_button, self.download_button,
                       self.open_button):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(self.add_all_button)
        actions.addWidget(self.download_all_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.heading)
        layout.addWidget(self.results, 1)
        layout.addLayout(actions)

        self.back_button.clicked.connect(self.back)
        self.play_button.clicked.connect(self.play_selected)
        self.add_button.clicked.connect(self.add_selected)
        self.download_button.clicked.connect(self.download_selected)
        self.open_button.clicked.connect(self.open_selected)
        self.add_all_button.clicked.connect(lambda: self._whole(self.add_requested))
        self.download_all_button.clicked.connect(lambda: self._whole(self.download_requested))
        self.results.itemDoubleClicked.connect(self._double_clicked)
        self.results.currentItemChanged.connect(self._row_changed)
        copy_menu.install(self.results, self._row_item_at, report, self._selected_item)
        copy_menu.install(self.heading, self._heading_item, report)
        self.update_buttons()

    # ---- showing rows ---------------------------------------------------

    def set_ready(self, ready: bool) -> None:
        """Called by the owning page: the buttons work only once the client is ready."""
        self._ready = ready
        self.update_buttons()

    def selected(self) -> Optional[services.SearchResult]:
        """The result selected in the list, or None.

        Called by: MainWindow._note_follow(), ResultsView._double_clicked(), ResultsView._selected_item(),
        ResultsView.add_selected(), ResultsView.download_selected(), ResultsView.open_selected(),
        ResultsView.play_selected(), ResultsView.update_buttons().
        """
        item = self.results.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _row_item_at(self, pos: QPoint) -> Optional[copy_menu.Item]:
        """(kind, ID) of the row under `pos` (the list's own coordinates), or None. Called by: copy_menu."""
        item = self.results.itemAt(pos)
        result = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return (result.type, result.id) if isinstance(result, services.SearchResult) else None

    def _selected_item(self) -> Optional[copy_menu.Item]:
        """(kind, ID) of the selected row, or None. Called by: copy_menu (the copy keys)."""
        chosen = self.selected()
        return (chosen.type, chosen.id) if isinstance(chosen, services.SearchResult) else None

    def _heading_item(self, _pos: QPoint) -> Optional[copy_menu.Item]:
        """(kind, ID) of the album, playlist, artist or song the list shows, or None (a search, charts).

        Called by: ResultsView.__init__() (handed on as a callback).
        """
        return services.listing_item(self.listing)

    def _shown(self) -> list[tuple[services.SearchResult, tuple[str, ...]]]:
        """The rows on show, with their marks (for Back). Called by: downloads_panel.DownloadsPanel.__init__(), downloads_panel.DownloadsPanel.show_status(),
        queue_panel.QueuePanel.show_state(), ResultsView.snapshot().
        """
        rows = []
        for i in range(self.results.count()):
            item = self.results.item(i)
            rows.append((item.data(Qt.ItemDataRole.UserRole), tuple(item.data(_MARKS_ROLE) or ())))
        return rows

    def snapshot(self) -> tuple[str, list[tuple[services.SearchResult, tuple[str, ...]]],
                                Optional[services.Listing]]:
        """What is shown now (heading, rows, listing). Taken when Open is asked for, before the
        heading says "Opening ...", and handed to remember() once the new list arrives.
        Called by: BrowsePanel._show_rows(), ResultsView.remember(), SearchPanel.open_target().
        """
        return self.heading.text(), self._shown(), self.listing

    def remember(self, shown: Optional[tuple[str, list[tuple[services.SearchResult, tuple[str, ...]]],
                                       Optional[services.Listing]]] = None) -> None:
        """Keep `shown` (a snapshot(); default: what is shown now) so Back can return to it.

        Called just before an opened list replaces it; a failed Open keeps nothing.

        Called by: BrowsePanel._show_rows(), SearchPanel.open_target().
        """
        heading, rows, listing = shown if shown is not None else self.snapshot()
        if rows or listing is not None:
            self._history.append((heading, rows, listing))
            del self._history[:-_BACK_DEPTH]
        self.update_buttons()

    def forget(self) -> None:
        """A new search or lookup: Back starts afresh.

        Called by: BrowsePanel._show_rows(), SearchPanel.search(), SearchPanel.show_last_search(),
        SearchPanel.show_results().
        """
        self._history.clear()
        self.update_buttons()

    def back(self) -> None:
        """Show the list from before the last Open.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        if not self._history:
            return
        heading, rows, listing = self._history.pop()
        self._fill(rows)
        self.heading.setText(heading)
        self.listing = listing
        self.update_buttons()
        self.focus_changed.emit()

    def _fill(self, rows: list[tuple[services.SearchResult, tuple[str, ...]]], hint: str = "") -> None:
        """Put `rows` in the list (the first one selected). Called by: show_rows(), back()."""
        self.results.clear()
        self.results.set_hint(hint or self._empty_hint)
        for result, found_marks in rows:
            item = QListWidgetItem(describe(result) + "".join(f"  [{m}]" for m in found_marks))
            item.setData(Qt.ItemDataRole.UserRole, result)
            item.setData(_MARKS_ROLE, found_marks)
            self.results.addItem(item)
        if rows:
            self.results.setCurrentRow(0)

    def show_rows(self, heading: str, shown: list[services.SearchResult], downloaded: Optional[set[str]] = None,
                  *, hint: str = "", listing: Optional[services.Listing] = None) -> None:
        """Show `shown` under `heading`; `downloaded` are the IDs in your library (the "In library" mark).

        `listing`: the album or playlist these rows come from, for Add all /
        Download all (None: a search, or rows that are not one whole thing).

        Called by: ResultsView.show_listing(), SearchPanel.show_last_search(), SearchPanel.show_results().
        """
        self.listing = listing
        self._fill([(result, marks(result, downloaded or set())) for result in shown], hint)
        self.heading.setText(heading)
        self.update_buttons()
        self.focus_changed.emit()

    def show_listing(self, listing: services.Listing, downloaded: Optional[set[str]] = None) -> None:
        """Show what a link, Open, a lookup or the charts gave (services.Listing).

        Called by: BrowsePanel._show_rows(), SearchPanel.open_target().
        """
        title = listing.title or listing.kind.capitalize()
        heading = f"{title}  \u00b7  {listing.subtitle}" if listing.subtitle else title
        if listing.unavailable:
            heading += f"  ({listing.unavailable} not playable on YouTube Music, not shown)"
        self.show_rows(heading, listing.results, downloaded,
                       hint="Nothing playable here." if not listing.results else "", listing=listing)

    def _row_changed(self, *_items: object) -> None:
        """Another row was selected: update the buttons and tell the Notes box.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        self.update_buttons()
        self.focus_changed.emit()

    def update_buttons(self) -> None:
        """Each button only for the rows it can act on; Add all / Download all only for a whole album or playlist.

        Called by: ResultsView.__init__(), ResultsView._row_changed(), ResultsView.back(), ResultsView.forget(),
        ResultsView.remember(), ResultsView.set_ready(), ResultsView.show_rows().
        """
        chosen = self.selected() if self._ready else None
        kind = chosen.type if chosen is not None else ""
        self.play_button.setEnabled(kind in PLAYABLE)
        self.add_button.setEnabled(kind in QUEUE_KIND)
        self.download_button.setEnabled(kind in QUEUE_KIND)
        self.open_button.setEnabled(kind in OPENABLE)
        whole = self._ready and self.listing is not None and bool(self.listing.whole_kind and self.listing.target)
        self.add_all_button.setVisible(whole)
        self.download_all_button.setVisible(whole)
        self.add_all_button.setEnabled(whole)
        self.download_all_button.setEnabled(whole)
        self.back_button.setVisible(bool(self._history))
        self.back_button.setEnabled(self._ready and bool(self._history))

    # ---- acting on the rows ---------------------------------------------

    def _double_clicked(self, _item: QListWidgetItem) -> None:
        """Play a song, video or episode; open an album, playlist, podcast or artist.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        chosen = self.selected()
        if chosen is None or not self._ready:
            return
        if chosen.type in PLAYABLE:
            self.play_selected()
        elif chosen.type in OPENABLE:
            self.open_selected()

    def play_selected(self) -> None:
        """Ask for the selected song, video or episode to be played.

        Called by: ResultsView._double_clicked(), and Qt (a slot connected in ResultsView.__init__()).
        """
        chosen = self.selected()
        if chosen is not None and self._ready and chosen.type in PLAYABLE:
            self.play_requested.emit(chosen)

    def add_selected(self) -> None:
        """Ask for the selected song, episode, album, playlist or podcast to be added to the queue.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        chosen = self.selected()
        if chosen is not None and self._ready and chosen.type in QUEUE_KIND:
            self.add_requested.emit(chosen.url or chosen.id, QUEUE_KIND[chosen.type], chosen.title)

    def download_selected(self) -> None:
        """Ask for the selected song, episode, album, playlist or podcast to be downloaded.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        chosen = self.selected()
        if chosen is not None and self._ready and chosen.type in QUEUE_KIND:
            self.download_requested.emit(chosen.url or chosen.id, QUEUE_KIND[chosen.type], chosen.title)

    def open_selected(self) -> None:
        """Ask for the selected album, playlist, podcast or artist to be listed here.

        Called by: ResultsView._double_clicked(), and Qt (a slot connected in ResultsView.__init__()).
        """
        chosen = self.selected()
        if chosen is not None and self._ready and chosen.type in OPENABLE:
            self.open_requested.emit(chosen.url or chosen.id, chosen.title)

    def _whole(self, signal: SignalInstance) -> None:
        """Add all / Download all: the album, playlist or podcast being shown, as one item.

        Called by: Qt (a slot connected in ResultsView.__init__()).
        """
        listing = self.listing
        if listing is not None and self._ready and listing.whole_kind and listing.target:
            signal.emit(listing.target, listing.whole_kind, listing.title or listing.target)
