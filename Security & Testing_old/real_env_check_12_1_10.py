#!/usr/bin/env python3
"""Real-environment checks for 12.1.10.py. Run it on YOUR machine, in your venv.

    python real_env_check_12_1_10.py                 offline checks (about 1 minute)
    python real_env_check_12_1_10.py --audio         ... and you HEAR the test tones
    python real_env_check_12_1_10.py --network       ... plus real YouTube: search,
                                                     play, download one track
    python real_env_check_12_1_10.py --network --cookie-file ~/Downloads/cookies.txt
                                                     ... plus a signed-in download
                                                     with your real cookies.txt

WHAT IT WILL NOT TOUCH
    Your library (~/Music/YTMusic), your queue, your saved cookies and
    defaults, your call budget, your mpv settings (unless --audio), and any
    player you have running. Everything happens in a throwaway folder,
    ~/.cache/ytmusic-realtest-<number>, deleted at the end. A few small
    files are made in /tmp and in $XDG_RUNTIME_DIR for the location tests,
    and deleted right after.
    If a player started by the tool is already running, the program stops
    and asks you to close it first (`python 12.1.10.py skip --quit`),
    because the tool's stray-player cleanup could otherwise close it.

THE CHECKS (each line of output names the code it exercises)
    A  Basics
       A1 --version prints 12.1.10
       A2 every `help` topic prints
       A3 `help cookies` explains the private runtime folder
    B  Where secret files may live (_validate_private_file, _secret_roots)
       B1 your private runtime folder ($XDG_RUNTIME_DIR) is found and trusted
       B2 --auth file in /tmp: refused with one line, file left untouched
       B3 --auth file in home: accepted and made 0600
       B4 --auth file in the runtime folder: accepted and made 0600
       B5 AcoustID key file in /tmp: ignored with a warning, left untouched
       B6 AcoustID key file in home / in the runtime folder: used
       B7 cookie file in /tmp: `cookies import` refuses it
       B8 cookie file in the runtime folder: `cookies import` accepts it
       B9 a symlink in home that points into /tmp: refused
    C  The cookies command (_cmd_cookies and the _cookies_* functions)
       C1 import --for both; status lists it and never prints a cookie value
       C2 `cookies use none --for mpv` clears only the mpv default
       C3 `cookies folder` set to another folder, then back to default
       C4 `cookies remove --yes` deletes it and clears defaults that used it
       C5 `cookies choose` without a terminal: one-line error, no traceback
       C6 a broken settings folder: one-line error / warning, no traceback
    D  Real mpv, offline (MpvSession, _mpv_cookie_entry, _cmd_queue)
       D1 `queue play --cookies PROFILE`: plays a local test tone
       D2 that mpv got its OWN cookie copy, 0600, inside its private folder
       D3 `queue play --no-keep-alive --cookies none` leaves the
          background player running
       D4 `skip --quit`: the player, its folder and its cookie copy are gone
       D5 no cookie copy is left anywhere in the runtime folder
    T  The step log (YTMUSIC_TRACE=1, the _trace() function)
       T1 without YTMUSIC_TRACE: no [trace] lines at all
       T2 with it: `queue play` shows its decisions, each naming a function
       T3 no trace line holds a path, link, cookie value or profile name
    E  Real YouTube (only with --network)
       E1 search returns results
       E2 play --from-cache --index 1 starts real audio
       E3 play --cookies none on the running player prints the "--cookies
          applies when mpv starts" note
       E4 download one track (m4a) into the throwaway library
       E5 (with --cookie-file) signed-in download works, the private copy
          is deleted afterwards, and your imported profile is unchanged

A FAIL line says what was expected and which function to read. Exit code:
0 when nothing failed, 1 otherwise.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import io
import math
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser(description="Real-environment checks for 12.1.10.py")
ap.add_argument("--program", default=str(HERE / "12.1.10.py"), help="path to 12.1.10.py")
ap.add_argument("--network", action="store_true", help="also run the YouTube checks (E)")
ap.add_argument("--audio", action="store_true", help="play the test tones on your speakers")
ap.add_argument("--cookie-file", help="a real cookies.txt for check E5 (needs --network)")
ap.add_argument("--keep", action="store_true", help="keep the throwaway folder for inspection")
OPT = ap.parse_args()
PROGRAM = Path(OPT.program).resolve()
if not PROGRAM.is_file():
    sys.exit(f"Cannot find {PROGRAM}. Put this file next to 12.1.10.py or pass --program.")

RESULTS = {"PASS": 0, "FAIL": 0, "SKIP": 0}
ORIGINAL_ENV = dict(os.environ)


def result(kind, name, detail="", code=""):
    """Print one check result; on FAIL also say which code to read."""
    RESULTS[kind] += 1
    line = f"{kind:<5} {name}"
    if detail:
        line += f"   [{detail}]"
    print(line, flush=True)
    if kind == "FAIL" and code:
        print(f"      read: {code}", flush=True)


def check(name, ok, detail="", code=""):
    """PASS or FAIL depending on `ok`."""
    result("PASS" if ok else "FAIL", name, detail if not ok or detail else "", code)
    return ok


def mode(path):
    """Permission bits of a path (e.g. 0o600)."""
    return stat.S_IMODE(os.stat(path).st_mode)


def tagged_players():
    """PIDs of running processes started by the tool (they carry YTMUSIC_CLI_KEEPALIVE)."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            env = (entry / "environ").read_bytes()
        except OSError:
            continue
        if b"YTMUSIC_CLI_KEEPALIVE=" in env:
            found.append(int(entry.name))
    return found


