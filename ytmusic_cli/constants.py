"""ytmusic_cli/constants.py: every fixed limit, name and pattern the program uses.

Overview: Beginner Guide, chapter "ytmusic_cli/constants.py".
"""


import functools
import importlib.util
import os
import re
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional



# The three big optional libraries are imported only when a command needs
# them: importing yt-dlp alone takes a large part of a second, and
# most commands (cookies, queue, download --status, ...) never use it.
#
# Right before one is first loaded, its files (and those of the libraries it
# runs) are checked: no other account may be able to change them, or that
# account could run code as you (_check_libraries_for). Checking only then
# keeps commands that never load them fast.
_LIBRARY_GROUPS: dict[str, tuple[str, ...]] = {
    "ytmusicapi": ("ytmusicapi", "requests", "urllib3", "certifi", "idna", "charset_normalizer"),
    "yt_dlp": ("yt_dlp", "yt_dlp_ejs", "requests", "urllib3", "certifi", "idna", "charset_normalizer",
               "websockets", "brotli", "mutagen", "Cryptodome"),
    "acoustid": ("acoustid", "audioread", "aifc", "sunau", "chunk", "audioop",
                 "requests", "urllib3", "certifi", "idna", "charset_normalizer"),
    # The Mac's encrypted cookie profiles; also used by yt-dlp.
    "Cryptodome": ("Cryptodome",),
    "PySide6": ("PySide6", "shiboken6"),
    # The Mac's Keychain access (keyring and the libraries it runs) and the process-start times (psutil).
    "keyring": ("keyring", "jaraco", "more_itertools"),
    "psutil": ("psutil",),
}

_PIP_NAMES = {"PySide6": "PySide6-Essentials", "Cryptodome": "pycryptodomex", "aifc": "standard-aifc",
              "sunau": "standard-sunau", "chunk": "standard-chunk", "audioop": "audioop-lts",
              "jaraco": "jaraco.classes", "more_itertools": "more-itertools"}


def _library_problem(root: Path) -> tuple[Path, str] | None:
    """The first file or folder under `root` another account could change, with why; else None.

    Safe means: not a symlink, owned by you or root, not writable by any other
    account (_others_can_write). Uses os.scandir, about 2 microseconds per
    file (yt-dlp, about 2,000 files, takes a few milliseconds).
    Called by: _check_library().
    """
    me = os.getuid()

    def judge(path: Path) -> str:
        """Why one path is unsafe, or "".

        Called by: _library_problem(), for the library folder and then for every file and folder in it.
        """
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return "is a symlink"
        if st.st_uid not in (0, me):
            return f"is owned by another account (uid {st.st_uid})"
        return "can be changed by another account" if _others_can_write(st) else ""
    why = judge(root)
    if why:
        return root, why
    folders = [root] if root.is_dir() else []
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                path = Path(entry.path)
                why = judge(path)
                if why:
                    return path, why
                if entry.is_dir(follow_symlinks=False):
                    folders.append(path)
    return None


@functools.lru_cache(maxsize=None)
def _check_library(name: str) -> None:
    """Raise YTMusicWrapperError if another account could change library `name`; once per run.

    Finds it without importing it; a library that is not installed is skipped.
    Called by: _check_libraries_for().
    """
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        return
    if spec is None or spec.origin in ("built-in", "frozen"):
        return
    # A package has one folder; a namespace package (jaraco) has no file of its own and may have several.
    roots = [Path(p) for p in (spec.submodule_search_locations or [])]
    if not roots and spec.origin:
        roots = [Path(spec.origin)]
    for root in roots:
        try:
            found = _library_problem(root)
        except OSError as exc:
            raise YTMusicWrapperError(f"Cannot check the library {name} ({root}): "
                                      f"{exc.strerror or exc}") from None
        if found:
            path, why = found
            fix = (f"chmod -R go-w '{path}'" if why.startswith("can be changed")
                   else "reinstall it:  pip install --force-reinstall "
                   + _PIP_NAMES.get(name, name.replace('_', '-')))
            raise YTMusicWrapperError(f"Refusing to load {name}: {path} {why}. Fix: {fix}")


def _check_libraries_for(library: str) -> None:
    """Check `library` and every library it runs (_LIBRARY_GROUPS) before it is loaded.

    Called by: _ytmusicapi_class(), _yt_dlp(), _yt_dlp_installed(), _acoustid(),
    ytmusic_gui.launch.run() (for PySide6).
    """
    for name in _LIBRARY_GROUPS[library]:
        _check_library(name)


def _ytmusicapi_class() -> Any:
    """ytmusicapi's YTMusic class, imported on first use.

    Raises YTMusicWrapperError (printed as a normal error) if ytmusicapi is
    not installed, or if another account could change its files.
    Called by: YouTubeMusic.__init__().
    """
    _check_libraries_for("ytmusicapi")
    try:
        from ytmusicapi import YTMusic
    except ModuleNotFoundError:
        raise YTMusicWrapperError("ytmusicapi is not installed. Run:  pip install ytmusicapi") from None
    return YTMusic


