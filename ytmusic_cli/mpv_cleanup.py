"""ytmusic_cli/mpv_cleanup.py: stopping mpv players this tool started and lost track of (section 5e).

Kept small on purpose: every command runs this cleanup, and it needs
nothing of the much larger playback code (playback.py), so most commands
start without loading that.
"""

import contextlib
import os
import shutil
import signal
import socket
import stat
import sys
import time
from pathlib import Path
from typing import Optional

from .constants import _MPV_TAG_ENV, _MPV_TAG_FG_PREFIX, _ORPHAN_MIN_AGE
from .hardening import _mpv_parent_dirs
from .storage import _read_last_socket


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
