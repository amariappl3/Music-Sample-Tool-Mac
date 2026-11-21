"""Tests for 12.1.10 saved cookie files. Runs in a throwaway HOME; no network.

Covers: import checks, folder checks, defaults, per-run copies, that yt-dlp
loads a profile without changing it, mpv accepting the option, the menu,
argument parsing and cleanup of temporary copies.
"""
import argparse, builtins, contextlib, importlib.util, io, json, os, shutil, sys
from pathlib import Path

# The program sits in the same folder as this test script.
PROG = str(Path(__file__).resolve().parent / "12.1.10.py")
ROOT = Path("/tmp/ck129")
H = ROOT / "home"
shutil.rmtree(ROOT, ignore_errors=True)
H.mkdir(parents=True)
(ROOT / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(H), XDG_RUNTIME_DIR=str(ROOT / "run"), YTMUSIC_NO_PREFETCH="1")
for key in list(os.environ):
    if key.startswith("XDG_CONFIG") or key.startswith("MPV_") or key.startswith("YTMUSIC_"):
        if key not in ("YTMUSIC_NO_PREFETCH", "XDG_RUNTIME_DIR"):
            del os.environ[key]
os.environ.pop("MPV_YTDL_COOKIES", None)

spec = importlib.util.spec_from_file_location("cli", PROG)
m = importlib.util.module_from_spec(spec)
sys.modules["cli"] = m
spec.loader.exec_module(m)

GOOD = ("# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t2000000000\tSID\tfakeSID123\n"
        ".google.com\tTRUE\t/\tTRUE\t2000000000\tSAPISID\tfakeSAPI456\n").encode()
DOWN = H / "Downloads"
DOWN.mkdir()
fails = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"))
    if not cond:
        fails.append(name)


def err_of(fn, *args, **kwargs):
    """Run fn; return the YTMusicWrapperError text, or None if it did not raise."""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            fn(*args, **kwargs)
    except m.YTMusicWrapperError as exc:
        return str(exc)
    return None


def ns(**kw):
    """Make an argparse-like namespace for the cookie command handlers."""
    return argparse.Namespace(**kw)


def mode(path):
    """Permission bits of a path, e.g. 0o600."""
    return os.stat(path).st_mode & 0o777


