"""The entry point's order of events."""

import pytest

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


def _main(monkeypatch, tmp_path, dropped=True, env=None):
    seen = []
    cfg = config.from_env({"STATE_DIR": str(tmp_path), "UPDATE_CHECK": "0", **(env or {})})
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


@pytest.mark.parametrize("env, warned", [
    ({"SCRIPTORIUM_CONTAINER": "1"}, True),
    ({}, False),                         # an ordinary install: 127.0.0.1
    ({"HTTP_HOST": "192.0.2.7"}, True),
    ({"HTTP_HOST": "nas.test"}, True),
    ({"HTTP_HOST": "::"}, True),
    ({"HTTP_HOST": "::1"}, False),
    ({"HTTP_HOST": "localhost"}, False),
    ({"HTTP_HOST": "0.0.0.0", "HTTP_PASSWORD": "s3cret"}, False),
])
def test_an_open_page_without_a_password_is_said_at_startup(
        monkeypatch, tmp_path, caplog, env, warned):
    # The defaults look at the real environment.
    monkeypatch.setenv("SCRIPTORIUM_CONTAINER", env.get("SCRIPTORIUM_CONTAINER", ""))
    code, _ = _main(monkeypatch, tmp_path, env=env)
    assert code == 0
    said = [r for r in caplog.records if "HTTP_PASSWORD" in r.getMessage()]
    assert [r.levelname for r in said] == (["WARNING"] if warned else [])
    assert "s3cret" not in caplog.text


@pytest.mark.parametrize("container, way", [("1", "127.0.0.1:8088:9000"),
                                            ("", "HTTP_HOST=127.0.0.1")])
def test_the_warning_names_the_way_out_that_works_here(
        monkeypatch, tmp_path, caplog, container, way):
    monkeypatch.setenv("SCRIPTORIUM_CONTAINER", container)
    _main(monkeypatch, tmp_path, env={"HTTP_HOST": "0.0.0.0", "HTTP_PORT": "9000"})
    assert way in caplog.text
