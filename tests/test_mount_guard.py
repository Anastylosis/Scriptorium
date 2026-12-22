"""A file this container cannot see is only failed when others are visible."""

from pathlib import Path

from scriptorium import config, outcomes, status, tags
from scriptorium.page import render
from scriptorium.worker import Worker


class Batch:
    """Serves the scenes once, then an empty queue."""

    def __init__(self, scenes):
        self.scenes = scenes
        self.updates = []
        self.scans = []
        self.supports_captions = True
        self._served = False

    def find_tagged_scenes(self, ids):
        if self._served:
            return []
        self._served = True
        return self.scenes

    def scene_tags(self, scene_id):
        return [{"id": "t"}]

    def set_scene_tags(self, scene_id, ids):
        self.updates.append((scene_id, list(ids)))

    def metadata_scan(self, paths):
        self.scans.append(list(paths))


class Ring:
    def lines(self):
        return []


def scenes(*names):
    return [{"id": str(i), "files": [{"path": f"/data/{n}", "duration": 60.0}],
             "tags": [{"id": "t"}], "captions": []}
            for i, n in enumerate(names, 1)]


def worker(tmp_path, client, **env):
    w = Worker(config.from_env({"RUN_ONCE": "1", "PATH_FROM": "/data",
                                "PATH_TO": str(tmp_path), **env}),
               status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    w.library.refresh_plan = lambda: w.library.plan
    return w


def seen_or_not(w, after=None):
    """process_scene's own visibility check, with the work itself faked."""
    def fake(s):
        local = w.library.to_local(s)
        if not local.exists():
            return outcomes.not_visible(local)
        if after:
            after()
        return outcomes.Scene(targets=(outcomes.Target("en", outcomes.WRITTEN),))
    return fake


def test_nothing_visible_tags_nothing_and_says_why(tmp_path):
    client = Batch(scenes("a.mp4", "b.mp4", "c.mp4"))
    w = worker(tmp_path, client)
    # The real process_scene: an invisible file never reaches the models.
    assert w.run() == 1
    assert client.updates == []
    snap = w.store.snapshot()
    assert snap["status"] == "error"
    page = render(w.store, Ring())
    assert "PATH_TO=" + str(tmp_path) in page
    assert "PATH_FROM=/data" in page


def test_a_mount_dropping_mid_queue_does_not_fail_the_rest(tmp_path):
    names = ["a.mp4", "b.mp4", "c.mp4", "d.mp4"]
    for n in names:
        (tmp_path / n).write_bytes(b"")
    client = Batch(scenes(*names))
    w = worker(tmp_path, client)

    def drop():
        for n in names:
            (tmp_path / n).unlink()

    w.process_scene = seen_or_not(w, after=drop)
    w.run()
    assert client.updates == [("1", ["d"])]
    assert w.store.snapshot()["status"] == "error"


def test_a_single_missing_file_among_visible_ones_is_still_failed(tmp_path):
    for n in ("a.mp4", "c.mp4"):
        (tmp_path / n).write_bytes(b"")
    client = Batch(scenes("a.mp4", "b.mp4", "c.mp4"))
    w = worker(tmp_path, client)
    w.process_scene = seen_or_not(w)
    assert w.run() == 0
    assert client.updates == [("1", ["d"]), ("2", ["f"]), ("3", ["d"])]


def test_a_missing_file_ahead_of_visible_ones_is_still_failed(tmp_path):
    # The evidence may come later in the queue than the missing file.
    (tmp_path / "b.mp4").write_bytes(b"")
    client = Batch(scenes("a.mp4", "b.mp4"))
    w = worker(tmp_path, client)
    w.process_scene = seen_or_not(w)
    w.run()
    assert client.updates == [("1", ["f"]), ("2", ["d"])]


def _stat_fails(monkeypatch, root, err):
    """Every stat under `root` fails the way a dead mount does; chmod would
    not, since the suite may run as root."""
    from pathlib import Path
    real = Path.exists

    def exists(self, *a, **k):
        if str(self).startswith(str(root / "lib")):
            raise OSError(err, "stat failed")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "exists", exists)