@functools.lru_cache(maxsize=1)
def _yt_dlp() -> Any:
    """yt-dlp's Python module, imported on first use; None if it is not installed.

    Raises YTMusicWrapperError if another account could change its files.
    Called by: the download, version and playlist functions that run yt-dlp
    in this process, and _postprocessor_classes().
    """
    _check_libraries_for("yt_dlp")
    try:
        import yt_dlp
    except ModuleNotFoundError:
        return None
    return yt_dlp


@functools.lru_cache(maxsize=1)
def _yt_dlp_installed() -> bool:
    """True if yt-dlp's Python module is installed, WITHOUT importing it.

    Used where a separate process will run it (mpv's yt-dlp launcher), so its
    files are checked here first (_check_libraries_for); raises
    YTMusicWrapperError if another account could change them.
    Called by: _ytdlp_for_mpv(), _ytdlp_command().
    """
    if importlib.util.find_spec("yt_dlp") is None:
        return False
    _check_libraries_for("yt_dlp")
    return True


@functools.lru_cache(maxsize=1)
def _aes() -> Any:
    """pycryptodomex's AES (Cryptodome.Cipher.AES), imported on first use.

    Checked like every library before it is loaded: refused if another
    account could change its files. Raises YTMusicWrapperError with what to
    do if it is not installed (the packaged tool always has it).
    Called by: keyring_logins._seal_cookie_profile(), _open_cookie_profile().
    """
    _check_libraries_for("Cryptodome")
    try:
        from Cryptodome.Cipher import AES
    except ImportError:
        raise YTMusicWrapperError("Saved cookie profiles need the pycryptodomex library, which is not "
                                  "installed. Install the locked libraries (see QUICK START.md), "
                                  "or run: pip install pycryptodomex") from None
    return AES


# Why the acoustid library could not be imported, if it could not (tagging.py says it once).
_ACOUSTID_IMPORT_ERROR: list[str] = []


@functools.lru_cache(maxsize=1)
def _acoustid() -> Any:
    """The optional acoustid module (fingerprint checks), imported on first use; None if missing.

    Raises YTMusicWrapperError if another account could change its files.
    Called by: _harden_acoustid(), _sidecar_fingerprint_lookup().
    """
    _check_libraries_for("acoustid")
    try:
        import acoustid
    except ImportError as exc:
        _ACOUSTID_IMPORT_ERROR.append(f"{type(exc).__name__}: {exc}")
        return None
    return acoustid

_PACKAGE_DIR = Path(__file__).resolve().parent
_HERE = _PACKAGE_DIR.parent
_ENTRY_NAME = "15.0.2_Mac.py"


def _entry_script() -> Path:
    """The program file to start for the internal `_downloader` and `_prefetch` processes.

    The file running now (__main__), if it is a .py file in the project
    folder; otherwise _ENTRY_NAME there.
    Called by: _dl_start_session(), _spawn_prefetcher().
    """
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if main_file:
        path = Path(main_file).resolve()
        if path.parent == _HERE and path.suffix == ".py" and path.is_file():
            return path
    return _HERE / _ENTRY_NAME


def _others_can_write(st: os.stat_result) -> bool:
    """True when an account other than the owner could modify the file.

    World-writable always counts. Group-writable counts unless the group
    is private to the current user: no other member, and no other account
    has it as its primary group. (Ubuntu gives each user such a group and
    creates files group-writable, so a plain 0o020 test would refuse a
    normal setup.) root is not counted as another member: it can change
    anything anyway (a Mac's admin group lists root and you, and Homebrew's
    folders are group-writable by it).

    Called by: _load_tracker(), _untrusted_config().
    """
    if st.st_mode & 0o002:
        return True
    if not st.st_mode & 0o020:
        return False
    try:
        import grp
        import pwd
        me = pwd.getpwuid(os.getuid())
        if any(member not in (me.pw_name, "root") for member in grp.getgrgid(st.st_gid).gr_mem):
            return True
        return any(acct.pw_gid == st.st_gid and acct.pw_uid not in (me.pw_uid, 0)
                   for acct in pwd.getpwall())
    except (ImportError, KeyError, OSError):
        return True


# What the client uses from the tracker file; a file without any of them is not used (it would fail later, mid-call).
_TRACKER_NAMES = ("record_endpoint_call", "commit_endpoint_call", "abort_endpoint_call", "get_current_usage",
                  "SafetyBufferBreachedException", "QuotaExceededException")


