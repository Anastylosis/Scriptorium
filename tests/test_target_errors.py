"""One target raising does not throw away what earlier targets wrote."""

from scriptorium import config, outcomes, status, tags
from scriptorium.worker import Worker

CUES = [(1.0, 3.0, "ネコ"), (4.0, 6.0, "イヌ")]


class Models:
    def detect_language(self, path, duration):
        return "ja", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        if task == "translate":
            raise RuntimeError("out of memory")
        return list(CUES), None


def test_a_raising_target_keeps_the_earlier_ones_result(tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    w = Worker(config.from_env({"MODEL": "large-v3"}), status.Store(),
               client=object())
    w.models = Models()
    w.library.plan = tags.Plan(requests={
        "t-en": tags.RequestTag("t-en", "subs:en", "en"),
        "t-ja": tags.RequestTag("t-ja", "subs:ja", "ja"),
    })
    result = w.process_scene({"id": "1",
                              "files": [{"path": str(video), "duration": 60.0}],
                              "tags": [{"id": "t-ja"}, {"id": "t-en"}],
                              "captions": []})

    ja, en = result.targets
    assert ja.action == outcomes.WRITTEN and ja.new_caption
    assert en.action == outcomes.ERROR and "out of memory" in en.detail
    assert result.wrote == (tmp_path / "clip.ja.srt",)
    assert result.needs_scan
    assert not result.ok
