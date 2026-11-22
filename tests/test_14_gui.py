"""Tests for the window (ytmusic_gui), without a screen, mpv or the internet.

Run from the project folder, with PySide6 installed in your .venv:
    python tests/test_14_gui.py

Qt runs "offscreen" (nothing is drawn). The shared core (ytmusic_cli.services)
is replaced by scripted stand-ins, so these tests check the WINDOW: that it
starts, searches, plays, adds, controls the player, changes the queue, asks
questions in dialogs from background threads, shows text from YouTube only as
plain text, reports every problem, and closes cleanly; and (14.0.1) its
Downloads tab (start, watch, answer, stop) and Logins tab (status, default
login, sign-in, keep, browsers owned by you, log out, auth file).
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

try:
    import PySide6
except ImportError:
    print("SKIP: PySide6 is not installed (pip install --require-hashes -r requirements.lock)")
    sys.exit(0)
SIMULATED = PySide6.__version__.endswith("simulated")      # the workspace's stand-in Qt

from PySide6.QtCore import QTimer, Qt  # noqa: E402
from PySide6.QtGui import QCloseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QLineEdit, QListWidget, QMessageBox  # noqa: E402

from ytmusic_cli import services  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.models import QueueEntry, SearchResult  # noqa: E402

FAILURES = 0
app = QApplication.instance() or QApplication([sys.argv[0]])
_home = Path(tempfile.mkdtemp(prefix="t14gui-"))
_keep: list = []                   # timers must stay alive while they run


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def wait_until(condition, timeout: float = 5.0) -> bool:
    """Let Qt deliver signals (from the background threads) until `condition()` is true."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(condition())


def answer_next_dialog(action) -> None:
    """Answer the next modal dialog with `action(dialog)` (it sets values, then accepts or rejects)."""
    if SIMULATED:
        from PySide6.QtWidgets import DIALOG_SCRIPT
        DIALOG_SCRIPT.append(action)
        return
    timer = QTimer()
    def poll():
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            timer.stop()
            action(dialog)
    timer.timeout.connect(poll)
    timer.start(20)
    _keep.append(timer)


def type_and_ok(text: str):
    """A dialog action: type `text` into the text box, then OK."""
    def act(dialog):
        dialog.findChild(QLineEdit).setText(text)
        dialog.accept()
    return act


def click_yes(dialog) -> None:
    """A dialog action: click Yes in a QMessageBox."""
    if SIMULATED:
        dialog.click(QMessageBox.StandardButton.Yes)
    else:
        dialog.button(QMessageBox.StandardButton.Yes).click()


def click_no(dialog) -> None:
    """A dialog action: click No in a QMessageBox."""
    if SIMULATED:
        dialog.click(QMessageBox.StandardButton.No)
    else:
        dialog.button(QMessageBox.StandardButton.No).click()


# ---- scripted stand-ins for the shared core --------------------------------
CALLS: list = []
HTML_TITLE = "<b>Bold</b><img src=x> & Co"
SONG = SearchResult(type="song", id="AAAAAAAAAAA", title=HTML_TITLE, artists=["Band"],
                    url="https://music.youtube.com/watch?v=AAAAAAAAAAA")
ALBUM = SearchResult(type="album", id="MPREb_abcdefg", title="An Album", artists=["Band"],
                     url="https://music.youtube.com/browse/MPREb_abcdefg")
ARTIST = SearchResult(type="artist", id="UCabcdefghij", title="Band")
QUEUE = [QueueEntry(video_id=v, title=t, artist="Band", target=f"https://music.youtube.com/watch?v={v}",
                    source="remote") for v, t in (("DDDDDDDDDDD", "One"), ("EEEEEEEEEEE", "Two"))]
STATE = {"search": [SONG, ALBUM, ARTIST], "queue": list(QUEUE), "playing": 0,
         "status": services.PlayerStatus(running=False), "fail_search": None}


def fake_search(client, words, kind=None, limit=10):
    CALLS.append(("search", words, kind))
    if STATE["fail_search"]:
        raise STATE["fail_search"]
    return [] if words == "nothing" else list(STATE["search"])


services.startup = lambda outdir: CALLS.append(("startup", outdir))
services.make_client = lambda **kw: "CLIENT"
services.library_root = lambda outdir: _home
services.search = fake_search
services.did_you_mean = lambda client, words, kind=None: [SONG]
services.play_result = lambda client, result: (CALLS.append(("play", result.id)),
                                               services.PlayOutcome(outcome="playing", session_state="started"))[1]
