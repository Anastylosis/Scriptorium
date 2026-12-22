"""Looking a video up on MoanSubs before transcribing it.

Matching follows MoanDrop: the server is asked for whole buckets, by a
prefix of the oshash and pieces of the phash, and the real comparison
happens here, so it is not told which release matched.
"""

import json
import logging
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, langs, subtitles
from .opener import OPENER

log = logging.getLogger(__name__)

TIMEOUT = 30
# For a whole reply: TIMEOUT alone lets a trickle of bytes hold the worker.
DEADLINE = 120
MAX_BYTES = 4 << 20
# After a failed request the server is left alone this long, so that an
# outage costs one timeout and not one per video.
PAUSE = 600
MAX_PAUSE = 3600
_CHUNK = 65536
# How sure a match by phash has to be: the same content in another encode.
MAX_DISTANCE = 4
MAX_DELTA_MS = 1000
# A subtitle running this far past the end was made for something else.
MAX_OVERRUN = 20.0
# (shift, mask) of the five phash pieces the server indexes.
_BLOCKS = ((51, 0x1FFF), (38, 0x1FFF), (25, 0x1FFF), (12, 0x1FFF), (0, 0xFFF))
_KINDS = ("default", "sdh", "cc")


def oshash(path):
    """OpenSubtitles' hash, as Stash computes it, or None for a short file."""
    size = Path(path).stat().st_size
    if size < _CHUNK:
        return None
    total = size
    with open(path, "rb") as f:
        for offset in (0, size - _CHUNK):
            f.seek(offset)
            data = f.read(_CHUNK)
            if len(data) != _CHUNK:
                return None
            total += sum(struct.unpack(f"<{_CHUNK // 8}Q", data))
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


def _phash(text):
    """Stash prints it unpadded, so it is only ever compared as a number."""
    try:
        value = int(text, 16)
    except (TypeError, ValueError):
        return None
    return value if 0 <= value < 1 << 64 else None


def _count(track, key):
    value = track.get(key)
    return value if isinstance(value, int) else 0


def _releases_in(reply):
    """The well-formed releases of a lookup reply, whatever else is in it."""
    results = reply.get("results") if isinstance(reply, dict) else None
    for bucket in results.values() if isinstance(results, dict) else ():
        for r in bucket if isinstance(bucket, list) else ():
            if (isinstance(r, dict) and isinstance(r.get("id"), int)
                    and isinstance(r.get("tracks"), list)):
                yield r


class MoanSubs:
    def __init__(self, cfg, now=time.monotonic, on_health=None):
        self.cfg = cfg
        self._health = on_health or (lambda ok, detail="": None)
        self._now = now
        self._quiet_until = 0.0

    @property
    def enabled(self):
        return self.cfg.mode != "off"

    def _request(self, path, body=None):
        headers = {"User-Agent": f"scriptorium/{__version__}",
                   "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.cfg.url + path, data=data,
                                     headers=headers)
        with OPENER.open(req, timeout=TIMEOUT) as r:
            raw, until = bytearray(), time.monotonic() + DEADLINE
            while chunk := r.read1(_CHUNK):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    raise ValueError("the reply is too large")
                if time.monotonic() > until:
                    raise TimeoutError("the reply took too long")
        return json.loads(raw)

    def _guarded(self, what, call, gone=()):
        """`call()`, or None. A lookup is a shortcut: failing it only means
        the video is transcribed as usual. `gone` are the HTTP codes that say
        something about this one request, not about the server."""
        if self._now() < self._quiet_until:
            return None
        try:
            reply = call()
            self._health(True)
            return reply
        except Exception as e:
            if getattr(e, "code", None) in gone:
                self._health(True)
                log.info("  could not %s MoanSubs: %s", what, e)
                return None
            pause = PAUSE
            asked = (getattr(e, "headers", None) or {}).get("Retry-After") or ""
            if asked.isdecimal():
                pause = min(int(asked), MAX_PAUSE)
            log.warning("  could not %s MoanSubs (%s); not asking again for "
                        "%d s", what, e, pause)
            self._quiet_until = self._now() + pause
            self._health(False, str(e))
            return None

    def releases(self, path, duration, prints=None):
        """The releases that are this video.

        `prints` are the hashes the library holds. Its phash is used only if
        its oshash is the file's own: a video replaced since the last scan
        would otherwise be given the old one's subtitle."""
        prints = prints or {}
        try:
            mine = oshash(path)
        except OSError as e:
            log.info("  could not hash %s: %s", path, e)
            return []
        if mine is None:
            return []
        phash = None
        if (prints.get("oshash") or "").lower() == mine and duration > 0:
            phash = _phash(prints.get("phash"))
        body = {"oshash_prefixes": [mine[:5]]}
        if phash is not None:
            body["phash_blocks"] = [
                {"block": n, "val": f"{phash >> shift & mask:x}"}
                for n, (shift, mask) in enumerate(_BLOCKS)]
        reply = self._guarded("search", lambda: self._request(
            "/api/v1/lookup/batch", body))
        exact, near = {}, {}
        for r in _releases_in(reply):
            if r.get("oshash") == mine:
                exact[r["id"]] = r
                continue
            theirs, ms = _phash(r.get("phash")), r.get("duration_ms")
            if phash is None or theirs is None or not isinstance(ms, int):
                continue
            wanted = round(duration * 1000)
            if ((phash ^ theirs).bit_count() <= MAX_DISTANCE
                    and wanted - MAX_DELTA_MS <= ms <= wanted + MAX_DELTA_MS):
                near[r["id"]] = r
        return [*exact.values(), *near.values()]

    def pick(self, releases, lang):
        """The best track in `lang`, or None. An exact file comes first, then
        a human's work, then what others thought of it."""
        found = []
        for rank, release in enumerate(releases):
            for t in release["tracks"]:
                if not isinstance(t, dict):
                    continue
                base = str(t.get("lang") or "").split("-")[0].lower()
                if (not base or not isinstance(t.get("id"), int)
                        or not langs.same_language(base, lang)
                        or t.get("kind", "default") not in _KINDS
                        or (t.get("generated") and self.cfg.mode != "any")):
                    continue
                liked = _count(t, "up") - _count(t, "down")
                fits = _count(t, "fits") - _count(t, "misfits")
                # Reported as wrong or out of step by more people than not.
                if liked < 0 or fits < 0:
                    continue
                found.append(((bool(t.get("generated")), rank,
                               _KINDS.index(t.get("kind", "default")),
                               -liked, -fits, t["id"]), t))
        return min(found, key=lambda f: f[0])[1] if found else None

    def fetch(self, track, duration):
        """The track's cues, or None if it cannot be used."""
        reply = self._guarded("download from", lambda: self._request(
            f"/api/v1/subtitles/{track['id']}"), gone=(404, 410))
        body = reply.get("body") if isinstance(reply, dict) else None
        cues = subtitles.parse(body) if isinstance(body, str) else []
        if not cues:
            return None
        if duration > 0 and cues[-1][0] > duration + MAX_OVERRUN:
            log.info("  MoanSubs track %s runs past the end of this video, "
                     "not using it", track["id"])
            return None
        return cues
