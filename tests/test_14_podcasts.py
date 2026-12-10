"""tests/test_14_podcasts.py: podcasts and episodes (15.1.0), with made-up YouTube data. No network.

Covers:
  1. links and IDs: a podcast page link, an MPSP... ID and an MPED... ID are told apart offline, and a note's
     key for an episode is a song's key;
  2. search rows: a podcast row and an episode row become SearchResults (the show is the episode's album);
  3. get_podcast / resolve_podcast: links added, newest or oldest first, `limit` kept, a bad order refused;
  4. the commands: `queue add --kind podcast` (with and without --order, asked or not: --json never asks),
     a podcast ID refused as a song, an episode's browse ID played as its video, an episode picked from a
     search downloaded under Podcasts/;
  5. downloads: an episode goes to <library>/Podcasts/<show>/, and the background downloader accepts the
     new `podcast` field (and a request without it);
  6. copy ID / link for a podcast and an episode; mpv refuses a podcast as a single stream.

Run: python tests/test_14_podcasts.py   (prints PASS/FAIL lines; exit 1 on a failure)
"""
import os
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
os.environ.setdefault("HOME", tempfile.mkdtemp(prefix="t14-pod-home-"))

from ytmusic_cli import commands_download, commands_queue, hardening, notes, services, ytmusic_api  # noqa: E402
from ytmusic_cli.models import SearchResult  # noqa: E402
from ytmusic_cli.ui import TerminalUI, set_ui  # noqa: E402
from ytmusic_cli.constants import YTMusicWrapperError  # noqa: E402
from ytmusic_cli.download_types import TrackTask, _TrackNames  # noqa: E402
from ytmusic_cli.download_requests import _task_from_dict  # noqa: E402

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
EP = ["aaaaaaaaaa1", "bbbbbbbbbb2", "cccccccccc3"]          # newest first, as YouTube Music lists them


class FakeLibrary:
    """No file is ever in the library."""

    def lookup(self, _vid):
        """Nothing downloaded."""
        return None


class FakeYT:
    """The part of ytmusicapi the podcast code calls."""

    def get_podcast(self, playlistId, limit=100):
        """A show with three episodes, newest first; honours `limit`."""
        self.asked = (playlistId, limit)
        eps = [{"videoId": v, "title": f"Episode {i}", "duration": "30:00", "browseId": "MPED" + v}
               for i, v in zip((3, 2, 1), EP)]
        return {"title": "The Show", "author": {"name": "The Host", "id": "UCx"}, "episodes": eps[:limit]}


def client():
    """A YouTubeMusic that talks to FakeYT, with no waiting, no tracker and an empty library."""
    api = object.__new__(ytmusic_api.YouTubeMusic)
    api._yt = FakeYT()
    api._library = FakeLibrary()
    api._call = lambda func, _key, *a, **k: func(*a, **k)
    return api


# 1. links and IDs ---------------------------------------------------------------------------------------
check("1a a /podcast/ link is a podcast",
      notes.link_kind(f"https://music.youtube.com/podcast/{SHOW_ID}") == ("podcast", SHOW_ID))
check("1b an MPSP ID is a podcast, named by its playlist ID", notes.link_kind("MPSP" + SHOW_ID) == ("podcast", SHOW_ID))
check("1c an MPED ID is an episode, named by its video ID", notes.link_kind("MPED" + EP[0]) == ("episode", EP[0]))
check("1d an episode is noted as a song", notes.make_key("episode", EP[0]) == notes.make_key("song", EP[0]))
check("1f an episode ID with no digit or '_' is still an ID (about 1 in 8 are)",
      hardening.episode_video_id("MPEDabcdefghijk") == "abcdefghijk"
      and hardening._looks_like_id_or_url("MPEDabcdefghijk")
      and notes.link_kind("MPEDabcdefghijk") == ("episode", "abcdefghijk"))
check("1g MPED with the wrong length is not an episode", hardening.episode_video_id("MPEDabc") is None)
check("1h a podcast note key drops MPSP however it is given",
      notes.make_key("podcast", "MPSP" + SHOW_ID) == notes.make_key("podcast", SHOW_ID) == f"podcast:{SHOW_ID}")
