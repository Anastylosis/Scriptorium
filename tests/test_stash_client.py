import io
import urllib.error

import pytest

from scriptorium.opener import OPENER
from scriptorium.stash import Client, StashError


def test_a_non_utf8_error_body_is_reported_not_crashed_on(monkeypatch):
    # A proxy's error page in Latin-1 used to raise UnicodeDecodeError out of
    # the client, past the StashError the caller handles.
    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {},
                                     io.BytesIO(b"gateway \xff\xfe down"))
    monkeypatch.setattr(OPENER, "open", fail)
    with pytest.raises(StashError, match="Stash HTTP 502: gateway"):
        Client("http://stash.invalid").execute("{ ping }")


def test_a_non_utf8_reply_does_not_fail_the_poll(monkeypatch):
    monkeypatch.setattr(OPENER, "open", lambda req, timeout=None: io.BytesIO(
        b'{"data": {"title": "caf\xe9"}}'))
    assert Client("http://stash.invalid").execute("{ x }") == {"title": "caf\ufffd"}
