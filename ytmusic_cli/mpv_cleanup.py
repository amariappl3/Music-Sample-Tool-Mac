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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .constants import _MPV_TAG_ENV, _MPV_TAG_FG_PREFIX, _ORPHAN_MIN_AGE
from .hardening import _mpv_parent_dirs
from . import macos
from .storage import _read_last_socket, _say_once_a_day


# ============================================================================
# 5e. STRAY MPV CLEANUP
# ============================================================================

_PROC = Path("/proc")        # Linux's live list of processes; a Mac has none (14.1.3_Mac: psutil)

def _pid_alive(pid: int) -> bool:
    """True while process `pid` exists (or exists as someone else's process).

    Linux: its /proc folder. Elsewhere (a Mac): os.kill(pid, 0), which
    sends nothing and only asks whether the process is there. 14.1.3_Mac.
    Called by: _kill_with_escalation(), _reap_orphan_mpv().
    """
    if _PROC.is_dir():
        return Path(f"/proc/{pid}").exists()
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill_with_escalation(pid: int) -> None:
    """Stop a process: ask politely (SIGTERM), then force it after 2 seconds.

    Called by: _reap_orphan_mpv().
    """
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return
        time.sleep(0.05)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


def _proc_age_seconds(pid: int) -> Optional[float]:
    """How long a process has been running, read from /proc (Linux only).

    Called by: _scan_proc().
    """
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        fields = text.rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        return uptime - start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


@dataclass
class _TaggedProcess:
    """One of YOUR processes that carries our mpv tag (_MPV_TAG_ENV).

        pid      its process id
        tag      the tag's value: b"1" (kept-alive) or b"fg-<owner pid>"
        command  its command line, one item per word
        age      seconds it has been running, or None if unknown
    """
    pid: int
    tag: bytes
    command: list[str]
    age: Optional[float]


def _tag_value(environment: list[bytes]) -> Optional[bytes]:
    """The value of our tag in a list of b"NAME=value" items, or None.

    Called by: _scan_proc(), _scan_psutil().
    """
    prefix = f"{_MPV_TAG_ENV}=".encode()
    return next((item[len(prefix):] for item in environment if item.startswith(prefix)), None)


def _scan_proc() -> list[_TaggedProcess]:
    """Linux: your tagged processes, read from /proc. Called by: _reap_orphan_mpv()."""
    found = []
    # /proc has one numbered folder per running process.
    for entry in _PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            env_bytes = (entry / "environ").read_bytes()
            cmdline = (entry / "cmdline").read_bytes()
        except (OSError, PermissionError):
            continue
        tag = _tag_value(env_bytes.split(b"\x00"))
        if tag is None:
            continue
        pid = int(entry.name)
        found.append(_TaggedProcess(pid, tag, [c.decode("utf-8", "replace")
                                               for c in cmdline.split(b"\x00") if c],
                                    _proc_age_seconds(pid)))
    return found


def _scan_psutil() -> Optional[list[_TaggedProcess]]:
    """Without /proc (a Mac): your tagged processes, through psutil. 14.1.3_Mac.

    None when psutil is not installed (the caller says so). A process that
    ends while it is read, or whose details macOS will not give, is skipped.
    Called by: _reap_orphan_mpv().
    """
    try:
        import psutil
    except ImportError:
        return None
    found = []
    me, now = os.getuid(), time.time()
    for proc in psutil.process_iter(["pid", "uids", "create_time"]):
        try:
            if proc.info["uids"] is None or proc.info["uids"].real != me:
                continue
            environment = proc.environ()
            tag_text = environment.get(_MPV_TAG_ENV)
            if tag_text is None:
                continue
            command = proc.cmdline()
        except (psutil.Error, OSError):
            continue
        created = proc.info["create_time"]
        found.append(_TaggedProcess(proc.info["pid"], tag_text.encode("utf-8", "replace"), command,
                                    now - created if isinstance(created, (int, float)) else None))
    return found


def _remove_socket_dir(sock_path: Path) -> None:
    """Delete mpv's private ytm-* folder, after waiting for its socket to go.

    Only folders directly inside one of _mpv_parent_dirs(), named ytm-* and
    owned by us are removed.

    Called by: 6 functions, e.g. MpvSession.shutdown(), queue_start(),
    player_quit().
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
    """Stop mpv processes this tool started that nothing uses any more (Linux and Mac).

    Every mpv we start carries the environment tag YTMUSIC_CLI_KEEPALIVE:
    "1" for the kept-alive player, "fg-<pid>" for a --no-keep-alive one.
    A kept-alive mpv is spared if it is the remembered live session. A
    foreground mpv is spared while its owner process is alive. Anything
    younger than 15 seconds is spared. The processes are found through
    /proc on Linux and through psutil on a Mac (14.1.3_Mac); the rules that
    decide are the same. On a Mac without psutil it says so, once a day.
    Called by: _prepare_run() at start and at exit, and MpvSession.refresh().
    """
    if _PROC.is_dir():
        candidates = _scan_proc()
    elif macos.IS_MAC:
        scanned = _scan_psutil()
        if scanned is None:
            _say_once_a_day("psutil", "Warning: lost mpv players cannot be cleaned up on this Mac: "
                            "the psutil library is missing. Install it in your .venv: "
                            "pip install psutil  (see requirements.in)")
            return
        candidates = scanned
    else:
        return
    if not candidates:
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
    for proc in candidates:
        # Not the kept-alive tag, so it must be "fg-<owner pid>": leave it alone
        # while that owner is still running.
        if proc.tag != b"1":
            owner = proc.tag[len(_MPV_TAG_FG_PREFIX):]
            if not proc.tag.startswith(_MPV_TAG_FG_PREFIX.encode()) or not owner.isdigit():
                continue
            if _pid_alive(int(owner)):
                continue
        if proc.pid == os.getpid():
            continue
        if not any("mpv" in os.path.basename(word) for word in proc.command[:2]):
            continue
        if proc.age is not None and proc.age < _ORPHAN_MIN_AGE:
            continue
        sock_arg = next((part.split("=", 1)[1] for part in proc.command
                         if part.startswith("--input-ipc-server=")), None)
        if sock_arg is None:
            continue
        # This is the live kept-alive player. Never stop it.
        if live_ok and live_socket is not None and Path(sock_arg) == live_socket:
            continue
        _kill_with_escalation(proc.pid)
        _remove_socket_dir(Path(sock_arg))
