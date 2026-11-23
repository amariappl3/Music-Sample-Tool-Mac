"""ytmusic_gui/app.py: main(), which starts Qt, installs the window's user interface and shows the window.

Only launch.run() calls this, after PySide6 was checked.
"""

import sys
from typing import Optional

from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler
from PySide6.QtWidgets import QApplication

from ytmusic_cli import services
from ytmusic_cli.hardening import _trace

from . import theme
from .bridge import QtUI
from .main_window import MainWindow


def _qt_message(kind: QtMsgType, _context: QMessageLogContext, message: str) -> None:
    """Where Qt's own messages go: errors to the terminal, the rest to the trace only.

    Qt writes notes and warnings about the desktop (e.g. "qt.qpa.wayland:
    ...") to the terminal on its own. They are not problems you need to act
    on, so they are kept out of the terminal and shown only with
    YTMUSIC_TRACE=1. Qt's critical and fatal messages still print, as errors.
    Installed by: main().
    """
    if kind in (QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        print(f"Qt error: {message}", file=sys.stderr, flush=True)
    else:
        _trace("Qt", message)


def main(*, outdir: str, auth: Optional[str], use_tracker: bool) -> int:
    """Open the window and run until it is closed. Returns the exit code (0 = closed normally).

    Steps:
      0. Qt's own notes and warnings go to the trace, not the terminal
         (_qt_message); its errors still print.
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
    qInstallMessageHandler(_qt_message)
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
