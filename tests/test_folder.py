"""Folder mode: a watched mount, marker files, and the ledger.

The library is exercised through its real seams — a real tree on disk and a
real ledger file — because every hazard here is a filesystem one.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

from scriptorium import config, outcomes, status
from scriptorium.folder import (
    FolderLibrary,
    Ledger,
    ignored_stash_settings,
    read_markers,
    sibling_captions,
)
from scriptorium.library import StashLibrary, open_library
from scriptorium.worker import Worker


def cfg_for(root, **env):
    return config.from_env({"WATCH_DIRS": str(root), "WATCH_MIN_AGE": "0",
                            "STATE_DIR": str(root / ".state"), **env})


def library(root, **env):
    lib = FolderLibrary(cfg_for(root, **env))
    lib.bootstrap()
    return lib


def video(path, text="video"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def targets(lib):
    return {os.path.basename(s["id"]): s["targets"] for s in lib.poll()}


# -- choosing the library -------------------------------------------------

def test_watch_dirs_selects_folder_mode(tmp_path):
    assert isinstance(open_library(cfg_for(tmp_path)), FolderLibrary)
    assert isinstance(open_library(config.from_env({}), client=object()),
                      StashLibrary)


def test_stash_url_and_watch_dirs_together_are_refused(tmp_path):
    with pytest.raises(config.ConfigError) as e:
        config.from_env({"WATCH_DIRS": str(tmp_path), "STASH_URL": "http://s"})
    assert "one library" in str(e.value)


def test_a_watched_directory_that_is_not_there_fails_at_startup(tmp_path):
    lib = FolderLibrary(cfg_for(tmp_path / "nope"))
    with pytest.raises(RuntimeError) as e:
        lib.bootstrap()
    assert "Check the mount" in str(e.value)


# -- marker files ---------------------------------------------------------

def test_markers_name_directory_and_per_file_requests():
    here, per_file, bad = read_markers(
        ["subs.en", "subs.es", "otra.subs.auto", "otra.mkv.subs.fr", "clip.mkv"])
    assert here == ["en", "es"]
    assert per_file == {"otra": ["auto"], "otra.mkv": ["fr"]}
    assert bad == []


def test_a_marker_stash_could_never_attach_is_rejected():
    here, _, bad = read_markers(["subs.pt-BR", "subs.xx", "subs.eng"])
    assert here == ["en"], "three-letter codes normalise, like the tags do"
    assert sorted(bad) == ["subs.pt-BR", "subs.xx"]


def test_no_marker_anywhere_means_the_spoken_language(tmp_path):
    video(tmp_path / "clip.mkv")
    assert targets(library(tmp_path)) == {"clip.mkv": ["auto"]}


def test_watch_langs_sets_the_default(tmp_path):
    video(tmp_path / "clip.mkv")
    assert targets(library(tmp_path, WATCH_LANGS="en,es")) == {"clip.mkv": ["en", "es"]}


def test_a_directory_marker_covers_everything_under_it(tmp_path):
    video(tmp_path / "clip.mkv")
    video(tmp_path / "deep" / "other.mp4")
    (tmp_path / "subs.en").write_text("")
    assert targets(library(tmp_path)) == {"clip.mkv": ["en"], "other.mp4": ["en"]}


def test_the_nearest_marker_wins(tmp_path):
    # Replacing rather than adding: a marker further down is how you say
    # "not that, this" about one shelf of the library.
    video(tmp_path / "clip.mkv")
    (tmp_path / "subs.en").write_text("")
    video(tmp_path / "spanish" / "pelicula.mkv")
    (tmp_path / "spanish" / "subs.es").write_text("")
    assert targets(library(tmp_path)) == {"clip.mkv": ["en"], "pelicula.mkv": ["es"]}


def test_a_per_file_marker_overrides_its_directory(tmp_path):
    video(tmp_path / "one.mkv")
    video(tmp_path / "two.mkv")
    (tmp_path / "subs.en").write_text("")
    (tmp_path / "two.subs.auto").write_text("")
    assert targets(library(tmp_path)) == {"one.mkv": ["en"], "two.mkv": ["auto"]}


def test_a_per_file_marker_may_carry_the_video_extension(tmp_path):
    video(tmp_path / "two.mkv")
    (tmp_path / "two.mkv.subs.fr").write_text("")
    assert targets(library(tmp_path)) == {"two.mkv": ["fr"]}


def test_only_video_files_and_visible_directories_are_offered(tmp_path):
    video(tmp_path / "clip.mkv")
    video(tmp_path / "notes.txt")
    video(tmp_path / ".trash" / "deleted.mkv")
    assert list(targets(library(tmp_path))) == ["clip.mkv"]


def test_a_copy_onto_a_nas_whose_clock_is_fast_is_left_alone_too(tmp_path):
    f = tmp_path / "clip.mkv"
    video(f)
    os.utime(f, (time.time() + 30,) * 2)
    assert library(tmp_path, WATCH_MIN_AGE="60").poll() == []
    # A date far ahead is not a copy in progress, and must not wait for years.
    os.utime(f, (time.time() + 86400,) * 2)
    assert len(library(tmp_path, WATCH_MIN_AGE="60").poll()) == 1


def test_a_file_still_being_copied_in_is_left_alone(tmp_path):
    video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_MIN_AGE="600")
    assert lib.poll() == []


def test_a_video_dated_in_the_future_is_not_stuck_settling(tmp_path):
    clip = video(tmp_path / "clip.mkv")
    future = time.time() + 3600
    os.utime(clip, (future, future))
    assert list(targets(library(tmp_path))) == ["clip.mkv"]


# -- what is already on disk ----------------------------------------------

def test_sibling_subtitles_are_reported_the_way_stash_reports_captions(tmp_path):
    path = video(tmp_path / "clip.mkv")
    (tmp_path / "clip.en.srt").write_text("")
    (tmp_path / "clip.eng.vtt").write_text("")
    (tmp_path / "clip.srt").write_text("")          # no language: not a caption
    (tmp_path / "clip.pt-BR.srt").write_text("")    # Stash could not attach it
    assert sibling_captions(path) == [
        {"language_code": "en", "caption_type": "srt"},
        {"language_code": "eng", "caption_type": "vtt"},
    ]


def test_a_video_whose_name_holds_glob_characters_is_matched_literally(tmp_path):
    path = video(tmp_path / "clip [2024].mkv")
    (tmp_path / "clip [2024].en.srt").write_text("")
    assert sibling_captions(path) == [{"language_code": "en", "caption_type": "srt"}]


# -- the ledger -----------------------------------------------------------

def stat_of(path):
    st = path.stat()
    return st.st_size, st.st_mtime


def test_a_recorded_file_is_not_offered_again(tmp_path):
    path = video(tmp_path / "clip.mkv")
    out = tmp_path / "clip.en.srt"
    out.write_text("1\n")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], True, [out])
    assert lib.poll() == []


def test_a_changed_video_comes_back(tmp_path):
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], True, [])
    path.write_text("video, re-encoded")
    assert len(lib.poll()) == 1


def test_a_new_marker_reopens_a_finished_file(tmp_path):
    # The request grew. Nothing about the video changed, but nobody has
    # produced the language that was just asked for.
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], True, [])
    assert lib.poll() == []
    (tmp_path / "subs.es").write_text("")
    assert targets(lib) == {"clip.mkv": ["es"]}


def test_deleting_a_subtitle_asks_for_it_again(tmp_path):
    path = video(tmp_path / "clip.mkv")
    out = tmp_path / "clip.en.srt"
    out.write_text("1\n")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], True, [out])
    out.unlink()
    assert len(lib.poll()) == 1


def test_a_failure_is_remembered_the_way_subs_failed_is(tmp_path):
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], False, [])
    assert lib.poll() == []

    retry = library(tmp_path, WATCH_LANGS="en", WATCH_RETRY_FAILED="1")
    assert len(retry.poll()) == 1


def test_a_failure_is_not_retried_again_within_the_same_start_up(tmp_path):
    # Retried every poll, a file that always fails was transcribed in full
    # every poll for as long as the worker ran.
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en", WATCH_RETRY_FAILED="1")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], False, [])
    assert lib.poll() == []


def test_the_ledger_survives_a_restart(tmp_path):
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    size, mtime = stat_of(path)
    lib.ledger.record(path, size, mtime, ["en"], True, [])
    assert library(tmp_path, WATCH_LANGS="en").poll() == []


def test_an_unreadable_ledger_is_not_a_reason_to_refuse_to_start(tmp_path):
    state = tmp_path / ".state"
    state.mkdir()
    (state / "ledger.json").write_text("{not json")
    video(tmp_path / "clip.mkv")
    assert len(library(tmp_path).poll()) == 1


@pytest.mark.parametrize("body", ["[]", '"x"', '{"a": 1, "b": []}'])
def test_a_ledger_of_the_wrong_shape_is_ignored_like_a_corrupt_one(
        tmp_path, body):
    state = tmp_path / ".state"
    state.mkdir()
    (state / "ledger.json").write_text(body)
    video(tmp_path / "clip.mkv")
    assert len(library(tmp_path).poll()) == 1


@pytest.mark.parametrize("bad", [{"mtime": "soon"}, {"mtime": None},
                                 {"mtime": 1.0, "requested": "en"},
                                 {"mtime": 1.0, "wrote": [1]},
                                 {"mtime": 1.0, "requested": [["en"]]},
                                 {"mtime": 1.0, "stale": [None]},
                                 {"mtime": float("nan")},
                                 {"mtime": float("inf")}])
def test_a_malformed_entry_is_dropped_and_the_poll_survives(tmp_path, bad):
    # int() on a bad mtime used to raise inside poll(), on every poll, for
    # the life of the ledger.
    path = video(tmp_path / "clip.mkv")
    state = tmp_path / ".state"
    state.mkdir()
    entry = {"size": path.stat().st_size, "requested": ["en"],
             "result": "ok", "wrote": []}
    entry.update(bad)
    (state / "ledger.json").write_text(json.dumps({str(path): entry}))
    lib = library(tmp_path, WATCH_LANGS="en")
    assert len(lib.poll()) == 1
    assert str(path) not in lib.ledger.entries


def test_finishing_records_what_was_written(tmp_path):
    path = video(tmp_path / "clip.mkv")
    (tmp_path / "clip.en.srt").write_text("1\n")
    lib = library(tmp_path, WATCH_LANGS="en")
    scene = lib.poll()[0]
    lib.finish(scene, outcomes.Scene(
        targets=(outcomes.Target("en", outcomes.WRITTEN, "3 cues"),),
        wrote=(tmp_path / "clip.en.srt",)))

    entry = json.loads((tmp_path / ".state" / "ledger.json").read_text())[str(path)]
    assert entry["result"] == "ok"
    assert entry["requested"] == ["en"]
    assert entry["wrote"] == [str(tmp_path / "clip.en.srt")]
    assert lib.poll() == []


def test_the_stat_recorded_is_the_one_the_job_was_queued_with(tmp_path):
    # A file that changed while it was being transcribed has not been done:
    # recording the new mtime would bury the new content forever.
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    scene = lib.poll()[0]
    time.sleep(0.01)
    path.write_text("video, longer now")
    lib.finish(scene, outcomes.Scene(
        targets=(outcomes.Target("en", outcomes.WRITTEN),)))
    assert len(lib.poll()) == 1


# -- through the worker ---------------------------------------------------

def test_the_queue_loop_runs_with_no_stash_at_all(tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    cfg = cfg_for(tmp_path, RUN_ONCE="1")
    store = status.Store()
    w = Worker(cfg, store, library=FolderLibrary(cfg))
    w.library.bootstrap()
    seen = []

    def fake(scene):
        seen.append(scene["id"])
        return outcomes.Scene(targets=(outcomes.Target("es", outcomes.WRITTEN),))

    monkeypatch.setattr(w, "process_scene", fake)
    assert w.run() == 0
    assert seen == [str(tmp_path / "clip.mkv")]
    # And the scene is not offered a second time.
    assert w.library.poll() == []


def test_an_unreachable_llm_leaves_no_ledger_entry(tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    cfg = cfg_for(tmp_path, RUN_ONCE="1")
    w = Worker(cfg, status.Store(), library=FolderLibrary(cfg))
    w.library.bootstrap()
    monkeypatch.setattr(w, "process_scene", lambda s: outcomes.Scene(
        targets=(outcomes.Target("es", outcomes.TRANSIENT),)))
    assert w.run() == 0
    assert w.library.ledger.entries == {}
    assert len(w.library.poll()) == 1


def test_the_page_says_how_work_arrives_here(tmp_path):
    lib = library(tmp_path)
    assert "subs.en" in lib.waiting_hint()
    assert str(tmp_path) in lib.label()


def test_the_state_directory_is_made_at_startup(tmp_path):
    library(tmp_path)
    assert (tmp_path / ".state").is_dir()


def test_a_state_directory_that_cannot_exist_fails_loudly(tmp_path):
    # Discovered at startup rather than after the first transcription, when
    # the alternative is listening to the whole library again every poll.
    (tmp_path / "blocked").write_text("not a directory")
    lib = FolderLibrary(config.from_env({
        "WATCH_DIRS": str(tmp_path), "WATCH_MIN_AGE": "0",
        "STATE_DIR": str(tmp_path / "blocked" / "state")}))
    with pytest.raises(RuntimeError) as e:
        lib.bootstrap()
    assert "STATE_DIR" in str(e.value)


def test_the_ledger_is_never_written_into_the_media_folder(tmp_path):
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path)
    lib.ledger.record(path, 1, 1, ["auto"], True, [])
    assert sorted(p.name for p in tmp_path.iterdir()) == [".state", "clip.mkv"]


def test_ledger_entries_are_json_a_person_can_read(tmp_path):
    lib = library(tmp_path)
    lib.ledger.record(tmp_path / "clip.mkv", 10, 20, ["auto"], True, [])
    text = (tmp_path / ".state" / "ledger.json").read_text()
    assert "\n" in text and json.loads(text)


def test_an_empty_ledger_offers_everything(tmp_path):
    video(tmp_path / "a.mkv")
    video(tmp_path / "b.mp4")
    assert len(library(tmp_path).poll()) == 2


def test_the_ledger_is_keyed_per_file_not_per_directory(tmp_path):
    a = video(tmp_path / "a.mkv")
    video(tmp_path / "b.mkv")
    lib = library(tmp_path)
    lib.ledger.record(a, *stat_of(a), ["auto"], True, [])
    assert [os.path.basename(s["id"]) for s in lib.poll()] == ["b.mkv"]


def test_ledger_handles_a_missing_entry_gracefully(tmp_path):
    ledger = Ledger(tmp_path / "ledger.json").load()
    assert ledger.handled(tmp_path / "x.mkv", 1, 1, ["en"]) is False


class Models:
    """Whisper, minus Whisper."""

    def detect_language(self, path, duration):
        return "en", 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        return [(1.0, 3.0, "hello")], None


def folder_worker(tmp_path, monkeypatch, **env):
    from scriptorium import worker as worker_mod
    monkeypatch.setattr(worker_mod, "probe_duration", lambda path: 60.0)
    cfg = cfg_for(tmp_path, **env)
    w = Worker(cfg, status.Store(), library=FolderLibrary(cfg))
    w.library.bootstrap()
    w.models = Models()
    return w


def test_if_ours_regenerates_a_subtitle_we_wrote(tmp_path, monkeypatch):
    # The caption list here is read off the same disk we write to, so
    # counting our own file as "already covered" would make if-ours a
    # setting that never does anything.
    video(tmp_path / "clip.mkv")
    ours = tmp_path / "clip.en.srt"
    ours.write_text("1\n00:00:01,000 --> 00:00:03,000\nold [scriptorium]\n\n")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      REGENERATE="if-ours")
    result = w.process_scene(w.library.poll()[0])
    assert [t.action for t in result.targets] == [outcomes.WRITTEN]
    assert "hello" in ours.read_text()


def test_a_hand_made_subtitle_is_still_left_alone(tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    theirs = tmp_path / "clip.en.srt"
    theirs.write_text("1\n00:00:01,000 --> 00:00:03,000\nmine\n\n")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      REGENERATE="if-ours")
    result = w.process_scene(w.library.poll()[0])
    assert [t.action for t in result.targets] == [outcomes.SKIPPED]
    assert theirs.read_text().endswith("mine\n\n")


def test_another_spelling_of_the_language_still_covers_it(tmp_path, monkeypatch):
    # foo.eng.srt makes foo.en.srt pointless whoever wrote it.
    video(tmp_path / "clip.mkv")
    (tmp_path / "clip.eng.srt").write_text("1\n")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      REGENERATE="if-ours")
    result = w.process_scene(w.library.poll()[0])
    assert result.targets[0].action == outcomes.SKIPPED
    assert "covered by clip.eng.srt" in result.targets[0].detail
    assert not (tmp_path / "clip.en.srt").exists()


# -- keeping the ledger honest --------------------------------------------

def test_a_deleted_video_is_forgotten(tmp_path):
    # Otherwise the ledger is a list of everything that ever passed through,
    # growing for the life of the install.
    gone = video(tmp_path / "gone.mkv")
    video(tmp_path / "stays.mkv")
    lib = library(tmp_path)
    for p in (gone, tmp_path / "stays.mkv"):
        lib.ledger.record(p, *stat_of(p), ["auto"], True, [])
    gone.unlink()
    lib.poll()
    assert list(lib.ledger.entries) == [str(tmp_path / "stays.mkv")]


def test_a_mount_that_dropped_out_is_not_forgotten(tmp_path):
    # An unmounted directory reads as an empty one. Pruning on that would
    # re-transcribe the whole library when the mount came back.
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path)
    lib.ledger.record(path, *stat_of(path), ["auto"], True, [])
    path.unlink()                       # the whole root now looks empty
    lib.poll()
    assert list(lib.ledger.entries) == [str(path)]


def test_a_file_too_young_to_start_still_counts_as_present(tmp_path):
    path = video(tmp_path / "clip.mkv")
    video(tmp_path / "other.mkv")
    lib = library(tmp_path, WATCH_MIN_AGE="600")
    lib.ledger.record(path, *stat_of(path), ["auto"], True, [])
    lib.poll()
    assert list(lib.ledger.entries) == [str(path)]


def test_an_entry_outside_the_watched_roots_is_left_alone(tmp_path):
    # Narrowing WATCH_DIRS is not a statement about what is outside it.
    video(tmp_path / "media" / "clip.mkv")
    elsewhere = str(tmp_path / "other" / "old.mkv")
    lib = library(tmp_path / "media")
    lib.ledger.entries[elsewhere] = {"size": 1, "mtime": 1, "requested": [],
                                     "result": "ok", "wrote": []}
    lib.poll()
    assert elsewhere in lib.ledger.entries


def test_nested_roots_offer_a_video_once(tmp_path):
    video(tmp_path / "films" / "clip.mkv")
    cfg = config.from_env({
        "WATCH_DIRS": f"{tmp_path},{tmp_path / 'films'}",
        "WATCH_MIN_AGE": "0", "STATE_DIR": str(tmp_path / ".state")})
    lib = FolderLibrary(cfg)
    lib.bootstrap()
    assert [s["id"] for s in lib.poll()] == [str(tmp_path / "films" / "clip.mkv")]


def test_the_salvaged_transcript_is_recorded_too(tmp_path):
    # It is written under a language nobody asked for, by a target that then
    # failed, so reading the target list would miss it and deleting the file
    # would not bring the video back.
    path = video(tmp_path / "clip.mkv")
    salvage = tmp_path / "clip.ja.srt"
    salvage.write_text("1\n")
    lib = library(tmp_path, WATCH_LANGS="en")
    scene = lib.poll()[0]
    lib.finish(scene, outcomes.Scene(
        targets=(outcomes.Target("en", outcomes.ERROR, "translation failed",
                                 new_caption=True),),
        wrote=(salvage,)))
    entry = lib.ledger.entries[str(path)]
    assert entry["result"] == "failed"
    assert entry["wrote"] == [str(salvage)]


# -- settings that cannot mean anything here ------------------------------

def test_stash_only_settings_are_named_not_silently_dropped(tmp_path):
    cfg = cfg_for(tmp_path, PATH_FROM="/data", PATH_TO="/mnt",
                  STASH_API_KEY="secret", REQUEST_TAGS="subs:en")
    assert ignored_stash_settings(cfg) == ["STASH_API_KEY", "PATH_TO",
                                           "REQUEST_TAGS"]


def test_an_ordinary_folder_config_has_nothing_to_warn_about(tmp_path):
    assert ignored_stash_settings(cfg_for(tmp_path)) == []


def test_a_nested_mount_that_dropped_out_is_not_forgotten(tmp_path):
    # The root is alive, so the per-root rule alone would prune these.
    video(tmp_path / "local" / "stays.mkv")
    shallow = video(tmp_path / "nfs" / "clip.mkv")
    deep = video(tmp_path / "nfs" / "show" / "ep.mkv")
    lib = library(tmp_path)
    for p in (shallow, deep):
        lib.ledger.record(p, *stat_of(p), ["auto"], True, [])
    deep.unlink()
    deep.parent.rmdir()
    shallow.unlink()                    # /nfs is now an empty mountpoint
    lib.poll()
    assert set(lib.ledger.entries) == {str(shallow), str(deep)}


def test_a_video_that_vanished_after_the_poll_is_not_ledgered(tmp_path):
    # The mount dropped between the walk and the open. Recording `failed`
    # with the queue-time stat would bury the file once the mount is back.
    path = video(tmp_path / "clip.mkv")
    lib = library(tmp_path, WATCH_LANGS="en")
    scene = lib.poll()[0]
    lib.finish(scene, outcomes.not_visible(path))
    assert lib.ledger.entries == {}
    assert len(lib.poll()) == 1


def test_a_mount_that_drops_during_the_work_is_not_ledgered_failed(
        tmp_path, monkeypatch):
    # The video was visible when the scene started; the OSError from the dead
    # mount became a plain failure, and the queue-time stat buried the file.
    media = tmp_path / "media"
    video(media / "a.mkv")
    video(media / "b.mkv")
    saved = tmp_path / "saved"
    cfg = config.from_env({"WATCH_DIRS": str(media), "WATCH_MIN_AGE": "0",
                           "STATE_DIR": str(tmp_path / "state"),
                           "WATCH_LANGS": "en", "RUN_ONCE": "1"})
    from scriptorium import worker as worker_mod
    monkeypatch.setattr(worker_mod, "probe_duration", lambda path: 60.0)
    w = Worker(cfg, status.Store(), library=FolderLibrary(cfg))
    w.library.bootstrap()

    class Dropping(Models):
        def detect_language(self, path, duration):
            if not saved.exists():
                media.rename(saved)
                media.mkdir()
            raise FileNotFoundError(2, "No such file", str(path))

    w.models = Dropping()
    w.run()
    media.rmdir()
    saved.rename(media)
    assert w.library.ledger.entries == {}
    assert len(w.library.poll()) == 2


# -- a changed video ------------------------------------------------------

class Second(Models):
    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        return [(1.0, 3.0, "second take")], None


def _run_once(w):
    for scene in w.library.poll():
        w.library.finish(scene, w.process_scene(scene))


def test_a_changed_video_gets_its_generated_subtitle_redone(tmp_path, monkeypatch):
    # REGENERATE=never skipped the re-queued video as "exists" and recorded it
    # done, so the subtitle of the old content stayed for good.
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    srt = tmp_path / "clip.en.srt"
    assert "hello" in srt.read_text()
    path.write_text("a re-encoded video")
    os.utime(path, (time.time() + 100, time.time() + 100))
    w.models = Second()
    _run_once(w)
    assert "second take" in srt.read_text()
    assert w.library.ledger.entries[str(path)]["wrote"] == [str(srt)]
    srt.unlink()
    assert len(w.library.poll()) == 1


def test_a_changed_video_keeps_a_hand_made_subtitle(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    srt = tmp_path / "clip.en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\nmine\n\n")
    path.write_text("a re-encoded video")
    os.utime(path, (time.time() + 100, time.time() + 100))
    w.models = Second()
    _run_once(w)
    assert srt.read_text().endswith("mine\n\n")


class Spoken(Models):
    """Whisper hearing one language and saying one thing."""

    def __init__(self, src, text):
        self.src, self.text, self.transcribed = src, text, 0

    def detect_language(self, path, duration):
        return self.src, 1.0

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.transcribed += 1
        return [(1.0, 3.0, self.text)], None


def _llm_worker(tmp_path, monkeypatch, **env):
    w = folder_worker(tmp_path, monkeypatch, OLLAMA_URL="http://llm", **env)
    w._llm_ready = True
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "EN:" + t) for s, e, t in cues]
    return w


def _change(path):
    path.write_text("a re-encoded video")
    os.utime(path, (time.time() + 100, time.time() + 100))


def test_a_changed_video_is_not_translated_from_its_stale_transcript(
        tmp_path, monkeypatch):
    # The old clip.es.srt is the old video's transcript: reading it back as
    # the source "redid" the translation from content that is gone.
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("es", "viejo")
    _run_once(w)
    en, es = tmp_path / "clip.en.srt", tmp_path / "clip.es.srt"
    assert "EN:viejo" in en.read_text()
    _change(path)
    w.models = Spoken("es", "nuevo")
    _run_once(w)
    assert w.models.transcribed == 1
    assert "EN:nuevo" in en.read_text()
    assert "nuevo" in es.read_text() and "viejo" not in es.read_text()


def test_a_stale_transcript_is_not_republished_as_a_source_target(
        tmp_path, monkeypatch):
    # With es also asked for, the stale cues landed in the cache and
    # clip.es.srt was rewritten with the old text under a new date.
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en,es")
    w.models = Spoken("es", "viejo")
    _run_once(w)
    _change(path)
    w.models = Spoken("es", "nuevo")
    _run_once(w)
    es = (tmp_path / "clip.es.srt").read_text()
    assert "nuevo" in es and "viejo" not in es


def test_a_hand_made_transcript_is_still_a_translation_source(
        tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    es = tmp_path / "clip.es.srt"
    es.write_text("1\n00:00:01,000 --> 00:00:03,000\nmio\n\n")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("es", "nuevo")
    _run_once(w)
    assert w.models.transcribed == 0
    assert "EN:mio" in (tmp_path / "clip.en.srt").read_text()


class Failing(Models):
    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        raise RuntimeError("decoder error")


def test_a_failed_redo_does_not_forget_the_stale_subtitle(tmp_path, monkeypatch):
    # The entry recorded only this run's files, so a later retry saw nothing
    # stale, skipped the old subtitle as "exists" and recorded the file done.
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    srt = tmp_path / "clip.en.srt"
    _change(path)
    w.models = Failing()
    _run_once(w)
    entry = w.library.ledger.entries[str(path)]
    assert entry["result"] == "failed"
    assert entry["stale"] == [str(srt)]

    w2 = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                       WATCH_RETRY_FAILED="1")
    w2.models = Second()
    _run_once(w2)
    assert "second take" in srt.read_text()
    entry = w2.library.ledger.entries[str(path)]
    assert entry["result"] == "ok" and entry["stale"] == []


def test_a_language_no_longer_produced_loses_its_stale_subtitle(
        tmp_path, monkeypatch):
    # `auto` on a changed video that now speaks another language: the old
    # clip.es.srt describes content that is gone and nothing would rewrite it.
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch)
    w.models = Spoken("es", "viejo")
    _run_once(w)
    es, en = tmp_path / "clip.es.srt", tmp_path / "clip.en.srt"
    assert es.exists()
    _change(path)
    w.models = Spoken("en", "new")
    _run_once(w)
    assert en.exists() and not es.exists()
    assert w.library.ledger.entries[str(path)]["wrote"] == [str(en)]


def test_a_stale_subtitle_that_fails_to_be_redone_is_not_deleted(
        tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch)
    w.models = Spoken("es", "viejo")
    _run_once(w)
    _change(path)
    w.models = Failing()
    _run_once(w)
    assert "viejo" in (tmp_path / "clip.es.srt").read_text()


def test_a_stale_salvage_that_is_not_a_target_is_replaced_under_if_ours(
        tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                    REGENERATE="if-ours")
    w.models = Spoken("es", "viejo")
    _run_once(w)
    _change(path)
    w.models = Spoken("es", "nuevo")
    _run_once(w)
    en, es = tmp_path / "clip.en.srt", tmp_path / "clip.es.srt"
    assert "EN:nuevo" in en.read_text()
    assert "nuevo" in es.read_text() and "viejo" not in es.read_text()
    assert sorted(w.library.ledger.entries[str(path)]["wrote"]) == [
        str(en), str(es)]


def test_a_wider_request_keeps_what_was_written_for_the_narrower_one(
        tmp_path, monkeypatch):
    # The rerun only skipped the existing file, so the entry's `wrote` was
    # replaced by nothing and deleting that subtitle no longer re-opened it.
    video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    en = tmp_path / "clip.en.srt"
    (tmp_path / "subs.auto").write_text("")
    assert len(w.library.poll()) == 1
    _run_once(w)
    assert w.library.poll() == []
    en.unlink()
    assert len(w.library.poll()) == 1


# -- two videos sharing a stem --------------------------------------------

def _results(w):
    """{video name: first target's action} for everything queued."""
    return {os.path.basename(s["id"]): w.process_scene(s).targets[0]
            for s in w.library.poll()}


def test_the_later_of_two_videos_with_one_stem_writes_nothing(
        tmp_path, monkeypatch):
    # foo.<lang>.srt is the only name either library attaches, so the one that
    # sorts later has nowhere to write, whichever the queue runs first.
    video(tmp_path / "clip.mkv")
    video(tmp_path / "clip.mp4")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    scenes = {os.path.basename(s["id"]): s for s in w.library.poll()}
    got = w.process_scene(scenes["clip.mp4"]).targets[0]
    assert got.action == outcomes.UNSUPPORTED
    assert "clip.mkv" in got.detail
    assert not list(tmp_path.glob("*.srt"))
    assert w.process_scene(scenes["clip.mkv"]).targets[0].action == outcomes.WRITTEN
    # With the owner's file on disk the later one just finds it there.
    assert w.process_scene(scenes["clip.mp4"]).targets[0].action == outcomes.SKIPPED
    assert [p.name for p in tmp_path.glob("*.srt")] == ["clip.en.srt"]


def test_a_refused_duplicate_does_not_overwrite_even_under_if_ours(
        tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    video(tmp_path / "clip.mp4")
    ours = tmp_path / "clip.en.srt"
    ours.write_text("1\n00:00:01,000 --> 00:00:03,000\nfirst [scriptorium]\n\n")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      REGENERATE="if-ours")
    scenes = {os.path.basename(s["id"]): s for s in w.library.poll()}
    got = w.process_scene(scenes["clip.mp4"]).targets[0]
    assert got.action == outcomes.UNSUPPORTED
    assert "first" in ours.read_text()


def test_a_neighbour_that_is_not_a_video_is_no_rival(tmp_path, monkeypatch):
    video(tmp_path / "clip.mp4")
    (tmp_path / "clip.jpg").write_text("x")
    (tmp_path / "clip.nfo").write_text("x")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    assert _results(w)["clip.mp4"].action == outcomes.WRITTEN


def test_an_unwatched_extension_beside_the_video_is_no_rival(tmp_path, monkeypatch):
    # Nothing is ever asked for clip.avi, so it cannot claim clip.en.srt.
    video(tmp_path / "clip.mp4")
    video(tmp_path / "clip.avi")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      WATCH_EXTENSIONS="mp4")
    assert _results(w)["clip.mp4"].action == outcomes.WRITTEN
    assert (tmp_path / "clip.en.srt").exists()


