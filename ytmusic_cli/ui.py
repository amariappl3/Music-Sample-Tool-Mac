"""ytmusic_cli/ui.py: how the program talks to the person using it.

Overview: Beginner Guide, chapter "ytmusic_cli/ui.py".
"""

import getpass
import sys
import threading
from typing import Optional

from .constants import _MAX_PROMPT_INVALID, YTMusicWrapperError
from .hardening import _validate_prompt_input


class TerminalUI:
    """The command line's user interface: print to the terminal, read from it.

    A window (ytmusic_gui) subclasses this and overrides every method; the
    defaults here are the program's original terminal behaviour.
    """

    def interactive(self) -> bool:
        """True when a person can answer questions: here, stdin is a terminal.

        Called by: _read_secret(), queue_add(), _album_report(), services.start_download(),
        _login_after_sign_in_error().
        """
        return sys.stdin.isatty()

    def say(self, text: str = "", *, error: bool = False) -> None:
        """Show one message: stdout normally, stderr when `error` is True.

        `error` marks warnings and problems, and also the side notes the
        command line always printed to stderr (so they do not mix with
        output that scripts read).
        Called by: the functions that report progress or errors, in commands_album, commands_player, commands_queue,
            constants, cookie_files, cookies_command, download, hardening, keyring_logins, login_errors, playback,
            secret_files, settings, signin, storage, theme, tool_commands, ytmusic_api (through the object get_ui
            returns; the window's QtUI overrides it).
        """
        print(text, file=sys.stderr if error else sys.stdout)

    def can_show_menus(self) -> bool:
        """True when a numbered menu can be shown and answered: stdin AND stdout are a terminal.

        Called by: _cookies_login().
        """
        return sys.stdin.isatty() and sys.stdout.isatty()

    def ask_line(self, prompt: str) -> str:
        """Ask for one line of text. Raises EOFError when there is no answer (Ctrl-D).

        Called by: _cookie_question().
        """
        return input(prompt)

    def ask_secret(self, prompt: str) -> str:
        """Ask for a password without showing it. Raises EOFError when there is no answer.

        Called by: _read_secret().
        """
        return getpass.getpass(prompt)

    def pick(self, intro: str, options: list[str], *, default: Optional[int] = None,
             notes: str = "") -> int:
        """A numbered menu for an action that is cancelled without an answer. Returns the 0-based index.

            intro    the lines above the menu ("" for none)
            options  one line each, shown as "  [1] text"
            default  the 1-based number Enter picks, or None (Enter is then invalid)
            notes    lines shown under the menu ("" for none)
        Unlike choose(), no answer is not a choice: Ctrl-D raises
        YTMusicWrapperError("No answer given; nothing was changed."), and so
        do five invalid answers in a row. Printed to stdout, as the `cookies`
        menus always were.
        Called by: _choose_signin_browser(), _signin_flow() (signin).
        """
        if intro:
            print(intro)
        for number, text in enumerate(options, 1):
            print(f"  [{number}] {text}")
        if notes:
            print(notes)
        count = len(options)
        hint = f"[1-{count}" + (f", Enter = {default}]" if default else "]")
        for _ in range(_MAX_PROMPT_INVALID):
            try:
                raw = self.ask_line(f"Choice {hint}: ").strip()
            except EOFError:
                print(file=sys.stderr)
                raise YTMusicWrapperError("No answer given; nothing was changed.") from None
            if not raw and default:
                return default - 1
            if raw.isdigit() and 1 <= int(raw) <= count:
                return int(raw) - 1
            print(f"Please enter a number from 1 to {count}.")
        raise YTMusicWrapperError("Too many invalid answers; nothing was changed.")

    def choose(self, question: str, options: list[str], *, on_no_answer: str) -> Optional[int]:
        """Show `question` and the numbered `options`; return the 0-based index chosen.

        Returns None when no answer is given (Ctrl-D, an empty line, or too
        many invalid answers): the caller then uses its default, which
        `on_no_answer` describes ("keeping the tracks that resolved").
        The terminal version prints to stderr, so a script reading stdout
        never sees the menu.
        Called by: _prompt_album_fill(), _album_report(), _episode_order(), _login_after_sign_in_error(),
        signin._offer_signin_after_error().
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
    Called by: app.main().
    """
    global _current
    if not isinstance(ui, TerminalUI):
        raise TypeError("set_ui() needs a TerminalUI or a subclass of it")
    with _current_lock:
        _current = ui
