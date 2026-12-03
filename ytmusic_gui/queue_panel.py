"""ytmusic_gui/queue_panel.py: QueuePanel, the stored queue and what you can do with it.

Overview: Beginner Guide, chapter "ytmusic_gui/queue_panel.py".
"""

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QPoint, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import _MAX_LIMIT, QUEUE_KINDS

from . import copy_menu
from .common import DeferredRefresh, HintList, OptionsSection, ask_yes_no, clean, number_box, plain_label, primary, text_box
from .workers import JobRunner

_REFRESH_MS = 3000
_EMPTY_HINT = ("The queue is empty.\nAdd songs, albums or playlists from the search results "
               "(Add to queue, or double-click an album).")


class QueuePanel(QWidget, DeferredRefresh):
    """The stored queue: Play queue, Remove, Clear, Clear all, Shuffle, Undo shuffle; queue add.

    Signal:
        add_requested(target, kind, index)   "Add" in the options was pressed: MainWindow
                                             adds it (it holds the YouTube Music client and
                                             the album-fill and playlist-limit options)
    """

    add_requested = Signal(str, str, int)

    def __init__(self, work: JobRunner, poll: JobRunner, report: Callable[[str, bool], None],
                 login: Callable[[], Optional[str]], parent: QWidget | None = None) -> None:
        """`work` runs changes, `poll` re-reads the queue; `report(message, is_error)` shows results;
        `login()` is the window's login for Play queue (the sidebar's; None = anonymous first).
        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self._work, self._poll, self._report, self._login = work, poll, report, login
        self._root: Optional[Path] = None
        self._entries: list[services.QueueEntry] = []
        self._again = False
        self._shown: Optional[tuple] = None
        self._shuffle_saved = False

        self.heading = plain_label("Queue", stretch=True)
        self.entries = HintList(_EMPTY_HINT)
        self.entries.setAlternatingRowColors(True)
        copy_menu.install(self.entries, self._item_at, report, self._current_item)
        self.play_button = primary(QPushButton("Play queue"))
        self.play_button.setToolTip("Play the queue, starting at the selected track (double-click a track)")
        self.remove_button = QPushButton("Remove")
        self.remove_button.setToolTip("Remove the selected track from the queue")
        self.clear_button = QPushButton("Clear")
        self.clear_button.setToolTip("Remove every track except the one playing now")
        self.clear_all_button = QPushButton("Clear all")
        self.clear_all_button.setToolTip("Remove every track, and stop the player")
        self.shuffle_button = QPushButton("Shuffle")
        self.shuffle_button.setToolTip("Put the queue in a random order; the track playing now "
                                       "goes first and keeps playing (queue shuffle)")
        self.undo_shuffle_button = QPushButton("Undo shuffle")
        self.undo_shuffle_button.setToolTip("Put back the order from before the shuffle; tracks "
                                            "added since stay at the end (queue shuffle --undo)")

        self.options = OptionsSection()
        self.add_target = text_box("A link, an ID, or (for a song or podcast) what to search for")
        self.add_kind = QComboBox()
        for kind in QUEUE_KINDS:
            self.add_kind.addItem(kind.capitalize(), kind)
        self.add_index = number_box(1, _MAX_LIMIT, 1)
        self.add_index.setToolTip("Which search result, for a song search (--index)")
        self.add_button = QPushButton("Add")
        add_row = QWidget()
        add_layout = QHBoxLayout(add_row)
        for widget in (self.add_target, self.add_kind, plain_label("result"), self.add_index,
                       self.add_button):
            add_layout.addWidget(widget)
        self.no_clear = QCheckBox("Add to the running playlist instead of replacing it (--no-clear)")
        self.video = QCheckBox("Show video (--video)")
        for label, row_widget in (("Queue add:", add_row), ("Play queue:", self.no_clear),
                                  ("", self.video)):
            self.options.add_row(label, row_widget)

        buttons = QHBoxLayout()
        for button in (self.play_button, self.remove_button, self.clear_button, self.clear_all_button,
                       self.shuffle_button, self.undo_shuffle_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.entries, 1)
        layout.addLayout(buttons)
        layout.addWidget(self.options)

        self.play_button.clicked.connect(self.play_queue)
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(lambda: self.clear(False))
        self.clear_all_button.clicked.connect(lambda: self.clear(True))
        self.shuffle_button.clicked.connect(lambda: self.shuffle(False))
        self.undo_shuffle_button.clicked.connect(lambda: self.shuffle(True))
        self.entries.itemDoubleClicked.connect(lambda _item: self.play_queue())
        self.add_button.clicked.connect(self._add_typed)
        self.add_target.returnPressed.connect(self._add_typed)
        self.entries.currentItemChanged.connect(lambda *_: self._update_buttons())

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        poll.busy_changed.connect(self._poll_idle)
        self._update_buttons()

    def set_ready(self, root: Optional[Path]) -> None:
        """Called by MainWindow once the library folder is known; starts the refresh timer."""
        self._root = root
        if root is not None:
            self._timer.start(_REFRESH_MS)
            self.refresh()
        self._update_buttons()

    def stop_polling(self) -> None:
        """Stop re-reading the queue. Called by: MainWindow.closeEvent()."""
        self._timer.stop()

    def _update_buttons(self) -> None:
        """Buttons only work when there is something to act on.

        Called by: QueuePanel.__init__(), QueuePanel.set_ready(), QueuePanel.show_state().
        """
        ready, has = self._root is not None, bool(self._entries)
        self.play_button.setEnabled(ready and has)
        self.remove_button.setEnabled(ready and self.entries.currentRow() >= 0)
        self.clear_button.setEnabled(ready and has)
        self.clear_all_button.setEnabled(ready)
        self.shuffle_button.setEnabled(ready and len(self._entries) >= 2)
        self.undo_shuffle_button.setEnabled(ready and self._shuffle_saved)
        self.add_button.setEnabled(ready)

    # ---- showing the queue ----------------------------------------------

    def refresh(self) -> None:
        """Re-read the stored queue on the poll runner.

        If the poller is busy, the refresh is remembered and runs as soon as
        it is free (_poll_idle), so a refresh asked after a change is never lost.

        Called by: DeferredRefresh._poll_idle(), QueuePanel._run(), QueuePanel.set_ready(), and Qt (a slot connected in
        MainWindow._connect_signals(), QueuePanel.__init__()).
        """
        root = self._root
        if root is None:
            return
        if self._poll.busy:
            self._again = True
            return
        self._again = False
        self._poll.submit(lambda: services.queue_state(root), self.show_state,
                          lambda message, bug: self._report(message, True), "Read queue")


    def show_state(self, state: services.QueueState) -> None:
        """Show `state`, keeping the selection on the same track where possible.

        The queue is re-read every 3 seconds, and usually nothing changed:
        then the list is left as it is (redrawing 1,000 rows took ~35 ms, and
        it scrolled you back to the top every time). When it did change, the
        scroll position is kept.

        Called by: JobRunner, on the window's thread, when the job that QueuePanel.refresh() submitted ends.
        """
        shown = (tuple((e.video_id, e.label(), e.source) for e in state.entries), state.playing_index,
                 state.shuffle_saved, tuple(sorted(state.refused.items())))
        if shown == self._shown:
            return
        self._shown = shown
        self._shuffle_saved = state.shuffle_saved
        selected = self._selected_entry()
        scroll = self.entries.verticalScrollBar().value()
        self._entries = state.entries
        self.entries.clear()
        for number, entry in enumerate(state.entries, 1):
            playing = number - 1 == state.playing_index
            why = state.refused.get(entry.video_id)
            item = QListWidgetItem(f"{'>' if playing else ' '} {number:>3}. {entry.label()}  "
                                   f"[{entry.source or 'remote'}]" + (f"  ({why})" if why else ""))
            item.setData(Qt.ItemDataRole.UserRole, entry.video_id)
            if playing:
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            self.entries.addItem(item)
            if selected is not None and entry.video_id == selected:
                self.entries.setCurrentItem(item)
        self.entries.verticalScrollBar().setValue(scroll)
        self.heading.setText(f"Queue: {len(state.entries)} track(s)"
                             + ("" if state.playing_index is None
                                else f", playing entry {state.playing_index + 1}"))
        self._update_buttons()

    def _item_at(self, pos: QPoint) -> Optional[copy_menu.Item]:
        """("song", video ID) of the queue row under `pos`, or None. Called by: copy_menu."""
        item = self.entries.itemAt(pos)
        video_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return ("song", video_id) if isinstance(video_id, str) and video_id else None

    def _current_item(self) -> Optional[copy_menu.Item]:
        """("song", video ID) of the selected queue row, or None. Called by: copy_menu (the copy keys)."""
        video_id = self._selected_entry()
        return ("song", video_id) if isinstance(video_id, str) and video_id else None

    def selected_entry(self) -> Optional[services.QueueEntry]:
        """The queue entry selected, or None. Called by: MainWindow (the Notes box)."""
        row = self.entries.currentRow()
        return self._entries[row] if 0 <= row < len(self._entries) else None

    def _selected_entry(self) -> Optional[str]:
        """The video ID of the selected entry, or None.

        Called by: QueuePanel._current_item(), QueuePanel.remove_selected(), QueuePanel.show_state().
        """
        item = self.entries.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    # ---- changing the queue -----------------------------------------------

    def _run(self, work: Callable[[], object], done: Callable[[object], None], label: str) -> None:
        """Run a change on the work runner; refresh the list afterwards, also on failure.

        Called by: QueuePanel.clear(), QueuePanel.play_queue(), QueuePanel.remove_selected(), QueuePanel.shuffle().
        """
        def finished(value: object) -> None:
            """Window part: pass the result to done, then refresh.

            Called by: JobRunner, on the window's thread, when the job that QueuePanel._run() submitted ends.
            """
            done(value)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: report the failure, then refresh.

            Called by: JobRunner, on the window's thread, when the job that QueuePanel._run() submitted fails.
            """
            self._report(message, True)
            self.refresh()
        self._work.submit(work, finished, failed, label)

    def play_queue(self) -> None:
        """Play the queue from the selected entry (or entry 1).

        Called by: Qt (a slot connected in QueuePanel.__init__()).
        """
        root = self._root
        if root is None or not self._entries:
            return
        start = max(self.entries.currentRow(), 0) + 1

        def done(result: object) -> None:
            """Window part: check the result type, then report the start (including a login retry).

            Called by: JobRunner, on the window's thread, when the job that QueuePanel.play_queue() submitted ends.
            """
            if not isinstance(result, services.QueueStartResult):   # a real check (python -O drops asserts)
                raise TypeError(f"expected a QueueStartResult, got {type(result).__name__}")
            if result.login_retry:
                self._report("The player was started again with your saved login; it keeps "
                             "that login until it is stopped.", False)
            if result.playing:
                self._report(f"Playing {result.count} track(s) from entry {result.start_index + 1}.", False)
            else:
                self._report(f"Queued {result.count} track(s), but mpv is not playing. "
                             + services.playback_reason(result.stderr_tail, result.probe_msg), True)

        video, no_clear, login = self.video.isChecked(), self.no_clear.isChecked(), self._login()
        self._report("Starting the queue ...", False)
        self._run(lambda: services.start_queue(root, start, video=video, no_clear=no_clear, login=login),
                  done, "Play queue")

    def _add_typed(self) -> None:
        """Ask MainWindow to add what is typed (queue add TARGET --kind --index).

        Called by: Qt (a slot connected in QueuePanel.__init__()).
        """
        target = clean(self.add_target.text())
        if target and self._root is not None:
            self.add_requested.emit(target, str(self.add_kind.currentData()), self.add_index.value())

    def remove_selected(self) -> None:
        """Remove the selected entry, but only if it is still the same track.

        The queue may have changed since the list was drawn (a terminal can
        change it too); removing "entry N" then would remove another track.
        So the track is checked right before removing.

        Called by: Qt (a slot connected in QueuePanel.__init__()).
        """
        root, number, expected = self._root, self.entries.currentRow() + 1, self._selected_entry()
        if root is None or number < 1 or expected is None:
            return

        def work() -> services.QueueRemoveResult:
            # The check that N is still `expected` happens inside the queue's lock (queue_remove).
            """Worker part: remove entry N; the expected track is checked inside the queue's lock.

            Called by: JobRunner, on its background thread, as the job that QueuePanel.remove_selected() submitted.
            """
            return services.queue_remove(root, number, expected_video_id=expected)

        def done(result: object) -> None:
            """Window part: check the result type, then report the removal.

            Called by: JobRunner, on the window's thread, when the job that QueuePanel.remove_selected() submitted ends.
            """
            if not isinstance(result, services.QueueRemoveResult):   # a real check (python -O drops asserts)
                raise TypeError(f"expected a QueueRemoveResult, got {type(result).__name__}")
            self._report(f"Removed {result.removed.label()}. Queue now has {result.total}.", False)

        self._run(work, done, "Remove")

    def shuffle(self, undo: bool) -> None:
        """Shuffle the queue (the playing track first), or put back the order from before (`undo`).

        No question first: the order from before the first shuffle is kept,
        so Undo shuffle can always put it back.

        Called by: Qt (a slot connected in QueuePanel.__init__()).
        """
        root = self._root
        if root is None:
            return

        def done(result: object) -> None:
            """Window part: check the result type, then report the shuffle or its undo.

            Called by: JobRunner, on the window's thread, when the job that QueuePanel.shuffle() submitted ends.
            """
            if not isinstance(result, services.QueueShuffleResult):   # a real check (python -O drops asserts)
                raise TypeError(f"expected a QueueShuffleResult, got {type(result).__name__}")
            if result.undone:
                notes = []
                if result.added_since:
                    notes.append(f"{result.added_since} added since stay at the end")
                if result.removed_since:
                    notes.append(f"{result.removed_since} removed since stay removed")
                self._report("Put the queue back in its order from before the shuffle"
                             + (f" ({'; '.join(notes)})." if notes else "."), False)
            else:
                self._report(f"Shuffled {len(result.entries)} track(s). Undo shuffle puts the order back.",
                             False)
            if result.mpv_action == "out-of-step":
                self._report("The player's playlist is not the queue, so it was left alone; "
                             "Play queue plays the new order.", False)
            elif result.mpv_action == "error":
                self._report("The player did not answer, so its playlist was left alone; "
                             "Play queue plays the new order.", True)

        self._run(lambda: services.queue_shuffle(root, undo=undo), done,
                  "Undo shuffle" if undo else "Shuffle")

    def clear(self, clear_all: bool) -> None:
        """Clear the queue (keeping the playing track), or everything with `clear_all`; asks first.

        Called by: Qt (a slot connected in QueuePanel.__init__()).
        """
        root = self._root
        if root is None:
            return
        question = ("Remove every track from the queue and stop the player?" if clear_all
                    else "Remove every track from the queue except the one playing now?")
        if not ask_yes_no(self, "Clear the queue", question):
            return

        def done(result: object) -> None:
            """Window part: check the result type, then report what was cleared and what was kept.

            Called by: JobRunner, on the window's thread, when the job that QueuePanel.clear() submitted ends.
            """
            if not isinstance(result, services.QueueClearResult):   # a real check (python -O drops asserts)
                raise TypeError(f"expected a QueueClearResult, got {type(result).__name__}")
            kept = f"; kept {result.kept.label()} (playing now)" if result.kept else ""
            self._report(f"Cleared {result.removed_count} track(s){kept}.", False)
            if result.mpv_action == "error":
                self._report("The player did not answer, so its playlist was left alone. "
                             "Press Stop, or Play queue to start again.", True)

        self._run(lambda: services.queue_clear(root, clear_all), done, "Clear")
