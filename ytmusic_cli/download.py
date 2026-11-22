"""ytmusic_cli/download.py: downloading with yt-dlp.

yt-dlp postprocessors (built on first use), the AcoustID fingerprint
check (sidecar), downloading one track, the login question (403, age
check ...), listing a playlist with yt-dlp, and many tracks at once (--wait).

Sections in this file (same numbers as in 12.2.1):
    6. YT-DLP POSTPROCESSORS
    7. SIDECAR (AcoustID fingerprint verification)
    8. DOWNLOAD (yt-dlp wrapper)
"""


import contextlib
import functools
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _acoustid, _AUDIO_EXTS, _FFMPEG_TIMEOUT, _MAX_PARALLEL, _MAX_PROMPT_INVALID,
    _MIN_MPV_VERSION, _MIN_YTDLP_VERSION, _RAW_ID_RE, _SAFE_KEY_RE, _TRUSTED_FFMPEG,
    _TRUSTED_FPCALC, _TRUSTED_MPV, _UNSAFE_FS_CHARS, _yt_dlp, BASE_URL, FALLBACK_ALBUM,
    FALLBACK_ARTIST, YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _ensure_not_symlink, _env_flag, _is_valid_id, _new_staging_dir, _resolve_tool,
    _safe_metadata_value, _ToolMessage, _trace, _validate_prompt_input, _version_tuple,
    _ytdlp_isolated, extract_id,
)
from .ui import get_ui
from .secret_files import _acoustid_api_key
from .storage import _normalize_category, _true_category, LibraryIndex
from .cookie_files import _cookie_copy, _ydl_cookie_opts


# ============================================================================
# 6. YT-DLP POSTPROCESSORS
# ============================================================================

# These two classes extend yt-dlp, so they can only be defined once yt-dlp is
# imported. _postprocessor_classes() builds them on first use (13.0.0), so
# yt-dlp is not imported by commands that never download.
@functools.lru_cache(maxsize=1)
def _postprocessor_classes() -> tuple[Any, Any]:
    """Return (_SanitizeTitlePP, _LiteralMetadataPP), or (None, None) without yt-dlp.

    Called by: _download_once().
    """
    yt_dlp = _yt_dlp()
    if yt_dlp is None:
        return None, None

    class _SanitizeTitlePP(yt_dlp.postprocessor.PostProcessor):  # type: ignore[name-defined]  # yt-dlp is loaded at run time
        """yt-dlp plugin step: make the title safe for a file name."""
        _LOOKALIKES = {
            "\uFF0A": "*", "\uFF1A": ":", "\uFF1F": "?",
            "\uFF02": '"', "\uFF5C": "|",
        }

        def run(self, information):
            """Replace look-alike and unsafe characters in the title."""
            title = information.get("title")
            if isinstance(title, str):
                for bad, good in self._LOOKALIKES.items():
                    title = title.replace(bad, good)
                information["title"] = _UNSAFE_FS_CHARS.sub("_", title)
            return [], information


    class _LiteralMetadataPP(yt_dlp.postprocessor.PostProcessor):  # type: ignore[name-defined]  # yt-dlp is loaded at run time
        """yt-dlp plugin step: force our own artist/album/title/track tags."""
        def __init__(self, downloader, values):
            """Remember the tag values to write (`values`: tag name -> text)."""
            super().__init__(downloader)
            self._values = {f"meta_{k}": _safe_metadata_value(v) for k, v in values.items()}

        def run(self, information):
            """Copy the remembered tags into yt-dlp's info for the tagging step."""
            for key, value in self._values.items():
                if value:
                    information[key] = value
            return [], information

    return _SanitizeTitlePP, _LiteralMetadataPP


# ============================================================================
# 7. SIDECAR (AcoustID fingerprint verification)
# ============================================================================

@functools.lru_cache(maxsize=1)
def _harden_acoustid() -> bool:
    """Make the acoustid library use HTTPS and a trusted fpcalc program.

    Returns True when the library's address is HTTPS (or it has none to
    change). False, with a warning, if it is still plain HTTP after trying:
    then no fingerprint is sent (13.0.0; 12.2.1 hid that failure).
    Called by: _sidecar_fingerprint_lookup().
    """
    acoustid = _acoustid()
    if acoustid is None:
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
        print("  [sidecar] The acoustid library could not be switched to HTTPS; "
              "AcoustID checks are skipped.", file=sys.stderr)
        return False
    if "FPCALC" not in os.environ:
        with contextlib.suppress(YTMusicWrapperError):
            os.environ["FPCALC"] = _resolve_tool("fpcalc", _TRUSTED_FPCALC)
    return True


def _sidecar_fingerprint_lookup(file_path: Path, api_key: str) -> Optional[dict[str, Any]]:
    """Fingerprint a file and ask AcoustID what recording it is.

    Returns {"artist", "album", "title", ...} for a confident match, else
    None. This sends the fingerprint (not the audio) to acoustid.org.

    Called by: _sidecar_verify().
    """
    acoustid = _acoustid()
    if acoustid is None or not _SAFE_KEY_RE.match(api_key):
        return None
    if not _harden_acoustid():          # never send a fingerprint over plain HTTP
        return None
    try:
        duration, fingerprint = acoustid.fingerprint_file(str(file_path))
    except acoustid.NoBackendError:
        print("  [sidecar] Chromaprint not found. Install: sudo apt install libchromaprint-tools", file=sys.stderr)
        return None
    except acoustid.FingerprintGenerationError:
        print(f"  [sidecar] Could not fingerprint {file_path.name}", file=sys.stderr)
        return None
    try:
        response = acoustid.lookup(api_key, fingerprint, duration,
                                   meta="recordings releasegroups")
    except acoustid.WebServiceError as exc:
        print(f"  [sidecar] AcoustID error: {exc}", file=sys.stderr)
        return None
    if not isinstance(response, dict) or response.get("status") != "ok":
        return None
    results = response.get("results") or []
    if not results:
        return None
    best = results[0]
    score = best.get("score", 0.0)
    if not isinstance(score, (int, float)) or score < 0.5:
        return None
    recordings = best.get("recordings") or []
    if not recordings:
        return None
    rec = recordings[0]
    artist = ""
    artists = rec.get("artists") or []
    if artists and isinstance(artists[0], dict):
        artist = _clamp_text(artists[0].get("name") or "")
    title = _clamp_text(rec.get("title") or "")
    album = ""
    for rg in rec.get("releasegroups") or []:
        if isinstance(rg, dict) and rg.get("title"):
            album = _clamp_text(rg["title"])
            break
    return {
        "artist": artist, "album": album, "title": title,
        "track_number": None, "score": float(score), "source": "acoustid",
    }


