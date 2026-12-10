"""tests/test_gdrive_window.py: the `transfer` command, the default Drive folder, and the window's Settings field (M4).

Covers:
  1. `transfer` parses --status/--log/--stop (exclusive), dispatches to the same functions as `download --status/--log/--stop`
     and needs no sign-in banner; help topic exists;
  2. default Drive folder: unset -> None; set/forget; other keys in gdrive.json kept; file private (0600); bad names
     refused (empty after strip is "forget", `/`, control characters, too long); a damaged or wrong-typed file is an
     error, never "unset";
  3. `gdrive folder` (show, set, --clear, --json) and `gdrive upload` using the saved folder, an explicit
     --remote-folder winning;
  4. the Settings dialog shows the saved folder, saves it on OK, refuses a bad one without closing, empty forgets it;
  5. services.gdrive_upload_preview / gdrive_upload: the command's lines before its question, nothing queued by the
     preview, the saved default folder named (not the built-in one), a control character in a path refused (never
     stripped into another file's name), not signed in refused, the request the downloader gets matches the command's;
  6. the window: UploadDialog's choices (convert-only options greyed and dropped), and the Downloads page's
     Upload to Drive flow: check -> ask -> queue on Yes only; No queues nothing; a refusal is reported, not hidden.

SAFE ON YOUR OWN MACHINE: throw-away HOME, Qt offscreen, no network.
Run: python3 tests/test_gdrive_window.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import importlib
import inspect
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
_TMP = Path(tempfile.mkdtemp(prefix="t-gwin-"))
for sub in ("run", "cfg", "lib"):
    (_TMP / sub).mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication([sys.argv[0]])
constants = importlib.import_module("ytmusic_cli.constants")
gdrive_auth = importlib.import_module("ytmusic_cli.gdrive_auth")
commands_gdrive = importlib.import_module("ytmusic_cli.commands_gdrive")
commands_download = importlib.import_module("ytmusic_cli.commands_download")
cli = importlib.import_module("ytmusic_cli.cli")
help_text = importlib.import_module("ytmusic_cli.help_text")
settings_module = importlib.import_module("ytmusic_gui.settings")
Err = constants.YTMusicWrapperError
fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def raises(fn, *a, **k):
    """The YTMusicWrapperError `fn` raises, or None."""
    try:
        fn(*a, **k)
    except Err as exc:
        return exc
    return None


parser = cli._build_parser()
# ---- 1. transfer
for argv, attr in ((["transfer"], None), (["transfer", "--status"], "status"), (["transfer", "--stop"], "stop"),
                   (["transfer", "--log", "7"], "job_log")):
    ns = parser.parse_args(argv)
    check(f"1a parse {argv}", ns.command == "transfer" and (attr is None or bool(getattr(ns, attr))))
with contextlib.redirect_stderr(io.StringIO()):
    try:
        parser.parse_args(["transfer", "--stop", "--status"])
        both = False
    except SystemExit:
        both = True
check("1b --status and --stop together are refused", both)
calls = []
commands_download._cmd_download_status = lambda j, o=None: calls.append(("status", o)) or 0
commands_download._cmd_download_stop = lambda j: calls.append(("stop",)) or 0
commands_download._cmd_download_log = lambda n, j: calls.append(("log", n)) or 0
for argv in (["transfer"], ["transfer", "--stop"], ["transfer", "--log", "7"]):
    commands_download._cmd_transfer(parser.parse_args(argv), False)
check("1c dispatch: default is status, then stop, then log 7", [c[0] for c in calls] == ["status", "stop", "log"] and calls[2] == ("log", 7), str(calls))
check("1d the help topic exists and names the three actions", all(w in help_text.HELP_TOPICS["transfer"] for w in ("--status", "--log", "--stop")))

# ---- 2. default folder
check("2a unset -> None", gdrive_auth.default_folder() is None)
gdrive_auth.set_default_folder("  Music Backup ")
check("2b set is trimmed and read back", gdrive_auth.default_folder() == "Music Backup")
path = gdrive_auth.settings_path()
check("2c the settings file is private (0600)", path.stat().st_mode & 0o777 == 0o600)
data = json.loads(path.read_text())
data["client_file"] = "/x/y.json"
path.write_text(json.dumps(data))
gdrive_auth.set_default_folder("Other")
check("2d other keys survive a change", json.loads(path.read_text()) == {"client_file": "/x/y.json", "folder": "Other"})
for label, bad in (("slash", "a/b"), ("newline", "a\nb"), ("control", "a\x07b"), ("too long", "x" * 201)):
    err = raises(gdrive_auth.set_default_folder, bad)
    check(f"2e refused: {label}", err is not None and gdrive_auth.default_folder() == "Other", str(err))
gdrive_auth.set_default_folder("   ")
check("2f blank forgets it and keeps other keys", gdrive_auth.default_folder() is None and json.loads(path.read_text()) == {"client_file": "/x/y.json"})
path.write_text('{"folder": 5}')
check("2g a wrong-typed value is an error, not 'unset'", raises(gdrive_auth.default_folder) is not None)
path.write_text("{broken")
check("2h a damaged file is an error", raises(gdrive_auth.default_folder) is not None
      and raises(gdrive_auth.set_default_folder, "X") is not None and path.read_text() == "{broken")
path.unlink()

# ---- 3. gdrive folder + upload default
def run(argv):
    """Run a gdrive command; (exit code, stdout)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = commands_gdrive._cmd_gdrive(parser.parse_args(argv), "--json" in argv)
    return code, buf.getvalue()