def test_a_read_only_directory_is_not_ledgered_failed(tmp_path, monkeypatch):
    from scriptorium import worker as worker_mod
    video(tmp_path / "a" / "x.mkv")
    video(tmp_path / "b" / "y.mkv")
    real = worker_mod.os.access
    shut = [True]
    monkeypatch.setattr(
        worker_mod.os, "access",
        lambda p, mode: False if shut[0] and Path(p) == tmp_path / "a" else real(p, mode))
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    assert w.run() == 0
    assert (tmp_path / "b" / "y.en.srt").exists()
    assert str(tmp_path / "a" / "x.mkv") not in w.library.ledger.entries
    shut[0] = False
    assert [os.path.basename(s["id"]) for s in w.library.poll()] == ["x.mkv"]
    assert w.run() == 0
    assert (tmp_path / "a" / "x.en.srt").exists()


# -- files an attempt left before finish() ran ----------------------------

def _down(cues, src, dst, on_progress=None):
    import urllib.error
    raise urllib.error.URLError("connection refused")


def test_a_retried_scene_still_tracks_what_its_first_attempt_wrote(
        tmp_path, monkeypatch):
    # Attempt 1 wrote clip.en.srt and was held for a retry without finish();
    # the retry skipped it as existing, so the entry never learned it was ours
    # and a changed video was "redone" from that old English.
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en,de", RUN_ONCE="1")
    w.models = Spoken("en", "old words")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    en, de = tmp_path / "clip.en.srt", tmp_path / "clip.de.srt"
    assert en.exists() and not de.exists()
    assert str(path) not in w.library.ledger.entries
    clock[0] += 4000
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "DE:" + t) for s, e, t in cues]
    w.run()
    assert sorted(w.library.ledger.entries[str(path)]["wrote"]) == [
        str(de), str(en)]
    _change(path)
    w.models = Spoken("en", "new words")
    w.run()
    assert w.models.transcribed == 1
    assert "new words" in en.read_text() and "old words" not in en.read_text()
    assert "DE:new words" in de.read_text()


