"""Tests for the Mac support of 14.1.3_Mac (ytmusic_cli/macos.py and the code that uses it).

Run from the project folder:
    python tests/test_14_macos.py

On Linux every Mac code path is checked by SIMULATING a Mac: macos.IS_MAC is
switched on, and Apple's tools, the keyring library and FileVault are
replaced by small fakes that record what they were given. That proves the
logic and the safety rules, not that macOS itself behaves as expected.
On a real Mac, section 9 also runs LIVE checks against macOS (the private
temp folder, FileVault, Apple's signature check on a system app, a
Keychain round trip with a throw-away entry, psutil, and who macOS says is
on the other end of a socket: stage 1 of the Mac peer check, see
ytmusic_cli/macos.py, "WHO IS ON THE OTHER END OF A SOCKET").

What it checks:
  1. on Linux, every Mac function answers "not here" without failing
  2. the private temp folder: only a real 0700 folder of yours, short enough
  3. the Keychain: only the real macOS backend is used; store, read, delete
  4. saved logins use the Keychain on a Mac and secret-tool on Linux
  5. opened logins on a Mac go to the private temp folder; FileVault off is
     said once a day
  6. browsers: /Applications apps, trusted only when Apple's checks pass;
     DYLD_* variables are removed before a browser starts
  7. notifications: the text reaches AppleScript only as data
  8. the orphan reaper without /proc (psutil), and a clear warning without psutil
  9. live checks on a real Mac (skipped elsewhere)
 10. the lock tool leaves Mac-only libraries out of the Linux lock
 11. the Mac peer check (shadow stage): macOS's answer is read strictly, and
     another account is warned about, never silently allowed
Each check prints PASS, FAIL or SKIP; the exit code is the number of failures.
"""
import contextlib
import io
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
REAL_MAC = sys.platform == "darwin"
# A throw-away home, config and runtime folder (short paths: macOS limits socket paths).
_home = Path(tempfile.mkdtemp(prefix="tm-", dir="/tmp"))
os.environ.update(HOME=str(_home), XDG_CONFIG_HOME=str(_home / "cfg"))
os.environ.pop("XDG_RUNTIME_DIR", None)

from ytmusic_cli import hardening, keyring_logins, macos, mpv_cleanup, signin  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.ui import TerminalUI, set_ui  # noqa: E402

FAILURES = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def skip(name: str, why: str) -> None:
    """Print a SKIP line (not a failure)."""
    print(f"  SKIP  {name}  ({why})")


class Recorder(TerminalUI):
    """Records every message instead of printing it."""
    def __init__(self):
        self.said: list[tuple[str, bool]] = []

    def say(self, text="", *, error=False):
        self.said.append((str(text), error))


def private_dir(name: str, mode: int = 0o700) -> Path:
    """A new folder in the throw-away home with the given permissions."""
    path = _home / name
    path.mkdir()
    path.chmod(mode)
    return path


def fake_program(name: str, body: str) -> Path:
    """An executable Python script that stands in for a macOS tool."""
    path = _home / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}\n")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
print("1. on Linux, every Mac function answers 'not here'")
if REAL_MAC:
    skip("the 'not a Mac' answers", "this is a Mac")
else:
    check("not a Mac: no temp folder, no browser apps, no FileVault answer, no notification",
          macos.user_temp_dir() is None and macos.browser_apps("firefox") == []
          and macos.filevault_on() is None and macos.desktop_notice("t", "x") is False)
    check("... and no signature verdict (never 'trusted' off a Mac)",
          macos.app_signature_ok("/Applications/Firefox.app/Contents/MacOS/firefox")[0] is False)

# From here on: a simulated Mac (on a real Mac this changes nothing).
macos.IS_MAC = True
keyring_logins.IS_MAC = True