def _sidecar_verify(file_path: Path) -> Optional[dict[str, Any]]:
    """Look a downloaded file up on AcoustID if a key is configured.

    Called by: _download_track().
    """
    key = _acoustid_api_key()
    if not key:
        return None
    return _sidecar_fingerprint_lookup(file_path, key)


# Only one question may be on screen at a time, even with --parallel.
_PROMPT_LOCK = threading.Lock()


def _prompt_conflict_resolution(default: dict[str, Any], sidecar: dict[str, Any]) -> dict[str, Any]:
    """Ask which tags to keep when AcoustID disagrees with YouTube.

    Takes _PROMPT_LOCK so parallel downloads ask one question at a time.

    Called by: _download_track() (mode "ask" only).
    """
    with _PROMPT_LOCK:
        return _prompt_conflict_resolution_locked(default, sidecar)


def _prompt_conflict_resolution_locked(default: dict[str, Any], sidecar: dict[str, Any]) -> dict[str, Any]:
    """The prompt itself: 1 = YouTube's tags, 2 = AcoustID's, 3 = type your own.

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
    print("\nOptions:")
    print("  [1] Use YouTube's metadata")
    print("  [2] Use AcoustID's metadata")
    print("  [3] Enter custom metadata")
    invalid = 0
    while True:
        try:
            raw = input("Choice [1/2/3]: ")
        except EOFError:
            print("(no input; using YouTube's metadata)", file=sys.stderr)
            return default
        if raw == "":
            print("(empty input; using YouTube's metadata)", file=sys.stderr)
            return default
        choice = _validate_prompt_input(raw, ("1", "2", "3"))
        if choice is None:
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print(
                    "(too many invalid answers; using YouTube's metadata)",
                    file=sys.stderr,
                )
                return default
            print("Please enter 1, 2, or 3.")
            continue
        invalid = 0
        if choice == "1":
            return default
        if choice == "2":
            return {
                "artist": sidecar.get("artist") or default.get("artist", ""),
                "album": sidecar.get("album") or default.get("album", ""),
                "title": sidecar.get("title") or default.get("title", ""),
                "track_number": sidecar.get("track_number") if sidecar.get("track_number") is not None else default.get("track_number"),
            }
        try:
            artist = _clamp_text(input(f"Artist [{default.get('artist', '')}]: ")) or _clamp_text(default.get("artist", ""))
            album = _clamp_text(input(f"Album [{default.get('album', '')}]: ")) or _clamp_text(default.get("album", ""))
            title = _clamp_text(input(f"Title [{default.get('title', '')}]: ")) or _clamp_text(default.get("title", ""))
            track_raw = _clamp_text(input(f"Track number [{default.get('track_number', '')}]: "), 16)
            track_number = (int(track_raw) if track_raw.isascii() and track_raw.isdecimal()
                            else default.get("track_number"))
        except EOFError:
            print("(no input; using YouTube's metadata)", file=sys.stderr)
            return default
        return {"artist": artist, "album": album, "title": title, "track_number": track_number}


def _prompt_redownload_action(path: Path) -> str:
    """Ask what to do with a track that is already downloaded.

    Called by: _download_track() (mode "ask" only).
    """
    with _PROMPT_LOCK:
        return _prompt_redownload_action_locked(path)


def _prompt_redownload_action_locked(path: Path) -> str:
    """The prompt itself. Returns "replace", "retag" or "skip".

    Called by: _prompt_redownload_action().
    """
    print("\n" + "=" * 60)
    print("TRACK ALREADY DOWNLOADED")
    print("=" * 60)
    print(f"  File: {path}")
    print("  [1] Replace the track  [2] Re-tag only  [3] Do nothing")
    invalid = 0
    while True:
        try:
            raw = input("Choice [1/2/3]: ")
        except EOFError:
            print("(no input; keeping the existing file)", file=sys.stderr)
            return "skip"
        if raw == "":
            print("(empty input; keeping the existing file)", file=sys.stderr)
            return "skip"
        choice = _validate_prompt_input(raw, ("1", "2", "3"))
        if choice is None:
            invalid += 1
            if invalid >= _MAX_PROMPT_INVALID:
                print("(too many invalid answers; keeping the existing file)",
                      file=sys.stderr)
                return "skip"
            print("Please enter 1, 2, or 3.")
            continue
        return {"1": "replace", "2": "retag", "3": "skip"}[choice]


def _retag_existing(path: Path, artist: str, album: str, title: str,
                    track_number: Optional[int], track_total: Optional[int]) -> tuple[bool, str]:
    """Rewrite a file's tags in place with ffmpeg. Returns (ok, message).

    ffmpeg writes a copy next to the file, which then replaces the original.

    Called by: _download_track(), DownloaderSession._apply_tag_answer().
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
    tmp = path.with_suffix(".retag" + path.suffix)
    _ensure_not_symlink(tmp, "retag temp file")
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-y", "-i", str(path),
        "-metadata", f"artist={artist}",
        "-metadata", f"album={album}",
        "-metadata", f"title={title}",
    ]
    if track_value:
        cmd += ["-metadata", f"track={track_value}"]
    cmd += ["-c", "copy", str(tmp)]
    try:
        subprocess.run(cmd, check=True, capture_output=True, shell=False,
                       timeout=_FFMPEG_TIMEOUT)
        shutil.move(str(tmp), str(path))
        return True, "retagged"
    except subprocess.CalledProcessError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        detail = _clamp_text((exc.stderr or b"").decode("utf-8", "replace"), 300)
        return False, f"retag failed (ffmpeg exit {exc.returncode}): {detail}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        return False, f"retag failed: {exc}"


# ============================================================================
# 8. DOWNLOAD (yt-dlp wrapper)
# ============================================================================


