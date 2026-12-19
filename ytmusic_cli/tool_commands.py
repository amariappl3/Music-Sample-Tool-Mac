"""ytmusic_cli/tool_commands.py: starting yt-dlp and mpv safely (section 3, continued).

The code that decides HOW the tool runs the two programs it depends on: which
yt-dlp and mpv are trusted, whether a configuration file the tool did not
write may be read (it is refused), the options and arguments each program is
started with, and the clean-up of a search query or a link before either
sees it. The input checks and path helpers these use stay in hardening.py;
this module only builds on them (it imports hardening, never the reverse).

Overview: Beginner Guide, chapter "ytmusic_cli/tool_commands.py".
"""


import contextlib
import functools
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from .constants import (
    _AUDIO_EXTS, _DEFAULT_YTDL_OPTIONS, _MIN_YTDLP_VERSION, _others_can_write, _TRUSTED_MPV, _yt_dlp_installed,
    _YTDL_ARG_VALUE_RE, _YTDL_EXTRACTOR_ARG_KEYS, _YTDLP_BOOTSTRAP, _YTDLP_ENV_KEYS, _YTDLP_ENV_PREFIXES,
    _YTDLP_RESOLVE_TIMEOUT, YTMusicWrapperError,
)
from .hardening import (
    _env_flag, _resolve_tool, _resolve_ytdlp, _stream_wait_seconds, _strip_control, _strip_invisible, _trace, _ui,
    _validate_host, _version_tuple,
)


# ============================================================================
# 3. HARDENING HELPERS (continued): yt-dlp and mpv
# ============================================================================

_MPV_YTDL_SUPPORT_CACHE: dict[tuple[str, float], bool] = {}


def _isolation_settings() -> tuple[bool, bool]:
    """Read the hardening switches. Returns (isolate_ytdlp, mpv_no_config).

    YTMUSIC_STRICT=1 turns both on and 0 turns both off. Otherwise
    isolate_ytdlp is on unless YTMUSIC_YTDLP_USER_CONFIG is set, and
    mpv_no_config is off unless YTMUSIC_MPV_NO_CONFIG is set.
    Called by: _ytdlp_isolated(), _mpv_no_config().
    """
    strict = os.environ.get("YTMUSIC_STRICT", "").strip().lower()
    if strict in ("1", "true", "yes", "on"):
        return True, True
    if strict in ("0", "false", "no", "off"):
        return False, False
    return (not _env_flag("YTMUSIC_YTDLP_USER_CONFIG"),
            _env_flag("YTMUSIC_MPV_NO_CONFIG"))


def _config_locations(kind: str) -> list[Path]:
    """List the places yt-dlp (kind="yt-dlp") or mpv (kind="mpv") reads
    settings, scripts and plugins from. Used by _untrusted_config().

    Called by: _untrusted_config().
    """
    try:
        home = Path.home()
    except RuntimeError:
        return []
    xdg_raw = os.environ.get("XDG_CONFIG_HOME", "")
    xdg = Path(xdg_raw) if xdg_raw.startswith("/") else home / ".config"
    if kind == "mpv":
        mpv_home = os.environ.get("MPV_HOME", "")
        if mpv_home.startswith("/"):
            return [Path(mpv_home)]
        return [xdg / "mpv", home / ".mpv"]
    return [xdg / "yt-dlp", xdg / "yt-dlp.conf", xdg / "yt-dlp-plugins",
            home / ".yt-dlp", home / "yt-dlp.conf", home / "yt-dlp-plugins"]


@functools.lru_cache(maxsize=4)
def _untrusted_config(kind: str) -> Optional[Path]:
    """Return the first config path another account could change, else None.

    A config file, script or plugin is code that runs as you. If someone
    else can write to it, they can run code as you. This walks each config
    location (and the folders above it, up to your home) looking for
    anything owned by another user or writable by others.
    Called by: _ytdlp_isolated(), _mpv_no_config().
    """
    me = os.getuid()

    def unsafe(path: Path) -> bool:
        """True if `path` exists and another account owns it or can change it.

        Called by: _untrusted_config().
        """
        try:
            st = path.stat()
        except OSError:
            return False
        return st.st_uid not in (0, me) or _others_can_write(st)

    try:
        home: Optional[Path] = Path.home()
    except RuntimeError:
        home = None
    budget = 2000
    for top in _config_locations(kind):
        if not top.exists():
            continue
        if home is not None and home in top.parents:
            for parent in top.parents:
                if unsafe(parent):
                    return parent
                if parent == home:
                    break
        if unsafe(top):
            return top
        if not top.is_dir():
            continue
        for folder, dirs, files in os.walk(top):
            for name in dirs + files:
                budget -= 1
                if budget < 0:
                    return None
                inner = Path(folder) / name
                if unsafe(inner):
                    return inner
    return None


