"""A hand-made subtitle survives whichever formats OUTPUT_FORMATS names.

The guard used to look at `.srt` alone: with srt,vtt a missing `.vtt` let the
hand-made `.srt` be rewritten beside it, and with vtt only the salvage write
went over a hand-made `.vtt` it had just read as the translation source.
"""

import pytest

from scriptorium import config, status, subtitles, tags
from scriptorium.worker import Worker

CUES = [(1.0, 3.0, "ネコ"), (4.0, 6.0, "イヌ")]
HUMAN_SRT = "1\n00:00:01,000 --> 00:00:02,000\nhand made\n\n"
HUMAN_VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhand made\n\n"


class Models:
    def detect_language(self, path, duration):
        return "ja", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        return list(CUES), None


class Ollama:
    def translate(self, cues, src, dst, on_progress=None):
        return [(1.0, 3.0, "cat"), (4.0, 6.0, "dog")]


def run(tmp_path, env, tag_ids, caps=()):
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    w = Worker(config.from_env({"OLLAMA_URL": "http://ollama", **env}),
               status.Store(), client=object())
    w.models, w.ollama = Models(), Ollama()
    w.library.plan = tags.Plan(requests={
        "t-en": tags.RequestTag("t-en", "subs:en", "en"),
        "t-ja": tags.RequestTag("t-ja", "subs:ja", "ja"),
    })
    return w.process_scene({"id": "1",
                            "files": [{"path": str(video), "duration": 60.0}],
                            "tags": [{"id": t} for t in tag_ids],
                            "captions": list(caps)})


@pytest.mark.parametrize("regenerate", ["never", "if-ours"])
def test_a_hand_made_srt_survives_a_missing_vtt(tmp_path, regenerate):
    human = tmp_path / "clip.ja.srt"
    human.write_text(HUMAN_SRT)
    result = run(tmp_path, {"OUTPUT_FORMATS": "srt,vtt",
                            "REGENERATE": regenerate}, ["t-ja"])
    assert human.read_text() == HUMAN_SRT
    assert subtitles.looks_generated(tmp_path / "clip.ja.vtt")
    assert result.wrote == (tmp_path / "clip.ja.vtt",)


@pytest.mark.parametrize("caps", [(), ({"language_code": "ja",
                                        "caption_type": "vtt"},)])
def test_the_salvage_leaves_a_hand_made_vtt_alone(tmp_path, caps):
    human = tmp_path / "clip.ja.vtt"
    human.write_text(HUMAN_VTT)
    run(tmp_path, {"OUTPUT_FORMATS": "vtt", "REGENERATE": "never"},
        ["t-en"], caps)
    assert human.read_text() == HUMAN_VTT
    assert (tmp_path / "clip.en.vtt").exists()


def test_another_spelling_in_a_configured_format_covers_the_target(tmp_path):
    (tmp_path / "clip.jpn.vtt").write_text(HUMAN_VTT)
    result = run(tmp_path, {"OUTPUT_FORMATS": "vtt", "REGENERATE": "never"},
                 ["t-ja"], [{"language_code": "jpn", "caption_type": "vtt"}])
    assert not (tmp_path / "clip.ja.vtt").exists()
    assert result.targets[0].detail == "covered by clip.jpn.vtt"