services.queue_add = lambda client, root, target, kind: (CALLS.append(("add", target, kind)),
                                                         services.QueueAddResult([QUEUE[0]], 3, 0))[1]
services.queue_state = lambda root: services.QueueState(list(STATE["queue"]), STATE["playing"])
services.queue_remove = lambda root, n: (CALLS.append(("remove", n)),
                                         services.QueueRemoveResult(STATE["queue"][n - 1], 1, False))[1]
services.queue_clear = lambda root, everything: (CALLS.append(("clear", everything)),
                                                 services.QueueClearResult(2, None, "stopped"))[1]
services.start_queue = lambda root, start: (CALLS.append(("start", start)),
                                            services.QueueStartResult(2, start - 1, True))[1]
services.player_status = lambda details=True: STATE["status"]
services.player_pause = lambda mode="toggle": (CALLS.append(("pause", mode)), True)[1]
services.player_skip = lambda: (CALLS.append("skip"), False)[1]
services.player_back = lambda: (CALLS.append("back"), True)[1]
services.player_quit = lambda: (CALLS.append("quit"), True)[1]
# The Downloads and Logins tabs (14.0.1).
QUESTION = services.DownloadQuestion(7, "exists", f'"{HTML_TITLE}" is already in your library.',
                                     [("replace", "Replace the track"), ("retag", "Re-tag only"),
                                      ("skip", "Do nothing")], True, {"id": 7})
STATE.update(dl_questions=[QUESTION], logins=["none (no login)"], keep=False, user_browsers=False,
             auth=None, saved=["yt"])
services.download_status = lambda: services.DownloadStatus(
    True, ["Background downloader: running", f'  Download thread 1: downloading "{HTML_TITLE}"'],
    ["Recent jobs:", "  Job 1 (album): 3 of 4 ok"], list(STATE["dl_questions"]))
services.start_download = lambda client, target, kind="song", audio_format="m4a": (
    CALLS.append(("download", target, kind, audio_format)), ["Queued job 2: 1 track(s)."])[1]
services.answer_download_question = lambda q, key, apply_all=False: (
    CALLS.append(("answer", q.id, key, apply_all)), STATE["dl_questions"].clear(),
    (True, "Answered. Download thread 3 will carry it out."))[2]
services.stop_downloader = lambda: (CALLS.append("stop downloader"), "Stopping.")[1]
services.login_overview = lambda: ["Cookie folder: /x", f"Saved logins: {', '.join(STATE['saved'])}"]
services.login_choices = lambda: [("none (no login)", "none"), ("saved login 'yt' (keyring)", "keyring:yt"),
                                  ("browser: firefox", "firefox")]
services.login_settings = lambda: services.LoginSettings(STATE["keep"], STATE["user_browsers"],
                                                         STATE["auth"], list(STATE["saved"]))
services.login_use = lambda value, use_for="both": (CALLS.append(("use", value, use_for)),
                                                    f"Default set: {value}")[1]
services.login_signin = lambda: CALLS.append("signin")
services.login_logout = lambda name=None, everything=False: CALLS.append(("logout", name, everything))
services.login_keep = lambda on: (CALLS.append(("keep", on)), STATE.update(keep=on))
services.login_keep_test = lambda: (CALLS.append("keep test"), True)[1]
services.login_user_browsers = lambda on: (CALLS.append(("user browsers", on)), STATE.update(user_browsers=on))
services.login_set_auth_file = lambda path: (CALLS.append(("auth", path)), STATE.update(auth=path),
                                             f"Auth file for album lookups: {path}")[2]

from ytmusic_gui.bridge import QtUI  # noqa: E402
from ytmusic_gui.main_window import MainWindow  # noqa: E402

print("1. start-up")
ui = QtUI()
services.set_ui(ui)
win = MainWindow(ui, outdir=str(_home), auth=None, use_tracker=False)
check("search is disabled until the client is ready", not win.search.search_button.isEnabled())
win.start()
check("start-up runs, then search is enabled",
      wait_until(lambda: win.search.search_button.isEnabled()) and ("startup", str(_home)) in CALLS)
check("the log says it is ready", wait_until(lambda: "Ready." in win.log.toPlainText()))

