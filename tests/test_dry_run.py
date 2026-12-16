"""DRY_RUN: what it looks at, and how often."""

from test_mount_guard import Batch, Cues, scenes

from scriptorium import config, outcomes, status, tags
from scriptorium.folder import FolderLibrary
from scriptorium.worker import Worker


def cfg_for(root, **env):
    return config.from_env({"WATCH_DIRS": str(root), "WATCH_MIN_AGE": "0",
                            "STATE_DIR": str(root / ".state"), **env})


def video(path, text="video"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_a_dry_run_looks_at_each_scene_once_per_start_up(tmp_path, monkeypatch):
    video(tmp_path / "clip.mkv")
    cfg = cfg_for(tmp_path, DRY_RUN="1", POLL_SECONDS="1")
    w = Worker(cfg, status.Store(), library=FolderLibrary(cfg))
    w.library.bootstrap()
    seen = []

    def fake(scene):
        seen.append(scene["id"])
        return outcomes.Scene(targets=())
    monkeypatch.setattr(w, "process_scene", fake)
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 3:
            w.control.request_stop()
    monkeypatch.setattr(w.control, "sleep", sleep)
    assert w.run() == 0
    assert len(naps) == 3
    assert len(seen) == 1


def test_a_dry_run_on_a_blind_mount_looks_again_when_it_returns(tmp_path):
    class Repeat(Batch):
        def find_tagged_scenes(self, ids):
            return self.scenes

    cfg = config.from_env({"PATH_FROM": "/data", "PATH_TO": str(tmp_path),
                           "DRY_RUN": "1"})
    w = Worker(cfg, status.Store(), client=Repeat(scenes("a.mp4", "b.mp4")))
    w.library.done_id, w.library.failed_id = "d", "f"
    w.library.plan = tags.Plan(requests={"t": tags.RequestTag("t", "subs:en", "en")})
    w.library.refresh_plan = lambda: w.library.plan
    w.models = Cues()
    states = []

    def sleep(seconds):
        states.append(w.store.snapshot()["status"])
        if len(states) == 1:
            for n in ("a.mp4", "b.mp4"):
                (tmp_path / n).write_bytes(b"")     # the mount comes back
        if len(states) == 3:
            w.control.request_stop()
        return False
    w.control.sleep = sleep
    w.run()
    assert states[0] == "error"                     # the blind hint, not silence
    assert w.models.transcribed == 2                # looked at once it was back
