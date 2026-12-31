# Changelog

What changed for people who run Scriptorium, newest first. A release's section
is also its release page. Releases before 1.0.0 are on the
[releases page](https://github.com/Anastylosis/Scriptorium/releases), and
[Upgrading](docs/upgrading.md) says what to check between versions.

## Unreleased

### Better

- The log warns at startup when the status page has no password and other computers may
  reach it. It shows video titles and file paths. The compose examples now say how to set
  `HTTP_PASSWORD` or keep the page to one computer. Nothing changes in an existing setup.

## v1.3.0 (2026-12-30)

### New

- AI apps see everything the status page shows: the log, the settings (never a key or
  password), 1000 results with a search, and why the worker stopped. They can also find
  videos, with what each asks for and which subtitles it has: [For AI apps](docs/mcp.md).
- They can show what asking for subtitles for a whole folder or many videos would do,
  taking requests back, or trying failed videos again. With `MCP_ALLOW` in your
  settings they can also do it, and pause and resume the worker. It is off until you
  set it.
- For scripts: `/settings.json` and `/log`, `key` and `retry` in `/history`, and up to
  1000 results with `/history?limit=1000`. These and the addresses behind the
  page's buttons are now [promised to stay](docs/stability.md).

### Better

- Asking for one more language for a single video, from an AI app, also keeps the
  languages of `WATCH_LANGS` when the worker runs elsewhere, if that worker is this
  version or newer.

## v1.2.0 (2026-12-27)

### New

- Scriptorium is on PyPI: `uv tool install --python 3.12 anastylosis-scriptorium`,
  and `uv tool upgrade anastylosis-scriptorium` for updates.
- AI apps such as Claude Desktop can ask your worker what it is doing and why a
  video failed, and ask it for subtitles: [For AI apps](docs/mcp.md). It only adds
  requests, and is a separate part you choose to install.
- A [skill for AI assistants](llm/README.md) such as Claude Code, so that they know how
  to set up and run Scriptorium, and what to ask you first.

### Better

- Translating with a reasoning model in Ollama, such as Gemma 4 or Qwen 3, is much
  faster: it is told not to think first. Gemma 4 took a third of the time in our
  comparison, for equally good subtitles.
- [Which translation model](docs/translation-models.md): six models compared in Polish,
  German, Spanish and Japanese, what to use for which language, and a script to test
  your own. Tell us how yours did.

### Fixed

- Folder mode could take a video still being copied when the clock of the NAS runs a
  little fast.

## v1.1.1 (2026-12-27)

### New

- Scriptorium installs without Docker, on Windows 10 and 11, Macs with Apple
  Silicon, and Linux: [Without Docker](docs/without-docker.md).
- It takes the folder and languages on the command line: `scriptorium
  "/path/to/videos" --lang en,es`. With `--once` it stops when it is done.

## v1.0.0 (2026-12-27)

Scriptorium 1.0: from here on, the settings, tags, file names and `/json` fields listed in [What stays the same](docs/stability.md) won't break your setup without notice.

### Before you upgrade

Pull the new image and restart; your settings, tags and subtitles carry over. The container now stops at startup, and says why, for settings that never worked as meant:

- A turbo model as `TRANSLATE_MODEL`: it wrote the spoken language into `.en.srt`.
- A user name or password inside `STASH_URL`, `COVE_URL`, `LLM_URL`, `OLLAMA_URL` or `MOANSUBS_URL`: it never connected, and the password could show in the log.
- `BEAM_SIZE` below 1, `THREADS` below 0, `POLL_SECONDS` above a year, and wildcards in `WATCH_EXTENSIONS` other than a leading `*.`.

If you ran the 0.13.2 `retime.py` with `--backup` on a folder around your library, on two folders of the same name, or on a backup disk that filled up, some originals were not kept.

### Your own subtitles are safer

- Folder mode keeps your corrections to a generated subtitle when the video changes, for subtitles made from this version on.
- `REGENERATE=always` no longer replaces a hand-made subtitle in a language you didn't ask for.
- `retime.py` never changes a file without a complete copy of it, and is now in the image.

### Fixed

- Both lines of a two-line translation are kept.
- `IGNORE_TAGS` also works with `TAG_DISCOVERY=false`, and taking off one of several request tags while a scene waits is honoured.
- A silent scene is done, not failed.
- One unreachable folder no longer stops the others.
- A fresh install with `PUID` set can write to its new volumes.

### Status page

- It can't be shown in a frame on another site, such as a dashboard; link to it instead.
- `/json` has a [list of fields](docs/how-it-works.md#status-page) you can rely on.

Everything that behaves differently: [Upgrading](docs/upgrading.md).
