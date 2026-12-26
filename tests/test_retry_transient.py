"""A translation the LLM was not there for is asked again, not failed."""

import urllib.error

from scriptorium import config, outcomes, status, tags
from scriptorium.worker import RETRY_FIRST, RETRY_MAX, Worker

CUES = [(1.0, 3.0, "ネコ"), (4.0, 6.0, "イヌ")]


class Queue:
    """Serves every scene still carrying its request, one poll per call."""

    def __init__(self, scenes, each_poll=()):
        self.scenes = {s["id"]: s for s in scenes}
        self.each_poll = list(each_poll)
        self.polls = 0
        self.scans = []
        self.updates = []
        self.supports_captions = True

    def find_tagged_scenes(self, ids):
        hook = self.each_poll[self.polls]
        self.polls += 1
        hook()
        return list(self.scenes.values())

    def scene_tags(self, scene_id):
        return self.scenes[scene_id]["tags"]

    def set_scene_tags(self, scene_id, ids):
        self.updates.append((scene_id, list(ids)))
        del self.scenes[scene_id]

    def metadata_scan(self, paths):
        self.scans.append(list(paths))


def scene(sid, path="/data/clip.mp4"):
    return {"id": sid, "files": [{"path": path, "duration": 60.0}],
            "tags": [{"id": "t"}], "captions": []}


def transient():
    return outcomes.Scene(targets=(
        outcomes.Target("en", outcomes.TRANSIENT, "translation failed: refused"),))


def written():
    return outcomes.Scene(targets=(outcomes.Target("en", outcomes.WRITTEN),))


def worker(client, env=None):
    w = Worker(config.from_env({"POLL_SECONDS": "1", **(env or {})}),
               status.Store(), client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")},
                               done_id="d", failed_id="f")
    w.library.refresh_plan = lambda: w.library.plan
    return w


def polls(w, clock, *times):
    """One poll at each of `times`, then one that stops before any work."""
    def at(t):
        def hook():
            clock[0] = t
        return hook
    return [at(t) for t in times] + [w.control.request_stop]


def looped(scenes, results, times, env=None):
    client = Queue(scenes)
    w = worker(client, env)
    clock = [0.0]
    w._now = lambda: clock[0]
    client.each_poll = polls(w, clock, *times)
    seen = []

    def fake(s):
        seen.append(s["id"])
        return results(s)

    w.process_scene = fake
    w.run()
    return client, w, seen


def test_an_unreachable_llm_leaves_the_request_in_place():
    client, w, seen = looped([scene("1")], lambda s: transient(), [0])
    assert seen == ["1"]
    assert client.updates == []
    assert w.store.snapshot()["retry_waiting"] == 1


def test_a_scene_waiting_out_its_backoff_is_not_offered_or_counted():
    client = Queue([scene("1")])
    w = worker(client)
    clock = [0.0]
    w._now = lambda: clock[0]
    first, second, stop = polls(w, clock, 0, RETRY_FIRST - 1)

    def arrives():
        second()
        client.scenes["2"] = scene("2", "/data/b/two.mp4")

    client.each_poll = [first, arrives, stop]
    seen, queued = [], []

    def fake(s):
        seen.append(s["id"])
        queued.append(w.store.snapshot()["queue"])
        return transient() if s["id"] == "1" else written()

    w.process_scene = fake
    w.run()
    # Scene 2 arrived while scene 1 was waiting: it is done at once, and
    # scene 1 is neither offered nor counted as queue work.
    assert seen == ["1", "2"]
    assert queued == [0, 0]
    assert client.updates == [("2", ["d"])]
    assert w.store.snapshot()["retry_waiting"] == 1


def test_the_scene_is_retried_once_the_backoff_has_passed():
    answers = iter([transient(), written()])
    client, w, seen = looped([scene("1")], lambda s: next(answers),
                             [0, RETRY_FIRST])
    assert seen == ["1", "1"]
    assert client.updates == [("1", ["d"])]
    assert w._retries == {}


def test_the_backoff_doubles_and_is_capped():
    times = [0]
    for _ in range(6):
        times.append(times[-1] + RETRY_MAX)
    client = Queue([scene("1")])
    w = worker(client, {"RETRY_TRANSIENT": "10"})
    clock = [0.0]
    w._now = lambda: clock[0]
    client.each_poll = polls(w, clock, *times)
    delays = []

    def fake(s):
        return transient()

    w.process_scene = fake
    orig = w._retry_later

    def spy(s):
        ok = orig(s)
        delays.append(w._retries[s["id"]][1] - clock[0])
        return ok

    w._retry_later = spy
    w.run()
    assert delays == [300, 600, 1200, 2400, 3600, 3600, 3600]


def test_a_spent_budget_finishes_the_scene_as_failed():
    client, _, seen = looped([scene("1")], lambda s: transient(),
                             [0, 10_000, 20_000],
                             env={"RETRY_TRANSIENT": "2"})
    assert seen == ["1", "1", "1"]
    assert client.updates == [("1", ["f"])]


