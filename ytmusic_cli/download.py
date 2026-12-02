"""ytmusic_cli/download.py: downloading with yt-dlp.

Overview: Beginner Guide, chapter "ytmusic_cli/download.py".
"""


import contextlib
import functools
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Union

from .constants import (
    _AUDIO_EXTS, _FFMPEG_TIMEOUT, _MAX_PARALLEL, _MIN_MPV_VERSION, _MIN_YTDLP_VERSION, _RAW_ID_RE, _TRUSTED_FFMPEG,
    _TRUSTED_MPV, _UNSAFE_FS_CHARS, _yt_dlp, BASE_URL, CONVERT_TEMP_RE, FALLBACK_ALBUM,
    FALLBACK_ARTIST, YTMusicWrapperError, quality_problem,
)
from .hardening import (
    _clamp_text, _ensure_not_symlink, _env_flag, _is_valid_id, _new_staging_dir, _resolve_tool,
    _safe_metadata_value, _ToolMessage, _trace, _version_tuple, extract_id,
)
from .tool_commands import _ytdlp_isolated
from .job_notes import note
from .ui import get_ui
from .storage import _normalize_category, _true_category, LibraryIndex
from .cookie_files import _cookie_copy, _ydl_cookie_opts
from .tagging import (
    _prompt_conflict_resolution, _prompt_redownload_action, _retag_existing, _sidecar_verify,
    tags_from_sidecar,
)
from .login_errors import (
    _ask_cookie_fallback, _classify_error, _COOKIE_FALLBACK_BROWSER, _fallback_login, _residual_note,
    _login_problem, _UNRECOGNISED_TAG,
)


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
# 8. DOWNLOAD (yt-dlp wrapper)
# ============================================================================


def _check_ytdlp_version(*, enforce: bool = False) -> None:
    """Warn, or with enforce=True raise, when yt-dlp is older than the minimum.

    Called by: _download_once(), _ytdlp_flat_playlist(), _prepare_run().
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
    """Warn once when mpv is older than 0.42.0 (CVE-2026-123095), or when its version cannot be read.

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
                     "stuck or blocked), so its version is NOT checked for CVE-2026-123095 "
                     "(ytdl_hook playlist injection). Run `mpv --version` by hand to see why.",
                     error=True)
        return False
    except (OSError, ValueError) as exc:
        _trace("_check_mpv_version", f"mpv --version failed: {type(exc).__name__}")
        match = None
    if not match:
        get_ui().say("Warning: could not read mpv's version, so it was not checked for "
                     "CVE-2026-123095 (ytdl_hook playlist injection). mpv 0.42.0 or later "
                     "is needed before playing URLs from untrusted sources.", error=True)
        return True
    major, minor, patch = (int(g) for g in match.groups())
    if (major, minor, patch) < _MIN_MPV_VERSION:
        get_ui().say(f"Warning: mpv {major}.{minor}.{patch} is vulnerable to "
            "CVE-2026-123095 (ytdl_hook playlist injection). "
            "Upgrade to mpv 0.42.0 or later before playing URLs "
            "from untrusted sources.", error=True)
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
           "-i", f"file:{source}", "-map", "0:a:0", "-map_metadata", "0", "-vn", *args, f"file:{tmp}"]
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


def _category_paths(library_root: Path, artist: str, album: str) -> Path:
    """The folder a track belongs in: <library>/<Artist>/<Album>.

    Called by: _move_into_library().
    """
    return (library_root / _normalize_category(artist, FALLBACK_ARTIST)
            / _normalize_category(album, FALLBACK_ALBUM))


