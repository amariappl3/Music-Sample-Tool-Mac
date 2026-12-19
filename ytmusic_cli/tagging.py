"""ytmusic_cli/tagging.py: checking and fixing the tags of a downloaded track.

Overview: Beginner Guide, chapter "ytmusic_cli/tagging.py".
"""


import contextlib
import functools
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _acoustid, _FFMPEG_TIMEOUT, _LIBRARY_DEMUXERS, _MAX_PROMPT_INVALID,
    _SAFE_KEY_RE, _TRUSTED_FFMPEG,
    _TRUSTED_FPCALC, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_not_symlink, _resolve_tool,
    _safe_metadata_value, _trace, _unpredictable_sibling, _validate_prompt_input,
)
from .answers import MENU
from .constants import _ACOUSTID_IMPORT_ERROR
from .job_notes import note
from .secret_files import _acoustid_api_key, _acoustid_key_problem
from .ui import _PROMPT_LOCK


# ============================================================================
# 7. SIDECAR (AcoustID fingerprint verification)
# ============================================================================

@functools.lru_cache(maxsize=1)
def _say_acoustid_missing() -> None:
    """Say once per program run, loudly, that the pyacoustid library could not be loaded.

    AcoustID tag checks are then skipped for every download; the note gives the reason and the fix.
    Called by: _harden_acoustid(), _sidecar_fingerprint_lookup().
    """
    reason = _ACOUSTID_IMPORT_ERROR[0] if _ACOUSTID_IMPORT_ERROR else "the library is missing"
    note(f"  [sidecar] The pyacoustid library could not be loaded ({reason}). AcoustID tag checks "
         "are skipped. Install the locked libraries (see QUICK START.md), then start again.")


@functools.lru_cache(maxsize=1)
def _harden_acoustid() -> bool:
    """Make the acoustid library use HTTPS and a trusted fpcalc program.

    Returns True when the library's address is HTTPS (or it has none to
    change). False, with a warning, if it is still plain HTTP after trying:
    then no fingerprint is sent.
    Called by: _sidecar_fingerprint_lookup().
    """
    acoustid = _acoustid()
    if acoustid is None:
        _say_acoustid_missing()
        return False
    base = getattr(acoustid, "API_BASE_URL", "")
    if isinstance(base, str) and base.startswith("http://api.acoustid.org"):
        secure = "https://" + base[len("http://"):]
        try:
            setter = getattr(acoustid, "set_base_url", None)
            if callable(setter):
                setter(secure)
            else:
                acoustid.API_BASE_URL = secure
        except Exception as exc:  # noqa: BLE001 - any library change lands here; reported below
            _trace("_harden_acoustid", f"switching to HTTPS failed: {exc!r}")
    still = getattr(acoustid, "API_BASE_URL", "")
    if isinstance(still, str) and still.startswith("http://"):
        note("  [sidecar] The acoustid library could not be switched to HTTPS; "
             "AcoustID checks are skipped.")
        return False
    if "FPCALC" not in os.environ:
        with contextlib.suppress(YTMusicWrapperError):
            os.environ["FPCALC"] = _resolve_tool("fpcalc", _TRUSTED_FPCALC)
    return True


def _acoustid_ready() -> tuple[bool, str]:
    """(check downloads with AcoustID?, a note to show) for the download about to start.

    Without a key there is nothing to say: (False, ""). A key that was given
    but cannot be used, or a key the check cannot run with (no pyacoustid
    library, no trusted fpcalc), gives (False, the reason): said in the
    terminal or the window before the download starts, because the
    background downloader's own output is discarded. Checks only whether
    the library is installed; it is not imported here (commands stay fast).
    Called by: _cmd_download(), services.start_download(), DownloaderSession._offered_words(),
    _prompt_redownload_action_locked().
    """
    key, problem = _acoustid_api_key(), _acoustid_key_problem()
    if not key:
        return False, (f"AcoustID tag checks are off for this download: {problem}." if problem else "")
    missing = []
    if importlib.util.find_spec("acoustid") is None:
        missing.append("the pyacoustid library is not installed ("
                       "install it in your venv: pip install --require-hashes -r "
                       + ("requirements-macos.lock" if sys.platform == "darwin" else "requirements.lock") + ")")
    try:
        _resolve_tool("fpcalc", _TRUSTED_FPCALC)
    except YTMusicWrapperError:
        install = "brew install chromaprint" if sys.platform == "darwin" else "sudo apt install libchromaprint-tools"
        missing.append(f"no trusted fpcalc program was found (install: {install})")
    if missing:
        return False, ("an AcoustID key is set, but AcoustID tag checks are off for this download: "
                       + "; ".join(missing) + ".")
    return True, ""


