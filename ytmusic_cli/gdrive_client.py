"""ytmusic_cli/gdrive_client.py: the Google Drive calls an upload needs (staging doc, sections 6 U4-U5 and 9).

Overview: Beginner Guide, chapter "ytmusic_cli/gdrive_client.py".

    DriveClient.ensure_folder()   find or make the destination folder (by name, or by a folder ID)
    DriveClient.unique_name()     "song.mp3", or "song (2).mp3" when that name is already there
    DriveClient.upload()          a resumable upload in 8 MiB parts, verified by size and MD5
    DriveClient.trash()           move a file the tool made to Drive's trash (never a permanent delete)

All network traffic goes through gdrive_auth.google_call (Google hosts only, HTTPS, no redirects, timeouts,
a size cap). What this file adds:

    * queries are built from fixed templates; every name is escaped (\\ then '), control characters are
      refused, folder IDs must match a strict pattern, every query says trashed=false and names its parent,
      and results are limited to one page of at most 100;
    * retries: 429, rate-limit 403 and 5xx wait 2, 4, 8, 16, 32 s plus jitter (at most 64 s; a Retry-After is
      honoured up to 5 minutes); out-of-space and quota errors are never retried and say so in plain words;
      a 401 renews the token once, a second one means "sign in again";
    * every wait wakes at once when `stop` is set (REVIEW item 6), by raising Stopped;
    * the resumable-session address Google returns is checked like any other (Google host only), kept in
      memory only, registered as a secret so no message can show it, and never written anywhere;
    * the upload is verified: Drive's size and md5Checksum must equal the local file's, which was read in
      the same pass; a mismatch, or a file that changed while it was read, moves the new copy to Drive's
      trash and fails the file (both facts are in the message).
"""

import hashlib
import random
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlsplit

from . import gdrive_auth
from .constants import (
    GDRIVE_BACKOFF, GDRIVE_BACKOFF_MAX, GDRIVE_CHUNK, GDRIVE_DEFAULT_FOLDER, GDRIVE_FILES_URL, GDRIVE_FOLDER_ID_RE,
    GDRIVE_MIME, GDRIVE_NAME_MAX_BYTES, GDRIVE_RETRIES, GDRIVE_RETRY_AFTER_MAX, GDRIVE_SAME_NAME_TRIES,
    GDRIVE_UPLOAD_URL, PROG, YTMusicWrapperError,
)
from .gdrive_files import OpenedFile
from .hardening import _clamp_text, _strip_control, _trace, register_secret

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}\Z")           # an ID that may go into a query
_FOLDER_MIME = "application/vnd.google-apps.folder"
_NEVER_RETRY = {"quotaExceeded": "Your Google account has used its Drive quota",
                "storageQuotaExceeded": "Your Google Drive is full",
                "dailyLimitExceeded": "The daily Drive limit was reached",
                "forbidden": "Google does not allow this",
                "insufficientFilePermissions": "Google does not allow this file to be changed",
                "appNotAuthorizedToFile": "this tool is not allowed to use that file or folder"}
_RATE_REASONS = {"userRateLimitExceeded", "rateLimitExceeded", "backendError"}
_TOKEN_REUSE = 60.0          # seconds one access token is reused before the keyring is asked again


class Stopped(Exception):
    """The downloader is stopping: the upload is abandoned (the local file is untouched)."""


class DriveError(YTMusicWrapperError):
    """A Drive call failed. `stage` says which step, `where` the chain of functions, for the failure log."""

    def __init__(self, message: str, stage: str = "", where: str = "", fatal: bool = False) -> None:
        """Keep the sentence, the stage and the call chain. `fatal` means every later file of the job would fail
        the same way (quota, sign-in), so the job stops instead of trying them all.

        Called by: every raise in this module.
        """
        super().__init__(message)
        self.stage, self.where, self.fatal = stage, where, fatal


@dataclass(frozen=True)
class Uploaded:
    """A file now in Drive: its ID, the name it got, its size, and Drive's MD5 (equal to the local one)."""
    file_id: str
    name: str
    size: int
    md5: str


