"""tests/test_15_4_3_review.py: regression checks for the REVIEW.md fixes, with made-up YouTube data. No network.

Covers:
  1. get_podcast keeps only `limit` episodes even when YouTube Music (ytmusicapi) sends the whole first page;
  2. resolve_podcast and the download planner honour `order` (newest by default, oldest turns the list around
     and then applies `limit`);
  3. `download --order` is accepted for --kind podcast, refused for any other kind (never silently ignored),
     and a bad value is refused by the parser;
  4. "an album" / "an artist" (not "a album") in the "not a podcast" message;
  5. L2: the look-ahead helper and the downloader start with -I -S; yt-dlp runs with -I and a short environment;
  6. L1: look-ahead answers are kept without cookies, and for 30 minutes (not 2 hours) with a login;
  7. L4: ffmpeg reads library files only with the expected demuxers (an ffconcat file named .m4a is refused);
  8. L5: the launcher refuses a writable .venv/bin and a Python another account could swap;
  9. I1: a frozen update source (the newest signed release over 180 days old, or none signed) is warned about;
 10. I9: the code no longer cites an unverifiable CVE number;
 11. the window's download, login and sign-in popups open within the screen (skipped without PySide6);
 12. mpv's yt-dlp chooses its own YouTube clients, and the failure hint names a client that is still forced.

Run: python tests/test_15_4_3_review.py   (prints PASS/FAIL lines; exit 1 on a failure)
"""
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
os.environ.setdefault("HOME", tempfile.mkdtemp(prefix="t15-rev-home-"))

from ytmusic_cli import cli, commands_download, commands_player, ytmusic_api  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.models import SearchResult  # noqa: E402

fails: list[str] = []


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def refused(func):
    """The message of the YTMusicWrapperError `func` raises, or "" when it raises none."""
    try:
        func()
    except YTMusicWrapperError as exc:
        return str(exc)
    return ""


SHOW_ID = "PLabcdefghijklmnopqrstuvwxyz012345"
EP = ["aaaaaaaaaa1", "bbbbbbbbbb2", "cccccccccc3", "dddddddddd4", "eeeeeeeee05"]   # newest first


class FakeLibrary:
    """No file is ever in the library."""

    def lookup(self, _vid):
        """Nothing downloaded."""
        return None


class LimitIsAMinimum:
    """Like ytmusicapi: `limit` is a minimum, so the whole first page comes back whatever the limit."""

    def get_podcast(self, playlistId, limit=100):
        """Five episodes, newest first, always all of them."""
        eps = [{"videoId": v, "title": f"Episode {i}", "browseId": "MPED" + v}
               for i, v in enumerate(EP, start=1)]
        return {"title": "The Show", "author": {"name": "The Host", "id": "UCx"}, "episodes": eps}


def client(yt):
    """A YouTubeMusic that talks to `yt`, with no waiting, no tracker and an empty library."""
    api = object.__new__(ytmusic_api.YouTubeMusic)
    api._yt = yt
    api._library = FakeLibrary()
    api._call = lambda func, _key, *a, **k: func(*a, **k)
    return api


# 1. get_podcast trims to `limit` -------------------------------------------------------------------------
api = client(LimitIsAMinimum())
data = api.get_podcast(SHOW_ID, limit=2)
check("1a get_podcast(limit=2) keeps 2 episodes although the page has 5",
      [e["videoId"] for e in data["episodes"]] == EP[:2], [e["videoId"] for e in data["episodes"]])
check("1b the kept episodes still get their links",
      all(e.get("url", "").endswith(e["videoId"]) for e in data["episodes"]))

# 2. order ------------------------------------------------------------------------------------------------
check("2a resolve_podcast newest, limit 3 -> the first 3 in YouTube's order",
      [r[0] for r in api.resolve_podcast(SHOW_ID, limit=3, order="newest")] == EP[:3])
check("2b resolve_podcast oldest, limit 2 -> the last 2 episodes, oldest first (limit after turning around)",
      [r[0] for r in api.resolve_podcast(SHOW_ID, limit=2, order="oldest")] == [EP[4], EP[3]])
