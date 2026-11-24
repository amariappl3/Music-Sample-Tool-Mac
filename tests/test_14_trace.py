"""tests/test_14_trace.py: YTMUSIC_TRACE: coverage, no leaks, no effect when off (12.1.10; 14.4.1).

12.1.10's tests/legacy/test_trace_1210.py (now in tests/legacy/retired),
brought up to date: since 14.4.0 a cookie profile is encrypted with your
password, so the profile is imported in this process with a test password
(a separate command run without a terminal cannot ask for it, and says so).
Everything else is as before: the trace must reach the main decision points
and must never show a path, a link, a cookie value, a token, a profile name,
a title or a video ID.

Usage: python tests/test_14_trace.py [PROGRAM.py]   (default: compat_single_module.py next to this file)
Runs offline with real mpv and null audio, in a throwaway HOME.
"""
import argparse
import contextlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import wave
from pathlib import Path

PROGRAM = os.path.abspath(sys.argv[1] if len(sys.argv) > 1
                          else Path(__file__).resolve().parent / "compat_single_module.py")
PASSWORD = "trace test password 14.4.1"
ROOT = Path(tempfile.mkdtemp(prefix="ytm-trace-"))
HOME = ROOT / "home"
HOME.mkdir()
RUN = ROOT / "run"
RUN.mkdir(mode=0o700)
(ROOT / "mh").mkdir()
(ROOT / "mh" / "mpv.conf").write_text("ao=null\n")
LIB = HOME / "Music" / "lib"
LIB.mkdir(parents=True)
SECRET_PROFILE = "secretprofile"
SECRET_VALUE = "CANARYcookieVALUE987"
SECRET_TOKEN = "CANARYtoken123"
COOKIES = (f"# Netscape HTTP Cookie File\n"
           f".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\t{SECRET_VALUE}\n").encode()
BASE_ENV = {k: v for k, v in os.environ.items()
            if not k.startswith(("YTMUSIC_", "MPV_", "XDG_", "YT_"))}
BASE_ENV.update(HOME=str(HOME), XDG_RUNTIME_DIR=str(RUN), MPV_HOME=str(ROOT / "mh"),
                YTMUSIC_NO_PREFETCH="1")
fails = []


def check(name, ok, detail=""):
    """Print PASS/FAIL."""
    print(("PASS " if ok else "FAIL ") + name + ("" if ok or not detail else f"  [{detail}]"))
    if not ok:
        fails.append(name)


def cli(*args, trace=True):
    """Run the program; return stderr+stdout text."""
    env = dict(BASE_ENV, **({"YTMUSIC_TRACE": "1"} if trace else {}))
    r = subprocess.run([sys.executable, PROGRAM, "--no-tracker", "--outdir", str(LIB), *args],
                       capture_output=True, text=True, env=env, timeout=120)
    return r.stdout + r.stderr


