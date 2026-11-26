"""Offline tests of the code that reads YouTube Music, yt-dlp and AcoustID answers (14.2.1).

Run from the project folder:
    python tests/test_14_youtube.py

Two kinds of recorded answers are replayed, so no internet, account or mpv is
needed:
    tests/fixtures/youtube_recordings.json  hand-written cases in the shapes
        ytmusicapi, yt-dlp and AcoustID return (made-up IDs; gaps, duplicates,
        odd types, hostile text). Fixed: they never need refreshing.
    tests/fixtures/youtube_live.json  real, anonymous answers recorded on your
        computer by   python tools/record_fixtures.py   (needs the internet).
        They age as YouTube Music changes: this file asks for a refresh (a
        "REFRESH" line, a WARN in the stress test) when they are missing or
        older than refresh_after_days (60).

What it checks:
  1. the recordings file: readable, small, well-formed
  2. search: kinds, limits, bad rows dropped, hostile text cleaned, the saved search
  3. songs, albums, artists, playlists, related tracks, lyrics, charts, suggestions
  4. albums with gaps: the album's playlist, strict matching (no guesses),
     other versions, finding one missing track by search
  5. retries: temporary errors are retried, others are not; every error is clean
  6. damaged answers: thousands of altered answers (wrong types, missing or odd
     fields, huge or hostile text) give a result or a clean error, never a crash
  7. tagging: AcoustID answers (and a damaged one), the tag questions, re-tagging
     a real file with ffmpeg (skipped without ffmpeg)
  8. downloading with a stand-in yt-dlp: the file checks, the move into the
     library, already-downloaded tracks, sign-in errors, crashes inside yt-dlp
  9. today's real answers (youtube_live.json) still read cleanly; a refresh
     is asked for when they are missing or old
Each check prints PASS or FAIL; the exit code is the number of failures.
"""
import builtins
import copy
import datetime
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
_home = Path(tempfile.mkdtemp(prefix="t14yt-"))
(_home / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(_home), XDG_RUNTIME_DIR=str(_home / "run"), XDG_CONFIG_HOME=str(_home / "cfg"),
                  XDG_STATE_HOME=str(_home / "state"), YTMUSIC_NO_COOKIE_FALLBACK="1")
os.environ.pop("MPV_YTDL_COOKIES", None)

from ytmusic_cli import download, services, tagging, ytmusic_api  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.storage import LibraryIndex  # noqa: E402
from ytmusic_cli.ui import TerminalUI, set_ui  # noqa: E402

FAILURES = 0
RECORDINGS = PROJECT / "tests" / "fixtures" / "youtube_recordings.json"
_MAX_RECORDINGS_BYTES = 5 * 1024 * 1024


def check(name: str, ok: bool, detail: str = "") -> None:
    """Print one result line and count failures."""
    global FAILURES
    FAILURES += not ok
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


class Quiet(TerminalUI):
    """Collects what the core says instead of printing it."""
    def __init__(self) -> None:
        self.said: list[str] = []

    def say(self, text: str, *, error: bool = False) -> None:
        self.said.append(text)


# ---- 1. the recordings ---------------------------------------------------------------
print("1. the recordings file")
raw = RECORDINGS.read_bytes() if RECORDINGS.is_file() else b""
check("tests/fixtures/youtube_recordings.json is there, and small", 0 < len(raw) <= _MAX_RECORDINGS_BYTES,
      f"{len(raw)} bytes")
DATA = json.loads(raw.decode("utf-8")) if raw else {}
CALLS = DATA.get("calls") if isinstance(DATA, dict) else None
check("it is format 1 with a list of answers", isinstance(DATA, dict) and DATA.get("format") == 1
      and isinstance(CALLS, dict) and len(CALLS) >= 20, str(type(CALLS)))
CALLS = CALLS if isinstance(CALLS, dict) else {}
bad = [name for name, call in CALLS.items()
       if not (isinstance(call, dict) and isinstance(call.get("method"), str) and isinstance(call.get("args"), list)
               and isinstance(call.get("kwargs"), dict) and "result" in call)]
check("every answer names its call (method, args, kwargs) and holds a result", not bad, ", ".join(bad))


def answer(name: str):
    """A deep copy of one recorded result (tests may change it freely)."""
    return copy.deepcopy(CALLS[name]["result"])


# ---- the stand-ins ------------------------------------------------------------------------
LOG: list = []
FAIL_NEXT: dict = {}         # method -> list of exceptions to raise first (retries)
OVERRIDE: dict = {}          # method -> result to return instead of the recording (damage tests)


def _key(method: str, args: list, kwargs: dict) -> str:
    """How a call is matched to a recording: method, arguments, options (limit ignored)."""
    kept = {k: v for k, v in kwargs.items() if k != "limit"}
    return json.dumps([method, list(args), kept], sort_keys=True)


INDEX = {_key(c["method"], c["args"], c["kwargs"]): name for name, c in CALLS.items()}


class ReplayYTMusic:
    """Stands in for ytmusicapi.YTMusic: answers from the recordings, in their order of use."""

    def __init__(self, *args, **kwargs) -> None:
        self.auth = args[0] if args else None

    def _reply(self, method: str, *args, **kwargs):
        LOG.append((method, args, kwargs))
        pending = FAIL_NEXT.get(method)
        if pending:
            raise pending.pop(0)
        if method in OVERRIDE:
            return copy.deepcopy(OVERRIDE[method])
        name = INDEX.get(_key(method, list(args), kwargs))
        if name is None:
            raise LookupError(f"no recording for {method}{args}{kwargs}")
        result = answer(name)
        limit = kwargs.get("limit")
        if isinstance(limit, int) and isinstance(result, list):
            result = result[:limit]
        return result

    def search(self, query, filter=None, scope=None, limit=20, **kw):
        kwargs = {"filter": filter}
        if scope is not None:
            kwargs["scope"] = scope
        return self._reply("search", query, **kwargs, limit=limit)

    def get_search_suggestions(self, query):
        return self._reply("get_search_suggestions", query)

    def get_song(self, video_id):
        return self._reply("get_song", video_id)

    def get_album_browse_id(self, playlist_id):
        return self._reply("get_album_browse_id", playlist_id)

    def get_album(self, browse_id):
        return self._reply("get_album", browse_id)

    def get_artist(self, channel_id):
        return self._reply("get_artist", channel_id)

    def get_playlist(self, playlist_id, limit=100):
        return self._reply("get_playlist", playlist_id, limit=limit)

    def get_watch_playlist(self, videoId=None, playlistId=None, limit=25, **kw):
        kwargs = {k: v for k, v in (("videoId", videoId), ("playlistId", playlistId)) if v is not None}
        return self._reply("get_watch_playlist", **kwargs, limit=limit)

    def get_lyrics(self, browse_id):
        return self._reply("get_lyrics", browse_id)

    def get_charts(self, country="ZZ"):
        return self._reply("get_charts", country=country)


# The client is made exactly as the program makes it, with ytmusicapi swapped
# for the replay, and the pauses between calls set to zero (only here).
ytmusic_api._ytmusicapi_class = lambda: ReplayYTMusic
ytmusic_api._JITTER_RANGE = (0.0, 0.0)
ytmusic_api._BACKOFF_BASE = 0.0
ytmusic_api._BACKOFF_JITTER = (0.0, 0.0)
download._ytdlp_flat_playlist.__globals__["_check_ytdlp_version"] = lambda enforce=False: None
quiet = Quiet()
set_ui(quiet)
LIB = _home / "Music"
yt = ytmusic_api.YouTubeMusic(use_tracker=False, library_root=str(LIB))


def calls_of(method: str) -> int:
    """How many calls the replay got for `method`."""
    return sum(1 for m, _a, _k in LOG if m == method)


def clean_error(fn) -> tuple[bool, str]:
    """(True, message) if fn() raised YTMusicWrapperError; (False, what happened) otherwise."""
    try:
        fn()
    except YTMusicWrapperError as exc:
        return True, str(exc)
    except Exception as exc:  # noqa: BLE001 - the point of the check
        return False, f"{type(exc).__name__}: {exc}"
    return False, "no error"


# ---- 2. search -------------------------------------------------------------------------------
print("2. search")
found = yt.search("daft punk around the world", "songs", limit=10)
check("songs: the malformed-ID row is dropped, the rest kept in order",
      [r.id for r in found] == ["AAAAAAAAAAA", "AAAAAAAAAAB", "AAAAAAAAAAC"], str([r.id for r in found]))
