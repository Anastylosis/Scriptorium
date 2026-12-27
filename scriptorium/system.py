"""What differs between the container and an ordinary install.

The image sets SCRIPTORIUM_CONTAINER, so its defaults (/state, /models, an
open bind address) stay what docs/stability.md promises. Anywhere else the
defaults are the user's own folders and a page only this computer can open.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path


def in_container(env=None) -> bool:
    env = os.environ if env is None else env
    return env.get("SCRIPTORIUM_CONTAINER", "").strip() == "1"


@dataclass(frozen=True)
class Defaults:
    state_dir: str
    model_dir: str
    http_host: str
    stash_url: str
    threads: int


CONTAINER = Defaults("/state", "/models", "0.0.0.0", "http://stash:9999", 6)


def _absolute(env, name):
    # The XDG spec says to ignore a relative path.
    raw = env.get(name, "").strip()
    return Path(raw) if raw and os.path.isabs(raw) else None


def _home_dirs(env, platform):
    home = Path.home()
    if platform == "win32":
        base = (_absolute(env, "LOCALAPPDATA") or home / "AppData" / "Local") / "Scriptorium"
        return base / "state", base / "models"
    if platform == "darwin":
        base = home / "Library" / "Application Support" / "Scriptorium"
        return base / "state", base / "models"
    state = _absolute(env, "XDG_STATE_HOME") or home / ".local" / "state"
    data = _absolute(env, "XDG_DATA_HOME") or home / ".local" / "share"
    return state / "scriptorium", data / "scriptorium" / "models"


def defaults(env=None, platform=None) -> Defaults:
    env = os.environ if env is None else env
    if in_container(env):
        return CONTAINER
    state, models = _home_dirs(env, platform or sys.platform)
    return Defaults(str(state), str(models), "127.0.0.1", "http://localhost:9999",
                    max(1, min(6, os.cpu_count() or 6)))


def settings_file(env=None, platform=None) -> Path:
    env = os.environ if env is None else env
    platform = platform or sys.platform
    if platform == "win32":
        base = _absolute(env, "APPDATA") or Path.home() / "AppData" / "Roaming"
        return base / "Scriptorium" / "settings.env"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Scriptorium" / "settings.env"
    base = _absolute(env, "XDG_CONFIG_HOME") or Path.home() / ".config"
    return base / "scriptorium" / "settings.env"


def prepare(cfg, env=None):
    """What the Dockerfile sets for the libraries, for an ordinary install.
    They read it when imported, which happens at the first transcription."""
    env = os.environ if env is None else env
    if in_container(env):
        return
    # CTranslate2 oversubscribes otherwise; cpu_threads is set separately.
    env.setdefault("OMP_NUM_THREADS", "1")
    env.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    env.setdefault("ORT_DISABLE_TELEMETRY", "1")
    env.setdefault("HF_HOME", str(Path(cfg.model.directory) / "hf"))
    # Folder mode makes its own and reports a failure; the history of the
    # other modes only needs the default one to exist.
    if cfg.watch.state_dir == defaults(env).state_dir:
        try:
            os.makedirs(cfg.watch.state_dir, exist_ok=True)
        except OSError:
            pass
