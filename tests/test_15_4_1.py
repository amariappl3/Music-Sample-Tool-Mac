"""Tests for 15.4.1 that you can run on your own computer.

Run as your normal account (not root), from the project folder:
    python tests/test_15_4_1.py
(or pass the folder that holds 15.4.1_Mac.py and ytmusic_cli/). Use the same
Python/venv you run the tool with.

Safe to run: every test uses throw-away folders for HOME and the runtime
folder, so your real settings, saved logins, keyring, music library and your
own gpg-agent are never touched. One small folder, .t13-XXXX, is made inside
the project folder for the tests that need a folder that is yours and not
under /tmp; it is deleted at the end. Needs gpg, gpg-connect-agent and gpgconf in
/opt/homebrew/bin or /usr/local/bin (`brew install gnupg` puts them there; a Mac has
none in /usr/bin). Takes about 30 seconds.

Checks:
  1. each ytmusic_cli module imports on its own (fresh Python each time)
  2. a saved profile uses AES-GCM, hides cookie values, uses a Keychain-held
     wrapped key, and refuses a changed authentication tag
  3. every 12.2.1 command and subcommand still exists
  4. `cookies keep`: the password is asked once with keep on, every time
     with it off, again after forgetting; opened logins are deleted
  4. `cookies keep test` (the built-in self-test) passes
  5. browser ownership: root-owned programs pass, yours only with
     `cookies user-browsers on` (with a warning), unsafe ones never
  6. the browser starts without LD_PRELOAD and friends, PATH root-only
  7. mpv's private folder is in the runtime folder, and only our folders
     are ever deleted
  8. 15.4.1_Mac.py refuses to start when another account could change the code
  9. the background downloader starts from 15.4.1_Mac.py and stops
Prints PASS/FAIL per check; exit code 0 only if all passed.
"""
import contextlib
import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

if len(sys.argv) > 2:
    sys.exit(__doc__)
PROJECT = Path(sys.argv[1]).resolve() if len(sys.argv) == 2 else Path(__file__).resolve().parent.parent
ENTRY = PROJECT / "15.4.1_Mac.py"
if not ENTRY.is_file() or not (PROJECT / "ytmusic_cli").is_dir():
    sys.exit(f"{PROJECT} does not hold 15.4.1_Mac.py and ytmusic_cli/")
if os.getuid() == 0:
    sys.exit("Run this as your normal account, not root (the ownership checks need it).")

# A Mac allows only ~104 characters in a socket path (gpg-agent's lives under this folder), and macOS's own
# temp folder is already ~50, so on a Mac the throw-away folder goes in the short /private/tmp.
SCRATCH = Path(tempfile.mkdtemp(prefix="ytm13-test-",
                                dir=os.path.realpath("/tmp") if sys.platform == "darwin" else None))
os.chmod(SCRATCH, 0o700)
HOME = SCRATCH / "home"
RUNTIME = SCRATCH / "run"
OWN = Path(tempfile.mkdtemp(prefix=".t13-", dir=PROJECT))   # yours, not under /tmp
for folder in (HOME, RUNTIME):
    folder.mkdir(mode=0o700)
os.environ.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUNTIME), XDG_CONFIG_HOME=str(HOME / ".config"),
                  XDG_DATA_HOME=str(HOME / ".local/share"), XDG_CACHE_HOME=str(HOME / ".cache"))
for var in ("YTMUSIC_TRACE", "YTMUSIC_NO_COOKIE_FALLBACK"):
    os.environ.pop(var, None)
sys.path.insert(0, str(PROJECT))
RESULTS = []


def check(label, ok, detail=""):
    """Record and print one result."""
    RESULTS.append(bool(ok))
    print(f"  {'PASS' if ok else 'FAIL'}  {label}" + (f"  ({detail})" if detail and not ok else ""))


