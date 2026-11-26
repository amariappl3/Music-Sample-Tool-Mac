"""ytmusic_gui/downloads_panel.py: DownloadsPanel, the Downloads page.

Overview: Beginner Guide, chapter "ytmusic_gui/downloads_panel.py".
"""

from typing import Callable, Optional

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLineEdit, QListWidgetItem,
    QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.answers import custom_tags
from ytmusic_cli.constants import (
    _ALBUM_FILL_MODES, _MAX_LIMIT, _MAX_QUERY, AUDIO_FORMATS, AUDIO_QUALITIES, DEFAULT_AUDIO_FORMAT,
    AUDIO_CHANNELS, AUDIO_SAMPLE_RATES, DEFAULT_CHANNELS, DEFAULT_SAMPLE_RATE, DOWNLOAD_KINDS, default_quality,
)

from .common import (
    DeferredRefresh, HintList, OptionsSection, ask_choice, ask_yes_no, clean, number_box, plain_label, primary,
    text_box,
)
from .job_logs import JobLogWindow
from .workers import JobRunner

_REFRESH_MS = 3000


def _ask_custom_tags(parent: QWidget, defaults: dict[str, object]) -> Optional[dict[str, object]]:
    """Ask for the artist, album, title and track number typed for one track. None when cancelled or not valid.

    The form starts from `defaults` (the question's own tags, when it has them). A
    value that fails the check is named in a message, and nothing is sent.
    Called by: DownloadsPanel.answer_selected().
    """
    dialog = QDialog(parent)
    dialog.setWindowTitle("Custom metadata")
    form = QFormLayout(dialog)
    fields: dict[str, QLineEdit] = {}
    for name, label in (("artist", "Artist"), ("album", "Album"), ("title", "Title"),
                        ("track_number", "Track number")):
        field = QLineEdit(str(defaults.get(name) or ""))
        field.setMaxLength(_MAX_QUERY)
        form.addRow(label, field)
        fields[name] = field
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if not dialog.exec():
        return None
    number_text = fields["track_number"].text().strip()
    track_number: object = None if not number_text else (int(number_text) if number_text.isdecimal()
                                                         else number_text)
    tags, problem = custom_tags({"artist": fields["artist"].text(), "album": fields["album"].text(),
                                 "title": fields["title"].text(), "track_number": track_number})
    if tags is None:
        QMessageBox.warning(parent, "Custom metadata", problem)
        return None
    return tags


