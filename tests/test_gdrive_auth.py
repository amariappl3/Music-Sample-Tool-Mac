"""tests/test_gdrive_auth.py: Google Drive sign-in (ytmusic_cli/gdrive_auth.py), checked with no network.

Staging doc "Google Drive Integration", milestone M1. Each check says what it guards against. Covers:
  1. check_google_url(): only https on oauth2.googleapis.com / www.googleapis.com (exact), no look-alike
     hosts, no user info, no odd port, no fragment;
  2. the request layer: no redirect followed, timeouts and a size cap, non-JSON refused, a network failure
     names no address, TLS checking never switched off, the bearer header sent but never traced;
  3. the client-ID file: missing, world-readable, a symlink, too large, wrong shape, Google's own layout,
     a settings file that names another location, a damaged settings file; both values registered;
  4. login(): the PKCE challenge matches the verifier sent later, only drive.file is asked, the listener is
     on 127.0.0.1, a wrong state / wrong Host / stray path is ignored, "access_denied", a timeout and a
     cancel store nothing, a wrong scope is refused and revoked, a missing refresh token is refused, the
     keyring is checked before the browser opens, a failed e-mail lookup does not fail the sign-in;
  5. status(): no network, expiry and "lapsed" shown;
  6. access_token(): cached token reused without network, an old one renewed under the lock with the
     refresh token kept, invalid_grant gives the "sign in again" error and keeps the entry, a lapsed
     sign-in never contacts Google;
  7. logout(): revoke then delete; offline still deletes and says how to revoke by hand; a refused delete
     is an error; "invalid_token" counts as revoked;
  8. nothing secret in any output (say lines, trace, error messages) or anywhere on disk;
  9. the command line and the window facade (parser, help topic, JSON output, no keyring = clear message).

SAFE ON YOUR OWN MACHINE: a throw-away HOME and runtime folder; the keyring tool and Google are replaced by
in-memory stand-ins; the only socket is a listener on 127.0.0.1 that the test itself calls.
Run: python3 tests/test_gdrive_auth.py   (prints PASS/FAIL; exit = number of failures)
"""
import contextlib
import hashlib
import base64
import http.client
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import traceback
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_TMP = Path(tempfile.mkdtemp(prefix="t-gdrive-"))
(_TMP / "run").mkdir(mode=0o700)
os.environ.update(HOME=str(_TMP), XDG_CONFIG_HOME=str(_TMP / "cfg"), XDG_RUNTIME_DIR=str(_TMP / "run"))
os.environ.pop("YTMUSIC_TRACE", None)
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

constants = importlib.import_module("ytmusic_cli.constants")
hardening = importlib.import_module("ytmusic_cli.hardening")
keyring_logins = importlib.import_module("ytmusic_cli.keyring_logins")
gdrive_auth = importlib.import_module("ytmusic_cli.gdrive_auth")
commands_gdrive = importlib.import_module("ytmusic_cli.commands_gdrive")
Err = constants.YTMusicWrapperError

fails: list[str] = []
ACCESS1 = "ya29.CANARYaccessONE0123456789abcdef"
ACCESS2 = "ya29.CANARYaccessTWO0123456789abcdef"
REFRESH = "1//0CANARYrefreshTOKEN0123456789abcdef"
CLIENT_ID = "123456789012-canaryclientid0123.apps.googleusercontent.com"
CLIENT_SECRET = "GOCSPX-CANARYclientSECRET0123"
CODE = "4/0CANARYauthCODE0123456789"
EMAIL = "tester@example.com"
CANARIES = (ACCESS1, ACCESS2, REFRESH, CLIENT_SECRET, CODE)


def check(name, cond, detail=""):
    """Print PASS or FAIL for one named check."""
    print(("PASS " if cond else "FAIL ") + name + ("" if cond or not detail else f"  [{detail}]"), flush=True)
    if not cond:
        fails.append(name)


def leaked(text):
    """The canaries (shortened) found in `text`."""
    return [c[:14] for c in CANARIES if c in text]


def raises(fn, *a, **k):
    """The YTMusicWrapperError text `fn` raises, or None when it does not raise one."""
    try:
        fn(*a, **k)
    except Err as exc:
        return str(exc)
    return None