def run(*args, timeout=60):
    """Run 15.4.1_Mac.py with `args` in the throw-away HOME; return (exit code, output)."""
    done = subprocess.run([sys.executable, str(ENTRY), *args], capture_output=True, text=True,
                          timeout=timeout, stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout + done.stderr


MODULES = sorted(p.stem for p in (PROJECT / "ytmusic_cli").glob("*.py") if p.stem != "__init__")


class _Joined:
    """The login modules seen as one (they were one file, logins.py, before 13.1.0's split).

    Reading a name finds it in whichever module defines it. Replacing a name
    (as the tests do with the fake keyring) replaces it in every module that
    holds it, so code in the other modules sees the replacement too.
    """

    def __init__(self, *modules):
        object.__setattr__(self, "_modules", modules)

    def __getattr__(self, name):
        for module in self._modules:
            if name in vars(module):
                return vars(module)[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        holders = [m for m in sys.modules.values()
                   if getattr(m, "__name__", "").startswith("ytmusic_cli.") and name in vars(m)]
        if not holders:
            raise AttributeError(f"no ytmusic_cli module has {name}")
        for module in holders:
            setattr(module, name, value)

try:
    print("1. each module imports on its own")
    for name in MODULES:
        done = subprocess.run([sys.executable, "-c", f"import ytmusic_cli.{name}"], cwd=PROJECT,
                              capture_output=True, text=True, timeout=60)
        check(f"import ytmusic_cli.{name}", done.returncode == 0, done.stderr.strip()[-200:])

    from ytmusic_cli import cli, downloader_client, playback  # noqa: E402
    from ytmusic_cli import cookie_files, cookies_command, keyring_logins, signin  # noqa: E402
    logins = _Joined(signin, keyring_logins, cookie_files, cookies_command)

    print("2. imported cookie profiles are encrypted before storage")
    import base64
    marker = b"COOKIE_SECRET_MARKER"
    plain = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\t" + marker + b"\n"
    from ytmusic_cli import macos
    original_gpg, original_new = keyring_logins._gpg, keyring_logins._ask_new_password
    original_ask = keyring_logins._ask_password
    original_store, original_lookup = macos.keychain_store, macos.keychain_lookup
    keychain = {}
    crypto_calls = []
    def fake_gpg(arguments, data, password, home=None):
        crypto_calls.append(tuple(arguments))
        if "--decrypt" in arguments:
            try:
                clear = base64.b64decode(data.splitlines()[1], validate=True)
            except Exception:
                return subprocess.CompletedProcess([], 2, b"", b"bad ciphertext")
            return subprocess.CompletedProcess([], 0, clear, b"")
        sealed = b"-----BEGIN PGP MESSAGE-----\n" + base64.b64encode(data) + b"\n"
        return subprocess.CompletedProcess([], 0, sealed, b"")
    macos.keychain_store = lambda name, value: keychain.__setitem__(name, value)
    macos.keychain_lookup = lambda name: keychain.get(name)
    keyring_logins._gpg = fake_gpg
    keyring_logins._ask_new_password = lambda: "one shared password"
    keyring_logins._ask_password = lambda prompt: "one shared password"
    sealed = keyring_logins._seal_cookie_profile(plain, "unit")
    check("stored profile does not contain a cookie value", marker not in sealed)
    check("profile key is wrapped with AES-256 GPG",
          any("--cipher-algo" in call and call[call.index("--cipher-algo") + 1] == "AES256"
              for call in crypto_calls))
    check("AES-GCM profile opens through its wrapped Keychain key",
          keyring_logins._open_cookie_profile(sealed, "unit") == plain)
    try:
        keyring_logins._open_cookie_profile(sealed[:-1] + bytes([sealed[-1] ^ 1]), "unit")
        tamper_rejected = False
    except Exception:
        tamper_rejected = True
    check("tampered profile fails its authentication tag", tamper_rejected)
    keyring_logins._gpg = original_gpg
    keyring_logins._ask_new_password = original_new
    keyring_logins._ask_password = original_ask
    macos.keychain_store, macos.keychain_lookup = original_store, original_lookup

    print("3. every 12.2.1 command still exists")
    import argparse

    def names(parser, path=()):
        """Every command path in the argparse tree."""
        found = {" ".join(path)}
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for sub_name, sub in action.choices.items():
                    found |= names(sub, (*path, sub_name))
        return found
    have = names(cli._build_parser())
    expected = {"", "album", "artist", "charts", "cookies", "cookies choose", "cookies folder",
                "cookies import", "cookies keep", "cookies login", "cookies logout", "cookies remove",
                "cookies status", "cookies use", "download", "help", "lyrics", "pause", "play",
                "playlist", "queue", "queue add", "queue clear", "queue list", "queue play",
                "queue remove", "queue show", "queue sync", "related", "search", "skip", "song", "suggest"}
    check(f"all {len(expected)} commands of 12.2.1 present", expected <= have, str(sorted(expected - have)))
    check("new: cookies user-browsers", "cookies user-browsers" in have)

    print("4. cookies keep: when the password is asked")
    cookies = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tabc\n"
    sealed = logins._gpg(["--symmetric", "--armor", "--cipher-algo", "AES256", "--s2k-mode", "3",
                          "--s2k-digest-algo", "SHA512", "--s2k-count", "65011712", "--output", "-"],
                         cookies, "pw-for-test").stdout
    logins._secret_tool = lambda args, data=b"": subprocess.CompletedProcess(
        args, 0, sealed if args[0] == "lookup" else b"", b"")       # a fake keyring (Linux: secret-tool)
    logins._keyring_lookup = lambda name: sealed                    # ... and on a Mac: the Keychain call
    asked = []
    answers = iter([])
    logins._ask_password = lambda prompt: (asked.append(prompt), next(answers, "pw-for-test"))[1]
    cfg = logins._load_cookie_config()
    cfg.update(keyring_logins=["youtube"], keep_saved_login=False)
    logins._save_cookie_config(cfg)
    first = logins._unlock_keyring_login("youtube")
    logins._unlock_keyring_login("youtube")
    check("keep off: asked every time (2 of 2)", len(asked) == 2)
    check("opened login has the right content", first.read_bytes() == cookies)
    cfg = logins._load_cookie_config()
    cfg["keep_saved_login"] = True
    logins._save_cookie_config(cfg)
    asked.clear()
    a, b = logins._unlock_keyring_login("youtube"), logins._unlock_keyring_login("youtube")
    check("keep on: asked once for two uses", len(asked) == 1)
    check("keep on: still a new per-command copy each time", a != b and a.name.startswith("use-"))
    logins._forget_kept_passwords()
    asked.clear()
    logins._unlock_keyring_login("youtube")
    check("after forgetting: asked again", len(asked) == 1)
    logins._forget_kept_passwords()
    answers = iter(["wrong", "pw-for-test"])
    asked.clear()
    with contextlib.redirect_stderr(io.StringIO()):
        logins._unlock_keyring_login("youtube")
    check("wrong then right password: asked twice", len(asked) == 2)
    logins._delete_unlocked_copies()
    check("opened logins deleted at the end of the command", not a.exists() and not b.exists())
    logins._stop_tool_agent(logins._tool_gnupg_home())

    print("4. cookies keep test")
    code, out = run("cookies", "keep", "test")
    check("cookies keep test passes", code == 0, out.strip().splitlines()[-1] if out.strip() else "")

    print("5. browser ownership")
    trust = logins._program_trust
    system_program = "/bin/sh" if sys.platform == "darwin" else "/usr/bin/gpg"      # a Mac has no /usr/bin/gpg
    check(f"{system_program} is root-owned", trust(system_program)[0] == "root")
    for link in ("/usr/bin/pinentry", "/usr/bin/editor", "/usr/bin/x-www-browser"):
        if os.path.islink(link):
            check(f"symlink chain {link} followed", trust(link)[0] in ("root", "no"))
            break
    mine = OWN / "mybrowser"
    mine.write_text("#!/bin/sh\nexit 0\n")
    mine.chmod(0o755)
    check("a program in your home folder is 'user' level", trust(str(mine))[0] == "user", trust(str(mine))[1])
    mine.chmod(0o757)
    check("world-writable is refused", trust(str(mine))[0] == "no")
    mine.chmod(0o755)
    shared = Path(tempfile.mkdtemp(dir="/tmp"))
    os.chmod(shared, 0o755)
    in_tmp = shared / "b"
    in_tmp.write_text("#!/bin/sh\n")
    in_tmp.chmod(0o755)
    check("a program under /tmp is refused", trust(str(in_tmp))[0] == "no")
    shutil.rmtree(shared, ignore_errors=True)
    cfg = logins._load_cookie_config()
    cfg["allow_user_browsers"] = False
    logins._save_cookie_config(cfg)
    try:
        logins._check_browser_program(str(mine), "MyBrowser")
        check("off: your own browser raises UNTRUSTED-BROWSER", False)
    except logins.UntrustedProgramError as exc:
        check("off: your own browser raises UNTRUSTED-BROWSER", str(exc).startswith("UNTRUSTED-BROWSER:"))
    cfg["allow_user_browsers"] = True
    logins._save_cookie_config(cfg)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        logins._check_browser_program(str(mine), "MyBrowser")
    check("on: your own browser allowed with a WARNING", "WARNING" in err.getvalue())
    found, skipped = logins._signin_browser_scan()
    check("your installed browsers found (informational)", True)
    for _n, label, program, _c in found:
        print(f"         offered: {label} -> {program}")
    for where, why in skipped:
        print(f"         not offered: {where}: {why}")

    print("6. browser start environment")
    os.environ.update(LD_PRELOAD="/x.so", BASH_ENV="/x", GTK_MODULES="x")
    env = logins._browser_launch_env()
    check("LD_PRELOAD/BASH_ENV/GTK_MODULES removed", not {"LD_PRELOAD", "BASH_ENV", "GTK_MODULES"} & set(env))
    check("PATH has only root-owned folders", all(logins._root_folder_ok(d) for d in env["PATH"].split(":")))
    for var in ("LD_PRELOAD", "BASH_ENV", "GTK_MODULES"):
        os.environ.pop(var)

    print("7. mpv private folder")
    from ytmusic_cli import hardening
    parent = hardening._mpv_parent_dir()
    check("mpv folders go in the runtime folder (0700)",
          str(parent).startswith(str(RUNTIME)) and (parent.stat().st_mode & 0o777) == 0o700, str(parent))
    folder = Path(tempfile.mkdtemp(prefix="ytm-", dir=parent))
    sock_path = folder / "mpv.sock"
    old_mask = os.umask(0o077)               # like mpv: a socket only you can use
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(sock_path))
    check("our socket is accepted", hardening._safe_socket_path(sock_path))
    other = Path(tempfile.mkdtemp(prefix="ytm-", dir=OWN))
    other_sock = other / "mpv.sock"
    sock2 = socket.socket(socket.AF_UNIX)
    sock2.bind(str(other_sock))
    os.umask(old_mask)
    check("a socket elsewhere is refused", not hardening._safe_socket_path(other_sock))
    sock.close()
    sock2.close()
    sock_path.unlink()
    other_sock.unlink()
    playback._remove_socket_dir(sock_path)
    playback._remove_socket_dir(other_sock)
    check("our folder is deleted", not folder.exists())
    check("a folder elsewhere is NOT deleted", other.exists())

    print("8. 15.4.1_Mac.py refuses code others could change")
    copy = SCRATCH / "copy"
    shutil.copytree(PROJECT / "ytmusic_cli", copy / "ytmusic_cli",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(ENTRY, copy / "15.4.1_Mac.py")

    def start_copy():
        """Run the copied 15.4.1_Mac.py --version; return (exit code, output)."""
        done = subprocess.run([sys.executable, str(copy / "15.4.1_Mac.py"), "--version"],
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr
    code, out = start_copy()
    check("starts normally", code == 0 and "15.4.1" in out, out.strip())
    target = copy / "ytmusic_cli" / "signin.py"
    target.chmod(0o646)
    code, out = start_copy()
    check("world-writable module: refuses", code != 0 and "Refusing to start" in out)
    target.chmod(0o644)
    real = copy / "models.real"
    shutil.move(copy / "ytmusic_cli" / "models.py", real)
    (copy / "ytmusic_cli" / "models.py").symlink_to(real)
    code, out = start_copy()
    check("module replaced by a symlink: refuses", code != 0 and "symlink" in out)

    print("9. background downloader")
    import __main__
    __main__.__file__ = str(ENTRY)
    downloader_client._dl_start_session()
    import time
    time.sleep(2)
    code, out = run("download", "--status")
    check("starts from 15.4.1_Mac.py and reports 'running'", "running" in out, out.strip()[:120])
    run("download", "--stop")
    time.sleep(3)
    left = subprocess.run(["pgrep", "-f", f"{ENTRY} _downloader"], capture_output=True, text=True)
    check("stops when asked", left.stdout.strip() == "")
finally:
    with contextlib.suppress(Exception):
        from ytmusic_cli import keyring_logins as _l
        _l._stop_tool_agent(_l._tool_gnupg_home())
    shutil.rmtree(SCRATCH, ignore_errors=True)
    shutil.rmtree(OWN, ignore_errors=True)

failed = RESULTS.count(False)
print(f"\n{len(RESULTS) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