# ---------------------------------------------------------------------------
print("2. the private temp folder ($TMPDIR)")
good = private_dir("T")
os.environ["TMPDIR"] = str(good)
check("a 0700 folder of yours is used", macos.user_temp_dir() == good.resolve(), str(macos.user_temp_dir()))
open_dir = private_dir("T2", 0o755)
os.environ["TMPDIR"] = str(open_dir)
check("a folder others can open is refused", macos.user_temp_dir() is None)
os.environ["TMPDIR"] = "relative/T"
check("a relative path is refused", macos.user_temp_dir() is None)
long_dir = _home / ("x" * 70)
long_dir.mkdir(mode=0o700)
os.environ["TMPDIR"] = str(long_dir)
check("a path too long for sockets (macOS: 104 bytes) is refused", macos.user_temp_dir() is None)
os.environ["TMPDIR"] = str(good)
hardening._private_state_dir.cache_clear()
state = hardening._private_state_dir()
check("the tool's private state folder goes inside it (no $XDG_RUNTIME_DIR on a Mac)",
      state == good.resolve() / "ytmusic-cli" and state.stat().st_mode & 0o777 == 0o700, str(state))

# ---------------------------------------------------------------------------
print("3. the Keychain (through the keyring library)")
store: dict = {}


class PasswordDeleteError(Exception):
    """keyring's 'no such entry' error."""


class KeyringError(Exception):
    """keyring's general error."""


def install_fake_keyring(backend_module: str) -> None:
    """Put a fake keyring library in sys.modules, whose backend lives in `backend_module`."""
    backend = type("Keyring", (), {})
    backend.__module__ = backend_module
    errors = types.ModuleType("keyring.errors")
    errors.KeyringError, errors.PasswordDeleteError = KeyringError, PasswordDeleteError
    fake = types.ModuleType("keyring")
    fake.get_keyring = lambda: backend()
    fake.set_password = lambda service, user, value: store.__setitem__((service, user), value)
    fake.get_password = lambda service, user: store.get((service, user))

    def delete(service, user):
        if (service, user) not in store:
            raise PasswordDeleteError("none")
        del store[(service, user)]
    fake.delete_password = delete
    fake.errors = errors
    sys.modules["keyring"], sys.modules["keyring.errors"] = fake, errors


real_keyring = sys.modules.get("keyring"), sys.modules.get("keyring.errors")
SEALED = b"-----BEGIN PGP MESSAGE-----\nabc\n-----END PGP MESSAGE-----\n"
install_fake_keyring("keyring.backends.macOS")
macos.keychain_store("youtube", SEALED)
check("store: the ENCRYPTED text is kept under service 'ytmusic-cli', entry 'login:youtube'",
      store == {("ytmusic-cli", "login:youtube"): SEALED.decode()}, str(store))
check("lookup: the same bytes come back", macos.keychain_lookup("youtube") == SEALED)
check("delete: removed; deleting again is not an error",
      macos.keychain_delete("youtube") is True and macos.keychain_delete("youtube") is False and not store)
check("lookup of a missing login: None", macos.keychain_lookup("nothing") is None)
install_fake_keyring("keyrings.alt.file")
try:
    macos.keychain_store("youtube", SEALED)
    refused = ""
except YTMusicWrapperError as exc:
    refused = str(exc)
check("a keyring backend that is NOT the macOS Keychain (e.g. a plain file) is refused",
      "not the macOS Keychain" in refused and not store, refused)
sys.modules["keyring"] = None              # type: ignore[assignment]   # "not installed"
sys.modules.pop("keyring.errors", None)
try:
    macos.keychain_lookup("youtube")
    missing = ""
except YTMusicWrapperError as exc:
    missing = str(exc)
check("keyring not installed: a clear message naming the fix", "pip install keyring" in missing, missing)

# ---------------------------------------------------------------------------
print("4. saved logins use the Keychain on a Mac")
install_fake_keyring("keyring.backends.macOS")
calls: list = []
keyring_logins._secret_tool = lambda args, data=b"": calls.append(args)    # must NOT be used on a Mac
keyring_logins._keyring_store("main", SEALED)
check("store goes to the Keychain, never secret-tool",
      store.get(("ytmusic-cli", "login:main")) == SEALED.decode() and not calls)
check("lookup reads it back", keyring_logins._keyring_lookup("main") == SEALED and not calls)
keyring_logins._keyring_delete("main")
check("delete removes it", ("ytmusic-cli", "login:main") not in store and not calls)
keyring_logins.IS_MAC = False
keyring_logins._secret_tool = lambda args, data=b"": (calls.append(args)
                                                      or subprocess.CompletedProcess(args, 0, SEALED, b""))
looked = keyring_logins._keyring_lookup("main")
check("with IS_MAC off (Linux) the same call still uses secret-tool (unchanged)",
      looked == SEALED and bool(calls) and calls[-1][0] == "lookup", str(calls))