# ============================================================================
# 1. Queries and names (pure; tested without any network)
# ============================================================================

def escape_name(name: str) -> str:
    """`name` ready to sit inside '...' in a Drive query: \\ becomes \\\\, then ' becomes \\'.

    Raises DriveError for an empty name, a control character, or a name over 255 bytes.
    Called by: DriveClient.find_folder(), DriveClient.create_folder(), DriveClient.find_ids().
    """
    if not name or _strip_control(name) != name:
        raise DriveError("That name has characters Drive queries do not accept.", "query", "escape_name")
    if len(name.encode("utf-8", "replace")) > GDRIVE_NAME_MAX_BYTES:
        raise DriveError("That name is too long for Drive.", "query", "escape_name")
    return name.replace("\\", "\\\\").replace("'", "\\'")


def checked_id(value: str) -> str:
    """`value` if it is a Drive ID that may go into a query (or "root"); else DriveError.

    Called by: DriveClient.ensure_folder(), DriveClient.find_ids(), DriveClient.upload(), DriveClient.trash().
    """
    if value != "root" and not _ID_RE.match(value):
        raise DriveError("That is not a valid Drive folder ID.", "query", "checked_id")
    return value


def numbered_name(name: str, number: int) -> str:
    """"song.mp3" -> "song (2).mp3" (the number goes before the last extension).

    Called by: DriveClient.unique_name().
    """
    dot = name.rfind(".")
    stem, ext = (name, "") if dot <= 0 else (name[:dot], name[dot:])
    return f"{stem} ({number}){ext}"


def _reason(body: dict[str, Any]) -> str:
    """Google's short reason for an error answer ("quotaExceeded", "rateLimitExceeded" ...), or "".

    Called by: DriveClient._api().
    """
    error = body.get("error")
    if isinstance(error, dict):
        errors = error.get("errors")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get("reason") or "")
        return str(error.get("status") or "")
    return str(error or "")


# ============================================================================
# 2. The client
# ============================================================================