def _check_ytdlp_version(*, enforce: bool = False) -> None:
    """Warn, or with enforce=True raise, when yt-dlp is older than the minimum.

    Called by: _download_once(), _ytdlp_flat_playlist(), main().
    """
    yt_dlp = _yt_dlp()
    if yt_dlp is None:
        return
    try:
        version = yt_dlp.version.__version__
    except (AttributeError, ImportError):
        return
    if _version_tuple(version) < _version_tuple(_MIN_YTDLP_VERSION):
        msg = (
            f"yt-dlp {version} is older than the known-safe minimum "
            f"{_MIN_YTDLP_VERSION}. Upgrade: pip install -U yt-dlp"
        )
        if enforce:
            raise YTMusicWrapperError(msg)
        get_ui().say(f"Warning: {msg}", error=True)


@functools.lru_cache(maxsize=1)
def _check_mpv_version() -> None:
    """Warn once when mpv is older than 0.42.0 (CVE-2026-123095).

    Called by: MpvSession._open_persistent_now(), just before mpv is started.
    """
    try:
        mpv_bin = _resolve_tool("mpv", _TRUSTED_MPV)
        result = subprocess.run(
            [mpv_bin, "--version"], capture_output=True, text=True, timeout=3.0,
        )
        line = (result.stdout or "").splitlines()[0] if result.stdout else ""
        match = re.search(r"mpv v?(\d+)\.(\d+)\.(\d+)", line)
        if not match:
            return
        major, minor, patch = (int(g) for g in match.groups())
        if (major, minor, patch) < _MIN_MPV_VERSION:
            get_ui().say(f"Warning: mpv {major}.{minor}.{patch} is vulnerable to "
                "CVE-2026-123095 (ytdl_hook playlist injection). "
                "Upgrade to mpv 0.42.0 or later before playing URLs "
                "from untrusted sources.", error=True)
    except (YTMusicWrapperError, OSError, subprocess.TimeoutExpired, ValueError):
        pass


def _run_ytdlp(url: str, outdir: Path, audio_format: str, *,
               keep_video: bool = False, cookie_source: Optional[str] = None,
               artist: str = "", album: str = "", title: str = "",
               track_number: Optional[int] = None,
               track_total: Optional[int] = None) -> tuple[bool, Path, str, dict[str, Any]]:
    """Download ONE track with yt-dlp, using the login you chose for this run.

        cookie_source          None, a browser name, a saved profile name or a
                               cookie file path (see _cookie_copy())

    The chosen file is copied to a private temporary file for this run only,
    and the copy is deleted afterwards. A bad cookie source is reported as a
    failed track, not a crash. Everything else is in _download_once().
    Called by: _download_one().
    """
    try:
        with _cookie_copy(cookie_source) as chosen:
            _trace("_run_ytdlp", "login for this download: " + (
                "none" if chosen is None
                else f"browser {chosen[1]}" if chosen[0] == "browser"
                else "a private copy of a cookie file"))
            return _download_once(url, outdir, audio_format, keep_video=keep_video,
                                  chosen=chosen, artist=artist, album=album,
                                  title=title, track_number=track_number,
                                  track_total=track_total)
    except YTMusicWrapperError as exc:            # the chosen login cannot be used
        return False, Path(), _ToolMessage(exc), {}


def _download_once(url: str, outdir: Path, audio_format: str, *,
                   keep_video: bool = False,
                   chosen: Optional[tuple[str, str]] = None,
                   artist: str = "", album: str = "", title: str = "",
                   track_number: Optional[int] = None,
                   track_total: Optional[int] = None) -> tuple[bool, Path, str, dict[str, Any]]:
    """Download ONE track with yt-dlp. Returns (ok, file_path, message, info).

        url, outdir            what to fetch and the staging folder
        audio_format           m4a / opus / mp3 / best  (--format)
        keep_video             True for --video
        chosen                 ("browser", name), ("file", private copy) or None
        artist album title     tags to write, plus track_number/track_total
    The result is refused unless it is an audio file inside `outdir`.
    Called by: _run_ytdlp() only.
    """
    yt_dlp = _yt_dlp()
    if yt_dlp is None:
        return False, Path(), _ToolMessage("yt-dlp Python module not available"), {}
    _check_ytdlp_version(enforce=True)
    _ytdlp_isolated()
    # Options for yt-dlp. "ignoreconfig" means your yt-dlp config is not read.
    # The file is named "<title> [<video id>].<ext>".
    outtmpl = str(outdir / "%(title).150B [%(id)s].%(ext)s")
    ydl_opts: dict[str, Any] = {
        "outtmpl": outtmpl,
        "ignoreconfig": True,
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        "ignoreerrors": False,
        "noprogress": True,
        "restrictfilenames": True,
        "noplaylist": True,
    }
    with contextlib.suppress(YTMusicWrapperError):
        ydl_opts["ffmpeg_location"] = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    # --video keeps the picture; otherwise take the best audio and convert
    # it to the requested format.
    if keep_video:
        ydl_opts["format"] = "bestvideo*+bestaudio/best"
    else:
        ydl_opts["format"] = "bestaudio/best"
        if audio_format != "best":
            ydl_opts.setdefault("postprocessors", []).append({
                "key": "FFmpegExtractAudio", "preferredcodec": audio_format,
            })
    # The login for this run, if you chose one. It is never your saved file.
    ydl_opts.update(_ydl_cookie_opts(chosen))
    ydl_opts.setdefault("postprocessors", []).append({"key": "FFmpegMetadata"})

    values: dict[str, str] = {}
    for key, val in (("artist", artist), ("album", album), ("title", title)):
        if val:
            values[key] = _safe_metadata_value(val)
    if track_number is not None:
        values["track"] = (
            f"{track_number}/{track_total}"
            if track_total and track_total >= track_number
            else str(track_number)
        )

    try:
        sanitize_pp, literal_pp = _postprocessor_classes()
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            if sanitize_pp is not None:
                ydl.add_post_processor(sanitize_pp(ydl), when="pre_process")
            if values and literal_pp is not None:
                ydl.add_post_processor(literal_pp(ydl, values), when="pre_process")
            info = ydl.extract_info(url, download=True)
            if not isinstance(info, dict):
                return False, Path(), _ToolMessage("yt-dlp returned no info"), {}
            # Work out which file yt-dlp produced: what it reported, else the name
            # it would have used, else any file in the folder carrying this video ID.
            final_path = Path()
            downloads = info.get("requested_downloads")
            if isinstance(downloads, list) and downloads and isinstance(downloads[0], dict):
                reported = downloads[0].get("filepath") or downloads[0].get("_filename")
                if isinstance(reported, str):
                    final_path = Path(reported)
            if not final_path.is_file():
                final_path = Path(ydl.prepare_filename(info))
                if not keep_video and audio_format != "best":
                    final_path = final_path.with_suffix(f".{audio_format}")
            if not final_path.is_file():
                try:
                    vid = extract_id(url, prefer="v")
                except YTMusicWrapperError:
                    return False, Path(), _ToolMessage("yt-dlp produced no file"), info
                for candidate in outdir.glob(f"*[[]{vid}[]]*"):
                    if candidate.suffix.lower() in _AUDIO_EXTS:
                        final_path = candidate
                        break
            if not final_path.is_file():
                return False, Path(), _ToolMessage("yt-dlp produced no file"), info
            # Last safety checks: an audio file, and inside the staging folder.
            if final_path.suffix.lower() not in _AUDIO_EXTS:
                return False, Path(), _ToolMessage(
                    f"refusing unexpected extension: {final_path.suffix}"), {}
            try:
                inside = (not final_path.is_symlink()
                          and final_path.resolve().parent == outdir.resolve())
            except (OSError, RuntimeError):
                inside = False
            if not inside:
                return False, Path(), _ToolMessage("refusing a file outside the staging folder"), {}
            return True, final_path, "ok", info
    except YTMusicWrapperError as exc:            # this tool's own checks (yt-dlp too old, ...)
        return False, Path(), _ToolMessage(_clamp_text(str(exc), 500)), {}
    except Exception as exc:  # noqa: BLE001 - yt-dlp's errors and its crashes; sorted by _classify_error
        # yt-dlp's own errors read "ERROR: ...". Anything else is an
        # unexpected crash inside yt-dlp: its type is kept in the message,
        # so _classify_error() reports it loudly as unrecognised.
        text = str(exc)
        if not text.lstrip().upper().startswith("ERROR"):
            text = f"{type(exc).__name__}: {text}"
        return False, Path(), _clamp_text(text, 500), {}


