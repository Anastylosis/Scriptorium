"""The entry point's order of events."""

from scriptorium import __main__ as main_mod
from scriptorium import config


class Worker:
    def __init__(self, cfg, store, control, history=None):
        self.library = self
        self.history = history

    def label(self):
        return "a fake"

    def bootstrap(self):
        pass

    def run(self):
        return 0


def _main(monkeypatch, tmp_path, dropped=True):
    seen = []
    cfg = config.from_env({"STATE_DIR": str(tmp_path), "UPDATE_CHECK": "0"})
    monkeypatch.setattr(main_mod, "install_stop_handlers", lambda: None)
    monkeypatch.setattr(main_mod.config, "from_env", lambda env=None: cfg)
    monkeypatch.setattr(main_mod.system, "prepare", lambda c: None)
    monkeypatch.setattr(main_mod.logsetup, "configure", lambda: None)
    monkeypatch.setattr(main_mod.privileges, "drop_privileges", lambda c: dropped)

    def serve(*a, history=None, cfg=None):
        seen.append(history)
    monkeypatch.setattr(main_mod.status, "serve", serve)
    monkeypatch.setattr(main_mod, "Worker", Worker)
    return main_mod.main([]), seen


def test_a_failed_privilege_drop_stops_before_anything_runs(monkeypatch, tmp_path):
    assert _main(monkeypatch, tmp_path, dropped=False) == (2, [])


def test_earlier_history_is_loaded(monkeypatch, tmp_path):
    (tmp_path / "history.jsonl").write_text('{"id": "1"}\n')
    code, seen = _main(monkeypatch, tmp_path)
    assert code == 0
    assert seen[0].recent() == [{"id": "1"}]
