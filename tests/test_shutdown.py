"""A stop request mid-scene still registers what was already written."""

import signal

import pytest

from scriptorium import __main__, config, outcomes, status, tags
from scriptorium.worker import Worker


class Client:
    def __init__(self, scenes):
        self.scenes = scenes
        self.scans = []
        self.supports_captions = True

    def find_tagged_scenes(self, ids):
        return self.scenes

    def scene_tags(self, scene_id):
        return [{"id": "t"}]

    def set_scene_tags(self, scene_id, ids):
        pass

    def metadata_scan(self, paths):
        self.scans.append(list(paths))


def scene_at(sid, path):
    return {"id": sid, "files": [{"path": path, "duration": 60.0}],
            "tags": [{"id": "t", "name": "subs:en"}], "captions": []}


def stopped_on_second_scene(monkeypatch, scenes, in_hand=()):
    client = Client(scenes)
    w = Worker(config.from_env({}), status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    monkeypatch.setattr(w.library, "refresh_plan", lambda: w.library.plan)
    calls = []

    def process(scene):
        calls.append(scene)
        if len(calls) == 2:
            w._written = set(in_hand)
            raise SystemExit(0)
        return outcomes.Scene(targets=(
            outcomes.Target("en", outcomes.WRITTEN, new_caption=True),))

    monkeypatch.setattr(w, "process_scene", process)
    with pytest.raises(SystemExit):
        w.run()
    return client


def test_a_stop_mid_scene_flushes_earlier_scenes(monkeypatch):
    # Both scenes share a directory, so the first one's scan was still
    # waiting for the second when the stop came.
    c = stopped_on_second_scene(monkeypatch, [scene_at("1", "/data/a/one.mp4"),
                                              scene_at("2", "/data/a/two.mp4")])
    assert c.scans == [["/data/a"]]


def test_a_stop_mid_scene_registers_what_that_scene_wrote(monkeypatch):
    c = stopped_on_second_scene(monkeypatch,
                                [scene_at("1", "/data/a/one.mp4"),
                                 scene_at("2", "/data/b/two.mp4"),
                                 scene_at("3", "/data/a/three.mp4")],
                                in_hand=["/data/b/two.ja.srt"])
    assert c.scans == [["/data/a", "/data/b"]]


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_a_stop_signal_exits_cleanly(sig):
    saved = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        __main__.install_stop_handlers()
        with pytest.raises(SystemExit) as e:
            signal.getsignal(sig)(sig, None)
        assert e.value.code == 0
    finally:
        for s, h in saved.items():
            signal.signal(s, h)