class DownloadsPanel(QWidget, DeferredRefresh):
    """Start downloads, watch the background downloader, answer its questions.

    Signal:
        waiting_changed(count)   how many questions wait (MainWindow shows it in the sidebar)
    """

    waiting_changed = Signal(int)

    def __init__(self, work: JobRunner, poll: JobRunner, report: Callable[[str, bool], None],
                 login: Callable[[], Optional[str]], parent: Optional[QWidget] = None) -> None:
        """`work` starts downloads and sends answers, `poll` re-reads the state; `report` shows results;
        `login()` is the window's login (the sidebar's; None = anonymous first)."""
        super().__init__(parent)
        self._work, self._poll, self._report, self._login = work, poll, report, login
        self._client: Optional[services.YouTubeMusic] = None
        self._questions: list[services.DownloadQuestion] = []
        self._again = False
        self._log_window: Optional[JobLogWindow] = None
        self._shown: tuple = ()

        self._build_widgets()
        self._build_layout()
        self._connect_signals()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        poll.busy_changed.connect(self._poll_idle)
        self._fill_qualities()
        self.set_ready(None)

    def _build_widgets(self) -> None:
        """Create the panel's controls (their tooltips and starting values)."""
        self.target = text_box("A link or ID, or (for a song) what to search for", _MAX_QUERY)
        self.kind = QComboBox()
        for kind in DOWNLOAD_KINDS:
            self.kind.addItem(kind.capitalize(), kind)
        self._default_format = DEFAULT_AUDIO_FORMAT
        self.audio_format = QComboBox()
        self.audio_format.addItem(f"Default ({self._default_format})", None)
        for fmt in AUDIO_FORMATS:
            self.audio_format.addItem(fmt, fmt)
        self.kind.setToolTip("What the link or ID is: a song, an album or a playlist")
        self.audio_format.setToolTip("The audio format to save. A format picked here is used for the next "
                                     "download only (--format); Make default keeps it for every download "
                                     "(--default-format). flac and wav are bigger, not better: YouTube's "
                                     "audio is already compressed.")
        self._default_quality: dict[str, str] = {}
        self.audio_quality = QComboBox()
        self.audio_quality.setToolTip("The quality to save, for the format in use: a bitrate (m4a, mp3, opus) "
                                      "or a bit depth (flac, wav). auto: YouTube's own stream or the encoder's "
                                      "choice. Picked here: the next download only (--quality); Make default "
                                      "keeps it for this format (--default-quality). Lower: smaller files, a "
                                      "little less detail; higher than YouTube's own audio (about 128-160 "
                                      "kbps) only makes the file bigger.")
        self._default_rate: dict[str, str] = {}
        self.sample_rate = QComboBox()
        self.sample_rate.setToolTip("The sample rate: auto keeps YouTube's (48 kHz, sometimes 44.1); 44.1k "
                                    "suits older players and CDs; 32k, 22.05k and 16k make smaller files on "
                                    "purpose (22.05k: fine for speech; 16k: phone quality). Picked here: the "
                                    "next download only (--sample-rate); Make default keeps it for this "
                                    "format. Opus is always 48 kHz.")
        self._default_channels: dict[str, str] = {}
        self.channels = QComboBox()
        self.channels.setToolTip("The channels (14.4.2): auto keeps YouTube's (almost always stereo); mono "
                                 "mixes both sides into one for smaller files. Picked here: the next "
                                 "download only (--channels); Make default keeps it for this format.")
        self.default_button = QPushButton("Make default")
        self.default_button.setToolTip("Use the picked format, quality, sample rate and channels for every "
                                       "later download, here and in a terminal")
        self.download_button = primary(QPushButton("Download"))
        self.download_button.setToolTip("Hand it to the background downloader (Enter in the box)")
        self.options = OptionsSection()
        self.index = number_box(1, _MAX_LIMIT, 1)
        self.limit = number_box(1, _MAX_LIMIT, 100)
        self.album_fill = QComboBox()
        for mode in _ALBUM_FILL_MODES:
            self.album_fill.addItem("Ask (a menu)" if mode == "ask" else mode, mode)
        self.keep_video = QCheckBox("Keep the video too (--video)")
        self.replace = QCheckBox("Download again and replace tracks you already have (--no-skip-existing)")
        self.never_ask = QCheckBox("Never ask: keep tracks you have, leave each file as downloaded, "
                                   "offer no login (--yes)")
        for label, widget in (("Search result, for a song (--index):", self.index),
                              ("Playlist tracks (--limit):", self.limit),
                              ("Album gaps (--album-fill):", self.album_fill),
                              ("", self.keep_video), ("", self.replace), ("", self.never_ask)):
            self.options.add_row(label, widget)
        self.state = QPlainTextEdit()
        self.state.setReadOnly(True)          # plain text only: titles cannot format themselves
        self.state.setPlaceholderText("The background downloader's state appears here.")
        self.waiting_heading = plain_label("Waiting for your answer: none", stretch=True)
        self.questions = HintList("No downloads are waiting for an answer.")
        self.answer_button = QPushButton("Answer ...")
        self.answer_button.setToolTip("Answer the selected question (double-click does the same)")
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip("Read the downloader's state now (it is re-read every 3 seconds)")
        self.logs_button = QPushButton("Show logs")
        self.logs_button.setToolTip("Open the warnings the background downloader logged (last 48 hours)")
        self.stop_button = QPushButton("Stop downloader")
        self.stop_button.setToolTip("Drop the tracks not started yet and the waiting questions; "
                                    "a track being downloaded finishes first")
    def _build_layout(self) -> None:
        """Place the controls in their rows: the format row, the options, the status and the buttons."""
        top = QHBoxLayout()
        top.addWidget(self.target, 1)
        top.addWidget(self.kind)
        top.addWidget(self.audio_format)
        top.addWidget(self.audio_quality)
        top.addWidget(self.sample_rate)
        top.addWidget(self.channels)
        top.addWidget(self.default_button)
        top.addWidget(self.download_button)
        buttons = QHBoxLayout()
        for button in (self.answer_button, self.refresh_button, self.logs_button, self.stop_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.options)
        layout.addWidget(self.state, 2)
        layout.addWidget(self.waiting_heading)
        layout.addWidget(self.questions, 1)
        layout.addLayout(buttons)
    def _connect_signals(self) -> None:
        """Connect every control to what it does."""
        self.target.returnPressed.connect(self.download_typed)
        self.download_button.clicked.connect(self.download_typed)
        self.answer_button.clicked.connect(self.answer_selected)
        self.questions.itemDoubleClicked.connect(lambda _item: self.answer_selected())
        self.questions.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.refresh_button.clicked.connect(self.refresh)
        self.stop_button.clicked.connect(self.stop_downloader)
        self.logs_button.clicked.connect(self.open_logs)
        self.default_button.clicked.connect(self.make_default)
        self.audio_format.currentIndexChanged.connect(lambda _i: self._fill_qualities())
        self.audio_quality.currentIndexChanged.connect(lambda _i: self._update_buttons())
        self.sample_rate.currentIndexChanged.connect(lambda _i: self._update_buttons())
        self.channels.currentIndexChanged.connect(lambda _i: self._update_buttons())
    def set_ready(self, client: Optional[services.YouTubeMusic]) -> None:
        """Called by MainWindow once the YouTube Music client is ready; starts the refresh timer."""
        self._client = client
        for widget in (self.target, self.kind, self.audio_format, self.audio_quality, self.sample_rate,
                       self.channels, self.download_button):
            widget.setEnabled(client is not None)
        if client is not None:
            self._timer.start(_REFRESH_MS)
            self.refresh()
            self._work.submit(self._read_defaults, lambda value: self._show_defaults(*value),
                              lambda message, bug: self._report(message, True), "Read the download format")
        self._fill_qualities()

    # ---- the format ----------------------------------------------------------

    @staticmethod
    def _read_defaults() -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
        """The saved format, and each format's quality, sample rate and channels (on a worker: reads a file)."""
        return (services.download_format_default(),
                {fmt: services.download_quality_default(fmt) for fmt in AUDIO_FORMATS},
                {fmt: services.download_sample_rate_default(fmt) for fmt in AUDIO_FORMATS},
                {fmt: services.download_channels_default(fmt) for fmt in AUDIO_FORMATS})

    def _show_defaults(self, fmt: str, qualities: dict[str, str],
                       rates: Optional[dict[str, str]] = None,
                       channels: Optional[dict[str, str]] = None) -> None:
        """Show the saved defaults as the boxes' first entries. Called by: set_ready(), make_default()."""
        self._default_format, self._default_quality = fmt, dict(qualities)
        self._default_rate = dict(rates or {})
        self._default_channels = dict(channels or {})
        self.audio_format.setItemText(0, f"Default ({fmt})")
        self._fill_qualities()

    def format_in_use(self) -> str:
        """The format the next download will use: the picked one, else the saved default."""
        return self.chosen_format() or self._default_format

    def _fill_qualities(self) -> None:
        """The quality, sample-rate and channels boxes offer what the format in use can take; first: its default."""
        fmt = self.format_in_use()
        boxes = ((self.audio_quality, AUDIO_QUALITIES.get(fmt, ()),
                  self._default_quality.get(fmt, default_quality(fmt)), self.chosen_quality()),
                 (self.sample_rate, AUDIO_SAMPLE_RATES.get(fmt, ()),
                  self._default_rate.get(fmt, DEFAULT_SAMPLE_RATE), self.chosen_rate()),
                 (self.channels, AUDIO_CHANNELS.get(fmt, ()),
                  self._default_channels.get(fmt, DEFAULT_CHANNELS), self.chosen_channels()))
        for box, choices, default, keep in boxes:
            box.blockSignals(True)
            box.clear()
            box.addItem(f"Default ({default})", None)
            for value in choices:
                box.addItem(value, value)
            found = box.findData(keep) if keep else -1
            box.setCurrentIndex(found if found > 0 else 0)
            box.blockSignals(False)
            box.setEnabled(self._client is not None and len(choices) > 1)
        self._update_buttons()

    def chosen_channels(self) -> Optional[str]:
        """The channels picked for the next download, or None for the format's saved default."""
        data = self.channels.currentData() if hasattr(self, "channels") else None
        return str(data) if data else None

    def chosen_rate(self) -> Optional[str]:
        """The sample rate picked for the next download, or None for the format's saved default."""
        data = self.sample_rate.currentData() if hasattr(self, "sample_rate") else None
        return str(data) if data else None

    def chosen_quality(self) -> Optional[str]:
        """The quality picked for the next download, or None for the format's saved default."""
        data = self.audio_quality.currentData() if hasattr(self, "audio_quality") else None
        return str(data) if data else None

    def chosen_format(self) -> Optional[str]:
        """The format picked for the next download, or None for the saved default."""
        data = self.audio_format.currentData()
        return str(data) if data else None

    def make_default(self) -> None:
        """Save the picked format, quality, sample rate and/or channels as defaults (--default-format ...)."""
        fmt, quality, rate = self.chosen_format(), self.chosen_quality(), self.chosen_rate()
        channels = self.chosen_channels()
        if (fmt is None and quality is None and rate is None and channels is None) or self._client is None:
            return
        target_format = fmt or self._default_format

        def save() -> tuple[list[str], tuple[str, dict[str, str], dict[str, str], dict[str, str]]]:
            said = []
            if fmt is not None:
                said.append(services.set_download_format_default(fmt))
            if quality is not None:
                said.append(services.set_download_quality_default(target_format, quality))
            if rate is not None:
                said.append(services.set_download_sample_rate_default(target_format, rate))
            if channels is not None:
                said.append(services.set_download_channels_default(target_format, channels))
            clash = services.download_defaults_problem(target_format)
            if clash:
                said.append(f"Note: the saved {target_format} settings do not fit together yet: {clash}")
            return said, self._read_defaults()

        def done(value: tuple[list[str], tuple[str, dict[str, str], dict[str, str], dict[str, str]]]) -> None:
            said, defaults = value
            self.audio_format.blockSignals(True)
            self.audio_format.setCurrentIndex(0)
            self.audio_format.blockSignals(False)
            self._show_defaults(*defaults)
            self.audio_quality.setCurrentIndex(0)
            self.sample_rate.setCurrentIndex(0)
            self.channels.setCurrentIndex(0)
            self._report("\n".join(said), False)

        self._work.submit(save, done, lambda message, bug: self._report(message, True), "Save the download format")

    def open_logs(self) -> None:
        """Open the Show logs window (one window, reused), on the newest job.

        Called by: the Show logs button.
        """
        if self._log_window is None:
            self._log_window = JobLogWindow(self._poll, self.window())
        self._log_window.show_newest()

    def stop_polling(self) -> None:
        """Stop re-reading the state. Called by: MainWindow.closeEvent()."""
        self._timer.stop()

    def _update_buttons(self) -> None:
        """Answer needs a selected question; Make default needs a picked format."""
        self.answer_button.setEnabled(self.questions.currentRow() >= 0)
        fmt, quality, rate = self.chosen_format(), self.chosen_quality(), self.chosen_rate()
        in_use = self.format_in_use()
        new_format = fmt is not None and fmt != self._default_format
        new_quality = quality is not None and quality != self._default_quality.get(in_use, default_quality(in_use))
        new_rate = rate is not None and rate != self._default_rate.get(in_use, DEFAULT_SAMPLE_RATE)
        channels = self.chosen_channels()
        new_channels = channels is not None and channels != self._default_channels.get(in_use, DEFAULT_CHANNELS)
        self.default_button.setEnabled(self._client is not None
                                       and (new_format or new_quality or new_rate or new_channels))

    # ---- the state -------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the downloader's state on the poll runner (never starts the downloader).

        If the poller is busy, the refresh waits until it is free (_poll_idle).
        """
        if self._poll.busy:
            self._again = True
            return
        self._again = False
        self._poll.submit(services.download_status, self.show_status,
                          lambda message, bug: self._report(message, True), "Download status")


    def show_status(self, status: services.DownloadStatus) -> None:
        """Show `status`: the summary, the recent jobs, the waiting questions (selection kept)."""
        text = "\n".join(status.summary + ([""] + status.recent if status.recent else []))
        if self.state.toPlainText() != text:
            self.state.setPlainText(text)
        self._questions = status.questions
        count = len(status.questions)
        shown = tuple((question.id, question.text) for question in status.questions)
        if shown != self._shown:                       # re-drawn only when the questions changed
            self._shown = shown
            self._show_questions(status.questions)
        self.waiting_heading.setText(f"Waiting for your answer: {count or 'none'}")
        self.waiting_changed.emit(count)
        self._update_buttons()

    def _show_questions(self, questions: list[services.DownloadQuestion]) -> None:
        """Fill the question list, keeping the selected question and the scroll position."""
        selected = self._selected_id()
        scroll = self.questions.verticalScrollBar().value()
        self.questions.clear()
        for question in questions:
            item = QListWidgetItem(question.text)
            item.setData(Qt.ItemDataRole.UserRole, question.id)
            self.questions.addItem(item)
            if selected is not None and question.id == selected:
                self.questions.setCurrentItem(item)
        self.questions.verticalScrollBar().setValue(scroll)

    def _selected_id(self) -> object:
        """The downloader's ID of the selected question, or None."""
        item = self.questions.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    # ---- starting a download ---------------------------------------------

    def download_typed(self) -> None:
        """Download what is typed in the box, as the chosen kind."""
        target = clean(self.target.text(), _MAX_QUERY)
        if target:
            self.download(target, str(self.kind.currentData()), target)

    def download(self, target: str, kind: str, label: str) -> None:
        """Queue `target` (a song, album or playlist) with the background downloader.

        Album gaps are filled the way you choose in a dialog; hidden album
        tracks may offer your auth file (services.start_download).
        Called by: download_typed(), and MainWindow for the search panel's Download button.
        """
        client = self._client
        if client is None:
            return
        audio_format = self.chosen_format()
        audio_quality = self.chosen_quality()
        sample_rate = self.chosen_rate()
        channels = self.chosen_channels()
        if (audio_quality is not None or sample_rate is not None or channels is not None) and audio_format is None:
            audio_format = self._default_format
        self.audio_format.setCurrentIndex(0)         # picked for this download only
        self.audio_quality.setCurrentIndex(0)
        self.sample_rate.setCurrentIndex(0)
        self.channels.setCurrentIndex(0)
        fill_mode = self.album_fill.currentData()
        index, limit = self.index.value(), self.limit.value()
        album_fill = None if fill_mode == "ask" else str(fill_mode)
        video, skip_existing = self.keep_video.isChecked(), not self.replace.isChecked()
        never_ask, login = self.never_ask.isChecked(), self._login()

        def done(lines: list[str]) -> None:
            self._report("\n".join(lines), False)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            self._report(message, True)
            self.refresh()

        self._report(f"Looking up {label!r} to download ...", False)
        self._work.submit(lambda: services.start_download(
            client, target, kind, audio_format=audio_format, audio_quality=audio_quality,
            sample_rate=sample_rate, channels=channels, index=index, limit=limit,
            album_fill=album_fill, video=video, skip_existing=skip_existing, never_ask=never_ask,
            login=login), done, failed, "Download")

    # ---- answering ---------------------------------------------------------

    def answer_selected(self) -> None:
        """Ask the answer for the selected question in a dialog, then send it.

        A question whose answer can be saved offers a checkbox to answer
        every question with the same problem the same way.
        """
        wanted = self._selected_id()
        question = next((q for q in self._questions if q.id == wanted), None)
        if question is None:
            return
        picked = ask_choice(self, "A download needs your answer", question.text,
                            [label for _key, label in question.choices],
                            check_text=("Use this answer for every question with the same "
                                        "problem, now and later in this session")
                            if question.can_save else "")
        if picked is None:
            return
        row, apply_all = picked
        key = question.choices[row][0]
        tags: Optional[dict[str, object]] = None
        if key == "custom":
            # Custom tags are for one track: never saved for every question, and asked for here.
            apply_all = False
            detail = question.raw.get("detail") if isinstance(question.raw, dict) else None
            tags = _ask_custom_tags(self, detail if isinstance(detail, dict) else {})
            if tags is None:
                return

        def done(result: tuple[bool, str]) -> None:
            recorded, message = result
            self._report(message, not recorded)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            self._report(message, True)
            self.refresh()

        self._work.submit(lambda: services.answer_download_question(question, key, apply_all, tags),
                          done, failed, "Answer")

    def stop_downloader(self) -> None:
        """Stop the background downloader, after asking."""
        if not ask_yes_no(self, "Stop the downloader",
                          "Stop the background downloader? Tracks not started yet and the "
                          "waiting questions are dropped; a track being downloaded finishes."):
            return

        def done(message: str) -> None:
            self._report(message, False)
            self.refresh()

        self._work.submit(services.stop_downloader, done,
                          lambda message, bug: self._report(message, True), "Stop downloader")