def test_a_lost_ledger_does_not_lose_track_of_our_subtitles(
        tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="es,en", RUN_ONCE="1")
    w.models = Spoken("es", "viejo")
    w.run()
    w.library.ledger.path.unlink()
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="es,en", RUN_ONCE="1")
    w.models = Spoken("es", "viejo")
    w.run()
    assert sorted(w.library.ledger.entries[str(path)]["wrote"]) == [
        str(tmp_path / "clip.en.srt"), str(tmp_path / "clip.es.srt")]


def test_a_hand_made_subtitle_is_never_claimed_by_the_ledger(
        tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    (tmp_path / "clip.en.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nmine\n\n")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.run()
    assert w.library.ledger.entries[str(path)]["wrote"] == []


def test_a_salvaged_transcript_of_a_held_scene_is_tracked(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="de", RUN_ONCE="1")
    w.models = Spoken("en", "old words")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    en = tmp_path / "clip.en.srt"
    assert en.exists() and str(path) not in w.library.ledger.entries
    clock[0] += 4000
    w.ollama.translate = lambda cues, src, dst, on_progress=None: cues
    w.run()
    assert sorted(w.library.ledger.entries[str(path)]["wrote"]) == [
        str(tmp_path / "clip.de.srt"), str(en)]


# -- a stale name another video owns --------------------------------------

def test_a_stale_subtitle_a_sibling_now_owns_is_not_deleted(tmp_path, monkeypatch):
    # clip.mkv wrote clip.en.srt; clip.avi (which sorts first) then rewrote
    # it under if-ours. When clip.mkv changes and no longer asks for English,
    # that file is clip.avi's current subtitle, not clip.mkv's old one.
    mkv = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      REGENERATE="if-ours", RUN_ONCE="1")
    w.models = Spoken("en", "from mkv")
    w.run()
    en = tmp_path / "clip.en.srt"
    avi = video(tmp_path / "clip.avi")
    w.models = Spoken("en", "from avi")
    w.run()
    assert "from avi" in en.read_text()
    assert str(en) in w.library.ledger.entries[str(avi)]["wrote"]
    (tmp_path / "clip.es.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhola\n")
    _change(mkv)
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="es",
                      REGENERATE="if-ours", RUN_ONCE="1")
    w.models = Spoken("en", "x")
    w.run()
    assert "from avi" in en.read_text()
    assert str(en) not in w.library.ledger.entries[str(mkv)]["wrote"]
    assert str(en) not in w.library.ledger.entries[str(mkv)]["stale"]


