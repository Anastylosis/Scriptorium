"""Redirects must not carry credentials to another host or port."""

import http.server
import threading
import urllib.error
import urllib.request

import pytest

from scriptorium.opener import OPENER


@pytest.fixture
def serve():
    servers = []

    def start(respond):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                respond(self)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_port}"

    yield start
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def _redirect_to(location):
    def respond(h):
        h.send_response(301)
        h.send_header("Location", location)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return respond


def _ok(body=b"ok"):
    def respond(h):
        h.send_response(200)
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)
    return respond


def test_a_redirect_to_another_port_is_not_followed_with_the_key(serve):
    hits = []

    def other(h):
        hits.append(h.headers.get("ApiKey"))
        _ok()(h)

    elsewhere = serve(other)
    origin = serve(_redirect_to(elsewhere + "/x"))
    req = urllib.request.Request(origin + "/graphql",
                                 headers={"ApiKey": "secret"})
    with pytest.raises(urllib.error.HTTPError) as exc:
        OPENER.open(req, timeout=5)
    assert exc.value.code == 301
    assert hits == []


def test_a_redirect_on_the_same_endpoint_is_followed(serve):
    def respond(h):
        if h.path == "/a":
            _redirect_to("/b")(h)
        else:
            _ok(b"moved")(h)

    origin = serve(respond)
    with OPENER.open(origin + "/a", timeout=5) as resp:
        assert resp.read() == b"moved"
