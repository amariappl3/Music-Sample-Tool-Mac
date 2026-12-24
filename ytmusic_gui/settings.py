"""ytmusic_gui/settings.py: the window's own settings, and the Settings dialog.

Overview: Beginner Guide, chapter "ytmusic_gui/settings.py".
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget,
)

from ytmusic_cli import note_editors, services
from ytmusic_cli.constants import _DEFAULT_LIBRARY, _MAX_INPUT, YTMusicWrapperError
from ytmusic_cli.cookie_files import _atomic_write_private, _config_dir
from ytmusic_cli.hardening import _read_small_file
from ytmusic_cli.overrides import apply_overrides, load_overrides, local_lock_state, revert_overrides
from ytmusic_cli.secret_files import sanitize_and_validate_auth_path
from ytmusic_cli.ui import get_ui

from . import theme
from .common import clean, plain_label, text_box

_FILE_NAME = "window.json"
_MAX_BYTES = 16 * 1024


@dataclass
class WindowSettings:
    """The window's settings: library folder, tracker on/off, auth file (None: none), log shown."""
    outdir: str = _DEFAULT_LIBRARY
    use_tracker: bool = True
    auth: Optional[str] = None
    show_log: bool = True
    theme_mode: str = theme.DEFAULT_MODE
    theme_accent: str = theme.DEFAULT_ACCENT
    notes_editor: Optional[str] = None


def _path() -> Path:
    """Where the settings live: <config folder>/window.json. Called by: load(), save()."""
    return _config_dir() / _FILE_NAME


def load() -> WindowSettings:
    """Read the saved settings; the defaults when there are none, or they cannot be trusted.

    Only a small file you own is read (_read_small_file); wrong types are
    ignored one by one, with a message, so a damaged file never breaks the
    window. The auth file is checked again when it is used.
    Called by: MainWindow, at start.
    """
    settings = WindowSettings()
    try:
        path = _path()
    except YTMusicWrapperError:
        return settings
    if not path.exists() and not path.is_symlink():
        return settings
    data = _read_small_file(path, _MAX_BYTES, require_owner=True)
    try:
        raw: Any = json.loads(data.decode("utf-8")) if data is not None else None
    except (ValueError, RecursionError):
        raw = None
    if not isinstance(raw, dict):
        get_ui().say(f"Warning: {path} is unreadable, not yours, or damaged; using the defaults.",
                     error=True)
        return settings
    if isinstance(raw.get("outdir"), str) and raw["outdir"].strip():
        settings.outdir = clean(raw["outdir"])
    if isinstance(raw.get("use_tracker"), bool):
        settings.use_tracker = raw["use_tracker"]
    if isinstance(raw.get("auth"), str) and raw["auth"].strip():
        settings.auth = clean(raw["auth"])
    if isinstance(raw.get("show_log"), bool):
        settings.show_log = raw["show_log"]
    editor = raw.get("notes_editor")
    if isinstance(editor, str) and editor in note_editors.known_editor_ids():
        settings.notes_editor = editor
    elif editor is not None:
        get_ui().say(f"Warning: {path}: notes_editor is not a known text editor; you will be asked again.",
                     error=True)
    for key, offered in (("theme_mode", dict(theme.MODES)), ("theme_accent", dict(theme.ACCENTS))):
        value = raw.get(key)
        if value is None:
            continue
        if isinstance(value, str) and value in offered:
            setattr(settings, key, value)
        else:
            get_ui().say(f"Warning: {path}: {key} is not one of {', '.join(offered)}; "
                         "using the default.", error=True)
    return settings


def save(settings: WindowSettings) -> None:
    """Write the settings: atomically, 0600, in your private config folder.

    Called by: MainWindow, after the Settings dialog and when the log is shown or hidden.
    """
    body = {"outdir": settings.outdir, "use_tracker": settings.use_tracker, "auth": settings.auth,
            "show_log": settings.show_log, "theme_mode": settings.theme_mode,
            "theme_accent": settings.theme_accent, "notes_editor": settings.notes_editor}
    _atomic_write_private(_path(), (json.dumps(body, indent=2) + "\n").encode("utf-8"))


