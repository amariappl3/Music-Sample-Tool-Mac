"""ytmusic_cli/playback.py: playing music with mpv.

Overview: Beginner Guide, chapter "ytmusic_cli/playback.py".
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
    _DEFAULT_YTDL_OPTIONS, _entry_script, _MAX_STDERR_BYTES, _MPV_REPLY_TIMEOUT, _MPV_SOCKET_WAIT,
    _MPV_TAG_ENV, _MPV_TAG_FG_PREFIX, _PLAYBACK_RETRY_DELAY, _PLAYBACK_RETRY_MAX, _PLAYBACK_VERIFY_SECONDS,
    _PREFETCH_AHEAD, _PREFETCH_POLL, _SKIP_SETTLE_MAX, _SKIP_SETTLE_POS, _TRUSTED_MPV, _yt_dlp, PROG,
    YTMusicWrapperError,
)
from .hardening import (
    _clamp_text, _env_flag, _mpv_parent_dir, _peer_credentials_ok, _reap_child, _resolve_tool, _resolve_ytdlp,
    _safe_remote_url, _safe_socket_path, _ToolMessage, _trace, _validate_host,
)
from .tool_commands import (
    _mpv_common_args, _mpv_safe_url, _safe_mpv_ytdl_option, _ytdlp_binary_version, _ytdlp_child_env, _ytdlp_command,
    _ytdlp_for_mpv,
)
from .storage import (
    _clear_last_socket, _mpv_start_lock, _read_last_socket, _read_last_socket_text,
    _write_last_socket,
)
from .mpv_cleanup import _import_psutil, _reap_orphan_mpv, _remove_socket_dir
from .cookie_files import _cookie_copy, _login_setting
from .ytdlp_run import _check_mpv_version
from .ui import get_ui
from .login_errors import _residual_note
from .refusal_log import read_session_refusals


# ============================================================================
# 10. MPV CONTROL
# ============================================================================

# How recent a yt-dlp refusal must be to be named in a playback failure (seconds).
_REFUSAL_NOTE_SECONDS = 120.0
# Starts the text stderr_tail() gives for a refusal; the failure hint checks for it.
_REFUSAL_PREFIX = "yt-dlp answer refused by the safety check: "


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
        """Wrap an already-connected socket. Use the class methods to get one.

        Called by: MpvSession._connect(), the only place a session is built (reconnect(),
        _open_persistent_now() and _prefetch_loop() all go through it).
        """
        self._sock = sock
        self._sock_path = sock_path
        self._stderr_pipe = stderr_pipe
        self._stderr_buf = bytearray()
        self._trace_offset = 0           # how far the launcher's trace lines have been forwarded
        self._rbuf = bytearray()
        self._skipping_line = False      # inside a reply line longer than 1 MiB: its rest is thrown away
        self._next_id = 0
        self._pid: Optional[int] = None

    def _send(self, command: list) -> dict:
        """Send one command to mpv and wait (up to 5 s) for its matching reply.

        Every other method goes through here. Replies are matched by
        request_id; unrelated event lines from mpv are skipped. A line longer
        than 1 MiB is not a reply: it is thrown away up to its end
        (_skipping_line), and the reply after it is still found.

        Called by: _watch_queue(), MpvSession._get(), MpvSession._set(), MpvSession.append(), MpvSession.back(),
            MpvSession.clear_playlist(), MpvSession.move(), MpvSession.ping(), MpvSession.quit(),
            MpvSession.remove_index(), MpvSession.replace_playlist(), MpvSession.seek_to(), MpvSession.skip(),
            MpvSession.stop().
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
            if self._skipping_line:
                # Still inside the over-long line: drop everything up to and including its end.
                end = chunk.find(b"\n")
                if end < 0:
                    continue
                chunk, self._skipping_line = chunk[end + 1:], False
            self._rbuf.extend(chunk)
            if len(self._rbuf) > (1 << 20) and b"\n" not in self._rbuf:
                self._rbuf.clear()               # one line over 1 MiB is not a reply: skip it to its end
                self._skipping_line = True

    def _get(self, prop: str) -> Any:
        """Read one mpv property, e.g. "pause" or "playlist-pos".

        Called by: MpvSession.back(), MpvSession.current_path(), MpvSession.current_position(),
            MpvSession.debug_state(), MpvSession.has_current_track(), MpvSession.is_playing(),
            MpvSession.media_title(), MpvSession.paused(), MpvSession.playlist_count(),
            MpvSession.playlist_entry_url(), MpvSession.playlist_targets(), MpvSession.progress(),
            MpvSession.skip(), _block_until_idle(), _prefetch_loop().
        """
        return self._send(["get_property", prop]).get("data")

    def _set(self, prop: str, value: Any) -> None:
        """Change one mpv property.

        Called by: queue_start(), MpvSession.append_and_verify(), MpvSession.pause_off(), MpvSession.pause_on(),
            MpvSession.replace_playlist().
        """
        self._send(["set_property", prop, value])

    def _drain_stderr(self) -> None:
        """Collect whatever mpv has printed so far, without waiting.

        Called by: MpvSession._wait_for_entry(), MpvSession._mpv_error_text(),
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
                if _env_flag("YTMUSIC_TRACE"):
                    self._forward_launcher_trace()
                if len(self._stderr_buf) > _MAX_STDERR_BYTES:
                    cut = _MAX_STDERR_BYTES // 2
                    del self._stderr_buf[:cut]
                    self._trace_offset = max(0, self._trace_offset - cut)
        except (OSError, ValueError) as exc:
            _trace("MpvSession._drain_stderr", f"stopped reading mpv's messages: {type(exc).__name__}")

    def _forward_launcher_trace(self) -> None:
        """With YTMUSIC_TRACE=1, print each new trace line of the yt-dlp launcher once, as a [trace] line.

        The launcher runs inside mpv and writes its trace to mpv's stderr,
        which is otherwise only shown when playback fails. Only complete lines
        are handled; the rest waits for the next read.
        Called by: MpvSession._drain_stderr().
        """
        end = self._stderr_buf.rfind(b"\n") + 1
        if end <= self._trace_offset:
            return
        for raw in bytes(self._stderr_buf[self._trace_offset:end]).splitlines():
            text = raw.decode("utf-8", "replace").strip()
            if text.startswith("ytdl-launcher: "):
                _trace("ytdl-launcher", text[len("ytdl-launcher: "):])
        self._trace_offset = end

    def log_tail(self, limit: int = 700) -> str:
        """The last warning/error lines from mpv's log file, for diagnostics.

        Called by: MpvSession._mpv_error_text().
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

    def refusal_note(self) -> str:
        """The reason the yt-dlp launcher refused an answer in this session, or "" if none.

        The launcher writes ytdl-refusal.json into the session folder (note_refusal in
        ytdl_launcher.py). Each session gets a new folder; within a session only a refusal
        from the last _REFUSAL_NOTE_SECONDS is shown.

        Called by: MpvSession.stderr_tail().
        """
        if self._sock_path is None:
            return ""
        path = Path(self._sock_path).parent / "ytdl-refusal.json"
        try:
            with path.open(encoding="utf-8") as fh:
                entry = json.load(fh)
        except (OSError, ValueError):
            return ""
        if not isinstance(entry, dict):
            return ""
        reason, when = entry.get("reason"), entry.get("time")
        if not isinstance(reason, str) or not reason or not isinstance(when, (int, float)):
            return ""
        # A kept-alive mpv plays many tracks; a refusal from long ago is not this failure.
        if time.time() - when > _REFUSAL_NOTE_SECONDS:
            return ""
        return _REFUSAL_PREFIX + reason

    def refusals(self) -> list[dict]:
        """Every yt-dlp answer refused in this session, oldest first (see refusal_log).

        Each item has "time", "reason", "url" and "video_id" (empty when the link was not
        recorded or not recognised). [] when none were refused. Unlike refusal_note(), no
        time limit applies: the caller decides which tracks the refusals belong to.

        Called by: commands_queue._refused_tracks().
        """
        if self._sock_path is None:
            return []
        return read_session_refusals(Path(self._sock_path).parent)

    def stderr_tail(self, limit: int = 700) -> str:
        """The most useful recent mpv error text, with a yt-dlp refusal first if there was one.

        Called by: _verify_after_start(), play_kept_alive(), play_with_mpv().
        """
        refusal = self.refusal_note()
        text = self._mpv_error_text(limit)
        if refusal:
            return refusal + (" | " + text if text else "")
        return text

    def _mpv_error_text(self, limit: int) -> str:
        """The most useful recent mpv error text (log first, then stderr).

        Called by: MpvSession.stderr_tail().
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
        Called by: MpvSession.refresh(), queue_start(), play_with_mpv().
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
        private ytm-* folder, write the yt-dlp launcher into it, start mpv
        (while the launcher is tested), wait for its socket, connect, and
        (kept-alive only) remember the socket and start the look-ahead helper.

        Called by: MpvSession.open_persistent() only (in kept-alive mode
        it takes the start lock, _mpv_start_lock, first).
        """
        if not foreground:
            existing = cls.reconnect()
            if existing is not None:
                return existing
        mpv_bin = _resolve_tool("mpv", _TRUSTED_MPV)
        sock_dir = Path(tempfile.mkdtemp(prefix="ytm-", dir=_mpv_parent_dir()))
        sock_path = sock_dir / "mpv.sock"
        env = dict(os.environ)
        env[_MPV_TAG_ENV] = (f"{_MPV_TAG_FG_PREFIX}{os.getpid()}" if foreground else "1")
        started: list[tuple[subprocess.Popen, MpvSession]] = []

        def start(ytdl_bin: str) -> None:
            """Start mpv with `ytdl_bin` as its yt-dlp, wait for its socket and connect (into `started`)."""
            is_launcher = ytdl_bin == str(sock_dir / "yt-dlp")
            _check_mpv_version()                # asks mpv once per run; while the launcher is tested
            _trace("MpvSession.open_persistent",
                   f"starting a new {'foreground' if foreground else 'kept-alive'} mpv; it runs "
                   + ("our yt-dlp launcher" if is_launcher else "the system yt-dlp program"))
            cmd = [mpv_bin, "--msg-level=all=warn,ytdl_hook=info", "--idle=yes",
                   "--no-terminal", f"--input-ipc-server={sock_path}",
                   f"--log-file={sock_dir / 'mpv.log'}"]
            cmd.extend(_mpv_common_args(ytdl_bin, audio_only, sock_dir, ytdl_is_launcher=is_launcher))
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
            started.append((proc, cls()))       # a placeholder session, so a failure below still stops mpv
            # The first start of mpv on a Mac can take several seconds (it loads many libraries and builds
            # font caches); the loop below ends at once when the socket appears, so a long limit costs nothing.
            deadline = time.monotonic() + _MPV_SOCKET_WAIT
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
                time.sleep(0.01)
            else:
                raise YTMusicWrapperError("Timed out waiting for mpv IPC socket.")
            _reap_child(proc)
            session = cls._connect(sock_path, proc.stderr)
            session._pid = proc.pid
            started[-1] = (proc, session)

        def stop_started() -> None:
            """Stop the mpv in `started` (one that failed to start, or runs a yt-dlp that is not used)."""
            for proc, session in started:
                session.close()
                if proc.poll() is None:
                    try:
                        proc.kill()
                        proc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired) as exc:  # its folder is removed next; traced
                        _trace("_open_persistent_now",
                               f"stopping an mpv that failed to start failed: {type(exc).__name__}")
            started.clear()
            with contextlib.suppress(OSError):
                sock_path.unlink()

        try:
            # Linux 15.4.5, Mac 15.4.6: mpv starts while the yt-dlp launcher is tested (it only runs yt-dlp once it is
            # given a link, which happens after this returns). Should the test fail, that mpv is stopped and
            # one with the system yt-dlp program started instead, as before.
            ytdl_bin = _ytdlp_for_mpv(sock_dir, while_testing=start)
            if started and ytdl_bin != str(sock_dir / "yt-dlp"):
                stop_started()
            if not started:
                start(ytdl_bin)
            session = started[0][1]
        except BaseException:
            stop_started()
            shutil.rmtree(sock_dir, ignore_errors=True)
            raise
        if not foreground:
            _write_last_socket(sock_path)
            _spawn_prefetcher(sock_path, ytdl_bin)
        return session

    @classmethod
    def reconnect(cls) -> Optional["MpvSession"]:
        """Connect to the remembered kept-alive mpv; None if there is none.

        Called by: play_kept_alive(), player_back(), player_pause(), player_quit(), player_seek(), player_skip(),
            player_status(), _playing_queue_index(), _refused_tracks(), _watch_queue(), queue_add(), queue_clear(),
            queue_remove(), queue_shuffle(), queue_start(), MpvSession._open_persistent_now(), MpvSession.refresh().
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
        Called by: play_kept_alive() (play) and queue_start() (queue play).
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
        """Close our connection. mpv itself keeps running.

        Called by many functions, e.g. play_kept_alive(), _end_private_mpv(), player_quit(), _watch_queue().
        """
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None
        if self._stderr_pipe is not None:
            # The read end of mpv's stderr pipe: a command ending closes it anyway, and mpv goes on
            # (it ignores SIGPIPE). The window never ends, so each mpv it started left one descriptor open.
            with contextlib.suppress(OSError, ValueError):
                self._stderr_pipe.close()
            self._stderr_pipe = None

    def shutdown(self) -> None:
        """Quit mpv, close the connection and remove its private folder.

        Called by: queue_start(), MpvSession.refresh().
        """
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

        Called by: queue_clear().
        """
        try:
            idle = self._get("idle-active")
            pos = self._get("playlist-pos")
        except YTMusicWrapperError:
            return False
        return idle is False and isinstance(pos, int) and pos >= 0

    def stop(self) -> None:
        """Stop playback and empty mpv's playlist; mpv stays open and idle.

        Called by: queue_clear().
        """
        self._send(["stop"])

    def is_playing(self) -> bool:
        """True if mpv has a track loaded AND audio is actually flowing.

        "Audio is flowing" means audio-params/channel-count is above zero,
        which only happens once the stream has really opened.

        Called by: MpvSession._entry_state(), MpvSession.wait_until_playing(),
        commands_player.player_status(), commands_player.play_kept_alive().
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

        Called by: _verify_after_start(), play_kept_alive(), play_with_mpv().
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

        Called by: player_status(), _playing_queue_index(), queue_clear(), queue_shuffle(), queue_start(),
            MpvSession._entry_state(), MpvSession.append_and_verify(), MpvSession.replace_playlist().
        """
        pos = self._get("playlist-pos")
        return pos if isinstance(pos, int) else -1

    def current_path(self) -> Optional[str]:
        """The link or file mpv is playing now, or None.

        Called by: queue_clear(), _playing_queue_index(),
        _verify_after_start().
        """
        value = self._get("path")
        return value if isinstance(value, str) and value else None

    def playlist_entry_url(self, index: int) -> Optional[str]:
        """The link or file of playlist entry `index`, or None.

        Called by: MpvSession._entry_index(), MpvSession.append_and_verify(), _prefetch_loop().
        """
        try:
            value = self._get(f"playlist/{index}/filename")
        except YTMusicWrapperError:
            return None
        return value if isinstance(value, str) and value else None

    def skip(self) -> bool:
        """Go to the next playlist entry. False if already at the last one.

        Called by: commands_player.player_skip(), commands_player.play_kept_alive(),
        search_panel.SearchPanel.play_result(), search_panel.done_with_notes().
        """
        pos = self._get("playlist-pos")
        count = self._get("playlist-count")
        if isinstance(pos, int) and isinstance(count, int) and pos >= count - 1:
            return False
        self._settle_current(pos)
        self._send(["playlist-next"])
        return True

    def _settle_current(self, pos: object) -> None:
        """Wait (at most _SKIP_SETTLE_MAX s) until entry `pos` is the one playing and has played _SKIP_SETTLE_POS s.

        A playlist-next sent within ~50 ms of a track starting can leave mpv's next file half-opened for as long
        as a client keeps polling (see _SKIP_SETTLE_POS in constants.py). Right after a skip, mpv's playlist-pos
        is already the new entry while time-pos may still be the OLD track's for a moment (seen once in 40 double
        skips), so time-pos counts only once playlist-playing-pos is `pos` too. A track already playing passes at
        the first read; one still loading (a stream being resolved) is waited for at most _SKIP_SETTLE_MAX, then
        skipped anyway. `pos` is the caller's read of playlist-pos; when it is not a number only time-pos is used.
        Called by: MpvSession.skip(), MpvSession.back().
        """
        deadline = time.monotonic() + _SKIP_SETTLE_MAX
        while True:
            playing = self._get("playlist-playing-pos") if isinstance(pos, int) else pos
            played = self._get("time-pos")
            if playing == pos and isinstance(played, (int, float)) and played >= _SKIP_SETTLE_POS:
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.02)

    def clear_playlist(self) -> None:
        """Remove every playlist entry except the one being played.

        Called by: queue_clear().
        """
        self._send(["playlist-clear"])

    def playlist_count(self) -> int:
        """How many entries mpv's playlist has.

        Called by: MpvSession._entry_index().
        """
        count = self._get("playlist-count")
        return count if isinstance(count, int) else 0

    def remove_index(self, index0: int) -> None:
        """Remove playlist entry `index0` (0-based).

        Called by: queue_remove().
        """
        self._send(["playlist-remove", index0])

    def playlist_targets(self) -> list[str]:
        """Every playlist entry's link or file, in mpv's order (one question to mpv).

        An entry mpv describes oddly becomes "" (it then matches no queue entry).
        Called by: queue_shuffle(), queue_remove().
        """
        items = self._get("playlist")
        if not isinstance(items, list):
            return []
        return [str(item.get("filename") or "") if isinstance(item, dict) else "" for item in items]

    def move(self, index_from: int, index_to: int) -> None:
        """Move playlist entry `index_from` so it takes the place of entry `index_to` (0-based).

        mpv's playlist-move: the track playing keeps playing wherever it goes.
        Called by: _reorder_mpv(), MpvSession._move_after().
        """
        self._send(["playlist-move", index_from, index_to])

    def pause_on(self) -> None:
        """Pause playback.

        Called by: commands_player.player_pause(), commands_player.play_kept_alive().
        """
        self._set("pause", True)

    def pause_off(self) -> None:
        """Resume playback.

        Called by: commands_player.player_pause().
        """
        self._set("pause", False)

    def paused(self) -> bool:
        """True if playback is paused.

        Called by: _cmd_pause().
        """
        return bool(self._get("pause") or False)

    def media_title(self) -> Optional[str]:
        """The title mpv shows for the current track (cleaned, at most 300 characters), or None.

        For a stream this is the title yt-dlp found; for a local file, the
        file's title tag or its name. It comes from outside, so it is cleaned
        with _clamp_text like every other outside text.
        Called by: player_status().
        """
        value = self._get("media-title")
        if not isinstance(value, str):
            return None
        return _clamp_text(value, 300) or None      # "" (only unsafe characters) -> None

    def progress(self) -> tuple[Optional[float], Optional[float]]:
        """(seconds played, track length in seconds) of the current track; None where unknown.

        Both are None between tracks; the length is None for a live stream.
        Called by: player_status().
        """
        played, length = self._get("time-pos"), self._get("duration")
        def seconds(value: Any) -> Optional[float]:
            """A number of seconds, or None when mpv gave something else.

            Called by: MpvSession.progress().
            """
            return float(value) if isinstance(value, (int, float)) and value >= 0 else None
        return seconds(played), seconds(length)

    def seek_to(self, seconds: float) -> float:
        """Jump to `seconds` into the current track; returns where it jumped to (seconds).

        The time is kept inside the track: at most 1 second before its end,
        because a jump to the very end would start the next track. mpv's own
        answer is checked, so a stream that cannot be jumped in says so.
        Raises YTMusicWrapperError when the length is unknown (a live stream,
        or between tracks) or mpv refuses.
        Called by: player_seek() (the window's progress slider).
        """
        _played, length = self.progress()
        if length is None:
            raise YTMusicWrapperError("This track's length is not known (a live stream, or "
                                      "between tracks), so it cannot be jumped in.")
        target = max(0.0, min(float(seconds), length - 1.0))
        reply = self._send(["seek", target, "absolute"])
        if reply.get("error") != "success":
            raise YTMusicWrapperError("mpv could not jump in this track: "
                                      + _clamp_text(str(reply.get("error")), 80))
        return target

    def back(self) -> bool:
        """Go to the previous playlist entry. False if already at the first one.

        Called by: player_back().
        """
        pos = self._get("playlist-pos")
        if not isinstance(pos, int) or pos <= 0:
            return False
        self._settle_current(pos)
        self._send(["playlist-prev"])
        return True

    def quit(self) -> None:
        """Ask mpv to exit. Errors are ignored (it may already be gone).

        Called by: MpvSession.shutdown(), queue_start(), _cmd_skip(),
        play_with_mpv().
        """
        try:
            self._send(["quit"])
        except YTMusicWrapperError as exc:  # mpv may already be gone; the caller closes and stops it next
            _trace("MpvSession.quit", f"quit not delivered: {type(exc).__name__}")

    def append(self, url_or_path: str) -> None:
        """Add one track to the end of the playlist; start it if mpv is idle.

        Called by: queue_add(), queue_start().
        """
        self._send(["loadfile", _mpv_safe_url(url_or_path), "append-play"])

    def replace_playlist(self, targets: list[str], *,
                         start_playing: bool = True,
                         start_index: int = 0) -> None:
        """Replace mpv's whole playlist with `targets`.

            start_index     entry to begin at (0-based), from --start
            start_playing   False leaves it paused
        Used by `queue play` and foreground playback. NOT used by `play`,
        which must keep the existing playlist (see append_and_verify).

        Called by: queue_start(), play_with_mpv(), MpvSession.verify_or_retry_playing().
        """
        if not targets:
            self._send(["stop"])
            return
        first_idx = max(0, min(start_index, len(targets) - 1))
        if start_playing:
            self._set("pause", False)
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
        busy = False                     # mpv was seen working on the playlist (not idle)
        while time.monotonic() < deadline:
            self._drain_stderr()
            if self.is_playing():
                time.sleep(0.5)
                self._drain_stderr()
                if self.is_playing():
                    return True
            elif self._attempt_over(busy):
                _trace("MpvSession.wait_until_playing", "mpv went idle without playing: this attempt is over")
                return False
            busy = busy or self._get_or_none("idle-active") is False
            time.sleep(0.1)
        self._drain_stderr()
        return self.is_playing()

    def _get_or_none(self, prop: str) -> Any:
        """_get(prop), or None when mpv does not answer.

        Called by: MpvSession.wait_until_playing(), MpvSession._attempt_over(), MpvSession._wait_for_entry().
        """
        try:
            return self._get(prop)
        except YTMusicWrapperError:
            return None

    def _attempt_over(self, busy: bool) -> bool:
        """True when a start attempt can no longer succeed: mpv was busy (`busy`) and is idle again now.

        An idle mpv (--idle=yes) has played past the end of its playlist: every entry it was given has
        ended, a failed one included, and nothing starts again until the tool sends a command. Waiting
        out the rest of _PLAYBACK_VERIFY_SECONDS could not change the answer (Linux 15.4.5, Mac 15.4.6; before, a
        track that failed at once still took 25 s per attempt to be reported).
        Called by: wait_until_playing().
        """
        return busy and self._get_or_none("idle-active") is True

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
            get_ui().say(f"  [playback] attempt {tries}/{max_tries} did not start "
                  f"playing; retrying in {delay:.0f} s...", error=True)
            time.sleep(delay)
            try:
                self.replace_playlist(targets, start_index=start_index)
            except YTMusicWrapperError as exc:
                get_ui().say(f"  [playback] retry {tries} could not reissue loadfile: "
                      f"{_clamp_text(str(exc), 200)}", error=True)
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
        started = False                  # mpv was seen on this entry (loading or playing it)
        while time.monotonic() < deadline:
            self._drain_stderr()
            state = self._entry_state(index)
            if state != "waiting":
                time.sleep(0.5)
                self._drain_stderr()
                if self._entry_state(index) == state:
                    return state
                continue
            # Linux 15.4.5, Mac 15.4.6: once mpv has been on this entry and has left it without it playing, the entry has
            # ended (a failed load moves mpv on, or to idle after the last entry) and nothing brings mpv back
            # to it but the retry below; before, the rest of the 25 s was waited out first.
            if self._get_or_none("playlist-pos") == index:
                started = True
            elif started:
                _trace("MpvSession._wait_for_entry", f"mpv left entry {index} without playing it")
                return "failed"
            time.sleep(0.1)
        self._drain_stderr()
        state = self._entry_state(index)
        return "failed" if state == "waiting" else state

    def _move_after(self, index: int, playing: int) -> int:
        """Move the entry at `index` to just after entry `playing`; returns where it is now.

        Nothing moves when `playing` is -1 (nothing is playing) or the entry is already there.
        Called by: MpvSession.append_and_verify().
        """
        if playing < 0 or index <= playing + 1:
            return index
        self.move(index, playing + 1)
        return playing + 1

    def append_and_verify(self, target: str, *, insert_next: bool = False,
                          attempt_timeout: float = _PLAYBACK_VERIFY_SECONDS,
                          delay: float = _PLAYBACK_RETRY_DELAY,
                          max_tries: int = _PLAYBACK_RETRY_MAX) -> str:
        """Append `target` and report what happened to THAT entry.

        With `insert_next` the new entry is moved to just after the track playing now (so it plays
        next, ahead of the rest of the playlist); with nothing playing it is simply added and started.

        Returns "playing" (the new entry is playing), "queued" (another
        track is playing and the new entry waits behind it) or "failed".
        A retry restarts only the appended entry, so the rest of mpv's
        playlist is never replaced.

        Called by: play_kept_alive().
        """
        safe = _mpv_safe_url(target)
        playing = self.current_position() if insert_next else -1
        self.append(target)
        index = self._entry_index(safe)
        if index is None:
            return "failed"
        index = self._move_after(index, playing)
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
            get_ui().say(f"  [playback] attempt {tries}/{max_tries} did not start "
                  f"playing; retrying in {delay:.0f} s...", error=True)
            time.sleep(delay)
            try:
                found = index if self.playlist_entry_url(index) == safe else self._entry_index(safe)
                if found is None:
                    playing = self.current_position() if insert_next else -1
                    self.append(target)
                    found = self._entry_index(safe)
                    if found is not None:
                        found = self._move_after(found, playing)
                if found is None:
                    continue
                index = found
                if self._entry_state(index) == "waiting":
                    self._set("playlist-pos", index)
            except YTMusicWrapperError as exc:
                get_ui().say(f"  [playback] retry {tries} could not restart the track: "
                      f"{_clamp_text(str(exc), 200)}", error=True)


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
    # -I -S, as the `ytmusic` launcher starts the program: no PYTHON* variables, no user site folder, and the
    # environment's start-up files (.pth, sitecustomize) run only after the entry file has checked them.
    with contextlib.suppress(OSError):
        _reap_child(subprocess.Popen(
            [sys.executable, "-I", "-S", str(_entry_script()), "_prefetch", str(sock_path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, cwd=str(sock_path.parent),
            start_new_session=True,
        ))


def _prefetch_loop(sock_path: Path) -> int:
    """The look-ahead helper: resolve the next two tracks before they play.

    Every 2 seconds it asks mpv which entries come next and runs the
    launcher with --ytm-prefetch for each new link, so the answer is ready
    when mpv needs it. Ends when mpv stops answering.

    Called by: _internal_mode().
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
        pass
    except OSError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    if not Path("/proc").is_dir():
        # A Mac has no /proc (14.1.3_Mac): ask psutil whether it is a zombie.
        psutil = _import_psutil()
        if psutil is None:
            return False
        try:
            return bool(psutil.Process(pid).status() == psutil.STATUS_ZOMBIE)
        except Exception:  # noqa: BLE001 - psutil.Error: gone, or details refused
            return False
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        return text.rsplit(")", 1)[1].split()[0] == "Z"
    except (OSError, IndexError):
        return False


def _wait_for_process_exit(pid: int, timeout: float = 2.0) -> bool:
    """Wait up to `timeout` seconds for process `pid` to exit. True if it did.

    Called by: _end_private_mpv(), play_with_mpv().
    """
    deadline = time.monotonic() + timeout
    while True:
        if _process_gone(pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


class ForegroundStartFailed(YTMusicWrapperError):
    """`play --no-keep-alive`: the private mpv did not start playing.

    Carries what is needed to explain it (stderr_tail, mpv_state, probe),
    so the caller can first offer a login and then print the hint.
    Raised by: play_with_mpv(report=False). Caught by: play_private().
    """

    def __init__(self, stderr_tail: str, mpv_state: str, probe: str) -> None:
        """Keep the three explanations; the message stays the one 13.1.0 printed.

        Called by: play_with_mpv(), which raises it.
        """
        super().__init__("foreground playback failed to start")
        self.stderr_tail, self.mpv_state, self.probe = stderr_tail, mpv_state, probe

    def report(self) -> None:
        """Print the "did not start playing" message and what to try next.

        Called by: play_with_mpv(), play_private().
        """
        print("Foreground mpv did not start playing.", file=sys.stderr)
        _playback_failed_hint(PROG, self.stderr_tail, self.mpv_state, self.probe)


def play_with_mpv(url: str, audio_only: bool = True, *, report: bool = True) -> None:
    """Play one track in a private mpv and wait until it ends.

    This is `play --no-keep-alive`. It never touches the kept-alive mpv.
    On the way out it quits mpv, waits for it, and removes its folder.
    If mpv does not start playing, ForegroundStartFailed is raised; with
    report=True (the default) the explanation is printed first.
    Called by: play_private() (commands_player).
    """
    url = _mpv_safe_url(url)
    session = MpvSession.open_persistent(audio_only=audio_only, foreground=True)
    proc_pid = session._pid
    try:
        session.replace_playlist([url], start_index=0)
        if not session.verify_or_retry_playing([url], start_index=0):
            failed = ForegroundStartFailed(session.stderr_tail(), session.debug_state(),
                                           _probe_stream_error(url))
            if report:
                failed.report()
            raise failed
        _block_until_idle(session)
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        raise
    finally:
        try:
            session.quit()
        except YTMusicWrapperError as exc:  # mpv may already be gone; it is closed next; traced, not hidden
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


def _block_until_idle(session: MpvSession, poll: float = 1.0) -> None:
    """Wait until mpv has nothing left to play (used by --no-keep-alive).

    Called by: _queue_cmd_play(), play_with_mpv().
    """
    while True:
        time.sleep(poll)
        try:
            if session._get("idle-active") is True:
                return
        except YTMusicWrapperError:
            return


# Whole-word test for "this track needs a signed-in session" wording in a yt-dlp error.
# \b stops "age" matching inside "message", "storage" or "page"; "confirm" is a prefix
# so "confirm your age" and "confirmation" still match. Compiled once (it is reused).
_SIGN_IN_ADVICE_WORDS = re.compile(
    r"\b(?:age|sign[- ]?in|log[- ]?in|cookies?)\b|\bconfirm", re.IGNORECASE)


def playback_reason(stderr_tail: str = "", probe: str = "") -> str:
    """The single line that says why playback failed (the status line of the terminal and the window).

    A yt-dlp safety refusal comes first, because it is the cause and the
    probe and mpv's text can only hide it. Then yt-dlp's own answer, then
    mpv's error text. Never empty: "no reason was reported" is said instead.
    Called by: _playback_failed_hint(), services.playback_reason(),
    ytmusic_gui.queue_panel, ytmusic_gui.search_panel.
    """
    if stderr_tail.startswith(_REFUSAL_PREFIX):
        return stderr_tail.split(" | ", 1)[0].strip()
    return (probe or stderr_tail or "no reason was reported by mpv or yt-dlp").strip()


def _forced_clients() -> str:
    """The YouTube clients MPV_YTDL_OPTIONS forces on mpv's yt-dlp ("android,ios"), or "" when yt-dlp chooses.

    Only the form mpv is actually given counts (see _safe_mpv_ytdl_option); "default" is yt-dlp's choice.
    Called by: _playback_failed_hint().
    """
    raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip() or _DEFAULT_YTDL_OPTIONS
    if raw.lower() in ("", "none", "off", "default"):
        return ""
    option = _safe_mpv_ytdl_option(raw)
    if option is None:
        return ""
    match = re.search(r"(?:^|[:;])player_client=([A-Za-z0-9_,-]+)", option[1])
    named = [c for c in (match.group(1).split(",") if match else []) if c]
    if "default" in named:
        return ""                      # yt-dlp's own clients are still asked for
    return ",".join(c for c in named if not c.startswith("-"))


def _playback_failed_hint(prog: str, stderr_tail: str = "", state: str = "",
                          probe: str = "") -> None:
    """Print the "mpv is not playing" explanation and what to try next.

    Called by: _print_play_result() (queue play), _report_kept_alive_play() (play),
    ForegroundStartFailed.report().
    """
    yt_dlp = _yt_dlp()
    print(f"  Playback failed: {playback_reason(stderr_tail, probe)}", file=sys.stderr)
    if state:
        print(f"  mpv state: {state}", file=sys.stderr)
    if probe:
        print(f"  yt-dlp says: {probe}", file=sys.stderr)
        low = probe.lower()
        residual = _residual_note(probe)
        if residual:
            print(f"  {residual}", file=sys.stderr)
        if "requested format is not available" in low or "unable to extract" in low:
            try:
                ver = (yt_dlp.version.__version__ if yt_dlp is not None
                       else _ytdlp_binary_version(_resolve_ytdlp()))
            except (YTMusicWrapperError, AttributeError):
                ver = ""
            forced = _forced_clients()
            if forced:
                print(
                    f"\n  MPV_YTDL_OPTIONS forces the YouTube client(s) {forced}. Current yt-dlp\n"
                    "  drops android and ios formats that have no PO token, and skips those\n"
                    "  clients with a login, so a forced client can leave nothing to play.\n"
                    f"  Let yt-dlp choose:  unset MPV_YTDL_OPTIONS; {prog} skip --quit\n",
                    file=sys.stderr,
                )
            print(
                f"\n  yt-dlp {ver or '(unknown version)'} could not find a playable audio format.\n"
                "  Most often YouTube is limiting this connection (look for 'HTTP Error 429' or\n"
                "  'not a bot' above, or run:  .venv/bin/yt-dlp -F <link>). Then wait a few\n"
                "  hours, try another connection, or sign in (./ytmusic cookies).\n"
                "  If it is not that: update yt-dlp (pip install -U yt-dlp, inside your venv),\n"
                "  and install deno, the JavaScript runtime yt-dlp uses on its own (node is\n"
                "  only used when asked for); see the yt-dlp wiki page 'EJS'.\n",
                file=sys.stderr,
            )
        if not residual and _SIGN_IN_ADVICE_WORDS.search(probe):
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
    if stderr_tail.startswith(_REFUSAL_PREFIX):
        # A safety refusal, not a timing or network failure: the timing and client advice below
        # would send the user the wrong way.
        print(
            "  yt-dlp refused this track's stream link as unsafe, so mpv was given nothing\n"
            "  to play. This is a safety refusal, not a timing or network problem: waiting\n"
            "  longer or changing the client will not help. Try another track. If this one\n"
            "  keeps failing, update yt-dlp (pip install -U yt-dlp, in your venv) and report\n"
            "  the track.\n",
            file=sys.stderr,
        )
        return
    print(
        f"  mpv accepted the queue but is not playing audio — the first\n"
        f"  track probably failed to resolve (CDN 403, region lock, or\n"
        f"  yt-dlp error).\n"
        f"\n"
        f"  Link used too soon? YouTube refuses a stream opened right after\n"
        f"  it is issued. Force a longer pause, after `{prog} skip --quit`:\n"
        f"    YTMUSIC_STREAM_WAIT=10 {prog} queue play\n"
        f"\n"
        f"  Clients: yt-dlp chooses the YouTube client by default. To force\n"
        f"  one, or to go back to yt-dlp's choice (again after `skip --quit`):\n"
        f"    MPV_YTDL_OPTIONS=\"extractor-args=youtube:player_client=tv\" "
        f"{prog} queue play\n"
        f"    MPV_YTDL_OPTIONS=none {prog} queue play\n"
        f"\n"
        f"  Or inspect mpv directly:\n"
        f"    killall mpv; mpv --no-video --msg-level=all=info \"<URL>\"\n"
        f"\n"
        f"  Known client values: web, android, ios, tv, tv_embedded,\n"
        f"  mweb, web_safari, web_embedded, android_vr.",
        file=sys.stderr,
    )


def _probe_stream_error(url: str) -> str:
    """Ask yt-dlp directly why a link will not play; "" if yt-dlp is happy.

    Used only to explain a playback failure to the user. It uses the same
    login as mpv (MPV_YTDL_COOKIES), through a private copy that is deleted
    afterwards. yt-dlp's text is read as UTF-8 with bad bytes replaced, so
    one stray byte can never crash the failure path.
    Called by: the playback failure path.
    """
    if not url.startswith(("http://", "https://")):
        return ""
    try:
        _validate_host(url)
        cmd = [*_ytdlp_command(), "--ignore-config", "--no-warnings", "-J",
               "--flat-playlist", "--format", "bestaudio/best", "--no-playlist"]
        with _cookie_copy(_login_setting()) as chosen:
            if chosen is not None:
                flag = "--cookies-from-browser" if chosen[0] == "browser" else "--cookies"
                cmd += [flag, chosen[1]]
            raw = os.environ.get("MPV_YTDL_OPTIONS", "").strip() or _DEFAULT_YTDL_OPTIONS
            if raw.lower() not in ("", "none", "off", "default"):
                option = _safe_mpv_ytdl_option(raw)
                if option is not None:
                    cmd += ["--extractor-args", option[1]]
            cmd += ["--", _mpv_safe_url(url)]
            result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=60.0, env=_ytdlp_child_env())
        if result.returncode == 0:
            return ""
        err = [ln for ln in (result.stderr or "").splitlines() if ln.strip()]
        text = " ".join(err[-2:]) if err else f"yt-dlp exited with code {result.returncode}"
        return _clamp_text(re.sub(r"\x1b\[[0-9;]*m", "", text), 400)
    except (YTMusicWrapperError, OSError, subprocess.TimeoutExpired) as exc:
        return _ToolMessage(_clamp_text(f"probe could not run: {exc}", 200))
