"""ytmusic_cli/commands_album.py: finding and completing an album's tracks (section 14).

An album lookup can come back with tracks missing (YouTube Music hides some
from a signed-out request, or lists a row with no video ID). This module
looks the album up, fills gaps from files you already downloaded, offers a
signed-in lookup, and completes what is still missing the way you choose
(--album-fill playlist, loose, versions, search or none). It is used by the
`queue add` and `download` commands (commands_queue.py, commands_download.py).

Overview: Beginner Guide, chapter "ytmusic_cli/commands_album.py".
"""


import contextlib
import difflib
import os
from pathlib import Path
from typing import Optional

from .constants import _ALBUM_FILL_MODES, _LOOSE_TITLE_RATIO, PROG, YTMusicWrapperError
from .hardening import _clamp_text, _trace
from .models import AlbumResolution
from .storage import _first_artist_name, _match_playlist_row, _normalize_title_for_match, LibraryIndex
from .downloader_state import _notice_set
from .cookie_files import _saved_auth_file
from .ui import _PROMPT_LOCK, get_ui
from .ytmusic_api import YouTubeMusic


def _say_library_fill(report: AlbumResolution, filled: int) -> None:
    """Say how many album tracks came from your library (_fill_from_library), if any.

    Called by: _album_report().
    """
    if filled:
        get_ui().say(f"  album '{report.title}': {filled} track(s) YouTube Music gave no "
                     "video ID for are in your library; using your downloaded file(s).")


def _report_album_shortfall(report: AlbumResolution) -> None:
    """Print the "resolved N of M tracks" line when tracks are missing.

    Called by: _album_report().
    """
    message = report.shortfall_message()
    if message:
        get_ui().say(message, error=True)


def _album_login() -> tuple[str, str, Optional[str]]:
    """Which sign-in a signed-in album lookup would use: (kind, words for it, value).

        ("login", "your saved login 'yt' (keyring, ...)", "keyring:yt")  your saved
              login from `cookies login`, `cookies use` or the window (for
              downloads, else for playback); a browser name does not count
        ("auth", "your auth file (/path)", "/path")    `cookies auth FILE`
        ("", "", None)                                 neither is saved
    Your saved login comes first: the same sign-in as streaming and
    downloading, so no separate browser.json is needed.
    Called by: _album_report(), _say_album_notes().
    """
    from .cookie_files import _describe_cookie_text, _parse_cookie_source
    from .signin import _saved_login
    for context in ("download", "mpv"):
        saved = _saved_login(context)
        if saved is None:
            continue
        try:
            kind, _value = _parse_cookie_source(saved)
        except YTMusicWrapperError as exc:
            get_ui().say(f"Note: the saved {context} login setting cannot be read ({exc}); "
                         "it is ignored.", error=True)
            continue
        if kind in ("keyring", "profile", "file"):
            return "login", f"your {_describe_cookie_text(saved)}", saved
    auth = _saved_auth_file()
    if auth:
        return "auth", f"your auth file ({auth})", auth
    return "", "", None


def _artist_matches(wanted: list[str], have: str) -> bool:
    """True if the downloaded track's artist is one of the album's artists.

    `wanted` are the names YouTube Music gave (the track's, the album's).
    Names are compared like titles, as whole words: "J. Cole" also matches
    a download credited "J. Cole, Kendrick Lamar", but "Cole" never
    matches "Coleman". An empty name matches nothing.
    Called by: _fill_from_library().
    """
    have_norm = f" {_normalize_title_for_match(have)} "
    for name in wanted:
        norm = _normalize_title_for_match(name)
        if norm and f" {norm} " in have_norm:
            return True
    return False