# ------------------------------------------------------------- stand-ins: keyring and Google
class FakeKeyring:
    """An in-memory stand-in for secret-tool (store/lookup/clear)."""

    def __init__(self):
        self.items, self.locked, self.refuse_clear = {}, False, False

    def __call__(self, arguments, data=b""):
        verb, attrs = arguments[0], arguments[1:]
        if verb == "store":
            attrs = attrs[2:]
        key = tuple(attrs)
        if self.locked:
            return subprocess.CompletedProcess(arguments, 1, b"", b"")
        if verb == "store":
            self.items[key] = bytes(data)
            return subprocess.CompletedProcess(arguments, 0, b"", b"")
        if verb == "lookup":
            found = key in self.items
            return subprocess.CompletedProcess(arguments, 0 if found else 1, self.items.get(key, b""), b"")
        if verb == "clear":
            if self.refuse_clear:
                return subprocess.CompletedProcess(arguments, 1, b"", b"denied")
            self.items.pop(key, None)
            return subprocess.CompletedProcess(arguments, 0, b"", b"")
        raise AssertionError(verb)


class FakeResponse:
    """What requests returns: status_code, iter_content(), close()."""

    def __init__(self, status, body):
        self.status_code = status
        self._body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.closed = False

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        self.closed = True


class FakeGoogle:
    """A stand-in for requests.Session: records every call, answers from `routes` (url -> callable(form, kw))."""

    def __init__(self):
        self.calls, self.routes, self.raise_exc = [], {}, None

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if self.raise_exc is not None:
            raise self.raise_exc
        return self.routes[url](kw.get("data") or {}, kw)


keyring = FakeKeyring()
google = FakeGoogle()
keyring_logins._require_keyring_tools = lambda: None
keyring_logins._secret_tool = keyring
keyring_logins._keyring_locked = lambda: keyring.locked
keyring_logins.IS_MAC = False   # the stand-in is secret-tool; on a Mac the Keychain branch is checked by tests/test_keychain_secrets.py
gdrive_auth._require_keyring_tools = lambda: None
gdrive_auth._session = lambda: google
clock = [1_000_000.0]
gdrive_auth._now = lambda: clock[0]


def stored():
    """The stored token dict (decoded from the fake keyring), or None."""
    raw = keyring_logins.load_secret(constants.GDRIVE_SECRET_NAME)
    return None if raw is None else json.loads(raw)


def write_client(text=None, mode=0o600, name="gdrive-client.json"):
    """Write the client-ID file in the default place; returns its path."""
    folder = gdrive_auth._config_dir()
    path = folder / name
    path.unlink(missing_ok=True)
    path.write_text(text if text is not None else json.dumps({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}))
    path.chmod(mode)
    return path


def token_route(form, kw):
    """Google's token endpoint: the code exchange and the refresh."""
    if form.get("grant_type") == "authorization_code":
        token_route.last_exchange = dict(form)
        return FakeResponse(200, {"access_token": ACCESS1, "refresh_token": REFRESH, "expires_in": 3599,
                                  "scope": constants.GDRIVE_SCOPE, "token_type": "Bearer",
                                  "refresh_token_expires_in": 604799})
    token_route.refreshes += 1
    return FakeResponse(200, {"access_token": ACCESS2, "expires_in": 3599, "scope": constants.GDRIVE_SCOPE,
                              "token_type": "Bearer"})


token_route.refreshes = 0
about_ok = lambda form, kw: FakeResponse(200, {"user": {"emailAddress": EMAIL}})          # noqa: E731
revoke_ok = lambda form, kw: FakeResponse(200, {})                                        # noqa: E731
google.routes = {constants.GDRIVE_TOKEN_URL: token_route, constants.GDRIVE_ABOUT_URL: about_ok,
                 constants.GDRIVE_REVOKE_URL: revoke_ok}


