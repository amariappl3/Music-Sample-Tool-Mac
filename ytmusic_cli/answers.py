"""The answers offered for a download question: one list for the CLI, the window and the downloader.

Every question about a download (a track already in the library, or AcoustID
naming different tags) offers the same numbered answers, in the same order.
The words (keys) are what is sent to the downloader; the labels are what a
person reads. Nothing else lists these answers, so the terminal menu, the
window's pop-up and the downloader's checks cannot drift apart.

Option 5 (AcoustID's tags) is offered only when AcoustID can run; the numbers
of the other options never change.

Called by: tagging (the terminal menu), downloader_client (the window's
choices), background (checks an answer), download (carries it out).
"""

import re
from typing import TYPE_CHECKING, Any, Optional

from .constants import _MAX_INPUT
from .hardening import _clamp_text

if TYPE_CHECKING:
    from .download_types import Question

# (key, label, needs AcoustID). The order is the order of the numbers on the menu.
MENU: tuple[tuple[str, str, bool], ...] = (
    ("nothing", "Do nothing (keep the file exactly as downloaded)", False),
    ("youtube", "Re-tag with YouTube's metadata", False),
    ("custom", "Enter custom metadata", False),
    ("replace", "Replace the track (download it again)", False),
    ("acoustid", "Use AcoustID's metadata", True),
)

# Question kinds that use the numbered menu above.
MENU_KINDS = ("exists", "tags")

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_TAG_FIELDS = ("artist", "album", "title")


def menu_keys(acoustid_on: bool) -> tuple[str, ...]:
    """The answer words offered: all five when AcoustID can run, else the first four.

    Called by: background.DownloaderSession._offered_words().
    """
    return tuple(key for key, _label, needs in MENU if acoustid_on or not needs)


def menu_label(key: str) -> str:
    """The label of one answer word; the word itself if it is not on the menu.

    Called by: downloader_client (window choices), services, commands_download.
    """
    return next((label for word, label, _needs in MENU if word == key), key)


def custom_tags(value: Any) -> tuple[Optional[dict[str, Any]], str]:
    """Check tags typed for "custom": (tags, "") when valid, else (None, the reason).

    Each text field is text of at most _MAX_INPUT characters with no control
    characters. The track number is a whole number from 0 to 999, or None.
    Called by: background.DownloaderSession.answer_question(), downloads_panel._ask_custom_tags().
    """
    if not isinstance(value, dict):
        return None, "the custom metadata is missing"
    tags: dict[str, Any] = {}
    for field_name in _TAG_FIELDS:
        text = value.get(field_name, "")
        if not isinstance(text, str) or len(text) > _MAX_INPUT or _CONTROL_RE.search(text):
            return None, f"the custom {field_name.replace('_', ' ')} is not valid text"
        tags[field_name] = text
    number = value.get("track_number")
    if number is not None and (type(number) is not int or not 0 <= number <= 999):
        return None, "the custom track number must be a whole number from 0 to 999"
    tags["track_number"] = number
    return tags, ""


def _question_signature(question: "Question") -> Optional[str]:
    """A short key that is the same for questions about the SAME problem, else None.

    "exists" and "tags" questions are one problem each; a "login" question
    also needs the same reason (age check, 403 ...), because a login may fix
    one and not the other. A "failed" question has no key: it always waits
    for your own answer, so a saved answer is never applied to it.
    Called by: DownloaderSession.answer_question(), DownloaderSession._apply_saved_answers_locked(),
    DownloaderSession.status(), DownloaderSession._needs_you_locked().
    """
    if question.kind == "failed":
        return None
    if question.kind == "login":
        return "login:" + _clamp_text(str(question.detail.get("reason") or ""), 120)
    return question.kind
