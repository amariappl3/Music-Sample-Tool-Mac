"""ytmusic_cli/commands_gdrive.py: the `gdrive` command (gdrive_auth.py does the work).

Overview: Beginner Guide, chapter "ytmusic_cli/gdrive_auth.py".

    gdrive status      who is signed in, the permission, when the sign-in lapses (the default; no network)
    gdrive login       sign in with your browser (permission: drive.file only)
    gdrive logout      revoke the token at Google, then delete it here (asks first; --yes skips)
    gdrive folder [NAME|--clear]   show, set or forget the default Drive folder for uploads
    gdrive upload PATH...   upload audio files (or a folder) to your Drive; the background downloader does it
        --convert-to FORMAT [--quality Q] [--keep | --replace]   convert first; --replace moves the local
                            ORIGINAL to the Trash once Drive's copy is verified (--keep, the default, keeps it)
        --replace-remote    move an earlier upload of the same name to Drive's trash once the new one is verified

Exit codes: 0 done (status always 0 unless it could not read the keyring); 1 an error, printed in plain
words. With --json one JSON object is printed and nothing else goes to stdout. Never any token.
`gdrive upload` checks every file first (gdrive_files.py), asks before sending (--yes skips), then hands the
job to the background downloader's upload thread; --wait follows it to the end. Convert-then-upload and
replace arrive in a later milestone (staging doc, sections 5 and 6).
"""

import argparse
import sys
import time
from pathlib import Path
from typing import Any, Optional

from .constants import GDRIVE_DEFAULT_FOLDER, PROG, YTMusicWrapperError
from .downloader_client import _dl_request, _load_reports
from .gdrive_files import Collected, collect_files, describe_refused
from .hardening import _clamp_text, _safe_terminal_text
from .storage import library_root_from_arg
from .ui import get_ui
from . import gdrive_auth


def _when(epoch: float) -> str:
    """A local date and time for the status lines. Called by: _gdrive_status_lines()."""
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(epoch))