def _sidecar_fingerprint_lookup(file_path: Path, api_key: str) -> Optional[dict[str, Any]]:
    """Fingerprint a file and ask AcoustID what recording it is.

    Returns {"artist", "album", "title", ...} for a confident match, else
    None. This sends the fingerprint (not the audio) to acoustid.org.

    Called by: _sidecar_verify().
    """
    acoustid = _acoustid()
    if acoustid is None:
        _say_acoustid_missing()
        return None
    if not _SAFE_KEY_RE.match(api_key):
        return None
    if not _harden_acoustid():          # never send a fingerprint over plain HTTP
        return None
    try:
        duration, fingerprint = acoustid.fingerprint_file(str(file_path))
    except acoustid.NoBackendError:
        note("  [sidecar] Chromaprint not found. Install: "
             + ("brew install chromaprint" if sys.platform == "darwin"
                else "sudo apt install libchromaprint-tools"))
        return None
    except acoustid.FingerprintGenerationError:
        note(f"  [sidecar] Could not fingerprint {file_path.name}")
        return None
    try:
        response = acoustid.lookup(api_key, fingerprint, duration,
                                   meta="recordings releasegroups")
    except acoustid.WebServiceError as exc:
        note(f"  [sidecar] AcoustID error: {exc}", secrets=(api_key,))
        return None
    if not isinstance(response, dict) or response.get("status") != "ok":
        return None
    # Every level of the answer is checked before it is read: a changed or
    # damaged answer means "no AcoustID check" (the track stays as YouTube
    # Music named it), never a crash that would mark a good download as
    # failed.
    results = response.get("results")
    best = results[0] if isinstance(results, list) and results else None
    if not isinstance(best, dict):
        if results:
            note("  [sidecar] AcoustID's answer could not be read; the tags stay as they are.",
                 secrets=(api_key,))
        return None
    score = best.get("score", 0.0)
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not score >= 0.5:
        return None                       # also refuses NaN (every comparison with NaN is False)
    recordings = best.get("recordings")
    rec = recordings[0] if isinstance(recordings, list) and recordings else None
    if not isinstance(rec, dict):
        return None
    artist = ""
    artists = rec.get("artists")
    if isinstance(artists, list) and artists and isinstance(artists[0], dict):
        artist = _clamp_text(_text(artists[0].get("name")))
    title = _clamp_text(_text(rec.get("title")))
    album = ""
    groups = rec.get("releasegroups")
    for rg in groups if isinstance(groups, list) else []:
        if isinstance(rg, dict) and _text(rg.get("title")):
            album = _clamp_text(_text(rg.get("title")))
            break
    return {
        "artist": artist, "album": album, "title": title,
        "track_number": None, "score": float(score), "source": "acoustid",
    }


def _text(value: Any) -> str:
    """`value` if it is text, else "" (AcoustID fields are read only as text).

    Called by: _sidecar_fingerprint_lookup().
    """
    return value if isinstance(value, str) else ""


def _sidecar_verify(file_path: Path) -> Optional[dict[str, Any]]:
    """Look a downloaded file up on AcoustID if a key is configured.

    Called by: _check_tags_with_acoustid(), download._settle_existing_track().
    """
    key = _acoustid_api_key()
    if not key:
        return None
    return _sidecar_fingerprint_lookup(file_path, key)


# Both prompts number their choices the same way. Options 1 to 4 always keep their
# numbers. Option 5 is listed only when AcoustID can run (pyacoustid installed and a
# key set), so turning it off never renumbers the others.
_CHOICE_NOTHING = "nothing"
_CHOICE_YOUTUBE = "youtube"
_CHOICE_CUSTOM = "custom"
_CHOICE_REPLACE = "replace"
_CHOICE_ACOUSTID = "acoustid"
_MENU_ROWS: tuple[tuple[str, str, str], ...] = tuple(
    (str(number), key, label) for number, (key, label, _needs) in enumerate(MENU, start=1))


def _menu_rows(acoustid_on: bool) -> tuple[tuple[str, str, str], ...]:
    """The rows to show: 1 to 4 always, 5 only when AcoustID can run.

    Called by: _prompt_conflict_resolution_locked(), _prompt_redownload_action_locked().
    """
    return _MENU_ROWS if acoustid_on else _MENU_ROWS[:4]


def _print_menu(rows: tuple[tuple[str, str, str], ...]) -> tuple[str, ...]:
    """Print the options; return their numbers, which the typed answer is checked against.

    Called by: _prompt_conflict_resolution_locked(), _prompt_redownload_action_locked().
    """
    print("\nOptions:")
    for number, _choice, label in rows:
        print(f"  [{number}] {label}")
    return tuple(number for number, _choice, _label in rows)