_yt, plan = commands_download._collect_download(api, SHOW_ID, "podcast", limit=2)
check("2c download planner defaults to newest",
      [t[0] for t in plan.tracks] == EP[:2], [t[0] for t in plan.tracks])
_yt, plan = commands_download._collect_download(api, SHOW_ID, "podcast", limit=2, order="oldest")
check("2d download planner honours order=oldest",
      [t[0] for t in plan.tracks] == [EP[4], EP[3]], [t[0] for t in plan.tracks])
check("2e every planned episode is marked as a podcast episode", plan.podcast_ids == {EP[4], EP[3]})

# 3. download --order is accepted for podcasts and refused otherwise ---------------------------------------
parser = cli._build_parser()
args = parser.parse_args(["download", SHOW_ID, "--kind", "podcast", "--order", "oldest"])
check("3a `download --kind podcast --order oldest` parses", args.order == "oldest" and args.kind == "podcast")
args = parser.parse_args(["download", "some album", "--kind", "album", "--order", "oldest"])
msg = refused(lambda: commands_download._cmd_download(args, False))
check("3b `download --kind album --order oldest` is refused, not ignored",
      "--order applies only to --kind podcast" in msg, msg)
args = parser.parse_args(["download", "some song"])
check("3c `download` without --order parses with no order", args.order is None)
bad_order_refused = False
try:
    parser.parse_args(["download", SHOW_ID, "--kind", "podcast", "--order", "random"])
except SystemExit:
    bad_order_refused = True
check("3d a bad --order value is refused by the parser", bad_order_refused)

# 4. "an album" / "an artist" in the not-a-podcast message -----------------------------------------------
class SearchGives:
    """A search that returns one result of the given type."""

    def __init__(self, kind):
        self.kind = kind

    def search_or_reuse(self, *_a, **_k):
        """One result, of this test's type."""
        return [SearchResult(type=self.kind, id="MPREb_testid", title="Thing", artists=["Someone"])]


for kind, article in (("album", "an"), ("artist", "an"), ("song", "a"), ("playlist", "a")):
    msg = refused(lambda: commands_player._podcast_target(
        SearchGives(kind), "some words", 1, use_last=False, refresh=False, from_cache=False, persist=False))
    check(f"4 a {kind} result gets '{article} {kind}' in the message",
          f"is {article} {kind}, not a podcast" in msg, msg)

# ===================================================================== security fixes (review L1-L5, I1, I9)
import inspect  # noqa: E402
import json  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402

from ytmusic_cli import constants, convert, downloader_client, note_copies, playback, tagging  # noqa: E402
from ytmusic_cli import tool_commands, updates, ytdl_launcher, ytdlp_run  # noqa: E402

# 5. L2: Python children are isolated; yt-dlp gets a short environment ---------------------------------------
check("5a the launcher's environment list equals constants'",
      tuple(ytdl_launcher.CHILD_ENV_KEYS) == tuple(constants._YTDLP_ENV_KEYS)
      and tuple(ytdl_launcher.CHILD_ENV_PREFIXES) == tuple(constants._YTDLP_ENV_PREFIXES))
saved_env = dict(os.environ)
os.environ.update({"PYTHONPATH": "/nonexistent-evil", "NODE_OPTIONS": "--require /evil.js", "LD_AUDIT": "/evil.so",
                   "YTM_TEST_SECRET": "x", "HTTPS_PROXY": "http://proxy.invalid:1", "LC_ALL": "C.UTF-8"})
