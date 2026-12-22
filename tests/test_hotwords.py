"""Names handed to Whisper, from the settings and from each kind of library."""

import types

import pytest
from test_cove import EN, FakeCove, video
from test_write_faults import Models, Stash, folder_worker, scene, stash_worker

from scriptorium import asr, config, status
from scriptorium.stash import Client, StashError
from scriptorium.worker import Worker


class Hinted(Models):
    def __init__(self):
        super().__init__()
        self.hints = {}

    def transcribe(self, path, language, task="transcribe", hotwords=None, **kw):
        self.hints[path.name] = hotwords
        return super().transcribe(path, language, task)


def mkv(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("video")
    return path


def test_nothing_is_passed_unless_asked_for(tmp_path):
    sc = scene("1", mkv(tmp_path / "a.mp4"))
    sc["performers"] = [{"name": "Anna Example"}]
    w = stash_worker(Stash([sc]), Hinted())
    w.run()
    assert w.models.hints == {"a.mp4": None}


def test_stash_performers_follow_the_configured_names(tmp_path):
    sc = scene("1", mkv(tmp_path / "a.mp4"))
    sc["performers"] = [{"name": "Anna Example"}, {"name": "Bo Test"}]
    w = stash_worker(Stash([sc]), Hinted(), HOTWORDS="Exampleville,Bo Test",
                     HOTWORDS_FROM_LIBRARY="1")
    w.run()
    assert w.models.hints == {"a.mp4": "Exampleville, Bo Test, Anna Example"}


def test_cove_performers_are_used(tmp_path):
    v = video(1, str(mkv(tmp_path / "a.mp4")), [EN])
    v["performers"] = [{"id": 5, "name": "Anna Example"}]
    w = Worker(config.from_env({"COVE_URL": "http://cove", "COVE_API_TOKEN": "tok",
                                "RUN_ONCE": "1", "HOTWORDS_FROM_LIBRARY": "1",
                                "PATH_FROM": "/", "PATH_TO": "/"}),
               status.Store(), client=FakeCove([v]))
    w.models = Hinted()
    w.bootstrap()
    w.run()
    assert w.models.hints == {"a.mp4": "Anna Example"}


def test_folder_names_files_nearest_wins(tmp_path):
    m = tmp_path / "m"
    for p in ("a.mkv", "sub/b.mkv", "sub/c.mkv", "deep/er/d.mkv"):
        mkv(m / p)
    (m / "subs.names").write_text("Anna Example\nBo Test, Cy Sample\n")
    (m / "sub" / "subs.names").write_text("Di Demo\n")
    (m / "sub" / "c.subs.names").write_text("Ed Else\n")
    w = folder_worker(m, tmp_path / "s")
    w.models = Hinted()
    w.run()
    top = "Anna Example, Bo Test, Cy Sample"
    assert w.models.hints == {"a.mkv": top, "b.mkv": "Di Demo",
                              "c.mkv": "Ed Else", "d.mkv": top}


def test_a_names_file_is_no_marker(tmp_path, caplog):
    mkv(tmp_path / "m" / "a.mkv")
    (tmp_path / "m" / "subs.names").write_text("")
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    assert [s["targets"] for s in w.library.poll()] == [["en"]]
    assert "ignoring" not in caplog.text


def seg(text, start=0.0):
    return types.SimpleNamespace(start=start, end=start + 2, text=text)


def test_the_hint_coming_back_as_speech_is_dropped():
    got = asr.clean([seg("Anna Example, Bo Test."), seg("Anna Example!", 5)],
                    hotwords="Anna Example, Bo Test")
    assert [c[2] for c in got] == ["Anna Example!"]


@pytest.mark.parametrize("lacks", [True, False])
def test_a_stash_without_the_field_still_answers_the_queue(monkeypatch, lacks):
    c, sent = Client("http://stash.invalid"), []

    def execute(query, variables=None):
        sent.append(query)
        if lacks and "performers" in query:
            raise StashError("Cannot query field")
        return {"findScenes": {"scenes": []}}
    monkeypatch.setattr(c, "execute", execute)
    assert c.want("performers { name }") is not lacks
    c.find_tagged_scenes(["1"])
    assert ("performers" in sent[-1]) is not lacks


def test_one_full_name_can_be_spoken():
    got = asr.clean([seg("Anna Example!")], hotwords="Anna Example")
    assert [c[2] for c in got] == ["Anna Example!"]
