"""ytmusic_cli/mpv_cleanup.py: stopping mpv players this tool started and lost track of (section 5e).

Overview: Beginner Guide, chapter "ytmusic_cli/mpv_cleanup.py".
"""

import os
import select
import shutil
import signal
import socket
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .constants import _MPV_TAG_ENV, _MPV_TAG_FG_PREFIX, _ORPHAN_MIN_AGE, YTMusicWrapperError, _check_libraries_for
from .hardening import _mpv_parent_dirs, _trace
from . import macos
from .storage import _read_last_socket, _say_once_a_day


# ============================================================================
# 5e. STRAY MPV CLEANUP
# ============================================================================
# Overview: Beginner Guide, chapter "ytmusic_cli/mpv_cleanup.py".

_PROC = Path("/proc")


def _pid_alive(pid: int) -> bool:
    """True while process `pid` exists (or exists as someone else's process).

    Linux: its /proc folder. Elsewhere (a Mac): os.kill(pid, 0), which
    sends nothing and only asks whether the process is there. 14.1.3_Mac.
    Called by: _may_be_stray_mpv().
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


def _proc_start_ticks(pid: int) -> Optional[int]:
    """Linux: when a process started, in clock ticks since boot (field 22 of /proc/<pid>/stat); None if unknown.

    Called by: _proc_age_seconds(), _start_marker(), _scan_proc().
    """
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        # The command name (field 2) is in parentheses and may contain spaces or ")",
        # so the fields are counted from the LAST ")".
        return int(text.rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def _proc_age_seconds(pid: int, start_ticks: Optional[int] = None) -> Optional[float]:
    """Linux: how long a process has been running, read from /proc; None if unknown.

    Called by: _scan_proc().
    """
    if start_ticks is None:
        start_ticks = _proc_start_ticks(pid)
    if start_ticks is None:
        return None
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
        return uptime - start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return None


def _import_psutil() -> Any:
    """The psutil module, or None when it is not installed or another account could change its files.

    psutil is checked like the other libraries (_check_libraries_for) before it is first loaded: a change
    to it would run as you. A refused psutil is said once a day, and the callers carry on without it.
    Called by: _start_marker(), _scan_psutil(), playback._process_gone().
    """
    try:
        _check_libraries_for("psutil")
        import psutil
    except ImportError:
        return None
    except YTMusicWrapperError as exc:
        _say_once_a_day("psutil-unsafe", f"Warning: psutil is not used: {exc}")
        return None
    return psutil


def _start_marker(pid: int) -> Optional[float]:
    """When process `pid` started, as a number that identifies it together with pid; None if unknown.

    A process ID can be reused after its process ends; the pair (pid, start
    time) cannot. Linux: /proc's start ticks. A Mac: psutil's create_time.
    Called by: _kill_with_escalation(), keyring_logins._write_owner_list(), keyring_logins._owner_has_ended().
    """
    if _PROC.is_dir():
        ticks = _proc_start_ticks(pid)
        return None if ticks is None else float(ticks)
    psutil = _import_psutil()
    if psutil is None:
        return None
    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.Error, OSError, ValueError):
        return None


def _kill_with_escalation(pid: int, start: float) -> bool:
    """Stop one process: ask politely (SIGTERM), then force it (SIGKILL) after 2 seconds.

    `start` is the start marker read when the process was judged; if the
    number now belongs to another process, nothing is sent. Returns True if
    a signal was sent. Linux 5.3+: the process is pinned with a pidfd first
    and every signal goes through it. Elsewhere (a Mac): the start time is
    checked again right before each signal.
    Called by: _reap_orphan_mpv().
    """
    pidfd: Optional[int] = None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            pidfd = os.pidfd_open(pid)
        except ProcessLookupError:
            return False
        except OSError as exc:
            _trace("_kill_with_escalation", f"no pidfd ({type(exc).__name__}); using start-time checks")
    try:
        # Checked AFTER pinning: if the start time still matches, the pidfd is our process.
        if _start_marker(pid) != start:
            _trace("_kill_with_escalation", "the process changed before it was stopped; left alone")
            return False
        if not _send(pid, pidfd, signal.SIGTERM):
            return False
        if pidfd is not None:
            ended, _, _ = select.select([pidfd], [], [], 2.0)
            if ended:
                return True
        else:
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if _start_marker(pid) != start:
                    return True
                time.sleep(0.05)
            if _start_marker(pid) != start:
                return True
        _trace("_kill_with_escalation", "mpv did not stop within 2 s; forcing it")
        _send(pid, pidfd, signal.SIGKILL)
        return True
    finally:
        if pidfd is not None:
            os.close(pidfd)


def _send(pid: int, pidfd: Optional[int], sig: int) -> bool:
    """Send `sig` through the pidfd if there is one, else by number. False if the process is gone or not ours.

    Called by: _kill_with_escalation().
    """
    try:
        if pidfd is not None and sys.platform.startswith("linux"):   # only Linux has pidfds
            signal.pidfd_send_signal(pidfd, sig)
        else:
            os.kill(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        _trace("_send", "not allowed to signal that process; left alone")
        return False


@dataclass
class _TaggedProcess:
    """One of YOUR processes that carries our mpv tag (_MPV_TAG_ENV).

        pid      its process id
        tag      the tag's value: b"1" (kept-alive) or b"fg-<owner pid>"
        command  its command line, one item per word
        age      seconds it has been running, or None if unknown
        start    its start marker (_start_marker), or None if unknown
    """
    pid: int
    tag: bytes
    command: list[str]
    age: Optional[float]
    start: Optional[float]


def _tag_value(environment: list[bytes]) -> Optional[bytes]:
    """The value of our tag in a list of b"NAME=value" items, or None.

    Called by: _scan_proc().
    """
    prefix = f"{_MPV_TAG_ENV}=".encode()
    return next((item[len(prefix):] for item in environment if item.startswith(prefix)), None)


def _scan_proc() -> list[_TaggedProcess]:
    """Linux: your tagged processes, read from /proc. Called by: _orphan_scan()."""
    found = []
    for entry in _PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            env_bytes = (entry / "environ").read_bytes()
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        tag = _tag_value(env_bytes.split(b"\x00"))
        if tag is None:
            continue
        pid = int(entry.name)
        ticks = _proc_start_ticks(pid)
        found.append(_TaggedProcess(pid, tag, [c.decode("utf-8", "replace") for c in cmdline.split(b"\x00") if c],
                                    _proc_age_seconds(pid, ticks), None if ticks is None else float(ticks)))
    return found


def _scan_psutil() -> Optional[list[_TaggedProcess]]:
    """Without /proc (a Mac): your tagged processes, through psutil. 14.1.3_Mac.

    None when psutil is not installed (the caller says so). A process that
    ends while it is read, or whose details macOS will not give, is skipped.
    Called by: _orphan_scan().
    """
    psutil = _import_psutil()
    if psutil is None:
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
        known = isinstance(created, (int, float)) and not isinstance(created, bool)
        found.append(_TaggedProcess(proc.info["pid"], tag_text.encode("utf-8", "replace"), command,
                                    now - created if known else None, float(created) if known else None))
    return found


def _in_our_mpv_area(sock_path: Path) -> bool:
    """True if `sock_path` lies in a ytm-* folder directly inside one of _mpv_parent_dirs().

    That is where open_persistent makes mpv's private folders. Says nothing
    about who owns the folder; callers check that too.
    Called by: _remove_socket_dir(), _socket_folder_is_ours().
    """
    parent = Path(sock_path).parent
    if not parent.name.startswith("ytm-"):
        return False
    try:
        return parent.parent.resolve() in _mpv_parent_dirs()
    except (OSError, RuntimeError):
        return False


def _socket_folder_is_ours(sock: Path) -> bool:
    """True if mpv's socket `sock` is in a private folder this tool made.

    The path must be absolute and in a ytm-* folder inside _mpv_parent_dirs()
    (_in_our_mpv_area). If that folder still exists it must be a real folder
    (not a link) that you own. A folder that is already gone is accepted:
    an mpv whose folder was removed is exactly the stray player this cleanup
    is for, and the other checks (your account, our tag, the name mpv) hold.
    Called by: _reap_orphan_mpv().
    """
    if not sock.is_absolute() or not _in_our_mpv_area(sock):
        return False
    try:
        st = sock.parent.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def _remove_socket_dir(sock_path: Path) -> None:
    """Delete mpv's private ytm-* folder, after waiting for its socket to go.

    Only folders directly inside one of _mpv_parent_dirs(), named ytm-* and
    owned by us are removed.

    Called by: MpvSession.shutdown(), queue_start(), player_quit(),
    _end_private_mpv(), play_with_mpv(), _reap_orphan_mpv().
    """
    parent = Path(sock_path).parent
    if not _in_our_mpv_area(Path(sock_path)):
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


def _orphan_scan() -> list[_TaggedProcess]:
    """Your tagged processes: from /proc on Linux, through psutil on a Mac.

    An empty list means there is nothing to clean up, or (on a Mac without
    psutil) that it cannot be done; that case says so once a day.
    Called by: _reap_orphan_mpv().
    """
    if _PROC.is_dir():
        return _scan_proc()
    if not macos.IS_MAC:
        return []
    scanned = _scan_psutil()
    if scanned is None:
        _say_once_a_day("psutil", "Warning: lost mpv players cannot be cleaned up on this Mac: "
                        "the psutil library is missing. Install it in your .venv: "
                        "pip install psutil  (see requirements.in)")
        return []
    return scanned


def _reachable_live_socket() -> Optional[Path]:
    """The remembered live session's socket, if something answers on it; else None.

    Called by: _reap_orphan_mpv().
    """
    live_socket = _read_last_socket()
    if live_socket is None:
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            s.connect(str(live_socket))
    except OSError:
        return None
    return live_socket


def _may_be_stray_mpv(proc: _TaggedProcess) -> bool:
    """True when a tagged process could be one of our stray mpv players.

    A "fg-<pid>" tag counts only while that owner is gone; it is not this
    program; and the program itself is named exactly mpv (the second word
    covers mpv started through a wrapper script). Age and socket checks are
    the caller's.
    Called by: _reap_orphan_mpv().
    """
    # Not the kept-alive tag, so it must be "fg-<owner pid>": leave it alone
    # while that owner is still running.
    if proc.tag != b"1":
        owner = proc.tag[len(_MPV_TAG_FG_PREFIX):]
        if not proc.tag.startswith(_MPV_TAG_FG_PREFIX.encode()) or not owner.isdigit():
            return False
        if _pid_alive(int(owner)):
            return False
    if proc.pid == os.getpid():
        return False
    return any(os.path.basename(word) == "mpv" for word in proc.command[:2])


def _reap_orphan_mpv() -> None:
    """Stop mpv processes this tool started that nothing uses any more (Linux and Mac).

    Every mpv we start carries the environment tag YTMUSIC_CLI_KEEPALIVE:
    "1" for the kept-alive player, "fg-<pid>" for a --no-keep-alive one.
    A kept-alive mpv is spared if it is the remembered live session. A
    foreground mpv is spared while its owner process is alive. Anything
    younger than _ORPHAN_MIN_AGE (30 seconds, longer than the wait for a new
    mpv's socket), or whose age cannot be read, is spared. The
    processes are found through /proc on Linux and through psutil on a Mac
    (14.1.3_Mac); the rules that decide are the same, and are listed at the
    top of this section. On a Mac without psutil it says so, once a day.
    Called by: _prepare_run() at start and at exit, services.startup() (the window), and MpvSession.refresh().
    """
    candidates = _orphan_scan()
    if not candidates:
        return
    live_socket = _reachable_live_socket()
    for proc in candidates:
        if not _may_be_stray_mpv(proc):
            continue
        if proc.start is None or proc.age is None or proc.age < _ORPHAN_MIN_AGE:
            continue
        sock_arg = next((part.split("=", 1)[1] for part in proc.command
                         if part.startswith("--input-ipc-server=")), None)
        if sock_arg is None:
            continue
        sock = Path(sock_arg)
        if live_socket is not None and sock == live_socket:
            continue
        if not _socket_folder_is_ours(sock):
            _trace("_reap_orphan_mpv", "a tagged mpv whose folder is not one of ours; left alone")
            continue
        if _kill_with_escalation(proc.pid, proc.start):
            _trace("_reap_orphan_mpv", "stopped an mpv that nothing uses any more")
            _remove_socket_dir(sock)