try:
    env = tool_commands._ytdlp_child_env()
    check("5b yt-dlp's environment drops PYTHONPATH, NODE_OPTIONS, LD_* and anything unknown",
          not {"PYTHONPATH", "NODE_OPTIONS", "LD_AUDIT", "YTM_TEST_SECRET"} & set(env), sorted(env))
    check("5c ... and keeps PATH, a proxy and LC_*", {"PATH", "HTTPS_PROXY", "LC_ALL"} <= set(env), sorted(env))
    saved_launcher = (ytdl_launcher.BOOT, ytdl_launcher.EXTRA, ytdl_launcher.FIXED_WAIT, ytdl_launcher.RESOLVE_TIMEOUT)
    ytdl_launcher.BOOT = ("import json, os, sys; print(json.dumps({'env': sorted(os.environ), "
                          "'isolated': sys.flags.isolated, 'argv': sys.argv[1:]}))")
    ytdl_launcher.EXTRA, ytdl_launcher.FIXED_WAIT, ytdl_launcher.RESOLVE_TIMEOUT = [], 0.0, 60.0
    try:
        code, text, _ready = ytdl_launcher.resolve(["-J"], "https://music.youtube.com/watch?v=aaaaaaaaaa1")
        seen = json.loads(text) if code == 0 else {}
    finally:
        (ytdl_launcher.BOOT, ytdl_launcher.EXTRA, ytdl_launcher.FIXED_WAIT,
         ytdl_launcher.RESOLVE_TIMEOUT) = saved_launcher
    check("5d mpv's launcher runs the real yt-dlp isolated (-I) with only the listed variables",
          seen.get("isolated") == 1 and "PYTHONPATH" not in seen.get("env", [])
          and "YTM_TEST_SECRET" not in seen.get("env", []) and "HTTPS_PROXY" in seen.get("env", []), str(seen)[:300])
finally:
    os.environ.clear()
    os.environ.update(saved_env)
if tool_commands._yt_dlp_installed():
    check("5e our own yt-dlp runs use -I, not -P", tool_commands._ytdlp_command()[:2] == [sys.executable, "-I"])
else:
    print("WARN 5e skipped: the yt_dlp module is not installed here", flush=True)
check("5f the launcher script mpv runs starts Python with -I",
      "-I -c" in inspect.getsource(tool_commands._ytdlp_for_mpv)
      and "-P -c" not in inspect.getsource(tool_commands._ytdlp_for_mpv))
started: list = []
saved_popen, saved_reap = playback.subprocess.Popen, playback._reap_child
playback.subprocess.Popen = lambda cmd, **kw: started.append(cmd)   # type: ignore[assignment]
playback._reap_child = lambda proc: None                            # type: ignore[assignment]
sock_dir = Path(tempfile.mkdtemp(prefix="t15-rev-sock-"))
try:
    os.environ.pop("YTMUSIC_NO_PREFETCH", None)
    playback._spawn_prefetcher(sock_dir / "mpv.sock", str(sock_dir / "yt-dlp"))
finally:
    playback.subprocess.Popen, playback._reap_child = saved_popen, saved_reap   # type: ignore[assignment]
check("5g the look-ahead helper starts with -I -S, as the launcher does",
      bool(started) and started[0][1:3] == ["-I", "-S"], str(started))
check("5h the background downloader starts with -I -S",
      '"-I", "-S", str(_entry_script()), "_downloader"' in inspect.getsource(downloader_client))

# 6. L1: kept look-ahead answers hold no cookies, and last 30 minutes with a login --------------------------
check("6a a login (--cookies FILE, --cookies-from-browser=NAME) shortens how long answers are kept",
      ytdl_launcher.keep_ttl(["-J", "--cookies", "/x"]) == ytdl_launcher.LOGIN_TTL
      and ytdl_launcher.keep_ttl(["--cookies-from-browser=firefox"]) == ytdl_launcher.LOGIN_TTL
      and ytdl_launcher.keep_ttl(["-J", "--format", "bestaudio"]) == ytdl_launcher.TTL
      and ytdl_launcher.LOGIN_TTL < ytdl_launcher.TTL)
answer = {"id": "aaaaaaaaaa1", "cookies": "SID=top", "url": "https://rr1.googlevideo.com/x",
          "http_headers": {"User-Agent": "UA", "Cookie": "SID=hdr"},
          "requested_formats": [{"url": "https://rr1.googlevideo.com/a", "cookies": "SID=fmt",
                                 "http_headers": {"cookie": "SID=lower", "Referer": "r"}}]}