def test_a_held_retry_does_not_transcribe_the_changed_video_again(
        tmp_path, monkeypatch):
    # Attempt 1 rewrote the stale transcript and then found the LLM down; the
    # retry still listed it stale and skipped it as a source, so Whisper ran
    # on every retry.
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.models = Spoken("es", "viejo")
    w.run()
    _change(path)
    w.models = Spoken("es", "nuevo")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    for _ in range(3):
        w.run()
        clock[0] += 4000
    assert w.models.transcribed == 1
    assert "nuevo" in (tmp_path / "clip.es.srt").read_text()
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "EN:" + t) for s, e, t in cues]
    w.run()
    assert w.models.transcribed == 1
    assert "EN:nuevo" in (tmp_path / "clip.en.srt").read_text()
    entry = w.library.ledger.entries[str(path)]
    assert entry["result"] == "ok" and entry["stale"] == []
    assert w._rewritten == {}


def test_a_video_replaced_again_while_held_is_transcribed_afresh(
        tmp_path, monkeypatch):
    # The held attempt rewrote clip.es.srt from version two; version three
    # arriving during the backoff made that transcript stale again, yet the
    # retry read it as current and translated it.
    path = video(tmp_path / "clip.mkv")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.models = Spoken("es", "uno")
    w.run()
    path.write_text("version two, longer")
    os.utime(path, (time.time() + 100, time.time() + 100))
    w.models = Spoken("es", "dos")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert "dos" in (tmp_path / "clip.es.srt").read_text()
    path.write_text("version three, longer still")
    os.utime(path, (time.time() + 200, time.time() + 200))
    clock[0] += 4000
    w.models = Spoken("es", "tres")
    w.ollama.translate = lambda cues, src, dst, on_progress=None: [
        (s, e, "EN:" + t) for s, e, t in cues]
    w.run()
    assert w.models.transcribed == 1
    assert "EN:tres" in (tmp_path / "clip.en.srt").read_text()
    assert w.library.poll() == []


