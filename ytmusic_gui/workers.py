"""ytmusic_gui/workers.py: JobRunner, which runs slow work off the window's thread.

Why it is needed: Qt draws the window and reacts to clicks on one thread.
If that thread waited 3 seconds for a search, the window would freeze for
3 seconds. So each slow call is handed to a JobRunner, which runs it on its
own background thread, then sends the result back to the window's thread
with a Qt signal. Signals are Qt's safe way to pass data between threads.

    runner.submit(work, on_done)          # returns at once
        background thread:  value = work()
        window's thread:    on_done(value)       (or on_error(message, is_bug))

One runner runs one job at a time, in the order they were submitted. The
window uses three runners so a quick action (Pause) never waits behind a
slow one (a search): see ytmusic_gui/__init__.py, THREADS.

Esc (cancel_waiting, 14.2.0): a job that is already talking to YouTube or
mpv cannot be stopped safely half-way, so Esc never interrupts one. It
DROPS the jobs still waiting their turn, and, for jobs that only read
(searches, lookups: submit(..., discard_on_esc=True)), ignores the result
of one that is running. Every dropped job still reaches its on_error with
a message starting with CANCELLED, so the panel tidies up (re-enables its
button) and the log says what did not happen. Jobs submitted with
keep_on_esc=True (start-up) are never dropped.
"""

import queue
import sys
import threading
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, Signal, Slot

from ytmusic_cli.constants import YTMusicWrapperError
from ytmusic_cli.hardening import _clamp_text, _trace

# on_done(value) and on_error(message, is_bug), both run on the window's thread.
OnDone = Callable[[Any], None]
OnError = Callable[[str, bool], None]

# The start of the message a job dropped by Esc hands to its on_error.
CANCELLED = "Cancelled (Esc)"


