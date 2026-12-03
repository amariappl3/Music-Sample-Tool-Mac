#!/usr/bin/env python3
"""tests/test_14_copy.py: the right-click "Copy ID" / "Copy link" menus (ytmusic_gui/copy_menu.py).

Run:  python3 tests/test_14_copy.py
Part 1 needs no window: which IDs may be copied (services.copy_forms, services.listing_item).
Part 2 builds the real lists with Qt (offscreen) and checks the menus, the keys and every way copying can fail.
"""

import os
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ytmusic_cli import services  # noqa: E402
from ytmusic_cli.models import QueueEntry, SearchResult  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


SONG_ID = "dQw4w9WgXcQ"
print("1. which IDs may be copied")
good = {
    ("song", SONG_ID): (SONG_ID, f"https://music.youtube.com/watch?v={SONG_ID}"),
    ("video", SONG_ID): (SONG_ID, f"https://music.youtube.com/watch?v={SONG_ID}"),
    ("album", "MPREb_abcdEFG123"): ("MPREb_abcdEFG123", "https://music.youtube.com/browse/MPREb_abcdEFG123"),
    ("album", "OLAK5uy_kAbc-d_9"): ("OLAK5uy_kAbc-d_9", "https://music.youtube.com/playlist?list=OLAK5uy_kAbc-d_9"),
    ("playlist", "PLabcdef123456"): ("PLabcdef123456", "https://music.youtube.com/playlist?list=PLabcdef123456"),
    ("playlist", "VLPLabcdef123456"): ("PLabcdef123456", "https://music.youtube.com/playlist?list=PLabcdef123456"),
    ("artist", "UCabcdefghij_-k"): ("UCabcdefghij_-k", "https://music.youtube.com/channel/UCabcdefghij_-k"),
}
for (kind, item_id), (want_id, want_link) in good.items():
    forms = services.copy_forms(kind, item_id)
    check(f"{kind} {item_id}: ID and link", forms is not None and (forms.id, forms.link) == (want_id, want_link),
          str(forms))
check("a playlist ID that is only 'VL' plus junk is refused", services.copy_forms("playlist", "VL a b") is None)
bad = {
    "a trailing line break": ("song", SONG_ID + "\n"),
    "a line break inside": ("playlist", "PLabc\ndef123456"),
    "a space": ("playlist", "PLabc def123456"),
    "a zero-width character": ("song", "dQw4w9WgXc​"),
    "a right-to-left override": ("playlist", "PLabc‮def123456"),
    "a look-alike (Cyrillic) letter": ("song", "dQw4w9WgXcс"),
    "an escape code": ("playlist", "PLabc\x1b[31mdef123"),
    "a ';' (shell)": ("playlist", "PLabc;rm-rf12"),
    "a '$(' (shell)": ("playlist", "PL$(id)123456"),
    "a quote": ("song", "dQw4w9Wg'cQ"),
    "128+ characters": ("playlist", "P" * 129),
    "empty": ("song", ""),
    "None": ("song", None),
    "a song ID of the wrong length": ("song", "dQw4w9WgXcQQ"),
    "an album that is really a playlist": ("album", "PLabcdef123456"),
    "an episode of the wrong length": ("episode", SONG_ID + "Q"),
    "a podcast with a damaged ID": ("podcast", "MPSPbad id"),
    "an unknown kind": ("", SONG_ID),
}
for name, (kind, item_id) in bad.items():
    check(f"refused: {name}", services.copy_forms(kind, item_id) is None)  # type: ignore[arg-type]
long_ok = services.copy_forms("playlist", "P" * 128)
check("128 characters is the longest accepted", long_ok is not None and len(long_ok.id) == 128)
check("an episode copies like a song (its video ID and watch link)",
      services.copy_forms("episode", SONG_ID) == services.copy_forms("song", SONG_ID))