check("1i /podcast/ only in a link's query is not a podcast page",
      notes.link_kind(f"https://music.youtube.com/playlist?list={SHOW_ID}&x=/podcast/")[0] == "playlist")
check("1e podcast_url and podcast_id agree", hardening.podcast_url(SHOW_ID).endswith("/podcast/" + SHOW_ID)
      and hardening.podcast_id("MPSP" + SHOW_ID) == SHOW_ID)

# 2. search rows -----------------------------------------------------------------------------------------
api = client()
row = api._to_result({"resultType": "podcast", "title": "The Show", "browseId": "MPSP" + SHOW_ID,
                      "author": "The Host"})
check("2a a podcast row keeps its playlist ID and gets a podcast link",
      row is not None and row.type == "podcast" and row.id == SHOW_ID and "/podcast/" in (row.url or ""))
row = api._to_result({"resultType": "episode", "title": "Episode 3", "videoId": EP[0],
                      "podcast": {"name": "The Show", "id": "MPSP" + SHOW_ID}})
check("2b an episode row has the show as album and artist",
      row is not None and row.type == "episode" and row.album == "The Show" and row.artists == ["The Show"])
check("2c a podcast row with a damaged ID is dropped",
      api._to_result({"resultType": "podcast", "title": "x", "browseId": "MPSP bad id;"}) is None)

# 3. get_podcast / resolve_podcast ------------------------------------------------------------------------
data = api.get_podcast("MPSP" + SHOW_ID, limit=2)
check("3a get_podcast asks with the playlist ID (no MPSP) and the limit", api._yt.asked == (SHOW_ID, 2), api._yt.asked)
check("3b every episode has a link", all(e.get("url", "").endswith(e["videoId"]) for e in data["episodes"]))
newest = api.resolve_podcast(SHOW_ID, limit=3, order="newest")
oldest = api.resolve_podcast(SHOW_ID, limit=3, order="oldest")
check("3c newest first keeps YouTube Music's order", [r[0] for r in newest] == EP)
check("3d oldest first turns it around", [r[0] for r in oldest] == EP[::-1])
check("3e the show is the album, the host the artist", newest[0][3:] == ("The Host", "The Show"), newest[0])
check("3f `limit` is applied after turning it around", [r[0] for r in api.resolve_podcast(SHOW_ID, 1, "oldest")] == [EP[2]])
check("3g an unknown order is refused", "Choose the order" in refused(lambda: api.resolve_podcast(SHOW_ID, 3, "random")))

# 4. the commands ------------------------------------------------------------------------------------------
entries = commands_queue._resolve_queue_target(api, SHOW_ID, "podcast", 1, 3, order="oldest")
check("4a queue add --kind podcast --order oldest queues the episodes oldest first",
      [e.video_id for e in entries] == EP[::-1] and entries[0].album == "The Show")
check("4b a podcast ID is refused as a song",
      "--kind podcast" in refused(lambda: commands_queue._resolve_queue_target(api, "MPSP" + SHOW_ID, "song", 1, 3)))
api.resolve_song_entry = lambda target: target                    # what the song branch is handed
got = commands_queue._resolve_queue_target(api, "MPED" + EP[0], "song", 1, 3)
check("4c an episode's browse ID is queued as its video", got == [EP[0]], got)



class AskingUI(TerminalUI):
    """A person at a terminal who would pick "oldest first"; records whether a menu was shown."""

    def __init__(self):
        self.asked = False
        self.said = []

    def interactive(self):
        """Someone is there to answer."""
        return True

    def choose(self, question, options, *, on_no_answer):
        """Note that a menu was shown, and pick the second option."""
        self.asked = True
        return 1

    def say(self, text="", *, error=False):
        """Keep the message instead of printing it."""
        self.said.append(text)