keyring_logins.IS_MAC = True

# ---------------------------------------------------------------------------
print("5. opened logins on a Mac, and the FileVault warning")
rec = Recorder()
set_ui(rec)
keyring_logins.filevault_on = lambda: False
unlocked = keyring_logins._unlocked_dir()
check("opened logins go to <private temp>/ytmusic-cli/unlocked, 0700",
      unlocked == good.resolve() / "ytmusic-cli" / "unlocked" and unlocked.stat().st_mode & 0o777 == 0o700,
      str(unlocked))
warned = [text for text, err in rec.said if "FileVault" in text and err]
check("FileVault off: a warning says the copy is on disk and how to turn FileVault on",
      len(warned) == 1 and "is off" in warned[0] and "Privacy & Security" in warned[0], str(rec.said))
keyring_logins._unlocked_dir()
check("... said once a day, not on every command",
      len([t for t, _e in rec.said if "FileVault" in t]) == 1)
stamp = state / ".said-filevault"
check("... remembered in a private stamp file (0600)", stamp.is_file() and stamp.stat().st_mode & 0o777 == 0o600)
keyring_logins.filevault_on = lambda: True
stamp.unlink()
rec.said.clear()
keyring_logins._unlocked_dir()
check("FileVault on: nothing is said", not rec.said, str(rec.said))
os.environ["TMPDIR"] = str(open_dir)
hardening._private_state_dir.cache_clear()
try:
    keyring_logins._unlocked_dir()
    no_folder = ""
except YTMusicWrapperError as exc:
    no_folder = str(exc)
check("no safe private folder: a login is not opened anywhere else (clear error)", bool(no_folder))
os.environ["TMPDIR"] = str(good)
hardening._private_state_dir.cache_clear()

# ---------------------------------------------------------------------------
print("6. browsers in /Applications, judged by Apple's signature checks")
paths = macos.browser_apps("firefox")
check("Firefox is looked for in /Applications and ~/Applications",
      paths == ["/Applications/Firefox.app/Contents/MacOS/firefox",
                f"{_home}/Applications/Firefox.app/Contents/MacOS/firefox"], str(paths))
check("every browser the tool knows has a Mac app name",
      all(macos.browser_apps(names[0]) for _n, _l, names, _c in signin._SIGNIN_BROWSERS))
app = _home / "Fake Browser.app" / "Contents" / "MacOS"
app.mkdir(parents=True)
program = app / "fake"
program.write_text("#!/bin/sh\nexit 0\n")
program.chmod(0o755)
check("the .app around a program is found; a plain program has none",
      macos.app_bundle(str(program)) == _home / "Fake Browser.app" and macos.app_bundle("/usr/bin/env") is None)
log = _home / "tools.log"
ok_tool = fake_program("ok", f"import sys\nopen({str(log)!r}, 'a').write(repr(sys.argv[1:]) + '\\n')")
bad_tool = fake_program("bad", "import sys\nsys.exit(3)")
real_system_tool = macos._system_tool
macos._system_tool = lambda path: {macos._CODESIGN: str(ok_tool), macos._SPCTL: str(ok_tool)}.get(path)
verdict = macos.app_signature_ok(str(program))
lines = log.read_text().splitlines() if log.exists() else []
check("both checks pass: trusted", verdict == (True, ""), str(verdict))
check("... codesign --verify --deep --strict, then spctl --assess --type execute, on the .app",
      len(lines) == 2 and "--deep" in lines[0] and "--strict" in lines[0] and "Fake Browser.app" in lines[0]
      and "--assess" in lines[1] and "execute" in lines[1], str(lines))
check("... the sign-in menu calls it 'signed by its maker' (_program_trust -> 'root')",
      signin._program_trust(str(program)) == ("root", ""), str(signin._program_trust(str(program))))
macos._system_tool = lambda path: {macos._CODESIGN: str(bad_tool), macos._SPCTL: str(ok_tool)}.get(path)
check("a broken or missing signature: only 'yours' (needs `cookies user-browsers on`), with the reason",
      signin._program_trust(str(program))[0] == "user"
      and "signature" in signin._program_trust(str(program))[1])