def _load_tracker() -> Any:
    """Load the optional yt_tracker.py by explicit path; None if absent.

    Called by: _tracker() (once, the first time the YouTube Music client is made).
    """
    me = os.getuid()
    for folder in (_HERE / "Subprocesses", _HERE):
        candidate = folder / "yt_tracker.py"
        try:
            st = candidate.stat()
            folder_st = folder.stat()
        except OSError:
            continue
        if (not stat.S_ISREG(st.st_mode)
                or st.st_uid not in (0, me) or _others_can_write(st)
                or folder_st.st_uid not in (0, me) or _others_can_write(folder_st)):
            _ui().say(f"Warning: not loading {candidate}: it (or its folder) is "
                  "writable by other users or owned by another user. Running untracked.", error=True)
            continue
        # Python loads byte-code from the folder's __pycache__ before the source, so a folder that others can
        # change would let them run code here even though yt_tracker.py itself looks fine.
        cache = folder / "__pycache__"
        try:
            cache_problem = _library_problem(cache) if cache.exists() else None
        except OSError:
            cache_problem = (cache, "could not be checked")
        if cache_problem is not None:
            _ui().say(f"Warning: not loading {candidate}: {cache_problem[0]} {cache_problem[1]}. "
                      "Running untracked.", error=True)
            continue
        try:
            spec = importlib.util.spec_from_file_location("yt_tracker", candidate)
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules["yt_tracker"] = module
            spec.loader.exec_module(module)
            missing = [name for name in _TRACKER_NAMES if not hasattr(module, name)]
            if missing:
                sys.modules.pop("yt_tracker", None)
                _ui().say(f"Warning: not using {candidate}: it has no {', '.join(missing)}. "
                          "Running untracked.", error=True)
                continue
            return module
        except Exception as exc:  # noqa: BLE001 - your own helper file may fail in any way; a warning is shown
            sys.modules.pop("yt_tracker", None)
            _ui().say(f"Warning: could not load {candidate} "
                  f"({type(exc).__name__}: {exc}). Running untracked.", error=True)
    return None


@functools.lru_cache(maxsize=1)
def _tracker() -> Any:
    """The optional yt_tracker module, or None; loaded on first use, then kept.

    Loading it costs a few milliseconds (it imports logging, json, ...), so only commands that talk to YouTube Music load it,
    and not at all with --no-tracker. Code that uses it always checks for None.
    Called by: YouTubeMusic.__init__().
    """
    return _load_tracker()


# ============================================================================
# 1. CONSTANTS
# ============================================================================

__version__ = "15.0.2_Mac"

# PROG is how the help text spells the command you run.
# Setting YTMUSIC_PROG=./ytmusic makes hints show the
# command you actually type there; any other value is ignored, because PROG is
# printed in hints people copy and run.
BASE_URL = "https://music.youtube.com"
PROG = ("./ytmusic" if os.environ.get("YTMUSIC_PROG") == "./ytmusic"
        else f"python {Path(sys.argv[0]).name or 'ytmusic_cli.py'}")

SEARCH_KINDS = (
    "songs", "videos", "albums", "artists", "playlists",
    "community_playlists", "featured_playlists", "uploads",
)
QUEUE_KINDS = ("song", "album", "playlist")
DOWNLOAD_KINDS = ("song", "album", "playlist")
# The audio formats `download --format` can save.
# flac and wav are lossless containers, but YouTube's audio is already
# compressed: they are bigger, not better. "best" keeps what YouTube sends.
AUDIO_FORMATS = ("m4a", "mp3", "opus", "flac", "wav", "best")
DEFAULT_AUDIO_FORMAT = "m4a"
# The quality each format can be saved at (--quality). Bitrates are what the encoder aims for, in kilobits per second; flac
# and wav choose the bit depth (16-bit is CD's). "auto" keeps YouTube's own
# stream where it already is the format (m4a, opus) and otherwise leaves it to
# ffmpeg's encoder. A bitrate is always applied: when YouTube's stream is
# already AAC or Opus, the tool re-encodes it itself (download._reencode),
# because yt-dlp would copy it and ignore the bitrate. Nothing here can add
# detail that YouTube's audio (about 128-160 kbps, compressed) does not have;
# lower bitrates save space and lose a little each time.
AUDIO_QUALITIES: dict[str, tuple[str, ...]] = {
    "m4a": ("auto", "64k", "96k", "128k", "160k", "192k", "256k"),
    "mp3": ("auto", "64k", "96k", "128k", "160k", "192k", "256k", "320k"),
    "opus": ("auto", "32k", "48k", "64k", "96k", "128k", "160k"),
    "flac": ("auto", "16bit", "24bit"),
    "wav": ("auto", "16bit", "24bit"),
    "best": ("auto",),
}
DEFAULT_AUDIO_QUALITIES: dict[str, str] = {
    "m4a": "128k", "mp3": "192k", "opus": "96k", "flac": "16bit", "wav": "16bit", "best": "auto",
}
ALL_AUDIO_QUALITIES = tuple(dict.fromkeys(q for qs in AUDIO_QUALITIES.values() for q in qs))
# The sample rate (--sample-rate). "auto"
# keeps what YouTube sends (48 kHz, sometimes 44.1); 44.1k is CD's, for older
# players. The lower rates make smaller files on purpose: 32k sounds dull,
# 22.05k is fine for speech and loses music's highs, 16k is phone quality.
# Opus always plays at 48 kHz, so it has no choice; "best" is never converted.
_CONVERTED_RATES = ("auto", "48k", "44.1k", "32k", "22.05k", "16k")
AUDIO_SAMPLE_RATES: dict[str, tuple[str, ...]] = {
    "m4a": _CONVERTED_RATES,
    "mp3": _CONVERTED_RATES,
    "opus": ("auto",),
    "flac": _CONVERTED_RATES,
    "wav": _CONVERTED_RATES,
    "best": ("auto",),
}
DEFAULT_SAMPLE_RATE = "auto"
ALL_SAMPLE_RATES = _CONVERTED_RATES
SAMPLE_RATE_HZ = {"48k": "48000", "44.1k": "44100", "32k": "32000", "22.05k": "22050", "16k": "16000"}
# The channels (--channels). "auto" keeps what YouTube sends (almost
# always stereo); "mono" mixes both sides into one, which roughly halves the
# size of lossless files and lets a low bitrate sound cleaner. "best" is
# never converted, so it has no choice.
_CONVERTED_CHANNELS = ("auto", "stereo", "mono")
AUDIO_CHANNELS: dict[str, tuple[str, ...]] = {
    "m4a": _CONVERTED_CHANNELS,
    "mp3": _CONVERTED_CHANNELS,
    "opus": _CONVERTED_CHANNELS,
    "flac": _CONVERTED_CHANNELS,
    "wav": _CONVERTED_CHANNELS,
    "best": ("auto",),
}
DEFAULT_CHANNELS = "auto"
ALL_CHANNELS = _CONVERTED_CHANNELS
CHANNEL_COUNT = {"stereo": "2", "mono": "1"}
# The highest bitrate (kbps) the encoders can really give, where it is lower
# than the choices in AUDIO_QUALITIES. Above it ffmpeg quietly lowers
# the bitrate, so encoding_problem() refuses the pairing instead.
#   mp3 below 32 kHz (MPEG-2 audio): at most 160 kbps, mono or stereo.
#   AAC (m4a): at most 6144 bits per 1024 samples per channel, so
#   6 x the sample rate in kHz per channel (16 kHz mono: 96 kbps).
_MP3_LOW_RATE_MAX_KBPS = 160
_AAC_BITS_PER_SAMPLE_PER_CHANNEL = 6


