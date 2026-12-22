"""The newer-release notice: comparison rules, when the lookup is skipped, and
what the page shows. No network; the fetch is a fake."""

import io
import logging

import pytest

from scriptorium import status, updates
from scriptorium.page import render

URL = "https://github.com/Anastylosis/Scriptorium/releases/tag/v0.10.0"


@pytest.mark.parametrize("a,b,want", [
    ("v0.10.0", "0.9.0", 1),        # numeric, not lexical
    ("0.9.0", "v0.10.0", -1),
    ("v1.2.3", "1.2.3", 0),
    ("1.2.3-rc1", "1.2.3", -1),     # a pre-release trails its release
    ("1.2.3", "1.2.3-rc1", 1),
    ("1.2.3-rc.2", "1.2.3-rc.10", -1),
    ("1.2.3-alpha", "1.2.3-1", 1),
    ("1.2.3+build5", "1.2.3", 0),
    ("1.2.4-rc1", "1.2.3", 1),
])
def test_compare_follows_semver(a, b, want):
    assert updates.compare(a, b) == want


@pytest.mark.parametrize("odd", ["", "main", "v1.2", "nightly-2026", None])
def test_compare_refuses_what_is_not_a_version(odd):
    assert updates.compare(odd, "1.0.0") is None
    assert updates.compare("1.0.0", odd) is None


def checker(latest, version="0.9.0", enabled=True, calls=None):
    def fetch():
        if calls is not None:
            calls.append(1)
        if isinstance(latest, Exception):
            raise latest
        return latest
    return updates.Checker(status.Store(), version, enabled, fetch)


def test_a_newer_release_is_stored_and_logged_once(caplog):
    c = checker(("v0.10.0", URL))
    with caplog.at_level(logging.INFO):
        assert c.check() == "0.10.0"
        assert c.check() == "0.10.0"
    assert c.store.snapshot()["update"] == {"version": "0.10.0", "url": URL}
    lines = [r.getMessage() for r in caplog.records if "available" in r.getMessage()]
    assert lines == [f"Scriptorium v0.10.0 is available (running v0.9.0): {URL}"]


def test_a_newer_one_after_that_is_announced_again(caplog):
    c = checker(("v0.10.0", URL))
    c.check()
    c.fetch = lambda: ("v0.11.0", URL)
    with caplog.at_level(logging.INFO):
        c.check()
    assert "v0.11.0 is available" in caplog.text


@pytest.mark.parametrize("version,tag", [
    ("0.10.0", "v0.10.0"),   # up to date
    ("0.11.0", "v0.10.0"),   # a build ahead of the latest release
    ("0.9.0", "weekly"),     # odd tag
])
def test_nothing_is_reported_unless_the_release_is_newer(version, tag):
    c = checker((tag, URL), version=version)
    assert c.check() is None
    assert c.store.snapshot()["update"] is None


def test_dev_builds_never_call_out():
    calls = []
    c = checker(("v9.9.9", URL), version="0.0.0", calls=calls)
    assert c.check() is None
    assert c.start() is None
    assert calls == []


def test_opt_out_never_calls_out():
    calls = []
    c = checker(("v9.9.9", URL), enabled=False, calls=calls)
    assert c.check() is None
    assert c.start() is None
    assert calls == []


@pytest.mark.parametrize("err", [OSError("no route"), ValueError("bad json"),
                                 KeyError("tag_name")])
def test_a_failed_lookup_is_swallowed(err, caplog):
    c = checker(err)
    with caplog.at_level(logging.INFO):
        assert c.check() is None
    assert c.store.snapshot()["update"] is None
    assert not caplog.records


def test_the_background_thread_checks_then_stops_with_the_process():
    calls = []
    c = checker(("v0.10.0", URL), calls=calls)
    t = c.start(first_delay=0, interval=3600)
    assert t.daemon
    t.join(1)
    for _ in range(100):
        if calls:
            break
        t.join(0.01)
    assert calls


class Ring:
    def lines(self):
        return []


def test_the_page_shows_the_notice_when_set():
    store = status.Store()
    store.update(update={"version": "0.10.0", "url": URL})
    page = render(store, Ring())
    assert "v0.10.0 is available" in page
    assert f'href="{URL}"' in page


def test_the_page_is_quiet_when_unset():
    page = render(status.Store(), Ring())
    assert "is available" not in page
    assert status.Store().snapshot()["update"] is None


def test_a_link_to_anywhere_else_is_not_trusted(monkeypatch):
    body = b'{"tag_name": "v0.10.0", "html_url": "https://evil.test/x"}'
    monkeypatch.setattr(updates.urllib.request, "urlopen",
                        lambda req, timeout: io.BytesIO(body))
    assert updates.fetch_latest() == ("v0.10.0", updates.RELEASES)