def test_a_stat_error_is_not_visible_and_trips_the_guard(tmp_path, monkeypatch):
    import errno
    (tmp_path / "lib").mkdir()
    client = Batch(scenes("lib/a.mp4", "lib/b.mp4", "lib/c.mp4"))
    w = worker(tmp_path, client)
    _stat_fails(monkeypatch, tmp_path, errno.ENOTCONN)
    assert w.run() == 1
    assert client.updates == []


def test_a_stat_error_on_the_evidence_scene_does_not_escape(tmp_path, monkeypatch):
    import errno
    (tmp_path / "lib").mkdir()
    client = Batch(scenes("gone.mp4", "lib/b.mp4"))
    w = worker(tmp_path, client)
    _stat_fails(monkeypatch, tmp_path, errno.ESTALE)
    assert w.run() == 1
    assert client.updates == []


class Cues:
    transcribed = 0

    def detect_language(self, path, duration):
        return "en", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.transcribed += 1
        return [(1.0, 3.0, "hi")], None


def test_a_model_that_will_not_load_tags_nothing(tmp_path, monkeypatch):
    import sys
    import types

    class Broken:
        def __init__(self, *a, **k):
            raise OSError("huggingface.co unreachable")

    from scriptorium import asr
    monkeypatch.setitem(sys.modules, "faster_whisper",
                        types.SimpleNamespace(WhisperModel=Broken))
    monkeypatch.setattr(asr.audio, "resolve_stream", lambda p, s: None)
    monkeypatch.setattr(asr.audio, "language_sample", lambda *a, **k: [])
    for n in ("a.mp4", "b.mp4"):
        (tmp_path / n).write_bytes(b"")
    client = Batch(scenes("a.mp4", "b.mp4"))
    w = worker(tmp_path, client)     # the real Models
    assert w.run() == 1
    assert client.updates == []
    snap = w.store.snapshot()
    assert snap["status"] == "error" and "could not load model" in snap["stage"]


def test_an_unwritable_directory_stops_before_transcribing(tmp_path, monkeypatch):
    from scriptorium import worker as worker_mod
    for n in ("a.mp4", "b.mp4"):
        (tmp_path / n).write_bytes(b"")
    monkeypatch.setattr(worker_mod.os, "access", lambda p, mode: False)
    client = Batch(scenes("a.mp4", "b.mp4"))
    w = worker(tmp_path, client)
    w.models = Cues()
    assert w.run() == 1
    assert client.updates == []
    assert w.models.transcribed == 0
    assert "not writable" in w.store.snapshot()["stage"]


def test_an_unwritable_directory_is_fine_when_nothing_needs_writing(
        tmp_path, monkeypatch):
    from scriptorium import worker as worker_mod
    (tmp_path / "a.mp4").write_bytes(b"")
    (tmp_path / "a.en.srt").write_text("1\n")
    monkeypatch.setattr(worker_mod.os, "access", lambda p, mode: False)
    client = Batch(scenes("a.mp4"))
    w = worker(tmp_path, client)
    w.models = Cues()
    assert w.run() == 0
    assert client.updates == [("1", ["d"])]


def _read_only(monkeypatch, tmp_path, *names):
    """os.access says these directories are read-only (the suite may run as
    root, for whom a chmod proves nothing)."""
    from scriptorium import worker as worker_mod
    real = worker_mod.os.access
    shut = {tmp_path / n for n in names}
    monkeypatch.setattr(worker_mod.os, "access",
                        lambda p, mode: False if Path(p) in shut else real(p, mode))


def test_one_read_only_directory_does_not_starve_the_rest(tmp_path, monkeypatch):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.mp4").write_bytes(b"")
    _read_only(monkeypatch, tmp_path, "a")
    client = Batch(scenes("a/x.mp4", "b/x.mp4"))
    w = worker(tmp_path, client)
    w.models = Cues()
    assert w.run() == 0
    assert (tmp_path / "b" / "x.en.srt").exists()
    assert client.updates == [("1", ["f"]), ("2", ["d"])]


