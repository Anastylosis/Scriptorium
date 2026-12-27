"""Configuration, read from the environment.

Every setting has a default, so an empty environment produces a usable
config. An environment variable set to the empty string is treated as
unset: the shipped compose file writes `STASH_API_KEY=` when auth is off,
and `int("")` would otherwise crash at startup.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field

from . import langs, system


class ConfigError(ValueError):
    pass


MAX_POLL_SECONDS = 365 * 24 * 3600


def _get(env, name, default):
    v = env.get(name)
    return default if v is None or v.strip() == "" else v.strip()


def _int(env, name, default):
    raw = _get(env, name, None)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None


_TRUE = ("1", "true", "yes", "on", "y")
_FALSE = ("0", "false", "no", "off", "n")


def _bool(env, name, default):
    # An unknown word is refused: read as off, DRY_RUN=ye would start a live run.
    raw = _get(env, name, None)
    if raw is None:
        return default
    word = raw.lower()
    if word in _TRUE:
        return True
    if word in _FALSE:
        return False
    raise ConfigError(
        f"{name} must be true/1/yes/on/y or false/0/no/off/n, got {raw!r}")


def _url(env, name, default=""):
    raw = _get(env, name, default).rstrip("/")
    # Such an address never worked, and errors would print the password.
    if "@" in raw:
        raise ConfigError(f"{name} must not contain a user name or password")
    return raw


def _discovery(env):
    raw = _get(env, "TAG_DISCOVERY", "auto").lower()
    if raw in _TRUE:
        return "true"
    if raw in _FALSE:
        return "false"
    if raw == "auto":
        return raw
    raise ConfigError(
        "TAG_DISCOVERY must be auto, true/1/yes/on or false/0/no/off, "
        f"got {raw!r}")


def _batch(env):
    n = _int(env, "OLLAMA_BATCH", 20)
    if n < 1:
        raise ConfigError(f"OLLAMA_BATCH must be at least 1, got {n}")
    return n


def _context(env):
    n = _int(env, "LLM_CONTEXT", 0)
    if not 0 <= n <= 50:
        raise ConfigError(f"LLM_CONTEXT must be between 0 and 50, got {n}")
    return n


def _poll_seconds(env):
    # 0 is a busy loop of Stash queries, not a faster poll.
    n = _int(env, "POLL_SECONDS", 120)
    if n < 1:
        raise ConfigError(f"POLL_SECONDS must be at least 1, got {n}")
    # Longer waits overflow the timer.
    if n > MAX_POLL_SECONDS:
        raise ConfigError(
            f"POLL_SECONDS must be at most {MAX_POLL_SECONDS} (a year), got {n}")
    return n


def _at_least(env, name, default, floor):
    n = _int(env, name, default)
    if n < floor:
        raise ConfigError(f"{name} must be at least {floor}, got {n}")
    return n


def _translate_model(env):
    name = _get(env, "TRANSLATE_MODEL", "")
    # Turbo answers a translate request with the spoken language, no error.
    if "turbo" in name.lower():
        raise ConfigError(
            f"TRANSLATE_MODEL={name} cannot translate: turbo models only "
            f"transcribe. Use large-v3, or leave it unset")
    return name


def _extensions(env):
    out = [e.removeprefix("*").lstrip(".")
           for e in _list(env, "WATCH_EXTENSIONS", WatchCfg().extensions)]
    for ext in out:
        if not ext or any(c in ext for c in "*?/"):
            raise ConfigError(
                f"WATCH_EXTENSIONS must be plain extensions such as mkv, got {ext!r}")
    return out


def _retry_transient(env):
    n = _int(env, "RETRY_TRANSIENT", 5)
    if n < 0:
        raise ConfigError(f"RETRY_TRANSIENT must be 0 or more, got {n}")
    return n


def _translate_mode(env):
    raw = _get(env, "TRANSLATE_MODE", "auto").lower()
    if raw not in TRANSLATE_MODES:
        raise ConfigError(
            f"TRANSLATE_MODE must be one of {', '.join(TRANSLATE_MODES)}, "
            f"got {raw!r}")
    return raw


def _llm_api(env):
    raw = _get(env, "LLM_API", "ollama").lower()
    if raw not in LLM_APIS:
        raise ConfigError(
            f"LLM_API must be one of {', '.join(LLM_APIS)}, got {raw!r}")
    return raw


def _audio_stream(env):
    raw = _get(env, "AUDIO_STREAM", "0").strip().lower()
    if raw.isascii() and raw.isdigit():
        return int(raw)
    code = langs.normalize(raw)
    if code is None:
        raise ConfigError(
            "AUDIO_STREAM must be a stream number or an ISO 639 code, "
            f"got {raw!r}")
    return code


def _float(env, name, default):
    raw = _get(env, name, None)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from None


def _numeric_id(env, name):
    n = _int(env, name, None)
    if n is not None and n < 0:
        raise ConfigError(f"{name} must not be negative, got {n}")
    return n


def _identity(env):
    # PGID alone is allowed (it ran before PUID/PGID were checked);
    # privileges warns that the files stay owned by root.
    return IdentityCfg(puid=_numeric_id(env, "PUID"), pgid=_numeric_id(env, "PGID"))


def _list(env, name, default):
    raw = _get(env, name, None)
    if raw is None:
        return list(default)
    return [p.strip() for p in raw.split(",") if p.strip()]


def _moansubs(env):
    raw = _get(env, "MOANSUBS", "off").lower()
    if raw in _FALSE:
        return "off"
    if raw not in ("human", "any"):
        raise ConfigError(f"MOANSUBS must be off, human or any, got {raw!r}")
    return raw


def _extra_junk(env):
    out = _list(env, "EXTRA_JUNK", [])
    for phrase in out:
        if not any(c.isalnum() for c in phrase):
            raise ConfigError(
                f"EXTRA_JUNK: {phrase!r} has no letters or digits, so it "
                f"would drop every subtitle")
    return out


def _confidence(env):
    v = _float(env, "MIN_LANG_CONFIDENCE", 0.0)
    if not 0.0 <= v <= 1.0:
        raise ConfigError(f"MIN_LANG_CONFIDENCE must be between 0 and 1, got {v:g}")
    return v


REGENERATE_MODES = ("never", "if-ours", "always")


def _regenerate(env):
    raw = _get(env, "REGENERATE", None)
    if raw is None:
        # OVERWRITE predates REGENERATE and meant "always".
        return "always" if _bool(env, "OVERWRITE", False) else "never"
    raw = raw.lower()
    if raw not in REGENERATE_MODES:
        raise ConfigError(
            f"REGENERATE must be one of {', '.join(REGENERATE_MODES)}, got {raw!r}")
    return raw


@dataclass(frozen=True)
class StashCfg:
    url: str = "http://stash:9999"
    api_key: str = ""
    # Stash reports paths as its own process sees them; map onto ours.
    path_from: str = "/data"
    path_to: str = "/data"


@dataclass(frozen=True)
class CoveCfg:
    """Cove mode. `url` is the switch, for the same reason WATCH_DIRS is.
    PATH_FROM/PATH_TO are shared with Stash mode, in StashCfg."""
    url: str = ""
    # repr=False keeps the token out of any logged or dumped config.
    token: str = field(default="", repr=False)


@dataclass(frozen=True)
class WatchCfg:
    """Folder mode: a watched mount instead of a Stash library.

    `dirs` is the switch. STASH_URL has always had a default, so an unset one
    cannot mean "there is no Stash"; something has to be set deliberately.
    """
    dirs: list = field(default_factory=list)
    # What a video with no subs.<lang> marker near it is asking for.
    langs: list = field(default_factory=lambda: ["auto"])
    extensions: list = field(default_factory=lambda: [
        "mp4", "mkv", "m4v", "mov", "avi", "webm", "wmv", "flv", "ts",
        "mpg", "mpeg"])
    # Holds the ledger, which is folder mode's subs:done.
    state_dir: str = "/state"
    # A file still being copied in is not a file yet.
    min_age: int = 60
    # A failure is remembered, like subs:failed. Set to retry them anyway.
    retry_failed: bool = False


@dataclass(frozen=True)
class ModelCfg:
    name: str = "large-v3-turbo"
    directory: str = "/models"
    device: str = "cpu"
    compute_type: str = "int8"
    threads: int = 6
    beam_size: int = 5
    # A full model used for speech->English when `name` is a turbo
    # checkpoint, which cannot translate.
    translate_model: str = ""
    # 0-based index among the audio streams, or a normalised language code.
    audio_stream: int | str = 0
    word_timestamps: bool = False
    # Names and terms Whisper is told to expect.
    hotwords: list = field(default_factory=list)
    # Add the scene's performers, as Stash or Cove lists them.
    hotwords_from_library: bool = False
    # Whole cues to drop, on top of asr.JUNK_PATTERNS; `*` matches anything.
    extra_junk: list = field(default_factory=list)


@dataclass(frozen=True)
class TagsCfg:
    request: list = field(default_factory=lambda: ["subs:en", "subs:es", "subs:auto"])
    # True when REQUEST_TAGS was actually set, so a user-narrowed list can be
    # told apart from the built-in default.
    request_explicit: bool = False
    # auto: discover unless REQUEST_TAGS narrows the list deliberately.
    discover: str = "auto"
    # Made at startup. Other languages are created by the user on demand.
    create: list = field(default_factory=lambda: ["subs:en"])
    ignore: list = field(default_factory=list)
    done: str = "subs:done"
    failed: str = "subs:failed"


@dataclass(frozen=True)
class OllamaCfg:
    url: str = ""
    model: str = "translategemma:4b"
    batch: int = 20
    # Lines already translated that are shown again with the next request.
    context: int = 0
    glossary: str = ""
    pull: bool = True
    mode: str = "auto"
    api: str = "ollama"
    # repr=False keeps the key out of any logged or dumped config.
    api_key: str = field(default="", repr=False)


@dataclass(frozen=True)
class MoanSubsCfg:
    mode: str = "off"          # off | human | any
    url: str = "https://moansubs.org"


@dataclass(frozen=True)
class AnnotateCfg:
    mode: str = "end"          # none | start | end
    text: str = ""             # empty means the built-in template
    seconds: float = 3.0
    gap: float = 1.0
    # Write <file>.scriptorium.json alongside each subtitle. Off by default:
    # it puts a second file in the media folder for something the marker
    # already records.
    sidecar: bool = False


@dataclass(frozen=True)
class OutputCfg:
    # srt, vtt, or both. Emitting both gives Stash two caption tracks for
    # the same language.
    formats: list = field(default_factory=lambda: ["srt"])


@dataclass(frozen=True)
class RunCfg:
    poll_seconds: int = 120
    run_once: bool = False
    dry_run: bool = False
    # never | if-ours | always. if-ours overwrites only files carrying our
    # marker, leaving hand-made subtitles alone.
    regenerate: str = "never"
    # Translate from an existing transcript in the spoken language instead
    # of running Whisper over the audio again.
    reuse_transcript: bool = True
    # Language detections below this end the scene as failed; 0 is off.
    min_lang_confidence: float = 0.0
    # How often a scene that failed only because the LLM was unreachable is
    # asked again before it is tagged failed. 0 fails it at once.
    retry_transient: int = 5
    # Ask GitHub whether a newer release exists. Informational only.
    update_check: bool = True


@dataclass(frozen=True)
class ServerCfg:
    host: str = "0.0.0.0"
    port: int = 8088
    # repr=False keeps it out of any logged or dumped config.
    password: str = field(default="", repr=False)


@dataclass(frozen=True)
class IdentityCfg:
    """The uid and gid the worker drops to after startup. None keeps root."""
    puid: int | None = None
    pgid: int | None = None


@dataclass(frozen=True)
class Config:
    stash: StashCfg = field(default_factory=StashCfg)
    cove: CoveCfg = field(default_factory=CoveCfg)
    watch: WatchCfg = field(default_factory=WatchCfg)
    model: ModelCfg = field(default_factory=ModelCfg)
    tags: TagsCfg = field(default_factory=TagsCfg)
    ollama: OllamaCfg = field(default_factory=OllamaCfg)
    moansubs: MoanSubsCfg = field(default_factory=MoanSubsCfg)
    annotate: AnnotateCfg = field(default_factory=AnnotateCfg)
    output: OutputCfg = field(default_factory=OutputCfg)
    run: RunCfg = field(default_factory=RunCfg)
    server: ServerCfg = field(default_factory=ServerCfg)
    identity: IdentityCfg = field(default_factory=IdentityCfg)


TRANSLATE_MODES = ("auto", "json", "lines")
LLM_APIS = ("ollama", "openai")
ANNOTATE_MODES = ("none", "start", "end")
OUTPUT_FORMATS = ("srt", "vtt")
MIN_ANNOTATE_SECONDS = 0.2


def from_env(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    cfg = _build(env)
    if cfg.annotate.mode not in ANNOTATE_MODES:
        raise ConfigError(
            f"ANNOTATE must be one of {', '.join(ANNOTATE_MODES)}, "
            f"got {cfg.annotate.mode!r}")
    unknown = [f for f in cfg.output.formats if f not in OUTPUT_FORMATS]
    if unknown or not cfg.output.formats:
        raise ConfigError(
            f"OUTPUT_FORMATS must be one or more of {', '.join(OUTPUT_FORMATS)}, "
            f"got {', '.join(cfg.output.formats) or '(empty)'}")
    if cfg.watch.dirs and _get(env, "STASH_URL", None) is not None:
        raise ConfigError(
            "WATCH_DIRS and STASH_URL are both set. One container reads one "
            "library: unset STASH_URL for folder mode, or unset WATCH_DIRS "
            "to keep talking to Stash.")
    if cfg.cove.url and cfg.watch.dirs:
        raise ConfigError(
            "WATCH_DIRS and COVE_URL are both set. One container reads one "
            "library: unset COVE_URL for folder mode, or unset WATCH_DIRS "
            "to talk to Cove.")
    if cfg.cove.url and _get(env, "STASH_URL", None) is not None:
        raise ConfigError(
            "COVE_URL and STASH_URL are both set. One container reads one "
            "library: unset STASH_URL to talk to Cove, or unset COVE_URL "
            "to keep talking to Stash.")
    if (cfg.annotate.mode != "none"
            and not MIN_ANNOTATE_SECONDS <= cfg.annotate.seconds < float("inf")):
        # Too short to show means no marker at all, and a file without one
        # reads as hand-made: REGENERATE=if-ours would never replace it.
        raise ConfigError(
            f"ANNOTATE_SECONDS must be at least {MIN_ANNOTATE_SECONDS}, got "
            f"{cfg.annotate.seconds:g}. Use ANNOTATE=none for no marker.")
    if not 0 <= cfg.annotate.gap < float("inf"):
        raise ConfigError(
            f"ANNOTATE_GAP must be 0 or more, got {cfg.annotate.gap:g}")
    if cfg.annotate.text:
        from .subtitles import TemplateError, validate_template
        try:
            validate_template(cfg.annotate.text)
        except TemplateError as e:
            raise ConfigError(f"ANNOTATE_TEXT: {e}") from None
    return cfg


def _watch_langs(env):
    """WATCH_LANGS, canonicalised the same way a subs:<lang> tag is, so
    `eng` and `en` name one language in folder mode too."""
    from .langs import normalize
    out = []
    for name in _list(env, "WATCH_LANGS", ["auto"]):
        code = "auto" if name.strip().lower() == "auto" else normalize(name)
        if code is None:
            raise ConfigError(
                f"WATCH_LANGS must be ISO 639 codes or 'auto', got {name!r}")
        if code not in out:
            out.append(code)
    return out


def _build(env) -> Config:
    default = system.defaults()
    return Config(
        stash=StashCfg(
            url=_url(env, "STASH_URL", default.stash_url),
            api_key=_get(env, "STASH_API_KEY", ""),
            path_from=_get(env, "PATH_FROM", "/data"),
            path_to=_get(env, "PATH_TO", "/data"),
        ),
        cove=CoveCfg(
            url=_url(env, "COVE_URL"),
            token=_get(env, "COVE_API_TOKEN", ""),
        ),
        watch=WatchCfg(
            dirs=_list(env, "WATCH_DIRS", []),
            langs=_watch_langs(env),
            extensions=_extensions(env),
            state_dir=_get(env, "STATE_DIR", default.state_dir),
            min_age=_int(env, "WATCH_MIN_AGE", 60),
            retry_failed=_bool(env, "WATCH_RETRY_FAILED", False),
        ),
        model=ModelCfg(
            name=_get(env, "MODEL", "large-v3-turbo"),
            directory=_get(env, "MODEL_DIR", default.model_dir),
            device=_get(env, "DEVICE", "cpu"),
            compute_type=_get(env, "COMPUTE_TYPE", "int8"),
            threads=_at_least(env, "THREADS", default.threads, 0),
            beam_size=_at_least(env, "BEAM_SIZE", 5, 1),
            translate_model=_translate_model(env),
            audio_stream=_audio_stream(env),
            word_timestamps=_bool(env, "WORD_TIMESTAMPS", False),
            hotwords=_list(env, "HOTWORDS", []),
            extra_junk=_extra_junk(env),
            hotwords_from_library=_bool(env, "HOTWORDS_FROM_LIBRARY", False),
        ),
        tags=TagsCfg(
            request=_list(env, "REQUEST_TAGS", ["subs:en", "subs:es", "subs:auto"]),
            request_explicit=_get(env, "REQUEST_TAGS", None) is not None,
            discover=_discovery(env),
            create=_list(env, "CREATE_TAGS", ["subs:en"]),
            ignore=_list(env, "IGNORE_TAGS", []),
            done=_get(env, "DONE_TAG", "subs:done"),
            failed=_get(env, "FAILED_TAG", "subs:failed"),
        ),
        ollama=OllamaCfg(
            url=_url(env, "LLM_URL") or _url(env, "OLLAMA_URL"),
            model=_get(env, "LLM_MODEL",
                       _get(env, "OLLAMA_MODEL", "translategemma:4b")),
            batch=_batch(env),
            context=_context(env),
            glossary=_get(env, "GLOSSARY_FILE", ""),
            pull=_bool(env, "OLLAMA_PULL", True),
            mode=_translate_mode(env),
            api=_llm_api(env),
            api_key=_get(env, "LLM_API_KEY", ""),
        ),
        moansubs=MoanSubsCfg(
            mode=_moansubs(env),
            url=_url(env, "MOANSUBS_URL", MoanSubsCfg().url),
        ),
        annotate=AnnotateCfg(
            mode=_get(env, "ANNOTATE", "end").lower(),
            text=_get(env, "ANNOTATE_TEXT", ""),
            seconds=_float(env, "ANNOTATE_SECONDS", 3.0),
            gap=_float(env, "ANNOTATE_GAP", 1.0),
            sidecar=_bool(env, "ANNOTATE_SIDECAR", False),
        ),
        output=OutputCfg(
            formats=[f.lower() for f in _list(env, "OUTPUT_FORMATS", ["srt"])],
        ),
        run=RunCfg(
            poll_seconds=_poll_seconds(env),
            run_once=_bool(env, "RUN_ONCE", False),
            dry_run=_bool(env, "DRY_RUN", False),
            regenerate=_regenerate(env),
            reuse_transcript=_bool(env, "REUSE_TRANSCRIPT", True),
            min_lang_confidence=_confidence(env),
            retry_transient=_retry_transient(env),
            update_check=_bool(env, "UPDATE_CHECK", True),
        ),
        server=ServerCfg(
            host=_get(env, "HTTP_HOST", default.http_host),
            port=_int(env, "HTTP_PORT", 8088),
            password=_get(env, "HTTP_PASSWORD", ""),
        ),
        identity=_identity(env),
    )