clean = ytdl_launcher.without_cookies(answer)
check("6b without_cookies takes out every cookies field and Cookie header, and keeps the rest",
      "SID=" not in json.dumps(clean) and clean["http_headers"] == {"User-Agent": "UA"}
      and clean["requested_formats"][0]["http_headers"] == {"Referer": "r"} and clean["url"] == answer["url"])
here = Path(tempfile.mkdtemp(prefix="t15-rev-here-"))
saved_here, saved_resolve = ytdl_launcher.HERE, ytdl_launcher.resolve
ytdl_launcher.HERE = str(here)
ytdl_launcher.resolve = lambda opts, url: (0, json.dumps(answer), time.time())   # type: ignore[assignment]
try:
    login_opts = ["-J", "--cookies", str(here / "mpv-cookies.txt")]
    (here / ytdl_launcher.ARGS_FILE_NAME).write_text(json.dumps(login_opts), encoding="utf-8")
    link = "https://music.youtube.com/watch?v=aaaaaaaaaa1"
    code = ytdl_launcher.prefetch(link)
    kept_path = Path(ytdl_launcher.cache_file(login_opts, link))
    kept_text = kept_path.read_text(encoding="utf-8") if kept_path.exists() else ""
    check("6c the look-ahead keeps its answer on disk without any cookie", code == 0 and kept_text
          and "SID=" not in kept_text, kept_text[:200])
    entry = json.loads(kept_text)
    entry["created"] = time.time() - (ytdl_launcher.LOGIN_TTL + 60)
    kept_path.write_text(json.dumps(entry), encoding="utf-8")
    check("6d with a login, an answer older than 30 minutes is no longer used",
          ytdl_launcher.load_fresh(str(kept_path), ytdl_launcher.keep_ttl(login_opts)) is None
          and ytdl_launcher.load_fresh(str(kept_path), ytdl_launcher.TTL) is not None)
    entry["created"] = time.time() + 3600
    kept_path.write_text(json.dumps(entry), encoding="utf-8")
    check("6e a kept answer dated in the future is not used", ytdl_launcher.load_fresh(str(kept_path)) is None)
finally:
    ytdl_launcher.HERE, ytdl_launcher.resolve = saved_here, saved_resolve   # type: ignore[assignment]

# 7. L4: ffmpeg reads library files only with the expected demuxers -----------------------------------------
ran: list = []


def fake_run(cmd, **_kw):
    """Record ffmpeg's command line instead of running it."""
    ran.append(list(cmd))
    return subprocess.CompletedProcess(cmd, 0, b"", b"")


def whitelisted(cmd) -> bool:
    """True when -format_whitelist (the library list) comes before -i."""
    return ("-format_whitelist" in cmd and "-i" in cmd and cmd.index("-format_whitelist") < cmd.index("-i")
            and cmd[cmd.index("-format_whitelist") + 1] == constants._LIBRARY_DEMUXERS)


lib = Path(tempfile.mkdtemp(prefix="t15-rev-lib-"))
track = lib / "t.m4a"
track.write_bytes(b"")
# The three modules share the one subprocess module, so subprocess.run itself is swapped, and put back after.
real_run = subprocess.run
saved_tools = [(module, module._resolve_tool) for module in (tagging, note_copies, ytdlp_run)]
for module, _tool in saved_tools:
    module._resolve_tool = lambda *_a, **_k: "ffmpeg"   # type: ignore[attr-defined]
subprocess.run = fake_run                               # type: ignore[assignment]
try:
    for name, call in (("retag (tagging)", lambda: tagging._retag_existing(track, "a", "b", "c", None, None)),
                       ("note comment (note_copies)", lambda: note_copies._write_comment(track, "aaaaaaaaaa1", None)),
                       ("re-encode (ytdlp_run)", lambda: ytdlp_run._reencode(track, "mp3", ()))):
        ran.clear()
        try:
            call()
        except (YTMusicWrapperError, OSError):   # only the command line matters here
            pass
        check(f"7a {name}: ffmpeg gets -format_whitelist before -i", bool(ran) and whitelisted(ran[0]), str(ran)[:300])
