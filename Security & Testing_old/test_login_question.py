"""Tests for the 12.1.11 login question. Usage: python test_login_question.py [PROGRAM.py]

Offline: yt-dlp is replaced by a stand-in that fails with real yt-dlp error
texts, so every branch of the question can be checked without YouTube.
"""
import builtins, contextlib, importlib.util, io, os, sys, tempfile
from pathlib import Path

PROGRAM = os.path.abspath(sys.argv[1] if len(sys.argv) > 1
                          else Path(__file__).resolve().parent / "12.1.11.py")
os.environ.pop("YTMUSIC_NO_COOKIE_FALLBACK", None)
os.environ.pop("YTMUSIC_TRACE", None)
spec = importlib.util.spec_from_file_location("m", PROGRAM)
m = importlib.util.module_from_spec(spec)
sys.modules["m"] = m
spec.loader.exec_module(m)
fails = []


def check(name, ok, detail=""):
    """Print PASS/FAIL."""
    print(("PASS " if ok else "FAIL ") + name + ("" if ok or not detail else f"  [{detail}]"))
    if not ok:
        fails.append(name)


# 1. Which errors count. The first two are the exact texts from a real run.
AGE = ("ERROR: [youtube] FHtE1SaKUgs: Sign in to confirm your age. This video may be "
       "inappropriate for some users. Use --cookies-from-browser or --cookies for the "
       "authentication. See  https://github.com/yt-dlp/yt-dlp/wiki/FAQ")
E403 = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
BOT = "ERROR: [youtube] abc: Sign in to confirm you’re not a bot. Use --cookies-from-browser"
cases = [
    (E403, "YouTube refused the download (403)"),
    (AGE, "YouTube wants to confirm your age"),
    (BOT, "YouTube wants to check that you are not a bot"),
    ("Sign in to confirm you're not a bot", "YouTube wants to check that you are not a bot"),
    ("Join this channel to get access to members-only content like this video",
     "this track is for channel members only"),
    ("This video is only available to Music Premium members",
     "this track needs YouTube Music Premium"),
    ("Private video. Sign in if you've been granted access to this video",
     "this is a private video"),
    ("This video requires login. Use --cookies-from-browser or --cookies for the authentication",
     "YouTube says this needs a signed-in account"),
    ("The uploader has not made this video available in your country", None),
    ("Video unavailable. This video has been removed by the uploader", None),
    ("ERROR: [youtube] a403bcdefgh: Video unavailable", None),
    ("", None),
]
for text, want in cases:
    got = m._login_problem(text)
    check(f"_login_problem: {text[:55]!r} -> {want}", (got[0] if got else None) == want, str(got))

# 2. The flow in _download_one, with yt-dlp replaced.
calls = []


def fake_run(url, outdir, fmt, *, cookie_source=None, **kw):
    """Fail with the error for this URL unless a login is used."""
    calls.append((url, cookie_source))
    if cookie_source:
        return True, Path("/x.m4a"), "ok", {}
    return False, Path(), {"age": AGE, "bot": BOT, "403": E403,
                           "region": "not made this video available in your country"}[url], {}


m._run_ytdlp = fake_run
OUT = Path(tempfile.mkdtemp())


def run(url, answers=(), interactive=True, cookie_source=None):
    """One _download_one call; returns (ok, stdout, stderr, calls made)."""
    calls.clear()
    feed = iter(answers)
    real = builtins.input
    builtins.input = lambda prompt="": next(feed)
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ok, *_ = m._download_one(url, OUT, "m4a", ask_cookies=interactive,
                                     cookie_source=cookie_source)
    finally:
        builtins.input = real
    return ok, out.getvalue(), err.getvalue(), list(calls)


def reset():
    """Forget answers from earlier checks (a new run of the tool)."""
    m._cookie_fallback_for_run = False
    m._cookie_hint_shown = False


reset()
ok, out, err, c = run("age", answers=["1"])
check("age check: asks, heading names the reason", "YOUTUBE WANTS TO CONFIRM YOUR AGE" in out, out[:200])
check("age check: says which login and when it helps",
      "profile you used last" in out and "accepted by YouTube as an adult" in out)
check("age check: same three answers", "[1] Yes, for this track  [2] Yes, for the rest of this run  [3] No" in out)
check("answer 1: retried once with firefox, succeeded", ok and c == [("age", None), ("age", "firefox")], str(c))
ok, out, err, c = run("bot", answers=["3"])
check("answer 1 was for that track only: asks again next time", "NOT A BOT" in out)
check("answer 3: no retry", (not ok) and c == [("bot", None)], str(c))

reset()
ok, out, err, c = run("403", answers=["2"])
check("403 still asks as before", "YOUTUBE REFUSED THE DOWNLOAD (403)" in out and ok)
ok, out, err, c = run("age")
check("after answer 2: an age check is retried without asking (the reported case)",
      ok and "[1] Yes" not in out and c == [("age", None), ("age", "firefox")], out + str(c))
ok, out, err, c = run("bot")
check("after answer 2: a bot check is retried without asking", ok and "[1] Yes" not in out)
ok, out, err, c = run("region")
check("a country block is never retried and never asks", (not ok) and len(c) == 1 and "[1]" not in out)

reset()
ok, out, err, c = run("age", interactive=False)
check("no terminal / --yes: no question, no retry, one hint naming the reason",
      (not ok) and len(c) == 1 and "[login] YouTube wants to confirm your age" in err
      and "NOT used" in err, err)
ok, out, err, c = run("bot", interactive=False)
check("the hint is shown only once per run", "[login]" not in err)

reset()
ok, out, err, c = run("age", cookie_source="work")
check("a login already chosen: no question", ok and "[1]" not in out and c == [("age", "work")])
os.environ["YTMUSIC_NO_COOKIE_FALLBACK"] = "1"
ok, out, err, c = run("age")
check("YTMUSIC_NO_COOKIE_FALLBACK=1: never asks", (not ok) and "[1]" not in out and len(c) == 1)
os.environ.pop("YTMUSIC_NO_COOKIE_FALLBACK")

reset()
os.environ["YTMUSIC_TRACE"] = "1"
ok, out, err, c = run("age", answers=["1"])
tr = [ln for ln in err.splitlines() if ln.startswith("[trace]")]
check("trace names the reason, with no path or link",
      any("YouTube wants to confirm your age: you allowed" in ln for ln in tr)
      and not any("/" in ln for ln in tr), str(tr))
os.environ.pop("YTMUSIC_TRACE")
check("retry message says [login], not [403]",
      "[login] retrying with firefox cookies" in err and "[403]" not in err, err[-200:])

print("\n" + (f"{len(fails)} failed" if fails else "ALL PASSED"))
sys.exit(1 if fails else 0)