def _fill_from_library(yt: YouTubeMusic, report: AlbumResolution) -> int:
    """Fill missing album tracks with files you already downloaded. -> how many

    YouTube Music sometimes lists a track but gives no video ID for it
    (Premium-only, or hidden from a signed-out lookup). A file in your
    library is used when the library's record of it has the same album,
    the same title, and one of the album's artists (_artist_matches). This
    needs no network and opens no login, so it runs before any sign-in is
    offered. Each file is checked with LibraryIndex.lookup (inside your
    library, still on disk) and used once; with several copies of one
    title, the newest download wins. Called by: _album_report().
    """
    missing = report.missing_slots()
    if not missing or not report.title:
        return 0
    library = LibraryIndex(Path(yt.library_root))
    candidates = library.album_entries(report.title)
    if not candidates:
        return 0
    used = {vid for vid in report.slots if vid is not None}
    filled = 0
    for i in missing:
        title = report.slot_titles[i] if i < len(report.slot_titles) else ""
        want_title = _normalize_title_for_match(title)
        if not want_title:
            continue
        artist = report.slot_artists[i] if i < len(report.slot_artists) else ""
        wanted = [name for name in (artist, report.album_artist) if name]
        for vid, entry in candidates:
            if (vid in used or _normalize_title_for_match(entry.get("title")) != want_title
                    or not _artist_matches(wanted, entry.get("artist") or "")):
                continue
            if library.lookup(vid) is None:
                continue
            report.slots[i] = vid
            used.add(vid)
            filled += 1
            break
    if filled:
        yt._rebuild_album_rows(report)
        report.unavailable_rows = min(report.unavailable_rows, len(report.missing_slots()))
    _trace("_fill_from_library", f"'{report.title}': {filled} of {len(missing)} missing track(s) "
                                 f"from {len(candidates)} library record(s) of this album")
    return filled


def _album_report(yt: YouTubeMusic, target: str) -> tuple[YouTubeMusic, AlbumResolution]:
    """Look an album up signed out; if YouTube Music hides tracks from that, offer a signed-in lookup.

    Anonymous first: the lookup is signed out. Tracks it gives no video ID
    for are then looked for in your library,
    and the "resolved N of M tracks" line is shown for what is still
    missing (_report_album_shortfall). Only when YouTube Music marks rows
    unavailable to that signed-out request, some are still missing, a sign-in is saved
    (_album_login: your saved login, else your auth file) and a person can
    answer, you are asked whether to look the album up again signed in. A
    saved keyring login asks its password then; its cookies become
    ytmusicapi's sign-in in memory only (signin._ytmusic_login_headers).
    The signed-in result is kept only if it resolved more tracks.
    Returns (the client to use from here on, the album report): the
    signed-in client only when its result was kept, so filling the
    remaining gaps by search is signed in too.
    Called by: _resolve_queue_target(), _collect_download() (commands_download).
    """
    report = yt.resolve_album_report(target)
    _say_library_fill(report, _fill_from_library(yt, report))
    _report_album_shortfall(report)
    if not report.unavailable_rows or not report.missing_slots() or getattr(yt, "_authed", False):
        return yt, report
    kind, words, value = _album_login()
    ui = get_ui()
    if value is None or not ui.interactive():
        return yt, report
    with _PROMPT_LOCK:
        choice = ui.choose(
            f"YouTube Music hides {report.unavailable_rows} track(s) of this album from a "
            f"signed-out lookup.\nLook the album up again signed in, with {words}?",
            ["Yes, look it up signed in", "No, keep the signed-out result"],
            on_no_answer="keeping the signed-out result")
    if choice != 0:
        _trace("_album_report", "tracks hidden signed out: you kept the signed-out result")
        return yt, report
    try:
        if kind == "login":
            from .signin import _ytmusic_login_headers
            signed_in = YouTubeMusic(auth_headers=_ytmusic_login_headers(value),
                                     use_tracker=yt._use_tracker, library_root=str(yt.library_root))
        else:
            signed_in = YouTubeMusic(auth=value, use_tracker=yt._use_tracker,
                                     library_root=str(yt.library_root))
        again = signed_in.resolve_album_report(target)
        from_library = _fill_from_library(signed_in, again)
    except YTMusicWrapperError as exc:
        ui.say(f"  The signed-in lookup failed: {exc} Keeping the signed-out result.", error=True)
        return yt, report
    total = again.track_count or len(again.slots)
    if len(again.rows) <= len(report.rows):
        ui.say(f"  Signed in, YouTube Music gave {len(again.rows)} of {total} tracks (signed "
               f"out: {len(report.rows)}); keeping the signed-out result.", error=True)
        _trace("_album_report", "signed-in lookup found no more tracks")
        return yt, report
    ui.say(f"  Signed in: {len(again.rows)} of {total} tracks resolved "
           f"(signed out: {len(report.rows)}).", error=True)
    _say_library_fill(again, from_library)
    _report_album_shortfall(again)
    _trace("_album_report", "signed-in lookup found more tracks: using it")
    return signed_in, again


