"""The settings table: complete, and quiet about secrets."""

import pytest

from scriptorium import config, page, settings, status


class Recorder(dict):
    def __init__(self):
        super().__init__()
        self.asked = set()

    def get(self, name, default=None):
        self.asked.add(name)
        return super().get(name, default)


def listed():
    return {name for _, rows in settings.GROUPS for name in rows}


def test_every_variable_that_is_read_is_listed():
    env = Recorder()
    config.from_env(env)
    assert env.asked - settings.ALIASES.keys() == listed()


@pytest.mark.parametrize("env, there, absent", [
    ({}, "STASH_URL", "COVE_URL"),
    ({"COVE_URL": "http://cove"}, "COVE_API_TOKEN", "STASH_URL"),
    ({"WATCH_DIRS": "/media"}, "WATCH_LANGS", "PATH_FROM")])
def test_only_what_the_mode_uses_is_shown(env, there, absent):
    names = {n for _, rows in settings.groups(config.from_env(env))
             for n, _, _ in rows}
    assert there in names and absent not in names


def test_a_changed_setting_stands_out():
    rows = {n: (v, c) for _, g in settings.groups(config.from_env(
        {"MODEL": "tiny", "HOTWORDS": "Ann, Bo", "OLLAMA_URL": "http://llm"}))
        for n, v, c in g}
    assert rows["MODEL"] == ("tiny", True)
    assert rows["HOTWORDS"] == ("Ann, Bo", True)
    assert rows["LLM_URL"] == ("http://llm", True)
    assert rows["BEAM_SIZE"] == ("5", False)


def connections(env, **seen):
    store = status.Store()
    for service, args in seen.items():
        store.health(service, *args)
    return page.settings_parts(store, config.from_env(env))["connections"]


def test_connections_say_what_happened_last():
    env = {"LLM_URL": "http://llm", "MOANSUBS": "human"}
    html = connections(env, library=(True,),
                       llm=(False, "http://u:hush@llm refused <it>"))
    assert "working" in html and "refused &lt;it&gt;" in html
    assert "hush" not in html and "not used yet" in html


def test_a_service_that_is_off_is_not_listed():
    html = connections({}, library=(True,))
    assert "MoanSubs" not in html and "Translation" not in html


@pytest.mark.parametrize("url", [
    "http://u:hush@h:1/x", "http://u:hush@hush@h/x", "http://u:pa/hush@h",
    "http://h/x?key=hush", "http://h/x?k=1#frag=hush", "http://h/#hush"])
def test_nothing_hidden_in_a_url_is_shown(url):
    import logging

    from scriptorium import logsetup
    line = logsetup.Formatter("%(message)s").format(logging.LogRecord(
        "x", 20, "", 0, "could not reach <%s>: refused", (url,), None))
    assert "hush" not in line and line.endswith(": refused")
    assert "hush" not in settings.redact(url)


def test_an_ordinary_url_is_left_alone():
    for text in ("Stash at http://stash:9999", "a@b.test", "why? #1"):
        assert settings.redact(text) == text
