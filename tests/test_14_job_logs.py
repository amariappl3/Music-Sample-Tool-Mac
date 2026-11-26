"""tests/test_14_job_logs.py: the Show logs window (ytmusic_gui/job_logs.py) with the real core. No network.

Each check says what it guards against. Covers:
  1. the Downloads page has a Show logs button that opens one window (reused);
  2. the window opens on the newest job with warnings, and its text is that job's log;
  3. "All jobs" shows every job with a header, and names a job whose log cannot be read;
  4. the picker and the text always agree (no stale text under a new choice);
  5. a job whose log has expired falls back to All jobs, with a note;
  6. Copy puts only the shown text on the clipboard and writes no file;
  7. Live re-reads a log that changes, and stops re-reading when hidden;
  8. a window with no warnings says so (no crash, no empty screen);
  9. the window shows log text as plain text (escape codes are not interpreted).

SAFE ON YOUR OWN MACHINE: a throw-away HOME and runtime folder; a fake screen (offscreen).
Run: python tests/test_14_job_logs.py   (needs PySide6; prints PASS/FAIL; exit = failures)
"""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="t14-joblogs-"))
(_TMP / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

try:
    import PySide6  # noqa: F401
except ImportError:
    print("SKIP: PySide6 is not installed")
    sys.exit(0)

from PySide6.QtCore import QCoreApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([sys.argv[0]])
import importlib  # noqa: E402

constants = importlib.import_module("ytmusic_cli.constants")
job_notes = importlib.import_module("ytmusic_cli.job_notes")
downloader_client = importlib.import_module("ytmusic_cli.downloader_client")
job_logs = importlib.import_module("ytmusic_gui.job_logs")
workers = importlib.import_module("ytmusic_gui.workers")
downloads_panel = importlib.import_module("ytmusic_gui.downloads_panel")
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def pump(seconds=2.0, until=None):
    """Run the Qt event loop until `until()` is true or the time is up."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.02)
    return until() if until is not None else True


def make_job(job_id: int, label: str, lines: list[str]) -> None:
    """Write one job's warnings to its log and its report (as the worker does)."""
    with job_notes.job_scope(job_id, label) as collected:
        for line in lines:
            job_notes.note(line)
    downloader_client._save_report({
        "job": job_id, "label": "song", "tracks": 1, "ok": 1, "parked": 0, "answered": 0, "auto": 0,
        "when": int(time.time()), "failed": [],
        "notes": [{"when": int(time.time()), "text": t} for t in collected.take()],
    })


def age_log(job_id: int, seconds: float) -> None:
    """Make a job's log look that old (its file time), for the expiry checks."""
    path = job_notes._log_path(job_id)
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


# ============================================================ setup
make_job(1, "Song one", ["  [sidecar] Chromaprint not found. Install: sudo apt install libchromaprint-tools"])
make_job(2, "Song two", ["  [sidecar] AcoustID error: the service said no"])

poll = workers.JobRunner("test-poll")
parent = QCoreApplication.instance()

# ============================================================ 1. the button
print("1. the Downloads page button")
panel_poll = workers.JobRunner("test-downloads")
panel_work = workers.JobRunner("test-work")
panel = downloads_panel.DownloadsPanel(panel_work, panel_poll, lambda *_a: None, lambda: None)
check("the Downloads page has a Show logs button", hasattr(panel, "logs_button") and panel.logs_button.text() == "Show logs")
panel.open_logs()
first = panel._log_window
panel.open_logs()
check("Show logs reuses one window", panel._log_window is first and first is not None)

# ============================================================ 2. newest job
print("2. opens on the newest job")
w = job_logs.JobLogWindow(poll, None)
w.show_newest()
check("the window reads on open", pump(3, lambda: w.text.toPlainText() != ""), w.text.toPlainText()[:80])
check("the picker selects the newest job", w.picker.currentData() == 2, str(w.picker.currentData()))
check("the text is job 2's warning", "AcoustID error" in w.text.toPlainText() and "Chromaprint" not in w.text.toPlainText(),
      w.text.toPlainText()[:120])

# ============================================================ 3. all jobs
print("3. All jobs")
w.picker.setCurrentIndex(w.picker.findData(job_logs._ALL_JOBS))
check("All jobs shows both jobs", pump(3, lambda: "=== Job 1" in w.text.toPlainText() and "=== Job 2" in w.text.toPlainText()),
      w.text.toPlainText()[:160])
broken = job_notes._log_path(1)
saved = broken.read_bytes()
broken.unlink()
broken.symlink_to(_TMP / "elsewhere.txt")           # a link where a log should be: refused, and named
w.refresh()
check("All jobs names a job whose log cannot be read",
      pump(3, lambda: "could not read this job's log" in w.text.toPlainText()), w.text.toPlainText()[:200])
broken.unlink()
broken.write_bytes(saved)
broken.chmod(0o600)

# ============================================================ 4. picker and text agree
print("4. picker and text agree")
w.picker.setCurrentIndex(w.picker.findData(1))
check("picking job 1 shows job 1's text",
      pump(3, lambda: "Chromaprint" in w.text.toPlainText() and w.picker.currentData() == 1),
      w.text.toPlainText()[:120])
check("the picker still says job 1 after the read", w.picker.currentData() == 1)

# ============================================================ 5. expiry
print("5. an expired log falls back")
age_log(1, constants._DL_NOTE_LIFETIME + 600)
w.picker.setCurrentIndex(w.picker.findData(1))
w.refresh()
check("an expired job's report is gone and All jobs is shown",
      pump(3, lambda: w.picker.currentData() == job_logs._ALL_JOBS and "=== Job 2" in w.text.toPlainText()),
      f"{w.picker.currentData()} {w.text.toPlainText()[:80]!r}")
check("the fallback says why", "showing all jobs" in w.status.text() or "48 hours" in w.status.text(), w.status.text())
make_job(1, "Song one", ["  [sidecar] Chromaprint not found. Install: sudo apt install libchromaprint-tools"])

# ============================================================ 6. copy
print("6. copy")
files_before = sorted(p.name for p in (_TMP / "run").rglob("*"))
w.picker.setCurrentIndex(w.picker.findData(2))
pump(2, lambda: w.picker.currentData() == 2 and "AcoustID" in w.text.toPlainText())
w.copy()
clip = QApplication.clipboard().text()
check("Copy puts the shown text on the clipboard", clip == w.text.toPlainText() and "AcoustID" in clip, clip[:80])
check("Copy writes no new file", sorted(p.name for p in (_TMP / "run").rglob("*")) == files_before)

# ============================================================ 7. live
print("7. live updates")
w.live.setChecked(True)
w.show()
with job_notes.job_scope(2, "Song two") as more:
    job_notes.note("  [sidecar] a later warning for job 2")
check("Live shows a new warning while the window is open",
      pump(8, lambda: "a later warning" in w.text.toPlainText()), w.text.toPlainText()[-120:])
w.hide()
check("the Live timer stops when the window is hidden", not w._timer.isActive())

# ============================================================ 8. no warnings
print("8. no warnings at all")
for path in (_TMP / "run" / constants._STATE_DIR_NAME).glob("job-*.log"):
    path.unlink()
(_TMP / "run" / constants._STATE_DIR_NAME / constants._DL_REPORTS_NAME).unlink(missing_ok=True)
w2 = job_logs.JobLogWindow(poll, None)
w2.show_newest()
check("with no warnings the window says so", pump(3, lambda: "No job has logged" in w2.text.toPlainText()),
      w2.text.toPlainText()[:80])

# ============================================================ 9. plain text
print("9. plain text")
make_job(3, "Song three", ["  [sidecar] AcoustID error: \x1b[31mred\x1b[0m"])
w3 = job_logs.JobLogWindow(poll, None)
w3.show_newest()
pump(3, lambda: "AcoustID" in w3.text.toPlainText())
check("escape codes are not shown or interpreted", "\x1b" not in w3.text.toPlainText())

print()
if fails:
    print(f"{len(fails)} FAILED: " + ", ".join(fails))
    sys.exit(1)
print("all passed")