print("2. searching")
win.search.words.setText("daft punk")
win.search.search_button.click()
check("results appear", wait_until(lambda: win.search.results.count() == 3))
first = win.search.results.item(0)
check("a title that looks like HTML is shown exactly as written", HTML_TITLE in first.text())
check("the result travels with its line", first.data(Qt.ItemDataRole.UserRole) is SONG)
check("labels are plain text", win.search.heading.textFormat() == Qt.TextFormat.PlainText
      and win.player_bar.title_label.textFormat() == Qt.TextFormat.PlainText)
win.search.words.setText("nothing")
win.search.search_button.click()
check("nothing found: 'Did you mean' offers close matches",
      wait_until(lambda: "Did you mean" in win.search.heading.text()) and win.search.results.count() == 1)
STATE["fail_search"] = YTMusicWrapperError("YouTube Music is not answering.")
win.search.words.setText("again")
win.search.search_button.click()
check("an expected problem is reported in the log, marked '!'",
      wait_until(lambda: "! YouTube Music is not answering." in win.log.toPlainText())
      and win.search.heading.text() == "Search failed.")
STATE["fail_search"] = KeyError("oops")
win.search.search_button.click()
check("a bug is reported too (never silent)",
      wait_until(lambda: "failed unexpectedly (KeyError" in win.log.toPlainText()))
check("the search button works again after a failure", wait_until(lambda: win.search.search_button.isEnabled()))
STATE["fail_search"] = None

print("3. play and add")
win.search.words.setText("daft punk")
win.search.search_button.click()
wait_until(lambda: win.search.results.count() == 3)
win.search.results.setCurrentRow(0)
check("a song can be played and added", win.search.play_button.isEnabled() and win.search.add_button.isEnabled())
win.search.play_button.click()
check("Play plays the selected song", wait_until(lambda: ("play", SONG.id) in CALLS))
win.search.results.setCurrentRow(1)
check("an album cannot be played, only added", not win.search.play_button.isEnabled()
      and win.search.add_button.isEnabled())
win.search.add_button.click()
check("Add to queue adds the album by its link, as an album",
      wait_until(lambda: ("add", ALBUM.url, "album") in CALLS))
win.search.results.setCurrentRow(2)
check("an artist can be neither played nor added", not win.search.play_button.isEnabled()
      and not win.search.add_button.isEnabled())

print("4. the player bar")
check("buttons are off while no player runs", not win.player_bar.pause_button.isEnabled())
STATE["status"] = services.PlayerStatus(running=True, playing=True, title="<i>Now</i>", position=0,
                                        count=2, played=30.0, length=60.0)
win.player_bar.refresh()
check("the title, time and progress are shown (title as plain text)",
      wait_until(lambda: win.player_bar.title_label.text() == "<i>Now</i>")
      and win.player_bar.time_label.text() == "0:30 / 1:00" and win.player_bar.progress.value() == 500)
win.player_bar.pause_button.click()
check("Play/Pause pauses and says so", wait_until(lambda: "Paused." in win.log.toPlainText())
      and ("pause", "toggle") in CALLS)
win.player_bar.next_button.click()
check("Next at the last track says so", wait_until(lambda: "already at the last track" in win.log.toPlainText()))
win.player_bar.stop_button.click()
check("Stop closes the player", wait_until(lambda: "Player closed." in win.log.toPlainText()))

print("5. the queue")
win.queue.refresh()
check("the queue is listed with the playing track marked",
      wait_until(lambda: win.queue.entries.count() == 2) and win.queue.entries.item(0).text().startswith(">"))
win.queue.entries.setCurrentRow(1)
win.queue.play_button.click()
check("Play queue starts at the selected entry", wait_until(lambda: ("start", 2) in CALLS))
STATE["queue"] = [QUEUE[1], QUEUE[0]]            # changed elsewhere (e.g. in a terminal)
win.queue.entries.setCurrentRow(0)               # still shows "One" first
win.queue.remove_button.click()
check("Remove refuses when the queue changed in the meantime",
      wait_until(lambda: "queue changed in the meantime" in win.log.toPlainText())
      and not any(c[0] == "remove" for c in CALLS if isinstance(c, tuple)))
wait_until(lambda: win.queue.entries.item(0).text().endswith("Two  [remote]"))
win.queue.entries.setCurrentRow(0)
win.queue.remove_button.click()
check("Remove removes the selected track", wait_until(lambda: ("remove", 1) in CALLS))
answer_next_dialog(click_no)
win.queue.clear_button.click()
wait_until(lambda: False, 0.3)
check("Clear asks first; No changes nothing", ("clear", False) not in CALLS)
answer_next_dialog(click_yes)
win.queue.clear_all_button.click()
check("Clear all after Yes clears everything", wait_until(lambda: ("clear", True) in CALLS))

