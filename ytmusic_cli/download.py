"""ytmusic_cli/download.py: downloading: the per-track steps and download_tracks (section 8).

The yt-dlp calls are in ytdlp_run.py, the moves into the library in library_moves.py, and the data
containers in download_types.py.

Overview: Beginner Guide, chapter "ytmusic_cli/download.py".
"""

import shutil
import sys
from pathlib import Path
from typing import Any, Optional, Union

from .constants import _MAX_PARALLEL, YTMusicWrapperError
from .hardening import _clamp_text, _env_flag, _new_staging_dir, _safe_metadata_value, _ToolMessage, _trace
from .job_notes import note
from .ui import get_ui
from .storage import LibraryIndex
from .tagging import (
    _prompt_conflict_resolution, _prompt_redownload_action, _retag_existing, _sidecar_verify, tags_from_sidecar,
)
from .login_errors import _classify_error, _COOKIE_FALLBACK_BROWSER, _residual_note, _login_problem, _UNRECOGNISED_TAG
from .download_types import Question, TrackTask, _TrackNames, _TrackResult
from .ytdlp_run import _download_one
from .library_moves import sweep_leftovers, _category_paths, _finish_move, _move_into_library, _MoveUndo, _undo_move


def _same_text(a: Any, b: Any) -> bool:
    """Compare two texts ignoring case and surrounding spaces.

    Called by: _tags_disagree().
    """
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


def _build_tasks(tracks: list[tuple[str, str, str]], library_root: Path,
                 audio_format: str, *,
                 artist_map: Optional[dict[str, str]] = None,
                 album_map: Optional[dict[str, str]] = None,
                 track_number_map: Optional[dict[str, int]] = None,
                 track_total: Optional[int] = None, skip_existing: bool = True,
                 keep_video: bool = False, cookie_source: Optional[str] = None,
                 verify_sidecar: bool = False, audio_quality: str = "auto",
                 podcast_ids: Optional[set[str]] = None) -> list[TrackTask]:
    """Turn the (video_id, url, title) list and its lookup tables into TrackTasks.

    One TrackTask per track, in order. A track gets a track total only when
    it has a track number. A video ID in `podcast_ids` is a podcast episode.
    Called by: download_tracks(), commands_download._download_in_background(),
    services.start_download().
    """
    artist_map = artist_map or {}
    album_map = album_map or {}
    track_number_map = track_number_map or {}
    podcast_ids = podcast_ids or set()
    if track_total is None and track_number_map:
        track_total = max(track_number_map.values())
    tasks: list[TrackTask] = []
    for i, (vid, url, title) in enumerate(tracks, start=1):
        number = track_number_map.get(vid)
        tasks.append(TrackTask(
            video_id=vid, url=url, title=title,
            artist=artist_map.get(vid) or "", album=album_map.get(vid) or "",
            track_number=number,
            track_total=track_total if number is not None else None,
            number=i, total=len(tracks), audio_format=audio_format, audio_quality=audio_quality,
            keep_video=keep_video, cookie_source=cookie_source,
            library_root=str(library_root), skip_existing=skip_existing,
            verify_sidecar=verify_sidecar, podcast=vid in podcast_ids,
        ))
    return tasks