def browser(code=CODE, state=None, host=None, path="/", extra="", error=None, after=None):
    """A stand-in browser: when asked to open the sign-in URL, call the loopback address back.

    `state` overrides the state that is sent (None = the right one); `host` overrides the Host header;
    `after` is a list of further (path+query) requests sent after the first.
    """
    seen = {}

    def open_url(url):
        query = parse_qs(urlsplit(url).query)
        seen["url"], seen["query"] = url, query
        redirect = query["redirect_uri"][0]
        parts = urlsplit(redirect)

        def call():
            def get(target, headers=None):
                conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
                try:
                    conn.putrequest("GET", target, skip_host=bool(headers and "Host" in headers))
                    for k, v in (headers or {}).items():
                        conn.putheader(k, v)
                    conn.endheaders()
                    resp = conn.getresponse()
                    resp.read()
                    return resp.status
                finally:
                    conn.close()
            try:
                send_state = query["state"][0] if state is None else state
                tail = f"error={error}" if error else f"code={code}"
                headers = {"Host": host} if host else None
                seen["status"] = get(f"{path}?{tail}&state={send_state}{extra}", headers)
                for more in after or ():
                    seen.setdefault("later", []).append(get(more))
            except OSError as exc:
                seen["error"] = repr(exc)
        threading.Thread(target=call, daemon=True).start()
        return True
    open_url.seen = seen
    return open_url


def do_login(open_url, **kw):
    """login() with captured say lines; returns (info or None, error text or None, say lines)."""
    lines: list[str] = []
    try:
        return gdrive_auth.login(open_url=open_url, say=lines.append, **kw), None, lines
    except Err as exc:
        return None, str(exc), lines


def reset(signed_in=False):
    """Fresh state: empty keyring, calls cleared, a good client file, optionally a signed-in token."""
    keyring.items.clear()
    keyring.locked = keyring.refuse_clear = False
    google.calls.clear()
    google.raise_exc = None
    google.routes.update({constants.GDRIVE_TOKEN_URL: token_route, constants.GDRIVE_ABOUT_URL: about_ok,
                          constants.GDRIVE_REVOKE_URL: revoke_ok})
    token_route.refreshes = 0
    clock[0] = 1_000_000.0
    write_client()
    if signed_in:
        do_login(browser())
        google.calls.clear()


def calls_to(url):
    """How many requests went to `url`."""
    return sum(1 for c in google.calls if c[1] == url)


# ---------------------------------------------------------------- 1. host allowlist
ok = gdrive_auth.check_google_url
for url in (constants.GDRIVE_TOKEN_URL, constants.GDRIVE_REVOKE_URL, constants.GDRIVE_ABOUT_URL,
            "https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable"):
    check(f"1a allowed: {url[:48]}", raises(ok, url) is None)
for label, url in (("plain http", "http://oauth2.googleapis.com/token"),
                   ("another host", "https://evil.example.com/token"),
                   ("look-alike suffix", "https://oauth2.googleapis.com.evil.com/token"),
                   ("look-alike prefix", "https://evil-oauth2.googleapis.com/token"),
                   ("user info trick", "https://oauth2.googleapis.com@evil.com/token"),
                   ("user info on a good host", "https://user:pw@oauth2.googleapis.com/token"),
                   ("odd port", "https://oauth2.googleapis.com:8443/token"),
                   ("fragment", "https://oauth2.googleapis.com/token#x"),
                   ("accounts.google.com is browser-only", "https://accounts.google.com/o/oauth2/v2/auth"),
                   ("drive.googleapis.com is not allowed", "https://drive.googleapis.com/x"),
                   ("garbage", "not a url"), ("empty", ""), ("bad port", "https://www.googleapis.com:xx/")):
    check(f"1b refused: {label}", raises(ok, url) is not None)

# ---------------------------------------------------------------- 2. request layer
reset()
google.routes["https://www.googleapis.com/redir"] = lambda f, k: FakeResponse(302, b"")
google.routes["https://www.googleapis.com/big"] = lambda f, k: FakeResponse(200, b"x" * (constants.GDRIVE_MAX_RESPONSE + 5))
google.routes["https://www.googleapis.com/text"] = lambda f, k: FakeResponse(200, b"<html>hi</html>")
google.routes["https://www.googleapis.com/list"] = lambda f, k: FakeResponse(200, b"[1,2]")
google.routes["https://www.googleapis.com/empty"] = lambda f, k: FakeResponse(204, b"")
google.routes["https://www.googleapis.com/ok"] = lambda f, k: FakeResponse(200, {"a": 1})
req = gdrive_auth._google_request
check("2a a redirect is refused, not followed", "redirect" in (raises(req, "GET", "https://www.googleapis.com/redir") or ""))
check("2b an oversize answer is dropped", "larger" in (raises(req, "GET", "https://www.googleapis.com/big") or ""))
check("2c a non-JSON answer is refused", "not JSON" in (raises(req, "GET", "https://www.googleapis.com/text") or ""))
check("2d a JSON list is refused", "unexpected shape" in (raises(req, "GET", "https://www.googleapis.com/list") or ""))
check("2e an empty answer is an empty object", req("GET", "https://www.googleapis.com/empty") == (204, {}))
google.calls.clear()
status, body = req("GET", "https://www.googleapis.com/ok", params={"fields": "x"}, bearer=ACCESS1)
kw = google.calls[0][2]
check("2f the call never follows redirects and has both timeouts",
      kw["allow_redirects"] is False and kw["timeout"] == (constants.GDRIVE_CONNECT_TIMEOUT, constants.GDRIVE_READ_TIMEOUT))
