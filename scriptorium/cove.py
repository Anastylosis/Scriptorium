"""Cove REST client. Transport and queries only, no policy.

Tag lookups carry the method names `tags.py` calls on the Stash client, so
tag discovery has no branch for Cove. Ids come back as strings, as Stash's
do: the plan matches request tags by id, and an int that never equals its
string would quietly turn every request into "nothing asked for".
"""

import json
import logging
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

from .opener import OPENER

log = logging.getLogger(__name__)

TESTED_VERSION = "1.8.0"
PER_PAGE = 500


class CoveError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Client:
    def __init__(self, url: str, token: str = "", timeout: int = 60):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def request(self, method, path, body=None):
        if method == "GET":
            # GETs are cached for a second per query string and a write does
            # not evict them, so a read straight after a write can be stale.
            sep = "&" if "?" in path else "?"
            path += f"{sep}_cg={secrets.token_hex(8)}"
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url + path, data=data,
                                     headers=headers, method=method)
        try:
            with OPENER.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            detail = self._redact(e.read().decode(errors="replace"))[:400]
            raise CoveError(f"Cove HTTP {e.code} on {method} {path.split('?')[0]}: "
                            f"{detail}", status=e.code) from None
        return json.loads(raw) if raw.strip() else None

    def _redact(self, text):
        return text.replace(self.token, "[REDACTED]") if self.token else text

    # -- server -----------------------------------------------------------

    def status(self):
        """Version and whether auth is on. Anonymous, so it proves nothing
        about the token."""
        return self.request("GET", "/api/system/status") or {}

    def sample_video(self):
        """One video, or None, through an authenticated endpoint."""
        items, _ = self._page("/api/videos/find", {}, 1, 1, sort="path")
        return items[0] if items else None

    # -- videos -----------------------------------------------------------

    def find_tagged_videos(self, tag_ids):
        """Every video carrying any of these tags, in path order.

        Cove answers an unknown sort key with its default, updated_at, which
        finishing a video changes; `path` is honoured, and keeps a
        directory's videos together the way Stash's queue does.
        """
        crit = {"tagsCriterion": {"value": [int(t) for t in tag_ids],
                                  "modifier": "includes"}}
        return self._all("/api/videos/find", crit, sort="path")

    def find_videos(self, text="", folder="", tag_ids=(), page=1, per_page=PER_PAGE):
        """(videos, how many there are) by Cove's own search, by part of a path,
        and by any of these tags. No captions or tag names, as in any list."""
        crit = {}
        if folder:
            crit["pathCriterion"] = {"value": folder, "modifier": "includes"}
        if tag_ids:
            crit["tagsCriterion"] = {"value": [int(t) for t in tag_ids],
                                     "modifier": "includes"}
        return self._page("/api/videos/find", crit, page, per_page, "path", text)

    def get_video(self, video_id):
        """One video in full, or None if it has gone. List results leave out
        captions and tag names; this has both."""
        try:
            return self.request("GET", f"/api/videos/{int(video_id)}")
        except CoveError as e:
            if e.status == 404:
                return None
            raise

    def add_video_tags(self, video_id, tag_ids):
        """False when the video no longer exists."""
        return self._bulk_tags(video_id, tag_ids, "add")

    def remove_video_tags(self, video_id, tag_ids):
        return self._bulk_tags(video_id, tag_ids, "remove")

    def _bulk_tags(self, video_id, tag_ids, mode):
        return bool(self.change_tags([video_id], tag_ids, mode))

    def change_tags(self, video_ids, tag_ids, mode):
        """How many videos were there to change."""
        # Merged on the server, so a tag added meanwhile is not clobbered.
        # A missing video is {"updated": 0}, not a 404.
        out = self.request("POST", "/api/videos/bulk", {
            "ids": [int(v) for v in video_ids],
            "tagIds": [int(t) for t in tag_ids],
            "tagMode": mode,
        }) or {}
        return out.get("updated") or 0

    def rescan_video(self, video_id):
        """Attach new sidecars and drop removed ones. Runs as a job; the
        answer is only its id."""
        return self.request("POST", f"/api/videos/{int(video_id)}/rescan")

    # -- tags -------------------------------------------------------------

    def find_tags_containing(self, fragment):
        """Tags whose name contains `fragment`, case-insensitively: Cove's
        `name` filter is a substring match."""
        flt = {"name": fragment} if fragment else {}
        return [_tag(t) for t in self._all("/api/tags/find", flt, sort="name")]

    def all_tags(self):
        return self.find_tags_containing("")

    def find_tags_matching(self, pattern):
        """Tags whose name matches the regex, filtered here: Cove has no
        regex filter for tag names. A literal run after the anchor narrows
        the query server-side, so a big library is not listed in full."""
        rx = re.compile(pattern)
        return [t for t in self.find_tags_containing(_literal(pattern))
                if rx.search(t["name"])]

    def find_or_create_tag(self, name):
        found = self._named(name)
        if found is not None:
            return found
        try:
            created = self.request("POST", "/api/tags", {"name": name})
        except CoveError as e:
            if e.status != 409:
                raise
            # Created meanwhile, or taken by another tag's alias: names and
            # aliases share one namespace in Cove.
            found = self._named(name)
            if found is not None:
                return found
            raise CoveError(f"Cove refused to create tag {name!r}: the name is "
                            f"already an alias of another tag. Rename that "
                            f"alias, or set a different tag name.",
                            status=409) from None
        log.info("created tag %s", name)
        return str(created["id"])

    def _named(self, name):
        exact = folded = None
        for t in self.find_tags_containing(name):
            if t["name"] == name:
                exact = t["id"]
            elif folded is None and t["name"].lower() == name.lower():
                folded = t["id"]
        return exact or folded

    # -- paging -----------------------------------------------------------

    def _page(self, path, object_filter, page, per_page, sort, text=""):
        body = {"findFilter": {"page": page, "perPage": per_page,
                               "sort": sort, "direction": "asc",
                               **({"q": text} if text else {})},
                "objectFilter": object_filter}
        out = self.request("POST", path, body) or {}
        return out.get("items") or [], int(out.get("totalCount") or 0)

    def _all(self, path, object_filter, sort):
        out, seen = [], set()
        page = 1
        while True:
            items, total = self._page(path, object_filter, page, PER_PAGE, sort)
            added = 0
            for item in items:
                # A write between pages can shift an item across the boundary.
                if item["id"] not in seen:
                    seen.add(item["id"])
                    out.append(item)
                    added += 1
            # A server that ignores `page` answers the same items forever and
            # the total never falls due, so a page with nothing new ends it.
            if not items or not added or len(out) >= total:
                return out
            page += 1


def _tag(t):
    return {"id": str(t["id"]), "name": t["name"]}


def _literal(pattern):
    """The plain text a regex demands, or "" if it cannot be read off.

    Only the shape tags.py sends, `(?i)^subs:`, needs to be recognised;
    anything cleverer falls back to listing every tag, which is still right.
    """
    rest = pattern.removeprefix("(?i)").removeprefix("^")
    return rest if re.fullmatch(r"[\w: -]+", rest) else ""