finally:
    subprocess.run = real_run                           # type: ignore[assignment]
    for module, tool in saved_tools:
        module._resolve_tool = tool                     # type: ignore[attr-defined]
probe = convert._Probe(container="mov,mp4,m4a,3gp,3g2,mj2", duration=1.0, audio_index=0, codec="aac",
                       sample_rate=44100, channels=2, cover_index=None, has_video=False)
check("7b convert passes ffprobe's own container name to ffmpeg", convert._demuxer_whitelist(probe) == probe.container)
odd = convert._Probe(container="mov -i http://x", duration=1.0, audio_index=0, codec="aac", sample_rate=44100,
                     channels=2, cover_index=None, has_video=False)
check("7c ... and refuses a name that is not plain demuxer names",
      "does not read" in refused(lambda: convert._demuxer_whitelist(odd)))
ffmpeg = shutil.which("ffmpeg")
if ffmpeg is None:
    print("WARN 7d skipped: no ffmpeg on PATH to try the whitelist on real files", flush=True)
else:
    work = Path(tempfile.mkdtemp(prefix="t15-rev-ff-"))
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=d=0.3", str(work / "a.wav")], check=True)
    made = [work / "a.wav"]
    for suffix in ("m4a", "mp3", "opus", "flac"):
        out = work / f"a.{suffix}"
        if subprocess.run([ffmpeg, "-v", "error", "-i", str(work / "a.wav"), str(out)]).returncode == 0:
            made.append(out)
    (work / "evil.m4a").write_text(f"ffconcat version 1.0\nfile {work / 'a.wav'}\n", encoding="utf-8")

    def reads(path: Path) -> bool:
        """True when ffmpeg, as the tool runs it, will read `path`."""
        return subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file",
                               "-format_whitelist", constants._LIBRARY_DEMUXERS, "-i", f"file:{path}",
                               "-f", "null", "-"], capture_output=True).returncode == 0
    check("7d every library format is read under the whitelist", all(reads(p) for p in made),
          str([p.name for p in made if not reads(p)]))
    check("7e an ffconcat playlist named .m4a is refused", not reads(work / "evil.m4a"))

# 8. L5: the launcher refuses a Python another account could swap ------------------------------------------
launcher_src = PROJECT / "ytmusic"
if not launcher_src.is_file():
    print("WARN 8 skipped: no ytmusic launcher in this folder", flush=True)
else:
    pkg = Path(tempfile.mkdtemp(prefix="t15-rev-pkg-"))
    shutil.copy2(launcher_src, pkg / "ytmusic")
    entry_name = "1.0.0_Mac.py" if sys.platform == "darwin" else "1.0.0_Linux.py"
    (pkg / entry_name).write_text('print("ENTRY RAN")\n', encoding="utf-8")
    (pkg / ".venv" / "bin").mkdir(parents=True)
    (pkg / ".venv" / "pyvenv.cfg").write_text("", encoding="utf-8")
    (pkg / ".venv" / "bin" / "python").symlink_to(os.path.realpath(sys.executable))
    for p in (pkg, pkg / ".venv", pkg / ".venv" / "bin", pkg / "ytmusic", pkg / entry_name):
        p.chmod(p.stat().st_mode & ~0o022)

    def launch() -> subprocess.CompletedProcess:
        """Run the launcher copy; its output and exit code."""
        return subprocess.run(["sh", str(pkg / "ytmusic")], capture_output=True, text=True, timeout=60,
                              env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, cwd=str(pkg))
    done = launch()
    check("8a a safe setup runs the entry file", done.returncode == 0 and "ENTRY RAN" in done.stdout,
          (done.stdout + done.stderr)[-300:])
    (pkg / ".venv" / "bin").chmod(0o777)
    done = launch()
    check("8b a .venv/bin anyone can write is refused (it was only a warning)",
          done.returncode == 1 and "ENTRY RAN" not in done.stdout and ".venv/bin" in done.stderr, done.stderr[-300:])
    (pkg / ".venv" / "bin").chmod(0o755)
    open_dir = Path(tempfile.mkdtemp(prefix="t15-rev-open-"))
    fake = open_dir / "python3"
    fake.write_text("#!/bin/sh\necho SWAPPED\n", encoding="utf-8")
    fake.chmod(0o755)
    open_dir.chmod(0o777)
    (pkg / ".venv" / "bin" / "python").unlink()
    (pkg / ".venv" / "bin" / "python").symlink_to(fake)
    try:
        done = launch()
    finally:
        open_dir.chmod(0o700)
    check("8c a Python in a folder anyone can write is refused, following the link",
          done.returncode == 1 and "SWAPPED" not in done.stdout and "changed by anyone" in done.stderr,
          (done.stdout + done.stderr)[-300:])

