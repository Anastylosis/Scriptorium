"""Cove mode: the REST client, the library, and the worker driving both."""

import io
import json
import logging
import re
import urllib.error

import pytest

from scriptorium import captions, config, cove, outcomes, status
from scriptorium.cove import Client, CoveError
from scriptorium.library import CoveLibrary, open_library, scene_from_video
from scriptorium.opener import OPENER
from scriptorium.worker import Worker

EN, DONE, FAILED = 1, 2, 3


def video(vid, path, tag_ids=(), caps=(), title=None, extra_file=None):
    """A video as GET /api/videos/{id} returns it."""
    files = [{"id": 100 + vid, "path": path, "duration": 60.0,
              "captions": [{"id": 9, "languageCode": c, "captionType": t,
                            "filename": "x"} for c, t in caps]}]
    if extra_file:
        # Listed first, so files[0] is the wrong answer.
        files.insert(0, {"id": 900 + vid, "path": extra_file, "duration": 1.0,
                         "captions": []})
    return {"id": vid, "title": title, "captions": None,
            "primaryFileId": 100 + vid, "files": files,
            "tagIds": list(tag_ids), "tags": []}


class FakeCove(Client):
    """Cove's REST API, at the one method every request goes through."""

    def __init__(self, videos=(), tags=None, auth=True, version="1.8.0",
                 token="tok", blank_paths=False, deny=None):
        super().__init__("http://cove", token=token)
        self.videos = {v["id"]: v for v in videos}
        self.tags = dict(tags if tags is not None else
                         {EN: "subs:en", DONE: "subs:done", FAILED: "subs:failed"})
        self.auth, self.version = auth, version
        self.blank_paths = blank_paths
        self.deny = deny
        self.calls = []
        # A name Cove refuses as already taken by some tag's alias.
        self.aliases = set()

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "/api/system/status":
            return {"version": self.version, "authEnabled": self.auth}
        if self.deny:
            raise CoveError(f"Cove HTTP {self.deny}", status=self.deny)
        if (method, path) == ("POST", "/api/videos/find"):
            return self._find_videos(body)
        m = re.fullmatch(r"/api/videos/(\d+)(/rescan)?", path)
        if m and method == "GET" and not m.group(2):
            v = self.videos.get(int(m.group(1)))
            if v is None:
                raise CoveError("Cove HTTP 404", status=404)
            return self._full(v)
        if m and method == "POST" and m.group(2):
            return {"jobId": "j"}
        if (method, path) == ("POST", "/api/videos/bulk"):
            return self._bulk(body)
        if (method, path) == ("POST", "/api/tags/find"):
            frag = (body["objectFilter"].get("name") or "").lower()
            items = [{"id": i, "name": n} for i, n in sorted(self.tags.items())
                     if frag in n.lower()]
            return self._paged(items, body)
        if (method, path) == ("POST", "/api/tags"):
            name = body["name"]
            if (name.lower() in {n.lower() for n in self.tags.values()}
                    or name.lower() in self.aliases):
                raise CoveError("Cove HTTP 409", status=409)
            tid = max(self.tags, default=0) + 1
            self.tags[tid] = name
            return {"id": tid, "name": name}
        raise AssertionError(f"unexpected {method} {path}")

    def _full(self, v):
        v = json.loads(json.dumps(v))
        if self.blank_paths:
            for f in v["files"]:
                f["path"] = ""
        v["tags"] = [{"id": t, "name": self.tags.get(t, "")} for t in v["tagIds"]]
        return v

    def _find_videos(self, body):
        crit = body["objectFilter"].get("tagsCriterion")
        assert crit is None or crit["modifier"] == "includes"
        items = []
        for v in sorted(self.videos.values(), key=lambda v: v["files"][-1]["path"]):
            if crit and not set(crit["value"]) & set(v["tagIds"]):
                continue
            # List results: tag ids only, no captions.
            listed = self._full(v)
            listed["tags"] = []
            for f in listed["files"]:
                f["captions"] = []
            items.append(listed)
        return self._paged(items, body)

    @staticmethod
    def _paged(items, body):
        ff = body["findFilter"]
        start = (ff["page"] - 1) * ff["perPage"]
        return {"items": items[start:start + ff["perPage"]],
                "totalCount": len(items)}

    def _bulk(self, body):
        updated = 0
        for vid in body["ids"]:
            v = self.videos.get(vid)
            if v is None:
                continue
            updated += 1
            if body["tagMode"] == "add":
                v["tagIds"] = sorted(set(v["tagIds"]) | set(body["tagIds"]))
            else:
                v["tagIds"] = [t for t in v["tagIds"] if t not in body["tagIds"]]
        return {"updated": updated}

    def paths(self, method=None):
        return [p for m, p, _ in self.calls if method in (None, m)]


