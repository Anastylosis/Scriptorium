"""Two videos that would write the same subtitle name: only a rival that is
itself asking for a subtitle may hold the name back."""

import urllib.error

import pytest

from scriptorium import config, status, subtitles, tags
from scriptorium.worker import Worker


class Batch:
    """Serves the scenes once, then an empty queue."""

    def __init__(self, scenes):
        self.scenes = scenes
        self.updates = []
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
        pass


class Cues:
    def detect_language(self, path, duration):
        return "en", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        return [(1.0, 3.0, "hi")], None


def scenes(*names):
    return [{"id": str(i), "files": [{"path": f"/data/{n}", "duration": 60.0}],
             "tags": [{"id": "t"}], "captions": []}
            for i, n in enumerate(names, 1)]


def worker(tmp_path, client):
    w = Worker(config.from_env({"RUN_ONCE": "1", "PATH_FROM": "/data",
                                "PATH_TO": str(tmp_path)}),
               status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    w.library.refresh_plan = lambda: w.library.plan
    w.models = Cues()
    return w


def test_an_untagged_same_stem_file_does_not_block_the_tagged_video(tmp_path):
    # a.mkv is not asking for anything, so a.en.srt is free for a.mp4.
    (tmp_path / "a.mp4").write_bytes(b"")
    (tmp_path / "a.mkv").write_bytes(b"")
    client = Batch(scenes("a.mp4"))
    worker(tmp_path, client).run()
    assert (tmp_path / "a.en.srt").exists()
    assert client.updates == [("1", ["d"])]


def test_two_tagged_same_stem_videos_still_leave_one_refused(tmp_path):
    # Both want a.en.srt; the one sorting first keeps it, the other is refused.
    (tmp_path / "a.mp4").write_bytes(b"")
    (tmp_path / "a.mkv").write_bytes(b"")
    client = Batch(scenes("a.mp4", "a.mkv"))
    worker(tmp_path, client).run()
    assert ("1", ["f"]) in client.updates
    assert ("2", ["d"]) in client.updates
    assert (tmp_path / "a.en.srt").exists()


def test_stem_rival_only_counts_the_videos_given(tmp_path):
    video = tmp_path / "a.mp4"
    assert subtitles.stem_rival(video, []) is None
    assert subtitles.stem_rival(video, [tmp_path / "a.mkv"]) == tmp_path / "a.mkv"
    assert subtitles.stem_rival(video, [tmp_path / "b.mkv"]) is None
    assert subtitles.stem_rival(tmp_path / "a.mkv", [video]) is None


# -- a sibling tagged in another poll -------------------------------------

def _regenerating(tmp_path, client, mode):
    w = worker(tmp_path, client)
    w.cfg = config.from_env({"RUN_ONCE": "1", "PATH_FROM": "/data",
                             "PATH_TO": str(tmp_path), "REGENERATE": mode})
    return w


@pytest.mark.parametrize("mode", ["if-ours", "always"])
def test_a_later_tagged_sibling_does_not_overwrite_our_subtitle(tmp_path, mode):
    # a.mkv was done in an earlier poll, so a.mp4's poll cannot see it as a
    # rival, yet a.en.srt is a.mkv's transcript.
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")
    first = Batch(scenes("a.mkv"))
    w = _regenerating(tmp_path, first, mode)
    w.models = Cues()
    w.run()
    srt = tmp_path / "a.en.srt"
    before = srt.read_text()
    second = Batch(scenes("a.mp4"))
    w = _regenerating(tmp_path, second, mode)
    w.models = Cues()
    w.run()
    assert srt.read_text() == before
    assert second.updates == [("1", ["f"])]


def test_a_single_video_still_regenerates_its_own_subtitle(tmp_path):
    (tmp_path / "a.mkv").write_bytes(b"")
    for _ in range(2):
        w = _regenerating(tmp_path, Batch(scenes("a.mkv")), "if-ours")
        w.models = Cues()
        w.run()
    assert "hi" in (tmp_path / "a.en.srt").read_text()


def test_a_sibling_that_is_not_a_video_does_not_hold_the_name(tmp_path):
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.nfo").write_bytes(b"")
    for _ in range(2):
        client = Batch(scenes("a.mkv"))
        w = _regenerating(tmp_path, client, "if-ours")
        w.models = Cues()
        w.run()
    assert client.updates == [("1", ["d"])]


# -- a scene's own earlier files are not a sibling's -----------------------

class Japanese(Cues):
    def detect_language(self, path, duration):
        return "ja", 1.0


def _translating(tmp_path, client, mode, down=False):
    w = Worker(config.from_env({"RUN_ONCE": "1", "PATH_FROM": "/data",
                                "PATH_TO": str(tmp_path), "REGENERATE": mode,
                                "OLLAMA_URL": "http://llm"}),
               status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(
        requests={"t": tags.RequestTag("t", "subs:en", "en"),
                  "j": tags.RequestTag("j", "subs:ja", "ja")},
        done_id="d", failed_id="f")
    w.library.refresh_plan = lambda: w.library.plan
    w.models = Japanese()
    w._llm_ready = True

    def translate(cues, src, dst, on_progress=None):
        if down:
            raise urllib.error.URLError("connection refused")
        return [(s, e, "EN:" + t) for s, e, t in cues]
    w.ollama.translate = translate
    return w


def _both(sid="1", name="a.mkv", caps=()):
    return {"id": sid, "files": [{"path": f"/data/{name}", "duration": 60.0}],
            "tags": [{"id": "t"}, {"id": "j"}], "captions": list(caps)}


@pytest.mark.parametrize("mode", ["if-ours", "always"])
def test_a_scene_does_not_refuse_the_file_its_own_target_just_wrote(tmp_path, mode):
    # Translating to English writes the Japanese transcript too; the ja
    # target then met that file, called it a sleeping sibling's, and the
    # fresh request ended failed.
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")
    client = Batch([_both()])
    _translating(tmp_path, client, mode).run()
    assert client.updates == [("1", ["d"])]
    assert (tmp_path / "a.ja.srt").exists() and (tmp_path / "a.en.srt").exists()


def test_a_held_retry_does_not_refuse_the_file_its_earlier_attempt_wrote(tmp_path):
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")

    class Repeat(Batch):
        def find_tagged_scenes(self, ids):
            return self.scenes

    client = Repeat([_both()])
    w = _translating(tmp_path, client, "if-ours", down=True)
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert client.updates == [] and (tmp_path / "a.ja.srt").exists()
    clock[0] += 4000
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "EN:" + t) for s, e, t in cues]
    w.run()
    assert client.updates == [("1", ["d"])]
    assert "EN:" in (tmp_path / "a.en.srt").read_text()


