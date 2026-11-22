"""ytmusic_gui/bridge.py: QtUI, the window's "user interface" for the shared core.

The shared core (ytmusic_cli) talks to the user only through get_ui()
(see ytmusic_cli/ui.py). The command line installs TerminalUI; the window
installs QtUI, defined here:

    say(text, error)     -> a line in the message log (LogPanel)
    ask_line(prompt)     -> a dialog with a text box
    ask_secret(prompt)   -> the same, hiding what you type (passwords)
    choose(question, options, on_no_answer)
                         -> a dialog with a list to pick from
    pick(intro, options, default, notes)
                         -> the same, for a menu where no answer cancels the
                            action (the browser sign-in; 14.0.1)
    can_show_menus()     -> True: the window can show any menu

The core calls these from a background thread (workers.py), but dialogs
may only be shown on the window's thread. So a question is packed into a
_Question, sent to the window's thread with a Qt signal, and the
background thread waits until it is answered. Closing the window answers
every waiting question with "no answer", so nothing waits forever.
"""

import threading
from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QLineEdit, QListWidget, QVBoxLayout, QWidget,
)

from ytmusic_cli.constants import YTMusicWrapperError
from ytmusic_cli.hardening import _clamp_text
from ytmusic_cli.ui import TerminalUI

from .common import plain_label

_MAX_ANSWER = 1000            # longest text answer accepted (the core checks again)


class _Question:
    """One question on its way from a background thread to the window, and its answer."""

    def __init__(self, kind: str, prompt: str, options: Optional[list[str]] = None,
                 default: int = 0) -> None:
        self.kind = kind                    # "line", "secret" or "choose"
        self.prompt = prompt
        self.options = options or []
        self.default = default              # the row selected at first ("choose")
        self.answer: Any = None             # the text, or the chosen index
        self.answered = False               # False: cancelled / no answer
        self.done = threading.Event()       # set when the window has an answer


class _Dispatcher(QObject):
    """Lives on the window's thread; receives messages and questions sent from any thread."""

    message = Signal(str, bool)             # (text, is_error) -> LogPanel.add
    question = Signal(object)               # a _Question -> _ask (on the window's thread)

    def __init__(self, ui: "QtUI") -> None:
        super().__init__()
        self._ui = ui
        self.question.connect(self._ask)

    @Slot(object)
    def _ask(self, question: _Question) -> None:
        """On the window's thread: show the dialog for `question`, store the answer, wake the asker."""
        try:
            if not self._ui.closing:
                self._ui.show_dialog(question)
        finally:
            question.done.set()