class JobRunner(QObject):
    """A background thread that runs submitted functions one at a time.

    Signals (received on the window's thread):
        problem(message, is_bug)   a job failed and had no on_error of its own
        busy_changed(busy)         True when work starts, False when all is done
        job_started(label)         a job's work() begins (the status bar names it)
    """

    problem = Signal(str, bool)
    busy_changed = Signal(bool)
    job_started = Signal(str)
    # Internal: carries (callback, outcome) from the background thread back.
    _finished = Signal(object, object)

    def __init__(self, name: str, parent: Optional[QObject] = None) -> None:
        """Start the background thread. `name` appears in thread lists and traces."""
        super().__init__(parent)
        self.name = name
        self._jobs: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._pending = 0                       # jobs submitted but not delivered (GUI thread only)
        self._stopped = False
        # Esc: every job numbered below _cancel_below is dropped if it has not
        # started. Written on the window's thread, read on the background one;
        # assigning an int is atomic in Python, and a job that starts in the
        # same instant is handled when its result is delivered (_deliver).
        self._ticket = 0
        self._cancel_below = 0
        # This object lives on the window's thread, so the signal is delivered
        # there even though it is sent from the background thread.
        self._finished.connect(self._deliver)
        # daemon=True: a job stuck on the network cannot keep the program
        # alive after the window has closed.
        self._thread = threading.Thread(target=self._loop, name=f"ytmusic-{name}", daemon=True)
        self._thread.start()

    @property
    def busy(self) -> bool:
        """True while a job is waiting or running. Called by: the polling panels."""
        return self._pending > 0

    def submit(self, work: Callable[[], Any], on_done: Optional[OnDone] = None,
               on_error: Optional[OnError] = None, label: str = "", *,
               keep_on_esc: bool = False, discard_on_esc: bool = False) -> None:
        """Run `work()` on the background thread; then call on_done(value) on the window's thread.

        If work() raises YTMusicWrapperError (an expected problem, with a
        message for the user), on_error(message, False) is called; any other
        exception is a bug: on_error(message, True), and the full traceback
        is printed to the terminal. Without on_error, the `problem` signal
        reports it. Nothing is ever dropped silently.
        `label` names the job in messages ("Search").
        keep_on_esc     Esc never drops this job (start-up: the window needs it)
        discard_on_esc  the job only reads, so Esc may also ignore its result
                        while it runs (searches, lookups)
        Called by: the panels, on the window's thread only.
        """
        if self._stopped:
            return
        self._pending += 1
        if self._pending == 1:
            self.busy_changed.emit(True)
        self._ticket += 1
        ticket = -1 if keep_on_esc else self._ticket       # -1: never below _cancel_below
        self._jobs.put((work, on_done, on_error, label, ticket, discard_on_esc))

    def cancel_waiting(self) -> int:
        """Esc: drop the jobs waiting their turn (and ignore a running read-only one).

        Returns how many jobs were waiting or running (0: nothing to cancel).
        Each dropped job is reported through its on_error (see CANCELLED).
        Called by: MainWindow, for Esc and Playback > Cancel waiting jobs.
        """
        self._cancel_below = self._ticket + 1
        return self._pending

    def stop(self) -> None:
        """Stop taking jobs; the thread ends after the job it is running. Called by: MainWindow.closeEvent()."""
        self._stopped = True
        self._jobs.put(None)

    def _loop(self) -> None:
        """The background thread: take a job, run it, send the outcome back. Runs until stop()."""
        while True:
            job = self._jobs.get()
            if job is None:
                return
            work, on_done, on_error, label, ticket, discard = job
            if 0 <= ticket < self._cancel_below:
                # Dropped by Esc before it started: work() never runs.
                outcome: tuple = ("cancelled", f"{CANCELLED}: {label or 'a job'} (it had not started).")
                self._finished.emit(on_error, outcome + (ticket, discard, label))
                continue
            self.job_started.emit(label)
            try:
                outcome = ("ok", work())
                callback: Any = on_done
            except YTMusicWrapperError as exc:
                outcome = ("error", _clamp_text(str(exc), 600) or "failed")
                callback = on_error
            except Exception as exc:  # noqa: BLE001 - a bug: shown to the user AND printed in full, never hidden
                traceback.print_exc(file=sys.stderr)
                outcome = ("bug", f"{label or 'That'} failed unexpectedly "
                                  f"({type(exc).__name__}: {_clamp_text(str(exc), 300)}). "
                                  "The details are in the terminal.")
                callback = on_error
            _trace("JobRunner", f"{self.name}: {label or 'job'} -> {outcome[0]}")
            if outcome[0] == "ok":
                # The result travels with on_error too: if Esc comes while it
                # is on its way, _deliver may hand on_error the cancel message.
                self._finished.emit((on_done, on_error), outcome + (ticket, discard, label))
            else:
                self._finished.emit(callback, outcome + (ticket, discard, label))

    @Slot(object, object)
    def _deliver(self, callback: Any, outcome: tuple) -> None:
        """On the window's thread: hand the outcome to the callback (or to `problem`).

        A read-only job whose result arrives after Esc (discard_on_esc) gets
        the cancel message instead of its result: Esc said "never mind".
        A callback that raises is a bug: it is reported through `problem`
        (the window's log) as well as printed, never lost (14.2.1).
        """
        self._pending -= 1
        kind, value, ticket, discard, label = outcome
        if kind == "ok":
            on_done, on_error = callback
            if discard and 0 <= ticket < self._cancel_below:
                kind, value, callback = "cancelled", f"{CANCELLED}: {label or 'a job'} (its result was ignored).", on_error
            else:
                callback = on_done
        try:
            if kind == "ok":
                if callback is not None:
                    callback(value)
            elif callback is not None:
                callback(value, kind == "bug")
            else:
                self.problem.emit(value, kind == "bug")
        except Exception as exc:  # noqa: BLE001 - a bug in a handler: shown in the window AND printed in full
            # Without this, Qt would only print the traceback to a terminal, which
            # a window started from the desktop does not have (14.2.1).
            traceback.print_exc(file=sys.stderr)
            self.problem.emit(f"Showing the result of {label or 'a job'} failed unexpectedly "
                              f"({type(exc).__name__}: {_clamp_text(str(exc), 300)}). "
                              "The details are in the terminal.", True)
        finally:
            if self._pending == 0:
                self.busy_changed.emit(False)