@pytest.mark.parametrize("mode", ["if-ours", "always"])
def test_a_scenes_own_second_file_is_not_a_sibling(tmp_path, mode):
    # Merged duplicates: one scene, a.mkv and a.mp4. Its a.en.srt is its own,
    # so regenerating must not be refused on account of the other file.
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")

    def both(caps=()):
        sc = scenes("a.mkv")[0]
        sc["files"].append({"path": "/data/a.mp4", "duration": 60.0})
        sc["captions"] = list(caps)
        return Batch([sc])

    w = _regenerating(tmp_path, both(), mode)
    w.models = Cues()
    w.run()
    client = both([{"language_code": "en", "caption_type": "srt"}])
    w = _regenerating(tmp_path, client, mode)
    w.models = Cues()
    w.run()
    assert client.updates == [("1", ["d"])]


@pytest.mark.parametrize("ext", ["f4v", "rmvb", "asf", "m2ts"])
def test_a_sibling_in_a_format_outside_the_watch_default_still_holds_the_name(
        tmp_path, ext):
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / f"a.{ext}").write_bytes(b"")
    first = Batch(scenes("a.mkv"))
    w = _regenerating(tmp_path, first, "if-ours")
    w.models = Cues()
    w.run()
    second = Batch(scenes("a.mkv"))
    w = _regenerating(tmp_path, second, "if-ours")
    w.models = Cues()
    w.run()
    assert second.updates == [("1", ["f"])]


class Said(Japanese):
    def __init__(self, text):
        self.text = text

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        return [(1.0, 3.0, self.text)], None


def test_a_held_file_a_sibling_has_since_rewritten_is_not_ours_to_overwrite(
        tmp_path):
    # Stash scenes carry no size or mtime, so the stat key never notices a
    # change. a.mp4 (ja + en) is held after writing a.ja.srt; a.mkv, tagged
    # meanwhile, rewrites it and is done. The retry must not take the file
    # for its own and replace a.mkv's transcript.
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")

    class Repeat(Batch):
        def find_tagged_scenes(self, ids):
            return self.scenes

    client = Repeat([_both("2", "a.mp4")])
    w = _translating(tmp_path, client, "if-ours", down=True)
    clock = [0.0]
    w._now = lambda: clock[0]
    w.models = Said("from mp4")
    w.run()
    ja = tmp_path / "a.ja.srt"
    assert "from mp4" in ja.read_text() and w._rewritten
    cap = [{"language_code": "ja", "caption_type": "srt"}]
    mkv = {"id": "1", "files": [{"path": "/data/a.mkv", "duration": 60.0}],
           "tags": [{"id": "j"}], "captions": cap}
    client.scenes = [mkv, _both("2", "a.mp4", cap)]
    clock[0] += 10
    w.models = Said("from mkv")
    w.run()
    assert "from mkv" in ja.read_text()
    client.scenes = [_both("2", "a.mp4", cap)]
    clock[0] += 4000
    w.models = Said("from mp4 again")
    w.run()
    assert "from mkv" in ja.read_text()


def test_a_held_retry_keeps_its_files_across_a_poll_it_was_missing_from(
        tmp_path):
    # The request was briefly gone from one poll; forgetting what the held
    # attempt wrote then refused its own a.ja.srt as a.mkv's.
    (tmp_path / "a.mkv").write_bytes(b"")
    (tmp_path / "a.mp4").write_bytes(b"")

    class Repeat(Batch):
        def find_tagged_scenes(self, ids):
            return self.scenes

    client = Repeat([_both()])
    w = _translating(tmp_path, client, "if-ours", down=True)
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert client.updates == [] and (tmp_path / "a.ja.srt").exists()
    client.scenes = []
    w.run()
    client.scenes = [_both(caps=[{"language_code": "ja", "caption_type": "srt"}])]
    clock[0] += 4000
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "EN:" + t) for s, e, t in cues]
    w.run()
    assert client.updates == [("1", ["d"])]
    assert "EN:" in (tmp_path / "a.en.srt").read_text()
