"""Where the work comes from, and what finishing a piece of it means.

Everything from `Worker.process_scene` down needs a path on disk, a list of
languages, and somewhere to say "this one is handled". Only those three
things are specific to Stash, so they live behind a library object and the
transcription side never learns which one it is talking to.

A library answers:

    bootstrap()        connect, create what is missing, fail loudly if it can't
    poll()             the scenes waiting, in the order to do them
    to_local(scene)    the path this container can open
    rivals(local)      the other videos asking for a subtitle beside this one
    targets_for(scene) the languages that scene is asking for
    sleeping_siblings(local, scene)
                       same-stem videos beside this one that are not asking
    owned_elsewhere(scene, path)
                       whether another video's record claims this file
    still_wanted(scene)
                       whether a queued scene still carries its request
    held(scene)        files an unfinished attempt at this scene wrote and
                       that are still its own (folder mode: the ledger)
    wrote(scene, paths)
                       note files as they are written, for `held`
    parent_of(scene)   the key rescans are batched under: the directory as
                       the library names it, or for Cove the video itself
    finish(scene, r)   record the outcome so it is not offered again
    request_names(scene)
                       the request tags the outcome is about to replace
    retry(entry)       offer a failed video from the history again; raises
                       LookupError, saying why, when it cannot
    flush(pending)     whatever has to happen once per batch of those keys
    names_for(scene)   names the library knows this scene by: its performers
    fingerprints(scene)
                       {type: value} hashes the library holds for the file
    writing(path), wrote_ours(path), edited(path)
                       around each write of ours: forget what is known of the
                       file, remember its content, and tell one somebody has
                       changed since (folder mode only, as below)
    note_fetched(paths), fetched(path)
                       remember subtitles taken from MoanSubs, and tell one
                       that nobody has edited since (folder mode only: a tag
                       library never redoes a replaced video by itself)
    guards_mount       whether a missing file needs another one visible
                       before it may be recorded as failed

`StashLibrary` is the original behaviour, lifted out of the worker unchanged.
`CoveLibrary` takes the same `subs:<lang>` tags from a Cove server.
`FolderLibrary`, in `folder.py`, watches a mount with no Stash at all.
"""

import logging
import os
from pathlib import Path

from . import cove, tags
from .config import WatchCfg
from .paths import PathMapper, stash_parent
from .stash import Client

log = logging.getLogger(__name__)

# Stash's default video extensions and a few more, not WATCH_EXTENSIONS: a
# sibling in any format the library scans owns its subtitle name too.
_VIDEO_SUFFIXES = frozenset("." + e for e in (
    set(WatchCfg().extensions)
    | {"m4v", "mpg", "mpeg", "mp4", "mkv", "wmv", "avi", "mov", "flv", "f4v",
       "rmvb", "rm", "asf", "ts", "m2ts", "mts", "webm", "divx", "3gp", "ogv",
       "vob"}))


def open_library(cfg, client=None, store=None):
    """The library this configuration asks for.

    WATCH_DIRS and COVE_URL are the switches: STASH_URL has always had a
    default, so an unset one cannot mean "no Stash". Combining them is
    refused in config.
    """
    if cfg.watch.dirs:
        from .folder import FolderLibrary
        return FolderLibrary(cfg)
    if cfg.cove.url:
        return CoveLibrary(cfg, client=client)
    return StashLibrary(cfg, client=client)