# State for the sign-in question. _cookie_fallback_for_run becomes True when
# the user answers "yes, for the rest of this run"; from then on every error
# in _LOGIN_ERRORS is retried with the login without asking again.
# The login offered is your SAVED login for downloads when you have one
# (opened once per run, so its password is asked at most once:
# _fallback_opened), else the Firefox login (_COOKIE_FALLBACK_BROWSER).
_COOKIE_FALLBACK_BROWSER = "firefox"
_cookie_fallback_for_run = False
_cookie_hint_shown = False
_fallback_opened: Optional[str] = None
_fallback_open_failed = False

# Every download or stream error is sorted into one of three kinds
# (_classify_error):
#   login    a YouTube login can fix it (_LOGIN_ERRORS): you may be offered one
#   other    a login cannot fix it (_OTHER_ERRORS, or the tool's own message)
#   unknown  in neither table. YouTube may have reworded a message, or yt-dlp
#            may have broken. It is reported LOUDLY (_warn_unrecognised) and
#            then treated like a sign-in error, so you are still offered your
#            login, in case it was a reworded sign-in message.
# Both tables are checked in order (first match wins, case ignored):
# _LOGIN_ERRORS first, so "Video unavailable ... sign in to confirm you're
# not a bot" counts as a sign-in error.
# tests/test_14_logins.py (section 8) holds real error wordings that must
# keep sorting correctly; with --network, the stress test (H15) checks that
# a real age-restricted video still gives a wording found here.

# Errors where signing in can help. Each entry: (regular expression, the
# reason the question shows, a note on when a login really helps, or "").
_LOGIN_ERRORS: tuple[tuple[str, str, str], ...] = (
    (r"\b403\b", "YouTube refused the download (403)", ""),
    (r"confirm your age|inappropriate for some users",
     "YouTube wants to confirm your age",
     "This only works if that account is accepted by YouTube as an adult."),
    (r"confirm you.?re not a bot", "YouTube wants to check that you are not a bot", ""),
    (r"members[- ]only|join this channel|channel.?s members",
     "this track is for channel members only",
     "This only works if that account is a member of the channel."),
    (r"music premium", "this track needs YouTube Music Premium",
     "This only works if that account has Music Premium."),
    (r"private video", "this is a private video",
     "This only works if that account was given access."),
    (r"--cookies-from-browser or --cookies|login required|sign in to",
     "YouTube says this needs a signed-in account", ""),
)

# Errors a login cannot fix. Each entry: (regular expression, what went wrong).
_OTHER_ERRORS: tuple[tuple[str, str], ...] = (
    (r"in your country|geo.?restrict", "blocked in your country"),
    (r"requested format is not available|unable to extract|signature|\bnsig\b"
     r"|js.?runtime|player response",
     "yt-dlp could not read YouTube's page (update yt-dlp)"),
    (r"video unavailable|no longer available|has been removed|been terminated"
     r"|not available|copyright|http error 404",
     "the video is removed or unavailable"),
    (r"live event will begin|premieres? in|is_upcoming|live stream recording",
     "the video is not out yet, or is a live stream"),
    (r"timed? ?out|name resolution|name or service not known|connection (reset|refused|aborted)"
     r"|network is unreachable|getaddrinfo|ssl|certificate|remote end closed|incompleteread"
     r"|http error 5\d\d|http error 429|too many requests|unable to download webpage"
     r"|did not get any data|fragment",
     "a network problem, or YouTube is limiting requests"),
    (r"ffmpeg|ffprobe|postprocess|conversion failed",
     "converting the audio failed (ffmpeg)"),
    (r"no space left|read-only file system|permission denied",
     "the file could not be written"),
    (r"unsupported url|not a valid url|incomplete youtube id",
     "the link is not one yt-dlp can use"),
)

# The reason and note shown for an unknown error.
_UNRECOGNISED = ("YouTube or yt-dlp gave an error this tool does not recognise",
                 "A login helps only if this was a reworded sign-in message.")
# Put in front of the message of a track that failed with an unknown error,
# so a failure list (and `download --status`) shows it too.
_UNRECOGNISED_TAG = "[unrecognised error: update yt-dlp]"
_warned_unrecognised: set[str] = set()     # wordings already warned about this run
_WARN_LOCK = threading.Lock()              # tracks download in parallel: one warning each


