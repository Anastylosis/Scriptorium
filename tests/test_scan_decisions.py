"""When the real queue loop asks Stash to rescan."""

from scriptorium import config, outcomes, status, tags, worker
from scriptorium.worker import Worker


class Client:
    """Serves one scene once, then an empty queue."""

    def __init__(self, scene):
        self.scene = scene
        self.scans = []
        self.updates = []
        self.supports_captions = True
        self._served = False

    def find_tagged_scenes(self, ids):
        if self._served:
            return []
        self._served = True
        return [self.scene]

    def scene_tags(self, scene_id):
        return self.scene["tags"]

    def set_scene_tags(self, scene_id, ids):
        self.updates.append((scene_id, list(ids)))

    def metadata_scan(self, paths):
        self.scans.append(list(paths))


def written(new=True):
    """A scene that produced one caption file."""
    return outcomes.Scene(
        targets=(outcomes.Target("en", outcomes.WRITTEN, new_caption=new),))


def scene_with(*caps):
    return scene_at("1", "/data/clip.mp4", *caps)


def scene_at(sid, path, *caps):
    return {"id": sid,
            "files": [{"path": path, "duration": 60.0}],
            "tags": [{"id": "t", "name": "subs:en"}],
            "captions": [{"language_code": c, "caption_type": t} for c, t in caps]}


