"""Two videos that would write the same subtitle name: only a rival that is
itself asking for a subtitle may hold the name back."""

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
