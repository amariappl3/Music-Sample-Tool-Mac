"""ytmusic_cli/convert.py: change audio files to another format (the `convert` command and the window's Convert page).

Overview: Beginner Guide, chapter "ytmusic_cli/convert.py".

One file at a time: look at it with ffprobe (is it audio, how long), encode it with ffmpeg into a
temporary file beside it, check the result, then put it in place. The original is deleted only in
Replace mode, only after the new file passed the checks, and only after the library index and the
queue point at the new file. A file is locked (flock on the file itself) while it is worked on, so
two runs never convert the same file at once. Every setting comes from the fixed tables the downloads use.
"""

import contextlib
import errno
import fcntl
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Iterator
from typing import Callable, Optional

from .constants import (
    _AUDIO_EXTS, _FFMPEG_TIMEOUT, _MAX_INPUT, _TRUSTED_FFMPEG, _TRUSTED_FFPROBE, AUDIO_FORMATS, CHANNEL_COUNT,
    DEFAULT_CHANNELS, DEFAULT_SAMPLE_RATE, SAMPLE_RATE_HZ, YTMusicWrapperError, default_quality, encoding_problem,
)
from .cookie_files import _load_cookie_config, _save_cookie_config
from .library_moves import _is_convert_leftover
from .ytdlp_run import _BIT_DEPTH_ARGS, _OWN_ENCODERS
from .job_notes import note
from .hardening import _clamp_text, _ensure_not_symlink, _expand_user, _resolve_tool, _strip_control
from .note_copies import sidecar_path
from .storage import LibraryIndex, PersistentQueue

CONVERT_FORMATS = tuple(name for name in AUDIO_FORMATS if name != "best")     # "best" means "do not convert"
SETTING = "convert_replace"                  # cookies.json: True when Replace is the saved choice

MAX_BYTES = 4 * 1024 ** 3                    # a file bigger than this is refused (4 GiB)
MAX_SECONDS = 12 * 3600                      # so is one longer than this (12 hours)
MAX_FILES = 5000                             # most files one run takes from folders
_PROBE_TIMEOUT = 60.0
_PROBE_MAX_BYTES = 2 * 1024 * 1024           # the most of ffprobe's answer that is read
_LENGTH_SLACK = 0.02                         # the new file may differ in length by 2 % (at least 1 second)
_FREE_MARGIN = 16 * 1024 * 1024              # disk space kept free on top of the size estimate

# What ffprobe may report as the file's container. Anything else (a playlist, a script, a picture
# sequence, a network description) is refused before ffmpeg is asked to write anything.
_CONTAINERS = frozenset({
    "mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm", "ogg", "mp3", "flac", "wav", "aac", "aiff", "asf",
    "ape", "wv", "caf", "amr", "ac3", "eac3", "dts", "dtshd", "tta", "tak", "mpc", "mpc8", "mpegts", "mpeg", "avi",
    "flv", "w64", "rf64", "au", "voc", "oma", "truehd", "mlp", "gsm", "wsd", "dsf", "iff",
})
# What a folder run picks up (a file named by hand may have any name; ffprobe decides).
_FOLDER_SUFFIXES = frozenset(_AUDIO_EXTS) | {
    ".aac", ".ogg", ".oga", ".wma", ".aiff", ".aif", ".aifc", ".ape", ".wv", ".amr", ".ac3", ".caf", ".mka", ".m4b",
    ".m4r", ".mp2", ".dsf", ".tta", ".mpc",
}
_ENCODERS = {**_OWN_ENCODERS, "mp3": "libmp3lame", "flac": "flac"}
_OUTPUT_CODECS = {"m4a": ("aac",), "mp3": ("mp3",), "opus": ("opus",), "flac": ("flac",),
                  "wav": ("pcm_s16le", "pcm_s24le")}