class TaggedLibrary:
    """What Stash and Cove share: requests are `subs:<lang>` tags."""

    # A path that is not there may mean a wrong PATH_TO or a dropped mount
    # rather than a missing file; see Worker._mount_alive.
    guards_mount = True

    def __init__(self, cfg, client):
        self.cfg = cfg
        self.client = client
        self.mapper = PathMapper(cfg.stash.path_from, cfg.stash.path_to)
        self.discover, self._discover_note = tags.discovery_enabled(cfg.tags)
        self.plan = tags.Plan()
        self.done_id = self.failed_id = ""
        self._asking = []

    def requested(self):
        return self.plan.names()

    def _bootstrap_tags(self):
        self.done_id, self.failed_id = tags.bootstrap(self.client, self.cfg.tags)
        if self._discover_note:
            log.info("%s", self._discover_note)
        self.refresh_plan()

    def refresh_plan(self):
        # Re-resolved every poll, like the request tags: a subs:done deleted
        # or merged while running would otherwise make every finish() fail
        # and every scene be redone each poll until a restart.
        done, failed = (self.client.find_or_create_tag(self.cfg.tags.done),
                        self.client.find_or_create_tag(self.cfg.tags.failed))
        if (done, failed) != (self.done_id, self.failed_id):
            if self.done_id:
                log.info("outcome tags changed (done %s, failed %s)", done, failed)
            self.done_id, self.failed_id = done, failed
        if self.discover:
            self.plan = tags.discover(self.client, self.cfg.tags,
                                      self.done_id, self.failed_id,
                                      previous=self.plan)
        else:
            self.plan = tags.fixed(self.client, self.cfg.tags,
                                   self.done_id, self.failed_id)
        return self.plan

    def to_local(self, scene):
        return self.mapper.to_local(scene["files"][0]["path"])

    def rivals(self, local):
        return self._asking

    def targets_for(self, scene):
        """The languages this scene is asking for, by tag id.

        Matched on id against the plan used for the query, not by re-parsing
        names, so a tag created mid-scene cannot be mistaken for one we acted on.

        Deduplicated: `subs:en` and `subs:eng` are different tags naming the
        same language, and a scene carrying both should be transcribed once.
        """
        wanted = []
        for t in scene["tags"]:
            req = self.plan.requests.get(t["id"])
            if req is not None and req.lang not in wanted:
                wanted.append(req.lang)
        return wanted

    def request_names(self, scene):
        return [self.plan.requests[t["id"]].name for t in scene["tags"]
                if t["id"] in self.plan.requests]

    def _request_ids(self, entry):
        """The request tags of an old attempt, by name: a tag deleted and made
        again since has another id."""
        asked = set(entry.get("asked") or ())
        ids = [i for i, r in self.plan.requests.items() if r.name in asked]
        if not ids:
            raise LookupError(f"no {', '.join(sorted(asked))} tag any more")
        return ids

    def names_for(self, scene):
        if not self.cfg.model.hotwords_from_library:
            return []
        return [p["name"] for p in scene.get("performers") or ()
                if p.get("name")]

    def fingerprints(self, scene):
        return {f.get("type"): f.get("value")
                for f in scene["files"][0].get("fingerprints") or ()}

    def writing(self, path):
        pass

    def wrote_ours(self, path):
        pass

    def edited(self, path):
        return False

    def note_fetched(self, paths):
        pass

    def fetched(self, path):
        return False

    def _tags_now(self, scene):
        """The scene's tags as they are now, or None if it is gone."""
        raise NotImplementedError

    def still_wanted(self, scene):
        try:
            now = self._tags_now(scene)
        except Exception as e:
            log.debug("could not re-read scene %s: %s", scene["id"], e)
            return True
        # Requests taken off since the poll are dropped from the scene too;
        # ones added since are the next poll's.
        ids = {t["id"] for t in now or ()}
        scene["tags"] = [t for t in scene["tags"]
                         if t["id"] in ids or t["id"] not in self.plan.requests]
        return bool(self.targets_for(scene))

    def owned_elsewhere(self, scene, path):
        return False

    # No record outlives the process here; the worker's in-memory one is all
    # there is.
    def held(self, scene):
        return []

    def wrote(self, scene, paths):
        pass

    def sleeping_siblings(self, local, scene):
        """Same-stem videos beside `local` that are not asking right now.

        `rivals` only knows this poll's queue, so a sibling tagged and done
        earlier, or tagged in a later poll, is invisible to it. Its subtitle
        is the file that name already holds. The scene's own other files
        (merged duplicates) share its subtitle and are not siblings."""
        try:
            names = os.listdir(local.parent)
        except OSError:
            return []
        asking = set(self._asking)
        asking.update(self.mapper.to_local(f["path"])
                      for f in scene.get("files") or () if f.get("path"))
        asking.update(self.mapper.to_local(p)
                      for p in scene.get("other_paths") or () if p)
        return [local.parent / n for n in sorted(names)
                if Path(n).suffix.lower() in _VIDEO_SUFFIXES
                and Path(n).with_suffix("").name == local.with_suffix("").name
                and local.parent / n != local and local.parent / n not in asking
                and not os.path.isdir(local.parent / n)]

    def blind_hint(self, local):
        stash = self.cfg.stash
        return (f"no queued scene's file is visible to this container (e.g. "
                f"{local}). Check PATH_FROM={stash.path_from} / "
                f"PATH_TO={stash.path_to} and that the media is mounted "
                f"at {stash.path_to}")