def test_a_lost_ledger_does_not_hand_a_shared_name_to_the_first_sorting_video(
        tmp_path, monkeypatch):
    # clip.mp4 wrote clip.en.srt; clip.avi sorts first but only skipped it.
    # With the ledger gone, claiming the file for clip.avi would let its next
    # change delete or replace the mp4's transcript.
    video(tmp_path / "clip.mp4")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "from mp4")
    _run_once(w)
    avi = video(tmp_path / "clip.avi")
    w.models = Spoken("en", "from avi")
    _run_once(w)
    w.library.ledger.path.unlink()
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "again")
    _run_once(w)
    en = tmp_path / "clip.en.srt"
    assert str(en) not in w.library.ledger.entries[str(avi)]["wrote"]
    _change(avi)
    w.models = Spoken("en", "avi two")
    _run_once(w)
    assert "from mp4" in en.read_text()
    assert str(en) not in w.library.ledger.entries[str(avi)]["wrote"]
    _replace(avi, "a third encode of it", 300)
    _run_once(w)
    assert "from mp4" in en.read_text()


def test_a_deleted_stale_subtitle_takes_its_sidecar_with_it(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, ANNOTATE_SIDECAR="1")
    w.models = Spoken("es", "hola")
    _run_once(w)
    es = tmp_path / "clip.es.srt"
    side = Path(str(es) + ".scriptorium.json")
    assert es.exists() and side.exists()
    _change(path)
    w.models = Spoken("en", "hello")
    _run_once(w)
    assert not es.exists() and not side.exists()
    assert (tmp_path / "clip.en.srt.scriptorium.json").exists()