def _gdrive_status_lines(info: gdrive_auth.SignInInfo) -> list[str]:
    """The lines `gdrive status` prints (the window's Logins tab shows the same text).

    Called by: _gdrive_status(), services.gdrive_status(), _gdrive_login(), services.gdrive_login().
    """
    if not info.signed_in:
        return ["Google Drive: not signed in.", f"Sign in with: {PROG} gdrive login"]
    lines = [f"Google Drive: signed in as {_safe_terminal_text(info.email) or '(account e-mail not available)'}",
             "Permission: drive.file (only files this tool creates; nothing else in your Drive)"]
    if info.expires_at is None:
        lines.append("Sign-in lapses: Google did not report a date.")
    elif info.expired:
        lines.append(f"Sign-in lapsed on {_when(info.expires_at)}. Sign in again with: "
                     f"{PROG} gdrive login")
    else:
        days = max(0, int((info.expires_at - gdrive_auth._now()) // 86400))
        lines.append(f"Sign-in lapses: {_when(info.expires_at)} (in about {days} day{'s' if days != 1 else ''})")
    return lines


def _info_dict(info: gdrive_auth.SignInInfo) -> dict[str, object]:
    """The JSON form of SignInInfo. Called by: _gdrive_login(), _gdrive_status()."""
    return {"signed_in": info.signed_in, "email": info.email, "scope": info.scope,
            "expires_at": info.expires_at, "expired": info.expired}


def _gdrive_status(args: argparse.Namespace, use_json: bool) -> int:
    """`gdrive status`. Called by: _cmd_gdrive()."""
    info = gdrive_auth.status()
    if use_json:
        from .commands_player import _print_json
        _print_json(_info_dict(info))
    else:
        print("\n".join(_gdrive_status_lines(info)))
    return 0


def _gdrive_login(args: argparse.Namespace, use_json: bool) -> int:
    """`gdrive login`: browser sign-in; prints the account and permission (never the token).

    With --json the progress lines go to stderr so stdout stays one JSON object.
    Called by: _cmd_gdrive().
    """
    def say(text: str) -> None:
        """Show a progress line (stderr with --json). Called by: gdrive_auth.login()."""
        if use_json:
            print(text, file=sys.stderr)
        else:
            get_ui().say(text)

    info = gdrive_auth.login(say=say)
    if use_json:
        from .commands_player import _print_json
        _print_json(_info_dict(info))
    else:
        print("\n".join(["Signed in.", *_gdrive_status_lines(info)]))
    return 0


def _gdrive_logout(args: argparse.Namespace, use_json: bool) -> int:
    """`gdrive logout`: ask (unless --yes), then revoke and delete. Called by: _cmd_gdrive()."""
    if not args.yes:
        if use_json or not sys.stdin.isatty():
            raise YTMusicWrapperError("There is no terminal to ask on; add --yes to sign out.")
        try:
            answer = get_ui().ask_line("Sign out of Google Drive and revoke this tool's access? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled; still signed in.")
            return 0
    result = gdrive_auth.logout()
    if use_json:
        from .commands_player import _print_json
        _print_json({"was_signed_in": result.was_signed_in, "revoked": result.revoked, "note": result.note})
    else:
        print(("Signed out. " if result.was_signed_in else "") + result.note)
    return 0


def _mebibytes(size: int) -> str:
    """A size for people: "12.3 MiB" or "1.4 GiB". Called by: _upload_summary()."""
    return f"{size / 1024 ** 3:.2f} GiB" if size >= 1024 ** 3 else f"{size / 1024 ** 2:.1f} MiB"


def _upload_summary(found: Collected, folder: Optional[str], extra: Optional[list[str]] = None) -> list[str]:
    """What is about to be sent: counts, size, destination, and every refusal with its reason.

    Called by: _gdrive_upload(), services.gdrive_upload(), services.gdrive_upload_preview().
    """
    lines = [f"{len(found.files)} file(s), {_mebibytes(found.total_bytes)}, to the Drive folder "
             f"'{_safe_terminal_text(folder or GDRIVE_DEFAULT_FOLDER)}' (created if it is missing)."]
    lines.extend(extra or [])
    if found.skipped_hidden or found.skipped_other:
        lines.append(f"  passed over in folders: {found.skipped_hidden} hidden, {found.skipped_other} not audio")
    return lines + describe_refused(found.refused)


def _mode_lines(args: argparse.Namespace) -> list[str]:
    """Plain sentences for the options that change what happens to your files, shown before you say yes.

    Called by: _gdrive_upload(), services.gdrive_upload(), services.gdrive_upload_preview().
    """
    lines = []
    if getattr(args, "convert_to", None):
        lines.append(f"  Each file is converted to {args.convert_to} first (the converted file stays beside the original) "
                     "and the converted file is uploaded.")
        lines.append("  The ORIGINAL files will be moved to your Trash once Drive's copy is verified."
                     if getattr(args, "replace", False) else "  The original files are kept.")
    if getattr(args, "replace_remote", False):
        lines.append("  An earlier upload of the same name in that Drive folder will be moved to Drive's trash once the new "
                     "one is verified (never deleted).")
    return lines


def _prepare_upload(args: argparse.Namespace, root: Path) -> Collected:
    """Check the sign-in and every file named; the files that may go. Raises when nothing may, or a cap is hit.

    Called by: _gdrive_upload(), services.gdrive_upload(), services.gdrive_upload_preview().
    """
    info = gdrive_auth.status()
    if not info.signed_in or info.expired:
        raise YTMusicWrapperError(f"You are not signed in to Google Drive (or the sign-in lapsed). Run:  {PROG} gdrive login")
    if not args.remote_folder:
        args.remote_folder = gdrive_auth.default_folder()          # the saved default, else None (the built-in name)
    convert_to = getattr(args, "convert_to", None)
    if convert_to is not None:
        from .convert import convert_options
        convert_options(convert_to, getattr(args, "quality", None))    # a sentence for a format/quality that cannot be made
    elif getattr(args, "replace", False) or getattr(args, "keep", False) or getattr(args, "quality", None):
        raise YTMusicWrapperError("--keep, --replace and --quality only make sense with --convert-to.")
    found = collect_files(list(args.paths), recursive=bool(args.recursive), library_root=root,
                          allow_outside=bool(args.allow_outside_library), source=convert_to is not None)
    if not found.files:
        raise YTMusicWrapperError("Nothing can be uploaded:\n" + "\n".join(describe_refused(found.refused) or ["  no audio files found"]))
    return found


def _send_upload(args: argparse.Namespace, root: Path) -> dict[str, Any]:
    """Hand the job to the background downloader (starting it if needed); return its reply.

    The downloader checks every file again itself. Raises YTMusicWrapperError when it cannot start or refuses.
    Called by: _gdrive_upload(), services.gdrive_upload().
    """
    reply = _dl_request({"op": "upload", "paths": [str(p) for p in args.paths], "recursive": bool(args.recursive),
                         "folder": args.remote_folder, "library_root": str(root),
                         "allow_outside": bool(args.allow_outside_library),
                         "convert_to": getattr(args, "convert_to", None), "quality": getattr(args, "quality", None),
                         "replace_local": bool(getattr(args, "replace", False)),
                         "replace_remote": bool(getattr(args, "replace_remote", False))}, start=True)
    if reply is None:
        raise YTMusicWrapperError("The background downloader could not be started, so nothing was uploaded.")
    if not reply.get("ok"):
        if reply.get("error") == "unknown request":
            raise YTMusicWrapperError(f"The background downloader that is running is from an older version and cannot "
                                      f"upload. Stop it ({PROG} download --stop) and try again; a new one starts by itself.")
        why = "; ".join(f"{_clamp_text(str(r.get('name')), 60)}: {_clamp_text(str(r.get('why')), 120)}"
                        for r in (reply.get("refused") or [])[:5] if isinstance(r, dict))
        raise YTMusicWrapperError(f"The upload was refused: {_clamp_text(str(reply.get('error')), 200)}"
                                  + (f" ({why})" if why else ""))
    return reply


def _follow_upload(job: int, use_json: bool) -> dict[str, Any]:
    """--wait: poll the downloader until job `job` is no longer running; return its saved report (or {}).

    Ctrl-C stops the waiting only; the upload carries on in the background.
    Called by: _gdrive_upload().
    """
    last = ""
    try:
        while True:
            status = _dl_request({"op": "status"}, start=False)
            rows = [j for j in (status or {}).get("jobs") or [] if isinstance(j, dict) and j.get("id") == job]
            if status is None or not rows:
                break
            up = status.get("uploads") or {}
            line = (f"  {rows[0].get('done')} of {rows[0].get('total')} files finished"
                    + (f"; sending \"{_clamp_text(str(up.get('running')), 60)}\" ({up.get('percent')}%)" if up.get("running") else ""))
            if line != last and not use_json:
                print(line)
                last = line
            time.sleep(1.0)
    except KeyboardInterrupt:
        print(f"Still uploading in the background. Follow it with: {PROG} download --status", file=sys.stderr)
        return {}
    return next((r for r in _load_reports() if r.get("job") == job), {})


def _gdrive_upload(args: argparse.Namespace, use_json: bool) -> int:
    """`gdrive upload PATH...`: check, confirm, queue (and with --wait follow) an upload to Drive.

    Called by: _cmd_gdrive().
    """
    root = library_root_from_arg(getattr(args, "outdir", None))
    found = _prepare_upload(args, root)
    if not use_json:
        print("\n".join(_upload_summary(found, args.remote_folder, _mode_lines(args))))
    if not args.yes:
        if use_json or not sys.stdin.isatty():
            raise YTMusicWrapperError("There is no terminal to ask on; add --yes to upload.")
        try:
            answer = get_ui().ask_line("Upload these files to your Google Drive? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled; nothing was uploaded.")
            return 0
    reply = _send_upload(args, root)
    report = _follow_upload(int(reply["job"]), use_json) if args.wait else {}
    if use_json:
        from .commands_player import _print_json
        _print_json({"queued": reply, "report": report})
        return 0
    print(f"Queued as job {reply['job']}: {reply['files']} file(s). Follow it with: {PROG} download --status")
    if args.wait and report:
        print(f"Finished: {report.get('ok', 0)} of {report.get('tracks', 0)} uploaded.")
        for failure in report.get("failed") or []:
            print(f"  not uploaded: {_clamp_text(str(failure.get('title')), 80)}: {_clamp_text(str(failure.get('error')), 200)}")
        waiting = report.get("parked", 0)
        if isinstance(waiting, int) and waiting > 0:
            print(f"  {waiting} file(s) failed for a reason that may pass and wait for your answer "
                  f"(retry or skip): {PROG} download --status")
        return 1 if report.get("failed") or (isinstance(waiting, int) and waiting > 0) else 0
    return 0


def _gdrive_folder(args: argparse.Namespace, use_json: bool) -> int:
    """`gdrive folder [NAME | --clear]`: show, set or forget the default Drive folder for uploads.

    Called by: _cmd_gdrive().
    """
    if getattr(args, "clear", False):
        gdrive_auth.set_default_folder(None)
    elif getattr(args, "name", None):
        gdrive_auth.set_default_folder(args.name)
    current = gdrive_auth.default_folder()
    if use_json:
        from .commands_player import _print_json
        _print_json({"folder": current, "built_in": GDRIVE_DEFAULT_FOLDER})
    else:
        print(f"Uploads go to the Drive folder '{_safe_terminal_text(current or GDRIVE_DEFAULT_FOLDER)}'"
              + ("" if current else " (the built-in name; change it with: " + f"{PROG} gdrive folder NAME)"))
    return 0


def _cmd_gdrive(args: argparse.Namespace, use_json: bool) -> int:
    """Run `gdrive` and its action (status when none is given).

    Called by: _run_module_command().
    """
    actions = {"status": _gdrive_status, "login": _gdrive_login, "logout": _gdrive_logout, "upload": _gdrive_upload,
               "folder": _gdrive_folder}
    return actions[getattr(args, "gdrive_cmd", None) or "status"](args, use_json)
