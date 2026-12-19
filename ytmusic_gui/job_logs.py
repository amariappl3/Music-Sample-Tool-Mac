"""ytmusic_gui/job_logs.py: JobLogWindow, the pop-out that shows background download logs.

One job at a time (the newest by default), or every job together ("All jobs").
While the window is open and "Live" is on, it re-reads the logs every 3 seconds
on the poll thread, so the window never waits on the disk. Logs and reports
older than 48 hours are not shown (the services layer removes them).
Copy puts the text on the clipboard; nothing is written to a file.

Overview: Beginner Guide, chapter "ytmusic_gui/job_logs.py".
"""

import time
from typing import Optional

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import YTMusicWrapperError

from .common import plain_label
from .workers import JobRunner

_ALL_JOBS = 0          # the picker's "All jobs" entry (job numbers start at 1)
_NEWEST = -1           # asks the reader to pick the newest job (resolved on the poll thread)
_REFRESH_MS = 3000     # how often a Live window re-reads the logs
_NO_JOBS = "No job has logged a warning in the last 48 hours."


class JobLogWindow(QDialog):
    """The Show logs window: a job picker, the log text, Live, Refresh, Copy and Close.

    Reads happen on the poll runner (services.download_job_logs,
    services.download_job_log). A read that fails is shown in the status line
    with a "!" and the previous text stays on screen.
    Called by: DownloadsPanel.open_logs().
    """

    def __init__(self, poll: JobRunner, parent: Optional[QWidget] = None) -> None:
        """Build the window on `parent`; nothing is read until it is shown or Refresh is pressed.

        Called by: DownloadsPanel.open_logs().
        """
        super().__init__(parent)
        self.setWindowTitle("Download logs")
        self.setModal(False)
        self.resize(640, 480)
        self._poll = poll
        self._jobs: list[tuple[int, str]] = []
        self._pending = False
        self._first_read = True
        self._asked = _NEWEST
        self._again = False

        self.picker = QComboBox()
        self.picker.setAccessibleName("Job to show")
        self.picker.setToolTip("Which job's warnings to show, or all jobs together")
        self.live = QCheckBox("Live")
        self.live.setChecked(True)
        self.live.setToolTip("Re-read the logs every 3 seconds while this window is open")
        self.status = plain_label("", stretch=True)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text.setAccessibleName("Warnings from the background downloader")
        self.text.setPlaceholderText("Reading the logs ...")
        self.copy_button = QPushButton("Copy text")
        self.copy_button.setToolTip("Copy what is shown to the clipboard (nothing is saved to a file)")
        self.refresh_button = QPushButton("Refresh")
        self.close_button = QPushButton("Close")

        top = QHBoxLayout()
        top.addWidget(self.picker, 1)
        top.addWidget(self.live)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.text, 1)
        bottom = QHBoxLayout()
        bottom.addWidget(self.status, 1)
        for button in (self.copy_button, self.refresh_button, self.close_button):
            bottom.addWidget(button)
        layout.addLayout(bottom)

        self.picker.currentIndexChanged.connect(lambda _i: self.refresh())
        self.live.toggled.connect(self._live_changed)
        self.copy_button.clicked.connect(self.copy)
        self.refresh_button.clicked.connect(self.refresh)
        self.close_button.clicked.connect(self.close)
        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        poll.busy_changed.connect(self._poll_idle)

    # ---- showing and hiding ------------------------------------------------

    def show_newest(self) -> None:
        """Show the window with the newest job selected (or All jobs when there are none).

        Called by: DownloadsPanel.open_logs().
        """
        self._first_read = True
        self.show()
        self.raise_()
        self.activateWindow()
        self.refresh()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802 - Qt's name
        """Start the Live timer when the window appears.

        Called by: Qt, when the window is shown.
        """
        super().showEvent(event)
        self._live_changed(self.live.isChecked())

    def hideEvent(self, event: QHideEvent) -> None:  # noqa: N802 - Qt's name
        """Stop the Live timer when the window is hidden (nothing is re-read then).

        Called by: Qt, when the window is hidden.
        """
        self._timer.stop()
        super().hideEvent(event)

    def _live_changed(self, on: bool) -> None:
        """Start or stop the Live timer. Called by: the Live check box (connected in __init__()), showEvent()."""
        if on and self.isVisible():
            self._timer.start()
            self.refresh()
        else:
            self._timer.stop()

    # ---- reading -----------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the logs on the poll runner. Skipped while a read is still running.

        Called by: the picker, Refresh, the Live timer, show_newest().
        """
        if self._pending or self._poll.busy:
            self._again = True          # run it as soon as the poll runner is free (_poll_idle)
            return
        self._again = False
        if self._first_read or self.picker.count() == 0:
            choice = _NEWEST
        else:
            choice = self.picker.currentData()
        self._first_read = False
        self._asked = choice
        self._pending = True
        self._poll.submit(lambda: self._fetch(choice), self._show, self._failed, "Read the job logs")

    def _poll_idle(self, busy: bool) -> None:
        """Clear the pending flag once the poll runner is free again. Called by: the poll runner's busy_changed."""
        if not busy:
            self._pending = False
            if self._again:
                self.refresh()

    @staticmethod
    def _fetch(choice: int) -> tuple[list[tuple[int, str]], int, str, str]:
        """Runs on the poll thread: (jobs, the choice actually shown, the text, a note).

        `choice` is _ALL_JOBS, _NEWEST or a job number. A job that is no longer
        shown (its report or its log has expired) falls back to All jobs, with
        a note saying why. A job whose log cannot be read inside All jobs is
        named in the text, not skipped, so "All jobs" never hides a failure.
        Called by: JobLogWindow.refresh().
        """
        jobs = services.download_job_logs()
        note = ""
        if choice == _NEWEST:
            choice = jobs[-1][0] if jobs else _ALL_JOBS
        if choice != _ALL_JOBS:
            if not any(job == choice for job, _label in jobs):
                note = f"Job {choice} has no warnings in the last 48 hours; showing all jobs."
                choice = _ALL_JOBS
            else:
                try:
                    return jobs, choice, services.download_job_log(choice), note
                except YTMusicWrapperError as exc:
                    note = f"{exc} Showing all jobs."
                    choice = _ALL_JOBS
        parts = []
        for job, label in jobs:
            try:
                body = services.download_job_log(job).rstrip("\n")
            except YTMusicWrapperError as exc:
                body = f"(could not read this job's log: {exc})"
            parts.append(f"=== Job {job} ({label}) ===\n{body}")
        return jobs, _ALL_JOBS, "\n\n".join(parts) if parts else _NO_JOBS, note

    def _show(self, result: tuple[list[tuple[int, str]], int, str, str]) -> None:
        """Runs on the window's thread: fill the picker, select the job whose text this is, then show the text.

        Keeps the scroll position, and goes to the end only when it was already there.
        Called by: the poll runner (on_done).
        """
        jobs, choice, text, note = result
        self._pending = False
        if self.picker.count() and self._asked != _NEWEST and self._asked != self.picker.currentData():
            self.refresh()              # the user picked another job while this was read: read that one now
            return
        if jobs != self._jobs or self.picker.count() == 0:
            self._fill_picker(jobs, choice)
        else:
            self.picker.blockSignals(True)
            self.picker.setCurrentIndex(max(0, self.picker.findData(choice)))
            self.picker.blockSignals(False)
        bar = self.text.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        position = bar.value()
        if self.text.toPlainText() != text:
            self.text.setPlainText(text)
        bar.setValue(bar.maximum() if at_end else position)
        stamp = time.strftime("%H:%M:%S")
        lines = text.count("\n") + 1 if text else 0
        message = f"Updated {stamp}: {len(jobs)} job(s) with warnings, {lines} line(s) shown."
        self.status.setText((note + " " if note else "") + message)

    def _fill_picker(self, jobs: list[tuple[int, str]], choice: int) -> None:
        """Rebuild the picker: All jobs first, then the jobs newest first, with `choice` selected.

        Called by: _show().
        """
        self.picker.blockSignals(True)
        self.picker.clear()
        self.picker.addItem("All jobs", _ALL_JOBS)
        for job, label in reversed(jobs):
            self.picker.addItem(f"Job {job} ({label})", job)
        self.picker.setCurrentIndex(max(0, self.picker.findData(choice)))
        self.picker.blockSignals(False)
        self._jobs = list(jobs)

    def _failed(self, message: str, bug: bool) -> None:
        """Show a failed read in the status line; the text on screen stays. Called by: the poll runner (on_error)."""
        self._pending = False
        prefix = "! " if not bug else "! (unexpected) "
        self.status.setText(prefix + message)

    # ---- copying -----------------------------------------------------------

    def copy(self) -> None:
        """Copy the shown text to the clipboard. Nothing is written to a file.

        Called by: the Copy button.
        """
        text = self.text.toPlainText()
        if not text or text == _NO_JOBS:
            self.status.setText("Nothing to copy yet.")
            return
        QApplication.clipboard().setText(text)
        self.status.setText(f"Copied {text.count(chr(10)) + 1} line(s) to the clipboard.")