# 9. I1: a frozen update source is noticed ------------------------------------------------------------------
DAY = 86400
NOW = 1_800_000_000


class FakeGit:
    """rev-list and show -s --format=%ct over a made-up branch: [(sha, committer time), ...], newest first."""

    def __init__(self, commits):
        self.commits = commits

    def run(self, *args):
        """Answer the two git commands _newest_signed_age() uses."""
        if args[0] == "rev-list":
            return subprocess.CompletedProcess(args, 0, "\n".join(sha for sha, _t in self.commits), "")
        if args[0] == "show":
            return subprocess.CompletedProcess(args, 0, str(dict(self.commits)[args[-1]]), "")
        return subprocess.CompletedProcess(args, 1, "", "unexpected")


def sha(n: int) -> str:
    """A well-formed 40-character commit id."""
    return f"{n:040x}"


signed: set = set()
saved_signed = updates._signed_by_listed_key
updates._signed_by_listed_key = lambda _git, commit: commit in signed   # type: ignore[assignment]
try:
    signed = {sha(1)}
    age, warning = updates._staleness(FakeGit([(sha(1), NOW - 10 * DAY)]), "x", NOW)
    check("9a a signed release 10 days old: no warning", age == 10 and warning is None, str((age, warning)))
    age, warning = updates._staleness(FakeGit([(sha(1), NOW - 200 * DAY)]), "x", NOW)
    check("9b one 200 days old: a freeze warning", age == 200 and warning and "freeze" in warning, str(warning))
    age, warning = updates._staleness(FakeGit([(sha(2), NOW), (sha(1), NOW - 200 * DAY)]), "x", NOW)
    check("9c an unsigned commit dated today does not hide an old release", age == 200 and warning, str(age))
    signed = set()
    age, warning = updates._staleness(FakeGit([(sha(2), NOW)]), "x", NOW)
    check("9d no signed commit at all: a warning", age is None and warning and "signed" in warning, str(warning))
finally:
    updates._signed_by_listed_key = saved_signed   # type: ignore[assignment]
status = updates.UpdateStatus(Path("."), updates.default_source(), signed_age_days=3, stale=None)
check("9e update --json reports the release's age", status.as_dict().get("signed_age_days") == 3
      and "stale" in status.as_dict())

# 10. I9: no unverifiable CVE number is cited in the code any more -------------------------------------------
cited = [p.name for p in (PROJECT / "ytmusic_cli").glob("*.py") if "CVE-2026-123095" in p.read_text(encoding="utf-8")]
check("10a the code no longer cites CVE-2026-123095", not cited, str(cited))

# 11. The window's popups keep to the screen (a long download question used to open 2,000+ px wide) -------
try:
    import PySide6  # noqa: F401
except ImportError:
    print("WARN 11 skipped: PySide6 is not installed here", flush=True)
else:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from types import SimpleNamespace
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QApplication, QDialog, QWidget
    from ytmusic_gui import bridge, common, downloads_panel

    qt_app = QApplication.instance() or QApplication([])
    opened: list = []
    saved_exec, saved_screen = QDialog.exec, common._screen_size

    def measure(self) -> int:
        """Show the dialog, note its size, and close it as if cancelled."""
        self.show()
        qt_app.processEvents()
        opened.append((self.windowTitle(), self.width(), self.height()))
        self.hide()
        return 0
    QDialog.exec = measure                                    # type: ignore[method-assign]
    question = ('"A Very Long Track Title (Deluxe Remastered Edition) [feat. Someone]" was not downloaded: '
                "YouTube wants a sign-in to confirm your age. Retrying uses your saved login. ") * 3
    options = ["Retry with your saved login and keep it for the other tracks of this job " + "x" * 150,
               "Skip this track", "Decide later"]
    parent = QWidget()
    try:
        for width, height in ((1366, 768), (800, 600)):
            common._screen_size = lambda _w, s=QSize(width, height): s   # type: ignore[assignment]
            opened.clear()
            common.ask_choice(parent, "choice", question, options, check_text="Use this answer every time")
            common.ask_choice(parent, "long", question * 8, options * 6)
            bridge.QtUI.show_dialog(SimpleNamespace(parent_window=parent, closing=False),  # type: ignore[arg-type]
                                    bridge._Question("choose", question, options, 0))
            bridge.QtUI.show_dialog(SimpleNamespace(parent_window=parent, closing=False),  # type: ignore[arg-type]
                                    bridge._Question("secret", question))
            downloads_panel._ask_custom_tags(parent, {})
            too_big = [o for o in opened if o[1] > width * common._DIALOG_SCREEN_SHARE + 1
                       or o[2] > height * common._DIALOG_SCREEN_SHARE + 1 or o[1] > common._DIALOG_WIDTH]
            check(f"11 on a {width} x {height} screen every download/login popup opens within it",
                  len(opened) == 5 and not too_big, str(too_big or opened))
    finally:
        QDialog.exec, common._screen_size = saved_exec, saved_screen   # type: ignore[method-assign]


# 12. mpv's yt-dlp is not forced onto one YouTube client: a forced android left nothing to play with current
#     yt-dlp ("Requested format is not available"), and the failure hint names a client that is still forced.
import contextlib  # noqa: E402
import io  # noqa: E402

from ytmusic_cli import constants, playback, tool_commands  # noqa: E402

saved_env = {name: os.environ.pop(name, None) for name in ("MPV_YTDL_OPTIONS", "MPV_YTDL_COOKIES")}
try:
    check("12a by default mpv's yt-dlp chooses its own clients",
          constants._DEFAULT_YTDL_OPTIONS.lower() in ("", "none", "off", "default"), constants._DEFAULT_YTDL_OPTIONS)
    private = Path(tempfile.mkdtemp(prefix="t15-rev-mpv-"))
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        raw_opts = tool_commands._ytdl_options_arg(private) or ""
    check("12b ... so --ytdl-raw-options carries no extractor-args", "extractor-args" not in raw_opts, raw_opts)
    check("12c no client is reported as forced by default", playback._forced_clients() == "")
    os.environ["MPV_YTDL_OPTIONS"] = "extractor-args=youtube:player_client=android"
    check("12d MPV_YTDL_OPTIONS=...player_client=android is reported as forced", playback._forced_clients() == "android")
    os.environ["MPV_YTDL_OPTIONS"] = "extractor-args=youtube:player_client=default,-android"
    check("12e 'default' in the list still lets yt-dlp choose", playback._forced_clients() == "")
    os.environ["MPV_YTDL_OPTIONS"] = "extractor-args=youtube:player_client=android"
    hint = io.StringIO()
    with contextlib.redirect_stderr(hint), contextlib.redirect_stdout(io.StringIO()):
        playback._playback_failed_hint("./ytmusic", probe="ERROR: [youtube] x: Requested format is not "
                                       "available. Use --list-formats for a list of available formats")
    check("12f the 'format not available' hint names the forced client and how to undo it",
          "forces the YouTube client(s) android" in hint.getvalue() and "unset MPV_YTDL_OPTIONS" in hint.getvalue(),
          hint.getvalue()[:300])
finally:
    for name, value in saved_env.items():
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value

print()
if fails:
    print(f"{len(fails)} FAILED")
    sys.exit(1)
print("all passed")
