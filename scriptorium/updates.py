"""Tells the operator when a newer release exists. Never acts on it."""

import json
import logging
import re
import threading
import urllib.request

from . import __version__

log = logging.getLogger(__name__)

API = "https://api.github.com/repos/Anastylosis/Scriptorium/releases/latest"
RELEASES = "https://github.com/Anastylosis/Scriptorium/releases"
FIRST_DELAY = 60
INTERVAL = 24 * 3600
TIMEOUT = 10

_VERSION = re.compile(
    r"v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?")


def _parse(raw):
    m = _VERSION.fullmatch((raw or "").strip())
    if not m:
        return None
    pre = m.group(4)
    return tuple(int(m.group(i)) for i in (1, 2, 3)), pre.split(".") if pre else None


def _pre_key(ident):
    # Numeric identifiers sort below alphanumeric ones.
    return (0, int(ident), "") if ident.isdigit() else (1, 0, ident)


def compare(a, b):
    """-1, 0 or 1 by semver precedence; None when either is not a version."""
    pa, pb = _parse(a), _parse(b)
    if pa is None or pb is None:
        return None
    (ca, ra), (cb, rb) = pa, pb
    if ca != cb:
        return -1 if ca < cb else 1
    if ra is None or rb is None:
        # A release outranks any pre-release of the same core.
        return (rb is not None) - (ra is not None) if ra != rb else 0
    ka, kb = [_pre_key(i) for i in ra], [_pre_key(i) for i in rb]
    return (ka > kb) - (ka < kb)


def fetch_latest():
    req = urllib.request.Request(API, headers={
        "User-Agent": f"scriptorium/{__version__}",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        data = json.load(resp)
    url = data.get("html_url") or ""
    # The page renders this as a link, so only a GitHub one is trusted.
    if not url.startswith("https://github.com/"):
        url = RELEASES
    return data["tag_name"], url


class Checker:
    def __init__(self, store, version, enabled=True, fetch=fetch_latest):
        self.store = store
        self.version = version
        self.enabled = enabled
        self.fetch = fetch
        self._announced = None

    def check(self):
        """One lookup. Returns the newer release, or None."""
        if not self.enabled or self.version == "0.0.0":
            return None
        try:
            tag, url = self.fetch()
        except Exception as e:
            log.debug("update check failed: %s", e)
            return None
        # A build ahead of the latest release is not an update.
        if compare(tag, self.version) != 1:
            self.store.update(update=None)
            return None
        latest = tag.removeprefix("v")
        self.store.update(update={"version": latest, "url": url})
        if self._announced != latest:
            self._announced = latest
            log.info("Scriptorium v%s is available (running v%s): %s",
                     latest, self.version, url)
        return latest

    def start(self, first_delay=FIRST_DELAY, interval=INTERVAL):
        if not self.enabled or self.version == "0.0.0":
            return None
        stop = threading.Event()

        def loop():
            wait = first_delay
            while not stop.wait(wait):
                self.check()
                wait = interval

        t = threading.Thread(target=loop, name="update-check", daemon=True)
        t.start()
        return t
