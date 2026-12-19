"""ytmusic_cli/gdrive_auth.py: sign in to Google Drive, keep the sign-in, and sign out (staging doc, section 13).

Overview: Beginner Guide, chapter "ytmusic_cli/gdrive_auth.py".

What this module does
    login()            sign in with your browser (OAuth 2.0, PKCE, a loopback address) and store the token
    status()           say who is signed in, the permission and when the sign-in lapses (no network)
    access_token()     a valid access token for the upload code, refreshed under the lock when it is old
    logout()           revoke the token at Google, then delete it here

Safety rules this file keeps (each one has a check in tests/test_gdrive_auth.py)
    * ONE permission only: drive.file (files this tool creates). A grant of anything else is refused,
      the token is revoked at once, and nothing is stored.
    * Tokens live ONLY in the system keyring (keyring_logins.save_secret: the desktop keyring on Linux, the
      Keychain on a Mac). No keyring, no Drive: there
      is no file fallback. The keyring is checked BEFORE the browser opens.
    * Every connection goes to oauth2.googleapis.com or www.googleapis.com (exact match), over HTTPS,
      with certificate checking on, no redirects followed, timeouts and a size cap on every answer.
      accounts.google.com is only ever opened in your browser, never fetched by this tool.
    * The sign-in window listens on 127.0.0.1 only, on a random port, for one answer that carries the
      random `state` value, with the right Host header; anything else is ignored. It ends after
      GDRIVE_LOGIN_WAIT seconds.
    * No token, authorization code or client secret is ever printed, traced or logged: each is registered with
      hardening.register_secret the moment it is received, and messages quote Google's error code only.
    * Tokens are never put in an environment variable or on a command line.

Speed: `requests` is imported the first time Google is contacted, never at start-up; one HTTPS session
is kept per thread.
"""

import base64
import contextlib
import hashlib
import http.server
import json
import os
import secrets
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

from .constants import (
    GDRIVE_ABOUT_URL, GDRIVE_AUTH_URL, GDRIVE_CLIENT_ID_RE, GDRIVE_CLIENT_NAME, GDRIVE_CLIENT_SECRET_RE,
    GDRIVE_CONNECT_TIMEOUT, GDRIVE_HOSTS, GDRIVE_LOGIN_WAIT, GDRIVE_MAX_RESPONSE, GDRIVE_READ_TIMEOUT,
    GDRIVE_REVOKE_URL, GDRIVE_SCOPE, GDRIVE_SECRET_NAME, GDRIVE_SETTINGS_NAME, GDRIVE_SMALL_FILE_MAX,
    GDRIVE_TOKEN_MARGIN, GDRIVE_TOKEN_URL, PROG, YTMusicWrapperError,
)
from .cookie_files import _config_dir
from .hardening import (
    _clamp_text, _expand_user, _load_json_status, _reap_child, _resolve_tool, _trace, forget_secret,
    redact_secrets, register_secret,
)
from .keyring_logins import (
    _require_keyring_tools, delete_secret, load_secret, save_secret, secret_lock,
)
from .signin import _browser_launch_env

# Time source and browser opener: the tests replace these, nothing else does.
_now: Callable[[], float] = time.time

_SIGN_IN_AGAIN = f"Your Google sign-in is no longer valid. Sign in again with:  {PROG} gdrive login"
_NOT_SIGNED_IN = f"You are not signed in to Google Drive. Sign in with:  {PROG} gdrive login"
_THREAD = threading.local()                  # one requests.Session per thread
_PAGE_DONE = "Signed in. You can close this tab and return to the program."
_PAGE_FAIL = "This sign-in did not complete. Return to the program for details."


# ============================================================================
# 1. The answers this module returns
# ============================================================================

@dataclass(frozen=True)
class SignInInfo:
    """What `gdrive status` shows. Never any token material.

        signed_in    a token is stored
        email        the Google account, or "" when Google did not say
        scope        the permission granted (always drive.file here)
        expires_at   epoch seconds when the sign-in lapses, or None when Google did not report it
        expired      True when expires_at has passed (the next use needs `gdrive login`)
    """
    signed_in: bool
    email: str = ""
    scope: str = ""
    expires_at: Optional[float] = None
    expired: bool = False