check("... title, artist, album, length and year are read", found[0].title == "Around the World"
      and found[0].artists == ["Daft Punk"] and found[0].album == "Homework" and found[0].duration == "7:09"
      and found[0].year == "1997" and found[0].url == "https://music.youtube.com/watch?v=AAAAAAAAAAA")
hostile = found[2]
check("a hostile title keeps its text but loses escape and direction codes",
      "<b>Bold</b>" in hostile.title and "\x1b" not in hostile.title and "‮" not in hostile.title
      and "\x1b" not in "".join(hostile.artists), repr(hostile.title))
check("--limit is passed on and respected", len(yt.search("daft punk around the world", "songs", limit=1)) == 1
      and LOG[-1][2].get("limit") == 1)
check("nothing found: an empty list", yt.search("zzqxv nothing", "songs") == [])
mixed = yt.search("daft punk", None, limit=20)
check("everything: artist, song, album, video and playlist are kept; other kinds and non-rows dropped",
      [r.type for r in mixed] == ["artist", "song", "album", "video", "playlist"], str([r.type for r in mixed]))
check("... each with its own link", mixed[0].url.endswith("/channel/UCdaftpunk0000000000001")
      and "browse/MPREb_gaps000001" in mixed[2].url and "playlist?list=" in mixed[4].url, str([r.url for r in mixed]))
for label, fn in (("an empty query", lambda: yt.search("  \x1b ", "songs")),
                  ("a limit of 0", lambda: yt.search("daft punk", "songs", limit=0)),
                  ("uploads without a login", lambda: yt.search("daft punk", "uploads"))):
    ok, why = clean_error(fn)
    check(f"{label} is a clean error, nothing sent", ok, why)
before = len(LOG)
again = yt.search_or_reuse("daft punk", None, 20)
check("the same search again reuses the saved one (no call)", len(LOG) == before and len(again) == 5)
check("Last search returns it", (yt.last_search() or types.SimpleNamespace(query="")).query == "daft punk")
ok, why = clean_error(lambda: yt.search_or_reuse("other words", None, 5, from_cache=True))
check("--from-cache with other words is a clean error", ok and "does not match" in why, why)
yt.search_or_reuse("daft punk", None, 20, refresh=True)
check("--refresh searches again", len(LOG) == before + 1)
close = yt.partial_matches("daft punk", None, limit=2)
check("'did you mean': the closest results first, at most the limit", len(close) == 2
      and close[0].title == "Daft Punk", str([r.title for r in close]))
sugg = yt.suggestions("daft p")
check("suggestions: text only, each cut to 200 characters", sugg[:2] == ["daft punk", "daft punk get lucky"]
      and len(sugg) == 3 and len(sugg[2]) <= 200, str([s[:20] for s in sugg]))

# ---- 3. lookups ----------------------------------------------------------------------------------
print("3. songs, albums, artists, playlists, related, lyrics, charts")
song = yt.get_song("https://music.youtube.com/watch?v=AAAAAAAAAAA")
check("get_song: details and the link; no local file yet", song["videoDetails"]["title"] == "Around the World"
      and song["url"].endswith("AAAAAAAAAAA") and "local_path" not in song)
entry = yt.resolve_song_entry("AAAAAAAAAAA")
check("a song not downloaded is queued from YouTube", entry.source == "remote" and entry.title == "Around the World"
      and entry.artist == "Daft Punk")
(LIB / "Daft Punk" / "Homework").mkdir(parents=True, exist_ok=True)
local_song = LIB / "Daft Punk" / "Homework" / "Around the World [AAAAAAAAAAA].m4a"
local_song.write_bytes(b"x")
yt.library.record("AAAAAAAAAAA", local_song, artist="Daft Punk", album="Homework", title="Around the World")
entry = yt.resolve_song_entry("AAAAAAAAAAA")
check("a downloaded song is queued from your file, with no call to YouTube", entry.source == "local"
      and entry.target == str(local_song))
album = yt.get_album("https://music.youtube.com/playlist?list=OLAK5uy_full00000001")
check("an album's OLAK5uy playlist ID is turned into its browse ID first", calls_of("get_album_browse_id") == 1
      and album["url"].endswith("MPREb_full000001"))
check("... every track gets its link, and a downloaded one its file",
      all(t["url"].startswith("https://music.youtube.com/watch?v=") for t in album["tracks"])
      and album["tracks"][0].get("local_path") == str(local_song) and "local_path" not in album["tracks"][1])
artist_page = yt.get_artist("UCdaftpunk0000000000001")
check("get_artist: the page and its link", artist_page["name"] == "Daft Punk"
      and artist_page["url"].endswith("UCdaftpunk0000000000001"))
rows = yt.resolve_playlist("PLmix00000000001")
check("a playlist: only rows with a usable ID, in order", [r[0] for r in rows]
      == ["LLLLLLLLLL1", "LLLLLLLLLL2", "LLLLLLLLLL3"], str([r[0] for r in rows]))
check("... album as a dict, as nothing, or as text; artist only from a proper entry",
      rows[0][4] == "Album A" and rows[1][4] == "" and rows[1][3] == "" and rows[2][3] == ""
      and "\x1b" not in rows[2][2] + rows[2][4], str(rows))
ok, why = clean_error(lambda: yt.get_playlist("PLmix00000000001", limit=0))
check("a playlist limit of 0 is a clean error", ok, why)
related = yt.get_related_tracks("AAAAAAAAAAA")
check("related tracks: the dict rows, each with its link", [t["videoId"] for t in related]
      == ["RRRRRRRRRR1", "RRRRRRRRRR2"] and all("url" in t for t in related))
lyrics = yt.get_lyrics("AAAAAAAAAAA") or ""
check("lyrics: the text, with escape codes removed and every line at most 2,000 characters",
      lyrics.startswith("Around the world") and "\x1b" not in lyrics
      and max(len(line) for line in lyrics.split("\n")) <= 2000)
check("no lyrics: None", yt.get_lyrics("AAAAAAAAAAD") is None)
check("a lyrics ID given as a dict (older ytmusicapi) still works",
      (yt.get_lyrics("AAAAAAAAAAE") or "").startswith("Around the world"))
check("charts: a country code in any case", isinstance(yt.get_charts("us"), dict) and LOG[-1][2] == {"country": "US"})
check("... an escape code in it is removed first ('u\\x1bs' is US)",
      isinstance(yt.get_charts("u\x1bs"), dict) and LOG[-1][2] == {"country": "US"})
for bad_country in ("USA", "1", "", "\x1b\x1b"):
    ok, why = clean_error(lambda c=bad_country: yt.get_charts(c))
    check(f"charts: {bad_country!r} is a clean error", ok, why)

# ---- 4. albums with gaps ----------------------------------------------------------------------
print("4. albums with gaps")
LOG.clear()
full = yt.resolve_album_report("MPREb_full000001")
check("a complete album needs no playlist", full.missing_slots() == [] and len(full.rows) == 3
      and calls_of("get_playlist") == 0 and full.track_count == 3)
LOG.clear()
gaps = yt.resolve_album_report("MPREb_gaps000001")
check("the track count is read from text ('6')", gaps.track_count == 6)
check("rows without an ID are counted; 'isAvailable: false' ones as unavailable", gaps.unavailable_rows == 1)
check("the album's playlist is read once", calls_of("get_playlist") == 1 and "get_playlist" in gaps.playlist_note)
check("strict matching fills the two certain gaps (Aerodynamic, Digital Love)",
      gaps.slots[1] == "PPPPPPPPPP2" and gaps.slots[2] == "PPPPPPPPPP3" and gaps.backfilled == 2, str(gaps.slots))
check("... never guesses: Crescendolls appears twice, Nightvision has no usable ID",
      gaps.slots[4] is None and gaps.slots[5] is None, str(gaps.slots))
check("... the text track number '6' counts", gaps.slot_numbers[5] == 6)
check("other versions: only the usable one, marked explicit",
      gaps.other_versions == [("MPREb_expl000001", "Discovery (Explicit)", "explicit")], str(gaps.other_versions))
