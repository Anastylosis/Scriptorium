"""The command line of an ordinary install. The container takes no arguments:
there everything is an environment variable."""

import argparse
import dataclasses
import logging
import os

from . import __version__, config, settings, system

log = logging.getLogger(__name__)

TEMPLATE = """\
# Settings for Scriptorium, one NAME=value per line. All of them:
# https://github.com/Anastylosis/Scriptorium/blob/master/docs/configuration.md
# The same names set in the environment win over this file.

# Folders of videos to watch, separated by commas:
#WATCH_DIRS=

# Languages to write, such as en or en,es. auto is whatever is spoken.
#WATCH_LANGS=auto

# Or work for Stash or Cove instead of folders:
#STASH_URL=http://localhost:9999
#STASH_API_KEY=
#COVE_URL=
#COVE_API_TOKEN=

# Where the models (1.6 GB) and the record of finished files are kept:
#MODEL_DIR={models}
#STATE_DIR={state}
"""


def parser():
    p = argparse.ArgumentParser(
        prog="scriptorium",
        description="Write subtitles beside your videos. Without a folder, it uses "
                    "the settings file (see --init) and environment variables.",
        epilog="For AI apps: scriptorium mcp --help. Settings: https://github.com/Anastylosis/Scriptorium/blob/master/"
               "docs/configuration.md")
    p.add_argument("folder", nargs="*",
                   help="a folder of videos to work on, instead of WATCH_DIRS")
    p.add_argument("--lang", metavar="CODES",
                   help="subtitle languages, such as en or en,es; without it, "
                        "whatever is spoken (WATCH_LANGS)")
    p.add_argument("--once", action="store_true",
                   help="stop when everything is done instead of watching (RUN_ONCE)")
    p.add_argument("--init", action="store_true",
                   help="create the settings file, if there is none, and say where it is")
    p.add_argument("--version", action="version", version=f"scriptorium {__version__}")
    return p


def init(path) -> int:
    default = system.defaults()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Only for the user: it may come to hold an API key.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        print(f"already there: {path}")
        return 0
    except OSError as e:
        print(f"could not create {path}: {e}")
        return 1
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(TEMPLATE.format(models=default.model_dir, state=default.state_dir))
    print(f"created {path}\nOpen it in a text editor, then run scriptorium.")
    return 0


def read_settings(path) -> dict:
    """The settings file: Docker's env_file format, quotes allowed."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        raise config.ConfigError(f"could not read {path}: {e}") from None
    known = {*settings.ALIASES, *settings.MCP}.union(*(rows for _, rows in settings.GROUPS))
    out = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, eq, value = line.partition("=")
        name, value = name.strip(), value.strip()
        if not eq:
            # Not the line itself: it may be a key on its own.
            raise config.ConfigError(f"{path}, line {number}: want NAME=value")
        if name not in known:
            raise config.ConfigError(f"{path}, line {number}: there is no setting {name!r}")
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[name] = value
    log.info("settings from %s", path)
    return out


# Where the videos come from is one choice: naming one source in the
# environment must not clash with another named in the file.
SOURCES = ("WATCH_DIRS", "STASH_URL", "COVE_URL")


def _merge(file, env):
    if any(env.get(name, "").strip() for name in SOURCES):
        file = {k: v for k, v in file.items() if k not in SOURCES}
    return {**file, **{k: v for k, v in env.items() if v.strip() or k not in file}}


def merged(env=None, path=None) -> dict:
    """The settings file with the environment over it."""
    return _merge(read_settings(path or system.settings_file()),
                  dict(os.environ if env is None else env))


def load_config(argv, env=None, path=None):
    """The configuration: the command line over the environment over the file."""
    env = dict(os.environ if env is None else env)
    path = path or system.settings_file()
    args = parser().parse_args(argv)
    if args.init:
        raise SystemExit(init(path))
    file = read_settings(path)
    if args.folder:
        file = {k: v for k, v in file.items() if k not in SOURCES}
    env = _merge(file, env)
    if args.lang is not None:
        env["WATCH_LANGS"] = args.lang
    if args.once:
        env["RUN_ONCE"] = "1"
    if not args.folder:
        return config.from_env(env)
    env["WATCH_DIRS"] = "."
    cfg = config.from_env(env)
    # Not through WATCH_DIRS, which would split a name holding a comma.
    dirs = [os.path.abspath(os.path.expanduser(d)) for d in args.folder]
    return dataclasses.replace(cfg, watch=dataclasses.replace(cfg.watch, dirs=dirs))