@functools.lru_cache(maxsize=1)
def _ytdlp_isolated() -> bool:
    """Decide, once per run, whether yt-dlp must ignore your config and plugins.

    True by default. When it is True this also sets YTDLP_NO_PLUGINS=1 in
    our environment, which yt-dlp itself obeys; every yt-dlp we start
    later inherits it. If you opted out but the config could be changed by
    another account, isolation is forced on and a warning is printed.
    Called by: _prepare_run(), _download_once(), _ytdlp_flat_playlist(), _ytdlp_for_mpv(), _mpv_common_args(),
    services.startup().
    """
    isolate, _no_config = _isolation_settings()
    if not isolate:
        bad = _untrusted_config("yt-dlp")
        if bad is not None:
            _ui().say(f"Warning: {bad} can be changed by another account, so your "
                  "yt-dlp config and plugins are being ignored for safety.", error=True)
            isolate = True
    _trace("_ytdlp_isolated", "your yt-dlp config and plugins are "
           + ("ignored" if isolate else "allowed"))
    if isolate:
        os.environ["YTDLP_NO_PLUGINS"] = "1"
    return isolate


@functools.lru_cache(maxsize=1)
def _mpv_no_config() -> bool:
    """Decide, once per run, whether mpv is started with --no-config.

    False by default (your mpv.conf and scripts load). Forced to True, with
    a warning, when another account could change your mpv config folder.
    Called by: _mpv_common_args().
    """
    _isolate, no_config = _isolation_settings()
    if not no_config:
        bad = _untrusted_config("mpv")
        if bad is not None:
            _ui().say(f"Warning: {bad} can be changed by another account, so mpv is "
                  "started with --no-config (your mpv settings and scripts are "
                  "not loaded).", error=True)
            no_config = True
    _trace("_mpv_no_config", "mpv starts " + ("without" if no_config else "with")
           + " your mpv.conf and scripts")
    return no_config


@functools.lru_cache(maxsize=1)
def _ytdlp_module_isolation_flags() -> tuple[str, ...]:
    """The yt-dlp options that switch off its config file and plugins.

    --no-plugin-dirs is added only when the installed yt-dlp knows it. If the
    check itself fails, a warning says so (once per run, thanks to the cache):
    without that flag, yt-dlp may load plugins from your plugin folders.

    Called by: _ytdlp_for_mpv(), only for a yt-dlp older than _NO_PLUGIN_DIRS_SINCE.
    """
    flags = ["--ignore-config"]
    try:
        from yt_dlp.options import create_parser
        has_flag = create_parser().has_option("--no-plugin-dirs")
    except ImportError as exc:
        _ui().say(f"Warning: could not load yt-dlp's option list ({exc}); yt-dlp plugins "
              "are not switched off for playback.", error=True)
        _trace("_ytdlp_module_isolation_flags", f"yt_dlp.options import failed: {exc!r}")
        return tuple(flags)
    except Exception as exc:  # noqa: BLE001 - any yt-dlp internal change lands here; reported, not hidden
        _ui().say(f"Warning: could not check yt-dlp's options ({type(exc).__name__}: {exc}); "
              "yt-dlp plugins are not switched off for playback.", error=True)
        _trace("_ytdlp_module_isolation_flags", f"option check failed: {exc!r}")
        return tuple(flags)
    if has_flag:
        flags.append("--no-plugin-dirs")
    else:
        _trace("_ytdlp_module_isolation_flags",
               "this yt-dlp has no --no-plugin-dirs; plugins may load (update yt-dlp)")
    return tuple(flags)


