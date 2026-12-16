"""DRY_RUN: what it looks at, and how often."""

from scriptorium import config, outcomes, status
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
