"""ytmusic_gui/main_window.py: MainWindow, which puts the panels together.

    +----------------------------+-------------------------+
    | SearchPanel                | QueuePanel              |
    |                            |                         |
    +----------------------------+-------------------------+
    | PlayerBar                                            |
    +------------------------------------------------------+
    | LogPanel (messages)                                  |
    +------------------------------------------------------+
      status bar: the latest message

Start-up (start()): the same preparation as every command (services.
startup), the YouTube Music client and the library folder are made on the
work runner; until then search and the queue are disabled.
Closing (closeEvent): timers stop, waiting questions get "no answer", the
runners stop. The player is NOT stopped: music keeps playing, as with the
command line's keep-alive. Press Stop to close it.
"""

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QMainWindow, QMessageBox, QSplitter, QVBoxLayout, QWidget

from ytmusic_cli import services

from .bridge import QtUI
from .log_panel import LogPanel
from .player_bar import PlayerBar
from .queue_panel import QueuePanel
from .search_panel import SearchPanel
from .workers import JobRunner

_STATUS_MS = 8000         # how long a message stays in the status bar


class MainWindow(QMainWindow):
    """The whole window. Create it on the window's thread, then call start()."""

    def __init__(self, ui: QtUI, *, outdir: str, auth: Optional[str], use_tracker: bool) -> None:
        """Build the panels and runners. Nothing slow happens here (see start())."""
        super().__init__()
        self._ui = ui
        self._outdir, self._auth, self._use_tracker = outdir, auth, use_tracker
        self.setWindowTitle(f"YouTube Music {services.__version__}")
        self.resize(1100, 700)

        # Three background threads; see ytmusic_gui/__init__.py, THREADS.
        self.work = JobRunner("work", self)
        self.player = JobRunner("player", self)
        self.poll = JobRunner("poll", self)

        self.log = LogPanel()
        self.search = SearchPanel(self.work, self.report)
        self.queue = QueuePanel(self.work, self.poll, self.report)
        self.player_bar = PlayerBar(self.player, self.poll, self.report)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.search)
        split.addWidget(self.queue)
        split.setSizes([600, 500])
        lower = QSplitter(Qt.Orientation.Vertical)
        lower.addWidget(split)
        lower.addWidget(self.log)
        lower.setSizes([520, 120])
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.addWidget(lower, 1)
        layout.addWidget(self.player_bar)
        self.setCentralWidget(body)

        # Messages from the shared core (get_ui().say) go to the log.
        ui.parent_window = self
        ui.message.connect(self.report)
        for runner in (self.work, self.player, self.poll):
            runner.problem.connect(self.report)
        self.work.busy_changed.connect(self._show_busy)
        # Changes that move the "now playing" mark or the queue refresh it.
        self.search.queue_changed.connect(self.queue.refresh)
        self.player_bar.changed.connect(self.queue.refresh)

    def report(self, message: str, error: bool = False) -> None:
        """Show a message in the log and the status bar. Errors are marked "!".

        Called by: every panel, QtUI.say() (through a signal), the runners.
        """
        self.log.add(message, error)
        first_line = message.splitlines()[0] if message else ""
        self.statusBar().showMessage(("Problem: " if error else "") + first_line, _STATUS_MS)

    def _show_busy(self, busy: bool) -> None:
        """Show a busy pointer while the work runner has work."""
        if busy:
            self.setCursor(Qt.CursorShape.BusyCursor)
        else:
            self.unsetCursor()

    def start(self) -> None:
        """Prepare in the background: the start-up checks, the client, the library folder.

        Called by: app.main(), right after the window is shown.
        """
        self.report(f"Starting YouTube Music {services.__version__} ...")
        outdir, auth, use_tracker = self._outdir, self._auth, self._use_tracker

        def work() -> tuple[services.YouTubeMusic, Path]:
            services.startup(outdir)
            client = services.make_client(auth=auth, use_tracker=use_tracker, outdir=outdir)
            return client, services.library_root(outdir)

        def ready(value: tuple[services.YouTubeMusic, Path]) -> None:
            client, root = value
            self.search.set_ready(client, root)
            self.queue.set_ready(root)
            self.report(f"Ready. Library: {root}")
            self.search.words.setFocus()

        def failed(message: str, bug: bool) -> None:
            self.report(message, True)
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Critical)
            box.setWindowTitle("YouTube Music could not start")
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(message)
            box.exec()

        self.work.submit(work, ready, failed, "Start-up")

    def closeEvent(self, event: QCloseEvent) -> None:
        """Closing: stop the timers, release waiting questions, stop the runners.

        The player keeps playing (keep-alive); the window says so in the log
        if it is running.
        """
        self.player_bar.stop_polling()
        self.queue.stop_polling()
        self._ui.shutdown()
        for runner in (self.work, self.player, self.poll):
            runner.stop()
        super().closeEvent(event)
