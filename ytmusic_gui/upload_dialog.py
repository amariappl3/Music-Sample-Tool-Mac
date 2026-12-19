"""ytmusic_gui/upload_dialog.py: UploadDialog, what to upload to Google Drive and how (`gdrive upload`'s options).

Overview: Beginner Guide, chapter "ytmusic_gui/upload_dialog.py".

The dialog only COLLECTS choices; it checks nothing and sends nothing. DownloadsPanel.upload_to_drive() hands
its choices() to services.gdrive_upload_preview() (the command's own checks, before its question), asks
yes/no with the lines that returns, and only then calls services.gdrive_upload(). So the window and
`./ytmusic gdrive upload` refuse the same files, for the same reasons, in the same words.

Every option here is one of the command's flags, named in its label:
    files and folders     PATH...
    Recursive             --recursive
    Drive folder          --remote-folder (empty: the saved default, `gdrive folder` / Settings)
    Convert to, Quality   --convert-to FORMAT, --quality Q
    Replace originals     --replace (only with a conversion; --keep, the default, otherwise)
    Replace on Drive      --replace-remote
    Outside the library   --allow-outside-library
--yes and --wait are terminal-only: the window always asks, and the job is followed on the Downloads page.
"""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QPushButton,
    QVBoxLayout, QWidget,
)

from ytmusic_cli import services
from ytmusic_cli.constants import GDRIVE_DEFAULT_FOLDER, GDRIVE_MAX_FILES, YTMusicWrapperError, default_quality

from .common import HintList, fit_dialog, plain_label, text_box

# The most names the list takes. A folder counts once here; the files inside it are counted (and capped at
# GDRIVE_MAX_FILES) by the checks, which refuse the whole job when there are too many.
_MAX_CHOSEN = GDRIVE_MAX_FILES
_FOLDER_NAME_MAX = 255           # Drive's own limit is 255 bytes; gdrive_client.py checks the bytes


@dataclass
class UploadChoices:
    """What the dialog collected: the keyword arguments of services.gdrive_upload_preview() / gdrive_upload().

    `folder` None means the saved default folder (else the built-in one); `convert_to` None means upload the
    files as they are, and then `quality` and `replace_local` are always None / False.
    """

    paths: list[str] = field(default_factory=list)
    recursive: bool = False
    folder: Optional[str] = None
    allow_outside: bool = False
    convert_to: Optional[str] = None
    quality: Optional[str] = None
    replace_local: bool = False
    replace_remote: bool = False

    def as_kwargs(self) -> dict[str, Any]:
        """The choices as keyword arguments (`paths` included). Called by: DownloadsPanel.upload_to_drive()."""
        return asdict(self)


def _saved_folder_hint() -> str:
    """The Drive-folder box's placeholder: where an upload goes when the box is left empty.

    A damaged gdrive.json is shown here as such (the upload itself then stops with the same reason).
    Called by: UploadDialog._build_widgets().
    """
    try:
        saved = services.gdrive_default_folder()
    except YTMusicWrapperError:
        return "Empty: the saved default (which could not be read; see Settings)"
    return f"Empty: '{saved}' (the saved default)" if saved else f"Empty: '{GDRIVE_DEFAULT_FOLDER}' (the built-in name)"


