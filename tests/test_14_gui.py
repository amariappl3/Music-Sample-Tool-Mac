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
import contextlib
import io
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Throw-away home, config and runtime folders: nothing here touches your real
# settings, logins or a window you have open.
_tmp = Path(tempfile.mkdtemp(prefix="t14gui-env-"))
(_tmp / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(_tmp), XDG_CONFIG_HOME=str(_tmp / "cfg"), XDG_RUNTIME_DIR=str(_tmp / "run"))
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

try:
    import PySide6
except ImportError:
    print("SKIP: PySide6 is not installed (pip install --require-hashes -r requirements.lock)")
    sys.exit(0)
SIMULATED = PySide6.__version__.endswith("simulated")      # the workspace's stand-in Qt

from PySide6.QtCore import QTimer, Qt  # noqa: E402
from PySide6.QtGui import QCloseEvent, QColor  # noqa: E402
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
    OPTS.update(search_limit=limit)
    if STATE["fail_search"]:
        raise STATE["fail_search"]
    return [] if words == "nothing" else list(STATE["search"])


services.startup = lambda outdir: CALLS.append(("startup", outdir))
services.make_client = lambda **kw: "CLIENT"
services.library_root = lambda outdir: _home
services.search = fake_search
services.did_you_mean = lambda client, words, kind=None: [SONG]
OPTS: dict = {}                    # the options each action was given last (14.1.0)
services.play_result = lambda client, result, **kw: (CALLS.append(("play", result.id)), OPTS.update(play=kw),
                                                     services.PlayOutcome(outcome="playing",
                                                                          session_state="started"))[2]
services.queue_add = lambda client, root, target, kind, index=1, limit=100, **kw: (
    CALLS.append(("add", target, kind)), OPTS.update(add=dict(index=index, limit=limit, **kw)),
    services.QueueAddResult([QUEUE[0]], 3, 0))[2]
services.queue_state = lambda root: services.QueueState(list(STATE["queue"]), STATE["playing"],
                                                       STATE.get("shuffle_saved", False))
services.queue_shuffle = lambda root, undo=False: (
    CALLS.append(("shuffle", undo)),
    services.QueueShuffleResult(list(STATE["queue"]), undo, "reordered", 1 if undo else 0, 0))[1]
def _fake_queue_remove(root, n, *, expected_video_id=None):
    """Like the real queue_remove: refuses, inside the queue's lock, when entry N is not the track the window saw."""
    if expected_video_id is not None and STATE["queue"][n - 1].video_id != expected_video_id:
        raise YTMusicWrapperError("The queue changed in the meantime; nothing was removed. Select the track again.")
    CALLS.append(("remove", n))
    return services.QueueRemoveResult(STATE["queue"][n - 1], 1, False)


services.queue_remove = _fake_queue_remove
services.queue_clear = lambda root, everything: (CALLS.append(("clear", everything)),
                                                 services.QueueClearResult(2, None, "stopped"))[1]
services.start_queue = lambda root, start, **kw: (CALLS.append(("start", start)), OPTS.update(start=kw),
                                                  services.QueueStartResult(2, start - 1, True))[2]
services.player_status = lambda details=True: STATE["status"]
services.player_pause = lambda mode="toggle": (CALLS.append(("pause", mode)), True)[1]
services.player_skip = lambda: (CALLS.append("skip"), False)[1]
services.player_back = lambda: (CALLS.append("back"), True)[1]
services.player_quit = lambda: (CALLS.append("quit"), True)[1]
services.player_seek = lambda seconds: (CALLS.append(("seek", seconds)), seconds)[1]
# "In library": the song is downloaded (14.2.0).
services.in_library = lambda client, results: {r.id for r in results if r.id == SONG.id}
# The Downloads and Logins tabs (14.0.1).
QUESTION = services.DownloadQuestion(7, "exists", f'"{HTML_TITLE}" is already in your library.',
                                     [("nothing", "Do nothing (keep the file exactly as downloaded)"),
                                      ("youtube", "Re-tag with YouTube's metadata"),
                                      ("custom", "Enter custom metadata"),
                                      ("replace", "Replace the track (download it again)")], True, {"id": 7})
STATE.update(dl_questions=[QUESTION], logins=["none (no login)"], keep=False, user_browsers=False,
             auth=None, saved=["yt"])
services.download_status = lambda: services.DownloadStatus(
    True, ["Background downloader: running", f'  Download thread 1: downloading "{HTML_TITLE}"'],
    ["Recent jobs:", "  Job 1 (album): 3 of 4 ok"], list(STATE["dl_questions"]))
services.start_download = lambda client, target, kind="song", audio_format="m4a", **kw: (
    CALLS.append(("download", target, kind, audio_format)), OPTS.update(download=kw),
    ["Queued job 2: 1 track(s)."])[2]
services.answer_download_question = lambda q, key, apply_all=False, tags=None: (
    CALLS.append(("answer", q.id, key, apply_all)), STATE["dl_questions"].clear(),
    (True, "Answered. Download thread 3 will carry it out."))[2]
services.stop_downloader = lambda: (CALLS.append("stop downloader"), "Stopping.")[1]
services.login_overview = lambda: ["Cookie folder: /x", f"Saved logins: {', '.join(STATE['saved'])}"]
services.login_choices = lambda: [("none (no login)", "none"), ("saved login 'yt' (keyring)", "keyring:yt"),
                                  ("browser: firefox", "firefox")]
STATE["legacy"] = []
services.login_settings = lambda: services.LoginSettings(STATE["keep"], STATE["user_browsers"],
                                                         STATE["auth"], list(STATE["saved"]), ["main"],
                                                         list(STATE["legacy"]))
services.login_encrypt_old = lambda: (CALLS.append(("encrypt old",)), STATE["legacy"].clear(), 0)[2]
services.login_import = lambda path, name=None, force=False, use_for=None: CALLS.append(
    ("import", path, name, force, use_for))
services.login_folder = lambda path=None: CALLS.append(("folder", path))
services.login_remove_profile = lambda name: CALLS.append(("remove profile", name))
services.last_search = lambda client: services.LastSearch("old words", None, [SONG])
services.lookup = lambda client, what, target, limit=None: (CALLS.append(("lookup", what, target, limit)),
                                                            f'{{"title": "{HTML_TITLE}"}}')[1]
services.suggest = lambda client, words: (CALLS.append(("suggest", words)), ["daft punk", "daft punk live"])[1]
services.charts = lambda client, country="US": (CALLS.append(("charts", country)), '{"countries": []}')[1]
# 14.3.1: links, lookups and charts as rows; the saved download format.
TRACK2 = SearchResult(type="song", id="TTTTTTTTTTT", title="Track Two", artists=["Band"],
                      url="https://music.youtube.com/watch?v=TTTTTTTTTTT")
PLAYLIST_LISTING = services.Listing("playlist", HTML_TITLE, "Playlist · 2 track(s) shown",
                                    "https://music.youtube.com/playlist?list=PLabcdefgh", "playlist",
                                    [SONG, TRACK2], 1)
ARTIST_LISTING = services.Listing("artist", "Band", "Artist", ARTIST.url, "", [SONG, ALBUM])
STATE["format"] = "m4a"


def fake_open_link(client, text, limit=100):
    CALLS.append(("open", text, limit))
    if "UC" in text:
        return ARTIST_LISTING
    if "nope" in text:
        raise services.YTMusicWrapperError("No such playlist.")
    return PLAYLIST_LISTING


services.open_link = fake_open_link
services.lookup_listing = lambda client, what, target, limit=None: (
    CALLS.append(("lookup rows", what, target, limit)), PLAYLIST_LISTING)[1]
services.charts_listing = lambda client, country="US": (
    CALLS.append(("chart rows", country)), services.Listing("charts", f"Charts: {country}", "2 entries", "", "",
                                                            [SONG, ARTIST]))[1]
services.download_format_default = lambda: STATE["format"]
STATE["quality"] = {"mp3": "320k"}
services.download_quality_default = lambda fmt: STATE["quality"].get(fmt, {"flac": "16bit"}.get(fmt, "auto"))
services.set_download_quality_default = lambda fmt, q: (CALLS.append(("default quality", fmt, q)),
                                                        STATE["quality"].update({fmt: q}),
                                                        f"{fmt} downloads now use quality {q}.")[2]
services.set_download_format_default = lambda fmt: (CALLS.append(("default format", fmt)),
                                                    STATE.update(format=fmt), f"Downloads now use {fmt}.")[2]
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

print("3b. playing a song also queues it (15.0.0)")
QUEUE_EMITTED: list[int] = []
win.search.queue_changed.connect(lambda: QUEUE_EMITTED.append(1))
REAL_PLAY = services.play_result


def play_gives(outcome) -> None:
    """Make the next play return `outcome`."""
    services.play_result = lambda client, result, **kw: (CALLS.append(("play", result.id)), OPTS.update(play=kw),
                                                         outcome)[2]


def double_click_song() -> str:
    """Double-click the first row (the song) and return the status line once the play has finished."""
    win.statusBar().clearMessage()
    win.search.results.setCurrentRow(0)
    win.search.results.itemDoubleClicked.emit(win.search.results.item(0))
    wait_until(lambda: "Another track" in win.statusBar().currentMessage()
               or "Playing" in win.statusBar().currentMessage() or "playing, but" in win.statusBar().currentMessage())
    return win.statusBar().currentMessage()


play_gives(services.PlayOutcome(outcome="queued", session_state="reused", queued_at=3, queue_size=5))
shown = double_click_song()
check("double-click while another track plays: it plays next, with its number in the queue",
      "plays next" in shown and "number 3 in the queue" in shown, shown)
