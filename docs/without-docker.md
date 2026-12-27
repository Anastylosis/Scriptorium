# Without Docker

Scriptorium also installs as an ordinary program. It is the same worker with the
same settings; Docker remains the better fit for a NAS or a server.

| System | |
|---|---|
| Windows 10 and 11, 64-bit | yes |
| Mac with Apple Silicon | yes |
| Linux, x86-64 and ARM64 | yes |
| Mac with an Intel processor | no: a library it needs is no longer built for it. Use Docker |

## Install

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then:

```sh
uv tool install --python 3.12 anastylosis-scriptorium
```

uv brings its own Python. `uv tool upgrade anastylosis-scriptorium` updates it, and
`uv tool uninstall anastylosis-scriptorium` removes it. If you installed 1.1.1 from its
release page, run the install command once more before you use `upgrade`.

The name `scriptorium` on PyPI belongs to another project: do not install that one.

## Use

```sh
scriptorium "/path/to/videos" --once             # subtitles in the spoken language, then stop
scriptorium "/path/to/videos" --lang en,es       # these languages, and keep watching
```

The first run downloads the model, about 1.6 GB. While it works, the status page is
at <http://localhost:8088>. Ctrl-C stops it.

A file changed in the last minute is left for the next look, since it may still be
copying; with `--once` that means the next run. `WATCH_MIN_AGE=0` turns this off.

## Settings

`scriptorium --init` creates a settings file and prints where it is. Put your folders,
or your Stash or Cove address, in it and then just run `scriptorium`:

```
WATCH_DIRS=/home/me/Videos
WATCH_LANGS=en
```

It takes one `NAME=value` per line, with the names from [Configuration](configuration.md).
The same names in the environment win over the file, and the command line wins over
both: a folder there replaces `WATCH_DIRS`, `--lang` is `WATCH_LANGS` and `--once` is
`RUN_ONCE=1`. A folder, Stash or Cove named in one place replaces whichever of them
the file names.

The file may hold your API key. It is created readable by you alone; do not share it.
On Windows, write paths as they are: `WATCH_DIRS=D:\Videos`.

When Stash or Cove runs on the same computer, both see the same paths and
`PATH_FROM`/`PATH_TO` are not needed.

## Defaults

Different from the image's, and changed the same way:

| Setting | Linux | Mac | Windows |
|---|---|---|---|
| Settings file | `~/.config/scriptorium/settings.env` | `~/Library/Application Support/Scriptorium/settings.env` | `%APPDATA%\Scriptorium\settings.env` |
| `STATE_DIR` | `~/.local/state/scriptorium` | `~/Library/Application Support/Scriptorium/state` | `%LOCALAPPDATA%\Scriptorium\state` |
| `MODEL_DIR` | `~/.local/share/scriptorium/models` | `~/Library/Application Support/Scriptorium/models` | `%LOCALAPPDATA%\Scriptorium\models` |

- On Linux `XDG_CONFIG_HOME`, `XDG_STATE_HOME` and `XDG_DATA_HOME` are followed.
- `HTTP_HOST` is `127.0.0.1`, so only this computer can open the status page.
- `STASH_URL` is `http://localhost:9999`.
- `THREADS` is 6, or the number of processor threads if that is lower.
- `PUID` and `PGID` do nothing on Windows.