def _album_loose_plan(report: AlbumResolution) -> dict[int, tuple[str, str, str]]:
    """Plan --album-fill loose: missing position -> (video_id, how, title).

    For each missing track: the same title, else the single most similar
    title (80% or more), else the row at the same position when the
    playlist and the album have the same length. Nothing is changed here.

    Called by: _complete_album().
    """
    rows = report.playlist_rows
    used = {vid for vid in report.slots if vid is not None}
    titles = {str(r["videoId"]): _clamp_text(r.get("title") or "") for r in rows}
    same_length = len(rows) == len(report.slots)
    plan: dict[int, tuple[str, str, str]] = {}
    for i in report.missing_slots():
        wanted = report.slot_titles[i]
        choice: Optional[tuple[str, str]] = None
        match, _how = _match_playlist_row(wanted, report.slot_numbers[i], rows)
        if match is not None and str(match["videoId"]) not in used:
            choice = (str(match["videoId"]), "same title")
        norm = _normalize_title_for_match(wanted)
        if choice is None and norm:
            scored = sorted(
                ((difflib.SequenceMatcher(None, norm, _normalize_title_for_match(r.get("title"))).ratio(),
                  str(r["videoId"])) for r in rows if str(r["videoId"]) not in used),
                reverse=True,
            )
            if (scored and scored[0][0] >= _LOOSE_TITLE_RATIO
                    and (len(scored) == 1 or scored[1][0] < scored[0][0])):
                choice = (scored[0][1], f"similar title, {scored[0][0]:.0%}")
        if choice is None and same_length:
            vid = str(rows[i]["videoId"])
            if vid not in used:
                choice = (vid, "same position")
        if choice is not None:
            used.add(choice[0])
            plan[i] = (choice[0], choice[1], titles.get(choice[0], ""))
    return plan


def _album_fill_mode(requested: Optional[str]) -> str:
    """Pick the fill mode: --album-fill, else YTMUSIC_ALBUM_FILL, else "ask".

    Called by: _complete_album().
    """
    if requested:
        return requested
    env = os.environ.get("YTMUSIC_ALBUM_FILL", "").strip().lower()
    if env in _ALBUM_FILL_MODES:
        return env
    if env:
        get_ui().say(f"Warning: YTMUSIC_ALBUM_FILL={env!r} is not one of "
              f"{', '.join(_ALBUM_FILL_MODES)}; using 'ask'.", error=True)
    return "ask"