def write(path, data):
    """Write bytes to path (creating parents) and return path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


CONFIG = H / ".config" / "ytmusic-cli"
FOLDER = CONFIG / "cookies"
src = write(DOWN / "cookies.txt", GOOD)
os.chmod(src, 0o644)

# 1. Import a good file: profile saved 0600 in a 0700 folder; source tightened.
with contextlib.redirect_stdout(io.StringIO()) as out:
    m._cookies_import(ns(path=str(src), name="work", force=False, use_for=None))
check("import: profile saved", (FOLDER / "work.txt").exists())
check("import: profile is 0600", mode(FOLDER / "work.txt") == 0o600, oct(mode(FOLDER / "work.txt")))
check("import: folder is 0700", mode(FOLDER) == 0o700, oct(mode(FOLDER)))
check("import: original tightened to 0600", mode(src) == 0o600, oct(mode(src)))
check("import: original kept", src.exists())
check("import: output has counts, no values",
      "2 cookies, 2 for YouTube/Google" in out.getvalue()
      and "fakeSID123" not in out.getvalue())

# 2. Rejections.
jpath = write(DOWN / "export.json", b'[{"name":"SID","value":"x"}]')
check("reject JSON export", "not a Netscape" in (err_of(m._cookies_import,
      ns(path=str(jpath), name="j", force=False, use_for=None)) or ""))
nopath = write(DOWN / "other.txt", b"# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tFALSE\t0\ta\tb\n")
check("reject no YouTube/Google cookies", "no YouTube or Google" in (err_of(
      m._cookies_import, ns(path=str(nopath), name="n", force=False, use_for=None)) or ""))
link = DOWN / "link.txt"
link.symlink_to(src)
check("reject symlink source", "symlink" in (err_of(m._cookies_import,
      ns(path=str(link), name="l", force=False, use_for=None)) or ""))
big = write(DOWN / "big.txt", GOOD + b"#" * (2 * 1024 * 1024))
check("reject file over 1 MB", "larger than 1 MB" in (err_of(m._cookies_import,
      ns(path=str(big), name="big", force=False, use_for=None)) or ""))
bad_text = write(DOWN / "ctl.txt", GOOD + b"\x01junk\n")
check("reject control characters", "control characters" in (err_of(m._cookies_import,
      ns(path=str(bad_text), name="ctl", force=False, use_for=None)) or ""))
check("reject name that is a browser", "browser name" in (err_of(m._cookies_import,
      ns(path=str(src), name="firefox", force=False, use_for=None)) or ""))
check("reject bad profile name", "1-40 letters" in (err_of(m._cookies_import,
      ns(path=str(src), name="my profile", force=False, use_for=None)) or ""))
check("duplicate name needs --force", "already exists" in (err_of(m._cookies_import,
      ns(path=str(src), name="work", force=False, use_for=None)) or ""))
err_of(m._cookies_import, ns(path=str(src), name="work", force=True, use_for=None))
check("--force replaces the profile", (FOLDER / "work.txt").read_bytes() == GOOD)

# 3. Folder rules.
check("folder outside home refused", "inside your home" in (err_of(
      m._cookies_folder, ns(path="/tmp/outside_ck")) or ""))
loose = H / "loose"
loose.mkdir()
os.chmod(loose, 0o770)
check("group-writable folder refused", "other accounts" in (err_of(
      m._cookies_folder, ns(path=str(loose))) or ""))
(H / "linkdir").symlink_to(DOWN)
check("symlink folder refused", "symlink" in (err_of(
      m._cookies_folder, ns(path=str(H / "linkdir"))) or ""))
private = H / "Private"
private.mkdir()
os.chmod(private, 0o700)
err_of(m._cookies_folder, ns(path=str(private)))
cfg = json.loads((CONFIG / "cookies.json").read_text())
check("folder choice saved", cfg.get("folder") == str(private.resolve()), str(cfg))
check("config file is 0600", mode(CONFIG / "cookies.json") == 0o600)
err_of(m._cookies_import, ns(path=str(src), name="work", force=True, use_for=None))
check("import now lands in chosen folder", (private / "work.txt").exists())
check("chosen folder is the one used", m._cookie_folder() == private.resolve())
err_of(m._cookies_folder, ns(path="default"))
check("folder reset to default", "folder" not in json.loads((CONFIG / "cookies.json").read_text()))
check("default folder used again", m._cookie_folder() == FOLDER)

# 4. Defaults per context.
m._cookies_use(ns(source="work", use_for="mpv"))
check("use profile for mpv", m._cookie_default("mpv") == "work")
check("download default still unset", m._cookie_default("download") is None)
m._cookies_use(ns(source="firefox", use_for="both"))
check("use browser for both", m._cookie_default("download") == "firefox" and m._cookie_default("mpv") == "firefox")
m._cookies_use(ns(source="work", use_for="both"))
m._cookies_use(ns(source="none", use_for="mpv"))
check("use none clears one context", m._cookie_default("mpv") is None and m._cookie_default("download") == "work")
check("use unknown profile refused", "No saved profile" in (err_of(
      m._cookies_use, ns(source="ghost", use_for="download")) or ""))
check("use bad source refused", "is not a browser" in (err_of(
      m._cookies_use, ns(source="bad name!", use_for="download")) or ""))
m._cookies_use(ns(source=str(src), use_for="download"))
check("use file stores its full path", m._cookie_default("download") == str(src.resolve()))
m._cookies_use(ns(source="work", use_for="download"))

# 5. Per-run private copies.
run_dir = Path(m._private_state_dir()) / "cookies"
with m._cookie_copy("work") as chosen:
    copy_path = Path(chosen[1])
    check("copy: yields a file", chosen[0] == "file")
    check("copy: 0600", mode(copy_path) == 0o600, oct(mode(copy_path)))
    check("copy: inside private cookie folder", copy_path.parent == run_dir)
    check("copy: same bytes as profile", copy_path.read_bytes() == GOOD)
check("copy: deleted after the block", not copy_path.exists())
with m._cookie_copy("firefox") as chosen:
    check("copy: browser needs no file", chosen == ("browser", "firefox"))
with m._cookie_copy("none") as chosen:
    check("copy: none gives no login", chosen is None)

# 6. yt-dlp loads the copy, and the saved profile is never changed.
m._ytdlp_isolated()
import yt_dlp
before = (FOLDER / "work.txt").read_bytes()
with m._cookie_copy("work") as chosen:
    with yt_dlp.YoutubeDL({"quiet": True, "ignoreconfig": True,
                           "cookiefile": chosen[1]}) as ydl:
        names = {c.name for c in ydl.cookiejar}
        ydl.cookiejar.save(chosen[1], ignore_discard=True, ignore_expires=True)  # yt-dlp's write-back
check("yt-dlp loads the Netscape profile", {"SID", "SAPISID"} <= names, str(names))
check("saved profile unchanged after yt-dlp use", (FOLDER / "work.txt").read_bytes() == before)
check("write-back went to the copy only", mode(FOLDER / "work.txt") == 0o600)

# 7. mpv option string: the copy goes into the given private folder.
import tempfile as _tf
private = Path(_tf.mkdtemp(prefix="ytm-", dir=str(ROOT)))
os.environ["MPV_YTDL_COOKIES"] = "work"
opt = m._ytdl_options_arg(private)
mpv_copy = private / "mpv-cookies.txt"
check("mpv option: profile becomes cookies=", opt is not None and "cookies=%" in opt, str(opt))
check("mpv copy is inside that mpv's folder, 0600", mpv_copy.exists() and mode(mpv_copy) == 0o600)
check("mpv option points at the copy", opt is not None and str(mpv_copy) in opt)
check("no shared mpv copy in the state folder", not (run_dir / "mpv-cookies.txt").exists())
os.environ["MPV_YTDL_COOKIES"] = "firefox"
check("mpv option: browser unchanged", "cookies-from-browser=%7%firefox" in (m._ytdl_options_arg(private) or ""))
os.environ["MPV_YTDL_COOKIES"] = "none"
check("mpv option: none adds no cookies", "cookies" not in (m._ytdl_options_arg(private) or ""))
os.environ["MPV_YTDL_COOKIES"] = "bad/../nope.txt"
err_stream = io.StringIO()
with contextlib.redirect_stderr(err_stream):
    odd = m._ytdl_options_arg(private)
check("mpv option: missing file warns and adds nothing",
      "MPV_YTDL_COOKIES ignored" in err_stream.getvalue() and "cookies" not in (odd or ""))
os.environ.pop("MPV_YTDL_COOKIES", None)

# 8. A real mpv gets its own copy, and the copy goes when that mpv closes.
os.environ["MPV_YTDL_COOKIES"] = "work"
mh = ROOT / "mh"
mh.mkdir(exist_ok=True)
(mh / "mpv.conf").write_text("ao=null\n")
os.environ["MPV_HOME"] = str(mh)
session = m.MpvSession.open_persistent(audio_only=True, foreground=True)
own_copy = session._sock_path.parent / "mpv-cookies.txt"
reply = session._send(["get_property", "ytdl-raw-options"])
mpv_data = reply.get("data") or {}
check("mpv reports its own copy as the cookies option",
      isinstance(mpv_data, dict) and mpv_data.get("cookies") == str(own_copy), str(reply))
check("that copy exists while mpv runs, 0600", own_copy.exists() and mode(own_copy) == 0o600)
check("that copy holds the profile's bytes", own_copy.read_bytes() == GOOD)
pid, sock = session._pid, session._sock_path
session.quit(); session.close(); m._wait_for_process_exit(pid, 5); m._remove_socket_dir(sock)
check("copy deleted when that mpv closes", not own_copy.exists() and not sock.parent.exists())
check("no cookie copy left anywhere in the state folder", not any(run_dir.glob("*.txt")),
      str(list(run_dir.glob("*.txt"))))
os.environ.pop("MPV_YTDL_COOKIES", None)

# 9. A bad source fails one track cleanly; a good one leaves no copy behind.
outdir = ROOT / "out"
outdir.mkdir()
ok, _p, msg, _i = m._run_ytdlp("https://www.youtube.com/watch?v=abcdefghijk", outdir, "m4a",
                               cookie_source="ghost")
check("run: unknown profile reported, not raised", (not ok) and "No saved profile" in msg, msg)
ok, _p, msg, _i = m._run_ytdlp("https://127.0.0.1:9/abcdefghijk", outdir, "m4a",
                               cookie_source="work")
check("run: copy removed after a failed download", not any(run_dir.glob("run-*.txt")),
      str(list(run_dir.glob("run-*.txt"))))

# 10. Remove a profile: asks unless --yes; clears defaults that used it.
m._cookies_use(ns(source="work", use_for="both"))
err_of(m._cookies_remove, ns(name="work", yes=True))
check("remove deletes the profile", not (FOLDER / "work.txt").exists())
check("remove clears defaults that used it",
      m._cookie_default("download") is None and m._cookie_default("mpv") is None)
check("remove refuses unknown name", "No saved profile" in (err_of(
      m._cookies_remove, ns(name="work", yes=True)) or ""))

# 11. The menu, with a fake terminal.
err_of(m._cookies_import, ns(path=str(src), name="work", force=True, use_for=None))
answers = iter(["2", "1"])  # 2 = first saved profile, 1 = download
real_isatty = sys.stdin.isatty
real_input = builtins.input
sys.stdin.isatty = lambda: True
builtins.input = lambda prompt="": next(answers)
try:
    with contextlib.redirect_stdout(io.StringIO()):
        m._cookies_choose(ns(use_for=None))
finally:
    sys.stdin.isatty = real_isatty
    builtins.input = real_input
check("menu: picks a saved profile for download", m._cookie_default("download") == "work")
sys.stdin.isatty = lambda: False  # pretend there is no terminal, even on a real one
try:
    check("menu: refuses without a terminal", "needs a terminal" in (err_of(
          m._cookies_choose, ns(use_for="mpv")) or ""))
finally:
    sys.stdin.isatty = real_isatty

# 12. Status never prints cookie values.
with contextlib.redirect_stdout(io.StringIO()) as out:
    m._cookies_status(ns())
check("status: lists profile with counts", "work" in out.getvalue() and "2 for YouTube/Google" in out.getvalue())
check("status: never prints values", "fakeSID123" not in out.getvalue() and "fakeSAPI456" not in out.getvalue())

# 13. Argument parsing.
parser = m._build_parser()
check("parse: download --cookies", parser.parse_args(["download", "x", "--cookies", "work"]).cookie_source == "work")
check("parse: download --cookies-from-browser", parser.parse_args(
      ["download", "x", "--cookies-from-browser", "chrome"]).cookie_source == "chrome")
check("parse: queue play --cookies", parser.parse_args(
      ["queue", "play", "--cookies", "none"]).mpv_cookies == "none")
check("parse: play --cookies-from-browser", parser.parse_args(
      ["play", "x", "--cookies-from-browser", "firefox"]).mpv_cookies == "firefox")
check("parse: cookies use --for mpv", parser.parse_args(
      ["cookies", "use", "none", "--for", "mpv"]).use_for == "mpv")
for bad in (["play", "x", "--cookies", "bad name!"], ["download", "x", "--cookies-from-browser", "notabrowser"],
            ["cookies", "use", "work", "--for", "sometimes"]):
    rejected = False
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            parser.parse_args(bad)
    except SystemExit:
        rejected = True
    check(f"parse rejects {bad[-1]!r}", rejected)

# 15. 12.1.10 fixes.
tmp_file = Path(_tf.gettempdir()) / f"ck1210-{os.getpid()}.txt"
tmp_file.write_bytes(GOOD)
os.chmod(tmp_file, 0o644)
check("cookie file in the temp folder refused", "inside your home folder" in (err_of(
      m._cookies_import, ns(path=str(tmp_file), name="t", force=False, use_for=None)) or ""))
check("refused file outside home is not touched (perms kept)", mode(tmp_file) == 0o644,
      oct(mode(tmp_file)))
tmp_file.unlink()
(H / "outlink").symlink_to(_tf.gettempdir())
outside = Path(_tf.gettempdir()) / f"ck1210b-{os.getpid()}.txt"
outside.write_bytes(GOOD)
check("file reached through a home symlink to /tmp refused", "inside your home folder" in (err_of(
      m._checked_cookie_file, str(H / "outlink" / outside.name), "Cookie file") or ""))
outside.unlink()
cfgdir = H / ".config" / "ytmusic-cli"
moved = H / "cfg-backup"
cfgdir.rename(moved)
cfgdir.write_text("not a folder")
warn = io.StringIO()
with contextlib.redirect_stderr(warn):
    got = m._cookie_default("mpv")
check("unusable settings folder: warning, no saved login", got is None
      and "saved cookie settings ignored" in warn.getvalue(), warn.getvalue().strip()[:90])
check("cookie commands report it as an error, not a crash", "Cannot use the folder" in (err_of(
      m._cookies_status, ns()) or ""))
cfgdir.unlink()
moved.rename(cfgdir)
real_input = builtins.input
def _eof(prompt=""):
    raise EOFError
builtins.input = _eof
sys.stdin.isatty = lambda: True
try:
    msg = err_of(m._cookies_choose, ns(use_for="mpv")) or ""
    check("Ctrl-D at `cookies choose`: clean message, nothing changed",
          "nothing was changed" in msg and m._cookie_default("download") == "work", msg)
    msg = err_of(m._cookies_remove, ns(name="work", yes=False)) or ""
    check("Ctrl-D at `cookies remove`: clean message, profile kept",
          "nothing was changed" in msg and (FOLDER / "work.txt").exists(), msg)
finally:
    builtins.input = real_input
    sys.stdin.isatty = real_isatty
check("missing custom folder names the way back", "cookies folder default" in (err_of(
      m._checked_cookie_folder, str(H / "gone"), False) or ""))

# 16. One location rule for every secret file: home or private runtime folder, never /tmp.
RUN = Path(os.environ["XDG_RUNTIME_DIR"])
check("runtime folder is recognised", m._private_runtime_dir() == RUN.resolve(),
      str(m._private_runtime_dir()))
rt_cookie = RUN / "export.txt"
rt_cookie.write_bytes(GOOD)
check("cookie file in the runtime folder imports", err_of(
      m._cookies_import, ns(path=str(rt_cookie), name="rt", force=True, use_for=None)) is None
      and (FOLDER / "rt.txt").exists())
tmp_auth = Path(_tf.gettempdir()) / f"auth1210-{os.getpid()}.json"
tmp_auth.write_text("{}")
os.chmod(tmp_auth, 0o644)
check("--auth file in /tmp refused", "inside your home folder" in (err_of(
      m.sanitize_and_validate_auth_path, str(tmp_auth)) or ""))
check("refused --auth file keeps its permissions", mode(tmp_auth) == 0o644)
tmp_auth.unlink()
rt_auth = RUN / "auth.json"
rt_auth.write_text("{}")
os.chmod(rt_auth, 0o644)
check("--auth file in the runtime folder accepted and made 0600",
      err_of(m.sanitize_and_validate_auth_path, str(rt_auth)) is None and mode(rt_auth) == 0o600)
home_auth = H / "auth.json"
home_auth.write_text("{}")
check("--auth file in home accepted", err_of(m.sanitize_and_validate_auth_path, str(home_auth)) is None)
KEY = "abcDEF123456"
for where, folder, want in (("/tmp", Path(_tf.gettempdir()), ""), ("runtime folder", RUN, KEY),
                            ("home", H, KEY)):
    key_file = folder / f"key1210-{os.getpid()}.txt"
    key_file.write_text(KEY)
    os.chmod(key_file, 0o644)
    os.environ["YT_ACOUSTID_KEY_FILE"] = str(key_file)
    os.environ.pop("ACOUSTID_API_KEY", None)
    m._ACOUSTID_KEY_CACHE = None
    warn = io.StringIO()
    with contextlib.redirect_stderr(warn):
        got = m._resolve_acoustid_key()
    ok = got == want and (("ignored" in warn.getvalue()) == (want == ""))
    if want == "":
        ok = ok and mode(key_file) == 0o644
    check(f"AcoustID key file in {where}: {'refused, untouched' if want == '' else 'used'}",
          ok, warn.getvalue().strip()[:80])
    key_file.unlink()
os.environ.pop("YT_ACOUSTID_KEY_FILE", None)
m._ACOUSTID_KEY_CACHE = None
loose = ROOT / "loose-runtime"
loose.mkdir(mode=0o755)
os.chmod(loose, 0o755)
os.environ["XDG_RUNTIME_DIR"] = str(loose)
check("a runtime folder others can open (0755) is not trusted",
      m._private_runtime_dir() != loose.resolve())
os.environ["XDG_RUNTIME_DIR"] = str(RUN)

# 14. Help topic exists.
with contextlib.redirect_stdout(io.StringIO()) as out:
    m._print_help("cookies")
check("help cookies prints the guide", "SAVED LOGINS" in out.getvalue() and "cookies import" in out.getvalue())

print()
print(f"{len(fails)} failed" if fails else "ALL PASSED")
sys.exit(1 if fails else 0)
