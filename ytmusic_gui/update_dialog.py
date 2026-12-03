"""ytmusic_gui/update_dialog.py: the progress window for the Update button.

Overview: Beginner Guide, chapter "ytmusic_gui/update_dialog.py".

One QDialog, one read-only QPlainTextEdit, one Close button. Owns no update logic: MainWindow
hands it the updater's lines (they arrive through MainWindow.update_line, on the window's thread)
and, at the end, the outcome. Every line is drawn as plain text, never interpreted as HTML.
One dialog per run: MainWindow deletes the last one when a new check starts.
"""

from typing import Optional

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from .common import plain_label


class UpdateDialog(QDialog):
    """A read-only log of one update check (and install)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """An empty log and a Close button, usable once the run has finished.

        Called by: MainWindow.update_app().
        """
        super().__init__(parent)
        self.setWindowTitle("Update")
        self.resize(720, 420)
        self.setModal(False)
        self._running = True
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self._buttons.rejected.connect(self.close)
        self._close_button().setEnabled(False)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label("Every line from the update is kept here. The main window cannot "
                                     "be closed while an update is installing."))
        layout.addWidget(self._log, 1)
        layout.addWidget(self._buttons)

    def _close_button(self) -> QPushButton:
        """The Close button.

        Called by: UpdateDialog.__init__(), UpdateDialog.mark_finished().
        """
        return self._buttons.button(QDialogButtonBox.StandardButton.Close)

    def append(self, line: str) -> None:
        """Add one line to the log, and keep the newest line in view.

        Called by: MainWindow._update_line_arrived().
        """
        self._log.appendPlainText(line.rstrip("\n"))
        bar = self._log.verticalScrollBar()
        bar.setValue(bar.maximum())

    def mark_finished(self, message: str) -> None:
        """Mark the run as ended: the outcome last in the log, and Close usable.

        Called by: MainWindow._update_finished().
        """
        self._running = False
        self._log.appendPlainText("")
        self._log.appendPlainText(message)
        self._close_button().setEnabled(True)
        self._close_button().setFocus()

    def closeEvent(self, event: QCloseEvent) -> None:
        """While the run goes on, closing only hides the dialog (the Update button shows it again).

        Called by: Qt, when the window is closed.
        """
        if self._running:
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)