def test_retry_transient_zero_fails_at_once_as_before():
    client = looped([scene("1")], lambda s: transient(), [0],
                    env={"RETRY_TRANSIENT": "0"})[0]
    assert client.updates == [("1", ["f"])]


def test_a_hard_failure_beside_a_transient_one_is_not_retried():
    both = outcomes.Scene(targets=(
        outcomes.Target("en", outcomes.TRANSIENT),
        outcomes.Target("es", outcomes.ERROR)))
    client = looped([scene("1")], lambda s: both, [0])[0]
    assert client.updates == [("1", ["f"])]


def test_run_once_leaves_the_scene_queued_and_exits_cleanly():
    client = Queue([scene("1")], each_poll=[lambda: None])
    w = worker(client, {"RUN_ONCE": "1"})
    w.process_scene = lambda s: transient()
    assert w.run() == 0
    assert client.updates == []


# -- through the real process_scene ----------------------------------------

class Models:
    def __init__(self):
        self.transcribed = 0

    def detect_language(self, path, duration):
        return "ja", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.transcribed += 1
        return list(CUES), None


class Ollama:
    def __init__(self, failures):
        self.failures = failures

    def ready(self):
        return True

    def translate(self, cues, src, dst, on_progress=None):
        self.given = len(cues)
        if self.failures:
            self.failures -= 1
            raise urllib.error.URLError("Connection refused")
        return [(s, e, "cat") for s, e, _ in cues]


def test_the_salvage_is_scanned_and_the_retry_does_not_transcribe_again(tmp_path):
    (tmp_path / "clip.mp4").write_bytes(b"")
    client = Queue([scene("1")])
    w = worker(client, {"OLLAMA_URL": "http://o", "PATH_FROM": "/data",
                        "PATH_TO": str(tmp_path)})
    w.models, w.ollama = Models(), Ollama(failures=1)
    clock = [0.0]
    w._now = lambda: clock[0]
    first, second, stop = polls(w, clock, 0, RETRY_FIRST)
    after_first = []

    def retry():
        after_first.append((list(client.scans), list(client.updates)))
        second()

    client.each_poll = [first, retry, stop]
    w.run()

    # The transcript kept from the first attempt reaches Stash even though
    # the scene was not finished.
    assert after_first == [([["/data"]], [])]
    assert client.updates == [("1", ["d"])]
    assert w.models.transcribed == 1
    assert w.ollama.given == len(CUES), "translated from the transcript alone"
    assert (tmp_path / "clip.ja.srt").exists()
    assert (tmp_path / "clip.en.srt").exists()


def test_a_translation_the_llm_refused_is_still_a_hard_failure(tmp_path):
    from scriptorium.translate import TranslateError

    class Refuses(Ollama):
        def translate(self, cues, src, dst, on_progress=None):
            raise TranslateError("line at cue 0: empty reply")

    video = tmp_path / "clip.mp4"
    video.write_bytes(b"")
    w = worker(Queue([]), {"OLLAMA_URL": "http://o"})
    w.ollama = Refuses(0)
    _, _, why = w._via_llm(video, {"captions": []}, "ja", "en",
                           {"ja": list(CUES)}, 60.0)
    assert why[0] == outcomes.ERROR


def test_an_outcome_that_cannot_be_recorded_is_not_redone_every_poll():
    class Refusing(Queue):
        def set_scene_tags(self, scene_id, ids):
            raise OSError("no")

    client = Refusing([scene("1")])
    w = worker(client)
    clock = [0.0]
    w._now = lambda: clock[0]
    client.each_poll = polls(w, clock, 0, 10, RETRY_FIRST, RETRY_FIRST + 10,
                             RETRY_FIRST * 3)
    seen = []
    w.process_scene = lambda s: seen.append(clock[0]) or written()
    w.run()
    assert seen == [0, RETRY_FIRST, RETRY_FIRST * 3]
    held = w.store.snapshot()["held"][0]
    assert held["why"] == "its outcome could not be recorded" and not held["budget"]


def test_one_of_two_requests_can_be_taken_back_while_waiting():
    client = Queue([scene("1"), scene("2")])
    w = worker(client)
    w.library.plan = tags.Plan(requests={
        t: tags.RequestTag(t, f"subs:{t}", t) for t in ("en", "es", "fr")})
    both = [{"id": "en"}, {"id": "es"}]
    client.scenes["1"]["tags"] = client.scenes["2"]["tags"] = both
    client.each_poll = [lambda: None, w.control.request_stop]
    # A tag added meanwhile is the next poll's.
    client.scene_tags = lambda sid: [{"id": "en"}, {"id": "fr"}]
    asked = []
    w.process_scene = lambda s: asked.append(w.library.targets_for(s)) or written()
    w.run()
    assert asked == [["en", "es"], ["en"]]
    assert client.updates[1] == ("2", ["d", "fr"])