def check_auth(path: Optional[str]) -> Optional[str]:
    """The auth file, checked like --auth (yours, private, in your home folder); None for none.

    Raises YTMusicWrapperError with the reason when it cannot be used.
    Called by: SettingsDialog (before saving), MainWindow (before using it).
    """
    if not path:
        return None
    return sanitize_and_validate_auth_path(path)


class SettingsDialog(QDialog):
    """Library folder, tracker, auth file. OK checks the auth file before anything is saved."""

    def __init__(self, current: WindowSettings, parent: Optional[QWidget] = None) -> None:
        """Start from `current` (what the dialog does not show, the log and the theme, is kept).

        Called by: MainWindow.edit_settings().
        """
        super().__init__(parent)
        self._current = current
        self.setWindowTitle("Settings")
        self.setModal(True)
        self.outdir = text_box("Library folder", _MAX_INPUT)
        self.outdir.setText(current.outdir)
        self.outdir_button = QPushButton("Choose ...")
        self.tracker = QCheckBox("Use the call-budget tracker, yt_tracker.py (off: --no-tracker)")
        self.tracker.setChecked(current.use_tracker)
        self.auth = text_box("No auth file (anonymous first)", _MAX_INPUT)
        self.auth.setText(current.auth or "")
        self.auth_button = QPushButton("Choose ...")
        self.notes_editor = QComboBox()
        self.notes_editor.setAccessibleName("Text editor for notes")
        self.notes_editor.addItem("Not chosen yet (asked when the pop-out editor opens)", None)
        from .notes_box import editor_choices
        for editor_id, label in editor_choices():
            self.notes_editor.addItem(label, editor_id)
        found = self.notes_editor.findData(current.notes_editor) if current.notes_editor else 0
        self.notes_editor.setCurrentIndex(max(found, 0))
        self.note_copies = QComboBox()
        self.note_copies.setAccessibleName("Archival copies of notes")
        for value, label in (("none", "None (notes stay in the tool only)"),
                             ("file", "A .note.txt beside each downloaded song"),
                             ("tags", "In each downloaded song's comment tag"),
                             ("both", "Both (recommended for archiving)")):
            self.note_copies.addItem(label, value)
        self._copies_before = services.notes_copies_choice()
        self.note_copies.setCurrentIndex(max(self.note_copies.findData(self._copies_before), 0))
        self.drive_folder = text_box("Built-in name (ytmusic-cli)", 200)
        try:
            self.drive_folder.setText(services.gdrive_default_folder() or "")
        except YTMusicWrapperError as exc:
            self.drive_folder.setPlaceholderText(f"Cannot be read: {exc}")
        self.mpv_min = text_box("Default (0.38.0)", 20)
        self.python_ver = text_box("Default (3.14)", 20)
        overrides = load_overrides()
        if overrides.mpv_min is not None:
            self.mpv_min.setText(".".join(map(str, overrides.mpv_min)))
        if overrides.python is not None:
            self.python_ver.setText(".".join(map(str, overrides.python)))
        self.overrides_apply = QPushButton("Apply")
        self.overrides_revert = QPushButton("Revert")
        self.overrides_state = plain_label(local_lock_state() or "No local lock: the project's list is used.")
        self.problem = plain_label("")
        layout = QVBoxLayout(self)
        for label, box, button in (("Library folder (--outdir):", self.outdir, self.outdir_button),
                                   ("Auth file used from the start (--auth), usually empty:",
                                    self.auth, self.auth_button)):
            layout.addWidget(plain_label(label))
            row = QHBoxLayout()
            row.addWidget(box, 1)
            row.addWidget(button)
            layout.addLayout(row)
        layout.addWidget(self.tracker)
        layout.addWidget(plain_label("Google Drive folder for uploads (gdrive folder), usually empty:"))
        layout.addWidget(self.drive_folder)
        layout.addWidget(plain_label("Text editor for notes (the pop-out editor's \"Open in text editor\"):"))
        layout.addWidget(self.notes_editor)
        layout.addWidget(plain_label("Archival copies of your song notes, kept with the music (optional):"))
        layout.addWidget(self.note_copies)
        layout.addWidget(plain_label("Your own update settings (overrides.toml). Apply and Revert act at once, "
                                     "not on OK:"))
        for label, box in (("Oldest mpv allowed (mpv_min_version):", self.mpv_min),
                           ("Python for the install (python_version, needs a local lock):", self.python_ver)):
            layout.addWidget(plain_label(label))
            layout.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(self.overrides_apply)
        row.addWidget(self.overrides_revert)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(self.overrides_state)
        layout.addWidget(plain_label("Changes restart the window's connection to YouTube Music. "
                                     "The player keeps playing."))
        layout.addWidget(self.problem)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._ok)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.outdir_button.clicked.connect(self._choose_outdir)
        self.auth_button.clicked.connect(self._choose_auth)
        self.overrides_apply.clicked.connect(self._apply_overrides)
        self.overrides_revert.clicked.connect(self._revert_overrides)

    def _apply_overrides(self) -> None:
        """Save the two update values to overrides.toml now; the reason is shown when refused.

        Called by: Qt (a slot connected in SettingsDialog.__init__()).
        """
        reason = apply_overrides(clean(self.mpv_min.text()), clean(self.python_ver.text()))
        self.problem.setText(reason or "Saved to overrides.toml. The next update or install uses it.")
        self.overrides_state.setText(local_lock_state() or "No local lock: the project's list is used.")

    def _revert_overrides(self) -> None:
        """Remove overrides.toml now; a local lock is left as it is.

        Called by: Qt (a slot connected in SettingsDialog.__init__()).
        """
        self.mpv_min.clear()
        self.python_ver.clear()
        self.problem.setText(revert_overrides())
        self.overrides_state.setText(local_lock_state() or "No local lock: the project's list is used.")

    def _choose_outdir(self) -> None:
        """Pick the library folder.

        Called by: Qt (a slot connected in SettingsDialog.__init__()).
        """
        path = QFileDialog.getExistingDirectory(self, "Choose the library folder", str(Path.home()))
        if path:
            self.outdir.setText(path)

    def _choose_auth(self) -> None:
        """Pick a ytmusicapi auth file.

        Called by: Qt (a slot connected in SettingsDialog.__init__()).
        """
        path, _filter = QFileDialog.getOpenFileName(self, "Choose a ytmusicapi auth file",
                                                    str(Path.home()), "JSON files (*.json);;All files (*)")
        if path:
            self.auth.setText(path)

    def _ok(self) -> None:
        """Accept only settings that can be used: the auth file passes the --auth checks.

        Called by: Qt (a slot connected in SettingsDialog.__init__()).
        """
        try:
            check_auth(clean(self.auth.text()) or None)
        except YTMusicWrapperError as exc:
            self.problem.setText(f"Not saved: {exc}")
            return
        try:
            services.gdrive_set_default_folder(clean(self.drive_folder.text()) or None)
        except YTMusicWrapperError as exc:
            self.problem.setText(f"Not saved: {exc}")
            return
        self.accept()

    def copies_change(self) -> Optional[str]:
        """The archival-copies choice if it was changed, else None. Called by: MainWindow, after OK."""
        chosen = str(self.note_copies.currentData())
        return chosen if chosen != self._copies_before else None

    def result_settings(self) -> WindowSettings:
        """What the dialog shows now, as settings. Called by: MainWindow, after OK."""
        return WindowSettings(outdir=clean(self.outdir.text()) or _DEFAULT_LIBRARY,
                              use_tracker=self.tracker.isChecked(),
                              auth=clean(self.auth.text()) or None,
                              show_log=self._current.show_log,
                              theme_mode=self._current.theme_mode,
                              theme_accent=self._current.theme_accent,
                              notes_editor=self.notes_editor.currentData())