macos._system_tool = lambda path: {macos._CODESIGN: str(ok_tool), macos._SPCTL: str(bad_tool)}.get(path)
check("Gatekeeper refuses it: only 'yours', with the reason",
      "Gatekeeper" in signin._program_trust(str(program))[1])
macos._system_tool = lambda path: None
check("Apple's tools not at their system paths: never trusted",
      signin._program_trust(str(program))[0] == "user")
macos._system_tool = real_system_tool
writable = fake_program("writable", "pass")
writable.chmod(0o777)
check("a root-owned system tool is accepted; one that others can change is not",
      macos._system_tool("/bin/sh") == "/bin/sh" and macos._system_tool(str(writable)) is None)
if os.getuid() != 0:
    check("... nor a program in your own home (owned by you, not root)",
          macos._system_tool(str(ok_tool)) is None)
os.environ.update(DYLD_INSERT_LIBRARIES="/x/evil.dylib", DYLD_LIBRARY_PATH="/x", LD_PRELOAD="/x/e.so")
env = signin._browser_launch_env()
check("DYLD_* (the Mac's LD_*) and LD_* are removed before a browser starts",
      not any(k.startswith(("DYLD_", "LD_")) for k in env))
for name in ("DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH", "LD_PRELOAD"):
    os.environ.pop(name)

# ---------------------------------------------------------------------------
print("7. notifications: text is data, never AppleScript")
log.unlink()
macos._system_tool = lambda path: str(ok_tool) if path == macos._OSASCRIPT else None
sent = macos.desktop_notice("-Title", '--x" & do shell script "touch /tmp/pwned" & "')
args = eval(log.read_text().splitlines()[0])            # noqa: S307 - our own test log
script = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
check("osascript gets a FIXED script; title and text come after it as separate arguments",
      sent and script == list(macos._NOTICE_SCRIPT) and args[-2] == "Title"
      and args[-1].startswith('x" & do shell script'), repr(args))
check("... a leading '-' is removed, so text can never be read as an option",
      not args[-2].startswith("-") and not args[-1].startswith("-"))
macos._system_tool = real_system_tool

# ---------------------------------------------------------------------------
print("8. the orphan reaper without /proc (psutil)")
mpv_cleanup._PROC = Path("/nonexistent-proc")
mpv_cleanup._ORPHAN_MIN_AGE = 0
try:
    import psutil  # noqa: F401
    have_psutil = True
except ImportError:
    have_psutil = False
if not have_psutil:
    skip("the psutil reaper", "psutil is not installed here: pip install psutil")
else:
    fake_mpv = fake_program("mpv", "import time\ntime.sleep(60)")
    sock = _home / "ytm-test" / "mpv.sock"
    tagged = dict(os.environ, YTMUSIC_CLI_KEEPALIVE="fg-999999")     # owner long gone
    orphan = subprocess.Popen([str(fake_mpv), f"--input-ipc-server={sock}"], env=tagged)
    not_mpv = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)",
                                f"--input-ipc-server={sock}"], env=tagged)
    owned = subprocess.Popen([str(fake_mpv), f"--input-ipc-server={sock}"],
                             env=dict(os.environ, YTMUSIC_CLI_KEEPALIVE=f"fg-{os.getpid()}"))
    untagged = subprocess.Popen([str(fake_mpv), f"--input-ipc-server={sock}"])
    time.sleep(0.6)
    seen = {p.pid: p for p in mpv_cleanup._scan_psutil() or []}
    check("psutil finds your tagged processes, with their tag and command line",
          orphan.pid in seen and seen[orphan.pid].tag == b"fg-999999"
          and seen[orphan.pid].command[1] == str(fake_mpv) and untagged.pid not in seen, str(list(seen)))
    mpv_cleanup._reap_orphan_mpv()
    time.sleep(0.6)
    check("a tagged mpv whose owner is gone is stopped", orphan.poll() is not None)
    check("... a tagged process that is not mpv is spared", not_mpv.poll() is None)
    check("... a tagged mpv whose owner is alive is spared", owned.poll() is None)
    check("... an mpv without our tag (not ours) is never touched", untagged.poll() is None)
    for proc in (orphan, not_mpv, owned, untagged):
        proc.kill()
        proc.wait()