filled = yt.fill_from_other_versions(gaps)
check("--album-fill versions fills the last two from the explicit version, by title",
      filled == 2 and gaps.slots[4] == "EEEEEEEEEE5" and gaps.slots[5] == "EEEEEEEEEE6", str(gaps.slots))
check("... and never uses a track twice (Digital Love was already filled)",
      gaps.slots[2] == "PPPPPPPPPP3" and len(set(v for v in gaps.slots if v)) == 6)
nopl = yt.resolve_album_report("MPREb_nopl000001")
check("an album without a playlist says so; artists given as plain text are ignored (no crash)",
      "no audioPlaylistId" in nopl.playlist_note and nopl.album_artist == "" and nopl.slots[1] is None)
LOG.clear()
FAIL_NEXT["get_playlist"] = [ValueError("playlist gone")]
OVERRIDE["get_watch_playlist"] = {"tracks": []}
flat_seen = []


class FlatYDL:
    """Stands in for yt_dlp.YoutubeDL for the flat playlist listing."""
    def __init__(self, opts):
        flat_seen.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        name = INDEX.get(_key("yt_dlp.extract_info", [url], {"download": download}))
        if name is None:
            raise LookupError(url)
        return answer(name)


download._ytdlp_flat_playlist.__globals__["_yt_dlp"] = lambda: types.SimpleNamespace(YoutubeDL=FlatYDL)
third = yt.resolve_album_report("MPREb_gaps000001")
del OVERRIDE["get_watch_playlist"]
check("when get_playlist and get_watch_playlist fail, yt-dlp's listing is the third way",
      "yt-dlp" in third.playlist_note and "get_playlist failed" in third.playlist_note, third.playlist_note)
check("... yt-dlp reads it flat, without downloading, ignoring your yt-dlp config",
      flat_seen and flat_seen[-1].get("extract_flat") and flat_seen[-1].get("skip_download")
      and flat_seen[-1].get("ignoreconfig"))
check("... ' - Topic' is cut from the artist; rows without a usable ID are dropped",
      any(r.get("videoId") == "YYYYYYYYYY2" for r in third.playlist_rows)
      and all(r.get("videoId") != "bad id!" for r in third.playlist_rows))
rows_flat, why_flat = download._ytdlp_flat_playlist("not a valid id!")
check("an invalid playlist ID never reaches yt-dlp", rows_flat == [] and "invalid" in why_flat)
hit, how = yt.find_album_track("Digital Love", "Daft Punk", "Discovery", set())
check("one missing track by search: the same album by the same artist wins",
      hit is not None and hit.id == "SSSSSSSSSS2" and "same album" in how, f"{hit and hit.id} {how}")
hit, how = yt.find_album_track("Digital Love", "Daft Punk", "Discovery", {"SSSSSSSSSS2"})
check("... a track already used is skipped; a live version of the same title is the next best",
      hit is not None and hit.id == "SSSSSSSSSS1", f"{hit and hit.id} {how}")
hit, how = yt.find_album_track("Digital Love", "Daft Punk", "Discovery", {"SSSSSSSSSS1", "SSSSSSSSSS2"})
check("... another artist's song with that title is never taken", hit is None and "none by this artist" in how, how)
hit, how = yt.find_album_track("\x1b  ", "Daft Punk", "Discovery", set())
check("... an empty title is not searched", hit is None and "no title" in how)

# ---- 5. retries and errors --------------------------------------------------------------------
print("5. retries and errors")
LOG.clear()
FAIL_NEXT["get_song"] = [ConnectionError("reset"), TimeoutError("slow")]
check("two temporary errors, then an answer: retried, and the answer is used",
      yt.get_song("AAAAAAAAAAA")["videoDetails"]["videoId"] == "AAAAAAAAAAA" and calls_of("get_song") == 3)
LOG.clear()
FAIL_NEXT["get_song"] = [ConnectionError("down")] * 3
ok, why = clean_error(lambda: yt.get_song("AAAAAAAAAAA"))
check("three temporary errors: a clean error that says so", ok and "after 3 attempts" in why
      and calls_of("get_song") == 3, why)
LOG.clear()
FAIL_NEXT["get_song"] = [KeyError("contents")]
ok, why = clean_error(lambda: yt.get_song("AAAAAAAAAAA"))
check("an error that is not temporary (a changed answer): one try, a clean error", ok and calls_of("get_song") == 1, why)
OVERRIDE["get_song"] = None
ok, why = clean_error(lambda: yt.get_song("AAAAAAAAAAA"))
check("an empty answer is a clean error", ok and "no data" in why, why)
del OVERRIDE["get_song"]
for label, fn in (("a song ID with odd characters", lambda: yt.get_song("../../etc/passwd")),
                  ("an album link to another site", lambda: yt.get_album("https://evil.example/browse/MPREb_x")),
                  ("a 5,000-character playlist ID", lambda: yt.get_playlist("P" * 5000))):
    ok, why = clean_error(fn)
    check(f"{label} is refused before any call", ok, why)

# ---- 6. damaged answers ---------------------------------------------------------------------------
print("6. damaged answers (never a crash)")
rng = random.Random(1422)
ODD = [None, True, 0, -1, 2 ** 70, 3.5, float("nan"), "", "x" * 20000, "<b>\x1b[2J‮", [], {}, [None], {"": None},
       ["text"], {"name": None}, "MPREb_x", [[[[]]]]]


def damage(value, depth: int = 0):
    """A copy of `value` with one random part changed (replaced, removed, or a type swapped)."""
    value = copy.deepcopy(value)
    if depth > 6 or not isinstance(value, (dict, list)) or not value or rng.random() < 0.2:
        return rng.choice(ODD)
    if isinstance(value, dict):
        key = rng.choice(list(value))
        if rng.random() < 0.25:
            del value[key]
        else:
            value[key] = damage(value[key], depth + 1)
        return value
    index = rng.randrange(len(value))
    value[index] = damage(value[index], depth + 1)
    return value


TARGETS = [  # (recording, method replaced, call that reads it)
    ("search_songs", "search", lambda: yt.search("daft punk around the world", "songs", persist=False)),
    ("search_everything", "search", lambda: yt.partial_matches("daft punk", None)),
    ("suggestions", "get_search_suggestions", lambda: yt.suggestions("daft p")),
    ("song", "get_song", lambda: yt.resolve_song_entry("SONGSONG001")),
    ("album_gaps", "get_album", lambda: yt.resolve_album_report("MPREb_gaps000001")),
    ("album_full", "get_album", lambda: yt.get_album("MPREb_full000001")),
    ("album_gaps_playlist", "get_playlist", lambda: yt.resolve_playlist("OLAK5uy_gaps00000001")),
    ("playlist", "get_playlist", lambda: yt.resolve_playlist("PLmix00000000001")),
    ("artist", "get_artist", lambda: yt.get_artist("UCdaftpunk0000000000001")),
    ("watch", "get_watch_playlist", lambda: yt.get_related_tracks("AAAAAAAAAAA")),
    ("watch", "get_watch_playlist", lambda: yt.get_lyrics("AAAAAAAAAAA")),
    ("lyrics", "get_lyrics", lambda: yt.get_lyrics("AAAAAAAAAAA")),
    ("charts", "get_charts", lambda: yt.get_charts("US")),
    ("find_track_search", "search", lambda: yt.find_album_track("Digital Love", "Daft Punk", "Discovery", set())),
    # 14.3.1: the lists the window shows (a pasted link, Open, Browse, charts)
    ("playlist", "get_playlist", lambda: services.open_link(yt, "https://music.youtube.com/playlist?list=PLmix00000000001")),
    ("album_full", "get_album", lambda: services.open_link(yt, "MPREb_full000001")),
    ("song", "get_song", lambda: services.open_link(yt, "https://youtu.be/AAAAAAAAAAA")),
    ("artist", "get_artist", lambda: services.open_link(yt, "https://music.youtube.com/channel/UCdaftpunk0000000000001")),
    ("watch", "get_watch_playlist", lambda: services.lookup_listing(yt, "related", "AAAAAAAAAAA")),
    ("charts", "get_charts", lambda: services.charts_listing(yt, "US")),
]
ROUNDS = 150
crashes: dict[str, list[str]] = {}
for name, method, call in TARGETS:
    for _round in range(ROUNDS):
        OVERRIDE[method] = damage(answer(name)) if _round else rng.choice(ODD)
        try:
            call()
        except YTMusicWrapperError:
            pass
        except Exception as exc:  # noqa: BLE001 - a crash: the point of the check
            crashes.setdefault(f"{name} -> {method}", []).append(f"{type(exc).__name__}: {str(exc)[:80]}")
    del OVERRIDE[method]
