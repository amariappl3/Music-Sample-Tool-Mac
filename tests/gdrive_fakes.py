"""tests/gdrive_fakes.py: the in-memory Google Drive and response stand-ins shared by the Drive tests.

Not a test itself. FakeDrive answers the calls gdrive_client.py makes (folder and name queries, resumable
sessions with 308 "send more", trash) and doubles as the requests.Session replacement
(gdrive_auth._session = lambda: drive). Standard library only, so it can be imported before HOME is changed.
"""
import hashlib
import json
import re
from urllib.parse import parse_qs, urlsplit


class FakeResponse:
    """What requests returns."""

    def __init__(self, status, body=None, headers=None):
        self.status_code = status
        self._body = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        self.headers = headers or {}

    def iter_content(self, size):
        for i in range(0, len(self._body), size):
            yield self._body[i:i + size]

    def close(self):
        pass


class FakeDrive:
    """An in-memory Drive: files, folders, resumable sessions. Also the stand-in for requests.Session."""

    def __init__(self):
        self.files, self.sessions, self.calls, self.script = {}, {}, [], []
        self.next_id, self.in_flight, self.max_in_flight = 1, 0, 0
        self.on_put = None            # hook(session, data) called for each part
        self.bad_md5 = False
        self.location_host = "www.googleapis.com"
        self.short_range = False      # answer 308 with fewer bytes than were sent, once

    def new_id(self, prefix):
        self.next_id += 1
        return f"{prefix}{self.next_id:030d}"

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        for i, (match, response) in enumerate(self.script):
            if match(method, url, kw):
                self.script.pop(i)
                if isinstance(response, Exception):
                    raise response
                return response
        return self.route(method, url, kw)

    def route(self, method, url, kw):
        parts = urlsplit(url)
        path, params = parts.path, kw.get("params") or {}
        if path == "/upload/drive/v3/files" and method == "POST":
            body = kw["json"]
            sid = "CANARYuploadID-" + self.new_id("")[-16:]
            self.sessions[sid] = {"name": body["name"], "parents": body["parents"], "data": bytearray(),
                                  "size": int(kw["headers"]["X-Upload-Content-Length"])}
            return FakeResponse(200, {}, {"Location": f"https://{self.location_host}/upload/drive/v3/files?uploadType=resumable&upload_id={sid}"})
        if path == "/upload/drive/v3/files" and method == "PUT":
            sid = parse_qs(parts.query)["upload_id"][0]
            session = self.sessions[sid]
            data = kw["data"]
            start = int(re.match(r"bytes (\d+)-", kw["headers"]["Content-Range"]).group(1))
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                if self.on_put:
                    self.on_put(session, data)
                session["data"][start:start + len(data)] = data
            finally:
                self.in_flight -= 1
            got = len(session["data"])
            if got < session["size"]:
                held = got - 1
                if self.short_range and got > 10:
                    self.short_range = False
                    held = got // 2
                return FakeResponse(308, None, {"Range": f"bytes=0-{held}"})
            fid = self.new_id("F")
            md5 = hashlib.md5(bytes(session["data"])).hexdigest()
            self.files[fid] = {"name": session["name"], "parents": session["parents"], "trashed": False,
                               "data": bytes(session["data"]), "mimeType": "audio/x"}
            return FakeResponse(200, {"id": fid, "name": session["name"], "size": str(got),
                                      "md5Checksum": ("0" * 32) if self.bad_md5 else md5})
        if path == "/drive/v3/files" and method == "GET":
            return FakeResponse(200, {"files": self.query(params["q"])})
        if path == "/drive/v3/files" and method == "POST":
            body = kw["json"]
            fid = self.new_id("D")
            self.files[fid] = {"name": body["name"], "parents": body["parents"], "trashed": False, "data": b"",
                               "mimeType": body["mimeType"]}
            return FakeResponse(200, {"id": fid})
        m = re.fullmatch(r"/drive/v3/files/([A-Za-z0-9_-]+)", path)
        if m and method == "GET":
            f = self.files.get(m.group(1))
            if f is None:
                return FakeResponse(404, {"error": {"errors": [{"reason": "notFound"}], "message": "not found"}})
            return FakeResponse(200, {"id": m.group(1), "mimeType": f["mimeType"], "trashed": f["trashed"],
                                      "size": str(len(f["data"])), "md5Checksum": hashlib.md5(f["data"]).hexdigest()})
        if m and method == "PATCH":
            self.files[m.group(1)]["trashed"] = bool(kw["json"].get("trashed"))
            return FakeResponse(200, {"id": m.group(1)})
        return FakeResponse(404, {"error": {"message": "no route"}})

    def query(self, q):
        """A tiny Drive query evaluator for the templates the client uses."""
        assert "trashed=false" in q, "every query must exclude the trash"
        name = re.search(r"name='((?:[^'\\]|\\.)*)'", q)
        name = re.sub(r"\\(.)", r"\1", name.group(1)) if name else None
        parent = re.search(r"'([A-Za-z0-9_-]+)' in parents", q)
        folder_only = "application/vnd.google-apps.folder" in q
        out = []
        for fid, f in self.files.items():
            if f["trashed"] or (name is not None and f["name"] != name):
                continue
            if parent and parent.group(1) not in f["parents"]:
                continue
            if folder_only != (f["mimeType"] == "application/vnd.google-apps.folder") and folder_only:
                continue
            out.append({"id": fid, "name": f["name"]})
        return out

    def uploads(self):
        return [f for f in self.files.values() if f["mimeType"] != "application/vnd.google-apps.folder"]

    def calls_matching(self, method, fragment):
        return [c for c in self.calls if c[0] == method and fragment in c[1]]


def status_is(code, reason=None, headers=None):
    """A scripted response for the next call."""
    body = {"error": {"errors": [{"reason": reason}] if reason else [], "message": "x"}}
    return FakeResponse(code, body, headers)


def next_call(method=None, fragment=""):
    """Match the next call of a kind (for the retry script)."""
    return lambda m, u, k: (method is None or m == method) and fragment in u
