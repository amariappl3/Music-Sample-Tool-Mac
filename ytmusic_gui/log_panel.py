"""ytmusic_gui/log_panel.py: LogPanel, the message log at the bottom of the window.

Overview: Beginner Guide, chapter "ytmusic_gui/log_panel.py".
"""

import time

from PySide6.QtCore import Slot
from PySide6.QtWidgets import QPlainTextEdit, QWidget

_MAX_LINES = 500


class LogPanel(QPlainTextEdit):
    """A read-only, plain-text list of messages, newest at the bottom."""

    def __init__(self, parent: QWidget | None = None) -> None:
        """A read-only log box that keeps only its last _MAX_LINES lines.

        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(_MAX_LINES)
        self.setPlaceholderText("Messages appear here.")

    @Slot(str, bool)
    def add(self, text: str, error: bool = False) -> None:
        """Add one message (several lines are fine). `error` marks it with "!".

        QPlainTextEdit only ever shows plain text, so text from YouTube cannot
        format itself.
        Called by: MainWindow.report().
        """
        stamp = time.strftime("%H:%M:%S")
        mark = "!" if error else " "
        for line in (text.splitlines() or [""]):
            self.appendPlainText(f"{stamp} {mark} {line}")
