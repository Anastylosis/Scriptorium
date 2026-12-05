"""Which source Models.transcribe hands faster-whisper."""

import numpy as np

from scriptorium import asr, audio
from scriptorium.config import ModelCfg


class FakeModel:
    def __init__(self):
        self.sources = []

    def transcribe(self, source, **kw):
        self.sources.append(source)
        return iter([]), type("Info", (), {"language": "en", "language_probability": 1.0})()


def models(monkeypatch, want, resolves_to):
    m = asr.Models(ModelCfg(audio_stream=want))
    fake = FakeModel()
    m._cache[m.cfg.name] = fake
    monkeypatch.setattr(audio, "resolve_stream", lambda path, w: resolves_to)
    monkeypatch.setattr(audio, "decode_all",
                        lambda path, stream: np.full(4, stream, dtype=np.float32))
    return m, fake


def test_default_hands_over_the_path(monkeypatch):
    m, fake = models(monkeypatch, 0, 0)
    m.transcribe("/v/a.mkv", "en")
    assert fake.sources == ["/v/a.mkv"]


def test_a_fallback_to_zero_still_hands_over_the_path(monkeypatch):
    m, fake = models(monkeypatch, 3, 0)
    m.transcribe("/v/a.mkv", "en")
    assert fake.sources == ["/v/a.mkv"]


def test_a_resolved_stream_hands_over_decoded_audio(monkeypatch):
    m, fake = models(monkeypatch, "ja", 1)
    m.transcribe("/v/a.mkv", "ja")
    assert isinstance(fake.sources[0], np.ndarray)
    assert fake.sources[0][0] == 1


def test_language_detection_samples_the_chosen_stream(monkeypatch):
    m, _ = models(monkeypatch, 1, 1)
    seen = []
    monkeypatch.setattr(audio, "language_sample",
                        lambda path, duration, stream=0: seen.append(stream)
                        or np.zeros(4, dtype=np.float32))
    m.detect_language("/v/a.mkv", 100.0)
    assert seen == [1]


def test_the_stream_is_resolved_once_per_file(monkeypatch):
    m, _ = models(monkeypatch, 1, 1)
    calls = []
    monkeypatch.setattr(audio, "resolve_stream",
                        lambda path, w: calls.append(path) or 1)
    monkeypatch.setattr(audio, "language_sample",
                        lambda path, duration, stream=0: np.zeros(4, dtype=np.float32))
    m.detect_language("/v/a.mkv", 100.0)
    m.transcribe("/v/a.mkv", "en")
    assert len(calls) == 1