def default_quality(audio_format: str) -> str:
    """The built-in default quality of `audio_format` ("auto" for an unknown one).
    Called by: convert_options().
    """
    return DEFAULT_AUDIO_QUALITIES.get(audio_format, "auto")


def quality_problem(audio_format: str, quality: str) -> Optional[str]:
    """Why `quality` does not go with `audio_format` (a sentence), or None when it does.

    Called by: encoding_problem(), cookie_files._PER_FORMAT_SETTINGS (saved defaults).
    """
    allowed = AUDIO_QUALITIES.get(audio_format)
    if allowed is None:
        return f"Choose a format from: {', '.join(AUDIO_FORMATS)}."
    if quality not in allowed:
        return (f"{audio_format} can be saved at: {', '.join(allowed)} (not {quality!r})."
                if len(allowed) > 1 else f"{audio_format} has no quality setting (only 'auto').")
    return None


def sample_rate_problem(audio_format: str, rate: str) -> Optional[str]:
    """Why `rate` does not go with `audio_format` (a sentence), or None when it does.

    Called by: encoding_problem().
    """
    allowed = AUDIO_SAMPLE_RATES.get(audio_format)
    if allowed is None:
        return f"Choose a format from: {', '.join(AUDIO_FORMATS)}."
    if rate not in allowed:
        return (f"{audio_format} can be saved at sample rates: {', '.join(allowed)} (not {rate!r})."
                if len(allowed) > 1 else f"{audio_format} keeps its own sample rate (only 'auto').")
    return None



def channels_problem(audio_format: str, channels: str) -> Optional[str]:
    """Why `channels` does not go with `audio_format` (a sentence), or None when it does.

    Called by: encoding_problem().
    """
    allowed = AUDIO_CHANNELS.get(audio_format)
    if allowed is None:
        return f"Choose a format from: {', '.join(AUDIO_FORMATS)}."
    if channels not in allowed:
        return (f"{audio_format} can be saved as: {', '.join(allowed)} (not {channels!r})."
                if len(allowed) > 1 else f"{audio_format} keeps its own channels (only 'auto').")
    return None


def _max_kbps(audio_format: str, rate: str, channels: str) -> Optional[int]:
    """The highest bitrate `audio_format` can give at this sample rate and channels, or None (no lower limit).

    "auto" rate is YouTube's (44.1 or 48 kHz, where no limit is reached);
    "auto" channels count as stereo (YouTube's audio almost always is).
    Called by: encoding_problem().
    """
    if rate == "auto":
        return None
    hz = int(SAMPLE_RATE_HZ[rate])
    if audio_format == "mp3" and hz < 32000:
        return _MP3_LOW_RATE_MAX_KBPS
    if audio_format == "m4a":
        count = int(CHANNEL_COUNT.get(channels, "2"))
        return _AAC_BITS_PER_SAMPLE_PER_CHANNEL * hz * count // 1000
    return None