def cfg(**env):
    return config.from_env({"COVE_URL": "http://cove", "COVE_API_TOKEN": "tok",
                            "PATH_FROM": "/media", "PATH_TO": "/media", **env})


def library(fake, **env):
    lib = CoveLibrary(cfg(**env), client=fake)
    lib.bootstrap()
    return lib


# -- normalisation ---------------------------------------------------------

def test_a_video_is_shaped_like_a_stash_scene():
    s = scene_from_video(video(7, "/media/a.mp4", tag_ids=[EN],
                               caps=[("eng", "SRT"), ("en", "vtt")], title="A"))
    assert s == {
        "id": "7", "title": "A",
        "files": [{"path": "/media/a.mp4", "duration": 60.0,
                   "fingerprints": []}],
        "tags": [{"id": "1", "name": ""}],
        "performers": [],
        "captions": [{"language_code": "eng", "caption_type": "srt"},
                     {"language_code": "en", "caption_type": "vtt"}],
    }
    assert captions.registered(s, "eng", "srt")


def test_the_primary_file_is_used_not_the_first():
    s = scene_from_video(video(7, "/media/a.mp4", caps=[("en", "srt")],
                               extra_file="/media/other.mp4"))
    assert [f["path"] for f in s["files"]] == ["/media/a.mp4"]
    assert s["captions"] == [{"language_code": "en", "caption_type": "srt"}]


def test_the_other_files_of_a_video_are_kept_apart_from_the_primary():
    s = scene_from_video(video(7, "/media/a.mp4", extra_file="/media/a.mkv"))
    assert s["other_paths"] == ["/media/a.mkv"]
    assert "other_paths" not in scene_from_video(video(8, "/media/b.mp4"))


def test_a_videos_own_other_file_is_not_a_sleeping_sibling(tmp_path):
    for n in ("a.mp4", "a.mkv", "a.avi"):
        (tmp_path / n).write_bytes(b"")
    lib = library(FakeCove(), PATH_FROM="/media", PATH_TO=str(tmp_path))
    s = scene_from_video(video(7, "/media/a.mp4", extra_file="/media/a.mkv"))
    local = lib.to_local(s)
    assert lib.sleeping_siblings(local, s) == [tmp_path / "a.avi"]


def test_full_tags_are_preferred_and_ids_become_strings():
    v = video(7, "/media/a.mp4")
    v["tags"] = [{"id": 5, "name": "subs:fr"}]
    assert scene_from_video(v)["tags"] == [{"id": "5", "name": "subs:fr"}]


def test_a_video_without_files_has_none():
    v = video(7, "/media/a.mp4")
    v["files"], v["primaryFileId"] = [], None
    assert scene_from_video(v)["files"] == []


# -- the transport ---------------------------------------------------------

class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def capture(monkeypatch, reply=b"{}", error=None):
    seen = []

    def urlopen(req, timeout=None):
        seen.append(req)
        if error:
            raise error
        return Response(reply)
    monkeypatch.setattr(OPENER, "open", urlopen)
    return seen


def test_a_server_that_ignores_paging_does_not_loop_forever(monkeypatch):
    # The same page, every time, with a total larger than it: the walk used
    # to continue until the server gave up.
    client = Client("http://cove")
    calls = []

    def same_page(method, path, body=None):
        calls.append(body["findFilter"]["page"])
        assert len(calls) < 10, "paging never stopped"
        return {"items": [{"id": "1"}], "totalCount": 5}
    monkeypatch.setattr(client, "request", same_page)
    assert client._all("/api/tags/find", {}, sort="name") == [{"id": "1"}]
    assert calls == [1, 2]