class StashLibrary(TaggedLibrary):
    """Scenes carrying a `subs:<lang>` tag, in a Stash library."""

    kind = "stash"

    def __init__(self, cfg, client=None):
        super().__init__(cfg, client or Client(cfg.stash.url, cfg.stash.api_key))

    def label(self):
        return f"Stash at {self.cfg.stash.url}"

    def waiting_hint(self):
        return None            # the page has wording of its own for Stash

    def bootstrap(self):
        if self.cfg.cove.token:
            log.warning("ignoring COVE_API_TOKEN: COVE_URL is not set, so this "
                        "is talking to Stash")
        self.client.probe_captions()
        if self.cfg.model.hotwords_from_library:
            self.client.want("performers { name }")
        if self.cfg.moansubs.mode != "off":
            self.client.want("files { fingerprints { type value } }")
        self._bootstrap_tags()

    # -- the queue --------------------------------------------------------

    def poll(self):
        # Re-read the tag set each poll so a language tag created since
        # startup is honoured without a restart.
        plan = self.refresh_plan()
        scenes = self.client.find_tagged_scenes(plan.ids) if plan.ids else []
        self._asking = [self.to_local(s) for s in scenes if s.get("files")]
        return scenes

    def _tags_now(self, scene):
        return self.client.scene_tags(scene["id"])

    @staticmethod
    def parent_of(scene):
        """The directory Stash keeps the scene's file in.

        Stash's own path, not the mapped local one — this is what Stash is
        told to go and look at. Split by Stash's separator: pathlib on Linux
        reads `C:\\media\\a.mp4` as one name and its parent as ".".
        """
        files = scene.get("files") or []
        return stash_parent(files[0]["path"]) if files else ""

    # -- finishing --------------------------------------------------------

    def finish(self, scene, result):
        """Replace the request tags with done/failed.

        The scene's tags are re-read first: sceneUpdate replaces the whole
        list, and the poll-time snapshot can be an hour old on a long scene,
        so writing it back would clobber anything added meanwhile. A re-read
        that fails is left to fail: the request tag stays and the next poll
        finds the files already written.
        """
        handled = {t["id"] for t in scene["tags"] if t["id"] in self.plan.requests}
        current = self.client.scene_tags(scene["id"])
        if current is None:
            log.info("  scene %s is gone from Stash, nothing to tag", scene["id"])
            return
        # The opposite outcome goes too: a subs:failed scene the user re-tagged
        # would otherwise end up carrying both after it succeeds.
        outcome, stale = ((self.done_id, self.failed_id) if result.ok
                          else (self.failed_id, self.done_id))
        keep = [t["id"] for t in current
                if t["id"] not in handled and t["id"] != stale]
        keep.append(outcome)
        self.client.set_scene_tags(scene["id"], sorted(set(keep)))

    def retry(self, entry):
        ids = self._request_ids(entry)
        current = self.client.scene_tags(entry["id"])
        if current is None:
            raise LookupError("it is gone from Stash")
        keep = {t["id"] for t in current if t["id"] != self.failed_id}
        self.client.set_scene_tags(entry["id"], sorted(keep | set(ids)))

    def flush(self, pending):
        """Ask Stash to rescan the directories that gained a caption.

        One job for the batch rather than one per scene: the old shape had
        Stash rescanning a directory once per file written into it, which on a
        long queue keeps a scan running continuously against the same database
        the worker is still swapping tags in.
        """
        if not pending:
            return
        paths = sorted(p for p in pending if p)
        if len(paths) < len(pending):
            log.warning("  %d scene(s) report no directory; not rescanning for them",
                        len(pending) - len(paths))
        pending.clear()
        if not paths:
            return
        try:
            self.client.metadata_scan(paths)
        except Exception as e:
            # The scenes are already tagged done, so nothing else would ever
            # ask again. One attempt per flush: the next flush retries.
            pending.update(paths)
            log.error("  could not ask Stash to rescan %d path(s), will retry: %s",
                      len(paths), e)