total = sum(len(v) for v in crashes.values())
check(f"{len(TARGETS) * ROUNDS} damaged answers: each gives a result or a clean error (no crash)", not crashes,
      f"{total} crashes; " + "; ".join(f"{k}: {sorted(set(v))[:2]}" for k, v in crashes.items()))
FINDINGS = crashes                 # listed in full at the end, to fix one by one

# ---- 7. tagging -------------------------------------------------------------------------------------
print("7. tagging")


class FakeAcoustid:
    """Stands in for the acoustid library: fingerprints nothing, answers from the recordings."""
    API_BASE_URL = "http://api.acoustid.org/v2/"

    class NoBackendError(Exception):
        pass

    class FingerprintGenerationError(Exception):
        pass

    class WebServiceError(Exception):
        pass

    def __init__(self, reply="acoustid_match", fingerprint_error=None, raw=None, use_raw=False):
        """`reply`: a recording's name (or an exception to raise); `raw` with use_raw=True: the answer itself."""
        self.reply, self.fingerprint_error, self.sent = reply, fingerprint_error, []
        self.raw, self.use_raw = raw, use_raw
        self.API_BASE_URL = FakeAcoustid.API_BASE_URL

    def set_base_url(self, url):
        self.API_BASE_URL = url

    def fingerprint_file(self, path):
        if self.fingerprint_error:
            raise self.fingerprint_error
        return 429.0, "AQADtNQYhYkYRcg"

    def lookup(self, key, fingerprint, duration, meta=""):
        self.sent.append((self.API_BASE_URL, key, meta))
        if self.use_raw:
            return copy.deepcopy(self.raw)
        if isinstance(self.reply, Exception):
            raise self.reply
        return answer(self.reply)


def sidecar(fake, key="ABCDEF123456"):
    """Run the AcoustID check with `fake` as the acoustid library."""
    tagging._acoustid = lambda: fake
    tagging._harden_acoustid.cache_clear()
    with open(os.devnull, "w") as devnull, __import__("contextlib").redirect_stderr(devnull):
        return tagging._sidecar_fingerprint_lookup(_home / "song.m4a", key)


fake = FakeAcoustid()
match = sidecar(fake)
check("a confident AcoustID match: artist, album, title and score", match is not None
      and (match["artist"], match["album"], match["title"]) == ("Daft Punk", "Homework", "Around the World")
      and match["score"] == 0.93)
check("... the fingerprint went over HTTPS (the library was switched from http)",
      fake.sent and fake.sent[0][0].startswith("https://"), str(fake.sent))
check("a weak match (score 0.31) is not used", sidecar(FakeAcoustid("acoustid_low")) is None)
check("an error answer is not used", sidecar(FakeAcoustid("acoustid_error")) is None)
check("no Chromaprint program: no check, no crash",
      sidecar(FakeAcoustid(fingerprint_error=FakeAcoustid.NoBackendError())) is None)
check("AcoustID unreachable: no check, no crash",
      sidecar(FakeAcoustid(FakeAcoustid.WebServiceError("down"))) is None)
unsafe = FakeAcoustid()
check("a key with odd characters is never sent", sidecar(unsafe, key="key; rm -rf") is None and not unsafe.sent)


class StuckHttp(FakeAcoustid):
    """A library that cannot be switched to HTTPS."""
    def set_base_url(self, url):
        raise RuntimeError("read-only")


stuck = StuckHttp()
check("a library stuck on plain HTTP sends nothing", sidecar(stuck) is None and not stuck.sent)
tag_crashes = []
for _round in range(300):
    try:
        sidecar(FakeAcoustid(raw=damage(answer(rng.choice(["acoustid_match", "acoustid_other"]))), use_raw=True))
    except Exception as exc:  # noqa: BLE001 - a crash: the point of the check
        tag_crashes.append(f"{type(exc).__name__}: {str(exc)[:60]}")
check("300 damaged AcoustID answers: no crash", not tag_crashes,
      f"{len(tag_crashes)} crashes: {sorted(set(tag_crashes))[:3]}")
FINDINGS["acoustid -> lookup"] = tag_crashes


def answers(*typed):
    """Make input() return `typed` one by one (EOFError after)."""
    queue = list(typed)

    def fake_input(prompt=""):
        if not queue:
            raise EOFError
        return queue.pop(0)
    return fake_input


default = {"artist": "Daft Punk", "album": "Homework", "title": "Around the World", "track_number": 1}
other = {"artist": "Daft Punk", "album": "Musique Vol. 1", "title": "Around The World (Edit)", "track_number": None,
         "score": 0.88}
real_input = builtins.input
with open(os.devnull, "w") as devnull, __import__("contextlib").redirect_stdout(devnull), \
        __import__("contextlib").redirect_stderr(devnull):
    builtins.input = answers("5")
    chose_acoustid = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers("2")
    chose_youtube = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers("3", "-rf Artist", "", "My Title", "7")
    custom = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers("1")
    chose_nothing = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers("4")
    chose_replace = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers()
    on_eof = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers(*["x"] * 20)
    on_junk = tagging._prompt_conflict_resolution_locked(default, other)
    builtins.input = answers("x", "1")
    after_junk = tagging._prompt_conflict_resolution_locked(default, other)
    real_ready = tagging._acoustid_ready
    tagging._acoustid_ready = lambda: (False, "no key")
    try:
        builtins.input = answers("5")  # pyacoustid off: 5 is not an option, so this is junk
        five_hidden = tagging._prompt_redownload_action_locked(local_song, default)
    finally:
        tagging._acoustid_ready = real_ready
    builtins.input = answers("2")
    redo = tagging._prompt_redownload_action_locked(local_song, default)
    builtins.input = answers("")
    redo_empty = tagging._prompt_redownload_action_locked(local_song, default)
    builtins.input = answers("1")
    redo_nothing = tagging._prompt_redownload_action_locked(local_song, default)
builtins.input = real_input
check("tag question: 5 takes AcoustID's tags (keeping your track number)",
      chose_acoustid[0] == "acoustid" and chose_acoustid[1]["album"] == "Musique Vol. 1"
      and chose_acoustid[1]["track_number"] == 1)
check("... 2 re-tags with YouTube's tags; 3 takes typed tags (an empty answer keeps YouTube's)",
      chose_youtube == ("youtube", default) and custom[0] == "custom"
      and custom[1]["album"] == "Homework" and custom[1]["title"] == "My Title"
      and custom[1]["track_number"] == 7)
check("... 1 is do nothing (no tags); 4 is replace (no tags)",
      chose_nothing == ("nothing", None) and chose_replace == ("replace", None)
      and after_junk == ("nothing", None))
check("... no input, or too many wrong answers: the file is left as downloaded", on_eof == ("nothing", None)
      and on_junk == ("nothing", None))
check("already downloaded: 2 is re-tag with YouTube's tags, an empty answer or 1 keeps the file",
      redo == ("youtube", default) and redo_empty == ("nothing", None) and redo_nothing == ("nothing", None))
check("already downloaded, pyacoustid off: 5 is not offered (typed 5 is refused)",
      five_hidden == ("nothing", None))

# Option 1 "do nothing" in the conflict prompt: the whole step writes no tags. Prompt, AcoustID and the
# re-tag are replaced by fakes for this block only.
retag_calls: list[tuple] = []
saved_step = (download._sidecar_verify, download._prompt_conflict_resolution, download._retag_existing)
download._sidecar_verify = lambda path: other
download._retag_existing = lambda *args: (retag_calls.append(args), (True, ""))[1]
fake_task = types.SimpleNamespace(number=1, total=1, url="https://example.invalid/v", video_id="v1")
fake_names = types.SimpleNamespace(artist="Daft Punk", album="Homework", title="Around the World",
                                   track_number=1, track_total=None)
