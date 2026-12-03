#!/usr/bin/env python3
"""15.1.1_Mac.py — starts the YouTube Music CLI.

Before anything is imported it (1) takes its own folder off the import path, so a file planted
beside it cannot stand in for a standard module, (2) refuses to start if another account could
change the project folder, the program's code or the libraries, and only then (3) adds its folder
back at the END of the path and hands over to ytmusic_cli.cli.main(). The launcher starts
Python with -S, so the libraries' own start-up files (.pth, sitecustomize) are checked in step 2 and only
then run (site.main()).

Overview: Beginner Guide, chapter "15.1.1_Mac.py".
"""
import os
import sys

# FIRST, before any other import: Python puts this file's own folder at the front of the search path, so a
# file named like a standard module (pathlib.py, say) planted beside this one would be run by the next import.
# The folder is removed here and added again, at the END, once it has been checked (bottom of this file).
_HERE = os.path.dirname(os.path.realpath(__file__))
sys.path[:] = [entry for entry in sys.path if os.path.realpath(entry or os.getcwd()) != _HERE]

import stat  # noqa: E402
from pathlib import Path  # noqa: E402

_PROJECT = Path(__file__).resolve().parent
_PACKAGE = _PROJECT / "ytmusic_cli"
_GUI_PACKAGE = _PROJECT / "ytmusic_gui"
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
    Called by: _check_folder(), _check_library_folder(), _check_package().
    """
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return "is a symlink"
    if st.st_uid not in (0, me):
        return f"is owned by another account (uid {st.st_uid})"
    if _others_can_write(st):
        return "can be changed by another account"
    return ""


def _startup_files(folder: Path) -> list[Path]:
    """The files in a library folder that Python itself runs when it starts.

    Every .pth file (a line starting with "import" in one is executed) and
    sitecustomize / usercustomize, whatever their file type.
    Called by: _check_library_folder().
    """
    found = list(folder.glob("*.pth"))
    for stem in ("sitecustomize", "usercustomize"):
        found += folder.glob(stem + "*")
    return sorted(found)


def _check_library_folder(entry: str, me: int) -> Path | None:
    """Refuse if `entry` is a library folder (site-packages) that others could change.

    The folder and its start-up files (_startup_files) must each be as safe
    as this code. Returns the folder checked, or None for anything that is
    not an existing site-packages / dist-packages folder.
    Called by: _check_libraries(), _check_site_before_start().
    """
    folder = Path(entry) if entry else None
    if folder is None or folder.name not in ("site-packages", "dist-packages") or not folder.is_dir():
        return None
    if folder.is_symlink():
        # A folder reached through a link (Debian: site-packages -> dist-packages)
        # is as safe as the folder holding the link plus the folder it points to.
        why = _problem(folder.parent, me)
        if why:
            _refuse(folder.parent, why, library="a library folder")
        folder = folder.resolve()
    for path in (folder, *_startup_files(folder)):
        why = _problem(path, me)
        if why:
            _refuse(path, why, library="a library folder")
    return folder


def _check_libraries() -> None:
    """Stop if another account could change your library folders or their start-up files.

    Covers every site-packages folder on the search path. When Python was
    started with -S (the launcher does), _check_site_before_start() has
    already done this BEFORE any of them ran; this is the second look, and
    the only one when the entry file is started some other way.
    The libraries' own files are checked right before each is first loaded
    (ytmusic_cli/constants.py, _check_libraries_for), so commands that never
    load yt-dlp do not pay for checking its 2,000 files.
    Called by: the start of this file.
    """
    me = os.getuid()
    for entry in dict.fromkeys(sys.path):
        _check_library_folder(entry, me)


def _check_site_before_start() -> None:
    """With -S: check the library folders, THEN let Python run their .pth and sitecustomize files.

    The launcher starts Python with -I -S: no site-packages on the search path and
    no start-up file run yet. Here the folders Python would add (and, if the
    environment says so, the system's) and their start-up files are checked, and
    only then does site.main() add them and run those files. Without -S the files
    had already run by the time any check could happen.
    Called by: the start of this file.
    """
    if not sys.flags.no_site:
        return                                    # the start-up files already ran; nothing to check first
    import site
    # Where the environment is: the folder holding pyvenv.cfg, next to the python program or one up (Python's own
    # rule). Python 3.14 has set sys.prefix to it by now; older Pythons only do so inside site.main().
    exe = Path(sys.executable)
    config = next((c for c in (exe.parent / "pyvenv.cfg", exe.parent.parent / "pyvenv.cfg") if c.is_file()), None)
    prefixes = [str(config.parent)] if config else [sys.prefix, sys.exec_prefix]
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines() if config else []
    except OSError as exc:
        sys.exit(f"Refusing to start: cannot read {config}: {exc.strerror or exc}")
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip().lower() == "include-system-site-packages" and value.strip().lower() == "true":
            prefixes += [sys.base_prefix, sys.base_exec_prefix]
    folders = site.getsitepackages(list(dict.fromkeys(prefixes)))
    if not sys.flags.no_user_site:
        folders.append(site.getusersitepackages())
    me = os.getuid()
    for entry in dict.fromkeys(folders):
        _check_library_folder(entry, me)
    site.main()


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
        targets = [package, *sources]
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
    command could import it. The project folder itself is checked first (not
    its contents): someone who can write to it could add files anywhere in it.
    Called by: the start of this file, before anything is imported from either folder.
    """
    try:
        problem = _problem(_PROJECT, os.getuid())
    except OSError as exc:
        sys.exit(f"Refusing to start: cannot check {_PROJECT}: {exc.strerror or exc}")
    if problem:
        _refuse(_PROJECT, problem)
    if not _PACKAGE.is_dir():
        sys.exit(f"The program's code folder is missing: {_PACKAGE}\n"
                 "Keep the ytmusic_cli folder next to 15.1.1_Mac.py.")
    if _check_folder(_PACKAGE) == 0:
        sys.exit(f"The program's code folder is empty: {_PACKAGE}\n"
                 "Copy the whole ytmusic_cli folder from the 15.1.1 download.")
    if _GUI_PACKAGE.exists() or _GUI_PACKAGE.is_symlink():
        _check_folder(_GUI_PACKAGE)


if __name__ == "__main__":
    _check_package()
    _check_site_before_start()
    _check_libraries()
    if str(_PROJECT) not in sys.path:
        sys.path.append(str(_PROJECT))
    from ytmusic_cli.cli import main
    sys.exit(main())
