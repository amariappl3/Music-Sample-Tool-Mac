"""ytmusic_cli/ytdl_launcher.py: the small program mpv runs instead of plain yt-dlp (section 3).

This file is NOT imported by the tool. tool_commands._ytdl_launcher_source() reads its text, fills in the five
lines marked "SET-BY-LOADER" below, and saves the result as "yt-dlp" in mpv's private folder; mpv then runs
that copy as a separate process. It lives here as a real file (it was a 214-line string in constants.py) so
that ruff and mypy check it like the rest of the code, and so a timeout and the other rules can be tested.

What it does, in order of the functions below:

    split()         picks the yt-dlp options and the link out of mpv's call
    cache_file()    where the answer for one link is kept (resolved-*.json)
    keep_ttl()      how long a kept answer lasts: 2 hours, 30 minutes when a login is in use
    without_cookies()  the copy of an answer that is kept: every cookie taken out
    load_fresh()    reuse a kept answer younger than keep_ttl()
    child_env()     the few environment variables the real yt-dlp gets
    resolve()       run the real yt-dlp (with the isolation options in EXTRA), give up after RESOLVE_TIMEOUT
                    seconds, and work out when the stream link may be opened
    answer_problem()  refuse an answer that holds a line break or control character in a field mpv reads
    prefetch()      `--ytm-prefetch LINK`, called by the look-ahead helper: resolve early and keep the answer
    answer_for_mpv()  the normal call: answer from the cache or resolve now, wait until the link is ready,
                    then print yt-dlp's JSON for mpv

Rules that matter here: nothing is imported from ytmusic_cli (the copy runs alone, with no package beside
it); the program's own folder is never on the search path; an answer mpv must not see is deleted and
never printed; a yt-dlp that does not answer in time is stopped together with everything it started.

Overview: Beginner Guide, chapter "ytmusic_cli/ytdl_launcher.py".
"""
import sys

if __name__ == "__main__":
    # Before any other import: a file named like a standard module in the current folder must not be loaded.
    sys.path[:] = [entry for entry in sys.path if entry not in ("", ".")]

import hashlib  # noqa: E402
import importlib  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
from typing import Any  # noqa: E402

# The five lines below are replaced by tool_commands._ytdl_launcher_source() (the loader refuses to
# continue if one of them is missing or appears twice). The values here are only for reading and tests.
HERE: str = ""  # SET-BY-LOADER
FIXED_WAIT: float | None = None  # SET-BY-LOADER
BOOT: str = ""  # SET-BY-LOADER
EXTRA: list[str] = []  # SET-BY-LOADER
RESOLVE_TIMEOUT: float = 90.0  # SET-BY-LOADER

FALLBACK_WAIT, MAX_WAIT, TTL = 5.0, 30.0, 7200.0
# With a login in use, a kept answer lasts 30 minutes, not 2 hours (it holds no cookies, see without_cookies()).
LOGIN_TTL = 1800.0
LOGIN_OPTIONS = ("--cookies", "--cookies-from-browser")
# The only environment variables the real yt-dlp is given. The same list as constants._YTDLP_ENV_KEYS (this
# file cannot import it); tests/test_15_4_6_review.py checks that they are equal.
CHILD_ENV_KEYS = (
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", "TMPDIR", "TMP", "TEMP",
    "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "DENO_DIR",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "YTDLP_NO_PLUGINS", "YTMUSIC_TRACE", "NO_COLOR",
)
CHILD_ENV_PREFIXES = ("LC_",)
TIMED_OUT = 124                           # the exit code `timeout` uses; mpv sees a failed yt-dlp
ARGS_FILE_NAME = "ytdl-args.json"
# Every control character (0 to 31 and 127), line breaks included. mpv 0.42 refuses
# the same set in a playlist-entry URL, and older mpv builds do not check at all.
CONTROL_CHARS = frozenset([chr(code) for code in range(32)] + [chr(127)])
# Free text that is never parsed by mpv (descriptions, tags, comments). Their subtrees are
# skipped, because they routinely contain line breaks. Every other string is checked,
# so a field mpv does read cannot slip through by having an unexpected name.
# Checked against mpv's player/lua/ytdl_hook.lua (2026-12): "description" is read only as a
# tag. On the EDL path it is length-prefixed (edl_escape), so a line break cannot end the
# entry; with manifests it is set as metadata/by-key with mp.set_property, never run as a
# command. Chapters come from "chapters", never from "description". Skipping it is safe.
FREE_TEXT_FIELDS = frozenset(["description", "tags", "categories", "comments"])
MAX_ANSWER_DEPTH = 50