def run_once(monkeypatch, scene, result, env=None):
    env = {"RUN_ONCE": "1", **(env or {})}
    client = Client(scene)
    w = Worker(config.from_env(env), status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    monkeypatch.setattr(w.library, "refresh_plan", lambda: w.library.plan)
    monkeypatch.setattr(w, "process_scene", lambda s: result)
    w.run()
    return client


def test_a_new_language_asks_for_a_rescan(monkeypatch):
    c = run_once(monkeypatch, scene_with(), written())
    assert c.scans == [["/data"]]


def test_rewriting_a_known_caption_does_not_rescan(monkeypatch):
    # Stash serves an already-registered caption straight from disk, so a
    # scan would only make it walk the directory for nothing.
    c = run_once(monkeypatch, scene_with(("en", "srt")),
                 written(new=False))
    assert c.scans == []
    assert c.updates[0][1] == ["d"], "still tagged done"


def test_a_failed_scene_is_tagged_failed_and_not_scanned(monkeypatch):
    c = run_once(monkeypatch, scene_with(), outcomes.failed('boom'))
    assert c.scans == []
    assert c.updates[0][1] == ["f"]


def test_the_scan_uses_the_stash_side_path(monkeypatch):
    # The worker may see the file at a different path; Stash must be given
    # the path Stash itself reported.
    c = run_once(monkeypatch, scene_with(), written(),
                 env={"PATH_FROM": "/data", "PATH_TO": "/mnt/media"})
    assert c.scans == [["/data"]]


def test_dry_run_touches_nothing(monkeypatch):
    c = run_once(monkeypatch, scene_with(), written(),
                 env={"DRY_RUN": "1"})
    assert c.scans == []
    assert c.updates == []


class Batch(Client):
    """Serves several scenes in one poll, then an empty queue."""

    def __init__(self, scenes):
        super().__init__(scenes[0])
        self.scenes = scenes

    def find_tagged_scenes(self, ids):
        if self._served:
            return []
        self._served = True
        return self.scenes

    def scene_tags(self, scene_id):
        return [{"id": "t"}]


def run_batch(monkeypatch, scenes, result, env=None):
    client = Batch(scenes)
    w = Worker(config.from_env({"RUN_ONCE": "1", **(env or {})}),
               status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    monkeypatch.setattr(w.library, "refresh_plan", lambda: w.library.plan)
    monkeypatch.setattr(w, "process_scene", lambda s: result)
    w.run()
    return client


def test_a_directory_is_only_named_once(monkeypatch):
    # A job per scene had Stash walking the same directory once per caption
    # written into it, which is what kept a scan running against the database
    # the worker was still writing to.
    c = run_batch(monkeypatch,
                  [scene_at("1", "/data/a/one.mp4"),
                   scene_at("2", "/data/a/two.mp4")],
                  written())
    assert c.scans == [["/data/a"]]


def test_a_directory_is_asked_for_as_soon_as_the_queue_leaves_it(monkeypatch):
    # Waiting for the end of the cycle is what left a written caption
    # invisible for days: nothing more is coming for /data/a once its last
    # scene is done, so there is no better moment than that one.
    c = run_batch(monkeypatch,
                  [scene_at("1", "/data/a/one.mp4"),
                   scene_at("2", "/data/a/two.mp4"),
                   scene_at("3", "/data/b/three.mp4")],
                  written())
    assert c.scans == [["/data/a"], ["/data/b"]]


def test_a_directory_the_queue_returns_to_is_asked_for_again(monkeypatch):
    # Path order is an optimisation Stash can refuse, so the queue may leave a
    # directory and come back. Finishing is a count of what is left, not the
    # path changing: on an id-sorted queue that happens hundreds of times.
    c = run_batch(monkeypatch,
                  [scene_at("1", "/data/a/one.mp4"),
                   scene_at("2", "/data/b/two.mp4"),
                   scene_at("3", "/data/a/three.mp4")],
                  written())
    assert c.scans == [["/data/a", "/data/b"], ["/data/a"]]


def test_the_interval_bounds_a_directory_the_queue_never_leaves(monkeypatch):
    # One directory can hold a third of the queue. Its scenes are done long
    # before the directory is, and the caption for each is on disk and
    # unreachable until Stash is told, so the wait has to be capped.
    monkeypatch.setattr(worker, "SCAN_INTERVAL", 0)
    c = run_batch(monkeypatch,
                  [scene_at(str(i), f"/data/a/{i}.mp4") for i in range(3)],
                  written())
    assert c.scans == [["/data/a"], ["/data/a"], ["/data/a"]]


def test_the_batch_is_flushed_when_the_queue_is_abandoned(monkeypatch):
    # Pausing mid-queue must not strand a caption Stash has not been told
    # about: it is on disk, and the request tag that would re-queue it is gone.
    scenes = [scene_at(str(i), f"/data/d{i}/clip.mp4") for i in range(3)]
    client = Batch(scenes)
    w = Worker(config.from_env({"RUN_ONCE": "1"}), status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    monkeypatch.setattr(w.library, "refresh_plan", lambda: w.library.plan)

    def one_then_pause(scene):
        w.control.pause()
        return written()

    monkeypatch.setattr(w, "process_scene", one_then_pause)
    w.run()
    assert client.scans == [["/data/d0"]]


def test_the_scan_is_asked_for_even_when_the_outcome_cannot_be_recorded(monkeypatch):
    # The redo finds the file already there and would have nothing to scan.
    def boom(scene_id, ids):
        raise RuntimeError("stash is down")

    monkeypatch.setattr(Client, "set_scene_tags", boom)
    client = run_once(monkeypatch, scene_with(), written())
    assert client.scans == [["/data"]]


def test_the_note_from_poll_now_clears_once_the_poll_has_run(monkeypatch):
    env = {"RUN_ONCE": "1"}
    client = Client(scene_with())
    store = status.Store()
    store.update(poll_note="polling now")
    w = Worker(config.from_env(env), store, client=client)
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")})
    monkeypatch.setattr(w.library, "refresh_plan", lambda: w.library.plan)
    monkeypatch.setattr(w, "process_scene", lambda s: outcomes.Scene())
    w.run()
    assert store.snapshot()["poll_note"] is None


def test_a_caption_listed_under_another_spelling_still_needs_the_scan(tmp_path):
    # Stash lists eng/srt, so foo.en.srt is a new (language, extension) pair:
    # only a scan attaches it.
    (tmp_path / "clip.mp4").write_bytes(b"")

    class Models:
        def detect_language(self, path, duration):
            return "en", 1.0

        def transcribe(self, path, language, task="transcribe", model=None,
                       on_progress=None):
            return [(1.0, 3.0, "hi")], None

    w = Worker(config.from_env({}), status.Store(), client=object())
    w.models = Models()
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")})
    scene = {"id": "1", "files": [{"path": str(tmp_path / "clip.mp4"),
                                   "duration": 60.0}],
             "tags": [{"id": "t"}],
             "captions": [{"language_code": "eng", "caption_type": "srt"}]}
    result = w.process_scene(scene)
    assert (tmp_path / "clip.en.srt").exists()
    assert result.needs_scan