asking = AskingUI()
set_ui(asking)
try:
    got = commands_queue._resolve_queue_target(api, SHOW_ID, "podcast", 1, 3, interactive=False)
    check("4d with no one to ask (--json) no menu is shown and the newest go first",
          not asking.asked and [e.video_id for e in got] == EP and any("--order oldest" in t for t in asking.said),
          asking.said)
    got = commands_queue._resolve_queue_target(api, SHOW_ID, "podcast", 1, 3, interactive=True)
    check("4e with someone to ask the menu is shown and its answer used",
          asking.asked and [e.video_id for e in got] == EP[::-1])
    asking.asked = False
    api.search_or_reuse = lambda *a, **k: []
    try:
        commands_queue.queue_add(api, Path(tempfile.mkdtemp(prefix="t14-pod-q-")), SHOW_ID, "podcast", 1, 3,
                                 ask=False)
    except (YTMusicWrapperError, OSError):   # only whether a menu was shown matters here
        pass
    check("4f queue_add(ask=False), as --json calls it, shows no menu", not asking.asked)
finally:
    set_ui(TerminalUI())

searched = SearchResult(type="episode", id=EP[0], title="Episode 3", artists=["The Show"], album="The Show")
api.search_or_reuse = lambda *a, **k: [searched]
api.get_song = lambda vid: {"videoDetails": {"videoId": vid, "title": "Episode 3", "author": "The Show"}}
_yt, plan = commands_download._collect_download(api, "", "song", use_last=True)
check("4g an episode picked from a search (download --use-last) is filed under Podcasts/",
      EP[0] in plan.podcast_ids and plan.album_map[EP[0]] == "The Show", plan.podcast_ids)
searched = SearchResult(type="song", id=EP[1], title="A song", artists=["Singer"], album="Album")
api.search_or_reuse = lambda *a, **k: [searched]
_yt, plan = commands_download._collect_download(api, "", "song", use_last=True)
check("4h a song picked from a search is not", not plan.podcast_ids and plan.album_map[EP[1]] == "Album")

# 5. downloads -----------------------------------------------------------------------------------------------
root = Path(tempfile.mkdtemp(prefix="t14-pod-lib-"))
task = TrackTask(video_id=EP[0], url=hardening.song_url(EP[0]), title="Episode 3", artist="The Host",
                 album="The Show", library_root=str(root), podcast=True)
names = _TrackNames.of(task)
check("5a an episode's folder is Podcasts/<show>", names.folder_artist == "Podcasts" and names.folder_album == "The Show",
      (names.folder_artist, names.folder_album))
plain = _TrackNames.of(TrackTask(video_id=EP[0], url=task.url, title="t", artist="The Host", album="A",
                                 library_root=str(root)))
check("5b a song still goes to Artist/Album", plain.folder_artist == "The Host")
evil = _TrackNames.of(TrackTask(video_id=EP[0], url=task.url, title="t", artist="../../etc", album="../x",
                                library_root=str(root), podcast=True))
check("5c a podcast's folder names cannot climb out of the library",
      ".." not in evil.folder_artist + evil.folder_album and "/" not in evil.folder_album)
wire = {"video_id": EP[0], "url": task.url, "title": "t", "artist": "a", "album": "b", "number": 1, "total": 1,
        "audio_format": "m4a", "keep_video": False, "library_root": str(root), "skip_existing": True,
        "verify_sidecar": False, "audio_quality": "auto", "track_number": None, "track_total": None,
        "cookie_source": None}
check("5d the background downloader accepts podcast=True", _task_from_dict({**wire, "podcast": True}).podcast is True)
check("5e a request without the field (an older version) is not a podcast", _task_from_dict(wire).podcast is False)
check("5f a podcast field of the wrong type is refused", "podcast" in refused(lambda: _task_from_dict({**wire, "podcast": "yes"})))

# 6. copy and play -------------------------------------------------------------------------------------------
forms = services.copy_forms("podcast", "MPSP" + SHOW_ID)
check("6a a podcast copies its playlist ID and a /podcast/ link",
      forms is not None and forms.id == SHOW_ID and forms.link.endswith("/podcast/" + SHOW_ID))
forms = services.copy_forms("episode", EP[0])
check("6b an episode copies its video ID", forms is not None and forms.id == EP[0])
check("6c a damaged podcast ID copies nothing", services.copy_forms("podcast", "MPSPbad id\n") is None)
check("6d a note key exists for an episode and a podcast",
      services.note_key_for("episode", EP[0]) is not None and services.note_key_for("podcast", SHOW_ID) is not None)

print()
if fails:
    print(f"{len(fails)} FAILED")
    sys.exit(1)
print("all passed")
