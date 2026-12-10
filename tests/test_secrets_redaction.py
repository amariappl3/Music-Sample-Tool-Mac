"""tests/test_secrets_redaction.py: secrets never escape into trace lines, job logs, reports or child programs.

Staged with the Google Drive work (docs: "Staging for Google Drive Integration", sections
"Secrets" and "Token storage"); it checks code that exists today, so it runs now.

Each check says what it guards against. Covers:
  1. redact_secrets(): every secret shape (headers, bearer and Google tokens, client
     secrets, YouTube login cookies, secret URL parameters, JSON fields) is hidden, its
     label kept; ordinary text ("exit code=1", job numbers) is left readable;
  2. register_secret()/forget_secret(): exact values hidden in any form, longest first;
     short values refused; the registry cap;
  3. _trace(): a planted secret never reaches the trace output (what AND where);
  4. job_notes.note(): a planted secret never reaches the job log file or the terminal;
  5. downloader_client._save_report(): no planted secret in the saved report, on the
     first save and on the merge path; the file is still valid JSON;
  6. the AcoustID key is registered as soon as it is accepted;
  7. keyring_logins save_secret/load_secret/delete_secret with a stand-in keyring:
     round trip, registration on load, locked keyring = error (never "no secret"),
     damaged entry = error, delete that leaves the entry = error, name validation;
  8. secret_lock(): a second holder gives up after the time limit; a planted symlink
     as the lock file is refused;
  9. child programs (yt-dlp, mpv's helper) get no token variables in their environment;
 10. no keyring = no secrets (staging doc 8.2, option a): without secret-tool, without a
     desktop session bus, or with a silent keyring service, every call fails with the clear
     "needs the desktop keyring" message, a locked keyring says "locked", a silent one is
     never taken for "no secret", and nothing secret is written anywhere on disk.

SAFE ON YOUR OWN MACHINE: a throw-away HOME and runtime folder; no network; no real keyring
(the keyring tool is replaced by an in-memory stand-in).
Run: python3 tests/test_secrets_redaction.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="t-secrets-"))
(_TMP / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
for _name in ("YTMUSIC_TRACE", "ACOUSTID_API_KEY", "YT_ACOUSTID_KEY_FILE"):
    os.environ.pop(_name, None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

hardening = importlib.import_module("ytmusic_cli.hardening")
job_notes = importlib.import_module("ytmusic_cli.job_notes")
downloader_client = importlib.import_module("ytmusic_cli.downloader_client")
secret_files = importlib.import_module("ytmusic_cli.secret_files")
keyring_logins = importlib.import_module("ytmusic_cli.keyring_logins")
ytdl_launcher = importlib.import_module("ytmusic_cli.ytdl_launcher")
YTMusicWrapperError = importlib.import_module("ytmusic_cli.constants").YTMusicWrapperError

fails: list[str] = []

# Canaries: unique strings that must never be seen in any output.
ACCESS = "ya29.CANARYaccessTOKENabcdef0123456789"
REFRESH = "1//0CANARYrefreshTOKENabcdef0123456789"
CLIENT_SECRET = "GOCSPX-CANARYclientSECRET0123"
UPLOAD_ID = "CANARYuploadID-ABCxyz0123456789"
SAPISID = "CANARYsapisidVALUE0123"
OPAQUE = "CANARYopaqueVALUEnoShape42"          # no recognisable shape: only registration can hide it
CANARIES = (ACCESS, REFRESH, CLIENT_SECRET, UPLOAD_ID, SAPISID, OPAQUE)


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def leaked(text):
    """The canaries (shortened) found in `text`; empty when none leaked."""
    return [c[:14] for c in CANARIES if c in text]


def hostile_message():
    """One line carrying every canary in a different, realistic shape."""
    return (f"POST https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&upload_id={UPLOAD_ID} "
            f"Authorization: Bearer {ACCESS} refresh_token={REFRESH} "
            f'{{"client_secret": "{CLIENT_SECRET}"}} Cookie: SAPISID={SAPISID}; x=1 opaque {OPAQUE}')


# ---------------------------------------------------------------- 1. patterns
r = hardening.redact_secrets
check("1a Authorization header value hidden, label kept",
      r("Authorization: Bearer abcDEF123456") == "Authorization: [hidden]", r("Authorization: Bearer abcDEF123456"))
check("1b bare bearer token hidden", ACCESS not in r(f"token was bearer {ACCESS}"))
check("1c Google access token hidden anywhere", ACCESS not in r(f"x{ACCESS[0:0]} {ACCESS}."))
check("1d Google refresh token hidden", REFRESH not in r(f"got {REFRESH}"))
check("1e Google client secret hidden", CLIENT_SECRET not in r(f"secret {CLIENT_SECRET}"))
check("1f YouTube login cookie hidden by name", SAPISID not in r(f"SAPISID={SAPISID}; other"))
check("1g Cookie header hidden to end of line", "abc" not in r("Cookie: a=abc; b=def"))
check("1h upload_id URL parameter hidden, rest of URL kept",
      r(f"https://h/p?uploadType=resumable&upload_id={UPLOAD_ID}&x=1")
      == "https://h/p?uploadType=resumable&upload_id=[hidden]&x=1",
      r(f"https://h/p?uploadType=resumable&upload_id={UPLOAD_ID}&x=1"))
check("1i OAuth ?code= parameter hidden", "4/0AbC" not in r("http://127.0.0.1:5000/?state=s&code=4/0AbCdEf"))
check("1j JSON secret fields hidden",
      not leaked(r(json.dumps({"access_token": ACCESS, "refresh_token": REFRESH, "client_secret": CLIENT_SECRET}))))
check("1k ordinary text untouched: exit code, job numbers, key file wording",
      r("exit code=1; job 7 track 3 of 10; the key file is missing") ==
      "exit code=1; job 7 track 3 of 10; the key file is missing")
check("1l non-string input does not raise", r(12345) == "12345")
tree = hardening.redact_tree({"notes": [{"text": f"Bearer {ACCESS}"}], ACCESS: (REFRESH, 3), "n": 5})
check("1m redact_tree: nested values, keys and tuples", not leaked(json.dumps(tree, default=list)), str(tree)[:200])

# ---------------------------------------------------------------- 2. registration
hardening.register_secret(OPAQUE)
check("2a registered value hidden in any context", OPAQUE not in r(f"...{OPAQUE}..."))
hardening.register_secret("short")
check("2b values shorter than 8 characters are not registered", r("a short word") == "a short word")
outer = "CANARYouterSECRETcontains" + OPAQUE
hardening.register_secret(outer)
check("2c longest secret hidden whole (no fragment left)", "CANARYouter" not in r(outer), r(outer))
hardening.forget_secret(outer)
check("2d forget_secret stops hiding a value", "CANARYouter" in r(outer))
saved = set(hardening._registered_secrets)
hardening._registered_secrets.clear()
for i in range(hardening._SECRET_MAX_REGISTERED + 5):
    hardening.register_secret(f"filler-secret-{i:04d}")
check("2e registry is capped", len(hardening._registered_secrets) == hardening._SECRET_MAX_REGISTERED)
hardening._registered_secrets.clear()
hardening._registered_secrets.update(saved)

# ---------------------------------------------------------------- 3. trace
os.environ["YTMUSIC_TRACE"] = "1"
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    hardening._trace("where", hostile_message())
    hardening._trace(f"where {ACCESS}", "count 3")
    hardening._trace("where", f"bare opaque {OPAQUE} and refresh {REFRESH}")
os.environ.pop("YTMUSIC_TRACE")
out = buf.getvalue()
check("3a trace output carries no secret (message and location)", not leaked(out), out[:300])
check("3b trace still prints (redaction does not silence it)", out.count("[trace]") == 3, out[:300])

# ---------------------------------------------------------------- 4. job notes
with job_notes.job_scope(901, "t") as _collector:
    job_notes.note("upload failed: " + hostile_message())
log_text = job_notes.read_job_log(901)
check("4a job log file carries no secret", not leaked(log_text) and "upload failed" in log_text, log_text[:300])
buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    job_notes.note("outside a job: " + hostile_message())
check("4b a note outside a job (terminal) carries no secret", not leaked(buf.getvalue()), buf.getvalue()[:300])

# ---------------------------------------------------------------- 5. reports
def report(job, msg):
    """A report entry in the shape DownloaderSession._report() makes."""
    now = int(__import__("time").time())
    return {"job": job, "label": f"label {OPAQUE}", "tracks": 1, "ok": 0, "parked": 0, "answered": 0, "auto": 0,
            "notes": [{"when": now, "text": msg}], "failed": [{"title": f"t {ACCESS}", "error": msg, "when": now}],
            "when": now}


first = report(902, hostile_message())
check("5a first save succeeds", downloader_client._save_report(first))
check("5b merge save succeeds", downloader_client._save_report(report(902, "again " + hostile_message())))
raw = downloader_client._dl_file(downloader_client._DL_REPORTS_NAME).read_text()
check("5c saved reports carry no secret (both saves)", not leaked(raw), raw[:300])
check("5d saved reports are still valid JSON", isinstance(json.loads(raw), list))
check("5e the caller's entry is left as made (for a retry)", OPAQUE in first["label"])

# ---------------------------------------------------------------- 6. AcoustID key
key = "CANARYacoustidKEY77"
os.environ["ACOUSTID_API_KEY"] = key
secret_files._ACOUSTID_KEY_CACHE = None
secret_files._resolve_acoustid_key()
check("6a the AcoustID key is registered when accepted", key not in r(f"lookup with {key}"))
os.environ.pop("ACOUSTID_API_KEY")


# ---------------------------------------------------------------- 7. keyring API (stand-in keyring)
class FakeKeyring:
    """An in-memory stand-in for secret-tool: store/lookup/clear on attribute tuples."""

    def __init__(self):
        self.items, self.locked, self.refuse_clear = {}, False, False

    def __call__(self, arguments, data=b""):
        verb, attrs = arguments[0], arguments[1:]
        if verb == "store":
            attrs = attrs[2:]                                   # drop --label X
        key = tuple(attrs)
        if self.locked:
            return subprocess.CompletedProcess(arguments, 1, b"", b"")
        if verb == "store":
            self.items[key] = bytes(data)
            return subprocess.CompletedProcess(arguments, 0, b"", b"")
        if verb == "lookup":
            found = key in self.items
            return subprocess.CompletedProcess(arguments, 0 if found else 1, self.items.get(key, b""), b"")
        if verb == "clear":
            if self.refuse_clear:
                return subprocess.CompletedProcess(arguments, 1, b"", b"denied")
            self.items.pop(key, None)
            return subprocess.CompletedProcess(arguments, 0, b"", b"")
        raise AssertionError(verb)


fake = FakeKeyring()
real_require = keyring_logins._require_keyring_tools
real_secret_tool = keyring_logins._secret_tool
real_locked = keyring_logins._keyring_locked
keyring_logins._require_keyring_tools = lambda: None          # section 10 tests the real check
keyring_logins._secret_tool = fake
keyring_logins._keyring_locked = lambda: fake.locked
keyring_logins.IS_MAC = False   # the stand-in is secret-tool; on a Mac the Keychain branch is checked by tests/test_keychain_secrets.py
token = json.dumps({"access_token": "CANARYtok-" + "a" * 30, "refresh_token": "CANARYref-" + "b" * 30}).encode()
keyring_logins.save_secret("gdrive-token", token)
check("7a stored text is base64, not the raw token", b"CANARYtok" not in next(iter(fake.items.values())))
hardening._registered_secrets.clear()
check("7b load returns exactly what was saved", keyring_logins.load_secret("gdrive-token") == token)
check("7c a loaded token's fields are registered (hidden in output)",
      "CANARYtok" not in r("access CANARYtok-" + "a" * 30) and "CANARYref" not in r("CANARYref-" + "b" * 30))
check("7d a missing secret is None", keyring_logins.load_secret("other") is None)
check("7e a secret never collides with a saved login (different attribute)",
      all("login" not in k for k in fake.items))
fake.locked = True
try:
    keyring_logins.load_secret("gdrive-token")
    check("7f locked keyring is an error, never 'no secret'", False)
except YTMusicWrapperError:
    check("7f locked keyring is an error, never 'no secret'", True)
fake.locked = False
fake.items[("application", "ytmusic-cli", "secret", "broken")] = b"!!not base64!!"
try:
    keyring_logins.load_secret("broken")
    check("7g damaged entry is an error", False)
except YTMusicWrapperError:
    check("7g damaged entry is an error", True)
for bad in ("../x", "UPPER", "", "a" * 65, "with space"):
    try:
        keyring_logins.save_secret(bad, b"x")
        check(f"7h invalid name refused: {bad!r}", False)
    except YTMusicWrapperError:
        pass
check("7h invalid names refused", not any(f.startswith("7h") for f in fails))
for bad_data in (b"", b"x" * (keyring_logins._NAMED_SECRET_MAX_BYTES + 1), "text"):
    try:
        keyring_logins.save_secret("ok", bad_data)
        check("7i empty, oversized or non-bytes data refused", False)
    except YTMusicWrapperError:
        pass
check("7i empty, oversized or non-bytes data refused", "7i empty, oversized or non-bytes data refused" not in fails)
fake.refuse_clear = True
try:
    keyring_logins.delete_secret("gdrive-token")
    check("7j a delete the keyring refuses is an error (never a false 'signed out')", False)
except YTMusicWrapperError:
    check("7j a delete the keyring refuses is an error (never a false 'signed out')", True)
fake.refuse_clear = False
keyring_logins.delete_secret("gdrive-token")
check("7k delete removes the entry", keyring_logins.load_secret("gdrive-token") is None)
keyring_logins.delete_secret("gdrive-token")
check("7l deleting an absent secret succeeds", True)

# ---------------------------------------------------------------- 8. secret_lock
keyring_logins._SECRET_LOCK_WAIT = 0.3
with keyring_logins.secret_lock("gdrive-token"):
    try:
        with keyring_logins.secret_lock("gdrive-token"):
            check("8a a second holder gives up after the time limit", False)
    except YTMusicWrapperError:
        check("8a a second holder gives up after the time limit", True)
with keyring_logins.secret_lock("gdrive-token"):
    check("8b the lock can be taken again once released", True)
lock_path = hardening._private_state_dir() / ".secret-planted.lock"
lock_path.symlink_to(_TMP / "elsewhere")
try:
    with keyring_logins.secret_lock("planted"):
        check("8c a planted symlink as the lock file is refused", False)
except YTMusicWrapperError:
    check("8c a planted symlink as the lock file is refused", not (_TMP / "elsewhere").exists())

# ---------------------------------------------------------------- 9. child environment
os.environ.update(GDRIVE_TOKEN=ACCESS, GOOGLE_OAUTH_REFRESH=REFRESH, YTMUSIC_SECRET=OPAQUE)
env = ytdl_launcher.child_env()
check("9a no token variable reaches a child program", not leaked(json.dumps(env)), sorted(env)[:20])
check("9b the allow-list itself names nothing secret-like",
      not [k for k in ytdl_launcher.CHILD_ENV_KEYS if any(w in k.upper() for w in ("TOKEN", "SECRET", "OAUTH", "KEY"))])

# ---------------------------------------------------------------- 10. no keyring (option a)
NO_KEYRING = "needs the desktop keyring"
DISK_CANARY = "CANARYmustNeverReachDisk-0123456789"


def error_of(call):
    """Run `call`; return the YTMusicWrapperError text, or None if it did not raise one."""
    try:
        call()
    except YTMusicWrapperError as exc:
        return str(exc)
    return None


keyring_logins._require_keyring_tools = real_require
saved_env = {k: os.environ.get(k) for k in ("DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")}

# 10a: secret-tool missing.
real_resolve = keyring_logins._resolve_tool


def no_tool(name, fallbacks=()):
    """Stand-in for _resolve_tool: secret-tool is not installed."""
    raise YTMusicWrapperError("not found")


keyring_logins._resolve_tool = no_tool
msg = error_of(lambda: keyring_logins.save_secret("gdrive-token", DISK_CANARY.encode()))
check("10a no secret-tool: clear 'needs the keyring' error", bool(msg) and NO_KEYRING in msg
      and "not installed" in msg, msg)
check("10b ... for load and delete too", all(NO_KEYRING in (error_of(c) or "") for c in (
    lambda: keyring_logins.load_secret("gdrive-token"), lambda: keyring_logins.delete_secret("gdrive-token"))))
keyring_logins._resolve_tool = lambda name, fallbacks=(): "/usr/bin/" + name

# 10c: no desktop session bus (as over SSH).
os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
check("10c no session bus detected without the variable or the bus socket",
      not keyring_logins._session_bus_present())
msg = error_of(lambda: keyring_logins.load_secret("gdrive-token"))
check("10d no session bus: clear 'needs the keyring' error", bool(msg) and NO_KEYRING in msg
      and "no desktop session" in msg, msg)

# 10e: the bus socket in the runtime folder counts as a session.
import socket  # noqa: E402
bus = socket.socket(socket.AF_UNIX)
bus.bind(str(Path(os.environ["XDG_RUNTIME_DIR"]) / "bus"))
check("10e a session bus socket in the runtime folder is detected", keyring_logins._session_bus_present())
os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=/nonexistent"
check("10f the session bus variable is detected", keyring_logins._session_bus_present())

# 10g-10j: a session exists but the keyring service is silent, locked, or usable.
fail_tool = lambda arguments, data=b"": subprocess.CompletedProcess(arguments, 1, b"", b"")  # noqa: E731
keyring_logins._secret_tool = fail_tool


def silent():
    """Stand-in for _keyring_locked: the keyring service does not answer."""
    raise YTMusicWrapperError("no answer")


keyring_logins._keyring_locked = silent
msg = error_of(lambda: keyring_logins.load_secret("gdrive-token"))
check("10g silent keyring service is an error, never 'no secret'", bool(msg) and NO_KEYRING in msg
      and "does not answer" in msg, msg)
msg = error_of(lambda: keyring_logins.save_secret("gdrive-token", DISK_CANARY.encode()))
check("10h silent keyring on save: clear error, 'Nothing was saved'", bool(msg) and NO_KEYRING in msg
      and "Nothing was saved" in msg, msg)
keyring_logins._keyring_locked = lambda: True
msg = error_of(lambda: keyring_logins.load_secret("gdrive-token"))
check("10i locked keyring says 'locked'", bool(msg) and "locked" in msg and NO_KEYRING not in msg, msg)
keyring_logins._keyring_locked = lambda: False
check("10j a usable, unlocked keyring without the entry is 'no secret' (None)",
      keyring_logins.load_secret("gdrive-token") is None)
msg = error_of(lambda: keyring_logins.save_secret("gdrive-token", DISK_CANARY.encode()))
check("10k a usable keyring that refuses to store: clear error", bool(msg) and "Nothing was saved" in msg, msg)

# 10l: after every failure above, the secret is nowhere on disk (no fallback file was written).
found_on_disk = []
for path in _TMP.rglob("*"):
    with contextlib.suppress(OSError):
        if path.is_file() and not path.is_symlink() and DISK_CANARY.encode() in path.read_bytes():
            found_on_disk.append(str(path.relative_to(_TMP)))
check("10l no secret was written to any file (no fallback)", not found_on_disk, found_on_disk)

bus.close()
for key, value in saved_env.items():
    if value is None:
        os.environ.pop(key, None)
    else:
        os.environ[key] = value
keyring_logins._resolve_tool = real_resolve
keyring_logins._secret_tool = real_secret_tool
keyring_logins._keyring_locked = real_locked

print(f"\n{len(fails)} failed" if fails else "\nall passed")
sys.exit(len(fails))
