"""ytmusic_gui/app.py: main(), which starts Qt, installs the window's user interface and shows the window.

Only launch.run() calls this, after PySide6 was checked.
"""

import sys
from typing import Optional

from PySide6.QtWidgets import QApplication

from ytmusic_cli import services

from . import theme
from .bridge import QtUI
from .main_window import MainWindow


def main(*, outdir: str, auth: Optional[str], use_tracker: bool) -> int:
    """Open the window and run until it is closed. Returns the exit code (0 = closed normally).

    Steps:
      1. Make the QApplication. It gets only the program name, never your
         other arguments: Qt reads options such as -platformpluginpath from
         them, which could make it load code from another folder.
      2. The look (theme.install): Fusion, light/dark like your system,
         lavender; the window then applies your saved View > Theme choice.
      3. Install QtUI, so the shared core's messages and questions come to
         the window (services.set_ui).
      4. Show the window and start the background preparation.
      5. app.exec() runs Qt's event loop: it waits for clicks, timers and
         signals, and returns when the last window closes.
    Called by: launch.run().
    """
    app = QApplication.instance() or QApplication([sys.argv[0] if sys.argv else "ytmusic"])
    app.setApplicationName("YouTube Music CLI")
    if isinstance(app, QApplication):        # always, unless something made a non-window Qt app
        theme.install(app)
    ui = QtUI()
    services.set_ui(ui)
    window = MainWindow(ui, outdir=outdir, auth=auth, use_tracker=use_tracker)
    window.show()
    window.start()
    try:
        return int(app.exec())
    finally:
        ui.shutdown()
        services.set_ui(services.TerminalUI())     # anything after the window ends prints again
