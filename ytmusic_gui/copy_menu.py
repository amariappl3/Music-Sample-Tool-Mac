"""ytmusic_gui/copy_menu.py: the right-click "Copy ID" / "Copy link" menus, and the keys that do the same.

Overview: Beginner Guide, chapter "ytmusic_gui/copy_menu.py".
"""

import re
from typing import Callable, Optional

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QMenu, QWidget

from ytmusic_cli import services

Report = Callable[[str, bool], None]            # report(message, is_error), the window's message line
Item = tuple[str, str]                          # (kind, ID) of a row: "song", "album", "playlist", "podcast", "artist"
ItemAt = Callable[[QPoint], Optional[Item]]     # the row under a position (in the list's own coordinates)

MENU_NAME = "copyMenu"
# What may reach the clipboard: printable ASCII with no spaces, so no control character, line break,
# hidden direction mark or look-alike letter can come along. services.copy_forms already gives
# only letters, digits, "-" and "_" (and a link made from them); this is the second, independent check.
_COPYABLE = re.compile(r"[\x21-\x7e]{1,300}")


def copy_text(text: str, what: str, report: Report) -> bool:
    """Put `text` on the clipboard and say so; True only when it really is there afterwards.

    `what` ("ID" or "link") is fixed wording from this program. Every failure is reported as a
    problem: text that is not plain, no clipboard, or a clipboard that did not keep it.
    Called by: the menu entries made by build_menu() and the keys made by install().
    """
    if not _COPYABLE.fullmatch(text):
        report(f"Nothing was copied: the {what} has characters that are not allowed.", True)
        return False
    clipboard = QApplication.clipboard()
    if clipboard is None:
        report(f"Nothing was copied: this computer's clipboard is not available (the {what} is {text}).", True)
        return False
    clipboard.setText(text)
    if clipboard.text() != text:
        report(f"The clipboard did not keep the {what}; it is {text}.", True)
        return False
    report(f"Copied the {what}: {text}", False)
    return True


def build_menu(parent: QWidget, item: Item, report: Report) -> QMenu:
    """The menu for one row: "Copy ID" and "Copy link", or one greyed line when its ID cannot be trusted.

    The IDs are fixed here, when the menu is made, so a list that refreshes while the menu is
    open cannot change what a choice copies. Called by: install().
    """
    menu = QMenu(parent)
    menu.setObjectName(MENU_NAME)
    menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    forms = services.copy_forms(*item)
    if forms is None:
        menu.addAction("No ID to copy for this row").setEnabled(False)
        return menu
    menu.addAction("Copy ID").triggered.connect(lambda: copy_text(forms.id, "ID", report))
    menu.addAction("Copy link").triggered.connect(lambda: copy_text(forms.link, "link", report))
    return menu


def install(widget: QWidget, item_at: ItemAt, report: Report,
            current: Optional[Callable[[], Optional[Item]]] = None) -> None:
    """Give `widget` the right-click menu; with `current`, also Ctrl+Shift+C (ID) and Ctrl+Shift+L (link).

    `item_at(pos)` says which row is under the pointer (None: no menu). `current()` says which row is
    selected, for the keys, which work while `widget` has focus. A list's menu position is relative to
    its viewport, so that is what turns it into a screen position. Opening a menu closes the previous one.
    Called by: ResultsView (the rows and the heading), QueuePanel (the rows).
    """
    area = widget.viewport() if isinstance(widget, QAbstractScrollArea) else widget
    widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

    def requested(pos: QPoint) -> None:
        """Show the copy menu for the row under the right-click position (nothing when there is no row).

        Called by: Qt, when the right-click menu is asked for (connected in install()).
        """
        item = item_at(pos)
        if item is None:
            return
        for old in widget.findChildren(QMenu, MENU_NAME):
            old.close()
        build_menu(widget, item, report).popup(area.mapToGlobal(pos))
    widget.customContextMenuRequested.connect(requested)

    if current is None:
        return

    def copy_selected(wanted: str) -> None:
        """Copy the chosen form ('wanted': the ID or the link) of the selected row; say so when no row is selected.

        Called by: Qt, when a menu entry or its key is used (connected in install()).
        """
        item = current()
        if item is None:
            report("Select a row first, then copy its ID or link.", False)
            return
        forms = services.copy_forms(*item)
        if forms is None:
            report("This row has no ID to copy.", True)
            return
        copy_text(forms.id if wanted == "ID" else forms.link, wanted, report)

    for keys, wanted in (("Ctrl+Shift+C", "ID"), ("Ctrl+Shift+L", "link")):
        shortcut = QShortcut(QKeySequence(keys), widget)
        shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        shortcut.activated.connect(lambda wanted=wanted: copy_selected(wanted))
