"""Destinations that refuse a write, and files that are missing for a reason
other than being deleted."""

import errno
import os

import pytest

from scriptorium import config, outcomes, status, subtitles, tags
from scriptorium import worker as worker_mod
from scriptorium.folder import FolderLibrary
from scriptorium.worker import Worker

REQUESTS = {"t-en": tags.RequestTag("t-en", "subs:en", "en"),
            "t-ja": tags.RequestTag("t-ja", "subs:ja", "ja")}


class Models:
    def __init__(self, lang="en"):
        self.lang, self.transcribed = lang, []

    def get(self, name=None):
        return None

    def detect_language(self, path, duration):
        return self.lang, 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.transcribed.append(os.path.basename(path))
        return [(1.0, 3.0, "hello")], None


class Stash:
    """Scenes keep their request until set_scene_tags takes it off."""

    supports_captions = True

    def __init__(self, scenes):
        self.scenes = {s["id"]: s for s in scenes}
        self.updates, self.scans = [], []

    def find_tagged_scenes(self, ids):
        return [dict(s) for s in self.scenes.values()
                if any(t["id"] in REQUESTS for t in s["tags"])]

    def scene_tags(self, scene_id):
        return self.scenes[scene_id]["tags"]

    def set_scene_tags(self, scene_id, ids):
        self.updates.append((scene_id, list(ids)))
        self.scenes[scene_id]["tags"] = [{"id": i} for i in ids]

    def metadata_scan(self, paths):
        self.scans.append(list(paths))


def video(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("video")
    return path


def scene(sid, path, *tag_ids, caps=()):
    return {"id": sid, "title": None,
            "files": [{"path": str(path), "duration": 60.0}],
            "tags": [{"id": t} for t in tag_ids or ("t-en",)],
            "captions": [{"language_code": c, "caption_type": t}
                         for c, t in caps]}


def stash_worker(client, models=None, **env):
    w = Worker(config.from_env({"RUN_ONCE": "1", **env}), status.Store(),
               client=client)
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests=REQUESTS, done_id="d", failed_id="f")
    w.library.refresh_plan = lambda: w.library.plan
    w.models = models or Models()
    return w


def full_disk(monkeypatch, *shut):
    """Every write under these directories fails, though os.access allows it."""
    real_tmp, real_write = worker_mod.tempfile.TemporaryFile, subtitles.write_text

    def check(directory):
        if any(str(directory).startswith(str(s)) for s in shut):
            raise OSError(errno.ENOSPC, "No space left on device")

    def temporary(*a, **kw):
        check(kw["dir"])
        return real_tmp(*a, **kw)

    def write(text, dest):
        check(dest)
        return real_write(text, dest)

    monkeypatch.setattr(worker_mod.tempfile, "TemporaryFile", temporary)
    monkeypatch.setattr(subtitles, "write_text", write)


def test_a_full_disk_stops_the_queue_before_transcribing(tmp_path, monkeypatch):
    client = Stash([scene(str(i), video(tmp_path / d / "clip.mp4"))
                    for i, d in enumerate("abc")])
    full_disk(monkeypatch, tmp_path)
    w = stash_worker(client)
    assert w.run() == 1
    assert w.models.transcribed == []
    assert client.updates == []
    assert "No space left" in w.store.snapshot()["stage"]


def test_a_disk_that_fills_up_mid_transcription_tags_nothing(tmp_path, monkeypatch):
    client = Stash([scene(str(i), video(tmp_path / d / "clip.mp4"))
                    for i, d in enumerate("abc")])
    w = stash_worker(client)
    real = w.models.transcribe

    def transcribe(*a, **kw):
        full_disk(monkeypatch, tmp_path)
        return real(*a, **kw)
    w.models.transcribe = transcribe
    assert w.run() == 1
    assert w.models.transcribed == ["clip.mp4"]
    assert client.updates == []


def test_a_probe_leaves_nothing_behind(tmp_path):
    assert worker_mod._write_fault(tmp_path) is None
    assert list(tmp_path.iterdir()) == []


def test_a_dropped_mount_keeps_its_requests_while_another_is_up(tmp_path):
    up = video(tmp_path / "one" / "a.mp4")
    (tmp_path / "two").mkdir()                    # the bare mountpoint
    client = Stash([scene("1", tmp_path / "two" / "show" / "x.mp4"),
                    scene("2", up),
                    scene("3", tmp_path / "two" / "y.mp4")])
    assert stash_worker(client).run() == 0
    assert client.updates == [("2", ["d"])]


def test_a_deleted_folder_beside_others_still_fails(tmp_path):
    up = video(tmp_path / "one" / "a.mp4")
    client = Stash([scene("1", tmp_path / "gone" / "x.mp4"), scene("2", up)])
    stash_worker(client).run()
    assert client.updates == [("1", ["f"]), ("2", ["d"])]