forms = services.copy_forms("song", SONG_ID)
check("the link is built, so it holds only the ID after a fixed start",
      forms is not None and forms.link == "https://music.youtube.com/watch?v=" + SONG_ID)

print("\n2. the one thing a list shows")
LINK = "https://music.youtube.com/"
for kind, target, expect in (
        ("playlist", LINK + "playlist?list=PLabcdef123456", ("playlist", "PLabcdef123456")),
        ("album", LINK + "browse/MPREb_abcdEFG123", ("album", "MPREb_abcdEFG123")),
        ("artist", LINK + "channel/UCabcdefghij_-k", ("artist", "UCabcdefghij_-k")),
        ("song", LINK + f"watch?v={SONG_ID}", ("song", SONG_ID)),
        ("charts", "", None), ("related", "", None),
        ("playlist", "not a link at all", None), ("playlist", "https://evil.example/playlist?list=PLabc123456", None)):
    got = services.listing_item(services.Listing(kind, "t", "", target, kind))
    check(f"a {kind} list with link {target[:40]!r}", got == expect, str(got))
check("no list at all", services.listing_item(None) is None)

try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QShortcut
    from PySide6.QtWidgets import QApplication, QMenu
except ImportError:
    print("\nSKIP: PySide6 is not installed; the window parts were not checked")
    sys.exit(1 if FAILURES else 0)
if str(__import__("PySide6").__version__).endswith("simulated"):
    print("\nSKIP: the stand-in Qt cannot open menus; run this on a machine with PySide6")
    sys.exit(1 if FAILURES else 0)

from ytmusic_gui import copy_menu  # noqa: E402
from ytmusic_gui.queue_panel import QueuePanel  # noqa: E402
from ytmusic_gui.results_view import ResultsView  # noqa: E402
from ytmusic_gui.workers import JobRunner  # noqa: E402

app = QApplication.instance() or QApplication([sys.argv[0]])
MESSAGES: list[tuple[str, bool]] = []


def report(message: str, is_error: bool) -> None:
    """Record what the window would show."""
    MESSAGES.append((message, is_error))


def clipboard_text() -> str:
    """What is on the clipboard now."""
    return QApplication.clipboard().text()


def open_menu(widget, pos: QPoint):
    """Right-click `pos` of `widget` (a list: its viewport's coordinates); the menu that opened, or None."""
    widget.customContextMenuRequested.emit(pos)
    app.processEvents()
    menus = [m for m in widget.findChildren(QMenu, copy_menu.MENU_NAME) if m.isVisible()]
    return menus[0] if menus else None


def action_named(menu, text: str):
    """The menu's action with this text, or None."""
    return next((a for a in menu.actions() if a.text() == text), None)


def row_pos(view_list, row: int) -> QPoint:
    """The middle of row `row` of a list, in its viewport's coordinates."""
    return view_list.visualItemRect(view_list.item(row)).center()


def result(kind: str, item_id: str, title: str = "T") -> SearchResult:
    """A search result of this kind and ID."""
    return SearchResult(type=kind, id=item_id, title=title, artists=["A"])


print("\n3. the clipboard step")
view = ResultsView("nothing yet", report)
view.resize(500, 400)
view.show()
QApplication.clipboard().setText("before")
MESSAGES.clear()
check("a plain ID is copied and read back", copy_menu.copy_text(SONG_ID, "ID", report) and clipboard_text() == SONG_ID)
check("and it says what it copied", MESSAGES[-1] == (f"Copied the ID: {SONG_ID}", False), str(MESSAGES[-1]))
for name, text in (("a line break", SONG_ID + "\n"), ("a space", "a b"), ("a hidden character", "ab​cd"),
                   ("a non-ASCII letter", "abсcd"), ("nothing", ""), ("301 characters", "a" * 301)):
    QApplication.clipboard().setText("before")
    MESSAGES.clear()
    ok = copy_menu.copy_text(text, "ID", report)
    check(f"{name}: refused, reported as a problem, clipboard untouched",
          not ok and clipboard_text() == "before" and len(MESSAGES) == 1 and MESSAGES[0][1], str(MESSAGES))


