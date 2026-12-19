"""ytmusic_cli/commands_download.py: the `download` command (section 14).

Overview: Beginner Guide, chapter "ytmusic_cli/commands_download.py".
"""


import argparse
import contextlib
import re
import sys
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _ALBUM_BROWSE_PREFIX, _DEFAULT_LIBRARY, _EPISODE_VIDEO_TYPE, _MAX_INPUT,
    _LATER_DEFAULT_HOURS, _MAX_PROMPT_INVALID, _PODCAST_BROWSE_PREFIX, AUDIO_QUALITIES, PROG,
    YTMusicWrapperError, quality_problem,
)
from .hardening import (
    _clamp_text, _looks_like_id_or_url, _safe_int, _validate_prompt_input, episode_video_id, extract_id, song_url,
)
from .tagging import _acoustid_ready, _ask_custom_metadata
from .downloader_state import _notice_active, _notice_set
from .job_notes import read_job_log
from .later import describe_wait, later_clear, later_load, later_remove, later_summary
from .keyring_logins import _hand_over_unlocked
from .cookie_files import (
    _describe_cookie_text, saved_download_format, saved_download_quality,
    store_download_format, store_download_quality,
)
from .signin import _open_login, _saved_login
from .download import _build_tasks, download_tracks
from .download_types import TrackTask
from .login_errors import _classify_error, _COOKIE_FALLBACK_BROWSER
from .storage import library_root_from_arg
from .ytmusic_api import YouTubeMusic
from .overrides import active_customisations
from .downloader_client import _dl_request, _load_reports, _QUESTION_CHOICES, question_choices
from .commands_player import _podcast_target, _print_json, _print_partial_matches
from .commands_queue import _album_report, _complete_album


@dataclass
class DownloadPlan:
    """The tracks one download will fetch, and the tags each one gets.

        tracks            (video ID, link, title) per track, in order
        artist_map        video ID -> artist     album_map  video ID -> album
        track_number_map  video ID -> number on the album or playlist
        track_total       the album's track count (None for a song or playlist)
        podcast_ids       the video IDs that are podcast episodes (they are saved under Podcasts/<show>/)
    Made by: _collect_download(). Read by: _cmd_download(), services.start_download().
    """
    tracks: list[tuple[str, str, str]] = field(default_factory=list)
    artist_map: dict[str, str] = field(default_factory=dict)
    album_map: dict[str, str] = field(default_factory=dict)
    track_number_map: dict[str, int] = field(default_factory=dict)
    track_total: Optional[int] = None
    podcast_ids: set[str] = field(default_factory=set)


def _mark_episode(yt: YouTubeMusic, plan: DownloadPlan, vid: str, *, fallback: str) -> None:
    """Save one episode as a podcast does: under Podcasts/<show>/, with the show as its album.

    The show is looked up (YouTubeMusic.episode_show()), so a single episode lands in the same folder as
    `download --kind podcast` puts the whole show; `fallback` is used only when YouTube Music does not say.
    Called by: _collect_download().
    """
    plan.podcast_ids.add(vid)
    plan.album_map[vid] = yt.episode_show(vid) or fallback


def _collect_download(yt: YouTubeMusic, target: str, kind: str, *, index: int = 1,
                      limit: int = 100, album_fill: Optional[str] = None,
                      interactive: bool = False, use_last: bool = False, refresh: bool = False,
                      from_cache: bool = False,
                      order: str = "newest") -> tuple[YouTubeMusic, DownloadPlan]:
    """Step 1 of a download: the track list for a song, an episode, an album, a playlist or a podcast.

        kind "song"      an ID/link, or search and take result `index`
        kind "album"     _album_report() (signed out first; your auth file is
                         offered when tracks are hidden) + _complete_album()
        kind "playlist"  resolve_playlist(), up to `limit` tracks
        kind "podcast"   resolve_podcast(), up to `limit` episodes, in `order` ("newest" or "oldest");
                         saved under Podcasts/<show>/
    A song (an ID, or a search result) that YouTube Music calls a podcast episode is saved the same way.
    Returns (the client to use from here on, the plan). An album or a
    playlist with nothing playable gives an empty plan.tracks; the caller
    says so.
    Called by: _cmd_download(), services.start_download().
    """
    plan = DownloadPlan()
    tracks, artist_map, album_map = plan.tracks, plan.artist_map, plan.album_map
    track_number_map = plan.track_number_map

    if kind == "song":
        if _looks_like_id_or_url(target):
            vid = extract_id(target)
            if vid.startswith(_ALBUM_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is an album browse ID, not a song. Use --kind album."
                )
            if vid.startswith(_PODCAST_BROWSE_PREFIX):
                raise YTMusicWrapperError(
                    f"{vid!r} is a podcast, not a song or an episode. Use --kind podcast."
                )
            vid = episode_video_id(vid) or vid                      # an episode's browse ID: its video ID is the rest
            data = yt.get_song(vid)
            vd = data.get("videoDetails") or {}
            title = _clamp_text((vd.get("title") if isinstance(vd, dict) else "") or vid)
            artist = _clamp_text((vd.get("author") if isinstance(vd, dict) else "") or "")
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = ""
            if isinstance(vd, dict) and vd.get("musicVideoType") == _EPISODE_VIDEO_TYPE:
                _mark_episode(yt, plan, vid, fallback=artist)
        else:
            results = yt.search_or_reuse(
                target, "songs", max(index, 10),
                use_last=use_last, refresh=refresh,
                persist=False, from_cache=from_cache,
            )
            if not results:
                if not use_last:
                    _print_partial_matches(yt, target, "songs")
                raise YTMusicWrapperError("No search results to download.")
            if index > len(results):
                raise YTMusicWrapperError(
                    f"Only {len(results)} result(s); --index {index} is out of range."
                )
            chosen = results[index - 1]
            data = yt.get_song(chosen.id)
            vd = data.get("videoDetails") or {}
            artist = _clamp_text(
                (vd.get("author") if isinstance(vd, dict) else "")
                or ", ".join(chosen.artists) or ""
            )
            tracks.append((chosen.id, song_url(chosen.id), chosen.title))
            artist_map[chosen.id] = artist
            album_map[chosen.id] = chosen.album or ""
            if chosen.type == "episode" or (isinstance(vd, dict) and vd.get("musicVideoType") == _EPISODE_VIDEO_TYPE):
                _mark_episode(yt, plan, chosen.id, fallback=chosen.album or artist)
    elif kind == "album":
        yt, report = _album_report(yt, target)
        report = _complete_album(yt, report, album_fill, interactive=interactive)
        plan.track_total = report.track_count or len(report.slots) or None
        for pos, (vid, _playable, title, artist, album) in enumerate(report.rows, start=1):
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = album
            # report.track_numbers holds the album's number for this track
            # (see YouTubeMusic._rebuild_album_rows). `pos` is only a safety
            # net; every track in report.rows already has a number.
            track_number_map[vid] = report.track_numbers.get(vid, pos)
    elif kind == "podcast":
        podcast = _podcast_target(yt, target, index, use_last=use_last, refresh=refresh, from_cache=from_cache,
                                  persist=False)
        for vid, _playable, title, artist, album in yt.resolve_podcast(podcast, limit=limit, order=order):
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = album
            plan.podcast_ids.add(vid)
    else:
        resolved = yt.resolve_playlist(target, limit=limit)
        for pos, (vid, _playable, title, artist, album) in enumerate(resolved, start=1):
            tracks.append((vid, song_url(vid), title))
            artist_map[vid] = artist
            album_map[vid] = album
            track_number_map[vid] = pos
    return yt, plan