def _prompt_album_fill(report: AlbumResolution,
                       plan: dict[int, tuple[str, str, str]]) -> str:
    """Show the "how should the missing tracks be filled?" menu.

    Only choices that can do something are listed. Returns the mode name.

    Called by: _complete_album().
    """
    missing = len(report.missing_slots())
    options: list[tuple[str, str]] = []
    if report.playlist_rows:
        options.append(("playlist",
                        f"Use the album's playlist as the track list: "
                        f"{len(report.playlist_rows)} track(s) (what YouTube Music "
                        f"plays for this album)"))
    if plan:
        options.append(("loose", f"Fill only the gaps from the playlist, loosely: "
                                 f"{len(plan)} of {missing} gap(s), as previewed above"))
    if missing and report.other_versions:
        labels = ", ".join(sorted({lab for _b, _t, lab in report.other_versions if lab})) or "other"
        options.append(("versions", f"Fill the gaps from another release of this album "
                                    f"({len(report.other_versions)} found: {labels})"))
    if missing:
        options.append(("search", f"Search YouTube Music for each missing track "
                                  f"({missing} search(es))"))
    options.append(("none", f"Keep the {len(report.rows)} track(s) that resolved"))
    with _PROMPT_LOCK:
        picked = get_ui().choose("How should the missing album tracks be filled?",
                                 [text for _mode, text in options],
                                 on_no_answer="keeping the tracks that resolved")
    return "none" if picked is None else options[picked][0]


def _say_album_notes(yt: YouTubeMusic, report: AlbumResolution) -> None:
    """Tell the user why part of the album could not be read, before any fill.

    Two notes: the album playlist's own note, and (for a signed-out lookup)
    how many rows YouTube marks unavailable and how a login may help.
    Called by: _complete_album().
    """
    if report.playlist_note:
        get_ui().say(f"  album playlist: {report.playlist_note}", error=True)
    if report.unavailable_rows and not getattr(yt, "_authed", False):
        if _album_login()[2] is None:
            get_ui().say(f"  {report.unavailable_rows} album row(s) are marked unavailable to "
                         "this signed-out request. Signing in often makes them available: sign "
                         f"in once with `{PROG} cookies login` (or the window's Logins tab) and "
                         "save the login, and you are offered a signed-in lookup next time; "
                         "or pass --auth FILE. Otherwise `--album-fill playlist` is usually "
                         "the only mode that can fill them.", error=True)


def _show_loose_plan(report: AlbumResolution, plan: dict[int, tuple[str, str, str]]) -> None:
    """Show the playlist rows that would fill the missing tracks, before the menu.

    Called by: _complete_album().
    """
    if not plan:
        return
    get_ui().say("  Loose matches the playlist offers for the missing rows:", error=True)
    for i, (_vid, how, pl_title) in sorted(plan.items()):
        get_ui().say(f"    #{i + 1:<3} {report.slot_titles[i] or '(no title)'}  ->  "
              f"{pl_title or '(no title)'}   [{how}]", error=True)


def _fill_from_playlist(report: AlbumResolution) -> bool:
    """--album-fill playlist: use the album playlist as the track list.

    Returns False (and says why) when the playlist has no usable tracks.
    Called by: _complete_album().
    """
    if not report.playlist_rows:
        get_ui().say("  --album-fill playlist: the album playlist has no usable tracks; "
              "keeping what resolved.", error=True)
        return False
    rows = report.playlist_rows
    report.slot_titles = [_clamp_text(r.get("title") or "") for r in rows]
    report.slot_numbers = list(range(1, len(rows) + 1))
    report.slot_artists = [_first_artist_name(r) for r in rows]
    report.slots = [str(r["videoId"]) for r in rows]
    return True


def _fill_loosely(report: AlbumResolution, plan: dict[int, tuple[str, str, str]]) -> bool:
    """--album-fill loose: fill the gaps from the playlist rows in `plan`.

    Returns False (and says why) when no playlist row matched a missing track.
    Called by: _complete_album().
    """
    if not plan:
        get_ui().say("  --album-fill loose: no playlist row could be matched to the "
              "missing tracks; keeping what resolved.", error=True)
        return False
    for i, (vid, _how, _title) in plan.items():
        report.slots[i] = vid
    return True