saved_psutil = sys.modules.get("psutil")
sys.modules["psutil"] = None                 # type: ignore[assignment]   # "not installed"
rec = Recorder()
set_ui(rec)
(state / ".said-psutil").unlink(missing_ok=True)
mpv_cleanup._reap_orphan_mpv()
mpv_cleanup._reap_orphan_mpv()
said = [text for text, err in rec.said if "psutil" in text and err]
check("psutil missing on a Mac: a warning with the fix, once a day (not silent, not on every command)",
      len(said) == 1 and "pip install psutil" in said[0], str(rec.said))
if saved_psutil is not None:
    sys.modules["psutil"] = saved_psutil
else:
    sys.modules.pop("psutil")

# ---------------------------------------------------------------------------
print("9. live checks on a real Mac")
if not REAL_MAC:
    skip("live macOS checks", "not a Mac: run this file on a Mac to check macOS itself")
else:
    if real_keyring[0] is not None:
        sys.modules["keyring"], sys.modules["keyring.errors"] = real_keyring   # type: ignore[assignment]
    else:
        sys.modules.pop("keyring", None)
        sys.modules.pop("keyring.errors", None)
    os.environ["TMPDIR"] = os.environ.get("YTM_REAL_TMPDIR", tempfile.gettempdir())
    real_temp = macos.user_temp_dir()
    check("macOS's private temp folder is found and safe", real_temp is not None, os.environ["TMPDIR"])
    macos.filevault_on.cache_clear()
    check("FileVault's state can be read (fdesetup)", macos.filevault_on() is not None)
    calculator = "/System/Applications/Calculator.app/Contents/MacOS/Calculator"
    if Path(calculator).exists():
        check("Apple's signature checks accept a system app (Calculator)",
              macos.app_signature_ok(calculator) == (True, ""), str(macos.app_signature_ok(calculator)))
    ok, why = macos.keychain_backend_ok()
    if not ok:
        skip("Keychain round trip", why)
    else:
        name = f"selftest-{os.getpid()}"
        macos.keychain_store(name, SEALED)
        back = macos.keychain_lookup(name)
        removed = macos.keychain_delete(name)
        check("Keychain round trip with a throw-away entry (stored, read, deleted)",
              back == SEALED and removed and macos.keychain_lookup(name) is None)
        profile_name = f"selftest-profile-{os.getpid()}"
        sample = (b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\t"
                  b"mac-profile-cookie-marker\n")
        old_new, old_ask = keyring_logins._ask_new_password, keyring_logins._ask_password
        keyring_logins._ask_new_password = lambda: "mac-profile-test-password"
        keyring_logins._ask_password = lambda _prompt: "mac-profile-test-password"
        profile_blob = b""
        try:
            profile_blob = keyring_logins._seal_cookie_profile(sample, profile_name)
            profile_opened = keyring_logins._open_cookie_profile(profile_blob, profile_name)
            check("AES-GCM profile ciphertext hides cookie values and opens with its Keychain key",
                  b"mac-profile-cookie-marker" not in profile_blob and profile_opened == sample)
            tampered = profile_blob[:-1] + bytes([profile_blob[-1] ^ 1])
            try:
                keyring_logins._open_cookie_profile(tampered, profile_name)
                tamper_rejected = False
            except YTMusicWrapperError:
                tamper_rejected = True
            check("tampering with an AES-GCM profile is refused", tamper_rejected)
        finally:
            keyring_logins._discard_cookie_profile_key(
                profile_name, keyring_logins._cookie_profile_key_id(profile_blob))
            keyring_logins._ask_new_password, keyring_logins._ask_password = old_new, old_ask
    # Stage 1 of the peer check: does macOS's LOCAL_PEERCRED answer read as expected?
    # If these fail, the layout in macos.py is wrong for this Mac: do NOT go on to stage 3.
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        check("macOS says who is on the other end of a socket pair: you (LOCAL_PEERCRED)",
              macos.peer_uid(left) == os.getuid() and macos.peer_uid(right) == os.getuid(),
              f"peer_uid gave {macos.peer_uid(left)!r}, you are {os.getuid()}")
    sock_dir = Path(tempfile.mkdtemp(prefix="pc-", dir=str(real_temp or _home)))
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(sock_dir / "s.sock"))
        server.listen(1)
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(sock_dir / "s.sock"))
        conn, _addr = server.accept()
        with client, conn:
            check("... and of a real socket file, from both ends (as mpv's and the downloader's)",
                  macos.peer_uid(conn) == os.getuid() and macos.peer_uid(client) == os.getuid(),
                  f"{macos.peer_uid(conn)!r} / {macos.peer_uid(client)!r}")
            rec = Recorder()
            set_ui(rec)
            check("... the shadow check allows it without a warning",
                  hardening._peer_credentials_ok(conn) and not rec.said, str(rec.said))
            set_ui(TerminalUI())
    finally:
        server.close()
        shutil.rmtree(sock_dir, ignore_errors=True)