def encoding_problem(audio_format: str, quality: str, rate: str, channels: str = "auto") -> Optional[str]:
    """Why these settings cannot make a file together (a sentence), or None when they can.

    Each setting must suit the format (quality_problem, sample_rate_problem,
    channels_problem), and the bitrate must be one the encoder can really
    give at that sample rate (_max_kbps): otherwise ffmpeg would quietly
    make a different file than the one asked for.
    Called by: convert.convert_options().
    """
    problem = (quality_problem(audio_format, quality) or sample_rate_problem(audio_format, rate)
               or channels_problem(audio_format, channels))
    if problem:
        return problem
    if quality.endswith("k"):
        limit = _max_kbps(audio_format, rate, channels)
        if limit is not None and int(quality[:-1]) > limit:
            setup = f"{audio_format} at {rate}" + (f" {channels}" if channels != "auto" else "")
            fixes = ("a lower quality, a higher sample rate or stereo" if audio_format == "m4a" and channels == "mono"
                     else "a lower quality or a higher sample rate")
            return f"{setup} can go up to {limit}k, so {quality} cannot be made. Choose {fixes}."
    return None

_BROWSERS = (
    "brave", "chrome", "chromium", "edge", "firefox",
    "opera", "safari", "vivaldi", "whale",
)

_DEFAULT_LIBRARY = "~/Music/YTMusic"
_INDEX_NAME = ".yt-index.json"
_QUEUE_NAME = ".yt-queue.json"
_LAST_SEARCH_NAME = ".yt-last-search.json"
FALLBACK_ARTIST = "Unknown Artist"
FALLBACK_ALBUM = "Unknown Album"
# The name of a temporary file `convert` makes beside the file it converts: .<12 hex digits>.converting.<format>.
# One pattern, used by the converter and by the library cleanup (download.sweep_leftovers), so both agree on
# exactly which files they may delete.
CONVERT_TEMP_RE = re.compile(r"^\.[0-9a-f]{12}\.converting\.(?:m4a|mp3|opus|flac|wav)\Z")
_AUDIO_EXTS = (".m4a", ".opus", ".mp3", ".flac", ".wav", ".webm", ".mkv", ".mp4")
_ALBUM_BROWSE_PREFIX = "MPREb_"
_STATE_DIR_NAME = "ytmusic-cli"
_START_LOCK_NAME = "mpv-start.lock"
_START_LOCK_WAIT = 30.0
_MAX_FS_COMPONENT_BYTES = 180
# Every mpv we start gets this environment variable, so _reap_orphan_mpv()
# can tell our players from any other mpv on the machine.
_MPV_TAG_ENV = "YTMUSIC_CLI_KEEPALIVE"
_MPV_TAG_FG_PREFIX = "fg-"

_LAST_SEARCH_TTL = 14 * 24 * 60 * 60

_DEFAULT_YTDL_OPTIONS = "extractor-args=youtube:player_client=android"
_KNOWN_CLIENTS = frozenset({
    "web", "android", "ios", "tv", "tv_embedded",
    "mweb", "web_safari", "web_embedded", "android_vr",
})

_DEFAULT_ACOUSTID_KEY_FILE = Path(
    "~/Documents/Programming/Text Files/metadata_AcoustID_APIKey.txt"
)

_COOKIE_DEFAULT_FOLDER = "cookies"
_COOKIE_CONFIG_NAME = "cookies.json"
_COOKIE_CONFIG_MAX_BYTES = 64 * 1024
_COOKIE_MAX_BYTES = 1024 * 1024
_COOKIE_CONTEXTS = ("download", "mpv")
_COOKIE_DOMAINS = ("youtube.com", "google.com")
_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}\Z")
_MPV_COOKIE_COPY = "mpv-cookies.txt"