fake_lib = types.SimpleNamespace(record=lambda *args, **kwargs: None)
try:
    download._prompt_conflict_resolution = lambda d, s: ("nothing", None)
    step_nothing = download._check_tags_with_acoustid(fake_task, fake_lib, fake_names,
                                                      Path("song.m4a"), mode="ask")
    calls_after_nothing = len(retag_calls)
    download._prompt_conflict_resolution = lambda d, s: ("replace", None)
    step_replace = download._check_tags_with_acoustid(fake_task, fake_lib, fake_names,
                                                      Path("song.m4a"), mode="ask")
    calls_after_replace = len(retag_calls)
    download._prompt_conflict_resolution = lambda d, s: ("youtube", dict(default))
    download._check_tags_with_acoustid(fake_task, fake_lib, fake_names, Path("song.m4a"), mode="ask")
    calls_after_retag = len(retag_calls)
finally:
    download._sidecar_verify, download._prompt_conflict_resolution, download._retag_existing = saved_step
check("conflict step, option 1: no result, no tags written",
      step_nothing is None and calls_after_nothing == 0,
      f"result={step_nothing!r}, re-tags={calls_after_nothing}")
check("conflict step, option 4: asks for the download again, no tags written",
      step_replace == download._DOWNLOAD_AGAIN and calls_after_replace == 0,
      f"result={step_replace!r}, re-tags={calls_after_replace}")
check("conflict step, option 2 still re-tags once", calls_after_retag == 1, f"re-tags={calls_after_retag}")
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def make_audio(path: Path, seconds: int = 1) -> bool:
    """A real, short m4a file (a tone), made with ffmpeg. False without ffmpeg."""
    if not FFMPEG:
        return False
    done = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                           f"sine=frequency=440:duration={seconds}", "-c:a", "aac", str(path)],
                          capture_output=True, timeout=60)
    return done.returncode == 0 and path.is_file()


def tags_of(path: Path) -> dict:
    """The tags of a file, read with ffprobe ({} without it)."""
    if not FFPROBE:
        return {}
    done = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
                          capture_output=True, text=True, timeout=60)
    return {k.lower(): v for k, v in (json.loads(done.stdout or "{}").get("format", {}).get("tags", {}) or {}).items()}


tone = _home / "tone.m4a"
if make_audio(tone):
    ok, msg = tagging._retag_existing(tone, "-rf Artist\n", "Album \x1b[31m", "Title", 3, 12)
    tags = tags_of(tone)
    check("re-tagging a real file with ffmpeg works, in place", ok and tone.is_file(), msg)
    check("... a tag cannot start with '-' and has no control codes",
          tags.get("artist", "").startswith("_rf Artist") and "\x1b" not in tags.get("album", ""), str(tags))
    check("... the track is written as 3/12", tags.get("track") == "3/12", str(tags))
    check("... no temporary file is left", not list(_home.glob("*.retag.*")))
    junk = _home / "not-audio.m4a"
    junk.write_bytes(b"this is not audio")
    ok, msg = tagging._retag_existing(junk, "A", "B", "C", None, None)
    check("a file ffmpeg cannot read: a clean failure, the file kept, no temporary file left",
          not ok and "retag failed" in msg and junk.read_bytes() == b"this is not audio"
          and not list(_home.glob("*.retag.*")), msg)
    trap = _home / "trap.m4a"
    shutil.copy(tone, trap)
    (_home / "trap.retag.m4a").symlink_to(_home / "elsewhere.m4a")
    ok_err, why = clean_error(lambda: tagging._retag_existing(trap, "A", "B", "C", None, None))
    check("a temporary-file name that is a symlink is refused (nothing written through it)",
          ok_err and not (_home / "elsewhere.m4a").exists(), why)
else:
    print("  SKIP  re-tagging a real file: ffmpeg is not installed here")

# Every format, through the real yt-dlp and ffmpeg with the program's own
# download settings (download._download_once). The "download" is a local
# tone: yt-dlp is allowed file:// URLs for this check only.
try:
    import yt_dlp as real_ytdlp         # the real module (the tests above use stand-ins)
except ImportError:
    real_ytdlp = None