print("6. questions from background threads")
answers: dict = {}
def ask(kind):
    """Ask through the installed interface from a background thread, like the core does."""
    try:
        if kind == "secret":
            answers[kind] = services.get_ui().ask_secret("Password: ")
        elif kind == "choose":
            answers[kind] = services.get_ui().choose("Fill?", ["a", "b"], on_no_answer="keeping")
        else:
            answers[kind] = services.get_ui().ask_line("Name: ")
    except EOFError:
        answers[kind] = "EOF"
seen_password_box: list = []
def secret_answer(dialog):
    field = dialog.findChild(QLineEdit)
    seen_password_box.append(field.echo if SIMULATED else field.echoMode() == QLineEdit.EchoMode.Password)
    type_and_ok("pw")(dialog)
answer_next_dialog(secret_answer)
t = threading.Thread(target=ask, args=("secret",))
t.start()
check("a password asked from a background thread is answered in a dialog",
      wait_until(lambda: "secret" in answers) and answers["secret"] == "pw")
t.join(2)
check("the password box hides what is typed", seen_password_box in (["Password"], [True]), repr(seen_password_box))
def pick_second(dialog):
    dialog.findChild(QListWidget).setCurrentRow(1)
    dialog.accept()
answer_next_dialog(pick_second)
t = threading.Thread(target=ask, args=("choose",))
t.start()
check("a menu question returns the chosen index", wait_until(lambda: "choose" in answers) and answers["choose"] == 1)
t.join(2)
answer_next_dialog(lambda dialog: dialog.reject())
t = threading.Thread(target=ask, args=("line",))
t.start()
check("Cancel is 'no answer' (EOFError, like Ctrl-D)", wait_until(lambda: "line" in answers) and answers["line"] == "EOF")
t.join(2)
threading.Thread(target=lambda: services.get_ui().say("from a thread", error=True)).start()
check("messages from background threads reach the log",
      wait_until(lambda: "! from a thread" in win.log.toPlainText()))

print("7. the Downloads tab (14.0.1)")
from PySide6.QtWidgets import QCheckBox  # noqa: E402
check("the window has three tabs: Listen, Downloads (with the waiting count), Logins",
      wait_until(lambda: win.tabs.tabText(1) == "Downloads (1)")
      and [win.tabs.tabText(i) for i in (0, 2)] == ["Listen", "Logins"],
      ", ".join(win.tabs.tabText(i) for i in range(win.tabs.count())))
check("the downloader's state is shown as plain text (a title with HTML stays text)",
      HTML_TITLE in win.downloads.state.toPlainText() and "Recent jobs:" in win.downloads.state.toPlainText())
check("the waiting question is listed", win.downloads.questions.count() == 1
      and win.downloads.questions.item(0).text() == QUESTION.text)
win.downloads.target.setText("https://music.youtube.com/playlist?list=PLx")
win.downloads.kind.setCurrentIndex(2)
win.downloads.audio_format.setCurrentIndex(2)
win.downloads.download_button.click()
check("Download queues what is typed, with the chosen kind and format",
      wait_until(lambda: ("download", "https://music.youtube.com/playlist?list=PLx", "playlist", "mp3") in CALLS)
      and wait_until(lambda: "Queued job 2" in win.log.toPlainText()))
win.search.results.setCurrentRow(1)                     # the album result
win.search.download_button.click()
check("the search panel's Download hands the album to the Downloads tab",
      wait_until(lambda: ("download", ALBUM.url, "album", "mp3") in CALLS), str(CALLS[-3:]))
win.search.results.setCurrentRow(2)                     # an artist
check("Download is off for an artist", not win.search.download_button.isEnabled())
def answer_retag_for_all(dialog):
    dialog.findChild(QListWidget).setCurrentRow(1)
    dialog.findChild(QCheckBox).setChecked(True)
    dialog.accept()
win.downloads.questions.setCurrentRow(0)
answer_next_dialog(answer_retag_for_all)
win.downloads.answer_button.click()
check("Answer sends the chosen answer, saved for the same problem when ticked",
      wait_until(lambda: ("answer", 7, "retag", True) in CALLS), str(CALLS[-3:]))
check("after answering, the list and the tab title update",
      wait_until(lambda: win.tabs.tabText(1) == "Downloads" and win.downloads.questions.count() == 0))
