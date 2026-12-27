"""Defaults inside the image and outside it, and the command line."""

import os
from pathlib import Path

import pytest

from scriptorium import cli, config, privileges, settings, system

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def container(monkeypatch):
    monkeypatch.setenv("SCRIPTORIUM_CONTAINER", "1")


def test_the_image_keeps_its_promised_defaults(container):
    cfg = config.from_env({"STATE_DIR": "", "MODEL_DIR": ""})
    assert cfg.watch.state_dir == "/state"
    assert cfg.model.directory == "/models"
    assert cfg.server.host == "0.0.0.0"
    assert cfg.stash.url == "http://stash:9999"
    assert cfg.model.threads == 6


def test_the_dockerfile_says_it_is_a_container():
    assert "SCRIPTORIUM_CONTAINER=1" in (ROOT / "Dockerfile").read_text(encoding="utf-8")


def test_an_ordinary_install_stays_in_the_users_folders():
    cfg = config.from_env({})
    assert Path(cfg.watch.state_dir).is_absolute()
    assert Path.home() in Path(cfg.watch.state_dir).parents
    assert Path.home() in Path(cfg.model.directory).parents
    assert cfg.server.host == "127.0.0.1"


@pytest.mark.parametrize("platform,state,models", [
    ("linux", ".local/state/scriptorium", ".local/share/scriptorium/models"),
    ("darwin", "Library/Application Support/Scriptorium/state",
     "Library/Application Support/Scriptorium/models"),
    ("win32", "AppData/Local/Scriptorium/state", "AppData/Local/Scriptorium/models"),
])
def test_each_system_has_its_own_place(platform, state, models):
    d = system.defaults({}, platform)
    assert Path(d.state_dir) == Path.home() / state
    assert Path(d.model_dir) == Path.home() / models


def test_xdg_is_followed_and_a_relative_one_ignored(tmp_path):
    d = system.defaults({"XDG_STATE_HOME": str(tmp_path), "XDG_DATA_HOME": "rel"}, "linux")
    assert Path(d.state_dir) == tmp_path / "scriptorium"
    assert Path(d.model_dir) == Path.home() / ".local/share/scriptorium/models"


