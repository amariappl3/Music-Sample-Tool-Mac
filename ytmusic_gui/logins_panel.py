"""ytmusic_gui/logins_panel.py: LoginsPanel, the Logins tab (14.0.1).

    (what `cookies status` shows, re-read after every change)
    Default login: [saved login 'yt' (keyring) v] for [Both v] [Use]
    [Sign in with a browser ...] [Log out ...]
    [x] Hold a saved login's password for 15 minutes (gpg-agent)   [Test]
    [ ] Allow sign-in browsers owned by you, not root (less safe)
    Auth file for album lookups: none   [Choose file ...] [Forget]

The same actions as the `cookies` command, run on the "logins" background
thread (a browser sign-in waits until you close that browser, so it must
not hold up searches). Their messages go to the log at the bottom; any
question they ask (which browser, a password, what to do with a new
login) appears as a dialog. Anonymous first: nothing set here is used
up front; a login is offered only after YouTube asks for a sign-in, and
the auth file only when YouTube Music hides album tracks.
"""

from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout,
    QWidget,
)

from ytmusic_cli import services

from .common import ask_choice, ask_yes_no, plain_label
from .workers import JobRunner

# What the "for" box offers: (label, the value services.login_use takes).
_USE_FOR = [("Both", "both"), ("Downloads", "download"), ("Playback (mpv)", "mpv")]


class LoginsPanel(QWidget):
    """Login status and settings, browser sign-in, log out, and the album auth file."""

    def __init__(self, logins: JobRunner, report: Callable[[str, bool], None],
                 parent: Optional[QWidget] = None) -> None:
        """`logins` runs every action here; `report(message, is_error)` shows results."""
        super().__init__(parent)
        self._runner, self._report = logins, report
        self._settings: Optional[services.LoginSettings] = None

        self.status = QPlainTextEdit()
        self.status.setReadOnly(True)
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
        self.keep_box = QCheckBox("Hold a saved login's password for 15 minutes (gpg-agent)")
        self.keep_test_button = QPushButton("Test")
        self.keep_test_button.setToolTip("Check, step by step, that this works here")
        self.user_browsers_box = QCheckBox("Allow sign-in browsers owned by you, not root (less safe)")
        self.auth_label = plain_label("Auth file for album lookups: none", stretch=True)
        self.auth_choose_button = QPushButton("Choose file ...")
        self.auth_forget_button = QPushButton("Forget")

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
        layout = QVBoxLayout(self)
        layout.addWidget(self.status, 1)
        layout.addLayout(use_row)
        layout.addLayout(signin_row)
        layout.addLayout(keep_row)
        layout.addWidget(self.user_browsers_box)
        layout.addLayout(auth_row)

        self.use_button.clicked.connect(self.use_selected)
        self.signin_button.clicked.connect(self.sign_in)
        self.logout_button.clicked.connect(self.log_out)
        # clicked (not toggled): only YOUR clicks change a setting, never refresh() ticking the box.
        self.keep_box.clicked.connect(self.set_keep)
        self.keep_test_button.clicked.connect(self.test_keep)
        self.user_browsers_box.clicked.connect(self.set_user_browsers)
        self.auth_choose_button.clicked.connect(self.choose_auth_file)
        self.auth_forget_button.clicked.connect(lambda: self._set_auth_file(None))

    # ---- showing the state ------------------------------------------------

    def refresh(self) -> None:
        """Re-read the status, the logins you can choose and the settings (nothing is opened).

        Called by: MainWindow once started, and after every action here.
        """
        def work() -> tuple[list[str], list[tuple[str, str]], services.LoginSettings]:
            return services.login_overview(), services.login_choices(), services.login_settings()

        self._runner.submit(work, self.show_state,
                            lambda message, bug: self._report(message, True), "Read logins")

    def show_state(self, state: tuple[list[str], list[tuple[str, str]], services.LoginSettings]) -> None:
        """Show what refresh() read, keeping the chosen login selected where possible."""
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

    # ---- actions -------------------------------------------------------------

    def _run(self, work: Callable[[], Any], label: str,
             done: Optional[Callable[[Any], None]] = None) -> None:
        """Run an action on the logins runner, report a failure, and refresh afterwards either way."""
        def finished(value: Any) -> None:
            if done is not None:
                done(value)
            self.refresh()

        def failed(message: str, bug: bool) -> None:
            self._report(message, True)
            self.refresh()

        self._runner.submit(work, finished, failed, label)

    def use_selected(self) -> None:
        """Make the chosen login the default for downloads, playback or both."""
        value, use_for = self.choices.currentData(), self.use_for.currentData()
        if value is None:
            return
        self._run(lambda: services.login_use(str(value), str(use_for)), "Use login",
                  lambda message: self._report(str(message), False))

    def sign_in(self) -> None:
        """Sign in with a browser; the questions on the way are dialogs."""
        self._report("Signing in: choose a browser in the dialog. The tool waits until you "
                     "close the sign-in browser.", False)
        self._run(services.login_signin, "Sign in")

    def log_out(self) -> None:
        """Delete one saved login, or every login this tool keeps; asks which, then asks again."""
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
        """Turn gpg-agent's 15-minute hold of the password on or off (from a click on the box)."""
        self._run(lambda: services.login_keep(on), "Keep password")

    def test_keep(self) -> None:
        """Run `cookies keep test`; its steps appear in the log."""
        def done(passed: Any) -> None:
            self._report("The self-test passed." if passed else
                         "The self-test FAILED; see the steps above.", not passed)

        self._run(services.login_keep_test, "Keep test", done)

    def set_user_browsers(self, on: bool) -> None:
        """Allow (after a warning) or refuse sign-in browsers owned by you."""
        if on and not ask_yes_no(
                self, "Browsers owned by you",
                "Allow sign-in browsers installed as you (for example in your home folder)?\n"
                "Any program running as you could replace such a browser and see the Google "
                "sign-in. Root-owned browsers (apt, snap, /opt) do not have this risk."):
            self.user_browsers_box.setChecked(False)
            return
        self._run(lambda: services.login_user_browsers(on), "Sign-in browsers")

    def choose_auth_file(self) -> None:
        """Pick the ytmusicapi auth file (browser.json) used for album lookups after a refusal."""
        path, _filter = QFileDialog.getOpenFileName(
            self, "Choose your ytmusicapi auth file (browser.json)", str(Path.home()),
            "JSON files (*.json);;All files (*)")
        if path:
            self._set_auth_file(path)

    def _set_auth_file(self, path: Optional[str]) -> None:
        """Save (or with None, forget) the auth file; it is checked like --auth."""
        self._run(lambda: services.login_set_auth_file(path), "Auth file",
                  lambda message: self._report(str(message), False))