def _cmd_download(args: argparse.Namespace, use_json: bool) -> int:
    """The `download` command.

    Step 1: build the track list from --kind (song, album, playlist or podcast; an episode is a song).
    Step 2: queue it with the background downloader and return at once
            (section 8b); with --wait, hand it to download_tracks() and
            wait in this terminal instead.
    Step 3: with --wait, print a summary. Returns 0 if every track
            succeeded, else 1.
    `download --status` and `download --stop` skip steps 1 to 3 and talk to
    the background downloader; `--defer`, `--later` and `--later-clear` manage the list of downloads
    saved for later (see later.py).

    Called by: _run_module_command().
    """
    action = _later_action(args)
    if action == "defer":
        return _cmd_download_defer(args, use_json)
    if action == "later":
        return _cmd_download_later(args, use_json)
    if action == "later_clear":
        return _cmd_download_later_clear(args, use_json)
    if getattr(args, "job_log", None) is not None:
        return _cmd_download_log(args.job_log, use_json)
    if getattr(args, "status", False):
        return _cmd_download_status(use_json, getattr(args, "outdir", None))
    if getattr(args, "stop", False):
        return _cmd_download_stop(use_json)
    _refuse_removed_options(args)
    order = getattr(args, "order", None)
    if order and args.kind != "podcast":
        # Refused, not ignored: a silently dropped option gives the wrong files with no warning.
        raise YTMusicWrapperError(
            f"--order applies only to --kind podcast (this download is --kind {args.kind}).")
    outdir = getattr(args, "outdir", _DEFAULT_LIBRARY)
    target = _clamp_text(args.target or "", _MAX_INPUT).strip()
    use_last = bool(getattr(args, "use_last", False))
    refresh = bool(getattr(args, "refresh", False))
    from_cache = bool(getattr(args, "from_cache", False))
    kind = args.kind
    only_saving = not (target or use_last or from_cache)
    saved = _save_new_defaults(args, use_json)
    if saved and only_saving:
        if use_json:
            _print_json(saved)
        return 0
    _fill_and_check_encoding(args)
    if kind == "song" and not target and not use_last and not from_cache:
        raise YTMusicWrapperError(
            "download needs a TARGET, --use-last, or --from-cache."
        )
    yt = YouTubeMusic(
        auth=getattr(args, "auth", None),
        use_tracker=not getattr(args, "no_tracker", False),
        library_root=outdir,
    )
    yt, plan = _collect_download(
        yt, target, kind, index=args.index, limit=args.limit,
        album_fill=getattr(args, "album_fill", None),
        interactive=sys.stdin.isatty() and not getattr(args, "yes", False),
        use_last=use_last, refresh=refresh, from_cache=from_cache,
        order=order or "newest")
    if not plan.tracks:
        print(f"{kind.capitalize()} has no playable tracks.", file=sys.stderr)
        return 1
    verify_tags, tag_note = _acoustid_ready()
    if tag_note:
        print(f"Note: {tag_note}", file=sys.stderr)
    if not getattr(args, "wait", False):
        return _download_in_background(args, yt, plan, kind, verify_tags, use_json)
    return _download_and_wait(args, yt, plan, verify_tags, use_json)


_REMOVED_OPTIONS = ("sample_rate", "default_sample_rate", "channels", "default_channels")


def _refuse_removed_options(args: argparse.Namespace) -> None:
    """Refuse --sample-rate, --channels and their --default-* forms (removed in 15.0.0) with a way forward.

    The options still parse, so a script that used one gets this sentence, not "unrecognized
    arguments", and never a download that quietly ignored the setting. Called by: _cmd_download().
    """
    for name in _REMOVED_OPTIONS:
        if getattr(args, name, None) is not None:
            flag = "--" + name.replace("_", "-")
            raise YTMusicWrapperError(
                f"download no longer sets the sample rate or channels ({flag}). YouTube decides what it offers, "
                f"so download first, then change the file: {PROG} convert FILE --format mp3 "
                "--sample-rate 44.1k --channels mono")


def _save_new_defaults(args: argparse.Namespace, use_json: bool) -> dict[str, str]:
    """Store any --default-* options given, say so, and return what was saved.

    Also settles args.format (the option, else the saved default) because the
    saved quality is kept per format.
    Called by: _cmd_download().
    """
    saved: dict[str, str] = {}
    new_default = getattr(args, "default_format", None)
    if new_default:
        saved["default_format"] = new_default
        message = store_download_format(new_default)
        if not use_json:
            print(message)
    args.format = getattr(args, "format", None) or saved_download_format()
    new_quality = getattr(args, "default_quality", None)
    if new_quality:
        saved["default_quality"] = new_quality
        message = store_download_quality(args.format, new_quality)
        if not use_json:
            print(message)
    return saved