def test_a_request_withdrawn_while_queued_is_not_worked_on(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4")),
                    scene("2", video(tmp_path / "b.mp4"))])
    w = stash_worker(client)
    real = w.models.transcribe

    def transcribe(*a, **kw):
        client.scenes["2"]["tags"] = [{"id": "other"}]
        return real(*a, **kw)
    w.models.transcribe = transcribe
    w.run()
    assert w.models.transcribed == ["a.mp4"]
    assert client.updates == [("1", ["d"])]


@pytest.mark.parametrize("caps, scans", [
    ((), 1), (None, 1), ("absent", 0), ((("en", "srt"),), 0)])
def test_an_existing_subtitle_is_scanned_only_if_unlisted(tmp_path, caps, scans):
    v = video(tmp_path / "a.mp4")
    (tmp_path / "a.en.srt").write_text("1\n")
    sc = scene("1", v, caps=caps if isinstance(caps, tuple) else ())
    if caps is None:
        sc["captions"] = None        # how Stash says a scene has none
    elif caps == "absent":
        del sc["captions"]           # a Stash without the field
    client = Stash([sc])
    stash_worker(client).run()
    assert client.updates == [("1", ["d"])]
    assert len(client.scans) == scans


def test_a_salvaged_transcript_is_scanned_when_the_translation_is_listed(tmp_path):
    v = video(tmp_path / "a.mp4")
    (tmp_path / "a.ja.srt").write_text("1\n")
    client = Stash([scene("1", v, "t-ja", caps=[("ja", "srt")])])
    w = stash_worker(client, REGENERATE="always", OLLAMA_URL="http://x")
    w.ollama.translate = lambda cues, src, dst, **kw: cues
    w.run()
    assert (tmp_path / "a.en.srt").exists()
    assert client.scans == [[str(tmp_path)]]


