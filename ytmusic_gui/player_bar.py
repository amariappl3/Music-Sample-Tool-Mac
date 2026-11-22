"""ytmusic_gui/player_bar.py: PlayerBar, the controls for the kept-alive mpv.

    Previous   Play/Pause   Next   Stop      title of the track      1:23 / 3:45

The bar asks mpv what it is doing about once a second (services.
player_status, on the "poll" runner) and shows it. The buttons run on the
"player" runner, so they never wait behind a slow search. Stop closes the
player; closing the window does not (music keeps playing, like the
command line's keep-alive).
"""

from typing import Callable

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QPushButton, QWidget

from ytmusic_cli import services

from .common import format_time, plain_label
from .workers import JobRunner

_POLL_MS = 1000          # how often to ask mpv what it is doing


class PlayerBar(QWidget):
    """Previous / Play-Pause / Next / Stop, the current title, and the progress.

    Signal:
        changed()   the player did something (another track, stopped): the
                    queue panel refreshes to move its "now playing" mark
    """

    changed = Signal()

    def __init__(self, player: JobRunner, poll: JobRunner,
                 report: Callable[[str, bool], None], parent: QWidget | None = None) -> None:
        """`player` runs the buttons, `poll` the status; `report(message, is_error)` shows results."""
        super().__init__(parent)
        self._player, self._poll, self._report = player, poll, report
        self._last_position = -2              # to notice a change of track
        self._running = False
        self._again = False                   # a refresh was asked while the poller was busy

        self.previous_button = QPushButton("Previous")
        self.pause_button = QPushButton("Play/Pause")
        self.next_button = QPushButton("Next")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Close the player. (Closing the window leaves the music playing.)")
        self.title_label = plain_label("Nothing playing", stretch=True)
        self.time_label = plain_label(format_time(None) + " / " + format_time(None))
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setMaximumWidth(160)

        row = QHBoxLayout(self)
        for button in (self.previous_button, self.pause_button, self.next_button, self.stop_button):
            row.addWidget(button)
        row.addWidget(self.title_label, 1)          # the title takes the spare room
        row.addWidget(self.progress)
        row.addWidget(self.time_label)

        self.previous_button.clicked.connect(lambda: self._act(services.player_back, "Previous"))
        self.pause_button.clicked.connect(lambda: self._act(services.player_pause, "Play/Pause"))
        self.next_button.clicked.connect(lambda: self._act(services.player_skip, "Next"))
        self.stop_button.clicked.connect(lambda: self._act(services.player_quit, "Stop"))

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(_POLL_MS)
        poll.busy_changed.connect(self._poll_idle)
        self._set_enabled(False)

    def stop_polling(self) -> None:
        """Stop asking mpv. Called by: MainWindow.closeEvent()."""
        self._timer.stop()

    def refresh(self) -> None:
        """Ask mpv for its status.

        Only one question is out at a time: if the poller is busy, the
        refresh is remembered and runs as soon as it is free (_poll_idle),
        so a refresh asked after a button press is never lost.
        """
        if self._poll.busy:
            self._again = True
            return
        self._again = False
        self._poll.submit(services.player_status, self.show_status,
                          lambda message, bug: self._report(message, True), "Player status")

    def _poll_idle(self, busy: bool) -> None:
        """The poller is free again: run a refresh that had to wait."""
        if not busy and self._again:
            self.refresh()

    def show_status(self, status: services.PlayerStatus) -> None:
        """Show what mpv is doing. Called by: refresh() (on the window's thread)."""
        self._running = status.running
        self._set_enabled(status.running)
        if not status.running:
            self.title_label.setText("Nothing playing")
            self.time_label.setText(format_time(None) + " / " + format_time(None))
            self.progress.setValue(0)
        else:
            state = "Paused: " if status.paused else ""
            self.title_label.setText(state + (status.title or "(no title yet)"))
            self.time_label.setText(f"{format_time(status.played)} / {format_time(status.length)}")
            share = (status.played or 0) / status.length if status.length else 0
            self.progress.setValue(int(max(0.0, min(1.0, share)) * 1000))
        position = status.position if status.running else -2
        if position != self._last_position:
            self._last_position = position
            self.changed.emit()

    def _set_enabled(self, running: bool) -> None:
        """The buttons only work while a player runs."""
        for button in (self.previous_button, self.pause_button, self.next_button, self.stop_button):
            button.setEnabled(running)

    def _act(self, action: Callable[[], object], label: str) -> None:
        """Run one button's action on the player runner, then report and refresh.

        Each action returns None when no player was running; otherwise:
        Previous/Next: True = moved, False = already at the first/last track;
        Play/Pause: True = paused now, False = playing now; Stop: True = closed.
        """
        def done(result: object) -> None:
            """Explain the result in the log."""
            if result is None or (label == "Stop" and result is False):
                self._report("No player is running.", True)
            elif label == "Play/Pause":
                self._report("Paused." if result else "Playing.", False)
            elif label == "Stop":
                self._report("Player closed.", False)
            elif result is False:
                self._report(f"{label}: already at the "
                             + ("first" if label == "Previous" else "last") + " track.", False)
            self.refresh()
            self.changed.emit()
        self._player.submit(action, done, lambda message, bug: self._report(message, True), label)