def scenario(trace):
    """Run every traced path once; return all output text."""
    shutil.rmtree(HOME / ".config", ignore_errors=True)
    out = []
    src = HOME / "Downloads" / "export.txt"
    src.parent.mkdir(exist_ok=True)
    src.write_bytes(COOKIES)
    # In-process parts: the profile import (the test password), auth file, download login,
    # retries, album fill, guard.
    os.environ.clear()
    os.environ.update(BASE_ENV)
    if trace:
        os.environ["YTMUSIC_TRACE"] = "1"
    spec = importlib.util.spec_from_file_location(f"t{trace}", PROGRAM)
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
        spec.loader.exec_module(m)
        m._ask_password = lambda prompt: PASSWORD
        m._ask_new_password = lambda: PASSWORD
        if hasattr(m, "_cookie_profile_key_id"):        # the Mac version: a stand-in Keychain
            from ytmusic_cli import macos as _macos
            keychain: dict = {}
            _macos.keychain_store = lambda key, value: keychain.__setitem__(key, value)
            _macos.keychain_lookup = lambda key: keychain.get(key)
            _macos.keychain_delete = lambda key: keychain.pop(key, None)
        m._cookies_import(argparse.Namespace(path=str(src), name=SECRET_PROFILE, force=True, use_for="both"))
        auth = HOME / "auth.json"
        auth.write_text('{"cookie": "%s"}' % SECRET_TOKEN)
        m.sanitize_and_validate_auth_path(str(auth))
        m._cookie_default("download")
        (ROOT / "dl").mkdir(exist_ok=True)
        m._run_ytdlp("https://127.0.0.1:9/watch?v=abcdefghijk", ROOT / "dl", "m4a",
                     cookie_source=SECRET_PROFILE)
        m._MAX_ATTEMPTS, m._BACKOFF_BASE, m._JITTER_RANGE, m._BACKOFF_JITTER = 2, 0, (0, 0), (0, 0)

        def boom():
            raise ConnectionError(f"https://secret.example/x?token={SECRET_TOKEN}")
        fake = types.SimpleNamespace(_use_tracker=False, _yt=None, _yt_tracker=None)
        with contextlib.suppress(m.YTMusicWrapperError):
            m.YouTubeMusic._call(fake, boom, "search.list")
        rep = m.AlbumResolution(title="Secret Album Title", track_count=2, slots=["abcdefghijk", None],
                                slot_titles=["One", "Two"], slot_numbers=[1, 2], slot_artists=["", ""])
        m._complete_album(types.SimpleNamespace(_authed=True), rep, "none", interactive=False)
        m._trace("guard", f"{HOME}/a-path")
        m._trace("guard", "http://example.com")
    out.append(err.getvalue())
    out.append(cli("cookies", "status", trace=trace))
    # Real mpv through the CLI: queue play with the profile, a foreground run,
    # clear, quit. Local files are recorded in the library index first.
    os.environ.clear()
    os.environ.update(BASE_ENV)
    lib = m.LibraryIndex(LIB)
    for vid, name, secs in (("aaaaaaaaaaa", "Secret Track A.m4a", 20), ("bbbbbbbbbbb", "Secret Track B.m4a", 2)):
        with wave.open(str(LIB / name), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\0\0" * 8000 * secs)
        lib.record(vid, LIB / name, title=name)
    q = m.PersistentQueue(LIB)
    q.replace_all([m.QueueEntry(video_id="aaaaaaaaaaa", title="Secret Track A",
                                target=str(LIB / "Secret Track A.m4a"), source="local")])
    out.append(cli("queue", "play", "--cookies", SECRET_PROFILE, trace=trace))
    out.append(cli("queue", "play", trace=trace))
    q.replace_all([m.QueueEntry(video_id="bbbbbbbbbbb", title="Secret Track B",
                                target=str(LIB / "Secret Track B.m4a"), source="local")])
    out.append(cli("queue", "play", "--no-keep-alive", "--cookies", "none", trace=trace))
    out.append(cli("queue", "clear", trace=trace))
    out.append(cli("skip", "--quit", trace=trace))
    return "\n".join(out)


text_on = scenario(trace=True)
lines = [ln for ln in text_on.splitlines() if ln.startswith("[trace]")]
where = sorted({re.match(r"\[trace\] ([^:]+):", ln).group(1) for ln in lines})
expected = {"main", "_cookie_default", "_validate_private_file", "_run_ytdlp", "YouTubeMusic._call",
            "_complete_album", "queue_start", "MpvSession.refresh", "MpvSession.open_persistent",
            "_stream_login", "_ytdlp_isolated", "_mpv_no_config", "guard"}
check("trace covers the main decision points", expected <= set(where),
      f"missing: {sorted(expected - set(where))}")
print(f"     {len(lines)} trace lines from {len(where)} functions")
forbidden = {"a slash (path or link)": "/", "a backslash": "\\", "http": "http",
             "the cookie value": SECRET_VALUE, "the auth/token canary": SECRET_TOKEN,
             "the profile name": SECRET_PROFILE, "the home folder": str(HOME),
             "a track title": "Secret Track", "an album title": "Secret Album",
             "a video ID": "aaaaaaaaaaa"}
for label, needle in forbidden.items():
    bad = [ln for ln in lines if needle.lower() in ln.lower()]
    check(f"no trace line contains {label}", not bad, bad[0] if bad else "")
check("the guard withholds a path and a link",
      sum("guard: (detail withheld)" in ln for ln in lines) == 2)
check("the --auth file accepted line names only the folder kind",
      any(ln == "[trace] _validate_private_file: auth file accepted, in your home folder" for ln in lines))
check("--no-keep-alive left the kept-alive mpv alone (trace says private)",
      any("private foreground mpv" in ln for ln in lines)
      and not any("closing the kept-alive mpv" in ln for ln in lines[lines.index(next(
          ln for ln in lines if "private foreground mpv" in ln)) - 3:]))
text_off = scenario(trace=False)
check("with YTMUSIC_TRACE unset, no [trace] line appears", "[trace]" not in text_off)
check("no traceback anywhere", "Traceback" not in text_on + text_off)
subprocess.run(["pkill", "-f", str(ROOT)], check=False)
shutil.rmtree(ROOT, ignore_errors=True)
print("\n" + (f"{len(fails)} failed" if fails else "all passed"))
sys.exit(1 if fails else 0)