def _download_track(task: TrackTask, lib: "LibraryIndex", staging: Path, *,
                    mode: str, answer: Optional[str] = None,
                    answer_tags: Optional[dict[str, Any]] = None,
                    show_progress: bool = False) -> _TrackResult:
    """Download ONE track: already-downloaded check, download, move, verify.

    Returns (url, ok, message, question). `mode` says what happens at the
    three places that need a decision from you:

        "ask"   ask at the keyboard (`download --wait`)
        "yes"   never ask: keep the existing file, leave each file as downloaded, do
                not use the browser login (`--yes`)
        "park"  do not ask and do not guess: return a Question and let the
                caller park it until you answer (background downloads)

    `answer` is your answer to an earlier parked Question, so the track can
    carry on, one of the words in answers.MENU (kind "exists"; "skip",
    "retag" and "keep" still work as aliases); "login" or "nologin" (kind
    "login"). A "tags" question is answered by DownloaderSession._apply_tag_answer(),
    except "replace", which downloads the track again through this function.

    The four steps are separate functions. Each returns the track's final
    result when the track ends there (done, failed or a question parked),
    or None (with what the next step needs) when the track goes on:
        1. _settle_existing_track()   already in the library?
        2. _download_to_staging()     yt-dlp into the staging folder
        3. _move_into_library()       to <library>/<Artist>/<Album>/, recorded
        4. _check_tags_with_acoustid()  only with an AcoustID key
    Called by: _download_track_safely(), which is how both download_tracks
    and the background downloader run it.
    """
    names = _TrackNames.of(task)
    if show_progress:
        safe_title = _clamp_text(names.title) or task.video_id
        print(f"  [{task.number}/{task.total}] {safe_title}", file=sys.stderr, flush=True)

    if answer == "nologin":
        return task.url, False, "not downloaded: you chose not to use a login", None

    existing = lib.lookup(task.video_id)
    if existing is not None and task.skip_existing:
        done = _settle_existing_track(task, lib, names, existing, mode=mode, answer=answer,
                                  answer_tags=answer_tags)
        if done is not None:
            return done

    failed, produced = _download_to_staging(task, staging, names, mode=mode, answer=answer)
    if failed is not None:
        return failed

    previous = lib.entry_copy(task.video_id)
    library_root = Path(task.library_root)
    dest = _category_paths(library_root, names.folder_artist, names.folder_album)
    made = tuple(p for p in (dest, dest.parent) if p != library_root and not p.exists())
    failed, final_path, backup = _move_into_library(task, lib, names, produced, replace_path=existing)
    if failed is not None:
        return failed

    undo = _MoveUndo(video_id=task.video_id, final_path=final_path, replace_path=existing,
                     backup=backup, previous=previous, made_folders=made)
    parked: Union[_TrackResult, str, None] = None
    try:
        lib.record(task.video_id, final_path, artist=names.artist, album=names.album, title=names.title)
        if task.verify_sidecar and final_path.is_file():
            parked = _check_tags_with_acoustid(task, lib, names, final_path, mode=mode)
    except BaseException:
        _undo_move(lib, undo)   # Ctrl-C or an error: the library goes back as it was
        raise
    if isinstance(parked, str):
        # The user chose "Replace" (option 4): undo this download, then download the track once more.
        _undo_move(lib, undo)
        return _download_track(task, lib, staging, mode=mode, answer="replace", show_progress=False)
    _finish_move(undo)
    if parked is not None:
        return parked
    _copy_note_to_track(task.video_id, library_root, final_path)
    return task.url, True, str(final_path), None


def _copy_note_to_track(video_id: str, library_root: Path, final_path: Path) -> None:
    """A song you have a note on was downloaded: write its archival copies, if you keep them.

    A copy that cannot be written is said as a warning; the download itself
    has succeeded and stays so. Called by: _download_track().
    """
    from .note_copies import update_copies   # only here: most downloads have no note
    try:
        done = update_copies(f"song:{video_id}", library_root, audio=final_path)
    except (OSError, YTMusicWrapperError) as exc:
        get_ui().say(f"Warning: your note's archival copy for {final_path.name} was not written: "
                     f"{_clamp_text(str(exc), 200)}", error=True)
        return
    if done:
        _trace("_copy_note_to_track", ", ".join(done))


def _names_as_tags(names: _TrackNames) -> dict[str, Any]:
    """The track's own values (YouTube's) in the shape the prompts use.

    Called by: _settle_existing_track(), _check_tags_with_acoustid().
    """
    return {"artist": names.artist, "album": names.album, "title": names.title,
            "track_number": names.track_number}


# Returned by _check_tags_with_acoustid() when the user picks "Replace" (option 4):
# _download_track() then downloads the track once more.
_DOWNLOAD_AGAIN = "download-again"