_COVER_FORMATS = ("m4a", "mp3", "flac")      # the targets that can carry cover art
_COVER_CODECS = ("mjpeg", "png")
_TEMP_MARK = ".converting."                  # in the name of the temporary file
# The most bytes per second of audio each target can need, for the free-space check
# (wav and flac at 24 bit, 192 kHz, stereo are the worst a source can ask for).
_BYTES_PER_SECOND_LOSSY = 40_000             # 320 kbit/s
_SAFE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "HOME", "TMPDIR")
_MAX_SCANNED = 200_000                       # the most folder entries looked at in one folder argument
_TEMP_STALE_SECONDS = 3600                   # a temporary file not written to for this long is a leftover
_OUTPUT_LENGTH_SLACK = 1.05                  # ffmpeg is told to stop at the file's length plus 5 % and 5 seconds
_lock_warned = False                         # the "this drive cannot lock" note is given once per run
_swept_folders: set[str] = set()             # the folders whose leftovers were already looked for in this run


@dataclass(frozen=True)
class ConvertOptions:
    """What to convert to. Made by convert_options(), which checks it.

        format        one of CONVERT_FORMATS
        quality       "auto", a bitrate ("192k") or a bit depth ("16bit"), as the format allows
        sample_rate   "auto" or a rate from AUDIO_SAMPLE_RATES
        channels      "auto", "stereo" or "mono"
        replace       True: delete the original once the new file has been checked
    """
    format: str
    quality: str
    sample_rate: str = DEFAULT_SAMPLE_RATE
    channels: str = DEFAULT_CHANNELS
    replace: bool = False


@dataclass(frozen=True)
class ConvertResult:
    """What happened to one file.

        source    the file asked for
        status    "converted", "skipped" (nothing was done, and why) or "failed"
        output    the new file (None unless converted)
        message   one plain sentence about it
        replaced  True when the original was deleted
    """
    source: Path
    status: str
    message: str
    output: Optional[Path] = None
    replaced: bool = False


@dataclass
class FoundFiles:
    """What find_audio_files() found: the files, and a sentence for each name it could not use."""
    files: list[Path] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Probe:
    """What ffprobe says about a file (see _probe())."""
    container: str
    duration: Optional[float]
    audio_index: int
    codec: str
    sample_rate: int
    channels: int
    cover_index: Optional[int]
    has_video: bool


class Cancelled(Exception):
    """The caller asked to stop (the window's Stop button, Ctrl-C). Never leaves convert_file()."""


def _shown(text: str, limit: int = 100) -> str:
    """A file name (or any text from the disk) made fit to show: no control characters, cut to `limit`.
    Called by: _add_folder(), _convert_locked(), _place(), convert_file(), sweep_temp_files().
    """
    return _clamp_text(_strip_control(text), limit)


# ---- the saved choice: keep or replace --------------------------------------------------------

def replace_setting() -> bool:
    """True when Replace is the saved choice; anything else (nothing saved, a damaged value) is Keep.

    Called by: the `convert` command, the window's Convert page.
    """
    try:
        return _load_cookie_config().get(SETTING) is True
    except YTMusicWrapperError:
        return False


def store_replace(replace: bool) -> str:
    """Save the choice (Keep is the default and saves nothing); returns what to say.

    Called by: the `convert` command (--default-mode), the window's Convert page.
    """
    cfg = _load_cookie_config()
    if replace:
        cfg[SETTING] = True
    else:
        cfg.pop(SETTING, None)
    _save_cookie_config(cfg)
    return ("Conversions now replace the original (it is deleted after the new file has been checked) unless you "
            "choose --keep for one run." if replace else "Conversions now keep the original.")


# ---- choosing and checking the settings --------------------------------------------------------

def convert_options(audio_format: str, quality: Optional[str] = None, sample_rate: str = DEFAULT_SAMPLE_RATE,
                    channels: str = DEFAULT_CHANNELS, replace: bool = False) -> ConvertOptions:
    """Check the settings and make them: a format from CONVERT_FORMATS, the rest as the format allows.

    `quality` None means the balanced default for the format (m4a 128k, mp3 192k, opus 96k, flac/wav 16bit);
    "auto" means the encoder's own choice. Raises YTMusicWrapperError with a sentence when a setting is
    not allowed or the combination cannot be made. Called by: the `convert` command, the window.
    """
    if audio_format not in CONVERT_FORMATS:
        raise YTMusicWrapperError(f"Choose a format from: {', '.join(CONVERT_FORMATS)}.")
    chosen_quality = default_quality(audio_format) if quality is None else quality
    problem = encoding_problem(audio_format, chosen_quality, sample_rate, channels)
    if problem:
        raise YTMusicWrapperError(problem)
    return ConvertOptions(audio_format, chosen_quality, sample_rate, channels, replace)


