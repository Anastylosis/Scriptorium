"""Shared worker state, and the HTTP server that shows and controls it."""

import base64
import hmac
import json
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

from . import __version__, page
from .logsetup import redact

MAX_FORM = 4096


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


def make_handler(store, ring, control, history=None, cfg=None):
    password = cfg.server.password if cfg else ""

    class Handler(BaseHTTPRequestHandler):
        # A client that stops sending must not hold its thread forever.
        timeout = 30

        def _send(self, code, payload, ctype, cache="no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'")
            self.end_headers()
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

        def do_GET(self):
            url = urlsplit(self.path)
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
                entries = history.recent() if history else []
                self._send(200, _bytes(entries), _JSON)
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


def serve(store, ring, control, host, port, history=None, cfg=None):
    srv = ThreadingHTTPServer((host, port),
                              make_handler(store, ring, control, history, cfg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