def _fill_and_check_encoding(args: argparse.Namespace) -> None:
    """Fill the quality from the saved default; refuse one the format cannot take.

    Raises YTMusicWrapperError naming the problem. Called by: _cmd_download().
    """
    args.quality = getattr(args, "quality", None) or saved_download_quality(args.format)
    problem = quality_problem(args.format, args.quality)
    if problem:
        raise YTMusicWrapperError(problem)


def _download_in_background(args: argparse.Namespace, yt: YouTubeMusic, plan: DownloadPlan, kind: str,
                            verify_tags: bool, use_json: bool) -> int:
    """Queue the plan with the background downloader and return at once (no --wait).

    Called by: _cmd_download().
    """
    tracks, album_track_total = plan.tracks, plan.track_total
    artist_map, album_map, track_number_map = plan.artist_map, plan.album_map, plan.track_number_map
    cookie_source = args.cookie_source
    if args.parallel > 1:
        print("Note: --parallel only applies with --wait; background downloads "
              "use download threads 1 and 2.", file=sys.stderr)
    tasks = _build_tasks(
        tracks, yt.library_root, args.format, artist_map=artist_map,
        album_map=album_map, track_number_map=track_number_map,
        track_total=album_track_total, skip_existing=args.skip_existing,
        keep_video=args.video, cookie_source=cookie_source,
        verify_sidecar=verify_tags, audio_quality=args.quality, podcast_ids=plan.podcast_ids,
    )
    return _queue_download(
        tasks, kind, album_track_total if kind == "album" else None,
        yes=bool(getattr(args, "yes", False)), use_json=use_json)


def _download_and_wait(args: argparse.Namespace, yt: YouTubeMusic, plan: DownloadPlan, verify_tags: bool,
                       use_json: bool) -> int:
    """Download in this terminal (--wait) and print the summary; 0 if every track worked, else 1.

    Called by: _cmd_download().
    """
    tracks, album_track_total = plan.tracks, plan.track_total
    artist_map, album_map, track_number_map = plan.artist_map, plan.album_map, plan.track_number_map
    cookie_source = args.cookie_source
    print(
        f"Downloading {len(tracks)} track(s) into {yt.library_root} "
        f"(format={args.format}, quality={args.quality}, "
        f"parallel={args.parallel}) ...",
        file=sys.stderr,
    )
    outcomes = download_tracks(
        tracks, yt.library_root, args.format,
        artist_map=artist_map, album_map=album_map,
        track_number_map=track_number_map, track_total=album_track_total,
        parallel=args.parallel, skip_existing=args.skip_existing,
        keep_video=args.video,
        cookie_source=cookie_source,
        library=yt.library, verify_sidecar=verify_tags,
        show_progress=not getattr(args, "quiet", False),
        assume_yes=bool(getattr(args, "yes", False)),
        audio_quality=args.quality, podcast_ids=plan.podcast_ids,
    )
    ok = sum(1 for _u, success, _m in outcomes if success)
    failed = [(u, m) for u, success, m in outcomes if not success]
    if use_json:
        _print_json({
            "outdir": str(yt.library_root), "format": args.format, "quality": args.quality,
            "requested": len(tracks), "succeeded": ok,
            "failed": [{"url": _clamp_text(u, 500),
                        "error": _clamp_text(m, 500)} for u, m in failed],
        })
    else:
        print(f"Done: {ok}/{len(tracks)} succeeded.")
        for u, m in failed:
            print(f"  FAILED  {_clamp_text(u, 200)}  ({_clamp_text(m, 200)})",
                  file=sys.stderr)
    return 0 if not failed else 1


def _send_download(tasks: list[TrackTask], kind: str, expected: Optional[int], *,
                   yes: bool) -> dict[str, Any]:
    """Hand a download to the background downloader (starting it if needed); return its reply.

    mode "park" lets a track that needs your answer wait on thread 3;
    mode "yes" (--yes) never asks and never parks. Raises
    YTMusicWrapperError when the downloader cannot start or refuses.
    An opened login in the tasks belongs to the downloader afterwards.
    Called by: _queue_download(), services.start_download(), _run_later().
    """
    reply = _dl_request({
        "op": "add2", "kind": kind, "mode": "yes" if yes else "park",
        "expected": expected, "tasks": [asdict(task) for task in tasks],
    }, start=True)
    if reply is None:
        raise YTMusicWrapperError(
            "The background downloader could not be started. Run the same "
            "command with --wait to download in this window."
        )
    if not reply.get("ok") and reply.get("error") == "unknown request":
        # A downloader started before an update (it runs until idle) knows only "add".
        raise YTMusicWrapperError(
            f"The background downloader still running was started by an older version of the tool, "
            f"so it cannot take this download. Stop it ({PROG} download --stop, or Stop downloader "
            f"on the Downloads page) when its tracks are done, then download again: a new one starts by itself."
        )
    if not reply.get("ok"):
        raise YTMusicWrapperError(
            f"The background downloader refused the download: "
            f"{_clamp_text(str(reply.get('error')), 200)}"
        )
    if tasks:
        _hand_over_unlocked(tasks[0].cookie_source)
    return reply


def _queued_lines(reply: dict[str, Any]) -> list[str]:
    """What to say about a queued download: the job, where its tracks went, the album check.

    Called by: _queue_download(), services.start_download(), _cmd_download_later(),
    services.queue_saved_for_later().
    """
    parts = [f"{count} on download thread {number}"
             for number, count in enumerate(reply.get("placed") or [], start=1) if count]
    if reply.get("held"):
        parts.append(f"{reply['held']} waiting for a free spot")
    lines = [f"Queued job {reply.get('job')}: {reply.get('tracks')} track(s): "
             + ", ".join(parts) + "."]
    if reply.get("album_check"):
        lines.append("  " + _clamp_text(str(reply["album_check"]), 300))
    return lines