def test_a_sidecar_that_will_not_go_is_named_in_the_warning(
        tmp_path, monkeypatch, caplog):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, ANNOTATE_SIDECAR="1")
    w.models = Spoken("es", "hola")
    _run_once(w)
    es = tmp_path / "clip.es.srt"
    side = Path(str(es) + ".scriptorium.json")
    _change(path)
    w.models = Spoken("en", "hello")
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self == side:
            raise PermissionError("denied")
        return real(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level("INFO"):
        _run_once(w)
    assert not es.exists() and side.exists()
    assert "could not remove outdated clip.es.srt" not in caplog.text
    assert "removed clip.es.srt but not its sidecar clip.es.srt.scriptorium.json" in caplog.text


# -- a video replaced while its first attempt is held ---------------------

def _replace(path, text, offset):
    path.write_text(text)
    os.utime(path, (time.time() + offset, time.time() + offset))


def _tr(cues, src, dst, on_progress=None):
    return [(s, e, f"{dst.upper()}:" + t) for s, e, t in cues]


def test_a_new_video_replaced_while_held_is_transcribed_afresh(
        tmp_path, monkeypatch):
    # No ledger entry yet, so nothing listed the salvaged clip.es.srt as
    # stale: the retry translated version one's transcript and ledgered it
    # under version two's stat.
    path = video(tmp_path / "clip.mkv", "v1")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.models = Spoken("es", "uno")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert "uno" in (tmp_path / "clip.es.srt").read_text() and w._rewritten
    _replace(path, "version two, longer", 100)
    clock[0] += 4000
    w.models = Spoken("es", "dos")
    w.ollama.translate = _tr
    w.run()
    assert w.models.transcribed == 1
    assert "dos" in (tmp_path / "clip.es.srt").read_text()
    assert "EN:dos" in (tmp_path / "clip.en.srt").read_text()
    entry = w.library.ledger.entries[str(path)]
    assert entry["result"] == "ok" and entry["stale"] == []
    assert sorted(entry["wrote"]) == [str(tmp_path / "clip.en.srt"),
                                      str(tmp_path / "clip.es.srt")]
    assert w.library.poll() == [] and not w._rewritten


def test_a_new_language_file_replaced_while_held_is_transcribed_afresh(
        tmp_path, monkeypatch):
    # The ledger knew only clip.en.srt; the held attempt's clip.es.srt was
    # in no entry, so version three's retry took it for current.
    path = video(tmp_path / "clip.mkv", "v1")
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.models = Spoken("en", "one")
    assert w.run() == 0
    _replace(path, "version two, longer", 100)
    w.models = Spoken("es", "dos")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert "dos" in (tmp_path / "clip.es.srt").read_text() and w._rewritten
    _replace(path, "version three, longer still", 200)
    clock[0] += 4000
    w.models = Spoken("es", "tres")
    w.ollama.translate = _tr
    w.run()
    assert w.models.transcribed == 1
    assert "tres" in (tmp_path / "clip.es.srt").read_text()
    assert "EN:tres" in (tmp_path / "clip.en.srt").read_text()


def test_a_same_stem_pair_cut_short_still_redoes_every_language_on_change(
        tmp_path, monkeypatch):
    # clip.avi wrote clip.es.srt and the process died before finish(). After
    # the restart the ledger listed only clip.en.srt, so a changed clip.avi
    # kept the old clip.es.srt and translated English from it.
    avi = video(tmp_path / "clip.avi", "v1")
    video(tmp_path / "clip.mp4", "zz")

    def boom(cues, src, dst, on_progress=None):
        raise SystemExit(0)

    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en,es")
    w.models = Spoken("es", "uno")
    w.ollama.translate = boom
    with pytest.raises(SystemExit):
        _run_once(w)
    assert "uno" in (tmp_path / "clip.es.srt").read_text()
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en,es")
    w.models = Spoken("es", "dos")
    _run_once(w)
    _change(avi)
    w.models = Spoken("es", "tres")
    _run_once(w)
    assert "tres" in (tmp_path / "clip.es.srt").read_text()
    assert "EN:tres" in (tmp_path / "clip.en.srt").read_text()


# -- the pending record: what an unfinished attempt wrote -----------------

def _held_es(tmp_path, monkeypatch, **env):
    """clip.mkv, Spanish speech, English asked for, the LLM down: the salvaged
    clip.es.srt is written and the scene held for a retry."""
    path = tmp_path / "clip.mkv"
    _settled(path, "v1", 5000)
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1",
                    **env)
    w.models = Spoken("es", "uno")
    w.ollama.translate = _down
    clock = [0.0]
    w._now = lambda: clock[0]
    w.run()
    assert "uno" in (tmp_path / "clip.es.srt").read_text()
    assert str(path) not in w.library.ledger.entries
    return path, w, clock


def _settled(path, text, age):
    path.write_text(text)
    os.utime(path, (time.time() - age, time.time() - age))


@pytest.mark.parametrize("once,told", [("1", True), ("0", False)])
def test_a_single_run_says_which_videos_were_too_new(tmp_path, caplog, once, told):
    _settled(tmp_path / "new.mp4", "v", 5)
    _settled(tmp_path / "old.mp4", "v", 3000)
    lib = FolderLibrary(cfg_for(tmp_path, RUN_ONCE=once, WATCH_MIN_AGE="60"))
    with caplog.at_level("WARNING"):
        assert [Path(s["id"]).name for s in lib.poll()] == ["old.mp4"]
    assert ("skipped 1 video(s)" in caplog.text) is told


def _redone_from_the_new_video(tmp_path, w, path):
    w.models = Spoken("es", "dos")
    w.ollama.translate = _tr
    w.run()
    assert w.models.transcribed == 1
    assert "dos" in (tmp_path / "clip.es.srt").read_text()
    assert "EN:dos" in (tmp_path / "clip.en.srt").read_text()
    entry = w.library.ledger.entries[str(path)]
    assert entry["result"] == "ok" and entry["stale"] == []
    assert w.library.poll() == []


def test_a_poll_while_the_replacement_settles_keeps_the_held_files_stale(
        tmp_path, monkeypatch):
    # The replaced video was too young for that poll, so the scene was
    # missing from it and its held files were forgotten; the retry then
    # translated version one's transcript under version two's stat.
    path, w, clock = _held_es(tmp_path, monkeypatch, WATCH_MIN_AGE="60")
    _settled(path, "version two, longer", 5)
    clock[0] += 60
    w.run()
    assert w.models.transcribed == 1
    _settled(path, "version two, longer", 3000)
    clock[0] += 4000
    _redone_from_the_new_video(tmp_path, w, path)