if FFMPEG and FFPROBE and tone.is_file() and real_ytdlp is not None:
    class _LocalFiles:
        """yt_dlp, with file:// URLs allowed (only here): everything else is the real module."""
        def __getattr__(self, name):
            return getattr(real_ytdlp, name)

        @staticmethod
        def YoutubeDL(opts):  # noqa: N802 - yt-dlp's own name
            return real_ytdlp.YoutubeDL({**opts, "enable_file_urls": True})

    saved_globals = {name: download._download_once.__globals__[name] for name in ("_yt_dlp", "_check_ytdlp_version")}
    download._download_once.__globals__["_yt_dlp"] = lambda: _LocalFiles()
    download._postprocessor_classes.cache_clear()
    download._download_once.__globals__["_check_ytdlp_version"] = lambda enforce=False: None
    try:
        for fmt, suffix in (("m4a", ".m4a"), ("mp3", ".mp3"), ("opus", ".opus"), ("flac", ".flac"),
                            ("wav", ".wav")):
            staging = _home / f"stage-{fmt}"
            staging.mkdir()
            ok, path, msg, _info = download._download_once(tone.as_uri(), staging, fmt, artist="Art Ä",
                                                           album="Alb", title="Tit", track_number=2, track_total=9)
            kept = sorted(p.name for p in staging.iterdir())
            check(f"--format {fmt}: a real {suffix} file, alone in the staging folder (no left-overs)",
                  ok and path.suffix == suffix and path.is_file() and kept == [path.name], f"{msg} {kept}")
            if fmt != "opus":          # opus keeps its tags in the stream, not where ffprobe's format looks
                tags = tags_of(path)
                check(f"... its tags are written ({fmt})", tags.get("artist") == "Art Ä"
                      and tags.get("title") == "Tit", str(tags))
            if ok and fmt in ("flac", "wav"):
                done_ok, done_msg = tagging._retag_existing(path, "New", "Alb", "Tit", 1, 2)
                check(f"... and re-tagging a {fmt} file works", done_ok and tags_of(path).get("artist") == "New",
                      done_msg)
        # 14.3.2: --quality, checked in the files themselves (what ffprobe reads from the audio stream).
        def stream_of(path: Path) -> dict:
            """The first audio stream's codec, sample format, bits, bitrate, rate and channels (ffprobe)."""
            done = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "a:0", "-show_entries",
                                   "stream=codec_name,sample_fmt,bits_per_raw_sample,bits_per_sample,bit_rate,"
                                   "sample_rate,channels:format=bit_rate", "-of", "json", str(path)],
                                  capture_output=True, text=True, timeout=60)
            found = json.loads(done.stdout or "{}")
            stream = dict((found.get("streams") or [{}])[0])
            stream["format_bit_rate"] = (found.get("format") or {}).get("bit_rate")
            return stream

        def near(rate: object, kbps: int, low: float = 0.7) -> bool:
            """A lossy encoder's bitrate: within 30% of the target (a 2-second tone).

            Opus is variable-bitrate by default: on simple sound it uses well under its
            target (newer libopus more so), so for opus only the upper bound is tight
            (low=0.5); the 48k/128k comparison below proves the bitrate is applied.
            """
            return rate is not None and low * kbps * 1000 <= int(rate) <= 1.3 * kbps * 1000

        for fmt, quality, wanted in (("mp3", "128k", {"bit_rate": "128000"}), ("mp3", "320k", {"bit_rate": "320000"}),
                                     ("mp3", "64k", {"bit_rate": "64000"}),
                                     ("flac", "16bit", {"sample_fmt": "s16"}),
                                     ("flac", "24bit", {"sample_fmt": "s32", "bits_per_raw_sample": "24"}),
                                     ("wav", "16bit", {"codec_name": "pcm_s16le"}),
                                     ("wav", "24bit", {"codec_name": "pcm_s24le"})):
            staging = _home / f"stage-{fmt}-{quality}"
            staging.mkdir()
            ok, path, msg, _info = download._download_once(tone.as_uri(), staging, fmt, audio_quality=quality,
                                                           title="Tit")
            stream = stream_of(path) if ok else {}
            good = ok and all(stream.get(k) == v for k, v in wanted.items())
            check(f"--format {fmt} --quality {quality}: the file really is {quality}", good, f"{msg} {stream}")
        # 14.4.1: m4a and opus bitrates, also when YouTube's stream already IS that codec (the tone is
        # AAC: yt-dlp alone would copy it as it is and ignore the bitrate). The tool re-encodes itself.
        # Stereo noise (a pure tone needs so few bits that an encoder undershoots a high target).
        rich = _home / "rich.m4a"
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:duration=3:amplitude=0.3", "-ac", "2", "-c:a", "aac", "-b:a", "128k",
                        str(rich)], capture_output=True, timeout=60)
        opus_tone = _home / "rich.webm"
        subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-i", str(rich), "-c:a", "libopus", "-b:a", "160k",
                        str(opus_tone)], capture_output=True, timeout=60)
        own_rates: dict = {}
        for source, fmt, quality, kbps in ((rich, "m4a", "64k", 64), (rich, "m4a", "256k", 256),
                                           (opus_tone, "opus", "48k", 48), (opus_tone, "opus", "128k", 128),
                                           (rich, "opus", "32k", 32)):
            staging = _home / f"stage-own-{fmt}-{quality}-{source.suffix[1:]}"
            staging.mkdir()
            ok, path, msg, _info = download._download_once(source.as_uri(), staging, fmt, audio_quality=quality,
                                                           artist="Art Ä", title="Tit")
            stream = stream_of(path) if ok else {}
            kept = sorted(p.name for p in staging.iterdir())
            measured = stream.get("bit_rate") or stream.get("format_bit_rate")
            own_rates[(fmt, quality, source.suffix)] = int(measured) if measured else 0
            check(f"--format {fmt} --quality {quality} from a {source.suffix} stream: really about {quality}, "
                  "alone in the staging folder",
                  ok and path.suffix == f".{fmt}" and near(measured, kbps, 0.5 if fmt == "opus" else 0.7)
                  and kept == [path.name], f"{msg} {stream} {kept}")
            if ok and fmt == "m4a":
                check(f"... its tags survive the re-encode ({quality})", tags_of(path).get("artist") == "Art Ä",
                      str(tags_of(path)))
        low_opus, high_opus = own_rates.get(("opus", "48k", ".webm"), 0), own_rates.get(("opus", "128k", ".webm"), 0)
        check("... an Opus stream re-encoded at 48k and at 128k really differs (not copied as it is)",
              low_opus > 0 and high_opus > 1.4 * low_opus, f"48k: {low_opus}, 128k: {high_opus}")
        junk_dir = _home / "stage-junk"
        junk_dir.mkdir()
        junk = junk_dir / "junk [AAAAAAAAAAA].webm"
        junk.write_bytes(b"not audio at all")
        ok_err, why = clean_error(lambda: download._reencode(junk, "opus", ("-c:a", "libopus", "-b:a", "96k")))
        check("a re-encode ffmpeg cannot do: a clean error naming it, nothing left but the source",
              ok_err and "encoding to opus failed" in why
              and sorted(p.name for p in junk_dir.iterdir()) == [junk.name], why)
        (junk_dir / "junk [AAAAAAAAAAA].encoding.opus").symlink_to(_home / "elsewhere.opus")
        ok_err, why = clean_error(lambda: download._reencode(junk, "opus", ("-c:a", "libopus")))
        check("... a temporary-file name that is a symlink is refused (nothing written through it)",
              ok_err and not (_home / "elsewhere.opus").exists(), why)
        staging = _home / "stage-m4a-auto"
        staging.mkdir()
        ok, path, msg, _info = download._download_once(tone.as_uri(), staging, "m4a", audio_quality="auto")
        check("m4a at auto: YouTube's own AAC stream is kept as it is (no re-encode)",
              ok and stream_of(path).get("codec_name") == "aac", msg)
        for fmt, rate, hz in (("wav", "44.1k", "44100"), ("mp3", "44.1k", "44100"), ("m4a", "44.1k", "44100"),
                              ("flac", "48k", "48000")):
            staging = _home / f"stage-rate-{fmt}-{rate}"
            staging.mkdir()
            quality = "auto" if fmt == "m4a" else {"wav": "16bit", "mp3": "192k", "flac": "16bit"}[fmt]
            ok, path, msg, _info = download._download_once(tone.as_uri(), staging, fmt, audio_quality=quality,
                                                           sample_rate=rate)
            stream = stream_of(path) if ok else {}
            check(f"--format {fmt} --sample-rate {rate}: the file is {hz} Hz", ok and stream.get("sample_rate") == hz,
                  f"{msg} {stream}")
        # 14.4.2: the lower sample rates and mono, in the files themselves; m4a and opus at
        # "auto" quality still re-encode (yt-dlp would copy the stream and ignore them).
        for fmt, quality, rate, hz, channels, count in (
                ("mp3", "64k", "16k", "16000", "mono", 1), ("mp3", "160k", "22.05k", "22050", "stereo", 2),
                ("m4a", "auto", "22.05k", "22050", "mono", 1), ("m4a", "96k", "16k", "16000", "mono", 1),
                ("flac", "16bit", "32k", "32000", "mono", 1), ("wav", "16bit", "16k", "16000", "stereo", 2),
                ("opus", "auto", "auto", "48000", "mono", 1), ("opus", "32k", "auto", "48000", "mono", 1)):
            staging = _home / f"stage-shape-{fmt}-{quality}-{rate}-{channels}"
            staging.mkdir()
            ok, path, msg, _info = download._download_once(tone.as_uri(), staging, fmt, audio_quality=quality,
                                                           sample_rate=rate, channels=channels)
            stream = stream_of(path) if ok else {}
            kept = sorted(p.name for p in staging.iterdir())
            check(f"--format {fmt} --quality {quality} --sample-rate {rate} --channels {channels}: "
                  f"{hz} Hz, {count} channel(s), alone in the staging folder",
                  ok and stream.get("sample_rate") == hz and stream.get("channels") == count
                  and kept == [path.name], f"{msg} {stream} {kept}")
        stereo, mono = (next((_home / f"stage-shape-{n}").iterdir()).stat().st_size
                        for n in ("wav-16bit-16k-stereo", "flac-16bit-32k-mono"))
        check("... a mono 32k flac is smaller than a stereo 16k wav", 0 < mono < stereo, f"{mono} {stereo}")
        ok, _path, msg, _info = download._download_once(tone.as_uri(), _home / "stage-shape-refused", "mp3",
                                                        audio_quality="320k", sample_rate="16k")
        check("mp3 320k at 16k is refused with the limit, before anything is downloaded",
              not ok and "160k" in str(msg) and not any((_home / "stage-shape-refused").glob("*")), str(msg))
        small, big = (_home / "stage-mp3-128k").iterdir(), (_home / "stage-mp3-320k").iterdir()
        check("... and 320k mp3 is bigger than 128k mp3",
              next(small).stat().st_size < next(big).stat().st_size)
    finally:
        download._download_once.__globals__.update(saved_globals)
        download._postprocessor_classes.cache_clear()     # built from the real yt-dlp: rebuilt for the stand-ins
else:
    print("  SKIP  real format conversions: ffmpeg, ffprobe or yt-dlp is not installed here")

# ---- 8. downloading ------------------------------------------------------------------------------
print("8. downloading (a stand-in yt-dlp)")
SCENARIO: dict = {}