def _ytdl_launcher_source(private_dir: Path, wait: Optional[float], boot: str, extra: list[str],
                         timeout: float = _YTDLP_RESOLVE_TIMEOUT) -> str:
    """The text of mpv's yt-dlp launcher: ytdl_launcher.py with its five SET-BY-LOADER lines filled in.

    Stops with YTMusicWrapperError when the file cannot be read or one of the five lines is missing or
    appears twice (a damaged package must not quietly give a launcher with the wrong settings).
    Called by: _ytdlp_for_mpv().
    """
    path = Path(__file__).with_name("ytdl_launcher.py")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise YTMusicWrapperError(f"The yt-dlp launcher file is missing or unreadable ({path.name}): "
                                  f"{exc.strerror or exc}. Copy the whole ytmusic_cli folder again.") from exc
    for name, value in (("HERE", str(private_dir)), ("FIXED_WAIT", wait), ("BOOT", boot),
                        ("EXTRA", extra), ("RESOLVE_TIMEOUT", timeout)):
        replacement = f"{name} = {value!r}"
        text, count = re.subn(rf"^{name}(?:: [^=\n]+)? = [^\n]*# SET-BY-LOADER$",
                              lambda _match: replacement, text, flags=re.MULTILINE)
        if count != 1:
            raise YTMusicWrapperError(f"The yt-dlp launcher file ({path.name}) is damaged: the line for {name} "
                                      f"was found {count} times, not once. Copy the whole ytmusic_cli folder again.")
    return text


# The isolation options the launcher passes when yt-dlp is isolated. --no-plugin-dirs came with yt-dlp 2025.03.21
# (_NO_PLUGIN_DIRS_SINCE), long before _MIN_YTDLP_VERSION. The launcher is written with both, and the version its
# test run prints says whether that yt-dlp knows them; only an older one makes this process ask yt-dlp's option
# parser (_ytdlp_module_isolation_flags, a slow import). The test run alone cannot tell: yt-dlp answers --version
# before it checks the other options. Linux 15.4.5, Mac 15.4.6.
_ISOLATION_FLAGS = ("--ignore-config", "--no-plugin-dirs")
_NO_PLUGIN_DIRS_SINCE = "2025.03.21"


def _ytdlp_for_mpv(private_dir: Path, while_testing: Optional[Callable[[str], None]] = None) -> str:
    """Decide which yt-dlp mpv should run, and return its path.

    Preferred: write a small launcher script into mpv's private folder.
    The launcher (ytmusic_cli/ytdl_launcher.py) runs the yt-dlp of THIS
    Python, adds the isolation options, waits before handing over a fresh
    stream link, gives up on a yt-dlp that does not answer, and keeps
    answers for the look-ahead helper.
    Fallback: the system yt-dlp program, when the module is missing or the
    launcher does not start.

    The launcher's test run (`yt-dlp --version` through it) takes about a quarter of a second, nearly all of
    it Python loading yt-dlp. Linux 15.4.5, Mac 15.4.6: it runs in the background while `while_testing(launcher path)`
    does other work (the caller starts mpv there, which does not run yt-dlp until it is given a link), and
    the launcher is first written with _ISOLATION_FLAGS instead of asking yt-dlp's option parser in this
    process. Only when the version the test prints is older than _NO_PLUGIN_DIRS_SINCE is the option parser
    asked, and the launcher written again with the options it knows and tested again, so such a yt-dlp is
    still used through the launcher, as before. When the result is not the launcher, the caller must not
    keep what `while_testing` started with it.
    Called by: MpvSession._open_persistent_now().
    """
    if _yt_dlp_installed():
        launcher = private_dir / "yt-dlp"

        def start_test(extra: list[str]) -> "subprocess.Popen[str]":
            """Write the launcher with `extra` as its isolation options and start its test run (not waited for)."""
            bootstrap = _ytdl_launcher_source(private_dir, _stream_wait_seconds(), _YTDLP_BOOTSTRAP, extra)
            # -I: no PYTHON* variables (mpv passes on the whole environment), no user site folder, nothing from
            # the current folder. Not -S: with -c there is no entry file to check the start-up files and then
            # load them, and yt-dlp lives in those folders. The files were checked when this program started.
            script = (f'#!/bin/sh\nexec {shlex.quote(sys.executable)} '
                      f'-I -c {shlex.quote(bootstrap)} "$@"\n')
            with contextlib.suppress(FileNotFoundError):
                launcher.unlink()                # only a second try finds one: our own, in our private folder
            fd = os.open(launcher, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                         | getattr(os, "O_NOFOLLOW", 0), 0o700)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(script)
            return subprocess.Popen([str(launcher), "--version"], stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    cwd=str(private_dir), env=_ytdlp_child_env())

        def test_version(probe: "subprocess.Popen[str]") -> str:
            """The yt-dlp version the launcher's test run printed, or "" when the test failed."""
            try:
                out, _err = probe.communicate(timeout=30.0)
            except subprocess.TimeoutExpired:
                probe.kill()
                probe.communicate()
                _trace("_ytdlp_for_mpv", "launcher test gave no answer in 30 s")
                return ""
            if probe.returncode == 0 and out.strip():
                return out.strip().splitlines()[0]
            _trace("_ytdlp_for_mpv", f"launcher test failed (exit {probe.returncode})")
            return ""

        isolate = _ytdlp_isolated()
        extra = list(_ISOLATION_FLAGS) if isolate else []
        probe: Optional["subprocess.Popen[str]"] = None
        try:
            probe = start_test(extra)
            if while_testing is not None:
                while_testing(str(launcher))
            version = test_version(probe)
            if version and isolate and _version_tuple(version) < _version_tuple(_NO_PLUGIN_DIRS_SINCE):
                known = list(_ytdlp_module_isolation_flags())
                if known != extra:
                    _trace("_ytdlp_for_mpv", f"yt-dlp {version} is older than {_NO_PLUGIN_DIRS_SINCE}: "
                           "writing the launcher again with the options it knows")
                    probe = start_test(known)
                    version = test_version(probe)
            if version:
                return str(launcher)
            _trace("_ytdlp_for_mpv", "using the yt-dlp program instead")
        except OSError as exc:
            _trace("_ytdlp_for_mpv", f"launcher could not run ({exc!r}); "
                   "using the yt-dlp program instead")
        finally:
            if probe is not None and probe.poll() is None:      # `while_testing` failed: stop the test run
                probe.kill()
                probe.communicate()
    path = _resolve_ytdlp()
    _warn_if_ytdlp_old(path)
    return path