def test_requests_carry_the_token_as_a_bearer(monkeypatch):
    seen = capture(monkeypatch, b'{"items": [], "totalCount": 0}')
    Client("http://cove/", token="secret").find_tagged_videos(["4"])
    req = seen[0]
    assert req.get_header("Authorization") == "Bearer secret"
    assert req.full_url == "http://cove/api/videos/find"
    body = json.loads(req.data)
    assert body["objectFilter"] == {"tagsCriterion": {"value": [4],
                                                      "modifier": "includes"}}
    assert body["findFilter"]["sort"] == "path"


def test_every_get_varies_the_cache_key(monkeypatch):
    # Cove serves a GET from a one-second cache that a write does not evict.
    seen = capture(monkeypatch)
    c = Client("http://cove")
    c.get_video("3")
    c.get_video("3")
    urls = [r.full_url for r in seen]
    assert all(re.search(r"/api/videos/3\?_cg=[0-9a-f]{16}$", u) for u in urls)
    assert urls[0] != urls[1]
    assert seen[0].get_header("Authorization") is None


def test_an_http_error_keeps_its_status_and_never_the_token(monkeypatch):
    err = urllib.error.HTTPError("http://cove", 401, "no", {},
                                 io.BytesIO(b'{"message": "bad token secret"}'))
    capture(monkeypatch, error=err)
    with pytest.raises(CoveError) as e:
        Client("http://cove", token="secret").sample_video()
    assert e.value.status == 401
    assert "secret" not in str(e.value)
    assert "401" in str(e.value)


def test_a_missing_video_reads_as_none():
    assert FakeCove().get_video("42") is None


# -- tags ------------------------------------------------------------------

def test_discovery_pages_through_and_filters_the_prefix(monkeypatch):
    monkeypatch.setattr(cove, "PER_PAGE", 2)
    fake = FakeCove(tags={1: "subs:en", 2: "subs:done", 3: "subs:failed",
                          4: "SUBS:fr", 5: "my subs:x", 6: "subs:pt-BR",
                          7: "unrelated"})
    lib = library(fake)
    assert lib.plan.names() == ["SUBS:fr", "subs:en"]
    assert set(lib.plan.requests) == {"1", "4"}
    assert "subs:pt-BR" in lib.plan.rejected
    queried = [b["objectFilter"] for m, p, b in fake.calls
               if p == "/api/tags/find"]
    assert {"name": "subs:"} in queried
    assert max(b["findFilter"]["page"] for m, p, b in fake.calls
               if p == "/api/tags/find") > 1


def test_find_or_create_matches_case_insensitively():
    fake = FakeCove(tags={8: "Subs:Done"})
    assert fake.find_or_create_tag("subs:done") == "8"
    assert "/api/tags" not in fake.paths("POST")


def test_a_created_tag_id_is_a_string():
    fake = FakeCove(tags={})
    assert fake.find_or_create_tag("subs:en") == "1"


def test_a_409_on_create_is_resolved_by_finding_again():
    fake = FakeCove(tags={})
    real = fake._named
    calls = []

    def racing(name):
        calls.append(name)
        if len(calls) == 1:
            fake.tags[30] = "subs:en"     # created by someone else meanwhile
            return None
        return real(name)
    fake._named = racing
    assert fake.find_or_create_tag("subs:en") == "30"


def test_a_409_from_an_alias_is_named():
    fake = FakeCove(tags={})
    fake.aliases.add("subs:en")
    with pytest.raises(CoveError, match="alias"):
        fake.find_or_create_tag("subs:en")


def test_a_regex_with_no_plain_prefix_lists_every_tag():
    fake = FakeCove(tags={1: "subs:en", 2: "other"})
    assert fake.find_tags_matching("^(sub|subs):") == [{"id": "1", "name": "subs:en"}]
    assert fake.calls[-1][2]["objectFilter"] == {}


# -- bootstrap -------------------------------------------------------------

def test_a_rejected_token_fails_startup_clearly():
    with pytest.raises(RuntimeError, match="refused COVE_API_TOKEN.*401"):
        library(FakeCove(deny=401))