BLANK_PATHS = ("Cove returns blank file paths to this token, so no video can "
               "be found on disk. Give COVE_API_TOKEN permission to read "
               "files, or use a token of a user who has it.")


def scene_from_video(video):
    """A Cove video in the shape a Stash scene has.

    Only the primary file is kept, so everything that reads `files[0]` reads
    the file Cove plays. Ids become strings, as Stash's are. A list result
    carries `tagIds` but an empty `tags`; either is accepted.
    """
    files = video.get("files") or []
    primary = next((f for f in files if f.get("id") == video.get("primaryFileId")),
                   files[0] if files else None)
    tag_list = video.get("tags") or [{"id": i, "name": ""}
                                     for i in video.get("tagIds") or []]
    scene = {
        "id": str(video["id"]),
        "title": video.get("title"),
        "files": [],
        "tags": [{"id": str(t["id"]), "name": t.get("name") or ""}
                 for t in tag_list],
        "captions": [],
        "performers": [{"name": p.get("name")}
                       for p in video.get("performers") or []],
    }
    others = [f.get("path") for f in files if f is not primary and f.get("path")]
    if others:
        # Kept apart from `files` so files[0] stays the file Cove plays; the
        # sibling check needs them to know they are this video's own.
        scene["other_paths"] = others
    if primary is not None:
        scene["files"] = [{"path": primary.get("path") or "",
                           "duration": primary.get("duration"),
                           "fingerprints": primary.get("fingerprints") or []}]
        scene["captions"] = [
            {"language_code": c.get("languageCode"),
             "caption_type": (c.get("captionType") or "").lower()}
            for c in primary.get("captions") or []]
    return scene


def _blank_path(scene):
    return bool(scene["files"]) and not scene["files"][0]["path"]