def _settle_existing_track(task: TrackTask, lib: "LibraryIndex", names: _TrackNames,
                           existing: Path, *, mode: str, answer: Optional[str],
                           answer_tags: Optional[dict[str, Any]] = None) -> Optional[_TrackResult]:
    """Step 1: the track is already in the library. Keep it, re-tag it, or (None) replace it.

    The choice comes from `answer` (a parked question answered), else from `mode`:
    "park" parks an "exists" question, "yes" keeps the file, "ask" asks
    (_prompt_redownload_action). The choices are "nothing" (keep the file), "youtube"
    (re-tag with YouTube's tags), "custom" (typed tags), "acoustid" (AcoustID's tags,
    read from the file) and "replace" (None: the download goes on and replaces the file).
    A parked answer is one of the same words (answers.MENU); "custom" also
    carries its typed tags in `answer_tags`.
    Returns the final result, or None for "replace".
    Called by: _download_track().
    """
    tags: Optional[dict[str, Any]] = None
    if answer is not None:
        action = answer
        if action == "login":
            # A login question was parked for this track, but a download that finished since has put the
            # file in the library: there is nothing left to log in for, so the file is kept as it is.
            action = "nothing"
        elif action not in ("nothing", "youtube", "custom", "replace", "acoustid"):
            raise RuntimeError(f"internal error: no such answer {answer!r}")
        if action == "custom":
            if answer_tags is None:
                raise RuntimeError("internal error: a custom answer came without its tags")
            tags = answer_tags
    elif mode == "park":
        _trace("_settle_existing_track",
               f"track {task.number} of {task.total}: already in the library, question parked")
        return (task.url, True, "waiting for your answer",
                Question("exists", {"path": str(existing)}))
    elif mode == "yes":
        action = "nothing"
    else:
        action, tags = _prompt_redownload_action(existing, _names_as_tags(names))
    _trace("_settle_existing_track",
           f"track {task.number} of {task.total}: already in the library, {action}")
    if action == "nothing":
        return task.url, True, f"skipped (kept {existing})", None
    if action == "replace":
        return None
    if action == "acoustid":
        sidecar = _sidecar_verify(existing)
        if not sidecar:
            return (task.url, False,
                    "AcoustID found no tags for this file, so it was not re-tagged", None)
        tags = tags_from_sidecar(sidecar, _names_as_tags(names))
    final_tags = tags if tags is not None else _names_as_tags(names)
    ok, msg = _retag_existing(
        existing, str(final_tags.get("artist") or ""), str(final_tags.get("album") or ""),
        str(final_tags.get("title") or ""), final_tags.get("track_number"), names.track_total,
    )
    if not ok:
        return task.url, False, msg, None
    lib.record(task.video_id, existing, artist=str(final_tags.get("artist") or ""),
               album=str(final_tags.get("album") or ""), title=str(final_tags.get("title") or ""))
    return task.url, True, f"retagged -> {existing}", None


def _download_to_staging(task: TrackTask, staging: Path, names: _TrackNames, *,
                         mode: str, answer: Optional[str]) -> tuple[Optional[_TrackResult], Path]:
    """Step 2: download into the staging folder.

    Returns (None, the downloaded file), or (the failed result, Path()).

    After a "login" answer the login sent with it is in task.cookie_source
    (your saved login, see DownloaderSession._resolve_question); without
    one, the browser login is used for this one track. A failure a login
    could fix (or an unrecognised one, which might be) is parked as a
    "login" question in "park" mode, unless a login was already used or
    YTMUSIC_NO_COOKIE_FALLBACK is set. An unrecognised error is tagged
    (_UNRECOGNISED_TAG) so failure lists show it too.
    Called by: _download_track().
    """
    cookie_source = task.cookie_source
    if answer == "login" and not cookie_source:
        cookie_source = _COOKIE_FALLBACK_BROWSER
        _trace("_download_to_staging", "you allowed the browser login for this track")
    _trace("_download_to_staging", f"track {task.number} of {task.total}: downloading")
    ok, produced, msg, _info = _download_one(
        task.url, staging, task.audio_format, audio_quality=task.audio_quality,
        keep_video=task.keep_video,
        cookie_source=cookie_source,
        artist=names.artist, album=names.album, title=names.title,
        track_number=names.track_number, track_total=names.track_total,
        ask_cookies=(mode == "ask" and sys.stdin.isatty()),
    )
    if ok and produced.is_file():
        return None, produced
    if ok:
        msg = _ToolMessage("yt-dlp produced no file")
    if (mode == "park" and answer is None and not task.cookie_source
            and not _env_flag("YTMUSIC_NO_COOKIE_FALLBACK")):
        problem = _login_problem(msg)
        if problem is not None:
            _trace("_download_to_staging",
                   f"track {task.number} of {task.total}: sign-in error, question parked")
            return (task.url, False, msg, Question(
                "login", {"reason": problem[0], "note": problem[1]})), Path()
    if _classify_error(msg)[0] == "unknown":
        msg = f"{_UNRECOGNISED_TAG} {msg}"
    else:
        residual = _residual_note(msg)
        if residual:
            msg = f"{msg} ({residual})"
    return (task.url, False, msg, None), Path()