@dataclass(frozen=True)
class LogoutResult:
    """What `gdrive logout` did: was_signed_in, and revoked (Google confirmed) with a plain-words note."""
    was_signed_in: bool
    revoked: bool
    note: str


@dataclass(frozen=True)
class _Client:
    """The Google Cloud OAuth "Desktop app" identity read from the client-ID file."""
    client_id: str
    client_secret: str


# ============================================================================
# 2. Settings and the client-ID file
# ============================================================================

def settings_path() -> Path:
    """~/.config/ytmusic-cli/gdrive.json: the private settings file the window and the command line share.

    Called by: gdrive_settings(), set_default_folder().
    """
    return _config_dir() / GDRIVE_SETTINGS_NAME


def gdrive_settings() -> dict[str, Any]:
    """Read gdrive.json: {} when there is none. A damaged or unreadable file is an error, never "empty".

    Holds no secrets (the client-ID file is named here, not copied). Unknown keys are kept so a newer
    version's settings survive.
    Called by: client_file_path(), default_folder(), set_default_folder().
    """
    status, data = _load_json_status(settings_path(), GDRIVE_SMALL_FILE_MAX)
    if status == "missing":
        return {}
    if status != "ok" or not isinstance(data, dict):
        raise YTMusicWrapperError(f"The Drive settings file {settings_path()} cannot be read as a JSON "
                                  "object. Fix or delete it, then try again.")
    return data


def _checked_folder(text: str) -> str:
    """A Drive folder name or ID that is safe to keep and use: one line, no `/`, at most 200 characters.

    Raises YTMusicWrapperError with a sentence otherwise. Called by: default_folder(), set_default_folder().
    """
    value = text.strip()
    if not value or len(value) > 200 or "/" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise YTMusicWrapperError("The Drive folder must be one name (or ID) of 1 to 200 characters, with no / and no line breaks.")
    return value


def default_folder() -> Optional[str]:
    """The Drive folder uploads go to when none is named (`folder` in gdrive.json), or None for the built-in name.

    Called by: commands_gdrive._prepare_upload(), commands_gdrive._gdrive_folder(), services.gdrive_default_folder().
    """
    named = gdrive_settings().get("folder")
    if named is None:
        return None
    if not isinstance(named, str):
        raise YTMusicWrapperError("`folder` in the Drive settings must be a folder name (text).")
    return _checked_folder(named)


def set_default_folder(name: Optional[str]) -> None:
    """Save the default Drive folder (None or empty: forget it). Other settings in gdrive.json are kept.

    The file is written privately and atomically; it holds no secrets.
    Called by: commands_gdrive._gdrive_folder(), services.gdrive_set_default_folder().
    """
    from .cookie_files import _atomic_write_private
    data = dict(gdrive_settings())
    if name is None or not name.strip():
        data.pop("folder", None)
    else:
        data["folder"] = _checked_folder(name)
    _atomic_write_private(settings_path(), json.dumps(data, indent=2).encode("utf-8"))


def client_file_path() -> Path:
    """Where the client-ID file is: `client_file` in gdrive.json, else gdrive-client.json beside it.

    Called by: _load_client(), the window's Logins tab.
    """
    named = gdrive_settings().get("client_file")
    if named is None:
        return _config_dir() / GDRIVE_CLIENT_NAME
    if not isinstance(named, str) or not named.strip() or len(named) > 4096 or "\x00" in named:
        raise YTMusicWrapperError("`client_file` in the Drive settings must be a path (text).")
    return _expand_user(named.strip())


