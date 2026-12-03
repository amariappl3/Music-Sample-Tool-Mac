"""tests/test_15_1_2_review.py: regression checks for the REVIEW.md fixes, with made-up YouTube data. No network.

Covers:
  1. get_podcast keeps only `limit` episodes even when YouTube Music (ytmusicapi) sends the whole first page;
  2. resolve_podcast and the download planner honour `order` (newest by default, oldest turns the list around
     and then applies `limit`);
  3. `download --order` is accepted for --kind podcast, refused for any other kind (never silently ignored),
     and a bad value is refused by the parser;
  4. "an album" / "an artist" (not "a album") in the "not a podcast" message.

Run: python tests/test_15_1_2_review.py   (prints PASS/FAIL lines; exit 1 on a failure)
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

print()
if fails:
    print(f"{len(fails)} FAILED")
    sys.exit(1)
print("all passed")