@pytest.mark.parametrize("fault", ["blocked", "invisible", "unwritable"])
def test_a_retry_cut_short_after_a_replacement_keeps_the_held_files_stale(
        tmp_path, monkeypatch, fault):
    from scriptorium import asr
    from scriptorium import worker as worker_mod
    path, w, clock = _held_es(tmp_path, monkeypatch)
    _replace(path, "version two, longer", 100)
    clock[0] += 4000
    with monkeypatch.context() as m:
        if fault == "blocked":
            class Broken(Spoken):
                def detect_language(self, path, duration):
                    raise asr.ModelLoadError("could not load model")
            w.models = Broken("es", "x")
        elif fault == "invisible":
            m.setattr(worker_mod, "_visible", lambda p: False)
        else:
            real = worker_mod.os.access
            m.setattr(worker_mod.os, "access",
                      lambda p, mode: False if Path(p) == tmp_path
                      else real(p, mode))
        w.run()
    assert str(path) not in w.library.ledger.entries
    clock[0] += 4000
    _redone_from_the_new_video(tmp_path, w, path)


def test_a_restart_while_held_still_knows_what_the_attempt_wrote(
        tmp_path, monkeypatch):
    path, _w, _clock = _held_es(tmp_path, monkeypatch)
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    w.models = Spoken("es", "never heard")
    w.ollama.translate = _tr
    w.run()
    assert w.models.transcribed == 0
    assert "EN:uno" in (tmp_path / "clip.en.srt").read_text()
    entry = w.library.ledger.entries[str(path)]
    assert sorted(entry["wrote"]) == [str(tmp_path / "clip.en.srt"),
                                      str(tmp_path / "clip.es.srt")]
    assert "pending" not in json.loads(
        w.library.ledger.path.read_text())[str(path)]


def test_a_restart_while_held_after_a_replacement_keeps_the_held_files_stale(
        tmp_path, monkeypatch):
    path, _w, _clock = _held_es(tmp_path, monkeypatch)
    _replace(path, "version two, longer", 100)
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en", RUN_ONCE="1")
    _redone_from_the_new_video(tmp_path, w, path)


def test_a_lost_ledger_and_a_new_language_do_not_hand_over_a_shared_name(
        tmp_path, monkeypatch):
    # clip.mp4 wrote clip.en.srt. With the ledger gone and Spanish newly
    # asked for, clip.avi (sorting first) wrote clip.es.srt and so claimed
    # clip.en.srt as well, which its next change then replaced.
    video(tmp_path / "clip.mp4")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "from mp4")
    _run_once(w)
    avi = video(tmp_path / "clip.avi")
    _run_once(w)
    w.library.ledger.path.unlink()
    w = _llm_worker(tmp_path, monkeypatch, WATCH_LANGS="en,es")
    w.ollama.translate = _tr
    w.models = Spoken("en", "again")
    _run_once(w)
    en = tmp_path / "clip.en.srt"
    assert str(en) not in w.library.ledger.entries[str(avi)]["wrote"]
    _change(avi)
    w.models = Spoken("en", "avi two")
    _run_once(w)
    assert "from mp4" in en.read_text()


def test_an_old_ledger_without_pending_records_still_loads(tmp_path):
    led = tmp_path / "ledger.json"
    old = {"size": 5, "mtime": 100, "requested": ["en"], "result": "ok",
           "run": "x", "wrote": ["/m/a.en.srt"], "stale": [], "at": "t"}
    led.write_text(json.dumps({"/m/a.mkv": old}))
    ledger = Ledger(led).load()
    assert ledger.entries == {"/m/a.mkv": old} and ledger.pending == {}
    ledger.save()
    assert json.loads(led.read_text()) == {"/m/a.mkv": old}


def test_a_malformed_pending_record_drops_only_itself(tmp_path):
    led = tmp_path / "ledger.json"
    done = {"size": 5, "mtime": 100, "requested": ["en"], "result": "ok",
            "run": "x", "wrote": [], "stale": [], "at": "t"}
    rec = {"size": 5, "mtime": 100, "wrote": ["/m/b.es.srt"], "stale": []}
    led.write_text(json.dumps({
        "/m/a.mkv": {**done, "pending": {"mtime": float("nan")}},
        "/m/b.mkv": {"pending": rec},
        "/m/c.mkv": {"pending": {"mtime": 1, "wrote": [3]}},
    }))
    ledger = Ledger(led).load()
    assert ledger.entries == {"/m/a.mkv": done}
    assert ledger.pending == {"/m/b.mkv": rec}


@pytest.mark.parametrize("fault", ["raises", "unsure"])
def test_a_retry_that_fails_early_still_records_the_held_files(
        tmp_path, monkeypatch, fault):
    # A retry failing before it wrote anything was ledgered from its own
    # result alone, dropping the salvaged transcript the held attempt left;
    # a replaced video then had it translated as current.
    path, w, clock = _held_es(tmp_path, monkeypatch, MIN_LANG_CONFIDENCE="0.5")
    clock[0] += 4000

    class Failing(Spoken):
        def detect_language(self, path, duration):
            if fault == "raises":
                raise RuntimeError("decoder fell over")
            return "es", 0.1
    w.models = Failing("es", "x")
    w.run()
    entry = w.library.ledger.entries[str(path)]
    assert entry["result"] == "failed"
    assert entry["wrote"] == [str(tmp_path / "clip.es.srt")]
    _change(path)
    _redone_from_the_new_video(tmp_path, w, path)


# -- a ledger that cannot be saved, or is hand-edited ---------------------

def test_a_ledger_save_error_never_fails_the_subtitle(tmp_path, monkeypatch):
    # A filename that is not valid UTF-8 made every save raise a ValueError,
    # which escaped write(): the subtitle landed but the target failed, and
    # so did every later one.
    video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")

    def broken():
        raise ValueError("cannot encode")
    monkeypatch.setattr(w.library.ledger, "save", broken)
    result = w.process_scene(w.library.poll()[0])
    assert [t.action for t in result.targets] == [outcomes.WRITTEN]
    assert (tmp_path / "clip.en.srt").exists()


def test_a_filename_that_is_not_utf8_still_saves_and_reloads(tmp_path):
    led = tmp_path / "ledger.json"
    ledger = Ledger(led).load()
    name = "/m/caf\udce9.mkv"           # how Python carries a Latin-1 byte
    ledger.record(name, 5, 100, ["en"], True, [])
    assert Ledger(led).load().entries[name]["result"] == "ok"


@pytest.mark.parametrize("rec", [
    {"mtime": 100, "size": 5, "stale": []},          # no wrote
    {"mtime": 100, "size": 5, "wrote": []},          # no stale
    {"mtime": 100, "wrote": [], "stale": []},        # no size
])
def test_a_pending_record_missing_a_field_is_dropped(tmp_path, rec):
    led = tmp_path / "ledger.json"
    led.write_text(json.dumps({"/m/a.mkv": {"pending": rec}}))
    assert Ledger(led).load().pending == {}


def test_a_subtitle_is_recorded_before_it_is_written(tmp_path, monkeypatch):
    # A kill between the write and its record left a file nobody tracked.
    from scriptorium import subtitles as subs_mod
    video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    seen = []
    real = subs_mod.write_text

    def spy(text, dest):
        if dest.suffix == ".srt":
            rec = w.library.ledger.pending.get(str(tmp_path / "clip.mkv"))
            seen.append(bool(rec) and str(dest) in rec["wrote"])
        return real(text, dest)
    monkeypatch.setattr(subs_mod, "write_text", spy)
    w.process_scene(w.library.poll()[0])
    assert seen == [True]


class _Killed(BaseException):
    pass


def _failing_srt_write(monkeypatch, exc):
    from scriptorium import subtitles as subs_mod
    real = subs_mod.write_text

    def write(text, dest):
        if dest.suffix == ".srt":
            raise exc
        return real(text, dest)
    monkeypatch.setattr(subs_mod, "write_text", write)
    return lambda: monkeypatch.setattr(subs_mod, "write_text", real)


def test_a_failed_redo_does_not_certify_the_old_subtitle(tmp_path, monkeypatch):
    # Noting the old video's subtitle as written before a write that then
    # failed left it recorded as the new version's: the entry
    # went ok with the old text and REGENERATE=never never redid it.
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "uno")
    _run_once(w)
    _change(path)
    restore = _failing_srt_write(monkeypatch, OSError(5, "I/O error"))
    w.models = Spoken("en", "dos")
    _run_once(w)
    restore()
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      WATCH_RETRY_FAILED="true")
    w.models = Spoken("en", "dos")
    _run_once(w)
    assert "dos" in (tmp_path / "clip.en.srt").read_text()