class CoveLibrary(TaggedLibrary):
    """Videos carrying a `subs:<lang>` tag, in a Cove library."""

    kind = "cove"

    def __init__(self, cfg, client=None):
        super().__init__(cfg, client or cove.Client(cfg.cove.url, cfg.cove.token))

    def label(self):
        return f"Cove at {self.cfg.cove.url}"

    def waiting_hint(self):
        names = self.plan.names() or ["subs:en"]
        which = names[0] if len(names) == 1 else "one of " + ", ".join(names)
        return f"Tag a video in Cove with {which} and it will be picked up."

    def bootstrap(self):
        status = self.client.status()
        version = status.get("version") or "unknown"
        if version != cove.TESTED_VERSION:
            log.info("Cove %s; this release was tested against %s",
                     version, cove.TESTED_VERSION)
        if status.get("authEnabled") and not self.cfg.cove.token:
            raise RuntimeError("Cove has authentication on and COVE_API_TOKEN "
                               "is not set. Create an API token in Cove's "
                               "settings and set COVE_API_TOKEN.")
        # The status endpoint is anonymous, so it says nothing about the token.
        try:
            sample = self.client.sample_video()
        except cove.CoveError as e:
            if e.status in (401, 403):
                raise RuntimeError(f"Cove refused COVE_API_TOKEN (HTTP "
                                   f"{e.status}). Check the token has not "
                                   f"been revoked or mistyped.") from None
            raise
        # Otherwise every path is "", which maps to ".", which exists: the
        # mount guard would never notice, and PATH_FROM would get the blame.
        if sample is not None and _blank_path(scene_from_video(sample)):
            raise RuntimeError(BLANK_PATHS)
        if self.cfg.stash.api_key:
            log.warning("ignoring STASH_API_KEY: Cove mode never talks to Stash")
        self._bootstrap_tags()

    # -- the queue --------------------------------------------------------

    def poll(self):
        plan = self.refresh_plan()
        if not plan.ids:
            return []
        scenes = []
        for listed in self.client.find_tagged_videos(plan.ids):
            # A list result has no captions and no tag names, and without the
            # captions "already covered by foo.eng.srt" never fires. The
            # queue is drained before the next poll, so this is one GET per
            # video transcribed.
            full = self.client.get_video(listed["id"])
            if full is None:
                continue
            scene = scene_from_video(full)
            # Untagged between the list and the read: finishing it would tag
            # it done for work nobody asked for.
            if self.targets_for(scene):
                scenes.append(scene)
        if any(_blank_path(s) for s in scenes):
            raise cove.CoveError(BLANK_PATHS)
        self._asking = [self.to_local(s) for s in scenes if s.get("files")]
        return scenes

    def _tags_now(self, scene):
        full = self.client.get_video(scene["id"])
        return scene_from_video(full)["tags"] if full else None

    @staticmethod
    def parent_of(scene):
        """The video, not its directory: Cove attaches a sidecar when that
        video is rescanned, and a directory scan does not attach it at all."""
        return scene["id"]

    # -- finishing --------------------------------------------------------

    def finish(self, scene, result):
        """Add done/failed, then take the handled request tags off.

        Both are merges on the server, so nothing is re-read and nothing
        added meanwhile is lost. In this order a failure between the two
        leaves the request visible rather than the video untagged.
        """
        outcome = self.done_id if result.ok else self.failed_id
        if not self.client.add_video_tags(scene["id"], [outcome]):
            log.info("  video %s is gone from Cove, nothing to tag", scene["id"])
            return
        # The opposite outcome too, when the poll saw it: a re-tagged
        # subs:failed scene must not finish with both.
        stale = self.failed_id if result.ok else self.done_id
        handled = [t["id"] for t in scene["tags"]
                   if (t["id"] in self.plan.requests or t["id"] == stale)
                   and t["id"] != outcome]
        if handled:
            self.client.remove_video_tags(scene["id"], handled)

    def retry(self, entry):
        if not self.client.add_video_tags(entry["id"], self._request_ids(entry)):
            raise LookupError("it is gone from Cove")
        self.client.remove_video_tags(entry["id"], [self.failed_id])

    def flush(self, pending):
        """Rescan each video that gained a caption, one job per video.

        Cove's directory scan neither attaches a caption to a video it
        already has nor leaves the subtitle alone: it imports it as a
        separate Text item. So it is never used.
        """
        if not pending:
            return
        ids = sorted(pending, key=lambda v: int(v) if v.isdigit() else 0)
        pending.clear()
        for vid in ids:
            try:
                self.client.rescan_video(vid)
            except Exception as e:
                # A video deleted since will never answer; anything else is
                # kept for the next flush, as the video is already tagged done.
                if getattr(e, "status", None) != 404:
                    pending.add(vid)
                log.error("  could not ask Cove to rescan video %s: %s", vid, e)