def _ytdlp_command() -> list[str]:
    """The command (as a list) that runs yt-dlp for our own subprocess calls.

    Run it with env=_ytdlp_child_env(). -I as in _ytdlp_for_mpv().
    Called by: _probe_stream_error().
    """
    if _yt_dlp_installed():
        return [sys.executable, "-I", "-c", _YTDLP_BOOTSTRAP]
    return [_resolve_ytdlp()]


def _ytdlp_child_env() -> dict[str, str]:
    """The environment a yt-dlp we start is given: only _YTDLP_ENV_KEYS and LC_* from ours.

    Called by: _ytdlp_for_mpv() (its test run), playback._probe_stream_error().
    """
    return {key: value for key, value in os.environ.items()
            if key in _YTDLP_ENV_KEYS or key.startswith(_YTDLP_ENV_PREFIXES)}


@functools.lru_cache(maxsize=4)
def _ytdlp_binary_version(path: str) -> str:
    """Ask a yt-dlp program for its version; "" if it cannot be run.

    Called by: _mpv_common_args(), _playback_failed_hint(),
    _warn_if_ytdlp_old().
    """
    try:
        out = subprocess.run([path, "--version"], capture_output=True,
                             text=True, timeout=10.0)
        return (out.stdout or "").strip().splitlines()[0] if out.stdout.strip() else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _warn_if_ytdlp_old(path: str) -> None:
    """Print a warning when the system yt-dlp is older than the minimum.

    Called by: _ytdlp_for_mpv().
    """
    version = _ytdlp_binary_version(path)
    if version and _version_tuple(version) < _version_tuple(_MIN_YTDLP_VERSION):
        _ui().say(f"Warning: mpv will use {path} (yt-dlp {version}), which is older "
            f"than {_MIN_YTDLP_VERSION}. Old yt-dlp often fails on YouTube "
            f"with 'Requested format is not available'. Update it "
            f"(pip install -U yt-dlp inside your venv) or remove the old copy.", error=True)