def _tags_disagree(sidecar: dict[str, Any], names: _TrackNames) -> bool:
    """True when AcoustID's answer names another artist, album, title or track number.

    A field AcoustID left empty does not count; text is compared ignoring
    letter case and spaces at either end (_same_text).
    Called by: _check_tags_with_acoustid().
    """
    return bool(
        (sidecar.get("artist") and not _same_text(sidecar["artist"], names.artist))
        or (sidecar.get("album") and not _same_text(sidecar["album"], names.album))
        or (sidecar.get("title") and not _same_text(sidecar["title"], names.title))
        or (sidecar.get("track_number") is not None
            and sidecar["track_number"] != names.track_number)
    )


def _check_tags_with_acoustid(task: TrackTask, lib: "LibraryIndex", names: _TrackNames,
                              final_path: Path, *, mode: str) -> Union[_TrackResult, str, None]:
    """Step 4 (only with an AcoustID key): compare the tags with AcoustID's answer.

    When they disagree: "park" returns a "tags" question (the final result). "ask"
    asks which tags to keep (_prompt_conflict_resolution): "nothing" writes none and
    returns None; "replace" returns _DOWNLOAD_AGAIN, so the caller downloads the track
    once more; the other choices re-tag the file. "yes" leaves the file as downloaded.
    Returns None when the track is done as it is.
    Called by: _download_track().
    """
    sidecar = _sidecar_verify(final_path)
    if not sidecar:
        return None
    mismatch = _tags_disagree(sidecar, names)
    if mismatch and mode == "park":
        _trace("_check_tags_with_acoustid",
               f"track {task.number} of {task.total}: AcoustID disagrees, question parked")
        return task.url, True, str(final_path), Question("tags", {
            "path": str(final_path),
            "artist": _clamp_text(sidecar.get("artist") or ""),
            "album": _clamp_text(sidecar.get("album") or ""),
            "title": _clamp_text(sidecar.get("title") or ""),
        })
    if mismatch and mode == "ask":
        default_meta = _names_as_tags(names)
        choice, chosen = _prompt_conflict_resolution(default_meta, sidecar)
        if choice == "nothing":
            _trace("_check_tags_with_acoustid",
                   f"track {task.number} of {task.total}: conflict left as downloaded (option 1)")
            return None
        if choice == "replace":
            _trace("_check_tags_with_acoustid",
                   f"track {task.number} of {task.total}: downloading again (option 4)")
            return _DOWNLOAD_AGAIN
        if chosen is None:   # cannot happen: every other choice returns tags
            raise RuntimeError("internal error: the conflict prompt gave no tags for a re-tag")
        ca = _safe_metadata_value(chosen.get("artist") or names.artist)
        cb = _safe_metadata_value(chosen.get("album") or names.album)
        ct = _safe_metadata_value(chosen.get("title") or names.title)
        cn = chosen.get("track_number")
        if cn is None:
            cn = names.track_number
        ok, msg = _retag_existing(final_path, ca, cb, ct, cn, names.track_total)
        if ok:
            lib.record(task.video_id, final_path, artist=ca, album=cb, title=ct)
        else:
            note(f"  [sidecar] Re-tag failed: {msg}")
    return None


def _download_track_safely(task: TrackTask, lib: "LibraryIndex", staging: Path, *,
                           mode: str, answer: Optional[str] = None,
                           answer_tags: Optional[dict[str, Any]] = None,
                           show_progress: bool = False
                           ) -> tuple[str, bool, str, Optional[Question]]:
    """_download_track(), with any crash turned into a failed result for that track.

    Called by: download_tracks(), DownloaderSession._run_track().
    """
    try:
        return _download_track(task, lib, staging, mode=mode, answer=answer,
                               answer_tags=answer_tags, show_progress=show_progress)
    except Exception as exc:  # noqa: BLE001 - one track's crash must not stop the others; it is reported
        _trace("_download_track_safely", f"unexpected {type(exc).__name__}")
        return task.url, False, f"unexpected error ({type(exc).__name__}): {_clamp_text(str(exc), 200)}", None