def _classify_error(message: str) -> tuple[str, str, str]:
    """Sort a download or stream error: (kind, reason, note). Prints nothing.

        kind     "login", "other" or "unknown" (see the tables above)
        reason   e.g. "YouTube wants to confirm your age"
        note     when a login really helps, or ""
    Example: "ERROR: [youtube] x: Video unavailable" -> ("other", "the video
    is removed or unavailable", ""). A _ToolMessage (written by this tool,
    not YouTube) is always "other". Empty text is no error at all, so
    "other" too; a failure without text is reported by _download_one() as
    "yt-dlp failed without saying why", which is "unknown".
    Called by: _login_problem(), _download_track(),
    commands_player._login_after_sign_in_error().
    """
    if isinstance(message, _ToolMessage):
        return "other", "this tool stopped the download", ""
    text = str(message or "")
    if not text.strip():
        return "other", "no error was given", ""
    for pattern, reason, note in _LOGIN_ERRORS:
        if re.search(pattern, text, re.IGNORECASE):
            return "login", reason, note
    for pattern, reason in _OTHER_ERRORS:
        if re.search(pattern, text, re.IGNORECASE):
            return "other", reason, ""
    return "unknown", *_UNRECOGNISED


def _warn_unrecognised(message: str) -> None:
    """Say LOUDLY that an error was not recognised, and what to do. Once per wording per run.

    The message itself is shown (cleaned and cut short) so you can see
    what changed; the trace gets only the fact, never the text.
    "Wording" ignores the video ID, links and numbers, so a whole album
    failing the same way gives one warning, not one per track.
    Called by: _login_problem(), commands_player._login_after_sign_in_error().
    """
    text = _clamp_text(str(message or ""), 300) or "(yt-dlp gave no error text)"
    key = re.sub(r"https?://\S+|\[[^\]]*\]\s*[\w-]+:|\d+", "#", text.lower())[:120]
    with _WARN_LOCK:
        if key in _warned_unrecognised:
            return
        _warned_unrecognised.add(key)
    _trace("_warn_unrecognised", "an error this tool does not recognise (see the warning)")
    get_ui().say(
        "\n!! UNRECOGNISED ERROR from YouTube or yt-dlp:\n"
        f"!!   {text}\n"
        "!! This tool cannot tell whether signing in would help. YouTube may have\n"
        "!! reworded a message, or yt-dlp may be out of date. What to do:\n"
        "!!   1. Update yt-dlp:  python -m pip install --upgrade yt-dlp\n"
        "!!      then re-lock:   python tools/lock_dependencies.py\n"
        "!!   2. If it happens again, add the wording to ytmusic_cli/download.py:\n"
        "!!      _LOGIN_ERRORS if a login fixes it, else _OTHER_ERRORS.\n", error=True)


def _login_problem(message: str) -> Optional[tuple[str, str]]:
    """If a login might fix this error: (reason, note). If a login cannot: None.

    Example: "Sign in to confirm your age" -> ("YouTube wants to confirm your
    age", "This only works if that account is accepted ... as an adult.").
    "not available in your country" -> None (a login does not help there).
    An unrecognised error is warned about loudly (_warn_unrecognised) and
    returns _UNRECOGNISED, so the login is still offered.
    Called by: _download_one(), _download_track().
    """
    kind, reason, note = _classify_error(message)
    if kind == "other":
        return None
    if kind == "unknown":
        _warn_unrecognised(message)
    return reason, note


def _ask_cookie_fallback(interactive: bool,
                         problem: tuple[str, str] = ("YouTube refused the download (403)", ""),
                         saved: Optional[str] = None) -> bool:
    """After a sign-in error: may this download retry with a login?

        interactive   False without a terminal or with --yes: never ask
        problem       (reason, note) from _login_problem(), shown in the
                      question, e.g. ("YouTube wants to confirm your age",
                      "This only works if that account is accepted ...")
        saved         your saved login for downloads, or None; when given it
                      is the login offered, else the Firefox login is
    A login is never used unasked. Three answers: yes for this track, yes
    for the rest of this run (every later recognised sign-in error is then
    retried without asking; an unrecognised error is still asked about
    each time, as it may not need a login at all), no. Without a terminal (or with --yes) the answer is
    no, and a one-time hint says how to allow it.

    Called by: _download_one().
    """
    global _cookie_fallback_for_run, _cookie_hint_shown
    browser = _COOKIE_FALLBACK_BROWSER
    reason, note = problem
    if saved is not None:
        from .cookie_files import _describe_cookie_text
        which = f"your saved login ({_describe_cookie_text(saved)})"
        allow = f"--cookies {saved}"
    else:
        which, allow = f"your {browser} login", f"--cookies {browser} (or a saved cookie profile)"
    with _PROMPT_LOCK:
        if _cookie_fallback_for_run and problem != _UNRECOGNISED:
            return True
        if not interactive:
            if not _cookie_hint_shown:
                _cookie_hint_shown = True
                print(f"  [login] {reason}. {which[:1].upper()}{which[1:]} was NOT used. To allow "
                      f"it, rerun with {allow}, or run in a terminal to be asked.", file=sys.stderr)
            return False
        print("\n" + "=" * 60)
        print(reason.upper())
        print("=" * 60)
        if saved is not None:
            print(f"  The download was tried without a login. Retrying with {which}")
            print("  often works (a saved keyring login asks its password once per run).")
        else:
            print(f"  Retrying with your {browser} login often works. It lets yt-dlp read")
            print(f"  {browser}'s YouTube cookies and send them to YouTube: the Google")
            print(f"  account signed in to YouTube in the {browser} profile you used last.")
        if note:
            print(f"  {note}")
        print("  [1] Yes, for this track  [2] Yes, for the rest of this run  [3] No")
        invalid = 0
        while True:
            try:
                raw = input("Choice [1/2/3]: ")
            except EOFError:
                print("(no input; not using the login)", file=sys.stderr)
                return False
            if raw == "":
                print("(empty input; not using the login)", file=sys.stderr)
                return False
            choice = _validate_prompt_input(raw, ("1", "2", "3"))
            if choice is None:
                invalid += 1
                if invalid >= _MAX_PROMPT_INVALID:
                    print("(too many invalid answers; not using the login)",
                          file=sys.stderr)
                    return False
                print("Please enter 1, 2, or 3.")
                continue
            if choice == "2":
                _cookie_fallback_for_run = True
            return choice in ("1", "2")


