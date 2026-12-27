"""PUID/PGID: the drop order, the non-root and failure paths, and the writable check."""

import logging
import os

import pytest

from scriptorium import config, privileges

pytestmark = pytest.mark.skipif(not hasattr(os, "geteuid"), reason="no uids on this system")


class Syscalls:
    def __init__(self, monkeypatch, euid=0, fail=None):
        self.calls = []
        self.fail = fail
        monkeypatch.setattr(os, "geteuid", lambda: euid)
        monkeypatch.setattr(os, "setgroups", self._record("setgroups"))
        monkeypatch.setattr(os, "setgid", self._record("setgid"))
        monkeypatch.setattr(os, "setuid", self._record("setuid"))

    def _record(self, name):
        def call(arg):
            self.calls.append((name, arg))
            if name == self.fail:
                raise OSError(1, "Operation not permitted")
        return call


def cfg_for(tmp_path, **env):
    base = {"MODEL_DIR": str(tmp_path / "models"), "STATE_DIR": str(tmp_path / "state")}
    return config.from_env({**base, **env})


def test_nothing_is_called_when_unset(monkeypatch, tmp_path):
    calls = Syscalls(monkeypatch)
    assert privileges.drop_privileges(cfg_for(tmp_path)) is True
    assert calls.calls == []


def test_both_set_drops_groups_then_gid_then_uid(monkeypatch, tmp_path):
    calls = Syscalls(monkeypatch)
    cfg = cfg_for(tmp_path, PUID="1000", PGID="1001")
    assert privileges.drop_privileges(cfg) is True
    assert calls.calls == [("setgroups", []), ("setgid", 1001), ("setuid", 1000)]


def test_pgid_alone_warns_and_keeps_running(monkeypatch, tmp_path, caplog):
    # Refusing would stop containers that ran this way before; the files stay
    # root-owned, so say so.
    calls = Syscalls(monkeypatch)
    with caplog.at_level("WARNING"):
        assert privileges.drop_privileges(cfg_for(tmp_path, PGID="1001")) is True
    assert ("setgid", 1001) in calls.calls
    assert not any(c[0] == "setuid" for c in calls.calls)
    assert "PGID is set without PUID" in caplog.text


def test_only_uid_set_changes_only_the_user(monkeypatch, tmp_path):
    calls = Syscalls(monkeypatch)
    assert privileges.drop_privileges(cfg_for(tmp_path, PUID="1000")) is True
    assert calls.calls == [("setgroups", []), ("setuid", 1000)]


def test_not_root_warns_and_changes_nothing(monkeypatch, tmp_path, caplog):
    calls = Syscalls(monkeypatch, euid=1000)
    with caplog.at_level(logging.WARNING, logger="scriptorium.privileges"):
        assert privileges.drop_privileges(cfg_for(tmp_path, PUID="1000", PGID="1000")) is True
    assert calls.calls == []
    assert "ignoring" in caplog.text


def test_a_failed_setuid_signals_failure(monkeypatch, tmp_path, caplog):
    calls = Syscalls(monkeypatch, fail="setuid")
    with caplog.at_level(logging.ERROR, logger="scriptorium.privileges"):
        assert privileges.drop_privileges(cfg_for(tmp_path, PUID="1000", PGID="1000")) is False
    assert ("setuid", 1000) in calls.calls
    assert "could not drop privileges" in caplog.text


def test_unwritable_model_dir_is_named_with_the_identity(monkeypatch, tmp_path, caplog):
    Syscalls(monkeypatch)
    monkeypatch.setattr(os, "access", lambda path, mode: False)
    with caplog.at_level(logging.WARNING, logger="scriptorium.privileges"):
        assert privileges.drop_privileges(cfg_for(tmp_path, PUID="1000", PGID="1001")) is True
    assert str(tmp_path / "models") in caplog.text
    assert "1000:1001" in caplog.text
    assert "chown" in caplog.text
    assert "STATE_DIR" not in caplog.text


def test_state_dir_is_checked_only_in_folder_mode(monkeypatch, tmp_path, caplog):
    Syscalls(monkeypatch)
    monkeypatch.setattr(os, "access", lambda path, mode: False)
    cfg = cfg_for(tmp_path, PUID="1000", WATCH_DIRS=str(tmp_path))
    with caplog.at_level(logging.WARNING, logger="scriptorium.privileges"):
        privileges.drop_privileges(cfg)
    assert "STATE_DIR" in caplog.text


def test_writable_dirs_are_silent(monkeypatch, tmp_path, caplog):
    Syscalls(monkeypatch)
    monkeypatch.setattr(os, "access", lambda path, mode: True)
    with caplog.at_level(logging.WARNING, logger="scriptorium.privileges"):
        assert privileges.drop_privileges(cfg_for(tmp_path, PUID="1000")) is True
    assert caplog.text == ""


@pytest.mark.parametrize("name", ["PUID", "PGID"])
def test_a_negative_id_is_a_clear_error(name):
    with pytest.raises(config.ConfigError, match=name):
        config.from_env({name: "-1"})


@pytest.mark.parametrize("name", ["PUID", "PGID"])
def test_a_non_numeric_id_is_a_clear_error(name):
    with pytest.raises(config.ConfigError, match=name):
        config.from_env({name: "abc"})


def test_ids_are_optional_and_empty_means_unset():
    ident = config.from_env({"PUID": "", "PGID": " "}).identity
    assert ident.puid is None and ident.pgid is None
    ident = config.from_env({"PUID": "1000", "PGID": "0"}).identity
    assert (ident.puid, ident.pgid) == (1000, 0)


@pytest.mark.parametrize("held,handed", [((), True), (("blob",), False)])
def test_only_a_new_volume_is_handed_over(monkeypatch, tmp_path, held, handed):
    Syscalls(monkeypatch)
    models = tmp_path / "models"
    models.mkdir()
    for name in held:
        (models / name).write_text("")
    real, given = os.stat, []

    class Roots:
        st_uid = 0
    monkeypatch.setattr(privileges.os, "stat", lambda p, *a, **kw: (
        Roots if p == str(models) else real(p, *a, **kw)))
    monkeypatch.setattr(os, "chown", lambda *a: given.append(a))
    privileges.drop_privileges(cfg_for(tmp_path, PUID="1000", PGID="1001"))
    assert given == ([(str(models), 1000, 1001)] if handed else [])