class DriveClient:
    """Drive calls for one upload thread. One instance per thread (it keeps a token for a minute).

        stop    set when the downloader stops: every wait ends and Stopped is raised
        sleep   what waits (the tests replace it); default is stop.wait(seconds)
    Made by: gdrive_queue.UploadQueue._run(). Used by: gdrive_queue.UploadQueue._upload_one().
    """

    def __init__(self, stop: threading.Event, *, token: Optional[Callable[..., str]] = None,
                 sleep: Optional[Callable[[float], None]] = None,
                 jitter: Callable[[], float] = random.random) -> None:
        """Keep the stop flag and the token source. Called by: gdrive_queue.UploadQueue._run()."""
        self.stop = stop
        self._token_source = token or gdrive_auth.access_token
        self._sleep = sleep
        self._jitter = jitter
        self._token: Optional[str] = None
        self._token_at = 0.0

    # ---- plumbing -----------------------------------------------------------------

    def _wait(self, seconds: float) -> None:
        """Wait up to `seconds`, or raise Stopped at once when the downloader stops.

        Called by: _api().
        """
        if self.stop.is_set():
            raise Stopped()
        if self._sleep is not None:
            self._sleep(seconds)
            if self.stop.is_set():
                raise Stopped()
        elif self.stop.wait(seconds):
            raise Stopped()

    def _bearer(self, force: bool = False) -> str:
        """The access token (the keyring is asked at most once a minute unless `force`).

        Called by: _api().
        """
        if force or self._token is None or time.monotonic() - self._token_at > _TOKEN_REUSE:
            self._token = self._token_source(force=force) if force else self._token_source()
            self._token_at = time.monotonic()
        return self._token

    def _delay(self, attempt: int, retry_after: str) -> float:
        """How long to wait before try number `attempt`: 2, 4, 8 ... plus jitter, at most 64 s; honours Retry-After.

        Called by: _api().
        """
        delay = min(GDRIVE_BACKOFF_MAX, GDRIVE_BACKOFF * 2 ** (attempt - 1)) + self._jitter()
        try:
            delay = max(delay, min(float(retry_after), GDRIVE_RETRY_AFTER_MAX))
        except ValueError:
            pass
        return min(delay, max(GDRIVE_RETRY_AFTER_MAX, GDRIVE_BACKOFF_MAX))

    def _api(self, method: str, url: str, *, stage: str, params: Optional[dict[str, str]] = None,
             json_body: Optional[dict[str, Any]] = None, headers: Optional[dict[str, str]] = None,
             content: Optional[bytes] = None, allow_incomplete: bool = False,
             auth: bool = True) -> gdrive_auth.GoogleAnswer:
        """One Drive call with the retry rules; returns the answer or raises DriveError / Stopped.

        `auth=False` is for the upload session address, which carries its own key (no token is sent).
        Called by: DriveClient.ensure_folder(), DriveClient._list(), DriveClient.create_folder(), DriveClient.upload(),
        DriveClient._verify(), DriveClient.trash().
        """
        attempt, renewed = 0, False
        while True:
            if self.stop.is_set():
                raise Stopped()
            try:
                bearer = self._bearer() if auth else None
                answer = gdrive_auth.google_call(method, url, params=params, json_body=json_body, headers=headers,
                                                 content=content, bearer=bearer, allow_incomplete=allow_incomplete)
            except gdrive_auth.GoogleUnreachable as exc:
                answer, failure = None, str(exc)
            except YTMusicWrapperError as exc:
                if isinstance(exc, DriveError):
                    raise
                raise DriveError(str(exc), stage, "_api: unexpected answer") from None
            else:
                failure = ""
            if answer is not None:
                status = answer.status
                if status < 300 or (allow_incomplete and status == 308):
                    return answer
                if status == 401 and auth:
                    if renewed:
                        raise DriveError(f"Google no longer accepts the sign-in. Sign in again with:  {PROG} gdrive login",
                                         stage, "_api", fatal=True)
                    renewed = True
                    self._token = None
                    self._bearer(force=True)
                    continue
                reason = _reason(answer.body)
                if reason in _NEVER_RETRY:
                    raise DriveError(f"{_NEVER_RETRY[reason]} ({reason}); this is not retried.", stage, f"_api: HTTP {status} {reason}",
                                     fatal=reason != "backendError")
                transient = status == 429 or status >= 500 or (status == 403 and reason in _RATE_REASONS)
                if not transient:
                    raise DriveError(f"Drive refused the request (HTTP {status}"
                                     f"{': ' + _clamp_text(reason, 60) if reason else ''}).", stage, f"_api: HTTP {status} {reason}")
                failure = f"Drive was busy or unavailable (HTTP {status})"
                retry_after = answer.headers.get("retry-after", "")
            else:
                retry_after = ""
            attempt += 1
            if attempt > GDRIVE_RETRIES:
                raise DriveError(f"{failure}; it still failed after {GDRIVE_RETRIES} retries.", stage, "_api: retries exhausted")
            _trace("gdrive_client._api", f"{stage}: retry {attempt} of {GDRIVE_RETRIES}")
            self._wait(self._delay(attempt, retry_after))

    # ---- folders and names --------------------------------------------------------

    def _list(self, query: str, stage: str) -> list[dict[str, Any]]:
        """One page (at most 100) of files matching `query`: [{"id", "name"}, ...].

        Called by: find_folder(), find_ids().
        """
        answer = self._api("GET", GDRIVE_FILES_URL, stage=stage, params={
            "q": query, "pageSize": "100", "fields": "files(id,name)", "spaces": "drive"})
        files = answer.body.get("files")
        return [f for f in files if isinstance(f, dict)] if isinstance(files, list) else []

    def find_folder(self, name: str) -> Optional[str]:
        """The ID of a folder called `name` directly in My Drive that this tool can see, or None.

        Called by: ensure_folder().
        """
        query = (f"mimeType='{_FOLDER_MIME}' and name='{escape_name(name)}' and 'root' in parents and trashed=false")
        for item in self._list(query, "find folder"):
            if isinstance(item.get("id"), str) and _ID_RE.match(item["id"]):
                return item["id"]
        return None

    def create_folder(self, name: str) -> str:
        """Make a folder called `name` in My Drive and return its ID. Called by: ensure_folder()."""
        escape_name(name)                                   # refuses a bad name before any call
        answer = self._api("POST", GDRIVE_FILES_URL, stage="create folder", params={"fields": "id"},
                           json_body={"name": name, "mimeType": _FOLDER_MIME, "parents": ["root"]})
        folder_id = answer.body.get("id")
        if not isinstance(folder_id, str) or not _ID_RE.match(folder_id):
            raise DriveError("Drive did not return a folder ID.", "create folder", "create_folder")
        return folder_id

    def ensure_folder(self, spec: Optional[str]) -> str:
        """The destination folder's ID. `spec` is a folder ID, a folder name, or None for the default name.

        A name is looked up (and created when missing) in My Drive; with the drive.file permission only
        folders this tool made are visible, so a same-named folder made by hand is simply not seen. A
        folder ID must be a folder, not in the trash, and visible to this tool.
        Called by: gdrive_queue.UploadQueue._run_job().
        """
        wanted = (spec or GDRIVE_DEFAULT_FOLDER).strip()
        if GDRIVE_FOLDER_ID_RE.match(wanted):
            answer = self._api("GET", f"{GDRIVE_FILES_URL}/{checked_id(wanted)}", stage="check folder",
                               params={"fields": "id,mimeType,trashed"})
            if answer.body.get("mimeType") != _FOLDER_MIME or answer.body.get("trashed"):
                raise DriveError("That Drive ID is not a folder (or it is in the trash).", "check folder", "ensure_folder")
            return wanted
        if "/" in wanted:
            raise DriveError("Give one folder name (no /), or a folder ID.", "check folder", "ensure_folder")
        return self.find_folder(wanted) or self.create_folder(wanted)

    def find_ids(self, folder_id: str, name: str) -> list[str]:
        """The IDs of files with exactly this name in the folder (not in the trash), as far as this tool can see.

        With the drive.file permission that means files this tool uploaded itself; a file put there by hand is
        invisible. At most 100 are returned (one page).
        Called by: name_exists(), gdrive_queue.UploadQueue._upload_one().
        """
        query = f"name='{escape_name(name)}' and '{checked_id(folder_id)}' in parents and trashed=false"
        return [i["id"] for i in self._list(query, "look for the name")
                if isinstance(i.get("id"), str) and _ID_RE.match(i["id"])]

    def name_exists(self, folder_id: str, name: str) -> bool:
        """True when a file with exactly this name is in the folder. Called by: unique_name()."""
        return bool(self.find_ids(folder_id, name))

    def unique_name(self, folder_id: str, name: str) -> tuple[str, bool]:
        """(the name to use, whether a number was added): "song (2).mp3" when "song.mp3" is taken.

        Called by: gdrive_queue.UploadQueue._upload_one().
        """
        if not self.name_exists(folder_id, name):
            return name, False
        for number in range(2, GDRIVE_SAME_NAME_TRIES + 2):
            candidate = numbered_name(name, number)
            if not self.name_exists(folder_id, candidate):
                return candidate, True
        raise DriveError(f"Drive already holds {GDRIVE_SAME_NAME_TRIES} copies of that name.", "look for the name",
                         "unique_name")

    # ---- the upload ---------------------------------------------------------------

    def upload(self, opened: OpenedFile, folder_id: str, name: str,
               progress: Optional[Callable[[int, int], None]] = None) -> Uploaded:
        """Upload `opened` into `folder_id` as `name` (a resumable upload) and verify it.

        The bytes come from the open descriptor in GDRIVE_CHUNK parts while the MD5 is computed in the
        same pass. On any mismatch the new copy is moved to Drive's trash and DriveError says so.
        Called by: gdrive_queue.UploadQueue._upload_one().
        """
        guarded = opened.guarded
        size, ext = guarded.size, "." + guarded.name.rsplit(".", 1)[-1].lower()
        mime = GDRIVE_MIME.get(ext, "application/octet-stream")
        start = self._api("POST", GDRIVE_UPLOAD_URL, stage="start upload",
                          params={"uploadType": "resumable", "fields": "id,name,size,md5Checksum"},
                          json_body={"name": name, "parents": [checked_id(folder_id)]},
                          headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
        session = start.headers.get("location", "")
        try:
            gdrive_auth.check_google_url(session)
        except YTMusicWrapperError as exc:
            raise DriveError(f"Google's upload address was refused ({exc}).", "start upload", "upload: location") from None
        register_secret(session)
        for value in parse_qs(urlsplit(session).query).get("upload_id", []):
            register_secret(value)
        md5, md5_pos, offset = hashlib.md5(usedforsecurity=False), 0, 0       # a checksum, not a secret
        result: dict[str, Any] = {}
        while not result:
            if self.stop.is_set():
                raise Stopped()
            chunk = opened.read_at(offset, min(GDRIVE_CHUNK, size - offset))
            if not chunk:
                raise DriveError("The file ended before its recorded size was read.", "send", "upload: read")
            if offset == md5_pos:
                md5.update(chunk)
                md5_pos += len(chunk)
            last = offset + len(chunk) - 1
            answer = self._api("PUT", session, stage="send", content=chunk, auth=False, allow_incomplete=True,
                               headers={"Content-Range": f"bytes {offset}-{last}/{size}",
                                        "Content-Type": "application/octet-stream"})
            if answer.status == 308:
                held = answer.headers.get("range", "")
                match = re.fullmatch(r"bytes=0-(\d+)", held)
                offset = int(match.group(1)) + 1 if match else 0
                if offset > size:
                    raise DriveError("Drive reported more bytes than were sent.", "send", "upload: range")
            else:
                result = answer.body or {"_empty": True}
                offset = size
            if progress is not None:
                progress(min(offset, size), size)
        file_id = result.get("id")
        if not isinstance(file_id, str) or not _ID_RE.match(file_id):
            raise DriveError("Drive finished the upload but returned no file ID; check your Drive for the file.",
                             "verify", "upload: result")
        local_md5 = md5.hexdigest() if md5_pos == size else opened.checksum()
        try:
            self._verify(result, file_id, size, local_md5, opened)
        except DriveError as problem:
            trashed = self._try_trash(file_id)
            raise DriveError(f"{problem} The copy in Drive was {'moved to its trash' if trashed else 'NOT moved to the trash (remove it by hand)'}.",
                             problem.stage, problem.where) from None
        return Uploaded(file_id, str(result.get("name") or name), size, local_md5)

    def _verify(self, result: dict[str, Any], file_id: str, size: int, local_md5: str, opened: OpenedFile) -> None:
        """Drive's size and md5Checksum must equal the local file's; the file must not have changed meanwhile.

        Called by: upload().
        """
        remote_md5, remote_size = result.get("md5Checksum"), result.get("size")
        if not isinstance(remote_md5, str) or remote_size is None:
            answer = self._api("GET", f"{GDRIVE_FILES_URL}/{file_id}", stage="verify",
                               params={"fields": "id,size,md5Checksum"})
            remote_md5, remote_size = answer.body.get("md5Checksum"), answer.body.get("size")
        if str(remote_size) != str(size) or str(remote_md5).lower() != local_md5:
            raise DriveError("The copy in Drive does not match the local file (size or checksum), so it was rejected.",
                             "verify", "_verify: checksum mismatch")
        if not opened.unchanged():
            raise DriveError("The file changed while it was being uploaded, so the copy was rejected.", "verify",
                             "_verify: file changed")

    def _try_trash(self, file_id: str) -> bool:
        """trash() that never raises (used on the way out of a failure). Called by: upload()."""
        try:
            self.trash(file_id)
        except (YTMusicWrapperError, Stopped):
            return False
        return True

    def trash(self, file_id: str) -> None:
        """Move a file this tool made to Drive's trash (trashed=true). Never a permanent delete.

        Called by: _try_trash(), gdrive_queue.UploadQueue._replace_remote().
        """
        self._api("PATCH", f"{GDRIVE_FILES_URL}/{checked_id(file_id)}", stage="trash", params={"fields": "id"},
                  json_body={"trashed": True})
