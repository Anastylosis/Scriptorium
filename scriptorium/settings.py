"""The settings in force, for the status page. Read only, and no secrets.

tests/test_settings.py fails when a variable config.py reads is missing here.
"""

import re
from urllib.parse import urlsplit, urlunsplit

from . import config

# Shown as set or not set, never as their value.
SECRETS = frozenset({"STASH_API_KEY", "COVE_API_TOKEN", "LLM_API_KEY",
                     "HTTP_PASSWORD"})

# (heading, {variable: attribute path in Config})
GROUPS = (
    ("Stash", {
        "STASH_URL": "stash.url", "STASH_API_KEY": "stash.api_key"}),
    ("Cove", {
        "COVE_URL": "cove.url", "COVE_API_TOKEN": "cove.token"}),
    ("Paths and tags", {
        "PATH_FROM": "stash.path_from", "PATH_TO": "stash.path_to",
        "REQUEST_TAGS": "tags.request", "TAG_DISCOVERY": "tags.discover",
        "CREATE_TAGS": "tags.create", "IGNORE_TAGS": "tags.ignore",
        "DONE_TAG": "tags.done", "FAILED_TAG": "tags.failed"}),
    ("Folders", {
        "WATCH_DIRS": "watch.dirs", "WATCH_LANGS": "watch.langs",
        "WATCH_EXTENSIONS": "watch.extensions",
        "WATCH_MIN_AGE": "watch.min_age",
        "WATCH_RETRY_FAILED": "watch.retry_failed"}),
    ("Transcription", {
        "MODEL": "model.name", "TRANSLATE_MODEL": "model.translate_model",
        "DEVICE": "model.device", "COMPUTE_TYPE": "model.compute_type",
        "THREADS": "model.threads", "BEAM_SIZE": "model.beam_size",
        "AUDIO_STREAM": "model.audio_stream",
        "WORD_TIMESTAMPS": "model.word_timestamps",
        "MIN_LANG_CONFIDENCE": "run.min_lang_confidence",
        "HOTWORDS": "model.hotwords",
        "HOTWORDS_FROM_LIBRARY": "model.hotwords_from_library",
        "EXTRA_JUNK": "model.extra_junk", "MODEL_DIR": "model.directory"}),
    ("Translation", {
        "LLM_URL": "ollama.url", "LLM_API": "ollama.api",
        "LLM_API_KEY": "ollama.api_key", "LLM_MODEL": "ollama.model",
        "TRANSLATE_MODE": "ollama.mode", "OLLAMA_BATCH": "ollama.batch",
        "OLLAMA_PULL": "ollama.pull", "LLM_CONTEXT": "ollama.context",
        "GLOSSARY_FILE": "ollama.glossary",
        "RETRY_TRANSIENT": "run.retry_transient"}),
    ("Subtitles", {
        "OUTPUT_FORMATS": "output.formats", "REGENERATE": "run.regenerate",
        "REUSE_TRANSCRIPT": "run.reuse_transcript",
        "MOANSUBS": "moansubs.mode", "MOANSUBS_URL": "moansubs.url",
        "ANNOTATE": "annotate.mode", "ANNOTATE_TEXT": "annotate.text",
        "ANNOTATE_SECONDS": "annotate.seconds", "ANNOTATE_GAP": "annotate.gap",
        "ANNOTATE_SIDECAR": "annotate.sidecar"}),
    ("Running", {
        "POLL_SECONDS": "run.poll_seconds", "RUN_ONCE": "run.run_once",
        "DRY_RUN": "run.dry_run", "STATE_DIR": "watch.state_dir",
        "UPDATE_CHECK": "run.update_check", "HTTP_HOST": "server.host",
        "HTTP_PORT": "server.port", "HTTP_PASSWORD": "server.password",
        "PUID": "identity.puid", "PGID": "identity.pgid"}),
)

# Older spellings, shown under the setting they feed.
ALIASES = {"OLLAMA_URL": "LLM_URL", "OLLAMA_MODEL": "LLM_MODEL",
           "OVERWRITE": "REGENERATE"}

_UNUSED = {"stash": {"Cove", "Folders"}, "cove": {"Stash", "Folders"},
           "folder": {"Stash", "Cove", "Paths and tags"}}


def mode(cfg):
    return "folder" if cfg.watch.dirs else "cove" if cfg.cove.url else "stash"


def _at(cfg, path):
    for name in path.split("."):
        cfg = getattr(cfg, name)
    return cfg


def redact(text):
    """`text` without the credentials a URL in it may carry."""
    return re.sub(r"(?<=://)[^/\s@]*@", "***@", str(text))


def _url(value):
    parts = urlsplit(value)
    return redact(urlunsplit(parts._replace(query="***" if parts.query else "")))


def _shown(name, value):
    if name in SECRETS:
        return "set" if value else "not set"
    if value in ("", None) or value == []:
        return "not set"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, list):
        return ", ".join(value)
    if name.endswith("_URL"):
        return _url(value)
    return str(value)


def groups(cfg):
    """[(heading, [(variable, value as shown, changed from the default)])]"""
    plain = config.from_env({})
    skip = _UNUSED[mode(cfg)]
    return [(heading, [(name, _shown(name, _at(cfg, path)),
                        _at(cfg, path) != _at(plain, path))
                       for name, path in rows.items()])
            for heading, rows in GROUPS if heading not in skip]
