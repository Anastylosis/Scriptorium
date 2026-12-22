"""Asking for a failed video again from the status page, in each mode."""

import json

import pytest
from test_cove import EN, FakeCove
from test_cove import video as cove_video
from test_retry_transient import transient
from test_write_faults import Models, Stash, folder_worker, scene, stash_worker, video

from scriptorium import config, outcomes, status, tags
from scriptorium.history import History
from scriptorium.worker import RETRY_FIRST, Worker


def fails_once(w):
    """The first attempt fails for good, later ones run for real."""
    real, left = w.process_scene, [outcomes.failed("broken")]
    w.process_scene = lambda s: left.pop() if left else real(s)


def press(w):
    (_, key, state), *_ = w.history.search(failed=True)
    assert state == "retry"
    w.control.request_retry(w.history.ask_again(key))


def cove_worker(client, **env):
    w = Worker(config.from_env({"COVE_URL": "http://cove", "COVE_API_TOKEN": "tok",
                                "RUN_ONCE": "1",
                                "PATH_FROM": "/data", "PATH_TO": "/data", **env}),
               status.Store(), client=client)
    w.models = Models()
    w.library.bootstrap()
    return w


def test_stash(tmp_path):
    v = video(tmp_path / "a.mp4")
    client = Stash([scene("1", v)])
    w = stash_worker(client)
    client.scenes["1"]["tags"].append({"id": "mine"})
    fails_once(w)
    w.run()
    assert set(client.updates[-1][1]) == {"f", "mine"}
    w.run()
    assert w.models.transcribed == []            # failed stays failed
    press(w)
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    assert set(client.updates[-2][1]) == {"t-en", "mine"}
    assert set(client.updates[-1][1]) == {"d", "mine"}
    assert w.history.search(failed=True)[0][2] == ""


def test_cove(tmp_path):
    v = video(tmp_path / "a.mp4")
    client = FakeCove([cove_video(1, str(v), [EN])])
    w = cove_worker(client, PATH_FROM=str(tmp_path), PATH_TO=str(tmp_path))
    fails_once(w)
    w.run()
    assert client.videos[1]["tagIds"] == [int(w.library.failed_id)]
    press(w)
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    assert client.videos[1]["tagIds"] == [int(w.library.done_id)]


def test_folder_across_a_restart(tmp_path):
    media, state = tmp_path / "m", tmp_path / "s"
    v = video(media / "a.mp4")

    def start():
        w = folder_worker(media, state)
        w.history = History(state, "folder")
        w.history.load()
        return w
    w = start()
    fails_once(w)
    w.run()
    w = start()
    w.run()
    assert w.models.transcribed == []
    press(w)
    w._apply_retries()
    w = start()                                  # the request is on disk
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    entry = json.loads((state / "ledger.json").read_text())[str(v)]
    assert entry["result"] == "ok" and "again" not in entry
    w.run()
    assert w.models.transcribed == ["a.mp4"]


