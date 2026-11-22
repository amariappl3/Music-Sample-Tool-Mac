"""ytmusic_gui/common.py: small helpers the panels share.

plain_label()  a QLabel that never reads its text as HTML
format_time()  seconds -> "3:07" (or "1:02:03")
ask_yes_no()   a yes/no question in a dialog, with plain text
"""

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QMessageBox, QSizePolicy, QWidget


def plain_label(text: str = "", *, stretch: bool = False) -> QLabel:
    """A QLabel that shows `text` exactly as written, never as HTML.

    QLabel's default ("AutoText") guesses: text that looks like HTML is
    drawn as HTML, so a track titled "<img src=...>" could load an image or
    change the layout. Plain text cannot. With `stretch`, a long text does
    not widen the window (the label just gets cut off).
    Called by: every panel that shows text from YouTube or from files.
    """
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setOpenExternalLinks(False)
    label.setText(text)
    if stretch:
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def format_time(seconds: Optional[float]) -> str:
    """Seconds as "m:ss" or "h:mm:ss"; "--:--" when unknown.

    Called by: PlayerBar.show_status().
    """
    if seconds is None:
        return "--:--"
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def ask_yes_no(parent: QWidget, title: str, text: str) -> bool:
    """Ask a yes/no question; True only for an explicit Yes (closing the dialog is No).

    The text is shown as plain text (see plain_label()).
    Called by: QueuePanel (Clear, Clear all).
    """
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    box.exec()
    # Ask which button was clicked (an enum compared with an enum). exec()'s own
    # return value is a plain number in PySide6, which need not equal the enum.
    return box.standardButton(box.clickedButton()) == QMessageBox.StandardButton.Yes