def _mpv_supports_ytdl_raw_options(mpv_bin: str) -> bool:
    """True if this mpv understands --ytdl-raw-options (very old ones do not).

    Called by: _mpv_common_args().
    """
    try:
        key = (mpv_bin, Path(mpv_bin).stat().st_mtime)
    except OSError:
        return False
    if key in _MPV_YTDL_SUPPORT_CACHE:
        return _MPV_YTDL_SUPPORT_CACHE[key]
    try:
        result = subprocess.run(
            [mpv_bin, "--list-options"],
            capture_output=True, text=True, timeout=5.0,
        )
        supported = "ytdl-raw-options" in (result.stdout or "")
    except (OSError, subprocess.TimeoutExpired):
        supported = False
    _MPV_YTDL_SUPPORT_CACHE[key] = supported
    return supported


def _safe_mpv_ytdl_option(raw: str) -> Optional[tuple[str, str]]:
    """Accept only one harmless form of MPV_YTDL_OPTIONS.

    Allowed: extractor-args=youtube:NAME=VALUE[;NAME=VALUE] with NAME from
    _YTDL_EXTRACTOR_ARG_KEYS. Anything else (exec, proxy ...) returns None,
    so the environment variable cannot be used to run commands.

    Called by: _probe_stream_error(), _ytdl_options_arg(), playback._forced_clients().
    """
    key, sep, value = raw.partition("=")
    if not sep or key.strip().lower() != "extractor-args":
        return None
    extractor, sep, arg_text = value.strip().partition(":")
    if not sep or extractor.lower() not in ("youtube", "youtubetab"):
        return None
    for part in arg_text.split(";"):
        name, _, arg_value = part.partition("=")
        if name.lower().replace("-", "_") not in _YTDL_EXTRACTOR_ARG_KEYS:
            return None
        if not _YTDL_ARG_VALUE_RE.match(arg_value):
            return None
    return "extractor-args", f"{extractor.lower()}:{arg_text}"


def _ytdl_options_arg(private_dir: Path,
                      extra_flags: tuple[str, ...] = ()) -> Optional[str]:
    """Build the value for mpv's --ytdl-raw-options, or None if empty.

    Combines MPV_YTDL_OPTIONS (by default none: yt-dlp picks its clients), the login from
    MPV_YTDL_COOKIES (browser, saved profile or file; see _mpv_cookie_entry())
    and any `extra_flags` (value-less yt-dlp options). `private_dir` is the
    new mpv's own folder, where a cookie file copy is put.
    Each value is written as %LENGTH%VALUE, mpv's way of quoting.
    Called by: _mpv_common_args().
    """
    # Imported here, not at the top: cookie_files imports this module, and the
    # name is only needed when this runs.
    from .cookie_files import _mpv_cookie_entry
    entries: list[tuple[str, str]] = [(flag, "") for flag in extra_flags]
    raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip() or _DEFAULT_YTDL_OPTIONS
    if raw.lower() not in ("", "none", "off", "default"):
        option = _safe_mpv_ytdl_option(raw)
        if option is None:
            _ui().say("Warning: MPV_YTDL_OPTIONS ignored. Only this form is accepted: "
                  "extractor-args=youtube:NAME=VALUE[;NAME=VALUE] with NAME one of: "
                  f"{', '.join(sorted(_YTDL_EXTRACTOR_ARG_KEYS))}.", error=True)
        else:
            entries.append(option)
    cookie = _mpv_cookie_entry(private_dir)
    if cookie is not None:
        entries.append(cookie)
    if not entries:
        return None
    return ",".join(f"{k}=%{len(v.encode('utf-8'))}%{v}" for k, v in entries)


def _sanitize_query(query: str) -> str:
    """Clean a search phrase before it is sent to YouTube Music.

    Punctuation becomes spaces, except apostrophes and hyphens inside
    words (don't, lo-fi). Called by: YouTubeMusic.search(), YouTubeMusic.search_or_reuse(),
    YouTubeMusic.suggestions(), YouTubeMusic.partial_matches().
    """
    raw = _strip_invisible(_strip_control(str(query or ""))).strip()
    if not raw:
        return raw
    # Trick: swap in-word apostrophes and hyphens for placeholder characters,
    # strip all other punctuation, then swap the placeholders back.
    apos, hyph = "\x01", "\x02"
    protected = re.sub(r"(?<=\w)'(?=\w)", apos, raw)
    protected = re.sub(r"(?<=\w)-(?=\w)", hyph, protected)
    cleaned = re.sub(r"[^A-Za-z0-9 _\u0080-\U0010ffff\x01\x02]", " ", protected)
    cleaned = cleaned.replace(apos, "'").replace(hyph, "-")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or re.sub(r"\s+", " ", raw).strip()