def ffmpeg_args(options: ConvertOptions, probe: _Probe) -> tuple[str, ...]:
    """The ffmpeg options for the output: what to keep, the codec, the quality, the rate, the channels.

    Every value comes from a fixed table (the checks in convert_options() ran before); nothing from the
    file or the user's text is put into an option. Called by: _run_ffmpeg().
    """
    args: list[str] = ["-map", f"0:{probe.audio_index}"]
    if probe.cover_index is not None and options.format in _COVER_FORMATS:
        args += ["-map", f"0:{probe.cover_index}", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
    else:
        args.append("-vn")
    args += ["-map_metadata", "0"]
    if options.format == "wav":
        args += _BIT_DEPTH_ARGS.get(("wav", options.quality), ["-c:a", "pcm_s16le"])
    else:
        args += ["-c:a", _ENCODERS[options.format]]
        args += _BIT_DEPTH_ARGS.get((options.format, options.quality), [])
    if options.format == "mp3":
        args += ["-id3v2_version", "3"]
    if options.quality.endswith("k"):
        args += ["-b:a", options.quality]
    if options.sample_rate != "auto":
        args += ["-ar", SAMPLE_RATE_HZ[options.sample_rate]]
    if options.channels != "auto":
        args += ["-ac", CHANNEL_COUNT[options.channels]]
    return tuple(args)


# ---- finding the files ---------------------------------------------------------------------------

def find_audio_files(paths: list[str], recursive: bool = False) -> FoundFiles:
    """The files to convert from the names given: files as they are, folders by what is in them.

    A folder gives the audio files directly in it (and in its subfolders with `recursive`), found by their
    name's ending; links to files or folders are never followed; the files this tool is converting now
    are skipped. A name that cannot be used (missing, a link, not a file or folder) is reported in
    `problems` and the rest goes on. At most MAX_FILES are taken.
    Called by: the `convert` command, the window's Convert page.
    """
    found = FoundFiles()
    seen: set[str] = set()

    def add(path: Path) -> bool:
        """Add one file once; False when the file limit stops the search.

        Called by: find_audio_files(), once for each file it meets (one given directly, and each one found inside a folder).
        """
        key = str(path)
        if key in seen:
            return True
        if len(found.files) >= MAX_FILES:
            found.problems.append(f"Only the first {MAX_FILES} files are taken in one run; run it again for the rest.")
            return False
        seen.add(key)
        found.files.append(path)
        return True

    for raw in paths:
        text = _strip_control(str(raw or "")).strip()
        shown = _clamp_text(text, 120)
        if not text or len(text) > _MAX_INPUT:
            found.problems.append(f"Skipped a name that is empty or too long: {shown!r}")
            continue
        try:
            absolute = Path(os.path.abspath(_expand_user(text)))
            mode = os.lstat(absolute).st_mode
        except (OSError, ValueError, YTMusicWrapperError):
            found.problems.append(f"Not found: {shown}")
            continue
        if stat.S_ISLNK(mode):
            found.problems.append(f"Not used, it is a link: {shown} (give the real file or folder)")
        elif stat.S_ISREG(mode):
            if not add(absolute):
                break
        elif stat.S_ISDIR(mode):
            if not _add_folder(absolute, recursive, add, found):
                break
        else:
            found.problems.append(f"Not a file or folder: {shown}")
    return found


def _add_folder(folder: Path, recursive: bool, add: Callable[[Path], bool], found: FoundFiles) -> bool:
    """Add the audio files of `folder` with `add`; False when the limit was reached.

    Called by: find_audio_files().
    """
    empty = True
    scanned = 0
    for root, dirs, names in os.walk(folder, followlinks=False):
        scanned += len(names) + len(dirs)
        if scanned > _MAX_SCANNED:
            found.problems.append(f"Stopped looking in {_shown(str(folder), 120)} after {_MAX_SCANNED} entries; "
                                  "give a smaller folder.")
            return True
        dirs.sort()
        for linked in [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            found.problems.append(f"Not used, it is a link to a folder: {_shown(os.path.join(root, linked), 120)}")
        if not recursive:
            dirs.clear()
        for name in sorted(names):
            candidate = Path(root, name)
            if _TEMP_MARK in name or candidate.suffix.lower() not in _FOLDER_SUFFIXES:
                continue
            try:
                mode = os.lstat(candidate).st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):
                found.problems.append(f"Not used, it is a link: {_shown(str(candidate), 120)}")
            elif stat.S_ISREG(mode):
                empty = False
                if not add(candidate):
                    return False
    if empty:
        found.problems.append(f"No audio files in {_shown(str(folder), 120)}"
                              + ("" if recursive else " (subfolders are not included)"))
    return True


# ---- ffprobe and ffmpeg --------------------------------------------------------------------------

_PROBE_WHITELIST = ",".join(sorted(_CONTAINERS))
_DEMUXER_NAME_RE = re.compile(r"\A[a-z0-9_]+(?:,[a-z0-9_]+)*\Z")


def _demuxer_whitelist(probe: "_Probe") -> str:
    """The -format_whitelist for ffmpeg: the container name ffprobe reported (checked against _CONTAINERS).

    Raises YTMusicWrapperError for a name that is not plain demuxer names (it goes on ffmpeg's command line).
    Called by: _run_ffmpeg().
    """
    if not _DEMUXER_NAME_RE.match(probe.container) or not set(probe.container.split(",")) & _CONTAINERS:
        raise YTMusicWrapperError("ffprobe named a format this tool does not read")
    return probe.container


def _tool_env() -> dict[str, str]:
    """The few environment variables the tools get (no LD_*, no BASH_ENV, no proxies).
    Called by: _probe(), _run_ffmpeg().
    """
    return {key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ}


def _number(value: object) -> Optional[float]:
    """`value` as a positive, finite number, or None.
    Called by: _probe().
    """
    try:
        number = float(str(value))
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _probe(path: Path) -> _Probe:
    """Ask ffprobe what the file is; raises YTMusicWrapperError (a sentence) when it cannot be converted.

    ffprobe may open local files only (no network), and the container it names must be one of _CONTAINERS.
    The file needs an audio stream; a picture stream marked as cover art is noted; a real video stream
    is only noted (the video is left out). Called by: _convert_locked() (the file, then the new file),
    gdrive_files.open_checked() (is a file chosen for upload really audio?).
    """
    ffprobe = _resolve_tool("ffprobe", _TRUSTED_FFPROBE)
    # -format_whitelist: ffprobe may only use a demuxer for one of _CONTAINERS, so an odd format's parser
    # never runs on the file at all (the name it reports is checked again below).
    cmd = [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", _PROBE_WHITELIST,
           "-probesize", "10000000",
           "-analyzeduration", "10000000", "-print_format", "json", "-show_format", "-show_streams",
           "-i", f"file:{path}"]
    try:
        done = subprocess.run(cmd, capture_output=True, shell=False, timeout=_PROBE_TIMEOUT, env=_tool_env(),
                              stdin=subprocess.DEVNULL, check=False)
    except subprocess.TimeoutExpired:
        raise YTMusicWrapperError("looking at the file took too long") from None
    except OSError as exc:
        raise YTMusicWrapperError(f"could not run ffprobe ({type(exc).__name__})") from None
    if done.returncode != 0 or not done.stdout or len(done.stdout) > _PROBE_MAX_BYTES:
        raise YTMusicWrapperError("this is not an audio file ffmpeg can read")
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace"))
        streams = [s for s in data.get("streams", []) if isinstance(s, dict)]
        container = str(data.get("format", {}).get("format_name", ""))
        format_duration = data.get("format", {}).get("duration")
    except (ValueError, AttributeError, RecursionError):
        raise YTMusicWrapperError("this is not an audio file ffmpeg can read") from None
    if not set(container.split(",")) & _CONTAINERS:
        raise YTMusicWrapperError(f"this is not an audio file (it looks like {_clamp_text(container, 40) or 'nothing known'})")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None or not isinstance(audio.get("index"), int):
        raise YTMusicWrapperError("there is no audio in this file")
    cover = next((s for s in streams if s.get("codec_type") == "video" and isinstance(s.get("index"), int)
                  and (s.get("disposition") or {}).get("attached_pic") == 1 and s.get("codec_name") in _COVER_CODECS),
                 None)
    has_video = any(s.get("codec_type") == "video" and (s.get("disposition") or {}).get("attached_pic") != 1
                    for s in streams)
    duration = _number(format_duration) or _number(audio.get("duration"))
    return _Probe(container=container, duration=duration, audio_index=audio["index"],
                  codec=str(audio.get("codec_name", "")), sample_rate=int(_number(audio.get("sample_rate")) or 0),
                  channels=int(_number(audio.get("channels")) or 0),
                  cover_index=cover["index"] if cover is not None else None, has_video=has_video)


def _bytes_needed(options: ConvertOptions, probe: _Probe) -> int:
    """About the most the new file can take, for the free-space check (an over-estimate, never an under-estimate).
    Called by: _convert_locked(), _output_limits().
    """
    seconds = probe.duration or 0.0
    if options.format in ("wav", "flac"):
        rate = int(SAMPLE_RATE_HZ.get(options.sample_rate, "0")) or max(probe.sample_rate, 48000)
        channels = int(CHANNEL_COUNT.get(options.channels, "0")) or max(probe.channels, 2)
        per_second = rate * channels * 3
    else:
        per_second = _BYTES_PER_SECOND_LOSSY
    return int(seconds * per_second) + _FREE_MARGIN


def _stop(proc: "subprocess.Popen[bytes]") -> None:
    """End ffmpeg now (and wait for it, so no zombie is left).
    Called by: _run_ffmpeg().
    """
    with contextlib.suppress(OSError):
        proc.kill()
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        proc.wait(timeout=10)


def _output_limits(options: ConvertOptions, probe: _Probe) -> tuple[str, ...]:
    """ffmpeg's own caps on the output: its length (-t) and its size (-fs), so a file that lies about how long it
    is, or a stream that never ends, cannot fill the disk.

    With a known length: the length plus 5 % and 5 seconds, and the size _bytes_needed() already estimates as an
    over-estimate. Without one: the longest and biggest file the converter takes at all.
    Called by: _run_ffmpeg().
    """
    if probe.duration is None:
        return ("-t", str(MAX_SECONDS), "-fs", str(MAX_BYTES))
    seconds = probe.duration * _OUTPUT_LENGTH_SLACK + 5
    return ("-t", f"{min(seconds, MAX_SECONDS + 5):.3f}", "-fs", str(min(_bytes_needed(options, probe), MAX_BYTES)))


def _run_ffmpeg(source: Path, tmp: Path, options: ConvertOptions, probe: _Probe,
                cancel: Optional[Callable[[], bool]]) -> None:
    """Encode `source` into `tmp`; raises YTMusicWrapperError (ffmpeg's message, shortened) or Cancelled.

    ffmpeg runs without a shell, from a trusted folder, with a short list of environment variables, may open
    local files only, and is given at most as long as the file's length asks for. Called by: _convert_locked().
    """
    ffmpeg = _resolve_tool("ffmpeg", _TRUSTED_FFMPEG)
    # -format_whitelist with the demuxer ffprobe named: ffmpeg reads the file the same way, or refuses it.
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file", "-y",
           "-format_whitelist", _demuxer_whitelist(probe), "-i", f"file:{source}", *ffmpeg_args(options, probe), *_output_limits(options, probe), f"file:{tmp}"]
    limit = max(_FFMPEG_TIMEOUT, (probe.duration or 0.0) * 0.5 + 120)
    deadline = time.monotonic() + limit
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                shell=False, env=_tool_env())
    except OSError as exc:
        raise YTMusicWrapperError(f"could not run ffmpeg ({type(exc).__name__})") from None
    try:
        while True:
            try:
                _out, err = proc.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel():
                    raise Cancelled from None
                if time.monotonic() > deadline:
                    raise YTMusicWrapperError("encoding took too long and was stopped") from None
    finally:
        if proc.poll() is None:
            _stop(proc)
    if proc.returncode != 0:
        detail = _clamp_text((err or b"").decode("utf-8", "replace").strip(), 300)
        raise YTMusicWrapperError(f"ffmpeg could not make the file (exit {proc.returncode}): {detail}")


