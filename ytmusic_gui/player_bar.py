"""ytmusic_gui/player_bar.py: PlayerBar, the controls for the kept-alive mpv.

    [|<]  ( > )  [>|]  [#]    Title of the track            [====o--------]  1:23 / 3:45
                              Playing / Paused

The bar asks mpv what it is doing about once a second (services.
player_status, on the "poll" runner) and shows it. The buttons run on the
"player" runner, so they never wait behind a slow search. Stop closes the
player; closing the window does not (music keeps playing, like the
command line's keep-alive).

Jumping (14.2.0): click or drag the bar, or use the arrow keys on it. The
jump is sent when you let go (or 0.2 s after the last key), never while
dragging, so mpv gets one request, not dozens; meanwhile the once-a-second
refresh leaves the bar where you put it.

The icons are drawn by icons.make_icon, in the palette's colours, so they
match the light and dark themes; Qt's built-in media icons are dark-only.
"""

from typing import Callable, Optional

from PySide6.QtCore import QEvent, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QHBoxLayout, QProxyStyle, QSizePolicy, QSlider, QStyle, QStyleHintReturn, QStyleOption, QToolButton,
    QVBoxLayout, QWidget,
)

from ytmusic_cli import services

from .common import format_time, plain_label
from .icons import make_icon
from .workers import JobRunner

_POLL_MS = 1000          # how often to ask mpv what it is doing
_SEEK_DELAY_MS = 200     # keys on the bar: jump this long after the last press
_STEPS = 1000            # the bar's resolution (positions from 0 to _STEPS)


class _ClickJumpsStyle(QProxyStyle):
    """A click on the bar jumps right there (Fusion's default moves a page per click)."""

    def styleHint(self, hint: QStyle.StyleHint, option: Optional[QStyleOption] = None,
                  widget: Optional[QWidget] = None, returnData: Optional[QStyleHintReturn] = None) -> int:
        """Left click sets the value where you click; every other hint is Fusion's."""
        if hint == QStyle.StyleHint.SH_Slider_AbsoluteSetButtons:
            return Qt.MouseButton.LeftButton.value
        return super().styleHint(hint, option, widget, returnData)