def test_a_scene_waiting_out_its_backoff_is_tried_at_once(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4"))])
    w = stash_worker(client)
    clock = [0.0]
    w._now = lambda: clock[0]
    real, w.process_scene = w.process_scene, lambda s: transient()
    w.run()
    (held,) = w.store.snapshot()["held"]
    assert held["why"] == "LLM unreachable" and held["tries"] == 1
    assert 0 < held["due"] - status.time.time() <= RETRY_FIRST
    w.process_scene = real
    w.run()
    assert w.models.transcribed == []
    press(w)
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    assert w.store.snapshot()["held"] == []


@pytest.mark.parametrize("gone", ["scene", "tag"])
def test_what_cannot_be_asked_again_says_so(tmp_path, gone):
    client = Stash([scene("1", video(tmp_path / "a.mp4"))])
    w = stash_worker(client)
    fails_once(w)
    w.run()
    if gone == "scene":
        client.scene_tags = lambda sid: None
    else:
        w.library.plan = tags.Plan()
    press(w)
    w._apply_retries()
    assert "could not queue" in w.store.snapshot()["poll_note"]
    assert w.history.search()[0][2] == "retry"
    assert len(client.updates) == 1


@pytest.mark.parametrize("entry", [
    {"id": "1", "ok": False},                                      # before 0.13
    {"id": "1", "ok": False, "library": "cove", "asked": ["subs:en"]},
    {"id": "1", "ok": False, "library": "stash", "asked": []}])
def test_an_entry_that_does_not_say_enough_has_no_button(tmp_path, entry):
    (tmp_path / "history.jsonl").write_text(json.dumps(entry) + "\n")
    h = History(tmp_path, "stash")
    h.load()
    assert h.search()[0][2] == ""
    assert h.ask_again(h.search()[0][1]) is None


def test_the_queue_is_named_while_it_is_worked_through(tmp_path):
    client = Stash([scene(str(i), video(tmp_path / f"{i}.mp4")) for i in range(3)])
    w = stash_worker(client)
    real, seen = w.process_scene, []

    def spy(s):
        seen.append([u["title"] for u in w.store.snapshot()["upcoming"]])
        return real(s)
    w.process_scene = spy
    w.run()
    assert seen == [["1.mp4", "2.mp4"], ["2.mp4"], []]
    assert w.store.snapshot()["health"]["library"]["ok"] is True


def test_a_scene_redone_since_the_button_was_pressed_is_not_done_twice(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4"))])
    w = stash_worker(client, REGENERATE="if-ours")
    fails_once(w)
    w.run()
    client.scenes["1"]["tags"] = [{"id": "t-en"}]          # by hand
    real = w.process_scene

    def pressed_meanwhile(s):
        press(w)
        return real(s)
    w.process_scene = pressed_meanwhile
    w.run()
    w.process_scene = real
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    assert client.updates[-1] == ("1", ["d"])


def test_a_button_pressed_mid_queue_does_not_wait_for_its_end(tmp_path):
    client = Stash([scene(str(i), video(tmp_path / f"{i}.mp4")) for i in range(3)])
    w = stash_worker(client)
    fails_once(w)
    real, tagged = w.process_scene, []

    def spy(s):
        if s["id"] == "1":
            press(w)
        tagged.append([t["id"] for t in client.scenes["0"]["tags"]])
        return real(s)
    w.process_scene = spy
    w.run()
    assert tagged == [["t-en"], ["f"], ["t-en"]]


def test_a_retry_that_fails_again_or_is_withdrawn_can_be_pressed_again(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4"))])
    w = stash_worker(client)
    w.process_scene = lambda s: outcomes.failed("broken")
    w.run()
    press(w)
    w.run()
    press(w)
    w._apply_retries()
    assert w.history.search()[0][2] == "asked"
    client.scenes["1"]["tags"] = []
    w.run()
    assert w.history.search()[0][2] == "retry"


def test_an_error_mid_queue_leaves_the_rest_counted(tmp_path):
    client = Stash([scene(str(i), video(tmp_path / f"{i}.mp4")) for i in range(3)])
    w = stash_worker(client)

    def stop(s):
        raise outcomes.Blocked("model will not load")
    w.process_scene = stop
    assert w.run() == 1
    snap = w.store.snapshot()
    assert snap["queue"] == 3 and len(snap["upcoming"]) == 3


def test_a_long_list_of_held_scenes_is_cut_but_counted(tmp_path):
    client = Stash([scene(str(i), video(tmp_path / f"{i}.mp4")) for i in range(70)])
    w = stash_worker(client)
    w.process_scene = lambda s: transient()
    w.run()
    snap = w.store.snapshot()
    assert (len(snap["held"]), snap["held_count"], snap["retry_waiting"]) == (50, 70, 70)


def test_a_ledger_that_cannot_be_saved_does_not_retry_in_secret(tmp_path,
                                                               monkeypatch):
    v = video(tmp_path / "m" / "a.mp4")
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    fails_once(w)
    w.run()

    def full():
        raise OSError("disk full")
    monkeypatch.setattr(w.library.ledger, "save", full)
    press(w)
    w._apply_retries()
    assert "disk full" in w.store.snapshot()["poll_note"]
    assert "again" not in w.library.ledger.entries[str(v)]


def test_the_history_reaches_back_a_thousand_scenes(tmp_path):
    rows = [json.dumps({"id": str(i), "title": f"clip{i}"}) for i in range(1000)]
    (tmp_path / "history.jsonl").write_text("\n".join(rows) + "\n")
    h = History(tmp_path, "stash")
    h.load()
    assert len(h.search("clip0")) == 1 and len(h.recent()) == 100