check("2g certificate checking is never switched off", "verify" not in kw)
check("2h the bearer header is sent", kw["headers"]["Authorization"] == "Bearer " + ACCESS1)
check("2i a host outside the list is refused before any call", raises(req, "GET", "https://evil.example.com/") is not None
      and len(google.calls) == 1)
import requests  # noqa: E402  (the real exception classes)
google.raise_exc = requests.exceptions.ConnectionError("HTTPSConnectionPool(host='www.googleapis.com'): " + ACCESS1)
text = raises(req, "GET", "https://www.googleapis.com/ok", bearer=ACCESS1) or ""
google.raise_exc = None
check("2j a network failure names its kind but no address or detail", "ConnectionError" in text
      and "googleapis" not in text and not leaked(text), text)

# ---------------------------------------------------------------- 3. client-ID file and settings
reset()
cfg = gdrive_auth._config_dir()
(cfg / "gdrive-client.json").unlink()
check("3a a missing client file says where it should be", "was not found" in (raises(gdrive_auth._load_client) or ""))
write_client(mode=0o644)
check("3b a readable-by-others client file is refused with the fix", "chmod 600" in (raises(gdrive_auth._load_client) or ""))
write_client(mode=0o600)
client = gdrive_auth._load_client()
check("3c a good file loads", client.client_id == CLIENT_ID and client.client_secret == CLIENT_SECRET)
check("3d both values are registered (hidden from output)",
      CLIENT_SECRET not in hardening.redact_secrets("x " + CLIENT_SECRET) and CLIENT_ID not in hardening.redact_secrets(CLIENT_ID))
