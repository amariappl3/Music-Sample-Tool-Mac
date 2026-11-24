#!/usr/bin/env python3
"""14.4.0.py — starts the YouTube Music CLI.

For the packaged tool, start commands through its launcher:
    ./ytmusic <command> ...
    ./ytmusic gui

Developers can run this file directly after installing the pinned
dependencies in a trusted Python environment:
    python 14.4.0.py <command> ...

All of the program is in the ytmusic_cli folder next to this file. Keep the
two together. To read the code, start at ytmusic_cli/__init__.py (the module
map and the full guide) or ytmusic_cli/cli.py (main()).

The window code is in the ytmusic_gui folder, also next to this file. The
package launcher supplies its pinned PySide6 dependency.

This file does one thing before loading that code: it makes sure no other
account could have changed it. Python runs whatever .py (or cached .pyc)
files it finds, so a folder another account can write to would let that
account run code as you. Checked: the ytmusic_cli folder and, when it is
there, the ytmusic_gui folder (_check_package), and your library folders'
.pth files (_check_libraries); the libraries themselves are checked by the
package right before it loads each one.
"""
import os
import stat
import sys
from pathlib import Path

_PROJECT = Path(__file__).resolve().parent      # this file's folder
_PACKAGE = _PROJECT / "ytmusic_cli"             # the program's code
_GUI_PACKAGE = _PROJECT / "ytmusic_gui"         # the window's code (optional)
_GROUP_OK: dict[int, bool] = {}                 # group id -> "only you are in it" (checked once)
def _others_can_write(st: os.stat_result) -> bool:
    """True when an account other than the owner could modify the file or folder.

    The same rule as ytmusic_cli.constants._others_can_write (copied, because
    that code must not be loaded before this check): world-writable always
    counts; group-writable counts unless the group is private to you (no
    other member, nobody else's main group), as Ubuntu sets up by default.
    Called by: _problem().
    """
    if st.st_mode & 0o002:
        return True
    if not st.st_mode & 0o020:
        return False
    if st.st_gid not in _GROUP_OK:
        try:
            import grp
            import pwd
            me = pwd.getpwuid(os.getuid())
            private = (not any(member not in (me.pw_name, "root") for member in grp.getgrgid(st.st_gid).gr_mem)
                       and not any(acct.pw_gid == st.st_gid and acct.pw_uid not in (me.pw_uid, 0)
                                   for acct in pwd.getpwall()))
        except (ImportError, KeyError, OSError):
            private = False
        _GROUP_OK[st.st_gid] = private
    return not _GROUP_OK[st.st_gid]


def _problem(path: Path, me: int) -> str:
    """Why `path` could be changed by another account, or "" if it is safe.

    Safe: a real file or folder (not a symlink), owned by you or root, and
    not writable by any other account (_others_can_write).
    Called by: _check_package(), _check_libraries().
    """
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return "is a symlink"
    if st.st_uid not in (0, me):
        return f"is owned by another account (uid {st.st_uid})"
    if _others_can_write(st):
        return "can be changed by another account"
    return ""


def _check_libraries() -> None:
    """Stop if another account could change your library folders or their .pth files.

    Python runs every .pth file in a site-packages folder when it starts, so
    those folders (your .venv's, for example) must be as safe as this code.
    The libraries' own files are checked right before each is first loaded
    (ytmusic_cli/constants.py, _check_libraries_for), so commands that never
    load yt-dlp do not pay for checking its 2,000 files.
    Called by: the start of this file.
    """
    me = os.getuid()
    for entry in dict.fromkeys(sys.path):
        folder = Path(entry) if entry else None
        if folder is None or folder.name not in ("site-packages", "dist-packages") or not folder.is_dir():
            continue
        if folder.is_symlink():
            # A folder reached through a link (Debian: site-packages -> dist-packages)
            # is as safe as the folder holding the link plus the folder it points to.
            why = _problem(folder.parent, me)
            if why:
                _refuse(folder.parent, why, library="a library folder")
            folder = folder.resolve()
        for path in (folder, *sorted(folder.glob("*.pth"))):
            why = _problem(path, me)
            if why:
                _refuse(path, why, library="a library folder")


def _refuse(path: Path, problem: str, library: str = "") -> None:
    """Stop the program with what is wrong and how to fix it. Called by: the checks above."""
    if problem == "is a symlink":
        fix = "replace it with the real file (for a library: reinstall it with pip)"
    elif problem.startswith("is owned by another account"):
        fix = "replace it with your own copy (for a library: reinstall it with pip)"
    else:
        fix = f"chmod -R go-w '{path}'"
    where = f" (part of {library})" if library else ""
    sys.exit(f"Refusing to start: {path}{where} {problem}.\nFix: {fix}  "
             "(a __pycache__ file can simply be deleted; Python rebuilds it).")


def _check_folder(package: Path) -> int:
    """Refuse if another account could change `package`; return how many .py files it has.

    Checks the folder, every .py file in it, and its __pycache__ folder and
    files: each must be a real file/folder (not a symlink), owned by you or
    root, and not writable by any other account.
    Called by: _check_package().
    """
    me = os.getuid()
    try:
        sources = sorted(package.glob("*.py"))
        targets = [package, *sources]           # the folder itself is checked first
        cache = package / "__pycache__"
        if cache.exists():
            targets += [cache, *sorted(cache.iterdir())]
        for path in targets:
            problem = _problem(path, me)
            if problem:
                _refuse(path, problem)
    except OSError as exc:
        sys.exit(f"Refusing to start: cannot check {package}: {exc.strerror or exc}")
    return len(sources)


def _check_package() -> None:
    """Stop with a clear message if another account could change the program's code.

    ytmusic_cli must be there; ytmusic_gui (the window) is checked whenever
    it is there, even for commands that never open the window, because any
    command could import it.
    Called by: the start of this file, before anything is imported from either folder.
    """
    if not _PACKAGE.is_dir():
        sys.exit(f"The program's code folder is missing: {_PACKAGE}\n"
                 "Keep the ytmusic_cli folder next to 14.4.0.py.")
    if _check_folder(_PACKAGE) == 0:
        sys.exit(f"The program's code folder is empty: {_PACKAGE}\n"
                 "Copy the whole ytmusic_cli folder from the 14.4.0 download.")
    if _GUI_PACKAGE.exists() or _GUI_PACKAGE.is_symlink():
        _check_folder(_GUI_PACKAGE)


if __name__ == "__main__":
    _check_package()
    _check_libraries()
    if str(_PROJECT) not in sys.path:           # `python -I` leaves this folder off the path
        sys.path.insert(0, str(_PROJECT))
    from ytmusic_cli.cli import main
    sys.exit(main())