def test_a_redo_killed_at_its_write_is_redone_after_a_restart(
        tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "uno")
    _run_once(w)
    _change(path)
    restore = _failing_srt_write(monkeypatch, _Killed())
    w.models = Spoken("en", "dos")
    with pytest.raises(_Killed):
        _run_once(w)
    restore()
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "dos")
    _run_once(w)
    assert "dos" in (tmp_path / "clip.en.srt").read_text()


def test_a_sidecar_that_cannot_be_written_does_not_fail_the_subtitle(
        tmp_path, monkeypatch):
    # A filename that is not valid UTF-8 is embedded in the sidecar, which
    # then cannot be encoded: the subtitle had landed but the target failed.
    from scriptorium import subtitles as subs_mod
    video(tmp_path / "clip.mkv")
    old = tmp_path / ("clip.en.srt" + subs_mod.SIDECAR_SUFFIX)
    old.write_text("{}")                # left by an earlier version
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en",
                      ANNOTATE_SIDECAR="true")
    real = subs_mod.write_text

    def write(text, dest):
        if str(dest).endswith(subs_mod.SIDECAR_SUFFIX):
            raise UnicodeEncodeError("utf-8", "\udce9", 0, 1, "surrogate")
        return real(text, dest)
    monkeypatch.setattr(subs_mod, "write_text", write)
    result = w.process_scene(w.library.poll()[0])
    assert [t.action for t in result.targets] == [outcomes.WRITTEN]
    assert (tmp_path / "clip.en.srt").exists()
    assert not old.exists()


class _DropsMount(Spoken):
    """Whisper that, mid-transcription, sees the share go away."""

    def __init__(self, src, text, share, away):
        super().__init__(src, text)
        self.share, self.away = share, away

    def transcribe(self, path, language, task="transcribe", model=None,
                   on_progress=None):
        self.share.rename(self.away)
        return super().transcribe(path, language, task, model, on_progress)


def test_a_mount_dropping_during_a_redo_does_not_certify_the_old_subtitle(
        tmp_path, monkeypatch):
    # The old subtitle read as missing, so it was noted as new before a write
    # that then failed; when the mount came back it was "held" and the entry
    # went ok with the old text under REGENERATE=never.
    share = tmp_path / "share"
    path = video(share / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("en", "uno")
    _run_once(w)
    _change(path)
    away = tmp_path / "away"
    w.models = _DropsMount("en", "dos", share, away)
    try:
        _run_once(w)
    finally:
        if away.exists():
            away.rename(share)
    w.models = Spoken("en", "dos")
    _run_once(w)
    assert "dos" in (share / "clip.en.srt").read_text()


# -- faults of the disk and the state files --------------------------------

LONG_NAME = "字" * 83 + ".mkv"          # 253 bytes; with .en.srt it is too long


@pytest.mark.skipif(sys.platform in ("win32", "darwin"),
                    reason="names are counted in characters there, so it fits")
def test_a_name_too_long_for_a_subtitle_fails_once(tmp_path, monkeypatch):
    video(tmp_path / LONG_NAME)
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    assert next(iter(w.library.ledger.entries.values()))["result"] == "failed"
    assert w.library.poll() == []


def _dead(monkeypatch, *paths):
    import errno
    real = Path.is_dir

    def is_dir(self, **kw):
        if self in paths:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")
        return real(self, **kw)
    monkeypatch.setattr(Path, "is_dir", is_dir)


@pytest.mark.parametrize("dead_at_start", [True, False])
def test_a_dead_mount_does_not_stop_the_other_ones(
        tmp_path, monkeypatch, dead_at_start):
    video(tmp_path / "b" / "clip.mkv")
    (tmp_path / "a").mkdir()
    lib = FolderLibrary(cfg_for(
        tmp_path, WATCH_DIRS=f"{tmp_path / 'a'},{tmp_path / 'b'}"))
    if dead_at_start:
        _dead(monkeypatch, tmp_path / "a")
    lib.bootstrap()
    _dead(monkeypatch, tmp_path / "a")
    assert len(lib.poll()) == 1


def test_a_ledger_out_of_reach_is_not_replaced(tmp_path, monkeypatch):
    lib = library(tmp_path)
    lib.ledger.record(video(tmp_path / "clip.mkv"), 1, 1, ["en"], True, [])
    before = lib.ledger.path.read_bytes()
    real = Path.read_text

    def read_text(self, *a, **kw):
        if self == lib.ledger.path:
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "read_text", read_text)
    with pytest.raises(RuntimeError, match="cannot read the ledger"):
        library(tmp_path)
    assert lib.ledger.path.read_bytes() == before


def test_a_corrupt_ledger_is_kept_aside(tmp_path):
    (tmp_path / ".state").mkdir()
    (tmp_path / ".state" / "ledger.json").write_text("{half")
    library(tmp_path)
    assert (tmp_path / ".state" / "ledger.json.bad").read_text() == "{half"


def test_the_outer_marker_counts_whatever_the_order_of_nested_roots(tmp_path):
    video(tmp_path / "films" / "clip.mkv")
    video(tmp_path / "other.mkv")
    (tmp_path / "subs.fr").write_text("")
    lib = library(tmp_path, WATCH_DIRS=f"{tmp_path / 'films'},{tmp_path}")
    # The first listed root is still done first.
    assert [(s["title"], s["targets"]) for s in lib.poll()] == [
        ("clip.mkv", ["fr"]), ("other.mkv", ["fr"])]


def test_what_macos_leaves_beside_a_video_is_not_one(tmp_path):
    video(tmp_path / "clip.mkv")
    video(tmp_path / "._clip.mkv")
    assert list(targets(library(tmp_path))) == ["clip.mkv"]


# -- corrections made by hand ----------------------------------------------

def test_a_corrected_subtitle_outlives_a_change_of_the_video(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    srt = tmp_path / "clip.en.srt"
    mine = srt.read_text().replace("hello", "hullo")
    assert "[scriptorium]" in mine
    srt.write_text(mine)
    # Also after a restart, and after a second change.
    for age in (100, 200):
        os.utime(path, (time.time() + age,) * 2)
        w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
        w.models = Second()
        _run_once(w)
        assert srt.read_text() == mine
        assert w.library.poll() == []


def test_a_corrected_subtitle_is_not_deleted_with_its_language(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch)
    _run_once(w)
    srt = tmp_path / "clip.en.srt"
    srt.write_text(srt.read_text().replace("hello", "hullo"))
    _change(path)
    w.models = Spoken("es", "hola")
    _run_once(w)
    assert "hullo" in srt.read_text() and (tmp_path / "clip.es.srt").exists()


def test_a_subtitle_from_before_checksums_is_still_redone(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    _run_once(folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en"))
    (tmp_path / ".state" / "written.json").unlink(missing_ok=True)
    _change(path)
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Second()
    _run_once(w)
    assert "second take" in (tmp_path / "clip.en.srt").read_text()


def test_a_forgotten_video_takes_its_checksums_along(tmp_path, monkeypatch):
    path = video(tmp_path / "clip.mkv")
    video(tmp_path / "other.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    _run_once(w)
    path.unlink()
    w.library.poll()
    assert [Path(p).name for p in w.library._written.known] == ["other.en.srt"]


def test_a_silent_video_that_would_need_an_llm_is_done(tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    w = folder_worker(tmp_path, monkeypatch, WATCH_LANGS="en")
    w.models = Spoken("nn", "")
    w.models.transcribe = lambda *a, **kw: ([], None)
    result = w.process_scene(w.library.poll()[0])
    assert result.ok and result.targets[0].action == outcomes.NO_SPEECH