write_client(json.dumps({"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "auth_uri": "x"}}))
check("3e Google's own downloaded layout works", gdrive_auth._load_client().client_id == CLIENT_ID)
write_client(json.dumps({"client_id": "nope", "client_secret": CLIENT_SECRET}))
check("3f a client_id of the wrong shape is refused", "client_id" in (raises(gdrive_auth._load_client) or ""))
write_client(json.dumps({"client_id": CLIENT_ID, "client_secret": "x"}))
check("3g a client_secret of the wrong shape is refused", "client_secret" in (raises(gdrive_auth._load_client) or ""))
write_client("{not json")
check("3h invalid JSON is refused", "not valid JSON" in (raises(gdrive_auth._load_client) or ""))
write_client(" " * (constants.GDRIVE_SMALL_FILE_MAX + 10))
check("3i an oversize file is refused unread", "larger than expected" in (raises(gdrive_auth._load_client) or ""))
real = _TMP / "real.json"
real.write_text(json.dumps({"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}))
real.chmod(0o600)
(cfg / "gdrive-client.json").unlink()
os.symlink(real, cfg / "gdrive-client.json")
check("3j a symlink as the client file is refused", raises(gdrive_auth._load_client) is not None)
(cfg / "gdrive-client.json").unlink()
(cfg / "gdrive.json").write_text(json.dumps({"client_file": str(real), "future_setting": 1}))
check("3k gdrive.json can name another client file", gdrive_auth._load_client().client_id == CLIENT_ID)
(cfg / "gdrive.json").write_text("{broken")
check("3l a damaged gdrive.json is an error, not 'use defaults'", "cannot be read" in (raises(gdrive_auth._load_client) or ""))
(cfg / "gdrive.json").write_text(json.dumps({"client_file": 5}))
check("3m a client_file that is not text is refused", "must be a path" in (raises(gdrive_auth._load_client) or ""))
(cfg / "gdrive.json").unlink()
write_client()

# ---------------------------------------------------------------- 4. login
os.environ["YTMUSIC_TRACE"] = "1"
err_buf = io.StringIO()
# Section 4 captures stderr to check trace lines; a crash's traceback must still reach the real stderr.
sys.excepthook = lambda kind, value, tb: traceback.print_exception(kind, value, tb, file=sys.__stderr__)
trace_cm = contextlib.redirect_stderr(err_buf)
trace_cm.__enter__()
reset()
opener = browser()
info, err, said = do_login(opener)
query = opener.seen["query"]
check("4a a good sign-in succeeds and shows the account", err is None and info and info.signed_in and info.email == EMAIL, err)
check("4b exactly one permission is asked: drive.file", query["scope"] == [constants.GDRIVE_SCOPE])
check("4c PKCE: S256, and the verifier sent later matches the challenge", query["code_challenge_method"] == ["S256"]
      and query["code_challenge"][0] == base64.urlsafe_b64encode(
          hashlib.sha256(token_route.last_exchange["code_verifier"].encode()).digest()).rstrip(b"=").decode())
check("4d the redirect is 127.0.0.1 only, and the exchange repeats it exactly",
      query["redirect_uri"][0].startswith("http://127.0.0.1:")
      and token_route.last_exchange["redirect_uri"] == query["redirect_uri"][0])
check("4e the code and the client secret went to the token endpoint only",
      token_route.last_exchange["code"] == CODE and token_route.last_exchange["client_secret"] == CLIENT_SECRET)
check("4f offline access with a fresh consent is requested (a refresh token is needed)",
      query["access_type"] == ["offline"] and query["prompt"] == ["consent"])
tok = stored()
check("4g the token is in the keyring with the e-mail, scope and expiry date",
      tok and tok["refresh_token"] == REFRESH and tok["email"] == EMAIL and tok["scope"] == constants.GDRIVE_SCOPE
      and tok["refresh_expires_at"] == clock[0] + 604799)
check("4h the listener is closed afterwards", "error" not in opener.seen and opener.seen.get("status") == 200)
port = int(urlsplit(query["redirect_uri"][0]).port)
import socket  # noqa: E402
with socket.socket() as probe:
    probe.settimeout(0.5)
    check("4i nothing listens on that port any more", probe.connect_ex(("127.0.0.1", port)) != 0)
check("4j every say line is free of tokens", not any(leaked(x) for x in said), str(said)[:300])

# a wrong state, a wrong Host and a stray path are ignored; then the right answer works
reset()


def mixed_browser(url):
    """Send a forged-state callback, a wrong-Host callback and a stray path, then the real answer."""
    query = parse_qs(urlsplit(url).query)
    parts = urlsplit(query["redirect_uri"][0])
    results = []

    def send(target, host=None):
        try:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
            conn.putrequest("GET", target, skip_host=host is not None)
            if host is not None:
                conn.putheader("Host", host)
            conn.endheaders()
            r = conn.getresponse()
            r.read()
            conn.close()
            return r.status
        except OSError:
            return "refused"       # the listener closes once it has the real code (the 5th request)

    def run():
        results.append(send("/?code=FORGED&state=WRONGSTATE"))
        results.append(send(f"/?code=FORGED&state={query['state'][0]}", host="evil.example.com"))
        results.append(send(f"/favicon.ico?code=FORGED&state={query['state'][0]}"))
        results.append(send(f"/?code={CODE}&state={query['state'][0]}"))
        results.append(send(f"/?code=SECOND&state={query['state'][0]}"))
    mixed_browser.results = results
    mixed_browser.thread = threading.Thread(target=run, daemon=True)
    mixed_browser.thread.start()
    return True


info, err, said = do_login(mixed_browser)
# login() returns as soon as it has the real code, which can be before this "browser" has recorded the reply
# to that request (a slow CI Mac lost this race and the suite stopped after 4j). Wait for all five.
mixed_browser.thread.join(15)
check("4k forged state, wrong Host and stray path are each refused (400); the real answer is taken",
      err is None and mixed_browser.results[:4] == [400, 400, 400, 200],
      f"{err} {mixed_browser.results}")
check("4l only the real code was exchanged", token_route.last_exchange["code"] == CODE)

reset()
info, err, said = do_login(browser(error="access_denied"))
check("4m pressing Cancel in the browser stores nothing and says so", info is None and "Cancel" in (err or "")
      and stored() is None, err)
check("4n no token request was made after a refusal", calls_to(constants.GDRIVE_TOKEN_URL) == 0)

reset()
saved_wait = constants.GDRIVE_LOGIN_WAIT
gdrive_auth.GDRIVE_LOGIN_WAIT = 1.0
info, err, said = do_login(lambda url: True)
gdrive_auth.GDRIVE_LOGIN_WAIT = saved_wait
check("4o no answer in time: an error, nothing stored", info is None and "No answer" in (err or "") and stored() is None, err)

reset()
event = threading.Event()
event.set()
info, err, said = do_login(lambda url: True, cancel=event)
check("4p a cancel stops the wait; nothing stored", info is None and "cancelled" in (err or "") and stored() is None, err)

reset()
google.routes[constants.GDRIVE_TOKEN_URL] = lambda f, k: FakeResponse(200, {
    "access_token": ACCESS1, "refresh_token": REFRESH, "expires_in": 3599,
    "scope": constants.GDRIVE_SCOPE + " https://www.googleapis.com/auth/drive"})
info, err, said = do_login(browser())
check("4q a wider grant than drive.file is refused and nothing is stored", info is None and "different permission" in (err or "")
      and stored() is None, err)
check("4r the wrong grant is revoked at once", calls_to(constants.GDRIVE_REVOKE_URL) == 1)

reset()
google.routes[constants.GDRIVE_TOKEN_URL] = lambda f, k: FakeResponse(200, {
    "access_token": ACCESS1, "expires_in": 3599, "scope": constants.GDRIVE_SCOPE})
info, err, said = do_login(browser())
check("4s no refresh token: refused, nothing stored", info is None and "no refresh token" in (err or "") and stored() is None, err)

reset()
google.routes[constants.GDRIVE_TOKEN_URL] = lambda f, k: FakeResponse(400, {"error": "invalid_grant", "error_description": "Bad code " + CODE})
info, err, said = do_login(browser())
check("4t Google refusing the code is an error with Google's code, no secret in it",
      info is None and "invalid_grant" in (err or "") and not leaked(err or ""), err)

reset()
google.routes[constants.GDRIVE_ABOUT_URL] = lambda f, k: FakeResponse(403, {"error": {"message": "no"}})
info, err, said = do_login(browser())
check("4u a failed e-mail lookup does not fail the sign-in", err is None and info.signed_in and info.email == "", err)

reset()
opened = []
keyring.locked = True
info, err, said = do_login(lambda url: opened.append(url) or True)
check("4v a locked keyring stops the sign-in BEFORE the browser opens", info is None and "locked" in (err or "")
      and not opened, err)
keyring.locked = False
(cfg / "gdrive-client.json").unlink()
info, err, said = do_login(lambda url: opened.append(url) or True)
check("4w a missing client file stops it before the browser opens", info is None and "was not found" in (err or "")
      and not opened, err)
write_client()
real_check = gdrive_auth._require_keyring_tools
gdrive_auth._require_keyring_tools = keyring_logins._require_keyring_tools = (
    lambda: (_ for _ in ()).throw(Err("This needs the desktop keyring: (there is no desktop session here).")))
info, err, said = do_login(lambda url: opened.append(url) or True)
gdrive_auth._require_keyring_tools = keyring_logins._require_keyring_tools = real_check
check("4x no keyring at all: a clear message, browser never opened, nothing stored",
      info is None and "desktop keyring" in (err or "") and not opened and not keyring.items, err)

reset()
gdrive_auth.GDRIVE_LOGIN_WAIT = 1.0
info, err, said = do_login(lambda url: False)
gdrive_auth.GDRIVE_LOGIN_WAIT = saved_wait
check("4y when no browser can be opened the address is printed for you",
      any(x.strip().startswith("https://accounts.google.com/") for x in said) and "Open this address" in said[0], str(said)[:200])
check("4z the opener refuses any address that is not Google's sign-in page",
      gdrive_auth._open_in_browser("https://evil.example.com/?x=1") is False and gdrive_auth._open_in_browser("file:///etc/passwd") is False)

# ---------------------------------------------------------------- 5. status
reset()
check("5a not signed in", gdrive_auth.status() == gdrive_auth.SignInInfo(False))
reset(signed_in=True)
info = gdrive_auth.status()
check("5b signed in: e-mail, scope and the lapse date, no token fields",
      info.signed_in and info.email == EMAIL and info.scope == constants.GDRIVE_SCOPE and info.expires_at == 1_000_000.0 + 604799
      and not info.expired and not hasattr(info, "refresh_token"))
check("5c status makes no network call", len(google.calls) == 0)
clock[0] += 604800
check("5d after the lapse date status says expired", gdrive_auth.status().expired)
lines = commands_gdrive._gdrive_status_lines(gdrive_auth.status())
check("5e the lapsed text tells you to sign in again", any("lapsed" in x and "gdrive login" in x for x in lines), str(lines))
check("5f the status text carries no token", not leaked("\n".join(lines)))
keyring.items[next(iter(keyring.items))] = base64.b64encode(b"not json")
check("5g a damaged stored entry is an error, never 'not signed in'", "damaged" in (raises(gdrive_auth.status) or ""))

# ---------------------------------------------------------------- 6. access_token
reset(signed_in=True)
check("6a a valid token is returned with no network call", gdrive_auth.access_token() == ACCESS1 and len(google.calls) == 0)
clock[0] += 3599 - 60
check("6b a token about to end is renewed", gdrive_auth.access_token() == ACCESS2 and token_route.refreshes == 1)
tok = stored()
check("6c the renewed token is stored; the refresh token, e-mail and lapse date are kept",
      tok["access_token"] == ACCESS2 and tok["refresh_token"] == REFRESH and tok["email"] == EMAIL and "refresh_expires_at" in tok)
check("6d the next call uses the stored token (no second refresh)", gdrive_auth.access_token() == ACCESS2 and token_route.refreshes == 1)
check("6e force=True renews anyway (after a 401)", gdrive_auth.access_token(force=True) == ACCESS2 and token_route.refreshes == 2)
form = [c for c in google.calls if c[1] == constants.GDRIVE_TOKEN_URL][-1][2]["data"]
check("6f the refresh request carries the refresh token and client secret in the body only (never a URL or header)",
      form["refresh_token"] == REFRESH and "refresh_token" not in google.calls[-1][1]
      and REFRESH not in str(google.calls[-1][2].get("headers")))
reset(signed_in=True)
clock[0] += 4000
google.routes[constants.GDRIVE_TOKEN_URL] = lambda f, k: FakeResponse(400, {"error": "invalid_grant"})
text = raises(gdrive_auth.access_token) or ""
check("6g invalid_grant: a clear 'sign in again'", "no longer valid" in text and "gdrive login" in text, text)
check("6h ...and the stored entry is left alone", stored() is not None and stored()["refresh_token"] == REFRESH)
reset(signed_in=True)
clock[0] += 604800 + 5
google.calls.clear()
text = raises(gdrive_auth.access_token) or ""
check("6i a lapsed sign-in says so without contacting Google", "no longer valid" in text and not google.calls, text)
reset()
check("6j not signed in: the error says how to sign in", "not signed in" in (raises(gdrive_auth.access_token) or ""))
reset(signed_in=True)
clock[0] += 4000
google.routes[constants.GDRIVE_TOKEN_URL] = lambda f, k: FakeResponse(500, {"error": "backendError"})
text = raises(gdrive_auth.access_token) or ""
check("6k a Google outage is an error that keeps the sign-in", "backendError" in text and stored() is not None, text)

# ---------------------------------------------------------------- 7. logout
reset(signed_in=True)
result = gdrive_auth.logout()
revoke_call = [c for c in google.calls if c[1] == constants.GDRIVE_REVOKE_URL][0]
check("7a logout revokes the refresh token at Google", revoke_call[2]["data"] == {"token": REFRESH})
check("7b ...then deletes it locally", stored() is None and result.was_signed_in and result.revoked)
check("7c the answer carries no token", not leaked(result.note))
reset(signed_in=True)
google.raise_exc = requests.exceptions.ConnectionError("down")
result = gdrive_auth.logout()
google.raise_exc = None
check("7d offline: still deleted locally, and the note tells you how to revoke by hand",
      stored() is None and not result.revoked and "myaccount.google.com" in result.note, result.note)
reset(signed_in=True)
google.routes[constants.GDRIVE_REVOKE_URL] = lambda f, k: FakeResponse(400, {"error": "invalid_token"})
result = gdrive_auth.logout()
check("7e an already-revoked token counts as revoked", result.revoked and stored() is None)
reset(signed_in=True)
keyring.refuse_clear = True
text = raises(gdrive_auth.logout) or ""
check("7f a refused delete is an error, never 'signed out'", text != "" and stored() is not None, text)
reset()
result = gdrive_auth.logout()
check("7g logout when not signed in says so and contacts no one", not result.was_signed_in and not google.calls)

# ---------------------------------------------------------------- 8. nothing secret anywhere
trace_cm.__exit__(None, None, None)
os.environ.pop("YTMUSIC_TRACE", None)
trace_text = err_buf.getvalue()
check("8a the trace output has lines (it was on) and no secret", "[trace]" in trace_text and not leaked(trace_text),
      trace_text[:300])
check("8b the trace says what happened, without addresses", "gdrive_auth.google_call" in trace_text
      and "POST oauth2.googleapis.com -> 200" in trace_text, trace_text[:300])
disk_wo_client = "".join(
    p.read_text(errors="replace") for p in _TMP.rglob("*") if p.is_file() and not p.is_symlink() and p.name != "gdrive-client.json"
    and p.name != "real.json")
check("8c outside the client-ID file nothing secret is on disk", not leaked(disk_wo_client), str(leaked(disk_wo_client)))
check("8d the keyring holds the token only base64-encoded", all(b"ya29" not in v for v in keyring.items.values()) or not keyring.items)

# ---------------------------------------------------------------- 9. command line and window facade
parser = importlib.import_module("ytmusic_cli.cli")._build_parser()
for argv, want in ((["gdrive"], None), (["gdrive", "status"], "status"), (["gdrive", "login"], "login"),
                   (["gdrive", "logout", "--yes"], "logout")):
    ns = parser.parse_args(argv)
    check(f"9a parser: {' '.join(argv)}", ns.command == "gdrive" and ns.gdrive_cmd == want)
check("9b the help topic exists and is listed", "gdrive" in importlib.import_module("ytmusic_cli.help_text").HELP_TOPICS)
reset(signed_in=True)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = commands_gdrive._cmd_gdrive(parser.parse_args(["--json", "gdrive", "status"]), True)
data = json.loads(buf.getvalue())
check("9c status --json is one object with no token", code == 0 and data["signed_in"] and data["email"] == EMAIL
      and not leaked(buf.getvalue()) and "refresh_token" not in data)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    commands_gdrive._cmd_gdrive(parser.parse_args(["gdrive", "status"]), False)
check("9d status prints the account and the permission", EMAIL in buf.getvalue() and "drive.file" in buf.getvalue())
text = raises(commands_gdrive._cmd_gdrive, parser.parse_args(["gdrive", "logout"]), True)
check("9e logout without --yes and without a terminal refuses instead of guessing", "--yes" in (text or ""), text)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    commands_gdrive._cmd_gdrive(parser.parse_args(["gdrive", "logout", "--yes"]), False)
check("9f logout --yes signs out", "Signed out" in buf.getvalue() and stored() is None, buf.getvalue())
services = importlib.import_module("ytmusic_cli.services")
reset(signed_in=True)
lines, usable = services.gdrive_status()
check("9g the window facade shows the same lines and says Drive is usable", usable and any(EMAIL in x for x in lines))
lines, usable = services.gdrive_status()
saved_problem = gdrive_auth.keyring_problem
gdrive_auth.keyring_problem = lambda: "This needs the desktop keyring: (there is no desktop session here)."
lines, usable = services.gdrive_status()
gdrive_auth.keyring_problem = saved_problem
check("9h no keyring: the window gets a plain explanation and greys the buttons", not usable and "desktop keyring" in " ".join(lines))
check("9i the window facade's sign-out text carries no token", not leaked(services.gdrive_logout()))

print()
print("all passed" if not fails else f"{len(fails)} FAILED: " + "; ".join(fails))
sys.exit(len(fails))