# ---- putting the result in place ---------------------------------------------------------------

def _new_temp(source: Path, audio_format: str) -> Path:
    """Make an empty, private temporary file beside `source` (it never exists beforehand); returns its path.
    Called by: _convert_locked().
    """
    for _ in range(20):
        tmp = source.with_name(f".{secrets.token_hex(6)}{_TEMP_MARK}{audio_format}")
        try:
            os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600))
            return tmp
        except FileExistsError:
            continue
        except OSError as exc:
            raise YTMusicWrapperError(f"cannot write beside this file ({type(exc).__name__}: {exc.strerror})") from None
    raise YTMusicWrapperError("could not make a temporary file")


def _place(tmp: Path, wanted: Path) -> Path:
    """Move `tmp` to `wanted`, or to "name (2)", "name (3)" ... when that name is taken; returns the path used.

    A hard link is made first (it fails when the name exists, so a file is never overwritten, even if one
    appears in the meantime); the temporary name is removed after. Called by: _convert_locked().
    """
    for number in range(1, 100):
        target = wanted if number == 1 else wanted.with_name(f"{wanted.stem} ({number}){wanted.suffix}")
        if os.path.lexists(target):
            continue
        _ensure_not_symlink(target, "converted file")
        try:
            os.link(tmp, target)
        except FileExistsError:
            continue
        except OSError:                                    # a drive without links: check, then rename
            if os.path.lexists(target):
                continue
            os.rename(tmp, target)
            return target
        os.unlink(tmp)
        return target
    raise YTMusicWrapperError(f"there are too many files called {_shown(wanted.stem, 60)} already")


