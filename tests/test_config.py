import pytest

from scriptorium import config


def test_empty_environment_yields_working_defaults():
    cfg = config.from_env({})
    assert cfg.stash.url == "http://localhost:9999"
    assert cfg.model.name == "large-v3-turbo"
    assert cfg.run.poll_seconds == 120
    assert cfg.tags.request == ["subs:en", "subs:es", "subs:auto"]


@pytest.mark.parametrize("name,path,value", [
    ("STASH_URL", ("stash", "url"), "http://box:9999"),
    ("STASH_API_KEY", ("stash", "api_key"), "secret"),
    ("PATH_FROM", ("stash", "path_from"), "/a"),
    ("PATH_TO", ("stash", "path_to"), "/b"),
    ("MODEL", ("model", "name"), "large-v3"),
    ("MODEL_DIR", ("model", "directory"), "/m"),
    ("DEVICE", ("model", "device"), "cuda"),
    ("COMPUTE_TYPE", ("model", "compute_type"), "float16"),
    ("TRANSLATE_MODEL", ("model", "translate_model"), "large-v3"),
    ("DONE_TAG", ("tags", "done"), "done"),
    ("FAILED_TAG", ("tags", "failed"), "failed"),
    ("OLLAMA_MODEL", ("ollama", "model"), "qwen3:8b"),
    ("TRANSLATE_MODE", ("ollama", "mode"), "json"),
    ("LLM_API_KEY", ("ollama", "api_key"), "sk-x"),
    ("LLM_MODEL", ("ollama", "model"), "m"),
    ("LLM_URL", ("ollama", "url"), "http://llm:8080"),
    ("HTTP_HOST", ("server", "host"), "127.0.0.1"),
    ("STATE_DIR", ("watch", "state_dir"), "/var/lib/scriptorium"),
    ("COVE_URL", ("cove", "url"), "http://cove:5073"),
    ("COVE_API_TOKEN", ("cove", "token"), "tk"),
])
def test_every_string_env_var_is_wired(name, path, value):
    cfg = config.from_env({name: value})
    section, field = path
    assert getattr(getattr(cfg, section), field) == value


@pytest.mark.parametrize("name,path,value", [
    ("THREADS", ("model", "threads"), 12),
    ("BEAM_SIZE", ("model", "beam_size"), 1),
    ("OLLAMA_BATCH", ("ollama", "batch"), 40),
    ("POLL_SECONDS", ("run", "poll_seconds"), 30),
    ("HTTP_PORT", ("server", "port"), 9000),
    ("WATCH_MIN_AGE", ("watch", "min_age"), 5),
    ("PUID", ("identity", "puid"), 1000),
    ("PGID", ("identity", "pgid"), 1000),
    ("RETRY_TRANSIENT", ("run", "retry_transient"), 2),
])
def test_every_int_env_var_is_wired(name, path, value):
    env = {name: str(value)}
    cfg = config.from_env(env)
    section, field = path
    assert getattr(getattr(cfg, section), field) == value


@pytest.mark.parametrize("name,path", [
    ("WORD_TIMESTAMPS", ("model", "word_timestamps")),
    ("RUN_ONCE", ("run", "run_once")),
    ("DRY_RUN", ("run", "dry_run")),
    ("OLLAMA_PULL", ("ollama", "pull")),
    ("WATCH_RETRY_FAILED", ("watch", "retry_failed")),
    ("UPDATE_CHECK", ("run", "update_check")),
])
def test_every_bool_env_var_is_wired(name, path):
    section, field = path
    assert getattr(getattr(config.from_env({name: "1"}), section), field) is True
    assert getattr(getattr(config.from_env({name: "0"}), section), field) is False


def test_empty_string_is_treated_as_unset():
    # The shipped compose writes STASH_API_KEY= when auth is off, and
    # int("") would otherwise crash at startup.
    cfg = config.from_env({"STASH_API_KEY": "", "POLL_SECONDS": "", "STASH_URL": ""})
    assert cfg.stash.api_key == ""
    assert cfg.run.poll_seconds == 120
    assert cfg.stash.url == "http://localhost:9999"


def test_trailing_slash_is_stripped_from_urls():
    cfg = config.from_env({"STASH_URL": "http://box:9999/",
                           "OLLAMA_URL": "http://ollama:11434/"})
    assert cfg.stash.url == "http://box:9999"
    assert cfg.ollama.url == "http://ollama:11434"


def test_request_tags_are_split_and_trimmed():
    cfg = config.from_env({"REQUEST_TAGS": " subs:en , subs:fr ,, "})
    assert cfg.tags.request == ["subs:en", "subs:fr"]


def test_cove_api_token_is_never_shown():
    cfg = config.from_env({"COVE_URL": "http://cove", "COVE_API_TOKEN": "tk"})
    assert "tk" not in repr(cfg)


def test_cove_is_off_by_default():
    assert config.from_env({}).cove.url == ""


@pytest.mark.parametrize("env,named", [
    ({"COVE_URL": "http://c", "WATCH_DIRS": "/m"}, "WATCH_DIRS and COVE_URL"),
    ({"COVE_URL": "http://c", "STASH_URL": "http://s"}, "COVE_URL and STASH_URL"),
])
def test_cove_refuses_to_share_a_container(env, named):
    with pytest.raises(config.ConfigError, match=named):
        config.from_env(env)