class QtUI(TerminalUI):
    """The window's user interface. Install with set_ui(QtUI()) on the window's thread."""

    def __init__(self) -> None:
        """Must be created on the window's thread (it owns the dialogs)."""
        self._gui_thread = threading.get_ident()
        self._dispatcher = _Dispatcher(self)
        self._lock = threading.Lock()
        self._waiting: set[_Question] = set()
        self.closing = False
        self.parent_window: Optional[QWidget] = None   # dialogs open over this window

    @property
    def message(self) -> Any:
        """The signal carrying (text, is_error) to the log. Called by: MainWindow (connects it)."""
        return self._dispatcher.message

    # ---- the TerminalUI methods, for the window -------------------------

    def interactive(self) -> bool:
        """The window can always ask, until it is closing."""
        return not self.closing

    def can_show_menus(self) -> bool:
        """The window can show any menu (a sign-in's too), until it is closing."""
        return not self.closing

    def say(self, text: str = "", *, error: bool = False) -> None:
        """Send a message to the log. Safe from any thread (it is only a signal)."""
        self._dispatcher.message.emit(str(text), bool(error))

    def ask_line(self, prompt: str) -> str:
        """A text box. Raises EOFError for Cancel, like Ctrl-D in the terminal."""
        return self._text_answer(self._wait_for(_Question("line", prompt)))

    def ask_secret(self, prompt: str) -> str:
        """A password box (what you type is hidden). Raises EOFError for Cancel."""
        return self._text_answer(self._wait_for(_Question("secret", prompt)))

    def choose(self, question: str, options: list[str], *, on_no_answer: str) -> Optional[int]:
        """A list to pick from. Returns the 0-based index, or None for Cancel (and says what happens)."""
        asked = self._wait_for(_Question("choose", question, list(options)))
        if not asked.answered:
            self.say(f"(no answer; {on_no_answer})")
            return None
        return int(asked.answer)

    def pick(self, intro: str, options: list[str], *, default: Optional[int] = None,
             notes: str = "") -> int:
        """A list to pick from where Cancel stops the whole action (YTMusicWrapperError).

        `intro` and `notes` are shown above the list; `default` (1-based) is
        selected at first. Returns the 0-based index chosen.
        """
        text = "\n".join(part.strip("\n") for part in (intro, notes) if part)
        asked = self._wait_for(_Question("choose", text, list(options),
                                         max((default or 1) - 1, 0)))
        if not asked.answered:
            raise YTMusicWrapperError("No answer given; nothing was changed.")
        return int(asked.answer)

    # ---- how questions travel ------------------------------------------

    def _wait_for(self, question: _Question) -> _Question:
        """Show `question` on the window's thread; wait for the answer when called from another thread."""
        if threading.get_ident() == self._gui_thread:
            self.show_dialog(question)          # already on the window's thread
            return question
        with self._lock:
            if self.closing:
                return question                 # unanswered
            self._waiting.add(question)
        try:
            self._dispatcher.question.emit(question)
            question.done.wait()
        finally:
            with self._lock:
                self._waiting.discard(question)
        return question

    @staticmethod
    def _text_answer(question: _Question) -> str:
        """The typed text, or EOFError when there was no answer (what the core expects)."""
        if not question.answered:
            raise EOFError
        return str(question.answer)

    def shutdown(self) -> None:
        """The window is closing: answer every waiting question with "no answer".

        Called by: MainWindow.closeEvent().
        """
        with self._lock:
            self.closing = True
            waiting = list(self._waiting)
        for question in waiting:
            question.done.set()

    # ---- the dialogs (window's thread only) ----------------------------

    def show_dialog(self, question: _Question) -> None:
        """Show the dialog for `question` and store the answer in it.

        Every text is plain text (common.plain_label): a prompt may contain
        a file name or a title from YouTube.
        Called by: _Dispatcher._ask(), _wait_for().
        """
        dialog = QDialog(self.parent_window)
        dialog.setWindowTitle("YouTube Music")
        dialog.setModal(True)
        layout = QVBoxLayout(dialog)
        layout.addWidget(plain_label(question.prompt.strip()))
        field: Optional[QLineEdit] = None
        choices: Optional[QListWidget] = None
        if question.kind == "choose":
            choices = QListWidget()
            choices.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
            for text in question.options:
                choices.addItem(_clamp_text(text, 300))     # list items are plain text
            choices.setCurrentRow(min(question.default, len(question.options) - 1))
            choices.itemDoubleClicked.connect(lambda _item: dialog.accept())
            layout.addWidget(choices)
        else:
            field = QLineEdit()
            field.setMaxLength(_MAX_ANSWER)
            if question.kind == "secret":
                # A password is hidden, cannot be copied, dragged or put in a menu's
                # clipboard actions, and is cleared from the box after OK.
                field.setEchoMode(QLineEdit.EchoMode.Password)
                field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
                field.setDragEnabled(False)
            layout.addWidget(field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        # exec() returns 1 for OK (Accepted) and 0 for Cancel or closing the dialog.
        accepted = bool(dialog.exec())
        if accepted and choices is not None and choices.currentRow() >= 0:
            question.answer, question.answered = choices.currentRow(), True
        elif accepted and field is not None:
            question.answer, question.answered = field.text(), True
        if field is not None:
            field.clear()                       # do not leave a password in the widget
        dialog.deleteLater()
        # A dialog shown while the window was closing does not count.
        if self.closing:
            question.answered = False