def _fallback_login(saved: Optional[str]) -> Optional[str]:
    """The login to retry with, ready for yt-dlp: the Firefox login, or your saved one opened.

    A saved keyring login is opened once per run (its password asked once)
    and reused for every later retry; if it cannot be opened, that is said
    once and no retry is made for the rest of the run (None).
    Called by: _download_one().
    """
    global _fallback_opened, _fallback_open_failed
    if saved is None:
        return _COOKIE_FALLBACK_BROWSER
    from .signin import _open_login
    with _PROMPT_LOCK:
        if _fallback_opened is None and not _fallback_open_failed:
            try:
                _fallback_opened = _open_login(saved)
            except YTMusicWrapperError as exc:
                _fallback_open_failed = True
                print(f"  [login] your saved login could not be opened: {exc}", file=sys.stderr)
        return _fallback_opened


def _download_one(url: str, outdir: Path, audio_format: str, *,
                  keep_video: bool = False, cookie_source: Optional[str] = None,
                  artist: str = "", album: str = "", title: str = "",
                  track_number: Optional[int] = None,
                  track_total: Optional[int] = None,
                  ask_cookies: bool = False) -> tuple[bool, Path, str, dict[str, Any]]:
    """Download one track, and deal with errors a login can fix.

    When the download fails with an error from _LOGIN_ERRORS (403, age
    check, bot check, members-only, Premium-only, private, sign-in
    required) and no login was chosen for this run, it asks
    _ask_cookie_fallback() before retrying once with a login: your saved
    login for downloads if you have one (anonymous first, 14.0.0), else
    the Firefox login.
    `ask_cookies` says whether a question may be asked at all.
    Called by: _download_track().
    """
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, Path(), _ToolMessage(f"cannot create {outdir}: {exc}"), {}
    ok, path, msg, info = _run_ytdlp(
        url, outdir, audio_format, keep_video=keep_video,
        cookie_source=cookie_source,
        artist=artist, album=album, title=title,
        track_number=track_number, track_total=track_total,
    )
    if ok:
        return ok, path, msg, info
    if not str(msg).strip():      # a failure must never pass unexplained (reported as unrecognised)
        msg = "yt-dlp failed without saying why"
    problem = _login_problem(msg)
    if problem is None or cookie_source or _env_flag("YTMUSIC_NO_COOKIE_FALLBACK"):
        return ok, path, msg, info
    from .signin import _saved_login
    saved = _saved_login("download")
    if _ask_cookie_fallback(ask_cookies, problem, saved):
        fallback = _fallback_login(saved)
        if fallback is None:
            return ok, path, msg, info
        which = "your saved login" if saved is not None else f"{fallback} cookies"
        _trace("_download_one", f"{problem[0]}: you allowed "
               + ("your saved login" if saved is not None else "the browser login")
               + "; retrying once")
        print(f"  [login] retrying with {which}, as you allowed...", file=sys.stderr)
        ok, path, msg, info = _run_ytdlp(
            url, outdir, audio_format, keep_video=keep_video,
            cookie_source=fallback,
            artist=artist, album=album, title=title,
            track_number=track_number, track_total=track_total,
        )
        if ok:
            return ok, path, msg, info
        return False, path, f"{msg} (also failed with {which})", info
    return ok, path, msg, info


def _category_paths(library_root: Path, artist: str, album: str) -> Path:
    """The folder a track belongs in: <library>/<Artist>/<Album>.

    Called by: _download_track().
    """
    return (library_root / _normalize_category(artist, FALLBACK_ARTIST)
            / _normalize_category(album, FALLBACK_ALBUM))


def _move_into_category(src: Path, dest_dir: Path, library_root: Path) -> Path:
    """Move a finished file from staging into its Artist/Album folder.

    Adds " (2)", " (3)" ... instead of overwriting a different file.

    Called by: _download_track().
    """
    resolved_dest = dest_dir.resolve(strict=False)
    resolved_root = library_root.resolve(strict=True)
    try:
        resolved_dest.relative_to(resolved_root)
    except ValueError as exc:
        raise YTMusicWrapperError(
            f"Refusing to write outside library root: {dest_dir}"
        ) from exc
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / src.name
    if target.exists() and target.resolve() != src.resolve():
        stem, suffix = target.stem, target.suffix
        for n in range(2, 1000):
            candidate = dest_dir / f"{stem} ({n}){suffix}"
            if not candidate.exists():
                target = candidate
                break
        else:
            raise YTMusicWrapperError(f"Too many collisions for {target.name}")
    shutil.move(str(src), str(target))
    return target


def _same_text(a: Any, b: Any) -> bool:
    """Compare two texts ignoring case and surrounding spaces.

    Called by: _download_track().
    """
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


@dataclass
class TrackTask:
    """Everything needed to download ONE track. Plain data, so it can travel as JSON.

        video_id, url, title      the track
        artist, album             as YouTube Music names them ("" if unknown)
        track_number, track_total the album's numbering (None for a single song)
        number, total             this track's place in its command ("[i/N]")
        audio_format, keep_video, cookie_source, skip_existing
                                  the options of the `download` command
        library_root              the library folder, as text
        verify_sidecar            True when an AcoustID key is configured

    Made by: _build_tasks() and _task_from_dict(). Read by: _download_track().
    """
    video_id: str
    url: str
    title: str
    artist: str = ""
    album: str = ""
    track_number: Optional[int] = None
    track_total: Optional[int] = None
    number: int = 1
    total: int = 1
    audio_format: str = "m4a"
    keep_video: bool = False
    cookie_source: Optional[str] = None
    library_root: str = ""
    skip_existing: bool = True
    verify_sidecar: bool = False


@dataclass
class Question:
    """A question a background download cannot answer for itself.

        kind    "exists"  the track is already in your library
                "login"   YouTube wants a sign-in the tool may not use unasked
                "tags"    AcoustID names different tags than YouTube Music
        detail  short facts (text only) for showing the question and for
                carrying on once it is answered

    _download_track() returns one instead of asking at a keyboard. The
    background downloader parks it on thread 3 (section 8b).
    Made by: _download_track(). Read by: DownloaderSession.
    """
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)


