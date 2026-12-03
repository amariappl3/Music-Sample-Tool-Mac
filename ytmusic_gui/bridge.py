"""ytmusic_gui/bridge.py: QtUI, the window's "user interface" for the shared core.

Overview: Beginner Guide, chapter "ytmusic_gui/bridge.py".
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

_MAX_ANSWER = 1000


# How often a background thread checks whether the window has answered, and when it gives up.
_QUESTION_SLICE_SECONDS = 30.0
_QUESTION_GIVE_UP_SECONDS = 600.0


class _Question:
    """One question on its way from a background thread to the window, and its answer."""

    def __init__(self, kind: str, prompt: str, options: Optional[list[str]] = None,
                 default: int = 0) -> None:
        """Hold one question the window asks: its kind, its text, the choices and the default one.

        Called by: QtUI.ask_line(), QtUI.ask_secret(), QtUI.choose(), QtUI.pick().
        """
        self.kind = kind
        self.prompt = prompt
        self.options = options or []
        self.default = default
        self.answer: Any = None
        self.answered = False
        self.done = threading.Event()


class _Dispatcher(QObject):
    """Lives on the window's thread; receives messages and questions sent from any thread."""

    message = Signal(str, bool)
    question = Signal(object)

    def __init__(self, ui: "QtUI") -> None:
        """Connect the question signal to _ask, so a question asked from a worker thread is shown on the window's thread.

        Called by: QtUI.__init__().
        """
        super().__init__()
        self._ui = ui
        self.question.connect(self._ask)

    @Slot(object)
    def _ask(self, question: _Question) -> None:
        """On the window's thread: show the dialog for `question`, store the answer, wake the asker.

        Called by: Qt (a slot connected in _Dispatcher.__init__()).
        """
        try:
            if not self._ui.closing:
                self._ui.show_dialog(question)
        finally:
            question.done.set()


class QtUI(TerminalUI):
    """The window's user interface. Install with set_ui(QtUI()) on the window's thread."""

    def __init__(self) -> None:
        """Must be created on the window's thread (it owns the dialogs).

        Called by: main().
        """
        self._gui_thread = threading.get_ident()
        self._dispatcher = _Dispatcher(self)
        self._lock = threading.Lock()
        self._waiting: set[_Question] = set()
        self.closing = False
        self.parent_window: Optional[QWidget] = None

    @property
    def message(self) -> Any:
        """The signal carrying (text, is_error) to the log. Called by: MainWindow (connects it)."""
        return self._dispatcher.message

    # ---- the TerminalUI methods, for the window -------------------------

    def interactive(self) -> bool:
        """The window can always ask, until it is closing.

        Called by: the same functions as TerminalUI.interactive, reached through get_ui (the window answers instead of
        the terminal).
        """
        return not self.closing

    def can_show_menus(self) -> bool:
        """The window can show any menu (a sign-in's too), until it is closing.

        Called by: the same functions as TerminalUI.can_show_menus, reached through get_ui (the window answers instead
        of the terminal).
        """
        return not self.closing

    def say(self, text: str = "", *, error: bool = False) -> None:
        """Send a message to the log. Safe from any thread (it is only a signal).

        Called by: the same functions as TerminalUI.say, reached through get_ui (the window answers instead of the
        terminal).
        """
        self._dispatcher.message.emit(str(text), bool(error))

    def ask_line(self, prompt: str) -> str:
        """A text box. Raises EOFError for Cancel, like Ctrl-D in the terminal.

        Called by: the same functions as TerminalUI.ask_line, reached through get_ui (the window answers instead of the
        terminal).
        """
        return self._text_answer(self._wait_for(_Question("line", prompt)))

    def ask_secret(self, prompt: str) -> str:
        """A password box (what you type is hidden). Raises EOFError for Cancel.

        Called by: the same functions as TerminalUI.ask_secret, reached through get_ui (the window answers instead of
        the terminal).
        """
        return self._text_answer(self._wait_for(_Question("secret", prompt)))

    def choose(self, question: str, options: list[str], *, on_no_answer: str) -> Optional[int]:
        """A list to pick from. Returns the 0-based index, or None for Cancel (and says what happens).

        Called by: the same functions as TerminalUI.choose, reached through get_ui (the window answers instead of the
        terminal).
        """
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

        Called by: the same functions as TerminalUI.pick, reached through get_ui (the window answers instead of the
        terminal).
        """
        text = "\n".join(part.strip("\n") for part in (intro, notes) if part)
        asked = self._wait_for(_Question("choose", text, list(options),
                                         max((default or 1) - 1, 0)))
        if not asked.answered:
            raise YTMusicWrapperError("No answer given; nothing was changed.")
        return int(asked.answer)

    # ---- how questions travel ------------------------------------------

    def _wait_for(self, question: _Question) -> _Question:
        """Show `question` on the window's thread; wait for the answer when called from another thread.

        Called by: QtUI.ask_line(), QtUI.ask_secret(), QtUI.choose(), QtUI.pick().
        """
        if threading.get_ident() == self._gui_thread:
            self.show_dialog(question)
            return question
        with self._lock:
            if self.closing:
                return question
            self._waiting.add(question)
        try:
            self._dispatcher.question.emit(question)
            waited = 0.0
            while not question.done.wait(timeout=_QUESTION_SLICE_SECONDS):
                waited += _QUESTION_SLICE_SECONDS
                if waited >= _QUESTION_GIVE_UP_SECONDS:
                    # The window has not answered for minutes: its event loop is stuck.
                    # Say so loudly and treat the question as unanswered (the core then
                    # does nothing), so the download thread is never held forever.
                    self.say(f"Error: no answer to '{question.prompt}' after "
                                 f"{int(_QUESTION_GIVE_UP_SECONDS)} seconds; the window is not "
                                 "responding. Treating it as no answer.", error=True)
                    break
        finally:
            with self._lock:
                self._waiting.discard(question)
        return question

    @staticmethod
    def _text_answer(question: _Question) -> str:
        """The typed text, or EOFError when there was no answer (what the core expects).

        Called by: QtUI.ask_line(), QtUI.ask_secret().
        """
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
                choices.addItem(_clamp_text(text, 300))
            choices.setCurrentRow(min(question.default, len(question.options) - 1))
            choices.itemDoubleClicked.connect(lambda _item: dialog.accept())
            layout.addWidget(choices)
        else:
            field = QLineEdit()
            field.setMaxLength(_MAX_ANSWER)
            if question.kind == "secret":
                field.setEchoMode(QLineEdit.EchoMode.Password)
                field.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
                field.setDragEnabled(False)
            layout.addWidget(field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        accepted = bool(dialog.exec())
        if accepted and choices is not None and choices.currentRow() >= 0:
            question.answer, question.answered = choices.currentRow(), True
        elif accepted and field is not None:
            question.answer, question.answered = field.text(), True
        if field is not None:
            field.clear()
        dialog.deleteLater()
        # A dialog shown while the window was closing does not count.
        if self.closing:
            question.answered = False