def _ask_custom_metadata(default: dict[str, Any]) -> dict[str, Any]:
    """Ask for the artist, album, title and track number; an empty answer keeps the default.

    Raises EOFError when input is closed, so the caller picks its own fallback.
    Called by: _prompt_conflict_resolution_locked(), _prompt_redownload_action_locked(),
    commands_download._ask_waiting_questions().
    """
    artist = _clamp_text(input(f"Artist [{default.get('artist', '')}]: ")) or _clamp_text(default.get("artist", ""))
    album = _clamp_text(input(f"Album [{default.get('album', '')}]: ")) or _clamp_text(default.get("album", ""))
    title = _clamp_text(input(f"Title [{default.get('title', '')}]: ")) or _clamp_text(default.get("title", ""))
    track_raw = _clamp_text(input(f"Track number [{default.get('track_number', '')}]: "), 16)
    track_number = (int(track_raw) if track_raw.isascii() and track_raw.isdecimal()
                    else default.get("track_number"))
    return {"artist": artist, "album": album, "title": title, "track_number": track_number}


def tags_from_sidecar(sidecar: dict[str, Any], default: dict[str, Any]) -> dict[str, Any]:
    """AcoustID's tags, keeping `default` for any field AcoustID left empty.

    The one place this mapping lives: the prompt and the re-tag path both use it.
    Called by: _prompt_conflict_resolution_locked(), download._settle_existing_track().
    """
    return {
        "artist": sidecar.get("artist") or default.get("artist", ""),
        "album": sidecar.get("album") or default.get("album", ""),
        "title": sidecar.get("title") or default.get("title", ""),
        "track_number": (sidecar.get("track_number") if sidecar.get("track_number") is not None
                         else default.get("track_number")),
    }


def _prompt_conflict_resolution(default: dict[str, Any],
                                sidecar: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]]]:
    """Ask what to do when AcoustID disagrees with YouTube, after a fresh download.

    Returns (choice, tags). See _prompt_conflict_resolution_locked().
    Called by: _check_tags_with_acoustid() (mode "ask" only).
    """
    with _PROMPT_LOCK:
        return _prompt_conflict_resolution_locked(default, sidecar)


def _prompt_conflict_resolution_locked(default: dict[str, Any],
                                       sidecar: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]]]:
    """The prompt itself. Returns (choice, tags).

    choice is "nothing", "youtube", "custom", "replace" or "acoustid". tags are the
    metadata to write; they are None for "nothing" and "replace", so no tags are written.
    No answer (Enter, end of input, too many wrong answers) is "nothing": the file is left as
    downloaded, the same as the already-downloaded prompt.
    This prompt only appears when AcoustID runs, so option 5 is always listed.
    Called by: _prompt_conflict_resolution().
    """
    print("\n" + "=" * 60)
    print("METADATA CONFLICT DETECTED")
    print("=" * 60)
    print("Default (YouTube / ytmusicapi):")
    for k in ("artist", "album", "title", "track_number"):
        print(f"  {k.replace('_', ' ').capitalize()}: {_safe_metadata_value(str(default.get(k, '(none)')))}")
    print(f"\nSidecar (AcoustID, score={sidecar.get('score', 'n/a')}):")
    for k in ("artist", "album", "title", "track_number"):
        print(f"  {k.replace('_', ' ').capitalize()}: {_safe_metadata_value(str(sidecar.get(k, '(none)')))}")
    rows = _menu_rows(acoustid_on=True)
    numbers = _print_menu(rows)
    choices = {number: choice for number, choice, _label in rows}
    invalid = 0
    while True:
        try:
            raw = input(f"Choice [{'/'.join(numbers)}]: ")
        except EOFError:
            print("(no input; keeping the file as downloaded)", file=sys.stderr)
            return _CHOICE_NOTHING, None
        if raw == "":
            print("(empty input; keeping the file as downloaded)", file=sys.stderr)
            return _CHOICE_NOTHING, None
        number = _validate_prompt_input(raw, numbers)
        if number is None:
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print("(too many invalid answers; keeping the file as downloaded)", file=sys.stderr)
                return _CHOICE_NOTHING, None
            print(f"Please enter {', '.join(numbers[:-1])}, or {numbers[-1]}.")
            continue
        invalid = 0
        choice = choices[number]
        if choice in (_CHOICE_NOTHING, _CHOICE_REPLACE):
            return choice, None
        if choice == _CHOICE_YOUTUBE:
            return choice, default
        if choice == _CHOICE_ACOUSTID:
            return choice, tags_from_sidecar(sidecar, default)
        try:
            return choice, _ask_custom_metadata(default)
        except EOFError:
            print("(no input; keeping the file as downloaded)", file=sys.stderr)
            return _CHOICE_NOTHING, None