check("... the Queue page is told to refresh, and the song was asked to go into the queue",
      bool(QUEUE_EMITTED) and OPTS["play"].get("add_to_queue") is True, str(OPTS.get("play")))
QUEUE_EMITTED.clear()
play_gives(services.PlayOutcome(outcome="playing", session_state="started", queued_at=1, queue_size=1))
shown = double_click_song()
check("double-click with nothing playing: playing, number 1 in the queue",
      shown.startswith("Playing") and "number 1 in the queue" in shown and bool(QUEUE_EMITTED), shown)
QUEUE_EMITTED.clear()
play_gives(services.PlayOutcome(outcome="playing", session_state="started",
                                queue_problem="it could not be added to the saved queue (OSError: disk full)"))
shown = double_click_song()
check("a queue that could not be saved is said out loud, not hidden behind 'Playing'",
      "playing, but it could not be added to the saved queue" in shown and not QUEUE_EMITTED, shown)
check("the Play options in 'More options' include 'only play' (--no-queue)", win.search.no_queue.isEnabled()
      and not win.search.no_queue.isChecked())
win.search.no_queue.setChecked(True)
play_gives(services.PlayOutcome(outcome="playing", session_state="started"))
shown = double_click_song()
check("with it ticked, the play is asked not to add the song to the queue",
      OPTS["play"].get("add_to_queue") is False and "in the queue" not in shown, f"{OPTS.get('play')} {shown}")
win.search.no_queue.setChecked(False)
services.play_result = REAL_PLAY
print("")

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
STATE["shuffle_saved"] = False
win.queue.refresh()
wait_until(lambda: False, 0.3)
check("Undo shuffle is off while there is no shuffle to undo; Shuffle is on",
      not win.queue.undo_shuffle_button.isEnabled() and win.queue.shuffle_button.isEnabled())
win.queue.shuffle_button.click()
check("Shuffle shuffles (no question first) and says how to undo",
      wait_until(lambda: ("shuffle", False) in CALLS)
      and wait_until(lambda: "Undo shuffle puts the order back" in win.log.toPlainText()))
STATE["shuffle_saved"] = True
win.queue.refresh()
check("... then Undo shuffle is on", wait_until(lambda: win.queue.undo_shuffle_button.isEnabled()))
win.queue.undo_shuffle_button.click()
check("Undo shuffle puts the order back and says what was added since",
      wait_until(lambda: ("shuffle", True) in CALLS)
      and wait_until(lambda: "1 added since stay at the end" in win.log.toPlainText()))
STATE["shuffle_saved"] = False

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
check("the sidebar lists Listen, Downloads (with the waiting count), Logins",
      wait_until(lambda: win.sidebar.text(1) == "Downloads (1)")
      and [win.sidebar.text(i) for i in (0, 2)] == ["Listen", "Logins"],
      ", ".join(win.sidebar.text(i) for i in range(5)))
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
check("the search panel's Download hands the album to the Downloads tab, in the saved default format "
      "(a picked format was for one download only; 14.3.1)",
      wait_until(lambda: ("download", ALBUM.url, "album", None) in CALLS)
      and win.downloads.audio_format.currentIndex() == 0, str(CALLS[-3:]))
d = win.downloads
check("the format box starts with the saved default", d.audio_format.itemText(0) == "Default (m4a)"
      and not d.default_button.isEnabled())
check("... and offers every format, flac and wav too",
      [d.audio_format.itemData(i) for i in range(1, d.audio_format.count())] == list(services.AUDIO_FORMATS))
d.audio_format.setCurrentIndex(d.audio_format.findData("flac"))
check("Make default is offered for a picked format", d.default_button.isEnabled())
d.default_button.click()
check("Make default saves it (download --default-format) and the box shows the new default",
      wait_until(lambda: ("default format", "flac") in CALLS)
      and wait_until(lambda: d.audio_format.itemText(0) == "Default (flac)" and d.audio_format.currentIndex() == 0))
# 14.3.2: the quality box follows the format in use.
check("the quality box offers the format in use's choices (flac: a bit depth)",
      [d.audio_quality.itemData(i) for i in range(1, d.audio_quality.count())] == ["auto", "16bit", "24bit"]
      and d.audio_quality.itemText(0) == "Default (16bit)")
d.audio_format.setCurrentIndex(d.audio_format.findData("mp3"))
check("... mp3: bitrates, and mp3's own saved default", d.audio_quality.itemText(0) == "Default (320k)"
      and d.audio_quality.findData("128k") > 0 and d.audio_quality.findData("16bit") < 0)
d.audio_format.setCurrentIndex(d.audio_format.findData("best"))
check("... best has no quality: the box is off", not d.audio_quality.isEnabled())
d.audio_format.setCurrentIndex(d.audio_format.findData("mp3"))
d.audio_quality.setCurrentIndex(d.audio_quality.findData("192k"))
d.target.setText("https://music.youtube.com/watch?v=QQQQQQQQQQQ")
d.kind.setCurrentIndex(0)
d.download_button.click()
check("a picked format and quality go to that download only; both boxes go back to the defaults",
      wait_until(lambda: ("download", "https://music.youtube.com/watch?v=QQQQQQQQQQQ", "song", "mp3") in CALLS)
      and wait_until(lambda: OPTS.get("download", {}).get("audio_quality") == "192k")
      and d.audio_format.currentIndex() == 0 and d.audio_quality.currentIndex() == 0, str(OPTS.get("download")))
d.audio_quality.setCurrentIndex(d.audio_quality.findData("24bit"))
d.default_button.click()
check("Make default with only a quality picked saves it for the default format (flac)",
      wait_until(lambda: ("default quality", "flac", "24bit") in CALLS)
      and wait_until(lambda: d.audio_quality.itemText(0) == "Default (24bit)"))
STATE["clash"] = None
d.target.clear()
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
      wait_until(lambda: ("answer", 7, "youtube", True) in CALLS), str(CALLS[-3:]))
check("after answering, the list and the sidebar's count update",
      wait_until(lambda: win.sidebar.text(1) == "Downloads" and win.downloads.questions.count() == 0))
answer_next_dialog(click_no)
win.downloads.stop_button.click()
# No: nothing may run. Give a wrongly started stop time to show up before saying so.
no_did_nothing = not wait_until(lambda: CALLS.count("stop downloader") > 0, 0.3)
answer_next_dialog(click_yes)
win.downloads.stop_button.click()
# The stop runs on the work thread first; its "Stopping." reaches the log a moment
# later, through a Qt signal. Wait for both together: checking the log only once,
# right after the stop ran, lost that race on a real display (14.2.0, check U3).
check("Stop downloader asks first; No does nothing, Yes stops it",
      no_did_nothing and wait_until(lambda: CALLS.count("stop downloader") == 1
                                    and "Stopping." in win.log.toPlainText()),
      f"after No: {'nothing ran' if no_did_nothing else 'a stop ran'}; stops: "
      f"{CALLS.count('stop downloader')}; 'Stopping.' in the log: {'Stopping.' in win.log.toPlainText()}")

# ---- saved for later (download --defer / --later / --later-clear) ----------
STATE.update(deferrable=0, later=services.SavedForLater())
services.download_status = lambda: services.DownloadStatus(
    True, ["Background downloader: running"], [], [], STATE["deferrable"])
services.saved_for_later = lambda client: STATE["later"]
services.save_for_later = lambda hours=None: (CALLS.append("save later"), ["Saved 3 track(s) for later."])[1]
services.queue_saved_for_later = lambda client, now=False, login=None, never_ask=False: (
    CALLS.append(("queue saved", now)), ["Queued job 3: 2 track(s)."])[1]
services.clear_saved_for_later = lambda client: (CALLS.append("clear saved"), "Cleared 2 track(s) from the saved-for-later list.")[1]
dl = win.downloads
dl.refresh()
check("nothing failed or saved: the three later buttons are off",
      wait_until(lambda: not dl.later_save_button.isEnabled() and not dl.later_run_button.isEnabled()
                 and not dl.later_clear_button.isEnabled()))
STATE["deferrable"] = 3
STATE["later"] = services.SavedForLater(2, False, 3 * 3600.0, ["Saved for later: 2 track(s); ready in 3 h 0 min."])
dl.refresh()
check("failed tracks the downloader holds turn Save on; a saved list turns Queue and Clear on and is shown",
      wait_until(lambda: dl.later_save_button.isEnabled() and dl.later_run_button.isEnabled()
                 and dl.later_clear_button.isEnabled() and "Saved for later: 2 track(s)" in dl.state.toPlainText()))
dl.later_save_button.click()
check("Save failed for later runs the shared save and shows its answer",
      wait_until(lambda: "save later" in CALLS and "Saved 3 track(s) for later." in win.log.toPlainText()))
answer_next_dialog(click_no)
dl.later_run_button.click()
check("Queue before the wait is over asks first; No queues nothing",
      not wait_until(lambda: ("queue saved", True) in CALLS or ("queue saved", False) in CALLS, 0.3))
answer_next_dialog(click_yes)
dl.later_run_button.click()
check("... Yes queues it anyway (now=True) and shows the job",
      wait_until(lambda: ("queue saved", True) in CALLS and "Queued job 3" in win.log.toPlainText()))
STATE["later"] = services.SavedForLater(2, True, 0.0, ["Saved for later: 2 track(s); ready: Queue saved downloads now."])
dl.refresh()
wait_until(lambda: "ready: Queue saved" in dl.state.toPlainText())
dl.later_run_button.click()
check("a saved list whose wait is over is queued without asking (now=False)",
      wait_until(lambda: ("queue saved", False) in CALLS))
answer_next_dialog(click_no)
dl.later_clear_button.click()
check("Clear asks first; No clears nothing",
      not wait_until(lambda: "clear saved" in CALLS, 0.3))
