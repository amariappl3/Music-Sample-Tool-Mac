"""ytmusic_gui/logins_panel.py: LoginsPanel, the Logins page.

Overview: Beginner Guide, chapter "ytmusic_gui/logins_panel.py".
"""

import threading
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout,
    QWidget,
)

from ytmusic_cli import services

from .common import OptionsSection, ask_choice, ask_yes_no, clean, plain_label, text_box
from .workers import JobRunner

_USE_FOR = [("Both", "both"), ("Downloads", "download"), ("Playback (mpv)", "mpv")]


class LoginsPanel(QWidget):
    """Login status and settings, browser sign-in, log out, the album auth file, cookie profiles.

    Signal:
        choices_loaded(choices)   the logins you can choose, (label, value) pairs, read
                                  again: MainWindow gives them to every login list
    """

    choices_loaded = Signal(object)

    def __init__(self, logins: JobRunner, report: Callable[[str, bool], None],
                 parent: Optional[QWidget] = None) -> None:
        """`logins` runs every action here; `report(message, is_error)` shows results.

        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self._runner, self._report = logins, report
        self._settings: Optional[services.LoginSettings] = None
        self._drive_cancel: Optional[threading.Event] = None     # set while a Drive sign-in waits

        self._build_widgets()
        self._build_layout()
        self._connect_signals()



    def _build_widgets(self) -> None:
        """Create the status box, the login and cookie-profile controls and their tooltips.

        Called by: LoginsPanel.__init__().
        """
        self.status = QPlainTextEdit()
        self.status.setReadOnly(True)
        self.status.setPlaceholderText("The state of your logins appears here once the window is ready.")
        self.choices = QComboBox()
        self.use_for = QComboBox()
        for label, value in _USE_FOR:
            self.use_for.addItem(label, value)
        self.use_button = QPushButton("Use")
        self.use_button.setToolTip("Make it the login offered when YouTube asks for a sign-in")
        self.signin_button = QPushButton("Sign in with a browser ...")
        self.signin_button.setToolTip("Opens a NEW, EMPTY browser profile; use an account made "
                                      "just for this tool")
        self.logout_button = QPushButton("Log out ...")
        self.logout_button.setToolTip("Delete one saved login, or every login this tool keeps (asks twice)")
        self.keep_box = QCheckBox("Hold terminal login passwords for 15 minutes (gpg-agent)")
        self.keep_test_button = QPushButton("Test")
        self.keep_test_button.setToolTip("Check, step by step, that this works here")
        self.user_browsers_box = QCheckBox("Allow sign-in browsers owned by you, not root (less safe)")
        self.auth_label = plain_label("Auth file for album lookups: none", stretch=True)
        self.auth_choose_button = QPushButton("Choose file ...")
        self.auth_forget_button = QPushButton("Forget")
        self.drive_label = plain_label("Google Drive: ...", stretch=True)
        self.drive_label.setWordWrap(True)
        self.drive_signin_button = QPushButton("Sign in to Drive ...")
        self.drive_signin_button.setToolTip("Opens your browser to Google. Permission asked: drive.file (only "
                                            "files this tool creates). Needs the system keyring (the "
                                            "desktop keyring on Linux, the Keychain on a Mac).")
        self.drive_cancel_button = QPushButton("Cancel sign-in")
        self.drive_cancel_button.setEnabled(False)
        self.drive_signout_button = QPushButton("Sign out of Drive ...")
        self.drive_signout_button.setToolTip("Revokes the token at Google, then deletes it here")
        self.profiles = OptionsSection("Cookie profiles")
        self.import_button = QPushButton("Import a cookies.txt ...")
        self.import_name = text_box("profile name (default: the file's name)", 40)
        self.import_force = QCheckBox("Replace a profile with that name (--force)")
        self.import_for = QComboBox()
        self.import_for.addItem("Not a default", None)
        for label, use in _USE_FOR:
            self.import_for.addItem(label, use)
        self.folder_label = plain_label("Profile folder: ...", stretch=True)
        self.folder_change_button = QPushButton("Change ...")
        self.folder_default_button = QPushButton("Default")
        self.remove_button = QPushButton("Remove a profile ...")
        self.encrypt_old_button = QPushButton("Encrypt older profiles ...")
        self.encrypt_old_button.setToolTip("Profiles saved before 14.4.0 are plain text and no longer used: "
                                           "encrypt them with your password (the plain copies are then deleted)")

    def _build_layout(self) -> None:
        """Place the controls: the explanation, the status, the login and sign-in rows, then the cookie profiles.

        Called by: LoginsPanel.__init__().
        """
        folder_row = QWidget()
        folder_layout = QHBoxLayout(folder_row)
        for widget in (self.folder_label, self.folder_change_button, self.folder_default_button):
            folder_layout.addWidget(widget)
        for label, row_widget in (("cookies import:", self.import_button),
                                  ("Name (--name):", self.import_name), ("", self.import_force),
                                  ("Default for (--for):", self.import_for),
                                  ("cookies folder:", folder_row), ("cookies remove:", self.remove_button),
                                  ("cookies encrypt-old:", self.encrypt_old_button)):
            self.profiles.add_row(label, row_widget)

        use_row = QHBoxLayout()
        use_row.addWidget(plain_label("Default login:"))
        use_row.addWidget(self.choices, 1)
        use_row.addWidget(plain_label("for"))
        use_row.addWidget(self.use_for)
        use_row.addWidget(self.use_button)
        signin_row = QHBoxLayout()
        signin_row.addWidget(self.signin_button)
        signin_row.addWidget(self.logout_button)
        signin_row.addStretch(1)
        keep_row = QHBoxLayout()
        keep_row.addWidget(self.keep_box)
        keep_row.addWidget(self.keep_test_button)
        keep_row.addStretch(1)
        auth_row = QHBoxLayout()
        auth_row.addWidget(self.auth_label, 1)
        auth_row.addWidget(self.auth_choose_button)
        auth_row.addWidget(self.auth_forget_button)
        drive_row = QHBoxLayout()
        drive_row.addWidget(self.drive_signin_button)
        drive_row.addWidget(self.drive_cancel_button)
        drive_row.addWidget(self.drive_signout_button)
        drive_row.addStretch(1)
        layout = QVBoxLayout(self)
        where = plain_label("The login Play, Play queue and Download use now is chosen in the sidebar "
                            "(\"Login for this window\"). Below: your saved logins and their settings.")
        where.setWordWrap(True)
        layout.addWidget(where)
        layout.addWidget(self.status, 1)
        layout.addLayout(use_row)
        layout.addLayout(signin_row)
        layout.addLayout(keep_row)
        layout.addWidget(self.user_browsers_box)
        layout.addLayout(auth_row)
        layout.addWidget(self.drive_label)
        layout.addLayout(drive_row)
        layout.addWidget(self.profiles)

    def _connect_signals(self) -> None:
        """Connect every control to its action. Checkboxes use clicked, never toggled, so refresh() never triggers a setting.

        Called by: LoginsPanel.__init__().
        """
        self.use_button.clicked.connect(self.use_selected)
        self.signin_button.clicked.connect(self.sign_in)
        self.logout_button.clicked.connect(self.log_out)
        self.drive_signin_button.clicked.connect(self.drive_sign_in)
        self.drive_cancel_button.clicked.connect(self.drive_cancel)
        self.drive_signout_button.clicked.connect(self.drive_sign_out)
        # clicked (not toggled): only YOUR clicks change a setting, never refresh() ticking the box.
        self.keep_box.clicked.connect(self.set_keep)
        self.keep_test_button.clicked.connect(self.test_keep)
        self.user_browsers_box.clicked.connect(self.set_user_browsers)
        self.auth_choose_button.clicked.connect(self.choose_auth_file)
        self.auth_forget_button.clicked.connect(lambda: self._set_auth_file(None))
        self.import_button.clicked.connect(self.import_profile)
        self.folder_change_button.clicked.connect(self.change_folder)
        self.folder_default_button.clicked.connect(lambda: self._run(
            lambda: services.login_folder("default"), "Profile folder"))
        self.remove_button.clicked.connect(self.remove_profile)
        self.encrypt_old_button.clicked.connect(self.encrypt_old)

    # ---- showing the state ------------------------------------------------

    def refresh(self) -> None:
        """Re-read the status, the logins you can choose and the settings (nothing is opened).

        Called by: MainWindow once started, and after every action here.
        """
        def work() -> tuple[list[str], list[tuple[str, str]], services.LoginSettings]:
            """Worker part: read the saved-login overview, the login choices and the settings.

            Called by: JobRunner, on its background thread, as the job that LoginsPanel.refresh() submitted.
            """
            return services.login_overview(), services.login_choices(), services.login_settings()

        self._runner.submit(work, self.show_state,
                            lambda message, bug: self._report(message, True), "Read logins")
        self.refresh_drive()

    def refresh_drive(self) -> None:
        """Re-read the Google Drive sign-in (the keyring only; no network) and enable the buttons to match.

        Called by: LoginsPanel.refresh().
        """
        def work() -> tuple[list[str], bool]:
            """Worker part: the `gdrive status` lines and whether Drive can be used here.

            Called by: JobRunner, on its background thread, as the job that LoginsPanel.refresh_drive() submitted.
            """
            return services.gdrive_status()

        def show(state: tuple[list[str], bool]) -> None:
            """Window part: show the lines; the buttons need a usable keyring (sign-out also needs a sign-in).

            Called by: JobRunner, on the window's thread, when the job that LoginsPanel.refresh_drive() submitted ends.
            """
            lines, usable = state
            self.drive_label.setText("\n".join(lines))
            waiting = self._drive_cancel is not None
            self.drive_cancel_button.setEnabled(waiting)
            self.drive_signin_button.setEnabled(usable and not waiting)
            self.drive_signout_button.setEnabled(usable and not waiting and any("signed in as" in x for x in lines))

        self._runner.submit(work, show, lambda message, bug: self._report(message, True), "Read Drive sign-in")

    def show_state(self, state: tuple[list[str], list[tuple[str, str]], services.LoginSettings]) -> None:
        """Show what refresh() read, keeping the chosen login selected where possible.

        Called by: JobRunner, on the window's thread, when the job that LoginsPanel.refresh() submitted ends.
        """
        lines, choices, settings = state
        self._settings = settings
        self.status.setPlainText("\n".join(lines))
        chosen = self.choices.currentData()
        self.choices.clear()
        for label, value in choices:
            self.choices.addItem(label, value)
        index = self.choices.findData(chosen) if chosen is not None else -1
        self.choices.setCurrentIndex(max(index, 0))
        self.keep_box.setChecked(settings.keep)
        self.user_browsers_box.setChecked(settings.user_browsers)
        self.auth_label.setText("Auth file for album lookups: " + (settings.auth_file or "none"))
        self.auth_forget_button.setEnabled(settings.auth_file is not None)
        self.remove_button.setEnabled(bool(settings.profiles))
        self.encrypt_old_button.setEnabled(bool(settings.legacy))   # on only when there are some
        folder = next((line for line in lines if line.startswith("Cookie folder:")), "")
        self.folder_label.setText("Profile folder: " + folder.removeprefix("Cookie folder:").strip())
        self.choices_loaded.emit(choices)

    # ---- actions -------------------------------------------------------------

    def _run(self, work: Callable[[], Any], label: str,
             done: Optional[Callable[[Any], None]] = None) -> None:
        """Run an action on the logins runner, report a failure, and refresh afterwards either way.

        Called by: LoginsPanel._set_auth_file(), LoginsPanel.change_folder(), LoginsPanel.encrypt_old(),
        LoginsPanel.import_profile(), LoginsPanel.log_out(), LoginsPanel.remove_profile(), LoginsPanel.set_keep(),
        LoginsPanel.set_user_browsers(), LoginsPanel.sign_in(), LoginsPanel.test_keep(), LoginsPanel.use_selected(), and
        Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        def finished(value: Any) -> None:
            """Window part: pass the result to the caller's done (when given), then refresh.

            Called by: JobRunner, on the window's thread, when the job that LoginsPanel._run() submitted ends.
            """
            if done is not None:
                done(value)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            """Window part: show the failure, then refresh.

            Called by: JobRunner, on the window's thread, when the job that LoginsPanel._run() submitted fails.
            """
            self._report(message, True)
            self.refresh()

        self._runner.submit(work, finished, failed, label)

    def use_selected(self) -> None:
        """Make the chosen login the default for downloads, playback or both.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        value, use_for = self.choices.currentData(), self.use_for.currentData()
        if value is None:
            return
        self._run(lambda: services.login_use(str(value), str(use_for)), "Use login",
                  lambda message: self._report(str(message), False))

    def sign_in(self) -> None:
        """Sign in with a browser; the questions on the way are dialogs.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals(), MainWindow._make_menus()).
        """
        self._report("Signing in: choose a browser in the dialog. The tool waits until you "
                     "close the sign-in browser.", False)
        self._run(services.login_signin, "Sign in")

    def drive_sign_in(self) -> None:
        """Sign in to Google Drive in the browser. The address is also shown in the log, in case no browser opens.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        cancel = threading.Event()
        self._drive_cancel = cancel
        self.drive_signin_button.setEnabled(False)
        self.drive_cancel_button.setEnabled(True)
        self._report("Google Drive: your browser should open. Allow access there; waiting up to 3 minutes.", False)

        def finished(value: Any) -> None:
            """Window part: say it worked (the buttons are put right by the refresh that _run() starts next).

            Called by: LoginsPanel._run(), through JobRunner, when the sign-in ends.
            """
            self._report("Signed in to Google Drive.", False)

        def work() -> list[str]:
            """Worker part: the sign-in. Clears the waiting marker whether it worked or not; the widgets are
            not touched here (only the window's thread may), refresh_drive() fixes them afterwards.

            Called by: JobRunner, on its background thread, as the job that LoginsPanel._run() submitted.
            """
            try:
                return services.gdrive_login(cancel)
            finally:
                self._drive_cancel = None

        self._run(work, "Drive sign-in", finished)

    def drive_cancel(self) -> None:
        """Stop waiting for the browser (the sign-in ends with "cancelled"; nothing is saved).

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        if self._drive_cancel is not None:
            self._drive_cancel.set()

    def drive_sign_out(self) -> None:
        """Ask, then revoke the Drive token at Google and delete it here.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        if not ask_yes_no(self, "Sign out of Google Drive", "Revoke this tool's access at Google and delete "
                          "the token here?"):
            return
        self._run(services.gdrive_logout, "Drive sign-out", lambda message: self._report(str(message), False))

    def log_out(self) -> None:
        """Delete one saved login, or every login this tool keeps; asks which, then asks again.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        saved = self._settings.saved_logins if self._settings is not None else []
        options = [f"The saved login '{name}'" for name in saved]
        options.append("EVERY login this tool keeps (saved logins, cookie profiles, opened logins)")
        picked = ask_choice(self, "Log out", "Which login should be deleted? Your normal "
                            "browsers' own logins are never touched.", options)
        if picked is None:
            return
        row = picked[0]
        everything = row == len(saved)
        name = None if everything else saved[row]
        what = ("EVERY login this tool keeps" if everything else f"the saved login '{name}'")
        if not ask_yes_no(self, "Log out", f"Delete {what}? This cannot be undone."):
            return
        self._run(lambda: services.login_logout(name, everything=everything), "Log out")

    def set_keep(self, on: bool) -> None:
        """Turn gpg-agent's 15-minute hold of the password on or off (from a click on the box).

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        self._run(lambda: services.login_keep(on), "Keep password")

    def test_keep(self) -> None:
        """Run `cookies keep test`; its steps appear in the log.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        def done(passed: Any) -> None:
            """Window part: report whether the keep self-test passed.

            Called by: JobRunner, on the window's thread, when the job that LoginsPanel.test_keep() submitted ends.
            """
            self._report("The self-test passed." if passed else
                         "The self-test FAILED; see the steps above.", not passed)

        self._run(services.login_keep_test, "Keep test", done)

    def set_user_browsers(self, on: bool) -> None:
        """Allow (after a warning) or refuse sign-in browsers owned by you.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        if on and not ask_yes_no(
                self, "Browsers owned by you",
                "Allow sign-in browsers installed as you (for example in your home folder)?\n"
                "Any program running as you could replace such a browser and see the Google "
                "sign-in. Browsers that pass Apple's signature check (for example in /Applications) do not have this risk."):
            self.user_browsers_box.setChecked(False)
            return
        self._run(lambda: services.login_user_browsers(on), "Sign-in browsers")

    def choose_auth_file(self) -> None:
        """Pick the ytmusicapi auth file (browser.json) used for album lookups after a refusal.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose your ytmusicapi auth file (browser.json)", str(Path.home()),
            "JSON files (*.json);;All files (*)")
        if path:
            self._set_auth_file(path)

    def _set_auth_file(self, path: Optional[str]) -> None:
        """Save (or with None, forget) the auth file; it is checked like --auth.

        Called by: LoginsPanel.choose_auth_file(), and Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        self._run(lambda: services.login_set_auth_file(path), "Auth file",
                  lambda message: self._report(str(message), False))

    def import_profile(self) -> None:
        """`cookies import PATH --name --force --for`: pick a cookies.txt, copy it in as a profile.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose a cookies.txt export", str(Path.home()), "Cookie files (*.txt);;All files (*)")
        if not path:
            return
        name = clean(self.import_name.text(), 40) or None
        force, use_for = self.import_force.isChecked(), self.import_for.currentData()
        self._run(lambda: services.login_import(path, name, force=force,
                                                use_for=str(use_for) if use_for else None),
                  "Import profile")

    def change_folder(self) -> None:
        """`cookies folder PATH`: choose a new folder (inside your home folder) for saved profiles.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        path = QFileDialog.getExistingDirectory(self, "Choose the folder for cookie profiles",
                                                str(Path.home()))
        if path:
            self._run(lambda: services.login_folder(path), "Profile folder")

    def encrypt_old(self) -> None:
        """`cookies encrypt-old`: confirm, then encrypt the older plain profiles (the password is asked).

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        names = self._settings.legacy if self._settings is not None else []
        if names and ask_yes_no(self, "Encrypt older profiles",
                                "Encrypt these profiles with your password: " + ", ".join(names)
                                + "? Each plain copy is deleted only after its encrypted copy opens."):
            self._run(services.login_encrypt_old, "Encrypt older profiles")

    def remove_profile(self) -> None:
        """`cookies remove NAME`: pick a saved profile, confirm, delete it.

        Called by: Qt (a slot connected in LoginsPanel._connect_signals()).
        """
        names = self._settings.profiles if self._settings is not None else []
        if not names:
            return
        picked = ask_choice(self, "Remove a profile", "Which saved cookie profile should be deleted? "
                            "Defaults that use it are turned off.", names)
        if picked is None:
            return
        name = names[picked[0]]
        if ask_yes_no(self, "Remove a profile", f"Delete the saved cookie profile '{name}'?"):
            self._run(lambda: services.login_remove_profile(name), "Remove profile")
