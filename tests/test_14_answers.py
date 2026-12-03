"""Tests for the answers offered for a download question (the shared list in ytmusic_cli/answers.py).

Run from the project folder:
    python tests/test_14_answers.py

What it checks, without mpv, yt-dlp, a keyring or the internet:
  1. the terminal menu and the window's choices are the same list, in the same order
  2. option 5 (AcoustID) is offered only when AcoustID can run; the others keep their numbers
  3. the window's choices for a question are only the ones the question offers
  4. custom metadata is checked (text, control characters, the track number)
  5. the background downloader accepts the offered answers and refuses the rest, including
     the words older versions used ("skip", "retag", "keep": removed in 15.0.0) (custom without tags, tags with another answer, custom for all)
  6. a custom answer carries its tags to the track; "replace" on a metadata-conflict
     question downloads the track again instead of re-tagging it
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t14a-"))
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"))
(_home / "run").mkdir(mode=0o700)
from ytmusic_cli import answers, background, downloader_client, tagging  # noqa: E402
from ytmusic_cli.download_types import Question, TrackTask  # noqa: E402

FAILURES = 0
STREAM = "https://music.youtube.com/watch?v=AAAAAAAAAAA"


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


print("1. one list for the terminal and the window")
menu_rows = tagging._MENU_ROWS
check("the terminal menu numbers its five answers 1 to 5",
      [number for number, _key, _label in menu_rows] == ["1", "2", "3", "4", "5"], repr(menu_rows))
check("the terminal menu words and labels are the shared list",
      [(key, label) for _n, key, label in menu_rows] == [(key, label) for key, label, _n in answers.MENU])
window = dict(downloader_client._QUESTION_CHOICES["exists"])
check("the window's choices are the same words and labels",
      list(window.items()) == [(key, label) for key, label, _n in answers.MENU], repr(window))
check("the metadata-conflict choices match the menu too",
      list(downloader_client._QUESTION_CHOICES["tags"]) == list(downloader_client._QUESTION_CHOICES["exists"]))

print("2. option 5 only when AcoustID can run")
check("with AcoustID the menu offers all five", answers.menu_keys(True)
      == ("nothing", "youtube", "custom", "replace", "acoustid"))
check("without AcoustID the first four keep their numbers",
      answers.menu_keys(False) == ("nothing", "youtube", "custom", "replace"))

print("3. a question shows only the answers it offers")
check("an offered list filters the window's choices, in menu order",
      [w for w, _l in downloader_client.question_choices("exists", ["nothing", "youtube", "custom", "replace"])]
      == ["nothing", "youtube", "custom", "replace"])
check("no offered list means every choice of the kind",
      len(downloader_client.question_choices("exists", None)) == 5)

print("4. custom metadata is checked")
good = {"artist": "A", "album": "B", "title": "C", "track_number": 3}
check("valid tags are accepted", answers.custom_tags(good) == (good, ""), repr(answers.custom_tags(good)))
check("an empty track number is allowed", answers.custom_tags({**good, "track_number": None})[0] is not None)
check("control characters are refused", answers.custom_tags({**good, "title": "x\x1by"})[0] is None)
check("a track number of 1000 is refused", answers.custom_tags({**good, "track_number": 1000})[0] is None)
check("a true/false track number is refused", answers.custom_tags({**good, "track_number": True})[0] is None)
check("a missing form is refused", answers.custom_tags(None)[0] is None)

print("5. the background downloader checks answers")
background.DownloaderSession._sync_attention = lambda self: None
background.DownloaderSession._report = lambda self, *a, **k: None
background._acoustid_ready = lambda: (False, "")          # AcoustID cannot run: option 5 is not offered
session = background.DownloaderSession()
root = _home / "library"
root.mkdir()
task = TrackTask(video_id="AAAAAAAAAAA", url=STREAM, title="T", library_root=str(root))
session._park(1, task, Question("exists", {"path": str(root / "a.m4a")}))
item = session.questions[0]
check("the question lists the offered words", session.status()["questions"][0]["choices"]
      == ["nothing", "youtube", "custom", "replace"])
check("an option that is not offered is refused",
      not session.answer_question(item.id, "acoustid")["ok"])
check("the words older versions used are refused, and nothing is recorded",
      not any(session.answer_question(item.id, word)["ok"] for word in ("skip", "retag", "keep"))
      and item.answer is None, repr(item.answer))
session.questions[0].answer = None
check("custom without tags is refused", not session.answer_question(item.id, "custom")["ok"])
check("tags with another answer are refused",
      not session.answer_question(item.id, "youtube", tags=good)["ok"])
check("custom tags cannot be saved for every question",
      not session.answer_question(item.id, "custom", True, tags=good)["ok"])
check("custom tags with a bad field are refused",
      not session.answer_question(item.id, "custom", tags={**good, "title": "\x00"})["ok"])
reply = session.answer_question(item.id, "custom", tags=good)
check("custom tags with the answer are accepted", reply["ok"] and item.tags == good, repr(reply))

print("6. the answer reaches the track")
seen: list = []


def fake_track(task_, lib, staging, *, mode, answer=None, answer_tags=None):
    """Record what the track was asked to do."""
    seen.append((answer, answer_tags))
    return task_.url, True, "ok", None


background._download_track_safely = fake_track
background._new_staging_dir = lambda root_: Path(tempfile.mkdtemp(dir=_home))
session._resolve_question(item)
check("a custom answer carries its tags to the track", seen and seen[-1] == ("custom", good), repr(seen))

session._park(2, task, Question("tags", {"path": str(root / "a.m4a"), "artist": "X", "album": "Y",
                                        "title": "Z"}))
tag_item = session.questions[-1]
seen.clear()
background.DownloaderSession._apply_tag_answer = lambda *a, **k: (_ for _ in ()).throw(
    AssertionError("replace must not re-tag"))
check("the menu for a conflict offers option 5 even without AcoustID here",
      session._offered_words("tags") == answers.menu_keys(True))
check("replace is accepted for a conflict", session.answer_question(tag_item.id, "replace")["ok"])
session._resolve_question(tag_item)
check("replace downloads the track again", seen and seen[-1][0] == "replace", repr(seen))

print()
print("all passed" if FAILURES == 0 else f"{FAILURES} failed")
sys.exit(1 if FAILURES else 0)