def _read_private_file(path: Path, what: str) -> bytes:
    """Read a small file only you may touch; any problem is an error that says what to fix.

    Opened once with no symlink following; owner, type, size and permissions are checked on the open
    handle, so the file cannot be swapped in between.
    Called by: _load_client().
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise YTMusicWrapperError(f"The {what} was not found: {path}. See: {PROG} help gdrive") from None
    except OSError as exc:
        raise YTMusicWrapperError(f"The {what} cannot be opened ({exc.strerror or exc}): {path}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise YTMusicWrapperError(f"The {what} must be a plain file (not a link or folder): {path}")
        if st.st_uid != os.getuid():
            raise YTMusicWrapperError(f"The {what} is owned by someone else: {path}")
        if st.st_mode & 0o077:
            raise YTMusicWrapperError(f"The {what} can be read by other accounts. Fix it with:  chmod 600 {path}")
        if st.st_size > GDRIVE_SMALL_FILE_MAX:
            raise YTMusicWrapperError(f"The {what} is far larger than expected, so it was not read: {path}")
        return os.read(fd, GDRIVE_SMALL_FILE_MAX + 1)
    except OSError as exc:
        raise YTMusicWrapperError(f"The {what} could not be read ({exc.strerror or exc}): {path}") from None
    finally:
        os.close(fd)


def _load_client() -> _Client:
    """Read and check the client-ID file; register both values so they are hidden everywhere.

    Accepts the file as Google's console downloads it ({"installed": {...}}) or the flat form
    {"client_id": ..., "client_secret": ...}. A desktop-app client secret is not confidential in
    Google's own model, but it is still kept out of every message.
    Called by: login(), _refresh().
    """
    path = client_file_path()
    raw = _read_private_file(path, "Google client-ID file")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise YTMusicWrapperError(f"The Google client-ID file is not valid JSON: {path}") from None
    if isinstance(doc, dict) and isinstance(doc.get("installed"), dict):
        doc = doc["installed"]
    client_id = doc.get("client_id") if isinstance(doc, dict) else None
    client_secret = doc.get("client_secret") if isinstance(doc, dict) else None
    if not (isinstance(client_id, str) and GDRIVE_CLIENT_ID_RE.match(client_id)):
        raise YTMusicWrapperError(f"The client-ID file has no usable client_id (it should end in "
                                  f".apps.googleusercontent.com): {path}")
    if not (isinstance(client_secret, str) and GDRIVE_CLIENT_SECRET_RE.match(client_secret)):
        raise YTMusicWrapperError(f"The client-ID file has no usable client_secret: {path}")
    register_secret(client_id)
    register_secret(client_secret)
    return _Client(client_id, client_secret)


# ============================================================================
# 3. Talking to Google (the only network code for Drive sign-in)
# ============================================================================

def check_google_url(url: str) -> None:
    """Raise unless `url` is https, on an allowed Google host (exact), with no user info or odd port.

    The upload code also calls this on the resumable-session link Google returns, so a link that points
    anywhere else is refused before a byte is sent.
    Called by: google_call(), the Drive client (DriveClient.upload()).
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise YTMusicWrapperError("Refused: that is not a valid web address.") from None
    if (parts.scheme != "https" or parts.hostname not in GDRIVE_HOSTS or parts.username is not None
            or parts.password is not None or port not in (None, 443) or parts.fragment):
        raise YTMusicWrapperError(f"Refused to connect to {_clamp_text(parts.hostname or '?', 80)}: "
                                  "only Google's sign-in and Drive hosts are allowed.")


def _session() -> Any:
    """This thread's HTTPS session (created on first use; `requests` is imported here, not at start-up).

    Proxy variables are honoured; certificate checking is never turned off.
    Called by: google_call().
    """
    session = getattr(_THREAD, "session", None)
    if session is None:
        import requests
        session = requests.Session()
        _THREAD.session = session
    return session


class GoogleUnreachable(YTMusicWrapperError):
    """The network failed (no route, timeout, TLS problem). The Drive client retries this kind of failure."""


@dataclass(frozen=True)
class GoogleAnswer:
    """One answer from Google: the HTTP status, the JSON object (empty when there was no body), the headers.

    Headers are lower-cased. A resumable upload's address (Location) and the bytes Google has so far
    (Range) are read from here; neither is ever traced.
    """
    status: int
    body: dict[str, Any]
    headers: dict[str, str]