def test_watch_dirs_are_split_and_trimmed():
    cfg = config.from_env({"WATCH_DIRS": " /media , /more ,, "})
    assert cfg.watch.dirs == ["/media", "/more"]


def test_watch_langs_are_canonicalised_like_tags_are():
    # subs:eng and subs:en name one language; WATCH_LANGS must not be the
    # one place where they name two.
    assert config.from_env({"WATCH_LANGS": "ENG,en,auto"}).watch.langs == ["en", "auto"]


def test_a_watch_language_stash_could_not_attach_is_a_clear_error():
    with pytest.raises(config.ConfigError, match="WATCH_LANGS"):
        config.from_env({"WATCH_LANGS": "pt-BR"})


def test_a_non_numeric_int_is_a_clear_error():
    with pytest.raises(config.ConfigError, match="THREADS"):
        config.from_env({"THREADS": "lots"})


@pytest.mark.parametrize("raw,want", [
    ("y", True), ("N", False), ("On", True), ("OFF", False), (" yes ", True),
])
def test_booleans_accept_the_common_spellings_in_any_case(raw, want):
    assert config.from_env({"DRY_RUN": raw}).run.dry_run is want


@pytest.mark.parametrize("raw", ["yse", "dryrun", "2", "enable", "ture"])
def test_an_unrecognised_boolean_is_refused_not_read_as_off(raw):
    # DRY_RUN=y used to be a live run: a typo must not change what the worker does.
    with pytest.raises(config.ConfigError, match="DRY_RUN.*true/1/yes/on"):
        config.from_env({"DRY_RUN": raw})


@pytest.mark.parametrize("raw,want", [
    ("0", "false"), ("no", "false"), ("OFF", "false"), ("false", "false"),
    ("1", "true"), ("yes", "true"), ("On", "true"), ("true", "true"),
    ("AUTO", "auto"),
])
def test_tag_discovery_reads_booleans_like_every_other_flag(raw, want):
    assert config.from_env({"TAG_DISCOVERY": raw}).tags.discover == want


def test_an_unknown_tag_discovery_is_a_clear_error():
    with pytest.raises(config.ConfigError, match="TAG_DISCOVERY"):
        config.from_env({"TAG_DISCOVERY": "maybe"})


@pytest.mark.parametrize("value", ["0", "-5"])
def test_a_poll_interval_below_one_second_is_refused(value):
    # Zero made the queue loop spin, querying Stash as fast as it could.
    with pytest.raises(config.ConfigError, match="POLL_SECONDS"):
        config.from_env({"POLL_SECONDS": value})


@pytest.mark.parametrize("raw", ["0", "-5"])
def test_a_batch_below_one_is_refused(raw):
    with pytest.raises(config.ConfigError, match="OLLAMA_BATCH"):
        config.from_env({"OLLAMA_BATCH": raw})


def test_retry_transient_defaults_to_five_and_takes_zero():
    assert config.from_env({}).run.retry_transient == 5
    assert config.from_env({"RETRY_TRANSIENT": "0"}).run.retry_transient == 0


def test_a_negative_retry_transient_is_refused():
    with pytest.raises(config.ConfigError, match="RETRY_TRANSIENT"):
        config.from_env({"RETRY_TRANSIENT": "-1"})


def test_an_unknown_translate_mode_is_a_clear_error():
    with pytest.raises(config.ConfigError, match="TRANSLATE_MODE"):
        config.from_env({"TRANSLATE_MODE": "jsno"})
    assert config.from_env({"TRANSLATE_MODE": "LINES"}).ollama.mode == "lines"


def test_audio_stream_defaults_to_zero():
    assert config.from_env({}).model.audio_stream == 0


@pytest.mark.parametrize("raw,want", [
    ("0", 0), ("1", 1), (" 2 ", 2), ("ja", "ja"), ("JPN", "ja"), ("eng", "en"),
])
def test_audio_stream_accepts_index_or_language(raw, want):
    assert config.from_env({"AUDIO_STREAM": raw}).model.audio_stream == want


@pytest.mark.parametrize("raw", ["-1", "1.5", "pt-BR", "zzzz", "first"])
def test_audio_stream_rejects_anything_else(raw):
    with pytest.raises(config.ConfigError, match="AUDIO_STREAM"):
        config.from_env({"AUDIO_STREAM": raw})


@pytest.mark.parametrize("env", [
    {"TRANSLATE_MODEL": "large-v3-turbo"}, {"BEAM_SIZE": "0"}, {"THREADS": "-3"},
    {"POLL_SECONDS": "99999999999"}, {"WATCH_EXTENSIONS": "m*4"},
    {"LLM_URL": "http://bob:s3cret@ollama"}, {"OLLAMA_URL": "http://bob:s3/ret@ollama:1"},
    {"STASH_URL": "http://bob:s3cret@stash:9999"}, {"COVE_URL": "bob:s3cret@cove"},
    {"MOANSUBS_URL": "http://bob:s3cret@m.test"}])
def test_a_value_that_never_worked_is_refused(env):
    with pytest.raises(config.ConfigError) as e:
        config.from_env(env)
    assert "s3" not in str(e.value) and next(iter(env)) in str(e.value)


def test_extensions_may_be_written_as_patterns():
    assert config.from_env({"WATCH_EXTENSIONS": "*.mkv,.mp4,ts"}).watch.extensions == [
        "mkv", "mp4", "ts"]