# ---------------------------------------------------------------------------
print("10. the lock tool keeps Mac-only libraries out of the Linux lock")
sys.path.insert(0, str(PROJECT / "tools"))
import lock_dependencies  # noqa: E402

names = {r.name for r in lock_dependencies.read_requirements_in(PROJECT / "requirements.in")}
if REAL_MAC:
    check("on a Mac psutil and keyring are locked, in requirements-macos.lock",
          {"psutil", "keyring"} <= names and lock_dependencies.LOCK.name == "requirements-macos.lock")
else:
    check("on Linux psutil and keyring (marked for a Mac) are not locked, in requirements.lock",
          not {"psutil", "keyring"} & names and lock_dependencies.LOCK.name == "requirements.lock", str(names))

# ---------------------------------------------------------------------------
print("11. the Mac peer check, shadow stage (simulated on Linux)")
check("macOS's answer: version 0 gives its uid", macos.parse_xucred(struct.pack("=II", 0, 501) + bytes(68)) == 501)
check("... another version, a short answer or no bytes: 'macOS did not say' (None), never a guess",
      [macos.parse_xucred(x) for x in (struct.pack("=II", 1, 501), b"\0" * 7, b"", None, "text")] == [None] * 5)
if not REAL_MAC:
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    with left, right:
        check("on Linux, peer_uid answers None (Linux uses SO_PEERCRED instead)", macos.peer_uid(left) is None)
        check("... and the Linux check still accepts your own socket", hardening._peer_credentials_ok(left))


class NoPeercred:
    """The socket module as a Mac has it, for _peer_credentials_ok: no SO_PEERCRED."""
    SOL_SOCKET = socket.SOL_SOCKET


asked: list = []
saved = (hardening.socket, hardening.IS_MAC, hardening.peer_uid, hardening._mac_peer_warned)
hardening.socket, hardening.IS_MAC, hardening._mac_peer_warned = NoPeercred, True, False   # type: ignore[assignment]
try:
    for answer, name in ((os.getuid(), "you"), (None, "no answer"), (os.getuid() + 4242, "another account")):
        hardening.peer_uid = lambda sock, a=answer: (asked.append(a), a)[1]   # type: ignore[assignment]
        rec = Recorder()
        set_ui(rec)
        err = io.StringIO()
        os.environ["YTMUSIC_TRACE"] = "1"
        with contextlib.redirect_stderr(err):
            allowed = hardening._peer_credentials_ok(object())   # type: ignore[arg-type]
            again = hardening._peer_credentials_ok(object())     # type: ignore[arg-type]
        os.environ.pop("YTMUSIC_TRACE")
        warned = [s for s, _e in rec.said if "another account" in s]
        if name == "you":
            check("simulated Mac, you on the other end: allowed, macOS was asked, nothing said",
                  allowed and again and asked and not rec.said and "shadow" not in err.getvalue())
        elif name == "no answer":
            check("... macOS gives no answer: allowed (shadow stage), with a trace line, no warning",
                  allowed and not rec.said and "did not say" in err.getvalue(), err.getvalue())
        else:
            check("... another account: allowed for now, but WARNED (once per run, naming the uid)",
                  allowed and again and len(warned) == 1 and str(os.getuid() + 4242) in warned[0]
                  and rec.said[0][1], str(rec.said))
            check("... the trace never carries a path or the uid", "/" not in err.getvalue()
                  and str(os.getuid() + 4242) not in err.getvalue(), err.getvalue())
finally:
    hardening.socket, hardening.IS_MAC, hardening.peer_uid, hardening._mac_peer_warned = saved  # type: ignore[assignment]

set_ui(TerminalUI())
print("all passed" if not FAILURES else f"{FAILURES} failed")
sys.exit(FAILURES)