def _queue_download(tasks: list[TrackTask], kind: str, expected: Optional[int], *,
                    yes: bool, use_json: bool) -> int:
    """Hand a download to the background downloader and say where its tracks went.

    Called by: _download_in_background().
    """
    reply = _send_download(tasks, kind, expected, yes=yes)
    if use_json:
        _print_json(reply)
        return 0
    for line in _queued_lines(reply):
        print(line)
    print(f"Follow it with: {PROG} download --status")
    return 0


def _login_offered() -> tuple[str, Optional[str]]:
    """Which login a "login" question offers: (words for it, your saved login or None).

    Your saved login for downloads if you have one (anonymous first: it
    was not used for the first try), else the Firefox login.
    Called by: _describe_question(), _ask_waiting_questions(), _send_answer(), services.download_status().
    """
    saved = _saved_login("download")
    if saved is not None:
        return f"your saved login ({_describe_cookie_text(saved)})", saved
    return f"your {_COOKIE_FALLBACK_BROWSER} login", None


def _describe_question(q: dict[str, Any]) -> str:
    """One plain sentence about a waiting question, for `download --status`.

    Called by: _cmd_download_status(), _ask_waiting_questions(), services.download_status().
    """
    title = _clamp_text(q.get("title") or "(untitled)", 120)
    raw_detail = q.get("detail")
    detail = raw_detail if isinstance(raw_detail, dict) else {}
    if q.get("kind") == "upload":
        names = [f'"{_clamp_text(str(n), 80)}"' for n in (detail.get("files") or [])[:5]]
        raw_count = detail.get("count")
        count = raw_count if isinstance(raw_count, int) and not isinstance(raw_count, bool) else len(names)
        more = f" and {count - len(names)} more" if count > len(names) else ""
        return (f"Upload job {detail.get('job')}: {count} file(s) were not uploaded "
                f"({_clamp_text(detail.get('error') or 'unknown error', 200)}): {', '.join(names)}{more}. "
                "If you signed in again, made room in Drive or the network is back, try them again.")
    if q.get("kind") == "failed":
        error_text = _clamp_text(detail.get("error") or "unknown error", 200)
        # The error alone ("Requested format is not available") sends people to the wrong fix, so the
        # most likely cause is named too (YouTube limiting the connection shows up this way).
        why = _classify_error(error_text)[1]
        return (f'"{title}": the answer you saved for questions like this did not work '
                f'({error_text}). Likely cause: {why}.')
    if q.get("manual"):
        title += " (a saved answer did not work here; it waits for your own answer)"
    if q.get("kind") == "exists":
        return f'"{title}" is already in your library ({_clamp_text(detail.get("path") or "", 200)}).'
    if q.get("kind") == "login":
        reason = _clamp_text(detail.get("reason") or "YouTube wants a sign-in", 200)
        note = _clamp_text(detail.get("note") or "", 200)
        return (f'"{title}" was not downloaded: {reason}. '
                + (note + " " if note else "")
                + f"Retrying uses {_login_offered()[0]}.")
    return (f'"{title}": AcoustID names different tags than YouTube Music '
            f'(artist "{_clamp_text(detail.get("artist") or "", 120)}", '
            f'album "{_clamp_text(detail.get("album") or "", 120)}", '
            f'title "{_clamp_text(detail.get("title") or "", 120)}").')


def _ask_waiting_questions() -> None:
    """Ask the waiting questions one after another in this terminal and send each answer.

    Before EACH question the downloader is asked again what is waiting, so
      - questions that came up while you were answering (tracks later in the
        queue) are asked too, one after another;
      - a question your saved answer already covers is never asked;
      - Enter leaves a question for later (not asked again this time).
    After each answer you may SAVE it for every question about the same
    problem (answers._question_signature). Five wrong answers in a row, or the end
    of the input, stop the asking.
    Called by: _cmd_download_status().
    """
    invalid, asked = 0, 0
    later: set[Any] = set()
    while True:
        status = _dl_request({"op": "status"}, start=False)
        if status is None:
            print("(the background downloader has stopped)", file=sys.stderr)
            return
        q = next((q for q in status.get("questions") or []
                  if isinstance(q, dict) and not q.get("answered") and not q.get("covered")
                  and q.get("id") not in later and isinstance(q.get("kind"), str)
                  and q["kind"] in _QUESTION_CHOICES), None)
        if q is None:
            if asked:
                print("\nNo more questions waiting.")
            return
        choices = question_choices(q["kind"], q.get("choices"))
        offered = _login_offered()[0] if q["kind"] == "login" else ""
        numbers = tuple(str(i) for i in range(1, len(choices) + 1))
        print("\n" + "=" * 60)
        print("AN UPLOAD NEEDS YOUR ANSWER" if q["kind"] == "upload" else "A DOWNLOAD NEEDS YOUR ANSWER")
        print("=" * 60)
        print(_describe_question(q))
        for number, (key, label) in zip(numbers, choices):
            if key == "login":
                label = f"Retry with {offered}"
            print(f"  [{number}] {label}")
        while True:
            try:
                raw = input(f"Choice [{'/'.join(numbers)}, or Enter to decide later]: ")
            except EOFError:
                print("(no input; leaving the rest for later)", file=sys.stderr)
                return
            if raw == "":
                later.add(q.get("id"))
                break
            choice = _validate_prompt_input(raw, numbers)
            if choice is None:
                invalid += 1
                if invalid >= _MAX_PROMPT_INVALID:
                    print("(too many invalid answers; leaving the rest for later)", file=sys.stderr)
                    return
                print(f"Please enter {', '.join(numbers)}, or press Enter.")
                continue
            invalid, asked = 0, asked + 1
            key = choices[int(choice) - 1][0]
            tags: Optional[dict[str, Any]] = None
            if key == "custom":
                try:
                    tags = _ask_custom_metadata(_custom_default(q))
                except EOFError:
                    print("(no input; leaving the question for later)", file=sys.stderr)
                    later.add(q.get("id"))
                    return
            apply_all = False
            if isinstance(q.get("same_as"), str) and key != "custom":
                try:
                    more = input("Use this answer for every question with the same problem, "
                                 "now and later in this session? [y/N]: ")
                except EOFError:
                    more = ""
                apply_all = more.strip().lower() in ("y", "yes")
            outcome, message = _send_answer(q, key, apply_all, tags)
            if outcome == "later":
                later.add(q.get("id"))
            print(message, file=sys.stderr if outcome != "ok" else sys.stdout)
            break