def _build_tasks(tracks: list[tuple[str, str, str]], library_root: Path,
                 audio_format: str, *,
                 artist_map: Optional[dict[str, str]] = None,
                 album_map: Optional[dict[str, str]] = None,
                 track_number_map: Optional[dict[str, int]] = None,
                 track_total: Optional[int] = None, skip_existing: bool = True,
                 keep_video: bool = False, cookie_source: Optional[str] = None,
                 verify_sidecar: bool = False) -> list[TrackTask]:
    """Turn the (video_id, url, title) list and its lookup tables into TrackTasks.

    One TrackTask per track, in order. A track gets a track total only when
    it has a track number.
    Called by: download_tracks(), _cmd_download().
    """
    artist_map = artist_map or {}
    album_map = album_map or {}
    track_number_map = track_number_map or {}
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
            number=i, total=len(tracks), audio_format=audio_format,
            keep_video=keep_video, cookie_source=cookie_source,
            library_root=str(library_root), skip_existing=skip_existing,
            verify_sidecar=verify_sidecar,
        ))
    return tasks


def _download_track(task: TrackTask, lib: "LibraryIndex", staging: Path, *,
                    mode: str, answer: Optional[str] = None,
                    show_progress: bool = False
                    ) -> tuple[str, bool, str, Optional[Question]]:
    """Download ONE track: already-downloaded check, download, move, verify.

    Returns (url, ok, message, question). `mode` says what happens at the
    three places that need a decision from you:

        "ask"   ask at the keyboard (`download --wait`)
        "yes"   never ask: keep the existing file, keep YouTube's tags, do
                not use the browser login (`--yes`)
        "park"  do not ask and do not guess: return a Question and let the
                caller park it until you answer (background downloads)

    `answer` is your answer to an earlier parked Question, so the track can
    carry on: "replace", "retag" or "skip" (kind "exists"); "login" or
    "nologin" (kind "login"). A "tags" question is answered by
    DownloaderSession._apply_tag_answer(), not here.
    Called by: _download_track_safely(), which is how both download_tracks
    and the background downloader run it.
    """
    vid, url = task.video_id, task.url
    library_root = Path(task.library_root)
    fs_artist = _normalize_category(task.artist, FALLBACK_ARTIST)
    fs_album = _normalize_category(task.album, FALLBACK_ALBUM)
    true_artist = _true_category(task.artist, FALLBACK_ARTIST)
    true_album = _true_category(task.album, FALLBACK_ALBUM)
    true_title = _true_category(task.title, vid)
    track_number, tt = task.track_number, task.track_total

    if show_progress:
        safe_title = _clamp_text(true_title) or vid
        print(f"  [{task.number}/{task.total}] {safe_title}", file=sys.stderr, flush=True)

    if answer == "nologin":
        return url, False, "not downloaded: you chose not to use a login", None

    # Step 1: is this track already in the library?
    existing = lib.lookup(vid)
    replace_path: Optional[Path] = None
    if existing is not None:
        if task.skip_existing:
            if answer in ("replace", "retag", "skip"):
                action = answer
            elif mode == "park":
                _trace("_download_track",
                       f"track {task.number} of {task.total}: already in the library, question parked")
                return url, True, "waiting for your answer", Question("exists", {"path": str(existing)})
            elif mode == "yes":
                action = "skip"
            else:
                action = _prompt_redownload_action(existing)
            _trace("_download_track",
                   f"track {task.number} of {task.total}: already in the library, {action}")
            if action == "skip":
                return url, True, f"skipped (kept {existing})", None
            if action == "retag":
                ok, msg = _retag_existing(
                    existing, true_artist, true_album, true_title, track_number, tt,
                )
                if not ok:
                    return url, False, msg, None
                lib.record(vid, existing, artist=true_artist,
                           album=true_album, title=true_title)
                return url, True, f"retagged -> {existing}", None
        replace_path = existing

    # Step 2: download into the staging folder. After a "login" answer the
    # login sent with it is in task.cookie_source (your saved login, see
    # DownloaderSession._resolve_question); without one, the browser login
    # is used for this one track.
    cookie_source = task.cookie_source
    if answer == "login" and not cookie_source:
        cookie_source = _COOKIE_FALLBACK_BROWSER
        _trace("_download_track", "you allowed the browser login for this track")
    _trace("_download_track", f"track {task.number} of {task.total}: downloading")
    ok, produced, msg, _info = _download_one(
        url, staging, task.audio_format, keep_video=task.keep_video,
        cookie_source=cookie_source,
        artist=true_artist, album=true_album, title=true_title,
        track_number=track_number, track_total=tt,
        ask_cookies=(mode == "ask" and sys.stdin.isatty()),
    )
    if not ok or not produced.is_file():
        if ok:                    # yt-dlp said "ok", yet there is no file
            msg = _ToolMessage("yt-dlp produced no file")
        # A sign-in error a login could fix (or an unrecognised one, which
        # might be): park it instead of failing.
        if (mode == "park" and answer is None and not task.cookie_source
                and not _env_flag("YTMUSIC_NO_COOKIE_FALLBACK")):
            problem = _login_problem(msg)
            if problem is not None:
                _trace("_download_track", f"track {task.number} of {task.total}: sign-in error, question parked")
                return url, False, msg, Question(
                    "login", {"reason": problem[0], "note": problem[1]})
        if _classify_error(msg)[0] == "unknown":
            msg = f"{_UNRECOGNISED_TAG} {msg}"   # so failure lists show it too
        return url, False, msg, None

    # Step 3: move the finished file to <library>/<Artist>/<Album>/ and
    # record it in the index. When replacing, the old file is first renamed
    # to a hidden backup, and deleted only once the new file is in place; if
    # the move fails, the backup is put back, so a failed replace loses nothing.
    backup: Optional[Path] = None
    if replace_path is not None:
        backup = replace_path.with_name(f".{replace_path.name}.{secrets.token_hex(4)}.old")
        try:
            os.replace(replace_path, backup)
        except OSError:
            backup = None
    dest_dir = _category_paths(library_root, fs_artist, fs_album)
    try:
        final_path = _move_into_category(produced, dest_dir, library_root)
    except (OSError, YTMusicWrapperError) as exc:
        if backup is not None and replace_path is not None:
            with contextlib.suppress(OSError):
                os.replace(backup, replace_path)
        return url, False, f"move failed: {_clamp_text(str(exc), 200)}", None
    if backup is not None:
        with contextlib.suppress(OSError):
            backup.unlink()
    lib.record(vid, final_path, artist=true_artist,
               album=true_album, title=true_title)

    # Step 4 (only with an AcoustID key): compare the tags with AcoustID's
    # answer. They are asked about (ask), parked (park) or left as YouTube's
    # (yes) when they disagree.
    if task.verify_sidecar and final_path.is_file():
        default_meta = {
            "artist": true_artist, "album": true_album, "title": true_title,
            "track_number": track_number,
        }
        sidecar = _sidecar_verify(final_path)
        if sidecar:
            mismatch = (
                (sidecar.get("artist") and not _same_text(sidecar["artist"], true_artist))
                or (sidecar.get("album") and not _same_text(sidecar["album"], true_album))
                or (sidecar.get("title") and not _same_text(sidecar["title"], true_title))
                or (sidecar.get("track_number") is not None
                    and sidecar["track_number"] != track_number)
            )
            if mismatch and mode == "park":
                _trace("_download_track", f"track {task.number} of {task.total}: AcoustID disagrees, question parked")
                return url, True, str(final_path), Question("tags", {
                    "path": str(final_path),
                    "artist": _clamp_text(sidecar.get("artist") or ""),
                    "album": _clamp_text(sidecar.get("album") or ""),
                    "title": _clamp_text(sidecar.get("title") or ""),
                })
            if mismatch and mode == "ask":
                chosen = _prompt_conflict_resolution(default_meta, sidecar)
                ca = _safe_metadata_value(chosen.get("artist") or true_artist)
                cb = _safe_metadata_value(chosen.get("album") or true_album)
                ct = _safe_metadata_value(chosen.get("title") or true_title)
                cn = chosen.get("track_number") if chosen.get("track_number") is not None else track_number
                ok2, msg2 = _retag_existing(final_path, ca, cb, ct, cn, tt)
                if ok2:
                    lib.record(vid, final_path, artist=ca, album=cb, title=ct)
                else:
                    print(f"  [sidecar] Re-tag failed: {msg2}", file=sys.stderr)

    return url, True, str(final_path), None