class FakePP:
    """Stands in for yt_dlp.postprocessor.PostProcessor."""
    def __init__(self, downloader=None):
        self._downloader = downloader


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL: runs our pre-process steps, then 'downloads' per SCENARIO."""
    def __init__(self, opts):
        self.opts, self.pps = opts, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def add_post_processor(self, pp, when="post_process"):
        self.pps.append(pp)

    def prepare_filename(self, info):
        return self.opts["outtmpl"].replace("%(title).150B", info["title"]).replace(
            "%(id)s", info["id"]).replace("%(ext)s", info["ext"])

    def extract_info(self, url, download=True):
        mode = SCENARIO.get("mode", "ok")
        if mode == "signin":
            raise Exception("ERROR: [youtube] AAAAAAAAAAA: Sign in to confirm your age. This video may be "
                            "inappropriate for some users.")
        if mode == "crash":
            raise KeyError("formats")
        if mode == "noinfo":
            return None
        info = answer("ytdlp_info")
        info["id"] = url.rsplit("=", 1)[-1]            # each track its own ID (and so its own file name)
        info["title"] = SCENARIO.get("title", info["title"])
        for pp in self.pps:
            _files, info = pp.run(info)
        SCENARIO["meta"] = {k: v for k, v in info.items() if k.startswith("meta_")}
        outdir = Path(self.opts["outtmpl"]).parent
        name = Path(self.prepare_filename(info)).with_suffix(".m4a").name
        produced = outdir / name
        if mode in ("ok", "prepare_only"):
            if not make_audio(produced):
                produced.write_bytes(b"audio")
        elif mode == "exe":
            produced = outdir / f"x [{info['id']}].exe"
            produced.write_bytes(b"MZ")
        elif mode == "outside":
            elsewhere = _home / "outside.m4a"
            elsewhere.write_bytes(b"audio")
            produced = outdir / name
            produced.symlink_to(elsewhere)
        if mode in ("ok", "exe", "outside"):
            info["requested_downloads"] = [{"filepath": str(produced)}]
        return info


FAKE_YT_DLP = types.SimpleNamespace(YoutubeDL=FakeYDL, postprocessor=types.SimpleNamespace(PostProcessor=FakePP))
download._yt_dlp = lambda: FAKE_YT_DLP
download._check_ytdlp_version = lambda enforce=False: None
staging = _home / "staging"
staging.mkdir()
URL = "https://music.youtube.com/watch?v=AAAAAAAAAAA"


def once(**kw):
    """Run _download_once in a fresh staging folder; returns (ok, path, message)."""
    for leftover in staging.iterdir():
        leftover.unlink()
    ok, path, msg, _info = download._download_once(URL, staging, "m4a", artist="Daft Punk", album="Homework",
                                                   title="Around the World", track_number=1, track_total=7, **kw)
    return ok, path, str(msg)


SCENARIO.update(mode="ok", title="Around the World")
ok, path, msg = once()
check("a download: the reported file, an audio file inside the staging folder", ok and path.is_file()
      and path.parent == staging and path.suffix == ".m4a", msg)
check("... our own tags (artist, album, title, track 1/7) are handed to yt-dlp",
      SCENARIO["meta"] == {"meta_artist": "Daft Punk", "meta_album": "Homework", "meta_title": "Around the World",
                           "meta_track": "1/7"}, str(SCENARIO["meta"]))
SCENARIO.update(mode="ok", title="A/B: C*D?")
ok, path, msg = once()
check("... a title with / : * ? cannot make a path (made safe before the file is named)",
      ok and path.parent == staging and "/" not in path.name.replace(str(staging), ""), path.name)
SCENARIO.update(mode="prepare_only", title="Around the World")
ok, path, msg = once()
check("yt-dlp does not report the file: it is found by its expected name", ok and path.is_file(), msg)
for mode, wanted in (("nofile", "produced no file"), ("exe", "unexpected extension"),
                     ("outside", "outside the staging folder"), ("noinfo", "no info"),
                     ("signin", "Sign in to confirm your age"), ("crash", "KeyError")):
    SCENARIO.update(mode=mode)
    ok, path, msg = once()
    check(f"{mode}: refused or failed, with the reason ({wanted})", not ok and wanted in msg, msg)
check("... and the file outside was not touched", (_home / "outside.m4a").read_bytes() == b"audio")
lib = LibraryIndex(LIB)
task = download.TrackTask(video_id="AAAAAAAAAAB", url="https://music.youtube.com/watch?v=AAAAAAAAAAB",
                          title="Around the World (Radio Edit)", artist="../../Daft Punk", album="Homework/..",
                          track_number=2, track_total=7, library_root=str(LIB))
SCENARIO.update(mode="ok", title="Around the World (Radio Edit)")
url, ok, msg, question = download._download_track_safely(task, lib, staging, mode="yes")
moved = Path(msg)
check("_download_track: the file is moved into the library and recorded", ok and moved.is_file()
      and lib.lookup("AAAAAAAAAAB") == moved, msg)
check("... a hostile artist or album name cannot lead outside the library",
      LIB.resolve() in moved.resolve().parents, str(moved))
url, ok, msg, question = download._download_track_safely(task, lib, staging, mode="park")
check("downloaded already, in the background: a question waits (nothing changed)",
      ok and question is not None and question.kind == "exists" and moved.is_file())
url, ok, msg, question = download._download_track_safely(task, lib, staging, mode="yes")
check("... with --yes: kept as it is", ok and msg.startswith("skipped") and moved.is_file())
url, ok, msg, question = download._download_track_safely(task, lib, staging, mode="park", answer="replace")
check("... answered 'replace': the new file is in place, and no backup is left behind",
      ok and Path(msg).is_file() and not list(moved.parent.glob(".*.old")), msg)
if FFMPEG:
    url, ok, msg, question = download._download_track_safely(task, lib, staging, mode="park", answer="retag")
    check("... answered 're-tag': re-tagged in place", ok and msg.startswith("retagged"), msg)
SCENARIO.update(mode="signin")
signin_task = download.TrackTask(video_id="AAAAAAAAAAE", url="https://music.youtube.com/watch?v=AAAAAAAAAAE",
                                 title="Revolution 909", library_root=str(LIB))
os.environ.pop("YTMUSIC_NO_COOKIE_FALLBACK", None)
url, ok, msg, question = download._download_track_safely(signin_task, lib, staging, mode="park")
check("a sign-in error in the background: a 'login' question waits (no login used unasked)",
      not ok and question is not None and question.kind == "login", msg)
os.environ["YTMUSIC_NO_COOKIE_FALLBACK"] = "1"
url, ok, msg, question = download._download_track_safely(signin_task, lib, staging, mode="park", answer="nologin")
check("... answered 'no login': not downloaded, and said so", not ok and "chose not to use a login" in msg)
SCENARIO.update(mode="crash")
url, ok, msg, question = download._download_track_safely(signin_task, lib, staging, mode="yes")
check("a crash inside yt-dlp: a failed track, marked unrecognised (update yt-dlp)",
      not ok and "unrecognised" in msg and "KeyError" in msg, msg)
SCENARIO.update(mode="ok", title="Track")
tracks = [(f"DDDDDDDDDD{i}", f"https://music.youtube.com/watch?v=DDDDDDDDDD{i}", f"Track {i}") for i in range(4)]
with open(os.devnull, "w") as devnull, __import__("contextlib").redirect_stderr(devnull):
    results = download.download_tracks(tracks, LIB, "m4a", parallel=3, assume_yes=True, library=lib,
                                       show_progress=False)
check("--wait --parallel 3: one result per track, in order", [r[0] for r in results] == [t[1] for t in tracks]
      and all(r[1] for r in results), str(results[:1]))
check("... and its staging folder (.yt-staging-*) is removed afterwards", not list(LIB.glob(".yt-staging-*")))

# ---- 10. lists for the window (14.3.1) ------------------------------------------------------------
print("10. links, lookups and charts as lists (14.3.1)")
for text, is_one in (("https://music.youtube.com/playlist?list=PLmix00000000001", True), ("MPREb_full000001", True),
                     ("https://youtu.be/AAAAAAAAAAA", True), ("daft punk", False), ("one more time", False),
                     ("https://evil.example/watch?v=AAAAAAAAAAA", False), ("javascript:alert(1)", False),
                     ("https://music.youtube.com.evil.example/playlist?list=PLx", False)):
    check(f"is_link({text!r}) is {is_one}", services.is_link(text) is is_one)
pl = services.open_link(yt, "https://music.youtube.com/playlist?list=PLmix00000000001")
check("a playlist link lists its tracks, can be added or downloaded whole, and counts the unplayable ones",
      pl.kind == "playlist" and pl.whole_kind == "playlist" and "list=PLmix00000000001" in pl.target
      and len(pl.results) >= 2 and pl.unavailable >= 1 and all(r.id and r.type in ("song", "video") for r in pl.results),
      f"{pl.kind} {len(pl.results)} {pl.unavailable}")
al = services.open_link(yt, "MPREb_full000001")
check("an album lists its tracks as songs, with the album's name and artists filled in",
      al.kind == "album" and al.whole_kind == "album" and al.title == "Homework"
      and all(r.type == "song" and r.album == "Homework" and r.artists for r in al.results), str(al.subtitle))
check("an album's playlist form (OLAK5uy_) opens the same album",
      services.open_link(yt, "OLAK5uy_full00000001").target == al.target)
song = services.open_link(yt, "https://youtu.be/AAAAAAAAAAA")
check("a song link gives that one song (not whole: Add all is for albums and playlists)",
      song.kind == "song" and [r.id for r in song.results] == ["AAAAAAAAAAA"] and not song.whole_kind)
art = services.open_link(yt, "https://music.youtube.com/channel/UCdaftpunk0000000000001")
check("an artist link gives the artist's page as rows", art.kind == "artist" and art.title == "Daft Punk"
      and art.results and not art.whole_kind)
for bad in ("https://evil.example/playlist?list=PLx", "", "../../etc/passwd"):
    ok_err, why = clean_error(lambda b=bad: services.open_link(yt, b))
    check(f"open_link refuses {bad!r} with a clean message", ok_err, why)
ok_err, why = clean_error(lambda: services.lookup_listing(yt, "album", "https://youtu.be/AAAAAAAAAAA"))
check("Look up 'album' on a song link says what the link really is", ok_err and "link to a song" in why, why)
ok_err, why = clean_error(lambda: services.lookup_listing(yt, "lyrics", "AAAAAAAAAAA"))
check("lyrics are not a list (they stay text)", ok_err, why)
rel = services.lookup_listing(yt, "related", "AAAAAAAAAAA")
check("related tracks are rows", rel.kind == "related" and rel.results and all(r.id for r in rel.results))
ch = services.charts_listing(yt, "us")
check("charts are rows; the country is written in capitals", ch.title == "Charts: US" and ch.results)
hostile = next((r for r in pl.results if "<b>" in r.title), None)
check("a title with HTML or terminal codes is kept as text, codes removed",
      hostile is not None and "\x1b" not in hostile.title, repr(hostile.title if hostile else None))

# ---- 9. real answers -------------------------------------------------------------------------------
print("9. real YouTube Music answers (tests/fixtures/youtube_live.json)")
LIVE_FILE = PROJECT / "tests" / "fixtures" / "youtube_live.json"
live_raw = LIVE_FILE.read_bytes() if LIVE_FILE.is_file() and not LIVE_FILE.is_symlink() else b""
try:
    LIVE = json.loads(live_raw.decode("utf-8")) if 0 < len(live_raw) <= _MAX_RECORDINGS_BYTES else {}
except (ValueError, UnicodeDecodeError):
    LIVE = {}
live_calls = LIVE.get("calls") if isinstance(LIVE, dict) and isinstance(LIVE.get("calls"), dict) else {}
try:
    recorded_on = datetime.date.fromisoformat(str(LIVE.get("recorded_at", ""))[:10])
    age = (datetime.date.today() - recorded_on).days
except ValueError:
    age = -1
keep_days = LIVE.get("refresh_after_days") if isinstance(LIVE.get("refresh_after_days"), int) else 60
if not live_calls:
    # One line the stress test turns into a WARN: please record. Not a failure.
    print("  REFRESH  no real YouTube Music answers are recorded yet. Run once: "
          "python tools/record_fixtures.py (needs the internet), then commit tests/fixtures/youtube_live.json")
else:
    if age < 0 or age > keep_days:
        print(f"  REFRESH  the real YouTube Music answers are {age if age >= 0 else 'of unknown'} days old "
              f"(refresh after {keep_days}). Run: python tools/record_fixtures.py (needs the internet)")
    else:
        print(f"  (recorded {age} days ago with ytmusicapi {LIVE.get('ytmusicapi')}; refresh after {keep_days})")

    def live(name: str):
        """A deep copy of one real answer (None when it was not recorded)."""
        call = live_calls.get(name)
        return copy.deepcopy(call["result"]) if isinstance(call, dict) and "result" in call else None

    def first_row(rows, kind):
        """The first search row of `kind`, or {}."""
        return next((r for r in rows or [] if isinstance(r, dict) and r.get("resultType") == kind), {})

    def through(method: str, value, call):
        """Run `call` with `value` as the answer to `method`; (result, problem text or "")."""
        OVERRIDE[method] = value
        try:
            return call(), ""
        except YTMusicWrapperError as exc:
            return None, str(exc)
        except Exception as exc:  # noqa: BLE001 - a crash on a real answer: the point of the check
            return None, f"CRASH {type(exc).__name__}: {exc}"
        finally:
            OVERRIDE.pop(method, None)

    for name, query, kind in (("search_songs", "daft punk around the world", "songs"),
                              ("search_everything", "daft punk", None), ("search_albums", "daft punk discovery", "albums")):
        if live(name) is None:
            continue
        got, problem = through("search", live(name), lambda q=query, k=kind: yt.search(q, k, limit=20, persist=False))
        check(f"real {name}: read, with valid IDs and titles",
              not problem and got and all(r.id and r.title for r in got), problem or f"{len(got or [])} results")
    if live("suggestions") is not None:
        got, problem = through("get_search_suggestions", live("suggestions"), lambda: yt.suggestions("daft p"))
        check("real suggestions: read", not problem and isinstance(got, list), problem)
    song_row = first_row(live("search_songs"), "song")
    if live("song") is not None and song_row.get("videoId"):
        got, problem = through("get_song", live("song"), lambda: yt.resolve_song_entry(song_row["videoId"]))
        check("real song page: read (title and artist)", not problem and got is not None and got.title, problem)
    if live("watch") is not None and song_row.get("videoId"):
        got, problem = through("get_watch_playlist", live("watch"), lambda: yt.get_related_tracks(song_row["videoId"]))
        check("real 'up next' list: read", not problem and isinstance(got, list), problem)
        if live("lyrics") is not None:
            OVERRIDE["get_lyrics"] = live("lyrics")
            got, problem = through("get_watch_playlist", live("watch"), lambda: yt.get_lyrics(song_row["videoId"]))
            OVERRIDE.pop("get_lyrics", None)
            check("real lyrics: read", not problem and (got is None or isinstance(got, str)), problem)
    album_call = live_calls.get("album") if isinstance(live_calls.get("album"), dict) else {}
    if album_call.get("args"):
        if live("album_playlist") is not None:
            OVERRIDE["get_playlist"] = live("album_playlist")
        got, problem = through("get_album", live("album"), lambda: yt.resolve_album_report(album_call["args"][0]))
        OVERRIDE.pop("get_playlist", None)
        check("real album page: read, with its tracks", not problem and got is not None and len(got.slots) > 0,
              problem or (got and got.playlist_note))
    artist_call = live_calls.get("artist") if isinstance(live_calls.get("artist"), dict) else {}
    if artist_call.get("args"):
        got, problem = through("get_artist", live("artist"), lambda: yt.get_artist(artist_call["args"][0]))
        check("real artist page: read", not problem and isinstance(got, dict), problem)
    playlist_call = live_calls.get("playlist") if isinstance(live_calls.get("playlist"), dict) else {}
    if playlist_call.get("args"):
        got, problem = through("get_playlist", live("playlist"), lambda: yt.resolve_playlist(playlist_call["args"][0]))
        check("real playlist: read, with its tracks", not problem and isinstance(got, list), problem)
    if live("charts") is not None:
        got, problem = through("get_charts", live("charts"), lambda: yt.get_charts("US"))
        check("real charts: read", not problem and isinstance(got, dict), problem)
        got, problem = through("get_charts", live("charts"), lambda: services.charts_listing(yt, "US"))
        check("real charts as rows (14.3.1): chart playlists open as playlists, album IDs as albums",
              not problem and got.results and all(r.id for r in got.results)
              and all(r.type != "artist" or r.id.startswith("UC") for r in got.results), problem)
    if album_call.get("args"):
        got, problem = through("get_album", live("album"), lambda: services.open_link(yt, album_call["args"][0]))
        check("real album as rows (14.3.1)", not problem and got.kind == "album" and got.results
              and all(r.type == "song" for r in got.results), problem)
    if playlist_call.get("args"):
        got, problem = through("get_playlist", live("playlist"),
                               lambda: services.open_link(yt, "https://music.youtube.com/playlist?list="
                                                          + playlist_call["args"][0].removeprefix("VL")))
        check("real playlist as rows (14.3.1)", not problem and got.kind == "playlist" and got.results, problem)

if any(FINDINGS.values()):
    print("\n  Damaged answers that crashed (each is a fix to make; first of each kind):")
    for where, found_crashes in FINDINGS.items():
        for text in sorted(set(found_crashes))[:4]:
            print(f"    {where}: {text}")
print(f"\n{FAILURES} failed" if FAILURES else "\nall passed")
sys.exit(FAILURES)