def _custom_default(q: dict[str, Any]) -> dict[str, Any]:
    """The values a custom-metadata prompt starts from: the question's own tags, if it has any.

    Called by: _ask_waiting_questions().
    """
    raw_detail = q.get("detail")
    detail: dict[str, Any] = raw_detail if isinstance(raw_detail, dict) else {}
    return {"artist": str(detail.get("artist") or ""), "album": str(detail.get("album") or ""),
            "title": str(detail.get("title") or ""), "track_number": detail.get("track_number")}


def _send_answer(q: dict[str, Any], key: str, apply_all: bool,
                 tags: Optional[dict[str, Any]] = None) -> tuple[str, str]:
    """Send your answer `key` to the waiting question `q`. Returns (outcome, what to say).

        outcome   "ok" (recorded), "later" (your saved login could not be
                  opened: the question stays), or "error" (not recorded)
        apply_all True: save it for every question about the same problem
    For a "login" answer, your saved login is opened HERE (a keyring login
    asks its password now) and only the opened copy is sent; the
    downloader owns it from then on and deletes it when done.
    Called by: _ask_waiting_questions(), services.answer_download_question().
    """
    answer: dict[str, Any] = {"op": "answer", "id": q.get("id"), "choice": key,
                              "apply_all": apply_all}
    if tags is not None:
        answer["tags"] = tags
    if key == "login" and q.get("kind") == "login":
        saved = _login_offered()[1]
        if saved is not None:
            try:
                answer["login"] = _open_login(saved)
            except YTMusicWrapperError as exc:
                return "later", (f"Your saved login could not be opened: {exc}\n"
                                 "The question stays for later.")
    reply = _dl_request(answer, start=False)
    error = str((reply or {}).get("error") or "the downloader is gone")
    if reply is not None and reply.get("ok") and "login" in answer:
        _hand_over_unlocked(answer["login"])
    if reply is not None and reply.get("ok"):
        if q.get("kind") == "upload":
            return "ok", ("Answered. Upload thread 4 sends those files again; follow it with "
                          f"{PROG} download --status." if key == "retry"
                          else "Skipped: those files are reported as not uploaded.")
        return "ok", ("Answered and saved: questions with the same problem are answered for you."
                      if reply.get("saved") else "Answered. Download thread 3 will carry it out.")
    if "already answered" in error:
        return "ok", "(already answered by your saved answer)"
    return "error", "That answer was not recorded: " + _clamp_text(error, 200)


_PLAIN_ERRORS: tuple[tuple[str, str], ...] = (
    ("name resolution", "no internet connection (YouTube's address could not be looked up)"),
    ("failed to resolve", "no internet connection (YouTube's address could not be looked up)"),
    ("network is unreachable", "no internet connection"),
    ("timed out", "the connection timed out"),
    ("connection refused", "the connection was refused"),
    ("connection reset", "the connection was cut off"),
    ("http error 403", "YouTube refused the download (403)"),
    ("removed by the uploader", "the video was removed"),
    ("private video", "the video is private"),
    ("video unavailable", "the video is unavailable"),
)


def _short_error(message: str) -> str:
    """A short, plain reason for a failure, so tracks with the same problem group together.

    The "ERROR: [youtube] <video id>:" start of a yt-dlp message is dropped,
    common problems get a plain name (_PLAIN_ERRORS), anything else is cut
    to 90 characters.
    Called by: _recent_job_lines().
    """
    text = _clamp_text(message, 500)
    text = re.sub(r"^(ERROR:\s*)?(\[[^\]]+\]\s*)?([A-Za-z0-9_-]{11}:\s*)?", "", text)
    low = text.lower()
    for needle, plain in _PLAIN_ERRORS:
        if needle in low:
            return plain
    return text[:90] + ("..." if len(text) > 90 else "")


def _recent_job_lines(reports: list[dict[str, Any]], limit: int = 3) -> list[str]:
    """The newest `limit` job reports, short: one line per job, failures grouped by reason.

    Each reason is listed once, with how many tracks it hit and up to two
    titles. Everything else (older jobs, full error texts) is in
    `download --status --json`.
    Called by: _cmd_download_status(), services.download_status().
    """
    lines = ["Recent jobs:"]
    hidden = len(reports) > limit
    for r in reports[-limit:]:
        parts = []
        if r["tracks"] or r["ok"]:
            parts.append(f"{r['ok']} of {r['tracks']} ok" if r["tracks"] else f"{r['ok']} ok")
        if r["failed"]:
            parts.append(f"{len(r['failed'])} failed")
        if r["parked"] > 0:
            parts.append(f"{r['parked']} waiting for an answer")
        if r["answered"] or r["auto"]:
            parts.append(f"{r['answered'] + r['auto']} question(s) answered"
                         + (f" ({r['auto']} by a saved answer)" if r["auto"] else ""))
        if not parts:
            parts = ["notes so far"]
        lines.append(f"  Job {r['job']} ({r['label'] or 'download'}): " + ", ".join(parts))
        for note in r["notes"][:2]:
            lines.append(f"    {note}")
        if len(r["notes"]) > 2:
            lines.append(f"    {len(r['notes']) - 2} more warning(s): {PROG} download --log {r['job']}")
        groups: dict[str, list[str]] = {}
        for f in r["failed"]:
            groups.setdefault(_short_error(f["error"]), []).append(f["title"])
        for reason, titles in list(groups.items())[:3]:
            examples = ", ".join(f'"{title}"' for title in titles[:2])
            more = f" and {len(titles) - 2} more" if len(titles) > 2 else ""
            lines.append(f"    {len(titles)} failed: {reason} ({examples}{more})")
        hidden = hidden or len(groups) > 3
    if any(r["notes"] for r in reports[-limit:]):
        lines.append(f"  Full warnings: {PROG} download --log JOB (kept 48 hours)")
    if hidden:
        lines.append(f"  (older jobs and the full error texts: {PROG} --json download --status)")
    return lines


