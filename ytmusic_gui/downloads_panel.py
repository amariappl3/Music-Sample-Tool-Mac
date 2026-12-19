"""ytmusic_gui/downloads_panel.py: DownloadsPanel, the Downloads page.

Overview: Beginner Guide, chapter "ytmusic_gui/downloads_panel.py".
"""

from pathlib import Path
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
    DOWNLOAD_KINDS, default_quality,
)

from .common import (
    DeferredRefresh, HintList, OptionsSection, ask_choice, ask_yes_no, clean, number_box, plain_label, primary,
    text_box,
)
from .job_logs import JobLogWindow
from .upload_dialog import UploadDialog
from .workers import JobRunner

_REFRESH_MS = 3000
_CONFIRM_LINES = 25        # the most lines of the upload check shown in its yes/no box (all go to the log)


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
        `login()` is the window's login (the sidebar's; None = anonymous first).
        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self._work, self._poll, self._report, self._login = work, poll, report, login
        self._client: Optional[services.YouTubeMusic] = None
        self._root: Optional[Path] = None              # the window's library folder (set_ready); uploads check against it
        self._later = services.SavedForLater()
        self._deferrable = 0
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
        """Create the panel's controls (their tooltips and starting values).

        Called by: DownloadsPanel.__init__().
        """
        self.target = text_box("A link or ID, or (for a song or podcast) what to search for", _MAX_QUERY)
        self.kind = QComboBox()
        for kind in DOWNLOAD_KINDS:
            self.kind.addItem(kind.capitalize(), kind)
        self._default_format = DEFAULT_AUDIO_FORMAT
        self.audio_format = QComboBox()
        self.audio_format.addItem(f"Default ({self._default_format})", None)
        for fmt in AUDIO_FORMATS:
            self.audio_format.addItem(fmt, fmt)
        self.kind.setToolTip("What the link or ID is: a song (or episode), an album, a playlist or a podcast")
        self.audio_format.setToolTip("The format you would like. It is a preference, not a promise: YouTube decides "
                                     "what it offers, and the file may be converted from it. Picked here: the "
                                     "next download only (--format); Make default keeps it for every download "
                                     "(--default-format). flac and wav are bigger, not better: YouTube's audio "
                                     "is already compressed.")
        self._default_quality: dict[str, str] = {}
        self.audio_quality = QComboBox()
        self.audio_quality.setToolTip("The quality you would like, for the format in use: a bitrate (m4a, mp3, "
                                      "opus) or a bit depth (flac, wav). A preference, not a promise: it cannot "
                                      "add detail YouTube's own audio (about 128-160 kbps) does not have. "
                                      "Picked here: the next download only (--quality); Make default keeps it "
                                      "for this format (--default-quality). Lower: smaller files, a little "
                                      "less detail.")
        self.default_button = QPushButton("Make default")
        self.default_button.setToolTip("Use the picked format and quality for every later download, here and "
                                       "in a terminal")
        self.preference_note = plain_label("Format and quality are preferences, not guarantees: YouTube decides "
                                           "what it offers. To change a file you already have (format, bitrate, "
                                           "sample rate, channels), use the Convert page.")
        self.preference_note.setWordWrap(True)
        self.download_button = primary(QPushButton("Download"))
        self.download_button.setToolTip("Hand it to the background downloader (Enter in the box)")
        self.options = OptionsSection()
        self.index = number_box(1, _MAX_LIMIT, 1)
        self.limit = number_box(1, _MAX_LIMIT, 100)
        self.album_fill = QComboBox()
        for mode in _ALBUM_FILL_MODES:
            self.album_fill.addItem("Ask (a menu)" if mode == "ask" else mode, mode)
        self.order = QComboBox()
        self.order.addItem("Newest first (as YouTube Music lists them)", "newest")
        self.order.addItem("Oldest first (from episode 1)", "oldest")
        self.order.setToolTip("For a podcast download: which episodes go first when there are more than the "
                              "limit. Ignored for songs, albums and playlists (download --order).")
        self.keep_video = QCheckBox("Keep the video too (--video)")
        self.replace = QCheckBox("Download again and replace tracks you already have (--no-skip-existing)")
        self.never_ask = QCheckBox("Never ask: keep tracks you have, leave each file as downloaded, "
                                   "offer no login (--yes)")
        for label, widget in (("Search result, for a song (--index):", self.index),
                              ("Playlist tracks (--limit):", self.limit),
                              ("Album gaps (--album-fill):", self.album_fill),
                              ("Podcast episodes (--order):", self.order),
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
        self.later_save_button = QPushButton("Save failed for later")
        self.later_save_button.setToolTip("Keep the tracks YouTube's limit stopped (\"Requested format is not "
                                          "available\") in a list to try again in a few hours (download --defer). "
                                          "The downloader also does this by itself when it quits after 10 idle minutes.")
        self.later_run_button = QPushButton("Queue saved downloads")
        self.later_run_button.setToolTip("Queue everything saved for later (download --later); asks first if "
                                         "the wait is not over")
        self.later_clear_button = QPushButton("Clear saved")
        self.later_clear_button.setToolTip("Forget everything saved for later (download --later-clear)")
        self.upload_button = QPushButton("Upload to Drive ...")
        self.upload_button.setToolTip("Choose audio files or a folder and upload them to your Google Drive "
                                      "(gdrive upload). Sign in first on the Logins page.")
        self.stop_button = QPushButton("Stop downloader")
        self.stop_button.setToolTip("Drop the tracks not started yet and the waiting questions; "
                                    "a track being downloaded finishes first")
    def _build_layout(self) -> None:
        """Place the controls in their rows: the format row, the options, the status and the buttons.

        Called by: DownloadsPanel.__init__().
        """
        top = QHBoxLayout()
        top.addWidget(self.target, 1)
        top.addWidget(self.kind)
        top.addWidget(self.audio_format)
        top.addWidget(self.audio_quality)
        top.addWidget(self.default_button)
        top.addWidget(self.download_button)
        buttons = QHBoxLayout()
        for button in (self.answer_button, self.refresh_button, self.logs_button, self.later_save_button,
                       self.later_run_button, self.later_clear_button, self.upload_button, self.stop_button):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.preference_note)
        layout.addWidget(self.options)
        layout.addWidget(self.state, 2)
        layout.addWidget(self.waiting_heading)
        layout.addWidget(self.questions, 1)
        layout.addLayout(buttons)
    def _connect_signals(self) -> None:
        """Connect every control to what it does.

        Called by: DownloadsPanel.__init__().
        """
        self.target.returnPressed.connect(self.download_typed)
        self.download_button.clicked.connect(self.download_typed)
        self.answer_button.clicked.connect(self.answer_selected)
        self.questions.itemDoubleClicked.connect(lambda _item: self.answer_selected())
        self.questions.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.refresh_button.clicked.connect(self.refresh)
        self.stop_button.clicked.connect(self.stop_downloader)
        self.later_save_button.clicked.connect(self.save_for_later)
        self.later_run_button.clicked.connect(self.queue_saved)
        self.later_clear_button.clicked.connect(self.clear_saved)
        self.logs_button.clicked.connect(self.open_logs)
        self.upload_button.clicked.connect(self.upload_to_drive)
        self.default_button.clicked.connect(self.make_default)
        self.audio_format.currentIndexChanged.connect(lambda _i: self._fill_qualities())
        self.audio_quality.currentIndexChanged.connect(lambda _i: self._update_buttons())
    def set_ready(self, client: Optional[services.YouTubeMusic], root: Optional[Path] = None) -> None:
        """Called by MainWindow once the YouTube Music client and library folder are ready; starts the refresh timer.

        Upload to Drive needs the library folder (the checks keep uploads inside it), not the client, so it
        is enabled by `root` alone.
        """
        self._client = client
        self._root = root
        self.upload_button.setEnabled(root is not None)
        for widget in (self.target, self.kind, self.audio_format, self.audio_quality,
                       self.download_button):
            widget.setEnabled(client is not None)
        if client is not None:
            self._timer.start(_REFRESH_MS)
            self.refresh()
            self._work.submit(self._read_defaults, lambda value: self._show_defaults(*value),
                              lambda message, bug: self._report(message, True), "Read the download format")
        self._fill_qualities()
        self._update_later_buttons()

    # ---- the format ----------------------------------------------------------

    @staticmethod
    def _read_defaults() -> tuple[str, dict[str, str]]:
        """The saved format, and each format's quality (on a worker: reads a file).

        Called by: DownloadsPanel.make_default(), and JobRunner, on the window's thread, when the job that
        DownloadsPanel.set_ready() submitted ends.
        """
        return (services.download_format_default(),
                {fmt: services.download_quality_default(fmt) for fmt in AUDIO_FORMATS})

    def _show_defaults(self, fmt: str, qualities: dict[str, str]) -> None:
        """Show the saved defaults as the boxes' first entries. Called by: set_ready(), make_default()."""
        self._default_format, self._default_quality = fmt, dict(qualities)
        self.audio_format.setItemText(0, f"Default ({fmt})")
        self._fill_qualities()

    def format_in_use(self) -> str:
        """The format the next download will use: the picked one, else the saved default.

        Called by: DownloadsPanel._fill_qualities(), DownloadsPanel._update_buttons().
        """
        return self.chosen_format() or self._default_format

    def _fill_qualities(self) -> None:
        """The quality box offers what the format in use can take; first: its saved default.

        Called by: DownloadsPanel.__init__(), DownloadsPanel._show_defaults(), DownloadsPanel.set_ready(), and Qt (a
        slot connected in DownloadsPanel._connect_signals()).
        """
        fmt = self.format_in_use()
        choices = AUDIO_QUALITIES.get(fmt, ())
        keep = self.chosen_quality()
        box = self.audio_quality
        box.blockSignals(True)
        box.clear()
        box.addItem(f"Default ({self._default_quality.get(fmt, default_quality(fmt))})", None)
        for value in choices:
            box.addItem(value, value)
        found = box.findData(keep) if keep else -1
        box.setCurrentIndex(found if found > 0 else 0)
        box.blockSignals(False)
        box.setEnabled(self._client is not None and len(choices) > 1)
        self._update_buttons()

    def chosen_quality(self) -> Optional[str]:
        """The quality picked for the next download, or None for the format's saved default.

        Called by: DownloadsPanel._fill_qualities(), DownloadsPanel._update_buttons(), DownloadsPanel.download(),
        DownloadsPanel.make_default().
        """
        data = self.audio_quality.currentData() if hasattr(self, "audio_quality") else None
        return str(data) if data else None

    def chosen_format(self) -> Optional[str]:
        """The format picked for the next download, or None for the saved default.

        Called by: DownloadsPanel._update_buttons(), DownloadsPanel.download(), DownloadsPanel.format_in_use(),
        DownloadsPanel.make_default().
        """
        data = self.audio_format.currentData()
        return str(data) if data else None

    def make_default(self) -> None:
        """Save the picked format and/or quality as defaults (--default-format, --default-quality).

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        fmt, quality = self.chosen_format(), self.chosen_quality()
        if (fmt is None and quality is None) or self._client is None:
            return
        target_format = fmt or self._default_format

        def save() -> tuple[list[str], tuple[str, dict[str, str]]]:
            """Worker part: save the chosen default audio format and quality, and return what was said for the window to show.

            Called by: JobRunner, on its background thread, as the job that DownloadsPanel.make_default() submitted.
            """
            said = []
            if fmt is not None:
                said.append(services.set_download_format_default(fmt))
            if quality is not None:
                said.append(services.set_download_quality_default(target_format, quality))
            return said, self._read_defaults()

        def done(value: tuple[list[str], tuple[str, dict[str, str]]]) -> None:
            """Window part: clear the format box and show the saved defaults.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.make_default() submitted
            ends.
            """
            said, defaults = value
            self.audio_format.blockSignals(True)
            self.audio_format.setCurrentIndex(0)
            self.audio_format.blockSignals(False)
            self._show_defaults(*defaults)
            self.audio_quality.setCurrentIndex(0)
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
        """Answer needs a selected question; Make default needs a picked format.

        Called by: DownloadsPanel._fill_qualities(), DownloadsPanel.show_status(), and Qt (a slot connected in
        DownloadsPanel._connect_signals()).
        """
        self.answer_button.setEnabled(self.questions.currentRow() >= 0)
        fmt, quality = self.chosen_format(), self.chosen_quality()
        in_use = self.format_in_use()
        new_format = fmt is not None and fmt != self._default_format
        new_quality = quality is not None and quality != self._default_quality.get(in_use, default_quality(in_use))
        self.default_button.setEnabled(self._client is not None and (new_format or new_quality))

    # ---- the state -------------------------------------------------------

    def refresh(self) -> None:
        """Re-read the downloader's state on the poll runner (never starts the downloader).

        If the poller is busy, the refresh waits until it is free (_poll_idle).

        Called by: DeferredRefresh._poll_idle(), DownloadsPanel.answer_selected(), DownloadsPanel.download(),
        DownloadsPanel.set_ready(), DownloadsPanel.stop_downloader(), and Qt (a slot connected in
        DownloadsPanel.__init__(), DownloadsPanel._connect_signals()).
        """
        if self._poll.busy:
            self._again = True
            return
        self._again = False
        client = self._client
        self._poll.submit(lambda: self._read_state(client), lambda value: self.show_status(*value),
                          lambda message, bug: self._report(message, True), "Download status")


    def show_status(self, status: services.DownloadStatus, later: Optional[services.SavedForLater] = None) -> None:
        """Show `status`: the summary, the saved-for-later line, the recent jobs, the waiting questions (selection kept).

        Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.refresh() submitted ends.
        """
        self._later = later if later is not None else services.SavedForLater()
        self._deferrable = status.deferrable
        text = "\n".join(status.summary + self._later.lines + ([""] + status.recent if status.recent else []))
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
        self._update_later_buttons()

    def _show_questions(self, questions: list[services.DownloadQuestion]) -> None:
        """Fill the question list, keeping the selected question and the scroll position.

        Called by: DownloadsPanel.show_status().
        """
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
        """The downloader's ID of the selected question, or None.

        Called by: DownloadsPanel._show_questions(), DownloadsPanel.answer_selected().
        """
        item = self.questions.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    # ---- starting a download ---------------------------------------------

    def download_typed(self) -> None:
        """Download what is typed in the box, as the chosen kind.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        target = clean(self.target.text(), _MAX_QUERY)
        if target:
            self.download(target, str(self.kind.currentData()), target)

    def download(self, target: str, kind: str, label: str) -> None:
        """Queue `target` (a song or episode, album, playlist or podcast) with the background downloader.

        Album gaps are filled the way you choose in a dialog; hidden album
        tracks may offer your auth file (services.start_download).
        Called by: download_typed(), and MainWindow._connect_signals() for the search panel's Download button.
        """
        client = self._client
        if client is None:
            return
        audio_format = self.chosen_format()
        audio_quality = self.chosen_quality()
        if audio_quality is not None and audio_format is None:
            audio_format = self._default_format
        self.audio_format.setCurrentIndex(0)         # picked for this download only
        self.audio_quality.setCurrentIndex(0)
        fill_mode = self.album_fill.currentData()
        index, limit = self.index.value(), self.limit.value()
        album_fill = None if fill_mode == "ask" else str(fill_mode)
        video, skip_existing = self.keep_video.isChecked(), not self.replace.isChecked()
        never_ask, login = self.never_ask.isChecked(), self._login()
        order = str(self.order.currentData()) if kind == "podcast" else None

        def done(lines: list[str]) -> None:
            """Window part: show the lookup's report lines, then refresh the list.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.download() submitted ends.
            """
            self._report("\n".join(lines), False)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: show the failure (as a bug when it is one), then refresh the list.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.download() submitted fails.
            """
            self._report(message, True)
            self.refresh()

        self._report(f"Looking up {label!r} to download ...", False)
        self._work.submit(lambda: services.start_download(
            client, target, kind, audio_format=audio_format, audio_quality=audio_quality,
            index=index, limit=limit,
            album_fill=album_fill, video=video, skip_existing=skip_existing, never_ask=never_ask,
            login=login, order=order), done, failed, "Download")

    # ---- uploading to Google Drive (gdrive upload) -------------------------
    # Three steps, as in the terminal: choose (UploadDialog), check and show what would go
    # (services.gdrive_upload_preview, the command's lines before its question), then, only on Yes,
    # queue it (services.gdrive_upload, which checks again). Both checks run on the work runner: they
    # read the keyring and every file, and ffprobe is never run on the window's thread.

    def upload_to_drive(self) -> None:
        """Choose what to upload, check it, ask, then hand it to the background downloader's upload thread.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        root = self._root
        if root is None:
            self._report("Wait until the window is ready (the library is being opened).", True)
            return
        dialog = UploadDialog(root, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = {**dialog.choices().as_kwargs(), "outdir": str(root)}

        def checked(lines: list[str]) -> None:
            """Window part: every line goes to the message log; ask with them (shortened if very long), then queue.

            Called by: JobRunner, on the window's thread, when the check that upload_to_drive() submitted ends.
            """
            self._report("\n".join(lines), False)
            shown = lines if len(lines) <= _CONFIRM_LINES else [
                *lines[:_CONFIRM_LINES], f"... and {len(lines) - _CONFIRM_LINES} more line(s), all in the message log."]
            if not ask_yes_no(self, "Upload to Google Drive",
                              "\n".join([*shown, "", "Upload these files to your Google Drive?"])):
                self._report("Cancelled; nothing was uploaded.", False)
                return
            self._work.submit(lambda: services.gdrive_upload(**options), queued, failed, "Upload to Drive")

        def queued(lines: list[str]) -> None:
            """Window part: say the job number (the last line), then show it in the status list.

            Called by: JobRunner, on the window's thread, when the upload that checked() submitted is queued.
            """
            self._report(lines[-1] + " Follow it here, or with: download --status", False)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: show why nothing was checked or queued (not signed in, no audio, a cap, a refusal).

            Called by: JobRunner, on the window's thread, when the check or the upload that upload_to_drive()
            or checked() submitted fails.
            """
            self._report(message, True)
            self.refresh()

        self._report("Checking the files to upload ...", False)
        self._work.submit(lambda: services.gdrive_upload_preview(**options), checked, failed, "Check files to upload")

    # ---- answering ---------------------------------------------------------

    def answer_selected(self) -> None:
        """Ask the answer for the selected question in a dialog, then send it.

        A question whose answer can be saved offers a checkbox to answer
        every question with the same problem the same way.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        wanted = self._selected_id()
        question = next((q for q in self._questions if q.id == wanted), None)
        if question is None:
            return
        heading = "An upload needs your answer" if question.kind == "upload" else "A download needs your answer"
        picked = ask_choice(self, heading, question.text,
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
            """Window part: show the answer's result message, then refresh the list.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.answer_selected() submitted
            ends.
            """
            recorded, message = result
            self._report(message, not recorded)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: show the failure, then refresh the list.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.answer_selected() submitted
            fails.
            """
            self._report(message, True)
            self.refresh()

        self._work.submit(lambda: services.answer_download_question(question, key, apply_all, tags),
                          done, failed, "Answer")

    # ---- saved for later ---------------------------------------------------

    @staticmethod
    def _read_state(client: Optional[services.YouTubeMusic]) -> tuple[services.DownloadStatus, services.SavedForLater]:
        """The downloader's state and the saved-for-later list (on a worker: reads files and a socket).

        Called by: DownloadsPanel.refresh(), through the poll runner.
        """
        return services.download_status(), services.saved_for_later(client)

    def _update_later_buttons(self) -> None:
        """Save needs failed tracks the downloader holds; Queue and Clear need a saved list.

        Called by: DownloadsPanel.show_status(), DownloadsPanel.set_ready().
        """
        ready = self._client is not None
        self.later_save_button.setEnabled(ready and self._deferrable > 0)
        self.later_run_button.setEnabled(ready and self._later.tracks > 0)
        self.later_clear_button.setEnabled(ready and self._later.tracks > 0)

    def save_for_later(self) -> None:
        """Save the tracks YouTube's limit stopped for later (`download --defer`).

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        def done(lines: list[str]) -> None:
            """Window part: show what was saved, then refresh.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.save_for_later() submitted ends.
            """
            self._report("\n".join(lines), False)
            self.refresh()

        self._work.submit(services.save_for_later, done,
                          lambda message, bug: self._report(message, True), "Save for later")

    def queue_saved(self) -> None:
        """Queue everything saved for later (`download --later`); asks first when the wait is not over.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        client = self._client
        if client is None or self._later.tracks <= 0:
            return
        now = False
        if not self._later.ready:
            if not ask_yes_no(self, "Queue saved downloads",
                              f"The saved tracks are not ready for {services.describe_wait(self._later.seconds_left)}: "
                              "YouTube may still be limiting your connection, and they may fail the same way. "
                              "Queue them anyway?"):
                return
            now = True
        login, never_ask = self._login(), self.never_ask.isChecked()

        def done(lines: list[str]) -> None:
            """Window part: show the job that was queued, then refresh.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.queue_saved() submitted ends.
            """
            self._report("\n".join(lines), False)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: show the failure, then refresh.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.queue_saved() submitted fails.
            """
            self._report(message, True)
            self.refresh()

        self._work.submit(lambda: services.queue_saved_for_later(client, now=now, login=login, never_ask=never_ask),
                          done, failed, "Queue saved downloads")

    def clear_saved(self) -> None:
        """Forget everything saved for later (`download --later-clear`), after asking.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        client = self._client
        if client is None or self._later.tracks <= 0:
            return
        if not ask_yes_no(self, "Clear saved downloads",
                          f"Forget the {self._later.tracks} track(s) saved for later? They are not downloaded."):
            return

        def done(message: str) -> None:
            """Window part: show the result, then refresh.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.clear_saved() submitted ends.
            """
            self._report(message, False)
            self.refresh()

        self._work.submit(lambda: services.clear_saved_for_later(client), done,
                          lambda message, bug: self._report(message, True), "Clear saved downloads")

    def stop_downloader(self) -> None:
        """Stop the background downloader, after asking.

        Called by: Qt (a slot connected in DownloadsPanel._connect_signals()).
        """
        if not ask_yes_no(self, "Stop the downloader",
                          "Stop the background downloader? Tracks not started yet and the "
                          "waiting questions are dropped; a track being downloaded finishes."):
            return

        def done(message: str) -> None:
            """Window part: show the stop result, then refresh the list.

            Called by: JobRunner, on the window's thread, when the job that DownloadsPanel.stop_downloader() submitted
            ends.
            """
            self._report(message, False)
            self.refresh()

        self._work.submit(services.stop_downloader, done,
                          lambda message, bug: self._report(message, True), "Stop downloader")
