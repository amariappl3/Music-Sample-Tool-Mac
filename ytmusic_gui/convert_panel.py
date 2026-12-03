"""ytmusic_gui/convert_panel.py: ConvertPanel, the Convert page: change audio files to another format.

Overview: Beginner Guide, chapter "ytmusic_gui/convert_panel.py".
"""

import threading
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import DEFAULT_CHANNELS, DEFAULT_SAMPLE_RATE, YTMusicWrapperError, default_quality

from .common import HintList, ask_yes_no, plain_label, primary
from .workers import JobRunner

_DEFAULT_FORMAT = "mp3"
_PATH_ROLE = Qt.ItemDataRole.UserRole
_LABELS = {"converted": "OK", "skipped": "Skipped", "failed": "Failed"}
_EXPLAIN = ("Re-encodes the files you choose into another format (real conversion, tags and cover art kept). "
            "The new file goes beside the original. Converting from one lossy format to another loses a little "
            "quality each time, and nothing can add detail that was not there.")


class ConvertPanel(QWidget):
    """Choose files or a folder, the format and its settings, and Convert; one result line per file.

    Files are converted one at a time on their own background runner (so a long conversion never holds
    up the queue or the player). Stop ends the file being converted and skips the rest. With Replace on,
    each original is deleted only after its new file has been checked, and a question is asked before
    the run starts.
    """

    def __init__(self, runner: JobRunner, report: Callable[[str, bool], None], parent: Optional[QWidget] = None) -> None:
        """`runner` runs the conversions; `report(message, is_error)` shows problems and the summary.

        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self._runner, self._report = runner, report
        self._root: Optional[Path] = None
        self._stop = threading.Event()
        self._running = False
        self._queue: list[Path] = []
        self._total = 0
        self._counts = {"converted": 0, "skipped": 0, "failed": 0}
        self._options: Optional[services.ConvertOptions] = None
        self._build_widgets()
        self._build_layout()
        self._connect_signals()
        self._fill_choices()
        self._update_buttons()

    def _build_widgets(self) -> None:
        """Create the controls with their tooltips.

        Called by: ConvertPanel.__init__().
        """
        self.intro = plain_label(_EXPLAIN)
        self.intro.setWordWrap(True)
        self.add_files_button = QPushButton("Add files ...")
        self.add_files_button.setToolTip("Choose audio files of any kind (mp3, m4a, ogg, wma, flac, wav ...)")
        self.add_folder_button = QPushButton("Add folder ...")
        self.add_folder_button.setToolTip("Add the audio files in a folder (links are never followed)")
        self.subfolders = QCheckBox("Include subfolders")
        self.remove_button = QPushButton("Remove selected")
        self.clear_button = QPushButton("Clear")
        self.files = HintList("No files chosen. Add files or a folder.")
        self.audio_format = QComboBox()
        for name in services.CONVERT_FORMATS:
            self.audio_format.addItem(name, name)
        self.audio_format.setCurrentIndex(max(self.audio_format.findData(_DEFAULT_FORMAT), 0))
        self.audio_format.setToolTip("The format to convert to (--format). flac and wav are bigger, not better: "
                                     "they cannot restore what a lossy file already lost.")
        self.quality = QComboBox()
        self.quality.setToolTip("A bitrate (m4a, mp3, opus) or a bit depth (flac, wav) (--quality). auto: the "
                                "encoder's own choice. Lower: smaller files, a little less detail.")
        self.sample_rate = QComboBox()
        self.sample_rate.setToolTip("auto keeps the file's own rate (--sample-rate). 44.1k suits older players; "
                                    "32k, 22.05k and 16k make smaller files on purpose. Opus is always 48 kHz.")
        self.channels = QComboBox()
        self.channels.setToolTip("auto keeps the file's own (--channels); mono mixes both sides into one for "
                                 "smaller files.")
        self.replace = QCheckBox("Replace the original (delete it once the new file has been checked)")
        self.replace.setToolTip("Off: the original stays (--keep). On: each original is deleted, but only after the "
                                "new file is checked (right kind of audio, about the same length) and your library "
                                "and queue point at it (--replace). A file already in this format is re-encoded in "
                                "place. The choice is kept for next time (--default-mode).")
        self.replace.setChecked(False)
        self.convert_button = primary(QPushButton("Convert"))
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("End the file being converted and skip the rest (nothing is deleted)")
        self.results_heading = plain_label("Results", stretch=True)
        self.results = HintList("Results appear here, one line per file.")

    def _build_layout(self) -> None:
        """Place the controls: the file list and its buttons, the options, the buttons, the results.

        Called by: ConvertPanel.__init__().
        """
        pick = QHBoxLayout()
        for widget in (self.add_files_button, self.add_folder_button, self.subfolders):
            pick.addWidget(widget)
        pick.addStretch(1)
        pick.addWidget(self.remove_button)
        pick.addWidget(self.clear_button)
        form = QFormLayout()
        form.addRow("Format (--format):", self.audio_format)
        form.addRow("Quality (--quality):", self.quality)
        form.addRow("Sample rate (--sample-rate):", self.sample_rate)
        form.addRow("Channels (--channels):", self.channels)
        run = QHBoxLayout()
        run.addWidget(self.convert_button)
        run.addWidget(self.stop_button)
        run.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.intro)
        layout.addLayout(pick)
        layout.addWidget(self.files, 2)
        layout.addLayout(form)
        layout.addWidget(self.replace)
        layout.addLayout(run)
        layout.addWidget(self.results_heading)
        layout.addWidget(self.results, 2)

    def _connect_signals(self) -> None:
        """Wire the buttons and boxes.

        Called by: ConvertPanel.__init__().
        """
        self.add_files_button.clicked.connect(self.choose_files)
        self.add_folder_button.clicked.connect(self.choose_folder)
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(self.clear_files)
        self.audio_format.currentIndexChanged.connect(lambda _i: self._fill_choices())
        self.convert_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        self.files.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.replace.toggled.connect(self._replace_toggled)

    # ---- what is chosen ---------------------------------------------------------------------------

    def set_ready(self, root: Optional[Path]) -> None:
        """Called by MainWindow once the library folder is known; the saved Replace choice is read then.

        The library folder is where Replace finds the index and queue to update.
        """
        self._root = root
        self._runner.submit(services.replace_setting, self._show_saved_choice,
                            lambda message, bug: self._report(message, True), "Read convert settings")

    def _show_saved_choice(self, saved: object) -> None:
        """Show the saved Keep / Replace choice without asking or saving it again.

        Called by: JobRunner, on the window's thread, when the job that ConvertPanel.set_ready() submitted ends.
        """
        self.replace.blockSignals(True)
        self.replace.setChecked(saved is True)
        self.replace.blockSignals(False)

    def _fill_choices(self) -> None:
        """The quality, sample-rate and channels boxes offer what the format can take; the old choice is kept if it fits.

        Called by: ConvertPanel.__init__(), and Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        fmt = self.chosen_format()
        for box, choices, default in ((self.quality, services.AUDIO_QUALITIES.get(fmt, ()), default_quality(fmt)),
                                      (self.sample_rate, services.AUDIO_SAMPLE_RATES.get(fmt, ()), DEFAULT_SAMPLE_RATE),
                                      (self.channels, services.AUDIO_CHANNELS.get(fmt, ()), DEFAULT_CHANNELS)):
            keep = box.currentData()
            box.blockSignals(True)
            box.clear()
            for value in choices:
                box.addItem(value, value)
            box.setCurrentIndex(max(box.findData(keep if keep in choices else default), 0))
            box.blockSignals(False)
            box.setEnabled(not self._running and len(choices) > 1)

    def chosen_format(self) -> str:
        """The format picked.

        Called by: ConvertPanel._fill_choices(), ConvertPanel._fill_choices_enabled(), ConvertPanel.start().
        """
        return str(self.audio_format.currentData() or _DEFAULT_FORMAT)

    def paths(self) -> list[Path]:
        """The files in the list, in order.

        Called by: ConvertPanel.add_paths(), ConvertPanel.start().
        """
        return [Path(str(self.files.item(i).data(_PATH_ROLE))) for i in range(self.files.count())]

    def add_paths(self, names: list[str]) -> int:
        """Add files and folders (a folder: its audio files, with subfolders when ticked); returns how many were new.

        Names that cannot be used (missing, links, not audio folders) are reported, not dropped silently.
        Called by: the Add buttons.
        """
        found = services.find_audio_files(names, self.subfolders.isChecked())
        for problem in found.problems:
            self._report(problem, True)
        have = {str(path) for path in self.paths()}
        added = 0
        for path in found.files:
            if str(path) in have:
                continue
            item = QListWidgetItem(str(path))
            item.setData(_PATH_ROLE, str(path))
            self.files.addItem(item)
            have.add(str(path))
            added += 1
        if found.files and not added:
            self._report("Those files are already in the list.", False)
        self._update_buttons()
        return added

    def choose_files(self) -> None:
        """Add files: a file chooser.

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        names, _filter = QFileDialog.getOpenFileNames(self, "Choose audio files", str(self._root or Path.home()))
        if names:
            self.add_paths(names)

    def choose_folder(self) -> None:
        """Add the audio files of a folder: a folder chooser.

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        name = QFileDialog.getExistingDirectory(self, "Choose a folder", str(self._root or Path.home()))
        if name:
            self.add_paths([name])

    def remove_selected(self) -> None:
        """Take the selected row out of the list (the file itself is untouched).

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        row = self.files.currentRow()
        if row >= 0 and not self._running:
            self.files.takeItem(row)
        self._update_buttons()

    def clear_files(self) -> None:
        """Empty the list (the files themselves are untouched).

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        if not self._running:
            self.files.clear()
        self._update_buttons()

    def _drop(self, path: Path) -> None:
        """Take `path` out of the list (it was converted).

        Called by: ConvertPanel._one_done().
        """
        for row in range(self.files.count()):
            if self.files.item(row).data(_PATH_ROLE) == str(path):
                self.files.takeItem(row)
                return

    def _update_buttons(self) -> None:
        """Each button only when it can act.

        Called by: ConvertPanel.__init__(), ConvertPanel._finish(), ConvertPanel.add_paths(),
        ConvertPanel.clear_files(), ConvertPanel.remove_selected(), ConvertPanel.start(), and Qt (a slot connected in
        ConvertPanel._connect_signals()).
        """
        idle = not self._running
        has = self.files.count() > 0
        self.convert_button.setEnabled(idle and has)
        self.stop_button.setEnabled(self._running)
        self.remove_button.setEnabled(idle and self.files.currentRow() >= 0)
        self.clear_button.setEnabled(idle and has)
        for widget in (self.add_files_button, self.add_folder_button, self.subfolders, self.audio_format, self.replace):
            widget.setEnabled(idle)
        self._fill_choices_enabled()

    def _fill_choices_enabled(self) -> None:
        """Quality, rate and channels are switched off while a run is going, and when the format has no choice.

        Called by: ConvertPanel._update_buttons().
        """
        fmt = self.chosen_format()
        for box, choices in ((self.quality, services.AUDIO_QUALITIES.get(fmt, ())),
                             (self.sample_rate, services.AUDIO_SAMPLE_RATES.get(fmt, ())),
                             (self.channels, services.AUDIO_CHANNELS.get(fmt, ()))):
            box.setEnabled(not self._running and len(choices) > 1)

    def _replace_toggled(self, on: bool) -> None:
        """Replace was ticked or unticked: ticking asks first; the choice is saved either way.

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        if on and not ask_yes_no(self, "Replace the originals?",
                                 "With Replace on, each original file is DELETED once its converted file has been "
                                 "checked. Keep this on for next time?"):
            self.replace.blockSignals(True)
            self.replace.setChecked(False)
            self.replace.blockSignals(False)
            return
        self._runner.submit(lambda: services.store_replace(on), None,
                            lambda message, bug: self._report(message, True), "Save convert settings")

    # ---- converting -------------------------------------------------------------------------------

    def start(self) -> None:
        """Convert every file in the list with the settings shown (asks first when Replace is on).

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        if self._running:
            return
        files = self.paths()
        if not files:
            self._report("Add files or a folder first.", False)
            return
        try:
            options = services.convert_options(self.chosen_format(), str(self.quality.currentData()),
                                               str(self.sample_rate.currentData()), str(self.channels.currentData()),
                                               self.replace.isChecked())
        except YTMusicWrapperError as exc:
            self._report(str(exc), True)
            return
        if options.replace and not ask_yes_no(
                self, "Replace the originals?",
                f"{len(files)} file(s) will be converted to {options.format}. Each original is deleted after its new "
                "file has been checked. Continue?"):
            return
        self._options, self._queue, self._total = options, list(files), len(files)
        self._counts = {"converted": 0, "skipped": 0, "failed": 0}
        self._stop.clear()
        self._running = True
        self.results.clear()
        self.results.set_hint("")
        self._update_buttons()
        self._next()

    def stop(self) -> None:
        """Stop: the file being converted is ended and removed, the rest are not started.

        Called by: Qt (a slot connected in ConvertPanel._connect_signals()).
        """
        self._stop.set()
        if self._running:
            self.results_heading.setText("Stopping ...")

    def stop_all(self) -> None:
        """The window is closing: end any conversion now. Called by: MainWindow.closeEvent()."""
        self._stop.set()

    def _next(self) -> None:
        """Start the next file, or finish when none are left or Stop was pressed.

        Called by: ConvertPanel._one_done(), ConvertPanel._one_failed(), ConvertPanel.start().
        """
        options = self._options
        if options is None or self._stop.is_set() or not self._queue:
            self._finish()
            return
        path = self._queue.pop(0)
        done = self._total - len(self._queue)
        self.results_heading.setText(f"Converting {done} of {self._total}: {path.name}")
        root, stop = self._root, self._stop
        self._runner.submit(lambda: services.convert_file(path, options, root, stop.is_set),
                            self._one_done, self._one_failed, f"Convert {path.name}")

    def _one_done(self, result: object) -> None:
        """A file is finished: show its line, count it, take it off the list when converted, go on.

        Called by: JobRunner, on the window's thread, when the job that ConvertPanel._next() submitted ends.
        """
        if isinstance(result, services.ConvertResult):
            self._counts[result.status] = self._counts.get(result.status, 0) + 1
            line = f"{_LABELS.get(result.status, result.status)}: {result.message}"
            self.results.addItem(line)
            self.results.scrollToBottom()
            if result.status == "converted":
                self._drop(result.source)
        self._next()

    def _one_failed(self, message: str, bug: bool) -> None:
        """The job itself broke (not the file): say so, count it, and stop when it was a bug.

        Called by: JobRunner, on the window's thread, when the job that ConvertPanel._next() submitted fails.
        """
        self._counts["failed"] += 1
        self._report(message, True)
        self.results.addItem(f"Failed: {message}")
        if bug:
            self._stop.set()
        self._next()

    def _finish(self) -> None:
        """The run is over: the summary line, the buttons back.

        Called by: ConvertPanel._next().
        """
        was_stopped = self._stop.is_set()
        left = len(self._queue)
        self._queue = []
        self._running = False
        summary = (f"{self._counts['converted']} converted, {self._counts['skipped']} skipped, "
                   f"{self._counts['failed']} failed" + (f", {left} not started" if left else ""))
        self.results_heading.setText(("Stopped. " if was_stopped else "Done. ") + summary)
        self._report(("Convert stopped: " if was_stopped else "Convert: ") + summary, self._counts["failed"] > 0)
        self._update_buttons()