def google_call(method: str, url: str, *, form: Optional[dict[str, str]] = None,
                params: Optional[dict[str, str]] = None, bearer: Optional[str] = None,
                content: Optional[bytes] = None, json_body: Optional[dict[str, Any]] = None,
                headers: Optional[dict[str, str]] = None, allow_incomplete: bool = False) -> GoogleAnswer:
    """Send one request to Google and return its answer. Never follows a redirect.

    `content` is a raw body (an upload chunk), `json_body` a JSON one, `form` a form-encoded one.
    `allow_incomplete` accepts HTTP 308, which a resumable upload uses for "send the next part"; any
    other 3xx, an oversize or non-JSON answer, or a network problem raises YTMusicWrapperError. The
    message names the kind of failure only, never the address, the query or the body.
    Called by: _google_request(), the Drive client (DriveClient._api()).
    """
    import requests
    check_google_url(url)
    sent = {"Accept": "application/json", "User-Agent": "ytmusic-cli"}
    sent.update(headers or {})
    if bearer:
        sent["Authorization"] = "Bearer " + bearer
    host = urlsplit(url).hostname
    try:
        response = _session().request(method, url, data=content if content is not None else form,
                                      json=json_body, params=params, headers=sent,
                                      timeout=(GDRIVE_CONNECT_TIMEOUT, GDRIVE_READ_TIMEOUT),
                                      allow_redirects=False, stream=True)
        try:
            status = int(response.status_code)
            if 300 <= status < 400 and not (allow_incomplete and status == 308):
                raise YTMusicWrapperError("Google answered with a redirect, which is refused.")
            answer_headers = {str(k).lower(): str(v) for k, v in dict(getattr(response, "headers", {}) or {}).items()}
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > GDRIVE_MAX_RESPONSE:
                    raise YTMusicWrapperError("Google's answer was far larger than expected and was dropped.")
                chunks.append(chunk)
        finally:
            response.close()
    except requests.exceptions.RequestException as exc:
        _trace("gdrive_auth.google_call", f"{method} {host} failed: {type(exc).__name__}")
        raise GoogleUnreachable(f"Could not reach Google ({type(exc).__name__}). Check the network "
                                "and try again.") from None
    _trace("gdrive_auth.google_call", f"{method} {host} -> {status}")
    body = b"".join(chunks)
    if not body.strip():
        return GoogleAnswer(status, {}, answer_headers)
    try:
        data = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        raise YTMusicWrapperError(f"Google answered with something that is not JSON (HTTP {status}).") from None
    if not isinstance(data, dict):
        raise YTMusicWrapperError(f"Google answered with an unexpected shape (HTTP {status}).")
    return GoogleAnswer(status, data, answer_headers)


def _google_request(method: str, url: str, *, form: Optional[dict[str, str]] = None,
                    params: Optional[dict[str, str]] = None, bearer: Optional[str] = None) -> tuple[int, dict[str, Any]]:
    """google_call() for the sign-in code, which wants only (status, JSON object).

    Called by: _exchange_code(), _refresh(), _fetch_email(), _revoke().
    """
    answer = google_call(method, url, form=form, params=params, bearer=bearer)
    return answer.status, answer.body


def _google_error(body: dict[str, Any]) -> str:
    """Google's error code (and short description) from an answer, safe to show: hidden-secrets, one line.

    Called by: _exchange_code(), _refresh(), _revoke().
    """
    code = body.get("error")
    if isinstance(code, dict):                       # the Drive API nests it: {"error": {"message": ...}}
        code = code.get("message") or code.get("status")
    text = str(code) if code else "unknown error"
    description = body.get("error_description")
    if isinstance(description, str) and description:
        text += ": " + description
    return _clamp_text(redact_secrets(text), 200)