# ---------------------------------------------------------------- safety first
if tagged_players():
    sys.exit("A player started by the tool is running. Close it first with:\n"
             f"    python {PROGRAM.name} skip --quit\n"
             "(This test's stray-player cleanup could otherwise close it.)")

WORK = Path.home() / ".cache" / f"ytmusic-realtest-{os.getpid()}"
WORK.mkdir(parents=True, mode=0o700)
LIB = WORK / "lib"
LIB.mkdir()
TEST_RUNTIME = WORK / "run"
TEST_RUNTIME.mkdir(mode=0o700)
CONFIG = WORK / "config"
CONFIG.mkdir()
TMP_FILES = []

GOOD_COOKIES = ("# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tTESTCOOKIE\tnot-a-real-value-123\n").encode()

# The environment every CLI run below uses: throwaway config, library and
# runtime folder, so your real queue, cookies and player are never touched.
CLI_ENV = dict(ORIGINAL_ENV)
CLI_ENV.update(XDG_CONFIG_HOME=str(CONFIG), XDG_RUNTIME_DIR=str(TEST_RUNTIME),
               YTMUSIC_NO_PREFETCH="1")
for key in ("MPV_YTDL_COOKIES", "MPV_YTDL_OPTIONS", "YTMUSIC_STRICT", "YT_ACOUSTID_KEY_FILE",
            "ACOUSTID_API_KEY"):
    CLI_ENV.pop(key, None)
if not OPT.audio:
    (WORK / "mpvhome").mkdir()
    (WORK / "mpvhome" / "mpv.conf").write_text("ao=null\n")
    CLI_ENV["MPV_HOME"] = str(WORK / "mpvhome")


def cli(*args, env=None, timeout=180, stdin=subprocess.DEVNULL):
    """Run 12.1.10.py with the throwaway environment. Returns (code, stdout, stderr)."""
    cmd = [sys.executable, str(PROGRAM), "--no-tracker", "--outdir", str(LIB), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          env=env or CLI_ENV, stdin=stdin)
    return proc.returncode, proc.stdout, proc.stderr


def no_traceback(text):
    """True when the output holds no Python traceback."""
    return "Traceback (most recent call last)" not in text


def load_module(env):
    """Import 12.1.10.py inside this process with the given environment."""
    os.environ.clear()
    os.environ.update(env)
    spec = importlib.util.spec_from_file_location(f"ytm_{len(sys.modules)}", PROGRAM)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    with contextlib.redirect_stderr(io.StringIO()):
        spec.loader.exec_module(mod)
    return mod


def tone(path, seconds, freq=440):
    """Write a WAV tone (named .m4a; mpv plays it) to `path`."""
    rate = 16000
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        amp = 6000 if OPT.audio else 0
        frames = b"".join(struct.pack("<h", int(amp * math.sin(2 * math.pi * freq * i / rate)))
                          for i in range(rate * seconds))
        w.writeframes(frames)