def test_auth_on_with_no_token_fails_startup():
    fake = FakeCove(token="")
    with pytest.raises(RuntimeError, match="COVE_API_TOKEN is not set"):
        CoveLibrary(config.from_env({"COVE_URL": "http://cove"}),
                    client=fake).bootstrap()


def test_blank_paths_blame_the_token_not_path_from():
    fake = FakeCove(videos=[video(1, "/media/a.mp4")], blank_paths=True)
    with pytest.raises(RuntimeError, match="permission to read files"):
        library(fake)


def test_blank_paths_appearing_later_stop_the_poll():
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN])])
    lib = library(fake)
    fake.blank_paths = True
    with pytest.raises(CoveError, match="permission to read files"):
        lib.poll()


def test_an_untested_version_is_mentioned(caplog):
    with caplog.at_level(logging.INFO):
        library(FakeCove(version="1.9.0"))
    assert "tested against 1.8.0" in caplog.text


# -- the queue -------------------------------------------------------------

def test_poll_pages_and_hydrates_each_video(monkeypatch):
    monkeypatch.setattr(cove, "PER_PAGE", 2)
    vids = [video(i, f"/media/{i}.mp4", tag_ids=[EN], caps=[("ja", "srt")])
            for i in range(1, 6)]
    vids.append(video(9, "/media/untagged.mp4"))
    fake = FakeCove(videos=vids)
    lib = library(fake)
    scenes = lib.poll()
    assert [s["id"] for s in scenes] == ["1", "2", "3", "4", "5"]
    assert all(s["captions"] == [{"language_code": "ja", "caption_type": "srt"}]
               for s in scenes)
    assert lib.targets_for(scenes[0]) == ["en"]
    assert lib.to_local(scenes[0]).as_posix() == "/media/1.mp4"


def test_no_request_tags_means_no_query():
    fake = FakeCove(tags={2: "subs:done", 3: "subs:failed"})
    lib = library(fake, CREATE_TAGS="subs:done")
    assert lib.poll() == []
    assert "/api/videos/find" not in [p for m, p, b in fake.calls
                                      if b and "tagsCriterion" in b.get("objectFilter", {})]


def test_a_video_untagged_before_it_is_read_is_dropped():
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN])])
    lib = library(fake)
    original = fake._full

    def withdrawn(v):
        out = original(v)
        out["tags"] = []
        out["tagIds"] = []
        return out
    # Listed while tagged, read after the tag came off.
    fake._find_videos = lambda body: {"items": [original(fake.videos[1])],
                                      "totalCount": 1}
    fake._full = withdrawn
    assert lib.poll() == []


def test_parent_of_is_the_video():
    assert CoveLibrary.parent_of({"id": "7", "files": [{"path": "/m/a.mp4"}]}) == "7"


# -- finishing -------------------------------------------------------------

def test_finish_swaps_the_request_for_done_with_bulk_merges():
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN, 50])])
    lib = library(fake)
    scene = lib.poll()[0]
    fake.calls.clear()
    lib.finish(scene, outcomes.Scene())
    assert fake.videos[1]["tagIds"] == [DONE, 50]
    bulks = [b for m, p, b in fake.calls if p == "/api/videos/bulk"]
    assert bulks == [{"ids": [1], "tagIds": [DONE], "tagMode": "add"},
                     {"ids": [1], "tagIds": [EN], "tagMode": "remove"}]
    # Merged on the server: no read-back, no whole-list write.
    assert fake.paths("GET") == []
    assert all(p != "/api/videos/1" for p in fake.paths("PUT"))


def test_a_failure_is_tagged_failed():
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN])])
    lib = library(fake)
    lib.finish(lib.poll()[0], outcomes.failed("boom"))
    assert fake.videos[1]["tagIds"] == [FAILED]


def test_a_vanished_video_is_reported_and_left(caplog):
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN])])
    lib = library(fake)
    scene = lib.poll()[0]
    del fake.videos[1]
    fake.calls.clear()
    with caplog.at_level(logging.INFO):
        lib.finish(scene, outcomes.Scene())
    assert "gone from Cove, nothing to tag" in caplog.text
    assert len(fake.paths("POST")) == 1, "no remove after a failed add"


# -- rescans ---------------------------------------------------------------

