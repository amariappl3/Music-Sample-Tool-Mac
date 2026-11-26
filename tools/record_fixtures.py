#!/usr/bin/env python3
"""Record real YouTube Music answers for the offline tests: tests/fixtures/youtube_live.json (14.2.1).

RUN (in the project's .venv, from the project folder; needs the internet):
    python tools/record_fixtures.py            record, then show what changed
    python tools/record_fixtures.py --check    offline: how old are the recordings?

WHY
    tests/test_14_youtube.py replays these answers through the program and
    checks that today's real answers still read cleanly. YouTube Music
    changes its answers from time to time, so the recordings age: the test
    asks for a refresh (a REFRESH line; a WARN in the stress test) when they
    are missing or older than REFRESH_AFTER_DAYS. Refreshing shows at once
    whether a change on YouTube's side breaks this tool.

WHAT IT DOES
    1. Checks ytmusicapi like the program does (its files cannot be changed
       by another account), then makes an anonymous client: no login, no
       cookies, nothing of yours is sent.
    2. Asks a fixed set of public questions (QUERIES below), then follows
       what they found: the first song, album, artist and playlist, the
       album's own playlist, the song's "up next" list and its lyrics, and
       the charts. About 12 calls, spaced out, so it is a light load.
    3. Shrinks the answers (thumbnails and feedback tokens are dropped: the
       tool never reads them) and writes them atomically to
       tests/fixtures/youtube_live.json (refused if that is a symlink, if
       the result is over 5 MB, or if any answer holds a login or cookie
       field: the file is committed with git, so it must never carry one).
Nothing else is written, and nothing is sent anywhere but YouTube Music.
"""
import argparse
import datetime
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

PROJECT = Path(__file__).resolve().parent.parent
OUT = PROJECT / "tests" / "fixtures" / "youtube_live.json"
REFRESH_AFTER_DAYS = 60
MAX_BYTES = 5 * 1024 * 1024
PAUSE_SECONDS = 1.0                      # between calls: a light, polite load
# The fixed public questions. Everything else is found from their answers.
QUERIES: list[tuple[str, list[str], dict[str, Any]]] = [
           ("search", ["daft punk around the world"], {"filter": "songs"}),
           ("search", ["daft punk"], {"filter": None}),
           ("search", ["daft punk discovery"], {"filter": "albums"}),
           ("get_search_suggestions", ["daft p"], {})]
_DROP_KEYS = {"thumbnails", "thumbnail", "feedbackTokens", "trackingParams"}
# Things that exist only in a signed-in session. The client here is anonymous, so
# finding one means something went wrong (a changed library, a login picked up by
# accident), and the recording is NOT written. Keys are compared in lower case; the
# cookie names are matched exactly, so a song called "Cookie Jar" is no problem.
_SECRET_KEYS = {"cookie", "cookies", "set-cookie", "authorization", "x-goog-authuser", "sapisidhash"}
_SECRET_VALUE_RE = re.compile(r"SAPISID|__Secure-[13]P(?:SID|APISID|SIDTS|SIDCC)|LOGIN_INFO|\bBearer [A-Za-z0-9._~+/=-]{20,}")