def test_english_from_the_second_model_names_that_model(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4"))])
    w = stash_worker(client, Models("ja"), TRANSLATE_MODEL="large-v3",
                     OUTPUT_FORMATS="vtt")
    w.run()
    text = (tmp_path / "a.en.vtt").read_text()
    assert '"asr_model": "large-v3"' in text
    assert "turbo" not in text


def test_a_dry_run_writes_nothing(tmp_path):
    client = Stash([scene("1", video(tmp_path / "a.mp4"), "t-ja", "t-en")])
    w = stash_worker(client, DRY_RUN="1", OLLAMA_URL="http://x")
    w.ollama.translate = lambda cues, src, dst, **kw: cues
    w.run()
    assert w.models.transcribed
    assert [p.name for p in tmp_path.iterdir()] == ["a.mp4"]
    assert client.updates == client.scans == []


def test_a_dry_run_keeps_a_stale_subtitle(tmp_path):
    v = video(tmp_path / "a.mp4")
    old = tmp_path / "a.fr.srt"
    old.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{subtitles.MARKER}\n")
    w = stash_worker(Stash([]), DRY_RUN="1")
    w.process_scene({**scene("1", v), "stale": [old]})
    assert old.exists()


def test_a_write_is_refused_once_the_video_is_out_of_sight(tmp_path, monkeypatch):
    v = video(tmp_path / "a.mp4")
    w = stash_worker(Stash([]))
    monkeypatch.setattr(worker_mod, "_visible", lambda p: False)
    with pytest.raises(FileNotFoundError):
        w.write([(1.0, 2.0, "x")], v, scene("1", v), "en", "en", 60.0)
    assert not (tmp_path / "a.en.srt").exists()


# -- folder mode ----------------------------------------------------------

def folder_worker(root, state, **env):
    cfg = config.from_env({"WATCH_DIRS": str(root), "WATCH_MIN_AGE": "0",
                           "STATE_DIR": str(state), "RUN_ONCE": "1",
                           "WATCH_LANGS": "en", **env})
    w = Worker(cfg, status.Store(), library=FolderLibrary(cfg))
    w.library.bootstrap()
    w.models = Models()
    return w


def test_folder_mode_offers_the_video_again_after_a_full_disk(tmp_path, monkeypatch):
    v = video(tmp_path / "m" / "a.mp4")
    with monkeypatch.context() as m:
        full_disk(m, tmp_path / "m")
        folder_worker(tmp_path / "m", tmp_path / "s").run()
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    assert [s["id"] for s in w.library.poll()] == [str(v)]


@pytest.mark.parametrize("name", ["subs.rar", "subs.bak", "a.subs.smi"])
def test_a_file_with_content_is_not_a_marker(tmp_path, name):
    video(tmp_path / "m" / "a.mp4")
    (tmp_path / "m" / name).write_bytes(b"Rar!\x1a\x07 and a lot more content")
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    assert [s["targets"] for s in w.library.poll()] == [["en"]]


def test_a_marker_holding_only_a_newline_still_counts(tmp_path):
    video(tmp_path / "m" / "a.mp4")
    (tmp_path / "m" / "subs.fr").write_text("\n")
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    assert [s["targets"] for s in w.library.poll()] == [["fr"]]


def test_a_directory_named_like_a_video_is_no_rival(tmp_path):
    v = video(tmp_path / "m" / "a.mp4")
    (tmp_path / "m" / "a.avi").mkdir()
    folder_worker(tmp_path / "m", tmp_path / "s").run()
    assert v.with_name("a.en.srt").exists()


def test_another_output_format_reopens_a_finished_video(tmp_path):
    video(tmp_path / "m" / "a.mp4")
    folder_worker(tmp_path / "m", tmp_path / "s").run()
    assert folder_worker(tmp_path / "m", tmp_path / "s").library.poll() == []
    folder_worker(tmp_path / "m", tmp_path / "s", OUTPUT_FORMATS="srt,vtt").run()
    assert (tmp_path / "m" / "a.en.vtt").exists()
    w = folder_worker(tmp_path / "m", tmp_path / "s", OUTPUT_FORMATS="srt,vtt")
    assert w.library.poll() == []


def test_a_ledger_without_formats_stays_done(tmp_path):
    # As v0.11 wrote it: upgrading must not listen to the library again.
    video(tmp_path / "m" / "a.mp4")
    w = folder_worker(tmp_path / "m", tmp_path / "s")
    w.run()
    for entry in w.library.ledger.entries.values():
        del entry["formats"]
    w.library.ledger.save()
    assert folder_worker(tmp_path / "m", tmp_path / "s").library.poll() == []


# -- the file itself ------------------------------------------------------

def test_a_name_at_the_length_limit_can_still_be_written(tmp_path):
    dest = tmp_path / ("a" * 248 + ".en.srt")
    subtitles.write_text("x", dest)
    assert [p.name for p in tmp_path.iterdir()] == [dest.name]


def test_a_transcript_that_is_not_utf8_is_not_reused(tmp_path):
    f = tmp_path / "a.fr.srt"
    f.write_bytes("1\n00:00:01,000 --> 00:00:02,000\nélève\n".encode("cp1252"))
    assert subtitles.load(f) is None


@pytest.mark.parametrize("env", [{"ANNOTATE_SECONDS": "0"},
                                 {"ANNOTATE_SECONDS": "nan"},
                                 {"ANNOTATE_GAP": "-1"}])
def test_a_marker_that_could_not_be_shown_is_refused(env):
    with pytest.raises(config.ConfigError):
        config.from_env(env)
    if "ANNOTATE_SECONDS" in env:
        config.from_env({**env, "ANNOTATE": "none"})


def test_unwritable_is_still_a_block():
    assert issubclass(outcomes.Unwritable, outcomes.Blocked)


def refuse_writes(monkeypatch):
    """The probe passes, the subtitle does not: a nearly full disk."""
    real = subtitles.write_text

    def write(text, dest):
        if str(dest).endswith(".srt"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(text, dest)
    monkeypatch.setattr(subtitles, "write_text", write)


def test_a_late_write_failure_backs_off_and_then_fails(tmp_path, monkeypatch):
    v = video(tmp_path / "m" / "a.mp4")
    refuse_writes(monkeypatch)
    w = folder_worker(tmp_path / "m", tmp_path / "s", RETRY_TRANSIENT="2")
    clock = [0.0]
    w._now = lambda: clock[0]
    for _ in range(3):
        w.run()
    assert len(w.models.transcribed) == 1          # waiting out the backoff
    for _ in range(4):
        clock[0] += worker_mod.RETRY_MAX
        w.run()
    assert len(w.models.transcribed) == 3
    assert w.library.ledger.entries[str(v)]["result"] == "failed"


def test_a_late_write_failure_does_not_hold_up_a_healthy_folder(tmp_path,
                                                                monkeypatch):
    client = Stash([scene("1", video(tmp_path / "a" / "x.mp4")),
                    scene("2", video(tmp_path / "b" / "y.mp4"))])
    real = subtitles.write_text

    def write(text, dest):
        if dest.parent.name == "a":
            raise OSError(errno.EDQUOT, "Quota exceeded")
        return real(text, dest)
    monkeypatch.setattr(subtitles, "write_text", write)
    stash_worker(client).run()
    assert client.updates == [("2", ["d"])]
