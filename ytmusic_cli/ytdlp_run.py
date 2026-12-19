"""ytmusic_cli/ytdlp_run.py: running yt-dlp, ffmpeg and the version checks (sections 6 and 8).

The lowest layer of a download. download.py (the per-track steps and download_tracks) calls it; nothing here
knows about the library layout, the --wait questions or the tag check.

Overview: Beginner Guide, chapter "ytmusic_cli/ytdlp_run.py".
"""

import contextlib
import functools
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _AUDIO_EXTS, _FFMPEG_TIMEOUT, _LIBRARY_DEMUXERS, _MIN_MPV_VERSION, _MIN_YTDLP_VERSION, _RAW_ID_RE, _TRUSTED_FFMPEG, _TRUSTED_MPV,
    _UNSAFE_FS_CHARS, _yt_dlp, BASE_URL, YTMusicWrapperError, quality_problem,
)
from .hardening import (
    _clamp_text, _ensure_not_symlink, _env_flag, _is_valid_id, _resolve_tool, _safe_metadata_value, _ToolMessage,
    _trace, _version_tuple, extract_id,
)
from .tool_commands import _ytdlp_isolated
from .ui import get_ui
from .cookie_files import _cookie_copy, _login_setting, _ydl_cookie_opts
from .login_errors import _ask_cookie_fallback, _fallback_login, _login_problem


# ============================================================================
# 6. YT-DLP POSTPROCESSORS
# ============================================================================