def _waiting_questions(reply: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The questions in a status reply that still wait for your answer ([] if none or not running).

    Called by: _cmd_download_status(), services.download_status(), _status_lines().
    """
    questions = [q for q in (reply or {}).get("questions") or [] if isinstance(q, dict)]
    return [q for q in questions if not q.get("answered") and not q.get("covered")]


def _status_lines(reply: Optional[dict[str, Any]]) -> list[str]:
    """The summary of a status reply: running or not, each thread, the questions, held tracks, saved answers, jobs.

    `reply` is the downloader's answer to {"op": "status"}, or None when it
    is not running. Every text from the downloader is cleaned and cut short.
    Called by: _cmd_download_status(), services.download_status().
    """
    custom = [f"Customised: {line}" for line in active_customisations()]
    if reply is None:
        return ["The background downloader is not running, so nothing is queued.", *custom]
    lines = ["Background downloader: running", *custom]
    for thread in reply.get("threads") or []:
        running = thread.get("running")
        state = f'downloading "{_clamp_text(str(running), 120)}"' if running else "idle"
        lines.append(f"  Download thread {thread.get('thread')}: {state}; "
                     f"{thread.get('waiting', 0)} track(s) waiting")
    uploads = reply.get("uploads")
    if isinstance(uploads, dict) and (uploads.get("busy") or uploads.get("waiting_jobs")):
        sending = uploads.get("running")
        lines.append("  Upload thread 4: " + (f'uploading "{_clamp_text(str(sending), 120)}" ({_safe_int(uploads.get("percent"))}%)'
                                              if sending else "starting") + f"; {_safe_int(uploads.get('waiting_jobs'))} more job(s) waiting"
                     + " (download thread 2 waits until uploads finish)")
    questions = [q for q in reply.get("questions") or [] if isinstance(q, dict) and q.get("kind") != "upload"]
    waiting = [q for q in _waiting_questions(reply) if q.get("kind") != "upload"]
    queued = len(questions) - len(waiting)
    lines.append(f"  Download thread 3: {len(waiting)} question(s) waiting for your answer"
                 + (f"; {queued} answered and queued" if queued else ""))
    upload_waiting = len(_waiting_questions(reply)) - len(waiting)
    if upload_waiting:
        lines.append(f"  Upload thread 4: {upload_waiting} job(s) with files that were not uploaded, "
                     "waiting for your answer (retry or skip)")
    if reply.get("held"):
        lines.append(f"  {reply['held']} track(s) waiting for a free spot")
    if type(reply.get("deferrable")) is int and reply["deferrable"] > 0:
        lines.append(f"  {reply['deferrable']} failed track(s) were stopped by YouTube's limit: "
                     f"{PROG} download --defer saves them to try again in a few hours.")
    if reply.get("unsaved_reports"):
        lines.append(f"  WARNING: {reply['unsaved_reports']} job result(s) could not be written to disk "
                     "(is the disk full?). They are kept and written when the disk allows.")
    for rule in reply.get("saved_answers") or []:
        if isinstance(rule, dict):
            lines.append(f"  Saved answer: {_clamp_text(str(rule.get('answer')), 20)} for every "
                         f"\"{_clamp_text(str(rule.get('same_as')), 140)}\" question")
    for job in reply.get("jobs") or []:
        unit = "files" if job.get("direction") == "up" else "tracks"
        lines.append(f"  Job {job.get('id')} ({_clamp_text(str(job.get('kind')), 20)}): "
                     f"{job.get('done')} of {job.get('total')} {unit} finished"
                     + (f", {job.get('parked')} waiting for an answer" if job.get("parked") else ""))
    return lines


def _cmd_transfer(args: argparse.Namespace, use_json: bool) -> int:
    """The `transfer` command: --status (the default), --log JOB or --stop, for downloads AND Drive uploads.

    The same three actions as `download --status`, `--log` and `--stop`, under a name that fits uploads too.
    Called by: _run_module_command().
    """
    if getattr(args, "job_log", None) is not None:
        return _cmd_download_log(args.job_log, use_json)
    if getattr(args, "stop", False):
        return _cmd_download_stop(use_json)
    return _cmd_download_status(use_json, getattr(args, "outdir", None))


def _cmd_download_status(use_json: bool, outdir: Optional[str] = None) -> int:
    """`download --status`: a short summary of the threads, questions and recent jobs.

    In a terminal it then asks the waiting questions one after another
    (_ask_waiting_questions). If the downloader is gone but the banner file
    is still there (a crash), it removes the banner. --json prints everything.
    `outdir` is the library whose saved-for-later list is mentioned (None: the default library).
    Called by: _cmd_download(), _cmd_transfer().
    """
    reply = _dl_request({"op": "status"}, start=False)
    reports = _load_reports()
    if reply is None and _notice_active("questions"):
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("questions", False)
    if use_json:
        try:
            later = later_summary(later_load(library_root_from_arg(outdir)))
        except YTMusicWrapperError as exc:
            later = {"error": _clamp_text(str(exc), 300)}
        _print_json({"running": reply is not None,
                     "status": ({k: v for k, v in reply.items() if k != "ok"} if reply else None),
                     "customisations": active_customisations(),
                     "saved_for_later": later,
                     "reports": reports, "default_format": saved_download_format(),
                     "default_quality": {fmt: saved_download_quality(fmt) for fmt in AUDIO_QUALITIES}})
        return 0
    for line in _status_lines(reply):
        print(line)
    for line in _saved_for_later_lines(outdir):
        print(line)
    fmt = saved_download_format()
    print(f"Default format for new downloads: {fmt}, quality {saved_download_quality(fmt)} "
          f"(change them: {PROG} download --default-format FORMAT --default-quality QUALITY)")
    waiting = _waiting_questions(reply)
    if reports:
        print()
        for line in _recent_job_lines(reports):
            print(line)
    if waiting:
        if sys.stdin.isatty():
            _ask_waiting_questions()
        else:
            print("\nQuestions waiting (run this in a terminal to answer them):")
            for q in waiting:
                print(f"  [{q.get('id')}] {_describe_question(q)}")
    return 0


# ---- saved for later (`download --defer`, `--later`, `--later-clear`) ------------------------------------------

_LATER_FLAGS = {"defer": "--defer", "later": "--later", "later_clear": "--later-clear"}


def _later_action(args: argparse.Namespace) -> Optional[str]:
    """Which saved-for-later action the options ask for ("defer", "later", "later_clear"), or None.

    Refuses, with a sentence naming the problem, every combination that would do something other than
    what was typed: two actions at once, --hours without --defer, --now without --later, or an action
    together with a TARGET, --use-last, --from-cache, --wait, --status, --stop or --log.
    Called by: _cmd_download().
    """
    chosen = [name for name in _LATER_FLAGS if getattr(args, name, False)]
    hours = getattr(args, "later_hours", None)
    now = bool(getattr(args, "later_now", False))
    if len(chosen) > 1:
        raise YTMusicWrapperError("Use only one of --defer, --later and --later-clear at a time.")
    if not chosen:
        if hours is not None:
            raise YTMusicWrapperError("--hours goes with --defer (it sets how long to wait before --later).")
        if now:
            raise YTMusicWrapperError("--now goes with --later (it queues the saved list before the wait is over).")
        return None
    action = chosen[0]
    flag = _LATER_FLAGS[action]
    if hours is not None and action != "defer":
        raise YTMusicWrapperError(f"--hours goes with --defer, not {flag}.")
    if now and action != "later":
        raise YTMusicWrapperError(f"--now goes with --later, not {flag}.")
    others = (str(getattr(args, "target", "") or "").strip() or getattr(args, "use_last", False)
              or getattr(args, "from_cache", False) or getattr(args, "wait", False)
              or getattr(args, "status", False) or getattr(args, "stop", False)
              or getattr(args, "job_log", None) is not None)
    if others:
        raise YTMusicWrapperError(
            f"{flag} cannot be combined with a TARGET, --use-last, --from-cache, --wait, --status, --stop or --log.")
    return action


def _older_downloader_error() -> YTMusicWrapperError:
    """The error for a downloader that was started by an older version and does not know "defer".

    Called by: _defer_request().
    """
    return YTMusicWrapperError(
        "The background downloader still running was started by an older version of the tool, so it cannot "
        f"save tracks for later. Stop it ({PROG} download --stop) and download again after a few hours.")


def _int_field(reply: dict[str, Any], key: str) -> int:
    """A whole number from a downloader reply, or 0 when it is missing or not a number.

    Called by: _defer_request().
    """
    value = reply.get(key)
    return value if type(value) is int else 0


@dataclass
class _DeferResult:
    """What the downloader saved for later: saved, unsaved (still held there), ready_at (seconds since 1970; 0 if none).

    Made by: _defer_request(). Read by: _cmd_download_defer(), services.save_for_later().
    """
    saved: int
    unsaved: int
    ready_at: int


def _defer_request(hours: float) -> Optional[_DeferResult]:
    """Ask the running downloader to save the tracks YouTube's limit stopped for later; None when it is not running.

    Never starts the downloader. Raises YTMusicWrapperError for a downloader that is too old or refuses.
    Called by: _cmd_download_defer(), services.save_for_later().
    """
    reply = _dl_request({"op": "defer", "hours": hours}, start=False)
    if reply is None:
        return None
    if not reply.get("ok") and reply.get("error") == "unknown request":
        raise _older_downloader_error()
    if not reply.get("ok"):
        raise YTMusicWrapperError(f"Could not save for later: {_clamp_text(str(reply.get('error')), 200)}")
    return _DeferResult(_int_field(reply, "saved"), _int_field(reply, "unsaved"), _int_field(reply, "ready_at"))


def _not_running_message() -> str:
    """The sentence for `--defer` when the downloader is not running (it holds no failed tracks).

    Called by: _cmd_download_defer(), services.save_for_later().
    """
    return (f"The background downloader is not running, so it holds no failed tracks to save. "
            f"(It quits 10 minutes after its work is done, and then saves them by itself; run "
            f"{PROG} download --defer soon after a download finishes.)")


def _defer_lines(result: _DeferResult) -> tuple[list[str], list[str]]:
    """The words for a finished `--defer`: (what to print, what to print as a warning).

    Called by: _cmd_download_defer(), services.save_for_later().
    """
    if not result.saved and not result.unsaved:
        return ["Nothing to save: no track has failed because of YouTube's limit."], []
    out = [f"Saved {result.saved} track(s) for later. They can be queued in "
           f"{describe_wait(result.ready_at - time.time())}: {PROG} download --later "
           "(add the same --outdir if the download used another folder)."]
    warn = ([f"{result.unsaved} track(s) could not be saved; the downloader still holds them. Run --defer again."]
            if result.unsaved else [])
    return out, warn


def _cmd_download_defer(args: argparse.Namespace, use_json: bool) -> int:
    """`download --defer [--hours N]`: move the tracks YouTube's limit stopped into the saved-for-later list.

    The background downloader holds those tracks (they show in `download --status`); this asks it to write
    them to <library>/.yt-later.json with a wait of N hours (default _LATER_DEFAULT_HOURS). Returns 0 when
    the request was handled (even if nothing needed saving), 1 when the downloader is not running.
    Raises YTMusicWrapperError for a downloader that is too old or refuses.
    Called by: _cmd_download().
    """
    given = getattr(args, "later_hours", None)
    hours = _LATER_DEFAULT_HOURS if given is None else given
    result = _defer_request(hours)
    if result is None:
        message = _not_running_message()
        if use_json:
            _print_json({"running": False, "saved": 0, "message": message})
        else:
            print(message, file=sys.stderr)
        return 1
    if use_json:
        _print_json({"running": True, "saved": result.saved, "unsaved": result.unsaved,
                     "ready_at": result.ready_at or None, "hours": hours})
        return 0
    out, warn = _defer_lines(result)
    for line in out:
        print(line)
    for line in warn:
        print(line, file=sys.stderr)
    return 0


@dataclass
class _LaterRun:
    """The outcome of queueing the saved-for-later list.

        tracks        how many tracks the list held (0: nothing saved)
        queued        True when they were handed to the downloader
        seconds_left  when not queued because the wait is not over: how long is left
        reply         the downloader's reply when queued
        warning       a sentence when the list could not be updated after queueing ("" otherwise)
    Made by: _run_later(). Read by: _cmd_download_later(), services.queue_saved_for_later().
    """
    tracks: int
    queued: bool
    seconds_left: float = 0.0
    reply: Optional[dict[str, Any]] = None
    warning: str = ""


def _run_later(root: Path, *, now: bool, cookie_source: Optional[str], yes: bool) -> _LaterRun:
    """Queue the whole saved-for-later list of the library `root`, once its wait is over (or `now`).

    Each track is queued for `root` (even if the library was moved) with `cookie_source` as its login.
    The tracks leave the list only after the downloader accepted them; if it refuses, the list is
    unchanged. Raises YTMusicWrapperError when the list is damaged or the downloader cannot start or refuses.
    Called by: _cmd_download_later(), services.queue_saved_for_later().
    """
    found = later_load(root)
    if not found.tasks:
        return _LaterRun(0, False)
    left = found.not_before - time.time()
    if left > 0 and not now:
        return _LaterRun(len(found.tasks), False, seconds_left=left)
    tasks = [replace(task, cookie_source=cookie_source, library_root=str(root)) for task in found.tasks]
    reply = _send_download(tasks, "playlist", None, yes=yes)
    warning = ""
    try:
        later_remove(root, {task.video_id for task in tasks})
    except YTMusicWrapperError as exc:
        warning = (f"The tracks were queued, but the saved list could not be updated ({_clamp_text(str(exc), 200)}). "
                   f"Running {PROG} download --later again would queue them a second time (tracks already "
                   "downloaded are skipped).")
    return _LaterRun(len(tasks), True, reply=reply, warning=warning)


def _cmd_download_later(args: argparse.Namespace, use_json: bool) -> int:
    """`download --later [--now]`: queue the whole saved-for-later list of the library, once its wait is over.

    Before the wait is over it queues nothing, says how long is left, and returns 1 (--now queues anyway).
    Raises YTMusicWrapperError when the list is damaged or the downloader cannot start or refuses.
    Called by: _cmd_download().
    """
    root = library_root_from_arg(getattr(args, "outdir", None))
    run = _run_later(root, now=bool(getattr(args, "later_now", False)),
                     cookie_source=getattr(args, "cookie_source", None), yes=bool(getattr(args, "yes", False)))
    if not run.tracks:
        if use_json:
            _print_json({"tracks": 0, "queued": False})
        else:
            print(f"Nothing is saved for later in {root}. ({PROG} download --defer saves the tracks "
                  "YouTube's limit stopped.)")
        return 0
    if not run.queued:
        if use_json:
            _print_json({"tracks": run.tracks, "queued": False, "ready": False, "seconds_left": int(run.seconds_left)})
        else:
            print(f"Not yet: {run.tracks} track(s) are saved for later and can be queued in "
                  f"{describe_wait(run.seconds_left)}, so YouTube's limit has time to clear. Run this again then, or add "
                  "--now to try anyway (it may fail the same way).", file=sys.stderr)
        return 1
    reply = run.reply or {}
    if use_json:
        _print_json({**reply, "queued": True, "warning": run.warning or None})
        return 0
    for line in _queued_lines(reply):
        print(line)
    if run.warning:
        print(run.warning, file=sys.stderr)
    print(f"Follow it with: {PROG} download --status")
    return 0


def _cmd_download_later_clear(args: argparse.Namespace, use_json: bool) -> int:
    """`download --later-clear`: empty the saved-for-later list of the library.

    Raises YTMusicWrapperError when the file cannot be read or changed.
    Called by: _cmd_download().
    """
    root = library_root_from_arg(getattr(args, "outdir", None))
    count = later_clear(root)
    if use_json:
        _print_json({"cleared": count})
    else:
        print(f"Cleared {count} track(s) from the saved-for-later list." if count
              else "Nothing was saved for later.")
    return 0


def _saved_for_later_lines(outdir: Optional[str]) -> list[str]:
    """The line(s) `download --status` prints about the saved-for-later list of the library (none when it is empty).

    A folder or file that cannot be read gives one WARNING line, never an error: status must always answer.
    Called by: _cmd_download_status().
    """
    try:
        found = later_load(library_root_from_arg(outdir))
    except YTMusicWrapperError as exc:
        return [f"WARNING: {_clamp_text(str(exc), 300)}"]
    if not found.tasks:
        return []
    left = found.not_before - time.time()
    when = f"{PROG} download --later queues them now" if left <= 0 else f"ready in {describe_wait(left)}"
    return [f"Saved for later: {len(found.tasks)} track(s); {when}."]


def _cmd_download_log(job_id: int, use_json: bool) -> int:
    """`download --log JOB`: print the warnings a background job logged (kept 48 hours).

    Raises YTMusicWrapperError when the job has no log or it has expired.
    Called by: _cmd_download(), _cmd_transfer().
    """
    text = read_job_log(job_id)
    if use_json:
        _print_json({"job": job_id, "log": text})
        return 0
    print(text if text else f"Job {job_id}'s log is empty.", end="" if text else "\n")
    return 0


def _cmd_download_stop(use_json: bool) -> int:
    """`download --stop`: end the background downloader.

    Tracks not started yet and unanswered questions are dropped; a track
    being downloaded right now is allowed to finish.
    Called by: _cmd_download(), _cmd_transfer().
    """
    reply = _dl_request({"op": "stop"}, start=False)
    if use_json:
        _print_json({"running": reply is not None, "reply": reply})
        return 0
    print(_stop_message(reply))
    return 0


def _stop_message(reply: Optional[dict[str, Any]]) -> str:
    """What to say after asking the downloader to stop (`reply` is None when it was not running).

    Called by: _cmd_download_stop(), services.stop_downloader().
    """
    if reply is None:
        return "The background downloader is not running."
    return (f"Stopping. Dropped {reply.get('discarded_tracks', 0)} track(s) that had not "
            f"started and {reply.get('discarded_questions', 0)} waiting question(s); "
            "tracks being downloaded right now will finish first.")