class UploadDialog(QDialog):
    """Choose files or folders and the `gdrive upload` options; OK returns them through choices()."""

    def __init__(self, library_root: Optional[Path], parent: Optional[QWidget] = None) -> None:
        """`library_root` is where the file choosers open (and what "inside the library" means to the checks).

        Called by: DownloadsPanel.upload_to_drive().
        """
        super().__init__(parent)
        self.setWindowTitle("Upload to Google Drive")
        self._root = library_root
        self._build_widgets()
        self._build_layout()
        self._connect_signals()
        self._fill_qualities()
        self._update_buttons()
        fit_dialog(self)

    def _build_widgets(self) -> None:
        """Create the controls, each named after the command-line flag it stands for.

        Called by: UploadDialog.__init__().
        """
        self.intro = plain_label("Audio files only (.m4a .mp3 .opus .flac .wav), from your library unless you "
                                 "allow otherwise. Nothing is sent until you confirm the list of files on the "
                                 "next step. The same as: gdrive upload PATH...")
        self.intro.setWordWrap(True)
        self.paths = HintList("No files or folders chosen yet.")
        self.add_files_button = QPushButton("Add files ...")
        self.add_folder_button = QPushButton("Add folder ...")
        self.remove_button = QPushButton("Remove")
        self.recursive = QCheckBox("Also go into folders below a chosen folder (--recursive)")
        self.folder = text_box(_saved_folder_hint(), _FOLDER_NAME_MAX)
        self.folder.setToolTip("A Drive folder name (made if it is missing) or a folder ID (--remote-folder). "
                               "Change the saved default in Settings or with `gdrive folder NAME`.")
        self.convert_to = QComboBox()
        self.convert_to.addItem("No: upload the files as they are", None)
        for name in services.CONVERT_FORMATS:
            self.convert_to.addItem(name, name)
        self.convert_to.setToolTip("Convert each file first and upload the converted file (--convert-to). The "
                                   "converted file stays beside the original.")
        self.quality = QComboBox()
        self.quality.setToolTip("The converted file's bitrate (m4a, mp3, opus) or bit depth (flac, wav) (--quality)")
        self.replace_local = QCheckBox("Move the ORIGINALS to the Trash once Drive's copy is verified (--replace)")
        self.replace_local.setToolTip("Only with a conversion. Never deleted for good: they go to your desktop "
                                      "Trash, and are kept if that is not possible. Unticked: --keep.")
        self.replace_remote = QCheckBox("Move an earlier upload of the same name to Drive's trash (--replace-remote)")
        self.replace_remote.setToolTip("Once the new copy is verified. Unticked: the new one is uploaded as "
                                       "\"name (2).ext\" and you are told.")
        self.allow_outside = QCheckBox("Allow files outside your library (--allow-outside-library)")
        self.allow_outside.setToolTip("Every other check stays: settings, keys, browser profiles, system folders "
                                      "and this program's own folder are refused even with this.")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.check_button = self.buttons.addButton("Check files ...", QDialogButtonBox.ButtonRole.AcceptRole)
        self.check_button.setToolTip("Check every file the way the command does, then show what will be sent "
                                     "and ask before anything leaves this computer")

    def _build_layout(self) -> None:
        """Place the list and its buttons over the options form.

        Called by: UploadDialog.__init__().
        """
        list_buttons = QHBoxLayout()
        for button in (self.add_files_button, self.add_folder_button, self.remove_button):
            list_buttons.addWidget(button)
        list_buttons.addStretch(1)
        form = QFormLayout()
        form.addRow(plain_label("Drive folder (--remote-folder):"), self.folder)
        form.addRow(plain_label("Convert first (--convert-to):"), self.convert_to)
        form.addRow(plain_label("Quality (--quality):"), self.quality)
        for box in (self.recursive, self.replace_local, self.replace_remote, self.allow_outside):
            form.addRow(plain_label(""), box)
        layout = QVBoxLayout(self)
        layout.addWidget(self.intro)
        layout.addWidget(self.paths, 1)
        layout.addLayout(list_buttons)
        layout.addLayout(form)
        layout.addWidget(self.buttons)

    def _connect_signals(self) -> None:
        """Connect every control to what it does.

        Called by: UploadDialog.__init__().
        """
        self.add_files_button.clicked.connect(self.choose_files)
        self.add_folder_button.clicked.connect(self.choose_folder)
        self.remove_button.clicked.connect(self.remove_selected)
        self.paths.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.convert_to.currentIndexChanged.connect(lambda _i: self._fill_qualities())
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    # ---- the list -------------------------------------------------------------

    def chosen_paths(self) -> list[str]:
        """Every file and folder in the list, in the order added.

        Called by: UploadDialog.add_paths(), UploadDialog.choices().
        """
        return [self.paths.item(row).text() for row in range(self.paths.count())]

    def add_paths(self, names: list[str]) -> int:
        """Add files or folders not yet listed, up to _MAX_CHOSEN; return how many were added.

        Nothing is checked here: the checks run on "Check files ..." and say why a path is refused.
        Called by: UploadDialog.choose_files(), UploadDialog.choose_folder(), and the tests.
        """
        present = set(self.chosen_paths())
        added = 0
        for name in names:
            if name and name not in present and self.paths.count() < _MAX_CHOSEN:
                self.paths.addItem(name)
                present.add(name)
                added += 1
        self._update_buttons()
        return added

    def choose_files(self) -> None:
        """Add files: a file chooser, opened in the library.

        Called by: Qt (a slot connected in UploadDialog._connect_signals()).
        """
        names, _filter = QFileDialog.getOpenFileNames(
            self, "Choose audio files to upload", str(self._root or Path.home()),
            "Audio (*.m4a *.mp3 *.opus *.flac *.wav);;All files (*)")
        self.add_paths(names)

    def choose_folder(self) -> None:
        """Add a folder: a folder chooser, opened in the library. Its audio files are found by the checks.

        Called by: Qt (a slot connected in UploadDialog._connect_signals()).
        """
        name = QFileDialog.getExistingDirectory(self, "Choose a folder to upload", str(self._root or Path.home()))
        if name:
            self.add_paths([name])

    def remove_selected(self) -> None:
        """Take the selected file or folder off the list.

        Called by: Qt (a slot connected in UploadDialog._connect_signals()).
        """
        row = self.paths.currentRow()
        if row >= 0:
            self.paths.takeItem(row)
        self._update_buttons()

    # ---- the options ----------------------------------------------------------

    def _fill_qualities(self) -> None:
        """Quality and --replace only mean something with a conversion: fill or grey them to match.

        Called by: UploadDialog.__init__(), and Qt (a slot connected in UploadDialog._connect_signals()).
        """
        fmt = self.convert_to.currentData()
        keep = self.quality.currentData()
        self.quality.blockSignals(True)
        self.quality.clear()
        if fmt:
            self.quality.addItem(f"Default ({default_quality(str(fmt))})", None)
            for value in services.AUDIO_QUALITIES.get(str(fmt), ()):
                self.quality.addItem(value, value)
            found = self.quality.findData(keep) if keep else -1
            self.quality.setCurrentIndex(found if found > 0 else 0)
        self.quality.blockSignals(False)
        self.quality.setEnabled(bool(fmt) and self.quality.count() > 1)
        self.replace_local.setEnabled(bool(fmt))
        if not fmt:
            self.replace_local.setChecked(False)

    def _update_buttons(self) -> None:
        """"Check files" needs at least one path; Remove needs a selected one.

        Called by: UploadDialog.__init__(), UploadDialog.add_paths(), UploadDialog.remove_selected(), and Qt (a
        slot connected in UploadDialog._connect_signals()).
        """
        self.check_button.setEnabled(self.paths.count() > 0)
        self.remove_button.setEnabled(self.paths.currentRow() >= 0)

    def choices(self) -> UploadChoices:
        """What was chosen, as UploadChoices. Options that need a conversion are dropped without one.

        Called by: DownloadsPanel.upload_to_drive() and DownloadsPanel.answer_selected(), after the dialog
        was accepted.
        """
        fmt = self.convert_to.currentData()
        quality = self.quality.currentData() if fmt else None
        return UploadChoices(
            paths=self.chosen_paths(), recursive=self.recursive.isChecked(),
            folder=self.folder.text().strip() or None, allow_outside=self.allow_outside.isChecked(),
            convert_to=str(fmt) if fmt else None, quality=str(quality) if quality else None,
            replace_local=bool(fmt) and self.replace_local.isChecked(),
            replace_remote=self.replace_remote.isChecked())