code, out = run(["gdrive", "folder"])
check("3a show with nothing saved names the built-in folder", code == 0 and constants.GDRIVE_DEFAULT_FOLDER in out and "built-in" in out, out)
code, out = run(["gdrive", "folder", "Tunes"])
check("3b set", code == 0 and "'Tunes'" in out and gdrive_auth.default_folder() == "Tunes", out)
code, out = run(["gdrive", "folder", "--clear"])
check("3c clear", code == 0 and gdrive_auth.default_folder() is None, out)
gdrive_auth.set_default_folder("Tunes")
gdrive_auth.status = lambda: gdrive_auth.SignInInfo(True, "a@b.c", constants.GDRIVE_SCOPE, None, False)
lib = _TMP / "lib"
song = lib / "s.mp3"
song.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x01" * 400)
song.chmod(0o600)
ns = parser.parse_args(["gdrive", "upload", str(song)])
commands_gdrive._prepare_upload(ns, lib)
check("3d upload without --remote-folder uses the saved folder", ns.remote_folder == "Tunes")
ns = parser.parse_args(["gdrive", "upload", str(song), "--remote-folder", "Explicit"])
commands_gdrive._prepare_upload(ns, lib)
check("3e an explicit --remote-folder wins", ns.remote_folder == "Explicit")

# ---- 4. the Settings dialog
dialog = settings_module.SettingsDialog(settings_module.WindowSettings())
check("4a the dialog shows the saved folder", dialog.drive_folder.text() == "Tunes")
dialog.drive_folder.setText("Changed")
dialog._ok()
check("4b OK saves it", gdrive_auth.default_folder() == "Changed" and dialog.result() == 1)
dialog = settings_module.SettingsDialog(settings_module.WindowSettings())
dialog.drive_folder.setText("bad/name")
dialog._ok()
check("4c a bad name is refused, the dialog stays open and says why, the old value stays",
      dialog.result() == 0 and "Not saved" in dialog.problem.text() and gdrive_auth.default_folder() == "Changed")
dialog = settings_module.SettingsDialog(settings_module.WindowSettings())
dialog.drive_folder.setText("")
dialog._ok()
check("4d empty forgets it", gdrive_auth.default_folder() is None)

# ---- 5. services: the window's upload calls, compared with the command's
import time  # noqa: E402