def _mpv_safe_url(url: str) -> str:
    """The single gate for everything handed to mpv. Returns the safe target.

    Accepts only (a) an http(s) YouTube link, rewritten to
    https://www.youtube.com/..., or (b) an existing audio file given by
    absolute path. Anything else raises YTMusicWrapperError.
    Called by: MpvSession.append(), MpvSession.replace_playlist(), play_with_mpv(), playback._probe_stream_error(),
    MpvSession.append_and_verify().
    """
    if not isinstance(url, str) or not url:
        raise YTMusicWrapperError("Refusing an empty playback target.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise YTMusicWrapperError(
            "Refusing a playback target containing newlines or control characters."
        )
    if url.startswith(("http://", "https://")):
        _validate_host(url)
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if url.startswith("https://music.youtube.com/"):
            return "https://www.youtube.com/" + url[len("https://music.youtube.com/"):]
        return url
    path = Path(url)
    if not path.is_absolute() or path.suffix.lower() not in _AUDIO_EXTS:
        raise YTMusicWrapperError(
            "Refusing a playback target that is neither a YouTube link nor "
            "a downloaded audio file."
        )
    try:
        is_regular = stat.S_ISREG(path.stat().st_mode)
    except OSError:
        is_regular = False
    if not is_regular:
        raise YTMusicWrapperError(f"Local track is missing: {path.name}")
    return str(path)


def _mpv_common_args(ytdl_bin: Optional[str], audio_only: bool,
                     private_dir: Path, ytdl_is_launcher: bool = False) -> list[str]:
    """Build the mpv options that do not depend on the socket.

        audio_only        True adds --no-video (False when --video was given)
        ytdl_bin          path from _ytdlp_for_mpv()
        private_dir       the new mpv's own ytm-* folder (for a cookie copy)
        ytdl_is_launcher  True when ytdl_bin is our own launcher script,
                          which adds the isolation options itself
    Also adds --no-config (see _mpv_no_config), MPV_AUDIO_DEVICE, and the
    three "normal end of track" options explained below.
    Called by: MpvSession._open_persistent_now().
    """
    args: list[str] = []
    if _mpv_no_config():
        args.append("--no-config")
    # The tool runs the playlist itself, so mpv must do the usual thing when a
    # track ends: go on to the next one, and go idle after the last one.
    # Three mpv.conf settings stop that: keep-open (pause on the last frame),
    # loop-file and loop-playlist (never end). With them, `--no-keep-alive`
    # would wait forever and queued tracks would never start. Options given
    # on the command line win over mpv.conf, so only these three are
    # overridden; the rest of your mpv.conf still applies.
    args.extend(["--keep-open=no", "--loop-file=no", "--loop-playlist=no"])
    if audio_only:
        args.append("--no-video")
    audio_device = os.environ.get("MPV_AUDIO_DEVICE", "").strip()
    if audio_device:
        if re.match(r"^[A-Za-z0-9_./:@+-]{1,256}\Z", audio_device):
            args.append(f"--audio-device={audio_device}")
        else:
            _ui().say(f"Warning: MPV_AUDIO_DEVICE={audio_device!r} contains "
                "unsupported characters; using the system default.", error=True)
    if ytdl_bin is not None:
        args.append("--script-opts=ytdl_hook-ytdl_path="
                    f"%{len(ytdl_bin.encode('utf-8'))}%{ytdl_bin}")
        extra_flags: tuple[str, ...] = ()
        if _ytdlp_isolated() and not ytdl_is_launcher:
            extra_flags = ("ignore-config",)
            if (_version_tuple(_ytdlp_binary_version(ytdl_bin))
                    >= _version_tuple(_MIN_YTDLP_VERSION)):
                extra_flags += ("no-plugin-dirs",)
        if _mpv_supports_ytdl_raw_options(_resolve_tool("mpv", _TRUSTED_MPV)):
            options = _ytdl_options_arg(private_dir, extra_flags)
            if options:
                args.append(f"--ytdl-raw-options={options}")
    return args
