"""Stash GraphQL client. Transport and queries only, no policy."""

import json
import logging
import re
import urllib.error
import urllib.request

from .opener import OPENER

log = logging.getLogger(__name__)

SCENE_FIELDS = "id title files { path duration } tags { id name }"
CAPTION_FIELDS = "captions { language_code caption_type }"


class StashError(RuntimeError):
    pass


class Client:
    def __init__(self, url: str, api_key: str = "", timeout: int = 60):
        self.url = url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        # Assumed absent until probed: asking for a field this Stash does not
        # have fails the whole query, not just that field.
        self.supports_captions = False
        # Optional scene fields this Stash has been seen to answer.
        self.extra_fields = []
        # Dropped to "id" if this Stash rejects it; see find_tagged_scenes.
        self.scene_sort = "path"

    def execute(self, query, variables=None):
        payload = json.dumps({"query": query, "variables": variables or {}}).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["ApiKey"] = self.api_key
        req = urllib.request.Request(f"{self.url}/graphql", data=payload, headers=headers)
        try:
            with OPENER.open(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode(errors="replace"))
        except urllib.error.HTTPError as e:
            raise StashError(f"Stash HTTP {e.code}: "
                             f"{self._redact(e.read().decode(errors='replace'))[:400]}") from None
        if body.get("errors"):
            raise StashError(self._redact(f"Stash GraphQL error: {body['errors']}"))
        return body["data"]

    def _redact(self, text):
        return text.replace(self.api_key, "[REDACTED]") if self.api_key else text

    def find_or_create_tag(self, name):
        data = self.execute(
            """query($n: String!) {
                 findTags(tag_filter: {name: {value: $n, modifier: EQUALS}},
                          filter: {per_page: -1}) { tags { id name } }
               }""",
            {"n": name},
        )
        for t in data["findTags"]["tags"]:
            if t["name"].lower() == name.lower():
                return t["id"]
        data = self.execute(
            "mutation($i: TagCreateInput!) { tagCreate(input: $i) { id name } }",
            {"i": {"name": name}},
        )
        log.info("created tag %s", name)
        return data["tagCreate"]["id"]

    def find_tags_matching(self, pattern):
        data = self.execute(
            """query($p: String!) {
                 findTags(tag_filter: {name: {value: $p, modifier: MATCHES_REGEX}},
                          filter: {per_page: -1}) { tags { id name } }
               }""",
            {"p": pattern},
        )
        return data["findTags"]["tags"]

    def all_tags(self):
        data = self.execute(
            "query { findTags(filter: {per_page: -1}) { tags { id name } } }")
        return data["findTags"]["tags"]

    def probe_captions(self):
        """Find out whether this Stash exposes Scene.captions.

        Stash's schema shifts between releases and an unknown field makes the
        entire scene query fail, so this is asked once, cheaply, rather than
        discovered when the queue is first read.
        """
        why = self._lacks(CAPTION_FIELDS)
        self.supports_captions = why is None
        if why:
            log.info("this Stash does not expose Scene.captions (%s); falling "
                     "back to checking the filesystem only", why)
        return self.supports_captions

    def want(self, fields):
        """Read these scene fields with the queue, if this Stash has them."""
        why = self._lacks(fields)
        if why:
            log.warning("this Stash does not answer `%s` (%s); going on "
                        "without it", fields, why)
        elif fields not in self.extra_fields:
            self.extra_fields.append(fields)
        return why is None

    def _lacks(self, fields):
        """Why this Stash will not answer these scene fields, or None."""
        try:
            self.execute("query { findScenes(filter: {per_page: 1}) "
                         "{ scenes { " + fields + " } } }")
            return None
        except StashError as e:
            # Only a Stash that answers the same query without the field has
            # shown it lacks it; anything else is an outage, and deciding on
            # one would turn the feature off until the next restart.
            self.execute("query { findScenes(filter: {per_page: 1}) "
                         "{ scenes { id } } }")
            return str(e)[:120]

    def find_tagged_scenes(self, tag_ids):
        """The queue, in path order.

        Path order puts a directory's scenes next to each other so the worker
        can tell it is finished with one and ask for the rescan then. It is
        only an optimisation — nothing downstream depends on the order — and
        sorting scenes by path is a join Stash has not always offered, so a
        rejection drops to id order instead of failing the poll.
        """
        try:
            return self._queue(tag_ids, self.scene_sort)
        except StashError as e:
            if self.scene_sort == "id":
                raise
            # Remembered only once id order has worked: a Stash that was
            # merely down fails both, and must be asked for path order again.
            scenes = self._queue(tag_ids, "id")
            log.info("this Stash will not sort scenes by path (%s); using id "
                     "order, which only spreads the rescans out", str(e)[:120])
            self.scene_sort = "id"
            return scenes

    def _queue(self, tag_ids, sort):
        # depth 0 deliberately does not descend the tag hierarchy.
        fields = SCENE_FIELDS
        if self.supports_captions:
            fields += " " + CAPTION_FIELDS
        fields = " ".join([fields, *self.extra_fields])
        # %-interpolated, not an f-string: GraphQL is all braces and every one
        # of them would have to be doubled.
        data = self.execute(
            """query($ids: [ID!]) {
                 findScenes(
                   scene_filter: {tags: {value: $ids, modifier: INCLUDES, depth: 0}},
                   filter: {per_page: -1, sort: "%s", direction: ASC}
                 ) { count scenes { %s } }
               }""" % (sort, fields),  # noqa: UP031
            {"ids": list(tag_ids)},
        )
        return data["findScenes"]["scenes"]

    def scene_tags(self, scene_id):
        data = self.execute(
            "query($id: ID!) { findScene(id: $id) { tags { id name } } }",
            {"id": scene_id},
        )
        scene = data.get("findScene")
        return scene["tags"] if scene else None

    def find_scene(self, scene_id):
        """One scene, or None if there is none with that id."""
        data = self.execute(
            "query($id: ID!) { findScene(id: $id) { id title files { path } "
            "tags { id name } } }", {"id": scene_id})
        return data.get("findScene")

    def find_scenes(self, text="", folder="", tag_ids=(), page=1, per_page=500):
        """(scenes, how many there are) by Stash's own search, by a file inside
        `folder`, and by any of these tags."""
        flt = {}
        if folder:
            # A regular expression: INCLUDES splits on spaces and knows no start.
            flt["path"] = {"value": "^" + re.escape(folder), "modifier": "MATCHES_REGEX"}
        if tag_ids:
            flt["tags"] = {"value": list(tag_ids), "modifier": "INCLUDES", "depth": 0}
        data = self.execute(
            "query($s: SceneFilterType, $f: FindFilterType) { findScenes("
            "scene_filter: $s, filter: $f) { count scenes { " + self._fields() + " } } }",
            {"s": flt, "f": {"q": text, "page": page, "per_page": per_page,
                             "sort": "id", "direction": "ASC"}})
        return data["findScenes"]["scenes"], data["findScenes"]["count"]

    def _fields(self):
        return SCENE_FIELDS + (" " + CAPTION_FIELDS if self.supports_captions else "")

    def scenes_by_id(self, ids):
        """{id: scene or None}. Aliases, as the argument for a list of ids has
        changed its name between releases."""
        ids = [str(int(i)) for i in ids]
        if not ids:
            return {}
        data = self.execute("query { " + " ".join(
            f's{i}: findScene(id: "{i}") {{ {self._fields()} }}' for i in ids) + " }")
        return {i: data.get(f"s{i}") for i in ids}

    def add_scene_tags(self, scene_id, tag_ids):
        self.change_tags([scene_id], tag_ids, "ADD")

    def change_tags(self, scene_ids, tag_ids, mode):
        # Merged on the server, so a tag added meanwhile is not clobbered.
        self.execute(
            "mutation($i: BulkSceneUpdateInput!) { bulkSceneUpdate(input: $i) { id } }",
            {"i": {"ids": list(scene_ids),
                   "tag_ids": {"ids": list(tag_ids), "mode": mode}}})

    def set_scene_tags(self, scene_id, tag_ids):
        self.execute(
            "mutation($i: SceneUpdateInput!) { sceneUpdate(input: $i) { id } }",
            {"i": {"id": scene_id, "tag_ids": list(tag_ids)}},
        )

    def metadata_scan(self, paths):
        """Targeted rescan so Stash associates new caption files.

        Takes every path in one job: metadataScan is fire-and-forget, so a
        job per scene leaves Stash walking the same directory once for each
        file just written to it.
        """
        self.execute(
            "mutation($i: ScanMetadataInput!) { metadataScan(input: $i) }",
            {"i": {"paths": list(paths)}},
        )