answer_next_dialog(click_no)
win.downloads.stop_button.click()
answer_next_dialog(click_yes)
win.downloads.stop_button.click()
check("Stop downloader asks first; No does nothing, Yes stops it",
      wait_until(lambda: CALLS.count("stop downloader") == 1) and "Stopping." in win.log.toPlainText())

print("8. the Logins tab (14.0.1)")
logins = win.logins
check("the status and the logins to choose from are shown",
      wait_until(lambda: "Cookie folder: /x" in logins.status.toPlainText() and logins.choices.count() == 3))
logins.choices.setCurrentIndex(1)
logins.use_for.setCurrentIndex(2)
logins.use_button.click()
check("Use sets the chosen login for the chosen use", wait_until(lambda: ("use", "keyring:yt", "mpv") in CALLS))
check("... and the chosen login stays selected after the refresh",
      wait_until(lambda: logins.choices.currentData() == "keyring:yt"))
logins.signin_button.click()
check("Sign in runs the browser sign-in on the logins thread", wait_until(lambda: "signin" in CALLS))
logins.keep_box.click()
check("ticking 'hold the password' turns it on", wait_until(lambda: ("keep", True) in CALLS)
      and wait_until(lambda: logins.keep_box.isChecked()))
logins.keep_test_button.click()
check("Test runs the self-test and reports it", wait_until(lambda: "self-test passed" in win.log.toPlainText()))
answer_next_dialog(click_no)
logins.user_browsers_box.click()
check("allowing browsers owned by you asks first; No leaves it off",
      wait_until(lambda: not logins.user_browsers_box.isChecked()) and ("user browsers", True) not in CALLS)
def pick_all(dialog):
    dialog.findChild(QListWidget).setCurrentRow(1)         # after the one saved login
    dialog.accept()
answer_next_dialog(pick_all)
answer_next_dialog(click_yes)
logins.logout_button.click()
check("Log out: pick 'every login', confirm, and everything is deleted",
      wait_until(lambda: ("logout", None, True) in CALLS))
if SIMULATED:
    from PySide6.QtWidgets import QFileDialog
    QFileDialog.ANSWER = (str(_home / "browser.json"), "")
    logins.auth_choose_button.click()
    check("Choose file saves the auth file for album lookups",
          wait_until(lambda: ("auth", str(_home / "browser.json")) in CALLS)
          and wait_until(lambda: "browser.json" in logins.auth_label.text()))
    logins.auth_forget_button.click()
    check("Forget removes it again", wait_until(lambda: ("auth", None) in CALLS)
          and wait_until(lambda: logins.auth_label.text().endswith(": none")))
picks: dict = {}
def sign_in_menu():
    """A sign-in's browser menu, asked from a background thread like the core does."""
    try:
        picks["menu"] = services.get_ui().pick("Which browser?", ["Firefox", "Chromium"], default=2)
    except YTMusicWrapperError as exc:
        picks["menu"] = str(exc)
answer_next_dialog(lambda dialog: dialog.accept())
t = threading.Thread(target=sign_in_menu)
t.start()
check("a sign-in menu from a background thread is a dialog; its default is selected",
      wait_until(lambda: "menu" in picks) and picks["menu"] == 1, repr(picks))
t.join(2)
picks.clear()
answer_next_dialog(lambda dialog: dialog.reject())
t = threading.Thread(target=sign_in_menu)
t.start()
check("Cancel in a sign-in menu stops the sign-in (nothing was changed)",
      wait_until(lambda: "menu" in picks) and "nothing was changed" in str(picks["menu"]))
t.join(2)
check("the window can show the sign-in's menus", services.get_ui().can_show_menus())

print("9. closing")
answers.clear()
t = threading.Thread(target=ask, args=("line",))
t.start()
time.sleep(0.1)                                 # the question is on its way, unanswered
win.closeEvent(QCloseEvent())
t.join(2)
check("closing answers a waiting question with 'no answer' (nothing hangs)",
      not t.is_alive() and answers.get("line") == "EOF")
check("closing stops the timers", not win.queue._timer.isActive() and not win.player_bar._timer.isActive()
      and not win.downloads._timer.isActive())
check("after closing, questions are not asked any more", not services.get_ui().interactive())

if SIMULATED:
    from PySide6.QtCore import USED
    print("\n  (simulated Qt; Qt names used: " + ", ".join(sorted(USED)) + ")")
print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(FAILURES)