def secret_markers(value: Any, depth: int = 0) -> list[str]:
    """The login/cookie markers found anywhere in an answer: key names and cookie names, never values.

    Called by: record(), before anything is written.
    """
    found: list[str] = []
    if depth > 60:
        return found
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in _SECRET_KEYS:
                found.append(f"key {key!r}")
            found += secret_markers(key, depth + 1) + secret_markers(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            found += secret_markers(item, depth + 1)
    elif isinstance(value, str):
        # A Bearer match carries the token itself, so only its kind is reported.
        found += ["a Bearer token" if m.startswith("Bearer") else f"cookie name {m!r}"
                  for m in _SECRET_VALUE_RE.findall(value)]
    return found


def shrink(value: Any, depth: int = 0) -> Any:
    """A copy of an answer without the parts the tool never reads (pictures, tokens)."""
    if depth > 40:
        return None
    if isinstance(value, dict):
        return {k: shrink(v, depth + 1) for k, v in value.items() if k not in _DROP_KEYS}
    if isinstance(value, list):
        return [shrink(v, depth + 1) for v in value[:60]]
    return value


def age_of(path: Path) -> tuple[int, str]:
    """(days since the recordings were made, when) from the file; (-1, "") when there are none."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        when = str(data.get("recorded_at", ""))
        return (datetime.date.today() - datetime.date.fromisoformat(when[:10])).days, when
    except (OSError, ValueError, AttributeError):
        return -1, ""


def first(rows: Any, kind: str) -> dict:
    """The first search row of `kind` ("song", "album", "artist", "playlist"), or {}."""
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("resultType") == kind:
            return row
    return {}


def record() -> int:
    """Ask the questions and write the file. Returns the exit code (0 = written)."""
    sys.path.insert(0, str(PROJECT))
    from ytmusic_cli.constants import _check_libraries_for, YTMusicWrapperError
    try:
        _check_libraries_for("ytmusicapi")          # the same safety check as the program
        import ytmusicapi
    except (YTMusicWrapperError, ImportError) as exc:
        print(f"Cannot use ytmusicapi: {exc}", file=sys.stderr)
        return 1
    client = ytmusicapi.YTMusic()                    # anonymous: no login of yours is used
    calls: dict[str, dict] = {}
    problems: list[str] = []

    def ask(name: str, method: str, args: list, kwargs: dict) -> Any:
        """One call, recorded under `name`; a failure is listed and recording goes on."""
        time.sleep(PAUSE_SECONDS)
        fn: Callable = getattr(client, method)
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - every failure is listed at the end
            problems.append(f"{name}: {type(exc).__name__}: {str(exc)[:120]}")
            return None
        calls[name] = {"method": method, "args": args, "kwargs": kwargs, "result": shrink(result)}
        print(f"  recorded {name}")
        return result

    songs = ask("search_songs", *QUERIES[0])
    mixed = ask("search_everything", *QUERIES[1])
    albums = ask("search_albums", *QUERIES[2])
    ask("suggestions", *QUERIES[3])
    song, album = first(songs, "song"), first(albums, "album") or first(mixed, "album")
    artist, playlist = first(mixed, "artist"), first(mixed, "playlist")
    vid = song.get("videoId")
    if isinstance(vid, str):
        ask("song", "get_song", [vid], {})
        watch = ask("watch", "get_watch_playlist", [], {"videoId": vid})
        lyrics = watch.get("lyrics") if isinstance(watch, dict) else None
        if isinstance(lyrics, str):
            ask("lyrics", "get_lyrics", [lyrics], {})
    if isinstance(album.get("browseId"), str):
        page = ask("album", "get_album", [album["browseId"]], {})
        audio = page.get("audioPlaylistId") if isinstance(page, dict) else None
        if isinstance(audio, str):
            ask("album_playlist", "get_playlist", [audio], {})
    if isinstance(artist.get("browseId"), str):
        ask("artist", "get_artist", [artist["browseId"]], {})
    if isinstance(playlist.get("browseId"), str):
        ask("playlist", "get_playlist", [playlist["browseId"]], {})
    ask("charts", "get_charts", [], {"country": "US"})

    if len(calls) < 6:
        print(f"Only {len(calls)} answers came back; the file was NOT changed.", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        return 1
    body = {"format": 1, "source": "recorded",
            "recorded_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "ytmusicapi": getattr(ytmusicapi, "__version__", "unknown"),
            "refresh_after_days": REFRESH_AFTER_DAYS,
            "about": "Real, anonymous YouTube Music answers, recorded by tools/record_fixtures.py.",
            "calls": calls}
    markers = sorted(set(secret_markers(calls)))
    if markers:
        print("An answer holds login or cookie data (" + ", ".join(markers[:5])
              + "); the file was NOT changed. Nothing of it was printed or saved.", file=sys.stderr)
        return 1
    data = (json.dumps(body, indent=1, ensure_ascii=True) + "\n").encode("utf-8")
    if len(data) > MAX_BYTES:
        print(f"The answers came to {len(data)} bytes (over {MAX_BYTES}); the file was NOT changed.",
              file=sys.stderr)
        return 1
    if OUT.is_symlink():
        print(f"{OUT} is a symlink; refusing to write through it.", file=sys.stderr)
        return 1
    # Atomic: a new file next to it, then renamed over it (never half-written).
    fd, tmp = tempfile.mkstemp(prefix=".youtube_live-", suffix=".json", dir=str(OUT.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, OUT)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    print(f"Wrote {OUT} ({len(calls)} answers, {len(data)} bytes).")
    for line in problems:
        print(f"  not recorded: {line}")
    print("Now run: python tests/test_14_youtube.py   (then commit the file with git)")
    return 0


def main() -> int:
    """--check: report the age; otherwise record."""
    parser = argparse.ArgumentParser(description="Record real YouTube Music answers for the offline tests.")
    parser.add_argument("--check", action="store_true", help="only say how old the recordings are (offline)")
    args = parser.parse_args()
    if args.check:
        days, when = age_of(OUT)
        if days < 0:
            print("No recordings yet: run  python tools/record_fixtures.py  (needs the internet).")
            return 1
        stale = days > REFRESH_AFTER_DAYS
        print(f"Recorded {when} ({days} days ago); "
              + ("please refresh: python tools/record_fixtures.py" if stale else "fresh enough."))
        return 1 if stale else 0
    return record()


if __name__ == "__main__":
    sys.exit(main())