answer_next_dialog(click_yes)
dl.later_clear_button.click()
check("... Yes clears the list", wait_until(lambda: "clear saved" in CALLS and "Cleared 2 track(s)" in win.log.toPlainText()))
STATE["deferrable"] = 0
STATE["later"] = services.SavedForLater()
dl.refresh()
wait_until(lambda: not dl.later_save_button.isEnabled())

# ---- podcast episode order in the window (download --order) ----------------
check("the Downloads tab offers newest / oldest first for podcasts",
      [dl.order.itemData(i) for i in range(dl.order.count())] == ["newest", "oldest"])
dl.order.setCurrentIndex(dl.order.findData("oldest"))
dl.kind.setCurrentIndex(dl.kind.findData("podcast"))
dl.target.setText("MPSPPLabcdefghij")
dl.download_button.click()
check("a podcast download sends the picked order (oldest)",
      wait_until(lambda: OPTS.get("download", {}).get("order") == "oldest"), str(OPTS.get("download")))
dl.kind.setCurrentIndex(dl.kind.findData("album"))
dl.target.setText("MPREb_abcdefg")
dl.download_button.click()
check("an album download sends no order (the box is ignored)",
      wait_until(lambda: "order" in OPTS.get("download", {}) and OPTS["download"]["order"] is None), str(OPTS.get("download")))
dl.kind.setCurrentIndex(0)
dl.order.setCurrentIndex(0)
dl.target.clear()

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

print("9. every terminal option reaches the core (14.1.0)")
check("the window's one login (sidebar) offers the saved logins once the Logins page has read them",
      wait_until(lambda: win.sidebar.login.count() == 4), str(win.sidebar.login.count()))
check("... and the panels have no login lists of their own any more (14.2.0)",
      not any(hasattr(panel, "login") for panel in (win.search, win.queue, win.downloads)))
check("... anonymous first is its default", win.sidebar.login.value() is None)
win.search.limit.setValue(40)
win.search.words.setText("abc\x1b[31m\u202e")             # escape codes and a direction mark
win.search.search_button.click()
check("search: --limit, and what was typed is cleaned of control characters",
      wait_until(lambda: OPTS.get("search_limit") == 40) and ("search", "abc[31m", None) in CALLS,
      str(CALLS[-2:]))
wait_until(lambda: win.search.results.count() == 3)
win.search.options.toggle.click()
check("More options opens", win.search.options.body.isVisible() if SIMULATED else True)
win.search.video.setChecked(True)
win.search.skip_current.setChecked(True)
win.search.pause_at_start.setChecked(True)
win.sidebar.login.setCurrentIndex(win.sidebar.login.findData("keyring:yt"))
win.search.results.setCurrentRow(0)
win.search.play_button.click()
check("play: --video, --skip-current, --pause-at-start and --cookies are passed (and the queue is on)",
      wait_until(lambda: OPTS.get("play") == {"video": True, "skip_current": True,
                                              "pause_at_start": True, "login": "keyring:yt",
                                              "add_to_queue": True}),
      str(OPTS.get("play")))
win.search.album_fill.setCurrentIndex(win.search.album_fill.findData("search"))
win.search.playlist_limit.setValue(50)
win.search.results.setCurrentRow(1)
win.search.add_button.click()
check("queue add: --album-fill and --limit are passed",
      wait_until(lambda: OPTS.get("add") == {"index": 1, "limit": 50, "album_fill": "search"}),
      str(OPTS.get("add")))
win.queue.add_target.setText("daft punk")
win.queue.add_kind.setCurrentIndex(0)
win.queue.add_index.setValue(3)
win.queue.add_button.click()
check("queue add TARGET --kind --index from the queue's options",
      wait_until(lambda: ("add", "daft punk", "song") in CALLS and OPTS["add"]["index"] == 3), str(OPTS.get("add")))
win.queue.no_clear.setChecked(True)
win.queue.video.setChecked(True)
win.sidebar.login.setCurrentIndex(win.sidebar.login.findData("none"))
win.queue.entries.setCurrentRow(0)
win.queue.play_button.click()
check("queue play: --no-clear, --video and --cookies none are passed",
      wait_until(lambda: OPTS.get("start") == {"video": True, "no_clear": True, "login": "none"}),
      str(OPTS.get("start")))
d = win.downloads
d.index.setValue(2)
d.limit.setValue(30)
d.album_fill.setCurrentIndex(d.album_fill.findData("playlist"))
d.keep_video.setChecked(True)
d.replace.setChecked(True)
d.never_ask.setChecked(True)
win.sidebar.login.setCurrentIndex(win.sidebar.login.findData("firefox"))
d.target.setText("some song")
d.kind.setCurrentIndex(0)
d.download_button.click()
check("download: --index, --limit, --album-fill, --video, --no-skip-existing, --yes, --cookies",
      wait_until(lambda: OPTS.get("download") == {"audio_quality": None,
                                                  "index": 2,
                                                  "limit": 30,
                                                  "album_fill": "playlist",
                                                  "video": True, "skip_existing": False,
                                                  "never_ask": True, "login": "firefox", "order": None}),
      str(OPTS.get("download")))
win.search.last_button.click()
check("Last search shows the saved results (--use-last / --from-cache)",
      wait_until(lambda: "Last search" in win.search.heading.text() and win.search.results.count() == 1),
      win.search.heading.text())

# 14.3.1: a link in the search box lists what it holds; Open, Back, Add all.
s = win.search
s.words.setText("https://music.youtube.com/playlist?list=PLabcdefgh")
s.search_button.click()
check("a link in the search box is opened, not searched for (its tracks as rows)",
      wait_until(lambda: ("open", "https://music.youtube.com/playlist?list=PLabcdefgh",
                          s.playlist_limit.value()) in CALLS)
      and wait_until(lambda: s.results.count() == 2)
      and not any(c[:2] == ("search", "https://music.youtube.com/playlist?list=PLabcdefgh")
                  for c in CALLS if isinstance(c, tuple)))
check("... with Add all / Download all for the whole playlist, and no Back (nothing before it)",
      not s.view.add_all_button.isHidden() and s.view.back_button.isHidden())
s.words.setText("https://music.youtube.com/playlist?list=nope")
s.search_button.click()
check("a link that does not open is reported, and the list is kept",
      wait_until(lambda: "No such playlist." in win.log.toPlainText()) and s.results.count() == 2)
s.words.setText("daft")
s.search_button.click()
wait_until(lambda: "result(s) for 'daft'" in s.heading.text())
s.results.setCurrentRow(1)                              # the album
check("Open is offered for an album", s.open_button.isEnabled() and s.add_button.isEnabled())
s.results.itemDoubleClicked.emit(s.results.currentItem())
check("double-clicking an album opens it (14.3.1; it used to add it)",
      wait_until(lambda: any(c[:2] == ("open", ALBUM.url) for c in CALLS if isinstance(c, tuple)))
      and wait_until(lambda: s.results.count() == 2 and HTML_TITLE in s.heading.text()))
s.view.back_button.click()
check("Back returns to the search results", "result(s) for 'daft'" in s.heading.text()
      and s.results.count() == 3)
s.words.clear()

print("10. the Browse and Help tabs (14.1.0)")
b = win.browse
check("the pages: Listen, Downloads, Logins, Browse, Convert, Help",
      [win.sidebar.text(i).split(" (")[0] for i in range(win.sidebar.pages.count())]
      == ["Listen", "Downloads", "Logins", "Browse", "Convert", "Help"] and win.pages.count() == 6)
b.what.setCurrentIndex(b.what.findData("playlist"))
check("playlist offers --limit (default 100)", b.limit.isEnabled() and b.limit.value() == 100)
b.limit.setValue(7)
b.target.setText("PLabc")
b.lookup_button.click()
check("Look up runs playlist ID --limit N and lists the tracks as rows (14.3.1)",
      wait_until(lambda: ("lookup rows", "playlist", "PLabc", 7) in CALLS)
      and wait_until(lambda: b.view.results.count() == 2) and b.area.currentWidget() is b.view)
check("... the heading names it in plain text, and says what was not playable",
      HTML_TITLE in b.view.heading.text() and "1 not playable" in b.view.heading.text())
check("... Add all and Download all are offered for a whole playlist",
      not b.view.add_all_button.isHidden() and b.view.add_all_button.isEnabled())
b.view.add_all_button.click()
check("Add all queues the whole playlist as one item", wait_until(
    lambda: ("add", PLAYLIST_LISTING.target, "playlist") in CALLS),
    str(CALLS[-3:]))
b.view.download_all_button.click()
check("Download all downloads the whole playlist", wait_until(
    lambda: ("download", PLAYLIST_LISTING.target, "playlist", None) in CALLS), str(CALLS[-3:]))
b.view.results.setCurrentRow(1)
b.view.play_button.click()
check("Play on a Browse row plays it (the Listen page's options)", wait_until(lambda: ("play", TRACK2.id) in CALLS))
b.raw.setChecked(True)
b.lookup_button.click()
check("'Show the raw answer' gives the terminal's text, as plain text",
      wait_until(lambda: ("lookup", "playlist", "PLabc", 7) in CALLS)
      and wait_until(lambda: HTML_TITLE in b.answer.toPlainText()) and b.area.currentWidget() is b.answer)
b.raw.setChecked(False)
b.what.setCurrentIndex(b.what.findData("lyrics"))
check("lyrics takes no --limit", not b.limit.isEnabled())
b.lookup_button.click()
check("lyrics stay text", wait_until(lambda: ("lookup", "lyrics", "PLabc", None) in CALLS)
      and b.area.currentWidget() is b.answer)