class _Forgetful:
    """A clipboard that takes text and does not keep it."""
    def setText(self, _text: str) -> None:  # noqa: N802
        """Ignore the text."""

    def text(self) -> str:
        """Nothing was kept."""
        return ""


class _FakeApp:
    """Stands in for QApplication where copy_menu asks for the clipboard."""
    board: object = None

    @staticmethod
    def clipboard() -> object:
        """The clipboard to use."""
        return _FakeApp.board


real_app = copy_menu.QApplication
copy_menu.QApplication = _FakeApp  # type: ignore[misc,assignment]
try:
    for name, board in (("no clipboard", None), ("a clipboard that does not keep it", _Forgetful())):
        _FakeApp.board = board
        MESSAGES.clear()
        ok = copy_menu.copy_text(SONG_ID, "ID", report)
        check(f"{name}: reported as a problem, never as copied", not ok and len(MESSAGES) == 1 and MESSAGES[0][1]
              and not MESSAGES[0][0].startswith("Copied"), str(MESSAGES))
finally:
    copy_menu.QApplication = real_app  # type: ignore[misc]

print("\n4. right-click on result rows")
rows = [result("song", SONG_ID, "<b>Song</b>"), result("album", "MPREb_abcdEFG123"), result("artist", "UCabcdefghij_-k"),
        result("playlist", "VLPLabcdef123456"), result("episode", SONG_ID), result("song", SONG_ID + "\n"),
        result("song", "short")]
view.show_rows("Results", rows)
expect = [("Copy ID", SONG_ID, f"https://music.youtube.com/watch?v={SONG_ID}"),
          ("Copy ID", "MPREb_abcdEFG123", "https://music.youtube.com/browse/MPREb_abcdEFG123"),
          ("Copy ID", "UCabcdefghij_-k", "https://music.youtube.com/channel/UCabcdefghij_-k"),
          ("Copy ID", "PLabcdef123456", "https://music.youtube.com/playlist?list=PLabcdef123456"),
          ("Copy ID", SONG_ID, f"https://music.youtube.com/watch?v={SONG_ID}")]
for row, (_label, want_id, want_link) in enumerate(expect):
    menu = open_menu(view.results, row_pos(view.results, row))
    names = [a.text() for a in menu.actions()] if menu else []
    check(f"row {row + 1} ({rows[row].type}): the menu offers exactly Copy ID and Copy link",
          names == ["Copy ID", "Copy link"], str(names))
    if not menu:
        continue
    action_named(menu, "Copy ID").trigger()
    got_id = clipboard_text()
    action_named(menu, "Copy link").trigger()
    check(f"row {row + 1}: Copy ID / Copy link put {want_id} and its link on the clipboard",
          got_id == want_id and clipboard_text() == want_link, f"{got_id!r} {clipboard_text()!r}")
    menu.close()
    app.processEvents()
check("the selection did not change by right-clicking", view.results.currentRow() == 0)
for row in (5, 6):
    QApplication.clipboard().setText("before")
    menu = open_menu(view.results, row_pos(view.results, row))
    names = [(a.text(), a.isEnabled()) for a in menu.actions()] if menu else []
    check(f"row {row + 1} ({rows[row].type}, ID not usable): one greyed line, nothing to click",
          names == [("No ID to copy for this row", False)] and clipboard_text() == "before", str(names))
    if menu:
        menu.close()
        app.processEvents()
view.show_rows("Results", rows[:2])
check("right-click below the last row: no menu",
      open_menu(view.results, QPoint(5, view.results.viewport().height() - 2)) is None)
empty = ResultsView("empty", report)
empty.show()
check("right-click on an empty list: no menu", open_menu(empty.results, QPoint(5, 5)) is None)