def _number(value: Any) -> Optional[float]:
    """A JSON number as a float (Google sends ints, sometimes text); None for anything else.

    Called by: _token_from_response().
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        with contextlib.suppress(ValueError):
            return float(value)
    return None


def _token_from_response(body: dict[str, Any], previous: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Turn Google's token answer into the dict we store; every token in it is registered for hiding first.

    `previous` is the stored token when this is a refresh (it keeps the refresh token, e-mail and expiry
    Google does not repeat). Raises YTMusicWrapperError when a required field is missing or malformed.
    Called by: _exchange_code(), _refresh().
    """
    access, refresh = body.get("access_token"), body.get("refresh_token")
    for value in (access, refresh):
        if isinstance(value, str):
            register_secret(value)
    expires_in = _number(body.get("expires_in"))
    if not (isinstance(access, str) and 20 <= len(access) <= 4096) or expires_in is None or not 0 < expires_in <= 86400:
        raise YTMusicWrapperError("Google's answer did not contain a usable access token.")
    stored = dict(previous or {})
    if isinstance(refresh, str) and refresh:
        stored["refresh_token"] = refresh
    if not isinstance(stored.get("refresh_token"), str):
        raise YTMusicWrapperError("Google gave no refresh token, so the sign-in could not be kept. Remove "
                                  "this app at myaccount.google.com > Security > Third-party access, "
                                  f"then run:  {PROG} gdrive login")
    stored["access_token"] = access
    stored["access_expires_at"] = _now() + expires_in
    scope = body.get("scope")
    if isinstance(scope, str):
        stored["scope"] = scope
    refresh_life = _number(body.get("refresh_token_expires_in"))
    if refresh_life is not None and refresh_life > 0:
        stored["refresh_expires_at"] = _now() + refresh_life
    return stored


# ============================================================================
# 4. The browser step (PKCE + a loopback listener)
# ============================================================================

class _Loopback(http.server.HTTPServer):
    """A one-purpose HTTP server on 127.0.0.1: collects the browser's single redirect from Google.

    `outcome` becomes ("code", value) or ("error", Google's code) once the right answer arrives.
    """

    def __init__(self, state: str) -> None:
        """Bind 127.0.0.1 on a random port (never another address). Called by: _wait_for_browser()."""
        super().__init__(("127.0.0.1", 0), _LoopbackHandler)
        self.state = state
        self.outcome: Optional[tuple[str, str]] = None
        self.timeout = 0.5                          # handle_request() returns at least twice a second

    @property
    def redirect_uri(self) -> str:
        """http://127.0.0.1:PORT/ , the address Google sends the browser back to.

        Called by: login().
        """
        return f"http://127.0.0.1:{self.server_address[1]}/"