def _drop_repeated_videos(tracks: list[tuple[str, str, str]]) -> tuple[list[tuple[str, str, str]], set[int]]:
    """Keep the first of each video ID. Returns (the list without repeats, the positions that were repeats).

    A playlist can list one video twice; two threads must not download it at once.
    Called by: download_tracks().
    """
    seen: set[str] = set()
    kept: list[tuple[str, str, str]] = []
    repeats: set[int] = set()
    for position, track in enumerate(tracks):
        if track[0] in seen:
            repeats.add(position)
        else:
            seen.add(track[0])
            kept.append(track)
    return kept, repeats


def download_tracks(tracks: list[tuple[str, str, str]], library_root: Path,
                    audio_format: str = "m4a", *,
                    artist_map: Optional[dict[str, str]] = None,
                    album_map: Optional[dict[str, str]] = None,
                    track_number_map: Optional[dict[str, int]] = None,
                    track_total: Optional[int] = None,
                    parallel: int = 1, skip_existing: bool = True,
                    keep_video: bool = False,
                    cookie_source: Optional[str] = None,
                    library: Optional["LibraryIndex"] = None,
                    verify_sidecar: bool = False,
                    show_progress: bool = True,
                    assume_yes: bool = False,
                    audio_quality: str = "auto",
                    podcast_ids: Optional[set[str]] = None) -> list[tuple[str, bool, str]]:
    """Download a list of tracks in THIS terminal and wait. One result per track.

    This is `download --wait`. Without --wait the same work is done by the
    background downloader (section 8b), which calls _download_track() itself.

        tracks             list of (video_id, url, title)
        artist_map ...     video_id -> artist / album / track number
        parallel           how many downloads run at once (--parallel)
        skip_existing      False for --no-skip-existing
        assume_yes         True for --yes: never ask anything
        verify_sidecar     True when an AcoustID key is configured
    A video listed twice is downloaded once; its repeat gets a "skipped" result.
    Ctrl-C cancels the tracks that have not started; those already running finish first.
    Files are written to a staging folder first and moved into place only
    when complete. Called by: commands_download._download_and_wait().
    """
    import concurrent.futures   # only here: it also loads `logging`, which other commands never need
    lib = library or LibraryIndex(library_root)
    parallel = max(1, min(parallel, _MAX_PARALLEL))
    mode = "yes" if assume_yes else "ask"
    sweep_leftovers(library_root)
    staging = _new_staging_dir(library_root)
    listed = tracks
    tracks, repeats = _drop_repeated_videos(listed)
    tasks = _build_tasks(
        tracks, library_root, audio_format, artist_map=artist_map,
        album_map=album_map, track_number_map=track_number_map,
        track_total=track_total, skip_existing=skip_existing,
        keep_video=keep_video, cookie_source=cookie_source,
        verify_sidecar=verify_sidecar, audio_quality=audio_quality, podcast_ids=podcast_ids,
    )

    def _run_safe(task: TrackTask) -> tuple[str, bool, str]:
        """Run one track and drop the question slot (only "park" mode fills it).

        Called by: download_tracks(), directly for one worker and through the thread pool for several.
        """
        url, ok, msg, _question = _download_track_safely(
            task, lib, staging, mode=mode, show_progress=show_progress)
        return url, ok, msg

    by_index: dict[int, tuple[str, bool, str]] = {}
    try:
        if parallel <= 1:
            for task in tasks:
                by_index[task.number] = _run_safe(task)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
                futures = {pool.submit(_run_safe, task): task.number for task in tasks}
                try:
                    for fut in concurrent.futures.as_completed(futures):
                        by_index[futures[fut]] = fut.result()
                except BaseException:
                    # Ctrl-C (or anything else) while waiting: tracks that have not started are
                    # cancelled. Without this the pool's exit would still run every queued track.
                    # Tracks already running cannot be stopped, so they finish before the staging
                    # folder is removed below.
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    results: list[tuple[str, bool, str]] = []
    task_number = 0                      # the number _build_tasks gave the track (1, 2, ... without the repeats)
    for position, (_vid, url, _title) in enumerate(listed):
        if position in repeats:
            results.append((url, True, "skipped (listed twice; downloaded once)"))
        else:
            task_number += 1
            results.append(by_index[task_number])
    return results