def _fill_from_versions(yt: YouTubeMusic, report: AlbumResolution) -> bool:
    """--album-fill versions: fill the gaps from other releases of the album.

    Returns False (and says why) when YouTube Music lists no other release.
    Called by: _complete_album().
    """
    if not report.other_versions:
        get_ui().say("  --album-fill versions: YouTube Music lists no other release of this "
              "album; keeping what resolved.", error=True)
        return False
    yt.fill_from_other_versions(report)
    return True


def _fill_by_search(yt: YouTubeMusic, report: AlbumResolution) -> None:
    """--album-fill search: look for each missing track by name.

    Stops at the first search FAILURE (network, timeout, budget):
    find_album_track() already retried 3 times, so the next search would very
    likely fail the same way. "No match" is not a failure; that row is
    skipped and the loop goes on. When nothing was found but the album's own
    playlist has rows, it points at --album-fill playlist.
    Called by: _complete_album().
    """
    used = {vid for vid in report.slots if vid is not None}
    filled_by_search = 0
    for i in report.missing_slots():
        title = report.slot_titles[i]
        found, how = yt.find_album_track(title, report.slot_artists[i] or report.album_artist,
                                         report.title, used)
        if found is None:
            get_ui().say(f"    #{i + 1:<3} {title or '(no title)'}: not found - {how}", error=True)
            if how.startswith("search failed"):
                get_ui().say("    (stopping: the search is failing; the rest were "
                      "not tried)", error=True)
                break
            continue
        report.slots[i] = found.id
        used.add(found.id)
        filled_by_search += 1
        where = f" from '{found.album}'" if found.album else ""
        get_ui().say(f"    #{i + 1:<3} {title}: {found.id}{where} [{how}]", error=True)
    if filled_by_search == 0 and report.playlist_rows:
        get_ui().say(f"    (search filled nothing; `--album-fill playlist` can "
              f"still fill {len(report.playlist_rows)} from the album's own "
              f"playlist, which YouTube Music serves even when the "
              f"individual tracks are missing from search)", error=True)


def _complete_album(yt: YouTubeMusic, report: AlbumResolution, requested: Optional[str],
                    *, interactive: bool) -> AlbumResolution:
    """Fill an album's missing tracks in the way the user chose.

        requested     the --album-fill value, or None
        interactive   True when a menu may be shown
    Modes: playlist (use the album playlist as the track list), loose
    (_album_loose_plan), versions (fill_from_other_versions), search
    (find_album_track per gap), none. Ends by rebuilding report.rows.
    When a fill is needed but no menu is possible (no terminal, or --yes),
    it sets the "albumfill" banner (_notice_set) for the next command.
    Called by: commands_download._collect_download(), commands_queue._resolve_queue_target().
    """
    if not report.needs_fill():
        return report
    _say_album_notes(yt, report)
    mode = _album_fill_mode(requested)
    plan = _album_loose_plan(report) if report.playlist_rows else {}
    if mode == "ask" and not interactive:
        get_ui().say("  To fill the gaps, rerun with --album-fill playlist, loose, versions or "
              "search (or run it in a terminal to choose from a menu).", error=True)
        with contextlib.suppress(YTMusicWrapperError):
            _notice_set("albumfill", True)
        _trace("_complete_album", "no menu possible: the album-fill banner is set for the next command")
        return report
    if mode == "ask":
        _show_loose_plan(report, plan)
        mode = _prompt_album_fill(report, plan)
    before = len(report.rows)
    _trace("_complete_album", f"fill mode: {mode}")
    if mode == "playlist":
        applied = _fill_from_playlist(report)
    elif mode == "loose":
        applied = _fill_loosely(report, plan)
    elif mode == "versions":
        applied = _fill_from_versions(yt, report)
    elif mode == "search":
        _fill_by_search(yt, report)
        applied = True
    else:
        return report
    if not applied:
        return report
    yt._rebuild_album_rows(report)
    total = report.track_count or len(report.slots)
    get_ui().say(f"  album '{report.title}': {len(report.rows)} of {total} tracks after "
          f"--album-fill {mode} (was {before}).", error=True)
    return report
