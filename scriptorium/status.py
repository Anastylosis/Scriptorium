"""Shared worker state, and the HTTP server that shows and controls it."""

import base64
import hmac
import io
import ipaddress
import json
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import __version__, page, settings
from .history import KEEP, SHOWN
from .logsetup import redact

MAX_FORM = 4096
# Requests served at once, and the seconds each has to arrive. The page shares
# the worker's process, and with it the limit on open files.
MAX_CONNECTIONS = 32
REQUEST_SECONDS = 30


class Store:
    """Worker state, readable from the HTTP thread.

    Owns its own lock. Never log while holding it, and never read it from a
    logging handler — either would deadlock the worker against a request.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._completed = deque(maxlen=25)
        self._state = {
            "started": time.time(),
            "library": "",          # stash | cove | folder
            "status": "starting",   # starting | idle | working | paused | error
            "queue": 0,
            # Held back for another try, not counted in queue.
            "retry_waiting": 0,
            # The first scenes in line, and those held back, with why and when.
            "upcoming": [],
            "held": [],
            "held_count": 0,
            # service -> {"ok", "detail", "at"} from the last time it was used
            "health": {},
            "scene": None,
            "scene_id": None,
            "stage": None,
            "source_lang": None,
            "lang_confidence": None,
            "duration": 0.0,
            "position": 0.0,
            "target": None,
            "targets": [],
            "started_scene": None,
            "next_poll": None,
            "request_tags": [],
            # How a library says work arrives, when it is not tags in Stash.
            "waiting_hint": None,
            "poll_note": None,
            # {"version", "url"} once a newer release is known.
            "update": None,
            "version": __version__,
        }

    def update(self, **kw):
        with self._lock:
            self._state.update(kw)

    def health(self, service, ok, detail=""):
        seen = {"ok": ok, "detail": redact(detail)[:300],
                "at": time.time()}
        with self._lock:
            # A new dict: snapshot() hands the old one to the HTTP thread.
            self._state["health"] = {**self._state["health"], service: seen}

    def add_completed(self, what):
        with self._lock:
            self._completed.append({"at": time.time(), "what": what})

    def snapshot(self):
        with self._lock:
            snap = dict(self._state)
            snap["completed"] = list(self._completed)
            return snap


_ASSETS = {"/app.js": (page.WEB / "app.js", "text/javascript"),
           "/style.css": (page.WEB / "style.css", "text/css")}
# With an extra slash the page's relative links break, which also have to work
# behind a proxy that serves it under a path.
_REDIRECTS = {"/status/": "../status", "/settings/": "../settings"}
_HTML = "text/html; charset=utf-8"
_JSON = "application/json"


def _bytes(obj):
    return json.dumps(obj, default=str).encode()


class _Timed(io.RawIOBase):
    """What a client sends, within one deadline: a timeout per read lets one
    byte every few seconds hold a connection forever."""

    def __init__(self, sock, seconds):
        self._sock, self._seconds = sock, seconds
        self._end = time.monotonic() + seconds

    def readable(self):
        return True

    def readinto(self, buf):
        left = self._end - time.monotonic()
        if left <= 0:
            raise TimeoutError("the request took too long to arrive")
        self._sock.settimeout(left)
        try:
            return self._sock.recv_into(buf)
        finally:
            self._sock.settimeout(self._seconds)     # for the answer


def _history(history, query, dry_run):
    """The latest entries, each with the key that /retry takes, and whether it
    would: "possible", "asked" already, or null."""
    if not history:
        return []
    limit = query.get("limit", "")
    limit = int(limit) if limit.isascii() and limit.isdigit() and len(limit) < 9 else SHOWN
    can = {"retry": "possible", "asked": "asked"}
    return [{**entry, "key": key, "retry": None if dry_run else can.get(state)}
            for entry, key, state in history.search()[:min(limit, KEEP)]]


def _settings(cfg):
    return [{"group": group, "name": name, "value": value, "changed": changed}
            for group, rows in settings.groups(cfg) for name, value, changed in rows]


def make_handler(store, ring, control, history=None, cfg=None):
    password = cfg.server.password if cfg else ""

    class Handler(BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS

        def setup(self):
            super().setup()
            self.rfile.close()
            self.rfile = io.BufferedReader(_Timed(self.connection, self.timeout))

        def _send(self, code, payload, ctype, cache="no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
                             "frame-ancestors 'self'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)

        def _known(self):
            """Whether the request carries the password, when there is one.
            Any user name will do."""
            if not password:
                return True
            scheme, _, given = (self.headers.get("Authorization") or "").partition(" ")
            if scheme.lower() == "basic":
                try:
                    given = base64.b64decode(given, validate=True).partition(b":")[2]
                except ValueError:
                    given = b""
                if hmac.compare_digest(given, password.encode()):
                    return True
                time.sleep(1)            # a guess, not a first visit
            self.send_response(401)
            self.send_header("WWW-Authenticate",
                             'Basic realm="Scriptorium", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            try:
                url = urlsplit(self.path)
            except ValueError:
                self.send_error(400)
                return
            path = url.path.rstrip("/")
            # For the container's health check, which has no password.
            if path == "/healthz":
                self._send(200, b"ok\n", "text/plain")
                return
            if not self._known():
                return
            query = dict(parse_qsl(url.query))
            if url.path in _REDIRECTS:
                self.send_response(302)
                self.send_header("Location", _REDIRECTS[url.path]
                                 + (f"?{urlencode(query)}" if query else ""))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in ("", "/status"):
                body = page.render(store, ring, control.paused, history, query)
                self._send(200, body.encode("utf-8", "backslashreplace"), _HTML)
            elif path == "/live":
                parts = page.parts(store, ring, control.paused, history, query)
                self._send(200, _bytes({"version": __version__, "parts": parts}),
                           _JSON)
            elif path == "/settings" and cfg:
                self._send(200, page.render_settings(store, cfg).encode(
                    "utf-8", "backslashreplace"), _HTML)
            elif path == "/live/settings" and cfg:
                self._send(200, _bytes({"version": __version__,
                                        "parts": page.settings_parts(store, cfg)}),
                           _JSON)
            elif path in _ASSETS:
                file, ctype = _ASSETS[path]
                self._send(200, file.read_bytes(), ctype + "; charset=utf-8",
                           "max-age=31536000, immutable")
            elif path == "/json":
                snap = store.snapshot()
                snap["paused"] = control.paused
                self._send(200, _bytes(snap), _JSON)
            elif path == "/history":
                self._send(200, _bytes(_history(
                    history, query, cfg and cfg.run.dry_run)), _JSON)
            elif path == "/settings.json" and cfg:
                self._send(200, _bytes({"settings": _settings(cfg)}), _JSON)
            elif path == "/log":
                self._send(200, _bytes({"lines": ring.lines()}), _JSON)
            else:
                self.send_error(404)

        def _form(self):
            length = self.headers.get("Content-Length") or "0"
            if not length.isdecimal() or int(length) > MAX_FORM:
                return {}
            return dict(parse_qsl(self.rfile.read(int(length)).decode(
                "utf-8", "replace")))

        def do_POST(self):
            if not self._known():
                return
            path = self.path.rstrip("/")
            # A cross-site POST could make someone else's browser drive this
            # worker; a password does not help, the browser sends it along.
            site = self.headers.get("Sec-Fetch-Site")
            if site not in (None, "same-origin", "none"):
                self.send_error(403, "cross-site requests are not accepted")
                return
            # Browsers send Sec-Fetch-Site only to HTTPS and localhost, which
            # http://nas:8088 is neither; Origin comes with every POST.
            # X-Forwarded-Host is for a proxy that rewrites Host: a page on
            # another site cannot set it.
            origin = self.headers.get("Origin")
            if origin is not None and urlsplit(origin).netloc.lower() not in {
                    name.strip().lower() for h in ("Host", "X-Forwarded-Host")
                    for name in (self.headers.get(h) or "").split(",")} - {""}:
                self.send_error(403, "cross-site requests are not accepted")
                return
            if path == "/poll":
                note = control.request_poll()
            elif path == "/pause":
                note = control.pause()
            elif path == "/resume":
                note = control.resume()
            elif path == "/retry" and cfg and cfg.run.dry_run:
                self.send_error(409, "this is a dry run, nothing is tried again")
                return
            elif path == "/retry":
                entry = history and history.ask_again(self._form().get("key", ""))
                if not entry:
                    self.send_error(409, "nothing to try again")
                    return
                note = control.request_retry(entry)
            else:
                self.send_error(404)
                return
            store.update(poll_note=note)
            if "application/json" in (self.headers.get("Accept") or ""):
                self._send(200, _bytes({"ok": True, "note": note}), _JSON)
            else:
                # 303 so the meta-refresh on the status page cannot re-fire it.
                self.send_response(303)
                self.send_header("Location", "./")
                self.send_header("Content-Length", "0")
                self.end_headers()

        def log_message(self, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    def __init__(self, address, handler):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        self._free = threading.BoundedSemaphore(MAX_CONNECTIONS)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self._free.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._free.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()


def unprotected(server) -> bool:
    """Whether other computers may open the page without a password. How a
    container's port is published cannot be seen from inside it."""
    if server.password:
        return False
    try:
        return not ipaddress.ip_address(server.host).is_loopback
    except ValueError:
        return server.host.lower() != "localhost"


def serve(store, ring, control, host, port, history=None, cfg=None):
    srv = Server((host, port), make_handler(store, ring, control, history, cfg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