def _move_into_category(src: Path, dest_dir: Path, library_root: Path) -> Path:
    """Move a finished file from staging into its Artist/Album folder.

    Adds " (2)", " (3)" ... instead of overwriting a different file.

    Called by: _move_into_library().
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
    if target.exists() and target.resolve() == src.resolve():
        return target                                  # already in place
    stem, suffix = target.stem, target.suffix
    candidates = [target] + [dest_dir / f"{stem} ({n}){suffix}" for n in range(2, 1000)]
    for candidate in candidates:
        # The name is taken by creating the file (O_EXCL: it fails if anything is there, a link too), so
        # two downloads of the same title that finish together get different names. Checking exists() first
        # and moving after left a gap in which both chose the same free name and the second replaced the first.
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            continue
        os.close(fd)
        try:
            shutil.move(str(src), str(candidate))        # replaces only the empty file we just made
        except BaseException:
            with contextlib.suppress(OSError):
                candidate.unlink()
            raise
        return candidate
    raise YTMusicWrapperError(f"Too many collisions for {target.name}")


def _same_text(a: Any, b: Any) -> bool:
    """Compare two texts ignoring case and surrounding spaces.

    Called by: _tags_disagree().
    """
    return str(a or "").strip().casefold() == str(b or "").strip().casefold()


@dataclass
class TrackTask:
    """Everything needed to download ONE track. Plain data, so it can travel as JSON.

        video_id, url, title      the track
        artist, album             as YouTube Music names them ("" if unknown)
        track_number, track_total the album's numbering (None for a single song)
        number, total             this track's place in its command ("[i/N]")
        audio_format, audio_quality, keep_video, cookie_source, skip_existing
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
    audio_quality: str = "auto"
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
                 verify_sidecar: bool = False, audio_quality: str = "auto") -> list[TrackTask]:
    """Turn the (video_id, url, title) list and its lookup tables into TrackTasks.

    One TrackTask per track, in order. A track gets a track total only when
    it has a track number.
    Called by: download_tracks(), commands_download._download_in_background(),
    services.start_download().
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
            number=i, total=len(tracks), audio_format=audio_format, audio_quality=audio_quality,
            keep_video=keep_video, cookie_source=cookie_source,
            library_root=str(library_root), skip_existing=skip_existing,
            verify_sidecar=verify_sidecar,
        ))
    return tasks


_TrackResult = tuple[str, bool, str, Optional[Question]]


@dataclass(frozen=True)
class _TrackNames:
    """A track's names, worked out once from its TrackTask.

    folder_artist / folder_album: safe folder names (_normalize_category);
    artist / album / title: the text written into the tags (_true_category);
    track_number / track_total: as YouTube Music gave them.
    """
    folder_artist: str
    folder_album: str
    artist: str
    album: str
    title: str
    track_number: Optional[int]
    track_total: Optional[int]

    @classmethod
    def of(cls, task: TrackTask) -> "_TrackNames":
        """The names of `task`. Called by: _download_track()."""
        return cls(
            folder_artist=_normalize_category(task.artist, FALLBACK_ARTIST),
            folder_album=_normalize_category(task.album, FALLBACK_ALBUM),
            artist=_true_category(task.artist, FALLBACK_ARTIST),
            album=_true_category(task.album, FALLBACK_ALBUM),
            title=_true_category(task.title, task.video_id),
            track_number=task.track_number, track_total=task.track_total,
        )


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
        if action not in ("nothing", "youtube", "custom", "replace", "acoustid"):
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


# A leftover from an interrupted run is removed only once it is this old, so a download
# still running in another terminal is never touched.
_LEFTOVER_AGE_SECONDS = 6 * 60 * 60
_BACKUP_NAME_RE = re.compile(r"^\.(.+)\.[0-9a-f]{8}\.old\Z")   # .<file name>.<8 hex digits>.old
_INDEX_TEMP_NAME_RE = re.compile(r"^\.yt-index-[A-Za-z0-9_]{8}\.json\Z")   # the temp file of a library-index save (tempfile.mkstemp)
_TAG_TEMP_NAME_RE = re.compile(r"\.(?:retag|notetag)\.[A-Za-z0-9]+\Z")  # <stem>.<hex>.retag.<ext> or <stem>.<hex>.notetag.<ext>


@dataclass
class _MoveUndo:
    """What _undo_move() needs to put the library back as it was before one track's move.

    final_path        the new file
    replace_path      the file it replaced, if any; backup is that file, moved aside
    previous          the index entry before the move (None: there was none)
    made_folders      the album and artist folders the move created, album first

    Built by: _download_track().
    """
    video_id: str
    final_path: Path
    replace_path: Optional[Path]
    backup: Optional[Path]
    previous: Optional[dict[str, Any]]
    made_folders: tuple[Path, ...]


def _put_back(backup: Optional[Path], replace_path: Optional[Path]) -> None:
    """Move a replaced file's backup back to its name. A failure is said loudly; the backup is kept.

    Called by: _move_into_library(), _undo_move().
    """
    if backup is None or replace_path is None:
        return
    try:
        os.replace(backup, replace_path)
    except OSError as exc:
        note(f"  [undo] could not put the old file back; it is kept at {backup}: {exc}")


def _move_into_library(task: TrackTask, lib: "LibraryIndex", names: _TrackNames, produced: Path, *,
                       replace_path: Optional[Path]) -> tuple[Optional[_TrackResult], Path, Optional[Path]]:
    """Step 3: move the file to <library>/<Artist>/<Album>/. The index is not changed here.

    Returns (None, the new file's path, the backup of the file it replaced or None), or
    (the failed result, Path(), None). When replacing (replace_path), the old file is first
    renamed to a hidden backup. A failed move puts it back, and so does Ctrl-C during the move.
    _finish_move() removes the backup once the track is finished.
    Called by: _download_track().
    """
    library_root = Path(task.library_root)
    backup: Optional[Path] = None
    if replace_path is not None:
        backup = replace_path.with_name(f".{replace_path.name}.{secrets.token_hex(4)}.old")
        try:
            os.replace(replace_path, backup)
        except OSError:
            backup = None
    try:
        dest_dir = _category_paths(library_root, names.folder_artist, names.folder_album)
        final_path = _move_into_category(produced, dest_dir, library_root)
    except (OSError, YTMusicWrapperError) as exc:
        _put_back(backup, replace_path)
        return (task.url, False, f"move failed: {_clamp_text(str(exc), 200)}", None), Path(), None
    except BaseException:
        _put_back(backup, replace_path)   # Ctrl-C during the move: the old file comes back
        raise
    return None, final_path, backup


def _finish_move(undo: _MoveUndo) -> None:
    """The track is finished, so the replaced file's backup is no longer needed and is removed.

    Called by: _download_track().
    """
    if undo.backup is None:
        return
    try:
        undo.backup.unlink(missing_ok=True)
    except OSError as exc:
        note(f"  [undo] could not remove the old file's backup {undo.backup}: {exc}")


def _undo_move(lib: "LibraryIndex", undo: _MoveUndo) -> None:
    """Put the library back as it was before the track was moved in.

    Used when the tag step is cut short (Ctrl-C or an error), or when the user chose
    "Replace": the index entry is restored, the new file is deleted, the replaced file
    is moved back from its backup, and the folders the move created are removed if empty.
    A step that fails is said loudly. Called by: _download_track().
    """
    lib.restore_entry(undo.video_id, undo.previous)
    try:
        undo.final_path.unlink(missing_ok=True)
    except OSError as exc:
        note(f"  [undo] could not delete {undo.final_path}: {exc}")
    _put_back(undo.backup, undo.replace_path)
    for folder in undo.made_folders:
        with contextlib.suppress(OSError):
            folder.rmdir()   # succeeds only when the folder is empty


def _is_convert_leftover(path: Path) -> bool:
    """True when `path` is an unfinished `convert` temporary file this user owns (name pattern, ordinary file).

    Called by: sweep_leftovers(), convert.sweep_temp_files().
    """
    if not CONVERT_TEMP_RE.match(path.name):
        return False
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()


def sweep_leftovers(library_root: Path, *, now: Optional[float] = None) -> list[str]:
    """Clean up what an interrupted run left in the library, if it is old enough.

    Only items older than _LEFTOVER_AGE_SECONDS are touched:
      * .yt-staging-* folders (a download that never finished) are deleted;
      * *.retag.<ext> and *.notetag.<ext> files (a retag or note-tag copy cut short) are deleted;
      * .<hex>.converting.<format> files (a `convert` that was cut short) you own are deleted;
      * .yt-index-XXXXXXXX.json files in the library folder itself (an index save cut short) are deleted;
      * .<name>.<hex>.old backups (a replaced file moved aside): if the original name is
        free, the backup is put back; if it is in use, the new file is there and the
        backup is deleted.
    Links are never followed or removed. Every action and every failure is reported with
    note(). Returns the actions taken. Called by: download_tracks(), DownloaderSession._sweep_once().
    """
    actions: list[str] = []
    if not library_root.is_dir():
        return actions
    cutoff = (time.time() if now is None else now) - _LEFTOVER_AGE_SECONDS

    def old_enough(path: Path) -> bool:
        """True when `path` was last changed before the cutoff; False if it cannot be read.

        Called by: sweep_leftovers() (every leftover candidate).
        """
        try:
            return os.lstat(path).st_mtime <= cutoff
        except OSError:
            return False

    for dirpath, dirnames, filenames in os.walk(library_root):
        here = Path(dirpath)
        for name in list(dirnames):
            path = here / name
            if not name.startswith(".yt-staging-") or not old_enough(path):
                continue
            dirnames.remove(name)   # never walk into a leftover
            if path.is_symlink():
                note(f"  [cleanup] left {path}: it is a link, not a folder the tool made")
                continue
            try:
                shutil.rmtree(path)
                actions.append(f"deleted the unfinished download folder {path}")
            except OSError as exc:
                note(f"  [cleanup] could not delete {path}: {exc}")
        for name in filenames:
            path = here / name
            backup = _BACKUP_NAME_RE.match(name)
            index_temp = here == library_root and _INDEX_TEMP_NAME_RE.match(name) is not None
            if not (backup or index_temp or _TAG_TEMP_NAME_RE.search(name) or _is_convert_leftover(path)) or not old_enough(path):
                continue
            if path.is_symlink():
                note(f"  [cleanup] left {path}: it is a link, not a file the tool made")
                continue
            try:
                if backup is not None and not (here / backup.group(1)).exists():
                    original = here / backup.group(1)
                    os.replace(path, original)
                    actions.append(f"put the old file back at {original}")
                else:
                    path.unlink()
                    actions.append(f"deleted the leftover {path}")
            except OSError as exc:
                note(f"  [cleanup] could not clean up {path}: {exc}")
    for line in actions:
        note(f"  [cleanup] {line}")
    return actions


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
                    audio_quality: str = "auto") -> list[tuple[str, bool, str]]:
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
        verify_sidecar=verify_sidecar, audio_quality=audio_quality,
    )

    def _run_safe(task: TrackTask) -> tuple[str, bool, str]:
        """Run one track and drop the question slot (only "park" mode fills it)."""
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
        with _cookie_copy(os.environ.get("MPV_YTDL_COOKIES", "")) as chosen:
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