def test_default_folders_do_not_show_as_changed(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    rows = {n: changed for _, g in settings.groups(config.from_env({})) for n, _, changed in g}
    assert not any(rows.values())


def test_telemetry_is_off_and_models_stay_together(tmp_path):
    env = {"ORT_DISABLE_TELEMETRY": "0"}
    cfg = config.from_env({"MODEL_DIR": str(tmp_path / "m"), "STATE_DIR": str(tmp_path / "s")})
    system.prepare(cfg, env)
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "1"
    assert env["ORT_DISABLE_TELEMETRY"] == "0"  # the user's word stands
    assert env["HF_HOME"] == str(tmp_path / "m" / "hf")
    assert not (tmp_path / "s").exists()


def test_the_default_state_folder_is_made(monkeypatch, tmp_path):
    monkeypatch.setattr(system, "defaults", lambda env=None: system.Defaults(
        str(tmp_path / "a" / "state"), str(tmp_path / "m"), "127.0.0.1", "http://x", 1))
    system.prepare(config.from_env({}), {})
    assert (tmp_path / "a" / "state").is_dir()


def test_the_container_environment_is_left_alone():
    env = {"SCRIPTORIUM_CONTAINER": "1"}
    system.prepare(config.from_env({}), env)
    assert env == {"SCRIPTORIUM_CONTAINER": "1"}


def test_folders_on_the_command_line(tmp_path):
    odd = tmp_path / "one, two"
    cfg = cli.load_config([str(odd), "--lang", "en,es", "--once"], {"WATCH_DIRS": "/old"})
    assert cfg.watch.dirs == [str(odd)]
    assert cfg.watch.langs == ["en", "es"]
    assert cfg.run.run_once is True


def test_a_relative_folder_is_made_absolute():
    assert cli.load_config(["videos"], {}).watch.dirs == [os.path.abspath("videos")]


def test_no_arguments_leaves_the_environment_in_charge():
    cfg = cli.load_config([], {"WATCH_DIRS": "/a,/b"})
    assert cfg.watch.dirs == ["/a", "/b"]
    assert cfg.run.run_once is False


def test_a_folder_and_stash_together_are_refused():
    with pytest.raises(config.ConfigError):
        cli.load_config(["videos"], {"STASH_URL": "http://stash:9999"})


def test_a_bad_language_is_refused():
    with pytest.raises(config.ConfigError):
        cli.load_config(["videos", "--lang", "klingonese"], {})


@pytest.fixture(autouse=True)
def no_settings_file(monkeypatch, tmp_path):
    monkeypatch.setattr(system, "settings_file", lambda *a: tmp_path / "conf" / "settings.env")
    return tmp_path / "conf" / "settings.env"


def _file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_the_settings_file_is_read(no_settings_file):
    _file(no_settings_file, '\ufeff# mine\n\nWATCH_DIRS = "/vidéos/a"\nWATCH_LANGS=en\n')
    cfg = cli.load_config([], {})
    assert cfg.watch.dirs == ["/vidéos/a"]
    assert cfg.watch.langs == ["en"]


def test_the_environment_wins_over_the_file(no_settings_file):
    _file(no_settings_file, "WATCH_DIRS=/a\nMODEL=tiny\nWATCH_LANGS=en\n")
    cfg = cli.load_config([], {"MODEL": "base", "WATCH_LANGS": ""})
    assert cfg.model.name == "base"
    assert cfg.watch.langs == ["en"]  # set but empty is unset, as everywhere


@pytest.mark.parametrize("argv,env", [(["videos"], {}), ([], {"WATCH_DIRS": "videos"})])
def test_another_source_replaces_the_files_own(no_settings_file, argv, env):
    _file(no_settings_file, "STASH_URL=http://stash:9999\nMODEL=tiny\n")
    cfg = cli.load_config(argv, env)
    assert len(cfg.watch.dirs) == 1
    assert cfg.model.name == "tiny"


@pytest.mark.parametrize("text", ["WATCH_DIR=/a\n", "tok-marker\n"])
def test_a_bad_line_is_refused_by_number(no_settings_file, text):
    _file(no_settings_file, "# x\n" + text)
    with pytest.raises(config.ConfigError, match="line 2") as e:
        cli.load_config([], {})
    assert "tok-marker" not in str(e.value)


def test_init_makes_a_private_file_once(no_settings_file, capsys):
    with pytest.raises(SystemExit) as e:
        cli.load_config(["--init"], {})
    assert e.value.code == 0
    assert str(no_settings_file) in capsys.readouterr().out
    if os.name == "posix":
        assert no_settings_file.stat().st_mode & 0o777 == 0o600
    assert cli.load_config([], {}) == config.from_env({})  # all commented out
    _file(no_settings_file, "MODEL=tiny\n")
    with pytest.raises(SystemExit):
        cli.load_config(["--init"], {})
    assert no_settings_file.read_text(encoding="utf-8") == "MODEL=tiny\n"


def test_the_template_names_real_settings(no_settings_file):
    text = cli.TEMPLATE.replace("\n#", "\n").format(models="/m", state="/s")
    _file(no_settings_file, "\n".join(x for x in text.splitlines() if x.split("=")[0].isupper()))
    assert len(cli.read_settings(no_settings_file)) == 8


def test_requirements_beyond_the_image_are_windows_only():
    # `make pins` compares the rest with the image.
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if ";" in line:
            assert line.endswith('; sys_platform == "win32"')


def test_puid_is_ignored_where_there_are_no_uids(monkeypatch, caplog):
    monkeypatch.delattr(os, "geteuid", raising=False)
    assert privileges.drop_privileges(config.from_env({"PUID": "1000"})) is True
    assert "ignoring" in caplog.text