from PySide6.QtGui import QContextMenuEvent  # noqa: E402

view.show_rows("Results", rows[:2])
_pos = row_pos(view.results, 0)
QApplication.sendEvent(view.results.viewport(), QContextMenuEvent(
    QContextMenuEvent.Reason.Mouse, _pos, view.results.viewport().mapToGlobal(_pos)))
app.processEvents()
_menus = [m for m in view.results.findChildren(QMenu, copy_menu.MENU_NAME) if m.isVisible()]
check("a real right-click event on a row (not just the signal) opens the menu", len(_menus) == 1, str(len(_menus)))
for _m in _menus:
    _m.close()
app.processEvents()

print("\n5. a menu keeps what it was opened on")
view.show_rows("Results", rows[:2])
menu = open_menu(view.results, row_pos(view.results, 1))            # the album
view.show_rows("Other results", [result("song", "ZZZZZZZZZZZ")])      # the list changes while the menu is open
action_named(menu, "Copy ID").trigger()
check("choosing Copy ID copies the row that was clicked, not what is there now",
      clipboard_text() == "MPREb_abcdEFG123", clipboard_text())
first = open_menu(view.results, row_pos(view.results, 0))
second = open_menu(view.results, row_pos(view.results, 0))
app.processEvents()
shown = [m for m in view.results.findChildren(QMenu, copy_menu.MENU_NAME) if m.isVisible()]
check("a second right-click replaces the first menu", first is not None and second is not None and len(shown) == 1,
      str(len(shown)))
for m in shown:
    m.close()
app.processEvents()

print("\n6. the keys")
view.show_rows("Results", rows[:4])
shortcuts = {s.key().toString(): s for s in view.results.findChildren(QShortcut)}
check("Ctrl+Shift+C and Ctrl+Shift+L exist on the result list, working only while it has focus",
      set(shortcuts) == {"Ctrl+Shift+C", "Ctrl+Shift+L"}
      and all(s.context() == Qt.ShortcutContext.WidgetShortcut for s in shortcuts.values()), str(set(shortcuts)))
view.results.setCurrentRow(3)                                       # the playlist given with a VL prefix
shortcuts["Ctrl+Shift+C"].activated.emit()
check("Ctrl+Shift+C copies the selected row's ID (VL dropped)", clipboard_text() == "PLabcdef123456", clipboard_text())
shortcuts["Ctrl+Shift+L"].activated.emit()
check("Ctrl+Shift+L copies its link",
      clipboard_text() == "https://music.youtube.com/playlist?list=PLabcdef123456", clipboard_text())
view.show_rows("Results", [result("song", "short")])
MESSAGES.clear()
QApplication.clipboard().setText("before")
shortcuts["Ctrl+Shift+C"].activated.emit()
check("a selected row with a bad ID: reported as a problem, clipboard untouched",
      clipboard_text() == "before" and MESSAGES and MESSAGES[-1][1], str(MESSAGES))
view.show_rows("Results", [], hint="none")
MESSAGES.clear()
shortcuts["Ctrl+Shift+C"].activated.emit()
check("no row selected: it says so (not an error, nothing copied)",
      MESSAGES and not MESSAGES[-1][1] and clipboard_text() == "before", str(MESSAGES))

print("\n7. the heading of a list")
view.show_listing(services.Listing("playlist", "My Mix", "me", "https://music.youtube.com/playlist?list=PLabcdef123456",
                                   "playlist", [rows[0]]))
menu = open_menu(view.heading, QPoint(5, 5))
check("a playlist's heading offers Copy ID / Copy link",
      menu is not None and [a.text() for a in menu.actions()] == ["Copy ID", "Copy link"])
if menu:
    action_named(menu, "Copy ID").trigger()
    check("and copies the playlist's own ID", clipboard_text() == "PLabcdef123456", clipboard_text())
    menu.close()
    app.processEvents()