sent: list[dict] = []
commands_gdrive._dl_request = lambda request, start=False: (sent.append(request) or
                                                            {"ok": True, "job": 41, "files": len(request["paths"])})
services = importlib.import_module("ytmusic_cli.services")
gdrive_auth.set_default_folder("Saved")
lines = services.gdrive_upload_preview([str(song)], outdir=str(lib))
check("5a the preview names the saved default folder", any("'Saved'" in x for x in lines), str(lines))
check("5b the preview queues nothing", sent == [])
lines = services.gdrive_upload([str(song)], outdir=str(lib), replace_remote=True)
check("5c upload queues once and says the job", len(sent) == 1 and lines[-1].startswith("Queued as job 41"), str(lines))
check("5d ... and its summary names the folder actually used (the saved default)",
      any("'Saved'" in x for x in lines) and not any(f"'{constants.GDRIVE_DEFAULT_FOLDER}'" in x for x in lines), str(lines))
check("5e ... and says the earlier Drive copy goes to Drive's trash", any("Drive's trash" in x for x in lines))
ns = parser.parse_args(["gdrive", "upload", str(song), "--replace-remote"])
commands_gdrive._prepare_upload(ns, lib)
sent.clear()
commands_gdrive._send_upload(ns, lib)
from_command = sent[-1]
sent.clear()
services.gdrive_upload([str(song)], outdir=str(lib), replace_remote=True)
check("5f the window sends the downloader exactly the request the command sends", sent[-1] == from_command,
      f"{sent[-1]} != {from_command}")
# "a<newline>b.mp3" with the newline taken out is "ab.mp3", a real, uploadable file: stripping would send IT.
other = lib / "ab.mp3"
shutil.copyfile(song, other)
other.chmod(0o600)
odd = lib / "a\nb.mp3"
sent.clear()
error = raises(services.gdrive_upload, [str(odd)], outdir=str(lib))
check("5g a path with a control character is refused, never stripped into another file's name",
      error is not None and "Nothing can be uploaded" in str(error) and sent == [], f"{error} / sent {sent}")
other.unlink()
error = raises(services.gdrive_upload_preview, [str(lib / "nope.mp3")], outdir=str(lib))
check("5h a missing file is refused with a reason", error is not None and "nope.mp3" in str(error), str(error))
signed_in = gdrive_auth.status
gdrive_auth.status = lambda: gdrive_auth.SignInInfo(False, None, None, None, False)
error = raises(services.gdrive_upload_preview, [str(song)], outdir=str(lib))
check("5i not signed in: refused before any file is read, and says how to sign in",
      error is not None and "gdrive login" in str(error), str(error))
gdrive_auth.status = signed_in

# ---- 6. the window: UploadDialog and the Downloads page's Upload to Drive
upload_dialog = importlib.import_module("ytmusic_gui.upload_dialog")
downloads_panel = importlib.import_module("ytmusic_gui.downloads_panel")
workers = importlib.import_module("ytmusic_gui.workers")
dlg = upload_dialog.UploadDialog(lib)
check("6a Check files is off with nothing chosen", not dlg.check_button.isEnabled())
check("6b adding a file twice lists it once", dlg.add_paths([str(song), str(song)]) == 1 and dlg.paths.count() == 1)
check("6c Check files is on now", dlg.check_button.isEnabled())
check("6d without a conversion, quality and --replace are off", not dlg.quality.isEnabled() and not dlg.replace_local.isEnabled())
dlg.convert_to.setCurrentIndex(dlg.convert_to.findData("mp3"))
check("6e with a conversion they are on, and quality offers mp3 bitrates",
      dlg.quality.isEnabled() and dlg.replace_local.isEnabled() and dlg.quality.findData("320k") > 0)