class PlayerBar(QWidget):
    """Previous / Play-Pause / Next / Stop, the current title, and the progress you can jump in.

    Signal:
        changed()   the player did something (another track, stopped): the
                    queue panel refreshes to move its "now playing" mark
    """

    changed = Signal()

    def __init__(self, player: JobRunner, poll: JobRunner,
                 report: Callable[[str, bool], None], parent: QWidget | None = None) -> None:
        """`player` runs the buttons, `poll` the status; `report(message, is_error)` shows results."""
        super().__init__(parent)
        self.setObjectName("playerBar")                 # theme.py styles the bar by this name
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._player, self._poll, self._report = player, poll, report
        self._last_position = -2              # to notice a change of track
        self._running = False
        self._paused = False
        self._length: Optional[float] = None  # the current track's length (seconds), for jumps
        self._seeking = False                 # a jump was sent and has not come back yet
        self._again = False                   # a refresh was asked while the poller was busy

        # Tooltips are fixed text, set where the button is made (test_14_gui reads the code to check).
        self.previous_button = self._button("Previous track", 32)
        self.previous_button.setToolTip("Previous track (Ctrl+Left)")
        self.pause_button = self._button("Play or pause", 44)
        self.pause_button.setToolTip("Play or pause (Space in the result or queue list)")
        self.pause_button.setObjectName("playButton")
        self.next_button = self._button("Next track", 32)
        self.next_button.setToolTip("Next track (Ctrl+Right)")
        self.stop_button = self._button("Stop", 32)
        self.stop_button.setToolTip("Stop: close the player. (Closing the window leaves the music playing.)")
        self.title_label = plain_label("Nothing playing", stretch=True)
        self.title_label.setObjectName("nowPlaying")
        self.state_label = plain_label("", stretch=True)
        self.time_label = plain_label(format_time(None) + " / " + format_time(None))
        self.time_label.setMinimumWidth(self.time_label.fontMetrics().horizontalAdvance("00:00:00 / 00:00:00"))
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # The slider keeps the old name `progress`: it still shows the progress.
        self.progress = QSlider(Qt.Orientation.Horizontal)
        self.progress.setRange(0, _STEPS)
        self.progress.setPageStep(_STEPS // 20)
        self.progress.setSingleStep(_STEPS // 100)
        self.progress.setToolTip("Click or drag to jump in the track; arrow keys move in small steps")
        self.progress.setAccessibleName("Position in the track")
        jump_style = _ClickJumpsStyle()
        jump_style.setParent(self.progress)            # Qt deletes it with the slider
        self.progress.setStyle(jump_style)
        self.progress.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(_SEEK_DELAY_MS)

        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(self.title_label)
        titles.addWidget(self.state_label)
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 12, 6)
        for button in (self.previous_button, self.pause_button, self.next_button, self.stop_button):
            row.addWidget(button)
        row.addSpacing(10)
        row.addLayout(titles, 2)                     # the title takes room ...
        row.addWidget(self.progress, 3)              # ... the bar a little more
        row.addWidget(self.time_label)

        self.previous_button.clicked.connect(self.previous_track)
        self.pause_button.clicked.connect(self.play_pause)
        self.next_button.clicked.connect(self.next_track)
        self.stop_button.clicked.connect(self.stop_player)
        # A mouse jump is sent on release; keys and page clicks after a short pause.
        self.progress.sliderReleased.connect(self._seek_now)
        self.progress.actionTriggered.connect(self._seek_soon)
        self._seek_timer.timeout.connect(self._seek_now)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(_POLL_MS)
        poll.busy_changed.connect(self._poll_idle)
        self._paint_icons()
        self._set_enabled(False)

    def _button(self, name: str, size: int) -> QToolButton:
        """An icon button, `size` pixels square, reachable by Tab; `name` is what screen readers say."""
        button = QToolButton()
        button.setAccessibleName(name)
        button.setIconSize(QSize(size - 12, size - 12))
        button.setFixedSize(size, size)
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        return button

    def _paint_icons(self) -> None:
        """(Re)draw the icons in the palette's colours. Called at start and when the theme changes."""
        pal = self.palette()
        text, on_accent = pal.color(QPalette.ColorRole.ButtonText), pal.color(QPalette.ColorRole.HighlightedText)
        off = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
        for button, kind in ((self.previous_button, "previous"), (self.next_button, "next"),
                             (self.stop_button, "stop")):
            button.setIcon(make_icon(kind, text, off))
        self._play_icon = make_icon("play", on_accent, off)
        self._pause_icon = make_icon("pause", on_accent, off)
        self._show_play_state()

    def changeEvent(self, event: QEvent) -> None:
        """The theme (palette) changed: redraw the icons in the new colours."""
        if event.type() == QEvent.Type.PaletteChange:
            self._paint_icons()
        super().changeEvent(event)

    def _show_play_state(self) -> None:
        """The big button shows Pause while playing, Play otherwise."""
        playing = self._running and not self._paused
        self.pause_button.setIcon(self._pause_icon if playing else self._play_icon)

    def stop_polling(self) -> None:
        """Stop asking mpv. Called by: MainWindow.closeEvent()."""
        self._timer.stop()
        self._seek_timer.stop()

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

    def _user_holds_bar(self) -> bool:
        """True while you drag the bar, or a jump is on its way: refreshes then leave it alone."""
        return self.progress.isSliderDown() or self._seek_timer.isActive() or self._seeking

    def show_status(self, status: services.PlayerStatus) -> None:
        """Show what mpv is doing. Called by: refresh() (on the window's thread)."""
        self._running, self._paused = status.running, status.paused
        self._length = status.length if status.running else None
        self._set_enabled(status.running)
        if not status.running:
            self.title_label.setText("Nothing playing")
            self.state_label.setText("")
            self.time_label.setText(format_time(None) + " / " + format_time(None))
            self.progress.setValue(0)
        else:
            self.title_label.setText(status.title or "(no title yet)")
            self.state_label.setText("Paused" if status.paused else "Playing")
            self.time_label.setText(f"{format_time(status.played)} / {format_time(status.length)}")
            if not self._user_holds_bar():
                share = (status.played or 0) / status.length if status.length else 0
                self.progress.setValue(int(max(0.0, min(1.0, share)) * _STEPS))
        self.progress.setEnabled(status.running and bool(status.length))
        self._show_play_state()
        position = status.position if status.running else -2
        if position != self._last_position:
            self._last_position = position
            self.changed.emit()

    def _set_enabled(self, running: bool) -> None:
        """The buttons only work while a player runs."""
        for button in (self.previous_button, self.pause_button, self.next_button, self.stop_button):
            button.setEnabled(running)

    # ---- jumping in the track ----------------------------------------------

    def _seek_soon(self, _action: int) -> None:
        """A key or a click moved the bar: jump shortly, unless a drag is going on (then on release)."""
        if not self.progress.isSliderDown():
            self._seek_timer.start()

    def _seek_now(self) -> None:
        """Send one jump to where the bar is now (on the player runner)."""
        self._seek_timer.stop()
        length = self._length
        if not self._running or not length:
            return
        seconds = self.progress.value() / _STEPS * length
        self._seeking = True

        def done(result: object) -> None:
            self._seeking = False
            if result is None:
                self._report("No player is running.", True)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            self._seeking = False
            self._report(message, True)
            self.refresh()

        self._player.submit(lambda: services.player_seek(seconds), done, failed, "Jump")

    # The menu and the keyboard use these, like the buttons (MainWindow).
    def play_pause(self) -> None:
        """Pause or resume (Space, the media key, Playback > Play / Pause)."""
        self._act(services.player_pause, "Play/Pause")

    def next_track(self) -> None:
        """Go to the next track (Ctrl+Right)."""
        self._act(services.player_skip, "Next")

    def previous_track(self) -> None:
        """Go to the previous track (Ctrl+Left)."""
        self._act(services.player_back, "Previous")

    def stop_player(self) -> None:
        """Close the player (Playback > Stop)."""
        self._act(services.player_quit, "Stop")

    def _act(self, action: Callable[[], object], label: str) -> None:
        """Run one button's action on the player runner, then report and refresh.

        Each action returns None when no player was running; otherwise:
        Previous/Next: True = moved, False = already at the first/last track;
        Play/Pause: True = paused now, False = playing now; Stop: True = closed.
        Called by: the buttons, and MainWindow's Playback menu and shortcuts.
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
