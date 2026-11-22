"""ytmusic_cli/playback.py: playing music with mpv.

Stray-mpv cleanup, controlling the kept-alive mpv over its private socket
(now in your in-memory runtime folder, 13.0.0), the look-ahead helper, and
foreground playback.

Sections in this file (same numbers as in 12.2.1):
    5e. STRAY MPV CLEANUP
    10. MPV CONTROL
    LOOK-AHEAD
    11. FOREGROUND PLAYBACK
"""


import contextlib
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from .constants import (
    _DEFAULT_YTDL_OPTIONS, _entry_script, _MAX_STDERR_BYTES, _MPV_REPLY_TIMEOUT, _MPV_TAG_ENV,
    _MPV_TAG_FG_PREFIX, _ORPHAN_MIN_AGE, _PLAYBACK_RETRY_DELAY, _PLAYBACK_RETRY_MAX,
    _PLAYBACK_VERIFY_SECONDS, _PREFETCH_AHEAD, _PREFETCH_POLL, _TRUSTED_MPV, _yt_dlp, PROG,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _mpv_common_args, _mpv_parent_dir, _mpv_parent_dirs, _mpv_safe_url,
    _peer_credentials_ok, _resolve_tool, _resolve_ytdlp, _safe_mpv_ytdl_option,
    _safe_remote_url, _safe_socket_path, _trace, _validate_host, _ytdlp_binary_version,
    _ytdlp_command, _ytdlp_for_mpv,
)
from .storage import (
    _clear_last_socket, _mpv_start_lock, _read_last_socket, _read_last_socket_text,
    _write_last_socket,
)
from .cookie_files import _cookie_copy
from .download import _check_mpv_version


# ============================================================================
# 5e. STRAY MPV CLEANUP
# ============================================================================

