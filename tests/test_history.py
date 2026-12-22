"""The finished-scene history: on disk when it can be, in memory when not."""

import http.client
import json
import logging

import pytest

from scriptorium import config, outcomes, status
from scriptorium.history import KEEP, NAME, History
from scriptorium.worker import Worker

SCENE = {"id": "7", "title": "Clip", "files": [{"path": "/data/a/clip.mp4"}]}


def ok():
    return outcomes.Scene(targets=(outcomes.Target("en", outcomes.WRITTEN, "3 cues"),))


def bad():
    return outcomes.failed("language detection too uncertain: en at 27% "
                           "(MIN_LANG_CONFIDENCE=0.5)")


def lines(tmp_path):
    return (tmp_path / NAME).read_text().splitlines()


def test_each_scene_is_appended_with_its_fields(tmp_path):
    h = History(tmp_path)
    h.load()
    h.record(SCENE, ok())
    h.record(SCENE, bad())
    first, second = (json.loads(x) for x in lines(tmp_path))
    assert first["ok"] is True and first["summary"] == "en: written (3 cues)"
    assert second["ok"] is False and "too uncertain" in second["summary"]
    assert (first["id"], first["title"], first["path"]) == (
        "7", "Clip", "/data/a/clip.mp4")
    assert first["at"]


def test_it_survives_a_new_instance_newest_first(tmp_path):
    h = History(tmp_path)
    h.load()
    h.record({**SCENE, "id": "1"}, ok())
    h.record({**SCENE, "id": "2"}, bad())
    again = History(tmp_path)
    again.load()
    assert [e["id"] for e in again.recent()] == ["2", "1"]


def test_the_file_is_trimmed_to_the_last_thousand_at_startup(tmp_path):
    rows = [json.dumps({"id": str(i)}) for i in range(KEEP + 50)]
    (tmp_path / NAME).write_text("\n".join(rows) + "\n")
    h = History(tmp_path)
    h.load()
    kept = lines(tmp_path)
    assert len(kept) == KEEP
    assert json.loads(kept[0])["id"] == "50"
    assert h.recent()[0]["id"] == str(KEEP + 49)
    assert not (tmp_path / (NAME + ".part")).exists()


def test_a_corrupt_line_is_skipped(tmp_path):
    (tmp_path / NAME).write_text('{"id": "1"}\nnot json\n[1]\n{"id": "2"}\n')
    h = History(tmp_path)
    h.load()
    assert [e["id"] for e in h.recent()] == ["2", "1"]


def test_a_missing_directory_is_memory_only_and_not_created(tmp_path, caplog):
    missing = tmp_path / "state"
    h = History(missing)
    with caplog.at_level(logging.INFO):
        h.load()
    h.record(SCENE, ok())
    assert not missing.exists()
    assert len(h.recent()) == 1
    assert sum("in-memory only" in r.message for r in caplog.records) == 1


def test_an_unwritable_directory_is_memory_only(tmp_path, monkeypatch):
    monkeypatch.setattr("scriptorium.history.os.access", lambda *a: False)
    h = History(tmp_path)
    h.load()
    h.record(SCENE, ok())
    assert not (tmp_path / NAME).exists()
    assert len(h.recent()) == 1


def test_a_failing_append_never_raises(tmp_path, monkeypatch):
    h = History(tmp_path)
    h.load()

    def refuse(*a, **k):
        raise PermissionError("read-only")

    monkeypatch.setattr("builtins.open", refuse)
    h.record(SCENE, ok())
    assert len(h.recent()) == 1


class Library:
    def requested(self):
        return []

    def waiting_hint(self):
        return None

    def label(self):
        return "fake"

    def poll(self):
        return [SCENE]

    def parent_of(self, scene):
        return "/data/a"

    def targets_for(self, scene):
        return ["en"]

    def request_names(self, scene):
        return ["subs:en"]

    def finish(self, scene, result):
        pass

    def flush(self, pending):
        pass


def run_loop(tmp_path, env):
    h = History(tmp_path)
    h.load()
    cfg = config.from_env({"RUN_ONCE": "1", **env})
    w = Worker(cfg, status.Store(), library=Library(), history=h)
    w.process_scene = lambda scene: bad()
    w._loop(set())
    return h


def test_the_run_loop_records_the_outcome(tmp_path):
    h = run_loop(tmp_path, {})
    assert h.recent()[0]["ok"] is False
    assert len(lines(tmp_path)) == 1


def test_nothing_is_written_in_dry_run(tmp_path):
    h = run_loop(tmp_path, {"DRY_RUN": "1"})
    assert h.recent() == []
    assert not (tmp_path / NAME).exists()


class Ring:
    def lines(self):
        return []


class Control:
    paused = False


@pytest.fixture
def served(tmp_path):
    h = History(tmp_path)
    h.load()
    srv = status.serve(status.Store(), Ring(), Control(), "127.0.0.1", 0,
                       history=h)
    yield srv.server_address[1], h
    srv.shutdown()
    srv.server_close()


def test_history_endpoint_is_newest_first_and_json_is_unchanged(served):
    port, h = served
    h.record({**SCENE, "id": "1"}, ok())
    h.record({**SCENE, "id": "2"}, bad())
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/history")
    r = conn.getresponse()
    body = json.loads(r.read())
    assert r.status == 200
    assert [e["id"] for e in body] == ["2", "1"]
    conn.request("GET", "/json")
    snap = json.loads(conn.getresponse().read())
    assert "history" not in snap and "completed" in snap
    conn.close()