dlg.replace_local.setChecked(True)
dlg.quality.setCurrentIndex(dlg.quality.findData("320k"))
dlg.folder.setText("  Mixes  ")
dlg.replace_remote.setChecked(True)
picked = dlg.choices()
check("6f the choices are the command's options", picked.paths == [str(song)] and picked.convert_to == "mp3"
      and picked.quality == "320k" and picked.replace_local and picked.replace_remote and picked.folder == "Mixes"
      and not picked.recursive and not picked.allow_outside, str(picked))
dlg.convert_to.setCurrentIndex(0)
picked = dlg.choices()
check("6g turning the conversion off drops quality and --replace (never sent without a conversion)",
      picked.convert_to is None and picked.quality is None and not picked.replace_local, str(picked))
check("6h the choices are exactly services.gdrive_upload's keyword arguments (no option lost between them)",
      set(picked.as_kwargs()) | {"outdir"} == set(inspect.signature(services.gdrive_upload).parameters), str(picked.as_kwargs()))
dlg.paths.setCurrentRow(0)
dlg.remove_selected()
check("6i Remove takes it off the list and turns Check files off", dlg.paths.count() == 0 and not dlg.check_button.isEnabled())


def wait_until(condition, timeout=20.0):
    """Let Qt deliver the work runner's results until `condition()` holds."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


class FakeDialog:
    """Stands in for UploadDialog: accepted (or not) at once, with fixed choices."""
    accept = True

    def __init__(self, root, parent=None):
        self.root = root

    def exec(self):
        return downloads_panel.QDialog.DialogCode.Accepted if FakeDialog.accept else downloads_panel.QDialog.DialogCode.Rejected

    def choices(self):
        return upload_dialog.UploadChoices(paths=[str(song)], replace_remote=True)


messages: list[tuple[str, bool]] = []
answers: list[bool] = []
asked: list[str] = []
downloads_panel.UploadDialog = FakeDialog
downloads_panel.ask_yes_no = lambda parent, title, text: asked.append(text) or answers.pop(0)
work, poll = workers.JobRunner("t-gwin-work"), workers.JobRunner("t-gwin-poll")
panel = downloads_panel.DownloadsPanel(work, poll, lambda m, e: messages.append((m, e)), lambda: None)
panel.refresh = lambda: None                          # no background downloader in this test
check("6j Upload to Drive is off until the library is known", not panel.upload_button.isEnabled())
panel.set_ready(None, lib)
check("6k ... and on once it is, even before YouTube Music is ready", panel.upload_button.isEnabled())
sent.clear()
answers.append(False)
panel.upload_to_drive()
check("6l the check runs and its lines are asked about", wait_until(lambda: asked != []) and "Upload these files" in asked[-1]
      and "'Saved'" in asked[-1], str(asked))
check("6m No queues nothing and says so", wait_until(lambda: any("Cancelled" in m for m, _e in messages)) and sent == [],
      str(messages))
answers.append(True)
panel.upload_to_drive()
check("6n Yes queues it once and says the job", wait_until(lambda: any("Queued as job 41" in m for m, _e in messages))
      and len(sent) == 1 and sent[0]["replace_remote"] is True and sent[0]["library_root"] == str(lib), str(messages))
asked.clear()
FakeDialog.accept = False
panel.upload_to_drive()
wait_until(lambda: False, 0.3)
check("6o Cancel in the dialog checks and asks nothing", asked == [] and len(sent) == 1)
FakeDialog.accept = True
gdrive_auth.status = lambda: gdrive_auth.SignInInfo(False, None, None, None, False)
messages.clear()
panel.upload_to_drive()
check("6p not signed in: reported as a problem, nothing asked or queued",
      wait_until(lambda: any(e and "gdrive login" in m for m, e in messages)) and asked == [] and len(sent) == 1,
      str(messages))
gdrive_auth.status = signed_in
panel.set_ready(None, None)
check("6q after an update (no library) the button is off again", not panel.upload_button.isEnabled())

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
shutil.rmtree(_TMP, ignore_errors=True)
sys.exit(len(fails))