# These two classes extend yt-dlp, so they can only be defined once yt-dlp is
# imported. _postprocessor_classes() builds them on first use, so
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

        def run(self, information: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
            """Replace look-alike and unsafe characters in the title.

            Called by: yt-dlp, as a pre_process step (registered by _download_once with add_post_processor).
            """
            title = information.get("title")
            if isinstance(title, str):
                for bad, good in self._LOOKALIKES.items():
                    title = title.replace(bad, good)
                information["title"] = _UNSAFE_FS_CHARS.sub("_", title)
            return [], information


    class _LiteralMetadataPP(yt_dlp.postprocessor.PostProcessor):  # type: ignore[name-defined]  # yt-dlp is loaded at run time
        """yt-dlp plugin step: force our own artist/album/title/track tags."""
        def __init__(self, downloader: Any, values: dict[str, str]) -> None:
            """Remember the tag values to write (`values`: tag name -> text).

            Called by: _download_once, which builds it with the tag values and registers it with add_post_processor.
            """
            super().__init__(downloader)
            self._values = {f"meta_{k}": _safe_metadata_value(v) for k, v in values.items()}

        def run(self, information: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
            """Copy the remembered tags into yt-dlp's info for the tagging step.

            Called by: yt-dlp, as a pre_process step (registered by _download_once with add_post_processor).
            """
            for key, value in self._values.items():
                if value:
                    information[key] = value
            return [], information

    return _SanitizeTitlePP, _LiteralMetadataPP


# ============================================================================
# 8. DOWNLOAD (yt-dlp wrapper)
# ============================================================================


def _check_ytdlp_version(*, enforce: bool = False) -> None:
    """Warn, or with enforce=True raise, when yt-dlp is older than the minimum.

    Called by: _download_once(), _ytdlp_flat_playlist(), _prepare_run(), services.startup().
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


_MPV_VERSION_SETTLED = False     # True once the check got an answer (a timeout does not count)


def _check_mpv_version() -> None:
    """Warn once when mpv is older than 0.42.0 (ytdl_hook playlist injection), or when its version cannot be read.

    Settled once mpv answered (or is missing): then it is not asked again in
    this run. A check that timed out is NOT settled, so the next start asks
    again and warns again. A missing or untrusted mpv is only traced,
    because starting it fails right after with its own message.
    Called by: MpvSession._open_persistent_now(), just before mpv is started.
    """
    global _MPV_VERSION_SETTLED
    if _MPV_VERSION_SETTLED:
        return
    _MPV_VERSION_SETTLED = _mpv_version_answered()


def _mpv_version_answered() -> bool:
    """Ask mpv for its version and warn if it is too old or unreadable. False only if mpv did not answer in time.

    Called by: _check_mpv_version().
    """
    try:
        mpv_bin = _resolve_tool("mpv", _TRUSTED_MPV)
    except YTMusicWrapperError as exc:
        _trace("_check_mpv_version", f"mpv not usable, version not checked: {type(exc).__name__}")
        return True
    try:
        result = subprocess.run(
            [mpv_bin, "--version"], capture_output=True, text=True, timeout=3.0,
        )
        line = (result.stdout or "").splitlines()[0] if result.stdout else ""
        match = re.search(r"mpv v?(\d+)\.(\d+)\.(\d+)", line)
    except subprocess.TimeoutExpired:
        _trace("_check_mpv_version", "mpv --version did not finish in 3 s")
        get_ui().say("Warning: mpv did not answer `mpv --version` within 3 seconds (it may be slow, "
                     "stuck or blocked), so its version is NOT checked (0.42.0 or later refuses "
                     "control characters in playlist entries). Run `mpv --version` by hand to see why.",
                     error=True)
        return False
    except (OSError, ValueError) as exc:
        _trace("_check_mpv_version", f"mpv --version failed: {type(exc).__name__}")
        match = None
    if not match:
        get_ui().say("Warning: could not read mpv's version, so it was not checked. mpv 0.42.0 or "
                     "later refuses control characters in playlist entries (ytdl_hook playlist "
                     "injection) and is needed before playing URLs from untrusted sources.", error=True)
        return True
    major, minor, patch = (int(g) for g in match.groups())
    if (major, minor, patch) < _MIN_MPV_VERSION:
        get_ui().say(f"Warning: mpv {major}.{minor}.{patch} does not refuse control characters in "
            "playlist entries (ytdl_hook playlist injection; this tool's launcher refuses such answers "
            "too). Upgrade to mpv 0.42.0 or later before playing URLs from untrusted sources.", error=True)
    return True


def _run_ytdlp(url: str, outdir: Path, audio_format: str, *,
               audio_quality: str = "auto",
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
            return _download_once(url, outdir, audio_format, audio_quality=audio_quality,
                                  keep_video=keep_video, chosen=chosen, artist=artist, album=album,
                                  title=title, track_number=track_number,
                                  track_total=track_total)
    except YTMusicWrapperError as exc:
        return False, Path(), _ToolMessage(exc), {}


# The ffmpeg options for a lossless bit depth. Fixed lists, never
# built from text, so nothing typed can reach ffmpeg's command line.
_BIT_DEPTH_ARGS: dict[tuple[str, str], list[str]] = {
    ("flac", "16bit"): ["-sample_fmt", "s16"],
    ("flac", "24bit"): ["-sample_fmt", "s32", "-bits_per_raw_sample", "24"],
    ("wav", "16bit"): ["-c:a", "pcm_s16le"],
    ("wav", "24bit"): ["-c:a", "pcm_s24le"],
}


_OWN_ENCODERS = {"m4a": "aac", "opus": "libopus"}


@dataclass(frozen=True)
class _EncodingPlan:
    """How one download is encoded. Made by _encoding_plan().

        extract_quality   yt-dlp's preferredquality (kbps as text), or None
        extract_args      extra ffmpeg options for yt-dlp's conversion
        own               True: yt-dlp only downloads; _reencode() converts
        own_args          the ffmpeg options _reencode() uses
    """
    extract_quality: Optional[str] = None
    extract_args: tuple[str, ...] = ()
    own: bool = False
    own_args: tuple[str, ...] = ()


def _encoding_plan(audio_format: str, audio_quality: str) -> _EncodingPlan:
    """The encoding for --format/--quality; every option is from a fixed table.

    mp3, flac and wav: yt-dlp always converts, so its own options are used.
    m4a and opus with a bitrate: yt-dlp would copy a stream that is already
    AAC or Opus and silently ignore it, so the tool re-encodes itself
    (_reencode). "auto" everywhere: what yt-dlp does.
    A pairing the checks refuse raises YTMusicWrapperError (they ran before,
    so this is only a second guard). Called by: _add_format_options().
    """
    problem = quality_problem(audio_format, audio_quality)
    if problem:
        raise YTMusicWrapperError(problem)
    if audio_format in _OWN_ENCODERS:
        if audio_quality == "auto":
            return _EncodingPlan()
        return _EncodingPlan(own=True, own_args=("-c:a", _OWN_ENCODERS[audio_format], "-b:a", audio_quality))
    if audio_quality.endswith("k"):                      # mp3: "192k" -> "192", yt-dlp's kbps
        return _EncodingPlan(extract_quality=audio_quality[:-1])
    return _EncodingPlan(extract_args=tuple(_BIT_DEPTH_ARGS.get((audio_format, audio_quality), ())))


def _reencode(source: Path, audio_format: str, args: tuple[str, ...]) -> Path:
    """Convert `source` (yt-dlp's download) to `audio_format` with `args`; returns the new file.

    Tags are carried over (-map_metadata 0); only the first audio stream is
    kept. ffmpeg writes a temporary file next to the source (never through
    a symlink), which then takes the final name; the source is deleted.
    Raises YTMusicWrapperError when ffmpeg fails (its message, shortened).
    Called by: _download_once().
    """
    ffmpeg = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    final = source.with_suffix(f".{audio_format}")
    tmp = source.with_name(f"{source.stem}.encoding.{audio_format}")
    _ensure_not_symlink(tmp, "encoding temp file")
    _ensure_not_symlink(final, "encoded file")
    # "-protocol_whitelist file" and the "file:" names: ffmpeg opens plain files only, never a network
    # address or a protocol a file's contents (or an odd file name) could name. Same as convert.py.
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-y",
           "-format_whitelist", _LIBRARY_DEMUXERS, "-i", f"file:{source}", "-map", "0:a:0", "-map_metadata", "0", "-vn", *args, f"file:{tmp}"]
    try:
        subprocess.run(cmd, check=True, capture_output=True, shell=False, timeout=_FFMPEG_TIMEOUT)
    except subprocess.CalledProcessError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        detail = _clamp_text((exc.stderr or b"").decode("utf-8", "replace").strip(), 300)
        raise YTMusicWrapperError(f"encoding to {audio_format} failed (ffmpeg exit {exc.returncode}): "
                                  f"{detail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise YTMusicWrapperError(f"encoding to {audio_format} failed: {type(exc).__name__}") from None
    if not tmp.is_file() or tmp.stat().st_size == 0:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise YTMusicWrapperError(f"encoding to {audio_format} produced no audio")
    os.replace(tmp, final)
    if source != final:
        with contextlib.suppress(FileNotFoundError):
            source.unlink()
    return final


def _ydl_base_options(outdir: Path) -> dict[str, Any]:
    """The yt-dlp settings every download shares.

    One track only, no config files, no colour or progress output, safe file
    names under `outdir`, and ffmpeg from a trusted folder when one is found.
    Called by: _download_once().
    """
    opts: dict[str, Any] = {
        "outtmpl": str(outdir / "%(title).150B [%(id)s].%(ext)s"),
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
        opts["ffmpeg_location"] = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    return opts


def _add_format_options(ydl_opts: dict[str, Any], *, keep_video: bool, audio_format: str,
                        audio_quality: str) -> tuple[_EncodingPlan, Optional[str]]:
    """Add the format and encoding settings to `ydl_opts`. Returns (plan, refusal).

    refusal is None when all is well, else the text of the refused combination
    (the caller turns it into a failed download). plan says whether yt-dlp
    encodes the audio itself or this program re-encodes it afterwards.
    Called by: _download_once().
    """
    plan = _EncodingPlan()
    if keep_video:
        ydl_opts["format"] = "bestvideo*+bestaudio/best"
        return plan, None
    ydl_opts["format"] = "bestaudio/best"
    if audio_format == "best":
        return plan, None
    try:
        plan = _encoding_plan(audio_format, audio_quality)
    except YTMusicWrapperError as exc:
        return plan, str(exc)
    if not plan.own:
        extract: dict[str, Any] = {"key": "FFmpegExtractAudio", "preferredcodec": audio_format}
        if plan.extract_quality:
            extract["preferredquality"] = plan.extract_quality
        ydl_opts.setdefault("postprocessors", []).append(extract)
        if plan.extract_args:
            ydl_opts["postprocessor_args"] = {"extractaudio": list(plan.extract_args)}
    return plan, None


def _tag_values(artist: str, album: str, title: str, track_number: Optional[int],
                track_total: Optional[int]) -> dict[str, str]:
    """The tags to write, made safe: only the ones that were given.

    The track tag reads "3/12" when the total is known and not smaller than
    the number, else just "3".
    Called by: _download_once().
    """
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
    return values


def _locate_download(ydl: Any, info: dict[str, Any], url: str, outdir: Path, *,
                     keep_video: bool, audio_format: str, plan: _EncodingPlan) -> Path:
    """Work out which file yt-dlp produced; Path() when there is none.

    In order: what yt-dlp reported, the name it would have used, then any
    audio file in `outdir` carrying this video's ID.
    Called by: _download_once().
    """
    final_path = Path()
    downloads = info.get("requested_downloads")
    if isinstance(downloads, list) and downloads and isinstance(downloads[0], dict):
        reported = downloads[0].get("filepath") or downloads[0].get("_filename")
        if isinstance(reported, str):
            final_path = Path(reported)
    if not final_path.is_file():
        final_path = Path(ydl.prepare_filename(info))
        if not keep_video and audio_format != "best" and not plan.own:
            final_path = final_path.with_suffix(f".{audio_format}")
    if not final_path.is_file():
        try:
            vid = extract_id(url, prefer="v")
        except YTMusicWrapperError:
            return Path()
        for candidate in outdir.glob(f"*[[]{vid}[]]*"):
            if candidate.suffix.lower() in _AUDIO_EXTS:
                return candidate
    return final_path


def _staged_file_problem(final_path: Path, outdir: Path) -> Optional[str]:
    """Why a downloaded file is refused, or None when it may be used.

    It must be an audio file, directly inside `outdir`, and not a link.
    Called by: _download_once().
    """
    if final_path.suffix.lower() not in _AUDIO_EXTS:
        return f"refusing unexpected extension: {final_path.suffix}"
    try:
        inside = (not final_path.is_symlink()
                  and final_path.resolve().parent == outdir.resolve())
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        return "refusing a file outside the staging folder"
    return None


def _download_once(url: str, outdir: Path, audio_format: str, *,
                   audio_quality: str = "auto",
                   keep_video: bool = False,
                   chosen: Optional[tuple[str, str]] = None,
                   artist: str = "", album: str = "", title: str = "",
                   track_number: Optional[int] = None,
                   track_total: Optional[int] = None) -> tuple[bool, Path, str, dict[str, Any]]:
    """Download ONE track with yt-dlp. Returns (ok, file_path, message, info).

        url, outdir            what to fetch and the staging folder
        audio_format           one of AUDIO_FORMATS (--format)
        audio_quality          one of AUDIO_QUALITIES[audio_format] (--quality)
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
    ydl_opts = _ydl_base_options(outdir)
    plan, refusal = _add_format_options(ydl_opts, keep_video=keep_video, audio_format=audio_format,
                                        audio_quality=audio_quality)
    if refusal is not None:
        return False, Path(), _ToolMessage(refusal), {}
    # The login for this run, if you chose one. It is never your saved file.
    ydl_opts.update(_ydl_cookie_opts(chosen))
    ydl_opts.setdefault("postprocessors", []).append({"key": "FFmpegMetadata"})
    values = _tag_values(artist, album, title, track_number, track_total)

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
            final_path = _locate_download(ydl, info, url, outdir, keep_video=keep_video,
                                          audio_format=audio_format, plan=plan)
            if not final_path.is_file():
                return False, Path(), _ToolMessage("yt-dlp produced no file"), info
            problem = _staged_file_problem(final_path, outdir)
            if problem is not None:
                return False, Path(), _ToolMessage(problem), {}
            if plan.own:
                final_path = _reencode(final_path, audio_format, plan.own_args)
            return True, final_path, "ok", info
    except YTMusicWrapperError as exc:
        return False, Path(), _ToolMessage(_clamp_text(str(exc), 500)), {}
    except Exception as exc:  # noqa: BLE001 - yt-dlp's errors and its crashes; sorted by _classify_error
        # yt-dlp's own errors read "ERROR: ...". Anything else is an
        # unexpected crash inside yt-dlp: its type is kept in the message,
        # so _classify_error() reports it loudly as unrecognised.
        text = str(exc)
        if not text.lstrip().upper().startswith("ERROR"):
            text = f"{type(exc).__name__}: {text}"
        return False, Path(), _clamp_text(text, 500), {}


def _download_one(url: str, outdir: Path, audio_format: str, *,
                  audio_quality: str = "auto",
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
    login for downloads if you have one, else
    the Firefox login.
    `ask_cookies` says whether a question may be asked at all.
    Called by: _download_to_staging().
    """
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return False, Path(), _ToolMessage(f"cannot create {outdir}: {exc}"), {}
    ok, path, msg, info = _run_ytdlp(
        url, outdir, audio_format, audio_quality=audio_quality, keep_video=keep_video,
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
            url, outdir, audio_format, audio_quality=audio_quality, keep_video=keep_video,
            cookie_source=fallback,
            artist=artist, album=album, title=title,
            track_number=track_number, track_total=track_total,
        )
        if ok:
            return ok, path, msg, info
        return False, path, f"{msg} (also failed with {which})", info
    return ok, path, msg, info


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
        with _cookie_copy(_login_setting()) as chosen:
            opts.update(_ydl_cookie_opts(chosen))
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"{BASE_URL}/playlist?list={playlist_id}",
                                        download=False)
    except Exception as exc:  # noqa: BLE001 - yt-dlp raises many types; the reason goes back to the caller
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