view.show_listing(services.Listing("album", "Al", "x", "https://music.youtube.com/browse/MPREb_abcdEFG123", "album",
                                   [rows[0]]))
menu = open_menu(view.heading, QPoint(5, 5))
if menu:
    action_named(menu, "Copy link").trigger()
    menu.close()
    app.processEvents()
check("an album's heading copies the album's link", clipboard_text() == "https://music.youtube.com/browse/MPREb_abcdEFG123",
      clipboard_text())
view.show_rows("Search results", rows[:2])                           # a search: not one thing
check("the heading of a search has no menu", open_menu(view.heading, QPoint(5, 5)) is None)
view.show_listing(services.Listing("charts", "Charts", "", "", "", [rows[0]]))
check("the heading of charts has no menu", open_menu(view.heading, QPoint(5, 5)) is None)
view.show_rows("Results", rows[:2])
view.show_listing(services.Listing("playlist", "P", "", "https://music.youtube.com/playlist?list=PLabcdef123456",
                                   "playlist", rows[:2]))
view.show_rows("Results", rows[:2])
check("a new search clears the heading's menu again", open_menu(view.heading, QPoint(5, 5)) is None)

print("\n8. the queue")
work, poll = JobRunner("t-work"), JobRunner("t-poll")
queue = QueuePanel(work, poll, report, lambda: None)
queue.resize(500, 400)
queue.show()
entries = [QueueEntry(video_id=v, title=t, artist="A", target="x", source="remote")
           for v, t in ((SONG_ID, "One"), ("EEEEEEEEEEE", "Two"), ("bad id\n", "Three"))]
queue.show_state(services.QueueState(entries, 0))
menu = open_menu(queue.entries, row_pos(queue.entries, 1))
check("a queue row offers Copy ID / Copy link", menu is not None and [a.text() for a in menu.actions()]
      == ["Copy ID", "Copy link"])
if menu:
    action_named(menu, "Copy link").trigger()
    check("and copies that track's link", clipboard_text() == "https://music.youtube.com/watch?v=EEEEEEEEEEE",
          clipboard_text())
    menu.close()
    app.processEvents()
QApplication.clipboard().setText("before")
menu = open_menu(queue.entries, row_pos(queue.entries, 2))
check("a queue row with a bad ID: one greyed line", menu is not None
      and [(a.text(), a.isEnabled()) for a in menu.actions()] == [("No ID to copy for this row", False)]
      and clipboard_text() == "before")
if menu:
    menu.close()
    app.processEvents()
check("right-click on an empty part of the queue: no menu",
      open_menu(queue.entries, QPoint(5, queue.entries.viewport().height() - 2)) is None)
queue.entries.setCurrentRow(1)
queue_keys = {s.key().toString(): s for s in queue.entries.findChildren(QShortcut)}
queue_keys["Ctrl+Shift+C"].activated.emit()
check("Ctrl+Shift+C in the queue copies the selected track's ID", clipboard_text() == "EEEEEEEEEEE", clipboard_text())
queue.show_state(services.QueueState(entries[:2], 1))                # the queue refreshes: rows are rebuilt
queue_keys = {s.key().toString(): s for s in queue.entries.findChildren(QShortcut)}
check("the keys survive the list being rebuilt", set(queue_keys) == {"Ctrl+Shift+C", "Ctrl+Shift+L"})

print("\n9. what a menu is made of")
check("the menu text is fixed wording (no title, artist or ID in it)", all(
    a.text() in ("Copy ID", "Copy link", "No ID to copy for this row")
    for m in (copy_menu.build_menu(view, ("song", SONG_ID), report), copy_menu.build_menu(view, ("song", "x"), report))
    for a in m.actions()))

work.stop() if hasattr(work, "stop") else None
poll.stop() if hasattr(poll, "stop") else None
print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(1 if FAILURES else 0)