b.words.setText("daft")
b.suggest_button.click()
check("Suggest lists the suggestions", wait_until(lambda: b.suggestions.count() == 2)
      and b.suggestions.item(1).text() == "daft punk live")
b.suggestions.itemDoubleClicked.emit(b.suggestions.item(1))
check("double-clicking a suggestion searches for it on the Listen page",
      wait_until(lambda: ("search", "daft punk live", None) in CALLS)
      and win.pages.currentIndex() == 0, str(CALLS[-2:]))
win.sidebar.select(3)
b.country.setText("gb")
b.charts_button.click()
check("Charts --country lists rows", wait_until(lambda: ("chart rows", "gb") in CALLS)
      and wait_until(lambda: b.view.results.count() == 2))
check("... a chart is not one whole thing: no Add all", b.view.add_all_button.isHidden())
b.view.results.setCurrentRow(1)                         # the artist
check("Open is offered for an artist; Play, Add and Download are not",
      b.view.open_button.isEnabled() and not b.view.play_button.isEnabled()
      and not b.view.add_button.isEnabled())
b.view.results.itemDoubleClicked.emit(b.view.results.currentItem())
check("double-clicking an artist opens the artist's page here",
      wait_until(lambda: any(c[:2] == ("open", ARTIST.id) for c in CALLS if isinstance(c, tuple)))
      and wait_until(lambda: b.view.heading.text().startswith("Band")))
check("... and Back returns to the charts", not b.view.back_button.isHidden())
b.view.back_button.click()
check("Back shows the earlier list again", b.view.heading.text().lower().startswith("charts: gb")
      and b.view.listing is not None and b.view.listing.kind == "charts"
      and b.view.results.count() == 2 and b.view.back_button.isHidden(),
      f"{b.view.heading.text()!r} {b.view.results.count()} {b.view.back_button.isHidden()}")
h = win.help
check("Help shows the overview first, as `help` does", "QUICK START" in h.text.toPlainText())
h.topic.setCurrentIndex(h.topic.findData("cookies"))
check("... and every topic", "ANONYMOUS FIRST" in h.text.toPlainText())
h.topic.setCurrentIndex(h.topic.count() - 1)
check("... and what is terminal-only, and why", "--no-keep-alive" in h.text.toPlainText())

print("11. cookie profiles and settings (14.1.0)")
from PySide6.QtWidgets import QFileDialog  # noqa: E402
from ytmusic_gui import settings as window_settings  # noqa: E402
if SIMULATED:
    QFileDialog.ANSWER = (str(_home / "cookies.txt"), "")
    logins.import_name.setText("main2")
    logins.import_force.setChecked(True)
    logins.import_for.setCurrentIndex(logins.import_for.findData("download"))
    logins.import_button.click()
    check("cookies import PATH --name --force --for",
          wait_until(lambda: ("import", str(_home / "cookies.txt"), "main2", True, "download") in CALLS))
    QFileDialog.FOLDER = str(_home / "profiles")
    logins.folder_change_button.click()
    check("cookies folder PATH", wait_until(lambda: ("folder", str(_home / "profiles")) in CALLS))
logins.folder_default_button.click()
check("cookies folder default", wait_until(lambda: ("folder", "default") in CALLS))
answer_next_dialog(lambda dialog: dialog.accept())       # pick the first (only) profile
answer_next_dialog(click_yes)
logins.remove_button.click()
check("cookies remove NAME (asks first)", wait_until(lambda: ("remove profile", "main") in CALLS))
# 14.4.1: older plain profiles get an "Encrypt older profiles" button, on only when there are some.
check("no older plain profiles: 'Encrypt older profiles' is off", not logins.encrypt_old_button.isEnabled())
STATE["legacy"] = ["old1", "old2"]
logins.refresh()
check("... older plain profiles: it is on", wait_until(lambda: logins.encrypt_old_button.isEnabled()))
answer_next_dialog(click_no)
logins.encrypt_old_button.click()
check("... it asks first; No does nothing", not wait_until(lambda: ("encrypt old",) in CALLS, 1.0))
answer_next_dialog(click_yes)
logins.encrypt_old_button.click()
check("... Yes runs cookies encrypt-old, and the button goes off afterwards",
      wait_until(lambda: ("encrypt old",) in CALLS) and wait_until(lambda: not logins.encrypt_old_button.isEnabled()))
def settings_ok(dialog):
    dialog.outdir.setText(str(_home / "Music2"))
    dialog.tracker.setChecked(False)
    dialog._ok()
answer_next_dialog(settings_ok)
CALLS.clear()
win.settings_action.trigger()
saved_file = _tmp / "cfg" / "ytmusic-cli" / "window.json"
check("Settings: OK saves window.json, private (0600)",
      wait_until(lambda: saved_file.exists()) and saved_file.stat().st_mode & 0o777 == 0o600)
check("... with the library folder and the tracker setting (--outdir, --no-tracker)",
      window_settings.load() == window_settings.WindowSettings(str(_home / "Music2"), False, None),
      repr(window_settings.load()))
check("... and the window reconnects with them", wait_until(lambda: ("startup", str(_home / "Music2")) in CALLS))
def bad_auth(dialog):
    dialog.auth.setText("/tmp/not-yours.json")
    dialog._ok()
    picks["problem"] = dialog.problem.text()
    dialog.reject()
answer_next_dialog(bad_auth)
win.settings_action.trigger()
check("an auth file that fails the --auth checks is not saved, and says why",
      wait_until(lambda: "problem" in picks) and picks["problem"].startswith("Not saved:")
      and window_settings.load().auth is None, picks.get("problem", ""))
saved_file.write_text("[1, 2")
check("a damaged settings file is ignored (defaults), never trusted",
      window_settings.load() == window_settings.WindowSettings())

print("12. hardening of the window (14.1.0)")
import ast  # noqa: E402
from ytmusic_gui import launch  # noqa: E402
launch_saved = launch._running_as_root
launch._running_as_root = lambda: True
err_box = io.StringIO()
with contextlib.redirect_stderr(err_box):
    code = launch.run(outdir=str(_home), auth=None, use_tracker=False)
launch._running_as_root = launch_saved
check("the window refuses to run as root (or through sudo)", code == 1 and "root" in err_box.getvalue())
check("one window: the first takes the lock", launch._take_window_lock())
first_fd = launch._lock_fd
check("... a second one is refused while it is open", not launch._take_window_lock())
os.close(first_fd)
launch._lock_fd = None
check("... and it is free again once the first has ended", launch._take_window_lock())
if launch._lock_fd is not None:
    os.close(launch._lock_fd)
    launch._lock_fd = None
FORBIDDEN = ("QTextBrowser", "QDesktopServices", "openUrl", "setHtml", "appendHtml", "insertHtml",
             "RichText", "QWebEngine", "setOpenExternalLinks(True)")
gui_dir = PROJECT / "ytmusic_gui"
found = [f"{path.name}: {word}" for path in sorted(gui_dir.glob("*.py"))
         for word in FORBIDDEN if word in path.read_text(encoding="utf-8")]
check("no links and no HTML anywhere in the window's code", not found, ", ".join(found))
labels = [f"{path.name}:{node.lineno}" for path in sorted(gui_dir.glob("*.py"))
          for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
          if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "QLabel"
          and path.name != "common.py"]