def tmp_file(name, data, perms=0o644):
    """A file directly in /tmp, remembered for cleanup."""
    path = Path(tempfile.gettempdir()) / f"ytm-realtest-{os.getpid()}-{name}"
    path.write_bytes(data)
    os.chmod(path, perms)
    TMP_FILES.append(path)
    return path


try:
    print(f"Testing {PROGRAM}\nThrowaway folder: {WORK}\n")

    # ================================================================ A
    print("A  Basics")
    code, out, err = cli("--version")
    check("A1 --version prints 12.1.10", code == 0 and "12.1.10" in out, out.strip(),
          "__version__ near the top of section 1")
    bad = []
    m0 = load_module(CLI_ENV)
    for topic in m0.HELP_TOPICS:
        code, out, err = cli("help", topic)
        if code != 0 or not out.strip() or not no_traceback(err):
            bad.append(topic)
    check("A2 every help topic prints", not bad, f"failed: {bad}" if bad else "", "HELP_TOPICS, _print_help()")
    code, out, err = cli("help", "cookies")
    check("A3 `help cookies` explains the private runtime folder",
          "XDG_RUNTIME_DIR" in out and "/tmp" in out, "", 'HELP_TOPICS["cookies"]')

    # ================================================================ B
    print("\nB  Where secret files may live")
    real_runtime_raw = ORIGINAL_ENV.get("XDG_RUNTIME_DIR", "")
    m = load_module(ORIGINAL_ENV)
    runtime = m._private_runtime_dir()
    if runtime is None:
        result("SKIP", "B1 private runtime folder found",
               f"XDG_RUNTIME_DIR={real_runtime_raw or '(unset)'} is missing or not 0700; "
               "runtime-folder checks are skipped")
    else:
        check("B1 private runtime folder found and trusted", True, str(runtime))

    t_auth = tmp_file("auth.json", b"{}")
    code, out, err = cli("--auth", str(t_auth), "search", "test")
    check("B2 --auth file in /tmp refused with one line, left untouched",
          code == 1 and "must be inside" in err and no_traceback(err) and mode(t_auth) == 0o644,
          err.strip()[:100], "_validate_private_file() (section 5b), main()")

    h_auth = WORK / "auth.json"
    h_auth.write_text("{}")
    os.chmod(h_auth, 0o644)
    try:
        m.sanitize_and_validate_auth_path(str(h_auth))
        ok = mode(h_auth) == 0o600
    except m.YTMusicWrapperError as exc:
        ok = False
        print(f"      {exc}")
    check("B3 --auth file in home: accepted and made 0600", ok, "", "_validate_private_file()")

    if runtime is not None:
        r_auth = runtime / f"ytm-realtest-{os.getpid()}-auth.json"
        r_auth.write_text("{}")
        os.chmod(r_auth, 0o644)
        TMP_FILES.append(r_auth)
        try:
            m.sanitize_and_validate_auth_path(str(r_auth))
            ok = mode(r_auth) == 0o600
        except m.YTMusicWrapperError as exc:
            ok = False
            print(f"      {exc}")
        check("B4 --auth file in the runtime folder: accepted and made 0600", ok, str(runtime),
              "_secret_roots(), _private_runtime_dir()")
    else:
        result("SKIP", "B4 --auth file in the runtime folder", "no runtime folder")

    KEY = "abcDEF123456"
    t_key = tmp_file("key.txt", KEY.encode())
    env = dict(ORIGINAL_ENV, YT_ACOUSTID_KEY_FILE=str(t_key))
    env.pop("ACOUSTID_API_KEY", None)
    m = load_module(env)
    warn = io.StringIO()
    with contextlib.redirect_stderr(warn):
        got = m._resolve_acoustid_key()
    check("B5 AcoustID key file in /tmp: ignored with a warning, left untouched",
          got == "" and "AcoustID key file ignored" in warn.getvalue() and mode(t_key) == 0o644,
          warn.getvalue().strip()[:100], "_resolve_acoustid_key() (section 2)")

    places = [("home", WORK)] + ([("runtime folder", runtime)] if runtime is not None else [])
    for where, folder in places:
        k = folder / f"ytm-realtest-{os.getpid()}-key.txt"
        k.write_text(KEY)
        TMP_FILES.append(k)
        env = dict(ORIGINAL_ENV, YT_ACOUSTID_KEY_FILE=str(k))
        env.pop("ACOUSTID_API_KEY", None)
        m = load_module(env)
        with contextlib.redirect_stderr(io.StringIO()):
            got = m._resolve_acoustid_key()
        check(f"B6 AcoustID key file in {where}: used", got == KEY, "", "_resolve_acoustid_key()")

    t_cookie = tmp_file("cookies.txt", GOOD_COOKIES)
    code, out, err = cli("cookies", "import", str(t_cookie), "--name", "fromtmp")
    check("B7 cookie file in /tmp: `cookies import` refuses it, file untouched",
          code == 1 and "must be inside" in err and mode(t_cookie) == 0o644 and no_traceback(err),
          err.strip()[:100], "_checked_cookie_file() -> _validate_private_file()")

    if runtime is not None:
        r_cookie = runtime / f"ytm-realtest-{os.getpid()}-cookies.txt"
        r_cookie.write_bytes(GOOD_COOKIES)
        TMP_FILES.append(r_cookie)
        # This run uses your REAL runtime folder, with the throwaway config.
        env = dict(CLI_ENV, XDG_RUNTIME_DIR=str(runtime))
        code, out, err = cli("cookies", "import", str(r_cookie), "--name", "fromruntime", env=env)
        check("B8 cookie file in the runtime folder: `cookies import` accepts it",
              code == 0 and "Saved profile 'fromruntime'" in out, (err or out).strip()[:100],
              "_cookies_import()")
    else:
        result("SKIP", "B8 cookie file in the runtime folder", "no runtime folder")

    link = WORK / "points-to-tmp"
    link.symlink_to(Path(tempfile.gettempdir()))
    code, out, err = cli("cookies", "import", str(link / t_cookie.name), "--name", "vialink")
    check("B9 a home symlink pointing into /tmp: refused", code == 1 and "must be inside" in err,
          err.strip()[:100], "_validate_private_file() resolves the real location")

    # ================================================================ C
    print("\nC  The cookies command")
    h_cookie = WORK / "export.txt"
    h_cookie.write_bytes(GOOD_COOKIES)
    code, out, err = cli("cookies", "import", str(h_cookie), "--name", "work", "--for", "both")
    code2, status, err2 = cli("cookies", "status")
    check("C1 import --for both; status lists it, never prints a cookie value",
          code == 0 and code2 == 0 and "work" in status and "saved profile 'work'" in status
          and "not-a-real-value" not in out + status + err + err2,
          (err or err2).strip()[:100], "_cookies_import(), _cookies_status()")
    cli("cookies", "use", "none", "--for", "mpv")
    code, status, err = cli("cookies", "status")
    check("C2 `cookies use none --for mpv` clears only the mpv default",
          "Default for mpv      : none" in status and "Default for download : saved profile 'work'" in status,
          "" if "Default for mpv      : none" in status else status.strip().replace("\n", " | ")[:140],
          "_store_cookie_default()")
    other = WORK / "other-folder"
    code, out, err = cli("cookies", "folder", str(other))
    code2, out2, err2 = cli("cookies", "folder", "default")
    check("C3 cookie folder set elsewhere, then back to default",
          code == 0 and other.is_dir() and mode(other) == 0o700 and code2 == 0 and "default" in out2,
          (err or err2).strip()[:100], "_cookies_folder(), _checked_cookie_folder()")
    cli("cookies", "use", "work", "--for", "both")
    cli("cookies", "import", str(h_cookie), "--name", "spare")
    code, out, err = cli("cookies", "remove", "spare", "--yes")
    code2, status, _ = cli("cookies", "status")
    check("C4 `cookies remove --yes` deletes only that profile",
          code == 0 and "spare" not in status and "saved profile 'work'" in status, err.strip()[:100],
          "_cookies_remove()")
    code, out, err = cli("cookies", "choose")
    check("C5 `cookies choose` without a terminal: one-line error, no traceback",
          code == 1 and "needs a terminal" in err and no_traceback(err), err.strip()[:100],
          "_cookies_choose()")
    print("      (By hand: run `cookies choose` in a terminal and press Ctrl-D at the\n"
          "       first question. Expect: Error: No answer given; nothing was changed.)")
    broken = WORK / "broken-config"
    broken.mkdir()
    (broken / "ytmusic-cli").write_text("this should be a folder")
    benv = dict(CLI_ENV, XDG_CONFIG_HOME=str(broken))
    code, out, err = cli("cookies", "status", env=benv)
    code2, out2, err2 = cli("queue", "play", env=benv)
    check("C6 broken settings folder: clean error / warning, no traceback",
          code == 1 and "Cannot use the folder" in err and no_traceback(err + err2)
          and "saved cookie settings ignored" in err2,
          (err + " || " + err2).strip()[:140], "_ensure_private_dir(), _cookie_default()")

    # ================================================================ D
    print("\nD  Real mpv, offline" + ("  (you should hear two short tones)" if OPT.audio else ""))
    m = load_module(CLI_ENV)
    long_tone, short_tone = LIB / "Test Tone A.m4a", LIB / "Test Tone B.m4a"
    tone(long_tone, 20, 440)
    tone(short_tone, 2, 660)
    lib_index = m.LibraryIndex(LIB)
    lib_index.record("realtestAAA", long_tone, artist="Test", album="Test", title="Tone A")
    lib_index.record("realtestBBB", short_tone, artist="Test", album="Test", title="Tone B")
    queue = m.PersistentQueue(LIB)
    queue.replace_all([m.QueueEntry(video_id="realtestAAA", title="Tone A", target=str(long_tone),
                                    source="local")])
    code, out, err = cli("queue", "play", "--cookies", "work")
    check("D1 `queue play --cookies work` plays a local test tone",
          code == 0 and "Playing 1 track" in out, (err or out).strip()[:120], "_cmd_queue(), play branch")
    session = m.MpvSession.reconnect()
    if session is None:
        check("D2 that mpv has its own cookie copy", False, "no running player found",
              "MpvSession.open_persistent(), _write_last_socket()")
        own_copy = None
    else:
        options = session._get("ytdl-raw-options") or {}
        own_copy = session._sock_path.parent / "mpv-cookies.txt"
        session.close()
        check("D2 that mpv has its OWN cookie copy, 0600, in its private folder",
              options.get("cookies") == str(own_copy) and own_copy.exists() and mode(own_copy) == 0o600,
              f"cookies option = {options.get('cookies')}", "_mpv_cookie_entry(), _mpv_common_args()")
    queue.replace_all([m.QueueEntry(video_id="realtestBBB", title="Tone B", target=str(short_tone),
                                    source="local")])
    code, out, err = cli("queue", "play", "--no-keep-alive", "--cookies", "none", timeout=60)
    code2, out2, err2 = cli("skip", "--status")
    check("D3 `queue play --no-keep-alive --cookies none` leaves the background player running",
          code == 0 and code2 == 0 and "running" in out2, (out2 or err2).strip()[:100],
          '_cmd_queue(): `if getattr(args, "mpv_cookies", None) and not block`')
    code, out, err = cli("skip", "--quit")
    time.sleep(1.0)
    gone = own_copy is None or (not own_copy.exists() and not own_copy.parent.exists())
    check("D4 `skip --quit`: player, its folder and its cookie copy are gone",
          code == 0 and gone and not tagged_players(), err.strip()[:100],
          "_cmd_skip(), _remove_socket_dir()")
    leftovers = [p for p in TEST_RUNTIME.rglob("*.txt")]
    check("D5 no cookie copy left in the runtime folder", not leftovers, str(leftovers),
          "_cookie_copy(), _mpv_cookie_entry()")

    # ================================================================ T
    print("\nT  The step log (YTMUSIC_TRACE=1)")
    import re as _re
    code, out, err = cli("cookies", "status")
    check("T1 without YTMUSIC_TRACE: no [trace] lines", "[trace]" not in out + err, "", "_trace()")
    tenv = dict(CLI_ENV, YTMUSIC_TRACE="1")
    code, out, err = cli("queue", "play", "--cookies", "work", env=tenv)
    code2, out2, err2 = cli("skip", "--quit", env=tenv)
    lines = [ln for ln in (err + err2).splitlines() if ln.startswith("[trace]")]
    named = {ln.split(":", 1)[0][8:] for ln in lines}
    check("T2 with YTMUSIC_TRACE=1: queue play shows its decisions",
          code == 0 and {"main", "_cmd_queue", "MpvSession.open_persistent"} <= named,
          f"functions seen: {sorted(named)}", "_trace() calls in main(), _cmd_queue()")
    for ln in lines:
        print(f"      {ln}")
    leaky = [ln for ln in lines if "/" in ln or "http" in ln.lower() or "not-a-real-value" in ln
             or _re.search(r"\bwork\b", ln) or str(Path.home()) in ln]
    check("T3 no trace line holds a path, link, cookie value or profile name", not leaky,
          leaky[0] if leaky else "", "_trace() guard and its callers")

    # ================================================================ E
    print("\nE  Real YouTube")
    if not OPT.network:
        result("SKIP", "E1-E5", "pass --network to run them")
    else:
        code, out, err = cli("search", "daft punk around the world", "--kind", "songs", "--limit", "3")
        check("E1 search returns results", code == 0 and out.strip().startswith(" 1."),
              (err or out).strip()[:120], "YouTubeMusic.search()")
        code, out, err = cli("play", "--from-cache", "--index", "1", timeout=240)
        check("E2 play --from-cache --index 1 starts real audio",
              code == 0 and "not playing" not in err, err.strip()[-160:], "main(), play branch")
        code, out, err = cli("play", "--from-cache", "--index", "1", "--cookies", "none", timeout=240)
        check("E3 play --cookies on the running player prints the note",
              "--cookies applies when mpv starts" in err, err.strip()[:120], "main(), play branch")
        cli("skip", "--quit")
        code, out, err = cli("download", "--from-cache", "--index", "1", "--yes", "--format", "m4a",
                             timeout=600)
        files = [p for p in LIB.rglob("*.m4a") if "Test Tone" not in p.name]
        check("E4 download one track", code == 0 and bool(files), (err or out).strip()[-160:],
              "_cmd_download(), download_tracks(), _download_once()")
        if OPT.cookie_file:
            real = Path(OPT.cookie_file).expanduser()
            code, out, err = cli("cookies", "import", str(real), "--name", "realtest", "--force")
            if code != 0:
                check("E5 import your cookies.txt", False, err.strip()[:120], "_cookies_import()")
            else:
                profile = CONFIG / "ytmusic-cli" / "cookies" / "realtest.txt"
                before = hashlib.sha256(profile.read_bytes()).hexdigest()
                code, out, err = cli("download", "--from-cache", "--index", "1", "--yes",
                                     "--no-skip-existing", "--cookies", "realtest", timeout=600)
                after = hashlib.sha256(profile.read_bytes()).hexdigest()
                copies = list(TEST_RUNTIME.rglob("run-*.txt"))
                check("E5 signed-in download works; copy deleted; profile unchanged",
                      code == 0 and before == after and not copies,
                      (err or out).strip()[-160:], "_run_ytdlp(), _cookie_copy()")
        else:
            result("SKIP", "E5 signed-in download", "pass --cookie-file PATH to run it")

finally:
    with contextlib.suppress(Exception):
        subprocess.run([sys.executable, str(PROGRAM), "skip", "--quit"], env=CLI_ENV,
                       capture_output=True, timeout=30)
    os.environ.clear()
    os.environ.update(ORIGINAL_ENV)
    for p in TMP_FILES:
        with contextlib.suppress(OSError):
            p.unlink()
    if OPT.keep:
        print(f"\nKept {WORK} for inspection.")
    else:
        shutil.rmtree(WORK, ignore_errors=True)

print(f"\n{RESULTS['PASS']} passed, {RESULTS['FAIL']} failed, {RESULTS['SKIP']} skipped")
sys.exit(1 if RESULTS["FAIL"] else 0)
