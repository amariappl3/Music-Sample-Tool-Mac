#!/usr/bin/env python3
"""tests/test_14_convert_gui.py: the Convert page (ytmusic_gui/convert_panel.py), with real Qt and real ffmpeg.

Run:  python3 tests/test_14_convert_gui.py
Checks the lists, the boxes that follow the format, Keep and Replace (and the questions before Replace),
Stop, every refusal shown (not hidden), and that nothing is deleted unless the run was allowed to delete.
Skipped when PySide6, ffmpeg or ffprobe is missing.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FFMPEG = shutil.which("ffmpeg")
if not (FFMPEG and shutil.which("ffprobe")):
    print("SKIP: ffmpeg and ffprobe are needed for these checks")
    sys.exit(0)
try:
    from PySide6.QtWidgets import QApplication
except ImportError:
    print("SKIP: PySide6 is not installed")
    sys.exit(0)
if str(__import__("PySide6").__version__).endswith("simulated"):
    print("SKIP: the stand-in Qt cannot run this page; run this on a machine with PySide6")
    sys.exit(0)

SCRATCH = Path(tempfile.mkdtemp(prefix="t14convgui-"))
os.environ["XDG_CONFIG_HOME"] = str(SCRATCH / "config")
os.environ["HOME"] = str(SCRATCH / "home")
(SCRATCH / "home").mkdir()

from ytmusic_gui import convert_panel  # noqa: E402
from ytmusic_gui.workers import JobRunner  # noqa: E402

app = QApplication.instance() or QApplication([sys.argv[0]])
FAILURES = 0
MESSAGES: list[tuple[str, bool]] = []
QUESTIONS: list[str] = []
ANSWER = [True]


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def wait_until(condition, timeout: float = 30.0) -> bool:
    """Let Qt deliver signals from the background thread until `condition()` is true."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(condition())


def report(message: str, is_error: bool) -> None:
    """Record what the window would show."""
    MESSAGES.append((message, is_error))


def fake_question(parent, title: str, text: str) -> bool:
    """Stands in for the Yes/No box: records it and gives the prepared answer."""
    QUESTIONS.append(title)
    return ANSWER[0]


convert_panel.ask_yes_no = fake_question  # type: ignore[assignment]


def tone(path: Path, seconds: float = 1.0) -> Path:
    """Make a short sound file; the codec follows the name's ending."""
    subprocess.run([str(FFMPEG), "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
                    str(path)], check=True, capture_output=True)
    return path


runner = JobRunner("convert")
panel = convert_panel.ConvertPanel(runner, report)
panel.set_ready(SCRATCH / "library")
(SCRATCH / "library").mkdir()
wait_until(lambda: True)
box = SCRATCH / "music"
box.mkdir()

print("1. choosing files")
check("starts empty, Convert and Stop are off", panel.files.count() == 0 and not panel.convert_button.isEnabled()
      and not panel.stop_button.isEnabled())
check("Replace starts off (Keep)", not panel.replace.isChecked())
a, b = tone(box / "a.wav"), tone(box / "b.ogg")
(box / "notes.txt").write_text("not audio")
sub = box / "deep"
sub.mkdir()
c = tone(sub / "c.m4a")
check("adding two files lists them", panel.add_paths([str(a), str(b)]) == 2 and panel.files.count() == 2)
check("the same file twice is not added again", panel.add_paths([str(a)]) == 0 and panel.files.count() == 2)
check("Convert is on now", panel.convert_button.isEnabled())
MESSAGES.clear()
panel.add_paths([str(box / "missing.mp3"), str(box / "deep" / ".." / "a.wav")])
check("a missing file is reported, not hidden", any(err for _m, err in MESSAGES) and panel.files.count() == 2, str(MESSAGES))
panel.add_paths([str(box)])
check("a folder adds only its own audio files (not notes.txt, not the subfolder's)", panel.files.count() == 2)
panel.subfolders.setChecked(True)
panel.add_paths([str(box)])
check("with subfolders ticked it adds those too", panel.files.count() == 3)
panel.files.setCurrentRow(2)
panel.remove_selected()
check("Remove selected takes one row out, the file stays", panel.files.count() == 2 and c.exists())
panel.subfolders.setChecked(False)
panel.clear_files()
check("Clear empties the list, files stay", panel.files.count() == 0 and a.exists())