class _LoopbackHandler(http.server.BaseHTTPRequestHandler):
    """Accepts one GET of "/" with the matching `state`; every other request is ignored with an error page."""

    server: _Loopback
    server_version = "ytmusic-cli"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:
        """Say nothing: the default writes the request line, which carries the one-time code.

        Called by: http.server (every request).
        """

    def _reply(self, status: int, text: str) -> None:
        """Send a tiny plain page: no scripts, no outside links, never cached, no referrer.

        Called by: do_GET().
        """
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Check Host, path and state; record the code (or Google's error) and say so in the browser.

        The Host check stops a web page from reaching this listener through a hostile DNS name.
        Called by: http.server (every GET).
        """
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self._reply(400, _PAGE_FAIL)
            return
        parts = urlsplit(self.path)
        query = parse_qs(parts.query, keep_blank_values=True)
        got_state = (query.get("state") or [""])[0]
        if parts.path != "/" or not secrets.compare_digest(got_state.encode(), self.server.state.encode()):
            self._reply(400, _PAGE_FAIL)                        # a stray request (favicon, a probe)
            return
        if self.server.outcome is not None:                     # a second answer: the first one stands
            self._reply(400, _PAGE_FAIL)
            return
        error, code = (query.get("error") or [""])[0], (query.get("code") or [""])[0]
        if error:
            self.server.outcome = ("error", _clamp_text(error, 80))
            self._reply(200, _PAGE_FAIL)
        elif code and len(code) <= 2048:
            register_secret(code)
            self.server.outcome = ("code", code)
            self._reply(200, _PAGE_DONE)
        else:
            self._reply(400, _PAGE_FAIL)


def _open_in_browser(url: str) -> bool:
    """Ask the desktop to open `url` (xdg-open); False when that is not possible, so the caller prints it.

    Only an https Google sign-in address is ever passed on. The program is found by the same trusted-
    location rule as mpv and ffmpeg; the environment is the sign-in browser's cleaned one; nothing secret
    is in the arguments.
    Called by: login().
    """
    if not url.startswith(GDRIVE_AUTH_URL + "?"):
        return False
    try:
        program = _resolve_tool("xdg-open", ("/usr/bin/xdg-open", "/bin/xdg-open"))
        proc = subprocess.Popen([program, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=_browser_launch_env(), start_new_session=True)
    except (YTMusicWrapperError, OSError):
        return False
    _reap_child(proc)
    return True


def _pkce_pair() -> tuple[str, str]:
    """(verifier, challenge): a random secret and its SHA-256, base64url without padding (RFC 7636).

    Only the challenge is sent to the browser; the verifier stays in this process and is registered so
    it can never be printed.
    Called by: login().
    """
    verifier = secrets.token_urlsafe(48)
    register_secret(verifier)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _wait_for_browser(server: _Loopback, cancel: Optional[threading.Event]) -> tuple[str, str]:
    """Serve the loopback address until the browser answers, the time runs out or `cancel` is set.

    Returns ("code", ...) or ("error", ...). Raises YTMusicWrapperError on timeout or cancel.
    Called by: login().
    """
    deadline = time.monotonic() + GDRIVE_LOGIN_WAIT
    while server.outcome is None:
        if cancel is not None and cancel.is_set():
            raise YTMusicWrapperError("Sign-in cancelled.")
        if time.monotonic() >= deadline:
            raise YTMusicWrapperError(f"No answer from the browser within {int(GDRIVE_LOGIN_WAIT)} seconds. "
                                      f"Nothing was saved. Run:  {PROG} gdrive login")
        server.handle_request()
    return server.outcome


# ============================================================================
# 5. Sign in
# ============================================================================

def _exchange_code(client: _Client, code: str, verifier: str, redirect_uri: str) -> dict[str, Any]:
    """Trade the one-time code (plus the PKCE verifier) for tokens; returns the stored form.

    Called by: login().
    """
    status, body = _google_request("POST", GDRIVE_TOKEN_URL, form={
        "code": code, "client_id": client.client_id, "client_secret": client.client_secret,
        "code_verifier": verifier, "redirect_uri": redirect_uri, "grant_type": "authorization_code"})
    if status != 200:
        raise YTMusicWrapperError(f"Google refused the sign-in ({_google_error(body)}).")
    return _token_from_response(body)


def _fetch_email(access: str) -> str:
    """The signed-in account's e-mail from the Drive "about" call, or "" if Google does not say.

    Not needed for anything but display, so a failure here never fails the sign-in.
    Called by: login().
    """
    try:
        status, body = _google_request("GET", GDRIVE_ABOUT_URL, params={"fields": "user(emailAddress)"},
                                       bearer=access)
    except YTMusicWrapperError:
        return ""
    user = body.get("user") if status == 200 else None
    email = user.get("emailAddress") if isinstance(user, dict) else None
    return _clamp_text(email, 200) if isinstance(email, str) else ""


def _revoke(token: str) -> tuple[bool, str]:
    """Ask Google to revoke `token`. Returns (revoked, plain-words note). Never raises.

    "invalid_token" means it was already revoked or expired, which counts as revoked.
    Called by: login(), logout().
    """
    try:
        status, body = _google_request("POST", GDRIVE_REVOKE_URL, form={"token": token})
    except YTMusicWrapperError as exc:
        return False, str(exc)
    if status == 200 or body.get("error") == "invalid_token":
        return True, "Google revoked the token."
    return False, f"Google would not revoke the token ({_google_error(body)})."


def _check_scope(granted: Any) -> None:
    """Raise unless exactly the drive.file permission was granted (the consent screen showed only that).

    Called by: login().
    """
    scopes = set(granted.split()) if isinstance(granted, str) else set()
    if scopes != {GDRIVE_SCOPE}:
        raise YTMusicWrapperError("Google granted a different permission than the one this tool asks for "
                                  "(drive.file only), so the sign-in was refused and nothing was saved.")


def _check_keyring_first() -> None:
    """Fail now, before any browser opens, when the keyring cannot hold the token.

    Cheap checks first (keyring_logins._require_keyring_tools: on Linux secret-tool and a desktop session,
    on a Mac the Keychain backend), then one lookup: a locked
    or silent keyring is reported here, not after you have consented in the browser.
    Called by: login().
    """
    _require_keyring_tools()
    load_secret(GDRIVE_SECRET_NAME)            # raises "locked" / "does not answer"; None is fine


def login(*, open_url: Optional[Callable[[str], bool]] = None, say: Callable[[str], None] = print,
          cancel: Optional[threading.Event] = None) -> SignInInfo:
    """Sign in with the browser and store the token in the keyring. Returns what `status` would show.

    Order matters: the keyring and the client-ID file are checked first; only then does the browser
    open. The token is stored last, after the granted scope is verified. Any failure leaves the previous
    sign-in (if any) untouched and writes nothing to disk.
    `open_url(url)` opens the page (default: xdg-open); when it returns False the address is printed so
    you can open it yourself. `cancel` lets the window stop the wait.
    Called by: commands_gdrive._gdrive_login(), services.gdrive_login().
    """
    _check_keyring_first()
    client = _load_client()
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(24)
    register_secret(state)
    server = _Loopback(state)
    try:
        url = GDRIVE_AUTH_URL + "?" + urlencode({
            "client_id": client.client_id, "redirect_uri": server.redirect_uri, "response_type": "code",
            "scope": GDRIVE_SCOPE, "code_challenge": challenge, "code_challenge_method": "S256",
            "state": state, "access_type": "offline", "prompt": "consent"})
        if (open_url or _open_in_browser)(url):
            say("Your browser should open Google's sign-in page. Choose the account and allow access.")
        else:
            say("Open this address in a browser, choose the account and allow access:")
        say(f"  {url}")
        say(f"Waiting up to {int(GDRIVE_LOGIN_WAIT)} seconds for you to finish...")
        kind, value = _wait_for_browser(server, cancel)
        redirect_uri = server.redirect_uri
    finally:
        server.server_close()
    if kind == "error":
        raise YTMusicWrapperError("Google did not allow the sign-in "
                                  f"({'you pressed Cancel' if value == 'access_denied' else value}). Nothing was saved.")
    token = _exchange_code(client, value, verifier, redirect_uri)
    try:
        _check_scope(token.get("scope"))
    except YTMusicWrapperError:
        _revoke(token["refresh_token"])                 # best effort: do not leave the wrong grant alive
        raise
    token["scope"] = GDRIVE_SCOPE
    token["email"] = _fetch_email(token["access_token"])
    with secret_lock(GDRIVE_SECRET_NAME):
        save_secret(GDRIVE_SECRET_NAME, json.dumps(token).encode("utf-8"))
    _trace("gdrive_auth.login", "signed in; token stored in the keyring")
    return _info(token)


# ============================================================================
# 6. Status, access tokens, sign out
# ============================================================================

def _stored_token() -> Optional[dict[str, Any]]:
    """The stored token dict, or None when not signed in. A damaged entry is an error, not "signed out".

    Called by: status(), access_token(), logout().
    """
    raw = load_secret(GDRIVE_SECRET_NAME)
    if raw is None:
        return None
    try:
        token = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        token = None
    if not isinstance(token, dict) or not isinstance(token.get("refresh_token"), str):
        raise YTMusicWrapperError("The stored Google sign-in is damaged. Remove it with:  "
                                  f"{PROG} gdrive logout   then sign in again with:  {PROG} gdrive login")
    return token


def _info(token: dict[str, Any]) -> SignInInfo:
    """SignInInfo for a stored token (no token material). Called by: login(), status()."""
    expires = _number(token.get("refresh_expires_at"))
    return SignInInfo(True, str(token.get("email") or ""), str(token.get("scope") or ""), expires,
                      expires is not None and expires <= _now())


def status() -> SignInInfo:
    """Who is signed in, the permission and when it lapses. Reads the keyring only; no network.

    Called by: commands_gdrive._gdrive_status(), services.gdrive_status().
    """
    _require_keyring_tools()
    token = _stored_token()
    return SignInInfo(False) if token is None else _info(token)


def _refresh(token: dict[str, Any]) -> dict[str, Any]:
    """Trade the refresh token for a new access token and return the updated stored dict.

    `invalid_grant` (expired after the 7 days of Testing mode, revoked, password changed) is the clear
    "sign in again" error; the stored token is left alone so `status` can still say what happened.
    Called by: access_token().
    """
    client = _load_client()
    status_code, body = _google_request("POST", GDRIVE_TOKEN_URL, form={
        "client_id": client.client_id, "client_secret": client.client_secret,
        "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
    if status_code == 400 and body.get("error") == "invalid_grant":
        raise YTMusicWrapperError(_SIGN_IN_AGAIN)
    if status_code != 200:
        raise YTMusicWrapperError(f"Google refused to renew the sign-in ({_google_error(body)}).")
    return _token_from_response(body, previous=token)


def access_token(*, force: bool = False) -> str:
    """A valid access token for Drive calls; renewed (under the lock) when it is about to end.

    `force=True` renews even a token that looks valid (after a 401 from Drive). Raises
    YTMusicWrapperError("... sign in again") when not signed in or the sign-in has lapsed.
    Called by: the Drive upload code (M2).
    """
    _require_keyring_tools()
    with secret_lock(GDRIVE_SECRET_NAME):
        token = _stored_token()
        if token is None:
            raise YTMusicWrapperError(_NOT_SIGNED_IN)
        expires = _number(token.get("refresh_expires_at"))
        if expires is not None and expires <= _now():
            raise YTMusicWrapperError(_SIGN_IN_AGAIN)
        valid_until = _number(token.get("access_expires_at")) or 0.0
        access = token.get("access_token")
        if not force and isinstance(access, str) and valid_until - _now() > GDRIVE_TOKEN_MARGIN:
            register_secret(access)
            return access
        token = _refresh(token)
        save_secret(GDRIVE_SECRET_NAME, json.dumps(token).encode("utf-8"))
        return str(token["access_token"])


def logout() -> LogoutResult:
    """Revoke the token at Google, then delete it here. Both, or a clear error.

    Offline: the local token is still deleted (so you are signed out here) and the note says to remove
    the app's access at myaccount.google.com. If the keyring refuses the delete, that is an error: you
    are never told "signed out" while the token is still stored.
    Called by: commands_gdrive._gdrive_logout(), services.gdrive_logout().
    """
    _require_keyring_tools()
    with secret_lock(GDRIVE_SECRET_NAME):
        token = _stored_token()
    if token is None:
        return LogoutResult(False, False, "You were not signed in.")
    revoked, note = _revoke(str(token["refresh_token"]))
    if not revoked:
        note += " Remove this app's access at myaccount.google.com > Security > Third-party access."
    with secret_lock(GDRIVE_SECRET_NAME):
        delete_secret(GDRIVE_SECRET_NAME)
    for value in (token.get("access_token"), token.get("refresh_token")):
        if isinstance(value, str):
            forget_secret(value)
    _trace("gdrive_auth.logout", f"token deleted locally; revoked={revoked}")
    return LogoutResult(True, revoked, note)


def keyring_problem() -> Optional[str]:
    """The plain-words reason Drive cannot be used on this machine (no keyring), or None when it can.

    Starts no program unless the cheap checks pass. Used by the window to grey out the Drive row.
    Called by: services.gdrive_status().
    """
    try:
        _require_keyring_tools()
    except YTMusicWrapperError as exc:
        return str(exc)
    return None

