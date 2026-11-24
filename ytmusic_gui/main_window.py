"""ytmusic_gui/main_window.py: MainWindow, which puts the panels together.

    File  View  Playback  Logins  Help                      the menus (14.2.0)
    +-----------+------------------------------------------+
    | Sidebar   | the page chosen on the left:             |
    | (pages,   |   Listen     SearchPanel | QueuePanel    |
    |  and the  |   Downloads  DownloadsPanel              |
    |  window's |   Logins     LoginsPanel                 |
    |  login)   |   Browse     BrowsePanel                 |
    |           |   Help       HelpPanel                   |
    |           +------------------------------------------+
    |           | LogPanel (View > Show message log)       |
    +-----------+------------------------------------------+
    | PlayerBar                                            |
    +------------------------------------------------------+
      status bar: the latest message | the job running | [Log]

The sidebar counts the download questions waiting for your answer. With
the log hidden, a problem is never missed: the status bar shows it, and
the [Log] button says how many came in while the log was hidden.

Keyboard (also in Help > Keyboard shortcuts):
    Ctrl+1 ... Ctrl+5   the pages          Ctrl+F   the search box
    Space               play / pause, in the result and queue lists
    Ctrl+Left / Right   previous / next track (in a text box they move by word)
    Esc                 drop the jobs still waiting their turn (workers.py)
    Ctrl+L  the log     Ctrl+,  Settings    F1  Help    Ctrl+Q  close the window

Start-up (start()): the same preparation as every command (services.
startup), the YouTube Music client and the library folder are made on the
work runner; until then search and the queue are disabled.
Closing (closeEvent): timers stop, waiting questions get "no answer", the
runners stop, and the logins this window opened are deleted at once (a
crash leaves a note, so the next start deletes them: services.startup).
The player is NOT stopped: music keeps playing, as with the command
line's keep-alive. Press Stop to close it.
"""

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QActionGroup, QCloseEvent, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QHBoxLayout, QMainWindow, QMessageBox, QSplitter, QStackedWidget, QToolButton, QVBoxLayout,
    QWidget,
)

from ytmusic_cli import services

from ytmusic_cli.constants import _DEFAULT_LIBRARY, YTMusicWrapperError
from ytmusic_cli.keyring_logins import _delete_unlocked_copies

from . import settings as window_settings
from . import theme
from .bridge import QtUI
from .browse_panel import BrowsePanel
from .downloads_panel import DownloadsPanel
from .help_panel import HelpPanel
from .log_panel import LogPanel
from .logins_panel import LoginsPanel
from .notes_box import NotesBox
from .player_bar import PlayerBar
from .queue_panel import QueuePanel
from .results_view import ResultsView
from .common import plain_label
from .search_panel import SearchPanel
from .sidebar import BROWSE, DOWNLOADS, HELP, LISTEN, LOGINS, PAGES, Sidebar
from .workers import JobRunner

_STATUS_MS = 8000         # how long a message stays in the status bar
_COPIES_AFTER_MS = 4000   # a note's archival copies are written this long after its last save

# Help > Keyboard shortcuts (fixed text; shown as plain text).
SHORTCUTS = """\
Ctrl+1 ... Ctrl+5     Listen, Downloads, Logins, Browse, Help
Ctrl+F                the search box
Enter                 search / download / look up (in its box)
Space                 play or pause, while the result list or the queue has focus
Ctrl+Left, Ctrl+Right previous / next track (in a text box they move by word)
Double-click          a song plays; an album or playlist is added to the queue
Esc                   drop the jobs still waiting their turn; a search or lookup
                      that is running has its result ignored (a running play,
                      add or download always finishes)
Ctrl+L                show or hide the message log
Ctrl+,                Settings
F1                    Help
Ctrl+Q                close the window (the music keeps playing)
"""