def trace(what: str) -> None:
    """Print one line to stderr when YTMUSIC_TRACE is on (the tool's usual switch). Never raises.

    Called by: forget(), stop_group(), resolve(), note_refusal(), prefetch(), answer_for_mpv().
    """
    if os.environ.get("YTMUSIC_TRACE", "").strip().lower() in ("", "0", "false", "no", "off"):
        return
    try:
        print("[trace] ytdl-launcher: " + what, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        return


def split(args: list[str]) -> tuple[list[str] | None, str | None]:
    """Split mpv's call into (yt-dlp options, link), or (None, None) when it is not a one-link lookup.

    Called by: answer_for_mpv().
    """
    if "-J" not in args:
        return None, None
    if "--" in args:
        index = args.index("--")
        if len(args) - index == 2:
            return args[:index], args[index + 1]
        return None, None
    if args and args[-1].startswith(("http://", "https://")):
        return args[:-1], args[-1]
    return None, None


def cache_file(opts: list[str], url: str) -> str:
    """The path where the answer for these options and this link is kept.

    Called by: prefetch(), answer_for_mpv().
    """
    digest = hashlib.sha256(json.dumps([opts, url]).encode("utf-8")).hexdigest()
    return os.path.join(HERE, "resolved-" + digest + ".json")


def keep_ttl(opts: list[str]) -> float:
    """How long an answer for these options may be kept: LOGIN_TTL when they carry a login, else TTL.

    Called by: prefetch(), answer_for_mpv().
    """
    for opt in opts:
        if opt in LOGIN_OPTIONS or opt.startswith(tuple(name + "=" for name in LOGIN_OPTIONS)):
            return LOGIN_TTL
    return TTL


def without_cookies(value: Any, depth: int = 0) -> Any:
    """A copy of a yt-dlp answer with every "cookies" field and every Cookie header taken out.

    Recent yt-dlp puts the cookies it would send in each format ("cookies") and older ones in http_headers;
    the copy kept on disk must hold neither. mpv does not need them for YouTube's stream links, which are
    signed and on another domain than the login's cookies. Deeper than MAX_ANSWER_DEPTH: None (not kept).
    Called by: without_cookies(), prefetch().
    """
    if depth > MAX_ANSWER_DEPTH:
        return None
    if isinstance(value, dict):
        kept: dict[str, Any] = {}
        for name, item in value.items():
            if name == "cookies":
                continue
            if name == "http_headers" and isinstance(item, dict):
                item = {key: val for key, val in item.items() if str(key).lower() != "cookie"}
            kept[name] = without_cookies(item, depth + 1)
        return kept
    if isinstance(value, list):
        return [without_cookies(item, depth + 1) for item in value]
    return value


def child_env() -> dict[str, str]:
    """The environment the real yt-dlp is given: only CHILD_ENV_KEYS and LC_* from mpv's.

    Called by: resolve().
    """
    return {key: value for key, value in os.environ.items()
            if key in CHILD_ENV_KEYS or key.startswith(CHILD_ENV_PREFIXES)}


def save(path: str, obj: Any) -> None:
    """Write `obj` as JSON to `path` through a private temporary file, never over a link, then swap it in.

    Called by: note_refusal(), prefetch(), answer_for_mpv().
    """
    tmp = "%s.tmp%d" % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(obj, handle)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_fresh(path: str, ttl: float = TTL) -> dict[str, Any] | None:
    """The kept answer at `path` if it is younger than `ttl` seconds and well formed, else None.

    Called by: prefetch(), answer_for_mpv().
    """
    try:
        with open(path, encoding="utf-8") as handle:
            entry = json.load(handle)
        if 0 <= time.time() - float(entry["created"]) < ttl and isinstance(entry["text"], str):
            return dict(entry)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


def forget(path: str) -> None:
    """Delete a saved answer that must not be used again (one that was refused).

    Called by: prefetch(), answer_for_mpv().
    """
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        trace("could not delete a refused answer (%s)" % type(exc).__name__)


def stop_group(proc: "subprocess.Popen[bytes]") -> None:
    """Kill yt-dlp and everything it started (it runs in its own process group), then collect it.

    A JavaScript helper that yt-dlp starts would survive a plain kill of yt-dlp alone.
    Called by: resolve().
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass                                           # already gone
    except OSError as exc:
        trace("could not stop the whole group (%s); stopping yt-dlp alone" % type(exc).__name__)
        proc.kill()
    try:
        proc.communicate(timeout=10.0)
    except subprocess.TimeoutExpired:
        trace("yt-dlp did not exit after it was killed")


def resolve(opts: list[str], url: str) -> tuple[int, str, float]:
    """Run the real yt-dlp for one link. Returns (exit code, its output, when the link may be opened).

    yt-dlp gets RESOLVE_TIMEOUT seconds. After that it is killed with everything it started, a line on
    stderr says so (mpv's log shows it), and the exit code is TIMED_OUT with no output.
    Called by: prefetch(), answer_for_mpv().
    """
    # -I: mpv passes on its whole environment, so PYTHON* variables are ignored; child_env() drops the rest.
    command = [sys.executable, "-I", "-c", BOOT] + list(EXTRA) + list(opts) + ["--", url]
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True, env=child_env())
    try:
        out, _ = proc.communicate(timeout=RESOLVE_TIMEOUT)
    except subprocess.TimeoutExpired:
        stop_group(proc)
        print("ytdl-launcher: yt-dlp gave no answer within %g seconds and was stopped" % RESOLVE_TIMEOUT,
              file=sys.stderr, flush=True)
        return TIMED_OUT, "", time.time()
    except BaseException:
        stop_group(proc)                               # Ctrl-C or a signal: never leave yt-dlp behind
        raise
    text = out.decode("utf-8", "replace")
    now = time.time()
    ready = now + (FALLBACK_WAIT if FIXED_WAIT is None else FIXED_WAIT)
    if proc.returncode == 0 and FIXED_WAIT is None:
        try:
            info = json.loads(text)
            formats = [info] + list(info.get("requested_formats") or [])
            found = [f.get("available_at") for f in formats if isinstance(f, dict)]
            times = [x for x in found if isinstance(x, (int, float)) and not isinstance(x, bool)]
            if times:
                latest = max(times)
                # yt-dlp sets available_at to the whole second of its lookup when YouTube asks for no wait, and
                # its own downloader then waits available_at - int(time.time()) seconds: none once that second
                # has begun. The same rule here (Linux 15.4.5, Mac 15.4.6); before, half a second was added even then.
                ready = now if latest <= int(now) else min(latest + 0.5, now + MAX_WAIT)
        except (ValueError, AttributeError, TypeError) as exc:
            trace("could not read when the stream is ready (%s); using the fixed wait" % type(exc).__name__)
    return proc.returncode, text, ready


def field_problem(value: Any, depth: int) -> str | None:
    """Why this part of yt-dlp's answer must not reach mpv, or None when it is fine.

    Called by: field_problem(), answer_problem().
    """
    if depth > MAX_ANSWER_DEPTH:
        return "nests deeper than 50 levels"
    if isinstance(value, dict):
        for name, item in value.items():
            if name in FREE_TEXT_FIELDS:
                continue
            found = field_problem(item, depth + 1)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = field_problem(item, depth + 1)
            if found:
                return found
    elif isinstance(value, str) and not CONTROL_CHARS.isdisjoint(value):
        return ("contains a line break or control character in a field mpv reads "
                "(the ytdl_hook playlist-injection pattern)")
    return None


def answer_problem(text: str) -> str | None:
    """Why mpv must not get this yt-dlp answer: a short reason, or None if it may.

    Called by: prefetch(), answer_for_mpv().
    """
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        return "is not valid JSON, or nests too deeply"
    return field_problem(answer, 0)


def note_refusal(problem: str, url: str) -> None:
    """Leave the reason for a refusal in this session's folder, where the player reads it.

    MpvSession.refusal_note reads the latest one; refusal_log.read_session_refusals reads the list that
    marks queue entries.
    Called by: answer_for_mpv().
    """
    entry = {"time": time.time(), "reason": problem, "url": url[:300]}
    try:
        save(os.path.join(HERE, "ytdl-refusal.json"), entry)
        log_path = os.path.join(HERE, "ytdl-refusals.jsonl")
        if not os.path.exists(log_path) or os.path.getsize(log_path) < 65536:
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
    except (OSError, TypeError, ValueError) as exc:
        trace("could not record the refusal (%s)" % type(exc).__name__)


def prefetch(url: str) -> int:
    """`--ytm-prefetch LINK`: resolve the link early and keep the answer. Returns the exit code.

    Called by: main().
    """
    try:
        with open(os.path.join(HERE, ARGS_FILE_NAME), encoding="utf-8") as handle:
            opts = json.load(handle)
    except (OSError, ValueError):
        return 3
    if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
        return 3
    path = cache_file(opts, url)
    ttl = keep_ttl(opts)
    kept = load_fresh(path, ttl)
    if kept is not None:
        if answer_problem(kept["text"]) is None:
            return 0
        forget(path)                     # kept, but refused: never used again
    for name in os.listdir(HERE):
        if name.startswith("resolved-") and load_fresh(os.path.join(HERE, name), ttl) is None:
            try:
                os.unlink(os.path.join(HERE, name))
            except OSError as exc:
                trace("could not delete an old look-ahead answer (%s)" % type(exc).__name__)
    code, text, ready = resolve(opts, url)
    if code == 0 and text.strip():
        if answer_problem(text) is not None:
            trace("look-ahead: a refused answer is not kept")
            return 1
        try:
            kept_text = json.dumps(without_cookies(json.loads(text)))
        except (ValueError, TypeError, RecursionError):
            trace("look-ahead: the answer could not be cleaned of cookies, so it is not kept")
            return 1
        save(path, {"created": time.time(), "ready_at": ready, "text": kept_text})
    return code


def answer_for_mpv(argv: list[str]) -> int:
    """The normal call from mpv: print yt-dlp's JSON for one link (or run plain yt-dlp for anything else).

    Called by: main().
    """
    opts, url = split(argv)
    if url is None or opts is None:
        sys.argv[1:1] = EXTRA
        return int(importlib.import_module("yt_dlp").main() or 0)
    try:
        save(os.path.join(HERE, ARGS_FILE_NAME), opts)
    except (OSError, TypeError, ValueError) as exc:
        trace("could not save the options for the look-ahead helper (%s); "
              "the next track is not fetched early" % type(exc).__name__)
    cache_path = cache_file(opts, url)
    entry = load_fresh(cache_path, keep_ttl(opts))
    if entry is not None and answer_problem(entry["text"]) is not None:
        forget(cache_path)               # a kept answer that fails the check is never used
        trace("a kept answer was refused; asking yt-dlp again")
        entry = None
    if entry is not None:
        text, ready = entry["text"], float(entry.get("ready_at") or 0)
    else:
        code, text, ready = resolve(opts, url)
        if code != 0:
            sys.stdout.buffer.write(text.encode("utf-8"))
            return code
    problem = answer_problem(text)
    if problem is not None:
        print("ytdl-launcher: refused a yt-dlp answer that " + problem, file=sys.stderr, flush=True)
        note_refusal(problem, url)
        return 1
    delay = min(ready - time.time(), MAX_WAIT)
    if delay > 0:
        time.sleep(delay)
    sys.stdout.buffer.write(text.encode("utf-8"))
    sys.stdout.flush()
    return 0


def main(argv: list[str]) -> int:
    """Run as mpv's yt-dlp: the look-ahead call, or the normal one. Returns the exit code.

    Called by: the end of this file.
    """
    if len(argv) == 2 and argv[0] == "--ytm-prefetch":
        return prefetch(argv[1])
    return answer_for_mpv(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
