"""ytmusic_gui/help_panel.py: HelpPanel, the Help page.

Overview: Beginner Guide, chapter "ytmusic_gui/help_panel.py".
"""

from typing import Optional

from PySide6.QtWidgets import QComboBox, QPlainTextEdit, QVBoxLayout, QWidget

from ytmusic_cli import services

from .common import plain_label

TERMINAL_ONLY = """\
TERMINAL ONLY (not in the window, on purpose)
    --json                      machine-readable output for other programs
    --quiet                     hides the [i/N] lines of download --wait
    play / queue play --no-keep-alive
                                waits in the terminal until playback ends
    download --wait, --parallel N
                                downloads inside the command and waits for it;
                                the window always uses the background downloader
    gdrive upload --yes         the window always shows the files and asks first
    gdrive upload --wait        the window follows the upload on the Downloads page
    queue list --watch          reprints the queue as it changes; the window's
                                queue is re-read every few seconds anyway
    help, --version             this page, and the version in the window's title
"""


class HelpPanel(QWidget):
    """Every help topic, and what is terminal-only."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """Shows the overview first.

        Called by: MainWindow._create_panels().
        """
        super().__init__(parent)
        self.topic = QComboBox()
        for name in services.help_topics():
            self.topic.addItem(name, name)
        self.topic.addItem("terminal-only options", None)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label(f"YouTube Music CLI {services.__version__}: the same help as "
                                     "`help TOPIC` in a terminal."))
        layout.addWidget(self.topic)
        layout.addWidget(self.text, 1)
        self.topic.currentIndexChanged.connect(self.show_topic)
        self.show_topic()

    def show_topic(self, *_args: object) -> None:
        """Show the chosen topic (quick: the texts are part of the program).

        Called by: HelpPanel.__init__().
        """
        name = self.topic.currentData()
        self.text.setPlainText(services.help_text(str(name)) if name is not None else TERMINAL_ONLY)
