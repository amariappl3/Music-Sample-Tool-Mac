#!/usr/bin/env python3
"""13.0.0.py — starts the YouTube Music CLI.

Run it the same way as before:
    python 13.0.0.py <command> ...        (python 13.0.0.py --help)

All of the program is in the ytmusic_cli folder next to this file. Keep the
two together. To read the code, start at ytmusic_cli/__init__.py (the module
map and the full guide) or ytmusic_cli/cli.py (main()).

This file does one thing before loading that code: _check_package() makes
sure no other account could have changed it. Python runs whatever .py (or
cached .pyc) files are in that folder, so a folder another account can write
to would let that account run code as you.
"""
import os
import stat
import sys
from pathlib import Path

_PROJECT = Path(__file__).resolve().parent      # this file's folder
_PACKAGE = _PROJECT / "ytmusic_cli"             # the program's code
_GROUP_OK: dict[int, bool] = {}                 # group id -> "only you are in it" (checked once)


def _others_can_write(st: os.stat_result) -> bool:
    """True when an account other than the owner could modify the file or folder.

    The same rule as ytmusic_cli.constants._others_can_write (copied, because
    that code must not be loaded before this check): world-writable always
    counts; group-writable counts unless the group is private to you (no
    other member, nobody else's main group), as Ubuntu sets up by default.
    Called by: _check_package().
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
            private = (not any(member != me.pw_name for member in grp.getgrgid(st.st_gid).gr_mem)
                       and not any(acct.pw_gid == st.st_gid and acct.pw_uid != me.pw_uid
                                   for acct in pwd.getpwall()))
        except (ImportError, KeyError, OSError):
            private = False
        _GROUP_OK[st.st_gid] = private
    return not _GROUP_OK[st.st_gid]


def _check_package() -> None:
    """Stop with a clear message if another account could change the program's code.

    Checks the ytmusic_cli folder, every .py file in it, and its __pycache__
    folder and files: each must be a real file/folder (not a symlink), owned
    by you or root, and not writable by any other account.
    Called by: the start of this file, before anything is imported from ytmusic_cli.
    """
    me = os.getuid()
    if not _PACKAGE.is_dir():
        sys.exit(f"The program's code folder is missing: {_PACKAGE}\n"
                 "Keep the ytmusic_cli folder next to 13.0.0.py.")
    targets = [_PACKAGE]
    try:
        targets += sorted(_PACKAGE.glob("*.py"))
        cache = _PACKAGE / "__pycache__"
        if cache.exists():
            targets += [cache, *sorted(cache.iterdir())]
        for path in targets:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                problem, fix = "is a symlink", "replace it with the real file from the 13.0.0 download"
            elif st.st_uid not in (0, me):
                problem = f"is owned by another account (uid {st.st_uid})"
                fix = "replace it with your own copy from the 13.0.0 download"
            elif _others_can_write(st):
                problem, fix = "can be changed by another account", f"chmod go-w '{path}'"
            else:
                continue
            sys.exit(f"Refusing to start: {path} {problem}.\nFix: {fix}  "
                     "(a __pycache__ file can simply be deleted; Python rebuilds it).")
    except OSError as exc:
        sys.exit(f"Refusing to start: cannot check {_PACKAGE}: {exc.strerror or exc}")
    if len(targets) < 2:
        sys.exit(f"The program's code folder is empty: {_PACKAGE}\n"
                 "Copy the whole ytmusic_cli folder from the 13.0.0 download.")


if __name__ == "__main__":
    _check_package()
    if str(_PROJECT) not in sys.path:           # `python -I` leaves this folder off the path
        sys.path.insert(0, str(_PROJECT))
    from ytmusic_cli.cli import main
    sys.exit(main())