def _kill_with_escalation(pid: int) -> None:
    """Stop a process: ask politely (SIGTERM), then force it after 2 seconds.

    Called by: _reap_orphan_mpv().
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not Path(f"/proc/{pid}").exists():
            return
        time.sleep(0.05)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


def _proc_age_seconds(pid: int) -> Optional[float]:
    """How long a process has been running, read from /proc (Linux only).

    Called by: _reap_orphan_mpv().
    """
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = text.rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        return uptime - start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def _remove_socket_dir(sock_path: Path) -> None:
    """Delete mpv's private ytm-* folder, after waiting for its socket to go.

    Only folders directly inside one of _mpv_parent_dirs(), named ytm-* and
    owned by us are removed.

    Called by: 5 functions, e.g. MpvSession.shutdown(), _cmd_queue(),
    _cmd_skip().
    """
    parent = Path(sock_path).parent
    try:
        inside = parent.parent.resolve() in _mpv_parent_dirs()
    except (OSError, RuntimeError):
        inside = False                   # cannot tell where it is: never delete
    if not inside or not parent.name.startswith("ytm-"):
        return
    try:
        st = parent.lstat()
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            if not sock_path.exists():
                break
        except OSError:
            break
        time.sleep(0.05)
    shutil.rmtree(parent, ignore_errors=True)


def _reap_orphan_mpv() -> None:
    """Stop mpv processes this tool started that nothing uses any more (Linux).

    Every mpv we start carries the environment tag YTMUSIC_CLI_KEEPALIVE:
    "1" for the kept-alive player, "fg-<pid>" for a --no-keep-alive one.
    A kept-alive mpv is spared if it is the remembered live session. A
    foreground mpv is spared while its owner process is alive. Anything
    younger than 15 seconds is spared.
    Called by: main() at start and at exit, and MpvSession.refresh().
    """
    if not sys.platform.startswith("linux"):
        return
    tag_prefix = f"{_MPV_TAG_ENV}=".encode()
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return
    live_socket = _read_last_socket()
    live_ok = False
    if live_socket is not None:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.3)
            s.connect(str(live_socket))
            s.close()
            live_ok = True
        except OSError:
            live_ok = False
    # /proc has one numbered folder per running process.
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            env_bytes = (entry / "environ").read_bytes()
            cmdline = (entry / "cmdline").read_bytes()
        except (OSError, PermissionError):
            continue
        tag_value = next((v[len(tag_prefix):] for v in env_bytes.split(b"\x00")
                          if v.startswith(tag_prefix)), None)
        if tag_value is None:
            continue
        # Not the kept-alive tag, so it must be "fg-<owner pid>": leave it alone
        # while that owner is still running.
        if tag_value != b"1":
            owner = tag_value[len(_MPV_TAG_FG_PREFIX):]
            if not tag_value.startswith(_MPV_TAG_FG_PREFIX.encode()) or not owner.isdigit():
                continue
            if Path(f"/proc/{int(owner)}").exists():
                continue
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        head = cmdline.split(b"\x00")[:2]
        if not any(b"mpv" in os.path.basename(word) for word in head):
            continue
        age = _proc_age_seconds(pid)
        if age is not None and age < _ORPHAN_MIN_AGE:
            continue
        sock_arg = None
        for part in [c for c in cmdline.split(b"\x00") if c]:
            if part.startswith(b"--input-ipc-server="):
                sock_arg = part.split(b"=", 1)[1].decode("utf-8", "replace")
                break
        if sock_arg is None:
            continue
        # This is the live kept-alive player. Never stop it.
        if live_ok and live_socket is not None and Path(sock_arg) == live_socket:
            continue
        _kill_with_escalation(pid)
        _remove_socket_dir(Path(sock_arg))


# ============================================================================
# 10. MPV CONTROL
# ============================================================================

class MpvSession:
    """A connection to one running mpv, used to send it commands.

    mpv is started with --input-ipc-server=<socket>. We connect to that
    socket and exchange one JSON message per line, for example
    {"command": ["get_property", "pause"], "request_id": 7}.
    Two kinds of session exist:
        kept-alive   one background mpv shared by every command; its socket
                     path is remembered (see _write_last_socket)
        foreground   a private mpv for --no-keep-alive, never remembered
    Start here: open_persistent() starts mpv, reconnect() finds a running
    one, refresh() does whichever is needed.
    """
    def __init__(self, sock: Optional[socket.socket] = None,
                 sock_path: Optional[Path] = None,
                 stderr_pipe: Optional[Any] = None) -> None:
        """Wrap an already-connected socket. Use the class methods to get one."""
        self._sock = sock
        self._sock_path = sock_path
        self._stderr_pipe = stderr_pipe
        self._stderr_buf = bytearray()
        self._rbuf = bytearray()
        self._next_id = 0
        self._pid: Optional[int] = None

    def _send(self, command: list) -> dict:
        """Send one command to mpv and wait (up to 5 s) for its matching reply.

        Every other method goes through here. Replies are matched by
        request_id; unrelated event lines from mpv are skipped.

        Called by: 11 functions, e.g. MpvSession._get(), MpvSession._set(),
        MpvSession.append().
        """
        if self._sock is None:
            raise YTMusicWrapperError("mpv IPC socket is not open.")
        self._next_id += 1
        req_id = self._next_id
        payload = json.dumps(
            {"command": command, "request_id": req_id}
        ).encode("utf-8") + b"\n"
        try:
            self._sock.sendall(payload)
        except OSError as exc:
            raise YTMusicWrapperError(f"Failed to send to mpv: {exc}") from exc
        deadline = time.monotonic() + _MPV_REPLY_TIMEOUT
        while True:
            # mpv sends one JSON object per line. Take complete lines from the
            # buffer until the one answering our request_id turns up.
            while b"\n" in self._rbuf:
                line, _, rest = bytes(self._rbuf).partition(b"\n")
                self._rbuf = bytearray(rest)
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line.decode("utf-8"))
                except ValueError as exc:
                    raise YTMusicWrapperError(f"Malformed mpv reply: {exc}") from exc
                if isinstance(msg, dict) and msg.get("request_id") == req_id:
                    return msg
            if time.monotonic() > deadline:
                raise YTMusicWrapperError("Timed out waiting for mpv to reply.")
            try:
                chunk = self._sock.recv(4096)
            except socket.timeout:
                continue
            except OSError as exc:
                raise YTMusicWrapperError(f"Failed to read from mpv: {exc}") from exc
            if not chunk:
                raise YTMusicWrapperError("mpv closed the IPC connection.")
            self._rbuf.extend(chunk)
            if len(self._rbuf) > (1 << 20):
                self._rbuf.clear()

    def _get(self, prop: str) -> Any:
        """Read one mpv property, e.g. "pause" or "playlist-pos".

        Called by: 11 functions, e.g. MpvSession.current_path(),
        MpvSession.current_position(), MpvSession.debug_state().
        """
        return self._send(["get_property", prop]).get("data")

    def _set(self, prop: str, value: Any) -> None:
        """Change one mpv property.

        Called by: 5 functions, e.g. MpvSession.append_and_verify(),
        MpvSession.pause_off(), MpvSession.pause_on().
        """
        self._send(["set_property", prop, value])

    def _drain_stderr(self) -> None:
        """Collect whatever mpv has printed so far, without waiting.

        Called by: MpvSession._wait_for_entry(), MpvSession.stderr_tail(),
        MpvSession.wait_until_playing().
        """
        if self._stderr_pipe is None:
            return
        try:
            fd = self._stderr_pipe.fileno()
        except (OSError, ValueError):
            return
        try:
            while True:
                ready, _, _ = select.select([fd], [], [], 0)
                if not ready:
                    break
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                self._stderr_buf.extend(chunk)
                if len(self._stderr_buf) > _MAX_STDERR_BYTES:
                    del self._stderr_buf[:_MAX_STDERR_BYTES // 2]
        except (OSError, ValueError):
            pass

    def log_tail(self, limit: int = 700) -> str:
        """The last warning/error lines from mpv's log file, for diagnostics.

        Called by: MpvSession.stderr_tail().
        """
        if self._sock_path is None:
            return ""
        log = Path(self._sock_path).parent / "mpv.log"
        try:
            with log.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - 16384))
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            return ""
        lines = [ln.strip() for ln in text.splitlines()
                 if any(k in ln.lower() for k in ("error:", "[e]", "[w]", "failed", "403", "unavailable"))]
        return _clamp_text(" | ".join(lines[-6:]), limit) if lines else ""

    def stderr_tail(self, limit: int = 700) -> str:
        """The most useful recent mpv error text (log first, then stderr).

        Called by: _verify_after_start(), main(), play_with_mpv().
        """
        logged = self.log_tail(limit)
        if logged:
            return logged
        self._drain_stderr()
        text = bytes(self._stderr_buf).decode("utf-8", "replace").strip()
        return _clamp_text(text, limit) if text else ""

    @classmethod
    def _connect(cls, sock_path: Path,
                 stderr_pipe: Optional[Any] = None) -> "MpvSession":
        """Connect to an mpv socket and check that mpv runs as our user.

        Called by: MpvSession._open_persistent_now(), MpvSession.reconnect(),
        _prefetch_loop().
        """
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(1.0)
        try:
            sock.connect(str(sock_path))
        except OSError as exc:
            with contextlib.suppress(OSError):
                sock.close()
            raise YTMusicWrapperError(f"Cannot connect to mpv IPC: {exc}") from exc
        if not _peer_credentials_ok(sock):
            with contextlib.suppress(OSError):
                sock.close()
            raise YTMusicWrapperError("mpv IPC peer is not owned by the current user.")
        return cls(sock, sock_path, stderr_pipe)

    @classmethod
    def open_persistent(cls, audio_only: bool = True, *,
                        foreground: bool = False) -> "MpvSession":
        """Return a session, starting a new mpv when needed (see _open_persistent_now).

        Kept-alive mode runs inside _mpv_start_lock(), so two copies of the
        tool never both start a kept-alive mpv: the second one waits, then
        reconnects to the first one's. Foreground mode needs no lock.
        Called by: MpvSession.refresh(), _cmd_queue(), play_with_mpv().
        """
        if foreground:
            return cls._open_persistent_now(audio_only, foreground=True)
        with _mpv_start_lock():
            return cls._open_persistent_now(audio_only, foreground=False)

    @classmethod
    def _open_persistent_now(cls, audio_only: bool = True, *,
                             foreground: bool = False) -> "MpvSession":
        """Return a session, starting a new mpv when needed.

            audio_only   False when --video was given
            foreground   True for --no-keep-alive: always start a private mpv
                         and do not remember it
        Steps: reuse the kept-alive mpv if there is one; otherwise make a
        private ytm-* folder, write the yt-dlp launcher into it, start mpv,
        wait for its socket, connect, and (kept-alive only) remember the
        socket and start the look-ahead helper.

        Called by: MpvSession.open_persistent() only (in kept-alive mode
        it takes the start lock, _mpv_start_lock, first).
        """
        # Kept-alive mode: use the running mpv if there is one.
        if not foreground:
            existing = cls.reconnect()
            if existing is not None:
                return existing
        mpv_bin = _resolve_tool("mpv", _TRUSTED_MPV)
        _check_mpv_version()
        # A fresh private folder (mode 0700) holds the socket, the log, the
        # yt-dlp launcher, the look-ahead cache and any cookie file copy.
        sock_dir = Path(tempfile.mkdtemp(prefix="ytm-", dir=_mpv_parent_dir()))
        sock_path = sock_dir / "mpv.sock"
        try:
            ytdl_bin = _ytdlp_for_mpv(sock_dir)
        # Anything went wrong: do not leave a half-started mpv or its folder behind.
        except BaseException:
            shutil.rmtree(sock_dir, ignore_errors=True)
            raise
        _trace("MpvSession.open_persistent",
               f"starting a new {'foreground' if foreground else 'kept-alive'} mpv; it runs "
               + ("our yt-dlp launcher" if ytdl_bin == str(sock_dir / "yt-dlp")
                  else "the system yt-dlp program"))
        cmd = [mpv_bin, "--msg-level=all=warn,ytdl_hook=info", "--idle=yes",
               "--no-terminal", f"--input-ipc-server={sock_path}",
               f"--log-file={sock_dir / 'mpv.log'}"]
        cmd.extend(_mpv_common_args(ytdl_bin, audio_only, sock_dir,
                                    ytdl_is_launcher=(ytdl_bin == str(sock_dir / "yt-dlp"))))
        env = dict(os.environ)
        # Tag the process so _reap_orphan_mpv() can recognise it later.
        env[_MPV_TAG_ENV] = (f"{_MPV_TAG_FG_PREFIX}{os.getpid()}" if foreground else "1")
        proc: Optional[subprocess.Popen] = None
        try:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=env,
                    cwd=str(sock_dir),
                    start_new_session=(os.name == "posix"),
                )
            except OSError as exc:
                raise YTMusicWrapperError(f"Failed to launch mpv: {exc}") from exc
            # mpv creates the socket when it is ready. Wait up to 5 seconds for it.
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if sock_path.exists():
                    break
                if proc.poll() is not None:
                    try:
                        _out, err = proc.communicate(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        err = b""
                    detail = _clamp_text(
                        err.decode("utf-8", "replace").strip() if err else "", 500,
                    ) or "(no stderr)"
                    raise YTMusicWrapperError(
                        f"mpv exited during startup (code {proc.returncode}): {detail}"
                    )
                time.sleep(0.05)
            else:
                raise YTMusicWrapperError("Timed out waiting for mpv IPC socket.")
            session = cls._connect(sock_path, proc.stderr)
            session._pid = proc.pid
        except BaseException:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                    proc.wait(timeout=1.0)
                except Exception as exc:  # noqa: BLE001 - its folder is removed next; traced, not hidden
                    _trace("_open_persistent_now", f"stopping an mpv that failed to start failed: {type(exc).__name__}")
            shutil.rmtree(sock_dir, ignore_errors=True)
            raise
        if not foreground:
            _write_last_socket(sock_path)
            _spawn_prefetcher(sock_path, ytdl_bin)
        return session

    @classmethod
    def reconnect(cls) -> Optional["MpvSession"]:
        """Connect to the remembered kept-alive mpv; None if there is none.

        Called by: 8 functions, e.g. MpvSession._open_persistent_now(),
        MpvSession.refresh(), _cmd_pause().
        """
        sock_path = _read_last_socket()
        if sock_path is None:
            return None
        try:
            return cls._connect(sock_path)
        except YTMusicWrapperError:
            _clear_last_socket()
            return None

    @classmethod
    def refresh(cls, audio_only: bool = True) -> tuple["MpvSession", str]:
        """Return a kept-alive session that really answers. -> (session, state)

        state is "reused" (the old one answered a ping), "restarted" (the old
        one was gone or frozen) or "started" (there was none).
        The whole check-then-start runs inside _mpv_start_lock(), so a copy
        of the tool that arrives while another is starting mpv waits and
        then gets "reused".
        Called by: main() (play) and _cmd_queue() (queue play).
        """
        with _mpv_start_lock():
            had_record = _read_last_socket_text() is not None
            existing = cls.reconnect()
            if existing is not None:
                if existing.ping():
                    if existing._sock_path is not None:
                        _write_last_socket(existing._sock_path)
                    _trace("MpvSession.refresh", "the kept-alive mpv answered: reusing it")
                    return existing, "reused"
                existing.shutdown()
                _reap_orphan_mpv()
            else:
                _clear_last_socket()
            state = "restarted" if had_record else "started"
            _trace("MpvSession.refresh", "no answering kept-alive mpv: " + (
                "replacing the old one" if had_record else "starting the first one"))
            return cls.open_persistent(audio_only=audio_only), state

    def close(self) -> None:
        """Close our connection. mpv itself keeps running."""
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None

    def shutdown(self) -> None:
        """Quit mpv, close the connection and remove its private folder."""
        sock_path = self._sock_path
        self.quit()
        self.close()
        _clear_last_socket()
        if sock_path is not None:
            _remove_socket_dir(sock_path)

    def ping(self) -> bool:
        """True if mpv answers a simple question within the reply timeout.

        Called by: MpvSession.refresh().
        """
        try:
            reply = self._send(["get_property", "mpv-version"])
        except YTMusicWrapperError:
            return False
        return isinstance(reply, dict) and reply.get("error") == "success"

    def has_current_track(self) -> bool:
        """True if mpv has a track loaded (playing or paused).

        Called by: _cmd_queue().
        """
        try:
            idle = self._get("idle-active")
            pos = self._get("playlist-pos")
        except YTMusicWrapperError:
            return False
        return idle is False and isinstance(pos, int) and pos >= 0

    def stop(self) -> None:
        """Stop playback and empty mpv's playlist; mpv stays open and idle.

        Called by: _cmd_queue().
        """
        self._send(["stop"])

    def is_playing(self) -> bool:
        """True if mpv has a track loaded AND audio is actually flowing.

        "Audio is flowing" means audio-params/channel-count is above zero,
        which only happens once the stream has really opened.

        Called by: MpvSession._entry_state(),
        MpvSession.wait_until_playing(), _cmd_skip(), main().
        """
        try:
            idle = self._get("idle-active")
            count = self._get("playlist-count")
            pos = self._get("playlist-pos")
            ch = self._get("audio-params/channel-count")
        except YTMusicWrapperError:
            return False
        return (
            idle is False
            and isinstance(count, int) and count > 0
            and isinstance(pos, int) and pos >= 0
            and isinstance(ch, int) and ch > 0
        )

    def debug_state(self) -> str:
        """A one-line summary of mpv's state for error messages.

        Called by: _verify_after_start(), main(), play_with_mpv().
        """
        parts = []
        for prop in ("idle-active", "core-idle", "pause", "playlist-pos",
                     "playlist-count", "path"):
            try:
                parts.append(f"{prop}={_clamp_text(str(self._get(prop)), 80)}")
            except YTMusicWrapperError:
                parts.append(f"{prop}=?")
        return ", ".join(parts)

    def current_position(self) -> int:
        """Index (0-based) of the playlist entry being played; -1 if none.

        Called by: 5 functions, e.g. MpvSession._entry_state(),
        MpvSession.append_and_verify(), MpvSession.replace_playlist().
        """
        pos = self._get("playlist-pos")
        return pos if isinstance(pos, int) else -1

    def current_path(self) -> Optional[str]:
        """The link or file mpv is playing now, or None.

        Called by: _cmd_queue(), _playing_queue_index(),
        _verify_after_start().
        """
        value = self._get("path")
        return value if isinstance(value, str) and value else None

    def playlist_entry_url(self, index: int) -> Optional[str]:
        """The link or file of playlist entry `index`, or None.

        Called by: MpvSession._entry_index(), _prefetch_loop().
        """
        try:
            value = self._get(f"playlist/{index}/filename")
        except YTMusicWrapperError:
            return None
        return value if isinstance(value, str) and value else None

    def skip(self) -> bool:
        """Go to the next playlist entry. False if already at the last one.

        Called by: _cmd_skip(), main().
        """
        pos = self._get("playlist-pos")
        count = self._get("playlist-count")
        if isinstance(pos, int) and isinstance(count, int) and pos >= count - 1:
            return False
        self._send(["playlist-next"])
        return True

    def clear_playlist(self) -> None:
        """Remove every playlist entry except the one being played.

        Called by: _cmd_queue().
        """
        self._send(["playlist-clear"])

    def playlist_count(self) -> int:
        """How many entries mpv's playlist has.

        Called by: MpvSession._entry_index(), _cmd_queue().
        """
        count = self._get("playlist-count")
        return count if isinstance(count, int) else 0

    def remove_index(self, index0: int) -> None:
        """Remove playlist entry `index0` (0-based).

        Called by: _cmd_queue().
        """
        self._send(["playlist-remove", index0])

    def pause_on(self) -> None:
        """Pause playback.

        Called by: _cmd_pause(), main().
        """
        self._set("pause", True)

    def pause_off(self) -> None:
        """Resume playback.

        Called by: _cmd_pause().
        """
        self._set("pause", False)

    def paused(self) -> bool:
        """True if playback is paused.

        Called by: _cmd_pause().
        """
        return bool(self._get("pause") or False)

    def quit(self) -> None:
        """Ask mpv to exit. Errors are ignored (it may already be gone).

        Called by: MpvSession.shutdown(), _cmd_queue(), _cmd_skip(),
        play_with_mpv().
        """
        try:
            self._send(["quit"])
        except Exception as exc:  # noqa: BLE001 - mpv may already be gone; the caller closes and stops it next
            _trace("MpvSession.quit", f"quit not delivered: {type(exc).__name__}")

    def append(self, url_or_path: str) -> None:
        """Add one track to the end of the playlist; start it if mpv is idle."""
        self._send(["loadfile", _mpv_safe_url(url_or_path), "append-play"])

    def replace_playlist(self, targets: list[str], *,
                         start_playing: bool = True,
                         start_index: int = 0) -> None:
        """Replace mpv's whole playlist with `targets`.

            start_index     entry to begin at (0-based), from --start
            start_playing   False leaves it paused
        Used by `queue play` and foreground playback. NOT used by `play`,
        which must keep the existing playlist (see append_and_verify).
        """
        if not targets:
            self._send(["stop"])
            return
        first_idx = max(0, min(start_index, len(targets) - 1))
        if start_playing:
            self._set("pause", False)
        # The first loadfile replaces the playlist; the rest are appended.
        for i, target in enumerate(targets):
            mode = "replace" if i == 0 else "append"
            self._send(["loadfile", _mpv_safe_url(target), mode])
        if first_idx > 0 or self.current_position() < 0:
            self._set("playlist-pos", first_idx)
        if not start_playing:
            time.sleep(0.2)
            self._set("pause", True)

    def wait_until_playing(self, timeout: float = _PLAYBACK_VERIFY_SECONDS) -> bool:
        """Wait up to `timeout` seconds for is_playing() to hold steady.

        Called by: MpvSession.verify_or_retry_playing().
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._drain_stderr()
            if self.is_playing():
                time.sleep(0.5)
                self._drain_stderr()
                if self.is_playing():
                    return True
            time.sleep(0.1)
        self._drain_stderr()
        return self.is_playing()

    def verify_or_retry_playing(self, targets: list[str], *,
                                start_index: int = 0,
                                attempt_timeout: float = _PLAYBACK_VERIFY_SECONDS,
                                delay: float = _PLAYBACK_RETRY_DELAY,
                                max_tries: int = _PLAYBACK_RETRY_MAX,
                                ) -> bool:
        """Check that playback started; if not, load `targets` again and recheck.

        Tries up to `max_tries` times, `delay` seconds apart. Each retry
        REPLACES the playlist, which is right for `queue play` only.

        Called by: _verify_after_start(), play_with_mpv().
        """
        if self.wait_until_playing(attempt_timeout):
            return True
        tries = 1
        while tries < max_tries:
            tries += 1
            print(f"  [playback] attempt {tries}/{max_tries} did not start "
                  f"playing; retrying in {delay:.0f} s...", file=sys.stderr)
            time.sleep(delay)
            try:
                self.replace_playlist(targets, start_index=start_index)
            except YTMusicWrapperError as exc:
                print(f"  [playback] retry {tries} could not reissue loadfile: "
                      f"{_clamp_text(str(exc), 200)}", file=sys.stderr)
                continue
            if self.wait_until_playing(attempt_timeout):
                return True
        return False

    def _entry_index(self, safe_target: str) -> Optional[int]:
        """Index of the LAST playlist entry whose target is `safe_target`.

        Called by: MpvSession.append_and_verify().
        """
        try:
            count = self.playlist_count()
        except YTMusicWrapperError:
            return None
        for i in range(count - 1, -1, -1):
            if self.playlist_entry_url(i) == safe_target:
                return i
        return None

    def _entry_state(self, index: int) -> str:
        """'playing' (this entry), 'queued' (an earlier entry is playing),
        or 'waiting' (neither, yet).

        Called by: MpvSession._wait_for_entry(),
        MpvSession.append_and_verify().
        """
        if not self.is_playing():
            return "waiting"
        try:
            pos = self.current_position()
        except YTMusicWrapperError:
            return "waiting"
        if pos == index:
            return "playing"
        if 0 <= pos < index:
            return "queued"
        return "waiting"

    def _wait_for_entry(self, index: int, timeout: float) -> str:
        """Wait for playlist entry `index` to settle. -> "playing"/"queued"/"failed"

        Called by: MpvSession.append_and_verify().
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._drain_stderr()
            state = self._entry_state(index)
            if state != "waiting":
                time.sleep(0.5)
                self._drain_stderr()
                if self._entry_state(index) == state:
                    return state
                continue
            time.sleep(0.1)
        self._drain_stderr()
        state = self._entry_state(index)
        return "failed" if state == "waiting" else state

    def append_and_verify(self, target: str, *,
                          attempt_timeout: float = _PLAYBACK_VERIFY_SECONDS,
                          delay: float = _PLAYBACK_RETRY_DELAY,
                          max_tries: int = _PLAYBACK_RETRY_MAX) -> str:
        """Append `target` and report what happened to THAT entry.

        Returns "playing" (the new entry is playing), "queued" (another
        track is playing and the new entry waits behind it) or "failed".
        A retry restarts only the appended entry, so the rest of mpv's
        playlist is never replaced.

        Called by: main().
        """
        safe = _mpv_safe_url(target)
        self.append(target)
        index = self._entry_index(safe)
        if index is None:
            return "failed"
        # mpv is idle: tell it to start the entry we just added.
        if self.current_position() < 0:
            self._set("playlist-pos", index)
        tries = 1
        while True:
            state = self._wait_for_entry(index, attempt_timeout)
            if state != "failed" or tries >= max_tries:
                _trace("MpvSession.append_and_verify",
                       f"the added track is {state} after {tries} attempt(s)")
                return state
            tries += 1
            print(f"  [playback] attempt {tries}/{max_tries} did not start "
                  f"playing; retrying in {delay:.0f} s...", file=sys.stderr)
            time.sleep(delay)
            try:
                found = self._entry_index(safe)
                if found is None:
                    self.append(target)
                    found = self._entry_index(safe)
                if found is None:
                    continue
                index = found
                if self._entry_state(index) == "waiting":
                    self._set("playlist-pos", index)
            except YTMusicWrapperError as exc:
                print(f"  [playback] retry {tries} could not restart the track: "
                      f"{_clamp_text(str(exc), 200)}", file=sys.stderr)


# ----------------------------------------------------------------------------
# LOOK-AHEAD (prefetch)
# ----------------------------------------------------------------------------

def _spawn_prefetcher(sock_path: Path, ytdl_bin: Optional[str]) -> None:
    """Start the background look-ahead helper for a kept-alive mpv.

    The helper is this same file run as `_prefetch <socket>`. Skipped when
    YTMUSIC_NO_PREFETCH is set or mpv is not using our launcher.

    Called by: MpvSession._open_persistent_now().
    """
    if os.environ.get("YTMUSIC_NO_PREFETCH"):
        return
    launcher = sock_path.parent / "yt-dlp"
    if ytdl_bin != str(launcher):
        return
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [sys.executable, str(_entry_script()), "_prefetch", str(sock_path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd=str(sock_path.parent),
            start_new_session=True,
        )


def _prefetch_loop(sock_path: Path) -> int:
    """The look-ahead helper: resolve the next two tracks before they play.

    Every 2 seconds it asks mpv which entries come next and runs the
    launcher with --ytm-prefetch for each new link, so the answer is ready
    when mpv needs it. Ends when mpv stops answering.

    Called by: main().
    """
    if not _safe_socket_path(sock_path):
        return 1
    launcher = sock_path.parent / "yt-dlp"
    try:
        st = launcher.lstat()
    except OSError:
        return 1
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return 1
    session: Optional[MpvSession] = None
    handled: list[str] = []
    failures = 0
    while failures < 3:
        time.sleep(_PREFETCH_POLL)
        try:
            if session is None:
                if not _safe_socket_path(sock_path):
                    return 0
                session = MpvSession._connect(sock_path)
            pos = session._get("playlist-pos")
            count = session._get("playlist-count")
            upcoming: list[str] = []
            if isinstance(pos, int) and isinstance(count, int) and pos >= 0:
                for i in range(pos + 1, min(pos + 1 + _PREFETCH_AHEAD, count)):
                    url = session.playlist_entry_url(i)
                    if url is not None:
                        upcoming.append(url)
            failures = 0
        except YTMusicWrapperError:
            failures += 1
            if session is not None:
                session.close()
                session = None
            continue
        # Resolve each upcoming link once. `handled` remembers the last 50.
        for url in upcoming:
            if url in handled or _safe_remote_url(url) is None:
                continue
            handled.append(url)
            del handled[:-50]
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [str(launcher), "--ytm-prefetch", url],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, cwd=str(sock_path.parent),
                    timeout=180.0, check=False,
                )
    if session is not None:
        session.close()
    return 0


# ============================================================================
# 11. FOREGROUND PLAYBACK
# ============================================================================

def _process_gone(pid: int) -> bool:
    """True once `pid` has exited. Reaps it when it is our own child.

    An exited child stays in the process table (a zombie) until its
    parent collects it, and both /proc/<pid> and os.kill(pid, 0) still
    see a zombie. So a child must be collected with waitpid.

    Called by: _wait_for_process_exit().
    """
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        return done == pid
    except ChildProcessError:
        pass  # not our child; fall through to the generic checks
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return text.rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def _wait_for_process_exit(pid: int, timeout: float = 2.0) -> bool:
    """Wait up to `timeout` seconds for process `pid` to exit. True if it did.

    Called by: _cmd_queue(), play_with_mpv().
    """
    deadline = time.monotonic() + timeout
    while True:
        if _process_gone(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def play_with_mpv(url: str, audio_only: bool = True) -> None:
    """Play one track in a private mpv and wait until it ends.

    This is `play --no-keep-alive`. It never touches the kept-alive mpv.
    On the way out it quits mpv, waits for it, and removes its folder.
    Called by: main().
    """
    url = _mpv_safe_url(url)
    session = MpvSession.open_persistent(audio_only=audio_only, foreground=True)
    proc_pid = session._pid
    try:
        session.replace_playlist([url], start_index=0)
        if not session.verify_or_retry_playing([url], start_index=0):
            stderr_tail = session.stderr_tail()
            mpv_state = session.debug_state()
            probe = _probe_stream_error(url)
            print("Foreground mpv did not start playing.", file=sys.stderr)
            _playback_failed_hint(PROG, stderr_tail, mpv_state, probe)
            raise YTMusicWrapperError("foreground playback failed to start")
        _block_until_idle(session)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        raise
    finally:
        try:
            session.quit()
        except Exception as exc:  # noqa: BLE001 - mpv may already be gone; it is closed next; traced, not hidden
            _trace("play_with_mpv", f"quit of mpv failed: {type(exc).__name__}")
        session.close()
        if proc_pid is not None:
            gone = _wait_for_process_exit(proc_pid, timeout=2.0)
            if not gone:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(proc_pid, signal.SIGTERM)
                _wait_for_process_exit(proc_pid, timeout=1.0)
        if session._sock_path is not None:
            _remove_socket_dir(session._sock_path)


# (13.0.0: moved here from section 14. Command handlers, so that no module has to
# import from a module above it.)
def _block_until_idle(session: MpvSession, poll: float = 1.0) -> None:
    """Wait until mpv has nothing left to play (used by --no-keep-alive).

    Called by: _cmd_queue(), play_with_mpv().
    """
    while True:
        time.sleep(poll)
        try:
            if session._get("idle-active") is True:
                return
        except YTMusicWrapperError:
            return


# (13.0.0: moved here from section 14. Command handlers, so that no module has to
# import from a module above it.)
def _playback_failed_hint(prog: str, stderr_tail: str = "", state: str = "",
                          probe: str = "") -> None:
    """Print the "mpv is not playing" explanation and what to try next.

    Called by: _cmd_queue(), main(), play_with_mpv().
    """
    yt_dlp = _yt_dlp()
    if state:
        print(f"  mpv state: {state}", file=sys.stderr)
    if probe:
        print(f"  yt-dlp says: {probe}", file=sys.stderr)
        low = probe.lower()
        if "requested format is not available" in low or "unable to extract" in low:
            try:
                ver = (yt_dlp.version.__version__ if yt_dlp is not None
                       else _ytdlp_binary_version(_resolve_ytdlp()))
            except (YTMusicWrapperError, AttributeError):
                ver = ""
            print(
                f"\n  yt-dlp {ver or '(unknown version)'} could not find a playable audio\n"
                "  format. Update it:  pip install -U yt-dlp   (inside your venv)\n"
                "  If that doesn't help, current YouTube extraction may also need a\n"
                "  JavaScript runtime (deno or node) installed; see the yt-dlp wiki\n"
                "  page 'EJS' / `yt-dlp --help | grep js-runtimes`.\n",
                file=sys.stderr,
            )
        if any(k in low for k in ("age", "sign in", "confirm", "login", "cookies")):
            print(
                "\n  This track needs a signed-in YouTube session (age-restricted,\n"
                "  which is common for explicit albums). Let yt-dlp borrow your\n"
                "  browser's login, then restart mpv:\n"
                f"    {prog} skip --quit\n"
                f"    {prog} queue play --cookies firefox\n"
                f"  (or save a default with: {prog} cookies choose).\n",
                file=sys.stderr,
            )
    if stderr_tail:
        print(f"  mpv stderr: {stderr_tail}", file=sys.stderr)
        print("", file=sys.stderr)
    print(
        f"  mpv accepted the queue but is not playing audio — the first\n"
        f"  track probably failed to resolve (CDN 403, region lock, or\n"
        f"  yt-dlp error).\n"
        f"\n"
        f"  Link used too soon? YouTube refuses a stream opened right after\n"
        f"  it is issued. Force a longer pause, after `{prog} skip --quit`:\n"
        f"    YTMUSIC_STREAM_WAIT=10 {prog} queue play\n"
        f"\n"
        f"  Clients: the android client is used by default. To let yt-dlp\n"
        f"  choose, or to force another (again after `skip --quit`):\n"
        f"    MPV_YTDL_OPTIONS=none {prog} queue play\n"
        f"    MPV_YTDL_OPTIONS=\"extractor-args=youtube:player_client=ios\" "
        f"{prog} queue play\n"
        f"\n"
        f"  Or inspect mpv directly:\n"
        f"    killall mpv; mpv --no-video --msg-level=all=info \"<URL>\"\n"
        f"\n"
        f"  Known client values: web, android, ios, tv, tv_embedded,\n"
        f"  mweb, web_safari, web_embedded, android_vr.",
        file=sys.stderr,
    )


# (13.0.0: moved here from section 14. Command handlers, so that no module has to
# import from a module above it.)
def _probe_stream_error(url: str) -> str:
    """Ask yt-dlp directly why a link will not play; "" if yt-dlp is happy.

    Used only to explain a playback failure to the user. It uses the same
    login as mpv (MPV_YTDL_COOKIES), through a private copy that is deleted
    afterwards. Called by: the playback failure path.
    """
    if not url.startswith(("http://", "https://")):
        return ""
    try:
        _validate_host(url)
        cmd = [*_ytdlp_command(), "--ignore-config", "--no-warnings", "-J",
               "--flat-playlist", "--format", "bestaudio/best", "--no-playlist"]
        with _cookie_copy(os.environ.get("MPV_YTDL_COOKIES", "")) as chosen:
            if chosen is not None:
                flag = "--cookies-from-browser" if chosen[0] == "browser" else "--cookies"
                cmd += [flag, chosen[1]]
            raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip() or _DEFAULT_YTDL_OPTIONS
            if raw.lower() not in ("", "none", "off", "default"):
                option = _safe_mpv_ytdl_option(raw)
                if option is not None:
                    cmd += ["--extractor-args", option[1]]
            cmd += ["--", _mpv_safe_url(url)]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60.0)
        if result.returncode == 0:
            return ""
        err = [ln for ln in (result.stderr or "").splitlines() if ln.strip()]
        text = " ".join(err[-2:]) if err else f"yt-dlp exited with code {result.returncode}"
        return _clamp_text(re.sub(r"\x1b\[[0-9;]*m", "", text), 400)
    except (YTMusicWrapperError, OSError, subprocess.TimeoutExpired) as exc:
        return _clamp_text(f"probe could not run: {exc}", 200)