def _prompt_redownload_action(path: Path,
                              default: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]]]:
    """Ask what to do with a track that is already in the library.

    Returns (choice, tags). See _prompt_redownload_action_locked().
    Called by: _settle_existing_track() (mode "ask" only).
    """
    with _PROMPT_LOCK:
        return _prompt_redownload_action_locked(path, default)


def _prompt_redownload_action_locked(path: Path,
                                     default: dict[str, Any]) -> tuple[str, Optional[dict[str, Any]]]:
    """The prompt itself. Returns (choice, tags).

    choice is "nothing" (keep the file), "youtube" (re-tag with `default`, which holds
    YouTube's values), "custom" (tags typed in), "replace" (download again) or "acoustid"
    (tags None: the caller asks AcoustID about the file). Option 5 is listed only when
    AcoustID can run (_acoustid_ready()).
    Called by: _prompt_redownload_action().
    """
    print("\n" + "=" * 60)
    print("TRACK ALREADY DOWNLOADED")
    print("=" * 60)
    print(f"  File: {path}")
    rows = _menu_rows(acoustid_on=_acoustid_ready()[0])
    numbers = _print_menu(rows)
    choices = {number: choice for number, choice, _label in rows}
    invalid = 0
    while True:
        try:
            raw = input(f"Choice [{'/'.join(numbers)}]: ")
        except EOFError:
            print("(no input; keeping the existing file)", file=sys.stderr)
            return _CHOICE_NOTHING, None
        if raw == "":
            print("(empty input; keeping the existing file)", file=sys.stderr)
            return _CHOICE_NOTHING, None
        number = _validate_prompt_input(raw, numbers)
        if number is None:
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print("(too many invalid answers; keeping the existing file)", file=sys.stderr)
                return _CHOICE_NOTHING, None
            print(f"Please enter {', '.join(numbers[:-1])}, or {numbers[-1]}.")
            continue
        invalid = 0
        choice = choices[number]
        if choice == _CHOICE_YOUTUBE:
            return choice, default
        if choice in (_CHOICE_NOTHING, _CHOICE_REPLACE, _CHOICE_ACOUSTID):
            return choice, None
        try:
            return choice, _ask_custom_metadata(default)
        except EOFError:
            print("(no input; keeping the existing file)", file=sys.stderr)
            return _CHOICE_NOTHING, None


def _retag_existing(path: Path, artist: str, album: str, title: str,
                    track_number: Optional[int], track_total: Optional[int]) -> tuple[bool, str]:
    """Rewrite a file's tags in place with ffmpeg. Returns (ok, message).

    ffmpeg writes a copy next to the file, which then replaces the original.

    Called by: _settle_existing_track(), _check_tags_with_acoustid(),
    DownloaderSession._apply_tag_answer().
    """
    artist = _safe_metadata_value(artist)
    album = _safe_metadata_value(album)
    title = _safe_metadata_value(title)
    track_value = ""
    if track_number is not None:
        track_value = (
            f"{track_number}/{track_total}"
            if track_total and track_total >= track_number
            else str(track_number)
        )
    try:
        ffmpeg = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    except YTMusicWrapperError as exc:
        return False, f"retag failed: {exc}"
    tmp = _unpredictable_sibling(path, "retag")
    _ensure_not_symlink(tmp, "retag temp file")
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file",
        "-format_whitelist", _LIBRARY_DEMUXERS, "-n", "-i", f"file:{path}",
        "-metadata", f"artist={artist}",
        "-metadata", f"album={album}",
        "-metadata", f"title={title}",
    ]
    if track_value:
        cmd += ["-metadata", f"track={track_value}"]
    cmd += ["-c", "copy", f"file:{tmp}"]
    try:
        subprocess.run(cmd, check=True, capture_output=True, shell=False,
                       timeout=_FFMPEG_TIMEOUT)
        shutil.move(str(tmp), str(path))
        return True, "retagged"
    except subprocess.CalledProcessError as exc:
        detail = _clamp_text((exc.stderr or b"").decode("utf-8", "replace"), 300)
        return False, f"retag failed (ffmpeg exit {exc.returncode}): {detail}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"retag failed: {exc}"
    finally:
        # Every way out (an error, a timeout, Ctrl-C) removes the temporary copy. After a
        # successful move there is nothing left at that name, so this does nothing.
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