def test_flush_rescans_each_video_and_never_the_directory():
    fake = FakeCove()
    lib = CoveLibrary(cfg(), client=fake)
    pending = {"12", "3"}
    lib.flush(pending)
    assert pending == set()
    assert fake.paths("POST") == ["/api/videos/3/rescan", "/api/videos/12/rescan"]


def test_a_failed_rescan_does_not_drop_the_others(caplog):
    fake = FakeCove()
    original = fake.request

    def flaky(method, path, body=None):
        if path == "/api/videos/3/rescan":
            raise CoveError("Cove HTTP 500", status=500)
        return original(method, path, body)
    fake.request = flaky
    with caplog.at_level(logging.ERROR):
        CoveLibrary(cfg(), client=fake).flush({"3", "4"})
    assert "could not ask Cove to rescan video 3" in caplog.text
    assert "/api/videos/4/rescan" in fake.paths("POST")


def written(new=True):
    return outcomes.Scene(
        targets=(outcomes.Target("en", outcomes.WRITTEN, new_caption=new),))


def run_worker(monkeypatch, fake, results):
    lib = library(fake, RUN_ONCE="1")
    w = Worker(lib.cfg, status.Store(), library=lib)
    order = []

    def process(scene):
        # Whatever was rescanned before this video started.
        order.extend(p for p in fake.paths("POST") if p.endswith("/rescan")
                     and p not in order)
        order.append(scene["id"])
        return results[scene["id"]]
    monkeypatch.setattr(w, "process_scene", process)
    assert w.run() == 0
    order.extend(p for p in fake.paths("POST") if p.endswith("/rescan")
                 and p not in order)
    return order


def test_the_worker_rescans_each_video_as_it_finishes(monkeypatch):
    # One directory: Stash would get one scan for it at the end. Cove gets a
    # rescan per video that gained a caption, straight after that video.
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN]),
                            video(2, "/media/b.mp4", tag_ids=[EN]),
                            video(3, "/media/c.mp4", tag_ids=[EN])])
    order = run_worker(monkeypatch, fake, {"1": written(), "2": written(new=False),
                                           "3": written()})
    assert order == ["1", "/api/videos/1/rescan", "2", "3", "/api/videos/3/rescan"]
    assert not any("metadata" in p for p in fake.paths())
    assert all(v["tagIds"] == [DONE] for v in fake.videos.values())


def test_open_library_picks_cove_from_cove_url():
    assert isinstance(open_library(cfg(), client=FakeCove()), CoveLibrary)


def test_the_waiting_hint_names_cove():
    lib = library(FakeCove())
    assert "Tag a video in Cove with subs:en" in lib.waiting_hint()
    assert lib.label() == "Cove at http://cove"


def test_the_blind_hint_names_the_path_mapping():
    lib = CoveLibrary(cfg(), client=FakeCove())
    assert "PATH_FROM=/media" in lib.blind_hint("/media/x.mp4")


def test_a_stale_failed_tag_is_removed_when_the_video_succeeds():
    fake = FakeCove(videos=[video(1, "/media/a.mp4", tag_ids=[EN, FAILED])])
    lib = library(fake)
    lib.finish(lib.poll()[0], outcomes.Scene())
    assert fake.videos[1]["tagIds"] == [DONE]


def test_a_failed_rescan_is_kept_for_the_next_flush():
    fake = FakeCove()
    original = fake.request
    down = {"on": True}

    def flaky(method, path, body=None):
        if down["on"] and path == "/api/videos/3/rescan":
            raise CoveError("Cove HTTP 500", status=500)
        return original(method, path, body)
    fake.request = flaky
    lib = CoveLibrary(cfg(), client=fake)
    pending = {"3", "4"}
    lib.flush(pending)
    assert pending == {"3"}
    down["on"] = False
    lib.flush(pending)
    assert pending == set()
    assert "/api/videos/3/rescan" in fake.paths("POST")


def test_a_rescan_of_a_deleted_video_is_not_retried():
    fake = FakeCove()
    original = fake.request

    def gone(method, path, body=None):
        if path == "/api/videos/3/rescan":
            raise CoveError("Cove HTTP 404", status=404)
        return original(method, path, body)
    fake.request = gone
    pending = {"3"}
    CoveLibrary(cfg(), client=fake).flush(pending)
    assert pending == set()