def _unchanged(path: Path, before: os.stat_result) -> bool:
    """True when `path` is still the same file it was (same size, time and identity).
    Called by: _convert_locked().
    """
    try:
        now = os.lstat(path)
    except OSError:
        return False
    return (now.st_size, now.st_mtime_ns, now.st_ino, now.st_dev) == (
        before.st_size, before.st_mtime_ns, before.st_ino, before.st_dev)


def _follow_in_library(old: Path, new: Path, library_root: Optional[Path]) -> None:
    """Point the library index, the queue and the note copy at `new` (the file replacing `old`).

    Called by: _convert_locked(), before the original is deleted, so a stop in between leaves nothing
    pointing at a file that is gone.
    """
    if library_root is not None:
        with contextlib.suppress(ValueError, OSError):
            old.resolve().relative_to(library_root.resolve())    # through a link, or in another letter case, too
            LibraryIndex(library_root).repoint(old, new)
            PersistentQueue(library_root).retarget(old, new)
    old_note, new_note = sidecar_path(old), sidecar_path(new)
    if old_note.is_file() and not old_note.is_symlink() and not os.path.lexists(new_note):
        with contextlib.suppress(OSError):
            os.rename(old_note, new_note)


# ---- one run per file: a lock ------------------------------------------------------------------

