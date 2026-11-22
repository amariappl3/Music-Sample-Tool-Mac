"""ytmusic_cli/ui.py: how the program talks to the person using it.

Every message and question that the shared code (search, play, queue, the
player, logins) has for the user goes through ONE object, the "user
interface". The command line uses TerminalUI below: it prints and reads
from the terminal, exactly as the program always has. The PySide6 window
(ytmusic_gui) installs its own subclass with set_ui(), which shows the same
messages in the window and asks the same questions in dialogs.

So the code that does the work never needs to know whether a terminal or
a window is in front of it. It calls:

    get_ui().say("text")                   a message (error=True: a warning/error)
    get_ui().interactive()                 True if questions can be asked at all
    get_ui().ask_line("Prompt: ")          one line of text (EOFError = no answer)
    get_ui().ask_secret("Password: ")      a password, not shown while typed
    get_ui().choose(question, options, on_no_answer="...")
                                           pick one of several options; returns
                                           the 0-based index, or None for "no answer"

Imports nothing from the other modules except hardening (for the answer
check) and constants, so every module may use it.

Not covered yet: the questions asked while downloading (download.py,
commands_download.py) and by the `cookies` command still use the terminal
directly; the window answers download questions through the background
downloader instead (`download --status` does the same).
"""

import getpass
import sys
import threading
from typing import Optional

from .constants import _MAX_PROMPT_INVALID
from .hardening import _validate_prompt_input


class TerminalUI:
    """The command line's user interface: print to the terminal, read from it.

    A window (ytmusic_gui) subclasses this and overrides every method; the
    defaults here are the program's original terminal behaviour.
    """

    def interactive(self) -> bool:
        """True when a person can answer questions: here, stdin is a terminal.

        Called by: _ask_password(), _cmd_queue(), services.queue_add().
        """
        return sys.stdin.isatty()

    def say(self, text: str = "", *, error: bool = False) -> None:
        """Show one message: stdout normally, stderr when `error` is True.

        `error` marks warnings and problems, and also the side notes the
        command line always printed to stderr (so they do not mix with
        output that scripts read).
        Called by: most functions that report progress, e.g. _report_album_shortfall().
        """
        print(text, file=sys.stderr if error else sys.stdout)

    def ask_line(self, prompt: str) -> str:
        """Ask for one line of text. Raises EOFError when there is no answer (Ctrl-D).

        Called by: _cookie_question().
        """
        return input(prompt)

    def ask_secret(self, prompt: str) -> str:
        """Ask for a password without showing it. Raises EOFError when there is no answer.

        Called by: _ask_password().
        """
        return getpass.getpass(prompt)

    def choose(self, question: str, options: list[str], *, on_no_answer: str) -> Optional[int]:
        """Show `question` and the numbered `options`; return the 0-based index chosen.

        Returns None when no answer is given (Ctrl-D, an empty line, or too
        many invalid answers): the caller then uses its default, which
        `on_no_answer` describes ("keeping the tracks that resolved").
        The terminal version prints to stderr, so a script reading stdout
        never sees the menu.
        Called by: _prompt_album_fill().
        """
        print(question, file=sys.stderr)
        for number, text in enumerate(options, 1):
            print(f"  [{number}] {text}", file=sys.stderr)
        keys = tuple(str(k) for k in range(1, len(options) + 1))
        invalid = 0
        while True:
            print(f"Choice [{'/'.join(keys)}]: ", end="", file=sys.stderr, flush=True)
            try:
                raw = input()
            except EOFError:
                print(f"(no input; {on_no_answer})", file=sys.stderr)
                return None
            if raw == "":
                print(f"(empty input; {on_no_answer})", file=sys.stderr)
                return None
            choice = _validate_prompt_input(raw, keys)
            if choice is not None:
                return int(choice) - 1
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print(f"(too many invalid answers; {on_no_answer})", file=sys.stderr)
                return None
            print(f"Please enter one of {', '.join(keys)}.", file=sys.stderr)


# The interface in use. One per process: the command line never changes it;
# the window replaces it once, at start, before any work begins.
# Only one terminal question may be on screen at a time, even when tracks
# download in parallel or the queue watcher runs (14.0.1: moved here from
# download.py, so every module that asks can share it).
_PROMPT_LOCK = threading.Lock()

_current: TerminalUI = TerminalUI()
_current_lock = threading.Lock()


def get_ui() -> TerminalUI:
    """The user interface in use (TerminalUI unless a window installed its own).

    Called by: every function that shows a message or asks a question.
    """
    return _current


def set_ui(ui: TerminalUI) -> None:
    """Install `ui` as the user interface for the rest of this process.

    Must be a TerminalUI (or a subclass), so every method above exists.
    Called by: ytmusic_gui.app.run() (the window), and tests.
    """
    global _current
    if not isinstance(ui, TerminalUI):
        raise TypeError("set_ui() needs a TerminalUI or a subclass of it")
    with _current_lock:
        _current = ui
