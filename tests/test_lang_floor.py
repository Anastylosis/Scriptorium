"""MIN_LANG_CONFIDENCE: a shaky language guess must not pick the filename."""

import pytest

from scriptorium import config, outcomes, status, tags
from scriptorium.worker import Worker

CUES = [(1.0, 3.0, "hello")]


class Models:
    def __init__(self, prob):
        self.prob = prob
        self.transcribes = 0

    def detect_language(self, path, duration):
        return "en", self.prob

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.transcribes += 1
        return list(CUES), None


def run(tmp_path, prob, env=None):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    w = Worker(config.from_env(env or {}), status.Store(), client=object())
    w.models = Models(prob)
    w.library.plan = tags.Plan(requests={
        "t": tags.RequestTag("t", "subs:en", "en")})
    result = w.process_scene({"id": "1", "tags": [{"id": "t"}], "captions": [],
                              "files": [{"path": str(video), "duration": 60.0}]})
    return result, w.models


def test_no_floor_by_default(tmp_path):
    result, _ = run(tmp_path, 0.01)
    assert result.ok and (tmp_path / "clip.en.srt").exists()


def test_below_the_floor_the_scene_fails_and_nothing_is_written(tmp_path):
    result, models = run(tmp_path, 0.27, {"MIN_LANG_CONFIDENCE": "0.5"})
    assert not result.ok
    assert result.fatal == ("language detection too uncertain: en at 27% "
                            "(MIN_LANG_CONFIDENCE=0.5)")
    assert models.transcribes == 0
    assert not list(tmp_path.glob("*.srt"))
    assert result.wrote == ()


@pytest.mark.parametrize("prob", [0.5, 0.9])
def test_at_or_above_the_floor_it_proceeds(tmp_path, prob):
    result, _ = run(tmp_path, prob, {"MIN_LANG_CONFIDENCE": "0.5"})
    assert result.ok and (tmp_path / "clip.en.srt").exists()
    assert result.targets[0].action == outcomes.WRITTEN


@pytest.mark.parametrize("raw", ["1.5", "-0.1", "lots"])
def test_a_floor_outside_zero_to_one_is_refused(raw):
    with pytest.raises(config.ConfigError, match="MIN_LANG_CONFIDENCE"):
        config.from_env({"MIN_LANG_CONFIDENCE": raw})


def test_the_floor_is_off_unless_set():
    assert config.from_env({}).run.min_lang_confidence == 0.0
    assert config.from_env(
        {"MIN_LANG_CONFIDENCE": "0.4"}).run.min_lang_confidence == 0.4
