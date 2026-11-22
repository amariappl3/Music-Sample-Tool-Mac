"""ytmusic_gui/log_panel.py: LogPanel, the message log at the bottom of the window.

Every message the shared core sends through get_ui().say() lands here, as
do the results and errors of what you do in the window. Problems are
marked with "!" so they stand out. The log keeps the last 500 lines.
"""

import time

from PySide6.QtCore import Slot
from PySide6.QtWidgets import QPlainTextEdit, QWidget

_MAX_LINES = 500


class LogPanel(QPlainTextEdit):
    """A read-only, plain-text list of messages, newest at the bottom."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)                    # you can select and copy, not type
        self.setMaximumBlockCount(_MAX_LINES)     # older lines drop off; memory stays small
        self.setPlaceholderText("Messages appear here.")

    @Slot(str, bool)
    def add(self, text: str, error: bool = False) -> None:
        """Add one message (several lines are fine). `error` marks it with "!".

        QPlainTextEdit only ever shows plain text, so text from YouTube cannot
        format itself. Called by: QtUI.say() (through a signal), the panels.
        """
        stamp = time.strftime("%H:%M:%S")
        mark = "!" if error else " "
        for line in (text.splitlines() or [""]):
            self.appendPlainText(f"{stamp} {mark} {line}")