_RAW_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,128}\Z")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9]{8,64}\Z")
_UNSAFE_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_JSON_UNSAFE_RE = re.compile(
    "[\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
_INVISIBLE_RE = re.compile(
    "[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]"
)
_ALLOWED_HOSTS = ("music.youtube.com", "youtube.com", "youtu.be", "www.youtube.com")
# /opt/homebrew/bin is Homebrew on an Apple-silicon Mac (on an Intel Mac it
# is /usr/local/bin). A window started from the Dock does not have Homebrew
# on its PATH, so the folder is listed here (14.1.3_Mac). _resolve_tool still
# accepts only files owned by root or by you that nobody else can change.
_TRUSTED_MPV = ("/usr/bin/mpv", "/usr/local/bin/mpv", "/snap/bin/mpv", "/opt/homebrew/bin/mpv")
_TRUSTED_YTDLP = ("/usr/bin/yt-dlp", "/usr/local/bin/yt-dlp", "/opt/homebrew/bin/yt-dlp")
_TRUSTED_FFMPEG = ("/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/homebrew/bin/ffmpeg")
_TRUSTED_FFPROBE = ("/usr/bin/ffprobe", "/usr/local/bin/ffprobe", "/opt/homebrew/bin/ffprobe")
_TRUSTED_FPCALC = ("/usr/bin/fpcalc", "/usr/local/bin/fpcalc", "/opt/homebrew/bin/fpcalc")
_TRUSTED_GPG_DIRS = ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin")
_TRUSTED_NOTIFY = ("/usr/bin/notify-send", "/usr/local/bin/notify-send")
_TRUSTED_GIT = ("/usr/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")
_TRUSTED_SSH_KEYGEN = ("/usr/bin/ssh-keygen", "/usr/local/bin/ssh-keygen", "/opt/homebrew/bin/ssh-keygen")

# `update` (updates.py) fetches only from this address and branch, whatever .git/config says, and
# applies a commit only when it is signed by a key listed in the signers file (an ssh
# allowed-signers file in the package folder, read from the copy already installed).
# Each copy (Linux, Mac) has its own address; updates.py itself is the same in both.
UPDATE_URL = "https://github.com/amariappl3/Music-Sample-Tool-Mac.git"
UPDATE_BRANCH = "main"
UPDATE_SIGNERS_NAME = "update-signers"
_YTDL_EXTRACTOR_ARG_KEYS = frozenset({
    "player_client", "player_skip", "skip", "lang", "formats", "po_token",
    "visitor_data", "data_sync_id", "player_js_variant", "fetch_pot",
    "pot_trace", "playback_wait", "webpage_skip",
})
_YTDL_ARG_VALUE_RE = re.compile(r"^[A-Za-z0-9_.+%,=-]{0,512}\Z")
# A one-line Python program that runs yt-dlp. It first removes the
# current folder from Python's search path, so a file named yt_dlp.py
# lying in that folder can never be loaded instead of the real one.
_YTDLP_BOOTSTRAP = (
    "import sys; sys.path[:] = [p for p in sys.path if p not in ('', '.')]; "
    "import yt_dlp; sys.exit(yt_dlp.main())"
)
# The text of the small program mpv runs instead of plain yt-dlp.
# _ytdlp_for_mpv() fills in the four __NAME__ placeholders and saves it
# as "yt-dlp" inside mpv's private folder. What it does:
#   split()       picks the yt-dlp options and the link out of mpv's call
#   cache_file()  where the answer for one link is kept (resolved-*.json)
#   load_fresh()  reuse a kept answer younger than 2 hours
#   resolve()     run the real yt-dlp (with the EXTRA isolation options)
#                 and work out when the stream link may be opened
#   --ytm-prefetch LINK   called by the look-ahead helper: resolve early
#   normal call   answer from the cache or resolve now, wait until the
#                 link is ready, then print yt-dlp's JSON for mpv
# It is a string, not code of this file, so it has no comments inside.
_YTDLP_LAUNCHER_FOR_MPV = """\
import sys
sys.path[:] = [p for p in sys.path if p not in ('', '.')]
import hashlib, json, os, subprocess, time
HERE = __DIR__
FIXED_WAIT = __WAIT__
BOOT = __BOOT__
EXTRA = __EXTRA__
FALLBACK_WAIT, MAX_WAIT, TTL = 5.0, 30.0, 7200.0
ARGS_FILE = os.path.join(HERE, 'ytdl-args.json')


def trace(what):
    if os.environ.get('YTMUSIC_TRACE', '').strip().lower() in ('', '0', 'false', 'no', 'off'):
        return
    try:
        print('[trace] ytdl-launcher: ' + what, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        return


def split(args):
    if '-J' not in args:
        return None, None
    if '--' in args:
        i = args.index('--')
        if len(args) - i == 2:
            return args[:i], args[i + 1]
        return None, None
    if args and args[-1].startswith(('http://', 'https://')):
        return args[:-1], args[-1]
    return None, None


def cache_file(opts, url):
    digest = hashlib.sha256(json.dumps([opts, url]).encode('utf-8')).hexdigest()
    return os.path.join(HERE, 'resolved-' + digest + '.json')


def save(path, obj):
    tmp = '%s.tmp%d' % (path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(obj, fh)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_fresh(path):
    try:
        with open(path, encoding='utf-8') as fh:
            entry = json.load(fh)
        if time.time() - float(entry['created']) < TTL and isinstance(entry['text'], str):
            return entry
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def forget(path):
    # Delete a saved answer that must not be used again (one that was refused).
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        trace('could not delete a refused answer (%s)' % type(exc).__name__)


def resolve(opts, url):
    proc = subprocess.run([sys.executable, '-c', BOOT] + EXTRA + list(opts) + ['--', url],
                          stdout=subprocess.PIPE)
    text = proc.stdout.decode('utf-8', 'replace')
    now = time.time()
    ready = now + (FALLBACK_WAIT if FIXED_WAIT is None else FIXED_WAIT)
    if proc.returncode == 0 and FIXED_WAIT is None:
        try:
            info = json.loads(text)
            formats = [info] + list(info.get('requested_formats') or [])
            times = [f.get('available_at') for f in formats if isinstance(f, dict)]
            times = [x for x in times if isinstance(x, (int, float)) and not isinstance(x, bool)]
            if times:
                ready = min(max(times) + 0.5, now + MAX_WAIT)
        except (ValueError, AttributeError, TypeError) as exc:
            trace('could not read when the stream is ready (%s); using the fixed wait'
                  % type(exc).__name__)
    return proc.returncode, text, ready


# Every control character (0 to 31 and 127), line breaks included. mpv 0.42 refuses
# the same set in a playlist-entry URL, and older mpv builds do not check at all.
CONTROL_CHARS = frozenset([chr(code) for code in range(32)] + [chr(127)])
# Free text that mpv never reads (descriptions, tags, comments). Their subtrees are
# skipped, because they routinely contain line breaks. Every other string is checked,
# so a field mpv does read cannot slip through by having an unexpected name.
FREE_TEXT_FIELDS = frozenset(['description', 'tags', 'categories', 'comments'])
MAX_ANSWER_DEPTH = 50


def field_problem(value, depth):
    if depth > MAX_ANSWER_DEPTH:
        return 'nests deeper than 50 levels'
    if isinstance(value, dict):
        for name, item in value.items():
            if name in FREE_TEXT_FIELDS:
                continue
            found = field_problem(item, depth + 1)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = field_problem(item, depth + 1)
            if found:
                return found
    elif isinstance(value, str) and not CONTROL_CHARS.isdisjoint(value):
        return ('contains a line break or control character in a field mpv reads '
                '(the CVE-2026-123095 injection pattern)')
    return None


# Why mpv must not get this yt-dlp answer: a short reason, or None if it may.
def answer_problem(text):
    try:
        answer = json.loads(text)
    except (ValueError, RecursionError):
        return 'is not valid JSON, or nests too deeply'
    return field_problem(answer, 0)


def note_refusal(problem, url):
    # Leave the reason in this session's folder, where the player reads it (MpvSession.refusal_note
    # for the latest one, refusal_log.read_session_refusals for the list that marks queue entries).
    entry = {'time': time.time(), 'reason': problem, 'url': url[:300]}
    try:
        save(os.path.join(HERE, 'ytdl-refusal.json'), entry)
        log_path = os.path.join(HERE, 'ytdl-refusals.jsonl')
        if not os.path.exists(log_path) or os.path.getsize(log_path) < 65536:
            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'a', encoding='utf-8') as fh:
                fh.write(json.dumps(entry) + '\\n')
    except (OSError, TypeError, ValueError) as exc:
        trace('could not record the refusal (%s)' % type(exc).__name__)


argv = sys.argv[1:]
if len(argv) == 2 and argv[0] == '--ytm-prefetch':
    try:
        with open(ARGS_FILE, encoding='utf-8') as fh:
            opts = json.load(fh)
    except (OSError, ValueError):
        sys.exit(3)
    if not isinstance(opts, list) or not all(isinstance(o, str) for o in opts):
        sys.exit(3)
    path = cache_file(opts, argv[1])
    kept = load_fresh(path)
    if kept is not None:
        if answer_problem(kept['text']) is None:
            sys.exit(0)
        forget(path)                     # kept, but refused: never used again
    for name in os.listdir(HERE):
        if name.startswith('resolved-') and load_fresh(os.path.join(HERE, name)) is None:
            try:
                os.unlink(os.path.join(HERE, name))
            except OSError as exc:
                trace('could not delete an old look-ahead answer (%s)' % type(exc).__name__)
    code, text, ready = resolve(opts, argv[1])
    if code == 0 and text.strip():
        if answer_problem(text) is not None:
            trace('look-ahead: a refused answer is not kept')
            sys.exit(1)
        save(path, {'created': time.time(), 'ready_at': ready, 'text': text})
    sys.exit(code)

opts, url = split(argv)
if url is None:
    sys.argv[1:1] = EXTRA
    import yt_dlp
    sys.exit(yt_dlp.main())

try:
    save(ARGS_FILE, opts)
except (OSError, TypeError, ValueError) as exc:
    trace('could not save the options for the look-ahead helper (%s); '
          'the next track is not fetched early' % type(exc).__name__)
cache_path = cache_file(opts, url)
entry = load_fresh(cache_path)
if entry is not None and answer_problem(entry['text']) is not None:
    forget(cache_path)                   # a kept answer that fails the check is never used
    trace('a kept answer was refused; asking yt-dlp again')
    entry = None
if entry is not None:
    text, ready = entry['text'], float(entry.get('ready_at') or 0)
else:
    code, text, ready = resolve(opts, url)
    if code != 0:
        sys.stdout.buffer.write(text.encode('utf-8'))
        sys.exit(code)
problem = answer_problem(text)
if problem is not None:
    print('ytdl-launcher: refused a yt-dlp answer that ' + problem, file=sys.stderr, flush=True)
    note_refusal(problem, url)
    sys.exit(1)
delay = min(ready - time.time(), MAX_WAIT)
if delay > 0:
    time.sleep(delay)
sys.stdout.buffer.write(text.encode('utf-8'))
sys.stdout.flush()
sys.exit(0)
"""
_MAX_STREAM_WAIT = 30.0
_PREFETCH_AHEAD = 2
_PREFETCH_POLL = 2.0
_ID_PREFIXES = ("MPREb_", "OLAK5uy_", "VL", "PL", "UC", "RD", "OL", "FL")

_MIN_YTDLP_VERSION = "2026.06.09"
_MIN_MPV_VERSION = (0, 42, 0)

_MAX_INPUT = 2048
_MAX_QUERY = 1000
_MAX_METADATA = 512
_MAX_PROMPT = 64
_MAX_PROMPT_INVALID = 5
_MAX_JSON_BYTES = 10 * 1024 * 1024
# The library index grows with the library (about 270 bytes per track): 64 MB is roughly 240,000 tracks.
_MAX_INDEX_FILE_BYTES = 64 * 1024 * 1024
_MAX_LIMIT = 500
_MAX_PARALLEL = 16
_MAX_INDEX = 500
_MAX_START = 10000
_MAX_STDERR_BYTES = 8192
_ALBUM_FILL_MODES = ("ask", "playlist", "loose", "search", "versions", "none")
_SEARCH_TITLE_RATIO = 0.85
_LOOSE_TITLE_RATIO = 0.8

_JITTER_RANGE = (0.4, 1.2)
_BACKOFF_BASE = 3.0
_BACKOFF_JITTER = (0.5, 1.5)
_MAX_ATTEMPTS = 3
_TRANSIENT_MARKERS = (
    "429", "too many requests", "rate limit", "rate-limit",
    "temporarily unavailable", "try again", "connection reset",
    "connection aborted", "connection refused", "name or service not known",
    "temporary failure in name resolution", "timed out", "timeout",
    "server error", "internal server error", "bad gateway",
    "service unavailable", "gateway timeout", " 500", " 502", " 503", " 504",
    "ssl", "eof occurred in violation", "ssleoferror",
    "unexpected_eof", "ssl: unexpected_eof",
)

_PLAYBACK_VERIFY_SECONDS = 25.0
_PLAYBACK_RETRY_DELAY = 5.0
_PLAYBACK_RETRY_MAX = 3
_MPV_REPLY_TIMEOUT = 5.0
_ORPHAN_MIN_AGE = 15.0
_FFMPEG_TIMEOUT = 600.0

_DL_NORMAL_THREADS = 2
_DL_SOCKET_NAME = "downloader.sock"
_DL_START_LOCK_NAME = "downloader.lock"
_DL_ATTENTION_NAME = "download-attention"      # the fixed, read-only banner file
_DL_ALBUMFILL_NAME = "download-albumfill"
_DL_REPORTS_NAME = "download-reports.json"
_DL_TRACE_NAME = "downloader.trace"            # the session's trace (YTMUSIC_TRACE=1 only)
_DL_IDLE_EXIT = 600.0          # seconds with nothing to do before the session quits
_DL_QUESTION_MAX_AGE = 21600.0 # an unanswered question is dropped after 6 hours
_DL_MAX_UNSAVED_REPORTS = 50   # job reports kept in memory while the disk refuses them
_DL_REQUEST_MAX = 4 * 1024 * 1024
_DL_MAX_TRACKS = 1000
_DL_MAX_QUESTIONS = 200
_DL_MAX_WAITING = 5000
_DL_READ_TIMEOUT = 10.0        # seconds one socket message may take to arrive
_DL_NUMBER_MAX = 100000
_DL_MAX_REPORTS = 20
_DL_NOTE_LIFETIME = 48 * 3600       # seconds a warning, a failure text or a job log is kept
_DL_NOTES_PER_JOB = 20              # warnings kept in a job's report (the rest stay in its log)
_DL_LOG_MAX_BYTES = 256 * 1024      # a job's log stops growing here (the report still gets notes)
_DL_LOG_PREFIX = "job-"
_DL_LOG_SUFFIX = ".log"
_DL_START_WAIT = 8.0           # seconds a command waits for a new session to be ready
_DL_STOP_WAIT = 300.0          # seconds `--stop` lets a running track finish
_DL_SOCKET_PATH_MAX = 100      # unix socket paths must stay under about 108 bytes
# The one sentence the banner and the desktop notice show. It is fixed: no
# title, path, link or name is ever added to it.
_ATTENTION_TEXT = (
    "You have a download issue that needs resolving. Use -> download --status "
    "to get updates about potential problems that need your input for resolution."
)
_ALBUMFILL_TEXT = (
    "An album you queued or downloaded is missing tracks and no menu could ask "
    "you how to fill them. Run it again with --album-fill playlist, loose, "
    "versions or search (see: help download)."
)


class YTMusicWrapperError(Exception):
    """Any error the CLI should print cleanly to the user."""


class UntrustedProgramError(YTMusicWrapperError):
    """UNTRUSTED-BROWSER: a browser program failed the ownership check (_program_trust).
    """


if TYPE_CHECKING:                       # for the type hint only: no import at run time
    from .ui import TerminalUI


def _ui() -> "TerminalUI":
    """The user interface in use (ui.get_ui()), imported when first needed.

    ui.py imports this module, so this module cannot import ui.py at the
    top; the import here happens only when a warning is shown, by then
    both are loaded. Messages then reach the window too, not only a terminal.
    Defined once, here; hardening.py imports it (it already imports this module).
    Called by: the warnings in this module and in hardening.py.
    """
    from .ui import get_ui
    return get_ui()