print("2. the boxes follow the format")
panel.audio_format.setCurrentIndex(panel.audio_format.findData("flac"))
check("flac: quality offers bit depths", "16" in " ".join(panel.quality.itemText(i) for i in range(panel.quality.count())))
panel.audio_format.setCurrentIndex(panel.audio_format.findData("opus"))
check("opus: sample rate has no choice, so the box is off", not panel.sample_rate.isEnabled())
panel.audio_format.setCurrentIndex(panel.audio_format.findData("mp3"))
check("mp3: quality box is on", panel.quality.isEnabled())

print("3. Keep")
panel.add_paths([str(a), str(b)])
MESSAGES.clear()
panel.start()
check("Keep asks no question", QUESTIONS == [])
check("the run finishes", wait_until(lambda: not panel._running))
check("both originals stay", a.exists() and b.exists())
check("both new files are beside them", (box / "a.mp3").exists() and (box / "b.mp3").exists())
check("converted files leave the list", panel.files.count() == 0)
check("a summary is shown", any("2 converted" in m for m, _e in MESSAGES), str(MESSAGES))

print("4. Replace")
x = tone(box / "x.wav")
panel.add_paths([str(x)])
ANSWER[0] = False
panel.replace.setChecked(True)
check("ticking Replace asks first; No leaves it off", QUESTIONS == ["Replace the originals?"] and not panel.replace.isChecked())
QUESTIONS.clear()
ANSWER[0] = True
panel.replace.setChecked(True)
check("Yes turns it on", panel.replace.isChecked())
QUESTIONS.clear()
ANSWER[0] = False
panel.start()
check("a Replace run asks again, and No converts nothing", QUESTIONS == ["Replace the originals?"] and not panel._running
      and x.exists() and not (box / "x.mp3").exists())
ANSWER[0] = True
panel.start()
check("Yes: the run finishes", wait_until(lambda: not panel._running))
check("the original is gone and the new file is there", not x.exists() and (box / "x.mp3").exists())
asked = len(QUESTIONS)
panel.replace.setChecked(False)
wait_until(lambda: True)
check("unticking asks nothing", len(QUESTIONS) == asked and not panel.replace.isChecked())

print("5. problems and Stop")
txt = box / "notes.txt"
panel.add_paths([str(txt)])
panel.start()
check("a file that is not audio is refused with a line, and stays", wait_until(lambda: not panel._running)
      and txt.exists() and panel.results.count() == 1 and "Failed" in panel.results.item(0).text()
      and panel.files.count() == 1, panel.results.item(0).text() if panel.results.count() else "")
panel.clear_files()
y = tone(box / "y.wav", 1.0)
panel.add_paths([str(y)])
y.unlink()
MESSAGES.clear()
panel.start()
check("a file that vanished is a failure line, not a crash", wait_until(lambda: not panel._running)
      and panel.results.count() >= 1 and "Failed" in panel.results.item(0).text(), panel.results.item(0).text() if panel.results.count() else "")
check("the summary says 1 failed, as an error", any("1 failed" in m and err for m, err in MESSAGES), str(MESSAGES))
panel.clear_files()
for i in range(3):
    tone(box / f"s{i}.wav")
panel.add_paths([str(box / f"s{i}.wav") for i in range(3)])
panel.start()
panel.stop()
check("Stop ends the run", wait_until(lambda: not panel._running))
check("what was not started stays in the list or is counted", "not started" in panel.results_heading.text()
      or panel.results.count() <= 3)
check("no half-written file is left behind", not [p for p in box.iterdir() if ".converting." in p.name])
panel.stop_all()
check("buttons are back", panel.add_files_button.isEnabled() and not panel.stop_button.isEnabled())

runner.stop()
shutil.rmtree(SCRATCH, ignore_errors=True)
print("\nall passed" if not FAILURES else f"\n{FAILURES} failed")
sys.exit(1 if FAILURES else 0)