check("every label is a plain-text label (common.plain_label)", not labels, ", ".join(labels))
tips = [f"{path.name}:{node.lineno}" for path in sorted(gui_dir.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "setToolTip"
        and not (node.args and isinstance(node.args[0], ast.Constant))]
check("every tooltip is fixed text (Qt reads a tooltip that looks like HTML as HTML)", not tips,
      ", ".join(tips))
boxes = [path.name for path in sorted(gui_dir.glob("*.py"))
         if "QMessageBox(" in path.read_text(encoding="utf-8")
         and "setTextFormat(Qt.TextFormat.PlainText)" not in path.read_text(encoding="utf-8")]
check("every message box shows plain text", not boxes, ", ".join(boxes))
from ytmusic_cli import keyring_logins  # noqa: E402
opened_by_window = keyring_logins._unlocked_dir() / "use-0123456789abcdef.txt"
opened_by_window.write_text("# Netscape HTTP Cookie File\n")
keyring_logins._track_unlocked(opened_by_window)

print("13. the look and navigation (14.2.0)")
import json  # noqa: E402
from PySide6.QtGui import QPalette  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QSlider  # noqa: E402
from ytmusic_cli import commands_player  # noqa: E402
from ytmusic_gui import theme, workers  # noqa: E402
from ytmusic_gui.icons import KINDS, make_icon  # noqa: E402
from ytmusic_gui.search_panel import _MARKS_ROLE, IN_LIBRARY, UNAVAILABLE, marks  # noqa: E402
HIGHLIGHT = QPalette.ColorRole.Highlight


def contrast(a: str, b: str) -> float:
    """WCAG 2.1 contrast ratio of two "#rrggbb" colours."""
    def lum(color: str) -> float:
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, bl = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    high, low = sorted((lum(a), lum(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


theme.install(app)
check("theme: Fusion, lavender accent by default",
      app.property("ytmusicStyle") == "fusion"
      and app.palette().color(HIGHLIGHT).name() in ("#6e56cf", "#b9a8f5"))
every = True
for mode, _text in theme.MODES:
    for accent, _text in theme.ACCENTS:
        theme.set_theme(app, mode, accent)
        dark = bool(app.property("ytmusicDark"))
        every &= (app.palette().color(HIGHLIGHT).name() == theme._spec(dark, accent)["accent"].lower()
                  and (mode == "system" or dark == (mode == "dark")))
check("theme: every mode and accent colours the window", every)
low = [f"{accent}/{'dark' if dark else 'light'}: {what} {ratio:.2f}"
       for accent, _text in theme.ACCENTS for dark in (False, True)
       for spec in [theme._spec(dark, accent)]
       for what, ratio in (("text on accent", contrast(spec["on_accent"], spec["accent"])),
                           ("accent on the list", contrast(spec["accent"], spec["base"])),
                           ("accent on alternate rows", contrast(spec["accent"], spec["alternate_base"])),
                           ("kind label", contrast(spec["chip_text"], spec["chip"])),
                           ("body text", contrast(spec["text"], spec["base"])),
                           ("Unavailable mark", contrast(spec["warning"], spec["base"])))
       if ratio < 4.5]
check("theme: every accent passes WCAG AA (4.5:1) in both modes", not low, "; ".join(low))
try:
    theme.set_theme(app, "neon", "lavender")
    refused = False
except ValueError:
    refused = True
check("theme: a value the menu does not offer is refused", refused)
dark_action = next(a for a in win.mode_actions.actions() if a.data() == "dark")
teal_action = next(a for a in win.accent_actions.actions() if a.data() == "teal")
dark_action.trigger()
teal_action.trigger()
check("View > Theme: Dark and Teal apply at once",
      app.property("ytmusicDark") is True and app.palette().color(HIGHLIGHT).name() == "#5eead4")
kept = window_settings.load()
check("... and are kept in window.json", (kept.theme_mode, kept.theme_accent) == ("dark", "teal"))
raw = json.loads(window_settings._path().read_text())
raw["theme_accent"] = "<neon>"
from ytmusic_cli.cookie_files import _atomic_write_private  # noqa: E402
_atomic_write_private(window_settings._path(), json.dumps(raw).encode())
check("a theme value window.json should not hold: the default, and a warning",
      window_settings.load().theme_accent == theme.DEFAULT_ACCENT
      and wait_until(lambda: "theme_accent is not one of" in win.log.toPlainText()))
check("a 14.1.x window.json (no theme, no log setting) loads with the defaults",
      window_settings.WindowSettings().theme_mode == "system" and window_settings.WindowSettings().show_log)
next(a for a in win.mode_actions.actions() if a.data() == "system").trigger()
next(a for a in win.accent_actions.actions() if a.data() == "lavender").trigger()

# The sidebar and the player bar draw icons in the theme's colours. They share one changeEvent
# (ThemedWidget in ytmusic_gui/common.py): a palette change repaints them, other events do not.
if not SIMULATED:
    from PySide6.QtCore import QEvent  # noqa: E402
    from ytmusic_gui.common import ThemedWidget  # noqa: E402
    repainted: list[str] = []
    for name, widget in (("sidebar", win.sidebar), ("player bar", win.player_bar)):
        widget._paint_icons = lambda n=name: repainted.append(n)  # type: ignore[method-assign]
        widget.changeEvent(QEvent(QEvent.Type.PaletteChange))
        widget.changeEvent(QEvent(QEvent.Type.EnabledChange))
        del widget._paint_icons                    # back to the real method for the rest of the run
    check("a palette change repaints the sidebar and the player bar icons; other events do not",
          repainted == ["sidebar", "player bar"], str(repainted))
    check("one shared changeEvent serves both (neither class has its own copy)",
          all(isinstance(w, ThemedWidget) and "changeEvent" not in type(w).__dict__
              for w in (win.sidebar, win.player_bar)))
colors = theme.colors(win)
check("the custom-drawn rows use the theme's colours", colors.accent.name() in ("#6e56cf", "#b9a8f5"))

win.page_actions.actions()[3].trigger()
check("View > Browse (Ctrl+4) shows the Browse page and selects it in the sidebar",
      win.pages.currentIndex() == 3 and win.sidebar.current() == 3)
win.sidebar.select(1)
check("picking a page in the sidebar ticks it in the View menu",
      win.pages.currentIndex() == 1 and win.page_actions.actions()[1].isChecked())
win.focus_search()
check("Ctrl+F goes back to Listen", win.pages.currentIndex() == 0)
shortcut_keys = {a.shortcut().toString() for a in win.findChildren(type(win.settings_action))}
check("the shortcuts are set: Ctrl+1..5, Ctrl+L, Ctrl+, Esc, Ctrl+Left/Right",
      {"Ctrl+1", "Ctrl+6", "Ctrl+L", "Ctrl+,", "Esc", "Ctrl+Left", "Ctrl+Right"} <= shortcut_keys,
      ", ".join(sorted(shortcut_keys)))

win.set_log_visible(False)
check("the log can be hidden, and that is kept",
      not win.log.isVisible() and not window_settings.load().show_log and win.log_button.text() == "Show log")
win.report("a problem while the log is hidden", True)
check("a problem while the log is hidden is counted on the Log button (never missed)",
      win.log_button.text() == "Show log: 1 new problem" and win.log_button.property("problems") is True)
win.log_button.click()
check("the Log button shows the log, with the problem in it",
      win.log_action.isChecked() and win.log_button.text() == "Hide log"
      and "a problem while the log is hidden" in win.log.toPlainText() and window_settings.load().show_log)

gate, ran, got = threading.Event(), [], {}
win.work.submit(lambda: gate.wait(5), lambda v: got.setdefault("running", "done"),
                lambda m, b: got.setdefault("running", m), "Blocker")
win.work.submit(lambda: ran.append("waiting"), lambda v: got.setdefault("waiting", "done"),
                lambda m, b: got.setdefault("waiting", m), "Waiting job")
win.work.submit(lambda: ran.append("kept"), lambda v: got.setdefault("kept", "done"),
                lambda m, b: got.setdefault("kept", m), "Kept job", keep_on_esc=True)
check("the status bar names the job running", wait_until(lambda: "Working: Blocker" in win.busy_label.text()))
win.cancel_action.trigger()
gate.set()
wait_until(lambda: len(got) == 3)
check("Esc: a running play/add/download finishes", got.get("running") == "done", str(got))
check("Esc: a waiting job is dropped, never runs, and says so",
      str(got.get("waiting", "")).startswith(workers.CANCELLED) and "waiting" not in ran, str(got))
check("Esc: start-up (keep_on_esc) is never dropped", got.get("kept") == "done" and "kept" in ran, str(got))
gate2, got2 = threading.Event(), {}
win.work.submit(lambda: (gate2.wait(5), "a result")[1], lambda v: got2.setdefault("v", v),
                lambda m, b: got2.setdefault("v", m), "Lookup", discard_on_esc=True)
wait_until(lambda: "Working: Lookup" in win.busy_label.text())
win.cancel_waiting()
gate2.set()
check("Esc: a running lookup's result is ignored, and that is said",
      wait_until(lambda: "v" in got2) and "result was ignored" in str(got2["v"]), str(got2))
wait_until(lambda: not win.work.busy)
win.cancel_waiting()
check("Esc with nothing waiting says so", "Nothing to cancel." in win.statusBar().currentMessage())
gate3 = threading.Event()
real_search = services.search
services.search = lambda client, words, kind=None, limit=10: (gate3.wait(5), [SONG])[1]
win.search.words.setText("slow words")
win.search.search_button.click()
wait_until(lambda: "Working: Search" in win.busy_label.text())
win.cancel_waiting()
gate3.set()
check("Esc during a search: 'Search cancelled.', and the button works again",
      wait_until(lambda: win.search.heading.text() == "Search cancelled.") and win.search.search_button.isEnabled())
services.search = real_search

win.search.words.setText("daft punk")
win.search.search_button.click()
wait_until(lambda: win.search.results.count() == 3 and "result(s)" in win.search.heading.text())
row0 = win.search.results.item(0)
check("a downloaded song is marked 'In library' (and its row's text says so)",
      row0.data(_MARKS_ROLE) == (IN_LIBRARY,) and row0.text().endswith(f"[{IN_LIBRARY}]"),
      repr(row0.data(_MARKS_ROLE)))
gone = SearchResult(type="song", id="BBBBBBBBBBB", title="Gone", raw={"isAvailable": False})
check("'Unavailable' only when YouTube Music says so",
      marks(gone, set()) == (UNAVAILABLE,) and marks(SONG, set()) == ())
picture = win.search.results.grab()
check("the results draw (two-line rows, kinds, marks) without errors", not picture.isNull())
check("each result row is two lines tall",
      win.search.results.sizeHintForRow(0) >= 2 * win.search.results.fontMetrics().height())
win.search.show_results("zzz", [], [])
check("an empty result list shows a hint", win.search.results.count() == 0
      and win.search.results._hint.startswith("Nothing found"))
check("the empty list (with its hint) draws", not win.search.results.grab().isNull())

pb = win.player_bar
STATE["status"] = services.PlayerStatus(running=True, playing=True, title="Now", position=0, count=2,
                                        played=30.0, length=60.0)
pb.refresh()
check("the bar can be jumped in while a track with a length plays", wait_until(lambda: pb.progress.isEnabled()))
pb.progress.setValue(750)
pb._seek_now()
check("letting go of the bar jumps there (3/4 of 60 s = 45 s)", wait_until(lambda: ("seek", 45.0) in CALLS),
      str(CALLS[-3:]))
wait_until(lambda: not pb._seeking)
pb.progress.triggerAction(QSlider.SliderAction.SliderSingleStepAdd)
check("an arrow key on the bar jumps a moment later, once",
      wait_until(lambda: any(c[0] == "seek" and c[1] != 45.0 for c in CALLS if isinstance(c, tuple))))
wait_until(lambda: not pb._seeking)
pb.progress.setSliderDown(True)
pb.progress.setValue(900)
STATE["status"] = services.PlayerStatus(running=True, playing=True, title="Now", position=0, count=2,
                                        played=6.0, length=60.0)
pb.refresh()
wait_until(lambda: False, 0.4)
check("while you hold the bar, the refresh leaves it where you put it", pb.progress.value() == 900)
seeks_before = sum(1 for c in CALLS if isinstance(c, tuple) and c[0] == "seek")
pb.progress.setSliderDown(False)
check("... and letting go sends exactly one jump",
      wait_until(lambda: sum(1 for c in CALLS if isinstance(c, tuple) and c[0] == "seek") == seeks_before + 1))
STATE["status"] = services.PlayerStatus(running=True, playing=True, title="Live", position=0, count=1,
                                        played=30.0, length=None)
pb.refresh()
check("a track without a length (live) cannot be jumped in", wait_until(lambda: not pb.progress.isEnabled()))
STATE["status"] = services.PlayerStatus(running=False)
pb.refresh()
wait_until(lambda: not pb.pause_button.isEnabled())
icons_ok = all(not make_icon(kind, QColor("#000000"), QColor("#888888")).isNull()
               for kind in KINDS)
try:
    make_icon("eject", QColor("#000000"), QColor("#888888"))
    unknown_refused = False
except ValueError:
    unknown_refused = True
check("the player's and pages' icons are drawn; an unknown one is a bug, not a blank",
      icons_ok and unknown_refused)
if not SIMULATED:
    # The drawing itself, not just "an icon exists" (icons.py keeps its shapes in the _SHAPES table).
    from ytmusic_gui.icons import _SHAPES, _draw  # noqa: E402
    pictures = {kind: _draw(kind, QColor("#000000"), 48).toImage() for kind in KINDS}
    blank = [kind for kind, image in pictures.items()
             if not any(image.pixelColor(x, y).alpha() for x in range(48) for y in range(48))]
    check("every icon paints something: none is a blank square", not blank, str(blank))
    check("no two icons are the same picture",
          len({bytes(image.constBits()) for image in pictures.values()}) == len(KINDS))
    # Mirroring moves antialiased edge pixels by a rounding step (at most 2 of 255 was measured);
    # a wrong icon would differ by far more, so allow 4.
    mirrored = pictures["next"].flipped(Qt.Orientation.Horizontal)
    worst = max(abs(pictures["previous"].pixelColor(x, y).alpha() - mirrored.pixelColor(x, y).alpha())
                for x in range(48) for y in range(48))
    check("'previous' is 'next' mirrored left to right (edges may differ by rounding)", worst <= 4, f"worst {worst}")
    check("... and a different icon is not close to it (the check can tell)",
          max(abs(pictures["stop"].pixelColor(x, y).alpha() - mirrored.pixelColor(x, y).alpha())
              for x in range(48) for y in range(48)) > 100)
    check("the list of icon names is the table's keys, in the same order", KINDS == tuple(_SHAPES))
bad_times = []
for bad in (float("nan"), float("inf"), -1, True, "10"):
    try:
        commands_player.player_seek(bad)
        bad_times.append(repr(bad))
    except YTMusicWrapperError:
        pass
check("player_seek refuses NaN, infinity, negative, True and text", not bad_times, ", ".join(bad_times))
check("player_seek with no player running: None (nothing to jump in)", commands_player.player_seek(5.0) is None)

win.show()
win.activateWindow()
QTest.qWaitForWindowActive(win, 2000)
pauses = CALLS.count(("pause", "toggle"))
win.search.words.setText("")
win.search.words.setFocus()
QTest.keyClick(win.search.words, Qt.Key.Key_Space)
check("Space in the search box types a space (it does not pause)",
      win.search.words.text() == " " and CALLS.count(("pause", "toggle")) == pauses)
win.queue.entries.setFocus()
QTest.keyClick(win.queue.entries, Qt.Key.Key_Space)
check("Space in the queue list plays/pauses", wait_until(lambda: CALLS.count(("pause", "toggle")) == pauses + 1))
QTest.keyClick(win, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
check("Ctrl+2 opens Downloads", wait_until(lambda: win.pages.currentIndex() == 1))
win.hide()

print("14. bugs in result handlers are shown; lists keep their place (14.2.1)")
before_log = win.log.toPlainText()
def broken_handler(value):
    raise KeyError("a bug in a result handler")
win.work.submit(lambda: 42, broken_handler, None, "Demo job")
check("a bug in a result handler is reported in the window's log (not only in a terminal)",
      wait_until(lambda: "Showing the result of Demo job failed unexpectedly (KeyError"
                 in win.log.toPlainText()[len(before_log):]))
ran_after = []
win.work.submit(lambda: 7, ran_after.append, None, "Next job")
check("... and the next job still runs", wait_until(lambda: ran_after == [7]) and not win.work.busy)
def broken_error_handler(message, bug):
    raise ValueError("a bug in an error handler")
def failing():
    raise YTMusicWrapperError("expected problem")
win.work.submit(failing, None, broken_error_handler, "Failing job")
check("a bug in an error handler is reported too",
      wait_until(lambda: "Showing the result of Failing job failed unexpectedly (ValueError"
                 in win.log.toPlainText()))
many = [QueueEntry(video_id=f"Q{i:010d}", title=f"Track {i}", artist="Band", target="x", source="remote")
        for i in range(400)]
win.show()                                       # scrolling needs a list on screen
# The pages' own 3-second refreshes would load the test's stand-in queue and
# questions in the middle of these checks: paused here, restarted after.
win.queue._timer.stop()
win.downloads._timer.stop()
win.sidebar.select(0)
q = win.queue
q.show_state(services.QueueState(list(many), 3))
app.processEvents()
first_item = q.entries.item(0)
win.resize(1000, 700)                            # a Mac's offscreen window may start with no size
# 15.4.2: the window's size alone left the list with no scroll range on a loaded Mac runner (the scroll
# check compared 0 with 0). A list of fixed height, laid out at once, always holds 400 rows' worth.
q.entries.setFixedHeight(300)
q.entries.doItemsLayout()
wait_until(lambda: q.entries.verticalScrollBar().maximum() > 0, 3.0)   # the list is laid out
check("the queue list has a scroll range to test with", q.entries.verticalScrollBar().maximum() > 0,
      f"maximum {q.entries.verticalScrollBar().maximum()}, list {q.entries.size().width()}x{q.entries.size().height()}, "
      f"rows {q.entries.count()}, first row {q.entries.sizeHintForRow(0)} px high")
q.entries.verticalScrollBar().setValue(q.entries.verticalScrollBar().maximum() // 2)
middle = q.entries.verticalScrollBar().value()
q.show_state(services.QueueState(list(many), 3))
wait_until(lambda: False, 0.2)                   # let Qt lay the list out again
check("an unchanged queue is not redrawn on refresh (same rows, same place)",
      q.entries.item(0) is first_item and q.entries.verticalScrollBar().value() == middle and middle > 0,
      f"scroll {middle} -> {q.entries.verticalScrollBar().value()}")
q.show_state(services.QueueState(list(many), 4))
wait_until(lambda: False, 0.2)
check("a changed queue is redrawn, at the same scroll position",
      q.entries.item(0) is not first_item and q.entries.verticalScrollBar().value() == middle
      and q.entries.item(4).font().bold() and not q.entries.item(3).font().bold())
q.entries.setMinimumHeight(0)
q.entries.setMaximumHeight(16777215)             # the list is free to size itself again
q.show_state(services.QueueState(many[:5], 0))
check("a shorter queue still shows (scroll position clamped)", q.entries.count() == 5)
q.show_state(services.QueueState(many[:5], 0, False, {many[2].video_id: "skipped: a test reason."}))
check("a refused track shows why in its row; the others do not (14.4.9)",
      "(skipped: a test reason.)" in q.entries.item(2).text() and "skipped" not in q.entries.item(1).text())
q.show_state(services.QueueState(many[:5], 0))
check("... and the note goes away when the refusal is gone", "skipped" not in q.entries.item(2).text())
d = win.downloads
win.sidebar.select(1)
questions = [services.DownloadQuestion(i, "exists", f"Question {i}", [("nothing", "Do nothing")], False, {"id": i})
             for i in range(60)]
d.show_status(services.DownloadStatus(True, ["Background downloader: running"], [], list(questions)))
app.processEvents()
first_question = d.questions.item(0)
d.questions.verticalScrollBar().setValue(d.questions.verticalScrollBar().maximum())
bottom = d.questions.verticalScrollBar().value()
d.show_status(services.DownloadStatus(True, ["Background downloader: running"], [], list(questions)))
wait_until(lambda: False, 0.2)
check("unchanged download questions are not redrawn (same rows, same place)",
      d.questions.item(0) is first_question and d.questions.verticalScrollBar().value() == bottom and bottom > 0,
      f"scroll {bottom} -> {d.questions.verticalScrollBar().value()}")
d.show_status(services.DownloadStatus(True, ["Background downloader: running"], [], questions[1:]))
check("an answered question disappears; the count follows",
      d.questions.count() == 59 and win.sidebar.text(1) == "Downloads (59)")
d.show_status(services.DownloadStatus(True, ["Background downloader: running"], [], []))
check("no questions: the list empties and the count goes", d.questions.count() == 0
      and win.sidebar.text(1) == "Downloads")
win.queue._timer.start(3000)
win.downloads._timer.start(3000)
win.hide()

print("15. the terminal stays quiet: Qt's notes to the trace, its errors loud (packaged 14.2.2)")
from PySide6.QtCore import QtMsgType  # noqa: E402

from ytmusic_gui import app as gui_app  # noqa: E402

heard = io.StringIO()
with contextlib.redirect_stderr(heard):
    gui_app._qt_message(QtMsgType.QtWarningMsg, None, "qt.qpa.wayland: a note")       # type: ignore[arg-type]
    gui_app._qt_message(QtMsgType.QtInfoMsg, None, "an info line")                    # type: ignore[arg-type]
check("Qt's warnings and notes do not reach the terminal", heard.getvalue() == "", heard.getvalue())
with contextlib.redirect_stderr(heard):
    os.environ["YTMUSIC_TRACE"] = "1"
    gui_app._qt_message(QtMsgType.QtWarningMsg, None, "traced note")                  # type: ignore[arg-type]
    os.environ.pop("YTMUSIC_TRACE")
    gui_app._qt_message(QtMsgType.QtCriticalMsg, None, "a real problem")              # type: ignore[arg-type]
said = heard.getvalue()
check("... they show with YTMUSIC_TRACE=1, and Qt's errors always print",
      "[trace] Qt: traced note" in said and "Qt error: a real problem" in said, said)

print("16. notes in the sidebar (14.3.2)")
from ytmusic_cli.notes import NotesStore, _MAX_NOTE_CHARS  # noqa: E402
from ytmusic_gui import settings as window_settings_module  # noqa: E402
nb, s = win.notes, win.search
other = NotesStore()                                   # "a terminal": a second writer of the same file


def note_text(key):
    """The text saved for `key` (read as a terminal would), or None."""
    found = NotesStore().get(key)
    return found.text if found else None


win.sidebar.select(0)
s.words.setText("daft punk")
s.search_button.click()
wait_until(lambda: s.results.count() == 3)
s.results.setCurrentRow(0)
check("one click on a result shows its note box (song:ID); the title is plain text",
      nb.current_key() == "song:AAAAAAAAAAA" and nb.text.isEnabled() and HTML_TITLE in nb.subject.text()
      and nb.subject.textFormat() == Qt.TextFormat.PlainText, str(nb.current_key()))
nb.text.setPlainText("great bass line\n\x1b[31mred\x07 and\ttab")
check("typing waits a moment before saving", nb.is_saving_pending() and other.get("song:AAAAAAAAAAA") is None)
check("... then it is saved: control characters gone, new lines and tabs kept",
      wait_until(lambda: note_text("song:AAAAAAAAAAA") == "great bass line\n[31mred and\ttab")
      and nb.state.text() == "Saved.", nb.state.text())
saved = other.get("song:AAAAAAAAAAA")
check("... with the item's title, in a private file", saved is not None and saved.title == HTML_TITLE
      and (other.path.stat().st_mode & 0o777) == 0o600)
s.results.setCurrentRow(1)
check("another row: the album's own (empty) note", nb.current_key() == "album:MPREb_abcdefg"
      and nb.text.toPlainText() == "")
s.results.setCurrentRow(2)
check("... an artist's", nb.current_key() == "artist:UCabcdefghij")
nb.text.setPlainText("seen live 2019")
s.results.setCurrentRow(0)
check("picking another row saves what was typed right away (no waiting)",
      note_text("artist:UCabcdefghij") == "seen live 2019"
      and nb.text.toPlainText().startswith("great bass line"))
other.set("song:AAAAAAAAAAA", "written in a terminal")
nb.text.setPlainText("written in the window")
check("a note saved elsewhere since it was shown is never replaced: said under the box and in the log",
      wait_until(lambda: "changed somewhere else" in nb.state.text())
      and "changed somewhere else" in win.log.toPlainText()
      and other.get("song:AAAAAAAAAAA").text == "written in a terminal"
      and nb.text.toPlainText() == "written in the window", nb.state.text())
s.results.setCurrentRow(1)
s.results.setCurrentRow(0)
check("... selecting it again shows the other version", nb.text.toPlainText() == "written in a terminal")
nb.text.setPlainText("x" * (_MAX_NOTE_CHARS + 1))
check("a note over the limit is not saved, and says why",
      "Too long" in nb.state.text() and not nb.is_saving_pending()
      and other.get("song:AAAAAAAAAAA").text == "written in a terminal")
nb.text.setPlainText("")
check("empty text deletes the note", wait_until(lambda: other.get("song:AAAAAAAAAAA") is None))
s.words.setText("https://music.youtube.com/playlist?list=PLabcdefgh")
s.search_button.click()
check("a list opened from a link shows the WHOLE list's note first (playlist:ID), not its first track's",
      wait_until(lambda: s.results.count() == 2) and wait_until(lambda: nb.current_key() == "playlist:PLabcdefgh")
      and not nb.each_track.isHidden() and not nb.each_track.isChecked(), str(nb.current_key()))
nb.text.setPlainText("road trip")
nb.save()
check("... saved for the playlist", note_text("playlist:PLabcdefgh") == "road trip")
s.results.setCurrentRow(1)
check("clicking a track keeps the list's note (the tracks are a separate option)",
      nb.current_key() == "playlist:PLabcdefgh")
nb.each_track.click()
check("'Each track' on: the box follows the track clicked",
      nb.current_key() == "song:TTTTTTTTTTT", str(nb.current_key()))
s.results.setCurrentRow(0)
check("... another track: its own note", nb.current_key() == "song:AAAAAAAAAAA", str(nb.current_key()))
nb.each_track.click()
check("'Each track' off: back to the whole list's note", nb.current_key() == "playlist:PLabcdefgh"
      and nb.text.toPlainText() == "road trip")
win.queue.entries.setCurrentRow(-1)
win.queue.entries.setCurrentRow(1)
picked = win.queue.selected_entry()
check("a queue entry has its song's note (no list: no 'Each track')",
      picked is not None and nb.current_key() == f"song:{picked.video_id}" and nb.each_track.isHidden(),
      f"{nb.current_key()} {picked}")
# The pop-out editor; the first time, the text editor to offer is asked.
import ytmusic_gui.notes_box as notes_box_module  # noqa: E402
asked = []
win._settings.notes_editor = None


def fake_choice_exec(dialog):
    """The first-time question: answered with the system's default editor."""
    asked.append([dialog.choice.itemData(i) for i in range(dialog.choice.count())])
    dialog.choice.setCurrentIndex(max(dialog.choice.findData("system"), 0))
    return 1


notes_box_module.EditorChoiceDialog.exec = fake_choice_exec
nb.text.setPlainText("")
nb.text.setPlainText("y" * 650)
check("a note growing past 600 characters opens the pop-out editor by itself; the first time, the editor is asked",
      nb.is_popped_out() and len(asked) == 1 and asked[0][0] == "built-in"
      and win._settings.notes_editor == asked[0][-1 if "system" not in asked[0] else asked[0].index("system")],
      f"{asked} {win._settings.notes_editor}")
check("... the choice is kept in window.json", window_settings_module.load().notes_editor == win._settings.notes_editor)
nb.popout.text.setPlainText("typed in the pop-out")
check("the pop-out edits the same note as the box (one text), and it is saved the same way",
      nb.text.toPlainText() == "typed in the pop-out"
      and wait_until(lambda: note_text(nb.current_key()) == "typed in the pop-out"))
nb.popout.close()
nb.text.setPlainText("z" * 700)
check("... it opens by itself only once per note (closing it is respected)", not nb.is_popped_out())
nb.text.setPlainText("short again")
wait_until(lambda: not nb.is_saving_pending())
launched = []
real_open = notes_box_module.note_editors.open_in_editor
notes_box_module.note_editors.open_in_editor = lambda editor, path: launched.append((editor.id, path))
try:
    nb.pop_out()
    check("'Open in text editor' is offered once an editor is chosen", not nb.popout.external_button.isHidden())
    nb.popout.external_button.click()
    path = launched[-1][1] if launched else None
    check("... it hands the editor a private copy of the note (0600, in the private runtime folder)",
          path is not None and path.read_text(encoding="utf-8") == "short again"
          and (path.stat().st_mode & 0o777) == 0o600
          and str(path).startswith(os.environ["XDG_RUNTIME_DIR"]), str(launched))
    if path is not None:
        replacement = path.with_name("editor-save.tmp")      # how most editors save: a new file, renamed
        replacement.write_text("edited in a text editor\n\x1b[31m", encoding="utf-8")
        os.replace(replacement, path)
        check("... a save in the editor comes back as the note (cleaned) and is saved",
              wait_until(lambda: nb.text.toPlainText() == "edited in a text editor\n[31m")
              and wait_until(lambda: note_text(nb.current_key()) == "edited in a text editor\n[31m"),
              nb.text.toPlainText())
        path.write_text("x" * (_MAX_NOTE_CHARS + 50), encoding="utf-8")
        check("... an editor save over the limit is not taken, and says so",
              wait_until(lambda: "Not taken" in nb.state.text()) and nb.text.toPlainText().startswith("edited"),
              nb.state.text())
        # 14.4.1 (takeover review): a save in the editor after you clicked another item is not lost.
        edited_key = nb.current_key()
        path.write_text("short again", encoding="utf-8")
        wait_until(lambda: note_text(edited_key) == "short again")
        s.results.setCurrentRow((s.results.currentRow() + 1) % s.results.count())
        moved_on = nb.current_key() != edited_key
        path.write_text("saved in the editor later", encoding="utf-8")
        check("... a save in the editor after clicking another item still reaches its own note",
              moved_on and wait_until(lambda: note_text(edited_key) == "saved in the editor later")
              and nb.text.toPlainText() != "saved in the editor later", f"{edited_key} {nb.current_key()}")
        other.set(edited_key, "changed in a terminal meanwhile")
        path.write_text("an editor save on an old version", encoding="utf-8")
        check("... but never over a version changed somewhere else since (said in the log)",
              wait_until(lambda: "was not taken" in win.log.toPlainText())
              and note_text(edited_key) == "changed in a terminal meanwhile",
              f"note now {note_text(edited_key)!r}; log ends {win.log.toPlainText()[-160:]!r}")
    win._settings.notes_editor = "built-in"
    nb.popout.close()
    nb.pop_out()
    check("with 'only the built-in editor' chosen, no outside editor is offered",
          nb.popout.external_button.isHidden())
    nb.popout.close()
finally:
    notes_box_module.note_editors.open_in_editor = real_open
saved_window = window_settings_module._path().read_bytes()
window_settings_module._path().write_text('{"notes_editor": "/home/me/evil.sh"}', encoding="utf-8")
check("a notes_editor in window.json that is not on the fixed list is ignored (asked again), never started",
      window_settings_module.load().notes_editor is None)
window_settings_module._path().write_bytes(saved_window)
check("editor choices: only installed system programs, from a fixed list (never one in your home folder)",
      all(e.program.startswith(("/usr/", "/bin/", "/snap/")) for e in notes_box_module.note_editors.installed_editors()))
s.words.setText("daft punk")
s.search_button.click()
wait_until(lambda: s.results.count() == 3)
s.results.setCurrentRow(1)
win.sidebar.select(3)
check("Browse keeps its own selection: the box follows the page shown",
      nb.current_key() != "album:MPREb_abcdefg")
win.sidebar.select(0)
check("... and back on Listen, the Listen page's row", nb.current_key() == "album:MPREb_abcdefg")
good = other.path.read_bytes()
other.path.write_text("{not json", encoding="utf-8")
s.results.setCurrentRow(2)
check("a damaged notes file: the box is off and says which file (never overwritten)",
      not nb.text.isEnabled() and "damaged" in nb.state.text() and str(other.path) in nb.state.text()
      and other.path.read_text(encoding="utf-8") == "{not json", nb.state.text())
other.path.write_bytes(good)
other.path.chmod(0o600)
s.results.setCurrentRow(0)
s.results.setCurrentRow(2)
check("... fixed: notes are back", nb.text.isEnabled() and nb.text.toPlainText() == "seen live 2019")
nb.text.setPlainText("typed just before closing")

print("16b. notes: export / import bundles and archival copies in the window (14.4.1)")
from PySide6.QtWidgets import QFileDialog as _QFD, QMessageBox as _QMB  # noqa: E402
from ytmusic_gui import settings as settings_module  # noqa: E402
from ytmusic_cli import note_copies as note_copies_module  # noqa: E402
bundle_lib = _home / "bundle-lib"
bundle_lib.mkdir(exist_ok=True)
win._library_root = bundle_lib
other.set("album:MPREb_abcdefg", "exported from the window")
saved_dialogs = (_QFD.getSaveFileName, _QFD.getOpenFileName, _QMB.question)
try:
    _QFD.getSaveFileName = staticmethod(lambda *a, **k: (str(_home / "window-export.zip"), ""))
    _QMB.question = staticmethod(lambda *a, **k: _QMB.StandardButton.No)
    win.export_notes()
    check("File > Export notes writes a bundle (notes only when 'No' to the tracks), on a worker",
          wait_until(lambda: (_home / "window-export.zip").is_file())
          and wait_until(lambda: "Exported" in win.log.toPlainText()))
    win.export_notes()
    check("... exporting again to the same name is refused (nothing overwritten), said in the log",
          wait_until(lambda: "already exists" in win.log.toPlainText()))
    other.set("album:MPREb_abcdefg", "changed after the export")
    _QFD.getOpenFileName = staticmethod(lambda *a, **k: (str(_home / "window-export.zip"), ""))
    win.import_notes()
    check("File > Import notes, keeping yours: your newer text stays, and that is said",
          wait_until(lambda: "kept as yours" in win.log.toPlainText())
          and note_text("album:MPREb_abcdefg") == "changed after the export")
    _QMB.question = staticmethod(lambda *a, **k: _QMB.StandardButton.Yes)
    win.import_notes()
    check("... taking the bundle's text when asked to",
          wait_until(lambda: note_text("album:MPREb_abcdefg") == "exported from the window"))
    asked_import: list[str] = []
    seen_import: list[dict] = []
    real_import = services.notes_import
    services.notes_import = lambda path, root, **kw: (seen_import.append(kw), real_import(path, root, **kw))[1]

    def scripted(answers):
        """A stand-in for QMessageBox.question that gives `answers` in turn and records each question."""
        turn = iter(answers)
        return staticmethod(lambda *a, **k: (asked_import.append(a[2]), next(turn))[1])

    _QMB.question = scripted([_QMB.StandardButton.No, _QMB.StandardButton.No])
    win.import_notes()
    check("File > Import notes asks about the tracks too; No sends with_audio=False (--no-audio)",
          wait_until(lambda: bool(seen_import)) and seen_import[-1].get("with_audio") is False
          and len(asked_import) == 2 and "tracks" in asked_import[1], str(seen_import))
    _QMB.question = scripted([_QMB.StandardButton.No, _QMB.StandardButton.Yes])
    win.import_notes()
    check("... Yes sends with_audio=True", wait_until(lambda: len(seen_import) == 2) and seen_import[-1].get("with_audio") is True)
    services.notes_import = real_import
    _QMB.question = staticmethod(lambda *a, **k: _QMB.StandardButton.Yes)
    (_home / "not-a-bundle.zip").write_text("hello", encoding="utf-8")
    _QFD.getOpenFileName = staticmethod(lambda *a, **k: (str(_home / "not-a-bundle.zip"), ""))
    win.import_notes()
    check("... a file that is not a bundle is refused, said in the log",
          wait_until(lambda: "cannot be read as a bundle" in win.log.toPlainText()))
finally:
    _QFD.getSaveFileName, _QFD.getOpenFileName, _QMB.question = saved_dialogs
dialog = settings_module.SettingsDialog(win._settings, win)
check("Settings offers the archival copies (none, file, tags, both); none until you choose",
      [dialog.note_copies.itemData(i) for i in range(dialog.note_copies.count())] == ["none", "file", "tags", "both"]
      and dialog.note_copies.currentData() == "none" and dialog.copies_change() is None)
dialog.note_copies.setCurrentIndex(dialog.note_copies.findData("file"))
check("... a changed choice is reported to the window", dialog.copies_change() == "file")
dialog.deleteLater()
check("... and it is the same setting as `note --copies`", note_copies_module.copies_choice() == "none")

print("16c. the Update button (15.0.2)")
import dataclasses  # noqa: E402

from ytmusic_cli import updates as _updates  # noqa: E402

_up_status = _updates.UpdateStatus(PROJECT, _updates.default_source(), current=_updates.Version(15, 0, 2),
                                   latest=_updates.Version(15, 0, 3), head="a" * 40, commit="b" * 40, behind=True)
_up_release = threading.Event()
_up_installed: list = []
_up_next = {"status": dataclasses.replace(_up_status, behind=False, blocked_reason="a gate said no")}


def _up_check(log):
    """Stand-in for services.check_updates: one line, then the scripted status."""
    log("checking (stand-in)")
    return _up_next["status"]


def _up_apply(status, log):
    """Stand-in for services.apply_update: many lines, then wait until the test lets it finish."""
    for number in range(50):
        log(f"install line {number}")
    _up_release.wait(10)
    _up_installed.append(status.commit)
    return 0


def _up_text() -> str:
    """What the current update dialog shows."""
    return win._update_dialog._log.toPlainText() if win._update_dialog is not None else ""


services.check_updates, services.apply_update = _up_check, _up_apply
_up_saved = (QMessageBox.question, QMessageBox.information)
_up_infos: list = []
QMessageBox.question = lambda *_a, **_k: QMessageBox.StandardButton.Yes
QMessageBox.information = lambda *a, **_k: _up_infos.append(a)
try:
    win.update_app()
    check("a refused check: the reason is in the update window, the button works again",
          wait_until(lambda: "Not updated: a gate said no" in _up_text()) and win.update_button.isEnabled())
    _up_next["status"] = _up_status
    first_dialog = win._update_dialog
    win.update_app()
    check("each run gets its own update window", win._update_dialog is not first_dialog)
    check("the install's lines reach the update window as they arrive",
          wait_until(lambda: "install line 49" in _up_text()))
    check("the button and the menu item are off while it runs",
          not win.update_button.isEnabled() and not win.update_action.isEnabled())
    _up_other: list = []
    win.work.submit(lambda: "searched", _up_other.append)
    check("the work runner is free during an install (searches are not held up)",
          wait_until(lambda: _up_other == ["searched"]))
    _up_close = QCloseEvent()
    win.closeEvent(_up_close)
    check("closing the window is refused while an update runs, with a message",
          not _up_close.isAccepted() and len(_up_infos) == 1)
    _up_release.set()
    check("after an install the window says to reopen it",
          wait_until(lambda: "Close and reopen" in _up_text()))
    text = _up_text()
    check("every line arrives before the outcome", text.index("install line 49") < text.index("Installed."))
    check("the commit that was checked is the one installed", _up_installed == ["b" * 40])
    check("after an install, searching, downloading and the Update button stay off until a restart",
          not win.search.search_button.isEnabled() and not win.update_button.isEnabled())
finally:
    QMessageBox.question, QMessageBox.information = _up_saved

print("17. closing")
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
check("closing deletes the logins the window opened, right away", not opened_by_window.exists())
check("closing saves a note typed in the last second",
      note_text("artist:UCabcdefghij") == "typed just before closing")
check("closing deletes the text editors' private copies of notes",
      not any((Path(os.environ["XDG_RUNTIME_DIR"]) / "ytmusic-cli" / "note-edits").glob("*.txt")))

if SIMULATED:
    from PySide6.QtCore import USED
    print("\n  (simulated Qt; Qt names used: " + ", ".join(sorted(USED)) + ")")
print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