class MainWindow(QMainWindow):
    """The whole window. Create it on the window's thread, then call start()."""

    def __init__(self, ui: QtUI, *, outdir: str, auth: Optional[str], use_tracker: bool) -> None:
        """Build the panels and runners. Nothing slow happens here (see start())."""
        super().__init__()
        self._ui = ui
        # Options given to `gui` win for this run; otherwise the saved settings count.
        self._settings = window_settings.load()
        self._given = (outdir != _DEFAULT_LIBRARY, auth is not None, not use_tracker)
        self._outdir = outdir if self._given[0] else self._settings.outdir
        self._auth = auth if self._given[1] else self._settings.auth
        self._use_tracker = use_tracker if self._given[2] else self._settings.use_tracker
        self.setWindowTitle(f"YouTube Music {services.__version__}")
        self.resize(1100, 700)

        # Four background threads; see ytmusic_gui/__init__.py, THREADS.
        self.work = JobRunner("work", self)
        self.player = JobRunner("player", self)
        self.poll = JobRunner("poll", self)
        self.logins_runner = JobRunner("logins", self)
        self._runners = (self.work, self.player, self.poll, self.logins_runner)

        # The sidebar holds the window's one login (14.2.0); the panels ask it when they act.
        self.sidebar = Sidebar()
        login = self.sidebar.login.value
        self.log = LogPanel()
        self.search = SearchPanel(self.work, self.report, login)
        self.queue = QueuePanel(self.work, self.poll, self.report, login)
        self.player_bar = PlayerBar(self.player, self.poll, self.report)
        self.downloads = DownloadsPanel(self.work, self.poll, self.report, login)
        self.logins = LoginsPanel(self.logins_runner, self.report)
        self.browse = BrowsePanel(self.work, self.report)
        self.help = HelpPanel()
        self.notes = NotesBox(self.report, lambda: self._settings.notes_editor, self._save_notes_editor)
        # Archival copies (14.4.1) are refreshed a few seconds after a note's last save, not at every
        # pause in typing: writing a tag rewrites the whole track file.
        self._library_root: Optional[Path] = None
        self._copies_due: set[str] = set()
        self._copies_timer = QTimer(self)
        self._copies_timer.setSingleShot(True)
        self._copies_timer.setInterval(_COPIES_AFTER_MS)
        self._copies_timer.timeout.connect(self._write_note_copies)
        self.notes.note_saved.connect(self._note_saved)
        self.sidebar.add_notes(self.notes)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(self.search)
        split.addWidget(self.queue)
        split.setSizes([600, 420])
        split.setChildrenCollapsible(False)
        self.pages = QStackedWidget()
        for index, widget in enumerate((split, self.downloads, self.logins, self.browse, self.help)):
            self.pages.addWidget(self._page(PAGES[index][0], widget))
        self.content_split = QSplitter(Qt.Orientation.Vertical)
        self.content_split.addWidget(self.pages)
        self.content_split.addWidget(self.log)
        self.content_split.setSizes([540, 120])
        self.content_split.setChildrenCollapsible(False)
        content = QHBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        content.addWidget(self.sidebar)
        content.addWidget(self.content_split, 1)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(content, 1)
        layout.addWidget(self.player_bar)
        self.setCentralWidget(body)

        # The status bar: messages on the left; the job running and the log button on the right.
        self.busy_label = plain_label("")
        self.log_button = QToolButton()
        self.log_button.setObjectName("logButton")
        self.log_button.setAutoRaise(True)
        self.log_button.setToolTip("Show or hide the message log (Ctrl+L)")
        self._unseen_problems = 0                  # problems reported while the log was hidden
        self.statusBar().addPermanentWidget(self.busy_label)
        self.statusBar().addPermanentWidget(self.log_button)

        self._make_menus()
        self._make_shortcuts()
        self.set_log_visible(self._settings.show_log, save=False)
        self._use_theme(save=False)

        # Messages from the shared core (get_ui().say) go to the log.
        ui.parent_window = self
        ui.message.connect(self.report)
        for runner in self._runners:
            runner.problem.connect(self.report)
        self.work.busy_changed.connect(self._show_busy)
        self.work.job_started.connect(self._show_job)
        # Changes that move the "now playing" mark or the queue refresh it.
        self.search.queue_changed.connect(self.queue.refresh)
        self.player_bar.changed.connect(self.queue.refresh)
        # The search panel's Download button hands the result to the Downloads page.
        self.search.download_requested.connect(self.downloads.download)
        # The Browse page's rows act like the Listen page's (14.3.1): Play and Add
        # use the Listen page's options; Download goes to the Downloads page.
        self.browse.view.play_requested.connect(self.search.play_result)
        self.browse.view.add_requested.connect(
            lambda target, kind, title: self.search.add(target, kind, 1, title))
        self.browse.view.download_requested.connect(self.downloads.download)
        self.browse.search_requested.connect(self.search_for)
        self.downloads.waiting_changed.connect(self._show_waiting)
        # "Add" in the queue's options uses the search panel's album and playlist options.
        self.queue.add_requested.connect(self.search.add)
        # The window's login offers the logins the Logins page read.
        self.logins.choices_loaded.connect(self._set_login_choices)
        self.sidebar.page_chosen.connect(self._show_page)
        # The Notes box follows the last row clicked: a result, a list's track or a queue entry (14.3.2).
        self.search.view.focus_changed.connect(lambda: self._note_follow(self.search.view))
        self.browse.view.focus_changed.connect(lambda: self._note_follow(self.browse.view))
        self.queue.entries.currentItemChanged.connect(lambda *_: self._note_follow_queue())
        self.log_button.clicked.connect(lambda: self.log_action.toggle())

    @staticmethod
    def _page(title: str, widget: QWidget) -> QWidget:
        """A page: its name as a heading, then the panel."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 10, 12, 4)
        heading = plain_label(title)
        heading.setObjectName("pageTitle")
        layout.addWidget(heading)
        layout.addWidget(widget, 1)
        return page

    def _make_menus(self) -> None:
        """File, View, Playback, Logins and Help. Every action is also reachable without the mouse."""
        bar = self.menuBar()
        file_menu = bar.addMenu("&File")
        self.settings_action = file_menu.addAction("&Settings ...")
        self.settings_action.setShortcut(QKeySequence("Ctrl+,"))
        self.settings_action.triggered.connect(self.edit_settings)
        file_menu.addSeparator()
        # 14.4.1: notes as a bundle (a .zip with the notes and their songs' tracks).
        self.export_notes_action = file_menu.addAction("&Export notes ...")
        self.export_notes_action.triggered.connect(self.export_notes)
        self.import_notes_action = file_menu.addAction("&Import notes ...")
        self.import_notes_action.triggered.connect(self.import_notes)
        file_menu.addSeparator()
        close_action = file_menu.addAction("&Close window (the music keeps playing)")
        close_action.setShortcut(QKeySequence(QKeySequence.StandardKey.Quit))
        if close_action.shortcut().isEmpty():          # some desktops define no "Quit" key
            close_action.setShortcut(QKeySequence("Ctrl+Q"))
        close_action.triggered.connect(self.close)

        view = bar.addMenu("&View")
        self.page_actions = QActionGroup(self)
        for index, (name, _kind) in enumerate(PAGES):
            action = view.addAction(name)
            action.setCheckable(True)
            action.setShortcut(QKeySequence(f"Ctrl+{index + 1}"))
            action.triggered.connect(lambda _checked=False, i=index: self.sidebar.select(i))
            self.page_actions.addAction(action)
        self.page_actions.actions()[LISTEN].setChecked(True)
        view.addSeparator()
        self.log_action = view.addAction("Show message &log")
        self.log_action.setCheckable(True)
        self.log_action.setShortcut(QKeySequence("Ctrl+L"))
        self.log_action.toggled.connect(lambda on: self.set_log_visible(on))
        # View > Theme: light/dark and the accent colour, applied at once and saved.
        theme_menu = view.addMenu("&Theme")
        self.mode_actions = QActionGroup(self)
        self.accent_actions = QActionGroup(self)
        for group, choices, chosen in ((self.mode_actions, theme.MODES, self._settings.theme_mode),
                                       (self.accent_actions, theme.ACCENTS, self._settings.theme_accent)):
            for value, text in choices:
                action = theme_menu.addAction(text)
                action.setCheckable(True)
                action.setData(value)
                action.setChecked(value == chosen)
                group.addAction(action)
            group.triggered.connect(lambda _action: self._use_theme())
            theme_menu.addSeparator()
        theme_menu.addAction("(Accent colours: lavender is the default)").setEnabled(False)

        playback = bar.addMenu("&Playback")
        for text, keys, slot in (("Play / Pause", "", self.play_pause),
                                 ("&Next track", "Ctrl+Right", self.next_track),
                                 ("&Previous track", "Ctrl+Left", self.previous_track),
                                 ("&Stop (close the player)", "", self.stop_player)):
            action = playback.addAction(text)
            if keys:
                action.setShortcut(QKeySequence(keys))
            action.triggered.connect(slot)
        playback.addSeparator()
        self.cancel_action = playback.addAction("&Cancel waiting jobs")
        self.cancel_action.setShortcut(QKeySequence(Qt.Key.Key_Escape))
        self.cancel_action.triggered.connect(self.cancel_waiting)

        logins = bar.addMenu("&Logins")
        logins.addAction("&Manage logins").triggered.connect(lambda: self.sidebar.select(LOGINS))
        logins.addAction("&Sign in with a browser ...").triggered.connect(self.logins.sign_in)
        logins.addAction("&Choose this window's login ...").triggered.connect(self._choose_login)

        help_menu = bar.addMenu("&Help")
        topics = help_menu.addAction("Help &topics")
        topics.setShortcut(QKeySequence(QKeySequence.StandardKey.HelpContents))
        topics.triggered.connect(lambda: self.sidebar.select(HELP))
        help_menu.addAction("&Keyboard shortcuts").triggered.connect(
            lambda: self._message("Keyboard shortcuts", SHORTCUTS))
        help_menu.addAction("&About").triggered.connect(lambda: self._message(
            "About", f"YouTube Music CLI {services.__version__}\n\nThe window and the command line "
                     "share one queue, player, downloader and set of logins."))

    def _make_shortcuts(self) -> None:
        """Keys that are not menu items: Ctrl+F, Space in the lists, the media keys."""
        QShortcut(QKeySequence("Ctrl+F"), self, self.focus_search)
        # Space only where nothing is typed and no button has focus (a focused
        # button must still be pressed by Space): the two lists (common.HintList).
        for listing in (self.search.results, self.queue.entries, self.browse.view.results):
            listing.space_plays = True
            listing.space_pressed.connect(self.play_pause)
        for key in (Qt.Key.Key_MediaTogglePlayPause, Qt.Key.Key_MediaPlay, Qt.Key.Key_MediaPause):
            QShortcut(QKeySequence(key), self, self.play_pause)
        QShortcut(QKeySequence(Qt.Key.Key_MediaNext), self, self.next_track)
        QShortcut(QKeySequence(Qt.Key.Key_MediaPrevious), self, self.previous_track)

    # ---- pages, menus and shortcuts --------------------------------------------

    def _show_page(self, index: int) -> None:
        """Show page `index` and tick it in the View menu. Called by: the sidebar."""
        if 0 <= index < self.pages.count():
            self.pages.setCurrentIndex(index)
            self.page_actions.actions()[index].setChecked(True)
            # Listen and Browse each keep their own selection: the Notes box follows the page shown.
            if index == LISTEN:
                self._note_follow(self.search.view)
            elif index == BROWSE:
                self._note_follow(self.browse.view)

    def _note_saved(self, key: str) -> None:
        """A note was saved: its archival copies follow a little later (see _COPIES_AFTER_MS)."""
        self._copies_due.add(key)
        self._copies_timer.start()

    def _write_note_copies(self, now: bool = False) -> None:
        """Write the archival copies of the notes saved lately (on the work runner; `now`: here, at closing)."""
        self._copies_timer.stop()
        keys, root = sorted(self._copies_due), self._library_root
        self._copies_due.clear()
        if not keys or root is None:
            return

        def done(problems: object) -> None:
            for line in problems if isinstance(problems, list) else []:
                self.report(f"Notes: the archival copy was not written: {line}", True)

        if now:
            done(services.notes_update_copies(keys, root))
        else:
            self.work.submit(lambda: services.notes_update_copies(keys, root), done,
                             lambda message, bug: self.report(message, True), "Copy notes")

    def export_notes(self) -> None:
        """File > Export notes: every note, and the tracks of the song notes, to a new .zip bundle."""
        root = self._library_root
        if root is None:
            self.report("Wait until the window is ready (the library is being opened).", True)
            return
        path, _filter = QFileDialog.getSaveFileName(self, "Export notes", str(Path.home() / "ytmusic-notes.zip"),
                                                    "Notes bundle (*.zip)")
        if not path:
            return
        with_audio = QMessageBox.question(
            self, "Export notes", "Put the downloaded tracks of your song notes in the bundle too?\n\n"
            "Yes: one package to move to another computer. No: the notes alone (small).") \
            == QMessageBox.StandardButton.Yes
        self.notes.save()

        def done(report: object) -> None:
            if isinstance(report, services.BundleReport):
                self.report(f"Exported {report.notes} note(s) and {report.tracks} track(s) to {report.path}")
                for line in report.skipped:
                    self.report(f"Export: skipped {line}", True)

        self.work.submit(lambda: services.notes_export(path, root, with_audio=with_audio), done,
                         lambda message, bug: self.report(message, True), "Export notes")

    def import_notes(self) -> None:
        """File > Import notes: a bundle's notes into yours, its tracks into your library."""
        root = self._library_root
        if root is None:
            self.report("Wait until the window is ready (the library is being opened).", True)
            return
        path, _filter = QFileDialog.getOpenFileName(self, "Import notes", str(Path.home()), "Notes bundle (*.zip)")
        if not path:
            return
        replace = QMessageBox.question(
            self, "Import notes", "If a note you already have says something else in the bundle, take the "
            "bundle's text?\n\nNo (recommended): keep yours.") == QMessageBox.StandardButton.Yes
        self.notes.save()

        def done(report: object) -> None:
            if isinstance(report, services.BundleReport):
                self.report(f"Imported {report.notes} note(s) and {report.tracks} track(s) from {report.path}"
                            + (f"; {report.kept} note(s) you had with other text kept as yours" if report.kept
                               else ""))
                for line in report.skipped:
                    self.report(f"Import: skipped {line}", True)
                self.notes.reload()

        self.work.submit(lambda: services.notes_import(path, root, replace=replace), done,
                         lambda message, bug: self.report(message, True), "Import notes")

    def _save_notes_editor(self, choice: str) -> None:
        """Keep the text editor chosen for notes (window.json). Called by: the Notes box."""
        self._settings.notes_editor = choice
        try:
            window_settings.save(self._settings)
        except (OSError, YTMusicWrapperError) as exc:
            self.report(f"The text editor choice could not be saved: {exc}", True)

    def _note_follow(self, view: ResultsView) -> None:
        """Point the Notes box at `view`'s selected row and the list it shows."""
        chosen = view.selected()
        self.notes.show_listing(view.listing)
        if chosen is None:
            self.notes.show_row("", "", "")
        else:
            self.notes.show_row(chosen.type, chosen.id, chosen.title)

    def _note_follow_queue(self) -> None:
        """Point the Notes box at the queue entry selected (a song)."""
        entry = self.queue.selected_entry()
        if entry is not None:
            self.notes.show_listing(None)
            self.notes.show_row("song", entry.video_id, entry.label())

    def _use_theme(self, *, save: bool = True) -> None:
        """Use the mode and accent ticked in View > Theme; with `save`, remember them (window.json).

        Only when the theme was installed (app.main); the tests make windows
        without it, and then the window keeps Qt's own look.
        Called by: View > Theme, and at start (save=False).
        """
        mode_action, accent_action = self.mode_actions.checkedAction(), self.accent_actions.checkedAction()
        mode = str(mode_action.data()) if mode_action is not None else theme.DEFAULT_MODE
        accent = str(accent_action.data()) if accent_action is not None else theme.DEFAULT_ACCENT
        app = QApplication.instance()
        if isinstance(app, QApplication) and theme.installed(app):
            theme.set_theme(app, mode, accent)
        if save and (self._settings.theme_mode, self._settings.theme_accent) != (mode, accent):
            self._settings.theme_mode, self._settings.theme_accent = mode, accent
            try:
                window_settings.save(self._settings)
            except (OSError, YTMusicWrapperError) as exc:
                self.report(f"The theme could not be saved: {exc}", True)

    def search_for(self, words: str) -> None:
        """Search for `words` on the Listen page (a suggestion double-clicked on the Browse page)."""
        self.sidebar.select(LISTEN)
        self.search.words.setText(words)
        self.search.search()

    def focus_search(self) -> None:
        """Ctrl+F: the Listen page, cursor in the search box, its words selected."""
        self.sidebar.select(LISTEN)
        self.search.words.setFocus()
        self.search.words.selectAll()

    def _choose_login(self) -> None:
        """Logins > Choose this window's login: open the sidebar's login list."""
        self.sidebar.login.setFocus()
        self.sidebar.login.showPopup()

    def play_pause(self) -> None:
        """Space, the media key and Playback > Play / Pause."""
        self.player_bar.play_pause()

    def next_track(self) -> None:
        """Ctrl+Right, the media key and Playback > Next track."""
        self.player_bar.next_track()

    def previous_track(self) -> None:
        """Ctrl+Left, the media key and Playback > Previous track."""
        self.player_bar.previous_track()

    def stop_player(self) -> None:
        """Playback > Stop."""
        self.player_bar.stop_player()

    def cancel_waiting(self) -> None:
        """Esc: drop the work jobs still waiting (each says so in the log; workers.py)."""
        count = self.work.cancel_waiting()
        if count:
            self.statusBar().showMessage("Cancelling the waiting jobs (a play, add or download that "
                                         "is already running finishes) ...", _STATUS_MS)
        else:
            self.statusBar().showMessage("Nothing to cancel.", _STATUS_MS)

    def _message(self, title: str, text: str) -> None:
        """A plain-text message box (Help > Keyboard shortcuts, About)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(title)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(text)
        box.exec()

    # ---- the message log ------------------------------------------------------------

    def set_log_visible(self, on: bool, *, save: bool = True) -> None:
        """Show or hide the message log; with `save`, remember it (window.json).

        Called by: View > Show message log (Ctrl+L), the [Log] button, and at start.
        """
        if self.log_action.isChecked() != on:
            self.log_action.setChecked(on)             # comes back here through toggled
            return
        self.log.setVisible(on)
        if on:
            self._unseen_problems = 0
        self._show_log_button()
        if save and self._settings.show_log != on:
            self._settings.show_log = on
            try:
                window_settings.save(self._settings)
            except (OSError, YTMusicWrapperError) as exc:
                self.report(f"Whether the log is shown could not be saved: {exc}", True)

    def _show_log_button(self) -> None:
        """The [Log] button: "Hide log", "Show log", or the problems you have not seen."""
        problems = self._unseen_problems
        if self.log_action.isChecked():
            text = "Hide log"
        elif problems:
            text = f"Show log: {problems} new problem{'s' if problems != 1 else ''}"
        else:
            text = "Show log"
        self.log_button.setText(text)
        self.log_button.setProperty("problems", bool(problems))
        self.log_button.style().unpolish(self.log_button)      # re-read the style sheet for the property
        self.log_button.style().polish(self.log_button)

    def _set_login_choices(self, choices: object) -> None:
        """Give the logins the Logins page read to the window's login (in the sidebar)."""
        if isinstance(choices, list):
            self.sidebar.login.set_choices(choices)

    def edit_settings(self) -> None:
        """The Settings dialog; OK saves (0600) and reconnects with the new settings."""
        current = window_settings.WindowSettings(self._outdir, self._use_tracker, self._auth,
                                                 self._settings.show_log, self._settings.theme_mode,
                                                 self._settings.theme_accent, self._settings.notes_editor)
        dialog = window_settings.SettingsDialog(current, self)
        if not dialog.exec():
            return
        new = dialog.result_settings()
        try:
            window_settings.save(new)
        except (OSError, YTMusicWrapperError) as exc:
            self.report(f"The settings could not be saved: {exc}", True)
            return
        copies, root = dialog.copies_change(), self._library_root
        if copies is not None and root is not None:

            def copies_done(value: object) -> None:
                if isinstance(value, tuple):
                    message, count, problems = value
                    self.report(message + (f" Copies written for {count} song(s)." if copies != "none" else ""))
                    for line in problems:
                        self.report(f"Notes: the archival copy was not written: {line}", True)

            self.work.submit(lambda: services.set_notes_copies(copies, root), copies_done,
                             lambda message, bug: self.report(message, True), "Archival copies of notes")
        self._settings = new
        self._given = (False, False, False)
        self._outdir, self._auth, self._use_tracker = new.outdir, new.auth, new.use_tracker
        self.report("Settings saved. Reconnecting ...")
        self.start()

    def report(self, message: str, error: bool = False) -> None:
        """Show a message in the log and the status bar. Errors are marked "!".

        Called by: every panel, QtUI.say() (through a signal), the runners.
        """
        self.log.add(message, error)
        first_line = message.splitlines()[0] if message else ""
        self.statusBar().showMessage(("Problem: " if error else "") + first_line, _STATUS_MS)
        if error and not self.log_action.isChecked():
            self._unseen_problems += 1                 # the [Log] button says so until the log is shown
            self._show_log_button()

    def _show_waiting(self, count: int) -> None:
        """Show the number of waiting download questions next to "Downloads" in the sidebar."""
        self.sidebar.set_count(DOWNLOADS, count)

    def _show_busy(self, busy: bool) -> None:
        """Show a busy pointer while the work runner has work; clear the job's name when done."""
        if busy:
            self.setCursor(Qt.CursorShape.BusyCursor)
        else:
            self.unsetCursor()
            self.busy_label.setText("")

    def _show_job(self, label: str) -> None:
        """Name the job the work runner has started (status bar); Esc cancels what waits behind it."""
        self.busy_label.setText(f"Working: {label or 'a job'} ...  (Esc: cancel waiting jobs)")

    def start(self) -> None:
        """Prepare in the background: the start-up checks, the client, the library folder.

        Called by: app.main(), right after the window is shown.
        """
        self.report(f"Starting YouTube Music {services.__version__} ...")
        if any(self._given):
            self.report("Options given to `gui` are used for this run instead of the saved settings.")
        outdir, auth, use_tracker = self._outdir, self._auth, self._use_tracker
        self.search.set_ready(None, None)            # nothing runs against the old client meanwhile
        self.downloads.set_ready(None)
        self.browse.set_ready(None)

        def work() -> tuple[services.YouTubeMusic, Path]:
            services.startup(outdir)
            client = services.make_client(auth=window_settings.check_auth(auth),
                                          use_tracker=use_tracker, outdir=outdir)
            return client, services.library_root(outdir)

        def ready(value: tuple[services.YouTubeMusic, Path]) -> None:
            client, root = value
            self._library_root = root
            self.search.set_ready(client, root)
            self.queue.set_ready(root)
            self.downloads.set_ready(client)
            self.browse.set_ready(client)
            self.logins.refresh()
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

        self.work.submit(work, ready, failed, "Start-up", keep_on_esc=True)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Closing: stop the timers, release waiting questions, stop the runners.

        The player keeps playing (keep-alive); the window says so in the log
        if it is running.
        """
        self.notes.close_editing()                 # a note typed in the last second is kept
        self._write_note_copies(now=True)          # and its archival copies, if you keep them
        self.player_bar.stop_polling()
        self.queue.stop_polling()
        self.downloads.stop_polling()
        self._ui.shutdown()
        for runner in self._runners:
            runner.stop()
        # Logins this window opened (a password was typed) are deleted now, not at exit.
        _delete_unlocked_copies()
        super().closeEvent(event)