class _Busy(Exception):
    """Another conversion (another command, or the window) is working on this file right now."""


@contextlib.contextmanager
def _locked(source: Path, before: os.stat_result) -> Iterator[None]:
    """Hold an exclusive lock on `source` while it is converted; raises _Busy when someone else holds it.

    The lock is flock() on the file itself, so there is no lock file to leave behind: the system drops it
    when the process ends, however it ends (Stop, a crash, SIGKILL, power loss). The file is opened
    without following links, and must still be the same ordinary file `before` described, so this also
    closes the window in which a link could be swapped in after the first look. A drive that cannot lock
    (some network shares) is reported once per run with note() and the conversion goes on without the
    lock; two runs at once are then possible but harmless (a taken name becomes "name (2)").
    Called by: convert_file().
    """
    try:
        fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as exc:
        raise YTMusicWrapperError(f"cannot open the file ({type(exc).__name__}: {exc.strerror})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (info.st_ino, info.st_dev) != (before.st_ino, before.st_dev):
            raise YTMusicWrapperError("the file changed while it was being looked at; nothing was done")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise _Busy from None
            global _lock_warned
            if not _lock_warned:
                _lock_warned = True
                note(f"  [convert] this drive cannot lock files ({exc.strerror}); two runs on the same file "
                     "would not be noticed")
        yield
    finally:
        os.close(fd)                                   # closing drops the lock


# ---- the reaper: leftovers of a run that was cut short ---------------------------------------------

def sweep_temp_files(folder: Path, *, now: Optional[float] = None, max_age: float = _TEMP_STALE_SECONDS) -> list[str]:
    """Delete the unfinished temporary files an earlier `convert` left directly in `folder`; returns what was done.

    A file is deleted only when ALL of these hold: its name is exactly the one convert makes
    (.<12 hex>.converting.<format>), it is an ordinary file (never a link) that you own, and nothing has
    written to it for `max_age` seconds (a conversion that is running writes all the time, so a live one
    is never touched, even by a second run in the same folder). Every deletion and every failure is
    reported with note(), never silently. Only `folder` itself is searched, not its subfolders.
    The library cleanup (download.sweep_leftovers) applies the same name test with its own, longer age.
    Called by: _sweep_once() (before a file in the folder is converted).
    """
    actions: list[str] = []
    cutoff = (time.time() if now is None else now) - max_age
    try:
        names = os.listdir(folder)
    except OSError:
        return actions
    for name in names:
        path = folder / name
        if not _is_convert_leftover(path):
            continue
        try:
            if os.lstat(path).st_mtime > cutoff:
                continue
            os.unlink(path)
        except OSError as exc:
            note(f"  [cleanup] could not delete the unfinished conversion {_shown(str(path), 120)}: {exc.strerror}")
            continue
        actions.append(f"deleted the unfinished conversion {_shown(str(path), 120)}")
    for line in actions:
        note(f"  [cleanup] {line}")
    return actions


def _sweep_once(folder: Path) -> None:
    """Run sweep_temp_files() on `folder` once per run (a folder of 5000 files is not listed 5000 times).

    Called by: _convert_locked().
    """
    key = str(folder)
    if key not in _swept_folders:
        _swept_folders.add(key)
        sweep_temp_files(folder)


# ---- converting ----------------------------------------------------------------------------------

def _convert_locked(source: Path, options: ConvertOptions, library_root: Optional[Path],
                    cancel: Optional[Callable[[], bool]], before: os.stat_result, name: str) -> ConvertResult:
    """The work of convert_file() once the file is locked: look, encode, check, place, and (Replace) delete.

    May raise YTMusicWrapperError, Cancelled or OSError; convert_file() turns them into a result. The temporary
    file is always removed here unless it was placed. Called by: convert_file().
    """
    tmp: Optional[Path] = None
    try:
        probe = _probe(source)
        if probe.duration is not None and probe.duration > MAX_SECONDS:
            return ConvertResult(source, "failed", f"{name}: longer than {MAX_SECONDS // 3600} hours, not converted")
        in_place = source.suffix.lower() == f".{options.format}"
        if in_place and not options.replace:
            return ConvertResult(source, "skipped", f"{name}: already {options.format} (Replace re-encodes it in place)")
        free = shutil.disk_usage(source.parent).free
        needed = _bytes_needed(options, probe)
        if free < needed:
            return ConvertResult(source, "failed", f"{name}: not enough free space here (about {needed // 2 ** 20} MiB needed)")
        if not _unchanged(source, before):
            raise YTMusicWrapperError("the file changed while it was being looked at; nothing was done")
        _sweep_once(source.parent)
        tmp = _new_temp(source, options.format)
        _run_ffmpeg(source, tmp, options, probe, cancel)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise YTMusicWrapperError("ffmpeg made no audio")
        made = _probe(tmp)
        if made.codec not in _OUTPUT_CODECS[options.format]:
            raise YTMusicWrapperError(f"the new file is {made.codec or 'unknown'}, not {options.format}")
        compared = probe.duration is not None and made.duration is not None
        if compared and abs(made.duration - probe.duration) > max(1.0, _LENGTH_SLACK * probe.duration):  # type: ignore[operator]
            raise YTMusicWrapperError("the new file's length does not match the original's; it was discarded")
        with contextlib.suppress(OSError):
            os.chmod(tmp, stat.S_IMODE(before.st_mode) & 0o666)
        if cancel is not None and cancel():
            raise Cancelled
        notes = " (the video was left out)" if probe.has_video else ""
        if in_place:
            if not compared:
                raise YTMusicWrapperError("the length could not be compared, so the file was not replaced")
            if not _unchanged(source, before):
                raise YTMusicWrapperError("the file changed while it was being converted; nothing was replaced")
            os.replace(tmp, source)
            tmp = None
            return ConvertResult(source, "converted", f"{name}: re-encoded in place as {options.format}{notes}",
                                 output=source, replaced=True)
        final = _place(tmp, source.with_suffix(f".{options.format}"))
        tmp = None
        if not options.replace:
            return ConvertResult(source, "converted", f"{name} -> {_shown(final.name)}{notes}", output=final)
        if not compared:
            return ConvertResult(source, "converted", f"{name} -> {_shown(final.name)}{notes}; the original was kept because "
                                 "the length could not be compared", output=final)
        if not _unchanged(source, before):
            return ConvertResult(source, "converted", f"{name} -> {_shown(final.name)}{notes}; the original was kept because "
                                 "it changed while it was being converted", output=final)
        _follow_in_library(source, final, library_root)
        try:
            os.unlink(source)
        except OSError as exc:
            return ConvertResult(source, "converted", f"{name} -> {_shown(final.name)}{notes}; the original could not be "
                                 f"deleted ({type(exc).__name__}: {exc.strerror})", output=final)
        return ConvertResult(source, "converted", f"{name} -> {_shown(final.name)}{notes}; the original was deleted",
                             output=final, replaced=True)
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def convert_file(source: Path, options: ConvertOptions, library_root: Optional[Path] = None,
                 cancel: Optional[Callable[[], bool]] = None) -> ConvertResult:
    """Convert one file; the answer says what happened. Never raises for a problem with the file.

    Steps: refuse links, other kinds of file, big or long files; look at it (_probe); skip it when it is
    already in this format (Replace re-encodes it in place); check the free space; encode into a private
    temporary file beside it; look at the result (audio of the right codec, about the same length);
    put it in place without overwriting anything; in Replace mode, follow it in the library and delete the
    original, but only if the result was checked, the original did not change meanwhile, and the length
    could be compared. `cancel()` is asked while ffmpeg runs; True stops it and removes the temporary file.
    Called by: convert_files(), the window's Convert page (ConvertPanel._next(), one file per job),
    UploadQueue._convert_first() (gdrive upload --convert).
    """
    name = _shown(source.name)
    try:
        try:
            before = os.lstat(source)
        except OSError:
            return ConvertResult(source, "failed", f"{name}: the file is not there")
        if not stat.S_ISREG(before.st_mode):
            return ConvertResult(source, "failed", f"{name}: not used, it is a link or not an ordinary file")
        if before.st_size > MAX_BYTES:
            return ConvertResult(source, "failed", f"{name}: bigger than {MAX_BYTES // 1024 ** 3} GiB, not converted")
        with _locked(source, before):
            return _convert_locked(source, options, library_root, cancel, before, name)
    except _Busy:
        return ConvertResult(source, "skipped", f"{name}: another conversion is already working on this file")
    except Cancelled:
        return ConvertResult(source, "failed", f"{name}: stopped")
    except YTMusicWrapperError as exc:
        return ConvertResult(source, "failed", f"{name}: {_clamp_text(str(exc), 300)}")
    except OSError as exc:
        return ConvertResult(source, "failed", f"{name}: {type(exc).__name__}: {_clamp_text(str(exc.strerror or ''), 200)}")


def convert_files(files: list[Path], options: ConvertOptions, library_root: Optional[Path] = None,
                  progress: Optional[Callable[[int, int, ConvertResult], None]] = None,
                  cancel: Optional[Callable[[], bool]] = None) -> list[ConvertResult]:
    """Convert `files` one after another; `progress(done, total, result)` is called after each one.

    Stops before the next file when `cancel()` says so (the files not started get no result).
    Called by: the `convert` command.
    """
    results: list[ConvertResult] = []
    for number, path in enumerate(files, 1):
        if cancel is not None and cancel():
            break
        result = convert_file(path, options, library_root, cancel)
        results.append(result)
        if progress is not None:
            progress(number, len(files), result)
    return results