def _download_track_safely(task: TrackTask, lib: "LibraryIndex", staging: Path, *,
                           mode: str, answer: Optional[str] = None,
                           show_progress: bool = False
                           ) -> tuple[str, bool, str, Optional[Question]]:
    """_download_track(), with any crash turned into a failed result for that track.

    Called by: download_tracks(), DownloaderSession._run_track().
    """
    try:
        return _download_track(task, lib, staging, mode=mode, answer=answer,
                               show_progress=show_progress)
    except Exception as exc:
        return task.url, False, f"unexpected error: {_clamp_text(str(exc), 200)}", None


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
                    assume_yes: bool = False) -> list[tuple[str, bool, str]]:
    """Download a list of tracks in THIS terminal and wait. One result per track.

    This is `download --wait`. Without --wait the same work is done by the
    background downloader (section 8b), which calls _download_track() itself.

        tracks             list of (video_id, url, title)
        artist_map ...     video_id -> artist / album / track number
        parallel           how many downloads run at once (--parallel)
        skip_existing      False for --no-skip-existing
        assume_yes         True for --yes: never ask anything
        verify_sidecar     True when an AcoustID key is configured
    Files are written to a staging folder first and moved into place only
    when complete. Called by: _cmd_download().
    """
    import concurrent.futures   # only here: it also loads `logging`, which other commands never need
    lib = library or LibraryIndex(library_root)
    parallel = max(1, min(parallel, _MAX_PARALLEL))
    mode = "yes" if assume_yes else "ask"
    staging = _new_staging_dir(library_root)
    tasks = _build_tasks(
        tracks, library_root, audio_format, artist_map=artist_map,
        album_map=album_map, track_number_map=track_number_map,
        track_total=track_total, skip_existing=skip_existing,
        keep_video=keep_video, cookie_source=cookie_source,
        verify_sidecar=verify_sidecar,
    )

    def _run_safe(task: TrackTask) -> tuple[str, bool, str]:
        """Run one track and drop the question slot (only "park" mode fills it)."""
        url, ok, msg, _question = _download_track_safely(
            task, lib, staging, mode=mode, show_progress=show_progress)
        return url, ok, msg

    by_index: dict[int, tuple[str, bool, str]] = {}
    try:
        # One at a time, or several at once in a thread pool (--parallel).
        if parallel <= 1:
            for task in tasks:
                by_index[task.number] = _run_safe(task)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
                futures = {pool.submit(_run_safe, task): task.number for task in tasks}
                for fut in concurrent.futures.as_completed(futures):
                    by_index[futures[fut]] = fut.result()
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return [by_index[k] for k in sorted(by_index)]


# (13.0.0: moved here from section 5f. Library and album matching, so that no module has to
# import from a module above it.)
def _ytdlp_flat_playlist(playlist_id: str) -> tuple[list[dict[str, Any]], str]:
    """List a playlist's tracks with yt-dlp, without downloading anything.

    The third and last way of reading an album's playlist. Returns
    (rows, problem); rows look like ytmusicapi rows.
    Called by: YouTubeMusic._fetch_album_playlist().
    """
    yt_dlp = _yt_dlp()
    if yt_dlp is None:
        return [], "yt-dlp is not installed"
    if not _RAW_ID_RE.match(playlist_id):
        return [], "invalid playlist ID"
    try:
        _check_ytdlp_version(enforce=True)
    except YTMusicWrapperError as exc:
        return [], str(exc)
    _ytdlp_isolated()
    opts: dict[str, Any] = {
        "ignoreconfig": True, "quiet": True, "no_warnings": True, "noprogress": True,
        "extract_flat": "in_playlist", "skip_download": True, "socket_timeout": 30,
    }
    try:
        # _cookie_copy() gives yt-dlp a private copy of the chosen login, and
        # deletes that copy when the block ends.
        with _cookie_copy(os.environ.get("MPV_YTDL_COOKIES", "")) as chosen:
            opts.update(_ydl_cookie_opts(chosen))
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"{BASE_URL}/playlist?list={playlist_id}",
                                        download=False)
    except Exception as exc:
        return [], _clamp_text(str(exc), 120)
    rows: list[dict[str, Any]] = []
    for entry in (info or {}).get("entries") or []:
        if not isinstance(entry, dict) or not _is_valid_id(entry.get("id")):
            continue
        artist = entry.get("artist") or entry.get("uploader") or entry.get("channel") or ""
        artist = _clamp_text(str(artist))
        if artist.endswith(" - Topic"):
            artist = artist[: -len(" - Topic")]
        rows.append({"videoId": entry["id"], "title": _clamp_text(entry.get("title") or ""),
                     "artists": [{"name": artist}] if artist else []})
    return rows, ("" if rows else "the listing had no entries")