def test_every_directory_read_only_still_blocks(tmp_path, monkeypatch):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "x.mp4").write_bytes(b"")
    _read_only(monkeypatch, tmp_path, "a", "b")
    client = Batch(scenes("a/x.mp4", "b/x.mp4"))
    w = worker(tmp_path, client)
    w.models = Cues()
    assert w.run() == 1
    assert client.updates == [] and w.models.transcribed == 0


def test_a_read_only_directory_already_covered_by_another_spelling(
        tmp_path, monkeypatch):
    (tmp_path / "a.mp4").write_bytes(b"")
    (tmp_path / "a.eng.srt").write_text("1\n")
    _read_only(monkeypatch, tmp_path, ".")
    sc = scenes("a.mp4")
    sc[0]["captions"] = [{"language_code": "eng", "caption_type": "srt"}]
    client = Batch(sc)
    w = worker(tmp_path, client)
    w.models = Cues()
    assert w.run() == 0
    assert client.updates == [("1", ["d"])]


def _translate_model_worker(tmp_path, tag_ids):
    from scriptorium import asr
    for n in ("a.mp4", "b.mp4"):
        (tmp_path / n).write_bytes(b"")
    sc = scenes("a.mp4", "b.mp4")
    for s in sc:
        s["tags"] = [{"id": i} for i in tag_ids]
    client = Batch(sc)
    client.scene_tags = lambda scene_id: [{"id": i} for i in tag_ids]
    w = worker(tmp_path, client, REGENERATE="if-ours",
               TRANSLATE_MODEL="large-v3")
    w.library.plan = tags.Plan(
        requests={"j": tags.RequestTag("j", "subs:ja", "ja"),
                  "e": tags.RequestTag("e", "subs:en", "en")},
        done_id="d", failed_id="f")

    class Models(Cues):
        loads = 0

        def detect_language(self, path, duration):
            return "ja", 1.0

        def get(self, name=None):
            Models.loads += 1
            raise asr.ModelLoadError("could not load model large-v3")

    w.models = Models()
    return w, client


def test_an_unloadable_translate_model_blocks_before_anything_is_written(tmp_path):
    w, client = _translate_model_worker(tmp_path, ["j", "e"])
    assert w.run() == 1
    assert client.updates == []                # nothing tagged failed
    assert w.models.transcribed == 0
    assert w.models.loads == 1                 # not retried per scene
    assert not list(tmp_path.glob("*.srt"))
    assert "large-v3" in w.store.snapshot()["stage"]


def test_the_translate_model_is_not_loaded_for_a_scene_that_does_not_need_it(tmp_path):
    w, _ = _translate_model_worker(tmp_path, ["j"])
    assert w.run() == 0
    assert w.models.loads == 0
    assert (tmp_path / "b.ja.srt").exists()


def test_a_mount_dropping_after_a_subtitle_landed_still_rescans_it(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"")
    sc = scenes("a.mp4")
    sc[0]["tags"] = [{"id": "j"}, {"id": "e"}]
    client = Batch(sc)
    w = worker(tmp_path, client, MODEL="large-v3")
    w.library.plan = tags.Plan(
        requests={"j": tags.RequestTag("j", "subs:ja", "ja"),
                  "e": tags.RequestTag("e", "subs:en", "en")},
        done_id="d", failed_id="f")

    class Models(Cues):
        def detect_language(self, path, duration):
            return "ja", 1.0

        def transcribe(self, path, language, task="transcribe", model=None,
                       on_progress=None):
            if task == "translate":
                (tmp_path / "a.mp4").unlink()
                raise OSError("Transport endpoint is not connected")
            return super().transcribe(path, language, task, model, on_progress)

    w.models = Models()
    assert w.run() == 1
    assert (tmp_path / "a.ja.srt").exists()
    assert client.updates == []
    assert client.scans == [["/data"]]
